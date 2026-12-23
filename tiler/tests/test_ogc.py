"""OGC API dispatcher (ycgs_titiler.ogc): routing to providers, redirect vs proxy, regions."""

import json
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient
from ogc_fakes import Outside

from ycgs_titiler.main import create_app
from ycgs_titiler.ogc import products as P
from ycgs_titiler.ogc import router as R
from ycgs_titiler.settings import settings

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(settings, "features", "ogc")
    monkeypatch.setattr(settings, "origin_verify", None)
    monkeypatch.setattr(settings, "pmtiles_index", None)
    monkeypatch.setattr(R, "pc_search", lambda body: "search123")
    monkeypatch.delenv("YCGS_DEPLOYMENT", raising=False)
    monkeypatch.delenv("YCGS_UPSTREAM_MODE", raising=False)
    return TestClient(create_app(), follow_redirects=False)


def test_collections_list_every_product(client):
    r = client.get("/collections")
    assert r.status_code == 200
    ids = {c["id"] for c in r.json()["collections"]}
    assert len(ids) == 32
    assert {"landsat-truecolor", "naip-cir", "3dep-hillshade", "era5-t2m", "viirs-nightlights"} <= ids
    c = client.get("/collections/smap-rootzone").json()
    assert c["deployment"] == "nasa" and c["providers"] == ["tiler", "gibs"] and c["tileSize"] == 512
    assert client.get("/collections/streetmap-osm").json()["tileSize"] == 256
    assert client.get("/collections/nope").status_code == 404


def test_landsat_redirects_to_planetary_computer(client):
    r = client.get("/xyz/landsat-truecolor/12/1218/1531.png")
    assert r.status_code == 302
    assert r.headers["x-ycgs-provider"] == "pc"
    u = urlparse(r.headers["location"])
    assert u.path.endswith("/mosaic/search123/tiles/WebMercatorQuad/12/1218/1531@2x.png")
    q = parse_qs(u.query)
    assert q["assets"] == ["red", "green", "blue"] and q["nodata"] == ["0"]
    assert q["rescale"] == ["7273,18182"] * 3


def test_ogc_tiles_path_is_row_then_col(client):
    a = client.get("/collections/3dep-hillshade/map/tiles/WebMercatorQuad512/12/1531/1218").headers["location"]
    b = client.get("/xyz/3dep-hillshade/12/1218/1531").headers["location"]
    assert a == b and "exportImage" in a and "Hillshade" in a


def test_proxy_returns_the_upstream_bytes(client, monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, content=PNG, headers={"content-type": "image/png"})

    monkeypatch.setattr(R, "_client", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    r = client.get("/xyz/ct-ortho-truecolor/16/19490/24506.png?upstream=proxy")
    assert r.status_code == 200 and r.content == PNG
    assert r.headers["x-ycgs-provider"] == "esri" and "s-maxage" in r.headers["cache-control"]
    assert seen and "Ortho_2023" in seen[0]


@pytest.mark.parametrize("ctype,body", [
    ("text/plain;charset=utf-8", b'{"error":{"code":400,"message":"Unable to complete operation."}}'),  # Esri
    ("application/vnd.ogc.se_xml", b"<ServiceExceptionReport/>"),  # GIBS WMS
])
def test_proxy_never_caches_an_error_sent_as_200(client, monkeypatch, ctype, body):
    monkeypatch.setattr(R, "_client", httpx.AsyncClient(transport=httpx.MockTransport(
        lambda req: httpx.Response(200, content=body, headers={"content-type": ctype}))))
    r = client.get("/xyz/ct-ortho-truecolor/16/19490/24506.png?upstream=proxy")
    assert r.status_code == 502 and r.headers["cache-control"] == "no-store"
    assert "not an image" in r.json()["detail"]


def test_proxy_turns_a_providers_429_into_503(client, monkeypatch):
    monkeypatch.setattr(R, "_client", httpx.AsyncClient(transport=httpx.MockTransport(
        lambda req: httpx.Response(429, text="slow down", headers={"retry-after": "5"}))))
    r = client.get("/xyz/ct-ortho-truecolor/16/19490/24506.png?upstream=proxy")
    assert r.status_code == 503 and r.headers["cache-control"] == "no-store"
    assert r.headers["retry-after"] == "5"


def test_pc_tile_without_scenes_is_empty(client, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/register"):
            return httpx.Response(200, json={"id": "s1"})
        return httpx.Response(404, json={"error": {"code": "ResourceNotFound", "message": "No assets found for tile"}})

    monkeypatch.setattr(R, "_client", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    r = client.get("/xyz/naip-truecolor/15/9672/12312.png?upstream=proxy")
    assert r.status_code == 204 and r.headers["x-ycgs-provider"] == "pc"


def test_upstream_mode_default_from_env(client, monkeypatch):
    monkeypatch.setenv("YCGS_UPSTREAM_MODE", "proxy")
    monkeypatch.setattr(R, "_client", httpx.AsyncClient(transport=httpx.MockTransport(
        lambda req: httpx.Response(200, content=PNG, headers={"content-type": "image/png"}))))
    assert client.get("/xyz/smap-rootzone/3/2/2.png?provider=gibs").status_code == 200
    assert client.get("/xyz/smap-rootzone/3/2/2.png?provider=gibs&upstream=redirect").status_code == 302


def test_tiler_products_only_in_their_region(client, monkeypatch):
    monkeypatch.setenv("YCGS_DEPLOYMENT", "noaa")
    r = client.get("/xyz/viirs-nightlights/8/75/94.png")
    assert r.status_code == 421 and "nasa" in r.json()["detail"]
    # outside providers work from any region
    assert client.get("/xyz/smap-rootzone/3/2/2.png?provider=gibs").status_code == 302


def test_tiler_target_is_the_preset_tile():
    t = R.resolve("viirs-lst", "tile", 6, 18, 23, {"provider": "tiler"})
    assert t.path == "/datasets/viirs-lst-daily/celsius/tiles/WebMercatorQuad/6/18/23.png"
    q = dict(t.params)
    assert q["datetime"] == "2026-06-03T00:00:00Z/2026-06-03T23:59:59Z" and q["tilesize"] == "512"
    t = R.resolve("goes-lst", "tile", 5, 9, 11, {"datetime": "2026-06-03T18:20:00Z"})
    assert dict(t.params)["datetime"] == "2026-06-03T18:00:00Z"
    t = R.resolve("viirs-nightlights", "tile", 8, 75, 94, {})
    assert dict(t.params)["rescale"] == "-0.30103,2.30103"


def test_outside_coverage_is_an_empty_tile(client):
    r = client.get("/xyz/goes-lst/3/0/0.png")  # far outside the GOES-East CONUS sector
    assert r.status_code == 204 and r.headers["x-ycgs-provider"] == "none"


def test_maps(client, monkeypatch):
    """In the tiler's own app too (local runs); test_ogc_maps.py has the details."""
    outside = Outside()
    monkeypatch.setattr(R, "_client", outside.client())
    r = client.get("/collections/3dep-elevation/map?bbox=-72.95,41.29,-72.9,41.33&width=800&height=600")
    assert r.status_code == 200 and r.headers["content-bbox"] == "-72.95,41.29,-72.9,41.33"
    q = parse_qs(urlparse(outside.log[-1]).query)
    assert q["size"] == ["800,600"] and q["bboxSR"] == ["4326"] and q["format"] == ["png32"]
    assert client.get("/collections/3dep-elevation/map").status_code == 200  # a default view
    assert client.get("/collections/streetmap-osm/map?bbox=-73,41,-72,42").status_code == 501


def test_periods():
    p = P.get("landsat-truecolor")
    per = P.period(p, None)
    assert P.iso(per.start) == "2024-08-27T00:00:00Z" and P.iso(per.end) == "2024-08-28T00:00:00Z"
    assert P.period(P.get("viirs-nightlights"), "2025").end.year == 2026
    assert P.period(P.get("3dep-elevation"), None) is None
    with pytest.raises(P.ProductError):
        P.period(p, "yesterday")


def test_pc_search_body_filters():
    body = P.pc_search_body(P.get("landsat-lst").providers["pc"], P.period(P.get("landsat-lst"), None))
    ops = [a["op"] for a in body["filter"]["args"]]
    assert ops == ["anyinteracts", "in", "<="]
    assert body["filter"]["args"][2]["args"] == [{"property": "eo:cloud_cover"}, 20]


def test_cors_preflight(client):
    r = client.options("/xyz/goes-lst/5/9/11.png", headers={
        "Origin": "http://localhost:8090", "Access-Control-Request-Method": "GET"})
    assert r.status_code == 200


def test_pc_search_ids_are_renewed(monkeypatch):
    calls = []
    monkeypatch.setattr(R, "_register", lambda body: calls.append(1) or f"id{len(calls)}")
    R._pc_search.cache_clear()
    t = [1000.0]
    monkeypatch.setattr(R.time, "time", lambda: t[0])
    assert R.pc_search('{"a": 1}') == "id1"
    assert R.pc_search('{"a": 1}') == "id1"
    t[0] += R.PC_SEARCH_TTL_S
    assert R.pc_search('{"a": 1}') == "id2"


def test_basemaps_always_redirect(client):
    r = client.get("/xyz/streetmap-esri/12/1218/1531.png?upstream=proxy")
    assert r.status_code == 302
    assert r.headers["location"] == (
        "https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/12/1531/1218")


def test_planet_needs_the_users_key(client):
    assert client.get("/xyz/planet-truecolor/10/301/385.png?datetime=2026-07").status_code == 401
    r = client.get("/xyz/planet-truecolor/10/301/385.png?datetime=2026-07&api_key=abc")
    assert r.status_code == 302
    assert r.headers["location"] == ("https://tiles.planet.com/basemaps/v1/planet-tiles/global_monthly_2026_07_mosaic"
                                     "/gmap/10/301/385.png?api_key=abc")


def test_year_variants_pick_the_service(client):
    loc = client.get("/xyz/ct-ortho-truecolor/14/4867/6127.png?datetime=1934").headers["location"]
    assert "/Mosaic_1934_MAGIC/ImageServer/exportImage" in loc and "bandIds" not in loc
    loc = client.get("/xyz/ct-ortho-cir/14/4867/6127.png?datetime=2016").headers["location"]
    assert "/Ortho_2016/ImageServer/exportImage" in loc and parse_qs(urlparse(loc).query)["bandIds"] == ["3,0,1"]
    loc = client.get("/xyz/ct-lidar-hillshade/14/4867/6127.png?datetime=2016").headers["location"]
    assert "/Statewide2016/ImageServer" in loc
    r = client.get("/xyz/ct-ortho-cir/14/4867/6127.png?datetime=1990")
    assert r.status_code == 404 and "1990" in r.json()["detail"]


@pytest.mark.parametrize("pid,year,service,z_factor", [
    ("ct-lidar-elevation", None, "Statewide2023", 1), ("ct-lidar-elevation", "2023", "Statewide2023", 1),
    ("ct-lidar-elevation", "2016", "Statewide2016", 0.3048006096),
    ("ct-lidar-hillshade", None, "Statewide2023", 1), ("ct-lidar-hillshade", "2023", "Statewide2023", 1),
    ("ct-lidar-hillshade", "2016", "Statewide2016", 0.3048006096),
    ("ct-lidar-surface", None, "MaxSurfaceHeight_2023", 0.3048006096)])
@pytest.mark.parametrize("epsg", [3857, 6434])
def test_lidar_relief_uses_each_services_units(pid, year, service, z_factor, epsg):
    """Heights are in feet everywhere; ZFactor converts them to the units of the service's own grid (feet in
    2023, meters in the others), whatever CRS is asked for."""
    p = P.products()[pid]
    url = P.esri_target(P.variant(p, p.providers["esri"], P.period(p, year)), WIDE_BBOX, 256, 256, "png", epsg).url
    rule = json.loads(parse_qs(urlparse(url).query)["renderingRule"][0])
    assert f"/{service}/ImageServer/" in url
    assert rule["rasterFunction"] == ("Hillshade" if pid.endswith("hillshade") else "ShadedRelief")
    assert rule["rasterFunctionArguments"]["ZFactor"] == z_factor
    assert ("ColorRamp" in rule["rasterFunctionArguments"]) == (not pid.endswith("hillshade"))


def _esri_maps() -> list[tuple[str, str | None]]:
    """Every collection an ArcGIS ImageServer renders, with each year that has its own service."""
    out = []
    for pid, p in P.products().items():
        if cfg := p.providers.get("esri"):
            out += [(pid, year) for year in cfg.get("variants") or [None]]
    return out


# 900 x 450 m on Yale Science Hill as a square image: the shapes differ on purpose
WIDE_BBOX = (-8118203.253, 5059353.235, -8117303.253, 5059803.235)


def _esri_map_url(pid: str, year: str | None) -> str:
    query = {"provider": "esri"} | ({"datetime": year} if year else {})
    return R.resolve(pid, "map", None, None, None, query, bbox=WIDE_BBOX, width=256, height=256).url


def test_esri_maps_cover_every_service():
    urls = [_esri_map_url(pid, year) for pid, year in _esri_maps()]
    assert {pid for pid, _ in _esri_maps()} == {
        "3dep-elevation", "3dep-hillshade", "ct-ortho-truecolor", "ct-ortho-cir",
        "ct-lidar-elevation", "ct-lidar-hillshade", "ct-lidar-surface"}
    assert len({urlparse(u).path for u in urls}) == 12  # each year picks its own service


@pytest.mark.parametrize("pid,year", _esri_maps())
def test_esri_maps_keep_the_requested_bbox(pid, year):
    """ArcGIS widens a bbox whose shape is not the image's unless told not to."""
    q = parse_qs(urlparse(_esri_map_url(pid, year)).query)
    assert q["adjustAspectRatio"] == ["false"]
    assert [float(v) for v in q["bbox"][0].split(",")] == list(WIDE_BBOX) and q["size"] == ["256,256"]


@pytest.mark.live
@pytest.mark.parametrize("pid,year", _esri_maps())
def test_esri_services_return_the_requested_extent(pid, year):
    """What each service says it rendered (f=json), for the URL a map is fetched from."""
    url = httpx.URL(_esri_map_url(pid, year)).copy_set_param("f", "json")
    e = httpx.get(url, timeout=60).raise_for_status().json()["extent"]
    assert (e["xmin"], e["ymin"], e["xmax"], e["ymax"]) == pytest.approx(WIDE_BBOX, abs=0.01)


def test_window_options(client, monkeypatch):
    bodies = []
    monkeypatch.setattr(R, "pc_search", lambda body: bodies.append(body) or "search123")
    loc = client.get("/xyz/landsat-truecolor/12/1218/1531.png?datetime=2024-06-01T00:00:00Z/2024-09-01T00:00:00Z"
                     "&pixel_selection=median&max_cloud_cover=35").headers["location"]
    q = parse_qs(urlparse(loc).query)
    assert q["pixel_selection"] == ["median"]
    assert q["exitwhenfull"] == ["false"] and q["skipcovered"] == ["false"]  # every image of the window
    assert '"eo:cloud_cover"}, 35.0]' in bodies[-1] and "2024-06-01T00:00:00Z" in bodies[-1]
    assert client.get("/xyz/landsat-truecolor/12/1218/1531.png?pixel_selection=max").status_code == 400
    assert client.get("/xyz/landsat-truecolor/12/1218/1531.png?max_cloud_cover=x").status_code == 400
    t = R.resolve("nisar-hh", "tile", 12, 1218, 1531, {"datetime": "2026-07-01/2026-07-20", "pixel_selection": "mean"})
    assert ("pixel_selection", "mean") in t.params and ("exitwhenfull", "false") in t.params
    t = R.resolve("nisar-hh", "tile", 12, 1218, 1531, {"datetime": "2026-07-01/2026-07-20", "pixel_selection": "first"})
    assert "exitwhenfull" not in dict(t.params)
    t = R.resolve("era5-t2m", "tile", 3, 2, 2, {"pixel_selection": "mean"})
    assert "pixel_selection" not in dict(t.params)  # only presets that take it


def test_times_are_the_presets(client, monkeypatch):
    assert client.get("/collections/landsat-truecolor/times").status_code == 404
    t = R.times_target("era5-t2m", {"start": "2026-07-01", "end": "2026-07-02", "x": "1"})
    assert t.path == "/datasets/era5-land-t2m/times" and dict(t.params) == {"start": "2026-07-01", "end": "2026-07-02"}
    monkeypatch.setenv("YCGS_DEPLOYMENT", "noaa")
    assert client.get("/collections/era5-t2m/times").status_code == 421


def test_pmtiles_only_for_default_options():
    assert R.hybrid_applies("landsat-truecolor", {"datetime": "2024-08-27"})
    assert R.hybrid_applies("landsat-truecolor", {"max_cloud_cover": "20"})
    assert not R.hybrid_applies("landsat-truecolor", {"max_cloud_cover": "50"})
    assert not R.hybrid_applies("landsat-truecolor", {"pixel_selection": "median"})
    assert not R.hybrid_applies("smap-rootzone", {"provider": "gibs"})


def test_api_documentation(client):
    from openapi_spec_validator import validate

    from ycgs_titiler.ogc import openapi

    r = client.get("/openapi.json")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/vnd.oai.openapi+json")
    spec = r.json()
    validate(spec)  # OpenAPI 3.1
    cid = spec["paths"]["/xyz/{collectionId}/{z}/{x}/{y}.png"]["get"]["parameters"][0]["schema"]
    assert cid["enum"] == list(P.products())  # follows products.yaml
    docs = client.get("/docs")
    assert docs.status_code == 200 and "text/html" in docs.headers["content-type"]
    assert f"@scalar/api-reference@{openapi.SCALAR_VERSION}" in docs.text and '"/openapi.json"' in docs.text
    links = {link["rel"]: link["href"] for link in client.get("/").json()["links"]}
    assert links["service-desc"] == "/openapi.json" and links["service-doc"] == "/docs"
    assert links["data"] == "/collections"
