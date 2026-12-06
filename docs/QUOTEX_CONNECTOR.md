# Quotex connector (isolated branch)

This branch adds an isolated, read-only Quotex WebSocket connector.

## Current scope

- Engine.IO v3 / Socket.IO WebSocket handshake against
  `wss://ws2.quotex.com/socket.io/?EIO=3&transport=websocket`.
- Socket.IO namespace connection and server ping/pong.
- Explicit SSID authorization supplied by the authenticated NEXUS user.
- Text event and binary attachment decoding, including the `451-` event header
  followed by an Engine.IO binary JSON frame.
- Per-NEXUS-UID in-memory sessions and authenticated API endpoints.
- No SSID persistence, no order submission, and no changes to existing broker
  adapters.

## API

All routes require the normal NEXUS Authorization header:

- `POST /api/quotex/connect` with JSON `{"ssid":"...","is_demo":true}`
- `POST /api/quotex/subscribe` with JSON `{"asset":"EURUSD","timeframe":1}` (M1; use `5` for M5)
- `GET /api/quotex/status`
- `GET /api/quotex/events?limit=50`
- `POST /api/quotex/disconnect`

The SSID is used only to send the authorization frame and is not written to
`credentials.enc` or any other file. The server keeps the live connection in
memory per authenticated UID. A service restart therefore requires reconnecting.

## Important protocol boundary

The WebSocket endpoint and Engine.IO version are confirmed by the browser
connection details. Public protocol implementations also document the
authorization event and binary event framing. However, the exact Quotex
subscription payload needed to request a particular symbol/timeframe has not
yet been verified against this account/session. This branch therefore exposes
received raw events and does not invent a candle subscription or send trades.
Market-data integration is not considered complete until a real authenticated
session returns quote/candle events and their payloads are validated.

## Tests

Run from repository root:

```bash
python -m unittest discover -s tests -p 'test_quotex_transport.py' -v
```
