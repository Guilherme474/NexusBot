"""Per-NEXUS-user Safirion connection. The bridge owns one SDK instance per UID."""
import asyncio
import hashlib
import math
import os
import time
import uuid

import requests


class Bridge:
    def __init__(self, uid):
        if not uid:
            raise ValueError("Identidade NEXUS obrigatória na Safirion")
        self.account = hashlib.sha256(uid.encode()).hexdigest()

    def call(self, method, path, *, payload=None, params=None, timeout=12):
        url = os.getenv("SAFIRION_BRIDGE_URL", "").rstrip("/")
        token = os.getenv("SAFIRION_BRIDGE_TOKEN", "")
        if not url or not token:
            raise RuntimeError("Conexão Safirion ainda não configurada no servidor")
        try:
            response = requests.request(method, url + "/v1/accounts/" + self.account + path,
                                        json=payload, params=params,
                                        headers={"Authorization": "Bearer " + token},
                                        timeout=(3, timeout), allow_redirects=False)
            data = response.json()
        except (requests.RequestException, ValueError):
            raise RuntimeError("Safirion sem resposta; nenhuma ordem será reenviada automaticamente") from None
        if not response.ok:
            raise RuntimeError(str(data.get("detail") or "Serviço Safirion indisponível"))
        return data

    def get_balance(self):
        value = float(self.call("GET", "/balance")["balance"])
        if not math.isfinite(value) or value < 0:
            raise RuntimeError("Saldo Safirion inválido")
        return value


class Adapter:
    def __init__(self, uid):
        self.api = Bridge(uid)
        self.email = self.password = None
        self.mode = "demo"
        self.connected = False
        self.last_error = None
        self.last_ok = 0.0
        self._task = None
        self._lock = asyncio.Lock()
        self._connect_requests = 0
        self._quotes = {}
        # Expose whether a Safirion request may have reached the broker.
        # The cloud worker uses this to avoid pausing on pre-submission validation errors.
        self.execution = {"stage": "IDLE", "submitted": False}

    @staticmethod
    def _allow(mode):
        if mode not in ("demo", "real"):
            raise RuntimeError("Tipo de conta inválido")
        if mode == "real" and os.getenv("NEXUS_ENABLE_REAL", "false").lower() != "true":
            raise RuntimeError("Modo REAL bloqueado no servidor")

    def _update(self, data):
        self.connected = data.get("connected") is True
        self.mode = data.get("mode", self.mode)
        self.last_error = data.get("last_error")
        if self.connected:
            self.last_ok = time.time()
        return self.status()

    async def refresh_status(self):
        try:
            return self._update(await asyncio.to_thread(self.api.call, "GET", "/status", timeout=3))
        except Exception:
            self.connected = False
            self.last_error = "Conexão Safirion indisponível"
            return self.status()

    async def connect(self, email, password, mode="demo"):
        self._allow(mode)
        # Mark the requested transition before waiting for the lock. The watchdog
        # must not reconnect the previous mode while DEMO/REAL is being switched.
        self._connect_requests += 1
        try:
            async with self._lock:
                try:
                    data = await asyncio.to_thread(self.api.call, "POST", "/connect",
                        payload={"email": email, "password": password, "mode": mode}, timeout=65)
                    if data.get("connected") is not True or data.get("mode") != mode:
                        raise RuntimeError("A Safirion não confirmou a conta solicitada")
                    self.email, self.password = email, password
                    self._quotes.clear()
                    self._update(data)
                    if not self._task or self._task.done():
                        self._task = asyncio.create_task(self._watchdog())
                    return self.status()
                except Exception:
                    self.connected = False
                    raise
        finally:
            self._connect_requests = max(0, self._connect_requests - 1)

    async def _watchdog(self):
        while self.email and self.password:
            await asyncio.sleep(5)
            status = await self.refresh_status()
            # Recover automatically after a transient Safirion WebSocket/status drop.
            if (not status.get("connected") and self.email and self.password
                    and self._connect_requests == 0):
                try:
                    await self.connect(self.email, self.password, self.mode)
                except Exception:
                    # Keep the watchdog alive and retry on the next interval.
                    continue

    async def ensure_connected(self, mode=None):
        desired = mode or self.mode
        self._allow(desired)
        await self.refresh_status()
        if self.connected and self.mode == desired:
            return self.status()
        if not self.email or not self.password:
            raise RuntimeError("Conecte sua conta Safirion em Ajustes")
        return await self.connect(self.email, self.password, desired)

    async def disconnect(self):
        await asyncio.to_thread(self.api.call, "POST", "/disconnect")
        self.email = self.password = None
        self.connected = False
        self._quotes.clear()
        if self._task:
            self._task.cancel()
            self._task = None

    def status(self):
        return {"broker": "SAFIRION", "connected": self.connected, "mode": self.mode,
                "last_error": self.last_error, "last_ok": self.last_ok or None}

    async def payout(self, asset, operation_type="Binária", expiration=1, expires_at=None):
        await self.ensure_connected(self.mode)
        params={"asset": asset, "operation_type": operation_type, "expiration": int(expiration)}
        if expires_at is not None:
            params["expires_at"] = int(expires_at)
        data = await asyncio.to_thread(self.api.call, "GET", "/payout", params=params)
        payout = float(data["payout"])
        if not math.isfinite(payout) or not 0 <= payout <= 1:
            raise RuntimeError("Payout Safirion retornado em formato inválido")
        self._quotes[(asset, operation_type)] = payout
        return payout

    async def order_and_result(self, mode, asset, direction, amount, expiration,
                               operation_type="Binária", *, expires_at=None):
        self.execution = {"stage": "PREPARING_ORDER", "submitted": False}
        await self.ensure_connected(mode)
        if expires_at is None:
            raise RuntimeError("Vencimento do sinal NEXUS obrigatório na Safirion")
        # Payout is not an execution prerequisite; the approved signal comes from Nexus Binary.
        request_id = uuid.uuid4().hex
        payload = {"request_id": request_id, "mode": mode, "asset": asset,
                   "direction": str(direction).lower(), "amount": amount,
                   "expiration": expiration, "operation_type": operation_type,
                   "expires_at": int(expires_at)}
        # From this point a transport timeout is ambiguous: the bridge may have
        # accepted the request. Keep the fail-safe flag until its durable record
        # proves that validation stopped before the broker submission.
        self.execution = {"stage": "ORDER_REQUEST", "submitted": True}
        data = await asyncio.to_thread(self.api.call, "POST", "/order", payload=payload)
        deadline = time.monotonic() + expiration * 60 + 110
        while data.get("state") == "pending":
            if time.monotonic() >= deadline:
                raise RuntimeError("Resultado Safirion pendente; confira o histórico")
            await asyncio.sleep(.5)
            data = await asyncio.to_thread(self.api.call, "GET", "/order/" + request_id)
        if data.get("state") != "done":
            # Bridge state 'error' is only written before turbo.buy is called;
            # 'uncertain' and a still-pending record may have reached the broker.
            submitted = data.get("state") != "error"
            self.execution = {"stage": "ORDER_RESULT", "submitted": submitted}
            raise RuntimeError(data.get("error") or "Resultado Safirion não confirmado")
        self.execution = {"stage": "ORDER_RESULT", "submitted": True}
        result = data["result"]
        if not math.isfinite(float(result["profit"])):
            raise RuntimeError("Resultado Safirion inválido")
        self.execution = {"stage": "FINALIZADO", "submitted": False}
        return result
