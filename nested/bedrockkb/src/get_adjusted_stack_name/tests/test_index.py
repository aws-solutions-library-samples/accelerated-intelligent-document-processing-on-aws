# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The ``Custom::GetLowercase`` handler: its output and the response it sends."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from idp_common.cfn import custom_resource as cr
from idp_common.cfn import testing

pytestmark = pytest.mark.unit

HERE = Path(__file__).resolve().parents[1]


@pytest.fixture
def index(monkeypatch):
    monkeypatch.syspath_prepend(str(HERE))
    spec = importlib.util.spec_from_file_location("_kb_lowercase", HERE / "index.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _event(properties, physical_id=None):
    event = {
        "RequestType": "Update" if physical_id else "Create",
        "StackId": "arn:aws:cloudformation:us-east-1:123456789012:stack/IDP-KB/guid",
        "LogicalResourceId": "AdjustedStackName",
        "ResourceProperties": properties,
    }
    if physical_id:
        event["PhysicalResourceId"] = physical_id
    return event


@pytest.mark.parametrize(
    ("properties", "expected"),
    [
        (
            {"InputString": "IDP1-DOCUMENTKB-1LSEGJJKD4T8Y-AND-MORE"},
            "idp1-documentkb-1lsegjjkd4t8y-an",
        ),
        ({"InputString": "Short"}, "short"),
        ({}, ""),
        (
            {"InputString": "IDP1-KB-s3-vectors", "ExactS3VectorBucketName": "true"},
            "idp1-kb-s3-vectors",
        ),
        (
            {"InputString": "A--B-s3-vectors", "ExactS3VectorBucketName": "true"},
            "not_derivable",
        ),
        (
            {"InputString": "X" * 80, "ExactS3VectorBucketName": "true"},
            "x" * 80,
        ),
    ],
)
def test_lowercase(index, properties, expected):
    assert index.lowercase(properties) == expected


@pytest.mark.parametrize(
    ("physical_id", "expected"),
    [(None, "IDP-KB-AdjustedStackName"), ("kept-id", "kept-id")],
)
def test_the_response_is_success_with_a_stable_physical_id(
    index, monkeypatch, physical_id, expected
):
    event = _event({"InputString": "Stack"}, physical_id)
    event["ResponseURL"] = "https://example.invalid/r"
    event["RequestId"] = "r"
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    response = harness.invoke(index.handler, event)

    assert response.status == cr.SUCCESS
    assert response.data == {"OutputString": "stack"}
    assert response.physical_id == expected


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
def test_a_delete_removes_nothing_and_reads_no_status(index, monkeypatch, row):
    status, stack_id, _kind = row
    harness = testing.Harness(monkeypatch, status)
    response = harness.invoke(
        index.handler, testing.event("Delete", physical_id="p", stack_id=stack_id)
    )
    assert response.status == cr.SUCCESS and response.physical_id == "p"
    assert harness.status_reads == 0
