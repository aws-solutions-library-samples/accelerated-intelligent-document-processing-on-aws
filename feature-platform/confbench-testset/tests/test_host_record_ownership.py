# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""ConfBench writes host test-set records under fixed ids; a user's set keeps its id.

Test Studio lets a user create a set called ``confbench``. The ingest used to write
the host record unconditionally, replacing that set's status and source and then
adding ConfBench's files to its folder, and the delete route removed that set's
files and record. Both now tell their own record apart by its ``source``.

Real DynamoDB semantics come from moto over a table shaped like the host's
``TrackingTable``, read from the parent ``template.yaml``. The planner is loaded
with ``huggingface_hub`` and ``pyarrow`` stubbed, so these tests run where those
heavy pins are not installed (CI), unlike ``test_planner.py``.
"""

import importlib.util
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import boto3
import pytest
import yaml
from moto import mock_aws

_ROOT = Path(__file__).resolve().parents[1]
_REPO_ROOT = _ROOT.parents[1]
_TRACKING = "test-tracking-table"
_JOBS = "test-job-table"
_BUCKET = "test-testset-bucket"
_SOURCE = "huggingface:amazon/ConfBench"


def _template_resource(path, name):
    class _Loader(yaml.SafeLoader):
        pass

    def _tag(loader, suffix, node):
        if isinstance(node, yaml.ScalarNode):
            return {suffix: loader.construct_scalar(node)}
        if isinstance(node, yaml.SequenceNode):
            return {suffix: loader.construct_sequence(node)}
        return {suffix: loader.construct_mapping(node)}

    _Loader.add_multi_constructor("!", _tag)
    with open(path, encoding="utf-8") as f:
        template = yaml.load(f, Loader=_Loader)  # nosec B506 - SafeLoader subclass
    props = template["Resources"][name]["Properties"]
    return {
        key: props[key]
        for key in ("AttributeDefinitions", "KeySchema", "GlobalSecondaryIndexes")
        if key in props
    }


def _load_planner():
    stubs = {
        "huggingface_hub": MagicMock(name="huggingface_hub"),
        "pyarrow": MagicMock(name="pyarrow"),
        "pyarrow.parquet": MagicMock(name="pyarrow.parquet"),
    }
    with patch.dict(sys.modules, stubs):
        spec = importlib.util.spec_from_file_location(
            "confbench_planner_under_test", _ROOT / "ingest" / "planner.py"
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


@pytest.fixture
def aws():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        tracking_shape = _template_resource(
            _REPO_ROOT / "template.yaml", "TrackingTable"
        )
        # Non-empty, or a renamed resource would build a table with no key at all.
        assert {k["AttributeName"] for k in tracking_shape["KeySchema"]} == {
            "PK",
            "SK",
        }
        tracking = ddb.create_table(
            TableName=_TRACKING, BillingMode="PAY_PER_REQUEST", **tracking_shape
        )
        jobs = ddb.create_table(
            TableName=_JOBS,
            BillingMode="PAY_PER_REQUEST",
            **_template_resource(_ROOT / "template.yaml", "IngestJobTable"),
        )
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=_BUCKET)
        yield SimpleNamespace(ddb=ddb, tracking=tracking, jobs=jobs, s3=s3)


def _user_set(aws, test_set_id="confbench"):
    row = {
        "PK": f"testset#{test_set_id}",
        "SK": "metadata",
        "ItemType": "testset",
        "InitialEventTime": "2026-01-01T00:00:00Z",
        "id": test_set_id,
        "name": "Mine",
        "description": "a set a user made in Test Studio",
        "source": "uploaded",
        "status": "COMPLETED",
        "fileCount": 2,
        "createdAt": "2026-01-01T00:00:00Z",
    }
    aws.tracking.put_item(Item=row)
    return row


def _row(aws, test_set_id="confbench"):
    return aws.tracking.get_item(
        Key={"PK": f"testset#{test_set_id}", "SK": "metadata"}
    ).get("Item")


def _keys(aws, prefix):
    listed = aws.s3.list_objects_v2(Bucket=_BUCKET, Prefix=prefix)
    return sorted(o["Key"] for o in listed.get("Contents", []))


@pytest.fixture
def planner(aws):
    module = _load_planner()
    assert module.DATASET_SOURCE == _SOURCE
    download = MagicMock(name="hf_hub_download", return_value="/nonexistent.parquet")
    with (
        patch.object(module, "_ddb", aws.ddb),
        patch.object(module, "_s3", aws.s3),
        patch.object(module, "HOST_TRACKING_TABLE", _TRACKING),
        patch.object(module, "JOB_TABLE", _JOBS),
        patch.object(module, "TESTSET_BUCKET", _BUCKET),
        patch.object(module, "hf_hub_download", download),
    ):
        yield SimpleNamespace(module=module, download=download)


def _plan(planner, test_set_id="confbench"):
    return planner.module.plan_handler(
        {"jobId": "j1", "testSetId": test_set_id, "variants": ["original"]}, None
    )


@pytest.mark.unit
class TestTheIngestKeepsAUserSet:
    def test_the_plan_refuses_before_downloading_or_writing(self, aws, planner):
        original = _user_set(aws)

        with pytest.raises(planner.module.TestSetIdInUse, match="'confbench'"):
            _plan(planner)

        assert _row(aws) == original
        planner.download.assert_not_called()
        assert _keys(aws, "") == []

    def test_the_failure_handler_leaves_the_user_set_alone(self, aws, planner):
        original = _user_set(aws)

        result = planner.module.fail_handler(
            {"jobId": "j1", "testSetId": "confbench", "error": {"Error": "x"}}, None
        )

        assert result["status"] == "FAILED"
        assert _row(aws) == original

    def test_the_finalizer_leaves_a_set_created_mid_ingest_alone(self, aws, planner):
        original = _user_set(aws)

        planner.module.finalize_handler(
            {"jobId": "j1", "testSetId": "confbench", "results": []}, None
        )

        assert _row(aws) == original

    def test_its_own_record_is_still_claimed_and_refreshed(self, aws, planner):
        # The other half: a condition refusing everything would pass the above.
        planner.module._register_test_set("confbench", "UPDATING", file_count=None)
        assert _row(aws)["source"] == _SOURCE

        planner.module._register_test_set("confbench", "COMPLETED", file_count=5)

        row = _row(aws)
        assert row["status"] == "COMPLETED"
        assert row["fileCount"] == 5

    def test_a_failure_other_than_the_condition_is_still_swallowed(self, aws, planner):
        aws.tracking.delete()

        planner.module._register_test_set("confbench", "FAILED", file_count=None)


@pytest.fixture
def api(aws):
    import handler as api_handler

    sfn = MagicMock(name="sfn")
    sfn.start_execution.return_value = {"executionArn": "arn:aws:states:::execution:x"}
    with (
        patch.object(api_handler, "_ddb", aws.ddb),
        patch.object(api_handler, "_s3", aws.s3),
        patch.object(api_handler, "_sfn", sfn),
        patch.object(api_handler, "_HOST_TRACKING_TABLE", _TRACKING),
        patch.object(api_handler, "_JOB_TABLE", _JOBS),
        patch.object(api_handler, "_TESTSET_BUCKET", _BUCKET),
    ):
        yield SimpleNamespace(module=api_handler, sfn=sfn)


def _call(api, method, path, body=None):
    event = {
        "rawPath": path,
        "requestContext": {
            "http": {"method": method},
            "authorizer": {"jwt": {"claims": {"cognito:groups": "[Admin]"}}},
        },
        "body": json.dumps(body) if body is not None else None,
    }
    return api.module.lambda_handler(event, None)


@pytest.mark.unit
class TestTheApiKeepsAUserSet:
    def test_starting_an_ingest_onto_a_user_set_is_refused(self, aws, api):
        original = _user_set(aws)

        resp = _call(api, "POST", "/ingest", {"tier": "full"})

        assert resp["statusCode"] == 409, resp
        assert "not created by ConfBench" in json.loads(resp["body"])["error"]
        api.sfn.start_execution.assert_not_called()
        assert _row(aws) == original

    def test_deleting_a_user_set_through_this_route_is_refused(self, aws, api):
        original = _user_set(aws)
        aws.s3.put_object(Bucket=_BUCKET, Key="confbench/input/a.pdf", Body=b"x")

        resp = _call(api, "DELETE", "/dataset/confbench")

        assert resp["statusCode"] == 409
        assert _row(aws) == original
        assert _keys(aws, "confbench/") == ["confbench/input/a.pdf"]

    def test_its_own_set_is_deleted_with_its_record(self, aws, api):
        aws.tracking.put_item(
            Item={**_user_set(aws), "source": _SOURCE, "status": "COMPLETED"}
        )
        aws.s3.put_object(Bucket=_BUCKET, Key="confbench/input/a.pdf", Body=b"x")

        resp = _call(api, "DELETE", "/dataset/confbench")

        assert resp["statusCode"] == 200
        assert _row(aws) is None
        assert _keys(aws, "confbench/") == []

    def test_keys_delete_objects_reports_failing_keep_the_record(self, aws, api):
        aws.tracking.put_item(Item={**_user_set(aws), "source": _SOURCE})
        for name in ("a", "b"):
            aws.s3.put_object(
                Bucket=_BUCKET, Key=f"confbench/input/{name}.pdf", Body=b"x"
            )
        real_delete = aws.s3.delete_objects
        stuck = "confbench/input/b.pdf"

        def delete_all_but_one(**kwargs):
            batch = [o for o in kwargs["Delete"]["Objects"] if o["Key"] != stuck]
            result = real_delete(Bucket=kwargs["Bucket"], Delete={"Objects": batch})
            result["Errors"] = [{"Key": stuck, "Code": "AccessDenied"}]
            return result

        with patch.object(aws.s3, "delete_objects", side_effect=delete_all_but_one):
            resp = _call(api, "DELETE", "/dataset/confbench")

        assert resp["statusCode"] == 500
        assert stuck in json.loads(resp["body"])["error"]
        assert _row(aws) is not None
        assert _keys(aws, "confbench/") == [stuck]

    def test_a_record_written_during_the_delete_is_kept(self, aws, api):
        # The check is a read; a set created in Test Studio while the files go
        # must keep its record.
        aws.tracking.put_item(Item={**_user_set(aws), "source": _SOURCE})
        aws.s3.put_object(Bucket=_BUCKET, Key="confbench/input/a.pdf", Body=b"x")
        real_delete = aws.s3.delete_objects
        created = {}

        def user_creates_mid_delete(**kwargs):
            result = real_delete(**kwargs)
            created["row"] = _user_set(aws)
            return result

        with patch.object(
            aws.s3, "delete_objects", side_effect=user_creates_mid_delete
        ):
            resp = _call(api, "DELETE", "/dataset/confbench")

        assert resp["statusCode"] == 200
        assert _row(aws) == created["row"]


# ---------------------------------------------------------------------------
# The ingest holds the host's own in-progress status (UPDATING) for its duration
# ---------------------------------------------------------------------------
def _own_set(aws, status="UPDATING", stamp="2026-01-01T00:00:00Z", **extra):
    row = {
        **_user_set(aws),
        "source": _SOURCE,
        "status": status,
        "statusUpdatedAt": stamp,
        **extra,
    }
    aws.tracking.put_item(Item=row)
    return row


def _parse(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


@pytest.fixture
def worker(aws):
    import index as worker_module

    with (
        patch.object(worker_module, "_ddb", aws.ddb),
        patch.object(worker_module, "_s3", aws.s3),
        patch.object(worker_module, "HOST_TRACKING_TABLE", _TRACKING),
        patch.object(worker_module, "JOB_TABLE", _JOBS),
        patch.object(worker_module, "TESTSET_BUCKET", _BUCKET),
        patch.object(worker_module, "STATE_BUCKET", _BUCKET),
    ):
        yield worker_module


def _worker_pass(aws, worker, test_set_id="confbench", rows=(), offset=0):
    """One real worker invocation over a row index holding ``rows``."""
    aws.s3.put_object(
        Bucket=_BUCKET, Key="_confbench_jobs/j1/rows.json", Body=json.dumps(list(rows))
    )
    return worker.handler(
        {
            "jobId": "j1",
            "testSetId": test_set_id,
            "variant": "original",
            "offset": offset,
        },
        None,
    )


@pytest.mark.unit
class TestTheIngestHoldsTheHostsBusyStatus:
    def test_the_plan_claims_the_set_as_updating_with_a_stamp(self, aws, planner):
        before = datetime.now(timezone.utc)

        _plan(planner)

        row = _row(aws)
        assert row["status"] == "UPDATING"
        assert row["source"] == _SOURCE
        assert _parse(row["statusUpdatedAt"]) >= before.replace(microsecond=0)

    # A resumed pass (offset > 0) is the one a long ingest depends on.
    @pytest.mark.parametrize("offset", [0, 3])
    def test_every_worker_pass_refreshes_the_stamp(self, aws, worker, offset):
        _own_set(aws)

        _worker_pass(aws, worker, offset=offset)

        row = _row(aws)
        assert row["status"] == "UPDATING"
        assert _parse(row["statusUpdatedAt"]) > _parse("2026-06-01T00:00:00Z")

    @pytest.mark.parametrize(
        "status,source",
        [("COMPLETED", _SOURCE), ("FAILED", _SOURCE), ("UPDATING", "uploaded")],
    )
    def test_the_refresh_leaves_a_record_that_is_not_this_ingests(
        self, aws, worker, status, source
    ):
        # FAILED is a set the host reaped; "uploaded" one somebody else created.
        original = _own_set(aws, status=status, source=source)

        _worker_pass(aws, worker)

        assert _row(aws) == original

    def test_the_refresh_creates_no_record(self, aws, worker):
        _worker_pass(aws, worker)

        assert _row(aws) is None

    def test_finalize_closes_updating_to_completed(self, aws, planner):
        _own_set(aws)
        aws.s3.put_object(Bucket=_BUCKET, Key="confbench/input/a.pdf", Body=b"x")

        planner.module.finalize_handler(
            {"jobId": "j1", "testSetId": "confbench", "results": []}, None
        )

        row = _row(aws)
        assert (row["status"], row["fileCount"]) == ("COMPLETED", 1)
        assert _parse(row["statusUpdatedAt"]) > _parse("2026-06-01T00:00:00Z")

    def test_the_failure_handler_closes_updating_to_failed(self, aws, planner):
        _own_set(aws)

        planner.module.fail_handler(
            {"jobId": "j1", "testSetId": "confbench", "error": {"Error": "x"}}, None
        )

        row = _row(aws)
        assert row["status"] == "FAILED"
        assert _parse(row["statusUpdatedAt"]) > _parse("2026-06-01T00:00:00Z")

    def test_the_failure_handler_keeps_what_finalize_completed(self, aws, planner):
        # Finalize can fail after writing COMPLETED; its Catch then runs this.
        original = _own_set(aws, status="COMPLETED", fileCount=3)

        planner.module.fail_handler(
            {"jobId": "j1", "testSetId": "confbench", "error": {"Error": "x"}}, None
        )

        assert _row(aws) == original

    def test_the_failure_handler_creates_no_record(self, aws, planner):
        planner.module.fail_handler(
            {"jobId": "j1", "testSetId": "confbench", "error": {"Error": "x"}}, None
        )

        assert _row(aws) is None


# ---------------------------------------------------------------------------
# Test Studio's own delete guard and reaper, run from the host resolver's code
# ---------------------------------------------------------------------------
_HOST_RESOLVER = (
    _REPO_ROOT / "nested/api-resolvers/src/lambda/test_set_resolver/index.py"
)


@pytest.fixture(scope="module")
def host_module():
    env = {
        "TRACKING_TABLE": _TRACKING,
        "INPUT_BUCKET": "test-input-bucket",
        "TEST_SET_BUCKET": _BUCKET,
        "TEST_SET_COPY_QUEUE_URL": "https://sqs.us-east-1.amazonaws.com/123456789012/q",
        "AWS_REGION": "us-east-1",
    }
    with patch.dict(os.environ, env), patch("idp_common.dynamodb.DynamoDBClient"):
        spec = importlib.util.spec_from_file_location(
            "host_test_set_resolver_for_confbench", _HOST_RESOLVER
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


@pytest.fixture
def host(aws, host_module, monkeypatch):
    from idp_common.dynamodb import DynamoDBClient

    monkeypatch.setenv("TRACKING_TABLE", _TRACKING)
    # The reaper builds its own boto3 resource from the ambient region.
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("TEST_SET_BUCKET", _BUCKET)
    real_client = DynamoDBClient(table_name=_TRACKING, region="us-east-1")
    with (
        patch.object(host_module, "db_client", real_client),
        patch.object(host_module, "s3_client", aws.s3),
    ):
        yield host_module


def _stale_stamp(host):
    hours = host.STALE_STATUS_HOURS["UPDATING"]
    stamp = datetime.now(timezone.utc) - timedelta(hours=hours, minutes=5)
    return stamp.isoformat().replace("+00:00", "Z")


def _reap(aws, host):
    host._reap_abandoned_test_sets([_row(aws)])


def _delete(host):
    return host.delete_test_sets({"testSetIds": ["confbench"]})


@pytest.mark.unit
class TestTestStudioDeleteDuringAnIngest:
    def test_the_status_is_one_the_host_guards(self, host):
        import variants

        assert variants.TEST_SET_STATUS_UPDATING in host.IN_FLUX_TEST_SET_STATUSES
        assert variants.TEST_SET_STATUS_UPDATING in host.STALE_STATUS_HOURS

    def test_refused_while_running_and_allowed_once_it_stalls(self, aws, planner, host):
        _plan(planner)
        aws.s3.put_object(Bucket=_BUCKET, Key="confbench/input/a.pdf", Body=b"x")

        _reap(aws, host)
        with pytest.raises(ValueError, match=r"busy \(UPDATING\)"):
            _delete(host)
        assert _row(aws)["status"] == "UPDATING"
        assert _keys(aws, "confbench/") == ["confbench/input/a.pdf"]

        # The job died: nothing has refreshed the stamp for longer than the window.
        aws.tracking.update_item(
            Key={"PK": "testset#confbench", "SK": "metadata"},
            UpdateExpression="SET statusUpdatedAt = :s",
            ExpressionAttributeValues={":s": _stale_stamp(host)},
        )
        _reap(aws, host)
        assert _row(aws)["status"] == "FAILED"

        assert _delete(host) is True
        assert _row(aws) is None
        assert _keys(aws, "confbench/") == []

    def test_a_worker_pass_keeps_a_long_ingest_out_of_the_reaper(
        self, aws, worker, host
    ):
        # Planned longer ago than the window, but a pass has just started.
        _own_set(aws, stamp=_stale_stamp(host))

        _worker_pass(aws, worker)
        _reap(aws, host)

        assert _row(aws)["status"] == "UPDATING"
        with pytest.raises(ValueError, match=r"busy \(UPDATING\)"):
            _delete(host)


def _extension_template():
    class _Loader(yaml.SafeLoader):
        pass

    def _tag(loader, suffix, node):
        if isinstance(node, yaml.ScalarNode):
            return {suffix: loader.construct_scalar(node)}
        if isinstance(node, yaml.SequenceNode):
            return {suffix: loader.construct_sequence(node, deep=True)}
        return {suffix: loader.construct_mapping(node, deep=True)}

    _Loader.add_multi_constructor("!", _tag)
    with open(_ROOT / "template.yaml", encoding="utf-8") as f:
        return yaml.load(f, Loader=_Loader)  # nosec B506 - SafeLoader subclass


def _ingest_states():
    definition = _extension_template()["Resources"]["IngestStateMachine"]
    return definition["Properties"]["Definition"]["States"]


def _writes_tracking_table(statement):
    actions = statement.get("Action")
    actions = [actions] if isinstance(actions, str) else actions or []
    return (
        statement.get("Effect") == "Allow"
        and "dynamodb:UpdateItem" in actions
        and "TrackingTableName" in json.dumps(statement.get("Resource"))
    )


def _tracking_table_writers():
    """Each ingest function whose handler module reads HOST_TRACKING_TABLE."""
    resources = _extension_template()["Resources"]
    found = {}
    for name, resource in resources.items():
        props = resource.get("Properties") or {}
        if resource.get("Type") != "AWS::Serverless::Function":
            continue
        if props.get("CodeUri") != "ingest/":
            continue
        module = props["Handler"].split(".")[0]
        source = (_ROOT / "ingest" / f"{module}.py").read_text(encoding="utf-8")
        if 'os.environ["HOST_TRACKING_TABLE"]' in source:
            found[name] = props
    return found


@pytest.mark.unit
def test_every_function_that_writes_the_host_record_can_reach_it():
    # The handler code alone cannot show this: without the variable a module that
    # reads it at import fails every invocation, and without the grant every
    # write is refused and swallowed as best-effort, so the reaper fails a live
    # ingest after two hours.
    writers = _tracking_table_writers()
    assert {"IngestWorkerFunction", "PlannerFunction", "FinalizeFunction"} <= set(
        writers
    )
    for name, props in writers.items():
        env = props["Environment"]["Variables"]
        assert "TrackingTableName" in json.dumps(env.get("HOST_TRACKING_TABLE")), name
        statements = [
            st
            for policy in props.get("Policies") or []
            if isinstance(policy, dict)
            for st in policy.get("Statement") or []
        ]
        assert any(_writes_tracking_table(st) for st in statements), name


@pytest.mark.unit
def test_every_top_level_step_that_can_fail_reaches_mark_failed():
    # A step with no Catch leaves the job RUNNING and the set UPDATING when it
    # fails; Finalize had none.
    states = _ingest_states()
    can_fail = [
        name
        for name, state in states.items()
        if state["Type"] in ("Task", "Map") and name != "MarkFailed"
    ]
    assert set(can_fail) == {"Plan", "IngestVariants", "Finalize"}
    for name in can_fail:
        catchers = states[name].get("Catch") or []
        assert any(
            "States.ALL" in c["ErrorEquals"] and c["Next"] == "MarkFailed"
            for c in catchers
        ), name
        assert all(c.get("ResultPath") == "$.error" for c in catchers), name
