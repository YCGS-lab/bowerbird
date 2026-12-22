// Page loads at random places: each site opened on a product at a place and time step, until the
// map settles (no data request pending for 1.5 s, at most 60 s).
//
//   node random-browser.mjs --places places.json [--per 2] [--out results.json] NAME=URL ...
//
// places.json is random_places.py --places-out (product, lon, lat, time). `--per` places per
// product. The map opens on a box around the place sized for the product's max zoom - 2 (a
// 1400 x 900 window). Sites take turns going first. Reported per load: settle time, the first
// tile's arrival, data requests and bytes (everything outside the site's own origin except
// fonts, plus its image-data/), and the map's notice, if any.

import { readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";

const require = createRequire(new URL("../ui-test/package.json", import.meta.url));
const { chromium } = require("playwright");

const args = process.argv.slice(2);
const opt = (name, dflt) => {
  const i = args.indexOf(`--${name}`);
  return i >= 0 ? args.splice(i, 2)[1] : dflt;
};
const PLACES = JSON.parse(readFileSync(opt("places", "places.json"), "utf8"));
const PER = +opt("per", 2);
const OUT = opt("out", null);
const W = 1400;
const H = 900;
const sites = args.map((a) => [a.slice(0, a.indexOf("=")), a.slice(a.indexOf("=") + 1)]);
if (!sites.length) throw new Error("usage: node random-browser.mjs --places places.json NAME=URL ...");

// Website ids of the API's collections (build_catalog.py COLLECTIONS)
const IDS = {
  "landsat-truecolor": "landsat/truecolor", "landsat-lst": "landsat/lst", "naip-truecolor": "naip/truecolor",
  "nisar-balanced": "nisar-gcov/balanced", "smap-rootzone": "smap/sm_rootzone", "viirs-lst": "viirs-lst/lst",
  "goes-lst": "goes-lst/lst", "viirs-nightlights": "viirs-nightlights/radiance", "chirps-precip": "chirps/precip",
  "3dep-hillshade": "3dep/hillshade", "3dep-elevation": "3dep/elevation", "ct-ortho-truecolor": "ct-ortho/truecolor",
  "ct-lidar-elevation": "ct-lidar/elevation", "aster-elevation": "aster-dem/elevation",
};
// Zoom of the first view: the products' max zoom (products.yaml) - 2
const ZOOM = {
  "landsat-truecolor": 9, "landsat-lst": 9, "naip-truecolor": 14, "nisar-balanced": 11, "smap-rootzone": 5,
  "viirs-lst": 6, "goes-lst": 5, "viirs-nightlights": 8, "chirps-precip": 5, "3dep-hillshade": 12,
  "3dep-elevation": 12, "ct-ortho-truecolor": 14, "ct-lidar-elevation": 14, "aster-elevation": 9,
};

function box(lon, lat, z) {
  const dlon = (W / (512 * 2 ** z)) * 360;
  const dlat = dlon * (H / W) * Math.cos((lat * Math.PI) / 180);
  const r = (v) => Math.round(v * 1e4) / 1e4;
  return [r(lon - dlon / 2), r(lat - dlat / 2), r(lon + dlon / 2), r(lat + dlat / 2)];
}

async function load(browser, site, pl) {
  const id = IDS[pl.product];
  const z = ZOOM[pl.product];
  const loc = `Bench|${box(pl.lon, pl.lat, z).join(",")}|${pl.lon},${pl.lat}`;
  const t = pl.time?.replace(/:00Z$/, "Z"); // the site's times: 2026-08-22T17:00Z
  const hash = new URLSearchParams({ a: t ? `${id}@${t}` : id, loc });
  const url = `${site.replace(/#.*$/, "")}#${hash}`;
  const origin = new URL(site).origin;
  const ctx = await browser.newContext({ viewport: { width: W, height: H } });
  const page = await ctx.newPage();
  const data = (u) => (!u.startsWith(origin) || u.includes("/image-data/")) && !/webfonts|fonts\.(googleapis|gstatic)/.test(u);
  let pending = 0;
  let last = Date.now();
  let requests = 0;
  let bytes = 0;
  let firstTile = null;
  const t0 = Date.now();
  page.on("request", (r) => {
    if (!data(r.url())) return;
    pending++;
    requests++;
    last = Date.now();
  });
  const done = async (r, ok) => {
    if (!data(r.url())) return;
    pending--;
    last = Date.now();
    if (!ok) return;
    const resp = await r.response().catch(() => null);
    const type = resp?.headers()["content-type"] ?? "";
    const tile = /image|octet-stream|npy|tiff/.test(type) || /\/\d+\/\d+\/\d+(@\dx)?(\.\w+)?(\?|$)/.test(r.url());
    if (firstTile === null && tile && resp?.ok()) firstTile = Date.now() - t0;
    const sizes = await r.sizes().catch(() => null);
    bytes += sizes ? sizes.responseBodySize : 0;
  };
  page.on("requestfinished", (r) => done(r, true));
  page.on("requestfailed", (r) => done(r, false));
  await page.goto(url);
  let timeout = false;
  for (;;) {
    await page.waitForTimeout(250);
    if (pending <= 0 && Date.now() - last > 1500 && (requests > 0 || Date.now() - t0 > 5000)) break;
    if (Date.now() - t0 > 60000) {
      timeout = true;
      break;
    }
  }
  const settleMs = Date.now() - t0 - (timeout ? 0 : 1500);
  const notice = await page
    .evaluate(() => [...document.querySelectorAll(".map-notice, .notice, [class*=notice]")].map((e) => e.textContent.trim()).filter(Boolean)[0] ?? null)
    .catch(() => null);
  await ctx.close();
  return { pid: pl.product, id, lon: pl.lon, lat: pl.lat, time: pl.time, zoom: z, settleMs, timeout, requests, bytes, firstTile, notice };
}

const byProduct = {};
for (const p of PLACES) (byProduct[p.product] ??= []).length < PER && byProduct[p.product].push(p);
const browser = await chromium.launch(process.env.CHROME ? { executablePath: process.env.CHROME } : {});
const out = [];
let k = 0;
for (const pls of Object.values(byProduct))
  for (const pl of pls) {
    const order = k++ % 2 ? [...sites].reverse() : sites;
    for (const [name, site] of order) {
      const r = { deployment: name, first: name === order[0][0], ...(await load(browser, site, pl)) };
      out.push(r);
      console.log(
        `${r.pid.padEnd(20)} ${String(r.lon).padStart(9)},${String(r.lat).padStart(8)} ${name.padEnd(5)} settle ${(r.settleMs / 1000).toFixed(1)}${r.timeout ? "+" : ""} s  first tile ${r.firstTile === null ? "-" : (r.firstTile / 1000).toFixed(1)} s  ${r.requests} req  ${(r.bytes / 1e6).toFixed(1)} MB${r.notice ? `  "${r.notice.slice(0, 60)}"` : ""}`,
      );
      if (OUT) writeFileSync(OUT, JSON.stringify(out, null, 1));
    }
  }
await browser.close();
