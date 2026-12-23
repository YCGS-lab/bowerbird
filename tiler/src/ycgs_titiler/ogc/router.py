"""OGC API dispatcher: one URL scheme for every product, whoever renders it.

    /collections                                    OGC API Common
    /collections/{id}                               ...with its deployment, providers, times
    /collections/{id}/map?bbox&width&height         OGC API Maps
    /collections/{id}/map/tiles[/WebMercatorQuad]   OGC API Tiles (tileset list / metadata)
    /collections/{id}/map/tiles/WebMercatorQuad/{z}/{row}/{col}
    /xyz/{id}/{z}/{x}/{y}.png                       XYZ (512-pixel tiles)

    /collections/{id}/times?start&end               time steps of a tiler-rendered product

Query parameters: `datetime` (OGC; default: the product's representative
time), `provider` (default: the product's first), `upstream` = redirect |
proxy (outside providers; default YCGS_UPSTREAM_MODE, else redirect; a
provider may fix it, e.g. basemaps always redirect), `pixel_selection`
(first | median | mean: how a time window's scenes are combined),
`max_cloud_cover` (Landsat) and `api_key` (Planet).

Tiles and maps are rendered server side, either by an outside service
(Planetary Computer, Esri ImageServer, NASA GIBS) or by this tiler's presets
in the same process. Outside tiles are a 302 to the provider (the browser
fetches it there) or fetched and returned (proxy). Tiler-rendered products
are only served by the deployment next to their data (YCGS_DEPLOYMENT): a
request elsewhere gets 421 with the right deployment, so data is always read
in its region and only rendered tiles travel.
"""

from __future__ import annotations

import functools
import json
import logging
import os
import re
import time
from urllib.parse import parse_qsl, urlencode

import anyio
import httpx
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .. import limits as L
from .. import lookups
from . import openapi
from . import products as P

logger = logging.getLogger(__name__)

TILE_RE = re.compile(
    r"^/(?:xyz/(?P<xid>[\w-]+)/(?P<xz>\d+)/(?P<xx>\d+)/(?P<xy>\d+)\.(?P<xfmt>png|webp|jpg)"
    r"|collections/(?P<tid>[\w-]+)/map/tiles/WebMercatorQuad/(?P<tz>\d+)/(?P<trow>\d+)/(?P<tcol>\d+))$"
)
MAP_RE = re.compile(r"^/collections/(?P<id>[\w-]+)/map$")
TIMES_RE = re.compile(r"^/collections/(?P<id>[\w-]+)/times$")
CACHE_OK = "public, max-age=86400, s-maxage=31536000"
CACHE_EMPTY = "public, max-age=86400"
FORMATS = {"png": "image/png", "webp": "image/webp", "jpg": "image/jpeg", "jpeg": "image/jpeg"}

router = APIRouter()


def deployment() -> str | None:
    return os.environ.get("YCGS_DEPLOYMENT")


def upstream_mode(query: dict[str, str]) -> str:
    mode = query.get("upstream") or os.environ.get("YCGS_UPSTREAM_MODE", "redirect")
    if mode not in ("redirect", "proxy"):
        raise P.ProductError(400, "upstream must be redirect or proxy")
    return mode


# region pc-search
def _register(body: dict) -> str:
    r = httpx.post(f"{P.catalog()['pc_api']}/mosaic/register", json=body, timeout=20)
    r.raise_for_status()
    data = r.json()
    return data.get("id") or data["searchid"]


lookups.register("pc-search", _register)


# Planetary Computer's registered searches expire (a stale id answers 410 Gone):
# re-register at most this often.
PC_SEARCH_TTL_S = 600


@functools.lru_cache(maxsize=512)
def _pc_search(body_json: str, epoch: int) -> str:
    body = json.loads(body_json)
    return lookups.cached("pc-search", {**body, "_epoch": epoch}, ttl=PC_SEARCH_TTL_S,
                          compute=lambda: _register(body))


def pc_search(body_json: str) -> str:
    """Planetary Computer mosaic id for a search: registered, then cached (here and in the lookup cache) for
    PC_SEARCH_TTL_S at most."""
    return _pc_search(body_json, int(time.time() // PC_SEARCH_TTL_S))


# endregion pc-search


# region resolve
def check_deployment(p: P.Product) -> None:
    dep = deployment()
    if dep and dep != p.deployment:
        raise P.ProductError(421, f"{p.id} is rendered by the {p.deployment} deployment, not {dep}")


def times_target(pid: str, query: dict[str, str]) -> P.Target:
    """The tiler's list of time steps for a product it renders (`/datasets/{preset}/times`)."""
    p = P.get(pid)
    cfg = p.providers.get("tiler")
    if cfg is None or not p.time.get("step"):
        raise P.ProductError(404, f"{pid}: no time list here (its time steps come from its provider's catalog)")
    check_deployment(p)
    params = tuple((k, query[k]) for k in ("start", "end") if query.get(k))
    return P.Target("tiler", path=f"/datasets/{cfg['preset']}/times", params=params)


def resolve(pid: str, kind: str, z: int | None, x: int | None, y: int | None, query: dict[str, str], bbox=None,
            width: int = P.TILE, height: int = P.TILE, fmt: str = "png") -> P.Target | None:
    """What renders this tile or map; None when it is outside the product's coverage."""
    p = P.get(pid)
    provider = query.get("provider") or p.default_provider
    if provider not in p.providers:
        raise P.ProductError(400, f"{pid}: provider must be one of {', '.join(p.providers)}")
    per = P.period(p, query.get("datetime"))
    opts = P.Options.from_query(query)
    cfg = P.variant(p, p.providers[provider], per)
    if kind == "tile":
        bbox = P.tile_bbox(z, x, y)
    if not P.intersects(p, bbox):
        return None
    if provider == "tiler":
        check_deployment(p)
        where = f"{z}/{x}/{y}" if kind == "tile" else f"{','.join(f'{v:.3f}' for v in bbox)}/{width}x{height}"
        return P.tiler_target(p, cfg, per, kind, where, fmt, opts)
    if provider == "xyz":
        if kind != "tile":
            raise P.ProductError(501, f"{pid}: maps are not available from a tile service; use tiles")
        return P.xyz_target(p, cfg, per, z, x, y, opts)
    if provider == "esri":
        return P.esri_target(cfg, bbox, width, height, fmt)
    if provider == "gibs":
        return P.gibs_target(cfg, per, bbox, width, height)
    if provider == "pc":
        if kind != "tile":
            raise P.ProductError(501, f"{pid}: maps are not available from Planetary Computer; use tiles")
        sid = pc_search(json.dumps(P.pc_search_body(cfg, per, opts), sort_keys=True))
        return P.pc_target(cfg, sid, z, x, y, fmt, opts)
    raise P.ProductError(500, f"unknown provider {provider}")


def _renders_here(p: P.Product, query: dict[str, str]) -> bool:
    """Whether this request is rendered by the tiler (its cost depends on the area and time asked for)."""
    return (query.get("provider") or p.default_provider) == "tiler"


def check_tile_limits(pid: str, z: int, x: int, y: int, query: dict[str, str]) -> None:
    """limits.py: indices in range (400); a rendered product's tiles only near its zooms (404)."""
    L.check_tile(z, x, y)
    p = P.get(pid)
    if _renders_here(p, query) and not L.zoom_in_range(z, p.min_zoom, p.max_zoom):
        lim = L.limits()
        raise L.LimitError(f"{pid} is served at zooms {max(p.min_zoom - lim.zoom_below, 0)}.."
                           f"{p.max_zoom + lim.zoom_above}", status=404)


def check_map_limits(pid: str, bbox3857, width: int, query: dict[str, str]) -> None:
    """A rendered product's map may be no coarser than its tiles a zoom below min_zoom: the cost of a
    render follows the area read, not the pixels returned (a whole-world NISAR map reads every granule)."""
    p = P.get(pid)
    if not _renders_here(p, query):
        return
    lim = L.limits()
    coarsest = 2 * P.R / P.TILE / 2 ** max(p.min_zoom - lim.zoom_below, 0)  # metres per pixel
    if (bbox3857[2] - bbox3857[0]) / width > coarsest * 1.0001:
        raise L.LimitError(f"{pid}: zoom in; maps are served at {coarsest:.0f} m per pixel or finer "
                           f"(this one: {(bbox3857[2] - bbox3857[0]) / width:.0f})")


def hybrid_applies(pid: str, query: dict[str, str]) -> bool:
    """Whether pre-generated PMTiles may answer: they are built with the product's default provider and
    options, so not for another provider, a pixel selection or a cloud cover other than the default."""
    if "provider" in query or query.get("pixel_selection"):
        return False
    if cc := query.get("max_cloud_cover"):
        try:
            p = P.get(pid)
        except P.ProductError:
            return False
        default = (p.providers[p.default_provider].get("filters") or {}).get("eo:cloud_cover")
        try:
            return default is not None and float(cc) == float(default)
        except ValueError:
            return False
    return True


# endregion resolve


# region middleware
_client: httpx.AsyncClient | None = None


def client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(25.0, connect=5.0), follow_redirects=True,
                                    limits=httpx.Limits(max_connections=64, max_keepalive_connections=64))
    return _client


async def _respond(send: Send, status: int, headers: dict[str, str], body: bytes = b"") -> None:
    await send({"type": "http.response.start", "status": status,
                "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()]})
    await send({"type": "http.response.body", "body": body})


async def _error(send: Send, status: int, detail: str, retry_after: str | None = None) -> None:
    headers = {"content-type": "application/json", "cache-control": "no-store"}
    if retry_after:
        headers["retry-after"] = retry_after
    await _respond(send, status, headers, json.dumps({"detail": detail}).encode())


class OGCMiddleware:
    """Serves /xyz/... and /collections/{id}/map[/tiles/...] by provider (see the module docstring).

    Sits outside PresetMiddleware: tiler-rendered requests are rewritten to
    preset paths and passed on, so they take exactly the dev tiler's path.
    `hybrid` (optional) is tried first (static PMTiles, see hybrid.py)."""

    def __init__(self, app: ASGIApp, hybrid=None):
        self.app, self.hybrid = app, hybrid

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        t, m, tt = TILE_RE.match(path), MAP_RE.match(path), TIMES_RE.match(path)
        if not (t or m or tt):
            await self.app(scope, receive, send)
            return
        query = dict(parse_qsl(scope.get("query_string", b"").decode("latin-1"), keep_blank_values=True))
        if tt:
            try:
                target = times_target(tt["id"], query)
            except P.ProductError as e:
                await _error(send, e.status, e.detail)
                return
            await self._tiler(scope, receive, send, target)
            return
        try:
            if t:
                pid = t["xid"] or t["tid"]
                z = int(t["xz"] or t["tz"])
                x = int(t["xx"] or t["tcol"])
                y = int(t["xy"] or t["trow"])
                fmt = t["xfmt"] or query.get("f", "png")
                check_tile_limits(pid, z, x, y, query)
                if self.hybrid is not None and hybrid_applies(pid, query):
                    hit = await self.hybrid.tile(pid, z, x, y, query)
                    if hit is not None:
                        body, ctype = hit
                        await _respond(send, 200, {"content-type": ctype, "cache-control": CACHE_OK,
                                                   "x-ycgs-provider": "pmtiles"}, body)
                        return
                target = await anyio.to_thread.run_sync(lambda: resolve(pid, "tile", z, x, y, query, fmt=fmt))
            else:
                pid, fmt = m["id"], query.get("f", "png")
                bbox, width, height = self._map_args(query)
                check_map_limits(pid, bbox, width, query)
                target = await anyio.to_thread.run_sync(
                    lambda: resolve(pid, "map", None, None, None, query, bbox=bbox, width=width, height=height, fmt=fmt))
            if fmt not in FORMATS:
                raise P.ProductError(400, f"f must be one of {', '.join(FORMATS)}")
            mode = upstream_mode(query) if target is None or target.upstream is None else target.upstream
        except L.LimitError as e:
            if e.status == 404:  # outside a rendered product's zooms: as an empty tile, cacheable
                await _respond(send, 404, {"content-type": "application/json", "cache-control": CACHE_EMPTY},
                               json.dumps({"detail": e.detail}).encode())
            else:
                await _error(send, e.status, e.detail)
            return
        except P.ProductError as e:
            await _error(send, e.status, e.detail)
            return
        except httpx.HTTPError as e:
            await _error(send, 502, f"upstream search failed: {e}")
            return

        if target is None:  # outside coverage: an empty tile, cacheable
            await _respond(send, 204, {"cache-control": CACHE_EMPTY, "x-ycgs-provider": "none"})
            return
        if target.path is not None:
            await self._tiler(scope, receive, send, target)
        elif mode == "redirect":
            await _respond(send, 302, {"location": target.url, "cache-control": CACHE_OK,
                                       "x-ycgs-provider": target.provider})
        else:
            await self._proxy(send, target)

    @staticmethod
    def _map_args(query: dict[str, str]):
        try:
            bbox = [float(v) for v in query["bbox"].split(",")]
            width, height = int(query.get("width", 1024)), int(query.get("height", 1024))
        except (KeyError, ValueError):
            raise P.ProductError(400, "map needs bbox=minx,miny,maxx,maxy (and width, height)") from None
        if len(bbox) != 4:
            raise P.ProductError(400, "bbox needs 4 numbers")
        L.check_pixels(width, height)
        crs = query.get("bbox-crs", "http://www.opengis.net/def/crs/OGC/1.3/CRS84")
        if crs.endswith("3857"):
            return tuple(bbox), width, height
        if crs.endswith(("CRS84", "4326")):
            w, s = P.lonlat_to_3857(bbox[0], bbox[1])
            e, n = P.lonlat_to_3857(bbox[2], bbox[3])
            return (w, s, e, n), width, height
        raise P.ProductError(400, "bbox-crs must be CRS84 or EPSG:3857")

    async def _tiler(self, scope: Scope, receive: Receive, send: Send, target: P.Target) -> None:
        new_scope = dict(scope)
        new_scope["path"] = target.path
        new_scope["raw_path"] = target.path.encode()
        new_scope["query_string"] = urlencode(target.params).encode()

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["x-ycgs-provider"] = "tiler"
            await send(message)

        await self.app(new_scope, receive, send_wrapper)

    async def _proxy(self, send: Send, target: P.Target) -> None:
        try:
            r = await client().get(target.url)
        except httpx.HTTPError as e:
            await _error(send, 502, f"{target.provider}: {type(e).__name__}")
            return
        if target.provider == "pc" and r.status_code == 404 and b"No assets found" in r.content:
            # Planetary Computer's mosaic has no scene under this tile: empty, as the tiler answers
            await _respond(send, 204, {"cache-control": CACHE_EMPTY, "x-ycgs-provider": "pc"})
            return
        ctype = r.headers.get("content-type", "application/octet-stream")
        if r.status_code == 200 and not ctype.startswith("image/"):
            # Esri ImageServer and GIBS WMS report errors as HTTP 200 with a JSON or XML
            # body: never pass one on as a tile (CloudFront would keep it for a year).
            logger.warning("%s: 200 with %s instead of an image: %s", target.provider, ctype, r.content[:200])
            await _error(send, 502, f"{target.provider}: the provider returned {ctype.split(';')[0]}, not an image")
            return
        if r.status_code == 429:  # the provider throttles us: our service is briefly unavailable, retry
            logger.warning("%s: 429 Too Many Requests", target.provider)
            await _error(send, 503, f"{target.provider}: the provider is throttling requests; retry shortly",
                         retry_after=r.headers.get("retry-after", "60"))
            return
        ok = r.status_code == 200
        headers = {
            "content-type": ctype,
            "cache-control": CACHE_OK if ok else "no-store",
            "x-ycgs-provider": target.provider,
        }
        await _respond(send, r.status_code if r.status_code < 500 else 502, headers, r.content)


# endregion middleware


# region metadata
def _links(base: str, pid: str) -> list[dict]:
    return [
        {"rel": "self", "href": f"{base}/collections/{pid}", "type": "application/json"},
        {"rel": "http://www.opengis.net/def/rel/ogc/1.0/map", "href": f"{base}/collections/{pid}/map", "type": "image/png"},
        {"rel": "http://www.opengis.net/def/rel/ogc/1.0/tilesets-map", "href": f"{base}/collections/{pid}/map/tiles",
         "type": "application/json"},
        {"rel": "item", "href": f"{base}/xyz/{pid}/{{z}}/{{x}}/{{y}}.png", "type": "image/png", "templated": True},
    ]


def _collection(base: str, p: P.Product) -> dict:
    bbox = p.bounds or [-180, -85.0511287798, 180, 85.0511287798]
    temporal = None
    if p.time.get("step"):
        temporal = {"interval": [[None, None]], "step": p.time["step"], "default": p.time.get("default")}
    return {
        "id": p.id,
        "title": p.title,
        "dataset": p.dataset,
        "deployment": p.deployment,
        "providers": list(p.providers),
        "defaultProvider": p.default_provider,
        "minZoom": p.min_zoom,
        "maxZoom": p.max_zoom,
        "tileSize": p.tile_size,
        "extent": {"spatial": {"bbox": [bbox], "crs": "http://www.opengis.net/def/crs/OGC/1.3/CRS84"},
                   "temporal": temporal},
        "links": _links(base, p.id),
    }


def _base(request: Request) -> str:
    return str(request.base_url).rstrip("/")


@router.get("/openapi.json", include_in_schema=False)
def openapi_json():
    """The public API's description (OpenAPI 3.1, ogc/openapi.py); titiler's own is at /api."""
    return JSONResponse(openapi.spec(), media_type="application/vnd.oai.openapi+json;version=3.1",
                        headers={"cache-control": "public, max-age=300"})


@router.get("/docs", include_in_schema=False)
def docs():
    """Its HTML view (Scalar): where CloudFront sends browsers that open the API's root."""
    return HTMLResponse(openapi.docs_html(), headers={"cache-control": "public, max-age=300"})


@router.get("/conformance", tags=["OGC API"])
def conformance():
    return {"conformsTo": [
        "http://www.opengis.net/spec/ogcapi-common-1/1.0/conf/core",
        "http://www.opengis.net/spec/ogcapi-common-2/1.0/conf/collections",
        "http://www.opengis.net/spec/ogcapi-maps-1/1.0/conf/core",
        "http://www.opengis.net/spec/ogcapi-maps-1/1.0/conf/scaling",
        "http://www.opengis.net/spec/ogcapi-maps-1/1.0/conf/spatial-subsetting",
        "http://www.opengis.net/spec/ogcapi-maps-1/1.0/conf/datetime",
        "http://www.opengis.net/spec/ogcapi-tiles-1/1.0/conf/core",
        "http://www.opengis.net/spec/ogcapi-tiles-1/1.0/conf/tileset",
        "http://www.opengis.net/spec/ogcapi-tiles-1/1.0/conf/tilesets-list",
        "http://www.opengis.net/spec/ogcapi-tiles-1/1.0/conf/geodata-tilesets",
    ]}


@router.get("/collections", tags=["OGC API"])
def collections(request: Request):
    base = _base(request)
    return {
        "collections": [_collection(base, p) for p in P.products().values()],
        "links": [{"rel": "self", "href": f"{base}/collections", "type": "application/json"}],
    }


@router.get("/collections/{pid}", tags=["OGC API"])
def collection(pid: str, request: Request):
    return _collection(_base(request), P.get(pid))


@router.get("/collections/{pid}/map/tiles", tags=["OGC API"])
def tilesets(pid: str, request: Request):
    P.get(pid)
    base = _base(request)
    return {"tilesets": [{
        "title": f"{pid} (WebMercatorQuad, 512 px)",
        "tileMatrixSetURI": "http://www.opengis.net/def/tilematrixset/OGC/1.0/WebMercatorQuad",
        "crs": "http://www.opengis.net/def/crs/EPSG/0/3857",
        "dataType": "map",
        "links": [{"rel": "self", "href": f"{base}/collections/{pid}/map/tiles/WebMercatorQuad"}],
    }]}


@router.get("/collections/{pid}/map/tiles/WebMercatorQuad", tags=["OGC API"])
def tileset(pid: str, request: Request):
    p = P.get(pid)
    base = _base(request)
    return {
        "title": p.title,
        "dataType": "map",
        "crs": "http://www.opengis.net/def/crs/EPSG/0/3857",
        "tileMatrixSetURI": "http://www.opengis.net/def/tilematrixset/OGC/1.0/WebMercatorQuad",
        "tileMatrixSetLimits": [{"tileMatrix": str(z)} for z in range(max(p.max_zoom, 0) + 1)],
        "tileSize": p.tile_size,
        "links": [{
            "rel": "item", "type": "image/png", "templated": True,
            "href": f"{base}/collections/{pid}/map/tiles/WebMercatorQuad/{{tileMatrix}}/{{tileRow}}/{{tileCol}}",
        }],
    }


# endregion metadata
