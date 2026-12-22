"""API-level comparison of two Bowerbird deployments: the tile requests of a pan + zoom session.

    cd tiler && uv run python ../scripts/website/benchmark/api.py \\
        --prod-tiler https://<prod tiler>.cloudfront.net --prod-site https://<prod site>.cloudfront.net \\
        --dev-api https://<dev api>.cloudfront.net --dev-site https://<dev site>.cloudfront.net \\
        [--products core] [--datetime default|fresh] [--passes 2] --out results.json

- prod: what Bowerbird 0.8 requests (`native` in tiler/src/ycgs_titiler/ogc/products.yaml): raw NPY from the
  tiler's presets through its CloudFront, NPY or PNG straight from Planetary Computer, float TIFF or JPEG-PNG
  from Esri, NPY from VEDA's titiler-cmr (NISAR); ERA5-Land (Zarr, not tiled) is left out.
- dev: the single API, /xyz/{product}/{z}/{x}/{y}.png on the dev deployment's CloudFront (server rendered).

The session is ycgs-tiler's (ycgs_titiler.ogc.path): load at z8 over New Haven, four zoom-ins, six pans at
z12, a zoom-out; each step's new tiles in parallel (8 at a time, as the website's TileLayers), steps one after
another. `--datetime default` uses each product's representative time (pre-generated PMTiles exist for it on
the dev deployment); `fresh` a time step a few days or a year earlier, which neither CloudFront has seen and no
archive holds, so the first pass renders everything. Every pass after the first repeats the same requests
(CloudFront hits where a CDN is in the path). Each request is sent with the site's Origin, as a browser would
(the CORS-restricted APIs keep it in their cache keys).
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import statistics
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tiler" / "src"))
from ycgs_titiler.ogc import path as bench_path
from ycgs_titiler.ogc import products as P

CORE = [
    "landsat-truecolor", "naip-truecolor", "3dep-hillshade", "ct-ortho-truecolor", "ct-lidar-elevation",
    "nisar-balanced", "smap-rootzone", "chirps-precip", "viirs-lst", "goes-lst", "viirs-nightlights", "era5-t2m",
]
CONCURRENCY = 8


def _q(params: dict) -> str:
    return urlencode([(k, x) for k, v in params.items() for x in (v if isinstance(v, list) else [v])])


def fresh_time(p: P.Product) -> str | None:
    """A time step near the representative one, not the one the benchmarks and archives use."""
    d = p.time.get("default")
    step = p.time.get("step")
    if not d or not step:
        return None
    t = P._parse(d)
    if p.dataset in ("ct-ortho", "ct-lidar", "naip"):  # an earlier survey
        return {"ct-ortho": "2019", "ct-lidar": "2016", "naip": "2021"}[p.dataset]
    if step == "year":
        return str(t.year - 1)
    if step == "month":
        return f"{t.year - 1}-{t.month:02d}"
    if p.dataset == "landsat":
        return "2024-09-12"  # another clear Landsat 8/9 day over New Haven
    if p.dataset == "nisar":
        return "2026-08-10"  # NISAR repeats every 12 days
    if step == "day":
        return (t - dt.timedelta(days=3)).date().isoformat()
    return P.iso(t - dt.timedelta(days=3))


# region prod (Bowerbird 0.8's own paths)
def _pc_register(prod: P.Product, per) -> str:
    n = prod.raw["native"]
    cfg = dict(prod.providers.get("pc") or {"collection": n["collection"], "query": []})
    r = httpx.post(f"{P.catalog()['pc_api']}/mosaic/register", json=P.pc_search_body(cfg, per), timeout=30)
    r.raise_for_status()
    return r.json().get("id") or r.json()["searchid"]


def prod_url_for(prod: P.Product, tiler: str, when: str | None):
    n = prod.raw["native"]
    per = P.period(prod, when)
    if n["type"] == "tiler":
        params = {"tilesize": "512", "reproject": "nearest"}
        if (t := P.tiler_datetime(prod, per)) is not None:
            params["datetime"] = t
        return lambda z, x, y: f"{tiler}/datasets/{n['preset']}/raw/tiles/WebMercatorQuad/{z}/{x}/{y}.npy?{_q(params)}"
    if n["type"] == "pc-mosaic":
        sid = _pc_register(prod, per)
        params = {"assets": n["assets"], "collection": n["collection"], "pixel_selection": "first"}
        if n.get("asset_bidx"):
            params["asset_bidx"] = n["asset_bidx"]
        api = P.catalog()["pc_api"]
        return lambda z, x, y: (f"{api}/mosaic/{sid}/tiles/WebMercatorQuad/{z}/{x}/{y}@2x.{n['format']}?{_q(params)}"
                                if P.intersects(prod, P.tile_bbox(z, x, y)) else None)
    if n["type"] == "arcgis":
        url = n["url"]
        if prod.dataset in ("ct-ortho", "ct-lidar") and per is not None:  # the year's service
            url = P.variant(prod, prod.providers["esri"], per)["url"]

        def esri(z, x, y):
            bbox = P.tile_bbox(z, x, y)
            if not P.intersects(prod, bbox):
                return None
            params = {"bbox": ",".join(f"{v:.3f}" for v in bbox), "bboxSR": "3857", "imageSR": "3857",
                      "size": "512,512", "f": "image", **n["params"]}
            return f"{url}/exportImage?{_q(params)}"

        return esri
    if n["type"] == "titiler-cmr":
        params = dict(n["params"])
        params["temporal"] = f"{P.iso(per.start)}/{P.iso(per.end - dt.timedelta(seconds=1))}"
        return lambda z, x, y: f"{n['url']}/xarray/tiles/WebMercatorQuad/{z}/{x}/{y}.npy?{_q(params)}"
    return None  # zarr: not tiled


# endregion prod


def dev_url_for(prod: P.Product, api: str, when: str | None):
    params = {"datetime": when} if when else {}
    q = f"?{_q(params)}" if params else ""
    return lambda z, x, y: f"{api}/xyz/{prod.id}/{z}/{x}/{y}.png{q}"


async def fetch(client: httpx.AsyncClient, sem: asyncio.Semaphore, url: str, origin: str) -> dict:
    r = {"url": url, "status": 0, "ms": 0.0, "bytes": 0, "x_cache": None, "provider": None}
    async with sem:
        t0 = time.perf_counter()
        try:
            resp = await client.get(url, headers={"Origin": origin})
            r.update(status=resp.status_code, bytes=len(resp.content), x_cache=resp.headers.get("x-cache"),
                     provider=resp.headers.get("x-ycgs-provider"))
        except httpx.HTTPError as e:
            r["error"] = type(e).__name__
        r["ms"] = (time.perf_counter() - t0) * 1000
    return r


async def session(prod: P.Product, url_for, origin: str) -> dict:
    sem = asyncio.Semaphore(CONCURRENCY)
    out = {"steps": [], "requests": []}
    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0), follow_redirects=True, http2=False,
                                 limits=httpx.Limits(max_connections=CONCURRENCY)) as client:
        t_all = time.perf_counter()
        for st in bench_path.steps(prod.min_zoom, prod.max_zoom):
            urls = [u for u in (url_for(*t) for t in st.tiles) if u]
            t0 = time.perf_counter()
            reqs = await asyncio.gather(*(fetch(client, sem, u, origin) for u in urls))
            out["steps"].append({"name": st.name, "tiles": len(urls), "wall_ms": (time.perf_counter() - t0) * 1000})
            out["requests"] += reqs
        out["wall_ms"] = (time.perf_counter() - t_all) * 1000
    rq = out["requests"]
    ok = [r for r in rq if r["status"] in (200, 204)]
    out["summary"] = {
        "requests": len(rq), "ok": len(ok), "failed": len(rq) - len(ok), "mb": sum(r["bytes"] for r in rq) / 1e6,
        "median_ms": statistics.median([r["ms"] for r in rq]) if rq else None,
        "p90_ms": sorted(r["ms"] for r in rq)[int(0.9 * (len(rq) - 1))] if rq else None,
        "cf_hits": sum(1 for r in rq if (r["x_cache"] or "").startswith("Hit")),
        "providers": sorted({r["provider"] for r in rq if r["provider"]}),
    }
    return out


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--prod-tiler", required=True)
    ap.add_argument("--prod-site", required=True)
    ap.add_argument("--dev-api", required=True)
    ap.add_argument("--dev-site", required=True)
    ap.add_argument("--products", default="core")
    ap.add_argument("--datetime", choices=["default", "fresh"], default="default")
    ap.add_argument("--passes", type=int, default=2)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    pids = CORE if a.products == "core" else a.products.split(",")
    site = lambda u: u.rstrip("/")
    results = []
    for pid in pids:
        prod = P.get(pid)
        when = fresh_time(prod) if a.datetime == "fresh" else None
        targets = {"prod": (prod_url_for(prod, a.prod_tiler.rstrip("/"), when), site(a.prod_site)),
                   "dev": (dev_url_for(prod, a.dev_api.rstrip("/"), when), site(a.dev_site))}
        for name, (url_for, origin) in targets.items():
            if url_for is None:
                continue
            for i in range(a.passes):
                r = await session(prod, url_for, origin)
                s = r["summary"]
                print(f"{pid:22s} {name:4s} pass {i + 1}: {r['wall_ms'] / 1000:6.1f} s  {s['requests']:3d} req "
                      f"{s['failed']:2d} failed  {s['mb']:6.1f} MB  median {s['median_ms']:6.0f} ms  "
                      f"cf hits {s['cf_hits']:3d}  {','.join(s['providers'])}", flush=True)
                results.append({"product": pid, "deployment": name, "pass": i + 1, "datetime": when or "default",
                                **{k: v for k, v in r.items() if k != "requests"},
                                "requests": [{k: v for k, v in q.items() if k != "url"} for q in r["requests"]]})
    a.out.write_text(json.dumps({"args": vars(a) | {"out": str(a.out)}, "results": results}, indent=1))


if __name__ == "__main__":
    asyncio.run(main())
