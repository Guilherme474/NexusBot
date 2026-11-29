import asyncio, logging, os, time
from typing import Optional
try:
    import exnova.api as exnova_api
    from exnova.stable_api import ExNova
    from exnova_compat import install_websocket_compat
    install_websocket_compat(exnova_api)
except Exception as e:
    ExNova=None
    EXNOVA_IMPORT_ERROR=f"{type(e).__name__}: {e}"

class Adapter:
    def __init__(self):
        self.api=None; self.email=None; self.password=None; self.mode="demo"
        self.connected=False; self.last_error=None; self.last_ok=0.0
        self._task=None; self._lock=asyncio.Lock()
        self.execution={"stage":"IDLE","ts":time.time()}; self._option_catalog={}

    async def connect(self,email:str,password:str,mode:str="demo"):
        if ExNova is None: raise RuntimeError(f"Falha ao carregar Exnova: {EXNOVA_IMPORT_ERROR}")
        if mode=="real" and os.getenv("NEXUS_ENABLE_REAL","false").lower()!="true":
            raise RuntimeError("Modo REAL bloqueado no servidor")
        async with self._lock:
            self.email,self.password,self.mode=email,password,mode
            await asyncio.to_thread(self._connect_sync)
            if not self._task or self._task.done(): self._task=asyncio.create_task(self._watchdog())
        return self.status()

    def _connect_sync(self):
        self.api=ExNova(self.email,self.password)
        ok,reason=self.api.connect()
        if not ok:
            self.connected=False; self.last_error=str(reason); raise RuntimeError(str(reason))
        self.api.change_balance("REAL" if self.mode=="real" else "PRACTICE")
        self.connected=True; self.last_error=None; self.last_ok=time.time()

    async def _watchdog(self):
        while self.email and self.password:
            try:
                ok=bool(self.api and await asyncio.to_thread(self.api.check_connect))
                if not ok: self.connected=False; await asyncio.to_thread(self._connect_sync)
                self.connected=True; self.last_ok=time.time(); await asyncio.sleep(5)
            except Exception as e:
                self.connected=False; self.last_error=str(e); await asyncio.sleep(5)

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
            if not self.email or not self.password: raise RuntimeError("Exnova desconectada e sem credenciais carregadas")
            self.mode=desired; await asyncio.to_thread(self._connect_sync); return self.status()

    def status(self):
        return {"broker":"EXNOVA","connected":self.connected,"mode":self.mode,"last_ok":self.last_ok or None,"last_error":self.last_error}

    def _asset(self,a): return str(a or "").upper().replace("/","").replace(" ","")

    def _sync_binary_assets(self):
        # Payout discovery already fetched this catalog. Reuse the Exnova
        # response so sending an order does not add another network request.
        self._option_catalog={}
        connection=getattr(self.api,"api",None)
        response=getattr(connection,"api_option_init_all_result",None)
        if not isinstance(response,dict) or response.get("isSuccessful") is not True:
            return
        catalog=response.get("result")
        if not isinstance(catalog,dict): return
        self._option_catalog=catalog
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
                code=self._asset(name.split(".",1)[-1])
                if code: actives[code]=active_id

    def _resolve_binary_asset(self,asset):
        code=self._asset(asset)
        # This is the dictionary ExNova.buy uses for the broker's active ID.
        actives=self.api.get_all_ACTIVES_OPCODE()
        if code not in actives:
            raise RuntimeError(f"Ativo {asset} não disponível no catálogo de ordens binárias da Exnova")
        logging.getLogger("nexus.exnova").warning(
            "EXNOVA_ASSET_RESOLVED asset=%s active_id=%s",code,actives[code])
        return code

    def _refresh_binary_catalog_sync(self):
        # Refresh the live instrument catalog for execution. The payout values
        # returned by get_all_profit are deliberately ignored: Nexus Binary has
        # already approved the signal and payout must not block order placement.
        api=self.api
        if api is None:
            raise RuntimeError("Sessão Exnova indisponível")
        try:
            api.get_all_profit()
        except Exception as exc:
            logging.getLogger("nexus.exnova").warning(
                "EXNOVA_CATALOG_REFRESH_PAYOUT_UNAVAILABLE error=%s",exc)
        if api is not self.api:
            raise RuntimeError("Sessão Exnova mudou durante a atualização do catálogo")
        self._sync_binary_assets()
        if not self._option_catalog.get("turbo",{}).get("actives"):
            raise RuntimeError("Catálogo Turbo da Exnova indisponível para validar o ativo M1/M5")

    def _catalog_product_entry(self,asset,product):
        section=self._option_catalog.get(product,{})
        entries=section.get("actives",{}) if isinstance(section,dict) else {}
        for raw_id,entry in (entries.items() if isinstance(entries,dict) else ()):
            if not isinstance(entry,dict): continue
            name=entry.get("name")
            if isinstance(name,str) and self._asset(name.split(".",1)[-1])==asset:
                if entry.get("enabled") is False or entry.get("is_suspended") is True:
                    return None
                return entry
        return None

    async def payout(self,asset:str,operation_type:str="Binária",expiration:int=1):
        await self.ensure_connected(self.mode)
        if int(expiration) not in (1,5):
            raise RuntimeError(f"Expiração M{expiration} não validada na Exnova")
        asset=self._asset(asset); kind=str(operation_type).lower()
        if "blitz" in kind:
            raise RuntimeError("Blitz não validado no adapter Exnova")
        if "digital" in kind:
            value=float(await asyncio.to_thread(self.api.get_digital_current_profit,asset,int(expiration)) or 0)/100
            return value
        profits=await asyncio.to_thread(self.api.get_all_profit)
        self._sync_binary_assets()
        if not self._catalog_product_entry(asset,"turbo"):
            raise RuntimeError(f"Ativo {asset} sem opção Turbo disponível para M{expiration} na Exnova")
        item=(profits or {}).get(asset,{})
        value=float(item.get("turbo",0) or 0)
        return value

    async def order_and_result(self,mode:str,asset:str,direction:str,amount:float,expiration:int,operation_type:str="Binária"):
        await self.ensure_connected(mode)
        if int(expiration) not in (1,5):
            raise RuntimeError(f"Expiração M{expiration} não validada na Exnova")
        asset=self._asset(asset); direction=str(direction).lower(); kind=str(operation_type).lower()
        if "digital" in kind:
            result=await asyncio.to_thread(self.api.buy_digital_spot,asset,amount,direction,expiration)
        else:
            await asyncio.to_thread(self._refresh_binary_catalog_sync)
            if not self._catalog_product_entry(asset,"turbo"):
                raise RuntimeError(f"Ativo {asset} sem opção Turbo disponível no catálogo da Exnova")
            asset=self._resolve_binary_asset(asset)
            result=await asyncio.to_thread(self.api.buy,amount,asset,direction,expiration)
        if not isinstance(result,(tuple,list)) or len(result)<2: raise RuntimeError(f"Resposta inválida Exnova: {result!r}")
        ok,oid=result[0],result[1]
        if not ok or oid in (None,False,""): raise RuntimeError(f"Ordem recusada pela Exnova: {oid!r}")
        profit=await asyncio.to_thread(self.api.check_win_digital_v2 if "digital" in kind else self.api.check_win_v4,oid)
        if isinstance(profit,(tuple,list)): profit=profit[-1] if profit else 0
        profit=float(profit or 0)
        return {"order_id":oid,"win":profit>0,"profit":profit}

adapter=Adapter()
