// Tiles of catalog products, all from one API (the tile API in env.json's
// `services.api`, terraform/tiler): every product is a collection, every tile
// a rendered image at
//
//   {api}/xyz/{collection}/{z}/{x}/{y}?datetime=…[&pixel_selection=…][&max_cloud_cover=…][&api_key=…]
//
// (no format: each tile comes as its provider or PMTiles have it, usually WebP, not converted to PNG)
//
// The API renders on the server (or redirects / proxies to the provider that
// does), so the browser only draws images: one deck.gl TileLayer of
// BitmapLayers per product. 200: the image; 204: no data there (drawn as
// nothing); other statuses: a failed tile (hatched, with a retry).
//
// Tiles go through one cache (tileCache, compressed images), which the
// animation tab fills ahead of time (prefetchTiles).

import { BitmapLayer, SolidPolygonLayer, TileLayer } from "../vendor/deck-gl.js";
import { recolorTile, styleKey } from "./colors.js";
import { credential, env } from "./env.js";

// Each tile is TILE_SIZE x TILE_SIZE pixels; on high-DPI screens tiles are one
// zoom level finer, so a tile pixel is about one device pixel.
const TILE_SIZE = 512;
const ZOOM_OFFSET = window.devicePixelRatio > 1.5 ? 1 : 0;

// #region tile-url
/** An ISO instant without milliseconds ("2026-07-20T14:00:00Z"). */
const iso = (s) => s.replace(/\.\d{3}Z$/, "Z");

/**
 * The query parameters of a product's tiles for a time context (slot.js ctx()), or null when one
 * is missing (no timestep yet, no API key): `datetime` (a timestep, or a window's [start, end)),
 * `pixel_selection` (how a window's scenes are combined), the filters' parameters (e.g.
 * `max_cloud_cover`) and `api_key` (a credential the provider needs).
 */
export function tileParams(product, ctx) {
  const p = new URLSearchParams();
  if (product.time) {
    if (!ctx?.t) return null;
    if (ctx.t2) {
      p.set("datetime", `${iso(ctx.start)}/${iso(ctx.end)}`);
      if (ctx.options?.px) p.set("pixel_selection", ctx.options.px);
    } else p.set("datetime", ctx.step === "hour" || ctx.step === "time" ? iso(ctx.start) : ctx.t);
    for (const f of product.time.filters ?? []) if (f.param && ctx.filters?.[f.id] != null) p.set(f.param, ctx.filters[f.id]);
  }
  const cred = product.requires?.credential;
  if (cred) {
    if (!credential(cred)) return null;
    p.set("api_key", credential(cred));
  }
  return p;
}

/** The tile URL template ({z}, {x}, {y}) of a product for a time context, or null (see tileParams). */
export function tileUrl(product, ctx) {
  const api = env.services.api;
  const p = tileParams(product, ctx);
  if (!api || !p) return null;
  const q = p.toString();
  return `${api}/xyz/${product.collection}/{z}/{x}/{y}${q ? `?${q}` : ""}`;
}
// #endregion tile-url

// #region tile-fetch
/** A tile's image (Blob), or null where the API has no data (204). Retried once after a server error. */
async function fetchTile(url, signal) {
  let res = await fetch(url, { signal });
  if (res.status >= 500 && !signal?.aborted) {
    // a cold start or a busy provider: one retry after a pause (the error's body is dropped, so
    // the first request ends)
    res.body?.cancel().catch(() => {});
    await new Promise((r) => setTimeout(r, 1000 + Math.random() * 1000));
    res = await fetch(url, { signal });
  }
  if (res.status === 204 || res.status === 404) return null;
  if (!res.ok) {
    const text = (await res.text().catch(() => "")).slice(0, 200);
    throw new Error(`tile API: HTTP ${res.status} ${text}`);
  }
  return res.blob();
}
// #endregion tile-fetch

// #region tile-cache
export const TILE_CACHE_MAX = 1500; // tiles (compressed images, typically 20-300 kB each)
const tileCache = new Map(); // URL -> Promise<Blob | null>

/** The cached tile, or fetched once (failed and aborted requests are not kept). */
function cachedTile(url, signal) {
  let p = tileCache.get(url);
  if (p) {
    tileCache.delete(url); // most recently used last
    tileCache.set(url, p);
    return p;
  }
  p = fetchTile(url, signal);
  tileCache.set(url, p);
  p.catch(() => tileCache.delete(url));
  while (tileCache.size > TILE_CACHE_MAX) tileCache.delete(tileCache.keys().next().value);
  return p;
}
// #endregion tile-cache

const fill = (url, { x, y, z }) => url.replace("{z}", z).replace("{x}", x).replace("{y}", y);

// --------------------------------------------------------------------------
// Empty areas
// --------------------------------------------------------------------------

// #region empty-area-patterns
/**
 * Failed tiles are hatched in red (the map key's "Failed to load"), unlike the gray of areas
 * with no imagery: diagonal lines in screen space, so they look the same at any zoom and tile
 * size. For DECKGL_FILTER_COLOR; keeps the layer's opacity (color.a).
 */
const hatchGLSL = () => {
  const r = (window.devicePixelRatio || 1).toFixed(2);
  return `
  float stripe = mod(gl_FragCoord.x + gl_FragCoord.y, 16.0 * ${r});
  color = vec4(0.745, 0.118, 0.118, (stripe < 3.0 * ${r} ? 0.85 : 0.12) * color.a);`;
};

/**
 * "No data in scene" (inside a scene's footprint, but no value: clouds masked, fill): white with
 * gray dots in screen space, unlike the plain gray of areas with no scene and the red hatching of
 * failed tiles. For DECKGL_FILTER_COLOR (FootprintLayer).
 */
const dotsGLSL = () => {
  const r = (window.devicePixelRatio || 1).toFixed(2);
  return `
  vec2 cell = mod(gl_FragCoord.xy, 8.0 * ${r}) - 4.0 * ${r};
  color = vec4(dot(cell, cell) < 1.6 * ${r} * ${r} ? vec3(0.55) : vec3(1.0), color.a); // keeps the layer's opacity`;
};
// #endregion empty-area-patterns

/**
 * A tile that failed to load (not cached). Kept by deck.gl as the tile's content until a retry
 * (LoadingState.retry) reloads it.
 */
export const FAILED = Object.freeze({ failed: true });

/**
 * `shaders` with `glsl` added to DECKGL_FILTER_COLOR, after what is there: the extensions'
 * code (ClipExtension's swipe, MaskExtension's spy lens) must stay, or a layer would draw
 * outside its clip or mask.
 */
function withColorFilter(shaders, glsl) {
  const hook = "fs:DECKGL_FILTER_COLOR";
  return { ...shaders, inject: { ...shaders.inject, [hook]: `${shaders.inject?.[hook] ?? ""}\n${glsl}` } };
}

/** A failed tile: a BitmapLayer whose pixels are the red hatching of failed tiles. */
class FailedTileLayer extends BitmapLayer {
  static layerName = "FailedTileLayer";

  getShaders() {
    return withColorFilter(super.getShaders(), hatchGLSL());
  }
}

/** The selected scenes' footprints, drawn under the imagery: where it has no data inside a scene. */
class FootprintLayer extends SolidPolygonLayer {
  static layerName = "FootprintLayer";

  getShaders(type) {
    return withColorFilter(super.getShaders(type), dotsGLSL());
  }
}

let blank = null;
/** One opaque pixel: the hatching keeps its alpha (the layer's opacity, e.g. in Opacity comparisons). */
const blankImage = () => {
  if (!blank) {
    blank = Object.assign(document.createElement("canvas"), { width: 1, height: 1 });
    const g = blank.getContext("2d");
    g.fillStyle = "#fff";
    g.fillRect(0, 0, 1, 1);
  }
  return blank;
};

/**
 * `ring` ([[lon, lat]...]) clipped to the box [w, s, e, n] (Sutherland-Hodgman: exact for the
 * convex scene footprints, good enough as a fill for concave ones).
 */
function clipRing(ring, [w, s, e, n]) {
  const at = (a, b, t) => [a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])];
  const sides = [
    [(p) => p[0] >= w, (a, b) => at(a, b, (w - a[0]) / (b[0] - a[0]))],
    [(p) => p[0] <= e, (a, b) => at(a, b, (e - a[0]) / (b[0] - a[0]))],
    [(p) => p[1] >= s, (a, b) => at(a, b, (s - a[1]) / (b[1] - a[1]))],
    [(p) => p[1] <= n, (a, b) => at(a, b, (n - a[1]) / (b[1] - a[1]))],
  ];
  let out = ring;
  for (const [inside, cross] of sides) {
    const pts = out;
    out = [];
    for (let i = 0; i < pts.length; i++) {
      const a = pts[i];
      const b = pts[(i + 1) % pts.length];
      if (inside(a)) out.push(a);
      if (inside(a) !== inside(b)) out.push(cross(a, b));
    }
    if (!out.length) break;
  }
  return out;
}

// --------------------------------------------------------------------------
// Layers
// --------------------------------------------------------------------------

const tileBounds = ({ west, south, east, north }) => [west, south, east, north];
const tileSize = (p) => p.tile_size ?? TILE_SIZE;
const zoomOffset = (p) => (tileSize(p) === TILE_SIZE ? ZOOM_OFFSET : 0);

// #region tile-layer
/**
 * The product's tile layer for a time context. Under each loaded tile, the part of the selected
 * scenes' footprints (time.js footprints()) in the tile is filled with the "no data in scene"
 * dots (FootprintLayer), so pixels without data inside a scene (clouds masked, fill) are told
 * apart from the background gray of "no scene here"; tiles still loading show neither.
 * `loading` ({start(), end(error), generation}) is told about each tile request.
 */
function tileLayer(id, product, url, { loading, props, footprints = null, colors = null }) {
  const minZoom = product.min_zoom ?? null;
  return new TileLayer({
    id,
    tileSize: tileSize(product),
    zoomOffset: zoomOffset(product),
    // The product's min_zoom: the map shows it from half a level below (slot.js), where the
    // tiles would be one level coarser than the API serves.
    ...(minZoom != null && { minZoom }),
    maxZoom: product.max_zoom,
    // Below minZoom, deck.gl loads minZoom tiles only within an extent (else none): the world.
    extent: product.coverage?.bbox ?? (minZoom != null ? [-180, -85.0511, 180, 85.0511] : undefined),
    refinementStrategy: "no-overlap",
    maxRequests: 8,
    getTileData: async ({ index, signal }) => {
      loading?.start();
      try {
        const blob = await cachedTile(fill(url, index), signal);
        const img = blob && (await createImageBitmap(blob));
        loading?.end();
        return img;
      } catch (err) {
        loading?.end(signal?.aborted ? null : err);
        if (signal?.aborted) return null;
        console.warn(`${id}: tile failed`, err);
        return FAILED;
      }
    },
    // A retry reloads the tiles in view in place: loaded ones come straight from the tile cache,
    // failed ones (never cached) are requested again.
    // New colors redraw the loaded tiles from their images (colors.js), without fetching them again.
    updateTriggers: { getTileData: loading?.generation ?? 0, renderSubLayers: styleKey(colors) },
    renderSubLayers: (p) => {
      const bounds = tileBounds(p.tile.bbox);
      if (p.data === FAILED) return new FailedTileLayer(p, { id: `${p.id}-failed`, data: null, image: blankImage(), bounds });
      const layers = [];
      const rings = footprints?.map((r) => clipRing(r, bounds)).filter((r) => r.length >= 3);
      if (rings?.length) layers.push(new FootprintLayer(p, { id: `${p.id}-scenes`, data: rings, getPolygon: (d) => d }));
      if (p.data)
        layers.push(
          new BitmapLayer(p, {
            id: `${p.id}-image`,
            data: null,
            image: colors ? recolorTile(product, p.data, colors) : p.data,
            bounds,
            textureParameters: product.smooth ? undefined : { minFilter: "nearest", magFilter: "nearest" },
          }),
        );
      return layers;
    },
    ...props,
  });
}
// #endregion tile-layer

// #region product-layers
/**
 * The deck.gl layers of a product: its tile layer, or none until its timestep (and API key, if
 * it needs one) is known. `props` (clip / mask extensions, opacity) go to the layer; `time` is
 * the selected time context (slot.js ctx()); `colors`, the selection's colors (colors.js style).
 */
export function productLayers(id, product, { loading, props = {}, time = null, colors = null } = {}) {
  const url = tileUrl(product, time);
  if (!url) return [];
  // The URL is part of the id: a new timestep or option is a new layer, with its own tiles.
  return [
    tileLayer(`${id}-${product.id}|${url.replace(/api_key=[^&]*/, "")}`, product, url, {
      loading,
      // Not when faded over another image (Opacity comparisons), where B's missing data should
      // show A, not a white fill that washes A out.
      footprints: props.opacity == null ? time?.footprints : null,
      props,
      colors,
    }),
  ];
}
// #endregion product-layers

// #region prefetch
/**
 * Jobs that fetch ahead of time (into the tile cache) the tiles of a product covering `bounds`
 * ([w, s, e, n] degrees) at deck.gl (MapView) zoom `zoom`, as its TileLayer would pick them, for
 * a time context: an array of functions returning promises (run them with a concurrency limit).
 */
export function prefetchTiles(product, ctx, bounds, zoom, { signal } = {}) {
  const url = tileUrl(product, ctx);
  if (!url) return [];
  const z = prefetchZoom(product, zoom);
  return tileRange(bounds, z).map(([x, y]) => () => cachedTile(fill(url, { x, y, z }), signal).catch(() => null));
}

/** How many tiles prefetchTiles would fetch. */
export function prefetchEstimate(product, ctx, bounds, zoom) {
  return tileUrl(product, ctx) ? tileRange(bounds, prefetchZoom(product, zoom)).length : 0;
}

/** The tile zoom a product's TileLayer picks at deck.gl zoom `zoom`. */
function prefetchZoom(product, zoom) {
  const z = Math.round(zoom + Math.log2(512 / tileSize(product))) + zoomOffset(product);
  return Math.max(product.min_zoom ?? 0, Math.min(product.max_zoom ?? 24, z));
}

/** Slippy tile indices covering a lon / lat box at zoom z. */
function tileRange([w, s, e, n], z) {
  const N = 2 ** z;
  const tx = (lon) => Math.floor(((lon + 180) / 360) * N);
  const ty = (la) => Math.floor(((1 - Math.log(Math.tan(Math.PI / 4 + (la * Math.PI) / 360)) / Math.PI) / 2) * N);
  const out = [];
  for (let y = Math.max(0, ty(n)); y <= Math.min(N - 1, ty(s)); y++)
    for (let x = Math.max(0, tx(w)); x <= Math.min(N - 1, tx(e)); x++) out.push([x, y]);
  return out;
}
// #endregion prefetch
