# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The Python half of an image: wheels, locks, installs and bytecode, on the host.

Nothing here runs arm64 code. Dependencies are resolved and installed for
``linux/aarch64`` by uv's cross-platform options, wheels only, and bytecode is
compiled by a host CPython 3.12, whose ``.pyc`` format is the same on every
platform. The three steps each have a cache under ``<work>/cache/`` keyed only on
inputs that can change their output, so a second publish (or a second Region) with
nothing changed runs none of them.

Why the bytecode step is not optional
    ``compileall --invalidation-mode unchecked-hash -s <dir> -p /var/task`` makes
    the ``.pyc`` files independent of the directory they were compiled in (so two
    builds give the same layer) and lets Python load them without checking the
    source (so a cold start does not recompile every module, which a read-only
    ``/var/task`` would otherwise force on every start). The second reason is the
    larger: measured on an API resolver, 795 ms median cold start with this
    bytecode against 1,874 ms without. uv's own ``--compile-bytecode`` is not used,
    because its ``.pyc`` files embed the install path.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .requirements import FirstParty, RequirementSet
from .roots import Roots
from .roots import resolve as resolve_rooted
from .settings import MirrorSettings
from .tools import (
    BuildError,
    Runner,
    fresh_dir,
    key_lock,
    key_of,
    normalize_modes,
    publish_dir,
    sha256_file,
    tree_hash,
    wheel_content_hash,
)

#: The Lambda runtime the images target. ``manylinux_2_34`` is the glibc of the
#: Lambda python3.12 base (2.34), so a wheel needing more is refused at resolution
#: rather than failing at the first invocation.
PYTHON_VERSION = "3.12"
PYTHON_PLATFORM = "aarch64-manylinux_2_34"
TASK_ROOT = "/var/task"

#: Bumped when anything in this module changes what an install or a compile writes.
INSTALL_RECIPE_VERSION = 3
#: The pinned build backend of every first-party wheel, relative to the checkout.
BUILD_CONSTRAINTS = Path("images") / "build-constraints.txt"
#: How many processes compile one tree. A constant, so every host splits the same way.
BYTECODE_SHARES = 4

#: Names never copied from a function's source directory into its code layer. The
#: tree is otherwise what git tracks (or would track) there, so an ignored file such
#: as ``__pycache__`` or a local ``.env`` cannot reach an image.
CODE_EXCLUDED_DIRS = frozenset(
    {"tests", "test", "manual_tests", "__pycache__", ".pytest_cache"}
)
CODE_EXCLUDED_FILES = re.compile(
    r"^(requirements[^/]*\.txt|conftest\.py|test_[^/]*\.py|[^/]*_test\.py|Makefile"
    r"|[^/]*\.pyc)$"
)


@dataclass(frozen=True)
class Lock:
    """A resolved requirement set: the pinned third-party lines and the first party."""

    path: Path  # the normalized lock: pins with hashes, first-party as comments
    sha256: str
    first_party: tuple[FirstParty, ...]


@dataclass(frozen=True)
class Compiler:
    """The CPython 3.12 interpreter that writes the bytecode, and its exact version."""

    executable: str
    version: str


def find_compiler(runner: Runner) -> Compiler:
    """This interpreter if it is 3.12, else uv's 3.12; refuse anything else.

    A ``.pyc`` file is only loaded by the minor version that wrote it, so compiling
    with 3.13 would silently produce bytecode the runtime ignores.
    """
    if sys.version_info[:2] == (3, 12):
        executable = sys.executable
    else:
        found = runner.run(
            ["uv", "python", "find", "--no-project", PYTHON_VERSION],
            "finding a Python 3.12 interpreter",
            check=False,
        )
        executable = found.stdout.strip()
        if found.returncode != 0 or not executable:
            raise BuildError(
                "the image build compiles bytecode with CPython 3.12 (the Lambda "
                f"runtime's version), and none was found; run `uv python install "
                f"{PYTHON_VERSION}`"
            )
    probe = runner.run(
        [executable, "-c", "import sys; print(sys.version.split()[0])"],
        "reading the bytecode interpreter's version",
    )
    version = probe.stdout.strip()
    if not version.startswith(PYTHON_VERSION + "."):
        raise BuildError(f"{executable} is Python {version}, not {PYTHON_VERSION}")
    return Compiler(executable, version)


# --------------------------------------------------------------------------- #
# First-party wheels
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Wheel:
    package: FirstParty
    path: Path
    content_sha256: str
    version: str


def build_wheel(
    source_dir: Path,
    directory: str,
    out: Path,
    runner: Runner,
    root: Path | None = None,
) -> tuple[Path, str]:
    """``uv build --wheel`` of one ``lib/`` package from the checkout; ``(wheel, hash)``.

    Cached on the package's source files (what git tracks there, or would track), so
    an unchanged package is not rebuilt. The hash returned is of the files inside
    the wheel, not of the archive, which is what every later cache key uses.
    """
    # An out-of-tree extension's own package is where it is; the build backend is
    # always the checkout's pinned one.
    own_location = root is not None
    root = Path(root) if root is not None else Path(source_dir) / directory
    constraints = Path(source_dir) / BUILD_CONSTRAINTS
    if not constraints.is_file():
        raise BuildError(
            f"{constraints} does not exist; it pins the wheel build backend"
        )
    key = key_of("wheel", tree_hash(root, source_files(root)), sha256_file(constraints))
    with key_lock(f"wheel:{key}"):
        cached = sorted((out / key).glob("*.whl")) if (out / key).is_dir() else []
        if len(cached) == 1:
            return cached[0], wheel_content_hash(cached[0])
        staging = fresh_dir(out / f".{key}")
        # Built from a copy of the package's files, never in place: setuptools writes
        # build/ and *.egg-info into the source tree, and a stale build/lib carries a
        # deleted module into the next wheel.
        copy = staging / "source"
        resolved_root = root.resolve()
        for name in source_files(root):
            # An extension's package: a link out of it would copy a file of
            # the publishing host into the wheel's source.
            if own_location and not (root / name).resolve().is_relative_to(
                resolved_root
            ):
                raise BuildError(f"{directory}/{name} is a link out of the package")
            target = copy / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / name, target)
        runner.run(
            [
                "uv",
                "build",
                "--wheel",
                "--no-config",
                "--out-dir",
                str(staging / "dist"),
                "--build-constraints",
                str(constraints),
                "--require-hashes",
                str(copy),
            ],
            f"building the {directory} wheel",
        )
        wheels = sorted((staging / "dist").glob("*.whl"))
        if len(wheels) != 1:
            raise BuildError(
                f"building {directory} produced {len(wheels)} wheels, not 1"
            )
        final_dir = fresh_dir(out / key)
        final = final_dir / wheels[0].name
        os.replace(wheels[0], final)
        shutil.rmtree(staging)
        return final, wheel_content_hash(final)


def _wheel_version(wheel: Path) -> str:
    parts = wheel.name.split("-")
    return parts[1] if len(parts) > 2 else "0"


# --------------------------------------------------------------------------- #
# Locks
# --------------------------------------------------------------------------- #


def _blocks(text: str) -> list[list[str]]:
    """Split ``uv pip compile`` output into one block per requirement."""
    blocks: list[list[str]] = []
    continuing = False
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continuing = False
            continue
        if continuing and blocks:
            blocks[-1].append(line)
        else:
            blocks.append([line])
        continuing = line.rstrip().endswith("\\")
    return blocks


def normalize_name(name: str) -> str:
    """A distribution name as PEP 503 compares it."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _refuse_first_party_pins(lock_text: str, first_party_names: set[str]) -> None:
    """Fail when the resolver pinned a first-party name from an index.

    A first-party package is installed only from a wheel built from the checkout.
    When it is resolved from an index instead (a ``lib/`` package whose own
    requirements name another by bare name, or a bare name in a requirements file),
    what is pinned is whatever an index serves under that name, which on public PyPI
    belongs to an unrelated party (docs/dependency-confusion.md).
    """
    pinned = []
    for block in _blocks(lock_text):
        line = block[0].strip()
        if "@ file:" in line:
            continue
        name = re.split(r"[\[<>=!~; @]", line, maxsplit=1)[0]
        if normalize_name(name) in first_party_names:
            pinned.append(line.split(" ", 1)[0].rstrip("\\"))
    if pinned:
        raise BuildError(
            "these first-party packages were resolved from the package index rather "
            f"than built from the checkout: {pinned}. Name each one in the "
            "requirements file by its path (../../lib/<package>[extras]), so it is "
            "built from lib/ (see docs/dependency-confusion.md)"
        )


def compile_lock(
    requirements: RequirementSet,
    wheels: dict[str, Wheel],
    settings: MirrorSettings,
    cache: Path,
    runner: Runner,
    first_party_names: set[str] | None = None,
) -> Lock:
    """Resolve one requirement set for the target platform, with hashes.

    The first-party packages enter the resolution as ``name[extras] @ file://wheel``
    and leave the lock as comments naming their content hash: the wheel's path is a
    property of this build directory and its archive bytes of the build tool, and
    neither should reach an image or a cache key. Installing them is a separate,
    shared step (:func:`install_first_party`).
    """
    first = tuple(requirements.first_party)
    first_party_names = {normalize_name(n) for n in (first_party_names or set())}
    first_party_names |= {normalize_name(p.distribution) for p in first}
    lines = list(requirements.third_party)
    for package in first:
        wheel = wheels[package.directory]
        extras = f"[{','.join(package.extras)}]" if package.extras else ""
        lines.append(f"{package.distribution}{extras} @ {wheel.path.as_uri()}")
    key = key_of(
        "lock",
        INSTALL_RECIPE_VERSION,
        sorted(requirements.third_party),
        [(p.distribution, p.extras, wheels[p.directory].content_sha256) for p in first],
        PYTHON_VERSION,
        PYTHON_PLATFORM,
        settings.index_identity(),
    )
    with key_lock(key):
        final = cache / "locks" / f"{key}.txt"
        if not final.is_file():
            work = fresh_dir(cache / "locks" / f".{key}")
            source = work / "requirements.in"
            source.write_text("\n".join(lines) + "\n", encoding="utf-8")
            raw = work / "requirements.lock"
            runner.run(
                [
                    "uv",
                    "pip",
                    "compile",
                    str(source),
                    "-o",
                    str(raw),
                    "--no-config",
                    "--python-platform",
                    PYTHON_PLATFORM,
                    "--python-version",
                    PYTHON_VERSION,
                    "--only-binary",
                    ":all:",
                    "--generate-hashes",
                    "--no-header",
                    "--no-annotate",
                    "--quiet",
                    *settings.uv_index_args(),
                ],
                "resolving dependencies for linux/aarch64 (uv pip compile)",
            )
            _refuse_first_party_pins(raw.read_text(encoding="utf-8"), first_party_names)
            kept = [
                b
                for b in _blocks(raw.read_text(encoding="utf-8"))
                if "@ file:" not in b[0]
            ]
            header = [
                f"# first-party: {p.distribution}=={wheels[p.directory].version}"
                f"{'[' + ','.join(p.extras) + ']' if p.extras else ''} "
                f"content-sha256={wheels[p.directory].content_sha256}"
                for p in first
            ]
            body = "\n".join(header + ["\n".join(b) for b in kept]) + "\n"
            (work / "lock.txt").write_text(body, encoding="utf-8")
            os.replace(work / "lock.txt", final)
            shutil.rmtree(work)
        return Lock(final, sha256_file(final), first)


# --------------------------------------------------------------------------- #
# Installs and bytecode
# --------------------------------------------------------------------------- #


def compile_bytecode(
    directory: Path, compiler: Compiler, runner: Runner, jobs: int
) -> None:
    """Write an unchecked-hash ``.pyc`` for every ``.py``, as if compiled in /var/task.

    The files are split into :data:`BYTECODE_SHARES` fixed shares, each compiled in
    order by its own process (``_pyc_compile.py`` says why ``compileall -j`` is not
    reproducible). ``jobs`` is not used for the split: the share count must not
    depend on the host.

    A file that does not compile fails the build, naming it: it would fail at import
    in the function too, and without the refusal it would be the one module whose
    cold start pays for compilation.
    """
    del jobs
    script = str(Path(__file__).with_name("_pyc_compile.py"))
    env = runner.env()
    processes = [
        subprocess.Popen(
            [
                compiler.executable,
                script,
                str(directory),
                str(share),
                str(BYTECODE_SHARES),
                TASK_ROOT,
            ],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        for share in range(BYTECODE_SHARES)
    ]
    failures = []
    for process in processes:
        output, _ = process.communicate()
        if process.returncode != 0:
            failures.append(output.strip())
    if failures:
        raise BuildError(
            f"compiling bytecode in {directory} failed; these files do not compile "
            f"under Python {compiler.version}: {' '.join(failures)[-2000:]}"
        )


def _install(
    cache: Path,
    key: str,
    what: str,
    command_tail: list[str],
    settings: MirrorSettings,
    compiler: Compiler,
    runner: Runner,
    jobs: int,
) -> Path:
    with key_lock(key):
        final = cache / "installs" / key
        if final.is_dir():
            return final
        staging = fresh_dir(cache / "installs" / f".{key}")
        target = staging / "tree"
        runner.run(
            [
                "uv",
                "pip",
                "install",
                "--target",
                str(target),
                "--no-config",
                "--python-platform",
                PYTHON_PLATFORM,
                "--python-version",
                PYTHON_VERSION,
                "--only-binary",
                ":all:",
                "--no-deps",
                "--link-mode",
                "copy",
                "--quiet",
                *settings.uv_index_args(),
                *command_tail,
            ],
            what,
        )
        target.mkdir(exist_ok=True)
        (target / ".lock").unlink(missing_ok=True)  # uv's own lock file
        rewrite_shebangs(target)
        for pycache in list(target.rglob("__pycache__")):
            shutil.rmtree(pycache)
        compile_bytecode(target, compiler, runner, jobs)
        normalize_modes(target)
        publish_dir(target, final)
        shutil.rmtree(staging)
        return final


#: The interpreter of the Lambda python3.12 base image (a regular file there, which
#: ``python3`` and ``python`` in the same directory link to).
RUNTIME_INTERPRETER = "/var/lang/bin/python3.12"

#: The launcher uv (like pip) writes in place of ``#!<interpreter>`` when that path is
#: longer than the kernel reads from a shebang line (127 bytes on Linux): ``/bin/sh``
#: runs the script, and the second line, which is also a Python string literal, execs
#: the interpreter on it. A CI checkout path is long enough to get this form.
_SH_LAUNCHER = re.compile(
    rb"\A#![ \t]*/bin/sh[ \t]*\r?\n'''exec' [^\n]*\r?\n' '''[ \t]*(\r?\n)"
)
#: What is still there after a rewrite if a launcher took a shape not matched above.
_LAUNCHER_MARKER = b"'''exec'"


def rewrite_shebangs(target: Path) -> int:
    """Point every console script ``uv`` wrote at the runtime's interpreter.

    ``uv pip install --target`` writes ``bin/`` scripts that name the interpreter that
    ran the install, which is a path on the publishing host: as the first line
    (``#!<interpreter>``) when it is short, or in the ``/bin/sh`` launcher of
    :data:`_SH_LAUNCHER` when it is not. Left alone, either puts that path into a
    published image, and into the bytecode of a ``bin/*.py`` script, and makes the
    image's digest depend on where the checkout lives. Both become
    ``#!``:data:`RUNTIME_INTERPRETER`. A ``bin/`` file that still holds a launcher
    after that fails the build, naming it.

    Each distribution's ``RECORD`` lists its scripts with the hash and size uv wrote,
    which are a function of that host path too, so the row of every rewritten script
    is brought up to date (:func:`_update_records`). Returns how many scripts were
    rewritten.
    """
    rewritten: dict[Path, bytes] = {}
    bin_dir = target / "bin"
    if not bin_dir.is_dir():
        return 0
    shebang = f"#!{RUNTIME_INTERPRETER}".encode()
    for script in sorted(
        p for p in bin_dir.iterdir() if p.is_file() and not p.is_symlink()
    ):
        data = script.read_bytes()
        if not data.startswith(b"#!"):
            continue
        launcher = _SH_LAUNCHER.match(data)
        if launcher:
            data = shebang + launcher.group(1) + data[launcher.end() :]
        else:
            first, sep, rest = data.partition(b"\n")
            if b"python" not in first:
                if _LAUNCHER_MARKER in data[:4096]:
                    raise BuildError(
                        f"{script.relative_to(target)} starts with a launcher this "
                        "build does not recognise, so the interpreter it names (a "
                        "path on this host) cannot be replaced with "
                        f"{RUNTIME_INTERPRETER}"
                    )
                continue
            data = shebang + sep + rest
        script.write_bytes(data)
        rewritten[script] = data
    _update_records(target, rewritten)
    return len(rewritten)


def record_hash(data: bytes) -> str:
    """A file's hash as a wheel's ``RECORD`` writes it (PEP 376, PEP 427)."""
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
    return "sha256=" + digest.decode("ascii")


def _update_records(target: Path, rewritten: dict[Path, bytes]) -> None:
    """Set the hash and size of each rewritten file in the ``RECORD`` that lists it.

    Rows are matched on the path they resolve to (a ``RECORD`` path is relative to the
    install root, the directory holding ``*.dist-info``), and every other row is kept
    byte for byte.
    """
    if not rewritten:
        return
    by_path = {os.path.normpath(p): data for p, data in rewritten.items()}
    for record in sorted(target.glob("*.dist-info/RECORD")):
        lines = record.read_bytes().decode("utf-8").split("\n")
        changed = False
        for index, line in enumerate(lines):
            body = line.rstrip("\r")
            row = next(csv.reader([body]), [])
            if len(row) != 3:
                continue
            data = by_path.get(os.path.normpath(target / row[0]))
            if data is None:
                continue
            out = io.StringIO()
            csv.writer(out, lineterminator="").writerow(
                [row[0], record_hash(data), str(len(data))]
            )
            lines[index] = out.getvalue() + line[len(body) :]
            changed = True
        if changed:
            record.write_bytes("\n".join(lines).encode("utf-8"))


def lock_pins(lock: Lock | None) -> list[str]:
    """The ``name==version`` pins of a lock, in its order."""
    if lock is None:
        return []
    return [
        line.split(" ", 1)[0].rstrip("\\").strip()
        for line in lock.path.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith((" ", "#"))
    ]


def install_dependencies(
    lock: Lock,
    settings: MirrorSettings,
    compiler: Compiler,
    cache: Path,
    runner: Runner,
    jobs: int,
) -> Path:
    """The third-party layer of one lock, installed with ``--require-hashes``."""
    key = key_of("deps", INSTALL_RECIPE_VERSION, lock.sha256, compiler.version)
    return _install(
        cache,
        key,
        "installing dependencies for linux/aarch64 (uv pip install)",
        ["--require-hashes", "-r", str(lock.path)],
        settings,
        compiler,
        runner,
        jobs,
    )


def install_first_party(
    wheel: Wheel,
    settings: MirrorSettings,
    compiler: Compiler,
    cache: Path,
    runner: Runner,
    jobs: int,
) -> Path:
    """One first-party package's own layer, installed ``--no-deps``.

    It depends only on the wheel's content, not on the extras an image asked for, so
    it is byte-identical in every image that uses the package and is stored once.
    """
    key = key_of(
        "first-party", INSTALL_RECIPE_VERSION, wheel.content_sha256, compiler.version
    )
    return _install(
        cache,
        key,
        f"installing {wheel.package.distribution}",
        [str(wheel.path)],
        settings,
        compiler,
        runner,
        jobs,
    )


# --------------------------------------------------------------------------- #
# Function code
# --------------------------------------------------------------------------- #


def source_files(root: Path) -> list[str]:
    """Files under ``root`` that git tracks or would track (untracked, not ignored).

    Outside a git checkout (a source archive), or in a tree that an enclosing
    repository ignores (git then answers with nothing), every file under ``root``.
    """
    try:
        listed = subprocess.run(
            [
                "git",
                "ls-files",
                "--cached",
                "--others",
                "--exclude-standard",
                "-z",
                "--",
                ".",
            ],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split("\0")
        found = sorted({n for n in listed if n and (root / n).is_file()})
        if found or not ignored_by_git(root):
            return found
    except (OSError, subprocess.CalledProcessError):
        pass
    return sorted(
        p.relative_to(root).as_posix()
        for p in root.rglob("*")
        if p.is_file() and not _build_output(p.relative_to(root).parts[:-1])
    )


#: Directories never read outside git: build output and environments, which a
#: checkout's ignore rules would otherwise have kept out.
_NOT_SOURCE_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "build",
        "dist",
        "node_modules",
        "__pycache__",
        ".aws-sam",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
    }
)


def _build_output(parts: tuple[str, ...]) -> bool:
    return any(p in _NOT_SOURCE_DIRS or p.endswith(".egg-info") for p in parts)


def ignored_by_git(path: Path) -> bool:
    """Whether an enclosing repository ignores ``path``, so git knows nothing in it."""
    try:
        result = subprocess.run(
            ["git", "check-ignore", "-q", "."], cwd=path, capture_output=True
        )
    except OSError:
        return False
    return result.returncode == 0


def code_files(source_dir: Path, function_dir: str) -> list[str]:
    """The files of a function's code layer, relative to its directory.

    What git tracks there, or would track (untracked and not ignored), minus the
    build and test files in :data:`CODE_EXCLUDED_FILES` and :data:`CODE_EXCLUDED_DIRS`.
    Outside a git checkout every file is a candidate.
    """
    root = Path(source_dir) / function_dir
    if not root.is_dir():
        raise BuildError(f"the image source {function_dir} is not a directory")
    candidates = source_files(root)
    kept = []
    for name in candidates:
        parts = name.split("/")
        if any(part in CODE_EXCLUDED_DIRS for part in parts[:-1]):
            continue
        if CODE_EXCLUDED_FILES.match(parts[-1]):
            continue
        kept.append(name)
    return sorted(set(kept))


def stage_code(
    source_dir: Path,
    function_dir: str,
    cache: Path,
    compiler: Compiler | None,
    runner: Runner,
    jobs: int,
) -> tuple[Path, str]:
    """Copy a function's code layer into the cache and compile it; ``(dir, hash)``."""
    files = code_files(source_dir, function_dir)
    if not files:
        raise BuildError(
            f"the image source {function_dir} has no files to ship; if it holds files, "
            "git reports them as ignored, and an ignored file is never put in an image"
        )
    root = Path(source_dir) / function_dir
    content = tree_hash(root, files)
    key = key_of(
        "code", INSTALL_RECIPE_VERSION, content, compiler.version if compiler else None
    )
    with key_lock(key):
        final = cache / "code" / key
        if final.is_dir():
            return final, content
        staging = fresh_dir(cache / "code" / f".{key}")
        tree = staging / "tree"
        tree.mkdir()
        for name in files:
            target = tree / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / name, target)
            shutil.copymode(root / name, target)
        if compiler is not None:
            compile_bytecode(tree, compiler, runner, jobs)
        normalize_modes(tree)
        publish_dir(tree, final)
        shutil.rmtree(staging)
        return final, content


def added_files(
    entries: tuple[tuple[str, str], ...], tree: Roots, where: str
) -> list[tuple[str, Path]]:
    """``[(path in the image, file on this host)]`` for ``Metadata.IdpImage.addFiles``.

    A ``context`` naming a file adds that file at ``to``; one naming a directory
    adds what git tracks there (or would track) under ``to``. Each is resolved in
    its root (:func:`resolve_rooted`) and must stay inside it; a link inside a
    directory that leads out of it is refused. Two entries may not put a file at
    the same place.
    """
    found: dict[str, Path] = {}
    for to, context in entries:
        target, root = resolve_rooted(context, tree, where, f"addFiles {to}")
        # A whole root ('.', or a prefix on its own) would put every file of a
        # repository into one layer; name the directory that is meant.
        if target.resolve() == root:
            raise BuildError(
                f"{where}: addFiles {to} names the whole of a root ({context}); "
                "name the directory or file to add"
            )
        if target.is_dir():
            names = source_files(target)
            if not names:
                raise BuildError(
                    f"{where}: addFiles {to} names {context}, which has no files git "
                    "tracks or would track"
                )
            resolved = target.resolve()
            pairs = []
            for name in names:
                if not (target / name).resolve().is_relative_to(resolved):
                    raise BuildError(
                        f"{where}: {context}/{name} is a link out of {context}"
                    )
                pairs.append((f"{to.strip('/')}/{name}", target / name))
        else:
            pairs = [(to.strip("/"), target)]
        for image_path, source in pairs:
            if image_path in found:
                raise BuildError(f"{where}: addFiles puts two files at /{image_path}")
            found[image_path] = source
    for child in found:
        parts = child.split("/")
        for depth in range(1, len(parts)):
            parent = "/".join(parts[:depth])
            if parent in found:
                raise BuildError(
                    f"{where}: addFiles puts /{child} under the file /{parent}"
                )
    return sorted(found.items())


def stage_added_files(
    entries: tuple[tuple[str, str], ...], tree: Roots, cache: Path, where: str
) -> tuple[Path, str]:
    """The added files as a tree under their image paths, in the cache; ``(dir, hash)``.

    The hash is of the image paths, each file's bytes and its executable bit, so
    it is the same wherever the repositories are.
    """
    files = added_files(entries, tree, where)
    content = key_of(
        "added",
        INSTALL_RECIPE_VERSION,
        [
            (name, sha256_file(path), bool(os.stat(path).st_mode & 0o111))
            for name, path in files
        ],
    )
    with key_lock(f"added:{content}"):
        final = cache / "added" / content
        if final.is_dir():
            return final, content
        staging = fresh_dir(cache / "added" / f".{content}")
        tree_dir = staging / "tree"
        tree_dir.mkdir()
        for name, path in files:
            target = tree_dir / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(path.read_bytes())
            target.chmod(0o755 if os.stat(path).st_mode & 0o111 else 0o644)
        normalize_modes(tree_dir)
        publish_dir(tree_dir, final)
        shutil.rmtree(staging)
        return final, content


def lock_summary(lock: Lock) -> dict[str, object]:
    """What ``images.json`` records about an image's dependencies: every pin."""
    return {
        "sha256": lock.sha256,
        "pins": lock_pins(lock),
        "firstParty": [
            f"{p.distribution}[{','.join(p.extras)}]" if p.extras else p.distribution
            for p in lock.first_party
        ],
    }


def dump(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)
