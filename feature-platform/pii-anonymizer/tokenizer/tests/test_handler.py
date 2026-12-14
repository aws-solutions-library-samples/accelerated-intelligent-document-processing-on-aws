# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The Lambda entry point routes each hook point to its service function."""

from __future__ import annotations

import importlib

import pytest

pytestmark = pytest.mark.unit


@pytest.fixture
def handler(monkeypatch):
    monkeypatch.setenv("VAULT_TABLE_NAME", "vault")
    monkeypatch.setenv("CONFIGURATION_TABLE_NAME", "config")
    monkeypatch.setenv("WORKING_BUCKET", "working")
    monkeypatch.setenv("OUTPUT_BUCKET", "output")
    monkeypatch.setenv("RESTRICTED_BUCKET", "restricted")
    monkeypatch.setenv("RETENTION_DAYS", "7")
    module = importlib.import_module("handler")
    return importlib.reload(module)


class _Context:
    invoked_function_arn = "arn:aws:lambda:us-east-1:111122223333:function:tok"


@pytest.mark.parametrize(
    "point, target",
    [
        ("preprocessing", "run_preprocessing"),
        ("postOcr", "run_post_ocr"),
        ("postprocessing", "run_postprocessing"),
    ],
)
def test_each_hook_point_reaches_its_service_function(
    handler, monkeypatch, point, target
):
    seen = {}

    def _record(event, clients, third):
        seen.update(event=event, clients=clients, third=third)
        return {"ran": target}

    monkeypatch.setattr(handler, target, _record)
    assert handler.lambda_handler({"hookPoint": point}, _Context()) == {"ran": target}
    assert seen["clients"].config_table is not None
    if point == "preprocessing":
        assert seen["third"] == _Context.invoked_function_arn
    else:
        assert seen["third"].restricted == "restricted"
        assert seen["third"].retention_days == 7


def test_an_unknown_hook_point_raises(handler):
    with pytest.raises(ValueError, match="postClassification"):
        handler.lambda_handler({"hookPoint": "postClassification"}, _Context())
