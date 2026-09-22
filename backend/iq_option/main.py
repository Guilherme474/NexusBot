import asyncio, logging, os, time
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
        self.execution={"stage":"IDLE","ts":time.time()}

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

    def _trace(self,stage:str,**details):
        self.execution={"stage":stage,"ts":time.time(),**details}

    def _asset_code(self,asset:str):
        return str(asset or "").upper().replace("/","").replace(" ","")

    def _sync_binary_assets(self):
        # get_all_profit already fetched this catalog. Reuse it instead of
        # starting another potentially blocking discovery at the entry time.
        connection=getattr(self.api,"api",None)
        response=getattr(connection,"api_option_init_all_result",None)
        if not isinstance(response,dict) or response.get("isSuccessful") is not True:
            return
        catalog=response.get("result")
        if not isinstance(catalog,dict): return
        actives=self.api.get_all_ACTIVES_OPCODE()
        for kind in ("binary","turbo"):
            section=catalog.get(kind)
            if not isinstance(section,dict): continue
            entries=section.get("actives")
            if not isinstance(entries,dict): continue
            for raw_id,entry in entries.items():
                if not isinstance(entry,dict): continue
                name=entry.get("name")
                if not isinstance(name,str) or not name: continue
                try: active_id=int(raw_id)
                except (TypeError,ValueError): continue
                if active_id<=0: continue
                code=self._asset_code(name.split(".",1)[-1])
                if code: actives[code]=active_id

    def _resolve_asset(self,asset:str):
        code=self._asset_code(asset)
        # Use the same dictionary read by stable_api.buy, including broker IDs
        # added after the library's bundled static list was published.
        actives=self.api.get_all_ACTIVES_OPCODE()
        if code not in actives:
            raise RuntimeError(f"Ativo {asset} não suportado para ordem Binária pela iqoptionapi")
        logging.getLogger("nexus.iqoption").warning(
            "IQ_ASSET_RESOLVED asset=%s active_id=%s",code,actives[code])
        return code

    async def payout(self,asset:str,operation_type:str="Binária"):
        await self.ensure_connected(self.mode)
        asset=self._asset_code(asset)
        kind=str(operation_type).lower()
        if "blitz" in kind: raise RuntimeError("Blitz não validado no adapter IQ Option")
        if "digital" in kind:
            data=await asyncio.to_thread(self.api.get_digital_current_profit,asset,1)
            return max(0,float(data or 0)/100)
        profits=await asyncio.to_thread(self.api.get_all_profit)
        self._sync_binary_assets()
        item=(profits or {}).get(asset,{})
        return max(0,float(item.get("turbo",item.get("binary",0)) or 0))

    async def order_and_result(self,mode:str,asset:str,direction:str,amount:float,expiration:int,operation_type:str="Binária"):
        raw_asset=asset
        asset=self._asset_code(asset)
        direction=str(direction).lower()
        self._trace("PREPARANDO",asset=asset,direction=direction,amount=amount,expiration=expiration,mode=mode)
        try:
            await self.ensure_connected(mode)
            if mode!=self.mode:
                await asyncio.to_thread(self.api.change_balance,"REAL" if mode=="real" else "PRACTICE")
                self.mode=mode
            kind=str(operation_type).lower()
            if "blitz" in kind: raise RuntimeError("Blitz não validado no adapter IQ Option")
            asset=self._resolve_asset(asset)
            self._trace("ENVIANDO_ORDEM",asset=asset,direction=direction,amount=amount,expiration=expiration,mode=mode)
            if "digital" in kind:
                result=await asyncio.to_thread(self.api.buy_digital_spot,asset,amount,direction,expiration)
            else:
                result=await asyncio.to_thread(self.api.buy,amount,asset,direction,expiration)
            if not isinstance(result,(tuple,list)) or len(result)<2:
                raise RuntimeError(f"Resposta inválida ao enviar ordem: {result!r}")
            ok,oid=result[0],result[1]
            if not ok or oid in (None,False,""):
                raise RuntimeError(f"Ordem recusada pela IQ Option: {oid!r}")
            self._trace("ORDEM_CONFIRMADA",asset=asset,order_id=str(oid),direction=direction,amount=amount,expiration=expiration,mode=mode)
            if "digital" in kind:
                profit=await asyncio.to_thread(self.api.check_win_digital_v2,oid)
            else:
                profit=await asyncio.to_thread(self.api.check_win_v4,oid)
            if isinstance(profit,(tuple,list)): profit=profit[-1] if profit else 0
            profit=float(profit or 0)
            self._trace("RESULTADO",asset=asset,order_id=str(oid),profit=profit,mode=mode)
            return {"order_id":oid,"win":profit>0,"profit":profit}
        except Exception as e:
            self.last_error=str(e)
            self._trace("ERRO_ORDEM",asset=asset or raw_asset,error=str(e),mode=mode)
            raise

adapter=Adapter()
