# Tile layers (one API)

Every image on the site comes from one place: the tile API whose base URL is
`services.api` in `env.json` ([terraform/tiler](/tiler/)). Each catalog
product names a **collection** of that API, and every tile is a rendered
image:

```
{api}/xyz/{collection}/{z}/{x}/{y}.png?datetime=…[&pixel_selection=…][&max_cloud_cover=…][&api_key=…]
```

The API renders on the server, or redirects or proxies to a provider that
does (Planetary Computer, Esri, Planet, NASA). The browser decodes no raster
formats, runs no colormaps and holds no render specs: `website/js/tiles.js`
turns a product into one deck.gl `TileLayer` of `BitmapLayer`s. How much
code this removed is measured on [One tile API](./single-api).

## The tile URL <Badge type="warning" text="decision" />

::: code-group
<<< @/../website/js/tiles.js#tile-url [website/js/tiles.js#tile-url]
:::

- **`datetime`** is the selected timestep ([time keys](./time#the-time-spec)):
  the key itself for year, month and day steps (`2024`, `2024-08`,
  `2024-08-27`), an ISO instant for hours and times
  (`2026-07-20T17:00:00Z`). A window (compare a range of dates) is
  `start/end`, end exclusive, plus `pixel_selection` (how its scenes are
  combined: `first`, `median` or `mean`) when the user picked one.
- **Filters** of the product's time spec (cloud cover) send their `param`
  (`max_cloud_cover`), from `FILTER_PARAMS` in `build_catalog.py`.
- **`api_key`**: Planet's key, from the [credentials](./time#where-the-website-runs-and-credentials),
  passed through to the provider. It is left out of the layer id, so it is
  not in deck.gl's logs.
- A product without a timestep yet, or without its key, has no URL and draws
  nothing; [the map says why](./time#why-an-image-is-not-drawn).

## Fetching and caching tiles

::: code-group
<<< @/../website/js/tiles.js#tile-fetch [website/js/tiles.js#tile-fetch]
<<< @/../website/js/tiles.js#tile-cache [website/js/tiles.js#tile-cache]
:::

- **Status codes.** 200 is the image; 204 (and 404) is "no data here" and
  draws nothing; a 302 is followed by the browser (the API may send a tile
  straight to the provider); a 5xx is retried once after a second (a cold
  start or a busy provider); anything else is a failed tile.
- **One cache** for every map and the animation: 1500 tiles, least recently
  used dropped, keyed by URL. It holds the compressed images (`Blob`s, tens
  to hundreds of kB), decoded with `createImageBitmap` only when a layer
  draws them. Failed and aborted requests are not kept.

## The tile layer <Badge type="warning" text="decision" />

::: code-group
<<< @/../website/js/tiles.js#tile-layer [website/js/tiles.js#tile-layer]
<<< @/../website/js/tiles.js#product-layers [website/js/tiles.js#product-layers]
:::

- **Tile size and zoom.** 512-pixel tiles, one zoom level finer on high-DPI
  screens (`zoomOffset`), so a tile pixel is about one device pixel. Street
  maps and Planet (`tile_size: 256` in the catalog) are 256-pixel tiles at
  their design size, so labels stay readable. `max_zoom` is the deepest zoom
  the API serves for the collection (where tile pixels match the source's
  native size); beyond it tiles are scaled up, not requested again. Below
  the product's `min_zoom` no tiles are requested
  ([Pan and zoom limits](./map-views#pan-and-zoom-limits)).
- **Pixels.** Bitmaps are drawn with nearest-neighbor filtering, so native
  pixels stay sharp blocks, except for products marked `smooth` (the street
  maps, which hold text).
- **One layer per product.** The layer id holds the map slot, the product
  and the URL (without the key): a new timestep or option is a new layer
  with its own tiles, and deck.gl drops the old one. Products are no longer
  stacks of layers; the API composites them.
- **`maxRequests: 8`** concurrent tile requests per layer.
- **Loading state.** Each request reports to the map's
  [loading state](./map-views#loading-state) ("Loading…", the failure count
  and the retry).
- **Failed tiles** are kept as `FAILED` and drawn as a `FailedTileLayer`: a
  `BitmapLayer` hatched in red by a shader hook. "N tiles failed to load.
  Click to retry" bumps the loading state's `generation`, the `getTileData`
  update trigger: deck.gl reloads the tiles in view, the loaded ones
  straight from the tile cache.
- **Scene footprints.** For products whose date search returns footprints
  (STAC, CMR), the layer draws them under each loaded tile as a
  `FootprintLayer` (gray dots on white), so "no data in scene" is told apart
  from "no scene". Not in Opacity comparisons, where B's missing data should
  show A. See [Map views](./map-views#loading-state) for the three looks.

::: code-group
<<< @/../website/js/tiles.js#empty-area-patterns [website/js/tiles.js#empty-area-patterns]
:::

## Keys and credits

The colorbar and attribution of a product are catalog fields (`key`,
`attribution`), written by `build_catalog.py` to match what the API draws.
Where the provider renders with its own colors and there is no colorbar to
show (3DEP and CT lidar elevation, shaded relief), `key_note` says which
rendering it is, under the map's key.

## Fetching ahead for the animation

::: code-group
<<< @/../website/js/tiles.js#prefetch [website/js/tiles.js#prefetch]
:::

`prefetchTiles` lists the tiles a `TileLayer` would pick for an area and
zoom, as jobs that fill the tile cache; the [Animation tab](./time#animation-tab)
runs them for every frame before playing. `prefetchEstimate` is the tile
count shown before loading.

## What the browser no longer does

Before the single API, the browser read eight kinds of sources itself: COGs
(decoded in workers and colored by generated GLSL shaders, through
deck.gl-raster), ArcGIS ImageServers (float TIFFs colored on the CPU), XYZ
templates, Planetary Computer mosaics, titiler-cmr, this repository's tiler
(NPY tiles), and ERA5-Land's ARCO Zarr store (zarrita). That code, its
render-spec interpreter (in GLSL and again in JavaScript), the COG decoder
worker, the LERC wasm and zarrita are gone. The pages that compared those
approaches ([Coloring](/comparison/coloring), [Reading](/comparison/reading),
[Basemaps and services](/comparison/services)) link to the code as of
commit `bc319a9`.
