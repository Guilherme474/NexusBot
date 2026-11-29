"""Private, authenticated bridge for one NEXUS Bullex account."""
import asyncio
import hmac
import math
import os
import time
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field
import bullexapi.global_value as values
from transport import Client

app = FastAPI(title="NEXUS Bullex Bridge", version="2.0", docs_url=None, redoc_url=None)
api = None
mode = "demo"
lock = asyncio.Lock()
orders = {}
tasks = set()
last_error = None


def authorized(authorization: str = Header(default="")):
    token = os.getenv("BULLEX_BRIDGE_TOKEN", "")
    if not token:
        raise HTTPException(503, "Serviço Bullex não configurado")
    if not hmac.compare_digest(authorization, f"Bearer {token}"):
        raise HTTPException(401, "Acesso não autorizado")


class Login(BaseModel):
    email: str = Field(min_length=3)
    password: str = Field(min_length=1)
    mode: Literal["demo", "real"] = "demo"


class Order(BaseModel):
    request_id: str = Field(min_length=8, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")
    mode: Literal["demo", "real"] = "demo"
    asset: str = Field(min_length=1, max_length=80)
    direction: Literal["call", "put"]
    amount: float = Field(gt=0, allow_inf_nan=False)
    expiration: Literal[1, 5] = 1
    operation_type: str = "Binária"


def status():
    connected = bool(api and api.check_connect())
    return {"broker": "BULLEX", "connected": connected, "mode": mode,
            "last_error": last_error, "ready": bool(os.getenv("BULLEX_BRIDGE_TOKEN"))}


def require_connection():
    if not api or not api.check_connect():
        raise RuntimeError("Bullex desconectada; conecte novamente em Ajustes")


def real_allowed(desired):
    if desired == "real" and os.getenv("NEXUS_ENABLE_REAL", "false").lower() != "true":
        raise RuntimeError("Modo REAL bloqueado no servidor")


def normalize(asset):
    return str(asset).upper().replace("/", "").replace(" ", "")


def sync_assets(product=None):
    catalog = api.get_all_init()["result"]
    actives = api.get_all_ACTIVES_OPCODE()
    profits = {}
    # Match the exact product used by the order method. api.buy() places
    # Turbo orders; digital orders use their own digital instrument catalog.
    products = (product,) if product else ("binary", "turbo", "digital")
    for product_name in products:
        section = catalog.get(product_name, {})
        entries = section.get("actives", {}) if isinstance(section, dict) else {}
        for raw_id, entry in (entries.items() if isinstance(entries, dict) else ()):
            if not isinstance(entry, dict):
                continue
            name = entry.get("name")
            code = normalize(name.split(".", 1)[-1]) if isinstance(name, str) else ""
            try:
                active_id = int(raw_id)
            except (TypeError, ValueError):
                continue
            if not code or active_id <= 0 or entry.get("enabled") is False or entry.get("is_suspended") is True:
                continue
            actives[code] = active_id
            # Catalog availability, not payout metadata, determines whether
            # the asset can be sent to the broker. Keep the active code even
            # when the commission/payout field is missing or malformed.
            option = entry.get("option")
            profit_info = option.get("profit") if isinstance(option, dict) else {}
            commission = profit_info.get("commission") if isinstance(profit_info, dict) else None
            try:
                payout = max(0.0, min(1.0, (100.0 - float(commission)) / 100.0))
            except (TypeError, ValueError, OverflowError):
                payout = 0.0
            profits[code] = payout
    return profits


def disconnect_sync():
    global api
    old, api = api, None
    if old:
        old.api.close()
    values.SSID = None
    values.balance_id = None
    values.check_websocket_if_connect = 0


def connect_sync(body):
    global api, mode, last_error
    real_allowed(body.mode)
    disconnect_sync()
    client = Client(body.email, body.password)
    try:
        ok, reason = client.connect()
        if not ok:
            raise RuntimeError(str(reason or "Login Bullex recusado"))
        balance_type = 1 if body.mode == "real" else 4
        balances = client.get_profile_ansyc().get("balances", [])
        if not any(item.get("type") == balance_type for item in balances):
            raise RuntimeError(f"Conta {body.mode.upper()} indisponível na Bullex")
        client.change_balance("REAL" if body.mode == "real" else "PRACTICE")
        if client.get_balance_mode() != ("REAL" if body.mode == "real" else "PRACTICE"):
            raise RuntimeError("A Bullex não confirmou o tipo de conta solicitado")
        api, mode, last_error = client, body.mode, None
        return status()
    except Exception:
        if getattr(client, "api", None):
            client.api.close()
        raise


async def locked(fn, *args):
    global last_error
    if lock.locked():
        raise HTTPException(409, "Bullex ocupada; aguarde a operação atual")
    async with lock:
        try:
            return await asyncio.to_thread(fn, *args)
        except Exception as exc:
            last_error = str(exc)
            raise HTTPException(503, last_error) from exc


@app.get("/health")
def health():
    return {"ok": True, "service": "NEXUS Bullex Bridge", "version": "2.0"}


@app.get("/status", dependencies=[Depends(authorized)])
def get_status():
    return status()


@app.post("/connect", dependencies=[Depends(authorized)])
async def connect(body: Login):
    if any(item["state"] == "pending" for item in orders.values()):
        raise HTTPException(409, "Aguarde o resultado da ordem antes de trocar a conta")
    return await locked(connect_sync, body)


@app.post("/disconnect", dependencies=[Depends(authorized)])
async def disconnect():
    if any(item["state"] == "pending" for item in orders.values()):
        raise HTTPException(409, "Aguarde o resultado da ordem antes de desconectar")
    await locked(disconnect_sync)
    return {"ok": True}


@app.get("/balance", dependencies=[Depends(authorized)])
async def balance():
    def read():
        require_connection()
        value = api.get_balance()
        if value is None or not math.isfinite(float(value)):
            raise RuntimeError("A Bullex não informou o saldo")
        return {"balance": float(value), "mode": mode}
    return await locked(read)


@app.get("/payout", dependencies=[Depends(authorized)])
async def payout(asset: str, operation_type: str = "Binária", expiration: int = 1):
    def read():
        require_connection()
        if expiration not in (1, 5):
            raise RuntimeError(f"Expiração M{expiration} não validada na Bullex")
        code = normalize(asset)
        kind = operation_type.lower()
        if "blitz" in kind:
            raise RuntimeError("Bullex: operação Blitz não suportada")
        if "digital" in kind:
            sync_assets()
            if code not in api.get_all_ACTIVES_OPCODE():
                raise RuntimeError(f"Ativo {code} sem opção Digital disponível na Bullex")
            value = float(api.get_digital_payout(code, seconds=expiration * 60) or 0)
            value = value / 100 if value > 1 else value
        else:
            # This bridge submits api.buy(), which is the Turbo product.
            profits = sync_assets("turbo")
            if code not in profits:
                raise RuntimeError(f"Ativo {code} sem opção Turbo disponível para M{expiration} na Bullex")
            value = profits[code]
        if not math.isfinite(value):
            raise RuntimeError(f"Payout inválido retornado pela Bullex para {code}")
        return {"payout": value}
    return await locked(read)


def execute(body, record):
    require_connection()
    real_allowed(body.mode)
    if body.mode != mode:
        raise RuntimeError("Conta Bullex diferente do modo solicitado; reconecte")
    code = normalize(body.asset)
    digital = "digital" in body.operation_type.lower()
    if "blitz" in body.operation_type.lower():
        raise RuntimeError("Bullex: operação Blitz não suportada")
    if digital:
        sync_assets()
        if code not in api.get_all_ACTIVES_OPCODE():
            raise RuntimeError(f"Ativo {code} sem opção Digital disponível na Bullex")
    else:
        available = sync_assets("turbo")
        if code not in available:
            raise RuntimeError(f"Ativo {code} sem opção Turbo disponível na Bullex")
    response = (api.buy_digital_spot(code, body.amount, body.direction, body.expiration)
                if digital else api.buy(body.amount, code, body.direction, body.expiration))
    if not isinstance(response, (tuple, list)) or len(response) != 2:
        raise RuntimeError("Resposta de ordem inválida; confira o histórico da Bullex")
    ok, order_id = response
    if not ok or order_id in (None, False, ""):
        raise RuntimeError(f"Ordem Bullex não confirmada: {order_id!r}; confira o histórico")
    record["order_id"] = order_id
    profit = float(api.result(order_id, body.expiration, digital=digital))
    return {"order_id": order_id, "profit": profit, "win": profit > 0}


async def finish_order(body, record):
    async with lock:
        try:
            record["result"] = await asyncio.to_thread(execute, body, record)
            record["state"] = "done"
        except Exception as exc:
            record.update(state="error", error=str(exc))


@app.post("/order", dependencies=[Depends(authorized)])
async def order(body: Order):
    existing = orders.get(body.request_id)
    if existing:
        if existing["request"] != body.model_dump():
            raise HTTPException(409, "Identificador de ordem já utilizado")
        return {key: value for key, value in existing.items() if key != "request"}
    if lock.locked() or any(item["state"] == "pending" for item in orders.values()):
        raise HTTPException(409, "Aguarde a operação Bullex atual")
    # Retain recent IDs to make duplicate delivery idempotent without leaking memory.
    for key, item in list(orders.items()):
        if item["state"] != "pending" and time.time() - item["created"] > 86400:
            del orders[key]
    record = {"state": "pending", "request_id": body.request_id,
              "request": body.model_dump(), "created": time.time()}
    orders[body.request_id] = record
    task = asyncio.create_task(finish_order(body, record))
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    return {"state": "pending", "request_id": body.request_id}


@app.get("/order/{request_id}", dependencies=[Depends(authorized)])
def order_status(request_id: str):
    record = orders.get(request_id)
    if not record:
        raise HTTPException(404, "Ordem desconhecida; confira o histórico da Bullex antes de repetir")
    return {key: value for key, value in record.items() if key != "request"}
