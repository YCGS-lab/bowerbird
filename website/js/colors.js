// Colors of a colormapped product (one with a colorbar, `p.key`), changed in the browser:
// another palette, a narrower range, reversed, values outside the range hidden. After NASA
// Worldview: the tile API renders each tile with the product's palette over [vmin, vmax]
// (`key.colors`, 256 colors), so each pixel's color tells its palette index, i.e. its value
// to within 1/256 of the range; the browser maps that index to a new color (a lookup table,
// LUT) without asking the API again. Values the API clamped (below vmin, above vmax) stay
// clamped: a range can only narrow the product's own.
//
// Style: {palette, min, max, reverse, outside}
//   palette: "default" (the product's own) or an id of palettes.js
//   min, max: the range shown, within [key.vmin, key.vmax]
//   reverse: the palette reversed
//   outside: "clamp" (the end colors) or "hide" (transparent)
// A selection's style (slot.js sel.c) is null when it is the product's default.

import { PALETTES } from "./palettes.js";

export { PALETTES };

const N = 256;

// #region style
/** Whether the product can be recolored: a colorbar (not a legend of classes, not RGB). */
export const recolorable = (p) => !!p?.key?.colors?.length && p.key.colors.length >= 2;

export function defaultStyle(p) {
  return { palette: "default", min: p.key.vmin, max: p.key.vmax, reverse: false, outside: "clamp" };
}

const near = (a, b, p) => Math.abs(a - b) <= 1e-9 * Math.max(1, Math.abs(p.key.vmax - p.key.vmin));

/** `style` within the product's range (min < max), or null when it is the default. */
export function normalizeStyle(p, style) {
  if (!recolorable(p) || !style) return null;
  const d = defaultStyle(p);
  const { vmin, vmax } = p.key;
  let min = Number.isFinite(+style.min) ? Math.min(vmax, Math.max(vmin, +style.min)) : vmin;
  let max = Number.isFinite(+style.max) ? Math.min(vmax, Math.max(vmin, +style.max)) : vmax;
  if (max <= min) [min, max] = max < min ? [max, min] : [vmin, vmax];
  const s = {
    palette: PALETTES.some((x) => x.id === style.palette) ? style.palette : "default",
    min,
    max,
    reverse: !!style.reverse,
    outside: style.outside === "hide" ? "hide" : "clamp",
  };
  const same = s.palette === d.palette && near(s.min, d.min, p) && near(s.max, d.max, p) && !s.reverse && s.outside === d.outside;
  return same ? null : s;
}

/** A stable key of a style (memo keys, layer update triggers); "" for the default. */
export const styleKey = (s) => (s ? [s.palette, +s.min.toPrecision(6), +s.max.toPrecision(6), s.reverse ? 1 : 0, s.outside].join("|") : "");
// #endregion style

// #region url
/** URL form: ["cm=viridis", "cr=20,35", "crev=1", "cout=hide"] (only what differs from the default). */
export function encodeStyle(p, s) {
  if (!s) return [];
  const d = defaultStyle(p);
  const out = [];
  if (s.palette !== d.palette) out.push(`cm=${s.palette}`);
  if (!near(s.min, d.min, p) || !near(s.max, d.max, p)) out.push(`cr=${+s.min.toPrecision(6)},${+s.max.toPrecision(6)}`);
  if (s.reverse) out.push("crev=1");
  if (s.outside !== d.outside) out.push(`cout=${s.outside}`);
  return out;
}

export const STYLE_KEYS = new Set(["cm", "cr", "crev", "cout"]);

/** The style of URL pairs {cm, cr, crev, cout} (strings), or null. */
export function decodeStyle(p, kv) {
  if (!recolorable(p) || !Object.keys(kv).length) return null;
  const s = defaultStyle(p);
  if (kv.cm) s.palette = kv.cm;
  if (kv.cr) [s.min, s.max] = kv.cr.split(",").map(Number);
  if (kv.crev) s.reverse = kv.crev === "1";
  if (kv.cout) s.outside = kv.cout;
  return normalizeStyle(p, s);
}
// #endregion url

// #region palettes
const hexRGB = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
const paletteCache = new Map();

/** The 256 colors of a palette as a Uint8Array of RGB triplets ("default": the product's own). */
export function paletteRGB(p, id) {
  if (id === "default" || !PALETTES.some((x) => x.id === id)) {
    const key = `default|${p.id}`;
    if (!paletteCache.has(key)) paletteCache.set(key, resample(p.key.colors.map(hexRGB)));
    return paletteCache.get(key);
  }
  if (!paletteCache.has(id)) {
    const hex = PALETTES.find((x) => x.id === id).hex;
    const out = new Uint8Array(N * 3);
    for (let i = 0; i < N * 3; i++) out[i] = parseInt(hex.slice(2 * i, 2 * i + 2), 16);
    paletteCache.set(id, out);
  }
  return paletteCache.get(id);
}

/** A list of RGB colors resampled (linearly) to 256. */
function resample(colors) {
  const out = new Uint8Array(N * 3);
  for (let i = 0; i < N; i++) {
    const x = (i / (N - 1)) * (colors.length - 1);
    const j = Math.min(colors.length - 2, Math.floor(x));
    const f = x - j;
    for (let c = 0; c < 3; c++) out[3 * i + c] = Math.round(colors[j][c] * (1 - f) + colors[j + 1][c] * f);
  }
  return out;
}

const toHex = (rgb, i) => `#${[0, 1, 2].map((c) => rgb[3 * i + c].toString(16).padStart(2, "0")).join("")}`;

/** CSS colors of a palette, `n` of them (for gradients), reversed if asked. */
export function paletteCSS(p, id, reverse = false, n = 32) {
  const rgb = paletteRGB(p, id);
  return Array.from({ length: n }, (_, k) => {
    const i = Math.round((k / (n - 1)) * (N - 1));
    return toHex(rgb, reverse ? N - 1 - i : i);
  });
}
// #endregion palettes

// #region colorbar
/** The colorbar of a product drawn with `style` (as catalog.colorbar(): label, colors, range, extends). */
export function styledColorbar(p, style) {
  const cb = p.key;
  if (!style) return cb;
  const colors = paletteCSS(p, style.palette, style.reverse, N);
  const hide = style.outside === "hide";
  // Below / above the range: the end colors (an arrow), or nothing; at the product's own ends,
  // as the product's own colorbar says.
  const below = !near(style.min, cb.vmin, p) || ["min", "both"].includes(cb.extend);
  const above = !near(style.max, cb.vmax, p) || ["max", "both"].includes(cb.extend);
  const extend = hide ? "neither" : below && above ? "both" : below ? "min" : above ? "max" : "neither";
  return { ...cb, colors, vmin: style.min, vmax: style.max, ticks: undefined, extend, under: colors[0], over: colors.at(-1) };
}
// #endregion colorbar

// #region lut
/** Value of the native palette index i (0-255) of a product's colorbar. */
function nativeValue(cb, i) {
  const t = i / (N - 1);
  return cb.scale === "log" ? cb.vmin * (cb.vmax / cb.vmin) ** t : cb.vmin + t * (cb.vmax - cb.vmin);
}

/** Position of a value in [min, max] (0-1, unclamped), on the colorbar's scale. */
function position(cb, v, min, max) {
  return cb.scale === "log" ? Math.log(v / min) / Math.log(max / min) : (v - min) / (max - min);
}

const lutCache = new Map();

/** RGBA (256 x 4) of each native index under `style`. */
export function styleLUT(p, style) {
  const key = `${p.id}|${styleKey(style)}`;
  if (lutCache.has(key)) return lutCache.get(key);
  const cb = p.key;
  const rgb = paletteRGB(p, style.palette);
  const out = new Uint8ClampedArray(N * 4);
  for (let i = 0; i < N; i++) {
    let t = position(cb, nativeValue(cb, i), style.min, style.max);
    // half a native step of slack: the native ends stay in when the range is the product's own
    const eps = 0.5 / (N - 1);
    const outside = t < -eps || t > 1 + eps;
    t = Math.min(1, Math.max(0, t));
    let j = Math.round(t * (N - 1));
    if (style.reverse) j = N - 1 - j;
    out.set([rgb[3 * j], rgb[3 * j + 1], rgb[3 * j + 2], outside && style.outside === "hide" ? 0 : 255], 4 * i);
  }
  if (lutCache.size > 64) lutCache.delete(lutCache.keys().next().value);
  lutCache.set(key, out);
  return out;
}
// #endregion lut

// #region recolor
// The palette index of every pixel of a tile, from its rendered colors: each distinct color is
// matched once to the nearest native palette color (the API's colormap and the colorbar's differ
// by a unit or two of RGB). Transparent pixels (no data) stay transparent.
const NODATA = 0xffff;
const matchCache = new Map(); // product id -> Map(packed RGB -> index)

function nearestIndex(native, r, g, b) {
  let best = 0;
  let bd = Infinity;
  for (let i = 0; i < N; i++) {
    const dr = native[3 * i] - r;
    const dg = native[3 * i + 1] - g;
    const db = native[3 * i + 2] - b;
    const d = dr * dr + dg * dg + db * db;
    if (d < bd) {
      bd = d;
      best = i;
    }
  }
  return best;
}

let scratch = null;
function pixels(image) {
  const { width: w, height: h } = image;
  if (!scratch || scratch.width !== w || scratch.height !== h) scratch = new OffscreenCanvas(w, h);
  const g = scratch.getContext("2d", { willReadFrequently: true });
  g.clearRect(0, 0, w, h);
  g.drawImage(image, 0, 0);
  return g.getImageData(0, 0, w, h).data;
}

/** {index: Uint16Array (NODATA where transparent), w, h} of a tile image. */
function indexImage(p, image) {
  const px = pixels(image);
  const native = paletteRGB(p, "default");
  let memo = matchCache.get(p.id);
  if (!memo) matchCache.set(p.id, (memo = new Map()));
  const n = image.width * image.height;
  const index = new Uint16Array(n);
  for (let k = 0; k < n; k++) {
    const o = 4 * k;
    if (px[o + 3] === 0) {
      index[k] = NODATA;
      continue;
    }
    const packed = (px[o] << 16) | (px[o + 1] << 8) | px[o + 2];
    let i = memo.get(packed);
    if (i === undefined) {
      i = nearestIndex(native, px[o], px[o + 1], px[o + 2]);
      memo.set(packed, i);
    }
    index[k] = i;
  }
  return { index, w: image.width, h: image.height };
}

const tiles = new WeakMap(); // tile image -> {index, styled: Map(style key -> ImageBitmap)}

/** The tile image recolored with `style` (memoized per tile: the latest few styles). */
export function recolorTile(p, image, style) {
  if (!style || !recolorable(p) || !image?.width) return image;
  let t = tiles.get(image);
  if (!t) tiles.set(image, (t = { index: indexImage(p, image), styled: new Map() }));
  const key = styleKey(style);
  let out = t.styled.get(key);
  if (!out) {
    const lut = styleLUT(p, style);
    const { index, w, h } = t.index;
    const data = new ImageData(w, h);
    const d = data.data;
    for (let k = 0; k < index.length; k++) {
      const i = index[k];
      if (i === NODATA) continue;
      const o = 4 * k;
      const l = 4 * i;
      d[o] = lut[l];
      d[o + 1] = lut[l + 1];
      d[o + 2] = lut[l + 2];
      d[o + 3] = lut[l + 3];
    }
    const canvas = new OffscreenCanvas(w, h);
    canvas.getContext("2d").putImageData(data, 0, 0);
    out = canvas.transferToImageBitmap();
    // keep the latest three (dragging a range slider makes many)
    if (t.styled.size >= 3) {
      const [oldKey, old] = t.styled.entries().next().value;
      old.close?.();
      t.styled.delete(oldKey);
    }
    t.styled.set(key, out);
  }
  return out;
}
// #endregion recolor

// #region sync
/** Whether two products show the same quantity (the same colorbar label, e.g. "Land surface temperature (°C)"). */
export function sameQuantity(p, q) {
  return recolorable(p) && recolorable(q) && p.key.label === q.key.label && (p.key.scale ?? "linear") === (q.key.scale ?? "linear");
}

/** The range both products can show ([min, max]), or null if they don't overlap. */
export function overlap(p, q) {
  const lo = Math.max(p.key.vmin, q.key.vmin);
  const hi = Math.min(p.key.vmax, q.key.vmax);
  return hi > lo ? [lo, hi] : null;
}

/**
 * One style for both products of a synchronized comparison: `style` (or `from`'s default) with its
 * range within what both can show. Each product gets it normalized (null where it is its default).
 */
export function sharedStyle(from, style, other) {
  const s = { ...(style ?? defaultStyle(from)) };
  const both = overlap(from, other);
  if (!both) return null;
  s.min = Math.min(both[1], Math.max(both[0], s.min));
  s.max = Math.min(both[1], Math.max(both[0], s.max));
  if (s.max <= s.min) [s.min, s.max] = both;
  return s;
}
// #endregion sync
