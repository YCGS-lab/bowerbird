"""The benchmark's pan + zoom path, as the tile sets a map viewer requests.

A viewport of WIDTH x HEIGHT CSS pixels (device pixel ratio 1) shows Web
Mercator 512-pixel tiles at integer zoom levels, as Bowerbird's deck.gl
TileLayers do (tileSize 512). The path:

    load       z8 over New Haven
    zoom-in    z9, z10, z11, z12 (2x each, centred)
    pan        six 350 px steps east at z12 (1.5 viewport widths)
    zoom-out   z10 at the final centre

Each step lists only tiles the viewer has not loaded yet (it keeps every
tile it has seen), and products are clamped to their zoom range: above
max_zoom the viewer over-zooms tiles it already has or fetches the
max_zoom parent; below min_zoom it shows nothing.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

WIDTH, HEIGHT = 1400, 900
TILE = 512
CENTER = (-72.925, 41.31)  # New Haven Green, roughly


@dataclass(frozen=True)
class View:
    name: str
    lon: float
    lat: float
    zoom: int


def world_px(lon: float, lat: float, z: int) -> tuple[float, float]:
    size = TILE * 2**z
    x = (lon + 180) / 360 * size
    s = math.sin(math.radians(lat))
    y = (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * size
    return x, y


def lonlat(x: float, y: float, z: int) -> tuple[float, float]:
    size = TILE * 2**z
    lon = x / size * 360 - 180
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / size))))
    return lon, lat


def tiles_in_view(v: View) -> list[tuple[int, int, int]]:
    cx, cy = world_px(v.lon, v.lat, v.zoom)
    n = 2**v.zoom
    x0, x1 = math.floor((cx - WIDTH / 2) / TILE), math.floor((cx + WIDTH / 2 - 1e-9) / TILE)
    y0, y1 = math.floor((cy - HEIGHT / 2) / TILE), math.floor((cy + HEIGHT / 2 - 1e-9) / TILE)
    return [(v.zoom, x % n, y) for y in range(max(y0, 0), min(y1, n - 1) + 1) for x in range(x0, x1 + 1)]


def views(top: int = 12, floor: int = 0) -> list[View]:
    lon, lat = CENTER
    zf = lambda z: max(z, floor, 0)
    out = [View("load", lon, lat, zf(top - 4))]
    out += [View(f"zoom-in-{i}", lon, lat, zf(top - 4 + i)) for i in range(1, 5)]
    x, y = world_px(lon, lat, top)
    for i in range(1, 7):
        plon, plat = lonlat(x + 350 * i, y, top)
        out.append(View(f"pan-{i}", plon, plat, top))
    flon, flat = lonlat(x + 350 * 6, y, top)
    out.append(View("zoom-out", flon, flat, zf(top - 2)))
    return out


def clamp(tile: tuple[int, int, int], min_zoom: int, max_zoom: int) -> tuple[int, int, int] | None:
    z, x, y = tile
    if z < min_zoom:
        return None
    while z > max_zoom:
        z, x, y = z - 1, x // 2, y // 2
    return z, x, y


@dataclass
class Step:
    name: str
    view: View
    tiles: list[tuple[int, int, int]]  # new tiles to fetch in this step


def steps(min_zoom: int = 0, max_zoom: int = 12) -> list[Step]:
    seen: set[tuple[int, int, int]] = set()
    out = []
    for v in views(max_zoom, min_zoom):
        new = []
        for t in tiles_in_view(v):
            c = clamp(t, min_zoom, max_zoom)
            if c is not None and c not in seen:
                seen.add(c)
                new.append(c)
        out.append(Step(v.name, v, new))
    return out


def sample_tiles(min_zoom: int, max_zoom: int, margin: int = 1) -> list[tuple[int, int, int]]:
    """Every tile the path shows (clamped to the zoom range), plus `margin` tiles around each view."""
    out: set[tuple[int, int, int]] = set()
    for v in views(max_zoom, min_zoom):
        ts = tiles_in_view(v)
        z = ts[0][0]
        n = 2**z
        xs, ys = [t[1] for t in ts], [t[2] for t in ts]
        # unwrap x around the antimeridian-free New Haven view
        x0, x1, y0, y1 = min(xs) - margin, max(xs) + margin, max(min(ys) - margin, 0), min(max(ys) + margin, n - 1)
        for x in range(x0, x1 + 1):
            for y in range(y0, y1 + 1):
                c = clamp((z, x % n, y), min_zoom, max_zoom)
                if c is not None:
                    out.add(c)
    return sorted(out)


def tile_bounds_3857(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    """Web Mercator bbox (minx, miny, maxx, maxy) in metres."""
    r = 20037508.342789244
    size = 2 * r / 2**z
    return -r + x * size, r - (y + 1) * size, -r + (x + 1) * size, r - y * size


if __name__ == "__main__":
    import sys

    lo, hi = (int(v) for v in (sys.argv[1:3] if len(sys.argv) > 2 else (0, 12)))
    for s in steps(lo, hi):
        print(f"{s.name:12s} z{s.view.zoom:<2d} {len(s.tiles):3d} new tiles")
    print("total", sum(len(s.tiles) for s in steps(lo, hi)))
