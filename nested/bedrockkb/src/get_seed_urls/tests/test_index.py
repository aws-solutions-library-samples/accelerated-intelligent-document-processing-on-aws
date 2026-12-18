# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The ``Custom::GetSeedUrls`` handler: its output and the response it sends."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

HERE = Path(__file__).resolve().parents[1]


@pytest.fixture
def index(monkeypatch):
    monkeypatch.syspath_prepend(str(HERE))
    spec = importlib.util.spec_from_file_location("_kb_seed_urls", HERE / "index.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_seed_urls_split_on_commas_and_strip(index):
    assert index.seed_urls(
        {"WebCrawlerURLs": "https://a.example/, https://b.example/x ,https://c"}
    ) == [
        {"Url": "https://a.example/"},
        {"Url": "https://b.example/x"},
        {"Url": "https://c"},
    ]


def test_an_absent_property_gives_one_empty_url(index):
    # The inline code this replaces did the same; the template passes the
    # parameter whenever the web data source exists.
    assert index.seed_urls({}) == [{"Url": ""}]


@pytest.mark.parametrize(
    ("physical_id", "expected"),
    [(None, "IDP-KB-GetSeedUrls"), ("kept-id", "kept-id")],
)
def test_the_response_is_success_with_a_stable_physical_id(
    index, monkeypatch, physical_id, expected
):
    event = {
        "RequestType": "Update" if physical_id else "Create",
        "StackId": "arn:aws:cloudformation:us-east-1:123456789012:stack/IDP-KB/guid",
        "LogicalResourceId": "GetSeedUrls",
        "ResourceProperties": {"WebCrawlerURLs": "https://a.example/"},
    }
    if physical_id:
        event["PhysicalResourceId"] = physical_id
    sent = []
    monkeypatch.setattr(index.cfnresponse, "send", lambda *a, **k: sent.append((a, k)))
    index.handler(event, None)

    ((args, kwargs),) = sent
    assert args[2] == index.cfnresponse.SUCCESS
    assert args[3] == {"SeedUrls": [{"Url": "https://a.example/"}]}
    assert kwargs["physicalResourceId"] == expected
