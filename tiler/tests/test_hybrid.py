"""Hybrid dispatcher: tiles from PMTiles when an archive covers them, else the providers."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from obstore.store import LocalStore
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import Writer

from ycgs_titiler.main import create_app
from ycgs_titiler.ogc import hybrid as H
from ycgs_titiler.ogc import products as P
from ycgs_titiler.ogc import router as R
from ycgs_titiler.settings import settings

TILES = {(11, 604, 765): b"RIFF-tile-a", (11, 605, 765): b"RIFF-tile-b", (12, 1209, 1531): b"RIFF-tile-c"}


@pytest.fixture
def bucket(tmp_path):
    key = "landsat-truecolor/20240827T0000.webp.pmtiles"
    (tmp_path / "landsat-truecolor").mkdir()
    with open(tmp_path / key, "wb") as f:
        w = Writer(f)
        for t in sorted(TILES, key=lambda t: zxy_to_tileid(*t)):
            w.write_tile(zxy_to_tileid(*t), TILES[t])
        w.finalize({"tile_type": TileType.WEBP, "tile_compression": Compression.NONE, "min_zoom": 11, "max_zoom": 12,
                    "min_lon_e7": -740000000, "min_lat_e7": 405000000, "max_lon_e7": -720000000, "max_lat_e7": 420000000,
                    "center_zoom": 12, "center_lon_e7": -729000000, "center_lat_e7": 413000000}, {})
    per = P.period(P.get("landsat-truecolor"), None)
    index = {"products": {"landsat-truecolor": [{"key": key, "datetime": per.key, "bounds": [-74, 40.5, -72, 42],
                                                 "min_zoom": 11, "max_zoom": 12, "tile_type": "webp"}]}}
    (tmp_path / "index.json").write_text(json.dumps(index))
    return LocalStore(str(tmp_path))


def test_reads_tiles_from_the_archive(bucket):
    src = H.PMTilesSource("s3://b/index.json", store=bucket)
    got = asyncio.run(src.tile("landsat-truecolor", 12, 1209, 1531, {}))
    assert got == (b"RIFF-tile-c", "image/webp")
    assert asyncio.run(src.tile("landsat-truecolor", 11, 605, 765, {}))[0] == b"RIFF-tile-b"


def test_falls_through(bucket):
    src = H.PMTilesSource("s3://b/index.json", store=bucket)
    assert asyncio.run(src.tile("landsat-truecolor", 12, 1300, 1531, {})) is None  # not in the archive
    assert asyncio.run(src.tile("landsat-truecolor", 12, 1209, 1531, {"datetime": "2024-09-12"})) is None  # other day
    assert asyncio.run(src.tile("landsat-truecolor", 13, 2418, 3062, {})) is None  # finer than the archive
    assert asyncio.run(src.tile("naip-truecolor", 12, 1209, 1531, {})) is None  # no archive


def test_dispatcher_serves_pmtiles_first(bucket, monkeypatch):
    monkeypatch.setattr(settings, "features", "ogc")
    monkeypatch.setattr(settings, "origin_verify", None)
    monkeypatch.setattr(settings, "pmtiles_index", "s3://b/index.json")
    monkeypatch.setattr(H, "S3Store", lambda bucket_name: bucket)
    monkeypatch.setattr(R, "pc_search", lambda body: "search123")
    c = TestClient(create_app(), follow_redirects=False)
    r = c.get("/xyz/landsat-truecolor/12/1209/1531")  # as it is in the archive
    assert r.status_code == 200 and r.content == b"RIFF-tile-c"
    assert r.headers["x-ycgs-provider"] == "pmtiles" and r.headers["content-type"] == "image/webp"
    assert c.get("/xyz/landsat-truecolor/12/1209/1531.webp").status_code == 502  # not really an image
    r = c.get("/xyz/landsat-truecolor/12/1300/1531.png")
    assert r.status_code == 302 and r.headers["x-ycgs-provider"] == "pc"
    # an explicit provider skips the archives
    assert c.get("/xyz/landsat-truecolor/12/1209/1531.png?provider=pc").status_code == 302


def test_archives_are_cached_by_key_and_size(bucket, monkeypatch):
    """A rebuild gets a new key (a new build prefix), and the cache also tells archives apart by size; archives
    no longer in the index are dropped when it is reloaded."""
    src = H.PMTilesSource("s3://b/index.json", store=bucket)
    asyncio.run(src.tile("landsat-truecolor", 12, 1209, 1531, {}))
    assert list(src.archives) == [("landsat-truecolor/20240827T0000.webp.pmtiles", None)]
    index = json.loads(bytes(asyncio.run(bucket.get_async("index.json")).bytes()))
    index["products"]["landsat-truecolor"][0]["bytes"] = 1234
    bucket.put("index.json", json.dumps(index).encode())
    monkeypatch.setattr(H, "INDEX_TTL_S", -1)  # reload on the next request
    asyncio.run(src.tile("landsat-truecolor", 12, 1209, 1531, {}))
    assert list(src.archives) == [("landsat-truecolor/20240827T0000.webp.pmtiles", 1234)]


def test_index_is_read_on_a_machine_that_just_started(bucket, monkeypatch):
    """time.monotonic() counts from the machine's start on Linux, so it is only seconds in a new Lambda."""
    clock = SimpleNamespace(now=5.0)
    monkeypatch.setattr(H, "time", SimpleNamespace(monotonic=lambda: clock.now))
    src = H.PMTilesSource("s3://b/index.json", store=bucket)
    assert asyncio.run(src.tile("landsat-truecolor", 12, 1209, 1531, {})) == (b"RIFF-tile-c", "image/webp")
    bucket.put("index.json", b'{"products": {}}')
    clock.now += H.INDEX_TTL_S  # still kept for INDEX_TTL_S
    assert asyncio.run(src.tile("landsat-truecolor", 12, 1209, 1531, {})) is not None
    clock.now += 1
    assert asyncio.run(src.tile("landsat-truecolor", 12, 1209, 1531, {})) is None
