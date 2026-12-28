# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The generator applies the host's whole profile-write rule.

A caller who is not an Admin may write a class only into a profile the host's
configuration routes would let them write (``profile_write_refusal``, and for an
existing profile the caller's scope must cover it), and may read a class only from a
profile in their scope. The feature API refuses what it can decide when the request
arrives, and puts the caller's authority on the job as ``writer`` so the processor
decides the same rule for a ``bootstrap-<class>`` profile named only once the schema
is authored. A job with no ``writer`` (queued by an older host or feature API) keeps
the behaviour it had: only 'default' and stack-managed profiles are refused.
"""

from __future__ import annotations

import importlib
import json
import sys

import boto3
import pytest
import test_test_set_reservation as reservation_suite
from test_test_set_reservation import (
    _API_DIR,
    _REGION,
    _queued,
    _record,
    _row,
)

pytestmark = pytest.mark.unit

# The reservation suite's fixtures: a mocked host tracking table, the feature API
# bound to it, and the bootstrap processor.
aws = reservation_suite.aws
api = reservation_suite.api
processor = reservation_suite.processor

_USERS_TABLE = "HostUsers"
_SCOPED_AUTHOR = {
    "cognito:groups": "[Author]",
    "email": "author@example.com",
    "sub": "sub-author",
}
_ADMIN = {"cognito:groups": "[Admin]", "email": "admin@example.com", "sub": "sub-admin"}
_SCHEMA = {"$id": "W2", "type": "object", "properties": {"a": {}}}


class _Profiles:
    """A configuration store holding ``existing`` profiles, deciding writes with the
    host's own rule (``admin_only_write_reason``)."""

    def __init__(self, existing=(), managed=(), classes=None):
        self.existing = set(existing) | set(managed)
        self.managed = set(managed)
        self.classes = classes or {}
        self.saves = []

    def profile_write_check(self, profile, creator_scope):
        import idp_common.config.configuration_manager as cm

        exists = profile == "default" or profile in self.existing
        return cm.ProfileWriteCheck(
            cm.admin_only_write_reason(
                profile,
                exists=exists,
                managed=profile in self.managed,
                creator_scope=creator_scope,
            ),
            exists=exists,
        )

    def list_config_versions(self, raise_errors=False):
        return [
            {"versionName": name, "managed": name in self.managed}
            for name in sorted(self.existing)
        ]

    def get_raw_configuration(self, _kind, version):
        return {"classes": self.classes.get(version, [])}

    def save_raw_configuration(self, kind, config, version=None):
        self.saves.append(version)


def _users_table(scope):
    """The host UsersTable with one row for the scoped Author."""
    ddb = boto3.resource("dynamodb", region_name=_REGION)
    table = ddb.create_table(
        TableName=_USERS_TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "email", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "EmailIndex",
                "KeySchema": [{"AttributeName": "email", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
    )
    table.put_item(
        Item={
            "PK": "USER#u1",
            "SK": "USER#u1",
            "userId": "u1",
            "email": _SCOPED_AUTHOR["email"],
            "cognitoSub": _SCOPED_AUTHOR["sub"],
            "allowedConfigVersions": scope,
        }
    )
    return table


@pytest.fixture
def scoped(aws, monkeypatch):
    """The feature API reading the caller's scope from a real (mocked) UsersTable,
    and deciding profile writes against ``profiles``."""
    import idp_common.config.configuration_manager as cm

    sys.path.insert(0, str(_API_DIR))
    sys.modules.pop("handler", None)
    try:
        mod = importlib.import_module("handler")
    finally:
        sys.path.remove(str(_API_DIR))
    sqs = boto3.client("sqs", region_name=_REGION)
    mod._QUEUE_URL = sqs.create_queue(QueueName="ScopedQueue")["QueueUrl"]
    mod._sqs = sqs
    mod._dynamodb = boto3.resource("dynamodb", region_name=_REGION)
    _users_table(["claims-*", "exact-one"])
    mod._USERS_TABLE = _USERS_TABLE
    mod.TENANT_ISOLATION_MODE_PARAMETER = ""
    mod.TENANT_GRANT_SOURCE_PARAMETER = ""
    mod._host_mode_cache.clear()
    profiles = _Profiles(existing={"claims-a", "exact-one", "other"})
    monkeypatch.setattr(cm, "ConfigurationManager", lambda **_: profiles)
    return mod


@pytest.fixture
def statuses(processor, monkeypatch):
    """Every job status the processor writes, as ``(status, error)``."""
    seen = []
    monkeypatch.setattr(
        processor,
        "_status",
        lambda job_id, status, message=None, error=None, **k: seen.append(
            (status, error)
        ),
    )
    return seen


def _post(api, path, body, claims):
    event = {
        "rawPath": path,
        "requestContext": {
            "http": {"method": "POST"},
            "authorizer": {"jwt": {"claims": claims}},
        },
        "body": json.dumps(body),
    }
    return api.lambda_handler(event, None)


def _schema_body(version):
    return {"schema": _SCHEMA, "configVersion": version, "testSetName": "W2 Synthetic"}


class TestTheFeatureApi:
    @pytest.mark.parametrize(
        "version",
        [
            "other",  # exists, outside the scope
            "brand-new",  # new, and no pattern entry covers it
            "default",
            "exact-two",  # new, named by no entry
        ],
    )
    def test_a_scoped_author_is_refused_a_profile_they_may_not_write(
        self, scoped, aws, version
    ):
        resp = _post(scoped, "/generate", _schema_body(version), _SCOPED_AUTHOR)

        assert resp["statusCode"] == 403, resp["body"]
        assert _queued(scoped) == []
        assert _row(aws, "w2-synthetic") is None, "a refused request claimed a set"

    @pytest.mark.parametrize(
        "version",
        ["claims-a", "exact-one", "claims-new"],
        ids=["existing-by-pattern", "existing-by-exact-entry", "new-by-pattern"],
    )
    def test_a_scoped_author_may_write_a_profile_in_their_scope(self, scoped, version):
        resp = _post(scoped, "/generate", _schema_body(version), _SCOPED_AUTHOR)

        assert resp["statusCode"] == 202, resp["body"]
        [message] = _queued(scoped)
        assert message["targetVersion"] == version
        assert message["writer"] == {
            "admin": False,
            "scope": ["claims-*", "exact-one"],
        }

    def test_an_admin_is_not_looked_up_and_may_write_any_profile(
        self, scoped, monkeypatch
    ):
        def _no_lookup(claims):
            raise AssertionError("an Admin's scope was looked up")

        monkeypatch.setattr(scoped, "_caller_allowed_versions", _no_lookup)
        resp = _post(scoped, "/generate", _schema_body("other"), _ADMIN)

        assert resp["statusCode"] == 202, resp["body"]
        [message] = _queued(scoped)
        assert message["writer"] == {"admin": True, "scope": None}

    def test_a_prompt_only_job_carries_the_writer_for_the_processor(self, scoped):
        resp = _post(
            scoped,
            "/generate",
            {"prompt": "a W2", "testSetName": "W2 Synthetic"},
            _SCOPED_AUTHOR,
        )

        assert resp["statusCode"] == 202, resp["body"]
        [message] = _queued(scoped)
        assert "targetVersion" not in message
        assert message["writer"]["admin"] is False
        assert message["writer"]["scope"] == ["claims-*", "exact-one"]

    @pytest.mark.parametrize(
        "version,status", [("other", 403), ("claims-a", 202), ("exact-one", 202)]
    )
    def test_generate_from_config_reads_only_a_profile_in_scope(
        self, scoped, aws, version, status
    ):
        resp = _post(
            scoped,
            "/generate-from-config",
            {"versionName": version, "className": "W2", "testSetName": "W2 Synthetic"},
            _SCOPED_AUTHOR,
        )

        assert resp["statusCode"] == status, resp["body"]
        if status == 403:
            assert _queued(scoped) == []
            assert _row(aws, "w2-synthetic") is None
        else:
            [message] = _queued(scoped)
            assert message["writer"]["scope"] == ["claims-*", "exact-one"]

    def test_a_scope_that_cannot_be_read_refuses_the_request(self, scoped, aws):
        scoped._USERS_TABLE = "NoSuchTable"
        resp = _post(scoped, "/generate", _schema_body("claims-a"), _SCOPED_AUTHOR)

        assert resp["statusCode"] == 403, resp["body"]
        assert _queued(scoped) == []
        assert _row(aws, "w2-synthetic") is None

    def test_strict_isolation_gives_an_unscoped_author_a_scope_matching_nothing(
        self, scoped, monkeypatch
    ):
        ssm = boto3.client("ssm", region_name=_REGION)
        ssm.put_parameter(
            Name="/Host/tenant-isolation-mode", Value="Strict", Type="String"
        )
        scoped.TENANT_ISOLATION_MODE_PARAMETER = "/Host/tenant-isolation-mode"
        scoped._ssm = ssm
        scoped._host_mode_cache.clear()
        unscoped = {**_SCOPED_AUTHOR, "email": "nobody@example.com", "sub": "sub-x"}

        resp = _post(scoped, "/generate", _schema_body("brand-new"), unscoped)

        assert resp["statusCode"] == 403, resp["body"]
        assert _queued(scoped) == []


class TestTheProcessor:
    @staticmethod
    def _run(processor, monkeypatch, job, profiles):
        import idp_common.config.configuration_manager as cm

        monkeypatch.setattr(cm, "ConfigurationManager", lambda **_: profiles)
        monkeypatch.setattr(
            processor.bootstrap_mod,
            "resolve_schema",
            lambda *a, **k: (_SCHEMA, "authored", None),
        )
        monkeypatch.setattr(processor, "_stage_schema_dir", lambda *a: None)
        monkeypatch.setattr(processor, "SYNTHESIS_RUNTIME_ARN", "")
        return processor.handler(_record(job), None)

    @staticmethod
    def _job(api, **extra):
        resp = _post(
            api,
            "/generate",
            {"prompt": "a W2", "testSetName": "W2 Synthetic"},
            {"cognito:groups": "[Admin]"},
        )
        assert resp["statusCode"] == 202, resp["body"]
        [message] = _queued(api)
        return {**message, **extra}

    @staticmethod
    def _failed(statuses):
        return [error for status, error in statuses if status == "FAILED"]

    def test_a_writer_outside_scope_cannot_create_the_bootstrap_profile(
        self, api, processor, aws, monkeypatch, statuses
    ):
        job = self._job(api, writer={"admin": False, "scope": ["claims-*"]})
        profiles = _Profiles(existing={"claims-a"})

        out = self._run(processor, monkeypatch, job, profiles)

        assert out == {"batchItemFailures": []}, "a refusal is not retried"
        assert profiles.saves == [], "bootstrap-w2 was written"
        [error] = self._failed(statuses)
        assert "bootstrap-w2" in error
        assert _row(aws, "w2-synthetic")["status"] == "FAILED", "claim not released"

    def test_a_writer_cannot_write_an_existing_profile_outside_scope(
        self, api, processor, monkeypatch, statuses
    ):
        job = self._job(
            api,
            preauthoredSchema=_SCHEMA,
            targetVersion="other",
            writer={"admin": False, "scope": ["claims-*"]},
        )
        profiles = _Profiles(existing={"other"})

        self._run(processor, monkeypatch, job, profiles)

        assert profiles.saves == []
        [error] = self._failed(statuses)
        assert "outside your configuration scope" in error

    @pytest.mark.parametrize(
        "writer",
        [{"admin": False, "scope": ["bootstrap-*"]}, {"admin": True, "scope": None}],
        ids=["in-scope", "admin"],
    )
    def test_a_writer_the_rule_admits_writes_the_profile(
        self, api, processor, monkeypatch, statuses, writer
    ):
        job = self._job(api, writer=writer)
        profiles = _Profiles()

        self._run(processor, monkeypatch, job, profiles)

        assert profiles.saves == ["bootstrap-w2"]
        assert self._failed(statuses) == []

    def test_a_job_with_no_writer_keeps_the_previous_behaviour(
        self, api, processor, monkeypatch, statuses
    ):
        job = self._job(api)
        job.pop("writer")
        profiles = _Profiles(existing={"claims-a"})

        self._run(processor, monkeypatch, job, profiles)

        assert profiles.saves == ["bootstrap-w2"]
        assert self._failed(statuses) == []

    def test_a_writer_cannot_read_a_class_from_a_profile_outside_scope(
        self, api, processor, monkeypatch, statuses
    ):
        reads = []
        profiles = _Profiles(existing={"other"}, classes={"other": [_SCHEMA]})
        real_read = profiles.get_raw_configuration
        profiles.get_raw_configuration = lambda kind, version: (
            reads.append(version) or real_read(kind, version)
        )
        job = self._job(
            api,
            fromExistingConfig=True,
            configVersion="other",
            targetVersion="other",
            className="W2",
            writer={"admin": False, "scope": ["claims-*"]},
        )

        self._run(processor, monkeypatch, job, profiles)

        assert reads == [], "the out-of-scope profile was read"
        [error] = self._failed(statuses)
        assert "outside your configuration scope" in error

    @pytest.mark.parametrize(
        "writer", [{"admin": "yes"}, {"admin": False, "scope": "claims-*"}, "Admin"]
    )
    def test_a_malformed_writer_writes_nothing(
        self, api, processor, monkeypatch, statuses, writer
    ):
        job = self._job(api, writer=writer)
        profiles = _Profiles()

        self._run(processor, monkeypatch, job, profiles)

        assert profiles.saves == []
        [error] = self._failed(statuses)
        assert "writer could not be read" in error
