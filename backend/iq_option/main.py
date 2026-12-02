import asyncio, logging, math, os, time, threading
from typing import Literal, Optional

# iqoptionapi stores balance_id and several response maps at module/class scope.
# Serialize account-sensitive SDK calls across all per-user adapters.
_IQ_API_LOCK = threading.RLock()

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
        self._binary_catalog={}
        self._binary_quotes={}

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
        with _IQ_API_LOCK:
            self._binary_catalog={}
            self._binary_quotes={}
            self.api=IQ_Option(self.email,self.password)
            ok,reason=self.api.connect()
            if not ok:
                self.connected=False; self.last_error=str(reason); raise RuntimeError(str(reason))
            self.api.change_balance("REAL" if self.mode=="real" else "PRACTICE")
            self.connected=True; self.last_error=None; self.last_ok=time.time()

    def _check_connect_sync(self):
        with _IQ_API_LOCK:
            return bool(self.api and self.api.check_connect())

    def _change_balance_sync(self, mode):
        with _IQ_API_LOCK:
            self.api.change_balance("REAL" if mode=="real" else "PRACTICE")

    def _read_payout_sync(self, api):
        with _IQ_API_LOCK:
            profits=api.get_all_profit()
            if api is not self.api:
                raise RuntimeError("Sessão da corretora mudou durante a consulta do payout")
            self._sync_binary_assets()
            return profits

    def _submit_order_sync(self, mode, asset, amount, direction, expiration, digital):
        # Re-select this adapter's account immediately before buy(). The SDK's
        # Buyv3 reads iqoptionapi.global_value.balance_id, shared by all users.
        with _IQ_API_LOCK:
            self.api.change_balance("REAL" if mode=="real" else "PRACTICE")
            self._trace("ENVIANDO_ORDEM",asset=asset,direction=direction,amount=amount,
                        expiration=expiration,mode=mode,submitted=True)
            if digital:
                return self.api.buy_digital_spot(asset,amount,direction,expiration)
            return self.api.buy(amount,asset,direction,expiration)

    def _read_balance_sync(self, mode):
        with _IQ_API_LOCK:
            self.api.change_balance("REAL" if mode=="real" else "PRACTICE")
            return self.api.get_balance()

    async def get_balance(self, mode:Optional[str]=None):
        desired=mode or self.mode
        await self.ensure_connected(desired)
        return await asyncio.to_thread(self._read_balance_sync,desired)

    async def _watchdog(self):
        backoff=2
        while self.email and self.password:
            try:
                ok=await asyncio.to_thread(self._check_connect_sync)
                if not ok: self.connected=False; await asyncio.to_thread(self._connect_sync)
                self.connected=True; self.last_ok=time.time(); backoff=2; await asyncio.sleep(5)
            except Exception as e:
                self.connected=False; self.last_error=str(e); await asyncio.sleep(backoff); backoff=min(backoff*2,60)

    async def ensure_connected(self,mode:Optional[str]=None):
        desired=mode or self.mode
        if desired=="real" and os.getenv("NEXUS_ENABLE_REAL","false").lower()!="true": raise RuntimeError("Modo REAL bloqueado no servidor")
        async with self._lock:
            ok=False
            try: ok=await asyncio.to_thread(self._check_connect_sync)
            except Exception: ok=False
            if ok:
                self.connected=True
                if desired!=self.mode:
                    await asyncio.to_thread(self._change_balance_sync,desired)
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
        self._binary_catalog={}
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
                if code:
                    actives[code]=active_id
                    self._binary_catalog.setdefault(kind,{})[code]=(active_id,entry)

    def _binary_candidates(self,asset:str):
        code=self._asset_code(asset)
        candidates=[code]
        # Regular options may be listed as EURUSD-op. Only accept that exact
        # alias from the live catalog; never strip OTC or substitute a pair.
        if not code.endswith(("-OTC","-OP")):
            candidates.append(code+"-OP")
        return candidates

    def _binary_payout(self,asset:str,profits):
        code=self._asset_code(asset)
        normalized={self._asset_code(name): value for name,value in (profits or {}).items()}
        candidates=self._binary_candidates(code)
        diagnostics={}
        self._binary_quotes[code]=None
        for candidate in candidates:
            item=normalized.get(candidate,{})
            if not isinstance(item,dict): item={}
            catalog_entry=self._binary_catalog.get("turbo",{}).get(candidate)
            active_id,entry=catalog_entry if catalog_entry else (None,{})
            available=entry.get("enabled") is not False and entry.get("is_suspended") is not True
            try: payout=float(item.get("turbo",0) or 0)
            except (TypeError,ValueError): payout=0.0
            diagnostics[candidate]={"turbo":item.get("turbo"),"binary":item.get("binary"),
                                    "active_id":active_id,"available":available}
            # stable_api.buy uses turbo for the Bot's M1/M5 entries. A binary
            # (long expiry) payout must not authorize a turbo order.
            if catalog_entry and available and math.isfinite(payout) and 0<=payout<=1:
                self._binary_quotes[code]=(self.api,getattr(self.api,"api",None),self.mode,candidate,active_id)
                logging.getLogger("nexus.iqoption").warning(
                    "IQ_PAYOUT asset=%s resolved=%s active_id=%s product=turbo payout=%.4f",
                    code,candidate,active_id,payout)
                return payout
        logging.getLogger("nexus.iqoption").warning(
            "IQ_PAYOUT_UNAVAILABLE asset=%s product=turbo candidates=%s",code,diagnostics)
        return 0.0

    def _refresh_binary_catalog_sync(self):
        # Execution must resolve the broker instrument independently of payout.
        # get_all_profit refreshes the SDK init/catalog response, but its returned
        # percentages are intentionally ignored here.
        with _IQ_API_LOCK:
            api=self.api
            if api is None:
                raise RuntimeError("Sessão IQ Option indisponível")
            profits=None
            try:
                profits=api.get_all_profit()
            except Exception as exc:
                # A cached live init response may still be usable even when the
                # payout endpoint is unavailable. Payout guides alias choice only;
                # it never blocks an otherwise valid catalog instrument.
                logging.getLogger("nexus.iqoption").warning(
                    "IQ_CATALOG_REFRESH_PAYOUT_UNAVAILABLE error=%s",exc)
            self._binary_profit_catalog={
                self._asset_code(name):value for name,value in (profits or {}).items()
            } if isinstance(profits,dict) else {}
            if api is not self.api:
                raise RuntimeError("Sessão IQ Option mudou durante a atualização do catálogo")
            self._sync_binary_assets()
            if not self._binary_catalog.get("turbo"):
                raise RuntimeError("Catálogo Turbo da IQ Option indisponível para validar o ativo M1/M5")

    def _resolve_binary_asset(self,asset:str,expiration:int):
        if int(expiration) not in (1,5):
            raise RuntimeError(f"Expiração M{expiration} não validada na IQ Option")
        code=self._asset_code(asset)
        actives=self.api.get_all_ACTIVES_OPCODE()
        quote=self._binary_quotes.get(code)
        if quote:
            quote_api,quote_connection,quote_mode,preferred,preferred_id=quote
            if (quote_api is self.api and quote_connection is getattr(self.api,"api",None)
                    and quote_mode==self.mode):
                # Keep order routing on the exact Turbo instrument whose payout
                # was validated. Never silently fall back to a classic/static ID.
                candidates=[preferred]
            else:
                candidates=self._binary_candidates(code)
        else:
            candidates=self._binary_candidates(code)
        if len(candidates)>1:
            profit_catalog=getattr(self,"_binary_profit_catalog",{})
            def has_turbo_payout(candidate):
                item=profit_catalog.get(candidate,{})
                try:
                    value=float(item.get("turbo",0) or 0) if isinstance(item,dict) else 0.0
                except (TypeError,ValueError):
                    value=0.0
                return math.isfinite(value) and value>0
            # Stable sort preserves the exact regular alias first when both
            # products are available, but selects the alias if only it pays.
            candidates=sorted(candidates,key=lambda candidate:not has_turbo_payout(candidate))
        for candidate in candidates:
            item=self._binary_catalog.get("turbo",{}).get(candidate)
            if not item:
                continue
            active_id,entry=item
            if entry.get("enabled") is False or entry.get("is_suspended") is True:
                continue
            if actives.get(candidate)!=active_id:
                continue
            return self._resolve_asset(candidate)
        raise RuntimeError(f"Ativo {asset} não disponível no catálogo Turbo da IQ Option para M{expiration}")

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

    async def payout(self,asset:str,operation_type:str="Binária",expiration:int=1):
        await self.ensure_connected(self.mode)
        if int(expiration) not in (1,5):
            raise RuntimeError(f"Expiração M{expiration} não validada na IQ Option")
        asset=self._asset_code(asset)
        kind=str(operation_type).lower()
        if "blitz" in kind: raise RuntimeError("Blitz não validado no adapter IQ Option")
        if "digital" in kind:
            data=await asyncio.to_thread(self.api.get_digital_current_profit,asset,int(expiration))
            return max(0,float(data or 0)/100)
        self._binary_quotes[asset]=None
        api=self.api
        connection=getattr(api,"api",None)
        mode=self.mode
        profits=await asyncio.to_thread(self._read_payout_sync,api)
        if api is not self.api or connection is not getattr(self.api,"api",None) or mode!=self.mode:
            raise RuntimeError("Sessão da corretora mudou durante a consulta do payout; aguarde o próximo sinal")
        return self._binary_payout(asset,profits)

    async def order_and_result(self,mode:str,asset:str,direction:str,amount:float,expiration:int,operation_type:str="Binária"):
        raw_asset=asset
        if int(expiration) not in (1,5):
            raise RuntimeError(f"Expiração M{expiration} não validada na IQ Option")
        asset=self._asset_code(asset)
        direction=str(direction).lower()
        self._trace("PREPARANDO",asset=asset,direction=direction,amount=amount,expiration=expiration,mode=mode,submitted=False)
        try:
            await self.ensure_connected(mode)
            if mode!=self.mode:
                self.mode=mode
            kind=str(operation_type).lower()
            if "blitz" in kind: raise RuntimeError("Blitz não validado no adapter IQ Option")
            if "digital" in kind:
                asset=self._resolve_asset(asset)
            else:
                await asyncio.to_thread(self._refresh_binary_catalog_sync)
                asset=self._resolve_binary_asset(asset,expiration)
            # From this point the broker request may reach IQ Option. If the
            # transport fails, keep the operation blocked until it is checked.
            self._trace("PREPARANDO_ENVIO",asset=asset,direction=direction,amount=amount,
                        expiration=expiration,mode=mode,submitted=False)
            result=await asyncio.to_thread(self._submit_order_sync,mode,asset,amount,direction,expiration,"digital" in kind)
            if not isinstance(result,(tuple,list)) or len(result)<2:
                raise RuntimeError(f"Resposta inválida ao enviar ordem: {result!r}")
            ok,oid=result[0],result[1]
            if not ok or oid in (None,False,""):
                self._trace("ORDEM_RECUSADA",asset=asset,direction=direction,amount=amount,
                            expiration=expiration,mode=mode,submitted=False,broker_response=repr(oid))
                raise RuntimeError(f"Ordem recusada pela IQ Option: {oid!r}")
            self._trace("ORDEM_CONFIRMADA",asset=asset,order_id=str(oid),direction=direction,amount=amount,expiration=expiration,mode=mode,submitted=True)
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
            submitted=bool(self.execution.get("submitted",False))
            self._trace("ERRO_ORDEM",asset=asset or raw_asset,error=str(e),mode=mode,submitted=submitted)
            raise

adapter=Adapter()
