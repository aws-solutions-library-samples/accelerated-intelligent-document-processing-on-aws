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


class ImageLayoutResult(BaseModel):
    """What a publish put under ``<prefix>/<version>/images/`` of the artifacts bucket."""

    manifest_key: str = Field(
        description=(
            "Content-addressed key of the published image list, "
            "<prefix>/<version>/images/manifests/sha256-<hex>.json (the stack's "
            "ManifestKey); a re-publish of the version never replaces it"
        )
    )
    manifest_sha256: str = Field(
        description="SHA-256 of images.json, which the stack's image bootstrap checks"
    )
    images_json_key: str = Field(
        default="",
        description=(
            "Key of the plain images.json beside it, which a re-publish of the "
            "version replaces"
        ),
    )
    images: int = Field(default=0, description="Images the layout holds")
    blobs_total: int = Field(
        default=0,
        description=(
            "Blobs the S3 layout needs: every manifest, config and layer, or only "
            "the manifests with --ecr-repository"
        ),
    )
    blobs_uploaded: int = Field(
        default=0, description="Blobs this publish uploaded (the others were present)"
    )
    bytes_total: int = Field(default=0, description="Bytes of those blobs")
    bytes_uploaded: int = Field(default=0, description="Bytes this publish uploaded")
    manifest_uploaded: bool = Field(
        default=False, description="Whether images.json was written (it had changed)"
    )
    content_manifest_uploaded: bool = Field(
        default=False,
        description="Whether the content-addressed image list was written (it was absent)",
    )
    manifests_only: bool = Field(
        default=False,
        description=(
            "True with --ecr-repository: the images went to that repository and "
            "only images.json and the manifests to S3"
        ),
    )


class ThirdPartySourcesResult(BaseModel):
    """What a publish put under ``<prefix>/<version>/sources/`` of the artifacts bucket."""

    manifest_key: str = Field(
        description="Key of SOURCES-MANIFEST.json, which lists every source file"
    )
    packages: int = Field(
        default=0, description="Third-party components whose source the release carries"
    )
    files_uploaded: int = Field(
        default=0,
        description="Source files this publish uploaded (the others were present)",
    )
    bytes_total: int = Field(default=0, description="Bytes of the source files")
    bytes_uploaded: int = Field(default=0, description="Bytes this publish uploaded")
    manifest_written: bool = Field(
        default=False,
        description="Whether SOURCES-MANIFEST.json was written (it was not there yet)",
    )


class BackfillTarget(BaseModel):
    """One ``sources/`` of a backfill: the release's, or one extension's."""

    label: str = Field(description="release, or extension <id> <version>")
    prefix: str = Field(description="The <...>/sources/ prefix the files go under")
    packages: List[str] = Field(
        default_factory=list,
        description="The components the target's images hold, as <name> <version>",
    )
    new_keys: List[str] = Field(
        default_factory=list, description="Keys the upload writes"
    )
    present_keys: List[str] = Field(
        default_factory=list, description="Keys already holding the same bytes"
    )
    conflicting_keys: List[str] = Field(
        default_factory=list,
        description="Keys holding other bytes, which the backfill refuses to replace",
    )
    bytes_total: int = Field(default=0, description="Bytes of the source files")
    uploaded: int = Field(default=0, description="Files the upload wrote")
    notice_keys: List[str] = Field(
        default_factory=list,
        description="The third-party notice files written beside sources/",
    )
    notice_conflicts: List[str] = Field(
        default_factory=list,
        description="Notice files that already exist, which the backfill refuses",
    )


class BackfillResult(BaseModel):
    """What ``publish.backfill_compliance`` planned, and wrote unless a dry run."""

    version: str
    bucket: str
    dry_run: bool
    targets: List[BackfillTarget] = Field(default_factory=list)
    failures: List[str] = Field(
        default_factory=list,
        description=(
            "Images holding a component the spec does not list, conflicting keys, "
            "existing notice files, and each problem a strict publish refuses a notice for"
        ),
    )
    notice: Optional[str] = Field(
        default=None, description="What happened to the third-party notice, in words"
    )
    summary: str = ""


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
    image_layout: Optional[ImageLayoutResult] = Field(
        default=None,
        description="What the publish uploaded of the image layout (None with no images)",
    )
    third_party_sources: Optional[ThirdPartySourcesResult] = Field(
        default=None,
        description=(
            "What the publish uploaded of the third-party sources (None with "
            "--third-party-sources off)"
        ),
    )
    extensions_left_out: List[str] = Field(
        default_factory=list,
        description=(
            "Bundled extensions not published, because an image of theirs was left "
            "out (IDP_SKIP_DOCKERFILE_IMAGES)"
        ),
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
