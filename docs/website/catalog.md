# Catalog and coordinates

`website/js/catalog.js` loads `catalog.json` (written by
[`build_catalog.py`](/pipeline/website-data#the-catalog)) and wraps it in a
`Catalog` object that the rest of the site queries.

## The Catalog class <Badge type="tip" text="standard" />

::: code-group
<<< @/../website/js/catalog.js#catalog-class [website/js/catalog.js#catalog-class]
:::

The constructor walks the menu tree once. A node with a `collection` (its
tile API collection) is a product; any other node is a group:

- `items` maps a product id (`"landsat/truecolor"`) to the product. Each
  product gets two extra fields: `path`, the labels of its groups (shown in
  the picker button), and `parent`, its group.
- `order` lists the ids in menu order. The default image is Landsat true
  color (`landsat/truecolor`, live, no key needed) if it is built, else the
  first in `order` (`defaultImage` in `main.js`).
- `sibling(id, ±1)` steps through a product's group, wrapping around: the
  `[` / `]` keys and the arrow buttons use it.
- `colorbar(p)` and `attributions(p)` return a product's `key` and
  `attribution` fields (the API draws the image, so the catalog states its
  colors and credits).

`loadCatalog` fetches the file with `cache: "no-cache"`, so a rebuilt
catalog is picked up without a hard reload.

## Two coordinate systems <Badge type="warning" text="decision" />

The website uses two coordinate systems. Keeping them apart is the main
thing to understand when reading the map code.

| System | Units | Used by |
|---|---|---|
| **World** | Web Mercator meters from the center of the Greater New Haven extent, y up; `2^zoom` screen pixels per meter | the app's view state, pan/zoom limits, axes, scale bar, swipe position |
| **Longitude / latitude** | degrees | deck.gl's `MapView`; tile bounds, the place marker, background, swipe clip and spy lens |

::: code-group
<<< @/../website/js/catalog.js#world-coordinates [website/js/catalog.js#world-coordinates]
:::

::: warning Why world coordinates survive
Before the deck.gl-raster migration, deck.gl drew in world coordinates
directly (`OrthographicView`, one unit per meter), and all the view logic
was written in them. deck.gl-raster needed a geographic `MapView`, which the
tile layers keep. Rather than rewrite
the zoom limits, axes, scale bar and URL handling, the app keeps world
coordinates and converts at the boundary with deck.gl. Measuring from the
extent center also keeps the numbers small (kilometers rather than
thousands of kilometers), which suits the GPU's 32-bit arithmetic when
deck.gl draws world coordinates directly. See [Map views](./map-views).
:::

- `lngLatExtent` is the extent in degrees: the bbox of the Greater New Haven
  starred place (`location.js`).
- The `R = 6378137` sphere is Web Mercator's; latitudes come from the
  inverse Mercator formula.
