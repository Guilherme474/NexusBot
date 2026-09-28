"""Listen on IPv4 (Railway healthcheck) and IPv6 (private networking)."""
import asyncio
import os
import socket

import uvicorn


if __name__ == "__main__":
    listener = socket.create_server(
        ("::", int(os.getenv("PORT", "8080"))),
        family=socket.AF_INET6,
        dualstack_ipv6=True,
    )
    server = uvicorn.Server(uvicorn.Config("coordinator:app", log_level="info"))
    asyncio.run(server.serve(sockets=[listener]))
