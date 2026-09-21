import asyncio, os, time
from typing import Literal, Optional

try:
    from iqoptionapi.stable_api import IQ_Option
except Exception:
    IQ_Option = None

class Adapter:
    def __init__(self):
        self.api=None; self.email=None; self.password=None; self.mode="demo"
        self.connected=False; self.last_error=None; self.last_ok=0.0
        self._task=None; self._lock=asyncio.Lock()

    async def connect(self,email:str,password:str,mode:str="demo"):
        if IQ_Option is None: raise RuntimeError("iqoptionapi não instalada")
        if mode=="real" and os.getenv("NEXUS_ENABLE_REAL","false").lower()!="true":
            raise RuntimeError("Modo REAL bloqueado no servidor")
        async with self._lock:
            self.email,self.password,self.mode=email,password,mode
            await asyncio.to_thread(self._connect_sync)
            if not self._task or self._task.done(): self._task=asyncio.create_task(self._watchdog())
        return self.status()

    def _connect_sync(self):
        self.api=IQ_Option(self.email,self.password)
        ok,reason=self.api.connect()
        if not ok:
            self.connected=False; self.last_error=str(reason); raise RuntimeError(str(reason))
        self.api.change_balance("REAL" if self.mode=="real" else "PRACTICE")
        self.connected=True; self.last_error=None; self.last_ok=time.time()

    async def _watchdog(self):
        backoff=2
        while self.email and self.password:
            try:
                ok=bool(self.api and await asyncio.to_thread(self.api.check_connect))
                if not ok: self.connected=False; await asyncio.to_thread(self._connect_sync)
                self.connected=True; self.last_ok=time.time(); backoff=2; await asyncio.sleep(5)
            except Exception as e:
                self.connected=False; self.last_error=str(e); await asyncio.sleep(backoff); backoff=min(backoff*2,60)

    async def ensure_connected(self,mode:Optional[str]=None):
        desired=mode or self.mode
        if desired=="real" and os.getenv("NEXUS_ENABLE_REAL","false").lower()!="true": raise RuntimeError("Modo REAL bloqueado no servidor")
        async with self._lock:
            ok=False
            try: ok=bool(self.api and await asyncio.to_thread(self.api.check_connect))
            except Exception: ok=False
            if ok:
                self.connected=True
                if desired!=self.mode:
                    await asyncio.to_thread(self.api.change_balance,"REAL" if desired=="real" else "PRACTICE")
                    self.mode=desired
                self.last_ok=time.time(); self.last_error=None
                return self.status()
            self.connected=False
            if not self.email or not self.password: raise RuntimeError("Corretora desconectada e sem credenciais carregadas")
            self.mode=desired
            await asyncio.to_thread(self._connect_sync)
            if not self._task or self._task.done(): self._task=asyncio.create_task(self._watchdog())
            return self.status()

    def status(self):
        return {"broker":"IQ OPTION","connected":self.connected,"mode":self.mode,
                "last_ok":self.last_ok or None,"last_error":self.last_error}

    def _asset_code(self,asset:str):
        return str(asset or "").upper().replace("/","").replace(" ","")

    async def payout(self,asset:str,operation_type:str="Binária"):
        await self.ensure_connected(self.mode)
        asset=self._asset_code(asset)
        kind=str(operation_type).lower()
        if "blitz" in kind: raise RuntimeError("Blitz não validado no adapter IQ Option")
        if "digital" in kind:
            data=await asyncio.to_thread(self.api.get_digital_current_profit,asset,1)
            return max(0,float(data or 0)/100)
        profits=await asyncio.to_thread(self.api.get_all_profit)
        item=(profits or {}).get(asset,{})
        return max(0,float(item.get("turbo",item.get("binary",0)) or 0))

    async def order_and_result(self,mode:str,asset:str,direction:str,amount:float,expiration:int,operation_type:str="Binária"):
        await self.ensure_connected(mode)
        asset=self._asset_code(asset)
        if mode!=self.mode:
            await asyncio.to_thread(self.api.change_balance,"REAL" if mode=="real" else "PRACTICE")
            self.mode=mode
        kind=str(operation_type).lower()
        if "blitz" in kind: raise RuntimeError("Blitz não validado no adapter IQ Option")
        if "digital" in kind:
            ok,oid=await asyncio.to_thread(self.api.buy_digital_spot,asset,amount,direction,expiration)
            if not ok: raise RuntimeError(str(oid))
            profit=await asyncio.to_thread(self.api.check_win_digital_v2,oid)
            if isinstance(profit,(tuple,list)):
                profit=profit[-1] if profit else 0
        else:
            ok,oid=await asyncio.to_thread(self.api.buy,amount,asset,direction,expiration)
            if not ok: raise RuntimeError(str(oid))
            profit=await asyncio.to_thread(self.api.check_win_v4,oid)
            if isinstance(profit,(tuple,list)):
                profit=profit[-1] if profit else 0
        profit=float(profit or 0)
        return {"order_id":oid,"win":profit>0,"profit":profit}

adapter=Adapter()
