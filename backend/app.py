from pathlib import Path
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from cloud_engine import router as cloud_router, bind_executor
from iq_option.main import adapter

app=FastAPI(title="NEXUS BOT Cloud",version="11.6")
app.include_router(cloud_router)
bind_executor(adapter)

@app.get("/health")
def health():
    return {"ok":True,"service":"NEXUS BOT Cloud","broker":adapter.status()}

frontend=Path(__file__).resolve().parent.parent/"frontend"
if frontend.is_dir():
    app.mount("/",StaticFiles(directory=str(frontend),html=True),name="frontend")
