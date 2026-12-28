# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The live RBAC matrix drives profile writes against a profile an Author may write.

Writing `default` or a stack-managed profile is Admin-only, and a write to a
profile that does not exist yet is a create, decided by the caller's scope
(#2366), so the YAML's nonexistent `__nope__` profile measured a profile rule
rather than the group floor (the Author cells once read "DENIED but allowed"). The harness
creates its own profile as Admin, points the profile-write operations at it, and
removes it in teardown.

Two halves are asserted here, both offline:

* the harness: what it creates, what it substitutes, what it skips when it cannot
  create the profile, and what it deletes;
* the arguments themselves, run through the real resolvers on moto as an Author:
  each passes every authorization check and then does nothing lasting. That is
  what makes the live cell measure the group floor, and it is the part a live run
  would otherwise be the first to discover.
"""

import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
RESOLVERS = ROOT / "nested" / "api-resolvers" / "src" / "lambda"
API = "https://abc.execute-api.us-west-2.amazonaws.com/api"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


h = _load("_rbac_harness_author_profile", ROOT / "scripts" / "test_api_rbac.py")

FIELDS = sorted(h.AUTHOR_PROFILE_ARGS)
# The expectations file's own entries: the arguments the live matrix sends.
EXPECTED = h.load_expectations()[0]


def _sent(field):
    """What the harness sends for ``field`` once it has its profile."""
    return h.author_profile_args(field, EXPECTED[field]["args"])


class _FakeApi:
    """Records each call; answers per operation."""

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def __call__(self, api_base, field, args, token):
        self.calls.append((field, args, token))
        return self.answers.get(field, (200, json.dumps({"success": True})))


def _ops():
    return {
        f: {"groups": ["Admin", "Author"], "args": dict(EXPECTED[f]["args"])}
        for f in FIELDS
    }


class TestTheHarness:
    def test_it_creates_the_profile_as_admin_and_points_the_operations_at_it(
        self, monkeypatch
    ):
        api = _FakeApi({})
        monkeypatch.setattr(h, "call_body", api)
        ctx = {"api_base": API, "input_bucket": ""}
        ops = _ops()

        skip = h.apply_dynamic_args(ops, ctx, {"Admin": "admin-token"})

        assert not set(FIELDS) & skip
        for field in FIELDS:
            assert ops[field]["args"] == _sent(field)
            assert ops[field]["args"][h.AUTHOR_PROFILE_ARGS[field]] == h.AUTHOR_PROFILE
        # With no leftover, nothing is deleted: the profile is just created.
        names = [(c[0], c[2]) for c in api.calls[:2]]
        assert names == [
            ("getConfigVersions", "admin-token"),
            ("updateConfiguration", "admin-token"),
        ]
        created = api.calls[1][1]
        assert created["versionName"] == h.AUTHOR_PROFILE
        assert json.loads(created["customConfig"]) == {"saveAsVersion": True}

    def test_the_operations_skip_when_the_profile_cannot_be_created(self, monkeypatch):
        api = _FakeApi({"updateConfiguration": (200, json.dumps({"success": False}))})
        monkeypatch.setattr(h, "call_body", api)
        ops = _ops()

        skip = h.apply_dynamic_args(
            ops, {"api_base": API, "input_bucket": ""}, {"Admin": "t"}
        )

        assert set(FIELDS) <= skip
        assert all(ops[f]["args"] == EXPECTED[f]["args"] for f in FIELDS)

    def test_teardown_deletes_the_profile_it_created(self, monkeypatch):
        api = _FakeApi({})
        monkeypatch.setattr(h, "call_body", api)
        ctx = {"api_base": API, "input_bucket": ""}
        h.apply_dynamic_args(_ops(), ctx, {"Admin": "admin-token"})
        api.calls.clear()

        assert h.cleanup_author_profile(ctx) is True
        assert api.calls == [
            ("deleteConfigVersion", {"versionName": h.AUTHOR_PROFILE}, "admin-token")
        ]

    @staticmethod
    def _listing(*names):
        versions = [{"versionName": n} for n in names]
        return (200, json.dumps({"success": True, "versions": versions}))

    def test_a_leftover_is_removed_before_the_profile_is_created(self, monkeypatch):
        api = _FakeApi(
            {"getConfigVersions": self._listing("default", h.AUTHOR_PROFILE)}
        )
        monkeypatch.setattr(h, "call_body", api)

        h.apply_dynamic_args(
            _ops(), {"api_base": API, "input_bucket": ""}, {"Admin": "admin-token"}
        )

        assert [c[0] for c in api.calls[:3]] == [
            "getConfigVersions",
            "deleteConfigVersion",
            "updateConfiguration",
        ]

    def test_a_leftover_that_cannot_be_removed_before_creation_is_reported(
        self, monkeypatch, capsys
    ):
        api = _FakeApi(
            {
                "getConfigVersions": self._listing(h.AUTHOR_PROFILE),
                "deleteConfigVersion": (200, json.dumps({"success": False})),
            }
        )
        monkeypatch.setattr(h, "call_body", api)

        h.apply_dynamic_args(
            _ops(), {"api_base": API, "input_bucket": ""}, {"Admin": "admin-token"}
        )

        assert "could not remove the harness profile" in capsys.readouterr().out

    def test_no_leftover_means_no_delete_and_no_warning(self, monkeypatch, capsys):
        api = _FakeApi({"getConfigVersions": self._listing("default")})
        monkeypatch.setattr(h, "call_body", api)

        h.apply_dynamic_args(
            _ops(), {"api_base": API, "input_bucket": ""}, {"Admin": "admin-token"}
        )

        assert "deleteConfigVersion" not in [c[0] for c in api.calls]
        assert "WARNING" not in capsys.readouterr().out

    def test_an_unreadable_profile_list_is_reported(self, monkeypatch, capsys):
        api = _FakeApi({"getConfigVersions": (500, "boom")})
        monkeypatch.setattr(h, "call_body", api)

        h.apply_dynamic_args(
            _ops(), {"api_base": API, "input_bucket": ""}, {"Admin": "admin-token"}
        )

        assert "could not list profiles" in capsys.readouterr().out

    def test_a_teardown_that_cannot_delete_the_profile_says_so(
        self, monkeypatch, capsys
    ):
        api = _FakeApi({})
        monkeypatch.setattr(h, "call_body", api)
        ctx = {"api_base": API, "input_bucket": ""}
        h.apply_dynamic_args(_ops(), ctx, {"Admin": "admin-token"})
        api.answers["deleteConfigVersion"] = (401, "expired")
        capsys.readouterr()

        assert h.cleanup_author_profile(ctx) is False
        assert "could not remove the harness profile" in capsys.readouterr().out

    def test_teardown_without_a_created_profile_calls_nothing(self, monkeypatch):
        api = _FakeApi({})
        monkeypatch.setattr(h, "call_body", api)

        assert h.cleanup_author_profile({"api_base": API}) is False
        assert api.calls == []

    def test_a_profile_argument_that_is_not_the_placeholder_is_refused(self):
        """The expectations file and the substitution cannot drift apart."""
        with pytest.raises(ValueError, match="__resolved-at-runtime__"):
            h.author_profile_args("syncBdaIdp", {"direction": "__nope__"})

    def test_the_profile_name_is_one_the_api_accepts(self, monkeypatch):
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        index = _load(
            "_rbac_author_profile_config_index",
            RESOLVERS / "configuration_resolver" / "index.py",
        )
        assert index.validate_version_name(h.AUTHOR_PROFILE)


TABLE = "rbac-author-profile-config"
BUCKET = "rbac-author-profile-config-bucket"
DISCOVERY_BUCKET = "rbac-author-profile-discovery"


def _event(field, args, group):
    return {
        "info": {"fieldName": field},
        "arguments": args,
        # A Cognito token always carries `sub`; the multi-document zip upload
        # builds its key under it and refuses a caller without one.
        "identity": {
            "claims": {
                "cognito:groups": [group],
                "email": f"{group}@example.com",
                "sub": "11111111-2222-3333-4444-555555555555",
            }
        },
    }


def _refused(result):
    return isinstance(result, dict) and (
        (result.get("error") or {}).get("type") == "Unauthorized"
    )


@pytest.fixture
def stack(monkeypatch):
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(name, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("CONFIGURATION_TABLE_NAME", TABLE)
    monkeypatch.setenv("CONFIGURATION_BUCKET", BUCKET)
    monkeypatch.setenv("DISCOVERY_BUCKET", DISCOVERY_BUCKET)
    monkeypatch.delenv("HITL_TABLE_NAME", raising=False)
    with mock_aws():
        boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName=TABLE,
            KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "Configuration", "AttributeType": "S"}
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=BUCKET)
        s3.create_bucket(Bucket=DISCOVERY_BUCKET)
        from idp_common.config.configuration_manager import ConfigurationManager
        from idp_common.config.models import IDPConfig

        ConfigurationManager().save_configuration(
            "Config", IDPConfig(), version="default"
        )
        config = _load(
            "_rbac_author_profile_cfg",
            RESOLVERS / "configuration_resolver" / "index.py",
        )
        monkeypatch.setattr(
            config, "_get_user_allowed_config_versions", lambda email, sub="": None
        )
        monkeypatch.setattr(config, "_REVIEW_STORE", None)
        # The harness creates its profile exactly this way, as Admin.
        created = config.handler(
            _event(
                "updateConfiguration",
                {
                    "versionName": h.AUTHOR_PROFILE,
                    "customConfig": json.dumps({"saveAsVersion": True}),
                },
                "Admin",
            ),
            None,
        )
        assert created["success"] is True
        yield config


def _stored(version):
    from idp_common.config.configuration_manager import ConfigurationManager

    manager = ConfigurationManager()
    return (
        manager.get_configuration("Config", version),
        manager.list_revisions(version),
    )


class TestTheArgumentsAgainstTheRealResolvers:
    """As an Author: not refused, and nothing lasting happens."""

    def test_update_configuration(self, stack):
        before = _stored(h.AUTHOR_PROFILE)
        args = _sent("updateConfiguration")

        result = stack.handler(_event("updateConfiguration", args, "Author"), None)

        assert not _refused(result)
        assert result["success"] is True
        assert _stored(h.AUTHOR_PROFILE) == before

    def test_restore_config_profile_revision(self, stack):
        before = _stored(h.AUTHOR_PROFILE)
        args = _sent("restoreConfigProfileRevision")

        result = stack.handler(
            _event("restoreConfigProfileRevision", args, "Author"), None
        )

        assert not _refused(result)
        assert result["error"]["type"] == "ValidationError"
        assert _stored(h.AUTHOR_PROFILE) == before

    def test_label_config_profile_revision(self, stack):
        before = _stored(h.AUTHOR_PROFILE)
        args = _sent("labelConfigProfileRevision")

        result = stack.handler(
            _event("labelConfigProfileRevision", args, "Author"), None
        )

        assert not _refused(result)
        assert result["error"]["type"] == "NotFound"
        assert _stored(h.AUTHOR_PROFILE) == before

    def test_upload_multi_doc_discovery_zip(self, stack, monkeypatch):
        sys.path.insert(0, str(RESOLVERS / "discovery_upload_resolver"))
        try:
            discovery = _load(
                "_rbac_author_profile_discovery",
                RESOLVERS / "discovery_upload_resolver" / "index.py",
            )
        finally:
            sys.path.pop(0)
        monkeypatch.setattr(
            discovery, "resolve_allowed_config_versions", lambda *a, **k: None
        )
        before = _stored(h.AUTHOR_PROFILE)
        args = _sent("uploadMultiDocDiscoveryZip")

        result = discovery.handler(
            _event("uploadMultiDocDiscoveryZip", args, "Author"), None
        )

        assert result["presignedUrl"]
        assert _stored(h.AUTHOR_PROFILE) == before

    # syncBlueprints is the current name of syncBdaIdp, routed to the same resolver;
    # the resolver must answer both alike.
    @pytest.mark.parametrize("field", ["syncBdaIdp", "syncBlueprints"])
    def test_sync_bda_idp(self, stack, monkeypatch, field):
        sync = _load(
            "_rbac_author_profile_sync",
            RESOLVERS / "sync_bda_idp_resolver" / "index.py",
        )
        monkeypatch.setattr(
            sync, "_get_user_allowed_config_versions", lambda email, sub="": None
        )
        service = MagicMock()
        monkeypatch.setattr(sync, "BlueprintService", service)
        before = _stored(h.AUTHOR_PROFILE)
        args = _sent(field)

        result = sync.handler(_event(field, args, "Author"), None)

        assert not _refused(result)
        assert result["error"]["type"] == "CONFIGURATION_ERROR"
        service.assert_not_called()
        assert _stored(h.AUTHOR_PROFILE) == before

    def test_removing_a_profile_that_is_not_there_is_refused(self, stack):
        """Why the harness asks for the profile before removing a leftover: a
        refusal for absence would otherwise read as a removal that failed."""
        result = stack.handler(
            _event("deleteConfigVersion", {"versionName": "sectest-absent"}, "Admin"),
            None,
        )

        assert result["success"] is False

    def test_the_profile_list_names_the_harness_profile(self, stack):
        result = stack.handler(_event("getConfigVersions", {}, "Admin"), None)

        assert h.AUTHOR_PROFILE in [v["versionName"] for v in result["versions"]]

    def test_the_teardown_removes_the_profile_through_the_real_resolver(self, stack):
        result = stack.handler(
            _event("deleteConfigVersion", {"versionName": h.AUTHOR_PROFILE}, "Admin"),
            None,
        )

        assert result["success"] is True
        assert _stored(h.AUTHOR_PROFILE)[0] is None

    def test_the_yaml_placeholder_now_measures_the_create_rule(self, stack):
        """`__nope__` does not exist, so an Author's save to it is a create.

        An unscoped Author may create a profile (#2366), so the placeholder is no
        longer refused; with an empty delta the save writes nothing. The
        substitution stays, so the matrix cell measures the group floor on a
        profile that exists rather than the create rule, which the profile-create
        suite measures.
        """
        result = stack.handler(
            _event(
                "updateConfiguration",
                {"versionName": "__nope__", "customConfig": "{}"},
                "Author",
            ),
            None,
        )

        assert result["success"] is True
        assert _stored("__nope__")[0] is None
