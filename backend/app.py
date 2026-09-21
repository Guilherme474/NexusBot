from pathlib import Path
from typing import Literal
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from cloud_engine import router as cloud_router, bind_executor
from iq_option.main import adapter

app=FastAPI(title="NEXUS BOT Cloud",version="11.6")
app.include_router(cloud_router)
bind_executor(adapter)

class BrokerLogin(BaseModel):
    email: str
    password: str
    mode: Literal["demo","real"]="demo"

@app.get("/health")
def health():
    return {"ok":True,"service":"NEXUS BOT Cloud","broker":adapter.status()}

@app.post("/api/broker/iqoption/connect")
async def broker_connect(body:BrokerLogin):
    try:
        return await adapter.connect(body.email,body.password,body.mode)
    except Exception as e:
        raise HTTPException(503,str(e))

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

frontend=Path(__file__).resolve().parent.parent/"frontend"
if frontend.is_dir():
    app.mount("/",StaticFiles(directory=str(frontend),html=True),name="frontend")
