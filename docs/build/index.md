# Build, deploy, test

The site needs no build step to run: its JavaScript runs as written. The
pieces around it do have tooling:

```mermaid
flowchart TB
  subgraph tooling["Tooling"]
    Vendor["scripts/website/vendor<br/>npm + esbuild"]
    Bench["benchmark/bench.mjs<br/>Playwright"]
    TF["terraform/aws"]
    Complete["terraform/complete<br/>site + tiler + place search"]
    Docs["docs/<br/>VitePress"]
  end
  Vendor -->|"just vendor"| Site[("website/<br/>vendor/ is committed")]
  Site --> Serve["Caddy (just serve)<br/>local"]
  Bench -->|"drives"| CF
  Site -->|"just deploy: aws s3 sync"| S3[("S3 bucket")] --> CF["CloudFront<br/>HTTPS, HTTP/2 + 3"]
  TF -.->|"creates"| S3 & CF
  Complete -.->|"calls, writes env.json"| TF
  Docs -->|"GitHub Actions"| Pages[("GitHub Pages")]
```

| Piece | What | Page |
|---|---|---|
| Vendored bundle | deck.gl as one committed ES module, rebuilt with `just vendor` | [Vendored bundle](./vendor) |
| Local server | Caddy (`just serve`): `website/` over HTTP on localhost | [Local development](./local) |
| Hosting | Terraform: private S3 bucket behind CloudFront, plus a minimal deploy identity; `just deploy` | [Deployment](./deploy) |
| Website and tiler | `terraform/complete`: the hosting, the tiler and the place search in one configuration, wired to each other | [Website and tiler together](./complete) |
| Documentation | These pages: VitePress in `docs/`, published to GitHub Pages by a GitHub Actions workflow | [Documentation site](./docs-site) |
| Tests | A before/after benchmark of two deployments in headless Chromium | [Benchmark](./benchmark) |

## Tests

The website's JavaScript has no unit tests. It is checked by loading every
product against a tile API (locally or deployed) and measured by the
benchmark. The rest is tested:

- **Tiler:** `pytest` in `tiler/tests`
  ([Running and testing](/tiler/operations#tests-and-checks)).
- **Terraform:** `tofu test` in `terraform/tiler` and `terraform/complete`
  plans each configuration with mocked providers and checks it
  ([plan tests](/tiler/infrastructure#plan-tests),
  [wiring](./complete#tests)).
- **AWS:** `scripts/aws-tests/*.sh` deploy tagged test copies in AWS, check
  them, destroy them and prove nothing is left: the site
  ([Deployment](./deploy#test)), the site with the tiler
  ([Website and tiler together](./complete#tests)) and the tiler alone
  ([on AWS](/tiler/operations#on-aws-the-test-deployment)).
- **Docs:** the docs workflow also builds every pull request that touches
  the docs or the code they include, so a broken snippet or a dead link
  fails before merging ([Documentation site](./docs-site#publishing)).
