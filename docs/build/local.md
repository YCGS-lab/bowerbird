# Local development

```sh
just build                         # catalog.json (from the dataset specs; some need credentials)
just serve                         # http://localhost:8000/?service.api=<tile API URL>
```

## Local server <Badge type="warning" text="decision" />

`just serve` runs [Caddy](https://caddyserver.com/) with
`scripts/website/Caddyfile`: it serves `website/` only (the site needs
nothing outside it), on localhost only, with `Cache-Control: no-cache` so a
rebuilt catalog or edited module is seen at once.

::: code-group
<<< @/../scripts/website/Caddyfile [scripts/website/Caddyfile]
:::

Every image comes from the tile API, so the page needs one: a deployed
one, or the tiler run locally (`tiler/serve-local.sh`, port 8100), passed
in the page URL: `http://localhost:8000/?service.api=http://localhost:8100`
(or written to `website/env.json` as `{"services": {"api": "<url>"}}`).

## The justfile <Badge type="tip" text="standard" />

::: code-group
<<< @/../justfile [justfile]
:::

| Recipe | Does | Page |
|---|---|---|
| `download` | Picks the Landsat scene and NISAR granule if not yet picked, then runs every `download.py` | [Data pipeline](/pipeline/#running-it) |
| `build` | Runs every `create-cog.py` and `website-layers.py`, then writes `catalog.json` | [Data pipeline](/pipeline/#running-it) |
| `vendor` | Rebuilds `website/vendor/` | [Vendored bundle](./vendor) |
| `docs` | These pages at `http://localhost:5173/`, reloading on save | [Documentation site](./docs-site) |
| `deploy` | Runs `deploy_commands` from the production state in S3 | [Deployment](./deploy#deploy-identity) |
| `serve [port]` | This server | above |
| `prefill-lookups` | Pre-fills the tiler's lookup cache with New Haven's CMR searches | [Lookup cache](/tiler/lookup-cache#pre-filling-prefill-py) |

`download` and `build` stop at the first failure. Figures are made by
running a dataset's `visualize*.py` scripts directly.

## Without credentials

`build_catalog.py` needs only the dataset specs (`website/image-data/*.json`
from each `website-layers.py`), not the COGs: the tile API reads the data.
Products whose spec is missing are left out of the menu, so a partial build
still gives a working site.
