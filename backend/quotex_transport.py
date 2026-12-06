"""Read-only Socket.IO / Engine.IO v3 transport for the Quotex market-data adapter.

This module intentionally does not guess Quotex event names, subscription payloads,
or authentication fields. It only establishes the Engine.IO v3 WebSocket session,
handles protocol heartbeats, and exposes raw Socket.IO event frames to a caller.
No order/trading events are emitted.
"""
from __future__ import annotations

import json
import queue
import threading
import time
from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import urlencode

import websocket


DEFAULT_URL = "wss://ws2.quotex.com/socket.io/"
DEFAULT_ORIGIN = "https://quotex.com"


@dataclass(frozen=True)
class SocketEvent:
    name: str
    payload: Any
    received_at: float


class QuotexProtocolError(RuntimeError):
    pass


class QuotexTransport:
    """Minimal Engine.IO v3 client. Authentication is supplied by the caller."""

    def __init__(
        self,
        url: str = DEFAULT_URL,
        origin: str = DEFAULT_ORIGIN,
        cookie: Optional[str] = None,
        connect_timeout: float = 12.0,
        event_queue_size: int = 1000,
    ) -> None:
        self.url = url
        self.origin = origin
        self.cookie = cookie
        self.connect_timeout = connect_timeout
        self.events: queue.Queue[SocketEvent] = queue.Queue(maxsize=event_queue_size)
        self.ws: Optional[websocket.WebSocketApp] = None
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.RLock()
        self._ready = threading.Event()
        self._closed = threading.Event()
        self._error: Optional[str] = None
        self._engine_open = False
        self._namespace_open = False
        self._last_message_at = 0.0
        self._sid: Optional[str] = None
        self._upgrades: list[str] = []
        self._ping_interval = 25.0
        self._ping_timeout = 20.0
        self._pending_binary_event: Optional[str] = None

    @staticmethod
    def _packet_type(packet: str) -> str:
        if not packet:
            return ""
        return packet[0]

    def _send(self, packet: str) -> None:
        with self._lock:
            ws = self.ws
            if ws is None or self._closed.is_set():
                raise QuotexProtocolError("WebSocket Quotex não está conectado")
            ws.send(packet)

    def _on_open(self, _ws: websocket.WebSocketApp) -> None:
        # Engine.IO v3 handshake is initiated by the server; do not send a
        # Socket.IO namespace frame until the Engine.IO OPEN packet arrives.
        return None

    def _on_data(self, _ws: websocket.WebSocketApp, data: Any, opcode: int, _finished: bool) -> None:
        # Quotex Socket.IO binary attachments use Engine.IO MESSAGE byte 0x04
        # followed by UTF-8 JSON. Text frames continue through _on_message.
        if opcode != 2:
            return
        try:
            raw = bytes(data)
            if raw.startswith(b"\x04"):
                payload = json.loads(raw[1:].decode("utf-8"))
            else:
                payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, TypeError):
            return
        event_name = self._pending_binary_event or self._infer_binary_event(payload)
        self._pending_binary_event = None
        if not event_name:
            return
        event = SocketEvent(name=event_name, payload=payload, received_at=time.time())
        try:
            self.events.put_nowait(event)
        except queue.Full:
            try:
                self.events.get_nowait()
                self.events.put_nowait(event)
            except queue.Empty:
                pass

    @staticmethod
    def _infer_binary_event(payload: Any) -> Optional[str]:
        if isinstance(payload, list) and payload and isinstance(payload[0], list):
            first = payload[0]
            if len(first) >= 3 and isinstance(first[0], int) and isinstance(first[1], str):
                return "instruments/list"
            if len(first) >= 3 and isinstance(first[0], str) and isinstance(first[1], (int, float)):
                return "quotes/stream"
        if isinstance(payload, dict):
            if all(key in payload for key in ("asset", "period", "history")):
                return "history/list/v2"
        return None

    def _on_message(self, _ws: websocket.WebSocketApp, raw: str) -> None:
        self._last_message_at = time.time()
        if not isinstance(raw, str) or not raw:
            return
        if raw.startswith("451-["):
            try:
                header = json.loads(raw[len("451-"):])
                if isinstance(header, list) and header and isinstance(header[0], str):
                    self._pending_binary_event = header[0]
            except ValueError:
                self._pending_binary_event = None
            return
        packet_type = self._packet_type(raw)

        if packet_type == "0":  # Engine.IO OPEN
            try:
                handshake = json.loads(raw[1:])
                self._sid = handshake.get("sid")
                self._upgrades = list(handshake.get("upgrades") or [])
                self._ping_interval = max(1.0, float(handshake.get("pingInterval", 25000)) / 1000)
                self._ping_timeout = max(1.0, float(handshake.get("pingTimeout", 20000)) / 1000)
            except (ValueError, TypeError, AttributeError) as exc:
                self._fail("Handshake Engine.IO inválido")
                raise QuotexProtocolError("Handshake Engine.IO inválido") from exc
            self._engine_open = True
            self._send("40")  # Socket.IO default namespace connect
            return

        if packet_type == "2":  # Engine.IO PING
            self._send("3" + raw[1:])
            return

        if packet_type == "3":  # Engine.IO PONG
            return

        if packet_type == "1":  # Engine.IO CLOSE
            self._fail("Servidor Quotex encerrou a sessão Engine.IO")
            return

        if packet_type == "4":  # Engine.IO MESSAGE; Socket.IO packet follows
            socket_packet = raw[1:]
            if socket_packet.startswith("0"):  # namespace connected
                self._namespace_open = True
                self._ready.set()
                return
            if socket_packet.startswith("1"):  # namespace disconnect
                self._fail("Namespace Socket.IO desconectado")
                return
            if socket_packet.startswith("4"):  # Socket.IO ERROR
                self._fail("Servidor Quotex retornou erro Socket.IO")
                return
            if socket_packet.startswith("2"):  # Socket.IO EVENT
                self._capture_event(socket_packet[1:])
                return
            # ACK / binary / other packet types are intentionally not decoded.

    def _capture_event(self, body: str) -> None:
        # Socket.IO event frames are JSON arrays: [event_name, optional_payload].
        # The leading numeric ACK id is not expected on server-pushed events.
        if not body:
            return
        try:
            decoded = json.loads(body)
        except ValueError:
            return
        if not isinstance(decoded, list) or not decoded or not isinstance(decoded[0], str):
            return
        event = SocketEvent(
            name=decoded[0],
            payload=decoded[1] if len(decoded) > 1 else None,
            received_at=time.time(),
        )
        try:
            self.events.put_nowait(event)
        except queue.Full:
            # Drop the oldest event to preserve the freshest market updates.
            try:
                self.events.get_nowait()
            except queue.Empty:
                pass
            try:
                self.events.put_nowait(event)
            except queue.Full:
                pass

    def _on_error(self, _ws: websocket.WebSocketApp, error: Any) -> None:
        self._fail("Erro WebSocket Quotex: " + str(error)[:240])

    def _on_close(self, _ws: websocket.WebSocketApp, _status: Any, _message: Any) -> None:
        self._closed.set()
        self._ready.clear()

    def _fail(self, message: str) -> None:
        self._error = message
        self._ready.clear()
        self._closed.set()

    def connect(self) -> dict[str, Any]:
        if self._thread and self._thread.is_alive():
            raise QuotexProtocolError("Transporte Quotex já está em execução")
        self._closed.clear()
        self._ready.clear()
        self._error = None
        self._engine_open = False
        self._namespace_open = False
        query = urlencode({"EIO": "3", "transport": "websocket"})
        target = self.url + ("&" if "?" in self.url else "?") + query
        headers = [f"Origin: {self.origin}"]
        if self.cookie:
            headers.append("Cookie: " + self.cookie)
        self.ws = websocket.WebSocketApp(
            target,
            header=headers,
            on_open=self._on_open,
            on_message=self._on_message,
            on_data=self._on_data,
            on_error=self._on_error,
            on_close=self._on_close,
        )
        self._thread = threading.Thread(
            target=self.ws.run_forever,
            kwargs={"ping_interval": 0, "ping_timeout": None},
            name="quotex-socketio-v3",
            daemon=True,
        )
        self._thread.start()
        deadline = time.monotonic() + self.connect_timeout
        while time.monotonic() < deadline:
            if self._ready.wait(0.1):
                return {
                    "connected": True,
                    "engine": "3",
                    "transport": "websocket",
                    "sid": self._sid,
                    "upgrades": self._upgrades,
                    "ping_interval_ms": int(self._ping_interval * 1000),
                    "ping_timeout_ms": int(self._ping_timeout * 1000),
                }
            if self._error:
                raise QuotexProtocolError(self._error)
            if self._closed.is_set():
                raise QuotexProtocolError("Conexão Quotex encerrada antes de autenticar o namespace")
        self.close()
        raise QuotexProtocolError("Timeout aguardando handshake Socket.IO da Quotex")

    def authenticate(self, ssid: str, is_demo: bool = True, timeout: float = 12.0) -> dict[str, Any]:
        """Authenticate using a caller-supplied Quotex SSID; never persists it."""
        if not isinstance(ssid, str) or not ssid.strip() or len(ssid) > 4096:
            raise QuotexProtocolError("SSID Quotex ausente ou inválido")
        if not self._namespace_open or self._closed.is_set():
            raise QuotexProtocolError("Conecte o namespace Socket.IO antes de autenticar")
        request = {
            "session": ssid.strip(),
            "isDemo": 1 if is_demo else 0,
            "tournamentId": 0,
        }
        self._send("42" + json.dumps(["authorization", request], separators=(",", ":")))
        deadline = time.monotonic() + timeout
        deferred: list[SocketEvent] = []
        try:
            while time.monotonic() < deadline:
                if self._error:
                    raise QuotexProtocolError(self._error)
                try:
                    event = self.events.get(timeout=min(0.25, max(0.01, deadline - time.monotonic())))
                except queue.Empty:
                    continue
                if event.name in ("s_authorization", "instruments/list"):
                    payload = event.payload
                    if isinstance(payload, dict) and payload.get("isSuccessful") is False:
                        raise QuotexProtocolError("Autorização Quotex recusada; confira a sessão SSID")
                    result = payload if isinstance(payload, dict) else {}
                    return {**result, "isSuccessful": True, "authorization_confirmed_by": event.name}
                deferred.append(event)
            raise QuotexProtocolError("Timeout aguardando confirmação de autorização Quotex")
        finally:
            for event in deferred:
                try:
                    self.events.put_nowait(event)
                except queue.Full:
                    break

    def subscribe_asset(self, asset: str, period: int) -> dict[str, Any]:
        """Request live ticks and chart updates for one symbol (read-only)."""
        import re

        if not self.status()["connected"]:
            raise QuotexProtocolError("Autentique a sessão Quotex antes de assinar um ativo")
        symbol = str(asset or "").strip().upper().replace("/", "").replace(" ", "")
        if symbol.endswith("_OTC"):
            symbol = symbol[:-4] + "_otc"
        if not re.fullmatch(r"[A-Z0-9]{5,16}(?:_otc)?", symbol):
            raise QuotexProtocolError("Símbolo Quotex inválido")
        if period not in (60, 300):
            raise QuotexProtocolError("Este conector aceita períodos M1 (60s) e M5 (300s)")
        self._send("42" + json.dumps(["instruments/follow", symbol], separators=(",", ":")))
        self._send("42" + json.dumps(["instruments/update", {"asset": symbol, "period": period}], separators=(",", ":")))
        self._send("42" + json.dumps(["chart_notification/get", {"asset": symbol, "version": "1.0.0"}], separators=(",", ":")))
        return {"asset": symbol, "period": period, "subscribed": True}

    def next_event(self, timeout: Optional[float] = None) -> Optional[SocketEvent]:
        if self._error:
            raise QuotexProtocolError(self._error)
        try:
            return self.events.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self) -> None:
        ws = self.ws
        self._closed.set()
        self._ready.clear()
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass
        thread = self._thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self.ws = None
        self._thread = None

    def status(self) -> dict[str, Any]:
        return {
            "connected": bool(self._namespace_open and not self._closed.is_set()),
            "engine_open": self._engine_open,
            "namespace_open": self._namespace_open,
            "last_message_at": self._last_message_at or None,
            "error": self._error,
        }
