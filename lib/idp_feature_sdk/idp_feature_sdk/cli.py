# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""`idp-feature-cli` — command-line entry point for the feature publisher."""

from __future__ import annotations

import json
import sys
from importlib.resources import files
from pathlib import Path
from typing import Any, NoReturn, Optional

import click
from rich.console import Console

from . import host_values
from . import stack_parameters as sp
from .manifest import ManifestError, load_manifest
from .parameters import parse_parameters
from .publisher import FeaturePublisher
from .s3_owner import (
    DEFAULT_ARTIFACTS_BUCKET_PREFIX,
    BucketNotOwnedError,
    bind_expected_bucket_owner,
    confirm_bucket_owner,
    default_bucket_owner,
)
from .scaffold import ScaffoldError, ScaffoldOptions, scaffold_feature
from .seller_service import (
    DEFAULT_MARKETPLACE_REGION,
    SellerServiceError,
    build_activation_pointer,
    build_sam_deploy_command,
    build_trust_bundle,
    fetch_activations,
    fetch_signing_public_key,
    find_seller_service_dir,
    parse_product_registry,
    preflight,
    publish_activation_pointer,
    read_service_version,
    resolve_stack_output,
    run_command,
    utc_now_iso,
    verify_deployed_registry,
)

console = Console()


def _resolve_bucket(
    bucket_basename: Optional[str],
    region: str,
    *,
    make_public: bool = False,
) -> str:
    """Resolve a `--bucket-basename` to a full S3 bucket name.

    Mirrors `idp-cli`'s bucket semantics so the two CLIs behave identically:

      * An explicit basename has the region appended — ``my-artifacts`` in
        ``us-east-1`` becomes ``my-artifacts-us-east-1`` — and is used as-is.
      * When omitted, the per-account artifacts bucket
        ``idp-accelerator-artifacts-<account>-<region>`` is auto-generated and
        created if missing (via :func:`ensure_artifacts_bucket`).

    Exits the process with a helpful message if bucket creation fails.
    """
    if bucket_basename:
        return f"{bucket_basename}-{region}"
    from .pack import ensure_artifacts_bucket

    try:
        return ensure_artifacts_bucket(
            region=region, console=console, make_public=make_public
        )
    except RuntimeError as exc:
        console.print(f"[red]✗ {exc}[/red]")
        sys.exit(1)


#: The image build's mirror flags, as ``idp-cli publish`` spells them, mapped to
#: their setting in ``idp_sdk/_core/images/settings.py`` (whose
#: ``ENVIRONMENT_DEFAULTS`` lists the environment variable each defaults from).
#: Declared here rather than imported, so that the commands that build no image
#: load without ``idp_sdk``; ``scripts/tests/test_feature_cli_image_flags.py`` holds the two
#: lists equal.
IMAGE_MIRROR_FLAGS = {
    "--python-index-url": "python_index_url",
    "--python-extra-index-url": "python_extra_index_url",
    "--npm-registry": "npm_registry",
    "--node-mirror": "node_mirror",
    "--maven-mirror-url": "maven_mirror_url",
    "--lambda-python-base-image": "lambda_python_base_image",
    "--lambda-java-base-image": "lambda_java_base_image",
    "--maven-image": "maven_image",
    "--lambda-adapter-image": "lambda_adapter_image",
    "--buildkit-image": "buildkit_image",
    "--registry-mirror": "registry_mirrors",
}
#: The settings a flag may give more than once, as ``idp-cli publish`` allows.
REPEATABLE_IMAGE_SETTINGS = ("python_extra_index_url", "registry_mirrors")


def _feature_parameters(requested: dict, flags: dict, declared: dict) -> dict:
    """``stack_parameters.feature_parameters``, or an exit with the reason."""
    try:
        return sp.feature_parameters(requested, flags, declared)
    except sp.ParameterError as exc:
        console.print(f"[red]✗ {exc}[/red]")
        sys.exit(1)


def image_build_options(command):
    """Add the image build's flags to ``command``, passed on as ``image_request``.

    The flags are ``idp-cli publish``'s: ``--remote-arm64-builder`` and the mirror
    flags. Each defaults from its environment variable when it is not given, and
    ``IDP_SKIP_DOCKERFILE_IMAGES`` is read from the environment only, as it is
    there. ``image_request`` is the dict ``FeaturePublisher.publish`` takes, which
    it hands to ``IDPClient().publish.extension_images``.
    """
    import functools

    @functools.wraps(command)
    def wrapper(*args, **kwargs):
        flags = {}
        for flag, setting in IMAGE_MIRROR_FLAGS.items():
            value = kwargs.pop(f"image_{setting}")
            if setting in REPEATABLE_IMAGE_SETTINGS:
                if value:
                    flags[setting] = list(value)
            elif value:
                flags[setting] = value
        platform_checkout = kwargs.pop("platform_checkout")
        extension_root = kwargs.pop("extension_root")
        kwargs["image_request"] = {
            "mirror_flags": flags,
            "remote_arm64_builder": kwargs.pop("remote_arm64_builder"),
            "third_party_sources": kwargs.pop("third_party_sources"),
            "platform_checkout": (
                str(platform_checkout) if platform_checkout is not None else None
            ),
            "extension_root": (
                str(extension_root) if extension_root is not None else None
            ),
        }
        return command(*args, **kwargs)

    for flag, setting in reversed(list(IMAGE_MIRROR_FLAGS.items())):
        repeatable = setting in REPEATABLE_IMAGE_SETTINGS
        wrapper = click.option(
            flag,
            f"image_{setting}",
            default=None,
            multiple=repeatable,
            help=(
                "Image build mirror setting, as in `idp-cli publish`"
                + (" (repeatable)" if repeatable else "")
                + "; defaults from its environment variable "
                "(docs/dependency-mirroring.md)."
            ),
        )(wrapper)
    wrapper = click.option(
        "--third-party-sources/--no-third-party-sources",
        "third_party_sources",
        default=True,
        help="Check the extension's images against the platform checkout's "
        "third-party-sources.json and publish the source of their third-party "
        "components under <base>/<version>/sources/ (default: on; "
        "--no-third-party-sources is for developer publishes). Matches `idp-cli publish`.",
    )(wrapper)
    wrapper = click.option(
        "--extension-root",
        "extension_root",
        type=click.Path(file_okay=False, path_type=Path),
        default=None,
        help="For a project outside the checkout: the directory ${IDP_EXTENSION_ROOT} names in its template, requirements and image.json, for what the repository's extensions share (a package under lib/, a data file). Default: IDP_EXTENSION_ROOT, then the top level of the git repository the project is in.",
    )(wrapper)
    wrapper = click.option(
        "--platform-checkout",
        "platform_checkout",
        type=click.Path(file_okay=False, path_type=Path),
        default=None,
        help="The IDP accelerator checkout to build the extension's container "
        "images with (image inventory, pinned base images, first-party packages, "
        "image bootstrap). Default: IDP_PLATFORM_CHECKOUT, then the nearest "
        "checkout above the project. A project outside the checkout names its "
        "image sources relative to the project directory; see 'Out-of-tree "
        "extensions' in docs/feature-platform-developer-guide.md.",
    )(wrapper)
    return click.option(
        "--remote-arm64-builder",
        type=click.Choice(["auto", "always", "never"], case_sensitive=False),
        default=None,
        help="Where an image whose build steps need native arm64 (a dockerfile-"
        "recipe image) is built when this host cannot run them: auto (AWS CodeBuild "
        "in this account), always, or never (refuse). Default: "
        "IDP_REMOTE_ARM64_BUILDER, then auto. Matches `idp-cli publish`.",
    )(wrapper)


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(package_name="idp-feature-sdk")
def main() -> None:
    """Publish IDP Accelerator feature packages to a Marketplace-style S3 bucket."""


@main.command()
@click.argument(
    "project_dir", type=click.Path(exists=True, file_okay=False, path_type=Path)
)
def validate(project_dir: Path) -> None:
    """Validate <PROJECT_DIR>/feature.yaml against the schema and linked files."""
    try:
        manifest = load_manifest(project_dir)
    except ManifestError as exc:
        console.print(f"[red]✗ {exc}[/red]")
        sys.exit(1)
    console.print(
        f"[green]✓[/green] [bold]{manifest.featureId}[/bold] v{manifest.version} — "
        f"{manifest.displayName}"
    )
    if manifest.marketplace.productCode:
        console.print(f"  Marketplace productCode: {manifest.marketplace.productCode}")
    if manifest.capabilities:
        console.print(f"  capabilities: {', '.join(manifest.capabilities)}")
    template_path = project_dir / manifest.template.path
    if template_path.is_file():
        document = host_values.load_template(template_path)
        problems = host_values.template_problems(document)
        if problems:
            console.print(
                f"[red]✗ {manifest.template.path} and the host-value contract:"
            )
            for problem in problems:
                console.print(f"[red]  - {problem}[/red]")
            sys.exit(1)
        read = sorted(host_values.host_values_read(document))
        if read:
            console.print(f"  host values: {', '.join(read)}")


@main.command()
@click.argument(
    "project_dir", type=click.Path(exists=True, file_okay=False, path_type=Path)
)
def build(project_dir: Path) -> None:
    """Build the UI bundle and run static validation. No uploads."""
    try:
        publisher = FeaturePublisher(project_dir, console=console)
        publisher.build()
    except (ManifestError, RuntimeError, ValueError) as exc:
        console.print(f"[red]✗ {exc}[/red]")
        sys.exit(1)


@main.command()
@click.argument(
    "project_dir", type=click.Path(exists=True, file_okay=False, path_type=Path)
)
@click.option(
    "--bucket-basename",
    default=None,
    help="S3 bucket basename for artifacts — region is appended automatically "
    "(auto-generated as idp-accelerator-artifacts-<account>-<region> if not "
    "provided). Matches `idp-cli publish`.",
)
@click.option("--region", default="us-east-1", show_default=True)
@click.option(
    "--prefix",
    "s3_prefix",
    default="",
    help="Optional S3 key prefix under the bucket. Default (empty) yields the "
    "bare `extensions/<id>/...` layout that the catalog's `templateKey` "
    "expects; a non-empty prefix becomes `<prefix>/extensions/<id>/...`.",
)
@click.option(
    "--public",
    "make_public",
    is_flag=True,
    default=False,
    help="Make this extension's artifacts readable without credentials, through a "
    "bucket-policy statement scoped to its [<prefix>/]extensions/<featureId>/ "
    "prefix (no object ACLs). Required for Launch Stack URLs and AWS Marketplace "
    "listings. A bucket this command creates is set up for it; an existing "
    "--bucket-basename bucket whose Block Public Access blocks public policies "
    "is refused before anything is uploaded, and is never changed. The grant "
    "stays until its IdpPublicRead<hash> statement is removed from the bucket "
    "policy: a later publish without --public does not withdraw it.",
)
@click.option(
    "--register-with-simulator",
    default=None,
    help="Also POST a CreateProduct call to the marketplace-simulator at this URL, "
    "so the feature flows through GetEntitlements locally. e.g. http://127.0.0.1:8080",
)
@click.option(
    "--simulator-product-code",
    default=None,
    help="productCode to register with the simulator. Defaults to 'prod-<featureId>'.",
)
@click.option(
    "--terraform",
    "publish_terraform",
    is_flag=True,
    default=False,
    help="Also publish the extension as a Terraform module, beside the template: "
    "<extension base>/<version>/terraform/<featureId>-terraform-<version>.zip, its "
    ".sha256, and <extension base>/terraform/latest.json. An extension the "
    "translator cannot express is refused, naming the resource, before anything "
    "is built or uploaded. See 'Terraform hosts' in "
    "docs/feature-platform-developer-guide.md.",
)
@click.option(
    "--third-party-notice",
    "third_party_notice",
    type=click.Choice(["on", "off"]),
    default=None,
    help="Generate the extension's third-party notice (THIRD-PARTY-LICENSES.txt and "
    "third-party-inventory.json) from its images and UI and upload it to "
    "<extension base>/<version>/. Default: IDP_THIRD_PARTY_NOTICE, then on; the "
    "same setting as idp-cli publish.",
)
@image_build_options
def publish(
    project_dir: Path,
    bucket_basename: Optional[str],
    region: str,
    s3_prefix: str,
    make_public: bool,
    register_with_simulator: Optional[str],
    simulator_product_code: Optional[str],
    publish_terraform: bool,
    third_party_notice: Optional[str],
    image_request: dict,
) -> None:
    """Validate → build → upload → update latest.json. Prints a Launch Stack URL on success.

    When the template's functions are container images, publish also builds them
    (arm64, with the accelerator's image engine), uploads them as an OCI layout to
    <extension base>/<version>/images/, and stamps their digests and the image
    bootstrap into the template, with a checkout of the accelerator: the one the
    project is inside, or the one --platform-checkout / IDP_PLATFORM_CHECKOUT
    names for a project outside any checkout.
    """
    feature_bucket = _resolve_bucket(bucket_basename, region, make_public=make_public)
    try:
        publisher = FeaturePublisher(project_dir, console=console)
        result = publisher.publish(
            feature_bucket=feature_bucket,
            region=region,
            s3_prefix=s3_prefix,
            make_public=make_public,
            register_with_simulator=register_with_simulator,
            simulator_product_code=simulator_product_code,
            image_request=image_request,
            terraform=publish_terraform,
            third_party_notice=third_party_notice,
        )
    except (ManifestError, RuntimeError, ValueError) as exc:
        console.print(f"[red]✗ {exc}[/red]")
        sys.exit(1)

    console.print()
    console.rule("[bold]Published[/bold]")
    console.print(f"  featureId:      {result.feature_id}")
    console.print(f"  version:        {result.version}")
    console.print(f"  template:       {result.template_url}")
    console.print(f"  ui bundle:      {result.bundle_url}")
    console.print(f"  manifest:       {result.manifest_url}")
    console.print(f"  latest.json:    {result.latest_json_url}")
    if result.terraform is not None:
        console.print(f"  terraform:      {result.terraform['moduleUrl']}")
        console.print(f"  module sha256:  {result.terraform['sha256']}")
        console.print(f"  module pointer: {result.terraform['pointerUrl']}")
    console.print()
    console.print("[bold]🚀 Launch Stack URL (placeholder MAINSTACKNAME):[/bold]")
    console.print(f"  {result.launch_url}")
    console.print()
    console.print(
        "[dim]In production this URL is generated by the main stack's "
        "getFeatureLaunchUrl resolver, which substitutes the real MainStackName and "
        "gates on the caller's Admin role.[/dim]"
    )


@main.command("publish-pack")
@click.argument(
    "project_dir", type=click.Path(exists=True, file_okay=False, path_type=Path)
)
@click.option(
    "--bucket-basename",
    default=None,
    help="S3 bucket basename for the pack's published artifacts — region is "
    "appended automatically (auto-generated as "
    "idp-accelerator-artifacts-<account>-<region> and created if not "
    "provided). Matches `idp-cli` / `publish`. Private by default; pass "
    "--public to grant public read on the pack's "
    "[<prefix>/]extensions/<featureId>/ prefix (and `host/*` on the default "
    "artifacts bucket) for CROSS-ACCOUNT deploys. Without --public the bucket "
    "is left untouched.",
)
@click.option(
    "--prefix",
    "artifacts_prefix",
    default="",
    help="Optional S3 key prefix under the artifacts bucket. Default (empty) "
    "yields the bare `extensions/<id>/...` layout — the SAME layout `publish` "
    "produces; a non-empty prefix becomes `<prefix>/extensions/<id>/...`.",
)
@click.option(
    "--host-template-url",
    required=True,
    help="Public HTTPS URL of the IDP accelerator main template (idp-main.yaml). "
    "Produced by `idp-cli publish`. Baked into the wrapper as a parameter "
    "default so deploy-pack doesn't need to specify it.",
)
@click.option("--region", default="us-east-1", show_default=True)
@click.option(
    "--public",
    "make_public",
    is_flag=True,
    default=False,
    help="Make the pack's artifacts, wrapper included, readable without "
    "credentials, through a bucket-policy statement scoped to its "
    "[<prefix>/]extensions/<featureId>/ prefix (no object ACLs); on the default "
    "artifacts bucket also `host/*`. ONLY needed for CROSS-ACCOUNT / "
    "Quick-Create pack deploys, where the deploying account fetches the wrapper "
    "template via anonymous HTTPS. Default: private (same-account). An existing "
    "--bucket-basename bucket's Block Public Access is never changed; one that "
    "blocks public policies is refused.",
)
@image_build_options
def publish_pack_cmd(
    project_dir: Path,
    bucket_basename: Optional[str],
    artifacts_prefix: str,
    host_template_url: str,
    region: str,
    make_public: bool,
    image_request: dict,
) -> None:
    """Publish a vertical-product pack as a single-template wrapper.

    Builds the feature, uploads all artifacts (template, ui-bundle,
    config preset, manifest, SAM Lambda zips), then bakes the artifact
    URLs into the pack's deploy.yaml as parameter defaults and uploads
    the result. Prints a Quick-Create URL and an `idp-feature-cli
    deploy-pack` command for one-click deploy.

    Private by default (secure, same-account). Pass --public to grant
    anonymous read for cross-account / Quick-Create deploys — mirrors the
    `publish` and `deploy-pack` commands.
    """
    from .pack import PackPublisher

    artifacts_bucket = _resolve_bucket(bucket_basename, region, make_public=make_public)
    try:
        publisher = PackPublisher(project_dir, console=console)
        result = publisher.publish(
            artifacts_bucket=artifacts_bucket,
            artifacts_prefix=artifacts_prefix,
            host_template_url=host_template_url,
            region=region,
            make_public=make_public,
            image_request=image_request,
        )
    except (ManifestError, RuntimeError, ValueError, FileNotFoundError) as exc:
        console.print(f"[red]✗ {exc}[/red]")
        sys.exit(1)

    console.print()
    console.rule(f"[bold]Published pack:[/bold] {result.feature_id} v{result.version}")
    console.print(
        f"  artifacts:        s3://{result.artifact_bucket}/{result.artifact_prefix}/"
    )
    console.print(f"  feature template: {result.feature_template_url}")
    console.print(f"  host template:    {result.host_template_url}")
    console.print(f"  wrapper template: {result.wrapper_template_url}")
    console.print()
    console.print("[bold]🚀 Quick-Create URL (one-click console deploy):[/bold]")
    console.print(f"  {result.quick_create_url}")
    console.print()
    console.print("[bold]Or deploy via CLI:[/bold]")
    console.print(f"  {result.deploy_command}")


@main.command("deploy-pack")
@click.option(
    "--wrapper-url",
    default=None,
    help="Public HTTPS URL of the published wrapper template "
    "(printed by `idp-feature-cli publish-pack`). Use this to deploy a "
    "pack that has already been published. Mutually exclusive with "
    "--from-code.",
)
@click.option(
    "--from-code",
    type=click.Path(exists=True, file_okay=False, dir_okay=True, path_type=Path),
    default=None,
    help="Path to a local pack project directory (containing feature.yaml). "
    "When set, the CLI publishes from this code first, then deploys the "
    "resulting wrapper. Mirrors `idp-cli deploy --from-code`. Mutually "
    "exclusive with --wrapper-url.",
)
@click.option(
    "--build",
    "build_target",
    type=click.Choice(["feature", "accelerator", "all"]),
    default="feature",
    show_default=True,
    help="What to build before deploy when --from-code is set. "
    "'feature' (default): publish only the pack, assuming the host "
    "accelerator template is already public-readable at "
    "--host-template-url. "
    "'accelerator': publish the IDP host accelerator from the same "
    "source dir; --host-template-url is auto-derived. "
    "'all': publish accelerator AND pack. "
    "Ignored when --wrapper-url is used.",
)
@click.option(
    "--bucket-basename",
    default=None,
    help="(Optional, used with --from-code) S3 bucket basename for published "
    "artifacts — region is appended automatically (matches `idp-cli deploy`). "
    "Auto-generated as `idp-accelerator-artifacts-<account-id>-<region>` and "
    "auto-created if not provided. With --build accelerator|all, host artifacts "
    "go under <bucket>/host/, pack feature artifacts under "
    "<bucket>/[<prefix>/]extensions/<id>/.",
)
@click.option(
    "--prefix",
    "artifacts_prefix",
    default="",
    help="Optional S3 key prefix under the artifacts bucket for the pack's "
    "artifacts. Default (empty) yields the bare `extensions/<id>/...` layout — "
    "the SAME layout `publish`/`deploy` use.",
)
@click.option(
    "--host-artifacts-prefix",
    default="host",
    show_default=True,
    help="Key prefix under the artifacts bucket for the host accelerator. "
    "Only used with --build accelerator|all.",
)
@click.option(
    "--host-template-url",
    default=None,
    help="HTTPS URL of the published host accelerator main template "
    "(idp-main.yaml). Required with --from-code --build feature; ignored "
    "with --build accelerator|all (URL is derived from the publish output).",
)
@click.option(
    "--source-dir",
    type=click.Path(exists=True, file_okay=False, dir_okay=True, path_type=Path),
    default=None,
    help="Source directory for the IDP host accelerator (the repo root "
    "with publish.py + Makefile + template.yaml). Auto-discovered "
    "by walking upward from --from-code; pass explicitly if your "
    "checkout is structured differently.",
)
@click.option(
    "--stack-name",
    required=True,
    help="Name for the wrapper CloudFormation stack.",
)
@click.option(
    "--admin-email",
    required=True,
    help="Email of the initial Admin user for the IDP host stack.",
)
@click.option(
    "--region",
    default="us-east-1",
    show_default=True,
    help="AWS region to deploy into. Must match the wrapper's region.",
)
@click.option(
    "--parameters",
    "extra_params",
    default=None,
    help="Extra wrapper parameters as key=value,key2=value2 (matches "
    "`idp-cli deploy`). Used to override values baked at publish time. A key "
    "the wrapper does not declare is refused, naming the ones it takes; on an "
    "update, every parameter not given keeps its value. With --terraform they go "
    "to the host module.",
)
@click.option(
    "--wait",
    is_flag=True,
    default=False,
    help="Wait for the wrapper stack to reach a terminal CloudFormation state "
    "before returning (matches `idp-cli deploy --wait`). Default: return "
    "immediately after submitting the create.",
)
@click.option(
    "--public",
    "make_public",
    is_flag=True,
    default=False,
    help="Make the published artifacts readable without credentials: the "
    "pack's [<prefix>/]extensions/<featureId>/ prefix and, with --build "
    "accelerator|all, the --host-artifacts-prefix, through bucket-policy "
    "statements (no object ACLs). ONLY needed to share published artifacts for CROSS-ACCOUNT pack "
    "deploys. Default: private (same-account). An existing --bucket-basename "
    "bucket's Block Public Access is never changed; one that blocks public "
    "policies is refused.",
)
@click.option(
    "--terraform",
    "use_terraform",
    is_flag=True,
    default=False,
    help="Deploy the pack as two Terraform root configurations instead of the "
    "wrapper stack: the host module (idp-cli deploy --terraform, with its label "
    "stack off and the feature platform on) in <terraform-dir>/host, then the "
    "pack's extension module in <terraform-dir>/extension. No CloudFormation "
    "call is made. The wrapper template is not used, so wrapper-only parameters "
    "do not apply; --parameters go to the host module.",
)
@click.option(
    "--host-module-url",
    default=None,
    help="With --terraform: the host's module zip. Default: the module the "
    "pointer beside --host-template-url names "
    "(<prefix>/terraform/idp-terraform-latest.json).",
)
@click.option(
    "--terraform-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="With --terraform: where the two root configurations go. Default: "
    "./idp-feature-terraform/<stack-name>.",
)
@click.option(
    "--terraform-bin",
    default="terraform",
    show_default=True,
    help="With --terraform: the terraform or tofu binary.",
)
@image_build_options
def deploy_pack_cmd(
    wrapper_url: Optional[str],
    from_code: Optional[Path],
    build_target: str,
    bucket_basename: Optional[str],
    artifacts_prefix: str,
    host_artifacts_prefix: str,
    host_template_url: Optional[str],
    source_dir: Optional[Path],
    stack_name: str,
    admin_email: str,
    region: str,
    extra_params: Optional[str],
    wait: bool,
    make_public: bool,
    use_terraform: bool,
    host_module_url: Optional[str],
    terraform_dir: Optional[Path],
    terraform_bin: str,
    image_request: dict,
) -> None:
    """Deploy a vertical-product pack to a fresh CloudFormation stack.

    Two modes:

    \b
    1. Deploy a previously-published pack (default):

        idp-feature-cli deploy-pack \\
            --wrapper-url <url-from-publish-pack> \\
            --stack-name <name> \\
            --admin-email <email>

    \b
    2. Publish-then-deploy from local source:

        idp-feature-cli deploy-pack \\
            --from-code subscription-features/feature-platform/claims-pack \\
            --bucket-basename <public-bucket> \\
            --host-template-url <existing-host-url> \\
            --stack-name <name> \\
            --admin-email <email>

    Use `--build accelerator` or `--build all` to also republish the IDP
    host accelerator from --source-dir before publishing the pack
    (--host-template-url is then derived from the publish output).
    """
    from .pack import PackPublisher, deploy_pack, publish_host_accelerator

    # Mutex: --wrapper-url and --from-code are exclusive.
    if wrapper_url and from_code:
        console.print(
            "[red]✗ --wrapper-url and --from-code are mutually exclusive. "
            "Use --wrapper-url to deploy a published pack, or --from-code "
            "to publish-then-deploy from local source.[/red]"
        )
        sys.exit(1)
    if not wrapper_url and not from_code:
        console.print(
            "[red]✗ Pass either --wrapper-url (deploy a published pack) "
            "or --from-code (publish-then-deploy from local source).[/red]"
        )
        sys.exit(1)

    # Anything the parser could not read is printed rather than dropped: a
    # wrapper parameter that never reached CloudFormation is indistinguishable
    # afterwards from one submitted at its publish-time default. See
    # idp_feature_sdk/parameters.py for the grammar.
    extras = parse_parameters(
        extra_params,
        on_warning=lambda message: console.print(f"[yellow]⚠ {message}[/yellow]"),
    )

    if use_terraform:
        _deploy_pack_terraform(
            wrapper_url=wrapper_url,
            from_code=from_code,
            build_target=build_target,
            bucket_basename=bucket_basename,
            artifacts_prefix=artifacts_prefix,
            host_template_url=host_template_url,
            host_module_url=host_module_url,
            stack_name=stack_name,
            admin_email=admin_email,
            region=region,
            # The host module refuses a name it does not declare (map_parameters).
            host_parameters=extras,
            make_public=make_public,
            terraform_dir=terraform_dir,
            terraform_bin=terraform_bin,
            image_request=image_request,
        )
        return
    if host_module_url or terraform_dir:
        console.print(
            "[red]✗ --host-module-url and --terraform-dir need --terraform.[/red]"
        )
        sys.exit(1)

    # ----- --from-code branch: publish first, derive wrapper_url -----
    if from_code:
        # Resolve the artifacts bucket the same way `idp-cli deploy --from-code`
        # does: an explicit basename gets the region appended; when omitted, the
        # per-account bucket is auto-generated and created if missing. A single
        # bucket can host both host-only deploys and pack deploys.
        artifacts_bucket = _resolve_bucket(
            bucket_basename, region, make_public=make_public
        )

        # Resolve source-dir for the host accelerator publish (when needed).
        if build_target in ("accelerator", "all"):
            if source_dir is None:
                # Walk upward from from_code to find the IDP host repo root.
                # Pack directories often have their own thin `publish.py`
                # wrapper, so a `publish.py` alone isn't enough — look for
                # `Makefile` AND `publish.py` AND `template.yaml` together,
                # the unique signature of the host accelerator repo root.
                p = from_code.resolve()
                while p != p.parent:
                    if (
                        (p / "publish.py").is_file()
                        and (p / "Makefile").is_file()
                        and (p / "template.yaml").is_file()
                    ):
                        source_dir = p
                        break
                    p = p.parent
                if source_dir is None:
                    console.print(
                        "[red]✗ --build accelerator|all needs --source-dir "
                        "(or the IDP repo root reachable upward from "
                        "--from-code; we look for publish.py + Makefile + "
                        "template.yaml together).[/red]"
                    )
                    sys.exit(1)
            console.rule("[bold]Publishing IDP host accelerator…[/bold]")
            try:
                host_template_url = publish_host_accelerator(
                    source_dir=source_dir,
                    artifacts_bucket=artifacts_bucket,
                    artifacts_prefix=host_artifacts_prefix,
                    region=region,
                    console=console,
                    make_public=make_public,
                    third_party_sources=(image_request or {}).get(
                        "third_party_sources"
                    ),
                )
            except (RuntimeError, ValueError) as exc:
                console.print(f"[red]✗ Host accelerator publish failed: {exc}[/red]")
                sys.exit(1)
        elif not host_template_url:
            console.print(
                "[red]✗ --from-code --build feature requires "
                "--host-template-url (or use --build accelerator|all to "
                "republish the host).[/red]"
            )
            sys.exit(1)

        if build_target in ("feature", "all"):
            console.rule("[bold]Publishing pack…[/bold]")
            try:
                publisher = PackPublisher(from_code, console=console)
                result = publisher.publish(
                    artifacts_bucket=artifacts_bucket,
                    artifacts_prefix=artifacts_prefix,
                    host_template_url=host_template_url,
                    region=region,
                    make_public=make_public,
                    image_request=image_request,
                )
                wrapper_url = result.wrapper_template_url
            except (ManifestError, RuntimeError, ValueError, FileNotFoundError) as exc:
                console.print(f"[red]✗ Pack publish failed: {exc}[/red]")
                sys.exit(1)
        else:
            # --build accelerator: pack wasn't republished. We still need a
            # wrapper URL — assume the pack is already published at the same
            # bucket/prefix using the *new* host URL. The simplest contract
            # is to refuse: if you're republishing the host, you almost
            # certainly want to also republish the pack against the new
            # host URL.
            console.print(
                "[red]✗ --build accelerator without --build all/feature "
                "leaves the pack pointing at the old host. Use --build all.[/red]"
            )
            sys.exit(1)

    # ----- Deploy -----
    assert wrapper_url is not None  # mutex check guaranteed this above
    console.rule("[bold]Deploying pack…[/bold]")
    try:
        arn = deploy_pack(
            wrapper_url=wrapper_url,
            stack_name=stack_name,
            admin_email=admin_email,
            region=region,
            extra_parameters=extras,
            wait=wait,
            console=console,
        )
    except RuntimeError as exc:
        console.print(f"[red]✗ {exc}[/red]")
        sys.exit(1)

    console.print()
    console.print(f"[green]✓[/green] Stack ARN: {arn}")


def terraform_deploy_options(command):
    """The --terraform options of ``deploy`` and ``deploy-pack``."""
    options = [
        click.option(
            "--terraform",
            "use_terraform",
            is_flag=True,
            default=False,
            help="Install the extension as a Terraform module instead of a "
            "CloudFormation stack, into its own root configuration and state. The "
            "host is found by its /idp/<host>/ContractVersion parameter and nothing "
            "calls CloudFormation. See 'Terraform hosts' in "
            "docs/feature-platform-developer-guide.md.",
        ),
        click.option(
            "--module-url",
            default=None,
            help="With --terraform and --template-url: the module zip to deploy, in "
            "place of the one <extension base>/terraform/latest.json names.",
        ),
        click.option(
            "--terraform-dir",
            type=click.Path(file_okay=False, path_type=Path),
            default=None,
            help="The extension's root configuration directory. Default: "
            "./idp-feature-terraform/<feature stack name>.",
        ),
        click.option(
            "--terraform-state",
            default=None,
            help="Where the extension's state is kept: local (default, "
            "terraform.tfstate in --terraform-dir), s3://<bucket>/<key>, a "
            "bucket you own, or runner: where the host's extension Terraform "
            "runner keeps it, so the web UI's Run in this account and this "
            "command can each update or uninstall what the other installed (a "
            "state already in --terraform-dir is moved there). Kept apart from "
            "the host's state in every case.",
        ),
        click.option(
            "--terraform-lock-table",
            default=None,
            help="With an S3 --terraform-state: a DynamoDB table to lock it with.",
        ),
        click.option(
            "--terraform-use-lockfile",
            is_flag=True,
            default=False,
            help="With an S3 --terraform-state: lock it with S3-native locking "
            "(use_lockfile, Terraform or OpenTofu 1.10 or later), with no table.",
        ),
        click.option(
            "--terraform-bin",
            default="terraform",
            show_default=True,
            help="The terraform or tofu binary.",
        ),
        click.option(
            "--terraform-allow-replace-stateful",
            is_flag=True,
            default=False,
            help="Apply a plan that deletes or replaces a resource holding data, "
            "which is refused by default.",
        ),
        click.option(
            "--destroy",
            is_flag=True,
            default=False,
            help="With --terraform: uninstall the extension (terraform destroy in "
            "its root configuration), which unregisters it from the host.",
        ),
    ]
    for option in reversed(options):
        command = option(command)
    return command


@main.command("deploy")
@click.option(
    "--from-code",
    type=click.Path(exists=True, file_okay=False, dir_okay=True, path_type=Path),
    default=None,
    help="Path to a local feature project directory (containing feature.yaml). "
    "When set, the CLI publishes from this code first (version-free layout, "
    "tokens baked) then deploys the resulting template. Mirrors "
    "`idp-cli deploy --from-code`. Mutually exclusive with --template-url.",
)
@click.option(
    "--template-url",
    default=None,
    help="HTTPS URL of an ALREADY-published, version-free feature template "
    "(`.../extensions/<id>/template.yaml`, printed by `publish`). Use this to "
    "deploy a feature without rebuilding/republishing it. Mutually exclusive "
    "with --from-code.",
)
@click.option(
    "--host-stack-name",
    required=True,
    help="Name of the running IDP main (host) stack to install this feature "
    "into. The feature stack reads its values, from Parameter Store on a host of "
    "0.7.0 or later and from its exports on an earlier one.",
)
@click.option(
    "--region",
    default=None,
    help="AWS region of the host stack (and where the feature stack is "
    "created). Defaults to the AWS session region "
    "(AWS_REGION / AWS_DEFAULT_REGION / profile), matching `idp-cli deploy`.",
)
@click.option(
    "--bucket-basename",
    default=None,
    help="S3 bucket the feature artifacts live in (and that the feature stack "
    "reads from). With --from-code, this is a basename — region is appended "
    "automatically (matches `idp-cli deploy`) — and defaults to the per-account "
    "artifacts bucket `idp-accelerator-artifacts-<account>-<region>`, auto-created "
    "if not provided. With --template-url, an explicit value is the literal "
    "bucket name (used as-is); otherwise the bucket is parsed from the URL host.",
)
@click.option(
    "--prefix",
    "s3_prefix",
    default="idp-cli",
    show_default=True,
    help="Key prefix under the feature bucket (used with --from-code). Final "
    "layout: <bucket>/<prefix>/extensions/<feature-id>/.",
)
@click.option(
    "--stack-name",
    default=None,
    help="Override the feature stack name. Defaults to "
    "`<host-stack-name>-feature-<feature-id>` — the SAME name a console install "
    "creates, so a CLI deploy UPDATES that stack rather than making a duplicate.",
)
@click.option(
    "--feature-display-name",
    default=None,
    help="Override the FeatureDisplayName parameter (defaults to the template's).",
)
@click.option("--log-level", default=None, help="Override the LogLevel parameter.")
@click.option(
    "--permissions-boundary-arn",
    default=None,
    help="Override the PermissionsBoundaryArn parameter.",
)
@click.option(
    "--role-arn",
    default=None,
    help="CloudFormation service role the feature stack is created and updated "
    "with (matches `idp-cli deploy --role-arn`). Use the host stack's service "
    "role where the deploying identity cannot create the feature's resources "
    "itself; pass --permissions-boundary-arn too if that role requires one.",
)
@click.option(
    "--public",
    "make_public",
    is_flag=True,
    default=False,
    help="Make the published artifacts readable without credentials, through a "
    "bucket-policy statement scoped to the extension's prefix (used with "
    "--from-code; see `publish`).",
)
@click.option(
    "--wait",
    is_flag=True,
    default=False,
    help="Wait for the feature stack to reach a terminal CloudFormation state "
    "before returning (matches `idp-cli deploy --wait`). Default: return "
    "immediately after submitting the create/update.",
)
@click.option(
    "--parameters",
    "extra_params",
    default=None,
    help="Additional feature template parameters as key=value,key2=value2 "
    "(matches `idp-cli deploy`; with --terraform, module parameters by their "
    "CloudFormation names). A key the template does not declare, or one the "
    "installer sets (MainStackName, FeatureBucket, HostValueSource), is refused. "
    "On an update, every parameter not given keeps its value.",
)
@terraform_deploy_options
@image_build_options
def deploy_cmd(
    from_code: Optional[Path],
    template_url: Optional[str],
    host_stack_name: str,
    region: Optional[str],
    bucket_basename: Optional[str],
    s3_prefix: str,
    stack_name: Optional[str],
    feature_display_name: Optional[str],
    log_level: Optional[str],
    permissions_boundary_arn: Optional[str],
    role_arn: Optional[str],
    make_public: bool,
    wait: bool,
    extra_params: Optional[str],
    use_terraform: bool,
    module_url: Optional[str],
    terraform_dir: Optional[Path],
    terraform_state: Optional[str],
    terraform_lock_table: Optional[str],
    terraform_use_lockfile: bool,
    terraform_bin: str,
    terraform_allow_replace_stateful: bool,
    destroy: bool,
    image_request: dict,
) -> None:
    """Install ONE feature into a running host stack.

    The per-extension analogue of `idp-cli deploy`. Two modes:

    \b
    1. Publish-then-deploy from local source (the fast inner loop):

        idp-feature-cli deploy --from-code ./my-feature \\
            --host-stack-name IDP-FeaturePlatform --region us-west-2

    \b
    2. Deploy an ALREADY-published template (no rebuild):

        idp-feature-cli deploy \\
            --template-url https://<bucket>.s3.<region>.amazonaws.com/extensions/<id>/template.yaml \\
            --host-stack-name IDP-FeaturePlatform

    Either way, the create-or-update targets the same stack a console install
    creates, so re-running it upgrades in place. The RegisterFeature custom
    resource in the template self-registers the feature and copies its UI bundle.

    With --terraform the extension's Terraform module is installed instead, in a
    root configuration of its own, and --destroy uninstalls it; see
    idp_feature_sdk/terraform.py.
    """
    import boto3

    from .pack import _describe_one, create_or_update_stack

    if not use_terraform:
        stray = [
            flag
            for flag, value in (
                ("--module-url", module_url),
                ("--terraform-dir", terraform_dir),
                ("--terraform-state", terraform_state),
                ("--terraform-lock-table", terraform_lock_table),
                ("--terraform-use-lockfile", terraform_use_lockfile),
                (
                    "--terraform-allow-replace-stateful",
                    terraform_allow_replace_stateful,
                ),
                ("--destroy", destroy),
            )
            if value
        ]
        if stray:
            console.print(f"[red]✗ {', '.join(stray)} need --terraform.[/red]")
            sys.exit(1)
    else:
        if role_arn:
            console.print(
                "[red]✗ --role-arn names a CloudFormation service role, which a "
                "Terraform install does not use; run with the credentials that "
                "create the extension's resources.[/red]"
            )
            sys.exit(1)
        if module_url and not template_url:
            console.print("[red]✗ --module-url goes with --template-url.[/red]")
            sys.exit(1)

    # Mutex: exactly one source. Mirrors `deploy-pack` (--wrapper-url/--from-code).
    if from_code and template_url:
        console.print(
            "[red]✗ --from-code and --template-url are mutually exclusive. "
            "Use --from-code to publish-then-deploy from local source, or "
            "--template-url to deploy an already-published template.[/red]"
        )
        sys.exit(1)
    if not from_code and not template_url and not (destroy and terraform_dir):
        console.print(
            "[red]✗ Pass either --from-code (publish-then-deploy from local "
            "source) or --template-url (deploy an already-published template).[/red]"
        )
        sys.exit(1)

    # Resolve region: explicit flag wins, else the AWS session region
    # (AWS_REGION / AWS_DEFAULT_REGION / profile), matching `idp-cli deploy`.
    if not region:
        region = boto3.session.Session().region_name
        if not region:
            console.print(
                "[red]✗ No region. Pass --region or set AWS_REGION / "
                "AWS_DEFAULT_REGION (or configure a profile region).[/red]"
            )
            sys.exit(1)

    # --parameters, parsed as `idp-cli deploy` and `deploy-pack` parse it (the
    # shared idp_feature_sdk/parameters.py), before anything is published or
    # deployed. What it cannot read is printed rather than dropped.
    requested = parse_parameters(
        extra_params,
        on_warning=lambda message: console.print(f"[yellow]⚠ {message}[/yellow]"),
    )
    if requested and destroy:
        console.print("[red]✗ --parameters does not apply to --destroy.[/red]")
        sys.exit(1)

    if use_terraform:
        _deploy_terraform(
            from_code=from_code,
            template_url=template_url,
            module_url=module_url,
            host_stack_name=host_stack_name,
            region=region,
            bucket_basename=bucket_basename,
            s3_prefix=s3_prefix,
            stack_name=stack_name,
            optional={
                "FeatureDisplayName": feature_display_name,
                "LogLevel": log_level,
                "PermissionsBoundaryArn": permissions_boundary_arn,
            },
            requested=requested,
            make_public=make_public,
            terraform_dir=terraform_dir,
            terraform_state=terraform_state,
            terraform_lock_table=terraform_lock_table,
            terraform_use_lockfile=terraform_use_lockfile,
            terraform_bin=terraform_bin,
            allow_replace_stateful=terraform_allow_replace_stateful,
            destroy=destroy,
            image_request=image_request,
        )
        return

    cfn = boto3.client("cloudformation", region_name=region)

    # 1. Validate the host up front, or a missing or misspelt host fails opaquely
    #    in the feature stack. A host of 0.7.0 or later publishes its values in
    #    Parameter Store (/idp/<host>/...), read with ssm:GetParameter alone; a
    #    Terraform host has no CloudFormation stack (or only its label stack), and
    #    one of an earlier release is known by its stack.
    try:
        contract_version = host_values.published_contract_version(
            boto3.client("ssm", region_name=region),
            host_stack_name,
            sts=_identity_client(region),
        )
    except host_values.HostValueSourceError as exc:
        console.print(f"[red]✗ {exc}[/red]")
        sys.exit(1)
    if contract_version is not None and (
        host_values.published_deployment_tool(
            boto3.client("ssm", region_name=region), host_stack_name
        )
        == "terraform"
    ):
        console.print(
            f"[yellow]Note: {host_stack_name} was deployed with Terraform. This "
            "installs the extension as a CloudFormation stack; add --terraform to "
            "install it as a Terraform module, as the host's web UI does.[/yellow]"
        )
    try:
        host = _describe_one(cfn, host_stack_name)
    except Exception as exc:  # botocore ClientError other than not-found
        console.print(f"[red]✗ Could not describe host stack: {exc}[/red]")
        sys.exit(1)
    if host is None and contract_version is None:
        console.print(
            f"[red]✗ Host {host_stack_name!r} not found in {region}: no "
            f"CloudFormation stack of that name and no "
            f"{host_values.contract_version_parameter(host_stack_name)}. Pass an "
            f"existing IDP host via --host-stack-name.[/red]"
        )
        sys.exit(1)

    optional = {
        "FeatureDisplayName": feature_display_name,
        "LogLevel": log_level,
        "PermissionsBoundaryArn": permissions_boundary_arn,
    }

    # 2. Resolve (template_url, feature_bucket, feature_id, version) by mode.
    declared: dict = {}
    if from_code:
        # The local template's parameters, checked against --parameters before
        # anything is published (it declares what the published one does).
        local = from_code / load_manifest(from_code).template.path
        declared = sp.template_parameters(host_values.load_template(local))
        given = _feature_parameters(requested, optional, declared)

        # Resolve the publish target: explicit basename gets the region
        # appended; when omitted, auto-generate + create the per-account
        # bucket (matches `idp-cli deploy --from-code`).
        feature_bucket = _resolve_bucket(
            bucket_basename, region, make_public=make_public
        )

        # Publish the feature (reuse FeaturePublisher — version-free + tokens baked).
        console.rule("[bold]Publishing feature…[/bold]")
        try:
            publisher = FeaturePublisher(from_code, console=console)
            result = publisher.publish(
                feature_bucket=feature_bucket,
                region=region,
                s3_prefix=s3_prefix,
                make_public=make_public,
                image_request=image_request,
            )
        except (ManifestError, RuntimeError, ValueError) as exc:
            console.print(f"[red]✗ Publish failed: {exc}[/red]")
            sys.exit(1)
        template_url = result.template_url
        feature_id = result.feature_id
        version: Optional[str] = result.version

        # Zero-touch subscribe: if the host points at a marketplace simulator and
        # this feature declares a productCode, create + publish the product in the
        # simulator now so the admin can Subscribe immediately after install with
        # no manual seeding. Best-effort (see _seed_simulator_product).
        sim_endpoint = (
            _host_stack_value(host, "FeaturePlatformSimulatorEndpoint")
            if host
            else None
        )
        if sim_endpoint:
            from . import simulator_auth

            _seed_simulator_product(
                simulator_endpoint=sim_endpoint,
                manifest=load_manifest(from_code),
                console=console,
                control_endpoint=simulator_auth.control_endpoint_from_env()
                or _host_stack_value(host, simulator_auth.CONTROL_ENDPOINT_HOST_KEY)
                or _published_control_endpoint(
                    boto3.client("ssm", region_name=region), host_stack_name
                ),
            )
    else:
        # Deploy an already-published template — no publish, no SAM/Docker.
        # The feature stack still resolves its UI bundle / agent zip from the
        # FeatureBucket param + the BAKED FeatureArtifactPrefix, so a bucket is
        # required even though the template URL is explicit. Prefer the explicit
        # flag; else parse the bucket from the URL host (publish emits
        # https://<bucket>.s3.<region>.amazonaws.com/<key>).
        # In this mode --bucket-basename (if given) is the literal bucket name
        # backing the template URL, not a basename to suffix — an explicit value
        # wins, else parse it from the URL host.
        feature_id, url_bucket = _parse_published_template_url(template_url)
        feature_bucket = bucket_basename or url_bucket
        if not feature_bucket:
            console.print(
                "[red]✗ Could not determine the feature bucket from "
                f"{template_url!r}. Pass --bucket-basename explicitly.[/red]"
            )
            sys.exit(1)
        if not feature_id and not stack_name:
            console.print(
                "[red]✗ Could not parse the feature id from "
                f"{template_url!r} (expected .../extensions/<id>/template.yaml). "
                "Pass --stack-name explicitly.[/red]"
            )
            sys.exit(1)
        version = None

    feature_stack = stack_name or f"{host_stack_name}-feature-{feature_id}"

    # 3. Resolve parameters. FeatureArtifactPrefix + FeatureVersion are BAKED
    #    into the template (not params). MainStackName + FeatureBucket are part
    #    of every feature template's contract, so submit them unconditionally.
    #    The template's parameters are always needed, because whether it declares
    #    HostValueSource decides where it reads host values, and they are what
    #    --parameters is checked against: --from-code read them from the local
    #    template above (no AWS call), --template-url asks CloudFormation once.
    if not from_code:
        try:
            validation = cfn.validate_template(TemplateURL=template_url)
        except Exception as exc:
            console.print(f"[red]✗ Failed to validate feature template: {exc}[/red]")
            sys.exit(1)
        declared = sp.validated_parameters(validation)
        given = _feature_parameters(requested, optional, declared)
    expected = set(declared)
    params: list[dict[str, str]] = [
        {"ParameterKey": "MainStackName", "ParameterValue": host_stack_name},
        {"ParameterKey": "FeatureBucket", "ParameterValue": feature_bucket},
    ]
    params += [{"ParameterKey": k, "ParameterValue": v} for k, v in given.items()]

    # Where the extension reads host values: ssm on a host that publishes them
    # (CloudFormation or Terraform alike), exports on a CloudFormation host of an
    # earlier release, and a refusal on a Terraform host that publishes none,
    # which has no exports to fall back to (idp_feature_sdk.host_values).
    try:
        source = host_values.choose_source(
            host=host_stack_name,
            template_accepts_source=host_values.SOURCE_PARAMETER in expected,
            contract_version=contract_version,
            host_stack=host,
        )
    except host_values.HostValueSourceError as exc:
        console.print(f"[red]✗ {exc}[/red]")
        sys.exit(1)
    if source is not None:
        params.append(
            {"ParameterKey": host_values.SOURCE_PARAMETER, "ParameterValue": source}
        )
        console.print(f"  Host values: read from {source} ({host_stack_name})")

    # 4. Create-or-update the feature stack.
    console.rule(f"[bold]Deploying feature stack {feature_stack}…[/bold]")
    try:
        arn = create_or_update_stack(
            cfn=cfn,
            stack_name=feature_stack,
            template_url=template_url,
            parameters=params,
            wait=wait,
            console=console,
            role_arn=role_arn,
            # On an update every parameter not given keeps its value
            # (stack_parameters.stack_parameters).
            declared_parameters=declared,
        )
    except RuntimeError as exc:
        console.print(f"[red]✗ {exc}[/red]")
        sys.exit(1)

    console.print()
    console.rule("[bold]Deployed[/bold]")
    console.print(f"  featureId:      {feature_id or '(from --stack-name)'}")
    if version:
        console.print(f"  version:        {version}")
    console.print(f"  host stack:     {host_stack_name}")
    console.print(f"  feature stack:  {arn}")
    console.print(f"  template:       {template_url}")


#: Bounds for the STS call a refused host read makes to name the caller: one
#: attempt with short timeouts, so a network with no route to STS delays the
#: refusal by seconds rather than by botocore's default retries, and the message
#: then names the identity from the AccessDenied text instead.
IDENTITY_LOOKUP_CONFIG = {
    "connect_timeout": 5,
    "read_timeout": 5,
    "retries": {"total_max_attempts": 1, "mode": "standard"},
}


def _identity_client(region: str):
    """The STS client the host read asks for the caller's identity on a refusal."""
    import boto3
    from botocore.config import Config

    return boto3.client(
        "sts", region_name=region, config=Config(**IDENTITY_LOOKUP_CONFIG)
    )


def _feature_stack_name(
    host_stack_name: str, feature_id: Optional[str], stack_name: Optional[str]
) -> str:
    return stack_name or f"{host_stack_name}-feature-{feature_id}"


def _deploy_terraform(
    *,
    from_code: Optional[Path],
    template_url: Optional[str],
    module_url: Optional[str],
    host_stack_name: str,
    region: str,
    bucket_basename: Optional[str],
    s3_prefix: str,
    stack_name: Optional[str],
    optional: dict,
    make_public: bool,
    terraform_dir: Optional[Path],
    terraform_state: Optional[str],
    terraform_lock_table: Optional[str],
    terraform_use_lockfile: bool,
    terraform_bin: str,
    allow_replace_stateful: bool,
    destroy: bool,
    image_request: dict,
    module_sha256: Optional[str] = None,
    requested: Optional[dict] = None,
) -> None:
    """``deploy --terraform``: the extension's module into its own root
    configuration, through ``IDPClient.terraform.deploy_extension``. The host is
    found by its Parameter Store contract version; no CloudFormation call."""
    import boto3

    from idp_sdk import IDPClient
    from idp_sdk.exceptions import IDPError

    from .terraform import DEFAULT_DIRECTORY

    def fail(message: str) -> NoReturn:
        console.print(f"[red]✗ {message}[/red]")
        sys.exit(1)

    terraform = IDPClient(region=region).terraform
    feature_id: Optional[str] = None
    if from_code:
        feature_id = load_manifest(from_code).featureId
    elif template_url:
        feature_id, _ = _parse_published_template_url(template_url)

    if destroy:
        if not (feature_id or stack_name or terraform_dir):
            fail("Pass --terraform-dir, --stack-name or --template-url to --destroy.")
        if feature_id or stack_name:
            name = _feature_stack_name(host_stack_name, feature_id, stack_name)
        else:
            # Only the directory is known: the stack name is in its tfvars and is
            # not needed to destroy.
            name = Path(str(terraform_dir)).resolve().name
        directory = terraform_dir or Path(DEFAULT_DIRECTORY) / name
        console.rule(f"[bold]Uninstalling {name} (terraform destroy)…[/bold]")
        try:
            kept = terraform.destroy_extension(
                stack_name=name,
                terraform_dir=str(directory),
                terraform_state=terraform_state,
                terraform_lock_table=terraform_lock_table,
                terraform_use_lockfile=terraform_use_lockfile,
                terraform_bin=terraform_bin,
                host=host_stack_name,
            )
        except IDPError as exc:
            fail(str(exc))
        console.print(f"[green]✓[/green] Uninstalled {name}")
        for address in kept:
            console.print(f"  kept (the template retains it): {address}")
        return

    # 1. The host: its Parameter Store contract version, and its logging bucket.
    ssm = boto3.client("ssm", region_name=region)
    try:
        contract_version = host_values.published_contract_version(
            ssm,
            host_stack_name,
            sts=_identity_client(region),
            installer=host_values.INSTALLER_TERRAFORM,
        )
    except host_values.HostValueSourceError as exc:
        fail(str(exc))
    if contract_version is None:
        fail(
            f"Host {host_stack_name!r} publishes no "
            f"{host_values.contract_version_parameter(host_stack_name)} in {region}, "
            "so it has no Parameter Store values for a Terraform install to read. "
            "A host of 0.7.0 or later publishes them; check --host-stack-name and "
            "--region."
        )
    console.print(
        f"  Host {host_stack_name}: host-value contract v{contract_version} "
        "(Parameter Store)"
    )
    # Where the module's custom-resource bridge bucket logs its access: the host
    # value LoggingBucketName, from contract revision 4. A host that does not
    # publish it leaves that bucket unlogged, and the install goes on.
    try:
        access_log_bucket = host_values.published_logging_bucket(ssm, host_stack_name)
    except host_values.HostValueSourceError as exc:
        fail(str(exc))
    if access_log_bucket:
        console.print(
            f"  Host access-log bucket: s3://{access_log_bucket} (for a module whose "
            "custom-resource bridge bucket logs there)"
        )
    else:
        console.print(
            "  [yellow]Host access-log bucket: none. The host publishes no "
            f"{host_values.LOGGING_BUCKET_NAME} (contract revision "
            f"{host_values.LOGGING_BUCKET_REVISION} or later, from 0.7.1), so a "
            "module whose custom-resource bridge bucket would log there keeps no "
            "access log for it.[/yellow]"
        )

    # 2. The module and the bucket the extension's artifacts live in.
    if from_code:
        # --parameters is checked against the local template before anything is
        # published; the SDK checks it against the module's manifest again.
        if requested:
            local = from_code / load_manifest(from_code).template.path
            _feature_parameters(
                requested,
                {},
                sp.template_parameters(host_values.load_template(local)),
            )
        feature_bucket = _resolve_bucket(
            bucket_basename, region, make_public=make_public
        )
        console.rule("[bold]Publishing feature (with its Terraform module)…[/bold]")
        try:
            result = FeaturePublisher(from_code, console=console).publish(
                feature_bucket=feature_bucket,
                region=region,
                s3_prefix=s3_prefix,
                make_public=make_public,
                image_request=image_request,
                terraform=True,
            )
        except (ManifestError, RuntimeError, ValueError) as exc:
            fail(f"Publish failed: {exc}")
        feature_id = result.feature_id
        template_url = result.template_url
        module_url = result.terraform["moduleUrl"]
        module_sha256 = result.terraform["sha256"]
    else:
        assert template_url is not None
        _, url_bucket = _parse_published_template_url(template_url)
        feature_bucket = bucket_basename or url_bucket
        if not feature_bucket:
            fail(
                f"Could not determine the feature bucket from {template_url!r}. "
                "Pass --bucket-basename explicitly."
            )
        if not feature_id and not stack_name:
            fail(
                f"Could not parse the feature id from {template_url!r}. Pass "
                "--stack-name explicitly."
            )
    name = _feature_stack_name(host_stack_name, feature_id, stack_name)
    directory = terraform_dir or Path(DEFAULT_DIRECTORY) / name

    console.rule(f"[bold]Deploying {name} with Terraform…[/bold]")
    try:
        deployed = terraform.deploy_extension(
            stack_name=name,
            # MainStackName and FeatureBucket always; the overrides where the
            # module declares them.
            parameters={
                "MainStackName": host_stack_name,
                "FeatureBucket": feature_bucket,
            },
            optional_parameters=optional,
            extra_parameters=requested,
            terraform_dir=str(directory),
            template_url=template_url,
            module_url=module_url,
            module_sha256=module_sha256,
            terraform_state=terraform_state,
            terraform_lock_table=terraform_lock_table,
            terraform_use_lockfile=terraform_use_lockfile,
            terraform_bin=terraform_bin,
            allow_replace_stateful=allow_replace_stateful,
            access_log_bucket=access_log_bucket,
        )
    except IDPError as exc:
        fail(str(exc))

    console.print()
    console.rule("[bold]Deployed[/bold]")
    console.print(f"  featureId:      {feature_id or '(from --stack-name)'}")
    console.print(f"  host:           {host_stack_name}")
    console.print(f"  extension:      {name} (Terraform, {deployed['directory']})")
    console.print(f"  module:         {deployed['moduleUrl']}")
    if deployed.get("kept"):
        # Names only: a kept value may be a NoEcho one.
        console.print(f"  kept from the previous deploy: {', '.join(deployed['kept'])}")
    for key, value in (deployed.get("outputs") or {}).items():
        console.print(f"  {key}: {value}")


def _pack_host_name(stack_name: str) -> str:
    """The host a pack's wrapper creates: ``<stack name>-IDPAccelerator``, cut to
    the 25 characters a host's name allows (``pack.deploy_pack``)."""
    return f"{stack_name}-IDPAccelerator"[:25]


def _deploy_pack_terraform(
    *,
    wrapper_url: Optional[str],
    from_code: Optional[Path],
    build_target: str,
    bucket_basename: Optional[str],
    artifacts_prefix: str,
    host_template_url: Optional[str],
    host_module_url: Optional[str],
    stack_name: str,
    admin_email: str,
    region: str,
    host_parameters: dict,
    make_public: bool,
    terraform_dir: Optional[Path],
    terraform_bin: str,
    image_request: Optional[dict] = None,
) -> None:
    """``deploy-pack --terraform``: the host module (label off, feature platform
    on), then the pack's extension module, each in a root configuration of its
    own under ``terraform_dir``."""
    from idp_sdk import IDPClient
    from idp_sdk.exceptions import IDPError

    from .terraform import DEFAULT_DIRECTORY

    def fail(message: str) -> NoReturn:
        console.print(f"[red]✗ {message}[/red]")
        sys.exit(1)

    if build_target != "feature":
        fail(
            "--terraform deploys a published host module; publish the host with "
            "idp-cli publish --terraform and pass --host-module-url or "
            "--host-template-url, rather than --build accelerator|all."
        )
    if not host_module_url and not host_template_url:
        fail("--terraform needs --host-module-url or --host-template-url.")
    root = terraform_dir or Path(DEFAULT_DIRECTORY) / stack_name
    host = _pack_host_name(stack_name)

    # 1. The pack's extension: published now (--from-code), or the one beside the
    #    published wrapper (<extension base>/deploy.yaml).
    module_url: Optional[str] = None
    module_sha: Optional[str] = None
    if from_code:
        bucket = _resolve_bucket(bucket_basename, region, make_public=make_public)
        console.rule("[bold]Publishing the pack's extension (Terraform)…[/bold]")
        try:
            result = FeaturePublisher(from_code, console=console).publish(
                feature_bucket=bucket,
                region=region,
                s3_prefix=artifacts_prefix,
                make_public=make_public,
                image_request=image_request,
                terraform=True,
            )
        except (ManifestError, RuntimeError, ValueError) as exc:
            fail(f"Pack publish failed: {exc}")
        template_url = result.template_url
        module_url = result.terraform["moduleUrl"]
        module_sha = result.terraform["sha256"]
    else:
        assert wrapper_url is not None
        base, _, leaf = wrapper_url.rpartition("/")
        if leaf != "deploy.yaml":
            fail(f"{wrapper_url!r} is not a published pack wrapper (.../deploy.yaml)")
        template_url = f"{base}/template.yaml"

    # 2. The host.
    client = IDPClient(region=region)
    pointer = (
        None
        if host_module_url
        else client.terraform.default_pointer_url(str(host_template_url))
    )
    console.rule(f"[bold]Deploying host {host} with Terraform…[/bold]")
    try:
        client.stack.deploy_terraform(
            stack_name=host,
            admin_email=admin_email,
            parameters={"EnableFeaturePlatform": "true", **(host_parameters or {})},
            module_url=host_module_url,
            pointer_url=pointer,
            terraform_dir=str(root / "host"),
            terraform_bin=terraform_bin,
            cfn_stack_label=False,
        )
    except IDPError as exc:
        fail(f"Host deploy failed: {exc}")

    # 3. The extension, as deploy --terraform installs it.
    _, url_bucket = _parse_published_template_url(template_url)
    _deploy_terraform(
        from_code=None,
        template_url=template_url,
        module_url=module_url,
        module_sha256=module_sha,
        host_stack_name=host,
        region=region,
        bucket_basename=url_bucket,
        s3_prefix="",
        stack_name=None,
        optional={},
        make_public=make_public,
        terraform_dir=root / "extension",
        terraform_state=None,
        terraform_lock_table=None,
        terraform_use_lockfile=False,
        terraform_bin=terraform_bin,
        allow_replace_stateful=False,
        destroy=False,
        image_request={},
    )


def _parse_published_template_url(url: str) -> tuple[Optional[str], Optional[str]]:
    """Parse a published feature template URL into (feature_id, bucket).

    Recognises the version-free layout `.../extensions/<id>/template.yaml` and
    the virtual-hosted S3 URL form `https://<bucket>.s3.<region>.amazonaws.com/`
    that `publish` emits. Either element is None when it can't be determined
    (the caller falls back to an explicit flag).
    """
    from urllib.parse import unquote, urlparse

    parsed = urlparse(url)
    host = parsed.netloc.split(":", 1)[0]
    segments = [unquote(s) for s in parsed.path.split("/") if s]

    # bucket: virtual-hosted style `<bucket>.s3[.<region>].amazonaws.com` keeps
    # the bucket before the first `.s3` label; path-style
    # `s3[.<region>].amazonaws.com/<bucket>/<key>` puts it in the first path
    # segment.
    bucket: Optional[str] = None
    if host.startswith("s3.") or host.startswith("s3-"):
        if segments:
            bucket = segments[0]
            segments = segments[1:]
    else:
        marker = host.find(".s3.")
        if marker == -1:
            marker = host.find(".s3-")
        if marker > 0:
            bucket = host[:marker]

    # feature_id: the segment after `extensions/` in the key path.
    feature_id: Optional[str] = None
    if "extensions" in segments:
        idx = segments.index("extensions")
        if idx + 1 < len(segments):
            feature_id = segments[idx + 1]

    return feature_id, bucket


def _host_stack_value(host: dict, key: str) -> Optional[str]:
    """Read a Parameter or Output value named `key` from a describe-stacks dict.
    Returns None (or "" treated as None) when absent."""
    for coll in (host.get("Parameters") or [], host.get("Outputs") or []):
        for item in coll:
            if item.get("ParameterKey") == key or item.get("OutputKey") == key:
                val = item.get("ParameterValue") or item.get("OutputValue")
                return val or None
    return None


def _published_control_endpoint(ssm: Any, host_stack_name: str) -> Optional[str]:
    """``/idp/<host>/FeaturePlatformSimulatorControlEndpoint``, or None.

    Host contract revision 5 publishes it when the host's parameter is set, and it
    is read only from such a host. Its absence, or a read this identity may not
    make, means "no control endpoint": the seed then calls the public endpoint
    unsigned, as before.
    """
    try:
        return host_values.published_simulator_control_endpoint(ssm, host_stack_name)
    except host_values.HostValueSourceError:
        return None


def _seed_simulator_product(
    *,
    simulator_endpoint: str,
    manifest,
    console: Console,
    control_endpoint: Optional[str] = None,
) -> None:
    """Create + publish the feature's product in the marketplace simulator so a
    deployed feature can be subscribed to with no manual `curl`. Best-effort and
    idempotent: an unreachable simulator or an already-existing product is logged,
    not fatal — deploy must not fail because the simulator is offline.

    Uses the feature manifest's marketplace block (productCode, displayName,
    pricingModel, dimensions) with sensible defaults so a plain feature seeds a
    free product with one `cap_units` dimension.

    ``control_endpoint`` is the simulator's IAM-authorized control endpoint, a
    Lambda function URL with AuthType AWS_IAM. When it is one, both calls go there
    SigV4-signed (service ``lambda``) with TLS verified. A control endpoint that is
    not a function URL (a local simulator) is called unsigned, with a log line
    saying so. With none, both calls go to ``simulator_endpoint`` unsigned, as they
    always did, which is what an older or a local simulator expects. See
    ``simulator_auth``.
    """
    import json as _json
    import ssl
    import urllib.error
    import urllib.request

    from . import simulator_auth

    product_code = manifest.marketplace.productCode
    if not product_code:
        return  # not a marketplace feature — nothing to seed

    region = simulator_auth.function_url_region(control_endpoint or "")
    base = (control_endpoint or simulator_endpoint).rstrip("/")
    if control_endpoint and not region:
        console.log(
            f"[yellow]![/yellow] {control_endpoint} is not an https Lambda function "
            "URL, so the simulator control calls to it are sent unsigned."
        )
    pricing = manifest.marketplace.pricingModel or "free"
    dimensions = manifest.marketplace.dimensions or [
        {"apiName": "cap_units", "displayName": "Capacity", "category": "Units"}
    ]
    if region:
        # A Lambda function URL has a real certificate: verify it.
        ctx = ssl.create_default_context()
    else:
        # nip.io / self-signed simulator certs — tolerate like `curl -k`, scoped here.
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

    def _post(path: str, payload: Optional[dict]) -> int:
        data = _json.dumps(payload).encode("utf-8") if payload is not None else b""
        req = urllib.request.Request(
            f"{base}{path}",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        if region:
            simulator_auth.sign(req, region)
        with urllib.request.urlopen(req, timeout=10, context=ctx) as resp:  # nosec B310 - operator-supplied simulator base URL in a local dev CLI, not request input
            return resp.status

    def _explain_refusal(exc: urllib.error.HTTPError) -> bool:
        """Name the fix when a control route is refused for want of IAM signing."""
        if exc.code != 403:
            return False
        if region:
            console.log(
                f"[yellow]![/yellow] The simulator control endpoint {base} refused "
                "the signed request (HTTP 403). The AWS identity running this "
                "command needs lambda:InvokeFunctionUrl and lambda:InvokeFunction "
                "on the control endpoint's function. Skipping the product seed."
            )
            return True
        try:
            kind = _json.loads(exc.read() or b"{}").get("__type")
        except (ValueError, AttributeError):
            kind = None
        if kind != simulator_auth.CONTROL_REFUSAL_TYPE:
            return False
        console.log(
            f"[yellow]![/yellow] The simulator at {base} serves /admin only through "
            f"its IAM-authorized control endpoint. Set "
            f"{simulator_auth.CONTROL_ENDPOINT_ENV} (or the host's "
            f"{simulator_auth.CONTROL_ENDPOINT_HOST_KEY} parameter) to that "
            "endpoint, a Lambda function URL, and re-run; the AWS identity running "
            "this command needs lambda:InvokeFunctionUrl and "
            "lambda:InvokeFunction on its function."
        )
        return True

    console.rule("[bold]Seeding marketplace simulator…[/bold]")
    try:
        _post(
            "/admin/products",
            {
                "productCode": product_code,
                "name": manifest.displayName,
                "pricingModel": pricing,
                "dimensions": dimensions,
            },
        )
        console.log(f"[green]✓[/green] Created simulator product {product_code}")
    except urllib.error.HTTPError as exc:
        # 409/400 "already exists" is fine — idempotent re-deploy.
        if _explain_refusal(exc):
            return
        if exc.code in (400, 409):
            console.log(
                f"[dim]Product {product_code} already exists in simulator — reusing.[/dim]"
            )
        else:
            console.log(
                f"[yellow]![/yellow] Could not create simulator product "
                f"{product_code}: {exc}. Seed it manually if Subscribe fails."
            )
            return
    except simulator_auth.SimulatorAuthError as exc:
        console.log(
            f"[yellow]![/yellow] {exc} Skipping the simulator product seed; seed it "
            "manually if Subscribe fails."
        )
        return
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        console.log(
            f"[yellow]![/yellow] Simulator at {base} unreachable ({exc}); skipping "
            f"product seed. Seed it manually if Subscribe fails."
        )
        return

    # Publish locks pricing/dimensions (like real Marketplace). Idempotent.
    try:
        _post(f"/admin/products/{product_code}/publish", None)
        console.log(f"[green]✓[/green] Published simulator product {product_code}")
    except urllib.error.HTTPError as exc:
        if _explain_refusal(exc):
            return
        if exc.code in (400, 409):
            console.log(f"[dim]Product {product_code} already published.[/dim]")
        else:
            console.log(
                f"[yellow]![/yellow] Could not publish simulator product "
                f"{product_code}: {exc}."
            )
    except (
        urllib.error.URLError,
        TimeoutError,
        OSError,
        simulator_auth.SimulatorAuthError,
    ) as exc:
        console.log(
            f"[yellow]![/yellow] Could not publish simulator product "
            f"{product_code}: {exc}."
        )


@main.command("show-schema")
def show_schema() -> None:
    """Print the feature.yaml JSON schema to stdout."""
    schema_path = files("idp_feature_sdk.schemas").joinpath(
        "feature-manifest.schema.json"
    )
    print(schema_path.read_text(encoding="utf-8"))


@main.command("init")
@click.argument("project_dir", type=click.Path(file_okay=False, path_type=Path))
@click.option(
    "--feature-id",
    required=True,
    help="DNS-safe slug, e.g. 'docs-by-status'. Used as the S3 prefix, "
    "Cognito session-tag value, and `window.IdpFeatures.register()` key.",
)
@click.option(
    "--display-name",
    required=True,
    help="Human-readable name shown in the IDP nav and on the feature page, "
    "e.g. 'Docs By Status'.",
)
@click.option(
    "--version",
    "version",
    default="0.1.0",
    show_default=True,
    help="Initial SemVer for the feature.",
)
def init_cmd(
    project_dir: Path, feature_id: str, display_name: str, version: str
) -> None:
    """Scaffold a new feature project from the bundled feature-template/.

    Copies the template into <PROJECT_DIR> and substitutes the placeholder
    featureId / displayName / version literals throughout (feature.yaml,
    template.yaml, package.json, App.tsx, handler.py, README.md). The UI's
    entry.tsx reads them from feature.yaml at build time.
    Skips node_modules/, dist/, __pycache__/. Refuses to overwrite an
    existing directory.
    """
    try:
        created = scaffold_feature(
            ScaffoldOptions(
                project_dir=project_dir,
                feature_id=feature_id,
                display_name=display_name,
                version=version,
            )
        )
    except ScaffoldError as exc:
        console.print(f"[red]✗ {exc}[/red]")
        sys.exit(1)

    console.print(
        f"[green]✓[/green] Scaffolded [bold]{feature_id}[/bold] v{version} → {created}"
    )
    console.print()
    console.print("  Next steps:")
    console.print(f"    cd {created}")
    console.print(
        "    # customise feature-api/handler.py, feature-ui/src/App.tsx, template.yaml"
    )
    console.print("    cd feature-ui && npm install && cd ..")
    console.print("    idp-feature-cli validate .")
    console.print("    idp-feature-cli build .")
    console.print("    idp-feature-cli publish . --bucket-basename <bucket>")


# ---------------------------------------------------------------------------
# Seller Entitlement Service — deployed by an extension SELLER into their own
# AWS Marketplace seller account. See
# feature-platform/seller-entitlement-service/README.md.
#
# This lives in `idp-feature-cli` rather than a Makefile target because the
# audience is extension authors/sellers (the same people who run `publish` and
# `deploy`), and because the preflight is a safety guard whose silent failure
# mode is "every customer locked out" — that deserves unit tests, which a shell
# snippet in a Makefile does not get.
# ---------------------------------------------------------------------------


@main.group("seller-service")
def seller_service_group() -> None:
    """Manage the seller-side entitlement service for paid extensions."""


def _seller_clients(region: str):
    """boto3 STS + Marketplace Catalog clients. Imported lazily so the rest of
    the CLI works without botocore installed."""
    try:
        import boto3
    except ImportError as exc:  # pragma: no cover - dependency always present
        raise SellerServiceError(
            "boto3 is required for seller-service commands."
        ) from exc
    return boto3.client("sts"), boto3.client("marketplace-catalog", region_name=region)


def _run_preflight(
    product_registry: str,
    seller_account_id: Optional[str],
    skip_ownership_check: bool,
    region: str,
):
    product_ids = parse_product_registry(product_registry)
    sts_client, catalog_client = _seller_clients(region)
    result = preflight(
        product_ids=product_ids,
        sts_client=sts_client,
        catalog_client=catalog_client,
        expected_account_id=seller_account_id,
        skip_ownership_check=skip_ownership_check,
    )
    console.print(
        f"[green]✓[/green] Credentials resolve to account [bold]{result.account_id}[/bold]"
    )
    console.print(f"  {result.caller_arn}")
    if result.ownership_verified:
        owned = {p.entity_id: p for p in result.owned}
        for pid in result.product_ids:
            p = owned[pid]
            console.print(
                f"[green]✓[/green] {pid} owned by this account — "
                f"'{p.name}' ({p.visibility})"
            )
    else:
        console.print(
            "[yellow]![/yellow] Ownership check skipped. If this account does not "
            "own the products, every activation will be refused and every customer "
            "locked out — silently. You are asserting the account is correct."
        )
    return result


_registry_option = click.option(
    "--product-registry",
    required=True,
    help=(
        'JSON map of productId -> settings, e.g. \'{"prod-abc":{"productCode":"xyz",'
        '"allowFreeTier":true}}\'. productId is the SaaS product ENTITY id '
        "(prod-...), not the product code."
    ),
)
_seller_account_option = click.option(
    "--seller-account-id",
    default=None,
    help="Assert the caller is exactly this AWS account before proceeding.",
)
_skip_ownership_option = click.option(
    "--skip-ownership-check",
    is_flag=True,
    help=(
        "Skip the product-ownership check (use only when the deploying role "
        "lacks aws-marketplace:ListEntities and you are certain the account is "
        "correct)."
    ),
)
_mp_region_option = click.option(
    "--region",
    default=DEFAULT_MARKETPLACE_REGION,
    show_default=True,
    help="Region for AWS Marketplace APIs and the deployed stack.",
)


@seller_service_group.command("preflight")
@_registry_option
@_seller_account_option
@_skip_ownership_option
@_mp_region_option
def seller_service_preflight_cmd(
    product_registry: str,
    seller_account_id: Optional[str],
    skip_ownership_check: bool,
    region: str,
) -> None:
    """Check that the current credentials are the SELLER for these products.

    Read-only. Run this before `deploy` (which runs it automatically) or any time
    you want to confirm which account you are pointed at.
    """
    try:
        _run_preflight(
            product_registry, seller_account_id, skip_ownership_check, region
        )
    except SellerServiceError as exc:
        console.print(f"[red]✗ {exc}[/red]")
        sys.exit(1)
    console.print("[green]✓ Preflight passed.[/green]")


@seller_service_group.command("deploy")
@_registry_option
@_seller_account_option
@_skip_ownership_option
@_mp_region_option
@click.option(
    "--stack-name",
    default="idp-seller-entitlement",
    show_default=True,
    help="CloudFormation stack name in the seller account.",
)
@click.option(
    "--allowed-accounts",
    default="",
    help=(
        "Comma-separated buyer accounts that receive a token WITHOUT a "
        "subscription check. For your own test deployments only — every entry is "
        "an account getting your paid product for free."
    ),
)
@click.option(
    "--token-ttl-seconds",
    type=int,
    default=None,
    help="Activation token lifetime (template default: 3600).",
)
@click.option(
    "--agreement-region",
    default=DEFAULT_MARKETPLACE_REGION,
    show_default=True,
    help=(
        "Region the DEPLOYED function calls the Marketplace Agreement API in. "
        "Separate from --region (where the stack goes) because the Agreement API "
        "exists only in us-east-1; change this only if that stops being true."
    ),
)
@click.option("--guided", is_flag=True, help="Pass --guided to `sam deploy`.")
@click.option(
    "--yes", is_flag=True, help="Skip the confirmation prompt after preflight."
)
def seller_service_deploy_cmd(
    product_registry: str,
    seller_account_id: Optional[str],
    skip_ownership_check: bool,
    region: str,
    stack_name: str,
    allowed_accounts: str,
    token_ttl_seconds: Optional[int],
    agreement_region: str,
    guided: bool,
    yes: bool,
) -> None:
    """Preflight, then deploy the Seller Entitlement Service to this account.

    Deploys into the account the current credentials resolve to — so the
    preflight runs first and refuses if that account does not own the products
    being registered.
    """
    try:
        service_dir = find_seller_service_dir()
        if service_dir is None:
            raise SellerServiceError(
                "Could not find feature-platform/seller-entitlement-service/. "
                "Run this from a checkout of the IDP Accelerator repository "
                "(the template and Lambda source live there, as with "
                "`idp-feature-cli init`)."
            )

        result = _run_preflight(
            product_registry, seller_account_id, skip_ownership_check, region
        )

        version = read_service_version(service_dir)
        console.print()
        console.print("  About to deploy the Seller Entitlement Service:")
        console.print(f"    account    {result.account_id}")
        console.print(f"    region     {region}")
        console.print(f"    stack      {stack_name}")
        if agreement_region != DEFAULT_MARKETPLACE_REGION:
            # Warned rather than refused: this is an explicit request, and pinning an
            # allowed value in code would block a region AWS may add later. But the
            # failure it invites is silent and remote — a host that does not resolve,
            # discovered at activation in a buyer's account — so it is worth saying so
            # before the deploy rather than after.
            console.print(
                f"    [yellow]agreement  {agreement_region} — the Marketplace "
                f"Agreement API is only reachable in {DEFAULT_MARKETPLACE_REGION}. "
                f"Unless that has changed, agreement-marketplace.{agreement_region}"
                ".amazonaws.com will not resolve and EVERY activation will fail."
                "[/yellow]"
            )
        if version:
            console.print(f"    version    {version}")
        if allowed_accounts:
            console.print(
                f"    [yellow]allow-list {allowed_accounts} "
                f"(these accounts skip the subscription check)[/yellow]"
            )
        console.print()

        if not yes and not click.confirm("Proceed?", default=False):
            console.print("Aborted.")
            sys.exit(1)

        run_command(["sam", "build"], cwd=service_dir)
        run_command(
            build_sam_deploy_command(
                service_dir=service_dir,
                stack_name=stack_name,
                region=region,
                product_registry_json=product_registry,
                allowed_accounts=allowed_accounts,
                token_ttl_seconds=token_ttl_seconds,
                agreement_region=agreement_region,
                guided=guided,
            ),
            cwd=service_dir,
        )

        # Verify the registry actually reached the function. A mangled registry
        # produces an endpoint that looks healthy and refuses every customer.
        import boto3

        deployed = verify_deployed_registry(
            cfn_client=boto3.client("cloudformation", region_name=region),
            lambda_client=boto3.client("lambda", region_name=region),
            stack_name=stack_name,
            expected_product_ids=result.product_ids,
        )
        console.print(
            f"[green]✓[/green] Deployed registry serves "
            f"{len(deployed)} product(s): {', '.join(sorted(deployed))}"
        )
    except SellerServiceError as exc:
        console.print(f"[red]✗ {exc}[/red]")
        sys.exit(1)

    console.print()
    console.print("[green]✓ Seller Entitlement Service deployed.[/green]")
    console.print("  Next steps:")
    console.print(
        f"    aws cloudformation describe-stacks --stack-name {stack_name} "
        f"--region {region} --query 'Stacks[0].Outputs' --output table"
    )
    console.print(
        "    # bake ActivationEndpoint + the public key into your extension; see"
    )
    console.print(
        "    # feature-platform/seller-entitlement-service/README.md "
        "'Buyer-side integration contract'"
    )


@seller_service_group.command("export-trust-bundle")
@_mp_region_option
@click.option(
    "--stack-name",
    default="idp-seller-entitlement",
    show_default=True,
    help="Seller-service stack to export from.",
)
@click.option(
    "--output-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Write activation-trust.json + activation-public-key.pem here. Omit to "
    "print the JSON to stdout.",
)
def seller_service_export_trust_bundle_cmd(
    region: str,
    stack_name: str,
    output_dir: Optional[Path],
) -> None:
    """Export the material an extension bakes in at build time.

    Emits the activation endpoint, the `kid` (the signing key ARN — byte-identical
    to the token's `kid` claim), the signing algorithm, and the **public**
    verification key as PEM.

    Run this once per extension release and embed the result. The public key is
    safe to ship in public artifacts: it verifies tokens, it cannot mint them. It
    belongs embedded rather than fetched at runtime — a key fetched from the
    artifact bucket would make that bucket a forgery trust root, which is exactly
    why `activation.json` carries the endpoint and nothing else.
    """
    try:
        import boto3

        cfn = boto3.client("cloudformation", region_name=region)
        endpoint = resolve_stack_output(cfn, stack_name, "ActivationEndpoint")
        key_arn = resolve_stack_output(cfn, stack_name, "TokenSigningKeyArn")
        try:
            service_version = resolve_stack_output(cfn, stack_name, "ServiceVersion")
        except SellerServiceError:
            service_version = ""

        der = fetch_signing_public_key(boto3.client("kms", region_name=region), key_arn)
        bundle = build_trust_bundle(
            activation_endpoint=endpoint,
            kid=key_arn,
            public_key_der=der,
            service_version=service_version,
            exported_at=utc_now_iso(),
        )
    except SellerServiceError as exc:
        console.print(f"[red]✗ {exc}[/red]")
        sys.exit(1)

    if output_dir is None:
        # Plain print, not console.print: this is machine-readable output that a
        # release script will pipe, so it must not pick up Rich markup or wrapping.
        print(json.dumps(bundle, indent=2, sort_keys=True))
        return

    output_dir.mkdir(parents=True, exist_ok=True)
    bundle_path = output_dir / "activation-trust.json"
    pem_path = output_dir / "activation-public-key.pem"
    bundle_path.write_text(
        json.dumps(bundle, indent=2, sort_keys=True), encoding="utf-8"
    )
    pem_path.write_text(bundle["publicKeyPem"], encoding="utf-8")
    console.print(f"[green]✓[/green] {bundle_path}")
    console.print(f"[green]✓[/green] {pem_path}")
    console.print(f"  endpoint {bundle['activationEndpoint']}")
    console.print(f"  kid      {bundle['kid']}")
    console.print(f"  alg      {bundle['signingAlgorithm']}")


@seller_service_group.command("publish-endpoint")
@_mp_region_option
@click.option(
    "--stack-name",
    default="idp-seller-entitlement",
    show_default=True,
    help="Seller-service stack to read the ActivationEndpoint from.",
)
@click.option(
    "--feature-id",
    "feature_ids",
    multiple=True,
    required=True,
    help="Extension featureId to publish the pointer for. Repeatable — pass every "
    "extension served by this endpoint.",
)
@click.option(
    "--bucket-basename",
    required=True,
    help="Artifact bucket basename; the region is appended, matching "
    "`idp-feature-cli publish` (e.g. 'aws-ml-blog' -> 'aws-ml-blog-us-east-1').",
)
@click.option(
    "--artifact-regions",
    required=True,
    help="Comma-separated regions to publish into — EVERY region the extension is "
    "offered in, since an extension reads the pointer from its own regional bucket.",
)
@click.option(
    "--prefix",
    "s3_prefix",
    default="",
    help="S3 key prefix under the bucket, matching the catalog's templateKey "
    "(e.g. 'artifacts/genai-idp-mp').",
)
@click.option(
    "--private",
    is_flag=True,
    help="Make the pointer private: add no bucket-policy statement for it, and "
    "remove the one an earlier public run added. A wider grant on the extension's "
    "prefix (publish --public) still covers it. The pointer is read by extensions "
    "in arbitrary buyer accounts, so it normally must be public, like the template "
    "beside it.",
)
def seller_service_publish_endpoint_cmd(
    region: str,
    stack_name: str,
    feature_ids: tuple,
    bucket_basename: str,
    artifact_regions: str,
    s3_prefix: str,
    private: bool,
) -> None:
    """Publish the activation endpoint as a pointer file next to latest.json.

    This is the indirection layer for the endpoint URL. The URL embeds an
    API-Gateway-assigned API id, so replacing the API would otherwise
    permanently break every already-installed extension — those run in customer
    accounts the seller cannot reach. Extensions read this pointer instead.

    Carries no key material by design: the public verification key stays embedded
    in the extension, so a tampered pointer can only cause a fail-closed
    activation, never a forged entitlement.
    """
    try:
        import boto3

        cfn = boto3.client("cloudformation", region_name=region)
        endpoint = resolve_stack_output(cfn, stack_name, "ActivationEndpoint")
        try:
            key_id = resolve_stack_output(cfn, stack_name, "TokenSigningKeyArn")
        except SellerServiceError:
            key_id = ""
        try:
            service_version = resolve_stack_output(cfn, stack_name, "ServiceVersion")
        except SellerServiceError:
            service_version = ""

        document = build_activation_pointer(
            activation_endpoint=endpoint,
            signing_key_id=key_id,
            service_version=service_version,
            published_at=utc_now_iso(),
        )

        targets = [r.strip() for r in artifact_regions.split(",") if r.strip()]
        if not targets:
            raise SellerServiceError("--artifact-regions listed no regions")

        console.print(f"  endpoint: {endpoint}")
        console.print(f"  features: {', '.join(feature_ids)}")
        console.print()
        # One STS call, and only when the basename is the default one.
        caller_account = (
            boto3.client("sts", region_name=region).get_caller_identity()["Account"]
            if bucket_basename.startswith(DEFAULT_ARTIFACTS_BUCKET_PREFIX)
            else None
        )
        for artifact_region in targets:
            bucket = f"{bucket_basename}-{artifact_region}"
            pointer_s3 = boto3.client("s3", region_name=artifact_region)
            # This account's default artifacts bucket is written only if this
            # account owns it; a bucket with any other name is used as given.
            pointer_owner = (
                default_bucket_owner(bucket, artifact_region, account_id=caller_account)
                if caller_account
                else None
            )
            if pointer_owner:
                bind_expected_bucket_owner(pointer_s3, bucket, pointer_owner)
                try:
                    confirm_bucket_owner(pointer_s3, bucket, pointer_owner)
                except BucketNotOwnedError as exc:
                    raise SellerServiceError(str(exc)) from exc
            written = publish_activation_pointer(
                s3_client=pointer_s3,
                bucket=bucket,
                feature_ids=list(feature_ids),
                document=document,
                s3_prefix=s3_prefix,
                make_public=not private,
            )
            for key in written:
                console.print(f"[green]✓[/green] s3://{bucket}/{key}")
    except SellerServiceError as exc:
        console.print(f"[red]✗ {exc}[/red]")
        sys.exit(1)

    console.print()
    console.print(
        "[green]✓ Activation pointer published.[/green] Extensions should read it "
        "at activation time and fall back to their embedded default if unreachable."
    )


@seller_service_group.command("activations")
@_mp_region_option
@click.option(
    "--stack-name",
    default="idp-seller-entitlement",
    show_default=True,
    help="Seller-service stack to read the roster from.",
)
@click.option("--product-id", default=None, help="Only this product (uses the GSI).")
@click.option("--buyer-account-id", default=None, help="Only this buyer account.")
@click.option(
    "--outcome",
    type=click.Choice(["granted", "refused"]),
    default=None,
    help="Only attempts whose LAST outcome was this.",
)
@click.option(
    "--since",
    default=None,
    help="Only attempts on/after this ISO timestamp, e.g. 2026-08-01.",
)
@click.option(
    "--table-name",
    default=None,
    help="Read this table directly, skipping stack lookup.",
)
@click.option("--json", "as_json", is_flag=True, help="Emit JSON instead of a table.")
def seller_service_activations_cmd(
    region: str,
    stack_name: str,
    product_id: Optional[str],
    buyer_account_id: Optional[str],
    outcome: Optional[str],
    since: Optional[str],
    table_name: Optional[str],
    as_json: bool,
) -> None:
    """Show which buyer accounts have activated (or been refused) which products.

    Reads the seller service's activation roster — one row per (buyer account,
    product) with first/last seen, attempt counts, and the last outcome. Run this
    with credentials for your SELLER account.

    The roster is the durable record: the Lambda and API access logs hold the
    per-request forensic detail but age out with LogRetentionInDays.
    """
    try:
        import boto3

        if not table_name:
            table_name = resolve_stack_output(
                boto3.client("cloudformation", region_name=region),
                stack_name,
                "ActivationsTableName",
            )
        records = fetch_activations(
            dynamodb_resource=boto3.resource("dynamodb", region_name=region),
            table_name=table_name,
            product_id=product_id,
            buyer_account_id=buyer_account_id,
            outcome=outcome,
            since=since,
        )
    except SellerServiceError as exc:
        console.print(f"[red]✗ {exc}[/red]")
        sys.exit(1)

    if as_json:
        import dataclasses
        import json as _json

        click.echo(_json.dumps([dataclasses.asdict(r) for r in records], indent=2))
        return

    if not records:
        console.print(
            "No activation attempts recorded yet"
            + (f" for {product_id}" if product_id else "")
            + "."
        )
        return

    from rich.table import Table

    table = Table(title=f"Activation roster ({len(records)} account/product pairs)")
    table.add_column("Buyer account")
    table.add_column("Product")
    table.add_column("Last outcome")
    table.add_column("Attempts", justify="right")
    table.add_column("Granted", justify="right")
    table.add_column("Tier")
    table.add_column("First seen")
    table.add_column("Last seen")
    for r in records:
        colour = "green" if r.last_outcome == "granted" else "red"
        table.add_row(
            r.buyer_account_id,
            r.product_id,
            f"[{colour}]{r.last_outcome}[/{colour}]",
            str(r.attempt_count),
            str(r.granted_count),
            "free" if r.free_tier else "paid",
            r.first_attempt_at[:19],
            r.last_attempt_at[:19],
        )
    console.print(table)

    refused = [r for r in records if r.last_outcome == "refused"]
    if refused:
        console.print()
        console.print(
            f"[yellow]{len(refused)} account/product pair(s) last refused.[/yellow] "
            "Most recent reasons:"
        )
        for r in refused[:5]:
            console.print(
                f"  {r.buyer_account_id} / {r.product_id}: {r.detail or '(no detail)'}"
            )


if __name__ == "__main__":
    main()
