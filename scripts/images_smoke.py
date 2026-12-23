#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Build a handful of real images twice and check the build's properties (`make images-smoke`).

The unit tests of ``idp_sdk/_core/images`` run against stand-in tools. This runs the
real ones: Docker with the ``idp-publish`` BuildKit builder, uv, a host CPython 3.12
and the pinned Maven container. One image per recipe and per layer shape, from
directories that exist in today's tree:

* ``summarization`` -- python, with the shared ``idp_common`` layer and dependencies;
* ``create-document-resolver`` -- python, code only (its requirements name nothing);
* ``chat-stream`` -- python-lwa (the Lambda Web Adapter from its arm64 image);
* ``dmn-engine`` -- java, whose jar Maven builds in a container as the host user.

It builds them into ``.aws-sam/images-smoke/a`` and then, with every cache bypassed
(``--no-cache`` for BuildKit and fresh cache directories for the build), into
``.aws-sam/images-smoke/b``, and fails unless:

1. the two ``images.json`` files are byte-identical (the reproducibility property
   the build is accepted on; every digest in them is a hash of the built bytes);
2. every ``.py`` under ``/var/task`` in every Python image has a CPython 3.12
   ``.pyc`` in unchecked-hash mode (the cold-start property: without it Lambda
   compiles every imported module on every cold start);
3. no file under either build directory belongs to another user (the Maven stage
   runs as the host user; run as root it leaves files the publisher cannot delete);
4. neither ``images.json`` nor any file of a layer the build added holds a path of
   this machine (the checkout, the build directory, the interpreter), and every
   hashed row of every ``.dist-info/RECORD`` matches the file it names (a stale row
   for a rewritten console script holds a hash of the interpreter's path);
5. every pin of every Python image's lock is installed in that image.

Docker is required. Without a reachable daemon the run prints ``SKIPPED`` and exits
0, unless ``IMAGES_SMOKE_REQUIRE_DOCKER=1`` (both CIs set it), in which case it
fails: a CI job that cannot reach Docker has checked nothing.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGE = REPO_ROOT / "lib" / "idp_sdk" / "idp_sdk" / "_core" / "images"


def load_engine():
    """The image build package, loaded by path under its own name.

    It imports only the standard library and its own modules (a unit test holds it
    to that), so this needs no installed package: a CI job with Docker, uv and a
    CPython 3.12 runs it without installing the SDK and its dependencies.
    """
    spec = importlib.util.spec_from_file_location(
        "idp_image_build",
        PACKAGE / "__init__.py",
        submodule_search_locations=[str(PACKAGE)],
    )
    if spec is None or spec.loader is None:
        raise SystemExit(f"cannot load {PACKAGE}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


engine = load_engine()
BuildOptions = engine.BuildOptions
ImageSpec = engine.ImageSpec
MirrorSettings = engine.MirrorSettings
build_images = engine.build_images
bytecode_report = engine.bytecode_report
docker_available = engine.docker_available

WORK = REPO_ROOT / ".aws-sam" / "images-smoke"
SPECS = [
    ImageSpec("summarization", "python", "patterns/unified/src/summarization_function"),
    ImageSpec(
        "create-document-resolver",
        "python",
        "nested/api-resolvers/src/lambda/create_document_resolver",
    ),
    ImageSpec("chat-stream", "python-lwa", "src/lambda/chat_stream_processor"),
    ImageSpec(
        "dmn-engine",
        "java",
        "nested/workflows/src/dmn_engine",
        command=("com.amazon.idp.workflows.dmn.Handler::handleRequest",),
    ),
]


def build(name: str, no_cache: bool):
    started = time.monotonic()
    report = build_images(
        SPECS,
        BuildOptions(
            source_dir=REPO_ROOT,
            work_dir=WORK / name / "work",
            store_dir=WORK / name / "oci",
            settings=MirrorSettings.from_sources(),
            no_cache=no_cache,
            log=lambda message: print(message, flush=True),
        ),
    )
    print(
        f"build {name}: {len(report.records)} images in {time.monotonic() - started:.0f} s, "
        f"layout {report.store_bytes / 1e6:.1f} MB",
        flush=True,
    )
    return report


def layer_findings(store_dir: Path, records: list) -> list[str]:
    """What the image layers hold that they must not, and what they miss.

    Every file of every layer this build added is read: none may hold a path of this
    machine (the checkout, the build directory or this interpreter). Every hashed row
    of every ``*.dist-info/RECORD`` must match the file it names: the build rewrites
    console scripts after uv installs them, and a row left as uv wrote it holds a hash
    of this host's interpreter path, which the path check above cannot see and which
    two builds from the same checkout agree on. And every pin of a Python image's lock
    must be installed in it, as ``<name>-<version>.dist-info``.
    """
    import base64
    import csv
    import gzip
    import hashlib
    import posixpath
    import tarfile

    host = [str(REPO_ROOT).encode(), str(WORK).encode(), sys.executable.encode()]
    found: list[str] = []
    blob_dir = store_dir / "blobs" / "sha256"
    for record in records:
        names: set[str] = set()
        hashes: dict[str, str] = {}
        sizes: dict[str, int] = {}
        record_files: dict[str, bytes] = {}
        for layer in record["layers"]:
            path = blob_dir / layer["digest"].split(":", 1)[1]
            with gzip.open(path) as raw, tarfile.open(fileobj=raw, mode="r|") as tar:
                for member in tar:
                    name = member.name.lstrip("./")
                    names.add(name)
                    if not member.isfile() or not name.startswith("var/task/"):
                        continue
                    handle = tar.extractfile(member)
                    data = handle.read() if handle else b""
                    digest = hashlib.sha256(data).digest()
                    hashes[name] = "sha256=" + base64.urlsafe_b64encode(digest).rstrip(
                        b"="
                    ).decode("ascii")
                    sizes[name] = len(data)
                    if name.endswith(".dist-info/RECORD"):
                        record_files[name] = data
                    for marker in host:
                        if marker in data:
                            found.append(
                                f"{record['key']}: {member.name} holds {marker.decode()}"
                            )
        # An image with a lock installed distributions, each with a RECORD; a
        # code-only image (no requirements, so no lock) has none to check.
        if record.get("lock") and not record_files:
            found.append(f"{record['key']}: no .dist-info/RECORD to check")
        for record_name, text in sorted(record_files.items()):
            root = posixpath.dirname(posixpath.dirname(record_name))
            for row in csv.reader(text.decode("utf-8").splitlines()):
                if len(row) != 3 or not row[1]:
                    continue
                listed = posixpath.normpath(posixpath.join(root, row[0]))
                if listed not in hashes:
                    found.append(
                        f"{record['key']}: {record_name} lists {row[0]}, which the "
                        "image does not hold"
                    )
                elif hashes[listed] != row[1]:
                    found.append(
                        f"{record['key']}: {record_name} lists {row[0]} with a hash "
                        "its content does not have"
                    )
                elif row[2] and row[2] != str(sizes[listed]):
                    found.append(
                        f"{record['key']}: {record_name} lists {row[0]} with size "
                        f"{row[2]}, and it holds {sizes[listed]} bytes"
                    )
        for pin in (record.get("lock") or {}).get("pins", []):
            name, _, version = pin.partition("==")
            normalized = name.replace("-", "_").lower()
            if not any(
                n.lower().startswith(f"var/task/{normalized}-{version}.dist-info/")
                for n in names
            ):
                found.append(f"{record['key']}: {pin} is in the lock but not installed")
    return found


def foreign_files(root: Path) -> list[str]:
    uid = os.getuid()
    return [str(p) for p in root.rglob("*") if p.lstat().st_uid != uid]


def main() -> int:
    if not docker_available():
        if os.environ.get("IMAGES_SMOKE_REQUIRE_DOCKER") == "1":
            print("FAILED: no Docker daemon is reachable, and this run requires one")
            return 1
        print(
            "SKIPPED: no Docker daemon is reachable, so no image was built or checked"
        )
        return 0
    if WORK.exists():
        shutil.rmtree(WORK)
    first = build("a", no_cache=False)
    second = build("b", no_cache=True)
    failures: list[str] = []

    one, two = first.images_json.read_bytes(), second.images_json.read_bytes()
    if one != two:
        a = {r["key"]: r["digest"] for r in json.loads(one)["images"]}
        b = {r["key"]: r["digest"] for r in json.loads(two)["images"]}
        differing = sorted(k for k in a if a.get(k) != b.get(k))
        failures.append(
            f"the two builds differ: images.json differs, digests of {differing}"
        )
    for key, problems in bytecode_report(WORK / "a" / "oci", first.records).items():
        if problems:
            failures.append(
                f"{key}: {len(problems)} .py without unchecked-hash bytecode, e.g. {problems[0]}"
            )
    python_images = [
        r for r in first.records if r["recipe"] in ("python", "python-lwa")
    ]
    if len(python_images) != 3:
        failures.append(
            f"expected 3 Python images to check, found {len(python_images)}"
        )
    foreign = foreign_files(WORK)
    if os.getuid() == 0:
        print("note: running as root, so the foreign-owner check cannot fail here")
    if foreign:
        failures.append(
            f"{len(foreign)} files belong to another user, e.g. {foreign[0]}"
        )
    if str(REPO_ROOT) in one.decode() or str(WORK) in one.decode():
        failures.append("images.json holds a path of this machine")
    failures += layer_findings(WORK / "a" / "oci", first.records)

    for record in first.records:
        print(f"  {record['key']}: {record['digest']} ({len(record['layers'])} layers)")
    if failures:
        for failure in failures:
            print(f"FAILED: {failure}")
        return 1
    print(
        "images-smoke passed: identical images.json from two uncached builds, "
        "unchecked-hash bytecode in every Python image, no foreign-owned file"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
