# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The row-key rule, read from the case table the schema editor's test reads too.

``IDPConfig.validate_row_keys`` and the schema editor's save check
(``rowKeyErrors`` in ``src/ui/src/utils/idpSchemaExtensions.ts``) are two
implementations of one rule in two languages. The cases live in one file,
``fixtures/row_key_rule_cases.json``, which this test and
``src/ui/src/utils/__tests__/rowKeyRuleCases.test.ts`` both read, so a case added
for one validator is asked of the other, and the two cannot drift apart on any
case in it without one of the two tests failing.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from idp_common.config.models import IDPConfig

pytestmark = pytest.mark.unit

CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "row_key_rule_cases.json").read_text()
)["cases"]


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_the_configuration_follows_the_shared_row_key_rule(case):
    if case["refused"]:
        with pytest.raises(ValueError, match="x-aws-idp-row-key"):
            IDPConfig(classes=case["classes"])
    else:
        IDPConfig(classes=case["classes"])


def test_the_table_has_both_outcomes():
    assert {c["refused"] for c in CASES} == {True, False}
