# Deployment (AWS)

`terraform/aws/` creates the hosting of the map viewer, Bowerbird: a
private S3 bucket holding a copy of `website/`, served by CloudFront over
HTTPS, and a deploy identity that can do nothing but update the site. It
works with Terraform or OpenTofu. These docs are published separately, to
GitHub Pages ([Documentation site](./docs-site)).

To deploy it together with the [tiler](/tiler/), with the website's
`env.json` pointing at it, use [`terraform/complete`](./complete): it calls
this module with `env` set, so the module writes `env.json` itself and its
`deploy_commands` leave that file alone.

```mermaid
flowchart TB
  User(("browser")) -->|"HTTPS, HTTP/2 or 3"| CF["CloudFront<br/>cache: CachingOptimized"]
  CF -->|"origin access control"| S3[("S3 bucket<br/>private, encrypted")]
  Dev(("developer")) -->|"access key"| U["IAM user<br/>may only assume the role"]
  U -->|"sts:AssumeRole"| R["deploy role<br/>sync bucket, invalidate cache"]
  R --> S3 & CF
```

## Bucket and CDN <Badge type="tip" text="standard" />

::: code-group
<<< @/../terraform/aws/main.tf#bucket-policy [terraform/aws/main.tf#bucket-policy]
<<< @/../terraform/aws/main.tf#cloudfront [terraform/aws/main.tf#cloudfront]
:::

The standard private-bucket pattern:
- All public access is blocked. The bucket policy denies non-HTTPS access
  and lets only this CloudFront distribution read objects, via origin
  access control.
- Objects are encrypted at rest. A lifecycle rule drops interrupted
  multipart uploads.
- CloudFront redirects HTTP to HTTPS, compresses responses, and uses AWS's
  managed "CachingOptimized" policy.

`http_version = "http2and3"` lets the browser multiplex many requests over
one connection.

A custom domain is optional and takes two steps: set `domain_name` to
request a certificate; once it is validated and issued, set
`attach_domain = true`. The steps are in `terraform.tfvars.example`.
Every resource is tagged with `Service` and `Environment`, as the FinOps
tagging policy requires (`versions.tf`).

## Deploy identity <Badge type="warning" text="decision" />

::: code-group
<<< @/../terraform/aws/iam.tf#deploy-role-policy [terraform/aws/iam.tf#deploy-role-policy]
<<< @/../terraform/aws/outputs.tf#deploy-commands [terraform/aws/outputs.tf#deploy-commands]
:::

::: warning Design decision: a key that can only assume a role
The long-lived access key belongs to an IAM user whose only permission is to
assume the deploy role. The role may list, read, write and delete objects in
this one bucket, and create invalidations on this one distribution. A leaked
key can therefore only overwrite this site. The secret key is in the
Terraform state, so `terraform.tfstate` must stay private (it is
git-ignored).
:::

`just deploy` reads `deploy_commands` from the state in the team's S3
state bucket and runs them. `aws s3 sync --delete` uploads `website/`
(including `catalog.json` and `vendor/`) with `Cache-Control: public,
max-age=300`. It leaves out `image-data/`: the dataset specs only feed
`build_catalog.py`, and the pre-built COGs there are no longer read by the
site. `--delete` does not remove excluded paths, so a bucket that had them
keeps them until `aws s3 rm s3://<site bucket>/image-data/ --recursive`. The invalidation then clears
CloudFront's cache.

## Test

```sh
scripts/aws-tests/site.sh            # apply, deploy, check, destroy, sweep (~30 min)
scripts/aws-tests/site.sh --keep     # keep it; destroy later with destroy.sh
```

`site.sh` applies `terraform/aws/examples/test` (every resource named
`ycgs-test-site-<run id>` and tagged `ycgs:purpose=test` with a delete-after
date, state under `.aws-tests/`), deploys `website/` exactly as documented
(the deploy user's key assumes the deploy role, then `deploy_commands`) and
checks what the viewer relies on:

::: code-group
<<< @/../scripts/aws-tests/lib.sh#checks [scripts/aws-tests/lib.sh#checks]
:::

Then it destroys everything, on success or failure, and runs `sweep.sh`.

- **`sweep.sh [run id]`** proves nothing is left: everything tagged
  `ycgs:purpose=test` in every enabled region, plus a by-name check
  (`ycgs-test-*`) of what the tagging API misses (IAM, CloudFront functions,
  cache policies and origin access controls, secrets pending deletion).
  Read-only; exits 1 if anything is found.
- **`destroy.sh <kind>-<run id>`** destroys a run whose cleanup failed or
  was skipped (`--keep`), then sweeps. Without arguments it lists the runs
  that still have state.
