# Changelog

## 0.11.2 (2026-12-24)

- **Pre-generated tiles (`tiler_pmtiles`) are served from a new server's first request.** For up
  to a minute after its machine started, a new router Lambda didn't read the index of archives and
  had the providers render every tile: the right images, but slower.
- Upgrading: apply the API. Nothing to purge or rebuild.

## 0.11.1 (2026-12-23)

- **Connecticut's 2023 lidar relief** (`ct-lidar-elevation` and `ct-lidar-hillshade`, the default
  year) is no longer about 3 times too flat. Its heights were converted from feet to meters, but
  the 2023 service's pixels are in feet too. The hillshade's contrast (standard deviation, of 255)
  near New Haven at 1 m per pixel, in EPSG:6434: 18.6, before 6.3; from Connecticut's original DEM,
  18.8. In EPSG:3857: 14.2, before 4.5; the 2016 layer, 14.4. The 2016 layers (a service in meters)
  and `ct-lidar-surface` were right and are the same images as before.
- Upgrading, in this order:
  1. Apply the API.
  2. With `tiler_pmtiles`, rebuild the New Haven 2023 archives of `ct-lidar-elevation` and
     `ct-lidar-hillshade`, which hold the flat relief and are served before anything else
     (`submit.py sites --products ct-lidar-elevation,ct-lidar-hillshade`; it also rebuilds 2016,
     unchanged). `index` lists only the new build, so first copy every other product's archives
     into its prefix, in each region's bucket; then `index`, and `prune` last.
  3. A minute later, purge in CloudFront `/xyz/ct-lidar-elevation/*`,
     `/collections/ct-lidar-elevation/*`, `/xyz/ct-lidar-hillshade/*` and
     `/collections/ct-lidar-hillshade/*`, which keeps images for a year
     (`just purge ct-lidar-elevation`, `just purge ct-lidar-hillshade`).

## 0.11.0 (2026-12-23)

- **Maps in NAD83** (`/collections/{id}/map`), to overlay the original files of the US imagery
  and elevation exactly. `crs=EPSG:6434` (Connecticut state plane, US survey feet) for the
  Connecticut orthoimagery and lidar, `EPSG:6318` (NAD83 latitude / longitude) for those, 3DEP
  and NAIP, and `EPSG:26910` to `26919` (NAD83 / UTM) for NAIP's original pixels. Each
  collection lists its own in `crs`; others are a 400.
- **Datums documented** (`docs/tiler/single-api.md`, "Datums", and each collection's
  description): the Connecticut and 3DEP servers convert NAD83 to WGS 84, which moves the images
  about 1 m from the original files as GDAL and QGIS place them; NAIP isn't converted. The
  website says so under NAIP.
- Upgrading: nothing to purge or rebuild. Default maps and tiles are the same images as before.

## 0.10.2 (2026-12-23)

- **CMR searches of tiles whose bounds round outwards** (about 40% of the world's tiles at
  zooms 5 to 8, fewer above) use the tile's own parent tile. Two of the four edges had no
  allowance for rounding, so such a tile seemed to cross into its neighbour and shared the
  search of a much larger tile (6/4/28 that of 3/0/3): more granules to read and filter, and
  lists cut off at 200 that cost a second search. No wrong images were seen. Upgrading: nothing
  to do. These tiles look up new keys in the lookup cache, so the first request for each
  parent tile and search asks CMR once more. Entries of the larger tiles that nothing asks
  for any longer are never read wrongly; they expire on their own (90 days at most) and the
  weekly prune job rechecks them until then. Greater New Haven keeps its entries from zoom 4
  up, including pre-filled ones; only its zoom 2 and 3 tiles move (pre-fill them again if you
  use `--zooms` that low).

## 0.10.1 (2026-12-23)

- **Tiles near the antimeridian** (`viirs-lst` and the other collections found through CMR) no
  longer fail with a 500 (`TopologyException: side location conflict`). A granule's footprint
  crossing longitude 180 was read as a plain lon/lat polygon: often self-intersecting, and
  spanning the rest of the world, so that other tiles could also stop looking for granules too
  early and have holes. Footprints are now cut at the antimeridian; those around a pole, or
  still crossing themselves, never count as covering a tile. Upgrading: granule lists already
  in the lookup cache are corrected by the weekly prune job; tiles with holes already in
  CloudFront need a purge (`/xyz/viirs-lst/*`, `/collections/viirs-lst/*`).

## 0.10.0 (2026-12-23)

The API now does what its `/conformance` says, sends the format asked for, and opens in GDAL
and QGIS. Upgrading: apply the API first, then deploy the website; then purge
`/collections/*`, `/xyz/*`, `/conformance`, `/openapi.json` and `/` in CloudFront, which
keeps images in the wrong format for up to a year.

- **Formats**: `f=`, a file extension or `Accept` gives that format from every provider (before,
  `.png` could be a JPEG or WebP). New: `f=tif`, a GeoTIFF (RGBA, deflate, with its CRS and
  position), and `f=cog`, a cloud-optimized one with overviews, also by media type and profile.
- **Maps** (`/collections/{id}/map`): `crs`, `center`, `subset`, `scale-denominator`,
  `mm-per-pixel`, `bgcolor`, `transparent` and open time intervals; `Content-Crs`,
  `Content-Bbox` and `Content-Datetime` headers. Landsat and NAIP have maps, joined from tiles.
- **GDAL's OGCAPI driver** opens every collection that has maps, by default options, tiles or map.
- Metadata: tilesets with row and column limits and their tile matrix set, `crs` lists, valid
  temporal extents; the landing page and `/conformance` list only what is implemented.
- A provider's HTML error page is a JSON 502, after one retry; before, it was passed on.

Changed behavior:

- Maps are in longitude / latitude (CRS84) unless `crs=EPSG:3857` asks otherwise; before, always
  Web Mercator without saying so. They are never redirects. Areas without data are blank images,
  not 204s.
- `/xyz/….png` is PNG, often larger than the WebP it was. `/xyz/{id}/{z}/{x}/{y}` without an
  extension is the provider's own format; the website uses it.
- OGC tiles of 512 pixels are at `/map/tiles/WebMercatorQuad512/…`; `WebMercatorQuad` is a 404
  that names the new path (basemaps and Planet stay on it).
- Unknown query parameters are a 400 on maps and OGC tiles. Images over 2048 pixels a side
  (before, 400) or about 4.6 MB are a 413.

## 0.9.2 (2026-12-23)

- **Maps of the ArcGIS collections** (`ct-ortho-*`, `ct-lidar-*`, `3dep-*`) cover exactly the
  `bbox` asked for. When its shape (in EPSG:3857) was not that of `width` x `height`, ArcGIS
  widened it without saying so, and the image was misplaced once georeferenced with the
  requested `bbox`; it is now stretched to the size asked for, as in the other collections.
  Tiles were not affected. Upgrading: purge these collections' cached maps in CloudFront
  (`/collections/<id>/*`), kept for a year.

## 0.9.1 (2026-12-23)

- **ERA5-Land dates** no longer fail while ECMWF appends to its store. Its time
  coordinate can briefly be out of order, and pandas refuses to slice such an index by
  label: `/collections/era5-*/times` answered 404, cacheable for an hour. Times are now
  picked with a mask, sorted, each once.
- Listing times when the data's host fails (CMR, a Zarr store, a bucket) answers 503 with
  `Retry-After: 60`, never cached, instead of a 404 or 500.
- A provider that throttles us or fails is a 503 with `Retry-After`, never cached: a
  remote file's host answering 429 or 5xx (CHIRPS's host answers AWS with 429; before, a
  500), and a proxied provider's 429 (before, passed on as 429).

## 0.9.0 (2026-12-22)

Bowerbird gets every map from one API. Upgrading a deployment from 0.8.x: Docs → Build →
Complete stack (the tiler Lambdas are replaced, from container images to zip packages:
plan with `-replace` on each region's `aws_lambda_alias.live`, then `just deploy` right
after the apply, since the site and `env.json`'s `services.api` change together; delete the
bucket's old `image-data/`).

- Pre-production round:
  - **ASTER GDEM v3** is back, global and live (Elevation → ASTER GDEM v3): the API's
    `aster-elevation` and `aster-hillshade` collections, rendered next to the data
    (titiler's terrain colors over −500 to 1500 m; hillshade with a per-zoom vertical scale,
    preset renders take `zooms` now). Links to `aster-dem/*` keep working.
  - **Request limits** on the public API, adjustable per stack (`tiler_limits`, env
    `YCGS_LIMIT_*`): tile indices and zooms (tiles more than one zoom below or two above a
    tiler-rendered collection's zooms are 404s), image sizes (2048 px), `datetime`
    intervals (366 days; Landsat 366 and NISAR 90 from `products.yaml` `window`; only
    single time steps elsewhere), dates (1900 to a year ahead), granule counts
    (`items_limit` ≤ 100). They cover the OGC API and the raw endpoints (`/datasets`,
    `/cmr`, `/xarray`, `/cog`), which stay public. Docs → Tiler → One API → Request limits.
  - A provider error sent as HTTP 200 (Esri's JSON, GIBS's XML) is a 502 and never cached;
    before, it was kept a year in CloudFront as a tile. The router's `/healthz` no longer
    shows the tiler's function ARN (the account ID).
  - **PMTiles builds** each go under their own prefix (`b<UTC time>/`), with `index.json`
    pointing at it; `submit.py prune` deletes older builds after the index moves. Warm
    Lambdas cache archives by key and size, so a rebuild never serves a stale directory.
    Products build in their deployment's region unless `submit.py` names another (ASTER
    needs nasa's Earthdata login), and a build where every tile failed fails its Batch job.
  - Tiles: a 5xx response's body is dropped before the retry, so a failed request no
    longer stays open (pages over a flaky provider, such as USGS 3DEP, waited a minute).
  - `?service.*` overrides in the page URL work on a local server only (`localhost`): on a
    deployed site a link could send a stored Planet key to any host.
  - Links naming images that were removed (pre-built snapshots, ICESat-2, PRISM, CT
    impervious, Landsat panchromatic) open a "No longer available" notice and show Landsat
    true color in those slots.
  - The nasa tiler has 5120 MB by default (was 3008): NISAR mosaics peak at ~4.3 GB and
    ran it out of memory. The cost guard's ceiling rises with it, from ~$17/h to ~$23/h.
  - Landsat starts at zoom 8 (was 7), where Planetary Computer's mosaics start.
  - `just deploy` leaves `website/image-data/` out (85 MB the site no longer reads).
  - README rewritten for the single API; the docs moved with the repository to
    <https://ycgs-lab.github.io/bowerbird/>.

- Viewer round (stacked on the single API):
  - **Place controls** next to the search box: mark the place with a dot, its box or nothing
    (`pd=` in the URL), and ⌖ Go to place to fit every map back to it.
  - **NISAR** reads GCOV V1 and the provisional collection in one search per parent tile
    (V1 preferred, one granule per acquisition, HV granules only), so dates after 21 Oct 2026
    appear; the source line says V1 or **provisional**. Window renders (median, average)
    are now cached in the lookup cache too.
  - **Compare layout**: a grid row per image with reserved space, so changing one image's
    dataset no longer moves the other's controls or the map.
  - **Overpass times** in the subtitles of Landsat, NISAR, Black Marble and Planet, as VIIRS
    has ("~10:00 local solar time").
  - **Colors**: a colorbar's palette, range, direction and outside-range handling can be
    changed in the browser (tiles are recolored, not refetched; `cm`, `cr`, `crev`, `cout`
    in the URL). Comparing two images of the same quantity offers **Sync colors** (on by
    default): one palette over the overlap of their ranges, e.g. Landsat and VIIRS LST at
    20-45 °C.
  - **UTC / Local** toggle for times of day (GOES, ERA5-Land, SMAP): the civil time zone at
    the map's center (vendored `tz-lookup`); `tz=local` in the URL.
  - Dates are listed for the **middle 90% of the view**, so a date whose scenes only touch
    the map's edge (a sliver in one corner) is no longer offered.
  - With **Max cloud cover** set, "Timestep not available" says whether the cloud cover is
    why ("… is above 10% cloud cover. Raise Max cloud cover to show it.") or not ("… at any
    cloud cover").
  - Animation: after Load imagery, the button's label change no longer re-wraps the controls
    in a loop (the map was resizing every frame at some window widths).
  - **UI test** (`scripts/website/ui-test/`, Docs → Build → UI test): a Playwright run through
    the website, from the default page to every dataset at Niagara Falls and random places,
    with the comparison modes and the animation.

- One API for every map (Docs → Tiler → One API for every map): the tiler's OGC API dispatcher
  (`/xyz/{collection}/{z}/{x}/{y}.png`, `/collections`) renders or fetches every Bowerbird
  map, from this tiler's presets, Planetary Computer, Esri ImageServers, NASA GIBS or
  pre-generated PMTiles; basemaps and Planet are redirected. A router Lambda per region
  (`tiler_router`, `router.zip`) answers what needs no rendering; `tiler_pmtiles` adds
  PMTiles buckets and AWS Batch builds next to the data (`scripts/pmtiles/`, the bookmarked
  places in `sites.yaml`). Documented in OpenAPI 3.1 (`/openapi.json`), shown with Scalar at
  `/docs`, where browsers opening the API's URL land. The API is public (`tiler_cors_origins`, default `["*"]`, CORS
  headers from CloudFront); how to add JWT authentication later is in the docs.
- The website draws every tile from that API (`services.api` in `env.json`): one tile
  path instead of eight, one host instead of eleven, 34% less JavaScript and a deck.gl-only
  vendor bundle (Docs → Website → One tile API: before and after). Pre-built COGs and the
  ICESat-2 tool are removed, and with them PRISM, CT impervious surfaces 2023 and Landsat
  panchromatic (pre-built only, with no API collection yet). Some maps look different where the outside provider renders
  them (3DEP and Connecticut lidar use Esri's color ramps).

- Tiler Lambdas are zip packages on the managed Python 3.14 runtime (`tiler_packaging`,
  default `zip`; `image` keeps container images): bytecode only, boto3 from the runtime,
  dependencies unpacked to `/tmp` at init (`ycgs_titiler.lambda_entry`), uploaded to a
  per-region `<name>-code-<region>` bucket. Without SnapStart, init takes a predictable
  3-5 s; container images took 3.5-4.5 s once Lambda had cached them but over 10 s (Lambda's
  init limit, then 503s at API Gateway's 30 s) right after a deploy or a quiet spell.
- The tiler zip fits Lambda's 250 MB limit unpacked (207 MB on x86_64, an estimated ~220 MB
  on arm64), so nothing is unpacked to `/tmp` at init (that took 1.4-2.7 s per cold start):
  shared objects stripped, numpy built without BLAS, one copy of the PROJ data, and what the
  tiler never loads left out (`tiler/package/trim.txt`). The build checks the zip in a clean
  runtime image and fails over 250 MB. Tiles are byte-identical. `ephemeral_storage_mb` is back
  to 512. Measurements and the alternatives tried: Docs → Tiler → Evaluation: zip package size.
- SnapStart is off by default (`tiler_snap_start`): no snapshot billed around the clock.
  Deployments that set it explicitly keep their setting.
- Dropped titiler.xarray's `fs` extra (s3fs, gcsfs, Google Cloud, grpc, aiohttp; 65 MB,
  never imported).

- Developer documentation published to GitHub Pages
  (<https://ycgs-lab.github.io/multi-resolution-new-haven/>) by a GitHub Actions workflow
  (`.github/workflows/docs.yml`): pull requests build it (snippet and dead-link checks),
  pushes to `main` deploy it. New page: Build, deploy, test → Documentation site.
- Docs and README brought up to date with 0.8.2: the tiler's version pruning and SnapStart
  settings, lookup cache and cost guard, VIIRS daily LST, live data sources (NAIP, Landsat,
  NISAR, ERA5-Land, Planet), place search, failed-tile retry and the empty-area key,
  animation and accessibility changes; `docs/issues.md` statuses updated.

## 0.8.2 (2026-11-04)

- `tiler_snap_start = false` no longer shows a change (and publishes a new Lambda version)
  on every plan: SnapStart off is again no `snap_start` block, which the AWS provider
  sends as `ApplyOn None` and reads back as no block. 0.8.1's explicit `None` block was
  unnecessary, and its `snap_start` output failed once SnapStart was off.

## 0.8.1 (2026-11-04)

- Tiler Lambda versions: only the live one is kept (`tiler_keep_versions`, default 1;
  was 3). Each SnapStart version's cached snapshot is billed around the clock whether or
  not it is invoked, so an old version cost as much as the live one. Changing the setting
  prunes right away; rolling back now means redeploying an earlier ref.
- SnapStart can be turned off per deployment (`tiler_snap_start`, default on everywhere),
  for a deployment that is rarely used: its first request after a pause then pays a full
  cold start instead of ~$8/month per 2 GB of cache.

## 0.8 (2026-11-04)

- NAIP:
  - the title shows when and where the imagery in view was flown, e.g. "2023, flown
    5 Jul – 11 Jul 2023 (CT)", with one range per state across a state line;
  - "Native resolution" gives its resolution (0.3 m, 0.6 m, 1 m; per state where they
    differ), in the viewer, grid and animation;
  - the Connecticut-only note is gone. The years offered follow the area in view, as
    before: each state is flown on its own cycle.
- Failed tiles:
  - "N tiles failed to load. Click to retry" requests only the failed tiles again, for
    image-service and local COG tiles alike;
  - failed tiles are hatched in red;
  - a failed ERA5 (Zarr) read no longer re-requests itself endlessly.
- Empty areas told apart: inside a scene but no data (clouds, water, fill) shows gray dots
  on white, for products whose date search gives scene footprints (Planetary Computer
  STAC, NASA CMR); "no scene" stays plain gray; failed tiles are hatched. A key under each
  map explains them.
- Animation:
  - no blink between frames: the frame on screen stays underneath until the next has
    loaded;
  - step buttons |◀ ▶|.
- Live tiles are never requested below a product's minimum zoom (NAIP in a 2-column grid
  got HTTP 400).
- Benchmarks of v0.7 against v0.8 live: `docs/benchmarks/2026-11-04.md`.

## 0.7 (2026-11-04)

- Footer with Yale's required links, as on geospatial.yale.edu: Accessibility at Yale (Yale
  Policy 1605), Privacy Policy and the copyright notice. A Keyboard shortcuts dialog opens
  from the footer too.
- Accessibility (WCAG 2.1 AA; audit and fixes in `docs/website/accessibility.md`):
  - **Keyboard:**
    - the maps have a visible focus ring;
    - Space and the arrow keys no longer hijack buttons;
    - the grid can be rearranged with Earlier / Later buttons;
    - the tabs and compare mode follow the ARIA keyboard patterns;
    - popups close when focus leaves them, and focus never drops to the page;
    - there is a skip link;
    - the single-key shortcuts act only on the map or panel.
  - **Screen readers:**
    - every icon button, map, slider, picker and grid slot has a name;
    - place search is an announced combobox;
    - map notices, tile failures and animation loading are announced.
  - **Small screens and zoom:** the header and the controls reflow at 320 px wide (or
    400% zoom); font sizes follow the browser's text size.
  - **Visual:**
    - muted text and control borders meet contrast (4.5:1 and 3:1);
    - no text is below 12 px, and icon buttons are at least 24 px;
    - ICESat-2 photon classes can be shown one by one.
  - **Motion:** the animation runs at up to 3 frames/s, and `prefers-reduced-motion` turns
    off map inertia and smooth scrolling.

## 0.6 (2026-10-30)

- Website renamed **Bowerbird**, with a bowerbird-and-bower icon in the header and as the
  favicon.
- Place search in the header: debounced autocomplete through a new place search API
  (`terraform/places`: Amazon Location Places v2 behind a Lambda and a throttled HTTP API,
  wired into `terraform/complete` and covered by the cost guard), plus starred places
  (Greater New Haven, Donnelly, Idaho). The selected place is kept in the URL, marked on
  the maps, and the reset buttons return to it.
- Location-specific tools menu, keyed to the selected place; ICESat-2 photon profiles moved
  there from its tab.
- Dataset picker: Street maps first; the Connecticut datasets and the pre-built Greater New
  Haven layers (labeled as such) under Location-specific at the bottom; datasets with no
  data in view are dimmed but selectable.
- Compare: swap A and B. Landmark labels and the Labels toggle removed; the scale bar is
  always shown.
- Viewer and Animation carry the dataset, date and view (center and zoom) across when
  switching tabs.
- Fixes: Planetary Computer mosaics (Landsat, NAIP) after its register response changed;
  colorbar outline around the extension arrows; latitude axis sized to fit its longest
  label. Example dates removed; Landsat max cloud cover defaults to 20%.

## 0.5.1 (2026-10-21)

- Tiler module: the prune scheduler's IAM role name fits AWS's 64-character limit for
  longer deployment names (`<name>-sched-<region>`; it failed for
  `multi-resolution-new-haven-prod`).
- `just deploy` reads the current Prod state (`ycgs/newhaven-satellite-viewer`), whose
  deploy commands leave the OpenTofu-managed `env.json` alone.

## 0.5 (2026-10-19)

- Tiler lookup cache (DynamoDB, per region): CMR granule searches once per zoom-8 parent
  tile, GOES hour listings and settled `/times` windows are stored and shared across
  execution environments; a weekly prune job revalidates them. `just prefill-lookups`
  fills it with New Haven's CMR searches ahead of time.
- Tiler caching and cost: settled fixed-time tiles kept a year in CloudFront, Origin Shield
  in front of each regional tiler, reserved concurrency by default, and a cost guard
  (CloudFront alarms, kill switch, budget backstop).
- Tiler: CORS headers on preset error responses.
- Website and catalog: "More info" and "Data access" links for every dataset, next to the
  time under the title.
- Docs: lookup cache page (measured CMR latency, benefit, cost, storage options) and
  evaluations of a rendered-tile cache and a hybrid Icechunk store; `.node-version` and a
  docs rendering fix.

## 0.4 (2026-10-16)

- `terraform/complete`: the website and the tiler deployed together, wired to each other.
- Website: an example timestep per dataset (Example button); animation loads can be
  cancelled, with an estimate of the frame cache needed; ICESat-2 map basemap drop-down.
- VIIRS daily 1 km LST (VNP21A1D v002): tiler preset `viirs-lst-daily` and a live layer on
  the website (the 750 m swath stays pre-built).
- `just is2` rebuilds the ICESat-2 data.

## 0.3 (2026-10-16)

- Tiler module (`terraform/tiler`) deployed and tested end to end in AWS (36/36 smoke
  checks): waits for active Lambda versions; S3 credentials endpoint.

## 0.2 (2026-10-16)

- Website: COGs read and drawn with deck.gl-raster, overviews picked to the screen's
  resolution; benchmark and performance write-up.
- Website: time selection, live data sources, credentials, cloud-only datasets,
  comparison through time, animation and ICESat-2 tabs; coverage across the contiguous US.
- ERA5-Land read from ECMWF's ARCO Zarr store instead of CDS jobs and GRIB.
- Tiler app (titiler with dataset presets, titiler-cmr) and its OpenTofu module, with docs.
- VitePress documentation site for the whole codebase.
- AWS test scripts (website module, requester-pays Landsat, tiler); local serving with Caddy.
- Fixes: colormap COG layers drawn black, hillshades lit from the southeast.

## 0.1 (2026-10-06)

- Figure pipeline for Greater New Haven: shared view grids and rendering, landmarks, and
  datasets from 3DEP, Landsat 8, ERA5-Land, PRISM, SMAP L4, CHIRPS, Planet, NAIP, CT ECO
  orthoimagery, lidar and impervious surface, ASTER GDEM, ICESat-2, VIIRS LST and Black
  Marble, GOES-19 LST and NISAR GCOV.
- deck.gl web viewer rendered from COGs and image services, with street maps, styled after
  geospatial.yale.edu.
- Terraform for the AWS website infrastructure; `just download`, `build` and `deploy`.
