# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""idp_common.api_arguments: page tokens and enumerated arguments."""

import base64
from decimal import Decimal

import pytest

from idp_common import api_arguments as aa

pytestmark = pytest.mark.unit

KEY = {"PK": "agent#u@example.com", "SK": "job-1"}


class TestPageTokens:
    def test_a_key_round_trips(self):
        token = aa.encode_page_token(KEY)

        assert aa.decode_page_token(token, attributes=("PK", "SK")) == KEY

    def test_a_numeric_key_value_round_trips_as_a_decimal(self):
        key = {"PK": "p", "Seq": Decimal("42")}

        decoded = aa.decode_page_token(
            aa.encode_page_token(key), attributes=("PK", "Seq"), numeric=("Seq",)
        )

        assert decoded == key and isinstance(decoded["Seq"], Decimal)

    def test_no_key_is_no_token(self):
        assert aa.encode_page_token(None) is None
        assert aa.encode_page_token({}) is None

    @pytest.mark.parametrize(
        "token",
        [
            "",
            None,
            "!!!",
            "e30",  # {} - no version
            "x" * (aa.MAX_PAGE_TOKEN_LENGTH + 1),
            '{"PK": "agent#u@example.com", "SK": "job-1"}',
            "{'PK': 'agent#u@example.com', 'SK': 'job-1'}",
        ],
    )
    def test_a_token_that_does_not_decode_is_refused(self, token):
        with pytest.raises(ValueError, match="^BAD_CURSOR: nextToken is not valid"):
            aa.decode_page_token(token, attributes=("PK", "SK"))

    @pytest.mark.parametrize(
        "key",
        [
            {"PK": "agent#u@example.com"},
            {"PK": "agent#u@example.com", "SK": "job-1", "Extra": "x"},
            {"PK": "agent#other@example.com", "SK": "job-1"},
            {"PK": "agent#u@example.com", "SK": {"N": "NaN"}},
        ],
    )
    def test_a_key_outside_the_listing_is_refused(self, key):
        token = aa._b64encode({"v": 1, "k": key})

        with pytest.raises(ValueError, match="^BAD_CURSOR: nextToken is not valid"):
            aa.decode_page_token(
                token,
                attributes=("PK", "SK"),
                pinned={"PK": "agent#u@example.com"},
            )

    def test_a_deeply_nested_token_is_refused_not_a_recursion_error(self):
        """Under the length cap, nesting alone exhausts the JSON parser's stack."""
        token = base64.urlsafe_b64encode(b"[" * 6000).decode("ascii")
        assert len(token) <= aa.MAX_PAGE_TOKEN_LENGTH

        with pytest.raises(ValueError, match="^BAD_CURSOR: nextToken is not valid"):
            aa.decode_page_token(token, attributes=("PK",))

    @pytest.mark.parametrize(
        "key",
        [
            {"PK": "agent#u@example.com", "SK": {"N": "7"}},  # a number for a string
            {"PK": "agent#u@example.com", "Seq": "7"},  # a string for a number
        ],
    )
    def test_a_value_of_the_wrong_type_is_refused(self, key):
        token = aa._b64encode({"v": 1, "k": key})
        attributes = tuple(key)

        with pytest.raises(ValueError, match="^BAD_CURSOR: nextToken is not valid"):
            aa.decode_page_token(
                token,
                attributes=attributes,
                numeric=("Seq",) if "Seq" in key else (),
            )

    def test_a_numeric_attribute_outside_the_key_is_a_programming_error(self):
        with pytest.raises(ValueError, match="numeric names an attribute"):
            aa.validate_start_key({"PK": "p"}, attributes=("PK",), numeric=("Seq",))

    def test_the_refusal_is_a_plain_valueerror(self):
        """The dispatcher maps a resolver's error to 400 by the class NAME."""
        with pytest.raises(ValueError) as excinfo:
            aa.decode_page_token("!!!", attributes=("PK",))

        assert type(excinfo.value) is ValueError

    def test_a_check_with_no_attributes_is_a_programming_error(self):
        with pytest.raises(ValueError, match="needs the key attributes"):
            aa.validate_start_key({}, attributes=())


class TestOpaqueTokens:
    def test_a_token_round_trips_on_its_own_listing(self):
        token = aa.encode_opaque_token("s3-token", listing="set/input/")

        assert aa.decode_opaque_token(token, listing="set/input/") == "s3-token"

    def test_a_token_from_another_listing_is_refused(self):
        token = aa.encode_opaque_token("s3-token", listing="set/input/")

        with pytest.raises(ValueError, match="^BAD_CURSOR: nextToken is not valid"):
            aa.decode_opaque_token(token, listing="other/input/")

    def test_a_raw_service_token_is_refused(self):
        with pytest.raises(ValueError, match="^BAD_CURSOR: nextToken is not valid"):
            aa.decode_opaque_token("1ueGcxLPRx1Tr", listing="set/input/")


class TestRequireChoice:
    def test_an_allowed_value_is_returned(self):
        assert aa.require_choice("bucketType", "input", ("input", "testset")) == "input"

    @pytest.mark.parametrize("value", ["output", "", None, 1, "INPUT"])
    def test_any_other_value_is_refused_naming_the_choices(self, value):
        with pytest.raises(
            ValueError, match="bucketType must be one of: input, testset"
        ):
            aa.require_choice("bucketType", value, ("testset", "input"))
