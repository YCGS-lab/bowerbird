"""OGC API - Maps, Tiles and Common: the requirements behind every class /conformance lists, for every kind
of provider, with fake providers whose colors tell where a pixel belongs (ogc_fakes.py)."""

import importlib
import io
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import numpy as np
import pyproj
import pytest
import rasterio
from fastapi.testclient import TestClient
from ogc_fakes import Outside, TilerLambda, misplaced
from ogc_fakes import R as HALF
from PIL import Image

from ycgs_titiler.ogc import imaging as I
from ycgs_titiler.ogc import mapquery as Q
from ycgs_titiler.ogc import maps as M
from ycgs_titiler.ogc import products as P

BBOX = (-73.05, 41.2, -72.8, 41.4)
BOX = "bbox=" + ",".join(map(str, BBOX))
CRS84 = "http://www.opengis.net/def/crs/OGC/1.3/CRS84"
E4326 = "http://www.opengis.net/def/crs/EPSG/0/4326"
E3857 = "http://www.opengis.net/def/crs/EPSG/0/3857"
# one collection per way of rendering
ESRI, TILER, PC, GIBS = "ct-ortho-truecolor", "nisar-hh", "landsat-truecolor", "smap-rootzone"
MAPS = [ESRI, TILER, PC]
MAGIC = {"png": "png", "jpg": "jpg", "webp": "webp", "tif": "tif", "cog": "tif"}


class Api:
    def __init__(self, client, outside, tiler, rh):
        self.client, self.outside, self.tiler, self.rh = client, outside, tiler, rh

    def get(self, url, **kw):
        return self.client.get(url, **kw)

    def map(self, pid, query="", status=200, **kw):
        r = self.get(f"/collections/{pid}/map?{query}", **kw)
        assert r.status_code == status, r.text[:300]
        return r


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv("YCGS_TILER_FUNCTION", "tiler:live")
    monkeypatch.setenv("YCGS_UPSTREAM_MODE", "proxy")
    for k in ("YCGS_DEPLOYMENT", "YCGS_PMTILES_INDEX", "YCGS_ORIGIN_VERIFY"):
        monkeypatch.delenv(k, raising=False)
    import ycgs_titiler.router_handler as rh

    rh = importlib.reload(rh)
    outside, tiler = Outside(), TilerLambda()
    monkeypatch.setattr(rh, "_lambda", tiler)
    monkeypatch.setattr(rh.R, "_client", outside.client())
    monkeypatch.setattr(rh.R, "pc_search", lambda body: "search123")
    monkeypatch.setattr(M, "CACHE", M.TileCache())
    return Api(TestClient(rh.app, follow_redirects=False), outside, tiler, rh)


def image(r) -> Image.Image:
    return Image.open(io.BytesIO(r.content))


def numbers(header: str) -> list[float]:
    return [float(v) for v in header.split(",")]


def degrees_per_pixel(bbox, width) -> float:
    return (bbox[2] - bbox[0]) / width


# region core
@pytest.mark.parametrize("pid", MAPS)
def test_core_default_response(api, pid):
    """200, CRS84, with Content-Crs, Content-Bbox and (dated collections) Content-Datetime."""
    r = api.map(pid, BOX)
    assert r.headers["content-type"] == "image/png" and I.sniff(r.content) == "png"
    assert r.headers["content-crs"] == f"<{CRS84}>"
    assert numbers(r.headers["content-bbox"]) == pytest.approx(BBOX)
    assert r.headers["content-datetime"] == {ESRI: "2023", TILER: "2026-07-17", PC: "2024-08-27"}[pid]
    assert misplaced(image(r), BBOX, 4326) <= 2 * degrees_per_pixel(BBOX, 1024) + 0.0005


def test_core_undated_collections_have_no_time(api):
    assert "content-datetime" not in api.map("aster-elevation", BOX).headers


@pytest.mark.parametrize("pid", list(P.products()))
def test_core_every_collection_with_a_map_link_has_a_map(api, pid):
    links = api.get(f"/collections/{pid}").json()["links"]
    has_link = any(k["rel"].endswith("/map") for k in links)
    p = P.get(pid)
    assert has_link == (p.default_provider != "xyz")
    if has_link:  # nothing given: a default view
        r = api.map(pid)
        assert max(image(r).size) == 1024
    else:
        api.map(pid, BOX, status=501)


def test_core_unknown_or_repeated_parameters(api):
    assert "nope" in api.map(ESRI, BOX + "&nope=1", status=400).json()["detail"]
    api.map(ESRI, BOX + "&width=10&width=20", status=400)
    assert api.get(f"/collections/{ESRI}/map/tiles/WebMercatorQuad512/16/24506/19490?nope=1").status_code == 400
    assert api.get(f"/xyz/{ESRI}/16/19490/24506.png?nope=1").status_code == 200  # /xyz stays lenient


# endregion core


# region formats
@pytest.mark.parametrize("fmt", list(MAGIC))
@pytest.mark.parametrize("pid", [*MAPS, GIBS])
def test_formats_are_what_was_asked_for(api, pid, fmt):
    query = f"{BOX}&width=200&f={fmt}" + ("&provider=gibs" if pid == GIBS else "")
    r = api.map(pid, query)
    assert I.sniff(r.content) == MAGIC[fmt] and r.headers["content-type"] == I.MEDIA_TYPES[fmt]
    assert image(r).size[0] == 200
    tile = {ESRI: "16/19490/24506", TILER: "11/609/765", PC: "11/609/765", GIBS: "3/2/2"}[pid]
    z, x, y = tile.split("/")
    q = "provider=gibs" if pid == GIBS else ""
    if fmt != "cog":
        r = api.get(f"/xyz/{pid}/{tile}.{fmt}?{q}")
        assert r.status_code == 200 and I.sniff(r.content) == MAGIC[fmt], r.text[:200]
    r = api.get(f"/collections/{pid}/map/tiles/WebMercatorQuad512/{z}/{y}/{x}?f={fmt}&{q}")
    assert r.status_code == 200 and I.sniff(r.content) == MAGIC[fmt]
    assert r.headers["content-type"].startswith(I.MEDIA_TYPES[fmt])


def test_format_png_of_a_service_that_prefers_jpeg(api):
    """The website's tiles keep the service's choice; a format asked for is the format sent."""
    assert I.sniff(api.get(f"/xyz/{ESRI}/16/19490/24506").content) == "jpg"
    assert I.sniff(api.get(f"/xyz/{ESRI}/16/19490/24506.png").content) == "png"
    assert I.sniff(api.map(ESRI, BOX + "&f=png").content) == "png"


@pytest.mark.parametrize("accept,fmt", [
    ("image/jpeg", "jpg"), ("image/tiff", "tif"), ("image/webp;q=0.5, image/png", "png"), ("*/*", "png"), ("", "png"),
    ("image/tiff; application=geotiff; profile=cloud-optimized", "cog"),
    ("text/html,application/xhtml+xml,image/avif,image/webp,*/*;q=0.8", "png"),  # a browser's address bar
    ("image/avif,image/webp,image/apng,image/*,*/*;q=0.8", "png"),  # an <img>
])
def test_format_negotiation(api, accept, fmt):
    r = api.map(ESRI, BOX + "&width=64", headers={"accept": accept})
    assert r.headers["content-type"] == I.MEDIA_TYPES[fmt] and "Accept" in r.headers["vary"]


def test_format_errors(api):
    api.map(ESRI, BOX + "&f=gif", status=400)
    api.map(ESRI, BOX, status=406, headers={"accept": "application/pdf"})
    # f wins over Accept
    assert I.sniff(api.map(ESRI, BOX + "&f=jpg", headers={"accept": "image/tiff"}).content) == "jpg"


def test_jpeg_is_passed_on_when_final_and_flattened_when_not(api):
    r = api.map(ESRI, BOX + "&width=64&f=jpg")
    assert "format=jpgpng" in api.outside.log[-1]
    sent = api.outside(httpx.Request("GET", api.outside.log[-1])).content
    assert r.content == sent  # the provider's own bytes: compressed once
    api.outside.gap = lambda lon, lat: lon < -72.925
    im = image(api.map(ESRI, BOX + "&width=64&f=jpg"))
    assert min(im.getpixel((5, 5))) > 250  # gaps are white, not black
    im = image(api.map(ESRI, BOX + "&width=64&f=jpg&bgcolor=red"))
    red = im.getpixel((5, 5))
    assert red[0] > 240 and red[1] < 15


def test_png_is_passed_on_when_final(api):
    r = api.map(TILER, BOX + "&width=128&crs=[EPSG:3857]")
    ev = {"rawPath": api.tiler.events[-1]["rawPath"], "rawQueryString": api.tiler.events[-1]["rawQueryString"]}
    out = json.loads(api.tiler.invoke("f", json.dumps(ev))["Payload"].read())
    import base64

    assert base64.b64decode(out["body"]) == r.content
    assert r.headers["cache-control"] == "public, max-age=60"  # the tiler's own


def test_no_error_page_is_passed_on(api):
    api.outside.fail = lambda url: httpx.Response(502, text="<html>Bad Gateway</html>")
    r = api.map(ESRI, BOX, status=502)
    assert r.headers["content-type"] == "application/json" and r.headers["cache-control"] == "no-store"
    assert len(api.outside.log) == 2  # asked once more


# endregion formats


# region geotiff
@pytest.mark.parametrize("crs,epsg", [(CRS84, 4326), (E4326, 4326), (E3857, 3857)])
@pytest.mark.parametrize("pid", MAPS)
def test_geotiff_is_georeferenced(api, pid, crs, epsg):
    r = api.map(pid, f"{BOX}&width=300&f=tif&crs={crs}")
    with rasterio.MemoryFile(r.content) as mem, mem.open() as ds:
        assert ds.crs.to_epsg() == epsg and ds.width == 300
        assert ds.dtypes == ("uint8",) * 4 and ds.profile["compress"] == "deflate"
        assert [c.name for c in ds.colorinterp] == ["red", "green", "blue", "alpha"]
        assert ds.overviews(1) == [] and not ds.is_tiled
        want = BBOX if epsg == 4326 else Q.convert(BBOX, Q.CRS84, Q.EPSG3857)
        assert tuple(ds.bounds) == pytest.approx(want, rel=1e-9)
        im = Image.fromarray(np.moveaxis(ds.read(), 0, -1), "RGBA")
    assert misplaced(im, want, epsg) <= 2 * degrees_per_pixel(BBOX, 300) + 0.0005
    assert image(r).mode == "RGBA"  # a plain image reader's view
    assert f'filename="{pid}.tif"' in r.headers["content-disposition"]


def test_geotiff_of_a_tile(api):
    r = api.get(f"/xyz/{PC}/11/609/765.tif")
    with rasterio.MemoryFile(r.content) as mem, mem.open() as ds:
        assert ds.crs.to_epsg() == 3857 and tuple(ds.bounds) == pytest.approx(P.tile_bbox(11, 609, 765))


COG_WAYS = [
    ("f=cog", {}),
    ("", {"accept": "image/tiff; application=geotiff; profile=cloud-optimized"}),
    ("", {"accept": "image/tiff; application=geotiff", "accept-profile": f"<{I.COG_PROFILE}>"}),
]


@pytest.mark.parametrize("query,headers", COG_WAYS)
def test_cog(api, query, headers):
    r = api.map(ESRI, f"{BOX}&width=1500&{query}", headers=headers)
    assert r.headers["content-type"] == "image/tiff; application=geotiff; profile=cloud-optimized"
    assert r.headers["content-profile"] == f"<{I.COG_PROFILE}>" and 'rel="profile"' in r.headers["link"]
    assert "Accept-Profile" in r.headers["vary"]
    with rasterio.MemoryFile(r.content) as mem, mem.open() as ds:
        assert ds.is_tiled and ds.block_shapes[0] == (512, 512) and ds.overviews(1) == [2, 4]
    again = api.map(ESRI, f"{BOX}&width=1500&{query}", headers=headers)
    assert again.content == r.content and again.headers["etag"] == r.headers["etag"]  # range requests


def test_cog_and_tiff_parameters(api):
    def tif(query, f="tif"):
        r = api.map(ESRI, f"{BOX}&width=1000&f={f}&{query}")
        with rasterio.MemoryFile(r.content) as mem, mem.open() as ds:
            return ds.profile | {"overviews": ds.overviews(1)}

    assert tif("overview-count=2")["overviews"] == [2, 4]
    assert tif("overview-count=3", "cog")["overviews"] == [2, 4, 8]
    t = tif("tiling=true&tile-width=256&tile-height=128")
    assert (t["blockxsize"], t["blockysize"]) == (256, 128)
    assert "compress" not in tif("compression=none") and tif("interleave=band")["interleave"] == "band"
    for bad in ("tile-width=256", "tiling=true&tile-width=100", "overview-count=-1", "compression=lzw",
                "predictor=horizontal&compression=none", "tiling=maybe"):
        api.map(ESRI, f"{BOX}&f=tif&{bad}", status=400)
    for bad in ("tiling=false", "overview-count=0"):
        api.map(ESRI, f"{BOX}&f=cog&{bad}", status=400)
    api.map(ESRI, f"{BOX}&f=png&tiling=true", status=400)


# endregion geotiff


# region crs
@pytest.mark.parametrize("name", ["{}", "[{}]"])
@pytest.mark.parametrize("pid", [*MAPS, GIBS])
def test_crs(api, pid, name):
    extra = "&provider=gibs&bbox=-80,35,-70,45" if pid == GIBS else "&" + BOX
    box = (-80, 35, -70, 45) if pid == GIBS else BBOX
    for curie, uri in (("OGC:CRS84", CRS84), ("EPSG:4326", E4326), ("EPSG:3857", E3857)):
        values = {name.format(curie), uri, uri.replace("http:", "https:")}
        for crs in values:
            r = api.map(pid, f"width=256&crs={crs}{extra}")
            assert r.headers["content-crs"] == f"<{uri}>"
            got = numbers(r.headers["content-bbox"])
            if uri == E4326:  # latitude first
                got = [got[1], got[0], got[3], got[2]]
            epsg = 3857 if uri == E3857 else 4326
            assert got == pytest.approx(box if epsg == 4326 else Q.convert(box, Q.CRS84, Q.EPSG3857), rel=1e-9)
            assert misplaced(image(r), got, epsg) <= 2 * degrees_per_pixel(box, 256) + 0.0005


def test_crs_of_the_request(api):
    same = [BOX, "bbox=41.2,-73.05,41.4,-72.8&bbox-crs=[EPSG:4326]",
            "bbox=" + ",".join(map(repr, Q.convert(BBOX, Q.CRS84, Q.EPSG3857))) + f"&bbox-crs={E3857}",
            "subset=Lat(41.2:41.4),Lon(-73.05:-72.8)", "subset=Lat(41.2:41.4)&subset=Lon(-73.05:-72.8)",
            f"subset=Lat(41.2:41.4),Lon(-73.05:-72.8)&subset-crs={E4326}",
            "bbox=-73.05,41.2,0,-72.8,41.4,100"]  # with heights
    for q in same:
        r = api.map(ESRI, q)
        assert numbers(r.headers["content-bbox"]) == pytest.approx(BBOX), q
    for bad in ("crs=EPSG:2234", "bbox-crs=nope"):
        api.map(ESRI, f"{BOX}&{bad}", status=400)
    api.map(ESRI, "bbox-crs=nope&center=-72.9,41.3")  # ignored without its parameter


# endregion crs


# region nad83
NAIP, DEP = "naip-truecolor", "3dep-elevation"
URI = "http://www.opengis.net/def/crs/EPSG/0/{}"
FT = 1200 / 3937


def box_in(epsg, lon=-72.92, lat=41.31, side=1000.0):
    """A box of `side` meters around a place, on whole units of the CRS."""
    x, y = pyproj.Transformer.from_crs(6318, epsg, always_xy=True).transform(lon, lat)
    half = round(side / 2 / (FT if epsg == 6434 else 1))
    return (round(x) - half, round(y) - half, round(x) + half, round(y) + half)


def ask(epsg, box, **kw):
    return "&".join([f"crs=EPSG:{epsg}", f"bbox-crs=EPSG:{epsg}", "bbox=" + ",".join(map(str, box)),
                     *(f"{k}={v}" for k, v in kw.items())])


@pytest.mark.parametrize("pid", [ESRI, "ct-ortho-cir", "ct-lidar-hillshade"])
def test_state_plane_goes_to_arcgis_as_asked(api, pid):
    """The area and size reach the server untouched: on a tile's own grid, ArcGIS sends its own pixels."""
    box = box_in(6434)
    r = api.map(pid, ask(6434, box, width=500, height=500))
    q = parse_qs(urlparse(api.outside.log[-1]).query)
    assert q["bboxSR"] == q["imageSR"] == ["6434"] and q["size"] == ["500,500"]
    assert [float(v) for v in q["bbox"][0].split(",")] == list(box)
    assert r.headers["content-crs"] == f"<{URI.format(6434)}>" and numbers(r.headers["content-bbox"]) == list(box)
    assert misplaced(image(r), box, 6434) <= 0.0005


@pytest.mark.parametrize("pid", [ESRI, DEP, NAIP])
def test_nad83_longitude_latitude(api, pid):
    """As EPSG:4326, latitude first; only the label and what ArcGIS is asked for differ."""
    r = api.map(pid, "crs=EPSG:6318&bbox-crs=EPSG:6318&bbox=41.30,-72.95,41.32,-72.92&width=400")
    assert numbers(r.headers["content-bbox"]) == pytest.approx([41.30, -72.95, 41.32, -72.92])
    assert r.headers["content-crs"] == f"<{URI.format(6318)}>"
    assert misplaced(image(r), (-72.95, 41.30, -72.92, 41.32), 6318) <= 0.0008
    if pid != NAIP:
        assert parse_qs(urlparse(api.outside.log[-1]).query)["imageSR"] == ["6318"]


@pytest.mark.parametrize("pid,epsg", [(ESRI, 6318), (ESRI, 6434), (NAIP, 6318), (NAIP, 26918)])
@pytest.mark.parametrize("fmt", ["tif", "cog"])
def test_nad83_geotiff(api, pid, epsg, fmt):
    api.outside.images = [naip("a", 26918, box_in(26918, side=6000))]
    box = box_in(epsg) if epsg != 6318 else (-72.95, 41.30, -72.92, 41.32)
    query = ask(epsg, box if epsg != 6318 else (41.30, -72.95, 41.32, -72.92), width=300, f=fmt)
    with rasterio.MemoryFile(api.map(pid, query).content) as mem, mem.open() as ds:
        assert ds.crs.to_epsg() == epsg and tuple(ds.bounds) == pytest.approx(box, rel=1e-9)
        assert ds.crs.linear_units == "US survey foot" if epsg == 6434 else True


def test_areas_change_crs_without_a_datum_shift(api):
    """A lon/lat area for a projected map: the box around it, and Content-Bbox in the map's CRS."""
    r = api.map(ESRI, f"{BOX}&crs=EPSG:6434&width=600")
    got = numbers(r.headers["content-bbox"])
    want = pyproj.Transformer.from_crs(6318, 6434, always_xy=True).transform_bounds(*BBOX)
    assert got == pytest.approx(want, abs=1) and misplaced(image(r), got, 6434) <= 0.001
    r = api.map(ESRI, "center=-72.92,41.31&scale-denominator=10000&width=300&height=200&crs=EPSG:6434")
    got = numbers(r.headers["content-bbox"])
    assert (got[2] - got[0]) * FT == pytest.approx(300 * 2.8, rel=1e-6)  # meters on the ground
    e, n = box_in(6434)[0::2], box_in(6434)[1::2]
    r = api.map(ESRI, f"subset=E({e[0]}:{e[1]}),N({n[0]}:{n[1]})&subset-crs=EPSG:6434&crs=EPSG:6434&width=100")
    assert numbers(r.headers["content-bbox"]) == [e[0], n[0], e[1], n[1]]


def test_nad83_only_where_the_data_are_nad83(api):
    for pid, crs in ((PC, 6318), (TILER, 6318), (DEP, 6434), (ESRI, 26918), (NAIP, 6434), (PC, 26918)):
        for query in (f"crs=EPSG:{crs}", f"bbox-crs=EPSG:{crs}"):
            detail = api.map(pid, f"{BOX}&{query}", status=400).json()["detail"]
        assert "EPSG:3857" in detail and f"EPSG:{crs}" not in detail
    lists = {pid: api.get(f"/collections/{pid}").json() for pid in (ESRI, DEP, NAIP, PC)}
    codes = {pid: [u.rsplit("/", 1)[1] for u in c["crs"]] for pid, c in lists.items()}
    assert codes[ESRI] == ["CRS84", "4326", "3857", "6318", "6434"] and codes[DEP][3:] == ["6318"]
    assert codes[NAIP][3:] == ["6318", *map(str, range(26910, 26920))] and codes[PC][3:] == []
    assert all("NAD83" in lists[pid]["description"] for pid in (ESRI, DEP, NAIP))
    assert "NAD83" not in lists[PC]["description"]


def test_areas_outside_a_regional_crs(api):
    api.map(ESRI, "crs=EPSG:6434&bbox=-122,47,-121,48", status=404)
    api.map(NAIP, "crs=EPSG:26910&bbox=-73,41,-72.9,41.1", status=404)
    api.map(ESRI, ask(6434, (5, 5, 1, 9)), status=400)  # west of east: no antimeridian here
    api.map(ESRI, ask(6434, (-9e6, -9e6, -8e6, -8e6)), status=404)


def test_default_requests_are_unchanged(api):
    """Without a NAD83 CRS, ArcGIS is asked exactly what it was before 0.11.0."""
    api.map(ESRI, BOX + "&width=500&height=400")
    assert api.outside.log[-1] == (
        "https://cteco.uconn.edu/ctraster/rest/services/images/Ortho_2023/ImageServer/exportImage?"
        "bbox=-73.050000000%2C41.200000000%2C-72.800000000%2C41.400000000&bboxSR=4326&imageSR=4326&size=500%2C400"
        "&adjustAspectRatio=false&format=png32&f=image&bandIds=0%2C1%2C2")
    api.get(f"/xyz/{ESRI}/16/19490/24506")
    assert "bboxSR=3857&imageSR=3857&size=512%2C512&adjustAspectRatio=false&format=jpgpng" in api.outside.log[-1]


# endregion nad83


# region naip-originals
def naip(name, epsg, bbox, date="2023-07-05", **kw):
    return {"id": name, "epsg": epsg, "bbox": list(bbox), "date": date, **kw}


def items(api) -> list[str]:
    return [parse_qs(urlparse(u).query)["item"][0] for u in api.outside.log if "/item/bbox/" in u]


def test_naip_original_pixels(api):
    """One image holds the map: only it is asked for, with the map's own area and size."""
    x0, y0, x1, y1 = box = box_in(26918, side=300)
    api.outside.images = [naip("west", 26918, (x0 - 5000, y0 - 900, x0 + 200, y1 + 900)),
                          naip("all", 26918, (x0 - 400, y0 - 900, x1 + 4000, y1 + 900), code=True)]
    for pid, bands in ((NAIP, "image|1,2,3"), ("naip-cir", "image|4,1,2")):
        api.outside.log.clear()
        r = api.map(pid, ask(26918, box, width=1000, height=1000))
        assert items(api) == ["all"] and r.headers["x-ycgs-provider"] == "pc"
        url = urlparse(api.outside.log[-1])
        assert parse_qs(url.query)["asset_bidx"] == [bands] and url.path.endswith("/1000x1000.png")
        assert [float(v) for v in url.path.split("/")[-2].split(",")] == list(box)
        assert numbers(r.headers["content-bbox"]) == list(box) and misplaced(image(r), box, 26918) <= 0.0005


def test_naip_across_images(api):
    x0, y0, x1, y1 = box = box_in(26918, side=1200)
    mid = (x0 + x1) / 2
    api.outside.images = [naip("west", 26918, (x0 - 5000, y0 - 900, mid + 100, y1 + 900)),
                          naip("east", 26918, (mid - 100, y0 - 900, x1 + 5000, y1 + 900)),
                          naip("far", 26918, (x1 + 1, y0, x1 + 6000, y1))]
    r = api.map(NAIP, ask(26918, box, width=777))
    im = image(r)
    assert sorted(items(api)) == ["east", "west"]
    assert im.getextrema()[3] == (255, 255)  # no gap at the seam
    assert misplaced(im, box, 26918) <= 0.0005
    api.outside.images = api.outside.images[:1]  # no image in the east: blank there
    px = np.asarray(image(api.map(NAIP, ask(26918, box, width=600))))
    assert px[:, :300, 3].min() == 255 and px[:, 360:, 3].max() == 0


def test_naip_gaps_show_the_image_below(api):
    x0, y0, x1, y1 = box = box_in(26918, side=300)
    whole = (x0 - 900, y0 - 900, x1 + 900, y1 + 900)
    api.outside.images = [naip("old", 26918, whole, "2023-07-04"), naip("new", 26918, whole, "2023-07-06")]
    api.map(NAIP, ask(26918, box, width=100))
    assert items(api) == ["new"]
    api.outside.log.clear()
    api.outside.gap = lambda lon, lat: lon < -72.92
    api.map(NAIP, ask(26918, box, width=100))
    assert items(api) == ["new", "old"]


def test_naip_zones(api):
    """At 72 W, an image is in one zone or the other: only those of the zone asked for, never resampled."""
    west, east = box_in(26918, -72.03, 41.5, 6000), box_in(26919, -71.97, 41.5, 6000)
    api.outside.images = [naip("west", 26918, west), naip("east", 26919, east)]
    api.map(NAIP, ask(26918, box_in(26918, -72.0, 41.5, 3000), width=300))
    assert items(api) == ["west"]
    api.outside.log.clear()
    api.map(NAIP, ask(26919, box_in(26919, -72.0, 41.5, 3000), width=300))
    assert items(api) == ["east"]
    api.outside.images = api.outside.images[1:]
    r = api.map(NAIP, ask(26918, box_in(26918, -71.98, 41.5, 500), width=300), status=404)
    assert "EPSG:26919" in r.json()["detail"] and r.headers["cache-control"] == "no-store"
    api.outside.images = []
    assert image(api.map(NAIP, ask(26918, west, width=300))).getextrema()[3] == (0, 0)  # no data: blank


def test_naip_limits_and_failures(api):
    x0, y0, _, _ = box_in(26918)
    api.outside.images = [naip(f"i{k}", 26918, (x0 + k * 100, y0, x0 + k * 100 + 150, y0 + 900)) for k in range(10)]
    r = api.map(NAIP, ask(26918, (x0, y0, x0 + 1000, y0 + 900), width=300), status=400)
    assert "at most 9" in r.json()["detail"] and not items(api)
    api.map(NAIP, ask(26918, (x0, y0, x0 + 890, y0 + 900), width=300))
    assert len(items(api)) == 9
    for path, code, status in (("/search", 500, 502), ("/search", 429, 503), ("i3", 500, 502)):  # never a hole
        api.outside.fail = lambda url, path=path, code=code: httpx.Response(code) if path in url else None
        r = api.map(NAIP, ask(26918, (x0, y0, x0 + 890, y0 + 900), width=300), status=status)
        assert r.headers["cache-control"] == "no-store"


# endregion naip-originals


# region scaling
def test_scaling_keeps_the_grounds_proportions(api):
    cos = np.cos(np.radians(41.2))
    for q, want in (("width=500", (500, 500 * 0.2 / (0.25 * cos))), ("height=500", (500 * 0.25 * cos / 0.2, 500)),
                    ("width=300&height=100", (300, 100))):
        assert image(api.map(ESRI, f"{BOX}&{q}")).size == pytest.approx(want, abs=1)
    w, h = image(api.map(ESRI, f"{BOX}&width=500&crs=[EPSG:3857]")).size
    assert w / h == pytest.approx(0.25 * cos / 0.2, abs=0.01)


def test_scale_denominator_and_display_resolution(api):
    m = 0.2 * HALF / 180
    assert image(api.map(ESRI, f"{BOX}&scale-denominator=100000")).height == pytest.approx(m / 28, abs=1)
    assert image(api.map(ESRI, f"{BOX}&scale-denominator=100000&mm-per-pixel=0.56")).height == pytest.approx(m / 56, abs=1)
    r = api.map(ESRI, "center=-72.9,41.3&scale-denominator=100000&width=400&height=200")
    b = numbers(r.headers["content-bbox"])
    assert image(r).size == (400, 200) and b[3] - b[1] == pytest.approx(200 * 28 / (HALF / 180), rel=1e-6)
    assert ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2) == pytest.approx((-72.9, 41.3))
    # in Web Mercator the same meters are more units
    b = numbers(api.map(ESRI, "center=-72.9,41.3&scale-denominator=100000&width=400&crs=[EPSG:3857]").headers["content-bbox"])
    assert (b[2] - b[0]) * np.cos(np.radians(41.3)) == pytest.approx(400 * 28, rel=1e-6)


@pytest.mark.parametrize("bad,status", [
    ("width=0", 400), ("width=-5", 400), ("height=1.5", 400), ("width=x", 400), ("width=4000", 413),
    ("height=2049", 413), ("scale-denominator=0", 400), ("mm-per-pixel=-1", 400), ("scale-denominator=1000", 413),
    ("scale-denominator=100000&width=100", 400), ("scale-denominator=100000&height=100", 400),
])
def test_scaling_errors(api, bad, status):
    api.map(ESRI, f"{BOX}&{bad}", status=status)


def test_too_large_to_send(api, monkeypatch):
    monkeypatch.setattr(M, "MAX_RESPONSE_BYTES", 5000)
    r = api.map(ESRI, BOX + "&f=tif", status=413)
    assert "f=jpg" in r.json()["detail"] and r.headers["cache-control"] == "no-store"


# endregion scaling


# region subsetting
@pytest.mark.parametrize("bad,status", [
    ("bbox=1,2,3", 400), ("bbox=a,b,c,d", 400), ("bbox=-72,41,-73,42&bbox-crs=[EPSG:3857]&crs=x", 400),
    ("bbox=-73,42,-72,41", 400), ("bbox=nan,1,2,3", 400), (BOX + "&center=-72,41", 400),
    (BOX + "&subset=Lat(41:42)", 400), ("center=-72,41&subset=Lat(41:42)", 400), ("center=-72", 400),
    ("subset=Q(1:2)", 400), ("subset=E(1:2)", 400), ("subset=Lat(41)", 400), ("subset=Lat41", 400),
    ("subset=Lat(41:42),Lat(41:42)", 400), ("subset=Lat(100:120)", 404), ("center=-72,100", 404),
])
def test_subsetting_errors(api, bad, status):
    api.map(ESRI, bad, status=status)


@pytest.mark.parametrize("pid", ["aster-elevation", "3dep-elevation", PC])
def test_across_the_antimeridian(api, pid):
    """An area of two parts: read by longitudes that go on past 180."""
    for q in ("bbox=179.8,41.2,-179.8,41.4", "subset=Lon(179.8:-179.8),Lat(41.2:41.4)"):
        r = api.map(pid, q + "&width=400")
        assert numbers(r.headers["content-bbox"]) == pytest.approx([179.8, 41.2, -179.8, 41.4])
        if pid == "3dep-elevation":  # the USA's 48 states only
            assert image(r).getextrema()[3] == (0, 0)
            continue
        im = image(r)
        assert im.getextrema()[3] == (255, 255)
        for half, box in ((im.crop((0, 0, 200, im.height)), (179.8, 41.2, 180, 41.4)),
                          (im.crop((200, 0, 400, im.height)), (-180, 41.2, -179.8, 41.4))):
            assert misplaced(half, box, 4326) <= 0.003


def test_no_data_is_a_blank_map(api):
    r = api.map(ESRI, "bbox=10,50,10.1,50.1&width=64")
    assert image(r).getextrema()[3] == (0, 0) and r.headers["x-ycgs-provider"] == "none"
    assert not api.outside.log and "s-maxage" not in r.headers["cache-control"]
    api.tiler.status = 204
    assert image(api.map(TILER, BOX + "&width=128")).getextrema()[3] == (0, 0)


def test_maps_no_coarser_than_the_tiles(api):
    r = api.map(TILER, "bbox=-120,30,-70,50", status=400)
    assert "zoom in" in r.json()["detail"]
    api.map(PC, "bbox=-120,30,-70,50", status=400)
    # a tall, thin area costs as much
    api.map(TILER, "bbox=-73,-60,-72.9,60&width=1000&height=10", status=400)


# endregion subsetting


# region datetime
def test_datetime(api):
    def when(pid, query):
        return api.map(pid, f"{BOX}&width=32&{query}").headers["content-datetime"]

    assert when(ESRI, "datetime=2019") == when(ESRI, 'subset=time("2019")') == when(ESRI, "datetime=2019-05-01") == "2019"
    assert when(PC, "datetime=2024-07-01T12:00:00Z") == when(PC, 'subset=time("2024-07-01T12Z")') == "2024-07-01"
    window = "2024-06-01T00:00:00Z/2024-08-01T00:00:00Z"
    assert when(PC, f"datetime={window}") == window
    assert when(PC, 'subset=time("2024-06-01":"2024-08-01")') == window
    # one step at a time: the default where the interval has it, else the nearest
    assert when(ESRI, "datetime=2016-01-01/..") == when(ESRI, "datetime=../..") == when(ESRI, "subset=time(*)") == "2023"
    assert when(ESRI, "datetime=../2019-12-31") == when(ESRI, 'subset=time(*:"2019-12-31")') == "2019"
    # an open window is as long as a window may be
    start, end = when(PC, "datetime=../2024-06-01").split("/")
    assert (start, end) == ("2023-06-01T00:00:00Z", "2024-06-01T00:00:00Z")
    r = api.map(PC, f"{BOX}&width=32&datetime=2024-06-01/..")
    assert r.headers["cache-control"] == "public, max-age=3600"  # its end moves
    assert "content-datetime" not in api.map("aster-elevation", BOX + "&datetime=2020").headers  # undated: ignored


@pytest.mark.parametrize("bad,status", [
    ("datetime=nope", 400), ("datetime=2024-08-01/2024-06-01", 400), ("datetime=1700-01-01", 404),
    ("datetime=2500-01-01", 404), ("datetime=2024&subset=time(%222024%22)", 400), ('subset=when("2024")', 400),
])
def test_datetime_errors(api, bad, status):
    api.map(PC, f"{BOX}&{bad}", status=status)


# endregion datetime


# region background
def test_background(api):
    for fake in (api.outside, api.tiler):
        fake.gap = lambda lon, lat: lon < -72.925

    def corner(pid, query):
        im = image(api.map(pid, f"{BOX}&width=128&{query}")).convert("RGBA")
        assert im.getpixel((120, 5))[3] == 255  # data stay as they are
        return im.getpixel((2, 5))

    for pid in MAPS:
        assert corner(pid, "")[3] == 0  # transparent by default
        assert corner(pid, "transparent=false") == (255, 255, 255, 255)
        assert corner(pid, "bgcolor=0x102030") == corner(pid, "bgcolor=%23102030") == (16, 32, 48, 255)
        assert corner(pid, "bgcolor=DarkGreen") == (0, 100, 0, 255)
        assert corner(pid, "bgcolor=red&transparent=true") == (255, 0, 0, 0)
        assert corner(pid, "bgcolor=0x80102030") == (16, 32, 48, 128)
    for bad in ("bgcolor=nocolor", "bgcolor=0x12", "transparent=maybe"):
        api.map(ESRI, f"{BOX}&{bad}", status=400)


def test_background_outside_the_globe(api):
    def px(query):
        return image(api.map("era5-t2m", f"bbox=-73,80,-60,100&width=64&height=64&{query}")).getpixel((5, 5))

    assert px("")[3] == 0 and px("bgcolor=red") == (255, 0, 0, 255)
    assert px("bgcolor=red&void-color=blue") == (0, 0, 255, 255)
    assert px("bgcolor=red&void-transparent=true")[3] == 0


# endregion background


# region join-tiles
def test_joined_maps_use_our_own_tiles_again(api, monkeypatch):
    """Tiles come through CloudFront, addressed as the website does; a failed map is asked for again at the
    price of its failed tiles only."""
    monkeypatch.setenv("YCGS_ORIGIN_VERIFY", "s3cret")
    rh = importlib.reload(api.rh)
    monkeypatch.setattr(rh.R, "_client", api.outside.client())
    monkeypatch.setattr(rh.R, "pc_search", lambda body: "search123")
    client = TestClient(rh.app)
    edge = {"x-origin-verify": "s3cret", "x-ycgs-host": "tiles.example"}
    url = f"/collections/{PC}/map?{BOX}&width=700&datetime=2024-06-01/2024-08-01&pixel_selection=median"
    broken = []

    def fail(u):
        if not broken:
            broken.append(u)
        if u == broken[0] or "planetarycomputer" in u:
            return httpx.Response(503, text="busy")
        return None

    api.outside.fail = fail
    r = client.get(url, headers=edge)
    assert r.status_code == 502 and r.headers["cache-control"] == "no-store"
    own = [u for u in api.outside.log if u.startswith("https://tiles.example/")]
    assert len(own) == len(set(own)) > 3
    assert own[0].endswith("?datetime=2024-06-01%2F2024-08-01&pixel_selection=median")
    assert sum("planetarycomputer" in u for u in api.outside.log) == 2  # the failed tile: directly, twice
    api.outside.fail = lambda u: None
    r = client.get(url, headers=edge)
    assert r.status_code == 200 and misplaced(image(r), BBOX, 4326) < 0.002


def test_the_host_of_our_own_tiles_must_be_vouched_for(api):
    api.map(PC, BOX + "&width=64", headers={"x-ycgs-host": "evil.example", "host": "evil.example"})
    assert api.outside.log and not any("evil" in u for u in api.outside.log)


def test_joined_maps_locally_keep_their_tiles(api):
    """Without CloudFront, in memory."""
    calls = []
    api.outside.fail = lambda u: calls.append(u) or (httpx.Response(500) if u.count("/765@") or u.count("/766@") else None)
    api.map(PC, BOX + "&width=700", status=502)
    first = {u for u in calls if "/765@" not in u and "/766@" not in u}
    calls.clear()
    api.outside.fail = lambda u: calls.append(u)
    api.map(PC, BOX + "&width=700")
    assert first and not first & set(calls)


def test_joined_maps_ask_for_a_bounded_number_of_tiles(api):
    for q in ("bbox=-76,39,-70,43&width=2048", "center=-72.9,41.3&width=2048&height=2048"):
        api.outside.log.clear()
        api.map(PC, q)
        assert len(api.outside.log) <= M.MAX_TILES


# endregion join-tiles


# region tiles
def test_tiles_name_their_tile_matrix_set(api):
    t = f"/collections/{ESRI}/map/tiles"
    old = api.get(f"{t}/WebMercatorQuad/16/24506/19490")
    assert old.status_code == 404 and "WebMercatorQuad512" in old.json()["detail"]
    assert api.get(f"{t}/WebMercatorQuad").status_code == 404
    r = api.get(f"{t}/WebMercatorQuad512/16/24506/19490?f=png")
    assert image(r).size == (512, 512) and r.content == api.get(f"/xyz/{ESRI}/16/19490/24506.png").content
    assert api.get("/collections/streetmap-osm/map/tiles/WebMercatorQuad/3/2/2").status_code == 302


@pytest.mark.parametrize("pid", list(P.products()))
def test_tilesets(api, pid):
    listed = api.get(f"/collections/{pid}/map/tiles").json()["tilesets"]
    assert len(listed) == 1
    url = next(k["href"] for k in listed[0]["links"] if k["rel"] == "self")
    ts, p = api.get(url).json(), P.get(pid)
    for t in (listed[0], ts):
        assert t["dataType"] == "map" and t["crs"] == E3857 and t["tileMatrixSetURI"].startswith("http")
        assert {k["rel"] for k in t["links"]} >= {"self", "http://www.opengis.net/def/rel/ogc/1.0/tiling-scheme",
                                                  "https://www.opengis.net/def/rel/ogc/1.0/tiling-scheme"}
    assert [int(m["tileMatrix"]) for m in ts["tileMatrixSetLimits"]] == list(range(p.min_zoom, p.max_zoom + 1))
    for m in ts["tileMatrixSetLimits"]:
        n = 2 ** int(m["tileMatrix"])
        assert 0 <= m["minTileRow"] <= m["maxTileRow"] < n and 0 <= m["minTileCol"] <= m["maxTileCol"] < n
    items = [k for k in ts["links"] if k["rel"] == "item"]
    assert items and all(k["templated"] and "{tileMatrix}/{tileRow}/{tileCol}" in k["href"] for k in items)


def test_tile_matrix_set(api):
    from morecantile import TileMatrixSet, tms

    ours = TileMatrixSet(**api.get("/tileMatrixSets/WebMercatorQuad512").json())
    google = tms.get("WebMercatorQuad")
    for z in (0, 5, 20):
        assert ours.matrix(z).tileWidth == 512 and tuple(ours.xy_bounds(0, 0, z)) == pytest.approx(tuple(google.xy_bounds(0, 0, z)))
        assert ours.matrix(z).scaleDenominator * 2 == pytest.approx(google.matrix(z).scaleDenominator)


def test_map_tiles_take_background_and_scaling(api):
    """Maps' `tilesets` class: the parameters of background, scaling and display-resolution on tiles."""
    api.outside.gap = lambda lon, lat: lon < -72.97
    t = f"/collections/{ESRI}/map/tiles/WebMercatorQuad512/13/3063/2435"
    box = P.tile_bbox(13, 2435, 3063)
    assert image(api.get(t + "?f=png")).getpixel((2, 2))[3] == 0
    assert image(api.get(t + "?f=png&bgcolor=red")).getpixel((2, 2)) == (255, 0, 0, 255)
    r = api.get(t + "?width=256&f=png")
    assert image(r).size == (256, 256) and numbers(r.headers["content-bbox"]) == pytest.approx(box)
    assert misplaced(image(r), box, 3857) < 0.001
    side = (box[2] - box[0]) * np.cos(np.radians(41.4)) / (0.28e-3 * 50000)
    assert image(api.get(t + "?scale-denominator=50000")).width == pytest.approx(side, rel=0.01)
    assert image(api.get(t + "?scale-denominator=50000&mm-per-pixel=0.56")).width == pytest.approx(side / 2, rel=0.01)
    assert api.get(t + "?subset=Lat(1:2)").status_code == 400 and api.get(t + "?bbox=1,2,3,4").status_code == 400
    assert api.get(t + "?subset=time(%222019%22)").status_code == 200 and "Ortho_2019" in api.outside.log[-1]
    empty = "/collections/ct-ortho-truecolor/map/tiles/WebMercatorQuad512/13/100/100"
    assert api.get(empty).status_code == 204
    assert image(api.get(empty + "?bgcolor=blue")).getpixel((0, 0)) == (0, 0, 255, 255)


def test_basemap_tiles_only_as_they_are(api):
    t = "/collections/streetmap-esri/map/tiles/WebMercatorQuad/3/2/2"
    assert api.get(t).status_code == api.get(t + "?f=jpg").status_code == 302
    for q in ("f=png", "f=tif", "bgcolor=red", "width=512"):
        assert api.get(f"{t}?{q}").status_code == 400
    assert api.get("/xyz/streetmap-esri/3/2/2.png").status_code == 302  # its address on the website until 0.10
    assert api.get("/xyz/streetmap-esri/3/2/2").status_code == 302


# endregion tiles


# region metadata
def test_conformance_and_landing_page(api):
    root = api.get("/").json()
    rels = {k["rel"]: k for k in root["links"]}
    assert {"self", "service-desc", "service-doc", "conformance", "data",
            "http://www.opengis.net/def/rel/ogc/1.0/conformance", "http://www.opengis.net/def/rel/ogc/1.0/data"} <= set(rels)
    assert not api.tiler.events  # the router answers itself
    classes = set(api.get("/conformance").json()["conformsTo"])
    for c in ("core", "collection-map", "tilesets", "background", "scaling", "display-resolution", "spatial-subsetting",
              "datetime", "crs", "png", "jpeg", "tiff", "cors", "api-operations"):
        assert f"https://www.opengis.net/spec/ogcapi-maps-1/1.0/conf/{c}" in classes
    assert "http://www.opengis.net/spec/ogcapi-tiles-1/1.0/conf/geodata-tilesets" in classes
    assert not any("coverages" in c or "oas30" in c for c in classes)


@pytest.mark.parametrize("pid", list(P.products()))
def test_collection_description(api, pid):
    c = api.get(f"/collections/{pid}").json()
    rels = [k["rel"] for k in c["links"]]
    for scheme in ("http", "https"):
        assert f"{scheme}://www.opengis.net/def/rel/ogc/1.0/tilesets-map" in rels
    assert E3857 in c["crs"] and len(c["extent"]["spatial"]["bbox"][0]) == 4
    if P.get(pid).time.get("step"):
        assert len(c["extent"]["temporal"]["interval"][0]) == 2
    else:
        assert "temporal" not in c["extent"]


def test_openapi_describes_the_operations(api):
    spec = api.get("/openapi.json").json()
    ids = {op["operationId"] for path in spec["paths"].values() for op in path.values()}
    for suffix in (".collection.getMap", ".collection.map.getTileSetsList", ".collection.map.getTileSet",
                   ".collection.map.getTile"):
        assert any(i.endswith(suffix) for i in ids), suffix
    assert spec["info"]["x-OGC-limits"]["maps"] == {"maxWidth": 2048, "maxHeight": 2048, "maxPixels": 2048 * 2048}
    op = spec["paths"]["/collections/{collectionId}/map"]["get"]
    documented = {(p if "name" in p else spec["components"]["parameters"][p["$ref"].split("/")[-1]])["name"]
                  for p in op["parameters"] if p.get("in") != "path"}
    assert documented - {"collectionId"} == Q.MAP_PARAMS
    tile = spec["paths"]["/collections/{collectionId}/map/tiles/{tileMatrixSetId}/{tileMatrix}/{tileRow}/{tileCol}"]["get"]
    assert {p["name"] for p in tile["parameters"] if p["in"] == "query"} == Q.TILE_PARAMS
    assert {"Content-Crs", "Content-Bbox", "Content-Datetime"} <= set(op["responses"]["200"]["headers"])


def test_cors_exposes_the_headers(api):
    r = api.map(ESRI, BOX, headers={"origin": "https://example.org"})
    exposed = r.headers["access-control-expose-headers"].lower()
    assert r.headers["access-control-allow-origin"] == "*"
    assert all(h in exposed for h in ("content-crs", "content-bbox", "content-datetime"))
    tf = Path(__file__).parents[2].joinpath("terraform/tiler/cloudfront.tf").read_text()
    listed = re.search(r"access_control_expose_headers \{\s*items = \[([^\]]*)\]", tf)[1].lower()
    assert all(f'"{h}"' in listed for h in api.rh.R.EXPOSE_HEADERS)  # CloudFront's list, which wins there


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_cloudfront_negotiates_as_the_router_does(api):
    """The function in front of the cache turns `Accept` into `f`, since the cache does not know `Accept`."""
    tf = Path(__file__).parents[2].joinpath("terraform/tiler/cloudfront.tf").read_text()
    code = re.search(r"code\s*= <<-EOT\n(.*?)\n\s*EOT", tf, re.DOTALL)[1]
    code = re.sub(r"%\{.*?~?\}", "", code)
    path = f"/collections/{ESRI}/map"
    tile = f"{path}/tiles/WebMercatorQuad512/13/3063/2435"
    cases = [(path, a, "") for a in (
        "*/*", "image/png", "image/jpeg", "image/tiff", "image/webp;q=0.5, image/png", "image/jpeg;q=0.2, */*",
        "image/tiff; application=geotiff; profile=cloud-optimized", "image/avif,image/webp,image/*,*/*;q=0.8",
        "text/html,image/webp,*/*;q=0.8", "application/pdf")]
    cases += [(path, "image/tiff; application=geotiff", I.COG_PROFILE), (tile, "image/png", ""), (tile, "*/*", ""),
              (f"/xyz/{ESRI}/13/2435/3063", "image/png", ""), ("/collections", "image/png", "")]
    events = [{"request": {"uri": u, "querystring": {}, "headers": {"host": {"value": "h"}, "accept": {"value": a},
                                                                    "accept-profile": {"value": ap}}}} for u, a, ap in cases]
    js = code + f"\nconsole.log(JSON.stringify({json.dumps(events)}.map(e => (handler(e).querystring || {{}}).f?.value ?? null)))"
    got = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    for (uri, accept, profile), f in zip(cases, got, strict=True):
        if uri not in (path, tile):
            assert f is None
            continue
        try:
            want = api.rh.R.negotiate(accept, profile)
        except P.ProductError:
            want = None  # the router answers 406
        assert f == (None if uri == path and want == "png" else want), (uri, accept)


# endregion metadata


# region live
LIVE = os.environ.get("YCGS_LIVE_API", "").rstrip("/")


@pytest.mark.live
@pytest.mark.skipif(not LIVE, reason="set YCGS_LIVE_API")
@pytest.mark.parametrize("fmt", list(MAGIC))
@pytest.mark.parametrize("pid", ["ct-ortho-truecolor", "ct-lidar-hillshade", "aster-elevation", "nisar-hh",
                                 "landsat-truecolor", "naip-truecolor"])
def test_a_deployed_api(pid, fmt):
    """Real providers: the format, CRS, area and time asked for, by map and by tile."""
    box = "-72.93,41.30,-72.91,41.315"
    r = httpx.get(f"{LIVE}/collections/{pid}/map?bbox={box}&width=300&f={fmt}&crs=[EPSG:4326]", timeout=60)
    assert r.status_code == 200, r.text[:300]
    assert I.sniff(r.content) == MAGIC[fmt] and r.headers["content-type"] == I.MEDIA_TYPES[fmt]
    assert r.headers["content-crs"] == f"<{E4326}>" and r.headers["content-bbox"] == "41.3,-72.93,41.315,-72.91"
    assert ("content-datetime" in r.headers) == bool(P.get(pid).time.get("step"))
    im = Image.open(io.BytesIO(r.content)).convert("RGBA")
    assert im.width == 300 and im.getextrema()[3][1] == 255
    p = P.get(pid)
    z = p.min_zoom + 1
    x, y = M.tiles_of(Q.convert((-72.93, 41.30, -72.929, 41.301), Q.CRS84, Q.EPSG3857), z)[0]
    t = httpx.get(f"{LIVE}/collections/{pid}/map/tiles/WebMercatorQuad512/{z}/{y}/{x}?f={fmt}", timeout=60)
    assert t.status_code == 200 and I.sniff(t.content) == MAGIC[fmt], t.text[:300]


# endregion live
