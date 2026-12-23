"""Router Lambda: the OGC dispatcher's front, without GDAL, xarray or numpy.

It answers what needs no rendering itself: the OGC API metadata
(/collections, /conformance), redirects or proxies to outside providers
(Planetary Computer, Esri, GIBS) and, in the hybrid, tiles from PMTiles.
Everything else (tiler-rendered tiles and maps, /datasets presets, /cmr) is
handed to the tiler function of the same deployment with a direct Lambda
Invoke (YCGS_TILER_FUNCTION, an API Gateway v2 event), so only requests that
render pay for the tiler's start-up.

The package is a few tens of MB (Dockerfile target `zip`, router.zip) and
starts in well under a second.

Access is checked as in the tiler (edge.py): requests must carry CloudFront's
X-Origin-Verify secret (YCGS_ORIGIN_VERIFY), which is passed on to the tiler,
and CORS allows YCGS_CORS_ORIGINS (`*`: the public API).
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import time
import uuid

import anyio
import boto3
from botocore.config import Config
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from mangum import Mangum
from starlette.middleware.cors import CORSMiddleware
from starlette.types import Receive, Scope, Send

from .edge import EdgeMiddleware
from .ogc import products as P
from .ogc import router as R

logger = logging.getLogger(__name__)
TILER = os.environ.get("YCGS_TILER_FUNCTION", "")
_lambda = None  # created on first use


def _client():
    global _lambda
    if _lambda is None:
        _lambda = boto3.client("lambda", region_name=os.environ.get("AWS_REGION"),
                               config=Config(read_timeout=60, connect_timeout=5, retries={"max_attempts": 0}))
    return _lambda


def _event(scope: Scope) -> dict:
    """An API Gateway HTTP API (payload 2.0) event for the request, as Mangum reads it."""
    headers: dict[str, str] = {}
    for k, v in scope["headers"]:
        key = k.decode("latin-1").lower()
        if key in ("authorization", "content-length"):
            continue  # the tiler is not public (X-Origin-Verify is passed on: the tiler checks it too)
        headers[key] = f"{headers[key]},{v.decode('latin-1')}" if key in headers else v.decode("latin-1")
    host = headers.get("x-ycgs-host") or headers.get("host", "")
    headers["x-ycgs-host"] = host  # URLs the tiler builds (TileJSON) point at the router's host
    path = scope["path"]
    return {
        "version": "2.0",
        "routeKey": "$default",
        "rawPath": path,
        "rawQueryString": scope.get("query_string", b"").decode("latin-1"),
        "headers": headers,
        "requestContext": {
            "http": {"method": scope["method"], "path": path, "protocol": "HTTP/1.1", "sourceIp": "127.0.0.1",
                     "userAgent": headers.get("user-agent", "")},
            "domainName": host,
            "requestId": str(uuid.uuid4()),
            "routeKey": "$default",
            "stage": "$default",
            "timeEpoch": int(time.time() * 1000),
        },
        "isBase64Encoded": False,
    }


async def invoke_tiler(scope: Scope, receive: Receive, send: Send) -> None:
    """ASGI app: the request, answered by the tiler function."""
    if scope["type"] != "http":
        return
    payload = json.dumps(_event(scope)).encode()
    try:
        r = await anyio.to_thread.run_sync(lambda: _client().invoke(FunctionName=TILER, Payload=payload))
        out = json.loads(r["Payload"].read())
    except Exception as e:
        logger.warning("tiler invoke failed", exc_info=True)
        await R._error(send, 502, f"tiler: {type(e).__name__}")
        return
    if r.get("FunctionError") and out.get("errorType") == "Function.ResponseSizeTooLarge":
        await R._error(send, 413, "the image is larger than this service can send (6 MB); ask for a smaller one")
        return
    if r.get("FunctionError"):
        await R._error(send, 502, f"tiler: {out.get('errorType', 'error')}")
        return
    body = out.get("body") or ""
    body = base64.b64decode(body) if out.get("isBase64Encoded") else body.encode()
    headers = [(k.lower().encode(), str(v).encode()) for k, v in (out.get("headers") or {}).items()
               if k.lower() not in ("content-length", "transfer-encoding")]
    await send({"type": "http.response.start", "status": int(out.get("statusCode", 502)), "headers": headers})
    await send({"type": "http.response.body", "body": body})


def create_app() -> FastAPI:
    app = FastAPI(title="YCGS tiler router", openapi_url="/router/openapi.json", docs_url=None, redoc_url=None)
    app.include_router(R.router)

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        return {"ok": True, "role": "router", "region": os.environ.get("AWS_REGION")}

    @app.exception_handler(P.ProductError)
    async def product_error(request, exc: P.ProductError):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status, headers={"cache-control": "no-store"})

    # No route matched (/datasets/..., /cmr/..., the tiler's own pages): the tiler answers.
    app.router.default = invoke_tiler

    hybrid = None
    if index := os.environ.get("YCGS_PMTILES_INDEX"):
        from .ogc.hybrid import PMTilesSource

        hybrid = PMTilesSource(index)
    # Tiler-rendered OGC requests are rewritten to preset paths and fall through to invoke_tiler.
    # Last added = outermost: Edge -> CORS -> OGC -> routes (as in the tiler, main.py).
    app.add_middleware(R.OGCMiddleware, hybrid=hybrid)
    origins = os.environ.get("YCGS_CORS_ORIGINS", "*")
    app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in origins.split(",")],
                       allow_methods=["GET", "HEAD"], expose_headers=R.EXPOSE_HEADERS)
    app.add_middleware(EdgeMiddleware, secret=os.environ.get("YCGS_ORIGIN_VERIFY") or None)
    return app


try:  # Mangum runs requests on the current event loop (Python 3.14 no longer creates one implicitly)
    asyncio.get_event_loop()
except RuntimeError:
    asyncio.set_event_loop(asyncio.new_event_loop())

app = create_app()
app.middleware_stack = app.build_middleware_stack()
handler = Mangum(app, lifespan="off", text_mime_types=["application/json", "text/html"])
