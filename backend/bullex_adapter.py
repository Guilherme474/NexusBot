import asyncio, os, time
from typing import Optional

try:
    from bullexapi.stable_api import Bullex
    BULLEX_IMPORT_ERROR=None
except Exception as e:
    Bullex=None
    BULLEX_IMPORT_ERROR=f"{type(e).__name__}: {e}"

class Adapter:
    def __init__(self):
        self.api=None; self.email=None; self.password=None; self.mode="demo"
        self.connected=False; self.last_error=None; self.last_ok=0.0
        self._task=None; self._lock=asyncio.Lock()
        self.execution={"stage":"IDLE","ts":time.time()}

    async def connect(self,email:str,password:str,mode:str="demo"):
        if Bullex is None: raise RuntimeError(f"Falha ao carregar Bullex: {BULLEX_IMPORT_ERROR}")
        if mode=="real" and os.getenv("NEXUS_ENABLE_REAL","false").lower()!="true":
            raise RuntimeError("Modo REAL bloqueado no servidor")
        async with self._lock:
            self.email,self.password,self.mode=email,password,mode
            await asyncio.wait_for(asyncio.to_thread(self._connect_sync), timeout=25)
            if not self._task or self._task.done(): self._task=asyncio.create_task(self._watchdog())
        return self.status()

    def _connect_sync(self):
        self.api=Bullex(self.email,self.password)
        ok,reason=self.api.connect()
        if not ok:
            self.connected=False; self.last_error=str(reason); raise RuntimeError(str(reason))
        self.api.change_balance("REAL" if self.mode=="real" else "PRACTICE")
        self.connected=True; self.last_error=None; self.last_ok=time.time()

    async def _watchdog(self):
        while self.email and self.password:
            try:
                ok=bool(self.api and await asyncio.to_thread(self.api.check_connect))
                if not ok:
                    self.connected=False
                    await asyncio.wait_for(asyncio.to_thread(self._connect_sync), timeout=25)
                self.connected=True; self.last_ok=time.time()
            except Exception as e:
                self.connected=False; self.last_error=str(e)
            await asyncio.sleep(5)

    async def ensure_connected(self,mode:Optional[str]=None):
        desired=mode or self.mode
        async with self._lock:
            ok=False
            try: ok=bool(self.api and await asyncio.to_thread(self.api.check_connect))
            except Exception: pass
            if ok:
                self.connected=True
                if desired!=self.mode:
                    await asyncio.to_thread(self.api.change_balance,"REAL" if desired=="real" else "PRACTICE")
                    self.mode=desired
                return self.status()
            if not self.email or not self.password: raise RuntimeError("Bullex desconectada e sem credenciais carregadas")
            self.mode=desired
            await asyncio.wait_for(asyncio.to_thread(self._connect_sync), timeout=25)
            return self.status()

    def status(self):
        return {"broker":"BULLEX","connected":self.connected,"mode":self.mode,"last_ok":self.last_ok or None,"last_error":self.last_error}

    def _asset(self,a): return str(a or "").upper().replace("/","").replace(" ","")

    async def payout(self,asset:str,operation_type:str="Binária"):
        await self.ensure_connected(self.mode)
        asset=self._asset(asset); kind=str(operation_type).lower()
        if "digital" in kind:
            value=await asyncio.to_thread(self.api.get_digital_payout,asset)
            return max(0,float(value or 0)/100 if float(value or 0)>1 else float(value or 0))
        profits=await asyncio.to_thread(self.api.get_all_profit)
        item=(profits or {}).get(asset,{})
        return max(0,float(item.get("turbo",item.get("binary",0)) or 0))

    async def order_and_result(self,mode:str,asset:str,direction:str,amount:float,expiration:int,operation_type:str="Binária"):
        await self.ensure_connected(mode)
        asset=self._asset(asset); direction=str(direction).lower(); kind=str(operation_type).lower()
        if "digital" in kind:
            result=await asyncio.to_thread(self.api.buy_digital_spot,asset,amount,direction,expiration)
        else:
            result=await asyncio.to_thread(self.api.buy,amount,asset,direction,expiration)
        if not isinstance(result,(tuple,list)) or len(result)<2:
            raise RuntimeError(f"Resposta inválida Bullex: {result!r}")
        ok,oid=result[0],result[1]
        if not ok or oid in (None,False,""):
            raise RuntimeError(f"Ordem recusada pela Bullex: {oid!r}")
        checker=self.api.check_win_digital_v2 if "digital" in kind else self.api.check_win_v4
        profit=await asyncio.to_thread(checker,oid)
        if isinstance(profit,(tuple,list)): profit=profit[-1] if profit else 0
        profit=float(profit or 0)
        return {"order_id":oid,"win":profit>0,"profit":profit}

adapter=Adapter()
