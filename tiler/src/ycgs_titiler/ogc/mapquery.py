"""Parameters of OGC API - Maps requests (/collections/{id}/map), and of map tiles: parsed, checked, and
turned into an area, a size, a background and a format.

Inside the dispatcher every area is x first (west, south, east, north), in the units of its CRS. An area
across the antimeridian has an east beyond 180. Only the request's and the response's own coordinates follow
their CRS's axis order (`Crs.lat_first`: EPSG:4326 and 6318).

Areas change CRS without a datum shift (`convert`): an area given in WGS 84 for a NAD83 map, or the other way
around, is up to 2 m off. That only moves the image's edges; what it shows is where `Content-Bbox` says.

Sizes keep the ground's proportions, as the standard's "Scale and aspect ratio considerations" say: a
degree of longitude is shorter than one of latitude, by the cosine of the area's latitude nearest the
equator; Web Mercator stretches both by 1/cos(latitude) (at the center).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace

from PIL import ImageColor

from .. import limits as L
from . import products as P
from . import projections as J
from .imaging import TiffOptions, mercator_y

Box = tuple[float, float, float, float]
RGBA = tuple[int, int, int, int]
METERS_PER_DEGREE = P.R / 180
DEFAULT_SIZE = 1024  # pixels, the longer side
MM_PER_PIXEL = 0.28
HOME = (-72.925, 41.31)  # New Haven: the default view of collections too detailed to show whole


# region crs
@dataclass(frozen=True)
class Crs:
    uri: str
    curie: str
    epsg: int  # of the numbers, x first
    lat_first: bool = False
    axes: tuple[str, str] = ("Lon", "Lat")  # x, y

    @property
    def geographic(self) -> bool:
        return self.epsg in P.GEOGRAPHIC

    @property
    def projection(self) -> J.Projection | None:
        """Of the regional CRSs; None for longitude / latitude and Web Mercator, which go around the globe."""
        return J.PROJECTIONS.get(self.epsg)

    @property
    def valid(self) -> Box:
        if self.projection:
            return J.from_lonlat(self.epsg, self.projection.area)
        return (-180.0, -90.0, 180.0, 90.0) if self.geographic else (-P.R, -P.R, P.R, P.R)


CRS84 = Crs("http://www.opengis.net/def/crs/OGC/1.3/CRS84", "[OGC:CRS84]", 4326)
EPSG4326 = Crs("http://www.opengis.net/def/crs/EPSG/0/4326", "[EPSG:4326]", 4326, lat_first=True)
EPSG3857 = Crs("http://www.opengis.net/def/crs/EPSG/0/3857", "[EPSG:3857]", 3857, axes=("E", "N"))
WORLD_CRSS = (CRS84, EPSG4326, EPSG3857)  # of every collection with maps


def _epsg(code: int, **kw) -> Crs:
    return Crs(f"http://www.opengis.net/def/crs/EPSG/0/{code}", f"[EPSG:{code}]", code, **kw)


# NAD83, for the collections that list them (`crs` in products.yaml)
NAD83_CRSS = {6318: _epsg(6318, lat_first=True), **{c: _epsg(c, axes=("E", "N")) for c in J.PROJECTIONS}}
CRSS = (*WORLD_CRSS, *NAD83_CRSS.values())
CRS_RE = re.compile(
    r"^(?:https?://www\.opengis\.net/def/crs/(?P<a1>OGC|EPSG)/(?P<v>[\w.]+)/(?P<c1>\w+)"
    r"|\[(?P<a2>\w+):(?P<c2>\w+)\]|(?P<a3>\w+):(?P<c3>\w+))$", re.IGNORECASE)


def crss(p: P.Product) -> tuple[Crs, ...]:
    """The CRSs of a collection's maps, and of areas in its requests."""
    return (*WORLD_CRSS, *(NAD83_CRSS[c] for c in p.nad83))


def parse_crs(value: str, name: str, allowed: tuple[Crs, ...] = CRSS) -> Crs:
    """A CRS given as a URI, a safe CURIE ([EPSG:3857]) or a CURIE (EPSG:3857)."""
    if m := CRS_RE.match(value.strip()):
        key = f"[{(m['a1'] or m['a2'] or m['a3']).upper()}:{(m['c1'] or m['c2'] or m['c3']).upper()}]"
        for crs in allowed:
            if crs.curie == key:
                return crs
    raise P.ProductError(400, f"{name} must be one of {', '.join(c.curie for c in allowed)} (or its URI)")


def convert(box: Box, src: Crs, dst: Crs) -> Box:
    """The area in another CRS: for a regional one, the box around it (its part where the CRS is used)."""
    if src.epsg == dst.epsg or src.geographic and dst.geographic:
        return box
    if src.projection:
        return convert(J.to_lonlat(src.epsg, box), CRS84, dst)
    if dst.projection:
        if out := J.from_lonlat(dst.epsg, convert(box, src, CRS84)):
            return out
        raise P.ProductError(404, f"the area is outside the valid area of {dst.curie}")
    if dst.epsg == 3857:
        return (box[0] * METERS_PER_DEGREE, mercator_y(box[1]), box[2] * METERS_PER_DEGREE, mercator_y(box[3]))
    return (box[0] / METERS_PER_DEGREE, latitude(box[1]), box[2] / METERS_PER_DEGREE, latitude(box[3]))


def latitude(y: float) -> float:
    return math.degrees(math.atan(math.sinh(y / P.R * math.pi)))


# endregion crs


# region ground
def _cos(lat: float) -> float:
    return max(math.cos(math.radians(max(min(lat, 90.0), -90.0))), 0.01)


def ground(box: Box, crs: Crs) -> tuple[float, float]:
    """Meters on the ground per unit of x and of y, for this area."""
    if crs.projection:  # to 1 part in 1000
        return crs.projection.unit, crs.projection.unit
    if crs.geographic:
        nearest = 0.0 if box[1] <= 0 <= box[3] else min(abs(box[1]), abs(box[3]))
        return METERS_PER_DEGREE * _cos(nearest), METERS_PER_DEGREE
    k = _cos(latitude((box[1] + box[3]) / 2))
    return k, k


def around(center: tuple[float, float], crs: Crs, width_m: float, height_m: float) -> Box:
    """The area this many meters wide and high around a point."""
    x, y = center
    if crs.projection:
        dx, dy = width_m / crs.projection.unit / 2, height_m / crs.projection.unit / 2
    elif crs.geographic:
        dy = height_m / METERS_PER_DEGREE / 2
        dx = width_m / ground((x, y - dy, x, y + dy), crs)[0] / 2
    else:
        k = _cos(latitude(y))
        dx, dy = width_m / k / 2, height_m / k / 2
    return (x - dx, y - dy, x + dx, y + dy)


# endregion ground


# region background
@dataclass(frozen=True)
class Background:
    """What shows where there is no data (`color`), and outside the CRS's valid area (`void`)."""

    color: RGBA = (255, 255, 255, 0)
    void: RGBA = (255, 255, 255, 0)
    given: bool = False  # asked for: else a transparent image may keep its own hidden colors

    @property
    def opaque(self) -> Background:
        """For formats without transparency."""
        return replace(self, color=(*self.color[:3], 255), void=(*self.void[:3], 255))


def parse_color(value: str, name: str) -> RGBA:
    """0xRRGGBB, 0xAARRGGBB (also with # or no prefix) or a W3C color name."""
    v = value.strip().lower()
    if v in ImageColor.colormap:
        return (*ImageColor.getrgb(v)[:3], 255)
    if m := re.fullmatch(r"(?:0x|#)?([0-9a-f]{2})?([0-9a-f]{6})", v):
        n = int(m[2], 16)
        return (n >> 16, n >> 8 & 255, n & 255, int(m[1], 16) if m[1] else 255)
    raise P.ProductError(400, f"{name} must be a color: 0xRRGGBB or a W3C color name")


def parse_bool(value: str, name: str) -> bool:
    if value.lower() not in ("true", "false"):
        raise P.ProductError(400, f"{name} must be true or false")
    return value.lower() == "true"


def parse_background(q: dict[str, str]) -> Background:
    def one(color_name: str, transparent_name: str, default: RGBA) -> RGBA:
        color = parse_color(q[color_name], color_name) if q.get(color_name) else None
        if transparent_name in q:
            clear = parse_bool(q[transparent_name], transparent_name)
            base = color or default
            return (*base[:3], 0 if clear else (color[3] if color else 255))
        return color or default

    bg = one("bgcolor", "transparent", (255, 255, 255, 0))
    void = one("void-color", "void-transparent", bg)
    return Background(bg, void, bool(bg[3] or void[3] or q.get("bgcolor") or q.get("void-color")))


# endregion background


# region tiff-options
TIFF_PARAMS = ("tiling", "tile-width", "tile-height", "overview-count", "compression", "predictor", "interleave")


def parse_tiff(q: dict[str, str], fmt: str) -> TiffOptions | None:
    """Layout of a GeoTIFF: the parameters of OGC API - Coverages (draft)."""
    given = [k for k in TIFF_PARAMS if k in q]
    if fmt not in ("tif", "cog"):
        if given:
            raise P.ProductError(400, f"{given[0]} is for GeoTIFF: use it with f=tif or f=cog")
        return None

    def choice(name: str, allowed: tuple[str, ...]) -> str:
        v = q.get(name, allowed[0])
        if v not in allowed:
            raise P.ProductError(400, f"{name} must be one of {', '.join(allowed)}")
        return v

    cog = fmt == "cog"
    tiling = parse_bool(q["tiling"], "tiling") if "tiling" in q else cog
    if cog and not tiling:
        raise P.ProductError(400, "a cloud-optimized GeoTIFF is tiled: leave out tiling=false")
    if not tiling and ("tile-width" in q or "tile-height" in q):
        raise P.ProductError(400, "tile-width and tile-height need tiling=true")
    sides = []
    for name in ("tile-width", "tile-height"):
        v = _integer(q, name) or 512
        if v % 16 or v > L.limits().max_pixels:
            raise P.ProductError(400, f"{name} must be a multiple of 16, at most {L.limits().max_pixels}")
        sides.append(v)
    count = None
    if "overview-count" in q:
        if not re.fullmatch(r"\d{1,2}", q["overview-count"]):
            raise P.ProductError(400, "overview-count must be 0 or more")
        count = int(q["overview-count"])
        if cog and count == 0:
            raise P.ProductError(400, "a cloud-optimized GeoTIFF has at least one overview")
    compression = choice("compression", ("deflate", "none"))
    predictor = choice("predictor", ("horizontal", "none"))
    if compression == "none" and q.get("predictor") == "horizontal":
        raise P.ProductError(400, "predictor needs compression")
    return TiffOptions(cog=cog, tile=(sides[0], sides[1]) if tiling else None, overview_count=count,
                       compression=compression, predictor=predictor,
                       interleave=choice("interleave", ("pixel", "band")))


# endregion tiff-options


# region numbers
def _numbers(value: str, name: str, counts: tuple[int, ...]) -> list[float]:
    try:
        out = [float(v) for v in value.split(",")]
    except ValueError:
        out = []
    if len(out) not in counts or not all(math.isfinite(v) for v in out):
        raise P.ProductError(400, f"{name} must be {' or '.join(map(str, counts))} numbers, separated by commas")
    return out


def _integer(q: dict[str, str], name: str) -> int | None:
    if name not in q:
        return None
    if not re.fullmatch(r"\+?0*[1-9]\d{0,8}", q[name].strip()):
        raise P.ProductError(400, f"{name} must be a positive integer")
    return int(q[name])


def _positive(q: dict[str, str], name: str) -> float | None:
    if name not in q:
        return None
    v = _numbers(q[name], name, (1,))[0]
    if v <= 0:
        raise P.ProductError(400, f"{name} must be a positive number")
    return v


def meters_per_pixel(q: dict[str, str]) -> float | None:
    """The scale asked for: `scale-denominator` at the display's `mm-per-pixel`."""
    mm, scale = _positive(q, "mm-per-pixel") or MM_PER_PIXEL, _positive(q, "scale-denominator")
    return None if scale is None else mm / 1000 * scale


def check_size(width: float, height: float) -> tuple[int, int]:
    """Whole pixels within the service's limits (413: OGC API - Maps 11.4)."""
    w, h = max(1, round(width)), max(1, round(height))
    most = L.limits().max_pixels
    if w > most or h > most:
        raise P.ProductError(413, f"the map would be {w} x {h} pixels; the limit is {most} x {most}. Ask for a "
                                  "smaller width and height, a smaller area or a larger scale-denominator")
    return w, h


# endregion numbers


# region subset
SUBSET_RE = re.compile(r'\s*([A-Za-z][A-Za-z0-9]*)\(\s*("[^"]*"|[^():"]+)\s*(?::\s*("[^"]*"|[^():"]+)\s*)?\)\s*(,|$)')
TIME_AXES = ("time", "Time", "t", "T")


def parse_subset(values: list[str]) -> dict[str, tuple[str, str | None]]:
    """`subset=Lat(40:41),Lon(-73:-72),time("2024-08-27")`: axis -> (low, high), high None for one value.
    The time axis is always named `time`."""
    out: dict[str, tuple[str, str | None]] = {}
    for value in values:
        at = 0
        while at < len(value):
            m = SUBSET_RE.match(value, at)
            if not m or (m[4] == "," and m.end() == len(value)):
                raise P.ProductError(400, f"bad subset {value!r}; e.g. subset=Lat(41.2:41.4),Lon(-73.1:-72.8)")
            axis = "time" if m[1] in TIME_AXES else m[1]
            if axis in out:
                raise P.ProductError(400, f"subset has {axis} twice")
            out[axis] = tuple(v.strip().strip('"').strip() if v is not None else None for v in (m[2], m[3]))
            at = m.end()
    return out


def subset_datetime(subset: dict[str, tuple[str, str | None]]) -> str | None:
    """The subset's time as a `datetime` value ('..' for *)."""
    if "time" not in subset:
        return None
    low, high = (".." if v == "*" else v for v in subset["time"])
    if high is None:
        return "../.." if low == ".." else low
    return f"{low}/{high}"


def _subset_box(subset: dict, crs: Crs, whole: Box) -> Box | None:
    spatial = {k: v for k, v in subset.items() if k != "time"}
    for axis in spatial:
        if axis not in crs.axes:
            raise P.ProductError(400, f"subset: no axis {axis} in {crs.curie} (it has {', '.join(crs.axes)}, and time)")
    if not spatial:
        return None
    box = list(whole)
    for i, axis in enumerate(crs.axes):
        if axis not in spatial:
            continue
        low, high = spatial[axis]
        if high is None:
            raise P.ProductError(400, f"subset: {axis} needs an interval, {axis}(low:high)")
        for j, v in ((i, low), (i + 2, high)):
            if v != "*":
                box[j] = _numbers(v, f"subset {axis}", (1,))[0]
    return tuple(box)


# endregion subset


# region map-request
@dataclass(frozen=True)
class MapRequest:
    crs: Crs
    bbox: Box  # x first, in `crs`; east beyond 180 across the antimeridian
    width: int
    height: int

    @property
    def content_bbox(self) -> str:
        """The area in the CRS's own axis order, for `Content-Bbox`."""
        w, s, e, n = self.bbox
        if self.crs.geographic and e > 180 and w >= -180:
            e -= 360
        v = (s, w, n, e) if self.crs.lat_first else (w, s, e, n)
        return ",".join(f"{x:.12g}" for x in v)

    @property
    def resolution(self) -> tuple[float, float]:
        """Web Mercator meters per pixel across, and down at the coarsest row: what limits a render's cost."""
        w, s, e, n = self.bbox
        if self.crs.projection:
            w, s, e, n = convert(self.bbox, self.crs, EPSG3857)
        if not self.crs.geographic:
            return (e - w) / self.width, (n - s) / self.height
        return (e - w) * METERS_PER_DEGREE / self.width, (n - s) * METERS_PER_DEGREE / self.height


def _wrap(box: Box, crs: Crs) -> Box:
    """The area with its west inside the valid area, and its east up to one globe further; areas as wide as
    the globe or wider stay."""
    w, s, e, n = box
    x0, _, x1, _ = crs.valid
    if crs.projection or (w >= x0 and e <= x1) or e - w >= x1 - x0:
        return box
    turn = math.floor((w - x0) / (x1 - x0)) * (x1 - x0)
    return (w - turn, s, e - turn, n)


def _check_box(box: Box, crs: Crs, wraps: bool, what: str) -> Box:
    w, s, e, n = box
    if w > e and wraps and not crs.projection and crs.valid[0] <= e and w <= crs.valid[2]:
        e += crs.valid[2] - crs.valid[0]  # across the antimeridian
    if w >= e or s >= n:
        raise P.ProductError(400, f"{what}: the area is empty; give the lower left corner, then the upper right"
                             + (f" ({crs.curie[1:-1]}: latitude first)" if crs.lat_first else ""))
    box = _wrap((w, s, e, n), crs)
    v = crs.valid
    if box[0] >= v[2] or box[2] <= v[0] or box[1] >= v[3] or box[3] <= v[1]:
        raise P.ProductError(404, f"{what}: outside the valid area of {crs.curie}")
    return box


def _flip(v: list[float], crs: Crs) -> list[float]:
    """Coordinates in the CRS's axis order, x first."""
    return [v[1], v[0], v[3], v[2]] if crs.lat_first and len(v) == 4 else v[::-1] if crs.lat_first else v


def coarsest(p: P.Product) -> float:
    """Web Mercator meters per pixel of the product's tiles a zoom below its lowest: maps are no coarser."""
    return 2 * P.R / P.TILE / 2 ** max(p.min_zoom - L.limits().zoom_below, 0)


def whole_area(p: P.Product) -> Box:
    return tuple(p.bounds) if p.bounds else (-180.0, -85.0511287798066, 180.0, 85.0511287798066)


def default_view(p: P.Product) -> tuple[Box, bool]:
    """The area (CRS84) of a request that names none, and whether it is the whole collection: where its
    data are too detailed for that, around New Haven at its lowest zoom."""
    whole = whole_area(p)
    if (whole[2] - whole[0]) * METERS_PER_DEGREE / DEFAULT_SIZE <= coarsest(p):
        return whole, True
    side = 2 * P.R / P.TILE / 2**p.min_zoom * DEFAULT_SIZE * _cos(HOME[1])
    return around(HOME, CRS84, side, side), False


def parse_map(p: P.Product, q: dict[str, str], subset: dict) -> MapRequest:
    """The area, CRS and size of a map request (`subset`: see parse_subset)."""
    allowed = crss(p)
    crs = parse_crs(q["crs"], "crs", allowed) if q.get("crs") else CRS84
    spatial = any(k != "time" for k in subset)
    if sum((bool(q.get("bbox")), bool(q.get("center")), spatial)) > 1:
        raise P.ProductError(400, "give the area once: bbox, center, or subset")
    width, height, mpp = _integer(q, "width"), _integer(q, "height"), meters_per_pixel(q)

    box: Box | None = None
    if q.get("bbox"):
        src = parse_crs(q["bbox-crs"], "bbox-crs", allowed) if q.get("bbox-crs") else CRS84
        v = _numbers(q["bbox"], "bbox", (4, 6))
        v = [v[0], v[1], v[3], v[4]] if len(v) == 6 else v  # heights: the maps are flat
        box = convert(_check_box(tuple(_flip(v, src)), src, True, "bbox"), src, crs)
    elif spatial:
        src = parse_crs(q["subset-crs"], "subset-crs", allowed) if q.get("subset-crs") else CRS84
        v = _subset_box(subset, src, convert(whole_area(p), CRS84, src))
        box = convert(_check_box(v, src, True, "subset"), src, crs)

    if box is not None:
        if mpp is not None and (width or height):
            raise P.ProductError(400, "with an area, give either scale-denominator or width and height")
        return MapRequest(crs, _wrap(box, crs), *_size(box, crs, width, height, mpp))

    view, whole = default_view(p)
    if q.get("center"):
        src = parse_crs(q["center-crs"], "center-crs", allowed) if q.get("center-crs") else CRS84
        x, y = _flip(_numbers(q["center"], "center", (2,)), src)
        v = src.valid
        if not (v[0] <= x <= v[2] and v[1] <= y <= v[3]):
            raise P.ProductError(404, f"center: outside the valid area of {src.curie}")
        x, y = convert((x, y, x, y), src, crs)[:2]
    elif mpp is None and not (width and height):  # nothing asked for but, at most, one side
        box = convert(view, CRS84, crs)
        return MapRequest(crs, box, *_size(box, crs, width, height, None))
    else:
        b = convert(view, CRS84, crs)
        x, y = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2

    # Around a point: the size (default: square), at the scale asked for, or one that shows the default view.
    w, h = check_size(width or height or DEFAULT_SIZE, height or width or DEFAULT_SIZE)
    if mpp is None:
        b = convert(view, CRS84, crs)
        gx, gy = ground(b, crs)
        mpp = min((b[2] - b[0]) * gx / w, (b[3] - b[1]) * gy / h) if whole and not q.get("center") else (
            2 * P.R / P.TILE / 2**p.min_zoom * _cos(convert((x, y, x, y), crs, CRS84)[1]))
    box = around((x, y), crs, w * mpp, h * mpp)
    return MapRequest(crs, _check_box(box, crs, False, "center"), w, h)


def _size(box: Box, crs: Crs, width: int | None, height: int | None, mpp: float | None) -> tuple[int, int]:
    """Pixels of an area: at a scale, or keeping the ground's proportions."""
    gx, gy = ground(box, crs)
    across, down = (box[2] - box[0]) * gx, (box[3] - box[1]) * gy
    if mpp is not None:
        return check_size(across / mpp, down / mpp)
    if width and height:
        return check_size(width, height)
    if width:
        return check_size(width, width * down / across)
    if height:
        return check_size(height * across / down, height)
    k = DEFAULT_SIZE / max(across, down)
    return check_size(across * k, down * k)


# endregion map-request


# region tile-size
def tile_size(q: dict[str, str], bbox: Box, size: int) -> tuple[int, int]:
    """Pixels of a map tile: its own, or `width`, `height` or `scale-denominator` (the area stays the tile's)."""
    width, height, mpp = _integer(q, "width"), _integer(q, "height"), meters_per_pixel(q)
    if mpp is not None and (width or height):
        raise P.ProductError(400, "give either scale-denominator or width and height")
    if mpp is None and not (width or height):
        return size, size
    return _size(bbox, EPSG3857, width, height, mpp)


# endregion tile-size


# region known-parameters
MAP_PARAMS = {
    "f", "bbox", "bbox-crs", "center", "center-crs", "subset", "subset-crs", "crs", "width", "height",
    "scale-denominator", "mm-per-pixel", "bgcolor", "transparent", "void-color", "void-transparent",
    "datetime", "provider", "upstream", "pixel_selection", "max_cloud_cover", "api_key", *TIFF_PARAMS,
}  # fmt: skip
TILE_PARAMS = MAP_PARAMS - {"bbox", "bbox-crs", "center", "center-crs", "crs"}


def check_known(pairs: list[tuple[str, str]], known: set[str]) -> None:
    """OGC API - Common: a parameter the API does not know is an error, as is one given twice."""
    seen = set()
    for k, _ in pairs:
        if k not in known:
            raise P.ProductError(400, f"unknown parameter {k!r}; known: {', '.join(sorted(known))}")
        if k in seen and k != "subset":
            raise P.ProductError(400, f"{k} is given twice")
        seen.add(k)


# endregion known-parameters
