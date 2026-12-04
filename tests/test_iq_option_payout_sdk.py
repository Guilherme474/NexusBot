"""Exercise the pinned SDK with a fake transport; no connection or broker order."""
import copy
import importlib.util
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from iqoptionapi.stable_api import IQ_Option
from iqoptionapi.ws.chanels.buyv3 import Buyv3
import iqoptionapi.constants as constants
import iqoptionapi.global_value as global_value


class OfflineTransport:
    def __init__(self):
        self.api_option_init_all_result = None
        self.profile = SimpleNamespace(msg={"balances": [
            {"id": 1, "type": 1, "amount": 1000, "currency": "USD"},
            {"id": 999, "type": 4, "amount": 1000, "currency": "USD"}
        ]})
        self.timesync = SimpleNamespace(server_timestamp=time.time())
        self.messages = []
        self.buy_multi_option = {}
        self.buyv3 = Buyv3(self)
        self.socket_option_closed = {123: {"msg": {"win": "win", "win_amount": 3.7, "sum": 2}}}

    # The fake response is immediately available even after the SDK's reset.
    result = property(lambda self: True, lambda self, value: None)

    def get_api_option_init_all(self):
        self.api_option_init_all_result = {"isSuccessful": True, "result": {
            product: {"actives": {"99001": {"name": "front.EURUSD-op",
                "enabled": True, "is_suspended": False,
                "option": {"profit": {"commission": commission}}}}}
            for product, commission in (("turbo", 15), ("binary", 13))
        }}

    def send_websocket_request(self, name, msg, request_id):
        self.messages.append(copy.deepcopy(msg))
        self.buy_multi_option[request_id] = {"id": 123}


class PinnedSdkPayoutTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_sdk_reads_alias_quote_and_serializes_same_id_for_m1_m5(self):
        source = Path(__file__).resolve().parents[1] / "backend/iq_option/main.py"
        spec = importlib.util.spec_from_file_location("adapter_sdk_test", source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with patch.dict(constants.ACTIVES, {"EURUSD": 1}, clear=True), \
             patch.object(global_value, "balance_id", 999), \
             patch.object(IQ_Option, "check_connect", return_value=True), \
             patch.object(IQ_Option, "change_balance", return_value=None), \
             patch.object(IQ_Option, "connect", side_effect=AssertionError("No network in test")):
            for expiration in (1, 5):
                adapter = module.Adapter()
                adapter.api = IQ_Option("offline@example.invalid", "not-a-credential")
                transport = OfflineTransport()
                adapter.api.api = transport
                self.assertEqual(await adapter.payout("EUR/USD"), .85)
                result = await adapter.order_and_result("demo", "EUR/USD", "call", 2, expiration)
                self.assertEqual(len(transport.messages), 1)
                message = transport.messages[0]
                self.assertEqual(message["name"], "binary-options.open-option")
                self.assertEqual(message["body"]["active_id"], 99001)
                self.assertEqual(message["body"]["option_type_id"], 3)
                self.assertEqual(message["body"]["price"], 2)
                self.assertTrue(result["win"])


if __name__ == "__main__":
    unittest.main()
