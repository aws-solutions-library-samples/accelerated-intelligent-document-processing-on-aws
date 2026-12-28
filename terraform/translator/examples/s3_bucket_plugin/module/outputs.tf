# The outputs the plug-in maps CloudFormation's Ref and GetAtt to.

output "id" {
  description = "The bucket name: what CloudFormation's Ref returns."
  value       = aws_s3_bucket.this.id
}

output "arn" {
  description = "GetAtt Arn."
  value       = aws_s3_bucket.this.arn
}

output "bucket_domain_name" {
  description = "GetAtt DomainName."
  value       = aws_s3_bucket.this.bucket_domain_name
}

output "bucket_regional_domain_name" {
  description = "GetAtt RegionalDomainName."
  value       = aws_s3_bucket.this.bucket_regional_domain_name
}

output "website_url" {
  description = "GetAtt WebsiteURL; null when the bucket has no website configuration."
  value       = var.website_configuration == null ? null : "http://${aws_s3_bucket_website_configuration.this[0].website_endpoint}"
}
