"""NEXUS Quotex execution adapter.

Uses the public PyQuotex WebSocket client behind the same adapter contract as
IQ Option/Exnova. Credentials remain in NEXUS's encrypted vault; the upstream
library's plaintext session.json persistence is deliberately disabled.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any

from cloud_engine import user_dir

log = logging.getLogger("nexus.quotex")


def _disable_plaintext_session_files() -> None:
    """Keep the upstream library's SSID in memory instead of a shared file."""
    try:
        from pyquotex import stable_api
    except ImportError as exc:
        raise RuntimeError("Biblioteca PyQuotex não instalada no servidor") from exc

    def memory_load_session(email: str, user_agent: str | None = None) -> dict[str, Any]:
        return {"cookies": None, "token": None, "user_agent": user_agent or "NEXUS Bot"}

    def memory_update_session(email: str, data: dict[str, Any]) -> dict[str, Any]:
        return dict(data)

    stable_api.load_session = memory_load_session
    stable_api.update_session = memory_update_session


_disable_plaintext_session_files()


class QuotexAdapter:
    """Async broker adapter for the NEXUS execution worker."""

    broker_code = "QUOTEX"

    def __init__(self, uid: str):
        self.uid = str(uid)
        self.email: str | None = None
        self.password: str | None = None
        self.mode = "demo"
        self.connected = False
        self.api: Any = None
        self.client: Any = None
        self.last_error: str | None = None
        self._order_lock = asyncio.Lock()
        self._data_dir = Path(user_dir(self.uid)) / "quotex"
        self._data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

    def status(self) -> dict[str, Any]:
        api_state = getattr(getattr(self.client, "api", None), "state", None)
        try:
            from pyquotex.global_value import WebsocketStatus
            socket_connected = api_state is not None and api_state.status == WebsocketStatus.CONNECTED
        except Exception:
            socket_connected = False
        connected = bool(self.client and self.connected and socket_connected)
        self.connected = connected
        return {
            "broker": "Quotex",
            "connected": connected,
            "mode": self.mode,
            "last_error": self.last_error,
        }

    async def connect(self, email: str, password: str, mode: str = "demo") -> dict[str, Any]:
        from pyquotex.stable_api import Quotex

        desired = "real" if str(mode).lower() == "real" else "demo"
        await self.disconnect()
        self.email, self.password, self.mode = email, password, desired
        self.client = Quotex(
            email=email,
            password=password,
            lang="pt",
            root_path=str(self._data_dir),
            user_data_dir=str(self._data_dir / "browser"),
        )
        self.client.set_account_mode("REAL" if desired == "real" else "PRACTICE")
        self.api = self.client.api
        try:
            ok, reason = await self.client.connect()
            if not ok:
                raise RuntimeError(str(reason or "A Quotex recusou a conexão"))
            self.api = self.client.api
            self.connected = True
            self.last_error = None
            balance = await self.client.get_balance()
            return {"ok": True, "connected": True, "mode": desired,
                    "broker_balance": round(float(balance), 2)}
        except Exception as exc:
            self.last_error = str(exc)[:240]
            self.connected = False
            try:
                await self.client.close()
            except Exception:
                pass
            self.client = None
            self.api = None
            raise

    async def ensure_connected(self, mode: str = "demo") -> None:
        desired = "real" if str(mode).lower() == "real" else "demo"
        if self.client is None or not self.status().get("connected"):
            if not self.email or not self.password:
                raise RuntimeError("Conecte sua conta Quotex no Nexus Bot")
            await self.connect(self.email, self.password, desired)
            return
        if desired != self.mode:
            await self.client.change_account("REAL" if desired == "real" else "PRACTICE")
            self.mode = desired

    async def get_balance(self, mode: str | None = None) -> float:
        await self.ensure_connected(mode or self.mode)
        value = float(await self.client.get_balance())
        if value < 0:
            raise RuntimeError("A Quotex retornou um saldo inválido")
        return round(value, 2)

    async def order_and_result(
        self,
        mode: str,
        asset: str,
        direction: str,
        amount: float,
        expiration: int,
        operation_type: str = "Binária",
        signal_time: float | None = None,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        """Open one fixed-time order and wait for that order's settlement."""
        from pyquotex import expiration as qx_expiration

        async with self._order_lock:
            await self.ensure_connected(mode)
            duration = 300 if int(expiration) == 5 else 60
            symbol = str(asset or "").strip().upper().replace("/", "").replace(" ", "")
            if symbol.endswith("_OTC"):
                symbol = symbol[:-4] + "_otc"
            if not symbol:
                raise RuntimeError("Ativo Quotex inválido")
            action = str(direction).strip().lower()
            if action not in ("call", "put"):
                raise RuntimeError("Direção Quotex inválida")
            stake = round(float(amount), 2)
            if stake <= 0:
                raise RuntimeError("Valor de entrada inválido")

            client = self.client
            api = client.api
            await client.start_realtime_price(symbol, duration)
            server_now = int(await client.get_server_time())
            if signal_time is not None and time.time() > float(signal_time) + 8:
                raise RuntimeError("Sinal Quotex expirado; entrada não enviada")
            expiry_at = qx_expiration.get_expiration_time_quotex(server_now, duration)
            await api.settings_apply(symbol, expiry_at, is_fast_option=True, end_time=expiry_at)

            api.buy_id = None
            api.buy_successful = None
            api.slots.buy_confirm.clear()
            request_id = qx_expiration.get_timestamp()
            payload = {
                "asset": symbol,
                "amount": stake,
                "time": expiry_at,
                "action": action,
                "isDemo": api.account_type,
                "tournamentId": api.tournament_id,
                "requestId": request_id,
                "optionType": 3,
            }
            await api.send_websocket_request('42["tick"]')
            # Exactly one order frame is sent. The upstream Buy channel currently
            # sends this same frame twice; bypass it to prevent duplicate entries.
            await api.send_websocket_request(
                '42["orders/open",' + json.dumps(payload, separators=(",", ":")) + "]"
            )
            try:
                confirmation = await api.slots.buy_confirm.wait(timeout=15)
            except asyncio.TimeoutError as exc:
                raise RuntimeError("A Quotex não confirmou a ordem; execução interrompida") from exc
            order_id = api.buy_id or (confirmation or {}).get("id")
            if order_id is None:
                raise RuntimeError("A Quotex não retornou o identificador da ordem")

            status, profit = await client.check_win(order_id, duration=duration)
            status = str(status or "").lower()
            net_profit = round(float(profit or 0), 2)
            self.api = api
            self.connected = True
            self.last_error = None
            return {
                "win": status == "win",
                "draw": status == "draw",
                "profit": net_profit,
                "order_id": str(order_id),
                "status": status,
            }

    async def disconnect(self) -> None:
        client, self.client = self.client, None
        self.api = None
        self.connected = False
        if client is not None:
            try:
                await client.close()
            except Exception as exc:
                self.last_error = str(exc)[:240]
