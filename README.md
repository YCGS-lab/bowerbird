# Bowerbird: New Haven, CT at many resolutions

Showing what New Haven, CT (and, on the website, the rest of the contiguous US) looks like
in satellite, aerial and model data at different spatial resolutions:

- **Figures**: pixel-aligned maps of Greater New Haven and central New Haven, one per dataset
  and product, made by Python scripts.
- **Bowerbird**, an interactive map viewer (`website/`): every dataset as map tiles, for any
  timestep, with comparison, a synchronized grid and animation.
- **The Bowerbird API** (`tiler/`, titiler on AWS Lambda in three regions behind one
  CloudFront distribution): one OGC API that serves every map the viewer shows as tiles, images
  and GeoTIFFs (GDAL and QGIS open it directly),
  rendering NASA, NOAA and ECMWF data next to the data and passing through or redirecting to
  services that render for everyone.

**Developer documentation:** <https://ycgs-lab.github.io/bowerbird/>
(source in `docs/`; `just docs` serves it locally). Changes by version: [CHANGELOG.md](CHANGELOG.md)
(current: 0.10.1).

## Layout

| Path | What |
|---|---|
| `scripts/<dataset>/` | PEP 723 scripts, run with `uv run scripts/<dataset>/<script>.py` (see below) |
| `scripts/common/` | Shared view definitions, resampling, figure output, tile / ImageServer / WMS clients, website data (`web.py`) |
| `scripts/website/` | `build_catalog.py` (the website's image menu), `Caddyfile` (local server), `vendor/` (deck.gl bundle), `benchmark/`, `ui-test/` |
| `scripts/pmtiles/` | Pre-built PMTiles of the bookmarked places, built by AWS Batch (`submit.py`) |
| `scripts/aws-tests/` | End-to-end tests of the AWS deployments (deploy, check, destroy) |
| `website/` | Bowerbird, the map viewer: static HTML, CSS and ES modules, no build step |
| `tiler/` | The API: titiler with dataset presets and titiler-cmr, the OGC API dispatcher (`ogc/products.yaml`), the router and Lambda handlers, tests |
| `terraform/aws/` | Hosting for `website/`: private S3 bucket, CloudFront, a deploy-only identity |
| `terraform/tiler/` | The tiler in three AWS regions behind one CloudFront distribution, with a lookup cache and a cost guard |
| `terraform/places/` | Place search API (Amazon Location Places behind a Lambda) |
| `terraform/complete/` | Website, tiler and place search deployed together, wired to each other |
| `docs/` | Developer documentation (VitePress), published to GitHub Pages by `.github/workflows/docs.yml` |
| `data/landmarks.json` | Landmark coordinates (from `scripts/landmarks/geocode.py`) |

Other data (`data/`), figures (`figures/`) and website image data (`website/image-data/`,
`website/catalog.json`) are not tracked.

Each dataset's scripts:

- `download.py` → `data/<dataset>/`, then `visualize.py` → `figures/<dataset>/`;
  `visualize-remote.py` for datasets read straight from a tile / image service (no download step)
- `website-layers.py` → `website/image-data/<dataset>.json`: the website's products of the
  dataset (titles, time spec, colorbar), which `build_catalog.py` turns into the menu
- `create-cog.py` → `website/image-data/<dataset>.tif` and its `.json`: a pre-built COG for one
  timestep over Greater New Haven (`<dataset>-prebuilt.json` where the dataset is also live).
  The website no longer reads these (since 0.9.0); they remain for analysis

## Figures

Every figure is rendered on one of two fixed Web Mercator grids (3840×2160, 16:9), so
figures of the same view are pixel-aligned across datasets:

| View | Center | Extent (ground) | Output pixel |
|---|---|---|---|
| `greater` — Greater New Haven | 41.3039, −72.9193 | 21.5 × 12.1 km | 5.6 m |
| `central` — Central New Haven and Yale | 41.3136, −72.9238 | 3.8 × 2.16 km | 1.0 m |

Data are subset to (at least) the view and resampled onto the grid with nearest
neighbour when coarser than the output pixels, so native pixels show as blocks and
partial pixels are cropped at the image edges. Each product is written twice:
`<view>_<product>.png` (data only) and `<view>_<product>_labeled.png`.

| Dataset | Native resolution | Date / period (figures) | Source | Products |
|---|---|---|---|---|
| `landsat` | 30 m (pan 15 m, thermal 100 m) | 2024-08-27 | Planetary Computer (L2), AWS requester-pays (L1 pan) | truecolor, cir, veg, urban, lst, pan |
| `viirs-lst` | 750 m swath | 2026-06-03 17:52 UTC | VNP21 v002 (Suomi NPP) | lst |
| `goes-lst` | 2 km at nadir (~2.1×3.1 km here) | 2026-06-03 18:01 UTC | GOES-19 ABI-L2-LSTC (NOAA AWS) | lst |
| `viirs-nightlights` | 15″ (~350×460 m) | 2025 annual | Black Marble VNP46A4 | radiance |
| `smap` | 9 km | 2026-07-30 | SPL4SMGP v008 | sm_rootzone |
| `chirps` | 0.05° | 2026-07-29 | CHIRPS v3 daily | precip |
| `era5-land` | 0.1° | 2026-07-20 (4 times) | Copernicus CDS | t2m_sunrise, t2m_midday, t2m_sunset, t2m_night |
| `prism` | 30″ (~800 m) | July 2026 | PRISM | tmean |
| `icesat2` | 20 m segments / photons | May–Sep 2025–2026 (+ all years) | SlideRule Earth | canopy_height, canopy_height_allyears, tracks, profile_N |
| `nisar-gcov` | 10 m (frequency A) | 2026-07-17 09:59 UTC | NISAR L2 GCOV (ASF) via titiler-cmr (openveda.cloud) | balanced, vegetation, urban, water, hh, hv |
| `planet` | 4.8 m | July 2026 | Planet monthly basemap | truecolor |
| `naip` | 0.3 m | July 2023 | CT ECO NAIP_2023 ImageServer | truecolor, cir |
| `ct-ortho-2023` | 0.076 m (3 in) | spring 2023 (leaf-off) | CT ECO Ortho_2023 ImageServer | truecolor, cir |
| `ct-lidar-2023` | 2 ft (0.6 m) | spring 2023 | CT ECO Statewide2023 / MaxSurfaceHeight_2023 | elevation, hillshade, surface |
| `3dep` | ~1 m | best available | USGS 3DEP ImageServer | elevation, hillshade |
| `aster-dem` | 1″ (~30 m) | 2000–2013 | ASTGTM v003 | elevation, hillshade |
| `ct-impervious-2023` | vector polygons | 2023 | CT GIS Office FeatureServer | classes, impervious |

Some scripts have extra steps: `landsat/select_scene.py`, `nisar-gcov/select_granule.py`, `era5-land/select_day.py`,
`chirps/find_rainy_days.py` pick the scene/date; the rest read their choice from code or
`data/`.

## Website (Bowerbird)

`website/` is an interactive map viewer built on [deck.gl](https://deck.gl) (bundled in
`website/vendor/` by `scripts/website/vendor/`), styled after
[geospatial.yale.edu](https://geospatial.yale.edu/) (Yale blue header with the YCGS wordmark,
Yale typefaces). It does not use the figures. Every image is a collection of the Bowerbird API
(`{api}/xyz/{collection}/{z}/{x}/{y}.png`), anywhere in the contiguous US (and beyond, where
the data exist), for the timestep the user picks:

- rendered by the API next to the data: Landsat 8-9 (Planetary Computer), NISAR, SMAP, Black
  Marble night lights, GOES and VIIRS daily LST, CHIRPS, ERA5-Land, ASTER GDEM;
- passed through or redirected by the API: NAIP (Planetary Computer), the CT ECO ImageServers
  (orthoimagery 1934–2023, lidar 2016 / 2023), USGS 3DEP, Planet monthly basemaps (with the
  user's own key), and the street maps (OpenStreetMap, Esri World Street Map, USGS topo).

Popular places and timesteps are pre-built as PMTiles. The browser only draws PNG tiles, and
recolors colorbar products in place (another palette or a narrower range) without asking the
API again. Each dataset's `website-layers.py` writes its products (titles, time spec,
colorbar); `build_catalog.py` gathers them into `website/catalog.json`, with each product's API
collection, and sets the menu's groups and labels in its `TREE`. How the API chooses a renderer
per collection: [Single API](https://ycgs-lab.github.io/bowerbird/tiler/single-api)
in the docs.

Features:

- **Viewer**: pick an image from a grouped, searchable menu; **Compare** adds image B over A
  (swipe, opacity or a spy lens; B starts one timestep earlier; ⇆ swaps them).
- **Grid**: any number of images with synchronized pan and zoom, each with its own time.
- **Animation**: loads every frame of a date range for the area in view, then plays it.
- **Time**: drop-downs, calendars (dates without data in view grayed out), previous / next,
  filters such as max cloud cover (default 20%), and for Landsat and NISAR a mosaic of a date
  window. NAIP's title shows when and where the imagery in view was flown.
- **Colors**: colorbar products can be restyled (palette, range, reversed, values outside
  hidden).
- **Place search** in the header, with starred places.
- **Empty areas** are told apart, with a key under each map: no scene, no data in a scene
  (clouds, water, fill), and failed tiles (hatched red, "Click to retry").
- **Credentials** (🔑): a Planet API key, kept in the browser and sent only with Planet
  requests.
- Keyboard shortcuts, screen-reader labels and reflow at 320 px (WCAG 2.1 AA audit in the docs).
  The current images, comparison, grid and place are kept in the URL; links naming images
  that were removed open a notice and show Landsat true color instead.

Details: [Map viewer](https://ycgs-lab.github.io/bowerbird/website/) in the docs.

### Run it locally

```sh
uv run scripts/<dataset>/website-layers.py    # each dataset (no downloads or credentials)
uv run scripts/website/build_catalog.py       # website/image-data/*.json -> website/catalog.json
just serve                                    # http://localhost:8000/?service.api=<API URL>
```

The local site gets its tiles from a deployed API (`?service.api=<url>`, the `api_url` of a
`terraform/complete` stack) or from a local tiler (`tiler/serve-local.sh`, port 8100:
`?service.api=http://localhost:8100`). `?service.*` overrides work only on a local server
(`localhost`); deployed sites use their `env.json`.

## Deploying

- **Everything** (website, API, place search): `terraform/complete`, which writes the
  deployed `env.json` with the API's and place search's URLs (`services.api`,
  `services.places`). Works with OpenTofu or Terraform.
- **The website alone**: `terraform/aws` (private S3 bucket behind CloudFront, plus an IAM user
  whose key can only assume a deploy role that syncs the bucket and invalidates the cache).
- **Updating the website**: `just deploy` runs the stack's `deploy_commands` (sync `website/`,
  leaving the managed `env.json` and `image-data/` alone, and invalidate CloudFront).
- **PMTiles**: `scripts/pmtiles/submit.py` builds each set under a new build prefix, then
  `index` points the API at it and `prune` deletes older builds
  ([Single API](https://ycgs-lab.github.io/bowerbird/tiler/single-api#hybrid-pmtiles)).
- **The docs** are built and published to GitHub Pages by `.github/workflows/docs.yml` on every
  push to `main` that touches them or the code they show.

Step by step, including custom domains and the AWS end-to-end tests:
[Build, deploy, test](https://ycgs-lab.github.io/bowerbird/build/).

## `just` recipes

| Recipe | What |
|---|---|
| `just download` | Download `data/` for every dataset (picks the Landsat scene and NISAR granule first) |
| `just build` | Write `website/image-data/` (all `create-cog.py`, `website-layers.py`) and `website/catalog.json` |
| `just serve` | Serve `website/` at http://localhost:8000/ |
| `just vendor` | Rebuild `website/vendor/` (deck.gl, tz-lookup) |
| `just docs` | Developer documentation at http://localhost:5173/ |
| `just deploy` | Sync `website/` to the deployed bucket and invalidate CloudFront |
| `just prefill-lookups` | Pre-fill the tiler's lookup cache with New Haven's CMR searches |

## Credentials

For the scripts (the website's Planet key is entered in the browser, see above; the API's
Earthdata and CDS keys are Terraform variables of the stack):

- NASA Earthdata: `~/.netrc` (used by `earthaccess`)
- Planet, Copernicus CDS, AWS (Landsat L1 requester-pays): `_credentials.toml` (not tracked),
  with keys `planet_api_key`, `cds_api_key`, `aws_access_key_id`, `aws_secret_access_key`
