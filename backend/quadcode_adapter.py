"""Quadcode-family broker adapter shared by Avalon, Polarium, Shiver and Broker 10.

The credentials and order state stay isolated by NEXUS UID and broker. The
actual SDK session runs in the private multi-broker bridge service.
"""
import asyncio
import hashlib
import math
import os
import time
import uuid

import requests


class Bridge:
    def __init__(self, uid, broker):
        if not uid:
            raise ValueError("Identidade NEXUS obrigatória")
        if broker not in {"avalon", "polarium", "shiver", "broker10"}:
            raise ValueError("Corretora Quadcode inválida")
        self.account = hashlib.sha256(uid.encode()).hexdigest()
        self.broker = broker

    def call(self, method, path, *, payload=None, params=None, timeout=12):
        url = (os.getenv("QUADCODE_BRIDGE_URL") or os.getenv("SAFIRION_BRIDGE_URL", "")).rstrip("/")
        token = os.getenv("QUADCODE_BRIDGE_TOKEN") or os.getenv("SAFIRION_BRIDGE_TOKEN", "")
        if not url or not token:
            raise RuntimeError("Ponte de corretoras ainda não configurada no servidor")
        try:
            response = requests.request(
                method,
                f"{url}/v1/{self.broker}/accounts/{self.account}{path}",
                json=payload,
                params=params,
                headers={"Authorization": "Bearer " + token},
                timeout=(3, timeout),
                allow_redirects=False,
            )
            data = response.json()
        except (requests.RequestException, ValueError):
            raise RuntimeError("Ponte da corretora sem resposta; nenhuma ordem será reenviada automaticamente") from None
        if not response.ok:
            raise RuntimeError(str(data.get("detail") or "Serviço da corretora indisponível"))
        return data

    def get_balance(self):
        value = float(self.call("GET", "/balance")["balance"])
        if not math.isfinite(value) or value < 0:
            raise RuntimeError("Saldo da corretora inválido")
        return value


class Adapter:
    def __init__(self, uid, broker, display_name):
        self.api = Bridge(uid, broker)
        self.broker_code = broker
        self.display_name = display_name
        self.email = self.password = None
        self.mode = "demo"
        self.connected = False
        self.last_error = None
        self.last_ok = 0.0
        self._task = None
        self._lock = asyncio.Lock()
        self._quotes = {}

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
            data = await asyncio.to_thread(self.api.call, "GET", "/status", timeout=3)
            return self._update(data)
        except Exception:
            self.connected = False
            self.last_error = f"Conexão {self.display_name} indisponível"
            return self.status()

    async def connect(self, email, password, mode="demo"):
        self._allow(mode)
        async with self._lock:
            try:
                data = await asyncio.to_thread(
                    self.api.call,
                    "POST",
                    "/connect",
                    payload={"email": email, "password": password, "mode": mode},
                    timeout=65,
                )
                if data.get("connected") is not True or data.get("mode") != mode:
                    raise RuntimeError(f"{self.display_name} não confirmou a conta solicitada")
                self.email, self.password = email, password
                self._quotes.clear()
                self._update(data)
                if not self._task or self._task.done():
                    self._task = asyncio.create_task(self._watchdog())
                return self.status()
            except Exception as exc:
                self.connected = False
                self.last_error = str(exc)[:240]
                raise

    async def _watchdog(self):
        while self.email and self.password:
            await asyncio.sleep(5)
            await self.refresh_status()

    async def ensure_connected(self, mode=None):
        desired = mode or self.mode
        self._allow(desired)
        await self.refresh_status()
        if self.connected and self.mode == desired:
            return self.status()
        if not self.email or not self.password:
            raise RuntimeError(f"Conecte sua conta {self.display_name} em Ajustes")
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
        return {
            "broker": self.display_name.upper(),
            "connected": self.connected,
            "mode": self.mode,
            "last_error": self.last_error,
            "last_ok": self.last_ok or None,
        }

    async def payout(self, asset, operation_type="Binária"):
        await self.ensure_connected(self.mode)
        data = await asyncio.to_thread(
            self.api.call,
            "GET",
            "/payout",
            params={"asset": asset, "operation_type": operation_type},
        )
        payout = float(data["payout"])
        if not math.isfinite(payout) or not 0 < payout <= 1:
            raise RuntimeError(f"Payout {self.display_name} indisponível")
        self._quotes[(asset, operation_type)] = payout
        return payout

    async def order_and_result(
        self, mode, asset, direction, amount, expiration, operation_type="Binária",
        *, expires_at=None, min_payout=0,
    ):
        await self.ensure_connected(mode)
        if expires_at is None:
            raise RuntimeError(f"Vencimento do sinal NEXUS obrigatório em {self.display_name}")
        if expiration not in (1, 5):
            raise RuntimeError(f"{self.display_name}: somente entradas M1/M5 estão habilitadas")
        payout = self._quotes.get((asset, operation_type))
        if payout is None:
            payout = await self.payout(asset, operation_type)
        request_id = uuid.uuid4().hex
        payload = {
            "request_id": request_id,
            "mode": mode,
            "asset": asset,
            "direction": str(direction).lower(),
            "amount": amount,
            "expiration": expiration,
            "operation_type": operation_type,
            "expires_at": int(expires_at),
            "min_payout": max(payout, float(min_payout or 0)),
        }
        data = await asyncio.to_thread(self.api.call, "POST", "/order", payload=payload)
        deadline = time.monotonic() + expiration * 60 + 110
        failures = 0
        while data.get("state") == "pending":
            if time.monotonic() >= deadline:
                raise RuntimeError(f"Resultado {self.display_name} pendente; confira o histórico")
            await asyncio.sleep(0.5)
            try:
                data = await asyncio.to_thread(self.api.call, "GET", "/order/" + request_id)
                failures = 0
            except RuntimeError:
                failures += 1
                if failures >= 3:
                    raise
        if data.get("state") != "done":
            raise RuntimeError(data.get("error") or f"Resultado {self.display_name} não confirmado")
        result = data["result"]
        if not math.isfinite(float(result["profit"])):
            raise RuntimeError(f"Resultado {self.display_name} inválido")
        return result
