"""Access check shared by the tiler app and the router Lambda (no titiler imports)."""

from __future__ import annotations

import hmac
import json

from starlette.types import ASGIApp, Receive, Scope, Send


# region edge-middleware
class EdgeMiddleware:
    """Requests must come through CloudFront (shared secret header), and URLs the
    app builds (TileJSON) use the CloudFront host rather than API Gateway's."""

    def __init__(self, app: ASGIApp, secret: str | None):
        self.app, self.secret = app, secret.encode() if secret else None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope["headers"])
        if self.secret is not None:
            if not hmac.compare_digest(headers.get(b"x-origin-verify", b""), self.secret):
                body = json.dumps({"detail": "Forbidden"}).encode()
                await send(
                    {"type": "http.response.start", "status": 403, "headers": [(b"content-type", b"application/json")]}
                )
                await send({"type": "http.response.body", "body": body})
                return
            if fwd := headers.get(b"x-ycgs-host"):
                scope = dict(scope)
                scope["headers"] = [(k, v) for k, v in scope["headers"] if k != b"host"] + [(b"host", fwd)]
                scope["scheme"] = "https"
                scope["ycgs_host"] = fwd.decode("latin-1")  # our own CloudFront host: the secret vouches for it
        await self.app(scope, receive, send)


# endregion edge-middleware
