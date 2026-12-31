#!/usr/bin/env python3

# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Create new Cfn artifacts bucket if not already existing
Build artifacts
Upload artifacts to S3 bucket for deployment with CloudFormation
"""

import concurrent.futures
import dataclasses
import hashlib
import json
import os
import py_compile
import re
import shutil
import subprocess
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import NoReturn
from urllib.parse import quote

import boto3
import yaml
from boto3.s3.transfer import TransferConfig
from botocore import UNSIGNED
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError
from rich.console import Console
from rich.progress import (
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
)

from . import image_bootstrap_inline, image_publish, third_party, webui_bundle
from . import sources as third_party_sources
from .cfn_yaml import load_cfn_template, load_cfn_yaml, make_cfn_loader
from .images import engine as image_engine
from .images import settings as image_settings
from .s3_security import (
    BucketNotOwnedError,
    apply_enforce_ssl_only,
    bind_expected_bucket_owner,
    confirm_bucket_owner,
    default_bucket_owner,
    is_forbidden,
)
from .template_ascii import (
    NonAsciiTemplateError,
    check_template_file,
    check_template_text,
)

LIB_DEPENDENCY = "./lib/idp_common_pkg/idp_common"
LIB_PKG_PATH = "./lib/idp_common_pkg"

#: The resource types whose ``PackageType: Image`` makes ``sam package`` demand an
#: image repository.
_FUNCTION_TYPES = ("AWS::Lambda::Function", "AWS::Serverless::Function")


def declares_container_image_function(template_path: str) -> bool:
    """Whether the template at ``template_path`` declares a container-image function.

    ``sam package`` refuses a template with one unless it is given an image
    repository, whether or not it has an image to push. A missing template declares
    nothing.
    """
    if not os.path.isfile(template_path):
        return False
    resources = load_cfn_template(template_path).get("Resources") or {}
    return any(
        isinstance(body, dict)
        and body.get("Type") in _FUNCTION_TYPES
        and (body.get("Properties") or {}).get("PackageType") == "Image"
        for body in resources.values()
    )


#: Nested-template resource types and the property naming their local template.
_NESTED_TEMPLATE_PROPERTIES = {
    "AWS::CloudFormation::Stack": "TemplateURL",
    "AWS::Serverless::Application": "Location",
}


def nested_build_templates(template_text: str, build_dir: str) -> list[str]:
    """The local nested templates ``sam package`` would upload for ``template_text``.

    ``sam build`` copies each nested stack's template into ``build_dir`` and points
    the parent's ``TemplateURL`` (or ``Location``) at the copy by a relative path;
    ``sam package`` then uploads those copies. A URL or an intrinsic names
    nothing local and is skipped. A local path with no file behind it raises
    ``FileNotFoundError``: skipping it would let the check pass having read
    nothing, for instance when run from another working directory.
    """
    resources = load_cfn_yaml(template_text).get("Resources") or {}
    paths = []
    for name, body in resources.items():
        if not isinstance(body, dict):
            continue
        prop = _NESTED_TEMPLATE_PROPERTIES.get(body.get("Type", ""))
        location = (body.get("Properties") or {}).get(prop) if prop else None
        if not isinstance(location, str) or "://" in location:
            continue
        path = os.path.join(build_dir, location)
        if not os.path.isfile(path):
            raise FileNotFoundError(
                f"{name}: nested template {location!r} is not in {build_dir}, "
                f"so it cannot be checked for non-ASCII text before sam package "
                f"uploads it"
            )
        paths.append(path)
    return paths


# ---------------------------------------------------------------------------
# Pinned linters.
#
# The publisher's lint steps run the same checks as CI, and both linters' results
# are a property of their version: a newer ruff formats differently and fails a
# tree CI passes, and a different cfn-lint reports a different rule set. The
# versions are pinned once, in the repository Makefile (RUFF_VERSION and
# CFN_LINT_VERSION), so the publisher reads them from there and runs exactly that
# version: the one on PATH when it matches, otherwise through `uv tool run`, which
# is already a publish prerequisite. When neither can provide the pinned version
# the lint step fails and says why, rather than running a different version or
# skipping and reporting success.
# ---------------------------------------------------------------------------

#: (tool, PyPI package, Makefile variable holding its pinned version)
RUFF_TOOL = ("ruff", "ruff", "RUFF_VERSION")
CFN_LINT_TOOL = ("cfn-lint", "cfn-lint", "CFN_LINT_VERSION")

_VERSION_RE = r"(\d+\.\d+(?:\.\d+)?[0-9A-Za-z.\-+]*)"


class PinnedToolUnavailable(Exception):
    """The pinned version of a linter cannot be run on this host."""


def read_makefile_pin(variable: str, makefile: str = "Makefile"):
    """The value of ``<variable> := <version>`` in ``makefile``, or None.

    None means there is no pin to honour (no Makefile in the working directory,
    or one that does not define the variable), not that the tool is optional.
    """
    import re

    try:
        with open(makefile, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return None
    m = re.search(
        rf"^{re.escape(variable)}\s*:?=\s*([0-9][0-9A-Za-z.\-+]*)\s*$", text, re.M
    )
    return m.group(1) if m else None


def _tool_version(command, env=None):
    """The version ``<command> --version`` prints, or None if it cannot run.

    ``env`` is the tool's environment (default: this process's).
    """
    import re

    try:
        result = subprocess.run(
            [*command, "--version"],
            capture_output=True,
            text=True,
            timeout=600,
            env=env,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    m = re.search(_VERSION_RE, result.stdout or "")
    return m.group(1) if m else None


def resolve_pinned_tool(
    tool: str, package: str, pin, pin_source: str = "Makefile", env=None
):
    """The command prefix that runs ``tool`` at version ``pin``, and how.

    Returns ``(command, description)``. Raises `PinnedToolUnavailable`, naming
    the version found and the version pinned, when the pinned version cannot be
    run. With no pin (``pin is None``) the tool on PATH is used as it is.
    ``env`` is the environment the version probes run in (default: this
    process's), so ``uv tool run`` resolves through the publish's index mirror.
    """
    on_path = shutil.which(tool)
    if pin is None:
        if on_path:
            return [tool], f"{tool} on PATH (no pinned version found in Makefile)"
        raise PinnedToolUnavailable(f"{tool} is not installed")

    found = _tool_version([tool], env=env) if on_path else None
    if found == pin:
        return [tool], f"{tool} {pin}"

    if shutil.which("uv"):
        command = ["uv", "tool", "run", "--from", f"{package}=={pin}", tool]
        if _tool_version(command, env=env) == pin:
            have = f"PATH has {found}" if found else f"{tool} is not on PATH"
            return command, f"{tool} {pin} through `uv tool run` ({have})"

    have = (
        f"the {tool} on PATH is {found}"
        if found
        else (
            f"the {tool} on PATH did not report a version"
            if on_path
            else f"{tool} is not installed"
        )
    )
    raise PinnedToolUnavailable(
        f"This repository pins {tool} {pin} ({pin_source}), but "
        f"{have}, and `uv tool run --from {package}=={pin} {tool}` could not "
        f"provide it. Install it with `pip install '{package}=={pin}'`, or pass "
        "`--lint off` (`--no-lint` for idp-cli) to skip validation explicitly."
    )


#: The docker-container builder publishing builds with. The default ``docker`` driver
#: cannot export an OCI layout, so publishing needs a builder of its own.
PUBLISH_BUILDER = "idp-publish"

#: The oldest BuildKit with the ``rewrite-timestamp`` exporter option, which makes image
#: layers reproducible. The check is on the BuildKit inside the builder, not on the
#: buildx client, because the client passes exporter options through unchanged.
MIN_BUILDKIT_VERSION = "0.13.0"

# The image build's local OCI layout and its caches (idp_sdk/_core/images).
IMAGE_LAYOUT_DIR = os.path.join(".aws-sam", "images", "oci")
#: The third-party sources' layer scans and downloads (idp_sdk/_core/sources).
SOURCES_CACHE_DIR = os.path.join(".aws-sam", "sources")
#: The values of --third-party-sources.
SOURCES_MODES = ("on", "off")
IMAGE_WORK_DIR = os.path.join(".aws-sam", "images", "work")


# Publish flags for mirrors and registries -> setting names in
# idp_sdk/_core/images/settings.py (which also lists their environment variables).
MIRROR_FLAGS = {
    "--" + name.replace("_", "-"): name
    for name in image_settings.ENVIRONMENT_DEFAULTS
    if name != "registry_mirrors"
}
MIRROR_FLAGS["--registry-mirror"] = "registry_mirrors"
REPEATABLE_MIRROR_SETTINGS = ("python_extra_index_url", "registry_mirrors")

#: The web UI source, built into the release's bundle.
UI_DIR = "src/ui"

#: The Node the web UI declares in ``src/ui/package.json``.
MIN_NODE_VERSION = "26.0.0"

_LEADING_VERSION = re.compile(r"(\d+(?:\.\d+)*)")


def leading_version(text: str) -> str | None:
    """The first dotted number in ``text``: ``"v0.35.2"`` and ``"0.12.6-m.3"`` alike."""
    match = _LEADING_VERSION.search(text or "")
    return match.group(1) if match else None


def buildx_inspect_field(output: str, *names: str) -> str | None:
    """The value of the first ``<name>:`` line in ``docker buildx inspect`` output.

    Clients print the BuildKit version as ``BuildKit version: v0.35.2`` (newer) or
    ``Buildkit:  v0.12.6`` (older); names are matched case-insensitively for that.
    """
    wanted = {name.lower() for name in names}
    for line in (output or "").splitlines():
        key, separator, value = line.strip().partition(":")
        if separator and key.strip().lower() in wanted and value.strip():
            return value.strip()
    return None


class IDPPublisher:
    #: Class-level defaults as well as instance ones, for a publisher made without
    #: ``__init__`` (several tests build one with ``__new__``): the image layout the
    #: publish reads, the image engine work directory whose cache the third-party
    #: scan reads, and the prebuilt layout IDP_PREBUILT_IMAGES names, if any.
    image_layout_dir = IMAGE_LAYOUT_DIR
    image_work_dir = IMAGE_WORK_DIR
    prebuilt_images = None

    def __init__(self, verbose=False):
        self.console = Console()
        self.verbose = verbose
        self.bucket_basename = None
        self.prefix = None
        self.region = None
        self.acl = None
        self.bucket = None
        self.prefix_and_version = None
        self.version = None
        self.build_errors = []  # Track build errors for verbose reporting
        self.public_sample_udop_model = ""
        self.public = False
        self.third_party_notice_published = False
        # --third-party-notice on|off; None reads IDP_THIRD_PARTY_NOTICE (default on).
        self.third_party_notice_mode = None
        # What add_third_party_notices_to_images read, reused for the release notice.
        self.third_party_images_found = None
        self.main_template = "idp-main.yaml"
        self.use_container_flag = ""
        self.pattern2_use_containers = True  # Default to container-image Lambdas

        self.s3_client = None
        self.cf_client = None
        self.sts_client = None
        self._is_lib_changed = False
        self.skip_validation = False
        self.lint_enabled = True
        self.headless = False  # Set by operations layer when --headless is requested
        self.govcloud = False  # Set by operations layer when --govcloud is requested
        self.account_id = None
        # The account that must own self.bucket, or None when no ownership rule
        # applies (see s3_security.default_bucket_owner). Set by run().
        self.expected_bucket_owner = None
        # Why the run stopped, when it is a reason an SDK caller should see
        # rather than only the console (a bucket-owner refusal).
        self.fatal_error = None
        # The mirror and registry publish flags (--python-index-url, ...), by
        # setting name; see idp_sdk/_core/images/settings.py. Resolved against
        # their environment variables by apply_mirror_settings().
        self.mirror_flags = {}
        self.mirror_settings = None
        # What the publish hands every tool it runs on top of this process's
        # environment (the mirror settings, BUILDKIT_IMAGE, PYTHON), through
        # tool_environment(); this process's own environment is never changed.
        self.tool_variables = {}
        self.image_build_report = None
        # --remote-arm64-builder (auto, always or never); None reads
        # IDP_REMOTE_ARM64_BUILDER, then auto. See idp_sdk/_core/images/remote.py.
        self.remote_arm64_builder = None
        # --ecr-repository: push the images to a repository the customer owns, and
        # publish only images.json and the manifests to S3 (publish_image_layout).
        self.ecr_repository = None
        # The image keys left out of this publish (IDP_SKIP_DOCKERFILE_IMAGES).
        self.images_left_out = []
        # {images.json key: manifest digest} of the images this publish built, and
        # the keys some uploaded template was stamped with.
        self.image_digests = {}
        self.stamped_image_keys = set()
        # What publish_image_layout did: the S3 upload, and the ECR push if any.
        self.layout_upload = None
        self.image_push = None
        # --third-party-sources on|off; None publishes them, as on does. What the
        # step uploaded (sources.collect.PublishedSources), if it ran.
        self.sources_mode = None
        self.sources_upload = None
        self.extension_sources_uploads = []
        # Extensions left out of the catalog because an image of theirs was.
        self.extensions_left_out = []
        # The image layout this publish uploads and stamps from: its own build's,
        # or the prebuilt one IDP_PREBUILT_IMAGES names (see prebuilt_images.py),
        # in which case nothing is built and Docker is not checked.
        self.image_layout_dir = IMAGE_LAYOUT_DIR
        # The work directory the layout was built with. The third-party scan reads
        # the jar builds' Maven repository and the Terraform release archives from
        # its cache; beside a prebuilt layout, the one its build host left there.
        self.image_work_dir = IMAGE_WORK_DIR
        self.prebuilt_images = None
        # The images this publish needs, as the last selection computed them.
        self.image_specs = []
        # Each bundled extension's template as uploaded, for the Terraform module
        # `publish --terraform` translates from it (operations/publish.py):
        # {"featureId", "version", "extensionBase", "templateKey",
        #  "workflowServiceRoles"}.
        self.published_extension_templates = []

    def clean_checksums(self):
        """Delete every .checksum file and the image build caches, for a full rebuild"""
        self.console.print(
            "[yellow]🧹 Cleaning build cache for full rebuild...[/yellow]"
        )

        checksum_paths = [
            ".checksum",  # main
            "lib/.checksum",  # lib
        ]

        # Add nested stack checksum files
        nested_dir = "nested"
        if os.path.exists(nested_dir):
            for item in os.listdir(nested_dir):
                nested_path = os.path.join(nested_dir, item)
                if os.path.isdir(nested_path):
                    checksum_paths.append(f"{nested_path}/.checksum")

        # Add patterns checksum files
        patterns_dir = "patterns"
        if os.path.exists(patterns_dir):
            for item in os.listdir(patterns_dir):
                pattern_path = os.path.join(patterns_dir, item)
                if os.path.isdir(pattern_path):
                    checksum_paths.append(f"{pattern_path}/.checksum")

        deleted_count = 0
        for checksum_path in checksum_paths:
            if os.path.exists(checksum_path):
                os.remove(checksum_path)
                self.console.print(f"[green]  ✓ Deleted {checksum_path}[/green]")
                deleted_count += 1

        # The image build's caches (locks, installs, code layers, image keys). The
        # layout itself is kept: its blobs are named by content, and the next build
        # rewrites images.json and prunes what no image uses.
        if os.path.isdir(IMAGE_WORK_DIR):
            shutil.rmtree(IMAGE_WORK_DIR)
            self.console.print(f"[green]  ✓ Deleted {IMAGE_WORK_DIR}[/green]")
            deleted_count += 1

        if deleted_count == 0:
            self.console.print("[dim]  No cache files found to delete[/dim]")
        else:
            self.console.print(
                f"[green]✅ Deleted {deleted_count} cache files - full rebuild will be triggered[/green]"
            )

    def _find_all_requirements_files(self):
        """Find all requirements.txt files in the project"""
        requirements_files = []

        # Main Lambda functions
        src_lambda_dir = Path("src/lambda")
        if src_lambda_dir.exists():
            for func_dir in src_lambda_dir.iterdir():
                req_file = func_dir / "requirements.txt"
                if req_file.exists():
                    requirements_files.append(str(req_file))

        # Nested Lambda functions
        nested_dir = Path("nested")
        if nested_dir.exists():
            for nested_item in nested_dir.iterdir():
                nested_src = nested_item / "src"
                if nested_src.exists():
                    for func_dir in nested_src.iterdir():
                        req_file = func_dir / "requirements.txt"
                        if req_file.exists():
                            requirements_files.append(str(req_file))

        # Pattern Lambda functions
        patterns_dir = Path("patterns")
        if patterns_dir.exists():
            for pattern_dir in patterns_dir.iterdir():
                pattern_src = pattern_dir / "src"
                if pattern_src.exists():
                    for func_dir in pattern_src.iterdir():
                        req_file = func_dir / "requirements.txt"
                        if req_file.exists():
                            requirements_files.append(str(req_file))

        return requirements_files

    def _prepare_for_build_at_start(self):
        """Run at script startup - placeholder for future startup checks"""
        self.log_verbose("✅ Build startup checks complete")

    def log_verbose(self, message, style="dim"):
        """Log verbose messages if verbose mode is enabled"""
        if self.verbose:
            # Use markup=False to prevent Rich from eating brackets like [extras]
            self.console.print(message, style=style, markup=False)

    # ========================================================================
    # LOGGING HELPERS - Consistent styling for all output
    # ========================================================================

    def log_phase(self, title, emoji=""):
        """Print a major phase header with separators"""
        separator = "═" * 65
        self.console.print(f"\n[bold cyan]{separator}[/bold cyan]")
        if emoji:
            self.console.print(f"[bold cyan] {emoji} {title.upper()}[/bold cyan]")
        else:
            self.console.print(f"[bold cyan] {title.upper()}[/bold cyan]")
        self.console.print(f"[bold cyan]{separator}[/bold cyan]")

    def log_task(self, message, thread=None):
        """Print task start (cyan with arrow)"""
        prefix = f"[{thread}] " if thread else ""
        self.console.print(f"[cyan]▶ {prefix}{message}[/cyan]")

    def log_detail(self, message, thread=None):
        """Print indented detail info (dim)"""
        prefix = f"[{thread}] " if thread else ""
        self.console.print(f"[dim]  └─ {prefix}{message}[/dim]")

    def log_success(self, message, thread=None):
        """Print success message (green checkmark)"""
        prefix = f"[{thread}] " if thread else ""
        self.console.print(f"[green]✓ {prefix}{message}[/green]")

    def log_cached(self, message, thread=None):
        """Print cached/skipped message (blue arrow)"""
        prefix = f"[{thread}] " if thread else ""
        self.console.print(f"[blue]→ {prefix}{message}[/blue]")

    def log_warning(self, message, thread=None):
        """Print warning message (yellow)"""
        prefix = f"[{thread}] " if thread else ""
        self.console.print(f"[yellow]⚠ {prefix}{message}[/yellow]")

    def log_error(self, message, thread=None):
        """Print error message (red X)"""
        prefix = f"[{thread}] " if thread else ""
        self.console.print(f"[red]✗ {prefix}{message}[/red]")

    def upload_to_s3_with_timer(self, local_path, s3_key, description):
        """Upload file to S3 with a spinner, elapsed time display, and optimized transfer config.

        Uses multi-threaded, multipart uploads for better performance on slow connections.
        Shows progress during upload and final timing on completion.
        """
        # Optimized transfer config for better upload performance
        # Matches AWS CLI's optimized defaults for parallel uploads
        transfer_config = TransferConfig(
            multipart_threshold=5
            * 1024
            * 1024,  # 5 MB - enable multipart for smaller files
            max_concurrency=10,  # Use 10 threads for parallel chunk uploads
            multipart_chunksize=5 * 1024 * 1024,  # 5 MB chunks
            use_threads=True,  # Enable multi-threading
        )

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            TimeElapsedColumn(),
            console=self.console,
            transient=True,  # Clears spinner after completion
        ) as progress:
            progress.add_task(f"[cyan]Uploading {description}...", total=None)
            start = time.time()
            self.s3_client.upload_file(
                local_path, self.bucket, s3_key, Config=transfer_config
            )
            elapsed = time.time() - start
        self.log_success(f"Uploaded {description} ({elapsed:.1f}s)")

    def log_error_details(self, component, error_output):
        """Log detailed error information and store for summary"""
        error_info = {"component": component, "error": error_output}
        self.build_errors.append(error_info)

        if self.verbose:
            self.console.print(f"[red]❌ {component} build failed:[/red]")
            self.console.print(f"[red]{error_output}[/red]")
        else:
            self.console.print(
                f"[red]❌ {component} build failed (use --verbose for details)[/red]"
            )

    def tool_environment(self) -> dict:
        """The environment of a tool the publish runs, in the publish's Region.

        A copy of this process's environment with the publish's own settings on
        top: the package-index, npm-registry, Node and Maven mirror variables and
        ``BUILDKIT_IMAGE`` (:meth:`apply_mirror_settings`), ``PYTHON``
        (:meth:`_export_build_python`), and ``AWS_DEFAULT_REGION`` set to the
        publish's Region, which ``sam`` and ``aws`` resolve theirs from. The
        process's own environment is left as it is, so one process can run
        several publishes, or publish and do other work, without one publish's
        settings reaching anything else.
        """
        env = dict(os.environ)
        env.update(getattr(self, "tool_variables", None) or {})
        if self.region:
            env["AWS_DEFAULT_REGION"] = self.region
        return env

    def run_subprocess_with_logging(
        self, cmd, component_name, cwd=None, realtime=False
    ):
        """Run subprocess with standardized logging, in :meth:`tool_environment`"""
        if realtime:
            # Real-time output for long-running processes like npm install
            self.console.print(f"[cyan]Running: {' '.join(cmd)}[/cyan]")

            try:
                process = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    cwd=cwd,
                    bufsize=1,
                    universal_newlines=True,
                    env=self.tool_environment(),
                )

                output_lines = []
                while True:
                    output = process.stdout.readline()
                    if output == "" and process.poll() is not None:
                        break
                    if output:
                        line = output.strip()
                        output_lines.append(line)
                        # Show progress for npm commands
                        if "npm" in " ".join(cmd):
                            if any(
                                keyword in line.lower()
                                for keyword in [
                                    "downloading",
                                    "installing",
                                    "added",
                                    "updated",
                                    "audited",
                                ]
                            ):
                                self.console.print(f"[dim]  {line}[/dim]")
                            elif "warn" in line.lower():
                                self.console.print(f"[yellow]  {line}[/yellow]")
                            elif "error" in line.lower():
                                self.console.print(f"[red]  {line}[/red]")

                return_code = process.poll()

                if return_code != 0:
                    error_msg = f"""Command failed: {" ".join(cmd)}
Working directory: {cwd or os.getcwd()}
Return code: {return_code}

OUTPUT:
{chr(10).join(output_lines)}"""
                    print(error_msg)
                    self.log_error_details(component_name, error_msg)
                    return False, error_msg

                return True, None  # Success, no result object needed for real-time

            except Exception as e:
                error_msg = (
                    f"Failed to execute command: {' '.join(cmd)}\nError: {str(e)}"
                )
                self.log_error_details(component_name, error_msg)
                return False, error_msg
        else:
            # Original behavior - capture all output
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                cwd=cwd,
                env=self.tool_environment(),
            )
            if result.returncode != 0:
                error_msg = f"""Command failed: {" ".join(cmd)}
Working directory: {cwd or os.getcwd()}
Return code: {result.returncode}

STDOUT:
{result.stdout}

STDERR:
{result.stderr}"""
                print(error_msg)
                self.log_error_details(component_name, error_msg)
                return False, error_msg
            return True, result

    def print_error_summary(self):
        """Print summary of all build errors"""
        if not self.build_errors:
            return

        self.console.print("\n[red]❌ Build Error Summary:[/red]")
        for i, error_info in enumerate(self.build_errors, 1):
            self.console.print(f"\n[red]{i}. {error_info['component']}:[/red]")
            if self.verbose:
                self.console.print(f"[red]{error_info['error']}[/red]")
            else:
                # Show first few lines of error for non-verbose mode
                error_lines = error_info["error"].strip().split("\n")
                preview_lines = error_lines[:3]  # Show first 3 lines
                for line in preview_lines:
                    self.console.print(f"[red]  {line}[/red]")
                if len(error_lines) > 3:
                    self.console.print(
                        f"[dim]  ... ({len(error_lines) - 3} more lines, use --verbose for full output)[/dim]"
                    )

    def print_usage(self):
        """Print usage information with Rich formatting"""
        self.console.print("\n[bold cyan]Usage:[/bold cyan]")
        self.console.print(
            "  python3 publish.py <cfn_bucket_basename> <cfn_prefix> <region> [public] [--max-workers N] [--verbose] [--no-validate] [--lint on|off]"
        )

        self.console.print("\n[bold cyan]Parameters:[/bold cyan]")
        self.console.print(
            "  [yellow]<cfn_bucket_basename>[/yellow]: Base name for the CloudFormation artifacts bucket"
        )
        self.console.print("  [yellow]<cfn_prefix>[/yellow]: S3 prefix for artifacts")
        self.console.print("  [yellow]<region>[/yellow]: AWS region for deployment")
        self.console.print(
            "  [yellow][public][/yellow]: Optional. If 'public', artifacts will be made publicly readable"
        )
        self.console.print(
            "  [yellow][--max-workers N][/yellow]: Optional. Maximum number of concurrent workers (default: auto-detect)"
        )
        self.console.print(
            "                     Use 1 for sequential processing, higher numbers for more concurrency"
        )
        self.console.print(
            "  [yellow][--verbose, -v][/yellow]: Optional. Enable verbose output for debugging"
        )
        self.console.print(
            "  [yellow][--no-validate][/yellow]: Optional. Skip CloudFormation template validation"
        )
        self.console.print(
            "  [yellow][--clean-build][/yellow]: Optional. Delete all .checksum files to force full rebuild"
        )
        self.console.print(
            "  [yellow][--lint on|off][/yellow]: Optional. Enable/disable UI linting and build validation (default: on)"
        )
        self.console.print(
            "  [yellow][--python-index-url URL] [--python-extra-index-url URL] "
            "[--npm-registry URL] [--node-mirror URL] [--maven-mirror-url URL][/yellow]"
        )
        self.console.print(
            "  [yellow][--lambda-python-base-image REF] [--lambda-java-base-image REF] "
            "[--maven-image REF] [--lambda-adapter-image REF] [--buildkit-image REF] "
            "[--registry-mirror PREFIX=REPLACEMENT][/yellow]"
        )
        self.console.print(
            "                     Optional mirrors; each defaults from its environment "
            "variable (docs/dependency-mirroring.md)"
        )
        self.console.print(
            "  [yellow][--remote-arm64-builder auto|always|never][/yellow]: Optional. "
            "Where an image whose build steps need native arm64 (the dockerfile-recipe "
            "images) is built when this host cannot run them: auto (default; AWS "
            "CodeBuild in this account), always, or never (refuse). Default: "
            "IDP_REMOTE_ARM64_BUILDER, then auto"
        )
        self.console.print(
            "  [yellow][--ecr-repository URI][/yellow]: Optional. Push every image to "
            "this Amazon ECR repository you own, in <region>, instead of uploading the "
            "image layout to S3 (only images.json and the image manifests are "
            "uploaded); stacks from this publish then need ExternalImageRepositoryUri"
        )
        self._print_third_party_usage()

    def _print_third_party_usage(self):
        self.console.print(
            "  [yellow][--third-party-notice on|off][/yellow]: Optional. Generate the "
            "release's third-party notice and upload it beside the images (default on; "
            "IDP_THIRD_PARTY_NOTICE sets the default)"
        )
        self.console.print(
            "  [yellow][--third-party-sources on|off][/yellow]: Optional. Check the "
            "images against third-party-sources.json and publish the source of their "
            "third-party components under <prefix>/<version>/sources/ (default: on; "
            "off is for developer publishes)"
        )

    def check_parameters(self, args):
        """Check and validate input parameters"""
        if len(args) < 3:
            self.console.print("[red]Error: Missing required parameters[/red]")
            self.print_usage()
            sys.exit(1)

        # Parse arguments
        self.bucket_basename = args[0]
        self.prefix = args[1].rstrip("/")  # Remove trailing slash
        self.region = args[2]

        # Default values
        self.public = False
        self.acl = "bucket-owner-full-control"
        self.max_workers = None  # Auto-detect

        # Parse optional arguments
        remaining_args = args[3:]
        i = 0
        while i < len(remaining_args):
            arg = remaining_args[i]

            if arg.lower() == "public":
                self.public = True
                self.acl = "public-read"
                self.console.print(
                    "[green]Published S3 artifacts will be accessible by public.[/green]"
                )
            elif arg == "--max-workers":
                if i + 1 >= len(remaining_args):
                    self.console.print(
                        "[red]Error: --max-workers requires a number[/red]"
                    )
                    self.print_usage()
                    sys.exit(1)
                try:
                    self.max_workers = int(remaining_args[i + 1])
                    if self.max_workers < 1:
                        self.console.print(
                            "[red]Error: --max-workers must be at least 1[/red]"
                        )
                        sys.exit(1)
                    self.console.print(
                        f"[green]Using {self.max_workers} concurrent workers[/green]"
                    )
                    i += 1  # Skip the next argument (the number)
                except ValueError:
                    self.console.print(
                        "[red]Error: --max-workers must be followed by a valid number[/red]"
                    )
                    self.print_usage()
                    sys.exit(1)
            elif arg in ["--verbose", "-v"]:
                self.verbose = True
                self.console.print("[green]Verbose mode enabled[/green]")
            elif arg == "--no-validate":
                self.skip_validation = True
                self.console.print(
                    "[yellow]CloudFormation template validation will be skipped[/yellow]"
                )
            elif arg == "--lint":
                if i + 1 >= len(remaining_args):
                    self.console.print(
                        "[red]Error: --lint requires 'on' or 'off'[/red]"
                    )
                    self.print_usage()
                    sys.exit(1)
                lint_value = remaining_args[i + 1].lower()
                if lint_value not in ["on", "off"]:
                    self.console.print("[red]Error: --lint must be 'on' or 'off'[/red]")
                    self.print_usage()
                    sys.exit(1)
                self.lint_enabled = lint_value == "on"
                i += 1  # increment arg counter to avoid parsing "on/off" as an arg of its own
            elif arg == "--clean-build":
                self.clean_checksums()
            elif arg == "--remote-arm64-builder":
                if i + 1 >= len(remaining_args):
                    self.console.print(
                        "[red]Error: --remote-arm64-builder requires auto, always or "
                        "never[/red]"
                    )
                    self.print_usage()
                    sys.exit(1)
                value = remaining_args[i + 1].strip().lower()
                if value not in ("auto", "always", "never"):
                    self.console.print(
                        "[red]Error: --remote-arm64-builder must be auto, always or "
                        "never[/red]"
                    )
                    sys.exit(1)
                self.remote_arm64_builder = value
                i += 1
            elif arg == "--ecr-repository":
                if i + 1 >= len(remaining_args) or not remaining_args[i + 1].strip():
                    self.console.print(
                        "[red]Error: --ecr-repository requires a repository URI[/red]"
                    )
                    self.print_usage()
                    sys.exit(1)
                self.ecr_repository = remaining_args[i + 1].strip()
                i += 1
            elif arg == "--third-party-notice":
                value = (
                    remaining_args[i + 1].strip().lower()
                    if i + 1 < len(remaining_args)
                    else ""
                )
                if value not in third_party.publishing.MODES:
                    self.console.print(
                        "[red]Error: --third-party-notice must be on or off[/red]"
                    )
                    self.print_usage()
                    sys.exit(1)
                self.third_party_notice_mode = value
                i += 1
            elif arg == "--third-party-sources":
                value = (
                    remaining_args[i + 1].strip().lower()
                    if i + 1 < len(remaining_args)
                    else ""
                )
                if value not in SOURCES_MODES:
                    self.console.print(
                        "[red]Error: --third-party-sources must be on or off[/red]"
                    )
                    self.print_usage()
                    sys.exit(1)
                self.sources_mode = value
                i += 1
            elif arg in MIRROR_FLAGS:
                if i + 1 >= len(remaining_args):
                    self.console.print(f"[red]Error: {arg} requires a value[/red]")
                    self.print_usage()
                    sys.exit(1)
                setting = MIRROR_FLAGS[arg]
                value = remaining_args[i + 1]
                if setting in REPEATABLE_MIRROR_SETTINGS:
                    self.mirror_flags.setdefault(setting, []).append(value)
                else:
                    self.mirror_flags[setting] = value
                i += 1
            else:
                self.console.print(
                    f"[yellow]Warning: Unknown argument '{arg}' ignored[/yellow]"
                )

            i += 1

        if not self.public:
            self.console.print(
                "[yellow]Published S3 artifacts will NOT be accessible by public.[/yellow]"
            )

    def apply_mirror_settings(self):
        """Resolve the mirror flags against their environment variables.

        The resolved package-index, npm-registry, Node and Maven settings are
        handed to every tool the publish starts (npm for the UI, pip and uv for the
        SAM builds, ``uv tool run`` for the linters, the image build) through
        :meth:`tool_environment`, so they all use the same mirrors; this process's
        environment is not changed. The BuildKit image the ``idp-publish`` builder
        is created from is the pinned one in ``images/base-images.lock.json``
        unless a flag or ``BUILDKIT_IMAGE`` says otherwise, after any registry
        mirror, and is handed on the same way, as ``BUILDKIT_IMAGE``.
        """
        try:
            self.mirror_settings = image_settings.MirrorSettings.from_sources(
                self.mirror_flags
            )
            lock = image_settings.load_lock(Path.cwd())
        except image_settings.SettingsError as e:
            self.console.print(f"[red]Error: {e}[/red]")
            sys.exit(1)
        self.tool_variables.update(self.mirror_settings.tool_environment())
        self.tool_variables["BUILDKIT_IMAGE"] = image_settings.buildkit_reference(
            self.mirror_settings, lock
        )

    #: Set to 1 (or true/yes) to leave the dockerfile-recipe images out of the build.
    SKIP_DOCKERFILE_IMAGES_VARIABLE = image_publish.SKIP_DOCKERFILE_IMAGES_VARIABLE

    def _buildable_image_specs(self, specs, environ=None):
        """``specs`` without the dockerfile-recipe images when they are left out.

        Those images (the decision-model decider and the Test Set Generator's
        AgentCore container) run their Dockerfiles' arm64 steps. The engine decides
        where those run (``idp_sdk/_core/images/remote.py``): natively on an arm64
        host, under QEMU for an image declared safe there, or otherwise in the remote
        arm64 builder in this account; when none of those is allowed it refuses,
        and the publish fails. They are left out only on request, when
        ``IDP_SKIP_DOCKERFILE_IMAGES`` is set; the warning names them, and
        ``self.images_left_out`` records their keys, because the extensions that use
        them cannot be deployed from this publish.
        """
        from .images import recipes

        environ = os.environ if environ is None else environ
        self.images_left_out = []
        left_out = [s for s in specs if s.recipe in recipes.DOCKERFILE_RECIPES]
        if not left_out:
            return specs
        if not image_publish.dockerfile_images_skipped(environ):
            return specs
        reason = f"{self.SKIP_DOCKERFILE_IMAGES_VARIABLE} is set"
        self.images_left_out = [s.key for s in left_out]
        self.console.print(
            "[yellow]Warning: not building "
            + ", ".join(self.images_left_out)
            + f" ({reason}); the extensions that use them cannot be deployed from "
            "this publish[/yellow]"
        )
        return [s for s in specs if s.recipe not in recipes.DOCKERFILE_RECIPES]

    def main_package_command(self, template: str) -> list:
        """``sam package`` of the main template, run from ``.aws-sam/build``.

        Like the pattern stacks' (see ``build_and_package_template``), a main template
        that declares a container-image function gets a placeholder
        ``--image-repository``: ``sam package`` refuses such a template without one,
        although it builds and pushes nothing for it (the publish builds the images
        itself, and the functions name them by the digest token). ``sam package``
        uploads with its own client, so the bucket's owner is confirmed first.
        """
        self.confirm_bucket_owner_before_external_upload("sam package")
        cmd = [
            "sam",
            "package",
            "--template-file",
            template,
            "--output-template-file",
            "../../.aws-sam/idp-main.yaml",
            "--s3-bucket",
            self.bucket,
            "--s3-prefix",
            self.prefix_and_version,
        ]
        if declares_container_image_function(template):
            cmd += [
                "--image-repository",
                f"{self.account_id}.dkr.ecr.{self.region}.amazonaws.com/placeholder",
            ]
        return cmd

    def _remote_arm64_builder(self, mode):
        """The CodeBuild remote arm64 builder for this account, Region and bucket.

        Constructing it calls no AWS API: its project, role and log group are
        created (or found and reused) only when an image first needs it. ``None``
        when the mode forbids it or the publish has no bucket.
        """
        from .remote_arm64_builder import publish_remote_builder

        return publish_remote_builder(
            mode,
            getattr(self, "region", ""),
            getattr(self, "bucket", None),
            getattr(self, "expected_bucket_owner", None),
        )

    def _print_remote_progress(self, line):
        """A remote build's progress and log lines, always shown: it can take an hour."""
        self.console.print(line, markup=False, highlight=False)
        # A publish whose output goes to a file or a CI log would otherwise hold
        # these lines in a block buffer for the length of the build.
        self.console.file.flush()

    def build_container_images(self):
        """Build every digest-form image the templates name into the local layout.

        The layout is ``.aws-sam/images/oci`` (``oci-layout``, ``index.json``,
        ``blobs/sha256/`` and ``images.json``). With no digest-form image in the
        templates it is written with an empty image list and nothing runs Docker.
        See ``idp_sdk/_core/images/engine.py``.
        """
        from .images import (
            BuildError,
            BuildOptions,
            SettingsError,
            build_images,
            remote,
        )

        try:
            specs = self.publish_image_specs()
            # The mode and the builder matter only to a dockerfile-recipe image, so
            # neither a bad setting nor the builder's construction can fail a publish
            # that builds none (for example one with IDP_SKIP_DOCKERFILE_IMAGES=1).
            from .images import recipes

            if any(s.recipe in recipes.DOCKERFILE_RECIPES for s in specs):
                mode = remote.resolve_mode(self.remote_arm64_builder)
                remote_builder = self._remote_arm64_builder(mode)
            else:
                mode, remote_builder = remote.DEFAULT_MODE, None
            self.console.print(
                f"[bold cyan]Building {len(specs)} container images (arm64, into "
                f"{IMAGE_LAYOUT_DIR})[/bold cyan]"
            )
            report = build_images(
                specs,
                BuildOptions(
                    source_dir=Path.cwd(),
                    work_dir=Path(IMAGE_WORK_DIR),
                    store_dir=Path(IMAGE_LAYOUT_DIR),
                    settings=self.mirror_settings
                    or image_settings.MirrorSettings.from_sources(),
                    builder=PUBLISH_BUILDER,
                    jobs=getattr(self, "max_workers", None),
                    # Keep a left-out image's blobs: the next full publish reuses it.
                    prune=not getattr(self, "images_left_out", []),
                    log=self.log_verbose,
                    remote_arm64_builder=mode,
                    remote_builder=remote_builder,
                    remote_unavailable=remote.remote_unavailable_reason(mode),
                    progress=self._print_remote_progress,
                ),
            )
        except (BuildError, SettingsError, ValueError) as e:
            raise Exception(f"Container image build failed: {e}") from None
        self.image_build_report = report
        self.image_digests = image_publish.image_digests(report.records)
        self.console.print(
            f"[green]✅ {len(report.records)} images ({len(report.built)} built, "
            f"{len(report.cached)} from cache), layout "
            f"{report.store_bytes / 1e6:.1f} MB[/green]"
        )
        return report

    def publish_image_specs(self):
        """The images this publish needs: the inventory, narrowed as the build is.

        Without images of templates the publish does not upload, without the
        dockerfile-recipe images when ``IDP_SKIP_DOCKERFILE_IMAGES`` leaves them
        out, and without the images of an extension that leaves out. Sets
        ``images_left_out`` and ``extensions_left_out`` as it goes, which the
        extension stage reads. The image build and a prebuilt layout's check both
        use it, so they cannot disagree about the set.
        """
        from .images import specs_from_inventory

        self.image_specs = self._without_left_out_extensions(
            self._buildable_image_specs(
                self._published_image_specs(specs_from_inventory(Path.cwd()))
            )
        )
        return self.image_specs

    def read_prebuilt_images_setting(self, environ=None):
        """Read ``IDP_PREBUILT_IMAGES``: the prebuilt layout to publish from, or None."""
        from . import prebuilt_images

        layout = prebuilt_images.requested_layout(
            os.environ if environ is None else environ
        )
        self.prebuilt_images = layout.resolve() if layout is not None else None
        if self.prebuilt_images is not None:
            self.console.print(
                f"[cyan]{prebuilt_images.PREBUILT_IMAGES_VARIABLE} is set: publishing "
                f"the prebuilt image layout at {self.prebuilt_images}, building no "
                "image and not checking Docker[/cyan]"
            )
        return self.prebuilt_images

    def verify_prebuilt_image_layout(self, layout):
        """The records of a prebuilt layout, once it matches what this publish needs.

        Raises ``PrebuiltImagesError`` naming every mismatch; see
        ``prebuilt_images.verify_layout``. Nothing is rebuilt instead.
        """
        from . import prebuilt_images

        try:
            specs = self.publish_image_specs()
        except ValueError as e:
            raise prebuilt_images.PrebuiltImagesError(str(e)) from None
        return prebuilt_images.verify_layout(
            Path(layout),
            specs,
            Path.cwd(),
            skip_dockerfile_images=image_publish.dockerfile_images_skipped(os.environ),
        )

    def use_prebuilt_images(self):
        """Publish from the ``IDP_PREBUILT_IMAGES`` layout instead of building one."""
        from . import prebuilt_images

        layout = self.prebuilt_images
        try:
            records = self.verify_prebuilt_image_layout(layout)
        except prebuilt_images.PrebuiltImagesError as e:
            self.fatal_error = str(e)
            raise Exception(str(e)) from None
        self.image_layout_dir = str(layout)
        self.image_work_dir = str(prebuilt_images.work_dir_for(Path(layout)))
        self.image_digests = image_publish.image_digests(records)
        self.console.print(
            f"[green]✅ {len(records)} images from the prebuilt layout {layout} "
            f"({prebuilt_images.layout_bytes(layout) / 1e6:.1f} MB), each matching "
            "this checkout[/green]"
        )
        missing = prebuilt_images.missing_scan_inputs(Path(self.image_work_dir))
        if missing:
            # Not a refusal: a layout with no jar or Terraform image needs neither.
            # What the scan then cannot identify is reported by the notice step, and
            # a strict publish fails on it.
            self.console.print(
                "[yellow]⚠️  The third-party scan's build cache is not beside the "
                f"prebuilt layout ({', '.join(missing)} missing under "
                f"{self.image_work_dir}); a jar or Terraform component the scan then "
                "cannot identify is reported by the notice step[/yellow]"
            )
        return records

    def build_prebuilt_image_layout(self):
        """Build the layout a publish with ``IDP_PREBUILT_IMAGES`` reads, and stop.

        Needs Docker, buildx and the publish builder, and calls no AWS API. The
        images are the ones this checkout's publish would build, into the publish's
        own layout directory, and the provenance file the publishing host checks is
        written beside ``images.json``. Returns the provenance file's path.
        """
        from . import prebuilt_images

        self.apply_mirror_settings()
        if not shutil.which("docker"):
            self._toolchain_failure("docker is required but not installed")
        self._check_image_builder()
        self.build_container_images()
        return prebuilt_images.write_provenance(
            Path(IMAGE_LAYOUT_DIR),
            self.image_specs,
            Path.cwd(),
            skip_dockerfile_images=image_publish.dockerfile_images_skipped(os.environ),
        )

    def published_template_scopes(self):
        """The templates this publish uploads, as the inventory names them.

        The root template and every stack it deploys, and the template of every
        bundled extension in ``config_library/extensions-oss.yaml``. An image whose
        functions are in none of these (the extension scaffold in
        ``feature-platform/feature-template``, an extension not in the list) would
        be built and uploaded for nothing, and no template would name its digest.
        """
        from .images.inventory import load_inventory_module

        module = load_inventory_module(Path.cwd())
        scopes = set(module.root_stack_templates(Path.cwd().resolve()))
        for feature_dir in self._bundled_feature_dirs():
            scopes.add(f"{Path(feature_dir).as_posix().rstrip('/')}/template.yaml")
        return scopes

    def _published_image_specs(self, specs):
        """``specs`` without the images no published template uses.

        A spec that records no template is kept: nothing says it is unused.
        """
        if not any(s.stacks for s in specs):
            return list(specs)
        scopes = self.published_template_scopes()

        def used(spec):
            return not spec.stacks or bool(set(spec.stacks) & scopes)

        kept = [s for s in specs if used(s)]
        dropped = sorted(s.key for s in specs if not used(s))
        if dropped:
            self.log_verbose(
                "Not building images of templates this publish does not upload: "
                + ", ".join(dropped)
            )
        return kept

    def _without_left_out_extensions(self, specs):
        """``specs`` without the images of an extension that is left out.

        See ``extensions_missing_images``: an extension one of whose images is left
        out is not published at all, so its other images are not built either.
        """
        feature_dirs = [Path(d) for d in self._bundled_feature_dirs()]
        missing = self.extensions_missing_images(feature_dirs)
        self.extensions_left_out = sorted(Path(d).name for d in missing)
        if not missing:
            return specs
        self.console.print(
            "[yellow]Warning: leaving these extensions out of the catalog, because "
            "their images were left out of this publish: "
            + "; ".join(
                f"{Path(d).name} ({', '.join(keys)})"
                for d, keys in sorted(missing.items())
            )
            + "[/yellow]"
        )
        return [
            s for s in specs if s.key.split("/", 1)[0] not in self.extensions_left_out
        ]

    def publish_image_layout(self):
        """Put the images where a stack's image bootstrap reads them.

        The layout goes to ``<prefix>/<version>/images/``: every blob not already
        there, then the image list under its content-addressed key and as
        ``images.json`` (see ``image_publish.upload_layout``). With
        ``--ecr-repository`` the images are pushed to that repository instead, byte
        for byte (``oci_ecr.copy_layout``), and only ``images.json`` and the image
        manifests go to S3: a stack deployed with ``ExternalImageRepositoryUri``
        verifies its images from those and copies nothing. The push runs before
        any template is uploaded, so a failed push leaves no published template
        naming images that are not there.
        """
        layout = Path(self.image_layout_dir)
        records = image_publish.read_records(layout)
        self.image_digests = image_publish.image_digests(records)
        if not records:
            self.console.print(
                "[yellow]No container images to publish; the stack's image "
                "bootstrap will copy nothing[/yellow]"
            )
            self.layout_upload = None
            return None
        if self.ecr_repository:
            self.image_push = self.push_images_to_ecr(layout)
        transfer = image_publish.layout_transfer_config()
        what = (
            "images.json and the image manifests"
            if self.ecr_repository
            else "the image layout"
        )
        self.console.print(
            f"[cyan]Uploading {what} to "
            f"s3://{self.bucket}/{image_publish.layout_prefix(self.prefix_and_version)}/"
            "[/cyan]"
        )
        try:
            result = image_publish.upload_layout(
                self.s3_client,
                self.bucket,
                self.prefix_and_version,
                layout,
                manifests_only=bool(self.ecr_repository),
                transfer_config=transfer,
                log=self.log_verbose,
            )
        except (image_publish.ImagePublishError, ClientError, BotoCoreError) as e:
            raise Exception(f"Uploading the image layout failed: {e}") from None
        self.layout_upload = result
        self.console.print(f"[green]✅ Image layout: {result.summary()}[/green]")
        return result

    def add_third_party_notices_to_images(self):
        """Read the built layout and put each image's own notice inside it.

        Every image gets a last layer holding ``/usr/share/doc/idp/THIRD-PARTY-LICENSES.txt``,
        the notice of that image's components (``third_party.add_notices_to_images``),
        so a copy of the image carries its notice. Every digest changes, so this
        runs before the layout is uploaded and before any digest is stamped; the
        layer is deterministic, so an unchanged rebuild keeps its digests. The scan
        it makes is kept for the release's notice. The scan and the refusal of what
        no image may hold (an AGPL component, a JavaScript package manager) always
        run; with the notice turned off only the notice layers are not added.
        """
        try:
            enabled = third_party.publishing.notice_enabled(
                self.third_party_notice_mode, os.environ
            )
        except third_party.publishing.NoticeError as e:
            raise Exception(str(e)) from None
        layout = Path(self.image_layout_dir)
        if not (layout / image_publish.IMAGES_MANIFEST).is_file():
            return None
        found = third_party.scan_built_images(
            layout,
            Path(self.image_work_dir),
            repo_root=Path("."),
            log=self.log_verbose,
        )
        if found is None:
            return None
        # What no published image may hold is refused whether or not the notice is
        # generated, and before anything is uploaded.
        try:
            third_party.refuse_forbidden_in_images(found)
        except third_party.publishing.NoticeError as e:
            raise Exception(f"The images cannot be published: {e}") from None
        if not enabled:
            return None
        changed = third_party.add_notices_to_images(
            layout,
            found,
            version=self.version,
            first_party_address=third_party.notice.ACCELERATOR_ADDRESS,
        )
        # The layers rewrite images.json, so the release notice names the one that
        # is uploaded, not the one the scan read.
        found = dataclasses.replace(
            found,
            manifest_sha256=hashlib.sha256(
                (layout / image_publish.IMAGES_MANIFEST).read_bytes()
            ).hexdigest(),
        )
        self.third_party_images_found = found
        self.console.print(
            f"[green]✅ Third-party notice added to {len(changed)} images at "
            f"/{third_party.IMAGE_NOTICE_PATH}[/green]"
        )
        return found

    def start_third_party_scan(self):
        """Start reading the image layout for the third-party notice, in parallel.

        Returns ``(future, executor)``; the future's result is what
        ``third_party.scan_built_images`` read (``None`` with no layout). The layer scans
        are cached by layer digest under the image engine's cache, so a re-run
        reads only the layers it has not read before.
        """
        try:
            if not third_party.publishing.notice_enabled(
                self.third_party_notice_mode, os.environ
            ):
                return None, None
        except third_party.publishing.NoticeError as e:
            raise Exception(str(e)) from None
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        found = getattr(self, "third_party_images_found", None)
        if found is not None:
            # Already read for the images' own notices.
            future = executor.submit(lambda: found)
            return future, executor
        future = executor.submit(
            third_party.scan_built_images,
            Path(self.image_layout_dir),
            Path(self.image_work_dir),
            repo_root=Path("."),
            log=self.log_verbose,
        )
        return future, executor

    def web_ui_sources_list(self):
        """The web UI group's list of sources (``SOURCES.txt``'s rendering), which
        backs the notice's claim for the bundle's components; '' when this publish
        does not publish the sources."""
        if self.sources_mode == "off":
            return ""
        try:
            spec = third_party_sources.load_spec(Path.cwd())
        except third_party_sources.SourcesError:
            return ""
        group = spec.web_ui_group
        return third_party_sources.render_notice(spec, group) if group else ""

    @staticmethod
    def _web_ui_inventory(ui_bundle):
        """The web UI bundle's inventory, or None when the bundle has none to read."""
        try:
            return webui_bundle.ui_inventory(ui_bundle)
        except (webui_bundle.BundleError, OSError, ValueError, AttributeError):
            # Nothing to read (no module graph); the sources step checked the images.
            return None

    def third_party_notice_keys(self):
        """The release keys of the notice and the inventory, beside ``images/``."""
        return third_party.publishing.notice_keys(self.prefix_and_version)

    def publish_third_party_notices(self, scan_future, ui_bundle):
        """Generate and upload the release's third-party notice; ``(notice, ui_bundle)``.

        ``THIRD-PARTY-LICENSES.txt`` and ``third-party-inventory.json`` are generated
        from the image layout and the web UI bundle (``idp_sdk/_core/third_party``),
        kept under ``.aws-sam/third-party/``, and uploaded to ``<prefix>/<version>/``
        beside ``images/``, where the public release's ACL pass reaches them
        (``third_party.publishing``, which ``idp-feature-cli publish`` uses too). The
        web UI bundle already carries its own ``THIRD-PARTY-LICENSES.txt``, which its
        build writes, so it is returned as it is. With the notice turned off
        (``--third-party-notice off``) nothing is generated.

        Every blocker (a component whose licence or licence text is missing) is
        printed. In strict mode (``IDP_THIRD_PARTY_NOTICE_STRICT=1``, and the default
        for a public publish) a blocker, or anything the notice could not read, fails
        the publish here: after the image layout, the configuration library and the
        artifacts ``sam package`` uploads are in the bucket, and before the notice,
        the web UI bundle, the templates and the version pointer are uploaded. An AGPL component fails it in any mode.
        """
        publishing = third_party.publishing
        try:
            enabled = publishing.notice_enabled(
                self.third_party_notice_mode, os.environ
            )
        except publishing.NoticeError as e:
            raise Exception(str(e)) from None
        if not enabled:
            self.console.print(
                "[yellow]Third-party notice not generated (--third-party-notice off)"
                "[/yellow]"
            )
            self.check_web_ui_sources(self._web_ui_inventory(ui_bundle))
            return None, ui_bundle
        try:
            images_found = scan_future.result()
            ui = webui_bundle.ui_inventory(ui_bundle)
            self.check_web_ui_sources(ui)
            notice = third_party.release_notice(
                version=self.version,
                images_found=images_found,
                ui=ui,
                web_ui_bundle=ui_bundle.bundle_id,
                first_party_address=third_party.notice.ACCELERATOR_ADDRESS,
            )
            web_ui_sources = self.web_ui_sources_list()
            if web_ui_sources:
                notice.sources_lists[third_party.notice.WEB_UI_SOURCES] = web_ui_sources
            publishing.refuse_forbidden(notice)
            publishing.refuse_blockers(
                notice,
                os.environ,
                lambda line: self.console.print(line, style="yellow", markup=False),
                public=self.public,
            )
            uploaded = publishing.upload(
                self.s3_client,
                self.bucket,
                self.prefix_and_version,
                notice,
                Path(".aws-sam") / "third-party",
            )
        except (
            publishing.NoticeError,
            webui_bundle.BundleError,
            OSError,
            ValueError,
        ) as e:
            raise Exception(f"The third-party notice was not published: {e}") from None
        self.third_party_notice_published = True
        self.console.print(
            f"[green]✅ Third-party notice: {len(notice.entries)} components listed, "
            f"{len(notice.blockers)} blockers; "
            + (f"uploaded {', '.join(uploaded)}" if uploaded else "unchanged")
            + "[/green]"
        )
        return notice, ui_bundle

    def publish_third_party_sources(self):
        """Check the built images and publish their third-party sources under ``sources/``.

        On for every publish unless ``--third-party-sources off``. Every image of the
        layout is checked against ``third-party-sources.json`` (``sources.detect``):
        a component the spec does not list for the image's base, or a licence file or
        ``SOURCES.txt`` the image lacks, fails the publish before any image is
        uploaded. Every component of the images' third-party inventory in the class
        whose source a release publishes (a runtime no package manager installed, or
        a component outside the distribution's package manager under a copyleft or
        dual licence) must be covered by a package of the spec too. Then each
        listed source the images hold, and each of the web UI group's, is fetched,
        checked against its pinned SHA-256 and uploaded once to
        ``<prefix>/<version>/sources/`` with ``SOURCES-MANIFEST.json``; what the
        images of a bundled extension's own group hold goes to that extension's
        ``<prefix>/extensions/<id>/<version>/sources/`` instead. The public ACL pass
        covers both like the images. A file already there with other bytes is never
        replaced. The web UI's components are checked against the spec when its
        inventory is read (``check_web_ui_sources``).
        """
        if self.sources_mode == "off":
            self.console.print(
                "[yellow]Third-party sources not checked or published "
                "(--third-party-sources off); a release publish must publish them"
                "[/yellow]"
            )
            return None
        layout = Path(self.image_layout_dir)
        if not (layout.is_dir() and image_publish.read_records(layout)):
            return None
        self.console.print(
            "[cyan]Checking and publishing third-party sources...[/cyan]"
        )
        found = getattr(self, "third_party_images_found", None)
        self.check_web_ui_lockfile_sources()
        try:
            uploads = third_party_sources.release.publish_all_sources(
                self.s3_client,
                self.bucket,
                self.prefix_and_version,
                Path.cwd(),
                [layout],
                Path(SOURCES_CACHE_DIR),
                self.version,
                log=self.log_verbose,
                extensions=self.extension_source_targets(),
                web_ui=True,
                components=found.inventory.components if found else None,
                work_dir=Path(self.image_work_dir),
            )
        except (third_party_sources.SourcesError, ClientError, BotoCoreError) as e:
            raise Exception(f"Third-party sources: {e}") from None
        result = uploads.release
        self.sources_upload = result
        self.extension_sources_uploads = list(uploads.extensions)
        if result is not None:
            self.console.print(
                f"[green]✅ Third-party sources: {result.summary()}[/green]"
            )
        for upload in uploads.extensions:
            self.console.print(
                f"[green]✅ Third-party sources ({upload.manifest_key.rsplit('/', 2)[0]}): "
                f"{upload.summary()}[/green]"
            )
        return result

    def extension_source_targets(self):
        """The bundled extensions whose own ``sources/`` this publish writes: each
        one's image key scope (its directory name), featureId and
        ``<prefix>/extensions/<featureId>/<version>``, from its ``feature.yaml``."""
        targets = []
        left_out = set(getattr(self, "extensions_left_out", None) or [])
        for directory in self._bundled_feature_dirs():
            manifest = Path(directory) / "feature.yaml"
            if Path(directory).name in left_out or not manifest.is_file():
                continue
            data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
            feature_id, version = data.get("featureId"), data.get("version")
            if feature_id and version:
                targets.append(
                    third_party_sources.release.ExtensionTarget(
                        Path(directory).name,
                        str(feature_id),
                        f"{self.prefix}/extensions/{feature_id}/{version}",
                    )
                )
        return targets

    def check_web_ui_lockfile_sources(self):
        """Before any source is uploaded, check the web UI's lockfile against the
        spec's web UI group: every production package in the class whose source a
        release publishes is covered, and every package of the group is there.

        The lockfile lists at least what the bundle holds (``webui.lockfile_inventory``),
        so this needs no built bundle; ``check_web_ui_sources`` confirms the result
        against the bundle's own module graph when the notice is generated.
        """
        lockfile = Path("src/ui/package-lock.json")
        if not lockfile.is_file() or not Path(third_party_sources.SPEC_FILE).is_file():
            return
        components, _texts = third_party.webui.lockfile_inventory(
            lockfile.parent, bundle="the web UI", registry_ui_dir=lockfile.parent
        )
        for component in components:
            component.web_ui = True
        self.check_web_ui_sources(SimpleNamespace(components=components))

    def check_web_ui_sources(self, ui):
        """Fail unless every component of the web UI bundle (``ui``, its inventory) in
        the class whose source a release publishes is covered by the spec's web UI
        group, and every package of that group is in the bundle."""
        if (
            self.sources_mode == "off"
            or ui is None
            or not (Path.cwd() / third_party_sources.SPEC_FILE).is_file()
        ):
            return
        try:
            spec = third_party_sources.load_spec(Path.cwd())
        except third_party_sources.SourcesError as e:
            raise Exception(f"Third-party sources: {e}") from None
        problems = third_party_sources.release.check_web_ui(spec, ui.components)
        if problems:
            raise Exception(
                f"Third-party sources: {len(problems)} problem(s) with the web UI "
                "bundle's third-party sources:\n  " + "\n  ".join(problems)
            )

    def push_images_to_ecr(self, layout):
        """Push every image of ``layout`` to ``--ecr-repository``; the copy's result."""
        from . import oci_ecr

        self.console.print(
            f"[cyan]Pushing {len(self.image_digests)} images to "
            f"{self.ecr_repository}[/cyan]"
        )
        try:
            result = oci_ecr.copy_layout(
                oci_ecr.DirSource(str(layout)),
                self.ecr_repository,
                expected_region=self.region,
                ecr_client=oci_ecr.default_ecr_client(self.region),
            )
        except oci_ecr.OciEcrError as e:
            self.fatal_error = f"Pushing images to {self.ecr_repository} failed: {e}"
            raise Exception(self.fatal_error) from None
        self.console.print(
            f"[green]✅ Pushed to {self.ecr_repository}: {result.blobs_uploaded} of "
            f"{result.blobs_total} blobs uploaded, {result.images_put} images put, "
            f"{result.images_present} already present[/green]"
        )
        return result

    def stamp_image_digests(self, text, where, scope=None):
        """``text`` with its image digest tokens resolved; records which it used."""
        try:
            stamped, used = image_publish.stamp_image_digests(
                text, self.image_digests, scope=scope, where=where
            )
        except image_publish.ImagePublishError as e:
            raise Exception(str(e)) from None
        self.stamped_image_keys.update(used)
        return stamped

    def refuse_unresolved_tokens(self, text, where):
        """Fail the publish, naming them, when ``text`` still holds a publish token."""
        try:
            image_publish.refuse_unresolved_tokens(text, where)
        except image_publish.UnresolvedTokenError as e:
            raise Exception(str(e)) from None

    def extensions_missing_images(self, feature_dirs):
        """``{feature directory: [image keys]}`` for extensions missing an image.

        An extension's images are keyed ``<directory name>/<key>``. One whose image
        this publish left out (``IDP_SKIP_DOCKERFILE_IMAGES``) cannot be stamped, so
        its template could only be published with a digest token in it, and every
        install from the catalog would fail at the first function CloudFormation
        creates. Such an extension is left out of the catalog and not uploaded
        (``build_and_upload_sample_features``). This is the one place that
        decides; an extension stack that can obtain its images some other way
        changes the answer here.
        """
        missing = {}
        for feature_dir in feature_dirs:
            name = Path(feature_dir).name
            keys = sorted(k for k in self.images_left_out if k.split("/", 1)[0] == name)
            if keys:
                missing[str(feature_dir)] = keys
        return missing

    def check_every_image_is_stamped(self, main_rebuilt):
        """Fail when an image this publish built is named by no uploaded template.

        The inventory derives the image set from the templates, so an unused image
        means a template changed between the build and the stamping, or a stamping
        step was skipped. A main template that was not rebuilt this run was stamped
        when it was, so its images are not expected here.
        """
        expected = set(self.image_digests)
        if not main_rebuilt:
            expected = {k for k in expected if "/" in k}
        unused = image_publish.unused_images(
            {k: self.image_digests[k] for k in expected}, self.stamped_image_keys
        )
        if unused:
            raise Exception(
                "These images were built but no uploaded template names them: "
                + ", ".join(unused)
            )

    def setup_environment(self):
        """Set up the publish's clients and derived values.

        The Region reaches every client here as ``region_name`` and every tool
        the publish runs through :meth:`tool_environment`; this process's own
        environment is not changed, so one process can publish to several
        Regions, or publish and do other work, without one Region leaking into
        the other.
        """
        # Initialize AWS clients
        self.s3_client = boto3.client("s3", region_name=self.region)
        self.cf_client = boto3.client("cloudformation", region_name=self.region)

        # Read version
        try:
            with open("./VERSION", "r") as f:
                self.version = f.read().strip()
        except FileNotFoundError:
            self.console.print("[red]Error: VERSION file not found[/red]")
            sys.exit(1)

        self.prefix_and_version = f"{self.prefix}/{self.version}"
        self.bucket = f"{self.bucket_basename}-{self.region}"

        # Set UDOP model path based on region
        self.public_sample_udop_model = f"s3://aws-ml-blog-{self.region}/artifacts/genai-idp/udop-finetuning/rvl-cdip/model.tar.gz"

    def check_prerequisites(self):
        """Check for required commands and versions"""
        # Check required commands
        required_commands = ["aws", "sam", "uv"]
        for cmd in required_commands:
            if not shutil.which(cmd):
                self.console.print(
                    f"[red]Error: {cmd} is required but not installed[/red]"
                )
                sys.exit(1)

        # Check SAM version
        try:
            result = subprocess.run(
                ["sam", "--version"],
                capture_output=True,
                text=True,
                check=True,
                env=self.tool_environment(),
            )
            sam_version = result.stdout.split()[3]  # Extract version from output
            min_sam_version = "1.129.0"
            if self.version_compare(sam_version, min_sam_version) < 0:
                self.console.print(
                    f"[red]Error: sam version >= {min_sam_version} is required. (Installed version is {sam_version})[/red]"
                )
                self.console.print(
                    "[yellow]Install: https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/manage-sam-cli-versions.html[/yellow]"
                )
                sys.exit(1)
        except subprocess.CalledProcessError:
            self.console.print("[red]Error: Could not determine SAM version[/red]")
            sys.exit(1)

        # Check Python version
        python_version = f"{sys.version_info.major}.{sys.version_info.minor}"
        min_python_version = "3.12"
        if self.version_compare(python_version, min_python_version) < 0:
            self.console.print(
                f"[red]Error: Python version >= {min_python_version} is required. (Installed version is {python_version})[/red]"
            )
            sys.exit(1)

        if self.prebuilt_images is None:
            self._check_build_toolchain()
        else:
            self._check_toolchain_for_prebuilt_images()
        self._export_build_python()

    def _toolchain_failure(self, message: str) -> NoReturn:
        """Stop the publish naming what is missing, and how to see the whole toolchain."""
        self.console.print(f"[red]Error: {message}[/red]")
        self.console.print(
            "[yellow]From a checkout, `make check-build-tools` reports every tool "
            "publishing needs with the install command for this host, and "
            "`make setup-build-tools` installs what it can.[/yellow]"
        )
        sys.exit(1)

    def _run_tool(self, command, timeout=120):
        """Run ``command``; ``None`` when it cannot be run at all or times out."""
        try:
            return subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=timeout,
                env=self.tool_environment(),
            )
        except (OSError, subprocess.SubprocessError):
            return None

    def _check_build_toolchain(self):
        """Docker with a reachable daemon, buildx, the publish builder, Node and npm.

        Publishing builds container images with BuildKit through a docker-container
        builder named ``idp-publish``, created here when it is missing (from
        ``BUILDKIT_IMAGE`` when that is set, so a registry mirror can supply it), and
        builds the web UI with Node. Each missing piece stops the publish before any
        work starts, naming the piece.
        """
        for command in ("docker", "node", "npm"):
            if not shutil.which(command):
                self._toolchain_failure(f"{command} is required but not installed")
        buildkit = self._check_image_builder()
        node_version = self._check_node_version()
        self.console.print(
            f"[dim]Build toolchain: builder {PUBLISH_BUILDER} (BuildKit {buildkit}), "
            f"Node {node_version}[/dim]"
        )

    def _check_toolchain_for_prebuilt_images(self):
        """Node and npm only: a prebuilt image layout needs no Docker here.

        The web UI is still built, so Node is checked as ``_check_build_toolchain``
        checks it; Docker, buildx and the builder are not checked at all.
        """
        for command in ("node", "npm"):
            if not shutil.which(command):
                self._toolchain_failure(f"{command} is required but not installed")
        node_version = self._check_node_version()
        self.console.print(
            f"[dim]Build toolchain: Node {node_version}; images from the prebuilt "
            "layout, so Docker is not checked[/dim]"
        )

    def _check_image_builder(self):
        """A reachable daemon, buildx and the publish builder; its BuildKit version."""
        info = self._run_tool(["docker", "info"])
        if info is None or info.returncode != 0:
            detail = (info.stderr or "").strip().splitlines()[-1:] if info else []
            self._toolchain_failure(
                "Docker is installed but its daemon is not reachable"
                + (f": {detail[0]}" if detail else "")
            )

        buildx = self._run_tool(["docker", "buildx", "version"])
        if buildx is None or buildx.returncode != 0:
            self._toolchain_failure("the docker buildx plugin is required")

        exists = self._run_tool(["docker", "buildx", "inspect", PUBLISH_BUILDER])
        if exists is None or exists.returncode != 0:
            create = [
                "docker",
                "buildx",
                "create",
                "--name",
                PUBLISH_BUILDER,
                "--driver",
                "docker-container",
            ]
            buildkit_image = self.tool_environment().get("BUILDKIT_IMAGE")
            if buildkit_image:
                create += ["--driver-opt", f"image={buildkit_image}"]
            self.console.print(
                f"[dim]Creating the docker-container builder {PUBLISH_BUILDER}[/dim]"
            )
            created = self._run_tool(create)
            if created is None or created.returncode != 0:
                # A concurrent publish may have created it between the two calls.
                again = self._run_tool(["docker", "buildx", "inspect", PUBLISH_BUILDER])
                created = again if again is not None and again.returncode == 0 else None
            if created is None:
                self._toolchain_failure(
                    f"could not create the docker-container builder {PUBLISH_BUILDER}"
                )

        # --bootstrap starts the BuildKit container, which is what reports its version.
        # It can return before that container's buildkitd answers, with no version
        # line, so it is asked again for a short while (as the image build does).
        for attempt in range(image_engine.BUILDER_VERSION_ATTEMPTS):
            if attempt:
                time.sleep(image_engine.BUILDER_VERSION_RETRY_SECONDS)
            inspect = self._run_tool(
                ["docker", "buildx", "inspect", "--bootstrap", PUBLISH_BUILDER],
                timeout=image_engine.BUILDER_VERSION_RETRY_TIMEOUT if attempt else 600,
            )
            if inspect is None or inspect.returncode != 0:
                self._toolchain_failure(f"the builder {PUBLISH_BUILDER} did not start")
            if image_engine.buildkit_version_of(inspect.stdout):
                break
        driver = buildx_inspect_field(inspect.stdout, "Driver")
        if driver != "docker-container":
            self._toolchain_failure(
                f"the builder {PUBLISH_BUILDER} uses the {driver or 'unknown'} driver, "
                "and publishing needs the docker-container driver; remove it with "
                f"`docker buildx rm {PUBLISH_BUILDER}` and publish again"
            )
        buildkit = leading_version(
            buildx_inspect_field(inspect.stdout, "BuildKit version", "BuildKit") or ""
        )
        if buildkit is None:
            self._toolchain_failure(
                f"the builder {PUBLISH_BUILDER} did not report a BuildKit version"
            )
        if self.version_compare(buildkit, MIN_BUILDKIT_VERSION) < 0:
            self._toolchain_failure(
                f"the builder {PUBLISH_BUILDER} runs BuildKit {buildkit}, and "
                f"BuildKit >= {MIN_BUILDKIT_VERSION} is required; remove it with "
                f"`docker buildx rm {PUBLISH_BUILDER}` and publish again (set "
                "BUILDKIT_IMAGE to a newer image if you use a mirror)"
            )
        return buildkit

    def _check_node_version(self):
        """The Node version, once it is at least ``MIN_NODE_VERSION``."""
        node = self._run_tool(["node", "--version"])
        node_version = leading_version(node.stdout) if node else None
        if node_version is None:
            self._toolchain_failure("could not determine the Node version")
        if self.version_compare(node_version, MIN_NODE_VERSION) < 0:
            self._toolchain_failure(
                f"Node >= {MIN_NODE_VERSION} is required. (Installed version is "
                f"{node_version})"
            )
        return node_version

    def _export_build_python(self):
        """Hand the SAM makefile builds this interpreter, as ``PYTHON``.

        Several components build through ``BuildMethod: makefile``, and their
        recipes run ``$(PYTHON) -m pip``, defaulting to a bare ``python`` or
        ``python3``. What those resolve to on PATH is not something publishing
        has checked: on a stock host ``python3`` can be an older interpreter with
        no pip, and ``python`` may not exist at all. This interpreter has passed
        the version check above, so when it also has pip it is handed to
        ``sam build`` (which passes its environment to ``make``) through
        :meth:`tool_environment`, without changing this process's environment. A
        ``PYTHON`` already in the environment is respected.
        """
        if os.environ.get("PYTHON"):
            self.console.print(
                f"[dim]Makefile builds use PYTHON={os.environ['PYTHON']} "
                "from the environment[/dim]"
            )
            return
        try:
            has_pip = (
                subprocess.run(
                    [sys.executable, "-m", "pip", "--version"],
                    capture_output=True,
                    text=True,
                    timeout=120,
                ).returncode
                == 0
            )
        except (OSError, subprocess.SubprocessError):
            has_pip = False
        if has_pip:
            self.tool_variables["PYTHON"] = sys.executable
            self.console.print(
                f"[dim]Makefile builds use PYTHON={sys.executable}[/dim]"
            )
        else:
            self.console.print(
                f"[yellow]⚠️  {sys.executable} has no pip, so Makefile builds use "
                "`python`/`python3` from PATH; set PYTHON to a Python 3.12+ "
                "interpreter with pip if they fail.[/yellow]"
            )

    def version_compare(self, version1, version2):
        """Compare two version strings. Returns -1 if v1 < v2, 0 if equal, 1 if v1 > v2"""

        def normalize(v):
            # Handle nightly/dev builds (e.g. "dev202606120901") — treat as very high version
            parts = []
            for x in v.split("."):
                try:
                    parts.append(int(x))
                except ValueError:
                    # Non-numeric segment (e.g. nightly "dev...") — treat as 999 to pass version check
                    parts.append(999)
            return parts

        v1_parts = normalize(version1)
        v2_parts = normalize(version2)

        # Pad shorter version with zeros
        max_len = max(len(v1_parts), len(v2_parts))
        v1_parts.extend([0] * (max_len - len(v1_parts)))
        v2_parts.extend([0] * (max_len - len(v2_parts)))

        for i in range(max_len):
            if v1_parts[i] < v2_parts[i]:
                return -1
            elif v1_parts[i] > v2_parts[i]:
                return 1
        return 0

    def setup_artifacts_bucket(self, expected_owner=None):
        """Create the artifacts bucket if necessary.

        ``expected_owner`` is an account id. When given, an existing bucket of
        that name counts only if that account owns it: S3 answers 403 for a
        bucket owned by any other account, which ends the run below rather than
        uploading into it. Every later request this publisher's S3 client makes
        to the bucket then carries ``ExpectedBucketOwner`` as well.
        """
        head_args = {"Bucket": self.bucket}
        if expected_owner:
            head_args["ExpectedBucketOwner"] = expected_owner
            bind_expected_bucket_owner(self.s3_client, self.bucket, expected_owner)
        try:
            self.s3_client.head_bucket(**head_args)
            self.console.print(f"[green]Using existing bucket: {self.bucket}[/green]")
            # Additive hardening on a bucket we didn't create: ensure non-TLS
            # requests are denied. Never fatal — the operator may own the
            # bucket policy and not have granted us s3:PutBucketPolicy.
            if apply_enforce_ssl_only(
                self.s3_client, self.bucket, self.region, raise_on_error=False
            ):
                self.console.print(
                    "[green]EnforceSSLOnly bucket policy in place[/green]"
                )
            else:
                self.console.print(
                    "[yellow]Could not verify/apply the EnforceSSLOnly bucket policy "
                    "on the existing bucket — add it manually.[/yellow]"
                )
        except ClientError as e:
            error_code = e.response["Error"]["Code"]
            if error_code == "404":
                self.console.print(
                    f"[yellow]Creating s3 bucket: {self.bucket}[/yellow]"
                )
                try:
                    if self.region == "us-east-1":
                        self.s3_client.create_bucket(Bucket=self.bucket)
                    else:
                        self.s3_client.create_bucket(
                            Bucket=self.bucket,
                            CreateBucketConfiguration={
                                "LocationConstraint": self.region
                            },
                        )

                    # Enable versioning
                    self.s3_client.put_bucket_versioning(
                        Bucket=self.bucket,
                        VersioningConfiguration={"Status": "Enabled"},
                    )

                    # Deny any non-TLS request (same EnforceSSLOnly statement
                    # the CloudFormation-managed buckets carry). Fatal here —
                    # we just created the bucket, so we own its policy.
                    apply_enforce_ssl_only(self.s3_client, self.bucket, self.region)
                    self.console.print(
                        "[green]Applied EnforceSSLOnly bucket policy[/green]"
                    )
                except (ClientError, RuntimeError) as create_error:
                    self.console.print(
                        f"[red]Failed to create bucket: {create_error}[/red]"
                    )
                    sys.exit(1)
            elif expected_owner and is_forbidden(e):
                # Never fall back to another bucket name: the run stops here.
                self.fatal_error = str(BucketNotOwnedError(self.bucket, expected_owner))
                self.console.print(self.fatal_error, style="red", markup=False)
                sys.exit(1)
            else:
                self.console.print("[red]Error accessing bucket:[/red]")
                self.console.print(str(e), style="red", markup=False)
                sys.exit(1)

    def confirm_bucket_owner_before_external_upload(self, tool):
        """Confirm the bucket's owner before ``tool`` uploads to it.

        ``sam package`` and ``aws s3 sync`` upload with their own S3 clients and
        take no ``ExpectedBucketOwner``, so an owner-checked ``HeadBucket`` is
        made immediately before each invocation instead. A no-op when no
        ownership rule applies to the bucket.

        Raises:
            BucketNotOwnedError: The bucket is not owned by the expected account.
        """
        if not self.expected_bucket_owner:
            return
        try:
            confirm_bucket_owner(
                self.s3_client, self.bucket, self.expected_bucket_owner
            )
        except BucketNotOwnedError as e:
            refusal = BucketNotOwnedError(
                e.bucket, e.account_id, f"checked before running {tool}"
            )
            self.fatal_error = str(refusal)
            raise refusal from e

    def get_file_checksum(self, file_path):
        """Get SHA256 checksum of a file"""
        if not os.path.exists(file_path):
            return ""

        sha256_hash = hashlib.sha256()
        with open(file_path, "rb") as f:
            for byte_block in iter(lambda: f.read(4096), b""):
                sha256_hash.update(byte_block)
        return sha256_hash.hexdigest()

    def get_directory_checksum(self, directory):
        """Get combined checksum of all files in a directory, excluding development artifacts"""
        if not os.path.exists(directory):
            return ""

        # Define patterns to exclude from checksum calculation
        exclude_dirs = {
            "__pycache__",
            ".pytest_cache",
            ".ruff_cache",
            "build",
            "dist",
            ".aws-sam",
            "node_modules",
            ".git",
            ".vscode",
            ".idea",
            "test-reports",  # Exclude test report directories
        }

        exclude_file_patterns = {
            ".checksum",
            ".build_checksum",
            "lib/.checksum",
            ".pyc",
            ".pyo",
            ".pyd",
            ".so",
            ".egg-info",
            ".coverage",
            ".DS_Store",
            "Thumbs.db",
            "coverage.xml",  # Coverage reports
            "test-results.xml",  # Test result reports
            ".gitkeep",  # Git placeholder files
        }

        exclude_file_suffixes = (
            ".pyc",
            ".pyo",
            ".pyd",
            ".so",
            ".coverage",
            ".log",  # Log files
        )
        exclude_dir_suffixes = (".egg-info",)

        def should_exclude_dir(dir_name):
            """Check if directory should be excluded from checksum"""
            if dir_name in exclude_dirs:
                return True
            if any(dir_name.endswith(suffix) for suffix in exclude_dir_suffixes):
                return True
            # Exclude test directories for library checksum only
            if "lib" in directory and (
                dir_name == "tests" or dir_name.startswith("test_")
            ):
                return True
            return False

        def should_exclude_file(file_name):
            """Check if file should be excluded from checksum"""
            if file_name in exclude_file_patterns:
                return True
            if any(file_name.endswith(suffix) for suffix in exclude_file_suffixes):
                return True
            # Exclude test files for library checksum only
            if "lib" in directory and (
                file_name.startswith("test_")
                or file_name.endswith("_test.py")
                or file_name == "nodeids"  # pytest cache files
                or file_name == "lastfailed"  # pytest cache files
                or file_name
                in ["coverage.xml", "test-results.xml"]  # specific test report files
            ):
                return True
            return False

        checksums = []
        for root, dirs, files in os.walk(directory):
            # Filter out excluded directories in-place to prevent os.walk from descending into them
            dirs[:] = [d for d in dirs if not should_exclude_dir(d)]

            # Sort to ensure consistent ordering
            dirs.sort()
            files.sort()

            for file in files:
                if not should_exclude_file(file):
                    file_path = os.path.join(root, file)
                    if os.path.isfile(file_path):
                        checksums.append(self.get_file_checksum(file_path))

        # Combine all checksums
        combined = "".join(checksums)
        return hashlib.sha256(combined.encode()).hexdigest()

    def build_and_package_template(self, directory, force_rebuild=False):
        """Build and package a template directory with smart rebuild detection"""
        # Track build time
        build_start = time.time()

        try:
            # Container-image Lambdas are built by the image build stage
            # SAM build with SkipBuild: True just prepares template
            cmd = ["sam", "build", "--template-file", "template.yaml"]

            # Add container flag if needed
            if self.use_container_flag and self.use_container_flag.strip():
                cmd.append(self.use_container_flag)

            if self.verbose:
                cmd.append("--debug")

            sam_build_start = time.time()

            # Validate Python syntax before building
            if not self._validate_python_syntax(directory):
                raise Exception("Python syntax validation failed")

            self.log_verbose(
                f"Running SAM build command in {directory}: {' '.join(cmd)}"
            )
            # Run SAM build from the pattern directory
            success, result = self.run_subprocess_with_logging(
                cmd, f"SAM build for {directory}", directory
            )
            sam_build_time = time.time() - sam_build_start

            if not success:
                raise Exception("SAM build failed")

            # Package the template (using absolute paths)
            build_template_path = os.path.join(
                directory, ".aws-sam", "build", "template.yaml"
            )
            # Use standard packaged.yaml name
            packaged_template_path = os.path.join(
                directory, ".aws-sam", "packaged.yaml"
            )

            # sam package uploads with its own client and cannot take
            # ExpectedBucketOwner, so the owner is confirmed first.
            self.confirm_bucket_owner_before_external_upload("sam package")

            cmd = [
                "sam",
                "package",
                "--template-file",
                build_template_path,
                "--output-template-file",
                packaged_template_path,
                "--s3-bucket",
                self.bucket,
                "--s3-prefix",
                self.prefix_and_version,
            ]
            if self.verbose:
                cmd.append("--debug")

            # Patterns with container images need --image-repository even with SkipBuild: True
            # SAM package uses this to generate correct ImageUri references in the template.
            # A bundled extension that declares a container-image function needs it too:
            # sam package refuses such a template without one, even though the image is
            # built later, in the deploying account (#1656).
            if directory in [
                "patterns/unified",
                "nested/multi-doc-discovery",
            ] or declares_container_image_function(
                os.path.join(directory, "template.yaml")
            ):
                placeholder_ecr = (
                    f"{self.account_id}.dkr.ecr.{self.region}.amazonaws.com/placeholder"
                )
                cmd.extend(["--image-repository", placeholder_ecr])

            sam_package_start = time.time()
            self.log_verbose(f"Running SAM package command: {' '.join(cmd)}")
            # Run SAM package from project root (no cwd change needed)
            success, result = self.run_subprocess_with_logging(
                cmd, f"SAM package for {directory}"
            )
            sam_package_time = time.time() - sam_package_start

            if not success:
                raise Exception("SAM package failed")

            # Log S3 upload location for Lambda artifacts
            self.console.print(
                f"[dim]  📤 Lambda artifacts uploaded to s3://{self.bucket}/{self.prefix_and_version}/[/dim]"
            )

            # Log timing information
            total_time = time.time() - build_start
            pattern_name = os.path.basename(directory)
            self.console.print(
                f"[dim]  {pattern_name}: build={sam_build_time:.1f}s, package={sam_package_time:.1f}s, total={total_time:.1f}s[/dim]"
            )

        except Exception as e:
            # Delete checksum on any failure to force rebuild next time
            self._delete_checksum_file(directory)
            self.log_verbose(f"Exception in build_and_package_template: {str(e)}")
            self.log_verbose(f"Traceback: {traceback.format_exc()}")
            self.console.print(f"[red]❌ Build failed for {directory}:[/red]")
            self.console.print(str(e), style="red", markup=False)
            sys.exit(1)

        return True

    def build_components_with_smart_detection(
        self, components_needing_rebuild, component_type, max_workers=None
    ):
        """Build patterns or options with smart detection."""
        # Filter components by type
        components_to_build = []
        for item in components_needing_rebuild:
            if component_type in item["component"]:
                components_to_build.append(item["component"])

        if not components_to_build:
            self.console.print(f"[green]✅ All {component_type} are up to date[/green]")
            return True

        self.console.print(
            f"[cyan]Building {len(components_to_build)} {component_type} with {max_workers} workers...[/cyan]"
        )

        return self._build_components_concurrently(
            components_to_build, component_type, max_workers
        )

    def _build_components_concurrently(self, components, component_type, max_workers):
        """Generic method to build components concurrently with simple logging.

        Note: Progress bars removed to avoid Rich LiveDisplay conflicts when building
        categories concurrently. Simple status logging used instead.
        """
        # Use ThreadPoolExecutor for I/O bound operations (sam build/package)
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            # Submit all component build tasks
            future_to_component = {}
            for component in components:
                self.log_task("Building...", thread=component)
                future = executor.submit(
                    self.build_and_package_template, component, force_rebuild=True
                )
                future_to_component[future] = component

            # Wait for all tasks to complete and check results
            all_successful = True
            completed = 0

            for future in concurrent.futures.as_completed(future_to_component):
                component = future_to_component[future]
                completed += 1

                try:
                    success = future.result()
                    if not success:
                        self.log_error("Build failed!", thread=component)
                        all_successful = False
                    else:
                        self.log_success(
                            f"Complete ({completed}/{len(components)})",
                            thread=component,
                        )

                except Exception as e:
                    # Log detailed error information
                    error_output = (
                        f"Exception: {str(e)}\n\nTraceback:\n{traceback.format_exc()}"
                    )
                    self.log_error_details(
                        f"{component_type.title()} {component} build exception",
                        error_output,
                    )
                    self.log_error(f"Error: {str(e)[:50]}...", thread=component)
                    all_successful = False

        return all_successful

    def generate_config_file_list(self):
        """Generate list of configuration files for explicit copying"""
        config_dir = "config_library"
        file_list = []

        for root, dirs, files in os.walk(config_dir):
            for file in files:
                file_path = os.path.join(root, file)
                relative_path = os.path.relpath(file_path, config_dir)
                file_list.append(relative_path)

        return sorted(file_list)

    def _extract_function_name(self, dir_name, template_path):
        """Extract CloudFormation function name from template by matching CodeUri."""
        try:
            # This only needs to read CodeUri, so an intrinsic collapses to its
            # raw scalar: `CodeUri: !Sub '${X}/src'` yields '${X}/src', whose
            # last path segment is still the directory name being matched.
            #
            # This replaces a hand-maintained list of 16 intrinsic tags. Any tag
            # outside that list used to raise, get swallowed by the except below,
            # and silently cost this function its answer — a template using, say,
            # `!Transform` anywhere would resolve no function names at all.
            def _raw_scalar(loader, tag_suffix, node):
                if isinstance(node, yaml.ScalarNode):
                    return loader.construct_scalar(node)
                if isinstance(node, yaml.SequenceNode):
                    return loader.construct_sequence(node, deep=True)
                if isinstance(node, yaml.MappingNode):
                    return loader.construct_mapping(node, deep=True)
                return None

            # Safe: cfn_yaml builds a yaml.SafeLoader subclass, so no
            # Python-object construction is possible, and _raw_scalar returns
            # only plain scalars/sequences/mappings. See that module's docstring.
            template = load_cfn_template(template_path, make_cfn_loader(_raw_scalar))

            if not template or not isinstance(template, dict):
                raise Exception(f"Failed to parse YAML template: {template_path}")

            resources = template.get("Resources", {})
            for resource_name, resource_config in resources.items():
                if (
                    resource_config
                    and isinstance(resource_config, dict)
                    and resource_config.get("Type") == "AWS::Serverless::Function"
                ):
                    properties = resource_config.get("Properties", {})
                    if properties and isinstance(properties, dict):
                        code_uri = properties.get("CodeUri", "")
                        if isinstance(code_uri, str):
                            code_uri = code_uri.rstrip("/")
                            code_dir = (
                                code_uri.split("/")[-1] if "/" in code_uri else code_uri
                            )
                            if code_dir == dir_name:
                                return resource_name
            raise Exception(
                f"No CloudFormation function found for directory {dir_name} in template {template_path}"
            )

        except Exception as e:
            self.console.print(
                f"[yellow]⚠ Warning: Could not extract function name for {dir_name} from {template_path}:[/yellow]"
            )
            self.console.print(f"[dim]{str(e)}[/dim]")
            # Don't exit - just skip this function
            return None

    def upload_config_library(self):
        """Upload configuration library to S3 using aws s3 sync.

        Uses AWS CLI's built-in concurrency and delta sync for optimal performance.
        AWS CLI automatically skips unchanged files and uses parallel uploads.
        """
        self.log_phase("Uploading Config Library", "📂")
        config_dir = "config_library"

        if not os.path.exists(config_dir):
            self.log_warning(f"{config_dir} directory not found")
            return

        # Count files for reporting
        file_count = sum(len(files) for _, _, files in os.walk(config_dir))
        s3_dest = f"s3://{self.bucket}/{self.prefix_and_version}/config_library"

        self.log_task(f"Syncing {file_count} config files to S3...")

        # aws s3 sync uploads with its own client and takes no
        # ExpectedBucketOwner, so the owner is confirmed first.
        try:
            self.confirm_bucket_owner_before_external_upload("aws s3 sync")
        except BucketNotOwnedError as e:
            self.log_error(str(e))
            sys.exit(1)

        # Use aws s3 sync with progress spinner and timing
        cmd = [
            "aws",
            "s3",
            "sync",
            config_dir,
            s3_dest,
            "--region",
            self.region,
        ]

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            TimeElapsedColumn(),
            console=self.console,
            transient=True,
        ) as progress:
            progress.add_task("[cyan]Syncing config library to S3...", total=None)
            start = time.time()

            result = subprocess.run(
                cmd, capture_output=True, text=True, env=self.tool_environment()
            )
            elapsed = time.time() - start

        if result.returncode != 0:
            self.log_error(f"Failed to sync config library: {result.stderr}")
            sys.exit(1)

        self.log_success(
            f"Config library synced ({file_count} files in {elapsed:.1f}s)"
        )

    def start_ui_bundle_parallel(self):
        """Start building the web UI bundle in parallel with the other builds.

        Returns ``(future, executor)``; the future's result is the built
        :class:`webui_bundle.Bundle`. The UI is built once per release here and the
        stack's ``WebUIDeployment`` custom resource copies it into ``WebUIBucket``,
        so there is no build at deploy time.
        """
        if not os.path.exists(UI_DIR):
            raise Exception(
                f"{UI_DIR} is missing; the web UI bundle is built from it at publish"
            )
        ui_executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        future = ui_executor.submit(self.build_ui_bundle)
        self.console.print(
            "[cyan]🔨 Building the web UI bundle in parallel with builds...[/cyan]"
        )
        return future, ui_executor

    def _run_ui_step(self, command, cwd, env):
        """The bundle stage's runner: one npm step, output streamed to the console."""
        self.console.print(f"[cyan]Running: {' '.join(command)}[/cyan]")
        process = subprocess.run(  # nosec B603 - fixed npm argument lists, no shell
            list(command), cwd=cwd, env=dict(env), check=False
        )
        return process.returncode

    def build_ui_bundle(self):
        """Build (or reuse) the web UI bundle for this ``src/ui``."""
        # The pseudo-locale marker (src/ui/src/i18n/README.md) is read by the UI
        # build on purpose, so a bundle built with it ships the en-XA pseudo-locale.
        # It is gitignored and a developer removes it by hand after a test deploy;
        # say so here, where a forgotten one would otherwise ride into the next
        # stack unannounced. Said whether or not the bundle is rebuilt: the source
        # checksum the bundle is cached under (webui_bundle.source_checksum, which
        # hashes each file's path as well as its content) covers the marker.
        marker = os.path.join(UI_DIR, ".pseudo-locale")
        if os.path.exists(marker):
            self.console.print(
                f"[yellow]NOTE: {marker} is present, so this UI build includes the "
                f"en-XA pseudo-locale (for test stacks). Remove the marker before "
                f"publishing a production build.[/yellow]"
            )
        bundle, built = webui_bundle.build_bundle(
            Path(UI_DIR),
            Path(".aws-sam") / "webui-bundle",
            webui_bundle.source_checksum(Path(UI_DIR)),
            lint=self.lint_enabled,
            env=self.tool_environment(),
            runner=self._run_ui_step,
        )
        verb = "Built" if built else "Reusing"
        self.console.print(
            f"[green]✅ {verb} web UI bundle {bundle.bundle_id} "
            f"({bundle.files} files)[/green]"
        )
        return bundle

    def upload_ui_bundle(self, bundle):
        """Upload the bundle under the release prefix; returns its key there."""
        s3_key = f"{self.prefix_and_version}/{bundle.key}"
        try:
            self.s3_client.head_object(Bucket=self.bucket, Key=s3_key)
            self.console.print(
                f"[green]Web UI bundle already exists in S3: {bundle.key}[/green]"
            )
        except ClientError as e:
            if e.response["Error"]["Code"] != "404":
                self.console.print("[red]Error checking S3 for the UI bundle:[/red]")
                self.console.print(str(e), style="red", markup=False)
                sys.exit(1)
            try:
                self.s3_client.upload_file(str(bundle.path), self.bucket, s3_key)
                self.console.print(
                    f"[green]Uploaded web UI bundle to S3: {bundle.key}[/green]"
                )
            except ClientError as upload_error:
                self.console.print(
                    f"[red]Error uploading the UI bundle: {upload_error}[/red]"
                )
                sys.exit(1)
        return bundle.key

    def _upload_template_to_s3(self, template_path, s3_key, description):
        """Helper method to upload template to S3 with error handling.

        A template holding a non-ASCII character (see ``template_ascii``) is
        refused before anything is uploaded, like any other upload failure.
        """
        self.console.print(f"[cyan]Uploading {description} to S3: {s3_key}[/cyan]")
        try:
            check_template_file(template_path)
            image_publish.refuse_unresolved_tokens_in_file(
                Path(template_path), description
            )
            self.s3_client.upload_file(template_path, self.bucket, s3_key)
            self.console.print(f"[green]✅ {description} uploaded successfully[/green]")
        except Exception as e:
            self.console.print(f"[red]Failed to upload {description}:[/red]")
            self.console.print(str(e), style="red", markup=False)
            sys.exit(1)

    def version_pointer_key(self):
        """`<prefix>/idp-main-latest.json` — the key the Web UI update indicator reads.

        Derived in one place because two callers need to agree on it:
        `_upload_version_pointer`, which writes it, and `set_public_acls`,
        which must make it readable.
        """
        basename = self.main_template.replace(".yaml", "")  # e.g. "idp-main"
        return f"{self.prefix}/{basename}-latest.json"

    def _upload_version_pointer(self):
        """Write `<prefix>/idp-main-latest.json` to the public artifacts bucket.

        A single small pointer object the Web UI's getLatestPublishedVersion
        resolver reads (GetObject of one known key — no ListObjectsV2, so it
        works against the public release bucket). Overwritten on every publish;
        lives at the version-stripped prefix so it always names the newest
        release. `templateUrl` points at the versioned main template.

        Applies `public-read` inline when publishing publicly. Object ACLs are
        what grants anonymous read on the release buckets — measured 2026-09-18,
        credential-free GetObject against all three: this key answered 403 while
        its ACL'd sibling `idp-main.yaml` in the same prefix answered 200, so
        there is no prefix-wide anonymous-read bucket policy to fall back on.
        Without the ACL the indicator fails closed and logs at INFO, which is
        how it went unnoticed from its introduction to #962.
        """
        pointer_key = self.version_pointer_key()
        basename = self.main_template.replace(".yaml", "")
        versioned_key = f"{self.prefix}/{basename}_{self.version}.yaml"
        body = json.dumps(
            {
                "version": self.version,
                "templateUrl": (
                    f"https://s3.{self.region}.amazonaws.com/{self.bucket}/{versioned_key}"
                ),
            },
            indent=2,
        ).encode("utf-8")
        put_kwargs = {
            "Bucket": self.bucket,
            "Key": pointer_key,
            "Body": body,
            "ContentType": "application/json",
        }
        try:
            try:
                self.s3_client.put_object(
                    **put_kwargs,
                    **({"ACL": "public-read"} if self.public else {}),
                )
            except ClientError as e:
                # A bucket with Object Ownership = BucketOwnerEnforced rejects any
                # ACL argument outright. Such a bucket grants public read by policy
                # instead, so the pointer is readable without the ACL — write it
                # rather than losing the pointer over an ACL the bucket does not use.
                code = e.response.get("Error", {}).get("Code", "")
                if not self.public or code not in (
                    "AccessControlListNotSupported",
                    "InvalidBucketAclWithObjectOwnership",
                ):
                    raise
                self.console.print(
                    f"[yellow]⚠️  Bucket rejects object ACLs ({code}); writing the "
                    f"version pointer without one. Anonymous read must come from "
                    f"the bucket policy.[/yellow]"
                )
                self.s3_client.put_object(**put_kwargs)
            self.console.print(
                f"[green]✅ Version pointer updated: s3://{self.bucket}/{pointer_key} "
                f"→ {self.version}[/green]"
            )
        except Exception as e:  # noqa: BLE001 — non-fatal; the indicator is optional
            self.console.print(
                f"[yellow]⚠️  Failed to write version pointer (the 'update "
                f"available' indicator may not work): {e}[/yellow]"
            )

    def _check_and_upload_template(self, template_path, s3_key, description):
        """Helper method to check if template exists in S3 and upload if missing"""
        try:
            self.s3_client.head_object(Bucket=self.bucket, Key=s3_key)
            self.console.print(f"[green]✅ {description} already exists in S3[/green]")
        except ClientError as e:
            if e.response["Error"]["Code"] == "404":
                self.console.print(
                    f"[yellow]{description} missing from S3, uploading: {s3_key}[/yellow]"
                )
                if not os.path.exists(template_path):
                    self.console.print(
                        f"[red]Error: No template to upload at {template_path}[/red]"
                    )
                    sys.exit(1)
                self._upload_template_to_s3(template_path, s3_key, description)
            else:
                self.console.print(
                    f"[yellow]Could not check {description} existence:[/yellow]"
                )
                self.console.print(str(e), style="red", markup=False)

    # Directories under feature-platform/ that contain bundled features to
    # publish automatically during deploy so a fresh stack has a working
    # feature in its catalog without a manual `idp-feature-cli publish`.
    # Public builds bundle only the reference sample; proprietary features
    # live in the separate idp-extensions repo and are published there.
    #
    # The list of OSS feature directories to bundle is declared in
    # config_library/extensions-oss.yaml (the OSS counterpart of
    # extensions-marketplace.yaml). _DEFAULT_BUNDLED_FEATURE_DIRS is the
    # fallback used only when that file is absent (e.g. a trimmed checkout).
    _OSS_EXTENSIONS_FILE = "config_library/extensions-oss.yaml"
    _DEFAULT_BUNDLED_FEATURE_DIRS = [
        "feature-platform/sample-feature",
    ]

    def _bundled_feature_dirs(self):
        """Return the OSS feature directories to bundle, from extensions-oss.yaml.

        The file shares the shape of extensions-marketplace.yaml:
            schemaVersion: "1.0"
            features:
              - path: feature-platform/sample-feature

        Falls back to _DEFAULT_BUNDLED_FEATURE_DIRS when the file is absent. A
        malformed file is a hard error — a broken list would silently drop
        bundled features from the catalog.
        """
        path = Path(self._OSS_EXTENSIONS_FILE)
        if not path.is_file():
            self.log_verbose(
                f"{self._OSS_EXTENSIONS_FILE} not found — using default bundled "
                f"feature list ({self._DEFAULT_BUNDLED_FEATURE_DIRS})."
            )
            return list(self._DEFAULT_BUNDLED_FEATURE_DIRS)
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            self.log_error(f"Malformed {self._OSS_EXTENSIONS_FILE}: {exc}")
            sys.exit(1)
        entries = data.get("features") or []
        if not isinstance(entries, list):
            self.log_error(f"{self._OSS_EXTENSIONS_FILE} 'features' must be a list.")
            sys.exit(1)
        dirs = []
        for entry in entries:
            if not isinstance(entry, dict) or not entry.get("path"):
                self.log_error(
                    f"{self._OSS_EXTENSIONS_FILE} each feature must be a mapping "
                    f"with a 'path' key; got {entry!r}"
                )
                sys.exit(1)
            dirs.append(entry["path"])
        return dirs

    def _get_feature_deps(self, feature_dir):
        """Return the list of source paths a feature's build depends on."""
        return [
            str(feature_dir / "feature.yaml"),
            str(feature_dir / "template.yaml"),
            str(feature_dir / "feature-api"),
            str(feature_dir / "feature-ui" / "src"),
            str(feature_dir / "feature-ui" / "package.json"),
            str(feature_dir / "feature-ui" / "vite.config.ts"),
            str(feature_dir / "feature-ui" / "tsconfig.json"),
            str(feature_dir / "feature-ui" / "index.html"),
            str(feature_dir / "ui-deployer"),
        ]

    def build_and_upload_sample_features(self):
        """Build and upload bundled sample feature(s) to the artifact bucket.

        Produces artifacts under a VERSION-FREE extension base:
            s3://<artifact-bucket>/<prefix>/extensions/<id>/template.yaml
            s3://<artifact-bucket>/<prefix>/extensions/<id>/<version>/...

        OSS extensions install directly from the artifacts bucket (no host-side
        copy): the generated catalog.json carries each feature's artifactBucket
        + (version-free) artifactPrefix, and getFeatureLaunchUrl builds the
        Launch Stack URL from those. The feature's ui-deployer then copies the
        UI bundle into the host's WebUIBucket at install/update time.

        Returns ``(hash, file_list, oss_catalog_entries)`` — empty when no
        bundled feature directories are present (e.g. a trimmed checkout).
        """
        feature_dirs = [
            Path(d) for d in self._bundled_feature_dirs() if Path(d).is_dir()
        ]
        # The image stage decided which extensions cannot be published
        # (extensions_missing_images); they get no template and no catalog entry.
        missing = self.extensions_missing_images(feature_dirs)
        if missing:
            self.log_verbose(
                "Not publishing extensions whose images were left out: "
                + ", ".join(sorted(Path(d).name for d in missing))
            )
            feature_dirs = [d for d in feature_dirs if str(d) not in missing]
        if not feature_dirs:
            self.log_verbose(
                "No bundled feature directories found — skipping sample-feature "
                "publish (feature bucket will start empty)."
            )
            return "", [], []

        self.log_phase("Building Sample Features", "🧩")

        # Lazy import — idp_feature_sdk ships in lib/idp_feature_sdk/ but some
        # CI envs strip feature trees before this runs.
        try:
            from idp_feature_sdk.manifest import load_manifest
            from idp_feature_sdk.publisher import FeaturePublisher
        except ImportError as exc:
            raise RuntimeError(
                "idp_feature_sdk is required to build bundled features but is not "
                "installed. Install it with: pip install -e lib/idp_feature_sdk/\n"
                f"Original error: {exc}"
            )

        _PUBLISH_FORMAT_VERSION = "v3-multi-feature"
        all_file_lists = []
        all_checksums = []
        oss_catalog_entries = []

        for feature_dir in feature_dirs:
            self.log_task(f"Processing bundled feature: {feature_dir.name}")
            file_list, catalog_entry = self._build_and_upload_single_feature(
                feature_dir, load_manifest, FeaturePublisher
            )
            all_file_lists.extend(file_list)
            if catalog_entry:
                oss_catalog_entries.append(catalog_entry)

            deps = self._get_feature_deps(feature_dir)
            per_feature_checksum = hashlib.sha256(
                "".join(
                    self.get_file_checksum(d)
                    if os.path.isfile(d)
                    else self.get_source_files_checksum(d)
                    for d in deps
                    if os.path.exists(d)
                ).encode()
            ).hexdigest()
            all_checksums.append(per_feature_checksum)

        combined_checksum = hashlib.sha256(
            (_PUBLISH_FORMAT_VERSION + "".join(all_checksums)).encode()
        ).hexdigest()
        return combined_checksum[:16], all_file_lists, oss_catalog_entries

    # Checked-in curated list of closed-source (Marketplace) extensions.
    _MARKETPLACE_EXTENSIONS_FILE = "config_library/extensions-marketplace.yaml"
    # Written into config_library/ so the existing ConfigurationCopyFunction
    # copies it into the stack's ConfigurationBucket at deploy time; the host's
    # listCatalogFeatures resolver reads it from there at runtime (GetObject,
    # no ListObjectsV2, no post-deploy artifacts-bucket dependency).
    _CATALOG_OUTPUT_FILE = "config_library/catalog.json"

    # Self-updating sample-document manifest. Generated at publish time by
    # scanning samples/, written into config_library/ so the existing
    # ConfigurationCopyFunction copies it into the stack's ConfigurationBucket;
    # the Quick Start agent's list_sample_documents tool reads it from there
    # (GetObject, no bucket listing). Mirrors the catalog.json mechanism.
    _SAMPLES_MANIFEST_FILE = "config_library/samples-manifest.json"
    _SAMPLES_DIR = "samples"
    # Document extensions that make sense as Discovery input.
    _SAMPLE_DOC_EXTS = (".pdf", ".png", ".jpg", ".jpeg", ".tiff", ".tif", ".webp")
    # Subdirectories of samples/ that hold batches of documents (indexed as a
    # single "batch" entry). Other subdirs are skipped: code samples, hooks, and
    # samples/rule-validation, whose PDF is a policy document to extract policy
    # rules from and not a document to process.
    _SAMPLE_DOC_SUBDIRS = ("w2", "review-routing")
    # Directory holding the unified-pattern config-library presets. Used to
    # resolve a sample's associated config by folder-name convention when no
    # explicit configId override is provided.
    _UNIFIED_CONFIG_DIR = "config_library/unified"

    # Curated names/descriptions/config-associations for well-known samples;
    # anything not listed falls back to a filename-derived name + generic
    # description (and a folder-name-convention config lookup), so newly added
    # samples are still indexed automatically. Each value is
    # (name, description, configId) where configId is the configuration profile
    # the sample is designed for: a stack-managed profile
    # (config_library/managed_config/<id>), which every stack already has, or a
    # config_library/unified preset the UI imports under that name; None if
    # unassociated. The lending packet names lending-package-pipeline rather than
    # the lending-package-sample preset it is generated from, so uploading it uses
    # the managed profile instead of importing a second copy of the same classes.
    _SAMPLE_OVERRIDES = {
        "lending_package.pdf": (
            "Lending Package",
            "Multi-page mortgage loan packet (application, pay stubs, W-2, bank "
            "statements) — a multi-class packet for testing classification + extraction.",
            "lending-package-pipeline",
        ),
        "lending_package-long.pdf": (
            "Lending Package (long)",
            "Longer multi-page mortgage loan packet variant.",
            "lending-package-pipeline",
        ),
        "insurance_package.pdf": (
            "Insurance Package",
            "Multi-section insurance claim packet for multi-class processing.",
            None,
        ),
        "insurance_package_single.pdf": (
            "Insurance Package (single)",
            "Single-section insurance document sample.",
            None,
        ),
        "bank-statement-multipage.pdf": (
            "Bank Statement (multi-page)",
            "Multi-page bank statement with transaction tables — good for agentic "
            "table extraction.",
            "bank-statement-sample",
        ),
        "healthcare-multisection-package.pdf": (
            "Healthcare Package",
            "Multi-section healthcare document packet.",
            "healthcare-multisection-package",
        ),
        "rvl_cdip_package.pdf": (
            "RVL-CDIP Package",
            "Mixed-document packet from the RVL-CDIP set for classification testing.",
            "rvl-cdip-package-sample",
        ),
        "DS11-USPassportApplication.pdf": (
            "US Passport Application (DS-11)",
            "US passport application form.",
            "ds11-passport-application",
        ),
        "w2": (
            "W-2 Forms",
            "Batch of W-2 tax form documents.",
            "fake-w2",
        ),
        "review-routing": (
            "Review routing scenarios",
            "Three synthetic invoices with one, two and three problems; each "
            "returns to review once per remaining problem.",
            "review-routing-showcase",
        ),
    }

    def _sample_config_id(self, override_config_id, sample_id):
        """Resolve the config_library preset associated with a sample.

        Prefers the explicit override; otherwise falls back to a folder-name
        convention (config_library/unified/<sample_id> exists). Returns None
        when no association can be established.
        """
        if override_config_id:
            return override_config_id
        candidate = Path(self._UNIFIED_CONFIG_DIR) / sample_id
        if candidate.is_dir():
            return sample_id
        return None

    def _sample_label(self, key):
        """(name, description, configId) for a sample key.

        Uses the curated overrides table when present; otherwise derives a
        name from the filename and attempts a folder-name-convention config
        lookup. ``configId`` is the associated config_library/unified preset,
        or None.
        """
        sample_id = os.path.splitext(os.path.basename(key))[0]
        override = self._SAMPLE_OVERRIDES.get(key)
        if override:
            name, desc, override_config_id = override
            return name, desc, self._sample_config_id(override_config_id, sample_id)
        name = sample_id.replace("_", " ").replace("-", " ").strip().title()
        return (
            name,
            f"Sample document: {name}.",
            self._sample_config_id(None, sample_id),
        )

    def generate_samples_manifest(self):
        """Scan samples/ and write config_library/samples-manifest.json.

        Self-updating: indexes top-level sample documents plus the known
        document subdirectories (as single "batch" entries). Other subdirs
        (code samples, lambda hooks) are skipped. Called alongside
        write_catalog_file so it rides the same config_library sync to the
        ConfigurationBucket. Each entry's ``s3Key`` matches where
        upload_samples() / CopySampleFilesG2 land the binary in the stack's
        ConfigurationBucket (``samples/<file>``), and ``configId`` records the
        associated config_library/unified preset (or None), so the UI can offer
        to import + use the matching config when the sample is launched.
        """
        samples_dir = Path(self._SAMPLES_DIR)
        if not samples_dir.is_dir():
            self.log_verbose(
                f"{self._SAMPLES_DIR}/ not found — skipping samples manifest"
            )
            return None

        samples = []
        for entry in sorted(os.listdir(samples_dir)):
            path = samples_dir / entry
            if path.is_file() and entry.lower().endswith(self._SAMPLE_DOC_EXTS):
                name, desc, config_id = self._sample_label(entry)
                samples.append(
                    {
                        "id": os.path.splitext(entry)[0],
                        "name": name,
                        "description": desc,
                        "s3Key": f"samples/{entry}",
                        "kind": "document",
                        "fileCount": 1,
                        "configId": config_id,
                    }
                )
            elif path.is_dir() and entry in self._SAMPLE_DOC_SUBDIRS:
                docs = [
                    f
                    for f in sorted(os.listdir(path))
                    if f.lower().endswith(self._SAMPLE_DOC_EXTS)
                ]
                if not docs:
                    continue
                name, desc, config_id = self._sample_label(entry)
                samples.append(
                    {
                        "id": entry,
                        "name": name,
                        "description": desc,
                        "s3Key": f"samples/{entry}/",
                        # s3Key of each file in the batch (the folder prefix is
                        # not openable; individual files are). Lets the agent
                        # cite one representative document as a viewable example.
                        "files": [f"samples/{entry}/{f}" for f in docs],
                        "kind": "batch",
                        "fileCount": len(docs),
                        "configId": config_id,
                    }
                )

        manifest = {"schemaVersion": "1.0", "samples": samples}
        out_path = Path(self._SAMPLES_MANIFEST_FILE)
        out_path.write_text(
            json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8"
        )
        self.log_success(f"Wrote {out_path} ({len(samples)} sample documents)")
        return manifest

    def _upload_samples_manifest_to_artifacts(self):
        """Upload config_library/samples-manifest.json to the artifacts bucket.

        Mirrors _upload_catalog_to_artifacts: upload_config_library already
        bulk-synced config_library/ before this freshly-written file existed, so
        upload it on its own under the same prefix; the deploy-time copy FileList
        (generate_config_file_list walks the local config_library/ dir) then
        includes it and ConfigurationCopyFunction copies it into the stack's
        ConfigurationBucket.
        """
        out_path = Path(self._SAMPLES_MANIFEST_FILE)
        if not out_path.is_file():
            return
        s3_key = f"{self.prefix_and_version}/config_library/samples-manifest.json"
        self.s3_client.upload_file(
            str(out_path),
            self.bucket,
            s3_key,
            ExtraArgs={"ContentType": "application/json"},
        )
        self.log_verbose(
            f"Uploaded samples-manifest.json to s3://{self.bucket}/{s3_key}"
        )

    def iter_sample_files(self):
        """Yield sample document files as paths relative to samples/.

        Applies the SAME selection rules as generate_samples_manifest: top-level
        files with a document extension, plus the document extensions inside the
        known batch subdirectories. Code/hook subdirs and non-document files
        (.xlsx, .docx, ...) are skipped, so we never ship
        lambda-hook-inference/, external-mcp-client/, etc.
        """
        samples_dir = Path(self._SAMPLES_DIR)
        if not samples_dir.is_dir():
            return
        for entry in sorted(os.listdir(samples_dir)):
            path = samples_dir / entry
            if path.is_file() and entry.lower().endswith(self._SAMPLE_DOC_EXTS):
                yield entry
            elif path.is_dir() and entry in self._SAMPLE_DOC_SUBDIRS:
                for f in sorted(os.listdir(path)):
                    if f.lower().endswith(self._SAMPLE_DOC_EXTS):
                        yield f"{entry}/{f}"

    def generate_sample_file_list(self):
        """List of sample document files (relative to samples/) for copying.

        Consumed by the deploy-time CopySampleFilesG2 custom resource
        (<SAMPLE_FILES_LIST_TOKEN>) so ConfigurationCopyFunction copies each
        binary from the artifacts bucket into the stack's ConfigurationBucket
        under samples/.
        """
        return sorted(self.iter_sample_files())

    def upload_samples(self):
        """Upload curated sample document binaries to the artifacts bucket.

        Mirrors upload_config_library, but uploads only the curated document
        files (see iter_sample_files) to
        s3://{bucket}/{prefix_and_version}/samples/. The deploy-time
        CopySampleFilesG2 custom resource then copies them into the stack's
        ConfigurationBucket under samples/, where the samples-manifest s3Key
        values point and the upload_resolver reads them.
        """
        self.log_phase("Uploading Sample Documents", "📄")
        files = self.generate_sample_file_list()
        if not files:
            self.log_verbose(f"No sample documents found under {self._SAMPLES_DIR}/")
            return
        self.log_task(f"Uploading {len(files)} sample documents to S3...")
        for rel_path in files:
            local_path = os.path.join(self._SAMPLES_DIR, rel_path)
            s3_key = f"{self.prefix_and_version}/samples/{rel_path}"
            self.s3_client.upload_file(local_path, self.bucket, s3_key)
        self.log_success(f"Uploaded {len(files)} sample documents")

    def _normalize_marketplace_regions(self, item):
        """Normalize a marketplace entry's per-region artifact map (schema 1.1).

        Returns ``{region: {"sellerBucket": ..., "templateKey": ...}}``.

        Schema 1.1 entries carry an explicit ``regions`` mapping. Legacy 1.0
        entries carry flat ``sellerBucket`` / ``sellerBucketRegion`` /
        ``templateKey`` fields describing a SINGLE region; those are folded into
        a one-entry map here so the host only ever has to read ``regions``.

        A legacy entry with no ``sellerBucketRegion`` cannot be placed on the map
        at all — we refuse to guess, because guessing is exactly the bug schema
        1.1 exists to fix (the old resolver used the entry's bucket in every
        region, handing customers a template whose baked CodeUri pointed at
        another region's objects). Such an entry still publishes with its legacy
        fields intact and the host reports "not available in <region>".
        """
        raw_regions = item.get("regions")
        normalized = {}
        if isinstance(raw_regions, dict):
            for region, spec in raw_regions.items():
                if not isinstance(spec, dict):
                    self.log_warning(
                        f"Marketplace extension {item['featureId']!r}: ignoring "
                        f"malformed regions[{region!r}] entry {spec!r}"
                    )
                    continue
                bucket = (spec.get("sellerBucket") or "").strip()
                key = (spec.get("templateKey") or "").strip().lstrip("/")
                if not (bucket and key):
                    self.log_warning(
                        f"Marketplace extension {item['featureId']!r}: "
                        f"regions[{region!r}] needs both sellerBucket and "
                        f"templateKey; skipping that region"
                    )
                    continue
                normalized[str(region).strip()] = {
                    "sellerBucket": bucket,
                    "templateKey": key,
                }
        elif raw_regions is not None:
            self.log_warning(
                f"Marketplace extension {item['featureId']!r}: 'regions' must be a "
                f"mapping of region -> {{sellerBucket, templateKey}}; got "
                f"{type(raw_regions).__name__}"
            )

        if normalized:
            return normalized

        # Legacy schema 1.0 fallback: fold the flat single-region fields in.
        legacy_bucket = (item.get("sellerBucket") or "").strip()
        legacy_region = (item.get("sellerBucketRegion") or "").strip()
        legacy_key = (item.get("templateKey") or "").strip().lstrip("/")
        if legacy_bucket and legacy_key and legacy_region:
            self.log_verbose(
                f"Marketplace extension {item['featureId']!r} uses the deprecated "
                f"flat sellerBucket/sellerBucketRegion schema; normalized to "
                f"regions[{legacy_region!r}]. Migrate to a 'regions' map."
            )
            return {
                legacy_region: {
                    "sellerBucket": legacy_bucket,
                    "templateKey": legacy_key,
                }
            }
        if legacy_bucket or legacy_key:
            self.log_warning(
                f"Marketplace extension {item['featureId']!r} has no usable region "
                f"mapping (needs a 'regions' map, or sellerBucket + "
                f"sellerBucketRegion + templateKey). The host will report it as "
                f"unavailable in every region."
            )
        return {}

    # Mirrors _LICENSE_MODES in check_feature_entitlement/index.py.
    _LICENSE_MODES = ("none", "simulated", "marketplace-live")

    def _marketplace_license_mode(self, item):
        """Validated `licenseMode` for one marketplace catalog entry.

        Absent → `marketplace-live` (see the call site for why the host's default
        is the strict one). An unrecognised value is a hard error rather than a
        silent downgrade: a typo here decides which authority confirms a paid
        subscription, and getting that wrong quietly is the failure this whole
        field exists to prevent.
        """
        raw = item.get("licenseMode")
        if raw is None or raw == "":
            return "marketplace-live"
        mode = str(raw).strip()
        if mode not in self._LICENSE_MODES:
            self.log_error(
                f"{self._MARKETPLACE_EXTENSIONS_FILE}: feature "
                f"{item.get('featureId')!r} has licenseMode={raw!r}, which is not "
                f"one of {', '.join(self._LICENSE_MODES)}."
            )
            sys.exit(1)
        return mode

    # Mirrors SERVICE_ROLES in idp_common.workflows.api and the manifest schema.
    _WORKFLOW_SERVICE_ROLES = (
        "case-starter",
        "designer",
        "policy-librarian",
        "verdict-confirmer",
    )

    def _marketplace_workflow_service_roles(self, item):
        """``{"workflowServiceRoles": [...]}`` for one marketplace entry, or ``{}``.

        Absent means the extension declares none, so its entry carries no list. An
        unrecognised or repeated role is a hard error: the list is what the host
        checks a registration against, and a silently dropped entry would refuse a
        role the extension needs, while a silently kept one would grant one nobody
        reviewed.
        """
        raw = item.get("workflowServiceRoles")
        if raw is None or raw == []:
            return {}
        if (
            not isinstance(raw, list)
            or not all(isinstance(r, str) for r in raw)
            or len(set(raw)) != len(raw)
            or not set(raw) <= set(self._WORKFLOW_SERVICE_ROLES)
        ):
            self.log_error(
                f"{self._MARKETPLACE_EXTENSIONS_FILE}: feature "
                f"{item.get('featureId')!r} has workflowServiceRoles={raw!r}; it "
                f"must be a list of distinct values from "
                f"{', '.join(self._WORKFLOW_SERVICE_ROLES)}."
            )
            sys.exit(1)
        return {"workflowServiceRoles": sorted(raw)}

    def _marketplace_host_value_sources(self, item):
        """``{"hostValueSources": ["exports", "ssm"]}`` for one marketplace entry, or
        ``{}``.

        The seller states it, as for ``workflowServiceRoles``, because this publish
        never sees a marketplace extension's template. Declare it only for a
        published release whose template declares ``HostValueSource``: the host
        passes that parameter at install, and CloudFormation refuses a parameter
        the template lacks. Anything but exactly the two sources is a hard error.
        """
        raw = item.get("hostValueSources")
        if raw is None or raw == []:
            return {}
        if not isinstance(raw, list) or sorted(raw) != ["exports", "ssm"]:
            self.log_error(
                f"{self._MARKETPLACE_EXTENSIONS_FILE}: feature "
                f"{item.get('featureId')!r} has hostValueSources={raw!r}; it must "
                "be [exports, ssm], or absent for a template without HostValueSource."
            )
            sys.exit(1)
        return {"hostValueSources": ["exports", "ssm"]}

    def _marketplace_translations(self, item):
        """The entry's ``translations`` map, normalised for catalog schema 1.2.

        A malformed map is a hard error, like a malformed hostValueSources: a
        catalog that silently dropped it would show the English with no sign why.
        """
        try:
            from idp_feature_sdk.translations import (
                TranslationsError,
                normalize_translations,
            )
        except ImportError as exc:
            raise RuntimeError(
                "idp_feature_sdk is not installed, and extensions-marketplace.yaml "
                "needs it to check translations. Install it from the checkout: "
                "pip install -e lib/idp_feature_sdk/"
            ) from exc

        try:
            return normalize_translations(
                item.get("translations"),
                where=(
                    f"{self._MARKETPLACE_EXTENSIONS_FILE}: feature "
                    f"{item.get('featureId')!r}"
                ),
            )
        except TranslationsError as exc:
            self.log_error(str(exc))
            sys.exit(1)

    def _load_marketplace_features(self):
        """Load + normalize the curated marketplace extension list.

        Returns a list of CatalogFeature dicts (source='marketplace'). Missing
        file → empty list (OSS-only deployment). Malformed file is a hard error
        — a broken catalog would silently hide paid extensions.
        """
        path = Path(self._MARKETPLACE_EXTENSIONS_FILE)
        if not path.is_file():
            self.log_verbose(
                f"{self._MARKETPLACE_EXTENSIONS_FILE} not found — catalog will list "
                f"OSS features only."
            )
            return []
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            self.log_error(f"Malformed {self._MARKETPLACE_EXTENSIONS_FILE}: {exc}")
            sys.exit(1)
        raw = data.get("features") or []
        entries = []
        for item in raw:
            if not isinstance(item, dict) or not item.get("featureId"):
                self.log_warning(
                    f"Skipping malformed marketplace extension entry: {item!r}"
                )
                continue
            entries.append(
                {
                    "featureId": item["featureId"],
                    "displayName": item.get("displayName") or item["featureId"],
                    "description": item.get("description") or "",
                    # Schema 1.2: the name and description in other languages,
                    # keyed by language tag. Always present (possibly empty).
                    "translations": self._marketplace_translations(item),
                    "iconUrl": item.get("iconUrl") or "",
                    # Optional absolute docs URL; if omitted the UI falls back to
                    # marketplaceListingUrl for the "Learn more" link.
                    "docsUrl": item.get("docsUrl") or "",
                    # Not-yet-installed nav visibility (default True). Set
                    # false for entries that should only be discoverable via
                    # the UI's Browse catalog page.
                    "showInNav": bool(item.get("showInNav", True)),
                    "source": "marketplace",
                    # Seed/fallback only. The host reads <base>/latest.json at
                    # runtime for the "Update available" badge, so an extension
                    # release no longer requires re-publishing the host.
                    "latestVersion": item.get("latestVersion") or "",
                    # productCode drives the seller-side GetEntitlements API;
                    # productId drives the buyer-side Agreement API
                    # (SearchAgreements ResourceIdentifier filter), which is what
                    # the host can actually call from the customer's account.
                    "productCode": item.get("productCode") or "",
                    "productId": item.get("productId") or "",
                    "marketplaceListingUrl": item.get("marketplaceListingUrl") or "",
                    # Which authority the HOST must check this extension against:
                    # "none" | "simulated" | "marketplace-live". Per-extension, so
                    # one stack can confirm a listed product against real AWS
                    # Marketplace while checking in-development extensions against
                    # a simulator.
                    #
                    # Defaulted HERE, at publish time, rather than at runtime, and
                    # that placement is load-bearing: the resolver's fallback chain
                    # is row → catalog → legacy stack setting, so a runtime default
                    # would shadow the legacy step and change behaviour for a stack
                    # running an older catalog. Baking it means a current catalog
                    # always carries an explicit value and the legacy step is
                    # reached only by a catalog that genuinely predates the field.
                    #
                    # The default is `marketplace-live` — deliberately the OPPOSITE
                    # of the extension-side default (`none`). An unrecognised value
                    # must not OVER-CLAIM verification for something listed in the
                    # *marketplace* catalog, so the host degrades to the strictest
                    # authority; the extension degrades to serving so it can't lock
                    # a paying customer out. See docs/feature-platform.md.
                    "licenseMode": self._marketplace_license_mode(item),
                    # The Workflow API service roles the extension declares; the
                    # host's registerFeature refuses a request beyond them.
                    **self._marketplace_workflow_service_roles(item),
                    # Whether the extension's template accepts HostValueSource=ssm,
                    # which the host then passes at install.
                    **self._marketplace_host_value_sources(item),
                    # Schema 1.1: explicit per-region bucket + version-free
                    # template key. Always present (possibly empty) so the host
                    # reads exactly one shape.
                    "regions": self._normalize_marketplace_regions(item),
                    # Deprecated schema 1.0 fields, emitted verbatim so a host
                    # older than this catalog keeps working. Absent from
                    # `regions`-only entries ON PURPOSE: an old host would then
                    # fail loudly ("catalog entry is incomplete") instead of
                    # silently reusing one region's bucket everywhere, which is
                    # the wrong-region deploy failure schema 1.1 exists to fix.
                    "sellerBucket": item.get("sellerBucket") or "",
                    "sellerBucketRegion": item.get("sellerBucketRegion") or "",
                    "templateKey": item.get("templateKey") or "",
                }
            )
        return entries

    def write_catalog_file(self, oss_catalog_entries):
        """Merge OSS + marketplace entries and write config_library/catalog.json.

        Called after build_and_upload_sample_features() and BEFORE
        upload_config_library() / generate_config_file_list() so the file is
        synced to the artifacts bucket and included in the deploy-time copy
        FileList. The host never lists buckets — it reads this one file from its
        own ConfigurationBucket.
        """
        marketplace_entries = self._load_marketplace_features()
        # De-dupe by featureId; OSS bundled features win over a marketplace
        # entry of the same id (defensive — they shouldn't collide).
        by_id = {}
        for entry in marketplace_entries + list(oss_catalog_entries):
            by_id[entry["featureId"]] = entry
        catalog = {
            # 1.1 adds `regions` (per-region sellerBucket + version-free
            # templateKey) and `productId` to marketplace entries; 1.2 adds
            # `translations` (the name and description per language tag) to
            # every entry. Purely additive — every earlier field is still
            # emitted, and a host older than 1.2 ignores `translations` and
            # shows the English — so the version is informational and no
            # consumer gates behavior on it.
            "schemaVersion": "1.2",
            "features": sorted(by_id.values(), key=lambda f: f["displayName"].lower()),
        }
        out_path = Path(self._CATALOG_OUTPUT_FILE)
        out_path.write_text(
            json.dumps(catalog, indent=2, sort_keys=True), encoding="utf-8"
        )
        self.log_success(
            f"Wrote {out_path} ({len(catalog['features'])} features: "
            f"{len(oss_catalog_entries)} OSS + {len(marketplace_entries)} marketplace)"
        )
        return catalog

    def _upload_catalog_to_artifacts(self):
        """Upload config_library/catalog.json to the artifacts bucket.

        upload_config_library() already ran (it bulk-syncs config_library/
        before sample features are built), so this uploads the freshly-written
        catalog.json on its own. It lands under the same
        `<prefix>/config_library/` path, so the deploy-time copy FileList
        (generate_config_file_list, which walks the local config_library/ dir)
        includes it and the ConfigurationCopyFunction copies it into the stack's
        ConfigurationBucket.
        """
        out_path = Path(self._CATALOG_OUTPUT_FILE)
        if not out_path.is_file():
            return
        s3_key = f"{self.prefix_and_version}/config_library/catalog.json"
        self.s3_client.upload_file(
            str(out_path),
            self.bucket,
            s3_key,
            ExtraArgs={"ContentType": "application/json"},
        )
        self.log_verbose(f"Uploaded catalog.json to s3://{self.bucket}/{s3_key}")

    def _build_and_upload_single_feature(
        self, feature_dir, load_manifest, FeaturePublisher
    ):
        """Build and upload one bundled feature. Returns its uploaded file list."""
        _PUBLISH_FORMAT_VERSION = "v3-multi-feature"

        deps = self._get_feature_deps(feature_dir)
        current_checksum = hashlib.sha256(
            (
                _PUBLISH_FORMAT_VERSION
                + "".join(
                    self.get_file_checksum(d)
                    if os.path.isfile(d)
                    else self.get_source_files_checksum(d)
                    for d in deps
                    if os.path.exists(d)
                )
            ).encode()
        ).hexdigest()

        bundle_path = feature_dir / "feature-ui" / "dist" / "ui-bundle.js"
        checksum_file = feature_dir / ".checksum"

        cached = False
        if checksum_file.is_file() and bundle_path.is_file():
            try:
                cached = (
                    checksum_file.read_text(encoding="utf-8").strip()
                    == current_checksum
                )
            except OSError:
                cached = False

        # A cache hit is only trustworthy if the on-disk bundle actually carries
        # the manifest version. Vite bakes feature.yaml -> version into the
        # bundle at build time; the host's FeatureLoader refuses to run a bundle
        # whose self-reported version differs from the registered version
        # ("bundle version X does not match registered Y"), silently serving old
        # code. A checksum hit against a stale `dist/` (e.g. the version was
        # bumped but the source checksum collided, or dist/ predates the bump)
        # would otherwise ship wrong-version code to the new version's S3 key.
        # So: treat a version-mismatched cached bundle as a cache MISS and
        # rebuild, rather than trusting the checksum alone.
        def _bundle_has_version(version: str) -> bool:
            if not bundle_path.is_file():
                return False
            try:
                return f'"{version}"' in bundle_path.read_text(encoding="utf-8")
            except OSError:
                return False

        if cached:
            manifest = load_manifest(feature_dir)
            # A cache hit skips publisher.build(), so any artifact the upload
            # step needs must already be on disk. Besides the versioned UI
            # bundle, a feature with an agentSource must still have its packaged
            # zip (package_agent_source.sh output) — it is git-ignored and gets
            # cleaned between runs, so treat a missing zip as a cache MISS.
            agent_source = getattr(manifest, "agentSource", None)
            agent_zip_missing = bool(
                agent_source
                and getattr(agent_source, "artifactPath", None)
                and not (feature_dir / agent_source.artifactPath).is_file()
            )
            if _bundle_has_version(manifest.version) and not agent_zip_missing:
                self.log_cached(
                    f"Feature {feature_dir.name} source unchanged — "
                    f"using cached UI bundle"
                )
            else:
                reason = (
                    "agent-source.zip missing"
                    if agent_zip_missing
                    else f"cached bundle does not carry version '{manifest.version}'"
                )
                self.log_warning(
                    f"Feature {feature_dir.name}: {reason} — forcing a rebuild."
                )
                cached = False

        if not cached:
            publisher = FeaturePublisher(feature_dir, console=self.console)
            try:
                manifest = publisher.validate()
                publisher.build(manifest)
            except Exception as exc:  # noqa: BLE001 — surface any build failure
                self.log_error(f"Feature {feature_dir.name} build failed: {exc}")
                sys.exit(1)
            try:
                checksum_file.write_text(current_checksum, encoding="utf-8")
            except OSError as exc:
                self.log_warning(f"Could not write {checksum_file}: {exc}")

        # Final guard: after build (cached or fresh) the bundle MUST carry the
        # manifest version, or we'd upload wrong-version code to the
        # manifest-version S3 key. Fail loudly — never publish a mismatch.
        if not _bundle_has_version(manifest.version):
            self.log_error(
                f"Feature {feature_dir.name}: built UI bundle does not contain "
                f"the manifest version '{manifest.version}' even after a rebuild. "
                f"Check feature-ui/vite.config.ts version injection and that "
                f"`npm run build` regenerates feature-ui/dist/ui-bundle.js."
            )
            sys.exit(1)

        # sam build + sam package on the feature's SAM template so local
        # CodeUri: paths are rewritten to s3://...
        self.log_task(
            f"Packaging {feature_dir.name} SAM template (sam build + sam package)"
        )
        self.build_and_package_template(str(feature_dir), force_rebuild=True)
        packaged_template_path = feature_dir / ".aws-sam" / "packaged.yaml"
        if not packaged_template_path.is_file():
            self.log_error(
                f"Expected packaged template at {packaged_template_path} "
                f"but it was not produced by sam package"
            )
            sys.exit(1)

        file_list = self._upload_sample_feature_artifacts(
            feature_dir,
            manifest,
            bundle_path,
            packaged_template_path=packaged_template_path,
        )

        # Catalog entry for this OSS feature — discovery metadata only; the
        # actual template URL is computed at request time by getFeatureLaunchUrl
        # from the stack-owned FeatureBucket (no artifacts-bucket dependency).
        catalog_entry = {
            "featureId": manifest.featureId,
            "displayName": manifest.displayName,
            "description": manifest.description or "",
            # Schema 1.2: from feature.yaml `translations`, already normalised by
            # the manifest loader. Always present (possibly empty).
            "translations": dict(getattr(manifest, "translations", None) or {}),
            "iconUrl": manifest.iconUrl or "",
            "docsUrl": manifest.docsUrl or "",
            # From feature.yaml showInNav (default True): whether the feature
            # gets its own nav entry before it's installed. The bundled
            # samples set false so they're only in the Browse catalog page.
            "showInNav": manifest.showInNav,
            "source": "oss",
            # Open-source extensions have no Marketplace contract, so there is no
            # authority to check. extensions-oss.yaml needs no field for this —
            # absent means `none` there — but the CATALOG states it explicitly so
            # every entry the host reads has one shape.
            "licenseMode": "none",
            "latestVersion": manifest.version,
            # OSS extension artifacts live in the (same) artifacts bucket the
            # main template is published to, under a VERSION-FREE extension base
            # `<prefix>/extensions/<id>`. The host's getFeatureLaunchUrl builds
            # the (version-free) Launch Stack template URL from artifactPrefix +
            # "/template.yaml"; the feature template self-locates its versioned
            # artifacts under `<artifactPrefix>/<version>/...` from its baked
            # FEATURE_VERSION. No separate, stack-owned feature bucket needed.
            "artifactBucket": self.bucket,
            "artifactPrefix": f"{self.prefix}/extensions/{manifest.featureId}",
        }
        catalog_entry.update(self._oss_workflow_service_roles(manifest))
        catalog_entry.update(self._oss_host_value_sources(feature_dir, manifest))
        return file_list, catalog_entry

    @staticmethod
    def _oss_host_value_sources(feature_dir, manifest):
        """``{"hostValueSources": ["exports", "ssm"]}`` when the extension's template
        declares ``HostValueSource``, or ``{}``.

        The host's getFeatureLaunchUrl reads it from the catalog entry and then
        passes ``HostValueSource=ssm`` at install; without it the template's
        default, ``exports``, applies (idp_feature_sdk.host_values).
        """
        from idp_feature_sdk import host_values

        template = Path(feature_dir) / manifest.template.path
        if not template.is_file():
            return {}
        return host_values.manifest_fields(template)

    @staticmethod
    def _oss_workflow_service_roles(manifest):
        """``{"workflowServiceRoles": [...]}`` from a validated manifest, or ``{}``.

        The Workflow API service roles the extension declares, which the host's
        registerFeature reads as the set it may register. Present only when the
        manifest declares some, so an entry without it means "declares none". The
        manifest schema has already refused an unknown or repeated role.
        """
        roles = list(manifest.workflowServiceRoles or [])
        return {"workflowServiceRoles": sorted(roles)} if roles else {}

    def _upload_extension_ui_notice(
        self, feature_id, bundle_path, version_root, upload
    ):
        """Upload ``THIRD-PARTY-LICENSES.txt`` from beside an extension's ``ui-bundle.js``.

        With the notice turned off nothing is uploaded. A UI build that wrote none
        is reported, and refused in strict mode (the default for a public
        publish), as a missing licence is everywhere else.
        """
        publishing = third_party.publishing
        if not publishing.notice_enabled(self.third_party_notice_mode, os.environ):
            return
        notice_file = Path(bundle_path).parent / third_party.NOTICE_FILE
        if notice_file.is_file():
            upload(
                notice_file,
                f"{version_root}/{third_party.NOTICE_FILE}",
                "text/plain; charset=utf-8",
            )
            return
        message = (
            f"Extension {feature_id}: its UI build wrote no {third_party.NOTICE_FILE} "
            f"beside {Path(bundle_path).name}"
        )
        if publishing.strict(os.environ, self.public):
            raise Exception(f"{message}; the publish is strict")
        self.console.print(f"[yellow]Third-party notice: {message}[/yellow]")

    def _upload_sample_feature_artifacts(
        self, feature_dir, manifest, bundle_path, packaged_template_path=None
    ):
        """Upload a built sample feature's artifacts to the artifact bucket.

        Uses a VERSION-FREE extension base, mirroring how the main template is
        published (see _upload_version_pointer, which keys off self.prefix not
        self.prefix_and_version):

            <prefix>/extensions/<id>/template.yaml      # version-free; newest publish wins
            <prefix>/extensions/<id>/latest.json        # version-free pointer
            <prefix>/extensions/<id>/<version>/ui-bundle.js
            <prefix>/extensions/<id>/<version>/<configPreset.path>
            <prefix>/extensions/<id>/<version>/manifest.json

        The template is version-free so the host's getFeatureLaunchUrl points at
        a stable URL (and a stack Update sees the newest template), while the
        version-specific artifacts live under a <version>/ subfolder that the
        feature template self-locates from its baked FEATURE_VERSION — so no
        version-bearing value is stored as a stale-able CloudFormation
        parameter. Returns the list of uploaded relative paths (relative to the
        extension base).
        """
        feature_id = manifest.featureId
        version = manifest.version
        extension_root = f"{self.prefix}/extensions/{feature_id}"
        version_root = f"{version}"
        uploaded = []

        def _put(body, rel_key, content_type):
            self.s3_client.put_object(
                Bucket=self.bucket,
                Key=f"{extension_root}/{rel_key}",
                Body=body,
                ContentType=content_type,
            )
            uploaded.append(rel_key)

        def _upload(local_path, rel_key, content_type):
            self.s3_client.upload_file(
                str(local_path),
                self.bucket,
                f"{extension_root}/{rel_key}",
                ExtraArgs={"ContentType": content_type},
            )
            uploaded.append(rel_key)

        # template.yaml — VERSION-FREE path; prefer the sam-packaged version
        # (CodeUri rewritten to s3://...). Bake two literals into the template
        # at publish time (NOT CloudFormation parameters — the CFN console's
        # "Update stack" wizard drops params on a template change, which left
        # FeatureArtifactPrefix empty and produced a `//<version>/` bad S3 key):
        #   <FEATURE_VERSION_TOKEN>          -> manifest.version
        #   <FEATURE_ARTIFACT_PREFIX_TOKEN>  -> <prefix>/extensions/<id>
        # The ui-deployer reads <prefix>/extensions/<id>/<version>/... — both
        # halves baked, so a stack Update can never carry a stale or empty
        # value.
        template_source = (
            packaged_template_path
            if packaged_template_path is not None
            else feature_dir / manifest.template.path
        )
        template_text = Path(template_source).read_text(encoding="utf-8")
        baked_text = template_text.replace("<FEATURE_VERSION_TOKEN>", version).replace(
            "<FEATURE_ARTIFACT_PREFIX_TOKEN>", extension_root
        )
        # The extension's own image bootstrap: the inline code, the release's
        # images.json and the bucket and prefix holding the layout.
        baked_text = self.bake_feature_bootstrap(baked_text)
        # The extension's images are keyed by its directory in images.json.
        scope = (Path(feature_dir) / manifest.template.path).parent.name
        # The baked values enter here, so the checks run on the baked text.
        try:
            baked_text = self.stamp_image_digests(
                baked_text, f"{feature_id} template.yaml", scope=scope
            )
            self.refuse_unresolved_tokens(baked_text, f"{feature_id} template.yaml")
            check_template_text(baked_text, f"{feature_id} template.yaml")
        except NonAsciiTemplateError as e:
            self.log_error(str(e))
            sys.exit(1)
        except Exception as e:  # noqa: BLE001 - a digest or token refusal
            self.log_error(str(e))
            sys.exit(1)
        _put(
            baked_text.encode("utf-8"),
            "template.yaml",
            "application/x-yaml",
        )
        self.published_extension_templates.append(
            {
                "featureId": feature_id,
                "version": version,
                "extensionBase": extension_root,
                "templateKey": f"{extension_root}/template.yaml",
                "workflowServiceRoles": bool(
                    getattr(manifest, "workflowServiceRoles", None)
                ),
            }
        )

        _upload(
            bundle_path,
            f"{version_root}/ui-bundle.js",
            "application/javascript",
        )
        # The licence file the extension's UI build writes beside its bundle
        # (src/ui/scripts/third-party-notices.mjs), uploaded beside it.
        self._upload_extension_ui_notice(feature_id, bundle_path, version_root, _upload)

        # Config preset — if the manifest declares one. The feature stack's
        # ui-deployer downloads it from
        # `<FeatureArtifactPrefix>/<version>/<configPreset.path>` at install to
        # call applyFeatureConfigPreset, so it MUST be uploaded at that same
        # relative path under the version subfolder.
        config_preset = getattr(manifest, "configPreset", None)
        if config_preset and getattr(config_preset, "path", None):
            preset_local = feature_dir / config_preset.path
            if preset_local.is_file():
                preset_ct = (
                    "application/x-yaml"
                    if preset_local.suffix.lower() in (".yaml", ".yml")
                    else "application/json"
                )
                _upload(
                    preset_local,
                    f"{version_root}/{config_preset.path}",
                    preset_ct,
                )
            else:
                self.log_error(
                    f"Feature {feature_id} declares configPreset.path "
                    f"'{config_preset.path}' but no file exists at {preset_local}"
                )
                sys.exit(1)

        # Agent source zip — if the manifest declares an agentSource. The
        # feature stack's CodeBuild project reads it from
        # `<FEATURE_ARTIFACT_PREFIX>/<version>/<artifactPath>` (Source.Location)
        # to build the AgentCore Runtime image at install, so it MUST be uploaded
        # at that same relative path under the version subfolder. The publisher
        # (publisher.build) already produced the zip at feature_dir/<artifactPath>.
        agent_source = getattr(manifest, "agentSource", None)
        if agent_source and getattr(agent_source, "artifactPath", None):
            agent_zip_local = feature_dir / agent_source.artifactPath
            if agent_zip_local.is_file():
                _upload(
                    agent_zip_local,
                    f"{version_root}/{agent_source.artifactPath}",
                    "application/zip",
                )
            else:
                self.log_error(
                    f"Feature {feature_id} declares agentSource.artifactPath "
                    f"'{agent_source.artifactPath}' but no file exists at "
                    f"{agent_zip_local} — the package step must produce it before "
                    f"upload. Check agentSource.package / packageCommand."
                )
                sys.exit(1)

        manifest_data = {
            "featureId": feature_id,
            "displayName": manifest.displayName,
            "version": version,
            "description": manifest.description,
            "iconUrl": manifest.iconUrl,
            "capabilities": list(manifest.capabilities),
            "defaultParameters": dict(manifest.defaultParameters),
            "marketplace": {
                "productCode": manifest.marketplace.productCode,
                "listingUrl": manifest.marketplace.listingUrl,
            },
        }
        # hostValueSources, from the template's HostValueSource parameter: a host
        # of 0.7.0 or later then passes HostValueSource=ssm at install.
        from idp_feature_sdk import host_values

        manifest_data.update(
            host_values.manifest_fields(host_values.load_template_text(baked_text))
        )
        _put(
            json.dumps(manifest_data, indent=2, sort_keys=True).encode("utf-8"),
            f"{version_root}/manifest.json",
            "application/json",
        )

        # Version-free pointer (mirrors idp-main-latest.json). Not read by the
        # host resolver at runtime (it reads catalog.json) — kept for parity and
        # ad-hoc inspection.
        latest_data = {
            "featureId": feature_id,
            "version": version,
            "displayName": manifest.displayName,
            "publishedAt": datetime.now(timezone.utc)
            .isoformat()
            .replace("+00:00", "Z"),
        }
        _put(
            json.dumps(latest_data, indent=2, sort_keys=True).encode("utf-8"),
            "latest.json",
            "application/json",
        )

        self.log_success(
            f"Uploaded {len(uploaded)} extension artifacts to "
            f"s3://{self.bucket}/{extension_root}/ ({feature_id} v{version})"
        )
        return sorted(uploaded)

    def build_main_template(
        self,
        webui_zipfile,
        components_needing_rebuild,
        sample_features_hash="",
        sample_features_list=None,
    ):
        """Build and package main template with smart detection.

        ``sample_features_hash`` / ``sample_features_list`` carry the result of
        :meth:`build_and_upload_sample_features` so the main template's
        PublishSampleFeature custom resource knows what to copy into the
        auto-created feature bucket and re-runs when the bundled feature
        source changes. Both default to empty so non-feature-platform builds
        (and callers that don't bundle features) work unchanged.
        """
        try:
            self.console.print("[bold cyan]BUILDING main[/bold cyan]")
            # Main template needs rebuilding, if any component needs rebuilding
            if components_needing_rebuild:
                self.console.print("[yellow]Main template needs rebuilding[/yellow]")
                # Validate Python syntax in src directory before building
                if not self._validate_python_syntax("src"):
                    raise Exception("Python syntax validation failed")

                # Build main template with progress indicator
                cmd = [
                    "sam",
                    "build",
                    "--parallel",
                    "--template-file",
                    "template.yaml",
                ]
                if self.use_container_flag and self.use_container_flag.strip():
                    cmd.append(self.use_container_flag)

                # Use spinner progress indicator for SAM build
                sam_build_start = time.time()
                success = False
                try:
                    with Progress(
                        SpinnerColumn(),
                        TextColumn("[progress.description]{task.description}"),
                        TimeElapsedColumn(),
                        console=self.console,
                        transient=False,
                    ) as progress:
                        task = progress.add_task(
                            "[cyan]Building main template (SAM build --parallel)...",
                            total=None,
                        )
                        success, result = self.run_subprocess_with_logging(
                            cmd, "Main template SAM build"
                        )
                        sam_build_elapsed = time.time() - sam_build_start
                        if success:
                            progress.update(
                                task,
                                description=f"[green]✓ SAM build completed in {sam_build_elapsed:.1f}s",
                            )
                        else:
                            progress.update(
                                task,
                                description=f"[red]✗ SAM build failed after {sam_build_elapsed:.1f}s",
                            )
                except Exception:
                    # Re-raise the exception to be caught by outer try/finally
                    raise

                if not success:
                    # Delete main template checksum on build failure
                    raise Exception("SAM build failed")

                self.console.print("[bold cyan]PACKAGING main[/bold cyan]")

                # Read the template
                with open(".aws-sam/build/template.yaml", "r") as f:
                    template_content = f.read()

                # Get configuration file list
                config_files_list = self.generate_config_file_list()
                config_files_json = json.dumps(config_files_list)

                # Sample document file list + content hash for the deploy-time
                # CopySampleFilesG2 custom resource. Hash over the curated files'
                # contents so a changed sample (even without a rename)
                # re-triggers the copy into the ConfigurationBucket.
                sample_files_list = self.generate_sample_file_list()
                sample_files_json = json.dumps(sample_files_list)
                sample_hash_material = "".join(
                    rel + self.get_file_checksum(os.path.join(self._SAMPLES_DIR, rel))
                    for rel in sample_files_list
                )
                samples_hash = hashlib.sha256(
                    sample_hash_material.encode()
                ).hexdigest()[:16]

                # Get various hashes
                workforce_url_file = "src/lambda/get-workforce-url/index.py"
                a2i_resources_file = "src/lambda/create_a2i_resources/index.py"
                cognito_client_file = "src/lambda/cognito_updater_hitl/index.py"

                workforce_url_hash = (
                    self.get_file_checksum(workforce_url_file)[:16]
                    if os.path.exists(workforce_url_file)
                    else ""
                )
                a2i_resources_hash = (
                    self.get_file_checksum(a2i_resources_file)[:16]
                    if os.path.exists(a2i_resources_file)
                    else ""
                )
                cognito_client_hash = (
                    self.get_file_checksum(cognito_client_file)[:16]
                    if os.path.exists(cognito_client_file)
                    else ""
                )

                # Replace tokens in template

                build_date_time = datetime.now(timezone.utc).strftime(
                    "%Y-%m-%d %H:%M:%S"
                )

                replacements = {
                    "<VERSION>": self.version,
                    "<BUILD_DATE_TIME>": build_date_time,
                    "<PUBLIC_SAMPLE_UDOP_MODEL>": self.public_sample_udop_model,
                    "<ARTIFACT_BUCKET_TOKEN>": self.bucket,
                    "<ARTIFACT_PREFIX_TOKEN>": self.prefix_and_version,
                    # Public template version-check defaults — substituted into
                    # template.yaml so the deployed stack's CloudFormation
                    # parameters default to the bucket/prefix the operator is
                    # publishing TO. This makes the Web UI "Update available"
                    # indicator work out of the box for whoever publishes (e.g.
                    # the public release publishes to aws-ml-blog-<region> with
                    # prefix `artifacts/genai-idp` and gets the indicator for
                    # free; private builders get a default that points at their
                    # own bucket/prefix).
                    #
                    # `prefix` is the version-stripped prefix (e.g.
                    # `artifacts/genai-idp`), so the resolver lists sibling
                    # versioned templates published by future `publish` runs.
                    "<PUBLIC_ARTIFACTS_BUCKET_TOKEN>": self.bucket,
                    "<PUBLIC_ARTIFACTS_PREFIX_TOKEN>": self.prefix,
                    "<WEBUI_ZIPFILE_TOKEN>": webui_zipfile,
                    "<HASH_TOKEN>": self.get_directory_checksum("./lib")[:16],
                    "<LAMBDA_HASH_TOKEN>": self.get_directory_checksum(
                        "./src/lambda/agentcore_gateway_manager"
                    )[:16],
                    # Include config_library + config processing code (Lambda, models, system defaults)
                    # This ensures UpdateConfiguration custom resource re-runs when processing logic changes
                    "<CONFIG_LIBRARY_HASH_TOKEN>": hashlib.sha256(
                        (
                            self.get_directory_checksum("config_library")
                            + self.get_directory_checksum(
                                "src/lambda/update_configuration"
                            )
                            + self.get_directory_checksum(
                                "lib/idp_common_pkg/idp_common/config"
                            )
                        ).encode()
                    ).hexdigest()[:16],
                    "<CONFIG_FILES_LIST_TOKEN>": config_files_json,
                    # Sample document binaries copied into the ConfigurationBucket
                    # under samples/ at deploy time (CopySampleFilesG2).
                    "<SAMPLES_HASH_TOKEN>": samples_hash,
                    "<SAMPLE_FILES_LIST_TOKEN>": sample_files_json,
                    "<WORKFORCE_URL_HASH_TOKEN>": workforce_url_hash,
                    "<A2I_RESOURCES_HASH_TOKEN>": a2i_resources_hash,
                    "<COGNITO_CLIENT_HASH_TOKEN>": cognito_client_hash,
                    "<FCC_DATASET_DEPLOYER_HASH_TOKEN>": self.get_directory_checksum(
                        "src/lambda/fcc_dataset_deployer"
                    )[:16],
                    "<OCR_BENCHMARK_DEPLOYER_HASH_TOKEN>": self.get_directory_checksum(
                        "src/lambda/ocr_benchmark_deployer"
                    )[:16],
                    "<docsplit_testset_deployer_HASH_TOKEN>": self.get_directory_checksum(
                        "src/lambda/docsplit_testset_deployer"
                    )[:16],
                    "<w2_dataset_deployer_HASH_TOKEN>": self.get_directory_checksum(
                        "src/lambda/w2_dataset_deployer"
                    )[:16],
                    "<extractbenchpro_dataset_deployer_HASH_TOKEN>": self.get_directory_checksum(
                        "src/lambda/extractbenchpro_dataset_deployer"
                    )[:16],
                    "<SAMPLE_FEATURES_HASH_TOKEN>": sample_features_hash,
                    "<SAMPLE_FEATURES_LIST_TOKEN>": json.dumps(
                        sample_features_list or []
                    ),
                    **self.image_bootstrap_replacements(template_content),
                }

                self.log_verbose("Inline edit main template to replace:")
                for token, value in replacements.items():
                    self.log_verbose(f"   {token} with: {value}")
                    template_content = template_content.replace(token, value)

                build_packaged_template_path = ".aws-sam/build/idp-main.yaml"
                template_content = self.stamp_image_digests(
                    template_content, "the main template"
                )
                self.refuse_unresolved_tokens(template_content, "the main template")

                # Write the modified template to the build directory
                with open(build_packaged_template_path, "w") as f:
                    f.write(template_content)

                # `sam package` below uploads the nested templates `sam build`
                # copied beside this one, so they are stamped and checked here
                # with it; the substituted tokens enter at this point too.
                check_template_text(template_content, build_packaged_template_path)
                for nested_path in nested_build_templates(
                    template_content, ".aws-sam/build"
                ):
                    nested_text = Path(nested_path).read_text(encoding="utf-8")
                    stamped = self.stamp_image_digests(nested_text, nested_path)
                    self.refuse_unresolved_tokens(stamped, nested_path)
                    if stamped != nested_text:
                        Path(nested_path).write_text(stamped, encoding="utf-8")
                    check_template_file(nested_path)

                # Package the template from the build directory with progress indicator
                original_cwd = os.getcwd()
                os.chdir(".aws-sam/build")
                cmd = self.main_package_command("idp-main.yaml")
                self.log_verbose(
                    f"Running main template SAM package command: {' '.join(cmd)}"
                )

                # Use spinner progress indicator for SAM package
                sam_package_start = time.time()
                with Progress(
                    SpinnerColumn(),
                    TextColumn("[progress.description]{task.description}"),
                    TimeElapsedColumn(),
                    console=self.console,
                    transient=False,
                ) as progress:
                    task = progress.add_task(
                        "[cyan]Packaging main template (SAM package)...", total=None
                    )
                    success, result = self.run_subprocess_with_logging(
                        cmd, "Main template SAM package"
                    )
                    sam_package_elapsed = time.time() - sam_package_start
                    if success:
                        progress.update(
                            task,
                            description=f"[green]✓ SAM package completed in {sam_package_elapsed:.1f}s",
                        )
                    else:
                        progress.update(
                            task,
                            description=f"[red]✗ SAM package failed after {sam_package_elapsed:.1f}s",
                        )

                os.chdir(original_cwd)
                if not success:
                    raise Exception("SAM package failed")

                # Print main template build summary
                total_main_build_time = sam_build_elapsed + sam_package_elapsed
                self.console.print(
                    f"[dim]Main template: build={sam_build_elapsed:.1f}s, package={sam_package_elapsed:.1f}s, total={total_main_build_time:.1f}s[/dim]"
                )
            else:
                self.console.print("[green]✅ Main template is up to date[/green]")

            # Upload templates
            packaged_template_path = ".aws-sam/idp-main.yaml"
            templates = [
                (f"{self.prefix}/{self.main_template}", "Main template"),
                (
                    f"{self.prefix}/{self.main_template.replace('.yaml', f'_{self.version}.yaml')}",
                    "Versioned main template",
                ),
            ]

            for s3_key, description in templates:
                if components_needing_rebuild:
                    if not os.path.exists(packaged_template_path):
                        self.console.print(
                            f"[red]Error: Packaged template not found at {packaged_template_path}[/red]"
                        )
                        raise Exception(packaged_template_path + " missing")
                    self._upload_template_to_s3(
                        packaged_template_path, s3_key, description
                    )
                else:
                    self._check_and_upload_template(
                        packaged_template_path, s3_key, description
                    )

            # Write/overwrite the latest-version pointer at the (version-
            # stripped) prefix. The Web UI's getLatestPublishedVersion resolver
            # GetObjects this ONE known key (no ListObjectsV2 — works on the
            # public release bucket) to drive the Build Info "update available"
            # indicator. templateUrl points at the versioned template just
            # uploaded above.
            self._upload_version_pointer()

            # Validate the template
            if self.skip_validation:
                self.console.print(
                    "[yellow]⚠️  Skipping CloudFormation template validation[/yellow]"
                )
            else:
                template_url = f"https://s3.{self.region}.amazonaws.com/{self.bucket}/{templates[0][0]}"
                self.console.print(f"[cyan]Validating template: {template_url}[/cyan]")
                self.cf_client.validate_template(TemplateURL=template_url)
                self.console.print("[green]✅ Template validation passed[/green]")

        except ClientError as e:
            # Delete checksum on template validation failure
            self._delete_checksum_file(".checksum")
            self.console.print(
                "[red]❌ CloudFormation template validation failed[/red]"
            )
            self.console.print(str(e), style="red", markup=False)
            sys.exit(1)
        except Exception as e:
            # Delete checksum on any failure to force rebuild next time
            self._delete_checksum_file(".checksum")
            self.console.print("[red]❌ Main template build failed:[/red]")
            self.console.print(str(e), style="red", markup=False)
            sys.exit(1)

    def get_source_files_checksum(self, directory):
        """Get checksum of only source code files in a directory"""
        if not os.path.exists(directory):
            return ""

        # Cache directory checksums to avoid recalculation
        cache_key = f"source_checksum_{directory}"
        if hasattr(self, "_checksum_cache") and cache_key in self._checksum_cache:
            return self._checksum_cache[cache_key]

        if not hasattr(self, "_checksum_cache"):
            self._checksum_cache = {}

        # Use os.scandir for better performance than os.walk
        checksums = []
        file_count = 0

        # Define patterns once
        source_extensions = {
            ".py",
            ".js",
            ".ts",
            ".jsx",
            ".tsx",
            ".yaml",
            ".yml",
            ".json",
            ".txt",
            ".toml",
            ".cfg",
            ".ini",
            ".graphql",
        }
        exclude_dirs = {
            "__pycache__",
            ".pytest_cache",
            ".ruff_cache",
            "build",
            "dist",
            ".aws-sam",
            "node_modules",
            ".git",
            ".vscode",
            ".idea",
            "test-reports",
            ".coverage",
            "htmlcov",
            "coverage_html_report",
            "tests",
            "test",
        }

        def process_directory(dir_path):
            nonlocal file_count
            files_to_process = []
            try:
                with os.scandir(dir_path) as entries:
                    for entry in entries:
                        if entry.is_dir():
                            # Skip excluded directories by name and by suffix (e.g., *.egg-info)
                            if (
                                entry.name not in exclude_dirs
                                and not entry.name.startswith(".")
                                and not entry.name.endswith(".egg-info")
                            ):
                                process_directory(entry.path)
                        elif entry.is_file():
                            name = entry.name
                            if (
                                not name.startswith(".")
                                and not name.endswith(
                                    (".pyc", ".pyo", ".pyd", ".so", ".log", ".checksum")
                                )
                                and not name.startswith("test_")
                                and not name.endswith("_test.py")
                            ):
                                _, ext = os.path.splitext(name)
                                if (
                                    ext.lower() in source_extensions
                                    or name
                                    in {
                                        "Dockerfile",
                                        "Makefile",
                                        "requirements.txt",
                                        "setup.py",
                                        "setup.cfg",
                                    }
                                    or "template" in name.lower()
                                ):
                                    files_to_process.append(entry.path)

                # Sort files for deterministic order
                for file_path in sorted(files_to_process):
                    relative_path = os.path.relpath(file_path, directory)
                    file_checksum = self.get_file_checksum(file_path)
                    combined = f"{relative_path}:{file_checksum}"
                    checksums.append(hashlib.sha256(combined.encode()).hexdigest())
                    file_count += 1

            except (OSError, PermissionError):
                pass  # Skip inaccessible directories

        process_directory(directory)

        if self.verbose:
            self.console.print(
                f"[dim]Checksummed {file_count} source files in {directory}[/dim]"
            )

        # Combine all checksums
        combined = "".join(sorted(checksums))  # Sort for consistency
        result = hashlib.sha256(combined.encode()).hexdigest()

        # Cache the result
        self._checksum_cache[cache_key] = result
        return result

    def get_component_checksum(self, *paths):
        """Get combined checksum for component paths (source files only)"""
        # Use instance-level cache to avoid recalculating same paths
        if not hasattr(self, "_component_checksum_cache"):
            self._component_checksum_cache = {}

        # Include bucket and prefix in cache key to force rebuild when they change
        cache_key = (
            tuple(sorted(paths)),
            self.bucket,
            self.prefix_and_version,
            self.region,
        )
        if cache_key in self._component_checksum_cache:
            return self._component_checksum_cache[cache_key]

        checksums = []
        for path in paths:
            if os.path.isfile(path):
                # For individual files, use file checksum
                checksums.append(self.get_file_checksum(path))
            elif os.path.isdir(path):
                # For directories, use source files checksum
                checksums.append(self.get_source_files_checksum(path))

        # Include deployment context in checksum calculation
        combined = (
            "".join(checksums)
            + (self.bucket or "")
            + (self.prefix_and_version or "")
            + (self.region or "")
        )
        result = hashlib.sha256(combined.encode()).hexdigest()

        # Cache the result
        self._component_checksum_cache[cache_key] = result
        return result

    def image_bootstrap_replacements(self, template_content=""):
        """The tokens of the image bootstrap in a template.

        ``<IMAGE_BOOTSTRAP_CODE_TOKEN>`` becomes the inline code, built from the
        checkout being published (the working directory), as one double-quoted YAML
        scalar. The two manifest tokens name the published image list's
        content-addressed key (``.../images/manifests/sha256-<hex>.json``, which a
        re-publish of the version cannot replace) and its SHA-256
        (``publish_image_layout``); a publish with no image leaves both empty, and
        the bootstrap then copies nothing.
        """
        upload = getattr(self, "layout_upload", None)
        replacements = {
            "<IMAGES_MANIFEST_KEY_TOKEN>": upload.manifest_key if upload else "",
            "<IMAGES_MANIFEST_SHA256_TOKEN>": upload.manifest_sha256 if upload else "",
        }
        if image_bootstrap_inline.PLACEHOLDER in template_content:
            code = image_bootstrap_inline.build_inline_code(Path.cwd())
            replacements[image_bootstrap_inline.PLACEHOLDER] = (
                image_bootstrap_inline.yaml_scalar(code)
            )
        return replacements

    def bake_feature_bootstrap(self, text):
        """``text`` (an extension template) with its image bootstrap's tokens set.

        An extension stack copies its own images from the release's layout with the
        main stack's bootstrap: the same inline code, the same ``images.json`` (it
        lists every image of the release, and the extension's ``Stacks`` property
        selects its own), and the artifacts bucket and prefix the layout is under,
        which the bootstrap's role may read. The template has been through
        ``sam package`` by now, which may quote a value, so the code token is
        replaced together with any quotes around it: the code is one JSON string,
        which is a complete YAML double-quoted scalar.
        """
        replacements = self.image_bootstrap_replacements(text)
        return image_publish.bake_bootstrap_tokens(
            text,
            code=replacements.get(image_bootstrap_inline.PLACEHOLDER),
            manifest_key=replacements["<IMAGES_MANIFEST_KEY_TOKEN>"],
            manifest_sha256=replacements["<IMAGES_MANIFEST_SHA256_TOKEN>"],
            bucket=self.bucket,
            prefix=self.prefix,
        )

    def get_component_dependencies(self):
        """Map each component to its dependencies for smart rebuild detection"""
        # The image bootstrap's inline code is built from these files, so an edit
        # to any of them must rebuild the main template.
        bootstrap_sources = [
            "./" + str(image_bootstrap_inline.SOURCE_DIR_IN_CHECKOUT / name)
            for name in image_bootstrap_inline.SOURCE_NAMES
        ]
        main_deps = [
            "./src",
            "template.yaml",
            "./config_library",
            LIB_DEPENDENCY,
            *bootstrap_sources,
            # The digests stamped into the main template and its nested copies,
            # and the manifest hash ImageBootstrap checks; from the prebuilt layout
            # when there is one. getattr, because scripts/tests/gate_premises.py
            # reads this map with ``self`` None.
            os.path.join(
                getattr(self, "image_layout_dir", IMAGE_LAYOUT_DIR),
                image_publish.IMAGES_MANIFEST,
            ),
        ]

        dependencies = {
            # Main template components
            "main": main_deps,
            # Nested components (includes all nested stacks - core and optional)
            "nested/api-resolvers": [
                LIB_DEPENDENCY,
                "nested/api-resolvers/src",
                "nested/api-resolvers/template.yaml",
            ],
            "nested/bedrockkb": [
                "nested/bedrockkb/src",
                "nested/bedrockkb/template.yaml",
            ],
            "nested/multi-doc-discovery": [
                LIB_DEPENDENCY,
                "nested/multi-doc-discovery/template.yaml",
                "src/lambda/multi_doc_discovery",
            ],
            # Workflows (EnableWorkflows=true only).
            "nested/workflows": [
                "nested/workflows/src/workflows_api",
                "nested/workflows/template.yaml",
            ],
            # Unified pattern (combines BDA + Pipeline)
            "patterns/unified": [
                LIB_DEPENDENCY,
                "patterns/unified/src",
                "patterns/unified/template.yaml",
                "patterns/unified/statemachine",
            ],
            # Feature Platform plumbing nested stack — InstalledFeatures DDB
            # table + resolver Lambdas. Deployed only when
            # EnableFeaturePlatform=true; built unconditionally so the nested
            # template URL the main stack references always resolves.
            "feature-platform/main-stack-extensions": [
                "feature-platform/main-stack-extensions/lambdas",
                "feature-platform/main-stack-extensions/template.yaml",
            ],
            "lib": [
                "./lib/idp_common_pkg"
            ],  # Include entire package, not just idp_common subdir
        }
        return dependencies

    def _component_dependency_checksums(self, component, deps, record_missing=True):
        """Per-dependency checksums a component's rebuild decision compares.

        ``record_missing`` keeps an absent dependency as an empty checksum, as the
        change-detection path always has; the forced-rebuild path leaves it out.
        """
        checksums = {}
        for dep in deps:
            if os.path.isfile(dep):
                checksums[dep] = self.get_file_checksum(dep)
            elif os.path.isdir(dep):
                checksums[dep] = self.get_source_files_checksum(dep)
            elif record_missing:
                checksums[dep] = ""
        return checksums

    def get_components_needing_rebuild(self):
        """Determine which components need rebuilding based on dependency changes"""
        dependencies = self.get_component_dependencies()
        components_to_rebuild = []

        # Cache checksums to avoid recalculating for shared dependencies (like ./lib)

        for component, deps in dependencies.items():
            # Use standard checksum file format: directory/.checksum
            if component == "main":
                checksum_file = ".checksum"
            elif component == "lib":
                checksum_file = "lib/.checksum"
            else:
                checksum_file = f"{component}/.checksum"

            # Calculate individual checksums for each dependency
            current_dep_checksums = self._component_dependency_checksums(
                component, deps
            )

            # Combine checksums for overall comparison (include deployment context)
            combined_checksum = hashlib.sha256(
                (
                    "".join(current_dep_checksums.values())
                    + (self.bucket or "")
                    + (self.prefix_and_version or "")
                    + (self.region or "")
                ).encode()
            ).hexdigest()

            needs_rebuild = True
            changed_deps = []

            if os.path.exists(checksum_file):
                try:
                    with open(checksum_file, "r") as f:
                        stored_data = json.load(f)
                    stored_checksum = stored_data.get("combined", "")
                    stored_dep_checksums = stored_data.get("dependencies", {})

                    needs_rebuild = combined_checksum != stored_checksum

                    # Identify which specific dependencies changed
                    if needs_rebuild:
                        for dep, current_cs in current_dep_checksums.items():
                            stored_cs = stored_dep_checksums.get(dep, "")
                            if current_cs != stored_cs:
                                changed_deps.append(dep)
                except (json.JSONDecodeError, KeyError):
                    # Old format or corrupted - rebuild and show all deps
                    changed_deps = deps
            else:
                # No checksum file - show all deps as changed
                changed_deps = deps

            if needs_rebuild:
                components_to_rebuild.append(
                    {
                        "component": component,
                        "dependencies": deps,
                        "changed_dependencies": changed_deps,
                        "checksum_file": checksum_file,
                        "current_checksum": combined_checksum,
                        "current_dep_checksums": current_dep_checksums,
                    }
                )
                if component == "lib":  # update _is_lib_changed
                    self._is_lib_changed = True

                # Show only changed dependencies
                if changed_deps:
                    change_msg = (
                        "changed"
                        if len(changed_deps) < len(deps)
                        else "new/no previous build"
                    )
                    self.console.print(
                        f"[yellow]📝 {component} needs rebuild ({change_msg}):[/yellow]"
                    )
                    for dep in changed_deps:
                        self.console.print(f"[yellow]   • {dep}[/yellow]")

        return components_to_rebuild

    def clear_component_cache(self, component):
        """Clear build cache for a specific component.

        For main component, only clears the 'build' subdirectory to preserve
        the image layout and caches under .aws-sam/images.
        """
        if component == "main":
            # For main, only clear the build subdirectory, NOT .aws-sam/images
            sam_build_dir = ".aws-sam/build"
            if os.path.exists(sam_build_dir):
                self.log_verbose(
                    f"Clearing SAM build cache for {component}: {sam_build_dir}"
                )
                try:
                    shutil.rmtree(sam_build_dir)
                except (FileNotFoundError, OSError) as e:
                    self.log_verbose(f"Warning: Error clearing SAM cache: {e}")
        else:
            sam_dir = os.path.join(component, ".aws-sam")
            if os.path.exists(sam_dir):
                self.log_verbose(
                    f"Clearing entire SAM cache for {component}: {sam_dir}"
                )
                try:
                    shutil.rmtree(sam_dir)
                except (FileNotFoundError, OSError) as e:
                    self.log_verbose(
                        f"Warning: Error clearing SAM cache (may already be deleted): {e}"
                    )
                    # Try alternative cleanup method for broken symlinks
                    try:
                        subprocess.run(["rm", "-rf", sam_dir], check=False)
                    except Exception as e2:
                        self.log_verbose(f"Alternative cleanup also failed: {e2}")

    def _validate_python_syntax(self, directory):
        """Validate Python syntax in all .py files in the directory"""

        for root, dirs, files in os.walk(directory):
            for file in files:
                if file.endswith(".py"):
                    file_path = os.path.join(root, file)
                    try:
                        py_compile.compile(file_path, doraise=True)
                    except py_compile.PyCompileError as e:
                        self.console.print(
                            f"[red]❌ Python syntax error in {file_path}[/red]"
                        )
                        self.console.print(str(e), style="red", markup=False)
                        return False
        return True

    def _resolve_lint_tool(self, spec):
        """The command that runs a pinned linter, or None after reporting why not.

        ``spec`` is ``(tool, package, Makefile variable)``; see
        `resolve_pinned_tool`.
        """
        tool, package, variable = spec
        pin = read_makefile_pin(variable)
        try:
            command, how = resolve_pinned_tool(
                tool,
                package,
                pin,
                pin_source=f"{variable} in the Makefile",
                env=self.tool_environment(),
            )
        except PinnedToolUnavailable as e:
            self.console.print(f"[red]❌ Cannot run {tool}:[/red]")
            self.console.print(str(e), style="red", markup=False)
            return None
        self.console.print(f"[dim]Using {how}[/dim]")
        return command

    def _validate_python_linting(self):
        """Validate Python linting"""
        if not self.lint_enabled:
            return True

        self.console.print("[cyan]🔍 Running Python linting...[/cyan]")

        ruff = self._resolve_lint_tool(RUFF_TOOL)
        if ruff is None:
            return False

        # Run ruff check (same as GitLab CI lint-cicd)
        result = subprocess.run(
            [*ruff, "check"],
            capture_output=True,
            text=True,
            env=self.tool_environment(),
        )
        if result.returncode != 0:
            self.console.print("[red]❌ Ruff linting failed![/red]")
            self.console.print(result.stdout, style="red", markup=False)
            return False

        # Run ruff format check (same as GitLab CI lint-cicd)
        result = subprocess.run(
            [*ruff, "format", "--check"],
            capture_output=True,
            text=True,
            env=self.tool_environment(),
        )
        if result.returncode != 0:
            self.console.print("[red]❌ Code formatting check failed![/red]")
            self.console.print(result.stdout, style="red", markup=False)
            return False

        self.console.print("[green]✅ Python linting passed[/green]")
        return True

    def _validate_cfn_lint(self):
        """Validate CloudFormation templates with cfn-lint after build/package"""
        if not self.lint_enabled:
            return True

        self.console.print(
            "[cyan]🔍 Running CloudFormation linting (cfn-lint) on packaged templates...[/cyan]"
        )

        # A linter that is not there is a failure, not a skip: reporting success
        # over a check that never ran is what made a missing cfn-lint invisible
        # in a publish log. `--lint off` is the explicit way to skip it.
        cfn_lint = self._resolve_lint_tool(CFN_LINT_TOOL)
        if cfn_lint is None:
            return False

        all_errors = []
        all_warnings = []

        # List of templates to lint (packaged templates after token replacement)
        templates_to_lint = []

        # The GovCloud template, and a headless publish for a GovCloud Region, keep
        # resource types (CloudFront, AppSync) the transformer strips later in the
        # publish flow and that do not exist in those Regions, so linting the main
        # template there always fails and it is skipped. For a headless publish into
        # a GovCloud Region an idp-headless.yaml already on disk is linted in its
        # place; it is a previous run's, because the headless template is generated
        # after this step. A headless publish for a commercial Region (every release
        # Region publishes with --headless) lints the main and nested templates
        # exactly as a standard publish does: they are the release's standard
        # templates.
        main_packaged = ".aws-sam/idp-main.yaml"
        gov_region = str(self.region or "").startswith("us-gov-")
        headless_in_gov = self.headless and gov_region
        if headless_in_gov:
            headless_packaged = ".aws-sam/idp-headless.yaml"
            if os.path.exists(headless_packaged):
                templates_to_lint.append(("Headless template", headless_packaged))
            else:
                self.console.print(
                    "[dim]Skipping main template lint — headless transformation runs later.[/dim]"
                )
        elif self.govcloud:
            self.console.print(
                "[dim]Skipping main template lint — GovCloud transformation runs later.[/dim]"
            )
        elif os.path.exists(main_packaged):
            templates_to_lint.append(("Main template", main_packaged))

        # Nested templates (packaged versions): every one, in every publish,
        # headless and GovCloud included. No nested directory is skipped by name.
        nested_dir = "nested"
        if os.path.exists(nested_dir):
            for nested_name in os.listdir(nested_dir):
                nested_packaged = os.path.join(
                    nested_dir, nested_name, ".aws-sam", "packaged.yaml"
                )
                if os.path.exists(nested_packaged):
                    templates_to_lint.append((f"Nested/{nested_name}", nested_packaged))

        # Pattern templates (packaged versions)
        patterns_dir = "patterns"
        if os.path.exists(patterns_dir):
            for pattern_name in os.listdir(patterns_dir):
                pattern_packaged = os.path.join(
                    patterns_dir, pattern_name, ".aws-sam", "packaged.yaml"
                )
                if os.path.exists(pattern_packaged):
                    templates_to_lint.append(
                        (f"Patterns/{pattern_name}", pattern_packaged)
                    )

        if not templates_to_lint:
            self.console.print(
                "[yellow]⚠️  No packaged templates found to lint[/yellow]"
            )
            return True

        # Lint each template
        for template_name, template_path in templates_to_lint:
            self.log_verbose(f"Linting {template_name}: {template_path}")

            result = subprocess.run(
                [*cfn_lint, template_path],
                capture_output=True,
                text=True,
                env=self.tool_environment(),
            )

            if result.returncode != 0:
                output = result.stdout + result.stderr
                lines = output.strip().split("\n") if output.strip() else []

                # Separate errors from warnings
                # cfn-lint output lines start with the rule code (e.g., "E3003 ..." or
                # "W1030 ..."). Use regex matching so that rule codes elsewhere in the
                # message (e.g., ARN prefixes like "AWS::EC2::") don't cause
                # misclassification.
                import re

                for line in lines:
                    stripped = line.strip()
                    if not stripped:
                        continue
                    if re.match(r"^E\d{4}\b", stripped):
                        all_errors.append(f"[{template_name}] {line}")
                    elif re.match(r"^W\d{4}\b", stripped):
                        all_warnings.append(f"[{template_name}] {line}")

        # Report results
        if all_errors:
            self.console.print("[red]❌ CloudFormation linting found errors:[/red]")
            for line in all_errors[:10]:  # Show first 10 errors
                self.console.print(f"[red]  {line}[/red]")
            if len(all_errors) > 10:
                self.console.print(
                    f"[red]  ... and {len(all_errors) - 10} more errors[/red]"
                )
            return False

        if all_warnings:
            self.console.print(
                f"[yellow]⚠️  CloudFormation linting found {len(all_warnings)} warnings (continuing):[/yellow]"
            )
            for line in all_warnings[:5]:  # Show first 5 warnings
                self.console.print(f"[dim]  {line}[/dim]")
            if len(all_warnings) > 5:
                self.console.print(
                    f"[dim]  ... and {len(all_warnings) - 5} more warnings[/dim]"
                )

        self.console.print(
            f"[green]✅ CloudFormation linting passed ({len(templates_to_lint)} templates checked)[/green]"
        )
        return True

    def compute_directory_hash(self, directory):
        """Compute hash of actual directory contents for layer versioning."""
        if not os.path.exists(directory):
            return ""

        checksums = []
        for root, dirs, files in os.walk(directory):
            dirs.sort()  # Consistent ordering
            for file in sorted(files):
                file_path = os.path.join(root, file)
                if os.path.isfile(file_path):
                    # Include relative path and content in hash for accuracy
                    rel_path = os.path.relpath(file_path, directory)
                    file_hash = self.get_file_checksum(file_path)
                    checksums.append(f"{rel_path}:{file_hash}")

        combined = "\n".join(checksums)
        return hashlib.sha256(combined.encode()).hexdigest()[:8]

    def _verify_packaged_templates_exist(self, components_needing_rebuild):
        """Verify that packaged templates exist for components NOT needing rebuild.

        If a component's checksum says it's up-to-date but the packaged.yaml is missing,
        add it to the rebuild list. This handles cases where .aws-sam/ was deleted
        but .checksum file still exists.
        """
        dependencies = self.get_component_dependencies()

        for component in dependencies.keys():
            if component in ["main", "lib"]:
                continue  # Main and lib don't have packaged templates

            # Check if component is already marked for rebuild
            already_marked = any(
                item["component"] == component for item in components_needing_rebuild
            )
            if already_marked:
                continue

            # Check if packaged.yaml exists
            packaged_path = os.path.join(component, ".aws-sam", "packaged.yaml")
            if not os.path.exists(packaged_path):
                self.console.print(
                    f"[yellow]⚠️  {component}/packaged.yaml missing - forcing rebuild[/yellow]"
                )

                # Get component's dependencies for rebuild info
                deps = dependencies.get(component, [])
                current_dep_checksums = self._component_dependency_checksums(
                    component, deps, record_missing=False
                )

                combined_checksum = hashlib.sha256(
                    (
                        "".join(current_dep_checksums.values())
                        + (self.bucket or "")
                        + (self.prefix_and_version or "")
                        + (self.region or "")
                    ).encode()
                ).hexdigest()

                components_needing_rebuild.append(
                    {
                        "component": component,
                        "dependencies": deps,
                        "changed_dependencies": ["packaged.yaml missing"],
                        "checksum_file": f"{component}/.checksum",
                        "current_checksum": combined_checksum,
                        "current_dep_checksums": current_dep_checksums,
                    }
                )

    def _delete_checksum_file(self, checksum_path):
        """Delete checksum file - handles both component paths and direct file paths"""
        if os.path.isdir(checksum_path):
            # If it's a directory, look for .checksum inside it
            checksum_file = os.path.join(checksum_path, ".checksum")
        else:
            # If it's already a file path, use it directly
            checksum_file = checksum_path

        if os.path.exists(checksum_file):
            os.remove(checksum_file)
            self.log_verbose(f"Deleted checksum file: {checksum_file}")

    def update_component_checksum(self, components_needing_rebuild):
        """Update checksum with individual dependency tracking"""
        for item in components_needing_rebuild:
            current_checksum = item["current_checksum"]
            current_dep_checksums = item["current_dep_checksums"]
            checksum_file = item["checksum_file"]

            # Store both combined checksum and individual dependency checksums
            checksum_data = {
                "combined": current_checksum,
                "dependencies": current_dep_checksums,
            }

            with open(os.path.join(".", checksum_file), "w") as f:
                json.dump(checksum_data, f, indent=2)
            self.log_verbose(f"Updated checksum for {item['component']}")

    def smart_rebuild_detection(self):
        self.console.print(
            "[cyan]🔍 Analyzing component dependencies for smart rebuilds...[/cyan]"
        )

        components_to_rebuild = self.get_components_needing_rebuild()

        # Safety check: verify packaged.yaml files exist for components marked as up-to-date
        # This handles cases where .aws-sam/ was deleted but .checksum file still exists
        self._verify_packaged_templates_exist(components_to_rebuild)

        components_names = []
        for item in components_to_rebuild:
            components_names.append(item["component"])

        if not components_to_rebuild:
            self.console.print("[green]✅ No components need rebuilding[/green]")
            return []
        self.console.print(
            f"[yellow]📦 {len(components_to_rebuild)} components need rebuilding:[/yellow]"
        )
        self.console.print(f"   📚 Components: {', '.join(components_names)}")
        return components_to_rebuild

    def print_outputs(self):
        """Print final outputs using Rich table formatting"""

        # Generate S3 URL for the main template
        template_url = f"https://s3.{self.region}.amazonaws.com/{self.bucket}/{self.prefix}/{self.main_template}"

        # URL encode the template URL for use in the CloudFormation console URL
        encoded_template_url = quote(template_url, safe=":/?#[]@!$&'()*+,;=")
        launch_url = f"https://{self.region}.console.aws.amazon.com/cloudformation/home?region={self.region}#/stacks/create/review?templateURL={encoded_template_url}&stackName=IDP"

        # Display deployment information first
        self.console.print("\n[bold cyan]Deployment Information:[/bold cyan]")
        self.console.print(f"  • Region: [yellow]{self.region}[/yellow]")
        self.console.print(f"  • Bucket: [yellow]{self.bucket}[/yellow]")
        self.console.print(
            f"  • Template Path: [yellow]{self.prefix}/{self.main_template}[/yellow]"
        )
        self.console.print(
            f"  • Public Access: [yellow]{'Yes' if self.public else 'No'}[/yellow]"
        )

        # Set public ACLs if requested
        self.set_public_acls()

        # Then prove the keys this run is about to advertise are actually readable
        # by the anonymous callers that will fetch them.
        self.verify_public_readability()

        # Display hyperlinks with complete URLs as the display text
        self.console.print("\n[bold green]Deployment Outputs[/bold green]")

        # 1-Click Launch hyperlink with full URL as display text
        self.console.print("\n[cyan]1-Click Launch (creates new stack):[/cyan]")
        launch_link = f"[link={launch_url}]{launch_url}[/link]"
        self.console.print(f"  {launch_link}")

        # Template URL hyperlink with full URL as display text
        self.console.print("\n[cyan]Template URL (for updating existing stack):[/cyan]")
        template_link = f"[link={template_url}]{template_url}[/link]"
        self.console.print(f"  {template_link}")

    def verify_public_readability(self):
        """Confirm, anonymously, that the keys a public publish advertises are readable.

        `set_public_acls` applying an ACL is not the same as the object being
        reachable by the caller that will fetch it: the CloudFormation console
        fetching a template, and every deployed Web UI polling the version
        pointer, arrive with no credentials. Both #962 and #963 were cases where
        a key the run advertised was never made readable, and neither was
        detectable from the publish output — the publish reported success and the
        consumer failed silently much later. This closes that gap by checking
        the advertised keys the way a consumer reaches them, with an UNSIGNED
        client, so no credential in the publishing shell can mask the result.

        A 403/404 fails the publish: the artifacts are uploaded, but the release
        is not usable and must not be announced. A transport failure (no egress
        to the public S3 endpoint, a proxy in the way) is reported as unverified
        rather than failed, because it says nothing about the object's ACL.
        """
        if not self.public:
            return

        checks = [
            (f"{self.prefix}/{self.main_template}", "main template (Launch Stack)"),
            (
                f"{self.prefix}/{self.main_template.replace('.yaml', f'_{self.version}.yaml')}",
                "versioned main template",
            ),
            (self.version_pointer_key(), "version pointer (update indicator)"),
            *(
                (key, "third-party notice")
                for key in self.third_party_notice_keys()
                if self.third_party_notice_published
            ),
        ]
        sources_upload = getattr(self, "sources_upload", None)
        if sources_upload is not None:
            checks.append((sources_upload.manifest_key, "third-party sources manifest"))
        for upload in getattr(self, "extension_sources_uploads", None) or []:
            checks.append(
                (upload.manifest_key, "extension third-party sources manifest")
            )

        self.console.print(
            "\n[cyan]Verifying anonymous readability of advertised keys...[/cyan]"
        )
        anon = boto3.client(
            "s3", region_name=self.region, config=Config(signature_version=UNSIGNED)
        )

        unreadable, unverified = [], []
        for key, description in checks:
            try:
                anon.head_object(Bucket=self.bucket, Key=key)
                self.console.print(f"  [green]✅ {description}[/green] — {key}")
            except ClientError as e:
                code = e.response.get("Error", {}).get("Code", "")
                status = (
                    e.response.get("ResponseMetadata", {}).get("HTTPStatusCode") or code
                )
                unreadable.append((key, description, status))
                self.console.print(
                    f"  [red]❌ {description}[/red] — {key} answered {status}"
                )
            except (BotoCoreError, OSError) as e:  # no egress / proxy / DNS
                unverified.append((key, description, str(e)))
                self.console.print(
                    f"  [yellow]⚠️  {description}[/yellow] — could not check ({e})"
                )

        if unreadable:
            detail = "\n".join(
                f"  - {key} ({description}) answered {status}"
                for key, description, status in unreadable
            )
            raise Exception(
                "Artifacts uploaded, but these advertised keys are NOT anonymously "
                f"readable, so the release must not be announced:\n{detail}\n"
                "Object ACLs are what grants public read on the release buckets "
                "(measured 2026-09-18), so check Object Ownership / Public Access "
                "Block on the bucket and re-run."
            )
        if unverified:
            self.console.print(
                "[yellow]⚠️  Anonymous readability UNVERIFIED for "
                f"{len(unverified)} key(s) — this shell could not reach the public "
                "S3 endpoint. Verify from a credential-free shell with egress "
                "before announcing.[/yellow]"
            )
        else:
            self.console.print(
                "[green]✅ All advertised keys are anonymously readable[/green]"
            )

    def _set_optional_key_public(self, key):
        """Apply `public-read` to one key, treating an absent key as a no-op.

        The explicit-key loop in `set_public_acls` heads then ACLs, so it raises
        on a key that was never written. That is the right behaviour for the main
        templates, whose absence is a broken publish, and the wrong behaviour for
        a best-effort artifact like the version pointer.
        """
        try:
            self.s3_client.head_object(Bucket=self.bucket, Key=key)
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "")
            if code in ("404", "NoSuchKey", "NotFound"):
                self.console.print(
                    f"[yellow]⚠️  {key} not present; skipping its ACL[/yellow]"
                )
                return
            raise
        self.s3_client.put_object_acl(Bucket=self.bucket, Key=key, ACL="public-read")

    def set_public_acls(self):
        """Set public read ACLs on all uploaded artifacts if public option is enabled"""
        if not self.public:
            return

        self.console.print(
            "[cyan]Setting public read ACLs on published artifacts...[/cyan]"
        )

        try:
            # Collect objects across BOTH artifact prefixes:
            #   1. `<prefix>/<version>/`  — the versioned main-stack artifacts
            #      (Lambda/layer code zips, config_library, sam-objects, etc.).
            #   2. `<prefix>/extensions/` — the VERSION-FREE sample-feature base
            #      written by _upload_sample_feature_artifacts. These live as a
            #      SIBLING of prefix_and_version (e.g. `idp/extensions/<id>/...`
            #      vs `idp/0.5.16/...`), so the versioned pass alone never
            #      reaches them. Without this a cross-account public deploy hits
            #      S3 403 (Access Denied) the moment CloudFormation fetches the
            #      extension's `extensions/<id>/template.yaml`.
            paginator = self.s3_client.get_paginator("list_objects_v2")
            acl_prefixes = [
                self.prefix_and_version,
                f"{self.prefix}/extensions",
            ]

            objects = []
            for acl_prefix in acl_prefixes:
                for page in paginator.paginate(Bucket=self.bucket, Prefix=acl_prefix):
                    if "Contents" in page:
                        objects.extend(page["Contents"])

            if not objects:
                self.console.print("[yellow]No objects found to set ACLs on[/yellow]")
                return

            total_files = len(objects)
            self.console.print(f"[cyan]Setting ACLs on {total_files} files...[/cyan]")

            for i, obj in enumerate(objects, 1):
                self.s3_client.put_object_acl(
                    Bucket=self.bucket, Key=obj["Key"], ACL="public-read"
                )
                if i % 10 == 0 or i == total_files:
                    self.console.print(
                        f"[cyan]Progress: {i}/{total_files} files processed[/cyan]"
                    )

            # Set ACL for main template files
            main_template_keys = [
                f"{self.prefix}/{self.main_template}",
                f"{self.prefix}/{self.main_template.replace('.yaml', f'_{self.version}.yaml')}",
            ]

            for key in main_template_keys:
                self.s3_client.head_object(Bucket=self.bucket, Key=key)
                self.s3_client.put_object_acl(
                    Bucket=self.bucket, Key=key, ACL="public-read"
                )

            # The version pointer lives at `<prefix>/` — a PARENT of
            # prefix_and_version, so neither paginated prefix above reaches it
            # (#962). `_upload_version_pointer` now applies the ACL inline; this
            # pass also repairs a pointer written by an earlier publish that did
            # not. Tolerate absence: that write is deliberately non-fatal, so the
            # key may legitimately not exist, and a missing update indicator must
            # not fail an otherwise good publish.
            self._set_optional_key_public(self.version_pointer_key())

            self.console.print("[green]✅ Public ACLs set successfully[/green]")

        except Exception as e:
            raise Exception(f"Failed to set public ACLs: {str(e)}")

    def run(self, args):
        """Main execution method"""
        # Track overall timing
        overall_start_time = time.time()
        timing_breakdown = {}

        try:
            # Parse and validate parameters
            step_start = time.time()
            self.check_parameters(args)
            self.apply_mirror_settings()
            self.read_prebuilt_images_setting()
            timing_breakdown["Parameter validation"] = time.time() - step_start

            # Check for interrupted build state at startup - recover from any previous crash
            step_start = time.time()
            self._prepare_for_build_at_start()
            timing_breakdown["Build state recovery"] = time.time() - step_start

            # Container deployment is now handled within this script

            # Set up environment
            step_start = time.time()
            self.setup_environment()
            timing_breakdown["Environment setup"] = time.time() - step_start

            # Check prerequisites
            step_start = time.time()
            self.check_prerequisites()
            timing_breakdown["Prerequisites check"] = time.time() - step_start

            # Validate Python linting if enabled
            step_start = time.time()
            if not self._validate_python_linting():
                raise Exception("Python linting validation failed")
            timing_breakdown["Python linting"] = time.time() - step_start

            # Get AWS account ID (needed for the ECR placeholder, and to confirm
            # the owner of this account's default artifacts bucket)
            if not self.account_id:
                if not self.sts_client:
                    self.sts_client = boto3.client("sts", region_name=self.region)
                self.account_id = self.sts_client.get_caller_identity()["Account"]

            # Set up S3 bucket. The account's default artifacts bucket is used
            # only if this account owns it; an explicit --bucket-basename is
            # used as before.
            step_start = time.time()
            self.expected_bucket_owner = default_bucket_owner(
                self.bucket, self.region, account_id=self.account_id
            )
            self.setup_artifacts_bucket(expected_owner=self.expected_bucket_owner)
            timing_breakdown["S3 bucket setup"] = time.time() - step_start

            # Start the web UI bundle build early, in parallel with the images
            step_start = time.time()
            ui_bundle_future, ui_executor = self.start_ui_bundle_parallel()
            timing_breakdown["Start UI bundle build"] = time.time() - step_start

            # Build every container image into the local OCI layout. It comes
            # before the rebuild detection because the main template's digests
            # come from images.json, which is one of its dependencies.
            # With IDP_PREBUILT_IMAGES the layout comes from elsewhere instead, and is
            # checked against this checkout; a mismatch fails here, unbuilt.
            step_start = time.time()
            if self.prebuilt_images is None:
                self.build_container_images()
                timing_breakdown["Build container images"] = time.time() - step_start
            else:
                self.use_prebuilt_images()
                timing_breakdown["Check prebuilt images"] = time.time() - step_start

            # Each image's own third-party notice, inside it, before any digest is
            # uploaded or stamped; the scan is kept for the release's notice.
            step_start = time.time()
            self.add_third_party_notices_to_images()
            timing_breakdown["Third-party notices in images"] = time.time() - step_start
            third_party_future, third_party_executor = self.start_third_party_scan()
            # Check the images against third-party-sources.json and publish the
            # sources they need, before any image is uploaded.
            step_start = time.time()
            self.publish_third_party_sources()
            timing_breakdown["Publish third-party sources"] = time.time() - step_start

            # Publish the layout (or push it to --ecr-repository) before any
            # template that names it.
            step_start = time.time()
            self.publish_image_layout()
            timing_breakdown["Publish image layout"] = time.time() - step_start

            # Perform smart rebuild detection and cache management
            step_start = time.time()
            components_needing_rebuild = self.smart_rebuild_detection()
            timing_breakdown["Smart rebuild detection"] = time.time() - step_start

            # clear component cache
            step_start = time.time()
            for comp_info in components_needing_rebuild:
                if comp_info["component"] != "lib":  # lib doesnt have sam build
                    self.clear_component_cache(comp_info["component"])
            timing_breakdown["Clear component cache"] = time.time() - step_start

            # Build patterns and options with smart detection
            self.console.print(
                "[bold cyan]Building components with smart dependency detection...[/bold cyan]"
            )
            concurrent_build_start = time.time()

            # Determine optimal number of workers
            if self.max_workers is None:
                # Auto-detect: SAM builds are I/O bound, so use 2x CPU count, capped at 8
                cpu_count = os.cpu_count() or 4
                self.max_workers = min(cpu_count * 2, 8)
                self.console.print(
                    f"[green]Auto-detected {self.max_workers} concurrent workers (CPUs: {cpu_count})[/green]"
                )

            # Build nested and patterns concurrently (no dependencies on each other)
            self.console.print(
                "\n[bold yellow]🚀 Building Nested Stacks and Patterns Concurrently[/bold yellow]"
            )

            # Submit both category builds concurrently
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=2
            ) as category_executor:
                # Submit builds for both categories
                nested_future = category_executor.submit(
                    self.build_components_with_smart_detection,
                    components_needing_rebuild,
                    "nested",
                    self.max_workers,
                )
                patterns_future = category_executor.submit(
                    self.build_components_with_smart_detection,
                    components_needing_rebuild,
                    "patterns",
                    self.max_workers,
                )

                # Wait for both categories to complete and collect results
                nested_start = time.time()
                nested_success = nested_future.result()
                nested_time = time.time() - nested_start

                patterns_start = time.time()
                patterns_success = patterns_future.result()
                patterns_time = time.time() - patterns_start

            # Check if any category failed
            if not nested_success:
                self.print_error_summary()
                self.console.print(
                    "[red]❌ Error: Failed to build one or more nested stacks[/red]"
                )
                if not self.verbose:
                    self.console.print(
                        "[dim]Use --verbose flag for detailed error information[/dim]"
                    )
                sys.exit(1)

            if not patterns_success:
                self.print_error_summary()
                self.console.print(
                    "[red]❌ Error: Failed to build one or more patterns[/red]"
                )
                if not self.verbose:
                    self.console.print(
                        "[dim]Use --verbose flag for detailed error information[/dim]"
                    )
                sys.exit(1)

            total_build_time = time.time() - concurrent_build_start
            timing_breakdown["Concurrent builds (nested + patterns)"] = total_build_time
            self.console.print(
                f"\n[bold green]✅ Concurrent build completed in {total_build_time:.2f}s[/bold green]"
            )
            self.console.print(f"   [dim]• Nested: {nested_time:.2f}s[/dim]")
            self.console.print(f"   [dim]• Patterns: {patterns_time:.2f}s[/dim]")
            self.console.print(
                f"   [dim]• Wall-clock time saved by concurrency: {max(nested_time, patterns_time) - total_build_time:.2f}s[/dim]"
            )

            if components_needing_rebuild:
                # Upload configuration library
                step_start = time.time()
                self.upload_config_library()
                timing_breakdown["Upload config library"] = time.time() - step_start

            # Wait for the web UI bundle; it is uploaded once it carries the notice
            step_start = time.time()
            try:
                self.console.print("[cyan]⏳ Waiting for the web UI bundle...[/cyan]")
                ui_bundle = ui_bundle_future.result()
            except Exception as e:
                self.console.print("[red]❌ Web UI bundle build failed:[/red]")
                self.console.print(str(e), style="red", markup=False)
                sys.exit(1)
            finally:
                ui_executor.shutdown(wait=True)
            timing_breakdown["UI bundle (wait)"] = time.time() - step_start

            # The third-party notice of everything this release redistributes,
            # beside images/ under the release prefix and inside the UI bundle,
            # which is uploaded with it.
            step_start = time.time()
            try:
                _notice, ui_bundle = self.publish_third_party_notices(
                    third_party_future, ui_bundle
                )
            finally:
                if third_party_executor is not None:
                    third_party_executor.shutdown(wait=True)
            timing_breakdown["Third-party notice"] = time.time() - step_start
            step_start = time.time()
            webui_zipfile = self.upload_ui_bundle(ui_bundle)
            timing_breakdown["UI bundle (upload)"] = time.time() - step_start

            # Build + package the Feature Platform plumbing nested stack so the
            # `feature-platform/main-stack-extensions/.aws-sam/packaged.yaml`
            # URL the main template references resolves. It carries its own
            # parameters (not "nested"/"patterns"), so it is built here rather
            # than via the category-filtered concurrent builder.
            fp_plumbing_dir = "feature-platform/main-stack-extensions"
            if os.path.isdir(fp_plumbing_dir):
                step_start = time.time()
                self.build_and_package_template(fp_plumbing_dir, force_rebuild=True)
                timing_breakdown["Build feature-platform plumbing"] = (
                    time.time() - step_start
                )

            # Build + upload bundled sample feature(s) to the artifact bucket
            # so the feature platform's catalog is pre-populated at deploy time.
            # Returns empty when no bundled feature dirs exist (trimmed checkout).
            step_start = time.time()
            sample_features_hash, sample_features_list, oss_catalog_entries = (
                self.build_and_upload_sample_features()
            )
            timing_breakdown["Build & upload sample features"] = (
                time.time() - step_start
            )

            # Write config_library/catalog.json (OSS bundled features +
            # curated extensions-marketplace.yaml) and upload it to the
            # artifacts bucket's config_library/ prefix. The deploy-time
            # ConfigurationCopyFunction then copies it into the stack's own
            # ConfigurationBucket, where the host reads it at runtime — the
            # deployed stack never depends on the artifacts bucket for the
            # catalog, and never lists any bucket.
            step_start = time.time()
            self.write_catalog_file(oss_catalog_entries)
            self._upload_catalog_to_artifacts()
            timing_breakdown["Write & upload catalog.json"] = time.time() - step_start

            # Self-updating sample-document manifest (config_library/samples-manifest.json),
            # generated by scanning samples/. Rides the same config_library copy
            # into the ConfigurationBucket; the Quick Start agent's
            # list_sample_documents tool reads it at runtime.
            step_start = time.time()
            self.generate_samples_manifest()
            self._upload_samples_manifest_to_artifacts()
            timing_breakdown["Write & upload samples-manifest.json"] = (
                time.time() - step_start
            )

            # Upload the curated sample-document binaries to the artifacts
            # bucket. The deploy-time CopySampleFilesG2 custom resource copies
            # them into the stack's ConfigurationBucket under samples/, matching
            # the samples-manifest s3Key values so the UI can launch them.
            step_start = time.time()
            self.upload_samples()
            timing_breakdown["Upload sample documents"] = time.time() - step_start

            # Build main template
            step_start = time.time()
            self.build_main_template(
                webui_zipfile,
                components_needing_rebuild,
                sample_features_hash=sample_features_hash,
                sample_features_list=sample_features_list,
            )
            timing_breakdown["Build & upload main template"] = time.time() - step_start
            self.check_every_image_is_stamped(bool(components_needing_rebuild))

            # Validate CloudFormation templates with cfn-lint (after all templates are built/packaged)
            step_start = time.time()
            if not self._validate_cfn_lint():
                raise Exception("CloudFormation linting validation failed")
            timing_breakdown["CloudFormation linting"] = time.time() - step_start

            # All builds completed successfully if we reach here
            self.console.print("[green]✅ All builds completed successfully[/green]")

            # Update checksum for components needing rebuild upon success
            step_start = time.time()
            self.update_component_checksum(components_needing_rebuild)
            timing_breakdown["Update checksums"] = time.time() - step_start

            # Print outputs
            step_start = time.time()
            self.print_outputs()
            timing_breakdown["Print outputs"] = time.time() - step_start

            # Calculate total time
            total_time = time.time() - overall_start_time

            # Print timing breakdown - show top 4 steps and "Other"
            self.console.print("\n[bold cyan]⏱️  Timing Breakdown:[/bold cyan]")
            self.console.print("=" * 60)

            # Sort by duration (longest first)
            sorted_steps = sorted(
                timing_breakdown.items(), key=lambda x: x[1], reverse=True
            )

            # Show top 4 steps
            top_steps = sorted_steps[:4]
            for step_name, duration in top_steps:
                percentage = (duration / total_time * 100) if total_time > 0 else 0
                self.console.print(
                    f"  • {step_name:<40} {duration:>6.2f}s ({percentage:>5.1f}%)"
                )

            # Combine remaining steps as "Other"
            if len(sorted_steps) > 4:
                other_time = sum(duration for _, duration in sorted_steps[4:])
                other_percentage = (
                    (other_time / total_time * 100) if total_time > 0 else 0
                )
                self.console.print(
                    f"  • {'Other':<40} {other_time:>6.2f}s ({other_percentage:>5.1f}%)"
                )

            self.console.print("=" * 60)
            self.console.print(
                f"  [bold green]TOTAL TIME: {total_time:.2f}s ({total_time / 60:.1f} minutes)[/bold green]"
            )

            self.console.print("\n[bold green]✅ Done![/bold green]")

        except KeyboardInterrupt:
            self.console.print("\n[yellow]Operation cancelled by user[/yellow]")
            sys.exit(1)
        except Exception as e:
            self.console.print("[red]Error:[/red]")
            self.console.print(str(e), style="red", markup=False)
            import traceback

            self.console.print("\n[yellow]Traceback:[/yellow]")
            traceback.print_exc()
            sys.exit(1)


# No __main__ block — this is a library module.
# Use `idp-cli publish` or `python publish.py` (the backward-compat wrapper) instead.
