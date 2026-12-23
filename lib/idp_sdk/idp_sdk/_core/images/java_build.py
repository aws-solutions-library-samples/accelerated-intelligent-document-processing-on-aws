# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The java recipe's jar, built by Maven inside the pinned Maven container.

The host needs neither Java nor Maven. The module is copied to a writable directory
first, because ``mvn package`` writes ``target/`` beside the POM, and the container
runs **as the host user** (``--user <uid>:<gid>``, ``HOME=/tmp``): run as root, it
leaves ``target/`` and the Maven cache owned by root and the publisher cannot delete
them. A jar is architecture-neutral, so the container runs natively on any host.

``project.build.outputTimestamp`` is fixed, which makes the jar plugin and the shade
plugin write the same bytes on every build; without it every publish would produce a
new jar and so a new image digest. Maven runs the module's tests, as the in-stack
build did before.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from xml.sax.saxutils import escape

from .python_build import source_files
from .settings import ImageRef
from .tools import (
    BuildError,
    Runner,
    fresh_dir,
    key_lock,
    key_of,
    normalize_modes,
    publish_dir,
    tree_hash,
)

JAVA_RECIPE_VERSION = 1
#: The earliest time a zip entry can carry; the reproducible-builds convention.
OUTPUT_TIMESTAMP = "1980-01-01T00:00:02Z"
#: Where the jar sits in the image; the java runtime puts /var/task/lib/* on the path.
JAR_DIRECTORY = "lib"


def maven_settings(mirror_url: str) -> str:
    """A ``settings.xml`` that sends every repository request to ``mirror_url``."""
    return (
        "<settings><mirrors><mirror><id>idp-publish-mirror</id>"
        f"<mirrorOf>*</mirrorOf><url>{escape(mirror_url)}</url>"
        "</mirror></mirrors></settings>\n"
    )


def maven_command(
    module: Path,
    repository: Path,
    maven: ImageRef,
    settings_xml: Path | None,
    uid: int,
    gid: int,
) -> list[str]:
    command = [
        "docker",
        "run",
        "--rm",
        "--user",
        f"{uid}:{gid}",
        "-e",
        "HOME=/tmp",
        "-v",
        f"{module}:/src",
        "-v",
        f"{repository}:/m2",
        "-w",
        "/src",
    ]
    if settings_xml is not None:
        command += ["-v", f"{settings_xml}:/settings.xml:ro"]
    command += [
        maven.pinned,
        "mvn",
        "-B",
        "-q",
        "-Dmaven.repo.local=/m2",
        f"-Dproject.build.outputTimestamp={OUTPUT_TIMESTAMP}",
    ]
    if settings_xml is not None:
        command += ["-s", "/settings.xml"]
    command.append("package")
    return command


def build_jar(
    source_dir: Path,
    module_dir: str,
    maven: ImageRef,
    mirror_url: str | None,
    cache: Path,
    runner: Runner,
) -> tuple[Path, str]:
    """``(directory holding lib/<jar>, source hash)``, cached on the module's content."""
    root = Path(source_dir) / module_dir
    if not root.is_dir():
        raise BuildError(f"the java image source {module_dir} is not a directory")
    # Every file of the module, tests included (Maven runs them), but not a
    # previous build's output.
    files = [f for f in source_files(root) if not f.startswith("target/")]
    if "pom.xml" not in files:
        raise BuildError(f"the java image source {module_dir} has no pom.xml")
    content = tree_hash(root, files)
    key = key_of("jar", JAVA_RECIPE_VERSION, content, maven.digest, mirror_url or "")
    with key_lock(key):
        final = cache / "jars" / key
        if final.is_dir():
            return final, content
        staging = fresh_dir(cache / "jars" / f".{key}")
        module = staging / "src"
        for name in files:
            target = module / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / name, target)
        repository = cache / "maven-repository"
        repository.mkdir(parents=True, exist_ok=True)
        settings_xml = None
        if mirror_url:
            settings_xml = staging / "settings.xml"
            settings_xml.write_text(maven_settings(mirror_url), encoding="utf-8")
        runner.run(
            maven_command(
                module, repository, maven, settings_xml, os.getuid(), os.getgid()
            ),
            f"building {module_dir} with Maven (in {maven.name})",
            timeout=3600,
        )
        jars = sorted(
            j
            for j in (module / "target").glob("*.jar")
            if not j.name.startswith("original-")
            and not j.name.endswith(("-sources.jar", "-tests.jar"))
        )
        if len(jars) != 1:
            raise BuildError(
                f"Maven built {len(jars)} jars in {module_dir}/target, not 1: "
                f"{[j.name for j in jars]}"
            )
        tree = staging / "tree"
        (tree / JAR_DIRECTORY).mkdir(parents=True)
        shutil.copyfile(jars[0], tree / JAR_DIRECTORY / jars[0].name)
        normalize_modes(tree)
        publish_dir(tree, final)
        shutil.rmtree(staging)
        return final, content
