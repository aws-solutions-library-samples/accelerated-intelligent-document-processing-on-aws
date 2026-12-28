# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Running the build's external tools (``uv``, ``docker``, the Python compiler).

Every command goes through :class:`Runner`, so a test can put a stand-in ``docker``
or ``uv`` on ``PATH`` and read back exactly what was run, and a failure always
names the command and the end of its output.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import subprocess
import threading
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping, Sequence


class BuildError(RuntimeError):
    """A build step failed; the message names the step and the remedy."""


#: Environment every build tool runs with. ``SOURCE_DATE_EPOCH`` fixes the file times
#: a wheel build records; ``UV_NO_INSTALLER_METADATA`` stops uv writing
#: ``direct_url.json`` (which holds the wheel's absolute path) and ``INSTALLER``.
#: ``PYTHONHASHSEED`` fixes the order ``marshal`` writes a set or frozenset constant
#: in: a ``x in {"a", "b"}`` compiles to a frozenset, whose iteration order follows
#: the per-process string hash, so without it the same source gives a different
#: ``.pyc`` on every compile (measured: one such file in ``idp_common`` differed
#: between two otherwise identical builds).
BUILD_ENVIRONMENT = {
    "SOURCE_DATE_EPOCH": "0",
    "PYTHONHASHSEED": "0",
    "UV_NO_INSTALLER_METADATA": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
}


#: Ambient uv variables kept: where uv caches wheels and installs Pythons, which
#: change no output.
KEPT_TOOL_VARIABLES = frozenset(
    {"UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR", "UV_PYTHON_INSTALL_MIRROR", "UV_TOOL_DIR"}
)

_USERINFO = re.compile(r"(?P<scheme>[a-z][a-z0-9+.-]*://)[^/@\s]+@", re.IGNORECASE)


def redact(text: str) -> str:
    """``text`` with the ``user:password@`` of every URL replaced by ``***@``."""
    return _USERINFO.sub(r"\g<scheme>***@", text)


@dataclass
class Runner:
    """Runs a command with the build environment and records it in ``log``."""

    environment: Mapping[str, str] = field(default_factory=dict)
    log_path: Path | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def env(self) -> dict[str, str]:
        """This process's environment without ambient uv and pip settings, plus ours.

        A ``UV_PRERELEASE`` or ``PIP_INDEX_URL`` left in the caller's environment would
        change a resolution without changing its cache key, so every ``UV_*`` and
        ``PIP_*`` variable is dropped (except where uv keeps its caches and Pythons)
        and only the values the build settled on (``environment``) are passed.
        """
        merged = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("UV_", "PIP_")) or k in KEPT_TOOL_VARIABLES
        }
        merged.update(self.environment)
        merged.update(BUILD_ENVIRONMENT)
        return merged

    def run(
        self,
        command: Sequence[str],
        what: str,
        cwd: Path | None = None,
        timeout: float | None = 3600,
        check: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        try:
            result = subprocess.run(
                list(command),
                cwd=str(cwd) if cwd else None,
                env=self.env(),
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except FileNotFoundError:
            raise BuildError(f"{what}: {command[0]} is not on PATH") from None
        except subprocess.TimeoutExpired:
            raise BuildError(f"{what}: timed out after {timeout:.0f} s") from None
        if self.log_path:
            with self._lock, open(self.log_path, "a", encoding="utf-8") as log:
                log.write(
                    redact(f"$ {' '.join(command)}\n{result.stdout}{result.stderr}\n")
                )
        if check and result.returncode != 0:
            tail = redact((result.stderr or result.stdout).strip())[-2000:]
            raise BuildError(f"{what} failed (exit {result.returncode}): {tail}")
        return result


# --------------------------------------------------------------------------- #
# Content hashes
# --------------------------------------------------------------------------- #


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def tree_hash(root: Path, files: Iterable[str] | None = None) -> str:
    """A hash of a tree's names, contents and executable bits, not of its times.

    ``files`` limits it to those relative paths (default: every file under root).
    """
    root = Path(root)
    names = (
        sorted(files)
        if files is not None
        else sorted(
            p.relative_to(root).as_posix() for p in root.rglob("*") if not p.is_dir()
        )
    )
    digest = hashlib.sha256()
    for name in names:
        path = root / name
        mode = path.stat().st_mode
        digest.update(name.encode() + b"\0")
        digest.update(b"x" if mode & 0o111 else b"-")
        digest.update(sha256_file(path).encode() + b"\n")
    return digest.hexdigest()


def wheel_content_hash(wheel: Path) -> str:
    """A hash of the files inside a wheel, ignoring the archive's own metadata."""
    digest = hashlib.sha256()
    with zipfile.ZipFile(wheel) as archive:
        for info in sorted(archive.infolist(), key=lambda i: i.filename):
            if info.is_dir():
                continue
            digest.update(info.filename.encode() + b"\0")
            digest.update(hashlib.sha256(archive.read(info)).hexdigest().encode())
    return digest.hexdigest()


def key_of(*parts: object) -> str:
    """A cache key: the sha256 of the parts' ``repr``, in order."""
    return hashlib.sha256(repr(parts).encode()).hexdigest()


# --------------------------------------------------------------------------- #
# Trees
# --------------------------------------------------------------------------- #


def normalize_modes(root: Path) -> None:
    """Directories 0755; files 0755 when any execute bit is set, else 0644.

    The modes are recorded in the image layer, and a host's umask would otherwise
    make the same tree a different layer on a different machine.
    """
    for base, dirs, files in os.walk(root):
        os.chmod(base, 0o755)
        for name in files:
            path = os.path.join(base, name)
            if os.path.islink(path):
                continue
            mode = os.stat(path).st_mode
            os.chmod(path, 0o755 if mode & 0o111 else 0o644)
        for name in dirs:
            os.chmod(os.path.join(base, name), 0o755)


def fresh_dir(path: Path) -> Path:
    if path.exists():
        remove_tree(path)
    path.mkdir(parents=True)
    return path


def remove_tree(path: Path) -> None:
    def _writable(func, failed, _exc):  # pragma: no cover - permissions edge
        os.chmod(failed, stat.S_IWUSR | stat.S_IRUSR | stat.S_IXUSR)
        func(failed)

    shutil.rmtree(path, onexc=_writable)


def publish_dir(staging: Path, final: Path) -> None:
    """Move a finished tree into place, replacing an older one atomically enough."""
    if final.exists():
        remove_tree(final)
    final.parent.mkdir(parents=True, exist_ok=True)
    os.replace(staging, final)


_KEY_LOCKS_GUARD = threading.Lock()
_KEY_LOCKS: dict[str, threading.Lock] = {}


def key_lock(key: str) -> threading.Lock:
    """One lock per cache key, so two threads never build the same entry at once.

    Two different requirement sets can resolve to the same lock, and so to the same
    install directory; without this they would share one staging directory.
    """
    with _KEY_LOCKS_GUARD:
        return _KEY_LOCKS.setdefault(key, threading.Lock())
