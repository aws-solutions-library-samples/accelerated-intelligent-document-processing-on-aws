# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Read a function's requirements file and separate first-party from third-party.

A first-party requirement is a **path** to a package under ``lib/`` (today's files
spell it ``../../lib/idp_common_pkg[extras]``, at varying depth). It is never
resolved by name, because those names on public PyPI belong to unrelated parties
(``docs/dependency-confusion.md``): the build makes a wheel from the checkout and
names that wheel by ``file://`` URL instead.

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


def read_requirements(source_dir: Path, function_dir: str) -> RequirementSet:
    """Parse ``<function_dir>/requirements.txt``; an absent file is an empty set."""
    path = Path(source_dir) / function_dir / REQUIREMENTS_FILE
    if not path.is_file():
        return RequirementSet((), ())
    packages = first_party_packages(source_dir)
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
        if line.startswith((".", "/")) or line.startswith("file:"):
            match = _EXTRAS.match(line)
            if not match:
                raise RequirementsError(f"{where}:{number}: cannot read {line!r}")
            leaf = PurePosixPath(match.group("path")).name
            if leaf not in packages:
                raise RequirementsError(
                    f"{where}:{number}: {line!r} is a path to something other than a "
                    f"package under lib/ ({', '.join(sorted(packages))})"
                )
            extras = tuple(
                sorted(
                    {e.strip() for e in (match.group("extras") or "").split(",")} - {""}
                )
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
