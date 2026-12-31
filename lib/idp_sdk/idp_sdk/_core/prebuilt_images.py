# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Publish from an image layout another host built, with no Docker on this one.

The publish builds every Lambda image into ``.aws-sam/images/oci`` with BuildKit,
which needs a Docker daemon. A host that cannot run one (an unprivileged CI runner)
can publish from a layout a different host built from the same checkout:

1. On a host with Docker, ``python -m idp_sdk._core.prebuilt_images_cli build``
   builds exactly the images a publish of this checkout would build, into the
   publish's own layout directory, and writes :data:`PROVENANCE_FILE` beside
   ``images.json``. It reads ``IDP_SKIP_DOCKERFILE_IMAGES`` and the mirror variables
   as the publish does, and calls no AWS API. ``... verify --layout <dir>`` runs the
   publish's check on its own.
2. On the publishing host, ``IDP_PREBUILT_IMAGES=<that directory>`` makes the
   publish skip its Docker, buildx and builder checks and its image build, and use
   the layout instead, after :func:`verify_layout` has accepted it. Nothing falls
   back to a build: a layout that does not match is a failed publish.
3. The rest of the publish runs on that layout as on its own: the third-party
   notice step scans it, refuses what no image may hold and adds each image's
   notice layer in place, and the sources step checks it and publishes its
   sources. The scan reads the build host's Maven repository and Terraform
   archives from the work directory beside the layout (:data:`SCAN_INPUTS`), so
   those travel with it. Because the notice layers rewrite ``images.json``, a
   layout serves one publish: a second publish from it is refused by the
   provenance check, and needs a fresh copy of the built layout.

What :func:`verify_layout` checks, every one of which fails the publish naming the
images concerned:

* the layout has ``oci-layout``, ``images.json`` and the provenance file, and the
  provenance file was written for these exact ``images.json`` bytes;
* ``IDP_SKIP_DOCKERFILE_IMAGES`` is set the same way on both hosts, so both left
  out the same images and the same extensions;
* the layout's image keys are exactly the keys this publish needs, none missing and
  none extra, with the same recipe and source directory;
* every image's inputs, as :func:`input_fingerprints` hashes them, are unchanged:
  the spec (key, recipe, source, command), the files of its source directory, the
  files of every ``lib/`` package its requirements name, the base-image lock, and
  the image build's recipe versions;
* every image's manifest, config and layer blobs are present and hash to their
  names, and its ``images.json`` record names the same config and layers as its
  manifest.

What it does not check, because the layout does not record it and recomputing it
needs the build itself: the image build's own cache key, which adds the BuildKit
version, the bytecode compiler's version, the resolved third-party lock (which the
index decides at build time) and the code layer as compiled. Mirror and base-image
override settings are not compared either. Both hosts are meant to run the same
commit in the same pipeline, which is what makes those equal in practice.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .images import dockerfile_build, java_build, python_build, recipes
from .images.engine import ImageSpec
from .images.requirements import read_requirements
from .images.store import IMAGES_MANIFEST
from .images.tools import BuildError, key_of, sha256_file, tree_hash

#: Names the prebuilt layout directory; unset or empty, the publish builds its own.
PREBUILT_IMAGES_VARIABLE = "IDP_PREBUILT_IMAGES"
#: Written beside ``images.json`` by the build; never uploaded (the upload reads
#: only the blobs the image records name, and the image list itself).
PROVENANCE_FILE = "prebuilt-images.json"
PROVENANCE_SCHEMA_VERSION = 1
#: The base-image lock every image build reads.
BASE_IMAGE_LOCK = Path("images") / "base-images.lock.json"
#: How many problems a refusal lists before it summarises the rest.
MAX_LISTED_PROBLEMS = 25


class PrebuiltImagesError(Exception):
    """The prebuilt layout cannot be used for this publish."""


def requested_layout(environ: Mapping[str, str]) -> Path | None:
    """The directory ``IDP_PREBUILT_IMAGES`` names, or ``None`` when it is unset."""
    value = (environ.get(PREBUILT_IMAGES_VARIABLE) or "").strip()
    return Path(value) if value else None


# --------------------------------------------------------------------------- #
# Inputs
# --------------------------------------------------------------------------- #


def _tree(source_dir: Path, relative: str, cache: dict[str, str]) -> str:
    """The hash of the files git tracks, or would track, under ``relative``."""
    if relative not in cache:
        root = source_dir / relative
        if not root.is_dir():
            raise PrebuiltImagesError(f"{relative} is not a directory")
        cache[relative] = tree_hash(root, python_build.source_files(root))
    return cache[relative]


def _spec_inputs(
    spec: ImageSpec, source_dir: Path, cache: dict[str, str]
) -> list[object]:
    inputs: list[object] = [
        ("spec", spec.key, spec.recipe, spec.source, spec.command),
        ("source", _tree(source_dir, spec.source, cache)),
    ]
    if spec.recipe in recipes.PYTHON_RECIPES:
        requirement = read_requirements(source_dir, spec.source)
        for package in requirement.first_party:
            inputs.append(
                (
                    "first-party",
                    package.directory,
                    package.extras,
                    _tree(source_dir, package.directory, cache),
                )
            )
    elif spec.recipe in recipes.DOCKERFILE_RECIPES:
        descriptor = dockerfile_build.read_descriptor(source_dir, spec.source)
        inputs.append(("descriptor", descriptor.sha256, descriptor.git_revision))
        if descriptor.context_path:
            inputs.append(
                ("context", _tree(source_dir, descriptor.context_path, cache))
            )
        for name, relative in descriptor.contexts:
            inputs.append(("context", name, _tree(source_dir, relative, cache)))
    return inputs


def input_fingerprints(source_dir: Path, specs: Iterable[ImageSpec]) -> dict[str, str]:
    """``{image key: hash of the inputs a host without Docker can read}``.

    See the module docstring for what is in it and what is not.
    """
    source_dir = Path(source_dir).resolve()
    lock = source_dir / BASE_IMAGE_LOCK
    if not lock.is_file():
        raise PrebuiltImagesError(f"{BASE_IMAGE_LOCK} is missing from {source_dir}")
    common = (
        sha256_file(lock),
        recipes.RECIPE_VERSION,
        python_build.INSTALL_RECIPE_VERSION,
        python_build.BYTECODE_SHARES,
        java_build.JAVA_RECIPE_VERSION,
        dockerfile_build.DOCKERFILE_RECIPE_VERSION,
    )
    cache: dict[str, str] = {}
    fingerprints = {}
    try:
        for spec in specs:
            fingerprints[spec.key] = key_of(
                "prebuilt", common, _spec_inputs(spec, source_dir, cache)
            )
    except BuildError as error:
        raise PrebuiltImagesError(str(error)) from None
    return fingerprints


# --------------------------------------------------------------------------- #
# Provenance
# --------------------------------------------------------------------------- #


def write_provenance(
    layout: Path,
    specs: Sequence[ImageSpec],
    source_dir: Path,
    *,
    skip_dockerfile_images: bool,
) -> Path:
    """Record what the layout was built from, beside its ``images.json``."""
    layout = Path(layout)
    images_json = layout / IMAGES_MANIFEST
    if not images_json.is_file():
        raise PrebuiltImagesError(f"{images_json} does not exist")
    fingerprints = input_fingerprints(source_dir, specs)
    document = {
        "schemaVersion": PROVENANCE_SCHEMA_VERSION,
        "imagesJsonSha256": sha256_file(images_json),
        "skipDockerfileImages": bool(skip_dockerfile_images),
        "images": {
            spec.key: {
                "recipe": spec.recipe,
                "source": spec.source,
                "inputs": fingerprints[spec.key],
            }
            for spec in sorted(specs, key=lambda s: s.key)
        },
    }
    path = layout / PROVENANCE_FILE
    path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", "utf-8")
    return path


def _read_json(path: Path, what: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise PrebuiltImagesError(f"cannot read {what} {path}: {error}") from None


# --------------------------------------------------------------------------- #
# Verification
# --------------------------------------------------------------------------- #


def _blob_problems(layout: Path, record: dict, checked: dict[str, bool]) -> list[str]:
    """What is wrong with one image's blobs; ``checked`` caches per-blob verdicts."""
    blob_dir = layout / "blobs" / "sha256"
    key = record.get("key")

    def intact(digest: object) -> bool:
        if not isinstance(digest, str) or not digest.startswith("sha256:"):
            return False
        if digest not in checked:
            path = blob_dir / digest.split(":", 1)[1]
            checked[digest] = path.is_file() and f"sha256:{sha256_file(path)}" == digest
        return checked[digest]

    digest = record.get("digest")
    if not intact(digest):
        return [f"{key}: its manifest {digest} is missing or does not hash to its name"]
    try:
        manifest = json.loads((blob_dir / str(digest).split(":", 1)[1]).read_bytes())
    except ValueError:
        return [f"{key}: its manifest {digest} is not JSON"]
    if not isinstance(manifest, dict):
        return [f"{key}: its manifest {digest} is not an image manifest"]
    config = (manifest.get("config") or {}).get("digest")
    layers = [layer.get("digest") for layer in manifest.get("layers") or []]
    problems = [
        f"{key}: blob {blob} is missing or does not hash to its name"
        for blob in [config, *layers]
        if not intact(blob)
    ]
    recorded = [layer.get("digest") for layer in record.get("layers") or []]
    if record.get("config") != config or recorded != layers:
        problems.append(
            f"{key}: its images.json record names other blobs than its manifest"
        )
    return problems


def verify_layout(
    layout: Path,
    specs: Sequence[ImageSpec],
    source_dir: Path,
    *,
    skip_dockerfile_images: bool,
) -> list[dict]:
    """The layout's image records, once every check in the module docstring passes.

    Raises :class:`PrebuiltImagesError` listing every problem found otherwise.
    """
    layout = Path(layout)
    if not layout.is_dir():
        raise PrebuiltImagesError(f"{layout} is not a directory")
    for required in ("oci-layout", IMAGES_MANIFEST, PROVENANCE_FILE):
        if not (layout / required).is_file():
            raise PrebuiltImagesError(
                f"{layout} has no {required}; build the layout with "
                "`python -m idp_sdk._core.prebuilt_images_cli build`"
            )
    provenance = _read_json(layout / PROVENANCE_FILE, "the provenance file")
    if not isinstance(provenance, dict) or (
        provenance.get("schemaVersion") != PROVENANCE_SCHEMA_VERSION
    ):
        raise PrebuiltImagesError(
            f"{layout / PROVENANCE_FILE} is not schema version "
            f"{PROVENANCE_SCHEMA_VERSION}"
        )
    if provenance.get("imagesJsonSha256") != sha256_file(layout / IMAGES_MANIFEST):
        raise PrebuiltImagesError(
            f"{layout / IMAGES_MANIFEST} is not the image list "
            f"{PROVENANCE_FILE} was written for"
        )
    built_skipping = bool(provenance.get("skipDockerfileImages"))
    if built_skipping != bool(skip_dockerfile_images):
        raise PrebuiltImagesError(
            "the layout was built with IDP_SKIP_DOCKERFILE_IMAGES "
            + ("set" if built_skipping else "unset")
            + " and this publish has it "
            + ("set" if skip_dockerfile_images else "unset")
            + "; set it the same way on both hosts"
        )
    images = _read_json(layout / IMAGES_MANIFEST, "the image list")
    records = images.get("images") if isinstance(images, dict) else None
    if not isinstance(records, list):
        raise PrebuiltImagesError(f"{layout / IMAGES_MANIFEST} has no image list")

    wanted = {spec.key: spec for spec in specs}
    have = {r.get("key"): r for r in records if isinstance(r, dict)}
    recorded = provenance.get("images")
    recorded = recorded if isinstance(recorded, dict) else {}
    problems = []
    missing = sorted(set(wanted) - set(have))
    extra = sorted(str(k) for k in set(have) - set(wanted))
    if missing:
        problems.append("not in the layout: " + ", ".join(missing))
    if extra:
        problems.append("in the layout but not needed here: " + ", ".join(extra))
    fingerprints = input_fingerprints(source_dir, specs)
    checked: dict[str, bool] = {}
    for key in sorted(set(wanted) & set(have)):
        spec, record = wanted[key], have[key]
        if (record.get("recipe"), record.get("source")) != (spec.recipe, spec.source):
            problems.append(
                f"{key}: built as {record.get('recipe')} from {record.get('source')}, "
                f"needed as {spec.recipe} from {spec.source}"
            )
        entry = recorded.get(key)
        if not isinstance(entry, dict):
            problems.append(f"{key}: {PROVENANCE_FILE} does not list it")
        elif entry.get("inputs") != fingerprints[key]:
            problems.append(
                f"{key}: its inputs changed since the layout was built (source, "
                "lib/ packages, base-image lock or recipe version)"
            )
        problems.extend(_blob_problems(layout, record, checked))
    if problems:
        listed = problems[:MAX_LISTED_PROBLEMS]
        if len(problems) > len(listed):
            listed.append(f"... and {len(problems) - len(listed)} more")
        raise PrebuiltImagesError(
            f"the prebuilt image layout {layout} cannot be used for this publish, "
            "and nothing is rebuilt in its place:\n  " + "\n  ".join(listed)
        )
    return list(records)


#: What the third-party scan reads from the image engine's work cache, relative to
#: the work directory: the Maven repository the jar builds resolved into, to name
#: the classes shaded into a jar, and the verified Terraform release archives, to
#: name the binaries unpacked from them. A host publishing a prebuilt layout needs
#: the build host's copies of both beside the layout (see :func:`work_dir_for`).
SCAN_INPUTS = (
    Path("cache") / "maven-repository",
    Path("cache") / "terraform" / "archives",
)


def work_dir_for(layout: Path) -> Path:
    """The image engine work directory the build left beside ``layout``.

    ``build`` writes the layout to ``.aws-sam/images/oci`` with its work directory
    at ``.aws-sam/images/work``, so it is the layout's sibling ``work``. The
    publish's third-party notice and sources steps read the scan's inputs
    (:data:`SCAN_INPUTS`) from there.
    """
    return Path(layout).parent / "work"


def missing_scan_inputs(work_dir: Path) -> list[str]:
    """The :data:`SCAN_INPUTS` that are not directories under ``work_dir``."""
    return [
        str(relative)
        for relative in SCAN_INPUTS
        if not (Path(work_dir) / relative).is_dir()
    ]


def layout_bytes(layout: Path) -> int:
    """The size of the layout's blobs, which is what an artifact of it carries."""
    blob_dir = Path(layout) / "blobs" / "sha256"
    return sum(p.stat().st_size for p in blob_dir.iterdir() if p.is_file())
