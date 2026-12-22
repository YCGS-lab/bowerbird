# Bowerbird: New Haven at many resolutions

This project (the multi-resolution-new-haven repository; its website is
called **Bowerbird**) shows what New Haven, Connecticut looks like in remote-sensing
data at very different spatial resolutions: from 7.6 cm aerial photographs to
a 9 km soil-moisture model. Seventeen datasets, 39 products, plus three street
maps for reference, all cover the same area. They come out in two forms:

- **Figures**: PNG maps of two fixed views. All figures of a view are
  pixel-aligned, so they can be compared directly or flipped through.
- **A website** (Bowerbird): an interactive map viewer. You pick an image, pan
  and zoom down to its native pixels, compare two images (swipe, fade, or a
  lens), and lay several images side by side in a synchronized grid. A
  search box goes to any place; most datasets cover the US or the world, and
  the location-specific ones (Connecticut, pre-built Greater New Haven) are
  grouped apart.

This page summarizes the whole project. Each section links to a more
detailed page; those pages link to the code. [How to read these
docs](/guide/reading) explains the conventions, including the colored boxes
that separate standard practice from the decisions worth reviewing.

## The pieces

```mermaid
flowchart TB
  P["Data providers<br/>archives and image services"]
  subgraph py["Python pipeline (scripts/)"]
    D["download.py, select_*.py"] --> V["visualize*.py"]
    D --> C["create-cog.py, website-layers.py"]
    C --> B["build_catalog.py"]
  end
  F[("figures/: PNG maps")]
  W[("website/catalog.json")]
  S["Website in the browser<br/>deck.gl"]
  P --> D
  V --> F
  B --> W
  W -->|"menu, time specs, keys"| S
  P -.->|"services, archives,<br/>NetCDF / HDF5 / COG / Zarr"| T["Tile API<br/>(tiler/, AWS Lambda)"]
  T -.->|"rendered PNG tiles"| S
```

### 1. Data pipeline (Python)

One folder per dataset under `scripts/`, plus shared code in
`scripts/common/`. Each script is a standalone [PEP 723](/guide/glossary#pep-723)
script, run with `uv run`. For each dataset:

1. **Download** the data covering the views into `data/<dataset>/`. A few
   datasets first run a script that picks the scene, granule or day.
2. **Visualize**: resample the data onto each view's pixel grid, color it,
   and write a plain and a labeled PNG to `figures/<dataset>/`.
3. **Prepare website data**: write a [Cloud-Optimized GeoTIFF](/guide/glossary#cog)
   of the real values (temperatures, elevations, reflectances) and a JSON
   *render spec* that says how to color them. Datasets that are read live
   from a service write only the JSON. (The website no longer reads these
   COGs; see below.)
4. `build_catalog.py` writes `website/catalog.json`, the website's image
   menu: the products of the tile API's collections, with their time specs,
   keys and credits.

→ [Data pipeline overview](/pipeline/)

### 2. Map viewer (JavaScript)

A static web page: no server-side code and no build step for the
application code. It loads `catalog.json` and draws every image as rendered
PNG tiles from one tile API (below): one deck.gl tile layer per image. It
also asks STAC, CMR and Planet which dates have data over the area in view.
How much smaller this made the front end: [One tile API](/website/single-api).

→ [Map viewer overview](/website/)

### 3. Tiler (Python on AWS Lambda)

A [titiler](https://developmentseed.org/titiler/) deployment in `tiler/`
serves every tile the website shows, one collection per product: it renders
data the browser could not read (HDF5 granules in NASA's S3 buckets, GOES
NetCDF scans, Zarr stores) and redirects or proxies to providers that render
their own (Planetary Computer, Esri, Planet). It runs in three AWS regions
next to the data behind one CloudFront URL (OpenTofu module in
`terraform/tiler/`).

→ [Tiler overview](/tiler/)

### 4. Build, deployment and tests

- deck.gl is bundled into one file in `website/vendor/`, which is
  committed.
- `just serve` runs the site locally (Caddy).
- Terraform puts it on Amazon S3 behind CloudFront.
- GitHub Actions publishes these docs to
  [GitHub Pages](https://ycgs-lab.github.io/multi-resolution-new-haven/).
- A headless-browser benchmark compares two deployments of the site.

→ [Build, deploy, test](/build/)

### 5. The renderer migration

The website used to read COGs with geotiff.js and color them on the CPU.
That code was replaced with deck.gl-raster, and later removed altogether
when every tile moved to the tile API ([One tile API](/website/single-api)).
A dedicated section compares the first two implementations side by side.

→ [Old vs new renderer](/comparison/)

### 6. Issues and improvements

Problems and possible improvements found while writing these docs,
ranked by severity and marked as introduced by the migration or older.
The most serious open ones: `just deploy` can delete COGs from the bucket,
with no versioning to recover them, and after a benchmark run its test
fixtures end up in the menu and the deployed site.

→ [Issues and improvements](/issues)

## Key design decisions

These choices shape everything else. Each is explained where it is
implemented.

| Decision | Why | Where |
|---|---|---|
| Every map is drawn on fixed [Web Mercator](/guide/glossary#web-mercator) grids; coarse data are resampled with nearest neighbor, never smoothed | Native pixels stay visible as blocks with their true footprint, which is the point of the project | [Views and grids](/pipeline/views-and-grids) |
| Every tile comes from one API, rendered on the server | The browser decodes no raster formats and holds no render specs; one code path for every image | [Tile layers](/website/tiles) |
| Coarse data are stored on a grid of ~30 m or finer | Each native pixel keeps its footprint to within 15 m after reprojection | [Views and grids](/pipeline/views-and-grids#fine-grids-for-the-website) |
| Large public image services are read live, not copied | No 45-gigapixel copies; the services already tile and resample | [Tile layers](/website/tiles) |
| The maps use deck.gl's `MapView`, but the app keeps its own "world" coordinates | Tiles are geographic; the existing pan/zoom, axes and URL code keep working | [Map views](/website/map-views) |
| The grid draws all its maps on one WebGL canvas | Browsers limit the number of WebGL contexts; one canvas scales to any number of slots | [Viewer, compare and grid](/website/viewer-and-grid#one-canvas-for-the-grid) |
| deck.gl is bundled and committed, pinned to exact versions | The site must not need a build to deploy | [Vendored bundle](/build/vendor) |

## Repository layout

| Path | What |
|---|---|
| `scripts/<dataset>/` | Per-dataset scripts ([datasets](/pipeline/datasets/)) |
| `scripts/common/` | Shared Python: views, resampling, figures, web data, remote services |
| `scripts/website/` | `build_catalog.py`, `Caddyfile` (local server), `vendor/` (bundle build), `benchmark/` |
| `data/` | Downloads (not tracked, except `landmarks.json`) |
| `figures/` | Output PNGs (not tracked) |
| `website/` | The static site: `index.html`, `js/`, `css/`, `vendor/`; generated `catalog.json` (not tracked) |
| `terraform/aws/` | Hosting infrastructure |
| `tiler/` | The tiler service (Python, Lambda image) ([tiler](/tiler/)) |
| `terraform/tiler/` | The tiler's infrastructure (OpenTofu module) |
| `terraform/places/` | The place search API (Lambda behind an HTTP API) |
| `terraform/complete/` | One deployment of everything: site, tiler, place search ([complete deployment](/build/complete)) |
| `scripts/aws-tests/` | Tests that create and destroy real AWS resources |
| `justfile` | `just download`, `build`, `vendor`, `docs`, `deploy`, `serve`, `prefill-lookups` |
| `.github/workflows/` | `docs.yml`: builds the docs on pull requests, publishes them to GitHub Pages from `main` |
| `docs/` | This documentation (VitePress): `just docs` or `npm run dev` in `docs/`; published on [GitHub Pages](/build/docs-site) |
| `CHANGELOG.md` | Changes by version |
