# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every Claude row in ``config_library/pricing.yaml`` carries its profile's band.

Bedrock prices a Claude model at three bands, and the inference-profile prefix of a
pricing key decides which one applies:

* ``us.`` and ``eu.`` geo profiles: the regional band, usage types without
  ``_global`` (``USE1_input_tokens_standard``, ``EU_InputTokenCount``, ...). Every
  commercial US Region carries the same rate, and so does every EU Region.
* ``global.``: the ``_global`` band, which is 1/1.1 of the regional one.
* ``us-gov.``: the GovCloud band (``UGE1_*`` and ``UGW1_*``, identical).

Copying the global rate onto a ``us.`` or ``eu.`` row under-reports every cost
through that profile by 10%. That shape shipped on Opus 5.5 (#2812) and then on
every Opus row from 4.5 to 5 (#2852), each found by reading one model at a time,
so this module checks the whole class instead of one more model.

The expected rates are a transcription of the public AWS Price List offer file
``AmazonBedrockFoundationModels`` version 20261222182239 (published 2026-12-22),
on-demand standard-tier usage types, per 1M tokens, 5-minute cache write. The
offer spells the usage types two ways (``input_tokens_standard`` for newer models,
``InputTokenCount`` for Sonnet 4.6 and Opus 4.6), and both spellings were read.

The universe is derived from ``pricing.yaml``: every Claude row is either priced
here or named in :data:`NOT_IN_THIS_OFFER`, so a new Claude row fails until its
band is read from the offer.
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

UNITS = ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheWriteInputTokens")

_KEY = re.compile(r"^bedrock/(us|eu|global|us-gov)\.anthropic\.claude-(.+?)(:1m)?$")

BAND_OF_PREFIX = {
    "us": "regional",
    "eu": "regional",
    "global": "global",
    "us-gov": "govcloud",
}

#: Offer 20261222182239, per 1M tokens: input, output, cache read, cache write.
OFFER_PER_MTOK = {
    "haiku-4-5-20251001-v1:0": {
        "regional": (1.1, 5.5, 0.11, 1.375),
        "global": (1.0, 5.0, 0.1, 1.25),
    },
    "haiku-5-5": {
        "regional": (0.11, 0.55, 0.011, 0.1375),
        "global": (0.1, 0.5, 0.01, 0.125),
        "govcloud": (0.12, 0.6, 0.012, 0.15),
    },
    "opus-4-1-20250805-v1:0": {
        "regional": (15.0, 75.0, 1.5, 18.75),
    },
    "opus-4-5-20251101-v1:0": {
        "regional": (5.5, 27.5, 0.55, 6.875),
        "global": (5.0, 25.0, 0.5, 6.25),
    },
    "opus-4-6-v1": {
        "regional": (5.5, 27.5, 0.55, 6.875),
        "global": (5.0, 25.0, 0.5, 6.25),
    },
    "opus-4-7": {
        "regional": (5.5, 27.5, 0.55, 6.875),
        "global": (5.0, 25.0, 0.5, 6.25),
    },
    "opus-4-8": {
        "regional": (5.5, 27.5, 0.55, 6.875),
        "global": (5.0, 25.0, 0.5, 6.25),
    },
    "opus-5": {
        "regional": (5.5, 27.5, 0.55, 6.875),
        "global": (5.0, 25.0, 0.5, 6.25),
    },
    "opus-5-5": {
        "regional": (4.4, 22.0, 0.22, 5.5),
        "global": (4.0, 20.0, 0.2, 5.0),
        "govcloud": (4.8, 24.0, 0.24, 6.0),
    },
    "opus-5-6": {
        "regional": (4.4, 22.0, 0.22, 5.5),
        "global": (4.0, 20.0, 0.2, 5.0),
    },
    "sonnet-4-5-20250929-v1:0": {
        "regional": (3.3, 16.5, 0.33, 4.125),
        "global": (3.0, 15.0, 0.3, 3.75),
        "govcloud": (3.6, 18.0, 0.36, 4.5),
    },
    "sonnet-4-6": {
        "regional": (3.3, 16.5, 0.33, 4.125),
        "global": (3.0, 15.0, 0.3, 3.75),
    },
    "sonnet-5": {
        "regional": (2.2, 11.0, 0.22, 2.75),
        "global": (2.0, 10.0, 0.2, 2.5),
    },
    "sonnet-5-5": {
        "regional": (2.2, 11.0, 0.11, 2.75),
        "global": (2.0, 10.0, 0.1, 2.5),
        "govcloud": (2.4, 12.0, 0.12, 3.0),
    },
    "sonnet-5-6": {
        "regional": (2.2, 11.0, 0.11, 2.75),
        "global": (2.0, 10.0, 0.1, 2.5),
    },
}

#: Claude models this offer file does not list. They are sold through the older
#: ``AmazonBedrock`` offer, which has no regional premium for them, so they are not
#: checked here. Exactly these, so that a model moving into the offer (or a new
#: model) is noticed.
NOT_IN_THIS_OFFER = {
    "3-haiku-20240307-v1:0",
    "3-5-sonnet-20240620-v1:0",
    "3-5-sonnet-20241022-v2:0",
    "3-7-sonnet-20250219-v1:0",
    "sonnet-4-20250514-v1:0",
    "opus-4-20250514-v1:0",
}


def _claude_rows() -> dict[str, dict[str, float]]:
    with open(_PRICING_PATH) as fh:
        data = yaml.safe_load(fh)
    out = {}
    for entry in data["pricing"]:
        if ".anthropic.claude-" in entry["name"]:
            out[entry["name"]] = {u["name"]: float(u["price"]) for u in entry["units"]}
    return out


def _priced_rows() -> dict[str, tuple[str, str]]:
    out = {}
    for name in _claude_rows():
        m = _KEY.match(name)
        if m and m.group(2) in OFFER_PER_MTOK:
            out[name] = (m.group(2), BAND_OF_PREFIX[m.group(1)])
    return out


def test_every_claude_row_is_either_checked_or_named_as_outside_the_offer():
    """Universe closure over every Claude row in the file."""
    unaccounted = []
    seen_outside = set()
    for name in _claude_rows():
        m = _KEY.match(name)
        assert m, f"{name}: unrecognised Claude pricing key shape"
        model = m.group(2)
        if model in NOT_IN_THIS_OFFER:
            seen_outside.add(model)
        elif model not in OFFER_PER_MTOK:
            unaccounted.append(name)
    assert not unaccounted, (
        "Claude rows whose band has not been read from the offer file: "
        f"{unaccounted}. Add the model's rates to OFFER_PER_MTOK."
    )
    assert seen_outside == NOT_IN_THIS_OFFER, "NOT_IN_THIS_OFFER has a stale entry"


def test_the_checked_universe_is_not_empty():
    rows = _priced_rows()
    assert len({band for _, band in rows.values()}) == 3
    assert "bedrock/us.anthropic.claude-opus-5" in rows


@pytest.mark.parametrize("key", sorted(_priced_rows()))
def test_each_row_carries_its_bands_offer_rates(key):
    model, band = _priced_rows()[key]
    assert band in OFFER_PER_MTOK[model], (
        f"{key}: the offer has no {band} band for {model}, so this profile "
        "cannot be priced from it"
    )
    expected = OFFER_PER_MTOK[model][band]
    row = _claude_rows()[key]
    assert set(row) == set(UNITS), f"{key} must price exactly {UNITS}"
    for unit, per_mtok in zip(UNITS, expected):
        assert row[unit] == pytest.approx(per_mtok / 1_000_000, rel=1e-9), (
            f"{key} {unit}: {row[unit] * 1_000_000}/MTok != {per_mtok}/MTok "
            f"({band} band, offer 20261222182239)"
        )


@pytest.mark.parametrize(
    "model",
    sorted(
        m for m, bands in OFFER_PER_MTOK.items() if {"regional", "global"} <= set(bands)
    ),
)
def test_the_regional_band_is_ten_percent_above_the_global_one(model):
    """Guards the transcription itself: a regional figure copied from the global
    column would satisfy the per-row test above if it were typed into both."""
    regional = OFFER_PER_MTOK[model]["regional"]
    glob = OFFER_PER_MTOK[model]["global"]
    for r, g in zip(regional, glob):
        assert r == pytest.approx(g * 1.1, rel=1e-9)
