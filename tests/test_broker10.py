"""Offline contract tests; no credentials, network access or financial orders.

Login/authentication contract: the public trade.broker10.com web client.
Binary request/result contract: the QuadCode WebSocket option messages.
All balance, asset, session and order IDs below are synthetic fixtures.
"""
import asyncio
import copy
import json
import os
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest.mock import patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from broker10_client import Client, ENDPOINTS_URL, WEB_ORIGIN
from broker10_adapter import Adapter


ENDPOINTS = {"isSuccessful": True, "result": {
    "gateway_api": "https://api.trade.broker10.com",
    "trading_cluster_websocket": {"host": "ws.trade.broker10.com", "port": "443", "protocol": "wss"},
}}
BALANCES = [{"id": 990101, "type": 4, "amount": 10000}, {"id": 990102, "type": 1, "amount": 150}]


def catalog(entries):
    return {"isSuccessful": True, "result": {"binary": {"actives": {}}, "turbo": {"actives": {
        str(active_id): {"name": "front." + name, "option": {"profit": {"commission": 15}}}
        for name, active_id in entries.items()
    }}}}


class Response:
    def __init__(self, data, status=200):
        self.data, self.status_code, self.ok = data, status, status < 400

    def json(self):
        if isinstance(self.data, Exception):
            raise self.data
        return copy.deepcopy(self.data)


class OfflineHTTP:
    def __init__(self):
        self.headers, self.calls = {}, []
        self.cookies = requests.cookies.RequestsCookieJar()
        self.metadata = Response(ENDPOINTS)
        self.login = Response({"code": "success", "ssid": "offline-session"})
        self.closed = False

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return self.metadata

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return self.login

    def close(self):
        self.closed = True


class OfflineSocket:
    def __init__(self, url, **callbacks):
        self.url, self.callbacks = url, callbacks
        self.frames, self.orders = [], []
        self.balances = copy.deepcopy(BALANCES)
        self.catalog = catalog({"USDCOP-OTC": 990201, "USDCOP": 990202})
        self.authenticated, self.accept_order, self.drop_reply = True, True, False
        self.outcome = "win"
        self.server_time = 1800000005
        self.closed = False

    def deliver(self, name, msg, request_id=None, status=2000):
        frame = {"name": name, "msg": msg, "status": status}
        if request_id is not None:
            frame["request_id"] = request_id
        self.callbacks["on_message"](self, json.dumps(frame))

    def run_forever(self, **kwargs):
        self.run_options = kwargs
        self.callbacks["on_open"](self)
        self.deliver("timeSync", self.server_time * 1000)

    def send(self, raw):
        frame = json.loads(raw)
        self.frames.append(frame)
        name, body, rid = frame["name"], frame["msg"], frame["request_id"]
        if name == "authenticate":
            self.deliver("authenticated", {"client_session_id": "offline-client"} if self.authenticated else False)
        elif name == "api_option_init_all":
            # Legacy catalog events do not carry a request ID.
            self.deliver("api_option_init_all_result", self.catalog)
        elif name == "sendMessage" and body["name"] == "get-balances":
            self.deliver("balances", self.balances, rid)
        elif name == "sendMessage" and body["name"] == "binary-options.open-option":
            self.orders.append(body["body"])
            if self.drop_reply:
                # A manual/other request must never confirm this bot's order.
                self.deliver("option", {"id": "unrelated-order"}, "other-request")
                self.deliver("option", {"id": "uncorrelated-order"})
                return
            if not self.accept_order:
                self.deliver("option", {"message": "market is closed"}, rid, 5000)
                return
            order_id = "offline-order-" + str(len(self.orders))
            amount = body["body"]["price"]
            # Intentionally deliver the close event first to exercise buffering.
            self.deliver("socket-option-closed", {"id": order_id, "win": self.outcome,
                                                   "sum": amount, "win_amount": amount * 1.85})
            self.deliver("option", {"id": order_id}, rid)

    def close(self, **kwargs):
        self.closed = True
        self.callbacks["on_close"](self)


class Broker10ClientTests(unittest.TestCase):
    def setUp(self):
        self.http, self.sockets = OfflineHTTP(), []

        def socket_factory(*args, **kwargs):
            socket = OfflineSocket(*args, **kwargs)
            self.sockets.append(socket)
            return socket

        for p in [patch("broker10_client.requests.Session", return_value=self.http),
                  patch("broker10_client.websocket.WebSocketApp", side_effect=socket_factory),
                  patch("requests.sessions.Session.request", side_effect=AssertionError("No network in tests"))]:
            p.start()
            self.addCleanup(p.stop)
        self.client = Client()
        self.addCleanup(self.client.close)

    def connect(self, mode="demo"):
        self.client.connect("offline@example.test", "offline-password", mode)
        return self.sockets[-1]

    def order(self, asset="USD/COP-OTC", direction="call", expiration=1, amount=2):
        return self.client.order_and_result(asset, direction, amount, expiration, self.client.mode)

    def test_official_login_gateway_and_separate_websocket_authentication(self):
        wire = self.connect()
        self.assertEqual(self.http.calls[0][1], ENDPOINTS_URL)
        self.assertEqual(self.http.calls[1][0:2], ("POST", "https://api.trade.broker10.com/v2/login"))
        self.assertEqual(self.http.calls[1][2]["json"], {"identifier": "offline@example.test", "password": "offline-password"})
        self.assertFalse(self.http.calls[1][2]["allow_redirects"])
        self.assertEqual(wire.url, "wss://ws.trade.broker10.com/echo/websocket")
        self.assertEqual(wire.frames[0]["msg"], {"ssid": "offline-session", "protocol": 3, "client_session_id": ""})
        self.assertEqual(wire.run_options["origin"], WEB_ORIGIN)
        self.assertEqual(self.client.balance_id, 990101)
        self.assertTrue(self.client.check_connect())
        self.assertTrue(any(x["name"] == "setOptions" and x["msg"] == {"sendResults": True} for x in wire.frames))

    def test_successful_login_may_supply_ssid_in_cookie(self):
        self.http.login = Response({"code": "succeed"})
        self.http.cookies.set("ssid", "offline-cookie-session")
        wire = self.connect()
        self.assertEqual(wire.frames[0]["msg"]["ssid"], "offline-cookie-session")

    def test_html_error_reports_http_status_and_opens_no_socket(self):
        self.http.login = Response(ValueError("not JSON"), 503)
        with self.assertRaisesRegex(RuntimeError, "HTTP 503 sem JSON"):
            self.connect()
        self.assertEqual(self.sockets, [])
        self.assertTrue(self.http.closed)

    def test_invalid_credentials_verification_and_missing_session_fail_clearly(self):
        for data, status, error in [
            ({"code": "invalid_credentials"}, 401, "incorretos"),
            ({"code": "verify", "token": "offline-token"}, 200, "verificação adicional"),
            ({"code": "success"}, 200, "não forneceu uma sessão"),
        ]:
            with self.subTest(data=data):
                self.http.login = Response(data, status)
                with self.assertRaisesRegex(RuntimeError, error):
                    self.connect()
        self.assertEqual(self.sockets, [])

    def test_endpoint_discovery_cannot_send_credentials_to_another_domain(self):
        endpoints = copy.deepcopy(ENDPOINTS)
        endpoints["result"]["gateway_api"] = "https://broker10.com.example.test"
        self.http.metadata = Response(endpoints)
        with self.assertRaisesRegex(RuntimeError, "Endereço inválido"):
            self.connect()
        self.assertEqual(len(self.http.calls), 1)

    def test_refused_socket_authentication_is_not_connected(self):
        original = OfflineSocket.run_forever

        def refuse(socket, **kwargs):
            socket.authenticated = False
            original(socket, **kwargs)

        with patch.object(OfflineSocket, "run_forever", refuse):
            with self.assertRaisesRegex(RuntimeError, "recusada pelo WebSocket"):
                self.connect()
        self.assertFalse(self.client.check_connect())
        self.assertTrue(self.sockets[-1].closed)

    def test_demo_and_real_use_their_own_live_balance_ids(self):
        wire = self.connect()
        self.assertEqual(self.client.get_balance(), 10000)
        self.order()
        self.client.change_balance("real")
        self.assertEqual(self.client.get_balance(), 150)
        self.order()
        self.assertEqual([x["user_balance_id"] for x in wire.orders], [990101, 990102])
        wire.balances = [BALANCES[0]]
        with self.assertRaisesRegex(RuntimeError, "REAL indisponível"):
            self.client.change_balance("real")
        with self.assertRaisesRegex(RuntimeError, "Modo de conta inválido"):
            self.client.change_balance("typo")

    def test_call_put_m1_m5_use_live_otc_ids_and_return_net_profit(self):
        wire = self.connect()
        self.assertEqual(self.client.payout("USD/COP-OTC"), .85)
        for direction, expiration in [("call", 1), ("put", 5)]:
            result = self.order(direction=direction, expiration=expiration)
            self.assertAlmostEqual(result["profit"], 1.70)
            self.assertTrue(result["win"])
            self.assertEqual(wire.orders[-1], {"price": 2, "active_id": 990201, "expired": 1800000000 + expiration * 60,
                                              "direction": direction, "option_type_id": 3, "user_balance_id": 990101})
        wire.deliver("timeSync", 1800000059 * 1000)
        self.order()
        self.assertEqual(wire.orders[-1]["expired"], 1800000120)

    def test_regular_and_otc_ids_are_separate_and_unknown_otc_is_never_substituted(self):
        wire = self.connect()
        self.order()
        self.order(asset="USD/COP")
        self.assertEqual([x["active_id"] for x in wire.orders], [990201, 990202])
        wire.catalog = catalog({"EURUSD": 990203})
        with self.assertRaisesRegex(RuntimeError, "EURUSD-OTC indisponível"):
            self.client.payout("EUR/USD-OTC")
        with self.assertRaisesRegex(RuntimeError, "EURUSD-OTC indisponível"):
            self.order(asset="EUR/USD-OTC")
        self.assertEqual(len(wire.orders), 2)

    def test_loss_and_draw_result_math(self):
        wire = self.connect()
        for outcome, expected in [("loose", -2), ("equal", 0)]:
            wire.outcome = outcome
            result = self.order()
            self.assertEqual(result["profit"], expected)
            self.assertFalse(result["win"])

    def test_rejection_sends_exactly_one_order(self):
        wire = self.connect()
        wire.accept_order = False
        with self.assertRaisesRegex(RuntimeError, "market is closed"):
            self.order()
        self.assertEqual(len(wire.orders), 1)

    def test_missing_confirmation_is_not_retried_or_matched_to_another_order(self):
        wire = self.connect()
        wire.drop_reply = True
        original = self.client._wait
        with patch.object(self.client, "_wait", side_effect=lambda read, timeout, label: original(read, min(timeout, .02), label)):
            with self.assertRaisesRegex(RuntimeError, "não respondeu: binary-options.open-option"):
                self.order()
        self.assertEqual(len(wire.orders), 1)

    def test_invalid_inputs_and_stale_clock_do_not_send_orders(self):
        wire = self.connect()
        for overrides in [{"amount": float("nan")}, {"amount": -1}, {"expiration": 2}, {"direction": "up"}]:
            with self.subTest(overrides=overrides), self.assertRaisesRegex(RuntimeError, "Parâmetros inválidos"):
                self.order(**overrides)
        with self.assertRaisesRegex(RuntimeError, "modo solicitado"):
            self.client.order_and_result("USDCOP-OTC", "call", 2, 1, "real")
        with self.assertRaisesRegex(RuntimeError, "opções binárias"):
            self.client.order_and_result("USDCOP-OTC", "call", 2, 1, "demo", "Digital")
        self.client._time_received = time.monotonic() - 30
        with self.assertRaisesRegex(RuntimeError, "desatualizado"):
            self.order()
        self.assertEqual(wire.orders, [])

    def test_clients_do_not_share_sessions_balances_or_asset_catalogs(self):
        import iqoptionapi.constants as constants
        import iqoptionapi.global_value as globals_
        import iqoptionapi.stable_api as stable
        before = (copy.deepcopy(constants.ACTIVES), globals_.balance_id, stable.IQOptionAPI)
        self.connect()
        self.client.payout("USDCOP-OTC")
        other = Client()
        self.addCleanup(other.close)
        other.connect("second@example.test", "another-offline-password", "real")
        self.assertNotEqual(self.client.balance_id, other.balance_id)
        self.assertIsNot(self.client.ws, other.ws)
        self.assertIsNot(self.client._assets, other._assets)
        self.assertEqual(other._assets, {})
        self.assertEqual((constants.ACTIVES, globals_.balance_id, stable.IQOptionAPI), before)


class Broker10AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_guard_also_applies_to_ensure_and_order(self):
        adapter = Adapter()
        with patch.dict(os.environ, {"NEXUS_ENABLE_REAL": "false"}):
            for call in [lambda: adapter.connect("offline", "offline", "real"),
                         lambda: adapter.ensure_connected("real"),
                         lambda: adapter.order_and_result("real", "USDCOP-OTC", "call", 2, 1)]:
                with self.assertRaisesRegex(RuntimeError, "REAL bloqueado"):
                    await call()

    async def test_account_cannot_change_while_waiting_for_order_result(self):
        adapter = Adapter()
        adapter.email = adapter.password = "offline"
        started, release = threading.Event(), threading.Event()

        class PendingClient:
            def check_connect(self):
                return True

            def order_and_result(self, *args):
                started.set()
                if not release.wait(3):
                    raise RuntimeError("test timed out")
                return {"order_id": "offline", "profit": 1.7, "win": True}

        adapter.api = PendingClient()
        task = asyncio.create_task(adapter.order_and_result("demo", "USDCOP-OTC", "CALL", 2, 1))
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 1))
            with self.assertRaisesRegex(RuntimeError, "Aguarde"):
                await adapter.connect("other", "offline")
            with self.assertRaisesRegex(RuntimeError, "Aguarde"):
                await adapter.disconnect()
        finally:
            release.set()
        self.assertTrue((await task)["win"])

    async def test_failed_new_login_does_not_reconnect_an_old_account(self):
        adapter = Adapter()
        adapter.email, adapter.password = "old@example.test", "offline"
        with patch("broker10_adapter.Client") as factory:
            factory.return_value.connect.side_effect = RuntimeError("Login recusado")
            with self.assertRaisesRegex(RuntimeError, "Login recusado"):
                await adapter.connect("new@example.test", "offline")
        self.assertIsNone(adapter.email)
        self.assertFalse(adapter.status()["connected"])
        with self.assertRaisesRegex(RuntimeError, "Conecte sua conta"):
            await adapter.ensure_connected()


if __name__ == "__main__":
    unittest.main()
