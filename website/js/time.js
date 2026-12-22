// Timesteps: their keys, and which ones have data over the area in view.
//
// A product's `time` spec (scripts/common/web.py time_spec) gives the step
// and where the list of timesteps comes from. Keys are strings by step:
//   year "2023", month "2026-07", day "2026-07-20",
//   hour / time "2026-07-20T14:00Z" (UTC).
// availability() returns, for a product and a lon / lat box, a Steps object
// (or HourlySteps for an every-hour list): the sorted keys with data there,
// with per-timestep URL parameters and image properties (e.g. cloud cover,
// for the filters).

import { credential, env } from "./env.js";
import { localDay, localDayRange, localTime } from "./tz.js";

// --------------------------------------------------------------------------
// Keys
// --------------------------------------------------------------------------

const pad = (n, w = 2) => String(n).padStart(w, "0");
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

// #region time-keys
/** Start of a timestep (UTC Date). */
export function keyStart(key, step) {
  if (step === "year") return new Date(Date.UTC(+key, 0, 1));
  if (step === "month") return new Date(Date.UTC(+key.slice(0, 4), +key.slice(5, 7) - 1, 1));
  if (step === "day") return new Date(`${key}T00:00:00Z`);
  return new Date(key.replace("Z", ":00Z"));
}

/** End of a timestep (exclusive). */
export function keyEnd(key, step) {
  const d = keyStart(key, step);
  if (step === "year") d.setUTCFullYear(d.getUTCFullYear() + 1);
  else if (step === "month") d.setUTCMonth(d.getUTCMonth() + 1);
  else if (step === "day") d.setUTCDate(d.getUTCDate() + 1);
  else if (step === "hour") d.setUTCHours(d.getUTCHours() + 1);
  else d.setUTCMinutes(d.getUTCMinutes() + 1);
  return d;
}

/** Key of the timestep containing a Date. */
export function dateKey(d, step) {
  const y = d.getUTCFullYear();
  if (step === "year") return String(y);
  const m = `${y}-${pad(d.getUTCMonth() + 1)}`;
  if (step === "month") return m;
  const day = `${m}-${pad(d.getUTCDate())}`;
  if (step === "day") return day;
  return `${day}T${pad(d.getUTCHours())}:${step === "hour" ? "00" : pad(d.getUTCMinutes())}Z`;
}

/** Key of an ISO datetime string (e.g. a STAC item's). */
export const isoKey = (iso, step) => dateKey(new Date(iso), step);

/** Day ("YYYY-MM-DD") of a key with a day. */
export const dayOf = (key) => key.slice(0, 10);

/**
 * Readable timestep, e.g. "18 Sep 2026", "July 2026", "20 Jul 2026, 14:00 UTC"; with a time zone
 * `tz` (tz.js), times of day are local: "20 Jul 2026, 10:00 EDT".
 */
export function keyLabel(key, step, { short = false, tz = null } = {}) {
  if (!key) return "";
  if (tz && key.length > 10) {
    const d = keyStart(key, step);
    return `${keyLabel(localDay(d, tz), "day")}, ${localTime(d, tz)}`;
  }
  if (step === "year") return key;
  const y = key.slice(0, 4);
  const mo = +key.slice(5, 7) - 1;
  if (step === "month") return `${short ? MONTHS[mo].slice(0, 3) : MONTHS[mo]} ${y}`;
  const day = `${+key.slice(8, 10)} ${MONTHS[mo].slice(0, 3)} ${y}`;
  if (step === "day") return day;
  return `${day}, ${key.slice(11, 16)} UTC`;
}

/** The interval of a timestep or window as ISO strings [start, end). */
export function interval(t, t2, step) {
  return [keyStart(t, step).toISOString(), keyEnd(t2 ?? t, step).toISOString()];
}

/** Days between the starts of two keys. */
export const daysBetween = (a, b, step) => (keyStart(b, step) - keyStart(a, step)) / 86400e3;
// #endregion time-keys

// --------------------------------------------------------------------------
// Sets of timesteps
// --------------------------------------------------------------------------

// #region steps
/** A sorted set of timesteps: {key, label?, params?, items?: [properties]}. */
export class Steps {
  constructor(step, entries) {
    this.step = step;
    this.map = new Map(entries.map((e) => [e.key, e]));
    this.keys = [...this.map.keys()].sort();
    this.dayset = new Set(this.keys.map((k) => k.slice(0, 10)));
    this.monthset = new Set(this.keys.map((k) => k.slice(0, 7)));
  }

  get size() {
    return this.keys.length;
  }

  get(key) {
    return this.map.get(key) ?? null;
  }

  has(key) {
    return this.map.has(key);
  }

  latest() {
    return this.keys.at(-1) ?? null;
  }

  first() {
    return this.keys[0] ?? null;
  }

  /** Nearest timestep before (d < 0) or after (d > 0) `key` (which need not be in the set). */
  neighbor(key, d) {
    if (!key) return d < 0 ? this.latest() : null;
    const i = lowerBound(this.keys, key);
    if (d < 0) return this.keys[i - 1] ?? null;
    return this.keys[this.keys[i] === key ? i + 1 : i] ?? null;
  }

  /** Timesteps in [a, b] (keys). */
  between(a, b) {
    return this.keys.slice(lowerBound(this.keys, a), lowerBound(this.keys, b + "￿"));
  }

  /** Whether a day has timesteps (with a time zone `tz`: a local day). */
  hasDay(day, tz = null) {
    return tz && this.keys[0]?.length > 10 ? this.localDays(tz).has(day) : this.dayset.has(day);
  }

  hasMonth(month) {
    return this.monthset.has(month);
  }

  /** Timesteps on a day (with a time zone `tz`: a local day). */
  inDay(day, tz = null) {
    return tz && this.keys[0]?.length > 10 ? (this.localDays(tz).get(day) ?? []) : this.between(day, day);
  }

  /** Local day -> its timesteps, in a time zone (memoized). */
  localDays(tz) {
    if (this.local?.tz !== tz) {
      const days = new Map();
      for (const k of this.keys) {
        const d = localDay(keyStart(k, this.step), tz);
        if (!days.has(d)) days.set(d, []);
        days.get(d).push(k);
      }
      this.local = { tz, days };
    }
    return this.local.days;
  }

  /** The timesteps whose entry passes `fn`. */
  filter(fn) {
    return new Steps(this.step, [...this.map.values()].filter(fn));
  }

  label(key, tz = null) {
    return this.map.get(key)?.label ?? keyLabel(key, this.step, { tz });
  }

  params(key) {
    return this.map.get(key)?.params ?? {};
  }
}

/**
 * When a year's or month's items were acquired: {first, last, gsd: [m...], regions: [{region,
 * first, last, gsd}]} (days "YYYY-MM-DD"; regions only when the spec names a region property).
 */
function acquired(items, a) {
  const summarize = (list) => {
    const days = list.map((i) => i.datetime.slice(0, 10)).sort();
    // (rounded to cm: items carry e.g. 0.6 and 0.6000000000000001)
    const gsd = a.gsd ? [...new Set(list.map((i) => i[a.gsd]).filter((v) => v != null).map((v) => Math.round(v * 100) / 100))].sort((x, y) => x - y) : [];
    return { first: days[0], last: days.at(-1), gsd };
  };
  const out = summarize(items);
  if (a.region) {
    const by = new Map();
    for (const i of items) {
      const r = i[a.region] ?? "?";
      if (!by.has(r)) by.set(r, []);
      by.get(r).push(i);
    }
    out.regions = [...by].map(([region, list]) => ({ region: String(region).toUpperCase(), ...summarize(list) })).sort((x, y) => x.region.localeCompare(y.region));
  }
  return out;
}

/** "14 Aug 2023", "14 Aug – 2 Sep 2023" or "28 Dec 2022 – 3 Jan 2023". */
export function dayRange(first, last) {
  if (first === last) return keyLabel(first, "day");
  const [a, b] = [keyLabel(first, "day"), keyLabel(last, "day")];
  return first.slice(0, 4) === last.slice(0, 4) ? `${a.slice(0, -5)} – ${b}` : `${a} – ${b}`;
}

// #region prefer-granules
// NISAR L2 product names: ..._GCOV_{cycle}_{track}_{A|D}_{frame}_{mode}_{pol}_{obs}_{start}_{end}_{crid}_..._{counter}
const NISAR_NAME = /^NISAR_L2_[A-Z]+_GCOV_\d{3}_(\d{3})_([AD])_(\d{3})_\w{4}_\w{4}_\w_(\d{8}T\d{6})_\d{8}T\d{6}_\w+_(\d{3})$/;

/** [what a granule shows, its product counter]: the same key is the same acquisition. */
function acquisitionOf(name) {
  const m = NISAR_NAME.exec(name);
  return m ? [`${m[1]}_${m[2]}_${m[3]}_${m[4]}`, +m[5]] : [name, 0];
}

const entriesReprocessed = (groups) => [...groups.values()].some((g) => g.items.some((i) => acquisitionOf(i.granule)[1] > 1));

/** One item per acquisition: the earliest collection in `ids`, then the highest counter (tiler granules.py prefer()). */
function preferGranules(items, ids) {
  const rank = (i) => [ids.indexOf(i.collection) < 0 ? ids.length : ids.indexOf(i.collection), -acquisitionOf(i.granule)[1]];
  const worse = (x, y) => {
    const [a, b] = [rank(x), rank(y)];
    return a[0] - b[0] || a[1] - b[1];
  };
  const best = new Map();
  for (const i of items) {
    const k = acquisitionOf(i.granule)[0];
    const cur = best.get(k);
    if (!cur || worse(i, cur) < 0) best.set(k, i);
  }
  return [...best.values()];
}
// #endregion prefer-granules

function lowerBound(arr, x) {
  let lo = 0;
  let hi = arr.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (arr[mid] < x) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

/** Every hour from `start` to `end` (Dates, whole hours), without listing them. */
export class HourlySteps {
  constructor(start, end) {
    this.step = "hour";
    this.start = start;
    this.end = end;
    this.size = Math.floor((end - start) / 3600e3) + 1;
  }

  key(d) {
    return dateKey(d, "hour");
  }

  has(key) {
    if (!/T\d\d:00Z$/.test(key)) return false;
    const d = keyStart(key, "hour");
    return d >= this.start && d <= this.end;
  }

  get(key) {
    return this.has(key) ? { key } : null;
  }

  latest() {
    return this.key(this.end);
  }

  first() {
    return this.key(this.start);
  }

  neighbor(key, d) {
    if (!key) return d < 0 ? this.latest() : null;
    const t = +keyStart(key, "hour");
    const h = 3600e3;
    let n = d > 0 ? Math.floor(t / h) * h + h : Math.ceil(t / h) * h - h;
    if (d < 0 && n > +this.end) n = +this.end;
    return n >= +this.start && n <= +this.end ? this.key(new Date(n)) : null;
  }

  between(a, b, every = 1) {
    const out = [];
    const t0 = Math.max(+keyStart(a, "hour"), +this.start);
    const t1 = Math.min(+keyStart(b, "hour"), +this.end);
    for (let t = t0; t <= t1 && out.length < 100000; t += every * 3600e3) out.push(this.key(new Date(t)));
    return out;
  }

  hasDay(day, tz = null) {
    const [a, b] = tz ? localDayRange(day, tz) : [new Date(`${day}T00:00:00Z`), new Date(Date.parse(`${day}T00:00:00Z`) + 86400e3)];
    return a <= this.end && b > this.start;
  }

  hasMonth(month) {
    const d = keyStart(month, "month");
    return d <= this.end && +keyEnd(month, "month") > +this.start;
  }

  inDay(day, tz = null) {
    if (!tz) return this.between(`${day}T00:00Z`, `${day}T23:00Z`);
    const [a, b] = localDayRange(day, tz);
    // (whole hours within the day: a zone at :30 starts its day at the next hour)
    return this.between(dateKey(new Date(Math.ceil(a / 3600e3) * 3600e3), "hour"), dateKey(new Date(+b - 1), "hour"));
  }

  filter() {
    return this;
  }

  label(key, tz = null) {
    return keyLabel(key, "hour", { tz });
  }

  params() {
    return {};
  }
}
// #endregion steps

/** The timesteps that pass the user's filters ({id: value}), e.g. max cloud cover. */
export function applyFilters(steps, time, filt) {
  const active = activeFilters(time, filt);
  if (!active.length) return steps;
  return steps.filter((e) => !e.items || e.items.some((p) => passes(p, active, filt)));
}

const activeFilters = (time, filt) => (time.filters ?? []).filter((f) => f.type === "max" && filt?.[f.id] != null && filt[f.id] < f.max);
const passes = (item, active, filt) => active.every((f) => !(item[f.property] > filt[f.id]));

/**
 * The footprints (outer rings, [[lon, lat]...]) of the scenes of timesteps `keys` that pass the
 * filters, as the STAC and CMR searches give them; null when there are none (other sources).
 */
export function footprints(steps, keys, time, filt) {
  const active = activeFilters(time, filt);
  const rings = [];
  for (const k of keys) for (const item of steps?.get?.(k)?.items ?? []) if (item.footprint && passes(item, active, filt)) rings.push(...item.footprint);
  return rings.length ? rings : null;
}

const round4 = (v) => Math.round(v * 1e4) / 1e4;

/** Outer rings of a GeoJSON Polygon / MultiPolygon, rounded to ~10 m. */
function geojsonRings(g) {
  const polys = g?.type === "Polygon" ? [g.coordinates] : g?.type === "MultiPolygon" ? g.coordinates : [];
  return polys.map((p) => p[0].map(([x, y]) => [round4(x), round4(y)]));
}

/** Outer rings of a CMR granule: "polygons" ("lat lon lat lon ...") or "boxes" ("s w n e"). */
function cmrRings(g) {
  if (g.polygons?.length)
    return g.polygons.map((p) => {
      const v = p[0].trim().split(/\s+/).map(Number);
      const ring = [];
      for (let i = 0; i + 1 < v.length; i += 2) ring.push([round4(v[i + 1]), round4(v[i])]);
      return ring;
    });
  return (g.boxes ?? []).map((b) => {
    const [s, w, n, e] = b.trim().split(/\s+/).map(Number);
    return [[w, s], [e, s], [e, n], [w, n], [w, s]]; // prettier-ignore
  });
}

// --------------------------------------------------------------------------
// Availability over an area
// --------------------------------------------------------------------------

const cache = new Map(); // key -> Promise<Steps>
const CACHE_MAX = 200;

/**
 * The timesteps of a product with data over `bbox` ([w, s, e, n], degrees):
 * a Promise of Steps / HourlySteps. The search covers the middle of the view
 * (insetBox), rounded outward a little so that small pans reuse the last
 * answer (cached).
 */
// #region availability
export function availability(catalog, product, bbox) {
  const time = product.time;
  const a = time.availability;
  const box = roundBox(capBox(insetBox(bbox)));
  let key;
  if (a.type === "list") key = `${product.id}|list`;
  else if (a.type === "api") key = `api|${product.collection}`;
  else if (a.type === "range") key = `${product.id}|range`;
  else if (a.type === "planet") key = `planet|${a.prefix}|${credential("planet").slice(-6)}`;
  else if (a.type === "stac") key = `stac|${a.collection}|${JSON.stringify(a.query ?? [])}|${time.step}|${box}`;
  else key = `${a.type}|${(a.concept_ids ?? [a.concept_id]).join(",")}|${(a.attributes ?? []).join(";")}|${time.step}|${box}`;
  if (!cache.has(key)) {
    if (cache.size >= CACHE_MAX) cache.delete(cache.keys().next().value);
    const p = PROVIDERS[a.type](catalog, product, a, box).catch((err) => {
      cache.delete(key); // retry next time
      throw err;
    });
    cache.set(key, p);
  }
  return cache.get(key);
}
// #endregion availability

// #region search-box
/**
 * The middle 90% of the view (5% off each side): a date whose scenes only touch the edge of the
 * map is not listed (a sliver of imagery in a corner of an otherwise empty map looks like a bug).
 */
const AVAIL_INSET = 0.05;
export function insetBox([w, s, e, n]) {
  const dx = (e - w) * AVAIL_INSET;
  const dy = (n - s) * AVAIL_INSET;
  return [w + dx, s + dy, e - dx, n - dy];
}

/**
 * The box to list timesteps for: the view, or for large views (zoomed out
 * over a region) its central MAX_AVAIL_DEG, so searches stay fast and the
 * timesteps describe what is in the middle of the map.
 */
const MAX_AVAIL_DEG = 2;
function capBox([w, s, e, n]) {
  const cx = (w + e) / 2;
  const cy = (s + n) / 2;
  const hx = Math.min(e - w, MAX_AVAIL_DEG) / 2;
  const hy = Math.min(n - s, MAX_AVAIL_DEG) / 2;
  return [cx - hx, cy - hy, cx + hx, cy + hy];
}

/**
 * Rounded outward (to a larger box) to a step of at most 1/40 of its shorter side, so rounding
 * gives back at most 2.5% of the view on each side (the search box is 90-95% of the view).
 */
export function roundBox([w, s, e, n]) {
  const q = Math.min(e - w, n - s) / 40 || 0.001;
  const p = 10 ** Math.floor(Math.log10(q));
  const step = [5, 2, 1].map((m) => m * p).find((x) => x <= q); // 1-2-5 steps
  const r = (v, f) => +(f(v / step) * step).toFixed(6);
  return [r(Math.max(-180, w), Math.floor), r(Math.max(-85, s), Math.floor), r(Math.min(180, e), Math.ceil), r(Math.min(85, n), Math.ceil)];
}
// #endregion search-box

async function getJSON(url, init, what) {
  const res = await fetch(url, init);
  if (!res.ok) {
    const text = (await res.text().catch(() => "")).slice(0, 200);
    throw new Error(`${what}: HTTP ${res.status}${text ? ` ${text}` : ""}`);
  }
  return res.json();
}

const PROVIDERS = {
  // #region avail-list
  async list(catalog, product, a) {
    const entries = a.values.map((key) => ({ key, label: a.labels?.[key], params: a.params?.[key] }));
    return new Steps(product.time.step, entries);
  },
  // #endregion avail-list

  // #region avail-api
  /**
   * Every hour from `start` to the latest the tile API lists over its last `recent_days`
   * (/collections/{id}/times; e.g. ERA5-Land: the store says how recent its data are).
   */
  async api(catalog, product, a) {
    const end = new Date();
    const start = new Date(end.getTime() - (a.recent_days ?? 30) * 86400e3);
    const p = new URLSearchParams({ start: start.toISOString().slice(0, 19) + "Z", end: end.toISOString().slice(0, 19) + "Z" });
    const data = await getJSON(`${env.services.api}/collections/${product.collection}/times?${p}`, undefined, "tile API times");
    const times = (data.times ?? []).map((x) => new Date(x.datetime.replace(/(T\d\d:\d\d(:\d\d)?)$/, "$1Z")));
    const last = times.filter((d) => !Number.isNaN(+d)).reduce((m, d) => (d > m ? d : m), new Date(0));
    if (!+last) throw new Error("tile API: no recent times");
    return new HourlySteps(keyStart(dateKey(new Date(a.start), "hour"), "hour"), keyStart(dateKey(last, "hour"), "hour"));
  },
  // #endregion avail-api

  // #region avail-range
  /** Every step from `start` to now minus the product's latency (one file per step at a known place). */
  async range(catalog, product, a) {
    const step = product.time.step;
    const end = new Date(Date.now() - (a.latency_hours ?? 0) * 3600e3);
    if (step === "hour") return new HourlySteps(keyStart(dateKey(new Date(a.start), "hour"), "hour"), keyStart(dateKey(end, "hour"), "hour"));
    const entries = [];
    for (let d = keyStart(dateKey(new Date(a.start), step), step); d <= end && entries.length < 50000; d = keyEnd(dateKey(d, step), step))
      entries.push({ key: dateKey(d, step) });
    return new Steps(step, entries);
  },
  // #endregion avail-range

  // #region avail-stac
  /** STAC items over the box (newest first), grouped by timestep. */
  async stac(catalog, product, a, box) {
    // Filter properties, and (year / month steps) the region and resolution of acquisitions.
    const props = [...(product.time.filters ?? []).map((f) => f.property), a.region, a.gsd].filter(Boolean);
    const body = {
      collections: [a.collection],
      bbox: box,
      limit: 1000,
      sortby: [{ field: "datetime", direction: "desc" }],
      // geometry: the scenes' footprints (the map draws "no data in scene" inside them)
      fields: { include: ["id", "geometry", "properties.datetime", ...props.map((p) => `properties.${p}`)], exclude: ["assets", "links"] },
    };
    if (a.query?.length) {
      body["filter-lang"] = "cql2-json";
      body.filter = a.query.length === 1 ? a.query[0] : { op: "and", args: a.query };
    }
    const step = product.time.step;
    const groups = new Map();
    let url = `${a.stac}/search`;
    let init = { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) };
    let n = 0;
    while (url && n < a.max_items) {
      const page = await getJSON(url, init, "STAC search");
      for (const f of page.features) {
        const k = isoKey(f.properties.datetime, step);
        if (!groups.has(k)) groups.set(k, { key: k, items: [] });
        groups.get(k).items.push({ ...f.properties, footprint: geojsonRings(f.geometry) });
      }
      n += page.features.length;
      const next = page.features.length ? page.links?.find((l) => l.rel === "next") : null;
      url = next?.href;
      init = next?.method === "POST" ? { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(next.merge ? { ...body, ...next.body } : next.body) } : undefined;
    }
    if (step === "year" || step === "month") for (const g of groups.values()) g.acquired = acquired(g.items, a);
    return new Steps(step, [...groups.values()]);
  },
  // #endregion avail-stac

  // #region avail-cmr
  /**
   * CMR granules over the box, grouped by timestep. Several collections (`concept_ids`, in order
   * of preference) are one search; an acquisition in more than one keeps the preferred
   * collection's granule (and a reprocessing, _002, over _001), as the tile API does
   * (tiler granules.py prefer()). Each item has its collection's `version` label, if any.
   */
  async cmr(catalog, product, a, box) {
    const step = product.time.step;
    const ids = a.concept_ids ?? [a.concept_id];
    const groups = new Map();
    let searchAfter = null;
    let n = 0;
    while (n < a.max_items) {
      const p = new URLSearchParams({ bounding_box: box.join(","), page_size: "2000", sort_key: "-start_date" });
      for (const id of ids) p.append("collection_concept_id[]", id);
      for (const at of a.attributes ?? []) p.append("attribute[]", at);
      const res = await fetch(`https://cmr.earthdata.nasa.gov/search/granules.json?${p}`, {
        headers: searchAfter ? { "CMR-Search-After": searchAfter } : {},
      });
      if (!res.ok) throw new Error(`CMR search: HTTP ${res.status}`);
      const entries = (await res.json()).feed.entry;
      for (const g of entries) {
        const k = isoKey(g.time_start, step);
        if (!groups.has(k)) groups.set(k, { key: k, items: [] });
        groups.get(k).items.push({
          granule: g.title,
          start: g.time_start,
          footprint: cmrRings(g),
          collection: g.collection_concept_id,
          version: a.versions?.[g.collection_concept_id] ?? null,
        });
      }
      n += entries.length;
      searchAfter = res.headers.get("CMR-Search-After");
      if (!searchAfter || entries.length < 2000) break;
    }
    if (ids.length > 1 || entriesReprocessed(groups)) for (const g of groups.values()) g.items = preferGranules(g.items, ids);
    return new Steps(step, [...groups.values()]);
  },
  // #endregion avail-cmr

  // #region avail-planet
  /** Monthly basemaps the user's Planet key can read. */
  async planet(catalog, product, a) {
    const key = credential("planet");
    if (!key) throw new Error("no Planet API key");
    const re = new RegExp(`^${a.prefix}(\\d{4})_(\\d{2})${a.suffix}$`);
    const entries = [];
    let url = `https://api.planet.com/basemaps/v1/mosaics?${new URLSearchParams({ api_key: key, name__contains: a.prefix, _page_size: "250" })}`;
    for (let page = 0; url && page < 20; page++) {
      let data;
      try {
        data = await getJSON(url, undefined, "Planet Basemaps API");
      } catch (err) {
        throw new Error(/HTTP 40[13]/.test(err.message) ? "Planet rejected the API key (check it under Credentials)" : err.message);
      }
      for (const m of data.mosaics ?? []) {
        const match = re.exec(m.name);
        if (match) entries.push({ key: `${match[1]}-${match[2]}`, params: { mosaic: m.name } });
      }
      url = data._links?._next;
    }
    return new Steps("month", entries);
  },
  // #endregion avail-planet
};
