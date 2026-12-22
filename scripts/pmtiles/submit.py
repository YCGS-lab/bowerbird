"""Submit PMTiles builds to AWS Batch, each in the region next to its data, and index the archives.

The deployment's buckets and queues come from the stack's `tiler_pmtiles` output (terraform/complete):

    tofu output -json tiler_pmtiles > pmtiles.json          # in the stack's directory
    cd tiler && uv run python ../scripts/pmtiles/submit.py --config pmtiles.json sample [--products a,b]
    ... submit.py --config pmtiles.json build --product landsat-truecolor --bbox=-125,24.4,-66.9,49.5 \\
            --zooms 7-11 --datetime 2024-08-27 [--vcpus 8 --memory 32768] [--format png] [--name conus-day]
    ... submit.py --config pmtiles.json sites [--dry-run]   # the bookmarked places (sites.yaml), one job per product
    ... submit.py --config pmtiles.json wait     # until every job submitted with this config has finished
    ... submit.py --config pmtiles.json index    # index.json in each regional bucket (the hybrid reads it)
    ... submit.py --config pmtiles.json prune    # delete earlier builds, once index.json names this one

(with AWS credentials, e.g. `aws-sso exec -p ... --`). `sample` builds every product's sample: the tiles of a pan +
zoom session over New Haven at the product's representative time (ycgs_titiler.ogc.path.sample_tiles), not the
basemaps or Planet, which are only redirected.

Data regions: Landsat (USGS requester-pays bucket) and NASA Earthdata in us-west-2 (nasa); NOAA, CHIRPS and the
outside providers (NAIP via Planetary Computer, Esri) from us-east-1 (noaa); ERA5 (ECMWF) from eu-central-1 (ecmwf).
Archives go to the bucket of each product's deployment.

Builds: every `sample`, `build` or `sites` run uploads under a new build prefix (s3://<bucket>/<build>/<product>/...,
build `bYYYYMMDDTHHMM`, or --build to add to an existing one), recorded next to the config (<config>.build); `index`
then points each bucket's root index.json at that build, and `prune` deletes the other builds. Archive keys are never
overwritten, because warm Lambdas cache each archive's directories by key (tiler/.../ogc/hybrid.py). After a rebuild,
purge the products' cached tiles in CloudFront (`just purge <product>` in the stack), which keeps tiles a year.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import time
from pathlib import Path

import boto3

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tiler" / "src"))
from ycgs_titiler.ogc import products as P

# Where each product's data is read: Landsat from the USGS requester-pays bucket and NASA Earthdata in us-west-2
# (nasa), ERA5 in eu-central-1 (ecmwf), the rest (NOAA, CHIRPS, Planetary Computer, Esri) from us-east-1 (noaa).
# Datasets not listed build in their products' deployment (products.yaml), which holds their credentials
# (Earthdata in nasa: a NASA dataset built elsewhere renders nothing).
DATA_REGION = {"landsat": "nasa", "nisar": "nasa", "smap": "nasa", "viirs": "nasa", "era5": "ecmwf"}


def data_region(pid: str) -> str:
    p = P.get(pid)
    return DATA_REGION.get(p.dataset, p.deployment)
CONFIG: Path
JOBS: Path
BUILD: str | None = None  # the build being submitted (start_build)
BUILD_RE = re.compile(r"^b\d{8}T\d{4}/")


def cfg() -> dict:
    c = json.loads(CONFIG.read_text())
    return c.get("value", c)  # `tofu output -json tiler_pmtiles` or its value


def build_file() -> Path:
    return CONFIG.with_suffix(".build")


def current_build() -> str:
    if not build_file().exists():
        sys.exit(f"no build recorded in {build_file()} (run sample, build or sites first, or pass --build)")
    return build_file().read_text().strip()


def start_build(build: str | None) -> str:
    """The build to upload to: --build, or a new one (bYYYYMMDDTHHMM, UTC); recorded for index and prune."""
    build = build or dt.datetime.now(dt.UTC).strftime("b%Y%m%dT%H%M")
    if not re.fullmatch(r"b\d{8}T\d{4}", build):
        sys.exit(f"--build must look like b20261222T1500, not {build!r}")
    build_file().write_text(build + "\n")
    print(f"build {build}")
    global BUILD
    BUILD = build
    return build


def upload_to(pid: str, build: str) -> str:
    """s3://<bucket of the product's deployment>/<build>/ (the job appends <product>/)."""
    return f"s3://{cfg()['buckets'][P.get(pid).deployment]['bucket']}/{build}/"


def sample_products() -> list[str]:
    return [pid for pid, p in P.products().items() if "xyz" not in p.providers]


# Measured build cost ($ per tile on Fargate ARM) and archive size (kB per tile) of each product's sample
# (ycgs-tiler docs/pmtiles-results.md): `sites --dry-run` estimates from these.
MEASURED = {
    "3dep-elevation": (0.003 / 140, 137), "3dep-hillshade": (0.003 / 141, 88), "chirps-precip": (0.002 / 40, 22),
    "ct-lidar-elevation": (0.003 / 147, 82), "ct-lidar-hillshade": (0.003 / 147, 53),
    "ct-lidar-surface": (0.003 / 139, 353), "ct-ortho-cir": (0.002 / 170, 45), "ct-ortho-truecolor": (0.002 / 170, 43),
    "era5-t2m": (0.002 / 97, 12), "goes-lst": (0.002 / 24, 75), "landsat-cir": (0.002 / 121, 39),
    "landsat-lst": (0.002 / 121, 17), "landsat-truecolor": (0.002 / 121, 33), "landsat-urban": (0.002 / 121, 39),
    "landsat-veg": (0.002 / 121, 50), "naip-cir": (0.002 / 158, 75), "naip-truecolor": (0.003 / 158, 75),
    "nisar-balanced": (0.021 / 150, 558), "nisar-hh": (0.014 / 150, 194), "nisar-hv": (0.014 / 150, 189),
    "nisar-urban": (0.021 / 150, 559), "nisar-vegetation": (0.021 / 150, 558), "nisar-water": (0.022 / 150, 559),
    "smap-rootzone": (0.003 / 48, 44), "viirs-lst": (0.015 / 63, 82), "viirs-nightlights": (0.008 / 108, 37),
    # Not measured yet: as 3DEP (titiler-cmr over COGs, a few granules per tile)
    "aster-elevation": (0.003 / 140, 137), "aster-hillshade": (0.003 / 140, 88),
}
S3_GB_MONTH = 0.023


def sites_plan(path: Path) -> dict[str, list[dict]]:
    """product -> [{site, bbox, zooms, datetime}] from sites.yaml (products with no data at a place left out)."""
    import fnmatch

    import yaml

    spec = yaml.safe_load(path.read_text())
    plan = {}
    for pid in sample_products():
        p = P.get(pid)
        rule = next((r for pat, r in (spec.get("products") or {}).items() if fnmatch.fnmatch(pid, pat)), {})
        hi = min(p.max_zoom, rule.get("max_zoom", p.max_zoom))
        times = rule.get("times") or {site: [None] for site in spec["sites"]}
        entries = []
        for site, when in times.items():
            bbox = spec["sites"][site]
            w, so, e, n = p.bounds or (-180, -90, 180, 90)
            if bbox[2] <= w or bbox[0] >= e or bbox[3] <= so or bbox[1] >= n:
                continue
            entries += [{"site": site, "bbox": bbox, "zooms": [p.min_zoom, hi], "datetime": t} for t in when]
        if entries:
            plan[pid] = entries
    return plan


def submit(name: str, deployment: str, command: list[str], vcpus: int, memory: int) -> dict:
    b = cfg()["batch"][deployment]
    batch = boto3.client("batch", region_name=b["region"])
    r = batch.submit_job(
        jobName=name[:128], jobQueue=b["job_queue"], jobDefinition=b["job_definition"],
        containerOverrides={"command": command, "resourceRequirements": [
            {"type": "VCPU", "value": str(vcpus)}, {"type": "MEMORY", "value": str(memory)}]},
        propagateTags=True,
    )
    job = {"id": r["jobId"], "name": name, "region": b["region"], "deployment": deployment, "submitted": time.time(),
           "build": BUILD}
    jobs = json.loads(JOBS.read_text()) if JOBS.exists() else []
    JOBS.write_text(json.dumps(jobs + [job], indent=1))
    print(f"submitted {name} -> {b['region']} ({r['jobId']})")
    return job


def main() -> None:
    global CONFIG, JOBS
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--config", type=Path, required=True, help="the stack's tiler_pmtiles output (JSON)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sample")
    s.add_argument("--products", default="all")
    s.add_argument("--format", default="webp")
    b = sub.add_parser("build")
    b.add_argument("--product", required=True)
    b.add_argument("--bbox", required=True)
    b.add_argument("--zooms", required=True)
    b.add_argument("--datetime")
    b.add_argument("--format", default="webp")
    b.add_argument("--name", default="build")
    st = sub.add_parser("sites")
    st.add_argument("--spec", type=Path, default=Path(__file__).with_name("sites.yaml"))
    st.add_argument("--products", default="all")
    st.add_argument("--dry-run", action="store_true", help="print the plan and its estimated cost, submit nothing")
    st.add_argument("--format", default="webp")
    for x in (s, b, st):
        x.add_argument("--build", help="upload to this build (default: a new one, bYYYYMMDDTHHMM)")
        x.add_argument("--vcpus", type=int, default=4)
        x.add_argument("--memory", type=int, default=16384)
        x.add_argument("--concurrency", type=int, default=16)
    sub.add_parser("wait")
    ix = sub.add_parser("index")
    ix.add_argument("--build", help="the build to index (default: the last one started with this config)")
    pr = sub.add_parser("prune")
    pr.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    CONFIG = a.config
    JOBS = a.config.with_suffix(".jobs.json")
    if a.cmd in ("sample", "build", "sites") and not getattr(a, "dry_run", False):
        build = start_build(a.build)

    if a.cmd == "sample":
        pids = sample_products() if a.products == "all" else a.products.split(",")
        for pid in pids:
            dep = data_region(pid)
            cmd = ["sample", "--products", pid, "--out-dir", "/tmp/out", "--upload", upload_to(pid, build), "--format", a.format,
                   "--landsat-source", "aws", "--concurrency", str(a.concurrency)]
            submit(f"sample-{pid}-{a.format}", dep, cmd, a.vcpus, a.memory)
    elif a.cmd == "build":
        dep = data_region(a.product)
        out = f"/tmp/out/{a.name}.{a.format}.pmtiles"
        cmd = ["build", "--product", a.product, "--bbox", a.bbox, "--zooms", a.zooms, "--out", out, "--format", a.format,
               "--upload", upload_to(a.product, build), "--landsat-source", "aws", "--concurrency", str(a.concurrency)]
        if a.datetime:
            cmd += ["--datetime", a.datetime]
        submit(f"{a.name}-{a.product}-{a.format}", dep, cmd, a.vcpus, a.memory)
    elif a.cmd == "sites":
        from ycgs_titiler.pmtiles_build import view_tiles

        plan = sites_plan(a.spec)
        if a.products != "all":
            plan = {k: v for k, v in plan.items() if k in a.products.split(",")}
        total = [0, 0.0, 0.0]
        for pid, entries in plan.items():
            n = sum(len(view_tiles(tuple(e["bbox"]), range(e["zooms"][0], e["zooms"][1] + 1))) for e in entries)
            usd, kb = MEASURED.get(pid, (0.0, 0.0))
            total = [total[0] + n, total[1] + n * usd, total[2] + n * kb / 1e6]
            print(f"{pid:20s} {len(entries):2d} archives {n:7d} tiles  ~${n * usd:5.2f}  ~{n * kb / 1e6:5.2f} GB  "
                  + ", ".join(f"{e['site']}:{e['datetime'] or 'default'}" for e in entries))
            if not a.dry_run:
                cmd = ["sites", "--product", pid, "--plan", json.dumps(entries), "--out-dir", "/tmp/out",
                       "--upload", upload_to(pid, build), "--format", a.format, "--landsat-source", "aws",
                       "--concurrency", str(a.concurrency)]
                submit(f"sites-{pid}-{a.format}", data_region(pid), cmd, a.vcpus,
                       a.memory)
        print(f"{'total':20s} {total[0]:18d} tiles  ~${total[1]:5.2f} to build, ~{total[2]:5.2f} GB "
              f"(~${total[2] * S3_GB_MONTH:.2f}/month in S3); 3 months: ~${total[1] + 3 * total[2] * S3_GB_MONTH:.2f}")
    elif a.cmd == "wait":
        # The current build's jobs only: the file keeps earlier builds' too, which Batch forgets
        # after about a week (describe_jobs no longer returns them).
        build = current_build()
        since = dt.datetime.strptime(build, "b%Y%m%dT%H%M").replace(tzinfo=dt.UTC).timestamp()
        jobs = [j for j in json.loads(JOBS.read_text()) if j.get("build", build) == build and j["submitted"] >= since]
        if not jobs:
            sys.exit(f"no jobs of build {build} in {JOBS}")
        while True:
            states = {}
            for region in {j["region"] for j in jobs}:
                ids = [j["id"] for j in jobs if j["region"] == region]
                for i in range(0, len(ids), 100):
                    for d in boto3.client("batch", region_name=region).describe_jobs(jobs=ids[i:i + 100])["jobs"]:
                        states[d["jobId"]] = d
            for j in jobs:  # forgotten by Batch: report it, don't wait for it
                states.setdefault(j["id"], {"status": "UNKNOWN", "statusReason": "no longer known to Batch"})
            pending = [j for j in jobs if states[j["id"]]["status"] not in ("SUCCEEDED", "FAILED", "UNKNOWN")]
            print(f"{len(jobs) - len(pending)}/{len(jobs)} finished", flush=True)
            if not pending:
                break
            time.sleep(30)
        for j in jobs:
            d = states[j["id"]]
            dur = (d.get("stoppedAt", 0) - d.get("startedAt", 0)) / 1000 if d.get("startedAt") else 0
            print(f"{d['status']:9s} {dur:7.0f} s  {j['name']}  {d.get('statusReason', '')}")
    elif a.cmd == "index":
        from ycgs_titiler.pmtiles_build import write_index

        build = a.build or current_build()
        for dep, info in cfg()["buckets"].items():
            boto3.setup_default_session(region_name=info["region"])
            idx = write_index(info["bucket"], f"{build}/")
            print(dep, info["bucket"], build, {k: len(v) for k, v in idx["products"].items()})
    else:  # prune: every other build (and archives outside any build), once index.json names this build
        build = current_build()
        for dep, info in cfg()["buckets"].items():
            s3 = boto3.client("s3", region_name=info["region"])
            index = json.loads(s3.get_object(Bucket=info["bucket"], Key="index.json")["Body"].read())
            keys = [e["key"] for es in index.get("products", {}).values() for e in es]
            if index.get("prefix") != f"{build}/" or any(not k.startswith(f"{build}/") for k in keys):
                sys.exit(f"{info['bucket']}: index.json does not name build {build} yet; run index first")
            old = []
            for page in s3.get_paginator("list_objects_v2").paginate(Bucket=info["bucket"]):
                old += [o["Key"] for o in page.get("Contents", []) if o["Key"] != "index.json"
                        and not o["Key"].startswith(f"{build}/")]
            print(f"{dep} {info['bucket']}: {len(old)} objects outside {build}/"
                  + (" (dry run)" if a.dry_run else " deleted"))
            if not a.dry_run:
                for i in range(0, len(old), 1000):
                    s3.delete_objects(Bucket=info["bucket"], Delete={"Objects": [{"Key": k} for k in old[i:i + 1000]]})


if __name__ == "__main__":
    main()
