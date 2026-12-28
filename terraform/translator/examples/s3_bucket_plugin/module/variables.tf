# Each configuration variable is the CloudFormation property of the same name, as
# the translator renders it (CloudFormation's keys, `null` when not set).

variable "bucket_name" {
  description = "BucketName; null lets S3 name the bucket after bucket_prefix."
  type        = string
  default     = null
}

variable "bucket_prefix" {
  description = "Name prefix when bucket_name is null; truncated to 36 characters and lowercased, as the translator's bucket mapping does."
  type        = string
  default     = null
}

variable "tags" {
  description = "Tags, as CloudFormation's list of {Key, Value}."
  type        = any
  default     = []
}

variable "bucket_encryption" {
  description = "BucketEncryption."
  type        = any
  default     = null
}

variable "cors_configuration" {
  description = "CorsConfiguration."
  type        = any
  default     = null
}

variable "lifecycle_configuration" {
  description = "LifecycleConfiguration."
  type        = any
  default     = null
}

variable "logging_configuration" {
  description = "LoggingConfiguration."
  type        = any
  default     = null
}

variable "notification_configuration" {
  description = "NotificationConfiguration (EventBridgeConfiguration only)."
  type        = any
  default     = null
}

variable "ownership_controls" {
  description = "OwnershipControls."
  type        = any
  default     = null
}

variable "public_access_block_configuration" {
  description = "PublicAccessBlockConfiguration."
  type        = any
  default     = null
}

variable "versioning_configuration" {
  description = "VersioningConfiguration."
  type        = any
  default     = null
}

variable "website_configuration" {
  description = "WebsiteConfiguration (IndexDocument and ErrorDocument)."
  type        = any
  default     = null
}
