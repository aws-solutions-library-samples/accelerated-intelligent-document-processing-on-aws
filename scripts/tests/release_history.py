# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Which release this checkout builds, and which release came before it.

Read from ``VERSION`` and ``CHANGELOG.md`` rather than written as a literal, so a
check that compares this release with the previous one follows each release
instead of staying on the release it was written in.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

_RELEASE = re.compile(r"\d+\.\d+\.\d+")
_SECTION = re.compile(r"^## \[(\d+\.\d+\.\d+)\]", re.MULTILINE)


def building_version(repo: Path = REPO) -> str:
    """The ``x.y.z`` that ``VERSION`` builds. A ``.dev`` or ``rc`` stamp counts as
    its release, so this reads the same on develop, at a release cut before or after
    ``VERSION`` is stamped, and at the release tag."""
    stamp = (repo / "VERSION").read_text(encoding="utf-8").strip()
    own = _RELEASE.match(stamp)
    return own.group(0) if own else stamp


def latest_released_version(repo: Path = REPO) -> str:
    """The newest ``## [x.y.z]`` section of CHANGELOG.md that is not the release
    ``VERSION`` builds: the release an upgrade starts from."""
    building = building_version(repo)
    text = (repo / "CHANGELOG.md").read_text(encoding="utf-8")
    for found in _SECTION.findall(text):
        if found != building:
            return found
    raise AssertionError("CHANGELOG.md has no released section before this one")
