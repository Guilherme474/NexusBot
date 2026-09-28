"""Gateway tests use a local paper worker; no brokerage order is sent."""
import hashlib
import os
import sys
from pathlib import Path
import httpx

from fastapi.testclient import TestClient

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"bullex_bridge"))
import coordinator
from fake_bullex_worker import build_app


def test_gateway_uses_distinct_processes_and_denies_untrusted_requests(monkeypatch):
    monkeypatch.setenv("BULLEX_BRIDGE_TOKEN","paper-only-secret")
    fake_apps={}
    spawn_arguments=[]
    class PaperProcess:
        def __init__(self):
            self.pid=1000+len(spawn_arguments)
            self.returncode=None
        def terminate(self): self.returncode=0
        def kill(self): self.returncode=-9
        async def wait(self): return self.returncode
    async def paper_spawn(*args,**kwargs):
        spawn_arguments.append(args)
        fake_apps[args[args.index("--uds")+1].split("/")[-1]]=build_app()
        return PaperProcess()
    monkeypatch.setattr(coordinator.asyncio,"create_subprocess_exec",paper_spawn)
    monkeypatch.setattr(coordinator.httpx,"AsyncHTTPTransport",
                        lambda uds: httpx.ASGITransport(app=fake_apps[Path(uds).name]))
    alice=hashlib.sha256(b"alice").hexdigest()
    bob=hashlib.sha256(b"bob").hexdigest()
    headers={"Authorization":"Bearer paper-only-secret"}
    with TestClient(coordinator.app) as client:
        assert client.get("/health").json()["isolation"]=="process-per-account"
        assert client.get(f"/v3/accounts/{alice}/status").status_code==401
        assert client.get("/v3/accounts/invalid/status",headers=headers).status_code==404
        assert client.get(f"/v3/accounts/{alice}/status",headers=headers).json()["connected"] is False
        for account,email in ((alice,"alice@example.test"),(bob,"bob@example.test")):
            response=client.post(f"/v3/accounts/{account}/connect",headers=headers,
                                 json={"email":email,"password":"paper","mode":"demo"})
            assert response.status_code==200,response.text
        assert coordinator.workers[alice].pid != coordinator.workers[bob].pid
        assert spawn_arguments[0][spawn_arguments[0].index("--uds")+1] != spawn_arguments[1][spawn_arguments[1].index("--uds")+1]
        for account,email in ((alice,"alice@example.test"),(bob,"bob@example.test")):
            payload={"request_id":"paper-order-1234","amount":2,"mode":"demo"}
            response=client.post(f"/v3/accounts/{account}/order",headers=headers,json=payload)
            assert response.json()["result"]["paper_account"]==email
            assert client.get(f"/v3/accounts/{account}/order/paper-order-1234",
                              headers=headers).json()["result"]["paper_account"]==email
        assert client.post(f"/v3/accounts/{alice}/disconnect",headers=headers).status_code==200
        assert client.get(f"/v3/accounts/{alice}/status",headers=headers).json()["connected"] is False
        assert client.get(f"/v3/accounts/{bob}/status",headers=headers).json()["email"]=="bob@example.test"
