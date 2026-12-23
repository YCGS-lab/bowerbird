"""OGC API dispatcher: one URL scheme for every product, whoever renders it.

    /collections                                    OGC API Common
    /collections/{id}                               ...with its deployment, providers, times
    /collections/{id}/map?bbox&width&height&crs&f   OGC API Maps (mapquery.py: parameters; maps.py: images)
    /collections/{id}/map/tiles[/{tms}]             OGC API Tiles (tileset list / metadata: metadata.py)
    /collections/{id}/map/tiles/{tms}/{z}/{row}/{col}
    /xyz/{id}/{z}/{x}/{y}[.png|.jpg|.webp|.tif]     XYZ (512-pixel tiles)

{tms} is WebMercatorQuad512 (WebMercatorQuad for basemaps and Planet, whose tiles have 256 pixels).
Without a format, tiles come as their provider made them; a format asked for (`f`, extension, `Accept`)
is always the format sent.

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
fetches it there) or fetched and returned (proxy); maps are always returned. Tiler-rendered products
are only served by the deployment next to their data (YCGS_DEPLOYMENT): a
request elsewhere gets 421 with the right deployment, so data is always read
in its region and only rendered tiles travel.
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import os
import re
import time
from urllib.parse import parse_qsl, urlencode

import anyio
import httpx
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .. import limits as L
from .. import lookups
from . import imaging as I
from . import mapquery as Q
from . import maps as M
from . import products as P
from .metadata import router, tms_id

__all__ = ["OGCMiddleware", "router"]

logger = logging.getLogger(__name__)

TILE_RE = re.compile(
    r"^/(?:xyz/(?P<xid>[\w-]+)/(?P<xz>\d+)/(?P<xx>\d+)/(?P<xy>\d+)(?:\.(?P<xfmt>png|webp|jpe?g|tiff?))?"
    r"|collections/(?P<tid>[\w-]+)/map/tiles/(?P<tms>\w+)/(?P<tz>\d+)/(?P<trow>\d+)/(?P<tcol>\d+))$"
)
MAP_RE = re.compile(r"^/collections/(?P<id>[\w-]+)/map$")
TIMES_RE = re.compile(r"^/collections/(?P<id>[\w-]+)/times$")
CACHE_OK = "public, max-age=86400, s-maxage=31536000"
CACHE_EMPTY = "public, max-age=86400"
CACHE_OPEN = "public, max-age=3600"  # an open time interval: its end moves
EXPOSE_HEADERS = ["x-ycgs-provider", "x-ycgs-datetime", "content-crs", "content-bbox", "content-datetime",
                  "content-profile", "content-disposition", "link", "etag"]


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
            width: int = P.TILE, height: int = P.TILE, fmt: str | None = "png", epsg: int = 3857) -> P.Target | None:
    """What renders this tile or map; None when it is outside the product's coverage. `bbox` is x first, in
    `epsg` (3857; maps of the tiler also 4326, of Esri any of the product's). `fmt` None: the provider's own choice."""
    p = P.get(pid)
    provider = query.get("provider") or p.default_provider
    if provider not in p.providers:
        raise P.ProductError(400, f"{pid}: provider must be one of {', '.join(p.providers)}")
    per = P.period(p, query.get("datetime"))
    opts = P.Options.from_query(query)
    cfg = P.variant(p, p.providers[provider], per)
    if kind == "tile":
        bbox = P.tile_bbox(z, x, y)
    if not P.intersects(p, bbox, epsg):
        return None
    if provider == "tiler":
        check_deployment(p)
        where = f"{z}/{x}/{y}" if kind == "tile" else f"{P.coords(bbox, epsg)}/{width}x{height}"
        return P.tiler_target(p, cfg, per, kind, where, fmt, opts, epsg)
    if provider == "xyz":
        if kind != "tile":
            raise P.ProductError(501, f"{pid}: maps are not available from a tile service; use tiles")
        return P.xyz_target(p, cfg, per, z, x, y, opts)
    if provider == "esri":
        return P.esri_target(cfg, bbox, width, height, fmt, epsg)
    if provider == "gibs":
        return P.gibs_target(cfg, per, bbox, width, height)
    if provider == "pc":
        if kind != "tile":
            raise P.ProductError(500, f"{pid}: Planetary Computer has only tiles")  # maps.py joins them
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


def check_map_limits(p: P.Product, req: Q.MapRequest, query: dict[str, str]) -> None:
    """A rendered product's map may be no coarser than its tiles a zoom below min_zoom: the cost of a
    render follows the area read, not the pixels returned (a whole-world NISAR map reads every granule)."""
    if not _renders_here(p, query):
        return
    coarsest = Q.coarsest(p)
    across, down = req.resolution
    if across > coarsest * 1.0001 or down > coarsest * 2:
        raise L.LimitError(f"{p.id}: zoom in; maps are served at {coarsest:.0f} m per pixel or finer "
                           f"(this one: {max(across, down):.0f})")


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
    if status != 204:
        headers = {**headers, "content-length": str(len(body))}
    await send({"type": "http.response.start", "status": status,
                "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()]})
    await send({"type": "http.response.body", "body": body})


async def _error(send: Send, status: int, detail: str, retry_after: str | None = None) -> None:
    headers = {"content-type": "application/json", "cache-control": "no-store"}
    if retry_after:
        headers["retry-after"] = retry_after
    await _respond(send, status, headers, json.dumps({"detail": detail}).encode())


# region formats
FORMATS = {"png": "png", "jpg": "jpg", "jpeg": "jpg", "webp": "webp", "tif": "tif", "tiff": "tif",
           "geotiff": "tif", "cog": "cog"}
MEDIA = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/tiff": "tif"}


def parse_format(value: str) -> str:
    """`f`: a short name (png, jpg, webp, tif, cog) or a media type."""
    v = value.strip().lower()
    if v in FORMATS:
        return FORMATS[v]
    if fmt := MEDIA.get(v.split(";")[0].strip()):
        return "cog" if fmt == "tif" and "cloud-optimized" in v else fmt
    raise P.ProductError(400, "f must be one of png, jpg, webp, tif, cog")


def negotiate(accept: str, accept_profile: str = "") -> str | None:
    """The format an `Accept` header asks for by name, or None where anything will do (browsers, */*).
    CloudFront does the same before its cache, which has no `Accept` (terraform/tiler/cloudfront.tf)."""
    accept = accept.lower()
    if not accept.strip() or any(t in accept for t in ("text/html", "image/avif", "image/apng")):
        return None  # a browser, opening the address or drawing an <img>
    best, any_q = (0.0, None), 0.0
    for item in accept.split(","):
        media, *params = (v.strip() for v in item.split(";"))
        q = next((v[2:] for v in params if v.startswith("q=")), "1")
        try:
            weight = float(q)
        except ValueError:
            weight = 0.0
        if media in ("*/*", "image/*"):
            any_q = max(any_q, weight)
        elif media in MEDIA and weight > best[0]:
            fmt = MEDIA[media]
            best = (weight, "cog" if fmt == "tif" and "cloud-optimized" in item + accept_profile.lower() else fmt)
    if best[1] and best[0] >= any_q:
        return best[1]
    if any_q > 0:
        return None
    raise P.ProductError(406, "Accept: this resource is image/png, image/jpeg, image/webp or image/tiff")


def content_headers(fmt: str, pid: str, body: bytes) -> dict[str, str]:
    headers = {"content-type": I.MEDIA_TYPES[fmt], "vary": "Accept, Accept-Profile"}
    if fmt in ("tif", "cog"):
        # A stable identity, so readers may take a file in pieces; a name, for browsers that save it.
        headers |= {"etag": f'"{hashlib.sha256(body).hexdigest()[:32]}"',
                    "content-disposition": f'inline; filename="{pid}.tif"'}
    if fmt == "cog":
        headers |= {"content-profile": f"<{I.COG_PROFILE}>", "link": f'<{I.COG_PROFILE}>; rel="profile"'}
    return headers


# endregion formats


class OGCMiddleware:
    """Serves /xyz/... and /collections/{id}/map[/tiles/...] by provider (see the module docstring).

    Sits outside PresetMiddleware: tiler-rendered requests are rewritten to
    preset paths and passed on, so they take exactly the dev tiler's path.
    `hybrid` (optional) is tried first (static PMTiles, see hybrid.py)."""

    def __init__(self, app: ASGIApp, hybrid=None):
        self.app, self.hybrid = app, hybrid

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope["path"] if scope["type"] == "http" else ""
        t, m, tt = TILE_RE.match(path), MAP_RE.match(path), TIMES_RE.match(path)
        if not (t or m or tt):
            await self.app(scope, receive, send)
            return
        pairs = parse_qsl(scope.get("query_string", b"").decode("latin-1"), keep_blank_values=True)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        try:
            if tt:
                await self._tiler(scope, receive, send, times_target(tt["id"], dict(pairs)))
            elif t:
                await self._tile(scope, receive, send, t, pairs, headers)
            else:
                await self._map(scope, receive, send, m["id"], pairs, headers)
        except L.LimitError as e:
            if e.status == 404:  # outside a rendered product's zooms: as an empty tile, cacheable
                await _respond(send, 404, {"content-type": "application/json", "cache-control": CACHE_EMPTY},
                               json.dumps({"detail": e.detail}).encode())
            else:
                await _error(send, e.status, e.detail)
        except P.ProductError as e:
            await _error(send, e.status, e.detail)
        except M.UpstreamError as e:
            await _error(send, e.status, e.detail, retry_after=e.retry_after)
        except I.ImageError as e:
            await _error(send, 502, f"the provider's {e}")
        except httpx.HTTPError as e:
            await _error(send, 502, f"upstream search failed: {e}")

    # region request
    @staticmethod
    def _query(p: P.Product, pairs: list[tuple[str, str]], subset: dict) -> tuple[dict[str, str], bool]:
        """The query with its time as one step or window (`datetime`, or `subset=time(...)`), and whether
        that time was open-ended."""
        query = {k: v for k, v in pairs if k != "subset"}
        if when := Q.subset_datetime(subset):
            if query.get("datetime"):
                raise P.ProductError(400, "give the time once: datetime or subset=time(...)")
            query["datetime"] = when
        asked = query.pop("datetime", None)
        if value := P.open_datetime(p, asked):
            query["datetime"] = value
        ends = [v.strip() for v in (asked or "").split("/")]
        return query, len(ends) == 2 and any(v in ("", "..") for v in ends)

    def _renderer(self, scope: Scope, receive: Receive, p: P.Product, query: dict[str, str]) -> M.Renderer:
        async def find(kind: str, z=None, x=None, y=None, bbox=None, width=P.TILE, height=P.TILE, fmt=None,
                       epsg=3857) -> P.Target | None:
            return await anyio.to_thread.run_sync(
                lambda: resolve(p.id, kind, z, x, y, query, bbox=bbox, width=width, height=height, fmt=fmt, epsg=epsg))

        async def fetch(target: P.Target) -> M.Fetched:
            if target.path is not None:
                return await self._tiler_image(scope, receive, target)
            return await M.fetch_url(client(), target)

        async def prebuilt(z: int, x: int, y: int):
            return await self.hybrid.tile(p.id, z, x, y, query)

        static = prebuilt if self.hybrid is not None and hybrid_applies(p.id, query) else None
        cfg = p.providers.get("pc")
        originals = M.Originals(lambda lonlat: P.pc_items_body(cfg, P.period(p, query.get("datetime")), lonlat),
                                functools.partial(P.pc_originals, p, cfg)) if cfg else None
        return M.Renderer(p, query, find, fetch, client(), static, scope.get("ycgs_host"), originals)

    # endregion request

    # region map
    async def _map(self, scope: Scope, receive: Receive, send: Send, pid: str, pairs, headers: dict) -> None:
        p = P.get(pid)
        Q.check_known(pairs, Q.MAP_PARAMS)
        subset = Q.parse_subset([v for k, v in pairs if k == "subset"])
        query, is_open = self._query(p, pairs, subset)
        fmt = parse_format(query["f"]) if query.get("f") else (
            negotiate(headers.get("accept", ""), headers.get("accept-profile", "")) or "png")
        provider = query.get("provider") or p.default_provider
        if provider == "xyz":
            raise P.ProductError(501, f"{pid}: maps are not available from a tile service; use tiles")
        if provider not in p.providers:
            raise P.ProductError(400, f"{pid}: provider must be one of {', '.join(p.providers)}")
        upstream_mode(query)  # checked, but maps are never a redirect
        req, bg, tiff = Q.parse_map(p, query, subset), Q.parse_background(query), Q.parse_tiff(query, fmt)
        check_map_limits(p, req, query)
        per = P.period(p, query.get("datetime"))
        if provider == "tiler":
            check_deployment(p)
        out = await self._renderer(scope, receive, p, query).map(req, fmt, bg, tiff)
        await self._send_map(send, p, req, fmt, out, per, is_open)

    @staticmethod
    async def _send_map(send: Send, p: P.Product, req: Q.MapRequest, fmt: str, out: M.Rendered,
                        per: P.Period | None, is_open: bool) -> None:
        M.check_response_size(out.body, fmt)
        cache = CACHE_OPEN if is_open else CACHE_EMPTY if out.empty else out.headers.get("cache-control", CACHE_OK)
        headers = {**out.headers, **content_headers(fmt, p.id, out.body), "cache-control": cache,
                   "content-crs": f"<{req.crs.uri}>", "content-bbox": req.content_bbox, "x-ycgs-provider": out.provider}
        if when := P.content_datetime(p, per):
            headers["content-datetime"] = when
        await _respond(send, 200, headers, out.body)

    # endregion map

    # region tile
    async def _tile(self, scope: Scope, receive: Receive, send: Send, t: re.Match, pairs, headers: dict) -> None:
        pid, ogc = t["xid"] or t["tid"], t["tid"] is not None
        z, x, y = int(t["xz"] or t["tz"]), int(t["xx"] or t["tcol"]), int(t["xy"] or t["trow"])
        p, subset = P.get(pid), {}
        if ogc:
            if t["tms"] != tms_id(p):
                raise P.ProductError(404, f"{pid} has no tiles in {t['tms']}; use /collections/{pid}/map/tiles/{tms_id(p)}")
            Q.check_known(pairs, Q.TILE_PARAMS)
            subset = Q.parse_subset([v for k, v in pairs if k == "subset"])
            if any(k != "time" for k in subset):
                raise P.ProductError(400, "subset: a tile's area is fixed; only time can be a subset")
            query, is_open = self._query(p, pairs, subset)
        else:
            query, is_open = dict(pairs), False
        asked = t["xfmt"] or query.get("f")
        fmt = parse_format(asked) if asked else (
            negotiate(headers.get("accept", ""), headers.get("accept-profile", "")) if ogc else None)
        L.check_tile(z, x, y)  # before the bbox: an absurd z is a very large number
        bbox, size = P.tile_bbox(z, x, y), (p.tile_size, p.tile_size)
        bg, tiff = Q.Background(), Q.parse_tiff(query, fmt or "png")
        if ogc:
            bg, size = Q.parse_background(query), Q.tile_size(query, bbox, p.tile_size)
        check_tile_limits(pid, z, x, y, query)

        if (query.get("provider") or p.default_provider) == "xyz":
            await self._redirect_only(send, p, z, x, y, query, fmt, plain=not bg.given and size[0] == p.tile_size,
                                      ogc=ogc)
            return
        req = Q.MapRequest(Q.EPSG3857, bbox, *size)
        renderer = self._renderer(scope, receive, p, query)
        if size != (P.TILE, P.TILE):  # another size: a map of the tile's area
            check_map_limits(p, req, query)
            fmt = fmt or "png"
            out = await renderer.map(req, fmt, bg, tiff)
            await self._send_map(send, p, req, fmt, out, P.period(p, query.get("datetime")), is_open)
            return

        cache = CACHE_OPEN if is_open else CACHE_OK
        found = await renderer.hybrid(z, x, y) if renderer.hybrid else None
        if found is not None:
            got = M.Fetched(found[0], found[1], "pmtiles")
        else:
            target = await renderer.resolve("tile", z=z, x=x, y=y, fmt=fmt)
            as_is = P.direct(target.provider, fmt) and not bg.given if target else False
            if target is None:
                got = M.Fetched(None)  # outside coverage
            elif as_is and target.path is not None:
                await self._tiler(scope, receive, send, target)
                return
            elif as_is and (target.upstream or upstream_mode(query)) == "redirect":
                await _respond(send, 302, {"location": target.url, "cache-control": cache,
                                           "x-ycgs-provider": target.provider})
                return
            else:
                got = await renderer.fetch(target)
        if got.body is None and not bg.given:  # an empty tile, cacheable
            await _respond(send, 204, {"cache-control": CACHE_EMPTY, "x-ycgs-provider": got.provider})
            return
        fmt = fmt or (I.sniff(got.body) if got.body and not bg.given else "png")
        if fmt is None:  # an image, but none we know: as it came
            await _respond(send, 200, {"content-type": got.content_type, "cache-control": cache,
                                       "x-ycgs-provider": got.provider}, got.body)
            return
        # Bytes in the format asked for are passed on unread; a JPEG that a provider chose to send has no gaps.
        if got.body is not None and I.sniff(got.body) == fmt and (fmt == "jpg" or not bg.given):
            body = got.body
        else:
            part = M.Part((0, 0, *size), bbox)
            body, _ = await anyio.to_thread.run_sync(lambda: M.compose(req, [part], [(got, None)], fmt, bg, tiff))
        M.check_response_size(body, fmt)
        await _respond(send, 200, {**got.headers, **content_headers(fmt, pid, body), "x-ycgs-provider": got.provider,
                                   "cache-control": CACHE_EMPTY if got.body is None else cache}, body)

    @staticmethod
    async def _redirect_only(send: Send, p: P.Product, z: int, x: int, y: int, query: dict[str, str],
                             fmt: str | None, plain: bool, ogc: bool) -> None:
        """Basemaps and Planet: the browser fetches the tile where it is, so nothing here can change it."""
        target = await anyio.to_thread.run_sync(lambda: resolve(p.id, "tile", z, x, y, query, fmt=None))
        own = p.providers["xyz"].get("format", "png")
        # /xyz/{id}/{z}/{x}/{y}.png was the only address of a basemap tile, whatever its format: it stays
        if not plain or (fmt and fmt != own and (ogc or fmt != "png")):
            raise P.ProductError(400, f"{p.id}: these tiles come from another service, only as {own} and as they are")
        if target is None:
            await _respond(send, 204, {"cache-control": CACHE_EMPTY, "x-ycgs-provider": "none"})
            return
        await _respond(send, 302, {"location": target.url, "cache-control": CACHE_OK, "x-ycgs-provider": target.provider})

    # endregion tile

    # region tiler
    @staticmethod
    def _tiler_scope(scope: Scope, target: P.Target) -> dict:
        return {**scope, "path": target.path, "raw_path": target.path.encode(),
                "query_string": urlencode(target.params).encode()}

    async def _tiler(self, scope: Scope, receive: Receive, send: Send, target: P.Target) -> None:
        """The tiler's own response, passed on as it comes."""
        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["x-ycgs-provider"] = "tiler"
            await send(message)

        await self.app(self._tiler_scope(scope, target), receive, send_wrapper)

    async def _tiler_image(self, scope: Scope, receive: Receive, target: P.Target) -> M.Fetched:
        """An image of the tiler, to work on."""
        start: dict = {}
        chunks: list[bytes] = []

        async def collect(message: Message) -> None:
            if message["type"] == "http.response.start":
                start.update(message)
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))

        await self.app(self._tiler_scope(scope, target), receive, collect)
        body, status = b"".join(chunks), start.get("status", 502)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in start.get("headers", [])}
        if status == 204:
            return M.Fetched(None, provider="tiler")
        if status != 200:
            try:
                detail = str(json.loads(body)["detail"])
            except (ValueError, KeyError, TypeError):
                detail = f"tiler: HTTP {status}"
            raise M.UpstreamError(status, detail, headers.get("retry-after"))
        keep = {k: v for k, v in headers.items() if k == "cache-control" or k.startswith("x-ycgs-")}
        return M.Fetched(body, headers.get("content-type", "image/png"), "tiler", keep)

    # endregion tiler


# endregion middleware
