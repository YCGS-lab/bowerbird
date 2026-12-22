# Vendored bundle

`website/vendor/` holds deck.gl as files committed to the repository, built
by `scripts/website/vendor/`:

| File | What |
|---|---|
| `deck-gl.js` | One minified ES module (~1.0 MB, ~0.28 MB gzipped): deck.gl, everything the maps import from npm |
| `tz-lookup.js` | [`@photostructure/tz-lookup`](https://github.com/photostructure/tz-lookup) (CC0, 72 kB): the time zone at a longitude and latitude, for local times |
| `versions.json` | Every npm package in the bundles, with its version |

Before every tile came from the [tile API](/website/single-api), the folder
also held deck.gl-raster (in the same bundle), the COG decoder worker, the
LERC WebAssembly decoder and zarrita: 2.9 MB more.

## What goes in

::: code-group
<<< @/../scripts/website/vendor/entry.js [scripts/website/vendor/entry.js]
<<< @/../scripts/website/vendor/entry-tz.js [scripts/website/vendor/entry-tz.js]
:::

The site's modules import npm code only from these entry points; each is
its own bundle, so the site loads deck.gl and the time zone lookup separately.
`@deck.gl/mesh-layers` is in `package.json` because `@deck.gl/geo-layers`
needs it as a peer dependency; the site uses none of its layers.

## How it is built

::: code-group
<<< @/../scripts/website/vendor/build.mjs#bundle{js} [scripts/website/vendor/build.mjs#bundle]
:::

esbuild bundles each entry point into one ES module. `versions.json` is
written from the bundle's list of input files, so it shows exactly what
went into it.

```sh
just vendor            # = cd scripts/website/vendor && npm ci && npm run build
```

## Why bundle and commit <Badge type="warning" text="decision" />

::: warning Design decision
- **Only what is used.** deck.gl's own browser build (`deck.gl` on a CDN) is
  2.1 MB with every layer; the bundle has the nine exports the site uses.
- **No build step for the site.** The bundle is committed, so the local server and
  `aws s3 sync` work on a fresh clone, with no Node.js installed.
- **Pinned versions.** `package.json` pins exact versions and
  `package-lock.json` locks the rest. Updating is a deliberate step: change
  the versions, `just vendor`, and check the site.

**Cost:** a minified file in git. Its diffs are unreadable, so review an
update through `package.json`, `package-lock.json` and `versions.json`.
:::
