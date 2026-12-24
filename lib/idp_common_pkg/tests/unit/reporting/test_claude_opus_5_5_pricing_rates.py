# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The Claude Opus 5.5 rows in ``config_library/pricing.yaml``.

The expected rates are a transcription of the public AWS Price List offer file
``AmazonBedrockFoundationModels`` version 20261221193148 (published 2026-12-21),
serviceName "Claude Opus 5.5 (Amazon Bedrock Edition)", on-demand ``*_standard``
usage types, per 1M tokens:

* ``us.`` and ``eu.`` geo profiles: the regional band, usage types without
  ``_global`` (``USE1_input_tokens_standard``, ``EU_input_tokens_standard``, ...).
  Every commercial US and EU Region in the offer carries the same band.
* ``global.``: the ``_global`` band (``USE1_input_tokens_global_standard``, ...),
  which is 1/1.1 of the regional one.
* ``us-gov.``: the GovCloud band (``UGW1_input_tokens_standard``, ...), from offer
  version 20261222182239, 1.2x the global one.

The offer has no long-context usage type for this model, so each ``:1m`` row carries
its base row's rates.

The ``us.`` and ``eu.`` rows used to carry the global band, which under-reported
every cost for Claude Opus 5.5 called through those profiles by 10% (#2812), so
each row is pinned to its band explicitly.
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

#: Any pricing key naming Claude Opus 5.5, under any prefix or suffix.
_KEY = re.compile(r"^bedrock/(?:[a-z-]+\.)?anthropic\.claude-opus-5-5(?::.*)?$")

UNITS = ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheWriteInputTokens")

#: Offer 20261221193148, per 1M tokens: for each band and unit, the usage type
#: (without its Region code and ``-Units``) and its rate.
OFFER_PER_MTOK = {
    "regional": {
        "inputTokens": ("input_tokens_standard", 4.40),
        "outputTokens": ("output_tokens_standard", 22.00),
        "cacheReadInputTokens": ("cache_read_tokens_standard", 0.22),
        "cacheWriteInputTokens": ("cache_write_tokens_standard", 5.50),
    },
    "global": {
        "inputTokens": ("input_tokens_global_standard", 4.00),
        "outputTokens": ("output_tokens_global_standard", 20.00),
        "cacheReadInputTokens": ("cache_read_tokens_global_standard", 0.20),
        "cacheWriteInputTokens": ("cache_write_tokens_global_standard", 5.00),
    },
    # UGE1_* and UGW1_*, identical in both GovCloud Regions (offer 20261222182239).
    "govcloud": {
        "inputTokens": ("input_tokens_standard", 4.80),
        "outputTokens": ("output_tokens_standard", 24.00),
        "cacheReadInputTokens": ("cache_read_tokens_standard", 0.24),
        "cacheWriteInputTokens": ("cache_write_tokens_standard", 6.00),
    },
}

ROWS = {
    "bedrock/us.anthropic.claude-opus-5-5": "regional",
    "bedrock/us.anthropic.claude-opus-5-5:1m": "regional",
    "bedrock/eu.anthropic.claude-opus-5-5": "regional",
    "bedrock/eu.anthropic.claude-opus-5-5:1m": "regional",
    "bedrock/global.anthropic.claude-opus-5-5": "global",
    "bedrock/global.anthropic.claude-opus-5-5:1m": "global",
    "bedrock/us-gov.anthropic.claude-opus-5-5": "govcloud",
}


def _rows() -> dict[str, dict[str, float]]:
    with open(_PRICING_PATH) as fh:
        data = yaml.safe_load(fh)
    out = {}
    for entry in data["pricing"]:
        if _KEY.match(entry["name"]):
            out[entry["name"]] = {u["name"]: float(u["price"]) for u in entry["units"]}
    return out


def test_the_row_set_is_exactly_the_seven_profiles():
    """Universe closure: a new Opus 5.5 row must be added here and pinned too."""
    assert set(_rows()) == set(ROWS)


@pytest.mark.parametrize("key", sorted(ROWS))
def test_each_row_carries_the_offer_rates(key):
    band = ROWS[key]
    row = _rows()[key]
    assert set(row) == set(UNITS), f"{key} must price exactly {UNITS}"
    for unit in UNITS:
        usage_type, per_mtok = OFFER_PER_MTOK[band][unit]
        assert row[unit] == pytest.approx(per_mtok / 1_000_000, rel=1e-9), (
            f"{key} {unit}: {row[unit] * 1_000_000}/MTok != {per_mtok}/MTok "
            f"({usage_type}, offer 20261221193148)"
        )


@pytest.mark.parametrize("prefix", ["us", "eu"])
def test_the_geo_rows_are_the_regional_band_not_the_global_one(prefix):
    rows = _rows()
    geo = rows[f"bedrock/{prefix}.anthropic.claude-opus-5-5"]
    glob = rows["bedrock/global.anthropic.claude-opus-5-5"]
    for unit in UNITS:
        assert geo[unit] == pytest.approx(glob[unit] * 1.1, rel=1e-9)


@pytest.mark.parametrize("key", sorted(ROWS))
def test_cache_read_is_not_derived_from_input(key):
    row = _rows()[key]
    assert row["cacheReadInputTokens"] == pytest.approx(0.05 * row["inputTokens"])
