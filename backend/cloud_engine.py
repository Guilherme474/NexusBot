import asyncio, os, time, uuid, json, logging, hashlib, hmac
from urllib.request import Request, urlopen
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Literal, Optional
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field
from pywebpush import webpush, WebPushException

router = APIRouter(prefix="/api", tags=["NEXUS BOT Cloud"])
INGEST_TOKEN = os.getenv("NEXUS_SIGNAL_TOKEN", "")
BINARY_RESULT_URL = os.getenv("NEXUS_BINARY_RESULT_URL", "https://nexus-binary-cloud-production-33faccff.up.railway.app/api/bot/execution-result").strip()
STATE_FILE = os.getenv("NEXUS_STATE_FILE", "/data/nexus_bot_state.json")
USERS_DIR = os.getenv("NEXUS_USERS_DIR", "/data/nexus_users")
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
    engine: Literal["STANDARD","H1_RETEST"] = "STANDARD"

class BotConfig(BaseModel):
    mode: Literal["demo","real"] = "demo"
    market: Literal["MERCADO","OTC"] = "OTC"
    timeframe: Literal["M1","M5","AMBOS"] = "M1"
    h1_retest_m1: bool = False
    h1_retest_m5: bool = False
    entry_amount: float = Field(2, gt=0)
    entry_mode: Literal["FIXED","PERCENT"] = "FIXED"
    entry_percent: float = Field(1, gt=0, le=100)
    min_payout: float = Field(0, ge=0, le=100)
    gale_level: int = Field(0, ge=0, le=1)
    gale_multiplier: float = Field(2, ge=1)
    loss_recovery_pct: float = Field(0, ge=0, le=100)
    stop_win: float = Field(0, ge=0)
    stop_loss: float = Field(0, ge=0)
    stop_win_mode: Literal["VALUE","PERCENT"]="VALUE"
    stop_loss_mode: Literal["VALUE","PERCENT"]="VALUE"
    stop_win_percent: float=Field(0,ge=0,le=100)
    stop_loss_percent: float=Field(0,ge=0,le=100)
    initial_balance: float=Field(1000,ge=0)
    post_loss_mode: Literal["OFF","W1","W2","W3","ADVANCED"] = "OFF"
    max_recovery_cycles: int = Field(0, ge=0, le=5)

@dataclass
class State:
    uid: str=""
    enabled: bool=False
    broker: str="IQ Option"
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
    post_loss_by_timeframe: dict=field(default_factory=dict)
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
    broker_account_key: Optional[str]=None
    push_subscriptions: list=field(default_factory=list)
    executor: object=None
    adapters: dict=field(default_factory=dict)
    # Independent trading-session state for each broker login and account mode.
    session_profiles: dict=field(default_factory=dict)
    balance_refresh_task: Optional[asyncio.Task]=None
    balance_refresh_at: float=0.0
    auth_until: float=0.0  # In-memory lease; a restart must revalidate the account.
    auth_lock: asyncio.Lock=field(default_factory=asyncio.Lock)

_current_uid=ContextVar("nexus_bot_uid", default=None)
user_states={}
_binary_result_tasks:set[asyncio.Task]=set()
AUTH_VALIDATOR=None  # Set by the API module; a missing validator fails closed.

def user_dir(uid):
    # Never use a token claim directly as a filesystem path.
    return os.path.join(USERS_DIR, hashlib.sha256(uid.encode()).hexdigest())

def current_state():
    uid=_current_uid.get()
    if not uid: raise RuntimeError("NEXUS user context required")
    if uid not in user_states:
        st=State(uid=uid)
        _restore_config(st)
        user_states[uid]=st
    return user_states[uid]

class StateProxy:
    def __getattr__(self, key):
        return getattr(current_state(), key)
    def __setattr__(self, key, value):
        setattr(current_state(), key, value)

state=StateProxy()

@contextmanager
def use_user(uid):
    if not isinstance(uid,str) or not 1<=len(uid)<=128:
        raise ValueError("invalid NEXUS uid")
    token=_current_uid.set(uid)
    try:
        yield current_state()
    finally:
        _current_uid.reset(token)

def load_all_states():
    if not os.path.isdir(USERS_DIR): return
    for entry in os.scandir(USERS_DIR):
        if not entry.is_dir(follow_symlinks=False): continue
        try:
            with open(os.path.join(entry.path,"state.json"),encoding="utf-8") as fh:
                uid=json.load(fh).get("uid")
            if isinstance(uid,str) and 1<=len(uid)<=128 and entry.path==user_dir(uid):
                with use_user(uid): pass
        except (OSError,ValueError,TypeError):
            log.exception("USER_STATE_LOAD_FAILED")

SESSION_PROFILE_FIELDS=(
    "history","sessions","day_profit","accumulated_loss","session_id","session_started_at",
    "session_status","post_loss_by_timeframe","post_loss_waiting",
    "post_loss_required","post_loss_wins","post_loss_advanced_level","post_loss_started_at",
    "nexus_results_seen","seen","recovery_cycles","recovery_chunk","recovery_target",
    "recovery_wins_remaining","broker_balance","execution"
)

def _capture_session_profile(st):
    profile={}
    for name in SESSION_PROFILE_FIELDS:
        value=getattr(st,name)
        if isinstance(value,set): value=list(value)
        profile[name]=value
    return profile

def activate_session_profile(account_key,broker,mode):
    """Persist the old broker/mode session and restore the independent target profile."""
    st=current_state()
    if st.broker_account_key==account_key:
        st.broker=broker
        st.config=st.config.model_copy(update={"mode":mode})
        return False
    _persist_config()
    profile=st.session_profiles.get(account_key)
    if not isinstance(profile,dict):
        clean=State(uid=st.uid)
        profile=_capture_session_profile(clean)
    for name in SESSION_PROFILE_FIELDS:
        value=profile.get(name,getattr(State(uid=st.uid),name))
        if name in ("seen","nexus_results_seen"):
            value=set(value or [])
        setattr(st,name,value)
    st.enabled=False
    st.queue.clear()
    st.last_signal=None
    st.last_signal_decision=None
    st.status="BOT DESATIVADO"
    st.broker=broker
    st.broker_account_key=account_key
    st.config=st.config.model_copy(update={"mode":mode})
    _persist_config()
    return True

def _persist_config():
    st=current_state()
    if st.broker_account_key:
        st.session_profiles[st.broker_account_key]=_capture_session_profile(st)
        st.session_profiles=dict(list(st.session_profiles.items())[-50:])
    try:
        path=os.path.join(user_dir(st.uid),"state.json")
        os.makedirs(os.path.dirname(path),mode=0o700,exist_ok=True)
        tmp=path+".tmp"
        with open(tmp,"w",encoding="utf-8") as fh:
            os.chmod(tmp,0o600)
            json.dump({"uid":st.uid,"enabled":st.enabled,"broker":st.broker,
                "config":st.config.model_dump(),"history":st.history[:1000],
                "day_profit":st.day_profit,"accumulated_loss":st.accumulated_loss,
                "sessions":st.sessions[:500],"session_id":st.session_id,
                "session_started_at":st.session_started_at,"session_status":st.session_status,
                "post_loss_by_timeframe":st.post_loss_by_timeframe,
                "post_loss_waiting":st.post_loss_waiting,"post_loss_required":st.post_loss_required,
                "post_loss_wins":st.post_loss_wins,"post_loss_advanced_level":st.post_loss_advanced_level,
                "post_loss_started_at":st.post_loss_started_at,
                "nexus_results_seen":list(st.nexus_results_seen)[-2000:],
                "seen":list(st.seen)[-2000:],"recovery_cycles":st.recovery_cycles,
                "recovery_cycles_version":2,
                "recovery_chunk":st.recovery_chunk,"recovery_target":st.recovery_target,
                "recovery_wins_remaining":st.recovery_wins_remaining,
                "broker_balance":st.broker_balance,"broker_account_key":st.broker_account_key,
                "session_profiles":st.session_profiles,
                "push_subscriptions":st.push_subscriptions,
                "execution":st.execution},fh,ensure_ascii=False)
            fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp,path)
    except Exception as exc:
        log.exception("CONFIG_PERSIST_ERROR")
        raise RuntimeError("Failed to persist NEXUS user state") from exc

def _restore_config(st):
    try:
        path=os.path.join(user_dir(st.uid),"state.json")
        if os.path.exists(path):
            with open(path,"r",encoding="utf-8") as fh:
                data=json.load(fh)
            if data.get("uid")!=st.uid:
                raise ValueError("User state identity mismatch")
            if data.get("config"):
                st.config=BotConfig(**data["config"])
            if isinstance(data.get("history"),list):
                st.history=data["history"][:1000]
            st.day_profit=float(data.get("day_profit",0) or 0)
            st.broker_balance=float(data["broker_balance"]) if data.get("broker_balance") is not None else None
            st.broker_account_key=data.get("broker_account_key")
            profiles=data.get("session_profiles")
            if isinstance(profiles,dict):
                st.session_profiles={str(k):v for k,v in list(profiles.items())[-50:] if isinstance(v,dict)}
            st.recovery_chunk=float(data.get("recovery_chunk",0) or 0)
            st.recovery_target=float(data["recovery_target"]) if data.get("recovery_target") is not None else None
            st.recovery_wins_remaining=int(data.get("recovery_wins_remaining",0) or 0)
            st.push_subscriptions=list(data.get("push_subscriptions") or [])
            st.accumulated_loss=float(data.get("accumulated_loss",0) or 0)
            if isinstance(data.get("sessions"),list):
                st.sessions=data["sessions"][:500]
            # Legacy migration: STOP_WIN/STOP_LOSS archives are already preserved in history.
            # They must not block a new Bot activation while waiting for an obsolete save prompt.
            for archived in st.sessions:
                if (isinstance(archived,dict)
                        and archived.get("status") in ("STOP_WIN","STOP_LOSS")
                        and archived.get("saved") is False):
                    archived["saved"]=True
            # Apply the same migration to inactive broker/account profiles.
            for profile in st.session_profiles.values():
                if not isinstance(profile,dict):
                    continue
                for archived in profile.get("sessions",[]):
                    if (isinstance(archived,dict)
                            and archived.get("status") in ("STOP_WIN","STOP_LOSS")
                            and archived.get("saved") is False):
                        archived["saved"]=True
            st.session_id=data.get("session_id")
            st.session_started_at=data.get("session_started_at")
            st.session_status=str(data.get("session_status") or ("PAUSED" if st.history else "IDLE"))
            st.post_loss_waiting=bool(data.get("post_loss_waiting",False))
            st.post_loss_required=int(data.get("post_loss_required",0) or 0)
            st.post_loss_wins=int(data.get("post_loss_wins",0) or 0)
            st.post_loss_advanced_level=int(data.get("post_loss_advanced_level",0) or 0)
            st.post_loss_started_at=float(data.get("post_loss_started_at",0) or 0)
            _restore_post_loss_timeframes(st,data)
            st.nexus_results_seen=set(data.get("nexus_results_seen") or [])
            st.seen=set(data.get("seen") or [])
            st.recovery_cycles=int(data.get("recovery_cycles",0) or 0)
            if data.get("recovery_cycles_version") != 2 and st.history:
                # Migrate the former cumulative count without changing debt,
                # session results or whether the user has enabled the Bot.
                st.recovery_cycles=0
                if st.config.loss_recovery_pct>0 and st.accumulated_loss>0:
                    for trade in st.history:
                        if trade.get("result") != "LOSS":
                            break
                        st.recovery_cycles+=1
            st.broker=str(data.get("broker") or "IQ Option")
            st.execution=data.get("execution")
            uncertain=st.execution and st.execution.get("stage") in ("ENVIANDO_ORDEM","ORDEM_RESULTADO")
            st.enabled=bool(data.get("enabled",False)) and not uncertain
            if uncertain:
                st.session_status="PAUSED"
                st.status="ORDEM SEM CONFIRMAÇÃO APÓS REINÍCIO • confira na corretora"
    except FileNotFoundError:
        pass
    except Exception as exc:
        log.exception("CONFIG_RESTORE_ERROR")
        raise RuntimeError("User state unreadable; refusing to start") from exc

def bind_executor(executor):
    state.executor=executor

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

def _archive_current_session(reason, saved=True):
    uncertain=state.execution if state.execution and state.execution.get("stage") in ("ENVIANDO_ORDEM","ORDEM_RESULTADO") else None
    if not state.history and not uncertain:
        return
    sid=state.session_id or str(uuid.uuid4())
    if any(x.get("id")==sid for x in state.sessions):
        return
    same_day=sum(1 for x in state.sessions if x.get("date")==_session_date(state.session_started_at))
    state.sessions.insert(0,{
        "id":sid,"date":_session_date(state.session_started_at),"number":same_day+1,
        "started_at":state.session_started_at,"ended_at":time.time(),"status":reason,
        "profit":state.day_profit,"trades":list(state.history),"saved":bool(saved),
        "unconfirmed_execution":uncertain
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
    state.post_loss_by_timeframe={}
    state.post_loss_waiting=False
    state.post_loss_required=0
    state.post_loss_wins=0
    state.post_loss_advanced_level=0
    state.post_loss_started_at=0.0
    state.recovery_cycles=0
    state.recovery_chunk=0.0
    state.recovery_target=None
    state.recovery_wins_remaining=0

def _empty_post_loss():
    return {"waiting":False,"required":0,"wins":0,"advanced_level":0,"started_at":0.0}

def _post_loss_bucket(expiry):
    return state.post_loss_by_timeframe.setdefault(expiry,_empty_post_loss())

def _sync_post_loss_summary(st=None):
    st=st if st is not None else state
    active=[v for v in st.post_loss_by_timeframe.values() if v["waiting"]]
    st.post_loss_waiting=bool(active)
    st.post_loss_required=sum(v["required"] for v in active)
    st.post_loss_wins=sum(v["wins"] for v in active)
    st.post_loss_started_at=min((v["started_at"] for v in active),default=0.0)
    st.post_loss_advanced_level=max((v["advanced_level"] for v in st.post_loss_by_timeframe.values()),default=0)

def _restore_post_loss_timeframes(st,data):
    saved=data.get("post_loss_by_timeframe")
    if isinstance(saved,dict):
        st.post_loss_by_timeframe={tf:{**_empty_post_loss(),**saved[tf]} for tf in ("M1","M5") if isinstance(saved.get(tf),dict)}
    else:
        # Attribute the legacy shared wait only to the executed loss that began it.
        # Restart observed wins because old wins may belong to the other timeframe.
        latest=next((h for h in st.history if h.get("result")=="LOSS"),None)
        tf=(latest or {}).get("signal",{}).get("expiry")
        st.post_loss_by_timeframe={}
        if tf in ("M1","M5"):
            v=_empty_post_loss()
            v.update(waiting=st.post_loss_waiting,required=st.post_loss_required,
                     advanced_level=st.post_loss_advanced_level,started_at=st.post_loss_started_at)
            st.post_loss_by_timeframe[tf]=v
    _sync_post_loss_summary(st)

def _post_loss_required_after_loss(expiry):
    mode=state.config.post_loss_mode
    if mode=="OFF": return 0
    if mode in ("W1","W2","W3"): return int(mode[1])
    bucket=_post_loss_bucket(expiry)
    sequence=(2,4,6)
    index=max(0,int(bucket["advanced_level"]))
    bucket["advanced_level"]=(index+1)%len(sequence)
    return sequence[index%len(sequence)]

def _begin_post_loss_wait(expiry):
    required=_post_loss_required_after_loss(expiry)
    bucket=_post_loss_bucket(expiry)
    bucket.update(waiting=required>0,required=required,wins=0,
                  started_at=time.time() if required else 0.0)
    _sync_post_loss_summary()
    if bucket["waiting"]: state.status=_post_loss_status()

def _post_loss_status():
    waits=[f'{tf}: AGUARDANDO {max(0,v["required"]-v["wins"])} WINS DO NEXUS PÓS LOSS'
           for tf,v in state.post_loss_by_timeframe.items() if v["waiting"]]
    return " • ".join(waits) or "AGUARDANDO SINAL DO NEXUS"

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

def _post_binary_execution_result(payload):
    if not BINARY_RESULT_URL or not INGEST_TOKEN:
        raise RuntimeError("Binary result callback is not configured")
    request=Request(
        BINARY_RESULT_URL,
        data=json.dumps(payload,ensure_ascii=False).encode("utf-8"),
        headers={"Authorization":f"Bearer {INGEST_TOKEN}","Content-Type":"application/json"},
        method="POST",
    )
    with urlopen(request,timeout=6) as response:
        raw=response.read(4096)
        if response.status<200 or response.status>=300:
            raise RuntimeError(f"Binary result callback HTTP {response.status}")
        return json.loads(raw.decode("utf-8") or "{}")


async def _notify_binary_execution_result(signal:Signal,label:str):
    result_label="WIN" if str(label).startswith("WIN") else "LOSS" if str(label)=="LOSS" else ""
    if not result_label:
        return
    signal_id=str(signal.signal_id or "").strip()
    entry_at=0
    for part in reversed(signal_id.split("-")):
        if part.isdigit() and len(part)>=12:
            entry_at=int(part)
            break
    if not entry_at:
        entry_at=int(_target(signal.time)*1000)
    payload={
        "uid":str(state.uid or ""),
        "signal_id":signal_id,
        "pair":signal.pair,
        "direction":signal.direction,
        "expiry":signal.expiry,
        "market":signal.market,
        "engine":signal.engine,
        "result":result_label,
        "entry_at":entry_at,
        "broker":state.broker,
    }
    if not state.uid or not signal_id:
        log.error("BINARY_EXECUTION_RESULT_RELAY_SKIPPED missing_uid_or_signal_id")
        return
    for attempt in range(3):
        try:
            response=await asyncio.to_thread(_post_binary_execution_result,payload)
            log.warning("BINARY_EXECUTION_RESULT_RELAY_OK uid_hash=%s signal_id=%s result=%s push_sent=%s",
                        hashlib.sha256(str(state.uid).encode()).hexdigest()[:12],signal_id,result_label,response.get("pushSent",0))
            return
        except Exception:
            if attempt==2:
                log.exception("BINARY_EXECUTION_RESULT_RELAY_FAILED uid_hash=%s signal_id=%s result=%s",
                              hashlib.sha256(str(state.uid).encode()).hexdigest()[:12],signal_id,result_label)
            else:
                await asyncio.sleep(0.5*(attempt+1))


def _balance_api(executor):
    api=getattr(executor,"api",None)
    getter=getattr(api,"get_balance",None)
    if callable(getter):
        return api,getter
    # Exnova wraps the underlying broker SDK in adapter.api.api.
    nested=getattr(api,"api",None)
    getter=getattr(nested,"get_balance",None)
    if callable(getter):
        return nested,getter
    return api,None


async def _broker_balance():
    if state.executor is None: return None
    try:
        # IQ Option's SDK keeps balance_id globally; its adapter must select
        # the owning user's account and read the balance atomically.
        adapter_getter=getattr(state.executor,"get_balance",None)
        if state.broker=="IQ Option" and callable(adapter_getter):
            raw=await adapter_getter(state.config.mode)
        else:
            ensure=getattr(state.executor,"ensure_connected",None)
            if callable(ensure):
                await ensure(state.config.mode)
            api,getter=_balance_api(state.executor)
            if not callable(getter): return None
            raw=await asyncio.to_thread(getter)
        value=round(float(raw),2)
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
    if not await _authorized_to_trade():
        return
    if _post_loss_bucket(s.expiry)["waiting"]:
        state.status=_post_loss_status()
        log.info("SIGNAL_SKIPPED_POST_LOSS required=%s wins=%s", state.post_loss_required, state.post_loss_wins)
        return
    reason=_blocked(s)
    if reason:
        state.status=f"SINAL BLOQUEADO PELAS REGRAS • {reason}"
        return
    if state.executor is None: raise RuntimeError("Executor da corretora não configurado")
    # The Nexus Binary is the source of truth: never invert CALL/PUT.
    # Keep the original direction unchanged for entry and every Gale leg.
    source_direction=s.direction
    direction_inverted=False
    # Execution-only: the Nexus Binary has already approved this signal and
    # applied its configured payout policy. Never fetch or gate payout here.
    state.execution={"stage":"PREPARANDO_ORDEM","signal":s.model_dump(),"at":time.time()}
    _persist_config()
    log.warning("EXECUTION %s", json.dumps(state.execution, ensure_ascii=False))
    balance_before=await _broker_balance()
    value=await _entry_amount(0); legs=[]; result=None
    for level in range(c.gale_level+1):
        # Stop and revocation may arrive while payout/balance/order results are
        # pending. No later leg is submitted without a current authorization.
        if not state.enabled or not await _authorized_to_trade():
            if not legs:
                state.execution=None
                _persist_config()
                return
            break
        state.status=("EXECUTANDO ENTRADA" if level==0 else f"EXECUTANDO G{level}")
        state.execution={"stage":"ENVIANDO_ORDEM","signal":s.model_dump(),"level":level,"amount":value,"at":time.time()}
        _persist_config()
        log.warning("EXECUTION %s", json.dumps(state.execution, ensure_ascii=False))
        broker_args={}
        if state.broker=="Safirion":
            duration=300 if s.expiry=="M5" else 60
            broker_args["expires_at"]=int(_target(s.time)+1)+duration*(level+1)
        result=await state.executor.order_and_result(
            mode=c.mode, asset=s.pair, direction=s.direction.lower(), amount=value,
            expiration=5 if s.expiry=="M5" else 1, operation_type=s.operationType, **broker_args)
        state.execution={"stage":"ORDEM_RESULTADO","signal":s.model_dump(),"level":level,"amount":value,"result":result,"at":time.time()}
        _persist_config()
        log.warning("EXECUTION %s", json.dumps(state.execution, ensure_ascii=False))
        legs.append({"level":level,"amount":value,**result})
        if result["win"] or result.get("draw"): break
        value=round(value*c.gale_multiplier,2)
    # Normalize every leg to NET P/L for the complete operation cycle.
    # Some broker adapters report a losing leg as profit=0 even though the stake
    # was debited. A lost entry/Gale must therefore count as -amount.
    # Winning adapters already return the net profit of that winning leg.
    leg_profits=[]
    for x in legs:
        if x.get("draw"):
            leg_profits.append(0.0)
        elif bool(x.get("win")):
            leg_profits.append(float(x.get("profit",0) or 0))
        else:
            raw=float(x.get("profit",0) or 0)
            leg_profits.append(raw if raw<0 else -float(x.get("amount",0) or 0))
    profit=round(sum(leg_profits),2)
    win=bool(result and result["win"])
    draw=bool(result and result.get("draw") and profit==0)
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
                state.recovery_cycles=0
                state.recovery_wins_remaining=max(1,state.recovery_wins_remaining-1)
            elif profit<0:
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
    # A successful operation (direct or Gale) ends the consecutive-loss
    # streak even when its net profit has not cleared the recovery deficit.
    if win:
        state.recovery_cycles=0
    label=("WIN" if len(legs)==1 else f"WIN G{len(legs)-1}") if win else ("DRAW" if draw else "LOSS")
    # A LOSS never changes the direction of subsequent Nexus Binary signals.
    state.status=label
    state.execution={"stage":"FINALIZADO","signal":s.model_dump(),"result":label,"profit":profit,"at":time.time()}
    log.warning("EXECUTION %s", json.dumps(state.execution, ensure_ascii=False))
    result_ts=time.time()
    state.history.insert(0,{"id":str(uuid.uuid4()),"ts":result_ts,"signal":s.model_dump(),
                            "mode":c.mode,"result":label,"profit":profit,"legs":legs,
                            "source_direction":source_direction,"direction_inverted":False})
    if win:
        if c.post_loss_mode=="ADVANCED":
            _post_loss_bucket(s.expiry)["advanced_level"]=0
            _sync_post_loss_summary()
    elif not draw:
        _begin_post_loss_wait(s.expiry)
    _persist_config()
    # O push do Nexus Binary só é solicitado depois que order_and_result()
    # confirmou o retorno final da corretora para esta operação.
    task=asyncio.create_task(_notify_binary_execution_result(s,label))
    _binary_result_tasks.add(task)
    task.add_done_callback(_binary_result_tasks.discard)
    if not win and c.max_recovery_cycles and state.recovery_cycles>=c.max_recovery_cycles and state.accumulated_loss>0:
        state.enabled=False
        state.queue.clear()
        state.session_status="RECOVERY_LIMIT"
        state.status=f"LIMITE DE CICLOS SEGUIDOS ATINGIDO • {state.recovery_cycles}/{c.max_recovery_cycles}"
        log.warning("RECOVERY_LIMIT consecutive=%s limit=%s",state.recovery_cycles,c.max_recovery_cycles)
        _persist_config()
        return
    if c.stop_win and state.day_profit>=c.stop_win:
        state.enabled=False
        state.session_status="STOP_WIN"
        _archive_current_session("STOP_WIN", saved=False)
        _persist_config()
        await _push_stop("STOP_WIN")
    elif c.stop_loss and state.day_profit<=-c.stop_loss:
        state.enabled=False
        state.session_status="STOP_LOSS"
        _archive_current_session("STOP_LOSS", saved=False)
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
            adapter_execution=getattr(state.executor,"execution",{}) if state.executor is not None else {}
            submission_uncertain=bool(adapter_execution.get("submitted",True))
            if (state.execution and state.execution.get("stage") in ("ENVIANDO_ORDEM","ORDEM_RESULTADO")
                    and submission_uncertain):
                # The broker request may have reached IQ Option. Never retry it
                # automatically: the user must verify the order first.
                state.enabled=False
                state.session_status="PAUSED"
                state.status="ORDEM SEM CONFIRMAÇÃO • confira na corretora"
                state.execution={**state.execution,"error":str(e),"broker_stage":adapter_execution.get("stage")}
            else:
                # Failures before submission are not uncertain orders. Surface
                # the actual cause instead of reporting a false confirmation timeout.
                state.status=f"ERRO DE EXECUÇÃO • {e}"
                state.execution={"stage":"ERRO","error":str(e),"broker_stage":adapter_execution.get("stage"),
                                 "submitted":False,"at":time.time()}
            _persist_config()
            log.exception("EXECUTION_ERROR %s", e)
            await asyncio.sleep(1)

def ensure_worker():
    if state.worker is None or state.worker.done():
        state.worker=asyncio.create_task(_worker())


async def _authorized_to_trade():
    if time.time()<state.auth_until:
        return True
    async with state.auth_lock:
        if time.time()<state.auth_until:
            return True
        state.auth_until=0
        if AUTH_VALIDATOR is not None:
            try:
                if await AUTH_VALIDATOR(state.uid):
                    return True
            except Exception:
                log.warning("NEXUS_ACCESS_REFRESH_FAILED uid_hash=%s",
                            hashlib.sha256(state.uid.encode()).hexdigest()[:12])
    state.status="AGUARDANDO VALIDAÇÃO DA CONTA NEXUS"
    return False

@router.post("/signal")
async def receive_signal(s:Signal, authorization:Optional[str]=Header(default=None)):
    if not INGEST_TOKEN:
        raise HTTPException(503,"Ingestão de sinais não configurada")
    if not hmac.compare_digest(authorization or "",f"Bearer {INGEST_TOKEN}"):
        raise HTTPException(401,"Token de sinal inválido")
    async def deliver(uid):
        with use_user(uid):
            if not state.enabled or state.executor is None:
                return 0
            if not getattr(state.executor,"email",None) or not getattr(state.executor,"password",None):
                state.status="CONECTE A CORRETORA PARA EXECUTAR"
                return 0
            try:
                if not await _authorized_to_trade():
                    return 0
                decision=await _receive_signal_for_user(s)
                return int(bool(decision.get("queued")))
            except Exception:
                log.exception("SIGNAL_FANOUT_FAILED uid_hash=%s",hashlib.sha256(uid.encode()).hexdigest()[:12])
                return 0
    # A slow/revoked account cannot stall another user's signal delivery.
    limit=asyncio.Semaphore(8)
    async def bounded(uid):
        async with limit:
            return await deliver(uid)
    queued=sum(await asyncio.gather(*(bounded(uid) for uid in tuple(user_states))))
    return {"ok":True,"queued_users":queued}

async def _receive_signal_for_user(s:Signal):
    ensure_worker()
    key=s.signal_id or f"{s.pair}|{s.direction}|{s.time}|{s.expiry}|{s.operationType}"
    log.warning("SIGNAL_RECEIVED %s", json.dumps(s.model_dump(), ensure_ascii=False))
    if s.market != state.config.market:
        log.info("SIGNAL_IGNORED market=%s selected_market=%s",s.market,state.config.market)
        return {"ok":True,"queued":False,"ignored":True}
    if s.engine == "H1_RETEST":
        enabled = state.config.h1_retest_m1 if s.expiry == "M1" else state.config.h1_retest_m5
        if not enabled:
            log.info("SIGNAL_IGNORED engine=H1_RETEST timeframe=%s disabled",s.expiry)
            return {"ok":True,"queued":False,"ignored":True}
    elif state.config.timeframe!="AMBOS" and s.expiry!=state.config.timeframe:
        log.info("SIGNAL_IGNORED timeframe=%s selected_timeframe=%s",s.expiry,state.config.timeframe)
        return {"ok":True,"queued":False,"ignored":True}
    state.last_signal=s.model_dump()
    if key in state.seen:
        state.last_signal_decision={"queued":False,"duplicate":True,"reason":"sinal duplicado","at":time.time()}
        log.warning("SIGNAL_DECISION %s", json.dumps(state.last_signal_decision, ensure_ascii=False))
        return {"ok":True,**state.last_signal_decision}
    state.seen.add(key)
    if len(state.seen)>5000:
        state.seen=set(list(state.seen)[-2000:])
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
    _persist_config()
    state.status=f"SINAL RECEBIDO • ENTRADA ÀS {s.time}"
    state.last_signal_decision={"queued":True,"reason":None,"target":target,"at":time.time()}
    log.warning("SIGNAL_DECISION %s", json.dumps(state.last_signal_decision, ensure_ascii=False))
    return {"ok":True,**state.last_signal_decision}

@router.put("/config")
async def set_config(c:BotConfig):
    if state.enabled or (state.execution and state.execution.get("stage") not in (None,"FINALIZADO","ERRO")):
        raise HTTPException(409,"Desative o Bot e aguarde a operação antes de alterar configurações")
    state.config=c
    _persist_config()
    log.warning("CONFIG_UPDATED mode=%s market=%s timeframe=%s entry_mode=%s amount=%s percent=%s min_payout=%s stop_win=%s stop_loss=%s",
                c.mode,c.market,c.timeframe,c.entry_mode,c.entry_amount,c.entry_percent,c.min_payout,c.stop_win,c.stop_loss)
    return {"ok":True,"config":c}

class NexusResult(BaseModel):
    signal_id: str
    engine: Literal["STANDARD","H1_RETEST"] = "STANDARD"
    result: Literal["WIN_DIRECT","WIN_G1","WIN_G2","LOSS","DRAW"]
    pair: Optional[str]=None
    expiry: Optional[Literal["M1","M5"]]=None
    market: Optional[Literal["MERCADO","OTC"]]=None

@router.post("/nexus-result")
async def receive_nexus_result(r:NexusResult, authorization:Optional[str]=Header(default=None)):
    if not INGEST_TOKEN:
        raise HTTPException(503,"Ingestão de resultados não configurada")
    if not hmac.compare_digest(authorization or "",f"Bearer {INGEST_TOKEN}"):
        raise HTTPException(401,"Token de resultado inválido")
    updated=0
    for uid in tuple(user_states):
        with use_user(uid):
            if state.post_loss_waiting:
                try:
                    result=await _receive_nexus_result_for_user(r)
                    updated+=int(not result.get("ignored",False) and not result.get("duplicate",False))
                except Exception:
                    log.exception("RESULT_FANOUT_FAILED uid_hash=%s",hashlib.sha256(uid.encode()).hexdigest()[:12])
    return {"ok":True,"updated_users":updated}

async def _receive_nexus_result_for_user(r:NexusResult):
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
    # A result is valid only for a signal this account actually received.
    # Do not re-check today's market/timeframe/H1 toggles: the user may have
    # changed settings while the already accepted broker order was running.
    if key not in state.seen:
        return {"ok":True,"ignored":True,"reason":"signal_not_received"}
    if key in state.nexus_results_seen:
        return {"ok":True,"duplicate":True}
    expiry=r.expiry
    if expiry not in ("M1","M5"):
        expiry=next((tf for tf in ("M1","M5")
                     if key.startswith(f"OP-{tf}:") or f"PRICE_ACTION:{tf}:" in key),None)
    if expiry not in ("M1","M5"):
        return {"ok":True,"ignored":True,"reason":"missing_timeframe"}
    state.nexus_results_seen.add(key)
    bucket=_post_loss_bucket(expiry)
    if not bucket["waiting"]:
        _persist_config()
        return {"ok":True,"waiting":False}
    if bucket["started_at"] and signal_ts and signal_ts<=bucket["started_at"]:
        _persist_config()
        return {"ok":True,"ignored":True,"reason":"signal_before_post_loss"}
    if r.result in ("WIN_DIRECT","WIN_G1","WIN_G2"):
        bucket["wins"]+=1
        if bucket["wins"]>=bucket["required"]:
            bucket.update(waiting=False,required=0,wins=0,started_at=0.0)
    elif r.result in ("LOSS","DRAW"):
        bucket["wins"]=0
    _sync_post_loss_summary()
    state.status=_post_loss_status()
    _persist_config()
    return {"ok":True,"expiry":expiry,"waiting":bucket["waiting"],
            "required":bucket["required"],"wins":bucket["wins"]}


class StartRequest(BaseModel):
    action: Literal["auto","continue","new"]="auto"

def _uncertain_execution():
    return bool(state.execution and state.execution.get("stage") in ("ENVIANDO_ORDEM","ORDEM_RESULTADO"))

def _can_reset_uncertain():
    if not _uncertain_execution(): return False
    # A deployment can interrupt the adapter while the broker order is already
    # open. Wait for the actual timeframe and current Gale level to expire,
    # plus a settlement buffer; do not impose the same 7-minute wait on M1.
    signal=state.execution.get("signal") or {}
    expiry=str(signal.get("expiry") or "M5").upper()
    duration=60 if expiry=="M1" else 300
    try:
        level=max(0,int(state.execution.get("level",0) or 0))
    except (TypeError,ValueError):
        level=0
    submitted_at=float(state.execution.get("at",0) or 0)
    safe_after=duration*(level+1)+30
    return submitted_at>0 and time.time()-submitted_at>=safe_after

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
    if _uncertain_execution():
        raise HTTPException(409,"Ordem anterior sem confirmação; confira na corretora e zere a sessão após a expiração")
    if state.executor is None: raise HTTPException(503,"Executor da corretora não configurado")
    if not getattr(state.executor,"email",None) or not getattr(state.executor,"password",None):
        raise HTTPException(503,"Conecte a corretora antes de ativar o Bot")
    # The UI's broker connect/reconnect step has already authenticated the
    # selected account. Avoid repeating a network handshake on every start.
    # Reconnect only when the adapter is not demonstrably ready for this mode.
    connected=(getattr(state.executor,"connected",False)
               and getattr(state.executor,"mode",state.config.mode)==state.config.mode)
    if not connected:
        try:
            await state.executor.ensure_connected(state.config.mode)
        except Exception as exc:
            raise HTTPException(503,"Não foi possível reconectar a corretora") from exc
    ensure_worker()
    # REAL balance was fetched freshly by broker connect/reconnect. Reuse that
    # verified value instead of issuing a second slow balance request here.
    live_balance=state.broker_balance
    if state.config.mode=="real":
        if live_balance is None or live_balance < 0:
            live_balance=await _broker_balance()
        if live_balance is None or live_balance < 0:
            raise HTTPException(503,"Não foi possível consultar o saldo atual da corretora")
        state.broker_balance=round(float(live_balance),2)

    # Every broker/account/mode owns its own session profile. A paused profile
    # is resumed only after an explicit user decision; a new profile starts clean.
    resumable=state.session_status in ("PAUSED","RECOVERY_LIMIT") and bool(state.session_id)
    legacy_paused=bool(state.session_id and not state.enabled
                       and state.session_status not in ("IDLE","STOP_WIN","STOP_LOSS"))
    if resumable or legacy_paused:
        if body.action=="auto":
            raise HTTPException(409,"SESSION_DECISION_REQUIRED")
        if body.action=="new":
            _new_session()
            if live_balance is not None: state.broker_balance=round(float(live_balance),2)
        else:
            state.session_status="ACTIVE"
    elif state.session_status in ("STOP_WIN","STOP_LOSS"):
        if body.action!="new":
            raise HTTPException(409,"NEW_SESSION_CONFIRMATION_REQUIRED")
        _new_session()
        if live_balance is not None: state.broker_balance=round(float(live_balance),2)
    elif not state.session_id:
        _new_session()
        if live_balance is not None: state.broker_balance=round(float(live_balance),2)
    else:
        state.session_status="ACTIVE"
    state.enabled=True
    state.status="AGUARDANDO SINAL DO NEXUS"
    state.queue.clear(); state.last_signal=None; state.last_signal_decision=None; state.execution=None
    _persist_config()
    log.warning("BOT_STARTED mode=%s market=%s timeframe=%s session=%s",state.config.mode,state.config.market,state.config.timeframe,state.session_id)
    return {"ok":True,"enabled":True,"session_status":state.session_status,"session_id":state.session_id}



@router.post("/session/{session_id}/save")
def save_archived_session(session_id:str):
    item=next((x for x in state.sessions if str(x.get("id"))==session_id),None)
    if item is None: raise HTTPException(404,"Sessão não encontrada")
    item["saved"]=True
    _persist_config()
    return {"ok":True,"session_id":session_id}

@router.delete("/session/{session_id}")
def delete_archived_session(session_id:str):
    before=len(state.sessions)
    state.sessions=[x for x in state.sessions if str(x.get("id"))!=session_id]
    if len(state.sessions)==before: raise HTTPException(404,"Sessão não encontrada")
    # Renumber remaining archived sessions consecutively within each date.
    # Number sessions by occurrence: earliest start of each date is Session 1.
    by_day={}
    for item in state.sessions:
        by_day.setdefault(str(item.get("date") or ""),[]).append(item)
    for day,items in by_day.items():
        items.sort(key=lambda x: float(x.get("started_at") or x.get("ended_at") or 0))
        for number,item in enumerate(items,1):
            item["number"]=number
    _persist_config()
    return {"ok":True,"session_id":session_id}

@router.post("/stop")
async def stop():
    state.enabled=False; state.queue.clear(); state.status="BOT DESATIVADO"
    if state.session_status=="ACTIVE":
        state.session_status="PAUSED"
    _persist_config()
    return {"ok":True,"enabled":False,"session_status":state.session_status}

@router.post("/session/reset-demo")
async def reset_demo_session():
    if state.config.mode!="demo":
        raise HTTPException(403,"Zerar sessão DEMO está disponível somente em DEMO")
    if state.execution and state.execution.get("stage") not in (None,"FINALIZADO") and not _can_reset_uncertain():
        raise HTTPException(409,"Aguarde a operação atual terminar")
    state.enabled=False
    _archive_current_session("RESET_DEMO",saved=True)
    _new_session()
    state.session_status="IDLE"
    state.status="BOT DESATIVADO"
    _persist_config()
    return {"ok":True}

@router.post("/session/reset-real")
async def reset_real_session():
    if state.config.mode!="real":
        raise HTTPException(403,"Zerar sessão REAL está disponível somente em REAL")
    if state.enabled:
        raise HTTPException(409,"Desative o BOT antes de zerar a sessão")
    uncertain_expired=_uncertain_execution() and _can_reset_uncertain()
    if state.execution and state.execution.get("stage") not in (None,"FINALIZADO","ERRO") and not uncertain_expired:
        raise HTTPException(409,"Aguarde a operação atual terminar")
    # An expired, unconfirmed order must not remain a permanent activation lock.
    # Archive the unresolved execution for audit, clear only the active execution,
    # and let the next REAL activation obtain a fresh broker balance.
    if uncertain_expired:
        _archive_current_session("RESET_REAL",saved=True)
        _new_session()
        state.session_status="IDLE"
        state.status="BOT DESATIVADO"
        _persist_config()
        return {"ok":True,"broker_balance":state.broker_balance,
                "broker_account_key":state.broker_account_key,"session_id":state.session_id,
                "expired_execution_cleared":True}
    if (str(state.broker).strip().casefold()=="safirion"
            and (not getattr(state.executor,"email",None) or not getattr(state.executor,"password",None))):
        raise HTTPException(409,"As credenciais da Safirion não estão carregadas. Abra Ajustes e reconecte sua conta.")
    current_balance=await _broker_balance()
    if current_balance is None or current_balance < 0:
        raise HTTPException(503,"Não foi possível consultar o saldo atual da corretora. Reconecte a corretora e tente novamente.")
    _archive_current_session("RESET_REAL",saved=True)
    _new_session()
    state.broker_balance=round(float(current_balance),2)
    # Fica pausada até o usuário ativar o BOT. Ao ativar, esta mesma sessão
    # começa com o saldo real capturado no reset; desligar/ligar depois não zera.
    state.session_status="IDLE"
    state.status="BOT DESATIVADO"
    _persist_config()
    return {"ok":True,"broker_balance":state.broker_balance,"broker_account_key":state.broker_account_key,"session_id":state.session_id}

async def _refresh_panel_balance(executor,api,account_key,session_id,balance,execution):
    # The displayed balance belongs to a specific broker login, not merely to
    # the adapter object (which is reused when the same broker changes account).
    try:
        if state.broker=="IQ Option":
            getter=getattr(executor,"get_balance",None)
            if not callable(getter): return
            value=round(float(await getter("real")),2)
        else:
            ensure=getattr(executor,"ensure_connected",None)
            if callable(ensure): await ensure("real")
            balance_api,getter=_balance_api(executor)
            if not callable(getter): return
            value=round(float(await asyncio.to_thread(getter)),2)
        if (state.executor is not executor or getattr(executor,"api",None) is not api
                or state.broker_account_key!=account_key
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
    if state.config.mode!="real" or not state.enabled or state.executor is None:return
    if state.balance_refresh_task is not None and not state.balance_refresh_task.done():return
    if time.monotonic()-state.balance_refresh_at<5:return
    if state.execution and state.execution.get("stage") not in (None,"FINALIZADO","ERRO"):return
    api=getattr(state.executor,"api",None)
    if state.broker=="IQ Option":
        can_read=callable(getattr(state.executor,"get_balance",None))
    else:
        _,getter=_balance_api(state.executor)
        can_read=callable(getter)
    if getattr(state.executor,"mode","real")!="real" or not can_read:return
    state.balance_refresh_at=time.monotonic()
    state.balance_refresh_task=asyncio.create_task(_refresh_panel_balance(
        state.executor,api,state.broker_account_key,state.session_id,state.broker_balance,state.execution))

@router.get("/state")
async def get_state(session_date: Optional[str]=None):
    _schedule_panel_balance_refresh()
    if session_date:
        try:
            requested_date=datetime.strptime(session_date,"%Y-%m-%d").strftime("%d/%m/%Y")
        except ValueError as exc:
            raise HTTPException(422,"Data inválida. Use YYYY-MM-DD") from exc
        saved_sessions=[item for item in state.sessions if item.get("date")==requested_date]
    else:
        saved_sessions=state.sessions[:100]
    return {"enabled":state.enabled,"status":state.status,"config":state.config,"broker":state.broker,"broker_balance":state.broker_balance,
            "day_profit":state.day_profit,"accumulated_loss":state.accumulated_loss,
            "queue":len(state.queue),"queue_items":[{"signal":x["signal"].model_dump(),"target":x["target"]} for x in state.queue[:10]],
            "last_signal":state.last_signal,"last_signal_decision":state.last_signal_decision,
            "execution":state.execution,
            "history":state.history[:100],
            "sessions":saved_sessions,
            "session_id":state.session_id,"session_started_at":state.session_started_at,
            "session_status":state.session_status,
            "post_loss_by_timeframe":state.post_loss_by_timeframe,
            "m1_direction_policy":"EXACT_NEXUS_SIGNAL_DIRECTION",
            "post_loss_waiting":state.post_loss_waiting,"post_loss_required":state.post_loss_required,
            "post_loss_wins":state.post_loss_wins,"post_loss_advanced_level":state.post_loss_advanced_level,
            "recovery_cycles":state.recovery_cycles,"recovery_target":state.recovery_target,"recovery_wins_remaining":state.recovery_wins_remaining}




