# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Claude Sonnet 5.6 and Opus 5.6 in the Capacity Planning quota maps.

Service Quotas published no quota for either model on their launch day (2026-12-21:
``list-service-quotas --service-code bedrock`` in us-east-1 and us-west-2 listed the
GPT-5.6 and Sonnet 5.5 quotas and none naming Claude Sonnet 5.6 or Opus 5.6), so both
map to ``null`` in BOTH maps in ``template.yaml``.

The entries are what stop a wrong number, not decoration. ``generate_rpm_quota_codes``
falls back to a substring match when there is no exact key, and
``us.anthropic.claude-sonnet-5`` is a substring of ``us.anthropic.claude-sonnet-5-6``,
so without an exact entry Sonnet 5.6 silently takes Sonnet 5's quota code. These
tests drive the real builder with the maps the template ships.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import index
import pytest

pytestmark = pytest.mark.unit

_TEMPLATE = Path(__file__).resolve().parents[3] / "template.yaml"
NEW_IDS = (
    "us.anthropic.claude-sonnet-5-6",
    "global.anthropic.claude-sonnet-5-6",
    "us.anthropic.claude-opus-5-6",
    "global.anthropic.claude-opus-5-6",
)


def _map(var: str) -> str:
    match = re.search(var + r": '(\{.*?\})'", _TEMPLATE.read_text())
    assert match, f"{var} not found in template.yaml"
    return match.group(1)


@pytest.mark.parametrize(
    "var", ["BEDROCK_MODEL_QUOTA_CODES", "BEDROCK_MODEL_RPM_QUOTA_CODES"]
)
@pytest.mark.parametrize("model_id", NEW_IDS)
def test_each_id_is_mapped_explicitly_to_null(var, model_id):
    codes = json.loads(_map(var))
    assert model_id in codes, f"{var} must name {model_id} explicitly"
    assert codes[model_id] is None


@pytest.mark.parametrize("model_id", NEW_IDS)
def test_the_rpm_builder_does_not_borrow_a_5_0_code(monkeypatch, model_id):
    """The real builder, fed the shipped map: the answer is the explicit null, not
    Sonnet 5's L-D4FBCF4E reached through the substring fallback."""
    monkeypatch.setenv(
        "BEDROCK_MODEL_RPM_QUOTA_CODES", _map("BEDROCK_MODEL_RPM_QUOTA_CODES")
    )
    assert index.generate_rpm_quota_codes([model_id]) == {model_id: None}


def test_the_substring_trap_is_real(monkeypatch):
    """Non-vacuity: with the Sonnet 5.6 entries removed, the same builder binds the
    model to Sonnet 5's code. This is the defect the entries prevent."""
    codes = json.loads(_map("BEDROCK_MODEL_RPM_QUOTA_CODES"))
    for model_id in NEW_IDS:
        codes.pop(model_id)
    monkeypatch.setenv("BEDROCK_MODEL_RPM_QUOTA_CODES", json.dumps(codes))
    got = index.generate_rpm_quota_codes(["us.anthropic.claude-sonnet-5-6"])
    assert got == {
        "us.anthropic.claude-sonnet-5-6": codes["us.anthropic.claude-sonnet-5"]
    }
