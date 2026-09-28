"""Private Bullex gateway; each NEXUS account lives in its own OS process.

The pinned bullexapi library stores websocket state in process global variables.
All broker code runs in child processes reached over private Unix sockets.
"""
import asyncio
import hmac
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response

app = FastAPI(title="NEXUS Bullex Gateway", version="3.0", docs_url=None, redoc_url=None)
ROOT = Path(tempfile.mkdtemp(prefix="nexus-bullex-"))
os.chmod(ROOT, 0o700)
WORKER_DIRECTORY = Path(__file__).resolve().parent
WORKER_APP = "bridge:app"
workers = {}
workers_lock = asyncio.Lock()
ACCOUNT_RE = re.compile(r"^[0-9a-f]{64}$")
OPERATIONS = {"status", "connect", "disconnect", "balance", "payout", "order"}


def _authorized(value):
    secret = os.getenv("BULLEX_BRIDGE_TOKEN", "")
    if not secret:
        raise HTTPException(503, "Serviço Bullex não configurado")
    if not hmac.compare_digest(value, "Bearer " + secret):
        raise HTTPException(401, "Acesso não autorizado")


def _worker_alive(account):
    process = workers.get(account)
    return process if process is not None and process.returncode is None else None


async def _spawn(account):
    async with workers_lock:
        if process := _worker_alive(account):
            return process
        limit = max(1, min(64, int(os.getenv("BULLEX_MAX_ACCOUNTS", "8"))))
        if sum(p.returncode is None for p in workers.values()) >= limit:
            raise HTTPException(503, "Capacidade de contas Bullex atingida")
        sock = ROOT / account
        sock.unlink(missing_ok=True)
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "uvicorn", WORKER_APP, "--uds", str(sock),
            "--no-access-log", cwd=str(WORKER_DIRECTORY),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        workers[account] = process
        try:
            async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=str(sock)),
                                         base_url="http://bullex-worker", timeout=1) as client:
                for _ in range(100):
                    if process.returncode is not None:
                        break
                    try:
                        if (await client.get("/health")).status_code == 200:
                            return process
                    except httpx.HTTPError:
                        pass
                    await asyncio.sleep(.1)
            raise HTTPException(503, "Conta Bullex não iniciou")
        except Exception:
            await _stop(account)
            raise


async def _stop(account):
    process = workers.pop(account, None)
    if process is not None and process.returncode is None:
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=5)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
    (ROOT / account).unlink(missing_ok=True)


@app.get("/health")
def health():
    return {"ok": True, "service": "NEXUS Bullex Gateway", "version": "3.0",
            "isolation": "process-per-account"}


@app.api_route("/v3/accounts/{account}/{operation}", methods=["GET", "POST"])
@app.api_route("/v3/accounts/{account}/{operation}/{request_id}", methods=["GET"])
async def forward(account: str, operation: str, request: Request, request_id: str = "",
                  authorization: str = Header(default="")):
    _authorized(authorization)
    if not ACCOUNT_RE.fullmatch(account):
        raise HTTPException(404, "Conta Bullex inválida")
    if operation not in OPERATIONS or (request_id and operation != "order"):
        raise HTTPException(404, "Rota Bullex desconhecida")
    if request_id and (len(request_id) > 100 or not re.fullmatch(r"[a-zA-Z0-9_-]+", request_id)):
        raise HTTPException(404, "Ordem Bullex inválida")
    if operation == "status" and not _worker_alive(account):
        return {"broker": "BULLEX", "connected": False, "mode": "demo", "ready": True}
    if operation == "connect":
        await _spawn(account)
    if not _worker_alive(account):
        raise HTTPException(503, "Conta Bullex desconectada; reconecte em Ajustes")
    socket = str(ROOT / account)
    path = "/" + operation + ("/" + request_id if request_id else "")
    try:
        async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=socket),
                                     base_url="http://bullex-worker",
                                     timeout=httpx.Timeout(60, connect=3)) as client:
            result = await client.request(request.method, path, params=request.query_params,
                                          content=await request.body(),
                                          headers={"Authorization": authorization,
                                                   "Content-Type": "application/json"})
    except httpx.HTTPError as exc:
        raise HTTPException(503, "Conta Bullex não respondeu; confira ordens antes de repetir") from exc
    if operation == "disconnect" and result.is_success:
        await _stop(account)
    return Response(content=result.content, status_code=result.status_code,
                    media_type="application/json")


@app.on_event("shutdown")
async def shutdown():
    for account in tuple(workers):
        await _stop(account)
    shutil.rmtree(ROOT, ignore_errors=True)
