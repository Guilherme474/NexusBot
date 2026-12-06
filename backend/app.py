"""NEXUS Bot API: one authenticated Firebase account per runtime and vault."""
import asyncio
import hashlib
import json
import math
import os
import time
import threading
from pathlib import Path
from typing import Literal

from cryptography.fernet import Fernet
from fastapi import FastAPI, HTTPException, Request, Query
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import cloud_engine
from cloud_engine import (router as cloud_router, bind_executor, current_state,
                          ensure_worker, load_all_states, state, use_user, user_dir, user_states,
                          _persist_config, activate_session_profile)
from iq_option.main import Adapter as IQAdapter
from exnova_adapter import Adapter as ExnovaAdapter
from bullex_adapter import Adapter as BullexAdapter
from safirion_adapter import Adapter as SafirionAdapter
from quotex_adapter import QuotexAdapter
from nexus_auth import authenticated_uid, exchange_refresh_token
from quotex_transport import QuotexTransport, QuotexProtocolError

app=FastAPI(title="NEXUS BOT Cloud", version="12.0")
app.include_router(cloud_router)
LEGACY_CREDENTIALS_FILE=Path(os.getenv("NEXUS_CREDENTIALS_FILE", "/tmp/nexus_broker_credentials.enc"))
CREDENTIALS_KEY=os.getenv("NEXUS_CREDENTIALS_KEY", "").encode()
BROKERS={"iqoption":("IQ Option",IQAdapter),"exnova":("Exnova",ExnovaAdapter),
         "bullex":("Bullex",BullexAdapter),"safirion":("Safirion",SafirionAdapter),
         "quotex":("Quotex",QuotexAdapter)}
_restoration_task=None

# Read-only Quotex market-data sessions are isolated by authenticated NEXUS UID.
# SSIDs remain in process memory only and are never written to the credential vault.
_quotex_sessions={}
_quotex_guard=threading.RLock()


def _cipher():
    if not CREDENTIALS_KEY:
        raise HTTPException(503, "Cofre de credenciais não configurado")
    try:
        return Fernet(CREDENTIALS_KEY)
    except ValueError as exc:
        raise HTTPException(503, "Cofre de credenciais inválido") from exc


def _vault_path():
    return Path(user_dir(current_state().uid)) / "credentials.enc"


def _cloud_session_path():
    return Path(user_dir(current_state().uid)) / "cloud_session.enc"


def _load_cloud_session():
    path=_cloud_session_path()
    if not path.exists(): return None
    try:
        data=json.loads(_cipher().decrypt(path.read_bytes()))
        if data.get("uid")!=state.uid or not isinstance(data.get("refresh_token"),str):
            raise ValueError("NEXUS session owner mismatch")
        return data["refresh_token"]
    except Exception as exc:
        raise HTTPException(503,"Sessão NEXUS salva indisponível; execução bloqueada") from exc


def _save_cloud_session(refresh_token):
    path=_cloud_session_path()
    path.parent.mkdir(parents=True,mode=0o700,exist_ok=True)
    tmp=path.with_suffix(".tmp")
    try:
        payload=json.dumps({"uid":state.uid,"refresh_token":refresh_token}).encode()
        with open(tmp,"wb") as fh:
            os.chmod(tmp,0o600)
            fh.write(_cipher().encrypt(payload))
            fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp,path)
    except Exception as exc:
        raise HTTPException(503,"Falha ao salvar a sessão NEXUS") from exc


async def _validate_cloud_session(uid):
    with use_user(uid):
        refresh_token=_load_cloud_session()
        if not refresh_token: return False
        new_token,expiry=await exchange_refresh_token(refresh_token,uid)
        if new_token!=refresh_token:
            _save_cloud_session(new_token)
        state.auth_until=min(float(expiry),time.time()+60)
        if state.status=="AGUARDANDO VALIDAÇÃO DA CONTA NEXUS":
            state.status="AGUARDANDO SINAL DO NEXUS"
        return True


cloud_engine.AUTH_VALIDATOR=_validate_cloud_session


def _credential_store():
    path=_vault_path()
    if not path.exists():
        return {}
    try:
        data=json.loads(_cipher().decrypt(path.read_bytes()).decode())
        if not isinstance(data,dict):
            raise ValueError("invalid credential store")
        return data
    except Exception as exc:
        raise HTTPException(503, "Credenciais salvas indisponíveis; acesso bloqueado") from exc


def _save_credentials(broker,email,password,replace_unreadable=False):
    path=_vault_path()
    unreadable=False
    try:
        store=_credential_store()
    except HTTPException:
        if not replace_unreadable:
            raise
        # Only an explicit, successful broker login may replace an unreadable
        # vault. The original encrypted bytes are retained as a backup.
        store={}
        unreadable=True
    store[broker]={"email":email,"password":password}
    path.parent.mkdir(parents=True,mode=0o700,exist_ok=True)
    tmp=path.with_suffix(".tmp")
    backup=None
    try:
        with open(tmp,"wb") as fh:
            os.chmod(tmp,0o600)
            fh.write(_cipher().encrypt(json.dumps(store).encode()))
            fh.flush(); os.fsync(fh.fileno())
        if unreadable and path.exists():
            backup=path.with_name(f"{path.name}.unreadable-{time.time_ns()}.bak")
            os.replace(path,backup)
        try:
            os.replace(tmp,path)
        except Exception:
            if backup is not None and backup.exists() and not path.exists():
                os.replace(backup,path)
            raise
    except Exception as exc:
        try:
            if tmp.exists(): tmp.unlink()
        except Exception:
            pass
        raise HTTPException(503, "Falha ao salvar credenciais") from exc


def _load_credentials(broker):
    return _credential_store().get(broker)


def _selected_adapter(broker,load_saved=True):
    key=next((k for k,(name,_) in BROKERS.items() if name==broker),None)
    if key is None:
        raise HTTPException(404, "Corretora indisponível")
    if key not in state.adapters:
        state.adapters[key]=BROKERS[key][1](state.uid) if key in ("bullex","safirion","quotex") else BROKERS[key][1]()
        if load_saved:
            saved=_load_credentials(broker)
            if saved:
                state.adapters[key].email=saved.get("email")
                state.adapters[key].password=saved.get("password")
                state.adapters[key].mode=state.config.mode
    return state.adapters[key]


def _bootstrap_user():
    bind_executor(_selected_adapter(state.broker))


@app.middleware("http")
async def authorize_user(request:Request, call_next):
    path=request.url.path
    if not path.startswith("/api/") or path in ("/api/signal","/api/nexus-result","/api/push/public-key"):
        response = await call_next(request)
        # Embedded pages must receive the current SSO protocol after a deploy.
        if path in ("/", "/index.html", "/assets/nexus-auth.js"):
            response.headers["Cache-Control"] = "no-store"
        return response
    try:
        uid,_token_expires_at=await authenticated_uid(request.headers.get("authorization"))
        with use_user(uid):
            # Firebase identity proves who is calling, not that the separate
            # Nexus refresh-token lease is valid. Only _validate_cloud_session
            # may renew auth_until; otherwise a revoked lease could keep trading.
            # Loading the broker adapter decrypts the credential vault. Do not
            # make read-only state/config requests depend on that vault being
            # available; initialize it only for operations that need a broker.
            if path in ("/api/start", "/api/session/reset-real"):
                _bootstrap_user()
            response=await call_next(request)
        response.headers["Cache-Control"]="no-store"
        return response
    except HTTPException as exc:
        return JSONResponse({"detail":exc.detail},status_code=exc.status_code,headers={"Cache-Control":"no-store"})


async def _reconnect_user(uid):
    with use_user(uid):
        try:
            async with state.auth_lock:
                authorized=await _validate_cloud_session(uid)
            if not authorized:
                state.status="AGUARDANDO VALIDAÇÃO DA CONTA NEXUS"
                return
        except Exception:
            # An identity-provider outage must not silently change the user's
            # persisted ON/OFF choice. Signal admission still fails closed.
            state.status="AGUARDANDO VALIDAÇÃO DA CONTA NEXUS"
            return
        try:
            _bootstrap_user()
            if state.enabled:
                if state.executor is None or not getattr(state.executor,"email",None):
                    raise RuntimeError("Corretora sem credenciais salvas")
                await state.executor.ensure_connected(state.config.mode)
                saved=_load_credentials(state.broker)
                if saved:
                    account_key=_broker_account_key(state.broker,saved["email"],state.config.mode)
                    if state.broker_account_key!=account_key:
                        state.broker_balance=None
                    state.broker_account_key=account_key
                    if state.config.mode=="real":
                        state.broker_balance=await _read_fresh_broker_balance(state.executor,state.broker,state.config.mode)
                    _persist_config()
                ensure_worker()
        except Exception:
            state.status="RECONEXÃO FALHOU • confira a corretora"


@app.on_event("startup")
async def restore_users():
    # Legacy global files remain where they are: ownership cannot be proved.
    _cipher()  # Refuse to start an unencrypted multiuser service.
    load_all_states()
    async def reconnect_enabled():
        limit=asyncio.Semaphore(8)
        async def one(uid):
            async with limit:
                await _reconnect_user(uid)
        await asyncio.gather(*(one(uid) for uid,st in tuple(user_states.items()) if st.enabled))
    global _restoration_task
    _restoration_task=asyncio.create_task(reconnect_enabled())


@app.on_event("shutdown")
async def stop_restoration():
    if _restoration_task and not _restoration_task.done():
        _restoration_task.cancel()
        try:
            await _restoration_task
        except asyncio.CancelledError:
            pass


@app.get("/health")
def health():
    return {"ok":True,"service":"NEXUS BOT Cloud","server_time_ms":int(time.time()*1000)}


@app.get("/api/auth/me")
def auth_me():
    return {"ok":True,"uid":state.uid,"cloud_session":bool(_load_cloud_session())}


class CloudSession(BaseModel):
    refresh_token: str=Field(min_length=20,max_length=4096)


@app.post("/api/auth/cloud-session")
async def register_cloud_session(body:CloudSession):
    # The API middleware has already checked this request's signed UID and
    # Binary entitlement. The supplied refresh token must independently match.
    async with state.auth_lock:
        refreshed,expiry=await exchange_refresh_token(body.refresh_token,state.uid)
        _save_cloud_session(refreshed)
        state.auth_until=min(float(expiry),time.time()+60)
    return {"ok":True,"cloud_session":True}


class QuotexConnect(BaseModel):
    ssid: str=Field(min_length=20,max_length=4096)
    is_demo: bool=True


@app.post("/api/quotex/connect")
async def quotex_connect(body:QuotexConnect):
    uid=state.uid
    transport=QuotexTransport()
    try:
        handshake=await asyncio.to_thread(transport.connect)
        authorization=await asyncio.to_thread(transport.authenticate,body.ssid,body.is_demo)
    except Exception as exc:
        transport.close()
        raise HTTPException(503,str(exc)) from exc
    with _quotex_guard:
        previous=_quotex_sessions.get(uid)
        _quotex_sessions[uid]=transport
    if previous:
        previous.close()
    return {"ok":True,"broker":"Quotex","mode":"demo" if body.is_demo else "real",
            "transport":handshake,"authenticated":True}


class QuotexSubscribe(BaseModel):
    asset: str=Field(min_length=5,max_length=24)
    timeframe: Literal[1,5]=1


@app.post("/api/quotex/subscribe")
def quotex_subscribe(body:QuotexSubscribe):
    with _quotex_guard:
        transport=_quotex_sessions.get(state.uid)
    if transport is None:
        raise HTTPException(409,"Conecte a sessão Quotex antes de assinar um ativo")
    try:
        return transport.subscribe_asset(body.asset,body.timeframe*60)
    except QuotexProtocolError as exc:
        raise HTTPException(409,str(exc)) from exc


@app.get("/api/quotex/status")
def quotex_status():
    with _quotex_guard:
        transport=_quotex_sessions.get(state.uid)
    if transport is None:
        return {"connected":False,"authenticated":False,"broker":"Quotex"}
    return {"broker":"Quotex","authenticated":transport.status()["connected"],
            **transport.status()}


@app.get("/api/quotex/events")
async def quotex_events(limit:int=Query(default=50,ge=1,le=200)):
    with _quotex_guard:
        transport=_quotex_sessions.get(state.uid)
    if transport is None or not transport.status()["connected"]:
        raise HTTPException(409,"Conecte a sessão Quotex antes de consultar os dados")
    result=[]
    for index in range(limit):
        event=await asyncio.to_thread(transport.next_event,0.15 if index==0 else 0)
        if event is None:
            break
        result.append({"event":event.name,"payload":event.payload,"received_at":event.received_at})
    return {"events":result,"count":len(result)}


@app.post("/api/quotex/disconnect")
def quotex_disconnect():
    with _quotex_guard:
        transport=_quotex_sessions.pop(state.uid,None)
    if transport:
        transport.close()
    return {"ok":True,"connected":False}


class BrokerLogin(BaseModel):
    email: str=Field(min_length=3,max_length=320)
    password: str=Field(min_length=1,max_length=1024)
    mode: Literal["demo","real"]="demo"


def _broker_name(code):
    if code not in BROKERS:
        raise HTTPException(404,"Corretora indisponível")
    return BROKERS[code][0]


def _assert_safe_to_switch():
    if state.enabled or (state.execution and state.execution.get("stage") not in (None,"FINALIZADO","ERRO")):
        raise HTTPException(409,"Aguarde a operação terminar e desative o Bot")


def _broker_account_key(broker, email, mode):
    identity=f"{str(broker).strip().casefold()}|{str(email).strip().casefold()}|{str(mode).strip().casefold()}"
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


async def _read_fresh_broker_balance(adapter, broker, mode):
    ensure=getattr(adapter,"ensure_connected",None)
    if callable(ensure):
        await ensure(mode)
    if broker in ("IQ Option","Quotex"):
        getter=getattr(adapter,"get_balance",None)
        if not callable(getter):
            raise RuntimeError("Leitor de saldo da IQ Option indisponível")
        raw=await getter(mode)
    else:
        api=getattr(adapter,"api",None)
        getter=getattr(api,"get_balance",None)
        if not callable(getter):
            api=getattr(api,"api",None)
            getter=getattr(api,"get_balance",None)
        if not callable(getter):
            raise RuntimeError(f"Leitor de saldo da {broker} indisponível")
        raw=await asyncio.to_thread(getter)
    value=float(raw)
    if not math.isfinite(value) or value<0:
        raise RuntimeError(f"A {broker} retornou um saldo inválido")
    return round(value,2)


@app.post("/api/broker/{code}/connect")
async def broker_connect(code:str, body:BrokerLogin):
    broker=_broker_name(code)
    _assert_safe_to_switch()
    previous=state.executor
    try:
        old_saved=_load_credentials(state.broker)
    except HTTPException:
        # An unreadable old vault must not block a fresh, user-submitted login.
        old_saved=None
    old_email=getattr(previous,"email",None) or (old_saved or {}).get("email")
    if not state.broker_account_key and old_email:
        state.broker_account_key=_broker_account_key(state.broker,old_email,state.config.mode)
    # Do not hydrate this adapter from the unreadable vault before authenticating
    # the credentials explicitly submitted in this request.
    adapter=_selected_adapter(broker,load_saved=False)
    try:
        # A troca de login na mesma corretora precisa substituir a sessão, não
        # reaproveitar o status/conexão anterior nem o saldo que ficou em cache.
        result=await adapter.connect(body.email,body.password,body.mode)
        _save_credentials(broker,body.email,body.password,replace_unreadable=True)
        if previous is not adapter and isinstance(previous,(BullexAdapter,SafirionAdapter)):
            await previous.disconnect()
        account_key=_broker_account_key(broker,body.email,body.mode)
        activate_session_profile(account_key,broker,body.mode)
        state.balance_refresh_at=0.0
        bind_executor(adapter)
        if body.mode=="real":
            state.broker_balance=await _read_fresh_broker_balance(adapter,broker,body.mode)
        _persist_config()
        if previous is not adapter and previous is not None:
            previous.email=previous.password=None
            task=getattr(previous,"_task",None)
            if task: task.cancel(); previous._task=None
            previous.connected=False
            if not isinstance(previous,(BullexAdapter,SafirionAdapter)):
                previous.api=None
        return {**result,"broker_balance":state.broker_balance,"account_changed":True}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503,str(exc)) from exc


@app.post("/api/broker/{code}/reconnect")
async def broker_reconnect(code:str,mode:Literal["demo","real"]="demo"):
    broker=_broker_name(code)
    _assert_safe_to_switch()
    saved=_load_credentials(broker)
    if not saved: raise HTTPException(404,f"Credenciais da {broker} ainda não foram salvas")
    previous=state.executor
    old_saved=_load_credentials(state.broker)
    old_email=getattr(previous,"email",None) or (old_saved or {}).get("email")
    if not state.broker_account_key and old_email:
        state.broker_account_key=_broker_account_key(state.broker,old_email,state.config.mode)
    adapter=_selected_adapter(broker)
    try:
        result=await adapter.connect(saved["email"],saved["password"],mode)
        if previous is not adapter and isinstance(previous,(BullexAdapter,SafirionAdapter)):
            await previous.disconnect()
        account_key=_broker_account_key(broker,saved["email"],mode)
        activate_session_profile(account_key,broker,mode)
        state.balance_refresh_at=0.0
        bind_executor(adapter)
        if mode=="real":
            state.broker_balance=await _read_fresh_broker_balance(adapter,broker,mode)
        _persist_config()
        return {**result,"broker_balance":state.broker_balance,"account_changed":True}
    except Exception as exc:
        raise HTTPException(503,str(exc)) from exc


@app.get("/api/broker/{code}/saved")
def broker_saved(code:str):
    saved=_load_credentials(_broker_name(code))
    return {"saved":bool(saved),"email":saved.get("email") if saved else None}


@app.get("/api/broker/{code}/status")
def broker_status(code:str):
    adapter=_selected_adapter(_broker_name(code))
    result=adapter.status()
    if state.executor is not adapter:
        result={**result,"connected":False}
    return result


@app.post("/api/broker/{code}/disconnect")
async def broker_disconnect(code:str):
    _assert_safe_to_switch()
    adapter=_selected_adapter(_broker_name(code))
    if code in ("bullex","safirion","quotex"):
        try:
            await adapter.disconnect()
        except Exception as exc:
            raise HTTPException(503,str(exc)) from exc
        if state.executor is adapter:
            state.broker_balance=None
            state.broker_account_key=None
            _persist_config()
        return {"ok":True}
    adapter.email=adapter.password=None
    adapter.connected=False
    adapter.api=None
    if adapter._task:
        adapter._task.cancel(); adapter._task=None
    if state.executor is adapter:
        state.broker_balance=None
        state.broker_account_key=None
        _persist_config()
    return {"ok":True}


frontend=Path(__file__).resolve().parent.parent/"frontend"
if frontend.is_dir():
    app.mount("/",StaticFiles(directory=str(frontend),html=True),name="frontend")

