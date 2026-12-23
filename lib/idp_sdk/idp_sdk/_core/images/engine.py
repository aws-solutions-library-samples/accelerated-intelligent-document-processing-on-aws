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
the ``RUN`` steps of a ``dockerfile``-recipe image (``dockerfile_build.py``). Where
those run is decided per image when it misses the cache (``remote.py``): natively on
an arm64 host, under QEMU only for an image declared ``qemuSafe``, and otherwise in
the remote arm64 builder the caller supplies (``BuildOptions.remote_builder``). A
remote build runs the same ``docker buildx build`` command line with its paths moved,
and its OCI tarball is imported into the layout like a local one, after its bytes
and its manifest digest are checked against what the remote build reported. Where an
image was built is not part of its cache key or of ``images.json``; the key's
BuildKit version is the local builder's, while a remote build uses the pinned
BuildKit image (after overrides and mirrors) that the local builder is created from.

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
import dataclasses
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from typing import Callable, Iterable, Mapping, Sequence

from . import (
    dockerfile_build,
    java_build,
    python_build,
    recipes,
    remote,
    terraform_tools,
)
from .requirements import (
    RequirementSet,
    extension_distributions,
    first_party_packages,
    read_requirements,
)
from .roots import Roots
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
    #: ``Metadata.IdpImage.addFiles`` of a python-recipe image: ``((to, context),)``.
    add_files: tuple[tuple[str, str], ...] = ()


@dataclass
class BuildOptions:
    #: The root every image source (``ImageSpec.source``) is relative to.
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
    #: ``auto``, ``always`` or ``never``: whether a dockerfile-recipe image may be
    #: built by ``remote_builder`` (see ``remote.py``).
    remote_arm64_builder: str = remote.DEFAULT_MODE
    #: Builds an image on a native arm64 machine; ``None`` when none is configured.
    remote_builder: "remote.RemoteBuilder | None" = None
    #: Why there is no remote builder, for the refusal when one is needed.
    remote_unavailable: str = (
        "no remote arm64 builder is configured here (idp-cli publish configures one "
        "in the publishing account; python -m idp_sdk._core.images build takes "
        "--remote-bucket)"
    )
    #: Downloads one URL to a file: the python-terraform recipe's Terraform and
    #: provider archives (``terraform_tools.py``), checked against the lock after.
    fetch: Callable[[str, Path], None] = terraform_tools.fetch_url
    #: Lines of a remote build's log as they arrive; ``None`` sends them to ``log``.
    progress: Callable[[str], None] | None = None
    #: The accelerator checkout, when it is not ``source_dir``: an extension
    #: project outside it. The base-image pins, the wheel build backend and the
    #: first-party ``lib/`` packages are read from here, the image sources from
    #: ``source_dir``, and a requirements file names a first-party package only as
    #: ``${IDP_PLATFORM_CHECKOUT}/lib/<package>`` (``requirements.py``).
    platform_dir: Path | None = None
    #: The extension root of a project outside the checkout
    #: (``${IDP_EXTENSION_ROOT}``; ``roots.py``), or ``None``.
    extension_dir: Path | None = None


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


#: How many times, and how far apart, the builder is asked for its version, and
#: how long a repeated ``inspect`` may take. The first one may pull the BuildKit
#: image, so it keeps the long timeout; by a repeat the container exists.
BUILDER_VERSION_ATTEMPTS = 10
BUILDER_VERSION_RETRY_SECONDS = 3.0
BUILDER_VERSION_RETRY_TIMEOUT = 60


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
    # `inspect --bootstrap` can return with the node's container started but its
    # buildkitd not yet answering, and then prints no version line (measured on a
    # docker-in-docker daemon). Asking again once buildkitd is up does report it.
    output = ""
    for attempt in range(BUILDER_VERSION_ATTEMPTS):
        if attempt:
            time.sleep(BUILDER_VERSION_RETRY_SECONDS)
        output = runner.run(
            ["docker", "buildx", "inspect", "--bootstrap", builder],
            f"starting the builder {builder}",
            timeout=BUILDER_VERSION_RETRY_TIMEOUT if attempt else 600,
        ).stdout
        version = buildkit_version_of(output)
        if version:
            return version
    raise BuildError(
        f"the builder {builder} did not report a BuildKit version after "
        f"{BUILDER_VERSION_ATTEMPTS} attempts: {output.strip()[-1000:]}"
    )


def buildkit_version_of(inspect_output: str) -> str | None:
    """The BuildKit version ``docker buildx inspect`` printed, without the ``v``.

    Recent buildx prints ``BuildKit version: v0.35.2``; older releases print
    ``Buildkit: v0.12.6``. ``None`` when the output has no such line.
    """
    for line in inspect_output.splitlines():
        label, _, value = line.partition(":")
        if label.strip().lower() in ("buildkit version", "buildkit") and value.strip():
            return value.strip().split()[0].lstrip("v")
    return None


def buildx_command(
    builder: str,
    context: PurePath,
    output: PurePath,
    build_args: dict[str, str],
    contexts: Mapping[str, PurePath],
    no_cache: bool,
    dockerfile: PurePath | None = None,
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


class _Arm64Placement:
    """Where each dockerfile-recipe image's arm64 build steps run (``remote.place``).

    Only a dockerfile-recipe image that misses the cache runs arm64 code, so a host
    that cannot run arm64 steps still rebuilds a layout whose dockerfile images are
    cached, without a remote build. What the host can do is asked once, on the
    first such miss, and reused; the placement is then decided per image, because
    it depends on whether that image is declared safe under QEMU.
    """

    def __init__(self, options: BuildOptions):
        self._options = options
        self._lock = threading.Lock()
        self._asked = False
        self._host: str | None = None
        self._problem: str | None = None
        self._warned = False

    def __call__(self, key: str, qemu_safe: bool) -> str:
        options = self._options
        with self._lock:
            if not self._asked:
                self._asked = True
                try:
                    self._host = options.arm64_execution()
                except BuildError as error:
                    self._problem = str(error)
            placement = remote.place(
                key,
                qemu_safe,
                options.remote_arm64_builder,
                self._host,
                self._problem,
                options.remote_builder is not None,
                options.remote_unavailable,
            )
            if placement == "emulated" and not self._warned:
                self._warned = True
                options.log(
                    "  WARNING: dockerfile-recipe images declared qemuSafe run their "
                    "arm64 build steps under QEMU emulation on this host, which takes "
                    "much longer than on an arm64 host"
                )
            return placement


#: How an out-of-tree extension's template names an image source in the checkout.
PLATFORM_CHECKOUT_PREFIX = "${IDP_PLATFORM_CHECKOUT}/"


def resolve_source(source: str, platform_dir: Path | None) -> str:
    """``source`` as the build reads it: a ``${IDP_PLATFORM_CHECKOUT}/`` one as an
    absolute path in ``platform_dir`` (``source_dir / <absolute>`` is that path),
    any other unchanged. Without ``platform_dir`` the prefix is refused."""
    if not source.startswith(PLATFORM_CHECKOUT_PREFIX):
        return source
    if platform_dir is None:
        raise BuildError(
            f"the image source {source} names the platform checkout, which only an "
            "extension project outside the checkout may do"
        )
    root = Path(platform_dir).resolve()
    resolved = (root / source[len(PLATFORM_CHECKOUT_PREFIX) :]).resolve()
    if not resolved.is_relative_to(root):
        raise BuildError(
            f"the image source {source} leads outside the platform checkout"
        )
    return str(resolved)


def image_roots(options: BuildOptions, source_dir: Path) -> Roots:
    """The roots a path of this build may name (``roots.py``)."""
    return Roots(
        source=source_dir,
        platform=None
        if options.platform_dir is None
        else Path(options.platform_dir).resolve(),
        extension=None
        if options.extension_dir is None
        else Path(options.extension_dir).resolve(),
    )


def _validate(
    specs: Sequence[ImageSpec],
    source_dir: Path,
    platform_dir: Path | None = None,
    extension_dir: Path | None = None,
) -> None:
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
        if (
            spec.recipe == "python-terraform"
            and not (source_dir / spec.source / recipes.TERRAFORM_RUNNER).is_file()
        ):
            raise BuildError(
                f"image {spec.key}: the python-terraform recipe runs "
                f"{recipes.TERRAFORM_ENTRYPOINT[1]}, and "
                f"{spec.source}/{recipes.TERRAFORM_RUNNER} does not exist"
            )
        if spec.recipe in recipes.DOCKERFILE_RECIPES:
            try:
                dockerfile_build.read_descriptor(
                    source_dir, spec.source, platform_dir, extension_dir
                )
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
    # A ${IDP_PLATFORM_CHECKOUT}/ source is built from the checkout and recorded as
    # spelled, so that images.json names no machine's checkout.
    recorded_sources = {s.key: s.source for s in specs}
    specs = [
        dataclasses.replace(s, source=resolve_source(s.source, options.platform_dir))
        for s in specs
    ]
    _validate(specs, source_dir, options.platform_dir, options.extension_dir)
    for spec in specs:
        if spec.add_files:  # refused here, before anything is built
            python_build.added_files(
                spec.add_files, image_roots(options, source_dir), spec.key
            )
    store = Store(options.store_dir)
    store.init()

    # The checkout's pins, wheel build backend and lib/ packages; the sources above.
    platform_dir = (
        source_dir
        if options.platform_dir is None
        else Path(options.platform_dir).resolve()
    )
    images = options.settings.resolve_images(
        load_lock(platform_dir), options.inspect_digest
    )
    python_specs = [s for s in specs if s.recipe in recipes.PYTHON_RECIPES]
    requirements = {
        s.key: read_requirements(
            source_dir,
            s.source,
            None if options.platform_dir is None else platform_dir,
            options.extension_dir,
        )
        for s in python_specs
    }

    if not specs:
        records: list[dict] = []
        path = store.write_images_manifest(records)
        store.write_index(records)
        pruned = store.prune([]) if options.prune else 0
        return BuildReport(
            records, path, [], [], time.monotonic() - started, store.size(), pruned
        )

    arm64 = _Arm64Placement(options)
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
            platform_dir,
            package.directory,
            cache / "wheels" / re.sub(r"[^A-Za-z0-9._-]+", "_", package.directory),
            runner,
            root=Path(package.location) if package.location else None,
        )
        wheels[package.directory] = python_build.Wheel(
            package, path, content, python_build._wheel_version(path)
        )

    # The extension's own packages too: none may be resolved from an index either.
    first_party_names = set(first_party_packages(platform_dir).values()) | {
        p.distribution for r in requirements.values() for p in r.first_party
    }
    if options.extension_dir is not None:
        first_party_names |= extension_distributions(Path(options.extension_dir))
    locks = _KeyedLocks()
    restore_sigterm = _stop_remote_builds_on_sigterm(options)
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
    except BaseException:
        # An interrupt (or a failed image) arrives here, on the calling thread; a
        # remote build is waiting on a worker thread, which never sees it. Cancel
        # those builds so they stop and clean up instead of running to the end.
        cancel = getattr(options.remote_builder, "cancel", None)
        if callable(cancel):
            cancel()
        raise
    finally:
        pool.shutdown(wait=True)
        restore_sigterm()

    records = [{**r, "source": recorded_sources[r["key"]]} for r, _ in results]
    built = [r["key"] for r, hit in results if not hit]
    cached = [r["key"] for r, hit in results if hit]
    path = store.write_images_manifest(records)
    store.write_index(records)
    pruned = store.prune([r["digest"] for r in records]) if options.prune else 0
    remove_tree(scratch)
    return BuildReport(
        records, path, built, cached, time.monotonic() - started, store.size(), pruned
    )


def _stop_remote_builds_on_sigterm(options: BuildOptions) -> Callable[[], None]:
    """While remote builds may run, turn SIGTERM into KeyboardInterrupt.

    A CI runner cancels a job with SIGTERM, whose default ends the process with no
    cleanup, so a remote build would run on and its staged objects stay. Raised as
    an interrupt instead, it reaches the cancel below like Ctrl-C does. Only the
    main thread may install a handler; elsewhere this does nothing. Returns the
    function that puts the previous handler back.
    """
    if options.remote_builder is None or (
        threading.current_thread() is not threading.main_thread()
    ):
        return lambda: None

    def interrupt(signum, _frame):
        raise KeyboardInterrupt(f"signal {signum}")

    previous = signal.signal(signal.SIGTERM, interrupt)

    def restore() -> None:
        signal.signal(signal.SIGTERM, previous)

    return restore


def _common_command(spec: ImageSpec) -> tuple[str, ...] | None:
    return tuple(spec.command) if spec.command else None


def _record_image(index_path: Path, manifest_digest: str) -> None:
    """Point the cache entry ``index_path`` at a built image's manifest.

    Two specs with the same inputs (one source and recipe behind two keys) have the
    same image key and so the same entry, and the build pool can finish both at once.
    Each writer therefore writes its own temporary file, named for the process and
    thread, before the atomic rename: a name shared between writers lets the first
    rename take the second writer's file away, and the second rename then fails. The
    entry names a content-addressed manifest, so whichever rename lands last is right.
    """
    index_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = index_path.with_name(
        f".{index_path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    )
    tmp.write_text(json.dumps({"digest": manifest_digest}) + "\n", encoding="utf-8")
    os.replace(tmp, index_path)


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
    arm64: "_Arm64Placement | None" = None,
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
        descriptor = dockerfile_build.read_descriptor(
            source_dir, spec.source, options.platform_dir, options.extension_dir
        )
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
        added = dockerfile_build.stage_added_files(descriptor, build_context, cache)
        generated_dockerfile: Path | None = None
        if added is not None:
            contexts[dockerfile_build.ADDED_FILES_CONTEXT], added_hash = added
            inputs.append(("added-files", added_hash))
            text = dockerfile_build.with_added_files(
                dockerfile_path.read_text(encoding="utf-8")
            )
            # BuildKit reads <Dockerfile>.dockerignore beside the Dockerfile it is
            # given, so a Dockerfile-specific ignore file moves with it.
            own_ignore = dockerfile_path.with_name(
                dockerfile_path.name + ".dockerignore"
            )
            ignore = (
                own_ignore.read_text(encoding="utf-8") if own_ignore.is_file() else None
            )
            generated_dockerfile = (
                cache
                / "dockerfiles"
                / key_of("dockerfile", text, ignore)
                / "Dockerfile"
            )
            generated_dockerfile.parent.mkdir(parents=True, exist_ok=True)
            generated_dockerfile.write_text(text, encoding="utf-8")
            if ignore is not None:
                generated_dockerfile.with_name("Dockerfile.dockerignore").write_text(
                    ignore, encoding="utf-8"
                )
            dockerfile_path = generated_dockerfile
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
        if spec.add_files:
            with locks(f"added:{spec.key}"):
                contexts["added"], added_hash = python_build.stage_added_files(
                    spec.add_files, image_roots(options, source_dir), cache, spec.key
                )
            inputs.append(("added", added_hash))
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
        if spec.recipe == "python-terraform":
            # The bundled Terraform and providers, pinned by the checkout's lock;
            # the context's content hash keys the image, so no other recipe's key
            # moves and a changed pin rebuilds only this image.
            contexts[recipes.TERRAFORM_CONTEXT], terraform_hash = (
                terraform_tools.stage_terraform_context(
                    source_dir
                    if options.platform_dir is None
                    else Path(options.platform_dir).resolve(),
                    cache,
                    options.settings.terraform_releases_url,
                    options.fetch,
                )
            )
            inputs.append(("terraform", terraform_hash))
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
            added="added" in contexts,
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
        remote_result: remote.RemoteBuildResult | None = None
        began = time.monotonic()
        if descriptor is not None:
            assert build_context is not None
            assert arm64 is not None
            mode = arm64(spec.key, descriptor.qemu_safe)
            options.verify_hub_revisions(descriptor)
            context = build_context
            options.log(f"  build {spec.key} ({spec.recipe}, arm64 steps {mode})")
            if mode == "remote":
                remote_result = _build_remotely(
                    spec,
                    descriptor,
                    build_context,
                    contexts,
                    build_args,
                    labels,
                    images,
                    output,
                    options,
                    generated_dockerfile,
                )
            else:
                runner.run(
                    buildx_command(
                        options.builder,
                        build_context,
                        output,
                        build_args,
                        contexts,
                        options.no_cache,
                        dockerfile=dockerfile_path,
                        labels=labels,
                    ),
                    f"building image {spec.key} (docker buildx build)",
                    timeout=descriptor.timeout_minutes * 60,
                )
            where = (
                f"CodeBuild build {remote_result.build_id}" if remote_result else mode
            )
            options.log(
                f"  built {spec.key} in {time.monotonic() - began:.0f} s "
                f"(arm64 steps {where})"
            )
        else:
            context = fresh_dir(scratch / spec.key.replace("/", "__"))
            (context / "Dockerfile").write_text(text, encoding="utf-8")
            options.log(f"  build {spec.key} ({spec.recipe})")
            runner.run(
                buildx_command(
                    options.builder,
                    context,
                    output,
                    build_args,
                    contexts,
                    options.no_cache,
                ),
                f"building image {spec.key} (docker buildx build)",
                timeout=3600,
            )
        manifest = store.import_oci_tar(output)
        if remote_result is not None:
            remote.verify_import(manifest.digest, remote_result)
            used = remote_result.buildkit_version.lstrip("v")
            if used and used != "unknown" and used != buildkit_version:
                options.log(
                    f"  note: {spec.key} was built remotely with BuildKit {used}, and "
                    f"its cache key names this host's builder's BuildKit "
                    f"{buildkit_version}; remove the {options.builder} builder to "
                    "recreate it from the pinned BuildKit image"
                )
        if descriptor is not None:
            missing = dockerfile_build.missing_required_files(
                descriptor, [store.blob_path(layer) for layer, _ in manifest.layers]
            )
            if missing:
                output.unlink()
                raise BuildError(
                    f"{spec.key}: the built image lacks {', '.join(missing)}, which "
                    f"{descriptor.source}/image.json lists in requiredFiles; the image "
                    "is not recorded"
                )
        output.unlink()
        if descriptor is None:
            shutil.rmtree(context)
        manifest_digest = manifest.digest
        _record_image(index_path, manifest_digest)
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


def _build_remotely(
    spec: ImageSpec,
    descriptor: dockerfile_build.Descriptor,
    build_context: Path,
    contexts: dict[str, Path],
    build_args: dict[str, str],
    labels: dict[str, str],
    images: dict[str, ImageRef],
    output: Path,
    options: BuildOptions,
    generated_dockerfile: Path | None = None,
) -> remote.RemoteBuildResult:
    """Build one dockerfile-recipe image with ``options.remote_builder``.

    The command is :func:`buildx_command`'s, the one a local build runs, with only
    its paths moved to where the remote build unpacks its input, so the remote
    BuildKit is asked for exactly what a native local build would be.
    """
    command = buildx_command(
        remote.REMOTE_BUILDER,
        remote.REMOTE_CONTEXT,
        remote.REMOTE_OUTPUT,
        build_args,
        {name: remote.remote_context(name) for name in contexts},
        options.no_cache,
        dockerfile=(
            remote.REMOTE_DOCKERFILE
            if generated_dockerfile is not None
            else remote.REMOTE_CONTEXT / descriptor.dockerfile
        ),
        labels=labels,
    )
    request = remote.RemoteBuildRequest(
        key=spec.key,
        context=build_context,
        contexts=dict(contexts),
        command=tuple(command),
        buildkit_image=images["buildkit"].pinned,
        timeout_minutes=descriptor.timeout_minutes,
        dockerfile=generated_dockerfile,
    )
    assert options.remote_builder is not None
    return options.remote_builder.build(
        request, output, options.progress or options.log
    )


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
