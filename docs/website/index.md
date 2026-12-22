# Map viewer

`website/` is a static site, named **Bowerbird** in its header and page
title: `index.html`, a stylesheet, thirteen ES modules in `js/`, and one
vendored bundle, `vendor/deck-gl.js` (deck.gl). There is no server-side code
and no build step for the application code: the browser loads the modules
as they are. At start-up it fetches `env.json` (see
[Where the website runs](./time#where-the-website-runs-and-credentials))
and `catalog.json` (see [Website data and the catalog](/pipeline/website-data)).
Every image then comes from one tile API, as rendered PNG tiles; see
[Tile layers](./tiles), and [One tile API](./single-api) for what that
removed.

## Modules

```mermaid
flowchart TD
  main["main.js<br/>start-up, tabs, URL"]
  catalog["catalog.js<br/>catalog, coordinates"]
  location["location.js<br/>place, search"]
  viewer["viewer.js<br/>one map + compare"]
  grid["grid.js<br/>synchronized grid"]
  animation["animation.js<br/>animation tab"]
  picker["picker.js<br/>image menu"]
  tc["timecontrol.js<br/>time controls"]
  slot["slot.js<br/>one map's selection"]
  time["time.js<br/>timesteps in view"]
  mapview["mapview.js<br/>view states, map chrome"]
  tiles["tiles.js<br/>tile layers, tile cache"]
  api[("tile API<br/>env.json services.api")]
  vendor[["vendor/deck-gl.js"]]
  main --> catalog & location & viewer & grid & animation
  viewer & grid & animation --> picker & slot
  viewer & grid --> tc
  slot --> time
  viewer & grid & animation --> mapview --> tiles --> vendor
  tiles -.->|"PNG tiles"| api
  time -.->|"timesteps"| api
```

All map modules import deck.gl from `vendor/deck-gl.js` (deck.gl 9.4), and
most import `env.js`; only the main chain is drawn. `time.js` also asks
STAC, CMR and Planet which dates have data over the view (see
[Which timesteps have data](./time#which-timesteps-have-data-in-view)).

| Module | Role | Page |
|---|---|---|
| `main.js` | Loads `env.json` and the catalog, builds the tabs, syncs state with the URL, keyboard shortcuts | [Page, picker and URL state](./page) |
| `env.js` | Where the site runs (`env.json`: cloud or local, service URLs), the user's API keys and the credentials dialog | [Time, live data and credentials](./time#where-the-website-runs-and-credentials) |
| `catalog.js` | The `Catalog` class: product tree, lookups, coordinate conversions | [Catalog and coordinates](./catalog) |
| `location.js` | The selected place and the place search box | [Place search](./search) |
| `viewer.js` | The Viewer tab: one map, optional comparison (swipe, opacity, spy) | [Viewer, compare and grid](./viewer-and-grid) |
| `grid.js` | The Grid tab: many maps with shared pan/zoom on one WebGL canvas | [Viewer, compare and grid](./viewer-and-grid#one-canvas-for-the-grid) |
| `animation.js` | The Animation tab: frames loaded ahead of time, played back | [Time, live data and credentials](./time#animation-tab) |
| `picker.js` | The searchable image menu | [Page, picker and URL state](./page#the-image-picker) |
| `slot.js` | One map's selection (product, time, options) and why it cannot be shown | [Time, live data and credentials](./time#one-map-s-selection-slot) |
| `timecontrol.js` | The time controls under a map's picker: drop-down, calendar, month grid | [Time, live data and credentials](./time#the-time-control) |
| `time.js` | Timestep keys, and which timesteps have data over the area in view | [Time, live data and credentials](./time#which-timesteps-have-data-in-view) |
| `mapview.js` | View-state conversion, zoom limits, compare-mode props, the place marker, axes, scale bar, colorbars, loading messages | [Map views](./map-views) |
| `tiles.js` | A product's tile layer: tile URLs on the API, the tile cache, failed tiles, prefetch for the animation | [Tile layers](./tiles) |

## How a map gets drawn

A product is one collection of the tile API. Its map is one deck.gl
`TileLayer`; each tile is a PNG the API renders (or redirects to a provider
that renders it):

```mermaid
sequenceDiagram
  participant D as deck.gl TileLayer
  participant C as tile cache (tiles.js)
  participant A as tile API
  participant P as provider (PC, Esri, Planet, NASA…)
  D->>D: viewport changed: pick zoom + visible tiles
  D->>C: tile (z, x, y) for the product's URL
  alt cached
    C-->>D: compressed image
  else
    C->>A: GET /xyz/{collection}/{z}/{x}/{y}.png?datetime=…
    A->>P: render (or 302 to the provider)
    P-->>A: tile
    A-->>C: 200 PNG / 204 no data
    C-->>D: compressed image
  end
  D->>D: createImageBitmap, draw a BitmapLayer
```

## Key design decisions

::: warning Decisions to review
1. **Every tile comes from one API, rendered on the server.** The browser
   draws images; it reads no raster formats and holds no render specs.
   → [Tile layers](./tiles), [One tile API](./single-api)
2. **`MapView` for deck.gl, "world" coordinates for everything else.**
   → [Map views](./map-views)
3. **The grid draws all its maps on one canvas.**
   → [Viewer, compare and grid](./viewer-and-grid#one-canvas-for-the-grid)
4. **All state lives in the URL hash**, so any view can be linked.
   → [Page, picker and URL state](./page#state-in-the-url)
:::

::: tip Standard practice
The rest is ordinary DOM code without a framework: classes that own a piece
of the page, `innerHTML` templates with escaping, event listeners, and a
`requestAnimationFrame` throttle for redraws.
:::
