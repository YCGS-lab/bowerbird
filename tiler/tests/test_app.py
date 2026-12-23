import pytest
import yaml
from fastapi.testclient import TestClient

from ycgs_titiler import presets
from ycgs_titiler.main import create_app
from ycgs_titiler.settings import settings


@pytest.fixture
def client(tmp_path, monkeypatch, era5_like):
    """App with a one-dataset catalog pointing at a local Zarr, behind the CloudFront secret."""
    catalog = {
        "aoi": [-73.05, 41.25, -72.79, 41.36],
        "datasets": {
            "t2m": {
                "title": "test",
                "deployment": "ecmwf",
                "backend": "xarray",
                "params": {"url": era5_like, "variables": ["2m_temperature"]},
                "time": {"kind": "dimension", "dim": "time", "default": "2026-07-20T12:00:00"},
                "renders": {
                    "celsius": {"title": "C", "params": {"expression": "b1-273.15", "rescale": "0,30"}},
                    "diff": {"title": "d", "params": {"expression": "b2-b1"}, "two_times": True},
                },
            }
        },
    }
    path = tmp_path / "datasets.yaml"
    path.write_text(yaml.safe_dump(catalog))
    monkeypatch.setenv("YCGS_DATASETS_FILE", str(path))
    monkeypatch.setattr(settings, "origin_verify", "s3cret")
    presets.catalog.cache_clear()
    yield TestClient(create_app(), headers={"x-origin-verify": "s3cret"})
    presets.catalog.cache_clear()


# region origin-verify
def test_requests_without_cloudfront_secret_are_rejected(client):
    r = client.get("/healthz", headers={"x-origin-verify": "wrong"})
    assert r.status_code == 403


# endregion origin-verify


def test_preset_tile_cache_and_time_headers(client):
    r = client.get("/datasets/t2m/celsius/tiles/WebMercatorQuad/9/150/190.png?datetime=2026-07-20T05:00")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "image/png"
    # settled (more than 7 days ago): a year in CloudFront, a day in browsers
    assert r.headers["cache-control"] == "public, max-age=86400, s-maxage=31536000"
    assert r.headers["x-ycgs-datetime"] == "2026-07-20T05:00"


def test_recent_fixed_times_are_cached_a_day(client, monkeypatch):
    from ycgs_titiler import router

    monkeypatch.setattr(router, "is_settled", lambda ds, end, static: False)
    r = client.get("/datasets/t2m/celsius/tiles/WebMercatorQuad/9/150/190.png?datetime=2026-07-20T05:00")
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "public, max-age=86400"


def test_preset_errors_are_not_cached(client):
    r = client.get("/datasets/t2m/diff/tiles/WebMercatorQuad/9/150/190.png")
    assert r.status_code == 400
    assert r.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "path",
    [
        "/datasets/nope/x/tiles/WebMercatorQuad/1/0/0.png",  # unknown dataset
        "/datasets/t2m/celsius/tiles/WebMercatorQuad/9/150/190.png?foo=1",  # parameter not allowed
        "/datasets/t2m/diff/tiles/WebMercatorQuad/9/150/190.png",  # no datetime2
    ],
)
def test_preset_errors_have_cors_headers(client, path):
    """PresetMiddleware's own errors pass through CORSMiddleware, so browsers can read them."""
    r = client.get(path, headers={"origin": "https://example.org"})
    assert r.status_code in (400, 404)
    assert r.headers["access-control-allow-origin"] == "*"
    assert r.headers["cache-control"] == "no-store"


def test_preset_point_value(client):
    r = client.get("/datasets/t2m/diff/point/-73.0,41.3?datetime=2026-07-20T06:00&datetime2=2026-07-20T09:00")
    assert r.status_code == 200, r.text
    assert r.json()["values"] == [pytest.approx(3.0)]


def test_tilejson_uses_cloudfront_host(client):
    r = client.get(
        "/datasets/t2m/celsius/WebMercatorQuad/tilejson.json?datetime=2026-07-20T05:00",
        headers={"x-ycgs-host": "tiles.example.org"},
    )
    assert r.status_code == 200
    assert r.json()["tiles"][0].startswith(
        "https://tiles.example.org/datasets/t2m/celsius/tiles/WebMercatorQuad/{z}/{x}/{y}.png?datetime="
    )


def test_catalog_and_times(client):
    assert client.get("/datasets").json()["t2m"]["deployment"] == "ecmwf"
    r = client.get("/datasets/t2m/times?start=2026-07-20T10:00&end=2026-07-20T12:00")
    assert r.status_code == 200, r.text
    assert [t["datetime"] for t in r.json()["times"]] == [
        "2026-07-20T10:00:00Z",
        "2026-07-20T11:00:00Z",
        "2026-07-20T12:00:00Z",
    ]


def test_times_from_a_store_whose_times_are_out_of_order(client, monkeypatch):
    """ECMWF's ARCO store briefly holds its times out of order; pandas then refuses a label slice
    (a KeyError, answered as a 404 cacheable for an hour). The list comes back sorted, each time once."""
    import numpy as np
    import pandas as pd
    import xarray as xr

    from ycgs_titiler import readers

    times = pd.to_datetime(
        [
            "2026-07-20T11:00",
            "2026-07-20T09:00",
            "2026-07-20T12:00",
            "2026-07-20T10:00",
            "2026-07-20T11:00",
            "2026-07-20T13:00",
        ]
    )
    xds = xr.Dataset({"2m_temperature": ("time", np.zeros(times.size))}, coords={"time": times})
    with pytest.raises(KeyError):  # what the label slice did
        xds["time"].sel(time=slice("2026-07-20T09:30", "2026-07-20T12:00"))
    monkeypatch.setattr(readers, "open_dataset", lambda url, group=None: xds)
    r = client.get("/datasets/t2m/times?start=2026-07-20T09:30&end=2026-07-20T12:00")
    assert r.status_code == 200, r.text
    assert [t["datetime"] for t in r.json()["times"]] == [
        "2026-07-20T10:00:00Z",
        "2026-07-20T11:00:00Z",
        "2026-07-20T12:00:00Z",
    ]


def test_times_when_the_data_host_fails_are_503_and_not_cached(client, monkeypatch):
    from ycgs_titiler import readers

    def fail(url, group=None):
        raise OSError("connection reset")

    monkeypatch.setattr(readers, "open_dataset", fail)
    r = client.get("/datasets/t2m/times?start=2026-07-20T10:00&end=2026-07-20T12:00")
    assert r.status_code == 503, r.text
    assert r.headers["cache-control"] == "no-store" and r.headers["retry-after"] == "60"


@pytest.mark.parametrize(
    "message,status",
    [
        ("HTTP response code: 429", 503),  # CHIRPS's host throttling AWS
        ("HTTP response code: 503", 503),
        ("HTTP response code: 404", 500),
        ("not recognized as a supported file format", 500),
    ],
)
def test_remote_file_errors(client, message, status):
    from rasterio.errors import RasterioIOError

    def boom():
        raise RasterioIOError(message)

    client.app.add_api_route("/boom", boom)
    r = client.get("/boom")
    assert r.status_code == status and r.headers["cache-control"] == "no-store"
    assert ("retry-after" in r.headers) == (status == 503)


def test_xarray_endpoint_multi_variable(client, multivar_nc):
    r = client.get(
        "/xarray/point/-72.9,41.3", params={"url": multivar_nc, "variables": ["a", "b"], "expression": "b1*b2"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["values"] == [pytest.approx(4.0)]


def test_cmr_mount_includes_grouped_backend(monkeypatch):
    monkeypatch.setenv("TITILER_CMR_EARTHDATA_USERNAME", "user")
    monkeypatch.setenv("TITILER_CMR_EARTHDATA_PASSWORD", "pass")
    monkeypatch.setattr(settings, "features", "cmr")
    monkeypatch.setattr(settings, "origin_verify", None)
    client = TestClient(create_app())
    paths = client.get("/cmr/api").json()["paths"]
    assert "/xarray/tiles/{tileMatrixSetId}/{z}/{x}/{y}.{format}" in paths
    assert "/xarray-grouped/tiles/{tileMatrixSetId}/{z}/{x}/{y}.{format}" in paths
    assert "/rasterio/tiles/{tileMatrixSetId}/{z}/{x}/{y}.{format}" in paths
    TestClient(create_app())  # creating the app again doesn't register the routes twice


@pytest.mark.live
def test_live_goes_tile():
    """Real GOES-19 scan from the public NOAA bucket (pytest -m live)."""
    monkeypatch_free = TestClient(create_app())
    r = monkeypatch_free.get(
        "/datasets/goes19-abi/truecolor/tiles/WebMercatorQuad/6/18/23.png?datetime=2026-06-03T18:00Z"
    )
    assert r.status_code == 200, r.text
    assert r.headers["x-ycgs-datetime"] == "2026-06-03T18:01:17Z"
