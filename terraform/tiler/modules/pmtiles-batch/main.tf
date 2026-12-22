# One region's PMTiles build environment: AWS Batch on Fargate (Graviton),
# running the tiler image's batch target (python -m ycgs_titiler.pmtiles_build)
# next to the data. Idle cost: nothing (Fargate, scaled to zero); the image
# sits in ECR. From ycgs-tiler's pmtiles module (docs/tiler/single-api.md).

terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

variable "name" {
  type = string
}

variable "image_uri" {
  type = string
}

variable "write_bucket_arns" {
  type        = list(string)
  description = "PMTiles buckets jobs write to (every region's: tiles may travel, data doesn't)"
}

variable "secret_arns" {
  type        = list(string)
  description = "Secrets Manager secrets (JSON key/values) loaded as environment at start (Earthdata, CDS)"
  default     = []
}

variable "environment" {
  type    = map(string)
  default = {}
}

variable "vcpus" {
  type        = number
  description = "Default vCPUs per job (Fargate: 0.25-16); memory follows memory_mb"
  default     = 4
}

variable "memory_mb" {
  type    = number
  default = 16384
}

variable "max_vcpus" {
  type        = number
  description = "Cap on vCPUs running at once in this region (cost guard)"
  default     = 32
}

variable "tags" {
  description = "Tags for the Batch resources and (propagated) their jobs' tasks"
  type        = map(string)
  default     = {}
}

variable "timeout_hours" {
  type    = number
  default = 6
}

data "aws_region" "current" {}

data "aws_vpc" "default" {
  default = true
}

data "aws_subnets" "default" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default.id]
  }
  filter {
    name   = "default-for-az"
    values = ["true"]
  }
}

resource "aws_security_group" "jobs" {
  #checkov:skip=CKV2_AWS_5:Attached to the Batch compute environment
  name        = "${var.name}-batch"
  description = "PMTiles build jobs: outbound only"
  vpc_id      = data.aws_vpc.default.id
  egress {
    description = "Data sources, S3, STAC, CMR"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

data "aws_iam_policy_document" "ecs_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "execution" {
  name               = "${var.name}-exec-${data.aws_region.current.region}"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

resource "aws_iam_role_policy_attachment" "execution" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

resource "aws_iam_role" "job" {
  name               = "${var.name}-job-${data.aws_region.current.region}"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

data "aws_iam_policy_document" "job" {
  statement {
    sid       = "WriteArchives"
    actions   = ["s3:PutObject", "s3:GetObject", "s3:AbortMultipartUpload"]
    resources = [for b in var.write_bucket_arns : "${b}/*"]
  }
  statement {
    sid       = "ListArchives"
    actions   = ["s3:ListBucket"]
    resources = var.write_bucket_arns
  }
  statement {
    sid       = "ReadLandsat"
    actions   = ["s3:GetObject", "s3:ListBucket"]
    resources = ["arn:aws:s3:::usgs-landsat", "arn:aws:s3:::usgs-landsat/*"] # requester pays
  }
  dynamic "statement" {
    for_each = length(var.secret_arns) > 0 ? [1] : []
    content {
      sid       = "ReadSecrets"
      actions   = ["secretsmanager:GetSecretValue"]
      resources = var.secret_arns
    }
  }
}

resource "aws_iam_role_policy" "job" {
  name   = "pmtiles-build"
  role   = aws_iam_role.job.id
  policy = data.aws_iam_policy_document.job.json
}

resource "aws_cloudwatch_log_group" "jobs" {
  #checkov:skip=CKV_AWS_158:AWS-managed encryption is sufficient
  #checkov:skip=CKV_AWS_338:Short retention keeps costs down
  name              = "/aws/batch/${var.name}-${data.aws_region.current.region}"
  retention_in_days = 30
}

resource "aws_batch_compute_environment" "this" {
  name         = "${var.name}-fargate"
  tags         = var.tags
  type         = "MANAGED"
  service_role = null # the AWS Batch service-linked role

  compute_resources {
    type               = "FARGATE"
    max_vcpus          = var.max_vcpus
    subnets            = data.aws_subnets.default.ids
    security_group_ids = [aws_security_group.jobs.id]
  }
}

resource "aws_batch_job_queue" "this" {
  name     = var.name
  tags     = var.tags
  state    = "ENABLED"
  priority = 1
  compute_environment_order {
    order               = 1
    compute_environment = aws_batch_compute_environment.this.arn
  }
}

resource "aws_batch_job_definition" "this" {
  name                  = var.name
  type                  = "container"
  platform_capabilities = ["FARGATE"]
  propagate_tags        = true
  tags                  = var.tags

  timeout {
    attempt_duration_seconds = var.timeout_hours * 3600
  }

  container_properties = jsonencode({
    image            = var.image_uri
    command          = ["--help"]
    jobRoleArn       = aws_iam_role.job.arn
    executionRoleArn = aws_iam_role.execution.arn
    resourceRequirements = [
      { type = "VCPU", value = tostring(var.vcpus) },
      { type = "MEMORY", value = tostring(var.memory_mb) },
    ]
    runtimePlatform              = { cpuArchitecture = "ARM64", operatingSystemFamily = "LINUX" }
    fargatePlatformConfiguration = { platformVersion = "LATEST" }
    networkConfiguration         = { assignPublicIp = "ENABLED" }
    ephemeralStorage             = { sizeInGiB = 50 }
    environment = [for k, v in merge({
      AWS_REGION                         = data.aws_region.current.region
      YCGS_SECRET_ARNS                   = join(",", var.secret_arns)
      GDAL_CACHEMAX                      = "512"
      GDAL_DISABLE_READDIR_ON_OPEN       = "EMPTY_DIR"
      GDAL_INGESTED_BYTES_AT_OPEN        = "32768"
      GDAL_HTTP_MERGE_CONSECUTIVE_RANGES = "YES"
      GDAL_HTTP_MULTIPLEX                = "YES"
      GDAL_HTTP_VERSION                  = "2"
      VSI_CACHE                          = "TRUE"
      VSI_CACHE_SIZE                     = "50000000"
      PYTHONWARNINGS                     = "ignore"
    }, var.environment) : { name = k, value = v }]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        "awslogs-group"         = aws_cloudwatch_log_group.jobs.name
        "awslogs-region"        = data.aws_region.current.region
        "awslogs-stream-prefix" = "build"
      }
    }
  })
}

output "job_queue" {
  value = aws_batch_job_queue.this.name
}

output "job_definition" {
  value = aws_batch_job_definition.this.name
}

output "region" {
  value = data.aws_region.current.region
}

output "log_group" {
  value = aws_cloudwatch_log_group.jobs.name
}
