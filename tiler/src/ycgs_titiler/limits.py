"""Request limits of the public API (CORS "*": any site or script may call it).

Every request costs Lambda time on a cache miss, and a few kinds of request
cost far more than a tile of the website: a window median over years of
scenes, a tile at a low zoom that covers hundreds of granules, a very large
image, or nonsense indices that CloudFront can never serve from cache. These
limits keep each request to roughly what the website itself asks for; the
reserved concurrency of each Lambda bounds the total cost besides.

Each limit is an environment variable (Terraform: `tiler_limits` in
terraform/complete), so it can be raised or lowered without code changes:

    YCGS_LIMIT_MAX_ZOOM         24    highest tile zoom (any tile matrix)
    YCGS_LIMIT_ZOOM_BELOW       1     zooms below a rendered product's min zoom still served
    YCGS_LIMIT_ZOOM_ABOVE       2     zooms above its max zoom still served
    YCGS_LIMIT_MAX_PIXELS       2048  width / height of an image (tile size x scale, maps, bbox, preview)
    YCGS_LIMIT_MAX_WINDOW_DAYS  366   longest `datetime` interval (the website's longest window: Landsat)
    YCGS_LIMIT_MAX_ITEMS        100   granules read per tile or image (`items_limit`; titiler-cmr's default)
    YCGS_LIMIT_EARLIEST         1900-01-01  earliest date accepted (CT orthoimagery: 1934)

Products and presets may be stricter: an OGC product's `window.max_days`
(products.yaml), a preset's `max_window_days` (datasets.yaml), and their
zoom ranges.

`RequestLimitsMiddleware` applies them to the tiler's own endpoints
(/datasets, /cmr, /xarray, /cog); the OGC dispatcher (ogc/router.py,
ogc/products.py) applies them to /xyz and /collections. Plain Python (no
pydantic): the router Lambda imports this module too.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
from dataclasses import dataclass
from urllib.parse import parse_qsl

from starlette.types import ASGIApp, Receive, Scope, Send

UTC = dt.UTC


class LimitError(Exception):
    def __init__(self, detail: str, status: int = 400):
        super().__init__(detail)
        self.status, self.detail = status, detail


# region settings
@dataclass(frozen=True)
class Limits:
    max_zoom: int = 24
    zoom_below: int = 1
    zoom_above: int = 2
    max_pixels: int = 2048
    max_window_days: float = 366
    max_items: int = 100
    earliest: str = "1900-01-01"  # CT orthoimagery goes back to 1934


def limits() -> Limits:
    """The limits, from YCGS_LIMIT_* (read on every call: cheap, and tests may change them)."""
    out = {}
    for name, default in Limits.__dataclass_fields__.items():
        raw = os.environ.get(f"YCGS_LIMIT_{name.upper()}")
        if raw is not None and raw != "":
            out[name] = type(default.default)(raw) if not isinstance(default.default, str) else raw
    return Limits(**out)


# endregion settings


# region checks
def check_tile(z: int, x: int | None = None, y: int | None = None, web_mercator: bool = True) -> None:
    lim = limits()
    if not 0 <= z <= lim.max_zoom:
        raise LimitError(f"zoom must be 0..{lim.max_zoom}")
    if web_mercator and x is not None and y is not None and not (0 <= x < 2**z and 0 <= y < 2**z):
        raise LimitError(f"x and y must be 0..{2**z - 1} at zoom {z}")


def zoom_in_range(z: int, minzoom: int, maxzoom: int) -> bool:
    """Whether a rendered product serves zoom z: a level below its min zoom (more granules per tile
    with every level down) to two above its max (no new information above it)."""
    lim = limits()
    return minzoom - lim.zoom_below <= z <= maxzoom + lim.zoom_above


def check_pixels(*sizes: float | None, what: str = "width and height") -> None:
    lim = limits()
    for v in sizes:
        if v is not None and not 0 < v <= lim.max_pixels:
            raise LimitError(f"{what} must be 1..{lim.max_pixels} pixels")


def check_items(n: int | None) -> None:
    lim = limits()
    if n is not None and not 0 < n <= lim.max_items:
        raise LimitError(f"items_limit must be 1..{lim.max_items}")


def parse_time(value: str) -> dt.datetime:
    v = value.strip().replace("Z", "+00:00")
    for fmt, n in (("%Y", 4), ("%Y-%m", 7), ("%Y-%m-%d", 10)):
        if len(v) == n:
            return dt.datetime.strptime(v, fmt).replace(tzinfo=UTC)
    t = dt.datetime.fromisoformat(v)
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def check_date(t: dt.datetime, latest: dt.datetime | None = None) -> None:
    """A date between YCGS_LIMIT_EARLIEST and `latest` (default: a year and a day from now)."""
    lim = limits()
    earliest = parse_time(lim.earliest)
    latest = latest or dt.datetime.now(UTC) + dt.timedelta(days=367)
    if not earliest <= t <= latest:
        raise LimitError(f"dates must be between {earliest:%Y-%m-%d} and {latest:%Y-%m-%d}")


def check_interval(start: dt.datetime, end: dt.datetime, max_days: float | None = None) -> None:
    """start < end, both in range, and at most max_days apart (default and ceiling: YCGS_LIMIT_MAX_WINDOW_DAYS)."""
    lim = limits()
    days = lim.max_window_days if max_days is None else min(max_days, lim.max_window_days)
    check_date(start)
    check_date(end)
    if not start < end:
        raise LimitError("a datetime interval must start before it ends")
    if (end - start).total_seconds() > days * 86400 + 1:
        raise LimitError(f"a datetime interval may be at most {days:g} days long")


def check_datetime_value(value: str, max_days: float | None = None) -> None:
    """A `datetime` (or titiler-cmr `temporal`) value: an instant, or a closed interval a/b (or a,b)."""
    sep = "/" if "/" in value else ("," if "," in value else None)
    try:
        if sep is None:
            check_date(parse_time(value))
            return
        a, b = value.split(sep, 1)
        if a.strip() in ("", "..") or b.strip() in ("", ".."):
            raise LimitError("open-ended datetime intervals are not accepted; give a start and an end")
        check_interval(parse_time(a), parse_time(b), max_days)
    except ValueError:
        raise LimitError(f"bad datetime {value!r}") from None


# endregion checks


# region raw-middleware
RAW_PREFIXES = ("/datasets/", "/cmr/", "/xarray/", "/cog/")
# .../tiles/{tms}/{z}/{x}/{y}[@{scale}x][.{fmt}] (titiler) or .../tiles/{z}/{x}/{y} (no tms)
TILE_RE = re.compile(r"/tiles/(?:(?P<tms>[A-Za-z][\w-]*)/)?(?P<z>\d+)/(?P<x>\d+)/(?P<y>\d+)(?:@(?P<scale>\d+)x)?")
# .../bbox/{minx},{miny},{maxx},{maxy}/{w}x{h}[.{fmt}]
SIZE_RE = re.compile(r"/(?P<w>\d+)x(?P<h>\d+)(?:\.\w+)?$")
PRESET_RE = re.compile(r"^/datasets/(?P<id>[^/]+)/(?P<render>[^/]+)/")
TIME_PARAMS = ("datetime", "datetime2", "temporal")
SIZE_PARAMS = ("max_size", "width", "height")


def _preset(ds_id: str, render: str):
    """(dataset, render) of a preset, or None (unknown: PresetMiddleware answers 404 itself)."""
    from .presets import catalog  # tiler only (the router Lambda has no presets)

    ds = catalog().datasets.get(ds_id)
    return (ds, ds.renders.get(render)) if ds else None


def check_raw(path: str, query: list[tuple[str, str]]) -> None:
    """The limits for a request to /datasets, /cmr, /xarray or /cog (raises LimitError)."""
    q: dict[str, list[str]] = {}
    for k, v in query:
        q.setdefault(k, []).append(v)
    preset = None
    if m := PRESET_RE.match(path):
        preset = _preset(m["id"], m["render"])

    if t := TILE_RE.search(path):
        z, x, y = int(t["z"]), int(t["x"]), int(t["y"])
        check_tile(z, x, y, web_mercator=t["tms"] in (None, "WebMercatorQuad"))
        try:
            size = int((q.get("tilesize") or ["256"])[0] or 256) * int(t["scale"] or 1)
        except ValueError:
            raise LimitError("tilesize must be an integer") from None
        check_pixels(size, what="tilesize x scale")
        if preset and preset[1] is not None:
            ds, render = preset
            maxzoom = render.maxzoom if render.maxzoom is not None else ds.maxzoom
            if not zoom_in_range(z, ds.minzoom, maxzoom):
                lim = limits()
                raise LimitError(f"{m['id']} is served at zooms {max(ds.minzoom - lim.zoom_below, 0)}.."
                                 f"{maxzoom + lim.zoom_above}", status=404)
    if s := SIZE_RE.search(path):
        check_pixels(int(s["w"]), int(s["h"]))
    if preset and preset[1] is not None and "/bbox/" in path:
        # An image's cost follows the area read: no coarser than the preset's tiles a zoom below minzoom.
        from .router import request_zoom

        z = request_zoom(path[m.end():], q)
        lim = limits()
        if z is not None and z < preset[0].minzoom - lim.zoom_below - 1e-6:
            raise LimitError(f"{m['id']}: zoom in; images are served from zoom "
                             f"{max(preset[0].minzoom - lim.zoom_below, 0)} (this one: {z:.1f})")
    for k in SIZE_PARAMS:
        for v in q.get(k, []):
            try:
                check_pixels(float(v), what=k)
            except ValueError:
                raise LimitError(f"{k} must be a number") from None

    max_days = getattr(preset[0], "max_window_days", None) if preset else None
    for k in TIME_PARAMS:
        for v in q.get(k, []):
            check_datetime_value(v, max_days)
    for v in q.get("items_limit", []):
        try:
            check_items(int(v))
        except ValueError:
            raise LimitError("items_limit must be an integer") from None
    # Reading every granule (window medians and means) needs a time range: without one, CMR's
    # whole archive over the tile is searched.
    full = any(v.lower() == "false" for k in ("exitwhenfull", "skipcovered") for v in q.get(k, []))
    if full and not any(q.get(k) for k in TIME_PARAMS):
        raise LimitError("exitwhenfull=false and skipcovered=false need a datetime interval")


class RequestLimitsMiddleware:
    """Rejects requests to the tiler's own endpoints beyond the limits (400, or 404 outside a preset's
    zooms, cached a day). Sits outside the OGC dispatcher, so the dispatcher's in-process rewrites
    (already within the stricter per-product limits) are not checked twice."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith(RAW_PREFIXES):
            await self.app(scope, receive, send)
            return
        query = parse_qsl(scope.get("query_string", b"").decode("latin-1"), keep_blank_values=True)
        try:
            check_raw(scope["path"], query)
        except LimitError as e:
            cache = "public, max-age=86400" if e.status == 404 else "no-store"
            body = json.dumps({"detail": e.detail}).encode()
            await send({"type": "http.response.start", "status": e.status,
                        "headers": [(b"content-type", b"application/json"), (b"cache-control", cache.encode())]})
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


# endregion raw-middleware
