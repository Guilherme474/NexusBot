"""Exercise the installed broker/WebSocket libraries without opening sockets."""
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import exnova.api as exnova_api
import exnova.global_value as exnova_globals
from exnova.ws.client import WebsocketClient
from iqoptionapi.ws.client import WebsocketClient as IQWebsocketClient
from websocket import WebSocketApp

source = Path(__file__).resolve().parents[1] / "backend/exnova_compat.py"
spec = importlib.util.spec_from_file_location("exnova_compat_under_test", source)
compat = importlib.util.module_from_spec(spec)
spec.loader.exec_module(compat)


class ExnovaCallbacksTests(unittest.TestCase):
    def setUp(self):
        self.api = exnova_api.exnova("trade.exnova.com", "ws.trade.exnova.com", "", "")
        # The upstream timestamp getter blocks forever on None.
        self.api.timesync.server_timestamp = 0
        self.api.profile.msg = None
        self.original_class = exnova_api.WebsocketClient
        self.addCleanup(setattr, exnova_api, "WebsocketClient", self.original_class)
        self.globals_patch = patch.multiple(
            exnova_globals, check_websocket_if_connect=None,
            check_websocket_if_error=False, websocket_error_reason=None,
            balance_id=None, ssl_Mutual_exclusion=False,
        )
        self.globals_patch.start()
        self.addCleanup(self.globals_patch.stop)

    def client(self):
        compat.install_websocket_compat(exnova_api)
        return exnova_api.WebsocketClient(self.api)

    def test_original_callback_reproduces_missing_message(self):
        client = WebsocketClient(self.api)
        with self.assertLogs("websocket", level="ERROR") as captured:
            client.wss._callback(client.wss.on_message, '{"name":"timeSync","msg":1000}')
        self.assertEqual(self.api.timesync.server_timestamp, 0)
        self.assertTrue(any("message" in line for line in captured.output))

    def test_legacy_dispatch_delivers_time_and_login_profile(self):
        client = self.client()
        client.wss._callback(client.wss.on_open)
        self.assertEqual(exnova_globals.check_websocket_if_connect, 1)
        client.wss._callback(client.wss.on_message,
                             json.dumps({"name": "timeSync", "msg": 1700000000000}))
        self.assertEqual(self.api.timesync.server_timestamp, 1700000000)
        profile = {"balances": [{"id": 123, "type": 4}], "balance": 1000}
        client.wss._callback(client.wss.on_message,
                             json.dumps({"name": "profile", "msg": profile}))
        self.assertEqual(self.api.profile.msg, profile)
        self.assertEqual(exnova_globals.balance_id, 123)
        self.assertFalse(exnova_globals.ssl_Mutual_exclusion)

    def test_legacy_error_and_close_callbacks_update_connection(self):
        client = self.client()
        client.wss._callback(client.wss.on_open)
        with self.assertLogs("exnova.ws.client", level="ERROR"):
            client.wss._callback(client.wss.on_error, RuntimeError("offline test"))
        self.assertTrue(exnova_globals.check_websocket_if_error)
        self.assertEqual(exnova_globals.websocket_error_reason, "offline test")
        client.wss._callback(client.wss.on_close, *client.wss._get_close_args(None))
        self.assertEqual(exnova_globals.check_websocket_if_connect, 0)

    def test_explicit_socket_dispatch_and_close_status_are_also_supported(self):
        client = self.client()
        client.wss.on_open(client.wss)
        client.wss.on_message(client.wss, '{"name":"timeSync","msg":2000}')
        self.assertEqual(self.api.timesync.server_timestamp, 2)
        client.wss.on_close(client.wss, 1000, "closed")
        self.assertEqual(exnova_globals.check_websocket_if_connect, 0)

    def test_patch_is_idempotent_and_does_not_change_iq_or_websocket(self):
        import iqoptionapi.api as iq_api
        import websocket
        original_iq = iq_api.WebsocketClient
        self.client()
        patched = exnova_api.WebsocketClient
        compat.install_websocket_compat(exnova_api)
        self.assertIs(exnova_api.WebsocketClient, patched)
        self.assertIs(iq_api.WebsocketClient, original_iq)
        self.assertIs(iq_api.WebsocketClient, IQWebsocketClient)
        self.assertIs(websocket.WebSocketApp, WebSocketApp)


if __name__ == "__main__":
    unittest.main()
