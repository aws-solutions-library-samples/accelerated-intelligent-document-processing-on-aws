# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Unit tests for the HTTP API dispatcher's DynamoDB-direct module (ddb_direct.py),
which ports the AppSync VTL DynamoDB resolvers for discovery + agent jobs.

The dispatcher lives outside the package, so we import it by path.
"""

import importlib.util
import os
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from idp_common import page_tokens
from idp_common.api_adapter import ResourceAccessDenied
from idp_common.api_arguments import encode_page_token

pytestmark = pytest.mark.unit


def _find_repo_root() -> Path:
    """Walk up until we find the repo root (contains nested/api-resolvers)."""
    p = Path(__file__).resolve()
    for parent in p.parents:
        if (parent / "nested" / "api-resolvers").is_dir():
            return parent
    raise RuntimeError("Could not locate repo root containing nested/api-resolvers")


_DISPATCHER_DIR = (
    _find_repo_root()
    / "nested"
    / "api-resolvers"
    / "src"
    / "lambda"
    / "http_api_dispatcher"
)


def _load_ddb_direct():
    spec = importlib.util.spec_from_file_location(
        "ddb_direct", _DISPATCHER_DIR / "ddb_direct.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ddb_direct"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def ddb_env(monkeypatch):
    os.environ["TRACKING_TABLE_NAME"] = "TrackingTable"
    os.environ["DISCOVERY_TABLE_NAME"] = "DiscoveryTable"
    os.environ["AGENT_TABLE_NAME"] = "AgentTable"
    os.environ["USERS_TABLE_NAME"] = "UsersTable"
    os.environ.pop("TENANT_ISOLATION_MODE", None)
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        # The key listAgentJobs seals its page tokens with (idp_common.page_tokens).
        key_arn = boto3.client("kms", region_name="us-east-1").create_key()[
            "KeyMetadata"
        ]["Arn"]
        monkeypatch.setenv(page_tokens.KEY_ARN_ENV, key_arn)
        page_tokens.clear_client_cache()
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        users = ddb.create_table(
            TableName="UsersTable",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
                {"AttributeName": "email", "AttributeType": "S"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "EmailIndex",
                    "KeySchema": [{"AttributeName": "email", "KeyType": "HASH"}],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        users.put_item(
            Item={
                "PK": "USER#scoped",
                "SK": "USER#scoped",
                "email": "scoped@example.com",
                "allowedConfigVersions": ["acme-*"],
            }
        )
        ddb.create_table(
            TableName="TrackingTable",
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
        ddb.create_table(
            TableName="DiscoveryTable",
            KeySchema=[{"AttributeName": "jobId", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "jobId", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        ddb.create_table(
            TableName="AgentTable",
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
        # ddb_direct binds boto3.resource at import; import inside the mock.
        mod = _load_ddb_direct()
        yield mod, ddb
    page_tokens.clear_client_cache()


def _ev(args, username="user@example.com", groups=("Admin",), sub=None):
    # Default to an Admin caller so RBAC-gated ops pass; individual tests pass
    # groups=... to exercise the group checks that mirror the AppSync schema. The
    # email claim is what the configuration-scope lookup joins on; `user@` has no
    # UsersTable row, so a non-admin caller here is an unscoped one.
    return {
        "arguments": args,
        "identity": {
            "username": username,
            "sub": "sub-1",
            "claims": {
                "cognito:groups": list(groups),
                "email": username,
                **({"sub": sub} if sub else {}),
            },
        },
    }


# ----------------------------- documents ----------------------------------- #
def test_get_document_returns_raw_item(ddb_env):
    mod, ddb = ddb_env
    ddb.Table("TrackingTable").put_item(
        Item={
            "PK": "doc#s3://bucket/key.pdf",
            "SK": "none",
            "ObjectKey": "s3://bucket/key.pdf",
            "ObjectStatus": "COMPLETED",
            "PageCount": 5,
        }
    )
    out = mod.dispatch("getDocument", _ev({"ObjectKey": "s3://bucket/key.pdf"}))
    assert out["ObjectKey"] == "s3://bucket/key.pdf"
    assert out["ObjectStatus"] == "COMPLETED"
    assert out["PageCount"] == 5  # Decimal coerced to int


def test_get_document_missing_returns_none(ddb_env):
    mod, _ = ddb_env
    assert mod.dispatch("getDocument", _ev({"ObjectKey": "nope"})) is None


def test_list_documents_date_hour(ddb_env):
    mod, ddb = ddb_env
    table = ddb.Table("TrackingTable")
    # hour 14 -> shard 14//4 = 3 -> shardPad "03"; PK list#2026-06-29#s#03
    table.put_item(
        Item={
            "PK": "list#2026-06-29#s#03",
            "SK": "ts#2026-06-29T14:05:00#doc1",
            "ObjectKey": "doc1",
        }
    )
    out = mod.dispatch("listDocumentsDateHour", _ev({"date": "2026-06-29", "hour": 14}))
    assert len(out["Documents"]) == 1
    assert out["Documents"][0]["ObjectKey"] == "doc1"


def test_list_documents_date_shard(ddb_env):
    mod, ddb = ddb_env
    ddb.Table("TrackingTable").put_item(
        Item={"PK": "list#2026-06-29#s#02", "SK": "ts#x", "ObjectKey": "d2"}
    )
    out = mod.dispatch(
        "listDocumentsDateShard", _ev({"date": "2026-06-29", "shard": 2})
    )
    assert [d["ObjectKey"] for d in out["Documents"]] == ["d2"]


def test_list_documents_invalid_hour(ddb_env):
    mod, _ = ddb_env
    with pytest.raises(ValueError):
        mod.dispatch("listDocumentsDateHour", _ev({"date": "2026-06-29", "hour": 99}))


# --------------------------- discovery jobs --------------------------------- #
# NB: updateDiscoveryJobStatus / updateAgentJobStatus are _IAM_ONLY at the
# dispatch() layer (backend workers write DynamoDB directly; these fields are
# never callable by a Cognito user). Tests seed via the underlying handler
# (mod._DISPATCH[...]) to bypass the RBAC gate, exactly as the backend would
# mutate the table, then assert the user-facing read ops.
def _seed_discovery(mod, args):
    # The row exists before any status write, as the upload resolvers create it.
    table = mod._discovery_table()
    if "Item" not in table.get_item(Key={"jobId": args["jobId"]}):
        table.put_item(Item={"jobId": args["jobId"]})
    return mod._DISPATCH["updateDiscoveryJobStatus"]({"arguments": args})


def _seed_agent_update(mod, args):
    return mod._DISPATCH["updateAgentJobStatus"]({"arguments": args})


def test_discovery_update_and_list(ddb_env):
    mod, _ = ddb_env
    _seed_discovery(mod, {"jobId": "j1", "status": "IN_PROGRESS"})
    out = mod.dispatch("listDiscoveryJobs", _ev({}))
    jobs = out["DiscoveryJobs"]
    assert len(jobs) == 1
    assert jobs[0]["jobId"] == "j1"
    assert jobs[0]["status"] == "IN_PROGRESS"
    assert "updatedAt" in jobs[0]
    assert "completedAt" not in jobs[0]  # not terminal


def test_discovery_terminal_sets_completedat(ddb_env):
    mod, _ = ddb_env
    res = _seed_discovery(
        mod, {"jobId": "j2", "status": "COMPLETED", "clustersFound": 3}
    )
    assert res["status"] == "COMPLETED"
    assert res["completedAt"]
    assert res["clustersFound"] == 3


def test_discovery_status_writes_warnings(ddb_env):
    mod, _ = ddb_env
    warnings = '[{"code": "SAMPLE_INPUT", "message": "m"}]'
    res = _seed_discovery(
        mod, {"jobId": "j3", "status": "COMPLETED", "warnings": warnings}
    )
    assert res["warnings"] == warnings
    [job] = [
        j
        for j in mod.dispatch("listDiscoveryJobs", _ev({}))["DiscoveryJobs"]
        if j["jobId"] == "j3"
    ]
    assert job["warnings"] == warnings


def test_discovery_invalid_status_raises(ddb_env):
    mod, _ = ddb_env
    with pytest.raises(ValueError):
        _seed_discovery(mod, {"jobId": "j3", "status": "BOGUS"})


def test_discovery_delete(ddb_env):
    mod, _ = ddb_env
    _seed_discovery(mod, {"jobId": "j4", "status": "COMPLETED"})
    assert mod.dispatch("deleteDiscoveryJob", _ev({"jobId": "j4"})) is True
    out = mod.dispatch("listDiscoveryJobs", _ev({}))
    assert out["DiscoveryJobs"] == []


@pytest.mark.parametrize("status", ["QUEUED", "PENDING", "EMBEDDING", "ANALYZING"])
def test_a_running_discovery_job_is_not_deleted(ddb_env, status):
    mod, ddb = ddb_env
    _seed_discovery(mod, {"jobId": "j5", "status": status})
    with pytest.raises(ValueError) as excinfo:
        mod.dispatch("deleteDiscoveryJob", _ev({"jobId": "j5"}))
    assert str(excinfo.value) == mod.DISCOVERY_JOB_RUNNING_REFUSAL
    item = ddb.Table("DiscoveryTable").get_item(Key={"jobId": "j5"})["Item"]
    assert item["status"] == status


def test_a_job_with_no_status_write_for_an_hour_can_be_deleted(ddb_env):
    mod, ddb = ddb_env
    ddb.Table("DiscoveryTable").put_item(
        Item={
            "jobId": "j6",
            "status": "ANALYZING",
            "updatedAt": "2026-01-01T00:00:00.000Z",
        }
    )
    assert mod.dispatch("deleteDiscoveryJob", _ev({"jobId": "j6"})) is True
    assert "Item" not in ddb.Table("DiscoveryTable").get_item(Key={"jobId": "j6"})


class _RowChangesBeforeDelete:
    """A discovery table whose row changes between the read and the delete.

    ``change`` runs on the real table just before the conditional delete, which is
    the window two concurrent deletes (or a TTL expiry, or a restarted job) share.
    """

    def __init__(self, table, change):
        self._table = table
        self._change = change

    def get_item(self, **kwargs):
        return self._table.get_item(**kwargs)

    def delete_item(self, **kwargs):
        self._change(self._table)
        return self._table.delete_item(**kwargs)


def test_a_job_deleted_by_someone_else_in_between_reports_success(ddb_env, monkeypatch):
    mod, ddb = ddb_env
    _seed_discovery(mod, {"jobId": "j8", "status": "COMPLETED"})
    table = ddb.Table("DiscoveryTable")
    racing = _RowChangesBeforeDelete(
        table, lambda t: t.delete_item(Key={"jobId": "j8"})
    )
    monkeypatch.setattr(mod, "_discovery_table", lambda: racing)
    assert mod.dispatch("deleteDiscoveryJob", _ev({"jobId": "j8"})) is True
    assert "Item" not in table.get_item(Key={"jobId": "j8"})


def test_a_job_that_starts_again_in_between_is_still_refused(ddb_env, monkeypatch):
    mod, ddb = ddb_env
    _seed_discovery(mod, {"jobId": "j9", "status": "COMPLETED"})
    table = ddb.Table("DiscoveryTable")

    def restart(t):
        t.update_item(
            Key={"jobId": "j9"},
            UpdateExpression="SET #s = :s",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":s": "ANALYZING"},
        )

    monkeypatch.setattr(
        mod, "_discovery_table", lambda: _RowChangesBeforeDelete(table, restart)
    )
    with pytest.raises(ValueError) as excinfo:
        mod.dispatch("deleteDiscoveryJob", _ev({"jobId": "j9"}))
    assert str(excinfo.value) == mod.DISCOVERY_JOB_RUNNING_REFUSAL
    assert table.get_item(Key={"jobId": "j9"})["Item"]["status"] == "ANALYZING"


def test_a_status_write_after_delete_does_not_recreate_the_row(ddb_env):
    mod, ddb = ddb_env
    _seed_discovery(mod, {"jobId": "j7", "status": "COMPLETED"})
    assert mod.dispatch("deleteDiscoveryJob", _ev({"jobId": "j7"})) is True
    args = {"jobId": "j7", "status": "COMPLETED"}
    assert mod._DISPATCH["updateDiscoveryJobStatus"]({"arguments": args}) is None
    assert "Item" not in ddb.Table("DiscoveryTable").get_item(Key={"jobId": "j7"})


def _seed_discovery_rows(ddb):
    table = ddb.Table("DiscoveryTable")
    table.put_item(
        Item={
            "jobId": "mine",
            "status": "QUEUED",
            "version": "acme-a",
            "createdBy": AUTHOR_SUB,
        }
    )
    table.put_item(
        Item={
            "jobId": "other",
            "status": "QUEUED",
            "version": "globex",
            "createdBy": "sub-someone-else",
        }
    )
    table.put_item(Item={"jobId": "unstamped", "status": "QUEUED"})
    # In the Author's scope and started by someone else.
    table.put_item(
        Item={
            "jobId": "theirs",
            "status": "QUEUED",
            "version": "acme-b",
            "createdBy": "sub-someone-else",
        }
    )
    return table


#: The Cognito sub of the Author the discovery tests call as.
AUTHOR_SUB = "sub-author"


def _job_ids(mod, event):
    return sorted(
        j["jobId"] for j in mod.dispatch("listDiscoveryJobs", event)["DiscoveryJobs"]
    )


def _author(args, username="scoped@example.com", sub=AUTHOR_SUB):
    return _ev(args, username=username, groups=("Author",), sub=sub)


def test_a_scoped_author_lists_only_their_own_jobs_in_scope(ddb_env):
    mod, ddb = ddb_env
    _seed_discovery_rows(ddb)
    assert _job_ids(mod, _author({})) == ["mine"]


def test_an_unscoped_author_lists_only_the_jobs_they_started(ddb_env):
    mod, ddb = ddb_env
    _seed_discovery_rows(ddb)
    assert _job_ids(mod, _author({}, username="user@example.com")) == ["mine"]


def test_an_author_with_no_sub_claim_lists_no_job(ddb_env):
    mod, ddb = ddb_env
    _seed_discovery_rows(ddb)
    assert _job_ids(mod, _author({}, username="user@example.com", sub="")) == []


def test_admins_list_every_job(ddb_env):
    mod, ddb = ddb_env
    _seed_discovery_rows(ddb)
    everything = ["mine", "other", "theirs", "unstamped"]
    assert _job_ids(mod, _ev({}, username="scoped@example.com")) == everything
    assert _job_ids(mod, _ev({})) == everything


@pytest.mark.parametrize("job_id", ["other", "unstamped", "never-existed", "theirs"])
def test_a_scoped_author_cannot_delete_a_job_outside_scope_or_not_theirs(
    ddb_env, job_id
):
    mod, ddb = ddb_env
    table = _seed_discovery_rows(ddb)
    before = table.get_item(Key={"jobId": job_id}).get("Item")
    # ResourceAccessDenied, on every branch alike: the dispatcher labels it a
    # per-object refusal, and one label for all four says nothing about which
    # branch answered.
    with pytest.raises(ResourceAccessDenied) as excinfo:
        mod.dispatch("deleteDiscoveryJob", _author({"jobId": job_id}))
    assert str(excinfo.value) == mod.document_scope.REFUSAL
    assert table.get_item(Key={"jobId": job_id}).get("Item") == before


@pytest.mark.parametrize("job_id", ["other", "unstamped", "theirs", "never-existed"])
def test_an_unscoped_author_cannot_delete_another_users_job(ddb_env, job_id):
    mod, ddb = ddb_env
    table = _seed_discovery_rows(ddb)
    with pytest.raises(ResourceAccessDenied) as excinfo:
        mod.dispatch(
            "deleteDiscoveryJob",
            _author({"jobId": job_id}, username="user@example.com"),
        )
    assert str(excinfo.value) == mod.document_scope.REFUSAL
    if job_id != "never-existed":
        assert "Item" in table.get_item(Key={"jobId": job_id})


def test_a_scoped_author_deletes_their_own_job_in_scope(ddb_env):
    mod, ddb = ddb_env
    table = _seed_discovery_rows(ddb)
    assert mod.dispatch("deleteDiscoveryJob", _author({"jobId": "mine"})) is True
    assert "Item" not in table.get_item(Key={"jobId": "mine"})


def test_a_running_job_the_author_started_clears_authorization_and_is_kept(ddb_env):
    """The live RBAC matrix drives deleteDiscoveryJob with such a job.

    scripts/test_api_rbac.py (seed_discovery_job) seeds a running job the matrix
    Author started, so that both admitted roles pass every authorization check and
    are then refused as running (400), and the Admin call, which comes first,
    cannot delete the row before the Author's call reads it.
    """
    from datetime import datetime, timezone

    mod, ddb = ddb_env
    table = ddb.Table("DiscoveryTable")
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    table.put_item(
        Item={
            "jobId": "running",
            "status": "IN_PROGRESS",
            "createdBy": AUTHOR_SUB,
            "version": "default",
            "createdAt": now,
            "updatedAt": now,
        }
    )
    for event in (
        _ev({"jobId": "running"}),
        _author({"jobId": "running"}, username="user@example.com"),
    ):
        with pytest.raises(ValueError) as excinfo:
            mod.dispatch("deleteDiscoveryJob", event)
        assert str(excinfo.value) == mod.DISCOVERY_JOB_RUNNING_REFUSAL
    assert "Item" in table.get_item(Key={"jobId": "running"})


def test_an_admin_deletes_any_job(ddb_env):
    mod, ddb = ddb_env
    table = _seed_discovery_rows(ddb)
    for job_id in ("mine", "other", "theirs", "unstamped"):
        assert (
            mod.dispatch(
                "deleteDiscoveryJob",
                _ev({"jobId": job_id}, username="scoped@example.com"),
            )
            is True
        )
    assert table.scan()["Items"] == []


# ------------------------------ RBAC -------------------------------------- #
def test_iam_only_ops_reject_cognito_caller(ddb_env):
    """updateDiscoveryJobStatus / updateAgentJobStatus are backend-only; a
    Cognito user (any group) must never reach them via dispatch()."""
    mod, _ = ddb_env
    for field in ("updateDiscoveryJobStatus", "updateAgentJobStatus"):
        with pytest.raises(PermissionError):
            mod.dispatch(
                field, _ev({"jobId": "x", "status": "QUEUED"}, groups=("Admin",))
            )


def test_group_restricted_ops_enforce_groups(ddb_env):
    mod, _ = ddb_env
    # listDiscoveryJobs/deleteDiscoveryJob require Admin/Author.
    for field, args in (
        ("listDiscoveryJobs", {}),
        ("deleteDiscoveryJob", {"jobId": "z"}),
    ):
        with pytest.raises(PermissionError):
            mod.dispatch(field, _ev(args, groups=("Viewer",)))
        with pytest.raises(PermissionError):
            mod.dispatch(field, _ev(args, groups=()))
    # agent read ops require Admin/Author/Viewer (Reviewer excluded).
    with pytest.raises(PermissionError):
        mod.dispatch("listAgentJobs", _ev({}, groups=("Reviewer",)))
    # getDocument and deleteAgentJob name no particular group but do require an
    # assigned one (`ANY_GROUP`): document content is not readable by a caller an
    # administrator has not onboarded, which self-service sign-up produces. Any one
    # group is enough. The untracked key "nope" is refused to a role without Test
    # Studio, so the lowest-privilege role is shown passing the floor on a tracked
    # document, and a Test Studio role on the untracked key.
    mod._tracking_table().put_item(Item={"PK": "doc#floor.pdf", "SK": "none"})
    mod.dispatch("getDocument", _ev({"ObjectKey": "floor.pdf"}, groups=("Viewer",)))
    mod.dispatch("getDocument", _ev({"ObjectKey": "nope"}, groups=("Author",)))
    with pytest.raises(PermissionError, match="requires an assigned group"):
        mod.dispatch("getDocument", _ev({"ObjectKey": "nope"}, groups=()))
    # The date-partition lists return index rows carrying ObjectKey with no
    # filtering, Test Studio runs' documents included, so they are for the groups
    # that have Test Studio: a Viewer or Reviewer is refused, as is a caller in no
    # group.
    for groups in (("Admin",), ("Author",), ("Annotator",)):
        mod.dispatch(
            "listDocumentsDateHour",
            _ev({"date": "2024-01-01", "hour": 0}, groups=groups),
        )
    for groups in (("Viewer",), ("Reviewer",), ("Viewer", "Reviewer"), ()):
        for field, args in (
            ("listDocumentsDateHour", {"date": "2024-01-01", "hour": 0}),
            ("listDocumentsDateShard", {"date": "2024-01-01", "shard": 0}),
        ):
            with pytest.raises(PermissionError, match="^Unauthorized"):
                mod.dispatch(field, _ev(args, groups=groups))


# ----------------------------- agent jobs ---------------------------------- #
def test_agent_job_user_scoping(ddb_env):
    """A user must only see their own agent jobs (PK = agent#<email>)."""
    mod, ddb = ddb_env
    table = ddb.Table("AgentTable")
    table.put_item(
        Item={"PK": "agent#alice@x.com", "SK": "jobA", "status": "COMPLETED"}
    )
    table.put_item(Item={"PK": "agent#bob@x.com", "SK": "jobB", "status": "RUNNING"})

    # Alice sees only her job
    alice = mod.dispatch("listAgentJobs", _ev({}, username="alice@x.com"))
    assert [j["jobId"] for j in alice["items"]] == ["jobA"]

    # Bob's getAgentJobStatus for Alice's job returns None (scoped out)
    miss = mod.dispatch(
        "getAgentJobStatus", _ev({"jobId": "jobA"}, username="bob@x.com")
    )
    assert miss is None

    hit = mod.dispatch(
        "getAgentJobStatus", _ev({"jobId": "jobB"}, username="bob@x.com")
    )
    assert hit["status"] == "RUNNING"


def test_agent_update_status_terminal(ddb_env):
    mod, ddb = ddb_env
    ddb.Table("AgentTable").put_item(
        Item={"PK": "agent#carol@x.com", "SK": "jC", "status": "RUNNING"}
    )
    ok = _seed_agent_update(
        mod,
        {
            "jobId": "jC",
            "userId": "carol@x.com",
            "status": "COMPLETED",
            "result": "{}",
        },
    )
    assert ok is True
    got = mod.dispatch(
        "getAgentJobStatus", _ev({"jobId": "jC"}, username="carol@x.com")
    )
    assert got["status"] == "COMPLETED"
    assert got["completedAt"]


def test_agent_delete(ddb_env):
    mod, ddb = ddb_env
    ddb.Table("AgentTable").put_item(
        Item={"PK": "agent#dave@x.com", "SK": "jD", "status": "RUNNING"}
    )
    assert (
        mod.dispatch("deleteAgentJob", _ev({"jobId": "jD"}, username="dave@x.com"))
        is True
    )
    assert (
        mod.dispatch("getAgentJobStatus", _ev({"jobId": "jD"}, username="dave@x.com"))
        is None
    )


def test_handles_known_and_unknown():
    mod = _load_ddb_direct()
    assert mod.handles("listDiscoveryJobs")
    assert mod.handles("getAgentJobStatus")
    assert not mod.handles("listDocuments")


def test_a_caller_supplied_limit_is_clamped_not_passed_through(ddb_env):
    """`Limit` went straight to DynamoDB with no ceiling.

    The dispatcher's central validation spec carries type shapes only — there is no
    `maximum` vocabulary in it — so a numeric argument is bounded in the handler or
    not at all.
    """
    mod, ddb = ddb_env
    table = ddb.Table("AgentTable")
    for i in range(5):
        table.put_item(
            Item={"PK": "agent#eve@x.com", "SK": f"j{i}", "status": "COMPLETED"}
        )

    assert mod._clamped_limit(10_000) == mod._MAX_PAGE_SIZE
    assert mod._clamped_limit(3) == 3

    # An oversized request still answers, bounded.
    out = mod.dispatch("listAgentJobs", _ev({"limit": 10_000}, username="eve@x.com"))
    assert len(out["items"]) == 5


def test_a_non_positive_limit_is_a_client_error_not_a_server_fault(ddb_env):
    """DynamoDB rejects `Limit <= 0` with a ValidationException, which the
    dispatcher reports as 500. It is a caller input error."""
    mod, ddb = ddb_env
    ddb.Table("AgentTable").put_item(
        Item={"PK": "agent#zed@x.com", "SK": "j0", "status": "COMPLETED"}
    )

    out = mod.dispatch("listAgentJobs", _ev({"limit": -1}, username="zed@x.com"))

    assert len(out["items"]) == 1


def test_a_non_numeric_limit_is_a_valueerror_so_the_dispatcher_reports_400():
    mod = _load_ddb_direct()
    with pytest.raises(ValueError, match="limit must be an integer"):
        mod._clamped_limit("not-a-number")


# ------------------------ configuration scope ------------------------------- #
def _put_doc(ddb, key, profile=None):
    item = {"PK": f"doc#{key}", "SK": "none", "ObjectKey": key}
    if profile:
        item["ConfigVersion"] = profile
    ddb.Table("TrackingTable").put_item(Item=item)


def _scoped(args):
    return _ev(args, username="scoped@example.com", groups=("Viewer",))


@pytest.mark.parametrize(
    "key,profile,allowed",
    [
        ("a.pdf", "acme-invoices", True),
        ("g.pdf", "globex-w2", False),
        ("bare.pdf", None, False),
        # An absent key is refused, not answered null, for a scoped caller.
        ("missing.pdf", "skip", False),
    ],
)
def test_get_document_is_refused_outside_the_callers_scope(
    ddb_env, key, profile, allowed
):
    mod, ddb = ddb_env
    if profile != "skip":
        _put_doc(ddb, key, profile)
    if allowed:
        assert (
            mod.dispatch("getDocument", _scoped({"ObjectKey": key}))["ObjectKey"] == key
        )
    else:
        with pytest.raises(PermissionError, match="^Unauthorized"):
            mod.dispatch("getDocument", _scoped({"ObjectKey": key}))


def test_get_document_is_unchanged_for_an_admin_and_an_unscoped_user(ddb_env):
    mod, ddb = ddb_env
    _put_doc(ddb, "g.pdf", "globex-w2")
    for groups in (("Admin",), ("Viewer",)):
        out = mod.dispatch("getDocument", _ev({"ObjectKey": "g.pdf"}, groups=groups))
        assert out["ObjectKey"] == "g.pdf"
    assert (
        mod.dispatch("getDocument", _ev({"ObjectKey": "nope"}, groups=("Author",)))
        is None
    )


def test_get_document_answers_a_missing_key_as_a_withheld_one_without_test_studio(
    ddb_env,
):
    # A Viewer or Reviewer is refused a Test Studio run's document. A key no
    # document is tracked under gets the same refusal, whether or not its folder is
    # a run's, so the answer does not say which runs exist.
    mod, ddb = ddb_env
    table = ddb.Table("TrackingTable")
    table.put_item(Item={"PK": "testrun#Set-20261224-101010", "SK": "metadata"})
    table.put_item(
        Item={"PK": "doc#Set-20261224-101010/a.pdf", "SK": "none", "TestSetId": "s"}
    )
    for groups in (("Viewer",), ("Reviewer",)):
        answers = set()
        for key in (
            "Set-20261224-101010/a.pdf",
            "Set-20261224-101010/missing.pdf",
            "elsewhere/missing.pdf",
            "missing.pdf",
        ):
            with pytest.raises(PermissionError) as refused:
                mod.dispatch("getDocument", _ev({"ObjectKey": key}, groups=groups))
            answers.add(str(refused.value))
        assert answers == {
            "Unauthorized: you are not permitted to act on that document."
        }


def test_strict_mode_refuses_get_document_to_an_unscoped_non_admin(
    ddb_env, monkeypatch
):
    mod, ddb = ddb_env
    _put_doc(ddb, "a.pdf", "acme-invoices")
    monkeypatch.setenv("TENANT_ISOLATION_MODE", "Strict")
    with pytest.raises(PermissionError):
        mod.dispatch("getDocument", _ev({"ObjectKey": "a.pdf"}, groups=("Viewer",)))
    assert (
        mod.dispatch("getDocument", _ev({"ObjectKey": "a.pdf"}))["ObjectKey"] == "a.pdf"
    )


@pytest.mark.parametrize(
    "field,args",
    [
        ("listDocumentsDateHour", {"date": "2026-06-29", "hour": 14}),
        ("listDocumentsDateShard", {"date": "2026-06-29", "shard": 2}),
    ],
)
def test_the_raw_date_partition_reads_refuse_a_scoped_caller(
    ddb_env, monkeypatch, field, args
):
    mod, _ = ddb_env
    # An Author, since these lists are for the groups that have Test Studio.
    with pytest.raises(PermissionError, match="configuration scope"):
        mod.dispatch(
            field, _ev(args, username="scoped@example.com", groups=("Author",))
        )
    # Unscoped and Admin callers are served as before ...
    assert "Documents" in mod.dispatch(field, _ev(args, groups=("Author",)))
    assert "Documents" in mod.dispatch(field, _ev(args))
    # ... and under strict isolation only the Admin is.
    monkeypatch.setenv("TENANT_ISOLATION_MODE", "Strict")
    with pytest.raises(PermissionError):
        mod.dispatch(field, _ev(args, groups=("Author",)))
    assert "Documents" in mod.dispatch(field, _ev(args))


# ----------------------------- agent job paging ---------------------------- #
def _seed_agent_jobs(ddb, user, count):
    table = ddb.Table("AgentTable")
    for i in range(count):
        table.put_item(
            Item={"PK": f"agent#{user}", "SK": f"job{i:02d}", "status": "COMPLETED"}
        )


def _all_agent_job_pages(mod, username, limit=2):
    seen, tokens, token = [], [], None
    for _ in range(10):
        args = {"limit": limit, **({"nextToken": token} if token else {})}
        page = mod.dispatch("listAgentJobs", _ev(args, username=username))
        seen += [j["jobId"] for j in page["items"]]
        token = page["nextToken"]
        if not token:
            break
        tokens.append(token)
    return seen, tokens


def test_list_agent_jobs_accepts_the_token_it_issued(ddb_env):
    """Paging through the caller's own history reads every job exactly once.

    The token used to be ``str(LastEvaluatedKey)``, passed back to DynamoDB as a
    string, so the second page always failed.
    """
    mod, ddb = ddb_env
    _seed_agent_jobs(ddb, "pat@x.com", 5)

    seen, tokens = _all_agent_job_pages(mod, "pat@x.com")

    assert len(tokens) >= 2
    assert sorted(seen) == [f"job{i:02d}" for i in range(5)]


def test_list_agent_jobs_seals_its_token(ddb_env):
    """The token is sealed: it starts with the sealed prefix and names no key."""
    mod, ddb = ddb_env
    _seed_agent_jobs(ddb, "pat@x.com", 3)

    _, tokens = _all_agent_job_pages(mod, "pat@x.com")

    assert tokens
    for token in tokens:
        assert token.startswith(page_tokens.SEALED_PREFIX)
        for revealing in ("agent#", "pat@x.com", "job0"):
            assert revealing not in token


@pytest.mark.parametrize(
    "token",
    [
        "{'PK': 'agent#pat@x.com', 'SK': 'job03'}",
        '{"PK": "agent#pat@x.com", "SK": "job03"}',
        "not base64 at all!",
        # The encoded format this listing issued before its tokens were sealed.
        encode_page_token({"PK": "agent#pat@x.com", "SK": "job00"}),
    ],
)
def test_list_agent_jobs_refuses_a_token_it_did_not_issue(ddb_env, token):
    mod, ddb = ddb_env
    _seed_agent_jobs(ddb, "pat@x.com", 1)

    with pytest.raises(ValueError, match="^BAD_CURSOR: nextToken is not valid"):
        mod.dispatch("listAgentJobs", _ev({"nextToken": token}, username="pat@x.com"))


def test_list_agent_jobs_refuses_another_callers_token(ddb_env):
    """A token issued to one caller is refused for another, before the query."""
    mod, ddb = ddb_env
    _seed_agent_jobs(ddb, "someone@x.com", 3)
    _, tokens = _all_agent_job_pages(mod, "someone@x.com")
    assert tokens

    with pytest.raises(ValueError, match="^BAD_CURSOR: nextToken is not valid"):
        mod.dispatch(
            "listAgentJobs", _ev({"nextToken": tokens[0]}, username="pat@x.com")
        )


def test_list_agent_jobs_refuses_a_sealed_position_in_another_partition(ddb_env):
    """A position outside the caller's partition is refused even when sealed right."""
    mod, ddb = ddb_env
    _seed_agent_jobs(ddb, "pat@x.com", 1)
    event = _ev({}, username="pat@x.com")
    foreign = page_tokens.seal(
        {"k": {"PK": "agent#someone@x.com", "SK": "job00"}},
        operation="listAgentJobs",
        principal=mod._token_principal(event),
        listing={"userId": "pat@x.com"},
    )

    with pytest.raises(ValueError, match="^BAD_CURSOR: nextToken is not valid"):
        mod.dispatch("listAgentJobs", _ev({"nextToken": foreign}, username="pat@x.com"))


def test_list_agent_jobs_refuses_an_expired_token(ddb_env, monkeypatch):
    mod, ddb = ddb_env
    _seed_agent_jobs(ddb, "pat@x.com", 3)
    _, tokens = _all_agent_job_pages(mod, "pat@x.com")
    assert tokens
    later = page_tokens.time.time() + page_tokens.TOKEN_TTL_SECONDS + 3600
    monkeypatch.setattr(page_tokens.time, "time", lambda: later)

    with pytest.raises(ValueError, match="^BAD_CURSOR: nextToken is not valid"):
        mod.dispatch(
            "listAgentJobs", _ev({"nextToken": tokens[0]}, username="pat@x.com")
        )


# --------------------------- Test Studio run documents ---------------------- #
def _put_run(ddb, run_id):
    ddb.Table("TrackingTable").put_item(
        Item={"PK": f"testrun#{run_id}", "SK": "metadata", "Status": "COMPLETE"}
    )


@pytest.mark.parametrize(
    "key,attrs,run",
    [
        ("run-a/inv.pdf", {"TestSetId": "set-1"}, None),
        ("run-b/inv.pdf", {"SubmissionSource": "test-studio"}, None),
        # A document stored before the markers were recorded: its key's first
        # folder names a test run that has a record.
        ("lending-20260101-120000/inv.pdf", {}, "lending-20260101-120000"),
    ],
)
def test_get_document_refuses_a_test_run_document_to_a_role_without_test_studio(
    ddb_env, key, attrs, run
):
    mod, ddb = ddb_env
    ddb.Table("TrackingTable").put_item(
        Item={"PK": f"doc#{key}", "SK": "none", "ObjectKey": key, **attrs}
    )
    if run:
        _put_run(ddb, run)
    for groups in (("Viewer",), ("Reviewer",), ("Viewer", "Reviewer")):
        with pytest.raises(PermissionError, match="^Unauthorized"):
            mod.dispatch("getDocument", _ev({"ObjectKey": key}, groups=groups))
    for groups in (("Admin",), ("Author",), ("Annotator",), ("Viewer", "Author")):
        out = mod.dispatch("getDocument", _ev({"ObjectKey": key}, groups=groups))
        assert out["ObjectKey"] == key
        assert out["IsTestRunDocument"] is True


def test_get_document_serves_an_upload_to_every_role_and_marks_it(ddb_env):
    mod, ddb = ddb_env
    # A folder that is not a test run's name: no run record, so not a test run.
    _put_doc(ddb, "invoices/inv.pdf")
    for groups in (("Viewer",), ("Reviewer",), ("Admin",)):
        out = mod.dispatch(
            "getDocument", _ev({"ObjectKey": "invoices/inv.pdf"}, groups=groups)
        )
        assert out["IsTestRunDocument"] is False


def test_get_document_refuses_a_missing_key_under_a_test_run_alike(ddb_env):
    """An absent key under a run's folder gets the refusal a present one gets, so
    the answer does not say which test-run documents exist."""
    mod, ddb = ddb_env
    _put_run(ddb, "run-c")
    with pytest.raises(PermissionError, match="^Unauthorized"):
        mod.dispatch(
            "getDocument", _ev({"ObjectKey": "run-c/x.pdf"}, groups=("Viewer",))
        )
    assert (
        mod.dispatch(
            "getDocument", _ev({"ObjectKey": "run-c/x.pdf"}, groups=("Author",))
        )
        is None
    )


def test_every_get_document_refusal_is_a_per_object_one_alike(ddb_env):
    """Each way getDocument refuses a key is a decision about that key, so each is
    ``ResourceAccessDenied`` (labelled ``authzControl: "resource"``) with one
    message: the label and the text say nothing about which rule refused."""
    mod, ddb = ddb_env
    _put_doc(ddb, "g.pdf", "globex-w2")
    ddb.Table("TrackingTable").put_item(
        Item={"PK": "doc#run-a/inv.pdf", "SK": "none", "TestSetId": "set-1"}
    )
    cases = [
        # Out of the scoped caller's profile scope.
        ("g.pdf", _scoped),
        # No document is tracked under the key, for a scoped caller.
        ("missing.pdf", _scoped),
        # No document is tracked under the key, for a caller without Test Studio.
        ("missing.pdf", lambda a: _ev(a, groups=("Viewer",))),
        # A Test Studio run's document, for a caller without Test Studio.
        ("run-a/inv.pdf", lambda a: _ev(a, groups=("Reviewer",))),
    ]
    answers = set()
    for key, event in cases:
        with pytest.raises(ResourceAccessDenied) as refused:
            mod.dispatch("getDocument", event({"ObjectKey": key}))
        answers.add(str(refused.value))
    assert answers == {"Unauthorized: you are not permitted to act on that document."}


def test_an_authors_jobs_are_found_past_a_page_of_other_users_jobs(ddb_env):
    mod, ddb = ddb_env
    table = ddb.Table("DiscoveryTable")
    for n in range(3 * mod._DISCOVERY_LIST_PAGE):
        table.put_item(
            Item={"jobId": f"other-{n:03d}", "status": "COMPLETED", "createdBy": "x"}
        )
    table.put_item(
        Item={"jobId": "mine", "status": "COMPLETED", "createdBy": AUTHOR_SUB}
    )
    assert _job_ids(mod, _author({}, username="user@example.com")) == ["mine"]


def test_an_author_deleting_a_job_that_does_not_exist_gets_the_same_refusal(ddb_env):
    mod, _ddb = ddb_env
    with pytest.raises(PermissionError) as excinfo:
        mod.dispatch(
            "deleteDiscoveryJob",
            _author({"jobId": "never-existed"}, username="user@example.com"),
        )
    assert str(excinfo.value) == mod.document_scope.REFUSAL
