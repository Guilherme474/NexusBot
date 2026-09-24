from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from typing import Literal
import asyncio
from bullexapi.stable_api import Bullex

app=FastAPI(title="NEXUS Bullex Bridge")
api=None
mode="demo"

class Login(BaseModel):
    email:str
    password:str
    mode:Literal["demo","real"]="demo"

class Order(BaseModel):
    asset:str
    direction:Literal["call","put"]
    amount:float
    expiration:int=1

@app.get("/health")
def health():
    ok=False
    try: ok=bool(api and api.check_connect())
    except Exception: pass
    return {"ok":True,"broker":"Bullex","connected":ok,"mode":mode}

@app.post("/connect")
async def connect(body:Login):
    global api,mode
    try:
        api=Bullex(body.email,body.password)
        ok,reason=await asyncio.to_thread(api.connect)
        if not ok: raise RuntimeError(str(reason))
        await asyncio.to_thread(api.change_balance,"REAL" if body.mode=="real" else "PRACTICE")
        mode=body.mode
        return {"ok":True,"connected":True,"mode":mode}
    except Exception as e: raise HTTPException(503,str(e))

@app.get("/balance")
async def balance():
    try:
        if not api or not await asyncio.to_thread(api.check_connect): raise RuntimeError("Bullex desconectada")
        value=await asyncio.to_thread(api.get_balance)
        return {"ok":True,"balance":float(value)}
    except Exception as e: raise HTTPException(503,str(e))

@app.post("/order")
async def order(body:Order):
    try:
        if not api or not await asyncio.to_thread(api.check_connect): raise RuntimeError("Bullex desconectada")
        asset=body.asset.upper().replace("/","").replace(" ","")
        result=await asyncio.to_thread(api.buy,body.amount,asset,body.direction,body.expiration)
        if not isinstance(result,(tuple,list)) or len(result)<2 or not result[0]:
            raise RuntimeError(f"Ordem recusada: {result!r}")
        oid=result[1]
        profit=await asyncio.to_thread(api.check_win_v4,oid)
        if isinstance(profit,(tuple,list)): profit=profit[-1] if profit else 0
        return {"ok":True,"order_id":oid,"profit":float(profit or 0),"win":float(profit or 0)>0}
    except Exception as e: raise HTTPException(503,str(e))
