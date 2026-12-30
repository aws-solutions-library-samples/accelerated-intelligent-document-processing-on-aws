# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The publish step: check a publish's image layouts, then upload their sources.

``idp-cli publish`` and ``idp-feature-cli publish`` both call
:func:`publish_release_sources` once the images are built and before anything that
names them is uploaded. The images are checked first (:mod:`.detect`), so an image
holding a component the spec does not list, or lacking a licence file or its
``SOURCES.txt``, stops the publish before any upload; then the sources of the
packages the images hold are fetched, checked and uploaded (:mod:`.collect`).

What needs a source is derived, not listed: besides the spec's own detectors, every
component of the third-party inventory of the images
(``idp_sdk._core.third_party``) in the class whose source a release publishes
(``third_party.licences.source_published_class``: a language runtime no package
manager installed, or a component outside the distribution's package manager whose
declared licence names a copyleft family, dual licences included) must be covered
by a package of the spec for its image's group. The publisher passes the inventory
it already made for the images' notices; without one, the layouts are scanned here.
The web UI bundle is checked the same way, against the spec's ``webUi`` group, by
:func:`check_web_ui` when the publisher has the UI's inventory.

A group of the spec whose ``extension`` names an extension holds only that
extension's images, and its ``SOURCES.txt`` says its sources are in that
extension's own ``sources/``. ``idp-feature-cli publish`` publishes one extension,
so its ``sources/`` is the extension's and holds everything its images hold.
``idp-cli publish`` builds the bundled extensions' images into the release's layout
too, and passes ``extensions`` (each extension's image key scope, its featureId and
its ``<prefix>/extensions/<id>/<version>``): what the images of an extension's group
hold then goes to that extension's ``sources/``, what the other images hold (and
the web UI's packages) to the release's, and an image of an extension's group
outside that extension's scope stops the publish, because its notice would point
at a ``sources/`` that is not published.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from ..images import settings as image_settings
from ..images.sources_spec import SourcesError, Spec, load_spec
from . import collect, detect


def base_names(project_dir: str | Path) -> dict:
    """``{digest: lock entry name}`` of ``images/base-images.lock.json``."""
    try:
        lock = image_settings.load_lock(Path(project_dir))
    except image_settings.SettingsError as error:
        raise SourcesError(str(error)) from None
    return {ref.digest: name for name, ref in lock.items()}


def inventory_components(
    project_dir: str | Path,
    layouts: Iterable[Path],
    cache_dir: Path,
    work_dir: Path | None = None,
) -> list:
    """The third-party inventory's components of the layouts' images, scanned here.

    With ``work_dir``, the image engine's work directory the layouts were built
    with, the scan reads what the build used, as the publishers' notice scan does
    (``third_party.scan_built_images``: the Maven repository a jar build resolved
    into, by which classes shaded into a jar are identified); otherwise the layer
    scans are cached under ``cache_dir/third-party``.
    """
    from .. import third_party

    components: list = []
    for layout in layouts:
        if work_dir is not None:
            found = third_party.scan_built_images(
                Path(layout), Path(work_dir), repo_root=Path(project_dir)
            )
        else:
            found = third_party.scan_images(
                Path(layout),
                repo_root=Path(project_dir),
                cache_dir=Path(cache_dir) / "third-party",
                workers=min(8, os.cpu_count() or 4),
            )
        if found is not None:
            components += found.inventory.components
    return components


def check_layouts(
    project_dir: str | Path,
    layouts: Iterable[Path],
    cache_dir: Path,
    notices: bool = True,
    components: Iterable | None = None,
    work_dir: Path | None = None,
    whole_release: bool = True,
) -> tuple:
    """``(spec, images)`` of the layouts, or :class:`SourcesError` naming every problem.

    ``whole_release`` says the layouts are a whole release (``idp-cli publish``), so
    the spec's groups are checked for completeness and its ``notShipped`` entries
    for staleness against them. An extension publish checks only its own images:
    the spec is the host's, and an extension's images need not hold what the
    host's groups list, so ``whole_release=False`` checks each image's components,
    licence files and ``SOURCES.txt`` and nothing about the groups.

    ``components`` is the third-party inventory of the layouts' images, when the
    caller has it; otherwise the layouts are scanned (:func:`inventory_components`,
    with the image engine's ``work_dir`` when given). ``notices=False`` leaves out the
    files the image build adds, for the layout of a release published before it
    added them.
    """
    layouts = [Path(layout) for layout in layouts]
    spec = load_spec(project_dir)
    bases = base_names(project_dir)
    if components is None:
        components = inventory_components(project_dir, layouts, cache_dir, work_dir)
    classes = detect.class_findings(components)
    images: list = []
    try:
        for layout in layouts:
            images += detect.layout_images(
                layout, spec, bases, Path(cache_dir) / "scans", classes
            )
    except detect.ScanError as error:
        raise SourcesError(str(error)) from None
    problems = detect.check_images(spec, images, notices, complete=whole_release)
    if problems:
        raise SourcesError(
            f"{len(problems)} problem(s) with the images' third-party sources:\n  "
            + "\n  ".join(problems)
        )
    return spec, images


def check_web_ui(
    spec: Spec,
    components: Iterable,
    label: str = "the web UI",
    extension_ui: bool = False,
) -> list:
    """Problems with a web UI bundle's components (the UI inventory's); [] if none.

    Every component in the class whose source a release publishes must be covered by
    a package of the spec's ``webUi`` group, and every package of that group must
    cover a component of the bundle. ``label`` names the bundle in the messages.
    ``extension_ui`` checks an extension's UI, which has no group of the spec, so
    any such component in it is a problem.
    """
    group = None if extension_ui else spec.web_ui_group
    findings = detect.class_findings(components, web_ui=True).get(detect.WEB_UI, [])
    problems, held = [], set()
    for finding in findings:
        package = detect.package_of(spec, finding, group)
        if package is not None:
            held.add(package.key)
        elif not spec.skipped(finding.kind, finding.name, group):
            problems.append(
                f"{label} holds {finding.name} {finding.version} ({finding.kind}), "
                f"whose licence ({finding.licence}) puts it in the class whose source a "
                "release publishes, and no package of third-party-sources.json covers "
                f"it for {group or 'that bundle'}: pin its source in "
                "third-party-sources.json (Third-party sources in docs/deployment.md "
                "says how)"
            )
    if group is not None:
        for package in spec.for_group(group, current=True):
            if package.key not in held:
                problems.append(
                    f"third-party-sources.json lists {package.name} {package.version} "
                    f"for {group}, which {label} does not hold: update or remove it"
                )
    return problems


@dataclass(frozen=True)
class ExtensionTarget:
    """A bundled extension of a release publish, whose groups' sources it holds."""

    #: The key scope of its images in the layout (``<scope>/<key>``).
    scope: str
    #: Its ``featureId``, which a spec group's ``extension`` names.
    feature_id: str
    #: ``<prefix>/extensions/<featureId>/<extension version>``.
    prefix_and_version: str


@dataclass
class SourcesPlan:
    """What each ``sources/`` of a publish holds: the release's and each extension's."""

    spec: Spec
    release: list = field(default_factory=list)
    #: ``[(ExtensionTarget, packages)]``, for the extensions that hold any.
    extensions: list = field(default_factory=list)


def _sorted(packages: Iterable) -> list:
    unique = {p.key: p for p in packages}
    return sorted(unique.values(), key=lambda p: (p.name.lower(), p.version))


def deriver(cache_dir: Path, fetch: collect.Fetch | None = None, signature_check=None):
    """A memoised :func:`upstream.derive` over ``cache_dir``, for :func:`plan_sources`."""
    from . import upstream

    derived: dict = {}

    def derive(finding):
        key = (finding.kind, finding.name, finding.version)
        if key not in derived:
            derived[key] = upstream.derive(
                finding, cache_dir, fetch=fetch, signature_check=signature_check
            )
        return derived[key]

    return derive


def image_packages(spec: Spec, image, derive=None) -> list:
    """The sources one image needs: the pinned packages it holds, and the source
    derived from upstream for each class finding no pinned package covers."""
    found = detect.derived_findings(spec, image)
    if found and derive is None:
        raise SourcesError(
            f"image {image.key} holds components whose source is derived from "
            "upstream, and this step was given no way to derive it"
        )
    return detect.held_packages(spec, [image]) + [derive(f) for f in found]


def plan_sources(
    spec: Spec,
    images: list,
    extensions: Iterable[ExtensionTarget] | None = None,
    web_ui: bool = False,
    derive=None,
) -> SourcesPlan:
    """The packages each ``sources/`` gets; :class:`SourcesError` for a misplaced one.

    Without ``extensions`` everything the images hold is the one target's. With
    them, what an image of an extension's group holds goes to that extension's
    ``sources/``, and that image must be one of the extension's. ``web_ui`` adds the
    packages of the spec's ``webUi`` group to the release's (or the one) target.
    """
    ui = (
        spec.for_group(spec.web_ui_group, current=True)
        if web_ui and spec.web_ui_group
        else []
    )
    if extensions is None:
        held = [p for image in images for p in image_packages(spec, image, derive)]
        return SourcesPlan(spec, _sorted(held + ui))
    targets = list(extensions)
    release, by_target, problems = list(ui), {}, []
    for image in images:
        feature_id = spec.extension_of(image.group)
        held = image_packages(spec, image, derive)
        if not feature_id:
            release += held
            continue
        owner = next(
            (
                t
                for t in targets
                if t.feature_id == feature_id and image.key.startswith(f"{t.scope}/")
            ),
            None,
        )
        if owner is None:
            if held:
                problems.append(
                    f"image {image.key} is in the group {image.group}, whose sources "
                    f"third-party-sources.json publishes in the extension {feature_id}'s "
                    "sources/, and the image is not one of that extension's in this "
                    "publish"
                )
            continue
        by_target.setdefault(owner, []).extend(held)
    if problems:
        raise SourcesError(
            f"{len(problems)} problem(s) with the images' third-party sources:\n  "
            + "\n  ".join(problems)
        )
    return SourcesPlan(
        spec,
        _sorted(release),
        [(t, _sorted(by_target[t])) for t in targets if by_target.get(t)],
    )


@dataclass
class ReleaseSources:
    """What :func:`publish_all_sources` uploaded: the release's ``sources/`` (None
    when it needed none) and each extension's."""

    release: collect.PublishedSources | None
    extensions: list = field(default_factory=list)

    @property
    def manifest_keys(self) -> list:
        uploads = ([self.release] if self.release else []) + list(self.extensions)
        return [u.manifest_key for u in uploads]


def publish_release_sources(
    s3,
    bucket: str,
    prefix_and_version: str,
    project_dir: str | Path,
    layouts: Iterable[Path],
    cache_dir: Path,
    version: str,
    *,
    log: Callable[[str], None] = lambda _line: None,
    upload_extra: dict | None = None,
    fetch: collect.Fetch | None = None,
    components: Iterable | None = None,
    work_dir: Path | None = None,
    whole_release: bool = False,
    signature_check: collect.SignatureCheck | None = None,
) -> collect.PublishedSources | None:
    """Check the layouts and upload the sources of what their images hold, to one
    ``sources/`` (an extension's, for ``idp-feature-cli publish``).

    The layouts are one extension's, not a whole release, unless ``whole_release``
    (see :func:`check_layouts`). ``None`` when no image holds a package of the spec
    (nothing to publish).
    """
    return publish_all_sources(
        s3,
        bucket,
        prefix_and_version,
        project_dir,
        layouts,
        cache_dir,
        version,
        log=log,
        upload_extra=upload_extra,
        fetch=fetch,
        components=components,
        work_dir=work_dir,
        whole_release=whole_release,
        signature_check=signature_check,
    ).release


def publish_all_sources(
    s3,
    bucket: str,
    prefix_and_version: str,
    project_dir: str | Path,
    layouts: Iterable[Path],
    cache_dir: Path,
    version: str,
    *,
    log: Callable[[str], None] = lambda _line: None,
    upload_extra: dict | None = None,
    fetch: collect.Fetch | None = None,
    extensions: Iterable[ExtensionTarget] | None = None,
    web_ui: bool = False,
    components: Iterable | None = None,
    work_dir: Path | None = None,
    whole_release: bool = True,
    signature_check: collect.SignatureCheck | None = None,
) -> ReleaseSources:
    """Check the layouts, then upload the release's ``sources/`` and each extension's.

    Every source of every target is fetched and checked before the first upload.
    """
    spec, images = check_layouts(
        project_dir,
        layouts,
        cache_dir,
        components=components,
        work_dir=work_dir,
        whole_release=whole_release,
    )
    downloads = Path(cache_dir) / "downloads"
    plan = plan_sources(
        spec, images, extensions, web_ui, deriver(downloads, fetch, signature_check)
    )
    for package in plan.release + [p for _t, ps in plan.extensions for p in ps]:
        collect.materialize(package, downloads, fetch)
    result = ReleaseSources(None)
    if plan.release:
        result.release = collect.publish_sources(
            s3,
            bucket,
            prefix_and_version,
            spec,
            plan.release,
            downloads,
            version,
            fetch=fetch,
            log=log,
            upload_extra=upload_extra,
        )
    for target, packages in plan.extensions:
        result.extensions.append(
            collect.publish_sources(
                s3,
                bucket,
                target.prefix_and_version,
                spec,
                packages,
                downloads,
                target.prefix_and_version.rsplit("/", 1)[-1],
                fetch=fetch,
                log=log,
                upload_extra=upload_extra,
            )
        )
    if not plan.release and not plan.extensions:
        log("sources: no image holds a component of third-party-sources.json")
    return result


def stage_sources(
    project_dir: str | Path,
    layouts: Iterable[Path],
    cache_dir: Path,
    out_dir: Path,
    version: str,
    *,
    fetch: collect.Fetch | None = None,
    web_ui: bool = False,
    components: Iterable | None = None,
    work_dir: Path | None = None,
    whole_release: bool = True,
    signature_check: collect.SignatureCheck | None = None,
) -> dict:
    """A dry run of the publish step for one ``sources/``: check the layouts, then
    write into ``out_dir/sources/`` every file the publish would upload and its
    manifest. Nothing is uploaded. Returns the manifest.
    """
    spec, images = check_layouts(
        project_dir,
        layouts,
        cache_dir,
        components=components,
        work_dir=work_dir,
        whole_release=whole_release,
    )
    packages = plan_sources(
        spec,
        images,
        web_ui=web_ui,
        derive=deriver(Path(cache_dir) / "downloads", fetch, signature_check),
    ).release
    return collect.stage_sources(
        spec, packages, Path(cache_dir) / "downloads", Path(out_dir), version, fetch
    )
