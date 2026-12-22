# UI test

`scripts/website/ui-test/ui-test.mjs` clicks through the website in headless
Chromium (Playwright), as a manual test pass of a deployment would: the
default page, time steps, the cloud cover filter, panning and zooming, the
place marker and search, every dataset at a few places, the comparison modes
and the animation. After each action it waits for the map to settle and
checks what it shows.

## Running it

```sh
cd scripts/website/ui-test && npm ci
node ui-test.mjs                                   # the dev stack
node ui-test.mjs --site https://<site>/            # another deployment
# a local website/ (just serve) with the dev stack's services:
node ui-test.mjs --site 'http://localhost:8000/?service.api=https://<tile API>&service.places=https://<places API>'
```

| Option | |
|---|---|
| `--site <url>` | the deployment (default: the dev stack) |
| `--out <dir>` | where `report.md`, `results.json` and `shots/` go (default `ui-test-<time>/`) |
| `--jobs <n>` | sections run at a time, each in its own browser context (default 3) |
| `--only <regexp>` | sections to run, e.g. `--only '^(home\|cloud)$'` or `--only '^niagara:landsat'` |
| `--seed <n>` | picks the random places (printed; reuse it to repeat a run) |
| `--all-products` | every product, not only each dataset's first |
| `--headed` | show the browser |

A full run takes 11-18 minutes (3 at a time, about 340 steps). It exits with
status 1 if any step failed. The test's Chromium resolves `localhost` to
127.0.0.1, so a local site on `localhost:8000` (an origin the Places API
allows) works even when another server holds `[::1]:8000`.

## Sections

| Section | What it does |
|---|---|
| `home` | the default page: Landsat true color over New Haven; ◀ previous timestep four times |
| `old-links` | links from v0.8.2 naming removed images (viewer A and B, grid, animation) or the ICESat-2 tab: a dialog lists them and each of their slots shows Landsat true color |
| `edge` | a 1920 px wide window, max cloud cover 100%, New Haven and zoomed out once and twice: every Landsat date listed since 1 Jun 2026 must have scenes in the view's middle 90% (the site's rule, `insetBox` in `time.js`); under 5% of the whole view is a warning, from the scenes' footprints |
| `cloud` | 18 Sep 2026, then max cloud cover 10%: the "not available" message must name the cloud cover; 1 Aug 2026 at 55% draws |
| `pan` | from 1 Aug 2026 (55%), six drags to the northeast, then three zoom-outs, each settled and checked |
| `place` | the place marker as a box, hidden and a dot (deck.gl layers, the button state, `pd=` in the URL); then pan, zoom and ⌖ Go to place |
| `ct:<product>` | each Connecticut product at New Haven: pan, zoom out and in, back to the place, time steps |
| `search:<where>` | the place search: "Niagara Falls" (picking Niagara Falls, NY), and a random city in the contiguous US, in Alaska or Hawaii, and abroad; the map must center on it |
| `niagara:<dataset>` | every dataset at Niagara Falls: pan, zoom out and in, back to the place, Latest then ◀ three times; compare with OpenStreetMap (swipe, the divider by keyboard, spy, opacity); the animation of the latest five timesteps (hourly: the latest day every 6 hours): Load imagery, frame by frame forward and back, the time slider, play at each speed, loop on and off |
| `conus:`, `akhi:`, `abroad:<dataset>` | every dataset at the random places: pan, zoom, back to the place, time steps. A dataset whose coverage misses the place (NAIP, 3DEP, GOES, CHIRPS, Connecticut) must say so |

The random places change each run, so tiles and date searches are not all
cached from earlier runs.

## Checks

After each action the test waits until the map is idle for 0.7 s (no dates
being listed, no tile requests pending, every deck.gl layer loaded, no
redraw queued; at most 90 s, else a warning naming what was still busy).
Then a screenshot of the map gives the share of pixels that are not the
gray no-data background. A step is:

- **FAIL**: tiles failed to load, an error message, a missing expected
  message (outside a dataset's coverage, the cloud cover), imagery expected
  but not drawn, a control that did not do what it should (the divider, a
  frame step, play / pause, loop), the map not back at the place, or a page
  error.
- **WARN**: a blank or almost empty map (under 3% drawn) with no message, a
  map that never settled, or play advancing at the wrong speed.
- **PASS**: drawn, or a message saying why not (outside the coverage, no
  imagery on that date, zoom in, needs an API key).

Screenshots of the comparisons (swipe, spy, opacity) and of each failure are
in `shots/`: whether OpenStreetMap's features line up with the imagery is
for a person to see.

The `edge` section found Landsat dates listed where only a corner of a scene
reached the view. The search now covers the middle 90% of the view (Docs →
Website → Time), which drops scenes that stay within the outer 5%; scenes
whose tilted edge reaches past it near the top or bottom of the map can still
cover only 1.5-4% of the view, and the section still flags those. The
`niagara:goes-lst` and `niagara:era5-land` animations found the controls
re-wrapping every frame after Load imagery (the button's two labels now take
the same width).
