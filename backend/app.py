from pathlib import Path
import os, json
from cryptography.fernet import Fernet, InvalidToken
from typing import Literal
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from cloud_engine import router as cloud_router, bind_executor, state
from iq_option.main import adapter as iq_adapter
from exnova_adapter import adapter as exnova_adapter
from bullex_adapter import adapter as bullex_adapter
from broker10_adapter import adapter as broker10_adapter

adapter=iq_adapter

app=FastAPI(title="NEXUS BOT Cloud",version="11.6")
app.include_router(cloud_router)
bind_executor(adapter)

CREDENTIALS_FILE=Path(os.getenv('NEXUS_CREDENTIALS_FILE','/tmp/nexus_broker_credentials.enc'))
CREDENTIALS_KEY=os.getenv('NEXUS_CREDENTIALS_KEY','').encode()

def _cipher():
    if not CREDENTIALS_KEY: raise RuntimeError('Cofre de credenciais não configurado')
    return Fernet(CREDENTIALS_KEY)

def _credential_store():
    if not CREDENTIALS_FILE.exists(): return {}
    try:
        return json.loads(_cipher().decrypt(CREDENTIALS_FILE.read_bytes()).decode())
    except (InvalidToken,ValueError,json.JSONDecodeError): return {}

def _save_credentials(broker,email,password):
    CREDENTIALS_FILE.parent.mkdir(parents=True,exist_ok=True)
    store=_credential_store()
    store[broker]={"email":email,"password":password}
    tmp=CREDENTIALS_FILE.with_suffix(".tmp")
    tmp.write_bytes(_cipher().encrypt(json.dumps(store).encode()))
    os.replace(tmp,CREDENTIALS_FILE)

def _load_credentials(broker):
    return _credential_store().get(broker)

class BrokerLogin(BaseModel):
    email: str
    password: str
    mode: Literal["demo","real"]="demo"

def _select_adapter(broker):
    global adapter
    name=str(broker).lower()
    adapter=exnova_adapter if name=="exnova" else bullex_adapter if name=="bullex" else broker10_adapter if name in ("broker10","broker 10") else iq_adapter
    bind_executor(adapter)
    return adapter

@app.on_event("startup")
async def restore_broker_session():
    saved=_load_credentials("IQ Option")
    if not saved: return
    _select_adapter("IQ Option")
    adapter.email=saved.get("email")
    adapter.password=saved.get("password")
    adapter.mode=state.config.mode
    try:
        await adapter.ensure_connected(state.config.mode)
    except Exception as e:
        adapter.last_error=str(e)

@app.get("/health")
def health():
    return {"ok":True,"service":"NEXUS BOT Cloud","broker":adapter.status()}

@app.post("/api/broker/iqoption/connect")
async def broker_connect(body:BrokerLogin):
    try:
        result=await adapter.connect(body.email,body.password,body.mode)
        _save_credentials('IQ Option',body.email,body.password)
        return result
    except Exception as e:
        raise HTTPException(503,str(e))

@app.post("/api/broker/iqoption/reconnect")
async def broker_reconnect(mode:Literal["demo","real"]="demo"):
    saved=_load_credentials("IQ Option")
    if not saved: raise HTTPException(404,"Credenciais da IQ Option ainda não foram salvas")
    try:
        return await adapter.connect(saved["email"],saved["password"],mode)
    except Exception as e:
        raise HTTPException(503,str(e))

@app.get("/api/broker/iqoption/saved")
def broker_saved():
    saved=_load_credentials("IQ Option")
    return {"saved":bool(saved),"email":saved.get("email") if saved else None}

@app.get("/api/broker/iqoption/status")
def broker_status():
    return adapter.status()

@app.post("/api/broker/iqoption/disconnect")
async def broker_disconnect():
    adapter.email=None
    adapter.password=None
    adapter.connected=False
    adapter.api=None
    if adapter._task:
        adapter._task.cancel()
        adapter._task=None
    return {"ok":True}

@app.post("/api/broker/exnova/connect")
async def exnova_connect(body:BrokerLogin):
    try:
        ex=_select_adapter("Exnova")
        result=await ex.connect(body.email,body.password,body.mode)
        _save_credentials("Exnova",body.email,body.password)
        return result
    except Exception as e:
        raise HTTPException(503,str(e))

@app.post("/api/broker/exnova/reconnect")
async def exnova_reconnect(mode:Literal["demo","real"]="demo"):
    saved=_load_credentials("Exnova")
    if not saved: raise HTTPException(404,"Credenciais da Exnova ainda não foram salvas")
    try:
        ex=_select_adapter("Exnova")
        return await ex.connect(saved["email"],saved["password"],mode)
    except Exception as e:
        raise HTTPException(503,str(e))

@app.get("/api/broker/exnova/saved")
def exnova_saved():
    saved=_load_credentials("Exnova")
    return {"saved":bool(saved),"email":saved.get("email") if saved else None}

@app.get("/api/broker/exnova/status")
def exnova_status():
    return exnova_adapter.status()

@app.post("/api/broker/exnova/disconnect")
async def exnova_disconnect():
    exnova_adapter.email=None; exnova_adapter.password=None; exnova_adapter.connected=False; exnova_adapter.api=None
    if exnova_adapter._task:
        exnova_adapter._task.cancel(); exnova_adapter._task=None
    if adapter is exnova_adapter: _select_adapter("IQ Option")
    return {"ok":True}

@app.post("/api/broker/bullex/connect")
async def bullex_connect(body:BrokerLogin):
    try:
        bx=bullex_adapter
        result=await bx.connect(body.email,body.password,body.mode)
        _save_credentials("Bullex",body.email,body.password)
        _select_adapter("Bullex")
        return result
    except Exception as e:
        raise HTTPException(503,str(e))

@app.post("/api/broker/bullex/reconnect")
async def bullex_reconnect(mode:Literal["demo","real"]="demo"):
    saved=_load_credentials("Bullex")
    if not saved: raise HTTPException(404,"Credenciais da Bullex ainda não foram salvas")
    try:
        result=await bullex_adapter.connect(saved["email"],saved["password"],mode)
        _select_adapter("Bullex")
        return result
    except Exception as e:
        raise HTTPException(503,str(e))

@app.get("/api/broker/bullex/saved")
def bullex_saved():
    saved=_load_credentials("Bullex")
    return {"saved":bool(saved),"email":saved.get("email") if saved else None}

@app.get("/api/broker/bullex/status")
async def bullex_status():
    result=await bullex_adapter.refresh_status()
    # A live remote session alone must not bypass selecting this executor.
    if adapter is not bullex_adapter:
        result={**result,"connected":False}
    return result

@app.post("/api/broker/bullex/disconnect")
async def bullex_disconnect():
    try:
        await bullex_adapter.disconnect()
    except Exception as e:
        raise HTTPException(503,str(e))
    if adapter is bullex_adapter: _select_adapter("IQ Option")
    return {"ok":True}

@app.post("/api/broker/broker10/connect")
async def broker10_connect(body:BrokerLogin):
    try:
        b10=broker10_adapter
        result=await b10.connect(body.email,body.password,body.mode)
        _save_credentials("Broker 10",body.email,body.password)
        _select_adapter("Broker 10")
        return result
    except Exception as e:
        raise HTTPException(503,str(e))

@app.post("/api/broker/broker10/reconnect")
async def broker10_reconnect(mode:Literal["demo","real"]="demo"):
    saved=_load_credentials("Broker 10")
    if not saved: raise HTTPException(404,"Credenciais da Broker 10 ainda não foram salvas")
    try:
        result=await broker10_adapter.connect(saved["email"],saved["password"],mode)
        _select_adapter("Broker 10")
        return result
    except Exception as e:
        raise HTTPException(503,str(e))

@app.get("/api/broker/broker10/saved")
def broker10_saved():
    saved=_load_credentials("Broker 10")
    return {"saved":bool(saved),"email":saved.get("email") if saved else None}

@app.get("/api/broker/broker10/status")
def broker10_status():
    result=broker10_adapter.status()
    if adapter is not broker10_adapter:
        result={**result,"connected":False}
    return result

@app.post("/api/broker/broker10/disconnect")
async def broker10_disconnect():
    broker10_adapter.email=None
    broker10_adapter.password=None
    broker10_adapter.connected=False
    broker10_adapter.api=None
    if broker10_adapter._task:
        broker10_adapter._task.cancel()
        broker10_adapter._task=None
    if adapter is broker10_adapter: _select_adapter("IQ Option")
    return {"ok":True}

frontend=Path(__file__).resolve().parent.parent/"frontend"
if frontend.is_dir():
    app.mount("/",StaticFiles(directory=str(frontend),html=True),name="frontend")
