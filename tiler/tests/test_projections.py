"""ogc/projections.py (the router has no PROJ) against PROJ."""

import numpy as np
import pyproj
import pytest

from ycgs_titiler.ogc import projections as J


@pytest.mark.parametrize("epsg", J.PROJECTIONS)
def test_agrees_with_proj(epsg):
    p = J.PROJECTIONS[epsg]
    # NAD83's own longitudes and latitudes: no datum step
    proj = pyproj.Transformer.from_crs(pyproj.CRS.from_epsg(epsg).geodetic_crs, epsg, always_xy=True)
    w, s, e, n = p.area
    if epsg != 6434:
        s, n = 24.0, 50.0
    for lon in np.linspace(w, e, 9):
        for lat in np.linspace(s, n, 9):
            want = proj.transform(lon, lat)
            got = p.forward(lon, lat)
            assert np.hypot(got[0] - want[0], got[1] - want[1]) * p.unit < 1e-4  # 0.1 mm
            back = p.inverse(*want)
            assert np.hypot(back[0] - lon, back[1] - lat) * 111_000 < 1e-4


def test_boxes():
    box = (-73.05, 41.2, -72.8, 41.4)
    t = pyproj.Transformer.from_crs(6318, 6434, always_xy=True)
    assert J.from_lonlat(6434, box) == pytest.approx(t.transform_bounds(*box, densify_pts=21), abs=0.1)
    x0, y0, x1, y1 = J.from_lonlat(26918, box)
    w, s, e, n = J.to_lonlat(26918, (x0, y0, x1, y1))
    assert w < box[0] and s < box[1] and e > box[2] and n > box[3]  # envelopes only grow
    assert J.from_lonlat(6434, (-122.0, 47.0, -121.0, 48.0)) is None  # Seattle
    assert J.from_lonlat(6434, (-125.0, 24.0, -66.0, 50.0)) == J.from_lonlat(6434, J.PROJECTIONS[6434].area)
