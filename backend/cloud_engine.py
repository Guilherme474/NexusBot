import asyncio, os, time, uuid, json, logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Literal, Optional
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field
from pywebpush import webpush, WebPushException

router = APIRouter(prefix="/api", tags=["NEXUS BOT Cloud"])
INGEST_TOKEN = os.getenv("NEXUS_SIGNAL_TOKEN", "")
STATE_FILE = os.getenv("NEXUS_STATE_FILE", "/data/nexus_bot_state.json")
log = logging.getLogger("nexus.execution")
VAPID_PRIVATE_KEY=os.getenv("NEXUS_VAPID_PRIVATE_KEY","")
VAPID_PUBLIC_KEY=os.getenv("NEXUS_VAPID_PUBLIC_KEY","")
VAPID_SUBJECT=os.getenv("NEXUS_VAPID_SUBJECT","mailto:nexus@localhost")

class Signal(BaseModel):
    pair: str
    direction: Literal["CALL","PUT"]
    time: str
    expiry: Literal["M1","M5"]
    market: Literal["MERCADO","OTC"] = "MERCADO"
    operationType: str = "Binária"
    signal_id: Optional[str] = None

class BotConfig(BaseModel):
    mode: Literal["demo","real"] = "demo"
    market: Literal["MERCADO","OTC"] = "OTC"
    timeframe: Literal["M1","M5","AMBOS"] = "M1"
    entry_amount: float = Field(2, gt=0)
    entry_mode: Literal["FIXED","PERCENT"] = "FIXED"
    entry_percent: float = Field(1, gt=0, le=100)
    min_payout: float = Field(0, ge=0, le=100)
    gale_level: int = Field(0, ge=0, le=2)
    gale_multiplier: float = Field(2, ge=1)
    loss_recovery_pct: float = Field(0, ge=0, le=100)
    stop_win: float = Field(0, ge=0)
    stop_loss: float = Field(0, ge=0)
    post_loss_mode: Literal["OFF","W1","W2","W3","ADVANCED"] = "OFF"
    max_recovery_cycles: int = Field(0, ge=0, le=5)

@dataclass
class State:
    enabled: bool=False
    config: BotConfig=field(default_factory=BotConfig)
    queue: list=field(default_factory=list)
    history: list=field(default_factory=list)
    seen: set=field(default_factory=set)
    accumulated_loss: float=0.0
    day_profit: float=0.0
    status: str="AGUARDANDO SINAL DO NEXUS"
    worker: Optional[asyncio.Task]=None
    last_signal: Optional[dict]=None
    last_signal_decision: Optional[dict]=None
    execution: Optional[dict]=None
    sessions: list=field(default_factory=list)
    session_id: Optional[str]=None
    session_started_at: Optional[float]=None
    session_status: str="IDLE"
    post_loss_waiting: bool=False
    post_loss_required: int=0
    post_loss_wins: int=0
    post_loss_advanced_level: int=0
    post_loss_started_at: float=0.0
    nexus_results_seen: set=field(default_factory=set)
    recovery_cycles: int=0
    recovery_chunk: float=0.0
    recovery_target: Optional[float]=None
    recovery_wins_remaining: int=0
    broker_balance: Optional[float]=None
    push_subscriptions: list=field(default_factory=list)

state=State()
_executor=None
_balance_refresh_task=None
_balance_refresh_at=0.0

def _persist_config():
    try:
        os.makedirs(os.path.dirname(STATE_FILE) or ".", exist_ok=True)
        tmp=STATE_FILE+".tmp"
        with open(tmp,"w",encoding="utf-8") as fh:
            json.dump({"config":state.config.model_dump(),"history":state.history,"day_profit":state.day_profit,"accumulated_loss":state.accumulated_loss,"sessions":state.sessions,"session_id":state.session_id,"session_started_at":state.session_started_at,"session_status":state.session_status,"post_loss_waiting":state.post_loss_waiting,"post_loss_required":state.post_loss_required,"post_loss_wins":state.post_loss_wins,"post_loss_advanced_level":state.post_loss_advanced_level,"post_loss_started_at":state.post_loss_started_at,"post_loss_started_at":state.post_loss_started_at,"nexus_results_seen":list(state.nexus_results_seen)[-2000:],"recovery_cycles":state.recovery_cycles,"recovery_chunk":state.recovery_chunk,"recovery_target":state.recovery_target,"recovery_wins_remaining":state.recovery_wins_remaining,"broker_balance":state.broker_balance,"push_subscriptions":state.push_subscriptions},fh,ensure_ascii=False)
        os.replace(tmp,STATE_FILE)
    except Exception:
        log.exception("CONFIG_PERSIST_ERROR")

def _restore_config():
    try:
        if os.path.exists(STATE_FILE):
            with open(STATE_FILE,"r",encoding="utf-8") as fh:
                data=json.load(fh)
            if data.get("config"):
                state.config=BotConfig(**data["config"])
            if isinstance(data.get("history"),list):
                state.history=data["history"][:1000]
            state.day_profit=float(data.get("day_profit",0) or 0)
            state.broker_balance=float(data["broker_balance"]) if data.get("broker_balance") is not None else None
            state.recovery_chunk=float(data.get("recovery_chunk",0) or 0)
            state.recovery_target=float(data["recovery_target"]) if data.get("recovery_target") is not None else None
            state.recovery_wins_remaining=int(data.get("recovery_wins_remaining",0) or 0)
            state.push_subscriptions=list(data.get("push_subscriptions") or [])
            state.accumulated_loss=float(data.get("accumulated_loss",0) or 0)
            if isinstance(data.get("sessions"),list):
                state.sessions=data["sessions"][:500]
            state.session_id=data.get("session_id")
            state.session_started_at=data.get("session_started_at")
            state.session_status=str(data.get("session_status") or ("PAUSED" if state.history else "IDLE"))
            if state.session_status=="ACTIVE":
                state.session_status="PAUSED"
            state.post_loss_waiting=bool(data.get("post_loss_waiting",False))
            state.post_loss_required=int(data.get("post_loss_required",0) or 0)
            state.post_loss_wins=int(data.get("post_loss_wins",0) or 0)
            state.post_loss_advanced_level=int(data.get("post_loss_advanced_level",0) or 0)
            state.post_loss_started_at=float(data.get("post_loss_started_at",0) or 0)
            state.nexus_results_seen=set(data.get("nexus_results_seen") or [])
            state.recovery_cycles=int(data.get("recovery_cycles",0) or 0)
    except Exception:
        log.exception("CONFIG_RESTORE_ERROR")

_restore_config()

def bind_executor(executor):
    global _executor
    _executor=executor

def _target(hhmm:str):
    h,m=map(int,hhmm.split(":"))
    now=datetime.now(ZoneInfo("America/Sao_Paulo"))
    target=now.replace(hour=h,minute=m,second=0,microsecond=0)
    if target < now-timedelta(hours=12): target += timedelta(days=1)
    if target > now+timedelta(hours=12): target -= timedelta(days=1)
    return target.timestamp()-1.0

def _blocked(s:Signal):
    c=state.config
    if c.stop_win and state.day_profit>=c.stop_win: return "Stop Win atingido"
    if c.stop_loss and state.day_profit<=-c.stop_loss: return "Stop Loss atingido"
    return None

def _session_date(ts=None):
    return datetime.fromtimestamp(ts or time.time(), ZoneInfo("America/Sao_Paulo")).strftime("%d/%m/%Y")

def _archive_current_session(reason):
    if not state.history:
        return
    sid=state.session_id or str(uuid.uuid4())
    if any(x.get("id")==sid for x in state.sessions):
        return
    same_day=sum(1 for x in state.sessions if x.get("date")==_session_date(state.session_started_at))
    state.sessions.insert(0,{
        "id":sid,"date":_session_date(state.session_started_at),"number":same_day+1,
        "started_at":state.session_started_at,"ended_at":time.time(),"status":reason,
        "profit":state.day_profit,"trades":list(state.history)
    })
    state.sessions=state.sessions[:500]

def _new_session():
    state.history=[]
    state.day_profit=0.0
    state.accumulated_loss=0.0
    state.session_id=str(uuid.uuid4())
    state.session_started_at=time.time()
    state.session_status="ACTIVE"
    state.last_signal=None
    state.last_signal_decision=None
    state.execution=None
    state.queue.clear()
    state.post_loss_waiting=False
    state.post_loss_required=0
    state.post_loss_wins=0
    state.post_loss_advanced_level=0
    state.post_loss_started_at=0.0
    state.recovery_cycles=0
    state.recovery_chunk=0.0
    state.recovery_target=None
    state.recovery_wins_remaining=0

def _post_loss_required_after_loss():
    mode=state.config.post_loss_mode
    if mode=="OFF": return 0
    if mode=="W1": return 1
    if mode=="W2": return 2
    if mode=="W3": return 3
    # ADVANCED sequence after executed BOT losses: 2 -> 4 -> 6, repeating.
    # Any executed BOT WIN resets the sequence, so the next LOSS starts at 2 again.
    sequence=(2,4,6)
    index=max(0,int(state.post_loss_advanced_level or 0))
    required=sequence[index % len(sequence)]
    state.post_loss_advanced_level=(index+1) % len(sequence)
    return required

def _begin_post_loss_wait():
    required=_post_loss_required_after_loss()
    state.post_loss_waiting=required>0
    state.post_loss_required=required
    state.post_loss_wins=0
    state.post_loss_started_at=time.time() if state.post_loss_waiting else 0.0
    if state.post_loss_waiting:
        state.status=f"AGUARDANDO {required} WIN{'S' if required!=1 else ''} DO NEXUS PÓS LOSS"

def _post_loss_status():
    remaining=max(0,state.post_loss_required-state.post_loss_wins)
    return f"AGUARDANDO {remaining} WIN{'S' if remaining!=1 else ''} DO NEXUS PÓS LOSS"

@router.get("/push/public-key")
async def push_public_key():
    return {"public_key":VAPID_PUBLIC_KEY}

class PushSubscription(BaseModel):
    endpoint: str
    keys: dict

@router.post("/push/subscribe")
async def push_subscribe(body:PushSubscription):
    sub=body.model_dump()
    state.push_subscriptions=[x for x in state.push_subscriptions if x.get("endpoint")!=sub["endpoint"]]
    state.push_subscriptions.append(sub)
    state.push_subscriptions=state.push_subscriptions[-20:]
    _persist_config()
    return {"ok":True}

async def _push_stop(kind):
    if not VAPID_PRIVATE_KEY or not state.push_subscriptions: return
    body="Stop Win atingido. O BOT foi desativado." if kind=="STOP_WIN" else "Stop Loss atingido. O BOT foi desativado."
    payload=json.dumps({"title":"NEXUS BOT","body":body,"tag":"nexus-bot-stop"})
    valid=[]
    for sub in list(state.push_subscriptions):
        try:
            await asyncio.to_thread(webpush,subscription_info=sub,data=payload,vapid_private_key=VAPID_PRIVATE_KEY,vapid_claims={"sub":VAPID_SUBJECT})
            valid.append(sub)
        except WebPushException as exc:
            if getattr(exc.response,"status_code",None) not in (404,410): valid.append(sub)
            log.warning("PUSH_SEND_FAILED %s",exc)
        except Exception as exc:
            valid.append(sub); log.warning("PUSH_SEND_FAILED %s",exc)
    if len(valid)!=len(state.push_subscriptions):
        state.push_subscriptions=valid; _persist_config()

async def _broker_balance():
    if _executor is None: return None
    try:
        # Garanta que a sessão da corretora esteja no mesmo modo selecionado
        # no NEXUS antes de consultar o saldo. Sem isso, uma conexão ainda em
        # PRACTICE pode devolver o saldo DEMO mesmo com o Bot configurado REAL.
        ensure=getattr(_executor,"ensure_connected",None)
        if callable(ensure):
            await ensure(state.config.mode)
        api=getattr(_executor,"api",None)
        getter=getattr(api,"get_balance",None)
        if not callable(getter): return None
        value=round(float(await asyncio.to_thread(getter)),2)
        if value>=0:
            state.broker_balance=value
            return value
    except Exception as exc:
        log.warning("BROKER_BALANCE_READ_FAILED mode=%s %s",state.config.mode,exc)
    return None

def _recovery_steps(pct):
    return max(1,int(round(100.0/max(.01,float(pct)))))

async def _entry_amount(payout):
    c=state.config
    base=c.entry_amount
    if c.entry_mode=="PERCENT":
        balance=await _broker_balance()
        if balance is None or balance<=0:
            raise RuntimeError("Saldo atual da corretora indisponível")
        base=balance*(c.entry_percent/100)
    base=round(max(.01,base),2)
    if c.loss_recovery_pct<=0 or state.recovery_target is None: return base
    # Recovery sizing is based on the NET deficit still missing from the
    # saldo-alvo. Do not recalculate it from a broker balance snapshot: account
    # balance reads can be stale across reconnects/deploys and previously caused
    # disproportionate entries (e.g. R$ 105 from a R$ 7.50 deficit).
    deficit=round(max(0.0,float(state.accumulated_loss or 0)),2)
    if deficit<=0:
        state.recovery_target=None; state.recovery_wins_remaining=0
        state.accumulated_loss=0.0; state.recovery_chunk=0.0; state.recovery_cycles=0
        _persist_config()
        return base
    # Recovery percentage defines the ENTRY VALUE taken from the current
    # net deficit, not the desired net profit after payout.
    # Example: deficit R$10 -> 100% = R$10 entry; 50% = R$5 entry.
    recovery_amount=deficit*(float(c.loss_recovery_pct)/100.0)
    return round(max(base,recovery_amount),2)

async def _run_signal(item):
    s:Signal=item["signal"]; c=state.config
    if not state.enabled: return
    if state.post_loss_waiting:
        state.status=_post_loss_status()
        log.info("SIGNAL_SKIPPED_POST_LOSS required=%s wins=%s", state.post_loss_required, state.post_loss_wins)
        return
    reason=_blocked(s)
    if reason:
        state.status=f"SINAL BLOQUEADO PELAS REGRAS • {reason}"
        return
    if _executor is None: raise RuntimeError("Executor da corretora não configurado")
    state.execution={"stage":"PAYOUT","signal":s.model_dump(),"at":time.time()}
    log.warning("EXECUTION %s", json.dumps(state.execution, ensure_ascii=False))
    payout=await _executor.payout(s.pair,s.operationType)
    state.execution={"stage":"PAYOUT_OK","signal":s.model_dump(),"payout":payout,"at":time.time()}
    log.warning("EXECUTION %s", json.dumps(state.execution, ensure_ascii=False))
    if payout*100<c.min_payout:
        state.status=f"SINAL BLOQUEADO PELAS REGRAS • payout {round(payout*100)}%"
        return
    balance_before=await _broker_balance()
    value=await _entry_amount(payout); legs=[]; result=None
    for level in range(c.gale_level+1):
        state.status=("EXECUTANDO ENTRADA" if level==0 else f"EXECUTANDO G{level}")
        state.execution={"stage":"ENVIANDO_ORDEM","signal":s.model_dump(),"level":level,"amount":value,"at":time.time()}
        log.warning("EXECUTION %s", json.dumps(state.execution, ensure_ascii=False))
        result=await _executor.order_and_result(
            mode=c.mode, asset=s.pair, direction=s.direction.lower(), amount=value,
            expiration=5 if s.expiry=="M5" else 1, operation_type=s.operationType)
        state.execution={"stage":"ORDEM_RESULTADO","signal":s.model_dump(),"level":level,"amount":value,"result":result,"at":time.time()}
        log.warning("EXECUTION %s", json.dumps(state.execution, ensure_ascii=False))
        legs.append({"level":level,"amount":value,**result})
        if result["win"]: break
        value=round(value*c.gale_multiplier,2)
    # Normalize every leg to NET P/L for the complete operation cycle.
    # Some broker adapters report a losing leg as profit=0 even though the stake
    # was debited. A lost entry/Gale must therefore count as -amount.
    # Winning adapters already return the net profit of that winning leg.
    leg_profits=[]
    for x in legs:
        if bool(x.get("win")):
            leg_profits.append(float(x.get("profit",0) or 0))
        else:
            raw=float(x.get("profit",0) or 0)
            leg_profits.append(raw if raw<0 else -float(x.get("amount",0) or 0))
    profit=round(sum(leg_profits),2)
    win=bool(result and result["win"])
    state.day_profit=round(state.day_profit+profit,2)
    balance_after=await _broker_balance()
    if balance_after is None and balance_before is not None:
        balance_after=round(balance_before+profit,2)
        state.broker_balance=balance_after
    if c.loss_recovery_pct>0:
        # Keep the recovery deficit as pure NET P/L distance to the saldo-alvo.
        # LOSS increases the deficit; WIN reduces it. This is mathematically the
        # same saldo-alvo rule, without depending on transient broker snapshots.
        if state.recovery_target is None and profit<0:
            state.recovery_target=round(balance_before,2) if balance_before is not None else 0.0
            state.accumulated_loss=round(-profit,2)
            state.recovery_wins_remaining=_recovery_steps(c.loss_recovery_pct)
            state.recovery_cycles+=1
        elif state.recovery_target is not None:
            state.accumulated_loss=round(max(0.0,float(state.accumulated_loss or 0)-profit),2)
            if state.accumulated_loss<=0:
                state.recovery_target=None
                state.recovery_wins_remaining=0
                state.accumulated_loss=0.0
                state.recovery_chunk=0.0
                state.recovery_cycles=0
            elif win:
                state.recovery_wins_remaining=max(1,state.recovery_wins_remaining-1)
            else:
                state.recovery_wins_remaining=_recovery_steps(c.loss_recovery_pct)
                state.recovery_cycles+=1
        else:
            state.accumulated_loss=0.0
    else:
        state.recovery_target=None
        state.recovery_wins_remaining=0
        state.accumulated_loss=0.0
        state.recovery_chunk=0.0
        state.recovery_cycles=0
    label=("WIN" if len(legs)==1 else f"WIN G{len(legs)-1}") if win else "LOSS"
    state.status=label
    state.execution={"stage":"FINALIZADO","signal":s.model_dump(),"result":label,"profit":profit,"at":time.time()}
    log.warning("EXECUTION %s", json.dumps(state.execution, ensure_ascii=False))
    result_ts=time.time()
    state.history.insert(0,{"id":str(uuid.uuid4()),"ts":result_ts,"signal":s.model_dump(),
                            "mode":c.mode,"result":label,"profit":profit,"legs":legs})
    if win:
        if c.post_loss_mode=="ADVANCED":
            state.post_loss_advanced_level=0
    else:
        _begin_post_loss_wait()
    _persist_config()
    if c.max_recovery_cycles and state.recovery_cycles>=c.max_recovery_cycles and state.accumulated_loss>0:
        state.enabled=False
        state.queue.clear()
        state.session_status="RECOVERY_LIMIT"
        state.status=f"LIMITE DE CICLOS ATINGIDO • {state.recovery_cycles}/{c.max_recovery_cycles}"
        _persist_config()
        return
    if c.stop_win and state.day_profit>=c.stop_win:
        state.enabled=False
        state.session_status="STOP_WIN"
        if c.mode=="real": _archive_current_session("STOP_WIN")
        _persist_config()
        await _push_stop("STOP_WIN")
    elif c.stop_loss and state.day_profit<=-c.stop_loss:
        state.enabled=False
        state.session_status="STOP_LOSS"
        if c.mode=="real": _archive_current_session("STOP_LOSS")
        _persist_config()
        await _push_stop("STOP_LOSS")

async def _worker():
    while True:
        try:
            if state.enabled and state.queue and state.queue[0]["target"]<=time.time():
                item=state.queue.pop(0)
                await _run_signal(item)
            if state.enabled and not state.queue and state.execution and state.execution.get("stage")=="FINALIZADO":
                if time.time()-float(state.execution.get("at",0))>=10:
                    state.status="AGUARDANDO SINAL DO NEXUS"
                    state.execution=None
            await asyncio.sleep(.2)
        except asyncio.CancelledError: raise
        except Exception as e:
            state.status=f"ERRO DE EXECUÇÃO • {e}"
            state.execution={"stage":"ERRO","error":str(e),"at":time.time()}
            log.exception("EXECUTION_ERROR %s", e)
            await asyncio.sleep(1)

def ensure_worker():
    if state.worker is None or state.worker.done():
        state.worker=asyncio.create_task(_worker())

@router.post("/signal")
async def receive_signal(s:Signal, authorization:Optional[str]=Header(default=None)):
    if INGEST_TOKEN and authorization != f"Bearer {INGEST_TOKEN}":
        raise HTTPException(401,"Token de sinal inválido")
    ensure_worker()
    key=s.signal_id or f"{s.pair}|{s.direction}|{s.time}|{s.expiry}|{s.operationType}"
    log.warning("SIGNAL_RECEIVED %s", json.dumps(s.model_dump(), ensure_ascii=False))
    if s.market != state.config.market or (state.config.timeframe!="AMBOS" and s.expiry!=state.config.timeframe):
        log.info("SIGNAL_IGNORED market=%s timeframe=%s selected_market=%s selected_timeframe=%s", s.market, s.expiry, state.config.market, state.config.timeframe)
        return {"ok":True,"queued":False,"ignored":True}
    state.last_signal=s.model_dump()
    if key in state.seen:
        state.last_signal_decision={"queued":False,"duplicate":True,"reason":"sinal duplicado","at":time.time()}
        log.warning("SIGNAL_DECISION %s", json.dumps(state.last_signal_decision, ensure_ascii=False))
        return {"ok":True,**state.last_signal_decision}
    state.seen.add(key)
    if state.execution and state.execution.get("stage")=="FINALIZADO":
        state.execution=None
    if not state.enabled:
        state.last_signal_decision={"queued":False,"reason":"bot inativo","at":time.time()}
        log.warning("SIGNAL_DECISION %s", json.dumps(state.last_signal_decision, ensure_ascii=False))
        return {"ok":True,**state.last_signal_decision}
    reason=_blocked(s)
    if reason:
        state.status=f"SINAL BLOQUEADO PELAS REGRAS • {reason}"
        state.last_signal_decision={"queued":False,"reason":reason,"at":time.time()}
        log.warning("SIGNAL_DECISION %s", json.dumps(state.last_signal_decision, ensure_ascii=False))
        return {"ok":True,**state.last_signal_decision}
    target=_target(s.time)
    if target < time.time()-1.5:
        state.last_signal_decision={"queued":False,"reason":"horário já passou","at":time.time()}
        log.warning("SIGNAL_DECISION %s", json.dumps(state.last_signal_decision, ensure_ascii=False))
        return {"ok":True,**state.last_signal_decision}
    state.queue.append({"signal":s,"target":target})
    state.queue.sort(key=lambda x:x["target"])
    state.status=f"SINAL RECEBIDO • ENTRADA ÀS {s.time}"
    state.last_signal_decision={"queued":True,"reason":None,"target":target,"at":time.time()}
    log.warning("SIGNAL_DECISION %s", json.dumps(state.last_signal_decision, ensure_ascii=False))
    return {"ok":True,**state.last_signal_decision}

@router.put("/config")
async def set_config(c:BotConfig):
    state.config=c
    _persist_config()
    log.warning("CONFIG_UPDATED mode=%s market=%s timeframe=%s entry_mode=%s amount=%s percent=%s min_payout=%s",c.mode,c.market,c.timeframe,c.entry_mode,c.entry_amount,c.entry_percent,c.min_payout)
    return {"ok":True,"config":c}

class NexusResult(BaseModel):
    signal_id: str
    result: Literal["WIN_DIRECT","WIN_G1","WIN_G2","LOSS","DRAW"]
    pair: Optional[str]=None
    expiry: Optional[Literal["M1","M5"]]=None
    market: Optional[Literal["MERCADO","OTC"]]=None

@router.post("/nexus-result")
async def receive_nexus_result(r:NexusResult, authorization:Optional[str]=Header(default=None)):
    if INGEST_TOKEN and authorization != f"Bearer {INGEST_TOKEN}":
        raise HTTPException(401,"Token de resultado inválido")
    key=str(r.signal_id)
    # A result only counts as post-loss if its SIGNAL itself happened after the
    # BOT loss was finalized. This prevents delayed results from older signals
    # from satisfying the 2-WIN wait immediately after a LOSS.
    signal_ts=0.0
    try:
        parts=key.split("-")
        ts_ms=next((int(x) for x in parts if x.isdigit() and len(x)>=12),0)
        signal_ts=ts_ms/1000.0 if ts_ms else 0.0
    except Exception:
        signal_ts=0.0
    if key in state.nexus_results_seen:
        return {"ok":True,"duplicate":True}
    state.nexus_results_seen.add(key)
    if not state.post_loss_waiting:
        _persist_config()
        return {"ok":True,"waiting":False}
    if state.post_loss_started_at and signal_ts and signal_ts<=state.post_loss_started_at:
        log.warning("POST_LOSS_RESULT_IGNORED_OLD signal_id=%s signal_ts=%s started_at=%s",key,signal_ts,state.post_loss_started_at)
        _persist_config()
        return {"ok":True,"ignored":True,"reason":"signal_before_post_loss"}
    if r.market and r.market!=state.config.market:
        return {"ok":True,"ignored":True}
    if r.expiry and state.config.timeframe!="AMBOS" and r.expiry!=state.config.timeframe:
        return {"ok":True,"ignored":True}
    if r.result in ("WIN_DIRECT","WIN_G1","WIN_G2"):
        state.post_loss_wins+=1
        if state.post_loss_wins>=state.post_loss_required:
            state.post_loss_waiting=False
            state.post_loss_required=0
            state.post_loss_wins=0
            state.post_loss_started_at=0.0
            state.status="AGUARDANDO SINAL DO NEXUS"
        else:
            state.status=_post_loss_status()
    elif r.result in ("LOSS","DRAW"):
        # Pós Loss requires consecutive NEXUS wins. A non-win observed while
        # waiting only resets the streak; it never changes ADVANCED level.
        state.post_loss_wins=0
        state.status=_post_loss_status()
    _persist_config()
    return {"ok":True,"waiting":state.post_loss_waiting,"required":state.post_loss_required,"wins":state.post_loss_wins}

class StartRequest(BaseModel):
    action: Literal["auto","continue","new"]="auto"

async def _new_real_session_with_live_balance():
    # A nova sessão REAL sempre nasce do saldo atual da corretora.
    # Não reutiliza o saldo-base/cached balance da sessão anterior.
    current_balance=round(float(await _broker_balance()),2)
    if current_balance < 0:
        raise HTTPException(503,"Não foi possível consultar o saldo atual da corretora")
    _new_session()
    state.broker_balance=current_balance

@router.post("/start")
async def start(body:StartRequest=StartRequest()):
    if _executor is None: raise HTTPException(503,"Executor da corretora não configurado")
    ensure_worker()
    if state.config.mode=="real":
        # Toda ativação REAL consulta o saldo atual da corretora antes de ligar.
        # Isso atualiza o painel mesmo após operações manuais, sem zerar a sessão,
        # lucro, recuperação, stops ou histórico quando ela estiver sendo continuada.
        live_balance=await _broker_balance()
        if live_balance is None or live_balance < 0:
            raise HTTPException(503,"Não foi possível consultar o saldo atual da corretora")
        state.broker_balance=round(float(live_balance),2)
        if state.session_status in ("PAUSED","RECOVERY_LIMIT") and state.history:
            if body.action=="auto":
                raise HTTPException(409,"SESSION_DECISION_REQUIRED")
            if body.action=="new":
                _archive_current_session("ENCERRADA_MANUALMENTE")
                await _new_real_session_with_live_balance()
            else:
                state.session_status="ACTIVE"
        elif state.session_status in ("STOP_WIN","STOP_LOSS"):
            if body.action!="new":
                raise HTTPException(409,"NEW_SESSION_CONFIRMATION_REQUIRED")
            await _new_real_session_with_live_balance()
        elif not state.session_id:
            await _new_real_session_with_live_balance()
        else:
            state.session_status="ACTIVE"
    elif not state.session_id:
        _new_session()
    state.enabled=True
    state.status="AGUARDANDO SINAL DO NEXUS"
    state.queue.clear(); state.last_signal=None; state.last_signal_decision=None; state.execution=None
    _persist_config()
    log.warning("BOT_STARTED mode=%s market=%s timeframe=%s session=%s",state.config.mode,state.config.market,state.config.timeframe,state.session_id)
    return {"ok":True,"enabled":True,"session_status":state.session_status,"session_id":state.session_id}

@router.post("/stop")
async def stop():
    state.enabled=False; state.queue.clear(); state.status="BOT DESATIVADO"
    if state.config.mode=="real" and state.session_status=="ACTIVE":
        state.session_status="PAUSED"
    _persist_config()
    return {"ok":True,"enabled":False,"session_status":state.session_status}

@router.post("/session/reset-demo")
async def reset_demo_session():
    if state.config.mode!="demo":
        raise HTTPException(403,"Zerar sessão DEMO está disponível somente em DEMO")
    if state.execution and state.execution.get("stage") not in (None,"FINALIZADO"):
        raise HTTPException(409,"Aguarde a operação atual terminar")
    state.enabled=False
    _new_session()
    state.status="BOT DESATIVADO"
    _persist_config()
    return {"ok":True}

@router.post("/session/reset-real")
async def reset_real_session():
    if state.config.mode!="real":
        raise HTTPException(403,"Zerar sessão REAL está disponível somente em REAL")
    if state.enabled:
        raise HTTPException(409,"Desative o BOT antes de zerar a sessão")
    if state.execution and state.execution.get("stage") not in (None,"FINALIZADO","ERRO"):
        raise HTTPException(409,"Aguarde a operação atual terminar")
    _archive_current_session("ENCERRADA_MANUALMENTE")
    current_balance=await _broker_balance()
    if current_balance is None or current_balance < 0:
        raise HTTPException(503,"Não foi possível consultar o saldo atual da corretora")
    _new_session()
    state.broker_balance=round(float(current_balance),2)
    # Fica pausada até o usuário ativar o BOT. Ao ativar, esta mesma sessão
    # começa com o saldo real capturado no reset; desligar/ligar depois não zera.
    state.session_status="PAUSED"
    state.status="BOT DESATIVADO"
    _persist_config()
    return {"ok":True,"broker_balance":state.broker_balance,"session_id":state.session_id}

async def _refresh_panel_balance(executor,api,session_id,balance,execution):
    # Only the panel uses this cache. Order sizing still calls _broker_balance().
    try:
        value=round(float(await asyncio.to_thread(api.get_balance)),2)
        if (_executor is not executor or getattr(executor,"api",None) is not api
                or getattr(executor,"mode","real")!="real" or state.config.mode!="real"
                or not state.enabled or state.session_id!=session_id
                or state.broker_balance!=balance or state.execution is not execution):
            return
        if value>=0 and value!=state.broker_balance:
            state.broker_balance=value
            _persist_config()
    except Exception as exc:
        log.warning("BROKER_BALANCE_READ_FAILED %s",exc)

def _schedule_panel_balance_refresh():
    global _balance_refresh_task,_balance_refresh_at
    if state.config.mode!="real" or not state.enabled or _executor is None:return
    if _balance_refresh_task is not None and not _balance_refresh_task.done():return
    if time.monotonic()-_balance_refresh_at<5:return
    if state.execution and state.execution.get("stage") not in (None,"FINALIZADO","ERRO"):return
    api=getattr(_executor,"api",None)
    if getattr(_executor,"mode","real")!="real" or not callable(getattr(api,"get_balance",None)):return
    _balance_refresh_at=time.monotonic()
    _balance_refresh_task=asyncio.create_task(_refresh_panel_balance(
        _executor,api,state.session_id,state.broker_balance,state.execution))

@router.get("/state")
async def get_state():
    _schedule_panel_balance_refresh()
    return {"enabled":state.enabled,"status":state.status,"config":state.config,"broker_balance":state.broker_balance,"status":state.status,"config":state.config,
            "day_profit":state.day_profit,"accumulated_loss":state.accumulated_loss,
            "queue":len(state.queue),"queue_items":[{"signal":x["signal"].model_dump(),"target":x["target"]} for x in state.queue[:10]],
            "last_signal":state.last_signal,"last_signal_decision":state.last_signal_decision,
            "execution":state.execution,
            "history":state.history[:100],
            "sessions":state.sessions[:100],
            "session_id":state.session_id,"session_started_at":state.session_started_at,
            "session_status":state.session_status,
            "post_loss_waiting":state.post_loss_waiting,"post_loss_required":state.post_loss_required,
            "post_loss_wins":state.post_loss_wins,"post_loss_advanced_level":state.post_loss_advanced_level,
            "recovery_cycles":state.recovery_cycles,"recovery_target":state.recovery_target,"recovery_wins_remaining":state.recovery_wins_remaining}
