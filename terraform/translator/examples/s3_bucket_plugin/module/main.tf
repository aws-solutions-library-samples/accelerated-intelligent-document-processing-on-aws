resource "aws_s3_bucket" "this" {
  bucket        = var.bucket_name
  bucket_prefix = var.bucket_name == null ? lower(substr(var.bucket_prefix, 0, 36)) : null
  tags          = length(var.tags) == 0 ? null : { for t in var.tags : t.Key => t.Value }

  lifecycle {
    # Keep the name a bucket was created with if a later release derives the
    # prefix differently, rather than replacing the bucket.
    ignore_changes = [bucket_prefix]
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "this" {
  count  = var.bucket_encryption == null ? 0 : 1
  bucket = aws_s3_bucket.this.id

  dynamic "rule" {
    for_each = var.bucket_encryption.ServerSideEncryptionConfiguration
    content {
      bucket_key_enabled = try(rule.value.BucketKeyEnabled, null)
      dynamic "apply_server_side_encryption_by_default" {
        for_each = try([rule.value.ServerSideEncryptionByDefault], [])
        content {
          sse_algorithm     = apply_server_side_encryption_by_default.value.SSEAlgorithm
          kms_master_key_id = try(apply_server_side_encryption_by_default.value.KMSMasterKeyID, null)
        }
      }
    }
  }
}

resource "aws_s3_bucket_cors_configuration" "this" {
  count  = var.cors_configuration == null ? 0 : 1
  bucket = aws_s3_bucket.this.id

  dynamic "cors_rule" {
    for_each = var.cors_configuration.CorsRules
    content {
      id              = try(cors_rule.value.Id, null)
      allowed_headers = try(cors_rule.value.AllowedHeaders, null)
      allowed_methods = cors_rule.value.AllowedMethods
      allowed_origins = cors_rule.value.AllowedOrigins
      expose_headers  = try(cors_rule.value.ExposedHeaders, null)
      max_age_seconds = try(cors_rule.value.MaxAge, null)
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "this" {
  count  = var.lifecycle_configuration == null ? 0 : 1
  bucket = aws_s3_bucket.this.id

  dynamic "rule" {
    for_each = var.lifecycle_configuration.Rules
    content {
      id     = rule.value.Id
      status = rule.value.Status

      # The provider wants a filter on every rule; CloudFormation's rule without
      # Prefix applies to the whole bucket.
      filter {
        prefix = try(rule.value.Prefix, null)
      }

      dynamic "expiration" {
        for_each = try([rule.value.ExpirationInDays], [])
        content {
          days = expiration.value
        }
      }

      dynamic "noncurrent_version_expiration" {
        for_each = try([rule.value.NoncurrentVersionExpiration], [])
        content {
          noncurrent_days = noncurrent_version_expiration.value.NoncurrentDays
        }
      }

      dynamic "abort_incomplete_multipart_upload" {
        for_each = try([rule.value.AbortIncompleteMultipartUpload], [])
        content {
          days_after_initiation = abort_incomplete_multipart_upload.value.DaysAfterInitiation
        }
      }
    }
  }
}

resource "aws_s3_bucket_logging" "this" {
  count         = var.logging_configuration == null ? 0 : 1
  bucket        = aws_s3_bucket.this.id
  target_bucket = var.logging_configuration.DestinationBucketName
  target_prefix = try(var.logging_configuration.LogFilePrefix, "")
}

resource "aws_s3_bucket_notification" "this" {
  count       = var.notification_configuration == null ? 0 : 1
  bucket      = aws_s3_bucket.this.id
  eventbridge = try(var.notification_configuration.EventBridgeConfiguration.EventBridgeEnabled, null)
}

resource "aws_s3_bucket_ownership_controls" "this" {
  count  = var.ownership_controls == null ? 0 : 1
  bucket = aws_s3_bucket.this.id

  dynamic "rule" {
    for_each = var.ownership_controls.Rules
    content {
      object_ownership = rule.value.ObjectOwnership
    }
  }
}

resource "aws_s3_bucket_public_access_block" "this" {
  count                   = var.public_access_block_configuration == null ? 0 : 1
  bucket                  = aws_s3_bucket.this.id
  block_public_acls       = try(var.public_access_block_configuration.BlockPublicAcls, null)
  block_public_policy     = try(var.public_access_block_configuration.BlockPublicPolicy, null)
  ignore_public_acls      = try(var.public_access_block_configuration.IgnorePublicAcls, null)
  restrict_public_buckets = try(var.public_access_block_configuration.RestrictPublicBuckets, null)
}

resource "aws_s3_bucket_versioning" "this" {
  count  = var.versioning_configuration == null ? 0 : 1
  bucket = aws_s3_bucket.this.id

  versioning_configuration {
    status = var.versioning_configuration.Status
  }
}

resource "aws_s3_bucket_website_configuration" "this" {
  count  = var.website_configuration == null ? 0 : 1
  bucket = aws_s3_bucket.this.id

  dynamic "index_document" {
    for_each = try([var.website_configuration.IndexDocument], [])
    content {
      suffix = index_document.value
    }
  }

  dynamic "error_document" {
    for_each = try([var.website_configuration.ErrorDocument], [])
    content {
      key = error_document.value
    }
  }
}
