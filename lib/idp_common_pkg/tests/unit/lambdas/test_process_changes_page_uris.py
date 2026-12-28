# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A page text edit may name only the page's own text and confidence locations.

``processChanges`` stores a page edit's ``newConfidenceUri`` as the page's OCR
confidence location, which the pipeline later reads, so it is accepted only in the
Output bucket under ``<document key>/pages/<page id>/``; ``newTextUri`` is held to
the same rule. A refusal is raised before anything is written.

Drives the real resolver ``handler`` with the caller-checks suite's moto doubles,
as an Admin (exempt from the review-ownership rule, so only this check is in play).
Every refused case asserts the state is untouched — the page's stored location, the
section's extraction object, the review status and the queue — and the accepted
case asserts the location was stored and the document requeued, so a check that
refused everything would fail here too.

Engine: moto, not DynamoDB.
"""

import pytest

from .test_process_changes_caller_checks import (
    OBJECT_KEY,
    OUTPUT_BUCKET,
    _assert_processed,
    _assert_untouched,
    _seed,
    process_changes_env,
)

OWN_PREFIX = f"s3://{OUTPUT_BUCKET}/{OBJECT_KEY}/pages/1/"


@pytest.fixture
def env():
    with process_changes_env() as built:
        yield built


def _page_edit(env, **page):
    return env.mod.handler(
        {
            "info": {"fieldName": "processChanges"},
            "identity": {
                "username": "admin",
                "claims": {
                    "cognito:username": "admin",
                    "email": "admin@example.com",
                    "cognito:groups": ["Admin"],
                },
            },
            "arguments": {
                "objectKey": OBJECT_KEY,
                "modifiedSections": [],
                "modifiedPages": [{"pageId": 1, "textModified": True, **page}],
            },
        },
        None,
    )


def _stored_confidence_uri(env):
    (page,) = env.row()["Pages"]
    return page.get("TextConfidenceUri")


@pytest.mark.unit
class TestPageLocations:
    @pytest.mark.parametrize(
        "argument, uri",
        [
            pytest.param(
                "newConfidenceUri",
                f"s3://another-bucket/{OBJECT_KEY}/pages/1/textConfidence.json",
                id="confidence-in-another-bucket",
            ),
            pytest.param(
                "newConfidenceUri",
                f"s3://{OUTPUT_BUCKET}/other.pdf/pages/1/textConfidence.json",
                id="confidence-under-another-document",
            ),
            pytest.param(
                "newConfidenceUri",
                f"s3://{OUTPUT_BUCKET}/{OBJECT_KEY}/pages/2/textConfidence.json",
                id="confidence-of-another-page",
            ),
            pytest.param(
                "newConfidenceUri",
                f"s3://{OUTPUT_BUCKET}/{OBJECT_KEY}/pages/1",
                id="confidence-the-page-prefix-itself",
            ),
            pytest.param(
                "newConfidenceUri",
                f"{OUTPUT_BUCKET}/{OBJECT_KEY}/pages/1/textConfidence.json",
                id="confidence-not-an-s3-uri",
            ),
            pytest.param(
                "newTextUri",
                f"s3://another-bucket/{OBJECT_KEY}/pages/1/result.json",
                id="text-in-another-bucket",
            ),
        ],
    )
    def test_a_location_outside_the_pages_own_is_refused(self, env, argument, uri):
        _seed(env)
        with pytest.raises(ValueError, match="^BAD_ARGUMENT: " + argument) as raised:
            _page_edit(env, **{argument: uri})
        # The resolver's 400 refusal, not a processing error.
        assert type(raised.value) is ValueError
        assert getattr(raised.value, "process_changes_refusal", False) is True
        _assert_untouched(env, None)
        assert _stored_confidence_uri(env) is None

    def test_the_pages_own_locations_are_accepted(self, env):
        _seed(env)
        confidence = OWN_PREFIX + "textConfidence-edited.json"
        result = _page_edit(
            env,
            newTextUri=OWN_PREFIX + "result.json",
            newConfidenceUri=confidence,
        )
        _assert_processed(env, result)
        assert _stored_confidence_uri(env) == confidence
