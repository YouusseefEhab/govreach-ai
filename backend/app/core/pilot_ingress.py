"""Accept the pilot ingress contract from one verified socket peer."""

from ipaddress import ip_address

from starlette.datastructures import Headers
from starlette.responses import JSONResponse


class PilotIngress:
    def __init__(self, app, *, host: str, proxy_ip: str):
        self.app = app
        self.host = host
        self.proxy_ip = proxy_ip

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        peer = scope.get("client")
        headers = Headers(scope=scope)
        addresses = headers.getlist("x-forwarded-for")
        if (not peer or peer[0] != self.proxy_ip or scope.get("scheme") != "http"
                or headers.getlist("host") != [self.host]
                or headers.getlist("x-forwarded-proto") != ["https"]
                or len(addresses) != 1):
            await self.reject(scope, receive, send)
            return
        try:
            client = ip_address(addresses[0])
        except ValueError:
            await self.reject(scope, receive, send)
            return
        if client.is_unspecified or client.is_multicast or getattr(client, "scope_id", None) is not None:
            await self.reject(scope, receive, send)
            return

        # Downstream code sees only the validated values. Leave Host and Origin intact.
        forwarded = {b"forwarded", b"x-real-ip"}
        sanitized = [(name, value) for name, value in scope["headers"]
                     if name.lower() not in forwarded and not name.lower().startswith(b"x-forwarded-")]
        await self.app({**scope, "client": (str(client), 0), "scheme": "https", "headers": sanitized}, receive, send)

    @staticmethod
    async def reject(scope, receive, send):
        response = JSONResponse({"detail": "Pilot ingress is required."}, status_code=403,
                                headers={"Cache-Control": "no-store"})
        await response(scope, receive, send)
