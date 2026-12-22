"""Static PMTiles of rendered map tiles (back-end 3), with what they cost to make.

    python -m ycgs_titiler.pmtiles_build build --product landsat-truecolor \\
        --bbox -73.05,41.2,-72.75,41.45 --zooms 7-11 --out landsat.pmtiles
    python -m ycgs_titiler.pmtiles_build sample --out-dir out/      # every product, the benchmark sample
    python -m ycgs_titiler.pmtiles_build sites --product P --plan '[{"site": "new-haven", "bbox": [...],
        "zooms": [12, 18], "datetime": "2023"}, ...]' --out-dir out/  # places (scripts/pmtiles/sites.yaml)
    python -m ycgs_titiler.pmtiles_build index --bucket B [--prefix P]   # index.json for the hybrid

Tiles are 512 x 512 Web Mercator tiles, rendered server side exactly as the
OGC dispatcher renders them (ogc/), in this process:

- Landsat: read and rendered here with rio-tiler from the COGs (a mosaic of
  the day's scenes, first valid pixel), from Planetary Computer
  (--landsat-source pc, local runs) or the USGS requester-pays bucket
  (--landsat-source aws, in us-west-2: Batch). So its cost is real
  rendering, the basis of the Landsat extrapolations.
- Tiler-rendered products (NISAR, SMAP, CHIRPS, VIIRS, GOES, Black Marble,
  ERA5): the tiler's preset path, in process (provider=tiler).
- Outside providers (NAIP from PC, Esri, GIBS): fetched (upstream=proxy);
  their cost is mostly network and the provider's.

Every tile is (re-)encoded to one format per archive (WebP: lossy for
imagery, lossless otherwise; or PNG), and empty tiles are left out. A JSON
report (--metrics) records wall time, CPU time, peak memory, tiles and bytes
per zoom, render time per tile and archive size.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import io
import json
import math
import os
import re
import resource
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import numpy as np
from PIL import Image
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import Writer

from .ogc import path as bench_path
from .ogc import products as P

IMAGERY = {"landsat-truecolor", "landsat-cir", "landsat-veg", "landsat-urban", "naip-truecolor", "naip-cir",
           "ct-ortho-truecolor", "ct-ortho-cir"}
REGION = (-73.05, 41.20, -72.75, 41.45)  # Greater New Haven (default bbox of `build`)


# region tiles
def lonlat_tile(lon: float, lat: float, z: int) -> tuple[int, int]:
    n = 2**z
    x = (lon + 180) / 360 * n
    s = math.sin(math.radians(max(min(lat, 85.0511), -85.0511)))
    y = (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n
    return min(int(x), n - 1), min(int(y), n - 1)


def tiles_for(bbox: tuple[float, float, float, float], zooms: range) -> list[tuple[int, int, int]]:
    out = []
    for z in zooms:
        x0, y1 = lonlat_tile(bbox[0], bbox[1], z)
        x1, y0 = lonlat_tile(bbox[2], bbox[3], z)
        out += [(z, x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]
    return sorted(out, key=lambda t: zxy_to_tileid(*t))


def view_tiles(bbox: tuple[float, float, float, float], zooms: range,
               view: tuple[int, int] = (1400, 900)) -> list[tuple[int, int, int]]:
    """Tiles of a place at each zoom: its bbox, or at least a `view` (pixels) centered on it, as a map opened
    on the place shows it."""
    out = []
    for z in zooms:
        n = 2**z
        (x0, y1), (x1, y0) = (_frac_tile(bbox[0], bbox[1], z), _frac_tile(bbox[2], bbox[3], z))
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        hw, hh = view[0] / 2 / 512, view[1] / 2 / 512
        xs = range(max(0, math.floor(min(x0, cx - hw))), min(n - 1, math.floor(max(x1, cx + hw))) + 1)
        ys = range(max(0, math.floor(min(y0, cy - hh))), min(n - 1, math.floor(max(y1, cy + hh))) + 1)
        out += [(z, x, y) for x in xs for y in ys]
    return sorted(out, key=lambda t: zxy_to_tileid(*t))


def _frac_tile(lon: float, lat: float, z: int) -> tuple[float, float]:
    n = 2**z
    s = math.sin(math.radians(max(min(lat, 85.0511), -85.0511)))
    return (lon + 180) / 360 * n, (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n


def tile_count(bbox, zooms: range) -> int:
    n = 0
    for z in zooms:
        x0, y1 = lonlat_tile(bbox[0], bbox[1], z)
        x1, y0 = lonlat_tile(bbox[2], bbox[3], z)
        n += (x1 - x0 + 1) * (y1 - y0 + 1)
    return n


# endregion tiles


# region encode
def encode(data: bytes | np.ndarray, fmt: str, lossy: bool) -> bytes | None:
    """Re-encode a rendered tile; None if it has no visible pixel."""
    img = Image.open(io.BytesIO(data)) if isinstance(data, bytes | bytearray) else Image.fromarray(data)
    img = img.convert("RGBA")
    alpha = np.asarray(img.getchannel("A"))
    if not alpha.any():
        return None
    if alpha.all():
        img = img.convert("RGB")
    buf = io.BytesIO()
    if fmt == "webp":
        img.save(buf, "WEBP", quality=85, lossless=not lossy, method=4)
    else:
        img.save(buf, "PNG", optimize=False, compress_level=6)
    return buf.getvalue()


# endregion encode


# region landsat
class LandsatRenderer:
    """Day mosaics of Landsat 8-9 Collection 2 Level-2 rendered with rio-tiler (first valid pixel)."""

    def __init__(self, product: P.Product, per: P.Period, bbox, source: str):
        self.p, self.cfg, self.source = product, product.providers["pc"], source
        self.items = self._search(per, bbox)
        if source == "aws":
            os.environ.setdefault("AWS_REQUEST_PAYER", "requester")

    def _search(self, per: P.Period, bbox) -> list[dict]:
        """[{band: href, "bbox": [...]}] for the day's scenes over bbox, newest first, cloud cover <= the filter."""
        cc = self.cfg.get("filters", {}).get("eo:cloud_cover", 100)
        dates = f"{P.iso(per.start)}/{P.iso(per.end - dt.timedelta(seconds=1))}"
        assets = self.cfg["assets"]
        if self.source == "pc":
            body = {"collections": ["landsat-c2-l2"], "bbox": list(bbox), "datetime": dates, "limit": 500,
                    "query": {"platform": {"in": ["landsat-8", "landsat-9"]}, "eo:cloud_cover": {"lte": cc}},
                    "sortby": [{"field": "datetime", "direction": "desc"}]}
            feats = httpx.post("https://planetarycomputer.microsoft.com/api/stac/v1/search", json=body, timeout=60
                               ).raise_for_status().json()["features"]
            token = httpx.get("https://planetarycomputer.microsoft.com/api/sas/v1/token/landsat-c2-l2", timeout=30
                              ).raise_for_status().json()["token"]
            return [{**{a: f"{f['assets'][a]['href']}?{token}" for a in assets}, "bbox": f["bbox"]} for f in feats]
        # USGS LandsatLook STAC: surface reflectance and temperature are separate collections.
        coll = "landsat-c2l2-st" if assets == ["lwir11"] else "landsat-c2l2-sr"
        body = {"collections": [coll], "bbox": list(bbox), "datetime": dates, "limit": 500,
                "query": {"platform": {"in": ["LANDSAT_8", "LANDSAT_9"]}, "eo:cloud_cover": {"lte": cc}}}
        feats = httpx.post("https://landsatlook.usgs.gov/stac-server/search", json=body, timeout=60
                           ).raise_for_status().json()["features"]
        feats.sort(key=lambda f: f["properties"]["datetime"], reverse=True)
        return [{**{a: f["assets"][a]["alternate"]["s3"]["href"] for a in assets}, "bbox": f["bbox"]} for f in feats]

    def covers(self, z: int, x: int, y: int) -> list[dict]:
        """Scenes whose footprint box touches the tile."""
        w, s, e, n = _tile_lonlat_box(z, x, y)
        return [i for i in self.items if not (i["bbox"][2] < w or i["bbox"][0] > e or i["bbox"][3] < s or i["bbox"][1] > n)]

    def render(self, z: int, x: int, y: int, fmt: str) -> bytes | None:
        from rio_tiler.errors import EmptyMosaicError, TileOutsideBounds
        from rio_tiler.io import Reader
        from rio_tiler.models import ImageData
        from rio_tiler.mosaic import mosaic_reader

        def read(item: dict[str, str], x: int, y: int, z: int, **kw) -> ImageData:
            bands = []
            for a in self.cfg["assets"]:
                with Reader(item[a]) as r:
                    bands.append(r.tile(x, y, z, tilesize=512, indexes=1, nodata=self.cfg.get("nodata", 0)))
            return ImageData.create_from_list(bands)

        items = self.covers(z, x, y)
        if not items:
            return None
        try:
            img, _ = mosaic_reader(items, read, x, y, z, threads=0)
        except (EmptyMosaicError, TileOutsideBounds):
            return None
        params = self.cfg["params"]
        img.rescale(in_range=[tuple(float(v) for v in r.split(",")) for r in params["rescale"]])
        if cf := params.get("color_formula"):
            img.apply_color_formula(cf)
        if cm := params.get("colormap_name"):
            from rio_tiler.colormap import cmap

            rgba = cmap.get(cm)
            lut = np.array([rgba[i] for i in range(256)], dtype=np.uint8)
            arr = lut[img.array.data[0].astype(np.uint8)]
            arr[..., 3] = np.where(img.array.mask[0], 0, 255)
        else:
            arr = np.dstack([*img.array.data[:3].astype(np.uint8), np.where(img.array.mask[0], 0, 255).astype(np.uint8)])
        return encode(arr, fmt, lossy=True)


# endregion landsat


def _tile_lonlat_box(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    n = 2**z
    lat = lambda yy: math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * yy / n))))
    return x / n * 360 - 180, lat(y + 1), (x + 1) / n * 360 - 180, lat(y)


# region dispatcher
class DispatcherRenderer:
    """Tiles as the OGC dispatcher renders them, in this process (tiler presets) or proxied (outside providers)."""

    def __init__(self, product: P.Product, per: P.Period | None, fmt: str):
        os.environ.setdefault("YCGS_FEATURES", "cmr,ogc")
        os.environ.pop("YCGS_DEPLOYMENT", None)  # any region: this is a batch job
        from .main import create_app

        self.p, self.fmt = product, fmt
        self.provider = "tiler" if "tiler" in product.providers else product.default_provider
        self.query = {"upstream": "proxy", "provider": self.provider}
        if per is not None:
            self.query["datetime"] = per.key
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()), base_url="http://build",
                                        timeout=120)

    async def render(self, z: int, x: int, y: int) -> bytes | None:
        r = await self.client.get(f"/xyz/{self.p.id}/{z}/{x}/{y}.png", params=self.query)
        if r.status_code == 204:
            return None
        if r.status_code != 200:
            raise RuntimeError(f"{r.status_code} {r.text[:200]}")
        return await asyncio.to_thread(encode, r.content, self.fmt, self.p.id in IMAGERY)


# endregion dispatcher


# region build
@dataclass
class Report:
    product: str
    datetime: str | None
    bbox: list[float]
    zooms: list[int]
    format: str
    renderer: str
    tiles_requested: int = 0
    tiles_written: int = 0
    tiles_empty: int = 0
    errors: int = 0
    error_samples: list[str] = field(default_factory=list)
    bytes_by_zoom: dict[int, int] = field(default_factory=dict)
    tiles_by_zoom: dict[int, int] = field(default_factory=dict)
    render_ms_by_zoom: dict[int, float] = field(default_factory=dict)
    archive_bytes: int = 0
    wall_s: float = 0.0
    cpu_s: float = 0.0
    peak_rss_mb: float = 0.0
    host: dict = field(default_factory=dict)


def _peak_rss_mb() -> float:
    r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return r / 1e6 if sys.platform == "darwin" else r / 1e3


def _cpu_s() -> float:
    u = resource.getrusage(resource.RUSAGE_SELF)
    return u.ru_utime + u.ru_stime


def tiles_bbox(tiles: list[tuple[int, int, int]]) -> tuple[float, float, float, float]:
    def lonlat(x, y, z):
        n = 2**z
        return x / n * 360 - 180, math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))

    corners = [lonlat(x, y, z) for z, x, y in tiles] + [lonlat(x + 1, y + 1, z) for z, x, y in tiles]
    return (min(c[0] for c in corners), min(c[1] for c in corners), max(c[0] for c in corners),
            max(c[1] for c in corners))


async def build(pid: str, bbox, zooms: range, out: Path, fmt: str, when: str | None, landsat_source: str,
                concurrency: int, tiles: list[tuple[int, int, int]] | None = None) -> Report:
    p = P.get(pid)
    per = P.period(p, when)
    if tiles is None:
        tiles = tiles_for(bbox, zooms)
    else:
        tiles = sorted(tiles, key=lambda t: zxy_to_tileid(*t))
        bbox = tiles_bbox(tiles)
        zooms = range(min(t[0] for t in tiles), max(t[0] for t in tiles) + 1)
    landsat = p.dataset == "landsat"
    if landsat:
        lr = LandsatRenderer(p, per, bbox, landsat_source)
        before = len(tiles)
        tiles = [t for t in tiles if lr.covers(*t)]  # tiles off the day's scenes are empty
        skipped_off_scene = before - len(tiles)

        async def render(z, x, y):
            return await asyncio.to_thread(lr.render, z, x, y, fmt)
        name = f"rio-tiler ({landsat_source}, {len(lr.items)} scenes)"
    else:
        dr = DispatcherRenderer(p, per, fmt)
        render, name = dr.render, f"dispatcher ({dr.provider})"
    rep = Report(pid, per.key if per else None, list(bbox), [zooms.start, zooms.stop - 1], fmt, name,
                 tiles_requested=len(tiles), host={"cpus": os.cpu_count(), "region": os.environ.get("AWS_REGION")})
    if landsat:
        rep.host["tiles_off_scene"] = skipped_off_scene
        rep.host["scenes"] = len(lr.items)
    t0, c0 = time.perf_counter(), _cpu_s()
    sem = asyncio.Semaphore(concurrency)
    ms = defaultdict(list)

    async def one(t):
        async with sem:
            s = time.perf_counter()
            try:
                data = await render(*t)
            except Exception as e:  # noqa: BLE001 - counted and reported
                rep.errors += 1
                if len(rep.error_samples) < 5:
                    rep.error_samples.append(f"{t}: {type(e).__name__}: {str(e)[:200]}")
                data = None
            ms[t[0]].append((time.perf_counter() - s) * 1000)
            return t, data

    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "wb") as f:  # noqa: ASYNC230 - one file, written as tiles arrive
        w = Writer(f)
        # Render with bounded concurrency, write in tile-id order (a clustered archive).
        window = concurrency * 4
        for i in range(0, len(tiles), window):
            for t, data in await asyncio.gather(*(one(t) for t in tiles[i:i + window])):
                if data is None:
                    rep.tiles_empty += 1
                    continue
                w.write_tile(zxy_to_tileid(*t), data)
                rep.tiles_written += 1
                rep.tiles_by_zoom[t[0]] = rep.tiles_by_zoom.get(t[0], 0) + 1
                rep.bytes_by_zoom[t[0]] = rep.bytes_by_zoom.get(t[0], 0) + len(data)
        e7 = lambda v: int(v * 1e7)
        if rep.tiles_written == 0:  # nothing rendered (no data, or every tile failed): no archive
            f.truncate(0)
        else:
            w.finalize(
                {
                    "tile_type": TileType.WEBP if fmt == "webp" else TileType.PNG,
                    "tile_compression": Compression.NONE,
                    "min_zoom": zooms.start, "max_zoom": zooms.stop - 1,
                    "min_lon_e7": e7(bbox[0]), "min_lat_e7": e7(bbox[1]), "max_lon_e7": e7(bbox[2]), "max_lat_e7": e7(bbox[3]),
                    "center_zoom": zooms.stop - 1,
                    "center_lon_e7": e7((bbox[0] + bbox[2]) / 2), "center_lat_e7": e7((bbox[1] + bbox[3]) / 2),
                },
                {"name": p.title, "product": pid, "datetime": rep.datetime, "renderer": name, "tile_size": 512},
            )
    rep.wall_s = time.perf_counter() - t0
    rep.cpu_s = _cpu_s() - c0
    rep.peak_rss_mb = _peak_rss_mb()
    rep.archive_bytes = out.stat().st_size
    rep.render_ms_by_zoom = {z: float(np.median(v)) for z, v in sorted(ms.items())}
    return rep


def sample_tiles(p: P.Product) -> list[tuple[int, int, int]]:
    """The benchmark sample of a product: every tile of the pan + zoom path, plus one around each view."""
    return bench_path.sample_tiles(p.min_zoom, p.max_zoom)


# endregion build


# region index
def write_index(bucket: str, prefix: str, index_key: str = "index.json") -> dict:
    """index.json: product -> [{key, datetime, bytes, bounds, min_zoom, max_zoom, tile_type}] from the headers of
    the archives under `prefix` (one build, e.g. `b20261222T1500/`), written to `index_key` (the bucket's root
    index.json, which YCGS_PMTILES_INDEX names: moving it to a new build is what switches the API over).

    Archive keys are never overwritten: every build uploads under a new prefix (scripts/pmtiles/submit.py
    --build), because warm Lambdas cache each archive's directories by key (ogc/hybrid.py)."""
    import boto3
    from pmtiles.tile import deserialize_header

    s3 = boto3.client("s3")
    entries: dict[str, list] = defaultdict(list)
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            # The benchmark samples (<product>/<time step>.webp.pmtiles) and places
            # (<product>/<place>-<time step>.webp.pmtiles), not other builds or formats.
            if not re.search(r"/(?:[a-z0-9-]+-)?(\d{8}T\d{4}|static)\.webp\.pmtiles$", obj["Key"]):
                continue
            head = s3.get_object(Bucket=bucket, Key=obj["Key"], Range="bytes=0-16383")["Body"].read()
            h = deserialize_header(head[:127])
            meta_bytes = head[h["metadata_offset"]:h["metadata_offset"] + h["metadata_length"]]
            if len(meta_bytes) < h["metadata_length"]:
                meta_bytes = s3.get_object(Bucket=bucket, Key=obj["Key"], Range=(
                    f"bytes={h['metadata_offset']}-{h['metadata_offset'] + h['metadata_length'] - 1}"))["Body"].read()
            if h["internal_compression"] == Compression.GZIP:
                import gzip

                meta_bytes = gzip.decompress(meta_bytes)
            meta = json.loads(meta_bytes)
            pid = meta.get("product") or obj["Key"].rsplit("/", 2)[-2]
            entries[pid].append({
                "key": obj["Key"], "datetime": meta.get("datetime"), "bytes": obj["Size"],
                "bounds": [h["min_lon_e7"] / 1e7, h["min_lat_e7"] / 1e7, h["max_lon_e7"] / 1e7, h["max_lat_e7"] / 1e7],
                "min_zoom": h["min_zoom"], "max_zoom": h["max_zoom"],
                "tile_type": "webp" if h["tile_type"] == TileType.WEBP else "png",
            })
    index = {"bucket": bucket, "prefix": prefix, "products": entries}
    s3.put_object(Bucket=bucket, Key=index_key, Body=json.dumps(index, indent=1).encode(),
                  ContentType="application/json", CacheControl="max-age=60")
    return index


# endregion index


def _upload(path: Path, dest: str) -> None:
    import boto3

    bucket, _, key = dest.removeprefix("s3://").partition("/")
    boto3.client("s3").upload_file(str(path), bucket, key)


def upload_prefix(pid: str, upload: str) -> str:
    """s3://bucket/prefix/<product>/: `auto` = the bucket of the product's deployment (YCGS_PMTILES_BUCKETS)."""
    if upload == "auto":
        buckets = json.loads(os.environ["YCGS_PMTILES_BUCKETS"])
        return f"s3://{buckets[P.get(pid).deployment]}/{pid}/"
    return upload.rstrip("/") + "/" + pid + "/"


def load_secrets() -> None:
    """Secrets Manager JSON secrets (YCGS_SECRET_ARNS) as environment variables, as the Lambda handler does."""
    arns = [a for a in os.environ.get("YCGS_SECRET_ARNS", "").split(",") if a]
    if not arns:
        return
    import boto3

    for arn in arns:
        region = arn.split(":")[3]
        value = boto3.client("secretsmanager", region_name=region).get_secret_value(SecretId=arn)["SecretString"]
        for k, v in json.loads(value).items():
            os.environ.setdefault(k, v)


async def amain() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--product", required=True)
    b.add_argument("--bbox", default=",".join(map(str, REGION)))
    b.add_argument("--zooms", required=True, help="lo-hi")
    b.add_argument("--datetime")
    b.add_argument("--out", required=True)
    s = sub.add_parser("sample")
    s.add_argument("--products", default="all")
    s.add_argument("--out-dir", required=True)
    s.add_argument("--datetime", help="time step of the sample (default: each product's representative time)")
    s.add_argument("--partial", action="store_true",
                   help="leave out the finest zoom level (a hybrid then renders those tiles: partial coverage)")
    st = sub.add_parser("sites")
    st.add_argument("--product", required=True)
    st.add_argument("--plan", required=True, help="JSON list of {site, bbox, zooms: [lo, hi], datetime}")
    st.add_argument("--out-dir", required=True)
    for x in (b, s, st):
        x.add_argument("--format", choices=["webp", "png"], default="webp")
        x.add_argument("--landsat-source", choices=["pc", "aws"], default="pc")
        x.add_argument("--concurrency", type=int, default=int(os.environ.get("CONCURRENCY", "16")))
        x.add_argument("--upload", help="s3://bucket/prefix/ to copy archives and reports to (<prefix>/<product>/), "
                       "or `auto`: the bucket of the product's deployment (YCGS_PMTILES_BUCKETS JSON)")
        x.add_argument("--metrics", help="report JSON (default: next to the archive)")
    i = sub.add_parser("index")
    i.add_argument("--bucket", required=True)
    i.add_argument("--prefix", default="", help="the build to index (its key prefix, e.g. b20261222T1500/)")
    i.add_argument("--index-key", default="index.json")
    a = ap.parse_args()
    load_secrets()

    if a.cmd == "index":
        idx = write_index(a.bucket, a.prefix, a.index_key)
        print(json.dumps({k: len(v) for k, v in idx["products"].items()}))
        return

    if a.cmd == "build":
        lo, hi = (int(v) for v in a.zooms.split("-"))
        jobs = [(a.product, tuple(float(v) for v in a.bbox.split(",")), range(lo, hi + 1), Path(a.out), a.datetime)]
    elif a.cmd == "sites":
        p = P.get(a.product)
        jobs = []
        for e in json.loads(a.plan):
            per = P.period(p, e.get("datetime"))
            stamp = per.start.strftime("%Y%m%dT%H%M") if per else "static"
            tiles = view_tiles(tuple(e["bbox"]), range(e["zooms"][0], e["zooms"][1] + 1))
            jobs.append((p.id, None, None, Path(a.out_dir) / p.id / f"{e['site']}-{stamp}.{a.format}.pmtiles",
                         e.get("datetime"), tiles))
    else:
        pids = list(P.products()) if a.products == "all" else a.products.split(",")
        jobs = []
        for pid in pids:
            p = P.get(pid)
            per = P.period(p, a.datetime)
            stamp = per.start.strftime("%Y%m%dT%H%M") if per else "static"
            tiles = sample_tiles(p)
            if a.partial:
                tiles = [t for t in tiles if t[0] < p.max_zoom]
            jobs.append((pid, None, None, Path(a.out_dir) / pid / f"{stamp}.{a.format}.pmtiles", a.datetime, tiles))

    failed = []  # jobs where every tile errored (e.g. missing credentials): the Batch job must fail, not succeed empty
    for pid, bbox, zr, out, when, *tiles in ([*j, None] if len(j) == 5 else j for j in jobs):
        rep = await build(pid, bbox, zr, out, a.format, when, a.landsat_source, a.concurrency,
                          tiles=tiles[0] if tiles else None)
        zr = range(rep.zooms[0], rep.zooms[1] + 1)
        metrics = Path(a.metrics) if (a.metrics and a.cmd == "build") else out.with_suffix(".json")
        metrics.write_text(json.dumps(rep.__dict__, indent=1, default=str))
        print(f"{pid:20s} z{zr.start}-{zr.stop - 1:<2d} {rep.tiles_written:6d}/{rep.tiles_requested:<6d} tiles "
              f"{rep.archive_bytes / 1e6:8.2f} MB  {rep.wall_s:7.1f} s wall  {rep.cpu_s:7.1f} s cpu  "
              f"{rep.peak_rss_mb:6.0f} MB rss  errors {rep.errors}  [{rep.renderer}]", flush=True)
        if rep.error_samples:
            print("   ", *rep.error_samples, sep="\n    ")
        if not rep.tiles_written:
            out.unlink(missing_ok=True)
            print("    no tiles: no archive", flush=True)
            if rep.errors:
                failed.append(out.name)
        if a.upload:
            dest = upload_prefix(pid, a.upload)
            if out.exists():
                _upload(out, dest + out.name)
                print(f"    -> {dest}{out.name}", flush=True)
            _upload(metrics, dest + metrics.name)
    if failed:
        sys.exit(f"every tile failed: {', '.join(failed)}")


def main() -> None:
    asyncio.run(amain())


if __name__ == "__main__":
    main()
