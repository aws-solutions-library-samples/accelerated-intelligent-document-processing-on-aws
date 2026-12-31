import copy
import functools
import importlib.util
import json
import os
import pathlib
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, Mock, patch

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from idp_common.dynamodb.client import DynamoDBClient as RealDynamoDBClient
from idp_common.dynamodb.client import DynamoDBError, _condition_failure_item
from idp_common.evaluation.confidence_curve import MAX_BURNDOWN_POINTS
from idp_common.forced_sections import decode_forced_sections
from idp_common.review_queues.testset_docs import (
    SUMMARY_BUILDING,
    SUMMARY_READY,
    SUMMARY_VERSION,
)
from idp_common.review_queues.testset_docs import (
    TestSetAssignmentError as AssignmentError,  # aliased: not a test class either
)
from idp_common.review_queues.testset_docs import (
    TestSetDocStore as DocStore,  # aliased: pytest would try to collect "Test*"
)
from idp_common.review_queues.testset_labels import LabelEditor
from tests.unit.notifications._cfn_yaml import load_cfn_yaml
from tests.unit.review_queues._table import create_review_table

#: The resolver's per-set check: the shared `assert_can_access_test_set`, given its
#: profile resolution (`_assert_set_access`).
_SCOPE_CHECK = "_assert_set_access("

# Mock environment variables and dependencies before importing.
#
# The credentials matter as much as the region, and for a less obvious reason.
# ``index.py`` builds ``s3_presign_client`` at module scope, so it is constructed
# by the ``exec_module`` below, and botocore freezes the session's credentials
# object into a client when the client is created. ``generate_presigned_post``
# signs offline with exactly that object, so a client built at a moment when no
# credentials were resolvable can never presign — it raises ``AttributeError:
# 'NoneType' object has no attribute 'access_key'`` however many credentials
# appear afterwards, including the ones ``mock_aws`` sets for the fixtures. Naming
# them here makes this module's import self-contained instead of dependent on
# whatever the rest of the session has already done to the environment (#988).
with patch.dict(
    os.environ,
    {
        "TRACKING_TABLE": "test-table",
        "INPUT_BUCKET": "test-bucket",
        "TEST_SET_BUCKET": "test-set-bucket",
        "TEST_SET_COPY_QUEUE_URL": "https://sqs.us-east-1.amazonaws.com/123456789012/test-queue",
        "AWS_REGION": "us-east-1",
        "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",  # nosec B105 - fake moto credential  # pragma: allowlist secret
        "AWS_SESSION_TOKEN": "testing",  # nosec B105 - fake moto credential
    },
):
    with patch("idp_common.dynamodb.DynamoDBClient"):
        # Import the specific lambda module
        spec = importlib.util.spec_from_file_location(
            "test_set_index",
            os.path.join(
                os.path.dirname(__file__),
                "../../../../nested/api-resolvers/src/lambda/test_set_resolver/index.py",
            ),
        )
        if spec is None or spec.loader is None:
            raise ImportError("Could not load test_set_resolver module")
        test_set_index = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(test_set_index)

    # The test-set file copier, which builds the annotation queue's document
    # summaries off the request path. Loaded so the queue tests build them with
    # the copier's own code (_build_queue_summaries below).
    _copier_spec = importlib.util.spec_from_file_location(
        "test_set_copier_for_queue",
        os.path.join(
            os.path.dirname(__file__),
            "../../../../src/lambda/test_set_file_copier/index.py",
        ),
    )
    if _copier_spec is None or _copier_spec.loader is None:
        raise ImportError("Could not load test_set_file_copier module")
    test_set_copier = importlib.util.module_from_spec(_copier_spec)
    _copier_spec.loader.exec_module(test_set_copier)


# Test Studio test-set operations are Admin+Author; supply an authorized
# Cognito identity on handler events so the defense-in-depth group gate passes.
_ADMIN_IDENTITY = {
    "claims": {"cognito:groups": ["Admin"], "email": "admin@example.com"}
}


def _extract_set_fields(call_args):
    """Return the set of DDB attribute names that appear in the SET clause of
    an ``update_item`` UpdateExpression.

    Distinguishes actual field writes from names that show up only in the
    ConditionExpression (e.g. ``#st`` for ``#st IN (:completed, :failed)``).
    """
    expr = call_args.kwargs["UpdateExpression"]
    names = call_args.kwargs.get("ExpressionAttributeNames", {})
    set_clause = expr.split(" REMOVE ", 1)[0]
    if not set_clause.startswith("SET "):
        return set()
    set_clause = set_clause[len("SET ") :]
    return {names[alias] for alias in names if f"{alias} = " in set_clause}


def _seed_test_set(table, test_set_id, **extra):
    """Write a minimal, never-published test-set metadata item."""
    item = {"PK": f"testset#{test_set_id}", "SK": "metadata", "id": test_set_id}
    item.update(extra)
    table.put_item(Item=item)


def _seed_packet_set(table, s3, test_set_id, docs, sections):
    """A set of multi-section packets whose weakest field is in the last section.

    Sections before the last score 0.9 and the last scores 0.1, so a document whose
    minConfidence is 0.1 is one whose every section was read.
    """
    _seed_test_set(table, test_set_id, fileCount=docs)
    names = [f"packet_{i:04d}.pdf" for i in range(docs)]
    for name in names:
        s3.put_object(
            Bucket="test-set-bucket", Key=f"{test_set_id}/input/{name}", Body=b"x"
        )
        for sec in range(1, sections + 1):
            confidence = 0.1 if sec == sections else 0.9
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"{test_set_id}/baseline/{name}/sections/{sec}/result.json",
                Body=json.dumps(
                    {
                        "labelSource": "draft-machine",
                        "inference_result": {"f": "v"},
                        "explainability_info": [{"f": {"confidence": confidence}}],
                    }
                ).encode(),
            )
    return names


def _one_second_per_baseline_read(s3, monkeypatch):
    """Make the resolver's clock read one second per baseline GET issued so far.

    Patched on the client rather than on a resolver helper, so every reader of a
    baseline pays whichever path it takes. Returns the keys read, in order.
    """
    lock = threading.Lock()
    reads = []
    real_get = s3.get_object

    def get_object(**kwargs):
        if "/baseline/" in kwargs.get("Key", ""):
            with lock:
                reads.append(kwargs["Key"])
        return real_get(**kwargs)

    monkeypatch.setattr(s3, "get_object", get_object)
    monkeypatch.setattr(test_set_index.time, "monotonic", lambda: float(len(reads)))
    return reads


@pytest.fixture
def publish_table():
    """A real (moto) tracking table wired into the resolver's db_client.

    Version allocation depends on DynamoDB's atomic ADD, which a MagicMock
    cannot express — a mocked table would report whatever the test told it to
    and the concurrency guarantee would go untested. The module-level
    db_client is a mock (patched at import), so point its get_item/put_item at
    the real table for the duration of the test.

    Publishing copies the set's baselines as part of recording a version, so this
    needs a real (moto) bucket too — a version that cannot copy must not be written.
    """
    # The resolver builds its own boto3 resource with no explicit region, so it
    # picks up the ambient one. Pin the region for both here — other tests in
    # the suite mutate AWS_DEFAULT_REGION, and a mismatch makes the moto table
    # invisible to the resolver (ResourceNotFoundException on UpdateItem).
    region_env = {
        "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_REGION": "us-east-1",
        "TRACKING_TABLE": "test-table",
        "TEST_SET_BUCKET": "test-set-bucket",
    }
    with mock_aws(), patch.dict(os.environ, region_env):
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.create_table(
            TableName="test-table",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="test-set-bucket")

        with _db_client_on(table), patch.object(test_set_index, "s3_client", s3):
            yield table


def _db_client_on(table):
    """Point the resolver's mocked db_client at a real moto table."""

    def _get_item(key):
        return table.get_item(Key=key).get("Item")

    def _put_item(item, condition_expression=None):
        kwargs = {"Item": item}
        if condition_expression:
            kwargs["ConditionExpression"] = condition_expression
        try:
            return table.put_item(**kwargs)
        except ClientError as exc:
            # Raise what the REAL client raises. `idp_common.dynamodb.DynamoDBClient`
            # translates botocore's ClientError into DynamoDBError carrying
            # `.error_code`; a double that lets moto's ClientError through lets the
            # resolver catch an exception the deployed artifact never produces.
            #
            # That is not hypothetical: it hid a live 500 on every retried publish
            # through four review rounds. The offline suite was green because this
            # fixture raised the type the code caught.
            raise DynamoDBError(
                f"Put item failed: {exc.response['Error']['Message']}",
                exc.response["Error"]["Code"],
            ) from exc

    def _update_item(
        key,
        update_expression,
        expression_attribute_names=None,
        expression_attribute_values=None,
        return_values="ALL_NEW",
        condition_expression=None,
        return_values_on_condition_check_failure=None,
    ):
        kwargs = {
            "Key": key,
            "UpdateExpression": update_expression,
            "ReturnValues": return_values,
        }
        if return_values_on_condition_check_failure:
            kwargs["ReturnValuesOnConditionCheckFailure"] = (
                return_values_on_condition_check_failure
            )
        if expression_attribute_names:
            kwargs["ExpressionAttributeNames"] = expression_attribute_names
        if expression_attribute_values:
            kwargs["ExpressionAttributeValues"] = expression_attribute_values
        # Passed straight through to moto, which evaluates it, rather than
        # recorded and ignored. A double that accepted the keyword and dropped it
        # would let every test here pass against an unguarded write, which is the
        # failure mode `_put_item` below already carries a comment about.
        if condition_expression:
            kwargs["ConditionExpression"] = condition_expression
        try:
            return table.update_item(**kwargs)
        except ClientError as exc:
            # Same translation as `_put_item`: the real client raises
            # DynamoDBError carrying `.error_code`, and a caller that retries on a
            # conditional rejection reads exactly that attribute.
            raise DynamoDBError(
                f"Update item failed: {exc.response['Error']['Message']}",
                exc.response["Error"]["Code"],
                item=_condition_failure_item(exc),
            ) from exc

    def _delete_item(
        key,
        *,
        condition_expression=None,
        expression_attribute_names=None,
        expression_attribute_values=None,
        return_values=None,
    ):
        kwargs = {"Key": key}
        # Evaluated by moto, as in `_update_item`, never dropped.
        if condition_expression:
            kwargs["ConditionExpression"] = condition_expression
        if expression_attribute_names:
            kwargs["ExpressionAttributeNames"] = expression_attribute_names
        if expression_attribute_values:
            kwargs["ExpressionAttributeValues"] = expression_attribute_values
        if return_values:
            kwargs["ReturnValues"] = return_values
        try:
            return table.delete_item(**kwargs)
        except ClientError as exc:
            raise DynamoDBError(
                f"Delete item failed: {exc.response['Error']['Message']}",
                exc.response["Error"]["Code"],
            ) from exc

    def _query(
        key_condition_expression,
        expression_attribute_names=None,
        expression_attribute_values=None,
        limit=None,
        exclusive_start_key=None,
    ):
        kwargs = {"KeyConditionExpression": key_condition_expression}
        if expression_attribute_names:
            kwargs["ExpressionAttributeNames"] = expression_attribute_names
        if expression_attribute_values:
            kwargs["ExpressionAttributeValues"] = expression_attribute_values
        if limit:
            kwargs["Limit"] = limit
        if exclusive_start_key:
            kwargs["ExclusiveStartKey"] = exclusive_start_key
        return table.query(**kwargs)

    def _scan_all(filter_expression=None, expression_attribute_values=None, **_):
        """Emulate DynamoDBClient.scan_all: page moto's Scan and apply the
        filter server-side (moto supports FilterExpression). Only used by the
        get_test_sets fallback when the GSI isn't present on the moto table."""
        kwargs = {}
        if filter_expression:
            kwargs["FilterExpression"] = filter_expression
        if expression_attribute_values:
            kwargs["ExpressionAttributeValues"] = expression_attribute_values
        items = []
        last = None
        while True:
            if last is not None:
                kwargs["ExclusiveStartKey"] = last
            resp = table.scan(**kwargs)
            items.extend(resp.get("Items", []))
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
        return items

    def _batch_get_items(*args, **kwargs):
        """The real helper, not a double: its chunking and UnprocessedKeys retry
        are what the resolver relies on, so the tests run that code against moto.

        Built per call so that a handler a test registers on the default session's
        events after this fixture is entered still sees the BatchGetItem calls.
        """
        real = RealDynamoDBClient(table_name=table.name, region="us-east-1")
        return real.batch_get_items(*args, **kwargs)

    return _MultiPatch(
        patch.object(
            test_set_index.db_client,
            "batch_get_items",
            side_effect=_batch_get_items,
        ),
        patch.object(test_set_index.db_client, "get_item", side_effect=_get_item),
        patch.object(test_set_index.db_client, "put_item", side_effect=_put_item),
        patch.object(test_set_index.db_client, "update_item", side_effect=_update_item),
        patch.object(test_set_index.db_client, "delete_item", side_effect=_delete_item),
        patch.object(test_set_index.db_client, "query", side_effect=_query),
        patch.object(test_set_index.db_client, "scan_all", side_effect=_scan_all),
    )


class _MultiPatch:
    """Enter/exit several patches as one context manager."""

    def __init__(self, *patches):
        self._patches = patches

    def __enter__(self):
        for p in self._patches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in reversed(self._patches):
            p.stop()
        return False


# The resolver's time budgets as a test on the moto fixture sees them: far more than
# any runner needs, and finite. They keep the real budgets' order (the queue's
# harvest share under half the sampling budget, and under a progress poll's
# harvest), so a test that tells one budget from another still can.
_FIXTURE_TIME_BUDGETS = {
    "QUEUE_HARVEST_TIME_BUDGET_SECONDS": 300,
    "SAMPLING_TIME_BUDGET_SECONDS": 600,
    "HARVEST_TIME_BUDGET_SECONDS": 1200,
}


@pytest.fixture
def labeling_env(monkeypatch):
    """Real (moto) DynamoDB + S3 for the draft-labeling primitive.

    The harvester's whole job is moving JSON between real S3 keys and deciding
    what to overwrite, so mocked S3 clients would assert on call shapes instead
    of the actual outcome. Yields (table, s3_client).

    The resolver's time budgets are held out of the way. Each is checked against the
    real clock before every read it bounds, so on a starved runner the moto reads
    alone outlasted the real values: the estimate sampled one document where the
    test seeded four, and a progress poll's harvest labeled nothing and left the job
    RUNNING (#2976). How much a budget lets through is the deadline tests' subject,
    and each of those sets the budget or drives the clock itself. Set through the
    test's own ``monkeypatch``, so a test that sets one again is undone in order and
    the real values are restored afterwards whichever fixture tears down first.
    """
    for name, seconds in _FIXTURE_TIME_BUDGETS.items():
        monkeypatch.setattr(test_set_index, name, seconds)
    region_env = {
        "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_REGION": "us-east-1",
        "TRACKING_TABLE": "test-table",
        "TEST_SET_BUCKET": "test-set-bucket",
        "TEST_SET_COPY_QUEUE_URL": "https://sqs.us-east-1.amazonaws.com/123456789012/test-queue",
        "TEST_RUNNER_FUNCTION_ARN": "arn:aws:lambda:us-east-1:123456789012:function:runner",
        "HITL_TABLE_NAME": "hitl-table",
    }
    with mock_aws(), patch.dict(os.environ, region_env):
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.create_table(
            TableName="test-table",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        # The HITLTable, where the annotation queue reads its document summaries,
        # and the copier queue the resolver asks to (re)build them.
        create_review_table("hitl-table")
        boto3.client("sqs", region_name="us-east-1").create_queue(
            QueueName="test-queue"
        )
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="test-set-bucket")
        s3.create_bucket(Bucket="output-bucket")

        with _db_client_on(table), patch.object(test_set_index, "s3_client", s3):
            yield table, s3


def _build_queue_summaries(s3, test_set_id="ts1"):
    """Build a set's queue summaries the way TestSetFileCopierFunction does.

    The annotation queue reads per-document summaries from the HITLTable, which the
    copier builds off the request path. This runs the copier's own
    ``_build_summaries`` against the fixture's S3 and DynamoDB, so the queue is
    tested on the code that deploys rather than on a reimplementation of it. Call
    it after seeding S3 and before reading the queue. Returns the set's store.

    ``_build_summaries`` is best-effort and logs instead of raising, so the set's
    metadata is checked afterwards: a failed build would leave an empty queue, which
    an assertion that something is absent would read as success.
    """
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    with (
        patch.object(test_set_copier, "s3", s3),
        patch.object(test_set_copier, "dynamodb", ddb),
    ):
        test_set_copier._build_summaries(test_set_id)
    meta = (
        ddb.Table(os.environ["TRACKING_TABLE"])
        .get_item(Key={"PK": f"testset#{test_set_id}", "SK": "metadata"})
        .get("Item")
        or {}
    )
    assert meta.get("SummaryVersion") == SUMMARY_VERSION, (
        f"the copier's summary build for {test_set_id} did not complete"
    )
    return DocStore(ddb.Table(os.environ["HITL_TABLE_NAME"]))


def _baseline_s3_calls(s3):
    """Record every S3 call on a baseline key or prefix the client makes from now on.

    Hooked on the client's own event system rather than its methods, so paginated
    listings are seen too. Returns the list the calls are appended to, as
    ``(operation, key_or_prefix)``.
    """
    calls = []

    def record(params, model, **_kwargs):
        target = params.get("Key") or params.get("Prefix") or ""
        if "/baseline" in target:
            calls.append((model.name, target))

    s3.meta.events.register("provide-client-params.s3", record)
    return calls


def _seed_pipeline_result(s3, key, inference, explainability=None):
    """Write a pipeline section extraction result to the output bucket."""
    body = {"inference_result": inference}
    if explainability is not None:
        body["explainability_info"] = explainability
    s3.put_object(
        Bucket="output-bucket", Key=key, Body=json.dumps(body).encode("utf-8")
    )
    return f"s3://output-bucket/{key}"


def _seed_completed_run(table, job_id, test_set_id, files, sections_by_file):
    """Write a finished test run plus its per-document items."""
    table.put_item(
        Item={
            "PK": f"testrun#{job_id}",
            "SK": "metadata",
            "TestSetId": test_set_id,
            "Files": files,
            "Status": "RUNNING",
        }
    )
    for file_name in files:
        table.put_item(
            Item={
                "PK": f"doc#{job_id}/{file_name}",
                "SK": "none",
                "ObjectStatus": "COMPLETED",
                "Sections": sections_by_file.get(file_name, []),
            }
        )


@pytest.fixture(autouse=True)
def _reset_reconcile_module_state():
    """Reset the reconcile helper's module-level singletons between tests.

    ``_RECONCILE_MEMO`` (warm-container per-prefix cache) and
    ``_tracking_table`` (boto3.resource singleton) would otherwise leak
    state across tests and cause ordering-dependent failures.
    """
    test_set_index._RECONCILE_MEMO.clear()
    test_set_index._tracking_table = None
    yield
    test_set_index._RECONCILE_MEMO.clear()
    test_set_index._tracking_table = None


# What getTestSets reads. TEST_SET_COPY_QUEUE_URL because listing the sets also
# requests a background summary build for any set whose summaries are missing.
_GET_TEST_SETS_ENV = {
    "INPUT_BUCKET": "test-bucket",
    "TRACKING_TABLE": "test-table",
    "TEST_SET_COPY_QUEUE_URL": "https://sqs.us-east-1.amazonaws.com/123456789012/test-queue",
}


@pytest.mark.unit
class TestTestSetResolver:
    def test_handler_field_routing(self):
        """Test that handler routes to correct functions"""
        with patch.object(test_set_index, "add_test_set") as mock_add:
            mock_add.return_value = {"id": "test"}
            event = {
                "info": {"fieldName": "addTestSet"},
                "arguments": {},
                "identity": _ADMIN_IDENTITY,
            }
            test_set_index.handler(event, {})
            mock_add.assert_called_once()

        with patch.object(test_set_index, "get_test_sets") as mock_get:
            mock_get.return_value = []
            event = {"info": {"fieldName": "getTestSets"}, "identity": _ADMIN_IDENTITY}
            test_set_index.handler(event, {})
            mock_get.assert_called_once()

        with patch.object(test_set_index, "update_test_set") as mock_update:
            mock_update.return_value = {"id": "test"}
            event = {
                "info": {"fieldName": "updateTestSet"},
                "arguments": {},
                "identity": _ADMIN_IDENTITY,
            }
            test_set_index.handler(event, {})
            mock_update.assert_called_once()

    def test_handler_unknown_field(self):
        """Test handler with unknown field"""
        event = {
            "info": {"fieldName": "unknown"},
            "arguments": {},
            "identity": _ADMIN_IDENTITY,
        }
        with pytest.raises(Exception, match="Unknown field: unknown"):
            test_set_index.handler(event, {})

    def test_handler_rejects_viewer(self):
        """Defense-in-depth: a Viewer must not reach any test-set operation."""
        event = {
            "info": {"fieldName": "addTestSet"},
            "arguments": {},
            "identity": {"claims": {"cognito:groups": ["Viewer"]}},
        }
        with pytest.raises(Exception, match="requires Admin group"):
            test_set_index.handler(event, {})

    def test_handler_allows_direct_lambda_invoke_no_identity(self):
        """RBAC bypass: direct Lambda invocation (no identity) proceeds for CI/automation."""
        with patch.object(test_set_index, "get_test_sets") as mock_get:
            mock_get.return_value = []
            # Direct Lambda invoke: no 'identity' field (CI/automation path)
            event = {"info": {"fieldName": "getTestSets"}}
            # Should NOT raise - bypass works as designed
            test_set_index.handler(event, {})
            mock_get.assert_called_once()

    def test_handler_allows_direct_lambda_invoke_identity_none(self):
        """RBAC bypass: direct Lambda invocation (identity=None) proceeds for CI/automation."""
        with patch.object(test_set_index, "get_test_sets") as mock_get:
            mock_get.return_value = []
            # Direct Lambda invoke: identity explicitly None
            event = {"info": {"fieldName": "getTestSets"}, "identity": None}
            # Should NOT raise - bypass works as designed
            test_set_index.handler(event, {})
            mock_get.assert_called_once()

    def test_handler_still_enforces_rbac_for_appsync_viewer(self):
        """Regression guard: AppSync invocation with non-Admin/Author still raises."""
        # This is the same as test_handler_rejects_viewer but explicitly tests
        # that the RBAC bypass doesn't break AppSync RBAC enforcement
        event = {
            "info": {"fieldName": "getTestSets"},
            "identity": {"claims": {"cognito:groups": ["Viewer"]}},
        }
        with pytest.raises(Exception, match="requires Admin or Author group"):
            test_set_index.handler(event, {})

    @patch("uuid.uuid4")
    @patch("datetime.datetime")
    @patch("boto3.client")
    @patch.dict(
        os.environ,
        {
            "TEST_SET_COPY_QUEUE_URL": "https://sqs.us-east-1.amazonaws.com/123456789012/test-queue",
            "TRACKING_TABLE": "test-table",
            "TEST_SET_BUCKET": "test-set-bucket",
        },
    )
    def test_add_test_set_structure(self, mock_boto3, mock_datetime, mock_uuid):
        """Test add_test_set returns correct structure"""
        mock_uuid.return_value = "test-id"
        mock_datetime.utcnow.return_value.isoformat.return_value = "2025-10-17T16:00:00"

        # Mock SQS client
        mock_sqs = Mock()
        mock_boto3.return_value = mock_sqs

        with patch.object(test_set_index.db_client, "put_item") as mock_put:
            args = {
                "name": "test",
                "filePattern": "*.pdf",
                "fileCount": 5,
                "bucketType": "input",
            }
            result = test_set_index.add_test_set(args)

            mock_put.assert_called_once()
            assert result["id"] == "test"  # ID is generated from name
            assert result["name"] == "test"
            assert result["name"] == "test"
            assert result["filePattern"] == "*.pdf"
            assert result["fileCount"] == 5
            assert "createdAt" in result

    @patch.dict(os.environ, {"TEST_SET_BUCKET": "test-set-bucket"})
    def test_delete_test_sets_paginates_beyond_1000_objects(self):
        """Every object is deleted, not just the first list page.

        Regression: both S3 APIs involved are page-limited at 1000, so an
        unpaginated pass orphans everything past the first page — the test set
        disappears while its files stay in the bucket. Real test sets exceed 1000
        objects easily.
        """
        total_objects = 2500
        keys = [f"big-set/input/doc{i}.pdf" for i in range(total_objects)]

        def fake_list(**kwargs):
            start = int(kwargs.get("ContinuationToken") or 0)
            page = keys[start : start + 1000]
            nxt = start + 1000
            truncated = nxt < len(keys)
            resp = {
                "Contents": [{"Key": k} for k in page],
                "IsTruncated": truncated,
            }
            if truncated:
                resp["NextContinuationToken"] = str(nxt)
            return resp

        deleted = []

        def fake_delete_objects(**kwargs):
            batch = kwargs["Delete"]["Objects"]
            # S3 rejects a batch larger than 1000.
            assert len(batch) <= 1000
            deleted.extend(o["Key"] for o in batch)
            return {}

        with (
            patch.object(test_set_index.db_client, "update_item"),
            patch.object(test_set_index.db_client, "delete_item"),
        ):
            with patch.object(
                test_set_index.s3_client, "list_objects_v2", side_effect=fake_list
            ):
                with patch.object(
                    test_set_index.s3_client,
                    "delete_objects",
                    side_effect=fake_delete_objects,
                ):
                    result = test_set_index.delete_test_sets(
                        {"testSetIds": ["big-set"]}
                    )

        assert result is True
        assert sorted(deleted) == sorted(keys), (
            f"expected all {total_objects} objects deleted, got {len(deleted)}"
        )

    @patch.dict(os.environ, {"TEST_SET_BUCKET": "test-set-bucket"})
    def test_delete_test_sets_stops_on_truncated_page_without_token(self):
        """A truncated response with no continuation token must not loop forever.

        It stops, and reports the set as not deleted: the objects past that page
        were never listed, so the row must stay.
        """
        responses = [
            {
                "Contents": [{"Key": "s/input/a.pdf"}],
                "IsTruncated": True,
                # No NextContinuationToken — malformed/edge response.
            }
        ]

        with (
            patch.object(test_set_index.db_client, "update_item"),
            patch.object(test_set_index.db_client, "delete_item") as row_delete,
        ):
            with patch.object(
                test_set_index.s3_client, "list_objects_v2", side_effect=responses * 5
            ):
                with patch.object(
                    test_set_index.s3_client, "delete_objects", return_value={}
                ):
                    with pytest.raises(
                        test_set_index.ReportedServerError, match="truncated"
                    ):
                        test_set_index.delete_test_sets({"testSetIds": ["s"]})

        row_delete.assert_not_called()

    @patch.dict(os.environ, _GET_TEST_SETS_ENV)
    def test_get_test_sets_uses_gsi_and_batch(self):
        """Test get_test_sets uses GSI query + BatchGetItem"""
        with patch.object(test_set_index, "find_matching_files") as mock_find_files:
            mock_find_files.return_value = ["file1.pdf", "file2.pdf", "file3.pdf"]

            with (
                patch.object(test_set_index, "boto3") as mock_boto3,
                patch.object(
                    test_set_index.db_client, "batch_get_items"
                ) as mock_batch_get,
            ):
                # Mock GSI query returning keys
                mock_table = MagicMock()
                mock_table.query.return_value = {
                    "Items": [{"PK": "testset#test-id", "SK": "metadata"}]
                }
                mock_boto3.resource.return_value.Table.return_value = mock_table

                # Mock BatchGetItem returning full records
                mock_batch_get.return_value = [
                    {
                        "PK": "testset#test-id",
                        "SK": "metadata",
                        "id": "test-id",
                        "name": "test-name",
                        "filePattern": "*.pdf",
                        "fileCount": 5,
                        "createdAt": "2025-10-17T16:00:00Z",
                    }
                ]

                result = test_set_index.get_test_sets()

                mock_table.query.assert_called_once()
                mock_batch_get.assert_called_once_with(
                    [{"PK": "testset#test-id", "SK": "metadata"}]
                )
                assert len(result) == 1
                assert result[0]["id"] == "test-id"
                # 'source' maps through; absent on this record -> None (back-compat)
                assert result[0]["source"] is None
                # Absent on the record -> None, not a KeyError. Stack-managed
                # benchmark sets don't set it; the UI falls back to matching a
                # config version named after the test set id.
                assert result[0]["configVersion"] is None
                # No summaries on the record yet: listing requests their build
                # from the copier and reports it as running.
                assert result[0]["summaryStatus"] == "BUILDING"
                sqs = mock_boto3.client.return_value
                sqs.send_message.assert_called_once()
                assert json.loads(sqs.send_message.call_args.kwargs["MessageBody"]) == {
                    "action": "summarize",
                    "testSetId": "test-id",
                }

    @patch.dict(os.environ, _GET_TEST_SETS_ENV)
    def test_get_test_sets_maps_source_when_present(self):
        """A record's 'source' attribute is returned in the mapped result."""
        with patch.object(test_set_index, "find_matching_files") as mock_find_files:
            mock_find_files.return_value = []
            with (
                patch.object(test_set_index, "boto3") as mock_boto3,
                patch.object(
                    test_set_index.db_client, "batch_get_items"
                ) as mock_batch_get,
            ):
                mock_table = MagicMock()
                mock_table.query.return_value = {
                    "Items": [{"PK": "testset#syn-id", "SK": "metadata"}]
                }
                mock_boto3.resource.return_value.Table.return_value = mock_table
                mock_batch_get.return_value = [
                    {
                        "PK": "testset#syn-id",
                        "SK": "metadata",
                        "id": "syn-id",
                        "name": "syn-name",
                        "source": "synthetic",
                        "createdAt": "2025-10-17T16:00:00Z",
                    }
                ]

                result = test_set_index.get_test_sets()
                assert result[0]["source"] == "synthetic"

    @patch.dict(os.environ, _GET_TEST_SETS_ENV)
    def test_get_test_sets_passes_through_declared_config_version(self):
        """A test set may DECLARE the configuration profile Test Studio preselects.

        Needed by extension-deployed test sets: the Feature Platform names their
        preset profiles after the feature id, which need not equal any test set
        id, so the id-matching convention cannot reach them.
        """
        with patch.object(test_set_index, "find_matching_files") as mock_find_files:
            mock_find_files.return_value = []

            with (
                patch.object(test_set_index, "boto3") as mock_boto3,
                patch.object(
                    test_set_index.db_client, "batch_get_items"
                ) as mock_batch_get,
            ):
                mock_table = MagicMock()
                mock_table.query.return_value = {
                    "Items": [{"PK": "testset#confbench-clean", "SK": "metadata"}]
                }
                mock_boto3.resource.return_value.Table.return_value = mock_table
                mock_batch_get.return_value = [
                    {
                        "PK": "testset#confbench-clean",
                        "SK": "metadata",
                        "id": "confbench-clean",
                        "name": "ConfBench (clean baseline)",
                        "fileCount": 75,
                        "createdAt": "2026-08-05T16:00:00Z",
                        "configVersion": "confbench-testset-v0.1.0",
                    }
                ]

                result = test_set_index.get_test_sets()

                assert len(result) == 1
                assert result[0]["configVersion"] == "confbench-testset-v0.1.0"

    def test_get_test_set_source_reads_marker(self):
        """_get_test_set_source distinguishes 404 (uploaded) from transient errors.

        A 404 is a definitive answer (no marker there); a throttling or 5xx is
        not, and returning 'uploaded' on those would silently misclassify
        synthetic sets. The helper now returns None on non-404 errors so
        reconcile can leave the row's existing source alone.
        """
        from botocore.exceptions import ClientError

        s3 = MagicMock()
        # marker present -> synthetic
        s3.head_object.return_value = {}
        assert (
            test_set_index._get_test_set_source(s3, "bucket", "prefix") == "synthetic"
        )
        # definitive 404 -> uploaded
        s3.head_object.side_effect = ClientError(
            {"Error": {"Code": "404", "Message": "Not Found"}}, "HeadObject"
        )
        assert test_set_index._get_test_set_source(s3, "bucket", "prefix") == "uploaded"
        # transient error (e.g. SlowDown) -> None (unknown, don't overwrite)
        s3.head_object.side_effect = ClientError(
            {"Error": {"Code": "SlowDown", "Message": "throttled"}}, "HeadObject"
        )
        assert test_set_index._get_test_set_source(s3, "bucket", "prefix") is None

    @patch.dict("os.environ", {"INPUT_BUCKET": "test-bucket"})
    def test_list_input_bucket_files(self):
        """Test list_input_bucket_files calls find_matching_files"""
        with patch.object(test_set_index, "find_matching_files") as mock_find:
            mock_find.return_value = ["file1.pdf", "file2.pdf"]

            args = {"filePattern": "*.pdf", "bucketType": "input"}
            result = test_set_index.list_bucket_files(args)

            mock_find.assert_called_once_with(
                "test-bucket", "*.pdf", modified_after=None
            )
            assert result == ["file1.pdf", "file2.pdf"]

    @patch.dict(
        os.environ,
        {"TRACKING_TABLE": "test-table", "TEST_SET_BUCKET": "test-set-bucket"},
    )
    def test_update_test_set_description_only(self):
        """Test updating test set description only"""
        with patch.object(test_set_index.db_client, "get_item") as mock_get:
            mock_get.return_value = {
                "PK": "testset#test-id",
                "SK": "metadata",
                "id": "test-id",
                "name": "test-set",
                "description": "old description",
                "filePattern": "*.pdf",
                "fileCount": 5,
                "createdAt": "2025-10-17T16:00:00Z",
                "documentClassType": "SINGLE_CLASS",
            }

            with patch.object(test_set_index, "boto3") as mock_boto3:
                mock_table = MagicMock()
                mock_table.update_item.return_value = {
                    "Attributes": {
                        "id": "test-id",
                        "name": "test-set",
                        "description": "new description",
                        "filePattern": "*.pdf",
                        "fileCount": 5,
                        "createdAt": "2025-10-17T16:00:00Z",
                        "documentClassType": "SINGLE_CLASS",
                    }
                }
                mock_boto3.resource.return_value.Table.return_value = mock_table

                args = {"input": {"id": "test-id", "description": "new description"}}
                result = test_set_index.update_test_set(args)

                # Verify update was called with correct expression
                mock_table.update_item.assert_called_once()
                call_args = mock_table.update_item.call_args
                assert "SET #desc = :desc" in call_args[1]["UpdateExpression"]
                assert (
                    call_args[1]["ExpressionAttributeValues"][":desc"]
                    == "new description"
                )
                assert (
                    call_args[1]["ExpressionAttributeNames"]["#desc"] == "description"
                )

                # Verify result
                assert result["id"] == "test-id"
                assert result["description"] == "new description"
                assert result["documentClassType"] == "SINGLE_CLASS"

    @patch.dict(
        os.environ,
        {"TRACKING_TABLE": "test-table", "TEST_SET_BUCKET": "test-set-bucket"},
    )
    def test_update_test_set_document_class_type_only(self):
        """Test updating test set documentClassType only"""
        with patch.object(test_set_index.db_client, "get_item") as mock_get:
            mock_get.return_value = {
                "PK": "testset#test-id",
                "SK": "metadata",
                "id": "test-id",
                "name": "test-set",
                "description": "test description",
                "filePattern": "*.pdf",
                "fileCount": 5,
                "createdAt": "2025-10-17T16:00:00Z",
            }

            with patch.object(test_set_index, "boto3") as mock_boto3:
                mock_table = MagicMock()
                mock_table.update_item.return_value = {
                    "Attributes": {
                        "id": "test-id",
                        "name": "test-set",
                        "description": "test description",
                        "filePattern": "*.pdf",
                        "fileCount": 5,
                        "createdAt": "2025-10-17T16:00:00Z",
                        "documentClassType": "MULTI_CLASS",
                    }
                }
                mock_boto3.resource.return_value.Table.return_value = mock_table

                args = {"input": {"id": "test-id", "documentClassType": "MULTI_CLASS"}}
                result = test_set_index.update_test_set(args)

                # Verify update was called with correct expression
                mock_table.update_item.assert_called_once()
                call_args = mock_table.update_item.call_args
                assert (
                    "SET documentClassType = :docType"
                    in call_args[1]["UpdateExpression"]
                )
                assert (
                    call_args[1]["ExpressionAttributeValues"][":docType"]
                    == "MULTI_CLASS"
                )

                # Verify result
                assert result["id"] == "test-id"
                assert result["documentClassType"] == "MULTI_CLASS"

    @patch.dict(
        os.environ,
        {"TRACKING_TABLE": "test-table", "TEST_SET_BUCKET": "test-set-bucket"},
    )
    def test_update_test_set_remove_document_class_type(self):
        """Test removing documentClassType by setting to None"""
        with patch.object(test_set_index.db_client, "get_item") as mock_get:
            mock_get.return_value = {
                "PK": "testset#test-id",
                "SK": "metadata",
                "id": "test-id",
                "name": "test-set",
                "description": "test description",
                "filePattern": "*.pdf",
                "fileCount": 5,
                "createdAt": "2025-10-17T16:00:00Z",
                "documentClassType": "SINGLE_CLASS",
            }

            with patch.object(test_set_index, "boto3") as mock_boto3:
                mock_table = MagicMock()
                mock_table.update_item.return_value = {
                    "Attributes": {
                        "id": "test-id",
                        "name": "test-set",
                        "description": "test description",
                        "filePattern": "*.pdf",
                        "fileCount": 5,
                        "createdAt": "2025-10-17T16:00:00Z",
                    }
                }
                mock_boto3.resource.return_value.Table.return_value = mock_table

                args = {"input": {"id": "test-id", "documentClassType": None}}
                result = test_set_index.update_test_set(args)

                # Verify update was called with REMOVE expression
                mock_table.update_item.assert_called_once()
                call_args = mock_table.update_item.call_args
                assert "REMOVE documentClassType" in call_args[1]["UpdateExpression"]
                # Should not have :docType in expression values when removing
                assert ":docType" not in call_args[1].get(
                    "ExpressionAttributeValues", {}
                )

                # Verify result has documentClassType as None (removed from DynamoDB)
                assert result["id"] == "test-id"
                assert result["documentClassType"] is None

    @patch.dict(
        os.environ,
        {"TRACKING_TABLE": "test-table", "TEST_SET_BUCKET": "test-set-bucket"},
    )
    def test_update_test_set_both_fields(self):
        """Test updating both description and documentClassType"""
        with patch.object(test_set_index.db_client, "get_item") as mock_get:
            mock_get.return_value = {
                "PK": "testset#test-id",
                "SK": "metadata",
                "id": "test-id",
                "name": "test-set",
                "description": "old description",
                "filePattern": "*.pdf",
                "fileCount": 5,
                "createdAt": "2025-10-17T16:00:00Z",
                "documentClassType": "SINGLE_CLASS",
            }

            with patch.object(test_set_index, "boto3") as mock_boto3:
                mock_table = MagicMock()
                mock_table.update_item.return_value = {
                    "Attributes": {
                        "id": "test-id",
                        "name": "test-set",
                        "description": "new description",
                        "filePattern": "*.pdf",
                        "fileCount": 5,
                        "createdAt": "2025-10-17T16:00:00Z",
                        "documentClassType": "PACKET_SPLITTING",
                    }
                }
                mock_boto3.resource.return_value.Table.return_value = mock_table

                args = {
                    "input": {
                        "id": "test-id",
                        "description": "new description",
                        "documentClassType": "PACKET_SPLITTING",
                    }
                }
                result = test_set_index.update_test_set(args)

                # Verify update was called with both fields in SET clause
                mock_table.update_item.assert_called_once()
                call_args = mock_table.update_item.call_args
                update_expr = call_args[1]["UpdateExpression"]
                assert "SET" in update_expr
                assert "#desc = :desc" in update_expr
                assert "documentClassType = :docType" in update_expr
                assert (
                    call_args[1]["ExpressionAttributeValues"][":desc"]
                    == "new description"
                )
                assert (
                    call_args[1]["ExpressionAttributeValues"][":docType"]
                    == "PACKET_SPLITTING"
                )

                # Verify result
                assert result["id"] == "test-id"
                assert result["description"] == "new description"
                assert result["documentClassType"] == "PACKET_SPLITTING"

    @patch.dict(
        os.environ,
        {"TRACKING_TABLE": "test-table", "TEST_SET_BUCKET": "test-set-bucket"},
    )
    def test_update_test_set_description_and_remove_document_class_type(self):
        """Test updating description while removing documentClassType"""
        with patch.object(test_set_index.db_client, "get_item") as mock_get:
            mock_get.return_value = {
                "PK": "testset#test-id",
                "SK": "metadata",
                "id": "test-id",
                "name": "test-set",
                "description": "old description",
                "filePattern": "*.pdf",
                "fileCount": 5,
                "createdAt": "2025-10-17T16:00:00Z",
                "documentClassType": "SINGLE_CLASS",
            }

            with patch.object(test_set_index, "boto3") as mock_boto3:
                mock_table = MagicMock()
                mock_table.update_item.return_value = {
                    "Attributes": {
                        "id": "test-id",
                        "name": "test-set",
                        "description": "new description",
                        "filePattern": "*.pdf",
                        "fileCount": 5,
                        "createdAt": "2025-10-17T16:00:00Z",
                    }
                }
                mock_boto3.resource.return_value.Table.return_value = mock_table

                args = {
                    "input": {
                        "id": "test-id",
                        "description": "new description",
                        "documentClassType": None,
                    }
                }
                result = test_set_index.update_test_set(args)

                # Verify update was called with SET and REMOVE
                mock_table.update_item.assert_called_once()
                call_args = mock_table.update_item.call_args
                update_expr = call_args[1]["UpdateExpression"]
                assert "SET #desc = :desc" in update_expr
                assert "REMOVE documentClassType" in update_expr
                assert (
                    call_args[1]["ExpressionAttributeValues"][":desc"]
                    == "new description"
                )

                # Verify result has documentClassType as None (removed from DynamoDB)
                assert result["id"] == "test-id"
                assert result["description"] == "new description"
                assert result["documentClassType"] is None

    @patch.dict(
        os.environ,
        {"TRACKING_TABLE": "test-table", "TEST_SET_BUCKET": "test-set-bucket"},
    )
    def test_update_test_set_no_changes(self):
        """Test update_test_set with no actual changes"""
        with patch.object(test_set_index.db_client, "get_item") as mock_get:
            mock_get.return_value = {
                "PK": "testset#test-id",
                "SK": "metadata",
                "id": "test-id",
                "name": "test-set",
                "description": "test description",
                "filePattern": "*.pdf",
                "fileCount": 5,
                "createdAt": "2025-10-17T16:00:00Z",
            }

            with patch.object(test_set_index.db_client, "update_item") as mock_update:
                args = {"input": {"id": "test-id"}}
                result = test_set_index.update_test_set(args)

                # Should not call update_item when there are no changes
                mock_update.assert_not_called()

                # Should return the current item
                assert result["id"] == "test-id"
                assert result["description"] == "test description"

    @patch.dict(
        os.environ,
        {"TRACKING_TABLE": "test-table", "TEST_SET_BUCKET": "test-set-bucket"},
    )
    def test_update_test_set_invalid_description(self):
        """Test update_test_set with invalid description length"""
        args = {"input": {"id": "test-id", "description": "x" * 501}}

        with pytest.raises(Exception, match="Description cannot exceed 500 characters"):
            test_set_index.update_test_set(args)

    @patch.dict(
        os.environ,
        {"TRACKING_TABLE": "test-table", "TEST_SET_BUCKET": "test-set-bucket"},
    )
    def test_update_test_set_nonexistent_id(self):
        """Test update_test_set with non-existent test set ID"""
        with patch.object(test_set_index.db_client, "get_item") as mock_get:
            mock_get.return_value = None

            args = {"input": {"id": "nonexistent-id", "description": "new description"}}

            with pytest.raises(
                test_set_index.ResourceNotFound,
                match="Test set 'nonexistent-id' not found",
            ):
                test_set_index.update_test_set(args)

    # -- Versioning -------------------------------------------------------

    def test_publish_first_version_sets_active_reference(self, publish_table):
        """Publishing with no prior versions creates v1 and makes it active."""
        _seed_test_set(publish_table, "ts1", source="uploaded", fileCount=10)

        result = test_set_index.publish_test_set_version(
            {"input": {"testSetId": "ts1", "label": "first"}}
        )

        assert result["version"] == 1
        assert result["label"] == "first"
        assert result["activeReference"] == 1
        # An immutable version item was written under SK=version#000001
        written = publish_table.get_item(
            Key={"PK": "testset#ts1", "SK": "version#000001"}
        )["Item"]
        assert written["ItemType"] == "testset_version"
        assert written["versionNumber"] == 1
        # No configuration identifiable for an uploaded set with no labeling job.
        assert written.get("configVersion") is None
        # The metadata pointers were advanced and the active reference set
        meta = publish_table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})[
            "Item"
        ]
        assert meta["latestVersion"] == 1
        assert meta["publishedVersion"] == 1
        assert meta["activeReference"] == 1

    def test_publish_increments_and_can_skip_active(self, publish_table):
        """Second publish is v2; setAsActiveReference=false leaves active alone."""
        _seed_test_set(publish_table, "ts1", fileCount=5)
        test_set_index.publish_test_set_version({"input": {"testSetId": "ts1"}})

        result = test_set_index.publish_test_set_version(
            {"input": {"testSetId": "ts1", "setAsActiveReference": False}}
        )

        assert result["version"] == 2
        # active reference unchanged (still 1)
        assert result["activeReference"] == 1
        meta = publish_table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})[
            "Item"
        ]
        assert meta["latestVersion"] == 2
        assert meta["publishedVersion"] == 2
        assert meta["activeReference"] == 1

    def test_concurrent_publishes_get_distinct_versions(self, publish_table):
        """Two interleaved publishes must not collide on one version number.

        Regression: allocating from a previously-read latestVersion is a
        read-modify-write race that lets both callers write version#000001. The
        number is reserved by an atomic ADD, so interleaved reads still yield
        distinct versions and two surviving items.
        """
        _seed_test_set(publish_table, "ts1", fileCount=5)

        real_get_item = test_set_index.db_client.get_item
        second_result = {}
        reentered = []

        def publish_other_first(key):
            """On the first caller's metadata read, run a whole second publish.

            This forces the worst-case interleaving — the first caller now
            holds a metadata snapshot taken before the second publish landed.
            The reentry flag is set *before* recursing so the nested publish's
            own metadata read doesn't trigger another one.
            """
            meta = real_get_item(key)
            if not reentered:
                reentered.append(True)
                second_result["r"] = test_set_index.publish_test_set_version(
                    {"input": {"testSetId": "ts1"}}
                )
            return meta

        with patch.object(
            test_set_index.db_client, "get_item", side_effect=publish_other_first
        ):
            first_result = test_set_index.publish_test_set_version(
                {"input": {"testSetId": "ts1"}}
            )

        versions = {second_result["r"]["version"], first_result["version"]}
        assert versions == {1, 2}, f"expected distinct versions, got {versions}"
        # Both immutable items survive — neither overwrote the other.
        stored = test_set_index.get_test_set_versions({"testSetId": "ts1"})
        assert [v["version"] for v in stored] == [1, 2]

    def test_publish_pointers_only_move_forward(self, publish_table):
        """An out-of-order publish must not rewind publishedVersion.

        Concurrent publishes can reach the pointer write in either order; the
        older version landing second must leave the pointers on the newer one.
        Seeding pointers ahead of the counter reproduces that end state: the
        reservation hands out v1 while the pointers already say v5.
        """
        _seed_test_set(
            publish_table,
            "ts1",
            fileCount=5,
            publishedVersion=5,
            activeReference=5,
            latestVersion=0,
        )

        result = test_set_index.publish_test_set_version(
            {"input": {"testSetId": "ts1"}}
        )

        # The version item is still written — this caller's work is not lost.
        assert result["version"] == 1
        assert (
            publish_table.get_item(Key={"PK": "testset#ts1", "SK": "version#000001"})[
                "Item"
            ]["versionNumber"]
            == 1
        )
        # But the pointers were NOT rewound to 1.
        meta = publish_table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})[
            "Item"
        ]
        assert meta["publishedVersion"] == 5
        assert meta["activeReference"] == 5

    def test_publish_nonexistent_test_set_raises(self, publish_table):
        with pytest.raises(
            test_set_index.ResourceNotFound, match="Test set 'ghost' not found"
        ):
            test_set_index.publish_test_set_version({"input": {"testSetId": "ghost"}})

    def test_publish_race_on_deleted_test_set_raises(self, publish_table):
        """A set deleted between the metadata read and the reservation must not
        be resurrected by update_item's upsert semantics."""
        _seed_test_set(publish_table, "ts1", fileCount=5)
        real_get_item = test_set_index.db_client.get_item

        def delete_after_read(key):
            meta = real_get_item(key)
            publish_table.delete_item(Key={"PK": "testset#ts1", "SK": "metadata"})
            return meta

        with patch.object(
            test_set_index.db_client, "get_item", side_effect=delete_after_read
        ):
            with pytest.raises(
                test_set_index.ResourceNotFound, match="Test set 'ts1' not found"
            ):
                test_set_index.publish_test_set_version({"input": {"testSetId": "ts1"}})

        assert "Item" not in publish_table.get_item(
            Key={"PK": "testset#ts1", "SK": "metadata"}
        )

    @patch.dict(
        os.environ, {"TRACKING_TABLE": "test-table", "TEST_SET_BUCKET": "ts-bucket"}
    )
    def test_get_test_set_versions_maps_and_sorts(self):
        s3 = MagicMock()
        s3.list_objects_v2.return_value = {"KeyCount": 1}
        with (
            patch.object(test_set_index, "boto3") as mock_boto3,
            patch.object(test_set_index, "s3_client", s3),
        ):
            mock_table = MagicMock()
            mock_table.query.return_value = {
                "Items": [
                    {
                        "testSetId": "ts1",
                        "versionNumber": 2,
                        "label": "v2",
                        "fileCount": 12,
                        "createdAt": "2026-01-02T00:00:00Z",
                    },
                    {
                        "testSetId": "ts1",
                        "versionNumber": 1,
                        "label": "v1",
                        "fileCount": 10,
                        "createdAt": "2026-01-01T00:00:00Z",
                    },
                ]
            }
            mock_boto3.resource.return_value.Table.return_value = mock_table

            result = test_set_index.get_test_set_versions({"testSetId": "ts1"})

            assert [r["version"] for r in result] == [1, 2]  # ascending
            assert result[0]["label"] == "v1"
            assert result[1]["fileCount"] == 12
            # Probed per version, not inferred from the row.
            assert [r["hasStoredLabels"] for r in result] == [True, True]

    # -- Membership editing: remove ---------------------------------------

    @patch.dict(
        os.environ, {"TRACKING_TABLE": "test-table", "TEST_SET_BUCKET": "ts-bucket"}
    )
    def test_remove_documents_deletes_input_and_baseline_and_recounts(self):
        # Patches the module-level client, which is the one configured for the
        # private-VPC endpoint; a locally-constructed client would bypass it.
        s3 = MagicMock()
        with (
            patch.object(test_set_index.db_client, "get_item") as mock_get,
            patch.object(test_set_index, "boto3") as mock_boto3,
            patch.object(test_set_index, "s3_client", s3),
            patch.object(test_set_index, "_validate_test_set_files") as mock_validate,
        ):
            mock_get.return_value = {
                "id": "ts1",
                "name": "TS One",
                "status": "COMPLETED",
                "createdAt": "2026-01-01T00:00:00Z",
            }
            # baseline folder for doc.pdf has one nested result.json
            paginator = MagicMock()
            paginator.paginate.return_value = [
                {"Contents": [{"Key": "ts1/baseline/doc.pdf/sections/1/result.json"}]}
            ]
            s3.get_paginator.return_value = paginator
            mock_table = MagicMock()

            def _resource(name):
                return MagicMock(Table=MagicMock(return_value=mock_table))

            mock_boto3.client.return_value = s3
            mock_boto3.resource.side_effect = _resource
            mock_validate.return_value = {"valid": True, "input_count": 4}

            result = test_set_index.remove_documents_from_test_set(
                {"testSetId": "ts1", "fileNames": ["doc.pdf"]}
            )

            # Deleted both the input object and the baseline result
            deleted_keys = set()
            for call in s3.delete_objects.call_args_list:
                for obj in call.kwargs["Delete"]["Objects"]:
                    deleted_keys.add(obj["Key"])
            assert "ts1/input/doc.pdf" in deleted_keys
            assert "ts1/baseline/doc.pdf/sections/1/result.json" in deleted_keys
            # fileCount updated to the recounted value
            assert result["fileCount"] == 4
            update_kwargs = mock_table.update_item.call_args.kwargs
            assert update_kwargs["ExpressionAttributeValues"][":c"] == 4

    def test_remove_documents_nonexistent_test_set_raises(self):
        with patch.object(test_set_index.db_client, "get_item") as mock_get:
            mock_get.return_value = None
            with pytest.raises(
                test_set_index.ResourceNotFound, match="Test set 'ghost' not found"
            ):
                test_set_index.remove_documents_from_test_set(
                    {"testSetId": "ghost", "fileNames": ["a.pdf"]}
                )

    # -- Unlabeled sets (the draft-labeling on-ramp) -----------------------

    def test_validation_allows_a_set_with_no_baseline_when_opted_in(self):
        """'Upload documents only' is a valid set awaiting draft labels."""
        s3 = Mock()
        s3.get_paginator.return_value.paginate.side_effect = lambda **kw: (
            [{"Contents": [{"Key": "ts1/input/a.pdf"}, {"Key": "ts1/input/b.pdf"}]}]
            if "input" in kw["Prefix"]
            else [{}]
        )

        strict = test_set_index._validate_test_set_files(s3, "bucket", "ts1")
        assert strict["valid"] is False
        assert strict["error"] == "No baseline files found"

        relaxed = test_set_index._validate_test_set_files(
            s3, "bucket", "ts1", allow_unlabeled=True
        )
        assert relaxed["valid"] is True
        assert relaxed["labeled"] is False
        assert relaxed["input_count"] == 2

    def test_validation_still_rejects_a_partially_labeled_set(self):
        """A missing baseline for *some* docs is a botched upload, not a flow."""
        s3 = Mock()
        s3.get_paginator.return_value.paginate.side_effect = lambda **kw: (
            [{"Contents": [{"Key": "ts1/input/a.pdf"}, {"Key": "ts1/input/b.pdf"}]}]
            if "input" in kw["Prefix"]
            else [{"Contents": [{"Key": "ts1/baseline/a.pdf/sections/1/result.json"}]}]
        )
        result = test_set_index._validate_test_set_files(
            s3, "bucket", "ts1", allow_unlabeled=True
        )
        assert result["valid"] is False
        assert "b.pdf" in result["error"]

    def test_structure_check_no_longer_requires_a_baseline_folder(self):
        """Discovery must see documents-only sets, not skip them entirely."""
        s3 = Mock()
        s3.head_object.side_effect = Exception("no .uploading marker")
        s3.list_objects_v2.return_value = {"KeyCount": 1}
        assert test_set_index._is_valid_test_set_structure(s3, "bucket", "ts1") is True
        # Only the input/ prefix is consulted now.
        prefixes = [c.kwargs["Prefix"] for c in s3.list_objects_v2.call_args_list]
        assert prefixes == ["ts1/input/"]

    # -- Draft labeling ---------------------------------------------------

    def test_min_confidence_walks_nested_explainability(self):
        """Confidence leaves are nested irregularly; take the true minimum."""
        payload = [
            {
                "vendor": {"confidence": 0.95},
                "line_items": [
                    {"amount": {"confidence": 0.71}},
                    {"amount": {"confidence": 0.88}},
                ],
            }
        ]
        assert test_set_index._min_confidence(payload) == 0.71
        # No confidence anywhere is distinct from confidence 0.
        assert test_set_index._min_confidence({"vendor": {}}) is None
        assert test_set_index._min_confidence(None) is None

    def test_min_confidence_ignores_booleans(self):
        """A bool is an int in Python; it must not be read as a score."""
        assert test_set_index._min_confidence({"f": {"confidence": True}}) is None

    def test_min_confidence_handles_the_real_pipeline_shape(self):
        """Compound fields nest another level (PayPeriod.StartDate on a payslip).

        In explainability_info, confidence sits beside
        confidence_threshold/geometry/ocr_confidence — none of which may be
        mistaken for the score.
        """
        payload = [
            {
                "EmployeeName": {
                    "confidence": 0.999,
                    "confidence_threshold": 0.8,
                    "geometry": [{"boundingBox": {"left": 0.07}, "page": 1}],
                    "geometry_source": "ocr",
                    "ocr_confidence": 0.999,
                },
                "PayPeriod": {
                    "StartDate": {"confidence": 0.994, "confidence_threshold": 0.8},
                    "EndDate": {"confidence": 0.998, "confidence_threshold": 0.8},
                },
            }
        ]
        assert test_set_index._min_confidence(payload) == 0.994
        assert test_set_index._confidence_threshold(payload) == 0.8

    def test_confidence_threshold_tracks_the_weakest_field(self):
        """The reported threshold must belong to the field minConfidence reports."""
        payload = [
            {
                "a": {"confidence": 0.99, "confidence_threshold": 0.5},
                "b": {"confidence": 0.60, "confidence_threshold": 0.9},
            }
        ]
        assert test_set_index._min_confidence(payload) == 0.60
        assert test_set_index._confidence_threshold(payload) == 0.9
        # Absent thresholds stay absent rather than defaulting server-side.
        assert (
            test_set_index._confidence_threshold([{"a": {"confidence": 0.6}}]) is None
        )
        assert test_set_index._confidence_threshold(None) is None

    def test_min_confidence_ignores_fields_the_document_does_not_have(self):
        """Regression: a blank field must not score the whole document 0.0.

        A W-2 with no locality gets confidence 0.0 on locality_name — a correct
        reading of an empty box, not a bad extraction. Taking the raw minimum makes
        a sparsely-populated document score 0.0 while every populated field scores
        above 0.99.
        """
        explainability = [
            {
                "employer_name": {"confidence": 0.997},
                "locality_name": {
                    "confidence": 0.0,
                    "confidence_reason": "No locality name found in OCR results",
                },
                "allocated_tips": {"confidence": 0.0},
            }
        ]
        inference = {
            "employer_name": "CloudNest Technologies, Inc.",
            "locality_name": None,
            "allocated_tips": None,
        }

        # Without the values there is no way to tell absent from uncertain.
        assert test_set_index._min_confidence(explainability) == 0.0
        # With them, the score describes the fields that actually carry data.
        assert test_set_index._min_confidence(explainability, inference) == 0.997

    def test_min_confidence_still_counts_populated_low_confidence_fields(self):
        """Exclusion must not hide genuine uncertainty — only absence."""
        explainability = [
            {
                "good": {"confidence": 0.99},
                "shaky": {"confidence": 0.42},
                "blank": {"confidence": 0.0},
            }
        ]
        inference = {"good": "yes", "shaky": "maybe", "blank": None}
        assert test_set_index._min_confidence(explainability, inference) == 0.42

    def test_min_confidence_reports_zero_when_everything_is_absent(self):
        """An entirely empty extraction is genuinely bad — don't report "no data"."""
        explainability = [{"a": {"confidence": 0.0}, "b": {"confidence": 0.0}}]
        assert (
            test_set_index._min_confidence(explainability, {"a": None, "b": ""}) == 0.0
        )

    def test_min_confidence_treats_empty_containers_as_absent(self):
        explainability = [{"rows": {"confidence": 0.0}, "name": {"confidence": 0.95}}]
        inference = {"rows": [], "name": "Acme"}
        assert test_set_index._min_confidence(explainability, inference) == 0.95

    def test_confidence_threshold_follows_the_same_exclusion(self):
        """The threshold must belong to the field the score now reports."""
        explainability = [
            {
                "blank": {"confidence": 0.0, "confidence_threshold": 0.5},
                "real": {"confidence": 0.8, "confidence_threshold": 0.9},
            }
        ]
        inference = {"blank": None, "real": "x"}
        assert test_set_index._min_confidence(explainability, inference) == 0.8
        assert test_set_index._confidence_threshold(explainability, inference) == 0.9

    def test_alert_counts_uses_each_field_own_threshold(self):
        """A field is an alert relative to its own bar, not a global one.

        0.85 passes under a 0.8 threshold and fails under 0.9, so counting against
        a single constant would contradict the assessment config on one of them.
        """
        explainability = [
            {
                "passes": {"confidence": 0.85, "confidence_threshold": 0.8},
                "fails": {"confidence": 0.85, "confidence_threshold": 0.9},
            }
        ]
        assert test_set_index._alert_counts(explainability) == (1, 2)

    def test_alert_counts_falls_back_to_the_default_threshold(self):
        """Assessment output without thresholds still has to yield a count."""
        explainability = [{"a": {"confidence": 0.95}, "b": {"confidence": 0.5}}]
        assert test_set_index._alert_counts(explainability) == (1, 2)

    def test_alert_counts_excludes_absent_fields(self):
        """Same reason as _min_confidence: a blank box is not an alert.

        Counting it would make every sparsely-populated form look like it needed
        review.
        """
        explainability = [
            {
                "employer_name": {"confidence": 0.997},
                "locality_name": {"confidence": 0.0},
                "shaky": {"confidence": 0.3},
            }
        ]
        inference = {
            "employer_name": "CloudNest",
            "locality_name": None,
            "shaky": "maybe",
        }
        assert test_set_index._alert_counts(explainability) == (2, 3)
        assert test_set_index._alert_counts(explainability, inference) == (1, 2)

    def test_one_blank_table_cell_does_not_excuse_the_whole_column(self):
        """Absent-field exclusion is per occurrence, not per field name.

        Keying on the bare leaf name meant one empty Description in a transaction
        table excluded *every* Description score from minConfidence and alertCount —
        understating review need on precisely the table-heavy documents (bank
        statements) this feature exists for.
        """
        explainability = [
            {
                "Transactions": [
                    {
                        "Description": {"confidence": 0.0},
                        "Amount": {"confidence": 0.99},
                    },
                    {
                        "Description": {"confidence": 0.4},
                        "Amount": {"confidence": 0.98},
                    },
                    {
                        "Description": {"confidence": 0.3},
                        "Amount": {"confidence": 0.97},
                    },
                ]
            }
        ]
        inference = {
            "Transactions": [
                {"Description": None, "Amount": "-44.00"},
                {"Description": "Online Retail", "Amount": "-12.00"},
                {"Description": "Transport", "Amount": "-57.00"},
            ]
        }
        # Row 0's blank Description is excluded; rows 1 and 2 still alert.
        alerts, fields = test_set_index._alert_counts(explainability, inference)
        assert (alerts, fields) == (2, 5)
        # And the weakest *populated* field drives the headline, not the blank one.
        assert test_set_index._min_confidence(explainability, inference) == 0.3

    def test_alert_counts_reports_none_without_confidence_data(self):
        """None means "no confidence data", which is not the same as zero alerts."""
        assert test_set_index._alert_counts(None) == (None, None)
        assert test_set_index._alert_counts({"vendor": {}}) == (None, None)

    def test_generate_draft_labels_delegates_to_the_test_runner(self, labeling_env):
        table, _ = labeling_env
        _seed_test_set(table, "ts1", fileCount=2)

        lambda_client = MagicMock()
        lambda_client.invoke.return_value = {
            "Payload": Mock(read=lambda: json.dumps({"testRunId": "ts1-run"}).encode())
        }
        with patch.object(test_set_index.boto3, "client", return_value=lambda_client):
            result = test_set_index.generate_draft_labels(
                {"input": {"testSetId": "ts1"}},
                {"identity": {"claims": {"email": "me@example.com"}}},
            )

        assert result["jobId"] == "ts1-run"
        assert result["status"] == "RUNNING"
        assert result["total"] == 2
        # The run is created by the test runner (one owner of config capture and
        # version pinning), invoked without an identity as a trusted service call.
        payload = json.loads(lambda_client.invoke.call_args.kwargs["Payload"])
        assert payload["info"]["fieldName"] == "startTestRun"
        assert payload["arguments"]["input"]["testSetId"] == "ts1"
        assert "identity" not in payload
        # Job item recorded under the test set, and the set marked as labeling.
        job = table.get_item(Key={"PK": "testset#ts1", "SK": "labeljob#ts1-run"})[
            "Item"
        ]
        assert job["startedBy"] == "me@example.com"
        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert meta["labelJobStatus"] == "RUNNING"

    def test_generate_draft_labels_rejects_an_empty_test_set(self, labeling_env):
        table, _ = labeling_env
        _seed_test_set(table, "ts1", fileCount=0)
        with pytest.raises(Exception, match="no documents to label"):
            test_set_index.generate_draft_labels({"input": {"testSetId": "ts1"}})

    def test_harvest_writes_draft_labels_with_confidence(self, labeling_env):
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        uri = _seed_pipeline_result(
            s3,
            "ts1-run/a.pdf/sections/1/result.json",
            {"vendor": "Acme"},
            [{"vendor": {"confidence": 0.42, "confidence_threshold": 0.8}}],
        )
        _seed_completed_run(
            table,
            "ts1-run",
            "ts1",
            ["a.pdf"],
            {"a.pdf": [{"Id": "1", "OutputJSONUri": uri}]},
        )
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#ts1-run",
                "testSetId": "ts1",
                "jobId": "ts1-run",
                "status": "RUNNING",
                "total": 1,
                "labeled": 0,
            }
        )

        result = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": "ts1-run"}
        )

        assert result["status"] == "COMPLETED"
        assert result["labeled"] == 1
        # Written to the baseline layout the GT editor and scoring already read.
        body = json.loads(
            s3.get_object(
                Bucket="test-set-bucket",
                Key="ts1/baseline/a.pdf/sections/1/result.json",
            )["Body"].read()
        )
        assert body["inference_result"] == {"vendor": "Acme"}
        assert body["labelSource"] == "draft-machine"
        assert body["minConfidence"] == 0.42
        assert body["confidenceThreshold"] == 0.8
        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert meta["labelState"] == "draft"

    def test_harvest_never_overwrites_a_human_reviewed_label(self, labeling_env):
        """Re-running draft labeling must not destroy confirmed ground truth."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        reviewed = {
            "inference_result": {"vendor": "Corrected By Human"},
            "labelSource": "reviewed-human",
        }
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=json.dumps(reviewed).encode(),
        )
        uri = _seed_pipeline_result(
            s3, "ts1-run/a.pdf/sections/1/result.json", {"vendor": "Machine Guess"}
        )
        _seed_completed_run(
            table,
            "ts1-run",
            "ts1",
            ["a.pdf"],
            {"a.pdf": [{"Id": "1", "OutputJSONUri": uri}]},
        )
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#ts1-run",
                "testSetId": "ts1",
                "jobId": "ts1-run",
                "status": "RUNNING",
                "total": 1,
                "labeled": 0,
            }
        )

        test_set_index.get_draft_label_job({"testSetId": "ts1", "jobId": "ts1-run"})

        body = json.loads(
            s3.get_object(
                Bucket="test-set-bucket",
                Key="ts1/baseline/a.pdf/sections/1/result.json",
            )["Body"].read()
        )
        assert body["inference_result"] == {"vendor": "Corrected By Human"}
        assert body["labelSource"] == "reviewed-human"

    def test_harvest_treats_an_uploaded_baseline_as_human_owned(self, labeling_env):
        """A hand-uploaded baseline has no labelSource; never silently replace it."""
        table, s3 = labeling_env
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=json.dumps({"inference_result": {"vendor": "Uploaded GT"}}).encode(),
        )
        assert (
            test_set_index._existing_label_is_human(
                "test-set-bucket", "ts1/baseline/a.pdf/sections/1/result.json"
            )
            is True
        )
        # But a missing label is fair game.
        assert (
            test_set_index._existing_label_is_human("test-set-bucket", "ts1/nope.json")
            is False
        )
        # And a previous machine draft is replaceable, so re-running picks up a
        # newer config.
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/b.pdf/sections/1/result.json",
            Body=json.dumps({"labelSource": "draft-machine"}).encode(),
        )
        assert (
            test_set_index._existing_label_is_human(
                "test-set-bucket", "ts1/baseline/b.pdf/sections/1/result.json"
            )
            is False
        )

    def test_a_failed_document_does_not_hold_the_job_open_forever(self, labeling_env):
        """A terminal document is resolved-with-error, not pending.

        Counting it as pending kept the job RUNNING indefinitely, and every caller
        that displays a job drives the harvest on a timer — so the workspace
        re-polled every 5s forever, each tick re-reading the set, and the "labeling
        in progress" banner never cleared.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=2)
        uri = _seed_pipeline_result(
            s3, "ts1-run/a.pdf/sections/1/result.json", {"vendor": "Acme"}
        )
        _seed_completed_run(
            table,
            "ts1-run",
            "ts1",
            ["a.pdf", "b.pdf"],
            {"a.pdf": [{"Id": "1", "OutputJSONUri": uri}]},
        )
        table.put_item(
            Item={
                "PK": "doc#ts1-run/b.pdf",
                "SK": "none",
                "ObjectStatus": "FAILED",
                "Sections": [],
            }
        )
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#ts1-run",
                "testSetId": "ts1",
                "jobId": "ts1-run",
                "status": "RUNNING",
                "total": 2,
                "labeled": 0,
            }
        )

        result = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": "ts1-run"}
        )
        assert result["status"] == "COMPLETED"
        assert result["labeled"] == 1
        # The count is what explains why labeled < total.
        assert result["failedDocuments"] == 1
        # And it is not retried on the next poll.
        job = table.get_item(Key={"PK": "testset#ts1", "SK": "labeljob#ts1-run"})[
            "Item"
        ]
        assert job["failedFiles"] == ["b.pdf"]

    def test_a_job_whose_every_document_failed_is_marked_failed(self, labeling_env):
        """Nothing harvested and nothing left to wait for is a failure, not success."""
        table, _ = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        _seed_completed_run(table, "ts1-run", "ts1", ["a.pdf"], {})
        table.put_item(
            Item={
                "PK": "doc#ts1-run/a.pdf",
                "SK": "none",
                "ObjectStatus": "ABORTED",
                "Sections": [],
            }
        )
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#ts1-run",
                "testSetId": "ts1",
                "jobId": "ts1-run",
                "status": "RUNNING",
                "total": 1,
                "labeled": 0,
            }
        )

        result = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": "ts1-run"}
        )
        assert result["status"] == "FAILED"
        assert "failed processing" in (result["error"] or "")
        # labelState must not advance to "draft" — there are no drafts.
        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert meta.get("labelState") != "draft"

    def test_a_missing_tracking_record_is_pending_until_the_job_is_stale(
        self, labeling_env
    ):
        """Absence cannot be told from "not started yet", so it waits — for a while."""
        table, _ = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        # Deliberately no doc# item for a.pdf: the copy never produced one.
        table.put_item(
            Item={
                "PK": "testrun#ts1-run",
                "SK": "metadata",
                "TestSetId": "ts1",
                "Files": ["a.pdf"],
                "Status": "RUNNING",
            }
        )
        job_item = {
            "PK": "testset#ts1",
            "SK": "labeljob#ts1-run",
            "testSetId": "ts1",
            "jobId": "ts1-run",
            "status": "RUNNING",
            "total": 1,
            "labeled": 0,
            # Relative, not hardcoded: a fixed date silently ages past the
            # staleness window and the test starts asserting the opposite case.
            "createdAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
        table.put_item(Item=job_item)
        assert (
            test_set_index.get_draft_label_job(
                {"testSetId": "ts1", "jobId": "ts1-run"}
            )["status"]
            == "RUNNING"
        )

        # Same job, long past any plausible processing time.
        job_item["createdAt"] = (
            (
                datetime.now(timezone.utc)
                - timedelta(hours=test_set_index.STALE_LABEL_JOB_HOURS + 1)
            )
            .isoformat()
            .replace("+00:00", "Z")
        )
        job_item["status"] = "RUNNING"
        table.put_item(Item=job_item)
        result = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": "ts1-run"}
        )
        assert result["status"] == "FAILED"
        assert result["failedDocuments"] == 1

    def test_harvest_stays_running_while_documents_are_pending(self, labeling_env):
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=2)
        uri = _seed_pipeline_result(
            s3, "ts1-run/a.pdf/sections/1/result.json", {"vendor": "Acme"}
        )
        _seed_completed_run(
            table,
            "ts1-run",
            "ts1",
            ["a.pdf", "b.pdf"],
            {"a.pdf": [{"Id": "1", "OutputJSONUri": uri}]},
        )
        # b.pdf hasn't finished processing yet.
        table.put_item(
            Item={
                "PK": "doc#ts1-run/b.pdf",
                "SK": "none",
                "ObjectStatus": "RUNNING",
                "Sections": [],
            }
        )
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#ts1-run",
                "testSetId": "ts1",
                "jobId": "ts1-run",
                "status": "RUNNING",
                "total": 2,
                "labeled": 0,
            }
        )

        result = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": "ts1-run"}
        )
        assert result["status"] == "RUNNING"
        assert result["labeled"] == 1

    def test_harvest_does_not_re_read_documents_it_already_copied(self, labeling_env):
        """Each poll must only do the work that is new.

        Harvesting is several S3 calls per section, and every caller that shows a
        job drives it. Re-copying finished documents made a large set slower to
        harvest the closer it got to done.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=2)
        uris = {
            name: _seed_pipeline_result(
                s3, f"ts1-run/{name}/sections/1/result.json", {"vendor": name}
            )
            for name in ("a.pdf", "b.pdf")
        }
        _seed_completed_run(
            table,
            "ts1-run",
            "ts1",
            ["a.pdf", "b.pdf"],
            {name: [{"Id": "1", "OutputJSONUri": uri}] for name, uri in uris.items()},
        )
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#ts1-run",
                "testSetId": "ts1",
                "jobId": "ts1-run",
                "status": "RUNNING",
                "total": 2,
                "labeled": 0,
                # a.pdf was copied by an earlier poll.
                "harvestedFiles": ["a.pdf"],
            }
        )

        read_keys = []
        real_get = test_set_index.s3_client.get_object

        def spy(**kwargs):
            read_keys.append(kwargs.get("Key"))
            return real_get(**kwargs)

        test_set_index.s3_client.get_object = spy
        try:
            result = test_set_index.get_draft_label_job(
                {"testSetId": "ts1", "jobId": "ts1-run"}
            )
        finally:
            test_set_index.s3_client.get_object = real_get

        assert not any("a.pdf" in key for key in read_keys), read_keys
        assert any("b.pdf" in key for key in read_keys), read_keys
        # Progress still counts the whole set, not just this pass.
        assert result["status"] == "COMPLETED"
        assert result["labeled"] == 2
        job = table.get_item(Key={"PK": "testset#ts1", "SK": "labeljob#ts1-run"})[
            "Item"
        ]
        assert sorted(job["harvestedFiles"]) == ["a.pdf", "b.pdf"]

    def _two_document_labeling_job(self, table, s3, seed_job=None):
        """Seed a two-document job and return the stored job row.

        The row is returned as it is stored, so a test can hold it as a snapshot,
        let another writer move the row, and then hand the snapshot to the harvest
        -- which is how the caller reaches it in production: `get_draft_label_job`
        and `_harvest_active_label_job` both read the row and pass it in.
        """
        _seed_test_set(table, "ts1", fileCount=2)
        uris = {
            name: _seed_pipeline_result(
                s3, f"ts1-run/{name}/sections/1/result.json", {"vendor": name}
            )
            for name in ("a.pdf", "b.pdf")
        }
        _seed_completed_run(
            table,
            "ts1-run",
            "ts1",
            ["a.pdf", "b.pdf"],
            {name: [{"Id": "1", "OutputJSONUri": uri}] for name, uri in uris.items()},
        )
        item = {
            "PK": "testset#ts1",
            "SK": "labeljob#ts1-run",
            "testSetId": "ts1",
            "jobId": "ts1-run",
            "status": "RUNNING",
            "total": 2,
            "labeled": 0,
        }
        item.update(seed_job or {})
        table.put_item(Item=item)
        return table.get_item(Key={"PK": "testset#ts1", "SK": "labeljob#ts1-run"})[
            "Item"
        ]

    def _stored_job(self, table):
        return table.get_item(Key={"PK": "testset#ts1", "SK": "labeljob#ts1-run"})[
            "Item"
        ]

    def test_an_overlapping_harvest_does_not_lose_the_files_it_recorded(
        self, labeling_env
    ):
        """Two harvests of one job must not discard each other's progress.

        `harvestedFiles` accumulates and used to be written back whole with no
        condition, so the second writer erased the first's entries. This is the
        ordinary case rather than an edge: three UI components poll a running job
        on a five-second timer, so a job shown in two places is harvested twice.

        The interleaving is exact rather than raced, and needs no interception to
        be so. The snapshot the harvest is given is read *before* the competing
        write lands, which is precisely the window the defect lives in -- the
        caller reads the row and passes it in, so a stale snapshot is the thing the
        production code actually holds.

        The losing pass is out of time, which is what makes the loss observable at
        all and is a measured rather than a decorative detail. A pass that still
        has budget simply re-copies the document the winner already did -- the copy
        is idempotent -- so the merged set comes out right either way and the
        assertion passes against the defect. Exhausting the budget is the realistic
        version of the same overlap: the harvest is bounded at
        HARVEST_TIME_BUDGET_SECONDS precisely because a large set cannot finish in
        one pass, so one poller timing out while another completes is the case the
        budget exists for.
        """
        table, s3 = labeling_env
        stale_job = self._two_document_labeling_job(table, s3)

        # Another harvest of the same job finishes b.pdf and records it.
        table.update_item(
            Key={"PK": "testset#ts1", "SK": "labeljob#ts1-run"},
            UpdateExpression="SET harvestedFiles = :h, labeled = :n",
            ExpressionAttributeValues={":h": ["b.pdf"], ":n": 1},
        )

        test_set_index._harvest_label_job(stale_job, deadline=time.monotonic() - 1)

        job = self._stored_job(table)
        assert sorted(job["harvestedFiles"]) == ["b.pdf"], (
            "the overlapping harvest's progress was discarded"
        )
        # `labeled` is derived from the merged set, so it has to follow it.
        assert job["labeled"] == 1
        # a.pdf is still outstanding, so the job is correctly still running.
        assert job["status"] == "RUNNING"

    def test_a_merged_harvest_still_completes_the_job(self, labeling_env):
        """The merge must settle the derived status, not only the lists.

        Stated honestly about its own reach: measured against the unguarded write
        this one still passes, because a pass with budget left re-copies the
        document the winner already did -- the copy is idempotent -- so the stored
        set comes out right either way. It is a check that the merge path produces
        a coherent row, not a discriminator for the guard.
        `test_a_document_the_winner_resolved_stops_counting_as_pending` is the
        status assertion that does fail without the fix, and the two sit together
        for that reason.
        """
        table, s3 = labeling_env
        stale_job = self._two_document_labeling_job(table, s3)
        table.update_item(
            Key={"PK": "testset#ts1", "SK": "labeljob#ts1-run"},
            UpdateExpression="SET harvestedFiles = :h",
            ExpressionAttributeValues={":h": ["b.pdf"]},
        )

        test_set_index._harvest_label_job(stale_job)

        job = self._stored_job(table)
        assert sorted(job["harvestedFiles"]) == ["a.pdf", "b.pdf"]
        assert job["labeled"] == 2
        assert job["status"] == "COMPLETED"

    def test_a_document_the_winner_resolved_stops_counting_as_pending(
        self, labeling_env
    ):
        """The one assertion that `pending_files` exists for.

        Pending documents are tracked by name rather than counted so the winner's
        lists can be subtracted from them exactly. The case that needs it is a pass
        that is *still waiting* on a document the winner has already resolved: with
        a bare count, the subtraction cannot be expressed, the pass reports RUNNING
        on a job that is finished, and the row's own status contradicts its lists
        until the next poll rewrites it.

        `b.pdf` is deliberately left un-processed in the tracking table, so this
        pass counts it pending rather than harvesting it -- which is what the other
        merge tests cannot reproduce, because in those the pass resolves every
        document itself and the subtraction is a no-op.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=2)
        uri = _seed_pipeline_result(
            s3, "ts1-run/a.pdf/sections/1/result.json", {"vendor": "a.pdf"}
        )
        _seed_completed_run(
            table,
            "ts1-run",
            "ts1",
            ["a.pdf", "b.pdf"],
            {"a.pdf": [{"Id": "1", "OutputJSONUri": uri}]},
        )
        # b.pdf has no COMPLETED tracking record, so this pass waits on it.
        table.put_item(
            Item={
                "PK": "doc#ts1-run/b.pdf",
                "SK": "none",
                "ObjectStatus": "RUNNING",
            }
        )
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#ts1-run",
                "testSetId": "ts1",
                "jobId": "ts1-run",
                "status": "RUNNING",
                "total": 2,
                "labeled": 0,
            }
        )
        stale_job = self._stored_job(table)

        # Another harvest got b.pdf, which this pass cannot.
        table.update_item(
            Key={"PK": "testset#ts1", "SK": "labeljob#ts1-run"},
            UpdateExpression="SET harvestedFiles = :h",
            ExpressionAttributeValues={":h": ["b.pdf"]},
        )

        test_set_index._harvest_label_job(stale_job)

        job = self._stored_job(table)
        assert sorted(job["harvestedFiles"]) == ["a.pdf", "b.pdf"]
        assert job["labeled"] == 2
        assert job["status"] == "COMPLETED", (
            "the document the other harvest resolved was still counted as pending"
        )

    def test_an_overlapping_harvest_does_not_lose_a_recorded_failure(
        self, labeling_env
    ):
        """The sharper edge of the same loss.

        A dropped `failedFiles` entry does not merely cost a redundant S3 read:
        the next pass counts an already-failed document as pending, which is the
        state that leaves a job RUNNING forever with every poll re-reading the set.
        """
        table, s3 = labeling_env
        stale_job = self._two_document_labeling_job(table, s3)

        # Another harvest gave up on b.pdf.
        table.update_item(
            Key={"PK": "testset#ts1", "SK": "labeljob#ts1-run"},
            UpdateExpression="SET failedFiles = :f",
            ExpressionAttributeValues={":f": ["b.pdf"]},
        )

        test_set_index._harvest_label_job(stale_job)

        job = self._stored_job(table)
        assert sorted(job["failedFiles"]) == ["b.pdf"]
        assert sorted(job["harvestedFiles"]) == ["a.pdf", "b.pdf"]
        assert job["status"] == "COMPLETED"

    def test_an_uncontended_harvest_writes_once(self, labeling_env):
        """The guard must not cost a retry when nothing is competing.

        Asserted by counting writes, because a condition that never holds would
        otherwise be invisible here -- every content assertion in this class would
        still pass after a merge-and-retry.
        """
        table, s3 = labeling_env
        job = self._two_document_labeling_job(table, s3)
        real_update = test_set_index.db_client.update_item
        calls = []

        def spy(**kwargs):
            calls.append(kwargs.get("key"))
            return real_update(**kwargs)

        test_set_index.db_client.update_item = spy
        try:
            test_set_index._harvest_label_job(job)
        finally:
            test_set_index.db_client.update_item = real_update

        job_writes = [k for k in calls if k and k.get("SK") == "labeljob#ts1-run"]
        assert len(job_writes) == 1, calls
        assert sorted(self._stored_job(table)["harvestedFiles"]) == ["a.pdf", "b.pdf"]

    def test_a_row_that_keeps_moving_raises_rather_than_writing_blind(
        self, labeling_env
    ):
        """Exhausting the merge budget must not fall back to an unguarded write.

        A blind fallback would be the defect the guard exists to prevent, and the
        next poll five seconds later retries the whole pass harmlessly.
        """
        table, s3 = labeling_env
        stale_job = self._two_document_labeling_job(table, s3)
        real_get = test_set_index.db_client.get_item
        moves = iter(range(1, 100))

        def moving_get(key):
            item = real_get(key)
            if key.get("SK") == "labeljob#ts1-run":
                # Move the row again after every re-read, so no attempt can settle.
                table.update_item(
                    Key=key,
                    UpdateExpression="SET failedFiles = :f",
                    ExpressionAttributeValues={":f": [f"moved-{next(moves)}.pdf"]},
                )
            return item

        table.update_item(
            Key={"PK": "testset#ts1", "SK": "labeljob#ts1-run"},
            UpdateExpression="SET failedFiles = :f",
            ExpressionAttributeValues={":f": ["moved-0.pdf"]},
        )
        test_set_index.db_client.get_item = moving_get
        try:
            with pytest.raises(DynamoDBError) as excinfo:
                test_set_index._harvest_label_job(stale_job)
        finally:
            test_set_index.db_client.get_item = real_get
        assert excinfo.value.error_code == "ConditionalCheckFailedException"

    def test_the_progress_poll_reports_stored_state_rather_than_failing(
        self, labeling_env
    ):
        """The read path must not inherit the write path's refusal.

        Refusing to write blind is right inside the harvest and wrong at the
        resolver the UI polls on a timer: a condition that heals itself on the next
        poll would otherwise surface as an error on a read that works today, which
        is a behaviour change for a deployment nobody has touched. Measured through
        `get_draft_label_job` rather than asserted about it, because the harvest
        raising and the resolver propagating are two separate facts and only the
        second one is user-visible.

        Only the conditional rejection is absorbed. The sibling test below holds
        the other direction: any other DynamoDB failure still propagates.
        """
        table, s3 = labeling_env
        self._two_document_labeling_job(table, s3)
        real_get = test_set_index.db_client.get_item
        moves = iter(range(1, 100))

        def moving_get(key):
            item = real_get(key)
            if key.get("SK") == "labeljob#ts1-run":
                table.update_item(
                    Key=key,
                    UpdateExpression="SET failedFiles = :f",
                    ExpressionAttributeValues={":f": [f"moved-{next(moves)}.pdf"]},
                )
            return item

        test_set_index.db_client.get_item = moving_get
        try:
            result = test_set_index.get_draft_label_job(
                {"testSetId": "ts1", "jobId": "ts1-run"}
            )
        finally:
            test_set_index.db_client.get_item = real_get

        # The poll answers, and it answers about the row as stored rather than
        # about the view this pass could not commit.
        assert result["jobId"] == "ts1-run"
        assert result["status"] == "RUNNING"
        assert result["failedDocuments"] == 1

    def test_the_progress_poll_still_propagates_any_other_failure(self, labeling_env):
        """The absorbing `except` must be narrow, or it hides a real outage.

        Asserted by raising a *different* DynamoDB error from the same call: a bare
        `except DynamoDBError` here would swallow a throttle or a missing table and
        report a stale job as live progress.
        """
        table, s3 = labeling_env
        self._two_document_labeling_job(table, s3)
        real_harvest = test_set_index._harvest_label_job

        def failing_harvest(job, deadline=None):
            raise DynamoDBError("Update item failed: throttled", "ThrottlingException")

        test_set_index._harvest_label_job = failing_harvest
        try:
            with pytest.raises(DynamoDBError) as excinfo:
                test_set_index.get_draft_label_job(
                    {"testSetId": "ts1", "jobId": "ts1-run"}
                )
        finally:
            test_set_index._harvest_label_job = real_harvest
        assert excinfo.value.error_code == "ThrottlingException"

    def test_harvest_stops_at_its_deadline_and_stays_resumable(self, labeling_env):
        """A set too large for one pass must make partial progress, not time out.

        The resolver has 60s. Stopping short has to leave the job RUNNING with the
        finished documents recorded, so the next poll continues rather than
        restarting.
        """
        table, s3 = labeling_env
        names = ["a.pdf", "b.pdf", "c.pdf"]
        _seed_test_set(table, "ts1", fileCount=len(names))
        sections = {}
        for name in names:
            uri = _seed_pipeline_result(
                s3, f"ts1-run/{name}/sections/1/result.json", {"vendor": name}
            )
            sections[name] = [{"Id": "1", "OutputJSONUri": uri}]
        _seed_completed_run(table, "ts1-run", "ts1", names, sections)
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#ts1-run",
                "testSetId": "ts1",
                "jobId": "ts1-run",
                "status": "RUNNING",
                "total": len(names),
                "labeled": 0,
            }
        )
        job = table.get_item(Key={"PK": "testset#ts1", "SK": "labeljob#ts1-run"})[
            "Item"
        ]

        # The budget runs out after the first document.
        ticks = []

        def clock():
            ticks.append(None)
            return 0.0 if len(ticks) == 1 else 100.0

        with patch.object(test_set_index.time, "monotonic", clock):
            first = test_set_index._harvest_label_job(job, deadline=1.0)

        assert first["status"] == "RUNNING"
        assert first["labeled"] == 1
        assert first["harvestedFiles"] == ["a.pdf"]

        # No deadline on the follow-up: it finishes the remaining two.
        second = test_set_index._harvest_label_job(
            table.get_item(Key={"PK": "testset#ts1", "SK": "labeljob#ts1-run"})["Item"]
        )
        assert second["status"] == "COMPLETED"
        assert second["labeled"] == len(names)
        for name in names:
            s3.head_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/{name}/sections/1/result.json",
            )

    def test_harvest_marks_the_job_failed_when_the_run_fails(self, labeling_env):
        table, _ = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        table.put_item(
            Item={
                "PK": "testrun#ts1-run",
                "SK": "metadata",
                "TestSetId": "ts1",
                "Files": ["a.pdf"],
                "Status": "FAILED",
                "Error": "pipeline exploded",
            }
        )
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#ts1-run",
                "testSetId": "ts1",
                "jobId": "ts1-run",
                "status": "RUNNING",
                "total": 1,
                "labeled": 0,
            }
        )

        result = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": "ts1-run"}
        )
        assert result["status"] == "FAILED"
        assert result["error"] == "pipeline exploded"
        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert meta["labelJobStatus"] == "FAILED"

    def test_get_draft_label_job_unknown_job_raises(self, labeling_env):
        table, _ = labeling_env
        _seed_test_set(table, "ts1")
        with pytest.raises(
            test_set_index.ResourceNotFound, match="Labeling job 'nope' not found"
        ):
            test_set_index.get_draft_label_job({"testSetId": "ts1", "jobId": "nope"})

    def test_attach_label_metadata_takes_the_worst_field_and_source(self, labeling_env):
        """A document's confidence is its weakest field, across all sections."""
        _, s3 = labeling_env
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=json.dumps(
                {
                    "labelSource": "reviewed-human",
                    "explainability_info": [
                        {"f": {"confidence": 0.99, "confidence_threshold": 0.9}}
                    ],
                }
            ).encode(),
        )
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/2/result.json",
            Body=json.dumps(
                {
                    "labelSource": "draft-machine",
                    "explainability_info": [
                        {"f": {"confidence": 0.31, "confidence_threshold": 0.7}}
                    ],
                }
            ).encode(),
        )
        documents = [
            {
                "objectKey": "a.pdf",
                "sections": [
                    {
                        "sectionId": "1",
                        "baselineKey": "ts1/baseline/a.pdf/sections/1/result.json",
                    },
                    {
                        "sectionId": "2",
                        "baselineKey": "ts1/baseline/a.pdf/sections/2/result.json",
                    },
                ],
            },
            {"objectKey": "b.pdf", "sections": []},
        ]

        test_set_index._attach_label_metadata("test-set-bucket", documents)

        # Any draft section means the document is not fully reviewed.
        assert documents[0]["labelSource"] == "draft-machine"
        assert documents[0]["minConfidence"] == 0.31
        # The threshold reported is the weakest field's (section 2), not section 1's.
        assert documents[0]["confidenceThreshold"] == 0.7
        # No sections at all = unlabeled, not "confident".
        assert documents[1]["labelSource"] is None
        assert documents[1]["minConfidence"] is None
        assert documents[1]["confidenceThreshold"] is None

    # -- Review-effort estimator -------------------------------------------

    def test_estimate_review_effort_reports_prior_on_a_cold_set(self, labeling_env):
        """With no curve and no labels, the estimate must not look measured."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=2)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/b.pdf", Body=b"x")

        result = test_set_index.estimate_review_effort(
            {"testSetId": "ts1", "targetAccuracy": 99.0}
        )

        assert result["estimateConfidence"] == "prior"
        assert result["curveSource"] == "prior"
        assert result["totalDocs"] == 2
        # A prior-driven estimate reports a range, not a bare point value.
        assert result["docsToReviewLow"] <= result["docsToReview"]
        assert result["docsToReviewHigh"] >= result["docsToReview"]
        assert result["calibration"]["totalObservations"] == 0

    def test_estimate_review_effort_uses_the_stored_curve(self, labeling_env):
        """Observations recorded from review must change the estimate."""
        from idp_common.evaluation.curve_store import CurveStore

        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")

        # A review pass found the 0.3-confidence band is mostly wrong.
        CurveStore(table).add_observations("ts1", [(0.3, False)] * 40)

        result = test_set_index.estimate_review_effort({"testSetId": "ts1"})
        assert result["calibration"]["totalObservations"] == 40
        assert result["estimateConfidence"] in (
            "partially-measured",
            "unreliable",
        )

    def _seed_two_configs(self, table, s3):
        """A set drafted under prof-A, with curves for prof-A (all wrong at 0.3)
        and prof-B (all right at 0.3). The aggregate therefore holds 80 mixed
        observations; each per-configuration curve holds 40."""
        from idp_common.evaluation.curve_store import CurveStore

        _seed_test_set(table, "ts1", fileCount=1, labelJobId="job-a")
        table.put_item(
            Item={"PK": "testrun#job-a", "SK": "metadata", "ConfigVersion": "prof-A"}
        )
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        store = CurveStore(table)
        store.add_observations("ts1", [(0.3, False)] * 40, config_version="prof-A")
        store.add_observations("ts1", [(0.3, True)] * 40, config_version="prof-B")

    def test_estimate_reads_the_drafting_runs_configuration_curve(self, labeling_env):
        """#759: boundConfigVersion was never written, so the estimate always read
        the set-wide aggregate. The drafting run names the configuration; its own
        curve (40 observations) must be served, not the 80-observation blend."""
        table, s3 = labeling_env
        self._seed_two_configs(table, s3)

        result = test_set_index.estimate_review_effort({"testSetId": "ts1"})

        assert result["configVersion"] == "prof-A"
        assert result["configVersionSource"] == "drafting-run"
        assert result["curveSource"] == "config"
        assert result["calibration"]["totalObservations"] == 40

    def test_estimate_reads_the_drafting_revisions_curve_when_stamped(
        self, labeling_env
    ):
        """#698: the run item carries the revision fingerprint; the estimate must
        serve that revision family's curve and say so, and fall back to the
        profile's pooled curve (saying so) when the family has no observations."""
        from idp_common.evaluation.curve_store import CurveStore

        table, s3 = labeling_env
        self._seed_two_configs(table, s3)
        table.put_item(
            Item={
                "PK": "testrun#job-a",
                "SK": "metadata",
                "ConfigVersion": "prof-A",
                "ConfidenceFingerprint": "fpA",
            }
        )
        # no revision curve yet -> pooled profile curve, reported
        result = test_set_index.estimate_review_effort({"testSetId": "ts1"})
        assert result["confidenceFingerprint"] == "fpA"
        assert result["confidenceFingerprintSource"] == "drafting-run"
        assert result["curveSource"] == "config"
        assert result["calibration"]["totalObservations"] == 40
        # observations recorded for the revision family -> its own curve
        CurveStore(table).add_observations(
            "ts1", [(0.3, True)] * 10, config_version="prof-A", fingerprint="fpA"
        )
        result = test_set_index.estimate_review_effort({"testSetId": "ts1"})
        assert result["curveSource"] == "revision"
        assert result["calibration"]["totalObservations"] == 10

    def test_estimate_reports_mixed_revisions_and_serves_the_pooled_curve(
        self, labeling_env
    ):
        table, s3 = labeling_env
        self._seed_two_configs(table, s3)
        for run_id, fp in (("job-a", "fpA"), ("job-b", "fpB")):
            table.put_item(
                Item={
                    "PK": "testrun#" + run_id,
                    "SK": "metadata",
                    "ConfigVersion": "prof-A",
                    "ConfidenceFingerprint": fp,
                }
            )
            table.put_item(
                Item={
                    "PK": "testset#ts1",
                    "SK": "labeljob#" + run_id,
                    "testSetId": "ts1",
                    "jobId": run_id,
                    "status": "COMPLETED",
                    "configVersion": "prof-A",
                }
            )
        result = test_set_index.estimate_review_effort({"testSetId": "ts1"})
        assert result["configVersion"] == "prof-A"
        assert result["confidenceFingerprint"] is None
        assert result["confidenceFingerprintSource"] == "mixed-revisions"
        assert result["curveSource"] == "config"

    def test_estimate_treats_an_unstamped_drafting_run_as_unknown_not_same(
        self, labeling_env
    ):
        """Upgrade shape: 199 documents drafted before the stamp existed, one
        re-extracted after it. The one stamped run must not make the estimate serve
        that family's curve for labels whose family is unknown."""
        table, s3 = labeling_env
        self._seed_two_configs(table, s3)
        table.put_item(
            Item={"PK": "testrun#job-a", "SK": "metadata", "ConfigVersion": "prof-A"}
        )  # pre-stamp: no ConfidenceFingerprint
        table.put_item(
            Item={
                "PK": "testrun#job-b",
                "SK": "metadata",
                "ConfigVersion": "prof-A",
                "ConfidenceFingerprint": "fpB",
            }
        )
        for run_id in ("job-a", "job-b"):
            table.put_item(
                Item={
                    "PK": "testset#ts1",
                    "SK": "labeljob#" + run_id,
                    "testSetId": "ts1",
                    "jobId": run_id,
                    "status": "COMPLETED",
                    "configVersion": "prof-A",
                }
            )
        result = test_set_index.estimate_review_effort({"testSetId": "ts1"})
        assert result["confidenceFingerprint"] is None
        assert result["confidenceFingerprintSource"] == "partial"
        assert result["curveSource"] == "config"

    def test_harvest_copies_the_runs_fingerprint_onto_the_label(self, labeling_env):
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(
            Bucket="output-bucket",
            Key="ts1-run/a.pdf/sections/1/result.json",
            Body=json.dumps({"inference_result": {"vendor": "Acme"}}).encode(),
        )
        _seed_completed_run(
            table,
            "ts1-run",
            "ts1",
            ["a.pdf"],
            {
                "a.pdf": [
                    {
                        "Id": "1",
                        "OutputJSONUri": "s3://output-bucket/ts1-run/a.pdf/sections/1/result.json",
                    }
                ]
            },
        )
        table.update_item(
            Key={"PK": "testrun#ts1-run", "SK": "metadata"},
            UpdateExpression="SET ConfidenceFingerprint = :f, ConfigVersion = :v",
            ExpressionAttributeValues={":f": "fpA", ":v": "prof-A"},
        )
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#ts1-run",
                "testSetId": "ts1",
                "jobId": "ts1-run",
                "status": "RUNNING",
                "configVersion": "prof-A",
                "total": 1,
                "labeled": 0,
            }
        )
        test_set_index.get_draft_label_job({"testSetId": "ts1", "jobId": "ts1-run"})
        body = json.loads(
            s3.get_object(
                Bucket="test-set-bucket",
                Key="ts1/baseline/a.pdf/sections/1/result.json",
            )["Body"].read()
        )
        assert body["metadata"]["config_version"] == "prof-A"
        assert body["metadata"]["confidence_fingerprint"] == "fpA"

    def test_estimate_explicit_configuration_argument_wins(self, labeling_env):
        table, s3 = labeling_env
        self._seed_two_configs(table, s3)

        result = test_set_index.estimate_review_effort(
            {"testSetId": "ts1", "configVersion": "prof-B"}
        )

        assert result["configVersion"] == "prof-B"
        assert result["configVersionSource"] == "argument"
        assert result["curveSource"] == "config"
        assert result["calibration"]["totalObservations"] == 40

    def test_estimate_reports_the_aggregate_fallback_when_the_config_curve_is_empty(
        self, labeling_env
    ):
        """A configuration with no curve of its own still gets the set's aggregate
        (better than the global prior), but the estimate must SAY so: the number is
        measured, yet under configurations that may no longer exist."""
        table, s3 = labeling_env
        self._seed_two_configs(table, s3)

        result = test_set_index.estimate_review_effort(
            {"testSetId": "ts1", "configVersion": "prof-C"}
        )

        assert result["configVersion"] == "prof-C"
        assert result["curveSource"] == "aggregate"
        assert result["calibration"]["totalObservations"] == 80

    def test_estimate_with_no_identifiable_configuration_uses_the_aggregate(
        self, labeling_env
    ):
        from idp_common.evaluation.curve_store import CurveStore

        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)  # no labelJobId, no bound field
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        CurveStore(table).add_observations("ts1", [(0.3, False)] * 40)

        result = test_set_index.estimate_review_effort({"testSetId": "ts1"})

        assert result["configVersion"] is None
        assert result["configVersionSource"] is None
        assert result["curveSource"] == "aggregate"

    def test_estimate_reports_mixed_when_labeling_jobs_disagree(self, labeling_env):
        """#759 review: the labelJobId pointer is rewritten by every labeling job,
        including a one-document re-extract under another profile. Reading only
        the pointer would call prof-B's curve the set's own while the review
        observations sit under prof-A. All labeling jobs are read instead; when
        they disagree the aggregate is served and labeled 'mixed'."""
        table, s3 = labeling_env
        self._seed_two_configs(table, s3)
        for job, version in (("job-a", "prof-A"), ("job-b", "prof-B")):
            table.put_item(
                Item={"PK": "testset#ts1", "SK": f"labeljob#{job}", "jobId": job}
            )
            table.put_item(
                Item={
                    "PK": f"testrun#{job}",
                    "SK": "metadata",
                    "ConfigVersion": version,
                }
            )
        # The pointer names the LAST job (the one-document re-extract).
        table.update_item(
            Key={"PK": "testset#ts1", "SK": "metadata"},
            UpdateExpression="SET labelJobId = :j",
            ExpressionAttributeValues={":j": "job-b"},
        )

        result = test_set_index.estimate_review_effort({"testSetId": "ts1"})

        assert result["configVersion"] is None
        assert result["configVersionSource"] == "mixed"
        assert result["curveSource"] == "aggregate"
        assert result["calibration"]["totalObservations"] == 80

    def test_estimate_uses_the_sets_declared_configuration(self, labeling_env):
        """Sets created by the confbench planner or the synthetic-data generator
        carry meta.configVersion and no labeling job; the UI already treats it as
        the set's configuration, so the estimate must too."""
        from idp_common.evaluation.curve_store import CurveStore

        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1, configVersion="prof-B")
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        store = CurveStore(table)
        store.add_observations("ts1", [(0.3, False)] * 40, config_version="prof-A")
        store.add_observations("ts1", [(0.3, True)] * 40, config_version="prof-B")

        result = test_set_index.estimate_review_effort({"testSetId": "ts1"})

        assert result["configVersion"] == "prof-B"
        assert result["configVersionSource"] == "test-set"
        assert result["curveSource"] == "config"
        assert result["calibration"]["totalObservations"] == 40

    def test_estimate_survives_a_deleted_drafting_run(self, labeling_env):
        from idp_common.evaluation.curve_store import CurveStore

        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1, labelJobId="gone")
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        CurveStore(table).add_observations("ts1", [(0.3, False)] * 40)

        result = test_set_index.estimate_review_effort({"testSetId": "ts1"})

        assert result["configVersion"] is None
        assert result["configVersionSource"] is None
        assert result["curveSource"] == "aggregate"

    def test_estimate_review_effort_recommends_reviewing_everything_when_overconfident(
        self, labeling_env
    ):
        """The dangerous quadrant must not yield a small, confident-looking number."""
        from idp_common.evaluation.curve_store import CurveStore

        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        # Confident and wrong.
        CurveStore(table).add_observations("ts1", [(0.95, False)] * 60)

        result = test_set_index.estimate_review_effort({"testSetId": "ts1"})
        assert result["recommendReviewAll"] is True
        assert result["estimateConfidence"] == "unreliable"
        assert result["calibration"]["overconfident"] is True

    def test_estimate_review_effort_validates_its_inputs(self, labeling_env):
        table, _ = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        with pytest.raises(Exception, match="targetAccuracy"):
            test_set_index.estimate_review_effort(
                {"testSetId": "ts1", "targetAccuracy": 150}
            )
        with pytest.raises(test_set_index.ResourceNotFound, match="not found"):
            test_set_index.estimate_review_effort({"testSetId": "ghost"})

    def test_estimate_review_effort_includes_the_reliability_table(self, labeling_env):
        """The curve must be inspectable, not just a number."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")

        result = test_set_index.estimate_review_effort({"testSetId": "ts1"})
        assert len(result["reliabilityTable"]) == 10
        assert "burndown" in result

    # -- Annotation queue --------------------------------------------------

    def test_annotation_queue_is_worst_first(self, labeling_env):
        """Lowest confidence first — each review removes the most error."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=3)
        for name, conf in (("a.pdf", 0.95), ("b.pdf", 0.20), ("c.pdf", 0.60)):
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/{name}/sections/1/result.json",
                Body=json.dumps(
                    {
                        "labelSource": "draft-machine",
                        "explainability_info": [{"f": {"confidence": conf}}],
                    }
                ).encode(),
            )

        _build_queue_summaries(s3)

        result = test_set_index.get_annotation_queue({"testSetId": "ts1"}, None)

        order = [d["objectKey"] for d in result["documents"]]
        assert order == ["b.pdf", "c.pdf", "a.pdf"], order
        assert result["nextObjectKey"] == "b.pdf"
        assert result["totalDocs"] == 3
        assert result["remainingDocs"] == 3

    def test_annotation_queue_puts_unlabeled_documents_first(self, labeling_env):
        """An unlabeled document is the least trustworthy, not the most."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=2)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/labeled.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/labeled.pdf/sections/1/result.json",
            Body=json.dumps(
                {
                    "labelSource": "draft-machine",
                    "explainability_info": [{"f": {"confidence": 0.1}}],
                }
            ).encode(),
        )
        # No baseline at all for this one.
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/bare.pdf", Body=b"x")

        _build_queue_summaries(s3)

        result = test_set_index.get_annotation_queue({"testSetId": "ts1"}, None)
        assert result["documents"][0]["objectKey"] == "bare.pdf"

    def test_annotation_queue_excludes_reviewed_documents(self, labeling_env):
        """Reviewed work drops out of the queue but still counts as progress."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=2)
        for name, source in (
            ("done.pdf", "reviewed-human"),
            ("todo.pdf", "draft-machine"),
        ):
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/{name}/sections/1/result.json",
                Body=json.dumps(
                    {
                        "labelSource": source,
                        "explainability_info": [{"f": {"confidence": 0.4}}],
                    }
                ).encode(),
            )

        _build_queue_summaries(s3)

        result = test_set_index.get_annotation_queue({"testSetId": "ts1"}, None)
        assert [d["objectKey"] for d in result["documents"]] == ["todo.pdf"]
        assert result["reviewedDocs"] == 1
        assert result["remainingDocs"] == 1

        # ...and can be included explicitly for a progress view.
        withall = test_set_index.get_annotation_queue(
            {"testSetId": "ts1", "includeCompleted": True}, None
        )
        assert len(withall["documents"]) == 2

    def test_a_document_opened_by_key_is_returned_once_reviewed(self, labeling_env):
        """The annotation screen opens one document by key; a reviewed one must load.

        Filtering it out like a "next in queue" entry made the screen report the
        document as no longer in the test set right after it was annotated.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/done.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/done.pdf/sections/1/result.json",
            Body=json.dumps({"labelSource": "reviewed-human"}).encode(),
        )
        store = MagicMock()
        store.get.return_value = {}

        with (
            patch.object(
                test_set_index, "_ensure_summaries", return_value=("READY", 1)
            ),
            patch.object(test_set_index, "_doc_store", return_value=store),
        ):
            queue = test_set_index.get_annotation_queue(
                {"testSetId": "ts1", "objectKey": "done.pdf"}, None
            )

        (opened,) = queue["documents"]
        assert opened["objectKey"] == "done.pdf"
        assert opened["reviewed"] is True

    def test_annotation_queue_reflects_another_annotators_claim(self, labeling_env):
        """A claimed doc must drop out of everyone else's 'next in queue'.

        The claim is the document's assignment in the HITLTable (what
        assignTestSetDocuments and claimTestSetDocument write); the pipeline copy's
        record still supplies the review key and review status.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=2, labelJobId="run1")
        for name, conf in (("claimed.pdf", 0.1), ("free.pdf", 0.5)):
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/{name}/sections/1/result.json",
                Body=json.dumps(
                    {
                        "labelSource": "draft-machine",
                        "explainability_info": [{"f": {"confidence": conf}}],
                    }
                ).encode(),
            )
        for name in ("claimed.pdf", "free.pdf"):
            table.put_item(Item={"PK": f"doc#run1/{name}", "SK": "none"})
        store = _build_queue_summaries(s3)
        # Someone else holds the lowest-confidence document.
        store.assign(
            "ts1", "claimed.pdf", "other@example.com", assigned_by="a", time_limit=30
        )

        event = {
            "identity": {
                "claims": {"cognito:groups": ["Admin"], "email": "me@example.com"}
            }
        }
        result = test_set_index.get_annotation_queue({"testSetId": "ts1"}, event)

        by_key = {d["objectKey"]: d for d in result["documents"]}
        assert [d["objectKey"] for d in result["documents"]] == [
            "claimed.pdf",
            "free.pdf",
        ]
        assert by_key["claimed.pdf"]["claimedBy"] == "other@example.com"
        assert by_key["claimed.pdf"]["assignedTo"] == "other@example.com"
        assert by_key["claimed.pdf"]["available"] is False
        assert by_key["claimed.pdf"]["claimedByMe"] is False
        assert by_key["free.pdf"]["claimedBy"] is None
        assert by_key["free.pdf"]["available"] is True
        # Still worst-first in the listing, but "next" skips to what I can take.
        assert result["nextObjectKey"] == "free.pdf"
        assert result["claimedByOthers"] == 1

    def test_annotation_queue_marks_my_own_claim_as_available(self, labeling_env):
        """Resuming my own in-progress document must not be blocked."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1, labelJobId="run1")
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/mine.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/mine.pdf/sections/1/result.json",
            Body=json.dumps(
                {
                    "labelSource": "draft-machine",
                    "explainability_info": [{"f": {"confidence": 0.3}}],
                }
            ).encode(),
        )
        table.put_item(
            Item={
                "PK": "doc#run1/mine.pdf",
                "SK": "none",
                "HITLStatus": "InProgress",
            }
        )
        store = _build_queue_summaries(s3)
        # The claim is my assignment in the HITLTable (assign/claimTestSetDocument).
        store.assign(
            "ts1", "mine.pdf", "me@example.com", assigned_by="a", time_limit=30
        )

        event = {
            "identity": {
                "claims": {"cognito:groups": ["Admin"], "email": "me@example.com"}
            }
        }
        result = test_set_index.get_annotation_queue({"testSetId": "ts1"}, event)
        item = result["documents"][0]
        assert item["claimedBy"] == "me@example.com"
        assert item["claimedByMe"] is True
        assert item["reviewStatus"] == "InProgress"
        assert item["reviewObjectKey"] == "run1/mine.pdf"
        assert item["available"] is True
        assert result["nextObjectKey"] == "mine.pdf"

    def test_annotation_queue_denies_an_out_of_scope_annotator(self, labeling_env):
        """Scope is checked before the set is read, so nothing leaks."""
        from idp_common import testset_scope

        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        testset_scope.clear_scope_cache()

        event = {
            "identity": {
                "claims": {
                    "cognito:groups": ["Annotator"],
                    "email": "ann@example.com",
                }
            }
        }
        # No users table configured -> annotator has no resolvable scope -> denied.
        with pytest.raises(Exception, match="Unauthorized"):
            test_set_index.get_annotation_queue({"testSetId": "ts1"}, event)
        testset_scope.clear_scope_cache()

    def test_annotation_queue_validates_the_test_set_id(self, labeling_env):
        table, _ = labeling_env
        with pytest.raises(Exception, match="Invalid test set id"):
            test_set_index.get_annotation_queue({"testSetId": "../etc/passwd"}, None)

    def test_estimate_reports_the_real_set_size_not_the_sample_size(
        self, labeling_env, monkeypatch
    ):
        """Regression: a large set must not report its sampling cap as its size.

        Reporting MAX_DOCS_FOR_ESTIMATE as totalDocs understates the review work,
        the effort and the audit pool several-fold. fileCount is the set's size; the
        sampled confidences are only how much of it was inspected.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=2008)
        # Only three documents are sampled (the cap), and a fourth exists beyond it,
        # so the listing does not reach the end of the set.
        monkeypatch.setattr(test_set_index, "MAX_DOCS_FOR_ESTIMATE", 3)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/z.pdf", Body=b"x")
        for name in ("a.pdf", "b.pdf", "c.pdf"):
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/{name}/sections/1/result.json",
                Body=json.dumps(
                    {
                        "labelSource": "draft-machine",
                        "explainability_info": [{"f": {"confidence": 0.5}}],
                    }
                ).encode(),
            )

        result = test_set_index.estimate_review_effort({"testSetId": "ts1"})

        assert result["totalDocs"] == 2008
        assert result["sampledDocs"] == 3
        # Review depth and audit pool are bounded by the real size, not the sample.
        assert result["docsToReview"] <= 2008
        assert result["docsToReviewHigh"] <= 2008
        # The chart is capped, and still runs from no review to the whole set.
        depths = [p["docsReviewed"] for p in result["burndown"]]
        assert len(depths) == MAX_BURNDOWN_POINTS
        assert (depths[0], depths[-1]) == (0, 2008)
        assert result["docsToReview"] in depths

    def _seed_drafts(self, s3, confidences):
        for i, confidence in enumerate(confidences):
            name = f"d{i:04d}.pdf"
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/{name}/sections/1/result.json",
                Body=json.dumps(
                    {
                        "labelSource": "draft-machine",
                        "explainability_info": [{"f": {"confidence": confidence}}],
                    }
                ).encode(),
            )

    @pytest.mark.parametrize(
        "file_count, points",
        [
            # Below the cap: one point per review depth, 0..N.
            (120, 121),
            # At the cap: 499 documents have exactly 500 review depths.
            (MAX_BURNDOWN_POINTS - 1, MAX_BURNDOWN_POINTS),
            # Far above it: the same 500 points for a set of ten million.
            (10_000_000, MAX_BURNDOWN_POINTS),
        ],
    )
    def test_estimate_burndown_is_bounded_by_the_point_cap(
        self, labeling_env, monkeypatch, file_count, points
    ):
        """The chart's size does not grow with the set, its endpoints are the whole
        set unreviewed and fully reviewed, and the totals are the set's own."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=file_count)
        monkeypatch.setattr(test_set_index, "MAX_DOCS_FOR_ESTIMATE", 4)
        # Four sampled drafts and one past the cap, so the sample is extrapolated.
        self._seed_drafts(s3, [0.2, 0.5, 0.8, 0.95, 0.99])
        passed_lengths = []
        real_estimate = test_set_index.estimate_for_target

        def recording_estimate(*args, **kwargs):
            passed_lengths.append(len(kwargs.get("doc_confidences") or []))
            return real_estimate(*args, **kwargs)

        monkeypatch.setattr(test_set_index, "estimate_for_target", recording_estimate)

        result = test_set_index.estimate_review_effort({"testSetId": "ts1"})

        # The sample goes to the estimator with its multiplicities, not repeated
        # into a list as long as the set.
        assert passed_lengths == [4]
        assert result["totalDocs"] == file_count
        assert result["sampledDocs"] == 4
        burndown = result["burndown"]
        assert len(burndown) == points
        depths = [p["docsReviewed"] for p in burndown]
        assert depths == sorted(set(depths))
        assert (depths[0], depths[-1]) == (0, file_count)
        assert result["docsToReview"] in depths
        assert burndown[0]["residualErrorPct"] == pytest.approx(
            result["baselineError"] * 100.0, abs=1e-4
        )
        assert burndown[-1]["residualErrorPct"] == 0.0
        # The best-confidence sampled document is the last one reviewed.
        assert burndown[-1]["cutoff"] == 0.95
        target_point = next(
            p for p in burndown if p["docsReviewed"] == result["docsToReview"]
        )
        assert target_point["residualErrorPct"] == pytest.approx(
            result["residualError"] * 100.0, abs=1e-4
        )
        assert result["docsToReview"] <= result["docsToReviewHigh"] <= file_count

    def test_estimate_stops_sampling_before_the_lambda_times_out(
        self, labeling_env, monkeypatch
    ):
        """Regression (#1473): the estimate must return a narrower answer, not none.

        The sample is a single page, so a budget checked only between pages was never
        checked before the work was done. A set of four-section packets made that one
        page cost ~26s against the dispatcher's 20s, and the estimate never arrived.
        The budget has to stop the section reads themselves, and the field sample
        after them.
        """
        table, s3 = labeling_env
        _seed_packet_set(table, s3, "ts1", docs=30, sections=4)
        budget = 40
        monkeypatch.setattr(test_set_index, "SAMPLING_TIME_BUDGET_SECONDS", budget)
        reads = _one_second_per_baseline_read(s3, monkeypatch)
        field_reads = []
        real_count = test_set_index._count_baseline_fields

        def counting(bucket, key):
            field_reads.append(key)
            return real_count(bucket, key)

        monkeypatch.setattr(test_set_index, "_count_baseline_fields", counting)

        result = test_set_index.estimate_review_effort({"testSetId": "ts1"})

        assert result["totalDocs"] == 30
        assert 1 <= result["sampledDocs"] < 30
        # The cut page ends with no token, which must not read as the end of the
        # listing (#1479): the rest of the set was never read.
        assert result["wholeSetInspected"] is False
        assert result["docsToReview"] <= 30
        assert len(reads) <= budget + 16, (
            f"{len(reads)} of 120 sections read; reads continued past the budget"
        )
        assert field_reads == []

    # The queue used to rank the set by walking its S3 baselines under a time budget,
    # and tests here pinned how that walk was cut short: that it stopped before the
    # Lambda timed out, ranked only documents it had read whole, always ranked at
    # least one, and shared one deadline with the label-job harvest. The queue now
    # reads per-document summaries the test-set file copier builds off the request
    # path, so there is no walk left to cut short. The tests below pin what replaced
    # it: the queue is served from DynamoDB without reading labels from S3, every
    # document is ranked on its whole summary, a missing build is requested rather
    # than done inline, and the one path that still reads S3 (opening a single
    # document) spends the request's deadline.

    def test_queue_is_served_from_the_store_without_reading_sections(
        self, labeling_env
    ):
        """The workspace opens on one DynamoDB Query, however large the packets.

        Replaces the S3-walk budget tests (see the note above): reading every
        section's result.json on the request path is what timed the workspace out on
        sets of multi-section packets. The summaries carry what ranking needs, so the
        request must not list or read a single baseline; and since each summary was
        built from all of a document's sections, every document is ranked whole —
        here each packet's weakest field is in its last section.
        """
        table, s3 = labeling_env
        names = _seed_packet_set(table, s3, "ts1", docs=30, sections=4)
        _build_queue_summaries(s3)
        calls = _baseline_s3_calls(s3)

        result = test_set_index.get_annotation_queue(
            {"testSetId": "ts1", "limit": 200}, None
        )

        assert calls == [], f"the queue read baselines on the request path: {calls}"
        assert result["summaryStatus"] == SUMMARY_READY
        assert result["totalDocs"] == 30
        assert result["inspectedDocs"] == 30
        assert {d["objectKey"] for d in result["documents"]} == set(names)
        for doc in result["documents"]:
            assert doc["sectionCount"] == 4, doc["objectKey"]
            assert doc["minConfidence"] == pytest.approx(0.1), doc["objectKey"]

    def test_queue_ranks_from_the_summaries_even_once_the_labels_move_on(
        self, labeling_env
    ):
        """The queue's source is the summary, and opening a document refreshes it.

        Replaces the S3-walk budget tests (see the note above). A baseline rewritten
        behind the queue's back is not seen by the queue until something
        re-summarizes it, which is the proof that the queue reads the store. Opening
        that one document (the objectKey lookup the editor makes) reads its labels
        from S3 and writes its summary back, so the next queue read is current.
        """
        table, s3 = labeling_env
        _seed_packet_set(table, s3, "ts1", docs=2, sections=1)
        _build_queue_summaries(s3)
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/packet_0000.pdf/sections/1/result.json",
            Body=json.dumps(
                {"labelSource": "reviewed-human", "inference_result": {"f": "v"}}
            ).encode(),
        )

        stale = test_set_index.get_annotation_queue({"testSetId": "ts1"}, None)
        assert [d["objectKey"] for d in stale["documents"]] == [
            "packet_0000.pdf",
            "packet_0001.pdf",
        ]
        assert stale["reviewedDocs"] == 0

        opened = test_set_index.get_annotation_queue(
            {"testSetId": "ts1", "objectKey": "packet_0000.pdf"}, None
        )
        assert opened["documents"][0]["reviewed"] is True

        current = test_set_index.get_annotation_queue({"testSetId": "ts1"}, None)
        assert [d["objectKey"] for d in current["documents"]] == ["packet_0001.pdf"]
        assert current["reviewedDocs"] == 1

    def test_queue_without_summaries_requests_a_build_instead_of_reading_s3(
        self, labeling_env
    ):
        """No summaries yet: ask the copier for them, and serve what the store has.

        Replaces the S3-walk budget tests (see the note above). Building the
        summaries inline is the walk that timed out, so a set that has none reports
        BUILDING, sends one summarize message to the copier queue and reads no
        baseline. Once the copier has handled that message, the queue is READY.
        """
        table, s3 = labeling_env
        names = _seed_packet_set(table, s3, "ts1", docs=3, sections=2)
        calls = _baseline_s3_calls(s3)
        sqs = boto3.client("sqs", region_name="us-east-1")
        queue_url = os.environ["TEST_SET_COPY_QUEUE_URL"]

        building = test_set_index.get_annotation_queue({"testSetId": "ts1"}, None)

        assert building["summaryStatus"] == SUMMARY_BUILDING
        assert building["documents"] == []
        assert calls == []
        messages = sqs.receive_message(QueueUrl=queue_url, MaxNumberOfMessages=10).get(
            "Messages", []
        )
        assert [json.loads(m["Body"]) for m in messages] == [
            {"action": "summarize", "testSetId": "ts1"}
        ]

        # The copier handles that message off the request path.
        with (
            patch.object(test_set_copier, "s3", s3),
            patch.object(
                test_set_copier,
                "dynamodb",
                boto3.resource("dynamodb", region_name="us-east-1"),
            ),
        ):
            test_set_copier.handler(
                {"Records": [{"body": m["Body"]} for m in messages]}, None
            )

        ready = test_set_index.get_annotation_queue({"testSetId": "ts1"}, None)
        assert ready["summaryStatus"] == SUMMARY_READY
        assert {d["objectKey"] for d in ready["documents"]} == set(names)

    def test_opening_one_document_spends_the_request_deadline(
        self, labeling_env, monkeypatch
    ):
        """The single-document lookup reads S3 within the request's own deadline.

        Replaces the S3-walk budget tests (see the note above) for the one queue path
        that still reads labels on the request: the editor opening a document by
        objectKey. Its deadline is set before the label-job harvest, so the harvest's
        time comes out of it rather than being added to it, and it is handed to
        get_test_set_documents. The document itself is always read whole, even once
        the deadline has passed, so the editor always has the document it asked for.
        """
        table, s3 = labeling_env
        names = _seed_packet_set(table, s3, "ts1", docs=1, sections=4)
        _build_queue_summaries(s3)
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#job1",
                "testSetId": "ts1",
                "jobId": "job1",
                "status": "RUNNING",
                "createdAt": "2026-01-01T00:00:00Z",
            }
        )
        clock = {"now": 1000.0}
        monkeypatch.setattr(test_set_index.time, "monotonic", lambda: clock["now"])
        budget = test_set_index.SAMPLING_TIME_BUDGET_SECONDS

        def harvest(job, deadline=None):
            # A harvest that overruns the whole request budget.
            clock["now"] += budget + 5
            return job

        monkeypatch.setattr(test_set_index, "_harvest_label_job", harvest)
        deadlines = []
        real_get_documents = test_set_index.get_test_set_documents

        def recording_get_documents(args, deadline=None):
            deadlines.append(deadline)
            return real_get_documents(args, deadline=deadline)

        monkeypatch.setattr(
            test_set_index, "get_test_set_documents", recording_get_documents
        )
        calls = _baseline_s3_calls(s3)

        result = test_set_index.get_annotation_queue(
            {"testSetId": "ts1", "objectKey": names[0]}, None
        )

        assert deadlines == [1000.0 + budget]
        (doc,) = result["documents"]
        assert doc["objectKey"] == names[0]
        assert doc["sectionCount"] == 4
        assert doc["minConfidence"] == pytest.approx(0.1)
        assert len([c for c in calls if c[0] == "GetObject"]) == 4
        assert result["labelJobStatus"] == "RUNNING"

    def test_document_listing_is_not_time_bounded(self, labeling_env, monkeypatch):
        """The budget belongs to the samplers; paging the set returns every document.

        getTestSetDocuments is also the Test Studio document table, which pages
        through the whole set and must not silently lose rows to a clock it never
        asked for.
        """
        table, s3 = labeling_env
        _seed_packet_set(table, s3, "ts1", docs=30, sections=4)
        monkeypatch.setattr(test_set_index, "SAMPLING_TIME_BUDGET_SECONDS", 0)
        reads = _one_second_per_baseline_read(s3, monkeypatch)

        page = test_set_index.get_test_set_documents({"testSetId": "ts1", "limit": 30})

        assert len(page["documents"]) == 30
        assert len(reads) == 120
        for doc in page["documents"]:
            assert doc["minConfidence"] == pytest.approx(0.1), doc["objectKey"]

    def test_every_resolver_budget_expires_inside_the_dispatcher_bound(self):
        """Every time budget a resolver spends has to run out while the dispatcher
        is still waiting.

        The dispatcher stops waiting for a resolver at
        ``_RESOLVER_READ_TIMEOUT_SECONDS`` and answers 504. A 25s sampling budget
        against its 20s made every sample that used its budget a 504 however narrow
        it became (#1473), and the labeling-job progress poll's 20s harvest budget
        did the same to a poll that used all of it. What remains of the 20s pays
        for a cold start (up to ~1.7s measured), the reads before and after the
        budgeted work, and the read still in flight when the budget runs out.

        Every module-level ``*_BUDGET_SECONDS`` constant under
        ``nested/api-resolvers/src/lambda`` is checked, read from source, so a new
        budget is held to the same bound without being listed here. Each of those
        functions is reached through the dispatcher. Co-located test modules are
        skipped, and a budget local to one function (``_OVERALL_BUDGET_SECONDS`` in
        the test-results resolver's comparison) is outside this scan on purpose: it
        carries its own reasoning beside it.

        The annotation queue's label-job harvest is spent from the sampling budget,
        so its share has to leave the queue's own reads the larger part of it.
        """
        lambdas = pathlib.Path(__file__).resolve().parents[4] / (
            "nested/api-resolvers/src/lambda"
        )
        dispatcher = lambdas / "http_api_dispatcher/index.py"
        assert dispatcher.exists(), f"dispatcher source not at {dispatcher}"
        match = re.search(
            r"^_RESOLVER_READ_TIMEOUT_SECONDS = (\d+)$",
            dispatcher.read_text(encoding="utf-8"),
            re.MULTILINE,
        )
        assert match, "dispatcher read timeout not found"
        read_timeout = int(match.group(1))

        budgets = {}
        sources = [
            path
            for path in sorted(lambdas.glob("*/*.py"))
            if not path.name.startswith("test_") and path.name != "conftest.py"
        ]
        declared = set()
        for source in sources:
            text = source.read_text(encoding="utf-8")
            declared.update(
                f"{source.parent.name}.{name}"
                for name in re.findall(
                    r"^(_?[A-Z][A-Z0-9_]*_BUDGET_SECONDS)\s*[:=]", text, re.MULTILINE
                )
            )
            for name, value in re.findall(
                r"^(_?[A-Z][A-Z0-9_]*_BUDGET_SECONDS)\s*=\s*(\d+(?:\.\d+)?)\s*(?:#.*)?$",
                text,
                re.MULTILINE,
            ):
                budgets[f"{source.parent.name}.{name}"] = float(value)
        # A budget assigned anything but a number literal cannot be read here, and
        # would otherwise be skipped while this passed.
        assert declared == set(budgets), (
            f"budgets this scan cannot read: {sorted(declared - set(budgets))}"
        )
        # Non-vacuous: the budgets this test exists for are among those found.
        for expected in (
            "test_set_resolver.SAMPLING_TIME_BUDGET_SECONDS",
            "test_set_resolver.HARVEST_TIME_BUDGET_SECONDS",
            "test_set_resolver.QUEUE_HARVEST_TIME_BUDGET_SECONDS",
        ):
            assert expected in budgets, (expected, sorted(budgets))
        assert budgets["test_set_resolver.HARVEST_TIME_BUDGET_SECONDS"] == (
            test_set_index.HARVEST_TIME_BUDGET_SECONDS
        ), "the source scan read a different value from the one the module holds"
        short = {
            name: f"{read_timeout - value:g}s of the dispatcher's {read_timeout}s"
            for name, value in budgets.items()
            if read_timeout - value < 5
        }
        assert not short, f"budgets leaving under 5s of headroom: {short}"

        harvest = test_set_index.QUEUE_HARVEST_TIME_BUDGET_SECONDS
        assert harvest <= test_set_index.SAMPLING_TIME_BUDGET_SECONDS / 2, (
            f"the queue's {harvest}s harvest share leaves its reads less than half "
            "of the budget"
        )

    def test_field_sample_is_bounded_when_no_baseline_carries_fields(
        self, labeling_env, monkeypatch
    ):
        """Regression: the effort model's field sample must bound its S3 reads.

        Split-only ground truth has an empty ``inference_result``, so every section
        yields no field count. A cap on collected counts therefore never trips and
        the loop reads every section in the set — one GET each — until the Lambda
        times out. Bounding reads instead keeps it finite.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=30)
        reads = []
        for i in range(30):
            name = f"packet_{i:04d}.pdf"
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")
            # Six sections each, none carrying extractable fields.
            for sec in range(1, 7):
                s3.put_object(
                    Bucket="test-set-bucket",
                    Key=f"ts1/baseline/{name}/sections/{sec}/result.json",
                    Body=json.dumps(
                        {"document_class": {"type": "packet"}, "inference_result": {}}
                    ).encode(),
                )

        real = test_set_index._count_baseline_fields

        def counting(bucket, key):
            reads.append(key)
            return real(bucket, key)

        monkeypatch.setattr(test_set_index, "_count_baseline_fields", counting)

        test_set_index.estimate_review_effort({"testSetId": "ts1"})

        # 180 sections exist; the sample must stop well short of reading them all.
        assert len(reads) <= test_set_index.MAX_SECTIONS_FOR_FIELD_SAMPLE, (
            f"read {len(reads)} sections; the field sample is unbounded"
        )

    def test_sampling_cap_fits_in_one_page(self):
        """The cap must not require multiple sequential pages.

        get_test_set_documents pages at 200, and each page costs a full S3 read of
        every section on it, so a cap above the page size multiplies the wall-clock
        cost of the estimate.
        """
        assert test_set_index.MAX_DOCS_FOR_ESTIMATE <= 200

    def test_estimate_sampled_equals_total_for_a_small_set(self, labeling_env):
        """No extrapolation when every document was inspected."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=2)
        for name in ("a.pdf", "b.pdf"):
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")

        result = test_set_index.estimate_review_effort({"testSetId": "ts1"})
        assert result["totalDocs"] == 2
        assert result["sampledDocs"] == 2

    def test_uploaded_ground_truth_is_not_counted_as_review_work(self, labeling_env):
        """Regression: a set that arrived with labels is not 100% annotated.

        Baselines with no labelSource must not default to reviewed-human, which
        would report the whole set reviewed with an empty queue. Uploaded ground
        truth is authoritative — draft labeling still won't overwrite it — but
        nobody reviewed it here, so it cannot claim annotation progress.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=2)
        for name in ("a.pdf", "b.pdf"):
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")
            # No labelSource key at all — how an uploaded baseline arrives.
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/{name}/sections/1/result.json",
                Body=json.dumps({"inference_result": {"f": "v"}}).encode(),
            )

        _build_queue_summaries(s3)

        result = test_set_index.get_annotation_queue({"testSetId": "ts1"}, None)

        assert result["reviewedDocs"] == 0
        assert result["remainingDocs"] == 2
        assert len(result["documents"]) == 2
        assert result["nextObjectKey"] is not None
        # Reported as uploaded, distinct from a label a human reviewed here.
        assert result["documents"][0]["labelSource"] == "uploaded"
        assert result["documents"][0]["reviewed"] is False

    def test_uploaded_ground_truth_is_still_protected_from_overwrite(
        self, labeling_env
    ):
        """The relabel guard must not weaken just because progress changed.

        Overwrite safety keys on the label being an explicit draft, not on it
        being reviewed-human, so an untagged uploaded baseline stays protected.
        """
        _, s3 = labeling_env
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=json.dumps({"inference_result": {"f": "uploaded gt"}}).encode(),
        )
        assert (
            test_set_index._existing_label_is_human(
                "test-set-bucket", "ts1/baseline/a.pdf/sections/1/result.json"
            )
            is True
        )

    def test_queue_reports_the_real_set_size_not_the_inspected_page(self, labeling_env):
        """Regression: the documents listed must not be reported as the set size.

        Same conflation as the estimator: reporting how many documents the queue
        listed as totalDocs (fewer than the set while summaries are still being
        built) makes reviewing them read as "0 remaining" with most of the set
        untouched.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=2008)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")

        _build_queue_summaries(s3)

        result = test_set_index.get_annotation_queue({"testSetId": "ts1"}, None)

        assert result["totalDocs"] == 2008
        assert result["inspectedDocs"] == 1
        assert result["remainingDocs"] == 2008

    def test_queue_returns_the_review_object_key(self, labeling_env):
        """The UI must not rebuild the pipeline key shape itself.

        claimReview/completeSectionReview key on "{runId}/{filename}", not the
        test-set key. Returning it keeps that layout a backend detail.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1, labelJobId="ts1-run-1")
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        # The pipeline copy must exist: a review key is only offered for documents
        # the run actually processed.
        table.put_item(
            Item={
                "PK": "doc#ts1-run-1/a.pdf",
                "SK": "none",
                "ObjectStatus": "COMPLETED",
            }
        )

        _build_queue_summaries(s3)

        result = test_set_index.get_annotation_queue({"testSetId": "ts1"}, None)
        assert result["documents"][0]["reviewObjectKey"] == "ts1-run-1/a.pdf"

    def test_queue_review_key_is_null_without_a_labeling_run(self, labeling_env):
        """No pipeline copy exists yet, so there is nothing to claim."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)  # no labelJobId
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")

        _build_queue_summaries(s3)

        result = test_set_index.get_annotation_queue({"testSetId": "ts1"}, None)
        assert result["documents"][0]["reviewObjectKey"] is None

    def test_queue_batches_claim_reads(self, labeling_env):
        """Claim state must not cost one round-trip per document.

        Batched reads have to preserve per-document attribution, so this checks
        the review state lands on the right document across a multi-batch (>100)
        read of the pipeline copies' records. The claim itself is the document's
        HITLTable assignment, read with the summaries in one Query.
        """
        table, s3 = labeling_env
        names = [f"doc_{i:04d}.pdf" for i in range(120)]
        _seed_test_set(table, "ts1", fileCount=len(names), labelJobId="run1")
        for name in names:
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")
            table.put_item(Item={"PK": f"doc#run1/{name}", "SK": "none"})
        # One document in the second batch is claimed and under review.
        claimed = names[110]
        table.put_item(
            Item={"PK": f"doc#run1/{claimed}", "SK": "none", "HITLStatus": "InProgress"}
        )
        store = _build_queue_summaries(s3)
        store.assign(
            "ts1", claimed, "other@example.com", assigned_by="a", time_limit=30
        )

        # Counted on the default session's events, which every client the resolver
        # creates for the request inherits.
        batches = []

        def count_batch(params, **_kwargs):
            batches.append(len(params["RequestItems"]["test-table"]["Keys"]))

        events = boto3._get_default_session().events
        event_name = "provide-client-params.dynamodb.BatchGetItem"
        events.register(event_name, count_batch)
        try:
            result = test_set_index.get_annotation_queue(
                {"testSetId": "ts1", "limit": 200}, None
            )
        finally:
            events.unregister(event_name, count_batch)
        by_key = {d["objectKey"]: d for d in result["documents"]}
        assert batches == [100, 20]
        assert by_key[claimed]["claimedBy"] == "other@example.com"
        assert by_key[claimed]["available"] is False
        assert by_key[claimed]["reviewStatus"] == "InProgress"
        # Every other document is untouched, and every one resolved its pipeline
        # copy, across both batches.
        assert result["claimedByOthers"] == 1
        assert by_key[names[0]]["claimedBy"] is None
        assert [d["objectKey"] for d in result["documents"] if d["reviewStatus"]] == [
            claimed
        ]
        assert all(by_key[n]["reviewObjectKey"] == f"run1/{n}" for n in names), (
            "a document lost its pipeline copy across the batch boundary"
        )

    def test_draft_labeling_skips_documents_that_already_have_ground_truth(
        self, labeling_env
    ):
        """A mixed set must only label the documents that need it.

        Generated and uploaded ground truth carries no labelSource, which the
        overwrite guard treats as protected, so labeling them would run inference
        and discard the result — wasted spend on a mixed set, and an entirely
        pointless run on a fully generated one.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=3)
        # Two documents already carry ground truth, one is bare.
        for name in ("gt1.pdf", "gt2.pdf", "bare.pdf"):
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")
        for name in ("gt1.pdf", "gt2.pdf"):
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/{name}/sections/1/result.json",
                Body=json.dumps({"inference_result": {"box_a": "authored"}}).encode(),
            )

        with patch.object(test_set_index, "boto3") as mock_boto3:
            mock_lambda = MagicMock()
            mock_lambda.invoke.return_value = {
                "Payload": MagicMock(read=lambda: b'{"testRunId": "ts1-run"}')
            }
            mock_boto3.client.return_value = mock_lambda
            result = test_set_index.generate_draft_labels({"testSetId": "ts1"})

        payload = json.loads(mock_lambda.invoke.call_args.kwargs["Payload"])
        requested = payload["arguments"]["input"]["objectKeys"]
        assert requested == ["bare.pdf"], requested
        assert result["total"] == 1
        assert result["skippedAlreadyLabeled"] == 2

    def test_draft_labeling_refuses_a_fully_labeled_set(self, labeling_env):
        """Generated sets are already ground truth — say so instead of no-op'ing."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/gt.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/gt.pdf/sections/1/result.json",
            Body=json.dumps({"inference_result": {"box_a": "authored"}}).encode(),
        )

        with pytest.raises(Exception, match="already has ground truth"):
            test_set_index.generate_draft_labels({"testSetId": "ts1"})

    def test_draft_labeling_still_relabels_prior_drafts(self, labeling_env):
        """A machine draft is replaceable, so re-running on a better config works."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=json.dumps(
                {"labelSource": "draft-machine", "inference_result": {"f": 1}}
            ).encode(),
        )

        with patch.object(test_set_index, "boto3") as mock_boto3:
            mock_lambda = MagicMock()
            mock_lambda.invoke.return_value = {
                "Payload": MagicMock(read=lambda: b'{"testRunId": "ts1-run"}')
            }
            mock_boto3.client.return_value = mock_lambda
            result = test_set_index.generate_draft_labels({"testSetId": "ts1"})

        payload = json.loads(mock_lambda.invoke.call_args.kwargs["Payload"])
        assert payload["arguments"]["input"]["objectKeys"] == ["a.pdf"]
        assert result["skippedAlreadyLabeled"] == 0

    def test_reextract_pins_the_corrected_class_and_labels_one_document(
        self, labeling_env
    ):
        """Correcting the class must actually reach the extraction.

        Two things have to happen, and this test previously asserted only the
        first — which is why the flow shipped broken. The baseline pin is not
        sufficient on its own: the run classifies from the *input document* and
        never reads the test set's baseline, so the pipeline re-derived the
        original class and the harvest wrote it back over the pin.

        So the class must also be sent INTO the run, which stamps it as S3
        metadata for the classification step. Only the named document is
        processed.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=2)
        for name in ("check.pdf", "other.pdf"):
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/check.pdf/sections/1/result.json",
            Body=json.dumps(
                {
                    "labelSource": "draft-machine",
                    "document_class": {"type": "bank-statement"},
                    "inference_result": {"account_number": "123"},
                }
            ).encode(),
        )

        with patch.object(test_set_index, "boto3") as mock_boto3:
            mock_lambda = MagicMock()
            mock_lambda.invoke.return_value = {
                "Payload": MagicMock(read=lambda: b'{"testRunId": "ts1-reextract"}')
            }
            mock_boto3.client.return_value = mock_lambda
            result = test_set_index.reextract_test_set_document(
                {
                    "input": {
                        "testSetId": "ts1",
                        "objectKey": "check.pdf",
                        "documentClass": "bank-check",
                    }
                }
            )

        assert result["jobId"] == "ts1-reextract"
        payload = json.loads(mock_lambda.invoke.call_args.kwargs["Payload"])
        assert payload["arguments"]["input"]["objectKeys"] == ["check.pdf"]
        # The assertion whose absence let the bug ship: without this the class
        # never reaches the pipeline and the correction is silently discarded.
        assert payload["arguments"]["input"]["documentClass"] == "bank-check"

        written = json.loads(
            s3.get_object(
                Bucket="test-set-bucket",
                Key="ts1/baseline/check.pdf/sections/1/result.json",
            )["Body"].read()
        )
        assert written["document_class"]["type"] == "bank-check"

    def _seed_reextract_packet(self, s3, sections):
        """A packet's baseline, one result.json per (class, labelSource) given."""
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/packet.pdf", Body=b"x")
        bodies = {}
        for n, (cls, source) in enumerate(sections, start=1):
            key = f"ts1/baseline/packet.pdf/sections/{n}/result.json"
            body = json.dumps(
                {
                    "labelSource": source,
                    "document_class": {"type": cls},
                    "split_document": {"page_indices": [n - 1]},
                    "inference_result": {f"{cls}_field": n},
                }
            ).encode()
            s3.put_object(Bucket="test-set-bucket", Key=key, Body=body)
            bodies[key] = body
        return bodies

    @pytest.mark.parametrize("count", [2, 3])
    def test_reextract_with_a_class_refuses_a_multi_section_document(
        self, labeling_env, count
    ):
        """#1672: one section's correction must not rewrite every section's class.

        The forced class is document-wide all the way down — stamped on every
        baseline section, then applied by the pipeline to every page as one
        section — so on a packet it relabelled every section and the harvest then
        collapsed the grouping. Refused before any write, and before the run.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        before = self._seed_reextract_packet(
            s3,
            [
                ("Payslip", "reviewed-human"),
                ("Bank-checks", "draft-machine"),
                ("W2", "draft-machine"),
            ][:count],
        )

        with patch.object(test_set_index, "boto3") as mock_boto3:
            mock_lambda = MagicMock()
            mock_boto3.client.return_value = mock_lambda
            with pytest.raises(ValueError, match=f"has {count} sections"):
                test_set_index.reextract_test_set_document(
                    {
                        "input": {
                            "testSetId": "ts1",
                            "objectKey": "packet.pdf",
                            "documentClass": "Bank-checks",
                        }
                    }
                )

        mock_lambda.invoke.assert_not_called()
        for key, body in before.items():
            stored = s3.get_object(Bucket="test-set-bucket", Key=key)["Body"].read()
            assert stored == body, f"{key} was rewritten"

    def test_generate_draft_labels_refuses_a_forced_class_on_a_packet(
        self, labeling_env
    ):
        """The guard holds for a direct generateDraftLabels call, not just reextract.

        generateDraftLabels accepts documentClass itself, and forwarding it on a
        packet collapses the harvest to one section exactly as reextract did.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        before = self._seed_reextract_packet(
            s3, [("Payslip", "draft-machine"), ("W2", "draft-machine")]
        )

        with patch.object(test_set_index, "boto3") as mock_boto3:
            mock_lambda = MagicMock()
            mock_boto3.client.return_value = mock_lambda
            with pytest.raises(ValueError, match="has 2 sections"):
                test_set_index.generate_draft_labels(
                    {
                        "input": {
                            "testSetId": "ts1",
                            "objectKeys": ["packet.pdf"],
                            "documentClass": "W2",
                        }
                    }
                )

        mock_lambda.invoke.assert_not_called()
        for key, body in before.items():
            stored = s3.get_object(Bucket="test-set-bucket", Key=key)["Body"].read()
            assert stored == body, f"{key} was rewritten"

    @pytest.mark.parametrize("object_keys", [None, [], ["a.pdf", "b.pdf"]])
    def test_generate_draft_labels_forces_a_class_onto_exactly_one_document(
        self, labeling_env, object_keys
    ):
        """Without one named document a forced class would land on a whole set."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=2)
        for name in ("a.pdf", "b.pdf"):
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")
        args = {"testSetId": "ts1", "documentClass": "W2"}
        if object_keys is not None:
            args["objectKeys"] = object_keys

        with patch.object(test_set_index, "boto3") as mock_boto3:
            mock_lambda = MagicMock()
            mock_boto3.client.return_value = mock_lambda
            with pytest.raises(ValueError, match="exactly one objectKey"):
                test_set_index.generate_draft_labels({"input": args})

        mock_lambda.invoke.assert_not_called()

    def test_generate_draft_labels_forces_a_class_onto_one_single_section_document(
        self, labeling_env
    ):
        """The case forcing exists for still reaches the runner."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        self._seed_reextract_packet(s3, [("Payslip", "draft-machine")])

        with patch.object(test_set_index, "boto3") as mock_boto3:
            mock_lambda = MagicMock()
            mock_lambda.invoke.return_value = {
                "Payload": MagicMock(read=lambda: b'{"testRunId": "ts1-one"}')
            }
            mock_boto3.client.return_value = mock_lambda
            test_set_index.generate_draft_labels(
                {
                    "input": {
                        "testSetId": "ts1",
                        "objectKeys": ["packet.pdf"],
                        "documentClass": "W2",
                    }
                }
            )

        payload = json.loads(mock_lambda.invoke.call_args.kwargs["Payload"])
        assert payload["arguments"]["input"]["documentClass"] == "W2"

    def test_reextract_without_a_class_still_runs_on_a_multi_section_document(
        self, labeling_env
    ):
        """No forced class means an ordinary re-run: nothing is stamped up front."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        before = self._seed_reextract_packet(
            s3, [("Payslip", "draft-machine"), ("W2", "draft-machine")]
        )

        with patch.object(test_set_index, "boto3") as mock_boto3:
            mock_lambda = MagicMock()
            mock_lambda.invoke.return_value = {
                "Payload": MagicMock(read=lambda: b'{"testRunId": "ts1-rerun"}')
            }
            mock_boto3.client.return_value = mock_lambda
            result = test_set_index.reextract_test_set_document(
                {"input": {"testSetId": "ts1", "objectKey": "packet.pdf"}}
            )

        assert result["jobId"] == "ts1-rerun"
        payload = json.loads(mock_lambda.invoke.call_args.kwargs["Payload"])
        assert "documentClass" not in payload["arguments"]["input"]
        for key, body in before.items():
            stored = s3.get_object(Bucket="test-set-bucket", Key=key)["Body"].read()
            assert stored == body, f"{key} was rewritten"

    def test_reextract_demotes_a_reviewed_label_so_the_harvest_can_replace_it(
        self, labeling_env
    ):
        """The one place a reviewed label is deliberately downgraded.

        The harvest refuses to overwrite reviewed-human labels, so without demoting
        them a re-extraction of an already-confirmed document would report success
        while leaving the wrong-class fields in place. Re-extracting after a class
        correction is itself a statement that the current labels are wrong.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/check.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/check.pdf/sections/1/result.json",
            Body=json.dumps(
                {
                    "labelSource": "reviewed-human",
                    "document_class": {"type": "bank-statement"},
                    "inference_result": {"account_number": "123"},
                }
            ).encode(),
        )

        with patch.object(test_set_index, "boto3") as mock_boto3:
            mock_lambda = MagicMock()
            mock_lambda.invoke.return_value = {
                "Payload": MagicMock(read=lambda: b'{"testRunId": "ts1-reextract"}')
            }
            mock_boto3.client.return_value = mock_lambda
            test_set_index.reextract_test_set_document(
                {
                    "input": {
                        "testSetId": "ts1",
                        "objectKey": "check.pdf",
                        "documentClass": "bank-check",
                    }
                }
            )

        written = json.loads(
            s3.get_object(
                Bucket="test-set-bucket",
                Key="ts1/baseline/check.pdf/sections/1/result.json",
            )["Body"].read()
        )
        assert written["labelSource"] == "draft-machine"
        assert written["document_class"]["type"] == "bank-check"

    def test_reextract_leaves_other_documents_reviewable(self, labeling_env):
        """Regression: re-extracting one document disabled annotation for the set.

        Review keys are ``{runId}/{filename}``. Re-extract runs as a one-document
        labeling job, and the set carried a single labelJobId that the queue used
        for every document — so after one Annotator used "fix class & re-extract",
        every OTHER unreviewed document resolved through that one-document run,
        found no pipeline copy, and reported "not ready to annotate". That defeats
        the collaborative queue this exists to serve, and it is reachable by an
        Annotator in the normal flow.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=3)
        names = ["a.pdf", "b.pdf", "c.pdf"]
        for name in names:
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/{name}/sections/1/result.json",
                Body=json.dumps(
                    {
                        "labelSource": "draft-machine",
                        "explainability_info": [{"f": {"confidence": 0.5}}],
                        "inference_result": {"f": "v"},
                    }
                ).encode(),
            )

        # A full labeling run covered all three, and its pipeline copies exist.
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#run-full",
                "jobId": "run-full",
                "status": "COMPLETED",
                "objectKeys": names,
                "createdAt": "2026-01-01T00:00:00Z",
            }
        )
        table.update_item(
            Key={"PK": "testset#ts1", "SK": "metadata"},
            UpdateExpression="SET labelJobId = :j",
            ExpressionAttributeValues={":j": "run-full"},
        )
        for name in names:
            table.put_item(Item={"PK": f"doc#run-full/{name}", "SK": "none"})

        # Now a.pdf is re-extracted: a one-document job, with its own copy.
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#run-one",
                "jobId": "run-one",
                "status": "COMPLETED",
                "objectKeys": ["a.pdf"],
                "createdAt": "2026-01-02T00:00:00Z",
            }
        )
        table.put_item(Item={"PK": "doc#run-one/a.pdf", "SK": "none"})
        table.update_item(
            Key={"PK": "testset#ts1", "SK": "metadata"},
            UpdateExpression="SET labelJobId = :j",
            ExpressionAttributeValues={":j": "run-one"},
        )

        _build_queue_summaries(s3)

        result = test_set_index.get_annotation_queue({"testSetId": "ts1"}, None)
        by_key = {d["objectKey"]: d for d in result["documents"]}

        # The re-extracted document points at its newest run...
        assert by_key["a.pdf"]["reviewObjectKey"] == "run-one/a.pdf"
        # ...and its neighbours keep the run that actually produced their copies.
        for name in ("b.pdf", "c.pdf"):
            assert by_key[name]["reviewObjectKey"] == f"run-full/{name}", (
                f"{name} lost its review key after an unrelated re-extract"
            )
            assert by_key[name]["available"] is True

    def test_harvest_covers_a_run_the_pointer_no_longer_names(self, labeling_env):
        """A one-document re-extract must not orphan a full run still in flight.

        Harvesting only the job the set's pointer names left the remaining
        documents of an in-progress full run permanently unharvested.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        for sk, job_id, keys, created in (
            ("labeljob#run-full", "run-full", ["a.pdf"], "2026-01-01T00:00:00Z"),
            ("labeljob#run-one", "run-one", ["a.pdf"], "2026-01-02T00:00:00Z"),
        ):
            table.put_item(
                Item={
                    "PK": "testset#ts1",
                    "SK": sk,
                    "jobId": job_id,
                    "status": "RUNNING",
                    "objectKeys": keys,
                    "createdAt": created,
                    "total": 1,
                    "labeled": 0,
                }
            )
        table.update_item(
            Key={"PK": "testset#ts1", "SK": "metadata"},
            UpdateExpression="SET labelJobId = :j",
            ExpressionAttributeValues={":j": "run-one"},
        )

        harvested = []
        real = test_set_index._harvest_label_job

        def spy(job, **_kwargs):
            harvested.append(job.get("jobId"))
            return job

        test_set_index._harvest_label_job = spy
        try:
            meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
            test_set_index._harvest_active_label_job("ts1", meta)
        finally:
            test_set_index._harvest_label_job = real

        assert set(harvested) == {"run-full", "run-one"}, harvested

    def test_reextract_never_demotes_authored_ground_truth(self, labeling_env):
        """Regression: re-extraction must not demote a supplied verified label.

        A baseline with no labelSource was supplied when the test set was created —
        nobody predicted it, so there is nothing for a re-extraction to correct, and
        demoting it would let the harvest replace it with a machine guess. Only a
        reviewed-human label is demoted (that one IS a prediction someone confirmed,
        and the annotator has just said it is wrong). The class correction lands
        either way.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/gt.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/gt.pdf/sections/1/result.json",
            # No labelSource: authored ground truth.
            Body=json.dumps(
                {
                    "document_class": {"type": "bank-statement"},
                    "inference_result": {"verified_field": "authoritative"},
                }
            ).encode(),
        )

        with patch.object(test_set_index, "boto3") as mock_boto3:
            mock_lambda = MagicMock()
            mock_lambda.invoke.return_value = {
                "Payload": MagicMock(read=lambda: b'{"testRunId": "r"}')
            }
            mock_boto3.client.return_value = mock_lambda
            test_set_index.reextract_test_set_document(
                {
                    "input": {
                        "testSetId": "ts1",
                        "objectKey": "gt.pdf",
                        "documentClass": "bank-check",
                    }
                }
            )

        written = json.loads(
            s3.get_object(
                Bucket="test-set-bucket",
                Key="ts1/baseline/gt.pdf/sections/1/result.json",
            )["Body"].read()
        )
        # The correction lands...
        assert written["document_class"]["type"] == "bank-check"
        # ...but the label keeps its provenance, so the harvest leaves it alone and
        # the verified values survive.
        assert "labelSource" not in written or written["labelSource"] is None
        assert written["inference_result"]["verified_field"] == "authoritative"

    def test_reextract_without_a_class_leaves_the_existing_one(self, labeling_env):
        """Re-running under the same class is legitimate (e.g. a config fix)."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/check.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/check.pdf/sections/1/result.json",
            Body=json.dumps(
                {
                    "labelSource": "reviewed-human",
                    "document_class": {"type": "bank-check"},
                }
            ).encode(),
        )

        with patch.object(test_set_index, "boto3") as mock_boto3:
            mock_lambda = MagicMock()
            mock_lambda.invoke.return_value = {
                "Payload": MagicMock(read=lambda: b'{"testRunId": "r"}')
            }
            mock_boto3.client.return_value = mock_lambda
            test_set_index.reextract_test_set_document(
                {"input": {"testSetId": "ts1", "objectKey": "check.pdf"}}
            )

        written = json.loads(
            s3.get_object(
                Bucket="test-set-bucket",
                Key="ts1/baseline/check.pdf/sections/1/result.json",
            )["Body"].read()
        )
        # No class given, so nothing is rewritten — including the review tag.
        assert written["labelSource"] == "reviewed-human"
        assert written["document_class"]["type"] == "bank-check"

    def test_an_annotator_can_watch_the_reextract_they_started(self):
        """Starting a job without being able to observe it is not a capability.

        The editor calls reextractTestSetDocument — long Annotator-reachable — and
        then polls getDraftLabelJob for the outcome. getDraftLabelJob was absent from
        ANNOTATOR_ALLOWED_FIELDS, so on a dev stack an annotator's class correction
        ran to completion server-side while the UI showed "Could not re-extract this
        document": a failure message over a job that worked.
        """
        allowed = test_set_index.ANNOTATOR_ALLOWED_FIELDS

        # Both halves of the same flow, or neither is usable.
        assert "reextractTestSetDocument" in allowed
        assert "getDraftLabelJob" in allowed

    def test_the_resolvers_scope_check_is_the_shared_rule(self):
        """`_assert_set_access` is what every branch calls: it must be the shared rule
        (`assert_can_access_test_set`) as is, or a caller would be decided by a
        different rule here than in getFileContents."""
        source = pathlib.Path(test_set_index.__file__).read_text(encoding="utf-8")
        body = source[source.index("def _assert_set_access(") :]
        body = body[: body.index("\ndef ")]
        assert "assert_can_access_test_set(event, test_set_id)" in body

    def test_every_annotator_field_asserts_per_set_scope(self):
        """Group membership alone would expose other teams' sets.

        Each Annotator-reachable field must assert per-set access somewhere on its
        path. Checked in the dispatch branch AND in the handler it calls, because the
        codebase does both: getTestSetDocuments asserts in the dispatch,
        getAnnotationQueue inside its handler. Looking only at the dispatch reported a
        gap that was not there.
        """
        source = pathlib.Path(test_set_index.__file__).read_text(encoding="utf-8")
        dispatch = source[source.index("def handler(") :]

        for field in test_set_index.ANNOTATOR_ALLOWED_FIELDS:
            branch_at = dispatch.index(f'field_name == "{field}"')
            next_branch = dispatch.find("elif field_name ==", branch_at + 1)
            branch = dispatch[
                branch_at : next_branch if next_branch > 0 else len(dispatch)
            ]
            if _SCOPE_CHECK in branch:
                continue

            # Otherwise the handler it delegates to has to do it.
            called = re.findall(r"return (\w+)\(", branch)
            assert called, f"{field} dispatches to nothing recognisable"
            handler_src = ""
            for name in called:
                at = source.find(f"def {name}(")
                if at == -1:
                    continue
                end = source.find("\ndef ", at + 1)
                handler_src += source[at : end if end > 0 else len(source)]
            assert _SCOPE_CHECK in handler_src, (
                f"{field} is Annotator-reachable but neither its dispatch branch nor "
                f"{called} asserts per-set access"
            )

    # ---------------------------------------------------------------- regrouping

    @staticmethod
    def _seed_packet(s3, sections):
        """Write a document's baseline sections. `sections` is {id: (class, indices)}."""
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/packet.pdf", Body=b"x")
        for section_id, (doc_class, indices) in sections.items():
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/packet.pdf/sections/{section_id}/result.json",
                Body=json.dumps(
                    {
                        "document_class": {"type": doc_class},
                        "split_document": {"page_indices": indices},
                        "inference_result": {"field": f"value-from-{section_id}"},
                        "labelSource": "reviewed-human",
                        "_editHistory": [{"editedBy": "someone"}],
                    }
                ).encode(),
            )

    @staticmethod
    def _read_sections(s3):
        """{section_id: parsed result.json} for the seeded document."""
        prefix = "ts1/baseline/packet.pdf/sections/"
        out = {}
        for obj in s3.list_objects_v2(Bucket="test-set-bucket", Prefix=prefix).get(
            "Contents", []
        ):
            if not obj["Key"].endswith("/result.json"):
                continue
            section_id = obj["Key"][len(prefix) :].split("/")[0]
            out[section_id] = json.loads(
                s3.get_object(Bucket="test-set-bucket", Key=obj["Key"])["Body"].read()
            )
        return out

    def test_regrouping_preserves_every_field_value(self, labeling_env):
        """The whole reason this mutation exists rather than a re-extract.

        The motivating case was a wrong packet split on a document carrying
        annotations that could not be lost. Re-running extraction would fix the grouping and destroy the
        annotations, so this writes the grouping and nothing else.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        self._seed_packet(s3, {"1": ("FieldTicket", [0, 1]), "2": ("Invoice", [2, 3])})

        test_set_index.update_test_set_document_sections(
            {
                "input": {
                    "testSetId": "ts1",
                    "objectKey": "packet.pdf",
                    "sections": [
                        {
                            "sectionId": "1",
                            "documentClass": "FieldTicket",
                            "pageIndices": [0, 1, 2],
                        },
                        {
                            "sectionId": "2",
                            "documentClass": "Invoice",
                            "pageIndices": [3],
                        },
                    ],
                }
            }
        )

        after = self._read_sections(s3)
        assert after["1"]["split_document"]["page_indices"] == [0, 1, 2]
        assert after["2"]["split_document"]["page_indices"] == [3]
        # Untouched: the values, their provenance, and the edit trail, which gains
        # one entry recording the regroup.
        assert after["1"]["inference_result"] == {"field": "value-from-1"}
        assert after["2"]["inference_result"] == {"field": "value-from-2"}
        assert after["1"]["labelSource"] == "reviewed-human"
        assert after["1"]["_editHistory"][:1] == [{"editedBy": "someone"}]
        assert [e["source"] for e in after["1"]["_editHistory"][1:]] == [
            "test-set-regroup"
        ]

    # ------------------------------------------- annotation drafts and versioning

    @staticmethod
    def _baseline_keys(s3, prefix):
        # Paginated, because this helper is used to check a >1000-object snapshot and a
        # bare list_objects_v2 caps at 1000 — the same trap the production copy has to
        # avoid, which this helper originally fell into and reported as a product bug.
        keys = []
        paginator = s3.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket="test-set-bucket", Prefix=prefix):
            keys.extend(o["Key"] for o in page.get("Contents", []) or [])
        return sorted(keys)

    def _seed_labelled_set(self, table, s3, test_set_id="ts1", value="original"):
        """A set with ground truth already in place, as an uploaded one arrives."""
        _seed_test_set(table, test_set_id, fileCount=1)
        s3.put_object(
            Bucket="test-set-bucket", Key=f"{test_set_id}/input/a.pdf", Body=b"x"
        )
        s3.put_object(
            Bucket="test-set-bucket",
            Key=f"{test_set_id}/baseline/a.pdf/sections/1/result.json",
            Body=json.dumps({"inference_result": {"total": value}}).encode(),
        )

    def test_opening_a_draft_preserves_the_labels_it_moves_away_from(
        self, labeling_env
    ):
        """The property the whole operation exists for.

        A version was a DynamoDB row that copied nothing, so annotating in place changed
        what every recorded version number referred to and a scored run could not be
        reproduced. Starting annotation "effectively commit[s] that we'll be
        creating a new version" — so the state being left has to be captured.
        """
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)

        result = test_set_index.open_test_set_annotation_draft(
            {"input": {"testSetId": "ts1"}}
        )

        assert result["baseVersion"] == 1
        assert result["draftVersion"] == 2
        assert result["snapshotObjectCount"] == 1
        # The bytes, not just the number.
        snapshot = self._baseline_keys(s3, "ts1/versions/1/baseline/")
        assert snapshot == ["ts1/versions/1/baseline/a.pdf/sections/1/result.json"]

    def test_a_later_annotation_does_not_change_the_snapshot(self, labeling_env):
        """Reproducibility, stated as a test: the snapshot must not track the live
        labels, or the version number is decoration again."""
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3, value="original")
        test_set_index.open_test_set_annotation_draft({"input": {"testSetId": "ts1"}})

        # The reviewer corrects the document, exactly as the editor's presigned POST does.
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=json.dumps({"inference_result": {"total": "corrected"}}).encode(),
        )

        frozen = json.loads(
            s3.get_object(
                Bucket="test-set-bucket",
                Key="ts1/versions/1/baseline/a.pdf/sections/1/result.json",
            )["Body"].read()
        )
        assert frozen["inference_result"]["total"] == "original"

    def test_publishing_copies_the_labels_the_version_names(self, labeling_env):
        """Publishing is the call that promises a version's content, so it is the call
        that copies it. A version that is a DynamoDB row and no bytes is a number whose
        meaning the next baseline write can change."""
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3, value="as-published")

        result = test_set_index.publish_test_set_version(
            {"input": {"testSetId": "ts1"}}
        )

        assert result["version"] == 1
        assert result["snapshotObjectCount"] == 1
        assert self._baseline_keys(s3, "ts1/versions/1/baseline/") == [
            "ts1/versions/1/baseline/a.pdf/sections/1/result.json"
        ]
        # And the row records what it froze, so "is this version's content actually
        # frozen?" is answerable without listing S3.
        written = table.get_item(Key={"PK": "testset#ts1", "SK": "version#000001"})[
            "Item"
        ]
        assert int(written["snapshotObjectCount"]) == 1

    def test_a_retry_under_the_same_client_token_does_not_publish_twice(
        self, labeling_env
    ):
        """Publishing copies the labels, so it can outlast the dispatcher's 20s bound and
        report failure for work that in fact succeeded. Without a token, the retry that
        follows creates a second version and a second full copy of the labels — the caller
        having been told the first one failed."""
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)

        first = test_set_index.publish_test_set_version(
            {"input": {"testSetId": "ts1", "label": "reviewed", "clientToken": "tok-1"}}
        )
        # The caller saw a 504 and tried again. The dialog no longer holds the label.
        second = test_set_index.publish_test_set_version(
            {"input": {"testSetId": "ts1", "clientToken": "tok-1"}}
        )

        assert second["version"] == first["version"] == 1
        # The version that exists is the one the first try created, label included.
        assert second["label"] == "reviewed"
        assert [
            v["version"]
            for v in test_set_index.get_test_set_versions({"testSetId": "ts1"})
        ] == [1]

    def test_a_retry_while_the_first_attempt_is_still_running_is_refused(
        self, labeling_env
    ):
        """The failure the token exists for, and the one a lookup against written version
        rows cannot cover.

        The dispatcher's 20s bound is a read timeout on its own invoke, not a cancellation:
        at the 504 the resolver is still executing, up to its 60s Timeout, and has not
        written its version row yet. So the retry arrives while the work that will succeed
        is in flight. Comparing the token against existing versions finds nothing and
        publishes a second version and a second full copy.
        """
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)
        # The claim the in-flight attempt holds: taken, no version recorded yet.
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "publishclaim#tok-1",
                "ItemType": "testset_publish_claim",
                "claimedAt": datetime.utcnow().isoformat() + "Z",
            }
        )

        with pytest.raises(Exception, match="already\\s+running"):
            test_set_index.publish_test_set_version(
                {"input": {"testSetId": "ts1", "clientToken": "tok-1"}}
            )

        assert test_set_index.get_test_set_versions({"testSetId": "ts1"}) == []
        assert self._baseline_keys(s3, "ts1/versions/1/baseline/") == []

    def test_a_retry_that_arrives_genuinely_mid_flight_publishes_nothing(
        self, labeling_env, monkeypatch
    ):
        """The window itself, rather than a reconstruction of it.

        Every other test here seeds a claim row to *represent* an attempt in flight. This one
        creates the state: `_snapshot_baselines` is the bounded copy at the centre of a
        publish, so re-entering `publish_test_set_version` from inside it puts the second
        caller exactly where a retry after a 504 lands — version number reserved, copy in
        progress, version row not yet written, claim taken and carrying no version.

        That is the one state a seeded row can only resemble, because what makes it dangerous
        is that *nothing durable yet records* the attempt that is going to succeed. A retry
        must not conclude from that absence that it should publish.

        Asserted on outcomes — version rows, snapshot prefixes, the returned payload, the
        reserved counter — rather than on calls into the claim helpers, so the test survives a
        refactor of them.

        Measured mutation-sensitive, which is the reason it earns its place alongside the
        seeded-row cases rather than duplicating them: reverting the claim check to the
        row-only comparison it replaced — a token compared against written version rows, which
        is what the design looked like before this — fails **this test and no other**. All
        fifteen of the surrounding claim and token cases pass under that revert, because none
        of them can produce a state in which the row is not yet written.
        """
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3, value="as-published")

        real_snapshot = test_set_index._snapshot_baselines
        copies = []
        retry = {}

        def snapshot_and_retry_midway(bucket, set_id, version):
            copies.append(version)
            # Explicit one-shot. If the retry ever got as far as copying, this stops a third
            # entry instead of recursing, and `copies` below reports that it did.
            assert len(copies) <= 2, (
                f"publish re-entered the copy {len(copies)} times; the recursion guard "
                "exists so a change to this call graph fails rather than hanging"
            )
            if len(copies) == 1:
                try:
                    retry["result"] = test_set_index.publish_test_set_version(
                        {"input": {"testSetId": "ts1", "clientToken": "tok-1"}}
                    )
                except Exception as exc:  # noqa: BLE001 - the refusal is the subject
                    retry["error"] = exc
            return real_snapshot(bucket, set_id, version)

        monkeypatch.setattr(
            test_set_index, "_snapshot_baselines", snapshot_and_retry_midway
        )

        published = test_set_index.publish_test_set_version(
            {"input": {"testSetId": "ts1", "label": "reviewed", "clientToken": "tok-1"}}
        )

        # The retry was refused, and refused for the right reason — not by some unrelated
        # error that would leave this test passing for the wrong cause.
        assert "result" not in retry, "the retry must not have published"
        assert "already" in str(retry["error"]) and "running" in str(retry["error"])

        # One version, one snapshot, one reserved number: the retry left no trace anywhere.
        assert [
            v["version"]
            for v in test_set_index.get_test_set_versions({"testSetId": "ts1"})
        ] == [1]
        assert copies == [1], "only the first attempt may copy"
        assert self._baseline_keys(s3, "ts1/versions/2/baseline/") == []
        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert int(meta["latestVersion"]) == 1, "the retry must not reserve a number"

        # And the attempt that was in flight finished normally, with the labels it froze.
        assert published["version"] == 1
        assert published["label"] == "reviewed"
        assert published["snapshotObjectCount"] == 1
        assert published["hasStoredLabels"] is True
        frozen = json.loads(
            s3.get_object(
                Bucket="test-set-bucket",
                Key="ts1/versions/1/baseline/a.pdf/sections/1/result.json",
            )["Body"].read()
        )
        assert frozen["inference_result"]["total"] == "as-published"

    def test_a_failed_attempt_releases_its_claim_so_a_retry_can_publish(
        self, labeling_env, monkeypatch
    ):
        """Otherwise a token whose first attempt died is locked out forever, and the dialog
        can only ever report the same refusal."""
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)
        monkeypatch.setattr(test_set_index, "_SNAPSHOT_MAX_OBJECTS", 0)

        with pytest.raises(Exception, match="more than the 0"):
            test_set_index.publish_test_set_version(
                {"input": {"testSetId": "ts1", "clientToken": "tok-1"}}
            )
        assert "Item" not in table.get_item(
            Key={"PK": "testset#ts1", "SK": "publishclaim#tok-1"}
        )

        monkeypatch.setattr(test_set_index, "_SNAPSHOT_MAX_OBJECTS", 6000)
        result = test_set_index.publish_test_set_version(
            {"input": {"testSetId": "ts1", "clientToken": "tok-1"}}
        )

        assert result["snapshotObjectCount"] == 1

    def test_a_version_row_beats_a_claim_that_never_recorded_it(self, labeling_env):
        """The window between the two writes.

        An attempt writes its version row and then records that row on its claim. Killed
        between the two — or told its row write failed when it had in fact landed — it leaves
        a version row and a claim that does not name it. The row is the durable record, so a
        retry must replay it rather than publish a second version once the claim looks
        abandoned.
        """
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)
        test_set_index.publish_test_set_version(
            {"input": {"testSetId": "ts1", "label": "reviewed", "clientToken": "tok-1"}}
        )
        # Roll the claim back to the state it had before it recorded the version, and age it
        # past the point where any attempt could still be running.
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "publishclaim#tok-1",
                "ItemType": "testset_publish_claim",
                "claimedAt": (datetime.utcnow() - timedelta(seconds=600)).isoformat()
                + "Z",
            }
        )

        result = test_set_index.publish_test_set_version(
            {"input": {"testSetId": "ts1", "clientToken": "tok-1"}}
        )

        assert result["version"] == 1
        assert result["label"] == "reviewed"
        assert [
            v["version"]
            for v in test_set_index.get_test_set_versions({"testSetId": "ts1"})
        ] == [1]

    def test_a_released_claim_does_not_republish_a_version_that_landed(
        self, labeling_env
    ):
        """A failure releases the claim so a retry is not locked out — but the write it
        failed on may have landed anyway (a lost response, not a lost write). The retry
        re-claims cleanly, so only the version row can tell it to stop."""
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)
        test_set_index.publish_test_set_version(
            {"input": {"testSetId": "ts1", "clientToken": "tok-1"}}
        )
        # The claim as a released one leaves it: absent entirely.
        table.delete_item(Key={"PK": "testset#ts1", "SK": "publishclaim#tok-1"})

        result = test_set_index.publish_test_set_version(
            {"input": {"testSetId": "ts1", "clientToken": "tok-1"}}
        )

        assert result["version"] == 1
        assert [
            v["version"]
            for v in test_set_index.get_test_set_versions({"testSetId": "ts1"})
        ] == [1]

    def test_two_retries_reading_one_abandoned_claim_do_not_both_publish(
        self, labeling_env
    ):
        """Both read the same abandoned claim before either writes. An unconditional takeover
        lets both conclude they own it, both find no version row, and both publish."""
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)
        abandoned = (datetime.utcnow() - timedelta(seconds=600)).isoformat() + "Z"
        observed = {
            "PK": "testset#ts1",
            "SK": "publishclaim#tok-1",
            "ItemType": "testset_publish_claim",
            "claimedAt": abandoned,
        }
        table.put_item(Item=observed)

        # The first retry takes it over, which replaces `claimedAt`.
        first = test_set_index._take_over_publish_claim("ts1", "tok-1", observed)
        # The second retry read the same claim a moment earlier, so it is conditioning on a
        # value that no longer exists.
        second = test_set_index._take_over_publish_claim("ts1", "tok-1", observed)

        assert first is not None
        assert second is None, "the loser must not also be told it owns the claim"

    def test_a_late_release_does_not_delete_the_retrys_claim(self, labeling_env):
        """The release is issued before the dispatcher gives up, and nothing orders the two, so
        it can land after a retry has claimed cleanly. Deleting the retry's claim would leave a
        third attempt free to run concurrently with it."""
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)
        mine = "2026-01-01T00:00:00+00:00"
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "publishclaim#tok-1",
                "ItemType": "testset_publish_claim",
                "claimedAt": mine,
            }
        )
        # A retry claims, replacing claimedAt with its own.
        theirs = datetime.now(timezone.utc).isoformat()
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "publishclaim#tok-1",
                "ItemType": "testset_publish_claim",
                "claimedAt": theirs,
            }
        )

        # The first attempt's release lands now.
        test_set_index._release_publish_claim("ts1", "tok-1", mine)

        surviving = table.get_item(
            Key={"PK": "testset#ts1", "SK": "publishclaim#tok-1"}
        )["Item"]
        assert surviving["claimedAt"] == theirs, "the retry's claim must survive"

    def test_a_claim_naming_a_missing_version_does_not_lock_the_token_out(
        self, labeling_env
    ):
        """A claim that names a version whose row is gone would otherwise refuse every retry
        forever: the row lookup finds nothing, and the claim is never treated as abandoned
        because it carries a version number."""
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)
        test_set_index.publish_test_set_version(
            {"input": {"testSetId": "ts1", "clientToken": "tok-1"}}
        )
        table.delete_item(Key={"PK": "testset#ts1", "SK": "version#000001"})

        result = test_set_index.publish_test_set_version(
            {"input": {"testSetId": "ts1", "clientToken": "tok-1"}}
        )

        assert result["version"] == 2

    def test_the_stale_threshold_stays_clear_of_the_deployed_timeout(self):
        """Two constants in two files with nothing linking them. The threshold is only sound
        while it exceeds the longest an attempt can live, which the template decides."""
        template = pathlib.Path(test_set_index.__file__).parents[3] / "template.yaml"
        block = template.read_text(encoding="utf-8").split("TestSetResolverFunction:")[
            1
        ]
        # Up to the next top-level resource, so this reads that function's own Timeout.
        boundary = re.search(r"\n  \w+:\n    Type:", block)
        if boundary:
            block = block[: boundary.start()]
        found = re.search(r"^\s+Timeout:\s*(\d+)", block, re.MULTILINE)
        assert found, "TestSetResolverFunction declares no Timeout"
        timeout = int(found.group(1))

        assert test_set_index._PUBLISH_CLAIM_STALE_SECONDS >= 2 * timeout, (
            f"a claim is assumed abandoned after "
            f"{test_set_index._PUBLISH_CLAIM_STALE_SECONDS}s, but the resolver may run for "
            f"{timeout}s"
        )

    def test_a_claim_expires_on_its_own_rather_than_accumulating(self, labeling_env):
        # One row per publish, forever, is the alternative. Cleanup only — TTL deletion is
        # best-effort, so nothing depends on it having happened.
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)

        test_set_index.publish_test_set_version(
            {"input": {"testSetId": "ts1", "clientToken": "tok-1"}}
        )

        claim = table.get_item(Key={"PK": "testset#ts1", "SK": "publishclaim#tok-1"})[
            "Item"
        ]
        assert int(claim["ExpiresAfter"]) > int(time.time())

    def test_a_claim_older_than_the_function_can_live_is_taken_over(self, labeling_env):
        """A killed attempt leaves a claim nothing will ever complete or release. The
        resolver's Timeout is 60s, so a claim past double that cannot have a live owner."""
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)
        stale = datetime.utcnow() - timedelta(seconds=600)
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "publishclaim#tok-1",
                "ItemType": "testset_publish_claim",
                "claimedAt": stale.isoformat() + "Z",
            }
        )

        result = test_set_index.publish_test_set_version(
            {"input": {"testSetId": "ts1", "clientToken": "tok-1"}}
        )

        assert result["version"] == 1

    def test_publishing_without_a_token_still_publishes_every_time(self, labeling_env):
        # Two deliberate publishes are two versions; the token is opt-in and its absence
        # must not dedupe anything.
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)

        test_set_index.publish_test_set_version({"input": {"testSetId": "ts1"}})
        test_set_index.publish_test_set_version({"input": {"testSetId": "ts1"}})

        assert [
            v["version"]
            for v in test_set_index.get_test_set_versions({"testSetId": "ts1"})
        ] == [1, 2]

    def test_a_published_version_survives_a_regenerate_then_annotate(
        self, labeling_env
    ):
        """The sequence that made a published version mutable.

        Publish v1; regenerate the draft labels, which rewrites ``{id}/baseline/``
        wholesale; then open an annotation draft. Taking the copy at draft-open time
        snapshotted the *regenerated* labels as v1, so v1's content became labels that
        were never v1's — and a run pinned to v1 scored against them, with nothing in the
        version row changing to say so.
        """
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3, value="as-published")
        test_set_index.publish_test_set_version({"input": {"testSetId": "ts1"}})

        # Generate draft labels: the live baselines are rewritten in place.
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=json.dumps({"inference_result": {"total": "regenerated"}}).encode(),
        )

        # A colleague clicks Annotate.
        result = test_set_index.open_test_set_annotation_draft(
            {"input": {"testSetId": "ts1"}}
        )

        assert (result["baseVersion"], result["draftVersion"]) == (1, 2)
        frozen = json.loads(
            s3.get_object(
                Bucket="test-set-bucket",
                Key="ts1/versions/1/baseline/a.pdf/sections/1/result.json",
            )["Body"].read()
        )
        assert frozen["inference_result"]["total"] == "as-published"
        # Nothing to copy: v1 was frozen when it was published.
        assert result["snapshotObjectCount"] == 0

    def test_a_version_published_before_snapshots_existed_is_backfilled_once(
        self, labeling_env
    ):
        """An existing deployment's v1 rows have no snapshot, so the number refers to
        nothing. The current labels are the most that can still be captured for it —
        they are not what was published, and the row's missing snapshotObjectCount is
        what says so.
        """
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3, value="unknown-provenance")
        # A version row as an older release wrote it: no snapshotObjectCount, no bytes.
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "version#000001",
                "ItemType": "testset_version",
                "testSetId": "ts1",
                "versionNumber": 1,
                "label": "v1",
            }
        )
        table.update_item(
            Key={"PK": "testset#ts1", "SK": "metadata"},
            UpdateExpression="SET publishedVersion = :v, latestVersion = :v",
            ExpressionAttributeValues={":v": 1},
        )

        result = test_set_index.open_test_set_annotation_draft(
            {"input": {"testSetId": "ts1"}}
        )

        assert result["snapshotObjectCount"] == 1
        assert self._baseline_keys(s3, "ts1/versions/1/baseline/")
        # Detectable, not repairable: the row still reports no publish-time snapshot.
        [version] = test_set_index.get_test_set_versions({"testSetId": "ts1"})
        assert version["snapshotObjectCount"] is None
        # But it does have labels to score against now, which is a different question and
        # the one a run pinned to it turns on.
        assert version["hasStoredLabels"] is True

    def test_whether_a_version_has_stored_labels_is_not_its_object_count(
        self, labeling_env
    ):
        """The two disagree in both directions, so a reader must not substitute one.

        A version published from a set with no labels yet has a count of 0 and an empty
        prefix — a run pinned to it scores the set's current labels. A version published
        before publishing copied anything has no count at all and yet does have labels once
        annotation backfilled them. Reading the count as "has content" is wrong for the
        first; reading its absence that way is wrong for the second.
        """
        table, s3 = labeling_env
        # A set with a document but no ground truth for it.
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")

        test_set_index.publish_test_set_version({"input": {"testSetId": "ts1"}})

        [version] = test_set_index.get_test_set_versions({"testSetId": "ts1"})
        assert version["snapshotObjectCount"] == 0
        assert version["hasStoredLabels"] is False

    def test_opening_a_draft_does_not_fill_a_version_published_with_no_labels(
        self, labeling_env
    ):
        """A count of 0 is what publishing froze, not a version that predates snapshots.

        A version published while the set held no labels has no stored labels, and a
        run pinned to it falls back to the set's current labels with the picker saying
        so. Opening an annotation draft after labels were written must leave it that
        way; filling the empty prefix then would freeze labels written after the
        version was published.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        test_set_index.publish_test_set_version({"input": {"testSetId": "ts1"}})

        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=json.dumps({"inference_result": {"total": "written-later"}}).encode(),
        )
        result = test_set_index.open_test_set_annotation_draft(
            {"input": {"testSetId": "ts1"}}
        )

        assert (result["baseVersion"], result["draftVersion"]) == (1, 2)
        assert result["snapshotObjectCount"] == 0
        assert self._baseline_keys(s3, "ts1/versions/1/baseline/") == []
        [version] = test_set_index.get_test_set_versions({"testSetId": "ts1"})
        assert version["snapshotObjectCount"] == 0
        assert version["hasStoredLabels"] is False

    def test_an_oversize_set_is_refused_at_publish_with_no_version_written(
        self, labeling_env, monkeypatch
    ):
        """The copy is bounded, so publishing a set too large to freeze inside one
        request has to refuse rather than write a version it cannot back with bytes."""
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)
        monkeypatch.setattr(test_set_index, "_SNAPSHOT_MAX_OBJECTS", 0)

        with pytest.raises(Exception, match="more than the 0"):
            test_set_index.publish_test_set_version({"input": {"testSetId": "ts1"}})

        assert "Item" not in table.get_item(
            Key={"PK": "testset#ts1", "SK": "version#000001"}
        )
        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert meta.get("publishedVersion") is None
        assert self._baseline_keys(s3, "ts1/versions/1/baseline/") == []

    def test_a_set_with_no_published_version_gets_its_arriving_labels_captured(
        self, labeling_env
    ):
        """The "even if we still have ground truth" case.

        An uploaded set has never been published, so without this the labels it arrived
        with would be the ones overwritten, with nothing recording what they were.
        """
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)

        result = test_set_index.open_test_set_annotation_draft(
            {"input": {"testSetId": "ts1"}}
        )

        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert int(meta["publishedVersion"]) == 1
        assert result["baseVersion"] == 1
        versions = test_set_index.get_test_set_versions({"testSetId": "ts1"})
        assert [v["label"] for v in versions] == ["As uploaded"]

    def test_opening_a_draft_does_not_move_the_active_reference(self, labeling_env):
        """An Annotator may open a transition; deciding which version every future run
        of the set scores against is publishTestSetVersion's, Admin/Author only. The
        internal publish of v1 therefore leaves activeReference alone — runs default
        to current labels and pin only when asked, so nothing depends on it here."""
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)

        test_set_index.open_test_set_annotation_draft({"input": {"testSetId": "ts1"}})

        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert int(meta["publishedVersion"]) == 1
        assert meta.get("activeReference") is None

    def test_a_draft_still_closes_when_a_newer_publish_already_won(self, labeling_env):
        """The REMOVE rode on the conditional pointer update and was lost with it,
        leaving the annotate view reporting an open transition toward a version that
        already existed."""
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)
        test_set_index.open_test_set_annotation_draft({"input": {"testSetId": "ts1"}})
        # A concurrent publish advanced the pointer past what this one will reserve
        # (latestVersion + 1 = 2), so the conditional pointer update loses.
        table.update_item(
            Key={"PK": "testset#ts1", "SK": "metadata"},
            UpdateExpression="SET publishedVersion = :v",
            ExpressionAttributeValues={":v": 9},
        )

        test_set_index.publish_test_set_version(
            {"input": {"testSetId": "ts1", "label": "later"}}
        )

        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert int(meta["publishedVersion"]) == 9, "the newer pointer must win"
        assert "draftVersion" not in meta

    def test_the_draft_number_follows_the_counter_publish_uses(self, labeling_env):
        """publish reserves latestVersion + 1, and a failed version write leaves a gap
        by design, so publishedVersion + 1 can name a version the next publish will
        never create — and the badge and ?v= link would name it too."""
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)
        test_set_index.publish_test_set_version(
            {"input": {"testSetId": "ts1", "label": "v1"}}
        )
        table.update_item(
            Key={"PK": "testset#ts1", "SK": "metadata"},
            UpdateExpression="SET latestVersion = :v",
            ExpressionAttributeValues={":v": 3},
        )

        result = test_set_index.open_test_set_annotation_draft(
            {"input": {"testSetId": "ts1"}}
        )

        assert result["baseVersion"] == 1
        assert result["draftVersion"] == 4

    def test_an_oversize_set_is_refused_with_a_reason_and_no_pointer(
        self, labeling_env, monkeypatch
    ):
        """The pointer is written after the copy, so a set too large for one request
        used to fail with a generic error and fail identically on every retry."""
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)
        monkeypatch.setattr(test_set_index, "_SNAPSHOT_MAX_OBJECTS", 0)

        with pytest.raises(Exception, match="more than the 0"):
            test_set_index.open_test_set_annotation_draft(
                {"input": {"testSetId": "ts1"}}
            )

        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert "draftVersion" not in meta
        assert self._baseline_keys(s3, "ts1/versions/1/baseline/") == []

    def test_opening_a_draft_twice_is_idempotent(self, labeling_env):
        """The annotate view calls this on entry, so a second call must not open a
        second transition or re-copy thousands of objects."""
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)

        first = test_set_index.open_test_set_annotation_draft(
            {"input": {"testSetId": "ts1"}}
        )
        second = test_set_index.open_test_set_annotation_draft(
            {"input": {"testSetId": "ts1"}}
        )

        assert second["draftVersion"] == first["draftVersion"]
        assert second["baseVersion"] == first["baseVersion"]
        assert second["alreadyOpen"] is True
        assert second["snapshotObjectCount"] == 0

    def test_a_second_annotator_opening_at_the_same_moment_gets_the_same_draft(
        self, labeling_env
    ):
        """The idempotency above is a read; this is the write it has to survive.

        Two annotators pressing Start annotating on one set both read no draft, both
        compute a version and both write it. Unconditional, the later write replaced
        the earlier: the metadata row named one transition while two had been opened,
        and the queue links the first annotator was given belonged to a transition the
        row no longer mentioned. (The window is two deliberate presses, not every page
        load -- the workspace does not open a transition on arrival, and a UI test
        pins that it is never reached from a `useEffect`.)

        The interleaving is forced rather than raced -- the competing open is
        committed inside the metadata read this call goes on to compute from, so
        there is no thread, no sleep and no dependence on the scheduler. Only the
        first read is intercepted, so the conflict path's own re-read sees the
        settled row.

        The set is published first on purpose. On the never-published path this
        call publishes a base version itself, and publishing *removes*
        ``draftVersion`` as part of committing a transition, so a competitor seeded
        before that point is erased by the call under test and the overlap being
        modelled never exists. The already-published path is both the common one
        and the only one where the window is real.
        """
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)
        test_set_index.publish_test_set_version({"input": {"testSetId": "ts1"}})
        real_get = test_set_index.db_client.get_item
        reads = {"n": 0}

        def competing_get(key):
            item = real_get(key)
            if key.get("SK") == "metadata":
                reads["n"] += 1
                if reads["n"] == 1:
                    # The other annotator's open lands here, after this call has
                    # taken its snapshot and before it writes.
                    table.update_item(
                        Key={"PK": "testset#ts1", "SK": "metadata"},
                        UpdateExpression="SET draftVersion = :d",
                        ExpressionAttributeValues={":d": 2},
                    )
            return item

        test_set_index.db_client.get_item = competing_get
        try:
            result = test_set_index.open_test_set_annotation_draft(
                {"input": {"testSetId": "ts1"}}
            )
        finally:
            test_set_index.db_client.get_item = real_get

        # The winner's transition is reported, not a second one, and the row still
        # names exactly that transition.
        assert result["draftVersion"] == 2
        assert result["alreadyOpen"] is True
        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert int(meta["draftVersion"]) == 2
        # The overlap is asserted rather than assumed: with no competing write this
        # test would pass against the unguarded version too.
        assert reads["n"] >= 1

    def test_a_never_published_set_still_loses_one_of_two_simultaneous_opens(
        self, labeling_env
    ):
        """Records the residual the condition above does **not** cover.

        This asserts the defective outcome on purpose, because the alternative is a
        reader concluding from the guarded test alone that every overlap is closed.

        On a set with no published version the call publishes one first, and
        publishing *removes* ``draftVersion`` as part of committing its own
        transition. So when the other caller's whole open lands before this one's
        publish, this call clears the winner's pointer itself and then finds
        ``attribute_not_exists(draftVersion)`` true. Both callers report
        ``alreadyOpen: False``, two transitions exist, and the row names only the
        later one -- which is the loss the condition closes on every other path.

        No condition fixes this: nothing a predicate can read distinguishes "nobody
        has claimed" from "I removed the claim a moment ago". It needs the publish and
        the claim to become one atomic step, which is a restructure of the resolver
        and is deliberately not in this change. The exposure is the first annotation
        session of a set and no other.

        Change the outcome and this test should be rewritten to assert the fix, not
        deleted -- the assertions below are the measurement, not the goal.
        """
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)
        real_get = test_set_index.db_client.get_item
        state = {"reads": 0, "winner": None}

        def competing_get(key):
            item = real_get(key)
            if key.get("SK") == "metadata":
                state["reads"] += 1
                if state["reads"] == 1:
                    # The other annotator's *entire* open, publish included, between
                    # this call's read and its own publish. Un-patched for the
                    # duration so the competitor is an ordinary correct caller.
                    test_set_index.db_client.get_item = real_get
                    state["winner"] = test_set_index.open_test_set_annotation_draft(
                        {"input": {"testSetId": "ts1"}}
                    )
                    test_set_index.db_client.get_item = competing_get
            return item

        test_set_index.db_client.get_item = competing_get
        try:
            mine = test_set_index.open_test_set_annotation_draft(
                {"input": {"testSetId": "ts1"}}
            )
        finally:
            test_set_index.db_client.get_item = real_get

        # The competitor really did open a transition and really did publish, so the
        # overlap under test exists rather than being asserted into being.
        assert state["winner"]["draftVersion"] == 2
        assert state["winner"]["alreadyOpen"] is False
        # And this call opened a second one instead of being refused.
        assert mine["draftVersion"] == 3
        assert mine["alreadyOpen"] is False
        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert int(meta["draftVersion"]) == 3, (
            "the row names only the later transition; the winner's queue links point "
            "at a transition it no longer mentions"
        )

    def test_the_draft_is_recorded_on_the_set(self, labeling_env):
        # The queue link is built from this, so it has to be readable afterwards.
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)

        test_set_index.open_test_set_annotation_draft({"input": {"testSetId": "ts1"}})

        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert int(meta["draftVersion"]) == 2

    def test_publishing_closes_the_open_draft(self, labeling_env):
        """Otherwise the view reports a transition toward a version that already exists,
        and the next session never snapshots."""
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)
        test_set_index.open_test_set_annotation_draft({"input": {"testSetId": "ts1"}})

        test_set_index.publish_test_set_version({"input": {"testSetId": "ts1"}})

        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert "draftVersion" not in meta

    def test_a_second_session_after_publishing_snapshots_again(self, labeling_env):
        # v2 is now published, so the next transition is 2 -> 3 and preserves v2.
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)
        test_set_index.open_test_set_annotation_draft({"input": {"testSetId": "ts1"}})
        test_set_index.publish_test_set_version({"input": {"testSetId": "ts1"}})

        result = test_set_index.open_test_set_annotation_draft(
            {"input": {"testSetId": "ts1"}}
        )

        assert (result["baseVersion"], result["draftVersion"]) == (2, 3)
        assert self._baseline_keys(s3, "ts1/versions/2/baseline/")

    def test_the_snapshot_copies_every_object_past_a_pagination_boundary(
        self, labeling_env
    ):
        """list_objects_v2 pages at 1000. A 2000-document set is real (Fake-W2), so an
        unpaginated copy would silently preserve only the first page of a version."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        for i in range(1005):
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/doc{i:04d}.pdf/sections/1/result.json",
                Body=b"{}",
            )

        result = test_set_index.open_test_set_annotation_draft(
            {"input": {"testSetId": "ts1"}}
        )

        assert result["snapshotObjectCount"] == 1005
        assert len(self._baseline_keys(s3, "ts1/versions/1/baseline/")) == 1005

    def test_the_queue_reports_the_open_transition(self, labeling_env):
        """So the workspace can tell "in a transition" from "not started" on entry.

        Without this the only way to find out would be calling
        openTestSetAnnotationDraft — which snapshots, so probing with it would open a
        transition merely by visiting the page. That is the silent commitment the whole
        mechanism exists to remove, so the read has to be a read.
        """
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)

        _build_queue_summaries(s3)

        before = test_set_index.get_annotation_queue({"testSetId": "ts1"}, None)
        assert before["draftVersion"] is None
        assert before["baseVersion"] is None

        test_set_index.open_test_set_annotation_draft({"input": {"testSetId": "ts1"}})

        after = test_set_index.get_annotation_queue({"testSetId": "ts1"}, None)
        assert after["draftVersion"] == 2
        assert after["baseVersion"] == 1

    def test_the_queue_stops_reporting_a_transition_once_published(self, labeling_env):
        table, s3 = labeling_env
        self._seed_labelled_set(table, s3)
        test_set_index.open_test_set_annotation_draft({"input": {"testSetId": "ts1"}})

        test_set_index.publish_test_set_version({"input": {"testSetId": "ts1"}})

        _build_queue_summaries(s3)

        queue = test_set_index.get_annotation_queue({"testSetId": "ts1"}, None)
        assert queue["draftVersion"] is None

    def test_an_unknown_test_set_is_refused(self, labeling_env):
        _table, _s3 = labeling_env

        with pytest.raises(test_set_index.ResourceNotFound, match="not found"):
            test_set_index.open_test_set_annotation_draft(
                {"input": {"testSetId": "nope"}}
            )

    def test_the_operation_is_annotator_reachable_and_scope_checked(self, labeling_env):
        # Both halves matter: an annotator starts the session, and group membership alone
        # would let them open a transition on a set they were never assigned.
        assert "openTestSetAnnotationDraft" in test_set_index.ANNOTATOR_ALLOWED_FIELDS
        source = pathlib.Path(test_set_index.__file__).read_text(encoding="utf-8")
        branch = source.split('elif field_name == "openTestSetAnnotationDraft":')[1]
        branch = branch.split("elif field_name ==")[0]
        assert _SCOPE_CHECK in branch

    # ------------------------------------------------- zip upload: the set's name

    def test_the_supplied_name_is_used_not_the_zip_filename(self, labeling_env):
        """The reported bug: type a name, get the archive's.

        `TestSetUploadInput` carried no `name` at all, so the wizard collected and
        validated a name it had nowhere to send, and the resolver derived one from the
        filename. There were no tests for this resolver, which is how it survived.
        """
        table, _s3 = labeling_env

        result = test_set_index.add_test_set_from_upload(
            {
                "input": {
                    "fileName": "Archive.zip",
                    "fileSize": 1024,
                    "name": "my-test-set",
                    "description": "",
                }
            }
        )

        assert result["testSetId"] == "my-test-set"
        item = table.get_item(Key={"PK": "testset#my-test-set", "SK": "metadata"})[
            "Item"
        ]
        assert item["name"] == "my-test-set"

    def test_a_name_with_spaces_becomes_a_slugged_id(self, labeling_env):
        table, _s3 = labeling_env

        result = test_set_index.add_test_set_from_upload(
            {"input": {"fileName": "Archive.zip", "fileSize": 1, "name": "My Test Set"}}
        )

        assert result["testSetId"] == "my-test-set"
        item = table.get_item(Key={"PK": "testset#my-test-set", "SK": "metadata"})[
            "Item"
        ]
        # The display name keeps what was typed; only the id is slugged.
        assert item["name"] == "My Test Set"

    def test_no_name_still_falls_back_to_the_filename(self, labeling_env):
        # Kept working on purpose: the field is optional because this mutation has
        # shipped since 0.6.1, so a direct caller that sends no name must not break.
        table, _s3 = labeling_env

        result = test_set_index.add_test_set_from_upload(
            {"input": {"fileName": "Archive.zip", "fileSize": 1}}
        )

        assert result["testSetId"] == "archive"
        assert (
            table.get_item(Key={"PK": "testset#archive", "SK": "metadata"})["Item"][
                "name"
            ]
            == "Archive"
        )

    def test_a_blank_name_falls_back_rather_than_creating_an_empty_id(
        self, labeling_env
    ):
        # `name: "   "` from a form is not a name.
        _table, _s3 = labeling_env

        result = test_set_index.add_test_set_from_upload(
            {"input": {"fileName": "Archive.zip", "fileSize": 1, "name": "   "}}
        )

        assert result["testSetId"] == "archive"

    def test_an_uppercase_extension_still_yields_a_clean_fallback_name(
        self, labeling_env
    ):
        # Stripping the suffix by length handles any case; the previous code needed a
        # `.replace` per spelling and would have missed e.g. ".Zip".
        _table, _s3 = labeling_env

        result = test_set_index.add_test_set_from_upload(
            {"input": {"fileName": "Archive.ZIP", "fileSize": 1}}
        )

        assert result["testSetId"] == "archive"

    def test_a_supplied_name_that_is_not_a_valid_set_name_is_refused(
        self, labeling_env
    ):
        # The name now reaching validation is the caller's, so its rejection has to name
        # the caller's problem rather than a filename they did not choose.
        _table, _s3 = labeling_env

        with pytest.raises(Exception, match="letters, numbers, spaces"):
            test_set_index.add_test_set_from_upload(
                {
                    "input": {
                        "fileName": "Archive.zip",
                        "fileSize": 1,
                        "name": "bad/name",
                    }
                }
            )

    def test_a_repeated_section_id_is_refused(self, labeling_env):
        """Sections are keyed by id when the existing baselines are looked up, so a
        repeated id writes the same baseline content into two section files and
        renumbers around a group that no longer exists. The page-level checks cannot
        catch it: both groups' pages are legitimately accounted for."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        self._seed_packet(s3, {"1": ("FieldTicket", [0, 1]), "2": ("Invoice", [2])})

        with pytest.raises(Exception, match="more than once"):
            test_set_index.update_test_set_document_sections(
                {
                    "input": {
                        "testSetId": "ts1",
                        "objectKey": "packet.pdf",
                        "sections": [
                            {
                                "sectionId": "1",
                                "documentClass": "FieldTicket",
                                "pageIndices": [0],
                            },
                            {
                                "sectionId": "1",
                                "documentClass": "Invoice",
                                "pageIndices": [1],
                            },
                            {
                                "sectionId": "2",
                                "documentClass": "Invoice",
                                "pageIndices": [2],
                            },
                        ],
                    }
                }
            )

        # Nothing written: the refusal happens in validation, before any put_object.
        after = self._read_sections(s3)
        assert after["1"]["split_document"]["page_indices"] == [0, 1]
        assert after["2"]["split_document"]["page_indices"] == [2]

    def test_a_custom_page_order_survives_the_save(self, labeling_env):
        """The defect this pair of tests exists for.

        ``page_indices`` records the section's reading order as well as its membership:
        ``split_accuracy_with_order`` compares the two lists with ``==`` and half the
        graded packet score is Kendall's Tau over each page's position
        (``stickler_backend/doc_split.py:111``). This once called ``sorted()`` here, so a
        reviewer's authored order was discarded on every save — and the value written was
        still plausible-looking JSON, so nothing raised.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        self._seed_packet(s3, {"1": ("FieldTicket", [0, 1]), "2": ("Invoice", [2, 3])})

        test_set_index.update_test_set_document_sections(
            {
                "input": {
                    "testSetId": "ts1",
                    "objectKey": "packet.pdf",
                    "sections": [
                        # Page 1 read before page 0: a packet assembled out of order.
                        {
                            "sectionId": "1",
                            "documentClass": "FieldTicket",
                            "pageIndices": [1, 0],
                        },
                        {
                            "sectionId": "2",
                            "documentClass": "Invoice",
                            "pageIndices": [3, 2],
                        },
                    ],
                }
            }
        )

        after = self._read_sections(s3)
        assert after["1"]["split_document"]["page_indices"] == [1, 0]
        assert after["2"]["split_document"]["page_indices"] == [3, 2]
        # And the values are still preserved alongside the order.
        assert after["1"]["inference_result"] == {"field": "value-from-1"}
        assert after["1"]["labelSource"] == "reviewed-human"

    def test_the_response_reports_the_order_actually_written(self, labeling_env):
        """The client redraws its board from this, so a sorted response would show the
        reviewer an order that is not what is on disk."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        self._seed_packet(s3, {"1": ("Invoice", [0, 1, 2])})

        result = test_set_index.update_test_set_document_sections(
            {
                "input": {
                    "testSetId": "ts1",
                    "objectKey": "packet.pdf",
                    "sections": [
                        {
                            "sectionId": "1",
                            "documentClass": "Invoice",
                            "pageIndices": [2, 0, 1],
                        }
                    ],
                }
            }
        )

        assert result["sections"][0]["pageIndices"] == [2, 0, 1]
        assert self._read_sections(s3)["1"]["split_document"]["page_indices"] == [
            2,
            0,
            1,
        ]

    def test_a_class_only_edit_does_not_normalise_an_existing_order(self, labeling_env):
        """The worst shape of the bug: a reviewer who touched only the *class* would have
        silently rewritten the section's page order as a side effect, changing a metric
        they never went near."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        self._seed_packet(s3, {"1": ("FieldTicket", [2, 0, 1])})

        test_set_index.update_test_set_document_sections(
            {
                "input": {
                    "testSetId": "ts1",
                    "objectKey": "packet.pdf",
                    "sections": [
                        {
                            "sectionId": "1",
                            "documentClass": "Invoice",
                            "pageIndices": [2, 0, 1],
                        }
                    ],
                }
            }
        )

        after = self._read_sections(s3)
        assert after["1"]["document_class"]["type"] == "Invoice"
        assert after["1"]["split_document"]["page_indices"] == [2, 0, 1]

    def test_section_order_keys_on_the_lowest_page_not_the_first_listed(
        self, labeling_env
    ):
        """Now that a section can carry a manual page order, ``min`` and ``[0]`` differ.

        A section's place in the document is where it *starts*, so section ordering keys on
        the lowest page. Keying on the first listed page would let a within-section reorder
        silently renumber the sections around it.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        self._seed_packet(s3, {"1": ("FieldTicket", [0, 1]), "2": ("Invoice", [2, 3])})

        result = test_set_index.update_test_set_document_sections(
            {
                "input": {
                    "testSetId": "ts1",
                    "objectKey": "packet.pdf",
                    "sections": [
                        # Reads page 3 first, but still starts at page 2.
                        {
                            "sectionId": "2",
                            "documentClass": "Invoice",
                            "pageIndices": [3, 2],
                        },
                        {
                            "sectionId": "1",
                            "documentClass": "FieldTicket",
                            "pageIndices": [0, 1],
                        },
                    ],
                }
            }
        )

        # FieldTicket still comes first: it starts at page 0.
        assert [s["documentClass"] for s in result["sections"]] == [
            "FieldTicket",
            "Invoice",
        ]

    def test_sections_are_renumbered_so_ids_agree_with_page_order(self, labeling_env):
        """Consumers take a section's group index from its position in a list.

        `compute_graded_packet_metrics` enumerates the sections it is given, and nothing
        guarantees that list is in page order. Numbering 1..N by first page makes id
        order, lexical key order and page order the same thing, so no consumer can
        disagree about which group a page belongs to.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        self._seed_packet(s3, {"1": ("FieldTicket", [2, 3]), "2": ("Invoice", [0, 1])})

        result = test_set_index.update_test_set_document_sections(
            {
                "input": {
                    "testSetId": "ts1",
                    "objectKey": "packet.pdf",
                    "sections": [
                        {
                            "sectionId": "1",
                            "documentClass": "FieldTicket",
                            "pageIndices": [2, 3],
                        },
                        {
                            "sectionId": "2",
                            "documentClass": "Invoice",
                            "pageIndices": [0, 1],
                        },
                    ],
                }
            }
        )

        after = self._read_sections(s3)
        # Section 1 now holds the FIRST pages, and carries the content that came with
        # them — the values follow their pages, not their old id.
        assert after["1"]["split_document"]["page_indices"] == [0, 1]
        assert after["1"]["inference_result"] == {"field": "value-from-2"}
        assert after["2"]["split_document"]["page_indices"] == [2, 3]
        assert after["2"]["inference_result"] == {"field": "value-from-1"}
        assert [s["pageIndices"] for s in result["sections"]] == [[0, 1], [2, 3]]

    def test_merging_two_sections_removes_the_leftover_file(self, labeling_env):
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        self._seed_packet(s3, {"1": ("FieldTicket", [0, 1]), "2": ("Invoice", [2, 3])})

        test_set_index.update_test_set_document_sections(
            {
                "input": {
                    "testSetId": "ts1",
                    "objectKey": "packet.pdf",
                    "sections": [
                        {
                            "sectionId": "1",
                            "documentClass": "FieldTicket",
                            "pageIndices": [0, 1, 2, 3],
                        }
                    ],
                }
            }
        )

        after = self._read_sections(s3)
        # A stale section/2/result.json left behind would be read as a real section by
        # every consumer, including scoring.
        assert list(after) == ["1"]

    def test_a_new_section_is_written_with_no_field_values(self, labeling_env):
        """Splitting one section into two: the new half has nothing extracted yet.

        Writing an empty inference_result states that plainly; inventing a copy of the
        original's values would look like extracted data that no model produced.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        self._seed_packet(s3, {"1": ("FieldTicket", [0, 1, 2, 3])})

        test_set_index.update_test_set_document_sections(
            {
                "input": {
                    "testSetId": "ts1",
                    "objectKey": "packet.pdf",
                    "sections": [
                        {
                            "sectionId": "1",
                            "documentClass": "FieldTicket",
                            "pageIndices": [0, 1],
                        },
                        {
                            "sectionId": "99",
                            "documentClass": "Invoice",
                            "pageIndices": [2, 3],
                        },
                    ],
                }
            }
        )

        after = self._read_sections(s3)
        assert after["1"]["inference_result"] == {"field": "value-from-1"}
        assert after["2"]["inference_result"] == {}
        assert after["2"]["document_class"]["type"] == "Invoice"

    def test_a_page_in_two_sections_is_refused(self, labeling_env):
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        self._seed_packet(s3, {"1": ("FieldTicket", [0, 1]), "2": ("Invoice", [2, 3])})

        with pytest.raises(Exception, match="in both section"):
            test_set_index.update_test_set_document_sections(
                {
                    "input": {
                        "testSetId": "ts1",
                        "objectKey": "packet.pdf",
                        "sections": [
                            {"sectionId": "1", "pageIndices": [0, 1, 2]},
                            {"sectionId": "2", "pageIndices": [2, 3]},
                        ],
                    }
                }
            )

    def test_dropping_a_labelled_page_is_refused(self, labeling_env):
        """Losing a page silently would discard the ground truth for it.

        The client also requires every page of the rendered PDF to be assigned, which
        only it can check — the server would have to parse the document to learn its
        page count. What the server can enforce is that nothing already labelled goes
        missing, which is the half that loses data.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        self._seed_packet(s3, {"1": ("FieldTicket", [0, 1]), "2": ("Invoice", [2, 3])})

        with pytest.raises(Exception, match="would no longer belong to any section"):
            test_set_index.update_test_set_document_sections(
                {
                    "input": {
                        "testSetId": "ts1",
                        "objectKey": "packet.pdf",
                        "sections": [{"sectionId": "1", "pageIndices": [0, 1, 2]}],
                    }
                }
            )

    def test_a_page_the_baseline_never_mentioned_is_allowed_in(self, labeling_env):
        """A split that dropped a page is exactly what a reviewer is here to fix."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        self._seed_packet(s3, {"1": ("FieldTicket", [0, 1])})

        test_set_index.update_test_set_document_sections(
            {
                "input": {
                    "testSetId": "ts1",
                    "objectKey": "packet.pdf",
                    # Page 2 was never in any section; the reviewer adds it.
                    "sections": [{"sectionId": "1", "pageIndices": [0, 1, 2]}],
                }
            }
        )

        assert self._read_sections(s3)["1"]["split_document"]["page_indices"] == [
            0,
            1,
            2,
        ]

    def test_an_empty_section_is_refused(self, labeling_env):
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        self._seed_packet(s3, {"1": ("FieldTicket", [0, 1])})

        with pytest.raises(Exception, match="has no pages"):
            test_set_index.update_test_set_document_sections(
                {
                    "input": {
                        "testSetId": "ts1",
                        "objectKey": "packet.pdf",
                        "sections": [
                            {"sectionId": "1", "pageIndices": [0, 1]},
                            {"sectionId": "2", "pageIndices": []},
                        ],
                    }
                }
            )

    def test_a_negative_or_non_integer_page_index_is_refused(self, labeling_env):
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        self._seed_packet(s3, {"1": ("FieldTicket", [0, 1])})

        for bad in (-1, "0", 1.5, True):
            with pytest.raises(Exception, match="invalid page index"):
                test_set_index.update_test_set_document_sections(
                    {
                        "input": {
                            "testSetId": "ts1",
                            "objectKey": "packet.pdf",
                            "sections": [
                                {"sectionId": "1", "pageIndices": [0, 1, bad]}
                            ],
                        }
                    }
                )

    def test_a_document_with_no_baseline_is_refused_with_advice(self, labeling_env):
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/packet.pdf", Body=b"x")

        with pytest.raises(Exception, match="Generate draft labels"):
            test_set_index.update_test_set_document_sections(
                {
                    "input": {
                        "testSetId": "ts1",
                        "objectKey": "packet.pdf",
                        "sections": [{"sectionId": "1", "pageIndices": [0]}],
                    }
                }
            )

    def test_a_document_class_is_validated_before_it_reaches_s3_metadata(self):
        """`documentClass` is Annotator-reachable and ends up as S3 user metadata.

        It flows reviewer -> reextractTestSetDocument -> generate_draft_labels ->
        SQS -> S3 object user metadata -> Document.from_s3_event -> a forced class
        and a forced section, and the dispatcher deliberately does not
        deep-validate nested input fields. S3 user metadata must be ASCII, so a
        non-ASCII value surfaced as a botocore failure and a 500 instead of a
        clean rejection.
        """
        v = test_set_index.validate_document_class

        # The real vocabulary, taken from shipped configs.
        # Real names, taken from config_library: all 120 shipped classes match this.
        for good in (
            "Bank Statement",
            "Bank-Statement",
            "Payslip",
            "invoice",
            "W-2",
            "BANK_CHECK",
            "PA-Claims-Evidence",
        ):
            assert v(good) is True, good

        # Absent means "leave the class alone", which is a legitimate call.
        assert v(None) is True
        assert v("") is True

        # Rejected.
        # `\s` would admit these, and `$` matches before a trailing newline.
        assert v("Bank\nStatement") is False
        assert v("Bank Statement\n") is False
        assert v("Bank\tStatement") is False
        assert v("Ünicode Class") is False  # not ASCII: botocore 500, not a 400
        assert v("x" * 101) is False
        # Caught a first draft of the regex that allowed '.' and '/'.
        assert v("../../etc/passwd") is False
        assert v("a/b") is False
        assert v({"not": "a string"}) is False
        assert v(123) is False

    def test_reextract_rejects_a_malformed_document_class(self, labeling_env):
        """The check runs before anything is written, not after."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)

        with pytest.raises(Exception, match="Invalid document class"):
            test_set_index.reextract_test_set_document(
                {
                    "input": {
                        "testSetId": "ts1",
                        "objectKey": "a.pdf",
                        "documentClass": "Ünicode",
                    }
                }
            )

    def test_clear_draft_labels_keeps_human_and_authored_ground_truth(
        self, labeling_env
    ):
        """Clearing drafts must never be a way to lose annotation work.

        Re-labeling with a corrected config is the normal tuning loop, so it must be
        safe to retry. Only labels explicitly tagged draft-machine are cleared —
        deliberately not "everything that isn't reviewed-human", because a baseline
        with no labelSource was supplied as ground truth when the set was created.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=3)
        cases = {
            "draft.pdf": {"labelSource": "draft-machine"},
            "reviewed.pdf": {"labelSource": "reviewed-human"},
            "authored.pdf": {},  # No labelSource: uploaded/generated ground truth.
        }
        for name, body in cases.items():
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/{name}/sections/1/result.json",
                Body=json.dumps({**body, "inference_result": {"f": "v"}}).encode(),
            )
        table.update_item(
            Key={"PK": "testset#ts1", "SK": "metadata"},
            UpdateExpression=(
                "SET labelJobId = :j, labelJobStatus = :s, labelProbedFileCount = :n"
            ),
            # Seeded, or the "marker is gone" assertion below passes against code that
            # never removes it.
            ExpressionAttributeValues={":j": "old-run", ":s": "COMPLETED", ":n": 3},
        )

        result = test_set_index.clear_draft_labels({"testSetId": "ts1"})

        surviving = {
            obj["Key"]
            for obj in s3.list_objects_v2(
                Bucket="test-set-bucket", Prefix="ts1/baseline/"
            ).get("Contents", [])
        }
        assert "ts1/baseline/draft.pdf/sections/1/result.json" not in surviving
        assert "ts1/baseline/reviewed.pdf/sections/1/result.json" in surviving
        assert "ts1/baseline/authored.pdf/sections/1/result.json" in surviving
        # The documents themselves stay — this clears labels, not the set.
        inputs = {
            obj["Key"]
            for obj in s3.list_objects_v2(
                Bucket="test-set-bucket", Prefix="ts1/input/"
            ).get("Contents", [])
        }
        assert len(inputs) == 3
        assert "1" in result["lastAddResult"]

        # The stale job pointer is dropped, or the set keeps reporting a run whose
        # output no longer exists.
        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert "labelJobId" not in meta
        assert "labelJobStatus" not in meta
        # Confirmation is returned, not stored — see the reset test for why.
        assert "lastAddResult" not in meta
        # The probe marker must go, or _reconcile_label_state skips this set forever:
        # it is keyed on fileCount, and clearing drafts removes baselines without
        # changing membership. Observed on a dev stack as a cleared set permanently
        # reporting "Draft (machine)" and a 97.6% estimate with no labels present.
        assert "labelProbedFileCount" not in meta

    def test_clear_draft_labels_returns_a_wholly_drafted_set_to_unlabeled(
        self, labeling_env
    ):
        """Clearing every label must not leave the set claiming to have some.

        The label state is what drives the Labels badge and whether the review-effort
        estimator runs at all, so a set that reports "draft" with nothing under
        baseline/ also gets an estimated accuracy inferred entirely from a cross-set
        prior — a number about no labels.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=2)
        for name in ("a.pdf", "b.pdf"):
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/{name}/sections/1/result.json",
                Body=json.dumps(
                    {"labelSource": "draft-machine", "inference_result": {"f": "v"}}
                ).encode(),
            )
        table.update_item(
            Key={"PK": "testset#ts1", "SK": "metadata"},
            UpdateExpression="SET labelState = :d, labelProbedFileCount = :n",
            ExpressionAttributeValues={":d": "draft", ":n": 2},
        )

        test_set_index.clear_draft_labels({"testSetId": "ts1"})

        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert meta["labelState"] == "unlabeled"

    def test_clear_draft_labels_leaves_state_to_the_reconciler_when_labels_survive(
        self, labeling_env
    ):
        """`kept` counts label objects, not documents, so it cannot decide the state.

        Some documents may have lost their only label while others keep theirs, which
        is "unlabeled" by the coverage rule registration uses — a question only
        _validate_test_set_files can answer. So the state is left alone and the probe
        marker dropped, which is what lets the reconciler answer it.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=2)
        for name, src in (("draft.pdf", "draft-machine"), ("kept.pdf", None)):
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")
            body = {"inference_result": {"f": "v"}}
            if src:
                body["labelSource"] = src
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/{name}/sections/1/result.json",
                Body=json.dumps(body).encode(),
            )
        table.update_item(
            Key={"PK": "testset#ts1", "SK": "metadata"},
            UpdateExpression="SET labelState = :d, labelProbedFileCount = :n",
            ExpressionAttributeValues={":d": "draft", ":n": 2},
        )

        test_set_index.clear_draft_labels({"testSetId": "ts1"})

        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        # Not asserted as "unlabeled": that would be guessing at coverage here.
        assert meta["labelState"] == "draft"
        # But the next list re-derives it, which is the whole point.
        assert "labelProbedFileCount" not in meta

    def test_reset_discards_reviewed_labels_and_review_state(self, labeling_env):
        """The destructive counterpart to clearDraftLabels.

        clearDraftLabels spares human work by design, so an annotated set cannot be
        returned to a clean state through it. Reset must remove the labels AND the
        review state that would otherwise leave the queue reporting the set fully
        reviewed with no labels present.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=2)
        for name, src in (("a.pdf", "reviewed-human"), ("b.pdf", "draft-machine")):
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/{name}/sections/1/result.json",
                Body=json.dumps({"labelSource": src}).encode(),
            )
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#run1",
                "jobId": "run1",
                "status": "COMPLETED",
                "objectKeys": ["a.pdf", "b.pdf"],
            }
        )
        table.put_item(Item={"PK": "testset#ts1", "SK": "curve#_aggregate", "n": 5})
        table.put_item(
            Item={
                "PK": "doc#run1/a.pdf",
                "SK": "none",
                "HITLStatus": "Completed",
                "HITLCompleted": True,
            }
        )

        result = test_set_index.reset_test_set_labels({"testSetId": "ts1"})

        # Every label is gone, reviewed included.
        assert not s3.list_objects_v2(
            Bucket="test-set-bucket", Prefix="ts1/baseline/"
        ).get("Contents")
        # Documents themselves survive — this resets labels, not membership.
        assert (
            len(
                s3.list_objects_v2(Bucket="test-set-bucket", Prefix="ts1/input/")[
                    "Contents"
                ]
            )
            == 2
        )
        # Review state cleared, or the queue still reads the set as reviewed.
        doc = table.get_item(Key={"PK": "doc#run1/a.pdf", "SK": "none"})["Item"]
        assert "HITLStatus" not in doc
        assert "HITLCompleted" not in doc
        # Label job and calibration history are gone.
        remaining = table.query(
            KeyConditionExpression="PK = :pk",
            ExpressionAttributeValues={":pk": "testset#ts1"},
        )["Items"]
        assert [i["SK"] for i in remaining] == ["metadata"]
        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert meta["labelState"] == "unlabeled"
        assert "labelJobId" not in meta
        # Returned to the caller, which shows it as a transient confirmation...
        assert "Reset" in result["lastAddResult"]
        # ...but NOT persisted. Storing a confirmation on the record made it
        # immortal: the test-set list rendered it, dismissing only cleared client
        # state, the next poll re-read it, and nothing ever deleted it. No operation
        # persists one now — completions are announced transiently instead.
        assert "lastAddResult" not in meta

    def test_reset_discards_a_stale_notice_from_an_earlier_add(self, labeling_env):
        """Resetting invalidates whatever the last add reported."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        table.update_item(
            Key={"PK": "testset#ts1", "SK": "metadata"},
            UpdateExpression="SET lastAddResult = :r",
            ExpressionAttributeValues={":r": "Added 40 document(s)"},
        )

        test_set_index.reset_test_set_labels({"testSetId": "ts1"})

        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert "lastAddResult" not in meta

    def test_reset_is_admin_only(self, labeling_env):
        """An Author manages test sets but must not be able to discard the team's
        annotation work."""
        table, _ = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        for group in ("Author", "Annotator", "Viewer"):
            with pytest.raises(Exception, match="Unauthorized"):
                test_set_index.handler(
                    {
                        "info": {"fieldName": "resetTestSetLabels"},
                        "identity": {"claims": {"cognito:groups": [group]}},
                        "arguments": {"testSetId": "ts1"},
                    },
                    None,
                )

    def test_queue_sorts_ground_truth_last_and_unlabeled_first(self, labeling_env):
        """Two kinds of "no confidence" must not sort the same.

        Ground truth was authored, not predicted: there is no self-assessment to be
        low and nothing for a reviewer to correct, so it belongs at the END. A
        document with no label at all belongs at the FRONT. Collapsing both to one
        sentinel points annotators at authored ground truth ahead of the genuinely
        uncertain drafts.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=3)
        for name in ("gt.pdf", "bare.pdf", "draft.pdf"):
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")
        # Authored ground truth: no labelSource, no confidence.
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/gt.pdf/sections/1/result.json",
            Body=json.dumps({"inference_result": {"box_a": "authored"}}).encode(),
        )
        # A drafted document with real (mid) confidence.
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/draft.pdf/sections/1/result.json",
            Body=json.dumps(
                {
                    "labelSource": "draft-machine",
                    "explainability_info": [{"f": {"confidence": 0.5}}],
                    "inference_result": {"f": "v"},
                }
            ).encode(),
        )
        # bare.pdf has no baseline at all.

        _build_queue_summaries(s3)

        result = test_set_index.get_annotation_queue({"testSetId": "ts1"}, None)
        order = [d["objectKey"] for d in result["documents"]]
        assert order == ["bare.pdf", "draft.pdf", "gt.pdf"], order
        assert result["nextObjectKey"] == "bare.pdf"

    def test_queue_orders_by_alert_count_not_lowest_confidence(self, labeling_env):
        """Review work is the number of fields to check, not the worst score.

        many.pdf has three fields below their threshold; one.pdf has a single weaker
        field. Ordering by minConfidence puts one.pdf first even though many.pdf is
        three times the work, so the queue counts alerts and uses confidence only to
        break ties.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=2)
        for name in ("many.pdf", "one.pdf"):
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/many.pdf/sections/1/result.json",
            Body=json.dumps(
                {
                    "labelSource": "draft-machine",
                    "explainability_info": [
                        {
                            "a": {"confidence": 0.5, "confidence_threshold": 0.9},
                            "b": {"confidence": 0.6, "confidence_threshold": 0.9},
                            "c": {"confidence": 0.7, "confidence_threshold": 0.9},
                        }
                    ],
                    "inference_result": {"a": "1", "b": "2", "c": "3"},
                }
            ).encode(),
        )
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/one.pdf/sections/1/result.json",
            Body=json.dumps(
                {
                    "labelSource": "draft-machine",
                    "explainability_info": [
                        {"a": {"confidence": 0.2, "confidence_threshold": 0.9}}
                    ],
                    "inference_result": {"a": "1"},
                }
            ).encode(),
        )

        _build_queue_summaries(s3)

        result = test_set_index.get_annotation_queue({"testSetId": "ts1"}, None)
        by_key = {d["objectKey"]: d for d in result["documents"]}
        assert by_key["many.pdf"]["alertCount"] == 3
        assert by_key["many.pdf"]["fieldCount"] == 3
        assert by_key["one.pdf"]["alertCount"] == 1
        assert [d["objectKey"] for d in result["documents"]] == ["many.pdf", "one.pdf"]

    def test_estimate_excludes_ground_truth_from_reviewable_work(self, labeling_env):
        """Reviewing authored labels is not work the estimate should ask for."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=2)
        self._seed_labelled(s3, ground_truth=["gt.pdf"], drafts=["draft.pdf"])

        result = test_set_index.estimate_review_effort({"testSetId": "ts1"})
        # One of the two documents is authored ground truth, so only one is
        # reviewable — reporting 2 would bill the owner for finished work.
        assert result["totalDocs"] == 1
        assert result["docsToReview"] <= 1
        # The whole set was read, so the figure needs no extrapolation caveat.
        assert (result["inspectedDocs"], result["setDocs"]) == (2, 2)
        assert result["wholeSetInspected"] is True

    @staticmethod
    def _seed_labelled(s3, ground_truth=(), drafts=()):
        """Seed authored ground truth (no labelSource) and machine drafts."""
        for name in (*ground_truth, *drafts):
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")
        for name in ground_truth:
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/{name}/sections/1/result.json",
                Body=json.dumps({"inference_result": {"f": "authored"}}).encode(),
            )
        for name in drafts:
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/{name}/sections/1/result.json",
                Body=json.dumps(
                    {
                        "labelSource": "draft-machine",
                        "explainability_info": [{"f": {"confidence": 0.5}}],
                        "inference_result": {"f": "v"},
                    }
                ).encode(),
            )

    def test_estimate_scales_an_all_ground_truth_sample_to_nothing_to_review(
        self, labeling_env, monkeypatch
    ):
        """Regression (#1479): a sample that is all ground truth leaves no work.

        The sample's confidences are extrapolated across the set, so its ground-truth
        count must be too. Subtracting the raw count planned review for every
        document the sampling cap left uninspected: a 500-document set sampled as
        200 of 200 ground truth estimated 300 to review, off the global prior.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=500)
        self._seed_labelled(s3, ground_truth=[f"gt{i}.pdf" for i in range(6)])
        # The cap is what makes the sample smaller than the set.
        monkeypatch.setattr(test_set_index, "MAX_DOCS_FOR_ESTIMATE", 4)

        result = test_set_index.estimate_review_effort({"testSetId": "ts1"})

        assert result["totalDocs"] == 0
        assert result["docsToReview"] == 0
        assert result["docsToReviewHigh"] == 0
        assert result["auditSampleSize"] == 0
        assert result["burndown"] == []
        # The zero is extrapolated from 4 of 500, and the response says so: a
        # caller must not report the set as fully labelled from it.
        assert (result["inspectedDocs"], result["setDocs"]) == (4, 500)
        assert result["wholeSetInspected"] is False

    def test_estimate_applies_the_samples_reviewable_fraction_to_the_set(
        self, labeling_env, monkeypatch
    ):
        """Half the sample is ground truth, so half the set is reviewable work."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=500)
        self._seed_labelled(
            s3, ground_truth=["gt0.pdf", "gt1.pdf"], drafts=["d0.pdf", "d1.pdf"]
        )
        # A document past the sampling cap, so the sample is not the whole set.
        monkeypatch.setattr(test_set_index, "MAX_DOCS_FOR_ESTIMATE", 4)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/z.pdf", Body=b"x")

        result = test_set_index.estimate_review_effort({"testSetId": "ts1"})

        # 500 * 2/4, where subtracting the sample's two would leave 498.
        assert result["totalDocs"] == 250
        assert result["sampledDocs"] == 2
        assert len(result["burndown"]) == 251  # 0..N inclusive

    def test_estimate_without_a_file_count_uses_the_inspected_sample(
        self, labeling_env
    ):
        """With no fileCount the set's size is the documents inspected, ground
        truth included -- not the reviewable ones, from which ground truth would
        then be subtracted a second time."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1")
        self._seed_labelled(
            s3,
            ground_truth=[f"gt{i}.pdf" for i in range(3)],
            drafts=[f"d{i}.pdf" for i in range(3)],
        )

        result = test_set_index.estimate_review_effort({"testSetId": "ts1"})

        # Six inspected, three reviewable. Sizing the set by the three reviewable
        # ones and then taking the sample's half off them again would report 2.
        assert result["totalDocs"] == 3

    def test_estimate_does_not_call_a_capped_sample_the_whole_set_without_a_size(
        self, labeling_env, monkeypatch
    ):
        """With no fileCount the set is sized by the sample, so setDocs equals
        inspectedDocs; only the listing can say the sample stopped short."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1")
        self._seed_labelled(s3, ground_truth=[f"gt{i}.pdf" for i in range(3)])
        monkeypatch.setattr(test_set_index, "MAX_DOCS_FOR_ESTIMATE", 2)

        result = test_set_index.estimate_review_effort({"testSetId": "ts1"})

        assert result["totalDocs"] == 0
        assert (result["inspectedDocs"], result["setDocs"]) == (2, 2)
        assert result["wholeSetInspected"] is False

    def test_estimate_never_sizes_the_set_below_what_it_read(self, labeling_env):
        """A stale fileCount below the documents actually listed must not scale the
        reviewable work down: the set holds at least what was read."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        self._seed_labelled(s3, ground_truth=["gt0.pdf"], drafts=["d0.pdf", "d1.pdf"])

        result = test_set_index.estimate_review_effort({"testSetId": "ts1"})

        # 3 * 2/3, where scaling the stale 1 would give 1.
        assert result["totalDocs"] == 2
        assert result["setDocs"] == 3
        assert result["wholeSetInspected"] is True

    @pytest.mark.parametrize(
        ("set_size", "inspected", "ground_truth", "expected"),
        [
            (500, 200, 200, 0),  # all ground truth: nothing to review
            (500, 200, 0, 500),  # no ground truth: the whole set
            (500, 200, 100, 250),  # half and half
            (500, 200, 199, 3),  # 2.5 rounds up: one reviewable doc is not zero
            (2, 2, 1, 1),  # whole set inspected: exact count
            (500, 0, 0, 500),  # nothing inspected: no fraction to apply
        ],
    )
    def test_reviewable_docs_scales_the_sampled_fraction(
        self, set_size, inspected, ground_truth, expected
    ):
        assert (
            test_set_index._reviewable_docs(set_size, inspected, ground_truth)
            == expected
        )

    def test_reharvest_prunes_sections_the_new_run_no_longer_produces(
        self, labeling_env
    ):
        """Regression: orphan sections from an earlier run must not mask a fix.

        A document's confidence is the minimum across its sections, so a stale
        low-scoring section hides a corrected run that scored every real field well.
        Orphans also linger in the annotation queue as sections of a document that no
        longer has them.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        # A previous run left 3 draft sections behind.
        for n in (1, 2, 3):
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/a.pdf/sections/{n}/result.json",
                Body=json.dumps(
                    {
                        "labelSource": "draft-machine",
                        "inference_result": {"f": f"old-{n}"},
                        "explainability_info": [{"f": {"confidence": 0.5}}],
                    }
                ).encode(),
            )
        # The new run produces only section 1.
        uri = _seed_pipeline_result(
            s3, "run2/a.pdf/sections/1/result.json", {"f": "new"}
        )
        _seed_completed_run(
            table,
            "run2",
            "ts1",
            ["a.pdf"],
            {"a.pdf": [{"Id": "1", "OutputJSONUri": uri}]},
        )
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#run2",
                "testSetId": "ts1",
                "jobId": "run2",
                "status": "RUNNING",
                "total": 1,
                "labeled": 0,
            }
        )

        test_set_index.get_draft_label_job({"testSetId": "ts1", "jobId": "run2"})

        keys = [
            o["Key"]
            for o in s3.list_objects_v2(
                Bucket="test-set-bucket", Prefix="ts1/baseline/a.pdf/sections/"
            ).get("Contents", [])
        ]
        assert keys == ["ts1/baseline/a.pdf/sections/1/result.json"], keys
        body = json.loads(
            s3.get_object(Bucket="test-set-bucket", Key=keys[0])["Body"].read()
        )
        assert body["inference_result"] == {"f": "new"}

    def test_pruning_never_touches_ground_truth_or_reviewed_labels(self, labeling_env):
        """The destructive path must only ever remove disposable machine drafts."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        # Section 2 is authored ground truth (no labelSource); 3 is human-reviewed.
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/2/result.json",
            Body=json.dumps({"inference_result": {"box_a": "authored"}}).encode(),
        )
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/3/result.json",
            Body=json.dumps(
                {"labelSource": "reviewed-human", "inference_result": {"f": "checked"}}
            ).encode(),
        )
        uri = _seed_pipeline_result(
            s3, "run2/a.pdf/sections/1/result.json", {"f": "new"}
        )
        _seed_completed_run(
            table,
            "run2",
            "ts1",
            ["a.pdf"],
            {"a.pdf": [{"Id": "1", "OutputJSONUri": uri}]},
        )
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#run2",
                "testSetId": "ts1",
                "jobId": "run2",
                "status": "RUNNING",
                "total": 1,
                "labeled": 0,
            }
        )

        test_set_index.get_draft_label_job({"testSetId": "ts1", "jobId": "run2"})

        keys = sorted(
            o["Key"]
            for o in s3.list_objects_v2(
                Bucket="test-set-bucket", Prefix="ts1/baseline/a.pdf/sections/"
            ).get("Contents", [])
        )
        # All three survive: the two protected ones were never eligible.
        assert keys == [
            "ts1/baseline/a.pdf/sections/1/result.json",
            "ts1/baseline/a.pdf/sections/2/result.json",
            "ts1/baseline/a.pdf/sections/3/result.json",
        ], keys

    def test_pruning_does_not_run_when_the_harvest_wrote_nothing(self, labeling_env):
        """A run that harvests nothing must not empty an existing baseline.

        Otherwise a partial pipeline failure would delete the previous run's
        perfectly good drafts and leave the document with no labels at all.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=json.dumps(
                {"labelSource": "draft-machine", "inference_result": {"f": "keep"}}
            ).encode(),
        )
        # Run finished but produced no usable section output.
        _seed_completed_run(table, "run2", "ts1", ["a.pdf"], {"a.pdf": []})
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#run2",
                "testSetId": "ts1",
                "jobId": "run2",
                "status": "RUNNING",
                "total": 1,
                "labeled": 0,
            }
        )

        test_set_index.get_draft_label_job({"testSetId": "ts1", "jobId": "run2"})

        body = json.loads(
            s3.get_object(
                Bucket="test-set-bucket",
                Key="ts1/baseline/a.pdf/sections/1/result.json",
            )["Body"].read()
        )
        assert body["inference_result"] == {"f": "keep"}

    def test_documents_page_surfaces_a_running_job_for_rehydration(self, labeling_env):
        """A page load must be able to resume polling a job it did not start."""
        table, s3 = labeling_env
        _seed_test_set(
            table, "ts1", fileCount=1, labelJobId="run9", labelJobStatus="RUNNING"
        )
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")

        page = test_set_index.get_test_set_documents({"testSetId": "ts1"})
        assert page["activeLabelJobId"] == "run9"

    def test_documents_page_carries_the_sets_own_status(self, labeling_env):
        """The set's page has no other source for its status.

        There is no per-set query, and getTestSets is Admin-or-Author (the page is
        reachable by an Annotator) and repairs stale state as a side effect, so it
        cannot go on a page load. The Publish version control reads this field to
        refuse a set whose contents are still being written, and its client-side
        check permits an absent status — it has to, since the field is unknown until
        this call returns. So dropping the field here silently re-enables publishing
        mid-copy with every UI test still green: this is what stops that.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1, status="COPYING")
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")

        page = test_set_index.get_test_set_documents({"testSetId": "ts1"})
        assert page["status"] == "COPYING"

    def test_documents_page_status_is_present_even_when_the_row_has_none(
        self, labeling_env
    ):
        """A row written before the field existed reports None, not a missing key,
        so a caller can tell "no status recorded" from "this build dropped it"."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")

        page = test_set_index.get_test_set_documents({"testSetId": "ts1"})
        assert "status" in page
        assert page["status"] is None

    def test_the_annotation_queue_carries_the_class_through(self, labeling_env):
        """End to end: the queue is a different resolver from the documents page,
        so the field has to survive that hop too. Pinned because the value is
        only useful where the review work actually happens."""
        table, s3 = labeling_env
        _seed_test_set(
            table, "ts1", fileCount=1, labelJobId="run1", labelJobStatus="COMPLETED"
        )
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=json.dumps(
                {
                    "labelSource": "draft-machine",
                    "document_class": {"type": "Bank-Statement"},
                    "inference_result": {"f": "v"},
                }
            ).encode(),
        )

        _build_queue_summaries(s3)

        queue = test_set_index.get_annotation_queue({"testSetId": "ts1"})

        assert queue["documents"][0]["documentClasses"] == ["Bank-Statement"]

    def test_queue_shows_what_each_document_was_classified_as(self, labeling_env):
        """A reviewer must be able to see the class without opening the document.

        It is the one thing no other column can reveal. Extraction against the
        wrong schema can be *confidently* wrong, so a misclassified document's
        confidence and alert count look entirely normal — which is why it sorts
        low in worst-first order and never gets opened.

        Shown, not scored: nothing here can tell whether the class is WRONG,
        because the draft under review is itself the candidate ground truth and
        classification carries no real confidence. So it is deliberately kept out
        of the ordering and out of the review-effort estimator.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=json.dumps(
                {
                    "labelSource": "draft-machine",
                    "document_class": {"type": "Bank-Statement"},
                    "inference_result": {"f": "v"},
                }
            ).encode(),
        )

        page = test_set_index.get_test_set_documents({"testSetId": "ts1"})

        assert page["documents"][0]["documentClasses"] == ["Bank-Statement"]

    def test_each_section_reports_its_page_grouping(self, labeling_env):
        """The page-regrouping editor needs every section's grouping at once.

        Without this it would have to fetch each section's result.json again — the
        editor otherwise loads only the section being viewed. The resolver is already
        opening these files for label state and class, so this costs no extra reads.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/packet.pdf", Body=b"x")
        for section, cls, indices in (("1", "Invoice", [0, 1]), ("2", "W2", [2])):
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/packet.pdf/sections/{section}/result.json",
                Body=json.dumps(
                    {
                        "labelSource": "draft-machine",
                        "document_class": {"type": cls},
                        "split_document": {"page_indices": indices},
                        "inference_result": {"f": "v"},
                    }
                ).encode(),
            )

        page = test_set_index.get_test_set_documents({"testSetId": "ts1"})
        sections = page["documents"][0]["sections"]

        assert [s["sectionId"] for s in sections] == ["1", "2"]
        assert [s["pageIndices"] for s in sections] == [[0, 1], [2]]

    def test_a_section_with_no_grouping_omits_it_rather_than_claiming_no_pages(
        self, labeling_env
    ):
        """Absent and empty are different claims.

        A non-packet baseline carries no split_document at all. Reporting [] would say
        "this section covers no pages", which would make the regrouping editor show it
        as empty and refuse to save.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=json.dumps(
                {
                    "labelSource": "draft-machine",
                    "document_class": {"type": "Bank-Statement"},
                    "inference_result": {"f": "v"},
                }
            ).encode(),
        )

        page = test_set_index.get_test_set_documents({"testSetId": "ts1"})

        assert "pageIndices" not in page["documents"][0]["sections"][0]

    def test_the_queue_reports_page_groupings_too(self, labeling_env):
        """Both payloads, because the editor is reached from either."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/packet.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/packet.pdf/sections/1/result.json",
            Body=json.dumps(
                {
                    "labelSource": "draft-machine",
                    "document_class": {"type": "Invoice"},
                    "split_document": {"page_indices": [0, 1, 2]},
                    "inference_result": {"f": "v"},
                }
            ).encode(),
        )

        _build_queue_summaries(s3)

        queue = test_set_index.get_annotation_queue({"testSetId": "ts1"})

        assert queue["documents"][0]["sections"][0]["pageIndices"] == [0, 1, 2]

    def test_a_packet_reports_each_distinct_class_once(self, labeling_env):
        """A split document has a class per section. Duplicates collapse so a
        20-page packet of one class does not render twenty identical badges."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        for section, cls in (("1", "Invoice"), ("2", "W2"), ("3", "Invoice")):
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/a.pdf/sections/{section}/result.json",
                Body=json.dumps(
                    {
                        "labelSource": "draft-machine",
                        "document_class": {"type": cls},
                        "inference_result": {"f": "v"},
                    }
                ).encode(),
            )

        page = test_set_index.get_test_set_documents({"testSetId": "ts1"})

        # Distinct, and in the order encountered.
        assert page["documents"][0]["documentClasses"] == ["Invoice", "W2"]

    def test_a_baseline_with_no_class_reports_none_rather_than_a_blank(
        self, labeling_env
    ):
        """An empty list, not [""] — a blank badge would read as a class named ""."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=json.dumps(
                {"labelSource": "draft-machine", "inference_result": {"f": "v"}}
            ).encode(),
        )

        page = test_set_index.get_test_set_documents({"testSetId": "ts1"})

        assert page["documents"][0]["documentClasses"] == []

    def test_documents_page_reports_the_SET_size_not_the_page_size(self, labeling_env):
        """A paginated response must say how big the whole set is.

        Without it a caller can only count what it received and call that the
        total, which is what happened: the UI showed "Documents (50)" for a
        100-document set and offered to "Label 50 document(s)" — then labeled all
        100, because select-all sends no object keys and the server walks the set
        itself. The number shown was wrong in the one direction that matters.

        Read from the stored fileCount, so it stays O(1) as sets grow.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=100)
        for i in range(3):
            s3.put_object(
                Bucket="test-set-bucket", Key=f"ts1/input/doc{i}.pdf", Body=b"x"
            )

        page = test_set_index.get_test_set_documents({"testSetId": "ts1", "limit": 2})

        assert len(page["documents"]) == 2, "page is capped by limit"
        assert page["totalCount"] == 100, "but the total describes the whole set"
        assert page["nextToken"], "and there is more to fetch"

    def test_total_count_is_zero_rather_than_absent_when_unknown(self, labeling_env):
        """A missing fileCount must not surface as null and render as blank."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1")
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")

        page = test_set_index.get_test_set_documents({"testSetId": "ts1"})

        assert page["totalCount"] == 0

    def test_documents_page_omits_the_job_once_it_is_finished(self, labeling_env):
        table, s3 = labeling_env
        _seed_test_set(
            table, "ts1", fileCount=1, labelJobId="run9", labelJobStatus="COMPLETED"
        )
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")

        page = test_set_index.get_test_set_documents({"testSetId": "ts1"})
        assert "activeLabelJobId" not in page

    def test_queue_gives_no_review_key_to_documents_the_run_skipped(self, labeling_env):
        """Regression: no review key for a document with no pipeline copy.

        Draft labeling skips documents that already carry ground truth, so no
        pipeline copy exists for them. Handing out a review key for every document
        whenever the set has *any* labeling run makes claiming such a document fail
        with "Document <runId>/<file> not found".
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=2, labelJobId="run1")
        for name in ("drafted.pdf", "gt.pdf"):
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/gt.pdf/sections/1/result.json",
            Body=json.dumps({"inference_result": {"box_a": "authored"}}).encode(),
        )
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/drafted.pdf/sections/1/result.json",
            Body=json.dumps(
                {
                    "labelSource": "draft-machine",
                    "inference_result": {"f": "v"},
                    "explainability_info": [{"f": {"confidence": 0.5}}],
                }
            ).encode(),
        )
        # Only the drafted document has a pipeline copy from the run.
        table.put_item(
            Item={
                "PK": "doc#run1/drafted.pdf",
                "SK": "none",
                "ObjectStatus": "COMPLETED",
            }
        )

        _build_queue_summaries(s3)

        result = test_set_index.get_annotation_queue({"testSetId": "ts1"}, None)
        by_key = {d["objectKey"]: d for d in result["documents"]}
        assert by_key["drafted.pdf"]["reviewObjectKey"] == "run1/drafted.pdf"
        assert by_key["gt.pdf"]["reviewObjectKey"] is None

    def test_harvest_records_the_config_that_produced_the_labels(self, labeling_env):
        """completeSectionReview keys the confidence curve on this.

        It reads metadata.config_version off the baseline to decide which curve a
        review observation belongs to. If the harvester omits that field, reviews
        land in the version-agnostic _aggregate curve while scoring runs write to the
        per-version one, and the two halves of the calibration signal never combine.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        uri = _seed_pipeline_result(
            s3, "ts1-run/a.pdf/sections/1/result.json", {"vendor": "Acme"}
        )
        _seed_completed_run(
            table,
            "ts1-run",
            "ts1",
            ["a.pdf"],
            {"a.pdf": [{"Id": "1", "OutputJSONUri": uri}]},
        )
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#ts1-run",
                "testSetId": "ts1",
                "jobId": "ts1-run",
                "status": "RUNNING",
                "configVersion": "my-config-v2",
                "total": 1,
                "labeled": 0,
            }
        )

        test_set_index.get_draft_label_job({"testSetId": "ts1", "jobId": "ts1-run"})

        body = json.loads(
            s3.get_object(
                Bucket="test-set-bucket",
                Key="ts1/baseline/a.pdf/sections/1/result.json",
            )["Body"].read()
        )
        assert body["metadata"]["config_version"] == "my-config-v2"

    def test_harvest_preserves_a_config_version_already_in_metadata(self, labeling_env):
        """The pipeline's own value wins — setdefault, not overwrite."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(
            Bucket="output-bucket",
            Key="ts1-run/a.pdf/sections/1/result.json",
            Body=json.dumps(
                {
                    "inference_result": {"vendor": "Acme"},
                    "metadata": {"config_version": "from-pipeline"},
                }
            ).encode(),
        )
        _seed_completed_run(
            table,
            "ts1-run",
            "ts1",
            ["a.pdf"],
            {
                "a.pdf": [
                    {
                        "Id": "1",
                        "OutputJSONUri": "s3://output-bucket/ts1-run/a.pdf/sections/1/result.json",
                    }
                ]
            },
        )
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#ts1-run",
                "testSetId": "ts1",
                "jobId": "ts1-run",
                "status": "RUNNING",
                "configVersion": "from-job",
                "total": 1,
                "labeled": 0,
            }
        )

        test_set_index.get_draft_label_job({"testSetId": "ts1", "jobId": "ts1-run"})

        body = json.loads(
            s3.get_object(
                Bucket="test-set-bucket",
                Key="ts1/baseline/a.pdf/sections/1/result.json",
            )["Body"].read()
        )
        assert body["metadata"]["config_version"] == "from-pipeline"

    def test_queue_harvests_the_running_label_job(self, labeling_env):
        """Regression: the queue must itself advance draft labeling.

        Labels are harvested on read, so whoever polls drives the harvest. If only
        the owner-facing detail page polls — a page an Annotator cannot open — an
        annotator opening the workspace mid-run watches an empty queue that never
        fills, with the job frozen at 0 labeled.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1, labelJobId="ts1-run")
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        uri = _seed_pipeline_result(
            s3,
            "ts1-run/a.pdf/sections/1/result.json",
            {"vendor": "Acme"},
            [{"vendor": {"confidence": 0.42, "confidence_threshold": 0.8}}],
        )
        _seed_completed_run(
            table,
            "ts1-run",
            "ts1",
            ["a.pdf"],
            {"a.pdf": [{"Id": "1", "OutputJSONUri": uri}]},
        )
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#ts1-run",
                "testSetId": "ts1",
                "jobId": "ts1-run",
                "status": "RUNNING",
                "total": 1,
                "labeled": 0,
            }
        )

        # Built before the harvest, so a.pdf's summary says it has no label yet.
        _build_queue_summaries(s3)

        result = test_set_index.get_annotation_queue({"testSetId": "ts1"}, None)

        assert result["labelJobStatus"] == "COMPLETED"
        assert result["labelJobLabeled"] == 1
        assert result["labelJobTotal"] == 1
        # The harvest re-summarizes what it lands, so the same read already ranks
        # the new draft rather than the stale unlabeled summary.
        (doc,) = result["documents"]
        assert doc["labelSource"] == "draft-machine"
        assert doc["minConfidence"] == pytest.approx(0.42)
        body = json.loads(
            s3.get_object(
                Bucket="test-set-bucket",
                Key="ts1/baseline/a.pdf/sections/1/result.json",
            )["Body"].read()
        )
        assert body["labelSource"] == "draft-machine"

    def test_queue_reports_a_still_running_label_job(self, labeling_env):
        """An empty queue must distinguish "still labeling" from "nothing to do".

        Without this the workspace showed "Queue complete — every document has
        been reviewed" while labeling was still producing the documents.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=2, labelJobId="ts1-run")
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        _seed_completed_run(table, "ts1-run", "ts1", ["a.pdf", "pending.pdf"], {})
        table.put_item(
            Item={
                "PK": "doc#ts1-run/pending.pdf",
                "SK": "none",
                "ObjectStatus": "RUNNING",
                "Sections": [],
            }
        )
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#ts1-run",
                "testSetId": "ts1",
                "jobId": "ts1-run",
                "status": "RUNNING",
                "total": 2,
                "labeled": 0,
            }
        )

        _build_queue_summaries(s3)

        result = test_set_index.get_annotation_queue({"testSetId": "ts1"}, None)
        assert result["labelJobStatus"] == "RUNNING"
        assert result["labelJobTotal"] == 2

    def test_queue_survives_a_failing_harvest(self, labeling_env):
        """A harvest failure must not take down the queue.

        Documents already labeled are still reviewable, so degrade to serving
        them rather than failing the whole page.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1, labelJobId="ts1-run")
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#ts1-run",
                "testSetId": "ts1",
                "jobId": "ts1-run",
                "status": "RUNNING",
                "total": 1,
                "labeled": 0,
            }
        )
        _build_queue_summaries(s3)

        with patch.object(
            test_set_index, "_harvest_label_job", side_effect=RuntimeError("boom")
        ):
            result = test_set_index.get_annotation_queue({"testSetId": "ts1"}, None)

        assert result["documents"][0]["objectKey"] == "a.pdf"
        assert result["labelJobStatus"] == "RUNNING"

    def test_queue_reports_no_job_fields_when_none_ran(self, labeling_env):
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")

        _build_queue_summaries(s3)

        result = test_set_index.get_annotation_queue({"testSetId": "ts1"}, None)
        assert result["labelJobStatus"] is None
        assert result["labelJobLabeled"] is None
        assert result["labelJobTotal"] is None

    def test_harvest_stamps_the_test_set_onto_the_pipeline_document(self, labeling_env):
        """Regression: without TestSetId, a reviewer's save silently loses everything.

        write_correction_to_test_set_baseline keys on the doc item's TestSetId to find
        the owning set. Draft labeling does not go through sendTestRunToReview, so if
        it omits TestSetId the write-back, the reviewed-human tag and the
        confidence-curve observation are all skipped while completeSectionReview
        still reports success.
        """
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        uri = _seed_pipeline_result(
            s3, "ts1-run/a.pdf/sections/1/result.json", {"vendor": "Acme"}
        )
        _seed_completed_run(
            table,
            "ts1-run",
            "ts1",
            ["a.pdf"],
            {"a.pdf": [{"Id": "1", "OutputJSONUri": uri}]},
        )
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#ts1-run",
                "testSetId": "ts1",
                "jobId": "ts1-run",
                "status": "RUNNING",
                "total": 1,
                "labeled": 0,
            }
        )
        # Precondition: the pipeline doc has no TestSetId yet.
        doc_before = table.get_item(Key={"PK": "doc#ts1-run/a.pdf", "SK": "none"})[
            "Item"
        ]
        assert "TestSetId" not in doc_before

        test_set_index.get_draft_label_job({"testSetId": "ts1", "jobId": "ts1-run"})

        doc_after = table.get_item(Key={"PK": "doc#ts1-run/a.pdf", "SK": "none"})[
            "Item"
        ]
        assert doc_after["TestSetId"] == "ts1"

    def test_harvest_does_not_overwrite_an_existing_test_set_stamp(self, labeling_env):
        """A doc already routed via sendTestRunToReview keeps its attribution."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        uri = _seed_pipeline_result(
            s3, "ts1-run/a.pdf/sections/1/result.json", {"vendor": "Acme"}
        )
        _seed_completed_run(
            table,
            "ts1-run",
            "ts1",
            ["a.pdf"],
            {"a.pdf": [{"Id": "1", "OutputJSONUri": uri}]},
        )
        table.update_item(
            Key={"PK": "doc#ts1-run/a.pdf", "SK": "none"},
            UpdateExpression="SET TestSetId = :t",
            ExpressionAttributeValues={":t": "original-set"},
        )
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#ts1-run",
                "testSetId": "ts1",
                "jobId": "ts1-run",
                "status": "RUNNING",
                "total": 1,
                "labeled": 0,
            }
        )

        test_set_index.get_draft_label_job({"testSetId": "ts1", "jobId": "ts1-run"})

        doc = table.get_item(Key={"PK": "doc#ts1-run/a.pdf", "SK": "none"})["Item"]
        assert doc["TestSetId"] == "original-set"

    # -- Reconcile existing folders on direct-S3 edits --------------------
    #
    # Manual S3 additions to <prefix>/input/ or <prefix>/baseline/ don't fire
    # any event notification, so the ``getTestSets`` lazy scan is the only place
    # fileCount / status can be refreshed. Before this reconcile path existed,
    # the ``if prefix in existing_test_sets: continue`` short-circuit left rows
    # stale forever.

    def test_validator_returns_signature_of_current_state(self):
        """The signature must move whenever input or baseline listings change.

        The reconcile fast-path relies on this: identical signature means no
        DDB write. If the validator ever returns a constant signature, every
        reconcile would over-write (or never over-write) the row.
        """
        from datetime import datetime, timezone

        s3 = Mock()
        s3.get_paginator.return_value.paginate.side_effect = lambda **kw: (
            [
                {
                    "Contents": [
                        {
                            "Key": "ts1/input/a.pdf",
                            "LastModified": datetime(2026, 1, 1, tzinfo=timezone.utc),
                        }
                    ]
                }
            ]
            if "input" in kw["Prefix"]
            else [
                {
                    "Contents": [
                        {
                            "Key": "ts1/baseline/a.pdf/sections/1/result.json",
                            "LastModified": datetime(2026, 1, 2, tzinfo=timezone.utc),
                        }
                    ]
                }
            ]
        )
        result = test_set_index._validate_test_set_files(s3, "bucket", "ts1")
        assert result["signature"] == "1:1:2026-01-02T00:00:00+00:00"

    def test_reconcile_noop_when_signature_matches(self):
        """Fast path: no DDB write when the folder is unchanged.

        The signature is the combined base + source-marker form the reconcile
        actually writes (``…|src=uploaded``), so a matching prior signature
        short-circuits.
        """
        s3 = Mock()
        existing = {
            "PK": "testset#ts1",
            "SK": "metadata",
            "status": "COMPLETED",
            "fileCount": 3,
            "labelState": "labeled",
            "source": "uploaded",
            "contentSignature": "3:3:2026-01-02T00:00:00+00:00|src=uploaded",
        }
        with (
            patch.object(
                test_set_index,
                "_validate_test_set_files",
                return_value={
                    "valid": True,
                    "input_count": 3,
                    "labeled": True,
                    "signature": "3:3:2026-01-02T00:00:00+00:00",
                },
            ),
            patch.object(
                test_set_index, "_get_test_set_source", return_value="uploaded"
            ),
        ):
            result = test_set_index._reconcile_test_set_tracking_entry(
                s3, "bucket", "ts1", existing
            )

        assert result is None

    def test_reconcile_softens_partial_pairing_on_labeled_row(self, labeling_env):
        """A labeled row with partial pairing MUST NOT be flagged as FAILED.

        The draft-labeling harvester writes baselines one document per poll,
        and ``clear_draft_labels`` deliberately keeps human labels while
        dropping drafts — both leave partial pairing as a legitimate
        transient/steady state. Applying the new-folder hard-fail rule to
        an already-labeled row would break every draft-labeling run and
        misreport ``clear_draft_labels``'s post-state as broken.

        Reconcile refreshes ``fileCount`` (so the count-drift bug this MR
        was written to fix is still repaired) and updates the signature,
        but leaves ``status`` / ``labelState`` / ``error`` alone.
        """
        table, s3 = labeling_env

        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/b.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=b"{}",
        )
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/b.pdf/sections/1/result.json",
            Body=b"{}",
        )
        _seed_test_set(
            table,
            "ts1",
            name="ts1",
            status="COMPLETED",
            fileCount=2,
            labelState="labeled",
            source="uploaded",
            createdAt="2026-01-01T00:00:00Z",
            InitialEventTime="2026-01-01T00:00:00Z",
            ItemType="testset",
            contentSignature="stale",
        )

        # User drops a third input with no matching baseline — the exact
        # partial-pairing shape that was previously flagged as FAILED.
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/c.pdf", Body=b"x")

        existing_row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})[
            "Item"
        ]
        result = test_set_index._reconcile_test_set_tracking_entry(
            s3, "test-set-bucket", "ts1", existing_row
        )

        assert result is not None
        # fileCount tracks the S3 truth (the whole point of the MR).
        assert result["fileCount"] == 3
        # status / labelState / error preserved — this is the labeling
        # lifecycle protection.
        assert result["status"] == "COMPLETED"
        assert result["labelState"] == "labeled"
        assert result.get("error") is None

        row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert row["fileCount"] == 3
        assert row["status"] == "COMPLETED"
        assert row["labelState"] == "labeled"
        assert "error" not in row
        assert row["createdAt"] == "2026-01-01T00:00:00Z"
        assert "updatedAt" in row

    def test_reconcile_never_hard_fails_partial_pairing_on_registered_row(
        self, labeling_env
    ):
        """Round-4 finding: partial pairing on an already-registered row is
        NEVER the "botched upload" signal.

        The reviewer's probe: a labelled set has an input added via direct
        S3, ``_reconcile_label_state`` (which runs earlier in the same
        ``get_test_sets`` call) demotes labelState to 'unlabeled' in place,
        and my previous softening — which keyed on
        ``labelState in ('draft','labeled')`` — was defeated because the
        in-memory row it inspected had already been demoted. Result was a
        red FAILED banner on a set that is simply mid-labelling.

        Fixed by keying the softening on the validator's error class
        (``Missing baseline files for:...`` / ``Extra baseline files:...``),
        which looks at S3 rather than at the (demote-able) labelState. This
        test exercises the specific labelState=='unlabeled' shape that used
        to hard-fail: no matter how the demotion happened, reconcile no
        longer flips status to FAILED for partial pairing on a row that
        exists.
        """
        table, s3 = labeling_env

        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        _seed_test_set(
            table,
            "ts1",
            name="ts1",
            status="COMPLETED",
            fileCount=1,
            labelState="unlabeled",  # e.g. after demotion by _reconcile_label_state
            source="uploaded",
            createdAt="2026-01-01T00:00:00Z",
            InitialEventTime="2026-01-01T00:00:00Z",
            ItemType="testset",
            contentSignature="stale",
        )

        # Add another input; add a baseline for it but NOT for a.pdf.
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/b.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/b.pdf/sections/1/result.json",
            Body=b"{}",
        )

        existing_row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})[
            "Item"
        ]
        result = test_set_index._reconcile_test_set_tracking_entry(
            s3, "test-set-bucket", "ts1", existing_row
        )
        # No FAILED, no error write — status and error stay put; only the
        # observable delta (fileCount) is refreshed.
        assert result is not None
        assert result["status"] == "COMPLETED"
        assert result.get("error") is None
        assert result["fileCount"] == 2
        row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert row["status"] == "COMPLETED"
        assert row["fileCount"] == 2
        assert "error" not in row

    def test_reconcile_treats_an_emptied_set_as_healthy(self, labeling_env):
        """A set with no documents is a legitimate state, not a broken one.

        A set can be created empty, and removing its last document leaves it
        empty, so ``No input files found`` reconciles to COMPLETED with a zero
        count and no labels — clearing a FAILED verdict an earlier reconcile
        may have written.
        """
        table, s3 = labeling_env

        s3.put_object(Bucket="test-set-bucket", Key="ts1/.keep", Body=b"")
        _seed_test_set(
            table,
            "ts1",
            name="ts1",
            status="FAILED",
            error="No input files found",
            fileCount=1,
            labelState="labeled",
            source="uploaded",
            createdAt="2026-01-01T00:00:00Z",
            InitialEventTime="2026-01-01T00:00:00Z",
            ItemType="testset",
            contentSignature="stale",
        )

        existing_row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})[
            "Item"
        ]
        result = test_set_index._reconcile_test_set_tracking_entry(
            s3, "test-set-bucket", "ts1", existing_row
        )
        assert result is not None
        assert result["status"] == "COMPLETED"
        assert result["fileCount"] == 0
        assert result["labelState"] == "unlabeled"
        assert not result.get("error")
        row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert row["status"] == "COMPLETED"
        assert "error" not in row

    def test_reconcile_keeps_a_refused_upload_failed(self, labeling_env):
        """A zip the extractor refused must stay FAILED, with its reason.

        The refused upload leaves the prefix with only the archive: no input/,
        no baseline/, and no ``.keep`` marker (only create-empty and Remove write
        that). Without this guard the emptied-set rule rewrote the row to
        COMPLETED with zero files one refresh later and dropped the error, so the
        table's "FAILED — why?" was readable only until the next poll.
        """
        table, s3 = labeling_env

        s3.put_object(Bucket="test-set-bucket", Key="ts1/upload.zip", Body=b"PK")
        _seed_test_set(
            table,
            "ts1",
            name="ts1",
            status="FAILED",
            error="Missing baseline files for: doc_0002.pdf",
            fileCount=0,
            labelState="unlabeled",
            source="uploaded",
            createdAt="2026-01-01T00:00:00Z",
            InitialEventTime="2026-01-01T00:00:00Z",
            ItemType="testset",
        )

        existing_row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})[
            "Item"
        ]
        test_set_index._reconcile_test_set_tracking_entry(
            s3, "test-set-bucket", "ts1", existing_row
        )
        row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert row["status"] == "FAILED"
        assert row["error"] == "Missing baseline files for: doc_0002.pdf"
        assert row["fileCount"] == 0

    def test_reconcile_clears_error_when_baseline_added_back(self, labeling_env):
        """A row FAILED yesterday must recover when the missing baseline arrives."""
        table, s3 = labeling_env

        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=b"{}",
        )
        _seed_test_set(
            table,
            "ts1",
            name="ts1",
            status="FAILED",
            fileCount=1,
            labelState="unlabeled",
            source="uploaded",
            createdAt="2026-01-01T00:00:00Z",
            InitialEventTime="2026-01-01T00:00:00Z",
            ItemType="testset",
            error="Missing baseline files for: a.pdf",
            contentSignature="stale",
        )

        existing_row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})[
            "Item"
        ]
        result = test_set_index._reconcile_test_set_tracking_entry(
            s3, "test-set-bucket", "ts1", existing_row
        )

        assert result is not None
        assert result["status"] == "COMPLETED"
        # The reconcile helper strips the error from the in-memory dict when
        # DDB REMOVEs it, so the resolver's returned entry is clean.
        assert "error" not in result

        row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert row["status"] == "COMPLETED"
        assert "error" not in row

    def test_reconcile_skips_row_in_non_terminal_status(self):
        """UPDATING/PROCESSING rows must not be reconciled — a copier is mid-write."""
        s3 = Mock()
        with (
            patch.object(test_set_index, "_validate_test_set_files") as validate,
            patch.object(test_set_index.db_client, "update_item") as upd,
        ):
            result = test_set_index._reconcile_test_set_tracking_entry(
                s3,
                "bucket",
                "ts1",
                {"PK": "testset#ts1", "SK": "metadata", "status": "UPDATING"},
            )
        assert result is None
        validate.assert_not_called()
        upd.assert_not_called()

    def test_reconcile_first_run_backfills_signature(self, labeling_env):
        """First reconcile after upgrade writes a signature onto a row that lacks one.

        Rows written before the reconcile logic existed have no
        ``contentSignature`` attribute; without a one-time write to backfill
        it, the fast path would never engage for those rows and every poll
        would incur the full validate + DDB write.
        """
        table, s3 = labeling_env

        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=b"{}",
        )
        _seed_test_set(
            table,
            "ts1",
            name="ts1",
            status="COMPLETED",
            fileCount=1,
            labelState="labeled",
            source="uploaded",
            createdAt="2026-01-01T00:00:00Z",
            InitialEventTime="2026-01-01T00:00:00Z",
            ItemType="testset",
            # No contentSignature yet — row predates the reconcile logic.
        )

        existing_row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})[
            "Item"
        ]
        result = test_set_index._reconcile_test_set_tracking_entry(
            s3, "test-set-bucket", "ts1", existing_row
        )

        assert result is not None
        assert "contentSignature" in result
        row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert row.get("contentSignature")

    def test_reconcile_updates_file_count_when_files_added(self, labeling_env):
        """Happy path: user adds a matched pair, count and signature move."""
        table, s3 = labeling_env

        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=b"{}",
        )
        _seed_test_set(
            table,
            "ts1",
            name="ts1",
            status="COMPLETED",
            fileCount=1,
            labelState="labeled",
            source="uploaded",
            createdAt="2026-01-01T00:00:00Z",
            InitialEventTime="2026-01-01T00:00:00Z",
            ItemType="testset",
            contentSignature="stale",
        )

        # Add a matched pair.
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/b.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/b.pdf/sections/1/result.json",
            Body=b"{}",
        )

        existing_row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})[
            "Item"
        ]
        result = test_set_index._reconcile_test_set_tracking_entry(
            s3, "test-set-bucket", "ts1", existing_row
        )

        assert result is not None
        assert result["fileCount"] == 2
        assert result["status"] == "COMPLETED"
        row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert row["fileCount"] == 2
        assert row["contentSignature"] != "stale"

    # -- Adversarial edge cases from the code-review pass -----------------

    def test_reconcile_skips_row_when_validator_transiently_fails(self):
        """A transient S3 exception in the validator must NOT clobber a valid row.

        Without this guard, a throttled ``list_objects_v2`` returns
        ``input_count=0, valid=False, labeled=False`` — reconcile would write
        those over the row and destroy its fileCount/status/labelState. The
        validator flags the failure with ``validation_failed=True`` for exactly
        this case; reconcile bails.
        """
        s3 = Mock()
        with patch.object(
            test_set_index,
            "_validate_test_set_files",
            return_value={
                "valid": False,
                "validation_failed": True,
                "error": "Validation error: Throttled",
                "input_count": 0,
                "labeled": False,
                "signature": "",
            },
        ):
            existing = {
                "PK": "testset#ts1",
                "SK": "metadata",
                "status": "COMPLETED",
                "fileCount": 5,
                "labelState": "labeled",
                "source": "uploaded",
                "contentSignature": "5:5:2026-01-01T00:00:00+00:00|src=uploaded",
            }
            result = test_set_index._reconcile_test_set_tracking_entry(
                s3, "bucket", "ts1", existing
            )
        assert result is None

    def test_reconcile_skips_row_when_source_marker_check_fails(self):
        """A transient HeadObject on '.source' bails the entire reconcile.

        The signature folds in the marker's presence; if we can't determine
        it, writing ``|src=None`` would poison the stored signature and
        trigger a full-scan retry every subsequent poll until a healthy
        HeadObject happens to land. Bail without a write instead.
        """
        s3 = Mock()
        with (
            patch.object(
                test_set_index,
                "_validate_test_set_files",
                return_value={
                    "valid": True,
                    "input_count": 5,
                    "labeled": True,
                    "signature": "5:5:2026-01-01T00:00:00+00:00",
                },
            ),
            patch.object(test_set_index, "_get_test_set_source", return_value=None),
            patch("boto3.resource") as boto3_resource,
            patch.dict(os.environ, {"TRACKING_TABLE": "test-table"}),
        ):
            update_mock = boto3_resource.return_value.Table.return_value.update_item
            existing = {
                "PK": "testset#ts1",
                "SK": "metadata",
                "status": "COMPLETED",
                "fileCount": 5,
                "labelState": "labeled",
                "source": "synthetic",
                "contentSignature": "stale",
            }
            result = test_set_index._reconcile_test_set_tracking_entry(
                s3, "bucket", "ts1", existing
            )
        assert result is None
        # No DDB write on the None-marker path.
        assert update_mock.call_count == 0

    def test_reconcile_skips_row_with_running_label_job(self):
        """Draft-labeling harvest is mid-write ⇒ don't touch the row.

        The harvester writes baselines one document per poll, so between
        polls the folder is legitimately partially paired even though the
        row's ``status`` remains ``COMPLETED``. Reconciling in that window
        would flag every in-progress job as FAILED.
        """
        s3 = Mock()
        with (
            patch.object(test_set_index, "_validate_test_set_files") as validate,
            patch.object(test_set_index, "_get_test_set_source") as source_mock,
        ):
            existing = {
                "PK": "testset#ts1",
                "SK": "metadata",
                "status": "COMPLETED",
                "labelJobStatus": "RUNNING",
            }
            result = test_set_index._reconcile_test_set_tracking_entry(
                s3, "bucket", "ts1", existing
            )
        assert result is None
        # Gate short-circuits BEFORE any S3 work — no listings, no HeadObjects.
        validate.assert_not_called()
        source_mock.assert_not_called()

    def test_reconcile_skips_row_within_ttl(self):
        """Warm-container memo avoids re-doing the S3 listing on every 3s UI poll.

        The memo says "we scanned this prefix within the TTL and DDB still
        shows the signature we cached." If both hold, skip the whole
        listing/HeadObject burst.
        """
        s3 = Mock()
        signature = "1:1:2026-01-01T00:00:00+00:00|src=uploaded"
        # Seed the warm-container memo as if a prior reconcile had just written.
        test_set_index._RECONCILE_MEMO["ts1"] = (signature, time.monotonic())
        try:
            with (
                patch.object(test_set_index, "_validate_test_set_files") as validate,
                patch.object(test_set_index, "_get_test_set_source") as source_mock,
            ):
                existing = {
                    "PK": "testset#ts1",
                    "SK": "metadata",
                    "status": "COMPLETED",
                    "contentSignature": signature,
                }
                result = test_set_index._reconcile_test_set_tracking_entry(
                    s3, "bucket", "ts1", existing
                )
            assert result is None
            # Same guardrail as the RUNNING gate — no S3 work behind the TTL.
            validate.assert_not_called()
            source_mock.assert_not_called()
        finally:
            test_set_index._RECONCILE_MEMO.pop("ts1", None)

    def test_reconcile_ttl_bypassed_when_ddb_signature_diverges(self):
        """Memo does NOT skip when another writer has changed the DDB row.

        Guards against a stale memo hiding a real update: if the row's
        contentSignature drifted from what we cached, our stability
        assumption is dead and we must re-check.
        """
        s3 = Mock()
        cached_sig = "1:1:2026-01-01T00:00:00+00:00|src=uploaded"
        row_sig = "2:2:2026-01-02T00:00:00+00:00|src=uploaded"  # someone else moved it
        test_set_index._RECONCILE_MEMO["ts1"] = (cached_sig, time.monotonic())
        try:
            with (
                patch.object(
                    test_set_index,
                    "_validate_test_set_files",
                    return_value={
                        "valid": True,
                        "input_count": 2,
                        "labeled": True,
                        "signature": "2:2:2026-01-02T00:00:00+00:00",
                    },
                ),
                patch.object(
                    test_set_index, "_get_test_set_source", return_value="uploaded"
                ),
            ):
                existing = {
                    "PK": "testset#ts1",
                    "SK": "metadata",
                    "status": "COMPLETED",
                    "fileCount": 2,
                    "labelState": "labeled",
                    "source": "uploaded",
                    "contentSignature": row_sig,
                }
                result = test_set_index._reconcile_test_set_tracking_entry(
                    s3, "bucket", "ts1", existing
                )
            # Signature matches our fresh computation (base + src=uploaded ==
            # row_sig), so the fast path returns None *and* refreshes the memo
            # to the current value.
            assert result is None
            assert test_set_index._RECONCILE_MEMO["ts1"][0] == row_sig
        finally:
            test_set_index._RECONCILE_MEMO.pop("ts1", None)

    def test_reconcile_preserves_stack_managed_source(self):
        """A row whose ``source`` names an external dataset (HuggingFace, ConfBench)
        must survive the reconcile intact.

        ``_get_test_set_source`` reports 'uploaded' when the ``.source`` marker
        is absent, but that marker is not the source-of-truth for HF-backed
        benchmark deployers — those write strings like
        ``huggingface:amazon-agi/fake-w2`` directly to the DDB row. Reconcile
        adopting the marker's answer would silently rebrand every such
        dataset as 'uploaded' on its first pass, blank the Source column in
        the UI, and destroy the provenance until the deployer re-runs on a
        stack update.
        """
        s3 = Mock()
        with (
            patch.object(
                test_set_index,
                "_validate_test_set_files",
                return_value={
                    "valid": True,
                    "input_count": 2000,
                    "labeled": True,
                    "signature": "2000:2000:2026-01-01T00:00:00+00:00",
                },
            ),
            patch.object(
                test_set_index, "_get_test_set_source", return_value="uploaded"
            ),
            patch("boto3.resource") as boto3_resource,
            patch.dict(os.environ, {"TRACKING_TABLE": "test-table"}),
        ):
            # Reset the tracking-table singleton so it picks up our patch.
            test_set_index._tracking_table = None
            update_mock = boto3_resource.return_value.Table.return_value.update_item
            existing = {
                "PK": "testset#fake-w2",
                "SK": "metadata",
                "status": "COMPLETED",
                "fileCount": 2000,
                "labelState": None,
                "source": "huggingface:amazon-agi/fake-w2",
                "contentSignature": "stale",
            }
            result = test_set_index._reconcile_test_set_tracking_entry(
                s3, "bucket", "fake-w2", existing
            )
        # A write happened (signature moved) but ``source`` is NOT among the
        # SET fields.
        assert update_mock.call_count == 1
        set_fields = _extract_set_fields(update_mock.call_args)
        assert "source" not in set_fields, (
            f"reconcile clobbered stack-managed source: SET fields {set_fields!r}"
        )
        # The merged in-memory result also preserves the original source.
        assert result is not None
        assert result["source"] == "huggingface:amazon-agi/fake-w2"

    def test_reconcile_softens_partial_pairing_on_stack_managed_row(self):
        """A stack-managed dataset (source not in {null, uploaded, synthetic})
        with partial baseline coverage is NOT flagged as FAILED.

        HuggingFace deployers and the ConfBench ingest can leave some
        documents without baselines when per-document processing fails; the
        finalizer still records the set as COMPLETED. Reconcile must not
        override that with a red FAILED banner on the row.
        """
        s3 = Mock()
        with (
            patch.object(
                test_set_index,
                "_validate_test_set_files",
                return_value={
                    "valid": False,
                    "input_count": 100,
                    "labeled": False,
                    "error": "Missing baseline files for: doc42.pdf, doc57.pdf",
                    "signature": "100:98:2026-01-01T00:00:00+00:00",
                },
            ),
            patch.object(
                test_set_index, "_get_test_set_source", return_value="uploaded"
            ),
            patch("boto3.resource") as boto3_resource,
            patch.dict(os.environ, {"TRACKING_TABLE": "test-table"}),
        ):
            test_set_index._tracking_table = None
            update_mock = boto3_resource.return_value.Table.return_value.update_item
            existing = {
                "PK": "testset#fcc",
                "SK": "metadata",
                "status": "COMPLETED",
                "fileCount": 100,
                "labelState": None,  # HF deployers don't set labelState
                "source": "huggingface:amazon-agi/RealKIE-FCC-Verified",
                "contentSignature": "stale",
            }
            result = test_set_index._reconcile_test_set_tracking_entry(
                s3, "bucket", "fcc", existing
            )
        assert result is not None
        # Status stays COMPLETED — partial pairing is expected on
        # stack-managed rows.
        assert result["status"] == "COMPLETED"
        # No error written, no status transition, no source clobber.
        set_fields = _extract_set_fields(update_mock.call_args)
        assert "error" not in set_fields, set_fields
        assert "status" not in set_fields, set_fields
        assert "source" not in set_fields, set_fields
        # Source preserved (regression check crossed with #1).
        assert result["source"] == "huggingface:amazon-agi/RealKIE-FCC-Verified"

    def test_reconcile_softens_extra_baseline_on_labeled_row(self):
        """Deleting an input from a labelled set leaves an orphan baseline.

        The validator reports that as ``Extra baseline files:...``. Same
        rationale as the ``Missing baseline files for:...`` case — a row
        inside the labeling lifecycle should not be flagged FAILED for it.
        """
        s3 = Mock()
        with (
            patch.object(
                test_set_index,
                "_validate_test_set_files",
                return_value={
                    "valid": False,
                    "input_count": 2,
                    "labeled": False,
                    "error": "Extra baseline files: c.pdf",
                    "signature": "2:3:2026-01-01T00:00:00+00:00",
                },
            ),
            patch.object(
                test_set_index, "_get_test_set_source", return_value="uploaded"
            ),
            patch("boto3.resource") as boto3_resource,
            patch.dict(os.environ, {"TRACKING_TABLE": "test-table"}),
        ):
            test_set_index._tracking_table = None
            update_mock = boto3_resource.return_value.Table.return_value.update_item
            existing = {
                "PK": "testset#ts1",
                "SK": "metadata",
                "status": "COMPLETED",
                "fileCount": 3,
                "labelState": "labeled",
                "source": "uploaded",
                "contentSignature": "stale",
            }
            result = test_set_index._reconcile_test_set_tracking_entry(
                s3, "bucket", "ts1", existing
            )
        assert result is not None
        assert result["status"] == "COMPLETED"
        assert result["labelState"] == "labeled"
        # The row's status/error must NOT appear in the SET portion of the
        # UpdateExpression. (The ``#st`` alias appears in
        # ExpressionAttributeNames for the ConditionExpression's
        # ``#st IN (:completed, :failed)`` — that's not a SET.)
        set_fields = _extract_set_fields(update_mock.call_args)
        assert "status" not in set_fields, set_fields
        assert "error" not in set_fields, set_fields

    def test_reconcile_preserves_draft_label_state(self, labeling_env):
        """A row with labelState='draft' must not be promoted to 'labeled'.

        The validator only sees folder shape (input↔baseline pairing), so a
        set of machine-generated draft labels looks identical to a fully
        reviewed one. Reconcile writing 'labeled' would silently promote
        unreviewed drafts into "verified" ground truth — exactly what the
        draft-labeling workflow exists to prevent.
        """
        table, s3 = labeling_env

        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=b"{}",
        )
        _seed_test_set(
            table,
            "ts1",
            name="ts1",
            status="COMPLETED",
            fileCount=1,
            labelState="draft",  # machine drafts awaiting review
            source="uploaded",
            createdAt="2026-01-01T00:00:00Z",
            InitialEventTime="2026-01-01T00:00:00Z",
            ItemType="testset",
            contentSignature="stale",
        )

        existing_row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})[
            "Item"
        ]
        result = test_set_index._reconcile_test_set_tracking_entry(
            s3, "test-set-bucket", "ts1", existing_row
        )
        # Reconcile may have refreshed contentSignature, but MUST NOT touch
        # labelState — the row still says 'draft', and the merged in-memory
        # view returned to the resolver still says 'draft'.
        row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert row["labelState"] == "draft"
        if result is not None:
            assert result["labelState"] == "draft"

    def test_reconcile_bails_on_condition_check_failure(self):
        """The ConditionExpression closes the race with a concurrent copier write.

        If TestSetFileCopier flips the row to UPDATING between our read and
        our conditional write, DynamoDB returns
        ConditionalCheckFailedException and we must return None (don't retry,
        don't log an error — the copier will finish and its terminal write
        arms the next poll's reconcile).
        """
        from botocore.exceptions import ClientError

        s3 = Mock()
        with (
            patch.object(
                test_set_index,
                "_validate_test_set_files",
                return_value={
                    "valid": True,
                    "input_count": 2,
                    "labeled": True,
                    "signature": "2:2:2026-02-01T00:00:00+00:00",
                },
            ),
            patch.object(
                test_set_index, "_get_test_set_source", return_value="uploaded"
            ),
            patch("boto3.resource") as boto3_resource,
            patch.dict(os.environ, {"TRACKING_TABLE": "test-table"}),
        ):
            update_mock = boto3_resource.return_value.Table.return_value.update_item
            update_mock.side_effect = ClientError(
                {
                    "Error": {
                        "Code": "ConditionalCheckFailedException",
                        "Message": "row not in COMPLETED/FAILED",
                    }
                },
                "UpdateItem",
            )
            existing = {
                "PK": "testset#ts1",
                "SK": "metadata",
                "status": "COMPLETED",
                "fileCount": 1,
                "labelState": "labeled",
                "source": "uploaded",
                "contentSignature": "stale",
            }
            result = test_set_index._reconcile_test_set_tracking_entry(
                s3, "bucket", "ts1", existing
            )
        assert result is None
        # We DID attempt the write with the condition — the guard is the DDB
        # condition, not the in-process pre-check. Condition has two clauses:
        # (a) status must be COMPLETED/FAILED (catches copier/extractor race)
        # (b) contentSignature must match (catches concurrent-reconcile race)
        condition = update_mock.call_args.kwargs["ConditionExpression"]
        assert "#st IN (:completed, :failed)" in condition
        assert "attribute_not_exists(#sig) OR #sig = :old_sig" in condition

    def test_reconcile_signature_folds_in_source_marker(self):
        """Signature must invalidate when '.source' appears after registration.

        The synthetic generator drops '<prefix>/.source' asynchronously after
        the row is already registered as source='uploaded'. Because a single
        HeadObject drives both the signature's ``src=`` field and the
        computed ``source``, a marker landing between polls flips both
        atomically: signature moves ⇒ full reconcile runs ⇒ source rewritten
        to 'synthetic'.
        """
        s3 = Mock()
        # Reconcile calls _get_test_set_source once per pass. First pass: no
        # marker (uploaded). Second pass: marker written (synthetic).
        source_calls = {"n": 0}

        def _source_side_effect(*args, **kwargs):
            source_calls["n"] += 1
            return "synthetic" if source_calls["n"] > 1 else "uploaded"

        with (
            patch.object(
                test_set_index,
                "_validate_test_set_files",
                return_value={
                    "valid": True,
                    "input_count": 1,
                    "labeled": True,
                    "signature": "1:1:2026-01-01T00:00:00+00:00",
                },
            ),
            patch.object(
                test_set_index,
                "_get_test_set_source",
                side_effect=_source_side_effect,
            ),
            patch("boto3.resource") as boto3_resource,
            patch.dict(os.environ, {"TRACKING_TABLE": "test-table"}),
        ):
            update_mock = boto3_resource.return_value.Table.return_value.update_item
            existing = {
                "PK": "testset#ts1",
                "SK": "metadata",
                "status": "COMPLETED",
                "fileCount": 1,
                "labelState": "labeled",
                "source": "uploaded",
                # Signature currently reflects "no marker".
                "contentSignature": "1:1:2026-01-01T00:00:00+00:00|src=uploaded",
            }
            # First reconcile: signature still matches (no marker) ⇒ no-op.
            r1 = test_set_index._reconcile_test_set_tracking_entry(
                s3, "bucket", "ts1", existing
            )
            assert r1 is None
            assert update_mock.call_count == 0

            # Clear the warm-container memo to simulate the TTL window
            # expiring — otherwise the second call short-circuits behind
            # the memo and never re-checks the marker.
            test_set_index._RECONCILE_MEMO.clear()

            # Second reconcile after generator wrote '.source': the source
            # helper reports synthetic, signature moves, source is written.
            r2 = test_set_index._reconcile_test_set_tracking_entry(
                s3, "bucket", "ts1", existing
            )
            assert r2 is not None
            assert r2["source"] == "synthetic"
            assert update_mock.call_count == 1

    def test_create_path_signature_matches_reconcile_format(self):
        """New-folder discovery must store the same signature format reconcile
        compares against, otherwise the very next poll wastes a full validate
        + DDB write to normalise it.
        """
        base = "3:3:2026-01-01T00:00:00+00:00"
        # Both callers must produce the same string given the same inputs.
        assert (
            test_set_index._compute_content_signature(base, "uploaded")
            == f"{base}|src=uploaded"
        )
        assert (
            test_set_index._compute_content_signature(base, "synthetic")
            == f"{base}|src=synthetic"
        )

    def test_get_test_sets_does_not_flip_labelled_set_to_failed_after_demote(
        self, labeling_env
    ):
        """Round-4 blocking regression, at the full ``get_test_sets`` level.

        The reviewer's headline flow: a labelled set at (2 inputs, 2 baselines)
        picks up a third direct-S3 input. Under the shipped code:

        * poll 1 sees COMPLETED/labeled/2, softens the partial pairing,
          leaves labelState=labeled and status=COMPLETED — good.
        * poll 2 (TTL window past) runs `_reconcile_label_state` first,
          which sees partial pairing and DEMOTES labelState in place to
          'unlabeled' on the row it hands to the reconcile.
        * `_reconcile_test_set_tracking_entry` then keys its softening on
          labelState=='labeled'/'draft', doesn't see either, and hard-fails
          the row: status=FAILED, error="Missing baseline files for: c.pdf".

        The UI renders a red FAILED badge on a set that is simply mid-
        labelling. This exercises the whole ``get_test_sets`` call chain
        — helper-level tests couldn't see the interaction, which is why
        it slipped through three earlier review rounds.
        """
        table, s3 = labeling_env

        # Two fully-paired documents + a third direct-S3 input.
        for name in ("a.pdf", "b.pdf", "c.pdf"):
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")
        for name in ("a.pdf", "b.pdf"):
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/{name}/sections/1/result.json",
                Body=b"{}",
            )
        _seed_test_set(
            table,
            "ts1",
            name="ts1",
            status="COMPLETED",
            fileCount=2,
            labelState="labeled",  # what _reconcile_label_state will demote
            source="uploaded",
            createdAt="2026-01-01T00:00:00Z",
            InitialEventTime="2026-01-01T00:00:00Z",
            ItemType="testset",
            contentSignature="stale",  # forces the reconcile to run
        )

        # Full get_test_sets pass — this is the interaction the reviewer's
        # probe exercised.
        result = test_set_index.get_test_sets()

        # The set should still be COMPLETED with no FAILED error string;
        # `_reconcile_label_state` may have moved labelState (its call is
        # independent of this MR's soften-vs-fail decision), but the
        # reconcile MUST NOT flip status to FAILED for the partial pairing.
        row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert row["status"] == "COMPLETED", (
            f"reconcile hard-failed a set that is mid-labelling: "
            f"status={row['status']!r}, error={row.get('error')!r}"
        )
        assert "error" not in row, (
            f"reconcile wrote a spurious error on a labelled set: {row.get('error')!r}"
        )
        assert row["fileCount"] == 3

        # And the response the UI receives says the same thing.
        entry = next((r for r in result if r["id"] == "ts1"), None)
        assert entry is not None
        assert entry["status"] == "COMPLETED"
        assert entry.get("error") is None
        assert entry["fileCount"] == 3

    def test_memo_hits_do_not_consume_reconcile_probe_budget(self, labeling_env):
        """On a stack with more than MAX_RECONCILE_PROBES test sets, memo hits
        must not lock out sets past the alphabetically-first ``MAX_RECONCILE_PROBES``
        on warm containers.

        Discovered adversarially: the probe budget increments per call to the
        reconcile helper, but memo hits are O(1) dict lookups with no S3
        traffic. If they count against the budget, the first
        MAX_RECONCILE_PROBES sets consume all slots on every warm poll (as
        memo hits, doing zero S3 work), and the tail sets never get their own
        chance to reconcile until cold start.

        Fixed by checking the memo BEFORE consuming a budget slot in the
        caller. Only S3-touching reconciles cost budget.
        """
        table, s3 = labeling_env

        # Create MAX_RECONCILE_PROBES + 5 stale sets, alphabetically named.
        set_count = test_set_index.MAX_RECONCILE_PROBES + 5
        for i in range(set_count):
            tsid = f"ts{i:03d}"
            s3.put_object(
                Bucket="test-set-bucket", Key=f"{tsid}/input/a.pdf", Body=b"x"
            )
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"{tsid}/baseline/a.pdf/sections/1/result.json",
                Body=b"{}",
            )
            _seed_test_set(
                table,
                tsid,
                name=tsid,
                status="COMPLETED",
                fileCount=1,
                labelState="labeled",
                source="uploaded",
                createdAt="2026-01-01T00:00:00Z",
                InitialEventTime="2026-01-01T00:00:00Z",
                ItemType="testset",
                contentSignature="stale",
            )

        # First pass: reconcile does S3 work for the first MAX_RECONCILE_PROBES
        # sets, memoizes them. The tail is deferred.
        test_set_index.get_test_sets()
        first_pass_memo = set(test_set_index._RECONCILE_MEMO.keys())
        assert len(first_pass_memo) == test_set_index.MAX_RECONCILE_PROBES, (
            f"expected {test_set_index.MAX_RECONCILE_PROBES} memoized after "
            f"first pass, got {len(first_pass_memo)}"
        )

        # Second pass: memo hits for the first MAX_RECONCILE_PROBES MUST NOT
        # consume the budget — the tail sets should get their turn.
        test_set_index.get_test_sets()
        after_second = set(test_set_index._RECONCILE_MEMO.keys())
        expected = {f"ts{i:03d}" for i in range(set_count)}
        assert after_second == expected, (
            f"warm container starved sets past MAX_RECONCILE_PROBES: "
            f"missing {sorted(expected - after_second)}"
        )

    # -- Signature/memo invalidation on delete/reset paths ----------------
    #
    # Adversarial: `remove_documents_from_test_set` was the only path
    # invalidating `contentSignature` on the row and popping the warm-
    # container memo. `clear_draft_labels`, `reset_test_set_labels`, and
    # `delete_test_sets` all mutate S3 baselines or delete the row entirely
    # but were leaving the memo stale. Within the 30 s TTL window that
    # could let the next reconcile skip a folder whose S3 state had just
    # changed.

    def test_clear_draft_labels_invalidates_signature_and_memo(self, labeling_env):
        """After clear_draft_labels the next reconcile must re-scan.

        Seeds a memoized signature that matches the DDB row, verifies
        clear_draft_labels invalidates both, and confirms `_within_reconcile_ttl`
        returns False after the operation — proving reconcile would re-scan
        instead of skipping.
        """
        table, s3 = labeling_env

        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=json.dumps({"labelSource": "draft-machine"}).encode(),
        )
        _seed_test_set(
            table,
            "ts1",
            fileCount=1,
            labelState="draft",
            contentSignature="prior-sig",
            labelJobId="job1",
            labelJobStatus="COMPLETED",
        )
        # Simulate a warm container that just reconciled this prefix.
        test_set_index._RECONCILE_MEMO["ts1"] = ("prior-sig", time.monotonic())
        assert test_set_index._within_reconcile_ttl("ts1", "prior-sig") is True

        test_set_index.clear_draft_labels({"testSetId": "ts1"})

        # DDB row: contentSignature must be REMOVEd.
        row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert "contentSignature" not in row, (
            "clear_draft_labels left stale contentSignature on the row"
        )
        # Memo entry must be popped.
        assert "ts1" not in test_set_index._RECONCILE_MEMO, (
            "clear_draft_labels left a stale memo entry that could skip "
            "the next reconcile within the TTL window"
        )
        # Reconcile would NOT skip on the next call.
        assert (
            test_set_index._within_reconcile_ttl("ts1", row.get("contentSignature"))
            is False
        )

    def test_reset_test_set_labels_invalidates_signature_and_memo(self, labeling_env):
        """After reset_test_set_labels the next reconcile must re-scan.

        Every baseline just went away; the memoized signature no longer
        describes S3. Same invariant as clear_draft_labels.
        """
        table, s3 = labeling_env

        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=b"{}",
        )
        _seed_test_set(
            table,
            "ts1",
            fileCount=1,
            labelState="labeled",
            contentSignature="prior-sig",
        )
        test_set_index._RECONCILE_MEMO["ts1"] = ("prior-sig", time.monotonic())

        # Admin identity — reset is admin-only.
        with patch.object(
            test_set_index,
            "handler",
            wraps=test_set_index.handler,
        ):
            test_set_index.reset_test_set_labels({"testSetId": "ts1"})

        row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert "contentSignature" not in row, (
            "reset_test_set_labels left stale contentSignature"
        )
        assert "ts1" not in test_set_index._RECONCILE_MEMO, (
            "reset_test_set_labels left a stale memo entry"
        )
        assert row["labelState"] == "unlabeled"

    def test_delete_test_sets_pops_warm_container_memo(self, labeling_env):
        """After delete_test_sets the id must not carry a stale memo entry
        that could shadow a namesake reused later.
        """
        table, s3 = labeling_env

        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        _seed_test_set(table, "ts1", fileCount=1)
        test_set_index._RECONCILE_MEMO["ts1"] = ("prior-sig", time.monotonic())

        test_set_index.delete_test_sets({"testSetIds": ["ts1"]})

        # Row is gone.
        assert (
            table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"}).get("Item")
            is None
        )
        # Memo entry popped — the container doesn't leak entries for deleted ids.
        assert "ts1" not in test_set_index._RECONCILE_MEMO, (
            "delete_test_sets left a stale memo entry that could shadow "
            "a same-id set created later"
        )

    def test_no_inputs_preserves_draft_labelstate(self, labeling_env):
        """Deleting all inputs from a draft-labelled set must not destroy the
        'draft' signal.

        Regression pin for a silent draft→labeled promotion: without this
        guard, sequence (a) delete all inputs → no_inputs branch overwrites
        labelState=unlabeled; (b) restore inputs → else-branch sees
        labelState='unlabeled' (not 'draft') and promotes to 'labeled'.
        Unreviewed machine drafts become "verified" ground truth silently.
        _reconcile_label_state can't undo it because it skips rows with a
        labelJobId set.
        """
        table, s3 = labeling_env

        # Fully-paired draft set: 2 inputs + 2 draft-machine baselines.
        for name in ("a.pdf", "b.pdf"):
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/{name}/sections/1/result.json",
                Body=json.dumps({"labelSource": "draft-machine"}).encode(),
            )
        _seed_test_set(
            table,
            "ts1",
            status="COMPLETED",
            fileCount=2,
            labelState="draft",
            labelJobId="job1",
            labelJobStatus="COMPLETED",
            source="uploaded",
            contentSignature="stale",
        )

        # Step 1: delete all inputs via S3.
        s3.delete_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf")
        s3.delete_object(Bucket="test-set-bucket", Key="ts1/input/b.pdf")

        existing_row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})[
            "Item"
        ]
        test_set_index._reconcile_test_set_tracking_entry(
            s3, "test-set-bucket", "ts1", existing_row
        )
        row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        # An emptied set is a healthy (COMPLETED, zero-document) state now, but
        # with its draft baselines still in S3 the draft signal must survive.
        assert row["status"] == "COMPLETED"
        assert row["fileCount"] == 0
        assert row["labelState"] == "draft", (
            "no_inputs branch destroyed the draft signal — a subsequent "
            "recovery would silently bless machine drafts as ground truth"
        )

        # Step 2: user restores the inputs. Recovery should preserve 'draft'.
        for name in ("a.pdf", "b.pdf"):
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")
        # Force a fresh reconcile by clearing the memo.
        test_set_index._RECONCILE_MEMO.clear()
        existing_row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})[
            "Item"
        ]
        test_set_index._reconcile_test_set_tracking_entry(
            s3, "test-set-bucket", "ts1", existing_row
        )
        row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert row["status"] == "COMPLETED"
        assert row["labelState"] == "draft", (
            "recovery from no-inputs promoted 'draft' to 'labeled' silently"
        )

    def test_concurrent_writes_reject_stale_signature(self, labeling_env):
        """ConditionExpression must protect against a stale reconcile
        clobbering a fresher one.

        Simulates two concurrent Lambda containers: A reads row with sig X.
        Before A writes, B has already written a fresh sig Y (concurrent
        reconcile after new files landed). A's write with old_sig=X must be
        rejected by the DDB ConditionExpression.
        """
        table, s3 = labeling_env

        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=b"{}",
        )
        _seed_test_set(
            table,
            "ts1",
            fileCount=1,
            labelState="labeled",
            source="uploaded",
            contentSignature="fresher-sig-written-by-B",
        )

        # Container A's read happened before B wrote. A's existing_row has the
        # OLD signature; DDB now has "fresher-sig-written-by-B".
        existing_row_stale = dict(
            table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        )
        existing_row_stale["contentSignature"] = "old-sig-A-read"

        result = test_set_index._reconcile_test_set_tracking_entry(
            s3, "test-set-bucket", "ts1", existing_row_stale
        )
        # A's write should be rejected by the ConditionExpression
        # (attribute_not_exists OR sig == old-sig-A-read; neither holds
        # because DDB has fresher-sig-written-by-B). Reconcile returns None.
        assert result is None
        # DDB still has B's fresh signature untouched.
        row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert row["contentSignature"] == "fresher-sig-written-by-B", (
            "concurrent write from A clobbered B's fresher signature"
        )

    def test_partial_pairing_refreshes_stale_error_string(self, labeling_env):
        """A row that started FAILED at discovery with a stale error string
        must have that error refreshed to the current validator output as
        the pairing gets partially fixed.

        Concrete regression: new folder discovery hard-fails with "Missing
        baseline files for: a.pdf, b.pdf, c.pdf". User adds baselines for
        a.pdf and b.pdf, still missing c.pdf. Previously, my softening
        branch kept the old error string that named all three; now it
        refreshes to reflect the current partial-pairing state.
        """
        table, s3 = labeling_env

        # Simulate the after-partial-fix state: 3 inputs, 2 baselines.
        for name in ("a.pdf", "b.pdf", "c.pdf"):
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")
        for name in ("a.pdf", "b.pdf"):
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/{name}/sections/1/result.json",
                Body=b"{}",
            )
        # Row was FAILED at discovery with all three missing; stale error.
        _seed_test_set(
            table,
            "ts1",
            fileCount=3,
            status="FAILED",
            labelState="unlabeled",
            source="uploaded",
            error="Missing baseline files for: a.pdf, b.pdf, c.pdf",
            contentSignature="stale",
        )

        existing_row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})[
            "Item"
        ]
        test_set_index._reconcile_test_set_tracking_entry(
            s3, "test-set-bucket", "ts1", existing_row
        )
        row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        # Status stays FAILED (softening on partial pairing preserves it).
        assert row["status"] == "FAILED"
        # Error must reflect CURRENT state — only c.pdf is missing now.
        assert "c.pdf" in row["error"]
        assert "a.pdf" not in row["error"], (
            f"error still names a.pdf which has a baseline now: {row['error']!r}"
        )
        assert "b.pdf" not in row["error"], (
            f"error still names b.pdf which has a baseline now: {row['error']!r}"
        )

    # -- validation_failed sentinel — extended to all validator call sites --
    #
    # `_validate_test_set_files` returns a sentinel dict (validation_failed=
    # True, input_count=0, valid=False, labeled=False) on transient S3
    # errors. My reconcile checks it and bails. Three sibling call sites
    # (create-path, remove_documents_from_test_set, _reconcile_label_state)
    # were previously ignoring the sentinel, using the placeholder values
    # as real observations and writing poisoned state.

    def test_remove_documents_bails_on_transient_validator_failure(self):
        """Transient S3 error in the validator after a remove must not
        overwrite the row's fileCount with 0.
        """
        s3_mock = Mock()
        s3_mock.get_paginator.return_value.paginate.return_value = [{"Contents": []}]
        # Pretend the meta row has fileCount=5.
        with (
            patch.object(
                test_set_index.db_client,
                "get_item",
                return_value={
                    "PK": "testset#ts1",
                    "SK": "metadata",
                    "id": "ts1",
                    "name": "ts1",
                    "fileCount": 5,
                    "status": "COMPLETED",
                },
            ),
            patch.object(test_set_index, "s3_client", s3_mock),
            patch.object(
                test_set_index,
                "_validate_test_set_files",
                return_value={
                    "valid": False,
                    "validation_failed": True,
                    "error": "Validation error: Throttled",
                    "input_count": 0,
                    "labeled": False,
                    "signature": "",
                },
            ),
            patch("boto3.resource") as boto3_resource,
            patch.dict(os.environ, {"TEST_SET_BUCKET": "test-set-bucket"}),
        ):
            update_mock = boto3_resource.return_value.Table.return_value.update_item
            result = test_set_index.remove_documents_from_test_set(
                {"testSetId": "ts1", "fileNames": []}
            )
        # No fileCount overwrite — update_item on the DDB row didn't happen.
        assert update_mock.call_count == 0
        # Response reports the row's LAST-KNOWN fileCount, not 0.
        assert result["fileCount"] == 5

    def test_first_discovery_skips_prefix_on_transient_validator_failure(
        self, labeling_env
    ):
        """A transient S3 error during first-discovery must not register a
        FAILED row with poisoned state (input_count=0). The prefix is
        skipped on this pass; the next getTestSets retries.
        """
        table, s3 = labeling_env

        # A folder in S3 but no DDB row — first-discovery path.
        s3.put_object(Bucket="test-set-bucket", Key="ts-new/input/a.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts-new/baseline/a.pdf/sections/1/result.json",
            Body=b"{}",
        )

        with patch.object(
            test_set_index,
            "_validate_test_set_files",
            return_value={
                "valid": False,
                "validation_failed": True,
                "error": "Validation error: Throttled",
                "input_count": 0,
                "labeled": False,
                "signature": "",
            },
        ):
            test_set_index.get_test_sets()

        # No row registered on this pass.
        row = table.get_item(Key={"PK": "testset#ts-new", "SK": "metadata"}).get("Item")
        assert row is None, (
            "first-discovery registered a poisoned FAILED row on a "
            "transient validator failure"
        )

    def test_reconcile_runs_on_legacy_row_without_status(self, labeling_env):
        """Legacy rows written before ``status`` was persisted must still be
        reconcilable. Previously Gate 1's allowlist rejected any row where
        ``status`` was missing → the row was permanently invisible.
        """
        table, s3 = labeling_env

        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=b"{}",
        )
        # Deliberately no `status` — simulate a legacy row.
        _seed_test_set(
            table,
            "ts1",
            fileCount=1,
            labelState="labeled",
            source="uploaded",
            contentSignature="stale",
        )

        existing_row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})[
            "Item"
        ]
        assert "status" not in existing_row  # precondition
        result = test_set_index._reconcile_test_set_tracking_entry(
            s3, "test-set-bucket", "ts1", existing_row
        )
        assert result is not None, (
            "legacy row without status was permanently invisible to reconcile"
        )
        # Row now has status COMPLETED.
        row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert row["status"] == "COMPLETED"

    def test_reconcile_hard_fails_unknown_validator_error(self):
        """A validator error class that isn't Missing/Extra baseline or "No
        input files found" must NOT be silently marked COMPLETED. This is
        the fallback branch that catches future validator error classes.
        """
        s3 = Mock()
        with (
            patch.object(
                test_set_index,
                "_validate_test_set_files",
                return_value={
                    "valid": False,
                    # Deliberately NOT partial_pairing and NOT no_inputs.
                    "error": "Some future error class we don't handle yet",
                    "input_count": 5,
                    "labeled": False,
                    "signature": "5:5:2026-01-01T00:00:00+00:00",
                },
            ),
            patch.object(
                test_set_index, "_get_test_set_source", return_value="uploaded"
            ),
            patch("boto3.resource"),
            patch.dict(os.environ, {"TRACKING_TABLE": "test-table"}),
        ):
            existing = {
                "PK": "testset#ts1",
                "SK": "metadata",
                "status": "COMPLETED",
                "fileCount": 5,
                "labelState": "labeled",
                "source": "uploaded",
                "contentSignature": "stale",
            }
            result = test_set_index._reconcile_test_set_tracking_entry(
                s3, "bucket", "ts1", existing
            )
        assert result is not None
        # Must be FAILED, not silently COMPLETED.
        assert result["status"] == "FAILED", (
            "unknown validator error class silently marked as COMPLETED"
        )
        assert "future error class" in result["error"]

    def test_get_test_set_source_logs_access_denied_at_error_level(self, caplog):
        """AccessDenied on `.source` is persistent — must be logged at ERROR
        so operators see the IAM misconfiguration, not silently at WARNING
        alongside transient throttling.
        """
        import logging as _logging

        from botocore.exceptions import ClientError

        s3 = Mock()
        s3.head_object.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "..."}}, "HeadObject"
        )
        with caplog.at_level(_logging.ERROR):
            result = test_set_index._get_test_set_source(s3, "bucket", "ts1")
        assert result is None  # unchanged safety behavior
        assert any(
            "denied" in rec.message.lower() and rec.levelno == _logging.ERROR
            for rec in caplog.records
        ), "AccessDenied on .source was not logged at ERROR"

    def test_extractor_guards_against_unbound_test_set_id(self):
        """Extractor's except clause must NOT NameError on a malformed record
        where test_set_id was never bound, AND must not carry a previous
        record's test_set_id into a later record's failure.
        """
        source = open(
            os.path.join(
                os.path.dirname(__file__),
                "../../../../src/lambda/test_set_zip_extractor/index.py",
            ),
            encoding="utf-8",
        ).read()
        # The fix is to bind test_set_id = None at the top of each record's
        # try, then guard the except's status write with `if test_set_id is
        # not None`. Both must be present.
        assert "test_set_id = None" in source, (
            "extractor doesn't reset test_set_id per record — a bad record "
            "following a healthy one can carry the previous test_set_id "
            "into the FAILED status write"
        )
        assert "if test_set_id is not None" in source, (
            "extractor's except clause doesn't guard the status write — "
            "a pre-parse failure would NameError"
        )


@pytest.mark.unit
class TestLabelStateReconciliation:
    """labelState must not understate a set holding ground truth — nor overstate one.

    It is derived once at registration and afterwards moved only by harvest and reset,
    so the synthetic generator writing documents and baselines straight to S3 leaves a
    fully-labelled set reporting "Unlabeled". Repairing that is the point. Promoting a
    set that is NOT ground truth is worse: a green badge on unreviewed machine drafts,
    the effort estimator running on them, and the "Labeling failed" warning suppressed.
    """

    @pytest.fixture
    def env(self):
        with mock_aws():
            s3 = boto3.client("s3", region_name="us-east-1")
            s3.create_bucket(Bucket="test-set-bucket")
            ddb = boto3.resource("dynamodb", region_name="us-east-1")
            table = ddb.create_table(
                TableName="test-table",
                KeySchema=[
                    {"AttributeName": "PK", "KeyType": "HASH"},
                    {"AttributeName": "SK", "KeyType": "RANGE"},
                ],
                AttributeDefinitions=[
                    {"AttributeName": "PK", "AttributeType": "S"},
                    {"AttributeName": "SK", "AttributeType": "S"},
                ],
                BillingMode="PAY_PER_REQUEST",
            )
            writes = []

            def record(key, update_expression, **kwargs):
                writes.append((key["PK"], update_expression, kwargs))

            with patch.dict(
                os.environ,
                {
                    "TEST_SET_BUCKET": "test-set-bucket",
                    "TRACKING_TABLE": "test-table",
                    # Same region pin as above; the probe uses s3_client directly but
                    # the repair write goes through the ambient-region resource.
                    "AWS_DEFAULT_REGION": "us-east-1",
                    "AWS_REGION": "us-east-1",
                },
            ):
                with (
                    patch.object(test_set_index, "s3_client", s3),
                    patch.object(test_set_index.db_client, "update_item", record),
                ):
                    yield s3, table, writes

    @staticmethod
    def _seed_doc(s3, test_set_id, name, label_source=None):
        s3.put_object(
            Bucket="test-set-bucket", Key=f"{test_set_id}/input/{name}", Body=b"pdf"
        )
        body = {"inference_result": {"x": 1}}
        if label_source:
            body["labelSource"] = label_source
        s3.put_object(
            Bucket="test-set-bucket",
            Key=f"{test_set_id}/baseline/{name}/sections/1/result.json",
            Body=json.dumps(body).encode(),
        )

    def test_a_fully_labelled_set_is_repaired(self, env):
        s3, _table, writes = env
        self._seed_doc(s3, "ts1", "a.pdf")
        items = [{"id": "ts1", "labelState": "unlabeled", "fileCount": 1}]

        test_set_index._reconcile_label_state(items)

        assert items[0]["labelState"] == "labeled"
        assert any("labelState" in w[1] for w in writes), "the repair must persist"

    def test_a_set_mid_harvest_is_never_promoted(self, env):
        """The blocking case: drafts are on S3 before labelState moves to 'draft'.

        The harvest writes draft-machine labels under the same baseline/ prefix and
        only sets labelState when it reaches COMPLETED. Promoting here puts a
        "Labeled" badge on unreviewed machine output — and if the harvest then fails,
        permanently, while also suppressing the "Labeling failed" warning.
        """
        s3, _table, writes = env
        self._seed_doc(s3, "ts1", "a.pdf", label_source="draft-machine")
        items = [
            {
                "id": "ts1",
                "labelState": "unlabeled",
                "fileCount": 1,
                "labelJobId": "run-1",
                "labelJobStatus": "RUNNING",
            }
        ]

        test_set_index._reconcile_label_state(items)

        assert items[0]["labelState"] == "unlabeled"
        assert writes == []

    def test_a_failed_harvest_is_never_promoted(self, env):
        s3, _table, writes = env
        self._seed_doc(s3, "ts1", "a.pdf", label_source="draft-machine")
        items = [
            {
                "id": "ts1",
                "labelState": "unlabeled",
                "fileCount": 1,
                "labelJobStatus": "FAILED",
            }
        ]

        test_set_index._reconcile_label_state(items)

        assert items[0]["labelState"] == "unlabeled"

    def test_drafts_with_no_job_pointer_are_recorded_as_draft(self, env):
        """Belt and braces: machine drafts are never ground truth, job record or not."""
        s3, _table, writes = env
        self._seed_doc(s3, "ts1", "a.pdf", label_source="draft-machine")
        items = [{"id": "ts1", "labelState": "unlabeled", "fileCount": 1}]

        test_set_index._reconcile_label_state(items)

        assert items[0]["labelState"] == "draft"

    def test_partial_coverage_is_not_a_labelled_set(self, env):
        """One labelled document out of two is not ground truth for the set."""
        s3, _table, writes = env
        self._seed_doc(s3, "ts1", "a.pdf")
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/b.pdf", Body=b"pdf")
        items = [{"id": "ts1", "labelState": "unlabeled", "fileCount": 2}]

        test_set_index._reconcile_label_state(items)

        assert items[0]["labelState"] == "unlabeled"

    def test_a_set_with_no_baselines_is_left_alone(self, env):
        s3, _table, writes = env
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"pdf")
        items = [{"id": "ts1", "labelState": "unlabeled", "fileCount": 1}]

        test_set_index._reconcile_label_state(items)

        assert items[0]["labelState"] == "unlabeled"
        assert all("labelState" not in w[1] for w in writes)

    def test_an_unlabelled_set_is_not_reprobed_at_the_same_membership(self, env):
        """Without a marker the probe never converges on genuinely unlabelled sets."""
        s3, _table, writes = env
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"pdf")
        items = [{"id": "ts1", "labelState": "unlabeled", "fileCount": 1}]

        test_set_index._reconcile_label_state(items)
        assert any("labelProbedFileCount" in w[1] for w in writes)

        calls = []
        with patch.object(
            test_set_index, "_validate_test_set_files", lambda *a, **k: calls.append(1)
        ):
            test_set_index._reconcile_label_state(
                [
                    {
                        "id": "ts1",
                        "labelState": "unlabeled",
                        "fileCount": 1,
                        "labelProbedFileCount": 1,
                    }
                ]
            )
        assert calls == [], "a set already probed at this membership must be skipped"

    def test_adding_documents_invalidates_the_marker(self, env):
        s3, _table, writes = env
        self._seed_doc(s3, "ts1", "a.pdf")
        items = [
            {
                "id": "ts1",
                "labelState": "unlabeled",
                "fileCount": 1,
                "labelProbedFileCount": 0,  # probed when the set was empty
            }
        ]

        test_set_index._reconcile_label_state(items)

        assert items[0]["labelState"] == "labeled"

    def test_an_overstated_set_is_demoted(self, env):
        """The same probe must correct in both directions.

        Adding documents without baselines to a labelled set makes "labeled" wrong, and
        a state that only ratchets upward would keep asserting complete ground truth. A
        set promoted in error by a laxer earlier version self-heals by the same path.
        """
        s3, _table, writes = env
        self._seed_doc(s3, "ts1", "a.pdf")
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/b.pdf", Body=b"pdf")
        items = [{"id": "ts1", "labelState": "labeled", "fileCount": 2}]

        test_set_index._reconcile_label_state(items)

        assert items[0]["labelState"] == "unlabeled"
        assert any("labelState" in w[1] for w in writes)

    def test_a_set_still_being_written_is_not_demoted(self, env):
        """Mid-copy incomplete coverage is temporary, so acting on it makes a flicker.

        The copier lands input/ keys before the matching baseline/ folders, so a probe
        during UPDATING sees coverage that is genuinely incomplete *right now* and would
        demote the set. It self-heals at COMPLETED, which is the problem: the user
        watching the list sees "Labeled" flip to "Unlabeled" and back for no reason they
        can act on.
        """
        s3, _table, writes = env
        self._seed_doc(s3, "ts1", "a.pdf")
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/b.pdf", Body=b"pdf")
        items = [
            {
                "id": "ts1",
                "labelState": "labeled",
                "fileCount": 2,
                "status": "UPDATING",
            }
        ]

        test_set_index._reconcile_label_state(items)

        assert items[0]["labelState"] == "labeled"
        assert all("labelState" not in w[1] for w in writes)
        # And no marker, so the set is genuinely re-probed once the copy settles rather
        # than being recorded as validated at this fileCount.
        assert "labelProbedFileCount" not in items[0]

    def test_a_completed_set_is_still_reconciled(self, env):
        """The in-flux guard must key on status, not disable reconciliation."""
        s3, _table, writes = env
        self._seed_doc(s3, "ts1", "a.pdf")
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/b.pdf", Body=b"pdf")
        items = [
            {
                "id": "ts1",
                "labelState": "labeled",
                "fileCount": 2,
                "status": "COMPLETED",
            }
        ]

        test_set_index._reconcile_label_state(items)

        assert items[0]["labelState"] == "unlabeled"
        assert any("labelState" in w[1] for w in writes)

    def test_a_correct_state_is_not_rewritten(self, env):
        """Probing is not licence to write: an agreeing state costs no update."""
        s3, _table, writes = env
        self._seed_doc(s3, "ts1", "a.pdf")
        items = [{"id": "ts1", "labelState": "labeled", "fileCount": 1}]

        test_set_index._reconcile_label_state(items)

        assert items[0]["labelState"] == "labeled"
        assert all("labelState" not in w[1] for w in writes)

    def test_sets_at_unchanged_membership_are_never_probed(self, env):
        """Steady state must cost nothing, which is what makes re-checking affordable."""
        s3, _table, writes = env
        calls = []
        with patch.object(
            test_set_index, "_validate_test_set_files", lambda *a, **k: calls.append(1)
        ):
            test_set_index._reconcile_label_state(
                [
                    {
                        "id": "a",
                        "labelState": "labeled",
                        "fileCount": 5,
                        "labelProbedFileCount": 5,
                    },
                    {
                        "id": "b",
                        "labelState": "unlabeled",
                        "fileCount": 2,
                        "labelProbedFileCount": 2,
                    },
                ]
            )
        assert calls == []

    def test_sets_owned_by_a_labeling_job_are_never_probed(self, env):
        s3, _table, writes = env
        calls = []
        with patch.object(
            test_set_index, "_validate_test_set_files", lambda *a, **k: calls.append(1)
        ):
            test_set_index._reconcile_label_state(
                [{"id": "a", "labelState": "draft", "labelJobId": "run-1"}]
            )
        assert calls == []

    def test_probing_is_bounded(self, env):
        """The list path is otherwise pure DynamoDB and is the hottest query."""
        s3, _table, writes = env
        calls = []
        many = [
            {"id": f"ts{i}", "labelState": "unlabeled", "fileCount": 1}
            for i in range(60)
        ]
        with patch.object(
            test_set_index,
            "_validate_test_set_files",
            lambda *a, **k: (calls.append(1), {"labeled": False})[1],
        ):
            test_set_index._reconcile_label_state(many)
        assert len(calls) == test_set_index.MAX_LABEL_STATE_PROBES

    def test_a_probe_failure_never_breaks_the_list(self, env):
        s3, _table, writes = env
        with patch.object(
            test_set_index,
            "_validate_test_set_files",
            side_effect=RuntimeError("s3 down"),
        ):
            test_set_index._reconcile_label_state(
                [{"id": "ts1", "labelState": "unlabeled", "fileCount": 1}]
            )  # must not raise


@pytest.mark.unit
class TestReapAbandonedTestSets:
    """A non-terminal status with no owner left must not show as a permanent spinner.

    GENERATING is written by the generator extension and cleared by its runtime. If the
    runtime dies — or the extension is uninstalled — nothing remaining can clear it, and
    Test Studio renders it as in-progress indefinitely, across reloads, because the
    state is a database record. Observed live, then made permanent by removing the
    extension.
    """

    @pytest.fixture
    def env(self):
        with mock_aws():
            ddb = boto3.resource("dynamodb", region_name="us-east-1")
            table = ddb.create_table(
                TableName="test-table",
                KeySchema=[
                    {"AttributeName": "PK", "KeyType": "HASH"},
                    {"AttributeName": "SK", "KeyType": "RANGE"},
                ],
                AttributeDefinitions=[
                    {"AttributeName": "PK", "AttributeType": "S"},
                    {"AttributeName": "SK", "AttributeType": "S"},
                ],
                BillingMode="PAY_PER_REQUEST",
            )
            # Pin the region: the resolver builds its own boto3 resource with no
            # explicit region and other tests mutate the ambient one, which makes the
            # moto table invisible to it.
            with patch.dict(
                os.environ,
                {
                    "TRACKING_TABLE": "test-table",
                    "AWS_DEFAULT_REGION": "us-east-1",
                    "AWS_REGION": "us-east-1",
                },
            ):
                yield table

    @staticmethod
    def _hours_ago(hours):
        return (
            (datetime.now(timezone.utc) - timedelta(hours=hours))
            .isoformat()
            .replace("+00:00", "Z")
        )

    def _seed(self, table, status, stamp_hours=None, created_hours=None):
        item = {"PK": "testset#ts1", "SK": "metadata", "id": "ts1", "status": status}
        if stamp_hours is not None:
            item["statusUpdatedAt"] = self._hours_ago(stamp_hours)
        if created_hours is not None:
            item["createdAt"] = self._hours_ago(created_hours)
        table.put_item(Item=item)
        return [dict(item)]

    def test_a_long_abandoned_generation_is_failed(self, env):
        table = env
        items = self._seed(table, "GENERATING", stamp_hours=20)

        test_set_index._reap_abandoned_test_sets(items)

        assert items[0]["status"] == "FAILED"
        assert "no progress" in items[0]["error"]
        assert (
            table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"][
                "status"
            ]
            == "FAILED"
        )

    def test_a_generation_still_within_its_window_is_left_running(self, env):
        """Generation legitimately runs for hours; declaring it dead is worse."""
        table = env
        items = self._seed(table, "GENERATING", stamp_hours=3)

        test_set_index._reap_abandoned_test_sets(items)

        assert items[0]["status"] == "GENERATING"

    def test_updating_has_a_much_shorter_window(self, env):
        """A file copy is not a multi-hour job."""
        table = env
        items = self._seed(table, "UPDATING", stamp_hours=4)

        test_set_index._reap_abandoned_test_sets(items)

        assert items[0]["status"] == "FAILED"

    def test_queued_falls_back_to_created_at(self, env):
        """For QUEUED the two timestamps mark the same moment."""
        table = env
        items = self._seed(table, "QUEUED", created_hours=6)

        test_set_index._reap_abandoned_test_sets(items)

        assert items[0]["status"] == "FAILED"

    def test_a_record_with_no_timestamp_is_left_alone(self, env):
        """Records predating the field cannot be aged; failing them kills live work."""
        table = env
        items = self._seed(table, "GENERATING")

        test_set_index._reap_abandoned_test_sets(items)

        assert items[0]["status"] == "GENERATING"

    def test_terminal_statuses_are_never_touched(self, env):
        table = env
        for status in ("COMPLETED", "FAILED"):
            items = self._seed(table, status, stamp_hours=500)
            test_set_index._reap_abandoned_test_sets(items)
            assert items[0]["status"] == status

    def test_the_response_is_not_marked_failed_when_the_write_is_refused(self, env):
        """The in-memory record must not contradict the row.

        Mutating before the conditional write reported FAILED to the caller in exactly
        the case the condition exists to catch, so the UI showed a failure for a run
        that had just completed.
        """
        table = env
        items = self._seed(table, "GENERATING", stamp_hours=20)
        table.update_item(
            Key={"PK": "testset#ts1", "SK": "metadata"},
            UpdateExpression="SET #s = :c",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":c": "COMPLETED"},
        )

        test_set_index._reap_abandoned_test_sets(items)

        assert items[0]["status"] == "GENERATING", (
            "the response claimed FAILED for a set the write refused to change"
        )
        assert "error" not in items[0]

    def test_a_status_that_moved_since_the_read_wins(self, env):
        """The write is conditional, so a job reporting in mid-flight is not clobbered."""
        table = env
        items = self._seed(table, "GENERATING", stamp_hours=20)
        # The owning job completed between the list read and the reap.
        table.update_item(
            Key={"PK": "testset#ts1", "SK": "metadata"},
            UpdateExpression="SET #s = :c",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":c": "COMPLETED"},
        )

        test_set_index._reap_abandoned_test_sets(items)

        assert (
            table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"][
                "status"
            ]
            == "COMPLETED"
        )


@pytest.mark.unit
class TestStatusUpdatedAtIsWritten:
    """The reap windows are only reachable if something stamps the status time.

    STALE_STATUS_HOURS declares a window for UPDATING, but for a while nothing wrote
    statusUpdatedAt outside the generator extension — so an abandoned file copy spun
    forever while the code and CHANGELOG both claimed otherwise.
    """

    def test_add_documents_stamps_the_status_time(self):
        source = open(
            os.path.join(
                os.path.dirname(__file__),
                "../../../../nested/api-resolvers/src/lambda/test_set_resolver/index.py",
            ),
            encoding="utf-8",
        ).read()
        # Both append paths write UPDATING through one helper, which must stamp it,
        # or the UPDATING window in STALE_STATUS_HOURS is unreachable.
        helper = source.split("def _mark_test_set_updating(", 1)[1].split("\ndef ", 1)[
            0
        ]
        assert '":status": "UPDATING"' in helper
        assert "statusUpdatedAt = :now" in helper
        assert source.count("    _mark_test_set_updating(table, test_set_id)\n") == 2

    def test_the_copier_stamps_the_status_time(self):
        source = open(
            os.path.join(
                os.path.dirname(__file__),
                "../../../../src/lambda/test_set_file_copier/index.py",
            ),
            encoding="utf-8",
        ).read()
        assert "statusUpdatedAt = :now" in source

    def test_the_copier_invalidates_content_signature(self):
        """Copier's terminal writes must REMOVE contentSignature so the
        resolver's warm-container memo doesn't skip the next reconcile on
        a stale signature — a direct-S3 add landing right after the copier
        completes would otherwise be invisible for up to the memo TTL.
        """
        source = open(
            os.path.join(
                os.path.dirname(__file__),
                "../../../../src/lambda/test_set_file_copier/index.py",
            ),
            encoding="utf-8",
        ).read()
        assert "REMOVE lastAddResult, contentSignature" in source, (
            "copier no longer REMOVEs contentSignature — warm-container memo "
            "can shadow a direct-S3 add landing right after the copier completes"
        )

    def test_the_extractor_invalidates_content_signature(self):
        """Extractor's writes must REMOVE contentSignature on both the
        COMPLETED and FAILED paths. A failed extract may have left partial
        S3 state; the reconcile still needs to re-scan.
        """
        source = open(
            os.path.join(
                os.path.dirname(__file__),
                "../../../../src/lambda/test_set_zip_extractor/index.py",
            ),
            encoding="utf-8",
        ).read()
        assert "REMOVE contentSignature" in source
        # Guard against a future edit re-guarding it inside `if file_count`.
        # The REMOVE must fire regardless of file_count so FAILED paths (no
        # file_count) also invalidate the signature.
        # Find the REMOVE line and confirm it's not nested under the
        # file_count conditional.
        lines = source.splitlines()
        for i, line in enumerate(lines):
            if "REMOVE contentSignature" in line:
                # Two lines above should NOT be `if file_count`; the pattern
                # in the fixed code puts REMOVE at the same indentation as
                # the outer try body, not inside the `if file_count` block.
                indent = len(line) - len(line.lstrip())
                # Walk back to find the enclosing 'if' — must be the outer try,
                # not `if file_count is not None`.
                for j in range(i - 1, -1, -1):
                    stripped = lines[j].lstrip()
                    if not stripped or stripped.startswith("#"):
                        continue
                    line_indent = len(lines[j]) - len(stripped)
                    if line_indent < indent and stripped.startswith("if "):
                        assert "file_count" not in stripped, (
                            "REMOVE contentSignature is nested under "
                            "`if file_count is not None` — the FAILED path "
                            "won't invalidate the signature"
                        )
                        break
                break


class TestMembershipEditing:
    """Removing documents down to empty, creating a set empty, and the guards
    that keep an edit from racing a job that is still writing to the set."""

    def _remove(self, meta, file_names=("a.pdf",)):
        s3 = MagicMock()
        with (
            patch.object(test_set_index.db_client, "get_item", return_value=meta),
            patch.object(test_set_index, "s3_client", s3),
            patch.dict(os.environ, {"TEST_SET_BUCKET": "b"}),
        ):
            test_set_index.remove_documents_from_test_set(
                {"testSetId": "ts1", "fileNames": list(file_names)}
            )
        return s3

    def test_remove_refuses_while_draft_labeling(self):
        with pytest.raises(Exception, match="being draft-labeled"):
            self._remove(
                {"id": "ts1", "status": "COMPLETED", "labelJobStatus": "RUNNING"}
            )

    def test_remove_refuses_while_the_set_is_being_written(self):
        with pytest.raises(Exception, match="is busy \\(UPDATING\\)"):
            self._remove({"id": "ts1", "status": "UPDATING"})

    @pytest.mark.parametrize("bad", ["", "/etc", "a//b"])
    def test_remove_rejects_malformed_names_before_deleting(self, bad):
        with pytest.raises(Exception, match="Invalid document name"):
            self._remove({"id": "ts1", "status": "COMPLETED"}, file_names=[bad])

    def test_guards_run_before_any_delete(self):
        s3 = MagicMock()
        with (
            patch.object(
                test_set_index.db_client,
                "get_item",
                return_value={
                    "id": "ts1",
                    "status": "COMPLETED",
                    "labelJobStatus": "RUNNING",
                },
            ),
            patch.object(test_set_index, "s3_client", s3),
            patch.dict(os.environ, {"TEST_SET_BUCKET": "b"}),
        ):
            with pytest.raises(Exception):
                test_set_index.remove_documents_from_test_set(
                    {"testSetId": "ts1", "fileNames": ["a.pdf"]}
                )
        s3.delete_objects.assert_not_called()

    def test_removing_the_last_document_leaves_a_keep_marker(self, labeling_env):
        """The prefix must stay listable or getTestSets reaps the row as an orphan."""
        table, s3 = labeling_env
        _seed_test_set(
            table,
            "ts1",
            name="ts1",
            status="COMPLETED",
            fileCount=1,
            createdAt="2026-01-01T00:00:00Z",
        )
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=b"{}",
        )

        with patch.object(test_set_index, "s3_client", s3):
            result = test_set_index.remove_documents_from_test_set(
                {"testSetId": "ts1", "fileNames": ["a.pdf"]}
            )

        assert result["fileCount"] == 0
        keys = {
            o["Key"]
            for o in s3.list_objects_v2(Bucket="test-set-bucket", Prefix="ts1/").get(
                "Contents", []
            )
        }
        assert keys == {"ts1/.keep"}
        row = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert row["fileCount"] == 0

    def _nested_set(self, table, s3):
        _seed_test_set(
            table,
            "ts1",
            name="ts1",
            status="COMPLETED",
            fileCount=2,
            createdAt="2026-01-01T00:00:00Z",
        )
        objects = [
            "ts1/input/folder",
            "ts1/input/folder/a.pdf",
            "ts1/baseline/folder/sections/1/result.json",
            "ts1/baseline/folder/a.pdf/sections/1/result.json",
        ]
        for key in objects:
            s3.put_object(Bucket="test-set-bucket", Key=key, Body=b"{}")
        return objects

    def _set_keys(self, s3):
        listed = s3.list_objects_v2(Bucket="test-set-bucket", Prefix="ts1/")
        return {o["Key"] for o in listed.get("Contents", [])}

    def test_a_name_that_is_not_a_member_removes_nothing(self, labeling_env):
        # ``dir`` is a directory segment of ``dir/a.pdf``, not a document; its
        # baseline folder holds that member's labels.
        table, s3 = labeling_env
        _seed_test_set(
            table,
            "ts1",
            name="ts1",
            status="COMPLETED",
            fileCount=1,
            createdAt="2026-01-01T00:00:00Z",
        )
        keys = {"ts1/input/dir/a.pdf", "ts1/baseline/dir/a.pdf/sections/1/result.json"}
        for key in keys:
            s3.put_object(Bucket="test-set-bucket", Key=key, Body=b"{}")

        with (
            patch.object(test_set_index, "s3_client", s3),
            pytest.raises(test_set_index.ResourceNotFound, match="dir"),
        ):
            test_set_index.remove_documents_from_test_set(
                {"testSetId": "ts1", "fileNames": ["dir"]}
            )

        assert self._set_keys(s3) == keys

    def test_removing_a_member_keeps_the_labels_of_members_beneath_it(
        self, labeling_env
    ):
        table, s3 = labeling_env
        objects = self._nested_set(table, s3)

        with patch.object(test_set_index, "s3_client", s3):
            result = test_set_index.remove_documents_from_test_set(
                {"testSetId": "ts1", "fileNames": ["folder"]}
            )

        assert result["lastAddResult"] == "Removed 1 document(s)"
        assert self._set_keys(s3) == {objects[1], objects[3]}

    def test_a_missing_name_beside_a_member_is_reported(self, labeling_env):
        table, s3 = labeling_env
        self._nested_set(table, s3)

        with patch.object(test_set_index, "s3_client", s3):
            result = test_set_index.remove_documents_from_test_set(
                {"testSetId": "ts1", "fileNames": ["folder/a.pdf", "ghost.pdf"]}
            )

        assert result["lastAddResult"] == (
            "Removed 1 document(s); not in the set: ghost.pdf"
        )

    def test_removing_some_documents_writes_no_marker(self, labeling_env):
        table, s3 = labeling_env
        _seed_test_set(
            table,
            "ts1",
            name="ts1",
            status="COMPLETED",
            fileCount=2,
            createdAt="2026-01-01T00:00:00Z",
        )
        for name in ("a.pdf", "b.pdf"):
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")

        with patch.object(test_set_index, "s3_client", s3):
            result = test_set_index.remove_documents_from_test_set(
                {"testSetId": "ts1", "fileNames": ["a.pdf"]}
            )

        assert result["fileCount"] == 1
        keys = {
            o["Key"]
            for o in s3.list_objects_v2(Bucket="test-set-bucket", Prefix="ts1/").get(
                "Contents", []
            )
        }
        assert keys == {"ts1/input/b.pdf"}

    def test_create_empty_test_set_writes_the_row_then_the_marker(self):
        s3 = MagicMock()
        with (
            patch.object(test_set_index.db_client, "put_item") as mock_put,
            patch.object(test_set_index, "s3_client", s3),
            patch.dict(os.environ, {"TEST_SET_BUCKET": "b"}),
        ):
            result = test_set_index.create_empty_test_set(
                {
                    "name": "My Empty Set",
                    "description": "grown later",
                    "documentClassType": "SINGLE_CLASS",
                }
            )

        item = mock_put.call_args.args[0]
        assert mock_put.call_args.kwargs["condition_expression"] == (
            "attribute_not_exists(PK)"
        )
        assert item["PK"] == "testset#my-empty-set"
        assert item["status"] == "COMPLETED"
        assert item["fileCount"] == 0
        assert item["labelState"] == "unlabeled"
        assert item["documentClassType"] == "SINGLE_CLASS"
        s3.put_object.assert_called_once_with(
            Bucket="b", Key="my-empty-set/.keep", Body=b""
        )
        assert result["id"] == "my-empty-set"
        assert result["fileCount"] == 0
        assert result["status"] == "COMPLETED"

    def test_create_empty_test_set_refuses_an_existing_id(self):
        class Duplicate(Exception):
            error_code = "ConditionalCheckFailedException"

        s3 = MagicMock()
        with (
            patch.object(
                test_set_index.db_client, "put_item", side_effect=Duplicate("dup")
            ),
            patch.object(test_set_index, "s3_client", s3),
            patch.dict(os.environ, {"TEST_SET_BUCKET": "b"}),
        ):
            with pytest.raises(Exception, match="already exists"):
                test_set_index.create_empty_test_set({"name": "Taken"})
        s3.put_object.assert_not_called()

    def test_create_empty_test_set_validates_the_name(self):
        with pytest.raises(Exception, match="Test set name can only contain"):
            test_set_index.create_empty_test_set({"name": "bad/name"})

    def test_publish_refuses_an_empty_set(self, publish_table):
        _seed_test_set(publish_table, "ts1", fileCount=0)
        with pytest.raises(Exception, match="has no documents"):
            test_set_index.publish_test_set_version({"input": {"testSetId": "ts1"}})
        assert "Item" not in publish_table.get_item(
            Key={"PK": "testset#ts1", "SK": "version#000001"}
        )


def _tracking_table_definition():
    """The parent template's TrackingTable keys and indexes, as create_table takes them.

    A copy of one parse per process: parsing ``template.yaml`` was most of the
    cost of each test that builds the table, and create_table must not share
    nested lists between tests.
    """
    return copy.deepcopy(_parsed_tracking_table_definition())


@functools.lru_cache(maxsize=1)
def _parsed_tracking_table_definition():
    template = load_cfn_yaml(
        pathlib.Path(__file__).resolve().parents[4] / "template.yaml"
    )
    props = template["Resources"]["TrackingTable"]["Properties"]
    definition = {
        key: props[key]
        for key in ("AttributeDefinitions", "KeySchema", "GlobalSecondaryIndexes")
    }
    # Non-empty, or a renamed resource would build a table with no key at all.
    assert {k["AttributeName"] for k in definition["KeySchema"]} == {"PK", "SK"}
    return definition


@pytest.fixture
def create_env():
    """The resolver's real DynamoDBClient over a moto table shaped like TrackingTable.

    Real client rather than the module's mock or ``_db_client_on``: the refusal
    depends on the error code the real client raises for a failed condition, so
    a double translating that error would be testing itself.
    """
    region_env = {
        "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_REGION": "us-east-1",
        "TRACKING_TABLE": "tracking-for-create",
        "TEST_SET_BUCKET": "test-set-bucket",
        "TEST_SET_COPY_QUEUE_URL": (
            "https://sqs.us-east-1.amazonaws.com/123456789012/create-copy-queue"
        ),
    }
    with mock_aws(), patch.dict(os.environ, region_env):
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.create_table(
            TableName="tracking-for-create",
            BillingMode="PAY_PER_REQUEST",
            **_tracking_table_definition(),
        )
        sqs = boto3.client("sqs", region_name="us-east-1")
        queue_url = sqs.create_queue(QueueName="create-copy-queue")["QueueUrl"]
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="test-set-bucket")
        client = RealDynamoDBClient(
            table_name="tracking-for-create", region="us-east-1"
        )
        with (
            patch.object(test_set_index, "db_client", client),
            patch.object(test_set_index, "s3_client", s3),
        ):
            yield table, sqs, queue_url, s3


def _existing_set(table, test_set_id="my-set"):
    row = {
        "PK": f"testset#{test_set_id}",
        "SK": "metadata",
        "ItemType": "testset",
        "InitialEventTime": "2026-01-01T00:00:00Z",
        "id": test_set_id,
        "name": "My Set",
        "description": "the original",
        "filePattern": "orig/*",
        "fileCount": 7,
        "source": "uploaded",
        "status": "COMPLETED",
        "labelState": "labeled",
        "createdAt": "2026-01-01T00:00:00Z",
    }
    table.put_item(Item=row)
    return row


def _row(table, test_set_id="my-set"):
    return table.get_item(Key={"PK": f"testset#{test_set_id}", "SK": "metadata"}).get(
        "Item"
    )


def _queued_messages(sqs, queue_url):
    return sqs.receive_message(QueueUrl=queue_url, MaxNumberOfMessages=10).get(
        "Messages", []
    )


@pytest.mark.unit
class TestCreatingATestSetNeverReplacesAnExistingOne:
    """Every create path refuses an id that already has a row.

    The id is the slugged name, so "my-set" and "My Set" are the same set. Only
    ``createEmptyTestSet`` used to refuse; the bucket-pattern and zip paths wrote
    unconditionally and replaced the existing set's record.
    """

    def _add(self, name):
        return test_set_index.add_test_set(
            {
                "name": name,
                "filePattern": "new/*",
                "fileCount": 1,
                "bucketType": "input",
            }
        )

    def _upload(self, name):
        return test_set_index.add_test_set_from_upload(
            {"input": {"fileName": "Archive.zip", "fileSize": 1, "name": name}}
        )

    @pytest.mark.parametrize("name", ["my-set", "My Set"])
    def test_a_bucket_pattern_create_is_refused_and_queues_no_copy(
        self, create_env, name
    ):
        table, sqs, queue_url, _s3 = create_env
        original = _existing_set(table)

        with pytest.raises(ValueError, match="'my-set' already exists"):
            self._add(name)

        assert _row(table) == original
        assert _queued_messages(sqs, queue_url) == []

    @pytest.mark.parametrize("name", ["my-set", "My Set"])
    def test_a_zip_upload_create_is_refused(self, create_env, name):
        table, _sqs, _queue_url, _s3 = create_env
        original = _existing_set(table)

        with pytest.raises(ValueError, match="'my-set' already exists"):
            self._upload(name)

        assert _row(table) == original

    def test_an_empty_create_is_refused_and_writes_no_marker(self, create_env):
        table, _sqs, _queue_url, s3 = create_env
        original = _existing_set(table)

        with pytest.raises(ValueError, match="'my-set' already exists"):
            test_set_index.create_empty_test_set({"name": "My Set"})

        assert _row(table) == original
        assert "Contents" not in s3.list_objects_v2(
            Bucket="test-set-bucket", Prefix="my-set/"
        )

    def test_each_path_still_creates_a_new_id(self, create_env):
        # The other half: a condition that refused everything would pass the
        # three tests above.
        table, sqs, queue_url, _s3 = create_env

        self._add("from pattern")
        self._upload("from zip")
        test_set_index.create_empty_test_set({"name": "from empty"})

        assert _row(table, "from-pattern")["status"] == "QUEUED"
        assert _row(table, "from-zip")["status"] == "QUEUED"
        assert _row(table, "from-empty")["status"] == "COMPLETED"
        assert len(_queued_messages(sqs, queue_url)) == 1

    def test_the_refusal_reaches_the_caller_as_a_bad_argument(self, create_env):
        # ValueError is what the dispatcher maps to 400; anything else is a 500.
        table, _sqs, _queue_url, _s3 = create_env
        _existing_set(table)
        event = {
            "info": {"fieldName": "addTestSet"},
            "arguments": {
                "name": "my-set",
                "filePattern": "new/*",
                "fileCount": 1,
                "bucketType": "input",
            },
            "identity": _ADMIN_IDENTITY,
        }

        with pytest.raises(ValueError, match="already exists"):
            test_set_index.handler(event, {})

    def test_a_failure_other_than_the_condition_is_not_reported_as_a_duplicate(
        self, create_env
    ):
        table, _sqs, _queue_url, _s3 = create_env
        table.delete()

        with pytest.raises(DynamoDBError) as raised:
            self._add("my-set")

        assert raised.value.error_code == "ResourceNotFoundException"

    def test_discovery_keeps_a_row_created_since_the_scan_read_the_table(
        self, create_env
    ):
        # getTestSets registers a folder it found with no row. A create landing
        # between that read and this write owns the row; discovery must not
        # replace it with a description-less, discovery-shaped one.
        table, _sqs, _queue_url, _s3 = create_env
        original = _existing_set(table)

        registered = test_set_index._create_test_set_tracking_entry(
            "my-set", "my-set", 3, "COMPLETED", source="uploaded"
        )

        assert registered is False
        assert _row(table) == original

    def test_a_scan_that_loses_the_race_does_not_list_its_own_copy(self, create_env):
        # End to end through getTestSets: the folder has no row when the scan
        # reads the table, and a create takes the id before discovery writes.
        table, _sqs, _queue_url, s3 = create_env
        s3.put_object(Bucket="test-set-bucket", Key="my-set/input/a.pdf", Body=b"x")
        real_check = test_set_index._is_valid_test_set_structure

        def create_lands_mid_scan(client, bucket, prefix):
            if prefix == "my-set":
                _existing_set(table)
            return real_check(client, bucket, prefix)

        with patch.object(
            test_set_index, "_is_valid_test_set_structure", create_lands_mid_scan
        ):
            listed = test_set_index.get_test_sets()

        assert _row(table)["description"] == "the original"
        assert [
            s for s in listed if s["id"] == "my-set" and s["name"] == "my-set"
        ] == []

    def test_discovery_still_registers_a_folder_with_no_row(self, create_env):
        table, _sqs, _queue_url, _s3 = create_env

        registered = test_set_index._create_test_set_tracking_entry(
            "found", "found", 3, "COMPLETED", source="uploaded"
        )

        assert registered is True
        assert _row(table, "found")["fileCount"] == 3


@pytest.mark.unit
class TestTheNamePreCheckDoesNotFailOpen:
    """``validateTestFileName`` is the wizard's check before it creates a set."""

    def _event(self, name):
        return {
            "info": {"fieldName": "validateTestFileName"},
            "arguments": {"fileName": name},
            "identity": _ADMIN_IDENTITY,
        }

    def test_a_taken_id_is_reported_under_either_spelling(self, create_env):
        table, _sqs, _queue_url, _s3 = create_env
        _existing_set(table)

        for name in ("my-set", "My Set"):
            assert test_set_index.handler(self._event(name), {}) == {
                "exists": True,
                "testSetId": "my-set",
            }

    def test_a_free_id_is_reported_free(self, create_env):
        assert test_set_index.handler(self._event("Other Set"), {}) == {
            "exists": False,
            "testSetId": None,
        }

    def test_a_failed_lookup_is_an_error_not_a_free_name(self, create_env):
        table, _sqs, _queue_url, _s3 = create_env
        _existing_set(table)
        table.delete()

        with pytest.raises(DynamoDBError) as raised:
            test_set_index.handler(self._event("My Set"), {})

        assert raised.value.error_code == "ResourceNotFoundException"


def _set_files(s3, test_set_id="my-set"):
    listed = s3.list_objects_v2(Bucket="test-set-bucket", Prefix=f"{test_set_id}/")
    return sorted(o["Key"] for o in listed.get("Contents", []))


def _put_set_files(s3, test_set_id="my-set", count=3):
    keys = [f"{test_set_id}/input/doc{i}.pdf" for i in range(count)]
    for key in keys:
        s3.put_object(Bucket="test-set-bucket", Key=key, Body=b"x")
    return keys


def _busy(row, status):
    """``row`` as a job that is still running holds it: in ``status``, stamped now."""
    return {
        **row,
        "status": status,
        "statusUpdatedAt": datetime.utcnow().isoformat() + "Z",
    }


def _in_progress_statuses():
    statuses = sorted(test_set_index.IN_FLUX_TEST_SET_STATUSES)
    # Non-empty, or the parametrised refusal below collects as a skip.
    assert statuses
    return statuses


@pytest.mark.unit
class TestDeletingATestSet:
    """``deleteTestSets`` refuses a set a job is writing, and keeps the row until
    every file is gone.

    Both halves protect the same thing: a folder left with no row is what
    ``getTestSets`` registers as a user upload, after which a dataset deployer
    finds its id taken and stops refreshing it.
    """

    def _delete(self, *ids):
        return test_set_index.delete_test_sets({"testSetIds": list(ids)})

    @pytest.mark.parametrize("status", _in_progress_statuses())
    def test_a_set_in_progress_is_refused_and_left_whole(self, create_env, status):
        table, _sqs, _queue_url, s3 = create_env
        original = _busy(_existing_set(table), status)
        table.put_item(Item=original)
        keys = _put_set_files(s3)

        with pytest.raises(ValueError, match=f"'my-set' is busy \\({status}\\)"):
            self._delete("my-set")

        assert _row(table) == original
        assert _set_files(s3) == sorted(keys)

    def test_the_refusal_is_the_write_condition_not_a_read(self, create_env):
        # The read that names the status in the message can be stale; the decision
        # must come from the conditional write, or a copier starting between a read
        # and the delete would have its files deleted underneath it.
        table, _sqs, _queue_url, s3 = create_env
        original = _busy(_existing_set(table), "COPYING")
        table.put_item(Item=original)
        keys = _put_set_files(s3)
        stale = {**original, "status": "COMPLETED"}

        with (
            patch.object(test_set_index.db_client, "get_item", return_value=stale),
            pytest.raises(ValueError),
        ):
            self._delete("my-set")

        assert _row(table) == original
        assert _set_files(s3) == sorted(keys)

    def test_the_refusal_names_the_status_the_condition_saw(self, create_env):
        # The job finishes between the refused claim and the message: the row is
        # COMPLETED by then, and a re-read would report "busy (COMPLETED)", a
        # contradiction. The message must name the status that was refused.
        table, _sqs, _queue_url, s3 = create_env
        original = _busy(_existing_set(table), "COPYING")
        table.put_item(Item=original)
        _put_set_files(s3)
        real_update = test_set_index.db_client.table.update_item

        def update_then_finish(**kwargs):
            try:
                return real_update(**kwargs)
            except ClientError:
                table.put_item(Item={**original, "status": "COMPLETED"})
                raise

        with (
            patch.object(
                test_set_index.db_client.table,
                "update_item",
                side_effect=update_then_finish,
            ),
            pytest.raises(ValueError) as raised,
        ):
            self._delete("my-set")

        assert "'my-set' is busy (COPYING)" in str(raised.value)
        assert _row(table)["status"] == "COMPLETED"

    def test_a_refusal_without_the_item_on_the_error_is_still_a_refusal(
        self, create_env
    ):
        # Should a failed condition ever come back without the item (a client or
        # SDK that does not parse it), the set must still be refused, not read as
        # "no row" with its files then deleted.
        table, _sqs, _queue_url, s3 = create_env
        original = _busy(_existing_set(table), "COPYING")
        table.put_item(Item=original)
        keys = _put_set_files(s3)
        real_update = test_set_index.db_client.update_item

        def update_without_item(*args, **kwargs):
            try:
                return real_update(*args, **kwargs)
            except DynamoDBError as e:
                e.item = None
                raise

        with (
            patch.object(
                test_set_index.db_client, "update_item", side_effect=update_without_item
            ),
            pytest.raises(ValueError, match="'my-set' is busy \\(COPYING\\)"),
        ):
            self._delete("my-set")

        assert _row(table) == original
        assert _set_files(s3) == sorted(keys)

    def test_a_claim_failure_other_than_the_condition_is_not_a_refusal(
        self, create_env
    ):
        # A throttled claim is a fault to surface, not "busy" and not "no row";
        # and no file may be deleted without the claim.
        table, _sqs, _queue_url, s3 = create_env
        original = _existing_set(table)
        keys = _put_set_files(s3)
        throttled = DynamoDBError("slow down", "ProvisionedThroughputExceededException")

        with (
            patch.object(
                test_set_index.db_client, "update_item", side_effect=throttled
            ),
            pytest.raises(DynamoDBError) as raised,
        ):
            self._delete("my-set")

        assert raised.value.error_code == "ProvisionedThroughputExceededException"
        assert _row(table) == original
        assert _set_files(s3) == sorted(keys)

    def test_the_refusal_reaches_the_caller_as_a_bad_argument(self, create_env):
        table, _sqs, _queue_url, _s3 = create_env
        table.put_item(Item=_busy(_existing_set(table), "UPDATING"))
        event = {
            "info": {"fieldName": "deleteTestSets"},
            "arguments": {"testSetIds": ["my-set"]},
            "identity": _ADMIN_IDENTITY,
        }

        with pytest.raises(ValueError, match="busy"):
            test_set_index.handler(event, {})

    @pytest.mark.parametrize("status", ["COMPLETED", "FAILED", "DELETING"])
    def test_a_finished_set_is_deleted_with_its_files(self, create_env, status):
        # DELETING too: a delete that stopped partway must be retryable.
        table, _sqs, _queue_url, s3 = create_env
        table.put_item(Item={**_existing_set(table), "status": status})
        _put_set_files(s3)

        assert self._delete("my-set") is True

        assert _row(table) is None
        assert _set_files(s3) == []

    def test_a_folder_with_no_row_is_refused_and_left_alone(self, create_env):
        # A delete names a registered set. Every set getTestSets lists has a row
        # (it registers a valid folder as it lists it), so a rowless id names
        # nothing the product shows, and its prefix may hold data no set owns.
        _table, _sqs, _queue_url, s3 = create_env
        keys = _put_set_files(s3, "stray")

        with pytest.raises(test_set_index.ResourceNotFound, match="'stray' not found"):
            self._delete("stray")

        assert _set_files(s3, "stray") == sorted(keys)
        assert _row(_table, "stray") is None

    @pytest.mark.parametrize(
        "bad_id", ["my-set/input", "my-set/versions/1", "my-set/", "..", "", " "]
    )
    def test_an_id_that_is_not_one_folder_deletes_nothing(self, create_env, bad_id):
        table, _sqs, _queue_url, s3 = create_env
        original = _existing_set(table)
        keys = _put_set_files(s3)
        snapshot = "my-set/versions/1/baseline/doc0.pdf/sections/1/result.json"
        s3.put_object(Bucket="test-set-bucket", Key=snapshot, Body=b"{}")

        with pytest.raises(ValueError, match="Invalid test set id"):
            self._delete(bad_id)

        assert _set_files(s3) == sorted(keys + [snapshot])
        assert _row(table) == original

    def test_keys_delete_objects_reports_failing_keep_the_row(self, create_env):
        # DeleteObjects answers 200 with per-key failures in Errors; reading only
        # exceptions takes that for a complete delete and drops the row.
        table, _sqs, _queue_url, s3 = create_env
        _existing_set(table)
        keys = _put_set_files(s3)
        real_delete = s3.delete_objects
        stuck = keys[1]

        def delete_all_but_one(**kwargs):
            batch = [o for o in kwargs["Delete"]["Objects"] if o["Key"] != stuck]
            result = real_delete(Bucket=kwargs["Bucket"], Delete={"Objects": batch})
            result["Errors"] = [
                {"Key": stuck, "Code": "AccessDenied", "Message": "Access Denied"}
            ]
            return result

        with (
            patch.object(s3, "delete_objects", side_effect=delete_all_but_one),
            pytest.raises(
                test_set_index.ReportedServerError, match="1 object\\(s\\) could not"
            ),
        ):
            self._delete("my-set")

        row = _row(table)
        assert row is not None
        assert row["status"] == "FAILED"
        assert stuck in row["error"]
        assert _set_files(s3) == [stuck]

        # The row that stays is the original set's, not a folder re-registered as a
        # new upload, and deleting again finishes the job.
        assert row["description"] == "the original"
        assert self._delete("my-set") is True
        assert _row(table) is None
        assert _set_files(s3) == []

    def test_an_s3_exception_keeps_the_row_and_does_not_echo_aws_text(self, create_env):
        table, _sqs, _queue_url, s3 = create_env
        _existing_set(table)
        keys = _put_set_files(s3)
        failure = ClientError(
            {
                "Error": {
                    "Code": "AccessDenied",
                    "Message": "arn:aws:iam::123456789012:role/secret-role",
                }
            },
            "DeleteObjects",
        )

        with (
            patch.object(s3, "delete_objects", side_effect=failure),
            pytest.raises(test_set_index.ReportedServerError) as raised,
        ):
            self._delete("my-set")

        assert "arn:" not in str(raised.value)
        assert "a storage request failed" in str(raised.value)
        assert _row(table)["status"] == "FAILED"
        assert _set_files(s3) == sorted(keys)

    def test_a_truncated_listing_without_a_token_is_a_failure(self, create_env):
        table, _sqs, _queue_url, s3 = create_env
        _existing_set(table)
        page = {"Contents": [{"Key": "my-set/input/a.pdf"}], "IsTruncated": True}

        with (
            patch.object(s3, "list_objects_v2", return_value=page),
            pytest.raises(test_set_index.ReportedServerError, match="truncated"),
        ):
            self._delete("my-set")

        assert _row(table)["status"] == "FAILED"

    @pytest.mark.parametrize(
        "status", [s for s in _in_progress_statuses() if s != "QUEUED"]
    )
    def test_a_busy_row_the_reaper_can_never_age_is_still_deletable(
        self, create_env, status
    ):
        # No statusUpdatedAt: written before the stamp existed, so the reaper
        # leaves it alone forever. Refusing it would make the set undeletable.
        table, _sqs, _queue_url, s3 = create_env
        row = {**_existing_set(table), "status": status}
        assert "statusUpdatedAt" not in row
        table.put_item(Item=row)
        _put_set_files(s3)

        test_set_index.get_test_sets()
        assert _row(table)["status"] == status  # the reaper did not move it

        assert self._delete("my-set") is True
        assert _row(table) is None
        assert _set_files(s3) == []

    def test_an_unstamped_queued_row_is_still_refused(self, create_env):
        # QUEUED is aged by createdAt, so it does not need the way through.
        table, _sqs, _queue_url, s3 = create_env
        row = {**_existing_set(table), "status": "QUEUED"}
        table.put_item(Item=row)
        keys = _put_set_files(s3)

        with pytest.raises(ValueError, match="busy \\(QUEUED\\)"):
            self._delete("my-set")

        assert _row(table) == row
        assert _set_files(s3) == sorted(keys)

    def test_a_batch_with_a_failure_and_a_refusal_is_a_server_error(self, create_env):
        # The fault outranks the bad argument, and both are reported.
        table, _sqs, _queue_url, s3 = create_env
        table.put_item(Item=_busy(_existing_set(table), "COPYING"))
        _existing_set(table, "other")
        _put_set_files(s3, "other")
        failure = ClientError({"Error": {"Code": "InternalError"}}, "DeleteObjects")

        with (
            patch.object(s3, "delete_objects", side_effect=failure),
            pytest.raises(test_set_index.ReportedServerError) as raised,
        ):
            self._delete("my-set", "other")

        assert "'other'" in str(raised.value)
        assert "'my-set' is busy" in str(raised.value)

    def test_one_busy_set_does_not_stop_the_others(self, create_env):
        table, _sqs, _queue_url, s3 = create_env
        table.put_item(Item=_busy(_existing_set(table), "GENERATING"))
        _existing_set(table, "other")
        _put_set_files(s3, "other")

        with pytest.raises(ValueError, match="'my-set' is busy"):
            self._delete("my-set", "other")

        assert _row(table)["status"] == "GENERATING"
        assert _row(table, "other") is None
        assert _set_files(s3, "other") == []

    def test_a_row_rewritten_during_the_delete_is_kept(self, create_env):
        # A dataset deployer may reclaim its own id while the files go; deleting
        # its fresh row with ours would leave its folder rowless again.
        table, _sqs, _queue_url, s3 = create_env
        _existing_set(table)
        _put_set_files(s3)
        real_delete = s3.delete_objects

        def deployer_reclaims(**kwargs):
            result = real_delete(**kwargs)
            table.put_item(
                Item={
                    "PK": "testset#my-set",
                    "SK": "metadata",
                    "status": "UPDATING",
                    "source": "huggingface:example",
                }
            )
            return result

        with patch.object(s3, "delete_objects", side_effect=deployer_reclaims):
            assert self._delete("my-set") is True

        assert _row(table)["status"] == "UPDATING"

    def test_getTestSets_does_not_reregister_a_set_being_deleted(self, create_env):
        # The claim is what keeps the scan off the folder while files remain.
        table, _sqs, _queue_url, s3 = create_env
        table.put_item(Item={**_existing_set(table), "status": "DELETING"})
        s3.put_object(Bucket="test-set-bucket", Key="my-set/input/a.pdf", Body=b"x")

        test_set_index.get_test_sets()

        assert _row(table)["description"] == "the original"

    def test_getTestSets_does_not_probe_labels_of_a_set_being_deleted(self, create_env):
        # Reconciliation writes labelState unconditionally; on a set mid-delete
        # that write could recreate a stub row once the delete finishes.
        table, _sqs, _queue_url, s3 = create_env
        table.put_item(Item={**_existing_set(table), "status": "DELETING"})
        s3.put_object(Bucket="test-set-bucket", Key="my-set/input/a.pdf", Body=b"x")
        _existing_set(table, "other")
        s3.put_object(Bucket="test-set-bucket", Key="other/input/a.pdf", Body=b"x")

        test_set_index.get_test_sets()

        # Non-vacuous: the set not being deleted is probed.
        assert "labelProbedFileCount" in _row(table, "other")
        assert "labelProbedFileCount" not in _row(table)

    def test_getTestSets_removes_a_deleting_row_whose_folder_is_gone(self, create_env):
        # A delete that died after its files went and before the row did.
        table, _sqs, _queue_url, _s3 = create_env
        table.put_item(Item={**_existing_set(table), "status": "DELETING"})
        _existing_set(table, "kept")

        test_set_index.get_test_sets()

        assert _row(table) is None


def _stamp_forms(moment):
    """``moment`` (aware, UTC) spelled the way each writer of a test-set row spells it."""
    naive = moment.replace(tzinfo=None)
    return {
        # The resolver and the dataset deployers: utcnow().isoformat() + "Z".
        "utcnow_z": naive.isoformat() + "Z",
        # The extensions: now(timezone.utc).isoformat().replace("+00:00", "Z").
        "aware_z": moment.isoformat().replace("+00:00", "Z"),
        # A folder found in S3: LastModified.isoformat(), and the generator runtime.
        "aware_offset": moment.isoformat(),
        # strftime(...%f) + "Z", as the resolver writes users.
        "strftime_z": moment.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z",
        # Whole seconds, as a stamp with no microseconds renders.
        "seconds_z": moment.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        # The same instant in another zone.
        "other_offset": moment.astimezone(
            timezone(timedelta(hours=5, minutes=30))
        ).isoformat(),
        # No offset at all: a legacy or hand-written row, meant as UTC.
        "naive": naive.isoformat(),
    }


_STAMP_FORM_NAMES = sorted(_stamp_forms(datetime.now(timezone.utc)))


@pytest.mark.unit
class TestOrphanCleanupReadsEveryTimestampForm:
    """getTestSets removes rows whose S3 folder is gone, and one row cannot stop it.

    A FAILED row is removed once its ``createdAt`` is an hour old. That age was a naive
    ``utcnow()`` compared with an aware parse of a ``Z`` stamp, which raises, and the
    raise ended the whole cleanup pass: no orphan on the stack was removed again.
    """

    @staticmethod
    def _orphan(table, test_set_id, status, created_at):
        table.put_item(
            Item={
                **_existing_set(table, test_set_id),
                "status": status,
                "createdAt": created_at,
            }
        )

    @pytest.mark.parametrize("form", _STAMP_FORM_NAMES)
    def test_an_old_failed_orphan_is_removed_and_does_not_stop_the_rest(
        self, create_env, form
    ):
        table, _sqs, _queue_url, _s3 = create_env
        old = datetime.now(timezone.utc) - timedelta(hours=3)
        self._orphan(table, "old-failed", "FAILED", _stamp_forms(old)[form])
        _existing_set(table, "completed-orphan")

        listed = test_set_index.get_test_sets()

        assert _row(table, "old-failed") is None
        assert _row(table, "completed-orphan") is None
        assert {entry["id"] for entry in listed} == set()

    @pytest.mark.parametrize("form", _STAMP_FORM_NAMES)
    def test_a_recent_failed_orphan_is_kept(self, create_env, form):
        # Non-vacuous for the age check: the same forms, inside the hour, stay.
        table, _sqs, _queue_url, _s3 = create_env
        recent = datetime.now(timezone.utc) - timedelta(minutes=10)
        self._orphan(table, "new-failed", "FAILED", _stamp_forms(recent)[form])
        _existing_set(table, "completed-orphan")

        listed = test_set_index.get_test_sets()

        assert _row(table, "new-failed")["status"] == "FAILED"
        assert _row(table, "completed-orphan") is None
        assert [entry["id"] for entry in listed] == ["new-failed"]

    @pytest.mark.parametrize("created_at", ["", "not a date", "2026-13-45T00:00:00Z"])
    def test_a_failed_orphan_of_unknown_age_is_kept_and_the_rest_cleaned(
        self, create_env, created_at
    ):
        table, _sqs, _queue_url, _s3 = create_env
        self._orphan(table, "undated-failed", "FAILED", created_at)
        _existing_set(table, "completed-orphan")

        test_set_index.get_test_sets()

        assert _row(table, "undated-failed")["status"] == "FAILED"
        assert _row(table, "completed-orphan") is None

    def test_a_row_the_check_cannot_read_does_not_stop_the_rest(self, create_env):
        table, _sqs, _queue_url, _s3 = create_env
        old = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
        self._orphan(table, "unreadable", "FAILED", old)
        self._orphan(table, "old-failed", "FAILED", old)
        _existing_set(table, "completed-orphan")
        real_parse = test_set_index._parse_utc_timestamp
        seen = []

        def fail_once(value):
            seen.append(value)
            if len(seen) == 1:
                raise RuntimeError("unreadable row")
            return real_parse(value)

        with patch.object(test_set_index, "_parse_utc_timestamp", fail_once):
            test_set_index.get_test_sets()

        assert len(seen) == 2  # both FAILED rows were examined
        remaining = {
            test_set_id
            for test_set_id in ("unreadable", "old-failed")
            if _row(table, test_set_id) is not None
        }
        assert len(remaining) == 1  # the one that raised is kept, the other removed
        assert _row(table, "completed-orphan") is None

    @pytest.mark.parametrize("status", ["UPDATING", "GENERATING", "COPYING", None])
    def test_an_old_orphan_in_any_other_status_is_kept(self, create_env, status):
        # Only COMPLETED, DELETING and aged FAILED rows are cleanup's to remove.
        table, _sqs, _queue_url, _s3 = create_env
        old = datetime.now(timezone.utc) - timedelta(hours=3)
        self._orphan(table, "busy", status, _stamp_forms(old)["utcnow_z"])
        _existing_set(table, "completed-orphan")

        test_set_index.get_test_sets()

        assert _row(table, "busy") is not None
        assert _row(table, "completed-orphan") is None

    def test_a_set_whose_folder_exists_is_never_removed(self, create_env):
        table, _sqs, _queue_url, s3 = create_env
        old = datetime.now(timezone.utc) - timedelta(hours=3)
        self._orphan(table, "my-set", "FAILED", _stamp_forms(old)["utcnow_z"])
        _put_set_files(s3)

        test_set_index.get_test_sets()

        assert _row(table) is not None


@pytest.mark.unit
class TestTimestampParsing:
    @pytest.mark.parametrize("form", _STAMP_FORM_NAMES)
    def test_every_writer_form_reads_as_the_same_aware_utc_instant(self, form):
        moment = datetime(2026, 3, 4, 5, 6, 7, 891011, tzinfo=timezone.utc)
        expected = moment.replace(microsecond=0) if form == "seconds_z" else moment

        parsed = test_set_index._parse_utc_timestamp(_stamp_forms(moment)[form])

        assert parsed == expected
        assert parsed.utcoffset() == timedelta(0)

    @pytest.mark.parametrize(
        "value",
        [None, "", "garbage", "2026-02-30T00:00:00Z", "9999-12-31T23:00:00-05:00"],
    )
    def test_a_missing_or_unreadable_stamp_is_none(self, value):
        assert test_set_index._parse_utc_timestamp(value) is None

    @pytest.mark.parametrize("value", ["", "garbage", "9999-12-31T23:00:00-05:00"])
    def test_an_unreadable_claim_has_no_age(self, value):
        # None means abandoned: a claim nothing can age would lock its token out.
        assert test_set_index._claim_age_seconds(value) is None

    def test_a_claim_is_aged_from_any_writer_form(self):
        moment = datetime.now(timezone.utc) - timedelta(minutes=30)
        for form, stamp in _stamp_forms(moment).items():
            age = test_set_index._claim_age_seconds(stamp)
            assert 1790 <= age <= 1900, form

    def test_the_reaper_survives_a_stamp_past_the_end_of_time(self):
        items = [
            {
                "id": "ts1",
                "status": "GENERATING",
                "statusUpdatedAt": "9999-12-31T23:00:00-05:00",
            }
        ]
        with patch.object(test_set_index.boto3, "resource") as resource:
            test_set_index._reap_abandoned_test_sets(items)

        assert items[0]["status"] == "GENERATING"
        resource.assert_not_called()

    def test_the_reaper_ages_a_stamp_with_no_offset(self):
        # Aware now minus a naive parse raises; the reaper runs inside getTestSets.
        stamp = (datetime.now(timezone.utc) - timedelta(hours=30)).replace(tzinfo=None)
        items = [
            {"id": "ts1", "status": "GENERATING", "statusUpdatedAt": stamp.isoformat()}
        ]
        table = MagicMock()
        with (
            patch.object(test_set_index.boto3, "resource") as resource,
            patch.dict(os.environ, {"TRACKING_TABLE": "t"}),
        ):
            resource.return_value.Table.return_value = table
            test_set_index._reap_abandoned_test_sets(items)

        assert items[0]["status"] == "FAILED"
        table.update_item.assert_called_once()


# Cutoffs the copier's matcher cannot read: a date in the wrong order, a word, a
# time with no date, and a number where a string belongs. Each is checked against
# find_matching_files itself below, so the list cannot hold one the copier accepts.
_UNREADABLE_CUTOFFS = ["09/01/2026", "yesterday", "12:00", 1756684800]
# What the UI sends (Date.toISOString), and the no-offset form the matcher reads as UTC.
_READABLE_CUTOFFS = ["2026-09-01T00:00:00.000Z", "2026-09-01T00:00:00"]


@pytest.mark.unit
class TestAnUnreadableCutoffIsRefusedAtTheApi:
    """addTestSet and addDocumentsToTestSet refuse a modifiedAfter the copier
    cannot parse, before any row is written or claimed and before a copy is
    queued. They used to queue it, so the set went QUEUED or UPDATING and then
    FAILED in the copier with nothing to say the cutoff was the cause."""

    @pytest.mark.parametrize("cutoff", _UNREADABLE_CUTOFFS)
    def test_the_matcher_itself_refuses_each_value(self, create_env, cutoff):
        _table, _sqs, _queue_url, s3 = create_env
        import idp_common.s3 as s3_module

        # The module's client is a process-wide singleton another test may have
        # built outside moto, so this one is handed the fixture's.
        with (
            patch.object(s3_module, "get_s3_client", return_value=s3),
            pytest.raises((ValueError, AttributeError)),
        ):
            s3_module.find_matching_files(
                "test-set-bucket", "x/*", modified_after=cutoff
            )

    @pytest.mark.parametrize("cutoff", _UNREADABLE_CUTOFFS)
    def test_a_create_is_refused_and_writes_nothing(self, create_env, cutoff):
        table, sqs, queue_url, _s3 = create_env
        with pytest.raises(ValueError, match="modifiedAfter"):
            test_set_index.add_test_set(
                {
                    "name": "New Set",
                    "filePattern": "x/*",
                    "fileCount": 1,
                    "bucketType": "input",
                    "modifiedAfter": cutoff,
                }
            )
        assert _row(table, "new-set") is None
        assert _queued_messages(sqs, queue_url) == []

    @pytest.mark.parametrize("cutoff", _UNREADABLE_CUTOFFS)
    def test_an_append_is_refused_and_leaves_the_set_completed(
        self, create_env, cutoff
    ):
        table, sqs, queue_url, _s3 = create_env
        original = _existing_set(table)
        with pytest.raises(ValueError, match="modifiedAfter"):
            test_set_index.add_documents_to_test_set(
                {
                    "testSetId": "my-set",
                    "filePattern": "x/*",
                    "bucketType": "input",
                    "fileCount": 1,
                    "modifiedAfter": cutoff,
                }
            )
        assert _row(table) == original
        assert _queued_messages(sqs, queue_url) == []

    def test_the_refusal_is_a_bad_request_through_the_handler(self, create_env):
        with pytest.raises(ValueError, match="not an ISO 8601"):
            test_set_index.handler(
                {
                    "info": {"fieldName": "addTestSet"},
                    "arguments": {
                        "name": "New Set",
                        "filePattern": "x/*",
                        "fileCount": 1,
                        "bucketType": "input",
                        "modifiedAfter": "yesterday",
                    },
                },
                {},
            )

    @pytest.mark.parametrize("cutoff", ["", None])
    def test_an_empty_cutoff_still_means_no_cutoff(self, create_env, cutoff):
        """The UI's "any time" choice sends no cutoff; an empty one is the same."""
        table, sqs, queue_url, _s3 = create_env
        test_set_index.add_test_set(
            {
                "name": "New Set",
                "filePattern": "x/*",
                "fileCount": 1,
                "bucketType": "input",
                "modifiedAfter": cutoff,
            }
        )
        (message,) = _queued_messages(sqs, queue_url)
        assert "modifiedAfter" not in json.loads(message["Body"])
        assert _row(table, "new-set")["status"] == "QUEUED"

    @pytest.mark.parametrize("cutoff", _READABLE_CUTOFFS)
    def test_a_readable_cutoff_is_queued_unchanged(self, create_env, cutoff):
        table, sqs, queue_url, s3 = create_env
        import idp_common.s3 as s3_module

        # Written now, so after every cutoff above: the matcher reads the value
        # and keeps the object.
        s3.put_object(Bucket="test-set-bucket", Key="x/a.pdf", Body=b"%PDF")
        with patch.object(s3_module, "get_s3_client", return_value=s3):
            matched = s3_module.find_matching_files("test-set-bucket", "x/*", cutoff)
        assert matched == ["x/a.pdf"]
        _existing_set(table)
        test_set_index.add_test_set(
            {
                "name": "New Set",
                "filePattern": "x/*",
                "fileCount": 1,
                "bucketType": "input",
                "modifiedAfter": cutoff,
            }
        )
        test_set_index.add_documents_to_test_set(
            {
                "testSetId": "my-set",
                "filePattern": "x/*",
                "bucketType": "input",
                "fileCount": 1,
                "modifiedAfter": cutoff,
            }
        )
        bodies = [json.loads(m["Body"]) for m in _queued_messages(sqs, queue_url)]
        assert [b["modifiedAfter"] for b in bodies] == [cutoff, cutoff]
        assert _row(table, "new-set")["status"] == "QUEUED"
        assert _row(table)["status"] == "UPDATING"


@pytest.mark.unit
class TestAppendingRefusesASetThatIsNoLongerCompleted:
    """Both append paths read COMPLETED and then write UPDATING; the write is
    conditional so a delete that claimed the set in between keeps it."""

    def _stale_read(self, table):
        row = _row(table)
        return {**row, "status": "COMPLETED"}

    def test_add_documents_is_refused(self, create_env):
        table, _sqs, queue_url, _s3 = create_env
        table.put_item(Item={**_existing_set(table), "status": "DELETING"})
        stale = self._stale_read(table)

        with (
            patch.object(test_set_index.db_client, "get_item", return_value=stale),
            pytest.raises(ValueError, match="no longer in COMPLETED"),
        ):
            test_set_index.add_documents_to_test_set(
                {"testSetId": "my-set", "filePattern": "x/*", "bucketType": "input"}
            )

        assert _row(table)["status"] == "DELETING"
        assert _queued_messages(_sqs, queue_url) == []

    def test_add_documents_from_upload_is_refused(self, create_env):
        table, _sqs, _queue_url, _s3 = create_env
        table.put_item(Item={**_existing_set(table), "status": "DELETING"})
        stale = self._stale_read(table)

        with (
            patch.object(test_set_index.db_client, "get_item", return_value=stale),
            pytest.raises(ValueError, match="no longer in COMPLETED"),
        ):
            test_set_index.add_documents_to_test_set_from_upload(
                {"input": {"testSetId": "my-set", "fileName": "more.zip"}}
            )

        assert _row(table)["status"] == "DELETING"

    def test_a_completed_set_still_moves_to_updating(self, create_env):
        table, _sqs, _queue_url, _s3 = create_env
        _existing_set(table)

        test_set_index.add_documents_to_test_set_from_upload(
            {"input": {"testSetId": "my-set", "fileName": "more.zip"}}
        )

        assert _row(table)["status"] == "UPDATING"


@pytest.mark.unit
def test_every_in_progress_status_can_be_aged_out():
    # Deletion refuses these, so one the reaper cannot fail would leave a set whose
    # job died undeletable for good.
    statuses = set(_in_progress_statuses())
    assert statuses <= set(test_set_index.STALE_STATUS_HOURS)


@pytest.mark.unit
class TestPatternImportIsAdminOnly:
    """Matching a pattern searches a whole bucket, so Authors cannot do it.

    An Author probing patterns would learn which documents exist — including
    ones the document list hides from a profile-scoped account — and an import
    copies them with their baselines. Authors keep zip upload, generation and
    empty sets.
    """

    def _event(self, field, groups):
        return {
            "info": {"fieldName": field},
            "arguments": {"filePattern": "**", "bucketType": "input"},
            "identity": {
                "claims": {"cognito:groups": groups, "email": "u@example.com"}
            },
        }

    @pytest.mark.parametrize(
        "field", ["listBucketFiles", "addTestSet", "addDocumentsToTestSet"]
    )
    def test_author_is_refused(self, field):
        with (
            patch.object(test_set_index, "find_matching_files") as find,
            patch.object(test_set_index.db_client, "put_item") as put,
            patch.object(test_set_index.db_client, "get_item") as get,
        ):
            with pytest.raises(Exception, match="requires Admin group"):
                test_set_index.handler(self._event(field, ["Author"]), {})
        find.assert_not_called()
        put.assert_not_called()
        get.assert_not_called()

    @patch.dict(os.environ, {"INPUT_BUCKET": "input-bucket"})
    def test_admin_passes(self):
        with patch.object(
            test_set_index, "find_matching_files", return_value=["a.pdf"]
        ):
            assert test_set_index.handler(
                self._event("listBucketFiles", ["Admin"]), {}
            ) == ["a.pdf"]

    @pytest.mark.parametrize(
        "field",
        [
            "addTestSetFromUpload",
            "addDocumentsToTestSetFromUpload",
            "addDocumentsToTestSetByKey",
            "createEmptyTestSet",
        ],
    )
    def test_authors_keep_the_other_ways_of_adding_documents(self, field):
        # Reaching the handler body (and failing on the fake arguments there) is
        # the point: the group gate let the Author through.
        with pytest.raises(Exception) as excinfo:
            test_set_index.handler(self._event(field, ["Author"]), {})
        assert "requires Admin" not in str(excinfo.value)


@pytest.mark.unit
def test_publish_snapshot_records_the_drafting_configuration(publish_table):
    """#759: the snapshot's configVersion used to read the never-written
    boundConfigVersion and so was always null."""
    _seed_test_set(publish_table, "ts1", fileCount=3, labelJobId="job-a")
    publish_table.put_item(
        Item={"PK": "testrun#job-a", "SK": "metadata", "ConfigVersion": "prof-A"}
    )
    test_set_index.publish_test_set_version({"input": {"testSetId": "ts1"}})
    written = publish_table.get_item(Key={"PK": "testset#ts1", "SK": "version#000001"})[
        "Item"
    ]
    assert written["configVersion"] == "prof-A"


@pytest.mark.unit
class TestAddDocumentsToTestSetByKey:
    """Selected Document List rows are appended by exact key, unlabeled ones too."""

    def _completed_set(self):
        return {
            "id": "my-set",
            "name": "My Set",
            "status": "COMPLETED",
            "fileCount": 3,
            "createdAt": "2026-09-01T00:00:00Z",
        }

    @staticmethod
    def _rows(keys, status="COMPLETED", config_version="lending"):
        return [
            {
                "PK": f"doc#{k}",
                "SK": "none",
                "ObjectKey": k,
                "ObjectStatus": status,
                "ConfigVersion": config_version,
            }
            for k in keys
        ]

    def _run(self, args, item=None, rows=None, event=None):
        table = Mock()
        sqs = Mock()
        if rows is None:
            rows = self._rows(args.get("objectKeys") or [])
        with (
            patch.object(
                test_set_index.db_client,
                "get_item",
                return_value=item if item is not None else self._completed_set(),
            ),
            patch.object(
                test_set_index.db_client, "batch_get_items", return_value=rows
            ),
            patch.object(test_set_index.boto3, "resource") as resource,
            patch.object(test_set_index.boto3, "client", return_value=sqs),
            patch.dict(
                os.environ,
                {
                    "TRACKING_TABLE": "tracking",
                    "TEST_SET_COPY_QUEUE_URL": "https://sqs/queue",
                },
            ),
        ):
            resource.return_value.Table.return_value = table
            result = test_set_index.add_documents_to_test_set_by_key(args, event)
        return result, table, sqs

    def test_queues_the_keys_and_marks_the_set_updating(self):
        result, table, sqs = self._run(
            {"testSetId": "my-set", "objectKeys": ["a.pdf", "folder/b.pdf"]}
        )

        body = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])
        assert body == {
            "testSetId": "my-set",
            "objectKeys": ["a.pdf", "folder/b.pdf"],
            "bucketType": "input",
            "trackingTable": "tracking",
            "mode": "append",
        }
        assert "filePattern" not in body

        update = table.update_item.call_args.kwargs
        assert update["ExpressionAttributeValues"][":status"] == "UPDATING"
        assert "statusUpdatedAt" in update["UpdateExpression"]
        assert result["status"] == "UPDATING"
        assert result["id"] == "my-set"
        assert result["fileCount"] == 3

    def test_duplicate_and_padded_keys_collapse(self):
        _, _, sqs = self._run(
            {"testSetId": "my-set", "objectKeys": [" a.pdf", "a.pdf", "b.pdf "]},
            rows=self._rows(["a.pdf", "b.pdf"]),
        )
        body = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])
        assert body["objectKeys"] == ["a.pdf", "b.pdf"]

    @pytest.mark.parametrize(
        "keys",
        [[], None, [""], ["   "], [42], ["/abs.pdf"], ["dir/"], ["a/../b.pdf"]],
    )
    def test_rejects_malformed_key_lists_before_touching_the_set(self, keys):
        with (
            patch.object(test_set_index.db_client, "get_item") as get,
            patch.object(test_set_index.boto3, "client") as client,
        ):
            with pytest.raises(ValueError):
                test_set_index.add_documents_to_test_set_by_key(
                    {"testSetId": "my-set", "objectKeys": keys}
                )
        get.assert_not_called()
        client.assert_not_called()

    def test_caps_the_number_of_keys(self):
        keys = [f"{i}.pdf" for i in range(test_set_index.MAX_KEYS_PER_ADD + 1)]
        with pytest.raises(ValueError, match="At most"):
            test_set_index.add_documents_to_test_set_by_key(
                {"testSetId": "my-set", "objectKeys": keys}
            )

    def test_refuses_a_set_that_is_not_completed(self):
        item = self._completed_set()
        item["status"] = "UPDATING"
        with pytest.raises(Exception, match="not in COMPLETED status"):
            self._run({"testSetId": "my-set", "objectKeys": ["a.pdf"]}, item=item)

    def test_refuses_a_missing_set(self):
        with pytest.raises(test_set_index.ResourceNotFound, match="not found"):
            self._run({"testSetId": "nope", "objectKeys": ["a.pdf"]}, item={})

    @staticmethod
    def _event(groups, email="author@example.com"):
        return {
            "identity": {
                "claims": {
                    "cognito:groups": groups,
                    "email": email,
                    "sub": "sub-1",
                }
            }
        }

    def _scoped(self, scope):
        return patch.object(
            test_set_index, "resolve_allowed_config_versions", return_value=scope
        )

    def test_a_scoped_author_can_add_documents_inside_their_scope(self):
        with self._scoped(["lending*"]):
            result, _, sqs = self._run(
                {"testSetId": "my-set", "objectKeys": ["a.pdf"]},
                rows=self._rows(["a.pdf"], config_version="lending-v2"),
                event=self._event(["Author"]),
            )
        assert result["status"] == "UPDATING"
        sqs.send_message.assert_called_once()

    @pytest.mark.parametrize(
        "rows",
        [
            pytest.param(
                lambda s: s._rows(["a.pdf"], config_version="payroll"),
                id="outside-scope",
            ),
            pytest.param(
                lambda s: [
                    {**s._rows(["a.pdf"])[0], "ConfigVersion": None},
                ],
                id="no-profile-name",
            ),
            pytest.param(lambda s: [], id="no-tracking-row"),
            pytest.param(
                lambda s: s._rows(["a.pdf"], status="RUNNING"), id="not-completed"
            ),
        ],
    )
    def test_a_scoped_author_is_refused_with_one_message_that_names_nothing(self, rows):
        with self._scoped(["lending"]):
            with pytest.raises(PermissionError) as excinfo:
                self._run(
                    {"testSetId": "my-set", "objectKeys": ["a.pdf"]},
                    rows=rows(self),
                    event=self._event(["Author"]),
                )
        assert str(excinfo.value) == test_set_index._SELECTION_REFUSED
        assert "a.pdf" not in str(excinfo.value)

    def test_the_refusal_happens_before_the_set_is_touched(self):
        with (
            self._scoped(["lending"]),
            patch.object(
                test_set_index.db_client,
                "batch_get_items",
                return_value=self._rows(["a.pdf"], config_version="payroll"),
            ),
            patch.object(test_set_index.db_client, "get_item") as get,
            patch.object(test_set_index.boto3, "client") as client,
        ):
            with pytest.raises(PermissionError):
                test_set_index.add_documents_to_test_set_by_key(
                    {"testSetId": "my-set", "objectKeys": ["a.pdf"]},
                    self._event(["Author"]),
                )
        get.assert_not_called()
        client.assert_not_called()

    def test_an_unfinished_document_is_refused_even_for_an_admin(self):
        with pytest.raises(PermissionError):
            self._run(
                {"testSetId": "my-set", "objectKeys": ["a.pdf"]},
                rows=self._rows(["a.pdf"], status="RUNNING"),
                event=self._event(["Admin"]),
            )

    def test_an_admin_is_never_looked_up(self):
        with patch.object(test_set_index, "resolve_allowed_config_versions") as lookup:
            self._run(
                {"testSetId": "my-set", "objectKeys": ["a.pdf"]},
                rows=self._rows(["a.pdf"], config_version="anything"),
                event=self._event(["Admin"]),
            )
        lookup.assert_not_called()

    def test_a_scope_that_cannot_be_resolved_is_refused(self):
        with patch.object(
            test_set_index,
            "resolve_allowed_config_versions",
            side_effect=test_set_index.ScopeLookupError("no table"),
        ):
            with pytest.raises(PermissionError, match="could not be verified"):
                self._run(
                    {"testSetId": "my-set", "objectKeys": ["a.pdf"]},
                    event=self._event(["Author"]),
                )

    def test_an_unscoped_author_is_not_restricted(self):
        with self._scoped(None):
            result, _, _ = self._run(
                {"testSetId": "my-set", "objectKeys": ["a.pdf"]},
                rows=self._rows(["a.pdf"], config_version="anything"),
                event=self._event(["Author"]),
            )
        assert result["status"] == "UPDATING"

    def test_the_handler_passes_the_caller_identity_through(self):
        event = {
            "info": {"fieldName": "addDocumentsToTestSetByKey"},
            "arguments": {"testSetId": "my-set", "objectKeys": ["a.pdf"]},
            **self._event(["Author"]),
        }
        with patch.object(
            test_set_index, "add_documents_to_test_set_by_key", return_value={}
        ) as op:
            test_set_index.handler(event, {})
        assert op.call_args.args[1] is event

    def test_pattern_append_still_sends_the_pattern_message(self):
        table = Mock()
        sqs = Mock()
        with (
            patch.object(
                test_set_index.db_client, "get_item", return_value=self._completed_set()
            ),
            patch.object(test_set_index.boto3, "resource") as resource,
            patch.object(test_set_index.boto3, "client", return_value=sqs),
            patch.dict(
                os.environ,
                {
                    "TRACKING_TABLE": "tracking",
                    "TEST_SET_COPY_QUEUE_URL": "https://sqs/queue",
                },
            ),
        ):
            resource.return_value.Table.return_value = table
            result = test_set_index.add_documents_to_test_set(
                {
                    "testSetId": "my-set",
                    "filePattern": "*.pdf",
                    "bucketType": "input",
                    "fileCount": 2,
                    "modifiedAfter": "2026-09-01T00:00:00Z",
                }
            )
        body = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])
        assert body["filePattern"] == "*.pdf"
        assert body["modifiedAfter"] == "2026-09-01T00:00:00Z"
        assert "objectKeys" not in body
        assert result["status"] == "UPDATING"


class TestResolverPathsKeyLikeTheStoredCurve:
    """#1066: the resolver's field paths use ``curve_store``'s list-index rule.

    Every case here is one where a length-keyed index rule (``prefix if
    len(node) == 1 else f"{prefix}[{index}]"``) and a depth-keyed one give
    **different** answers. A suite that only used multi-element lists would pass
    against either and prove nothing, so each test below names a single-element
    list or a multi-element outer wrapper.
    """

    def test_a_one_row_table_keys_its_index_like_the_curve_does(self):
        """The shape that moved. A one-row table is indexed, same as a two-row one.

        Under a length-keyed rule the single row lost its index, so the same field
        keyed ``Transactions.Amount`` on a one-row document and
        ``Transactions[0].Amount`` on a two-row one — a key that depends on the data.
        """
        one_row = [{"Transactions": [{"Amount": {"confidence": 0.9}}]}]
        assert test_set_index._walk_confidence_named(one_row) == [
            (0.9, None, "Transactions[0].Amount")
        ]
        assert test_set_index._absent_field_paths(
            {"Transactions": [{"Amount": None}]}
        ) == {"Transactions[0].Amount"}

    def test_the_paths_are_the_same_strings_curve_store_produces(self):
        """The unification claim itself, on the single-element shape that moved.

        ``flatten_confidences`` and ``flatten_values`` are what a stored confidence
        curve is keyed by, so a path that differs from theirs silently fails to join.
        """
        from idp_common.evaluation import flatten_confidences, flatten_values

        explainability = [
            {
                "Transactions": [{"Amount": {"confidence": 0.9}}],
                "Holder": {"City": {"confidence": 0.7}},
            }
        ]
        inference = {
            "Transactions": [{"Amount": "-44.00"}],
            "Holder": {"City": "Seattle"},
        }
        resolver_paths = {
            name
            for _c, _t, name in test_set_index._walk_confidence_named(explainability)
        }
        assert resolver_paths == set(flatten_confidences(explainability))
        assert resolver_paths == {"Transactions[0].Amount", "Holder.City"}
        # The value side keys identically, which is what makes the two joinable.
        assert set(flatten_values(inference)) == resolver_paths

    def test_a_multi_element_outer_wrapper_still_adds_no_path_level(self):
        """The wrapper is un-indexed because it is the outermost list, not because
        it holds one element.

        ``explainability_info`` is written as a one-element list today, and a
        length-keyed rule got the un-indexed answer only from that. Should a payload
        ever carry two, that rule prefixes every path with ``[0]`` / ``[1]`` while
        ``_absent_field_paths`` walks a plain ``inference_result`` dict and produces
        no such prefix — so the intersection matches nothing and absent-field
        exclusion silently switches off for the whole document.
        """
        two_element_wrapper = [
            {"name": {"confidence": 0.95}},
            {"other": {"confidence": 0.1}},
        ]
        assert {
            name
            for _c, _t, name in test_set_index._walk_confidence_named(
                two_element_wrapper
            )
        } == {"name", "other"}
        # And exclusion still works through it.
        assert (
            test_set_index._min_confidence(two_element_wrapper, {"other": None}) == 0.95
        )

    def test_exclusion_still_lines_up_on_a_one_row_table(self):
        """Both sides moved together, so the intersection is unaffected.

        This is the migration risk the change carries: ``_min_confidence`` and
        ``_alert_counts`` exclude absent fields by intersecting two path sets, and a
        one-row table is exactly the shape whose keys changed. An off-by-one would
        stop excluding absent fields, inflating the alert count and the review
        estimate on short documents.
        """
        explainability = [
            {
                "Transactions": [
                    {
                        "Description": {"confidence": 0.0, "confidence_threshold": 0.8},
                        "Amount": {"confidence": 0.99, "confidence_threshold": 0.8},
                    }
                ]
            }
        ]
        inference = {"Transactions": [{"Description": None, "Amount": "-44.00"}]}
        assert test_set_index._min_confidence(explainability, inference) == 0.99
        assert test_set_index._alert_counts(explainability, inference) == (0, 1)

    def test_a_null_row_marks_the_row_absent_not_the_whole_list(self):
        """A list-level score against null rows is NOT excluded, at any list length.

        The exclusion answer no longer depends on how many rows the list holds: a
        length-keyed rule put the single null row's absence at ``rows``, which
        matched the list-level confidence and excluded it, while the same payload
        with two null rows produced ``rows[0]``/``rows[1]`` and excluded nothing.
        Keying by depth gives the two-row answer in both cases. An *empty* list is
        still absent at its own path — that is a different observation, and the case
        ``flatten_values`` cannot report.
        """
        explainability = [{"rows": {"confidence": 0.0}, "name": {"confidence": 0.95}}]
        one_null_row = {"rows": [None], "name": "Acme"}
        two_null_rows = {"rows": [None, None], "name": "Acme"}
        assert test_set_index._absent_field_paths(one_null_row) == {"rows[0]"}
        assert test_set_index._min_confidence(explainability, one_null_row) == 0.0
        assert test_set_index._min_confidence(
            explainability, two_null_rows
        ) == test_set_index._min_confidence(explainability, one_null_row)
        # An empty list, by contrast, is absent at its own path and IS excluded.
        assert test_set_index._absent_field_paths({"rows": []}) == {"rows"}
        assert (
            test_set_index._min_confidence(explainability, {"rows": [], "name": "Acme"})
            == 0.95
        )

    def test_the_resolver_holds_no_second_copy_of_the_index_rule(self):
        """The rule has one implementation, imported rather than restated.

        A reintroduced private helper would pass every behavioural test above on the
        day it was written and drift afterwards, which is how the first copy
        survived.
        """
        source = pathlib.Path(test_set_index.__file__).read_text(encoding="utf-8")
        assert "len(node) == 1" not in source
        assert "def _list_item_path" not in source
        assert "def _field_path" not in source
        assert (
            test_set_index.list_child_path
            is importlib.import_module(
                "idp_common.evaluation.curve_store"
            ).list_child_path
        )


class TestDocumentSearchCoversTheWholeSet:
    """`search` on getTestSetDocuments is answered about the set, not about a page.

    The documents table is paginated server-side at 50 rows, with an opaque S3
    continuation token, so the browser holds one page and nothing else. Its search
    box used to filter that page, which answers a question about 50 documents in
    the voice of a question about the set: a document two pages along came back as
    "no results" (#1323). These tests pin the properties that distinguish the two,
    because every one of them is satisfied by a page-scoped filter on a set that
    happens to fit in one page — which is the only size most tests use.
    """

    def _seed(self, table, s3, names, **extra):
        _seed_test_set(table, "ts1", fileCount=len(names), **extra)
        for name in names:
            s3.put_object(Bucket="test-set-bucket", Key=f"ts1/input/{name}", Body=b"x")

    def test_a_match_beyond_the_first_page_is_found(self, labeling_env):
        """The reported bug. The match sits on page 3 at this limit, so a filter
        over the rows a caller already holds returns nothing for it."""
        table, s3 = labeling_env
        names = [f"doc{i:03d}.pdf" for i in range(100)] + ["needle-statement.pdf"]
        self._seed(table, s3, names)

        page = test_set_index.get_test_set_documents(
            {"testSetId": "ts1", "limit": 50, "search": "needle"}
        )

        assert [d["objectKey"] for d in page["documents"]] == ["needle-statement.pdf"]
        assert page["matchCount"] == 1
        assert page["nextToken"] is None, "one match is one page of matches"

    def test_the_match_count_describes_the_set_not_the_page(self, labeling_env):
        """The count a search box shows has to be the set's, or it reads as
        "this is everything that matches" while meaning "this page"."""
        table, s3 = labeling_env
        self._seed(table, s3, [f"statement-{i:03d}.pdf" for i in range(70)])

        page = test_set_index.get_test_set_documents(
            {"testSetId": "ts1", "limit": 50, "search": "statement"}
        )

        assert len(page["documents"]) == 50, "the page is still a page"
        assert page["matchCount"] == 70, "but the count is the set's"
        assert page["totalCount"] == 70, "and totalCount still means the set"

    def test_paging_runs_over_the_matches_and_covers_every_one(self, labeling_env):
        """Search precedes pagination: page 2 is matches 51-70, not documents 51-70.

        Pinned by walking the pages and asserting the union is exactly the match
        set, with no key returned twice. A continuation token would resume at a
        1000-key LIST boundary instead and silently drop matches inside a page it
        had already read past.
        """
        table, s3 = labeling_env
        names = [f"statement-{i:03d}.pdf" for i in range(70)]
        self._seed(table, s3, names + ["unrelated.txt"])

        seen = []
        token = None
        for _ in range(5):  # bounded, so a looping token fails rather than hangs
            page = test_set_index.get_test_set_documents(
                {
                    "testSetId": "ts1",
                    "limit": 50,
                    "search": "statement",
                    "nextToken": token,
                }
            )
            seen.extend(d["objectKey"] for d in page["documents"])
            token = page["nextToken"]
            if not token:
                break

        assert token is None, "paging terminated"
        assert sorted(seen) == sorted(names)
        assert len(seen) == len(set(seen)), "no document returned on two pages"

    def test_the_search_is_case_insensitive_and_matches_mid_name(self, labeling_env):
        """Same semantics the client-side filter had, so the fix does not also
        change what counts as a match: lowercased substring, not a prefix."""
        table, s3 = labeling_env
        self._seed(table, s3, ["Q3-BankStatement-2024.pdf", "invoice.pdf"])

        page = test_set_index.get_test_set_documents(
            {"testSetId": "ts1", "search": "bankstatement"}
        )

        assert [d["objectKey"] for d in page["documents"]] == [
            "Q3-BankStatement-2024.pdf"
        ]

    def test_a_search_matching_nothing_is_distinguishable_from_no_search(
        self, labeling_env
    ):
        """`matchCount` is None without a search and 0 for a search that missed.

        A caller that cannot tell these apart has to choose between captioning an
        unsearched table "0 matching" and captioning an empty result with the set's
        size.
        """
        table, s3 = labeling_env
        self._seed(table, s3, ["a.pdf", "b.pdf"])

        missed = test_set_index.get_test_set_documents(
            {"testSetId": "ts1", "search": "zzz"}
        )
        assert missed["documents"] == []
        assert missed["matchCount"] == 0

        unsearched = test_set_index.get_test_set_documents({"testSetId": "ts1"})
        assert len(unsearched["documents"]) == 2
        assert unsearched["matchCount"] is None
        assert unsearched["searchTruncated"] is None

    def test_a_blank_search_is_not_a_search(self, labeling_env):
        """Whitespace is what the box holds between a cleared search and a new one.
        Treating it as a match-everything search would make `matchCount` claim a
        count the scan budget cannot promise on a large set."""
        table, s3 = labeling_env
        self._seed(table, s3, ["a.pdf", "b.pdf"])

        page = test_set_index.get_test_set_documents(
            {"testSetId": "ts1", "search": "   "}
        )

        assert len(page["documents"]) == 2
        assert page["matchCount"] is None

    def test_an_exact_object_key_still_wins_over_a_search(self, labeling_env):
        """objectKey is the deep-link path and the narrower of the two. It also
        uses the S3 Prefix, so letting a search override it would turn a one-key
        lookup into a scan of the set."""
        table, s3 = labeling_env
        self._seed(table, s3, ["a.pdf", "ab.pdf"])

        page = test_set_index.get_test_set_documents(
            {"testSetId": "ts1", "objectKey": "a.pdf", "search": "ab"}
        )

        assert [d["objectKey"] for d in page["documents"]] == ["a.pdf"]
        assert page["matchCount"] is None

    def test_sections_and_label_state_are_attached_to_a_searched_page(
        self, labeling_env
    ):
        """A searched page is a page: it goes through the same hydration, so the
        columns that need baseline reads are populated. A search path that skipped
        it would show every matched row as unlabeled."""
        table, s3 = labeling_env
        self._seed(table, s3, ["statement.pdf"])
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/statement.pdf/sections/1/result.json",
            Body=json.dumps(
                {
                    "labelSource": "reviewed-human",
                    "document_class": {"type": "BankStatement"},
                    "inference_result": {"f": "v"},
                }
            ).encode(),
        )

        page = test_set_index.get_test_set_documents(
            {"testSetId": "ts1", "search": "statement"}
        )

        doc = page["documents"][0]
        assert [s["sectionId"] for s in doc["sections"]] == ["1"]
        assert doc["sections"][0]["documentClass"] == "BankStatement"
        assert doc["labelSource"] == "reviewed-human"

    def test_only_the_requested_page_is_hydrated(self, labeling_env):
        """The expensive part of this listing is one S3 GET per section per
        document (``_attach_label_metadata``), and a whole-set search must not make
        it whole-set work. Counting matches is a LIST-only walk; reading them is
        not, so the GETs stay proportional to `limit`.
        """
        table, s3 = labeling_env
        names = [f"statement-{i:03d}.pdf" for i in range(60)]
        self._seed(table, s3, names)
        for name in names:
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/{name}/sections/1/result.json",
                Body=json.dumps({"labelSource": "draft-machine"}).encode(),
            )

        with patch.object(
            test_set_index,
            "_attach_label_metadata",
            wraps=test_set_index._attach_label_metadata,
        ) as hydrate:
            page = test_set_index.get_test_set_documents(
                {"testSetId": "ts1", "limit": 10, "search": "statement"}
            )

        assert page["matchCount"] == 60, "all 60 counted"
        hydrated = hydrate.call_args[0][1]
        assert len(hydrated) == 10, "but only the page read"

    def test_a_token_that_is_not_a_search_offset_is_refused_by_a_search(
        self, labeling_env
    ):
        """A search will only page on a token a search minted.

        The two kinds are not interchangeable: one is an offset into a match list,
        the other an S3 continuation token. Anything that is not an offset is
        refused rather than parsed hopefully, because `int()` on a continuation
        token raises where the caller cannot see it. The reverse direction — a
        search offset replayed with no search — is
        `test_a_search_token_is_refused_when_the_search_is_gone`.
        """
        table, s3 = labeling_env
        self._seed(table, s3, ["a.pdf"])

        with pytest.raises(Exception, match="Invalid pagination token"):
            test_set_index.get_test_set_documents(
                {"testSetId": "ts1", "search": "a", "nextToken": "not-an-offset"}
            )

    def test_the_scan_budget_reports_itself_rather_than_overstating_the_count(
        self, labeling_env, monkeypatch
    ):
        """Past the budget the page is still right, and the count becomes a floor.

        The honest failure for an unbounded scan is a Lambda timeout, which tells
        the user nothing. `searchTruncated` is what lets the caller say "N+" and
        ask for a narrower search instead of reporting a lower bound as a total.
        The budget and the LIST page size are lowered here rather than seeding
        50,000 objects.
        """
        table, s3 = labeling_env
        self._seed(table, s3, [f"statement-{i:03d}.pdf" for i in range(20)])
        monkeypatch.setattr(test_set_index, "_SEARCH_SCAN_KEY_BUDGET", 5)
        monkeypatch.setattr(test_set_index, "_SEARCH_SCAN_PAGE_SIZE", 5)

        page = test_set_index.get_test_set_documents(
            {"testSetId": "ts1", "limit": 50, "search": "statement"}
        )

        assert page["searchTruncated"] is True
        assert page["matchCount"] < 20, "a floor, not the set's count"
        assert page["nextToken"] is None, (
            "and no next page, because the 5 matches found do not exceed this "
            "page's end (offset 0 + limit 50) — not because the scan was cut "
            "short. A truncated search WITH more matches than `limit` does hand "
            "out a token, and paging it is correct: `match_count > end` is "
            "evaluated against the matches the scan actually reached, so every "
            "page it offers is one it can serve"
        )

    def test_reaching_the_budget_on_the_last_page_is_not_truncation(
        self, labeling_env, monkeypatch
    ):
        """Spending the whole budget is not the same as leaving keys unread.

        A scan that exhausts the prefix on the same page it reaches the budget is
        complete: S3 reports `IsTruncated` false, so the count is exact rather than
        a floor. Captioning it "20+" would state a lower bound where an exact count
        is known, and would tell the user to narrow a search that already saw the
        whole set. Every set small enough to list in one call takes this path.
        """
        table, s3 = labeling_env
        self._seed(table, s3, [f"statement-{i:02d}.pdf" for i in range(20)])
        monkeypatch.setattr(test_set_index, "_SEARCH_SCAN_KEY_BUDGET", 20)
        monkeypatch.setattr(test_set_index, "_SEARCH_SCAN_PAGE_SIZE", 20)

        page = test_set_index.get_test_set_documents(
            {"testSetId": "ts1", "limit": 50, "search": "statement"}
        )

        assert page["searchTruncated"] is False
        assert page["matchCount"] == 20

    def test_a_search_token_is_refused_when_the_search_is_gone(self, labeling_env):
        """The other direction of the same confusion, and the reachable one.

        An offset into a match list means nothing without the search that produced
        it. Handed to S3 as a continuation token it comes back as an opaque
        InvalidArgument, which the page renders as "Failed to load test set
        documents" — a load error for what is really a bad request.
        """
        table, s3 = labeling_env
        self._seed(table, s3, ["a.pdf"])

        with pytest.raises(Exception, match="Invalid pagination token"):
            test_set_index.get_test_set_documents(
                {"testSetId": "ts1", "nextToken": "match:50"}
            )

    def test_the_search_never_reaches_s3_as_a_prefix(self, labeling_env):
        """`search` is matched in memory, so it cannot address S3.

        `objectKey` is interpolated into the LIST `Prefix` and is therefore checked
        for '..'; `search` is not, and this is what that asymmetry rests on. A
        traversal string is an ordinary needle that matches no document name rather
        than a path, and a leading substring is not a prefix search.
        """
        table, s3 = labeling_env
        self._seed(table, s3, ["a.pdf", "b.pdf"])

        escaped = test_set_index.get_test_set_documents(
            {"testSetId": "ts1", "search": "../../other-set/input/"}
        )
        assert escaped["documents"] == []
        assert escaped["matchCount"] == 0

        # And a name that genuinely contains the needle is still found, so the above
        # is "no match" rather than "search is broken".
        s3.put_object(
            Bucket="test-set-bucket", Key="ts1/input/weird..name.pdf", Body=b"x"
        )
        found = test_set_index.get_test_set_documents(
            {"testSetId": "ts1", "search": ".."}
        )
        assert [d["objectKey"] for d in found["documents"]] == ["weird..name.pdf"]

    def test_a_search_matches_a_nested_document_name(self, labeling_env):
        """Input names can hold '/' — the listing already handles nested names, and
        the search runs on the same relative name, not on the raw key. Matching the
        key instead would let the set id or the 'input/' segment match."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(
            Bucket="test-set-bucket", Key="ts1/input/sub/dir/stmt.pdf", Body=b"x"
        )

        page = test_set_index.get_test_set_documents(
            {"testSetId": "ts1", "search": "sub/dir"}
        )
        assert [d["objectKey"] for d in page["documents"]] == ["sub/dir/stmt.pdf"]

        # 'input' is in every key and in no document name, so matching it must find
        # nothing. A search over raw keys would return the whole set here.
        assert (
            test_set_index.get_test_set_documents(
                {"testSetId": "ts1", "search": "input"}
            )["matchCount"]
            == 0
        )

    def test_a_search_that_matches_nothing_does_not_fall_back_to_the_set(
        self, labeling_env
    ):
        """The failure mode worth naming: a search box that answers "here is
        everything" when it finds nothing is worse than one that answers "no
        results", because the user reads the first rows as matches."""
        table, s3 = labeling_env
        self._seed(table, s3, [f"doc{i}.pdf" for i in range(10)])

        page = test_set_index.get_test_set_documents(
            {"testSetId": "ts1", "search": "no-such-document"}
        )

        assert page["documents"] == []
        assert page["totalCount"] == 10, "the set is still reported as 10"

    def test_folder_placeholder_objects_are_not_matched(self, labeling_env):
        """A console-created prefix is a zero-byte key ending in '/'. The unsearched
        listing skips those; the searched one has to skip them too, or a search for
        a folder name returns a row with no document behind it."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/batch1/", Body=b"")
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/batch1/a.pdf", Body=b"x")

        page = test_set_index.get_test_set_documents(
            {"testSetId": "ts1", "search": "batch1"}
        )

        assert [d["objectKey"] for d in page["documents"]] == ["batch1/a.pdf"]
        assert page["matchCount"] == 1

    def test_an_oversized_search_is_refused(self, labeling_env):
        """The search is the one input here whose size the caller picks freely, and
        it is echoed into the log line. A document name cannot approach this
        length, so a longer value is not a search anybody typed."""
        table, s3 = labeling_env
        self._seed(table, s3, ["a.pdf"])

        with pytest.raises(Exception, match="Search text is too long"):
            test_set_index.get_test_set_documents(
                {
                    "testSetId": "ts1",
                    "search": "x" * (test_set_index._SEARCH_MAX_LENGTH + 1),
                }
            )

        # The boundary itself is accepted, so the limit is a limit rather than an
        # off-by-one that rejects a legitimate long name.
        at_limit = test_set_index.get_test_set_documents(
            {"testSetId": "ts1", "search": "x" * test_set_index._SEARCH_MAX_LENGTH}
        )
        assert at_limit["matchCount"] == 0


@pytest.fixture
def queue_claim_env():
    """Moto tracking table plus HITLTable with a set listing one Annotator."""
    region_env = {
        "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_REGION": "us-east-1",
        "TRACKING_TABLE": "test-table",
    }
    with mock_aws(), patch.dict(os.environ, region_env):
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.create_table(
            TableName="test-table",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        store = DocStore(ddb.Table(create_review_table()))
        _seed_test_set(
            table, "listed", name="Listed", QueueEligibleAnnotators=["ann@example.com"]
        )
        _seed_test_set(table, "unlisted", name="Unlisted")
        store.upsert_many(
            "listed",
            [
                {
                    "objectKey": k,
                    "inputKey": f"listed/input/{k}",
                    "labelSource": "draft-machine",
                }
                for k in ("free.pdf", "mine.pdf")
            ],
        )
        test_set_index._tracking_table = None
        with (
            _db_client_on(table),
            patch.object(test_set_index, "_doc_store", return_value=store),
            patch.object(test_set_index, "_get_tracking_table", return_value=table),
            patch.object(
                test_set_index, "_ensure_summaries", return_value=("READY", 2)
            ),
            patch.object(test_set_index, "_refresh_summary"),
        ):
            yield table, store
        test_set_index._tracking_table = None


def _caller(email, *groups):
    return {"identity": {"claims": {"cognito:groups": list(groups), "email": email}}}


@pytest.mark.unit
class TestTestSetQueueClaims:
    """Home › Queues for Test Studio: listing, claiming and skipping."""

    def test_an_annotator_lists_only_the_sets_that_list_them(self, queue_claim_env):
        ids = [
            q["id"]
            for q in test_set_index.list_test_set_queues(
                _caller("ann@example.com", "Annotator")
            )
        ]
        assert ids == ["listed"]

    def test_an_admin_lists_every_set(self, queue_claim_env):
        ids = {
            q["id"]
            for q in test_set_index.list_test_set_queues(
                _caller("admin@example.com", "Admin")
            )
        }
        assert ids == {"listed", "unlisted"}

    def test_a_listed_annotator_claims_a_document(self, queue_claim_env):
        _, store = queue_claim_env
        result = test_set_index.claim_test_set_document(
            {"testSetId": "listed", "objectKey": "free.pdf"},
            _caller("ann@example.com", "Annotator"),
        )
        assert result["assignedTo"] == "ann@example.com"
        assert [d["objectKey"] for d in store.assigned_to("ann@example.com")] == [
            "free.pdf"
        ]

    def test_an_annotator_claims_several_documents(self, queue_claim_env):
        """The queue page claims each selected document in turn; all of them stick."""
        _, store = queue_claim_env
        for key in ("free.pdf", "mine.pdf"):
            test_set_index.claim_test_set_document(
                {"testSetId": "listed", "objectKey": key},
                _caller("ann@example.com", "Annotator"),
            )
        assert sorted(d["objectKey"] for d in store.assigned_to("ann@example.com")) == [
            "free.pdf",
            "mine.pdf",
        ]

    def test_a_document_another_annotator_holds_cannot_be_claimed(
        self, queue_claim_env
    ):
        _, store = queue_claim_env
        store.assign(
            "listed", "free.pdf", "b@example.com", assigned_by="b", time_limit=5
        )
        with pytest.raises(AssignmentError, match="ALREADY_CLAIMED"):
            test_set_index.claim_test_set_document(
                {"testSetId": "listed", "objectKey": "free.pdf"},
                _caller("ann@example.com", "Annotator"),
            )
        assert store.get("listed", "free.pdf")["assignedTo"] == "b@example.com"

    def test_an_unlisted_annotator_is_refused(self, queue_claim_env):
        with pytest.raises(PermissionError, match="NOT_ELIGIBLE"):
            test_set_index.claim_test_set_document(
                {"testSetId": "listed", "objectKey": "free.pdf"},
                _caller("other@example.com", "Annotator"),
            )

    def test_an_admin_who_is_not_an_annotator_is_refused(self, queue_claim_env):
        with pytest.raises(PermissionError, match="NOT_ELIGIBLE"):
            test_set_index.claim_test_set_document(
                {"testSetId": "listed", "objectKey": "free.pdf"},
                _caller("ann@example.com", "Admin"),
            )

    def test_my_tasks_leave_out_sets_the_caller_can_no_longer_open(
        self, queue_claim_env
    ):
        """An assignment outlives the Annotator's scope; the task list must not.

        An Admin can narrow an Annotator's allowedTestSets without unassigning their
        documents, and a task row carries the document's name and classes. So
        listMyTestSetTasks applies the same per-set check as every other
        Annotator-reachable field, rather than trusting the assignment alone.
        """
        from idp_common import testset_scope

        _, store = queue_claim_env
        store.upsert_many(
            "unlisted", [{"objectKey": "secret.pdf", "inputKey": "u/input/secret.pdf"}]
        )
        for test_set_id, key in (("listed", "free.pdf"), ("unlisted", "secret.pdf")):
            store.assign(
                test_set_id, key, "ann@example.com", assigned_by="a", time_limit=5
            )

        def tasks(scope, *groups):
            testset_scope.clear_scope_cache()
            with patch.object(
                testset_scope, "get_allowed_test_sets", return_value=scope
            ):
                return sorted(
                    (t["testSetId"], t["objectKey"])
                    for t in test_set_index.list_my_test_set_tasks(
                        _caller("ann@example.com", *groups)
                    )
                )

        assert tasks(["listed"], "Annotator") == [("listed", "free.pdf")]
        # An Annotator with no scope at all is denied every set, as elsewhere.
        assert tasks(None, "Annotator") == []
        # Admin and Author are unscoped, so they see every assignment.
        assert tasks(None, "Admin") == [
            ("listed", "free.pdf"),
            ("unlisted", "secret.pdf"),
        ]

    def test_release_puts_the_document_back_unassigned_and_not_complete(
        self, queue_claim_env
    ):
        _, store = queue_claim_env
        store.assign(
            "listed", "mine.pdf", "ann@example.com", assigned_by="a", time_limit=5
        )

        test_set_index.release_test_set_document(
            {"testSetId": "listed", "objectKey": "mine.pdf", "reason": "Out of time"},
            _caller("ann@example.com", "Annotator"),
        )

        doc = store.get("listed", "mine.pdf")
        assert doc["assignedTo"] is None
        assert doc["skipped"] is False and doc["reviewed"] is False
        # Back in the queue: another listed Annotator can claim it.
        store.assign(
            "listed",
            "mine.pdf",
            "b@example.com",
            assigned_by="b",
            time_limit=5,
            only_if_unassigned=True,
        )


# ---------------------------------------------------------------- section drafts


@pytest.fixture
def drafts_env(labeling_env):
    """An authored-ground-truth document of set ``ts1``, assigned to an Annotator.

    Real (moto) S3, tracking table and HITLTable, so what a draft touches is read
    back from what was stored. The resolver's lazy clients are reset so they bind to
    this fixture's moto backend.
    """
    from idp_common import testset_scope

    table, s3 = labeling_env
    test_set_index._test_set_labels = None
    test_set_index._tracking_table = None
    testset_scope.clear_scope_cache()
    _seed_test_set(table, "ts1", QueueEligibleAnnotators=["ann@example.com"])
    store = DocStore(
        boto3.resource("dynamodb", region_name="us-east-1").Table("hitl-table")
    )
    label = {
        "inference_result": {"total": "1"},
        "labelSource": "uploaded",
        "explainability_info": {"total": {"confidence": 0.9}},
    }
    s3.put_object(
        Bucket="test-set-bucket",
        Key="ts1/baseline/a.pdf/sections/1/result.json",
        Body=json.dumps(label).encode(),
    )
    s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"%PDF-1.4")
    store.upsert_summary(
        "ts1",
        {
            "objectKey": "a.pdf",
            "inputKey": "ts1/input/a.pdf",
            "labelSource": "uploaded",
        },
    )
    store.assign("ts1", "a.pdf", "ann@example.com", assigned_by="admin", time_limit=5)
    with patch.object(testset_scope, "get_allowed_test_sets", return_value=["ts1"]):
        yield table, s3, store, label
    test_set_index._test_set_labels = None
    test_set_index._tracking_table = None
    testset_scope.clear_scope_cache()


def _draft_event(groups, email="ann@example.com", **args):
    arguments = {
        "testSetId": "ts1",
        "objectKey": "a.pdf",
        "sectionId": "1",
        "data": json.dumps({"inference_result": {"total": "2"}}),
        "baseRevision": 0,
    }
    arguments.update(args)
    return {
        "info": {"fieldName": "saveTestSetDocumentSectionDraft"},
        "arguments": arguments,
        "identity": {"claims": {"cognito:groups": list(groups), "email": email}},
    }


def _stored_label(s3):
    body = s3.get_object(
        Bucket="test-set-bucket", Key="ts1/baseline/a.pdf/sections/1/result.json"
    )["Body"].read()
    return json.loads(body)


def _draft_keys(s3, prefix="ts1/drafts/"):
    listed = s3.list_objects_v2(Bucket="test-set-bucket", Prefix=prefix)
    return sorted(o["Key"] for o in listed.get("Contents", []))


@pytest.mark.unit
class TestSectionDrafts:
    """saveTestSetDocumentSectionDraft, and drafts through the rest of a set's life."""

    def test_an_admin_saves_a_draft_of_authored_ground_truth_and_nothing_else_moves(
        self, drafts_env
    ):
        table, s3, store, label = drafts_env
        before = store.get("ts1", "a.pdf")
        result = test_set_index.handler(
            _draft_event(["Admin"], "admin@example.com"), None
        )
        assert result["revision"] == 1
        assert result["draftUri"].startswith(
            "s3://test-set-bucket/ts1/drafts/a.pdf/sections/1/"
        )
        assert result["updatedBy"] == "admin@example.com"
        # FR-21: the label, its provenance and the summary are untouched; no curve.
        assert _stored_label(s3) == label
        after = store.get("ts1", "a.pdf")
        for field in ("reviewed", "labelSource", "reviewedSections", "updatedAt"):
            assert after.get(field) == before.get(field), field
        curve_rows = [
            i for i in table.scan()["Items"] if str(i["PK"]).startswith("curve")
        ]
        assert curve_rows == []

    def test_an_admin_saves_a_draft_of_a_review_copy_without_touching_the_review(
        self, drafts_env
    ):
        table, s3, _store, _label = drafts_env
        table.put_item(
            Item={
                "PK": "doc#run-1/a.pdf",
                "SK": "none",
                "HITLStatus": "Review In Progress",
                "HITLSectionsPending": ["1"],
            }
        )
        with (
            patch.object(test_set_index, "_has_review_copy", return_value=True),
            patch.object(test_set_index, "sqs_client", create=True) as sqs,
        ):
            test_set_index.handler(_draft_event(["Admin"], "admin@example.com"), None)
        row = table.get_item(Key={"PK": "doc#run-1/a.pdf", "SK": "none"})["Item"]
        assert row["HITLStatus"] == "Review In Progress"
        assert row["HITLSectionsPending"] == ["1"]
        sqs.send_message.assert_not_called()

    def test_the_assigned_annotator_saves_a_draft(self, drafts_env):
        result = test_set_index.handler(_draft_event(["Annotator"]), None)
        assert result["revision"] == 1

    def test_an_annotator_who_is_not_the_assignee_is_refused(self, drafts_env):
        # The assignee check: the document is someone else's.
        with pytest.raises(ValueError, match="assigned to ann@example.com"):
            test_set_index.handler(
                _draft_event(["Annotator"], "other@example.com"), None
            )

    def test_an_annotator_outside_the_set_is_refused(self, drafts_env):
        from idp_common import testset_scope

        testset_scope.clear_scope_cache()
        with patch.object(testset_scope, "get_allowed_test_sets", return_value=["ts2"]):
            with pytest.raises(testset_scope.TestSetAccessDenied, match="Unauthorized"):
                test_set_index.handler(_draft_event(["Annotator"]), None)

    def test_an_author_saves_a_draft_of_authored_ground_truth(self, drafts_env):
        result = test_set_index.handler(
            _draft_event(["Author"], "au@example.com"), None
        )
        assert result["revision"] == 1

    def test_an_author_is_refused_a_document_with_a_review_copy(
        self, drafts_env, caplog
    ):
        _table, s3, _store, _label = drafts_env
        with (
            patch.object(test_set_index, "_has_review_copy", return_value=True),
            caplog.at_level("WARNING"),
        ):
            with pytest.raises(test_set_index.ResourceAccessDenied):
                test_set_index.handler(_draft_event(["Author"], "au@example.com"), None)
        assert "Denied" in caplog.text
        assert _draft_keys(s3) == []

    @pytest.mark.parametrize("group", ["Reviewer", "Viewer"])
    def test_other_roles_are_refused_by_group(self, drafts_env, group):
        with pytest.raises(PermissionError, match="Unauthorized"):
            test_set_index.handler(_draft_event([group], "x@example.com"), None)

    def test_a_stale_base_revision_is_refused(self, drafts_env):
        test_set_index.handler(_draft_event(["Annotator"]), None)
        with pytest.raises(ValueError, match="STALE_DRAFT"):
            test_set_index.handler(_draft_event(["Annotator"], baseRevision=0), None)

    @pytest.mark.parametrize(
        "args, error",
        [
            ({"data": "x" * 2_000_001}, ValueError),
            ({"data": json.dumps(["not", "an", "object"])}, ValueError),
            ({"sectionId": "../1"}, ValueError),
            ({"sectionId": "2"}, test_set_index.ResourceNotFound),
        ],
        ids=["oversize", "not-an-object", "bad-id", "no-label"],
    )
    def test_bad_drafts_are_refused_with_the_right_error(self, drafts_env, args, error):
        with pytest.raises(error):
            test_set_index.handler(
                _draft_event(["Admin"], "admin@example.com", **args), None
            )

    def test_the_annotation_queue_returns_the_drafts(self, drafts_env):
        test_set_index.handler(_draft_event(["Annotator"]), None)
        queue = test_set_index.get_annotation_queue(
            {"testSetId": "ts1"}, _caller("ann@example.com", "Annotator")
        )
        entry = next(d for d in queue["documents"] if d["objectKey"] == "a.pdf")
        assert [d["sectionId"] for d in entry["draftSections"]] == ["1"]
        assert entry["draftSections"][0]["revision"] == 1
        one = test_set_index.get_annotation_queue(
            {"testSetId": "ts1", "objectKey": "a.pdf"},
            _caller("ann@example.com", "Annotator"),
        )
        assert one["documents"][0]["draftSections"][0]["draftUri"].startswith(
            "s3://test-set-bucket/ts1/drafts/"
        )

    def test_saving_the_section_applies_and_deletes_its_draft(self, drafts_env):
        _table, s3, store, _label = drafts_env
        test_set_index.handler(_draft_event(["Annotator"]), None)
        result = test_set_index.save_test_set_document_section(
            {
                "testSetId": "ts1",
                "objectKey": "a.pdf",
                "sectionId": "1",
                "data": json.dumps({"inference_result": {"total": "2"}}),
            },
            _caller("ann@example.com", "Annotator"),
        )
        assert result["reviewed"] is True
        assert _draft_keys(s3) == []
        assert store.get("ts1", "a.pdf")["sectionDrafts"] == []
        # D24: the authored path now records field diffs.
        entry = _stored_label(s3)["_editHistory"][-1]
        assert entry["source"] == "test-set-annotation"
        assert entry["baselineEdits"]["diffs"]["total"] == {
            "originalValue": "1",
            "newValue": "2",
        }

    def test_release_keeps_the_drafts(self, drafts_env):
        _table, s3, store, _label = drafts_env
        test_set_index.handler(_draft_event(["Annotator"]), None)
        test_set_index.release_test_set_document(
            {"testSetId": "ts1", "objectKey": "a.pdf", "reason": "Out of time"},
            _caller("ann@example.com", "Annotator"),
        )
        assert len(_draft_keys(s3)) == 1
        assert [
            d["section_id"] for d in store.get("ts1", "a.pdf")["sectionDrafts"]
        ] == ["1"]

    def test_a_regroup_moves_drafts_and_drops_a_removed_sections(self, drafts_env):
        _table, s3, store, _label = drafts_env
        for sid, (cls, pages) in {"1": ("W2", [0]), "2": ("Paystub", [1])}.items():
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/a.pdf/sections/{sid}/result.json",
                Body=json.dumps(
                    {
                        "inference_result": {"n": sid},
                        "document_class": {"type": cls},
                        "split_document": {"page_indices": pages},
                    }
                ).encode(),
            )
        for sid in ("1", "2"):
            test_set_index.handler(
                _draft_event(
                    ["Admin"],
                    "admin@example.com",
                    sectionId=sid,
                    data=json.dumps({"inference_result": {"n": f"draft-{sid}"}}),
                ),
                None,
            )
        # Section 2's pages now come first (it becomes section 1); section 1 is merged away.
        test_set_index.update_test_set_document_sections(
            {
                "input": {
                    "testSetId": "ts1",
                    "objectKey": "a.pdf",
                    "sections": [
                        {
                            "sectionId": "2",
                            "documentClass": "Invoice",
                            "pageIndices": [0, 1],
                        }
                    ],
                }
            }
        )
        drafts = store.get("ts1", "a.pdf")["sectionDrafts"]
        assert [d["section_id"] for d in drafts] == ["1"]
        moved = json.loads(
            s3.get_object(Bucket="test-set-bucket", Key=drafts[0]["s3_key"])[
                "Body"
            ].read()
        )
        assert moved["inference_result"] == {"n": "draft-2"}
        assert moved["split_document"]["page_indices"] == [0, 1]
        assert moved["document_class"]["type"] == "Invoice"
        assert _draft_keys(s3) == [drafts[0]["s3_key"]]

    def test_removing_the_document_deletes_its_drafts(self, drafts_env):
        _table, s3, _store, _label = drafts_env
        test_set_index.handler(_draft_event(["Annotator"]), None)
        with patch.object(
            test_set_index,
            "_validate_test_set_files",
            return_value={"input_files": [], "baseline_files": []},
        ):
            try:
                test_set_index.remove_documents_from_test_set(
                    {"testSetId": "ts1", "fileNames": ["a.pdf"]}
                )
            except Exception:  # noqa: BLE001 — only the drafts are asserted here
                pass
        assert _draft_keys(s3) == []

    def test_the_label_lifecycle_paths_read_baseline_only(self):
        """Publish, the snapshot, Re-extract, Clear draft labels and Reset labels
        address ``baseline/``; none of them names the drafts prefix, so drafts are
        neither versioned nor deleted by them (D23)."""
        source = pathlib.Path(test_set_index.__file__).read_text(encoding="utf-8")
        for name in (
            "_snapshot_baselines",
            "publish_test_set_version",
            "reextract_test_set_document",
            "clear_draft_labels",
            "reset_test_set_labels",
        ):
            at = source.index(f"def {name}(")
            end = source.find("\ndef ", at + 1)
            body = source[at:end]
            assert "/drafts/" not in body and "drafts/" not in body, name
            assert "baseline" in body, name

    def test_summaries_ignore_drafts(self, drafts_env):
        _table, s3, _store, _label = drafts_env
        from idp_common.review_queues.testset_summaries import summarize_document

        before = summarize_document(s3, "test-set-bucket", "ts1", "a.pdf")
        test_set_index.handler(_draft_event(["Annotator"]), None)
        after = summarize_document(s3, "test-set-bucket", "ts1", "a.pdf")
        assert after == before


def _baseline_bytes(s3, object_key="packet.pdf", test_set_id="ts1"):
    """Every baseline section file of a document, key -> exact bytes."""
    prefix = f"{test_set_id}/baseline/{object_key}/sections/"
    return {
        o["Key"]: s3.get_object(Bucket="test-set-bucket", Key=o["Key"])["Body"].read()
        for o in s3.list_objects_v2(Bucket="test-set-bucket", Prefix=prefix).get(
            "Contents", []
        )
    }


@pytest.mark.unit
class TestReextractOneSection:
    """#1699: re-extract one section of a multi-section document under a new class.

    The run re-processes the whole document with its grouping forced — every other
    section keeps the pages, class and id its baseline records — and the harvest
    replaces only the targeted section's label. Every other section's file must be
    byte-identical before and after, reviewed or not.
    """

    #: Section 1 is reviewed, 2 is a draft, 3 is authored ground truth (no
    #: labelSource); section 3's pages are in a manual reading order.
    PACKET = [
        ("1", "Payslip", "reviewed-human", [0, 1]),
        ("2", "W2", "draft-machine", [2]),
        ("3", "Bank-checks", None, [5, 3, 4]),
    ]

    def _seed(self, table, s3, packet=None):
        _seed_test_set(table, "ts1", fileCount=1)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/packet.pdf", Body=b"x")
        for sid, cls, source, pages in packet or self.PACKET:
            body = {
                "document_class": {"type": cls},
                "split_document": {"page_indices": pages},
                "inference_result": {f"{cls}_field": f"old-{sid}"},
            }
            if source:
                body["labelSource"] = source
            s3.put_object(
                Bucket="test-set-bucket",
                Key=f"ts1/baseline/packet.pdf/sections/{sid}/result.json",
                Body=json.dumps(body, indent=2).encode(),
            )
        return _baseline_bytes(s3)

    def _reextract(self, section_id, document_class="Bank-statement", run_id="run2"):
        """Call the resolver with the runner stubbed; return (result, runner input)."""
        with patch.object(test_set_index, "boto3") as mock_boto3:
            mock_lambda = MagicMock()
            mock_lambda.invoke.return_value = {
                "Payload": MagicMock(
                    read=lambda: json.dumps({"testRunId": run_id}).encode()
                )
            }
            mock_boto3.client.return_value = mock_lambda
            args = {"testSetId": "ts1", "objectKey": "packet.pdf"}
            if document_class is not None:
                args["documentClass"] = document_class
            if section_id is not None:
                args["sectionId"] = section_id
            result = test_set_index.reextract_test_set_document({"input": args})
        payload = json.loads(mock_lambda.invoke.call_args.kwargs["Payload"])
        return result, payload["arguments"]["input"]

    def _refused(self, section_id, document_class="Bank-statement"):
        with patch.object(test_set_index, "boto3") as mock_boto3:
            mock_lambda = MagicMock()
            mock_boto3.client.return_value = mock_lambda
            args = {"testSetId": "ts1", "objectKey": "packet.pdf"}
            if document_class is not None:
                args["documentClass"] = document_class
            if section_id is not None:
                args["sectionId"] = section_id
            with pytest.raises(ValueError) as caught:
                test_set_index.reextract_test_set_document({"input": args})
        mock_lambda.invoke.assert_not_called()
        return str(caught.value)

    @staticmethod
    def _past_the_regroup_refusal():
        """Re-group as if the run were not in flight.

        ``updateTestSetDocumentSections`` refuses while a labeling job is still to
        write the document (#1728). The harvest's own check is still needed behind
        that refusal — a job past the stale age does not block, and the baseline
        has other writers — so these tests reach it directly.
        """
        return patch.object(
            test_set_index, "_label_job_to_write", return_value=(None, None)
        )

    def _run_pipeline(self, table, s3, run_input, run_id="run2"):
        """Stand in for the pipeline: one result per section the run was told to
        build, as the classification step would build them from the grouping."""
        grouping = decode_forced_sections(run_input["documentSections"])
        assert grouping, "the run was given no grouping"
        sections = []
        for entry in grouping:
            key = f"{run_id}/packet.pdf/sections/{entry['section_id']}/result.json"
            body = {
                "document_class": {"type": entry["classification"]},
                "split_document": {"page_indices": entry["page_indices"]},
                "inference_result": {"new_field": f"new-{entry['section_id']}"},
                "explainability_info": [{"new_field": {"confidence": 0.9}}],
            }
            s3.put_object(Bucket="output-bucket", Key=key, Body=json.dumps(body))
            sections.append(
                {
                    "Id": entry["section_id"],
                    "OutputJSONUri": f"s3://output-bucket/{key}",
                }
            )
        _seed_completed_run(
            table, run_id, "ts1", ["packet.pdf"], {"packet.pdf": sections}
        )
        return grouping

    def test_the_run_keeps_every_other_section_and_corrects_one(self, labeling_env):
        table, s3 = labeling_env
        self._seed(table, s3)

        _result, run_input = self._reextract("2")

        assert decode_forced_sections(run_input["documentSections"]) == [
            {"section_id": "1", "classification": "Payslip", "page_indices": [0, 1]},
            {
                "section_id": "2",
                "classification": "Bank-statement",
                "page_indices": [2],
            },
            {
                "section_id": "3",
                "classification": "Bank-checks",
                "page_indices": [5, 3, 4],
            },
        ]
        assert run_input["objectKeys"] == ["packet.pdf"]
        # Not a whole-document class: a pipeline that read only `document-class`
        # would merge every section into one.
        assert "documentClass" not in run_input

    def test_the_grouping_is_in_page_order_whatever_the_ids(self, labeling_env):
        """Sections are listed from S3 in key order ("1", "10", "2"), which need not
        be page order; the run builds them in page order, as classification would,
        because consumers read a section's position in the list."""
        table, s3 = labeling_env
        self._seed(
            table,
            s3,
            [
                ("1", "Payslip", "draft-machine", [4]),
                ("10", "W2", "draft-machine", [0, 1]),
                ("2", "Bank-checks", "draft-machine", [2, 3]),
            ],
        )

        _result, run_input = self._reextract("2")

        grouping = decode_forced_sections(run_input["documentSections"])
        assert grouping
        assert [(g["section_id"], g["page_indices"]) for g in grouping] == [
            ("10", [0, 1]),
            ("2", [2, 3]),
            ("1", [4]),
        ]

    def test_only_the_targeted_section_changes_after_the_run(self, labeling_env):
        """The acceptance criterion, end to end through the resolver and the harvest:
        the targeted section gets the new class and fields; every other section is
        byte-identical, the reviewed one included, and nothing is pruned."""
        table, s3 = labeling_env
        before = self._seed(table, s3)

        result, run_input = self._reextract("2")
        self._run_pipeline(table, s3, run_input)
        job = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": result["jobId"]}
        )

        assert job["status"] == "COMPLETED"
        after = _baseline_bytes(s3)
        assert sorted(after) == sorted(before)
        target = "ts1/baseline/packet.pdf/sections/2/result.json"
        for key in before:
            if key != target:
                assert after[key] == before[key], f"{key} changed"
        written = json.loads(after[target])
        assert written["document_class"]["type"] == "Bank-statement"
        assert written["inference_result"] == {"new_field": "new-2"}
        assert written["split_document"]["page_indices"] == [2]
        assert written["labelSource"] == "draft-machine"

    def test_a_reviewed_target_is_demoted_and_replaced(self, labeling_env):
        """Asking for a re-extract after a class correction asserts the reviewed
        values are wrong, as for a single-section document — but only for the
        section asked about."""
        table, s3 = labeling_env
        before = self._seed(table, s3)

        result, run_input = self._reextract("1")
        stamped = json.loads(
            _baseline_bytes(s3)["ts1/baseline/packet.pdf/sections/1/result.json"]
        )
        assert stamped["labelSource"] == "draft-machine"
        assert stamped["document_class"]["type"] == "Bank-statement"
        self._run_pipeline(table, s3, run_input)
        test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": result["jobId"]}
        )

        after = _baseline_bytes(s3)
        target = "ts1/baseline/packet.pdf/sections/1/result.json"
        assert json.loads(after[target])["inference_result"] == {"new_field": "new-1"}
        assert json.loads(after[target])["split_document"]["page_indices"] == [0, 1]
        for key in before:
            if key != target:
                assert after[key] == before[key], f"{key} changed"

    def test_before_the_run_only_the_targeted_file_is_written(self, labeling_env):
        table, s3 = labeling_env
        before = self._seed(table, s3)

        self._reextract("2")

        after = _baseline_bytes(s3)
        target = "ts1/baseline/packet.pdf/sections/2/result.json"
        assert {k for k in before if after[k] != before[k]} == {target}

    def test_the_job_records_its_section(self, labeling_env):
        table, s3 = labeling_env
        self._seed(table, s3)

        self._reextract("3")

        job = table.get_item(Key={"PK": "testset#ts1", "SK": "labeljob#run2"})["Item"]
        assert job["sectionId"] == "3"
        assert job["objectKeys"] == ["packet.pdf"]

    def test_a_run_that_lost_the_section_fails_rather_than_reporting_success(
        self, labeling_env
    ):
        """Nothing written plus COMPLETED would put "Re-extracted as X" on screen
        beside the old fields."""
        table, s3 = labeling_env
        before = self._seed(table, s3)

        result, _run_input = self._reextract("2")
        uri = _seed_pipeline_result(s3, "run2/packet.pdf/sections/1/result.json", {})
        _seed_completed_run(
            table,
            "run2",
            "ts1",
            ["packet.pdf"],
            {"packet.pdf": [{"Id": "1", "OutputJSONUri": uri}]},
        )
        job = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": result["jobId"]}
        )

        assert job["status"] == "FAILED"
        after = _baseline_bytes(s3)
        for key in before:
            if not key.endswith("/2/result.json"):
                assert after[key] == before[key], f"{key} changed"

    @pytest.mark.parametrize(
        "drift",
        [
            {"document_class": {"type": "W2"}},
            {"split_document": {"page_indices": [2, 3]}},
            {"split_document": {}},
        ],
        ids=["another-class", "other-pages", "no-pages"],
    )
    def test_a_run_that_ignored_the_grouping_writes_nothing(self, labeling_env, drift):
        """A run that never applied the grouping — Bedrock Data Automation mode does
        not run the classification step that applies it — can still produce a
        section with the targeted id, covering other pages or under another class.
        Harvesting it would put another span's fields into this label."""
        table, s3 = labeling_env
        self._seed(table, s3)

        result, run_input = self._reextract("2")
        stamped = _baseline_bytes(s3)
        self._run_pipeline(table, s3, run_input)
        key = "run2/packet.pdf/sections/2/result.json"
        body = json.loads(s3.get_object(Bucket="output-bucket", Key=key)["Body"].read())
        body.update(drift)
        s3.put_object(Bucket="output-bucket", Key=key, Body=json.dumps(body))
        job = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": result["jobId"]}
        )

        assert job["status"] == "FAILED"
        assert _baseline_bytes(s3) == stamped
        # The reason is the job's error, not a generic count.
        assert "did not keep section 2 as asked" in job["error"]

    def test_a_reordered_section_is_not_the_section_asked_for(self, labeling_env):
        """Page order is reading order, which graded packet scoring compares, so a
        result covering the same pages in another order is refused too."""
        table, s3 = labeling_env
        packet = [*self.PACKET[:2], ("3", "Bank-checks", "draft-machine", [5, 3, 4])]
        self._seed(table, s3, packet)

        result, run_input = self._reextract("3")
        stamped = _baseline_bytes(s3)
        self._run_pipeline(table, s3, run_input)
        key = "run2/packet.pdf/sections/3/result.json"
        body = json.loads(s3.get_object(Bucket="output-bucket", Key=key)["Body"].read())
        body["split_document"] = {"page_indices": [3, 4, 5]}
        s3.put_object(Bucket="output-bucket", Key=key, Body=json.dumps(body))
        job = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": result["jobId"]}
        )

        assert job["status"] == "FAILED"
        assert _baseline_bytes(s3) == stamped

    def test_a_target_with_no_output_fails_the_job(self, labeling_env):
        table, s3 = labeling_env
        self._seed(table, s3)

        result, run_input = self._reextract("2")
        self._run_pipeline(table, s3, run_input)
        item = table.get_item(Key={"PK": "doc#run2/packet.pdf", "SK": "none"})["Item"]
        for section in item["Sections"]:
            if section["Id"] == "2":
                section.pop("OutputJSONUri")
        table.put_item(Item=item)
        job = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": result["jobId"]}
        )

        assert job["status"] == "FAILED"

    def test_a_regroup_during_the_run_is_not_overwritten(self, labeling_env):
        """Re-grouping renumbers sections. Were it to happen while the run is in
        flight (see _past_the_regroup_refusal), by the time the harvest runs the
        targeted id could name other pages;
        writing the result there would put two sections on one page."""
        table, s3 = labeling_env
        self._seed(table, s3)

        result, run_input = self._reextract("2")
        self._run_pipeline(table, s3, run_input)
        # Split section 1 (pages 0, 1) in two: section 2 is now page 1.
        with self._past_the_regroup_refusal():
            test_set_index.update_test_set_document_sections(
                {
                    "input": {
                        "testSetId": "ts1",
                        "objectKey": "packet.pdf",
                        "sections": [
                            {
                                "sectionId": "1",
                                "documentClass": "Payslip",
                                "pageIndices": [0],
                            },
                            {
                                "sectionId": "new",
                                "documentClass": "Payslip",
                                "pageIndices": [1],
                            },
                            {
                                "sectionId": "2",
                                "documentClass": "Bank-statement",
                                "pageIndices": [2],
                            },
                            {
                                "sectionId": "3",
                                "documentClass": "Bank-checks",
                                "pageIndices": [5, 3, 4],
                            },
                        ],
                    }
                }
            )
        regrouped = _baseline_bytes(s3)
        job = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": result["jobId"]}
        )

        assert job["status"] == "FAILED"
        assert "was changed while it was being re-extracted" in job["error"]
        assert _baseline_bytes(s3) == regrouped

    def test_pages_moved_into_the_section_during_the_run_are_not_overwritten(
        self, labeling_env
    ):
        """Same id, same corrected class, but a page moved into it while the run was
        in flight: the result covers only the old pages, so it is not written."""
        table, s3 = labeling_env
        self._seed(table, s3)

        result, run_input = self._reextract("2")
        self._run_pipeline(table, s3, run_input)
        with self._past_the_regroup_refusal():
            test_set_index.update_test_set_document_sections(
                {
                    "input": {
                        "testSetId": "ts1",
                        "objectKey": "packet.pdf",
                        "sections": [
                            {
                                "sectionId": "1",
                                "documentClass": "Payslip",
                                "pageIndices": [0],
                            },
                            {
                                "sectionId": "2",
                                "documentClass": "Bank-statement",
                                "pageIndices": [1, 2],
                            },
                            {
                                "sectionId": "3",
                                "documentClass": "Bank-checks",
                                "pageIndices": [5, 3, 4],
                            },
                        ],
                    }
                }
            )
        moved = _baseline_bytes(s3)
        job = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": result["jobId"]}
        )

        assert job["status"] == "FAILED"
        assert _baseline_bytes(s3) == moved

    def test_a_section_removed_during_the_run_is_not_recreated(self, labeling_env):
        """Merged away while the run was in flight: writing the result would bring
        the section back over pages the reviewer just gave to another one."""
        table, s3 = labeling_env
        self._seed(table, s3)

        result, run_input = self._reextract("2")
        self._run_pipeline(table, s3, run_input)
        with self._past_the_regroup_refusal():
            test_set_index.update_test_set_document_sections(
                {
                    "input": {
                        "testSetId": "ts1",
                        "objectKey": "packet.pdf",
                        "sections": [
                            {
                                "sectionId": "1",
                                "documentClass": "Payslip",
                                "pageIndices": [0, 1, 2, 5, 3, 4],
                            }
                        ],
                    }
                }
            )
        merged = _baseline_bytes(s3)
        job = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": result["jobId"]}
        )

        assert job["status"] == "FAILED"
        assert "was removed while it was being re-extracted" in job["error"]
        assert _baseline_bytes(s3) == merged

    def test_a_concurrent_pass_keeps_the_specific_reason(self, labeling_env):
        """Two polls harvest the same RUNNING job; the second loses the conditional
        write, merges the first's progress and must not replace its reason with
        the generic one."""
        table, s3 = labeling_env
        self._seed(table, s3)

        result, run_input = self._reextract("2")
        self._run_pipeline(table, s3, run_input)
        key = "run2/packet.pdf/sections/2/result.json"
        body = json.loads(s3.get_object(Bucket="output-bucket", Key=key)["Body"].read())
        body["document_class"] = {"type": "W2"}
        s3.put_object(Bucket="output-bucket", Key=key, Body=json.dumps(body))
        job_key = {"PK": "testset#ts1", "SK": f"labeljob#{result['jobId']}"}
        stale = table.get_item(Key=job_key)["Item"]

        first = test_set_index._harvest_label_job(dict(stale))
        assert "did not keep section 2 as asked" in first["error"]
        with patch.object(
            test_set_index,
            "_write_draft_labels_for_doc",
            side_effect=RuntimeError("S3 slow"),
        ):
            test_set_index._harvest_label_job(dict(stale))

        stored = table.get_item(Key=job_key)["Item"]
        assert stored["status"] == "FAILED"
        assert "did not keep section 2 as asked" in stored["error"]

    @pytest.mark.parametrize(
        "status, section_id, expected",
        [
            ("RUNNING", "2", "run2"),
            ("COMPLETED", "2", "run2"),
            ("FAILED", None, "run1"),
            ("FAILED", "2", "run1"),
        ],
        ids=[
            "running-section-job",
            "completed-section-job",
            "failed-whole-document-job",
            "failed-section-job",
        ],
    )
    def test_which_run_a_document_is_reviewed_on(
        self, labeling_env, status, section_id, expected
    ):
        """A failed job is passed over, section-scoped or not: it labeled nothing,
        so none of its copies is marked as a test-set document (#1728). A job in
        flight or completed resolves as it always did."""
        table, _s3 = labeling_env
        for run_id, created, extra in (
            ("run1", "2000-01-01T00:00:00Z", {"status": "COMPLETED"}),
            ("run2", "2000-01-02T00:00:00Z", {"status": status}),
        ):
            item = {
                "PK": "testset#ts1",
                "SK": f"labeljob#{run_id}",
                "testSetId": "ts1",
                "jobId": run_id,
                "objectKeys": ["packet.pdf"],
                "createdAt": created,
                **extra,
            }
            if run_id == "run2" and section_id:
                item["sectionId"] = section_id
            table.put_item(Item=item)

        per_doc, _default = test_set_index._run_id_by_object_key("ts1")

        assert per_doc == {"packet.pdf": expected}

    def test_a_poll_before_the_copier_lists_the_run_waits(self, labeling_env):
        """Measured on a live stack: the first poll, under a second after the job
        was created, found a run with no file list yet and completed the job with
        nothing harvested. Until the copier records the files the job waits."""
        table, s3 = labeling_env
        before = self._seed(table, s3)

        result, _run_input = self._reextract("2")
        table.put_item(
            Item={
                "PK": f"testrun#{result['jobId']}",
                "SK": "metadata",
                "TestSetId": "ts1",
                "Files": [],
                "Status": "QUEUED",
            }
        )
        job = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": result["jobId"]}
        )

        assert job["status"] == "RUNNING"
        target = "ts1/baseline/packet.pdf/sections/2/result.json"
        assert {k for k in before if _baseline_bytes(s3)[k] != before[k]} == {target}

    def test_a_class_changed_during_the_run_is_not_overwritten(self, labeling_env):
        """Same pages, a newer class chosen in Edit Page Grouping while the run was
        in flight: the reviewer's later choice wins."""
        table, s3 = labeling_env
        self._seed(table, s3)

        result, run_input = self._reextract("2")
        self._run_pipeline(table, s3, run_input)
        with self._past_the_regroup_refusal():
            test_set_index.update_test_set_document_sections(
                {
                    "input": {
                        "testSetId": "ts1",
                        "objectKey": "packet.pdf",
                        "sections": [
                            {
                                "sectionId": "1",
                                "documentClass": "Payslip",
                                "pageIndices": [0, 1],
                            },
                            {
                                "sectionId": "2",
                                "documentClass": "W2",
                                "pageIndices": [2],
                            },
                            {
                                "sectionId": "3",
                                "documentClass": "Bank-checks",
                                "pageIndices": [5, 3, 4],
                            },
                        ],
                    }
                }
            )
        changed = _baseline_bytes(s3)
        job = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": result["jobId"]}
        )

        assert job["status"] == "FAILED"
        assert _baseline_bytes(s3) == changed

    def test_a_failed_section_job_is_not_the_documents_review_run(self, labeling_env):
        """The queue keys a document's review on its newest run's copy, and a failed
        section-scoped run's copy may not have the baseline's sections."""
        table, s3 = labeling_env
        self._seed(table, s3)

        result, run_input = self._reextract("2")
        # The run that drafted the labels, earlier than the re-extract.
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#run1",
                "testSetId": "ts1",
                "jobId": "run1",
                "status": "COMPLETED",
                "objectKeys": ["packet.pdf"],
                "createdAt": "2000-01-01T00:00:00Z",
            }
        )
        self._run_pipeline(table, s3, run_input)
        key = "run2/packet.pdf/sections/2/result.json"
        body = json.loads(s3.get_object(Bucket="output-bucket", Key=key)["Body"].read())
        body["document_class"] = {"type": "W2"}
        s3.put_object(Bucket="output-bucket", Key=key, Body=json.dumps(body))
        job = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": result["jobId"]}
        )
        assert job["status"] == "FAILED"

        per_doc, _default = test_set_index._run_id_by_object_key("ts1")
        assert per_doc == {"packet.pdf": "run1"}

    @pytest.mark.parametrize(
        "kwargs, extra",
        [
            ({"section_id": None}, {}),
            ({"section_id": "1"}, {"documentClass": "W2"}),
            ({"section_id": "1"}, {"objectKeys": ["packet.pdf", "other.pdf"]}),
        ],
        ids=["no-section", "with-a-class", "two-documents"],
    )
    def test_a_grouping_describes_one_document_and_one_section(
        self, labeling_env, kwargs, extra
    ):
        table, s3 = labeling_env
        self._seed(table, s3)
        args = {"testSetId": "ts1", "objectKeys": ["packet.pdf"], **extra}

        with patch.object(test_set_index, "boto3") as mock_boto3:
            mock_lambda = MagicMock()
            mock_boto3.client.return_value = mock_lambda
            with pytest.raises(ValueError, match="forced section grouping"):
                test_set_index.generate_draft_labels(
                    {"input": args}, forced_sections='[["1","W2","0"]]', **kwargs
                )
        mock_lambda.invoke.assert_not_called()

    def test_the_job_records_what_the_section_must_come_back_as(self, labeling_env):
        table, s3 = labeling_env
        self._seed(table, s3)

        self._reextract("3")

        job = table.get_item(Key={"PK": "testset#ts1", "SK": "labeljob#run2"})["Item"]
        assert job["sectionClass"] == "Bank-statement"
        assert [int(p) for p in job["sectionPages"]] == [5, 3, 4]

    def test_an_authored_target_keeps_its_values(self, labeling_env):
        """Authored ground truth is never overwritten by a machine draft; the
        class correction lands and the harvest leaves the fields alone."""
        table, s3 = labeling_env
        before = self._seed(table, s3)

        result, run_input = self._reextract("3")
        self._run_pipeline(table, s3, run_input)
        test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": result["jobId"]}
        )

        after = _baseline_bytes(s3)
        target = "ts1/baseline/packet.pdf/sections/3/result.json"
        assert json.loads(after[target])["inference_result"] == {
            "Bank-checks_field": "old-3"
        }
        assert json.loads(after[target])["document_class"]["type"] == "Bank-statement"
        for key in before:
            if key != target:
                assert after[key] == before[key], f"{key} changed"

    def test_a_whole_document_class_on_a_packet_names_the_alternative(
        self, labeling_env
    ):
        """Refused as before (#1672), and the message says what to do instead."""
        table, s3 = labeling_env
        before = self._seed(table, s3)

        message = self._refused(None)

        assert "merge all 3 sections into one" in message
        assert "pass sectionId to re-extract a single section" in message
        assert _baseline_bytes(s3) == before

    @pytest.mark.parametrize(
        "section_id, document_class, reason",
        [
            ("9", "W2", "has no section '9'"),
            ("../1", "W2", "Invalid sectionId"),
            ("1/../2", "W2", "Invalid sectionId"),
            ("2", None, "needs a documentClass"),
            ("2", "W2;rm", "Invalid document class"),
        ],
    )
    def test_a_bad_request_writes_nothing(
        self, labeling_env, section_id, document_class, reason
    ):
        table, s3 = labeling_env
        before = self._seed(table, s3)

        assert reason in self._refused(section_id, document_class)
        assert _baseline_bytes(s3) == before

    @pytest.mark.parametrize(
        "broken, reason",
        [
            ({"split_document": {"page_indices": []}}, "records no pages"),
            ({"split_document": {}}, "records no pages"),
            ({"document_class": {}}, "has no class"),
            ({"document_class": None}, "has no class"),
        ],
    )
    def test_another_section_that_cannot_be_reproduced_refuses_the_run(
        self, labeling_env, broken, reason
    ):
        """Every section is rebuilt from its baseline, so one the run could not keep
        as it is would be regrouped or lost."""
        table, s3 = labeling_env
        self._seed(table, s3)
        key = "ts1/baseline/packet.pdf/sections/3/result.json"
        body = json.loads(
            s3.get_object(Bucket="test-set-bucket", Key=key)["Body"].read()
        )
        body.update(broken)
        s3.put_object(Bucket="test-set-bucket", Key=key, Body=json.dumps(body).encode())
        before = _baseline_bytes(s3)

        assert reason in self._refused("2")
        assert _baseline_bytes(s3) == before

    def test_a_grouping_too_large_for_object_metadata_is_refused(self, labeling_env):
        table, s3 = labeling_env
        packet = [(str(n), "C" * 90, "draft-machine", [n - 1]) for n in range(1, 41)]
        before = self._seed(table, s3, packet)

        assert "object metadata" in self._refused("2", "W2")
        assert _baseline_bytes(s3) == before

    def test_the_public_generate_operation_cannot_force_a_grouping(self, labeling_env):
        """``forced_sections`` is keyword-only; a ``documentSections`` key in the
        operation's input reaches nothing."""
        table, s3 = labeling_env
        self._seed(table, s3)

        with patch.object(test_set_index, "boto3") as mock_boto3:
            mock_lambda = MagicMock()
            mock_lambda.invoke.return_value = {
                "Payload": MagicMock(read=lambda: b'{"testRunId": "run3"}')
            }
            mock_boto3.client.return_value = mock_lambda
            test_set_index.generate_draft_labels(
                {
                    "input": {
                        "testSetId": "ts1",
                        "objectKeys": ["packet.pdf"],
                        "documentSections": '[["1","W2","0-5"]]',
                        "sectionId": "1",
                    }
                }
            )

        run_input = json.loads(mock_lambda.invoke.call_args.kwargs["Payload"])[
            "arguments"
        ]["input"]
        assert "documentSections" not in run_input
        job = table.get_item(Key={"PK": "testset#ts1", "SK": "labeljob#run3"})["Item"]
        assert "sectionId" not in job

    def test_a_single_section_document_keeps_the_whole_document_form(
        self, labeling_env
    ):
        """Unchanged: a forced class with no sectionId on one section."""
        table, s3 = labeling_env
        self._seed(table, s3, [("1", "Payslip", "draft-machine", [0, 1])])

        _result, run_input = self._reextract(None, "W2")

        assert run_input["documentClass"] == "W2"
        assert "documentSections" not in run_input


#: The #1699 fixtures (a three-section packet, the resolver call with the runner
#: stubbed, and a pipeline that builds the sections it was told to), reused rather
#: than copied.
_SECTION_FIXTURES = TestReextractOneSection()


def _fail_the_section_run(table, s3, run_input, run_id="run2"):
    """Run the section-scoped pipeline, then make it come back with the wrong class,
    which is what a pipeline that ignored the forced grouping produces."""
    _SECTION_FIXTURES._run_pipeline(table, s3, run_input, run_id=run_id)
    key = f"{run_id}/packet.pdf/sections/2/result.json"
    body = json.loads(s3.get_object(Bucket="output-bucket", Key=key)["Body"].read())
    body["document_class"] = {"type": "W2"}
    s3.put_object(Bucket="output-bucket", Key=key, Body=json.dumps(body))


def _reextract_on_a_legacy_set(section_id):
    """``_reextract`` for a set whose pointer names a run with no job record.

    The resolver reads that run's configuration through ``boto3``, which the stub
    replaces; the configuration is not what these tests are about.
    """
    with patch.object(
        test_set_index, "_resolve_set_config_version", return_value=(None, None)
    ):
        return _SECTION_FIXTURES._reextract(section_id)


@pytest.mark.unit
class TestReviewRunWithoutEarlierJobRecords:
    """#1728 item 1: which run a document is reviewed on when the set has no
    ``labeljob#`` record older than a failed section-scoped re-extract.

    Starting a job repoints the set's ``labelJobId`` at it, so the pointer names the
    failed run; falling back to the pointer made that run the review run, whose copy
    of the document may not have the baseline's sections.
    """

    def _queue_entry(self, s3):
        _build_queue_summaries(s3)
        result = test_set_index.get_annotation_queue({"testSetId": "ts1"}, None)
        return {d["objectKey"]: d for d in result["documents"]}

    def test_authored_ground_truth_has_no_review_run_after_a_failed_reextract(
        self, labeling_env
    ):
        """No drafting run ever processed the document, so it has no pipeline copy
        to review; the failed run's copy is not one."""
        table, s3 = labeling_env
        _SECTION_FIXTURES._seed(table, s3)

        result, run_input = _SECTION_FIXTURES._reextract("2")
        _fail_the_section_run(table, s3, run_input)
        job = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": result["jobId"]}
        )
        assert job["status"] == "FAILED"
        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert meta["labelJobId"] == "run2", "precondition: the pointer names it"

        assert self._queue_entry(s3)["packet.pdf"]["reviewObjectKey"] is None
        assert (
            test_set_index._claim_state_for_documents(
                "ts1", meta, [{"objectKey": "packet.pdf"}]
            )
            == {}
        )

    def test_a_legacy_drafting_run_stays_the_review_run_after_a_failed_reextract(
        self, labeling_env
    ):
        """A set drafted before job records existed names its run only through the
        pointer. Starting the re-extract overwrites that pointer, so the job keeps
        the run it replaced."""
        table, s3 = labeling_env
        _SECTION_FIXTURES._seed(table, s3)
        table.update_item(
            Key={"PK": "testset#ts1", "SK": "metadata"},
            UpdateExpression="SET labelJobId = :j",
            ExpressionAttributeValues={":j": "run0"},
        )
        table.put_item(
            Item={
                "PK": "doc#run0/packet.pdf",
                "SK": "none",
                "ObjectStatus": "COMPLETED",
            }
        )

        result, run_input = _reextract_on_a_legacy_set("2")
        _fail_the_section_run(table, s3, run_input)
        test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": result["jobId"]}
        )

        assert self._queue_entry(s3)["packet.pdf"]["reviewObjectKey"] == (
            "run0/packet.pdf"
        )

    def test_a_legacy_run_still_covers_the_documents_a_reextract_did_not_name(
        self, labeling_env
    ):
        """A successful one-document re-extract on a legacy set used to leave every
        other document with no review run at all, because the pointer fallback
        applied only while the set had no job records."""
        table, s3 = labeling_env
        _SECTION_FIXTURES._seed(table, s3)
        table.update_item(
            Key={"PK": "testset#ts1", "SK": "metadata"},
            UpdateExpression="SET labelJobId = :j, fileCount = :n",
            ExpressionAttributeValues={":j": "run0", ":n": 2},
        )
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/other.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/other.pdf/sections/1/result.json",
            Body=json.dumps(
                {"document_class": {"type": "W2"}, "labelSource": "draft-machine"}
            ).encode(),
        )
        for name in ("packet.pdf", "other.pdf"):
            table.put_item(
                Item={
                    "PK": f"doc#run0/{name}",
                    "SK": "none",
                    "ObjectStatus": "COMPLETED",
                }
            )

        result, run_input = _reextract_on_a_legacy_set("2")
        _SECTION_FIXTURES._run_pipeline(table, s3, run_input)
        job = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": result["jobId"]}
        )
        assert job["status"] == "COMPLETED"

        entries = self._queue_entry(s3)
        assert entries["packet.pdf"]["reviewObjectKey"] == "run2/packet.pdf"
        assert entries["other.pdf"]["reviewObjectKey"] == "run0/other.pdf"

    def test_a_replaced_pointer_that_names_a_recorded_job_is_not_a_legacy_run(
        self, labeling_env
    ):
        """Only a run with no job record of its own is a legacy drafting run. If the
        oldest record's replaced pointer names another recorded job (clock skew
        between two starts), that job covers only the documents it names."""
        table, _s3 = labeling_env
        for run_id, created, extra in (
            ("runA", "2000-01-01T00:00:00Z", {"previousLabelJobId": "runB"}),
            ("runB", "2000-01-02T00:00:00Z", {}),
        ):
            table.put_item(
                Item={
                    "PK": "testset#ts1",
                    "SK": f"labeljob#{run_id}",
                    "testSetId": "ts1",
                    "jobId": run_id,
                    "status": "COMPLETED",
                    "objectKeys": ["a.pdf"] if run_id == "runA" else ["b.pdf"],
                    "createdAt": created,
                    **extra,
                }
            )

        per_doc, default = test_set_index._run_id_by_object_key("ts1", {})

        assert per_doc == {"a.pdf": "runA", "b.pdf": "runB"}
        assert default is None


def _seed_running_job(table, job_id, object_keys, **extra):
    item = {
        "PK": "testset#ts1",
        "SK": f"labeljob#{job_id}",
        "testSetId": "ts1",
        "jobId": job_id,
        "status": "RUNNING",
        "total": len(object_keys),
        "labeled": 0,
        "objectKeys": object_keys,
        "createdAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    item.update(extra)
    table.put_item(Item=item)


@pytest.mark.unit
class TestHarvestErrorEndsTheJob:
    """#1728 item 4: a document whose results cannot be copied is not success.

    The harvest deliberately does not count such a document as pending, so that one
    that fails every time cannot hold the job open. Nor did it count it as failed,
    so a one-document job — every re-extract — ended COMPLETED with nothing written,
    and the editor reported the re-extract as done over unchanged fields.
    """

    def _seed_unreadable_result(self, table, s3, files=("a.pdf",)):
        _seed_test_set(table, "ts1", fileCount=len(files))
        sections = {
            # A section whose result object does not exist: get_object raises the
            # ordinary NoSuchKey, not one of the cases the harvest names.
            name: [{"Id": "1", "OutputJSONUri": f"s3://output-bucket/run1/{name}/gone"}]
            for name in files
        }
        _seed_completed_run(table, "run1", "ts1", list(files), sections)
        _seed_running_job(table, "run1", list(files))

    def test_a_one_document_job_whose_copy_raises_fails_with_the_reason(
        self, labeling_env
    ):
        table, s3 = labeling_env
        self._seed_unreadable_result(table, s3)

        result = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": "run1"}
        )

        assert result["status"] == "FAILED"
        assert result["labeled"] == 0
        assert "a.pdf" in result["error"]
        assert "could not be copied" in result["error"]
        assert result["failedDocuments"] == 1
        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]
        assert meta["labelJobStatus"] == "FAILED"

    def test_a_job_that_labeled_something_still_completes(self, labeling_env):
        """Unchanged: one document copied and one that raised is a partial success,
        and the one that raised is retried while the job is in flight."""
        table, s3 = labeling_env
        self._seed_unreadable_result(table, s3, files=("a.pdf", "b.pdf"))
        uri = _seed_pipeline_result(s3, "run1/b.pdf/sections/1/result.json", {"x": 1})
        table.update_item(
            Key={"PK": "doc#run1/b.pdf", "SK": "none"},
            UpdateExpression="SET Sections = :s",
            ExpressionAttributeValues={":s": [{"Id": "1", "OutputJSONUri": uri}]},
        )

        result = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": "run1"}
        )

        assert result["status"] == "COMPLETED"
        assert result["labeled"] == 1
        assert result["failedDocuments"] == 0


@pytest.mark.unit
class TestRegroupWhileALabelingJobRuns:
    """#1728 item 3: re-grouping a document is refused while a labeling job is still
    to write its labels.

    The harvest writes the run's sections over the baseline, so a grouping saved in
    between is overwritten by a whole-document run (and its extra sections pruned),
    and makes a section-scoped run fail. A job that has already written the
    document, a job on other documents and a job too old to finish do not block.
    """

    SINGLE = [("1", "Payslip", "draft-machine", [0, 1])]
    REGROUP = [
        {"sectionId": "1", "documentClass": "Payslip", "pageIndices": [0]},
        {"sectionId": "new", "documentClass": "W2", "pageIndices": [1]},
    ]

    def _regroup(self):
        return test_set_index.update_test_set_document_sections(
            {
                "input": {
                    "testSetId": "ts1",
                    "objectKey": "packet.pdf",
                    "sections": self.REGROUP,
                }
            }
        )

    def _start_whole_document_reextract(self, table, s3, status="RUNNING"):
        """A whole-document re-extract whose run has listed the document and has
        not finished processing it."""
        _SECTION_FIXTURES._seed(table, s3, self.SINGLE)
        result, _run_input = _SECTION_FIXTURES._reextract(None, "W2")
        table.put_item(
            Item={
                "PK": f"testrun#{result['jobId']}",
                "SK": "metadata",
                "TestSetId": "ts1",
                "Files": ["packet.pdf"],
                "Status": "RUNNING",
            }
        )
        table.put_item(
            Item={
                "PK": f"doc#{result['jobId']}/packet.pdf",
                "SK": "none",
                "ObjectStatus": status,
                "Sections": [],
            }
        )
        return result, _baseline_bytes(s3)

    def test_refused_while_a_reextract_is_still_to_write_the_document(
        self, labeling_env
    ):
        table, s3 = labeling_env
        _result, stamped = self._start_whole_document_reextract(table, s3)

        with pytest.raises(ValueError) as caught:
            self._regroup()

        message = str(caught.value)
        assert "packet.pdf" in message
        assert "still has labels to be written" in message
        assert "Edit Page Grouping again" in message
        assert _baseline_bytes(s3) == stamped

    def test_allowed_once_the_job_has_written_the_document(self, labeling_env):
        """The check drives the harvest first, so a run that has finished but that
        nobody has polled since does not block."""
        table, s3 = labeling_env
        result, _stamped = self._start_whole_document_reextract(table, s3)
        key = f"{result['jobId']}/packet.pdf/sections/1/result.json"
        s3.put_object(
            Bucket="output-bucket",
            Key=key,
            Body=json.dumps(
                {"document_class": {"type": "W2"}, "inference_result": {"x": "new"}}
            ),
        )
        uri = f"s3://output-bucket/{key}"
        table.update_item(
            Key={"PK": f"doc#{result['jobId']}/packet.pdf", "SK": "none"},
            UpdateExpression="SET ObjectStatus = :s, Sections = :sec",
            ExpressionAttributeValues={
                ":s": "COMPLETED",
                ":sec": [{"Id": "1", "OutputJSONUri": uri}],
            },
        )

        # The check harvests within QUEUE_HARVEST_TIME_BUDGET_SECONDS of real time.
        # This test is about the harvest having finished, not about the budget, so
        # lift it: on a slow runner the moto-backed pass can exceed 4s, stop early,
        # and leave the job looking in flight, which is a refusal this test does not
        # mean to measure.
        with patch.object(test_set_index, "QUEUE_HARVEST_TIME_BUDGET_SECONDS", 3600):
            written = self._regroup()

        assert [s["sectionId"] for s in written["sections"]] == ["1", "2"]
        job = table.get_item(
            Key={"PK": "testset#ts1", "SK": f"labeljob#{result['jobId']}"}
        )["Item"]
        assert job["status"] == "COMPLETED"

    @staticmethod
    def _seed_run_in_progress(table, run_id, files):
        """A run whose documents are all still processing, so harvesting its job
        leaves the job RUNNING. Without the run record the harvest fails the job,
        and a check that is never reached would pass for the wrong reason."""
        table.put_item(
            Item={
                "PK": f"testrun#{run_id}",
                "SK": "metadata",
                "TestSetId": "ts1",
                "Files": files,
                "Status": "RUNNING",
            }
        )
        for name in files:
            table.put_item(
                Item={
                    "PK": f"doc#{run_id}/{name}",
                    "SK": "none",
                    "ObjectStatus": "RUNNING",
                    "Sections": [],
                }
            )

    def _job_status(self, table, run_id):
        return table.get_item(Key={"PK": "testset#ts1", "SK": f"labeljob#{run_id}"})[
            "Item"
        ]["status"]

    def test_a_job_on_other_documents_does_not_block(self, labeling_env):
        table, s3 = labeling_env
        _SECTION_FIXTURES._seed(table, s3, self.SINGLE)
        self._seed_run_in_progress(table, "run9", ["other.pdf"])
        _seed_running_job(table, "run9", ["other.pdf"])

        assert len(self._regroup()["sections"]) == 2
        assert self._job_status(table, "run9") == "RUNNING"

    def test_a_job_too_old_to_finish_does_not_block(self, labeling_env):
        table, s3 = labeling_env
        _SECTION_FIXTURES._seed(table, s3, self.SINGLE)
        old = datetime.now(timezone.utc) - timedelta(
            hours=test_set_index.STALE_LABEL_JOB_HOURS + 1
        )
        self._seed_run_in_progress(table, "run9", ["packet.pdf"])
        _seed_running_job(
            table,
            "run9",
            ["packet.pdf"],
            createdAt=old.isoformat().replace("+00:00", "Z"),
        )

        assert len(self._regroup()["sections"]) == 2
        assert self._job_status(table, "run9") == "RUNNING"

    def test_a_job_that_wrote_this_document_and_waits_on_others_does_not_block(
        self, labeling_env
    ):
        table, s3 = labeling_env
        _SECTION_FIXTURES._seed(table, s3, self.SINGLE)
        self._seed_run_in_progress(table, "run9", ["other.pdf"])
        table.update_item(
            Key={"PK": "testrun#run9", "SK": "metadata"},
            UpdateExpression="SET Files = :f",
            ExpressionAttributeValues={":f": ["other.pdf", "packet.pdf"]},
        )
        _seed_running_job(
            table, "run9", ["other.pdf", "packet.pdf"], harvestedFiles=["packet.pdf"]
        )

        assert len(self._regroup()["sections"]) == 2
        assert self._job_status(table, "run9") == "RUNNING"

    def test_a_job_the_harvest_fails_does_not_block(self, labeling_env):
        """A job whose run record is gone is failed by the harvest without naming
        the document; it will never write it."""
        table, s3 = labeling_env
        _SECTION_FIXTURES._seed(table, s3, self.SINGLE)
        _seed_running_job(table, "run9", ["packet.pdf"])

        assert len(self._regroup()["sections"]) == 2
        assert self._job_status(table, "run9") == "FAILED"

    def test_a_section_reextract_in_flight_blocks_too(self, labeling_env):
        table, s3 = labeling_env
        before = _SECTION_FIXTURES._seed(table, s3)
        _result, run_input = _SECTION_FIXTURES._reextract("2")
        stamped = _baseline_bytes(s3)
        assert stamped != before
        table.put_item(
            Item={
                "PK": "testrun#run2",
                "SK": "metadata",
                "TestSetId": "ts1",
                "Files": [],
                "Status": "QUEUED",
            }
        )

        with pytest.raises(ValueError, match="still has labels to be written"):
            test_set_index.update_test_set_document_sections(
                {
                    "input": {
                        "testSetId": "ts1",
                        "objectKey": "packet.pdf",
                        "sections": [
                            {"sectionId": "1", "pageIndices": [0, 1]},
                            {"sectionId": "2", "pageIndices": [2]},
                            {"sectionId": "3", "pageIndices": [5, 3, 4]},
                        ],
                    }
                }
            )
        assert _baseline_bytes(s3) == stamped


@pytest.mark.unit
class TestWholeDocumentClassNotApplied:
    """#1728 item 6: a whole-document re-extract whose run did not apply the class.

    Only the classification step applies a forced class, and Bedrock Data Automation
    mode does not run it, so the run comes back classified by BDA. Writing that over
    the baseline replaced the class the reviewer had just corrected and reported the
    re-extract as done. It now fails the way a section re-extract does: nothing is
    written, and the error says why and what to do instead.
    """

    SINGLE = [("1", "Payslip", "draft-machine", [0, 1])]

    def _harvest_with_class(self, table, s3, returned_class, packet=None):
        _SECTION_FIXTURES._seed(table, s3, packet or self.SINGLE)
        result, run_input = _SECTION_FIXTURES._reextract(None, "W2")
        assert run_input["documentClass"] == "W2"
        stamped = _baseline_bytes(s3)
        key = f"{result['jobId']}/packet.pdf/sections/1/result.json"
        s3.put_object(
            Bucket="output-bucket",
            Key=key,
            Body=json.dumps(
                {
                    "document_class": {"type": returned_class},
                    "split_document": {"page_indices": [0, 1]},
                    "inference_result": {"new_field": "new"},
                }
            ),
        )
        _seed_completed_run(
            table,
            result["jobId"],
            "ts1",
            ["packet.pdf"],
            {"packet.pdf": [{"Id": "1", "OutputJSONUri": f"s3://output-bucket/{key}"}]},
        )
        job = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": result["jobId"]}
        )
        return job, stamped

    def test_a_run_that_ignored_the_class_writes_nothing_and_says_why(
        self, labeling_env
    ):
        table, s3 = labeling_env

        job, stamped = self._harvest_with_class(table, s3, "Payslip")

        assert job["status"] == "FAILED"
        assert "'Payslip'" in job["error"] and "'W2'" in job["error"]
        assert "Bedrock Data Automation" in job["error"]
        assert _baseline_bytes(s3) == stamped
        label = json.loads(stamped["ts1/baseline/packet.pdf/sections/1/result.json"])
        assert label["document_class"]["type"] == "W2"

    def test_a_run_that_applied_the_class_is_written(self, labeling_env):
        table, s3 = labeling_env

        job, _stamped = self._harvest_with_class(table, s3, "W2")

        assert job["status"] == "COMPLETED"
        label = json.loads(
            _baseline_bytes(s3)["ts1/baseline/packet.pdf/sections/1/result.json"]
        )
        assert label["inference_result"] == {"new_field": "new"}

    def test_authored_ground_truth_is_not_held_to_the_class(self, labeling_env):
        """Nothing of the run is written over authored ground truth, so what class
        it came back as does not matter: the correction stands and the job
        completes, as it does when the run applied the class."""
        table, s3 = labeling_env

        job, stamped = self._harvest_with_class(
            table, s3, "Payslip", packet=[("1", "Payslip", None, [0, 1])]
        )

        assert job["status"] == "COMPLETED"
        assert _baseline_bytes(s3) == stamped

    def test_the_job_records_the_class_it_forced(self, labeling_env):
        table, s3 = labeling_env
        _SECTION_FIXTURES._seed(table, s3, self.SINGLE)

        _SECTION_FIXTURES._reextract(None, "W2")

        job = table.get_item(Key={"PK": "testset#ts1", "SK": "labeljob#run2"})["Item"]
        assert job["forcedClass"] == "W2"


@pytest.mark.unit
class TestReviewFollowups1728:
    """Cases the PR #1737 review measured as wrong or untested."""

    SINGLE = TestWholeDocumentClassNotApplied.SINGLE

    def test_a_failed_whole_document_reextract_is_not_the_review_run(
        self, labeling_env
    ):
        """Its run has a copy of the document under the pipeline's own class, and
        the harvest never marks that copy as a test-set document, so a review saved
        on it would reach nothing."""
        table, s3 = labeling_env
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#run1",
                "testSetId": "ts1",
                "jobId": "run1",
                "status": "COMPLETED",
                "objectKeys": ["packet.pdf"],
                "createdAt": "2000-01-01T00:00:00Z",
            }
        )
        with patch.object(
            test_set_index, "_resolve_set_config_version", return_value=(None, None)
        ):
            job, _ = TestWholeDocumentClassNotApplied()._harvest_with_class(
                table, s3, "Payslip"
            )
        assert job["status"] == "FAILED"

        per_doc, _default = test_set_index._run_id_by_object_key("ts1", {})

        assert per_doc == {"packet.pdf": "run1"}

    def test_a_missing_result_is_a_copy_failure_not_an_ignored_class(
        self, labeling_env
    ):
        table, s3 = labeling_env
        _SECTION_FIXTURES._seed(table, s3, self.SINGLE)
        result, _run_input = _SECTION_FIXTURES._reextract(None, "W2")
        _seed_completed_run(
            table,
            result["jobId"],
            "ts1",
            ["packet.pdf"],
            {"packet.pdf": [{"Id": "1", "OutputJSONUri": "s3://output-bucket/gone"}]},
        )

        job = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": result["jobId"]}
        )

        assert job["status"] == "FAILED"
        assert "could not be copied" in job["error"]
        # The reason is S3's, not an artefact of reading a result that is not there.
        assert "NoSuchKey" in job["error"]
        assert "Bedrock Data Automation" not in job["error"]

    def test_every_section_must_come_back_as_the_forced_class(self, labeling_env):
        table, s3 = labeling_env
        _SECTION_FIXTURES._seed(table, s3, self.SINGLE)
        result, _run_input = _SECTION_FIXTURES._reextract(None, "W2")
        stamped = _baseline_bytes(s3)
        sections = []
        for sid, cls in (("1", "W2"), ("2", "Payslip")):
            key = f"{result['jobId']}/packet.pdf/sections/{sid}/result.json"
            s3.put_object(
                Bucket="output-bucket",
                Key=key,
                Body=json.dumps(
                    {"document_class": {"type": cls}, "inference_result": {"x": sid}}
                ),
            )
            sections.append({"Id": sid, "OutputJSONUri": f"s3://output-bucket/{key}"})
        _seed_completed_run(
            table, result["jobId"], "ts1", ["packet.pdf"], {"packet.pdf": sections}
        )

        job = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": result["jobId"]}
        )

        assert job["status"] == "FAILED"
        assert "'Payslip'" in job["error"]
        assert _baseline_bytes(s3) == stamped

    def test_the_legacy_run_survives_a_second_reextract(self, labeling_env):
        """The legacy run is the one the OLDEST job replaced; a later job's replaced
        pointer names the job before it."""
        table, _s3 = labeling_env
        for run_id, created, previous, keys in (
            ("run2", "2000-01-02T00:00:00Z", "run0", ["a.pdf"]),
            ("run3", "2000-01-03T00:00:00Z", "run2", ["b.pdf"]),
        ):
            table.put_item(
                Item={
                    "PK": "testset#ts1",
                    "SK": f"labeljob#{run_id}",
                    "testSetId": "ts1",
                    "jobId": run_id,
                    "status": "COMPLETED",
                    "objectKeys": keys,
                    "createdAt": created,
                    "previousLabelJobId": previous,
                }
            )

        per_doc, default = test_set_index._run_id_by_object_key("ts1", {})

        assert per_doc == {"a.pdf": "run2", "b.pdf": "run3"}
        assert default == "run0"


@pytest.mark.unit
class TestRegroupRefusalEdges:
    """More job shapes for the re-group refusal (#1728 item 3)."""

    _helpers = TestRegroupWhileALabelingJobRuns()

    def test_a_whole_set_job_with_no_named_documents_blocks(self, labeling_env):
        table, s3 = labeling_env
        _SECTION_FIXTURES._seed(table, s3, self._helpers.SINGLE)
        self._helpers._seed_run_in_progress(table, "run9", ["packet.pdf"])
        _seed_running_job(table, "run9", [])

        with pytest.raises(ValueError, match="still has labels to be written"):
            self._helpers._regroup()

    def test_a_job_that_gave_up_on_this_document_does_not_block(self, labeling_env):
        table, s3 = labeling_env
        _SECTION_FIXTURES._seed(table, s3, self._helpers.SINGLE)
        self._helpers._seed_run_in_progress(table, "run9", ["other.pdf"])
        table.update_item(
            Key={"PK": "testrun#run9", "SK": "metadata"},
            UpdateExpression="SET Files = :f",
            ExpressionAttributeValues={":f": ["other.pdf", "packet.pdf"]},
        )
        _seed_running_job(
            table, "run9", ["other.pdf", "packet.pdf"], failedFiles=["packet.pdf"]
        )

        assert len(self._helpers._regroup()["sections"]) == 2
        assert self._helpers._job_status(table, "run9") == "RUNNING"

    def test_a_harvest_that_raises_is_not_reported_as_progress(self, labeling_env):
        table, s3 = labeling_env
        _SECTION_FIXTURES._seed(table, s3, self._helpers.SINGLE)
        self._helpers._seed_run_in_progress(table, "run9", ["packet.pdf"])
        _seed_running_job(table, "run9", ["packet.pdf"])

        with patch.object(
            test_set_index, "_harvest_label_job", side_effect=RuntimeError("boom")
        ):
            with pytest.raises(ValueError) as caught:
                self._helpers._regroup()

        message = str(caught.value)
        assert "could not be checked" in message
        # Logged, not returned: an exception can carry account and resource names.
        assert "boom" not in message
        assert "Try again" in message
        assert "right now" not in message

    def test_every_job_shares_one_harvest_budget(self, labeling_env):
        """The save must answer inside the dispatcher's timeout, so two in-flight
        jobs do not each get a fresh harvest budget."""
        table, s3 = labeling_env
        _SECTION_FIXTURES._seed(table, s3, self._helpers.SINGLE)
        for run_id in ("run8", "run9"):
            self._helpers._seed_run_in_progress(table, run_id, ["other.pdf"])
            _seed_running_job(table, run_id, [])
        deadlines = []

        def record(job, deadline=None):
            deadlines.append(deadline)
            done = dict(job)
            done["status"] = "COMPLETED"
            return done

        with patch.object(test_set_index, "_harvest_label_job", side_effect=record):
            self._helpers._regroup()

        assert len(deadlines) == 2
        assert deadlines[0] == deadlines[1]
        assert deadlines[0] - time.monotonic() <= (
            test_set_index.QUEUE_HARVEST_TIME_BUDGET_SECONDS
        )


@pytest.mark.unit
class TestLegacyDraftingRunInSetResolvers:
    """#1746: when a set's pointer named a run with no job record, starting a
    re-extract repoints the pointer and keeps that run only as the job's
    ``previousLabelJobId``. The configuration and fingerprint resolvers count it, as
    the review-run resolver does, rather than resolving from the one-document run
    alone."""

    def _seed_reextracted_legacy_set(self, table, legacy_run, reextract_run=None):
        """Drafted by ``legacy_run`` (no job record), then one document re-extracted
        by ``runR``, whose job keeps the replaced pointer. ``reextract_run`` is the
        re-extract's run record, or None when it is gone."""
        _seed_test_set(table, "ts1", fileCount=2, labelJobId="runR")
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#runR",
                "testSetId": "ts1",
                "jobId": "runR",
                "status": "COMPLETED",
                "objectKeys": ["a.pdf"],
                "previousLabelJobId": "runL",
                "createdAt": "2026-01-02T00:00:00Z",
            }
        )
        table.put_item(Item={"PK": "testrun#runL", "SK": "metadata", **legacy_run})
        if reextract_run is not None:
            table.put_item(
                Item={"PK": "testrun#runR", "SK": "metadata", **reextract_run}
            )

    def test_the_drafting_runs_include_the_legacy_run_first(self, labeling_env):
        table, _ = labeling_env
        self._seed_reextracted_legacy_set(table, {"ConfigVersion": "prof-A"})
        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]

        assert test_set_index._drafting_run_ids("ts1", meta) == ["runL", "runR"]

    def test_a_reextract_under_another_profile_makes_the_set_mixed(self, labeling_env):
        table, _ = labeling_env
        self._seed_reextracted_legacy_set(
            table, {"ConfigVersion": "prof-A"}, {"ConfigVersion": "prof-B"}
        )
        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]

        assert test_set_index._resolve_set_config_version("ts1", meta) == (
            None,
            "mixed",
        )

    def test_the_legacy_run_names_the_profile_when_the_reextract_run_is_gone(
        self, labeling_env
    ):
        table, _ = labeling_env
        self._seed_reextracted_legacy_set(table, {"ConfigVersion": "prof-A"})
        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]

        assert test_set_index._resolve_set_config_version("ts1", meta) == (
            "prof-A",
            "drafting-run",
        )

    def test_an_unstamped_legacy_run_makes_the_fingerprint_partial(self, labeling_env):
        """The upgrade shape: labels drafted before the stamp existed, one document
        re-extracted after. The re-extract's fingerprint is not the set's."""
        table, _ = labeling_env
        self._seed_reextracted_legacy_set(
            table,
            {"ConfigVersion": "prof-A"},
            {"ConfigVersion": "prof-A", "ConfidenceFingerprint": "fpR"},
        )
        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]

        assert test_set_index._resolve_set_fingerprint("ts1", meta, "prof-A") == (
            None,
            "partial",
        )

    def test_a_differently_stamped_legacy_run_makes_the_fingerprint_mixed(
        self, labeling_env
    ):
        table, _ = labeling_env
        self._seed_reextracted_legacy_set(
            table,
            {"ConfigVersion": "prof-A", "ConfidenceFingerprint": "fpL"},
            {"ConfigVersion": "prof-A", "ConfidenceFingerprint": "fpR"},
        )
        meta = table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]

        assert test_set_index._resolve_set_fingerprint("ts1", meta, "prof-A") == (
            None,
            "mixed-revisions",
        )

    def test_a_replaced_pointer_naming_a_recorded_job_is_not_counted_twice(
        self, labeling_env
    ):
        table, _ = labeling_env
        for run_id, created, extra in (
            ("runA", "2000-01-01T00:00:00Z", {"previousLabelJobId": "runB"}),
            ("runB", "2000-01-02T00:00:00Z", {}),
        ):
            table.put_item(
                Item={
                    "PK": "testset#ts1",
                    "SK": f"labeljob#{run_id}",
                    "testSetId": "ts1",
                    "jobId": run_id,
                    "status": "COMPLETED",
                    "createdAt": created,
                    **extra,
                }
            )

        assert test_set_index._drafting_run_ids("ts1", {}) == ["runA", "runB"]

    def test_a_job_record_with_no_job_id_is_named_by_its_key(self, labeling_env):
        table, _ = labeling_env
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#runK",
                "testSetId": "ts1",
                "status": "COMPLETED",
                "createdAt": "2026-01-01T00:00:00Z",
            }
        )

        assert test_set_index._drafting_run_ids("ts1", {}) == ["runK"]

    def test_a_set_with_no_job_record_is_named_by_its_pointer(self, labeling_env):
        assert test_set_index._drafting_run_ids("ts1", {"labelJobId": "runL"}) == [
            "runL"
        ]
        assert test_set_index._drafting_run_ids("ts1", {}) == []


@pytest.mark.unit
class TestUndatedLabelJobIsStale:
    """#1746: a job record with no readable ``createdAt`` cannot be aged. Every job
    this resolver starts is stamped, so such a record is not a job in flight, and
    reading it as fresh let it block re-grouping and hold missing documents pending
    for good. A harvest whose write landed after a label reset deleted the job used
    to create one; it no longer can (#1757, :class:`TestHarvestAfterALabelReset`),
    and a record already in that shape is still read as stale."""

    def test_a_job_recreated_by_a_harvest_after_a_reset_does_not_block_regrouping(
        self, labeling_env
    ):
        table, s3 = labeling_env
        helpers = TestRegroupWhileALabelingJobRuns()
        _SECTION_FIXTURES._seed(table, s3, helpers.SINGLE)
        helpers._seed_run_in_progress(table, "run9", ["packet.pdf"])
        # The record as such a harvest left it: its own write, with no createdAt
        # and no document list.
        table.put_item(
            Item={
                "PK": "testset#ts1",
                "SK": "labeljob#run9",
                "status": "RUNNING",
                "labeled": 0,
                "harvestedFiles": [],
                "failedFiles": [],
            }
        )

        assert len(helpers._regroup()["sections"]) == 2

    @pytest.mark.parametrize("created", [None, "", "not-a-timestamp"])
    def test_an_undated_job_is_stale(self, created):
        job = {"jobId": "run9"}
        if created is not None:
            job["createdAt"] = created
        assert test_set_index._label_job_is_stale(job) is True

    def test_a_fresh_job_is_not_stale(self):
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        assert test_set_index._label_job_is_stale({"createdAt": now}) is False

    @staticmethod
    def _undate(table, run_id):
        table.update_item(
            Key={"PK": "testset#ts1", "SK": f"labeljob#{run_id}"},
            UpdateExpression="REMOVE createdAt",
        )

    def test_an_undated_job_does_not_block_regrouping(self, labeling_env):
        table, s3 = labeling_env
        helpers = TestRegroupWhileALabelingJobRuns()
        _SECTION_FIXTURES._seed(table, s3, helpers.SINGLE)
        helpers._seed_run_in_progress(table, "run9", ["packet.pdf"])
        _seed_running_job(table, "run9", ["packet.pdf"])
        self._undate(table, "run9")

        assert len(helpers._regroup()["sections"]) == 2

    def test_an_undated_job_gives_up_on_a_document_with_no_tracking_record(
        self, labeling_env
    ):
        table, _ = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        table.put_item(
            Item={
                "PK": "testrun#run9",
                "SK": "metadata",
                "TestSetId": "ts1",
                "Files": ["a.pdf"],
                "Status": "RUNNING",
            }
        )
        _seed_running_job(table, "run9", ["a.pdf"])
        self._undate(table, "run9")

        result = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": "run9"}
        )

        assert result["status"] == "FAILED"
        assert result["failedDocuments"] == 1


@pytest.mark.unit
class TestHarvestAfterALabelReset:
    """#1757: a label reset deletes a set's job records. A harvest that read a job
    before the reset and writes after it must not bring the record back: the
    recreated record has no ``createdAt`` and no document list, so it reads as a
    whole-set job, and its status write would put the set's label state back."""

    KEY = {"PK": "testset#ts1", "SK": "labeljob#run9"}

    def _job_read_then_reset(self, table):
        """The job as a harvest read it, after which the set's labels are reset."""
        job = table.get_item(Key=self.KEY)["Item"]
        test_set_index.reset_test_set_labels({"testSetId": "ts1"})
        # Non-vacuity: the reset really did delete the record the harvest holds.
        assert table.get_item(Key=self.KEY).get("Item") is None
        return job

    def _meta(self, table):
        return table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]

    def _seed_running(self, table, s3):
        helpers = TestRegroupWhileALabelingJobRuns()
        _SECTION_FIXTURES._seed(table, s3, helpers.SINGLE)
        helpers._seed_run_in_progress(table, "run9", ["packet.pdf"])
        _seed_running_job(table, "run9", ["packet.pdf"])
        return helpers

    def test_a_harvest_does_not_recreate_a_job_the_reset_deleted(self, labeling_env):
        table, s3 = labeling_env
        self._seed_running(table, s3)
        job = self._job_read_then_reset(table)

        with pytest.raises(test_set_index.ResourceNotFound):
            test_set_index._harvest_label_job(job, deadline=None)

        assert table.get_item(Key=self.KEY).get("Item") is None
        meta = self._meta(table)
        assert "labelJobStatus" not in meta
        assert meta["labelState"] == "unlabeled"

    def test_a_completed_harvest_does_not_mark_the_reset_set_drafted(
        self, labeling_env
    ):
        table, _s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        uri = _seed_pipeline_result(
            _s3, "run9/a.pdf/sections/1/result.json", {"vendor": "Acme"}
        )
        _seed_completed_run(
            table,
            "run9",
            "ts1",
            ["a.pdf"],
            {"a.pdf": [{"Id": "1", "OutputJSONUri": uri}]},
        )
        _seed_running_job(table, "run9", ["a.pdf"])
        job = self._job_read_then_reset(table)

        with pytest.raises(test_set_index.ResourceNotFound):
            test_set_index._harvest_label_job(job, deadline=None)

        assert table.get_item(Key=self.KEY).get("Item") is None
        meta = self._meta(table)
        assert meta["labelState"] == "unlabeled"
        assert "labelJobStatus" not in meta

    def test_failing_a_job_does_not_recreate_it(self, labeling_env):
        """With no run record the harvest fails the job, through its own write."""
        table, _s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        _seed_running_job(table, "run9", ["a.pdf"])
        job = self._job_read_then_reset(table)

        with pytest.raises(test_set_index.ResourceNotFound):
            test_set_index._harvest_label_job(job, deadline=None)

        assert table.get_item(Key=self.KEY).get("Item") is None
        assert "labelJobStatus" not in self._meta(table)

    def test_failing_a_job_that_still_exists_still_fails_it(self, labeling_env):
        table, _s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        _seed_running_job(table, "run9", ["a.pdf"])
        job = table.get_item(Key=self.KEY)["Item"]

        result = test_set_index._harvest_label_job(job, deadline=None)

        assert result["status"] == "FAILED"
        stored = table.get_item(Key=self.KEY)["Item"]
        assert stored["status"] == "FAILED"
        assert stored["createdAt"] == job["createdAt"]
        assert self._meta(table)["labelJobStatus"] == "FAILED"

    def test_a_reset_before_the_last_write_attempt_is_still_read_as_a_reset(
        self, labeling_env
    ):
        """The write budget's last attempt re-reads the record too, so a deletion
        that lands then is reported as the job being gone, not as a lost race."""
        table, s3 = labeling_env
        self._seed_running(table, s3)
        job = self._job_read_then_reset(table)

        with patch.object(test_set_index, "_MAX_HARVEST_WRITE_ATTEMPTS", 1):
            with pytest.raises(test_set_index.ResourceNotFound):
                test_set_index._harvest_label_job(job, deadline=None)

        assert table.get_item(Key=self.KEY).get("Item") is None

    def test_another_write_failure_while_failing_a_job_is_not_read_as_a_reset(
        self, labeling_env
    ):
        table, _s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        _seed_running_job(table, "run9", ["a.pdf"])
        job = table.get_item(Key=self.KEY)["Item"]
        throttled = test_set_index.DynamoDBError(
            "throttled", "ProvisionedThroughputExceededException"
        )

        with patch.object(
            test_set_index.db_client, "update_item", side_effect=throttled
        ):
            with pytest.raises(test_set_index.DynamoDBError) as caught:
                test_set_index._fail_label_job(job, "Labeling run failed")

        assert not isinstance(caught.value, test_set_index.ResourceNotFound)
        assert caught.value is throttled

    def _reset_before_harvesting(self, table, only_the_job=False):
        """Run the real harvest, with the reset landing just after the caller read
        the job. ``only_the_job`` deletes just the job record, the part of the
        reset this is about, for a caller that needs the baseline still there."""
        real = test_set_index._harvest_label_job

        def harvest(job, deadline=None):
            if only_the_job:
                table.delete_item(Key=self.KEY)
            else:
                test_set_index.reset_test_set_labels({"testSetId": "ts1"})
            return real(job, deadline=deadline)

        return patch.object(test_set_index, "_harvest_label_job", side_effect=harvest)

    def test_the_progress_poll_reports_the_job_gone(self, labeling_env):
        table, s3 = labeling_env
        self._seed_running(table, s3)

        with self._reset_before_harvesting(table):
            with pytest.raises(test_set_index.ResourceNotFound) as caught:
                test_set_index.get_draft_label_job(
                    {"testSetId": "ts1", "jobId": "run9"}
                )

        assert str(caught.value) == "Labeling job 'run9' not found"

        assert table.get_item(Key=self.KEY).get("Item") is None

    def test_the_queue_does_not_report_a_job_the_reset_deleted(self, labeling_env):
        table, s3 = labeling_env
        self._seed_running(table, s3)
        meta = self._meta(table)

        with self._reset_before_harvesting(table):
            reported = test_set_index._harvest_active_label_job("ts1", meta)

        assert reported is None
        assert table.get_item(Key=self.KEY).get("Item") is None

    def test_a_job_the_reset_deleted_does_not_block_regrouping(self, labeling_env):
        table, s3 = labeling_env
        helpers = self._seed_running(table, s3)

        with self._reset_before_harvesting(table, only_the_job=True):
            # Non-vacuity: the guard really reached the harvest.
            result = helpers._regroup()
            assert test_set_index._harvest_label_job.call_count == 1

        assert len(result["sections"]) == 2
        assert table.get_item(Key=self.KEY).get("Item") is None


@pytest.mark.unit
class TestFailedJobIsNotADraftingRun:
    """#1757: a labeling job ends FAILED only when it labeled nothing, so its run
    drafted none of the set's labels. Counting it as a drafting run let one failed
    re-extract under another profile make the set read as mixed, which leaves it
    with no single profile."""

    @staticmethod
    def _seed(table, jobs, runs):
        """``jobs``: (run id, status, extra) oldest first; ``runs``: run id ->
        run-record attributes."""
        _seed_test_set(table, "ts1", fileCount=2, labelJobId=jobs[-1][0])
        for day, (run_id, status, extra) in enumerate(jobs, start=1):
            table.put_item(
                Item={
                    "PK": "testset#ts1",
                    "SK": f"labeljob#{run_id}",
                    "testSetId": "ts1",
                    "jobId": run_id,
                    "status": status,
                    "createdAt": f"2026-01-{day:02d}T00:00:00Z",
                    **extra,
                }
            )
        for run_id, attrs in runs.items():
            table.put_item(Item={"PK": f"testrun#{run_id}", "SK": "metadata", **attrs})

    def _meta(self, table):
        return table.get_item(Key={"PK": "testset#ts1", "SK": "metadata"})["Item"]

    def _seed_failed_reextract(self, table, failed_profile="prof-B"):
        self._seed(
            table,
            [
                ("runA", "COMPLETED", {}),
                ("runF", "FAILED", {"objectKeys": ["a.pdf"]}),
            ],
            {
                "runA": {"ConfigVersion": "prof-A", "ConfidenceFingerprint": "fpA"},
                "runF": {
                    "ConfigVersion": failed_profile,
                    "ConfidenceFingerprint": "fpF",
                },
            },
        )

    def test_a_failed_job_is_not_a_drafting_run(self, labeling_env):
        table, _ = labeling_env
        self._seed_failed_reextract(table)

        assert test_set_index._drafting_run_ids("ts1", self._meta(table)) == ["runA"]

    def test_a_failed_reextract_under_another_profile_leaves_the_set_single(
        self, labeling_env
    ):
        table, _ = labeling_env
        self._seed_failed_reextract(table)

        assert test_set_index._resolve_set_config_version("ts1", self._meta(table)) == (
            "prof-A",
            "drafting-run",
        )

    def test_a_failed_reextract_does_not_mix_the_fingerprint(self, labeling_env):
        table, _ = labeling_env
        self._seed_failed_reextract(table, failed_profile="prof-A")

        assert test_set_index._resolve_set_fingerprint(
            "ts1", self._meta(table), "prof-A"
        ) == ("fpA", "drafting-run")

    @pytest.mark.parametrize("scope", [None, ["prof-A"]], ids=["unscoped", "in-scope"])
    def test_a_reviewer_is_refused_whatever_their_profile_scope(
        self, labeling_env, scope, caplog
    ):
        """Test-set work belongs to Annotators: a Reviewer-only caller is refused
        through the resolver's own access check, even with the set's drafting profile
        (or every profile) in scope, and the refusal is a `PermissionError`."""
        from idp_common.testset_scope import TestSetAccessDenied

        table, _ = labeling_env
        self._seed_failed_reextract(table)
        event = _caller("rev@example.com", "Reviewer")

        with (
            patch(
                "idp_common.config_scope.resolve_allowed_config_versions",
                return_value=scope,
            ),
            caplog.at_level("WARNING"),
        ):
            with pytest.raises(TestSetAccessDenied) as refused:
                test_set_index._assert_set_access(event, "ts1")
        assert isinstance(refused.value, PermissionError)
        assert "Forbidden" in caplog.text
        assert "ScopeProfile" not in self._meta(table)

    def test_the_review_run_is_unchanged(self, labeling_env):
        """#1737 already passed over a FAILED job when choosing a document's review
        run; leaving it out of the drafting runs must not move that choice."""
        table, _ = labeling_env
        self._seed_failed_reextract(table)

        assert test_set_index._run_id_by_object_key("ts1", self._meta(table)) == (
            {},
            "runA",
        )

    def test_a_failed_oldest_job_still_names_the_run_before_it(self, labeling_env):
        """A failed job's ``previousLabelJobId`` is still a record of the run that
        drafted the set before it."""
        table, _ = labeling_env
        self._seed(
            table,
            [("runF", "FAILED", {"previousLabelJobId": "runL"})],
            {"runF": {"ConfigVersion": "prof-B"}, "runL": {"ConfigVersion": "prof-A"}},
        )
        meta = self._meta(table)

        assert test_set_index._drafting_run_ids("ts1", meta) == ["runL"]
        assert test_set_index._resolve_set_config_version("ts1", meta) == (
            "prof-A",
            "drafting-run",
        )
        assert test_set_index._run_id_by_object_key("ts1", meta) == ({}, "runL")

    def test_a_job_still_in_flight_is_a_drafting_run(self, labeling_env):
        """Only a FAILED job is left out: a running re-extract is drafting labels."""
        table, _ = labeling_env
        self._seed(
            table,
            [("runA", "COMPLETED", {}), ("runR", "RUNNING", {"objectKeys": ["a.pdf"]})],
            {"runA": {"ConfigVersion": "prof-A"}, "runR": {"ConfigVersion": "prof-B"}},
        )

        assert test_set_index._resolve_set_config_version("ts1", self._meta(table)) == (
            None,
            "mixed",
        )


def _regroup_event(sections, object_key="a.pdf", groups=("Admin",)):
    return {
        "info": {"fieldName": "updateTestSetDocumentSections"},
        "arguments": {
            "input": {
                "testSetId": "ts1",
                "objectKey": object_key,
                "sections": sections,
            }
        },
        "identity": {
            "claims": {"cognito:groups": list(groups), "email": "admin@example.com"}
        },
    }


@pytest.mark.unit
class TestExtractedAsClass:
    """#1816: the class a section's fields were extracted under, kept on its label.

    A regroup that changes a section's class records the class its fields were
    extracted under as ``extractedAsClass``; it follows the fields through the
    renumbering, survives a second change, goes when the class is changed back, and is
    returned per section. Driven through the handler, on real (moto) S3.
    """

    KEY = "ts1/baseline/a.pdf/sections/{}/result.json"

    def _seed(self, s3, sections=None):
        sections = sections or {
            "1": ("Invoice", [0, 1], "reviewed-human"),
            "2": ("W2", [2], "draft-machine"),
        }
        for sid, (cls, pages, source) in sections.items():
            s3.put_object(
                Bucket="test-set-bucket",
                Key=self.KEY.format(sid),
                Body=json.dumps(
                    {
                        "document_class": {"type": cls},
                        "split_document": {"page_indices": pages},
                        "inference_result": {"field": f"value-from-{sid}"},
                        "labelSource": source,
                    }
                ).encode(),
            )

    def _label(self, s3, sid):
        return json.loads(
            s3.get_object(Bucket="test-set-bucket", Key=self.KEY.format(sid))[
                "Body"
            ].read()
        )

    @staticmethod
    def _regroup(*sections):
        return test_set_index.handler(
            _regroup_event(
                [
                    {"sectionId": sid, "documentClass": cls, "pageIndices": pages}
                    for sid, cls, pages in sections
                ]
            ),
            None,
        )

    def test_the_first_change_records_the_class_the_fields_came_from(self, drafts_env):
        _table, s3, _store, _label = drafts_env
        self._seed(s3)

        result = self._regroup(("1", "W2", [0, 1]), ("2", "W2", [2]))

        assert self._label(s3, "1")["extractedAsClass"] == "Invoice"
        assert "extractedAsClass" not in self._label(s3, "2")
        assert [s["extractedAsClass"] for s in result["sections"]] == ["Invoice", None]

    def test_a_second_change_keeps_the_first_class(self, drafts_env):
        _table, s3, _store, _label = drafts_env
        self._seed(s3)

        self._regroup(("1", "W2", [0, 1]), ("2", "W2", [2]))
        result = self._regroup(("1", "Payslip", [0, 1]), ("2", "W2", [2]))

        assert self._label(s3, "1")["extractedAsClass"] == "Invoice"
        assert self._label(s3, "1")["document_class"]["type"] == "Payslip"
        assert result["sections"][0]["extractedAsClass"] == "Invoice"

    def test_changing_back_removes_it(self, drafts_env):
        _table, s3, _store, _label = drafts_env
        self._seed(s3)

        self._regroup(("1", "W2", [0, 1]), ("2", "W2", [2]))
        self._regroup(("1", "Payslip", [0, 1]), ("2", "W2", [2]))
        result = self._regroup(("1", "Invoice", [0, 1]), ("2", "W2", [2]))

        assert "extractedAsClass" not in self._label(s3, "1")
        assert result["sections"][0]["extractedAsClass"] is None

    def test_a_save_that_changes_only_another_section_keeps_it(self, drafts_env):
        _table, s3, _store, _label = drafts_env
        self._seed(s3)

        self._regroup(("1", "W2", [0, 1]), ("2", "W2", [2]))
        self._regroup(("1", "W2", [0, 1]), ("2", "Invoice", [2]))

        assert self._label(s3, "1")["extractedAsClass"] == "Invoice"
        assert self._label(s3, "2")["extractedAsClass"] == "W2"

    def test_it_follows_the_fields_when_pages_move_and_sections_are_renumbered(
        self, drafts_env
    ):
        _table, s3, _store, _label = drafts_env
        self._seed(s3)

        self._regroup(("1", "W2", [0, 1]), ("2", "W2", [2]))
        # Page 0 joins section 2, which now starts first: it is written as section 1,
        # and the old section 1, with its fields and its record, as section 2.
        result = self._regroup(("1", "W2", [1]), ("2", "W2", [0, 2]))

        first, second = self._label(s3, "1"), self._label(s3, "2")
        assert first["inference_result"] == {"field": "value-from-2"}
        assert "extractedAsClass" not in first
        assert second["inference_result"] == {"field": "value-from-1"}
        assert second["extractedAsClass"] == "Invoice"
        assert [s["extractedAsClass"] for s in result["sections"]] == [None, "Invoice"]

    def test_an_added_section_records_nothing(self, drafts_env):
        _table, s3, _store, _label = drafts_env
        self._seed(s3)

        self._regroup(("1", "Invoice", [0]), ("9", "W2", [1]), ("2", "W2", [2]))

        added = self._label(s3, "2")
        assert added["inference_result"] == {}
        assert "extractedAsClass" not in added

    def test_a_draft_follows_with_the_same_record(self, drafts_env):
        """The editor opens a section's draft when it has one, so a draft saved before
        the regroup is rewritten with the record, and without it once changed back."""
        _table, s3, store, _label = drafts_env
        self._seed(s3)
        test_set_index.handler(
            _draft_event(
                ["Admin"],
                "admin@example.com",
                sectionId="1",
                data=json.dumps({"inference_result": {"field": "edited"}}),
            ),
            None,
        )

        def draft_of_1():
            (entry,) = [
                d
                for d in store.get("ts1", "a.pdf")["sectionDrafts"]
                if d["section_id"] == "1"
            ]
            return json.loads(
                s3.get_object(Bucket="test-set-bucket", Key=entry["s3_key"])[
                    "Body"
                ].read()
            )

        self._regroup(("1", "W2", [0, 1]), ("2", "W2", [2]))
        assert draft_of_1()["extractedAsClass"] == "Invoice"
        assert draft_of_1()["inference_result"] == {"field": "edited"}

        self._regroup(("1", "Invoice", [0, 1]), ("2", "W2", [2]))
        assert "extractedAsClass" not in draft_of_1()

    def _save_draft_of_1(self):
        test_set_index.handler(
            _draft_event(
                ["Admin"],
                "admin@example.com",
                sectionId="1",
                data=json.dumps({"inference_result": {"field": "edited"}}),
            ),
            None,
        )

    @staticmethod
    def _draft_of_1(s3, store):
        (entry,) = [
            d
            for d in store.get("ts1", "a.pdf")["sectionDrafts"]
            if d["section_id"] == "1"
        ]
        return json.loads(
            s3.get_object(Bucket="test-set-bucket", Key=entry["s3_key"])["Body"].read()
        )

    def test_a_write_back_clears_it_from_the_sections_draft_too(self, drafts_env):
        """The editor opens a section's draft when it has one, and a re-extract keeps
        drafts: a draft still naming the old class would bring the note back over the
        re-extracted section."""
        _table, s3, store, _label = drafts_env
        self._seed(
            s3,
            {
                "1": ("Invoice", [0, 1], "draft-machine"),
                "2": ("W2", [2], "draft-machine"),
            },
        )
        self._save_draft_of_1()
        self._regroup(("1", "W2", [0, 1]), ("2", "W2", [2]))
        assert self._draft_of_1(s3, store)["extractedAsClass"] == "Invoice"
        s3.put_object(
            Bucket="output-bucket",
            Key="run/a.pdf/sections/1/result.json",
            Body=json.dumps(
                {
                    "document_class": {"type": "W2"},
                    "split_document": {"page_indices": [0, 1]},
                    "inference_result": {"w2": "new"},
                }
            ).encode(),
        )

        test_set_index._write_draft_labels_for_doc(
            "test-set-bucket",
            "ts1",
            "a.pdf",
            [
                {
                    "Id": "1",
                    "OutputJSONUri": "s3://output-bucket/run/a.pdf/sections/1/result.json",
                }
            ],
            only_section_id="1",
            only_section_expected=("W2", [0, 1]),
        )

        assert "extractedAsClass" not in self._label(s3, "1")
        draft = self._draft_of_1(s3, store)
        assert "extractedAsClass" not in draft
        # The draft keeps the reviewer's edits, as a re-extract keeps drafts.
        assert draft["inference_result"] == {"field": "edited"}
        assert self._label(s3, "2").get("extractedAsClass") is None

    def test_an_uploaded_labels_class_correction_clears_it_and_its_drafts(
        self, drafts_env
    ):
        """``uploaded`` is authored ground truth too: the harvest never writes it, so
        the class correction is the re-extract's last word on it."""
        _table, s3, store, _label = drafts_env
        self._seed(
            s3,
            {"1": ("Invoice", [0, 1], "uploaded"), "2": ("W2", [2], "draft-machine")},
        )
        self._save_draft_of_1()
        self._regroup(("1", "W2", [0, 1]), ("2", "W2", [2]))
        assert self._label(s3, "1")["extractedAsClass"] == "Invoice"

        test_set_index._set_baseline_document_class(
            "test-set-bucket",
            "ts1",
            "a.pdf",
            "W2",
            ["ts1/baseline/a.pdf/sections/1/result.json"],
            editor=LabelEditor(name="au@example.com"),
        )

        label = self._label(s3, "1")
        assert label["labelSource"] == "uploaded"
        assert "extractedAsClass" not in label
        assert "extractedAsClass" not in self._draft_of_1(s3, store)


@pytest.mark.unit
class TestReextractClearsExtractedAsClass:
    """#1816: a re-extract of a section ends its ``extractedAsClass``.

    A draft or reviewed section keeps it until the harvest writes the run's fields
    back; authored ground truth, which the harvest never writes, loses it when the
    re-extract corrects its class.
    """

    def _seed_stamped(self, table, s3):
        helper = TestReextractOneSection()
        helper._seed(table, s3)
        for sid, stamp in (("1", "Invoice"), ("2", "Invoice"), ("3", "Invoice")):
            key = f"ts1/baseline/packet.pdf/sections/{sid}/result.json"
            body = json.loads(
                s3.get_object(Bucket="test-set-bucket", Key=key)["Body"].read()
            )
            body["extractedAsClass"] = stamp
            s3.put_object(
                Bucket="test-set-bucket", Key=key, Body=json.dumps(body).encode()
            )
        return helper

    @staticmethod
    def _label(s3, sid):
        key = f"ts1/baseline/packet.pdf/sections/{sid}/result.json"
        return json.loads(
            s3.get_object(Bucket="test-set-bucket", Key=key)["Body"].read()
        )

    @pytest.mark.parametrize("sid", ["1", "2"])
    def test_a_draft_or_reviewed_section_keeps_it_until_the_write_back(
        self, labeling_env, sid
    ):
        table, s3 = labeling_env
        helper = self._seed_stamped(table, s3)

        result, run_input = helper._reextract(sid)
        # The run has not finished: the fields on the label are still the old ones.
        assert self._label(s3, sid)["extractedAsClass"] == "Invoice"

        helper._run_pipeline(table, s3, run_input)
        test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": result["jobId"]}
        )

        written = self._label(s3, sid)
        assert written["inference_result"] == {"new_field": f"new-{sid}"}
        assert "extractedAsClass" not in written
        # Every other section keeps its own.
        for other in {"1", "2", "3"} - {sid}:
            assert self._label(s3, other)["extractedAsClass"] == "Invoice"

    def test_authored_ground_truth_loses_it_when_its_class_is_corrected(
        self, labeling_env
    ):
        table, s3 = labeling_env
        helper = self._seed_stamped(table, s3)

        helper._reextract("3")

        authored = self._label(s3, "3")
        assert "labelSource" not in authored
        assert authored["inference_result"] == {"Bank-checks_field": "old-3"}
        assert "extractedAsClass" not in authored
        assert self._label(s3, "1")["extractedAsClass"] == "Invoice"


@pytest.mark.unit
class TestReextractDiscardsTheSectionsDraft:
    """D34: a re-extract that writes a section back deletes that section's draft.

    The editor opens a section's draft in place of its label, and Process Changes
    applies it, so a kept draft would put the edits made over the old fields back
    over the re-extracted ones. A Generate draft labels run keeps drafts, and every
    other section's draft is untouched. Real handlers (reextractTestSetDocument,
    generateDraftLabels, then the getDraftLabelJob harvest) on moto S3/DynamoDB.
    """

    EDITED = {"inference_result": {"field": "edited"}}

    def _seed(self, drafts_env):
        table, s3, store, _label = drafts_env
        helper = TestReextractOneSection()
        helper._seed(table, s3)
        store.upsert_summary(
            "ts1",
            {
                "objectKey": "packet.pdf",
                "inputKey": "ts1/input/packet.pdf",
                "labelSource": "draft-machine",
            },
        )
        labels = test_set_index._labels()
        for sid in ("1", "2"):
            labels.save_draft(
                "ts1",
                "packet.pdf",
                sid,
                {**self.EDITED, "extractedAsClass": "Old"},
                0,
                editor=LabelEditor(name="ann", email="ann@example.com"),
            )
        return helper, table, s3

    @staticmethod
    def _draft(sid):
        labels = test_set_index._labels()
        found = [d for d in labels.drafts("ts1", "packet.pdf") if d.section_id == sid]
        if not found:
            return None
        body = labels.s3.get_object(Bucket=labels.bucket, Key=found[0].s3_key)
        return json.loads(body["Body"].read())

    @staticmethod
    def _label(s3, sid):
        key = f"ts1/baseline/packet.pdf/sections/{sid}/result.json"
        return json.loads(
            s3.get_object(Bucket="test-set-bucket", Key=key)["Body"].read()
        )

    def test_the_written_sections_draft_is_gone_and_the_others_kept(self, drafts_env):
        helper, table, s3 = self._seed(drafts_env)

        result, run_input = helper._reextract("2")
        # Not yet written back: the draft is still there.
        assert self._draft("2") is not None
        helper._run_pipeline(table, s3, run_input)
        job = test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": result["jobId"]}
        )

        assert job["status"] == "COMPLETED"
        assert self._label(s3, "2")["inference_result"] == {"new_field": "new-2"}
        assert self._draft("2") is None
        assert _draft_keys(s3, "ts1/drafts/packet.pdf/sections/2/") == []
        # Section 1 was not written back, so its draft is exactly as saved.
        assert self._draft("1") == {**self.EDITED, "extractedAsClass": "Old"}
        assert len(_draft_keys(s3, "ts1/drafts/packet.pdf/sections/1/")) == 1

    def test_a_generate_draft_labels_run_keeps_the_draft(self, drafts_env):
        helper, table, s3 = self._seed(drafts_env)

        with patch.object(test_set_index, "boto3") as mock_boto3:
            mock_lambda = MagicMock()
            mock_lambda.invoke.return_value = {
                "Payload": MagicMock(
                    read=lambda: json.dumps({"testRunId": "run3"}).encode()
                )
            }
            mock_boto3.client.return_value = mock_lambda
            result = test_set_index.generate_draft_labels(
                {"input": {"testSetId": "ts1", "objectKeys": ["packet.pdf"]}}
            )
        key = "run3/packet.pdf/sections/2/result.json"
        s3.put_object(
            Bucket="output-bucket",
            Key=key,
            Body=json.dumps(
                {
                    "document_class": {"type": "W2"},
                    "split_document": {"page_indices": [2]},
                    "inference_result": {"new_field": "new-2"},
                }
            ),
        )
        _seed_completed_run(
            table,
            "run3",
            "ts1",
            ["packet.pdf"],
            {"packet.pdf": [{"Id": "2", "OutputJSONUri": f"s3://output-bucket/{key}"}]},
        )
        test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": result["jobId"]}
        )

        assert self._label(s3, "2")["inference_result"] == {"new_field": "new-2"}
        # Kept, losing only the class stamp the run's output no longer matches.
        assert self._draft("2") == self.EDITED
        assert self._draft("1") == {**self.EDITED, "extractedAsClass": "Old"}

    def test_a_whole_document_reextract_deletes_its_draft_too(self, drafts_env):
        table, s3, store, _label = drafts_env
        helper = TestReextractOneSection()
        helper._seed(table, s3, [("1", "Invoice", "draft-machine", [0, 1])])
        store.upsert_summary(
            "ts1",
            {
                "objectKey": "packet.pdf",
                "inputKey": "ts1/input/packet.pdf",
                "labelSource": "draft-machine",
            },
        )
        test_set_index._labels().save_draft(
            "ts1",
            "packet.pdf",
            "1",
            self.EDITED,
            0,
            editor=LabelEditor(name="ann", email="ann@example.com"),
        )

        result, run_input = helper._reextract(None, document_class="W2")
        assert "documentSections" not in run_input
        key = "run2/packet.pdf/sections/1/result.json"
        s3.put_object(
            Bucket="output-bucket",
            Key=key,
            Body=json.dumps(
                {
                    "document_class": {"type": "W2"},
                    "split_document": {"page_indices": [0, 1]},
                    "inference_result": {"new_field": "new-1"},
                }
            ),
        )
        _seed_completed_run(
            table,
            "run2",
            "ts1",
            ["packet.pdf"],
            {"packet.pdf": [{"Id": "1", "OutputJSONUri": f"s3://output-bucket/{key}"}]},
        )
        test_set_index.get_draft_label_job(
            {"testSetId": "ts1", "jobId": result["jobId"]}
        )

        assert self._label(s3, "1")["inference_result"] == {"new_field": "new-1"}
        assert self._draft("1") is None
        assert _draft_keys(s3, "ts1/drafts/packet.pdf/") == []


@pytest.mark.unit
class TestAZipUploadNamesAnArchiveAndDoesNotPlaceIt:
    """Both zip-upload operations put the archive at `<test_set_id>/<fileName>`,
    the one depth the extractor acts on. A path in `fileName` would choose a
    different key inside the set, such as a published version's baseline snapshot."""

    @pytest.mark.parametrize(
        "file_name",
        [
            "versions/1/baseline/doc.pdf/sections/1/result.json.zip",
            "input/x.zip",
            "../other-set/x.zip",
            "a\\b.zip",
        ],
    )
    def test_a_path_is_refused_when_creating_a_set(self, create_env, file_name):
        table, _sqs, _queue_url, _s3 = create_env

        with pytest.raises(ValueError, match="file name, not a path"):
            test_set_index.add_test_set_from_upload(
                {"input": {"fileName": file_name, "name": "new-set"}}
            )

        assert "Item" not in table.get_item(
            Key={"PK": "testset#new-set", "SK": "metadata"}
        )

    @pytest.mark.parametrize(
        "file_name", ["versions/1/baseline/x.zip", "input/x.zip", "../x.zip"]
    )
    def test_a_path_is_refused_when_appending(self, create_env, file_name):
        table, _sqs, _queue_url, _s3 = create_env
        _existing_set(table)

        with pytest.raises(ValueError, match="file name, not a path"):
            test_set_index.add_documents_to_test_set_from_upload(
                {"input": {"testSetId": "my-set", "fileName": file_name}}
            )

        # Refused before the set is moved to UPDATING.
        assert _row(table)["status"] == "COMPLETED"

    def test_a_plain_name_still_lands_at_the_set_root(self, create_env):
        table, _sqs, _queue_url, _s3 = create_env
        _existing_set(table)

        result = test_set_index.add_documents_to_test_set_from_upload(
            {"input": {"testSetId": "my-set", "fileName": "more.zip"}}
        )

        assert result["objectKey"] == "my-set/more.zip"


# One request per operation that writes a test-set document's ground truth, and the
# function its dispatch branch hands the request to.
_GROUND_TRUTH_WRITES = {
    "saveTestSetDocumentSection": (
        {"sectionId": "1", "data": json.dumps({"inference_result": {"total": "9"}})},
        "save_test_set_document_section",
    ),
    "saveTestSetDocumentSectionDraft": (
        {"sectionId": "1", "data": json.dumps({"inference_result": {"total": "9"}})},
        "save_test_set_document_section_draft",
    ),
    "updateTestSetDocumentSections": (
        {
            "input": {
                "testSetId": "ts1",
                "objectKey": "a.pdf",
                "sections": [
                    {"sectionId": "1", "documentClass": "Other", "pageIndices": [0]}
                ],
            }
        },
        "update_test_set_document_sections",
    ),
    "reextractTestSetDocument": (
        {"input": {"testSetId": "ts1", "objectKey": "a.pdf", "documentClass": "Other"}},
        "reextract_test_set_document",
    ),
}


def _ground_truth_event(field, groups, email):
    arguments = {"testSetId": "ts1", "objectKey": "a.pdf"}
    arguments.update(_GROUND_TRUTH_WRITES[field][0])
    return {
        "info": {"fieldName": field},
        "arguments": arguments,
        "identity": {"claims": {"cognito:groups": list(groups), "email": email}},
    }


@pytest.mark.unit
class TestGroundTruthWritesOnAReviewCopy:
    """A document with a review copy is completed by Admins and Annotators, so an
    Author is refused every write to its labels, not only the draft save."""

    def test_the_guarded_operations_are_every_ground_truth_write(self):
        # Derived from the resolver's own list, which must name every write; the
        # table above must cover it exactly, or a listed field goes untested.
        assert set(test_set_index.GROUND_TRUTH_WRITE_FIELDS) == set(
            _GROUND_TRUTH_WRITES
        )
        assert test_set_index.GROUND_TRUTH_WRITE_FIELDS

    def test_every_per_document_save_is_listed_and_calls_the_check(self):
        """The list is closed over the dispatch: every branch that holds a caller to
        the document's assignee is a per-document write, and each one either is in
        GROUND_TRUTH_WRITE_FIELDS and calls the check, or is the one that writes no
        label (skipping a document hands it back to the queue)."""
        source = pathlib.Path(test_set_index.__file__).read_text(encoding="utf-8")
        dispatch = source[source.index("def _dispatch(") :]
        dispatch = dispatch[: dispatch.index("\ndef ")]
        branches = re.split(r"\n    (?:el)?if field_name == ", dispatch)[1:]
        per_document = {}
        for branch in branches:
            field = branch.split('"')[1]
            if "_assert_assignee(" in branch:
                per_document[field] = "_assert_author_may_edit(" in branch
        writes_no_label = {"releaseTestSetDocument"}
        assert set(per_document) - writes_no_label == set(
            test_set_index.GROUND_TRUTH_WRITE_FIELDS
        )
        for field in test_set_index.GROUND_TRUTH_WRITE_FIELDS:
            assert per_document[field], f"{field} does not call _assert_author_may_edit"

    @pytest.mark.parametrize("field", sorted(_GROUND_TRUTH_WRITES))
    def test_an_author_is_refused_a_document_with_a_review_copy(
        self, drafts_env, field, caplog
    ):
        _table, s3, _store, label = drafts_env
        with (
            patch.object(test_set_index, "_has_review_copy", return_value=True),
            patch.object(test_set_index, "_refresh_summary"),
            caplog.at_level("WARNING"),
        ):
            with pytest.raises(
                test_set_index.ResourceAccessDenied, match="review copy"
            ):
                test_set_index.handler(
                    _ground_truth_event(field, ["Author"], "au@example.com"), None
                )
        assert _stored_label(s3) == label
        assert _draft_keys(s3) == []
        assert "Denied" in caplog.text

    @pytest.mark.parametrize("field", sorted(_GROUND_TRUTH_WRITES))
    def test_an_author_reaches_authored_ground_truth(self, drafts_env, field):
        worker = _GROUND_TRUTH_WRITES[field][1]
        with (
            patch.object(test_set_index, "_has_review_copy", return_value=False),
            patch.object(test_set_index, "_refresh_summary"),
            patch.object(test_set_index, worker, return_value={}) as called,
        ):
            test_set_index.handler(
                _ground_truth_event(field, ["Author"], "au@example.com"), None
            )
        called.assert_called_once()

    @pytest.mark.parametrize("field", sorted(_GROUND_TRUTH_WRITES))
    @pytest.mark.parametrize(
        "groups, email",
        [(["Admin"], "admin@example.com"), (["Annotator"], "ann@example.com")],
        ids=["admin", "annotator"],
    )
    def test_admins_and_the_assigned_annotator_still_edit_a_review_copy(
        self, drafts_env, field, groups, email
    ):
        worker = _GROUND_TRUTH_WRITES[field][1]
        with (
            patch.object(test_set_index, "_has_review_copy", return_value=True),
            patch.object(test_set_index, "_refresh_summary"),
            patch.object(test_set_index, worker, return_value={}) as called,
        ):
            test_set_index.handler(_ground_truth_event(field, groups, email), None)
        called.assert_called_once()


def _draft_labels_event(groups, **extra):
    run_input = {"testSetId": "ts1", "objectKeys": ["a.pdf"]}
    run_input.update(extra)
    return {
        "info": {"fieldName": "generateDraftLabels"},
        "arguments": {"input": run_input},
        "identity": {
            "claims": {"cognito:groups": list(groups), "email": "u@example.com"}
        },
    }


@pytest.mark.unit
class TestForcedClassOnDraftLabels:
    """generateDraftLabels with a documentClass is the re-extract after a class
    correction, so it is held to the rule reextractTestSetDocument applies."""

    def _run(self, event, *, review_copy):
        with (
            patch.object(test_set_index, "_has_review_copy", return_value=review_copy),
            patch.object(test_set_index, "_assert_named_profile_in_scope"),
            patch.object(
                test_set_index, "generate_draft_labels", return_value={}
            ) as called,
        ):
            test_set_index.handler(event, None)
        return called

    def test_an_author_is_refused_a_forced_class_on_a_review_copy(self):
        with pytest.raises(test_set_index.ResourceAccessDenied, match="review copy"):
            self._run(
                _draft_labels_event(["Author"], documentClass="W2"), review_copy=True
            )

    def test_an_author_forces_a_class_on_authored_ground_truth(self):
        called = self._run(
            _draft_labels_event(["Author"], documentClass="W2"), review_copy=False
        )
        called.assert_called_once()

    @pytest.mark.parametrize("groups", [["Admin"], ["Admin", "Author"]])
    def test_an_admin_forces_a_class_on_a_review_copy(self, groups):
        called = self._run(
            _draft_labels_event(groups, documentClass="W2"), review_copy=True
        )
        called.assert_called_once()

    @pytest.mark.parametrize("groups", [["Author"], ["Admin"]])
    @pytest.mark.parametrize("keys", [[], ["a.pdf", "b.pdf"]], ids=["none", "two"])
    def test_a_forced_class_for_other_than_one_document_is_refused_unread(
        self, groups, keys
    ):
        # The one-document rule comes before the review-copy lookup, so a long key
        # list costs no read per key; generate_draft_labels refuses it the same way.
        event = _draft_labels_event(groups, documentClass="W2")
        event["arguments"]["input"]["objectKeys"] = keys
        with (
            patch.object(test_set_index, "_has_review_copy") as looked_up,
            patch.object(test_set_index, "_assert_named_profile_in_scope"),
            patch.object(test_set_index, "generate_draft_labels") as called,
        ):
            with pytest.raises(ValueError, match="exactly one objectKey"):
                test_set_index.handler(event, None)
        looked_up.assert_not_called()
        called.assert_not_called()

    def test_draft_labeling_without_a_forced_class_is_unchanged(self):
        called = self._run(_draft_labels_event(["Author"]), review_copy=True)
        called.assert_called_once()


@pytest.mark.unit
class TestGroundTruthProvenance:
    """The label's edit trail names who changed it, on every write path."""

    def test_a_reextract_records_who_demoted_a_reviewed_label(self, labeling_env):
        _table, s3 = labeling_env
        key = "ts1/baseline/a.pdf/sections/1/result.json"
        s3.put_object(
            Bucket="test-set-bucket",
            Key=key,
            Body=json.dumps(
                {
                    "labelSource": "reviewed-human",
                    "document_class": {"type": "Invoice"},
                    "inference_result": {"total": "1"},
                    "_editHistory": [{"editedBy": "reviewer"}],
                }
            ).encode(),
        )
        test_set_index._set_baseline_document_class(
            "test-set-bucket",
            "ts1",
            "a.pdf",
            "W2",
            [key],
            editor=LabelEditor(name="au@example.com", email="au@example.com"),
        )
        stored = json.loads(
            s3.get_object(Bucket="test-set-bucket", Key=key)["Body"].read()
        )
        assert stored["labelSource"] == "draft-machine"
        assert stored["_editHistory"][0] == {"editedBy": "reviewer"}
        entry = stored["_editHistory"][-1]
        assert len(stored["_editHistory"]) == 2
        assert entry["editedBy"] == "au@example.com"
        assert entry["source"] == "test-set-reextract"

    def test_a_reextract_names_the_caller_from_the_token(self, labeling_env):
        """The trail entry's editor comes from the verified token on the request."""
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=1)
        key = "ts1/baseline/a.pdf/sections/1/result.json"
        s3.put_object(
            Bucket="test-set-bucket",
            Key=key,
            Body=json.dumps(
                {
                    "labelSource": "reviewed-human",
                    "document_class": {"type": "Invoice"},
                    "split_document": {"page_indices": [0]},
                    "inference_result": {"total": "1"},
                }
            ).encode(),
        )
        with patch.object(
            test_set_index, "generate_draft_labels", return_value={"jobId": "j1"}
        ):
            test_set_index.reextract_test_set_document(
                {
                    "input": {
                        "testSetId": "ts1",
                        "objectKey": "a.pdf",
                        "documentClass": "W2",
                    }
                },
                _caller("au@example.com", "Admin"),
            )
        stored = json.loads(
            s3.get_object(Bucket="test-set-bucket", Key=key)["Body"].read()
        )
        entry = stored["_editHistory"][-1]
        assert (entry["editedBy"], entry["source"]) == (
            "au@example.com",
            "test-set-reextract",
        )

    def test_the_trail_outlives_the_write_back_of_the_runs_labels(self, labeling_env):
        """The re-extract's entry, and every earlier one, survive the harvest that
        replaces the demoted label's values."""
        _table, s3 = labeling_env
        s3.create_bucket(Bucket="trail-output")
        key = "ts1/baseline/a.pdf/sections/1/result.json"
        trail = [{"editedBy": "reviewer"}, {"editedBy": "au", "source": "x"}]
        s3.put_object(
            Bucket="test-set-bucket",
            Key=key,
            Body=json.dumps(
                {"labelSource": "draft-machine", "_editHistory": trail}
            ).encode(),
        )
        s3.put_object(
            Bucket="trail-output",
            Key="run/a.pdf/sections/1/result.json",
            Body=json.dumps({"inference_result": {"total": "2"}}).encode(),
        )
        with patch.object(test_set_index, "_clear_draft_extracted_as"):
            wrote = test_set_index._write_draft_labels_for_doc(
                "test-set-bucket",
                "ts1",
                "a.pdf",
                [
                    {
                        "Id": "1",
                        "OutputJSONUri": "s3://trail-output/run/a.pdf/sections/1/result.json",
                    }
                ],
            )
        assert wrote
        stored = json.loads(
            s3.get_object(Bucket="test-set-bucket", Key=key)["Body"].read()
        )
        assert stored["inference_result"] == {"total": "2"}
        assert stored["_editHistory"] == trail

    def test_an_unchanged_class_and_an_authored_label_get_no_entry(self, labeling_env):
        _table, s3 = labeling_env
        key = "ts1/baseline/a.pdf/sections/1/result.json"
        s3.put_object(
            Bucket="test-set-bucket",
            Key=key,
            Body=json.dumps(
                {"document_class": {"type": "W2"}, "inference_result": {}}
            ).encode(),
        )
        with patch.object(test_set_index, "_clear_draft_extracted_as"):
            test_set_index._set_baseline_document_class(
                "test-set-bucket",
                "ts1",
                "a.pdf",
                "W2",
                [key],
                editor=LabelEditor(name="au@example.com"),
            )
        stored = json.loads(
            s3.get_object(Bucket="test-set-bucket", Key=key)["Body"].read()
        )
        assert "_editHistory" not in stored


@pytest.mark.unit
class TestReviewEffortSizing:
    """The estimate's work is sized by the documents the set holds."""

    def test_a_stored_count_ahead_of_a_fully_listed_set_does_not_size_the_estimate(
        self, labeling_env
    ):
        table, s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=20000)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=json.dumps(
                {
                    "labelSource": "draft-machine",
                    "explainability_info": [{"f": {"confidence": 0.5}}],
                }
            ).encode(),
        )

        result = test_set_index.estimate_review_effort({"testSetId": "ts1"})

        assert result["wholeSetInspected"] is True
        assert result["setDocs"] == 1
        assert result["totalDocs"] == 1
        assert len(result["burndown"]) == 2

    def test_an_empty_set_with_a_stored_count_estimates_nothing(self, labeling_env):
        table, _s3 = labeling_env
        _seed_test_set(table, "ts1", fileCount=20000)

        result = test_set_index.estimate_review_effort({"testSetId": "ts1"})

        assert (result["totalDocs"], result["setDocs"]) == (0, 0)
        assert result["burndown"] == []

    @pytest.mark.parametrize("count", [-1, 1.5, "20000", True, None])
    def test_a_test_set_is_created_only_with_a_count(self, labeling_env, count):
        with pytest.raises(ValueError, match="fileCount"):
            test_set_index.add_test_set(
                {
                    "name": "my set",
                    "filePattern": "*.pdf",
                    "bucketType": "input",
                    "fileCount": count,
                }
            )


class TestTestSetNameValidation:
    @pytest.mark.parametrize("name", ["my set", "set-1", "Set_2", "a" * 50])
    def test_an_ordinary_name_is_accepted(self, name):
        assert test_set_index.validate_test_set_name(name) is True

    @pytest.mark.parametrize(
        "name",
        ["set\n", "a\tb", "a b", "a\nb", "a" * 51, "", "a/b"],
        ids=[
            "trailing-newline",
            "tab",
            "nbsp",
            "newline",
            "too-long",
            "empty",
            "slash",
        ],
    )
    def test_a_name_outside_the_documented_characters_is_refused(self, name):
        assert not test_set_index.validate_test_set_name(name)


_RUNNER_ENV = {
    "CONFIG_TABLE": "config",
    "FILE_COPY_QUEUE_URL": "https://sqs.us-east-1.amazonaws.com/123456789012/q",
}


def _load_test_runner():
    """The deployed test runner, so the resolver's payload is checked by its reader."""
    with patch.dict(os.environ, _RUNNER_ENV):
        runner_spec = importlib.util.spec_from_file_location(
            "test_runner_for_draft_scope",
            os.path.join(
                os.path.dirname(__file__),
                "../../../../nested/api-resolvers/src/lambda/test_runner/index.py",
            ),
        )
        assert runner_spec is not None and runner_spec.loader is not None
        runner = importlib.util.module_from_spec(runner_spec)
        runner_spec.loader.exec_module(runner)
    runner.sqs = MagicMock()
    runner.dynamodb = MagicMock()
    runner._get_test_set = MagicMock(
        return_value={"name": "ts1", "fileCount": 1, "latestVersion": 0}
    )
    runner._active_config_version = MagicMock(return_value="p-b")
    runner._require_profile = MagicMock()
    runner._capture_config = MagicMock(return_value={"Config": {"notes": "x"}})
    runner._published_revision = MagicMock(return_value=1)
    runner._store_test_run_metadata = MagicMock()
    return runner


class TestDraftRunsAreHeldToTheCallersProfileScope:
    """A draft-label or re-extract run with no profile named runs the ACTIVE profile.

    The resolver checks a profile the caller names; only the runner resolves the
    active one, so the caller's scope travels to it in ``onBehalfOf`` and is checked
    there, as ``startTestRun`` checks it. The set's own profile stays exempt, as the
    resolver serves it unchecked. The resolver's payload is handed to the real
    runner, so both halves of the contract are exercised together.
    """

    @staticmethod
    def _event(field, input_data, groups=("Author",)):
        return {
            "info": {"fieldName": field},
            "arguments": {"input": input_data},
            "identity": {
                "claims": {
                    "cognito:groups": list(groups),
                    "email": "author@example.com",
                    "sub": "sub-1",
                }
            },
        }

    def _run(self, event, scope=("p-a",), lookup=None):
        runner = _load_test_runner()
        lookup = lookup or MagicMock(return_value=list(scope))
        runner.resolve_allowed_config_versions = lookup

        def invoke(**kwargs):
            # As Lambda reports it: an unhandled exception becomes a FunctionError
            # response naming the exception type, not an exception in the caller.
            try:
                out = runner.handler(json.loads(kwargs["Payload"]), None)
            except Exception as e:  # noqa: BLE001 - re-shaped as Lambda does
                body = {"errorType": type(e).__name__, "errorMessage": str(e)}
                return {
                    "FunctionError": "Unhandled",
                    "Payload": Mock(read=lambda: json.dumps(body).encode()),
                }
            return {"Payload": Mock(read=lambda: json.dumps(out).encode())}

        lambda_client = MagicMock()
        lambda_client.invoke.side_effect = invoke
        with (
            patch.dict(os.environ, _RUNNER_ENV),
            patch.object(test_set_index, "resolve_allowed_config_versions", lookup),
            patch.object(test_set_index.boto3, "client", return_value=lambda_client),
        ):
            result = test_set_index.handler(event, None)
        return result, runner, lambda_client

    @staticmethod
    def _seed(table, s3, **meta):
        _seed_test_set(table, "ts1", fileCount=1, **meta)
        s3.put_object(Bucket="test-set-bucket", Key="ts1/input/a.pdf", Body=b"x")

    @staticmethod
    def _no_job(table):
        items = table.query(
            KeyConditionExpression="PK = :pk AND begins_with(SK, :sk)",
            ExpressionAttributeValues={":pk": "testset#ts1", ":sk": "labeljob#"},
        )["Items"]
        assert items == []

    def test_draft_labels_with_no_profile_named_are_refused_the_active_profile(
        self, labeling_env
    ):
        table, s3 = labeling_env
        self._seed(table, s3)
        with pytest.raises(
            test_set_index.ResourceAccessDenied, match="'p-b' is not in your allowed"
        ):
            self._run(self._event("generateDraftLabels", {"testSetId": "ts1"}))
        self._no_job(table)

    def test_a_reextract_with_no_profile_named_is_refused_the_active_profile(
        self, labeling_env
    ):
        table, s3 = labeling_env
        self._seed(table, s3)
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=json.dumps(
                {"labelSource": "draft-machine", "inference_result": {"f": 1}}
            ).encode(),
        )
        with pytest.raises(
            test_set_index.ResourceAccessDenied, match="'p-b' is not in your allowed"
        ):
            self._run(
                self._event(
                    "reextractTestSetDocument",
                    {"testSetId": "ts1", "objectKey": "a.pdf"},
                )
            )
        self._no_job(table)

    def test_the_sets_own_profile_is_allowed_when_none_is_named(self, labeling_env):
        table, s3 = labeling_env
        self._seed(table, s3, configVersion="p-b")
        result, runner, lambda_client = self._run(
            self._event("generateDraftLabels", {"testSetId": "ts1"})
        )
        runner._store_test_run_metadata.assert_called()
        payload = json.loads(lambda_client.invoke.call_args.kwargs["Payload"])
        assert payload["onBehalfOf"]["exemptProfile"] == "p-b"
        assert "identity" not in payload
        assert result["status"] == "RUNNING"

    def test_an_in_scope_active_profile_is_allowed(self, labeling_env):
        table, s3 = labeling_env
        self._seed(table, s3)
        _, runner, _ = self._run(
            self._event("generateDraftLabels", {"testSetId": "ts1"}), scope=("p-*",)
        )
        runner._store_test_run_metadata.assert_called()

    def test_an_admin_is_not_looked_up(self, labeling_env):
        table, s3 = labeling_env
        self._seed(table, s3)
        lookup = MagicMock(side_effect=AssertionError("an Admin is not scope-checked"))
        _, runner, lambda_client = self._run(
            self._event("generateDraftLabels", {"testSetId": "ts1"}, groups=["Admin"]),
            lookup=lookup,
        )
        runner._store_test_run_metadata.assert_called()
        payload = json.loads(lambda_client.invoke.call_args.kwargs["Payload"])
        assert payload["onBehalfOf"]["exemptProfile"] is None

    def test_the_payload_carries_only_the_claims_the_scope_lookup_reads(
        self, labeling_env
    ):
        table, s3 = labeling_env
        self._seed(table, s3, configVersion="p-a")
        event = self._event("generateDraftLabels", {"testSetId": "ts1"})
        event["identity"]["claims"]["custom:extra"] = "not forwarded"
        _, _, lambda_client = self._run(event, scope=("p-*",))
        payload = json.loads(lambda_client.invoke.call_args.kwargs["Payload"])
        assert payload["onBehalfOf"]["claims"] == {
            "email": "author@example.com",
            "sub": "sub-1",
            "cognito:groups": ["Author"],
        }

    def test_a_direct_invocation_sends_no_caller_scope(self, labeling_env):
        table, s3 = labeling_env
        self._seed(table, s3)
        lambda_client = MagicMock()
        lambda_client.invoke.return_value = {
            "Payload": Mock(read=lambda: b'{"testRunId": "ts1-run"}')
        }
        with patch.object(test_set_index.boto3, "client", return_value=lambda_client):
            test_set_index.generate_draft_labels({"input": {"testSetId": "ts1"}})
        payload = json.loads(lambda_client.invoke.call_args.kwargs["Payload"])
        assert "onBehalfOf" not in payload


# ------------------------------------------- structure edits in annotation (#1325)

_INVOICE_CONFIG = {
    "classes": [
        {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": "Invoice",
            "x-aws-idp-document-type": "Invoice",
            "type": "object",
            "properties": {
                "InvoiceNumber": {
                    "type": "string",
                    "x-aws-idp-evaluation-method": "EXACT",
                },
                "DueDate": {"type": "string", "x-aws-idp-evaluation-method": "EXACT"},
                "LineItems": {
                    "type": "array",
                    "x-aws-idp-evaluation-match-threshold": 0.5,
                    "items": {
                        "type": "object",
                        "properties": {
                            "Description": {
                                "type": "string",
                                "x-aws-idp-evaluation-method": "EXACT",
                            },
                            "Amount": {
                                "type": "number",
                                "x-aws-idp-evaluation-method": "NUMERIC_EXACT",
                            },
                        },
                    },
                },
            },
        }
    ]
}
_EXTRACTED = {
    "InvoiceNumber": "INV-1",
    "LineItems": [
        {"Description": "Widget", "Amount": 5.0},
        {"Description": "Bogus", "Amount": 0.0},
    ],
}
# The annotator removed the bogus row, added the missed one and the missed due date.
_ANNOTATED = {
    "InvoiceNumber": "INV-1",
    "DueDate": "2026-12-31",
    "LineItems": [
        {"Description": "Widget", "Amount": 5.0},
        {"Description": "Gizmo", "Amount": 9.0},
    ],
}


def _seed_invoice_label(s3):
    s3.put_object(
        Bucket="test-set-bucket",
        Key="ts1/baseline/a.pdf/sections/1/result.json",
        Body=json.dumps(
            {
                "document_class": {"type": "Invoice"},
                "labelSource": "uploaded",
                "inference_result": _EXTRACTED,
            }
        ).encode(),
    )


def _save_event(field, groups, email, data):
    return {
        "info": {"fieldName": field},
        "arguments": {
            "testSetId": "ts1",
            "objectKey": "a.pdf",
            "sectionId": "1",
            "data": json.dumps(data),
            **({"baseRevision": 0} if field.endswith("Draft") else {}),
        },
        "identity": {"claims": {"cognito:groups": list(groups), "email": email}},
    }


@pytest.mark.unit
class TestAnnotationStructureEdits:
    """Ground truth with list items added and removed and a missing field added
    (#1325) is stored as sent by the draft and the reviewed save, recorded in the
    label's edit trail, refused to the same callers as any other label write, and
    evaluated row for row when a test run compares an extraction with it."""

    def _annotated_label(self):
        return {
            "document_class": {"type": "Invoice"},
            "labelSource": "uploaded",
            "inference_result": _ANNOTATED,
        }

    def test_a_draft_keeps_the_added_and_removed_rows_and_the_added_field(
        self, drafts_env
    ):
        _table, s3, _store, _label = drafts_env
        _seed_invoice_label(s3)
        test_set_index.handler(
            _save_event(
                "saveTestSetDocumentSectionDraft",
                ["Annotator"],
                "ann@example.com",
                self._annotated_label(),
            ),
            None,
        )
        [key] = _draft_keys(s3)
        draft = json.loads(
            s3.get_object(Bucket="test-set-bucket", Key=key)["Body"].read()
        )
        assert draft["inference_result"] == _ANNOTATED

    def test_the_reviewed_label_keeps_them_and_its_trail_names_who_changed_what(
        self, drafts_env
    ):
        _table, s3, _store, _label = drafts_env
        _seed_invoice_label(s3)
        result = test_set_index.handler(
            _save_event(
                "saveTestSetDocumentSection",
                ["Annotator"],
                "ann@example.com",
                self._annotated_label(),
            ),
            None,
        )
        assert result["reviewed"] is True
        stored = _stored_label(s3)
        assert stored["inference_result"] == _ANNOTATED
        assert stored["labelSource"] == "reviewed-human"
        entry = stored["_editHistory"][-1]
        assert entry["editedByEmail"] == "ann@example.com"
        diffs = entry["baselineEdits"]["diffs"]
        assert diffs["DueDate"] == {"originalValue": None, "newValue": "2026-12-31"}
        assert diffs["LineItems[1].Description"] == {
            "originalValue": "Bogus",
            "newValue": "Gizmo",
        }

    @pytest.mark.parametrize(
        "field", ["saveTestSetDocumentSection", "saveTestSetDocumentSectionDraft"]
    )
    def test_an_annotator_outside_the_set_is_refused_and_nothing_is_written(
        self, drafts_env, field
    ):
        from idp_common import testset_scope

        _table, s3, _store, _label = drafts_env
        _seed_invoice_label(s3)
        testset_scope.clear_scope_cache()
        with patch.object(testset_scope, "get_allowed_test_sets", return_value=["ts2"]):
            with pytest.raises(testset_scope.TestSetAccessDenied):
                test_set_index.handler(
                    _save_event(
                        field, ["Annotator"], "ann@example.com", self._annotated_label()
                    ),
                    None,
                )
        assert _stored_label(s3)["inference_result"] == _EXTRACTED
        assert _draft_keys(s3) == []

    @pytest.mark.parametrize(
        "field", ["saveTestSetDocumentSection", "saveTestSetDocumentSectionDraft"]
    )
    def test_an_annotator_who_is_not_the_assignee_is_refused(self, drafts_env, field):
        _table, s3, _store, _label = drafts_env
        _seed_invoice_label(s3)
        with pytest.raises(ValueError, match="assigned to ann@example.com"):
            test_set_index.handler(
                _save_event(
                    field, ["Annotator"], "other@example.com", self._annotated_label()
                ),
                None,
            )
        assert _stored_label(s3)["inference_result"] == _EXTRACTED

    def test_an_evaluation_against_the_saved_label_scores_the_added_row(
        self, drafts_env
    ):
        """The round trip: the label as saved is the evaluation's expected result,
        so the row the annotator added is counted as missed by an extraction that
        lacks it, and matched by one that has it."""
        from idp_common.evaluation.service import EvaluationService
        from idp_common.models import Section

        _table, s3, _store, _label = drafts_env
        _seed_invoice_label(s3)
        test_set_index.handler(
            _save_event(
                "saveTestSetDocumentSection",
                ["Annotator"],
                "ann@example.com",
                self._annotated_label(),
            ),
            None,
        )
        expected = _stored_label(s3)["inference_result"]
        svc = EvaluationService(
            region="us-east-1", config=_INVOICE_CONFIG, max_workers=1
        )
        section = Section(section_id="1", classification="Invoice", page_ids=["1"])

        missed = svc.evaluate_section(
            section,
            expected,
            {"InvoiceNumber": "INV-1", "LineItems": [_EXTRACTED["LineItems"][0]]},
        )
        found = svc.evaluate_section(section, expected, dict(_ANNOTATED))

        def row_keys(result, matched):
            return {
                d["expected_key"]
                for a in result.attributes
                if a.name == "LineItems"
                for d in (a.field_comparison_details or [])
                if bool(d.get("match")) is matched
            }

        assert missed.metrics["recall"] < 1.0
        assert found.metrics["recall"] == pytest.approx(1.0)
        assert any(k.startswith("LineItems[1]") for k in row_keys(found, True))


_SCHEMA_CONFIG = {
    "classes": [
        {
            "$id": "Invoice",
            "type": "object",
            "properties": {
                "total": {"type": "string"},
                "lines": {"type": "array", "minItems": 1, "items": {"type": "object"}},
            },
            "required": ["total"],
        }
    ]
}


def _invoice(inference_result, **extra):
    return {
        "document_class": {"type": "Invoice"},
        "inference_result": inference_result,
        **extra,
    }


@pytest.mark.unit
class TestLabelSchemaCheck:
    """Saved labels are held to their class schema on the server (#2995).

    The editor refuses a save whose labels newly break the class schema's list sizes
    or required fields; the server did not check at all, so labels written by the
    JSON Editor of another client, or through the API, were stored as sent.
    """

    @pytest.fixture
    def schema_env(self, drafts_env, monkeypatch):
        _table, s3, _store, _label = drafts_env
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=json.dumps(_invoice({"total": "1", "lines": [{}]})).encode(),
        )
        monkeypatch.setenv("CONFIGURATION_TABLE_NAME", "config-table")
        # The configuration table, holding no profile named after the set unless a
        # test adds one, so the name tier's lookup reads a real table.
        boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName="config-table",
            KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "Configuration", "AttributeType": "S"}
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        loads = []

        def load(version):
            loads.append(version)
            return _SCHEMA_CONFIG

        with (
            patch.object(test_set_index, "_label_schema_config", side_effect=load),
            patch.object(test_set_index, "_caller_config_scope", return_value=None),
        ):
            yield s3, loads

    def test_a_draft_that_newly_breaks_the_schema_is_refused_and_not_written(
        self, schema_env
    ):
        s3, _loads = schema_env
        bad = json.dumps(_invoice({"lines": []}))
        with pytest.raises(ValueError, match="LABELS_BREAK_SCHEMA") as refused:
            test_set_index.handler(_draft_event(["Annotator"], data=bad), None)
        assert "lines needs at least 1 item" in str(refused.value)
        assert "missing the required field total" in str(refused.value)
        assert _draft_keys(s3) == []

    def test_a_reviewed_save_that_newly_breaks_the_schema_is_refused(self, schema_env):
        s3, _loads = schema_env
        before = _stored_label(s3)
        with pytest.raises(ValueError, match="LABELS_BREAK_SCHEMA"):
            test_set_index.save_test_set_document_section(
                {
                    "testSetId": "ts1",
                    "objectKey": "a.pdf",
                    "sectionId": "1",
                    "data": json.dumps(_invoice({"total": "2", "lines": []})),
                },
                _caller("ann@example.com", "Annotator"),
            )
        assert _stored_label(s3) == before

    def test_problems_the_stored_label_already_had_do_not_block(self, schema_env):
        s3, _loads = schema_env
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=json.dumps(_invoice({"lines": []})).encode(),
        )
        data = json.dumps(_invoice({"lines": [], "note": "fixed elsewhere"}))
        assert test_set_index.handler(_draft_event(["Annotator"], data=data), None)
        result = test_set_index.save_test_set_document_section(
            {"testSetId": "ts1", "objectKey": "a.pdf", "sectionId": "1", "data": data},
            _caller("ann@example.com", "Annotator"),
        )
        assert result["reviewed"] is True

    def test_the_schema_comes_from_the_stored_stamp_then_the_declared_profile(
        self, schema_env, drafts_env
    ):
        table, *_ = drafts_env
        s3, loads = schema_env
        good = _invoice({"total": "2", "lines": [{}]})
        # A stamp on the labels sent is never read (review of #2995).
        sent = json.dumps({**good, "metadata": {"config_version": "sent-stamp"}})
        test_set_index.handler(_draft_event(["Annotator"], data=sent), None)
        table.update_item(
            Key={"PK": "testset#ts1", "SK": "metadata"},
            UpdateExpression="SET configVersion = :v",
            ExpressionAttributeValues={":v": "declared"},
        )
        test_set_index.handler(
            _draft_event(["Annotator"], data=json.dumps(good), baseRevision=1), None
        )
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=json.dumps(
                _invoice(
                    {"total": "1", "lines": [{}]}, metadata={"config_version": "stored"}
                )
            ).encode(),
        )
        test_set_index.handler(
            _draft_event(["Annotator"], data=json.dumps(good), baseRevision=2), None
        )
        assert loads == [None, "declared", "stored"]

    @staticmethod
    def _profile_table(*names):
        """Add a profile record for each of ``names`` to the configuration table."""
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(
            "config-table"
        )
        for name in names:
            table.put_item(Item={"Configuration": f"Config#{name}"})

    def test_a_profile_named_after_the_set_comes_before_the_active_one(
        self, schema_env, drafts_env
    ):
        """As in the editor: the stack-managed sets declare no profile and are paired
        with the managed profile of their own name, so the check reads that profile's
        class schema rather than the active profile's."""
        table, *_ = drafts_env
        _s3, loads = schema_env
        self._profile_table("ts1")
        bad = json.dumps(_invoice({"lines": []}))
        with pytest.raises(ValueError, match="LABELS_BREAK_SCHEMA"):
            test_set_index.handler(_draft_event(["Annotator"], data=bad), None)
        assert loads == ["ts1"]

        # A declaration still wins over the name.
        table.update_item(
            Key={"PK": "testset#ts1", "SK": "metadata"},
            UpdateExpression="SET configVersion = :v",
            ExpressionAttributeValues={":v": "declared"},
        )
        with pytest.raises(ValueError, match="LABELS_BREAK_SCHEMA"):
            test_set_index.handler(_draft_event(["Annotator"], data=bad), None)
        assert loads == ["ts1", "declared"]

    def test_a_profile_named_after_the_set_is_held_to_the_writers_scope(
        self, schema_env
    ):
        """Unlike a declaration it is not the set's own profile, so a writer outside
        its scope is not checked against it."""
        _s3, loads = schema_env
        self._profile_table("ts1")
        bad = json.dumps(_invoice({"lines": []}))
        with patch.object(
            test_set_index, "_caller_config_scope", return_value=["mine-*"]
        ):
            assert test_set_index.handler(_draft_event(["Annotator"], data=bad), None)
        assert loads == []

    def test_no_profile_named_after_the_set_leaves_the_active_one(self, schema_env):
        _s3, loads = schema_env
        self._profile_table("other-set")
        bad = json.dumps(_invoice({"lines": []}))
        with pytest.raises(ValueError, match="LABELS_BREAK_SCHEMA"):
            test_set_index.handler(_draft_event(["Annotator"], data=bad), None)
        assert loads == [None]

    def test_a_profile_outside_the_writers_scope_is_not_loaded(self, schema_env):
        """The refusal names its fields, so it is not read for a writer outside it."""
        s3, loads = schema_env
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=json.dumps(
                _invoice(
                    {"total": "1", "lines": [{}]},
                    metadata={"config_version": "other-tenant"},
                )
            ).encode(),
        )
        bad = json.dumps(_invoice({"lines": []}))
        with patch.object(
            test_set_index, "_caller_config_scope", return_value=["mine-*"]
        ):
            assert test_set_index.handler(_draft_event(["Annotator"], data=bad), None)
        assert loads == []

    def test_a_scoped_writer_is_not_checked_against_the_active_profile(
        self, schema_env
    ):
        _s3, loads = schema_env
        bad = json.dumps(_invoice({"lines": []}))
        with patch.object(
            test_set_index, "_caller_config_scope", return_value=["mine-*"]
        ):
            assert test_set_index.handler(_draft_event(["Annotator"], data=bad), None)
        assert loads == []

    def test_the_sets_declared_profile_is_checked_for_a_scoped_writer(
        self, schema_env, drafts_env
    ):
        table, *_ = drafts_env
        _s3, loads = schema_env
        table.update_item(
            Key={"PK": "testset#ts1", "SK": "metadata"},
            UpdateExpression="SET configVersion = :v",
            ExpressionAttributeValues={":v": "declared"},
        )
        bad = json.dumps(_invoice({"lines": []}))
        with (
            patch.object(
                test_set_index, "_caller_config_scope", side_effect=AssertionError
            ),
            pytest.raises(ValueError, match="LABELS_BREAK_SCHEMA"),
        ):
            test_set_index.handler(_draft_event(["Annotator"], data=bad), None)
        assert loads == ["declared"]

    def test_a_scope_that_cannot_be_resolved_skips_the_check(self, schema_env):
        _s3, loads = schema_env
        bad = json.dumps(_invoice({"lines": []}))
        with patch.object(
            test_set_index, "_caller_config_scope", side_effect=PermissionError("x")
        ):
            assert test_set_index.handler(_draft_event(["Annotator"], data=bad), None)
        assert loads == []

    def test_an_unreadable_stored_label_skips_the_check(self, schema_env):
        """Without the baseline no violation can be called new, so none is refused."""
        _s3, loads = schema_env
        bad = json.dumps(_invoice({"lines": []}))
        labels = test_set_index._labels()
        real = labels.read_label
        calls = []

        def first_read_fails(*args):
            calls.append(args)
            if len(calls) == 1:
                raise RuntimeError("throttled")
            return real(*args)

        with patch.object(labels, "read_label", side_effect=first_read_fails):
            assert test_set_index.handler(_draft_event(["Annotator"], data=bad), None)
        assert loads == []

    def test_a_problem_the_current_draft_already_had_does_not_block_a_draft(
        self, schema_env, drafts_env
    ):
        """The editor compares with what it loaded, which is the draft."""
        _table, s3, store, _label = drafts_env
        _s3, _loads = schema_env
        key = "ts1/drafts/a.pdf/sections/1/000001-seed.json"
        s3.put_object(
            Bucket="test-set-bucket",
            Key=key,
            Body=json.dumps(_invoice({"total": "1", "lines": []})).encode(),
        )
        with patch.object(
            test_set_index._labels(),
            "drafts",
            return_value=[
                test_set_index.SectionDraft(
                    section_id="1", revision=1, s3_key=key, updated_at="t"
                )
            ],
        ):
            data = json.dumps(_invoice({"total": "1", "lines": [], "note": "x"}))
            with patch.object(test_set_index._labels(), "save_draft") as saved:
                saved.return_value = test_set_index.SectionDraft(
                    section_id="1", revision=2, s3_key=key, updated_at="t"
                )
                test_set_index.handler(
                    _draft_event(["Annotator"], data=data, baseRevision=1), None
                )
            assert saved.called

    def test_process_changes_accepts_what_the_draft_already_had(self, schema_env):
        """Process Changes sends the draft, which is what the editor compared with."""
        s3, _loads = schema_env
        key = "ts1/drafts/a.pdf/sections/1/000001-seed.json"
        s3.put_object(
            Bucket="test-set-bucket",
            Key=key,
            Body=json.dumps(_invoice({"total": "1", "lines": []})).encode(),
        )
        draft = test_set_index.SectionDraft(
            section_id="1", revision=1, s3_key=key, updated_at="t"
        )
        data = json.dumps(_invoice({"total": "2", "lines": []}))
        with patch.object(test_set_index._labels(), "drafts", return_value=[draft]):
            result = test_set_index.save_test_set_document_section(
                {
                    "testSetId": "ts1",
                    "objectKey": "a.pdf",
                    "sectionId": "1",
                    "data": data,
                },
                _caller("ann@example.com", "Annotator"),
            )
        assert result["reviewed"] is True

    def test_a_draft_labeled_sets_own_profile_is_checked_for_a_scoped_writer(
        self, schema_env
    ):
        """The set's profile is recognised whichever tier records it, here the drafting run."""
        s3, loads = schema_env
        s3.put_object(
            Bucket="test-set-bucket",
            Key="ts1/baseline/a.pdf/sections/1/result.json",
            Body=json.dumps(
                _invoice(
                    {"total": "1", "lines": [{}]},
                    metadata={"config_version": "drafted"},
                )
            ).encode(),
        )
        bad = json.dumps(_invoice({"lines": []}))
        with (
            patch.object(
                test_set_index,
                "_resolve_set_config_version",
                return_value=("drafted", "drafting-run"),
            ),
            patch.object(
                test_set_index, "_caller_config_scope", return_value=["mine-*"]
            ),
            pytest.raises(ValueError, match="LABELS_BREAK_SCHEMA"),
        ):
            test_set_index.handler(_draft_event(["Annotator"], data=bad), None)
        assert loads == ["drafted"]

    def test_nothing_is_checked_without_the_configuration_table(
        self, schema_env, monkeypatch
    ):
        _s3, loads = schema_env
        monkeypatch.delenv("CONFIGURATION_TABLE_NAME")
        bad = json.dumps(_invoice({"lines": []}))
        assert test_set_index.handler(_draft_event(["Annotator"], data=bad), None)
        assert loads == []

    def test_a_malformed_section_id_reaches_the_write_unread(self, schema_env):
        _s3, loads = schema_env
        with pytest.raises(ValueError):
            test_set_index.handler(_draft_event(["Admin"], sectionId="../1"), None)
        assert loads == []
