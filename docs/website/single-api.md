# One tile API: before and after

Until commit `bc319a9` the website read every source itself: it decoded COGs
on the GPU, colored raw tiles from image services and tilers on the CPU, and
read ERA5-Land from a Zarr store. Now every image is a collection of one
[tile API](./tiles), rendered on the server, and the browser only draws
PNG tiles. This page measures what that removed. Pre-built COGs and the
ICESat-2 tool were dropped at the same time (they had no tile API
collection); their code is counted in the "before" column.

All numbers compare `bc319a9` (before) with this branch (after), measured on
the files in the repository; gzip is level 9.

## Tile code paths

| | Before | After |
|---|---|---|
| Ways a tile is fetched and drawn | 8: COG (deck.gl-raster, decoder workers, GLSL from render specs), ArcGIS ImageServer (float TIFF, CPU coloring), XYZ templates, XYZ with a time or key (Planet), Planetary Computer mosaics (NPY), titiler-cmr (NPY), this repository's tiler (NPY), ARCO Zarr (zarrita) | 1: `{api}/xyz/{collection}/{z}/{x}/{y}.png` |
| Render-spec interpreters | 2 (GLSL for COGs, JavaScript for everything else) | 0 (the catalog keeps only the colorbar) |
| deck.gl layer types for images | `FinerCOGLayer` (subclass of deck.gl-raster's `COGLayer`, with a private-field workaround), live `TileLayer`, plain XYZ `TileLayer`, Zarr `BitmapLayer` | one `TileLayer` of `BitmapLayer`s |
| Layers per product | 1–3 (a product was a stack of render-spec layers) | 1 (the API composites) |
| Hosts the page gets tiles from | 11: the site's own COGs, planetarycomputer.microsoft.com, cteco.uconn.edu, elevation.nationalmap.gov, server.arcgisonline.com, basemap.nationalmap.gov, tile.openstreetmap.org, openveda.cloud (titiler-cmr), arco.datastores.ecmwf.int, tiles.planet.com, the tiler | 1: the tile API |
| Other hosts (date searches, places) | Planetary Computer STAC, CMR, api.planet.com, the place search | the same, plus the tile API's `/times` for ERA5-Land |
| Credentials entered in the browser | Planet, CDS (ERA5-Land) | Planet only (the API holds the CDS key) |
| `env.json` | `cloud` ("auto": cloud-only products grayed out locally), `services.tiler`, `services.titiler_cmr`, `services.places` | `services.api`, `services.places` |

## Application code

`website/js/`, lines per module:

| Module | Before | After |
|---|---:|---:|
| `tiles.js` | 1017 | 330 |
| `cog.js` | 573 | — |
| `zarr.js` | 318 | — |
| `icesat2.js` | 604 | — |
| `location.js` | 361 | 275 |
| `env.js` | 195 | 171 |
| `main.js` | 240 | 219 |
| `animation.js` | 592 | 563 |
| `catalog.js` | 113 | 109 |
| `mapview.js` | 552 | 547 |
| `time.js` | 508 | 515 |
| `grid.js`, `picker.js`, `slot.js`, `timecontrol.js`, `viewer.js` | 1721 | 1721 |
| **Total** | **6794 lines, 16 modules** | **4450 lines, 13 modules** (−34%) |

`git diff --shortstat bc319a9` over `website/js`, `index.html` and
`css/`: 17 files changed, 262 insertions, 2829 deletions. Without the
ICESat-2 tool and its location-tools menu (≈ 700 lines), the tile API alone
removed ≈ 1650 lines: `cog.js`, `zarr.js` and two thirds of `tiles.js`.

| | Before | After |
|---|---:|---:|
| `website/js/` raw | 276.0 kB | 180.8 kB |
| `website/js/` gzipped | 94.4 kB | 61.8 kB |
| `index.html` | 296 lines, 16.9 kB | 255 lines, 14.2 kB |
| `css/style.css` | 2379 lines, 40.0 kB | 2197 lines, 37.0 kB |

## Vendored code

| File | Before (raw / gzipped) | After (raw / gzipped) |
|---|---:|---:|
| `deck-gl-raster.js` → `deck-gl.js` | 1307.7 kB / 380.8 kB | 1018.4 kB / 283.0 kB |
| `geotiff-worker.js` (COG decoder worker) | 63.7 kB / 25.6 kB | — |
| `lerc-wasm.wasm` (LERC decoder) | 117.0 kB / 31.6 kB | — |
| `zarrita.js` (Zarr reader and codecs, loaded on first ERA5 use) | 1427.1 kB / 475.0 kB | — |
| **Total** | **2915.5 kB / 913.0 kB** | **1018.4 kB / 283.0 kB** (−65% / −69%) |

npm packages in the bundles (`versions.json`): 97 → 74. Removed:
deck.gl-raster and deck.gl-geotiff, `@developmentseed/geotiff`, `affine`,
`morecantile`, `proj`, `raster-reproject`, `lzw-tiff-decoder`,
`@cogeotiff/core`, the `@chunkd` readers, `lerc`, `proj4`, `wkt-parser`,
`mgrs`, `flatbush`, `flatqueue`, `zarrita` with `@zarrita/storage`,
`numcodecs` and `fzstd`. The build lost its second entry point, the worker
bundle and the wasm copy step.

A first page load (JavaScript only, measured by the [benchmark](/build/benchmark)'s
`payload` scenario on this branch): 14 files, 1199 kB, 346 kB gzipped.
Before, the page loaded the deck.gl-raster bundle at start, and the decoder
worker and wasm (once per worker) with the first COG.

## The catalog

`catalog.json` no longer carries sources or render specs: a product is its
collection, tiling (`tile_size`, `max_zoom`, `smooth`), time spec, colorbar
(`key`) and text. With 30 products it is 91.9 kB (12.9 kB gzipped).
`build_catalog.py` reads the same dataset specs as before; see
[The catalog](/pipeline/website-data#the-catalog).

## What the browser still does

- Lists the timesteps with data over the view (STAC, CMR, the Planet
  Basemaps API, fixed lists and ranges; ERA5-Land from the tile API), with
  filters and scene footprints ([Time](./time)).
- Draws tiles with deck.gl: comparisons (swipe, opacity, spy), the grid on
  one canvas, failed-tile hatching and retries, the "no data in scene"
  footprints ([Tile layers](./tiles)).
- Caches tiles (compressed, 1500) and fetches them ahead for the animation.
- Keeps the Planet key and sends it with Planet tile requests.

## What moved to the API

Everything about reading and coloring data: which provider serves a
product and how (redirect, proxy or render), composites and pixel selection
over a window, cloud-cover filtering of the scenes drawn, scale factors and
no-data values, colormaps, hillshades, and the ERA5-Land store's key. A
change to how a product looks is now a change to the tiler's collection,
not to the website; the colorbar in `build_catalog.py` must match it.
