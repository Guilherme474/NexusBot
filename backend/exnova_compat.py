"""Keep Exnova callbacks compatible with IQ Option's websocket-client 0.56."""


def install_websocket_compat(api_module):
    """Adapt only Exnova's WebSocket; never change websocket or IQ Option."""
    original = api_module.WebsocketClient
    if getattr(original, "_nexus_callback_compat", False):
        return

    class CompatibleWebsocketClient(original):
        _nexus_callback_compat = True

        def __init__(self, api):
            super().__init__(api)
            # 0.56 omits the socket argument for bound methods; Exnova expects
            # it. Plain functions receive the socket in both old and new APIs.
            self.wss.on_message = lambda ws, message: self.on_message(ws, message)

    api_module.WebsocketClient = CompatibleWebsocketClient
