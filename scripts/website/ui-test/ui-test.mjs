// Interactive UI test of the website, in headless Chromium: the clicks, drags and
// searches of a manual test pass (docs/build/ui-test.md), with checks after each.
//
//   npm ci && node ui-test.mjs [--site URL] [--out DIR] [--jobs 3] [--only REGEX]
//                              [--seed N] [--all-products] [--headed]
//
// --site: a deployment of website/ (default: the dev stack), or a local one with the
// dev services, e.g. "http://localhost:8000/?service.api=https://…&service.places=https://…".
//
// Sections (--only matches their names):
//   home            the default page: Landsat over New Haven; previous timestep a few times
//   edge            Landsat dates listed in a wide (1920 px) view, zoomed out 0-2x: each date's
//                   scenes must cover more than a sliver of the view
//   cloud           18 Sep 2026 at max cloud cover 10% (a message that names the filter); 1 Aug 2026 at 55%
//   pan             from 1 Aug 2026, pan to the northeast in steps, then zoom out
//   place           dot / box / hidden place marker; Go to place
//   ct:<product>    each Connecticut product: zoom, pan, zoom out and in, time steps
//   search:<where>  the place search: Niagara Falls, NY and a random place in CONUS,
//                   Alaska / Hawaii and abroad (--seed picks them; printed)
//   niagara:<ds>    every dataset at Niagara Falls: pan, zoom out and in, reset, time steps,
//                   compare (swipe with OpenStreetMap, spy, opacity), animation of the
//                   latest <= 5 timesteps (load, play, step, slider, speeds, loop)
//   conus:<ds>, akhi:<ds>, abroad:<ds>
//                   every dataset at the random places: pan, zoom, reset, time steps;
//                   datasets whose coverage misses the place must say so
//
// A dataset is its first product in the menu (--all-products: every product).
//
// Each step is PASS, WARN (worth a look: a blank map with no message, a map that
// never settled) or FAIL. A map "rendered" if enough of it differs from the gray
// no-data background; otherwise it must show a message (outside the coverage, no
// imagery, zoom in, locked). Out: report.md and results.json, and screenshots
// (swipe / spy / opacity comparisons are for a visual check of alignment).

import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { chromium } from "playwright";

const args = process.argv.slice(2);
const opt = (name, dflt) => {
  const i = args.indexOf(`--${name}`);
  return i >= 0 ? args.splice(i, 2)[1] : dflt;
};
const flag = (name) => {
  const i = args.indexOf(`--${name}`);
  return i >= 0 ? (args.splice(i, 1), true) : false;
};
const SITE = opt("site", "https://d18j0j0n5yvo0k.cloudfront.net/");
const OUT = opt("out", `ui-test-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-")}`);
const JOBS = +opt("jobs", 3);
const ONLY = opt("only", null);
const SEED = +opt("seed", Date.now() % 100000);
const ALL_PRODUCTS = flag("all-products");
const HEADED = flag("headed");
const VIEWPORT = { width: 1600, height: 1000 };
const IDLE_TIMEOUT = 90000;
mkdirSync(join(OUT, "shots"), { recursive: true });

// ---------------------------------------------------------------------------
// Places
// ---------------------------------------------------------------------------

let seed = SEED;
const rand = () => ((seed = (seed * 1103515245 + 12345) % 2147483648) / 2147483648);
const pick = (xs) => xs[Math.floor(rand() * xs.length)];
// Searched as written; the suggestion picked is the first whose title starts with the city.
const CONUS = ["Boise, ID", "Tulsa, OK", "Fresno, CA", "Duluth, MN", "Asheville, NC", "El Paso, TX", "Spokane, WA", "Savannah, GA", "Omaha, NE", "Flagstaff, AZ", "Burlington, VT", "Pueblo, CO"];
const AKHI = ["Anchorage, AK", "Fairbanks, AK", "Juneau, AK", "Honolulu, HI", "Hilo, HI", "Kahului, HI"];
const ABROAD = ["Lyon, France", "Krakow, Poland", "Nairobi, Kenya", "Marrakesh, Morocco", "Osaka, Japan", "Hanoi, Vietnam", "Perth, Australia", "Hobart, Australia"];
const PLACES = {
  niagara: { query: "Niagara Falls", match: /^Niagara Falls, NY/ },
  conus: pick(CONUS),
  akhi: pick(AKHI),
  abroad: pick(ABROAD),
};
for (const k of ["conus", "akhi", "abroad"]) {
  const q = PLACES[k];
  PLACES[k] = { query: q, match: new RegExp(`^${q.split(",")[0]}`) };
}

// ---------------------------------------------------------------------------
// In the page
// ---------------------------------------------------------------------------

// #region instrument
/** Installed before the app's scripts: counts tile requests (LoadingState.start, mapview.js). */
function instrument() {
  window.__started = 0;
  let app;
  Object.defineProperty(window, "app", {
    configurable: true,
    get: () => app,
    set(v) {
      app = v;
      const proto = Object.getPrototypeOf(v.viewer.loading);
      const start = proto.start;
      proto.start = function () {
        window.__started++;
        return start.call(this);
      };
    },
  });
  /**
   * For viewer A's dates from `since` listed in view: the share of the view its largest scene covers
   * (footprints, lon / lat), and the share of the view's middle 90% (time.js insetBox, 5% off each
   * side), which is what the site lists dates by.
   */
  window.__sceneShares = (since) => {
    const v = window.app.viewer;
    const s = v.slots.a;
    const [W, S, E, N] = v.bounds;
    const clipArea = (ring, [w, so, e, n]) => {
      let pts = ring;
      for (const [inside, cut] of [
        [(q) => q[0] >= w, (a, c) => [w, a[1] + ((c[1] - a[1]) * (w - a[0])) / (c[0] - a[0])]],
        [(q) => q[0] <= e, (a, c) => [e, a[1] + ((c[1] - a[1]) * (e - a[0])) / (c[0] - a[0])]],
        [(q) => q[1] >= so, (a, c) => [a[0] + ((c[0] - a[0]) * (so - a[1])) / (c[1] - a[1]), so]],
        [(q) => q[1] <= n, (a, c) => [a[0] + ((c[0] - a[0]) * (n - a[1])) / (c[1] - a[1]), n]],
      ]) {
        const out = [];
        for (let i = 0; i < pts.length; i++) {
          const a = pts[i];
          const c = pts[(i + 1) % pts.length];
          if (inside(c)) {
            if (!inside(a)) out.push(cut(a, c));
            out.push(c);
          } else if (inside(a)) out.push(cut(a, c));
        }
        pts = out;
      }
      let A = 0;
      for (let i = 0; i < pts.length; i++) A += pts[i][0] * pts[(i + 1) % pts.length][1] - pts[(i + 1) % pts.length][0] * pts[i][1];
      return Math.abs(A) / 2;
    };
    const dx = (E - W) * 0.05;
    const dy = (N - S) * 0.05;
    const view = [W, S, E, N];
    const middle = [W + dx, S + dy, E - dx, N - dy];
    const share = (rings, box) =>
      rings.length ? Math.max(...rings.map((r) => clipArea(r, box))) / ((box[2] - box[0]) * (box[3] - box[1])) : 1;
    return (s.steps?.keys ?? [])
      .filter((k) => k >= since)
      .map((t) => {
        const rings = (s.steps.get(t)?.items ?? []).flatMap((i) => i.footprint ?? []);
        return { t, share: share(rings, view), middle: share(rings, middle) };
      });
  };
}
// #endregion instrument

/**
 * Wait until the open tab's map is idle for `quiet` ms: no timesteps being listed, no tile
 * requests pending, every deck.gl layer loaded, no redraw queued.
 */
async function idle(page, { quiet = 700, timeout = IDLE_TIMEOUT } = {}) {
  await page.waitForFunction(() => window.app, null, { timeout });
  return page.evaluate(
    async ({ quiet, timeout }) => {
      const app = window.app;
      const t0 = performance.now();
      let since = null;
      const tally = {};
      for (;;) {
        await new Promise((r) => setTimeout(r, 50));
        const tab = document.querySelector("[role=tab][aria-selected=true]")?.dataset.tab;
        const anim = tab === "animation";
        const v = app.viewer;
        const slots = anim ? [app.animation.slot] : [v.slots.a, ...(v.compare ? [v.slots.b] : [])];
        const loading = anim ? app.animation.loading : v.loading;
        const deck = anim ? app.animation.deck : v.deck;
        const reasons = [
          slots.some((s) => s.loadingSteps || s.status()?.kind === "loading") && "listing",
          loading.pending > 0 && "tiles",
          !(deck?.layerManager?.getLayers().every((l) => l.isLoaded) ?? false) && "layers",
          !!(anim ? app.animation.pending : v.pending) && "redraw",
        ].filter(Boolean);
        for (const r of reasons) tally[r] = (tally[r] ?? 0) + 1;
        const busy = reasons.length > 0;
        const now = performance.now();
        if (busy) since = null;
        else if (since === null) since = now;
        else if (now - since >= quiet) return { ms: since - t0 };
        if (now - t0 > timeout) {
          const why = [
            ...slots.filter((s) => s.loadingSteps || s.status()?.kind === "loading").map((s) => `listing ${s.sel.id}`),
            loading.pending > 0 ? `${loading.pending} tiles pending` : "",
            ...(deck?.layerManager?.getLayers().filter((l) => !l.isLoaded).map((l) => `layer ${l.id} loading`) ?? ["no deck"]),
          ].filter(Boolean);
          return { ms: now - t0, timeout: true, why: `${why.join(", ") || "now idle"}; busy samples: ${JSON.stringify(tally)}` };
        }
      }
    },
    { quiet, timeout },
  );
}

/** What a map shows: its notices ({kind, text}), its tile message, and the share of pixels drawn. */
async function mapState(page, which = "viewer") {
  const root = which === "anim" ? "#animation" : "#viewer";
  const info = await page.evaluate((root) => {
    const n = document.querySelector(`${root} .map-notice`);
    const m = document.querySelector(`${root} .map-message`);
    return {
      notices: n.hidden
        ? []
        : [...n.querySelectorAll(".notice")].map((x) => ({
            kind: [...x.classList].find((c) => c !== "notice"),
            text: x.querySelector(".notice-text")?.textContent ?? "",
          })),
      message: m.hidden ? "" : m.textContent.trim(),
    };
  }, root);
  return { ...info, ...(await pixels(page, which === "anim" ? "#anim-map" : "#viewer-map")) };
}

/**
 * Share of a map's pixels that are not the no-data gray (covered), and of those not white
 * either (data; white with dots is "no data in scene"), from a screenshot.
 */
async function pixels(page, selector, file = null) {
  const buf = await page.locator(selector).screenshot(file ? { path: file } : {});
  return page.evaluate(async (b64) => {
    const bmp = await createImageBitmap(await (await fetch(`data:image/png;base64,${b64}`)).blob());
    const c = new OffscreenCanvas(bmp.width, bmp.height);
    const g = c.getContext("2d");
    g.drawImage(bmp, 0, 0);
    const d = g.getImageData(0, 0, c.width, c.height).data;
    let bg = 0;
    let white = 0;
    const n = d.length / 4;
    for (let i = 0; i < d.length; i += 4) {
      const [r, gr, b] = [d[i], d[i + 1], d[i + 2]];
      if (Math.abs(r - 208) <= 8 && Math.abs(gr - 208) <= 8 && Math.abs(b - 208) <= 8) bg++;
      else if (r > 235 && gr > 235 && b > 235) white++;
    }
    return { covered: +(1 - bg / n).toFixed(4), data: +((n - bg - white) / n).toFixed(4) };
  }, buf.toString("base64"));
}

// ---------------------------------------------------------------------------
// Sections and steps
// ---------------------------------------------------------------------------

const results = []; // {section, step, status, ms, notes, shots}
const RANK = { PASS: 0, WARN: 1, FAIL: 2, SKIP: -1 };

class Section {
  constructor(name, page) {
    this.name = name;
    this.page = page;
    this.errors = [];
    page.on("pageerror", (e) => this.errors.push(e.message));
    this.bad5xx = 0;
    page.on("response", (r) => r.status() >= 500 && this.bad5xx++);
  }

  async step(name, fn) {
    const t0 = Date.now();
    const rec = (this.cur = { section: this.name, step: name, status: "PASS", ms: 0, notes: [], shots: [] });
    const nErrors = this.errors.length;
    try {
      await fn();
    } catch (err) {
      this.note("FAIL", err.message.split("\n")[0]);
      await this.shot("fail").catch(() => {});
    }
    for (const e of this.errors.slice(nErrors)) this.note("FAIL", `page error: ${e}`);
    rec.ms = Date.now() - t0;
    results.push(rec);
    const tag = rec.status === "PASS" ? "ok  " : rec.status.padEnd(4);
    console.log(`${tag} ${this.name} › ${name} (${(rec.ms / 1000).toFixed(1)} s)${rec.notes.length ? `: ${rec.notes.join("; ")}` : ""}`);
    return rec;
  }

  note(level, text) {
    if (RANK[level] > RANK[this.cur.status]) this.cur.status = level;
    this.cur.notes.push(level === "PASS" ? text : `${level}: ${text}`);
  }

  async shot(label, selector = "#main") {
    const file = `${this.name.replace(/[^\w-]+/g, "_")}-${label.replace(/[^\w-]+/g, "_")}-${this.cur.shots.length}.png`;
    await this.page.locator(selector).screenshot({ path: join(OUT, "shots", file) });
    this.cur.shots.push(file);
  }

  /** Wait for the map to settle (a WARN if it does not). */
  async idle(opts) {
    const r = await idle(this.page, opts);
    if (r.timeout) this.note("WARN", `still loading after ${Math.round(r.ms / 1000)} s (${r.why})`);
    return r;
  }

  /**
   * Check the map: drawn, or a message saying why not. `expect`: "outside" (the place is outside
   * the dataset's coverage: its message must show), "rendered" (must draw), or null.
   */
  async check(what, { which = "viewer", expect = null } = {}) {
    const st = await mapState(this.page, which);
    const kinds = st.notices.map((n) => n.kind);
    const desc = `${what}: ${st.notices.length ? st.notices.map((n) => `[${n.kind}] ${n.text}`).join(" ") : `drawn ${Math.round(st.covered * 100)}%`}`;
    if (/failed/.test(st.message)) this.note("FAIL", `${what}: ${st.message}`);
    if (kinds.includes("error")) this.note("FAIL", desc);
    else if (expect === "outside" && !kinds.includes("outside")) this.note("FAIL", `${desc} (expected an "unavailable here" message)`);
    else if (expect === "rendered" && (st.notices.length || st.covered < 0.03)) this.note("FAIL", `${desc} (expected imagery)`);
    else if (!st.notices.length && st.covered < 0.01) this.note("WARN", `${what}: blank map with no message`);
    else if (!st.notices.length && st.covered < 0.03) this.note("WARN", `${what}: almost empty (${(st.covered * 100).toFixed(1)}% drawn), no message`);
    else this.note("PASS", desc);
    return st;
  }

  // ----- actions ----------------------------------------------------------

  async open(hash = "") {
    const url = new URL(SITE);
    url.hash = hash;
    await this.page.goto("about:blank");
    await this.page.goto(url.toString());
    await this.page.waitForFunction(() => window.app);
  }

  async select(id, k = "a") {
    await this.page.evaluate(([k, id]) => window.app.viewer.select(k, id), [k, id]);
  }

  status(k = "a") {
    return this.page.evaluate((k) => window.app.viewer.slots[k].status(), k);
  }

  /** Zoom in (button) while the dataset says "zoom in"; true if it had to. */
  async ensureZoom() {
    let n = 0;
    while ((await this.status())?.kind === "zoom" && n < 8) {
      await this.page.click("#viewer-zoom-in");
      await this.idle();
      n++;
    }
    if (n) this.note("PASS", `zoomed in ${n}x past "Zoom in to view this dataset"`);
    return n > 0;
  }

  /** Drag a map by (dx, dy) px, in `steps` moves (the map's content follows the mouse). */
  async drag(dx, dy, { map = "#viewer-map", steps = 12 } = {}) {
    const b = await this.page.locator(map).boundingBox();
    const [x, y] = [b.x + b.width * 0.3, b.y + b.height * 0.6]; // left of a swipe divider
    await this.page.mouse.move(x, y);
    await this.page.mouse.down();
    for (let i = 1; i <= steps; i++) await this.page.mouse.move(x + (dx * i) / steps, y + (dy * i) / steps);
    await this.page.mouse.up();
  }

  viewState(k = "viewer") {
    return this.page.evaluate((k) => ({ ...window.app[k].viewState, target: [...window.app[k].viewState.target] }), k);
  }

  started() {
    return this.page.evaluate(() => window.__started);
  }

  /** Latest, then back `n` timesteps with the ◀ button (if the product has time steps). */
  async timeNav(n = 3, { expect = null } = {}) {
    const p = this.page;
    const latest = p.locator("#time-a .tc-latest");
    if (!(await latest.isVisible())) return this.note("PASS", "no time steps to step through");
    await latest.click();
    await this.idle();
    let t = await p.evaluate(() => window.app.viewer.slots.a.sel.t);
    await this.check(`latest (${t})`, { expect });
    for (let i = 0; i < n; i++) {
      const prev = p.locator("#time-a .tc-prev");
      if (await prev.isDisabled()) {
        this.note("PASS", `no timestep before ${t}`);
        break;
      }
      await prev.click();
      await this.idle();
      const t2 = await p.evaluate(() => window.app.viewer.slots.a.sel.t);
      if (!(t2 < t)) this.note("FAIL", `◀ went from ${t} to ${t2}`);
      t = t2;
      await this.check(`◀ ${t}`, { expect });
    }
  }
}

// ---------------------------------------------------------------------------
// Routines
// ---------------------------------------------------------------------------

/** Products to test: every dataset's first product (or every product). */
async function productsOf(page) {
  return page.evaluate((all) => {
    const c = window.app.catalog;
    const seen = new Set();
    return c.order
      .map((id) => c.get(id))
      .filter((p) => all || (!seen.has(p.dataset) && seen.add(p.dataset)))
      .map((p) => ({ id: p.id, dataset: p.dataset, time: !!p.time, step: p.time?.step ?? null, coverage: p.coverage ?? null, credential: p.requires?.credential ?? null }));
  }, ALL_PRODUCTS);
}

const outside = (p, point) => {
  if (!p.coverage || !point) return false;
  const [w, s, e, n] = p.coverage.bbox;
  return point[0] < w || point[0] > e || point[1] < s || point[1] > n;
};

/**
 * Whether the map is back at the place: centered where it opened (within 2 px) with the place's
 * box in view. (The zoom may differ a little from the first view's, which is fitted before the
 * page's layout has settled.)
 */
async function atPlace(sec, home) {
  const r = await sec.page.evaluate(() => {
    const v = window.app.viewer;
    return { vs: { zoom: v.viewState.zoom, target: [...v.viewState.target] }, bounds: v.bounds, bbox: window.app.place.current?.bbox ?? null };
  });
  const off = Math.hypot(r.vs.target[0] - home.target[0], r.vs.target[1] - home.target[1]) * 2 ** r.vs.zoom;
  const [w, s, e, n] = r.bounds;
  const inView = !r.bbox || (r.bbox[0] >= w - 1e-6 && r.bbox[1] >= s - 1e-6 && r.bbox[2] <= e + 1e-6 && r.bbox[3] <= n + 1e-6);
  if (off > 2) sec.note("FAIL", `not back at the place: ${off.toFixed(0)} px off`);
  else if (!inView) sec.note("FAIL", "the place's box is not all in view");
  else sec.note("PASS", `back at the place (zoom ${r.vs.zoom.toFixed(2)}; first view ${home.zoom.toFixed(2)})`);
}

/** Pan, zoom out and in, back to the place, and time steps: one dataset at the selected place. */
async function basics(sec, p, place) {
  const expect = outside(p, place.point) ? "outside" : null;
  let home;
  await sec.step(`${p.id}: open`, async () => {
    await sec.open(`loc=${encodeURIComponent(place.code)}&a=${encodeURIComponent(p.id)}`);
    await sec.idle();
    home = await sec.viewState();
    if (expect !== "outside") await sec.ensureZoom();
    await sec.check("first view", { expect });
  });
  if (expect === "outside") return { blocked: true };
  if ((await sec.status())?.kind === "credential") {
    sec.note("PASS", "locked (needs a key): skipped the rest");
    return { blocked: true };
  }
  await sec.step(`${p.id}: pan`, async () => {
    const n0 = await sec.started();
    await sec.drag(-250, 150);
    await sec.idle();
    await sec.drag(200, -300);
    await sec.idle();
    await sec.check("after panning");
    sec.note("PASS", `${(await sec.started()) - n0} tile requests`);
  });
  await sec.step(`${p.id}: zoom out, then in`, async () => {
    await sec.page.click("#viewer-zoom-out");
    await sec.idle();
    await sec.check("zoomed out");
    await sec.page.click("#viewer-zoom-in");
    await sec.idle();
    await sec.ensureZoom();
    await sec.check("zoomed back in");
  });
  await sec.step(`${p.id}: reset to the place`, async () => {
    await sec.page.click("#viewer-reset");
    await sec.idle();
    await atPlace(sec, home);
    await sec.ensureZoom();
    await sec.check("back at the place");
  });
  if (p.time)
    await sec.step(`${p.id}: time steps`, async () => {
      await sec.timeNav(3);
    });
  return { blocked: false };
}

/** Compare with OpenStreetMap: swipe, spy, opacity. */
async function compare(sec, p) {
  const page = sec.page;
  const other = p.id === "streetmap/osm" ? "streetmap/esri" : "streetmap/osm";
  await sec.step(`${p.id}: compare, swipe with ${other}`, async () => {
    await page.locator("#compare-toggle").check();
    await sec.select(other, "b");
    await page.click('#compare-mode [data-mode="swipe"]');
    await sec.idle();
    if (await page.locator(".swipe-handle").isHidden()) sec.note("FAIL", "no swipe divider");
    // the divider to 60%, by keyboard
    await page.locator(".swipe-handle").focus();
    for (let i = 0; i < 5; i++) await page.keyboard.press("ArrowRight");
    await sec.idle();
    const v = await page.locator(".swipe-handle").getAttribute("aria-valuenow");
    if (v !== "60") sec.note("FAIL", `divider at ${v}% after 5 → (expected 60%)`);
    await sec.idle();
    await sec.check("swipe");
    await sec.shot("swipe", "#viewer .viewer-frame");
  });
  await sec.step(`${p.id}: spy`, async () => {
    await page.click('#compare-mode [data-mode="spy"]');
    const b = await page.locator("#viewer-map").boundingBox();
    await page.mouse.move(b.x + b.width / 2, b.y + b.height / 2);
    await sec.idle();
    const ids = await page.evaluate(() => window.app.viewer.deck.props.layers.map((l) => l.id));
    if (!ids.includes("spy-ring")) sec.note("FAIL", "no spy lens");
    await sec.shot("spy", "#viewer .viewer-frame");
  });
  await sec.step(`${p.id}: opacity`, async () => {
    await page.click('#compare-mode [data-mode="opacity"]');
    const slider = page.locator("#opacity-slider");
    if (await slider.evaluate((el) => el.classList.contains("off"))) sec.note("FAIL", "opacity slider not shown");
    await slider.fill("25");
    await sec.idle();
    const o = await page.evaluate(() => window.app.viewer.opacity);
    if (o !== 0.25) sec.note("FAIL", `opacity ${o} (expected 0.25)`);
    await sec.check("opacity 25%");
    await sec.shot("opacity", "#viewer .viewer-frame");
    await page.locator("#compare-toggle").uncheck();
    await sec.idle();
  });
}

/** The animation of the latest <= 5 timesteps: load, play, step, slider, speeds, loop. */
async function animation(sec, p) {
  const page = sec.page;
  const anim = () =>
    page.evaluate(() => {
      const a = window.app.animation;
      return { n: a.frames.length, index: a.index, playing: a.playing, date: document.getElementById("anim-date").textContent };
    });
  let ok = true;
  await sec.step(`${p.id}: animation, latest 5 timesteps`, async () => {
    await page.click("#tab-animation");
    await sec.idle();
    // the range: the latest five timesteps in view (hourly: the latest day, every 6 hours)
    const range = await page.evaluate(() => {
      const a = window.app.animation;
      const steps = a.slot.steps;
      if (!steps) return null;
      if (a.slot.product.time.step === "hour") {
        const day = steps.latest().slice(0, 10);
        return { from: day, to: day, every: "6" };
      }
      const keys = steps.keys.slice(-5);
      const d = (k) => (k.length === 4 ? `${k}-01-01` : k.length === 7 ? `${k}-01` : k.slice(0, 10));
      // (several timesteps a day, e.g. SMAP: every timestep of those days)
      return { from: d(keys[0]), to: d(keys.at(-1)), expect: steps.keys.filter((k) => d(k) >= d(keys[0])).length };
    });
    if (!range) {
      ok = false;
      return sec.note("WARN", "no timesteps in view: no animation");
    }
    if (range.every) await page.selectOption("#anim-every", range.every);
    for (const [sel, v] of [["#anim-from", range.from], ["#anim-to", range.to]])
      await page.locator(sel).evaluate((el, v) => {
        el.value = v;
        el.dispatchEvent(new Event("change", { bubbles: true }));
      }, v);
    await sec.idle();
    const s = await anim();
    sec.note("PASS", `${s.n} frames, ${range.from} to ${range.to}`);
    if (s.n < 1) ok = false;
    if (s.n < 1) sec.note("FAIL", "no frames");
    else if (s.n > (range.expect ?? 5)) sec.note("WARN", `${s.n} frames (expected <= ${range.expect ?? 5})`);
  });
  if (!ok) return page.click("#tab-viewer");
  await sec.step(`${p.id}: animation, load imagery`, async () => {
    const t0 = Date.now();
    await page.click("#anim-load");
    await page.waitForFunction(() => !document.getElementById("anim-load").hidden && /loaded|failed|Cancelled/.test(document.querySelector(".anim-progress-text").textContent), null, { timeout: 240000 });
    const text = await page.locator(".anim-progress-text").textContent();
    sec.note(/failed/.test(text) ? "FAIL" : "PASS", `${text} in ${((Date.now() - t0) / 1000).toFixed(1)} s`);
    await sec.idle();
    await sec.check("first frame shown", { which: "anim" });
  });
  const n = (await anim()).n;
  if (n < 2) {
    await sec.step(`${p.id}: animation, play`, async () => sec.note("PASS", "one frame: nothing to play"));
    return page.click("#tab-viewer");
  }
  const toFrame = (i) =>
    page.locator("#anim-slider").evaluate((el, i) => {
      el.value = String(i);
      el.dispatchEvent(new Event("input", { bubbles: true }));
    }, i);
  await sec.step(`${p.id}: animation, frame by frame`, async () => {
    await toFrame(0);
    const dates = [(await anim()).date];
    for (let i = 1; i < n; i++) {
      await page.click("#anim-next");
      const s = await anim();
      if (s.index !== i) sec.note("FAIL", `▶| to frame ${s.index} (expected ${i})`);
      dates.push(s.date);
    }
    if (new Set(dates).size !== n) sec.note("FAIL", `frame dates not distinct: ${dates.join(", ")}`);
    await sec.idle();
    await sec.check(`last frame (${dates.at(-1)})`, { which: "anim" });
    for (let i = n - 2; i >= 0; i--) {
      await page.click("#anim-prev");
      const s = await anim();
      if (s.index !== i) sec.note("FAIL", `|◀ to frame ${s.index} (expected ${i})`);
      if (s.date !== dates[i]) sec.note("FAIL", `frame ${i} is ${s.date} going back, ${dates[i]} going forward`);
    }
    sec.note("PASS", `frames: ${dates.join(" → ")}`);
  });
  await sec.step(`${p.id}: animation, time slider`, async () => {
    for (const i of [n - 1, 0, Math.floor(n / 2)]) {
      await toFrame(i);
      const s = await anim();
      if (s.index !== i) sec.note("FAIL", `slider to ${i}: frame ${s.index}`);
    }
    await sec.idle();
    await sec.check(`middle frame (${(await anim()).date})`, { which: "anim" });
    await sec.shot("anim-middle", ".anim-frame");
  });
  await sec.step(`${p.id}: animation, play at each speed`, async () => {
    await page.locator("#anim-loop").check();
    for (const fps of ["0.5", "1", "2", "3"]) {
      await page.selectOption("#anim-speed", fps);
      await toFrame(0);
      await page.click("#anim-play");
      const wait = Math.round(1500 / +fps); // 1.5 frame intervals: on the second frame
      await page.waitForTimeout(wait);
      const s = await anim();
      await page.click("#anim-play"); // pause
      const after = await anim();
      if (!s.playing) sec.note("FAIL", `${fps} fps: not playing`);
      if (after.playing) sec.note("FAIL", `${fps} fps: did not pause`);
      if (s.index !== 1) sec.note("WARN", `${fps} fps: frame ${s.index} after ${wait} ms (expected 1)`);
    }
  });
  await sec.step(`${p.id}: animation, loop on and off`, async () => {
    await page.selectOption("#anim-speed", "3");
    await page.locator("#anim-loop").check();
    await toFrame(n - 1);
    await page.click("#anim-play");
    await page.waitForTimeout(500); // 1.5 frames at 3 fps
    let s = await anim();
    if (!s.playing || s.index !== 0) sec.note("FAIL", `looped: frame ${s.index}, playing ${s.playing} (expected frame 0, playing)`);
    await page.click("#anim-play");
    await page.locator("#anim-loop").uncheck();
    await toFrame(n - 2);
    await page.click("#anim-play");
    await page.waitForTimeout(1000); // 3 frames at 3 fps: stops at the end
    s = await anim();
    if (s.playing || s.index !== n - 1) sec.note("FAIL", `not looped: frame ${s.index}, playing ${s.playing} (expected the last frame, stopped)`);
    await page.locator("#anim-loop").check();
    await page.click("#tab-viewer");
    await sec.idle();
  });
}

// ---------------------------------------------------------------------------
// Sections
// ---------------------------------------------------------------------------

const places = {}; // key -> {name, code, point}

const sections = [];
const section = (name, fn, { phase = 1, viewport = VIEWPORT } = {}) => sections.push({ name, fn, phase, viewport });

section("home", async (sec) => {
  await sec.step("open the home page", async () => {
    const t0 = Date.now();
    await sec.open();
    await sec.idle();
    const s = await sec.page.evaluate(() => ({ id: window.app.viewer.slots.a.sel.id, t: window.app.viewer.slots.a.sel.t, place: window.app.place.current?.name }));
    if (s.id !== "landsat/truecolor") sec.note("FAIL", `image ${s.id} (expected landsat/truecolor)`);
    if (!/New Haven/.test(s.place)) sec.note("FAIL", `place ${s.place}`);
    await sec.check(`Landsat ${s.t}`, { expect: "rendered" });
    sec.note("PASS", `drawn ${((Date.now() - t0) / 1000).toFixed(1)} s after navigation`);
  });
  await sec.step("previous timestep x4", async () => {
    let t = await sec.page.evaluate(() => window.app.viewer.slots.a.sel.t);
    for (let i = 0; i < 4; i++) {
      await sec.page.click("#time-a .tc-prev");
      await sec.idle();
      const t2 = await sec.page.evaluate(() => window.app.viewer.slots.a.sel.t);
      if (!(t2 < t)) sec.note("FAIL", `◀ went from ${t} to ${t2}`);
      t = t2;
      await sec.check(`◀ ${t}`, { expect: "rendered" });
    }
  });
});

// Links from v0.8.2 that name images (or a tab) this version no longer has: a dialog lists them,
// and each slot they held shows Landsat true color instead.
section("old-links", async (sec) => {
  const cases = [
    ["viewer a and b", "a=prism/tmean&b=landsat-pan/pan", ["a", "b"]],
    ["grid", "tab=grid&g=icesat2/canopy_height|landsat/cir|ct-impervious-2023/classes", ["g0", "g2"]],
    ["animation", "tab=animation&anim=smap-prebuilt/sm_rootzone", ["anim"]],
    ["ICESat-2 tab", "tab=icesat2", []],
  ];
  for (const [name, hash, slots] of cases)
    await sec.step(`old link: ${name}`, async () => {
      await sec.open(hash);
      await sec.idle();
      const st = await sec.page.evaluate(() => {
        const d = document.getElementById("unavailable-dialog");
        const { viewer, grid, animation } = window.app;
        const ids = { a: viewer.slots.a.sel.id, b: viewer.slots.b.sel.id, anim: animation.slot.sel.id };
        grid.slots.forEach((g, i) => (ids[`g${i}`] = g.ts.sel.id));
        return { open: d.open, items: [...d.querySelectorAll("li")].map((li) => li.textContent), ids };
      });
      if (!st.open) sec.note("FAIL", "no dialog");
      else if (st.items.length !== Math.max(slots.length, 1)) sec.note("FAIL", `dialog lists ${st.items.join("; ")}`);
      const wrong = slots.filter((k) => st.ids[k] !== "landsat/truecolor");
      if (wrong.length) sec.note("FAIL", `not Landsat true color: ${wrong.map((k) => `${k}=${st.ids[k]}`).join(", ")}`);
      if (st.open && !wrong.length) sec.note("PASS", st.items.join("; "));
      await sec.shot(`old-${name.replace(/\W+/g, "_")}`, "body");
      await sec.page.click("#unavailable-dialog button[type=submit]").catch(() => {});
    });
});

// A wide map: a date whose scenes only touch the view's edge looks empty (reported: Landsat
// 29 Oct and 25 Jul 2026 over New Haven, zoomed out a little). For each view, every date listed
// since 1 Jun 2026 (max cloud cover 100%) is checked: the share of the view its largest scene
// covers, from the scenes' footprints.
section(
  "edge",
  async (sec) => {
    await sec.open("a=landsat/truecolor;cc=100");
    await sec.idle();
    for (const zoomOut of [0, 1, 2])
      await sec.step(`Landsat dates since 1 Jun 2026 in view, ${zoomOut ? `zoomed out ${zoomOut}x` : "New Haven"} (1920 px)`, async () => {
        if (zoomOut) await sec.page.click("#viewer-zoom-out");
        await sec.idle();
        const shares = await sec.page.evaluate(() => window.__sceneShares("2026-06-01"));
        // The site lists a date whose scenes reach the view's middle 90%: one outside it is a FAIL;
        // a scene that reaches it only with a corner (under 5% of the view) is worth a look.
        const bad = shares.filter((d) => d.middle <= 0);
        const thin = shares.filter((d) => d.middle > 0 && d.share < 0.05);
        const fmt = (d) => `${d.t} ${(d.share * 100).toFixed(1)}%`;
        if (bad.length) sec.note("FAIL", `listed, but the date's scenes miss the view's middle 90%: ${bad.map(fmt).join(", ")}`);
        if (thin.length) sec.note("WARN", `under 5% of the view: ${thin.map(fmt).join(", ")}`);
        sec.note("PASS", `${shares.length} dates listed`);
        const worst = [...shares].sort((a, b) => a.share - b.share)[0];
        if (worst && worst.share < 0.05) {
          await sec.page.evaluate((t) => window.app.viewer.slots.a.setTime({ t }), worst.t);
          await sec.idle();
          await sec.shot(`worst-${worst.t}`, "#viewer .viewer-frame");
          await sec.page.click("#time-a .tc-latest");
          await sec.idle();
        }
      });
  },
  { viewport: { width: 1920, height: 1080 } },
);

section("cloud", async (sec) => {
  await sec.step("18 Sep 2026, max cloud cover 10%", async () => {
    await sec.open("a=landsat/truecolor@2026-09-18");
    await sec.idle();
    await sec.check("default cloud cover");
    await sec.page.locator("#time-a [data-filter=cc]").evaluate((el) => {
      el.value = "10";
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await sec.idle();
    const st = await mapState(sec.page);
    const text = st.notices.map((n) => n.text).join(" ");
    if (!/not available/i.test(text)) sec.note("FAIL", `no "not available" message: ${text || "(none)"}`);
    else if (!/cloud cover/i.test(text)) sec.note("FAIL", `the message does not mention the cloud cover filter: "${text}"`);
    else sec.note("PASS", text);
    await sec.shot("cc10", "#viewer .viewer-frame");
  });
  await sec.step("1 Aug 2026, max cloud cover 55%", async () => {
    await sec.open("a=landsat/truecolor@2026-08-01;cc=55");
    await sec.idle();
    await sec.check("1 Aug 2026", { expect: "rendered" });
  });
});

section("pan", async (sec) => {
  await sec.step("pan to the northeast in steps (1 Aug 2026, 55%)", async () => {
    await sec.open("a=landsat/truecolor@2026-08-01;cc=55");
    await sec.idle();
    const n0 = await sec.started();
    for (let i = 1; i <= 6; i++) {
      await sec.drag(-200, 130); // content left and down: the view moves east and north
      await sec.idle();
      await sec.check(`pan ${i}`);
    }
    const n = (await sec.started()) - n0;
    sec.note(n ? "PASS" : "WARN", `${n} tile requests while panning`);
  });
  await sec.step("zoom out x3", async () => {
    for (let i = 1; i <= 3; i++) {
      const n0 = await sec.started();
      await sec.page.click("#viewer-zoom-out");
      await sec.idle();
      const st = await sec.check(`zoom out ${i}`);
      if ((await sec.started()) === n0 && !st.notices.length) sec.note("WARN", `zoom out ${i}: no new tiles requested`);
      else sec.note("PASS", `${(await sec.started()) - n0} tile requests`);
    }
    await sec.shot("zoomed-out", "#viewer .viewer-frame");
  });
});

section("place", async (sec) => {
  const page = sec.page;
  await sec.open();
  await sec.idle();
  const home = await sec.viewState();
  const EXPECT = { box: ["place-place-halo", "place-place-box"], hide: [], dot: ["place-place"] };
  for (const d of ["box", "hide", "dot"])
    await sec.step(`place marker: ${d}`, async () => {
      await page.click(`#place-controls [data-display="${d}"]`);
      await sec.idle();
      const ids = await page.evaluate(() => window.app.viewer.deck.props.layers.map((l) => l.id).filter((id) => id.startsWith("place")));
      if (JSON.stringify(ids) !== JSON.stringify(EXPECT[d])) sec.note("FAIL", `layers ${JSON.stringify(ids)} (expected ${JSON.stringify(EXPECT[d])})`);
      const checked = await page.getAttribute(`#place-controls [data-display="${d}"]`, "aria-checked");
      if (checked !== "true") sec.note("FAIL", "button not checked");
      const hash = new URLSearchParams(new URL(page.url()).hash.slice(1));
      if ((hash.get("pd") ?? "dot") !== d) sec.note("FAIL", `URL pd=${hash.get("pd")}`);
      await sec.shot(d, "#viewer .viewer-frame");
    });
  await sec.step("Go to place", async () => {
    await sec.drag(-400, 200);
    await page.click("#viewer-zoom-in");
    await sec.idle();
    await page.click("#place-controls .place-recenter");
    await sec.idle();
    await atPlace(sec, home);
  });
});

// Connecticut-only products, at New Haven
for (const id of ["ct-ortho/truecolor", "ct-ortho/cir", "ct-lidar/elevation", "ct-lidar/hillshade", "ct-lidar/surface"])
  section(`ct:${id}`, async (sec) => {
    await sec.open();
    const code = await sec.page.evaluate(() => window.app.place.encode());
    const point = await sec.page.evaluate(() => {
      const b = window.app.place.current.bbox;
      return [(b[0] + b[2]) / 2, (b[1] + b[3]) / 2];
    });
    const p = (await productsOf(sec.page)).find((x) => x.id === id) ?? { id, time: true };
    await basics(sec, p, { code, point });
  });

// Searches (phase 0: the sections that go there need them)
for (const [key, q] of Object.entries(PLACES))
  section(
    `search:${key}`,
    async (sec) => {
      await sec.step(`search "${q.query}", pick ${q.match}`, async () => {
        await sec.open();
        await sec.idle();
        const input = sec.page.locator(".ps-input");
        await input.click();
        await input.fill(q.query);
        const items = sec.page.locator(".ps-item.suggestion");
        await items.first().waitFor({ timeout: 20000 });
        const titles = (await items.allTextContents()).map((t) => t.replace(/^\s*⌖\s*/, "").trim());
        const i = titles.findIndex((t) => q.match.test(t));
        if (i < 0) throw new Error(`no suggestion matches ${q.match}: ${titles.join(" / ")}`);
        const title = titles[i];
        await items.nth(i).click();
        await sec.page.waitForFunction((t) => window.app.place.current?.name === t, title, { timeout: 20000 });
        await sec.idle();
        const r = await sec.page.evaluate(() => {
          const p = window.app.place.current;
          const b = window.app.viewer.bounds;
          return { name: p.name, code: window.app.place.encode(), point: p.point ?? [(p.bbox[0] + p.bbox[2]) / 2, (p.bbox[1] + p.bbox[3]) / 2], center: [(b[0] + b[2]) / 2, (b[1] + b[3]) / 2] };
        });
        const d = Math.hypot(r.center[0] - r.point[0], r.center[1] - r.point[1]);
        if (d > 0.2) sec.note("FAIL", `map centered ${d.toFixed(2)}° from ${r.name}`);
        places[key] = r;
        sec.note("PASS", `${r.name} (${r.point.map((v) => v.toFixed(3)).join(", ")})`);
        await sec.check(r.name);
        await sec.shot("place", "#viewer .viewer-frame");
      });
    },
    { phase: 0 },
  );

// Every dataset at each place (phase 2: once the searches are done; the product list is the
// catalog's, read in phase 1)
let PRODUCTS = null;
section(
  "catalog",
  async (sec) => {
    await sec.step("read the catalog", async () => {
      await sec.open();
      PRODUCTS = await productsOf(sec.page);
      sec.note("PASS", `${PRODUCTS.length} ${ALL_PRODUCTS ? "products" : "datasets"}: ${PRODUCTS.map((p) => p.id).join(", ")}`);
    });
  },
  { phase: 0 },
);

function placeSections() {
  const out = [];
  for (const key of ["niagara", "conus", "akhi", "abroad"]) {
    for (const p of PRODUCTS ?? []) {
      out.push({
        name: `${key}:${p.id}`,
        viewport: VIEWPORT,
        fn: async (sec) => {
          const place = places[key];
          if (!place) return sec.step(`${p.id}`, async () => sec.note("SKIP", `the search for ${key} failed`));
          const { blocked } = await basics(sec, p, place);
          if (key !== "niagara" || blocked) return;
          await compare(sec, p);
          if (p.time) await animation(sec, p);
        },
      });
    }
  }
  return out;
}

// ---------------------------------------------------------------------------
// Run
// ---------------------------------------------------------------------------

const launch = () =>
  chromium.launch({
    headless: !HEADED,
    // localhost over IPv4 (another local server may hold [::1] on the same port)
    args: ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist", "--host-resolver-rules=MAP localhost 127.0.0.1"],
  });
let browser = await launch();
let relaunching = null;

async function runSection(s) {
  // a browser that crashed (or was killed) is started again for the next sections
  if (!browser.isConnected()) {
    relaunching ??= launch().then((b) => ((browser = b), (relaunching = null)));
    await relaunching;
  }
  const context = await browser.newContext({ viewport: s.viewport });
  const page = await context.newPage();
  await page.addInitScript(instrument);
  const sec = new Section(s.name, page);
  const t0 = Date.now();
  try {
    await s.fn(sec);
  } catch (err) {
    results.push({ section: s.name, step: "(section)", status: "FAIL", ms: 0, notes: [err.message.split("\n")[0]], shots: [] });
    console.log(`FAIL ${s.name}: ${err.message.split("\n")[0]}`);
  } finally {
    if (sec.bad5xx) results.push({ section: s.name, step: "(server errors)", status: "WARN", ms: 0, notes: [`${sec.bad5xx} responses with HTTP 5xx`], shots: [] });
    sectionTimes[s.name] = Date.now() - t0;
    await context.close().catch(() => {});
  }
}

async function pool(list) {
  let next = 0;
  await Promise.all(
    Array.from({ length: JOBS }, async () => {
      while (next < list.length) await runSection(list[next++]);
    }),
  );
}

const sectionTimes = {};
const want = (name) => !ONLY || new RegExp(ONLY).test(name);
const t0 = Date.now();
console.log(`site ${SITE}\nseed ${SEED}: ${Object.values(PLACES).map((p) => p.query).join(" / ")}\njobs ${JOBS}, out ${OUT}\n`);
// The catalog and the searches (which the place sections need) first, alongside the others.
const needed = (s) => s.name === "catalog" || want(s.name) || ONLY.includes(s.name.split(":")[1]);
await pool([...sections.filter((s) => s.phase === 0 && needed(s)), ...sections.filter((s) => s.phase === 1 && want(s.name))]);
await pool(placeSections().filter((s) => want(s.name)));
const total = Date.now() - t0;
await browser.close().catch(() => {});

// ---------------------------------------------------------------------------
// Report
// ---------------------------------------------------------------------------

const count = (st) => results.filter((r) => r.status === st).length;
const fmt = (ms) => `${(ms / 1000).toFixed(1)} s`;
const lines = [
  `# UI test: ${SITE}`,
  "",
  `${new Date().toISOString()}; seed ${SEED}; places: ${Object.entries(places).map(([k, p]) => `${k} = ${p.name}`).join(", ")}; ${JOBS} at a time.`,
  "",
  `**Total ${fmt(total)}** (wall clock). ${count("PASS")} passed, ${count("WARN")} warnings, ${count("FAIL")} failed, ${count("SKIP")} skipped.`,
  "",
  "| Section | Time |",
  "| --- | --- |",
  ...Object.entries(sectionTimes).map(([s, ms]) => `| ${s} | ${fmt(ms)} |`),
  "",
  "| Status | Section | Step | Time | Notes | Screenshots |",
  "| --- | --- | --- | --- | --- | --- |",
  ...results
    .sort((a, b) => RANK[b.status] - RANK[a.status])
    .map((r) => `| ${r.status} | ${r.section} | ${r.step} | ${fmt(r.ms)} | ${r.notes.join("<br>").replace(/\|/g, "\\|")} | ${r.shots.map((f) => `[${f.split("-").at(-2)}](shots/${f})`).join(" ")} |`),
];
writeFileSync(join(OUT, "report.md"), `${lines.join("\n")}\n`);
writeFileSync(join(OUT, "results.json"), `${JSON.stringify({ site: SITE, seed: SEED, places, jobs: JOBS, totalMs: total, sectionTimes, results }, null, 1)}\n`);
console.log(`\nTotal ${fmt(total)}: ${count("PASS")} passed, ${count("WARN")} warnings, ${count("FAIL")} failed. ${join(OUT, "report.md")}`);
process.exitCode = count("FAIL") ? 1 : 0;
