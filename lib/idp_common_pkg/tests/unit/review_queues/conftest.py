# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Shared setup for the ``idp_common.review_queues`` suites."""

import os

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")

import boto3
import pytest
from moto import mock_aws

from idp_common import page_tokens

from ._table import REGION, create_review_table


def _page_token_key(monkeypatch) -> str:
    """A moto KMS key that seals page tokens; call inside ``mock_aws()``."""
    arn = boto3.client("kms", region_name=REGION).create_key()["KeyMetadata"]["Arn"]
    monkeypatch.setenv(page_tokens.KEY_ARN_ENV, arn)
    page_tokens.clear_client_cache()
    return arn


@pytest.fixture
def review_table(monkeypatch):
    """A moto HITLTable (the deployed definition); yields its name.

    The region is pinned to the one the table is created in: the stores read
    ``AWS_REGION`` when they build their client, so a value left behind by an
    earlier test on the same xdist worker would send them to an empty region.
    """
    monkeypatch.setenv("AWS_REGION", REGION)
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    with mock_aws():
        _page_token_key(monkeypatch)
        yield create_review_table()
    page_tokens.clear_client_cache()


@pytest.fixture
def page_token_kms(monkeypatch):
    """A moto KMS key for tests that seal page tokens outside ``review_table``."""
    monkeypatch.setenv("AWS_REGION", REGION)
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    with mock_aws():
        yield _page_token_key(monkeypatch)
    page_tokens.clear_client_cache()


@pytest.fixture(autouse=True)
def _fresh_run_record_caches():
    """Routing memoises run-record answers and its table per process; no test
    inherits another's (a table built under one test's moto context, say)."""
    from idp_common.review_queues import routing

    routing.clear_run_record_caches()
    yield
    routing.clear_run_record_caches()
