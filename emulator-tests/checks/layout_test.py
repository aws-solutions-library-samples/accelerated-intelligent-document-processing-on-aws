# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Hold ``tests/`` to the layout ``CLAUDE.md`` describes.

The guide tells a person or a coding agent where a new emulator test goes. It is right
only while the folders and its table agree, and the harness finds a scenario's data only
while the test file and the data folder have one name. This needs no emulator.

The themes are read from the folders, so they are not repeated here.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parents[1] / "tests"
SUPPORT = "harness"
GUIDE = "CLAUDE.md"
ROW = re.compile(r"^\| \[`(?P<theme>[a-z_]+)`\]\((?P<target>[^)]+)\) \|", re.M)
RESERVED_ROW = re.compile(r"^\| `(?P<theme>[a-z_]+)` \|", re.M)


def _themes(root: Path) -> list[str]:
    return sorted(
        path.name
        for path in root.iterdir()
        if path.is_dir() and path.name not in (SUPPORT, "__pycache__")
    )


def problems(root: Path) -> list[str]:
    """What is wrong with the layout under ``root``, one line for each thing."""
    themes = _themes(root)
    guide = (root.parent / GUIDE).read_text("utf-8")
    rows = {row["theme"]: row["target"] for row in ROW.finditer(guide)}
    reserved = {row["theme"] for row in RESERVED_ROW.finditer(guide)}
    found = []
    for theme in themes:
        if not (root / theme / GUIDE).is_file():
            found.append(f"{theme}/ has no {GUIDE}")
        if theme not in rows:
            found.append(f"{theme}/ has no row in the table of themes in {GUIDE}")
        elif rows[theme] != f"tests/{theme}/{GUIDE}":
            found.append(f"the row of {theme} links to {rows[theme]}")
        if theme in reserved:
            found.append(f"{theme}/ exists, and {GUIDE} still lists it as reserved")
        if not list((root / theme).glob("*_test.py")):
            found.append(f"{theme}/ has no test")
    found += [
        f"{GUIDE} has a row for {name}/, which does not exist"
        for name in rows
        if name not in themes
    ]
    for test in sorted(root.rglob("*_test.py")):
        path = test.relative_to(root)
        if len(path.parts) != 2 or path.parts[0] == SUPPORT:
            found.append(f"{path} is not directly inside a theme folder")
    for data in sorted(root.glob("*/data/*")):
        if not (data.parents[1] / f"{data.name}_test.py").is_file():
            found.append(f"{data.relative_to(root)} has no {data.name}_test.py")
    return found


def test_the_layout_is_the_one_the_guide_describes():
    assert problems(TESTS) == []


@pytest.fixture
def copy(tmp_path: Path) -> Path:
    root = tmp_path / "tests"
    shutil.copytree(TESTS, root, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(TESTS.parent / GUIDE, tmp_path)
    assert problems(root) == []
    return root


def _new_theme(root: Path) -> None:
    (root / "review").mkdir()
    (root / "review" / "hold_test.py").touch()


def _replace(root: Path, old: str, new: str) -> None:
    guide = root.parent / GUIDE
    text = guide.read_text("utf-8")
    assert old in text
    guide.write_text(text.replace(old, new), "utf-8")


@pytest.mark.parametrize(
    ("break_it", "expected"),
    [
        (
            _new_theme,
            [
                f"review/ has no {GUIDE}",
                f"review/ has no row in the table of themes in {GUIDE}",
                f"review/ exists, and {GUIDE} still lists it as reserved",
            ],
        ),
        (
            lambda root: _replace(
                root, f"(tests/ingest/{GUIDE})", f"(tests/install/{GUIDE})"
            ),
            [f"the row of ingest links to tests/install/{GUIDE}"],
        ),
        (
            lambda root: shutil.rmtree(root / "cli"),
            [f"{GUIDE} has a row for cli/, which does not exist"],
        ),
        (
            lambda root: (root / "stray_test.py").touch(),
            ["stray_test.py is not directly inside a theme folder"],
        ),
        (
            lambda root: (root / SUPPORT / "stray_test.py").touch(),
            [f"{SUPPORT}/stray_test.py is not directly inside a theme folder"],
        ),
        (
            lambda root: (root / "ingest" / "data" / "stray_test.py").touch(),
            [
                "ingest/data/stray_test.py is not directly inside a theme folder",
                "ingest/data/stray_test.py has no stray_test.py_test.py",
            ],
        ),
        (
            lambda root: (root / "cli" / "data" / "unused").mkdir(),
            ["cli/data/unused has no unused_test.py"],
        ),
    ],
    ids=[
        "theme-without-instructions",
        "row-links-elsewhere",
        "row-without-folder",
        "test-at-the-top",
        "test-in-the-harness",
        "test-nested-in-a-theme",
        "data-without-a-test",
    ],
)
def test_a_broken_layout_is_reported(copy: Path, break_it, expected: list[str]):
    break_it(copy)
    assert problems(copy) == expected
