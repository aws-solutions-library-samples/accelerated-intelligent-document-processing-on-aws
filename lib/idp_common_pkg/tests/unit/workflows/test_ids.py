# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``submitting_case``: a document is a case's only when its key and its attributes
name the same case and step."""

import pytest

from idp_common.workflows.ids import submitting_case

pytestmark = pytest.mark.unit

KEY = "workflows/c-1/fetch/claim.pdf"
NAMED = {"case_id": "c-1", "step_id": "fetch"}


def test_a_key_and_attributes_that_agree_name_the_case_and_step():
    assert submitting_case(KEY, NAMED) == ("c-1", "fetch")


@pytest.mark.parametrize(
    "attributes",
    [
        None,
        {},
        {"case_id": "c-1"},
        {"case_id": 1, "step_id": "fetch"},
        {"case_id": "c-1", "step_id": ["fetch"]},
    ],
)
def test_attributes_that_do_not_name_both_as_text_name_no_case(attributes):
    assert submitting_case(KEY, attributes) is None


@pytest.mark.parametrize(
    "key",
    [
        "uploads/c-1/fetch/claim.pdf",
        "workflows/c-1/fetch/",
        "workflows/c-1/claim.pdf",
        "workflows/c-1/fetch/more/claim.pdf",
        "workflows/c-2/fetch/claim.pdf",
        "workflows/c-1/other/claim.pdf",
    ],
)
def test_a_key_that_does_not_agree_with_the_attributes_names_no_case(key):
    assert submitting_case(key, NAMED) is None


def test_empty_ids_name_no_case():
    assert (
        submitting_case("workflows///claim.pdf", {"case_id": "", "step_id": ""}) is None
    )
