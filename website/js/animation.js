// Animation tab, after NASA Worldview's: pick an image and a start and end
// date; "Load imagery" fetches every frame's tiles for the area in
// view ahead of time (into the tile cache of tiles.js, with a progress bar);
// then a slider jumps between frames, and Play steps through them at a chosen
// speed, optionally looping. Cancel stops a slow load (what has loaded stays
// cached); under the frame count, an estimate of the cache the frames need. Frames are the timesteps with data in view
// between the two dates (after the filters, e.g. max cloud cover); for hourly
// data, every N hours.

import { Deck, MapView } from "../vendor/deck-gl.js";
import { openColorEditor } from "./colors-ui.js";
import { openCredentials } from "./env.js";
import {
  CONTROLLER,
  LoadingState,
  MapChrome,
  backgroundLayer,
  clampViewState,
  fromDeckViewState,
  keyHTML,
  labelMap,
  placeLayers,
  placeViewState,
  productLayers,
  showNotices,
  titleHTML,
  toDeckViewState,
  viewBounds,
} from "./mapview.js";
import { Picker } from "./picker.js";
import { Slot, slippyZoom } from "./slot.js";
import { TILE_CACHE_MAX, prefetchEstimate, prefetchTiles } from "./tiles.js";
import { dayOf, keyLabel, keyStart } from "./time.js";
import { bindTzToggle, showTzToggle, TZ_TOGGLE } from "./tz.js";

const MAX_FRAMES = 120;
const CONCURRENCY = 6;

const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[ch]);

export class Animation {
  constructor(root, catalog, place) {
    this.root = root;
    this.catalog = catalog;
    this.place = place; // the selected place (location.js)
    this.active = false;
    this.frames = []; // timestep keys
    this.index = 0;
    this.shown = null; // last frame whose tiles finished loading: drawn under the current one (no flashes)
    this.playing = false;
    this.timer = null;
    this.from = null; // "YYYY-MM-DD"
    this.to = null;
    this.loaded = null; // {key of what was loaded}
    this.loadJob = 0;
    this.abort = null; // AbortController of the load in progress
    this.cancels = 0; // loads cancelled (tiles aborted then are fetched again for the map)
    this.mapEl = root.querySelector("#anim-map");
    this.chrome = new MapChrome(root.querySelector(".anim-frame"), catalog);
    this.loading = new LoadingState(root.querySelector("#anim-map .map-message"));
    this.loading.onRetry = () => this.update();
    this.noticeEl = root.querySelector("#anim-map .map-notice");
    this.slot = new Slot(catalog, { onChange: () => this.slotChanged() });
    this.picker = new Picker(root.querySelector("#anim-picker"), catalog, { onSelect: (id) => this.select(id), view: () => this.bounds, name: "Animated image" });

    const $ = (s) => root.querySelector(s);
    this.el = {
      from: $("#anim-from"),
      to: $("#anim-to"),
      every: $("#anim-every"),
      everyLabel: $(".anim-every"),
      filters: $(".anim-filters"),
      load: $("#anim-load"),
      cancel: $("#anim-cancel"),
      size: $(".anim-size"),
      bar: $(".anim-progress .bar"),
      progress: $(".anim-progress"),
      progressText: $(".anim-progress-text"),
      status: $(".anim-status"),
      slider: $("#anim-slider"),
      ticks: $(".anim-ticks"),
      date: $("#anim-date"),
      tz: $(".anim-tz"),
      play: $("#anim-play"),
      prev: $("#anim-prev"),
      next: $("#anim-next"),
      speed: $("#anim-speed"),
      loop: $("#anim-loop"),
      count: $(".anim-count"),
    };
    this.el.from.addEventListener("change", () => this.setRange(this.el.from.value, this.to));
    this.el.to.addEventListener("change", () => this.setRange(this.from, this.el.to.value));
    this.el.every.addEventListener("change", () => this.computeFrames());
    this.el.load.addEventListener("click", () => this.load());
    this.el.cancel.addEventListener("click", () => this.cancel());
    this.el.slider.addEventListener("input", () => this.show(+this.el.slider.value));
    this.el.play.addEventListener("click", () => this.togglePlay());
    this.el.prev.addEventListener("click", () => this.stepFrame(-1));
    this.el.next.addEventListener("click", () => this.stepFrame(1));
    this.el.speed.addEventListener("change", () => this.playing && this.play());
    this.el.tz.innerHTML = TZ_TOGGLE;
    bindTzToggle(this.el.tz);
    root.querySelector("#anim-reset").addEventListener("click", () => this.reset());
    // the colorbar's "Colors" button (mapview.js keyHTML): the color editor
    root.querySelector(".anim-legend").addEventListener("click", (e) => {
      const b = e.target.closest("[data-cb-edit]");
      if (b && this.slot.product) openColorEditor(b, this.slot.product, this.slot.sel.c, { onChange: (style) => this.slot.setColors(style) });
    });
    root.querySelector("#anim-zoom-in").addEventListener("click", () => this.zoomBy(1));
    root.querySelector("#anim-zoom-out").addEventListener("click", () => this.zoomBy(-1));

    this.size = [800, 450];
    this.viewState = placeViewState(catalog, place.current, ...this.size);
  }

  /** The Deck is made when the tab is first shown (its map needs a size). */
  ensureDeck() {
    if (this.deck) return;
    const c = this.catalog;
    this.size = [this.mapEl.clientWidth || 800, this.mapEl.clientHeight || 450];
    this.viewState = this.matched
      ? clampViewState(this.matched, c.limits, ...this.size)
      : placeViewState(c, this.place.current, ...this.size);
    this.matched = null;
    this.deck = new Deck({
      parent: this.mapEl,
      views: new MapView({ id: "anim", controller: CONTROLLER }),
      viewState: toDeckViewState(this.viewState, c),
      onViewStateChange: ({ viewState }) => {
        this.viewState = clampViewState(fromDeckViewState(viewState, c), c.limits, ...this.size);
        this.update();
        return toDeckViewState(this.viewState, c);
      },
      onResize: ({ width, height }) => {
        this.size = [width, height];
        this.viewState = clampViewState(this.viewState, c.limits, width, height);
        this.update();
      },
      layers: [],
    });
  }

  get state() {
    return { id: this.slot.sel.id, from: this.from, to: this.to, c: this.slot.sel.c };
  }

  restore(id, from, to, colors = null) {
    this.from = from || null;
    this.to = to || null;
    this.userRange = !!(from && to);
    this.select(id, true);
    if (colors) this.slot.setColors(colors);
  }

  setActive(on) {
    this.active = on;
    if (on) {
      this.ensureDeck();
      if (!this.slot.sel.id) {
        const def = this.catalog.get("landsat/truecolor") ? "landsat/truecolor" : this.catalog.order.find((i) => this.catalog.get(i).time);
        if (def) this.select(def);
      }
      this.update();
    } else this.pause();
  }

  select(id, keepRange = false) {
    this.pause();
    if (!keepRange) {
      this.userRange = false;
      this.from = this.to = null;
    }
    this.frames = [];
    this.loaded = null;
    this.slot.select(this.catalog.get(id) ? id : null, false);
    this.buildFilters();
  }

  // #region anim-handoff
  /**
   * From the viewer (switching tabs): its image A (product and filters) and,
   * unless the user has set a date range, its date as the start of the range,
   * shown first.
   */
  adopt(sel) {
    if (!sel?.id || !this.catalog.get(sel.id)) return;
    if (sel.id !== this.slot.sel.id) this.select(sel.id);
    else if (!this.userRange) this.from = this.to = null;
    // the viewer's colors come along (and back, in handoff)
    if (sel.c !== undefined && JSON.stringify(sel.c) !== JSON.stringify(this.slot.sel.c)) this.slot.setColors(sel.c);
    if (!this.userRange) this.focus = sel.t ?? null;
    if (sel.f && Object.keys(sel.f).length) this.slot.setTime({ f: sel.f });
    else this.slotChanged();
    this.buildFilters();
  }

  /**
   * For the viewer (switching tabs), whose selection is `current`: the image
   * at the frame shown; with no frame, another image at its latest timestep,
   * or null (the viewer keeps its own) for the same image.
   */
  handoff(current) {
    const s = this.slot.sel;
    if (!s.id) return null;
    const t = this.frames[this.index];
    if (t) return { ...s, t, t2: null, auto: false };
    return s.id === current?.id ? null : { ...s, t: null, t2: null, auto: true };
  }
  // #endregion anim-handoff

  /** Credentials changed. */
  refresh() {
    this.slot.refresh(0);
    this.picker.render();
    this.update();
  }

  slotChanged() {
    this.picker.set(this.slot.sel.id);
    const p = this.slot.product;
    const hourly = p?.time?.step === "hour";
    this.el.everyLabel.hidden = !hourly;
    // Default range: from the viewer's date (focus, see adopt) ~20 timesteps on (hourly: that day and the
    // next); else the latest ~20 timesteps with data in view (hourly: the last day and the one before).
    if (p?.time && this.slot.steps && !this.userRange && !this.from) {
      const keys = hourly ? null : this.slot.steps.keys;
      const last = this.slot.steps.latest();
      const day = (key, plusDays = 0) => dayOf(new Date(keyStart(key, "hour").getTime() + plusDays * 86400e3).toISOString());
      let range = null;
      if (last && this.focus && hourly) {
        const next = day(this.focus, 1);
        range = [day(this.focus), next < day(last) ? next : day(last)];
      } else if (last && this.focus) {
        const i = keys.findIndex((k) => k >= this.focus);
        if (i >= 0) range = [dayOf(keys[i]), dayOf(keys[Math.min(keys.length - 1, i + 19)])];
      }
      if (last && !range) {
        this.focus = null;
        range = [hourly ? day(last, -1) : dayOf(keys[Math.max(0, keys.length - 20)]), dayOf(last)];
      }
      if (range) [this.from, this.to] = range;
    }
    this.computeFrames();
    this.onChange?.();
  }

  setRange(from, to) {
    this.userRange = true;
    this.from = from || this.from;
    this.to = to || this.to;
    if (this.from && this.to && this.from > this.to) [this.from, this.to] = [this.to, this.from];
    this.computeFrames();
    this.onChange?.();
  }

  buildFilters() {
    const p = this.slot.product;
    const filters = p?.time?.filters ?? [];
    this.el.filters.innerHTML = filters
      .map(
        (f) => `<label class="tc-filter">${esc(f.label)}
          <input type="range" data-filter="${f.id}" min="${f.min}" max="${f.max}" step="${f.step}" value="${this.slot.sel.f[f.id] ?? f.default}" />
          <output>≤ ${this.slot.sel.f[f.id] ?? f.default}${f.unit}</output></label>`,
      )
      .join("");
    this.el.filters.querySelectorAll("input").forEach((input) => {
      const f = filters.find((x) => x.id === input.dataset.filter);
      input.addEventListener("input", () => (input.nextElementSibling.value = `≤ ${input.value}${f.unit}`));
      input.addEventListener("change", () => this.slot.setTime({ f: { [f.id]: +input.value } }));
    });
  }

  // #region anim-frames
  /** Frames: the timesteps with data in view between the dates (hourly: every N hours). */
  computeFrames() {
    const p = this.slot.product;
    const steps = this.slot.steps;
    const prevKey = this.frames[this.index];
    let frames = [];
    this.truncated = false;
    if (p?.time && steps && this.from && this.to) {
      if (p.time.step === "hour") frames = steps.between(`${this.from}T00:00Z`, `${this.to}T23:00Z`, +this.el.every.value);
      else if (p.time.step === "year") frames = steps.between(this.from.slice(0, 4), this.to.slice(0, 4));
      else if (p.time.step === "month") frames = steps.between(this.from.slice(0, 7), this.to.slice(0, 7));
      else frames = steps.between(this.from, `${this.to}￿`);
      if (frames.length > MAX_FRAMES) {
        frames = frames.slice(-MAX_FRAMES);
        this.truncated = true;
      }
    }
    this.frames = frames;
    this.index = Math.max(0, frames.indexOf(prevKey));
    if (frames.length && prevKey == null) {
      // The viewer's date when coming from it (adopt), else the latest frame.
      const i = this.focus ? frames.findIndex((k) => k >= this.focus) : -1;
      this.index = i >= 0 ? i : frames.length - 1;
      this.focus = null;
    }
    // Recomputed whenever the timesteps in view are (every pan): frames still in the list keep
    // their place underneath, so the map doesn't flash to the background.
    const keep = (k) => (k != null && frames.includes(k) ? k : null);
    this.shown = keep(this.shown);
    this.lastDrawn = keep(this.lastDrawn); // the frame drawn before the current one
    this.drawing = keep(this.drawing); // and the current one
    this.renderControls();
    this.update();
  }
  // #endregion anim-frames

  /** Selection key of what Load imagery would fetch (frames, filters, area). */
  loadKey() {
    const b = this.bounds?.map((v) => v.toFixed(4));
    return JSON.stringify([this.slot.sel.id, this.frames, this.slot.sel.f, b, Math.round(this.viewState.zoom * 10)]);
  }

  // #region anim-load
  /** Fetch every frame's tiles for the area in view, with progress. */
  async load() {
    const p = this.slot.product;
    if (!p || !this.frames.length || !this.bounds) return;
    this.pause();
    this.abort?.abort();
    const abort = (this.abort = new AbortController());
    const job = ++this.loadJob;
    const key = this.loadKey();
    const progress = (done, total, text) => {
      if (job !== this.loadJob) return;
      const f = total ? done / total : 0;
      this.el.progress.hidden = false;
      this.el.bar.style.width = `${(100 * f).toFixed(1)}%`;
      this.el.progressText.textContent = text ?? `${done} / ${total} tiles (${Math.round(100 * f)}%)`;
      this.el.progress.setAttribute("aria-valuenow", String(Math.round(100 * f)));
      this.el.progress.setAttribute("aria-valuetext", this.el.progressText.textContent);
    };
    // The outcome is announced (WCAG 4.1.3), not every step.
    const announce = (text) => job === this.loadJob && (this.el.status.textContent = text);
    announce("");
    this.busy = true;
    this.el.progress.classList.remove("error");
    this.renderControls();
    try {
      const zoom = toDeckViewState(this.viewState, this.catalog).zoom;
      const jobs = this.frames.flatMap((t) => prefetchTiles(p, this.slot.ctx(t, null), this.bounds, zoom, { signal: abort.signal }));
      let done = 0;
      progress(0, jobs.length);
      let next = 0;
      const worker = async () => {
        while (next < jobs.length && job === this.loadJob) {
          await jobs[next++]();
          progress(++done, jobs.length);
        }
      };
      await Promise.all(Array.from({ length: CONCURRENCY }, worker));
      if (job === this.loadJob) progress(done, jobs.length, `${this.frames.length} frames loaded (${jobs.length} tiles)`);
      announce(`${this.frames.length} frames loaded`);
      if (job === this.loadJob) this.loaded = key;
    } catch (err) {
      if (job === this.loadJob) {
        progress(0, 1, `Loading failed: ${err.message}`);
        announce(`Loading failed: ${err.message}`);
        this.el.progress.classList.add("error");
      }
    } finally {
      if (job === this.loadJob) {
        this.busy = false;
        this.abort = null;
      }
      this.renderControls();
      this.update();
    }
  }

  /** Stop loading: requests in flight are aborted; tiles already loaded stay cached. */
  cancel() {
    if (!this.busy) return;
    this.abort?.abort();
    this.abort = null;
    this.loadJob++;
    this.busy = false;
    this.cancels++;
    const done = this.el.progressText.textContent.match(/^(\d+) \/ (\d+)/);
    this.el.progressText.textContent = done ? `Cancelled after ${done[1]} / ${done[2]}` : "Cancelled";
    this.el.status.textContent = this.el.progressText.textContent;
    this.el.progress.classList.add("error");
    this.renderControls();
    this.update();
  }
  // #endregion anim-load

  /** Size of the cache the frames need (rough), as text, and whether it is more than the cache holds. */
  sizeEstimate() {
    const p = this.slot.product;
    if (!p?.time || !this.frames.length || !this.bounds) return { text: "", warn: false };
    const key = this.loadKey();
    if (this.estimate?.key === key) return this.estimate;
    const zoom = toDeckViewState(this.viewState, this.catalog).zoom;
    const tiles = this.frames.reduce((n, t) => n + prefetchEstimate(p, this.slot.ctx(t, null), this.bounds, zoom), 0);
    const warn = tiles > TILE_CACHE_MAX;
    let text = `≈ ${tiles.toLocaleString()} tiles (kept in memory as compressed images)`;
    if (warn) text += `: more than the cache holds (${TILE_CACHE_MAX.toLocaleString()} tiles), so early frames will be fetched again; zoom in or pick fewer frames`;
    this.estimate = { key, text, warn };
    return this.estimate;
  }

  // #region anim-play
  togglePlay() {
    this.playing ? this.pause() : this.play();
  }

  play() {
    if (this.frames.length < 2) return;
    clearInterval(this.timer);
    this.playing = true;
    const fps = +this.el.speed.value;
    if (this.index >= this.frames.length - 1 && !this.el.loop.checked) this.show(0);
    this.timer = setInterval(() => {
      if (this.index >= this.frames.length - 1) {
        if (this.el.loop.checked) this.show(0);
        else this.pause();
      } else this.show(this.index + 1);
    }, 1000 / fps);
    this.renderControls();
  }

  pause() {
    clearInterval(this.timer);
    this.timer = null;
    this.playing = false;
    this.renderControls();
  }

  stepFrame(d) {
    if (!this.frames.length) return;
    this.pause();
    const n = this.frames.length;
    this.show(this.el.loop.checked ? (this.index + d + n) % n : Math.max(0, Math.min(n - 1, this.index + d)));
  }

  show(i) {
    if (i === this.index) return;
    this.index = i;
    this.renderControls();
    this.update();
  }
  // #endregion anim-play

  zoomBy(d) {
    this.viewState = clampViewState({ ...this.viewState, zoom: this.viewState.zoom + d }, this.catalog.limits, ...this.size);
    this.update();
  }

  /** Same center and zoom as another map's view state (switching tabs); before the map exists, when it is made. */
  matchView(vs) {
    const v = { target: [...vs.target], zoom: vs.zoom };
    if (!this.deck) {
      this.matched = v;
      return;
    }
    this.viewState = clampViewState(v, this.catalog.limits, ...this.size);
    this.update();
  }

  /** Back to the selected place (or Greater New Haven). */
  reset() {
    this.matched = null;
    this.viewState = placeViewState(this.catalog, this.place.current, ...this.size);
    this.update();
  }

  renderControls() {
    const p = this.slot.product;
    const step = p?.time?.step;
    const n = this.frames.length;
    const el = this.el;
    el.from.value = this.from ?? "";
    el.to.value = this.to ?? "";
    const steps = this.slot.steps;
    if (steps?.first?.()) el.from.min = el.to.min = dayOf(keyStart(steps.first(), step).toISOString());
    if (steps?.latest?.()) el.from.max = el.to.max = dayOf(keyStart(steps.latest(), step).toISOString());
    el.slider.max = String(Math.max(0, n - 1));
    el.slider.value = String(this.index);
    el.slider.disabled = n < 2;
    el.play.disabled = el.prev.disabled = el.next.disabled = n < 2;
    el.play.innerHTML = this.playing ? "&#10074;&#10074;" : "&#9654;";
    el.play.title = this.playing ? "Pause (space)" : "Play (space)";
    // A toggle button: its name stays "Play"; aria-pressed says whether it is playing.
    el.play.setAttribute("aria-pressed", String(this.playing));
    const t = this.frames[this.index];
    const tz = this.slot.tz;
    el.tz.hidden = !this.slot.subDaily;
    showTzToggle(el.tz, tz);
    el.date.textContent = t ? (steps?.label(t, tz) ?? keyLabel(t, step, { tz })) : "—";
    el.slider.setAttribute("aria-valuetext", t ? `${el.date.textContent} (frame ${this.index + 1} of ${n})` : "No frames");
    el.count.textContent = !p?.time
      ? "This image has no time dimension"
      : this.slot.loadingSteps
        ? "Finding imagery…"
        : `${n} frame${n === 1 ? "" : "s"}${this.truncated ? ` (the last ${MAX_FRAMES})` : ""}`;
    el.load.disabled = !n || this.busy;
    // Load and Cancel take each other's place: focus follows (WCAG 2.4.3).
    const had = document.activeElement;
    el.load.hidden = !!this.busy;
    el.cancel.hidden = !this.busy;
    if (had === el.load && el.load.hidden) el.cancel.focus();
    else if (had === el.cancel && el.cancel.hidden) el.load.focus();
    const size = this.slot.loadingSteps ? { text: "", warn: false } : this.sizeEstimate();
    el.size.textContent = size.text;
    el.size.classList.toggle("warn", size.warn);
    const stale = this.loaded && this.loaded !== this.loadKey();
    el.load.querySelector(".anim-load-label").textContent = this.loaded && !stale ? "Reload imagery" : "Load imagery";
    el.load.classList.toggle("primary", !this.loaded || stale);
    const tickKey = `${this.frames.join()}|${tz}`;
    if (el.ticks.dataset.key !== tickKey) {
      el.ticks.dataset.key = tickKey;
      el.ticks.innerHTML = this.frames
        .map((k, i) => `<span style="left:${n > 1 ? (100 * i) / (n - 1) : 50}%" title="${esc(steps?.label(k, tz) ?? k)}"></span>`)
        .join("");
    }
  }

  update() {
    if (this.pending || !this.deck) return;
    this.pending = requestAnimationFrame(() => {
      this.pending = null;
      this.render();
    });
  }

  render() {
    if (!this.active || !this.deck) return;
    const c = this.catalog;
    const [w, h] = this.size;
    this.bounds = viewBounds(this.viewState, c, w, h);
    this.slot.setView(this.bounds, slippyZoom(this.viewState.zoom));
    const p = this.slot.product;
    const status = this.slot.status();
    const layers = [backgroundLayer("anim-bg", c)];
    const t = this.frames[this.index];
    if (p && !status) {
      const extra = (k) => ({ time: this.slot.ctx(k, null), colors: this.slot.sel.c });
      // The last fully drawn frame (or, before any has finished, the one drawn last) stays
      // underneath until the current one has loaded, so frames never flash to the background.
      // One id prefix for both: a layer's id is the prefix, product and frame key, so the layer
      // that drew frame A is the same deck.gl layer, tiles and all, once it is underneath B (a
      // different prefix would make deck.gl replace it with a new, empty layer: a blink).
      const lid = `anim${this.cancels || ""}`;
      if (t !== this.drawing) [this.lastDrawn, this.drawing] = [this.drawing, t];
      const prev = this.shown ?? this.lastDrawn;
      if (prev && prev !== t) layers.push(...productLayers(lid, c, p, null, undefined, extra(prev)));
      if (t) {
        const cur = productLayers(lid, c, p, this.loading, undefined, extra(t));
        layers.push(...cur.map((l) => (l.clone ? l.clone({ onViewportLoad: () => this.frameLoaded(t) }) : l)));
      } else if (!p.time) layers.push(...productLayers("anim-cur", c, p, this.loading));
    }
    layers.push(...placeLayers("anim", this.place));
    this.deck.setProps({ viewState: toDeckViewState(this.viewState, c), layers });
    this.chrome.update(this.viewState, w, h);
    showNotices(
      this.noticeEl,
      [{ tag: "", status: status ?? (p?.time && this.slot.steps && !this.frames.length ? { kind: "empty", message: "No frames: no imagery in view between these dates." } : null) }],
      (name) => openCredentials(name),
    );
    const label = t ? this.slot.stepLabel(t) : "";
    const versions = t ? this.slot.versions(t, null) : null;
    const colors = this.slot.sel.c;
    const key = JSON.stringify([p?.id, label, versions, colors]);
    if (key !== this.titleKey) {
      this.titleKey = key;
      this.root.querySelector(".anim-title").innerHTML = p ? `<div class="title-block">${titleHTML(p, { time: label, t, native: t ? this.slot.nativeLabel(t) : null })}</div>` : "";
      this.root.querySelector(".anim-legend").innerHTML = p ? `<div class="key-block">${keyHTML(p, c, { versions, colors, edit: "anim" })}</div>` : "";
    }
    labelMap(this.mapEl, p && `Animation of ${[p.title || p.menu_title, label].filter(Boolean).join(", ")}`, this.place.current);
    this.renderControls();
  }

  frameLoaded(t) {
    if (this.frames[this.index] === t && this.shown !== t) {
      this.shown = t;
      this.update();
    }
  }
}
