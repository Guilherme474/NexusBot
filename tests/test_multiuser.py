"""Paper-only integration checks for two NEXUS identities; no broker SDK calls."""
import base64
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

os.environ.setdefault("NEXUS_CREDENTIALS_KEY", "MhJvBb7fE8BfCMbWWkkkGs7p7eE2fehjVXJBgIA3l_4=")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient
from fastapi import HTTPException

import app as bot
import cloud_engine as engine
import nexus_auth as auth


def b64(obj):
    return base64.urlsafe_b64encode(json.dumps(obj,separators=(",",":")).encode()).decode().rstrip("=")


@pytest.fixture
def identities(tmp_path,monkeypatch):
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    name=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,"NEXUS test signing key")])
    cert=(x509.CertificateBuilder().subject_name(name).issuer_name(name)
          .public_key(key.public_key()).serial_number(1)
          .not_valid_before(datetime.now(timezone.utc)-timedelta(days=1))
          .not_valid_after(datetime.now(timezone.utc)+timedelta(days=1))
          .sign(key,hashes.SHA256()))
    from cryptography.hazmat.primitives.serialization import Encoding
    monkeypatch.setattr(auth,"_download_certs",lambda:{"test":cert.public_bytes(Encoding.PEM).decode()})
    monkeypatch.setattr(auth,"_check_access",lambda token,uid:True)
    async def paper_refresh(refresh_token,uid):
        if refresh_token!="paper-refresh-account-"+uid:
            raise HTTPException(403,"Sessão NEXUS pertence a outra conta")
        return refresh_token,time.time()+3600
    monkeypatch.setattr(bot,"exchange_refresh_token",paper_refresh)
    monkeypatch.setattr(engine,"USERS_DIR",str(tmp_path/"users"))
    monkeypatch.setattr(engine,"INGEST_TOKEN","paper-signals-only")
    engine.user_states.clear()
    auth._access_cache.clear()
    orders=[]

    class FakeAdapter:
        def __init__(self,uid=None):
            self.email=self.password=None
            self.mode="demo"
            self.connected=False
            self._task=None
            self.api=SimpleNamespace(get_balance=lambda: 1000.0)
            self.outcomes=[]
        async def connect(self,email,password,mode):
            self.email,self.password,self.mode=email,password,mode
            self.connected=True
            return self.status()
        async def ensure_connected(self,mode):
            assert self.email and self.password
            self.connected=True; self.mode=mode
            return self.status()
        def status(self):
            return {"connected":self.connected,"mode":self.mode,"broker":"PAPER"}
        async def payout(self,*args):
            return .8
        async def order_and_result(self,**kw):
            orders.append((self.email,kw["asset"],kw["amount"]))
            win=self.outcomes.pop(0) if self.outcomes else True
            return {"order_id":"paper-"+str(len(orders)),"win":win,
                    "profit":round(kw["amount"]*.8,2) if win else -kw["amount"]}

    monkeypatch.setattr(bot,"BROKERS",{"iqoption":("IQ Option",FakeAdapter),
                                        "exnova":("Exnova",FakeAdapter),
                                        "bullex":("Bullex",FakeAdapter)})
    monkeypatch.setattr(engine,"_target",lambda _:time.time()+.05)

    def token(uid,nonce="one"):
        now=int(time.time())
        head=b64({"alg":"RS256","kid":"test","typ":"JWT"})
        body=b64({"iss":"https://securetoken.google.com/nexus-binary","aud":"nexus-binary",
                  "sub":uid,"iat":now,"exp":now+3600,"nonce":nonce})
        message=f"{head}.{body}".encode()
        signature=key.sign(message,padding.PKCS1v15(),hashes.SHA256())
        return (message.decode()+"."+base64.urlsafe_b64encode(signature).decode().rstrip("="))

    return token,orders,tmp_path


def req(token,uid,nonce="one"):
    return {"Authorization":"Bearer "+token(uid,nonce)}


def test_two_users_vault_config_and_restart(identities):
    token,orders,path=identities
    legacy=path/"legacy.enc"
    legacy.write_bytes(b"old global encrypted credentials")
    with TestClient(bot.app) as client:
        assert client.get("/api/state").status_code==401
        assert client.get("/api/state",headers={"Authorization":"Bearer "+token("alice")+"corrupt"}).status_code==401
        for uid,email in [("alice","alice@example.test"),("bob","bob@example.test")]:
            assert client.post("/api/broker/iqoption/connect",headers=req(token,uid),
                               json={"email":email,"password":"secret","mode":"demo"}).status_code==200
            assert client.post("/api/auth/cloud-session",headers=req(token,uid),
                               json={"refresh_token":"paper-refresh-account-"+uid}).status_code==200
        a={"mode":"demo","market":"OTC","timeframe":"M1","entry_amount":4,
           "gale_level":1,"loss_recovery_pct":50,"stop_loss":50}
        b={"mode":"demo","market":"OTC","timeframe":"M5","entry_amount":9,
           "gale_level":0,"loss_recovery_pct":0,"stop_loss":100}
        assert client.put("/api/config",headers=req(token,"alice"),json={**a,"user_id":"bob"}).status_code==200
        assert client.put("/api/config",headers=req(token,"bob"),json=b).status_code==200
        assert client.get("/api/state",headers=req(token,"alice"),params={"user_id":"bob"}).json()["config"]["entry_amount"]==4
        assert client.get("/api/state",headers=req(token,"bob"),params={"user_id":"alice"}).json()["config"]["entry_amount"]==9
        assert client.get("/api/broker/iqoption/saved",headers=req(token,"alice"),params={"user_id":"bob"}).json()["email"]=="alice@example.test"
        assert client.get("/api/broker/iqoption/saved",headers=req(token,"bob")).json()["email"]=="bob@example.test"
        assert client.get("/api/broker/bullex/status",headers=req(token,"alice")).json()["connected"] is False
        assert client.post("/api/broker/bullex/connect",headers=req(token,"alice"),
                           json={"email":"alice-bullex@example.test","password":"p"}).status_code==200
        assert client.get("/api/broker/bullex/saved",headers=req(token,"bob")).json()["saved"] is False
        assert client.post("/api/broker/iqoption/reconnect",headers=req(token,"alice")).status_code==200
        assert client.post("/api/start",headers=req(token,"alice")).status_code==200
        assert client.post("/api/start",headers=req(token,"bob")).status_code==200
        assert client.post("/api/signal",json={"pair":"EURUSD-OTC","direction":"CALL",
                           "time":"10:00","expiry":"M1","market":"OTC"}).status_code==401
        assert client.post("/api/signal",headers={"Authorization":"Bearer paper-signals-only"},
                           json={"pair":"EURUSD-OTC","direction":"CALL","time":"10:00",
                                 "expiry":"M1","market":"OTC","signal_id":"paper-1"}).json()["queued_users"]==1
        time.sleep(.55)
        alice=client.get("/api/state",headers=req(token,"alice")).json()
        bob=client.get("/api/state",headers=req(token,"bob")).json()
        assert len(alice["history"])==1 and len(bob["history"])==0
        assert orders==[("alice@example.test","EURUSD-OTC",4.0)]
        assert client.post("/api/signal",headers={"Authorization":"Bearer paper-signals-only"},
                           json={"pair":"GBPUSD-OTC","direction":"PUT","time":"10:01",
                                 "expiry":"M5","market":"OTC","signal_id":"paper-2"}).json()["queued_users"]==1
        time.sleep(.55)
        assert len(client.get("/api/state",headers=req(token,"bob")).json()["history"])==1
        assert orders[-1][:2]==("bob@example.test","GBPUSD-OTC")
        # Another device's valid token maps to the same signed UID.
        assert len(client.get("/api/state",headers=req(token,"alice","other-device")).json()["history"])==1
        for uid in ("alice","bob"):
            with engine.use_user(uid):
                engine.state.worker.cancel()
        engine.user_states.clear()
        engine.load_all_states()
        assert len(engine.user_states)==2
        assert engine.user_states["alice"].enabled and engine.user_states["bob"].enabled
        # A new process gets fresh per-user adapters from each encrypted vault.
        import asyncio
        client.portal.call(bot._reconnect_user,"alice")
        client.portal.call(bot._reconnect_user,"bob")
        assert client.get("/api/state",headers=req(token,"alice")).json()["history"][0]["signal"]["pair"]=="EURUSD-OTC"
        assert client.get("/api/state",headers=req(token,"bob")).json()["history"][0]["signal"]["pair"]=="GBPUSD-OTC"
        assert client.post("/api/stop",headers=req(token,"alice")).status_code==200
        assert client.get("/api/state",headers=req(token,"bob")).json()["enabled"] is True
        assert client.post("/api/session/reset-demo",headers=req(token,"alice")).status_code==200
        alice_after=client.get("/api/state",headers=req(token,"alice")).json()
        bob_after=client.get("/api/state",headers=req(token,"bob")).json()
        assert len(alice_after["sessions"])==1 and len(alice_after["sessions"][0]["trades"])==1
        assert len(alice_after["history"])==0
        assert len(bob_after["history"])==1 and len(bob_after["sessions"])==0
    assert legacy.read_bytes()==b"old global encrypted credentials"
    alice_vault=(path/"users"/__import__("hashlib").sha256(b"alice").hexdigest()/"credentials.enc").read_bytes()
    assert b"alice@example.test" not in alice_vault and b"secret" not in alice_vault
    alice_session=(path/"users"/__import__("hashlib").sha256(b"alice").hexdigest()/"cloud_session.enc").read_bytes()
    assert b"paper-refresh-account-alice" not in alice_session


def test_uncertain_order_fails_closed_after_restart(identities):
    token,orders,path=identities
    with engine.use_user("alice"):
        engine.state.enabled=True
        engine.state.execution={"stage":"ENVIANDO_ORDEM","at":time.time()}
        engine._persist_config()
    engine.user_states.clear()
    engine.load_all_states()
    assert engine.user_states["alice"].enabled is False
    assert engine.user_states["alice"].session_status=="PAUSED"


def test_gale_and_stop_are_per_account(identities):
    token,orders,_=identities
    with TestClient(bot.app) as client:
        for uid in ("alice","bob"):
            client.post("/api/broker/iqoption/connect",headers=req(token,uid),
                        json={"email":uid+"@example.test","password":"secret","mode":"demo"})
            client.put("/api/config",headers=req(token,uid),json={"market":"OTC",
                "timeframe":"M1" if uid=="alice" else "M5",
                "entry_amount":2,"gale_level":1 if uid=="alice" else 0,
                "gale_multiplier":2,"stop_loss":5,"loss_recovery_pct":50})
            client.post("/api/start",headers=req(token,uid))
        with engine.use_user("alice"):
            engine.state.executor.outcomes=[False,False]
        client.post("/api/signal",headers={"Authorization":"Bearer paper-signals-only"},
                    json={"pair":"EURUSD-OTC","direction":"PUT","time":"12:00",
                          "expiry":"M1","market":"OTC","signal_id":"alice-loss"})
        time.sleep(.55)
        alice=client.get("/api/state",headers=req(token,"alice")).json()
        bob=client.get("/api/state",headers=req(token,"bob")).json()
        assert alice["day_profit"]==-6 and alice["accumulated_loss"]==6
        assert alice["config"]["stop_loss"]==5
        assert alice["session_status"]=="STOP_LOSS" and alice["enabled"] is False
        assert len(alice["history"][0]["legs"])==2
        assert bob["enabled"] is True and bob["day_profit"]==0
        client.post("/api/signal",headers={"Authorization":"Bearer paper-signals-only"},
                    json={"pair":"GBPUSD-OTC","direction":"CALL","time":"12:01",
                          "expiry":"M5","market":"OTC","signal_id":"bob-win"})
        time.sleep(.55)
        assert client.get("/api/state",headers=req(token,"bob")).json()["day_profit"]==1.6


def test_restart_renews_nexus_access_without_browser_and_blocks_other_uid(identities):
    token,orders,_=identities
    with TestClient(bot.app) as client:
        client.post("/api/broker/iqoption/connect",headers=req(token,"alice"),
                    json={"email":"alice@example.test","password":"secret","mode":"demo"})
        assert client.post("/api/auth/cloud-session",headers=req(token,"alice"),
                           json={"refresh_token":"paper-refresh-account-bob"}).status_code==403
        client.post("/api/start",headers=req(token,"alice"))
        engine.user_states["alice"].auth_until=0  # A restarted process has no validated browser session.
        signal={"pair":"EURUSD-OTC","direction":"CALL","time":"12:00",
                "expiry":"M1","market":"OTC","signal_id":"without-access"}
        response=client.post("/api/signal",headers={"Authorization":"Bearer paper-signals-only"},json=signal)
        assert response.json()["queued_users"]==0
        assert orders==[]
        assert client.post("/api/auth/cloud-session",headers=req(token,"alice"),
                           json={"refresh_token":"paper-refresh-account-alice"}).status_code==200
        with engine.use_user("alice"):
            engine.state.worker.cancel()
        engine.user_states.clear()
        engine.load_all_states()
        client.portal.call(bot._reconnect_user,"alice")
        with engine.use_user("alice"):
            engine.state.auth_until=0  # Simulate a second lease expiration.
        signal["signal_id"]="with-access"
        response=client.post("/api/signal",headers={"Authorization":"Bearer paper-signals-only"},json=signal)
        assert response.json()["queued_users"]==1
        time.sleep(.55)
        assert len(orders)==1



def test_h1_result_is_counted_after_market_timeframe_or_toggle_changes(identities):
    import asyncio
    _,_,_=identities
    entry_ms=int(time.time()*1000)+2000
    signal_id=f"OP-PRICE_ACTION:M1:OTC-{entry_ms}"
    with engine.use_user("alice") as st:
        st.config=st.config.model_copy(update={"market":"OTC","timeframe":"M1","h1_retest_m1":True})
        st.seen.add(signal_id)  # Binary signal was accepted by this account.
        bucket=engine._post_loss_bucket("M1")
        bucket.update(waiting=True,required=2,wins=0,started_at=time.time()-5)
        st.post_loss_waiting=True
        # User switches to Mercado/M5 and turns H1 M1 off before the broker result arrives.
        st.config=st.config.model_copy(update={"market":"MERCADO","timeframe":"M5","h1_retest_m1":False})
        result=engine.NexusResult(signal_id=signal_id,engine="H1_RETEST",result="WIN_DIRECT",
                                  pair="EURUSD-OTC",expiry="M1",market="OTC")
        accepted=asyncio.run(engine._receive_nexus_result_for_user(result))
        assert accepted["wins"]==1
        assert accepted["waiting"] is True
        assert bucket["wins"]==1
        unknown=engine.NexusResult(signal_id=f"OP-PRICE_ACTION:M1:OTC-{entry_ms+1000}",
                                   engine="H1_RETEST",result="WIN_DIRECT",expiry="M1",market="OTC")
        rejected=asyncio.run(engine._receive_nexus_result_for_user(unknown))
        assert rejected["ignored"] is True
        assert rejected["reason"]=="signal_not_received"
        assert bucket["wins"]==1

def test_revoked_cloud_session_stops_one_user_without_affecting_other(identities,monkeypatch):
    token,orders,_=identities
    with TestClient(bot.app) as client:
        for uid in ("alice","bob"):
            assert client.post("/api/broker/iqoption/connect",headers=req(token,uid),
                               json={"email":uid+"@example.test","password":"secret"}).status_code==200
            assert client.post("/api/auth/cloud-session",headers=req(token,uid),
                               json={"refresh_token":"paper-refresh-account-"+uid}).status_code==200
            assert client.post("/api/start",headers=req(token,uid)).status_code==200
            engine.user_states[uid].auth_until=0
        async def revoked_alice(refresh_token,uid):
            if uid=="alice": raise HTTPException(401,"Sessão revogada")
            return refresh_token,time.time()+3600
        monkeypatch.setattr(bot,"exchange_refresh_token",revoked_alice)
        signal={"pair":"EURUSD-OTC","direction":"CALL","time":"12:00","expiry":"M1",
                "market":"OTC","signal_id":"revoked-alice"}
        assert client.post("/api/signal",headers={"Authorization":"Bearer paper-signals-only"},
                           json=signal).json()["queued_users"]==1
        time.sleep(.55)
        assert [x[0] for x in orders]==["bob@example.test"]
        assert client.get("/api/state",headers=req(token,"alice")).json()["history"]==[]


def test_bullex_adapter_routes_accounts_only_through_isolated_bridge(monkeypatch):
    import hashlib
    from bullex_adapter import Adapter
    import bullex_adapter
    monkeypatch.setenv("BULLEX_BRIDGE_URL","https://private-bridge.invalid")
    monkeypatch.setenv("BULLEX_BRIDGE_TOKEN","paper-only-secret")
    calls=[]
    class FakeResponse:
        ok=True
        def json(self): return {"connected":False}
    def paper_request(method,url,**kwargs):
        calls.append((method,url,kwargs["headers"]["Authorization"]))
        return FakeResponse()
    monkeypatch.setattr(bullex_adapter.requests,"request",paper_request)
    Adapter("alice").api.call("GET","/status")
    Adapter("bob").api.call("GET","/status")
    assert calls==[("GET","https://private-bridge.invalid/v3/accounts/"+
                    hashlib.sha256(uid.encode()).hexdigest()+"/status","Bearer paper-only-secret")
                   for uid in ("alice","bob")]


def test_lost_order_confirmation_blocks_repeat_after_restart(identities):
    token,orders,_=identities
    with TestClient(bot.app) as client:
        client.post("/api/broker/iqoption/connect",headers=req(token,"alice"),
                    json={"email":"alice@example.test","password":"secret"})
        client.post("/api/start",headers=req(token,"alice"))
        with engine.use_user("alice"):
            async def timeout(**kw):
                orders.append(("alice@example.test",kw["asset"],kw["amount"]))
                raise RuntimeError("paper confirmation lost")
            engine.state.executor.order_and_result=timeout
        client.post("/api/signal",headers={"Authorization":"Bearer paper-signals-only"},
                    json={"pair":"EURUSD-OTC","direction":"CALL","time":"12:00",
                          "expiry":"M1","market":"OTC","signal_id":"uncertain-paper"})
        time.sleep(.55)
        before=client.get("/api/state",headers=req(token,"alice")).json()
        assert before["enabled"] is False
        assert before["execution"]["stage"]=="ENVIANDO_ORDEM"
        assert len(orders)==1
        assert client.post("/api/start",headers=req(token,"alice")).status_code==409
        with engine.use_user("alice"):
            engine.state.worker.cancel()
        engine.user_states.clear()
        engine.load_all_states()
        assert engine.user_states["alice"].enabled is False
        assert engine.user_states["alice"].execution["stage"]=="ENVIANDO_ORDEM"


def test_firebase_refresh_response_uid_is_checked_against_signed_token(identities,monkeypatch):
    token,_,_=identities
    monkeypatch.setattr(auth,"_exchange_refresh_token",lambda _:{
        "id_token":token("bob"),"refresh_token":"paper-refresh-account-bob","user_id":"bob"})
    import asyncio
    with pytest.raises(HTTPException) as error:
        asyncio.run(auth.exchange_refresh_token("paper-refresh-account-bob","alice"))
    assert error.value.status_code==403


def test_binary_degraded_access_is_denied_even_if_cached_entitlement_is_allowed(monkeypatch):
    import io
    def response(degraded):
        return io.BytesIO(json.dumps({"ok":True,"access":{"allowed":True,
                                                               "degraded":degraded}}).encode())
    monkeypatch.setattr(auth.urllib.request,"urlopen",lambda request,timeout:response(True))
    assert auth._check_access("paper-id-token","alice") is False
    monkeypatch.setattr(auth.urllib.request,"urlopen",lambda request,timeout:response(False))
    assert auth._check_access("paper-id-token","alice") is True

def test_real_expired_uncertain_order_can_be_reset_without_broker(identities):
    token,orders,_=identities
    with TestClient(bot.app) as client:
        with engine.use_user("alice"):
            engine.state.config.mode="real"
            engine.state.enabled=False
            engine.state.session_status="PAUSED"
            engine.state.execution={
                "stage":"ORDEM_RESULTADO",
                "signal":{"expiry":"M1"},
                "level":0,
                "at":time.time()-120,
            }
            engine._persist_config()
        response=client.post("/api/session/reset-real",headers=req(token,"alice"))
        assert response.status_code==200, response.text
        assert response.json()["expired_execution_cleared"] is True
        with engine.use_user("alice"):
            assert engine.state.execution is None
            assert engine.state.enabled is False
            assert engine.state.session_status=="IDLE"


def test_real_unexpired_uncertain_order_cannot_be_cleared_early(identities):
    token,orders,_=identities
    with TestClient(bot.app) as client:
        with engine.use_user("alice"):
            engine.state.config.mode="real"
            engine.state.enabled=False
            engine.state.session_status="PAUSED"
            engine.state.execution={
                "stage":"ORDEM_RESULTADO",
                "signal":{"expiry":"M5"},
                "level":0,
                "at":time.time(),
            }
            engine._persist_config()
        response=client.post("/api/session/reset-real",headers=req(token,"alice"))
        assert response.status_code==409
        with engine.use_user("alice"):
            assert engine.state.execution is not None
            assert engine.state.session_status=="PAUSED"

def test_real_reset_does_not_depend_on_broker_balance_or_credentials(identities):
    token,orders,_=identities
    with TestClient(bot.app) as client:
        with engine.use_user("alice"):
            engine.state.config.mode="real"
            engine.state.enabled=False
            engine.state.execution=None
            engine.state.executor=None
            engine.state.broker_balance=123.45
            engine.state.session_status="PAUSED"
            engine._persist_config()
        response=client.post("/api/session/reset-real",headers=req(token,"alice"))
        assert response.status_code==200, response.text
        assert response.json()["balance_refresh_required"] is True
        with engine.use_user("alice"):
            assert engine.state.execution is None
            assert engine.state.enabled is False
            assert engine.state.session_status=="IDLE"
            assert engine.state.broker_balance is None

def test_start_auto_recovers_expired_uncertain_real_order(identities):
    token,orders,_=identities
    with TestClient(bot.app) as client:
        connected=client.post("/api/broker/iqoption/connect",headers=req(token,"alice"),
                              json={"email":"alice@example.test","password":"secret","mode":"real"})
        assert connected.status_code==200, connected.text
        with engine.use_user("alice"):
            engine.state.config.mode="real"
            engine.state.enabled=False
            engine.state.execution={
                "stage":"ORDEM_RESULTADO",
                "signal":{"expiry":"M1"},
                "level":0,
                "at":time.time()-120,
            }
            engine.state.session_status="PAUSED"
            engine._persist_config()
        response=client.post("/api/start",headers=req(token,"alice"))
        assert response.status_code==200, response.text
        with engine.use_user("alice"):
            assert engine.state.execution is None
            assert engine.state.enabled is True
            assert engine.state.session_status=="ACTIVE"

