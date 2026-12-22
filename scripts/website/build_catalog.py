# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy", "rasterio", "pyproj", "matplotlib", "pillow", "pyyaml"]
# ///
"""Write website/catalog.json: the image menu for the web viewer.

Every product on the website is a collection of the tile API (tiler/,
`/xyz/{collection}/{z}/{x}/{y}.png`), which renders it on the server; the
catalog says which collection (COLLECTIONS), how its tiles are cut (tile size,
deepest zoom), how its timesteps are listed and picked, and the text around
the image (title, subtitle, colorbar, source, links).

Reads website/image-data/<dataset>.json, written by each dataset's
website-layers.py: the data sources and per product its layers' render specs
(the colorbar comes from these) and text. Products without a collection
(e.g. images pre-built by create-cog.py) are left out.

Products are grouped by the TREE below; products that exist but are not in
TREE are listed under "Other".

    uv run scripts/website/build_catalog.py
"""

import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import config, web
from common.views import CRS


def item(dataset: str, product: str, label: str, title: str | None = None) -> dict:
    """A menu entry: one product."""
    return dict(dataset=dataset, product=product, label=label, title=title or label)


def group(label: str, *children) -> dict:
    return dict(label=label, children=list(children))


# region tree
# Menu hierarchy. Labels are short (the menu shows them with their parents);
# the full title shown above the map comes from the product spec.
TREE = [
    group(
        "Street maps",
        item("streetmap", "osm", "OpenStreetMap"),
        item("streetmap", "esri", "Esri World Street Map"),
        item("streetmap", "usgs-topo", "USGS National Map topo"),
    ),
    group(
        "Optical imagery",
        group(
            "True color",
            item("naip", "truecolor", "NAIP (0.3-1 m)", "NAIP, true color"),
            item("planet", "truecolor", "Planet monthly basemap (4.8 m)", "Planet monthly basemap, true color"),
            item("landsat", "truecolor", "Landsat 8-9 (30 m)", "Landsat 8-9 true color"),
        ),
        group(
            "Color infrared",
            item("naip", "cir", "NAIP (0.3-1 m)", "NAIP, color infrared"),
            item("landsat", "cir", "Landsat 8-9 (30 m)", "Landsat 8-9 color infrared"),
        ),
        group(
            "Landsat 8-9",
            item("landsat", "veg", "False color: vegetation", "Landsat 8-9 false color (vegetation)"),
            item("landsat", "urban", "False color: urban", "Landsat 8-9 false color (urban)"),
        ),
    ),
    group(
        "Temperature",
        group(
            "Land surface temperature",
            item("landsat", "lst", "Landsat 8-9 (100 m)", "Landsat 8-9 land surface temperature"),
            item("viirs-lst", "lst", "VIIRS, daily (1 km)", "VIIRS land surface temperature (daily, 1 km)"),
            item("goes-lst", "lst", "GOES-19 ABI, hourly (2 km)", "GOES-19 ABI land surface temperature (2 km)"),
        ),
        item("era5-land", "t2m", "Air temperature: ERA5-Land 2 m, hourly (0.1°)", "ERA5-Land 2 m air temperature"),
    ),
    group(
        "Elevation",
        item("3dep", "elevation", "Bare-earth elevation: USGS 3DEP (~1 m)", "USGS 3DEP elevation"),
        item("3dep", "hillshade", "Hillshade: USGS 3DEP (~1 m)", "USGS 3DEP hillshade"),
        item("aster-dem", "elevation", "Elevation: ASTER GDEM v3 (30 m, global)", "ASTER GDEM v3 elevation"),
        item("aster-dem", "hillshade", "Hillshade: ASTER GDEM v3 (30 m, global)", "ASTER GDEM v3 hillshade"),
    ),
    group(
        "Radar: NISAR L-band SAR (slow: ~5-10 s per tile)",
        group(
            "Dual-pol composites",
            item("nisar-gcov", "balanced", "Balanced", "NISAR L-band SAR: balanced dual-pol RGB"),
            item("nisar-gcov", "vegetation", "Vegetation emphasis", "NISAR L-band SAR: vegetation / volume emphasis"),
            item("nisar-gcov", "urban", "Urban emphasis", "NISAR L-band SAR: urban / built structure emphasis"),
            item("nisar-gcov", "water", "Water emphasis", "NISAR L-band SAR: water / smooth surface emphasis"),
        ),
        group(
            "Single polarization",
            item("nisar-gcov", "hh", "HH backscatter", "NISAR L-band SAR: HH backscatter"),
            item("nisar-gcov", "hv", "HV backscatter", "NISAR L-band SAR: HV backscatter"),
        ),
    ),
    group(
        "Water",
        item("smap", "sm_rootzone", "SMAP root-zone soil moisture, 3-hourly (9 km)", "SMAP L4 root-zone soil moisture (0-100 cm)"),
        item("chirps", "precip", "CHIRPS precipitation, daily (0.05°)", "CHIRPS v3 daily precipitation"),
    ),
    group(
        "Night lights",
        item("viirs-nightlights", "radiance", "VIIRS Black Marble, annual (500 m)", "VIIRS Black Marble night lights"),
    ),
    # Datasets for one area only: statewide services.
    group(
        "Location-specific",
        group(
            "Connecticut",
            group(
                "Orthoimagery",
                item("ct-ortho", "truecolor", "True color, 1934-2023 (7.6 cm-1 m)", "Connecticut orthoimagery, true color"),
                item("ct-ortho", "cir", "Color infrared, 2012-2023 (7.6-30 cm)", "Connecticut orthoimagery, color infrared"),
            ),
            group(
                "Lidar",
                item("ct-lidar", "elevation", "Bare-earth elevation, 2016, 2023 (0.6 m)", "Connecticut lidar elevation (bare earth)"),
                item("ct-lidar", "hillshade", "Hillshade, 2016, 2023 (0.6 m)", "Connecticut lidar hillshade (bare earth)"),
                item("ct-lidar", "surface", "Surface elevation, 2023 (0.9 m)", "Connecticut 2023 lidar surface elevation"),
            ),
        ),
    ),
]
# endregion tree


# region links
# "More info" (the dataset's or mission's home page) and "Data access" (where
# the product shown can be downloaded; not necessarily where the website reads
# it from) on each product's source line. Keys are datasets, or
# "<dataset>/<product>" for one product. Update by hand.
EARTHDATA_SEARCH = "https://search.earthdata.nasa.gov/search/granules?p={}&sb[0]=-73.05%2C41.25%2C-72.79%2C41.36"
LINKS = {
    # USGS EarthExplorer has no stable link to one dataset: pick Landsat > Landsat Collection 2 Level-2 (Level-1 for pan)
    "landsat": dict(info="https://www.usgs.gov/landsat-missions", data="https://earthexplorer.usgs.gov/"),
    "naip": dict(
        info="https://www.usgs.gov/centers/eros/science/usgs-eros-archive-aerial-photography-national-agriculture-imagery-program-naip",
        data="https://earthexplorer.usgs.gov/",
    ),
    "planet": dict(info="https://www.planet.com/products/mosaics/", data="https://insights.planet.com/data/mosaics/"),
    "ct-ortho": dict(info="https://maps.cteco.uconn.edu/data/imagery/", data="https://maps.cteco.uconn.edu/download/"),
    "ct-lidar": dict(info="https://maps.cteco.uconn.edu/data/lidar/", data="https://maps.cteco.uconn.edu/download/"),
    "3dep": dict(info="https://www.usgs.gov/3d-elevation-program", data="https://apps.nationalmap.gov/downloader/"),
    # Earthdata Search: the collection, with Greater New Haven drawn as the search box
    "aster-dem": dict(info="https://www.earthdata.nasa.gov/data/catalog/lpcloud-astgtm-003", data=EARTHDATA_SEARCH.format("C1711961296-LPCLOUD")),
    "viirs-lst": dict(info="https://www.earthdata.nasa.gov/data/catalog/lpcloud-vnp21a1d-002", data=EARTHDATA_SEARCH.format("C2545314555-LPCLOUD")),
    "goes-lst": dict(info="https://www.star.nesdis.noaa.gov/goesr/product_land_lst.php", data="https://noaa-goes19.s3.amazonaws.com/index.html#ABI-L2-LSTC/"),
    "era5-land": dict(info="https://www.ecmwf.int/en/era5-land", data="https://cds.climate.copernicus.eu/datasets/reanalysis-era5-land?tab=download"),
    "nisar-gcov": dict(info="https://science.nasa.gov/mission/nisar/", data=EARTHDATA_SEARCH.format("C3622241360-ASF")),
    "smap": dict(info="https://smap.jpl.nasa.gov/", data="https://nsidc.org/data/spl4smgp/versions/8"),
    "chirps": dict(info="https://www.chc.ucsb.edu/data/chirps3", data="https://data.chc.ucsb.edu/products/CHIRPS/v3.0/daily/final/sat/"),
    "viirs-nightlights": dict(
        info="https://www.earthdata.nasa.gov/data/projects/black-marble",
        data="https://ladsweb.modaps.eosdis.nasa.gov/missions-and-measurements/products/VNP46A4/",
    ),
    "streetmap/osm": dict(info="https://www.openstreetmap.org/about", data="https://planet.openstreetmap.org/"),
    # Esri's data can't be downloaded: both links are the map's item page
    "streetmap/esri": dict(
        info="https://www.arcgis.com/home/item.html?id=3b93337983e9436f8db950e38a8629af",
        data="https://www.arcgis.com/home/item.html?id=3b93337983e9436f8db950e38a8629af",
    ),
    "streetmap/usgs-topo": dict(info="https://www.usgs.gov/programs/national-geospatial-program/national-map", data="https://apps.nationalmap.gov/downloader/"),
}
# endregion links


# region collections
# The tile API collection of each product (tiler/src/ycgs_titiler/ogc/products.yaml).
COLLECTIONS = {
    "streetmap/osm": "streetmap-osm",
    "streetmap/esri": "streetmap-esri",
    "streetmap/usgs-topo": "streetmap-usgs-topo",
    "planet/truecolor": "planet-truecolor",
    "naip/truecolor": "naip-truecolor",
    "naip/cir": "naip-cir",
    **{f"landsat/{k}": f"landsat-{k}" for k in ("truecolor", "cir", "veg", "urban", "lst")},
    "viirs-lst/lst": "viirs-lst",
    "goes-lst/lst": "goes-lst",
    "era5-land/t2m": "era5-t2m",
    "3dep/elevation": "3dep-elevation",
    "3dep/hillshade": "3dep-hillshade",
    "aster-dem/elevation": "aster-elevation",
    "aster-dem/hillshade": "aster-hillshade",
    **{f"nisar-gcov/{k}": f"nisar-{k}" for k in ("balanced", "vegetation", "urban", "water", "hh", "hv")},
    "smap/sm_rootzone": "smap-rootzone",
    "chirps/precip": "chirps-precip",
    "viirs-nightlights/radiance": "viirs-nightlights",
    "ct-ortho/truecolor": "ct-ortho-truecolor",
    "ct-ortho/cir": "ct-ortho-cir",
    "ct-lidar/elevation": "ct-lidar-elevation",
    "ct-lidar/hillshade": "ct-lidar-hillshade",
    "ct-lidar/surface": "ct-lidar-surface",
}

# Products whose colors the image service chooses (Esri's ShadedRelief raster function, "Elevation #1"
# color ramp, with its own stretch): the render spec's colorbar would not match, so none is shown.
PROVIDER_COLORS = {
    "3dep/elevation": "Colors: USGS 3DEP image service's shaded relief (Esri \"Elevation #1\" color ramp).",
    "ct-lidar/elevation": "Colors: CT ECO image service's shaded relief (Esri \"Elevation #1\" color ramp).",
    "ct-lidar/surface": "Colors: CT ECO image service's shaded relief (Esri \"Elevation #1\" color ramp).",
}

# Query parameter of the tile API for each filter property (tiles.js tileParams).
FILTER_PARAMS = {"eo:cloud_cover": "max_cloud_cover"}

# ERA5-Land: hourly since 1950; the tile API lists the recent hours (the store's latency).
ERA5_AVAILABILITY = dict(type="api", start="1950-01-01T00:00:00Z", recent_days=30)

TILE = 512
CIRCUMFERENCE = 2 * math.pi * 6378137
COLORBAR_KEYS = ("label", "colors", "vmin", "vmax", "scale", "extend", "under", "over", "ticks")


def max_tile_zoom(res: float) -> int:
    """Deepest tile zoom worth requesting: tile pixels as fine as the source pixels."""
    return math.ceil(math.log2(CIRCUMFERENCE / (TILE * res)) - 1e-6)


def api_product(pid: str, p: dict, sources: dict) -> dict:
    """A product as the website shows it: its collection, tiling, time spec and text (no render specs)."""
    srcs = [sources[l["source"]] for l in p["layers"]]
    src = srcs[0]
    out = {k: v for k, v in p.items() if k not in ("layers", "requires", "time")}
    out["collection"] = COLLECTIONS[pid]
    if src["type"] == "xyz":
        out["tile_size"] = src["tile_size"]
        out["max_zoom"] = src["max_zoom"]
        out["smooth"] = bool(src.get("smooth"))
    else:
        res = min([src["res"], *(v["res"] for v in (src.get("variants") or {}).values() if "res" in v)])
        out["max_zoom"] = src.get("max_zoom") or max_tile_zoom(res)
    if pid in PROVIDER_COLORS:
        out["key_note"] = PROVIDER_COLORS[pid]
    else:
        cb = next((l["render"] for l in p["layers"] if l["render"]["type"] == "colormap" and l["render"].get("label")), None)
        if cb:
            out["key"] = {k: cb[k] for k in COLORBAR_KEYS if k in cb}
    if attr := sorted({s["attribution"] for s in srcs if s.get("attribution")}):
        out["attribution"] = attr
    if (req := p.get("requires")) and req.get("credential") and req["credential"] != "cds":
        out["requires"] = {"credential": req["credential"]}  # the API reads everything else itself
    if time := p.get("time"):
        time = json.loads(json.dumps(time))
        a = time["availability"]
        if a["type"] == "stac":
            s = sources[f"{p['dataset']}/{a.pop('source')}"]
            a.update(stac=s["stac"], collection=s["collection"])
            if s.get("query"):
                a["query"] = s["query"]
        elif a["type"] == "zarr":
            time["availability"] = dict(ERA5_AVAILABILITY)
        for f in time.get("filters", []):
            f["param"] = FILTER_PARAMS[f["property"]]
        out["time"] = time
    return out
# endregion collections


# region load-and-resolve
def load_specs() -> tuple[dict, dict]:
    """Sources {"<dataset>/<name>": source} and the API products {"<dataset>/<product>": product}.

    Each product gets its dataset's `meta` (time, requires, coverage, min_zoom;
    the product's own keys win)."""
    sources, products = {}, {}
    for path in sorted(web.WEB_DATA.glob("*.json")):
        spec = json.loads(path.read_text())
        if "dataset" not in spec:
            continue  # not a dataset's layers
        ds = spec["dataset"]
        for name, s in spec["sources"].items():
            sources[f"{ds}/{name}"] = s
        for name, p in spec["products"].items():
            pid = f"{ds}/{name}"
            if pid not in COLLECTIONS:
                continue  # not served by the tile API (e.g. pre-built COGs)
            p = {"dataset": ds, **spec.get("meta", {}), **p}
            p["layers"] = [{**l, "source": f"{ds}/{l['source']}"} for l in p["layers"]]
            if links := links_for(ds, name):
                p["links"] = links
            products[pid] = api_product(pid, p, sources)
    return sources, products


def links_for(dataset: str, product: str) -> dict | None:
    """A product's LINKS entry: its own or its dataset's."""
    for k in (f"{dataset}/{product}", dataset):
        if k in LINKS:
            return LINKS[k]
    return None


def resolve(node: dict, products: dict, seen: set) -> dict | None:
    """Attach products to items; drop items and groups with nothing to show."""
    if "children" in node:
        children = [c for c in (resolve(c, products, seen) for c in node["children"]) if c]
        return dict(label=node["label"], children=children) if children else None
    pid = f"{node['dataset']}/{node['product']}"
    seen.add(pid)
    if pid not in products:
        return None
    return dict(id=pid, label=node["label"], menu_title=node["title"], **products[pid])
# endregion load-and-resolve


# region window-check
def check_windows(products: dict) -> None:
    """The website's time windows (end date up to max_days after the start) must be what the tile API
    accepts: `window.max_days` in products.yaml (the API answers 400 beyond it, tiler/.../limits.py)."""
    import yaml

    api = yaml.safe_load((config.REPO / "tiler/src/ycgs_titiler/ogc/products.yaml").read_text())["products"]
    bad = []
    for pid, prod in products.items():
        site = ((prod.get("time") or {}).get("window") or {}).get("max_days")
        want = (api.get(prod["collection"], {}).get("window") or {}).get("max_days")
        if site != want:
            bad.append(f"{pid}: website window {site} days, products.yaml {prod['collection']} window.max_days {want}")
    if bad:
        sys.exit("time windows differ from the tile API's:\n  " + "\n  ".join(bad))


# endregion window-check


def main():
    # region catalog-json
    _, products = load_specs()
    check_windows(products)
    seen = set()
    tree = [n for n in (resolve(g, products, seen) for g in TREE) if n]
    other = [resolve(item(*pid.split("/", 1), pid.replace("/", ": ")), products, seen) for pid in products if pid not in seen]
    if other:
        tree.append(dict(label="Other", children=other))

    v = web.EXTENT_VIEW
    catalog = dict(
        crs=CRS,
        extent=dict(title=v.title, bounds=list(v.bounds)),
        tree=tree,
    )
    out = config.REPO / "website" / "catalog.json"
    out.write_text(json.dumps(catalog, indent=1, ensure_ascii=False) + "\n")
    # endregion catalog-json
    print(f"wrote {out.relative_to(config.REPO)}: {len(products)} products (tile API collections)")
    no_links = sorted(pid for pid in products if not links_for(*pid.split("/", 1)))
    if no_links:
        print(f"  no LINKS entry: {', '.join(no_links)}")
    missing = sorted({f"{n['dataset']}/{n['product']}" for n in _items(TREE)} - set(products))
    if missing:
        print(f"  not built yet (run the dataset's website-layers.py): {', '.join(missing)}")


def _items(nodes):
    for n in nodes:
        if "children" in n:
            yield from _items(n["children"])
        else:
            yield n


if __name__ == "__main__":
    main()
