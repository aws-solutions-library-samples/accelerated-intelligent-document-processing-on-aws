# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Publish-related models."""

from typing import Dict, List, Optional

from pydantic import BaseModel, Field


class ImagePushResult(BaseModel):
    """Result of pushing a publish's container images to an ECR repository."""

    repository_uri: str = Field(description="The ECR repository the images went to")
    images: Dict[str, str] = Field(
        default_factory=dict,
        description="Image key -> digest-pinned image URI (<repository>@sha256:...)",
    )
    images_put: int = Field(default=0, description="Images newly stored with PutImage")
    images_tagged: int = Field(
        default=0,
        description="Images already present that only gained their content tag",
    )
    images_present: int = Field(
        default=0, description="Images already present with their content tag"
    )
    blobs_total: int = Field(default=0, description="Distinct config and layer blobs")
    blobs_uploaded: int = Field(default=0, description="Blobs uploaded by this push")
    bytes_uploaded: int = Field(default=0, description="Bytes uploaded by this push")
    verified: int = Field(
        default=0, description="Images DescribeImages found by digest after the push"
    )
    untagged: List[str] = Field(
        default_factory=list,
        description=(
            "Digests present after the push without their sha256-<hex> content "
            "tag, which a lifecycle rule expiring untagged images could remove"
        ),
    )
    seconds: float = Field(default=0.0, description="Wall time of the push")


class PublishResult(BaseModel):
    """Result of a publish (build + upload) operation."""

    success: bool = Field(description="Whether the publish succeeded")
    template_path: Optional[str] = Field(
        default=None, description="Local path to the built template"
    )
    template_url: Optional[str] = Field(
        default=None, description="S3 URL of the uploaded template"
    )
    headless_template_path: Optional[str] = Field(
        default=None, description="Local path to the headless template (if --headless)"
    )
    headless_template_url: Optional[str] = Field(
        default=None, description="S3 URL of the headless template (if --headless)"
    )
    govcloud_template_path: Optional[str] = Field(
        default=None,
        description="Local path to the GovCloud (CloudFront-free) template (if --govcloud)",
    )
    govcloud_template_url: Optional[str] = Field(
        default=None,
        description="S3 URL of the GovCloud (CloudFront-free) template (if --govcloud)",
    )
    bucket: Optional[str] = Field(
        default=None, description="S3 bucket name used for artifacts"
    )
    prefix: Optional[str] = Field(
        default=None, description="S3 prefix used for artifacts"
    )
    version: Optional[str] = Field(
        default=None, description="Version string from VERSION file"
    )
    terraform_module_url: Optional[str] = Field(
        default=None,
        description="HTTPS S3 URL of the Terraform module zip (if --terraform)",
    )
    terraform_module_sha256: Optional[str] = Field(
        default=None, description="SHA-256 of the Terraform module zip"
    )
    terraform_pointer_url: Optional[str] = Field(
        default=None,
        description="HTTPS S3 URL of idp-terraform-latest.json (if --terraform)",
    )
    terraform_versions_index_url: Optional[str] = Field(
        default=None,
        description=(
            "HTTPS S3 URL of idp-terraform-versions.json, the index of every "
            "published module version (if --terraform)"
        ),
    )
    terraform_variant_modules: Dict[str, Dict[str, str]] = Field(
        default_factory=dict,
        description=(
            "Terraform modules of the template variants (if --terraform with "
            "--headless/--govcloud): variant -> {moduleUrl, sha256, pointerUrl, "
            "versionsIndexUrl, version}"
        ),
    )
    image_push: Optional[ImagePushResult] = Field(
        default=None,
        description="What --ecr-repository pushed (if given)",
    )
    error: Optional[str] = Field(
        default=None, description="Error message if publish failed"
    )


class TemplateTransformResult(BaseModel):
    """Result of a headless template transformation."""

    success: bool = Field(description="Whether the transformation succeeded")
    input_path: str = Field(description="Path to the source template")
    output_path: Optional[str] = Field(
        default=None, description="Path to the transformed headless template"
    )
    error: Optional[str] = Field(
        default=None, description="Error message if transformation failed"
    )
