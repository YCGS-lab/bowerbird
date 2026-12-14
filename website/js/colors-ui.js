// The color editor: a popup by a colorbar's "Colors" button (mapview.js keyHTML) to choose
// another palette, narrow the range, reverse the palette and hide values outside the range,
// all in the browser (colors.js). One popup for every map, like the calendar's.

import { defaultStyle, normalizeStyle, paletteCSS, PALETTES } from "./colors.js";

const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[ch]);

let open = null; // {anchorSel, onClose}

function popup() {
  let el = document.getElementById("colors-popup");
  if (!el) {
    el = document.createElement("div");
    el.id = "colors-popup";
    el.className = "colors-popup";
    el.setAttribute("role", "dialog");
    el.setAttribute("aria-label", "Colors");
    el.hidden = true;
    document.body.append(el);
  }
  return el;
}

/** A step for the range inputs: about 1/255 of the product's range, rounded to 1, 2 or 5. */
function rangeStep(p) {
  const raw = (p.key.vmax - p.key.vmin) / 255;
  const e = 10 ** Math.floor(Math.log10(raw));
  return [1, 2, 5, 10].map((m) => m * e).find((s) => s >= raw);
}

const fmt = (v, step) => String(+v.toFixed(Math.max(0, -Math.floor(Math.log10(step)))));

/**
 * Open the editor by `anchor` for product `p` with `style` (null: the product's own).
 * `onChange(style)` on every change (null when back to the default); `note`: a line under the
 * title (e.g. that A and B change together).
 */
export function openColorEditor(anchor, p, style, { onChange, note = "" } = {}) {
  const el = popup();
  const d = defaultStyle(p);
  let s = { ...(style ?? d) };
  const log = p.key.scale === "log";
  const step = rangeStep(p);
  const swatch = (id) => `linear-gradient(to right, ${paletteCSS(p, id, false, 24).join(",")})`;
  const options = [{ id: "default", label: "Dataset's own" }, ...PALETTES]
    .map((x) => `<option value="${x.id}">${esc(x.label)}</option>`)
    .join("");
  el.innerHTML = `
    <div class="ce-head">
      <h2 class="ce-title" id="ce-title">Colors</h2>
      <button type="button" class="icon-btn ce-close" aria-label="Close" title="Close (Esc)">×</button>
    </div>
    <p class="ce-sub">${esc(p.key.label)}${note ? `<br />${esc(note)}` : ""}</p>
    <label class="ce-row">Palette <select class="ce-palette">${options}</select></label>
    <div class="ce-preview" aria-hidden="true"></div>
    <fieldset class="ce-range">
      <legend>Range${log ? " (log scale)" : ""}</legend>
      <label>Min <input type="number" class="ce-min" step="${log ? "any" : step}" min="${p.key.vmin}" max="${p.key.vmax}" /></label>
      <label>Max <input type="number" class="ce-max" step="${log ? "any" : step}" min="${p.key.vmin}" max="${p.key.vmax}" /></label>
      <input type="range" class="ce-min-slider" min="0" max="1000" aria-label="Minimum" />
      <input type="range" class="ce-max-slider" min="0" max="1000" aria-label="Maximum" />
      <p class="ce-help">Within the dataset's ${fmt(p.key.vmin, step)} to ${fmt(p.key.vmax, step)}: values beyond it were not sent.</p>
    </fieldset>
    <label class="ce-row ce-check"><input type="checkbox" class="ce-reverse" /> Reverse palette</label>
    <label class="ce-row">Outside the range
      <select class="ce-outside"><option value="clamp">End colors</option><option value="hide">Transparent</option></select></label>
    <div class="ce-actions"><button type="button" class="btn subtle ce-reset">Reset</button><button type="button" class="btn primary ce-done">Done</button></div>`;
  el.setAttribute("aria-labelledby", "ce-title");
  const $ = (sel) => el.querySelector(sel);
  // slider position (0-1000) <-> value, on the colorbar's scale
  const toPos = (v) => Math.round(1000 * (log ? Math.log(v / p.key.vmin) / Math.log(p.key.vmax / p.key.vmin) : (v - p.key.vmin) / (p.key.vmax - p.key.vmin)));
  const fromPos = (x) => (log ? p.key.vmin * (p.key.vmax / p.key.vmin) ** (x / 1000) : p.key.vmin + (x / 1000) * (p.key.vmax - p.key.vmin));
  const show = () => {
    $(".ce-palette").value = s.palette;
    $(".ce-preview").style.background = swatch(s.palette);
    $(".ce-preview").style.transform = s.reverse ? "scaleX(-1)" : "";
    if (document.activeElement !== $(".ce-min")) $(".ce-min").value = log ? +s.min.toPrecision(3) : fmt(s.min, step);
    if (document.activeElement !== $(".ce-max")) $(".ce-max").value = log ? +s.max.toPrecision(3) : fmt(s.max, step);
    $(".ce-min-slider").value = toPos(s.min);
    $(".ce-max-slider").value = toPos(s.max);
    $(".ce-reverse").checked = s.reverse;
    $(".ce-outside").value = s.outside;
  };
  let frame = 0;
  const change = (patch) => {
    s = { ...s, ...patch };
    // keep min below max (the one being moved pushes the other)
    if (s.max <= s.min) {
      const gap = log ? s.min * 1.01 : step;
      if ("min" in patch) s.max = Math.min(p.key.vmax, s.min + gap);
      else s.min = Math.max(p.key.vmin, s.max - gap);
    }
    s = normalizeStyle(p, s) ?? { ...d };
    show();
    // one redraw per frame while a slider is dragged
    cancelAnimationFrame(frame);
    frame = requestAnimationFrame(() => onChange?.(normalizeStyle(p, s)));
  };
  $(".ce-palette").addEventListener("change", (e) => change({ palette: e.target.value }));
  $(".ce-reverse").addEventListener("change", (e) => change({ reverse: e.target.checked }));
  $(".ce-outside").addEventListener("change", (e) => change({ outside: e.target.value }));
  $(".ce-min").addEventListener("change", (e) => Number.isFinite(+e.target.value) && e.target.value !== "" && change({ min: +e.target.value }));
  $(".ce-max").addEventListener("change", (e) => Number.isFinite(+e.target.value) && e.target.value !== "" && change({ max: +e.target.value }));
  $(".ce-min-slider").addEventListener("input", (e) => change({ min: fromPos(+e.target.value) }));
  $(".ce-max-slider").addEventListener("input", (e) => change({ max: fromPos(+e.target.value) }));
  $(".ce-reset").addEventListener("click", () => change({ ...d }));
  $(".ce-done").addEventListener("click", () => closeColorEditor());
  $(".ce-close").addEventListener("click", () => closeColorEditor());
  show();

  // the anchor may be redrawn (the key is rebuilt as the colors change): find it again by its id
  open = { anchorSel: anchor.dataset.cbEdit != null ? `[data-cb-edit="${CSS.escape(anchor.dataset.cbEdit)}"]` : null, anchor };
  el.hidden = false;
  const b = anchor.getBoundingClientRect();
  const w = el.offsetWidth || 320;
  el.style.left = `${Math.max(8, Math.min(b.left, window.innerWidth - w - 8))}px`;
  const h = el.offsetHeight || 380;
  // above the colorbar when there's no room below (the keys are under the map)
  el.style.top = `${b.bottom + 4 + h > window.innerHeight && b.top > h + 8 ? b.top - h - 4 : b.bottom + 4}px`;
  $(".ce-palette").focus({ preventScroll: true });
}

/** Close the editor; focus goes back to its "Colors" button. */
export function closeColorEditor({ refocus = true } = {}) {
  const el = document.getElementById("colors-popup");
  if (!el || el.hidden) return;
  el.hidden = true;
  el.innerHTML = "";
  if (refocus) {
    const a = (open?.anchor?.isConnected ? open.anchor : null) ?? (open?.anchorSel && document.querySelector(open.anchorSel));
    a?.focus({ preventScroll: true });
  }
  open = null;
}

export const colorEditorOpen = () => !!open;

document.addEventListener("pointerdown", (e) => {
  const el = document.getElementById("colors-popup");
  if (open && el && !el.contains(e.target) && !e.target.closest?.("[data-cb-edit]")) closeColorEditor({ refocus: false });
});
// Tabbing out of the editor closes it, leaving focus where it went (WCAG 2.4.3), as the calendar.
document.addEventListener("focusin", (e) => {
  const el = document.getElementById("colors-popup");
  if (open && el && !el.contains(e.target) && !e.target.closest?.("[data-cb-edit]")) closeColorEditor({ refocus: false });
});
document.addEventListener("keydown", (e) => {
  if (open && e.key === "Escape") {
    e.preventDefault();
    closeColorEditor();
  }
});
window.addEventListener("resize", () => closeColorEditor({ refocus: false }));
