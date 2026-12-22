// Pieces shared by the viewer and the grid: deck.gl layers for a product and
// the selected place's marker, pan/zoom limits, loading state, and the HTML around a map
// (axes, scale bar, title block, colorbar / legend).
//
// View states here are in world coordinates (see catalog.js): {target: [x, y],
// zoom}, with 2^zoom screen pixels per world (EPSG:3857) meter. deck.gl's
// MapView takes {longitude, latitude, zoom} with
// 512 * 2^zoom pixels around the world; toDeckViewState / fromDeckViewState
// convert.

import { ClipExtension, MaskExtension, PathLayer, ScatterplotLayer, SolidPolygonLayer } from "../vendor/deck-gl.js";
import { recolorable, styledColorbar } from "./colors.js";
import { productLayers as tileLayers } from "./tiles.js";

// Deepest zoom: 2^6 = 64 screen pixels per Web Mercator meter, i.e. ~5 px per
// 7.6 cm pixel of the CT orthoimagery.
export const MAX_ZOOM = 6;
// Shallowest zoom: slippy-map zoom 3 (the contiguous US fills a laptop screen at ~4).
const MIN_SLIPPY_ZOOM = 3;
const MIN_ZOOM = MIN_SLIPPY_ZOOM + Math.log2(256 / (2 * Math.PI * 6378137));
const NODATA_FILL = [208, 208, 208]; // same gray as NODATA_FACE in render.py

// #region deck-view-state
// MapView zoom = world zoom + DECK_ZOOM_OFFSET.
const DECK_ZOOM_OFFSET = Math.log2((2 * Math.PI * 6378137) / 512);

/** Pan and zoom with the mouse / touch / keyboard, without rotating or tilting. */
/** The reader asked their system for less motion: no map inertia or smooth scrolling. */
export const REDUCED_MOTION = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
export const CONTROLLER = {
  inertia: REDUCED_MOTION ? false : 250,
  dragRotate: false,
  touchRotate: false,
  keyboard: { rotateSpeedX: 0, rotateSpeedY: 0 },
};

/** MapView view state of a world view state. */
export function toDeckViewState(vs, catalog) {
  const [longitude, latitude] = catalog.worldToLngLat(vs.target[0], vs.target[1]);
  const off = (z) => (z == null ? z : z + DECK_ZOOM_OFFSET);
  return { longitude, latitude, zoom: off(vs.zoom), minZoom: off(vs.minZoom), maxZoom: off(vs.maxZoom), pitch: 0, bearing: 0 };
}

/** World view state of a MapView view state. */
export function fromDeckViewState(dvs, catalog) {
  return { target: [...catalog.lonLatToWorld(dvs.longitude, dvs.latitude), 0], zoom: dvs.zoom - DECK_ZOOM_OFFSET };
}
// #endregion deck-view-state

// #region clamp-view-state
/** Zoom at which the whole extent just fits in a w x h px map. */
export function fitZoom(extent, w, h) {
  return Math.log2(Math.min(w / (extent[2] - extent[0]), h / (extent[3] - extent[1])));
}

/** View state that fits a world extent (e.g. the selected place), within the pan limits. */
export function homeViewState(extent, w, h, limits = extent) {
  return clampViewState({ target: [(extent[0] + extent[2]) / 2, (extent[1] + extent[3]) / 2, 0], zoom: fitZoom(extent, w, h) }, limits, w, h);
}

// A place found as a point only (or with a tiny box, e.g. an address) is shown
// at least this far around it (m, half-width): about a few blocks.
const PLACE_MIN_HALF = 400;

/**
 * World extent of the selected place (location.js): its lon / lat box, or a
 * few blocks around its point; the catalog's extent (Greater New Haven) when
 * no place is selected.
 */
export function placeExtent(catalog, place) {
  if (!place) return catalog.extent;
  let [l, b, r, t] = place.bbox
    ? [...catalog.lonLatToWorld(place.bbox[0], place.bbox[1]), ...catalog.lonLatToWorld(place.bbox[2], place.bbox[3])]
    : [...catalog.lonLatToWorld(...place.point), ...catalog.lonLatToWorld(...place.point)];
  const [cx, cy] = [(l + r) / 2, (b + t) / 2];
  const half = PLACE_MIN_HALF / catalog.groundScale(cy); // world (Web Mercator) meters
  if (r - l < 2 * half) [l, r] = [cx - half, cx + half];
  if (t - b < 2 * half) [b, t] = [cy - half, cy + half];
  return [l, b, r, t];
}

/** View state that shows the selected place (see placeExtent). */
export function placeViewState(catalog, place, w, h) {
  return homeViewState(placeExtent(catalog, place), w, h, catalog.limits);
}

/**
 * Keep the map inside the pan limits (catalog.limits: the Web Mercator
 * world): no zooming out past MIN_SLIPPY_ZOOM (about the contiguous US on a
 * screen) or past the limits, and no panning beyond their edges (centered on
 * an axis where they do not fill the map).
 */
export function clampViewState(vs, extent, w, h) {
  const minZoom = Math.min(Math.max(fitZoom(extent, w, h), MIN_ZOOM), MAX_ZOOM);
  const zoom = Math.min(MAX_ZOOM, Math.max(minZoom, vs.zoom));
  const s = 2 ** zoom;
  const axis = (c, lo, hi, half) => (hi - lo <= 2 * half ? (lo + hi) / 2 : Math.min(hi - half, Math.max(lo + half, c)));
  const x = axis(vs.target[0], extent[0], extent[2], w / 2 / s);
  const y = axis(vs.target[1], extent[1], extent[3], h / 2 / s);
  return { ...vs, target: [x, y, 0], zoom, minZoom, maxZoom: MAX_ZOOM };
}

/** World x/y of a screen point (px from the map's top left). */
export function unproject(vs, w, h, px, py) {
  const s = 2 ** vs.zoom;
  return [vs.target[0] + (px - w / 2) / s, vs.target[1] - (py - h / 2) / s];
}
// #endregion clamp-view-state

const rect = (b) => [
  [b[0], b[1]],
  [b[2], b[1]],
  [b[2], b[3]],
  [b[0], b[3]],
];

/** Gray "no data" background over the whole map; `props` as from overlayProps. */
export function backgroundLayer(id, catalog, props = {}) {
  const polygon = rect(catalog.lngLatLimits);
  return new SolidPolygonLayer({ id, data: [{ polygon }], getPolygon: (d) => d.polygon, getFillColor: NODATA_FILL, ...props });
}

// #region overlay-props
const clipExtension = new ClipExtension();
const maskExtension = new MaskExtension();

/**
 * Props that show a layer only partly, for comparisons: `opacity`, only right
 * of world x `clipX` (swipe), or only inside the mask layer `maskId` (spy).
 */
export function overlayProps(catalog, { opacity, clipX, maskId } = {}) {
  if (opacity != null) return { opacity };
  if (clipX != null) return { extensions: [clipExtension], clipBounds: [catalog.worldToLon(clipX), -90, 180, 90], clipByInstance: false };
  if (maskId) return { extensions: [maskExtension], maskId };
  return {};
}

/**
 * The product's layers (see tiles.js); `overlay` as for overlayProps; `extra`:
 * {time} (the selected time context), {colors} (the selection's colors, colors.js).
 */
export function productLayers(id, catalog, product, loading, overlay, { time = null, colors = null } = {}) {
  return tileLayers(id, product, { loading, props: overlayProps(catalog, overlay), time, colors });
}

/** Lon / lat [w, s, e, n] of a w x h px map at a world view state. */
export function viewBounds(vs, catalog, w, h) {
  const [x0, y1] = unproject(vs, w, h, 0, 0);
  const [x1, y0] = unproject(vs, w, h, w, h);
  const [west, south] = catalog.worldToLngLat(x0, y0);
  const [east, north] = catalog.worldToLngLat(x1, y1);
  return [Math.max(-180, west), Math.max(-85, south), Math.min(180, east), Math.min(85, north)];
}
// #endregion overlay-props

// #region loading-state
/**
 * A visually hidden status region in a map (WCAG 4.1.3), made up front: a live region must
 * exist before its text changes to be announced. Kinds: "load" (tiles that failed) and
 * "notice" (showNotices).
 */
function mapStatus(mapEl, kind) {
  let el = mapEl.querySelector(`.map-status-${kind}`);
  if (!el) {
    el = document.createElement("div");
    el.className = `map-status-${kind} visually-hidden`;
    el.setAttribute("role", "status");
    mapEl.append(el);
  }
  return el;
}

/**
 * Counts a map's tile requests and shows "Loading…" (after a short delay, to
 * avoid flicker) in its .map-message element while any are pending; then, if
 * any failed, "N tiles failed to load", a button that retries them: retry()
 * bumps `generation`, which the layers take as an update trigger to request
 * their failed tiles again (tiles.js tileLayer), and
 * calls `onRetry()` (the map's redraw, set by its owner).
 */
export class LoadingState {
  constructor(messageEl) {
    this.el = messageEl;
    // Every map with notices has a LoadingState: make both of its status regions now.
    this.status = mapStatus(messageEl.parentElement, "load");
    mapStatus(messageEl.parentElement, "notice");
    this.pending = 0;
    this.errors = 0; // failures since the last retry (or reset)
    this.generation = 0;
    this.onRetry = null;
    this.timer = null;
    messageEl.addEventListener("click", (e) => e.target.closest(".map-retry") && this.retry());
  }

  start() {
    if (this.pending++ === 0) {
      clearTimeout(this.timer);
      this.timer = setTimeout(() => this.show(), 250);
    }
  }

  end(error) {
    if (error) {
      this.errors++;
      this.lastError = error.message ?? String(error);
    }
    if (--this.pending === 0) {
      clearTimeout(this.timer);
      this.show();
    }
  }

  show() {
    const failed = !this.pending && this.errors;
    const msg = this.pending ? "Loading…" : failed ? `${this.errors} tile${this.errors > 1 ? "s" : ""} failed to load` : "";
    this.el.hidden = !msg;
    if (failed) {
      // Keep the button (and its focus) while only the count changes.
      const b = this.el.querySelector(".map-retry") ?? Object.assign(document.createElement("button"), { type: "button", className: "map-retry" });
      b.textContent = `${msg}. Click to retry`;
      if (!b.isConnected) this.el.replaceChildren(b);
    } else this.el.textContent = msg;
    this.el.title = failed && this.lastError ? this.lastError : "";
    this.el.classList.toggle("error", !!failed);
    // Failures are announced; "Loading…", which comes and goes with every pan, is not.
    const said = !this.pending && this.errors ? `${msg}${this.lastError ? `: ${this.lastError}` : ""}` : "";
    if (this.status.textContent !== said) this.status.textContent = said;
  }

  /** Request the failed tiles again. */
  retry() {
    const hadFocus = this.el.contains(document.activeElement);
    this.generation++;
    this.errors = 0;
    this.lastError = null;
    this.show();
    // The button is gone: focus moves to the map (WCAG 2.4.3).
    if (hadFocus) (this.el.parentElement.querySelector("canvas") ?? document.getElementById("main"))?.focus();
    this.onRetry?.();
  }

  /** Forget pending state (e.g. when the product changes and old requests are dropped). */
  reset() {
    this.pending = 0;
    this.errors = 0;
    this.lastError = null;
    clearTimeout(this.timer);
    this.show();
  }
}
// #endregion loading-state

// #region map-notice
const NOTICE_ICONS = { credential: "🔒", cloud: "☁", outside: "⌖", zoom: "🔍", missing: "⏱", empty: "⏱", error: "⚠", loading: "" };

/**
 * Show what a map cannot draw (slot.status()), in its .map-notice element:
 * notices: [{tag, status}] (tag "A" / "B" in comparisons, or "").
 * `onCredentials(name)` opens the credentials dialog.
 */
export function showNotices(el, notices, onCredentials) {
  const shown = notices.filter((n) => n.status);
  const key = JSON.stringify(shown.map((n) => [n.tag, n.status.kind, n.status.message]));
  if (key === el.dataset.key) return;
  el.dataset.key = key;
  el.hidden = !shown.length;
  const status = el.parentElement.querySelector(".map-status-notice");
  if (status) status.textContent = shown.map(({ tag, status: s }) => `${tag ? `${tag}: ` : ""}${s.message}`).join(" ");
  el.innerHTML = shown
    .map(({ tag, status: s }) => {
      const btn = s.kind === "credential" ? `<button type="button" class="btn notice-btn" data-cred="${esc(s.credential)}">Enter API key</button>` : "";
      return `<div class="notice ${s.kind}">${tag ? `<span class="slot-tag tag-${tag.toLowerCase()}">${tag}</span>` : ""}
        <span class="notice-icon" aria-hidden="true">${NOTICE_ICONS[s.kind] ?? ""}</span>
        <span class="notice-text">${esc(s.message)}</span>${btn}</div>`;
    })
    .join("");
  el.querySelectorAll("[data-cred]").forEach((b) => b.addEventListener("click", () => onCredentials?.(b.dataset.cred)));
}
// #endregion map-notice

// #region place-marker
const PLACE_NAVY = [0, 53, 107, 255];
const PLACE_WHITE = [255, 255, 255, 255];

/**
 * The selected place on a map, as `place.display` says (location.js): "dot", a marker at its
 * point (or its box's center, for a starred area); "box", its bounding box outlined (a place
 * without one gets the dot); "hide", nothing.
 */
export function placeLayers(id, place) {
  const display = place?.display ?? "dot";
  const p = place?.current;
  if (!p || display === "hide") return [];
  if (display === "box" && p.bbox) {
    const [w, s, e, n] = p.bbox;
    const path = [[w, s], [e, s], [e, n], [w, n], [w, s]];
    const outline = (sub, color, width) =>
      new PathLayer({ id: `${id}-place-${sub}`, data: [{ path }], getPath: (d) => d.path, getColor: color, getWidth: width, widthUnits: "pixels" });
    // a white halo under the navy line, so it shows on dark and light imagery alike
    return [outline("halo", PLACE_WHITE, 5), outline("box", PLACE_NAVY, 2.5)];
  }
  const point = p.point ?? (p.bbox && [(p.bbox[0] + p.bbox[2]) / 2, (p.bbox[1] + p.bbox[3]) / 2]);
  if (!point) return [];
  return [
    new ScatterplotLayer({
      id: `${id}-place`,
      data: [{ point }],
      getPosition: (d) => d.point,
      getRadius: 6,
      radiusUnits: "pixels",
      getFillColor: PLACE_WHITE,
      stroked: true,
      getLineColor: PLACE_NAVY,
      getLineWidth: 2.5,
      lineWidthUnits: "pixels",
    }),
  ];
}
// #endregion place-marker

// --------------------------------------------------------------------------
// Axes and scale bar
// --------------------------------------------------------------------------

const DEGREE_STEPS = [0.00001, 0.00002, 0.00005, 0.0001, 0.0002, 0.0005, 0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 30];

function degreeTicks(lo, hi, maxTicks) {
  const step = DEGREE_STEPS.find((s) => (hi - lo) / s <= maxTicks) ?? 30;
  const decimals = Math.max(0, Math.ceil(-Math.log10(step) - 1e-9));
  const ticks = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) ticks.push(+v.toFixed(decimals + 2));
  return { ticks, decimals };
}

const fmtLon = (v, d) => `${Math.abs(v).toFixed(d)}°${v < 0 ? "W" : "E"}`;
const fmtLat = (v, d) => `${Math.abs(v).toFixed(d)}°${v < 0 ? "S" : "N"}`;

/**
 * Size the latitude axes (--axis-w) for their longest label at the deepest
 * zoom ("85.00000°N" / "85.00000°S", digits are tabular), measured with the
 * page's font once it has loaded, so no browser or font setting cuts it off.
 */
export async function fitLatitudeAxis() {
  const decimals = Math.ceil(-Math.log10(DEGREE_STEPS[0]) - 1e-9);
  const axis = document.createElement("div");
  axis.className = "axis axis-left";
  axis.style.cssText = "position: absolute; left: -9999px; top: 0; visibility: hidden; overflow: visible";
  axis.innerHTML = [85, -85].map((v) => `<span class="tick" style="position: static; display: block; transform: none">${fmtLat(v, decimals)}</span>`).join("");
  document.body.append(axis);
  const ticks = [...axis.children];
  try {
    await document.fonts?.load(getComputedStyle(ticks[0]).font, ticks[0].textContent + ticks[1].textContent);
  } catch {
    // measure with whatever font is there
  }
  const w = Math.max(...ticks.map((t) => t.getBoundingClientRect().width)); // with the tick's padding
  axis.remove();
  if (w > 0) document.documentElement.style.setProperty("--axis-w", `${Math.ceil(w) + 6}px`); // + the axis border and slack
}

function niceLength(maxM) {
  const exp = 10 ** Math.floor(Math.log10(maxM));
  return [5, 2, 1].map((m) => m * exp).find((l) => l <= maxM);
}

// #region map-label
/**
 * Name a map for assistive technology. deck.gl makes its canvas a tab stop (arrow keys pan,
 * + and - zoom); as MapLibre does, it is announced as a "map" region named by what it shows.
 */
export function labelMap(parent, what, place) {
  const canvas = parent.querySelector("canvas");
  if (!canvas) return;
  const label = `${what || "No image"}${place ? `, ${place.name}` : ""}. Arrow keys pan, plus and minus zoom.`;
  if (canvas.getAttribute("aria-label") === label) return;
  canvas.setAttribute("role", "region");
  canvas.setAttribute("aria-roledescription", "map");
  canvas.setAttribute("aria-label", label);
}
// #endregion map-label

// #region map-chrome
/**
 * Longitude / latitude axes and the scale bar of one map frame:
 * .axis-left, .axis-bottom and .scalebar elements inside `frame`.
 */
export class MapChrome {
  constructor(frame, catalog, { tickSpacing = [100, 56] } = {}) {
    this.catalog = catalog;
    this.left = frame.querySelector(".axis-left");
    this.bottom = frame.querySelector(".axis-bottom");
    this.scalebar = frame.querySelector(".scalebar");
    this.tickSpacing = tickSpacing;
    this.key = "";
  }

  update(vs, w, h) {
    const c = this.catalog;
    const s = 2 ** vs.zoom;
    const [tx, ty] = vs.target;
    const key = [tx, ty, vs.zoom, w, h].join();
    if (key === this.key) return;
    this.key = key;

    if (this.bottom) {
      const x0 = tx - w / 2 / s,
        x1 = tx + w / 2 / s;
      const { ticks, decimals } = degreeTicks(c.worldToLon(x0), c.worldToLon(x1), Math.max(2, Math.floor(w / this.tickSpacing[0])));
      const half = 4 + 3.3 * (decimals + 5); // ~half a label's width (px), to skip clipped labels
      this.bottom.innerHTML = ticks
        .map((lon) => [lon, w / 2 + (c.lonLatToWorld(lon, 0)[0] - tx) * s])
        .filter(([, px]) => px >= half && px <= w - half)
        .map(([lon, px]) => `<span class="tick" style="left:${px.toFixed(1)}px">${fmtLon(lon, decimals)}</span>`)
        .join("");
    }
    if (this.left) {
      const y0 = ty - h / 2 / s,
        y1 = ty + h / 2 / s;
      const { ticks, decimals } = degreeTicks(c.worldToLat(y0), c.worldToLat(y1), Math.max(2, Math.floor(h / this.tickSpacing[1])));
      this.left.innerHTML = ticks
        .map((lat) => [lat, h / 2 - (c.latToWorldY(lat) - ty) * s])
        .filter(([, py]) => py >= 7 && py <= h - 7)
        .map(([lat, py]) => `<span class="tick" style="top:${py.toFixed(1)}px">${fmtLat(lat, decimals)}</span>`)
        .join("");
    }
    if (this.scalebar) {
      const mPerPx = c.groundScale(ty) / s; // ground meters per screen pixel
      const len = niceLength((w / 5) * mPerPx);
      const [value, unit] = len >= 1000 ? [len / 1000, "km"] : [len, "m"];
      const barLength = (len / mPerPx).toFixed(1);
      this.scalebar.innerHTML = `
        <div class="scale" style="width:${barLength}px">
          <div class="ticks">
            <span>0</span>
            <span>${value}</span>
          </div>
          <div class="bar"></div>
        </div>
        <span class="unit">${unit}</span>
      `.trim();
    }
  }
}
// #endregion map-chrome

// --------------------------------------------------------------------------
// Title block and colorbar / legend
// --------------------------------------------------------------------------

const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[ch]);

const LINK_LABELS = { info: "More info", data: "Data access" };

/** The product's "More info" and "Data access" links (new tab). */
function linksHTML(links) {
  const a = Object.entries(LINK_LABELS)
    .filter(([k]) => links?.[k])
    .map(([k, label]) => `<a href="${esc(links[k])}" target="_blank" rel="noopener">${label}</a>`);
  return a.length ? `<span class="title-links">${a.join("")}</span>` : "";
}

/**
 * Title, then the selected time and the product's links on one line (the links
 * at a fixed offset), and the native-resolution line. Compact (grid slots): the
 * time and subtitle on one line, no links. Otherwise the subtitle goes with the
 * source, in keyHTML.
 */
export function titleHTML(p, { tag = "", compact = false, time = "", t = null, native: inView = null } = {}) {
  // `native`: the resolution of what is in view (slot.nativeLabel()), when the source says.
  const native = inView || (t && p.native_by_time?.[t]) || p.native;
  let subHTML = "";
  if (compact) {
    const sub = [time, p.subtitle].filter(Boolean).join(" · ");
    if (sub) subHTML = `<div class="subtitle compact" title="${esc(sub)}">${esc(sub.split("\n")[0])}</div>`;
  } else {
    const links = linksHTML(p.links);
    if (time || links) subHTML = `<div class="title-meta"><span class="title-time">${esc(time)}</span>${links}</div>`;
  }
  return `
    <div class="title-row">${tag}<h2 class="title">${esc(p.title || p.menu_title)}</h2></div>
    ${subHTML}
    ${native ? `<div class="view-line">Native resolution: ${esc(native)}</div>` : ""}`;
}

function linearTicks(lo, hi, n = 5) {
  const raw = (hi - lo) / n;
  const exp = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * exp).find((s) => s >= raw);
  const ticks = [];
  for (let v = Math.ceil(lo / step - 1e-9) * step; v <= hi + 1e-9 * step; v += step) ticks.push(v);
  const decimals = Math.max(0, Math.ceil(-Math.log10(step) - 1e-9) + (step / exp === 2.5 ? 1 : 0));
  return ticks.map((v) => [v, v.toFixed(decimals)]);
}

function logTicks(lo, hi) {
  const ticks = [];
  for (let e = Math.floor(Math.log10(lo)); e <= Math.ceil(Math.log10(hi)); e++)
    for (const m of [1, 2, 5]) {
      const v = m * 10 ** e;
      if (v >= lo * (1 - 1e-9) && v <= hi * (1 + 1e-9)) ticks.push([v, String(+v.toPrecision(3))]);
    }
  return ticks;
}

/** An extend arrow (under: pointing left, over: right), outlined like the ramp, open where it joins it. */
function extArrow(side, color) {
  const d = side === "over" ? "M0 0.5 L11.5 7 L0 13.5" : "M12 0.5 L0.5 7 L12 13.5";
  return `<svg class="cb-ext ${side}" viewBox="0 0 12 14" width="12" height="14" aria-hidden="true">
    <path d="${d}" fill="${esc(color)}" stroke="#000" stroke-width="1" stroke-linejoin="miter" /></svg>`;
}

function colorbarHTML(cb, edit = null) {
  const log = cb.scale === "log";
  const f = (v) => (log ? Math.log(v / cb.vmin) / Math.log(cb.vmax / cb.vmin) : (v - cb.vmin) / (cb.vmax - cb.vmin));
  const ticks = cb.ticks
    ? cb.ticks.map((v) => [v, String(+v.toPrecision(4))])
    : log
      ? logTicks(cb.vmin, cb.vmax)
      : linearTicks(cb.vmin, cb.vmax);
  const stops = cb.colors.map((c, i) => `${c} ${((i / (cb.colors.length - 1)) * 100).toFixed(2)}%`).join(",");
  const under = ["min", "both"].includes(cb.extend);
  const over = ["max", "both"].includes(cb.extend);
  // `edit`: the map's id for the color editor (colors-ui.js), which this button opens
  const btn =
    edit != null
      ? `<button type="button" class="cb-edit" data-cb-edit="${esc(edit)}" aria-haspopup="dialog" title="Change the palette or range (in your browser)"><span aria-hidden="true">🎨</span> Colors</button>`
      : "";
  return `
    <div class="colorbar">
      <div class="cb-label"><span>${esc(cb.label)}</span>${btn}</div>
      <div class="cb-bar">
        ${under ? extArrow("under", cb.under) : ""}
        <span class="cb-ramp" style="background:linear-gradient(to right,${stops})"></span>
        ${over ? extArrow("over", cb.over) : ""}
      </div>
      <div class="cb-ticks">${ticks
        .map(([v, label]) => `<span style="left:${(f(v) * 100).toFixed(2)}%">${esc(label)}</span>`)
        .join("")}</div>
    </div>`;
}

function legendHTML(lg) {
  return `
    <div class="legend">
      ${lg.title ? `<div class="lg-title">${esc(lg.title)}</div>` : ""}
      <div class="lg-entries" style="--ncol:${lg.ncol || 1}">${lg.entries
        .map((e) => `<span class="lg-entry"><span class="swatch" style="background:${e.color}"></span>${esc(e.label)}</span>`)
        .join("")}</div>
    </div>`;
}

// #region key-html
/**
 * A product's credits as HTML. A source read from several collections names the versions drawn
 * at "{version}" (`versions`, from slot.versions()): "V1", "provisional" in bold (data not yet
 * final), "V1 + provisional" when the view mixes them; all of them, with a slash, until known.
 */
function creditsHTML(p, catalog, versions) {
  const credits = [p.source, ...catalog.attributions(p)].filter(Boolean).join(". ");
  if (!credits.includes("{version}")) return esc(credits);
  const all = Object.values(p.time?.availability?.versions ?? {});
  const shown = versions?.length ? versions : all;
  const label = (v) => (/provisional|beta/i.test(v) ? `<strong>${esc(v)}</strong>` : esc(v));
  const html = shown.map(label).join(versions?.length ? " + " : " / ");
  return credits
    .split("{version}")
    .map(esc)
    .join(`<span class="source-version" title="Collection of the acquisitions shown">${html}</span>`);
}

/**
 * Colorbar or legend, plus the source block: the product's description (bands, units) and credits.
 * `colors`: the selection's colors (colors.js style), drawn in the colorbar; `edit`: the map's id,
 * for a "Colors" button that opens the color editor (colorbars only).
 */
export function keyHTML(p, catalog, { tag = "", source = true, versions = null, colors = null, edit = null } = {}) {
  const parts = [];
  const cb = catalog.colorbar(p);
  if (cb) parts.push(colorbarHTML(colors ? styledColorbar(p, colors) : cb, recolorable(p) ? edit : null));
  if (p.legend) parts.push(legendHTML(p.legend));
  if (p.key_note) parts.push(`<div class="key-note">${esc(p.key_note)}</div>`);
  // Where the scene footprints are known (STAC / CMR searches), the map tells apart three kinds of
  // empty areas (tiles.js FootprintLayer, the background, failed tiles' hatching).
  if (["stac", "cmr"].includes(p.time?.availability?.type))
    parts.push(`<div class="empty-key">
      <span><i class="ek-swatch ek-scene"></i>No data in scene (clouds, water, fill)</span>
      <span><i class="ek-swatch ek-none"></i>No scene</span>
      <span><i class="ek-swatch ek-failed"></i>Failed to load</span></div>`);
  const credits = creditsHTML(p, catalog, versions);
  const lines = [p.subtitle && `<div class="source-detail">${esc(p.subtitle)}</div>`, credits && `<div>Source: ${credits}</div>`];
  if (source && (p.subtitle || credits)) parts.push(`<div class="source">${lines.filter(Boolean).join("")}</div>`);
  return parts.length ? `${tag}<div class="key-body">${parts.join("")}</div>` : "";
}
// #endregion key-html
