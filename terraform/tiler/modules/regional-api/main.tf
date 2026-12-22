# One regional titiler deployment: Lambda (zip on the managed Python runtime or
# a container image; optional SnapStart; "live" alias) and an API Gateway HTTP
# API in front of it. With `router`, a small router Lambda takes the API and
# invokes the tiler for what it renders (docs/tiler/single-api.md).

terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

data "aws_region" "current" {}

# region iam
# --------------------------------------------------------------------------
# IAM

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "lambda" {
  name               = "${var.name}-${data.aws_region.current.region}"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

data "aws_iam_policy_document" "lambda" {
  statement {
    sid       = "Logs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.lambda.arn}:*"]
  }

  dynamic "statement" {
    for_each = length(var.secret_arns) > 0 ? [1] : []
    content {
      sid       = "ReadSecrets"
      actions   = ["secretsmanager:GetSecretValue"]
      resources = var.secret_arns
    }
  }

  dynamic "statement" {
    for_each = var.lookup_cache ? [1] : []
    content {
      sid       = "LookupCache"
      actions   = ["dynamodb:GetItem", "dynamodb:PutItem"]
      resources = [aws_dynamodb_table.lookups[0].arn]
    }
  }

  # Pre-generated PMTiles (the hybrid dispatcher reads them in-region)
  dynamic "statement" {
    for_each = length(var.read_buckets) > 0 ? [1] : []
    content {
      sid       = "ReadBuckets"
      actions   = ["s3:GetObject"]
      resources = [for b in var.read_buckets : "arn:aws:s3:::${b}/*"]
    }
  }
}

resource "aws_iam_role_policy" "lambda" {
  name   = "titiler"
  role   = aws_iam_role.lambda.id
  policy = data.aws_iam_policy_document.lambda.json
}
# endregion iam

# --------------------------------------------------------------------------
# Lambda

resource "aws_cloudwatch_log_group" "lambda" {
  #checkov:skip=CKV_AWS_158:AWS-managed encryption is sufficient for request logs
  #checkov:skip=CKV_AWS_338:Short retention (log_retention_days) keeps costs down
  name              = "/aws/lambda/${var.name}"
  retention_in_days = var.log_retention_days
}

# region gdal-env
locals {
  # titiler / titiler-cmr recommended GDAL settings for Lambda
  gdal_env = {
    GDAL_CACHEMAX                      = "200"
    GDAL_DISABLE_READDIR_ON_OPEN       = "EMPTY_DIR"
    GDAL_INGESTED_BYTES_AT_OPEN        = "32768"
    GDAL_HTTP_MERGE_CONSECUTIVE_RANGES = "YES"
    GDAL_HTTP_MULTIPLEX                = "YES"
    GDAL_HTTP_VERSION                  = "2"
    VSI_CACHE                          = "TRUE"
    VSI_CACHE_SIZE                     = "5000000"
    PYTHONWARNINGS                     = "ignore"
    AWS_EC2_METADATA_DISABLED          = "true"
  }
}
# endregion gdal-env

# region lambda
# region zip-artifacts
# Zip packages are deployed from S3 (over 50 MB), in the function's region.
locals {
  zip = var.package_type == "Zip"
}

resource "aws_s3_bucket" "artifacts" {
  #checkov:skip=CKV_AWS_18:Build artifacts; no access logging
  #checkov:skip=CKV_AWS_144:Rebuilt from source; no replication
  #checkov:skip=CKV_AWS_145:SSE-S3 is sufficient
  #checkov:skip=CKV2_AWS_62:No event notifications
  #checkov:skip=CKV_AWS_21:Keys are content hashes; no versioning
  #checkov:skip=CKV2_AWS_61:Old packages are small; no lifecycle
  count         = local.zip ? 1 : 0
  bucket        = "${var.name}-code-${data.aws_region.current.region}"
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "artifacts" {
  count                   = local.zip ? 1 : 0
  bucket                  = aws_s3_bucket.artifacts[0].id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "terraform_data" "upload" {
  for_each         = local.zip ? toset(var.router ? ["tiler", "router"] : ["tiler"]) : toset([])
  input            = "${each.key}-${var.zip_tag}.zip"
  triggers_replace = [var.zip_tag, aws_s3_bucket.artifacts[0].id]

  provisioner "local-exec" {
    interpreter = ["bash", "-c"]
    environment = {
      SRC    = "${var.zip_dir}/${each.key}.zip"
      DEST   = "s3://${aws_s3_bucket.artifacts[0].id}/${each.key}-${var.zip_tag}.zip"
      REGION = data.aws_region.current.region
    }
    command = "aws s3 cp --region \"$REGION\" --only-show-errors \"$SRC\" \"$DEST\""
  }
}
# endregion zip-artifacts

resource "aws_lambda_function" "this" {
  #checkov:skip=CKV_AWS_117:Reads public/Earthdata endpoints over the internet; a VPC would only add a NAT gateway
  #checkov:skip=CKV_AWS_116:Synchronous API; a dead-letter queue does not apply
  #checkov:skip=CKV_AWS_272:Images are built and pushed by this stack; no code signing
  #checkov:skip=CKV_AWS_173:Environment holds no credentials (only the CloudFront origin token); credentials come from Secrets Manager at init
  function_name = var.name
  role          = aws_iam_role.lambda.arn
  package_type  = var.package_type
  image_uri     = local.zip ? null : var.image_uri
  s3_bucket     = local.zip ? aws_s3_bucket.artifacts[0].id : null
  s3_key        = local.zip ? terraform_data.upload["tiler"].output : null
  runtime       = local.zip ? "python3.14" : null
  handler       = local.zip ? "ycgs_titiler.lambda_entry.handler" : null
  architectures = [var.architecture]
  memory_size   = var.memory_size
  timeout       = var.timeout
  publish       = true # the alias, SnapStart and version pruning all work on published versions

  ephemeral_storage {
    size = local.zip ? var.ephemeral_storage_mb : 512
  }

  reserved_concurrent_executions = coalesce(var.reserved_concurrency, -1)

  environment {
    variables = merge(local.gdal_env, var.environment, {
      YCGS_SECRET_ARNS  = join(",", var.secret_arns)
      YCGS_LOOKUP_TABLE = var.lookup_cache ? aws_dynamodb_table.lookups[0].name : ""
    })
  }

  # Off = no block: the provider then sends ApplyOn None, and reads None back as
  # no block (an explicit "None" block would show a change on every plan).
  dynamic "snap_start" {
    for_each = var.snap_start ? [1] : []
    content {
      apply_on = "PublishedVersions"
    }
  }

  logging_config {
    log_format            = "JSON"
    log_group             = aws_cloudwatch_log_group.lambda.name
    application_log_level = "INFO"
    system_log_level      = "WARN"
  }

  tracing_config {
    mode = "PassThrough"
  }

  depends_on = [aws_iam_role_policy.lambda]
}
# endregion lambda

# region alias
# API Gateway invokes the alias, i.e. the latest published (snapshotted) version.
resource "aws_lambda_alias" "live" {
  name             = "live"
  function_name    = aws_lambda_function.this.function_name
  function_version = terraform_data.version_active.output
}

# A published SnapStart version stays Pending for minutes while its snapshot
# is taken, and invoking it fails until then: wait before the alias moves.
resource "terraform_data" "version_active" {
  input            = aws_lambda_function.this.version
  triggers_replace = [aws_lambda_function.this.version]

  provisioner "local-exec" {
    interpreter = ["bash", "-c"]
    environment = {
      FN      = aws_lambda_function.this.function_name
      REGION  = data.aws_region.current.region
      VERSION = aws_lambda_function.this.version
    }
    command = <<-EOT
      set -euo pipefail
      for i in 1 2 3 4; do # the CLI waiter gives up after 5 min
        aws lambda wait published-version-active --region "$REGION" --function-name "$FN" --qualifier "$VERSION" && exit 0
      done
      exit 1
    EOT
  }
}
# endregion alias

# region prune-versions
# Delete old published versions (their SnapStart snapshots are billed while they exist).
# Runs after the alias moves, and again when keep_versions changes.
resource "terraform_data" "prune_versions" {
  triggers_replace = [aws_lambda_alias.live.function_version, var.keep_versions]

  provisioner "local-exec" {
    interpreter = ["bash", "-c"]
    environment = {
      FN     = aws_lambda_function.this.function_name
      REGION = data.aws_region.current.region
      KEEP   = var.keep_versions
      LIVE   = aws_lambda_alias.live.function_version
    }
    command = <<-EOT
      set -euo pipefail
      aws lambda list-versions-by-function --region "$REGION" --function-name "$FN" \
        --query 'Versions[?Version!=`$LATEST`].Version' --output text \
        | tr '\t' '\n' | sort -n | awk -v keep="$KEEP" '{v[NR]=$0} END {for (i = 1; i <= NR - keep; i++) print v[i]}' \
        | while read -r v; do
            if [ -n "$v" ] && [ "$v" != "$LIVE" ]; then
              aws lambda delete-function --region "$REGION" --function-name "$FN" --qualifier "$v"
            fi
          done
    EOT
  }
}
# endregion prune-versions

# region http-api
# --------------------------------------------------------------------------
# API Gateway HTTP API

resource "aws_apigatewayv2_api" "this" {
  name          = var.name
  protocol_type = "HTTP"
}

resource "aws_apigatewayv2_integration" "lambda" {
  api_id                 = aws_apigatewayv2_api.this.id
  integration_type       = "AWS_PROXY"
  integration_uri        = local.entry.invoke_arn
  payload_format_version = "2.0"
  timeout_milliseconds   = 30000
}

resource "aws_apigatewayv2_route" "default" {
  #checkov:skip=CKV_AWS_309:Public tile API; the app rejects requests without CloudFront's X-Origin-Verify header
  api_id    = aws_apigatewayv2_api.this.id
  route_key = "$default"
  target    = "integrations/${aws_apigatewayv2_integration.lambda.id}"
}

resource "aws_cloudwatch_log_group" "api" {
  #checkov:skip=CKV_AWS_158:AWS-managed encryption is sufficient for request logs
  #checkov:skip=CKV_AWS_338:Short retention (log_retention_days) keeps costs down
  name              = "/aws/apigateway/${var.name}"
  retention_in_days = var.log_retention_days
}

resource "aws_apigatewayv2_stage" "default" {
  api_id      = aws_apigatewayv2_api.this.id
  name        = "$default"
  auto_deploy = true

  default_route_settings {
    throttling_rate_limit  = var.throttling_rate_limit
    throttling_burst_limit = var.throttling_burst_limit
  }

  access_log_settings {
    destination_arn = aws_cloudwatch_log_group.api.arn
    format = jsonencode({
      requestId          = "$context.requestId"
      ip                 = "$context.identity.sourceIp"
      requestTime        = "$context.requestTime"
      method             = "$context.httpMethod"
      path               = "$context.path"
      status             = "$context.status"
      responseLength     = "$context.responseLength"
      integrationLatency = "$context.integrationLatency"
      integrationError   = "$context.integrationErrorMessage"
    })
  }
}
# endregion http-api

# region permission
resource "aws_lambda_permission" "api" {
  statement_id  = "AllowAPIGateway"
  action        = "lambda:InvokeFunction"
  function_name = local.entry.function_name
  qualifier     = local.entry.qualifier
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.this.execution_arn}/*/*"
}
# endregion permission

# region lookup-cache
# --------------------------------------------------------------------------
# Lookup cache (ycgs_titiler.lookups): CMR granule searches and GOES listings,
# shared by every execution environment; pruned weekly by the same image.

resource "aws_dynamodb_table" "lookups" {
  #checkov:skip=CKV_AWS_28:A cache: every item can be recomputed, so no point-in-time recovery
  #checkov:skip=CKV_AWS_119:Public catalog metadata; AWS-owned encryption is sufficient
  count        = var.lookup_cache ? 1 : 0
  name         = "${var.name}-lookups"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"

  attribute {
    name = "pk"
    type = "S"
  }

  ttl {
    attribute_name = "expires"
    enabled        = true
  }
}

resource "aws_iam_role" "prune" {
  count              = var.lookup_cache ? 1 : 0
  name               = "${var.name}-prune-${data.aws_region.current.region}"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

data "aws_iam_policy_document" "prune" {
  count = var.lookup_cache ? 1 : 0
  statement {
    sid       = "Logs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.prune[0].arn}:*"]
  }
  statement {
    sid       = "LookupCache"
    actions   = ["dynamodb:Scan", "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:DeleteItem"]
    resources = [aws_dynamodb_table.lookups[0].arn]
  }
}

resource "aws_iam_role_policy" "prune" {
  count  = var.lookup_cache ? 1 : 0
  name   = "prune"
  role   = aws_iam_role.prune[0].id
  policy = data.aws_iam_policy_document.prune[0].json
}

resource "aws_cloudwatch_log_group" "prune" {
  #checkov:skip=CKV_AWS_158:AWS-managed encryption is sufficient for job logs
  #checkov:skip=CKV_AWS_338:Short retention (log_retention_days) keeps costs down
  count             = var.lookup_cache ? 1 : 0
  name              = "/aws/lambda/${var.name}-prune"
  retention_in_days = var.log_retention_days
}

resource "aws_lambda_function" "prune" {
  #checkov:skip=CKV_AWS_117:Reads public endpoints (CMR, NOAA Open Data) over the internet; a VPC would only add a NAT gateway
  #checkov:skip=CKV_AWS_116:Scheduled job; the next week's run retries
  #checkov:skip=CKV_AWS_272:Images are built and pushed by this stack; no code signing
  #checkov:skip=CKV_AWS_173:Environment holds no credentials
  #checkov:skip=CKV_AWS_115:Runs once a week; no concurrency limit needed
  count         = var.lookup_cache ? 1 : 0
  function_name = "${var.name}-prune"
  role          = aws_iam_role.prune[0].arn
  package_type  = var.package_type
  image_uri     = local.zip ? null : var.image_uri
  s3_bucket     = local.zip ? aws_s3_bucket.artifacts[0].id : null
  s3_key        = local.zip ? terraform_data.upload["tiler"].output : null
  runtime       = local.zip ? "python3.14" : null
  handler       = local.zip ? "ycgs_titiler.lambda_entry.prune" : null
  architectures = [var.architecture]
  memory_size   = 1024
  timeout       = 900

  ephemeral_storage {
    size = local.zip ? var.ephemeral_storage_mb : 512
  }

  dynamic "image_config" {
    for_each = local.zip ? [] : [1]
    content {
      command = ["ycgs_titiler.prune.handler"]
    }
  }

  environment {
    variables = merge(local.gdal_env, var.environment, {
      YCGS_LOOKUP_TABLE = aws_dynamodb_table.lookups[0].name
    })
  }

  logging_config {
    log_format            = "JSON"
    log_group             = aws_cloudwatch_log_group.prune[0].name
    application_log_level = "INFO"
    system_log_level      = "WARN"
  }

  tracing_config {
    mode = "PassThrough"
  }

  depends_on = [aws_iam_role_policy.prune]
}

data "aws_iam_policy_document" "scheduler_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "scheduler" {
  count              = var.lookup_cache ? 1 : 0
  name               = "${var.name}-sched-${data.aws_region.current.region}" # IAM role names: at most 64 chars
  assume_role_policy = data.aws_iam_policy_document.scheduler_assume.json
}

resource "aws_iam_role_policy" "scheduler" {
  count = var.lookup_cache ? 1 : 0
  name  = "invoke-prune"
  role  = aws_iam_role.scheduler[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "lambda:InvokeFunction"
      Resource = aws_lambda_function.prune[0].arn
    }]
  })
}

resource "aws_scheduler_schedule" "prune" {
  count                        = var.lookup_cache ? 1 : 0
  name                         = "${var.name}-prune"
  schedule_expression          = var.lookup_prune_schedule
  schedule_expression_timezone = "UTC"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_lambda_function.prune[0].arn
    role_arn = aws_iam_role.scheduler[0].arn
    retry_policy {
      maximum_retry_attempts = 0 # the job isn't urgent: next week's run catches up
    }
  }
}
# endregion lookup-cache

# region router
# The router Lambda (router.zip): what API Gateway calls when `router` is on.
# It answers the OGC metadata, outside providers and PMTiles itself and
# invokes the tiler ("live" alias) for the rest, so only rendering pays for
# the tiler's start-up.
locals {
  entry = var.router ? {
    function_name = aws_lambda_function.router[0].function_name
    qualifier     = null
    invoke_arn    = aws_lambda_function.router[0].invoke_arn
    } : {
    function_name = aws_lambda_function.this.function_name
    qualifier     = aws_lambda_alias.live.name
    invoke_arn    = aws_lambda_alias.live.invoke_arn
  }
}

resource "aws_cloudwatch_log_group" "router" {
  #checkov:skip=CKV_AWS_158:AWS-managed encryption is sufficient for request logs
  #checkov:skip=CKV_AWS_338:Short retention keeps costs down
  count             = var.router ? 1 : 0
  name              = "/aws/lambda/${var.name}-router"
  retention_in_days = var.log_retention_days
}

resource "aws_iam_role" "router" {
  count              = var.router ? 1 : 0
  name               = "${var.name}-router-${data.aws_region.current.region}"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

data "aws_iam_policy_document" "router" {
  count = var.router ? 1 : 0
  statement {
    sid       = "Logs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.router[0].arn}:*"]
  }
  statement {
    sid       = "InvokeTiler"
    actions   = ["lambda:InvokeFunction"]
    resources = [aws_lambda_alias.live.arn]
  }
  dynamic "statement" {
    for_each = var.lookup_cache ? [1] : []
    content {
      sid       = "LookupCache"
      actions   = ["dynamodb:GetItem", "dynamodb:PutItem"]
      resources = [aws_dynamodb_table.lookups[0].arn]
    }
  }
  dynamic "statement" {
    for_each = length(var.read_buckets) > 0 ? [1] : []
    content {
      sid       = "ReadBuckets"
      actions   = ["s3:GetObject"]
      resources = [for b in var.read_buckets : "arn:aws:s3:::${b}/*"]
    }
  }
}

resource "aws_iam_role_policy" "router" {
  count  = var.router ? 1 : 0
  name   = "router"
  role   = aws_iam_role.router[0].id
  policy = data.aws_iam_policy_document.router[0].json
}

resource "aws_lambda_function" "router" {
  #checkov:skip=CKV_AWS_117:Calls public providers over the internet; a VPC would only add a NAT gateway
  #checkov:skip=CKV_AWS_116:Synchronous API; a dead-letter queue does not apply
  #checkov:skip=CKV_AWS_272:Built and uploaded by this stack; no code signing
  #checkov:skip=CKV_AWS_173:Environment holds no credentials (only the CloudFront origin token)
  #checkov:skip=CKV_AWS_50:No tracing
  count                          = var.router ? 1 : 0
  function_name                  = "${var.name}-router"
  role                           = aws_iam_role.router[0].arn
  package_type                   = "Zip"
  s3_bucket                      = aws_s3_bucket.artifacts[0].id
  s3_key                         = terraform_data.upload["router"].output
  runtime                        = "python3.14"
  handler                        = "ycgs_titiler.router_handler.handler"
  architectures                  = [var.architecture]
  memory_size                    = var.router_memory_size
  timeout                        = var.timeout
  reserved_concurrent_executions = coalesce(var.reserved_concurrency, -1)

  environment {
    variables = merge(var.environment, {
      YCGS_TILER_FUNCTION = aws_lambda_alias.live.arn
      YCGS_LOOKUP_TABLE   = var.lookup_cache ? aws_dynamodb_table.lookups[0].name : ""
    })
  }

  logging_config {
    log_format            = "JSON"
    log_group             = aws_cloudwatch_log_group.router[0].name
    application_log_level = "INFO"
    system_log_level      = "WARN"
  }

  lifecycle {
    precondition {
      condition     = local.zip
      error_message = "The router needs packaging = \"zip\" (router.zip comes from the zip build)."
    }
  }

  depends_on = [aws_iam_role_policy.router]
}
# endregion router
