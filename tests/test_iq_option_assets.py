"""Offline regression tests: no broker credentials, sockets or real orders."""
import copy
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch


def load_adapter():
    package = types.ModuleType("iqoptionapi")
    stable = types.ModuleType("iqoptionapi.stable_api")
    constants = types.ModuleType("iqoptionapi.constants")
    constants.ACTIVES = {"EURUSD": 1}
    stable.IQ_Option = None
    package.constants = constants
    source = Path(__file__).resolve().parents[1] / "backend/iq_option/main.py"
    spec = importlib.util.spec_from_file_location("nexus_adapter_under_test", source)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {
        "iqoptionapi": package,
        "iqoptionapi.stable_api": stable,
        "iqoptionapi.constants": constants,
    }):
        spec.loader.exec_module(module)
    return module, constants


class BrokerStub:
    def __init__(self, actives, catalog):
        self.actives = actives
        self.catalog = catalog
        self.api = types.SimpleNamespace(api_option_init_all_result=None)
        self.calls = []
        self.orders = []
        self.accept_order = True

    def check_connect(self):
        return True

    def get_all_ACTIVES_OPCODE(self):
        return self.actives

    def get_all_profit(self):
        # iqoptionapi.get_all_profit leaves its init response on this attribute.
        self.calls.append("get_all_profit")
        self.api.api_option_init_all_result = copy.deepcopy(self.catalog)
        return {"CHFJPY-OTC": {"turbo": .82}, "EURCHF-OTC": {"turbo": .82},
                "EURUSD": {"turbo": .82}, "EURUSD-OTC": {"turbo": .82}}

    def update_ACTIVES_OPCODE(self):
        raise AssertionError("Order path must not launch additional asset discovery")

    def get_all_init(self):
        raise AssertionError("Reuse the response already fetched for payout")

    def buy(self, amount, asset, direction, expiration):
        # Matches stable_api.buy: the actual request uses the shared opcode map.
        active_id = self.actives[asset]
        self.orders.append({"active_id": active_id, "asset": asset, "amount": amount,
                            "direction": direction, "expiration": expiration})
        return (True, "offline-order") if self.accept_order else (False, "market is closed")

    def check_win_v4(self, order_id):
        return "win", 8.2


def catalog(entries):
    return {"isSuccessful": True, "result": {
        "binary": {"actives": {}}, "turbo": {"actives": {
            str(active_id): {"name": "front." + name}
            for name, active_id in entries.items()
        }}
    }}


class BrokerAssetTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.module, self.constants = load_adapter()

    def adapter(self, response):
        adapter = self.module.Adapter()
        broker = BrokerStub(self.constants.ACTIVES, response)
        adapter.api = broker
        adapter.connected = True
        return adapter, broker

    async def order(self, adapter, asset="CHF/JPY-OTC", mode="demo"):
        return await adapter.order_and_result(
            mode=mode, asset=asset, direction="call", amount=10,
            expiration=1, operation_type="Binária")

    async def test_missing_otc_pairs_use_ids_from_payout_catalog(self):
        # Synthetic IDs belong only to this fixture; production has no fixed IDs.
        adapter, broker = self.adapter(catalog({"CHFJPY-OTC": 90001, "EURCHF-OTC": 90002}))
        for pair, active_id in [("CHF/JPY-OTC", 90001), ("EUR/CHF-OTC", 90002)]:
            self.assertEqual(await adapter.payout(pair), .82)
            result = await self.order(adapter, pair)
            self.assertEqual(broker.orders[-1]["active_id"], active_id)
            self.assertEqual(result["order_id"], "offline-order")
            self.assertEqual(result["profit"], 8.2)
        self.assertEqual(broker.calls, ["get_all_profit", "get_all_profit"])
        self.assertEqual(len(broker.orders), 2)

    async def test_current_catalog_replaces_obsolete_static_id(self):
        adapter, broker = self.adapter(catalog({"EURUSD": 90003}))
        await adapter.payout("EUR/USD")
        await self.order(adapter, "EUR/USD")
        self.assertEqual(broker.orders[0]["active_id"], 90003)

    async def test_regular_and_otc_remain_distinct(self):
        adapter, broker = self.adapter(catalog({"EURUSD": 90004, "EURUSD-OTC": 90005}))
        await adapter.payout("EUR/USD-OTC")
        await self.order(adapter, "EUR/USD-OTC")
        await self.order(adapter, "EUR/USD")
        self.assertEqual([x["active_id"] for x in broker.orders], [90005, 90004])

    async def test_missing_otc_never_falls_back_to_regular_market(self):
        adapter, broker = self.adapter(catalog({"EURUSD": 90004}))
        await adapter.payout("EUR/USD-OTC")
        with self.assertRaisesRegex(RuntimeError, "não suportado"):
            await self.order(adapter, "EUR/USD-OTC")
        self.assertEqual(broker.orders, [])

    async def test_uses_the_same_live_dictionary_as_library_buy(self):
        adapter, broker = self.adapter(catalog({"CHFJPY-OTC": 90006}))
        broker.actives = {"EURUSD": 1}  # Library can replace its dictionary.
        await adapter.payout("CHF/JPY-OTC")
        await self.order(adapter)
        self.assertEqual(broker.orders[0]["active_id"], 90006)

    async def test_untrusted_or_missing_catalog_does_not_create_an_asset_id(self):
        responses = [None, {}, {"isSuccessful": False, "result": catalog({"CHFJPY-OTC": 90001})["result"]},
                     {"isSuccessful": True, "result": {"turbo": {"actives": {
                         "invalid": {"name": "front.CHFJPY-OTC"},
                         "-1": {"name": "front.CHFJPY-OTC"},
                         "90007": {"name": None}}}}}]
        for response in responses:
            adapter, broker = self.adapter(response)
            await adapter.payout("CHF/JPY-OTC")
            with self.assertRaisesRegex(RuntimeError, "não suportado"):
                await self.order(adapter)
            self.assertEqual(broker.orders, [])

    async def test_broker_rejection_is_preserved_without_retry(self):
        adapter, broker = self.adapter(catalog({"CHFJPY-OTC": 90008}))
        broker.accept_order = False
        await adapter.payout("CHF/JPY-OTC")
        with self.assertRaisesRegex(RuntimeError, "market is closed"):
            await self.order(adapter)
        self.assertEqual(len(broker.orders), 1)

    async def test_real_mode_guard_remains_effective(self):
        adapter, broker = self.adapter(catalog({"CHFJPY-OTC": 90009}))
        await adapter.payout("CHF/JPY-OTC")
        with patch.dict("os.environ", {"NEXUS_ENABLE_REAL": "false"}):
            with self.assertRaisesRegex(RuntimeError, "REAL bloqueado"):
                await self.order(adapter, mode="real")
        self.assertEqual(broker.orders, [])


if __name__ == "__main__":
    unittest.main()
