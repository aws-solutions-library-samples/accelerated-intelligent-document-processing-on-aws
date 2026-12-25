# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The themes and their scenarios, read from the folders, so nothing lists them."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def scenarios(root: Path = ROOT) -> dict[str, list[str]]:
    """Each theme's scenarios, by name."""
    found: dict[str, list[str]] = {}
    for path in sorted(root.glob("*/*_test.py")):
        found.setdefault(path.parent.name, []).append(name(path))
    return found


def name(test_file: Path) -> str:
    return test_file.stem.removesuffix("_test")


def selected(only: str, theme: str, scenario: str) -> bool:
    """Whether ``only`` names this theme, this scenario, or ``theme/scenario``."""
    return only in (theme, scenario, f"{theme}/{scenario}")


def text() -> str:
    return "\n".join(
        f"{theme}\n" + "\n".join(f"  {scenario}" for scenario in names)
        for theme, names in scenarios().items()
    )
