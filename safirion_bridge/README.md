# Safirion connector

A separate SDK instance, selected balance, connection state and order journal belong to each authenticated NEXUS UID. The Python API derives the bridge account key from the verified UID, never from a browser parameter. Credentials use the existing per-user encrypted NEXUS vault; the bridge keeps SDK credentials only in memory.

The official Quadcode JavaScript SDK is pinned to 1.3.26. Safirion's public `/v1/endpoints` response verified `https://api.trade.safirion.com` and `wss://ws.trade.safirion.com/echo/websocket`. The public client configuration declares platform 605. This establishes protocol grounding, not a completed live login/order test.

Supports NEXUS M1 and M5 signals using a strict availability fallback: Binary → Digital → Blitz. For each product, the bridge checks the exact OTC asset, current buy window and exact signal expiration before selecting it. It never changes the asset, direction, account type or requested M1/M5 expiry. Blitz is used only when its listed duration exactly matches the remaining signal expiry; it is never used as an approximate substitute. If a buy call has started and its response is ambiguous, the bridge does not submit a second product; the order is marked uncertain for reconciliation. Broker-confirmed zero net refunds stop the cycle as DRAW; earlier losses still count in cycle net P/L.

## Deployment

Dedicated Railway service from `/safirion_bridge`; single replica; Dockerfile in this directory; Railway config path `/safirion_bridge/railway.json`; `/health` check. Private network only, no public domain. Mount a persistent volume at `/data`. The main Python service and this service need the same secret `SAFIRION_BRIDGE_TOKEN` (at least 32 characters). Set Python `SAFIRION_BRIDGE_URL=http://safirion-bridge.railway.internal:8080`. Set bridge `PORT=8080`, `SAFIRION_DATA_DIR=/data/safirion` and `NEXUS_ENABLE_REAL` consistently with the main service. No account is connected or Bot activated by deployment.

Accepted order IDs are journaled before SDK submission and are not replayed following a timeout or restart. The SDK itself sends each request once. Pending records recovered after restart become uncertain. The NEXUS execution state also fails closed after interrupted submission. Operators must reconcile an uncertain order with the broker before resuming. Do not run multiple bridge replicas against this file journal.

## Validation

`npm ci --ignore-scripts` then `npm test`. Python: `pytest tests/test_safirion.py tests/test_multiuser.py tests/test_panel_refresh.py`. Browser code: `node --test tests/local-storage.test.cjs tests/panel-refresh.test.cjs`.

Tests use fixtures only, never brokerage credentials or actual orders. They cover customer isolation, encrypted vaults, signals, M1/M5 expiry forwarding, no fallback to real balance, duplicate requests, journal reload, missing exact assets/expirations, payout drop and net results. A live Safirion login, catalog, balance and demo-order acceptance test is still required. Direct WebSocket verification from the development environment was blocked by DNS resolution (`EAI_AGAIN`), not a broker rejection.
