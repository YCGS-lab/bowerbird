"""Router Lambda: answers metadata and outside providers itself, invokes the tiler for the rest."""

import base64
import importlib
import io
import json
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient


class FakeLambda:
    def __init__(self):
        self.events = []

    def invoke(self, FunctionName, Payload):
        ev = json.loads(Payload)
        self.events.append((FunctionName, ev))
        out = {"statusCode": 200, "headers": {"content-type": "image/png", "x-ycgs-provider": "tiler"},
               "body": base64.b64encode(b"PNGDATA").decode(), "isBase64Encoded": True}
        return {"Payload": io.BytesIO(json.dumps(out).encode())}


@pytest.fixture
def router(monkeypatch):
    monkeypatch.setenv("YCGS_TILER_FUNCTION", "tiler-noaa:live")
    monkeypatch.setenv("YCGS_DEPLOYMENT", "noaa")
    monkeypatch.delenv("YCGS_PMTILES_INDEX", raising=False)
    import ycgs_titiler.router_handler as rh

    rh = importlib.reload(rh)
    fake = FakeLambda()
    monkeypatch.setattr(rh, "_lambda", fake)
    monkeypatch.setattr(rh.R, "pc_search", lambda body: "search123")
    return TestClient(rh.app, follow_redirects=False), fake


def test_outside_providers_without_the_tiler(router):
    c, fake = router
    r = c.get("/xyz/landsat-truecolor/11/604/765.png")
    assert r.status_code == 302 and "planetarycomputer" in r.headers["location"]
    assert c.get("/collections").status_code == 200
    assert fake.events == []


def test_tiler_products_are_invoked(router):
    c, fake = router
    r = c.get("/xyz/goes-lst/5/9/11.png", headers={"authorization": "Bearer x", "host": "abc.example"})
    assert r.status_code == 200 and r.content == b"PNGDATA" and r.headers["x-ycgs-provider"] == "tiler"
    fn, ev = fake.events[0]
    assert fn == "tiler-noaa:live"
    assert ev["rawPath"] == "/datasets/goes19-lst/celsius/tiles/WebMercatorQuad/5/9/11.png"
    assert "datetime=2026-06-03T18" in ev["rawQueryString"] and "tilesize=512" in ev["rawQueryString"]
    assert "authorization" not in ev["headers"] and ev["headers"]["x-ycgs-host"] == "abc.example"


def test_everything_else_goes_to_the_tiler(router):
    c, fake = router
    assert c.get("/datasets/goes19-lst").status_code == 200
    assert fake.events[0][1]["rawPath"] == "/datasets/goes19-lst"


def test_router_serves_the_documentation(router):
    c, fake = router
    assert c.get("/openapi.json").json()["openapi"] == "3.1.0"
    assert "Scalar.createApiReference" in c.get("/docs").text
    assert not fake.events  # answered by the router, no tiler Invoke


def test_router_imports_nothing_heavy():
    code = ("import sys, os; os.environ['YCGS_TILER_FUNCTION']='x'; import ycgs_titiler.router_handler; "
            "print(sorted(m for m in ('rasterio','xarray','numpy','pandas','titiler','rio_tiler') if m in sys.modules))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.strip() == "[]"


def test_router_checks_the_origin_secret(monkeypatch):
    monkeypatch.setenv("YCGS_TILER_FUNCTION", "tiler-noaa:live")
    monkeypatch.setenv("YCGS_ORIGIN_VERIFY", "s3cret")
    monkeypatch.setenv("YCGS_CORS_ORIGINS", "https://site.example")
    import ycgs_titiler.router_handler as rh

    rh = importlib.reload(rh)
    fake = FakeLambda()
    monkeypatch.setattr(rh, "_lambda", fake)
    c = TestClient(rh.app, follow_redirects=False)
    assert c.get("/collections").status_code == 403
    r = c.get("/collections", headers={"x-origin-verify": "s3cret", "origin": "https://site.example"})
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == "https://site.example"
    c.get("/xyz/goes-lst/5/9/11.png", headers={"x-origin-verify": "s3cret"})
    assert fake.events[-1][1]["headers"]["x-origin-verify"] == "s3cret"  # the tiler checks it too
    monkeypatch.delenv("YCGS_ORIGIN_VERIFY")
    monkeypatch.delenv("YCGS_CORS_ORIGINS")
    importlib.reload(rh)


def test_healthz_names_no_function(router):
    c, _ = router
    body = c.get("/healthz").json()
    assert body["role"] == "router" and "tiler" not in body
    assert "arn:" not in json.dumps(body)
