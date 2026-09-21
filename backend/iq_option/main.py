import asyncio, os, time
from typing import Literal, Optional
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

try:
    from iqoptionapi.stable_api import IQ_Option
except Exception:
    IQ_Option = None

app = FastAPI(title="NEXUS IQ Option Adapter", version="1.0.0")

class Login(BaseModel):
    email: str
    password: str
    mode: Literal["demo", "real"] = "demo"

class Order(BaseModel):
    asset: str
    direction: Literal["call", "put"]
    amount: float
    expiration: Literal[1, 5]

class Adapter:
    def __init__(self):
        self.api = None
        self.email: Optional[str] = None
        self.password: Optional[str] = None
        self.mode = "demo"
        self.connected = False
        self.last_error = None
        self.last_ok = 0.0
        self._task = None
        self._lock = asyncio.Lock()

    async def connect(self, email: str, password: str, mode: str):
        if IQ_Option is None:
            raise RuntimeError("iqoptionapi não instalada")
        if mode == "real" and os.getenv("NEXUS_ENABLE_REAL", "false").lower() != "true":
            raise RuntimeError("Modo REAL preparado, porém bloqueado no servidor (NEXUS_ENABLE_REAL=false)")
        async with self._lock:
            self.email, self.password, self.mode = email, password, mode
            await asyncio.to_thread(self._connect_sync)
            if not self._task or self._task.done():
                self._task = asyncio.create_task(self._watchdog())
        return self.status()

    def _connect_sync(self):
        self.api = IQ_Option(self.email, self.password)
        ok, reason = self.api.connect()
        if not ok:
            self.connected = False
            self.last_error = str(reason)
            raise RuntimeError(str(reason))
        self.api.change_balance("REAL" if self.mode == "real" else "PRACTICE")
        self.connected = True
        self.last_error = None
        self.last_ok = time.time()

    async def _watchdog(self):
        backoff = 2
        while self.email and self.password:
            try:
                ok = bool(self.api and await asyncio.to_thread(self.api.check_connect))
                if ok:
                    self.connected = True
                    self.last_ok = time.time()
                    backoff = 2
                    await asyncio.sleep(5)
                    continue
                self.connected = False
                await asyncio.to_thread(self._connect_sync)
                backoff = 2
            except Exception as e:
                self.connected = False
                self.last_error = str(e)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)

    async def disconnect(self):
        self.email = self.password = None
        self.connected = False
        if self._task:
            self._task.cancel()
            self._task = None
        self.api = None

    async def order(self, o: Order):
        if not self.connected or not self.api:
            raise RuntimeError("Corretora desconectada")
        ok, order_id = await asyncio.to_thread(self.api.buy, o.amount, o.asset, o.direction, o.expiration)
        if not ok:
            raise RuntimeError(str(order_id))
        return {"ok": True, "order_id": order_id}

    def status(self):
        return {"broker":"IQ OPTION", "connected":self.connected, "mode":self.mode,
                "last_ok":self.last_ok or None, "last_error":self.last_error}

adapter = Adapter()

@app.get("/health")
def health(): return {"ok": True, **adapter.status()}

@app.post("/iqoption/connect")
async def connect(body: Login):
    try: return await adapter.connect(body.email, body.password, body.mode)
    except Exception as e: raise HTTPException(503, str(e))

@app.post("/iqoption/disconnect")
async def disconnect():
    await adapter.disconnect(); return {"ok": True}

@app.get("/iqoption/status")
def status(): return adapter.status()

@app.post("/iqoption/order")
async def order(body: Order):
    try: return await adapter.order(body)
    except Exception as e: raise HTTPException(503, str(e))
