// The selected place: where the maps go back to (⤢ and the 0 key), set from
// the header's search box (a starred place, or one found by the Places API,
// terraform/places).
//
// Place: {name, bbox?: [w, s, e, n], point?: [lon, lat], id?: starred id}.
// How the maps mark it (Place.display): "dot" (its point, or its box's center),
// "box" (its bounding box) or "hide"; PlaceControls, next to the search box,
// switch that and go back to the place.
// A starred place has an id and a bbox; a searched one has a point (a marker
// on the maps) and usually a bbox. null: no place (the maps go back to the
// catalog's extent, Greater New Haven).
//
// Search requests are light on the Places API (billed per request): a debounce,
// a minimum query length, one request in flight (the previous one aborted), a
// minimum interval between requests and a cache of answers for the page session.

import { env } from "./env.js";

// #region starred
/** Places offered before anything is typed. "bbox: null" = the catalog's extent. */
export const STARRED = [
  { id: "new-haven", name: "Greater New Haven, CT", bbox: null },
  { id: "donnelly", name: "Donnelly, Idaho", bbox: [-116.13, 44.7, -116.04, 44.76] },
];
// #endregion starred

const DEBOUNCE_MS = 300;
const MIN_INTERVAL_MS = 500; // at most ~2 requests/s
const MIN_CHARS = 3;
const MAX_SUGGESTIONS = 5;

const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[ch]);
const round = (v) => +v.toFixed(5);

// #region place-state
export const DISPLAYS = ["dot", "box", "hide"];
const DISPLAY_KEY = "bowerbird.placeDisplay";

export class Place {
  constructor(catalog) {
    this.catalog = catalog;
    this.listeners = new Set();
    this.displayListeners = new Set();
    this.current = this.starred("new-haven");
    const saved = (() => {
      try {
        return localStorage.getItem(DISPLAY_KEY);
      } catch {
        return null;
      }
    })();
    this.display = DISPLAYS.includes(saved) ? saved : "dot";
  }

  /** Mark the place with a dot, its box, or not at all (the maps redraw; the view stays). */
  setDisplay(display) {
    if (!DISPLAYS.includes(display) || display === this.display) return;
    this.display = display;
    try {
      localStorage.setItem(DISPLAY_KEY, display);
    } catch {
      // private mode: the URL still has it
    }
    for (const fn of this.displayListeners) fn(display);
  }

  onDisplayChange(fn) {
    this.displayListeners.add(fn);
  }

  /** A starred place, with its bbox filled in. */
  starred(id) {
    const s = STARRED.find((p) => p.id === id);
    return s ? { ...s, bbox: s.bbox ?? this.catalog.lngLatExtent } : null;
  }

  onChange(fn) {
    this.listeners.add(fn);
  }

  set(place) {
    this.current = place;
    for (const fn of this.listeners) fn(place);
  }

  /** URL form: "<starred id>", "none", or "<name>|<w,s,e,n or empty>|<lon,lat or empty>". */
  encode() {
    const p = this.current;
    if (!p) return "none";
    if (p.id) return p.id;
    return [p.name, p.bbox?.map(round).join(",") ?? "", p.point?.map(round).join(",") ?? ""].join("|");
  }

  decode(s) {
    if (!s) return this.current;
    if (s === "none") return null;
    if (!s.includes("|")) return this.starred(s) ?? this.current;
    const [name, bbox, point] = s.split("|");
    const nums = (v, n) => {
      const a = v ? v.split(",").map(Number) : [];
      return a.length === n && a.every(Number.isFinite) ? a : null;
    };
    const p = { name, bbox: nums(bbox, 4), point: nums(point, 2) };
    return p.bbox || p.point ? p : this.current;
  }
}
// #endregion place-state

// #region places-api
/** The Places API (terraform/places): autocomplete, place details, geocoding. */
class PlacesApi {
  constructor(base) {
    this.base = base;
    this.cache = new Map(); // "<path>?<query>" -> answer
    this.abort = null;
    this.last = 0; // time of the last request
  }

  /** GET <base>/<path>?<params>; aborts the request in flight; throws AbortError when superseded. */
  async get(path, params) {
    const qs = new URLSearchParams(params).toString();
    const key = `${path}?${qs}`;
    if (this.cache.has(key)) return this.cache.get(key);
    this.abort?.abort();
    const abort = (this.abort = new AbortController());
    const wait = this.last + MIN_INTERVAL_MS - Date.now();
    if (wait > 0) await new Promise((r) => setTimeout(r, wait));
    if (abort.signal.aborted) throw new DOMException("superseded", "AbortError");
    this.last = Date.now();
    const res = await fetch(`${this.base}/${path}?${qs}`, { signal: abort.signal });
    if (!res.ok) throw new Error(res.status === 429 || res.status === 503 ? "Too many searches: wait a moment" : `Search failed (${res.status})`);
    const out = await res.json();
    this.cache.set(key, out);
    return out;
  }
}
// #endregion places-api

// #region search-box
/**
 * Header search box: shows the selected place's name; typing lists matching
 * starred places, then the Places API's suggestions. `near()` is [lon, lat]
 * of the map in view (suggestions are biased towards it).
 */
export class SearchBox {
  constructor(host, place, { near } = {}) {
    this.place = place;
    this.near = near;
    this.api = env.services.places ? new PlacesApi(env.services.places.replace(/\/$/, "")) : null;
    this.items = []; // [{kind: "starred" | "suggestion", ...}]
    this.active = -1;
    this.timer = null;
    this.seq = 0; // the latest search; answers to earlier ones are dropped
    host.innerHTML = `
      <span class="ps-icon" aria-hidden="true">⌕</span>
      <input type="search" class="ps-input" autocomplete="off" spellcheck="false" role="combobox"
        aria-expanded="false" aria-controls="ps-list" aria-autocomplete="list" aria-label="Search for a place"
        placeholder="${this.api ? "Search places…" : "Starred places"}" />
      <button type="button" class="ps-clear" title="Clear the selected place" aria-label="Clear">×</button>
      <div class="ps-list" hidden><div class="ps-options" id="ps-list" role="listbox" aria-label="Places"></div></div>
      <div class="ps-status visually-hidden" role="status"></div>`;
    this.input = host.querySelector(".ps-input");
    this.list = host.querySelector(".ps-list");
    this.options = host.querySelector(".ps-options");
    this.status = host.querySelector(".ps-status"); // what the list shows, announced
    this.host = host;
    this.input.addEventListener("focus", () => {
      this.input.select();
      this.search(this.input.value === this.place.current?.name ? "" : this.input.value);
    });
    this.input.addEventListener("input", () => this.search(this.input.value));
    this.input.addEventListener("keydown", (e) => this.key(e));
    host.querySelector(".ps-clear").addEventListener("click", () => {
      this.place.set(null);
      this.input.value = "";
      this.input.focus();
    });
    document.addEventListener("pointerdown", (e) => !host.contains(e.target) && this.close());
    host.addEventListener("focusout", (e) => !host.contains(e.relatedTarget) && this.close());
    place.onChange(() => this.render());
    this.render();
  }

  /** Show the selected place's name (when not typing). */
  render() {
    if (document.activeElement !== this.input) this.input.value = this.place.current?.name ?? "";
    this.host.classList.toggle("has-place", !!this.place.current);
  }

  search(q) {
    clearTimeout(this.timer);
    const seq = ++this.seq;
    const words = q.toLowerCase().split(/\s+/).filter(Boolean);
    const starred = STARRED.filter((s) => words.every((w) => s.name.toLowerCase().includes(w))).map((s) => ({ kind: "starred", ...s }));
    this.show(starred, this.api && q.trim().length >= MIN_CHARS ? "Searching…" : null);
    if (!this.api || q.trim().length < MIN_CHARS) return;
    this.timer = setTimeout(async () => {
      try {
        const near = this.near?.();
        const res = await this.api.get("suggest", { q: q.trim(), ...(near ? { near: near.map(round).join(",") } : {}) });
        if (seq !== this.seq) return;
        const found = res.results.slice(0, MAX_SUGGESTIONS).map((r) => ({ kind: "suggestion", ...r }));
        this.show([...starred, ...found], found.length ? null : "No places found");
      } catch (err) {
        if (err.name !== "AbortError" && seq === this.seq) this.show(starred, err.message);
      }
    }, DEBOUNCE_MS);
  }

  show(items, note) {
    this.items = items;
    this.active = -1;
    this.input.removeAttribute("aria-activedescendant");
    this.options.innerHTML = items
      .map(
        (it, i) => `
        <button type="button" class="ps-item ${it.kind}" role="option" id="ps-opt-${i}" aria-selected="false" data-i="${i}" tabindex="-1">
          <span class="ps-mark" aria-hidden="true">${it.kind === "starred" ? "★" : "⌖"}</span>${esc(it.kind === "starred" ? it.name : it.title)}
        </button>`,
      )
      .join("");
    this.list.querySelector(".ps-note")?.remove();
    if (note) this.list.insertAdjacentHTML("beforeend", `<div class="ps-note" aria-hidden="true">${esc(note)}</div>`);
    this.list.hidden = !items.length && !note;
    this.input.setAttribute("aria-expanded", String(!this.list.hidden));
    const count = items.length ? `${items.length} place${items.length === 1 ? "" : "s"}; arrow keys to choose.` : "";
    this.status.textContent = [note, count].filter(Boolean).join(" ");
    this.options.querySelectorAll(".ps-item").forEach((b) => {
      b.addEventListener("pointerdown", (e) => e.preventDefault()); // keep the input focused
      b.addEventListener("click", () => this.choose(this.items[+b.dataset.i]));
    });
  }

  highlight(i) {
    this.active = i;
    this.options.querySelectorAll(".ps-item").forEach((b, j) => {
      b.classList.toggle("active", j === i);
      b.setAttribute("aria-selected", String(j === i));
    });
    this.input.setAttribute("aria-activedescendant", `ps-opt-${i}`);
  }

  key(e) {
    const n = this.items.length;
    if (e.key === "ArrowDown" && n) this.highlight((this.active + 1) % n);
    else if (e.key === "ArrowUp" && n) this.highlight((this.active - 1 + n) % n);
    else if (e.key === "Enter") {
      if (this.active >= 0 || this.items.length) this.choose(this.items[Math.max(0, this.active)]);
      else if (this.input.value.trim()) this.geocode(this.input.value.trim());
    } else if (e.key === "Escape") {
      // Close, back to the selected place's name; focus stays in the box.
      this.close();
      this.input.value = this.place.current?.name ?? "";
      this.input.select();
    } else return;
    e.preventDefault();
  }

  async choose(it) {
    if (!it) return;
    const seq = ++this.seq;
    clearTimeout(this.timer);
    if (it.kind === "starred") return this.done(this.place.starred(it.id));
    this.show([], "Finding the place…");
    try {
      const p = await this.api.get("place", { id: it.id });
      if (seq === this.seq) this.done(p);
    } catch (err) {
      if (err.name !== "AbortError" && seq === this.seq) this.show([], err.message);
    }
  }

  async geocode(q) {
    if (!this.api) return;
    const seq = ++this.seq;
    clearTimeout(this.timer);
    this.show([], "Finding the place…");
    try {
      const near = this.near?.();
      const res = await this.api.get("geocode", { q, ...(near ? { near: near.map(round).join(",") } : {}) });
      if (seq !== this.seq) return;
      if (res.point) this.done(res);
      else this.show([], `No place found for “${q}”`);
    } catch (err) {
      if (err.name !== "AbortError" && seq === this.seq) this.show([], err.message);
    }
  }

  /** {title, point, bbox} from the API, or a starred place. */
  done(p) {
    this.close();
    this.place.set(p.id ? p : { name: p.title, point: p.point, bbox: p.bbox ?? null });
    // Focus stays in the box (WCAG 2.4.3), now showing the chosen place.
    this.input.value = this.place.current?.name ?? "";
    this.status.textContent = this.place.current ? `Map moved to ${this.place.current.name}.` : "";
    this.render();
  }

  close() {
    clearTimeout(this.timer);
    this.list.hidden = true;
    this.input.setAttribute("aria-expanded", "false");
    this.input.removeAttribute("aria-activedescendant");
  }
}
// #endregion search-box

// #region place-controls
const DISPLAY_LABELS = { dot: "Dot", box: "Box", hide: "Hidden" };
const DISPLAY_ICONS = { dot: "◉", box: "▢", hide: "⊘" };

/**
 * Next to the search box: how the place is marked on the maps (a radio group: dot, box,
 * hidden) and "go to the place" (every map back to it). `onRecenter()` moves the maps.
 */
export class PlaceControls {
  constructor(host, place, { onRecenter } = {}) {
    this.place = place;
    host.innerHTML = `
      <div class="segmented place-display" role="radiogroup" aria-label="Mark the place on the maps">
        ${DISPLAYS.map(
          (d) => `<button type="button" role="radio" data-display="${d}" title="Place marker: ${DISPLAY_LABELS[d].toLowerCase()}"
            aria-label="${DISPLAY_LABELS[d]}"><span aria-hidden="true">${DISPLAY_ICONS[d]}</span></button>`,
        ).join("")}
      </div>
      <button type="button" class="pill place-recenter" title="Center the maps on the place (0)"><span aria-hidden="true">⌖</span><span class="label"> Go to place</span></button>`;
    this.buttons = [...host.querySelectorAll("[data-display]")];
    this.recenter = host.querySelector(".place-recenter");
    this.buttons.forEach((b) => b.addEventListener("click", () => place.setDisplay(b.dataset.display)));
    // A radio group (ARIA APG): one tab stop; arrow keys move to and choose the next option.
    host.querySelector(".place-display").addEventListener("keydown", (e) => {
      const d = { ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1 }[e.key];
      const enabled = this.buttons.filter((b) => !b.disabled);
      const i = enabled.indexOf(document.activeElement);
      if (i < 0 || !d) return;
      e.preventDefault();
      const b = enabled[(i + d + enabled.length) % enabled.length];
      place.setDisplay(b.dataset.display);
      b.focus();
    });
    this.recenter.addEventListener("click", () => onRecenter?.());
    place.onChange(() => this.render());
    place.onDisplayChange(() => this.render());
    this.render();
  }

  render() {
    const p = this.place.current;
    for (const b of this.buttons) {
      const d = b.dataset.display;
      const on = d === this.place.display;
      // A box needs one (a place found as a point only has none).
      b.disabled = d === "box" && !p?.bbox;
      b.setAttribute("aria-checked", String(on));
      b.tabIndex = on ? 0 : -1;
    }
    this.recenter.disabled = !p;
    this.recenter.title = p ? `Center the maps on ${p.name} (0)` : "No place selected";
    this.recenter.setAttribute("aria-label", p ? `Go to ${p.name}` : "Go to place");
  }
}
// #endregion place-controls
