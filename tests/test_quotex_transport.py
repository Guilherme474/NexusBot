import json
import unittest

from backend.quotex_transport import QuotexTransport, SocketEvent


class FakeSocket:
    def __init__(self):
        self.sent = []

    def send(self, packet):
        self.sent.append(packet)


class QuotexTransportTests(unittest.TestCase):
    def setUp(self):
        self.client = QuotexTransport()
        self.client.ws = FakeSocket()

    def test_engineio_v3_handshake_opens_socketio_namespace(self):
        self.client._on_message(None, '0{"sid":"test-session","upgrades":[],"pingInterval":25000,"pingTimeout":20000}')
        self.assertEqual(self.client.ws.sent, ["40"])
        self.assertEqual(self.client._sid, "test-session")
        self.assertTrue(self.client._engine_open)

    def test_engineio_ping_is_answered_with_pong(self):
        self.client._on_message(None, "2")
        self.assertEqual(self.client.ws.sent, ["3"])

    def test_socketio_event_is_exposed_without_guessing_event_name(self):
        payload = {"symbol": "EURUSD", "price": 1.1}
        self.client._on_message(None, "42" + json.dumps(["server_event_x", payload]))
        event = self.client.next_event(timeout=0.01)
        self.assertEqual(event.name, "server_event_x")
        self.assertEqual(event.payload, payload)

    def test_namespace_connected_packet_sets_ready(self):
        self.client._on_message(None, "40")
        self.assertTrue(self.client._ready.is_set())
        self.assertTrue(self.client._namespace_open)

    def test_authentication_uses_caller_ssid_and_demo_flag(self):
        self.client._namespace_open = True
        def send(packet):
            self.client.ws.send(packet)
            self.client.events.put(SocketEvent(
                name="s_authorization",
                payload={"isSuccessful": True, "userId": "test"},
                received_at=0,
            ))
        self.client._send = send
        result = self.client.authenticate("test-ssid", is_demo=False, timeout=0.1)
        self.assertTrue(result["isSuccessful"])
        packet = self.client.ws.sent[-1]
        self.assertTrue(packet.startswith('42["authorization",'))
        self.assertIn('"isDemo":0', packet)
        self.assertIn('"session":"test-ssid"', packet)

    def test_binary_quotes_frame_uses_preceding_event_header(self):
        self.client._on_message(None, '451-["quotes/stream",{"_placeholder":true,"num":0}]')
        payload = [["EURUSD", 1796500000, 1.1234, 1]]
        raw = b"\\x04" + json.dumps(payload).encode("utf-8")
        self.client._on_data(None, raw, 2, True)
        event = self.client.next_event(timeout=0.01)
        self.assertEqual(event.name, "quotes/stream")
        self.assertEqual(event.payload, payload)

    def test_subscribe_asset_sends_only_read_only_market_events(self):
        self.client._namespace_open = True
        result = self.client.subscribe_asset("EURUSD_otc", 60)
        self.assertEqual(result, {"asset": "EURUSD_otc", "period": 60, "subscribed": True})
        self.assertEqual(len(self.client.ws.sent), 3)
        self.assertIn('["instruments/follow","EURUSD_otc"]', self.client.ws.sent[0])
        self.assertIn('"period":60', self.client.ws.sent[1])
        self.assertIn('["chart_notification/get"', self.client.ws.sent[2])

    def test_malformed_event_is_ignored(self):
        self.client._on_message(None, '42{"not":"an event array"}')
        self.assertIsNone(self.client.next_event(timeout=0.01))


if __name__ == "__main__":
    unittest.main()
