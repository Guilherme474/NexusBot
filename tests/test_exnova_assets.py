"""Exercise the pinned ExNova payout/buy/result code with an offline transport."""
import copy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import exnova.constants as exnova_constants
import exnova.global_value as exnova_globals
import iqoptionapi.constants as iq_constants
from exnova.stable_api import ExNova

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from exnova_adapter import Adapter


def catalog(entries):
    # Synthetic IDs are test fixtures, never broker IDs used by the adapter.
    return {"isSuccessful": True, "result": {
        "binary": {"actives": {}},
        "turbo": {"actives": {
            str(active_id): {"name": "front." + name,
                             "option": {"profit": {"commission": 15}}}
            for name, active_id in entries.items()
        }},
    }}


class OfflineTransport:
    def __init__(self, response):
        self.catalog = response
        self.api_option_init_all_result = None
        self.catalog_requests = 0
        self.orders = []
        self.accept_order = True
        self.buy_multi_option = {}
        self.socket_option_closed = {}
        self._pending_result = None
        self._result = None

    def get_api_option_init_all(self):
        self.catalog_requests += 1
        self.api_option_init_all_result = copy.deepcopy(self.catalog)

    def buyv3(self, amount, active_id, direction, expiration, request_id):
        order_id = f"offline-{len(self.orders)+1}"
        self.orders.append({"amount": amount, "active_id": active_id,
                            "direction": direction, "expiration": expiration})
        self._pending_result = self.accept_order
        if not self.accept_order:
            self.buy_multi_option[request_id] = {"message": "market is closed"}
            return
        self.buy_multi_option[request_id] = {"id": order_id}
        self.socket_option_closed[order_id] = {"msg": {
            "win": "win", "sum": amount, "win_amount": amount * 1.85,
        }}

    @property
    def result(self):
        # Deliver the simulated socket response when stable_api starts waiting.
        if self._pending_result is not None:
            self._result, self._pending_result = self._pending_result, None
        return self._result

    @result.setter
    def result(self, value):
        self._result = value


class ExnovaAssetTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for p in [patch.object(exnova_constants, "ACTIVES", {"EURUSD": 1}),
                  patch.object(exnova_globals, "check_websocket_if_connect", 1),
                  patch("requests.sessions.Session.request", side_effect=AssertionError("No network in tests")),
                  patch("websocket.WebSocketApp.run_forever", side_effect=AssertionError("No sockets in tests"))]:
            p.start()
            self.addCleanup(p.stop)

    def adapter(self, response):
        broker = ExNova("", "")
        wire = OfflineTransport(response)
        broker.api = wire
        adapter = Adapter()
        adapter.api = broker
        adapter.connected = True
        return adapter, wire

    async def order(self, adapter, pair="USD/COP-OTC", expiration=1, amount=2):
        return await adapter.order_and_result("demo", pair, "CALL", amount, expiration)

    async def test_original_library_missing_pair_fails_before_sending(self):
        adapter, wire = self.adapter(catalog({"USDCOP-OTC": 99001}))
        self.assertEqual(adapter.api.get_all_profit()["USDCOP-OTC"]["turbo"], .85)
        with self.assertRaisesRegex(KeyError, "USDCOP-OTC"):
            adapter.api.buy(2, "USDCOP-OTC", "call", 1)
        self.assertEqual(wire.orders, [])

    async def test_usdcop_uses_live_id_for_m1_and_m5_and_returns_profit(self):
        adapter, wire = self.adapter(catalog({"USDCOP-OTC": 99001}))
        for expiration in [1, 5]:
            result = await self.order(adapter, expiration=expiration)
            self.assertTrue(result["win"])
            self.assertAlmostEqual(result["profit"], 1.70)
            self.assertEqual(wire.orders[-1], {"amount": 2.0, "active_id": 99001,
                                              "direction": "call", "expiration": expiration})
        self.assertEqual(wire.catalog_requests, 2)
        self.assertEqual(len(wire.orders), 2)

    async def test_current_catalog_updates_existing_id_and_supports_other_pairs(self):
        adapter, wire = self.adapter(catalog({"EURUSD": 99002, "CHFJPY-OTC": 99003}))
        await self.order(adapter, "EUR/USD")
        await self.order(adapter, "CHF/JPY-OTC")
        self.assertEqual([order["active_id"] for order in wire.orders], [99002, 99003])

    async def test_regular_and_otc_remain_separate(self):
        adapter, wire = self.adapter(catalog({"USDCOP": 99004, "USDCOP-OTC": 99005}))
        await self.order(adapter)
        await self.order(adapter, "USD/COP")
        self.assertEqual([order["active_id"] for order in wire.orders], [99005, 99004])

    async def test_zero_payout_does_not_block_valid_turbo_instrument(self):
        response = catalog({"USDCOP-OTC": 99011})
        response["result"]["turbo"]["actives"]["99011"]["option"]["profit"]["commission"] = 100
        adapter, wire = self.adapter(response)
        result = await self.order(adapter)
        self.assertTrue(result["win"])
        self.assertEqual(wire.orders[0]["active_id"], 99011)

    async def test_unknown_otc_does_not_fall_back_to_regular(self):
        adapter, wire = self.adapter(catalog({"USDCOP": 99006}))
        with self.assertRaisesRegex(RuntimeError, "sem opção Turbo disponível"):
            await self.order(adapter)
        self.assertEqual(wire.orders, [])

    async def test_unsupported_expiry_is_rejected_before_payout_or_order(self):
        adapter, wire = self.adapter(catalog({"USDCOP-OTC": 99007}))
        with self.assertRaisesRegex(RuntimeError, "Expiração M3"):
            await adapter.payout("USD/COP-OTC", expiration=3)
        with self.assertRaisesRegex(RuntimeError, "Expiração M3"):
            await adapter.order_and_result("demo", "USD/COP-OTC", "call", 2, 3)
        self.assertEqual(wire.orders, [])

    async def test_broker_rejection_is_not_retried(self):
        adapter, wire = self.adapter(catalog({"USDCOP-OTC": 99007}))
        wire.accept_order = False
        with self.assertRaisesRegex(RuntimeError, "market is closed"):
            await self.order(adapter)
        self.assertEqual(len(wire.orders), 1)

    async def test_catalog_update_is_isolated_from_iq_option(self):
        before = copy.deepcopy(iq_constants.ACTIVES)
        adapter, wire = self.adapter(catalog({"USDCOP-OTC": 99008}))
        await adapter.order_and_result("demo", "USD/COP-OTC", "call", 2, 1)
        self.assertEqual(exnova_constants.ACTIVES["USDCOP-OTC"], 99008)
        self.assertEqual(iq_constants.ACTIVES, before)

    async def test_invalid_catalog_does_not_supply_an_id(self):
        adapter, wire = self.adapter(None)
        invalid = [None, {}, {"isSuccessful": False, "result": catalog({"USDCOP-OTC": 99009})["result"]},
                   {"isSuccessful": True, "result": {"turbo": {"actives": {
                       "invalid": {"name": "front.USDCOP-OTC"},
                       "-1": {"name": "front.USDCOP-OTC"},
                       "99010": {"name": None}}}}}]
        for response in invalid:
            wire.api_option_init_all_result = response
            adapter._sync_binary_assets()
            self.assertNotIn("USDCOP-OTC", exnova_constants.ACTIVES)
        self.assertEqual(wire.orders, [])


if __name__ == "__main__":
    unittest.main()
