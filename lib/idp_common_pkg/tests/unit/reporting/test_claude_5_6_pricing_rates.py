# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The Claude Sonnet 5.6 and Opus 5.6 rows in ``config_library/pricing.yaml``.

The expected rates are a transcription of the public AWS Price List offer file
``AmazonBedrockFoundationModels`` version 20261221193148 (published 2026-12-21,
retrieved the same day), serviceNames "Claude Sonnet 5.6 (Amazon Bedrock Edition)"
and "Claude Opus 5.6 (Amazon Bedrock Edition)", on-demand ``*_standard`` usage types,
per 1M tokens. The ``us.`` geo profile takes the regional band (usage types without
``_global``) and the ``global.`` profile the ``_global`` band, which is 1/1.1 of it.
Every commercial Region the offer lists carries the same two bands, and neither model
has a long-context usage type.

Two properties are worth a test rather than a reading:

* Opus 5.6's cache read is 0.05x its input rate, not the 0.1x most rows here use, so
  deriving it from input would bill cached reads at twice the real rate.
* The Opus 5.5 rows above these carry the ``global.`` figures on their ``us.`` ids.
  Copying them for Opus 5.6 would under-price every ``us.`` Opus 5.6 call by 10%,
  so the ``us.`` Opus 5.6 row is asserted against the regional band explicitly.
"""

from __future__ import annotations

import os
import re

import pytest
import yaml

pytestmark = pytest.mark.unit

_REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "..")
)
_PRICING_PATH = os.path.join(_REPO_ROOT, "config_library", "pricing.yaml")

#: Any pricing key naming either 5.6 Claude model, under any prefix or suffix.
_KEY = re.compile(
    r"^bedrock/(?:[a-z-]+\.)?anthropic\.claude-(sonnet|opus)-5-6(?::.*)?$"
)

#: Offer 20261221193148, per 1M tokens (5-minute cache write).
OFFER_PER_MTOK = {
    "sonnet": {
        "regional": (2.20, 11.00, 0.11, 2.75),
        "global": (2.00, 10.00, 0.10, 2.50),
    },
    "opus": {
        "regional": (4.40, 22.00, 0.22, 5.50),
        "global": (4.00, 20.00, 0.20, 5.00),
    },
}
UNITS = ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheWriteInputTokens")

ROWS = {
    "bedrock/us.anthropic.claude-sonnet-5-6": ("sonnet", "regional"),
    "bedrock/global.anthropic.claude-sonnet-5-6": ("sonnet", "global"),
    "bedrock/us.anthropic.claude-opus-5-6": ("opus", "regional"),
    "bedrock/global.anthropic.claude-opus-5-6": ("opus", "global"),
}


def _rows() -> dict[str, dict[str, float]]:
    with open(_PRICING_PATH) as fh:
        data = yaml.safe_load(fh)
    out = {}
    for entry in data["pricing"]:
        if _KEY.match(entry["name"]):
            out[entry["name"]] = {u["name"]: float(u["price"]) for u in entry["units"]}
    return out


def test_the_row_set_is_exactly_the_four_profiles():
    """Universe closure: no eu., :1m or other row exists for these models (Bedrock
    rejects those ids), and none of the four is missing."""
    assert set(_rows()) == set(ROWS)


@pytest.mark.parametrize("key", sorted(ROWS))
def test_each_row_carries_the_offer_rates(key):
    family, band = ROWS[key]
    expected = OFFER_PER_MTOK[family][band]
    row = _rows()[key]
    assert set(row) == set(UNITS), f"{key} must price exactly {UNITS}"
    for unit, per_mtok in zip(UNITS, expected):
        assert row[unit] == pytest.approx(per_mtok / 1_000_000, rel=1e-9), (
            f"{key} {unit}: {row[unit]} != {per_mtok}/MTok (offer 20261221193148)"
        )


def test_opus_cache_read_is_not_derived_from_input():
    row = _rows()["bedrock/us.anthropic.claude-opus-5-6"]
    assert row["cacheReadInputTokens"] == pytest.approx(0.05 * row["inputTokens"])


def test_the_us_opus_row_is_the_regional_band_not_the_global_one():
    rows = _rows()
    us = rows["bedrock/us.anthropic.claude-opus-5-6"]
    glob = rows["bedrock/global.anthropic.claude-opus-5-6"]
    for unit in UNITS:
        assert us[unit] == pytest.approx(glob[unit] * 1.1, rel=1e-9)
