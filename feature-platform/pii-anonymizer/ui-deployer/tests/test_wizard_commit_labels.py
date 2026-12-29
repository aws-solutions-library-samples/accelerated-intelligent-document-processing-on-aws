# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The Config Pairing wizard's save buttons are ones the story commit guard refuses.

A first-time-user story stops at the last step before something on the shared
stack changes, and the harness's commit guard enforces that by a control's name.
It refuses "Create" only inside a dialog, and the wizard is a full-page form, so a
button named "Create ..." would be clicked through and save a configuration
version. This reads the buttons' labels from the wizard's source and checks each
against the guard's own verb list.
"""

from __future__ import annotations

import importlib
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
VIEW = ROOT / "feature-platform/pii-anonymizer/feature-ui/src/ConfigPairingView.tsx"
MESSAGES = VIEW  # the view declares its own messages


def _commit_verbs() -> tuple[str, ...]:
    # story_relay imports its siblings relatively, so it is loaded as part of
    # the ux_runner package.
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        module = importlib.import_module("ux_runner.story_relay")
    finally:
        sys.path.remove(str(ROOT / "scripts"))
    return module.COMMIT_VERBS


def _save_labels() -> list[str]:
    # The button's label is a message; its English is in the view, which declares its own messages.
    source = VIEW.read_text()
    match = re.search(
        r"\{text\.t\(tokenize \? messages\.(\w+) : messages\.(\w+)\)\}", source
    )
    assert match, "the wizard's save button label was not found"
    catalog = MESSAGES.read_text()
    labels = []
    for key in match.groups():
        english = re.search(
            rf"\b{key}: \{{\s*id: '[^']+',\s*defaultMessage: '([^']+)'", catalog
        )
        assert english, f"the English of {key} was not found in the view"
        labels.append(english.group(1))
    return labels


@pytest.mark.unit
@pytest.mark.parametrize("label", _save_labels())
def test_the_save_button_is_refused_by_the_commit_guard(label: str) -> None:
    verbs = _commit_verbs()
    assert label.lower().startswith(verbs), (
        f"{label!r} begins with no commit verb the story guard refuses outside a "
        "dialog, so a story run would press it and save a profile"
    )
