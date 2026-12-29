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


class SourceBundleResult(BaseModel):
    """What a publish put under ``<prefix>/<version>/source/`` of the artifacts bucket."""

    index_key: str = Field(
        description="Key of index.json, which maps each component to its source archive"
    )
    components: int = Field(
        default=0, description="Components whose source the bundle carries"
    )
    counts: Dict[str, int] = Field(
        default_factory=dict,
        description=(
            "Components by kind (python-distribution, wheel-bundled-library, "
            "embedded-java-library, java-runtime)"
        ),
    )
    files_total: int = Field(default=0, description="Source archives in the bundle")
    files_uploaded: int = Field(
        default=0,
        description="Archives this publish uploaded (the others were present)",
    )
    bytes_total: int = Field(default=0, description="Bytes of those archives")
    bytes_uploaded: int = Field(default=0, description="Bytes this publish uploaded")
    index_uploaded: bool = Field(
        default=False, description="Whether index.json was written (it had changed)"
    )


class BackfillTarget(BaseModel):
    """One bundle of a backfill: the release's, or one extension's."""

    label: str = Field(description="release, or extension <id> <version>")
    prefix: str = Field(description="The <...>/source/ prefix the bundle goes under")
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
    bytes_total: int = Field(default=0, description="Bytes of the bundle's files")
    uploaded: int = Field(default=0, description="Files the upload wrote")


class BackfillResult(BaseModel):
    """What ``publish.backfill_compliance`` planned, and wrote unless a dry run."""

    version: str
    bucket: str
    dry_run: bool
    targets: List[BackfillTarget] = Field(default_factory=list)
    failures: List[str] = Field(
        default_factory=list,
        description="Components whose source could not be found or checked, and conflicts",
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
    source_bundle: Optional[SourceBundleResult] = Field(
        default=None,
        description=(
            "What the publish uploaded of the source bundle (None when it was not "
            "published: --source-bundle off, or a private publish without on)"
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
