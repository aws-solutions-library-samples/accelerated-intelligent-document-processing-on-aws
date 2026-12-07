# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A unit listed with a price nobody can read is unpriced, never $0.00.

``build_pricing_map`` used to drop a unit whose price failed ``read_price``, so
the unit read as one the entry does not list. That case is $0.00 whenever
``classify_absent_unit`` frees it — the unit is declared non-chargeable for the
service, or the metered count is 0 — so a price the user had written and the
readers could not value was reported as a measured $0.00 (issue #1964). The web
UI's ``toPricingLookup`` did the same, and ``metering-cost.test.ts`` pins that
side with the same two cases.

The fixtures come from the authorities: the pricing keys and units from the
shipped ``config_library/pricing.yaml``, the declared-free units from
``NON_CHARGEABLE_METERING_UNITS``, and the invalid prices are checked against
``read_price`` before use. Each case first asserts that the same unit with **no**
price at all is $0.00, which is what makes the case one the old code got wrong
rather than one any implementation answers ``None`` for.
"""

from __future__ import annotations

import os

import pytest
import yaml

from idp_common.config.models import IDPConfig, read_price
from idp_common.metering_units import (
    NON_CHARGEABLE_METERING_UNITS,
    NOT_CHARGEABLE,
    classify_absent_unit,
    pricing_key_service,
)
from idp_common.reporting import pricing
from idp_common.reporting.save_reporting_data import SaveReportingData

_REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "..")
)
with open(os.path.join(_REPO_ROOT, "config_library", "pricing.yaml")) as _f:
    _SHIPPED = yaml.safe_load(_f)["pricing"]

# Prices the read rule refuses; asserted below rather than trusted.
_INVALID_PRICES = ["0x10", "nan", "1_000", "", "-1", "abc"]


def _declared_free_cases():
    """(shipped entry, declared-free unit it does not list), one per declaration."""
    cases = []
    for declaration in NON_CHARGEABLE_METERING_UNITS:
        for entry in _SHIPPED:
            listed = {u["name"] for u in entry["units"]}
            if (
                pricing_key_service(entry["name"]) == declaration.service
                and declaration.unit not in listed
            ):
                cases.append((entry, declaration.unit))
                break
    return cases


_FREE_CASES = _declared_free_cases()


def _with_unit_price(entry, unit, price):
    units = [u for u in entry["units"] if u["name"] != unit]
    return {"name": entry["name"], "units": units + [{"name": unit, "price": price}]}


@pytest.mark.unit
def test_the_fixtures_are_live():
    assert _FREE_CASES, "no declared-free unit matched a shipped pricing entry"
    for price in _INVALID_PRICES:
        assert read_price(price) is None, price


@pytest.mark.unit
@pytest.mark.parametrize("price", _INVALID_PRICES)
@pytest.mark.parametrize(
    "entry,unit", _FREE_CASES, ids=[f"{e['name']}:{u}" for e, u in _FREE_CASES]
)
def test_an_invalid_price_on_a_declared_free_unit_is_unpriced(entry, unit, price):
    key = entry["name"]
    # Unlisted, the unit is free by declaration: the answer the old code gave.
    assert classify_absent_unit(key, unit, 5) == NOT_CHARGEABLE
    absent = pricing.build_pricing_map(
        IDPConfig.model_validate({"pricing": [entry]}).pricing
    )
    assert pricing.unit_cost(absent, key, unit, 5) == 0.0

    config = IDPConfig.model_validate(
        {"pricing": [_with_unit_price(entry, unit, price)]}
    )
    pricing_map = pricing.build_pricing_map(config.pricing)
    assert pricing.unit_cost(pricing_map, key, unit, 5) is None
    # The reporting writer's own lookup gives the same answer.
    reporter = SaveReportingData("test-bucket", config=config)
    assert reporter._get_unit_cost(key, unit, 5.0) is None


@pytest.mark.unit
@pytest.mark.parametrize("price", _INVALID_PRICES)
def test_an_invalid_price_with_a_zero_count_is_unpriced(price):
    entry = next(e for e in _SHIPPED if e["name"].startswith("bedrock/"))
    unit = entry["units"][0]["name"]
    key = entry["name"]
    # Unlisted with a zero count, the unit is free by arithmetic.
    others = {"name": key, "units": entry["units"][1:]}
    absent = pricing.build_pricing_map(
        IDPConfig.model_validate({"pricing": [others]}).pricing
    )
    assert pricing.unit_cost(absent, key, unit, 0) == 0.0

    config = IDPConfig.model_validate(
        {"pricing": [_with_unit_price(entry, unit, price)]}
    )
    pricing_map = pricing.build_pricing_map(config.pricing)
    assert pricing.unit_cost(pricing_map, key, unit, 0) is None

    cost = pricing.estimate_metering_cost({f"Extraction/{key}": {unit: 0}}, pricing_map)
    assert cost.unpriced_row_count == 1
    assert cost.estimated_cost_usd is None


@pytest.mark.unit
def test_a_valid_price_beside_an_invalid_one_still_prices():
    entry = next(
        e for e in _SHIPPED if e["name"].startswith("bedrock/") and len(e["units"]) > 1
    )
    first, second = entry["units"][0], entry["units"][1]
    config = IDPConfig.model_validate(
        {"pricing": [_with_unit_price(entry, first["name"], "0x10")]}
    )
    pricing_map = pricing.build_pricing_map(config.pricing)
    assert pricing.unit_cost(
        pricing_map, entry["name"], second["name"], 3
    ) == read_price(second["price"])
