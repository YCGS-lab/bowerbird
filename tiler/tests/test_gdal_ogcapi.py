"""GDAL's OGCAPI driver reads the API: the real driver (gdalinfo, gdal_translate) against the router, served
on localhost with the fake providers of ogc_fakes.py, whose colors tell where a pixel belongs.

Opt-in (`-m gdal`): needs GDAL's command line tools with the OGCAPI driver (Homebrew's, conda-forge's);
rasterio's own GDAL does not have it. With `YCGS_LIVE_API=https://...`, `-m "gdal and live"` reads a
deployed API instead."""

import importlib
import json
import os
import shutil
import socket
import subprocess
import threading
import time

import numpy as np
import pytest
import rasterio
from ogc_fakes import Outside, TilerLambda, misplaced
from PIL import Image

from ycgs_titiler.ogc import mapquery as Q
from ycgs_titiler.ogc import products as P

BBOX = (-72.95, 41.28, -72.9, 41.32)
LIVE = os.environ.get("YCGS_LIVE_API", "").rstrip("/")


def _has_driver() -> bool:
    exe = shutil.which("gdalinfo")
    return bool(exe) and "OGCAPI" in subprocess.run([exe, "--formats"], check=False, capture_output=True, text=True).stdout


pytestmark = [pytest.mark.gdal,
              pytest.mark.skipif(not _has_driver(), reason="no gdalinfo with the OGCAPI driver on PATH")]


def run(*args, ok=True) -> str:
    env = {**os.environ, "GDAL_HTTP_TIMEOUT": "60", "GDAL_PAM_ENABLED": "NO"}
    r = subprocess.run([*map(str, args)], check=False, capture_output=True, text=True, timeout=180, env=env)
    out = r.stdout + r.stderr
    assert not ok or (r.returncode == 0 and "ERROR" not in out), out[-1500:]
    return r.stdout


def like_cloudfront(app):
    """Byte ranges of whole responses (206), which CloudFront adds in front of the API."""
    async def ranged(scope, receive, send):
        want = dict(scope.get("headers", [])).get(b"range", b"").decode()
        if scope["type"] != "http" or not want or scope["method"] != "GET":
            await app(scope, receive, send)
            return
        got = []

        async def collect(message):
            got.append(message)

        await app(scope, receive, collect)
        body = b"".join(m.get("body", b"") for m in got[1:])
        if got[0]["status"] != 200:
            await send(got[0])
        else:
            first, last = want.removeprefix("bytes=").split("-")
            part = body[int(first):int(last or len(body)) + 1]
            headers = [(k, v) for k, v in got[0]["headers"] if k != b"content-length"]
            headers += [(b"content-length", str(len(part)).encode()),
                        (b"content-range", f"bytes {first}-{int(first) + len(part) - 1}/{len(body)}".encode())]
            await send({**got[0], "status": 206, "headers": headers})
            body = part
        await send({"type": "http.response.body", "body": body})

    return ranged


@pytest.fixture(scope="module")
def server():
    """The router's app on a local port."""
    import uvicorn

    mp = pytest.MonkeyPatch()
    mp.setenv("YCGS_TILER_FUNCTION", "tiler:live")
    mp.setenv("YCGS_UPSTREAM_MODE", "proxy")
    for k in ("YCGS_DEPLOYMENT", "YCGS_PMTILES_INDEX", "YCGS_ORIGIN_VERIFY"):
        mp.delenv(k, raising=False)
    import ycgs_titiler.router_handler as rh

    rh = importlib.reload(rh)
    outside = Outside()
    mp.setattr(rh, "_lambda", TilerLambda())
    mp.setattr(rh.R, "_client", outside.client())
    mp.setattr(rh.R, "pc_search", lambda body: "search123")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(like_cloudfront(rh.app), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    while not srv.started:
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}", outside
    srv.should_exit = True
    thread.join(5)
    mp.undo()


def read(tif):
    with rasterio.open(tif) as ds:
        bands = ds.read()
        if ds.count == 3:
            bands = np.concatenate([bands, np.full_like(bands[:1], 255)])
        return Image.fromarray(np.moveaxis(bands, 0, -1), "RGBA"), tuple(ds.bounds), ds.crs.to_epsg()


# One collection per way of rendering, and one with a small and one with a global extent
COLLECTIONS = ["ct-ortho-truecolor", "3dep-hillshade", "aster-elevation", "nisar-hh", "landsat-truecolor",
               "naip-truecolor", "chirps-precip"]


@pytest.mark.parametrize("api", [None, "TILES", "MAP"])
@pytest.mark.parametrize("pid", COLLECTIONS)
def test_reads_pixels_where_they_belong(server, tmp_path, pid, api):
    base, _ = server
    oo = ["-oo", f"API={api}"] if api else []
    name = f"OGCAPI:{base}/collections/{pid}"
    info = json.loads(run("gdalinfo", "-json", *oo, name))
    assert info["size"][0] > 1000 and len(info["bands"]) in (3, 4)
    epsg = 4326 if api == "MAP" else 3857
    assert f'ID["EPSG",{epsg}]]' in info["coordinateSystem"]["wkt"].replace("\n", "").replace(" ", "")[-40:]
    box = (-90, 30, -60, 50) if pid == "chirps-precip" else BBOX
    if epsg == 3857:
        box = Q.convert(box, Q.CRS84, Q.EPSG3857)
    out = tmp_path / "out.tif"
    run("gdal_translate", "-q", *oo, "-projwin", box[0], box[3], box[2], box[1], "-outsize", 300, 0, name, out)
    im, bounds, got = read(out)
    assert got == epsg
    width = (bounds[2] - bounds[0]) / (1 if epsg == 4326 else Q.METERS_PER_DEGREE)
    # two pixels of the output, two of the source's finest zoom, and the code's own precision
    finest = 360 / 512 / 2 ** P.get(pid).max_zoom
    assert misplaced(im, bounds, epsg) <= 2 * width / 300 + 2 * finest + 0.0005


def test_landing_page_lists_the_collections(server):
    """GDAL lists them as subdatasets; the root needs its slash (without it, GDAL finds no host)."""
    base, _ = server
    out = run("gdalinfo", f"OGCAPI:{base}/")
    names = [k for k in out.splitlines() if "_NAME=OGCAPI:" in k]
    assert len(names) >= len(P.products()) and any("landsat-truecolor" in k for k in names)


def test_no_data_reads_as_blank(server, tmp_path):
    """An area without data is not an error, by tiles (204) or by map (a blank image)."""
    base, _ = server
    box = (-73.6, 41.95, -73.5, 42.05)  # the fake has data everywhere; GDAL asks beyond Connecticut's extent
    for api in ("TILES", "MAP"):
        b = Q.convert(box, Q.CRS84, Q.EPSG3857) if api == "TILES" else box
        run("gdal_translate", "-q", "-oo", f"API={api}", "-projwin", b[0], b[3], b[2], b[1], "-outsize", 200, 0,
            f"OGCAPI:{base}/collections/ct-ortho-truecolor", tmp_path / f"{api}.tif")


def test_downloads_and_cogs_open_by_url(server):
    base, _ = server
    url = f"{base}/collections/ct-ortho-truecolor/map?bbox={','.join(map(str, BBOX))}&width=1500"
    for fmt, overviews in (("tif", 0), ("cog", 2)):
        info = json.loads(run("gdalinfo", "-json", f"/vsicurl/{url}&f={fmt}"))
        assert info["size"][0] == 1500 and len(info["bands"][0].get("overviews", [])) == overviews
        assert info["cornerCoordinates"]["upperLeft"] == pytest.approx([BBOX[0], BBOX[3]])


@pytest.mark.live
@pytest.mark.skipif(not LIVE, reason="set YCGS_LIVE_API")
@pytest.mark.parametrize("api", [None, "MAP"])
@pytest.mark.parametrize("pid", COLLECTIONS)
def test_reads_a_deployed_api(tmp_path, pid, api):
    oo = ["-oo", f"API={api}"] if api else []
    box = (-90, 30, -60, 50) if pid == "chirps-precip" else BBOX
    if api != "MAP":
        box = Q.convert(box, Q.CRS84, Q.EPSG3857)
    out = tmp_path / "out.tif"
    run("gdal_translate", "-q", *oo, "-projwin", box[0], box[3], box[2], box[1], "-outsize", 300, 0,
        f"OGCAPI:{LIVE}/collections/{pid}", out)
    im, _, _ = read(out)
    assert im.getextrema()[3][1] == 255 and len(set(im.getdata())) > 3  # a picture, not a blank


@pytest.mark.live
@pytest.mark.skipif(not LIVE, reason="set YCGS_LIVE_API")
def test_a_deployed_cog_is_read_in_pieces():
    """CloudFront answers byte ranges of a map (206), so GDAL reads an overview without the rest."""
    import httpx

    url = f"{LIVE}/collections/3dep-hillshade/map?bbox={','.join(map(str, BBOX))}&width=1500&f=cog"
    whole = httpx.get(url, timeout=60)
    piece = httpx.get(url, timeout=60, headers={"range": "bytes=0-999"})
    assert piece.status_code == 206 and piece.content == whole.content[:1000]
    assert len(json.loads(run("gdalinfo", "-json", f"/vsicurl/{url}"))["bands"][0]["overviews"]) == 2
