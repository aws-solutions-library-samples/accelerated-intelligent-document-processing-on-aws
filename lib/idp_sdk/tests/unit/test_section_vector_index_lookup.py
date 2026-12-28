# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""How a delete finds the section vector index (#2176).

A host resolved through CloudFormation carries it in the resources (``""`` when it
has none). One resolved through its Parameter Store contract leaves the key out, and
only then are the stack's outputs asked; a host with no stack answers ``None``.
"""

from unittest.mock import MagicMock, patch

import pytest

from idp_sdk._core.stack_info import StackInfo
from idp_sdk.operations.document import _section_vector_index
from idp_sdk.operations.stack import StackOperation

pytestmark = pytest.mark.unit

ARN = "arn:aws:s3vectors:us-west-2:123456789012:bucket/b/index/sections"


def _info(outputs=None, error=None):
    info = StackInfo.__new__(StackInfo)
    info.stack_name = "IDP-test"
    info._resources_cache = None
    info._outputs_cache = None
    info._get_stack_outputs = MagicMock(
        side_effect=error, return_value=outputs if error is None else None
    )
    return info


def test_a_known_index_is_returned_without_a_call():
    info = _info()
    info._resources_cache = {"SectionVectorIndex": ARN}
    assert info.section_vector_index() == ARN
    info._get_stack_outputs.assert_not_called()


def test_otherwise_the_stack_outputs_are_read():
    assert _info({"SectionVectorIndexArn": ARN}).section_vector_index() == ARN
    assert _info({}).section_vector_index() == ""


def test_a_missing_stack_or_denied_read_answers_empty():
    assert _info(error=RuntimeError("Stack not found")).section_vector_index() == ""


def test_resources_from_cloudformation_are_used_as_they_are():
    with patch("idp_sdk._core.stack_info.StackInfo") as stack_info:
        assert _section_vector_index({"SectionVectorIndex": ARN}, "s", "r") == ARN
        assert _section_vector_index({"SectionVectorIndex": ""}, "s", "r") is None
    stack_info.assert_not_called()


def test_a_contract_host_asks_the_stack():
    with patch("idp_sdk._core.stack_info.StackInfo") as stack_info:
        stack_info.return_value.section_vector_index.return_value = ARN
        assert _section_vector_index({}, "s", "r") == ARN
        stack_info.return_value.section_vector_index.return_value = ""
        assert _section_vector_index({}, "s", "r") is None


def test_the_public_operation():
    client = MagicMock()
    client._require_stack.return_value = "IDP-test"
    client._get_stack_resources.return_value = {"SectionVectorIndex": ARN}
    assert StackOperation(client).section_vector_index() == ARN
