"""API sessions at random places: dev (the single API) against Prod (0.8's own tile paths).

    cd tiler && uv run python ../scripts/website/benchmark/random_places.py \\
        --prod-tiler https://<prod tiler>.cloudfront.net --prod-site https://<prod site> \\
        --dev-api https://<dev api>.cloudfront.net --dev-site https://<dev site>.cloudfront.net \\
        [--places 3] [--seed N] [--products a,b] --out results.json [--places-out places.json]

api.py's session (load at max zoom - 4, four zoom-ins, six pans, a zoom-out; 8 requests at a time),
re-centered on random places away from the PMTiles areas, at a time step with data there, so every
tile comes from the source on both deployments. Each place runs once on each deployment; which goes
first alternates (the second often finds the provider's own cache warm). `--places-out` writes the
places and time steps, for random-browser.mjs; `--places-only` picks places without sessions (page
loads at places the sessions have not warmed).

Places: CONUS for NAIP, 3DEP and GOES; Connecticut away from New Haven for CT data; land boxes
worldwide for the rest. Time steps: a Planetary Computer STAC or CMR search at the place (Landsat,
NAIP, NISAR, VIIRS, SMAP, Black Marble), a random date in the product's range (CHIRPS, GOES), a
random listed year (CT). ASTER runs on dev only (0.8 drew a pre-built COG of New Haven).
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import random
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
import api as B

P, PATH = B.P, B.bench_path

PRODUCTS = [
    "landsat-truecolor", "landsat-lst", "naip-truecolor", "nisar-balanced", "smap-rootzone", "viirs-lst",
    "goes-lst", "viirs-nightlights", "chirps-precip", "3dep-hillshade", "3dep-elevation", "ct-ortho-truecolor",
    "ct-lidar-elevation", "aster-elevation",
]
DEV_ONLY = {"aster-elevation"}
STAC = "https://planetarycomputer.microsoft.com/api/stac/v1/search"
CMR = "https://cmr.earthdata.nasa.gov/search/granules.json"
# Land-heavy boxes (west, south, east, north)
LAND = [(-120, 32, -82, 48), (-70, -30, -42, -5), (-8, 38, 30, 55), (10, -28, 35, 10), (65, 18, 115, 45),
        (115, -34, 150, -22)]
CONUS = (-122, 30, -75, 47)
CT = (-73.5, 41.35, -71.9, 42.0)
AVOID = [(-73.12, 41.24, -72.77, 41.38), (-116.3, 44.6, -115.9, 44.9)]  # the PMTiles samples
CMR_IDS = {"viirs-lst": ["C2545314555-LPCLOUD"], "smap-rootzone": ["C3480440870-NSIDC_CPRD"],
           "viirs-nightlights": ["C3860065683-LAADS"], "nisar-balanced": ["C3622241360-ASF", "C2854338529-ASF"]}
CT_YEARS = {"ct-ortho-truecolor": ["2012", "2016", "2019", "2023"], "ct-lidar-elevation": ["2016", "2023"]}


def point_in(box, rng):
    while True:
        lon, lat = rng.uniform(box[0], box[2]), rng.uniform(box[1], box[3])
        if not any(a[0] <= lon <= a[2] and a[1] <= lat <= a[3] for a in AVOID):
            return round(lon, 4), round(lat, 4)


def region(pid: str):
    if pid.startswith(("naip", "3dep", "goes")):
        return CONUS
    if pid.startswith("ct-"):
        return CT
    return None


def stac_time(pid: str, lon: float, lat: float, rng) -> str | None:
    body = {"intersects": {"type": "Point", "coordinates": [lon, lat]}, "limit": 200}
    if pid.startswith("naip"):
        body["collections"] = ["naip"]
    else:
        body |= {"collections": ["landsat-c2-l2"], "datetime": "2024-01-01T00:00:00Z/..", "filter-lang": "cql2-json",
                 "filter": {"op": "and", "args": [
                     {"op": "in", "args": [{"property": "platform"}, ["landsat-8", "landsat-9"]]},
                     {"op": "<=", "args": [{"property": "eo:cloud_cover"}, 20]}]}}
    feats = httpx.post(STAC, json=body, timeout=60).json().get("features", [])
    if not feats:
        return None
    t = rng.choice(feats)["properties"]["datetime"]
    return t[:4] if pid.startswith("naip") else t[:10]


def cmr_time(pid: str, lon: float, lat: float, rng) -> str | None:
    now = dt.datetime.now(dt.UTC)
    start = {"viirs-nightlights": now - dt.timedelta(days=4 * 366), "smap-rootzone": now - dt.timedelta(days=200)}.get(
        pid, now - dt.timedelta(days=366))
    entries = []
    for cid in CMR_IDS[pid]:
        params = [("collection_concept_id", cid), ("page_size", "200"), ("sort_key", "-start_date"),
                  ("temporal", f"{start:%Y-%m-%dT%H:%M:%SZ},")]
        if pid != "smap-rootzone":  # global granules
            params.append(("point", f"{lon},{lat}"))
        if pid.startswith("nisar"):
            params += [("attribute[]", "string,FREQUENCY_A_POLARIZATION,HV"),
                       ("attribute[]", "string,FREQUENCY_B_POLARIZATION,HV"), ("options[attribute][or]", "true")]
        entries += httpx.get(CMR, params=params, timeout=60).json()["feed"]["entry"]
    if not entries:
        return None
    t = rng.choice(entries)["time_start"]
    if pid == "viirs-nightlights":
        return t[:4]
    if pid == "smap-rootzone":  # 3-hourly: the granule's start, as the website sends it
        return dt.datetime.fromisoformat(t).strftime("%Y-%m-%dT%H:%M:%SZ")
    return t[:10]


def pick_time(pid: str, lon: float, lat: float, rng) -> str | None | bool:
    """A time step with data at the place; None for static products; False if there is none."""
    p = P.get(pid)
    step = p.time.get("step")
    if not step:
        return None
    if pid in CT_YEARS:
        return rng.choice(CT_YEARS[pid])
    now = dt.datetime.now(dt.UTC)
    if pid == "chirps-precip":
        return (now - dt.timedelta(days=rng.randint(60, 900))).strftime("%Y-%m-%d")
    if pid == "goes-lst":
        t = now - dt.timedelta(hours=rng.randint(24, 24 * 60))
        return t.replace(hour=rng.randint(14, 22)).strftime("%Y-%m-%dT%H:00:00Z")  # daytime
    if pid.startswith(("landsat", "naip")):
        return stac_time(pid, lon, lat, rng) or False
    return cmr_time(pid, lon, lat, rng) or False


def places_for(pid: str, n: int, rng) -> list[dict]:
    out, tries = [], 0
    while len(out) < n and tries < 20 * n:
        tries += 1
        lon, lat = point_in(region(pid) or rng.choice(LAND), rng)
        try:
            t = pick_time(pid, lon, lat, rng)
        except (httpx.HTTPError, KeyError, ValueError) as e:
            print(f"  {pid} {lon},{lat}: search failed ({type(e).__name__})", flush=True)
            continue
        if t is not False:
            out.append({"product": pid, "lon": lon, "lat": lat, "time": t})
    return out


async def run(a) -> None:
    rng = random.Random(a.seed)
    pids = a.products.split(",") if a.products else PRODUCTS
    results, places = [], []
    for pid in pids:
        prod = P.get(pid)
        for pl in places_for(pid, a.places, rng):
            places.append(pl)
            if a.places_only:
                print(f"{pid:20s} {pl['lon']:9.4f},{pl['lat']:8.4f} {pl['time'] or '-'}", flush=True)
                continue
            PATH.CENTER = (pl["lon"], pl["lat"])
            targets = {"prod": (None if pid in DEV_ONLY else B.prod_url_for(prod, a.prod_tiler.rstrip("/"), pl["time"]),
                                a.prod_site.rstrip("/")),
                       "dev": (B.dev_url_for(prod, a.dev_api.rstrip("/"), pl["time"]), a.dev_site.rstrip("/"))}
            order = ["prod", "dev"] if len(places) % 2 else ["dev", "prod"]  # alternate across all places
            for name in order:
                url_for, origin = targets[name]
                if url_for is None:
                    continue
                r = await B.session(prod, url_for, origin)
                s = r["summary"]
                print(f"{pid:20s} {pl['lon']:9.4f},{pl['lat']:8.4f} {pl['time'] or '-':20s} {name:4s} "
                      f"{r['wall_ms'] / 1000:6.1f} s {s['requests']:3d} req {s['failed']:2d} failed {s['mb']:6.1f} MB "
                      f"median {s['median_ms']:6.0f} ms", flush=True)
                codes: dict[str, int] = {}
                for q in r["requests"]:
                    codes[str(q["status"])] = codes.get(str(q["status"]), 0) + 1
                results.append({**pl, "deployment": name, "first": name == order[0], "wall_ms": r["wall_ms"],
                                "steps": r["steps"], "summary": s, "codes": codes,
                                "ms": [round(q["ms"]) for q in r["requests"]]})
            if not a.places_only:
                a.out.write_text(json.dumps(results, indent=1))
    if a.places_out:
        a.places_out.write_text(json.dumps(places, indent=1))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--prod-tiler", required=True)
    ap.add_argument("--prod-site", required=True)
    ap.add_argument("--dev-api", required=True)
    ap.add_argument("--dev-site", required=True)
    ap.add_argument("--products", default=None, help="comma-separated product ids (default: PRODUCTS)")
    ap.add_argument("--places", type=int, default=3)
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--places-out", type=Path, default=None)
    ap.add_argument("--places-only", action="store_true", help="pick places and write --places-out, no sessions")
    a = ap.parse_args()
    if a.seed is None:
        a.seed = random.randrange(100000)
    print(f"seed {a.seed}", flush=True)
    asyncio.run(run(a))


if __name__ == "__main__":
    main()
