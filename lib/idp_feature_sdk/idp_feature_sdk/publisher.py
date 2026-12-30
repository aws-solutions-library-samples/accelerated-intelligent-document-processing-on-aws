# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""FeaturePublisher — end-to-end validate → build → upload → latest.json flow.

Publishes one version of a feature to the feature bucket in the VERSION-FREE
layout the main-stack Lambdas expect (identical to the bundled publisher,
idp_sdk/_core/publish.py):

    s3://<feature-bucket>/[<prefix>/]extensions/<id>/template.yaml   # version-free
    s3://<feature-bucket>/[<prefix>/]extensions/<id>/latest.json     # version-free
    s3://<feature-bucket>/[<prefix>/]extensions/<id>/<version>/ui-bundle.js
    s3://<feature-bucket>/[<prefix>/]extensions/<id>/<version>/manifest.json
    s3://<feature-bucket>/[<prefix>/]extensions/<id>/<version>/sha256.txt

The `<prefix>` is optional (default empty): with no prefix the layout is the bare
`extensions/<id>/...` the catalog's `templateKey` records.

The template is version-free (newest publish overwrites it); both the version
and the artifact base prefix are BAKED into the template at publish time
(<FEATURE_VERSION_TOKEN> / <FEATURE_ARTIFACT_PREFIX_TOKEN>) rather than passed
as CFN parameters — the CFN console "Update stack" wizard drops parameters on a
template change. `latest.json` is updated only after all per-version artifacts
upload successfully so a failed publish leaves the prior latest.json alone.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import boto3
import yaml
from rich.console import Console
from rich.markup import escape

from . import host_values
from .bundle import BundleInfo, validate_bundle
from .manifest import (
    CommandStep,
    FeatureManifest,
    bake_marketplace_identity,
    load_manifest,
)
from .s3_owner import (
    bind_expected_bucket_owner,
    confirm_bucket_owner,
    default_bucket_owner,
)

#: The notice's name beside ``ui-bundle.js`` (the host's web UI bundle uses the same).
UI_NOTICE_FILE = "THIRD-PARTY-LICENSES.txt"

#: The account in the placeholder image repository ``sam package`` is given. It
#: is never contacted, so it names no real account.
PLACEHOLDER_ACCOUNT = "000000000000"

_FUNCTION_TYPES = ("AWS::Lambda::Function", "AWS::Serverless::Function")


class _IntrinsicTolerantLoader(yaml.SafeLoader):
    """A safe loader that reads CloudFormation's short-form tags as plain values."""


_IntrinsicTolerantLoader.add_multi_constructor(
    "!",
    lambda loader, suffix, node: (
        loader.construct_scalar(node)
        if isinstance(node, yaml.ScalarNode)
        else loader.construct_sequence(node)
        if isinstance(node, yaml.SequenceNode)
        else loader.construct_mapping(node)
    ),
)


def declares_container_image_function(template_path: Path) -> bool:
    """Whether the template declares a function with ``PackageType: Image``."""
    if not Path(template_path).is_file():
        return False
    template = yaml.load(  # nosec B506 - a SafeLoader subclass
        Path(template_path).read_text(encoding="utf-8"), Loader=_IntrinsicTolerantLoader
    )
    resources = (template or {}).get("Resources") or {}
    return any(
        isinstance(body, dict)
        and body.get("Type") in _FUNCTION_TYPES
        and (body.get("Properties") or {}).get("PackageType") == "Image"
        for body in resources.values()
    )


@dataclass
class PublishResult:
    feature_id: str
    version: str
    template_url: str
    bundle_url: str
    manifest_url: str
    latest_json_url: str
    launch_url: Optional[str] = None
    artifacts: List[Dict[str, Any]] = field(default_factory=list)
    #: The Terraform module, with ``publish --terraform``: ``{"moduleUrl",
    #: "sha256", "pointerUrl", "zipKey"}`` (``IDPClient.terraform.
    #: publish_extension_module``).
    terraform: Optional[Dict[str, str]] = None


class FeaturePublisher:
    """Publishes a feature project to an S3 'feature bucket'."""

    #: Replaces the accelerator's image engine (``build_images``) for a test, which
    #: then needs no Docker. ``None`` is the real engine.
    image_engine: Any = None

    def __init__(
        self,
        project_dir: Path | str,
        *,
        console: Optional[Console] = None,
        s3_client: Any = None,
    ) -> None:
        self.project_dir = Path(project_dir).resolve()
        self.console = console or Console()
        self._s3 = s3_client  # lazy-created if None

    # ---------------------------------------------------------------------
    # Public API
    # ---------------------------------------------------------------------
    def validate(self) -> FeatureManifest:
        """Validate the manifest + surrounding files. No build, no network."""
        manifest = load_manifest(self.project_dir)
        self.console.log(
            f"[green]✓[/green] Validated feature.yaml ({manifest.featureId} v{manifest.version})"
        )
        return manifest

    def build(self, manifest: Optional[FeatureManifest] = None) -> BundleInfo:
        """Run the UI build steps (if any), then statically validate the bundle."""
        manifest = manifest or self.validate()

        if manifest.ui.build:
            self._run_steps(manifest.ui.build, step_name="ui.build")
            self.console.log("[green]✓[/green] UI build finished")
        elif manifest.ui.buildCommand:
            self._run_legacy_shell_command(
                manifest.ui.buildCommand, step_name="ui.buildCommand"
            )
            self.console.log("[green]✓[/green] UI build finished")

        bundle_path = self.project_dir / manifest.ui.bundlePath
        info = validate_bundle(bundle_path, manifest.featureId, manifest.version)
        self.console.log(
            f"[green]✓[/green] Validated UI bundle "
            f"({info.size_bytes:,} bytes, sha256 {info.sha256[:12]}…)"
        )

        if manifest.agentSource:
            if manifest.agentSource.package:
                self._run_steps(
                    manifest.agentSource.package, step_name="agentSource.package"
                )
            elif manifest.agentSource.packageCommand:
                self._run_legacy_shell_command(
                    manifest.agentSource.packageCommand,
                    step_name="agentSource.packageCommand",
                )
            artifact = self.project_dir / manifest.agentSource.artifactPath
            if not artifact.exists():
                raise RuntimeError(
                    f"Agent source artifact not found at {artifact} after packaging"
                )
            self.console.log(
                f"[green]✓[/green] Agent source packaged ({artifact.stat().st_size:,} bytes)"
            )

        return info

    def _run_steps(self, steps: List[CommandStep], *, step_name: str) -> None:
        """Run structured manifest steps with ``shell=False`` — argv is exec'd
        directly, so there is no shell metacharacter surface (the B602 class of
        issue the legacy string forms have)."""
        for i, step in enumerate(steps):
            cwd = self.project_dir / step.cwd if step.cwd else self.project_dir
            self.console.log(
                f"[cyan]▸[/cyan] {step_name}[{i}]: {' '.join(step.argv)}"
                + (f"  (cwd={step.cwd})" if step.cwd else "")
            )
            result = subprocess.run(
                step.argv,
                shell=False,
                cwd=cwd,
                check=False,
                capture_output=True,
                text=True,
            )
            if result.returncode != 0:
                self.console.print(result.stdout)
                self.console.print(result.stderr)
                raise RuntimeError(
                    f"{step_name}[{i}] ({step.argv[0]}) failed with exit code "
                    f"{result.returncode}"
                )

    def _run_legacy_shell_command(self, command: str, *, step_name: str) -> None:
        """Run a legacy shell-string manifest command (deprecated).

        Kept for backward compatibility with existing feature.yaml files; new
        manifests should use the structured `ui.build` / `agentSource.package`
        step lists, which run without a shell."""
        self.console.log(
            f"[yellow]![/yellow] {step_name} is deprecated (runs through a shell). "
            f"Migrate to the structured step-list form — see the feature SDK README."
        )
        self.console.log(f"[cyan]▸[/cyan] {step_name}: {command}")
        result = subprocess.run(
            command,
            shell=True,  # nosec B602 - legacy manifest form; command is the feature author's own build/package string run on their machine, not attacker-controlled input. Structured shell-free form is preferred.
            cwd=self.project_dir,
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            self.console.print(result.stdout)
            self.console.print(result.stderr)
            raise RuntimeError(f"{step_name} failed with exit code {result.returncode}")

    def _publish_third_party_sources(
        self, s3: Any, bucket: str, prefix_and_version: str, images: Any, request: dict
    ) -> None:
        """The extension's third-party sources, before its image layout is uploaded.

        ``idp-cli publish``'s step (``IDPClient().publish.third_party_sources``):
        every image of this extension's layout is checked against the platform
        checkout's ``third-party-sources.json``, and the sources its images hold go
        to ``<base>/<version>/sources/``; on unless ``--no-third-party-sources``.
        """
        if images is None:
            return
        if request.get("third_party_sources") is False:
            self.console.log(
                "[yellow]![/yellow] Third-party sources not checked or published "
                "(--no-third-party-sources)"
            )
            return
        try:
            result = _publish_operations().third_party_sources(
                s3,
                bucket,
                prefix_and_version,
                project_dir=str(images.checkout),
                layout_dir=str(images.layout_dir),
                cache_dir=str(self.project_dir / ".aws-sam" / "sources"),
                version=prefix_and_version.rsplit("/", 1)[-1],
                log=lambda line: self.console.log(escape(line), highlight=False),
                work_dir=str(images.work_dir)
                if getattr(images, "work_dir", None)
                else None,
            )
        except Exception as exc:  # noqa: BLE001 - idp_sdk's IDPStackError
            raise RuntimeError(str(exc)) from None
        if result is not None:
            self.console.log(
                f"[green]✓[/green] Third-party sources: {escape(str(result.packages))} "
                f"packages, {escape(str(result.files_uploaded))} files uploaded, "
                f"manifest {escape(result.manifest_key)}"
            )

    def publish(
        self,
        *,
        feature_bucket: str,
        region: str = "us-east-1",
        s3_prefix: str = "",
        make_public: bool = False,
        register_with_simulator: Optional[str] = None,
        simulator_product_code: Optional[str] = None,
        image_request: Any = None,
        terraform: bool = False,
        third_party_notice: Optional[str] = None,
    ) -> PublishResult:
        """Validate → build → upload → update latest.json.

        With ``terraform`` the extension is also published as a Terraform module
        (``idp_feature_sdk.terraform``): its source template is translated first,
        so an extension the translator cannot express is refused before anything
        is built or uploaded, and the baked template is translated again and the
        module uploaded beside the other artifacts before ``latest.json`` moves.

        A template whose functions are container images gets them built, uploaded
        and stamped too (:meth:`_prepare_images`); ``image_request`` carries the
        image build's flags as the CLI passes them,
        ``{"mirror_flags": {...}, "remote_arm64_builder": ...}``, or ``None`` for
        their environment defaults.

        Each of the extension's images gets
        ``/usr/share/doc/idp/THIRD-PARTY-LICENSES.txt``, and the
        ``THIRD-PARTY-LICENSES.txt`` its UI build writes beside ``ui-bundle.js`` is
        uploaded beside it, at ``<extension base>/<version>/``, with
        ``third-party-inventory.json``, the inventory of both; with the main
        publish's implementation (``idp_sdk._core.third_party``). ``third_party_notice`` is ``"on"`` or
        ``"off"``; ``None`` reads ``IDP_THIRD_PARTY_NOTICE``, which defaults to on.
        """
        notice_on = _publish_operations().third_party_notice_enabled(third_party_notice)
        manifest = self.validate()
        # VERSION-FREE extension base; the template lives at the base and the
        # versioned artifacts under a <version>/ subkey. This matches the
        # bundled publisher (idp_sdk/_core/publish.py) exactly so both paths
        # produce an identical layout. Keeping the version out of the
        # template's key/path is essential: the version (and this base prefix)
        # are baked into the template at publish time, NOT passed as CFN
        # parameters — the CFN console "Update stack" wizard drops parameters on
        # a template change, which previously left an empty prefix and a
        # `s3://bucket//<version>/...` bad key.
        #
        # The prefix is OPTIONAL: an empty/blank prefix yields the bare
        # `extensions/<id>/...` layout the catalog's `templateKey` convention
        # expects (no leading segment, no leading slash). A non-empty prefix is
        # joined with a single separator (no `//` from a trailing slash).
        clean_prefix = s3_prefix.strip("/")
        extension_base = (
            f"{clean_prefix}/extensions/{manifest.featureId}"
            if clean_prefix
            else f"extensions/{manifest.featureId}"
        )
        version_prefix = f"{extension_base}/{manifest.version}/"
        latest_key = f"{extension_base}/latest.json"

        # Before the UI build, the SAM build and the image build, so that a
        # template the publish could not complete costs nothing and uploads
        # nothing, and the mirror settings reach the UI's npm too.
        images = self._prepare_images(manifest, image_request)
        # The image flags again for the third-party sources step, which runs at upload.
        self._image_request = dict(image_request or {})
        self._precheck_template(manifest, images, extension_base, feature_bucket)
        checkout = (
            self._precheck_terraform(manifest, image_request) if terraform else None
        )
        # The UI build records the bundle's module graph here when its bundler
        # configuration includes the accelerator's module-graph plugin
        # (src/ui/scripts/vite-plugin-module-graph.mjs); the notice is made from it.
        module_graph = (
            self.project_dir / ".aws-sam" / "third-party" / "ui-module-graph.json"
        )
        module_graph.parent.mkdir(parents=True, exist_ok=True)
        module_graph.unlink(missing_ok=True)
        previous = os.environ.get("IDP_UI_MODULE_GRAPH")
        os.environ["IDP_UI_MODULE_GRAPH"] = str(module_graph)
        try:
            bundle_info = self.build(manifest)
        finally:
            if previous is None:
                os.environ.pop("IDP_UI_MODULE_GRAPH", None)
            else:
                os.environ["IDP_UI_MODULE_GRAPH"] = previous

        s3 = self._s3_client(region)
        # This account's default artifacts bucket is used only if this account
        # owns it: every request below carries ExpectedBucketOwner, and the owner
        # is confirmed before `sam package`, which uploads with its own client.
        expected_owner = default_bucket_owner(feature_bucket, region)
        if expected_owner:
            bind_expected_bucket_owner(s3, feature_bucket, expected_owner)
        else:
            # A bucket the operator named: create it if missing (private and
            # SSL-only, as a new default bucket is) before the first write,
            # which is the remote arm64 builder's input staging when an image
            # needs it (#2885). An existing one is used as it is. The default
            # bucket was created by the CLI and is owner-checked below.
            from .pack import ensure_artifacts_bucket

            ensure_artifacts_bucket(
                region=region,
                console=self.console,
                make_public=make_public,
                bucket=feature_bucket,
                s3_client=s3,
            )
        if make_public:
            # --public: anonymous read on this extension's prefix and nothing
            # wider, through the bucket policy; no object ACL, which buckets with
            # S3's default Object Ownership refuse. Before the first write, so a
            # bucket that cannot take the grant is refused with nothing uploaded
            # (#2980).
            from .pack import grant_public_read_on_prefix

            if expected_owner:
                # Never write a policy to a default-named bucket not this
                # account's; the requests carry the owner too.
                confirm_bucket_owner(s3, feature_bucket, expected_owner)
            grant_public_read_on_prefix(
                s3, feature_bucket, extension_base, console=self.console
            )

        # 0. The container images, into the extension's own local layout. The
        #    remote arm64 builder, when an image needs it, stages in this bucket.
        #    Before sam package, which uploads the code zips, so a build that
        #    fails leaves nothing in the bucket.
        if images is not None:
            try:
                report = images.build(
                    region=region,
                    bucket=feature_bucket,
                    expected_bucket_owner=expected_owner,
                )
            except Exception as exc:  # noqa: BLE001 - ExtensionImageError
                raise RuntimeError(str(exc)) from None
            self.console.log(
                f"[green]✓[/green] {len(report.records)} images "
                f"({len(report.built)} built, {len(report.cached)} from cache), "
                f"layout {report.store_bytes / 1e6:.1f} MB"
            )
            if notice_on:
                # Each image's own notice inside it, before the template is baked
                # with the digests (every digest changes).
                changed = _publish_operations().add_extension_image_notices(
                    images,
                    version=manifest.version,
                    product=self._notice_product(manifest),
                    project_dir=str(self.project_dir),
                    first_party_licence=manifest.license,
                    first_party_licence_file=self._licence_file(manifest),
                    first_party_licence_file_declared=bool(manifest.licenseFile),
                    first_party_address=self._notice_address(manifest),
                )
                self.console.log(
                    f"[green]✓[/green] Third-party notice added to {len(changed)} images"
                )

        # 0b. SAM build + package the feature template so the Lambda functions'
        #    local `CodeUri:` paths are rewritten to `s3://...` URIs and the
        #    code zips are uploaded. CloudFormation runs the SAM transform
        #    SERVER-SIDE when deploying via TemplateURL, and it rejects local
        #    CodeUri paths with "'CodeUri' is not a valid S3 Uri". We bake the
        #    publish-time tokens into THIS packaged template (not the raw
        #    source). Mirrors the bundled publisher
        #    (idp_sdk/_core/publish.py:_upload_sample_feature_artifacts).
        if expected_owner:
            confirm_bucket_owner(s3, feature_bucket, expected_owner)
        packaged_template = self._sam_build_and_package(
            manifest=manifest,
            artifact_bucket=feature_bucket,
            artifact_prefix=f"{version_prefix}sam-objects",
            region=region,
        )

        # 0c. The third-party notice, before anything else is uploaded, so a strict
        #     publish whose notice has a blocker uploads nothing more (the code zips
        #     sam package uploaded are already there).
        notice = (
            self._third_party_notice(
                manifest,
                images,
                bundle_info,
                module_graph if module_graph.is_file() else None,
                public=make_public,
            )
            if notice_on
            else None
        )
        self._check_ui_sources(manifest, images, notice, self._image_request)

        # 1. Upload per-version artifacts (template version-free at the base;
        #    ui-bundle/config-preset/manifest under <base>/<version>/), with the
        #    image layout before the template that names it.
        artifacts = self._upload_version_artifacts(
            s3=s3,
            bucket=feature_bucket,
            extension_base=extension_base,
            version_prefix=version_prefix,
            manifest=manifest,
            bundle_info=bundle_info,
            make_public=make_public,
            packaged_template_path=packaged_template,
            images=images,
            terraform_checkout=checkout,
        )
        if notice is not None:
            uploaded = _publish_operations().upload_third_party_notice(
                notice,
                s3_client=s3,
                bucket=feature_bucket,
                version_prefix=version_prefix,
                out_dir=str(self.project_dir / ".aws-sam" / "third-party"),
                text_file=str(bundle_info.path.parent / UI_NOTICE_FILE),
            )
            self.console.log(
                f"[green]✓[/green] Third-party notice: {len(notice.entries)} components, "
                f"{len(notice.blockers)} blockers; "
                + (
                    escape(", ".join(uploaded)) + " uploaded"
                    if uploaded
                    else "unchanged"
                )
            )
        published_module = None
        if checkout is not None:
            from idp_sdk import IDPClient

            # Through this publish's own client, which carries the bucket's
            # expected owner.
            published_module = IDPClient(
                region=region
            ).terraform.publish_extension_module(
                str(self._terraform_module_dir),
                bucket=feature_bucket,
                extension_base=extension_base,
                feature_id=manifest.featureId,
                version=manifest.version,
                # The module sits under the extension's prefix, which the
                # bucket policy already makes readable with --public; an object
                # ACL would be refused by the bucket.
                public=False,
                s3_client=s3,
            )
            self.console.log(
                f"[green]✓[/green] Terraform module {published_module['moduleUrl']} "
                f"(sha256 {published_module['sha256'][:12]}…)"
            )

        # 2. Flip latest.json, once a public template is confirmed readable
        #    anonymously: a grant that does not take effect (account-level Block
        #    Public Access, say) is refused before customers are pointed at it.
        if make_public:
            self._verify_anonymous_read(
                region, feature_bucket, f"{extension_base}/template.yaml"
            )
        self._update_latest_json(
            s3=s3,
            bucket=feature_bucket,
            latest_key=latest_key,
            manifest=manifest,
            bundle_info=bundle_info,
            make_public=make_public,
        )

        self.console.log(
            f"[green]✓[/green] Updated s3://{feature_bucket}/{latest_key} "
            f"→ {manifest.version}"
        )

        # 3. Compose helpful URLs. The template is VERSION-FREE (at the base);
        #    the versioned artifacts live under <base>/<version>/.
        template_url = self._https_url(
            feature_bucket, region, f"{extension_base}/template.yaml"
        )
        bundle_url = self._https_url(
            feature_bucket, region, f"{version_prefix}ui-bundle.js"
        )
        manifest_url = self._https_url(
            feature_bucket, region, f"{version_prefix}manifest.json"
        )
        latest_json_url = self._https_url(feature_bucket, region, latest_key)

        launch_url = self._build_launch_url(
            manifest=manifest, region=region, template_url=template_url
        )

        # 4. (Optional) register with the simulator
        if register_with_simulator:
            self._register_with_simulator(
                simulator_url=register_with_simulator,
                product_code=simulator_product_code or f"prod-{manifest.featureId}",
                manifest=manifest,
            )

        return PublishResult(
            feature_id=manifest.featureId,
            version=manifest.version,
            template_url=template_url,
            bundle_url=bundle_url,
            manifest_url=manifest_url,
            latest_json_url=latest_json_url,
            launch_url=launch_url,
            artifacts=artifacts,
            terraform=published_module,
        )

    # ---------------------------------------------------------------------
    # Internal helpers
    # ---------------------------------------------------------------------
    def _licence_file(self, manifest: FeatureManifest) -> Optional[str]:
        """The extension's declared licence file (``licenseFile``, or ``LICENSE``
        beside feature.yaml when ``license`` is set), or None."""
        path = manifest.licence_file(self.project_dir)
        return str(path) if path is not None else None

    @staticmethod
    def _notice_address(manifest: FeatureManifest) -> str:
        """Where the notices say the extension is published: its Marketplace listing,
        else its documentation, else nowhere (never the accelerator's repository,
        which is not where an extension's own code comes from)."""
        return manifest.marketplace.listingUrl or manifest.docsUrl or ""

    @staticmethod
    def _notice_product(manifest: FeatureManifest) -> str:
        """The name the notices give the extension, as its UI build's file does
        (``extensionHeader`` in ``src/ui/scripts/third-party-notices.mjs``)."""
        return f"{manifest.displayName} extension"

    def _check_ui_sources(
        self, manifest: FeatureManifest, images: Any, notice: Any, request: dict
    ) -> None:
        """Refuse an extension UI that bundles a component whose source a release
        must publish (a copyleft or dual licence): an extension's UI has no group of
        the platform checkout's ``third-party-sources.json``, so no such source is
        published for it. Read from the notice's UI entries, or, with the notice
        turned off, from the UI project's lockfile; for an extension with no images,
        against the checkout ``--platform-checkout`` (or the search) names. Before
        anything else is uploaded (the code zips ``sam package`` uploaded are
        already there). Only ``--no-third-party-sources`` turns it off."""
        if request.get("third_party_sources") is False:
            return
        if images is not None:
            checkout = Path(images.checkout)
        else:
            from . import terraform as tf_module

            try:
                checkout = tf_module.find_checkout(
                    self.project_dir, request.get("platform_checkout")
                )
            except tf_module.ExtensionTerraformError:
                return  # no checkout, so no spec and no sources tooling to check with
        components = (
            [e.component for e in notice.entries if e.component.web_ui]
            if notice is not None
            else None
        )
        problems = _publish_operations().check_ui_sources(
            str(checkout),
            components,
            f"the {manifest.featureId} extension's UI",
            ui_project=str(self._ui_project(manifest)),
        )
        if problems:
            raise RuntimeError(
                f"Third-party sources: {len(problems)} problem(s):\n  "
                + "\n  ".join(problems)
            )

    def _ui_project(self, manifest: FeatureManifest) -> Path:
        """The UI's npm project: the nearest directory above the bundle holding a
        ``package.json``, inside the extension project."""
        bundle_path = (self.project_dir / manifest.ui.bundlePath).resolve()
        return next(
            (
                parent
                for parent in bundle_path.parents
                if (parent / "package.json").is_file()
                and parent.is_relative_to(self.project_dir.resolve())
            ),
            self.project_dir,
        )

    def _third_party_notice(
        self,
        manifest: FeatureManifest,
        images: Any,
        bundle_info: BundleInfo,
        module_graph: Optional[Path] = None,
        public: bool = False,
    ) -> Any:
        """The extension's notice, from its images and its UI project's lockfile.

        Through ``IDPClient().publish.extension_third_party_notice``, which reads the
        images as the main publish reads its own. The UI's npm packages come from
        the module graph the UI build recorded (``module_graph``); without one they
        come from the UI project's ``package-lock.json`` (the nearest directory above
        the bundle holding a ``package.json``) and the missing graph is a blocker.
        Blockers are printed, and refused under ``IDP_THIRD_PARTY_NOTICE_STRICT=1``.
        """
        ui_project = self._ui_project(manifest)
        try:
            notice = _publish_operations().extension_third_party_notice(
                images=images,
                ui_project=str(ui_project),
                ui_bundle=(
                    f"{manifest.featureId}'s ui-bundle.js as built (SHA-256 "
                    f"{bundle_info.sha256})"
                ),
                version=manifest.version,
                product=self._notice_product(manifest),
                log=lambda line: self.console.log(escape(line)),
                ui_graph=str(module_graph) if module_graph else None,
                project_dir=str(self.project_dir),
                first_party_licence=manifest.license,
                first_party_licence_file=self._licence_file(manifest),
                first_party_licence_file_declared=bool(manifest.licenseFile),
                first_party_address=self._notice_address(manifest),
                ui_notice_file=str(bundle_info.path.parent / UI_NOTICE_FILE),
                public=public,
            )
        except Exception as exc:  # noqa: BLE001 - IDPValidationError
            raise RuntimeError(str(exc)) from None
        return notice

    @property
    def _terraform_work(self) -> Path:
        # Under .aws-sam, which every checkout ignores at any depth.
        return self.project_dir / ".aws-sam" / "terraform"

    @property
    def _terraform_module_dir(self) -> Path:
        return self._terraform_work / "module"

    def _precheck_terraform(
        self, manifest: FeatureManifest, image_request: Any
    ) -> Path:
        """Translate the source template offline, before anything is built or
        uploaded, so an extension the translator cannot express (an unsupported
        resource type, a reference outside the host-value pair) is refused with
        the translator's message naming it. Returns the checkout used."""
        from . import terraform as tf_module

        # An extension that declares workflowServiceRoles is published like any
        # other: a Terraform host checks its registration's roles by the
        # deployment's name instead of by a stack ('Terraform hosts' in
        # docs/feature-platform-developer-guide.md).
        request = dict(image_request or {})
        try:
            checkout = tf_module.find_checkout(
                self.project_dir, request.get("platform_checkout")
            )
            tf_module.translate(
                checkout,
                self.project_dir / manifest.template.path,
                self._terraform_work / "precheck",
                offline=True,
            )
        except tf_module.ExtensionTerraformError as exc:
            raise RuntimeError(str(exc)) from None
        self.console.log("[green]✓[/green] Template translates to a Terraform module")
        return checkout

    # ---------------------------------------------------------------------
    def _prepare_images(
        self, manifest: FeatureManifest, image_request: Any = None
    ) -> Any:
        """Plan the template's container images; ``None`` when it names none.

        Every step is the accelerator publisher's own code, through
        ``IDPClient().publish.extension_images``: the image inventory, the image
        engine with its mirror settings and remote arm64 builder, the inline image
        bootstrap, the digest stamping and the layout upload. The plan runs before
        anything is built, so a template the publish could not complete (an image
        ``IDP_SKIP_DOCKERFILE_IMAGES`` leaves out, a bootstrap that would copy none
        of the images, a project outside a checkout) is refused before any upload.
        The mirror settings are exported to this process's environment either way,
        so the UI build's ``npm``, which this publisher starts itself, uses the same
        mirrors as the image build. (``idp-cli publish`` instead hands each tool it
        starts a copy of the environment carrying them, so a long-lived process that
        publishes is left as it was.)
        """
        request = dict(image_request or {})
        try:
            images = _publish_operations().extension_images(
                str(self.project_dir),
                str(self.project_dir / manifest.template.path),
                mirror_flags=request.get("mirror_flags"),
                remote_arm64_builder=request.get("remote_arm64_builder"),
                jobs=request.get("jobs"),
                platform_checkout=request.get("platform_checkout"),
                extension_root=request.get("extension_root"),
                log=lambda line: self.console.log(escape(line), highlight=False),
                progress=self._print_remote_progress,
                engine=self.image_engine,
            )
        except RuntimeError:
            raise
        except Exception as exc:  # noqa: BLE001 - idp_sdk's IDPValidationError
            raise RuntimeError(str(exc)) from None
        if images is not None:
            self.console.log(
                f"[green]✓[/green] {len(images.specs)} container images to build "
                f"for {images.template}"
            )
        return images

    @staticmethod
    def _bake_feature_tokens(
        text: str, manifest: FeatureManifest, extension_base: str, bucket: str
    ) -> str:
        """``text`` with the feature's own publish tokens written in.

        ``<FEATURE_VERSION_TOKEN>``, ``<FEATURE_ARTIFACT_PREFIX_TOKEN>``,
        ``<FEATURE_BUCKET_TOKEN>`` and the marketplace identity; see
        ``_upload_version_artifacts`` for why each is baked rather than passed.
        """
        return bake_marketplace_identity(
            text.replace("<FEATURE_VERSION_TOKEN>", manifest.version)
            .replace("<FEATURE_ARTIFACT_PREFIX_TOKEN>", extension_base)
            .replace("<FEATURE_BUCKET_TOKEN>", bucket),
            manifest.marketplace,
        )

    def _precheck_template(
        self,
        manifest: FeatureManifest,
        images: Any,
        extension_base: str,
        bucket: str,
    ) -> None:
        """Refuse, before anything is built or uploaded, a template the publish
        could not complete.

        The source template is baked as the upload will bake it, with placeholders
        for what the builds have not produced yet (``images.precheck``), and then
        given the same token check. That refuses a stray ``<..._TOKEN>``, a digest
        token naming no image the plan builds, and a planned image no token names,
        before the UI build, ``sam package`` (which uploads the code zips) and an
        image build that can take an hour. ``_upload_version_artifacts`` checks the
        real template again.

        The check reads the template's content, not its text: ``sam package``
        writes the template without its comments, so a token spelled in a comment
        (the scaffold's ``@<IMAGE_DIGEST:<key>>`` explanation, for one) is never in
        what is uploaded, and must not be refused here either.
        """
        text = _template_content(
            (self.project_dir / manifest.template.path).read_text(encoding="utf-8")
        )
        text = self._bake_feature_tokens(text, manifest, extension_base, bucket)
        try:
            if images is not None:
                text = images.precheck(
                    text, bucket=bucket, extension_base=extension_base
                )
            _publish_operations().refuse_unresolved_tokens(
                text, f"{manifest.featureId} {manifest.template.path}"
            )
        except RuntimeError:
            raise
        except Exception as exc:  # noqa: BLE001 - idp_sdk's IDPValidationError
            raise RuntimeError(str(exc)) from None

    def _print_remote_progress(self, line: str) -> None:
        """A remote build's progress and log lines, always shown: it can take an hour."""
        self.console.print(line, markup=False, highlight=False)
        self.console.file.flush()

    def _s3_client(self, region: str) -> Any:
        if self._s3 is None:
            self._s3 = boto3.client("s3", region_name=region)
        return self._s3

    def _anonymous_s3_client(self, region: str) -> Any:
        """An unsigned S3 client: what a reader with no credentials gets."""
        from botocore import UNSIGNED
        from botocore.config import Config

        return boto3.client(
            "s3", region_name=region, config=Config(signature_version=UNSIGNED)
        )

    def _verify_anonymous_read(self, region: str, bucket: str, key: str) -> None:
        """Raise unless ``s3://bucket/key`` answers an unsigned HEAD.

        A ``--public`` publish is for readers in other accounts, so its proof is
        a request carrying no credentials at all.
        """
        try:
            self._anonymous_s3_client(region).head_object(Bucket=bucket, Key=key)
        except Exception as exc:
            raise RuntimeError(
                f"--public: s3://{bucket}/{key} is not readable without "
                f"credentials ({exc}), so latest.json was not moved to this "
                "version. The bucket policy grant was written; the usual cause is "
                "account-level S3 Block Public Access (BlockPublicPolicy or "
                "RestrictPublicBuckets) overriding it."
            ) from exc
        self.console.log(
            f"[green]✓[/green] s3://{bucket}/{key} is readable without credentials"
        )

    def _sam_build_and_package(
        self,
        *,
        manifest: FeatureManifest,
        artifact_bucket: str,
        artifact_prefix: str,
        region: str,
    ) -> Path:
        """Run `sam build` + `sam package` so the template's local `CodeUri:`
        paths are rewritten to `s3://...` and the code zips uploaded. Returns
        the path to the packaged template (`.aws-sam/packaged.yaml`).
        """
        if not shutil.which("sam"):
            raise RuntimeError(
                "`sam` (AWS SAM CLI) not found in PATH. It is required to "
                "publish a feature: CloudFormation runs the SAM transform "
                "server-side when deploying via TemplateURL and rejects local "
                "CodeUri paths. Install the AWS SAM CLI and retry."
            )
        self.console.log("[cyan]▸[/cyan] Running sam build…")
        self._run_sam(["sam", "build"], step="sam build")
        out = self.project_dir / ".aws-sam" / "packaged.yaml"
        self.console.log("[cyan]▸[/cyan] Running sam package…")
        cmd = [
            "sam",
            "package",
            "--s3-bucket",
            artifact_bucket,
            "--s3-prefix",
            artifact_prefix,
            "--output-template-file",
            str(out),
            "--region",
            region,
        ]
        if declares_container_image_function(self.project_dir / manifest.template.path):
            # sam package refuses a template with a container-image function
            # unless it is given an image repository, though the image is built
            # later, in the deploying account. It needs one only to be well
            # formed: nothing is pushed to it. Matches the bundled publisher
            # (idp_sdk/_core/publish.py:build_and_package_template).
            cmd += [
                "--image-repository",
                f"{PLACEHOLDER_ACCOUNT}.dkr.ecr.{region}.amazonaws.com/placeholder",
            ]
        self._run_sam(cmd, step="sam package")
        if not out.is_file():
            raise RuntimeError(
                f"Expected packaged template at {out} but sam package did not "
                f"produce it."
            )
        self.console.log(f"[green]✓[/green] SAM package complete → {out}")
        return out

    def _run_sam(self, cmd: List[str], *, step: str) -> None:
        """Run a SAM subprocess, surfacing captured stdout/stderr on failure.

        `check=True` + `capture_output=True` alone would bury the real `sam`
        error inside CalledProcessError; we re-raise a RuntimeError that
        includes the captured output so the user sees the actual cause.
        """
        result = subprocess.run(
            cmd, cwd=self.project_dir, capture_output=True, text=True
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            raise RuntimeError(f"{step} failed (exit {result.returncode}).\n{detail}")

    def _upload_version_artifacts(
        self,
        *,
        s3: Any,
        bucket: str,
        extension_base: str,
        version_prefix: str,
        manifest: FeatureManifest,
        bundle_info: BundleInfo,
        make_public: bool,
        packaged_template_path: Optional[Path] = None,
        images: Any = None,
        terraform_checkout: Optional[Path] = None,
    ) -> List[Dict[str, Any]]:
        artifacts: List[Dict[str, Any]] = []

        def _upload(local_path: Path, key: str, content_type: str) -> None:
            extra: Dict[str, Any] = {"ContentType": content_type}
            s3.upload_file(
                str(local_path),
                bucket,
                key,
                ExtraArgs=extra,
            )
            sha = _sha256(local_path)
            size = local_path.stat().st_size
            artifacts.append(
                {"key": key, "size": size, "sha256": sha, "contentType": content_type}
            )
            self.console.log(
                f"[green]✓[/green] Uploaded s3://{bucket}/{key} ({size:,} bytes)"
            )

        # Bake the publish-time tokens into the (version-free) template before
        # upload, so the published template is self-contained:
        #   <FEATURE_VERSION_TOKEN>          -> manifest.version
        #   <FEATURE_ARTIFACT_PREFIX_TOKEN>  -> extension_base
        #   <FEATURE_BUCKET_TOKEN>           -> bucket
        # Baking (rather than passing CFN parameters) is essential because the
        # CloudFormation console's "Update stack" wizard drops/blanks parameters
        # on a template change — which previously left an empty prefix and a
        # `s3://bucket//<version>/...` bad key. The bucket is still a real CFN
        # parameter (the host's getFeatureLaunchUrl / an installer who re-staged
        # artifacts overrides it at deploy), but baking it as the parameter's
        # DEFAULT means a console Update that drops the param falls back to the
        # publish bucket instead of an empty string. The template lives at the
        # VERSION-FREE base (`<extension_base>/template.yaml`); newest publish
        # overwrites it. This mirrors the bundled publisher
        # (idp_sdk/_core/publish.py:_upload_sample_feature_artifacts) exactly.
        # Prefer the SAM-packaged template (CodeUri rewritten to s3://...); fall
        # back to the raw source only if packaging was skipped (e.g. a feature
        # with no SAM functions). Without the packaged template, CloudFormation
        # rejects the server-side SAM transform with "'CodeUri' is not a valid
        # S3 Uri".
        template_local = (
            packaged_template_path
            if packaged_template_path is not None
            else self.project_dir / manifest.template.path
        )
        baked_template = self.project_dir / ".idp-feature-sdk-template-baked.yaml"
        try:
            template_text = template_local.read_text(encoding="utf-8")
            # Also bake the marketplace identity so it travels with the feature
            # into the host's InstalledFeatures row at install time:
            #   <FEATURE_PRODUCT_CODE_TOKEN>  -> marketplace.productCode
            #   <FEATURE_LISTING_URL_TOKEN>   -> marketplace.listingUrl
            #   <FEATURE_LICENSE_MODE_TOKEN>  -> marketplace.licenseMode (or "none")
            # All are OPTIONAL (empty for non-marketplace features) — no warning
            # if the placeholders are absent, unlike the required tokens above.
            # Shared with pack.py via one helper: these were two independent
            # replace-chains, and adding the third token taught only one of them,
            # which shipped an unbaked literal on this path.
            baked_text = self._bake_feature_tokens(
                template_text, manifest, extension_base, bucket
            )
            if "<FEATURE_VERSION_TOKEN>" not in template_text:
                self.console.log(
                    "[yellow]![/yellow] template.yaml has no <FEATURE_VERSION_TOKEN> "
                    "placeholder — uploading verbatim. Version-bump-via-Update flow "
                    "may not work for this feature. See feature-template/template.yaml."
                )
            if "<FEATURE_ARTIFACT_PREFIX_TOKEN>" not in template_text:
                self.console.log(
                    "[yellow]![/yellow] template.yaml has no "
                    "<FEATURE_ARTIFACT_PREFIX_TOKEN> placeholder — the ui-deployer "
                    "may build a bad artifact key on a stack Update. See "
                    "feature-template/template.yaml."
                )
            publish_operations = _publish_operations()
            where = f"{manifest.featureId} template.yaml"
            try:
                # The image bootstrap's code, image list, bucket and prefix, and
                # every image digest: what idp-cli publish writes into a bundled
                # extension's template.
                if images is not None:
                    baked_text = images.bake(
                        baked_text,
                        bucket=bucket,
                        extension_base=extension_base,
                        version=manifest.version,
                    )
                # Every template, with images or without: a token left in one
                # deploys a function CloudFormation cannot create, or a value that
                # names nothing.
                publish_operations.refuse_unresolved_tokens(baked_text, where)
            except Exception as exc:  # noqa: BLE001 - a digest or token refusal
                raise RuntimeError(str(exc)) from None
            # The images are checked against third-party-sources.json, and the
            # sources they hold published, before the layout is uploaded.
            self._publish_third_party_sources(
                s3, bucket, f"{extension_base}/{manifest.version}", images,
                getattr(self, "_image_request", {}),
            )  # fmt: skip
            if images is not None:
                # The layout before the template that names it, so a reader never
                # sees a template whose images are not there.
                try:
                    result = images.upload(
                        s3, bucket, f"{extension_base}/{manifest.version}"
                    )
                except Exception as exc:  # noqa: BLE001 - ExtensionImageError
                    raise RuntimeError(str(exc)) from None
                self.console.log(
                    f"[green]✓[/green] Image layout: {escape(result.summary())}"
                )
            baked_template.write_text(baked_text, encoding="utf-8")
            if terraform_checkout is not None:
                # The module is translated from exactly the template published,
                # before it is uploaded, so a template the translator refuses is
                # never published without its module.
                from . import terraform as tf_module

                try:
                    tf_module.translate(
                        terraform_checkout,
                        baked_template,
                        self._terraform_module_dir,
                        log=lambda line: self.console.log(escape(line)),
                    )
                except tf_module.ExtensionTerraformError as exc:
                    raise RuntimeError(str(exc)) from None
            # Template is VERSION-FREE: at the extension base, not under <version>/.
            _upload(
                baked_template,
                f"{extension_base}/template.yaml",
                "application/x-yaml",
            )
        finally:
            try:
                baked_template.unlink()
            except FileNotFoundError:
                pass
        _upload(
            bundle_info.path, f"{version_prefix}ui-bundle.js", "application/javascript"
        )

        # manifest.json — serialised, public form of feature.yaml the host reads.
        published = self._public_manifest(manifest)
        published.update(
            host_values.manifest_fields(
                host_values.load_template(self.project_dir / manifest.template.path)
            )
        )
        mf_local = self.project_dir / ".idp-feature-sdk-manifest.json"
        mf_local.write_text(
            json.dumps(published, indent=2, sort_keys=True), encoding="utf-8"
        )
        try:
            _upload(mf_local, f"{version_prefix}manifest.json", "application/json")
        finally:
            mf_local.unlink(missing_ok=True)

        # Agent source zip — if feature.yaml defines agentSource with a packageCommand.
        agent_source = getattr(manifest, "agentSource", None)
        if agent_source and hasattr(agent_source, "artifactPath"):
            artifact_path = self.project_dir / agent_source.artifactPath
            if artifact_path.exists():
                _upload(
                    artifact_path,
                    f"{version_prefix}agent-source.zip",
                    "application/zip",
                )
            else:
                self.console.log(
                    f"[yellow]![/yellow] agentSource.artifactPath "
                    f"'{agent_source.artifactPath}' not found — skipping agent source upload"
                )

        # Vertical-product config preset — if feature.yaml defines configPreset.
        # Uploaded under the version prefix at the same relative path so the
        # ui-deployer custom resource can fetch it with a stable key.
        config_preset = getattr(manifest, "configPreset", None)
        if config_preset and getattr(config_preset, "path", None):
            preset_path = self.project_dir / config_preset.path
            if preset_path.exists():
                content_type = (
                    "application/x-yaml"
                    if preset_path.suffix.lower() in (".yaml", ".yml")
                    else "application/json"
                )
                _upload(
                    preset_path,
                    f"{version_prefix}{config_preset.path}",
                    content_type,
                )
            else:
                self.console.log(
                    f"[yellow]![/yellow] configPreset.path '{config_preset.path}' "
                    f"not found — skipping config preset upload"
                )

        # sha256 file — one artifact per line.
        sha_lines = "\n".join(
            f"{a['sha256']}  {a['key'].rsplit('/', 1)[-1]}" for a in artifacts
        )
        sha_local = self.project_dir / ".idp-feature-sdk-sha256.txt"
        sha_local.write_text(sha_lines + "\n", encoding="utf-8")
        try:
            _upload(sha_local, f"{version_prefix}sha256.txt", "text/plain")
        finally:
            sha_local.unlink(missing_ok=True)

        return artifacts

    def _update_latest_json(
        self,
        *,
        s3: Any,
        bucket: str,
        latest_key: str,
        manifest: FeatureManifest,
        bundle_info: BundleInfo,
        make_public: bool,
    ) -> None:
        payload = {
            "featureId": manifest.featureId,
            "version": manifest.version,
            "displayName": manifest.displayName,
            "bundleSha256": bundle_info.sha256,
            "publishedAt": _now_iso(),
        }
        extra: Dict[str, Any] = {"ContentType": "application/json"}
        s3.put_object(
            Bucket=bucket,
            Key=latest_key,
            Body=json.dumps(payload, indent=2, sort_keys=True).encode("utf-8"),
            **extra,
        )

    @staticmethod
    def _public_manifest(manifest: FeatureManifest) -> Dict[str, Any]:
        """The manifest form stored in the per-version S3 object. Includes
        `defaultParameters` (used by `getFeatureLaunchUrl` to populate CFN parameters).
        """
        return {
            "featureId": manifest.featureId,
            "displayName": manifest.displayName,
            "version": manifest.version,
            "description": manifest.description,
            "iconUrl": manifest.iconUrl,
            "capabilities": list(manifest.capabilities),
            "defaultParameters": dict(manifest.defaultParameters),
            "marketplace": {
                "productCode": manifest.marketplace.productCode,
                "listingUrl": manifest.marketplace.listingUrl,
            },
        }

    @staticmethod
    def _https_url(bucket: str, region: str, key: str) -> str:
        return f"https://{bucket}.s3.{region}.amazonaws.com/{key}"

    def _build_launch_url(
        self,
        *,
        manifest: FeatureManifest,
        region: str,
        template_url: str,
    ) -> str:
        """Helper launch URL that the `idp-feature-cli publish` output prints.

        Note: this URL uses a placeholder MainStackName (`MAINSTACKNAME`) that the
        admin must substitute in. In production this URL is generated server-side
        by the main stack's `getFeatureLaunchUrl` resolver (Phase A) which knows
        the actual stack name and checks the admin's role.
        """
        # NOTE: there is intentionally no `param_FeatureVersion=…` in this
        # URL. The version is baked into the template at publish time
        # (substituted into `<FEATURE_VERSION_TOKEN>`); it is no longer a
        # CFN parameter on feature stacks. Including it here would yield a
        # `Parameters: [FeatureVersion] do not exist in the template`
        # validation error in the CloudFormation console.
        parts = [
            f"templateURL={quote(template_url, safe='')}",
            # ⚠️ Uses the same MAINSTACKNAME placeholder as the parameter below,
            # so a substituted URL yields <host>-feature-<id> — the name the
            # in-product resolver produces and the one the host's reporting
            # rollup matches when it prices a feature's Lambdas. A literal
            # ``idp-feature-<id>`` here installed a stack whose cost was
            # silently unattributed, and would be claimed by a host stack
            # literally named ``idp``.
            f"stackName=MAINSTACKNAME-feature-{quote(manifest.featureId, safe='')}",
            "param_MainStackName=MAINSTACKNAME",
        ]
        for k, v in manifest.defaultParameters.items():
            parts.append(f"param_{quote(k, safe='')}={quote(str(v), safe='')}")
        return (
            f"https://console.aws.amazon.com/cloudformation/home?region={region}"
            f"#/stacks/quickcreate?" + "&".join(parts)
        )

    def _register_with_simulator(
        self,
        *,
        simulator_url: str,
        product_code: str,
        manifest: FeatureManifest,
    ) -> None:
        """POST to the local marketplace-simulator's /admin to create a product
        + (optionally) a public offer. No-op if the simulator doesn't respond —
        we don't want publish to fail because the simulator is offline.

        ``simulator_url`` may be a deployed simulator's IAM-authorized control
        endpoint (a Lambda function URL with AuthType AWS_IAM); the request is then
        SigV4-signed for service ``lambda`` with the caller's AWS credentials. Any
        other URL (a local simulator) is called unsigned. See ``simulator_auth``.
        """
        import urllib.error
        import urllib.request

        from . import simulator_auth

        body = json.dumps(
            {
                "productCode": product_code,
                "displayName": manifest.displayName,
                "dimensions": [{"key": "users", "description": "Users"}],
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{simulator_url.rstrip('/')}/admin/products",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            region = simulator_auth.function_url_region(simulator_url)
            if region:
                simulator_auth.sign(req, region)
            with urllib.request.urlopen(req, timeout=5) as resp:  # nosec B310 - operator-supplied simulator URL in a publish-time CLI, not request input
                resp.read()
            self.console.log(
                f"[green]✓[/green] Registered product [bold]{product_code}[/bold] with simulator"
            )
        except (
            urllib.error.URLError,
            TimeoutError,
            simulator_auth.SimulatorAuthError,
        ) as exc:
            self.console.log(
                f"[yellow]![/yellow] Could not register with simulator at {simulator_url}: {exc}"
            )


def _template_content(text: str) -> str:
    """A template's content as JSON text: every value, and none of its comments.

    What ``sam package`` uploads is the template re-written without comments, so
    this is the text a check on the source must read to agree with a check on the
    packaged template, and a token spelled in a comment reaches no deploy either
    way. CloudFormation's short-form tags are read as plain values, which keeps
    every string (and so every token in it) exactly as written.
    """
    try:
        document = yaml.load(text, Loader=_IntrinsicTolerantLoader)  # nosec B506 - a SafeLoader subclass
    except yaml.YAMLError as exc:
        raise RuntimeError(f"cannot read the template as YAML: {exc}") from None
    return json.dumps(document, default=str, ensure_ascii=False, indent=1)


def refuse_unresolved_template_tokens(text: str, where: str) -> None:
    """Raise ``RuntimeError`` while a template's content still holds a publish token.

    ``idp-cli publish``'s check (``IDPClient().publish.refuse_unresolved_tokens``),
    for a template this package uploads as it is written, such as a pack's wrapper.
    """
    try:
        _publish_operations().refuse_unresolved_tokens(_template_content(text), where)
    except RuntimeError:
        raise
    except Exception as exc:  # noqa: BLE001 - idp_sdk's IDPValidationError
        raise RuntimeError(str(exc)) from None


def _publish_operations() -> Any:
    """``IDPClient().publish``, which ``publish`` needs for the images and token check.

    Imported here rather than at module level, so that every other command of this
    package (``init``, ``validate``, ``build``, the seller service) keeps working
    without ``idp_sdk``. It is not a declared dependency because it must come from
    the accelerator checkout, never by name from a package index, where the name
    belongs to someone else (``docs/dependency-confusion.md``).
    """
    try:
        from idp_sdk import IDPClient
    except ImportError as exc:
        raise RuntimeError(
            "idp-feature-cli publish needs the idp_sdk package of the IDP "
            "accelerator checkout, for the image build and the template checks it "
            "shares with idp-cli publish. Install it from the checkout with "
            "`make setup`, or with `pip install -e lib/idp_common_pkg -e lib/idp_sdk` "
            f"(both on one command, so pip never takes idp_common from an index): {exc}"
        ) from None
    return IDPClient().publish


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
