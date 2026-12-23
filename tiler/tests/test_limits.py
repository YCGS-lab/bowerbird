"""Request limits of the public API (limits.py): the raw endpoints and the OGC dispatcher."""

import datetime as dt

import pytest
from fastapi.testclient import TestClient
from ogc_fakes import Outside

from ycgs_titiler import limits as L
from ycgs_titiler.main import create_app
from ycgs_titiler.ogc import mapquery as Q
from ycgs_titiler.ogc import products as P
from ycgs_titiler.ogc import router as R
from ycgs_titiler.presets import catalog
from ycgs_titiler.settings import settings


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(settings, "features", "ogc")
    monkeypatch.setattr(settings, "origin_verify", None)
    monkeypatch.setattr(settings, "pmtiles_index", None)
    monkeypatch.setattr(R, "pc_search", lambda body: "search123")
    monkeypatch.delenv("YCGS_DEPLOYMENT", raising=False)
    monkeypatch.delenv("YCGS_UPSTREAM_MODE", raising=False)
    return TestClient(create_app(), follow_redirects=False)


def raw_ok(path: str, **query) -> None:
    L.check_raw(path, list(query.items()))


def raw_err(path: str, status: int = 400, **query) -> str:
    with pytest.raises(L.LimitError) as e:
        L.check_raw(path, list(query.items()))
    assert e.value.status == status
    return e.value.detail


# region raw
def test_raw_tile_indices():
    raw_ok("/cmr/rasterio/tiles/WebMercatorQuad/10/300/380.png")
    assert "zoom" in raw_err("/cmr/rasterio/tiles/WebMercatorQuad/300000000/1/1.png")
    assert "x and y" in raw_err("/cog/tiles/WebMercatorQuad/3/8/1.png")
    raw_ok("/cog/tiles/WGS1984Quad/3/15/1.png")  # other tile matrices: zoom only
    assert "tilesize" in raw_err("/cog/tiles/WebMercatorQuad/3/1/1@4x.png", tilesize="1024")
    raw_ok("/cog/tiles/WebMercatorQuad/3/1/1@2x.png", tilesize="512")


def test_raw_preset_zooms_are_404():
    ds = catalog().datasets["nisar-gcov"]
    raw_ok(f"/datasets/nisar-gcov/hh/tiles/WebMercatorQuad/{ds.minzoom - 1}/0/0.png")
    raw_ok(f"/datasets/nisar-gcov/hh/tiles/WebMercatorQuad/{ds.maxzoom + 2}/0/0.png")
    raw_err(f"/datasets/nisar-gcov/hh/tiles/WebMercatorQuad/{ds.minzoom - 2}/0/0.png", status=404)
    raw_err(f"/datasets/nisar-gcov/hh/tiles/WebMercatorQuad/{ds.maxzoom + 3}/0/0.png", status=404)


def test_raw_image_sizes():
    raw_ok("/cog/bbox/-73,41,-72,42/2048x1024.png")
    assert "pixels" in raw_err("/cog/bbox/-73,41,-72,42/4096x1024.png")
    assert "max_size" in raw_err("/xarray/preview.png", max_size="5000")
    raw_ok("/xarray/preview.png", max_size="1024")


def test_raw_preset_bbox_must_not_be_coarse():
    raw_ok("/datasets/nisar-gcov/hh/bbox/-73.0,41.2,-72.8,41.4/512x512.png")
    assert "zoom in" in raw_err("/datasets/nisar-gcov/hh/bbox/-180,-80,180,80/2048x1024.png")


def test_raw_datetimes():
    raw_ok("/cmr/rasterio/tiles/WebMercatorQuad/10/300/380.png", temporal="2024-01-01T00:00:00Z/2024-12-31T00:00:00Z")
    assert "at most 366" in raw_err("/cmr/rasterio/tiles/WebMercatorQuad/10/300/380.png",
                                    temporal="2000-01-01/2020-01-01")
    assert "start before" in raw_err("/datasets/hls-l30/truecolor/tiles/WebMercatorQuad/10/300/380.png",
                                     datetime="2024-06-01/2024-05-01")
    assert "open-ended" in raw_err("/cmr/rasterio/tiles/WebMercatorQuad/10/300/380.png", datetime="../2024-01-01")
    assert "between" in raw_err("/datasets/era5-land-t2m/celsius/tiles/WebMercatorQuad/3/2/2.png", datetime="1800-01-01")
    assert "bad datetime" in raw_err("/datasets/era5-land-t2m/celsius/tiles/WebMercatorQuad/3/2/2.png", datetime="soon")
    # A preset's own window (NISAR: 90 days, as the website)
    nisar = "/datasets/nisar-gcov/hh/tiles/WebMercatorQuad/10/300/380.png"
    raw_ok(nisar, datetime="2026-09-01T00:00:00Z/2026-11-29T23:59:59Z")
    assert "at most 90" in raw_err(nisar, datetime="2026-01-01/2026-12-01")


def test_raw_items_and_full_reads():
    t = "/cmr/rasterio/tiles/WebMercatorQuad/10/300/380.png"
    raw_ok(t, items_limit="100")
    assert "items_limit" in raw_err(t, items_limit="5000")
    assert "need a datetime" in raw_err(t, exitwhenfull="false")
    raw_ok(t, exitwhenfull="false", datetime="2024-01-01/2024-03-01")


def test_limits_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("YCGS_LIMIT_MAX_PIXELS", "512")
    monkeypatch.setenv("YCGS_LIMIT_MAX_WINDOW_DAYS", "30")
    assert L.limits().max_pixels == 512
    raw_err("/cog/bbox/-73,41,-72,42/1024x1024.png")
    raw_err("/cmr/rasterio/tiles/WebMercatorQuad/10/300/380.png", datetime="2024-01-01/2024-03-01")


def test_middleware_answers_raw_limits(client):
    r = client.get("/cog/tiles/WebMercatorQuad/300000000/1/1.png?url=https://data.chc.ucsb.edu/products/CHIRPS/x.tif")
    assert r.status_code == 400 and r.headers["cache-control"] == "no-store" and "zoom" in r.json()["detail"]
    r = client.get("/datasets/nisar-gcov/hh/tiles/WebMercatorQuad/2/1/1.png")
    assert r.status_code == 404 and "max-age=86400" in r.headers["cache-control"]


# endregion raw


# region ogc
def test_ogc_tile_indices(client):
    assert client.get("/xyz/landsat-truecolor/300000000/1/1.png").status_code == 400
    assert client.get("/xyz/landsat-truecolor/3/8/1.png").status_code == 400
    assert client.get("/xyz/landsat-truecolor/3/1/1.png").status_code in (204, 302)  # outside providers: any zoom


def test_ogc_rendered_products_near_their_zooms(client, monkeypatch):
    monkeypatch.setenv("YCGS_DEPLOYMENT", "noaa")
    p = P.get("goes-lst")
    r = client.get(f"/xyz/goes-lst/{p.min_zoom - 2}/1/1.png")
    assert r.status_code == 404 and r.headers["cache-control"] == R.CACHE_EMPTY
    assert client.get(f"/xyz/goes-lst/{p.max_zoom + 3}/0/0.png").status_code == 404


def test_ogc_datetimes():
    landsat, nisar, goes = P.get("landsat-truecolor"), P.get("nisar-hh"), P.get("goes-lst")
    assert P.period(landsat, "2024-01-01/2024-12-31") is not None
    for bad, msg in [("2020-01-01/2024-12-31", "at most 366"), ("2024-06-01/2024-05-01", "start before")]:
        with pytest.raises(P.ProductError, match=msg):
            P.period(landsat, bad)
    with pytest.raises(P.ProductError, match="at most 90"):
        P.period(nisar, "2026-01-01/2026-12-01")
    with pytest.raises(P.ProductError, match="not an interval"):
        P.period(goes, "2026-06-03T00:00:00Z/2026-06-04T00:00:00Z")
    # Exactly one time step is a single step (the PMTiles builder passes Period.key)
    one = P.period(goes, "2026-06-03T18:00:00Z")
    assert P.period(goes, one.key) == one
    with pytest.raises(P.ProductError, match="between"):
        P.period(landsat, "1850-01-01")
    future = (dt.datetime.now(dt.UTC) + dt.timedelta(days=30)).strftime("%Y-%m-%d")
    with pytest.raises(P.ProductError, match="between"):
        P.period(landsat, future)


def test_ogc_maps(client, monkeypatch):
    monkeypatch.setenv("YCGS_DEPLOYMENT", "nasa")
    monkeypatch.setattr(R, "_client", Outside().client())
    r = client.get("/collections/nisar-hh/map?bbox=-180,-80,180,80&width=2048&height=1024")
    assert r.status_code == 400 and "zoom in" in r.json()["detail"]
    r = client.get("/collections/3dep-hillshade/map?bbox=-73.05,41.25,-72.79,41.36&width=4096&height=1024")
    assert r.status_code == 413 and "2048" in r.json()["detail"]
    # Outside providers render the area themselves: no resolution limit
    r = client.get("/collections/3dep-hillshade/map?bbox=-100,30,-80,45&width=1024&height=1024")
    assert r.status_code == 200


@pytest.mark.parametrize("pid", [pid for pid, p in P.products().items() if "tiler" in p.providers])
def test_dispatcher_rewrites_pass_the_tilers_limits(pid):
    """What the dispatcher hands the tiler (in-process or through the router) must pass the raw limits:
    the default time and window, every zoom the dispatcher serves, and the coarsest map."""
    p = P.get(pid)
    lim = L.limits()
    query = {"provider": "tiler"}
    if p.window:
        start = P._parse(p.time["default"])
        query.update(datetime=f"{P.iso(start)}/{P.iso(start + dt.timedelta(days=p.window['max_days']))}",
                     pixel_selection="median")
    per = P.period(p, query.get("datetime"))
    opts = P.Options.from_query(query)
    cfg = P.variant(p, p.providers["tiler"], per)
    for z in (max(p.min_zoom - lim.zoom_below, 0), p.max_zoom + lim.zoom_above):
        t = P.tiler_target(p, cfg, per, "tile", f"{z}/0/0", "png", opts)
        L.check_raw(t.path, list(t.params))
    span = 2 * P.R / P.TILE / 2 ** max(p.min_zoom - lim.zoom_below, 0) * 1024
    bbox = (-span / 2, -span / 2, span / 2, span / 2)
    R.check_map_limits(p, Q.MapRequest(Q.EPSG3857, bbox, 1024, 1024), query)
    t = P.tiler_target(p, cfg, per, "map", f"{','.join(f'{v:.3f}' for v in bbox)}/1024x1024", "png", opts)
    L.check_raw(t.path, list(t.params))


# endregion ogc
