variable "name" {
  description = "Name prefix: the website's resources are named after it, the tiler's after \"<name>-tiler\"."
  type        = string
  default     = "multi-resolution-new-haven"
}

variable "environment" {
  description = "Environment tag of the website's resources (Dev, Stage or Prod); the tiler's come from the caller's provider default_tags."
  type        = string
  default     = "Prod"
}

variable "site_region" {
  description = "Region of the website's bucket and IAM resources (CloudFront is global)."
  type        = string
  default     = "us-east-1"
}

variable "price_class" {
  description = "CloudFront price class of both distributions."
  type        = string
  default     = "PriceClass_100"
}

variable "domain_name" {
  description = "Custom hostname for the website (see the site module)."
  type        = string
  default     = null
}

variable "attach_domain" {
  description = "Serve the website at domain_name once its certificate is issued (see the site module)."
  type        = bool
  default     = false
}

variable "extra_tags" {
  description = "Tags added to the website's resources (the tiler's come from the caller's provider default_tags)."
  type        = map(string)
  default     = {}
}

variable "tiler_cors_origins" {
  description = "CORS origins of the tiler's API: [\"*\"] (default) makes it public, any site may use it; null allows only the website and extra_cors_origins. Authentication, if needed later: docs/tiler/single-api.md."
  type        = list(string)
  default     = ["*"]
}

variable "extra_cors_origins" {
  description = "Origins allowed to call the place search (and the tiler, with tiler_cors_origins = null) besides the website, e.g. a local copy of the site for testing."
  type        = list(string)
  default     = []
}

variable "tiler_lambda_memory" {
  description = "Tiler Lambda memory (MB) per regional deployment."
  type        = map(number)
  default     = { nasa = 5120, noaa = 2048, ecmwf = 2048 } # nasa: NISAR mosaics peak at ~4.3 GB
}

variable "tiler_reserved_concurrency" {
  description = "Cap on concurrent tiler executions per deployment (cost guard): the default caps the tiler at ~$23/h with every instance busy (see the tiler module)."
  type        = map(number)
  default     = { nasa = 60, noaa = 60, ecmwf = 30 }
}

variable "tiler_snap_start" {
  description = "Tiler Lambda SnapStart per regional deployment: fast cold starts, but each version's cached snapshot is billed around the clock (see the tiler module). Off by default: the zip package starts in seconds without it."
  type        = map(bool)
  default     = { nasa = false, noaa = false, ecmwf = false }
}

variable "tiler_packaging" {
  description = "Tiler Lambda packaging: zip (managed Python runtime; default) or image (container images in ECR)"
  type        = string
  default     = "zip"
}

variable "tiler_upstream_mode" {
  description = "Outside providers' tiles (Planetary Computer, Esri, GIBS): proxy (fetched by the tiler, cached in CloudFront) or redirect"
  type        = string
  default     = "proxy"
}

variable "tiler_limits" {
  description = "Request limits of the tiler's public API (see the tiler module's `limits`), e.g. { max_window_days = 180 }; empty: the defaults in limits.py"
  type        = map(string)
  default     = {}
}

variable "tiler_router" {
  description = "A router Lambda in front of each regional tiler (needs tiler_packaging = \"zip\"): metadata, outside providers and PMTiles start in about a second, without the tiler"
  type        = bool
  default     = true
}

variable "tiler_router_memory" {
  description = "Router Lambda memory (MB)"
  type        = number
  default     = 1024
}

variable "tiler_pmtiles" {
  description = "Hybrid tiles: a PMTiles bucket and AWS Batch build environment per region; pre-generated tiles are served before rendering"
  type        = bool
  default     = false
}

variable "tiler_pmtiles_batch_max_vcpus" {
  description = "Per region: vCPUs of PMTiles builds running at once"
  type        = number
  default     = 32
}

variable "tiler_keep_versions" {
  description = "Published tiler Lambda versions to keep per deployment, the live one included."
  type        = number
  default     = 1
}

variable "tiler_throttling_rate_limit" {
  description = "Tiler API Gateway steady-state requests per second, per deployment."
  type        = number
  default     = 100
}

variable "tiler_throttling_burst_limit" {
  description = "Tiler API Gateway burst, per deployment."
  type        = number
  default     = 200
}

variable "tiler_origin_shield" {
  description = "CloudFront Origin Shield in front of each tiler region."
  type        = bool
  default     = true
}

variable "tiler_image_platform" {
  description = "Docker platform of the tiler's Lambda image (linux/arm64 or linux/amd64)."
  type        = string
  default     = "linux/arm64"
}

variable "places" {
  description = "Place search (the website's search box) through Amazon Location Places (../places)."
  type        = bool
  default     = true
}

variable "places_throttling_rate_limit" {
  description = "Place search requests per second (all users together); bounds the Places bill."
  type        = number
  default     = 5
}

variable "places_throttling_burst_limit" {
  description = "Place search burst above the rate."
  type        = number
  default     = 10
}

variable "secrets_version" {
  description = "Bump to write new tiler secret values (with the variables below set)."
  type        = number
  default     = 1
}

variable "secret_recovery_days" {
  description = "Secrets Manager recovery window on deletion (0 deletes at once, e.g. for test deployments)."
  type        = number
  default     = 7
}

variable "earthdata_username" {
  description = "NASA Earthdata Login username (tiler, titiler-cmr)."
  type        = string
  default     = null
  ephemeral   = true
  sensitive   = true
}

variable "earthdata_password" {
  description = "NASA Earthdata Login password (tiler, titiler-cmr)."
  type        = string
  default     = null
  ephemeral   = true
  sensitive   = true
}

variable "cds_api_key" {
  description = "Copernicus CDS API key (tiler, ERA5-Land ARCO Zarr)."
  type        = string
  default     = null
  ephemeral   = true
  sensitive   = true
}

variable "guard" {
  description = "Cost guard on the website and tiler: CloudFront traffic alarms, a kill switch and a budget backstop (tiler module, guard.tf)."
  type        = bool
  default     = true
}

variable "alert_emails" {
  description = "Addresses for cost-guard warnings, kill reports and budget alerts (each confirms an SNS subscription by email)."
  type        = list(string)
  default     = []
}

variable "guard_budget_usd" {
  description = "Monthly budget backstop (USD): email at 80% spent and forecast 100%, kill at 100% spent; null: no budget."
  type        = number
  default     = 50
}

variable "guard_budget_filters" {
  description = "Budget cost filters (see the tiler module); default: the services the app uses, account-wide."
  type        = map(list(string))
  default     = { Service = ["Amazon CloudFront", "AWS Lambda", "Amazon API Gateway", "Amazon DynamoDB", "Amazon Location Service"] }
}
