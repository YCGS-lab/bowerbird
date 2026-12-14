import { Animation } from "./animation.js";
import { loadCatalog } from "./catalog.js";
import { initCredentialsDialog, loadEnv, onCredentialsChange } from "./env.js";
import { Grid } from "./grid.js";
import { fitLatitudeAxis } from "./mapview.js";
import { DISPLAYS, Place, PlaceControls, SearchBox } from "./location.js";
import { isOpen } from "./picker.js";
import { decodeSel, encodeSel } from "./slot.js";
import { colorEditorOpen } from "./colors-ui.js";
import { calendarOpen } from "./timecontrol.js";
import { onTzChange, setTzMode, tzMode } from "./tz.js";
import { Viewer } from "./viewer.js";

// Skip link: focus the main content without touching the URL's hash (the app's state).
document.querySelector(".skip-link").addEventListener("click", (e) => {
  e.preventDefault();
  document.getElementById("main").focus();
});

// Keyboard shortcuts dialog (footer button)
const shortcuts = document.getElementById("shortcuts-dialog");
document.getElementById("shortcuts-button").addEventListener("click", () => shortcuts.showModal());

// Footer copyright year, kept current (index.html has the year of the last edit).
document.getElementById("copyright-year").textContent = new Date().getFullYear();

const TABS = ["viewer", "grid", "animation"];

// Selections in the URL hash: "<dataset>/<product>[@<time>[..<end>]][;option=value...]"
// (see slot.js; an "@<view>" suffix from older links is ignored).

async function main() {
  await loadEnv();
  initCredentialsDialog();
  let catalog;
  try {
    catalog = await loadCatalog();
  } catch (err) {
    return fatal(
      `Could not load <code>catalog.json</code> (${err.message}).`,
      "Build it with <code>uv run scripts/website/build_catalog.py</code>, then serve it with <code>just serve</code> (Caddy) and open <code>http://localhost:8000/</code>.",
    );
  }
  if (catalog.isEmpty) {
    return fatal(
      "No images in the catalog.",
      "Run the datasets' <code>website-layers.py</code> scripts, then re-run <code>uv run scripts/website/build_catalog.py</code>.",
    );
  }

  // The selected place, from the URL (before the maps, which start there).
  const params = new URLSearchParams(location.hash.slice(1));
  const place = new Place(catalog);
  place.current = place.decode(params.get("loc"));
  if (DISPLAYS.includes(params.get("pd"))) place.display = params.get("pd");
  // times of day in UTC or local time (a link without tz= keeps this browser's setting)
  if (params.get("tz") === "local" || params.get("tz") === "utc") setTzMode(params.get("tz"));

  fitLatitudeAxis();
  const viewer = new Viewer(document.getElementById("viewer"), catalog, place);
  const grid = new Grid(document.getElementById("grid"), catalog, place);
  const animation = new Animation(document.getElementById("animation"), catalog, place);
  window.app = { catalog, place, viewer, grid, animation }; // for debugging from the console
  // #region credentials-change
  // Entering or clearing an API key unlocks / locks datasets everywhere.
  onCredentialsChange(() => {
    for (const k of ["a", "b"]) viewer.slots[k].refresh(0), viewer.slotChanged(k);
    for (const s of grid.slots) s.ts.refresh(0), grid.renderSlot(s);
    grid.update();
    animation.refresh();
  });
  // #endregion credentials-change

  // #region url-restore
  // ----- restore state from the URL -----------------------------------
  const a = decodeSel(catalog, params.get("a"));
  if (!a.id) Object.assign(a, decodeSel(catalog, defaultImage(catalog)));
  viewer.setSel("a", a);
  if (params.get("mode")) viewer.setMode(params.get("mode"));
  if (params.get("cs") === "0") viewer.setSyncColors(false);
  if (params.get("b")) {
    viewer.setSel("b", decodeSel(catalog, params.get("b")));
    viewer.setCompare(true);
  }
  if (params.get("g") !== null) {
    grid.restore({
      cols: +params.get("cols") || 2,
      slots: params
        .get("g")
        .split("|")
        .map((s) => decodeSel(catalog, s)),
    });
  }
  if (params.get("anim")) {
    // "<id>[;cm=...;cr=...]": the image and its colors (slot.js encodeSel)
    const as = decodeSel(catalog, params.get("anim"));
    animation.restore(as.id, params.get("from"), params.get("to"), as.c);
  }
  // #endregion url-restore

  // ----- tabs -----------------------------------------------------------
  const tabs = document.querySelectorAll("[role=tab]");
  let tab = "viewer";
  const showTab = (name, { carry = true } = {}) => {
    // The image travels between the viewer and the animation, with its date / the frame shown, and the
    // map's center and zoom.
    if (carry && tab === "viewer" && name === "animation") {
      animation.matchView(viewer.viewState);
      animation.adopt(viewer.slots.a.sel);
    }
    if (carry && tab === "animation" && name === "viewer") {
      const sel = animation.handoff(viewer.slots.a.sel);
      if (sel) viewer.setSel("a", sel);
      viewer.matchView(animation.viewState);
    }
    tab = name;
    // Roving tabindex: the selected tab is the tab stop.
    tabs.forEach((t) => {
      t.setAttribute("aria-selected", t.dataset.tab === name);
      t.tabIndex = t.dataset.tab === name ? 0 : -1;
    });
    for (const t of TABS) document.getElementById(t).hidden = name !== t;
    document.body.classList.toggle("grid-active", name === "grid");
    grid.setActive(name === "grid");
    animation.setActive(name === "animation");
    if (name === "viewer") viewer.update();
    saveState();
  };
  tabs.forEach((t) => t.addEventListener("click", () => showTab(t.dataset.tab)));
  // Arrow keys / Home / End move between the tabs and select them (ARIA APG tabs).
  document.querySelector("[role=tablist]").addEventListener("keydown", (e) => {
    const list = [...tabs];
    const i = list.indexOf(document.activeElement);
    if (i < 0) return;
    const j = { ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: list.length - 1 }[e.key];
    if (j === undefined) return;
    e.preventDefault();
    const t = list[(j + list.length) % list.length];
    t.focus();
    showTab(t.dataset.tab);
  });

  // ----- place search ---------------------------------------------------------
  // Suggestions are biased towards the center of the map in view.
  const centerOf = (b) => b && [(b[0] + b[2]) / 2, (b[1] + b[3]) / 2];
  new SearchBox(document.getElementById("place-search"), place, {
    near: () => centerOf(tab === "grid" ? grid.bounds : tab === "animation" ? animation.bounds : viewer.bounds),
  });
  // A new place, or "Go to place": every map goes there.
  const goToPlace = () => {
    viewer.reset();
    grid.reset();
    animation.reset();
  };
  place.onChange(() => {
    goToPlace();
    saveState();
  });
  new PlaceControls(document.getElementById("place-controls"), place, { onRecenter: goToPlace });
  // Dot, box or hidden: the maps redraw where they are.
  place.onDisplayChange(() => {
    viewer.update();
    grid.update();
    animation.update();
    saveState();
  });
  // UTC or local time: every time label and control (as if each image's selection changed)
  onTzChange(() => {
    for (const s of [viewer.slots.a, viewer.slots.b, ...grid.slots.map((g) => g.ts), animation.slot]) s?.onChange?.();
    saveState();
  });

  // #region keyboard
  // ----- keyboard shortcuts -------------------------------------------------
  document.addEventListener("keydown", (e) => {
    // Only while the open tab's panel or its map has focus, not page-wide (WCAG 2.1.4); never while
    // typing, or on a control with its own use for the key (Space presses a button, arrows move a
    // slider; on a map, arrows pan it).
    if (e.ctrlKey || e.metaKey || e.altKey || isOpen() || calendarOpen() || colorEditorOpen() || !(e.target instanceof Element)) return;
    const panel = document.getElementById(tab);
    const onMap = e.target.matches("canvas") && !e.key.startsWith("Arrow");
    const inPanel = panel.contains(e.target) || e.target.id === "main" || (tab === "grid" && !!e.target.closest("#grid-deck"));
    if (!inPanel) return;
    if (!onMap && e.target.closest("input, select, textarea, dialog, button, a, canvas, [role=slider], [role=tab], [contenteditable]")) return;
    if (tab === "viewer" && e.key === "[") viewer.step("a", -1);
    else if (tab === "viewer" && e.key === "]") viewer.step("a", 1);
    else if (tab === "viewer" && e.key === ",") viewer.stepTime("a", -1);
    else if (tab === "viewer" && e.key === ".") viewer.stepTime("a", 1);
    else if (tab === "animation" && e.key === " ") animation.togglePlay();
    else if (tab === "animation" && e.key === "ArrowLeft") animation.stepFrame(-1);
    else if (tab === "animation" && e.key === "ArrowRight") animation.stepFrame(1);
    else if (e.key === "0" && (tab === "viewer" || tab === "grid")) (tab === "viewer" ? viewer : grid).reset();
    else return;
    e.preventDefault();
  });
  // #endregion keyboard

  // #region url-save
  // ----- state -> URL -------------------------------------------------------
  let lastHash = "";
  function saveState() {
    const p = new URLSearchParams();
    if (tab !== "viewer") p.set("tab", tab);
    const v = viewer.state;
    p.set("a", encodeSel(catalog, v.a));
    if (v.b) {
      p.set("b", encodeSel(catalog, v.b));
      p.set("mode", v.mode);
      if (!v.syncColors) p.set("cs", "0");
    }
    const g = grid.state;
    if (g.slots.some((s) => s?.id)) {
      p.set("cols", g.cols);
      p.set("g", g.slots.map((s) => encodeSel(catalog, s)).join("|"));
    }
    const an = animation.state;
    if (an.id) {
      p.set("anim", encodeSel(catalog, { id: an.id, auto: true, o: {}, f: {}, c: an.c }));
      if (an.from) p.set("from", an.from);
      if (an.to) p.set("to", an.to);
    }
    if (place.current?.id !== "new-haven") p.set("loc", place.encode());
    if (place.display !== "dot") p.set("pd", place.display);
    if (tzMode() === "local") p.set("tz", "local");
    const hash = p.toString();
    if (hash !== lastHash) {
      lastHash = hash;
      history.replaceState(null, "", `#${hash}`);
    }
  }
  viewer.onChange = saveState;
  grid.onChange = saveState;
  animation.onChange = saveState;
  // #endregion url-save

  showTab(TABS.includes(params.get("tab")) ? params.get("tab") : "viewer", { carry: false });
}

/** First image shown: Landsat true color (live, no key needed) if built, else the first in the menu. */
function defaultImage(catalog) {
  return catalog.get("landsat/truecolor") ? "landsat/truecolor" : catalog.order[0];
}

function fatal(message, hint) {
  document.querySelector("main").innerHTML = `<div class="fatal"><p>${message}</p><p>${hint}</p></div>`;
}

main();
