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

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

REQUIREMENTS_FILE = "requirements.txt"
#: Names the accelerator checkout in a requirements line, wherever it is.
PLATFORM_CHECKOUT_VARIABLE = "IDP_PLATFORM_CHECKOUT"
PLATFORM_CHECKOUT_PLACEHOLDER = "${" + PLATFORM_CHECKOUT_VARIABLE + "}"
_PLACEHOLDER_LINE = re.compile(
    r"^" + re.escape(PLATFORM_CHECKOUT_PLACEHOLDER) + r"/lib/(?P<leaf>[^/\[\s]+)/?"
    r"(?:\[(?P<extras>[^\]]*)\])?$"
)

_EXTRAS = re.compile(r"^(?P<path>[^\[\s]+?)/?(?:\[(?P<extras>[^\]]*)\])?$")


class RequirementsError(ValueError):
    """A requirements file says something the build will not act on."""


@dataclass(frozen=True)
class FirstParty:
    """One first-party package an image installs: its ``lib/`` directory and extras."""

    directory: str  # repo-relative, for example "lib/idp_common_pkg"
    distribution: str  # the [project].name of its pyproject.toml
    extras: tuple[str, ...]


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


def read_requirements(
    source_dir: Path, function_dir: str, platform_dir: Path | None = None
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
        if line.startswith("${") and not placeholder:
            raise RequirementsError(
                f"{where}:{number}: {line!r} is not a first-party path the build "
                f"reads; the one variable form is "
                f"{PLATFORM_CHECKOUT_PLACEHOLDER}/lib/<package>[extras]"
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
