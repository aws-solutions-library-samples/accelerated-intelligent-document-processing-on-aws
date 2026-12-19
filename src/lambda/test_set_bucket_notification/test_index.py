# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for the TestSetBucketNotification custom-resource Lambda.

S3 permits only ONE conditional bucket-config operation against a bucket at a
time. A CloudFormation rollback tears down TestSetBucketPolicy,
TestSetBucketAutoDeleteG2 and this notification config concurrently, so
PutBucketNotificationConfiguration intermittently returns OperationAborted ("A
conflicting conditional operation is currently in progress").

On 2026-07-27 that happened during a rollback and, because the handler had no
retry and failed hard on Delete, it wedged the whole stack in ROLLBACK_FAILED —
a state needing manual intervention — even though the identical call succeeded
3 minutes later. Two properties are tested here:

  1. Transient conflicts are retried (with backoff) instead of failing.
  2. A Delete never fails the resource, so cleanup can't block a teardown.

The handler's source (index.py beside this file) is exec'd with fakes injected
and exercised directly (same approach as webui_client_oauth_urls/test_index.py).
"""

from __future__ import annotations

import importlib.util
import logging
import sys
import types
from pathlib import Path

import pytest

# Imported for real before _load_handler puts a fake boto3 in sys.modules: the
# handler imports it, and the library behind it needs the real boto3.
import idp_common.utils.log_sanitizer  # noqa: E402,F401

# Imported before the fakes below replace boto3 and botocore in sys.modules, so the
# contract keeps the real ones.
from idp_common.cfn import custom_resource as cr
from idp_common.cfn import testing

pytestmark = pytest.mark.unit

# The handler's own directory: index.py imports its vendored siblings
# (log_sanitizer) by name, as the Lambda runtime's task root provides them.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

_BUCKET = "idp-test-testsetbucket-abc123"
_FN_ARN = "arn:aws:lambda:us-east-1:1:function:TestSetZipExtractor"


def _repo_root() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "template.yaml").is_file() and (parent / "publish.py").is_file():
            return parent
    raise RuntimeError("Could not locate repo root containing template.yaml")


class _ClientError(Exception):
    """Stand-in for botocore.exceptions.ClientError."""

    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class _FakeS3:
    """Fake S3 client that fails a set number of times before succeeding."""

    def __init__(self, fail_codes=None, current=None):
        # fail_codes: list of error codes to raise on successive calls.
        self._fail_codes = list(fail_codes or [])
        self.calls = []
        self.current = dict(current or {})

    def get_bucket_notification_configuration(self, Bucket):  # noqa: N803
        return {"ResponseMetadata": {"HTTPStatusCode": 200}, **self.current}

    def put_bucket_notification_configuration(self, Bucket, NotificationConfiguration):  # noqa: N803
        self.calls.append((Bucket, NotificationConfiguration))
        if self._fail_codes:
            raise _ClientError(self._fail_codes.pop(0))


def _load_handler(fake_s3, monkeypatch=None, status="CREATE_IN_PROGRESS"):
    """Exec the handler's source with fakes injected; responses are recorded."""
    code = (_HERE / "index.py").read_text(encoding="utf-8")
    assert isinstance(code, str) and "def handler" in code

    fake_boto3 = types.ModuleType("boto3")
    fake_boto3.client = lambda name, *a, **k: fake_s3  # noqa: ARG005

    # The handler imports ClientError from botocore.exceptions; make our fake
    # exception the one it catches.
    fake_botocore = types.ModuleType("botocore")
    fake_exceptions = types.ModuleType("botocore.exceptions")
    fake_exceptions.ClientError = _ClientError
    fake_botocore.exceptions = fake_exceptions

    saved = {
        k: sys.modules.get(k) for k in ("boto3", "botocore", "botocore.exceptions")
    }
    sys.modules["boto3"] = fake_boto3
    sys.modules["botocore"] = fake_botocore
    sys.modules["botocore.exceptions"] = fake_exceptions
    try:
        spec = importlib.util.spec_from_file_location(
            "testset_notification_handler", _HERE / "index.py"
        )
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v

    # Never actually sleep through the backoff ladder.
    mod.time = types.SimpleNamespace(sleep=lambda s: None)
    sent = {}
    if monkeypatch is not None:
        harness = testing.Harness(monkeypatch, status)
        handler = mod.handler

        def _handler(event, context):
            result = handler(event, context)
            response = harness.responses[-1]
            sent["status"] = response.status
            sent["reason"] = response.reason
            sent["physical"] = response.physical_id
            return result

        mod.handler = _handler
    return mod, sent


_PROPS = {"BucketName": _BUCKET, "FunctionArn": _FN_ARN}


def _event(request_type, physical_id=None, stack_id=testing.STACK_ID):
    return testing.event(
        request_type,
        _PROPS,
        physical_id=physical_id
        if physical_id is not None or request_type == "Create"
        else "test-stack-TestSetBucketNotificationConfigurationG2",
        logical_id="TestSetBucketNotificationConfigurationG2",
        stack_id=stack_id,
    )


class _Context:
    log_stream_name = "test-stream"


# --------------------------------------------------------------------------- #
# the fix: retry transient S3 bucket-config conflicts
# --------------------------------------------------------------------------- #


def test_operation_aborted_is_retried_until_it_succeeds(monkeypatch):
    """The exact 2026-07-27 failure — must now recover instead of failing."""
    s3 = _FakeS3(fail_codes=["OperationAborted", "OperationAborted"])
    mod, sent = _load_handler(s3, monkeypatch)

    mod.handler(_event("Create"), _Context())

    assert len(s3.calls) == 3  # two conflicts, then success
    assert sent["status"] == "SUCCESS"


def test_create_succeeds_first_try_without_retrying(monkeypatch):
    s3 = _FakeS3()
    mod, sent = _load_handler(s3, monkeypatch)

    mod.handler(_event("Create"), _Context())

    assert len(s3.calls) == 1
    assert sent["status"] == "SUCCESS"


@pytest.mark.parametrize(
    "code",
    [
        "OperationAborted",
        "SlowDown",
        "RequestTimeout",
        "InternalError",
        "ServiceUnavailable",
        "TooManyRequests",
    ],
)
def test_all_transient_codes_are_retried(monkeypatch, code):
    s3 = _FakeS3(fail_codes=[code])
    mod, sent = _load_handler(s3, monkeypatch)

    mod.handler(_event("Create"), _Context())

    assert len(s3.calls) == 2
    assert sent["status"] == "SUCCESS"


def test_non_transient_error_fails_fast_on_create(monkeypatch):
    """AccessDenied is deterministic — retrying it would only waste time."""
    s3 = _FakeS3(fail_codes=["AccessDenied"])
    mod, sent = _load_handler(s3, monkeypatch)

    mod.handler(_event("Create"), _Context())

    assert len(s3.calls) == 1
    assert sent["status"] == "FAILED"
    assert "AccessDenied" in sent["reason"]


def test_retry_ladder_is_bounded(monkeypatch):
    """Persistent conflicts must eventually give up, not spin forever."""
    s3 = _FakeS3(fail_codes=["OperationAborted"] * 50)
    mod, sent = _load_handler(s3, monkeypatch)

    mod.handler(_event("Create"), _Context())

    assert len(s3.calls) == len(mod.RETRY_DELAYS) + 1
    assert sent["status"] == "FAILED"


def test_retry_ladder_fits_in_the_lambda_timeout(monkeypatch):
    """The backoff budget must not exceed the function's configured Timeout.

    Otherwise the Lambda is killed mid-ladder and never answers CloudFormation,
    which hangs the stack for an hour instead of failing fast.
    """
    cfnlint_decode = pytest.importorskip("cfnlint.decode.cfn_yaml")
    template = cfnlint_decode.load(str(_repo_root() / "template.yaml"))
    timeout = int(
        template["Resources"]["TestSetBucketNotificationFunction"]["Properties"][
            "Timeout"
        ]
    )
    mod, _ = _load_handler(_FakeS3(), monkeypatch)
    assert sum(mod.RETRY_DELAYS) < timeout, (
        f"retry ladder ({sum(mod.RETRY_DELAYS)}s) exceeds the Lambda "
        f"Timeout ({timeout}s)"
    )


# --------------------------------------------------------------------------- #
# the fix: a Delete must never block a stack teardown
# --------------------------------------------------------------------------- #


def test_delete_reports_success_even_when_s3_keeps_failing(monkeypatch):
    """This is what turns ROLLBACK_FAILED back into a clean rollback.

    The bucket is DeletionPolicy: Retain, so a leftover notification config on a
    bucket that's going away is harmless — far better than wedging the stack.
    """
    s3 = _FakeS3(fail_codes=["OperationAborted"] * 50)
    mod, sent = _load_handler(s3, monkeypatch, "DELETE_IN_PROGRESS")

    mod.handler(_event("Delete"), _Context())

    assert sent["status"] == "SUCCESS"
    assert "attempted" in sent["reason"].lower()


def test_delete_still_fails_over_to_success_on_hard_errors(monkeypatch):
    s3 = _FakeS3(fail_codes=["AccessDenied"])
    mod, sent = _load_handler(s3, monkeypatch, "DELETE_IN_PROGRESS")

    mod.handler(_event("Delete"), _Context())

    assert sent["status"] == "SUCCESS"


def test_delete_clears_the_notification_config(monkeypatch):
    s3 = _FakeS3()
    mod, sent = _load_handler(s3, monkeypatch, "DELETE_IN_PROGRESS")

    mod.handler(_event("Delete"), _Context())

    assert s3.calls == [(_BUCKET, {})]
    assert sent["status"] == "SUCCESS"


# --------------------------------------------------------------------------- #
# unchanged behavior: the config it writes
# --------------------------------------------------------------------------- #


def test_create_writes_the_expected_zip_suffix_notification(monkeypatch):
    s3 = _FakeS3()
    mod, _ = _load_handler(s3, monkeypatch)

    mod.handler(_event("Create"), _Context())

    bucket, config = s3.calls[0]
    assert bucket == _BUCKET
    lambda_configs = config["LambdaFunctionConfigurations"]
    assert lambda_configs[0]["LambdaFunctionArn"] == _FN_ARN
    assert lambda_configs[0]["Events"] == ["s3:ObjectCreated:*"]
    rules = lambda_configs[0]["Filter"]["Key"]["FilterRules"]
    assert rules == [{"Name": "suffix", "Value": ".zip"}]


def test_update_rewrites_the_config(monkeypatch):
    s3 = _FakeS3()
    mod, sent = _load_handler(s3, monkeypatch)

    mod.handler(_event("Update"), _Context())

    assert len(s3.calls) == 1
    assert "LambdaFunctionConfigurations" in s3.calls[0][1]
    assert sent["status"] == "SUCCESS"


# --------------------------------------------------------------------------- #
# the custom-resource contract: adoption, and the Delete table
# --------------------------------------------------------------------------- #

_DESIRED = {
    "LambdaFunctionConfigurations": [
        {
            "Id": "TestSetZipExtractor",
            "LambdaFunctionArn": _FN_ARN,
            "Events": ["s3:ObjectCreated:*"],
            "Filter": {"Key": {"FilterRules": [{"Name": "suffix", "Value": ".zip"}]}},
        }
    ]
}
_OLD = {
    "LambdaFunctionConfigurations": [
        dict(_DESIRED["LambdaFunctionConfigurations"][0], LambdaFunctionArn="arn:old")
    ]
}


def test_create_adopts_a_configuration_already_in_place(monkeypatch):
    s3 = _FakeS3(current=_DESIRED)
    mod, sent = _load_handler(s3, monkeypatch)
    mod.handler(_event("Create"), _Context())
    assert s3.calls == []
    assert cr.split_physical_id(sent["physical"])[1] == {"adopted": True}


def test_create_records_the_previous_configuration(monkeypatch):
    s3 = _FakeS3(current=_OLD)
    mod, sent = _load_handler(s3, monkeypatch)
    mod.handler(_event("Create"), _Context())
    assert s3.calls == [(_BUCKET, _DESIRED)]
    assert cr.split_physical_id(sent["physical"])[1] == {"previous": _OLD}


def test_a_previous_configuration_too_large_to_record_is_left_alone(monkeypatch):
    big = {
        "LambdaFunctionConfigurations": [
            dict(_OLD["LambdaFunctionConfigurations"][0], Id=f"id-{i}" * 20)
            for i in range(20)
        ]
    }
    s3 = _FakeS3(current=big)
    mod, sent = _load_handler(s3, monkeypatch)
    mod.handler(_event("Create"), _Context())
    record = cr.split_physical_id(sent["physical"])[1]
    assert "previous" not in record
    s3.calls.clear()
    mod2, sent2 = _load_handler(
        s3, monkeypatch, "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS"
    )
    mod2.handler(_event("Delete", physical_id=sent["physical"]), _Context())
    assert s3.calls == []
    assert sent2["status"] == "SUCCESS"


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "created"])
def test_delete_follows_the_table(monkeypatch, row, adopted):
    status, stack_id, kind = row
    s3 = _FakeS3(current=_DESIRED)
    mod, sent = _load_handler(s3, monkeypatch, status)
    pid = cr.physical_id_with(
        "test-stack-R",
        adopted=adopted,
        companion=None if adopted else {"previous": _OLD},
    )
    mod.handler(_event("Delete", physical_id=pid, stack_id=stack_id), _Context())
    assert sent["status"] == "SUCCESS"
    action = testing.expected_action(
        kind, adopted, cr.DeleteAction.DESTROY_UNLESS_RENAMED
    )
    expected = {
        cr.DeleteAction.DESTROY: [(_BUCKET, {})],
        cr.DeleteAction.REMOVE_CREATED: [(_BUCKET, _OLD)],
        cr.DeleteAction.KEEP: [],
    }[action]
    assert s3.calls == expected, (kind, adopted, action)


def test_the_rollback_delete_restores_rather_than_empties(monkeypatch):
    """Emptying would leave the rolled-back stack with no zip-extraction trigger."""
    s3 = _FakeS3(current=_DESIRED)
    mod, _sent = _load_handler(
        s3, monkeypatch, "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS"
    )
    pid = cr.physical_id_with("p", companion={"previous": _OLD})
    mod.handler(_event("Delete", physical_id=pid), _Context())
    assert s3.calls == [(_BUCKET, _OLD)]


def test_the_cleanup_delete_of_a_renamed_resource_keeps_the_trigger(monkeypatch):
    """What the old code did: it emptied the successor's trigger."""
    s3 = _FakeS3(current=_DESIRED)
    mod, _sent = _load_handler(s3, monkeypatch, "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS")
    mod.handler(_event("Delete", physical_id="old"), _Context())
    assert s3.calls == []


# --------------------------------------------------------------------------- #
# the template-level half of the fix: serialize the bucket-config writes
# --------------------------------------------------------------------------- #


def test_notification_resource_depends_on_the_bucket_policy(monkeypatch):
    """Ordering the two conditional writes removes the race at the source."""
    cfnlint_decode = pytest.importorskip("cfnlint.decode.cfn_yaml")
    template = cfnlint_decode.load(str(_repo_root() / "template.yaml"))
    depends = template["Resources"]["TestSetBucketNotificationConfigurationG2"][
        "DependsOn"
    ]
    assert "TestSetBucketPolicy" in [str(d) for d in depends]


@pytest.mark.parametrize(
    "resources,cleanup", testing.CLEANUP_ROWS, ids=lambda v: getattr(v, "value", None)
)
def test_a_cleanup_delete_clears_the_trigger_only_when_the_resource_is_gone(
    monkeypatch, resources, cleanup
):
    s3 = _FakeS3(current=_DESIRED)
    mod, sent = _load_handler(s3, monkeypatch, "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS")
    monkeypatch.setattr(cr, "classify_cleanup", lambda _event: cleanup)
    mod.handler(_event("Delete", physical_id="test-stack-R"), _Context())
    assert sent["status"] == "SUCCESS"
    action = testing.expected_action(
        cr.DeleteKind.UPDATE_CLEANUP,
        False,
        cr.DeleteAction.DESTROY_UNLESS_RENAMED,
        cleanup,
    )
    assert s3.calls == ([(_BUCKET, {})] if action is cr.DeleteAction.DESTROY else []), (
        cleanup
    )


def test_a_restore_that_fails_still_lets_the_rollback_finish(monkeypatch):
    """A rollback must complete: a hard error while putting the previous
    configuration back is logged and answered with success."""
    s3 = _FakeS3(fail_codes=["AccessDenied"] * 10, current=_DESIRED)
    mod, sent = _load_handler(
        s3, monkeypatch, "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS"
    )
    pid = cr.physical_id_with("p", companion={"previous": _OLD})
    mod.handler(_event("Delete", physical_id=pid), _Context())
    assert sent["status"] == "SUCCESS"
    assert s3.calls and s3.calls[0] == (_BUCKET, _OLD)


@pytest.fixture
def root_level():
    root = logging.getLogger()
    before = root.level
    yield root
    root.setLevel(before)


@pytest.mark.parametrize(
    "value, expected",
    [("WARN", logging.WARNING), ("DEBUG", logging.DEBUG), (None, logging.INFO)],
)
def test_the_log_level_comes_from_log_level(monkeypatch, root_level, value, expected):
    """The function's LogLevel parameter, not a hardcoded INFO."""
    if value is None:
        monkeypatch.delenv("LOG_LEVEL", raising=False)
    else:
        monkeypatch.setenv("LOG_LEVEL", value)
    _load_handler(_FakeS3())

    assert root_level.level == expected
