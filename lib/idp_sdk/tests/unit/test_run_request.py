# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The test runner input and the stored-labels check on a pinned version (#2951)."""

import io
import json

import pytest

from idp_sdk._core.run_request import (
    build_test_run_input,
    no_stored_labels_warning,
    validate_test_set_version,
    version_has_stored_labels,
)


class _Lambda:
    def __init__(self, answer=None, error=None):
        self.answer = answer
        self.error = error
        self.calls = []

    def invoke(self, FunctionName, Payload):  # noqa: N803 - boto3 parameter name
        self.calls.append((FunctionName, json.loads(Payload)))
        if self.error:
            raise self.error
        return {"Payload": io.BytesIO(json.dumps(self.answer).encode())}


@pytest.mark.unit
def test_every_field_is_sent_and_absent_ones_are_left_out():
    assert build_test_run_input("s") == {"testSetId": "s"}
    assert build_test_run_input(
        "s",
        context="c",
        number_of_files=0,
        config_version="p",
        config_revision="7",
        test_set_version=3,
    ) == {
        "testSetId": "s",
        "context": "c",
        "numberOfFiles": 0,
        "configVersion": "p",
        "configRevision": 7,
        "testSetVersion": 3,
    }


@pytest.mark.unit
@pytest.mark.parametrize("value", [0, -1, True, "3", 1.0])
def test_a_value_that_cannot_be_a_version_is_refused(value):
    with pytest.raises(ValueError, match="positive integer"):
        validate_test_set_version(value)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ([{"version": 3, "hasStoredLabels": False}], False),
        ([{"version": 3, "hasStoredLabels": True}], True),
        ([{"version": 3, "hasStoredLabels": None}], None),
        ([{"version": 2, "hasStoredLabels": False}], None),
        (["not a version"], None),
        ({"errorMessage": "boom"}, None),
    ],
    ids=["none", "stored", "unprobed", "unlisted", "malformed", "error-payload"],
)
def test_the_answer_is_read_for_the_pinned_version_only(answer, expected):
    client = _Lambda(answer)

    assert version_has_stored_labels(client, "resolver", "s", 3) is expected
    assert client.calls == [
        (
            "resolver",
            {
                "info": {"fieldName": "getTestSetVersions"},
                "arguments": {"testSetId": "s"},
            },
        )
    ]


@pytest.mark.unit
def test_no_resolver_and_a_failed_call_are_unknown_not_an_error():
    client = _Lambda(error=RuntimeError("throttled"))

    assert version_has_stored_labels(client, None, "s", 3) is None
    assert client.calls == []
    assert version_has_stored_labels(client, "resolver", "s", 3) is None


@pytest.mark.unit
def test_the_warning_names_the_set_and_the_version():
    text = no_stored_labels_warning("invoices", 3)
    assert "'invoices' version 3 has no stored labels" in text
    assert "current labels" in text
