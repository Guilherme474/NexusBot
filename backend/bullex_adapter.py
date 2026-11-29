"""HTTP adapter: Bullex's websocket 1.8 runs in its own service."""
import asyncio
import hashlib
import os
import time
import uuid

import requests


class Bridge:
    def __init__(self, uid):
        if not uid:
            raise ValueError("Identidade NEXUS obrigatória na Bullex")
        self.account = hashlib.sha256(uid.encode()).hexdigest()

    def call(self, method, path, *, payload=None, params=None, timeout=12):
        url = os.getenv("BULLEX_BRIDGE_URL", "").rstrip("/")
        token = os.getenv("BULLEX_BRIDGE_TOKEN", "")
        if not url or not token:
            raise RuntimeError("Serviço Bullex ainda não configurado")
        try:
            response = requests.request(method, url + "/v3/accounts/" + self.account + path,
                                        json=payload, params=params,
                                        headers={"Authorization": f"Bearer {token}"},
                                        timeout=(3, timeout))
        except requests.RequestException as exc:
            raise RuntimeError("Serviço Bullex não respondeu; nenhuma ordem será reenviada automaticamente") from exc
        try:
            data = response.json()
        except ValueError as exc:
            raise RuntimeError("Resposta inválida do serviço Bullex") from exc
        if not response.ok:
            raise RuntimeError(str(data.get("detail") or f"Falha no serviço Bullex ({response.status_code})"))
        return data

    def get_balance(self):
        return float(self.call("GET", "/balance")["balance"])


class Adapter:
    def __init__(self, uid):
        self.api = Bridge(uid)
        self.email = self.password = None
        self.mode = "demo"
        self.connected = False
        self.ready = False
        self.last_error = None
        self.last_ok = 0.0
        self._task = None
        self._lock = asyncio.Lock()

    def _update(self, data):
        self.connected = bool(data.get("connected"))
        self.ready = bool(data.get("ready"))
        self.mode = data.get("mode", self.mode)
        self.last_error = data.get("last_error")
        if self.connected:
            self.last_ok = time.time()
        return self.status()

    async def refresh_status(self):
        try:
            return self._update(await asyncio.to_thread(self.api.call, "GET", "/status", timeout=3))
        except Exception as exc:
            self.connected = self.ready = False
            self.last_error = str(exc)
            return self.status()

    async def connect(self, email, password, mode="demo"):
        if mode == "real" and os.getenv("NEXUS_ENABLE_REAL", "false").lower() != "true":
            raise RuntimeError("Modo REAL bloqueado no servidor")
        async with self._lock:
            try:
                data = await asyncio.to_thread(self.api.call, "POST", "/connect",
                                               payload={"email": email, "password": password, "mode": mode}, timeout=50)
                self._update(data)
                if not self.connected or self.mode != mode:
                    raise RuntimeError("A Bullex não confirmou a conexão no modo solicitado")
                self.email, self.password = email, password
                if not self._task or self._task.done():
                    self._task = asyncio.create_task(self._watchdog())
                return self.status()
            except Exception as exc:
                self.connected = False
                self.last_error = str(exc)
                raise

    async def _watchdog(self):
        while self.email and self.password:
            await asyncio.sleep(5)
            await self.refresh_status()

    async def ensure_connected(self, mode=None):
        desired = mode or self.mode
        if desired == "real" and os.getenv("NEXUS_ENABLE_REAL", "false").lower() != "true":
            raise RuntimeError("Modo REAL bloqueado no servidor")
        await self.refresh_status()
        if self.connected and self.mode == desired:
            return self.status()
        if not self.email or not self.password:
            raise RuntimeError(self.last_error or "Conecte sua conta Bullex em Ajustes")
        return await self.connect(self.email, self.password, desired)

    async def disconnect(self):
        await asyncio.to_thread(self.api.call, "POST", "/disconnect")
        self.email = self.password = None
        self.connected = False
        if self._task:
            self._task.cancel()
            self._task = None

    def status(self):
        return {"broker": "BULLEX", "connected": self.connected, "ready": self.ready,
                "mode": self.mode, "last_ok": self.last_ok or None, "last_error": self.last_error}

    async def payout(self, asset, operation_type="Binária", expiration=1):
        await self.ensure_connected(self.mode)
        if int(expiration) not in (1, 5):
            raise RuntimeError(f"Expiração M{expiration} não validada na Bullex")
        data = await asyncio.to_thread(self.api.call, "GET", "/payout",
                                       params={"asset": asset, "operation_type": operation_type,
                                               "expiration": int(expiration)}, timeout=18)
        return float(data["payout"])

    async def order_and_result(self, mode, asset, direction, amount, expiration, operation_type="Binária"):
        await self.ensure_connected(mode)
        request_id = uuid.uuid4().hex
        payload = {"request_id": request_id, "mode": mode, "asset": asset,
                   "direction": str(direction).lower(), "amount": amount,
                   "expiration": expiration, "operation_type": operation_type}
        # Submit once. Polling the same ID cannot place a second order.
        data = await asyncio.to_thread(self.api.call, "POST", "/order", payload=payload)
        deadline = time.monotonic() + expiration * 60 + 115
        failures = 0
        while data.get("state") == "pending":
            if time.monotonic() >= deadline:
                raise RuntimeError(f"Resultado Bullex pendente ({request_id}); confira o histórico")
            await asyncio.sleep(1)
            try:
                data = await asyncio.to_thread(self.api.call, "GET", f"/order/{request_id}")
                failures = 0
            except RuntimeError:
                failures += 1
                if failures >= 3:
                    raise
        if data.get("state") != "done":
            raise RuntimeError(data.get("error") or "Resultado Bullex não confirmado")
        return data["result"]

