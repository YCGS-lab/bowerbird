"""The projected NAD83 CRSs of OGC API - Maps: Connecticut's state plane and UTM.

Plain formulas on the GRS 80 ellipsoid, because the router Lambda has no PROJ. They agree with PROJ to well
under a millimeter (tests/test_projections.py). Longitudes and latitudes are NAD83's: nothing here changes
the datum (docs/tiler/single-api.md, "Datums").
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

Box = tuple[float, float, float, float]
A, F = 6378137.0, 1 / 298.257222101  # GRS 80
E = math.sqrt(F * (2 - F))
FT_US = 1200 / 3937  # US survey foot (m)


def _conformal(lat: float) -> float:
    """tan of the conformal latitude (radians in)."""
    s = math.sin(lat)
    return math.sinh(math.asinh(math.tan(lat)) - E * math.atanh(E * s))


def _geodetic(t: float) -> float:
    """The latitude (radians) whose `_conformal` is t."""
    psi, lat = math.asinh(t), math.atan(t)
    for _ in range(8):
        lat = math.atan(math.sinh(psi + E * math.atanh(E * math.sin(lat))))
    return lat


# region lcc
@dataclass(frozen=True)
class Lambert:
    """Lambert conformal conic with two standard parallels; degrees, and false origin in units of `unit` m."""

    area: Box  # longitudes and latitudes it is used for
    unit: float
    lon0: float
    lat0: float
    lat1: float
    lat2: float
    x0: float
    y0: float

    def _cone(self) -> tuple[float, float, float]:
        def m(lat: float) -> float:
            return math.cos(lat) / math.sqrt(1 - (E * math.sin(lat)) ** 2)

        p0, p1, p2 = (math.radians(v) for v in (self.lat0, self.lat1, self.lat2))
        n = math.log(m(p1) / m(p2)) / (math.asinh(_conformal(p2)) - math.asinh(_conformal(p1)))
        c = A / self.unit * m(p1) / n * math.exp(n * math.asinh(_conformal(p1)))
        return n, c, c * math.exp(-n * math.asinh(_conformal(p0)))

    def forward(self, lon: float, lat: float) -> tuple[float, float]:
        n, c, r0 = self._cone()
        r, th = c * math.exp(-n * math.asinh(_conformal(math.radians(lat)))), n * math.radians(lon - self.lon0)
        return self.x0 + r * math.sin(th), self.y0 + r0 - r * math.cos(th)

    def inverse(self, x: float, y: float) -> tuple[float, float]:
        n, c, r0 = self._cone()
        dx, dy = x - self.x0, r0 - (y - self.y0)
        lat = _geodetic(math.sinh(math.log(c / math.hypot(dx, dy)) / n))
        return self.lon0 + math.degrees(math.atan2(dx, dy)) / n, math.degrees(lat)


# endregion lcc


# region utm
_N = F / (2 - F)
_RADIUS = A / (1 + _N) * (1 + _N**2 / 4 + _N**4 / 64)
_ALPHA = (_N / 2 - 2 * _N**2 / 3 + 5 * _N**3 / 16 + 41 * _N**4 / 180, 13 * _N**2 / 48 - 3 * _N**3 / 5 + 557 * _N**4 / 1440,
          61 * _N**3 / 240 - 103 * _N**4 / 140, 49561 * _N**4 / 161280)
_BETA = (_N / 2 - 2 * _N**2 / 3 + 37 * _N**3 / 96 - _N**4 / 360, _N**2 / 48 + _N**3 / 15 - 437 * _N**4 / 1440,
         17 * _N**3 / 480 - 37 * _N**4 / 840, 4397 * _N**4 / 161280)


@dataclass(frozen=True)
class Utm:
    """Universal transverse Mercator, northern hemisphere (Krueger's series)."""

    zone: int
    unit: float = 1.0

    @property
    def lon0(self) -> float:
        return self.zone * 6 - 183.0

    @property
    def area(self) -> Box:  # the zone and a degree on either side: images at its edges reach over them
        return (self.lon0 - 4, 0.0, self.lon0 + 4, 84.0)

    def forward(self, lon: float, lat: float) -> tuple[float, float]:
        t, dl = _conformal(math.radians(lat)), math.radians(lon - self.lon0)
        xi, eta = math.atan2(t, math.cos(dl)), math.asinh(math.sin(dl) / math.hypot(t, math.cos(dl)))
        x = eta + sum(a * math.cos(2 * j * xi) * math.sinh(2 * j * eta) for j, a in enumerate(_ALPHA, 1))
        y = xi + sum(a * math.sin(2 * j * xi) * math.cosh(2 * j * eta) for j, a in enumerate(_ALPHA, 1))
        return 500000 + 0.9996 * _RADIUS * x, 0.9996 * _RADIUS * y

    def inverse(self, x: float, y: float) -> tuple[float, float]:
        xi, eta = y / (0.9996 * _RADIUS), (x - 500000) / (0.9996 * _RADIUS)
        u = xi - sum(b * math.sin(2 * j * xi) * math.cosh(2 * j * eta) for j, b in enumerate(_BETA, 1))
        v = eta - sum(b * math.cos(2 * j * xi) * math.sinh(2 * j * eta) for j, b in enumerate(_BETA, 1))
        lat = _geodetic(math.sin(u) / math.hypot(math.sinh(v), math.cos(u)))
        return self.lon0 + math.degrees(math.atan2(math.sinh(v), math.cos(u))), math.degrees(lat)


# endregion utm

Projection = Lambert | Utm
PROJECTIONS: dict[int, Projection] = {
    # NAD83(2011) / Connecticut (ftUS); the area is the state and some 50 km around it
    6434: Lambert((-74.4, 40.4, -71.2, 42.6), FT_US, -72.75, 40 + 50 / 60, 41 + 52 / 60, 41.2, 1_000_000, 500_000),
    **{26900 + zone: Utm(zone) for zone in range(10, 20)},  # NAD83 / UTM: the contiguous United States
}


# region boxes
def _envelope(box: Box, f: Callable[[float, float], tuple[float, float]], steps: int = 20) -> Box:
    """The box around a box's edges, once projected (they are curves then)."""
    w, s, e, n = box
    at = [k / steps for k in range(steps + 1)]
    points = [f(x, y) for k in at for x, y in ((w + k * (e - w), s), (w + k * (e - w), n),
                                               (w, s + k * (n - s)), (e, s + k * (n - s)))]
    xs, ys = zip(*points, strict=True)
    return min(xs), min(ys), max(xs), max(ys)


def to_lonlat(epsg: int, box: Box) -> Box:
    return _envelope(box, PROJECTIONS[epsg].inverse)


def from_lonlat(epsg: int, box: Box) -> Box | None:
    """The projected box around a lon/lat one, or around its part in the projection's area (None: no part)."""
    p = PROJECTIONS[epsg]
    w, s, e, n = (max(box[0], p.area[0]), max(box[1], p.area[1]), min(box[2], p.area[2]), min(box[3], p.area[3]))
    return _envelope((w, s, e, n), p.forward) if w <= e and s <= n else None


# endregion boxes
