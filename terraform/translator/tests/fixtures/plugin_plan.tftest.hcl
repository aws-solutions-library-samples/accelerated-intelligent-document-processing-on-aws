# Offline plan of the standard module translated with the example plug-in
# (tests/test_plugin.py). Mock providers answer every data source and computed
# attribute, so nothing reaches AWS; the three data sources the root reads the
# pseudo-parameters from get realistic values, because the module indexes
# mappings by partition.
mock_provider "aws" {
  mock_data "aws_partition" {
    defaults = {
      partition  = "aws"
      dns_suffix = "amazonaws.com"
    }
  }
  mock_data "aws_region" {
    defaults = {
      region = "us-east-1"
      name   = "us-east-1"
    }
  }
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "123456789012"
    }
  }
}

mock_provider "time" {}

variables {
  stack_name  = "idp-plugin"
  admin_email = "admin@example.com"
}

run "plan_with_conditional_buckets_off" {
  command = plan

  assert {
    condition     = length(module.staging_bucket) == (local.c_deploy_api_gateway ? 1 : 0)
    error_message = "a conditional bucket's module call does not follow its condition"
  }

  assert {
    condition     = length(module.reporting_bucket) == (local.c_should_create_reporting_bucket ? 1 : 0)
    error_message = "a conditional bucket's module call does not follow its condition"
  }
}

run "plan_with_the_reporting_bucket_supplied" {
  command = plan

  # ShouldCreateReportingBucket is false when a bucket name is given, so the
  # module call has no instance and references read the variable instead.
  variables {
    reporting_bucket_name = "existing-reporting-bucket"
  }

  assert {
    condition     = length(module.reporting_bucket) == 0
    error_message = "the reporting bucket's module is planned although its condition is false"
  }
}
