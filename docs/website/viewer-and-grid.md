# Viewer, compare and grid

Two tabs, two classes: `Viewer` (`viewer.js`), one large map with an
optional comparison, and `Grid` (`grid.js`), any number of maps with shared
pan and zoom.

## The Viewer <Badge type="tip" text="standard" />

::: code-group
<<< @/../website/js/viewer.js#viewer-deck [website/js/viewer.js#viewer-deck]
:::

One `Deck` with one `MapView`. The Viewer keeps the
[world view state](./map-views#world-view-state-and-deck-gl-s-mapview) and
clamps every change deck.gl proposes. Every state change (pan, product,
comparison mode) calls `update()`, which schedules at most one redraw per
animation frame:

::: code-group
<<< @/../website/js/viewer.js#render-throttle [website/js/viewer.js#render-throttle]
:::

## Comparing two images

With Compare on, image B is drawn over image A in one of three ways:

| Mode | B shows | Implemented with |
|---|---|---|
| **Swipe** | right of a draggable divider | deck.gl `ClipExtension` |
| **Opacity** | everywhere, faded | layer `opacity` |
| **Spy** | inside a circular lens that follows the cursor | deck.gl `MaskExtension` and a circle polygon as mask |

::: code-group
<<< @/../website/js/viewer.js#compare-layers [website/js/viewer.js#compare-layers]
:::

Layer order: gray no-data background, A, then (for swipe and spy) a second
background clipped like B, then B, then the lens ring and the place marker.
The ⇆ button swaps A and B, products and times (`Viewer.swap`).
B's own background keeps A from showing through B's no-data pixels inside
the swipe or the lens.

### A stable layout <Badge type="tip" text="standard" />

The controls are a CSS grid: a row per image (image | time controls), the
Compare toggle and the compare tools in a third column. Each image's time
controls wrap inside their own cell, and while comparing each cell keeps room
for two lines, so choosing an image with more controls (Landsat's cloud
filter and Advanced, GOES's hour) never moves the other image's controls or
the map. The opacity slider and "Sync colors" keep their places while hidden
(`visibility: hidden`). Between 901 and 1279 px the toggle and the tools share
a row under the images; below 900 px everything is one column.

### Sync colors <Badge type="warning" text="decision" />

::: code-group
<<< @/../website/js/viewer.js#color-sync [website/js/viewer.js#color-sync]
<<< @/../website/js/colors.js#sync [website/js/colors.js#sync]
:::

Two images of the same quantity (the same colorbar label and scale, e.g.
Landsat and VIIRS land surface temperature) can be drawn with different
ranges: Landsat LST is −10 to 45 °C, VIIRS and GOES 20 to 45 °C. For such a
pair the compare tools show **Sync colors**, on by default: both images use
A's palette, direction and outside-range setting over the overlap of their
native ranges (20 to 45 °C here), and an edit to either colorbar
([Changing a colorbar's colors](./map-views#changing-a-colorbar-s-colors))
applies to both. Off (`cs=0` in the URL), each is edited on its own. The
colors are client-side only (the tiles are recolored), so the range can only
be the overlap.

### Empty areas in comparisons

The "no data in scene" dots and the red hatching of failed tiles
([Map views](./map-views#loading-state)) follow the comparison like the
imagery:

- **Footprints** are drawn under a product's tiles, but not for B in
  Opacity mode: where B has no data, A shows through, rather than a
  white fill that washes A out.
- **Shader hooks are appended, not replaced.** `FailedTileLayer` and
  `FootprintLayer` add their GLSL to `DECKGL_FILTER_COLOR` after what is
  there (`withColorFilter` in `tiles.js`), so `ClipExtension`'s swipe and
  `MaskExtension`'s lens still apply. Both patterns keep the layer's alpha,
  so they fade with B in Opacity mode.

### Comparison props <Badge type="warning" text="decision" />

::: code-group
<<< @/../website/js/mapview.js#overlay-props [website/js/mapview.js#overlay-props]
:::

::: warning Clipping per pixel
`ClipExtension` compares each fragment's position with `clipBounds`, both
in the layer's coordinates: longitude/latitude for every layer, so the swipe
line is converted to a longitude. The extension's default for single-mesh
layers is to clip whole instances by their anchor point, which would show
or hide a whole tile at once. `clipByInstance: false` makes it clip per
pixel. `MaskExtension` draws the
lens into a mask texture that covers the viewport and tests each pixel against
it, so it needs neither adjustment.
:::

The divider is a DOM element over the map. It can be dragged with the
pointer or moved with the arrow keys:

::: code-group
<<< @/../website/js/viewer.js#swipe-handle [website/js/viewer.js#swipe-handle]
:::

## The Grid

Each slot has its own image picker, title, axes and key (HTML), and
shares one view state with the other slots. Rows can be added. A Rearrange
mode lets the user drag images between slots (HTML drag and drop), or move
an image with the **Earlier** / **Later** buttons on each slot, without
dragging (WCAG 2.1.1, 2.5.7). `Grid.move` swaps the slot with its
neighbor, keeps focus on the button, and announces the move ("Moved … to
slot 3.") in a status region:

::: code-group
<<< @/../website/js/grid.js#grid-drag [website/js/grid.js#grid-drag]
:::

### One canvas for the grid <Badge type="warning" text="decision" />

::: code-group
<<< @/../website/js/grid.js#grid-deck [website/js/grid.js#grid-deck]
<<< @/../website/js/grid.js#grid-render [website/js/grid.js#grid-render]
:::

::: warning Design decision: one WebGL canvas, one view per slot
Browsers cap the number of live WebGL contexts (often 16) and drop the
oldest beyond that. A `Deck` per slot would break past a dozen slots and
re-create shaders and textures for each. The Grid has **one** `Deck` on one
canvas, fixed behind the page (`#grid-deck`). Each visible slot gets a
`MapView` placed over its map area, and `layerFilter` sends each slot's
layers only to its own view. The slots' HTML lies on top. Their map areas
are transparent "holes" that let pointer events through to the canvas
(CSS below). Slots scrolled out of sight get no view, so nothing is drawn
or loaded for them.
:::

::: code-group
<<< @/../website/js/grid.js#grid-layout [website/js/grid.js#grid-layout]
:::

On scroll, resize or layout changes, the views are re-placed over the slots.
When slots change size (e.g. a different number of columns), the zoom
changes so the same ground extent stays visible.

::: code-group
<<< @/../website/css/style.css#grid-canvas-css [website/css/style.css#grid-canvas-css]
<<< @/../website/index.html#grid-canvas-markup [website/index.html#grid-canvas-markup]
:::
