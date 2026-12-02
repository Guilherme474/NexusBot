"""Paper-only full NEXUS routes + Safirion adapter, no brokerage credentials/orders."""
import asyncio
import hashlib
import time

from fastapi.testclient import TestClient
from test_multiuser import identities, req, bot, engine
import safirion_adapter as saf


def test_safirion_two_customers_receive_binary_signals_in_separate_accounts(identities, monkeypatch):
    token, _, path = identities
    accounts, orders = {}, []
    def call(self, method, route, *, payload=None, params=None, timeout=12):
        account=accounts.setdefault(self.account,{"connected":False,"mode":"demo"})
        if route=="/connect":
            account.update(connected=True,mode=payload["mode"],email=payload["email"])
        elif route=="/disconnect":
            account["connected"]=False
        elif route=="/balance": return {"balance":1000.0}
        elif route=="/payout": return {"payout":.8}
        elif route=="/order":
            orders.append((self.account,payload))
            return {"state":"done","result":{"order_id":len(orders),"profit":payload["amount"]*.8,"win":True}}
        return {"connected":account["connected"],"mode":account["mode"],"broker":"SAFIRION"}
    monkeypatch.setattr(saf.Bridge,"call",call)
    monkeypatch.setitem(bot.BROKERS,"safirion",("Safirion",saf.Adapter))
    with TestClient(bot.app) as client:
        for uid,tf,amount in [("alice","M1",4),("bob","M5",9)]:
            headers=req(token,uid)
            assert client.post("/api/broker/safirion/connect",headers=headers,json={"email":uid+"@example.test","password":"paper-secret","mode":"demo"}).status_code==200
            assert client.post("/api/auth/cloud-session",headers=headers,json={"refresh_token":"paper-refresh-account-"+uid}).status_code==200
            assert client.put("/api/config",headers=headers,json={"mode":"demo","market":"OTC","timeframe":tf,"entry_amount":amount,"gale_level":0}).status_code==200
            assert client.post("/api/start",headers=headers).status_code==200
        for tf in ["M1","M5"]:
            response=client.post("/api/signal",headers={"Authorization":"Bearer paper-signals-only"},json={"pair":"EURUSD-OTC","direction":"CALL","time":"10:00","expiry":tf,"market":"OTC","signal_id":"safirion-paper-"+tf})
            assert response.json()["queued_users"]==1
        deadline=time.monotonic()+3
        while len(orders)<2 and time.monotonic()<deadline:time.sleep(.05)
        assert {(key,payload["amount"]) for key,payload in orders}=={(hashlib.sha256(b"alice").hexdigest(),4),(hashlib.sha256(b"bob").hexdigest(),9)}
        assert {p["expiration"] for _,p in orders}=={1,5}
        assert all(p["expires_at"]>time.time() for _,p in orders)
        assert all("min_payout" not in p for _,p in orders), "Binary-approved signals are not re-gated by Bot payout metadata"
        for uid in ["alice","bob"]:
            assert client.get("/api/broker/safirion/saved",headers=req(token,uid),params={"user_id":"someone-else"}).json()["email"]==uid+"@example.test"
            client.post("/api/stop",headers=req(token,uid))
        # Switching away and back must preserve a usable account-scoped bridge.
        assert client.post("/api/broker/iqoption/connect",headers=req(token,"alice"),json={"email":"paper","password":"paper"}).status_code==200
        assert client.post("/api/broker/safirion/reconnect",headers=req(token,"alice")).status_code==200
        assert client.get("/api/broker/safirion/status",headers=req(token,"bob")).json()["connected"] is True
    for uid in ["alice","bob"]:
        vault=(path/"users"/hashlib.sha256(uid.encode()).hexdigest()/"credentials.enc").read_bytes()
        assert b"paper-secret" not in vault and uid.encode()+b"@example.test" not in vault


def test_safirion_does_not_retry_order_post(monkeypatch):
    adapter=saf.Adapter("paper-alice")
    count=[]
    async def ensure(mode):return {}
    monkeypatch.setattr(adapter,"ensure_connected",ensure)
    adapter._quotes[("EURUSD-OTC","Binária")]=.8
    def call(method,path,**kw):
        count.append((method,path));raise RuntimeError("connection lost")
    monkeypatch.setattr(adapter.api,"call",call)
    import pytest
    with pytest.raises(RuntimeError):
        asyncio.run(adapter.order_and_result("demo","EURUSD-OTC","call",10,1,expires_at=123))
    assert count==[("POST","/order")]
