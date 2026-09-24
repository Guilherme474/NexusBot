"""Bounded waits for the pinned Bullex client, isolated from IQ/Exnova."""
import threading
import time
from functools import partial
from datetime import datetime, timedelta, timezone

import requests
import bullexapi.global_value as values
import bullexapi.stable_api as upstream
from bullexapi.api import BullexAPI
from bullexapi.ws.client import WebsocketClient
from bullexapi.expiration import get_expiration_time


def wait_for(read, timeout, label):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = read()
        if value is not None:
            return value
        time.sleep(0.05)
    raise TimeoutError(f"Bullex não respondeu: {label}")


class TimedAPI(BullexAPI):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.session.verify = True
        self.session.request = partial(self.session.request, timeout=(5, 12))
        self.socket_option_closed = {}

    def start_websocket(self):
        values.check_websocket_if_connect = None
        values.check_websocket_if_error = False
        values.websocket_error_reason = None
        self.websocket_client = WebsocketClient(self)
        self.websocket_thread = threading.Thread(target=self.websocket.run_forever, daemon=True)
        self.websocket_thread.start()

        def read():
            if values.check_websocket_if_error:
                raise ConnectionError("Falha na conexão WebSocket da Bullex")
            return values.check_websocket_if_connect

        ok = wait_for(read, 10, "WebSocket")
        return bool(ok), None if ok else "WebSocket da Bullex fechado"

    def send_ssid(self):
        self.profile.msg = None
        self.ssid(values.SSID)
        return bool(wait_for(lambda: self.profile.msg, 10, "perfil da conta"))

    def connect(self):
        values.ssl_Mutual_exclusion = False
        values.ssl_Mutual_exclusion_write = False
        ok, reason = self.start_websocket()
        if not ok:
            return False, reason
        response = self.get_ssid()
        if isinstance(response, Exception):
            raise ConnectionError("Falha ao acessar a autenticação da Bullex") from response
        ssid = response.cookies.get("ssid") if response is not None else None
        if not ssid:
            self.close()
            return False, "Login Bullex recusado; confira os dados e eventual verificação da conta"
        values.SSID = ssid
        if not self.send_ssid():
            self.close()
            return False, "Sessão Bullex recusada"
        requests.utils.add_dict_to_cookiejar(self.session.cookies, {"ssid": ssid})
        wait_for(lambda: self.timesync.server_timestamp, 10, "horário do servidor")
        if not values.balance_id:
            self.close()
            return False, "A Bullex não informou uma conta disponível"
        return True, None

    def close(self):
        if self.websocket_client:
            self.websocket.close(timeout=2)
        thread = getattr(self, "websocket_thread", None)
        if thread and thread is not threading.current_thread():
            thread.join(timeout=2)


# This module runs only in the dedicated Bullex service.
upstream.BullexAPI = TimedAPI


class Client(upstream.Bullex):
    def get_all_init(self):
        self.api.api_option_init_all_result = None
        self.api.get_api_option_init_all()
        result = wait_for(lambda: self.api.api_option_init_all_result, 8, "catálogo de ativos")
        if not isinstance(result, dict) or result.get("isSuccessful") is not True:
            raise RuntimeError("Catálogo de ativos recusado pela Bullex")
        return result

    def get_profile_ansyc(self):
        return wait_for(lambda: self.api.profile.msg, 10, "perfil")

    def get_balances(self):
        self.api.balances_raw = None
        self.api.get_balances()
        return wait_for(lambda: self.api.balances_raw, 5, "saldo")

    def get_digital_payout(self, active, seconds=5):
        self.api.digital_payout = None
        asset_id = self.get_all_ACTIVES_OPCODE()[active]
        self.api.subscribe_digital_price_splitter(asset_id)
        try:
            return wait_for(lambda: self.api.digital_payout, seconds, "payout digital")
        finally:
            self.api.unsubscribe_digital_price_splitter(asset_id)

    def buy_digital_spot(self, active, amount, action, duration):
        timestamp = int(self.api.timesync.server_timestamp)
        if duration == 1:
            expires, _ = get_expiration_time(timestamp, duration)
        else:
            date = datetime.fromtimestamp(timestamp, timezone.utc) + timedelta(minutes=1, seconds=30)
            while date.minute % duration or date.timestamp() - timestamp <= 30:
                date += timedelta(minutes=1)
            expires = date.timestamp()
        stamp = datetime.fromtimestamp(expires, timezone.utc).strftime("%Y%m%d%H%M")
        side = "C" if action == "call" else "P"
        instrument = f"do{active}{stamp}PT{duration}M{side}SPT"
        request_id = self.api.place_digital_option(instrument, amount)
        order_id = wait_for(lambda: self.api.digital_option_placed_id.get(request_id), 8, "confirmação digital; confira o histórico")
        return isinstance(order_id, int) and order_id > 0, order_id

    def result(self, order_id, expiration, digital=False):
        def read():
            if digital:
                item = self.get_async_order(order_id).get("position-changed", {}).get("msg")
                if not item or item.get("status") != "closed":
                    return None
                if item.get("close_reason") == "expired":
                    return float(item["close_profit"]) - float(item["invest"])
                return float(item["pnl_realized"])
            event = self.api.socket_option_closed.get(order_id)
            if not event:
                return None
            item = event["msg"]
            if item["win"] == "equal":
                return 0.0
            if item["win"] == "loose":
                return -float(item["sum"])
            return float(item["win_amount"]) - float(item["sum"])
        return wait_for(read, expiration * 60 + 90, f"resultado da ordem {order_id}")
