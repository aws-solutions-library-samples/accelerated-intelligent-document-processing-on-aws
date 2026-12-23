# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The three readers of ``blueprint_service`` accept the same spellings.

The configuration model normalises the value when a configuration is written, the
backend selector when a project is synced, and the web UI when it shows which
service a profile selects. They differ on purpose in how they treat an unknown
value (the model passes it on so validation rejects it; the other two read it as
the default), but a spelling one accepts and another does not would show one
service in the UI and run another.
"""

import re
from pathlib import Path

import pytest

from idp_common.blueprints.backend import (
    BACKEND_BDA,
    BACKEND_TEXTRACT_INSIGHTS,
    normalize_backend,
)
from idp_common.config.models import IDPConfig

UI_SOURCE = (
    Path(__file__).resolve().parents[5]
    / "src"
    / "ui"
    / "src"
    / "utils"
    / "blueprint-mode.ts"
)


def _ui_synonyms() -> dict[str, set[str]]:
    """Each service's accepted spellings, read from ``normalizeService``."""
    body = UI_SOURCE.read_text().split("const normalizeService", 1)[1]
    body = body.split("};", 1)[0]
    found: dict[str, set[str]] = {}
    for condition, service in re.findall(r"if \(([^)]*)\) return '([a-z-]+)';", body):
        found.setdefault(service, set()).update(
            re.findall(r"value === '([a-z-]+)'", condition)
        )
    return found


def _model_service(spelling: str) -> str:
    return IDPConfig.model_validate({"blueprint_service": spelling}).blueprint_service


@pytest.mark.unit
def test_the_ui_source_is_read():
    synonyms = _ui_synonyms()
    assert set(synonyms) == {BACKEND_BDA, BACKEND_TEXTRACT_INSIGHTS}
    assert all(synonyms.values())


@pytest.mark.unit
@pytest.mark.parametrize("service", [BACKEND_BDA, BACKEND_TEXTRACT_INSIGHTS])
def test_every_ui_spelling_means_the_same_service_to_the_backend(service):
    for spelling in sorted(_ui_synonyms()[service]):
        for form in (spelling, spelling.upper(), spelling.replace("-", "_")):
            assert _model_service(form) == service, form
            assert normalize_backend(form) == service, form


@pytest.mark.unit
@pytest.mark.parametrize(
    "spelling",
    ["textract", "textract-insights", "bda", "bedrock", "bedrock-data-automation"],
)
def test_every_backend_spelling_is_one_the_ui_accepts(spelling):
    accepted = set().union(*_ui_synonyms().values())
    assert spelling in accepted


@pytest.mark.unit
def test_a_misspelled_service_reads_as_bda_and_is_logged(caplog):
    with caplog.at_level("WARNING"):
        assert normalize_backend("textract-insight") == BACKEND_BDA
    assert "textract-insight" in caplog.text
    caplog.clear()
    with caplog.at_level("WARNING"):
        assert normalize_backend("bda") == BACKEND_BDA
        assert normalize_backend(None) == BACKEND_BDA
    assert not caplog.text
