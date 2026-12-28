# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The images of one extension template, for ``idp-feature-cli publish``.

``idp-cli publish`` builds the images of the extensions bundled with the accelerator
(``config_library/extensions-oss.yaml``), uploads them in the release's image layout
and stamps their digests into each extension template. An extension that is not
bundled is published with ``idp-feature-cli publish``
(``idp_feature_sdk/publisher.py``), which does the same for that one template,
through this module (reached as ``IDPClient().publish.extension_images``, since a
package outside the SDK may not import ``_core``), with the main publisher's own
code at every step:

Plan
    ``images.inventory.specs_from_inventory`` reads the template's
    ``Metadata.IdpImage`` records with the checkout's ``scripts/image_inventory.py``,
    as it does for every bundled template. ``IDP_SKIP_DOCKERFILE_IMAGES`` is read by
    ``image_publish.dockerfile_images_skipped``; an extension one of whose images
    it leaves out cannot be published, because its template would keep a digest
    token, so the publish refuses before it builds or uploads anything (the main
    publisher leaves such an extension out of its catalog for the same reason).
Build
    ``images.build_images`` into a layout of the extension's own,
    ``<project>/.aws-sam/images/oci``, with the mirror settings of
    ``images.settings`` (the same flags and environment variables, the pinned base
    images of the checkout's ``images/base-images.lock.json``, the same
    ``BUILDKIT_IMAGE``), and the same remote arm64 builder
    (``remote_arm64_builder.publish_remote_builder``) for a ``dockerfile``-recipe image
    this host cannot build.
Bake
    ``image_publish.bake_bootstrap_tokens`` writes the inline bootstrap code
    (``image_bootstrap_inline``, built from the checkout), the content-addressed key
    and SHA-256 of the image list, and the bucket and prefix the bootstrap role may
    read. ``image_publish.stamp_image_digests`` replaces every
    ``<IMAGE_DIGEST:<key>>``, and a built image no token names is refused, as
    ``IDPPublisher.check_every_image_is_stamped`` refuses one.
Upload
    ``image_publish.upload_layout`` to ``<extension base>/<version>/images/``: every
    blob, then the image list under its content-addressed key, then
    ``images.json``.

The extension's own bootstrap contract is the bundled extensions' unchanged: its
``ImageBootstrap`` copies the records of ``images.json`` whose ``stacks`` name the
template's repository-relative path, from ``SourceBucket``, into the extension's
``ImageRepository``. The prefix baked into the role's read grant is the extension
base (``[<prefix>/]extensions/<id>``), so the grant covers this version's layout and
every earlier version's, which an update's garbage collection reads.

The build needs a checkout of this repository: the inventory, the base image pins,
the first-party packages a requirements file names (``lib/idp_common_pkg``) and the
bootstrap's source are all read from it. It is ``--platform-checkout``, then
``IDP_PLATFORM_CHECKOUT``, then the nearest checkout at or above the project
(:func:`resolve_checkout`). Where the project is decides how its paths are named:

* **Inside the checkout** (a bundled-style project): the template path, every
  ``Metadata.IdpImage.source`` and the bootstrap's ``Stacks`` are relative to the
  checkout's root (``feature-platform/<name>/template.yaml``), as before.
* **Outside it** (an out-of-tree extension, for instance in a repository of its
  own that clones the accelerator beside or inside itself): they are relative to
  the **project directory**, the one holding ``feature.yaml`` (``template.yaml``,
  ``feature-api``), and must stay inside it; the images are keyed
  ``<featureId>/<key>`` (``feature.yaml``), so a clone under another directory
  name keys them the same. None of it names the checkout, so ``images.json``, its
  content-addressed key and the baked template are the same wherever the checkout
  is. A first-party package is named ``${IDP_PLATFORM_CHECKOUT}/lib/<package>``
  (``images/requirements.py``) and built from the checkout.

The ``idp_sdk`` that runs this must be that checkout's, or the images would be
built by one tree's engine and copied by another tree's bootstrap: it is inside the
checkout, or a byte-for-byte install of its ``lib/idp_sdk`` (a non-editable
``pip install``). ``IDP_ALLOW_FOREIGN_FIRST_PARTY=1`` downgrades that refusal to a
note, as it does for the test suites' provenance guard.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional

import yaml

from idp_sdk.exceptions import IDPValidationError

from . import image_bootstrap_inline, image_publish
from .cfn_yaml import load_cfn_yaml

#: What marks a directory as a checkout of this repository, for the image build.
CHECKOUT_MARKERS = (
    Path("scripts") / "image_inventory.py",
    Path("images") / "base-images.lock.json",
)
#: The extension's own layout and build caches, under its project directory.
LAYOUT_DIR = Path(".aws-sam") / "images" / "oci"
WORK_DIR = Path(".aws-sam") / "images" / "work"
#: The bootstrap custom resource every extension stack with images declares.
BOOTSTRAP_TYPE = "Custom::IdpImageBootstrap"
#: Downgrades the provenance refusal to a note (``scripts/tests/first_party_provenance.py``).
FOREIGN_OVERRIDE_VARIABLE = "IDP_ALLOW_FOREIGN_FIRST_PARTY"
#: Names the accelerator checkout when ``--platform-checkout`` does not.
PLATFORM_CHECKOUT_VARIABLE = "IDP_PLATFORM_CHECKOUT"
#: Names an out-of-tree extension's root when ``--extension-root`` does not.
EXTENSION_ROOT_VARIABLE = "IDP_EXTENSION_ROOT"
#: The checkout's ``idp_sdk`` package, which the running one must be.
CHECKOUT_SDK_PACKAGE = Path("lib") / "idp_sdk" / "idp_sdk"
_AFFIRMATIVE = ("1", "true", "yes", "y", "on")


class ExtensionImageError(IDPValidationError):
    """The extension's images cannot be built, uploaded or stamped."""


def template_content(text: str) -> str:
    """A template's content as JSON text: every value, and none of its comments.

    What ``sam package`` uploads is the template without its comments, so a token
    spelled only in a comment reaches no deploy, and every decision about what a
    template names (``declares_images``, the token checks) reads this instead of
    the source text. Intrinsics come back as ``{"!Tag": value}``, which keeps every
    string, and every token in it, as written.
    """
    try:
        document = load_cfn_yaml(text)
    except yaml.YAMLError as error:
        raise ExtensionImageError(f"cannot read the template: {error}") from None
    return json.dumps(document, default=str, ensure_ascii=False, indent=1)


def declares_images(text: str) -> bool:
    """Whether a template names a digest-form image or carries the inline bootstrap.

    Pass the template's content (:func:`template_content`), not its source text,
    so that a token in a comment does not count.
    """
    return bool(image_publish.DIGEST_TOKEN.search(text)) or (
        image_bootstrap_inline.PLACEHOLDER in text
    )


def is_checkout(path: Path) -> bool:
    """Whether ``path`` is a checkout of this repository (:data:`CHECKOUT_MARKERS`)."""
    return all((Path(path) / marker).is_file() for marker in CHECKOUT_MARKERS)


def find_checkout(start: Path) -> Optional[Path]:
    """The nearest directory at or above ``start`` that is a checkout of this repository."""
    start = Path(start).resolve()
    for candidate in (start, *start.parents):
        if is_checkout(candidate):
            return candidate
    return None


def resolve_checkout(
    project_dir: Path, named: Optional[str], environ: Mapping[str, str]
) -> Path:
    """The accelerator checkout an extension's images are built with.

    ``named`` (``--platform-checkout``) first, then ``IDP_PLATFORM_CHECKOUT``, then
    the nearest checkout at or above the project (:func:`find_checkout`). A named
    directory that is not a checkout is refused rather than passed over, so a
    mistyped path is not silently replaced by whatever checkout the walk finds.
    """
    for value, origin in (
        (named, "--platform-checkout"),
        (environ.get(PLATFORM_CHECKOUT_VARIABLE), PLATFORM_CHECKOUT_VARIABLE),
    ):
        if value is None or not str(value).strip():
            continue
        path = Path(str(value).strip()).expanduser().resolve()
        if not is_checkout(path):
            raise ExtensionImageError(
                f"{origin} names {path}, which is not a checkout of the IDP "
                "accelerator (it has no "
                + " or ".join(m.as_posix() for m in CHECKOUT_MARKERS)
                + ")"
            )
        return path
    found = find_checkout(project_dir)
    if found is None:
        raise ExtensionImageError(
            f"{Path(project_dir).resolve()} is not inside a checkout of the IDP "
            "accelerator, and its template names container images. The image build "
            "reads the image inventory, the pinned base images, the first-party "
            "packages and the image bootstrap from a checkout: name one with "
            f"--platform-checkout <path> or {PLATFORM_CHECKOUT_VARIABLE}=<path> "
            "(see 'Out-of-tree extensions' in docs/feature-platform-developer-"
            "guide.md), or move the project into the checkout"
        )
    return found


#: The manifest an extension project's identity is read from.
FEATURE_MANIFEST = "feature.yaml"


def project_scope(project_dir: Path) -> str:
    """The image-key scope of a project outside the checkout: its ``featureId``.

    Read from ``feature.yaml``, so it is a property of the repository rather than
    of the directory name a clone happens to have; a project without one (a
    caller of the SDK that is not ``idp-feature-cli``) falls back to its
    directory's name.
    """
    manifest = Path(project_dir) / FEATURE_MANIFEST
    if manifest.is_file():
        try:
            document = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as error:
            raise ExtensionImageError(f"cannot read {manifest}: {error}") from None
        feature_id = document.get("featureId") if isinstance(document, dict) else None
        if isinstance(feature_id, str) and feature_id.strip():
            return feature_id.strip()
    return Path(project_dir).resolve().name


def resolve_extension_root(
    project_dir: Path, named: Optional[str], environ: Mapping[str, str]
) -> Path:
    """What ``${IDP_EXTENSION_ROOT}`` names for a project outside the checkout.

    ``named`` (``--extension-root``), then ``IDP_EXTENSION_ROOT``, then the top
    level of the git repository the project is in, then the project directory
    itself. It must hold the project, so that a path under it says where in the
    extension's own repository a shared package or file is.
    """
    from .images import roots

    project = Path(project_dir).resolve()
    for value, origin in (
        (named, "--extension-root"),
        (environ.get(EXTENSION_ROOT_VARIABLE), EXTENSION_ROOT_VARIABLE),
    ):
        if value is None or not str(value).strip():
            continue
        path = Path(str(value).strip()).expanduser().resolve()
        if not path.is_dir() or not project.is_relative_to(path):
            raise ExtensionImageError(
                f"{origin} names {path}, which is not a directory holding the "
                f"extension project {project}"
            )
        return path
    return roots.git_toplevel(project) or project


def same_package_sources(installed: Path, source: Path) -> bool:
    """Whether ``installed`` is a byte-for-byte install of the package at ``source``.

    How a non-editable install (``pip install <checkout>/lib/idp_sdk``) is told
    apart from a different tree's ``idp_sdk``: every ``.py`` file of ``source`` is
    installed under the same relative name, and every file installed (package data
    included) is the same bytes as ``source``'s. A file of ``source`` that the
    package does not ship is not required. Bytecode caches are ignored.
    """

    def files(root: Path, pattern: str) -> Dict[str, Path]:
        return {
            p.relative_to(root).as_posix(): p
            for p in root.rglob(pattern)
            if p.is_file()
            and "__pycache__" not in p.relative_to(root).parts
            and p.suffix != ".pyc"
        }

    if not source.is_dir() or not installed.is_dir():
        return False
    ours, theirs = files(installed, "*"), files(source, "*")
    source_modules = {name for name in theirs if name.endswith(".py")}
    if not source_modules or not source_modules <= ours.keys():
        return False
    if not ours.keys() <= theirs.keys():
        return False
    return all(ours[name].read_bytes() == theirs[name].read_bytes() for name in ours)


@dataclass
class ImageBuildRequest:
    """What the caller asked for: the publish flags of the image build.

    ``mirror_flags`` maps a setting of ``images.settings.ENVIRONMENT_DEFAULTS`` to
    its flag value (a list for ``python_extra_index_url`` and ``registry_mirrors``);
    a setting with no flag defaults from its environment variables.
    ``remote_arm64_builder`` is ``auto``, ``always``, ``never`` or ``None``
    (``IDP_REMOTE_ARM64_BUILDER``, then ``auto``).
    """

    mirror_flags: Dict[str, Any] = field(default_factory=dict)
    remote_arm64_builder: Optional[str] = None
    jobs: Optional[int] = None
    #: ``--platform-checkout``: the accelerator checkout to build with, when the
    #: project is not inside it (``IDP_PLATFORM_CHECKOUT``, then the nearest
    #: checkout above the project).
    platform_checkout: Optional[str] = None
    #: ``--extension-root``: what ``${IDP_EXTENSION_ROOT}`` names for a project
    #: outside the checkout (``IDP_EXTENSION_ROOT``, then the git top level of
    #: the project, then the project directory).
    extension_root: Optional[str] = None


def mirror_settings(flags: Mapping[str, Any], environ: Mapping[str, str]):
    """The resolved mirror settings, refusing an unknown setting or a bad value."""
    from .images import settings as image_settings

    try:
        return image_settings.MirrorSettings.from_sources(dict(flags), environ)
    except image_settings.SettingsError as error:
        raise ExtensionImageError(str(error)) from None


class ExtensionImages:
    """The images of one extension template: plan, build, bake and upload them."""

    def __init__(
        self,
        project_dir: Path,
        template_path: Path,
        request: Optional[ImageBuildRequest] = None,
        *,
        environ: Optional[Mapping[str, str]] = None,
        log: Callable[[str], None] = print,
        progress: Optional[Callable[[str], None]] = None,
        engine: Optional[Callable[..., Any]] = None,
    ):
        self.project_dir = Path(project_dir).resolve()
        self.template_path = Path(template_path).resolve()
        self.request = request or ImageBuildRequest()
        self.environ = os.environ if environ is None else environ
        self.log = log
        self.progress = progress
        #: The image engine, ``images.build_images`` unless a test replaces it.
        self.engine = engine
        checkout = resolve_checkout(
            self.project_dir, self.request.platform_checkout, self.environ
        )
        self.checkout = checkout
        #: What chose the checkout: the flag, the environment, or the search.
        self.checkout_origin = (
            "--platform-checkout"
            if (self.request.platform_checkout or "").strip()
            else PLATFORM_CHECKOUT_VARIABLE
            if (self.environ.get(PLATFORM_CHECKOUT_VARIABLE) or "").strip()
            else "search"
        )
        #: Whether the project is outside the checkout, so that its paths are
        #: named relative to the project rather than to the checkout.
        self.out_of_tree = not self.project_dir.is_relative_to(checkout)
        #: The root the template path, image sources and ``Stacks`` are relative to.
        self.source_root = self.project_dir if self.out_of_tree else checkout
        #: What ``${IDP_EXTENSION_ROOT}`` names; ``None`` inside the checkout.
        self.extension_root = (
            resolve_extension_root(
                self.project_dir, self.request.extension_root, self.environ
            )
            if self.out_of_tree
            else None
        )
        try:
            self.template = self.template_path.relative_to(self.source_root).as_posix()
        except ValueError:
            where = (
                f"the extension project {self.project_dir}"
                if self.out_of_tree
                else f"the checkout {checkout}"
            )
            raise ExtensionImageError(
                f"{self.template_path} is not inside {where}"
            ) from None
        #: An extension's images are keyed ``<scope>/<key>`` in images.json: inside
        #: the checkout by its template's directory, as a bundled extension's are;
        #: outside it by its ``featureId``, which the repository holds, so the keys
        #: do not change with the name the project was cloned under.
        self.scope = (
            project_scope(self.project_dir)
            if self.out_of_tree
            else self.template_path.parent.name
        )
        self.layout_dir = self.project_dir / LAYOUT_DIR
        self.work_dir = self.project_dir / WORK_DIR
        self.specs: List[Any] = []
        self.digests: Dict[str, str] = {}
        self.report: Any = None
        self.upload_result: Optional[image_publish.LayoutUploadResult] = None
        self._check_provenance()

    # ------------------------------------------------------------------ #
    # Plan
    # ------------------------------------------------------------------ #

    def _check_provenance(self) -> None:
        here = Path(__file__).resolve()
        if here.is_relative_to(self.checkout):
            return
        installed = here.parent.parent
        if same_package_sources(installed, self.checkout / CHECKOUT_SDK_PACKAGE):
            return
        message = (
            f"the idp_sdk running this publish is {installed}, which is not "
            f"from the checkout the images are built with ({self.checkout}): it is "
            "neither inside it nor a byte-for-byte install of its "
            f"{CHECKOUT_SDK_PACKAGE.as_posix()}; install the checkout's packages "
            "with `make setup` (or `pip install <checkout>/lib/idp_sdk`), or pin "
            "PYTHONPATH to its lib/ package roots"
        )
        override = (self.environ.get(FOREIGN_OVERRIDE_VARIABLE) or "").strip().lower()
        if override in _AFFIRMATIVE:
            self.log(f"Note: {message} ({FOREIGN_OVERRIDE_VARIABLE} is set)")
            return
        raise ExtensionImageError(message)

    def plan(self) -> List[Any]:
        """The template's images; refuses what the publish could not complete.

        Read before anything is built or uploaded: an image the build would leave
        out, a template that is part of the main stack, and a bootstrap whose
        ``Stacks`` would select none of the template's images.
        """
        from .images import BuildError, recipes, specs_from_inventory
        from .images.inventory import load_inventory_module

        try:
            module = load_inventory_module(self.checkout)
            if self.out_of_tree:
                # Outside the checkout no template is the main stack's, and the
                # images are keyed by the scope rather than by a directory the
                # project-relative template path does not have.
                specs = specs_from_inventory(
                    self.project_dir,
                    [self.template],
                    inventory_dir=self.checkout,
                    key_scope=self.scope,
                )
            else:
                root_closure = (
                    module.root_stack_templates(self.checkout)
                    if (self.checkout / module.ROOT_TEMPLATE).is_file()
                    else []
                )
                if self.template in root_closure:
                    raise ExtensionImageError(
                        f"{self.template} is part of the main stack; publish it "
                        "with idp-cli publish"
                    )
                specs = specs_from_inventory(self.checkout, [self.template])
            document = module.load_template(self.template, self.source_root)
        except (BuildError, ValueError, OSError, yaml.YAMLError) as error:
            message = str(error)
            if self.out_of_tree:
                message += (
                    f" (the project is outside the checkout {self.checkout}, so its "
                    "template's Metadata.IdpImage.source and ImageBootstrap Stacks "
                    f"are relative to the project directory, {self.project_dir})"
                )
            if self.out_of_tree and self.checkout_origin == PLATFORM_CHECKOUT_VARIABLE:
                message += (
                    f"; the checkout is the one {PLATFORM_CHECKOUT_VARIABLE} names, "
                    "which takes the place of a checkout the project is inside"
                )
            raise ExtensionImageError(message) from None
        skipped = [s.key for s in specs if s.recipe in recipes.DOCKERFILE_RECIPES]
        if skipped and image_publish.dockerfile_images_skipped(self.environ):
            raise ExtensionImageError(
                f"{image_publish.SKIP_DOCKERFILE_IMAGES_VARIABLE} is set, so "
                f"{', '.join(skipped)} would not be built, and an extension "
                "template that names an image the publish did not build cannot be "
                "uploaded (every function that pulls it would fail to create). "
                f"Unset {image_publish.SKIP_DOCKERFILE_IMAGES_VARIABLE} to build it"
            )
        if specs:
            self._check_bootstrap(document)
        self.specs = specs
        return specs

    def _check_bootstrap(self, document: Mapping[str, Any]) -> None:
        """Refuse a template whose bootstrap would copy none of its images."""
        resources = document.get("Resources") or {}
        bootstraps = {
            name: (body.get("Properties") or {})
            for name, body in resources.items()
            if isinstance(body, dict) and body.get("Type") == BOOTSTRAP_TYPE
        }
        if not bootstraps:
            raise ExtensionImageError(
                f"{self.template} names container images but declares no "
                f"{BOOTSTRAP_TYPE}, so nothing would copy them into its repository; "
                "start from feature-platform/feature-template/template.yaml"
            )
        for name, properties in sorted(bootstraps.items()):
            stacks = properties.get("Stacks")
            if isinstance(stacks, str):
                stacks = [s for s in stacks.split(",") if s]
            if not isinstance(stacks, list) or self.template not in stacks:
                raise ExtensionImageError(
                    f"{self.template}: {name} copies the images of Stacks "
                    f"{stacks!r}, which does not name this template, so it would copy "
                    f"none of its images; set Stacks to [{self.template}]"
                )

    # ------------------------------------------------------------------ #
    # Settings and build
    # ------------------------------------------------------------------ #

    def apply_settings(self) -> Any:
        """Resolve the mirror settings and export them to this process's environment.

        The tool environment (package indexes, npm registry, Node and Maven mirrors)
        and ``BUILDKIT_IMAGE`` go into this process's environment because the
        caller, ``idp-feature-cli publish`` (through ``publish.extension_images``),
        runs the extension's own builds afterwards in this process with tools it
        starts itself, and they must use the same mirrors as the image build.
        ``idp-cli publish`` does not export them: it hands each tool it starts a
        copy of the environment carrying them (``IDPPublisher.tool_environment``).
        """
        from .images import settings as image_settings

        settings = mirror_settings(self.request.mirror_flags, self.environ)
        try:
            lock = image_settings.load_lock(self.checkout)
            buildkit = image_settings.buildkit_reference(settings, lock)
        except image_settings.SettingsError as error:
            raise ExtensionImageError(str(error)) from None
        os.environ.update(settings.tool_environment())
        os.environ["BUILDKIT_IMAGE"] = buildkit
        self.settings = settings
        return settings

    def build(
        self,
        *,
        region: str,
        bucket: str,
        expected_bucket_owner: Optional[str] = None,
        build: Optional[Callable[..., Any]] = None,
    ) -> Any:
        """Build the planned images into the extension's layout; the engine's report."""
        from .images import (
            BuildError,
            BuildOptions,
            SettingsError,
            build_images,
            recipes,
            remote,
        )
        from .remote_arm64_builder import (
            publish_remote_builder,
        )

        if not hasattr(self, "settings"):
            self.apply_settings()
        try:
            if any(s.recipe in recipes.DOCKERFILE_RECIPES for s in self.specs):
                mode = remote.resolve_mode(
                    self.request.remote_arm64_builder, self.environ
                )
                remote_builder = publish_remote_builder(
                    mode, region, bucket, expected_bucket_owner
                )
            else:
                mode, remote_builder = remote.DEFAULT_MODE, None
            self.log(
                f"Building {len(self.specs)} container images (arm64, into "
                f"{self.layout_dir})"
            )
            report = (build or self.engine or build_images)(
                self.specs,
                BuildOptions(
                    source_dir=self.source_root,
                    platform_dir=self.checkout if self.out_of_tree else None,
                    extension_dir=self.extension_root,
                    work_dir=self.work_dir,
                    store_dir=self.layout_dir,
                    settings=self.settings,
                    jobs=self.request.jobs,
                    log=self.log,
                    remote_arm64_builder=mode,
                    remote_builder=remote_builder,
                    remote_unavailable=remote.remote_unavailable_reason(mode),
                    progress=self.progress,
                ),
            )
        except (BuildError, SettingsError, ValueError) as error:
            raise ExtensionImageError(
                f"Container image build failed: {error}"
            ) from None
        self.report = report
        try:
            self.digests = image_publish.image_digests(report.records)
        except image_publish.ImagePublishError as error:
            raise ExtensionImageError(str(error)) from None
        return report

    # ------------------------------------------------------------------ #
    # Bake and upload
    # ------------------------------------------------------------------ #

    def manifest_location(self, prefix_and_version: str) -> Dict[str, str]:
        """The content-addressed key and SHA-256 the upload will give the image list.

        Computed from the local layout, so the template can be baked and checked
        before anything is uploaded; :meth:`upload` checks the upload agrees.
        """
        sha256 = image_publish.file_sha256(
            self.layout_dir / image_publish.IMAGES_MANIFEST
        )
        return {
            "key": image_publish.content_manifest_key(prefix_and_version, sha256),
            "sha256": sha256,
        }

    def bake(self, text: str, *, bucket: str, extension_base: str, version: str) -> str:
        """``text`` with the bootstrap's tokens and every image digest written in.

        ``extension_base`` is ``[<prefix>/]extensions/<id>``; the layout is under
        ``<extension_base>/<version>/images/``. Refuses a digest token whose image was
        not built and an image no token names.
        """
        location = self.manifest_location(f"{extension_base}/{version}")
        text = image_publish.bake_bootstrap_tokens(
            text,
            code=self._inline_code(text),
            manifest_key=location["key"],
            manifest_sha256=location["sha256"],
            bucket=bucket,
            prefix=extension_base,
        )
        return self._stamp(text, self.digests, "were built")

    def precheck(self, text: str, *, bucket: str, extension_base: str) -> str:
        """``text`` baked as :meth:`bake` bakes it, with placeholders for what the
        build has not produced yet: each planned image's digest, the image list's key
        and hash, and the inline code.

        So the caller can run the same refusals on the source template before
        anything is built or uploaded: a digest token naming no planned image, a
        planned image no token names, and (through the caller's token check) any
        publish token the publish would leave in it. :meth:`bake` runs them again on
        the template it uploads.
        """
        placeholder = "sha256:" + "0" * 64
        text = image_publish.bake_bootstrap_tokens(
            text,
            # The real code: building it is cheap, and a failure is reported now.
            code=self._inline_code(text),
            manifest_key="placeholder",
            manifest_sha256="0" * 64,
            bucket=bucket,
            prefix=extension_base,
        )
        planned = {spec.key: placeholder for spec in self.specs}
        return self._stamp(text, planned, "are planned")

    def _inline_code(self, text: str) -> Optional[str]:
        """The checkout's inline bootstrap code as a YAML scalar, if ``text`` needs it."""
        if image_bootstrap_inline.PLACEHOLDER not in text:
            return None
        try:
            return image_bootstrap_inline.yaml_scalar(
                image_bootstrap_inline.build_inline_code(self.checkout)
            )
        except image_bootstrap_inline.InlineBuildError as error:
            raise ExtensionImageError(str(error)) from None

    def _stamp(self, text: str, digests: Dict[str, str], verb: str) -> str:
        """``text`` with every digest token replaced; refuses a token or image left over."""
        try:
            text, used = image_publish.stamp_image_digests(
                text, digests, scope=self.scope, where=self.template
            )
        except image_publish.ImagePublishError as error:
            raise ExtensionImageError(str(error)) from None
        unused = image_publish.unused_images(digests, used)
        if unused:
            raise ExtensionImageError(
                f"These images {verb} but {self.template} names none of them: "
                + ", ".join(unused)
            )
        return text

    def upload(
        self,
        s3: Any,
        bucket: str,
        prefix_and_version: str,
        *,
        transfer_config: Any = None,
    ) -> image_publish.LayoutUploadResult:
        """Upload the layout to ``<prefix_and_version>/images/``."""
        expected = self.manifest_location(prefix_and_version)
        try:
            result = image_publish.upload_layout(
                s3,
                bucket,
                prefix_and_version,
                self.layout_dir,
                transfer_config=(
                    transfer_config
                    if transfer_config is not None
                    else image_publish.layout_transfer_config()
                ),
                log=self.log,
            )
        except image_publish.ImagePublishError as error:
            raise ExtensionImageError(
                f"Uploading the image layout failed: {error}"
            ) from None
        if result.manifest_key != expected["key"]:
            raise ExtensionImageError(
                f"the image list was uploaded as {result.manifest_key}, and the "
                f"template was baked with {expected['key']}"
            )
        self.upload_result = result
        return result


def refuse_unresolved_tokens(text: str, where: str) -> None:
    """Refuse ``text`` while it holds any publish token; see ``image_publish``."""
    image_publish.refuse_unresolved_tokens(text, where)


__all__ = [
    "ExtensionImageError",
    "ExtensionImages",
    "ImageBuildRequest",
    "declares_images",
    "find_checkout",
    "is_checkout",
    "mirror_settings",
    "refuse_unresolved_tokens",
    "resolve_checkout",
    "resolve_extension_root",
    "same_package_sources",
]
