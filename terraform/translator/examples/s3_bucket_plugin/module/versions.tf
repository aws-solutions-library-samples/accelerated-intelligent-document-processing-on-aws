# Example "approved" S3 bucket module for the translator plug-in example
# (terraform/translator/examples/s3_bucket_plugin). It takes each bucket property
# in CloudFormation's shape and writes the same resources as the translator's own
# bucket mapping.
terraform {
  required_version = ">= 1.7.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 6.72.0, < 7.0.0"
    }
  }
}
