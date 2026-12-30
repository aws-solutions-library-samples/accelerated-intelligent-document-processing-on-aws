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

    def get_remaining_time_in_millis(self) -> int:
        return 600_000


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

    def _record(event, clients, third, **kwargs):
        seen.update(event=event, clients=clients, third=third, kwargs=kwargs)
        return {"ran": target}

    monkeypatch.setattr(handler, target, _record)
    assert handler.lambda_handler({"hookPoint": point}, _Context()) == {"ran": target}
    assert seen["clients"].config_table is not None
    if point == "preprocessing":
        assert seen["third"] == _Context.invoked_function_arn
    else:
        assert seen["third"].restricted == "restricted"
        assert seen["third"].retention_days == 7
    if point == "postOcr":
        # The tokenizer reads the time left, so it can stop and clean up before
        # the Lambda timeout.
        assert list(seen["kwargs"]) == ["remaining_ms"]
        assert seen["kwargs"]["remaining_ms"]() == 600_000
    else:
        assert seen["kwargs"] == {}


def test_an_unknown_hook_point_raises(handler):
    with pytest.raises(ValueError, match="postClassification"):
        handler.lambda_handler({"hookPoint": "postClassification"}, _Context())


def test_original_page_urls_are_signed_with_sigv4(handler):
    """S3 refuses a SigV2 URL for a KMS-encrypted object, which the originals are."""
    client = handler._presign_s3
    assert client.meta.config.signature_version == "s3v4"
    assert client.meta.region_name == "us-east-1"
    url = client.generate_presigned_url(
        "get_object",
        Params={"Bucket": "restricted", "Key": "originals/d/pages/1/image.jpg"},
        ExpiresIn=60,
    )
    assert "X-Amz-Algorithm=AWS4-HMAC-SHA256" in url


def test_the_reveal_action_signs_with_the_sigv4_client(handler, monkeypatch):
    seen = {}
    monkeypatch.setenv("REVEAL_AUDIT_TABLE_NAME", "audit")
    monkeypatch.setattr(
        handler.review,
        "reveal",
        lambda event, **kw: seen.update(kw) or {"status": "ok"},
    )
    handler.lambda_handler({"action": "reveal"}, _Context())
    assert seen["s3"] is handler._presign_s3


def test_the_tokenize_action_reaches_protect_edits(handler, monkeypatch):
    seen = {}
    monkeypatch.setenv("REVEAL_AUDIT_TABLE_NAME", "audit")
    monkeypatch.setattr(
        handler.review,
        "protect_edits",
        lambda event, **kw: seen.update(kw) or {"tokens": []},
    )
    assert handler.lambda_handler({"action": "tokenize"}, _Context()) == {"tokens": []}
    assert seen["retention_days"] == 7


def test_an_unknown_action_raises(handler, monkeypatch):
    monkeypatch.setenv("REVEAL_AUDIT_TABLE_NAME", "audit")
    with pytest.raises(ValueError, match="no action 'export'"):
        handler.lambda_handler({"action": "export"}, _Context())
