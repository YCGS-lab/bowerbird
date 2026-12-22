# The whole thing: the website (../aws: S3 + CloudFront + deploy user/role),
# the tiler it reads cloud-only datasets from (../tiler: three regional
# Lambda + HTTP API deployments behind CloudFront) and its place search
# (../places: a Lambda + HTTP API in front of Amazon Location Places), wired
# together:
#
#   - the website's env.json is written by the site module with
#     services.api = the tiler's URL (its OGC API: every map's tiles) and
#     services.places = the place search's (and the repository's other
#     settings from website/env.json), so the maps and the search box work
#     as deployed;
#   - the tiler's API is public (tiler_cors_origins, default "*": any site
#     may draw its maps; CloudFront still keeps callers off API Gateway with
#     its origin secret); the place search only allows the website's origin
#     (plus extra_cors_origins, e.g. a local copy of the site) in CORS.
#
# The tiler's providers (aws, aws.nasa, aws.noaa, aws.ecmwf) come from the
# caller, whose default_tags tag its resources; the site module configures
# its own provider from site_region and tags with Service / Environment /
# extra_tags. See examples/test.

terraform {
  # Ephemeral variables and write-only attributes (tiler secrets).
  required_version = ">= 1.11"

  required_providers {
    aws = {
      source                = "hashicorp/aws"
      version               = "~> 6.0"
      configuration_aliases = [aws.nasa, aws.noaa, aws.ecmwf]
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }
}

# region wiring
locals {
  # The site's origin (scheme and host), as browsers send it in `Origin`.
  site_origin = trimsuffix(module.site.url, "/")

  cors_origins = distinct(concat([local.site_origin], var.extra_cors_origins))

  # website/env.json from the repository, with the tiler and place search filled in.
  repo_env = jsondecode(file("${path.module}/../../website/env.json"))
  site_env = merge(local.repo_env, {
    services = merge(try(local.repo_env.services, {}), {
      api    = module.tiler.url
      places = var.places ? module.places[0].url : null
    })
  })
}
# endregion wiring

module "site" {
  source = "../aws"

  name          = var.name
  environment   = var.environment
  region        = var.site_region
  price_class   = var.price_class
  domain_name   = var.domain_name
  attach_domain = var.attach_domain
  extra_tags    = var.extra_tags

  env = local.site_env
}

module "tiler" {
  source = "../tiler"
  providers = {
    aws       = aws
    aws.nasa  = aws.nasa
    aws.noaa  = aws.noaa
    aws.ecmwf = aws.ecmwf
  }

  name         = "${var.name}-tiler"
  price_class  = var.price_class
  cors_origins = var.tiler_cors_origins != null ? var.tiler_cors_origins : local.cors_origins

  lambda_memory          = var.tiler_lambda_memory
  reserved_concurrency   = var.tiler_reserved_concurrency
  snap_start             = var.tiler_snap_start
  packaging              = var.tiler_packaging
  keep_versions          = var.tiler_keep_versions
  throttling_rate_limit  = var.tiler_throttling_rate_limit
  throttling_burst_limit = var.tiler_throttling_burst_limit
  image_platform         = var.tiler_image_platform
  origin_shield          = var.tiler_origin_shield

  # The single API the website draws every map from (docs/tiler/single-api.md).
  ogc                     = true
  upstream_mode           = var.tiler_upstream_mode
  limits                  = var.tiler_limits
  router                  = var.tiler_router
  router_memory           = var.tiler_router_memory
  pmtiles                 = var.tiler_pmtiles
  pmtiles_batch_max_vcpus = var.tiler_pmtiles_batch_max_vcpus

  # Cost guard: watches and, if it trips, disables the website's distribution too.
  guard                        = var.guard
  alert_emails                 = var.alert_emails
  guard_extra_distribution_ids = [module.site.distribution_id]
  # The place search is billed per request: watched and stopped with the tiler.
  guard_extra_functions = var.places ? [{ name = module.places[0].function_name, region = module.places[0].region }] : []
  guard_extra_apis      = var.places ? [module.places[0].api_id] : []
  guard_budget_usd      = var.guard_budget_usd
  guard_budget_filters  = var.guard_budget_filters

  secrets_version      = var.secrets_version
  secret_recovery_days = var.secret_recovery_days
  earthdata_username   = var.earthdata_username
  earthdata_password   = var.earthdata_password
  cds_api_key          = var.cds_api_key
}

# Place search (the default provider's region; Amazon Location Places is regional).
module "places" {
  source = "../places"
  count  = var.places ? 1 : 0

  name                   = "${var.name}-places"
  cors_origins           = local.cors_origins
  throttling_rate_limit  = var.places_throttling_rate_limit
  throttling_burst_limit = var.places_throttling_burst_limit
}
