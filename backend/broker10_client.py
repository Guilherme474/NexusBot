"""Broker10 HTTP/WebSocket client with account state private to each instance.

Routes and protocol 3 authentication follow the broker's public web client.
No IQ Option constructors, constants, balance IDs or sessions are patched.
"""
import json
import math
import threading
import time
import uuid
from urllib.parse import urlparse

import requests
import websocket

WEB_ORIGIN = "https://trade.broker10.com"
ENDPOINTS_URL = "https://api.trade.broker10.com/v1/endpoints"


def normalize(asset):
    return str(asset or "").upper().replace("/", "").replace(" ", "")


def broker_url(value, scheme="https"):
    parsed = urlparse(value)
    if parsed.scheme != scheme or not parsed.hostname or not parsed.hostname.endswith(".broker10.com"):
        raise RuntimeError("Endereço inválido na configuração da Broker 10")
    if parsed.username or parsed.password or parsed.port not in (None, 443):
        raise RuntimeError("Endereço inválido na configuração da Broker 10")
    return value.rstrip("/")


class Client:
    def __init__(self):
        self.http = requests.Session()
        self.http.headers.update({"Accept": "application/json", "Origin": WEB_ORIGIN, "Referer": WEB_ORIGIN + "/"})
        self.ws = None
        self.thread = None
        self.mode = "demo"
        self.balance_id = None
        self._condition = threading.Condition()
        self._io_lock = threading.RLock()
        self._connected = False
        self._authenticated = None
        self._error = None
        self._pending = set()
        self._responses = {}
        self._events = {}
        self._sequence = 0
        self._closed_orders = {}
        self._assets = {}
        self._server_time = None
        self._time_received = 0

    def _json(self, response, purpose):
        try:
            data = response.json()
        except ValueError as exc:
            raise RuntimeError(f"Broker 10 retornou HTTP {response.status_code} sem JSON ao {purpose}") from exc
        if not isinstance(data, dict):
            raise RuntimeError(f"Resposta inválida da Broker 10 ao {purpose}")
        return data

    def connect(self, email, password, mode="demo"):
        if mode not in ("demo", "real"):
            raise RuntimeError("Modo de conta inválido")
        try:
            response = self.http.get(ENDPOINTS_URL, timeout=(3, 8), allow_redirects=False)
            endpoints = self._json(response, "consultar os serviços")
            if not response.ok or endpoints.get("isSuccessful") is not True:
                raise RuntimeError("Não foi possível consultar os serviços da Broker 10")
            config = endpoints["result"]
            gateway = broker_url(config["gateway_api"])
            cluster = config["trading_cluster_websocket"]
            if cluster.get("protocol") != "wss" or str(cluster.get("port", "443")) != "443":
                raise RuntimeError("WebSocket inválido na configuração da Broker 10")
            socket_url = broker_url("wss://" + cluster["host"], "wss") + "/echo/websocket"
            response = self.http.post(gateway + "/v2/login", json={"identifier": email, "password": password},
                                      timeout=(3, 12), allow_redirects=False)
            data = self._json(response, "entrar na conta")
            code = data.get("code")
            if code in ("verify", "captcha", "captcha_required", "verification_required"):
                raise RuntimeError("A Broker 10 exige verificação adicional da conta; conclua a verificação no site da corretora")
            if not response.ok or code not in ("success", "succeed"):
                if code == "invalid_credentials":
                    raise RuntimeError("E-mail ou senha da Broker 10 incorretos")
                raise RuntimeError("Login Broker 10 recusado" + (f" ({code})" if code else ""))
            ssid = data.get("ssid") or next((cookie.value for cookie in self.http.cookies if cookie.name == "ssid"), None)
            if not ssid:
                raise RuntimeError("A Broker 10 não forneceu uma sessão após o login")
            # Plain functions work with both websocket-client 0.56 and 1.8.
            self.ws = websocket.WebSocketApp(
                socket_url,
                on_open=lambda *args: self._send("authenticate", {"ssid": ssid, "protocol": 3, "client_session_id": ""}),
                on_message=lambda *args: self._on_message(args[-1]),
                on_error=lambda *args: self._on_error(),
                on_close=lambda *args: self._on_close(),
            )
            self.thread = threading.Thread(target=self.ws.run_forever,
                                           kwargs={"origin": WEB_ORIGIN, "ping_interval": 20, "ping_timeout": 10}, daemon=True)
            self.thread.start()
            authenticated = self._wait(lambda: self._authenticated, 10, "autenticação WebSocket")
            if not authenticated:
                raise RuntimeError("Sessão Broker 10 recusada pelo WebSocket")
            self.change_balance(mode)
            self._send("setOptions", {"sendResults": True})
            return True
        except Exception:
            self.close()
            raise

    def _on_message(self, raw):
        try:
            message = json.loads(raw)
        except (ValueError, TypeError):
            return
        if not isinstance(message, dict):
            return
        name, body = message.get("name"), message.get("msg")
        with self._condition:
            self._sequence += 1
            self._events[name] = (self._sequence, message)
            request_id = str(message.get("request_id", ""))
            if request_id in self._pending:
                self._responses[request_id] = message
            if name == "authenticated":
                self._authenticated = body is not False and body is not None
                self._connected = self._authenticated
            elif name == "timeSync" and isinstance(body, (int, float)):
                self._server_time = body / 1000 if body > 100000000000 else body
                self._time_received = time.monotonic()
            elif name in ("socket-option-closed", "option-closed") and isinstance(body, dict):
                self._closed_orders[str(body.get("id"))] = body
            self._condition.notify_all()

    def _on_error(self):
        with self._condition:
            self._error = "Falha na conexão WebSocket da Broker 10"
            self._connected = False
            self._condition.notify_all()

    def _on_close(self):
        with self._condition:
            self._connected = False
            self._error = self._error or "Conexão Broker 10 encerrada"
            self._condition.notify_all()

    def _wait(self, read, timeout, label):
        deadline = time.monotonic() + timeout
        with self._condition:
            while True:
                value = read()
                if value is not None:
                    return value
                if self._error:
                    raise RuntimeError(self._error)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError(f"Broker 10 não respondeu: {label}")
                self._condition.wait(min(remaining, 1))

    def _send(self, name, body, request_id=None):
        if not self.ws:
            raise RuntimeError("Broker 10 desconectada")
        self.ws.send(json.dumps({"name": name, "msg": body, "request_id": request_id or uuid.uuid4().hex}))

    def _request(self, name, body, expected=None, timeout=8):
        if not self.check_connect():
            raise RuntimeError("Broker 10 desconectada")
        with self._io_lock:
            request_id = uuid.uuid4().hex
            with self._condition:
                self._pending.add(request_id)
                previous = self._sequence
            try:
                self._send(name, body, request_id)
                def read():
                    if request_id in self._responses:
                        return self._responses[request_id]
                    event = self._events.get(expected)
                    if expected and event and event[0] > previous and not event[1].get("request_id"):
                        return event[1]
                    return None
                label = expected or (body.get("name", name) if isinstance(body, dict) else name)
                reply = self._wait(read, timeout, label)
                status = reply.get("status")
                if isinstance(status, int) and status >= 4000:
                    message = reply.get("msg")
                    detail = message.get("message") if isinstance(message, dict) else message
                    raise RuntimeError(f"Broker 10 recusou a solicitação: {str(detail or status)[:200]}")
                return reply.get("msg")
            finally:
                with self._condition:
                    self._pending.discard(request_id)
                    self._responses.pop(request_id, None)

    def _rpc(self, name, body=None, expected=None, version="1.0"):
        return self._request("sendMessage", {"name": name, "version": version, "body": body or {}}, expected)

    def check_connect(self):
        return self._connected and not self._error

    def get_balances(self):
        balances = self._rpc("get-balances", expected="balances")
        if isinstance(balances, dict):
            balances = balances.get("balances", balances.get("items"))
        if not isinstance(balances, list):
            raise RuntimeError("A Broker 10 não informou as contas disponíveis")
        return balances

    def change_balance(self, mode):
        if mode not in ("demo", "real"):
            raise RuntimeError("Modo de conta inválido")
        kind = 1 if mode == "real" else 4
        selected = next((x for x in self.get_balances() if x.get("type") == kind), None)
        if not selected or not selected.get("id"):
            raise RuntimeError(f"Conta {mode.upper()} indisponível na Broker 10")
        self.balance_id, self.mode = int(selected["id"]), mode

    def get_balance(self):
        selected = next((x for x in self.get_balances() if x.get("id") == self.balance_id), None)
        if selected is None or not math.isfinite(float(selected.get("amount", float("nan")))):
            raise RuntimeError("Saldo Broker 10 indisponível")
        return float(selected["amount"])

    def load_assets(self):
        response = self._request("api_option_init_all", "", "api_option_init_all_result")
        if not isinstance(response, dict) or response.get("isSuccessful") is not True:
            raise RuntimeError("Catálogo Broker 10 indisponível")
        assets = {}
        for kind in ("binary", "turbo"):
            result = response.get("result")
            section = result.get(kind) if isinstance(result, dict) else None
            entries = section.get("actives") if isinstance(section, dict) else None
            if not isinstance(entries, dict):
                continue
            for raw_id, entry in entries.items():
                if not isinstance(entry, dict):
                    continue
                try:
                    active_id = int(raw_id)
                except (TypeError, ValueError):
                    continue
                name = entry.get("name")
                if active_id <= 0 or not isinstance(name, str):
                    continue
                code = normalize(name.split(".", 1)[-1])
                try:
                    commission = float(entry["option"]["profit"]["commission"])
                except (KeyError, TypeError, ValueError):
                    continue
                if code and math.isfinite(commission) and 0 <= commission <= 100:
                    assets[code] = {"id": active_id, "payout": (100 - commission) / 100, "kind": kind}
        self._assets = assets
        return assets

    def payout(self, asset, operation_type="Binária"):
        code = normalize(asset)
        assets = self.load_assets()
        if code not in assets:
            raise RuntimeError(f"Ativo {code} indisponível na Broker 10")
        if "digital" in operation_type.lower() or "blitz" in operation_type.lower():
            raise RuntimeError("Broker 10: este executor aceita sinais de opções binárias M1/M5")
        return assets[code]["payout"]

    def order_and_result(self, asset, direction, amount, expiration, mode, operation_type="Binária"):
        if mode != self.mode:
            raise RuntimeError("Conta Broker 10 diferente do modo solicitado")
        if direction not in ("call", "put") or expiration not in (1, 5) or not math.isfinite(amount) or amount <= 0:
            raise RuntimeError("Parâmetros inválidos para a ordem Broker 10")
        if "digital" in operation_type.lower() or "blitz" in operation_type.lower():
            raise RuntimeError("Broker 10: este executor aceita sinais de opções binárias M1/M5")
        code = normalize(asset)
        if code not in self._assets:
            self.load_assets()
        if code not in self._assets:
            raise RuntimeError(f"Ativo {code} indisponível na Broker 10")
        item = self._assets[code]
        if item["kind"] != "turbo":
            raise RuntimeError(f"Ativo {code} sem opções M1/M5 na Broker 10")
        self._wait(lambda: self._server_time, 5, "horário do servidor")
        elapsed = time.monotonic() - self._time_received
        if elapsed > 15:
            raise RuntimeError("Horário da Broker 10 desatualizado; entrada não enviada")
        timestamp = self._server_time + elapsed
        expires = (int(timestamp) // 60 + expiration + (1 if timestamp % 60 >= 30 else 0)) * 60
        # There is deliberately no retry around this request: a lost confirmation
        # must never submit a second financial order.
        reply = self._rpc("binary-options.open-option", {"price": amount, "active_id": item["id"],
                          "expired": expires, "direction": direction, "option_type_id": 3,
                          "user_balance_id": self.balance_id})
        if not isinstance(reply, dict) or not reply.get("id"):
            detail = reply.get("message") if isinstance(reply, dict) else None
            raise RuntimeError(f"Ordem Broker 10 não confirmada: {str(detail or 'confira o histórico')[:200]}")
        order_id = reply["id"]
        try:
            result = self._wait(lambda: self._closed_orders.get(str(order_id)), expiration * 60 + 90,
                                f"resultado da ordem {order_id}; confira o histórico")
            if result["win"] == "equal":
                profit = 0.0
            elif result["win"] in ("loose", "lose", "loss"):
                profit = -float(result["sum"])
            elif result["win"] == "win":
                profit = float(result["win_amount"]) - float(result["sum"])
            else:
                raise RuntimeError(f"Resultado desconhecido da ordem Broker 10 {order_id}")
            if not math.isfinite(profit):
                raise RuntimeError(f"Resultado inválido da ordem Broker 10 {order_id}")
            return {"order_id": order_id, "profit": profit, "win": profit > 0}
        finally:
            self._closed_orders.pop(str(order_id), None)

    def close(self):
        if self.ws:
            try:
                self.ws.close(timeout=2)
            except Exception:
                pass
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(timeout=2)
        self.http.close()
        self._on_close()
