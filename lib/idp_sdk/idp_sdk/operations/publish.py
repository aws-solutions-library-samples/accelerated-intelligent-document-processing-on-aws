# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Publish operations for IDP SDK.

Provides build, package, upload, and headless template generation capabilities.
This integrates the functionality of publish.py and generate_govcloud_template.py
into the SDK.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import boto3

from idp_sdk._core.template_ascii import check_template_file
from idp_sdk.exceptions import (
    IDPConfigurationError,
    IDPError,
    IDPProcessingError,
    IDPStackError,
    IDPValidationError,
)
from idp_sdk.models.publish import (
    BackfillResult,
    BackfillTarget,
    ImageLayoutResult,
    ImagePushResult,
    PublishResult,
    TemplateTransformResult,
    ThirdPartySourcesResult,
)

# Where the publisher's local OCI image layout lives, relative to the source
# directory: `oci-layout`, `blobs/sha256/` and `images.json` (see the layout
# contract in `idp_sdk/_core/oci_ecr.py`).
LOCAL_IMAGE_LAYOUT_DIR = os.path.join(".aws-sam", "images", "oci")

# Whether `IDPPublisher.run` writes that layout. It does: the build stage in
# `idp_sdk/_core/images` builds every image the templates declare in the digest
# form. `build(ecr_repository=...)` still refuses before starting when the
# checkout's templates declare no such image, rather than running a full publish
# and then finding nothing to push (`_digest_image_count`).
PUBLISH_BUILDS_IMAGE_LAYOUT = True

# The mirror and registry settings `build()` accepts, in the order the publish flags
# list them. Each defaults from its environment variable (see
# `idp_sdk/_core/images/settings.py` and docs/dependency-mirroring.md).
MIRROR_SETTINGS = (
    "python_index_url",
    "python_extra_index_url",
    "npm_registry",
    "node_mirror",
    "maven_mirror_url",
    "lambda_python_base_image",
    "lambda_java_base_image",
    "maven_image",
    "lambda_adapter_image",
    "buildkit_image",
    "registry_mirrors",
)


def _digest_image_count(source_dir: str) -> int:
    """How many images the checkout's templates declare in the digest form."""
    from idp_sdk._core.images import BuildError, specs_from_inventory

    try:
        return len(specs_from_inventory(source_dir))
    except BuildError as e:
        raise IDPConfigurationError(str(e)) from None


def _mirror_args(values: dict) -> List[str]:
    """The publisher's command-line options for the given mirror settings."""
    args: List[str] = []
    for name in MIRROR_SETTINGS:
        value = values.get(name)
        if value in (None, "", [], ()):
            continue
        flag = (
            "--registry-mirror"
            if name == "registry_mirrors"
            else "--" + name.replace("_", "-")
        )
        items = [value] if isinstance(value, str) else list(value)
        for item in items:
            args.extend([flag, str(item)])
    return args


# Default GovCloud region to lint the transformed template against when the
# publish/deploy is being run from a commercial region (the common case: build
# in us-east-1, deploy the artifact into GovCloud). cfn-lint's per-region
# resource spec is what surfaces E3006 "resource type does not exist in
# <region>" for CloudFront / Lambda::Url, so the lint region must be a GovCloud
# region even when the build region is commercial.
DEFAULT_GOVCLOUD_LINT_REGION = "us-gov-west-1"


def _cfn_lint_region_errors(
    template_path: str, region: str
) -> Tuple[bool, List[str], str]:
    """Run region-aware cfn-lint on a template.

    Returns (ran, errors, note):
      - ran:    True if cfn-lint actually executed; False if it is not installed
                (caller decides whether a skip is acceptable).
      - errors: list of ``E####`` error lines (warnings are ignored here).
      - note:   human-readable status/skip message.

    cfn-lint is a fully offline static linter with a bundled per-region resource
    spec — no AWS credentials or network access are required. IMPORTANT: the
    template path MUST come before ``--region`` (``cfn-lint <file> --region
    <r>``); with the flag first, cfn-lint consumes the filename as a region value
    and errors out without linting.
    """
    if not shutil.which("cfn-lint"):
        return (False, [], "cfn-lint not installed — skipping GovCloud lint check")

    result = subprocess.run(
        ["cfn-lint", template_path, "--region", region],
        capture_output=True,
        text=True,
    )
    output = (result.stdout or "") + (result.stderr or "")
    errors = [
        line.strip()
        for line in output.splitlines()
        if re.match(r"^E\d{4}\b", line.strip())
    ]
    return (True, errors, f"cfn-lint ran for region {region}")


def _refuse_a_non_ascii_template(template_path: str) -> None:
    """Refuse a template about to be uploaded that is not ASCII or holds a token.

    ``GetTemplate`` returns each non-ASCII character as ``?`` (see
    ``idp_sdk._core.template_ascii``), and a publish token left in a template
    (``<IMAGE_DIGEST:...>``, ``<..._TOKEN>``; see ``idp_sdk._core.image_publish``)
    deploys a value that names nothing. A path with no file behind it is left to
    the upload that follows, which reports it as the failure it is.
    """
    if os.path.isfile(template_path):
        from idp_sdk._core import image_publish

        check_template_file(template_path)
        image_publish.refuse_unresolved_tokens_in_file(template_path)


def _image_push_result(result) -> ImagePushResult:
    """The SDK model of an ``oci_ecr.CopyResult``."""
    return ImagePushResult(
        repository_uri=result.repository_uri,
        images=result.image_uris(),
        images_put=result.images_put,
        images_tagged=result.images_tagged,
        images_present=result.images_present,
        blobs_total=result.blobs_total,
        blobs_uploaded=result.blobs_uploaded,
        bytes_uploaded=result.bytes_uploaded,
        verified=result.verify.found if result.verify else 0,
        untagged=list(result.verify.untagged) if result.verify else [],
        seconds=round(result.seconds, 2),
    )


def _publisher_images(
    publisher,
) -> Tuple[Optional[ImagePushResult], Optional[ImageLayoutResult], List[str]]:
    """What a finished publisher did with the images, as SDK models."""
    from idp_sdk._core import image_publish, oci_ecr

    pushed = getattr(publisher, "image_push", None)
    upload = getattr(publisher, "layout_upload", None)
    left_out = getattr(publisher, "extensions_left_out", None)
    return (
        _image_push_result(pushed) if isinstance(pushed, oci_ecr.CopyResult) else None,
        _image_layout_result(upload)
        if isinstance(upload, image_publish.LayoutUploadResult)
        else None,
        [str(x) for x in left_out] if isinstance(left_out, (list, tuple)) else [],
    )


def _sources_result(upload) -> Optional[ThirdPartySourcesResult]:
    """The SDK model of a ``sources.collect.PublishedSources``, or None."""
    from idp_sdk._core.sources import collect

    if not isinstance(upload, collect.PublishedSources):
        return None
    return ThirdPartySourcesResult(
        manifest_key=upload.manifest_key,
        packages=upload.packages,
        files_uploaded=upload.files_uploaded,
        bytes_total=upload.bytes_total,
        bytes_uploaded=upload.bytes_uploaded,
        manifest_written=upload.manifest_written,
    )


def _release_location(
    changelog, version: str, region: str
) -> Optional[Tuple[str, str]]:
    """``(bucket, prefix)`` of a release's main template URL in ``CHANGELOG.md``."""
    try:
        text = changelog.read_text(encoding="utf-8")
    except OSError:
        return None
    section = re.split(r"^## \[", text, flags=re.M)
    body = next((s for s in section if s.startswith(f"{version}]")), "")
    match = re.search(
        rf"^\s*-\s*{re.escape(region)}:\s*`https://s3\.{re.escape(region)}\.amazonaws\.com/"
        r"(?P<bucket>[^/`]+)/(?P<prefix>[^`]+)/idp-main_[^/`]+\.yaml`",
        body,
        re.M,
    )
    return (match["bucket"], match["prefix"]) if match else None


def _backfill_notice(
    report, dry_run: bool, s3, bucket: str, log, repo_root, blockers=None,
    tarball_cache=None, maven_repositories=(),
) -> str:  # fmt: skip
    """The third-party notice for a backfilled release, from the notice generator.

    ``idp_sdk._core.third_party.backfill_notice`` writes the release's notice and
    inventory beside each target's ``sources/`` (only new keys, ``public-read``) and returns a
    sentence saying what it did, or would do in a dry run.
    """
    from idp_sdk._core.third_party import backfill_notice

    try:
        return backfill_notice(
            report, dry_run=dry_run, s3=s3, bucket=bucket, log=log or (lambda _m: None),
            repo_root=str(repo_root),
            # The plan already checked the notice keys (anonymously, in a dry run),
            # so the sentence reports the same conflicts the plan does.
            existing_keys=[k for t in report.targets for k in t.notice_conflicts],
            blockers=blockers,
            # A release is public, so its notice is held to a strict publish's
            # rule: one with a blocker is not written.
            refuse_blockers=True,
            tarball_cache=tarball_cache,
            maven_repositories=list(maven_repositories),
        )  # fmt: skip
    except Exception as error:  # noqa: BLE001 - the generator's BackfillError
        raise IDPStackError(
            f"Backfilling the third-party notice failed: {error}"
        ) from None


def _blocker_summary(blockers: dict) -> str:
    return "; ".join(f"{label}: {len(names)}" for label, names in blockers.items())


def _image_layout_result(upload) -> Optional[ImageLayoutResult]:
    """The SDK model of an ``image_publish.LayoutUploadResult``, or None."""
    if upload is None:
        return None
    return ImageLayoutResult(
        manifest_key=upload.manifest_key,
        images_json_key=upload.images_json_key,
        manifest_sha256=upload.manifest_sha256,
        images=upload.images,
        blobs_total=upload.blobs_total,
        blobs_uploaded=upload.blobs_uploaded,
        bytes_total=upload.bytes_total,
        bytes_uploaded=upload.bytes_uploaded,
        manifest_uploaded=upload.manifest_uploaded,
        content_manifest_uploaded=upload.content_manifest_uploaded,
        manifests_only=upload.manifests_only,
    )


def _artifacts_s3_client(region: str, bucket: str, expected_owner: Optional[str]):
    """An S3 client for ``bucket``; with ``expected_owner``, every request to the
    bucket carries it as ``ExpectedBucketOwner``."""
    s3_client = boto3.client("s3", region_name=region)
    if expected_owner:
        from idp_sdk._core.s3_security import bind_expected_bucket_owner

        bind_expected_bucket_owner(s3_client, bucket, expected_owner)
    return s3_client


def _parse_repository(ecr_repository: str, region: str):
    """The parsed repository, or IDPConfigurationError naming what is wrong."""
    from idp_sdk._core import oci_ecr

    try:
        return oci_ecr.parse_repository_uri(ecr_repository, expected_region=region)
    except oci_ecr.RepositoryUriError as e:
        raise IDPConfigurationError(str(e)) from None


def _image_copy_error(error: Exception) -> IDPError:
    """Map an `oci_ecr` failure onto the SDK's exception hierarchy.

    The copier cannot raise SDK exceptions itself, because it also runs as inline
    Lambda code that has no `idp_sdk`. The message is kept whole: it already names
    the call, the resource and the remedy.
    """
    from idp_sdk._core import oci_ecr

    if isinstance(error, (oci_ecr.DigestMismatchError, oci_ecr.LayoutError)):
        return IDPValidationError(str(error))
    if isinstance(error, (oci_ecr.RepositoryNotFoundError, oci_ecr.RepositoryUriError)):
        return IDPConfigurationError(str(error))
    return IDPProcessingError(str(error))


def _first_party_licence_files(path, declared, checkout) -> List[Path]:
    """The declared first-party licence file, as a list for the scan.

    A file named by ``licenseFile`` (``declared``) is always used, and the scan
    refuses one that holds a standard licence text. The implicit default (``LICENSE``
    beside ``feature.yaml``) is used only when it is the extension's own text.
    """
    from idp_sdk._core import third_party

    if not path:
        return []
    if declared:
        return [Path(path)]
    found = third_party.default_licence_file(Path(path), Path(checkout))
    return [found] if found is not None else []


class PublishOperation:
    """Build, package, and publish IDP CloudFormation artifacts.

    This operation namespace consolidates the functionality of:
    - publish.py: Build the Lambda images and SAM templates, and upload to S3
    - generate_govcloud_template.py: Transform templates for headless deployment

    Usage via SDK:
        client = IDPClient(region="us-east-1")
        result = client.publish.build(source_dir=".", bucket="my-bucket", prefix="my-prefix")

    Usage via CLI:
        idp-cli publish --source-dir . --bucket my-bucket --prefix my-prefix --region us-east-1
    """

    def __init__(self, client):
        self._client = client

    def build(
        self,
        source_dir: str,
        bucket: Optional[str] = None,
        prefix: Optional[str] = None,
        region: Optional[str] = None,
        *,
        headless: bool = False,
        govcloud: bool = False,
        public: bool = False,
        max_workers: Optional[int] = None,
        clean_build: bool = False,
        no_validate: bool = False,
        verbose: bool = False,
        lint: bool = True,
        terraform: bool = False,
        ecr_repository: Optional[str] = None,
        python_index_url: Optional[str] = None,
        python_extra_index_url: Optional[List[str]] = None,
        npm_registry: Optional[str] = None,
        node_mirror: Optional[str] = None,
        maven_mirror_url: Optional[str] = None,
        lambda_python_base_image: Optional[str] = None,
        lambda_java_base_image: Optional[str] = None,
        maven_image: Optional[str] = None,
        lambda_adapter_image: Optional[str] = None,
        buildkit_image: Optional[str] = None,
        registry_mirrors: Optional[List[str]] = None,
        remote_arm64_builder: Optional[str] = None,
        third_party_sources: Optional[bool] = None,
    ) -> PublishResult:
        """Build and publish IDP CloudFormation artifacts to S3.

        This runs the full publish pipeline: build every Lambda image and upload
        the image layout, build the SAM templates with the image digests stamped in,
        package the UI, upload everything to S3. Optionally generates a headless
        template variant.

        Args:
            source_dir: Path to the IDP project root directory.
            bucket: S3 bucket basename for artifacts. If not provided, auto-generates
                    as ``idp-accelerator-artifacts-{account_id}``.
            prefix: S3 key prefix for artifacts. Default: ``idp-cli``.
            region: AWS region. Falls back to client region or boto3 default.
            headless: If True, also generate a headless (no-UI) template variant.
            govcloud: If True, also generate a GovCloud template variant that
                removes AWS::CloudFront::* resources and forces API Gateway
                hosting (keeps the full UI). For deployment in GovCloud regions.
            public: If True, make S3 artifacts publicly readable.
            max_workers: Maximum concurrent build workers. Default: auto-detect.
            clean_build: If True, delete all checksum files to force full rebuild.
            no_validate: If True, skip CloudFormation template validation.
            verbose: If True, enable verbose build output.
            lint: If True, enable ruff linting and cfn-lint. Default: True.
            terraform: If True, also translate the published main template to a
                Terraform module and upload it (see :meth:`publish_terraform`).
            ecr_repository: URI of an ECR repository you own, in ``region``. Every
                image the publish builds is pushed there (the copy
                :meth:`push_images` makes), before any template is uploaded, and
                only ``images.json`` and the image manifests go to the artifacts
                bucket instead of the whole layout, so a stack from this publish
                must be deployed with that repository as its external image
                repository. Refused before anything is built when the checkout's
                templates declare no image in the digest form, because the publish
                would build none.
            python_index_url: Python package index for the image build and every
                pip or uv the publish runs (default ``UV_INDEX_URL``, then
                ``PIP_INDEX_URL``, then PyPI).
            python_extra_index_url: Extra Python indexes (default
                ``UV_EXTRA_INDEX_URL``, then ``PIP_EXTRA_INDEX_URL``).
            npm_registry: npm registry for every ``npm ci`` (default
                ``npm_config_registry``, then ``NPM_CONFIG_REGISTRY``).
            node_mirror: Node.js download mirror, exported as ``NODE_MIRROR`` for
                ``scripts/setup_node.sh`` (default ``NODE_MIRROR``, then
                ``N_NODE_MIRROR``, then ``NVM_NODEJS_ORG_MIRROR``).
            maven_mirror_url: Maven repository mirror for the DMN engine build
                (default ``MAVEN_MIRROR_URL``).
            lambda_python_base_image, lambda_java_base_image, maven_image,
                lambda_adapter_image, buildkit_image: Replace a pinned image of
                ``images/base-images.lock.json`` (defaults ``IDP_LAMBDA_PYTHON_BASE_IMAGE``,
                ``IDP_LAMBDA_JAVA_BASE_IMAGE``, ``IDP_MAVEN_IMAGE``,
                ``IDP_LAMBDA_ADAPTER_IMAGE``, ``BUILDKIT_IMAGE``). Give
                ``<ref>@sha256:<digest>``; a base, Maven or adapter image without
                a digest is pinned by asking the registry, and a BuildKit image
                without one is used as given.
            registry_mirrors: ``PREFIX=REPLACEMENT`` rewrites applied to every
                image reference above, keeping its digest (default
                ``IDP_REGISTRY_MIRRORS``, comma-separated).
            remote_arm64_builder: ``"auto"``, ``"always"`` or ``"never"``: where an
                image whose build steps need native arm64 execution (a
                ``dockerfile``-recipe image) is built. ``auto`` builds it on an
                arm64 host, under QEMU when its ``image.json`` declares it
                ``qemuSafe``, and otherwise in an AWS CodeBuild arm64 build in the
                publishing account; ``always`` builds it in CodeBuild everywhere;
                ``never`` refuses where the host cannot build it. Default
                ``IDP_REMOTE_ARM64_BUILDER``, then ``auto``. Setting
                ``IDP_SKIP_DOCKERFILE_IMAGES=1`` leaves those images out instead.
            third_party_sources: Whether to check the images against
                ``third-party-sources.json`` and publish the source of their
                third-party components under ``<prefix>/<version>/sources/``, with
                ``SOURCES-MANIFEST.json`` listing each file. ``None`` (the default)
                and ``True`` do; ``False`` is for a developer publish. The publish
                fails, naming the image and component, when an image holds a
                component the spec does not list or lacks its licence files.

        Returns:
            PublishResult with template paths, URLs, and status.

        Raises:
            IDPConfigurationError: If source_dir doesn't contain publish.py, or
                ``ecr_repository`` is invalid, in another Region, or not yet
                supported.
            IDPStackError: If build fails.
        """
        from idp_sdk._core.region import resolve_region

        region = resolve_region(region or self._client._region)
        if not region:
            raise IDPConfigurationError(
                "Region is required for publish. Specify via --region, client region, "
                "AWS_DEFAULT_REGION, AWS_REGION or a region in your AWS profile."
            )

        source_dir = os.path.abspath(source_dir)

        if ecr_repository:
            # Both checks run before the build, so neither costs a full publish.
            _parse_repository(ecr_repository, region)
            if not PUBLISH_BUILDS_IMAGE_LAYOUT:
                raise IDPConfigurationError(
                    "--ecr-repository is not available yet: this version of publish "
                    "does not build container images, so there is nothing to push. "
                    "It becomes available with the release whose publish builds the "
                    f"image layout ({LOCAL_IMAGE_LAYOUT_DIR})."
                )
            if _digest_image_count(source_dir) == 0:
                raise IDPConfigurationError(
                    "--ecr-repository has nothing to push: the templates in "
                    f"{source_dir} declare no function image in the digest form "
                    "(ImageUri ${ImageRepositoryUri}@<IMAGE_DIGEST:<key>>), so the "
                    "publish would build no image into its layout "
                    f"({LOCAL_IMAGE_LAYOUT_DIR})."
                )

        # Auto-generate bucket name if not provided
        if not bucket:
            sts = boto3.client("sts", region_name=region)
            account_id = sts.get_caller_identity()["Account"]
            bucket = f"idp-accelerator-artifacts-{account_id}"

        if not prefix:
            prefix = "idp-cli"

        # Build command-line arguments for publish.py
        publish_args = [bucket, prefix, region]
        if public:
            publish_args.append("public")
        if max_workers is not None:
            publish_args.extend(["--max-workers", str(max_workers)])
        if verbose:
            publish_args.append("--verbose")
        gov_region = str(region or "").startswith("us-gov-")
        if no_validate or govcloud or (headless and gov_region):
            # Skip main-template validation for the GovCloud variant, and for a
            # headless build into a GovCloud Region: the base template still
            # contains resources (UI/CloudFront) that don't validate there; the
            # transformed template is validated instead after generating it. A
            # headless build for a commercial Region (every release Region builds
            # with --headless) validates the standard main template as a standard
            # build does, because that template is published too.
            publish_args.append("--no-validate")
        if clean_build:
            publish_args.append("--clean-build")
        if not lint:
            publish_args.extend(["--lint", "off"])
        if ecr_repository:
            publish_args.extend(["--ecr-repository", ecr_repository])
        if remote_arm64_builder:
            if remote_arm64_builder not in ("auto", "always", "never"):
                raise IDPValidationError(
                    "remote_arm64_builder must be 'auto', 'always' or 'never', not "
                    f"{remote_arm64_builder!r}"
                )
            publish_args.extend(["--remote-arm64-builder", remote_arm64_builder])
        if third_party_sources is not None:
            publish_args.extend(
                ["--third-party-sources", "on" if third_party_sources else "off"]
            )
        publish_args.extend(
            _mirror_args(
                {
                    "python_index_url": python_index_url,
                    "python_extra_index_url": python_extra_index_url,
                    "npm_registry": npm_registry,
                    "node_mirror": node_mirror,
                    "maven_mirror_url": maven_mirror_url,
                    "lambda_python_base_image": lambda_python_base_image,
                    "lambda_java_base_image": lambda_java_base_image,
                    "maven_image": maven_image,
                    "lambda_adapter_image": lambda_adapter_image,
                    "buildkit_image": buildkit_image,
                    "registry_mirrors": registry_mirrors,
                }
            )
        )

        try:
            # Run IDPPublisher directly from the SDK's _core module
            from idp_sdk._core.publish import IDPPublisher

            original_cwd = os.getcwd()
            os.chdir(source_dir)
            publisher = None
            try:
                publisher = IDPPublisher(verbose=verbose)
                publisher.headless = headless
                publisher.govcloud = govcloud
                publisher.run(publish_args)
            except SystemExit as e:
                if e.code != 0:
                    return PublishResult(
                        success=False,
                        error=getattr(publisher, "fatal_error", None)
                        or f"Build failed with exit code {e.code}",
                    )
            finally:
                os.chdir(original_cwd)
            image_push, image_layout, extensions_left_out = _publisher_images(publisher)
            sources_result = _sources_result(getattr(publisher, "sources_upload", None))

            # Read VERSION for result
            version = ""
            version_file = os.path.join(source_dir, "VERSION")
            if os.path.exists(version_file):
                with open(version_file) as f:
                    version = f.read().strip()

            bucket_full = f"{bucket}-{region}"
            # The variant template uploads below go to the bucket the publisher
            # just used, under the same ownership rule it applied.
            expected_owner = getattr(publisher, "expected_bucket_owner", None)
            template_path = os.path.join(source_dir, ".aws-sam", "idp-main.yaml")
            template_url = f"https://s3.{region}.amazonaws.com/{bucket_full}/{prefix}/idp-main.yaml"

            headless_template_path = None
            headless_template_url = None
            govcloud_template_path = None
            govcloud_template_url = None

            # Generate GovCloud (CloudFront-free) template if requested. Keeps
            # the full Web UI but removes AWS::CloudFront::* resources and forces
            # API Gateway hosting (the only GovCloud-viable option).
            if govcloud:
                # Lint against the deploy region if it is already GovCloud;
                # otherwise (building from a commercial region) lint against the
                # default GovCloud region so E3006 checks still apply.
                lint_region = (
                    region
                    if region and region.startswith("us-gov-")
                    else DEFAULT_GOVCLOUD_LINT_REGION
                )
                govcloud_result = self.transform_template_govcloud(
                    source_template=template_path,
                    output_path=os.path.join(
                        source_dir, ".aws-sam", "idp-govcloud.yaml"
                    ),
                    verbose=verbose,
                    lint_region=lint_region,
                )
                if not govcloud_result.success:
                    return PublishResult(
                        success=False,
                        template_path=template_path,
                        template_url=template_url,
                        bucket=bucket_full,
                        prefix=prefix,
                        version=version,
                        error=(
                            "GovCloud template transformation failed: "
                            f"{govcloud_result.error}"
                        ),
                    )
                govcloud_template_path = govcloud_result.output_path
                # A refusal raises NonAsciiTemplateError, which the handler at the end
                # of this method re-raises as IDPStackError("Publish failed: ...").
                _refuse_a_non_ascii_template(govcloud_template_path)
                s3_client = _artifacts_s3_client(region, bucket_full, expected_owner)
                gc_key = f"{prefix}/idp-govcloud.yaml"
                s3_client.upload_file(
                    govcloud_template_path,
                    bucket_full,
                    gc_key,
                    ExtraArgs={"ContentType": "text/yaml"},
                )
                govcloud_template_url = (
                    f"https://s3.{region}.amazonaws.com/{bucket_full}/{gc_key}"
                )
                if not no_validate:
                    try:
                        cf_client = boto3.client("cloudformation", region_name=region)
                        cf_client.validate_template(TemplateURL=govcloud_template_url)
                    except Exception as e:
                        return PublishResult(
                            success=False,
                            template_path=template_path,
                            template_url=template_url,
                            govcloud_template_path=govcloud_template_path,
                            govcloud_template_url=govcloud_template_url,
                            bucket=bucket_full,
                            prefix=prefix,
                            version=version,
                            error=f"GovCloud template validation failed: {e}",
                        )

            # Generate headless template if requested
            if headless:
                is_govcloud = region and region.startswith("us-gov-")
                headless_result = self.transform_template_headless(
                    source_template=template_path,
                    output_path=os.path.join(
                        source_dir, ".aws-sam", "idp-headless.yaml"
                    ),
                    update_govcloud_config=is_govcloud,
                )
                if not (headless_result.success and headless_result.output_path):
                    # Reported as the transform's failure, as the GovCloud one is:
                    # otherwise the Terraform step below would report only that
                    # the headless template "was not published".
                    return PublishResult(
                        success=False,
                        template_path=template_path,
                        template_url=template_url,
                        bucket=bucket_full,
                        prefix=prefix,
                        version=version,
                        error=(
                            "Headless template transformation failed: "
                            f"{headless_result.error or 'no output was written'}"
                        ),
                    )
                headless_template_path = headless_result.output_path
                _refuse_a_non_ascii_template(headless_template_path)

                # Upload headless template to S3
                s3_client = _artifacts_s3_client(region, bucket_full, expected_owner)
                s3_key = f"{prefix}/idp-headless.yaml"
                s3_client.upload_file(
                    headless_template_path,
                    bucket_full,
                    s3_key,
                    ExtraArgs={"ContentType": "text/yaml"},
                )
                headless_template_url = (
                    f"https://s3.{region}.amazonaws.com/{bucket_full}/{s3_key}"
                )

                # Validate headless template via CloudFormation API
                if not no_validate:
                    try:
                        cf_client = boto3.client("cloudformation", region_name=region)
                        cf_client.validate_template(TemplateURL=headless_template_url)
                    except Exception as e:
                        return PublishResult(
                            success=False,
                            template_path=template_path,
                            template_url=template_url,
                            headless_template_path=headless_template_path,
                            headless_template_url=headless_template_url,
                            bucket=bucket_full,
                            prefix=prefix,
                            version=version,
                            error=f"Headless template validation failed: {e}",
                        )

            terraform_info: dict = {}
            terraform_variants: dict = {}
            if terraform:
                # The standard module, then one per variant this run published.
                # A variant whose template this run did not upload is refused
                # rather than read: the key may hold an older publish's template.
                produced = {
                    "headless": headless_template_url,
                    "govcloud": govcloud_template_url,
                }
                wanted = [None] + [
                    v
                    for v, on in (("headless", headless), ("govcloud", govcloud))
                    if on
                ]
                for variant in wanted:
                    label = f"{variant} " if variant else ""
                    try:
                        # Defensive: both transforms now fail the build before
                        # this point, so this cannot be reached today. It stays so
                        # a variant template this run did not upload is never read.
                        if variant and not produced[variant]:  # pragma: no cover
                            raise IDPStackError(
                                f"the {variant} template was not published"
                            )
                        info = self.publish_terraform(
                            source_dir=source_dir,
                            bucket=bucket_full,
                            prefix=prefix,
                            region=region,
                            version=version,
                            public=public,
                            variant=variant,
                        )
                    except (IDPConfigurationError, IDPStackError) as e:
                        return PublishResult(
                            success=False,
                            template_path=template_path,
                            template_url=template_url,
                            headless_template_url=headless_template_url,
                            govcloud_template_url=govcloud_template_url,
                            bucket=bucket_full,
                            prefix=prefix,
                            version=version,
                            error=f"Terraform {label}module publish failed: {e}",
                        )
                    if variant:
                        terraform_variants[variant] = info
                    else:
                        terraform_info = info
                # Each bundled extension's module, beside its template, so a
                # Terraform host can install it (the web UI's configuration
                # reads <prefix>/extensions/<id>/terraform/).
                try:
                    self.publish_bundled_extension_modules(
                        source_dir=source_dir,
                        bucket=bucket_full,
                        region=region,
                        public=public,
                        published=getattr(
                            publisher, "published_extension_templates", []
                        ),
                    )
                except (IDPConfigurationError, IDPStackError) as e:
                    return PublishResult(
                        success=False,
                        template_path=template_path,
                        template_url=template_url,
                        headless_template_url=headless_template_url,
                        govcloud_template_url=govcloud_template_url,
                        bucket=bucket_full,
                        prefix=prefix,
                        version=version,
                        error=f"Terraform extension module publish failed: {e}",
                    )

            return PublishResult(
                success=True,
                image_push=image_push,
                image_layout=image_layout,
                third_party_sources=sources_result,
                extensions_left_out=extensions_left_out,
                terraform_module_url=terraform_info.get("moduleUrl"),
                terraform_module_sha256=terraform_info.get("sha256"),
                terraform_pointer_url=terraform_info.get("pointerUrl"),
                terraform_versions_index_url=terraform_info.get("versionsIndexUrl"),
                terraform_variant_modules=terraform_variants,
                template_path=template_path,
                template_url=template_url,
                headless_template_path=headless_template_path,
                headless_template_url=headless_template_url,
                govcloud_template_path=govcloud_template_path,
                govcloud_template_url=govcloud_template_url,
                bucket=bucket_full,
                prefix=prefix,
                version=version,
            )

        except Exception as e:
            raise IDPStackError(f"Publish failed: {e}") from e

    def push_images(
        self,
        ecr_repository: str,
        *,
        layout_dir: Optional[str] = None,
        source_dir: str = ".",
        region: Optional[str] = None,
        workers: Optional[int] = None,
    ) -> ImagePushResult:
        """Push every image of a local OCI image layout to an ECR repository.

        The copy is byte-preserving (ECR's layer-upload API and ``PutImage`` with
        the manifest verbatim, no Docker), so each image keeps the digest the
        published templates pin. Blobs already in the repository are skipped, so a
        second push of the same layout uploads nothing. Each image is tagged
        ``sha256-<hex of its digest>``, a tag that never moves, which suits a
        repository with ``IMMUTABLE`` tags. Nothing is ever deleted from the
        repository.

        Args:
            ecr_repository: ``<account>.dkr.ecr.<region>.amazonaws.com/<name>``,
                in ``region``. The caller needs ``ecr:BatchCheckLayerAvailability``,
                ``ecr:InitiateLayerUpload``, ``ecr:UploadLayerPart``,
                ``ecr:CompleteLayerUpload``, ``ecr:PutImage``, ``ecr:ListImages``
                and ``ecr:DescribeImages`` on it.
            layout_dir: The layout directory. Default: the publisher's store,
                ``<source_dir>/.aws-sam/images/oci``.
            source_dir: The project root, used only to find the default layout.
            region: AWS region; falls back to the client's.
            workers: Concurrent blob uploads (default 16, the measured knee).

        Returns:
            ImagePushResult with the digest-pinned URI of every image.

        Raises:
            IDPConfigurationError: The URI is invalid, in another Region, or the
                repository does not exist.
            IDPValidationError: The layout is missing, malformed, or a digest does
                not match its bytes.
            IDPProcessingError: An AWS call failed (the message names it, and says
                when a KMS key or a permission is the cause).
        """
        from idp_sdk._core import oci_ecr
        from idp_sdk._core.region import resolve_region

        region = resolve_region(region or self._client._region)
        if not region:
            raise IDPConfigurationError(
                "Region is required to push images. Specify via --region or the "
                "client region."
            )
        _parse_repository(ecr_repository, region)
        path = layout_dir or os.path.join(
            os.path.abspath(source_dir), LOCAL_IMAGE_LAYOUT_DIR
        )
        options = {"workers": workers} if workers else {}
        try:
            source = oci_ecr.DirSource(path)
            result = oci_ecr.copy_layout(
                source,
                ecr_repository,
                expected_region=region,
                ecr_client=oci_ecr.default_ecr_client(
                    region, workers or oci_ecr.DEFAULT_WORKERS
                ),
                **options,
            )
        except oci_ecr.OciEcrError as e:
            raise _image_copy_error(e) from None
        except Exception as e:  # noqa: BLE001 - anything else is still a failed push
            raise IDPProcessingError(f"{type(e).__name__}: {e}") from None
        return _image_push_result(result)

    def extension_images(
        self,
        project_dir: str,
        template_path: str,
        *,
        mirror_flags: Optional[dict] = None,
        remote_arm64_builder: Optional[str] = None,
        jobs: Optional[int] = None,
        log=None,
        progress=None,
        engine=None,
        platform_checkout: Optional[str] = None,
        extension_root: Optional[str] = None,
    ):
        """The image build of one extension template, as ``idp-cli publish`` does it.

        For ``idp-feature-cli publish``, which publishes an extension that is not
        bundled with the accelerator. When the template names a container image
        (``<IMAGE_DIGEST:<key>>``) or carries the inline image bootstrap, returns the
        planned build, whose ``build(region=, bucket=, expected_bucket_owner=)``,
        ``bake(text, bucket=, extension_base=, version=)`` and
        ``upload(s3, bucket, prefix_and_version)`` build the images into the
        project's own layout, write the bootstrap and every digest into a template,
        and upload the layout. The plan has already refused what the publish could
        not complete, before anything is built. When the template names no image,
        returns ``None``. Either way the mirror settings' package-index and npm
        environment is exported, as ``idp-cli publish`` exports it, so the
        extension's UI build uses the same mirrors.

        Args:
            project_dir: The extension project (holding ``feature.yaml``). Inside a
                checkout of the accelerator, its template's image sources are named
                relative to the checkout's root; outside one, relative to the
                project directory.
            template_path: The extension's source template.
            mirror_flags: ``{setting: value}`` for the mirror settings of
                ``idp-cli publish`` (``python_index_url``, ``registry_mirrors``, ...);
                a setting not given defaults from its environment variable.
            remote_arm64_builder: ``auto``, ``always``, ``never`` or ``None``
                (``IDP_REMOTE_ARM64_BUILDER``, then ``auto``).
            jobs: Images built at a time (default: the CPU count, at most 8).
            log: Called with each progress line.
            progress: Called with each line of a remote arm64 build's log.
            engine: Replaces the image engine (tests only).
            platform_checkout: The accelerator checkout to build with
                (``--platform-checkout``). Default: ``IDP_PLATFORM_CHECKOUT``, then
                the nearest checkout at or above ``project_dir``.
            extension_root: What ``${IDP_EXTENSION_ROOT}`` names for a project
                outside the checkout (``--extension-root``). Default:
                ``IDP_EXTENSION_ROOT``, then the git top level of the project.

        Raises:
            IDPValidationError: The extension's images cannot be published: see
                ``idp_sdk/_core/extension_images.py`` for each refusal.
        """
        from pathlib import Path

        from idp_sdk._core import extension_images as ext

        request = ext.ImageBuildRequest(
            mirror_flags=dict(mirror_flags or {}),
            remote_arm64_builder=remote_arm64_builder,
            jobs=jobs,
            platform_checkout=platform_checkout,
            extension_root=extension_root,
        )
        content = ext.template_content(Path(template_path).read_text(encoding="utf-8"))
        if not ext.declares_images(content):
            settings = ext.mirror_settings(request.mirror_flags, os.environ)
            os.environ.update(settings.tool_environment())
            return None
        images = ext.ExtensionImages(
            project_dir,
            template_path,
            request,
            log=log or print,
            progress=progress,
            engine=engine,
        )
        images.plan()
        images.apply_settings()
        return images

    def third_party_notice_enabled(self, flag: Optional[str] = None) -> bool:
        """Whether a publish generates its third-party notice.

        ``flag`` is ``--third-party-notice`` (``"on"`` or ``"off"``); without it,
        ``IDP_THIRD_PARTY_NOTICE`` decides, and the default is on. ``idp-cli
        publish`` and ``idp-feature-cli publish`` read the same setting.

        Raises:
            IDPValidationError: the flag or the variable is neither on nor off.
        """
        from idp_sdk._core.third_party import publishing

        try:
            return publishing.notice_enabled(flag, os.environ)
        except publishing.NoticeError as e:
            raise IDPValidationError(str(e)) from None

    def add_extension_image_notices(
        self,
        images: Any,
        *,
        version: str,
        product: str,
        project_dir: Optional[str] = None,
        first_party_licence: Optional[str] = None,
        first_party_licence_file: Optional[str] = None,
        first_party_licence_file_declared: bool = True,
        first_party_address: str = "",
    ) -> Dict[str, str]:
        """Put each of an extension's images' own notice inside it.

        ``images`` is what :meth:`extension_images` returned, after its build. Each
        image gets ``/usr/share/doc/idp/THIRD-PARTY-LICENSES.txt`` as its last layer, as
        ``idp-cli publish`` does for the release's images, and ``images.digests`` is
        updated to the new digests, so the template is baked with them. Returns
        ``{key: new digest}``.
        """
        from idp_sdk._core import image_publish, third_party

        try:
            found = third_party.scan_built_images(
                images.layout_dir,
                images.work_dir,
                repo_root=images.checkout,
                project_roots=[Path(project_dir)] if project_dir else [],
                first_party_licence_files=_first_party_licence_files(
                    first_party_licence_file,
                    first_party_licence_file_declared,
                    images.checkout,
                ),
                first_party_licence_root=Path(project_dir) if project_dir else None,
            )
        except third_party.publishing.NoticeError as e:
            raise IDPValidationError(str(e)) from None
        if found is None:
            return {}
        try:
            third_party.refuse_forbidden_in_images(found)
        except third_party.publishing.NoticeError as e:
            raise IDPValidationError(f"The images cannot be published: {e}") from None
        changed = third_party.add_notices_to_images(
            images.layout_dir,
            found,
            version=version,
            product=product,
            first_party_licence=first_party_licence,
            first_party_address=first_party_address,
        )
        images.digests = image_publish.image_digests(
            image_publish.read_records(images.layout_dir)
        )
        return changed

    def extension_third_party_notice(
        self,
        *,
        images: Any,
        ui_project: str,
        ui_bundle: str,
        version: str,
        product: str,
        log: Any = None,
        ui_graph: Optional[str] = None,
        project_dir: Optional[str] = None,
        first_party_licence: Optional[str] = None,
        first_party_licence_file: Optional[str] = None,
        first_party_licence_file_declared: bool = True,
        first_party_address: str = "",
        public: bool = False,
        ui_notice_file: Optional[str] = None,
    ) -> Any:
        """The third-party notice of an extension, from its built images and UI.

        ``public`` makes strict mode the default (``IDP_THIRD_PARTY_NOTICE_STRICT``
        still decides when it is set).

        ``images`` is what :meth:`extension_images` returned, after its build, or
        ``None`` for an extension with no image; its layout is read exactly as
        ``idp-cli publish`` reads the release's (``third_party.scan_built_images``).
        The UI's npm packages come from ``ui_graph``, the module graph the UI build
        recorded (``IDP_UI_MODULE_GRAPH``), so they are exactly what the bundle holds;
        without one they come from ``ui_project``'s ``package-lock.json`` and the
        missing graph is a blocker. ``ui_notice_file`` is the
        ``THIRD-PARTY-LICENSES.txt`` the UI build writes beside the bundle; when it
        is given and the file does not exist, that is a blocker too.
        ``project_dir``'s own Python packages are first-party,
        ``first_party_licence`` is what the notice says their licence is (default:
        MIT-0), and ``first_party_address`` is where the extension is published (none
        by default). A licence file in the images byte-identical to
        ``first_party_licence_file`` (the extension's own ``LICENSE``) is first-party,
        not a component; :meth:`add_extension_image_notices` takes the same argument.
        ``first_party_licence_file_declared`` says whether ``feature.yaml`` names the
        file (``licenseFile``); a default ``LICENSE`` with a standard licence text is
        not used. Every blocker is passed to ``log``; in strict mode one is refused.
        Upload the result with :meth:`upload_third_party_notice`.

        Raises:
            IDPValidationError: the notice has a blocker under strict mode, holds a
                component no release may hold, or the UI project cannot be read.
        """
        from idp_sdk._core import third_party
        from idp_sdk._core.third_party import publishing, webui

        say = log or print
        try:
            found = (
                third_party.scan_built_images(
                    images.layout_dir,
                    images.work_dir,
                    repo_root=images.checkout,
                    project_roots=[Path(project_dir)] if project_dir else [],
                    first_party_licence_files=_first_party_licence_files(
                        first_party_licence_file,
                        first_party_licence_file_declared,
                        images.checkout,
                    ),
                    first_party_licence_root=Path(project_dir) if project_dir else None,
                )
                if images is not None
                else None
            )
            if ui_graph:
                components, texts = webui.inventory(
                    Path(ui_project), webui.read_graph(Path(ui_graph))
                )
            else:
                components, texts = webui.lockfile_inventory(
                    Path(ui_project), bundle=ui_bundle
                )
                components.append(
                    third_party.Component(
                        "npm",
                        f"the bundled npm packages of {ui_bundle}",
                        "",
                        "",
                        web_ui=True,
                        evidence=(
                            "the UI build recorded no module graph, so the packages "
                            "above are its lockfile's production dependencies rather "
                            "than what the bundle holds"
                        ),
                        notes=["not identified"],
                    )
                )
            if ui_notice_file and not Path(ui_notice_file).is_file():
                components.append(
                    third_party.Component(
                        "npm",
                        f"the licence file of {ui_bundle}",
                        "",
                        "",
                        web_ui=True,
                        evidence=(
                            "the UI build wrote no THIRD-PARTY-LICENSES.txt beside the "
                            "bundle; add thirdPartyNotices() from the host UI's "
                            "scripts/third-party-notices.mjs to its vite.config"
                        ),
                        notes=["not identified"],
                    )
                )
            notice = third_party.release_notice(
                version=version,
                images_found=found,
                ui=third_party.UiInventory(components, texts),
                web_ui_bundle=ui_bundle,
                product=product,
                first_party_licence=first_party_licence
                or third_party.DEFAULT_FIRST_PARTY_LICENCE,
                first_party_address=first_party_address,
            )
            publishing.refuse_forbidden(notice)
            publishing.refuse_blockers(notice, os.environ, say, public=public)
        except (publishing.NoticeError, webui.GraphError) as e:
            raise IDPValidationError(str(e)) from None
        return notice

    def upload_third_party_notice(
        self,
        notice: Any,
        *,
        s3_client: Any,
        bucket: str,
        version_prefix: str,
        out_dir: str,
        text_file: Optional[str] = None,
    ) -> List[str]:
        """Upload ``THIRD-PARTY-LICENSES.txt`` and ``third-party-inventory.json``.

        To ``<version_prefix>/``, each only when its bytes changed, with a local
        copy in ``out_dir``; returns the names uploaded. ``text_file`` is uploaded
        as ``THIRD-PARTY-LICENSES.txt`` instead of the rendered notice: an
        extension's UI build writes its own beside its ``ui-bundle.js``. When that
        file does not exist (a blocker :meth:`extension_third_party_notice`
        reported), the rendered notice is uploaded.
        """
        from idp_sdk._core.third_party import publishing

        return publishing.upload(
            s3_client,
            bucket,
            version_prefix,
            notice,
            Path(out_dir),
            text=(
                Path(text_file).read_bytes()
                if text_file and Path(text_file).is_file()
                else None
            ),
        )

    def third_party_sources(
        self,
        s3: Any,
        bucket: str,
        prefix_and_version: str,
        *,
        project_dir: str,
        layout_dir: str,
        cache_dir: str,
        version: str,
        log=None,
        work_dir: Optional[str] = None,
    ) -> Optional[ThirdPartySourcesResult]:
        """Check a layout's images and upload the sources of what they hold.

        The step ``idp-cli publish`` runs (``idp_sdk/_core/sources``), for
        ``idp-feature-cli publish``: every image of ``layout_dir`` is checked against
        ``project_dir``'s ``third-party-sources.json`` and
        ``images/base-images.lock.json``, then each source its images hold is
        fetched, checked and uploaded to ``<prefix_and_version>/sources/`` with
        ``SOURCES-MANIFEST.json``. Every component of the images' third-party
        inventory in the class whose source a release publishes must be covered by
        a package of the spec; the layout is scanned for it, with the image engine's
        ``work_dir`` (``ExtensionImages.work_dir``) when given, so the scan reads
        what the build used. ``None`` when no image holds a listed component.

        Raises:
            IDPStackError: An image holds a component the spec does not list, lacks
                a licence file or ``SOURCES.txt``, or a source cannot be fetched or
                differs from a file already published; the message names each one,
                and nothing is uploaded when the check fails.
        """
        from pathlib import Path

        from idp_sdk._core import sources

        try:
            upload = sources.release.publish_release_sources(
                s3,
                bucket,
                prefix_and_version,
                Path(project_dir),
                [Path(layout_dir)],
                Path(cache_dir),
                version,
                log=log or (lambda _m: None),
                work_dir=Path(work_dir) if work_dir else None,
            )
        except sources.SourcesError as error:
            raise IDPStackError(f"Third-party sources: {error}") from None
        return _sources_result(upload)

    def check_ui_sources(
        self,
        project_dir: str,
        ui_components: Any,
        label: str,
        ui_project: Optional[str] = None,
    ) -> List[str]:
        """Problems with a UI bundle's components against ``project_dir``'s
        ``third-party-sources.json``; [] if none.

        A component in the class whose source a release publishes (a copyleft or
        dual licence) is a problem: an extension's UI has no group of the spec, so
        no source is published for it. ``label`` names the UI in the messages.
        ``ui_components`` is the UI inventory's components; ``None`` reads them from
        ``ui_project``'s lockfile (every production package, so at least what the
        bundle holds). See ``idp_sdk/_core/sources/release.check_web_ui``.
        """
        from pathlib import Path

        from idp_sdk._core import sources

        if not (Path(project_dir) / sources.SPEC_FILE).is_file():
            return []  # a checkout without the spec publishes no sources at all
        if ui_components is None:
            from idp_sdk._core.third_party import webui

            if not ui_project:
                return []
            ui_components, _texts = webui.lockfile_inventory(Path(ui_project), label)
            for component in ui_components:
                component.web_ui = True
        try:
            spec = sources.load_spec(Path(project_dir))
        except sources.SourcesError as error:
            return [str(error)]
        return sources.release.check_web_ui(
            spec, ui_components, label, extension_ui=True
        )

    def backfill_compliance(
        self,
        version: str,
        region: str,
        *,
        source_dir: str = ".",
        bucket: Optional[str] = None,
        prefix: Optional[str] = None,
        dry_run: bool = True,
        cache_dir: Optional[str] = None,
        seed_layouts: Optional[List[str]] = None,
        log=None,
        image_work_dir: Optional[str] = None,
    ) -> BackfillResult:
        """Add the third-party sources to a published release.

        Reads the release anonymously, from its template's image list down to every
        blob, checked by digest; checks its images against ``source_dir``'s
        ``third-party-sources.json`` with the base images of the ``v<version>`` tag,
        as a publish does but without the notice files the release predates (so
        ``source_dir``'s spec must still list the component versions that release's
        base images hold); and,
        unless ``dry_run``, uploads only keys that do not exist yet under
        ``<prefix>/<version>/sources/`` and each open-source extension's
        ``<artifactPrefix>/<latestVersion>/sources/`` (the extension's own version
        in the release catalog), with the release's ``public-read``
        ACL, and the third-party notice (``THIRD-PARTY-LICENSES.txt`` and
        ``third-party-inventory.json``) beside each target's ``sources/``, through
        ``idp_sdk._core.third_party.backfill_notice``. It refuses to
        replace a key with other bytes and writes nothing outside ``sources/`` and
        the notice's own two keys. See ``idp_sdk/_core/sources/backfill.py``.

        Args:
            version: The published release, for example ``"0.7.0"``.
            region: The release Region; its bucket is read from it.
            source_dir: A checkout holding the release tag and ``CHANGELOG.md``.
            bucket, prefix: The release bucket (full name) and key prefix. Default:
                the URL ``CHANGELOG.md`` lists for ``version`` and ``region`` under
                its ``## Templates`` heading.
            dry_run: Plan only (the default). ``False`` uploads, with the signed
                credentials of this process.
            cache_dir: Blob and download cache (default ``<source_dir>/.aws-sam/backfill``).
            seed_layouts: Local OCI layouts whose blobs are used when they hash to
                the release's digests.
            image_work_dir: An image engine work directory (default
                ``<source_dir>/.aws-sam/images/work`` when it exists), whose Maven
                repository identifies the classes shaded into a released jar, as a
                publish's scan does; without one those classes are not identified.

        The third-party notice is generated before anything is written; while it has
        anything a strict publish refuses (``publishing.strict_problems``: a blocker,
        an item not read, or what no release may ship) the run writes nothing (each
        is listed in ``failures``), and an upload raises. An upload plans twice on purpose: once to check, and
        once with the signed client that writes.

        Raises:
            IDPConfigurationError: The bucket cannot be determined, or the tag is missing.
            IDPStackError: An image holds a component the spec does not list, a source
                cannot be fetched, a key conflicts, or an upload fails.
        """
        from pathlib import Path

        import boto3
        from botocore.exceptions import BotoCoreError, ClientError

        from idp_sdk._core.images.sources_spec import SourcesError
        from idp_sdk._core.sources import backfill as bf

        root = Path(source_dir).resolve()
        if not bucket or not prefix:
            found = _release_location(root / "CHANGELOG.md", version, region)
            if found is None:
                raise IDPConfigurationError(
                    f"CHANGELOG.md lists no {region} template URL for {version}; "
                    "pass bucket and prefix"
                )
            bucket, prefix = bucket or found[0], prefix or found[1]
        signed = None if dry_run else boto3.client("s3", region_name=region)
        work = Path(image_work_dir) if image_work_dir else root / ".aws-sam/images/work"
        work = work if work.is_dir() else None
        repository = work / "cache" / "maven-repository" if work else None
        maven = [repository] if repository and repository.is_dir() else []

        def run(upload: bool):
            return bf.backfill(
                version, region, bucket, prefix, root,
                Path(cache_dir) if cache_dir else root / ".aws-sam" / "backfill",
                dry_run=not upload, s3=signed if upload else None,
                seeds=[Path(p) / "blobs" / "sha256" for p in seed_layouts or []],
                log=log or (lambda _m: None),
                work_dir=work,
            )  # fmt: skip

        blockers: dict = {}
        # The released UI's npm tarballs, read for their licence files.
        npm_cache = (
            Path(cache_dir) if cache_dir else root / ".aws-sam" / "backfill"
        ) / "npm"
        try:
            report = run(upload=False)
            if not dry_run:
                # The notice is checked before anything is written: a notice with a
                # blocker is not published, so neither are the sources beside it.
                _backfill_notice(
                    report, True, None, bucket, log, root, blockers, npm_cache,
                    maven,
                )  # fmt: skip
                if blockers:
                    raise IDPStackError(
                        "Backfill refused before writing anything: the notices have "
                        f"{sum(len(v) for v in blockers.values())} problems a strict "
                        "publish refuses "
                        f"({_blocker_summary(blockers)}); run without --upload to "
                        "see them"
                    )
                report = run(upload=True)
        except (ClientError, BotoCoreError) as error:
            raise IDPStackError(f"Backfill failed: {error}") from None
        except SourcesError as error:
            message = str(error)
            if "has no tag" in message or "lists no" in message:
                raise IDPConfigurationError(message) from None
            raise IDPStackError(f"Backfill failed: {message}") from None
        notice = _backfill_notice(
            report, dry_run, signed, bucket, log, root, blockers, npm_cache, maven
        )
        notice_failures = [
            f"{label}: the notice: {problem}"
            for label, problems in blockers.items()
            for problem in problems
        ]
        failures = list(report.failures) + notice_failures
        # The summary lists every unresolved item once: the plan's own, then the
        # notice's.
        summary = "\n".join(
            [report.summary(), *(f"  UNRESOLVED {f}" for f in notice_failures)]
        )
        return BackfillResult(
            version=version, bucket=bucket, dry_run=dry_run, failures=failures,
            notice=notice, summary=summary,
            targets=[
                BackfillTarget(
                    label=t.label, prefix=f"{t.prefix_and_version}/sources/",
                    packages=[f"{p.name} {p.version}" for p in t.packages],
                    new_keys=t.plan_new, present_keys=t.plan_present,
                    conflicting_keys=t.plan_conflicts,
                    bytes_total=t.bytes_total, notice_keys=t.notice_keys,
                    notice_conflicts=t.notice_conflicts,
                    uploaded=t.upload.files_uploaded + int(t.upload.manifest_written) if t.upload else 0,
                )
                for t in report.targets
            ],
        )  # fmt: skip

    def refuse_unresolved_tokens(self, text: str, where: str) -> None:
        """Refuse a template that still holds a publish token.

        The check ``idp-cli publish`` runs on every template it uploads:
        ``<IMAGE_DIGEST:...>``, any ``<..._TOKEN>``, and the bare ``<VERSION>``,
        ``<BUILD_DATE_TIME>`` and ``<PUBLIC_SAMPLE_UDOP_MODEL>``. A template with
        one left in it deploys a function CloudFormation cannot create, or a value
        that names nothing.

        Raises:
            IDPValidationError: naming up to ten of the tokens found.
        """
        from idp_sdk._core import image_publish

        try:
            image_publish.refuse_unresolved_tokens(text, where)
        except image_publish.UnresolvedTokenError as e:
            raise IDPValidationError(str(e)) from None

    def publish_terraform(
        self,
        source_dir: str,
        bucket: str,
        prefix: str,
        region: str,
        version: str,
        *,
        public: bool = False,
        template_key: Optional[str] = None,
        variant: Optional[str] = None,
    ) -> dict:
        """Translate a published main template to a Terraform module and upload it.

        The main template is read back from ``s3://<bucket>/<template_key>``
        (default ``<prefix>/idp-main.yaml``, or ``<prefix>/idp-<variant>.yaml``
        for a variant, where :meth:`build` puts them), and translated online:
        nested templates are fetched by their ``TemplateURL``. The module tree is
        zipped deterministically and uploaded to the same bucket and prefix as
        the templates. Before translating, the module the bucket's latest
        pointer names is read, and its ``idp-terraform.json`` passed to the
        translator, which writes ``moved`` blocks for every resource whose
        address changed since that release::

            <prefix>/<version>/terraform/idp-terraform-<version>.zip
            <prefix>/<version>/terraform/idp-terraform-<version>.zip.sha256
            <prefix>/terraform/idp-terraform-versions.json
            <prefix>/terraform/idp-terraform-latest.json

        The versions index lists every published version with its immutable
        key, checksum and date. A release version (``X.Y.Z``) whose index entry
        or existing zip has a different checksum is refused before any module
        object is written (the templates :meth:`build` uploaded are already
        replaced by then); a pre-release version (``X.Y.Z.dev1``) is replaced.

        A variant (``headless`` or ``govcloud``) is named in every key:
        ``idp-terraform-<variant>-<version>.zip``,
        ``idp-terraform-<variant>-versions.json`` and
        ``idp-terraform-<variant>-latest.json``.

        Args:
            source_dir: Source checkout holding ``terraform/translator``.
            bucket: Full artifact bucket name (with the region suffix).
            prefix: S3 key prefix the templates were published under.
            region: Region of the bucket.
            version: Published version (labels the deployment, names the zip).
            public: Apply ``public-read`` to the uploaded objects.
            template_key: Key of the published main template.
            variant: ``None`` for the standard template, or ``headless`` /
                ``govcloud``.

        Returns:
            ``{"moduleUrl", "sha256", "pointerUrl", "versionsIndexUrl",
            "version"}``; ``moduleUrl``
            is an HTTPS S3 URL ending ``.zip``, usable as a module source.

        Raises:
            IDPConfigurationError: The translator is not in ``source_dir``.
            IDPStackError: Translation or upload failed.
        """
        from idp_sdk._core import terraform_deploy as tf

        tf.check_variant(variant)
        if not version:
            raise IDPConfigurationError("a version is required to publish a module")
        source_dir = os.path.abspath(source_dir)
        work = os.path.join(source_dir, ".aws-sam", "terraform")
        if variant:
            work = os.path.join(work, variant)
        os.makedirs(work, exist_ok=True)
        key = template_key or tf.variant_template_key(prefix, variant)
        local_template = os.path.join(work, os.path.basename(key))
        from idp_sdk._core.s3_security import (
            BucketNotOwnedError,
            confirm_bucket_owner,
            default_bucket_owner,
        )

        expected_owner = default_bucket_owner(bucket, region)
        s3 = _artifacts_s3_client(region, bucket, expected_owner)
        if expected_owner:
            # The translator reads the nested templates from this bucket with its
            # own S3 client, so the owner is also confirmed up front.
            try:
                confirm_bucket_owner(s3, bucket, expected_owner)
            except BucketNotOwnedError as e:
                raise IDPStackError(str(e)) from e
        try:
            s3.download_file(bucket, key, local_template)
        except Exception as e:
            raise IDPStackError(
                f"cannot read the published template s3://{bucket}/{key}: {e}"
            ) from e
        previous_zip = tf.previous_release_module(s3, bucket, prefix, variant)
        previous = (
            tf.manifest_from_zip(previous_zip) if previous_zip is not None else None
        )
        module_dir = tf.translate_published_template(
            source_dir, local_template, work, version, previous, previous_zip
        )
        try:
            return tf.upload_module(
                s3,
                module_dir=module_dir,
                bucket=bucket,
                prefix=prefix,
                region=region,
                version=version,
                public=public,
                variant=variant,
            )
        except Exception as e:
            raise IDPStackError(f"Terraform module upload failed: {e}") from e

    def publish_bundled_extension_modules(
        self,
        *,
        source_dir: str,
        bucket: str,
        region: str,
        public: bool,
        published: List[Dict[str, Any]],
    ) -> List[Dict[str, str]]:
        """Translate each bundled extension's published template to a module and
        upload it beside the template, as ``idp-feature-cli publish --terraform``
        does for one extension.

        ``published`` is what this run uploaded (the publisher's
        ``published_extension_templates``): each template is read back from the
        bucket, so the module is translated from exactly the bytes published. An
        extension that declares ``workflowServiceRoles`` gets one too: a Terraform
        host checks its registration's roles by their generated names instead of by
        a stack (register_feature's ``_terraform_role_check``).

        Returns one ``{"featureId", "moduleUrl", "sha256"}`` per module uploaded.
        """
        from idp_sdk._core import extension_terraform as ext
        from idp_sdk._core.s3_security import default_bucket_owner

        source_dir = os.path.abspath(source_dir)
        published = [e for e in (published or []) if isinstance(e, dict)]
        if not published:
            return []
        s3 = _artifacts_s3_client(region, bucket, default_bucket_owner(bucket, region))
        modules: List[Dict[str, str]] = []
        for entry in published:
            feature_id = entry["featureId"]
            work = (
                Path(source_dir) / ".aws-sam" / "terraform" / "extensions" / feature_id
            )
            work.mkdir(parents=True, exist_ok=True)
            template = work / "template.yaml"
            try:
                s3.download_file(bucket, entry["templateKey"], str(template))
            except Exception as e:
                raise IDPStackError(
                    f"cannot read the published template "
                    f"s3://{bucket}/{entry['templateKey']}: {e}"
                ) from e
            try:
                module_dir = ext.translate_template(
                    Path(source_dir), template, work / "module"
                )
                uploaded = ext.upload_module(
                    s3,
                    module_dir=module_dir,
                    bucket=bucket,
                    region=region,
                    extension_base=entry["extensionBase"],
                    feature_id=feature_id,
                    version=entry["version"],
                    make_public=public,
                )
            except ext.ExtensionTerraformError as e:
                raise IDPStackError(f"{feature_id}: {e}") from e
            print(f"  Terraform module of {feature_id}: {uploaded.module_url}")
            modules.append(
                {
                    "featureId": feature_id,
                    "moduleUrl": uploaded.module_url,
                    "sha256": uploaded.sha256,
                }
            )
        return modules

    def transform_template_headless(
        self,
        source_template: str,
        output_path: Optional[str] = None,
        *,
        update_govcloud_config: bool = False,
        verbose: bool = False,
    ) -> TemplateTransformResult:
        """Transform a CloudFormation template for headless (no-UI) deployment.

        Removes the web UI, the UI REST API, Cognito, Agent, HITL, and Knowledge
        Base resources from the template.

        Args:
            source_template: Path to the source CloudFormation YAML template.
            output_path: Path to write the headless template. If not provided,
                        appends '-headless' to the source filename.
            update_govcloud_config: If True, update configuration maps for GovCloud.
            verbose: If True, enable verbose logging.

        Returns:
            TemplateTransformResult with paths and status.
        """
        from idp_sdk._core.template_transform import HeadlessTemplateTransformer

        if not os.path.exists(source_template):
            return TemplateTransformResult(
                success=False,
                input_path=source_template,
                error=f"Source template not found: {source_template}",
            )

        if not output_path:
            base, ext = os.path.splitext(source_template)
            output_path = f"{base}-headless{ext}"

        try:
            transformer = HeadlessTemplateTransformer(verbose=verbose)
            success = transformer.transform(
                source_template,
                output_path,
                update_govcloud_config=update_govcloud_config,
            )

            if success:
                return TemplateTransformResult(
                    success=True,
                    input_path=source_template,
                    output_path=output_path,
                )
            else:
                return TemplateTransformResult(
                    success=False,
                    input_path=source_template,
                    output_path=output_path,
                    error="Template transformation failed validation",
                )

        except Exception as e:
            return TemplateTransformResult(
                success=False,
                input_path=source_template,
                error=str(e),
            )

    def transform_template_govcloud(
        self,
        source_template: str,
        output_path: Optional[str] = None,
        *,
        verbose: bool = False,
        lint_region: Optional[str] = DEFAULT_GOVCLOUD_LINT_REGION,
    ) -> TemplateTransformResult:
        """Transform a template for GovCloud (CloudFront-free, API-Gateway hosting).

        Unlike the headless transform, this KEEPS the full Web UI but removes the
        ``AWS::CloudFront::*`` resources (which do not exist in GovCloud regions
        and cause ``E3006`` errors) and forces ``WebUIHosting=APIGateway`` so the
        UI is served as an S3 proxy on the REST API.

        After the transform, the output template is linted with a region-aware
        ``cfn-lint`` (``lint_region``, default ``us-gov-west-1``) so that any
        remaining GovCloud-unsupported resource type (``E3006``) fails the
        transform loudly rather than surfacing only at deploy time. The lint is
        offline (no credentials). It is skipped gracefully if cfn-lint is not
        installed. Pass ``lint_region=None`` to disable the lint gate.

        Args:
            source_template: Path to the source CloudFormation YAML template.
            output_path: Path to write the transformed template. Defaults to
                appending ``-govcloud`` to the source filename.
            verbose: If True, enable verbose logging.
            lint_region: GovCloud region to lint the transformed template
                against, or None to skip the region-aware lint gate.

        Returns:
            TemplateTransformResult with paths and status.
        """
        from idp_sdk._core.template_transform import GovCloudTemplateTransformer

        if not os.path.exists(source_template):
            return TemplateTransformResult(
                success=False,
                input_path=source_template,
                error=f"Source template not found: {source_template}",
            )

        if not output_path:
            base, ext = os.path.splitext(source_template)
            output_path = f"{base}-govcloud{ext}"

        try:
            transformer = GovCloudTemplateTransformer(verbose=verbose)
            success = transformer.transform(source_template, output_path)
            if not success:
                return TemplateTransformResult(
                    success=False,
                    input_path=source_template,
                    output_path=output_path,
                    error="GovCloud template transformation failed validation",
                )

            # Region-aware cfn-lint gate: catch any GovCloud-unsupported resource
            # type (E3006) that survived the transform, against a GovCloud region.
            if lint_region:
                ran, errors, note = _cfn_lint_region_errors(output_path, lint_region)
                if ran and errors:
                    preview = "\n".join(errors[:10])
                    return TemplateTransformResult(
                        success=False,
                        input_path=source_template,
                        output_path=output_path,
                        error=(
                            f"GovCloud template still has cfn-lint errors for "
                            f"{lint_region} (a resource type unsupported in "
                            f"GovCloud likely survived the transform):\n{preview}"
                        ),
                    )

            return TemplateTransformResult(
                success=True,
                input_path=source_template,
                output_path=output_path,
            )
        except Exception as e:
            return TemplateTransformResult(
                success=False,
                input_path=source_template,
                error=str(e),
            )

    def upload_variant_template(
        self,
        template_path: str,
        variant: str,
        *,
        region: Optional[str] = None,
    ) -> str:
        """Upload a transformed template variant to the per-account artifacts bucket.

        Used by a ``--headless`` / ``--govcloud`` deploy with no ``--from-code``:
        the published template is transformed locally and has to be served from
        an S3 URL CloudFormation can read. The bucket is
        ``idp-accelerator-artifacts-<account>-<region>``, the one ``publish``
        uses, and it is created if it does not exist yet, by the same routine
        ``publish`` runs (versioning on, ``EnforceSSLOnly`` policy). An existing
        bucket of that name is used only if the caller's account owns it.

        Args:
            template_path: Local path of the transformed template.
            variant: ``"headless"`` or ``"govcloud"``; the object key is
                ``idp-cli/idp-<variant>.yaml``.
            region: AWS region. Falls back to the client region or boto3 default.

        Returns:
            The HTTPS S3 URL of the uploaded template.

        Raises:
            IDPConfigurationError: If no region can be resolved or ``variant`` is
                not one of the two variants.
            IDPStackError: If the bucket cannot be used or created, or the upload
                fails.
        """
        from idp_sdk._core.publish import IDPPublisher
        from idp_sdk._core.region import resolve_region

        if variant not in ("headless", "govcloud"):
            raise IDPConfigurationError(
                f"Unknown template variant {variant!r}; expected headless or govcloud"
            )
        region = resolve_region(region or self._client._region)
        if not region:
            raise IDPConfigurationError(
                "Region is required to upload a template. Specify via --region, "
                "client region, AWS_DEFAULT_REGION, AWS_REGION or a region in "
                "your AWS profile."
            )

        account_id = boto3.client("sts", region_name=region).get_caller_identity()[
            "Account"
        ]
        bucket = f"idp-accelerator-artifacts-{account_id}-{region}"
        s3_client = boto3.client("s3", region_name=region)

        publisher = IDPPublisher()
        publisher.region = region
        publisher.bucket = bucket
        publisher.s3_client = s3_client
        try:
            publisher.setup_artifacts_bucket(expected_owner=account_id)
        except SystemExit as e:
            raise IDPStackError(
                f"Cannot use or create the artifacts bucket {bucket} in account "
                f"{account_id} (see the message above). A bucket of that name "
                "owned by another account, or a missing s3:ListBucket, "
                "s3:CreateBucket, s3:PutBucketVersioning or s3:PutBucketPolicy "
                "permission, stops it here"
            ) from e

        key = f"idp-cli/idp-{variant}.yaml"
        # Deliberately not ASCII-checked (template_ascii): this re-uploads a
        # template somebody already published, transformed for one deploy, and
        # every release up to the one that introduced the check carries non-ASCII
        # text. Refusing it would stop `idp-cli deploy --headless/--govcloud`
        # from deploying those releases without protecting anything we publish.
        try:
            s3_client.upload_file(
                template_path,
                bucket,
                key,
                ExtraArgs={
                    "ContentType": "text/yaml",
                    "ExpectedBucketOwner": account_id,
                },
            )
        except Exception as e:
            raise IDPStackError(
                f"Uploading the {variant} template to s3://{bucket}/{key} failed: {e}"
            ) from e
        return f"https://s3.{region}.amazonaws.com/{bucket}/{key}"

    def print_deployment_urls(
        self,
        template_url: str,
        region: str,
        *,
        headless_template_url: Optional[str] = None,
        govcloud_template_url: Optional[str] = None,
        stack_name: str = "IDP",
        terraform_module_url: Optional[str] = None,
        terraform_pointer_url: Optional[str] = None,
        terraform_variant_modules: Optional[dict] = None,
    ) -> None:
        """Print deployment URLs and 1-click launch links.

        Args:
            template_url: S3 URL of the main template.
            region: AWS region.
            headless_template_url: S3 URL of the headless template (optional).
            govcloud_template_url: S3 URL of the GovCloud template (optional).
            stack_name: Default stack name for launch URL.
            terraform_module_url: Terraform module zip URL (optional).
            terraform_pointer_url: Terraform latest-pointer URL (optional).
            terraform_variant_modules: Variant name -> ``{"moduleUrl",
                "pointerUrl", ...}`` for the variant modules (optional).
        """
        if "us-gov" in region:
            domain = "amazonaws-us-gov.com"
        else:
            domain = "aws.amazon.com"

        encoded_url = quote(template_url, safe=":/?#[]@!$&'()*+,;=")
        launch_url = (
            f"https://{region}.console.{domain}/cloudformation/home?"
            f"region={region}#/stacks/create/review?"
            f"templateURL={encoded_url}&stackName={stack_name}"
        )

        print("\n📦 Template URL (for updating existing stack):")
        print(f"  {template_url}")
        print("\n🚀 1-Click Launch (creates new stack):")
        print(f"  {launch_url}")

        if headless_template_url:
            encoded_headless = quote(headless_template_url, safe=":/?#[]@!$&'()*+,;=")
            headless_launch_url = (
                f"https://{region}.console.{domain}/cloudformation/home?"
                f"region={region}#/stacks/create/review?"
                f"templateURL={encoded_headless}&stackName={stack_name}-Headless"
            )
            print("\n🔧 Headless Template URL:")
            print(f"  {headless_template_url}")
            print("\n🚀 Headless 1-Click Launch:")
            print(f"  {headless_launch_url}")

        if terraform_module_url:
            print("\n🧱 Terraform module source:")
            print(f"  {terraform_module_url}")
            if terraform_pointer_url:
                print("  Latest pointer:")
                print(f"  {terraform_pointer_url}")
        for variant, info in sorted((terraform_variant_modules or {}).items()):
            print(f"\n🧱 Terraform {variant} module source:")
            print(f"  {info.get('moduleUrl')}")
            if info.get("pointerUrl"):
                print("  Latest pointer:")
                print(f"  {info['pointerUrl']}")

        if govcloud_template_url:
            encoded_gc = quote(govcloud_template_url, safe=":/?#[]@!$&'()*+,;=")
            gc_launch_url = (
                f"https://{region}.console.{domain}/cloudformation/home?"
                f"region={region}#/stacks/create/review?"
                f"templateURL={encoded_gc}&stackName={stack_name}"
            )
            print("\n🏛️  GovCloud Template URL (CloudFront-free, API Gateway hosting):")
            print(f"  {govcloud_template_url}")
            print("\n🚀 GovCloud 1-Click Launch:")
            print(f"  {gc_launch_url}")
