"""Products of the OGC API dispatcher (products.yaml) and how each provider
renders them: the upstream URL for outside services (Planetary Computer,
Esri ImageServer, NASA GIBS), or the preset path of this tiler."""

from __future__ import annotations

import datetime as dt
import functools
import json
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import yaml

from .. import limits as L
from . import projections as J

PRODUCTS_FILE = Path(os.environ.get("YCGS_PRODUCTS_FILE", Path(__file__).with_name("products.yaml")))
R = 20037508.342789244  # Web Mercator half-width (m)
TILE = 512
GEOGRAPHIC = (4326, 6318)  # EPSG codes of longitudes and latitudes: WGS 84, NAD83(2011)
UTC = dt.UTC


class ProductError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


@dataclass(frozen=True)
class Product:
    id: str
    raw: dict[str, Any]

    @property
    def title(self) -> str:
        return self.raw["title"]

    @property
    def dataset(self) -> str:
        return self.raw["dataset"]

    @property
    def deployment(self) -> str:
        return self.raw["deployment"]

    @property
    def min_zoom(self) -> int:
        return self.raw["min_zoom"]

    @property
    def max_zoom(self) -> int:
        return self.raw["max_zoom"]

    @property
    def bounds(self) -> list[float] | None:
        return self.raw.get("bounds")

    @property
    def nad83(self) -> list[int]:
        """EPSG codes of the NAD83 CRSs its maps also come in."""
        return self.raw.get("nad83") or []

    @property
    def position(self) -> str:
        """How its positions relate to WGS 84 and NAD83, where that matters."""
        return self.raw.get("position") or ""

    @property
    def time(self) -> dict[str, Any]:
        return self.raw.get("time") or {}

    @property
    def window(self) -> dict[str, Any] | None:
        """{max_days}: a time window (start/end interval) may be asked for, up to max_days long."""
        return self.raw.get("window")

    @property
    def tile_size(self) -> int:
        return self.raw.get("tile_size", TILE)

    @property
    def providers(self) -> dict[str, dict[str, Any]]:
        return self.raw["providers"]

    @property
    def default_provider(self) -> str:
        return next(iter(self.providers))


@functools.cache
def catalog() -> dict[str, Any]:
    return yaml.safe_load(PRODUCTS_FILE.read_text())


@functools.cache
def products() -> dict[str, Product]:
    return {k: Product(k, v) for k, v in catalog()["products"].items()}


def get(pid: str) -> Product:
    try:
        return products()[pid]
    except KeyError:
        raise ProductError(404, f"unknown collection {pid!r} (see /collections)") from None


# region time
def _parse(value: str) -> dt.datetime:
    v = value.strip().replace("Z", "+00:00")
    for fmt, n in (("%Y", 4), ("%Y-%m", 7), ("%Y-%m-%d", 10)):
        if len(v) == n:
            return dt.datetime.strptime(v, fmt).replace(tzinfo=UTC)
    t = dt.datetime.fromisoformat(v)
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def _add_step(t: dt.datetime, step: str) -> dt.datetime:
    if step == "year":
        return t.replace(year=t.year + 1)
    if step == "month":
        return t.replace(year=t.year + t.month // 12, month=t.month % 12 + 1)
    if step == "day":
        return t + dt.timedelta(days=1)
    if step == "hour":
        return t + dt.timedelta(hours=1)
    return t + dt.timedelta(minutes=1)  # "time": an instant


def _floor(t: dt.datetime, step: str) -> dt.datetime:
    if step == "year":
        return t.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    if step == "month":
        return t.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if step == "day":
        return t.replace(hour=0, minute=0, second=0, microsecond=0)
    if step == "hour":
        return t.replace(minute=0, second=0, microsecond=0)
    return t.replace(second=0, microsecond=0)


@dataclass(frozen=True)
class Period:
    start: dt.datetime
    end: dt.datetime  # exclusive

    @property
    def key(self) -> str:
        return f"{iso(self.start)}/{iso(self.end)}"


def iso(t: dt.datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def period(p: Product, value: str | None) -> Period | None:
    """The time step a request asks for (OGC `datetime`), or the product's default.

    An interval a/b is accepted when it is exactly one time step, or for products with a `window`
    (window medians and means), up to `window.max_days` (limits.py: start before end, dates in range).
    """
    step = p.time.get("step")
    if step is None:
        return None
    value = value or p.time.get("default")
    if not value:
        raise ProductError(400, f"{p.id} needs a datetime")
    try:
        if "/" in value:
            a, b = (_parse(v) for v in value.split("/", 1))
            if not (a == _floor(a, step) and b == _add_step(a, step)):
                if not p.window:
                    raise ProductError(400, f"{p.id} takes one time step ({step}), not an interval")
                L.check_interval(a, b, p.window["max_days"])
            return Period(a, b)
        start = _floor(_parse(value), step)
        L.check_date(start, latest=_add_step(_floor(dt.datetime.now(UTC), step), step))
        return Period(start, _add_step(start, step))
    except L.LimitError as e:
        raise ProductError(400, f"{p.id}: {e.detail}") from None
    except ValueError as e:
        raise ProductError(400, f"bad datetime {value!r}: {e}") from None


def open_datetime(p: Product, value: str | None) -> str | None:
    """An OGC `datetime` value as one `period` takes: open intervals (`2024-01-01/..`), and intervals of
    products that show one time step at a time.

    Products with a `window`: an open side reaches as far as a window may (the present, for an open end).
    Others: the default time step where the interval has it, else the interval's step nearest to it.
    Dates with no data because they are out of range are a 404 (OGC API - Maps, /req/datetime)."""
    step = p.time.get("step")
    if step is None or not value:
        return None if step is None else value
    now = dt.datetime.now(UTC)
    try:
        if "/" not in value:
            t = _parse(value)
            if not L.parse_time(L.limits().earliest) <= t <= _add_step(_floor(now, step), step):
                raise ProductError(404, f"{p.id}: no data for {value}")
            return value
        a, b = (None if v.strip() in ("", "..") else _parse(v) for v in value.split("/", 1))
        if a and b and a > b:
            raise ProductError(400, f"{p.id}: a datetime interval must start before it ends")
        if a and a > _add_step(_floor(now, step), step) or b and b < L.parse_time(L.limits().earliest):
            raise ProductError(404, f"{p.id}: no data for {value}")
        if a and a == b:
            return iso(a)
        if p.window:
            if a and b:
                return value
            longest = dt.timedelta(days=min(p.window["max_days"], L.limits().max_window_days))
            b = b or _add_step(_floor(now, "day"), "day")
            a = max(a, b - longest) if a else b - longest
            return Period(a, b).key
        if a and b and a == _floor(a, step) and b == _add_step(a, step):
            return value
        if p.time.get("default") is None:
            raise ProductError(400, f"{p.id} takes one time step ({step}), not an interval")
        t = _floor(_parse(p.time["default"]), step)
        if b and t >= b:
            t = _floor(b - dt.timedelta(microseconds=1), step)
        if a and _add_step(t, step) <= a:
            t = _floor(a, step)
        return Period(t, _add_step(t, step)).key
    except ValueError as e:
        raise ProductError(400, f"bad datetime {value!r}: {e}") from None


def content_datetime(p: Product, per: Period | None) -> str | None:
    """The time a map shows, for `Content-Datetime`: a time step at its own precision, or start/end."""
    if per is None:
        return None
    step = p.time["step"]
    if per.end == _add_step(per.start, step) and per.start == _floor(per.start, step):
        return per.start.strftime({"year": "%Y", "month": "%Y-%m", "day": "%Y-%m-%d"}.get(step, "%Y-%m-%dT%H:%M:%SZ"))
    return per.key


# endregion time


# region geometry
def tile_bbox(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    span = 2 * R / 2**z
    return -R + x * span, R - (y + 1) * span, -R + (x + 1) * span, R - y * span


def lonlat_to_3857(lon: float, lat: float) -> tuple[float, float]:
    lat = max(min(lat, 85.0511287798), -85.0511287798)
    return lon * R / 180, math.log(math.tan(math.pi / 4 + math.radians(lat) / 2)) * R / math.pi


def intersects(p: Product, bbox: tuple[float, float, float, float], epsg: int = 3857) -> bool:
    if not p.bounds:
        return True
    w, s, e, n = p.bounds
    if epsg in J.PROJECTIONS:
        bbox = J.to_lonlat(epsg, bbox)
    if epsg == 3857:
        (w, s), (e, n) = lonlat_to_3857(w, s), lonlat_to_3857(e, n)
    return not (bbox[2] <= w or bbox[0] >= e or bbox[3] <= s or bbox[1] >= n)


def coords(bbox, epsg: int = 3857) -> str:
    """minx,miny,maxx,maxy for a provider: to a millimeter or better, in the CRS's units."""
    return ",".join(f"{v:.{9 if epsg in GEOGRAPHIC else 3 if epsg == 3857 else 4}f}" for v in bbox)


# endregion geometry


# region providers
@dataclass(frozen=True)
class Target:
    """Where a tile or map comes from: an outside URL, or a path of this app."""

    provider: str
    url: str | None = None  # outside service
    path: str | None = None  # this app (tiler presets)
    params: tuple[tuple[str, str], ...] = ()
    upstream: str | None = None  # redirect | proxy, when the provider fixes it


PIXEL_SELECTIONS = ("first", "median", "mean")


@dataclass(frozen=True)
class Options:
    """Request options besides the time: how a window's scenes are combined (`pixel_selection`), the
    maximum cloud cover of the scenes (`max_cloud_cover`, products whose provider filters on it) and the
    user's key for providers that need one (`api_key`)."""

    pixel_selection: str | None = None
    max_cloud_cover: float | None = None
    api_key: str | None = None

    @classmethod
    def from_query(cls, query: dict[str, str]) -> Options:
        px = query.get("pixel_selection") or None
        if px is not None and px not in PIXEL_SELECTIONS:
            raise ProductError(400, f"pixel_selection must be one of {', '.join(PIXEL_SELECTIONS)}")
        cc = query.get("max_cloud_cover") or None
        try:
            cc = float(cc) if cc is not None else None
        except ValueError:
            raise ProductError(400, "max_cloud_cover must be a number") from None
        if cc is not None and not 0 <= cc <= 100:
            raise ProductError(400, "max_cloud_cover must be 0..100")
        return cls(px, cc, query.get("api_key") or None)


NO_OPTIONS = Options()


def variant(p: Product, cfg: dict, per: Period | None) -> dict:
    """A provider's settings for the requested time step: `variants` keyed by year (one service per
    survey, e.g. Connecticut orthoimagery) override the provider's own."""
    variants = cfg.get("variants")
    if not variants:
        return cfg
    key = str(per.start.year) if per is not None else str(p.time.get("default"))
    if key not in variants:
        raise ProductError(404, f"{p.id}: no data for {key} (one of {', '.join(variants)})")
    return {**{k: v for k, v in cfg.items() if k != "variants"}, **variants[key]}


def _qs(params: dict[str, Any]) -> list[tuple[str, str]]:
    out = []
    for k, v in params.items():
        for item in v if isinstance(v, list) else [v]:
            out.append((k, str(item)))
    return out


def tiler_datetime(p: Product, per: Period | None) -> str | None:
    if per is None:
        return None
    if p.time.get("tiler") == "interval":
        return f"{iso(per.start)}/{iso(per.end - dt.timedelta(seconds=1))}"
    return iso(per.start)


def _combine_all(params: dict, pixel_selection: str | None) -> None:
    """A window's median or mean needs every image: the mosaic must not stop once the tile is
    covered (titiler's default), as Bowerbird's browser requested before the single API."""
    if pixel_selection and pixel_selection != "first":
        params.update(exitwhenfull="false", skipcovered="false")


# What each provider can send as asked, byte for byte (`fmt`: png, jpg, webp, tif, cog, or None for its own
# choice). Any other format is made here from PNG (ogc/imaging.py), so nothing is compressed twice. JPEG
# has no transparency, and providers fill gaps with black: only ArcGIS can tell (`jpgpng`: JPEG if the
# image has no gaps, else PNG).
def direct(provider: str, fmt: str | None) -> bool:
    return fmt is None or fmt in {"tiler": ("png", "webp"), "pc": ("png", "webp"), "esri": ("png",),
                                  "gibs": ("png",)}.get(provider, ())


def tiler_target(p: Product, cfg: dict, per: Period | None, kind: str, where: str, fmt: str | None,
                 opts: Options = NO_OPTIONS, epsg: int = 3857) -> Target:
    ext = fmt if fmt in ("png", "webp") else "png"
    base = f"/datasets/{cfg['preset']}/{cfg['render']}"
    params: dict[str, Any] = dict(cfg.get("params") or {})
    if opts.pixel_selection and cfg.get("pixel_selection"):
        params["pixel_selection"] = opts.pixel_selection
        _combine_all(params, opts.pixel_selection)
    if (t := tiler_datetime(p, per)) is not None:
        params["datetime"] = t
    if kind == "tile":
        params["tilesize"] = str(TILE)
        path = f"{base}/tiles/WebMercatorQuad/{where}.{ext}"
    else:  # map: where = "minx,miny,maxx,maxy/WxH"
        params.update(coord_crs=f"EPSG:{epsg}", dst_crs=f"EPSG:{epsg}")
        path = f"{base}/bbox/{where}.{ext}"
    return Target("tiler", path=path, params=tuple(_qs(params)))


def esri_target(cfg: dict, bbox, width: int, height: int, fmt: str | None, epsg: int = 3857) -> Target:
    params: dict[str, Any] = {
        "bbox": coords(bbox, epsg),
        "bboxSR": str(epsg),
        "imageSR": str(epsg),
        "size": f"{width},{height}",
        # Without this, ArcGIS widens a bbox whose shape is not the image's, without saying so:
        # the image then covers another area than the one asked for. (WMS and the tiler stretch.)
        "adjustAspectRatio": "false",
        # `format` in products.yaml is the service's own choice, for the website's tiles
        "format": cfg.get("format", "png") if fmt is None else "jpgpng" if fmt == "jpg" else "png32",
        "f": "image",
    }
    if rule := cfg.get("rendering_rule"):
        params["renderingRule"] = json.dumps(rule, separators=(",", ":"))
    params.update(cfg.get("params") or {})
    return Target("esri", url=f"{cfg['url']}/exportImage?{urlencode(_qs(params))}")


def gibs_target(cfg: dict, per: Period | None, bbox, width: int, height: int) -> Target:
    params = {
        "SERVICE": "WMS",
        "REQUEST": "GetMap",
        "VERSION": "1.3.0",
        "LAYERS": cfg["layer"],
        "STYLES": "",
        "FORMAT": "image/png",
        "TRANSPARENT": "TRUE",
        "CRS": "EPSG:3857",
        "BBOX": coords(bbox),
        "WIDTH": str(width),
        "HEIGHT": str(height),
    }
    if per is not None:
        params["TIME"] = per.start.strftime(cfg.get("time_format", "%Y-%m-%d"))
    return Target("gibs", url=f"{catalog()['gibs_wms']}?{urlencode(params)}")


def pc_search_body(cfg: dict, per: Period | None, opts: Options = NO_OPTIONS) -> dict:
    args: list[Any] = []
    if per is not None:
        args.append({"op": "anyinteracts", "args": [{"property": "datetime"}, {"interval": [iso(per.start), iso(per.end)]}]})
    args += cfg.get("query") or []
    for prop, limit in (cfg.get("filters") or {}).items():
        if prop == "eo:cloud_cover" and opts.max_cloud_cover is not None:
            limit = opts.max_cloud_cover
        args.append({"op": "<=", "args": [{"property": prop}, limit]})
    body: dict[str, Any] = {"collections": [cfg["collection"]], "sortby": [{"field": "datetime", "direction": "desc"}]}
    if args:
        body.update({"filter-lang": "cql2-json", "filter": {"op": "and", "args": args} if len(args) > 1 else args[0]})
    return body


def pc_target(cfg: dict, search_id: str, z: int, x: int, y: int, fmt: str | None,
              opts: Options = NO_OPTIONS) -> Target:
    ext = fmt if fmt in ("png", "webp") else "png"
    params: dict[str, Any] = {"assets": cfg["assets"], "collection": cfg["collection"], "pixel_selection": "first"}
    if cfg.get("nodata") is not None:
        params["nodata"] = cfg["nodata"]
    params.update(cfg.get("params") or {})
    if opts.pixel_selection:
        params["pixel_selection"] = opts.pixel_selection
        _combine_all(params, opts.pixel_selection)
    url = f"{catalog()['pc_api']}/mosaic/{search_id}/tiles/WebMercatorQuad/{z}/{x}/{y}@2x.{ext}?{urlencode(_qs(params))}"
    return Target("pc", url=url)


MAX_IMAGES = 9  # original images of a map (one of NAIP's is about 6 x 7 km)
MAX_FOUND = 100


def pc_items_body(cfg: dict, per: Period | None, lonlat: tuple[float, float, float, float]) -> dict:
    """A STAC search for the images of an area, newest first as in the mosaic of `pc_search_body`."""
    return {**pc_search_body(cfg, per), "bbox": list(lonlat), "limit": MAX_FOUND,
            "fields": {"include": ["id", "properties.datetime", "properties.proj:bbox", "properties.proj:code",
                                   "properties.proj:epsg"], "exclude": ["links", "assets", "geometry"]}}


@dataclass(frozen=True)
class Original:
    """An image's pixels in its own CRS, for the whole pixels of a map (`box`: left, top, right, bottom)
    that it touches."""

    box: tuple[int, int, int, int]
    target: Target


def pc_originals(p: Product, cfg: dict, found: list[dict], bbox, width: int, height: int, epsg: int) -> list[Original]:
    """The images stored in this CRS, so that they are never resampled to another. The first is on top: the
    newest, but one that holds the whole map before the others of its day (no seams then)."""
    zones, out = set(), []
    w, s, e, n = bbox
    dx, dy = (e - w) / width, (n - s) / height
    for f in found:
        own = f["properties"]
        code = int(str(own.get("proj:code") or own.get("proj:epsg")).removeprefix("EPSG:"))
        zones.add(code)
        x0, y0, x1, y1 = own["proj:bbox"]
        box = (max(0, math.floor((x0 - w) / dx + 1e-6)), max(0, math.floor((n - y1) / dy + 1e-6)),
               min(width, math.ceil((x1 - w) / dx - 1e-6)), min(height, math.ceil((n - y0) / dy - 1e-6)))
        if code != epsg or box[0] >= box[2] or box[1] >= box[3]:
            continue
        area = (w + box[0] * dx, n - box[3] * dy, w + box[2] * dx, n - box[1] * dy)
        whole = x0 <= w and y0 <= s and x1 >= e and y1 >= n
        params = {"collection": cfg["collection"], "item": f["id"], "assets": cfg["assets"], **(cfg.get("params") or {}),
                  "coord_crs": f"EPSG:{epsg}", "dst_crs": f"EPSG:{epsg}"}
        url = (f"{catalog()['pc_api']}/item/bbox/{coords(area, epsg)}/{box[2] - box[0]}x{box[3] - box[1]}.png"
               f"?{urlencode(_qs(params))}")
        out.append((own["datetime"][:10], whole, f["id"], Original(box, Target("pc", url=url))))
    if found and not out and epsg not in zones:
        raise ProductError(404, f"{p.id}: the images here are in {' and '.join(f'EPSG:{z}' for z in sorted(zones))}, "
                                f"not EPSG:{epsg}")
    if len(out) > MAX_IMAGES or len(found) >= MAX_FOUND:
        raise ProductError(400, f"{p.id}: zoom in; a map in EPSG:{epsg} is made of the original images, at most "
                                f"{MAX_IMAGES} of them. Ask for a smaller area, or for another crs")
    return [o for *_, o in sorted(out, key=lambda v: v[:3], reverse=True)]


def xyz_target(p: Product, cfg: dict, per: Period | None, z: int, x: int, y: int, opts: Options) -> Target:
    """A tile of an XYZ tile service (basemaps, Planet): `{z}/{x}/{y}`, `{year}`/`{month}` of the time step,
    and the user's key as `credential` (a query parameter) where the service needs one."""
    fields = {"z": z, "x": x, "y": y}
    if per is not None:
        fields.update(year=f"{per.start.year:04d}", month=f"{per.start.month:02d}")
    url = cfg["url"].format(**fields)
    if cred := cfg.get("credential"):
        if not opts.api_key:
            raise ProductError(401, f"{p.id} needs the user's key (api_key)")
        url += ("&" if "?" in url else "?") + urlencode({cred: opts.api_key})
    return Target("xyz", url=url, upstream=cfg.get("upstream"))


# endregion providers
