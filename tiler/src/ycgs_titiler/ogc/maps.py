"""Maps and tiles as images: fetched from whoever renders them, then cut, joined, colored and encoded.

A map of any provider goes through the same steps (`Renderer.map`):

1. The area is split where the globe ends (the antimeridian, the poles), into parts of whole pixels.
2. Each part is asked of its provider in the map's CRS where the provider can (tiler, Esri). GIBS and
   Planetary Computer are Web Mercator only: their rows are moved for a lon/lat map (`imaging.resample`).
   Planetary Computer has no maps at all: they are joined from at most MAX_TILES of its tiles. In UTM, they
   are made of the original images instead (NAIP's), whose pixels are in UTM.
3. The parts are laid on the background and encoded. An image that is already final (one part, right
   format and size, nothing showing through) is passed on byte for byte instead.

Tiles for joined maps come through this API's own `/xyz` URLs at CloudFront, as the website asks for
them. A tile that has succeeded is then cached there, so asking again for a map that failed only fetches
what is missing. A map never has holes: if a tile fails twice, the map fails (and is not cached).
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from urllib.parse import urlencode

import httpx
from PIL import Image

from . import imaging as I
from . import mapquery as Q
from . import products as P

logger = logging.getLogger(__name__)

# region limits
MAX_TILES = 25  # of a joined map
TILES_AT_ONCE = 6  # per map: an uncached tile is one more request to this API
DEADLINE_S = 26.0  # CloudFront waits 30 s
RETRY_WITHIN_S = 8.0  # a provider that failed sooner than this is asked once more
# Lambda returns at most 6 MB, and images as base64 (4/3)
MAX_RESPONSE_BYTES = int(os.environ.get("YCGS_MAX_RESPONSE_BYTES", "4650000"))
# endregion limits

TILE_KEYS = ("datetime", "pixel_selection", "max_cloud_cover")  # in the website's order: one cache entry


class UpstreamError(Exception):
    def __init__(self, status: int, detail: str, retry_after: str | None = None):
        super().__init__(detail)
        self.status, self.detail, self.retry_after = status, detail, retry_after


@dataclass
class Fetched:
    """An image from a provider; `body` None where it has no data."""

    body: bytes | None
    content_type: str = "image/png"
    provider: str = "none"
    headers: dict[str, str] = field(default_factory=dict)


Fetch = Callable[[P.Target], Awaitable[Fetched]]


# region fetch-url
async def fetch_url(client: httpx.AsyncClient, target: P.Target) -> Fetched:
    """An outside provider's image. One retry after a server error; an error is never taken for an image."""
    name, start = target.provider, time.monotonic()
    for attempt in (1, 2):
        again = attempt == 1
        try:
            r = await client.get(target.url)
        except httpx.HTTPError as e:
            if again and time.monotonic() - start < RETRY_WITHIN_S:
                continue
            raise UpstreamError(502, f"{name}: {type(e).__name__}") from None
        if r.status_code >= 500 and again and time.monotonic() - start < RETRY_WITHIN_S:
            await asyncio.sleep(0.3)
            continue
        break
    if name == "pc" and r.status_code == 404 and b"No assets found" in r.content:
        return Fetched(None, provider=name)  # no scene there: empty, as the tiler answers
    if r.status_code == 429:  # the provider throttles us: our service is briefly unavailable
        logger.warning("%s: 429 Too Many Requests", name)
        raise UpstreamError(503, f"{name}: the provider is throttling requests; retry shortly",
                            r.headers.get("retry-after", "60"))
    ctype = r.headers.get("content-type", "application/octet-stream")
    if r.status_code != 200:
        logger.warning("%s: %d %s", name, r.status_code, r.content[:200])
        raise UpstreamError(502 if r.status_code >= 500 else r.status_code,
                            f"{name}: the provider answered HTTP {r.status_code}")
    if not ctype.startswith("image/"):
        # Esri ImageServer and GIBS WMS report errors as HTTP 200 with a JSON or XML body: never pass one
        # on as an image (CloudFront would keep it for a year).
        logger.warning("%s: 200 with %s instead of an image: %s", name, ctype, r.content[:200])
        raise UpstreamError(502, f"{name}: the provider returned {ctype.split(';')[0]}, not an image")
    return Fetched(r.content, ctype, name)


# endregion fetch-url


# region stac-search
@dataclass(frozen=True)
class Originals:
    """How a product's original images are found: the search for an area, and which of the results to use."""

    body: Callable[[Q.Box], dict]
    pick: Callable[..., list[P.Original]]


async def stac_search(client: httpx.AsyncClient, body: dict) -> list[dict]:
    """Planetary Computer's images of an area. One retry after a server error."""
    url = f"{P.catalog()['pc_stac']}/search"
    r = await client.post(url, json=body)
    if r.status_code >= 500:
        await asyncio.sleep(0.3)
        r = await client.post(url, json=body)
    if r.status_code == 429:
        raise UpstreamError(503, "pc: the provider is throttling requests; retry shortly", r.headers.get("retry-after", "60"))
    if r.status_code != 200:
        logger.warning("stac search: %d %s", r.status_code, r.content[:200])
        raise UpstreamError(502, f"pc: the image search answered HTTP {r.status_code}")
    return r.json()["features"]


# endregion stac-search


# region tile-cache
class TileCache:
    """The tiles of recent joined maps, in memory: all there is without CloudFront (local runs)."""

    def __init__(self, size: int = 64):
        self.size, self.tiles = size, OrderedDict()

    def get(self, key) -> tuple[bool, bytes | None]:
        if key not in self.tiles:
            return False, None
        self.tiles.move_to_end(key)
        return True, self.tiles[key]

    def put(self, key, body: bytes | None) -> None:
        self.tiles[key] = body
        while len(self.tiles) > self.size:
            self.tiles.popitem(last=False)


CACHE = TileCache()
# endregion tile-cache


@dataclass
class Rendered:
    body: bytes
    provider: str
    headers: dict[str, str] = field(default_factory=dict)
    empty: bool = False


@dataclass(frozen=True)
class Part:
    """Whole pixels of a map (`box`: left, top, right, bottom) that lie on the globe, and their area."""

    box: tuple[int, int, int, int]
    bbox: Q.Box

    @property
    def size(self) -> tuple[int, int]:
        return self.box[2] - self.box[0], self.box[3] - self.box[1]


def parts(req: Q.MapRequest) -> list[Part]:
    """The map's parts on the globe: one, or two across the antimeridian."""
    w, s, e, n = req.bbox
    x0, y0, x1, y1 = req.crs.valid
    dx, dy = (e - w) / req.width, (n - s) / req.height
    top = max(0, round((n - y1) / dy))
    bottom = min(req.height, round((n - y0) / dy))
    if x0 <= w and x1 < e and e - w <= x1 - x0:  # across the antimeridian
        k = min(req.width, round((x1 - w) / dx))
        columns = [(0, k, 0.0), (k, req.width, x1 - x0)]
    else:
        columns = [(max(0, round((x0 - w) / dx)), min(req.width, round((x1 - w) / dx)), 0.0)]
    out = []
    for left, right, shift in columns:
        if left < right and top < bottom:
            whole = (left, top, right, bottom) == (0, 0, req.width, req.height)
            out.append(Part((left, top, right, bottom), req.bbox if whole else (
                w + left * dx - shift, n - bottom * dy, w + right * dx - shift, n - top * dy)))
    return out


class Renderer:
    """Renders one request. `resolve(kind, z, x, y, bbox, width, height, fmt, epsg)` names what renders a tile
    or map (router.resolve, with the collection and query filled in), `fetch` gets it."""

    def __init__(self, p: P.Product, query: dict[str, str], resolve, fetch: Fetch, client: httpx.AsyncClient,
                 hybrid=None, host: str | None = None, originals=None):
        self.p, self.query, self.resolve, self.fetch = p, query, resolve, fetch
        self.client, self.hybrid, self.host, self.originals = client, hybrid, host, originals
        self.provider = query.get("provider") or p.default_provider

    # region map
    async def map(self, req: Q.MapRequest, fmt: str, bg: Q.Background, tiff: I.TiffOptions | None) -> Rendered:
        try:
            async with asyncio.timeout(DEADLINE_S):
                return await self._map(req, fmt, bg, tiff)
        except TimeoutError:
            raise UpstreamError(503, f"{self.provider}: the map took too long; retry (what is done is kept), or ask "
                                     "for a smaller one", "5") from None

    async def _map(self, req: Q.MapRequest, fmt: str, bg: Q.Background, tiff: I.TiffOptions | None) -> Rendered:
        pieces = parts(req)
        got = await asyncio.gather(*(self._part(req, part, fmt) for part in pieces), return_exceptions=True)
        for g in got:
            if isinstance(g, BaseException):
                raise g
        provider = next((f.provider for f, im in got if f.body or im), self.provider)
        headers = next((f.headers for f, _ in got if f.headers), {})
        if len(pieces) == 1 and pieces[0].size == (req.width, req.height):
            f, im = got[0]
            if im is None and f.body is not None and is_final(f.body, fmt, bg, (req.width, req.height)):
                return Rendered(f.body, provider, headers)
        body, empty = await asyncio.to_thread(compose, req, pieces, got, fmt, bg, tiff)
        return Rendered(body, "none" if empty else provider, headers, empty)

    async def _part(self, req: Q.MapRequest, part: Part, fmt: str) -> tuple[Fetched, Image.Image | None]:
        """A part as its provider's bytes, or as an image where it was made here."""
        epsg, (width, height) = req.crs.epsg, part.size
        if not P.intersects(self.p, part.bbox, epsg):
            return Fetched(None), None
        if self.provider == "pc" and req.crs.projection:
            return Fetched(None, provider="pc"), await self._from_originals(part.bbox, req.crs, width, height)
        if self.provider == "pc":
            im = await self._joined(part.bbox, epsg, width, height)
            return Fetched(None, provider="pc"), im
        if self.provider == "gibs" and epsg != 3857:
            src, rows = mercator_rows(part.bbox, height)
            got = await self.fetch(await self.resolve("map", bbox=src, width=width, height=rows, fmt="png"))
            if got.body is None:
                return got, None
            im = await asyncio.to_thread(lambda: I.resample(
                I.decode(got.body), as_degrees(src), part.bbox, width, height, I.mercator_y))
            return got, im
        target = await self.resolve("map", bbox=part.bbox, width=width, height=height, fmt=fmt, epsg=epsg)
        return (await self.fetch(target) if target else Fetched(None)), None

    # endregion map

    # region join-originals
    async def _from_originals(self, bbox: Q.Box, crs: Q.Crs, width: int, height: int) -> Image.Image | None:
        """A map in the CRS of the original images: their own pixels where the map is on their grid. Where the
        first has no gaps, the others are not asked for."""
        found = await stac_search(self.client, self.originals.body(Q.convert(bbox, crs, Q.CRS84)))
        images = self.originals.pick(found, bbox, width, height, crs.epsg)
        if not images:
            return None
        out, gate = I.blank(width, height), asyncio.Semaphore(TILES_AT_ONCE)

        async def one(o: P.Original) -> Image.Image:
            async with gate:
                got = await self.fetch(o.target)
            size = (o.box[2] - o.box[0], o.box[3] - o.box[1])
            im = await asyncio.to_thread(I.decode, got.body) if got.body else I.blank(*size)
            if im.size != size:
                raise UpstreamError(502, f"pc: the provider's image is {im.size}, not {size}")
            return im

        if images[0].box == (0, 0, width, height):
            im = await one(images[0])
            if im.getextrema()[3][0] == 255:
                return im
            layers = [im, *await asyncio.gather(*(one(o) for o in images[1:]))]
        else:
            layers = await asyncio.gather(*(one(o) for o in images))
        for o, im in reversed(list(zip(images, layers, strict=True))):
            out.alpha_composite(im, o.box[:2])
        return out

    # endregion join-originals

    # region join-tiles
    async def _joined(self, bbox: Q.Box, epsg: int, width: int, height: int) -> Image.Image | None:
        """A map joined from Web Mercator tiles: at the zoom just finer than the map, or the finest that needs
        no more than MAX_TILES."""
        src = Q.convert(bbox, Q.CRS84, Q.EPSG3857) if epsg != 3857 else bbox
        wanted = math.ceil(math.log2(2 * P.R / P.TILE / ((src[2] - src[0]) / width)) - 0.01)
        z = max(self.p.min_zoom, min(wanted, self.p.max_zoom))
        while len(tiles := tiles_of(src, z)) > MAX_TILES and z > self.p.min_zoom:
            z -= 1
        if len(tiles) > MAX_TILES:
            side = 2 * P.R / 2**z * math.sqrt(MAX_TILES) / Q.METERS_PER_DEGREE
            raise P.ProductError(400, f"{self.p.id}: zoom in; a map may be about {side:.1f} degrees wide")
        gate = asyncio.Semaphore(TILES_AT_ONCE)

        async def one(x: int, y: int) -> bytes | None:
            async with gate:
                return await self._tile(z, x, y)

        # Let every tile finish, even if one fails: those are then cached for the next try.
        bodies = await asyncio.gather(*(one(x, y) for x, y in tiles), return_exceptions=True)
        for b in bodies:
            if isinstance(b, BaseException):
                raise b
        if not any(bodies):
            return None
        return await asyncio.to_thread(join, z, tiles, bodies, bbox, epsg, width, height)

    async def _tile(self, z: int, x: int, y: int) -> bytes | None:
        """One tile's bytes (None: no data), from where it is most likely cached."""
        query = {k: self.query[k] for k in TILE_KEYS if self.query.get(k)}
        key = (self.p.id, z, x, y, *query.items())
        hit, body = CACHE.get(key)
        if hit:
            return body
        if self.hybrid is not None and (found := await self.hybrid(z, x, y)) is not None:
            return found[0]
        if self.host:
            url = f"https://{self.host}/xyz/{self.p.id}/{z}/{x}/{y}" + (f"?{urlencode(query)}" if query else "")
            try:
                r = await self.client.get(url)
                if r.status_code == 204:
                    return None
                if r.status_code == 200 and I.sniff(r.content):
                    return r.content
                logger.warning("own tile %s: HTTP %d", url, r.status_code)
            except httpx.HTTPError as e:
                logger.warning("own tile %s: %s", url, type(e).__name__)
        target = await self.resolve("tile", z=z, x=x, y=y, fmt=None)
        body = (await self.fetch(target)).body if target else None
        CACHE.put(key, body)
        return body

    # endregion join-tiles


# region geometry
def tiles_of(bbox3857: Q.Box, z: int) -> list[tuple[int, int]]:
    n = 2**z
    span = 2 * P.R / n
    x0, x1 = (bbox3857[0] + P.R) / span, (bbox3857[2] + P.R) / span
    y0, y1 = (P.R - bbox3857[3]) / span, (P.R - bbox3857[1]) / span
    xs = range(max(0, math.floor(x0 + 1e-9)), min(n, math.ceil(x1 - 1e-9)))
    ys = range(max(0, math.floor(y0 + 1e-9)), min(n, math.ceil(y1 - 1e-9)))
    if len(xs) * len(ys) > 4096:  # not worth listing: the caller only needs to know it is too many
        return [(0, 0)] * 4096
    return [(x, y) for y in ys for x in xs]


def as_degrees(bbox3857: Q.Box) -> Q.Box:
    """x in degrees, y still in meters: what `resample` needs to move only rows."""
    return (bbox3857[0] / Q.METERS_PER_DEGREE, bbox3857[1], bbox3857[2] / Q.METERS_PER_DEGREE, bbox3857[3])


def mercator_rows(bbox: Q.Box, height: int) -> tuple[Q.Box, int]:
    """The Web Mercator area of a lon/lat one, and enough rows for its finest (nearest the equator)."""
    src = Q.convert(bbox, Q.CRS84, Q.EPSG3857)
    row = (bbox[3] - bbox[1]) / height * Q.METERS_PER_DEGREE  # meters of latitude per row
    nearest = 0.0 if bbox[1] <= 0 <= bbox[3] else min(abs(bbox[1]), abs(bbox[3]))
    rows = math.ceil((src[3] - src[1]) * math.cos(math.radians(min(nearest, 85.0))) / row)
    return src, max(1, min(rows, 2048))


# endregion geometry


# region compose
def join(z: int, tiles: list[tuple[int, int]], bodies: list[bytes | None], bbox: Q.Box, epsg: int,
         width: int, height: int) -> Image.Image:
    left, top = min(x for x, _ in tiles), min(y for _, y in tiles)
    right, bottom = max(x for x, _ in tiles) + 1, max(y for _, y in tiles) + 1
    mosaic = I.blank((right - left) * P.TILE, (bottom - top) * P.TILE)
    for (x, y), body in zip(tiles, bodies, strict=True):
        if body is not None:
            im = I.decode(body)
            if im.size != (P.TILE, P.TILE):
                im = im.resize((P.TILE, P.TILE), I.NEAREST)
            mosaic.paste(im, ((x - left) * P.TILE, (y - top) * P.TILE))
    w, _, _, n = P.tile_bbox(z, left, top)
    _, s, e, _ = P.tile_bbox(z, right - 1, bottom - 1)
    if epsg == 3857:
        return I.resample(mosaic, (w, s, e, n), bbox, width, height)
    return I.resample(mosaic, as_degrees((w, s, e, n)), bbox, width, height, I.mercator_y)


def is_final(body: bytes, fmt: str, bg: Q.Background, size: tuple[int, int]) -> bool:
    """Whether a provider's image can be sent as it is. A JPEG is only ever asked for in a way that says
    whether something would show through (products.direct)."""
    return I.sniff(body) == fmt and (fmt == "jpg" or not bg.given) and I.size(body) == size


def compose(req: Q.MapRequest, pieces: list[Part], got: list[tuple[Fetched, Image.Image | None]], fmt: str,
            bg: Q.Background, tiff: I.TiffOptions | None) -> tuple[bytes, bool]:
    if fmt == "jpg":
        bg = bg.opaque
    canvas, empty = I.blank(req.width, req.height, bg.void), True
    for part, (fetched, im) in zip(pieces, got, strict=True):
        if im is None and fetched.body is not None:
            im = I.decode(fetched.body)
        under = I.blank(*part.size, bg.color)
        if im is not None:
            empty = False
            if im.size != part.size:
                im = im.resize(part.size, I.NEAREST)
            under.alpha_composite(im)
        canvas.paste(under, part.box[:2])
    geo = I.Geo(req.crs.epsg, req.bbox)
    return I.encode(canvas, fmt, geo, tiff), empty


# endregion compose


def check_response_size(body: bytes, fmt: str) -> None:
    if len(body) > MAX_RESPONSE_BYTES:
        other = "" if fmt == "jpg" else ", or f=jpg"
        raise P.ProductError(413, f"the image is {len(body) / 1e6:.1f} MB; this service can send "
                                  f"{MAX_RESPONSE_BYTES / 1e6:.1f} MB. Ask for a smaller width and height{other}")
