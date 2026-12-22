# Benchmark

`scripts/website/benchmark/bench.mjs` compares two or more deployments of
the website in headless Chromium, driven with Playwright: typically the
production site against a dev deployment.

## Running it

```sh
cd scripts/website/benchmark && npm ci
node bench.mjs --runs 3 --out prod-vs-dev.json before=https://<prod site>/ after=https://<dev site>/
node report.mjs prod-vs-dev.json      # Markdown tables
```

`--only <regexp>` runs some scenarios (`--only '^load:'`), `--products`
replaces the product list, `--latency <ms>` adds a fixed delay per request
through Chrome DevTools. `--chrome` (or `CHROME`) runs a Chromium of your
own, e.g. one with a GPU; else Playwright's.

| Scenario | Measures |
|---|---|
| `payload` | JavaScript and wasm downloaded, raw and gzipped |
| `load:<product>` | page load to a finished map, full extent |
| `zoom:<product>` | four 2× zoom-ins, each until settled |
| `pan:<product>` | a 3 s drag at 8×: frame times |
| `switch` | stepping through five Landsat products on one date |
| `grid` | a 2 × 2 grid: Landsat, CT orthoimagery, 3DEP hillshade, NAIP |

The default products (`--products`) are Landsat true color, NISAR GCOV,
SMAP root-zone soil moisture, the 3DEP hillshade, CT orthoimagery and
ERA5-Land 2 m temperature, one per kind of source behind the tile API
(STAC mosaic, CMR granule, ArcGIS service, Zarr store). Each is pinned to a
timestep (`landsat/truecolor@2024-08-27`), so both sites draw the same one,
whatever their "Latest" is.

Each run uses a fresh browser, so nothing is cached between runs. Reported:
time to settle; the **data requests** (every request outside the site's own
origin, plus its `image-data/`: tiles, COG ranges, date searches; not
fonts, scripts or styles), their
bytes and the number of hosts they went to; main-thread long tasks
(> 50 ms) and total blocking time; frame times for `pan`; medians of the
runs. Data requests are counted from the network by Playwright, so
cross-origin sizes are known whatever the servers' CORS headers say.

::: code-group
<<< @/../scripts/website/benchmark/bench.mjs#data-requests{js} [scripts/website/benchmark/bench.mjs#data-requests]
:::

### Instrumenting the page <Badge type="warning" text="decision" />

::: code-group
<<< @/../scripts/website/benchmark/bench.mjs#instrument{js} [scripts/website/benchmark/bench.mjs#instrument]
<<< @/../scripts/website/benchmark/bench.mjs#settle{js} [scripts/website/benchmark/bench.mjs#settle]
:::

::: warning How "settled" is detected
A map is settled when no tile request is pending, every deck.gl layer
reports `isLoaded`, and both hold for 300 ms. To count requests from the
very first, the script patches the `LoadingState` prototype at the moment
`main.js` assigns `window.app`, before any tile is requested.

After a zoom or pan no new request may be needed (beyond a product's
deepest tile zoom, tiles are scaled up), so those scenarios wait only for
the quiet period. Page loads also require at least one request to have started.

The benchmark drives the page through `window.app`, the debugging handle
`main.js` exposes. It works on versions before and after the
[single tile API](/website/single-api) because their Viewer, Grid and
`LoadingState` have the same interface.
:::

::: danger No GPU in the test environment
In a container without a GPU, Chromium renders WebGL in software
(SwiftShader), and per-pixel GPU work becomes far more expensive than on
real hardware. Frame times are an upper bound. Re-run on a machine with a
GPU (`--chrome /path/to/chrome`) before drawing conclusions about frame rates.
:::

The fixture COGs that earlier runs used (`fixtures.py`) were removed with
the COG path. Results of the deck.gl-raster migration's runs, with every run's numbers:
[benchmarks/2026-10-10](/benchmarks/2026-10-10), summarized in
[Performance](/comparison/performance). v0.7 against v0.8, both deployed
behind CloudFront: [benchmarks/2026-11-04](/benchmarks/2026-11-04).
