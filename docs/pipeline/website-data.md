# Website data and the catalog

::: info Since the single tile API
The website no longer reads the sources or applies the render specs below:
every image is a collection of the [tile API](/website/tiles), rendered on
the server. The dataset scripts still describe each product this way, and
`build_catalog.py` takes from it what the website needs (titles, time
specs, colorbars); see [The catalog](#the-catalog). The COGs are no longer
shown.
:::

The pipeline describes every image as **data plus instructions**:

- **Sources**: where the values come from. A local COG written by
  `create-cog.py`, or a live service: an ArcGIS ImageServer, XYZ map tiles,
  a Planetary Computer mosaic, NASA data through titiler-cmr, a preset of
  this repository's [tiler](/tiler/), or an ARCO Zarr store.
- **Render specs**: how to color the values (band combination, value range,
  colormap, shading).

Each dataset script writes both into `website/image-data/<dataset>.json`
(plus the `.tif` for a COG). Where a dataset is read live, its pre-built
Greater New Haven snapshot gets its own name: `<dataset>-prebuilt.json`
(CHIRPS, GOES LST, SMAP, VIIRS LST, Black Marble), or `landsat-pan.json`
for the Landsat panchromatic band. `build_catalog.py` then merges all the JSON
files into `website/catalog.json`, the only file the website loads at start.
The helpers are in `scripts/common/web.py`.

```mermaid
flowchart TB
  CC["create-cog.py"] -->|"write_cog()"| Tif[("&lt;dataset&gt;.tif")]
  CC -->|"write_spec()"| Json[("&lt;dataset&gt;.json<br/>sources + products")]
  WL["website-layers.py"] -->|"write_spec()"| Json
  Json --> BC["build_catalog.py<br/>menu TREE"] --> Cat[("catalog.json<br/>crs, extent, sources, tree")]
  Cat --> Site["website"]
  Tif -.->|"range requests"| Site
```

::: warning Design decision: values in the files, colors declared in JSON
The COGs, and most live sources, hold physical values (°C, meters,
reflectance, dB), not colors. Colors are declared in JSON (and, until the
tile API, applied in the browser). Why:
- **One source, many products.** Landsat's five Level-2 products (true
  color, two false-color composites, urban, temperature) are different render
  specs over the same live Planetary Computer source. NISAR's dB bands and
  their ratio are computed in the browser from the raw HHHH and HVHV values
  that titiler-cmr returns.
- **The key matches the image.** The colorbar and legend are drawn from the
  same spec that colors the pixels.

**Cost:** whatever draws the images must implement every render-spec
feature. Before the tile API the browser did so twice: on the GPU for COGs
([COG layers, as of bc319a9](https://github.com/YCGS-lab/multi-resolution-new-haven/blob/bc319a9/docs/website/cog-layers.md)) and on the CPU for live
tiles ([Image-service layers, as of bc319a9](https://github.com/YCGS-lab/multi-resolution-new-haven/blob/bc319a9/docs/website/image-services.md)).
The tile API's collections now carry their own rendering, which must match
the colorbars the catalog takes from these specs.
:::

## Writing COGs

::: code-group
<<< @/../scripts/common/web.py#write-cog [scripts/common/web.py#write-cog]
:::

Three kinds, each compressed for what it holds:

| `kind` | Data | Compression | Overviews | No data |
|---|---|---|---|---|
| `float` | measurements, float32 | [LERC](/guide/glossary#lerc) + DEFLATE with a per-dataset maximum error | average | −9999 |
| `jpeg` | 8-bit RGB imagery (only the [benchmark](/build/benchmark) fixture) | JPEG, quality 90, band-interleaved | average | none |
| `categorical` | uint8 class codes | DEFLATE (lossless) | mode (most common class) | 0 by default, or none |

All are 512 × 512-pixel tiles on a [website grid](./views-and-grids#grids-for-the-website),
written by GDAL's COG driver. The function returns the *source spec* that
goes into the JSON: URL, band names, bounds, size and pixel size.

::: warning Design decision: per-dataset LERC error
Each dataset chooses `max_z_error`, the largest allowed difference between a
stored value and the original: 0.01 °C for land surface temperature,
0.0005 m³/m³ for soil moisture, 0.002 for ASTER's elevations and hillshade.
It is set well below what the colormap can show, and well below the data's
own accuracy, so the loss is invisible. Files are many times smaller than
with lossless compression.
:::

::: danger Constraints from the browser decoders
- **No data is stored as −9999, not NaN.** The browser's LERC decoder
  ignores LERC's own validity mask: geotiff.js did, and deck.gl-raster 0.8.1
  still does. Values below −9000 are treated as no data, loosely, because
  LERC is lossy.
- **JPEG COGs are band-interleaved** (`interleave="band"`), so each band is
  its own grayscale JPEG. This was needed because geotiff.js did not convert
  YCbCr JPEGs to RGB. deck.gl-raster decodes JPEGs with the browser's image
  decoder, which handles YCbCr. A pixel-interleaved YCbCr JPEG COG would be
  smaller and need one decode per tile instead of three. This is worth doing
  now that geotiff.js is gone, but it is not done yet. Only the benchmark
  fixture writes JPEG COGs today.
- **Band names must be JavaScript identifiers** (`assert` in `write_cog`),
  because band expressions refer to them by name.
:::

## Sources the website reads live

::: code-group
<<< @/../scripts/common/web.py#arcgis-source [scripts/common/web.py#arcgis-source]
:::

::: code-group
<<< @/../scripts/common/web.py#xyz-source [scripts/common/web.py#xyz-source]
:::

`native_m`, the source's ground pixel size, limits how far the website
requests finer tiles. For ArcGIS sources, `raw=True` asks for float32 values
with a `scale` factor (e.g. US survey feet to meters) and a `nodata` value.
`raw=False` takes the server's 8-bit rendering, with `band_ids` choosing the
red, green and blue bands (CIR = bands 3, 0, 1). XYZ sources are
`smooth=True` by default: map tiles contain text, so they are scaled smoothly
instead of showing pixel blocks (Planet's imagery tiles are `smooth=False`).

Four more kinds read data for the selected timestep: a Planetary Computer
mosaic (Landsat, NAIP), NASA collections through titiler-cmr (NISAR),
presets of this repository's [tiler](/tiler/) (SMAP, Black Marble, GOES LST,
VIIRS LST, CHIRPS), and an ARCO Zarr store read in the browser (ERA5-Land).
Except for NAIP's 8-bit images, they return raw values, colored by the same
render specs:

::: code-group
<<< @/../scripts/common/web.py#pc-mosaic-source [scripts/common/web.py#pc-mosaic-source]
<<< @/../scripts/common/web.py#titiler-cmr-source [scripts/common/web.py#titiler-cmr-source]
<<< @/../scripts/common/web.py#tiler-source [scripts/common/web.py#tiler-source]
<<< @/../scripts/common/web.py#arco-zarr-source [scripts/common/web.py#arco-zarr-source]
:::

## Render specs

A product is a list of **layers** drawn bottom to top. Each layer is a
source name plus a render spec:

::: code-group
<<< @/../scripts/common/web.py#simple-render-specs [scripts/common/web.py#simple-render-specs]
:::

::: code-group
<<< @/../scripts/common/web.py#colormap-spec [scripts/common/web.py#colormap-spec]
:::

::: code-group
<<< @/../scripts/common/web.py#categorical-spec [scripts/common/web.py#categorical-spec]
:::

| `type` | Colors from | Used by |
|---|---|---|
| `identity` | the source's own RGB, optionally desaturated and lightened | imagery, street maps, ICESat-2 basemap |
| `rgb` | three `channel`s, each a band or an expression stretched from `min`..`max` with a gamma | Landsat composites, NISAR composites |
| `colormap` | one band or expression, normalized (linear or log) and looked up in 256 colors, with `under`/`over` colors | temperatures, elevation, soil moisture, ... |
| `categorical` | integer codes looked up in a table; unlisted codes transparent | impervious surface, ICESat-2 |

`colormap` has two shading options:

- `shade` multiplies the colors by a hillshade from another band. That band
  is either stored in the file (`precomputed`, ASTER) or computed in the
  browser from an elevation band (lidar, 3DEP).
- `hillshade=True` colors the hillshade of the band instead of the band.

An `expr` is a JavaScript-style arithmetic expression over band names, with
`log10`, `log`, `exp`, `sqrt`, `abs`, `min`, `max` and `pow`. For example
NISAR's `"hh - hv"`: its bands are in dB, so the difference is the ratio
HH/HV in dB.

The matplotlib colormap and norm used for the figure are converted here:
256 sampled colors, `vmin`/`vmax`, linear or log scale. That keeps the
website's colors identical to the figure's.

::: code-group
<<< @/../scripts/common/web.py#layer-and-product [scripts/common/web.py#layer-and-product]
:::

`dilate_px` grows data pixels by that many screen pixels into the transparent
pixels around them. It keeps sparse 20 m ICESat-2 footprints visible when
zoomed out. The text fields (`title`, `subtitle`, `native`, `source`,
`legend`) are shown around the map.

::: code-group
<<< @/../scripts/common/web.py#write-spec [scripts/common/web.py#write-spec]
:::

## The catalog

`scripts/website/build_catalog.py` reads every `website/image-data/*.json`
and keeps the products that have a tile API collection:

::: code-group
<<< @/../scripts/website/build_catalog.py#load-and-resolve [scripts/website/build_catalog.py#load-and-resolve]
:::

For each it writes what the website needs and nothing it does not (no
sources, no render specs):

::: code-group
<<< @/../scripts/website/build_catalog.py#collections [scripts/website/build_catalog.py#collections]
:::

- **`collection`**: the tile API collection (`COLLECTIONS`).
- **Tiling**: `tile_size` and `smooth` of XYZ sources (street maps,
  Planet); `max_zoom`, the deepest zoom whose tile pixels are as fine as the
  source's (`max_tile_zoom`).
- **Key**: the colorbar of the first `colormap` layer, unless the provider
  chooses the colors (`PROVIDER_COLORS`: Esri's shaded relief), where
  `key_note` says so instead. `attribution` from the sources.
- **Time**: the dataset's time spec, with what the browser asks itself:
  a STAC search's endpoint, collection and query; ERA5-Land's hours from the
  tile API; each filter's query `param` (`FILTER_PARAMS`).
- **`requires`**: only a credential the provider needs from the user
  (Planet). The API holds every other key itself.

The menu structure is a hand-written tree. Its labels are short because the
menu shows them under their group names:

::: code-group
<<< @/../scripts/website/build_catalog.py#tree [scripts/website/build_catalog.py#tree]
:::

Products not built (missing JSON) or without a collection are left out,
along with groups that end up empty, so a partial build still gives a
working site. Built products missing from `TREE` appear under "Other". The
output:

::: code-group
<<< @/../scripts/website/build_catalog.py#catalog-json [scripts/website/build_catalog.py#catalog-json]
:::

`catalog.json` holds the CRS, the extent of the Greater New Haven view and
the tree of products. The website reads nothing else at start-up. See
[Catalog and coordinates](/website/catalog).
