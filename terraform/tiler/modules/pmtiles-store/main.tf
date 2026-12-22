# One region's PMTiles bucket: private; written by the Batch build jobs, read
# in-region by the hybrid dispatcher's Lambdas (IAM policies on their side).
# Archives: <product>/<YYYYMMDDTHHMM|static>.<format>.pmtiles, and index.json.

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

data "aws_region" "current" {}

resource "aws_s3_bucket" "this" {
  #checkov:skip=CKV_AWS_18:No access logging (rebuildable tiles)
  #checkov:skip=CKV_AWS_144:No replication: rebuilt from source
  #checkov:skip=CKV_AWS_145:SSE-S3 is sufficient
  #checkov:skip=CKV2_AWS_62:No event notifications
  #checkov:skip=CKV_AWS_21:No versioning: rebuilt from source
  #checkov:skip=CKV2_AWS_61:No lifecycle: archives are kept until rebuilt
  bucket        = "${var.name}-${data.aws_region.current.region}"
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "this" {
  bucket                  = aws_s3_bucket.this.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "this" {
  bucket = aws_s3_bucket.this.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

data "aws_iam_policy_document" "this" {
  statement {
    sid       = "TLSOnly"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.this.arn, "${aws_s3_bucket.this.arn}/*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "this" {
  bucket     = aws_s3_bucket.this.id
  policy     = data.aws_iam_policy_document.this.json
  depends_on = [aws_s3_bucket_public_access_block.this]
}

output "bucket" {
  value = aws_s3_bucket.this.id
}

output "arn" {
  value = aws_s3_bucket.this.arn
}

output "region" {
  value = data.aws_region.current.region
}
