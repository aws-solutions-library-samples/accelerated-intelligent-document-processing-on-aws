# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The per-document AWS clients use ``idp_common.aws_retry``, measured through them.

Each factory is driven through a real botocore client with the transport replaced
(see ``test_botocore_retry_defaults``), so what is asserted is the number of attempts
a throttled call actually gets, not the arguments a mock was called with. The
attempt counts are what ``aws_retry``'s measurements justify: a throttle burst that
the ``legacy`` default rode out still completes inside one call, and a sustained one
reaches the handler as an error ``is_transient_error`` accepts, so the state machine
retries the step instead of failing the document.
"""

from __future__ import annotations

import ast
import io
import pathlib

import boto3
import pytest
import urllib3

from idp_common.aws_retry import DYNAMODB_RETRY_CONFIG, S3_RETRY_CONFIG
from idp_common.utils.transient_errors import is_transient_error
from tests.unit.test_botocore_retry_defaults import (
    _DDB,
    _KEY,
    _json_error,
    _Transport,
    _xml_error,
)

pytestmark = pytest.mark.unit

DDB_ATTEMPTS = DYNAMODB_RETRY_CONFIG.retries["total_max_attempts"]
S3_ATTEMPTS = S3_RETRY_CONFIG.retries["total_max_attempts"]

_PKG = pathlib.Path(__file__).resolve().parents[2] / "idp_common"


def _ok_json():
    return urllib3.HTTPResponse(
        body=io.BytesIO(b"{}"),
        status=200,
        preload_content=False,
        headers={"Content-Type": "application/x-amz-json-1.0", "Content-Length": "2"},
    )


def _ok_s3_body():
    return urllib3.HTTPResponse(
        body=io.BytesIO(b"data"),
        status=200,
        preload_content=False,
        headers={"Content-Length": "4", "ETag": '"e"'},
    )


def _failing_then(fail, n_failures, ok):
    remaining = [n_failures]

    def answer():
        if remaining[0] > 0:
            remaining[0] -= 1
            return fail()
        return ok()

    return answer


def test_the_settings_state_standard_mode_and_their_attempt_counts():
    assert DYNAMODB_RETRY_CONFIG.retries == {
        "mode": "standard",
        "total_max_attempts": 6,
    }
    assert S3_RETRY_CONFIG.retries == {"mode": "standard", "total_max_attempts": 5}


# --- DynamoDB: the tracking-table client and the configuration table ------------


@pytest.fixture
def tracking_table(monkeypatch):
    from idp_common.dynamodb.client import DynamoDBClient

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", _KEY["aws_access_key_id"])
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", _KEY["aws_secret_access_key"])
    return DynamoDBClient(table_name="tracking", region="us-east-1")


@pytest.fixture
def configuration_table(monkeypatch):
    from idp_common.config.configuration_manager import ConfigurationManager

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", _KEY["aws_access_key_id"])
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", _KEY["aws_secret_access_key"])
    monkeypatch.setenv("CONFIGURATION_TABLE_NAME", "configuration")
    return ConfigurationManager(region="us-east-1")


def _throttle():
    return _json_error(_DDB, "ProvisionedThroughputExceededException", 400)


def test_the_tracking_client_survives_a_burst_the_default_would_not(
    monkeypatch, tracking_table
):
    """One fewer throttle than the attempt budget completes inside the call. The
    botocore default (4 attempts) would have raised on the fourth."""
    transport = _Transport(
        monkeypatch, _failing_then(_throttle(), DDB_ATTEMPTS - 1, _ok_json)
    )
    tracking_table.put_item({"PK": "doc#1", "SK": "none"})
    assert transport.sent == DDB_ATTEMPTS
    assert DDB_ATTEMPTS > 4


def test_a_sustained_throttle_on_the_tracking_client_is_transient(
    monkeypatch, tracking_table
):
    transport = _Transport(monkeypatch, _throttle())
    with pytest.raises(Exception) as caught:
        tracking_table.put_item({"PK": "doc#1", "SK": "none"})
    assert transport.sent == DDB_ATTEMPTS
    assert is_transient_error(caught.value), (
        f"{type(caught.value).__name__} from an exhausted tracking-table write is not "
        "classified transient, so the step fails the document instead of retrying"
    )


def test_a_caller_config_reaches_the_tracking_client(monkeypatch):
    """A caller that must finish inside a short Lambda timeout (the workflow
    tracker, #2979) can pass its own timeouts; the default is unchanged."""
    from botocore.config import Config

    from idp_common.dynamodb.service import DocumentDynamoDBService

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", _KEY["aws_access_key_id"])
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", _KEY["aws_secret_access_key"])
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    config = Config(
        read_timeout=5, retries={"mode": "standard", "total_max_attempts": 6}
    )
    service = DocumentDynamoDBService(table_name="tracking", client_config=config)
    built = service.client.dynamodb.meta.client.meta.config
    assert built.read_timeout == 5
    assert built.retries["total_max_attempts"] == 6
    default = DocumentDynamoDBService(table_name="tracking")
    assert default.client.dynamodb.meta.client.meta.config.read_timeout == 60


def test_the_configuration_table_gets_the_same_budget(monkeypatch, configuration_table):
    transport = _Transport(monkeypatch, _throttle())
    with pytest.raises(Exception):
        configuration_table.table.get_item(Key={"Configuration": "Default"})
    assert transport.sent == DDB_ATTEMPTS


# --- S3: the shared client and the configuration-revision store -----------------


def test_the_shared_s3_client_gets_five_attempts(monkeypatch):
    from idp_common import s3 as s3_module

    monkeypatch.setattr(s3_module, "_s3_client", None)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", _KEY["aws_access_key_id"])
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", _KEY["aws_secret_access_key"])
    transport = _Transport(
        monkeypatch,
        _failing_then(_xml_error("SlowDown", 503), S3_ATTEMPTS - 1, _ok_s3_body),
    )
    client = s3_module.get_s3_client()
    assert client.get_object(Bucket="b", Key="k")["Body"].read() == b"data"
    assert transport.sent == S3_ATTEMPTS
    assert S3_ATTEMPTS > 3


def test_the_revision_store_s3_client_gets_five_attempts(monkeypatch):
    from idp_common.config.revisions import ConfigRevisionStore

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", _KEY["aws_access_key_id"])
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", _KEY["aws_secret_access_key"])
    transport = _Transport(monkeypatch, _xml_error("SlowDown", 503))
    store = ConfigRevisionStore(table=None, bucket="b", region="us-east-1")
    with pytest.raises(Exception) as caught:
        store.s3.get_object(Bucket="b", Key="k")
    assert transport.sent == S3_ATTEMPTS
    assert is_transient_error(caught.value)


def test_every_s3_client_models_py_builds_uses_the_s3_settings():
    """``Document`` builds its S3 clients inline in four methods (compress, decompress,
    from_s3, from_s3_event), each needing a different fixture to reach. A source
    assertion covers all four, and a fifth added later; driving each through a fake
    transport was the alternative and would test the same keyword four times."""
    tree = ast.parse((_PKG / "models.py").read_text())
    s3_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "client"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "s3"
    ]
    assert s3_calls, "models.py builds no S3 client; this test no longer applies"
    missing = [
        n.lineno
        for n in s3_calls
        if not any(
            k.arg == "config"
            and isinstance(k.value, ast.Name)
            and k.value.id == "S3_RETRY_CONFIG"
            for k in n.keywords
        )
    ]
    assert not missing, (
        f"models.py builds S3 clients without S3_RETRY_CONFIG at lines {missing}"
    )


def test_a_real_client_built_with_the_settings_reports_standard_mode():
    client = boto3.client("dynamodb", config=DYNAMODB_RETRY_CONFIG, **_KEY)
    assert client.meta.config.retries["mode"] == "standard"


def test_the_throttle_backoff_bound_is_the_one_aws_retry_states():
    """``aws_retry`` states 31 s as the most six DynamoDB attempts can sleep on a
    throttle. Computed here from botocore's own ``ExponentialBackoff`` with the jitter
    pinned at its maximum, so a botocore that changes the base, the cap or the formula
    fails this test rather than leaving the stated bound wrong."""
    from botocore.retries.standard import ExponentialBackoff, RetryContext

    class _Throttled:
        def is_throttling_error_from_context(self, _context):
            return True

    backoff = ExponentialBackoff(
        random=lambda: 1.0, service_name="dynamodb", throttling_detector=_Throttled()
    )
    total = sum(
        backoff.delay_amount(RetryContext(attempt_number=n))
        for n in range(1, DDB_ATTEMPTS)
    )
    assert total == 31.0, (
        f"six attempts can sleep {total}s, not the 31 s aws_retry states"
    )
