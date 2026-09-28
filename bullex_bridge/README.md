# Bullex bridge

Bullex uses websocket-client 1.8.0. The main NEXUS service must retain
websocket-client 0.56.0 for IQ Option and Exnova. Do not add bullexapi to
backend/requirements.txt.

The Railway service bullex-bridge-v2 builds branch bullex-bridge with root
directory /bullex_bridge. That branch's root railway.json selects this
Dockerfile; main's root railway.json continues to configure NEXUS itself.
The Dockerfile pins the upstream source and repairs its missing http package
initializer before installation. Both imports are checked during the build.

Bridge variables: PORT=8080, BULLEX_BRIDGE_TOKEN (random shared secret),
NEXUS_ENABLE_REAL (reference to the main service's existing setting).
Optional BULLEX_MAX_ACCOUNTS caps simultaneous account worker processes (8 by
default). Size the service and cap together after measuring memory in staging.
Main variables: BULLEX_BRIDGE_URL referencing the bridge's private domain on
port 8080; BULLEX_BRIDGE_TOKEN referencing the bridge's secret.

/health reports isolation=process-per-account. The v3 gateway forwards
authenticated `/v3/accounts/<sha256(uid)>/{status,connect,disconnect,balance,
payout,order}` to a dedicated subprocess over a private Unix socket. Each
worker still uses the pinned global-state SDK, isolated from other workers.
The Bot derives the account hash exclusively from its verified Firebase UID.
The bridge has no public domain and never writes login credentials to disk.

Build: `docker build -t nexus-bullex bullex_bridge`.
Tests require a separate environment with bridge dependencies, the repaired
pinned Bullex package, and httpx==0.28.1:
`python -m unittest discover -s tests -p test_bullex_bridge.py -v`.
These tests simulate broker replies and do not place trades.

Orders use one POST with a unique request ID followed by result polling.
If confirmation is lost, check the broker history; never automatically
resubmit an entry. Recent request IDs are kept in memory for 24 hours;
after a restart an unknown ID is an error, not permission to resend.
Do not deploy the v3 bridge by itself: the current Bot uses global routes, and
the paired Bot revision uses v3 routes that do not exist in the old bridge.
