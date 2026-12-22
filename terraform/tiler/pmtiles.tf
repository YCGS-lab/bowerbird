# Hybrid dispatcher (pmtiles = true): pre-generated PMTiles per region, served
# by the dispatcher before it renders (tiler/src/ycgs_titiler/ogc/hybrid.py).
#   - one private bucket per region, holding the archives of the products its
#     deployment serves (read in-region by the tiler and router Lambdas);
#   - AWS Batch on Fargate per region (scaled to zero when idle), running the
#     tiler image's `batch` target next to the data. Jobs are submitted by
#     scripts/pmtiles/submit.py, which also writes each bucket's index.json.
# See docs/tiler/single-api.md.

module "pmtiles_store_nasa" {
  count     = var.pmtiles ? 1 : 0
  source    = "./modules/pmtiles-store"
  providers = { aws = aws.nasa }
  name      = "${var.name}-pmtiles"
}

module "pmtiles_store_noaa" {
  count     = var.pmtiles ? 1 : 0
  source    = "./modules/pmtiles-store"
  providers = { aws = aws.noaa }
  name      = "${var.name}-pmtiles"
}

module "pmtiles_store_ecmwf" {
  count     = var.pmtiles ? 1 : 0
  source    = "./modules/pmtiles-store"
  providers = { aws = aws.ecmwf }
  name      = "${var.name}-pmtiles"
}

locals {
  # Bucket names are known before the buckets exist ("<name>-pmtiles-<region>").
  pmtiles_buckets = var.pmtiles ? {
    nasa  = module.pmtiles_store_nasa[0].bucket
    noaa  = module.pmtiles_store_noaa[0].bucket
    ecmwf = module.pmtiles_store_ecmwf[0].bucket
  } : {}
  pmtiles_bucket_arns = [for b in values(local.pmtiles_buckets) : "arn:aws:s3:::${b}"]
  batch_tag           = "batch-${local.image_tag}"
}

# The batch image (Dockerfile target `batch`), pushed to each region's repository.
resource "terraform_data" "batch_image" {
  for_each = var.pmtiles ? local.repositories : {}

  input            = local.batch_tag
  triggers_replace = [local.batch_tag, each.value, var.image_platform]

  provisioner "local-exec" {
    working_dir = local.app_dir
    interpreter = ["bash", "-c"]
    environment = {
      REPO     = each.value
      TAG      = local.batch_tag
      PLATFORM = var.image_platform
    }
    command = <<-EOT
      set -euo pipefail
      registry="$${REPO%%/*}"
      region="$(cut -d. -f4 <<<"$registry")"
      if aws ecr describe-images --region "$region" --repository-name "$${REPO#*/}" --image-ids imageTag="$TAG" >/dev/null 2>&1; then
        echo "$REPO:$TAG already pushed"
        exit 0
      fi
      aws ecr get-login-password --region "$region" | docker login --username AWS --password-stdin "$registry"
      docker buildx build --platform "$PLATFORM" --target batch --provenance=false --sbom=false --push -t "$REPO:$TAG" .
    EOT
  }
}

locals {
  batch_env = var.pmtiles ? {
    YCGS_PMTILES_BUCKETS = jsonencode(local.pmtiles_buckets)
  } : {}
  batch_secrets = {
    nasa  = [aws_secretsmanager_secret.earthdata.arn]
    noaa  = []
    ecmwf = [aws_secretsmanager_secret.cds.arn]
  }
}

module "pmtiles_batch_nasa" {
  count             = var.pmtiles ? 1 : 0
  source            = "./modules/pmtiles-batch"
  providers         = { aws = aws.nasa }
  name              = "${var.name}-pmtiles"
  image_uri         = "${local.repositories["nasa"]}:${terraform_data.batch_image["nasa"].output}"
  write_bucket_arns = local.pmtiles_bucket_arns
  secret_arns       = local.batch_secrets["nasa"]
  environment       = merge(local.batch_env, { TITILER_CMR_EARTHDATA_S3_DIRECT_ACCESS = "TRUE" })
  max_vcpus         = var.pmtiles_batch_max_vcpus
}

module "pmtiles_batch_noaa" {
  count             = var.pmtiles ? 1 : 0
  source            = "./modules/pmtiles-batch"
  providers         = { aws = aws.noaa }
  name              = "${var.name}-pmtiles"
  image_uri         = "${local.repositories["noaa"]}:${terraform_data.batch_image["noaa"].output}"
  write_bucket_arns = local.pmtiles_bucket_arns
  secret_arns       = local.batch_secrets["noaa"]
  environment       = local.batch_env
  max_vcpus         = var.pmtiles_batch_max_vcpus
}

module "pmtiles_batch_ecmwf" {
  count             = var.pmtiles ? 1 : 0
  source            = "./modules/pmtiles-batch"
  providers         = { aws = aws.ecmwf }
  name              = "${var.name}-pmtiles"
  image_uri         = "${local.repositories["ecmwf"]}:${terraform_data.batch_image["ecmwf"].output}"
  write_bucket_arns = local.pmtiles_bucket_arns
  secret_arns       = local.batch_secrets["ecmwf"]
  environment       = local.batch_env
  max_vcpus         = var.pmtiles_batch_max_vcpus
}
