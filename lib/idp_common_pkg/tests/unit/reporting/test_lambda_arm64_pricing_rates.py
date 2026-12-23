# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The shipped Lambda compute rows carry the arm64 rate.

Every Lambda function this solution deploys is arm64 since 0.7.0, and the
processing Lambdas meter their own work as ``<context>/lambda/duration``
(``gb_seconds``) and ``<context>/lambda/requests`` (``requests``). Those rows are
priced from the ``lambda/duration`` and ``lambda/requests`` entries in
``config_library/pricing.yaml``, so the entries must hold the arm64 prices.

Source of the expected rates: the public AWS price list offer file for AWS Lambda
in us-east-1 (``offers/v1.0/aws/AWSLambda/current/us-east-1/index.json``), usage
type ``Lambda-GB-Second-ARM`` first tier, $0.0000133334 per GB-second, and
``Request-ARM``, $0.0000002 per request. The x86_64 ``Lambda-GB-Second`` rate,
$0.0000166667, is about 25% higher and is the value the ``lambda/duration`` entry
held before 0.7.1; the request price did not change. The rates are stated here, independently of ``pricing.yaml``, so a wrong shipped
rate fails.
"""

from pathlib import Path

import pytest
import yaml

from idp_common.config.models import IDPConfig
from idp_common.reporting import pricing

_PRICING_PATH = Path(__file__).resolve().parents[5] / "config_library" / "pricing.yaml"

#: arm64 us-east-1, usage type Lambda-GB-Second-ARM (tier 1).
ARM64_GB_SECOND_RATE = 1.33334e-5
#: us-east-1, usage type Request-ARM; the same as the x86_64 Request rate.
REQUEST_RATE = 2.0e-7
#: x86_64 us-east-1, usage type Lambda-GB-Second (tier 1). Not used by this solution.
X86_64_GB_SECOND_RATE = 1.66667e-5


@pytest.fixture(scope="module")
def pricing_map():
    config = IDPConfig.model_validate(yaml.safe_load(_PRICING_PATH.read_text()))
    return pricing.build_pricing_map(config.pricing)


@pytest.mark.unit
def test_lambda_duration_is_priced_at_the_arm64_gb_second_rate(pricing_map):
    price = pricing_map["lambda/duration"]["gb_seconds"]
    assert price == pytest.approx(ARM64_GB_SECOND_RATE, rel=1e-12, abs=0)
    assert price != pytest.approx(X86_64_GB_SECOND_RATE, rel=1e-6)


@pytest.mark.unit
def test_lambda_requests_is_priced_at_the_request_rate(pricing_map):
    assert pricing_map["lambda/requests"]["requests"] == pytest.approx(
        REQUEST_RATE, rel=1e-12, abs=0
    )


@pytest.mark.unit
def test_the_decider_rows_carry_the_same_arm64_rates(pricing_map):
    """The decision-model Lambda entry and the generic Lambda entries agree."""
    decider = pricing_map["decision_model/GENAIIDP-decider"]
    assert decider["gb_seconds"] == pricing_map["lambda/duration"]["gb_seconds"]
    assert decider["requests"] == pricing_map["lambda/requests"]["requests"]


@pytest.mark.unit
def test_a_metered_step_is_priced_at_the_arm64_rate(pricing_map):
    """A step's own metering key resolves to the entries above."""
    metering = {
        "Extraction/lambda/duration": {"gb_seconds": 12.5},
        "Extraction/lambda/requests": {"requests": 3},
    }
    result = pricing.estimate_metering_cost(metering, pricing_map)
    assert result.unpriced_row_count == 0
    assert result.estimated_cost_usd == pytest.approx(
        12.5 * ARM64_GB_SECOND_RATE + 3 * REQUEST_RATE, rel=1e-12, abs=0
    )
