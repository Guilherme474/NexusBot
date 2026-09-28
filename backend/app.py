"""NEXUS Bot API: one authenticated Firebase account per runtime and vault."""
import asyncio
import json
import os
import time
from pathlib import Path
from typing import Literal

from cryptography.fernet import Fernet
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from cloud_engine import (router as cloud_router, bind_executor, current_state,
                          ensure_worker, load_all_states, state, use_user, user_dir, user_states,
                          _persist_config)
from iq_option.main import Adapter as IQAdapter
from exnova_adapter import Adapter as ExnovaAdapter
from nexus_auth import authenticated_uid

app=FastAPI(title="NEXUS BOT Cloud", version="12.0")
app.include_router(cloud_router)
LEGACY_CREDENTIALS_FILE=Path(os.getenv("NEXUS_CREDENTIALS_FILE", "/tmp/nexus_broker_credentials.enc"))
CREDENTIALS_KEY=os.getenv("NEXUS_CREDENTIALS_KEY", "").encode()
BROKERS={"iqoption":("IQ Option",IQAdapter),"exnova":("Exnova",ExnovaAdapter)}


def _cipher():
    if not CREDENTIALS_KEY:
        raise HTTPException(503, "Cofre de credenciais não configurado")
    try:
        return Fernet(CREDENTIALS_KEY)
    except ValueError as exc:
        raise HTTPException(503, "Cofre de credenciais inválido") from exc


def _vault_path():
    return Path(user_dir(current_state().uid)) / "credentials.enc"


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


def _save_credentials(broker,email,password):
    path=_vault_path()
    store=_credential_store()
    store[broker]={"email":email,"password":password}
    path.parent.mkdir(parents=True,mode=0o700,exist_ok=True)
    tmp=path.with_suffix(".tmp")
    try:
        with open(tmp,"wb") as fh:
            os.chmod(tmp,0o600)
            fh.write(_cipher().encrypt(json.dumps(store).encode()))
            fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp,path)
    except Exception as exc:
        raise HTTPException(503, "Falha ao salvar credenciais") from exc


def _load_credentials(broker):
    return _credential_store().get(broker)


def _selected_adapter(broker):
    if broker=="Bullex":
        # The existing bridge has a single global account/session; sharing it
        # between users could execute a trade in someone else's account.
        raise HTTPException(503, "Bullex multiusuário aguarda isolamento da ponte")
    key=next((k for k,(name,_) in BROKERS.items() if name==broker),None)
    if key is None:
        raise HTTPException(404, "Corretora indisponível")
    if key not in state.adapters:
        state.adapters[key]=BROKERS[key][1]()
        saved=_load_credentials(broker)
        if saved:
            state.adapters[key].email=saved.get("email")
            state.adapters[key].password=saved.get("password")
            state.adapters[key].mode=state.config.mode
    return state.adapters[key]


def _bootstrap_user():
    if state.broker=="Bullex":
        return
    bind_executor(_selected_adapter(state.broker))


@app.middleware("http")
async def authorize_user(request:Request, call_next):
    path=request.url.path
    if not path.startswith("/api/") or path in ("/api/signal","/api/nexus-result","/api/push/public-key"):
        return await call_next(request)
    try:
        uid,expires_at=await authenticated_uid(request.headers.get("authorization"))
        with use_user(uid):
            state.auth_until=min(float(expires_at),time.time()+60)
            if state.status=="AGUARDANDO VALIDAÇÃO DA CONTA NEXUS":
                state.status="AGUARDANDO SINAL DO NEXUS"
            _bootstrap_user()
            response=await call_next(request)
        response.headers["Cache-Control"]="no-store"
        return response
    except HTTPException as exc:
        return JSONResponse({"detail":exc.detail},status_code=exc.status_code,headers={"Cache-Control":"no-store"})


async def _reconnect_user(uid):
    with use_user(uid):
        try:
            _bootstrap_user()
            if state.enabled:
                if state.executor is None or not getattr(state.executor,"email",None):
                    raise RuntimeError("Corretora sem credenciais salvas")
                await state.executor.ensure_connected(state.config.mode)
                ensure_worker()
        except Exception:
            state.enabled=False
            state.session_status="PAUSED"
            state.status="RECONEXÃO FALHOU • confira a corretora e ative novamente"
            _persist_config()


@app.on_event("startup")
async def restore_users():
    # Legacy global files remain where they are: ownership cannot be proved.
    _cipher()  # Refuse to start an unencrypted multiuser service.
    load_all_states()
    for uid in tuple(user_states):
        await _reconnect_user(uid)


@app.get("/health")
def health():
    return {"ok":True,"service":"NEXUS BOT Cloud"}


@app.get("/api/auth/me")
def auth_me():
    return {"ok":True,"uid":state.uid}


class BrokerLogin(BaseModel):
    email: str=Field(min_length=3,max_length=320)
    password: str=Field(min_length=1,max_length=1024)
    mode: Literal["demo","real"]="demo"


def _broker_name(code):
    if code=="bullex":
        raise HTTPException(503,"Bullex multiusuário aguarda isolamento da ponte")
    if code not in BROKERS:
        raise HTTPException(404,"Corretora indisponível")
    return BROKERS[code][0]


def _assert_safe_to_switch():
    if state.enabled or (state.execution and state.execution.get("stage") not in (None,"FINALIZADO","ERRO")):
        raise HTTPException(409,"Aguarde a operação terminar e desative o Bot")


@app.post("/api/broker/{code}/connect")
async def broker_connect(code:str, body:BrokerLogin):
    broker=_broker_name(code)
    _assert_safe_to_switch()
    previous=state.executor
    adapter=_selected_adapter(broker)
    try:
        result=await adapter.connect(body.email,body.password,body.mode)
        _save_credentials(broker,body.email,body.password)
        state.broker=broker
        bind_executor(adapter)
        _persist_config()
        if previous is not adapter and previous is not None:
            previous.email=previous.password=None
            task=getattr(previous,"_task",None)
            if task: task.cancel(); previous._task=None
            previous.connected=False; previous.api=None
        return result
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
    adapter=_selected_adapter(broker)
    try:
        result=await adapter.connect(saved["email"],saved["password"],mode)
        state.broker=broker; bind_executor(adapter); _persist_config()
        return result
    except Exception as exc:
        raise HTTPException(503,str(exc)) from exc


@app.get("/api/broker/{code}/saved")
def broker_saved(code:str):
    saved=_load_credentials(_broker_name(code))
    return {"saved":bool(saved),"email":saved.get("email") if saved else None}


@app.get("/api/broker/{code}/status")
def broker_status(code:str):
    if code=="bullex":
        return {"broker":"BULLEX","connected":False,"last_error":"Ponte Bullex não isolada por conta"}
    adapter=_selected_adapter(_broker_name(code))
    result=adapter.status()
    if state.executor is not adapter:
        result={**result,"connected":False}
    return result


@app.post("/api/broker/{code}/disconnect")
async def broker_disconnect(code:str):
    _assert_safe_to_switch()
    adapter=_selected_adapter(_broker_name(code))
    adapter.email=adapter.password=None
    adapter.connected=False
    adapter.api=None
    if adapter._task:
        adapter._task.cancel(); adapter._task=None
    return {"ok":True}


frontend=Path(__file__).resolve().parent.parent/"frontend"
if frontend.is_dir():
    app.mount("/",StaticFiles(directory=str(frontend),html=True),name="frontend")
