// Times of day in UTC or in the map's local time (the civil time zone at the view's center).
//
// A display setting only: keys, the URL's times and the API's requests stay UTC (time.js).
// The setting is global (the URL's tz=local, and localStorage), shown as a UTC / Local toggle
// next to the time controls of images with times of day (hourly or by acquisition time).

import { tzLookup } from "../vendor/tz-lookup.js";

const STORE = "bowerbird.tz";
let mode = (() => {
  try {
    return localStorage.getItem(STORE) === "local" ? "local" : "utc";
  } catch {
    return "utc";
  }
})();
const listeners = new Set();

/** "utc" or "local". */
export const tzMode = () => mode;

export function setTzMode(m) {
  m = m === "local" ? "local" : "utc";
  if (m === mode) return;
  mode = m;
  try {
    localStorage.setItem(STORE, m);
  } catch {
    // (private mode: for this page only)
  }
  for (const fn of listeners) fn(m);
}

export const onTzChange = (fn) => listeners.add(fn);

// #region zone
const zones = new Map();
/** The IANA time zone at a lon / lat (e.g. "America/New_York"), or null. */
export function zoneAt(lon, lat) {
  const k = `${lon.toFixed(2)},${lat.toFixed(2)}`;
  if (!zones.has(k)) {
    let z = null;
    try {
      z = tzLookup(lat, lon);
    } catch {
      // (outside the lookup's coverage)
    }
    zones.set(k, z);
  }
  return zones.get(k);
}

/** The zone to show times in for a view [w, s, e, n]: null for UTC. */
export function zoneFor(bbox) {
  if (mode !== "local" || !bbox) return null;
  return zoneAt((bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2);
}
// #endregion zone

const fmts = new Map();
function fmt(zone, opts) {
  const k = `${zone}|${JSON.stringify(opts)}`;
  if (!fmts.has(k)) fmts.set(k, new Intl.DateTimeFormat("en-US", { timeZone: zone, hourCycle: "h23", ...opts }));
  return fmts.get(k);
}

const parts = (zone, d, opts) => Object.fromEntries(fmt(zone, opts).formatToParts(d).map((p) => [p.type, p.value]));

/** The local day ("YYYY-MM-DD") of a Date in a zone. */
export function localDay(d, zone) {
  const p = parts(zone, d, { year: "numeric", month: "2-digit", day: "2-digit" });
  return `${p.year}-${p.month}-${p.day}`;
}

/** "09:00 EST": a Date's local time of day and the zone's short name ("EST" in the US; elsewhere often "GMT+3"). */
export function localTime(d, zone) {
  const p = parts(zone, d, { hour: "2-digit", minute: "2-digit", timeZoneName: "short" });
  return `${p.hour}:${p.minute} ${p.timeZoneName}`;
}

/** Milliseconds the zone is ahead of UTC at a Date. */
function offset(d, zone) {
  const p = parts(zone, d, { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
  return Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour, +p.minute, +p.second) - Math.floor(d / 1000) * 1000;
}

/** The UTC instants [start, end) of a local day ("YYYY-MM-DD") in a zone (23 or 25 hours on a DST change). */
export function localDayRange(day, zone) {
  const midnight = (dd) => {
    const naive = Date.UTC(+dd.slice(0, 4), +dd.slice(5, 7) - 1, +dd.slice(8, 10));
    let t = naive - offset(new Date(naive), zone);
    t = naive - offset(new Date(t), zone); // (again, in case the offset changed in between)
    return t;
  };
  const next = new Date(Date.UTC(+day.slice(0, 4), +day.slice(5, 7) - 1, +day.slice(8, 10) + 1)).toISOString().slice(0, 10);
  return [new Date(midnight(day)), new Date(midnight(next))];
}

/** The zone's short name for a Date ("EST", "GMT+3"). */
export const zoneAbbr = (d, zone) => parts(zone, d, { timeZoneName: "short" }).timeZoneName;

// #region tz-toggle
/** The UTC / Local toggle (a radio group), for times of day. */
export const TZ_TOGGLE = `<span class="segmented tz-toggle" role="radiogroup" aria-label="Show times in">
  <button type="button" role="radio" data-tz="utc" title="Times in UTC">UTC</button>
  <button type="button" role="radio" data-tz="local" title="Times in the map's local time zone">Local</button>
</span>`;

/** Make a toggle (TZ_TOGGLE) change the setting: click, or the arrow keys. */
export function bindTzToggle(el) {
  el.querySelectorAll("[data-tz]").forEach((b) => b.addEventListener("click", () => setTzMode(b.dataset.tz)));
  el.addEventListener("keydown", (e) => {
    if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(e.key)) return;
    e.preventDefault();
    setTzMode(mode === "utc" ? "local" : "utc");
    el.querySelector(`[data-tz="${mode}"]`)?.focus();
  });
}

/** Show a toggle's state: `tz` is the zone in use (null: UTC). */
export function showTzToggle(el, tz) {
  for (const b of el.querySelectorAll("[data-tz]")) {
    const on = b.dataset.tz === mode;
    b.setAttribute("aria-checked", String(on));
    b.tabIndex = on ? 0 : -1;
    if (b.dataset.tz === "local") b.title = tz ? `Times in the map's local time zone (${tz})` : "Times in the map's local time zone";
  }
}
// #endregion tz-toggle
