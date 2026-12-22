# Map views

`website/js/mapview.js` holds what the maps share (the Viewer, the Grid and the
Animation all import it): view-state handling, the
selected place's marker, the loading message, the map's accessible name,
and the HTML around a map (axes, scale bar, title, colorbar or legend).

## World view state and deck.gl's MapView <Badge type="warning" text="decision" />

The app's view state is `{target: [x, y], zoom}` in
[world coordinates](./catalog#two-coordinate-systems): `2^zoom` screen pixels
per Web Mercator meter. deck.gl's `MapView` takes `{longitude, latitude,
zoom}`, where zoom 0 shows the whole world in 512 pixels. Both are Web
Mercator, so converting is a shift of the center and a constant offset of
the zoom:

```
pixels per meter = 2^zoom_world = 512 · 2^zoom_map / C   (C = 2π · 6378137 m)
⇒ zoom_map = zoom_world + log2(C / 512) ≈ zoom_world + 16.26
```

::: code-group
<<< @/../website/js/mapview.js#deck-view-state [website/js/mapview.js#deck-view-state]
:::

The Viewer and Grid keep the world view state. They convert it in two
places:
- in `setProps({viewState: toDeckViewState(...)})` when drawing;
- in `onViewStateChange` when the user pans or zooms. deck.gl's proposal is
  converted back with `fromDeckViewState`, clamped, and returned converted
  again, so deck.gl uses the clamped state.

`CONTROLLER` turns off rotation and tilting, which the old orthographic view
did not have and these flat maps do not need. When the reader's system asks
for less motion (`prefers-reduced-motion`), `REDUCED_MOTION` also turns off
the maps' inertia, and the Grid scrolls to a new row without smooth
scrolling.

::: warning Trade-off
The extra conversion is a few lines. In exchange, zoom limits, axes, the
scale bar, swipe and spy positions and the URL format work unchanged. The
alternative was to rewrite them all in longitude/latitude. The deepest zoom
(world zoom 6, ≈ MapView zoom 22.3) is beyond deck.gl's default `maxZoom`
of 20, so the converted state passes `minZoom`/`maxZoom` explicitly.
:::

## Pan and zoom limits <Badge type="warning" text="decision" />

::: code-group
<<< @/../website/js/mapview.js#clamp-view-state [website/js/mapview.js#clamp-view-state]
:::

- The maps open on (and **⤢** / `0` return to) the Greater New Haven
  extent, but pan anywhere: the limits are the Web Mercator world
  (`catalog.limits`), and the map cannot zoom out past slippy-map zoom 3
  (about the contiguous US on a screen). It cannot zoom in past 64 screen
  pixels per meter (`MAX_ZOOM = 6`), about 5 px per 7.6 cm pixel of the
  finest data.
- It cannot pan past the limits' edges. When they are narrower than the map
  on one axis, the map is centered on that axis.

Most live datasets cover the contiguous US or the world. Each product says
where it has data (`coverage`: Connecticut for the CT ECO services, the
contiguous US for NAIP and 3DEP, the stored area for pre-built COGs) and
from which zoom it may be drawn (`min_zoom`, a slippy-map zoom: 12 for the
CT orthoimagery and lidar, 11 for NAIP, 10 for 3DEP, 9 for Planet and NISAR,
7 for Landsat, 5 for ERA5-Land, ...), so huge high-resolution mosaics are
never requested for large areas. Outside its coverage, a map draws nothing
for the product and says why ("Dataset unavailable here"); when the
selected timestep has no data in view, "Timestep not available here". See
[Time, live data and credentials](./time#why-an-image-is-not-drawn).

The zoom test allows half a level: "Zoom in to view this dataset" appears
only below `min_zoom − 0.5` (`slot.js`). Between the two, a live layer's
`TileLayer` gets `minZoom` and, without a coverage box, the world as its
`extent`, so deck.gl loads `min_zoom` tiles there instead of coarser ones
that the service would refuse (NAIP answered HTTP 400 below z11 in a
2-column grid before 0.8). The animation's pre-loading (`prefetchTiles`)
clamps its tile zoom to `min_zoom` the same way.

## Loading state <Badge type="tip" text="standard" />

::: code-group
<<< @/../website/js/mapview.js#loading-state [website/js/mapview.js#loading-state]
:::

Every tile request calls `start()` and `end(error)`. After 250 ms with
requests pending, "Loading…" appears; failures are counted and reported. The
delay avoids a flicker on fast loads. Every product's tile layer reports
through it (street maps included, which are tile API collections like the
rest), and the benchmark uses it to detect when a map has settled.

Failures stay counted until a retry: "N tiles failed to load. Click to
retry" is a button. `retry()` bumps `generation`, which every tile layer
takes as its `getTileData` update trigger, and redraws. deck.gl then reloads
the tiles in view in place: loaded tiles come straight from the tile cache,
failed ones (never cached) are requested again.

Three kinds of empty map area look different:

| | Look | |
|---|---|---|
| Failed to load | red diagonal hatching (screen space) | tiles kept as `FAILED` until a retry |
| No data in scene (clouds, water, fill) | gray dots on white | the footprints of the scenes drawn (STAC, CMR), under each loaded tile |
| No scene | the background gray | everything else, and every empty area of products without footprints |

::: code-group
<<< @/../website/js/tiles.js#empty-area-patterns [website/js/tiles.js#empty-area-patterns]
:::

Both patterns are a few lines of GLSL added to a layer's
`DECKGL_FILTER_COLOR` hook, in screen space (`gl_FragCoord`), so they look
the same at any zoom and tile size. Failed tiles are a `FailedTileLayer`,
and scene footprints a `FootprintLayer`, both in `tiles.js`
([Tile layers](./tiles#the-tile-layer)). The
footprints come from the date search: Planetary Computer STAC items or NASA
CMR granules ([Time](./time#which-timesteps-have-data-in-view)).

The key under the map (`keyHTML`) explains them for products with
footprints.

## The selected place <Badge type="tip" text="standard" />

::: code-group
<<< @/../website/js/mapview.js#place-marker [website/js/mapview.js#place-marker]
<<< @/../website/js/location.js#place-controls [website/js/location.js#place-controls]
:::

The header's place controls, next to the search box, say how every map marks
the selected place: **◉ dot** (the default; a white dot with a Yale-blue ring at
the place's point, or at its box's center for a starred area), **▢ box** (its
bounding box, a Yale-blue outline on a white halo; disabled for a place without
one) or **⊘ nothing**. The choice is kept in the browser (localStorage) and in
the URL (`pd=box` / `pd=hide`). **⌖ Go to place** fits the Viewer, the Grid and
the Animation map back to the place (as `0` and ⤢ do for one map); between 761
and 1199 px wide it shows only ⌖, its accessible name still naming the place.
The Places API returns a point and a box, never an outline, so there is no
polygon to draw. `placeExtent`
turns the place into the extent the maps fit when it is selected and when ⤢ or
`0` is pressed: its box, at least ~800 m across (an address comes as a point
or a tiny box), or the catalog's extent when no place is selected.

The landmark labels of earlier versions (New Haven's, with a Labels toggle)
are gone: the street maps name places better, everywhere. The figures still
draw them (`data/landmarks.json`, `render.py`).

## The map's name <Badge type="tip" text="standard" />

::: code-group
<<< @/../website/js/mapview.js#map-label [website/js/mapview.js#map-label]
:::

deck.gl's canvas is a tab stop: the arrow keys pan it, `+` and `−` zoom.
`labelMap` gives it a role and a name from what it shows, as MapLibre does,
so a screen reader announces the image and its time, the selected place,
and "Arrow keys pan, plus and minus zoom." The Viewer, the
Grid (one name for its shared canvas) and the Animation call it on every
redraw; it only touches the DOM when the name changes.

## Axes, scale bar and keys <Badge type="tip" text="standard" />

::: code-group
<<< @/../website/js/mapview.js#map-chrome [website/js/mapview.js#map-chrome]
:::

Axes and the scale bar are HTML, positioned from the world view state.
Ticks are longitudes and latitudes at a round step (0.00001°, 0.00002°,
0.00005°, ... about 1 m at the finest) chosen to fit the width. The latitude
axis is as wide as its longest label at the deepest zoom ("85.00000°N"),
measured at start-up with the page's font (`fitLatitudeAxis`), so no
browser's font rendering cuts the labels off. The scale bar is a round length (1, 2 or 5 × 10ⁿ)
up to a fifth of the map width. Its ground length uses the Mercator scale
at the map center. `update` returns early when nothing changed, because it
runs on every frame.

::: code-group
<<< @/../website/js/mapview.js#key-html [website/js/mapview.js#key-html]
:::

The colorbar is a CSS gradient of the render spec's 256 colors. It has
under/over boxes for `extend`, and ticks on a linear or log scale; the
legend comes from the product's entries. The source block at the bottom
gives the product's description (`subtitle`: bands, units) and its
credits. Under the title, `titleHTML` puts the selected time and the
product's "More info" and "Data access" links (`links` in the catalog, from
`LINKS` in `scripts/website/build_catalog.py`; they open in a new tab) on
one line, the links in a fixed-width column after the time so they stay
put as the time changes; only a long label (a time window) pushes them
right. Grid slots keep the compact one-line time and subtitle, without
links. Text from the catalog is escaped before it goes into `innerHTML`.

## Changing a colorbar's colors <Badge type="warning" text="decision" />

::: code-group
<<< @/../website/js/colors.js#style [website/js/colors.js#style]
<<< @/../website/js/colors.js#lut [website/js/colors.js#lut]
<<< @/../website/js/colors.js#recolor [website/js/colors.js#recolor]
<<< @/../website/js/colors.js#url [website/js/colors.js#url]
:::

Every image with a colorbar (a `key` with colors) has a **🎨 Colors** button
on its colorbar, in the Viewer, each Grid image and the Animation. It opens an
editor (`colors-ui.js`): the palette (the dataset's own, or one of 13
matplotlib palettes in `palettes.js`, written by `scripts/website/palettes.py`),
the minimum and maximum, reverse, and what happens outside the range (the end
colors, or transparent). The colorbar shows the result, with an arrow at an
end whose values go beyond it.

::: warning Design decision: recolor the tiles in the browser
- **No new requests.** The API renders each tile with the dataset's palette
  over its native range (`key.vmin` to `key.vmax`). The browser maps each
  pixel back to its palette index (the nearest of the 256 colors, memoized per
  color: WebP and PNG tiles are within a couple of RGB units of the palette),
  then through a 256-entry lookup table to the new color. Changing the colors
  redraws the tiles already loaded, from the index image kept per tile, and
  never refetches them (`updateTriggers` on the tile layer's sublayers).
- **Within the native range only.** The range can narrow the native one, not
  widen it: values beyond it were clamped by the server and cannot be told
  apart. (An option to send `rescale` and `colormap` to the API would lift
  this, at the cost of new tiles for every change.)
- **In the URL.** Only what differs from the defaults: `cm=viridis`,
  `cr=20,35`, `crev=1`, `cout=hide`, on the image's selection
  (`a=landsat/lst@2026-08-17;cm=viridis;cr=20,35`). Choosing another
  image resets them.
:::

