# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Offline tests for the personal test-account pool (scripts/test_pool/).

Lease contention and TTL expiry run against moto's DynamoDB, which evaluates the
conditional expressions the leases depend on; no test here relies on threads,
because moto does not serialise concurrent writes, so a contention test with
threads would measure moto rather than the lease. Every sweep test drives
``sweep.run_sweep`` over a fake session holding, for each resource kind, a
prefixed resource, near-miss names and the pool's own baseline resources.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts" / "test_pool"))
sys.path.insert(0, str(REPO / "scripts" / "sdlc"))

import bootstrap  # noqa: E402
import create_accounts  # noqa: E402
import lease  # noqa: E402
import pool_account_profile  # noqa: E402
import pool_common as pc  # noqa: E402
import providers  # noqa: E402
import sweep  # noqa: E402

ROLE_ARN = "arn:aws:iam::111122223333:role/DevRole"


# -- email derivation -------------------------------------------------------------


def test_email_is_plus_addressed_per_account() -> None:
    assert (
        pc.derive_email("Jane@Example.COM", "jane", 1)
        == "Jane+jane-idp-test-1@example.com"
    )
    assert (
        pc.derive_email("jane@example.com", "jane", 12)
        == "jane+jane-idp-test-12@example.com"
    )
    emails = {pc.derive_email("jane@example.com", "jane", n) for n in range(1, 6)}
    assert len(emails) == 5


@pytest.mark.parametrize(
    "base",
    [
        "jane+x@example.com",
        "jane",
        "jane@",
        "@example.com",
        "a@b@c.com",
        "jane@localhost",
        "ja ne@example.com",
    ],
)
def test_email_derivation_refuses_bad_bases(base: str) -> None:
    with pytest.raises(ValueError):
        pc.derive_email(base, "jane", 1)


def test_email_derivation_refuses_an_overlong_address_and_bad_inputs() -> None:
    with pytest.raises(ValueError, match="at most 64"):
        pc.derive_email("a" * 40 + "@example.com", "jane", 1)
    with pytest.raises(ValueError):
        pc.derive_email("jane@example.com", "Jane", 1)
    with pytest.raises(ValueError):
        pc.derive_email("jane@example.com", "jane", 0)


def test_titles_and_descriptions() -> None:
    assert pc.account_title("jane", 3) == "jane-idp-test-3"
    assert len(pc.account_description("jane", 3)) > 20


# -- leases (moto DynamoDB) -------------------------------------------------------


class Clock:
    def __init__(self, now: float = 1_000_000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "fakeSecretKeyEXAMPLE")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        ddb = boto3.client("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName="leases",
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
            BillingMode="PAY_PER_REQUEST",
        )
        s = lease.LeaseStore(ddb, "leases", clock=Clock())
        for n, acct in ((1, "111111111111"), (2, "222222222222")):
            s.register(
                {"account_id": acct, "number": n, "ci_role_arn": pc.ci_role_arn(acct)}
            )
        yield s


def test_two_leases_cannot_take_one_account(store: lease.LeaseStore) -> None:
    a = store.acquire("alice", "integration", 3600, account_id="111111111111")
    assert a is not None
    assert store.acquire("bob", "local suite", 3600, account_id="111111111111") is None
    b = store.acquire("bob", "local suite", 3600)
    assert b is not None and b.account_id == "222222222222"
    assert store.acquire("carol", "anything", 3600) is None
    assert {x.holder for x in store.leases()} == {"alice", "bob"}


def test_release_needs_the_holders_lease_id(store: lease.LeaseStore) -> None:
    a = store.acquire("alice", "integration", 3600, account_id="111111111111")
    assert a is not None
    assert store.release(a.account_id, "not-the-lease-id") is False
    assert store.acquire("bob", "x", 3600, account_id="111111111111") is None
    assert store.release(a.account_id, a.lease_id) is True
    assert store.acquire("bob", "x", 3600, account_id="111111111111") is not None


def test_an_expired_lease_is_free_before_dynamodb_removes_it(
    store: lease.LeaseStore,
) -> None:
    clock = store.clock
    assert isinstance(clock, Clock)
    a = store.acquire("alice", "integration", 600, account_id="111111111111")
    assert a is not None and a.expires_at == int(clock.now) + 600
    clock.now += 599
    assert store.acquire("bob", "x", 600, account_id="111111111111") is None
    assert store.renew(a.account_id, a.lease_id, 600) is True
    clock.now += 601
    assert store.renew(a.account_id, a.lease_id, 600) is False
    b = store.acquire("bob", "x", 600, account_id="111111111111")
    assert b is not None and b.holder == "bob"
    # The expired holder cannot release, or extend, the account it no longer holds.
    assert store.release(a.account_id, a.lease_id) is False
    assert store.get_lease("111111111111").holder == "bob"  # type: ignore[union-attr]


def test_ttl_attribute_matches_expiry(store: lease.LeaseStore) -> None:
    a = store.acquire("alice", "integration", 3600)
    assert a is not None
    item = store.ddb.get_item(
        TableName="leases", Key={"pk": {"S": f"LEASE#{a.account_id}"}}
    )["Item"]
    assert item["ttl"]["N"] == item["expires_at"]["N"] == str(a.expires_at)


# -- the AWS profile a lease writes ----------------------------------------------


def _lease(n: int = 1) -> lease.Lease:
    return lease.Lease(
        "111111111111",
        n,
        "abcdef0123456789",
        "alice",
        "x",
        0,
        99,
        pc.ci_role_arn("111111111111"),
    )


def test_profile_block_chains_a_role_and_holds_no_keys() -> None:
    block = lease.profile_block(_lease(), "us-east-1", source_profile="default")
    assert "[profile idp-pool-1]" in block
    assert "role_arn = arn:aws:iam::111111111111:role/IDPTestPoolCIDeployRole" in block
    assert "source_profile = default" in block
    assert "aws_access_key_id" not in block and "aws_secret_access_key" not in block
    with pytest.raises(ValueError):
        lease.profile_block(_lease(), "us-east-1")


def test_profile_write_and_remove_round_trip(tmp_path: Path) -> None:
    mine = "[profile default]\nregion = us-east-1\n"
    block = lease.profile_block(
        _lease(2), "us-west-2", credential_source="Ec2InstanceMetadata"
    )
    written = lease.write_profile(mine, block, "idp-pool-2")
    assert written.startswith(mine) and "[profile idp-pool-2]" in written
    rewritten = lease.write_profile(written, block, "idp-pool-2")
    assert rewritten.count("[profile idp-pool-2]") == 1
    assert lease.remove_profile(rewritten, "idp-pool-2") == mine


def test_a_profile_the_user_owns_is_never_overwritten() -> None:
    theirs = "[profile idp-pool-1]\nrole_arn = arn:aws:iam::999999999999:role/X\n"
    with pytest.raises(ValueError, match="not written by this tool"):
        lease.write_profile(
            theirs, lease.profile_block(_lease(), "us-east-1", "default"), "idp-pool-1"
        )
    assert lease.remove_profile(theirs, "idp-pool-1") == theirs


def test_acquire_and_release_write_then_remove_the_profile(
    store: lease.LeaseStore, tmp_path: Path
) -> None:
    cfg = tmp_path / "config"
    got = lease.acquire_profile(
        store, "alice", "x", 3600, source_profile="default", config_path=cfg
    )
    assert got is not None and f"[profile {got.profile}]" in cfg.read_text()
    assert (
        lease.release_profile(store, got, sweep_fn=lambda _l: False, config_path=cfg)
        is False
    )
    assert f"[profile {got.profile}]" in cfg.read_text()
    assert (
        lease.release_profile(store, got, sweep_fn=lambda _l: True, config_path=cfg)
        is True
    )
    assert "idp-pool" not in cfg.read_text()
    assert store.get_lease(got.account_id) is None


def test_a_dirty_sweep_holds_the_account_past_its_ttl(
    store: lease.LeaseStore, tmp_path: Path
) -> None:
    clock = store.clock
    assert isinstance(clock, Clock)
    cfg = tmp_path / "config"
    got = lease.acquire_profile(
        store,
        "alice",
        "x",
        600,
        account_id="111111111111",
        source_profile="default",
        config_path=cfg,
    )
    assert got is not None
    assert lease.release_profile(store, got, lambda _l: False, config_path=cfg) is False
    clock.now += 3600
    assert store.acquire("bob", "y", 600, account_id="111111111111") is None
    item = store.ddb.get_item(
        TableName="leases", Key={"pk": {"S": "LEASE#111111111111"}}
    )["Item"]
    assert "ttl" not in item, "DynamoDB TTL would otherwise free the dirty account"
    assert [x.dirty for x in store.leases()] == [True]
    assert lease.release_profile(
        store, got, lambda _l: False, force=True, config_path=cfg
    )
    assert store.acquire("bob", "y", 600, account_id="111111111111") is not None


def test_a_lapsed_holder_cannot_remove_the_new_holders_profile(
    store: lease.LeaseStore, tmp_path: Path
) -> None:
    clock = store.clock
    assert isinstance(clock, Clock)
    cfg = tmp_path / "config"
    old = lease.acquire_profile(
        store,
        "alice",
        "x",
        600,
        account_id="111111111111",
        source_profile="default",
        config_path=cfg,
    )
    assert old is not None
    clock.now += 601
    new = lease.acquire_profile(
        store,
        "bob",
        "y",
        600,
        account_id="111111111111",
        source_profile="default",
        config_path=cfg,
    )
    assert new is not None and new.profile == old.profile
    assert lease.release_profile(store, old, config_path=cfg) is False
    assert f"[profile {new.profile}]" in cfg.read_text()
    assert store.get_lease("111111111111").holder == "bob"  # type: ignore[union-attr]


def test_a_user_profile_with_spaced_brackets_is_still_recognised() -> None:
    theirs = "[ profile   idp-pool-1 ]\nregion = eu-west-1\n"
    with pytest.raises(ValueError, match="not written by this tool"):
        lease.write_profile(
            theirs, lease.profile_block(_lease(), "us-east-1", "default"), "idp-pool-1"
        )


def test_register_refuses_a_bad_role_arn_or_account_id(store: lease.LeaseStore) -> None:
    with pytest.raises(ValueError):
        store.register(
            {"account_id": "111111111111", "number": 3, "ci_role_arn": "x\n[profile y]"}
        )
    with pytest.raises(ValueError):
        store.register(
            {
                "account_id": "1234",
                "number": 3,
                "ci_role_arn": pc.ci_role_arn("111111111111"),
            }
        )


# -- driver entry point -----------------------------------------------------------


def test_drivers_take_the_pool_profile_over_ambient_credentials() -> None:
    env = {
        "IDP_TEST_ACCOUNT_PROFILE": "idp-pool-3",
        "AWS_ACCESS_KEY_ID": "AKIAIOSFODNN7EXAMPLE",
        "AWS_SESSION_TOKEN": "t",
        "AWS_PROFILE": "default",
    }
    assert (
        pool_account_profile.apply_pool_account_profile(env, log=lambda _m: None)
        == "idp-pool-3"
    )
    assert env["AWS_PROFILE"] == env["AWS_DEFAULT_PROFILE"] == "idp-pool-3"
    assert "AWS_ACCESS_KEY_ID" not in env and "AWS_SESSION_TOKEN" not in env
    untouched = {"AWS_PROFILE": "default", "AWS_ACCESS_KEY_ID": "AKIAIOSFODNN7EXAMPLE"}
    assert (
        pool_account_profile.apply_pool_account_profile(untouched, log=lambda _m: None)
        is None
    )
    assert untouched == {
        "AWS_PROFILE": "default",
        "AWS_ACCESS_KEY_ID": "AKIAIOSFODNN7EXAMPLE",
    }


@pytest.mark.parametrize(
    "path",
    [
        "scripts/sdlc/codebuild_deployment.py",
        "scripts/sdlc/run_stacktest.py",
        "scripts/sdlc/transform_deploy_test.py",
    ],
)
def test_each_driver_main_applies_the_pool_profile(path: str) -> None:
    text = (REPO / path).read_text(encoding="utf-8")
    body = text[text.index("\ndef main(") :]
    assert "apply_pool_account_profile()" in body.split("\ndef ", 2)[1]


# -- account providers --------------------------------------------------------------


class RecordingProvider:
    name = "recording"

    def __init__(self, refuse: bool = False):
        self.refuse = refuse
        self.created: List[str] = []

    def preflight(self) -> None:
        if self.refuse:
            raise providers.ProviderUnavailable(
                "cannot run on this machine; run it elsewhere"
            )

    def find_existing(self, spec: providers.AccountSpec):
        return None

    def create(self, spec: providers.AccountSpec) -> providers.CreatedAccount:
        self.created.append(spec.email)
        return providers.CreatedAccount(
            str(spec.number) * 12, spec.email, baseline_deployed=True
        )

    def admin_session(
        self, account_id: str, region: str
    ):  # pragma: no cover - not reached
        raise AssertionError


def _create_args(tmp_path: Path) -> List[str]:
    return [
        "--email",
        "jane@example.com",
        "--alias",
        "jane",
        "--count",
        "2",
        "--trusted-principal-arn",
        ROLE_ARN,
        "--manifest",
        str(tmp_path / "accounts.json"),
    ]


def test_a_provider_that_cannot_run_here_creates_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    p = RecordingProvider(refuse=True)
    assert create_accounts.main(_create_args(tmp_path), provider=p) == 2
    assert p.created == []
    assert (
        "Refusing to create accounts: cannot run on this machine"
        in capsys.readouterr().err
    )
    assert not (tmp_path / "accounts.json").exists()


def test_create_hands_each_spec_to_the_provider_and_records_it(tmp_path: Path) -> None:
    p = RecordingProvider()
    assert create_accounts.main(_create_args(tmp_path), provider=p) == 0
    assert p.created == [
        "jane+jane-idp-test-1@example.com",
        "jane+jane-idp-test-2@example.com",
    ]
    accounts = pc.load_manifest(tmp_path / "accounts.json")
    assert [a["account_id"] for a in accounts] == ["111111111111", "222222222222"]
    assert accounts[0]["ci_role_arn"] == pc.ci_role_arn("111111111111")


def test_an_assumed_role_session_arn_is_refused_as_the_trusted_principal() -> None:
    with pytest.raises(ValueError, match="assumed-role"):
        pc.validate_role_arn("arn:aws:sts::111122223333:assumed-role/DevRole/session")


def test_a_private_provider_loads_from_outside_the_repo(tmp_path: Path) -> None:
    mod = tmp_path / "my_provider.py"
    mod.write_text(
        "class P:\n    name = 'mine'\n    def __init__(self, o): self.o = o\n"
        "    def preflight(self): pass\n    def find_existing(self, s): return None\n"
        "    def create(self, s): pass\n    def admin_session(self, a, r): pass\n"
        "def get_provider(options): return P(options)\n",
        encoding="utf-8",
    )
    spec, defaults = providers.resolve_spec(None, {providers.ENV_VAR: str(mod)})
    assert spec == str(mod)
    loaded = providers.load_provider(spec, {"k": "v"})
    assert loaded.name == "mine" and loaded.o == {"k": "v"}
    cfg = tmp_path / "config.json"
    cfg.write_text(
        json.dumps(
            {"provider": "existing", "provider_options": {"accounts": "123456789012"}}
        )
    )
    assert providers.resolve_spec(None, {}, cfg) == (
        "existing",
        {"accounts": "123456789012"},
    )
    assert (
        providers.resolve_spec("organizations", {providers.ENV_VAR: str(mod)}, cfg)[0]
        == "organizations"
    )
    bad = tmp_path / "bad.py"
    bad.write_text("x = 1\n", encoding="utf-8")
    with pytest.raises(providers.ProviderUnavailable, match="get_provider"):
        providers.load_provider(str(bad), {})


def test_the_existing_provider_maps_numbers_to_ids() -> None:
    p = providers.ExistingAccountsProvider({"accounts": "111111111111, 222222222222"})
    spec = create_accounts.build_spec(
        create_accounts.parse_args(
            [
                "--email",
                "j@example.com",
                "--alias",
                "jane",
                "--trusted-principal-arn",
                ROLE_ARN,
            ]
        ),
        2,
        Path("/dev/null"),
    )
    assert p.create(spec).account_id == "222222222222"
    with pytest.raises(providers.ProviderUnavailable):
        providers.ExistingAccountsProvider({"accounts": "12345"})


# -- baseline template rendering ---------------------------------------------------


def test_the_baseline_stack_is_sent_exactly_its_declared_parameters() -> None:
    import re

    text = pc.BASELINE_TEMPLATE.read_text(encoding="utf-8")
    block = text.split("\nParameters:\n", 1)[1].split("\n\n", 1)[0]
    declared = set(re.findall(r"^  ([A-Za-z0-9]+):\s*$", block, re.M))
    args = create_accounts.parse_args(
        [
            "--email",
            "j@example.com",
            "--alias",
            "jane",
            "--trusted-principal-arn",
            ROLE_ARN,
        ]
    )
    assert declared and set(create_accounts.baseline_parameters(args)) == declared


def test_the_baseline_renders_every_parameter_and_refuses_a_mismatch() -> None:
    text = pc.BASELINE_TEMPLATE.read_text(encoding="utf-8")
    values = {
        "TrustedPrincipalArn": ROLE_ARN,
        "CIRoleName": "R",
        "BudgetLimitUsd": "300",
        "BudgetEmail": "j@example.com",
    }
    out = pc.render_template(text, values)
    assert f'Default: "{ROLE_ARN}"  # rendered' in out
    assert pc.template_markers(out) == []
    with pytest.raises(ValueError):
        pc.render_template(
            text, {k: v for k, v in values.items() if k != "TrustedPrincipalArn"}
        )
    with pytest.raises(ValueError):
        pc.render_template(text, {**values, "Extra": "x"})


# -- sweep scoping --------------------------------------------------------------------

PREFIX = "idp-1222-101500"
#: Names that must never be selected for PREFIX: another run that shares its
#: leading digits, a name that merely contains it, a plain idp- name, and the
#: pool's own baseline resources.
NEAR_MISSES = [
    "idp-1222-1015001",
    "idp-1222-101500x",
    "xidp-1222-101500",
    "my-idp-1222-101500",
    "idp-1222-1015",
    "idp-shared",
    pc.BASELINE_STACK_NAME,
    pc.SHARED_BOUNDARY_POLICY_NAME,
    pc.DEFAULT_CI_ROLE_NAME,
]


class FakeClient:
    def __init__(self, aws: "FakeAWS", service: str, region: str):
        self.aws, self.service, self.region = aws, service, region

    def can_paginate(self, op: str) -> bool:
        return False

    def get_paginator(self, op: str):
        client = self

        class P:
            def paginate(self, **kw: Any):
                yield getattr(client, op)(**kw)

        return P()

    def __getattr__(self, op: str):
        if op.startswith(("delete_", "schedule_", "detach_", "remove_", "stop_")):

            def record(**kw: Any) -> Dict[str, Any]:
                self.aws.calls.append((self.service, op, kw))
                return {}

            return record
        raise AttributeError(op)

    # -- listings
    def list_roles(self, **_: Any):
        return {
            "Roles": [
                {"RoleName": n, "Arn": f"arn:aws:iam::1:role/{n}"}
                for n in self.aws.names
            ]
        }

    def list_policies(self, **_: Any):
        return {
            "Policies": [
                {"PolicyName": n, "Arn": f"arn:aws:iam::1:policy/{n}"}
                for n in self.aws.names
            ]
        }

    def list_attached_role_policies(self, **_: Any):
        return {"AttachedPolicies": []}

    def list_role_policies(self, **_: Any):
        return {"PolicyNames": []}

    def list_instance_profiles_for_role(self, **_: Any):
        return {"InstanceProfiles": []}

    def list_entities_for_policy(self, **_: Any):
        return {}

    def list_policy_versions(self, **_: Any):
        return {"Versions": [{"VersionId": "v1", "IsDefaultVersion": True}]}

    def list_buckets(self, **_: Any):
        return {"Buckets": [{"Name": n.lower()} for n in self.aws.names]}

    def get_bucket_location(self, **_: Any):
        return {"LocationConstraint": None}

    def list_object_versions(self, **_: Any):
        return {
            "Versions": [{"Key": "k", "VersionId": "1"}],
            "DeleteMarkers": [{"Key": "k", "VersionId": "2"}],
        }

    def delete_objects(self, **kw: Any):
        self.aws.calls.append((self.service, "delete_objects", kw))
        return {}

    def list_stacks(self, **_: Any):
        out = [
            {"StackName": n, "StackId": f"id/{n}", "StackStatus": "CREATE_COMPLETE"}
            for n in self.aws.names
        ]
        out.append(
            {
                "StackName": f"{PREFIX}-PATTERNSTACK-1",
                "StackId": "nested",
                "StackStatus": "CREATE_COMPLETE",
                "ParentId": f"id/{PREFIX}",
            }
        )
        return {"StackSummaries": out}

    def describe_stacks(self, StackName: str, **_: Any):
        if any(
            c[1] == "delete_stack" and c[2]["StackName"] == StackName
            for c in self.aws.calls
        ):
            raise ClientError(
                {
                    "Error": {
                        "Code": "ValidationError",
                        "Message": f"Stack with id {StackName} does not exist",
                    }
                },
                "DescribeStacks",
            )
        return {"Stacks": [{"StackId": StackName, "StackStatus": "CREATE_COMPLETE"}]}

    def list_stack_resources(self, **_: Any):
        return {"StackResourceSummaries": []}

    def describe_log_groups(self, **_: Any):
        groups = []
        for n in self.aws.names:
            groups += [f"/aws/lambda/{n}-Fn", f"/{n}/lambda/Fn", f"{n}-LogGroup-abc"]
        return {"logGroups": [{"logGroupName": g} for g in groups]}

    def list_aliases(self, KeyId: Any = None, **_: Any):
        aliases = [
            {
                "AliasName": f"alias/{n}-customer-encryption-key",
                "TargetKeyId": f"key-{n}",
            }
            for n in self.aws.names
        ]
        # One key that this run's alias and someone else's alias both name.
        aliases += [
            {"AliasName": f"alias/{PREFIX}-borrowed", "TargetKeyId": "shared-key"},
            {"AliasName": "alias/team-shared", "TargetKeyId": "shared-key"},
        ]
        if KeyId is not None:
            aliases = [a for a in aliases if a["TargetKeyId"] == KeyId]
        return {"Aliases": aliases}

    def list_keys(self, **_: Any):
        return {
            "Keys": [{"KeyId": f"key-{n}"} for n in self.aws.names]
            + [{"KeyId": f"retained-{n}"} for n in self.aws.names]
            + [{"KeyId": "shared-key"}]
        }

    def list_tables(self, **_: Any):
        return {"TableNames": [f"{n}-TrackingTable-ABC" for n in self.aws.names]}

    def describe_table(self, TableName: str):
        return {"Table": {"TableName": TableName, "DeletionProtectionEnabled": False}}

    def list_response_headers_policies(self, **_: Any):
        items = [
            {
                "Type": "custom",
                "ResponseHeadersPolicy": {
                    "Id": f"chp/{n}",
                    "ResponseHeadersPolicyConfig": {
                        "Name": f"{n}-security-headers-policy"
                    },
                },
            }
            for n in self.aws.names
        ]
        return {"ResponseHeadersPolicyList": {"Items": items}}

    def get_response_headers_policy(self, Id: str):
        return {"ETag": "E1"}

    def describe_key(self, KeyId: str):
        stack = KeyId.split("-", 1)[1]
        desc = f"Encrypts the data of IDP stack {stack}; kept when the stack is deleted"
        return {
            "KeyMetadata": {
                "KeyManager": "CUSTOMER",
                "KeyState": "Enabled",
                "Description": desc,
            }
        }

    def list_data_automation_projects(self, **_: Any):
        return {
            "projects": [
                {"projectName": n, "projectArn": f"arn:p/{n}"} for n in self.aws.names
            ]
        }

    def list_blueprints(self, **_: Any):
        if self.service == "textract":
            return {
                "Blueprints": [
                    {"BlueprintName": f"{n}-W2", "BlueprintArn": f"arn:tb/{n}"}
                    for n in self.aws.names
                ]
            }
        bps = [
            {"blueprintName": f"{n}-W2-1a2b", "blueprintArn": f"arn:b/{n}"}
            for n in self.aws.names
        ]
        bps.append(
            {
                "blueprintName": f"{PREFIX}-public",
                "blueprintArn": "arn:aws:bedrock:us-east-1:aws:blueprint/x",
            }
        )
        return {"blueprints": bps}

    def list_projects(self, **_: Any):
        return {
            "Projects": [
                {"ProjectName": n, "ProjectArn": f"arn:tp/{n}"} for n in self.aws.names
            ]
        }

    def describe_repositories(self, **_: Any):
        return {
            "repositories": [
                {"repositoryName": n.lower(), "repositoryArn": f"arn:r/{n}"}
                for n in self.aws.names
            ]
        }

    def describe_parameters(self, **_: Any):
        # A real BeginsWith filter would already drop most of these; the sweep must
        # not depend on it, so the fake returns everything.
        return {
            "Parameters": [{"Name": f"/idp/{n}/x"} for n in self.aws.names]
            + [{"Name": f"/other/{PREFIX}/x"}]
        }


class FakeAWS:
    def __init__(self, names: List[str]):
        self.names = names
        self.calls: List[tuple] = []

    def client(self, service: str, region_name: Any = None):
        return FakeClient(self, service, region_name or "us-east-1")


def _touched_names(calls: List[tuple]) -> List[str]:
    out = []
    for _service, _op, kw in calls:
        for key in (
            "StackName",
            "Bucket",
            "RoleName",
            "PolicyArn",
            "logGroupName",
            "KeyId",
            "AliasName",
            "projectArn",
            "blueprintArn",
            "ProjectArn",
            "BlueprintArn",
            "repositoryName",
            "Name",
            "TableName",
            "Id",
        ):
            if key in kw:
                out.append(str(kw[key]))
    return out


def _refers_to_prefix_run(value: str) -> bool:
    """True when ``value`` names a resource of the PREFIX run and of no other."""
    import re

    # Before the prefix: start, a path or ARN separator, whitespace (a KMS key
    # description), or the fake key ids' own `key-`/`retained-` lead.
    lead = r"(^|[/:\s]|^key-|^retained-)"
    return (
        re.search(rf"{lead}{re.escape(PREFIX)}($|[-_./;])", value.lower()) is not None
    )


def test_a_dry_run_selects_every_kind_and_deletes_nothing(tmp_path: Path) -> None:
    aws = FakeAWS([PREFIX, *NEAR_MISSES])
    report = tmp_path / "r.json"
    result = sweep.run_sweep(
        aws,
        PREFIX,
        ["us-east-1"],
        dry_run=True,
        report_path=report,
        log=lambda _m: None,
    )
    assert aws.calls == []
    assert {i.kind for i in result.selected} == set(sweep.KINDS)
    assert all(
        _refers_to_prefix_run(i.ident or i.name) or _refers_to_prefix_run(i.name)
        for i in result.selected
    )
    assert json.loads(report.read_text())["dry_run"] is True


def test_a_sweep_never_selects_an_unprefixed_resource(tmp_path: Path) -> None:
    aws = FakeAWS(list(NEAR_MISSES))
    result = sweep.run_sweep(
        aws, PREFIX, ["us-east-1"], dry_run=False, log=lambda _m: None
    )
    assert result.selected == [] and aws.calls == []


def test_a_sweep_deletes_only_the_runs_resources(tmp_path: Path) -> None:
    aws = FakeAWS([PREFIX, *NEAR_MISSES])
    result = sweep.run_sweep(
        aws,
        PREFIX,
        ["us-east-1"],
        dry_run=False,
        log=lambda _m: None,
        stack_wait_seconds=0,
    )
    assert result.failed == [] and result.clean
    touched = _touched_names(aws.calls)
    assert touched, "nothing was deleted"
    assert [t for t in touched if not _refers_to_prefix_run(t) and t != "k"] == []
    ops = {op for _s, op, _k in aws.calls}
    assert {
        "delete_stack",
        "delete_bucket",
        "delete_role",
        "delete_policy",
        "delete_log_group",
        "schedule_key_deletion",
        "delete_repository",
        "delete_parameter",
        "delete_table",
        "delete_response_headers_policy",
    } <= ops
    nested = [
        c
        for c in aws.calls
        if c[1] == "delete_stack" and "PATTERNSTACK" in c[2]["StackName"]
    ]
    assert nested == [], "a nested stack is deleted by its root, never on its own"


def test_a_kms_key_another_alias_also_names_is_never_scheduled() -> None:
    aws = FakeAWS([PREFIX])
    result = sweep.run_sweep(
        aws,
        PREFIX,
        ["us-east-1"],
        dry_run=False,
        log=lambda _m: None,
        stack_wait_seconds=0,
    )
    # Not selected at all, rather than selected and then refused.
    assert "shared-key" not in {i.ident for i in result.selected}
    shared = [c for c in aws.calls if c[2].get("KeyId") == "shared-key"]
    assert shared == []
    assert not any(c[2].get("AliasName") == "alias/team-shared" for c in aws.calls)
    assert any(c[1] == "schedule_key_deletion" for c in aws.calls)


def test_a_kms_key_that_gained_a_foreign_alias_after_selection_is_refused() -> None:
    aws = FakeAWS([PREFIX])
    item = sweep.Item("kms_key", "us-east-1", f"alias/{PREFIX}-borrowed", "shared-key")
    with pytest.raises(RuntimeError, match="team-shared"):
        sweep._delete_kms_key(aws.client("kms"), item, PREFIX)
    assert aws.calls == []


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "idp",
        "idp-",
        "idp-12",
        "test-acc",
        "IDPTestPool",
        "a b c d e f",
        "../../etc/x",
    ],
)
def test_a_broad_or_reserved_prefix_is_refused(bad: str) -> None:
    with pytest.raises(sweep.PrefixRefused):
        sweep.run_sweep(
            FakeAWS([PREFIX]), bad, ["us-east-1"], dry_run=True, log=lambda _m: None
        )


def test_name_matching_needs_a_separator_after_the_prefix() -> None:
    assert sweep.name_matches(PREFIX, PREFIX)
    assert sweep.name_matches(f"{PREFIX}-InputBucket", PREFIX)
    assert sweep.name_matches(f"{PREFIX}_OCR_StdOutput", PREFIX)
    assert not sweep.name_matches(f"{PREFIX}0", PREFIX)
    assert not sweep.name_matches(f"x{PREFIX}", PREFIX)
    assert sweep.log_group_matches(f"/aws/lambda/{PREFIX}-Fn", PREFIX)
    assert sweep.log_group_matches(f"/{PREFIX}/lambda/Fn", PREFIX)
    assert not sweep.log_group_matches(f"/aws/lambda/x{PREFIX}-Fn", PREFIX)
    assert sweep.ssm_matches(f"/idp/{PREFIX}/config", PREFIX)
    assert not sweep.ssm_matches(f"/idp/{PREFIX}9/config", PREFIX)
    # The second layer under validate_prefix: a baseline name is never matched,
    # even by a prefix it does start with.
    assert not sweep.name_matches(pc.BASELINE_STACK_NAME, "test-account-pool")
    assert not sweep.name_matches(pc.SHARED_BOUNDARY_POLICY_NAME, "idp-cicd-shared")


def test_the_kms_description_pattern_matches_the_harness_copy() -> None:
    import re

    text = (REPO / "scripts/sdlc/codebuild_deployment.py").read_text(encoding="utf-8")
    harness = re.search(
        r"STACK_KMS_KEY_DESCRIPTION_RE = re\.compile\(\s*r\"([^\"]+)\"", text
    )
    assert harness is not None
    assert sweep.KMS_DESCRIPTION_RE.pattern == harness.group(1)


def test_a_release_that_lost_its_lease_says_so_rather_than_dirty(
    store: lease.LeaseStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    clock = store.clock
    assert isinstance(clock, Clock)
    cfg = tmp_path / "config"
    monkeypatch.setenv("AWS_CONFIG_FILE", str(cfg))
    old = lease.acquire_profile(
        store,
        "alice",
        "x",
        600,
        account_id="111111111111",
        source_profile="default",
        config_path=cfg,
    )
    assert old is not None
    clock.now += 601
    assert store.acquire("bob", "y", 600, account_id="111111111111") is not None
    monkeypatch.setattr(lease, "_store", lambda _args: store)
    rc = lease.main(
        [
            "release",
            "--account-id",
            "111111111111",
            "--lease-id",
            old.lease_id,
            "--no-sweep",
        ]
    )
    err = capsys.readouterr().err
    assert rc == 1
    assert "no longer yours" in err or "does not hold the account" in err
    assert "marked dirty" not in err


# -- bootstrap ------------------------------------------------------------------------


class BootstrapClient:
    def __init__(self, aws: "BootstrapAWS", service: str, region: str):
        self.aws, self.service, self.region = aws, service, region

    def get_paginator(self, op: str):
        client = self

        class P:
            def paginate(self, **kw: Any):
                yield getattr(client, op)(**kw)

        return P()

    # sts
    def get_caller_identity(self):
        return {"Account": "111111111111"}

    # service quotas
    def list_service_quotas(self, ServiceCode: str):
        return {
            "Quotas": [q for q in self.aws.quotas if q["ServiceCode"] == ServiceCode]
        }

    def list_aws_default_service_quotas(self, ServiceCode: str):
        return {"Quotas": []}

    def list_requested_service_quota_change_history_by_quota(self, **kw: Any):
        return {
            "RequestedQuotas": list(self.aws.open_requests.get(kw["QuotaCode"], []))
        }

    def request_service_quota_increase(self, **kw: Any):
        self.aws.calls.append(("request_service_quota_increase", kw))
        self.aws.open_requests.setdefault(kw["QuotaCode"], []).append(
            {"Id": "r1", "Status": "PENDING", "DesiredValue": kw["DesiredValue"]}
        )
        return {}

    # bedrock
    def get_use_case_for_model_access(self):
        return {"formData": b"{}"}

    def get_foundation_model_availability(self, modelId: str):
        status = "NOT_AVAILABLE" if modelId in self.aws.unagreed else "AVAILABLE"
        return {
            "regionAvailability": "AVAILABLE",
            "agreementAvailability": {"status": status},
            "authorizationStatus": "AUTHORIZED",
            "entitlementAvailability": "AVAILABLE",
        }

    def list_foundation_model_agreement_offers(self, modelId: str, offerType: str):
        if modelId in self.aws.refused:
            raise ClientError(
                {"Error": {"Code": "AccessDeniedException", "Message": "denied"}},
                "ListFoundationModelAgreementOffers",
            )
        return {"offers": [{"offerToken": "tok"}]}

    def create_foundation_model_agreement(self, **kw: Any):
        self.aws.calls.append(("create_foundation_model_agreement", kw))
        return {}

    # probes, s3control
    def list_blueprints(self, **_: Any):
        return {}

    def list_projects(self, **_: Any):
        return {}

    def get_public_access_block(self, **_: Any):
        keys = (
            "BlockPublicAcls",
            "IgnorePublicAcls",
            "BlockPublicPolicy",
            "RestrictPublicBuckets",
        )
        return {"PublicAccessBlockConfiguration": {k: True for k in keys}}


class BootstrapAWS:
    def __init__(self) -> None:
        self.calls: List[tuple] = []
        self.open_requests: Dict[str, List[Dict[str, Any]]] = {}
        self.unagreed = {"anthropic.claude-sonnet-5", "amazon.nova-pro-v1:0"}
        self.refused = {"amazon.nova-pro-v1:0"}
        # IAM roles below what is wanted; CloudFront already there.
        self.quotas = [
            {
                "ServiceCode": "iam",
                "QuotaName": "Roles per account",
                "QuotaCode": "L-ROLES",
                "Value": 1000.0,
                "Adjustable": True,
            },
            {
                "ServiceCode": "cloudfront",
                "QuotaName": "Response headers policies per AWS account",
                "QuotaCode": "L-CF0D4FC5",
                "Value": 100.0,
                "Adjustable": True,
            },
        ]

    def client(self, service: str, region_name: Any = None):
        return BootstrapClient(self, service, region_name or "us-east-1")


MODELS = ["anthropic.claude-sonnet-5", "amazon.nova-pro-v1:0", "amazon.nova-lite-v1:0"]


def _by_item(steps: List[Any]) -> Dict[str, str]:
    return {f"{s.item}@{s.region}": s.status for s in steps}


def test_one_refused_bedrock_call_does_not_discard_the_report() -> None:
    aws = BootstrapAWS()
    account, steps = bootstrap.run(aws, ["us-east-1"], MODELS)
    status = _by_item(steps)
    assert account == "111111111111"
    assert status["model amazon.nova-pro-v1:0@us-east-1"] == "manual"
    assert status["model anthropic.claude-sonnet-5@us-east-1"] == "requested"
    assert status["model amazon.nova-lite-v1:0@us-east-1"] == "ok"
    # Every later step still ran.
    assert "s3 block public access@global" in status
    assert steps[-1].item == "cognito email"


def test_bootstrap_is_idempotent_and_reports_what_is_pending() -> None:
    aws = BootstrapAWS()
    _, first = bootstrap.run(aws, ["us-east-1"], MODELS)
    quota_requests = [c for c in aws.calls if c[0] == "request_service_quota_increase"]
    assert [c[1]["QuotaCode"] for c in quota_requests] == ["L-ROLES"]
    assert quota_requests[0][1]["DesiredValue"] == 4000
    assert _by_item(first)["quota iam: Roles per account@us-east-1"] == "requested"
    assert (
        _by_item(first)[
            "quota cloudfront: Response headers policies per AWS account@us-east-1"
        ]
        == "ok"
    )
    _, second = bootstrap.run(aws, ["us-east-1"], MODELS)
    again = [c for c in aws.calls if c[0] == "request_service_quota_increase"]
    assert len(again) == 1, "a re-run must not file the same quota request twice"
    assert _by_item(second)["quota iam: Roles per account@us-east-1"] == "pending"


def test_the_model_list_is_the_shipped_defaults_as_base_ids() -> None:
    models = bootstrap.models_from_defaults()
    assert "anthropic.claude-sonnet-5" in models
    assert all(not m.startswith(("us.", "eu.", "global.")) for m in models)
    assert all(not m.endswith(":1m") for m in models)
    assert bootstrap.base_model_id("us.anthropic.claude-sonnet-5:1m") == (
        "anthropic.claude-sonnet-5"
    )
    assert set(models) <= set(bootstrap.models_from_pricing()) | set(models)


def test_a_probe_whose_client_cannot_be_built_is_one_manual_step() -> None:
    class NoTextract(BootstrapAWS):
        def client(self, service: str, region_name: Any = None):
            if service == "textract":
                raise RuntimeError("Unknown service: 'textract'")
            return super().client(service, region_name)

    _, steps = bootstrap.run(NoTextract(), ["us-east-1"], MODELS)
    status = _by_item(steps)
    assert status["textract insights@us-east-1"] == "manual"
    assert status["bda@us-east-1"] == "ok"
    assert steps[-1].item == "cognito email"


# -- baseline stack status --------------------------------------------------------


class FakeCfn:
    def __init__(self, status: Any):
        self.status = status
        self.created: List[Dict[str, Any]] = []

    def describe_stacks(self, StackName: str):
        if self.status is None:
            raise ClientError(
                {
                    "Error": {
                        "Code": "ValidationError",
                        "Message": f"Stack with id {StackName} does not exist",
                    }
                },
                "DescribeStacks",
            )
        return {"Stacks": [{"StackStatus": self.status}]}

    def create_stack(self, **kw: Any):
        self.created.append(kw)

    def get_waiter(self, name: str):
        class W:
            def wait(self, **_: Any) -> None:
                return None

        return W()


class FakeCfnSession:
    def __init__(self, cfn: FakeCfn):
        self.cfn = cfn

    def client(self, service: str, region_name: Any = None):
        assert service == "cloudformation"
        return self.cfn


def _spec() -> Any:
    args = create_accounts.parse_args(
        [
            "--email",
            "j@example.com",
            "--alias",
            "jane",
            "--trusted-principal-arn",
            ROLE_ARN,
        ]
    )
    return create_accounts.build_spec(args, 1, Path("/dev/null"))


@pytest.mark.parametrize("status", [None, "DELETE_COMPLETE"])
def test_a_missing_baseline_is_created(status: Any) -> None:
    cfn = FakeCfn(status)
    assert create_accounts.deploy_baseline(
        FakeCfnSession(cfn), _spec(), log=lambda _m: None
    ) == ("CREATE_COMPLETE")
    assert len(cfn.created) == 1
    assert cfn.created[0]["EnableTerminationProtection"] is True


@pytest.mark.parametrize("status", sorted(create_accounts.BASELINE_USABLE))
def test_a_working_baseline_is_left_alone(status: str) -> None:
    cfn = FakeCfn(status)
    assert (
        create_accounts.deploy_baseline(
            FakeCfnSession(cfn), _spec(), log=lambda _m: None
        )
        == status
    )
    assert cfn.created == []


@pytest.mark.parametrize(
    "status",
    [
        "ROLLBACK_COMPLETE",
        "CREATE_FAILED",
        "UPDATE_ROLLBACK_FAILED",
        "CREATE_IN_PROGRESS",
        "DELETE_FAILED",
    ],
)
def test_a_failed_or_unfinished_baseline_is_refused_not_reported_done(
    status: str,
) -> None:
    cfn = FakeCfn(status)
    with pytest.raises(RuntimeError, match=status):
        create_accounts.deploy_baseline(
            FakeCfnSession(cfn), _spec(), log=lambda _m: None
        )
    assert cfn.created == []


# -- the AWS config file ---------------------------------------------------------------


def test_an_unterminated_block_changes_nothing(tmp_path: Path) -> None:
    cfg = tmp_path / "config"
    text = (
        "[profile default]\nregion = us-east-1\n"
        "# BEGIN idp-test-pool idp-pool-1 lease=x expires=1\n[profile idp-pool-1]\n"
        "role_arn = arn:aws:iam::111111111111:role/R\n"
        "[profile mine]\nregion = eu-west-1\n"
    )
    cfg.write_text(text)
    with pytest.raises(ValueError, match="no '# END idp-test-pool idp-pool-1' line"):
        lease._update_config(cfg, lambda t: lease.remove_profile(t, "idp-pool-1"))
    assert cfg.read_text() == text


def test_the_config_file_keeps_its_mode(tmp_path: Path) -> None:
    import os
    import stat

    cfg = tmp_path / "config"
    cfg.write_text("[profile default]\n")
    os.chmod(cfg, 0o640)
    block = lease.profile_block(_lease(), "us-east-1", "default")
    lease._update_config(cfg, lambda t: lease.write_profile(t, block, "idp-pool-1"))
    assert stat.S_IMODE(cfg.stat().st_mode) == 0o640
    fresh = tmp_path / "new" / "config"
    lease._update_config(fresh, lambda t: lease.write_profile(t, block, "idp-pool-1"))
    assert stat.S_IMODE(fresh.stat().st_mode) == 0o600
