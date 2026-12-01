# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The text a resolver's result may carry for an exception it caught.

A resolver that reports a failure in its result (HTTP 200) bypasses the
dispatcher's own handling of unexpected errors, so these helpers are where an AWS
error's text — which names the assumed role, the account and the resource — is
kept out of the response and logged under a request id instead.
"""

import logging
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from idp_common.api_adapter import (
    INTERNAL_ERROR_MESSAGE,
    caller_error_text,
    caller_safe_error_message,
    caller_safe_error_summary,
)
from idp_common.dynamodb.client import DynamoDBError

pytestmark = pytest.mark.unit

ROLE = "arn:aws:sts::123456789012:assumed-role/IDP-ResolverRole/session"


def _access_denied():
    return ClientError(
        {"Error": {"Code": "AccessDeniedException", "Message": f"User: {ROLE}"}},
        "Query",
    )


class TestCallerSafeErrorMessage:
    def test_the_message_is_generic_and_carries_the_request_id(self, caplog):
        context = MagicMock(aws_request_id="req-9")

        with caplog.at_level(logging.ERROR):
            message = caller_safe_error_message(
                _access_denied(), operation="op", context=context
            )

        assert message == INTERNAL_ERROR_MESSAGE.format(request_id="req-9")
        assert ROLE not in message
        logged = [r for r in caplog.records if "req-9" in r.getMessage()]
        assert logged and ROLE in logged[0].getMessage()
        assert logged[0].exc_info is not None

    def test_without_a_context_the_logged_id_is_the_returned_one(self, caplog):
        with caplog.at_level(logging.ERROR):
            message = caller_safe_error_message(RuntimeError("x"), operation="op")

        request_id = message.rsplit(" ", 1)[-1]
        assert any(request_id in r.getMessage() for r in caplog.records)


class TestCallerSafeErrorSummary:
    def test_an_aws_error_is_described_by_its_code(self):
        summary = caller_safe_error_summary(_access_denied())

        assert summary == "an AWS call returned AccessDeniedException"

    def test_a_wrapped_dynamodb_error_is_described_by_its_code(self):
        error = DynamoDBError(
            f"User: {ROLE}", error_code="ProvisionedThroughputExceededException"
        )

        assert "ProvisionedThroughputExceededException" in caller_safe_error_summary(
            error
        )
        assert ROLE not in caller_safe_error_summary(error)

    def test_anything_else_is_described_by_its_class(self):
        assert caller_safe_error_summary(KeyError(ROLE)) == "an unexpected KeyError"


class TestCallerErrorText:
    def test_a_validation_message_is_kept(self):
        message = "Routing table 'x' names an unknown queue"

        assert caller_error_text(ValueError(message), operation="op") == message

    def test_an_unexpected_error_is_not(self):
        text = caller_error_text(_access_denied(), operation="op")

        assert ROLE not in text
        assert text.startswith("An unexpected server error occurred.")
