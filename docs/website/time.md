# Time, live data and credentials

Most images change over time. The website lets the user pick a timestep for
every image, asks the providers which timesteps have data over the area in
view, draws that timestep's tiles from the [tile API](./tiles), and says
clearly when an image cannot be shown here and why. This page covers the
pieces, from the catalog to the tile URL, and the Animation tab built on
them.

```mermaid
flowchart LR
  Spec["product.time<br/>(web.py time_spec)"] --> Slot["Slot (slot.js)<br/>selection + view"]
  Slot -->|"area in view"| Avail["availability()<br/>(time.js)"]
  Avail -->|"STAC / CMR / Planet /<br/>tile API times /<br/>list / range"| Steps["Steps"]
  Steps --> Slot
  Slot --> TC["TimeControl<br/>(timecontrol.js)"]
  TC -->|"setTime()"| Slot
  Slot -->|"ctx()"| Tiles["productLayers()<br/>(tiles.js)"]
  Tiles -->|"datetime=…"| API["tile API<br/>/xyz/{collection}/…"]
```

## The time spec

Each dataset's `website-layers.py` gives its products a time spec through
`write_spec(..., meta)`; `build_catalog.py` copies the dataset's `meta` into
each product (a product's own keys win), so in the browser every product
has `time`, `requires`, `coverage` and `min_zoom`. It adds what the tile API
needs: the product's `collection`, each filter's query `param`, and for
ERA5-Land a `time.availability` that asks the API (below).

::: code-group
<<< @/../scripts/common/web.py#time-spec [scripts/common/web.py#time-spec]
<<< @/../scripts/common/web.py#requirements [scripts/common/web.py#requirements]
:::

| Dataset | Step | Timesteps from | Widget | Window | Filters | Requires |
|---|---|---|---|---|---|---|
| Landsat 8-9 | day | Planetary Computer STAC | calendar | yes (latest / median / average) | max cloud cover | — |
| NAIP | year | Planetary Computer STAC | drop-down | — | — | — |
| CT orthoimagery | year | fixed list (1934-2023) | drop-down | — | — | — |
| CT lidar | year | fixed list (2016, 2023) | drop-down | — | — | — |
| Planet basemaps | month | Planet Basemaps API | month grid | — | — | Planet key |
| ERA5-Land | hour | the tile API's times (1950 to the latest it lists) | calendar + hour | — | — | — |
| NISAR GCOV | day | CMR | calendar | yes | — | — |
| SMAP L4 | time (3-hourly) | CMR | calendar + time | — | — | — |
| VIIRS LST daily | day | CMR | calendar | — | — | — |
| Black Marble | year | CMR | drop-down | — | — | — |
| GOES LST | hour | every hour since 2025-04-07, to 1 h ago (range) | calendar + hour | — | — | — |
| CHIRPS | day | every day since 2000, to 45 days ago (range) | calendar | — | — | — |
| Street maps, 3DEP | none | — | — | — | — | — |

Every product requires the tile API (`services.api`); see
[Where the website runs](#where-the-website-runs-and-credentials).

Keys are strings that sort in time order: `"2023"`, `"2026-07"`,
`"2026-07-20"`, `"2026-07-20T14:00Z"`.

<<< @/../website/js/time.js#time-keys

## Which timesteps have data in view

`availability(catalog, product, bbox)` lists the timesteps over the middle
90% of the view: 5% comes off each side, so a date whose scenes only touch
the edge of the map is not listed (a sliver of imagery in one corner of an
otherwise empty map looks like a bug). The box is then rounded outward, by at
most 2.5% of the view on each side, so small pans reuse the last answer
(cached). Views larger than 2° use only their central 2° box, so searches
stay fast when zoomed out over a region.

<<< @/../website/js/time.js#search-box
`Steps` is a sorted set with the questions the UI asks (latest, previous /
next with data, days with data in a month, timesteps of a day);
`HourlySteps` answers the same for "every hour" without listing 650 000
hours.

::: code-group
<<< @/../website/js/time.js#availability [availability()]
<<< @/../website/js/time.js#avail-stac [STAC]
<<< @/../website/js/time.js#avail-cmr [CMR]
<<< @/../website/js/time.js#avail-planet [Planet]
<<< @/../website/js/time.js#avail-api [tile API times]
<<< @/../website/js/time.js#avail-list [fixed list]
<<< @/../website/js/time.js#avail-range [range]
<<< @/../website/js/time.js#steps [Steps]
:::

ERA5-Land's timesteps come from the tile API
(`/collections/{collection}/times?start&end` over the last `recent_days`):
every hour from 1950 to the latest hour it lists, so "Latest" follows the
store's own ~5-day latency.

A `range` lists nothing: for products with one file per step at a known
place (GOES scans, CHIRPS days) every step from a start date to now minus
the product's latency is assumed to exist.

STAC items keep their properties (e.g. `eo:cloud_cover`), so the filters
(`applyFilters`) apply in the browser without asking again. Max cloud cover
defaults to 20% (scene-wide; slide it to 100% to keep every image).

STAC and CMR items also keep their **footprints** (outer rings, rounded to
~10 m). `slot.ctx()` carries those of the scenes drawn (the date or window,
after the filters), and the map fills them under each loaded tile with gray
dots on white: inside a scene but no data (clouds masked, fill), told apart
from the background gray of "no scene here" (see
[Map views](/website/map-views#loading-state)).

For **year and month** steps, a STAC search can also report when, where and
at what resolution the items in view were acquired: `avail_stac(...,
region=, gsd=)` names the item properties (NAIP: `naip:state`, `gsd`). The
title then reads "2023, flown 5 Jul 2023 (CT)" (one range per state across a
state line), and "Native resolution" the `gsd` in view ("0.3 m", or per
state). NAIP's years already follow the area in view: each state is flown on
its own 2-3 year cycle.

## One map's selection: Slot

A `Slot` holds one map's product and time selection, the timesteps over its
view, and whether the image can be drawn here at all. Viewer A and B, every
grid slot and the animation each have one.

::: code-group
<<< @/../website/js/slot.js#selection [selection and URL]
<<< @/../website/js/slot.js#slot [Slot]
:::

- **Default: the latest.** A new selection is `auto`: it follows the latest
  timestep with data in view (re-resolved when the view moves), until the
  user picks one; "Latest" switches back to auto. (Hand-picked "Example"
  timesteps for New Haven were dropped in 0.6: they meant nothing elsewhere.
  `@latest` in older links still reads as auto.)
- **Same dataset, same time.** Switching between products of one dataset
  (Landsat true color → urban false color) keeps the date.
- **URL.** `a=landsat/truecolor@2026-06-01..2026-08-31;px=median;cc=30`:
  product, timestep, optional end, and options / filters that differ from
  the defaults.

### Why an image is not drawn

<<< @/../website/js/slot.js#slot-blocker

`status()` adds the time questions: still listing timesteps, no imagery in
view, no imagery on the selected date here ("Timestep not available"). When
a filter is set (Max cloud cover), the message says whether it is the reason:
"Timestep not available at the current cloud cover: the imagery for 18 Sep
2026 in view is above 10% cloud cover. Raise Max cloud cover to show it."
or "… no imagery for 18 Sep 2026 in view, at any cloud cover." The
maps draw nothing for the slot and show the reason in the middle of the map,
with an "Enter API key" button for locked datasets:

<<< @/../website/js/mapview.js#map-notice

## The time control

<<< @/../website/js/timecontrol.js#tc-build

- **Drop-down** for a few isolated timesteps (survey years, ≤ 40 timesteps
  in view), newest first, with the dataset's labels ("1934: Fairchild Aerial
  Surveys, black and white").
- **Calendar** for many: days with imagery in view are highlighted, the rest
  grayed out; ⏮ / ⏭ jump to the previous / next month with data; months for
  monthly datasets; a time-of-day drop-down when a day has several
  timesteps (hourly, 3-hourly).
- **◀ ▶** step to the previous / next timestep with data in view (also `,` /
  `.` for image A).
- **Advanced** (datasets with a window): an end date (any day up to the
  dataset's limit) and how the images in between are combined: latest,
  median or average pixel. The images are mosaicked by the tiler.
- **Filters** inline, e.g. max cloud cover.
- Hidden while the image cannot be shown at all (any `blocker()`: locked,
  cloud only, outside its coverage, or zoomed out below its `min_zoom`).

<<< @/../website/js/timecontrol.js#calendar

### UTC or local time <Badge type="warning" text="decision" />

::: code-group
<<< @/../website/js/tz.js#zone [website/js/tz.js#zone]
<<< @/../website/js/tz.js#tz-toggle [website/js/tz.js#tz-toggle]
:::

Images with times of day (GOES LST hourly, ERA5-Land hourly, SMAP L4
3-hourly) have a **UTC / Local** toggle next to their time controls and in
the Animation timeline. Local is the civil time zone at the center of the
image's map: `tz-lookup` (vendored, 72 kB) gives the IANA zone of a
longitude and latitude, and `Intl.DateTimeFormat` the time and the zone's
short name ("14 Dec 2026, 15:00 EST"; outside the US often "GMT+3").

- **Display only.** Keys, the times in the URL and the API's requests stay
  UTC; `keyLabel(key, step, {tz})`, `Steps.label(key, tz)` and
  `Steps.inDay(day, tz)` / `hasDay(day, tz)` take the zone. In local time the
  calendar's days and the time-of-day list are local days, so an evening in
  New Haven is on its own date, not the next UTC day.
- **Global.** One setting for every map (`tz=local` in the URL, and
  localStorage); a link without `tz=` keeps the browser's setting.
- **Civil time, not solar time.** The overpass times in the subtitles
  ("~13:30 local solar time") are solar times, which follow longitude; the
  toggle uses the clock time people read, with its daylight saving.

## From a timestep to tiles

The time context (`slot.ctx()`: timestep, window as ISO times, options,
filters, footprints) goes to `productLayers`, which turns it into the
query of the product's tile URL: `datetime`, `pixel_selection` for a
window, the filters' parameters (`max_cloud_cover`). See
[The tile URL](./tiles#the-tile-url). What the API does with them (a
Planetary Computer mosaic search, a CMR granule, a year's ArcGIS service, a
Zarr read) is the [tiler's](/tiler/) business; the browser no longer knows
which provider serves a product.

## Where the website runs, and credentials

::: code-group
<<< @/../website/js/env.js#load-env [env.json]
<<< @/../website/js/env.js#requirement [requirement()]
<<< @/../website/js/env.js#credentials-store [credentials]
<<< @/../website/js/env.js#credentials-dialog [dialog]
:::

- **The tile API.** `env.json` is `{"services": {"api": "<url>"}}`, written
  by `terraform/complete` with the deployed API's URL. Without it, every
  product is grayed out with a ☁ icon and the reason as a tooltip.
  On a local server (`localhost`, `127.0.0.1`, `[::1]`, `*.localhost`),
  `?service.api=<url>` in the page URL sets it, for testing against a local
  or test deployment, e.g. `?service.api=http://localhost:8100` with
  `tiler/serve-local.sh` ([running the tiler](/tiler/operations#locally)).
  Deployed sites ignore `?service.*`: a link could otherwise send a stored
  Planet key to any host.
- **Credentials.** The 🔑 Credentials button opens a dialog for the Planet
  key. It stays in the browser (sessionStorage, or localStorage with
  "Remember") and is sent to Planet's Basemaps API (the month list) and,
  as `api_key`, with Planet tile requests to the tile API, which passes it
  on to Planet. Planet products are grayed out with a 🔒 icon without it;
  picking one opens the dialog.

## Comparing through time

<<< @/../website/js/viewer.js#compare-through-time

Turning Compare on makes B the same image as A one timestep earlier (like
NASA Worldview's comparison), shown with the swipe divider, opacity or the
spy lens; each of A and B has its own time control, and "A, earlier" resets
B that way. The grid's slots each have a time control too, so one image at
several dates can sit side by side.

## Animation tab

::: code-group
<<< @/../website/js/animation.js#anim-frames [frames]
<<< @/../website/js/animation.js#anim-load [Load imagery]
<<< @/../website/js/animation.js#anim-play [play]
<<< @/../website/js/animation.js#anim-handoff [from / to the viewer]
:::

The image travels with the user between the Viewer and the Animation tab:
switching to Animation takes viewer image A (and its filters) and, unless a
date range has been set, starts the range at A's date (~20 timesteps from
it; hourly: that day and the next) on that frame; switching back gives
viewer A the animation's image at the frame shown. Both ways, the other map
takes the same center and zoom (`matchView`).

Pick an image and a start and end date (by default the latest ~20
timesteps in view; for hourly data the last day, every N hours); the frames
are the timesteps with data in view between them, after the filters (at
most 120). **Load imagery** fetches and renders every frame's tiles for the
area in view into the tile cache (six requests at a time, with a progress
bar), as Worldview does.
The slider jumps between frames; Play steps through them at 0.5-3 frames
per second, looping or not; the |◀ and ▶| buttons step one frame (keys:
space plays / pauses, ← → step). The title shows each frame's label, with
the flight dates and the native resolution for NAIP, as in the Viewer
(`slot.stepLabel(t)`, `slot.nativeLabel(t)`). The last fully
loaded frame stays underneath the current one until it has loaded, so
frames never flash to gray. Both use one layer id prefix (an id is the
prefix, product and frame key): the layer that drew frame A is the same
deck.gl layer, tiles and all, once it is underneath B. With a role in the
id (`anim-cur` / `anim-prev`) deck.gl replaced it by a new, empty layer,
and the map blinked. Frames still in the list keep their place when the
frames are recomputed (every pan). Panning after loading still works (new tiles
load live); the button then offers to reload for the new view. **Cancel**
stops a slow load (requests in flight are aborted; tiles already loaded stay
cached). Under the frame count, the number of tiles the frames need (kept
in memory as compressed images), with a warning when that is more than the
tile cache holds (1500 tiles).
