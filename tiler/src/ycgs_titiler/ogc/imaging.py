"""Images of the OGC dispatcher: decode, resample, stitch, and encode as PNG, JPEG, WebP, GeoTIFF or COG.

Plain Pillow and the standard library: the router Lambda has no GDAL or numpy. Every image is 8-bit
RGBA inside this module.

GeoTIFFs are written here (`tiff`), because Pillow writes neither tiles nor overviews. By default they
are what any image viewer opens: RGBA in that order, pixel-interleaved strips, deflate. As cloud-optimized
GeoTIFFs (OGC 21-026) they have square tiles and overviews, with every directory at the start of the file
and the smallest overview's pixels first.
"""

from __future__ import annotations

import io
import math
import struct
import zlib
from collections.abc import Callable
from dataclasses import dataclass

from PIL import Image, ImageChops

R_EARTH = 6378137.0
NEAREST = Image.Resampling.NEAREST
MEDIA_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "webp": "image/webp",
    "tif": "image/tiff; application=geotiff",
    "cog": "image/tiff; application=geotiff; profile=cloud-optimized",
}
COG_PROFILE = "http://www.opengis.net/def/profile/geotiff/cloud-optimized"
COG_TILE = 512
JPEG_QUALITY = 90


# What Pillow raises for damaged or foreign bytes
UNREADABLE = (OSError, ValueError, SyntaxError, EOFError, struct.error, zlib.error, Image.DecompressionBombError)


class ImageError(Exception):
    """Bytes that are not an image."""


# region decode
def sniff(data: bytes) -> str | None:
    """The format of an image, from its first bytes (providers' content types are not always right)."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:4] in (b"II*\0", b"MM\0*"):
        return "tif"
    return None


def size(data: bytes) -> tuple[int, int]:
    try:
        with Image.open(io.BytesIO(data)) as im:
            return im.size
    except UNREADABLE as e:
        raise ImageError(f"unreadable image: {e}") from None


def decode(data: bytes) -> Image.Image:
    try:
        with Image.open(io.BytesIO(data)) as im:
            return im.convert("RGBA")
    except UNREADABLE as e:
        raise ImageError(f"unreadable image: {e}") from None


def blank(width: int, height: int, color: tuple[int, int, int, int] = (0, 0, 0, 0)) -> Image.Image:
    return Image.new("RGBA", (width, height), color)


# endregion decode


# region resample
def mercator_y(lat: float) -> float:
    lat = max(min(lat, 85.0511287798066), -85.0511287798066)
    return math.log(math.tan(math.pi / 4 + math.radians(lat) / 2)) * R_EARTH


def resample(im: Image.Image, src: tuple[float, float, float, float], dst: tuple[float, float, float, float],
             width: int, height: int, to_src_y: Callable[[float], float] = float) -> Image.Image:
    """The part `dst` of an image that covers `src` (both minx, miny, maxx, maxy), nearest neighbor.

    x is in the same units in both. `to_src_y` turns a y of `dst` into one of `src`: `mercator_y` puts a
    Web Mercator image on a latitude / longitude grid, where only the spacing of the rows differs.
    Pixels outside `src` are transparent."""
    sw, sh = im.size
    fx, fy = sw / (src[2] - src[0]), sh / (src[3] - src[1])

    # Columns: one affine transform (Pillow samples at pixel centers).
    x0 = (dst[0] - src[0]) * fx
    step = (dst[2] - dst[0]) / width * fx
    cols = im.transform((width, sh), Image.Transform.AFFINE, (step, 0, x0, 0, 1, 0), NEAREST)

    # Rows: each output row is a copy of the source row under its center. Runs of evenly spaced rows are
    # not worth finding: this takes a few milliseconds for 2048 rows.
    out = blank(width, height)
    dy = (dst[3] - dst[1]) / height
    for j in range(height):
        k = math.floor((src[3] - to_src_y(dst[3] - (j + 0.5) * dy)) * fy)
        if 0 <= k < sh:
            out.paste(cols.crop((0, k, width, k + 1)), (0, j))
    return out


# endregion resample


def flatten(im: Image.Image, color: tuple[int, int, int]) -> Image.Image:
    """The image over an opaque background."""
    out = blank(*im.size, (*color, 255))
    out.alpha_composite(im)
    return out


# region encode
@dataclass(frozen=True)
class Geo:
    """Where an image is: its corners as x, y (longitude first for EPSG:4326 and 6318)."""

    epsg: int
    bbox: tuple[float, float, float, float]


@dataclass(frozen=True)
class TiffOptions:
    """Layout of a GeoTIFF, named as in OGC API - Coverages. `overview_count` None: as many as a COG
    needs (`cog`), else none."""

    cog: bool = False
    tile: tuple[int, int] | None = None  # width, height; None: strips
    overview_count: int | None = None
    compression: str = "deflate"  # deflate | none
    predictor: str = "horizontal"  # horizontal | none
    interleave: str = "pixel"  # pixel | band


def encode(im: Image.Image, fmt: str, geo: Geo | None = None, options: TiffOptions | None = None,
           background: tuple[int, int, int] = (255, 255, 255)) -> bytes:
    """`fmt`: png, jpg, webp, tif or cog. JPEG has no transparency: `background` shows through."""
    if fmt in ("tif", "cog"):
        return tiff(im, geo, options or TiffOptions(cog=fmt == "cog"))
    buf = io.BytesIO()
    if fmt == "png":
        im.save(buf, "PNG", compress_level=6)
    elif fmt == "jpg":
        flatten(im, background).convert("RGB").save(buf, "JPEG", quality=JPEG_QUALITY)
    elif fmt == "webp":
        im.save(buf, "WEBP", lossless=True, quality=50, method=2)
    else:
        raise ValueError(f"unknown format {fmt!r}")
    return buf.getvalue()


# endregion encode


# region tiff
SHORT, LONG, RATIONAL, DOUBLE = 3, 4, 5, 12
_PACK = {SHORT: "H", LONG: "I", RATIONAL: "I", DOUBLE: "d"}


def _geo_tags(geo: Geo, width: int, height: int) -> list[tuple[int, int, tuple]]:
    w, s, e, n = geo.bbox
    geographic = geo.epsg in (4326, 6318)
    keys = [
        (1024, 0, 1, 2 if geographic else 1),  # GTModelType: geographic | projected
        (1025, 0, 1, 1),  # GTRasterType: pixel is area
        (2048 if geographic else 3072, 0, 1, geo.epsg),
    ]
    if geo.epsg == 6434:
        keys.append((3076, 0, 1, 9003))  # ProjLinearUnits: US survey foot
    return [
        (33550, DOUBLE, ((e - w) / width, (n - s) / height, 0.0)),  # ModelPixelScale
        (33922, DOUBLE, (0.0, 0.0, 0.0, w, n, 0.0)),  # ModelTiepoint: upper left corner
        (34735, SHORT, (1, 1, 0, len(keys), *(v for k in keys for v in k))),  # GeoKeyDirectory
    ]


def _block(bands: Image.Image, box: tuple[int, int, int, int], o: TiffOptions) -> bytes:
    """One strip or tile. A tile over the image's edge is padded with zeros."""
    b = bands.crop(box)
    if o.compression == "none":
        return b.tobytes()
    if o.predictor == "horizontal":  # each value minus the one to its left, modulo 256
        left = Image.new(b.mode, b.size, 0)
        left.paste(b, (1, 0))
        b = ImageChops.subtract_modulo(b, left)
    return zlib.compress(b.tobytes(), 6)


def overview_sizes(width: int, height: int, o: TiffOptions) -> list[tuple[int, int]]:
    """Sizes of the overviews, each half of the one before. A COG has at least one (OGC 21-026,
    /req/geotiff-overviews/overviews) and goes on until the image fits in a tile."""
    out: list[tuple[int, int]] = []
    tile = max(o.tile or (COG_TILE, COG_TILE))
    w, h = width, height
    while max(w, h) > 1:
        if o.overview_count is not None:
            if len(out) >= o.overview_count:
                break
        elif not o.cog or (out and max(w, h) <= tile):
            break
        w, h = max(1, (w + 1) // 2), max(1, (h + 1) // 2)
        out.append((w, h))
    return out


def tiff(im: Image.Image, geo: Geo | None, o: TiffOptions) -> bytes:
    """An 8-bit RGBA TIFF: strips, or tiles with `o.tile` (always for a COG), and overviews."""
    tile = o.tile or ((COG_TILE, COG_TILE) if o.cog else None)
    images = [im] + [im.resize(s, NEAREST) for s in overview_sizes(*im.size, o)]
    predict = o.predictor == "horizontal" and o.compression != "none"

    layouts = []  # per image: (block width, block height, blocks)
    for level in images:
        w, h = level.size
        bw, bh = tile or (w, min(h, max(1, 65536 // (w * 4))))
        planes = [level] if o.interleave == "pixel" else list(level.split())
        blocks = [
            _block(p, (x, y, x + bw, y + bh if tile else min(y + bh, h)), o)
            for p in planes for y in range(0, h, bh) for x in range(0, w, bw)
        ]
        layouts.append((bw, bh, blocks))

    def directories(offsets: list[list[int]]) -> bytes:
        out, pos = b"", 8
        for i, (level, (bw, bh, blocks)) in enumerate(zip(images, layouts, strict=True)):
            w, h = level.size
            sizes = tuple(len(b) for b in blocks)
            tags: list[tuple[int, int, tuple]] = [
                (254, LONG, (1 if i else 0,)),  # NewSubfileType: overview
                (256, LONG, (w,)), (257, LONG, (h,)),
                (258, SHORT, (8, 8, 8, 8)),  # BitsPerSample
                (259, SHORT, (8 if o.compression == "deflate" else 1,)),
                (262, SHORT, (2,)),  # PhotometricInterpretation: RGB
                (277, SHORT, (4,)),  # SamplesPerPixel
                (282, RATIONAL, (72, 1)), (283, RATIONAL, (72, 1)),
                (284, SHORT, (1 if o.interleave == "pixel" else 2,)),  # PlanarConfiguration
                (296, SHORT, (2,)),  # ResolutionUnit: inch
                (338, SHORT, (2,)),  # ExtraSamples: unassociated alpha
            ]
            if predict:
                tags.append((317, SHORT, (2,)))
            if tile:
                tags += [(322, LONG, (bw,)), (323, LONG, (bh,)), (324, LONG, tuple(offsets[i])), (325, LONG, sizes)]
            else:
                tags += [(273, LONG, tuple(offsets[i])), (278, LONG, (bh,)), (279, LONG, sizes)]
            if geo and i == 0:
                tags += _geo_tags(geo, w, h)
            tags.sort()

            values_at = pos + 2 + 12 * len(tags) + 4
            entries, values = b"", b""
            for tag, kind, v in tags:
                raw = struct.pack(f"<{len(v)}{_PACK[kind]}", *v)
                if len(raw) <= 4:
                    raw = raw.ljust(4, b"\0")
                else:
                    at = values_at + len(values)
                    values += raw + b"\0" * (len(raw) % 2)
                    raw = struct.pack("<I", at)
                entries += struct.pack("<HHI", tag, kind, len(v) // (2 if kind == RATIONAL else 1)) + raw
            pos = values_at + len(values)
            following = pos if i < len(images) - 1 else 0
            out += struct.pack("<H", len(tags)) + entries + struct.pack("<I", following) + values
        return out

    # The directories' length does not depend on the offsets in them: measure, then place the pixels.
    at = 8 + len(directories([[0] * len(blocks) for _, _, blocks in layouts]))
    offsets: list[list[int]] = [[] for _ in images]
    for i in reversed(range(len(images))):
        for b in layouts[i][2]:
            offsets[i].append(at)
            at += len(b)
    pixels = b"".join(b for i in reversed(range(len(images))) for b in layouts[i][2])
    return b"II*\0" + struct.pack("<I", 8) + directories(offsets) + pixels


# endregion tiff
