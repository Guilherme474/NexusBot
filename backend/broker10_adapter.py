"""NEXUS executor for the independent Broker10 client."""
import asyncio
import os
import time

from broker10_client import Client


class Adapter:
    def __init__(self):
        self.api = None
        self.email = self.password = None
        self.mode = "demo"
        self.connected = False
        self.last_error = None
        self.last_ok = 0.0
        self._task = None
        self._lock = asyncio.Lock()

    @staticmethod
    def _validate_mode(mode):
        if mode not in ("demo", "real"):
            raise RuntimeError("Modo de conta inválido")
        if mode == "real" and os.getenv("NEXUS_ENABLE_REAL", "false").lower() != "true":
            raise RuntimeError("Modo REAL bloqueado no servidor")

    async def _connect_locked(self, email, password, mode):
        self._validate_mode(mode)
        if self.api:
            await asyncio.to_thread(self.api.close)
        self.api = None
        self.connected = False
        client = Client()
        try:
            await asyncio.to_thread(client.connect, email, password, mode)
            self.api = client
            self.email, self.password, self.mode = email, password, mode
            self.connected = True
            self.last_error = None
            self.last_ok = time.time()
        except Exception as exc:
            self.last_error = str(exc)
            raise

    async def connect(self, email, password, mode="demo"):
        self._validate_mode(mode)
        if self._lock.locked():
            raise RuntimeError("Aguarde a operação atual da Broker 10 antes de reconectar")
        async with self._lock:
            # A failed explicit login must not reconnect a previous account.
            self.email = self.password = None
            if self._task:
                self._task.cancel()
                self._task = None
            await self._connect_locked(email, password, mode)
            if not self._task or self._task.done():
                self._task = asyncio.create_task(self._watchdog())
        return self.status()

    async def _ensure_locked(self, mode):
        self._validate_mode(mode)
        if self.api and self.api.check_connect():
            if mode != self.mode:
                await asyncio.to_thread(self.api.change_balance, mode)
                self.mode = mode
            self.connected = True
            self.last_error = None
            self.last_ok = time.time()
            return
        self.connected = False
        if not self.email or not self.password:
            raise RuntimeError("Conecte sua conta Broker 10 em Ajustes")
        await self._connect_locked(self.email, self.password, mode)

    async def ensure_connected(self, mode=None):
        async with self._lock:
            await self._ensure_locked(mode or self.mode)
        return self.status()

    async def _watchdog(self):
        while self.email and self.password:
            await asyncio.sleep(5)
            # Never replace the WebSocket/balance while an order awaits its result.
            if self._lock.locked():
                continue
            try:
                await self.ensure_connected(self.mode)
            except Exception as exc:
                self.connected = False
                self.last_error = str(exc)
                await asyncio.sleep(10)

    async def disconnect(self):
        if self._lock.locked():
            raise RuntimeError("Aguarde o resultado da Broker 10 antes de desconectar")
        async with self._lock:
            self.email = self.password = None
            if self._task:
                self._task.cancel()
                self._task = None
            if self.api:
                await asyncio.to_thread(self.api.close)
            self.api = None
            self.connected = False

    def status(self):
        connected = bool(self.connected and self.api and self.api.check_connect())
        return {"broker": "BROKER 10", "connected": connected, "mode": self.mode,
                "last_ok": self.last_ok or None, "last_error": self.last_error}

    async def payout(self, asset, operation_type="Binária"):
        async with self._lock:
            await self._ensure_locked(self.mode)
            return await asyncio.to_thread(self.api.payout, asset, operation_type)

    async def order_and_result(self, mode, asset, direction, amount, expiration, operation_type="Binária"):
        async with self._lock:
            await self._ensure_locked(mode)
            return await asyncio.to_thread(self.api.order_and_result, asset, str(direction).lower(),
                                           float(amount), expiration, mode, operation_type)


adapter = Adapter()
