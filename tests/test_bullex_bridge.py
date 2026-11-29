"""Run with the isolated bridge dependencies; no broker traffic is sent."""
import asyncio
import importlib.util
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "bullex_bridge"), str(ROOT / "backend")]
if importlib.util.find_spec("bullexapi") is None:
    raise unittest.SkipTest("Bullex tests require the isolated bridge environment")
from fastapi.testclient import TestClient
import bridge
from bullex_adapter import Adapter
from transport import Client, wait_for


class FakeBroker:
    instances = []
    hold = None

    def __init__(self, email, password):
        self.account = "PRACTICE"
        self.connected = True
        self.api = SimpleNamespace(close=lambda: None)
        self.actives = {"EURUSD": 1}
        self.buys = []
        self.instances.append(self)

    def connect(self):
        return True, None

    def check_connect(self):
        return self.connected

    def get_profile_ansyc(self):
        return {"balances": [{"id": 101, "type": 1}, {"id": 104, "type": 4}]}

    def change_balance(self, mode):
        self.account = mode

    def get_balance_mode(self):
        return self.account

    def get_balance(self):
        return 1000 if self.account == "PRACTICE" else 25

    def get_all_init(self):
        return {"isSuccessful": True, "result": {"turbo": {"actives": {
            "9999": {"name": "front.USDCOP-OTC", "option": {"profit": {"commission": 14}}}
        }}}}

    def get_all_ACTIVES_OPCODE(self):
        return self.actives

    def buy(self, amount, asset, direction, expiration):
        self.buys.append((amount, self.actives[asset], direction, expiration, self.account))
        return True, 7123

    def result(self, order_id, expiration, digital=False):
        if self.hold:
            self.hold.wait(3)
        return 1.72


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"BULLEX_BRIDGE_TOKEN": "test-token", "NEXUS_ENABLE_REAL": "true", "BULLEX_BRIDGE_URL": "http://bridge.test"})
        self.env.start()
        self.fake = patch.object(bridge, "Client", FakeBroker)
        self.fake.start()
        FakeBroker.instances = []
        FakeBroker.hold = None
        bridge.api = None
        bridge.mode = "demo"
        bridge.last_error = None
        bridge.orders = {}
        bridge.tasks = set()
        bridge.lock = asyncio.Lock()
        self.http = TestClient(bridge.app).__enter__()
        self.headers = {"Authorization": "Bearer test-token"}

    def tearDown(self):
        if FakeBroker.hold:
            FakeBroker.hold.set()
        self.http.__exit__(None, None, None)
        self.fake.stop()
        self.env.stop()

    def connect(self, mode="demo"):
        response = self.http.post("/connect", headers=self.headers, json={"email": "test@example.invalid", "password": "test", "mode": mode})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def order(self, **overrides):
        payload = {"request_id": "signal-test-123", "asset": "USD/COP-OTC", "direction": "call", "amount": 2, "expiration": 1, **overrides}
        return self.http.post("/order", headers=self.headers, json=payload)

    def result(self):
        for _ in range(100):
            value = self.http.get("/order/signal-test-123", headers=self.headers).json()
            if value["state"] != "pending":
                return value
            time.sleep(.01)
        self.fail("Order did not complete")

    def test_health_boots_without_login_and_private_endpoints_require_token(self):
        self.assertEqual(self.http.get("/health").status_code, 200)
        self.assertEqual(self.http.get("/balance").status_code, 401)
        self.assertEqual(self.http.post("/connect", json={"email": "test@invalid", "password": "x"}).status_code, 401)

    def test_demo_balance_and_live_otc_catalog(self):
        self.assertEqual(self.connect()["mode"], "demo")
        self.assertEqual(self.http.get("/balance", headers=self.headers).json()["balance"], 1000)
        payout = self.http.get("/payout", headers=self.headers, params={"asset": "USD/COP-OTC"})
        self.assertEqual(payout.json()["payout"], .86)
        self.assertEqual(self.order().status_code, 200)
        self.assertEqual(self.result()["result"], {"order_id": 7123, "profit": 1.72, "win": True})
        self.assertEqual(FakeBroker.instances[-1].buys, [(2, 9999, "call", 1, "PRACTICE")])

    def test_order_is_allowed_when_catalog_has_no_payout_metadata(self):
        self.connect()
        def catalog_without_commission():
            return {"isSuccessful": True, "result": {"turbo": {"actives": {
                "9999": {"name": "front.USDCOP-OTC", "option": {"profit": {"commission": None}}}
            }}}}
        FakeBroker.get_all_init = lambda self: catalog_without_commission()
        self.order()
        self.assertEqual(self.result()["state"], "done")
        self.assertEqual(len(FakeBroker.instances[-1].buys), 1)
        FakeBroker.get_all_init = lambda self: {"isSuccessful": True, "result": {"turbo": {"actives": {
            "9999": {"name": "front.USDCOP-OTC", "option": {"profit": {"commission": 14}}}
        }}}}

    def test_real_m5_put_uses_real_balance(self):
        self.connect("real")
        self.order(mode="real", expiration=5, direction="put")
        self.assertEqual(self.result()["state"], "done")
        self.assertEqual(FakeBroker.instances[-1].buys[0], (2, 9999, "put", 5, "REAL"))

    def test_wrong_mode_and_unknown_otc_never_buy(self):
        self.connect()
        self.order(mode="real")
        self.assertEqual(self.result()["state"], "error")
        self.assertEqual(FakeBroker.instances[-1].buys, [])
        self.order(request_id="unknown-asset-id", asset="EURUSD-OTC")
        time.sleep(.05)
        self.assertEqual(FakeBroker.instances[-1].buys, [])

    def test_duplicate_delivery_only_buys_once_and_blocks_account_switch(self):
        FakeBroker.hold = threading.Event()
        self.connect()
        self.order()
        self.order()
        response = self.http.post("/disconnect", headers=self.headers)
        self.assertEqual(response.status_code, 409)
        FakeBroker.hold.set()
        self.assertEqual(self.result()["state"], "done")
        self.order()
        self.assertEqual(len(FakeBroker.instances[-1].buys), 1)
        self.assertEqual(self.order(amount=4).status_code, 409)

    def test_real_flag_checked_before_changing_session(self):
        self.connect()
        with patch.dict(os.environ, {"NEXUS_ENABLE_REAL": "false"}):
            response = self.http.post("/connect", headers=self.headers, json={"email": "test@invalid", "password": "x", "mode": "real"})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(bridge.mode, "demo")

    def test_invalid_amount_and_expiration_rejected(self):
        self.assertEqual(self.order(amount=-2).status_code, 422)
        self.assertEqual(self.order(expiration=3).status_code, 422)

    def test_main_adapter_protocol_login_balance_payout_and_result(self):
        def request(method, url, **kwargs):
            kwargs.pop("timeout", None)
            response = self.http.request(method, url.replace("http://bridge.test", ""), **kwargs)
            response.ok = response.is_success
            return response

        async def flow():
            adapter = Adapter()
            with patch("bullex_adapter.requests.request", side_effect=request):
                self.assertTrue((await adapter.connect("test@invalid", "x"))["connected"])
                self.assertEqual(await adapter.payout("USD/COP-OTC"), .86)
                self.assertEqual(await asyncio.to_thread(adapter.api.get_balance), 1000)
                value = await adapter.order_and_result("demo", "USD/COP-OTC", "call", 2, 1)
                self.assertEqual(value["profit"], 1.72)
                await adapter.disconnect()
        asyncio.run(flow())


class TransportTests(unittest.TestCase):
    def test_result_decodes_win_loss_and_refund_without_busy_loop(self):
        client = Client("test@invalid", "x")
        for outcome, profit in [("win", 1.72), ("loose", -2), ("equal", 0)]:
            client.api = SimpleNamespace(socket_option_closed={7: {"msg": {"win": outcome, "sum": 2, "win_amount": 3.72}}})
            self.assertAlmostEqual(client.result(7, 1), profit)

    def test_missing_broker_response_times_out(self):
        with self.assertRaises(TimeoutError):
            wait_for(lambda: None, .01, "teste")


if __name__ == "__main__":
    unittest.main()
