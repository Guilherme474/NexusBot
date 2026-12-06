import asyncio
import json
import time

from quotex_adapter import QuotexAdapter
from cloud_engine import Signal
from pyquotex.global_value import WebsocketStatus


class FakeSlot:
    def clear(self):
        pass

    async def wait(self, timeout=0):
        return {"id": "qx-order-123"}


class FakeAPI:
    def __init__(self):
        self.account_type = 1
        self.tournament_id = 0
        self.buy_id = None
        self.buy_successful = None
        self.frames = []
        self.slots = type("Slots", (), {"buy_confirm": FakeSlot()})()

    async def settings_apply(self, *args, **kwargs):
        self.settings = (args, kwargs)

    async def send_websocket_request(self, frame):
        self.frames.append(frame)


class FakeClient:
    def __init__(self):
        self.api = FakeAPI()
        self.api.state = type("State", (), {"status": WebsocketStatus.CONNECTED})()
        self.started = None

    async def start_realtime_price(self, asset, duration):
        self.started = (asset, duration)

    async def get_server_time(self):
        return 1

    async def check_win(self, order_id, duration=0):
        assert order_id == "qx-order-123"
        assert duration == 60
        return "win", 1.7


def test_quotex_signal_source_defaults_to_iq_option():
    base = Signal(pair="EURUSD", direction="CALL", time="12:01", expiry="M1")
    quotex = Signal(pair="EURUSD_otc", direction="PUT", time="12:01",
                    expiry="M1", market="OTC", source="QUOTEX")
    assert base.source == "IQ_OPTION"
    assert quotex.source == "QUOTEX"


def test_quotex_adapter_sends_exactly_one_order_frame():
    async def run():
        adapter = QuotexAdapter("test-user")
        client = FakeClient()
        adapter.client = client
        adapter.api = client.api
        adapter.connected = True
        adapter.mode = "demo"

        result = await adapter.order_and_result(
            mode="demo", asset="EURUSD_OTC", direction="put",
            amount=2.5, expiration=1, operation_type="Binária"
        )

        orders = [x for x in client.api.frames if x.startswith('42["orders/open",')]
        assert len(orders) == 1
        payload = json.loads(orders[0][len('42["orders/open",'):-1])
        assert payload["asset"] == "EURUSD_otc"
        assert payload["action"] == "put"
        assert payload["amount"] == 2.5
        assert result == {
            "win": True, "draw": False, "profit": 1.7,
            "order_id": "qx-order-123", "status": "win"
        }

    asyncio.run(run())


def test_quotex_adapter_rejects_stale_signal_without_order():
    async def run():
        adapter = QuotexAdapter("test-user")
        client = FakeClient()
        adapter.client = client
        adapter.api = client.api
        adapter.connected = True
        adapter.mode = "demo"
        try:
            await adapter.order_and_result(
                mode="demo", asset="EURUSD", direction="call",
                amount=2.0, expiration=1, signal_time=time.time() - 30
            )
        except RuntimeError as exc:
            assert "expirado" in str(exc).lower()
        else:
            raise AssertionError("stale Quotex signal should be rejected")
        assert not any(x.startswith('42["orders/open",') for x in client.api.frames)

    asyncio.run(run())
