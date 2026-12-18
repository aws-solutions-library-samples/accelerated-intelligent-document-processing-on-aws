# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Build a set of images into one local OCI layout.

:func:`build_images` takes the images to build (:class:`ImageSpec`, normally from
the template inventory), and runs, in order:

1. the pinned base images, after any override or registry mirror;
2. one wheel per first-party package the images name, from the checkout;
3. one lock and one install per distinct requirement set, and one install per
   first-party wheel (shared by every image that uses it);
4. each image's code layer (Python, compiled) or jar (java, built by Maven);
5. one ``docker buildx build`` per image whose cache key is new, exported as an OCI
   tarball with ``rewrite-timestamp=true`` and merged into the layout;
6. ``images.json`` and ``index.json``, and a prune of every blob no image uses.

Steps 3 to 5 run ``jobs`` at a time. Nothing in the build runs arm64 code, except
the ``RUN`` steps of a ``dockerfile``-recipe image (``dockerfile_build.py``), which
need an arm64 host or QEMU, checked when the first such image misses the cache.

Cache keys
    An image's key is a hash of its recipe version, its Dockerfile text (which
    names its layers), every build argument by **digest**, the BuildKit version,
    the bytecode interpreter's version, its lock's hash, each first-party wheel's
    content hash and its code tree's hash. No key includes a path, a registry
    host, a bucket or a Region, so a second Region's publish (or a mirror serving
    the same bytes) hits every key. The digest itself comes from the exported
    bytes, never from a file-list hash: a changed build argument cannot keep an
    old digest (the defect PR #2629 recorded for the in-stack build's tags).
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Sequence

from . import dockerfile_build, java_build, python_build, recipes
from .requirements import RequirementSet, first_party_packages, read_requirements
from .settings import ImageRef, MirrorSettings, inspect_digest_with_docker, load_lock
from .store import PLATFORM, Store, bytecode_findings, task_files
from .tools import BuildError, Runner, fresh_dir, key_of, remove_tree

#: Fixed time for every file and history entry in the exported images.
SOURCE_DATE_EPOCH = "0"
DEFAULT_BUILDER = "idp-publish"
MAX_DEFAULT_JOBS = 8


@dataclass(frozen=True)
class ImageSpec:
    """One image to build: what the template inventory knows about it."""

    key: str
    recipe: str
    source: str  # repository-relative directory
    command: tuple[str, ...] | None = None  # the users' common ImageConfig.Command
    stacks: tuple[str, ...] = ()  # templates whose functions use it
    users: tuple[str, ...] = ()  # "<template>#<logical id>"


@dataclass
class BuildOptions:
    source_dir: Path
    work_dir: Path  # caches and scratch; never inside the layout
    store_dir: Path  # the OCI layout
    settings: MirrorSettings = field(default_factory=MirrorSettings)
    builder: str = DEFAULT_BUILDER
    jobs: int | None = None
    no_cache: bool = False  # bypass BuildKit's cache and this module's image cache
    prune: bool = True
    log: Callable[[str], None] = print
    inspect_digest: Callable[[str], str] | None = inspect_digest_with_docker
    #: Answers whether this host runs arm64 build steps natively or under QEMU, and
    #: raises when it can do neither; read only when a dockerfile-recipe image builds.
    arm64_execution: Callable[[], str] = dockerfile_build.arm64_execution
    #: Checks a dockerfile-recipe image's Hugging Face revisions before it builds.
    verify_hub_revisions: Callable[[dockerfile_build.Descriptor], None] = (
        dockerfile_build.verify_hub_revisions
    )


@dataclass
class BuildReport:
    records: list[dict]
    images_json: Path
    built: list[str]
    cached: list[str]
    seconds: float
    store_bytes: int
    pruned_blobs: int


def default_jobs() -> int:
    return max(1, min(os.cpu_count() or 1, MAX_DEFAULT_JOBS))


# --------------------------------------------------------------------------- #
# BuildKit
# --------------------------------------------------------------------------- #


def ensure_builder(runner: Runner, builder: str, buildkit: ImageRef) -> str:
    """Create the docker-container builder if missing, start it; its BuildKit version.

    An existing builder is used as it is, whatever BuildKit image it runs; its
    version is part of every cache key, so a different BuildKit cannot reuse an image
    another one built.
    """
    exists = runner.run(
        ["docker", "buildx", "inspect", builder], "inspecting the builder", check=False
    )
    if exists.returncode != 0:
        created = runner.run(
            [
                "docker",
                "buildx",
                "create",
                "--name",
                builder,
                "--driver",
                "docker-container",
                "--driver-opt",
                f"image={buildkit.pinned}",
            ],
            f"creating the docker-container builder {builder}",
            check=False,
        )
        if (
            created.returncode != 0
            and runner.run(
                ["docker", "buildx", "inspect", builder],
                "inspecting the builder",
                check=False,
            ).returncode
            != 0
        ):
            raise BuildError(
                f"could not create the builder {builder}: {created.stderr.strip()[-500:]}"
            )
    started = runner.run(
        ["docker", "buildx", "inspect", "--bootstrap", builder],
        f"starting the builder {builder}",
        timeout=600,
    )
    for line in started.stdout.splitlines():
        label, _, value = line.partition(":")
        if label.strip().lower() in ("buildkit version", "buildkit"):
            return value.strip().split()[0].lstrip("v")
    raise BuildError(f"the builder {builder} did not report a BuildKit version")


def buildx_command(
    builder: str,
    context: Path,
    output: Path,
    build_args: dict[str, str],
    contexts: dict[str, Path],
    no_cache: bool,
    dockerfile: Path | None = None,
    labels: dict[str, str] | None = None,
) -> list[str]:
    command = [
        "docker",
        "buildx",
        "build",
        "--builder",
        builder,
        "--platform",
        PLATFORM,
        "--provenance=false",
        "--sbom=false",
        "--build-arg",
        f"SOURCE_DATE_EPOCH={SOURCE_DATE_EPOCH}",
    ]
    for name, value in sorted(build_args.items()):
        command += ["--build-arg", f"{name}={value}"]
    for name, path in sorted(contexts.items()):
        command += ["--build-context", f"{name}={path}"]
    for name, value in sorted((labels or {}).items()):
        command += ["--label", f"{name}={value}"]
    if no_cache:
        command.append("--no-cache")
    command += [
        "--file",
        str(dockerfile or context / "Dockerfile"),
        "--output",
        f"type=oci,dest={output},rewrite-timestamp=true",
        str(context),
    ]
    return command


# --------------------------------------------------------------------------- #
# The build
# --------------------------------------------------------------------------- #


class _KeyedLocks:
    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}

    def __call__(self, key: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(key, threading.Lock())


class _Arm64Check:
    """Whether this host can run arm64 build steps, asked once, when first needed.

    Only a dockerfile-recipe image that misses the cache runs arm64 code, so a host
    without QEMU can still rebuild a layout whose dockerfile images are cached. The
    answer (or the refusal) is computed on the first such miss and reused.
    """

    def __init__(self, check: Callable[[], str], log: Callable[[str], None]):
        self._check = check
        self._log = log
        self._lock = threading.Lock()
        self._answer: str | None = None
        self._error: BuildError | None = None

    def __call__(self, key: str) -> str:
        with self._lock:
            if self._answer is None and self._error is None:
                try:
                    self._answer = self._check()
                except BuildError as error:
                    self._error = error
                if self._answer and self._answer != "native":
                    self._log(
                        "  WARNING: dockerfile-recipe images run their arm64 build "
                        "steps under QEMU emulation on this host, which takes much "
                        "longer than on an arm64 host"
                    )
            if self._error is not None:
                raise BuildError(f"image {key}: {self._error}")
            return str(self._answer)


def _validate(specs: Sequence[ImageSpec], source_dir: Path) -> None:
    keys: set[str] = set()
    for spec in specs:
        if spec.key in keys:
            raise BuildError(f"two images are both named {spec.key!r}")
        keys.add(spec.key)
        if spec.recipe not in recipes.RECIPES:
            raise BuildError(
                f"image {spec.key}: unknown recipe {spec.recipe!r} "
                f"(known: {', '.join(recipes.RECIPES)})"
            )
        if not (source_dir / spec.source).is_dir():
            raise BuildError(
                f"image {spec.key}: source {spec.source} is not a directory"
            )
        if (
            spec.recipe == "python-lwa"
            and not (source_dir / spec.source / "run.sh").is_file()
        ):
            raise BuildError(
                f"image {spec.key}: the python-lwa recipe starts {recipes.LWA_ENTRYPOINT}, "
                f"and {spec.source}/run.sh does not exist"
            )
        if spec.recipe in recipes.DOCKERFILE_RECIPES:
            try:
                dockerfile_build.read_descriptor(source_dir, spec.source)
            except BuildError as error:
                raise BuildError(f"image {spec.key}: {error}") from None


def build_images(specs: Sequence[ImageSpec], options: BuildOptions) -> BuildReport:
    started = time.monotonic()
    source_dir = Path(options.source_dir).resolve()
    work = Path(options.work_dir).resolve()
    cache = work / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    scratch = fresh_dir(work / "scratch")
    jobs = options.jobs or default_jobs()
    log = options.log
    runner = Runner(options.settings.tool_environment(), work / "build.log")
    (work / "build.log").write_text("", encoding="utf-8")
    _validate(specs, source_dir)
    store = Store(options.store_dir)
    store.init()

    images = options.settings.resolve_images(
        load_lock(source_dir), options.inspect_digest
    )
    python_specs = [s for s in specs if s.recipe in recipes.PYTHON_RECIPES]
    requirements = {
        s.key: read_requirements(source_dir, s.source) for s in python_specs
    }

    if not specs:
        records: list[dict] = []
        path = store.write_images_manifest(records)
        store.write_index(records)
        pruned = store.prune([]) if options.prune else 0
        return BuildReport(
            records, path, [], [], time.monotonic() - started, store.size(), pruned
        )

    arm64 = _Arm64Check(options.arm64_execution, log)
    buildkit_version = ensure_builder(runner, options.builder, images["buildkit"])
    compiler = python_build.find_compiler(runner) if python_specs else None

    # First-party wheels, once each.
    wheels: dict[str, python_build.Wheel] = {}
    for package in sorted(
        {p for r in requirements.values() for p in r.first_party},
        key=lambda p: p.directory,
    ):
        if package.directory in wheels:
            continue
        log(f"  wheel {package.directory}")
        path, content = python_build.build_wheel(
            source_dir,
            package.directory,
            cache / "wheels" / package.directory.replace("/", "_"),
            runner,
        )
        wheels[package.directory] = python_build.Wheel(
            package, path, content, python_build._wheel_version(path)
        )

    first_party_names = set(first_party_packages(source_dir).values())
    locks = _KeyedLocks()
    pool = concurrent.futures.ThreadPoolExecutor(jobs)
    try:
        # Locks and installs: one per distinct requirement set.
        def prepare_set(req: RequirementSet):
            with locks(repr(req)):
                if req.empty:
                    return None, None
                lock = python_build.compile_lock(
                    req, wheels, options.settings, cache, runner, first_party_names
                )
                deps = None
                if python_build.lock_pins(lock):
                    deps = python_build.install_dependencies(
                        lock,
                        options.settings,
                        compiler,
                        cache,
                        runner,
                        jobs,  # type: ignore[arg-type]
                    )
                return lock, deps

        distinct = {repr(r): r for r in requirements.values()}
        prepared = dict(zip(distinct, pool.map(prepare_set, distinct.values())))
        first_party_dirs = dict(
            zip(
                wheels,
                pool.map(
                    lambda w: python_build.install_first_party(
                        w,
                        options.settings,
                        compiler,
                        cache,
                        runner,
                        jobs,  # type: ignore[arg-type]
                    ),
                    wheels.values(),
                ),
            )
        )

        def build_one(spec: ImageSpec) -> tuple[dict, bool]:
            return _build_image(
                spec,
                source_dir,
                cache,
                scratch,
                store,
                options,
                runner,
                compiler,
                images,
                buildkit_version,
                requirements.get(spec.key),
                prepared,
                first_party_dirs,
                wheels,
                locks,
                jobs,
                arm64,
            )

        results = list(pool.map(build_one, specs))
    finally:
        pool.shutdown(wait=True)

    records = [r for r, _ in results]
    built = [r["key"] for r, hit in results if not hit]
    cached = [r["key"] for r, hit in results if hit]
    path = store.write_images_manifest(records)
    store.write_index(records)
    pruned = store.prune([r["digest"] for r in records]) if options.prune else 0
    remove_tree(scratch)
    return BuildReport(
        records, path, built, cached, time.monotonic() - started, store.size(), pruned
    )


def _common_command(spec: ImageSpec) -> tuple[str, ...] | None:
    return tuple(spec.command) if spec.command else None


def _build_image(
    spec: ImageSpec,
    source_dir: Path,
    cache: Path,
    scratch: Path,
    store: Store,
    options: BuildOptions,
    runner: Runner,
    compiler: python_build.Compiler | None,
    images: dict[str, ImageRef],
    buildkit_version: str,
    requirement: RequirementSet | None,
    prepared: dict,
    first_party_dirs: dict[str, Path],
    wheels: dict[str, python_build.Wheel],
    locks: _KeyedLocks,
    jobs: int,
    arm64: "_Arm64Check | None" = None,
) -> tuple[dict, bool]:
    contexts: dict[str, Path] = {}
    build_args: dict[str, str] = {}
    labels = {"org.idp.image.recipe": spec.recipe}
    lock_info = None
    inputs: list[object] = []
    descriptor = None
    build_context: Path | None = None
    dockerfile_path: Path | None = None
    if spec.recipe in recipes.DOCKERFILE_RECIPES:
        descriptor = dockerfile_build.read_descriptor(source_dir, spec.source)
        with locks(f"context:{spec.key}"):
            if descriptor.git_revision:
                build_context, context_hash = dockerfile_build.fetch_git(
                    str(descriptor.git_repository),
                    descriptor.git_revision,
                    cache,
                    runner,
                )
            else:
                build_context, context_hash = dockerfile_build.stage_tree(
                    source_dir, str(descriptor.context_path), cache
                )
            for name, relative in descriptor.contexts:
                contexts[name], named_hash = dockerfile_build.stage_tree(
                    source_dir, relative, cache
                )
                inputs.append(("context", name, named_hash))
        dockerfile_path = build_context / descriptor.dockerfile
        if not dockerfile_path.is_file():
            raise BuildError(
                f"image {spec.key}: {descriptor.dockerfile} is not a file of its "
                "build context"
            )
        base = dockerfile_build.base_image(
            descriptor, images, options.settings.registry_mirrors
        )
        build_args.update(dockerfile_build.build_arguments(descriptor, base))
        labels = dockerfile_build.labels(descriptor)
        inputs += [
            ("descriptor", descriptor.sha256),
            ("main-context", context_hash),
            ("dockerfile-recipe", dockerfile_build.DOCKERFILE_RECIPE_VERSION),
        ]
    elif spec.recipe in recipes.PYTHON_RECIPES:
        assert requirement is not None
        lock, deps = prepared[repr(requirement)]
        for index, package in enumerate(requirement.first_party):
            contexts[f"fp-{index}"] = first_party_dirs[package.directory]
            inputs.append(("fp", wheels[package.directory].content_sha256))
        if deps is not None:
            contexts["deps"] = deps
        with locks(f"code:{spec.source}"):
            code, code_hash = python_build.stage_code(
                source_dir, spec.source, cache, compiler, runner, jobs
            )
        contexts["code"] = code
        base = images["lambda-python"]
        if lock is not None:
            lock_info = python_build.lock_summary(lock)
            labels["org.idp.image.lock-sha256"] = lock.sha256
            inputs.append(("lock", lock.sha256))
        inputs += [
            ("code", code_hash),
            ("compiler", compiler.version if compiler else None),
        ]
        if spec.recipe == "python-lwa":
            build_args["LAMBDA_ADAPTER_IMAGE"] = images["lambda-adapter"].pinned
            inputs.append(("adapter", images["lambda-adapter"].digest))
    else:
        maven = images["maven"]
        with locks(f"jar:{spec.source}"):
            code, code_hash = java_build.build_jar(
                source_dir,
                spec.source,
                maven,
                options.settings.maven_mirror_url,
                cache,
                runner,
            )
        contexts["code"] = code
        base = images["lambda-java"]
        inputs += [("jar", code_hash, maven.digest, java_build.JAVA_RECIPE_VERSION)]
    if descriptor is None:
        build_args["BASE_IMAGE"] = base.pinned
        layers = recipes.Layers(
            first_party=sum(1 for n in contexts if n.startswith("fp-")),
            deps="deps" in contexts,
            code=True,
        )
        text = recipes.dockerfile(spec.recipe, layers, _common_command(spec), labels)
    else:
        # The Dockerfile is part of the main context, whose hash is in the inputs;
        # the arguments and labels the build adds are named here.
        text = json.dumps({"args": build_args, "labels": labels}, sort_keys=True)
    image_key = key_of(
        "image",
        recipes.RECIPE_VERSION,
        text,
        base.digest,
        buildkit_version,
        SOURCE_DATE_EPOCH,
        PLATFORM,
        python_build.INSTALL_RECIPE_VERSION,
        python_build.BYTECODE_SHARES,
        java_build.JAVA_RECIPE_VERSION,
        sorted(inputs, key=repr),
    )
    index_path = cache / "images" / f"{image_key}.json"
    hit = False
    manifest_digest = None
    if not options.no_cache and index_path.is_file():
        manifest_digest = json.loads(index_path.read_text(encoding="utf-8"))["digest"]
        hit = store.complete(manifest_digest)
    if not hit:
        output = scratch / f"{spec.key.replace('/', '__')}.oci.tar"
        if descriptor is not None:
            assert build_context is not None
            assert arm64 is not None
            mode = arm64(spec.key)
            options.verify_hub_revisions(descriptor)
            context = build_context
            command = buildx_command(
                options.builder,
                build_context,
                output,
                build_args,
                contexts,
                options.no_cache,
                dockerfile=dockerfile_path,
                labels=labels,
            )
            timeout = descriptor.timeout_minutes * 60
            options.log(f"  build {spec.key} ({spec.recipe}, arm64 steps {mode})")
        else:
            context = fresh_dir(scratch / spec.key.replace("/", "__"))
            (context / "Dockerfile").write_text(text, encoding="utf-8")
            command = buildx_command(
                options.builder, context, output, build_args, contexts, options.no_cache
            )
            timeout = 3600
            options.log(f"  build {spec.key} ({spec.recipe})")
        began = time.monotonic()
        runner.run(
            command,
            f"building image {spec.key} (docker buildx build)",
            timeout=timeout,
        )
        if descriptor is not None:
            options.log(
                f"  built {spec.key} in {time.monotonic() - began:.0f} s "
                f"(arm64 steps {mode})"
            )
        manifest = store.import_oci_tar(output)
        output.unlink()
        if descriptor is None:
            shutil.rmtree(context)
        manifest_digest = manifest.digest
        index_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = index_path.with_name(f".{index_path.name}.tmp")
        tmp.write_text(json.dumps({"digest": manifest_digest}) + "\n", encoding="utf-8")
        os.replace(tmp, index_path)
    else:
        options.log(f"  cached {spec.key}")
    manifest = store.manifest(manifest_digest)  # type: ignore[arg-type]
    record = {
        "key": spec.key,
        "digest": manifest.digest,
        "mediaType": manifest.media_type,
        "size": manifest.size,
        "platform": PLATFORM,
        "config": manifest.config,
        "layers": [{"digest": d, "size": s} for d, s in manifest.layers],
        "recipe": spec.recipe,
        "source": spec.source,
        "baseImage": base.digest,
        "lock": lock_info,
        "stacks": sorted(set(spec.stacks)),
        "users": sorted(set(spec.users)),
    }
    return record, hit


# --------------------------------------------------------------------------- #
# Checks on a finished layout
# --------------------------------------------------------------------------- #


def bytecode_report(store_dir: Path, records: Iterable[dict]) -> dict[str, list[str]]:
    """``{key: findings}`` for every Python image; an empty list is a pass."""
    store = Store(store_dir)
    report: dict[str, list[str]] = {}
    for record in records:
        if record.get("recipe") not in recipes.PYTHON_RECIPES:
            continue
        report[record["key"]] = bytecode_findings(task_files(store, record["digest"]))
    return report


def docker_available() -> bool:
    try:
        return (
            subprocess.run(
                ["docker", "info"], capture_output=True, timeout=60
            ).returncode
            == 0
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
