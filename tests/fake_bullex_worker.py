"""Paper-only ASGI worker used by gateway tests; no broker SDK is imported."""
import os
from fastapi import FastAPI, Header, HTTPException

def build_app():
    app=FastAPI()
    account={"email":None,"mode":"demo","orders":{}}

    def authorize(value):
        if value!="Bearer "+os.getenv("BULLEX_BRIDGE_TOKEN",""):
            raise HTTPException(401,"Unauthorized")

    @app.get("/health")
    def health():
        return {"ok":True}

    @app.get("/status")
    def status(authorization:str=Header(default="")):
        authorize(authorization)
        return {"connected":bool(account["email"]),"email":account["email"],
                "mode":account["mode"],"ready":True}

    @app.post("/connect")
    def connect(body:dict,authorization:str=Header(default="")):
        authorize(authorization)
        account.update(email=body["email"],mode=body["mode"])
        return status(authorization)

    @app.post("/order")
    def order(body:dict,authorization:str=Header(default="")):
        authorize(authorization)
        if not account["email"]:
            raise HTTPException(409,"No account")
        key=body["request_id"]
        account["orders"].setdefault(key,{"state":"done","request_id":key,
                                          "result":{"paper_account":account["email"]}})
        return account["orders"][key]

    @app.get("/order/{request_id}")
    def order_status(request_id:str,authorization:str=Header(default="")):
        authorize(authorization)
        return account["orders"].get(request_id) or {"state":"unknown"}

    @app.post("/disconnect")
    def disconnect(authorization:str=Header(default="")):
        authorize(authorization)
        account["email"]=None
        return {"ok":True}

    return app


app=build_app()
