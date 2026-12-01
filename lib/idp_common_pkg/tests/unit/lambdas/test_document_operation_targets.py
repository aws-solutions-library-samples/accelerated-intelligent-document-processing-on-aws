# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""copyToBaseline and deleteDocument act only on a tracked document they name.

Both resolvers are loaded for real against moto tables and buckets. Each case
asserts what reached storage, not only the response: which objects were copied,
which tracking attributes were written, and whether the delete was called.
"""

from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

from idp_common.api_adapter import ResourceNotFound
from tests.unit import scope_tables as st
from tests.unit.lambdas._lambda_loader import load_lambda

ADMIN = st.claims("admin@example.com", "Admin")
DOC = "batch/a"


def _ev(arguments, claims=ADMIN):
    return {"arguments": arguments, "identity": {"claims": claims}}


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")  # nosec B105
    monkeypatch.setenv("USERS_TABLE_NAME", st.USERS)
    monkeypatch.setenv("TRACKING_TABLE", st.TRACKING)
    monkeypatch.setenv("TRACKING_TABLE_NAME", st.TRACKING)
    monkeypatch.setenv("INPUT_BUCKET", "in-bucket")
    monkeypatch.setenv("OUTPUT_BUCKET", "out-bucket")
    monkeypatch.setenv("EVALUATION_BASELINE_BUCKET", "baseline")
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "copy-fn")
    monkeypatch.delenv("TENANT_ISOLATION_MODE", raising=False)
    monkeypatch.delenv("HITL_TABLE_NAME", raising=False)
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        _, tracking = st.make_tables(ddb)
        s3 = boto3.client("s3", region_name="us-east-1")
        for bucket in ("in-bucket", "out-bucket", "baseline"):
            s3.create_bucket(Bucket=bucket)
        yield ddb, tracking, s3


def _put_document(tracking, key, **attributes):
    tracking.put_item(
        Item={"PK": f"doc#{key}", "SK": "none", "ObjectKey": key, **attributes}
    )


def _row(tracking, key):
    return tracking.get_item(Key={"PK": f"doc#{key}", "SK": "none"}).get("Item")


def _keys(s3, bucket):
    return {o["Key"] for o in s3.list_objects_v2(Bucket=bucket).get("Contents", [])}


def _copy_module(monkeypatch):
    mod = load_lambda(
        "targets_copy_to_baseline_index",
        "nested/api-resolvers/src/lambda/copy_to_baseline_resolver",
    )
    mod._user_scope_cache.clear()
    invoke = MagicMock(return_value={"StatusCode": 202})
    monkeypatch.setattr(
        mod.boto3, "client", _client_with_lambda(mod.boto3.client, invoke)
    )
    return mod, invoke


def _client_with_lambda(real_client, invoke):
    def client(name, *args, **kwargs):
        if name == "lambda":
            fake = MagicMock()
            fake.invoke = invoke
            return fake
        return real_client(name, *args, **kwargs)

    return client


def _context():
    context = MagicMock()
    context.get_remaining_time_in_millis.return_value = 60000
    return context


@pytest.mark.unit
class TestCopyToBaseline:
    def test_untracked_key_is_not_found_and_writes_nothing(self, env, monkeypatch):
        _, tracking, s3 = env
        s3.put_object(
            Bucket="out-bucket", Key="untracked/summary/fulltext.txt", Body=b"x"
        )
        mod, invoke = _copy_module(monkeypatch)

        with pytest.raises(ResourceNotFound):
            mod.handler(_ev({"objectKey": "untracked"}), _context())

        assert _row(tracking, "untracked") is None
        invoke.assert_not_called()

    def test_short_prefix_of_tracked_documents_is_not_found(self, env, monkeypatch):
        _, tracking, _ = env
        _put_document(tracking, DOC, ObjectStatus="COMPLETED")
        mod, invoke = _copy_module(monkeypatch)

        with pytest.raises(ResourceNotFound):
            mod.handler(_ev({"objectKey": "batch"}), _context())
        invoke.assert_not_called()

    def test_running_document_is_refused_and_keeps_its_status(self, env, monkeypatch):
        _, tracking, _ = env
        _put_document(
            tracking, DOC, ObjectStatus="EXTRACTING", WorkflowStatus="RUNNING"
        )
        mod, invoke = _copy_module(monkeypatch)

        with pytest.raises(ValueError, match="still processing"):
            mod.handler(_ev({"objectKey": DOC}), _context())

        row = _row(tracking, DOC)
        assert row["ObjectStatus"] == "EXTRACTING"
        assert row["WorkflowStatus"] == "RUNNING"
        assert "EvaluationStatus" not in row
        invoke.assert_not_called()

    @pytest.mark.parametrize(
        "attributes",
        [{"TestSetId": "set-1"}, {"SubmissionSource": "test-studio"}, {}],
        ids=["test-set-id", "submission-source", "run-record"],
    )
    def test_test_run_document_is_refused(self, env, monkeypatch, attributes):
        _, tracking, _ = env
        key = "set-1-20260101-000000/doc.pdf"
        _put_document(tracking, key, ObjectStatus="COMPLETED", **attributes)
        tracking.put_item(
            Item={"PK": "testrun#set-1-20260101-000000", "SK": "metadata"}
        )
        mod, invoke = _copy_module(monkeypatch)

        with pytest.raises(ValueError, match="Test Studio"):
            mod.handler(_ev({"objectKey": key}), _context())
        invoke.assert_not_called()

    def test_a_run_starting_after_the_read_stops_the_copy(self, env, monkeypatch):
        # The read saw a finished document; by the write a run has started. The
        # conditional write is what decides, so nothing is marked or invoked.
        _, tracking, _ = env
        _put_document(tracking, DOC, ObjectStatus="OCR")
        mod, invoke = _copy_module(monkeypatch)
        monkeypatch.setattr(
            mod, "_tracked_document", lambda key: {"ObjectStatus": "COMPLETED"}
        )

        with pytest.raises(ValueError, match="started processing"):
            mod.handler(_ev({"objectKey": DOC}), _context())

        assert "EvaluationStatus" not in _row(tracking, DOC)
        invoke.assert_not_called()

    def test_start_writes_only_the_evaluation_status(self, env, monkeypatch):
        _, tracking, _ = env
        _put_document(tracking, DOC, ObjectStatus="FAILED", WorkflowStatus="FAILED")
        mod, invoke = _copy_module(monkeypatch)

        result = mod.handler(_ev({"objectKey": DOC}), _context())

        assert result["success"] is True
        row = _row(tracking, DOC)
        assert row["EvaluationStatus"] == "BASELINE_COPYING"
        assert row["ObjectStatus"] == "FAILED"
        assert row["WorkflowStatus"] == "FAILED"
        invoke.assert_called_once()
        assert '"object_key": "batch/a"' in invoke.call_args.kwargs["Payload"]

    def test_async_copy_takes_only_the_documents_own_outputs(self, env, monkeypatch):
        _, tracking, s3 = env
        _put_document(tracking, DOC, ObjectStatus="COMPLETED")
        s3.put_object(Bucket="in-bucket", Key=DOC, Body=b"doc")
        s3.put_object(Bucket="in-bucket", Key=f"{DOC}/b.pdf", Body=b"doc")
        own = {f"{DOC}/sections/1/result.json", f"{DOC}/summary/fulltext.txt"}
        others = {
            f"{DOC}/b.pdf/sections/1/result.json",
            "batch/a.bak/sections/1/result.json",
        }
        for key in own | others:
            s3.put_object(Bucket="out-bucket", Key=key, Body=b"{}")
        mod, _ = _copy_module(monkeypatch)

        # Buckets in the event are not used: the function's environment decides.
        result = mod.handler(
            {
                "async_operation": "copy_files",
                "object_key": DOC,
                "source_bucket": "in-bucket",
                "destination_bucket": "in-bucket",
            },
            _context(),
        )

        assert result["success"] is True
        assert _keys(s3, "baseline") == own
        assert _row(tracking, DOC)["EvaluationStatus"] == "BASELINE_AVAILABLE"
        assert _row(tracking, DOC)["ObjectStatus"] == "COMPLETED"

    def test_async_copy_without_an_input_bucket_copies_nothing(self, env, monkeypatch):
        _, tracking, s3 = env
        _put_document(tracking, DOC, ObjectStatus="COMPLETED")
        s3.put_object(Bucket="out-bucket", Key=f"{DOC}/summary/x.txt", Body=b"{}")
        mod, _ = _copy_module(monkeypatch)
        monkeypatch.delenv("INPUT_BUCKET")

        result = mod.handler(
            {"async_operation": "copy_files", "object_key": DOC}, _context()
        )

        assert result["success"] is False
        assert _keys(s3, "baseline") == set()
        assert _row(tracking, DOC)["EvaluationStatus"] == "BASELINE_ERROR"

    def test_async_status_write_does_not_create_a_row(self, env, monkeypatch):
        _, tracking, _ = env
        mod, _ = _copy_module(monkeypatch)

        mod.handler({"async_operation": "copy_files", "object_key": "gone"}, _context())

        assert _row(tracking, "gone") is None


@pytest.mark.unit
def test_copyable_statuses_match_the_ui_gate(env):
    """The resolver gates on the same status list the document page does (the page
    also disables the action for a past version, a queued review and a copy in
    flight, which the resolver does not check)."""
    import re

    from tests.unit.lambdas._lambda_loader import REPO_ROOT

    source = (
        REPO_ROOT / "src/ui/src/components/edit-screen/document-edit-status.ts"
    ).read_text()
    match = re.search(r"EDITABLE_STATUSES[^=]*=\s*\[([^\]]*)\]", source)
    assert match, "EDITABLE_STATUSES not found in the UI source"
    ui = set(re.findall(r"'([A-Z_]+)'", match.group(1)))
    assert ui, "EDITABLE_STATUSES parsed as empty"

    mod = load_lambda(
        "targets_copy_to_baseline_index",
        "nested/api-resolvers/src/lambda/copy_to_baseline_resolver",
    )
    assert set(mod.COPYABLE_STATUSES) == ui


@pytest.mark.unit
class TestDeleteDocument:
    def _module(self, ddb, monkeypatch):
        mod = load_lambda(
            "targets_delete_document_index",
            "nested/api-resolvers/src/lambda/delete_document_resolver",
        )
        mod.dynamodb = ddb
        mod._user_scope_cache.clear()
        deleted = MagicMock(return_value={"success": True})
        monkeypatch.setattr(mod, "delete_single_document", deleted)
        return mod, deleted

    def test_untracked_key_is_not_deleted_for_an_admin(self, env, monkeypatch):
        ddb, _, _ = env
        mod, deleted = self._module(ddb, monkeypatch)

        with pytest.raises(ResourceNotFound, match="batch"):
            mod.handler(_ev({"objectKeys": ["batch"]}), None)
        deleted.assert_not_called()

    def test_tracked_keys_are_still_deleted_beside_an_untracked_one(
        self, env, monkeypatch
    ):
        ddb, tracking, _ = env
        _put_document(tracking, DOC)
        mod, deleted = self._module(ddb, monkeypatch)

        with pytest.raises(ResourceNotFound, match="1 deleted"):
            mod.handler(_ev({"objectKeys": ["batch", DOC]}), None)
        assert [c.kwargs["object_key"] for c in deleted.call_args_list] == [DOC]
