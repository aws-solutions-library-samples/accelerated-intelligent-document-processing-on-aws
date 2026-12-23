# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The shared key rules, exercised through this function's own copy of `s3_targets`.

The copy is byte-identical to `idp_common/s3_targets.py` (pinned by
`scripts/tests/test_s3_targets_vendored.py`), and the canonical module's tests cover
the rules in full. These run the rules this resolver imports from its copy — the
media-type parse and the canonical-segment check — and the write-side helpers the
copy carries, so the module the deployed function loads is the one under test.
"""

import logging

import pytest
import s3_targets

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("value", "parsed"),
    [
        ("application/pdf", "application/pdf"),
        ("Text/Plain; charset=utf-8", "text/plain"),
        ("text/html,", None),
        ("", None),
        (None, None),
    ],
)
def test_media_type(value, parsed):
    assert s3_targets.media_type(value) == parsed


@pytest.mark.parametrize(
    ("key", "non_canonical"),
    [("a/b.pdf", False), ("a//b.pdf", True), ("./a", True), ("a/..", True)],
)
def test_non_canonical_segment(key, non_canonical):
    assert s3_targets.non_canonical_segment(key) is non_canonical


@pytest.mark.parametrize("name", ["a/b", "..", "a\\b", "x\x00", ""])
def test_assert_object_name_refuses_a_non_name(name):
    with pytest.raises(ValueError):
        s3_targets.assert_object_name(name)


def test_assert_object_name_accepts_a_file_name():
    s3_targets.assert_object_name("invoice.pdf")


@pytest.mark.parametrize("key", ["a/../b", "a\\b", "", "a/\x01"])
def test_assert_relative_key_refuses_a_non_canonical_key(key):
    with pytest.raises(ValueError):
        s3_targets.assert_relative_key(key)


def test_assert_relative_key_accepts_a_canonical_key():
    s3_targets.assert_relative_key("doc.pdf/sections/1/result.json")


def test_assert_destination_bucket():
    env = {"INPUT_BUCKET": "in", "CONFIGURATION_BUCKET": "cfg"}
    s3_targets.assert_destination_bucket("in", ("INPUT_BUCKET",), env)
    with pytest.raises(s3_targets.ResourceAccessDenied):
        s3_targets.assert_destination_bucket(
            "cfg", ("INPUT_BUCKET",), env, logger=logging.getLogger(__name__)
        )
