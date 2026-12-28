# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for the Test Set Generator feature API."""

from __future__ import annotations

import ast
import importlib
import json
import re
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

_HANDLER_DIR = Path(__file__).resolve().parents[1]
_QUEUE_NAME = "TestBootstrapQueue"
_TRACKING_TABLE = "TestBootstrapTracking"
_HOST_TABLE = "TestHostTracking"


@pytest.fixture
def mod(monkeypatch):
    monkeypatch.setenv("BOOTSTRAP_TRACKING_TABLE", _TRACKING_TABLE)
    monkeypatch.setenv("HOST_TRACKING_TABLE", _HOST_TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-west-2")
    sys.path.insert(0, str(_HANDLER_DIR))
    sys.modules.pop("handler", None)
    m = importlib.import_module("handler")
    sys.path.remove(str(_HANDLER_DIR))
    # A caller who is not an Admin has their configuration scope read from the host
    # UsersTable; here they have no row, so they are unrestricted.
    # test_profile_write_rule.py covers the lookup and the scoped cases.
    monkeypatch.setattr(m, "_caller_allowed_versions", lambda claims: None)
    return m


def _make_queue(mod):
    sqs = boto3.client("sqs", region_name="us-west-2")
    url = sqs.create_queue(QueueName=_QUEUE_NAME)["QueueUrl"]
    mod._QUEUE_URL = url
    mod._sqs = sqs
    return url


def _mocked_dynamodb(mod):
    """A DynamoDB resource built inside the mock, bound onto the handler.

    ``handler`` creates ``_dynamodb`` at import, which the ``mod`` fixture does
    during setup — before the test's ``@mock_aws`` starts. moto only intercepts
    clients created while it is active, so that one keeps the real endpoint and the
    handler's scans and updates go to the live account (a table created here is
    then invisible to it, which is how this was noticed). Rebinding it is the same
    thing ``_make_queue`` does for ``_sqs``.
    """
    mod._dynamodb = boto3.resource("dynamodb", region_name="us-west-2")
    return mod._dynamodb


def _make_host_table(mod):
    ddb = _mocked_dynamodb(mod)
    ddb.create_table(
        TableName=_HOST_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
    )
    return ddb.Table(_HOST_TABLE)


def _post(mod, path, body, *, groups="[Admin]"):
    claims = {} if groups is None else {"cognito:groups": groups}
    event = {
        "rawPath": path,
        "requestContext": {
            "http": {"method": "POST"},
            "authorizer": {"jwt": {"claims": claims}},
        },
        "body": json.dumps(body),
    }
    return mod.lambda_handler(event, None)


def _get(mod, path, *, groups="[Admin]"):
    claims = {} if groups is None else {"cognito:groups": groups}
    event = {
        "rawPath": path,
        "requestContext": {
            "http": {"method": "GET"},
            "authorizer": {"jwt": {"claims": claims}},
        },
    }
    return mod.lambda_handler(event, None)


class TestTestSetDest:
    def test_append_valid_id(self, mod):
        dest = mod._test_set_dest({"testSetId": "fake-w2"})
        assert dest == {
            "testSetId": "fake-w2",
            "testSetName": "fake-w2",
            "append": True,
        }

    def test_append_invalid_id_rejected(self, mod):
        with pytest.raises(mod._BadRequest):
            mod._test_set_dest({"testSetId": "bad/id"})

    def test_append_overlong_id_rejected(self, mod):
        with pytest.raises(mod._BadRequest):
            mod._test_set_dest({"testSetId": "a" * 51})

    def test_create_new_valid(self, mod):
        dest = mod._test_set_dest({"testSetName": "W2 Synthetic"})
        assert dest == {
            "testSetId": "w2-synthetic",
            "testSetName": "W2 Synthetic",
            "append": False,
        }

    def test_create_new_bad_name_rejected(self, mod):
        with pytest.raises(mod._BadRequest):
            mod._test_set_dest({"testSetName": "bad/name"})

    def test_missing_destination_rejected(self, mod):
        with pytest.raises(mod._BadRequest):
            mod._test_set_dest({})


class TestRbac:
    @mock_aws
    def test_generate_requires_write_group(self, mod):
        resp = _post(mod, "/generate", {"prompt": "a W2"}, groups="[Viewer]")
        assert resp["statusCode"] == 403

    @mock_aws
    def test_generate_from_config_requires_write_group(self, mod):
        resp = _post(
            mod,
            "/generate-from-config",
            {"versionName": "v1", "className": "W2"},
            groups="[Viewer]",
        )
        assert resp["statusCode"] == 403

    @mock_aws
    def test_author_can_generate(self, mod):
        _make_queue(mod)
        _make_host_table(mod)
        resp = _post(
            mod,
            "/generate",
            {"prompt": "a W2", "testSetName": "W2 Synthetic"},
            groups="[Author]",
        )
        assert resp["statusCode"] == 202
        assert json.loads(resp["body"])["jobId"]


class TestGenerateBodyShape:
    @pytest.mark.parametrize(
        "body,error",
        [
            ({"schema": [1, 2], "testSetName": "X"}, "schema must be a JSON object"),
            ({"schema": "a W2", "testSetName": "X"}, "schema must be a JSON object"),
            ({"prompt": 5, "testSetName": "X"}, "prompt must be a string"),
            (
                {"prompt": "a W2", "className": ["W2"], "testSetName": "X"},
                "className must be a string",
            ),
            (
                {"schema": {"type": "object"}, "configVersion": 1, "testSetName": "X"},
                "configVersion must be a string",
            ),
            (
                {"prompt": "a W2", "scenario": {"a": 1}, "testSetName": "X"},
                "scenario must be a string",
            ),
            ({"prompt": True, "testSetName": "X"}, "prompt must be a string"),
            ({"prompt": "a W2", "testSetName": 5}, "testSetName must be a string"),
            ({"prompt": "a W2", "testSetId": ["x"]}, "testSetId must be a string"),
            (["a W2"], "the request body must be a JSON object"),
        ],
    )
    def test_a_malformed_body_is_refused_before_anything_is_reserved(
        self, mod, monkeypatch, body, error
    ):
        def _must_not_run(message):
            raise AssertionError("a malformed body reached the reservation")

        monkeypatch.setattr(mod, "_enqueue_job", _must_not_run)
        resp = _post(mod, "/generate", body)
        assert resp["statusCode"] == 400
        assert json.loads(resp["body"])["error"] == error

    @pytest.mark.parametrize(
        "body,error",
        [
            (
                {"versionName": {"a": 1}, "className": "W2", "testSetName": "X"},
                "versionName must be a string",
            ),
            (
                {"versionName": "v1", "className": ["W2"], "testSetName": "X"},
                "className must be a string",
            ),
            (
                {
                    "versionName": "v1",
                    "className": "W2",
                    "scenario": 3,
                    "testSetName": "X",
                },
                "scenario must be a string",
            ),
            (
                {"versionName": "v1", "className": "W2", "testSetName": 5},
                "testSetName must be a string",
            ),
            (
                {"versionName": "v1", "className": "W2", "testSetId": {"a": 1}},
                "testSetId must be a string",
            ),
        ],
    )
    def test_a_malformed_from_config_body_is_refused_before_anything_is_reserved(
        self, mod, monkeypatch, body, error
    ):
        def _must_not_run(message):
            raise AssertionError("a malformed body reached the reservation")

        monkeypatch.setattr(mod, "_enqueue_job", _must_not_run)
        resp = _post(mod, "/generate-from-config", body)
        assert resp["statusCode"] == 400
        assert json.loads(resp["body"])["error"] == error

    def test_a_well_formed_from_config_body_still_reaches_the_reservation(
        self, mod, monkeypatch
    ):
        sent = []
        monkeypatch.setattr(
            mod, "_enqueue_job", lambda message: sent.append(message) or "j"
        )
        resp = _post(
            mod,
            "/generate-from-config",
            {"versionName": "v1", "className": "W2", "testSetName": "X"},
        )
        assert resp["statusCode"] == 202
        assert sent[0]["targetVersion"] == "v1"

    @pytest.mark.parametrize("name", ["className", "versionName", "prompt"])
    def test_a_malformed_suggest_body_is_refused_before_the_model_is_called(
        self, mod, monkeypatch, name
    ):
        class _NoModel:
            def invoke_model(self, **_kwargs):
                raise AssertionError("a malformed body reached the model")

        monkeypatch.setattr(mod, "_bedrock", _NoModel())
        resp = _post(mod, "/suggest-scenario", {name: 7})
        assert resp["statusCode"] == 400
        assert json.loads(resp["body"])["error"] == f"{name} must be a string"

    def test_a_well_formed_body_still_reaches_the_reservation(self, mod, monkeypatch):
        sent = []
        monkeypatch.setattr(
            mod, "_enqueue_job", lambda message: sent.append(message) or "j"
        )
        resp = _post(
            mod,
            "/generate",
            {"schema": {"type": "object"}, "configVersion": "v1", "testSetName": "X"},
        )
        assert resp["statusCode"] == 202
        assert sent[0]["preauthoredSchema"] == {"type": "object"}


def _make_tracking_table(mod):
    return _mocked_dynamodb(mod).create_table(
        TableName=_TRACKING_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "jobId", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "jobId", "KeyType": "HASH"}],
    )


def _iso(minutes_ago):
    from datetime import datetime, timedelta, timezone

    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()


class TestReapDeadJobs:
    """A runtime that dies mid-run must not leave the UI generating forever.

    The runtime's watchdog runs inside the container, so a container killed mid-stage
    leaves the job IN_PROGRESS with nothing alive to fail it. Observed on a dev stack:
    "generating" for 68 minutes after the runtime went silent, and it would have stayed
    that way indefinitely because the state is a database record, not client state.
    """

    @mock_aws
    def test_a_job_with_a_stale_heartbeat_is_failed(self, mod):
        table = _make_tracking_table(mod)
        table.put_item(
            Item={
                "jobId": "j1",
                "status": "IN_PROGRESS",
                "heartbeatAt": _iso(mod.STALE_HEARTBEAT_MINUTES + 5),
            }
        )

        resp = _get(mod, "/jobs")

        assert resp["statusCode"] == 200
        stored = table.get_item(Key={"jobId": "j1"})["Item"]
        assert stored["status"] == "FAILED"
        assert "stopped responding" in stored["errorMessage"]

    @mock_aws
    def test_a_recent_heartbeat_is_left_running(self, mod):
        """A long stage that completes no documents still pulses; it is alive."""
        table = _make_tracking_table(mod)
        table.put_item(
            Item={"jobId": "j1", "status": "IN_PROGRESS", "heartbeatAt": _iso(2)}
        )

        _get(mod, "/jobs")

        assert table.get_item(Key={"jobId": "j1"})["Item"]["status"] == "IN_PROGRESS"

    @mock_aws
    def test_a_job_with_no_heartbeat_is_left_alone(self, mod):
        """Jobs predating heartbeating must not be presumed dead."""
        table = _make_tracking_table(mod)
        table.put_item(Item={"jobId": "j1", "status": "IN_PROGRESS"})

        _get(mod, "/jobs")

        assert table.get_item(Key={"jobId": "j1"})["Item"]["status"] == "IN_PROGRESS"

    @mock_aws
    def test_a_completed_job_is_never_touched(self, mod):
        table = _make_tracking_table(mod)
        table.put_item(
            Item={
                "jobId": "j1",
                "status": "COMPLETED",
                "heartbeatAt": _iso(600),
            }
        )

        _get(mod, "/jobs")

        assert table.get_item(Key={"jobId": "j1"})["Item"]["status"] == "COMPLETED"

    @mock_aws
    def test_an_unparseable_heartbeat_is_not_treated_as_dead(self, mod):
        table = _make_tracking_table(mod)
        table.put_item(
            Item={"jobId": "j1", "status": "IN_PROGRESS", "heartbeatAt": "not-a-date"}
        )

        _get(mod, "/jobs")

        assert table.get_item(Key={"jobId": "j1"})["Item"]["status"] == "IN_PROGRESS"


class TestWritePathsAreGranted:
    """Every DynamoDB write this handler makes must have an IAM grant in the template.

    Source-level, and deliberately so. The reap path shipped review-clean once with no
    write grant at all: moto does not enforce IAM, both writes are wrapped in a broad
    except, and an AccessDeniedException logged at info reads exactly like routine
    cleanup noise. So the behavioural tests above all passed against code that could
    never write in a real account. Nothing but reading the template catches that, and
    the same shape recurs every time a write is added to a function whose Policies
    block is somewhere else in a 900-line file.
    """

    # dynamodb call -> the IAM action it needs, and the SAM policy templates that imply it
    _WRITE_ACTIONS = {
        "update_item": (
            "dynamodb:UpdateItem",
            ("DynamoDBCrudPolicy", "DynamoDBWritePolicy"),
        ),
        "put_item": ("dynamodb:PutItem", ("DynamoDBCrudPolicy", "DynamoDBWritePolicy")),
        "delete_item": ("dynamodb:DeleteItem", ("DynamoDBCrudPolicy",)),
    }

    @staticmethod
    def _api_function_policies() -> str:
        """The FeatureApiFunction Policies block, as raw text.

        Not parsed YAML: the block is full of short-form intrinsics (!Sub, !GetAtt,
        !Ref) that a plain safe_load rejects, and a substring check is enough to
        answer "is this action granted anywhere for this function".
        """
        template = (_HANDLER_DIR.parent / "template.yaml").read_text(encoding="utf-8")
        start = template.index("  FeatureApiFunction:")
        policies = template.index("      Policies:", start)
        end = template.index("      Events:", policies)
        return template[policies:end]

    def test_every_write_call_has_a_matching_grant(self):
        handler_src = (_HANDLER_DIR / "handler.py").read_text(encoding="utf-8")
        policies = self._api_function_policies()

        for call, (action, templates) in self._WRITE_ACTIONS.items():
            if f".{call}(" not in handler_src:
                continue
            granted = action in policies or any(t in policies for t in templates)
            assert granted, (
                f"handler.py calls {call}() but FeatureApiFunction's Policies grant "
                f"neither {action} nor {' / '.join(templates)}. The write will be "
                f"denied at runtime and the broad except will hide it."
            )

    def test_the_host_table_grant_covers_the_release_write(self):
        """The host grant is a hand-written Statement, so it is the easiest to miss.

        _release_host_test_set writes the *host* table, which no policy template covers
        (it is an ImportValue from the main stack, not a resource in this template), so
        the previous test would pass on the bootstrap grant alone.
        """
        policies = self._api_function_policies()
        host_grants = [
            line
            for line in policies.splitlines()
            if "TrackingTableName" in line and "Bootstrap" not in line
        ]
        assert host_grants, "no grant references the host TrackingTableName at all"

        host_block = policies[policies.index("TrackingTableName") - 600 :]
        assert "dynamodb:UpdateItem" in host_block, (
            "the host TrackingTable grant is read-only, so _release_host_test_set "
            "cannot clear a reaped job's test set off GENERATING — the spinner then "
            "waits for the host resolver's much longer window instead."
        )


def _import_with(monkeypatch, **env):
    for name in ("SUGGEST_MODEL_ID", "AWS_REGION", "AWS_DEFAULT_REGION"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("AWS_DEFAULT_REGION", env.get("AWS_DEFAULT_REGION", "us-west-2"))
    sys.path.insert(0, str(_HANDLER_DIR))
    sys.modules.pop("handler", None)
    try:
        return importlib.import_module("handler")
    finally:
        sys.path.remove(str(_HANDLER_DIR))
        sys.modules.pop("handler", None)


_SONNET = "anthropic.claude-sonnet-4-6"


@pytest.mark.parametrize(
    ("region", "expected"),
    [
        ("us-east-1", f"us.{_SONNET}"),
        ("us-west-2", f"us.{_SONNET}"),
        ("eu-central-1", f"eu.{_SONNET}"),
        ("eu-west-1", f"eu.{_SONNET}"),
        # The deploy-time swap leaves Sonnet 4.6 alone in Canada: its us. profile
        # is callable there.
        ("ca-central-1", f"us.{_SONNET}"),
    ],
)
def test_the_suggest_fallback_is_callable_from_the_region(
    monkeypatch, region, expected
):
    """GeneratorModelId defaults to empty, so a deployed stack takes this path."""
    assert _import_with(monkeypatch, AWS_REGION=region)._SUGGEST_MODEL_ID == expected


def test_the_suggest_fallback_reads_the_session_region(monkeypatch):
    mod = _import_with(monkeypatch, AWS_DEFAULT_REGION="eu-west-3")
    assert mod._SUGGEST_MODEL_ID == f"eu.{_SONNET}"


def test_a_configured_suggest_model_is_used_as_given(monkeypatch):
    mod = _import_with(
        monkeypatch, AWS_REGION="eu-west-1", SUGGEST_MODEL_ID=f"us.{_SONNET}"
    )
    assert mod._SUGGEST_MODEL_ID == f"us.{_SONNET}"


_REPO_ROOT = Path(__file__).resolve().parents[4]
_HOST_TEST_STUDIO = _REPO_ROOT / "lib/idp_common_pkg/idp_common/testrun_documents.py"


class _Untouched:
    """Stands in for a dependency a refused request must never reach."""

    def __init__(self):
        self.calls = 0

    def __call__(self, *args, **kwargs):
        self.calls += 1
        raise AssertionError("a refused request reached a handler")


class TestRouteGroups:
    """Each route admits the groups of the screens that call it, and refuses the rest
    before reading the body or touching a table or the model."""

    WRITE_ROUTES = [
        ("POST", "/generate", "_handle_generate"),
        ("POST", "/generate-from-config", "_handle_generate_from_config"),
        ("POST", "/estimate-cost", "_handle_estimate_cost"),
        ("POST", "/suggest-scenario", "_handle_suggest_scenario"),
    ]
    READ_ROUTES = [
        ("GET", "/jobs", "_handle_list_active_jobs"),
        ("GET", "/jobs/j1", "_handle_get_job"),
    ]
    #: The feature-details route, tested on its own below.
    DETAILS_ROUTE = ("GET", "/config")
    GUARDS = {
        "_require_write_group": WRITE_ROUTES,
        "_require_test_studio_group": READ_ROUTES + [DETAILS_ROUTE],
    }

    @staticmethod
    def _dispatch_branches():
        """Each route branch of ``lambda_handler``: its test, and its first statement."""
        tree = ast.parse((_HANDLER_DIR / "handler.py").read_text(encoding="utf-8"))
        handler = next(
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "lambda_handler"
        )
        dispatch = next(node for node in handler.body if isinstance(node, ast.Try))
        branches = [node for node in dispatch.body if isinstance(node, ast.If)]
        assert branches, "lambda_handler no longer dispatches with if-branches"
        assert isinstance(dispatch.body[-1], ast.Return), "no fall-through response"
        return branches

    @staticmethod
    def _matches(test, method, path):
        """Whether a branch's test admits ``method`` and ``path``, for the shapes the
        dispatch uses; any other shape fails, so this reading is updated with it."""
        if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And):
            return all(
                TestRouteGroups._matches(value, method, path) for value in test.values
            )
        if isinstance(test, ast.Compare) and len(test.ops) == 1:
            left, op, right = test.left, test.ops[0], test.comparators[0]
            if (
                isinstance(op, ast.Eq)
                and isinstance(left, ast.Name)
                and left.id == "method"
                and isinstance(right, ast.Constant)
            ):
                return method == right.value
            if (
                isinstance(op, ast.In)
                and isinstance(left, ast.Constant)
                and isinstance(right, ast.Name)
                and right.id == "path"
            ):
                return left.value in path
        if (
            isinstance(test, ast.Call)
            and isinstance(test.func, ast.Attribute)
            and isinstance(test.func.value, ast.Name)
            and test.func.value.id == "path"
            and test.func.attr == "endswith"
            and len(test.args) == 1
            and isinstance(test.args[0], ast.Constant)
        ):
            return path.endswith(test.args[0].value)
        raise AssertionError(
            f"a route test this reading does not know: {ast.unparse(test)}"
        )

    @staticmethod
    def _guard_of(branch):
        first = branch.body[0]
        call = first.value if isinstance(first, ast.Expr) else None
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Name):
            return call.func.id
        return None

    def test_every_route_checks_a_group_before_anything_else(self):
        unguarded = [
            ast.unparse(branch.test)
            for branch in self._dispatch_branches()
            if self._guard_of(branch) not in self.GUARDS
        ]
        assert not unguarded, (
            "these routes in lambda_handler do not start with a group check: "
            f"{unguarded}"
        )

    def test_every_route_is_tested_under_the_guard_it_has(self):
        """Each branch is reached by a route these tests call, and with its guard."""
        untested = []
        for branch in self._dispatch_branches():
            tested = {
                guard
                for guard, routes in self.GUARDS.items()
                for method, path, *_ in routes
                if self._matches(branch.test, method, path)
            }
            if tested != {self._guard_of(branch)}:
                untested.append((ast.unparse(branch.test), tested))
        assert not untested, (
            "routes not tested, or tested under a different group check (add them "
            f"to WRITE_ROUTES or READ_ROUTES): {untested}"
        )

    @staticmethod
    def _call(mod, method, path, groups):
        if method == "POST":
            return _post(mod, path, {}, groups=groups)
        return _get(mod, path, groups=groups)

    @pytest.mark.parametrize("method,path,handler", WRITE_ROUTES + READ_ROUTES)
    @pytest.mark.parametrize("groups", ["[Viewer]", "[Reviewer]", "[]", None])
    def test_a_group_no_screen_offers_this_to_is_refused(
        self, mod, monkeypatch, method, path, handler, groups
    ):
        untouched = _Untouched()
        monkeypatch.setattr(mod, handler, untouched)
        monkeypatch.setattr(mod, "_reap_dead_jobs", untouched)
        resp = TestRouteGroups._call(mod, method, path, groups)
        assert resp["statusCode"] == 403
        assert untouched.calls == 0

    @pytest.mark.parametrize("method,path,handler", WRITE_ROUTES)
    def test_an_annotator_cannot_reach_the_generate_form(
        self, mod, monkeypatch, method, path, handler
    ):
        untouched = _Untouched()
        monkeypatch.setattr(mod, handler, untouched)
        resp = TestRouteGroups._call(mod, method, path, "[Annotator]")
        assert resp["statusCode"] == 403
        assert untouched.calls == 0

    @pytest.mark.parametrize("method,path,handler", WRITE_ROUTES)
    @pytest.mark.parametrize("groups", ["[Admin]", "[Author]"])
    def test_a_writer_reaches_the_generate_form(
        self, mod, monkeypatch, method, path, handler, groups
    ):
        monkeypatch.setattr(mod, handler, lambda *_: mod._resp(200, {"ok": True}))
        assert TestRouteGroups._call(mod, method, path, groups)["statusCode"] == 200

    @pytest.mark.parametrize("method,path,handler", READ_ROUTES)
    @pytest.mark.parametrize("groups", ["[Admin]", "[Author]", "[Annotator]"])
    def test_test_studio_groups_read_generation_jobs(
        self, mod, monkeypatch, method, path, handler, groups
    ):
        monkeypatch.setattr(mod, handler, lambda *_: mod._resp(200, {"ok": True}))
        assert TestRouteGroups._call(mod, method, path, groups)["statusCode"] == 200

    @pytest.mark.parametrize(
        "groups,status", [("[Annotator]", 200), ("[Viewer]", 403), (None, 403)]
    )
    def test_the_feature_details_follow_the_test_studio_groups(
        self, mod, groups, status
    ):
        assert _get(mod, "/config", groups=groups)["statusCode"] == status

    @mock_aws
    def test_a_refused_job_poll_reaps_nothing(self, mod, monkeypatch):
        _make_tracking_table(mod)
        untouched = _Untouched()
        monkeypatch.setattr(mod, "_reap_dead_jobs", untouched)
        assert _get(mod, "/jobs", groups="[Viewer]")["statusCode"] == 403
        assert untouched.calls == 0

    def test_the_test_studio_groups_match_the_hosts(self, mod):
        source = _HOST_TEST_STUDIO.read_text(encoding="utf-8")
        found = re.search(r"^TEST_STUDIO_GROUPS = \(([^)]*)\)", source, re.M)
        assert found, f"{_HOST_TEST_STUDIO} no longer defines TEST_STUDIO_GROUPS"
        host = sorted(re.findall(r'"([^"]+)"', found.group(1)))
        assert sorted(mod._TEST_STUDIO_GROUPS) == host


# The forms the cognito:groups claim can arrive in, malformed ones included. The
# handler must read each exactly as the host's parser does, or it admits a caller
# the host refuses (a hand-written ``strip("[]")`` read ``"[Admin"`` as Admin).
_CLAIM_FORMS = [
    None,
    [],
    ["Admin"],
    ["Admin", "Reviewer"],
    "Admin",
    "Admin,Reviewer",
    "[]",
    "[Admin]",
    "[Admin Reviewer]",
    '["Admin","Reviewer"]',
    "[Admin",
    "Admin]",
    "[Admin][Reviewer]",
    "[[Admin]]",
    42,
]


def _host_group_parser():
    """The host's ``idp_common/cognito_groups.py``, loaded by path from this checkout."""
    import importlib.util

    for parent in Path(__file__).resolve().parents:
        canonical = (
            parent / "lib" / "idp_common_pkg" / "idp_common" / "cognito_groups.py"
        )
        if canonical.is_file():
            spec = importlib.util.spec_from_file_location(
                "_host_cognito_groups", canonical
            )
            assert spec and spec.loader
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise RuntimeError("lib/idp_common_pkg/idp_common/cognito_groups.py not found")


@pytest.mark.parametrize("claim", _CLAIM_FORMS, ids=repr)
def test_caller_groups_reads_every_claim_form_as_the_host_does(mod, claim):
    handler_module = mod
    event = {
        "requestContext": {"authorizer": {"jwt": {"claims": {"cognito:groups": claim}}}}
    }
    assert handler_module._caller_groups(event) == (
        _host_group_parser().groups_from_claim(claim)
    )
