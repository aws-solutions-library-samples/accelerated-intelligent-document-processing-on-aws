# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Read a function's requirements file and separate first-party from third-party.

A first-party requirement is a **path** to a package under ``lib/`` (today's files
spell it ``../../lib/idp_common_pkg[extras]``, at varying depth). It is never
resolved by name, because those names on public PyPI belong to unrelated parties
(``docs/dependency-confusion.md``): the build makes a wheel from the checkout and
names that wheel by ``file://`` URL instead.

A requirements file may also name one as ``${IDP_PLATFORM_CHECKOUT}/lib/<package>``
(:data:`PLATFORM_CHECKOUT_PLACEHOLDER`), which says where it is without saying where
the checkout is. That is the only form an extension project **outside** the
checkout may use (``platform_dir`` given): a relative path there points into the
extension's own repository rather than into the checkout the build reads, so it is
refused instead of being read as the checkout's package of the same name. ``pip``
and ``uv`` expand ``${IDP_PLATFORM_CHECKOUT}`` from the environment, so the same
line installs for a local test with the variable set.

Any other path, an editable install, a ``-r``/``-c`` include or an index option in
the file is refused. Indexes come from the publish settings only, so a requirements
file cannot send one image's resolution somewhere else; and an include would let a
file the inventory does not know about change an image.
"""

from __future__ import annotations

import dataclasses
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .roots import Roots


REQUIREMENTS_FILE = "requirements.txt"
#: Names the accelerator checkout in a requirements line, wherever it is.
PLATFORM_CHECKOUT_VARIABLE = "IDP_PLATFORM_CHECKOUT"
PLATFORM_CHECKOUT_PLACEHOLDER = "${" + PLATFORM_CHECKOUT_VARIABLE + "}"
#: How an out-of-tree project names its own repository (``roots.EXTENSION_PREFIX``,
#: spelled here too: this module is loaded by path, so it imports only the
#: standard library at its top, and the root helpers only where they are used).
EXTENSION_PREFIX = "${IDP_EXTENSION_ROOT}/"
_PLACEHOLDER_LINE = re.compile(
    r"^" + re.escape(PLATFORM_CHECKOUT_PLACEHOLDER) + r"/lib/(?P<leaf>[^/\[\s]+)/?"
    r"(?:\[(?P<extras>[^\]]*)\])?$"
)

_EXTRAS = re.compile(r"^(?P<path>[^\[\s]+?)/?(?:\[(?P<extras>[^\]]*)\])?$")


class RequirementsError(ValueError):
    """A requirements file says something the build will not act on."""


@dataclass(frozen=True)
class FirstParty:
    """One first-party package an image installs: its directory and extras.

    ``directory`` is how the package is named, and is what every cache key and
    record holds: a checkout package is ``lib/<package>``; an out-of-tree
    project's own is ``${IDP_EXTENSION_ROOT}/<path>`` or ``./<path>`` (relative to
    the project directory). ``location`` is where it is on this machine, for the
    wheel build only; it is not compared.
    """

    directory: str  # for example "lib/idp_common_pkg"
    distribution: str  # the [project].name of its pyproject.toml
    extras: tuple[str, ...]
    location: str = field(default="", compare=False, repr=False)


@dataclass(frozen=True)
class RequirementSet:
    """What one requirements file asks for, after separating first-party paths."""

    third_party: tuple[str, ...]
    first_party: tuple[FirstParty, ...]

    @property
    def empty(self) -> bool:
        return not self.third_party and not self.first_party


def _normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def first_party_packages(source_dir: Path) -> dict[str, str]:
    """``{directory name: distribution name}`` for every ``lib/*/pyproject.toml``."""
    found: dict[str, str] = {}
    for pyproject in sorted((Path(source_dir) / "lib").glob("*/pyproject.toml")):
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        name = (data.get("project") or {}).get("name")
        if isinstance(name, str) and name:
            found[pyproject.parent.name] = name
    return found


def extension_distributions(root: Path) -> set[str]:
    """The ``[project].name`` of every package in the extension's repository.

    So that the guard against resolving a first-party name from an index covers a
    package of the repository that no requirements file lists, as it covers every
    package of the checkout. What git tracks (or would track); every
    ``pyproject.toml`` outside git.
    """
    import subprocess

    root = Path(root)
    try:
        listed = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split("\0")
        found = [root / n for n in listed if n.endswith("pyproject.toml")]
    except (OSError, subprocess.CalledProcessError):
        found = [
            p
            for p in root.rglob("pyproject.toml")
            if not {"node_modules", ".venv", ".git"} & set(p.relative_to(root).parts)
        ]
    names: set[str] = set()
    for pyproject in found:
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            continue
        name = (data.get("project") or {}).get("name")
        if isinstance(name, str) and name:
            names.add(name)
    return names


def _project_package(
    where: str,
    line: str,
    function_dir: Path,
    tree: "Roots",
    checkout_packages: dict[str, str],
) -> FirstParty:
    """A package of an out-of-tree extension's own repository, named by its path.

    ``${IDP_EXTENSION_ROOT}/<path>[extras]`` is relative to the extension root;
    ``./<path>`` or ``../<path>`` is relative to the function's directory and must
    stay inside the project directory. Either must be a directory holding a
    ``pyproject.toml``, which the build makes a wheel of, as it does a checkout
    package. Its name is recorded as spelled from its root, so no key or record
    holds where the repository is.
    """
    from .roots import ignored_by_git
    from .roots import resolve as resolve_rooted
    from .tools import BuildError

    match = _EXTRAS.match(line)
    if not match:
        raise RequirementsError(f"{where}: cannot read {line!r}")
    spelled, raw_extras = match.group("path"), match.group("extras")
    project = tree.source.resolve()
    if spelled.startswith(EXTENSION_PREFIX):
        try:
            directory, _root = resolve_rooted(
                spelled, tree, where, "the package", "directory"
            )
        except BuildError as error:
            raise RequirementsError(str(error)) from None
        label = spelled.rstrip("/")
    else:
        directory = (function_dir / spelled).resolve()
        if not directory.is_relative_to(project):
            raise RequirementsError(
                f"{where}: {line!r} leads outside this extension project, which is "
                "outside the accelerator checkout, so it is not a path the build "
                "reads; name a package of the checkout as "
                f"{PLATFORM_CHECKOUT_PLACEHOLDER}/lib/<package>[extras] and one of "
                f"the extension's repository as {EXTENSION_PREFIX}<path>[extras]"
            )
        if not directory.is_dir():
            raise RequirementsError(
                f"{where}: {line!r} is not a directory of the extension project"
            )
        if ignored_by_git(project, directory.relative_to(project)):
            raise RequirementsError(
                f"{where}: {line!r} is a directory git ignores, and nothing git "
                "ignores is put in an image"
            )
        label = "./" + directory.relative_to(project).as_posix()
    pyproject = directory / "pyproject.toml"
    if not pyproject.is_file():
        raise RequirementsError(
            f"{where}: {line!r} names {label}, which holds no pyproject.toml, so "
            "there is no package to build"
        )
    name = (
        tomllib.loads(pyproject.read_text(encoding="utf-8")).get("project") or {}
    ).get("name")
    if not isinstance(name, str) or not name:
        raise RequirementsError(
            f"{where}: {label}/pyproject.toml names no [project].name"
        )
    if _normalize(name) in {_normalize(d) for d in checkout_packages.values()}:
        raise RequirementsError(
            f"{where}: {label} is a package named {name!r}, which is the name of a "
            "package of the accelerator checkout"
        )
    extras = tuple(sorted({e.strip() for e in (raw_extras or "").split(",")} - {""}))
    return FirstParty(label, name, extras, location=str(directory))


def read_requirements(
    source_dir: Path,
    function_dir: str,
    platform_dir: Path | None = None,
    extension_dir: Path | None = None,
) -> RequirementSet:
    """Parse ``<function_dir>/requirements.txt``; an absent file is an empty set.

    ``function_dir`` is relative to ``source_dir`` (or absolute). The first-party
    packages are those of ``platform_dir``, the accelerator checkout, which is
    ``source_dir`` unless the function belongs to an extension project outside the
    checkout. A function directory inside ``platform_dir`` keeps the checkout's
    rules, so its relative first-party paths are read as they always were.
    """
    path = Path(source_dir) / function_dir / REQUIREMENTS_FILE
    if not path.is_file():
        return RequirementSet((), ())
    # A function of an out-of-tree project, as opposed to one whose code is the
    # checkout's (a ${IDP_PLATFORM_CHECKOUT}/ source, which the engine has resolved).
    out_of_tree = platform_dir is not None and not (
        path.parent.resolve().is_relative_to(Path(platform_dir).resolve())
    )
    packages = first_party_packages(
        Path(source_dir) if platform_dir is None else Path(platform_dir)
    )
    third: list[str] = []
    first: dict[str, FirstParty] = {}
    where = f"{function_dir}/{REQUIREMENTS_FILE}"
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = re.sub(r"(^|\s)#.*$", "", raw).strip()
        if not line:
            continue
        if line.startswith("-"):
            raise RequirementsError(
                f"{where}:{number}: {line!r} is an option; an image's requirements "
                "file may list requirements only (indexes come from the publish "
                "settings, and includes are not followed)"
            )
        placeholder = _PLACEHOLDER_LINE.match(line)
        if out_of_tree and (line.startswith(EXTENSION_PREFIX) or line.startswith(".")):
            from .roots import Roots

            package = _project_package(
                f"{where}:{number}",
                line,
                path.parent,
                Roots(
                    Path(source_dir),
                    Path(platform_dir),  # type: ignore[arg-type]
                    None if extension_dir is None else Path(extension_dir),
                ),
                packages,
            )
            previous = first.get(package.directory)
            if previous is not None:
                package = dataclasses.replace(
                    package,
                    extras=tuple(sorted(set(package.extras) | set(previous.extras))),
                )
            first[package.directory] = package
            continue
        if line.startswith("${") and not placeholder:
            raise RequirementsError(
                f"{where}:{number}: {line!r} is not a first-party path the build "
                f"reads; the variable forms are "
                f"{PLATFORM_CHECKOUT_PLACEHOLDER}/lib/<package>[extras] and, outside "
                f"the checkout, {EXTENSION_PREFIX}<path>[extras]"
            )
        if placeholder or line.startswith((".", "/")) or line.startswith("file:"):
            if placeholder:
                leaf = placeholder.group("leaf")
                raw_extras = placeholder.group("extras")
            else:
                if out_of_tree:
                    raise RequirementsError(
                        f"{where}:{number}: {line!r} is a path, and this extension "
                        "project is outside the accelerator checkout, so the path "
                        "points into the project's own tree rather than into the "
                        "checkout the build reads; name a first-party package as "
                        f"{PLATFORM_CHECKOUT_PLACEHOLDER}/lib/<package>[extras]"
                    )
                match = _EXTRAS.match(line)
                if not match:
                    raise RequirementsError(f"{where}:{number}: cannot read {line!r}")
                leaf = PurePosixPath(match.group("path")).name
                raw_extras = match.group("extras")
            if leaf not in packages:
                raise RequirementsError(
                    f"{where}:{number}: {line!r} is a path to something other than a "
                    f"package under lib/ ({', '.join(sorted(packages))})"
                )
            extras = tuple(
                sorted({e.strip() for e in (raw_extras or "").split(",")} - {""})
            )
            previous = first.get(leaf)
            merged = tuple(
                sorted(set(extras) | set(previous.extras if previous else ()))
            )
            first[leaf] = FirstParty(f"lib/{leaf}", packages[leaf], merged)
            continue
        if "@" in line or "://" in line or "file:" in line:
            raise RequirementsError(
                f"{where}:{number}: {line!r} is a direct reference (a URL or a "
                "file); an image's third-party requirements resolve from the "
                "configured index only, and a lib/ package is named by its path"
            )
        name = re.split(r"[\[<>=!~; ]", line, maxsplit=1)[0]
        if _normalize(name) in {_normalize(d) for d in packages.values()}:
            raise RequirementsError(
                f"{where}:{number}: {line!r} names the first-party package {name!r} "
                "by name, which an index would resolve to whatever it serves under "
                "that name; name it by its path (../../lib/<package>[extras])"
            )
        third.append(line)
    return RequirementSet(tuple(third), tuple(first[k] for k in sorted(first)))
