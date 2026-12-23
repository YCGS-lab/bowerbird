# One API for every map

Bowerbird draws every map from one URL scheme on the tiler's CloudFront
domain, the **OGC API dispatcher**:

```
GET /xyz/{collection}/{z}/{x}/{y}[.png][?datetime=…][&pixel_selection=…][&max_cloud_cover=…][&api_key=…]
GET /collections/{collection}/map?bbox=…    # one image of an area: PNG, JPEG, WebP, GeoTIFF
GET /collections                       # every map, its zoom range, tile size, deployment, providers
GET /collections/{collection}/times    # time steps of a product this tiler renders (ERA5-Land)
```

Opening the API's URL in a browser shows its documentation (`/docs`,
[Scalar](https://scalar.com) over the OpenAPI 3.1 description at
`/openapi.json`); see [Documentation](#documentation) below.

Whoever renders the tile, the browser gets an image: rendered by this
tiler's presets, fetched from an outside service (Planetary Computer, Esri
ImageServers, NASA GIBS) and cached, read from pre-generated PMTiles, or a
redirect to a basemap. Before this, the browser read raw values from six
kinds of sources (COGs, ArcGIS float tiles, NPY from Planetary Computer,
titiler-cmr and this tiler, ARCO Zarr) and colored them itself; what that
removed from the website is in [One API: the website](/website/single-api).

The design comes from the
[ycgs-tiler](https://github.com/ycgs-lab/ycgs-tiler) benchmarks (branch
`experiments`, `docs/results.md`), which compared Bowerbird's own paths,
the dispatcher (direct and behind CloudFront), static PMTiles and a hybrid
of the two. Their recommendation, followed here: one API as the contract
for every front-end, deployed per region next to the data, with CloudFront
in front and outside providers proxied (so every tile is cacheable), the
hybrid PMTiles store behind it, and zip packages with a router Lambda for
start-up without SnapStart.

```mermaid
flowchart LR
  B(("browser")) --> CF["CloudFront<br/>/xyz/{dataset}-* → its region"]
  CF --> AG["API Gateway"] --> R["router Lambda<br/>(router.zip)"]
  R -->|metadata, redirects| B
  R -->|proxy| EXT["Planetary Computer<br/>Esri · GIBS"]
  R -->|range reads| PM[("PMTiles<br/>bucket")]
  R -->|Invoke| T["tiler Lambda<br/>(tiler.zip)"]
  T --> DATA[("NASA · NOAA<br/>CHIRPS · ECMWF")]
```

## The API <Badge type="tip" text="standard" />

Code: `tiler/src/ycgs_titiler/ogc/` (the `ogc` feature of the tiler app)
and `ycgs_titiler/router_handler.py`; the products in
`ogc/products.yaml`, one collection per Bowerbird map. It is the
dispatcher of ycgs-tiler (`tiler/src/ycgs_titiler/ogc/`), extended for
Bowerbird:

| Query parameter | Meaning |
|---|---|
| `datetime` | A time step (`2024-08-27`, `2026-07`, `2026-07-20T14:00:00Z`) or a window `start/end` (end exclusive); default: the product's representative time |
| `pixel_selection` | `first`, `median` or `mean`: how a window's scenes are combined (Landsat on Planetary Computer, NISAR in this tiler) |
| `max_cloud_cover` | Landsat's scene filter (percent; default 20) |
| `api_key` | The user's Planet key; Planet tiles are always redirected, so the key only goes to Planet |
| `provider` | Another of the product's providers (e.g. `gibs` for SMAP); default the first |
| `upstream` | `redirect` or `proxy` for outside providers; default `proxy` (`tiler_upstream_mode`); basemaps and Planet always redirect |

Responses: an image (`x-ycgs-provider` says who made it: `tiler`, `pc`,
`esri`, `gibs`, `pmtiles`, `xyz`), `204` outside a product's coverage, a
`302` for basemaps and Planet, `421` if a tiler-rendered product reaches
the wrong region, `4xx`/`5xx` JSON errors otherwise.

- **Year variants.** Connecticut orthoimagery (1934-2023) and lidar
  (2016, 2023) have one ImageServer per survey: `variants` in
  `products.yaml` pick it from the requested year.
- **Regions.** Each product names its deployment; CloudFront sends
  `/collections/{dataset}-*` and `/xyz/{dataset}-*` there (`nisar-`,
  `smap-`, `viirs-` to nasa, `era5-` to ecmwf; the rest, including every
  outside provider, to noaa). The plan checks that product ids start with
  their dataset and that a prefix maps to one deployment.
- **Times.** Time lists stay where they were for most products (STAC,
  CMR, Planet, fixed lists); ERA5-Land's, which the browser read from the
  Zarr store, comes from `/collections/era5-t2m/times` (the preset's
  `/datasets/era5-land-t2m/times`).

### Formats <Badge type="warning" text="decision" />

The format asked for is the format sent, from every provider: an extension
or `f` (`png`, `jpg`, `webp`, `tif`, `cog`, or a media type), else the
`Accept` header, else the default: PNG for maps, and for tiles whatever
their provider made. The website uses the last (`/xyz/…/{y}` without an
extension), which is mostly WebP from PMTiles and is never re-encoded.
`f` a collection cannot give is a 400; an `Accept` with no image format is
a 406. Basemaps and Planet are redirects, so they come only as they are
(their `/xyz/….png` addresses keep working whatever the format).

The router converts with Pillow (`ogc/imaging.py`), and only when it has
to. A provider that can send the final image is asked for that format, and
its bytes are passed on. Otherwise it is asked for lossless PNG, converted
once. JPEG has no transparency and ArcGIS fills gaps with black, so ArcGIS
is asked for `jpgpng`: a JPEG when the image has no gaps, which is passed
on, else a PNG to flatten onto the background.

The cache key has no `Accept`, so CloudFront's viewer-request function
turns one that names an image format into `f=…` before the cache, on `/map`
and OGC tiles only. A test runs that function against the router's rules.

**GeoTIFF** (`f=tif`): 8-bit RGBA, pixel-interleaved, deflate, strips and no
overviews, with the CRS and position tags. Image viewers open it like any
TIFF. **Cloud-optimized GeoTIFF**, by OGC 21-026, on request:

```bash
curl "$API/collections/ct-ortho-truecolor/map?bbox=-72.95,41.28,-72.9,41.32&width=1000&f=cog" -o map.tif
# the same by media type
curl -H "Accept: image/tiff; application=geotiff; profile=cloud-optimized" "$API/…"
# or with the profile's URI
curl -H "Accept: image/tiff; application=geotiff" \
     -H "Accept-Profile: <http://www.opengis.net/def/profile/geotiff/cloud-optimized>" "$API/…"
```

It has 512-pixel tiles and overviews down to one tile, and answers with
`Content-Type: image/tiff; application=geotiff; profile=cloud-optimized`,
`Content-Profile` and a `rel="profile"` link. Both kinds take the layout
parameters of the OGC API - Coverages draft: `tiling`, `tile-width`,
`tile-height`, `overview-count`, `compression`, `predictor`, `interleave`.

::: warning Size limit
Lambda sends at most 6 MB, about 4.6 MB of image. Aerial imagery as PNG or
GeoTIFF can pass that well below 2048 x 2048 pixels, and overviews add up to
a third. The answer is then a `413` that suggests a smaller size or JPEG,
never a silently degraded image.
:::

### OGC conformance <Badge type="tip" text="standard" />

`/conformance` lists a class only if `tests/test_ogc_maps.py` checks its
requirements:

| Standard | Classes |
|---|---|
| Common 1 and 2 (1.0) | core, landing page, JSON; collections, JSON |
| Maps 1 (1.0) | core, collection map, tilesets, background, scaling, display resolution, spatial subsetting, datetime, CRS, PNG, JPEG, TIFF, CORS, API operations |
| Tiles 1 (1.0) | core, tileset, tilesets list, geodata tilesets, PNG, JPEG |

`/xyz` is a common convention, not an OGC standard.

- **Maps** default to longitude / latitude (CRS84); `crs` can be
  `EPSG:4326` (latitude first in `bbox` and `Content-Bbox`) or `EPSG:3857`,
  and for US aerial imagery and elevation also [NAD83](#datums).
  `Content-Crs`, `Content-Bbox` and `Content-Datetime` say what the image
  shows. A missing width or height follows the area's shape on the ground.
  An area without data is a blank image. Without an area: the whole
  collection or, if its data are too detailed, a view around New Haven.
- **Maps of Landsat and NAIP** are joined from up to 25 tiles, because
  Planetary Computer has no maps. The router asks for them through our own
  CloudFront `/xyz` URLs, 6 at a time. A map with a failed tile fails, with
  no holes; the tiles that worked are cached, so asking again only fetches
  the rest. NAIP maps in a UTM zone are [original pixels](#datums) instead.
- **Tiles** have 512 pixels, so their tile matrix set is our own,
  `WebMercatorQuad512` (`/tileMatrixSets/WebMercatorQuad512`): the rows and
  columns of `WebMercatorQuad` with twice the pixels. Declaring the
  registered 256-pixel set made GDAL fail and other clients misplace tiles.
  Basemaps and Planet have 256 pixels and stay on `WebMercatorQuad`.
- **Known exception.** Map tiles take `bgcolor`, `width` and the other image
  parameters, as the Maps *tilesets* class requires, except those of
  basemaps and Planet: they are redirects, and answer 400.
- **Unknown parameters** are a 400 on `/map` and OGC tiles (Common requires
  it). `/xyz` ignores them.

### Datums <Badge type="warning" text="decision" />

The US imagery and elevation collections are published in **NAD83**, which
in Connecticut is about 1.2 m from today's WGS 84. ArcGIS servers convert
between the two. GDAL, QGIS and the Planetary Computer treat them as the
same by default. So by default, in Web Mercator or longitude / latitude:

| Collections | Positions | Against the original files, opened in GDAL or QGIS |
|---|---|---|
| `ct-ortho-*`, `ct-lidar-*` | converted to WGS 84 by the server | about 1 m north (measured: 0.83 to 0.97 m north, 0.15 m west to 0.02 m east) |
| `3dep-*` | converted to WGS 84 by the server | New Haven: 0.97 m north, 0.09 m west. Varies: Seattle 1.12 m south, 0.62 m east |
| `naip-*` | NAD83, labeled WGS 84 | none; so about 1 m south of the collections above |
| all others | WGS 84 | none found (pixels of 10 m to 25 km) |

The defaults stay as they are: the converted layers are the ones closest to
true WGS 84 (about 0.4 m). No constant offset would align the others, since
the shift depends on the place. To overlay the original files exactly, ask
for a **map in NAD83**, which makes the server leave the datum alone:

| `crs`, `bbox-crs` | Collections | Result |
|---|---|---|
| `EPSG:6434`, Connecticut state plane (US survey feet) | `ct-ortho-*`, `ct-lidar-*` | the originals' own CRS; on their grid, the 2012, 2019 and 2023 orthos are the original pixels (2019: its 16-bit values as the server's 8-bit ones). 2016 is in place, but resampled |
| `EPSG:6318`, NAD83(2011) latitude / longitude | those, `3dep-*`, `naip-*` | in place, resampled |
| `EPSG:26910` to `EPSG:26919`, NAD83 / UTM zones 10 to 19 | `naip-*` | the original pixels, on the originals' grid |

For original pixels, `bbox` must lie on the file's grid, and `width` and
`height` must be its number of pixels. This is a 900 x 900 pixel piece of the
2023 orthoimagery (0.25 ft pixels):

```bash
curl -o ortho.tif "$API/collections/ct-ortho-truecolor/map?datetime=2023&f=tif\
&crs=EPSG:6434&bbox-crs=EPSG:6434&bbox=954275,676575,954500,676800&width=900&height=900"
```

- **`bbox` in another datum** is used as it is, without a shift. That moves
  the area asked for by up to 2 m, never the image in it: `Content-Bbox` and
  the GeoTIFF's position are in the image's own CRS.
- **Opening the GeoTIFFs.** In QGIS and GDAL, an `EPSG:6434` file overlays
  Connecticut's own files, and NAIP. Next to a default (WGS 84) map of the
  same place it is about 1 m off, because they don't apply the datum shift.
- **NAIP zones.** Only images stored in the zone asked for are shown, since
  reprojecting the others would change their pixels. Connecticut is split
  between zones 18 and 19 at 72° W. An area with images only in other zones
  is a `404` that names them; one with more than 9 images is a `400`.
- **Tiles** are Web Mercator only.
- The router has no PROJ, so `ogc/projections.py` has the two projections'
  formulas; `tests/test_projections.py` checks them against PROJ (< 0.1 mm).

### GDAL and QGIS <Badge type="tip" text="standard" />

GDAL's OGCAPI driver opens a collection by its tiles (the default) or its
map:

```bash
gdalinfo "OGCAPI:$API/"                                   # every collection (the slash matters)
gdal_translate -projwin -8121000 5063000 -8115000 5057000 -outsize 1024 0 \
  "OGCAPI:$API/collections/landsat-truecolor" newhaven.tif
gdal_translate -oo API=MAP -projwin -72.95 41.32 -72.9 41.28 -outsize 1024 0 \
  "OGCAPI:$API/collections/landsat-truecolor" newhaven-lonlat.tif
```

In QGIS, add the same `OGCAPI:…` name as a raster layer, or an XYZ layer
with `$API/xyz/{collection}/{z}/{x}/{y}.png` (tile resolution: high). The
driver compares link relations as text and only knows `http://…`, while
Maps 1.0 specifies `https://…`, so every relation is given both ways.
`pytest -m gdal` runs the real driver against the API; with
`YCGS_LIVE_API=https://… pytest -m "gdal and live"`, against a deployment.

### Documentation <Badge type="tip" text="standard" />

The public API is described in **OpenAPI 3.1** (`ogc/openapi.py`, served
at `/openapi.json`), written by hand for what a map client uses (tiles,
maps, collections, time steps); titiler's own, much larger description of
its internal routes stays at `/api` (`/api.html`). The collection list,
zooms and time steps come from `products.yaml`, so they cannot drift; a
test validates the document. `/docs` renders it with Scalar (pinned in
`SCALAR_VERSION`, loaded from jsDelivr): try-it requests with tile
previews and code samples. The landing page (`/`, OGC API - Common) links
both as `service-desc` and `service-doc`; CloudFront's viewer-request
function answers a browser's `GET /` (`Accept: text/html`) with a redirect
to `/docs` before the cache, so scripts still get the JSON landing page.
Swagger UI or ReDoc would render the same document if Scalar ever has to
go.

### Rendering differences <Badge type="warning" text="decision" />

Outside providers render their own tiles (the user's choice for this
change), so some maps look different from Bowerbird's in-browser coloring:

| Product | Now | Before |
|---|---|---|
| 3DEP and Connecticut lidar elevation | Esri's `ShadedRelief` with its "Elevation #1" ramp (no color key) | `terrain_land` 0-160 m with a 0.5 hillshade blend |
| 3DEP and Connecticut lidar hillshade | Esri's `Hillshade` | the browser's hillshade (same azimuth and altitude) |
| Landsat | Planetary Computer's rendering with the same stretches; gamma applied after the stretch, so midtones differ slightly | the browser's stretch and gamma |
| GOES-19 LST | the tiler preset, without Bowerbird's `DQF > 1` mask | masked |
| NISAR HH, HV | `greys_r` (the same ramp as matplotlib's `gray`) | `gray` |

SMAP and VIIRS LST are rendered by this tiler by default (GIBS stays
available as `provider=gibs`): GIBS's SMAP is daily rather than 3-hourly,
and its palettes would not match Bowerbird's keys.

## Router Lambda

With `tiler_router` (default on in `terraform/complete`), API Gateway calls
a small router Lambda per region (`router.zip`: FastAPI, httpx, Mangum,
Pillow, PyYAML, obstore, pmtiles; no GDAL, xarray or numpy; 33 MB unzipped).
It answers what needs no rendering itself: the metadata, outside providers
(proxied or redirected), PMTiles, and converting, joining and georeferencing
images. Tiler-rendered tiles, `/datasets/…`, `/cmr/…` and
`/collections/{id}/times` are a direct Lambda Invoke of the tiler's `live`
alias. Only rendering pays for the tiler's cold start; a rendered tile pays
both cold starts in a row plus the Invoke hop.

The router checks CloudFront's `X-Origin-Verify` secret and answers CORS
like the tiler (`edge.py` is shared), and passes the secret on, so the
tiler checks it again. It is guarded by the cost guard like the tiler
(reserved concurrency, kill switch).

## Public access <Badge type="warning" text="decision" />

The API is public: `tiler_cors_origins` defaults to `["*"]`, so any site
(and any script) may draw its maps, and CloudFront's cache key no longer
includes `Origin` (one cached copy of a tile for everyone). What stays:

- **CloudFront only.** The `X-Origin-Verify` secret is not a CORS check:
  it keeps callers from reaching API Gateway directly, around CloudFront's
  cache and the cost guard.
- **Cost bounds.** Request limits (below) keep each request to about what
  the website asks for; reserved concurrency per regional tiler, API
  Gateway throttling and the cost guard (budget alarm, kill switch) cap
  what anonymous use can cost; CloudFront serves repeated tiles without
  the Lambdas.
- **The place search** stays restricted to the website's origin (it is
  billed per request by Amazon Location).

`tiler_cors_origins = null` restores the old behavior (the website's
origin and `extra_cors_origins` only).

### Request limits <Badge type="warning" text="decision" />

A public API takes requests no website would send, some of them far more
costly than a tile: a median over years of scenes, a tile at a low zoom
that covers hundreds of granules, a whole-world map, or nonsense indices
CloudFront can never answer from cache. Each request is kept to about what
the website itself asks for, on the OGC API (`/xyz`, `/collections`) and
on the tiler's own endpoints (`/datasets`, `/cmr`, `/xarray`, `/cog`),
which stay public. Answers are `400` (with `no-store`), `413` for a map with too many
pixels or bytes, or `404` (cached a
day, as an empty tile) for a rendered product's tile outside its zooms.

| Limit | Default | Why |
|---|---|---|
| Tile zoom | 0-24; x, y within the zoom's grid | Huge zooms cost CPU (2^z) and never repeat |
| Zooms of a rendered product | one below its min zoom to two above its max | Each zoom down reads four times the granules; above the max there is no new information (the website over-zooms in the browser) |
| Image size | 2048 px a side (tile size x scale, maps, bbox, preview) | Larger images exceed Lambda's 6 MB response anyway |
| Map resolution (rendered products) | no coarser than its tiles a zoom below min zoom | A render's cost follows the area read, not the pixels returned |
| `datetime` interval | start before end; at most 366 days, or the product's window (Landsat 366, NISAR 90) | Window medians and means read every scene in the interval |
| Intervals on other products | `/xyz`: only exactly one time step. Maps and OGC tiles: any, answered with one step in it (`Content-Datetime`) | They show one step at a time |
| Joined maps (Landsat, NAIP) | 25 tiles | Each uncached tile is a request to the provider |
| NAIP maps in a UTM zone | 9 original images (each about 6 x 7 km) | Each image is a request to the provider |
| Image bytes | 4.65 MB (`YCGS_MAX_RESPONSE_BYTES`) | Lambda's 6 MB response, base64 |
| Dates | 1900-01-01 to a step (raw endpoints: a year) after now | Nothing exists outside; junk dates are uncacheable misses |
| `items_limit` | 100 granules (titiler-cmr's default) | Each granule is a read per tile |
| `exitwhenfull=false`, `skipcovered=false` | only with a `datetime` | Without one, CMR's whole archive over the tile is read |

The defaults are in `tiler/src/ycgs_titiler/limits.py` and can be changed
per stack without code changes: `tiler_limits` in `terraform/complete`
(e.g. `{ max_window_days = "180", max_pixels = "1024" }`) becomes
`YCGS_LIMIT_<NAME>` in every Lambda. Per product, the window is
`window.max_days` in `products.yaml` (and `max_window_days` of the preset
in `datasets.yaml`; `scripts/website/build_catalog.py` checks the
website's windows match), and the zooms are the product's `min_zoom` and
`max_zoom`. A test (`tiler/tests/test_limits.py`) checks that whatever the
dispatcher hands the tiler passes the tiler's own limits.

### Adding authentication later <Badge type="info" text="not implemented" />

If the API should only serve signed-in users, check a JWT **at
CloudFront, before the cache**, not in API Gateway or the Lambdas: a
check behind CloudFront never sees cache hits, and passing
`Authorization` to the origin would put it in the cache key (one cache per
user).

1. **Identity provider.** A Cognito user pool (federated with Yale's
   SAML/OIDC login if wanted) or any OIDC provider; the website signs in
   with the authorization-code flow and PKCE (e.g. `oidc-client-ts`) and
   keeps the access token.
2. **Website.** Send `Authorization: Bearer <token>` on API requests:
   MapLibre's `transformRequest` for tiles, the same header on `fetch` of
   `/collections`. Redirect responses (basemaps, Planet) need nothing: the
   browser follows them to the outside service without the header.
3. **CloudFront.** A viewer-request Lambda@Edge on the API's behaviors
   (Node.js, `aws-jwt-verify`, the pool's JWKS cached in the function)
   verifies signature, issuer, audience and expiry, answers `401`
   otherwise, and removes `Authorization` before the cache lookup, so
   every signed-in user shares one cache. `OPTIONS` (CORS preflight, which
   the `Authorization` header makes necessary) passes without a token;
   `Access-Control-Allow-Headers` must list `Authorization`. CORS can stay
   `*` (a bearer token is not a browser credential). CloudFront Functions
   are cheaper per request but cannot verify RS256 signatures; they would
   do only for HS256 tokens from a token service of our own, with the key
   in a CloudFront KeyValueStore.
4. **Terraform.** The function in us-east-1 (Lambda@Edge's region), its
   association on the tiler distribution's `/xyz/*`, `/collections*` and
   `/datasets/*` behaviors, and the pool's issuer and client id as
   variables; `/` and `/healthz` can stay open.

Signed cookies (a small endpoint trading the JWT for CloudFront signed
cookies, checked natively by CloudFront at no per-request cost) are the
alternative at high request rates, but need the site and the API under
one parent domain (third-party cookies) and credentialed CORS, i.e. an
origin list again instead of `*`.

## Hybrid PMTiles

With `tiler_pmtiles`, each region gets a private bucket and an AWS Batch
on Fargate environment (scaled to zero when idle). Archives (512-pixel
WebP or PNG tiles, one per product, place and time step) are built by the
tiler image's `batch` target; `index.json` lists them. The router (or the tiler)
reads the index every 60 s and a tile from an archive with byte ranges
before rendering; a tile missing from the archives falls through to the
providers. Archives are only used for the product's default provider and
options (no `pixel_selection`, the default cloud cover).

Batch jobs run **next to the data** (Landsat and NASA Earthdata products in
us-west-2, ERA5 in eu-central-1, the rest in us-east-1) and write to the
bucket **next to the API that serves the product** (its `deployment`): a
Landsat archive is built in us-west-2 and stored in us-east-1, where the
noaa deployment proxies Planetary Computer for Landsat.

```bash
# in the stack's directory (ycgs-aws-infra), with AWS credentials
just pmtiles sites --dry-run   # the plan: archives, tiles, estimated cost
just pmtiles sites             # one Batch job per product, under a new build prefix
just pmtiles wait
just pmtiles index             # each bucket's index.json -> this build (the API switches within 60 s)
just pmtiles prune             # delete earlier builds (refuses until index.json names this build)
just purge <product>           # for each rebuilt product: CloudFront keeps tiles a year
just pmtiles sample            # (benchmarks) every product's New Haven session sample
```

::: warning Archive keys are never reused
Every `sites`, `sample` or `build` run uploads under a new build prefix
(`s3://<bucket>/b20261222T1500/<product>/<place>-<time>.webp.pmtiles`;
`--build <id>` adds to an existing build), and `index` moves the bucket's
root `index.json` to that build in one write. Never overwrite an archive in
place: warm router and tiler Lambdas cache each archive's header and
directories by key, and would read a rebuilt file's bytes at the old
offsets, serving wrong tiles that CloudFront then keeps for a year. (The
cache is also keyed on the archive's size, from the index, as a second
guard.) The first archives (2026-12-02, at the bucket root) were deleted
for the v0.9.0 round and rebuilt as the first build.
:::

Which tiles are pre-generated is a data decision, in
`scripts/pmtiles/sites.yaml`: Bowerbird's bookmarked places (New Haven
and Donnelly, ID), each with at least a 1400 x 900 pixel view around it at
every zoom. The first build (2026-12-02) had a $5 budget for rendering and
three months of storage:

| Products | Time steps | Zooms | Tiles | Est. build | Est. size |
|---|---|---|---|---|---|
| Connecticut orthoimagery (true color, CIR) | 2023, 2019, 2016 (true color); 2023 (CIR); New Haven only | 12-18 | 105,816 | $1.24 | 4.6 GB |
| Connecticut lidar (3) | 2023, 2016; New Haven only | 12-17 | 30,320 | $0.61 | 3.0 GB |
| NAIP (2) | 2023 and 2025 (New Haven), 2025 (Donnelly) | 11-17 | 29,794 | $0.47 | 2.2 GB |
| 3DEP (2) | static | 10-16 | 4,312 | $0.10 | 0.5 GB |
| NISAR (6) | 2026-07-17 and 2026-10-21 (New Haven), 2026-10-17 (Donnelly) | 9-13 | 1,134 | $0.16 | 0.5 GB |
| Landsat (5) | 2024-08-27 and 2026-08-17 (New Haven), 2026-10-15 (Donnelly) | 7-11 | 825 | $0.01 | 0.04 GB |
| SMAP, CHIRPS, VIIRS LST, GOES, Black Marble, ERA5-Land | representative | all | 341 | $0.02 | 0.01 GB |
| **Total** | | | **172,542** | **$2.61** | **10.9 GB** ($0.25/month) |

That is every product at the time step the website opens on (the latest
survey or clear scene) at both places, the benchmarks' time steps, and
Connecticut's earlier surveys. Left out: orthoimagery z19-20 (four times
the tiles per zoom: ~$10 for 2023 alone), NAIP z18, and time series beyond
a few days, which go stale as the website moves to the newest step.
Estimates are from ycgs-tiler's `docs/pmtiles-results.md`; actual costs in
[Benchmarks: 2026-12-02](/benchmarks/2026-12-02).

## Infrastructure

| Variable (`terraform/complete`) | Default | Meaning |
|---|---|---|
| (always) | | the dispatcher in every deployment (`YCGS_FEATURES` `ogc`, `YCGS_DEPLOYMENT`); `env.json`'s `services.api` is the tiler's URL |
| `tiler_cors_origins` | `["*"]` | public API; `null`: the website's origin and `extra_cors_origins` only |
| `tiler_upstream_mode` | `proxy` | outside providers fetched by the API and cached by CloudFront, or redirected |
| `tiler_router`, `tiler_router_memory` | `true`, 1024 | the router Lambda per region (needs `tiler_packaging = "zip"`) |
| `tiler_pmtiles`, `tiler_pmtiles_batch_max_vcpus` | `false`, 32 | PMTiles buckets and Batch per region; the batch image is pushed to each region's ECR |

`terraform/tiler` takes the same as `ogc`, `upstream_mode`, `router`,
`router_memory`, `pmtiles` and `pmtiles_batch_max_vcpus`; `tofu test`
covers the routes, environment and router (run `single_api`).

## Measurements

The dev deployment (ycgs-aws-infra
`stacks/bowerbird-dev`) against Prod (0.8.2):
[Benchmarks: 2026-12-02](/benchmarks/2026-12-02) (New Haven, mostly
PMTiles) and [Benchmarks: 2026-12-16](/benchmarks/2026-12-16) (random places
outside the PMTiles areas).
