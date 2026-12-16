// One map's selection: a product and its time (timestep, optional end of a
// window, options, filters), plus what is known about the area in view: the
// timesteps with data there, and whether the product can be shown at all
// (credentials, cloud, coverage, zoom). Used by every map: viewer A and B,
// grid slots, the animation.
//
// Selection: {id, t, t2, o: {option: value}, f: {filter: value}, auto, c}
//   t:    timestep key, or null with auto = true: the latest with data in view
//   t2:   end of a window (key), or null
//   c:    colors (colors.js style: palette, range...), or null for the product's own
// A new selection follows the latest timestep with data in view.
// URL form (encodeSel / decodeSel): "<id>@<t>..<t2>;px=median;cc=30;cm=viridis;cr=20,35"; no
// time (or "@latest", from older links): the latest.

import { decodeStyle, encodeStyle, normalizeStyle, STYLE_KEYS } from "./colors.js";
import { requirement } from "./env.js";
import { applyFilters, availability, dayRange, daysBetween, dayOf, footprints, interval, keyLabel } from "./time.js";
import { zoneFor } from "./tz.js";

const C = 2 * Math.PI * 6378137;
/** Slippy-map zoom (256 px tiles) of a world zoom (2^zoom px per Web Mercator meter). */
export const slippyZoom = (worldZoom) => worldZoom + Math.log2(C / 256);

/** Whether the product's coverage misses a lon / lat box [w, s, e, n] (false if either is unknown). */
export function coverageMiss(p, bbox) {
  const cov = p?.coverage;
  if (!cov || !bbox) return false;
  const [w, s, e, n] = bbox;
  const [cw, cs, ce, cn] = cov.bbox;
  return e < cw || w > ce || n < cs || s > cn;
}

// #region selection
export function newSel(catalog, id) {
  const p = catalog.get(id);
  return { id: p ? id : null, t: null, t2: null, o: defaultOptions(p), f: defaultFilters(p), auto: true, c: null };
}

export function defaultOptions(p) {
  return Object.fromEntries((p?.time?.window?.options ?? []).map((o) => [o.id, o.default]));
}

export function defaultFilters(p) {
  return Object.fromEntries((p?.time?.filters ?? []).map((f) => [f.id, f.default]));
}

/** "<id>@<t>..<t2>;opt=value;filter=value" (only what differs from the defaults). */
export function encodeSel(catalog, s) {
  if (!s?.id) return "";
  const p = catalog.get(s.id);
  let out = s.id;
  if (!s.auto && s.t) out += `@${s.t}${s.t2 ? `..${s.t2}` : ""}`;
  const extra = [];
  const o = defaultOptions(p);
  const f = defaultFilters(p);
  for (const [k, v] of Object.entries(s.o ?? {})) if (v !== o[k]) extra.push(`${k}=${v}`);
  for (const [k, v] of Object.entries(s.f ?? {})) if (v !== f[k]) extra.push(`${k}=${v}`);
  extra.push(...encodeStyle(p, s.c));
  return extra.length ? `${out};${extra.join(";")}` : out;
}

export function decodeSel(catalog, str) {
  if (!str) return newSel(catalog, null);
  const [head, ...extra] = str.split(";");
  const [id, time] = head.split("@");
  const s = newSel(catalog, id);
  if (!s.id) return s;
  const p = catalog.get(s.id);
  // (an "@<view>" suffix from older links is not a time)
  if (time === "latest" && p.time) Object.assign(s, { t: null, t2: null, o: defaultOptions(p), f: defaultFilters(p), auto: true });
  else if (time && /^\d{4}/.test(time) && p.time) {
    const [t, t2] = time.split("..");
    Object.assign(s, { t, t2: p.time.window ? t2 || null : null, o: defaultOptions(p), f: defaultFilters(p), auto: false });
  }
  const colors = {};
  for (const kv of extra) {
    const [k, v] = kv.split("=");
    if (k in s.o) s.o[k] = v;
    else if (k in s.f) s.f[k] = Number(v);
    else if (STYLE_KEYS.has(k)) colors[k] = v;
  }
  s.c = decodeStyle(p, colors);
  return s;
}
// #endregion selection

// #region slot
export class Slot {
  /** onChange(): the selection, timesteps or status changed (re-render). */
  constructor(catalog, { onChange } = {}) {
    this.catalog = catalog;
    this.onChange = onChange;
    this.sel = newSel(catalog, null);
    this.bbox = null; // lon / lat of the view
    this.zoom = null; // slippy zoom of the view
    this.raw = null; // Steps over the view (unfiltered)
    this.steps = null; // ... after the filters
    this.loadingSteps = false;
    this.stepsError = null;
    this.timer = null;
    this.request = 0;
  }

  get product() {
    return this.catalog.get(this.sel.id);
  }

  get time() {
    return this.product?.time ?? null;
  }

  /** Whether the timesteps have times of day (hourly, or by acquisition time). */
  get subDaily() {
    const step = this.time?.step;
    return step === "hour" || step === "time";
  }

  /** The time zone to show times of day in (tz.js; the view's center): null for UTC. */
  get tz() {
    return this.subDaily ? zoneFor(this.bbox) : null;
  }

  /**
   * Select a product. Within a dataset (same time spec), the time selection is
   * kept, so switching e.g. true color -> false color keeps the date.
   */
  select(id, keepTime = true) {
    const prev = this.product;
    const p = this.catalog.get(id);
    const same = keepTime && prev && p && prev.dataset === p.dataset && JSON.stringify(prev.time) === JSON.stringify(p.time);
    // (colors are the product's own again: another product has another colorbar)
    this.sel = same ? { ...this.sel, id: p.id, c: null } : newSel(this.catalog, id);
    if (!same) {
      this.raw = this.steps = null;
      this.stepsError = null;
    }
    this.refresh(0);
    this.onChange?.();
  }

  setSel(sel) {
    const prev = this.product;
    this.sel = { c: null, ...sel };
    if (!prev || prev.dataset !== this.product?.dataset) this.raw = this.steps = null;
    this.refresh(0);
    this.onChange?.();
  }

  /** Change the time selection: {t, t2, o, f} (any of them); a t turns auto off. */
  setTime(patch) {
    const s = { ...this.sel, ...patch };
    if ("t" in patch) s.auto = patch.t == null;
    if (patch.o) s.o = { ...this.sel.o, ...patch.o };
    if (patch.f) s.f = { ...this.sel.f, ...patch.f };
    if (s.t2 && s.t && s.t2 < s.t) s.t2 = null;
    this.sel = s;
    if (patch.f && this.raw) this.steps = applyFilters(this.raw, this.time, this.sel.f);
    this.resolve();
    this.onChange?.();
  }

  /** Change the colors (colors.js style; null: the product's own). */
  setColors(style) {
    this.sel = { ...this.sel, c: normalizeStyle(this.product, style) };
    this.onChange?.();
  }

  /** Step to the previous / next timestep with data in view. */
  step(d) {
    if (!this.steps) return;
    const k = this.steps.neighbor(this.sel.t, d);
    if (k) this.setTime({ t: k, t2: this.sel.t2 ? shiftWindow(this.sel, k, this.time.step) : null });
  }

  /** The view changed: [w, s, e, n] degrees, slippy zoom. Timesteps are re-listed after a pause. */
  setView(bbox, zoom) {
    const moved = !this.bbox || bbox.some((v, i) => Math.abs(v - this.bbox[i]) > 1e-9);
    this.bbox = bbox;
    this.zoom = zoom;
    if (moved) this.refresh(400);
  }

  refresh(delay) {
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.load(), delay);
  }

  /** List the timesteps over the view (if the product can be shown here). */
  async load() {
    const p = this.product;
    if (!p?.time || !this.bbox || this.blocker()) return;
    const req = ++this.request;
    this.loadingSteps = true;
    this.stepsError = null;
    this.onChange?.();
    try {
      const raw = await availability(this.catalog, p, this.bbox);
      if (req !== this.request || this.product !== p) return;
      this.raw = raw;
      this.steps = applyFilters(raw, p.time, this.sel.f);
    } catch (err) {
      if (req !== this.request) return;
      console.warn(`${p.id}: could not list timesteps`, err);
      this.stepsError = err.message;
    }
    this.loadingSteps = false;
    this.resolve();
    this.onChange?.();
  }

  /** In auto mode, follow the latest timestep. */
  resolve() {
    if (this.sel.auto && this.steps) {
      const t = this.steps.latest();
      if (t !== this.sel.t) this.sel = { ...this.sel, t, t2: null };
    }
  }

  // #region slot-blocker
  /** Why the product cannot be drawn here, before any timestep question (or null). */
  blocker() {
    const p = this.product;
    if (!p) return null;
    const req = requirement(p);
    if (!req.ok) return { kind: req.kind, credential: req.credential, message: req.message };
    if (coverageMiss(p, this.bbox)) return { kind: "outside", message: `Dataset unavailable here: it covers ${p.coverage.name}.` };
    if (p.min_zoom != null && this.zoom != null && this.zoom < p.min_zoom - 0.5)
      return { kind: "zoom", message: "Zoom in to view this dataset (too much data at this scale)." };
    return null;
  }
  // #endregion slot-blocker

  /**
   * What the map should say instead of (or while) drawing:
   * {kind, message} or null when the image can be drawn.
   */
  status() {
    const p = this.product;
    if (!p) return null;
    const b = this.blocker();
    if (b) return b;
    if (!p.time) return null;
    if (this.stepsError) return { kind: "error", message: `Could not list the available dates: ${this.stepsError}` };
    if (!this.steps) return { kind: "loading", message: "Finding imagery for this area…" };
    // #region filter-messages
    // With filters (e.g. max cloud cover), the messages say whether they are why (and how to see more).
    const filters = this.filterText();
    if (!this.sel.t)
      return {
        kind: "empty",
        message: this.raw?.size
          ? `No imagery in view at or below ${filters}. Raise ${this.filterLabels()} to see more dates.`
          : `Timestep not available: no imagery for this area${filters ? ", at any " + this.filterNouns() : ""}.`,
      };
    if (!this.sel.t2 && !this.steps.has(this.sel.t) && this.time.availability.type !== "list") {
      const when = keyLabel(this.sel.t, this.time.step, { tz: this.tz });
      if (filters && this.raw?.has(this.sel.t))
        return {
          kind: "missing",
          message: `Timestep not available at the current ${this.filterNouns()}: the imagery for ${when} in view is above ${filters}. Raise ${this.filterLabels()} to show it.`,
        };
      return { kind: "missing", message: `Timestep not available here: no imagery for ${when} in view${filters ? `, at any ${this.filterNouns()}` : ""}.` };
    }
    return null;
  }

  /** The product's filters that are set below their maximum ("max" filters): [{f, v}]. */
  activeFilters() {
    return (this.time?.filters ?? []).filter((f) => f.type === "max" && this.sel.f[f.id] != null && this.sel.f[f.id] < f.max).map((f) => ({ f, v: this.sel.f[f.id] }));
  }

  /** "10% cloud cover" (the active filters, joined), or "" when none is. */
  filterText() {
    return this.activeFilters()
      .map(({ f, v }) => `${v}${f.unit} ${filterNoun(f)}`)
      .join(" and ");
  }

  /** "cloud cover" */
  filterNouns() {
    return this.activeFilters()
      .map(({ f }) => filterNoun(f))
      .join(" and ");
  }

  /** "Max cloud cover" (the controls' labels) */
  filterLabels() {
    return this.activeFilters()
      .map(({ f }) => f.label)
      .join(" and ");
  }
  // #endregion filter-messages

  /** The time context the layers need (for the selection, or another timestep), or null. */
  ctx(t = this.sel.t, t2 = t === this.sel.t ? this.sel.t2 : null) {
    const p = this.product;
    if (!p?.time) return null;
    const { o, f } = this.sel;
    if (!t) return null;
    const step = p.time.step;
    const params = this.steps?.params?.(t) ?? {};
    const [start, end] = interval(t, t2, step);
    return {
      t,
      t2,
      step,
      start,
      end,
      params,
      options: o,
      filters: f,
      key: [t, t2 ?? "", ...Object.values(o), ...Object.values(f)].join("|"),
      footprints: this.footprints(t, t2),
    };
  }

  /** The footprints of the scenes drawn for t (to t2), when the source gives them (time.js footprints()); memoized. */
  footprints(t, t2) {
    const memo = `${t}|${t2 ?? ""}|${JSON.stringify(this.sel.f)}`;
    if (this.fp?.steps !== this.raw || this.fp.memo !== memo) {
      const keys = t2 ? (this.raw?.between?.(t, t2) ?? []) : [t];
      this.fp = { steps: this.raw, memo, rings: this.raw ? footprints(this.raw, keys, this.product.time, this.sel.f) : null };
    }
    return this.fp.rings;
  }

  /** Short text for titles: "18 Sep 2026" / "1 Jun 2026 to 31 Aug 2026 (median)" / "2023, flown 14 Aug – 2 Sep 2023 (CT)". */
  timeLabel() {
    const p = this.product;
    const { t, t2, o } = this.sel;
    if (!p?.time || !t) return "";
    const step = p.time.step;
    if (!t2) return this.stepLabel(t);
    const px = p.time.window?.options?.find((x) => x.id === "px");
    const how = px ? px.choices.find((c) => c.value === o.px)?.label.toLowerCase() : "";
    return `${keyLabel(t, step, { tz: this.tz })} to ${keyLabel(t2, step, { tz: this.tz })}${how ? ` (${how} pixel)` : ""}`;
  }

  /** One timestep's title: its label, and for years / months when the scenes in view were acquired ("2023, flown 5 Jul 2023 (CT)"). */
  stepLabel(t) {
    const lab = this.steps?.label?.(t, this.tz) ?? keyLabel(t, this.product.time.step, { tz: this.tz });
    const acq = this.steps?.get?.(t)?.acquired;
    if (!acq) return lab;
    const parts = acq.regions ? acq.regions.map((r) => `${dayRange(r.first, r.last)} (${r.region})`) : [dayRange(acq.first, acq.last)];
    return `${lab}, flown ${parts.join("; ")}`;
  }

  /**
   * For a product read from several collections (availability `versions`, e.g. NISAR V1 and
   * provisional): the version labels of the acquisitions drawn for `t` (to `t2`), in order of
   * preference; null when that is not known yet (or the product has one collection).
   */
  versions(t = this.sel.t, t2 = t === this.sel.t ? this.sel.t2 : null) {
    const labels = this.time?.availability?.versions;
    if (!labels || !t || !this.raw) return null;
    const keys = t2 ? (this.raw.between?.(t, t2) ?? []) : [t];
    const seen = new Set(keys.flatMap((k) => (this.raw.get(k)?.items ?? []).map((i) => i.version)).filter(Boolean));
    return seen.size ? Object.values(labels).filter((v) => seen.has(v)) : null;
  }

  /** The resolution of the selected (or `t`'s) year's / month's acquisitions in view ("0.3 m", "0.6 m (MA), 0.3 m (CT)"), or null. */
  nativeLabel(t = this.sel.t) {
    const { t2 } = this.sel;
    const acq = !t2 && t ? this.steps?.get?.(t)?.acquired : null;
    if (!acq?.gsd?.length) return null;
    const m = (gsd) => gsd.map((g) => `${+g.toFixed(2)} m`).join("-");
    const per = acq.regions?.filter((r) => r.gsd.length) ?? [];
    if (per.length > 1 && new Set(per.map((r) => m(r.gsd))).size > 1) return per.map((r) => `${m(r.gsd)} (${r.region})`).join(", ");
    return m(acq.gsd);
  }
}
// #endregion slot

/** What a filter limits: "Max cloud cover" -> "cloud cover". */
const filterNoun = (f) => f.label.replace(/^max(imum)?\s+/i, "").toLowerCase();

/** A window moved to start at `t`, keeping its length. */
function shiftWindow(sel, t, step) {
  if (!sel.t2 || !sel.t || step !== "day") return null;
  const d = new Date(`${dayOf(t)}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + daysBetween(sel.t, sel.t2, step));
  return d.toISOString().slice(0, 10);
}
