// Bundles entry.js (deck.gl) into website/vendor/:
//   deck-gl.js      the ES module imported by website/js/
//   versions.json   the resolved package versions in the bundle
//
//   cd scripts/website/vendor && npm ci && npm run build

import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import * as esbuild from "esbuild";

const here = dirname(fileURLToPath(import.meta.url));
const out = join(here, "../../../website/vendor");
mkdirSync(out, { recursive: true });

// #region bundle
const main = await esbuild.build({
  entryPoints: [join(here, "entry.js")],
  outfile: join(out, "deck-gl.js"),
  bundle: true,
  format: "esm",
  platform: "browser",
  target: "es2022",
  minify: true,
  legalComments: "linked",
  logLevel: "info",
  metafile: true,
});
// #endregion bundle

const pkgs = new Set();
for (const f of Object.keys(main.metafile.inputs)) {
  const m = f.match(/node_modules\/((?:@[^/]+\/)?[^/]+)\//);
  if (m) pkgs.add(m[1]);
}
const versions = Object.fromEntries(
  [...pkgs].sort().map((p) => [p, JSON.parse(readFileSync(join(here, "node_modules", p, "package.json"), "utf8")).version]),
);
writeFileSync(join(out, "versions.json"), `${JSON.stringify(versions, null, 1)}\n`);
console.log(`${Object.keys(versions).length} packages -> website/vendor/versions.json`);
