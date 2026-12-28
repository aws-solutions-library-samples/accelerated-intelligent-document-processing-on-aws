"""Offline tests for the Terraform migration test driver and its SRP sign-in.

`terraform_migration_test.py` deploys two real deployments, so the only parts that
can be checked without AWS are the ones that decide what a green run means:

  * the SRP client derives the same key a Cognito-side computation does, and its
    timestamp is the format Cognito signs (the day is not zero-padded);
  * the snapshot comparison fails on a lost or changed object or item, and allows
    exactly the one change the migration is meant to make (fix-config's two
    counters on Config# rows), nowhere else;
  * the test's own list of resources that must be kept is checked against the
    command's plan, so a plan that drops one cannot shrink the comparison;
  * the sweep only reaches names this run owns;
  * a failed phase still tears down, new deployment first; ``--stop-after`` and
    ``--keep`` do not; ``--resume`` skips what is done.
"""

import hashlib
import json
import re
import secrets
import string
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone

import cognito_srp as srp
import pytest
import terraform_migration_test as tmt

pytestmark = pytest.mark.unit


# -- SRP ---------------------------------------------------------------------


def _server_key(pool_name, user_id, password, salt_hex, small_a):
    """Cognito's half of SRP-6a, written independently of the client code."""
    identity = hashlib.sha256(f"{pool_name}{user_id}:{password}".encode()).hexdigest()
    x = int(srp.hash_hex(srp.pad_hex(int(salt_hex, 16)) + identity), 16)
    v = pow(srp.G, x, srp.N)
    b = secrets.randbits(1024)
    big_b = (srp.multiplier() * v + pow(srp.G, b, srp.N)) % srp.N
    big_a = srp.large_a(small_a)
    u = srp.scrambler(big_a, big_b)
    s = pow(big_a * pow(v, u, srp.N), b, srp.N)
    key = srp.hkdf_key(bytes.fromhex(srp.pad_hex(s)), bytes.fromhex(srp.pad_hex(u)))
    return key, big_b


def test_client_key_matches_the_server_side_computation():
    small_a = srp.new_small_a()
    salt = secrets.token_hex(16)
    server, big_b = _server_key("ABCdef123", "user-1", "Pw!1aaaa", salt, small_a)
    client = srp.password_authentication_key(
        "ABCdef123", "user-1", "Pw!1aaaa", salt, big_b, small_a
    )
    assert client == server


def test_a_wrong_password_derives_a_different_key():
    small_a = srp.new_small_a()
    salt = secrets.token_hex(16)
    server, big_b = _server_key("ABCdef123", "user-1", "right", salt, small_a)
    assert (
        srp.password_authentication_key(
            "ABCdef123", "user-1", "wrong", salt, big_b, small_a
        )
        != server
    )


@pytest.mark.parametrize(
    "value,expected",
    [(0x14, "14"), (0xEC, "00ec"), (0x1, "01"), (0x8000, "008000"), (0x7F, "7f")],
)
def test_pad_hex_is_the_java_byte_array_encoding(value, expected):
    assert srp.pad_hex(value) == expected


def test_timestamp_does_not_zero_pad_the_day():
    stamp = srp.timestamp(datetime(2026, 11, 4, 9, 5, 3, tzinfo=timezone.utc))
    assert stamp == "Wed Nov 4 09:05:03 UTC 2026"


def test_a_zero_b_is_refused():
    with pytest.raises(ValueError):
        srp.password_authentication_key("p", "u", "pw", "ab", srp.N, 5)


def test_password_claim_signs_with_the_derived_key():
    small_a = srp.new_small_a()
    salt = secrets.token_hex(16)
    server, big_b = _server_key("ABCdef123", "uid", "pw", salt, small_a)
    secret_block = "c2VjcmV0LWJsb2Nr"
    now = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    claim = srp.password_claim(
        "us-west-2_ABCdef123",
        "pw",
        {
            "SRP_B": format(big_b, "x"),
            "SALT": salt,
            "SECRET_BLOCK": secret_block,
            "USER_ID_FOR_SRP": "uid",
        },
        small_a,
        now,
    )
    import base64
    import hmac

    expected = base64.b64encode(
        hmac.new(
            server,
            b"ABCdef123uid"
            + base64.b64decode(secret_block)
            + srp.timestamp(now).encode(),
            hashlib.sha256,
        ).digest()
    ).decode()
    assert claim["PASSWORD_CLAIM_SIGNATURE"] == expected
    assert claim["USERNAME"] == "uid"
    assert claim["TIMESTAMP"] == "Fri Jan 2 03:04:05 UTC 2026"


# -- names and passwords --------------------------------------------------------


def test_names_that_overlap_are_refused():
    assert tmt.validate_names("gitf2", "gitfnew2") == []
    assert any("overlap" in p for p in tmt.validate_names("gitf", "gitf2new"))
    assert any("longer" in p for p in tmt.validate_names("gitf2", "x" * 26))
    assert any("lowercase" in p for p in tmt.validate_names("Gitf2", "gitfnew2"))


def test_password_has_every_character_class():
    for _ in range(50):
        pw = tmt.make_password()
        assert len(pw) == 24
        assert any(c in string.ascii_uppercase for c in pw)
        assert any(c in string.ascii_lowercase for c in pw)
        assert any(c in string.digits for c in pw)
        assert any(not c.isalnum() for c in pw)


def test_upstream_tfvars_names_the_prefix_region_and_data_features():
    text = tmt.upstream_tfvars("gitf2", "run1", "us-west-2")
    assert 'prefix      = "gitf2"' in text
    assert 'region      = "us-west-2"' in text
    for feature in (
        "create_knowledge_base",
        "enable_test_studio",
        "create_bda_project",
    ):
        assert (
            f"{feature}" in text and "true" in text.split(feature, 1)[1].split("\n")[0]
        )


# -- states and plans -----------------------------------------------------------


def _state():
    def res(tf_type, name, attrs, module="", key=None):
        inst = {"attributes": attrs}
        if key is not None:
            inst["index_key"] = key
        return {
            "mode": "managed",
            "type": tf_type,
            "name": name,
            "module": module,
            "instances": [inst],
        }

    m = "module.genai_idp_accelerator"
    return {
        "resources": [
            res("aws_s3_bucket", "input_bucket", {"bucket": "gitf2-input-x"}),
            res("aws_s3_bucket", "output_bucket", {"bucket": "gitf2-output-x"}),
            res("aws_s3_bucket", "working_bucket", {"bucket": "gitf2-working-x"}),
            res(
                "aws_s3_bucket",
                "evaluation_baseline_bucket",
                {"bucket": "gitf2-base-x"},
            ),
            res("aws_s3_bucket", "test_sets", {"bucket": "gitf2-ts"}, module=m, key=0),
            res(
                "aws_dynamodb_table",
                "tracking_table",
                {"name": "idp-tracking-x"},
                module=m,
            ),
            res(
                "aws_dynamodb_table",
                "configuration_table",
                {"name": "idp-config-x"},
                module=m,
            ),
            res("aws_dynamodb_table", "users", {"name": "gitf2-users"}, module=m),
            res(
                "aws_dynamodb_table",
                "concurrency_table",
                {"name": "idp-conc-x"},
                module=m,
            ),
            res("aws_kms_key", "encryption_key", {"key_id": "k-1"}),
            res("aws_cognito_user_pool", "user_pool", {"id": "us-west-2_P"}, module=m),
            res("aws_cloudwatch_log_group", "lg", {"name": "/aws/lambda/gitf2-a"}),
            res("aws_iam_role", "r", {"name": "gitf2-role"}),
            {"mode": "data", "type": "aws_region", "name": "x", "instances": [{}]},
        ]
    }


def _plan(state, override=None):
    resources = []
    for inst in tmt.state_instances(state):
        verdict = "adopt"
        if inst["name"] == "configuration_table":
            verdict = "adopt-after-fix"
        if inst["name"] in ("concurrency_table", "lg", "r"):
            verdict = "recreate"
        verdict = (override or {}).get(inst["name"], verdict)
        a = inst["attributes"]
        resources.append(
            {
                "old_address": inst["address"],
                "old_type": inst["type"],
                "kind": "configuration_table"
                if inst["name"] == "configuration_table"
                else inst["name"],
                "verdict": verdict,
                "physical_id": a.get("bucket") or a.get("name") or a.get("id"),
            }
        )
    return {"resources": resources, "configurationTable": "idp-config-x"}


def test_state_instances_flatten_with_module_and_index():
    addresses = [i["address"] for i in tmt.state_instances(_state())]
    assert "module.genai_idp_accelerator.aws_s3_bucket.test_sets[0]" in addresses
    assert "aws_s3_bucket.input_bucket" in addresses
    assert not any("aws_region" in a for a in addresses)


def test_physical_names_are_read_per_kind():
    names = tmt.physical_names(_state())
    assert "gitf2-input-x" in names["buckets"]
    assert "idp-tracking-x" in names["tables"]
    assert names["user_pools"] == ["us-west-2_P"]
    assert names["kms_keys"] == ["k-1"]
    assert names["log_groups"] == ["/aws/lambda/gitf2-a"]
    assert names["roles"] == ["gitf2-role"]


def test_a_plan_keeping_everything_required_passes():
    state = _state()
    assert tmt.required_kept_missing(state, _plan(state)) == []


def test_a_plan_recreating_a_required_resource_is_reported():
    state = _state()
    problems = tmt.required_kept_missing(state, _plan(state, {"users": "recreate"}))
    assert problems == [
        "module.genai_idp_accelerator.aws_dynamodb_table.users is not adopted "
        "(verdict 'recreate')"
    ]


def test_a_required_resource_missing_from_the_old_state_is_reported():
    state = _state()
    state["resources"] = [r for r in state["resources"] if r["name"] != "output_bucket"]
    problems = tmt.required_kept_missing(state, _plan(state))
    assert problems == ["the old state has no aws_s3_bucket.output_bucket"]


def test_kept_resources_lists_adopted_buckets_and_tables_only():
    state = _state()
    kept = tmt.kept_resources(_plan(state))
    assert "idp-conc-x" not in kept["tables"]
    assert "idp-config-x" in kept["tables"]
    assert "gitf2-ts" in kept["buckets"]


# -- snapshot comparison ------------------------------------------------------------


def test_objects_missing_or_changed_are_reported_and_additions_counted():
    before = {"a": {"etag": "1", "size": 1}, "b": {"etag": "2", "size": 2}}
    after = {
        "a": {"etag": "1", "size": 1},
        "b": {"etag": "X", "size": 2},
        "c": {"etag": "3", "size": 3},
    }
    assert tmt.compare_objects(before, after) == {
        "missing": [],
        "changed": ["b"],
        "added": 1,
        "before": 2,
    }
    assert tmt.compare_objects(before, {"a": before["a"]})["missing"] == ["b"]


def _config_row(**extra):
    row = {
        "Configuration": {"S": "Config#default"},
        "_compressed_config": {"B": "abc"},
        "LatestRevision": {"N": "1"},
        "PublishedRevision": {"N": "1"},
    }
    row.update(extra)
    return row


def test_fix_config_counter_removal_is_the_one_allowed_change():
    before = {"k": _config_row()}
    after = {
        "k": {k: v for k, v in _config_row().items() if k not in tmt.CONFIG_COUNTERS}
    }
    cmp = tmt.compare_items("configuration", before, after)
    assert cmp["changed"] == [] and cmp["allowedChanges"] == 1


def test_any_other_config_row_change_is_reported():
    before = {"k": _config_row()}
    after = {
        "k": {
            "Configuration": {"S": "Config#default"},
            "_compressed_config": {"B": "zzz"},
        }
    }
    cmp = tmt.compare_items("configuration", before, after)
    assert cmp["changed"][0]["attributes"] == [
        "LatestRevision",
        "PublishedRevision",
        "_compressed_config",
    ]


def test_counter_removal_outside_the_configuration_table_is_reported():
    before = {"k": _config_row()}
    after = {
        "k": {k: v for k, v in _config_row().items() if k not in tmt.CONFIG_COUNTERS}
    }
    assert tmt.compare_items("tracking_table", before, after)["changed"]


def test_counter_removal_on_a_non_config_row_is_reported():
    row = _config_row(Configuration={"S": "TerraformSeed#default"})
    after = {k: v for k, v in row.items() if k not in tmt.CONFIG_COUNTERS}
    assert tmt.compare_items("configuration", {"k": row}, {"k": after})["changed"]


def test_a_lost_item_is_reported():
    cmp = tmt.compare_items("users_table", {"k": {"PK": {"S": "1"}}}, {})
    assert cmp["missing"] == ["k"]


def test_table_kind_reads_the_plan():
    plan = _plan(_state())
    assert tmt.table_kind("idp-config-x", plan) == "configuration"
    assert tmt.table_kind("idp-tracking-x", plan) == "tracking_table"
    assert tmt.table_kind("nope", plan) == "unknown"


def test_profile_differences_compare_scope_not_formatting():
    before = {
        "email": "a@example.com",
        "persona": "Author",
        "allowedConfigVersions": ["default"],
        "createdAt": "x",
    }
    same = dict(before, createdAt="2026-01-01T00:00:00Z", status="active")
    assert tmt.profile_differences(before, same) == []
    widened = dict(before, allowedConfigVersions=None)
    assert tmt.profile_differences(before, widened) == [
        "allowedConfigVersions: ['default'] -> None"
    ]


# -- what the sweep may touch -------------------------------------------------------


@pytest.mark.parametrize(
    "name,owned",
    [
        ("gitf2-input-abc", True),
        ("/aws/lambda/gitf2-fn", True),
        ("gitfnew2-users", True),
        ("/gitfnew2/lambda/x", True),
        ("gitf20-input", False),
        ("mygitf2", False),
        ("tfidp2-users", False),
        ("IDP1-tracking", False),
        ("idp-tracking-table-x", False),
    ],
)
def test_owned_name_matches_a_delimited_token(name, owned):
    assert tmt.owned_name(name, "gitf2", "gitfnew2") is owned


def test_a_recorded_name_is_owned_whatever_it_is_called():
    assert tmt.owned_name(
        "idp-tracking-table-x", "gitf2", "gitfnew2", ["idp-tracking-table-x"]
    )


def test_merge_names_unions_per_kind():
    assert tmt.merge_names(
        {"buckets": ["a"]}, {"buckets": ["b", "a"], "tables": ["t"]}
    ) == {
        "buckets": ["a", "b"],
        "tables": ["t"],
    }


# -- the driver's control flow -------------------------------------------------------


class _Scripted(tmt.Run):
    """A Run whose phases are stubs: each records itself, one may fail."""

    def __init__(self, settings, fail=None, calls=None):
        super().__init__(settings)
        self.calls = calls if calls is not None else []
        self.fail = fail

    def __getattribute__(self, name):
        if name.startswith("phase_"):
            phase = name[len("phase_") :].replace("_", "-")
            calls, fail = (
                object.__getattribute__(self, "calls"),
                object.__getattribute__(self, "fail"),
            )

            def stub():
                calls.append(phase)
                if phase == fail:
                    raise tmt.PhaseFailed(f"{phase} broke")
                if phase == "preflight":
                    object.__setattr__(self, "preflight_passed", True)
                if phase == "upstream-deploy":
                    self.ctx["created"] = True
                return "ok"

            return stub
        return object.__getattribute__(self, name)

    def _new_state_nonempty(self):
        return False

    def _attempt(self, name, fn=None):
        try:
            self.run_phase(name)
        except Exception:  # noqa: BLE001
            pass


def _settings(tmp_path, **kw):
    base = dict(
        old_name="gitf2",
        new_name="gitfnew2",
        region="us-west-2",
        work_dir=tmp_path,
        terraform_bin="terraform",
        module_url="https://example.com/m.zip",
    )
    base.update(kw)
    return tmt.Settings(**base)


def test_a_clean_run_executes_every_phase_in_order(tmp_path):
    run = _Scripted(_settings(tmp_path))
    assert run.execute() == 0
    assert run.calls == list(tmt.PHASES)
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["status"] == "PASS"
    assert "PASS" in (tmp_path / "summary.txt").read_text()


def test_a_failed_phase_tears_down_new_first_then_old_then_sweeps(tmp_path):
    run = _Scripted(_settings(tmp_path), fail="verify")
    run.ctx["oldDeployStarted"] = True
    run.ctx["newApplyStarted"] = True
    run.ctx["created"] = True
    assert run.execute() == 1
    after = run.calls[run.calls.index("verify") + 1 :]
    assert after == ["new-destroy", "old-destroy-forced", "sweep", "leftover-check"]
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["status"] == "FAIL"
    assert any("verify broke" in f for f in result["findings"])


def test_a_preflight_failure_runs_no_teardown_at_all(tmp_path):
    """A refusing preflight refuses exactly the cases where a sweep is
    catastrophic: overlapping names, a clash with existing resources, the wrong
    account. Measured on the earlier code: ['preflight', 'sweep', 'leftover-check']."""
    run = _Scripted(_settings(tmp_path), fail="preflight")
    assert run.execute() == 1
    assert run.calls == ["preflight"]


def test_a_failure_before_anything_was_created_runs_no_teardown(tmp_path):
    run = _Scripted(_settings(tmp_path), fail="upstream-clone")
    assert run.execute() == 1
    assert run.calls == ["preflight", "upstream-clone"]


def test_a_stored_created_marker_alone_does_not_permit_teardown(tmp_path):
    """A resumed run whose preflight fails (wrong account, say) tears nothing
    down, even though the work directory says it created something."""
    run = _Scripted(_settings(tmp_path), fail="preflight")
    run.ctx["created"] = True
    run.ctx["oldDeployStarted"] = True
    assert run.execute() == 1
    assert run.calls == ["preflight"]


def test_keep_skips_the_teardown(tmp_path):
    run = _Scripted(_settings(tmp_path, keep=True), fail="seed")
    run.ctx["oldDeployStarted"] = True
    assert run.execute() == 1
    assert run.calls[-1] == "seed"


def test_stop_after_stops_without_teardown_and_resume_continues(tmp_path):
    first = _Scripted(_settings(tmp_path, stop_after="seed"))
    assert first.execute() == 0
    assert first.calls[-1] == "seed"
    assert json.loads((tmp_path / "result.json").read_text())["status"] == "STOPPED"
    second = _Scripted(_settings(tmp_path, resume=True))
    assert second.execute() == 0
    # preflight always reruns; nothing else that completed does.
    assert second.calls[0] == "preflight"
    assert second.calls[1] == tmt.PHASES[tmt.PHASES.index("seed") + 1]


def test_a_resumed_run_does_not_inherit_an_earlier_attempts_verdict(tmp_path):
    first = _Scripted(_settings(tmp_path, keep=True), fail="seed")
    assert first.execute() == 1
    second = _Scripted(_settings(tmp_path, resume=True))
    assert second.execute() == 0
    ctx = json.loads((tmp_path / "context.json").read_text())
    assert ctx["findings"] == [] and ctx["previousFindings"]


def test_the_result_never_holds_a_password(tmp_path):
    run = _Scripted(_settings(tmp_path))
    run.save_secrets(
        {"users": [{"username": "a@example.com", "password": "Sekret-Pw-1!"}]}
    )
    run.execute()
    assert "Sekret-Pw-1!" not in (tmp_path / "result.json").read_text()
    assert "Sekret-Pw-1!" not in (tmp_path / "context.json").read_text()
    assert oct((tmp_path / "secrets.json").stat().st_mode & 0o777) == "0o600"


def test_first_party_pythonpath_names_every_lib_root_absolutely():
    roots = tmt.first_party_pythonpath().split(":")
    assert all(r.startswith("/") for r in roots)
    names = {r.rsplit("/", 1)[1] for r in roots}
    assert {"idp_sdk", "idp_cli_pkg", "idp_common_pkg"} <= names


def test_api_helpers_unwrap_the_dispatcher_payload():
    assert tmt._find_value({"getMyProfile": {"email": "a"}}, None) == {"email": "a"}
    assert tmt._json_field(
        {"getConfigVersion": {"Custom": '{"notes": "x"}'}}, "Custom"
    ) == {"notes": "x"}
    assert tmt._success({"updateConfiguration": {"success": True}})
    assert not tmt._success({"updateConfiguration": {"success": False}})


def test_deployment_owned_config_rows_may_change():
    row = {"Configuration": {"S": "Schema"}, "Schema": {"S": "old"}}
    after = {"Configuration": {"S": "Schema"}, "Schema": {"S": "new"}}
    assert tmt.compare_items("configuration", {"k": row}, {"k": after})["changed"] == []


def test_a_restored_profile_row_may_change_and_no_other_profile_may():
    before = {"k": _config_row()}
    after = {"k": _config_row(_compressed_config={"B": "restored"})}
    assert (
        tmt.compare_items("configuration", before, after, ["default"])["changed"] == []
    )
    assert tmt.compare_items("configuration", before, after, ["bda"])["changed"]


def test_the_snapshot_waits_for_the_old_deployment_to_be_quiet(tmp_path, monkeypatch):
    run = tmt.Run(_settings(tmp_path))
    run.ctx["snapshotTargets"] = {"buckets": [], "tables": []}

    def snap(n):
        return {
            "buckets": {"b": {"k": {"etag": str(n), "size": 1}}},
            "tables": {},
            "users": {},
        }

    taken = iter([snap(1), snap(2), snap(2), snap(3)])
    monkeypatch.setattr(run, "snapshot", lambda label: next(taken))
    monkeypatch.setattr(tmt.time, "sleep", lambda s: None)
    assert "1 objects" in run.phase_snapshot_before()
    assert next(taken) == snap(3)  # stopped at the first two that agreed


def test_a_snapshot_that_never_settles_fails(tmp_path, monkeypatch):
    run = tmt.Run(_settings(tmp_path))
    run.ctx["snapshotTargets"] = {"buckets": [], "tables": []}
    counter = iter(range(100))
    monkeypatch.setattr(run, "snapshot", lambda label: {"n": next(counter)})
    monkeypatch.setattr(tmt.time, "sleep", lambda s: None)
    with pytest.raises(tmt.PhaseFailed, match="kept changing"):
        run.phase_snapshot_before()


def test_binary_attributes_compare_equal_after_a_round_trip_through_the_file():
    item = {"_compressed_config": {"B": b"\x1f\x8b binary"}}
    once = json.loads(json.dumps(item, default=tmt._json_default))
    assert json.loads(json.dumps(once)) == once
    assert once["_compressed_config"]["B"] != str(b"\x1f\x8b binary")


def test_a_resume_never_continues_past_a_failed_verify(tmp_path):
    ctx = {"phases": [{"phase": "verify", "status": "FAIL"}], "completed": ["verify"]}
    refusal = tmt.resume_refusal("migrate-detach", ctx)
    assert refusal is not None and "verify has not passed" in refusal
    # Tearing down is still allowed, and so is anything before the gate.
    assert tmt.resume_refusal("new-destroy", ctx) is None
    assert tmt.resume_refusal("migrate-apply", ctx) is None
    ctx["phases"][0]["status"] = "PASS"
    assert tmt.resume_refusal("migrate-detach", ctx) is None


def test_the_test_finds_a_kept_resource_in_a_destroy_plan_by_kind():
    targets = {"buckets": ["gitf2-x-api-test-sets"], "tables": ["idp-tracking-x"]}
    old = {"user_pool_id": "us-west-2_P"}

    def delete(tf_type, **before):
        return {
            "address": f"{tf_type}.x",
            "type": tf_type,
            "change": {"actions": ["delete"], "before": before},
        }

    plan = {
        "resource_changes": [
            # upstream's test-sets TABLE shares the kept bucket's name: not kept
            delete("aws_dynamodb_table", name="gitf2-x-api-test-sets"),
            delete("aws_cognito_user_pool_client", user_pool_id="us-west-2_P"),
        ]
    }
    assert tmt.kept_deletions(plan, targets, old) == []
    plan["resource_changes"] += [
        delete("aws_s3_bucket", bucket="gitf2-x-api-test-sets"),
        delete("aws_dynamodb_table", name="idp-tracking-x"),
        delete("aws_cognito_user_pool", id="us-west-2_P"),
    ]
    assert len(tmt.kept_deletions(plan, targets, old)) == 3


def test_the_ttl_disable_waits_out_dynamodbs_change_interval(tmp_path, monkeypatch):
    """Measured live: on a table upstream had created (and enabled TTL on) minutes
    before, the disable was refused as a second change within the interval."""
    from botocore.exceptions import ClientError

    class FakeDdb:
        def __init__(self):
            self.calls = 0

        def update_time_to_live(self, **kwargs):
            self.calls += 1
            if self.calls < 3:
                raise ClientError(
                    {
                        "Error": {
                            "Code": "ValidationException",
                            "Message": "Time to live has been modified multiple times within a fixed interval",
                        }
                    },
                    "UpdateTimeToLive",
                )

    FakeDdb.exceptions = type("exceptions", (), {"ClientError": ClientError})
    monkeypatch.setattr(tmt.time, "sleep", lambda s: None)
    ddb = FakeDdb()
    tmt.Run(_settings(tmp_path))._disable_ttl(ddb, "t", "expiresAfter")
    assert ddb.calls == 3


def test_any_other_ttl_error_is_raised(tmp_path, monkeypatch):
    from botocore.exceptions import ClientError

    class FakeDdb:
        def update_time_to_live(self, **kwargs):
            raise ClientError(
                {"Error": {"Code": "ResourceNotFoundException", "Message": "no"}},
                "UpdateTimeToLive",
            )

    FakeDdb.exceptions = type("exceptions", (), {"ClientError": ClientError})
    monkeypatch.setattr(tmt.time, "sleep", lambda s: None)
    with pytest.raises(ClientError):
        tmt.Run(_settings(tmp_path))._disable_ttl(FakeDdb(), "t", "expiresAfter")


class _Pages:
    def __init__(self, key, items):
        self.key, self.items = key, items

    def paginate(self, **kwargs):
        return [{self.key: self.items}]


def _stack_missing(name):
    from botocore.exceptions import ClientError

    return ClientError(
        {
            "Error": {
                "Code": "ValidationError",
                "Message": f"Stack with id {name} does not exist",
            }
        },
        "DescribeStacks",
    )


class _FakeClients:
    """Just enough of each AWS client for a sweep that finds one owned bucket."""

    def __init__(self):
        self.deleted = []

    def __call__(self, service):
        return self

    # s3
    def list_buckets(self):
        return {"Buckets": [{"Name": "gitf2-input-x"}, {"Name": "someone-else"}]}

    def get_paginator(self, name):
        return {
            "list_tables": _Pages("TableNames", []),
            "describe_log_groups": _Pages("logGroups", []),
            "list_user_pools": _Pages("UserPools", []),
            "list_roles": _Pages("Roles", []),
            "list_object_versions": _Pages("Versions", []),
        }[name]

    def describe_log_groups(self, **kwargs):
        return {"logGroups": []}

    def describe_network_interfaces(self, **kwargs):
        return {"NetworkInterfaces": []}

    def delete_bucket(self, Bucket):
        self.deleted.append(Bucket)

    def describe_stacks(self, StackName):
        raise _stack_missing(StackName)


def test_a_sweep_runs_and_deletes_only_what_the_run_owns(tmp_path, monkeypatch):
    run = tmt.Run(_settings(tmp_path))
    fake = _FakeClients()
    monkeypatch.setattr(run, "boto", fake)
    deleted, errors = tmt.Sweeper(run, {}).sweep()
    assert errors == []
    assert fake.deleted == ["gitf2-input-x"]
    assert deleted == ["bucket gitf2-input-x"]


def _run_row(**extra):
    row = {
        "PK": {"S": "doc#seed/a.pdf"},
        "SK": {"S": "run#1"},
        "RecordType": {"S": "run"},
    }
    row.update(extra)
    return row


def test_the_gsi_backfill_adding_its_attributes_is_allowed():
    """Measured live: the module's backfill added ItemType and ConfidenceAlertCount
    to upstream's run# rows after the adoption."""
    before = {"k": _run_row()}
    after = {
        "k": _run_row(ItemType={"S": "document"}, ConfidenceAlertCount={"N": "23"})
    }
    cmp = tmt.compare_items("tracking_table", before, after)
    assert cmp["changed"] == [] and cmp["allowedChanges"] == 1


def test_a_changed_or_removed_tracking_attribute_is_still_reported():
    before = {"k": _run_row(CompletionTime={"S": "01:45"})}
    changed = {"k": _run_row(CompletionTime={"S": "01:47"}, ItemType={"S": "document"})}
    assert tmt.compare_items("tracking_table", before, changed)["changed"]
    removed = {"k": _run_row()}
    assert tmt.compare_items("tracking_table", before, removed)["changed"]
    # An existing backfill attribute overwritten is a change, not an addition.
    before = {"k": _run_row(ConfidenceAlertCount={"N": "2"})}
    after = {"k": _run_row(ConfidenceAlertCount={"N": "0"})}
    assert tmt.compare_items("tracking_table", before, after)["changed"]


def test_an_unknown_attribute_added_is_reported():
    before = {"k": _run_row()}
    after = {"k": _run_row(Surprise={"S": "x"})}
    assert tmt.compare_items("tracking_table", before, after)["changed"]


def test_a_state_still_listing_resources_counts_as_leftovers_but_data_sources_do_not():
    listed = [
        "aws_lambda_function.x",
        "module.m.aws_iam_role.r",
        "data.aws_region.current",
        "module.m.data.aws_caller_identity.me",
    ]
    assert tmt.managed_addresses(listed) == [
        "aws_lambda_function.x",
        "module.m.aws_iam_role.r",
    ]


def test_the_accepted_changes_are_exactly_the_ones_the_guide_prescribes():
    """The ratchet on GUIDE_ACCEPTED_CHANGES (registered in
    scripts/tests/gate_exemptions.json): a stale entry the guide no longer names
    fails, and so does a change the guide tells every migration to accept that the
    test does not pass, which would leave the test unable to follow the guide."""
    import re
    from pathlib import Path

    guide = (Path(tmt.REPO_ROOT) / "docs" / "terraform-migration.md").read_text()
    prescribed = set(
        re.findall(r"--accept-change\s+`?\n?\s*([\w.\[\]\"-]+:[\w-]+)", guide)
    )
    assert set(tmt.GUIDE_ACCEPTED_CHANGES) == prescribed, (
        f"stale in the driver: {set(tmt.GUIDE_ACCEPTED_CHANGES) - prescribed}; "
        f"prescribed by the guide but not passed: {prescribed - set(tmt.GUIDE_ACCEPTED_CHANGES)}"
    )


# -- review fixes: names, ownership, targets, budget, files -------------------------


def test_a_resume_with_other_names_is_refused_before_anything_runs(tmp_path):
    first = _Scripted(_settings(tmp_path, stop_after="seed"))
    first.execute()
    second = _Scripted(
        _settings(tmp_path, resume=True, old_name="idp1", new_name="tfidp1")
    )
    assert second.execute() == 2
    assert second.calls == []
    ctx = json.loads((tmp_path / "context.json").read_text())
    assert (ctx["oldName"], ctx["newName"]) == ("gitf2", "gitfnew2")


def test_teardown_only_refuses_other_names_overlapping_names_and_another_account(
    tmp_path, monkeypatch
):
    run = _Scripted(_settings(tmp_path, stop_after="seed"))
    run.execute()

    class Sts:
        def __init__(self, account):
            self.account = account

        def get_caller_identity(self):
            return {"Account": self.account}

    for kw, account in (
        (dict(old_name="idp1", new_name="tfidp1"), "123456789012"),
        (dict(), "999999999999"),
    ):
        other = tmt.Run(_settings(tmp_path, resume=True, **kw))
        other.ctx["account"] = "123456789012"
        monkeypatch.setattr(other, "boto", lambda service, a=account: Sts(a))
        monkeypatch.setattr(
            other, "emergency_teardown", lambda: pytest.fail("tore down")
        )
        assert other.teardown_only() == 2


def test_names_overlapping_or_too_long_for_upstreams_iam_names_are_refused():
    assert tmt.validate_names("idp1", "tfidp1")  # overlap
    assert any(
        "longer than 13" in p
        for p in tmt.validate_names("idp-9911-235959", "idp-1111-235959")
    )
    assert tmt.validate_names("idpo11112359", "idp-1111-235959") == []


@pytest.mark.parametrize(
    "name",
    [
        "idp1-tracking",
        "tfidp1-users",
        "IDP1-x",
        "IDP1",
        "/aws/lambda/idp1-fn",
        "abc-gitf2-x",
        "gitf20-x",
        "mygitf2",
    ],
)
def test_another_deployments_resources_are_never_selected(name):
    assert tmt.owned_name(name, "gitf2", "gitfnew2") is False


@pytest.mark.parametrize(
    "name",
    [
        "gitf2-input-x",
        "/aws/lambda/gitf2-fn",
        "gitfnew2-users",
        "/gitfnew2/lambda/x",
        "gitfnew2",
    ],
)
def test_the_runs_own_prefixes_are_selected(name):
    assert tmt.owned_name(name, "gitf2", "gitfnew2") is True


def test_the_ci_pre_stack_and_its_role_are_never_swept(tmp_path):
    run = tmt.Run(
        _settings(tmp_path, new_name="idp-1111-235959", old_name="idpo11112359")
    )
    sweeper = tmt.Sweeper(run, {})
    assert not sweeper.owned("idp-1111-235959-iam-TFDeployRole", "roles")
    assert sweeper.owned("idp-1111-235959-SomeFunctionRole", "roles")


def test_preflight_inventories_exactly_what_the_sweep_would_delete(
    tmp_path, monkeypatch
):
    run = tmt.Run(_settings(tmp_path))
    seen = []
    monkeypatch.setattr(
        tmt.Sweeper, "inventory", lambda self: seen.append(self) or ["role gitf2-x"]
    )
    assert run.existing_matches() == ["role gitf2-x"]
    assert seen and seen[0].recorded == {}


def test_the_snapshot_covers_everything_the_plan_keeps(tmp_path, monkeypatch):
    run = tmt.Run(_settings(tmp_path))
    monkeypatch.setattr(
        run, "required_targets", lambda: {"buckets": ["b1"], "tables": ["t1"]}
    )
    plan_dir = run.new_dir / "genai-idp-terraform-migration"
    plan_dir.mkdir(parents=True)
    state = _state()
    (plan_dir / "migration-plan.json").write_text(json.dumps(_plan(state)))
    targets = run.snapshot_targets()
    assert "b1" in targets["buckets"] and "t1" in targets["tables"]
    # the agent-jobs-like extras the plan adopts are snapshotted too
    assert "gitf2-users" in targets["tables"] and "gitf2-ts" in targets["buckets"]


def test_the_deadline_stops_forward_phases_and_tears_down(tmp_path):
    run = _Scripted(_settings(tmp_path, deadline_seconds=0))
    assert run.execute() == 1
    # preflight is the first forward phase; it is refused, so nothing ran at all
    assert run.calls == []


def test_a_failing_terraform_command_reports_its_log_tail(tmp_path):
    log = tmp_path / "x.log"
    log.write_text(
        "".join(f"line {i}\n" for i in range(100))
        + "\x1b[31mError: AccessDenied\x1b[0m\n"
    )
    tail = tmt.log_tail(log)
    assert (
        tail.endswith("Error: AccessDenied")
        and "line 71" in tail
        and "line 70" not in tail
    )


def _fake_cli(run, monkeypatch, returncode, stdout, stderr=""):
    """Stand in for Run.sh as idp_cli calls it: stderr goes to the log, stdout is
    returned, which is what the real sh does."""

    def sh(cmd, log, timeout=0, check=True):
        with (run.work / "logs" / log).open("a") as err:
            err.write(stderr)
        return subprocess.CompletedProcess(cmd, returncode, stdout=stdout)

    monkeypatch.setattr(run, "sh", sh)


def test_a_failing_idp_cli_command_reports_what_it_printed(tmp_path, monkeypatch):
    # The weekly no-CloudFormation run's destroy failed with only "exited 1; see
    # logs/delete.log" and the log was never uploaded, so nothing said why. The
    # CLI prints its errors on stdout, which the wrapper used to keep out of the
    # log; the failure now carries the log's tail, stdout included.
    run = tmt.Run(_settings(tmp_path))
    _fake_cli(
        run,
        monkeypatch,
        1,
        stdout="Destroying...\nError: deleting security group: DependencyViolation\n",
        stderr="a warning on stderr\n",
    )
    with pytest.raises(tmt.PhaseFailed) as failed:
        run.idp_cli("delete", "--terraform", "--stack-name", "x", log="delete.log")
    message = str(failed.value)
    assert "exited 1" in message and "see logs/delete.log" in message
    assert message.endswith("Error: deleting security group: DependencyViolation")
    assert "a warning on stderr" in message
    log = (tmp_path / "logs" / "delete.log").read_text()
    assert "DependencyViolation" in log and "a warning on stderr" in log


def test_a_succeeding_idp_cli_command_still_returns_its_parsed_json(
    tmp_path, monkeypatch
):
    run = tmt.Run(_settings(tmp_path))
    _fake_cli(run, monkeypatch, 0, stdout='note\n{"ok": true}')
    code, parsed = run.idp_cli("status", "--json", log="status.log")
    assert (code, parsed) == (0, {"ok": True})
    assert (tmp_path / "logs" / "status.log").read_text() == 'note\n{"ok": true}\n'


def test_private_files_are_owner_only_even_when_they_existed(tmp_path):
    path = tmp_path / "s.json"
    path.write_text("old")
    path.chmod(0o644)
    tmt.write_private(path, "new")
    assert oct(path.stat().st_mode & 0o777) == "0o600" and path.read_text() == "new"


def test_a_retried_run_reports_its_earlier_findings(tmp_path):
    first = _Scripted(_settings(tmp_path, keep=True), fail="seed")
    first.execute()
    second = _Scripted(_settings(tmp_path, resume=True))
    second.execute()
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["previousFindings"] and "seed broke" in result["previousFindings"][0]


def test_restored_profiles_are_parsed_from_the_commands_wording_or_refused():
    changes = [
        "restore revision 1 of default (its content before the migration), replacing "
        "the module preset the first deploy published"
    ]
    assert tmt.restored_profiles(changes) == ["default"]
    with pytest.raises(ValueError):
        tmt.restored_profiles(["put back default"])


def test_config_list_is_matched_by_whole_profile_name():
    listing = "│ default-copy │ active │\n│ bda │ │"
    assert not tmt.profile_listed(listing, "default")
    assert tmt.profile_listed(listing, "bda")
    assert tmt.profile_listed("│ default │", "default")


# -- upstream IAM under the run's path and boundary ------------------------------

PATH_ = "/idp-1111-235959-upstream/"
BOUNDARY = "arn:aws:iam::123456789012:policy/idp-1111-235959-PermissionsBoundary"


def _upstream_tree(root):
    files = {
        "main.tf": 'resource "aws_iam_role" "root_role" {\n  name = "x"\n}\n',
        "modules/api/iam.tf": (
            'resource "aws_iam_role" "resolver" {\n  name = "ConfigurationResolverRole"\n}\n'
            'resource "aws_iam_policy" "s3" {\n  name = "UploadResolverS3Policy"\n}\n'
            'resource "aws_iam_role_policy_attachment" "a" {}\n'
        ),
        "modules/api/tests/fixture.tf": 'resource "aws_iam_role" "fixture" {}\n',
        f"{tmt.UPSTREAM_EXAMPLE}/knowledge-base.tf": 'resource "aws_iam_role" "kb" {}\n',
        "examples/bda-processor/main.tf": 'resource "aws_iam_role" "other" {}\n',
        "sources/template.tf": 'resource "aws_iam_role" "accelerator" {}\n',
        "modules/api/.terraform/x.tf": 'resource "aws_iam_role" "cached" {}\n',
        "modules/api/mine_override.tf": 'resource "aws_iam_role" "resolver" {}\n',
    }
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def test_every_loaded_iam_role_and_policy_gets_the_path_and_roles_the_boundary(
    tmp_path,
):
    _upstream_tree(tmp_path)
    files = tmt.upstream_iam_overrides(tmp_path, PATH_, BOUNDARY)
    by_dir = {p.parent.relative_to(tmp_path).as_posix(): t for p, t in files.items()}
    assert set(by_dir) == {".", "modules/api", tmt.UPSTREAM_EXAMPLE}
    assert all(p.name == tmt.IAM_OVERRIDE_FILE for p in files)
    api = by_dir["modules/api"]
    assert 'resource "aws_iam_role" "resolver" {' in api
    assert 'resource "aws_iam_policy" "s3" {' in api
    assert api.count(f'path = "{PATH_}"') == 2
    # a policy takes a path, never a boundary
    assert api.count("permissions_boundary") == 1
    assert f'permissions_boundary = "{BOUNDARY}"' in api
    assert "aws_iam_role_policy_attachment" not in api


def test_files_the_example_does_not_load_are_not_overridden(tmp_path):
    """Other examples, the accelerator submodule, test fixtures, provider caches
    and existing override files are not part of the deployed configuration; an
    override naming one of their blocks would fail `terraform init`."""
    _upstream_tree(tmp_path)
    text = "".join(tmt.upstream_iam_overrides(tmp_path, PATH_, BOUNDARY).values())
    for absent in ("fixture", "other", "accelerator", "cached"):
        assert f'"{absent}"' not in text
    assert text.count('"resolver"') == 1


@pytest.mark.parametrize("path", ["idp-x/", "/idp-x", "/idp x/", ""])
def test_a_malformed_iam_path_is_refused(tmp_path, path):
    with pytest.raises(ValueError):
        tmt.upstream_iam_overrides(tmp_path, path, BOUNDARY)


def _args(*extra):
    return [
        "--old-name",
        "idpo11112359",
        "--new-name",
        "idp-1111-235959",
        "--work-dir",
        "/tmp/w",
        "--terraform-bin",
        "/bin/sh",
        "--terraform-module-url",
        "https://m.zip",
        *extra,
    ]


@pytest.mark.parametrize(
    "extra",
    [
        ("--upstream-iam-path", PATH_),
        ("--upstream-permissions-boundary-arn", BOUNDARY),
        (
            "--upstream-iam-path",
            "no-slashes",
            "--upstream-permissions-boundary-arn",
            BOUNDARY,
        ),
    ],
    ids=["path-only", "boundary-only", "malformed"],
)
def test_the_path_and_boundary_are_given_together_and_well_formed(extra, capsys):
    with pytest.raises(SystemExit):
        tmt.parse_args(_args(*extra))
    err = capsys.readouterr().err
    assert "go together" in err or "is not an IAM path" in err, err


def test_both_reach_the_settings():
    s = tmt.parse_args(
        _args(
            "--upstream-iam-path",
            PATH_,
            "--upstream-permissions-boundary-arn",
            BOUNDARY,
        )
    )
    assert (s.upstream_iam_path, s.upstream_permissions_boundary_arn) == (
        PATH_,
        BOUNDARY,
    )


def test_a_resume_under_another_iam_path_is_refused():
    """The path is part of every upstream role's identity: resuming under another
    would plan all of them for replacement, so it is refused like a changed name."""
    ctx = {"oldName": "o", "newName": "n", "upstreamIamPath": PATH_}
    assert tmt.stored_name_problems(ctx, "o", "n", PATH_) == []
    assert tmt.stored_name_problems(ctx, "o", "n", "/idp-other-upstream/")
    assert tmt.stored_name_problems(ctx, "o", "n", None)
    # a context written before the path existed carries no claim about it
    assert tmt.stored_name_problems({"oldName": "o"}, "o", "n", PATH_) == []


# -- the state mirror ---------------------------------------------------------------

MIRROR = "s3://ci-bucket/terraform-migration-runs/gitfnew2/"
MIRROR_PREFIX = "terraform-migration-runs/gitfnew2/"


class _FakeS3:
    """Records puts and deletes; serves gets from `objects`."""

    def __init__(self, objects=None, fail_put=False):
        self.objects = dict(objects or {})
        self.fail_put = fail_put
        self.puts = {}
        self.deleted = []

    def put_object(self, Bucket, Key, Body, **kw):  # noqa: N803 - boto3 casing
        if self.fail_put:
            raise RuntimeError("AccessDenied: PutObject")
        assert kw.get("ServerSideEncryption") == "AES256"
        self.puts[Key] = Body

    def get_object(self, Bucket, Key):  # noqa: N803
        if Key not in self.objects:
            raise RuntimeError("NoSuchKey")
        body = self.objects[Key]

        class _B:
            def read(self):
                return body

        return {"Body": _B()}

    def get_paginator(self, api):
        fake = self

        class _P:
            def paginate(self, Bucket, Prefix):  # noqa: N803
                keys = [k for k in fake.objects if k.startswith(Prefix)]
                if api == "list_object_versions":
                    yield {
                        "Versions": [{"Key": k, "VersionId": "v1"} for k in keys],
                        "DeleteMarkers": [],
                    }
                else:
                    yield {"Contents": [{"Key": k} for k in keys]}

        return _P()

    def delete_object(self, Bucket, Key, VersionId):  # noqa: N803
        self.deleted.append(Key)


class _FakeSts:
    def get_caller_identity(self):
        return {"Account": "123456789012"}


def _mirrored(tmp_path, s3, **kw):
    run = tmt.Run(_settings(tmp_path, state_mirror=MIRROR, **kw))
    run._boto_cache.update(s3=s3, sts=_FakeSts())
    return run


def test_both_roots_get_an_s3_backend_under_the_mirror_prefix(tmp_path, monkeypatch):
    run = _mirrored(tmp_path, _FakeS3())
    run.old_dir.mkdir(parents=True)
    run.prepare_old_root()
    old = (run.old_dir / tmt.OLD_BACKEND_FILE).read_text()
    assert f'key          = "{MIRROR_PREFIX}old/terraform.tfstate"' in old
    assert 'bucket       = "ci-bucket"' in old and "use_lockfile = true" in old
    assert "encrypt      = true" in old and 'region       = "us-west-2"' in old

    seen = {}

    class _Stop(Exception):
        pass

    def migrate(command, *args):
        backend = run.new_dir / tmt.NEW_BACKEND_FILE
        seen["backend"] = backend.read_text() if backend.is_file() else None
        raise _Stop()

    monkeypatch.setattr(run, "terraform_capture", lambda *a: "{}")
    monkeypatch.setattr(run, "secrets", lambda: {"users": [{"username": "a@b"}]})
    monkeypatch.setattr(run, "migrate", migrate)
    with pytest.raises(_Stop):
        run.phase_migrate_plan()
    # written before `migrate plan`, whose own `init` takes the backend
    assert f'"{MIRROR_PREFIX}new/terraform.tfstate"' in (seen["backend"] or "")


def test_without_a_mirror_no_backend_is_written(tmp_path):
    run = tmt.Run(_settings(tmp_path))
    run.old_dir.mkdir(parents=True)
    run.prepare_old_root()
    assert not (run.old_dir / tmt.OLD_BACKEND_FILE).exists()


def test_save_mirrors_the_context_and_new_root_but_never_secrets_or_state(tmp_path):
    s3 = _FakeS3()
    run = _mirrored(tmp_path, s3)
    run.new_dir.mkdir(parents=True)
    for name in (
        "main.tf",
        "terraform.tfvars",
        "backend.tf",
        "adopt.tf",
        ".terraform.lock.hcl",
        "terraform.tfstate",
        "terraform.tfstate.backup",
        "apply.tfplan",
    ):
        (run.new_dir / name).write_text("x")
    run.save_secrets({"users": [{"password": "hunter2"}]})
    run.ctx["oldName"] = "gitf2"
    run.save()
    keys = set(s3.puts)
    assert MIRROR_PREFIX + tmt.MIRROR_CONTEXT in keys
    assert {
        k[len(MIRROR_PREFIX + tmt.MIRROR_NEW_ROOT) :] for k in keys if "new-root/" in k
    } == {
        "main.tf",
        "terraform.tfvars",
        "backend.tf",
        "adopt.tf",
        ".terraform.lock.hcl",
    }
    assert not any("secret" in k or "tfstate" in k or "tfplan" in k for k in keys)
    assert all(b"hunter2" not in body for body in s3.puts.values())


def test_a_failed_mirror_write_only_warns_in_save(tmp_path, capsys):
    run = _mirrored(tmp_path, _FakeS3(fail_put=True))
    run.save()
    assert "could not update the state mirror" in capsys.readouterr().out
    assert run.context_path.is_file()


def test_preflight_fails_when_the_mirror_cannot_be_written(tmp_path, monkeypatch):
    """A run that could not be torn down by a later build creates nothing."""
    run = _mirrored(tmp_path, _FakeS3(fail_put=True))

    class _Iam:
        def get_account_summary(self):
            return {"SummaryMap": {"RolesQuota": 5000, "Roles": 10}}

    run._boto_cache["iam"] = _Iam()
    monkeypatch.setattr(run, "identity_problems", lambda: [])
    run._account = "123456789012"
    monkeypatch.setattr(
        run, "terraform_capture", lambda *a: '{"terraform_version": "1.17.1"}'
    )
    monkeypatch.setattr(run, "existing_matches", lambda: [])
    with pytest.raises(tmt.PhaseFailed, match="state mirror"):
        run.phase_preflight()
    assert run.preflight_passed is False
    assert not run.ctx.get("created")


def _mirrored_context(**kw):
    ctx = {
        "oldName": "gitf2",
        "newName": "gitfnew2",
        "runId": "20261111T000000Z",
        "account": "123456789012",
        "created": True,
        "oldDeployStarted": True,
        "completed": [],
        "phases": [],
        "findings": [],
    }
    ctx.update(kw)
    return json.dumps(ctx).encode()


def test_teardown_only_reads_the_context_from_the_mirror_and_refuses_other_names(
    tmp_path, monkeypatch
):
    s3 = _FakeS3(
        {MIRROR_PREFIX + tmt.MIRROR_CONTEXT: _mirrored_context(oldName="idp1")}
    )
    run = _mirrored(tmp_path, s3, resume=True, teardown_only=True)
    calls = []
    monkeypatch.setattr(run, "restore_for_teardown", lambda: calls.append("restore"))
    monkeypatch.setattr(run, "emergency_teardown", lambda: calls.append("teardown"))
    assert run.teardown_only() == 2
    assert calls == [] and s3.deleted == []
    assert run.ctx["oldName"] == "idp1"  # read from the mirror, then refused


def _teardown(tmp_path, monkeypatch, leftovers):
    s3 = _FakeS3(
        {
            MIRROR_PREFIX + tmt.MIRROR_CONTEXT: _mirrored_context(),
            MIRROR_PREFIX + "old/terraform.tfstate": b"{}",
        }
    )
    run = _mirrored(tmp_path, s3, resume=True, teardown_only=True)
    calls = []
    monkeypatch.setattr(
        run, "restore_for_teardown", lambda: calls.append("restore") or []
    )

    def teardown():
        calls.append("teardown")
        run.ctx["leftovers"] = leftovers

    monkeypatch.setattr(run, "emergency_teardown", teardown)
    rc = run.teardown_only()
    return rc, calls, s3


def test_teardown_only_restores_before_tearing_down_and_clears_a_clean_mirror(
    tmp_path, monkeypatch
):
    rc, calls, s3 = _teardown(tmp_path, monkeypatch, [])
    assert (rc, calls) == (0, ["restore", "teardown"])
    assert sorted(s3.deleted) == sorted(
        [MIRROR_PREFIX + tmt.MIRROR_CONTEXT, MIRROR_PREFIX + "old/terraform.tfstate"]
    )


def test_a_teardown_that_left_something_keeps_the_mirror(tmp_path, monkeypatch):
    rc, _, s3 = _teardown(tmp_path, monkeypatch, ["role x"])
    assert rc == 1 and s3.deleted == []


class _Mirrored(_Scripted):
    """A scripted run whose leftover check records `leftovers`."""

    leftovers: object = []

    def __getattribute__(self, name):
        if name == "phase_leftover_check":

            def stub():
                object.__getattribute__(self, "calls").append("leftover-check")
                self.ctx["leftovers"] = type(self).leftovers
                return "ok"

            return stub
        return super().__getattribute__(name)


@pytest.mark.parametrize(
    ("kw", "leftovers", "cleared"),
    [
        ({}, [], True),
        ({}, ["bucket b"], False),
        ({"keep": True}, [], False),
        ({"stop_after": "seed"}, [], False),
    ],
    ids=["clean", "leftovers", "keep", "stopped"],
)
def test_a_run_clears_its_mirror_only_after_a_clean_leftover_check(
    tmp_path, kw, leftovers, cleared
):
    s3 = _FakeS3({MIRROR_PREFIX + "new/terraform.tfstate": b"{}"})
    _Mirrored.leftovers = leftovers
    run = _Mirrored(_settings(tmp_path, state_mirror=MIRROR, **kw))
    run._boto_cache.update(s3=s3, sts=_FakeSts())
    run.execute()
    assert bool(s3.deleted) is cleared


def test_a_stale_clean_verdict_from_an_earlier_attempt_does_not_clear(tmp_path):
    """`leftovers` is this invocation's, not a resumed context's."""
    s3 = _FakeS3({MIRROR_PREFIX + "new/terraform.tfstate": b"{}"})
    _Mirrored.leftovers = []
    run = _Mirrored(
        _settings(tmp_path, state_mirror=MIRROR, stop_after="seed"), fail=None
    )
    run._boto_cache.update(s3=s3, sts=_FakeSts())
    run.ctx["leftovers"] = []
    run.execute()
    assert s3.deleted == []


@pytest.mark.parametrize(
    "url",
    ["s3://ci-bucket/prefix", "ci-bucket/prefix/", "s3://Bad_Bucket/p/", "s3://b/"],
)
def test_a_malformed_state_mirror_is_refused(url, capsys):
    with pytest.raises(SystemExit):
        tmt.parse_args(_args("--state-mirror", url))
    assert "is not s3://" in capsys.readouterr().err


def test_restore_rebuilds_the_old_root_and_fetches_the_new_one(tmp_path, monkeypatch):
    s3 = _FakeS3(
        {
            MIRROR_PREFIX + tmt.MIRROR_NEW_ROOT + "main.tf": b"module {}",
            MIRROR_PREFIX + tmt.MIRROR_NEW_ROOT + "backend.tf": b"terraform {}",
            MIRROR_PREFIX + tmt.MIRROR_NEW_ROOT + "terraform.tfstate": b"{}",
        }
    )
    run = _mirrored(tmp_path, s3)
    run.ctx.update(oldDeployStarted=True, runId="20261111T000000Z")
    order = []

    def clone():
        (run.work / "upstream" / ".git").mkdir(parents=True)
        run.old_dir.mkdir(parents=True)
        order.append("clone")
        return "cloned"

    monkeypatch.setattr(run, "phase_upstream_clone", clone)
    monkeypatch.setattr(
        run, "terraform", lambda d, *a, **k: order.append(f"init {d.name}")
    )
    assert run.restore_for_teardown() == ["old root", "new root"]
    assert order == [
        "clone",
        f"init {run.old_dir.name}",
        f"init {run.new_dir.name}",
    ]
    assert (run.old_dir / tmt.OLD_BACKEND_FILE).is_file()
    assert (run.old_dir / "terraform.tfvars").is_file()
    assert sorted(p.name for p in run.new_dir.iterdir()) == ["backend.tf", "main.tf"]


@pytest.mark.parametrize("fail", ["preflight", "upstream-clone"])
def test_a_run_refused_before_it_created_anything_clears_its_mirror(tmp_path, fail):
    """Nothing to tear down, and the run's role goes with the build's `-iam`
    cleanup, so a mirror left behind would only send every later build's reaper
    to assume a role that no longer exists."""
    s3 = _FakeS3({MIRROR_PREFIX + tmt.MIRROR_CONTEXT: b"{}"})
    run = _Mirrored(_settings(tmp_path, state_mirror=MIRROR), fail=fail)
    run._boto_cache.update(s3=s3, sts=_FakeSts())
    run.execute()
    assert not run.ctx.get("created")
    assert s3.deleted


def test_a_run_that_created_something_and_failed_keeps_its_mirror(tmp_path):
    s3 = _FakeS3({MIRROR_PREFIX + "old/terraform.tfstate": b"{}"})
    _Mirrored.leftovers = ["bucket b"]
    run = _Mirrored(_settings(tmp_path, state_mirror=MIRROR), fail="seed")
    run._boto_cache.update(s3=s3, sts=_FakeSts())
    run.execute()
    assert run.ctx.get("created") and s3.deleted == []


@pytest.mark.parametrize("boundary", [BOUNDARY, None])
def test_the_new_deployment_gets_the_runs_boundary(tmp_path, monkeypatch, boundary):
    """The deploy role creates only roles carrying the run's boundary, so the new
    deployment, whose module attaches PermissionsBoundaryArn to every role, is
    planned with it. A run given no boundary (by hand, as an administrator)
    passes none."""
    kw = (
        dict(upstream_iam_path=PATH_, upstream_permissions_boundary_arn=boundary)
        if boundary
        else {}
    )
    run = tmt.Run(_settings(tmp_path, **kw))
    seen = {}

    class _Stop(Exception):
        pass

    def migrate(command, *args):
        seen["args"] = list(args)
        raise _Stop()

    monkeypatch.setattr(run, "terraform_capture", lambda *a: "{}")
    monkeypatch.setattr(run, "secrets", lambda: {"users": [{"username": "a@b"}]})
    monkeypatch.setattr(run, "migrate", migrate)
    with pytest.raises(_Stop):
        run.phase_migrate_plan()
    args = seen["args"]
    if boundary:
        assert (
            args[args.index("--parameters") + 1] == f"PermissionsBoundaryArn={boundary}"
        )
    else:
        assert "--parameters" not in args


def test_the_reason_for_a_failure_survives_the_chat_posts_cut():
    """A reader of the summary's start (the job log, the failure email) sees
    the findings first; a run that failed late would otherwise lead with its
    phase table."""
    phases = [
        {"phase": f"phase-{i}", "status": "PASS", "seconds": 60.0, "detail": "x" * 180}
        for i in range(14)
    ] + [
        {
            "phase": "migrate-apply",
            "status": "FAIL",
            "seconds": 1.0,
            "detail": "exited 1",
        }
    ]
    text = tmt.summarise(
        {
            "status": "FAIL",
            "phases": phases,
            "findings": ["migrate-apply: `migrate apply` exited 1"],
            "leftovers": [],
        }
    )
    head = text[:2000]
    assert "Findings:" in head and "migrate-apply: `migrate apply` exited 1" in head
    assert text.index("Findings:") < text.index("Phases:")


# -- the forced old destroy after a failed adoption --------------------------------

_ITEM_STATE = {
    "resources": [
        {
            "mode": "managed",
            "module": "module.a.module.concurrency_table[0]",
            "type": "aws_dynamodb_table_item",
            "name": "workflow_counter",
            "instances": [{"attributes": {"table_name": "gone-table"}}],
        },
        {
            "mode": "managed",
            "module": "module.a",
            "type": "aws_dynamodb_table_item",
            "name": "kept",
            "instances": [{"attributes": {"table_name": "live-table"}}],
        },
    ]
}


class _Ddb:
    def describe_table(self, TableName):  # noqa: N803 - boto3 casing
        if TableName == "gone-table":
            raise RuntimeError(
                "An error occurred (ResourceNotFoundException): Table not found"
            )
        return {"Table": {}}


class _Proc:
    def __init__(self, rc):
        self.returncode = rc


def _forced(tmp_path, monkeypatch, destroy_results):
    run = tmt.Run(_settings(tmp_path))
    calls = []
    emptied = []
    results = iter(destroy_results)

    def terraform(directory, *args, log, timeout=0, check=True):
        calls.append(args)
        return _Proc(next(results) if args[0] == "destroy" else 0)

    monkeypatch.setattr(run, "terraform", terraform)
    monkeypatch.setattr(run, "old_state", lambda: _ITEM_STATE)
    monkeypatch.setattr(run, "save", lambda: None)
    monkeypatch.setattr(tmt, "empty_bucket", lambda s3, b: emptied.append(b))
    run._boto_cache.update(dynamodb=_Ddb(), s3=object())
    run.ctx["oldNames"] = {"buckets": ["idpo1-logs"]}
    return run, calls, emptied


def test_items_of_a_deleted_table_are_forgotten_before_the_destroy(
    tmp_path, monkeypatch
):
    run, calls, _ = _forced(tmp_path, monkeypatch, [0])
    run._old_destroy_forced()
    rm = [c for c in calls if c[:2] == ("state", "rm")]
    assert rm == [
        (
            "state",
            "rm",
            "module.a.module.concurrency_table[0].aws_dynamodb_table_item.workflow_counter",
        )
    ]
    assert calls.index(rm[0]) < next(
        i for i, c in enumerate(calls) if c[0] == "destroy"
    )


def test_the_buckets_are_emptied_again_before_the_second_attempt(tmp_path, monkeypatch):
    run, calls, emptied = _forced(tmp_path, monkeypatch, [1, 0])
    assert "attempt 2" in run._old_destroy_forced()
    assert emptied == ["idpo1-logs", "idpo1-logs"]


# -- the upstream release: pinned per release, rotated per week (#2009) -------------


def test_every_release_is_pinned_to_a_commit_and_a_sources_object():
    releases = tmt.UPSTREAM_RELEASES
    assert releases, "the rotation needs at least one release"
    tags = [r.tag for r in releases]
    assert len(set(tags)) == len(tags)
    assert tmt.UPSTREAM_TAG == releases[-1].tag
    assert tmt.UPSTREAM_COMMIT == releases[-1].commit
    for r in releases:
        assert re.fullmatch(r"[0-9a-f]{40}", r.commit), r
        kind, sha = r.sources
        assert kind in ("commit", "tree"), r
        assert re.fullmatch(r"[0-9a-f]{40}", sha), r


def test_the_releases_are_oldest_first():
    def key(tag):
        return tuple(int(n) for n in re.findall(r"\d+", tag))

    tags = [r.tag for r in tmt.UPSTREAM_RELEASES]
    assert tags == sorted(tags, key=key)


def test_the_release_the_passing_run_measured_keeps_its_pins():
    """The guide's measured run: a moved pin must be a deliberate edit here too."""
    r = tmt.upstream_release("v0.6.9-tf.0")
    assert r.commit == "5fdac033b2376f16beddffc2a391422d18cf2292"
    assert r.sources == ("commit", "325794a6ffe1c89bac41a0180c991e681eb70bc8")


def test_an_unpinned_tag_is_refused():
    with pytest.raises(ValueError, match="not one of the pinned releases"):
        tmt.upstream_release("v0.5.16-tf.2")


def _monday(year=2026, month=11, day=16):
    d = date(year, month, day)
    assert d.weekday() == 0
    return d


def test_the_rotation_is_one_release_per_monday_to_sunday_week():
    monday = _monday()
    week = {tmt.rotated_upstream_tag(monday + timedelta(days=i)) for i in range(7)}
    assert len(week) == 1
    assert tmt.rotated_upstream_tag(monday) == tmt.rotated_upstream_tag(monday)
    assert tmt.rotated_upstream_tag(monday + timedelta(days=7)) != next(iter(week))


@pytest.mark.parametrize("count", [1, 2, 3, 5])
@pytest.mark.parametrize("weekday", range(7))
def test_weekly_runs_take_consecutive_releases_and_cover_every_one(count, weekday):
    """Whatever weekday the schedule fires on, ``count`` consecutive weekly runs
    take each release exactly once, in list order, wrapping round."""
    releases = [
        tmt.UpstreamRelease(f"v0.{i}.0-tf.0", "0" * 40, ("tree", "1" * 40))
        for i in range(count)
    ]
    start = _monday() + timedelta(days=weekday)
    for offset in range(count):
        first = start + timedelta(weeks=offset)
        runs = [
            tmt.rotated_upstream_tag(first + timedelta(weeks=w), releases)
            for w in range(count)
        ]
        assert sorted(runs) == sorted(r.tag for r in releases)
        i = [r.tag for r in releases].index(runs[0])
        assert runs == [releases[(i + w) % count].tag for w in range(count)]


def test_the_real_releases_are_all_covered_within_their_count_of_weeks():
    n = len(tmt.UPSTREAM_RELEASES)
    seen = {tmt.rotated_upstream_tag(_monday() + timedelta(weeks=w)) for w in range(n)}
    assert seen == {r.tag for r in tmt.UPSTREAM_RELEASES}


def test_an_empty_rotation_is_refused():
    with pytest.raises(ValueError, match="no upstream releases"):
        tmt.rotated_upstream_tag(_monday(), [])


def test_rotate_without_a_recorded_release_takes_the_weeks():
    day = _monday()
    assert tmt.resolve_upstream_tag("rotate", None, day) == (
        tmt.rotated_upstream_tag(day),
        None,
    )


@pytest.mark.parametrize("requested", ["rotate", "v0.6.4-tf.0"])
def test_a_recorded_release_is_kept_by_rotate_and_by_the_same_tag(requested):
    for w in range(len(tmt.UPSTREAM_RELEASES) + 1):
        day = _monday() + timedelta(weeks=w)
        assert tmt.resolve_upstream_tag(requested, "v0.6.4-tf.0", day) == (
            "v0.6.4-tf.0",
            None,
        )


def test_a_different_explicit_tag_than_the_recorded_one_is_refused():
    tag, problem = tmt.resolve_upstream_tag("v0.6.9-tf.0", "v0.6.4-tf.0", _monday())
    assert tag is None and problem is not None
    assert "'v0.6.9-tf.0' here but 'v0.6.4-tf.0'" in problem


@pytest.mark.parametrize(("requested", "stored"), [("v9.9.9", None), ("rotate", "v9")])
def test_an_unpinned_requested_or_recorded_tag_is_refused(requested, stored):
    tag, problem = tmt.resolve_upstream_tag(requested, stored, _monday())
    assert tag is None and problem is not None
    assert "not one of the pinned releases" in problem


def test_the_cli_takes_rotate_and_the_pinned_tags_only(tmp_path):
    base = [
        "--old-name",
        "gitf2",
        "--new-name",
        "gitfnew2",
        "--terraform-module-url",
        "https://example.com/m.zip",
        "--terraform-bin",
        "/bin/true",
        "--work-dir",
        str(tmp_path),
    ]
    assert tmt.parse_args(base).upstream_tag is None
    assert tmt.parse_args(base).upstream_commit is None
    assert tmt.parse_args([*base, "--upstream-tag", "rotate"]).upstream_tag == "rotate"
    with pytest.raises(SystemExit):
        tmt.parse_args([*base, "--upstream-tag", "v0.5.16-tf.2"])


class _Git:
    """``Run.sh`` for the clone phase: answers rev-parse and ls-tree, records
    every command."""

    def __init__(self, head, ls_tree, sources_head=None):
        self.head, self.ls_tree, self.sources_head = head, ls_tree, sources_head
        self.calls = []

    def __call__(self, cmd, log, cwd=None, timeout=0, check=True):
        self.calls.append(list(cmd))
        out = ""
        if cmd[:2] == ["git", "rev-parse"]:
            out = self.sources_head if str(cwd).endswith("sources") else self.head
        elif cmd[:2] == ["git", "ls-tree"]:
            out = self.ls_tree
        return subprocess.CompletedProcess(cmd, 0, stdout=out)


def _cloning(tmp_path, monkeypatch, tag, git, **kw):
    run = tmt.Run(_settings(tmp_path, upstream_tag=tag, **kw))
    assert run.resolve_release() is None
    (run.work / "upstream" / ".git").mkdir(parents=True)
    monkeypatch.setattr(run, "sh", git)
    return run


def test_a_vendored_sources_tree_is_checked_and_not_initialised(tmp_path, monkeypatch):
    r = tmt.upstream_release("v0.6.4-tf.0")
    assert r.sources[0] == "tree"
    git = _Git(r.commit, f"040000 tree {r.sources[1]}\tsources\n")
    run = _cloning(tmp_path, monkeypatch, r.tag, git)
    assert run.phase_upstream_clone().startswith(f"{r.tag} at {r.commit[:12]}")
    assert not any("submodule" in c for c in git.calls)
    assert run.ctx["upstreamCommit"] == r.commit


def test_a_sources_submodule_is_initialised_and_checked(tmp_path, monkeypatch):
    r = tmt.upstream_release("v0.6.9-tf.0")
    git = _Git(r.commit, f"160000 commit {r.sources[1]}\tsources\n", r.sources[1])
    run = _cloning(tmp_path, monkeypatch, r.tag, git)
    run.phase_upstream_clone()
    assert any("submodule" in c for c in git.calls)


@pytest.mark.parametrize(
    "ls_tree",
    [
        # the other release's shape and object
        "160000 commit 325794a6ffe1c89bac41a0180c991e681eb70bc8\tsources\n",
        # the right object recorded as the wrong kind
        "160000 commit bd0fb105f2a60ed807e02e112de4d71b1473de75\tsources\n",
        "040000 tree " + "f" * 40 + "\tsources\n",
        "",
    ],
)
def test_sources_other_than_the_releases_pin_are_refused(
    tmp_path, monkeypatch, ls_tree
):
    r = tmt.upstream_release("v0.6.4-tf.0")
    run = _cloning(tmp_path, monkeypatch, r.tag, _Git(r.commit, ls_tree))
    with pytest.raises(tmt.PhaseFailed, match="not the pinned tree"):
        run.phase_upstream_clone()


def test_a_clone_is_held_to_its_own_releases_commit(tmp_path, monkeypatch):
    old, new = (tmt.upstream_release(t) for t in ("v0.6.4-tf.0", "v0.6.9-tf.0"))
    git = _Git(new.commit, f"040000 tree {old.sources[1]}\tsources\n")
    run = _cloning(tmp_path, monkeypatch, old.tag, git)
    with pytest.raises(tmt.PhaseFailed, match="the tag has moved"):
        run.phase_upstream_clone()


def test_the_clone_asks_git_for_the_resolved_release(tmp_path, monkeypatch):
    r = tmt.upstream_release("v0.6.4-tf.0")
    git = _Git(r.commit, f"040000 tree {r.sources[1]}\tsources\n")
    run = tmt.Run(_settings(tmp_path, upstream_tag="rotate"))
    run.ctx["upstreamTag"] = r.tag  # resolved from the run's record, not the request
    assert run.resolve_release() is None
    (run.work / "upstream" / ".git").mkdir(parents=True)
    monkeypatch.setattr(run, "sh", git)
    (run.work / "upstream" / ".git").rmdir()
    run.phase_upstream_clone()
    clone = next(c for c in git.calls if c[:2] == ["git", "clone"])
    assert clone[clone.index("--branch") + 1] == r.tag


def test_execute_refuses_a_tag_other_than_the_one_its_run_recorded(tmp_path):
    run = _Scripted(_settings(tmp_path, upstream_tag="v0.6.9-tf.0"))
    run.ctx["upstreamTag"] = "v0.6.4-tf.0"
    assert run.execute() == 2
    assert run.calls == []


def test_execute_records_the_rotated_release_and_reports_it(tmp_path):
    run = _Scripted(_settings(tmp_path, upstream_tag="rotate"))
    assert run.execute() == 0
    week = tmt.rotated_upstream_tag(datetime.now(timezone.utc).date())
    assert run.ctx["upstreamTag"] == week
    assert json.loads((tmp_path / "result.json").read_text())["upstreamTag"] == week
    assert f"upstream {week} " in (tmp_path / "summary.txt").read_text()


def test_a_reap_tears_down_on_the_release_the_dead_run_recorded(tmp_path, monkeypatch):
    """The reaper passes ``rotate`` in a later week; the mirrored context wins."""
    s3 = _FakeS3(
        {
            MIRROR_PREFIX + tmt.MIRROR_CONTEXT: _mirrored_context(
                upstreamTag="v0.6.4-tf.0"
            )
        }
    )
    run = _mirrored(
        tmp_path, s3, resume=True, teardown_only=True, upstream_tag="rotate"
    )
    seen = []

    def restore():
        seen.append(run.upstream.tag)
        return []

    monkeypatch.setattr(run, "restore_for_teardown", restore)
    monkeypatch.setattr(
        run, "emergency_teardown", lambda: run.ctx.__setitem__("leftovers", [])
    )
    assert run.teardown_only() == 0
    assert seen == ["v0.6.4-tf.0"]


def test_a_teardown_on_another_explicit_release_is_refused(tmp_path, monkeypatch):
    s3 = _FakeS3(
        {
            MIRROR_PREFIX + tmt.MIRROR_CONTEXT: _mirrored_context(
                upstreamTag="v0.6.4-tf.0"
            )
        }
    )
    run = _mirrored(
        tmp_path, s3, resume=True, teardown_only=True, upstream_tag="v0.6.9-tf.0"
    )
    calls = []
    monkeypatch.setattr(run, "restore_for_teardown", lambda: calls.append("restore"))
    monkeypatch.setattr(run, "emergency_teardown", lambda: calls.append("teardown"))
    assert run.teardown_only() == 2
    assert calls == []


# -- the Region's API Gateway CloudWatch role (#1996, #2009) ---------------------------

ROLE = "arn:aws:iam::123456789012:role/idpo1-upstream/idpo1-api-apigw-cloudwatch"
OTHER_ROLE = "arn:aws:iam::123456789012:role/some-other-logging-role"


def _iam_missing_role_code():
    """The error code IAM's GetRole reports a missing role with, from botocore's
    service model rather than from memory."""
    import botocore.session

    op = (
        botocore.session.get_session()
        .get_service_model("iam")
        .operation_model("GetRole")
    )
    codes = [
        e.metadata["error"]["code"]
        for e in op.error_shapes
        if e.name == "NoSuchEntityException"
    ]
    assert codes, "botocore no longer models GetRole's missing-role error"
    return codes[0]


def _account_field():
    import botocore.session

    op = (
        botocore.session.get_session()
        .get_service_model("apigateway")
        .operation_model("GetAccount")
    )
    assert "cloudwatchRoleArn" in op.output_shape.members
    return "cloudwatchRoleArn"


class _ApiGatewayAccount:
    """``get_account``, answering each call with the next value of ``settings``."""

    def __init__(self, *settings):
        self.settings = list(settings)

    def get_account(self):
        value = self.settings.pop(0) if len(self.settings) > 1 else self.settings[0]
        if isinstance(value, Exception):
            raise value
        return {_account_field(): value} if value else {}


class _IamRoles:
    def __init__(self, existing=(), denied=False):
        self.existing, self.denied = set(existing), denied
        self.asked = []

    def get_role(self, RoleName):  # noqa: N803 - boto3 casing
        from botocore.exceptions import ClientError

        self.asked.append(RoleName)
        if self.denied:
            raise ClientError({"Error": {"Code": "AccessDenied"}}, "GetRole")
        if RoleName not in self.existing:
            raise ClientError({"Error": {"Code": _iam_missing_role_code()}}, "GetRole")
        return {"Role": {"RoleName": RoleName}}


def test_the_role_name_is_the_last_segment_of_a_pathed_arn():
    assert tmt.iam_role_name(ROLE) == "idpo1-api-apigw-cloudwatch"
    assert tmt.iam_role_name(OTHER_ROLE) == "some-other-logging-role"


@pytest.mark.parametrize(
    ("before", "after", "exists", "needle"),
    [
        (ROLE, "", None, "cleared"),
        (ROLE, OTHER_ROLE, True, "changed"),
        (ROLE, ROLE, False, "deleted that role"),
        (ROLE, ROLE, None, "could not read"),
    ],
)
def test_what_the_old_destroy_did_to_the_role_is_reported(
    before, after, exists, needle
):
    (problem,) = tmt.api_gateway_role_problems(before, after, exists)
    assert needle in problem and before in problem


@pytest.mark.parametrize(
    ("before", "after", "exists"),
    [(ROLE, ROLE, True), ("", "", None), ("", ROLE, True)],
)
def test_a_role_the_destroy_left_alone_is_not_reported(before, after, exists):
    assert tmt.api_gateway_role_problems(before, after, exists) == []


@pytest.mark.parametrize(
    ("start", "start_exists", "now", "now_exists", "needle"),
    [
        (OTHER_ROLE, True, ROLE, False, "no longer exists"),  # the sweep took it
        ("", None, ROLE, False, "no longer exists"),
        (ROLE, True, ROLE, False, "no longer exists"),  # named at the start, now gone
        (OTHER_ROLE, False, ROLE, False, "no longer exists"),  # dangling elsewhere
        (OTHER_ROLE, True, ROLE, None, "could not read"),  # unreadable is not a pass
        (ROLE, False, ROLE, None, "could not read"),
        (ROLE, False, ROLE, False, None),  # the Region was already like this
        (OTHER_ROLE, True, ROLE, True, None),
        (OTHER_ROLE, True, "", None, None),
    ],
)
def test_the_end_of_run_check_reports_a_setting_naming_a_deleted_role(
    start, start_exists, now, now_exists, needle
):
    problems = tmt.api_gateway_role_left_problems(start, start_exists, now, now_exists)
    if needle is None:
        assert problems == []
    else:
        (problem,) = problems
        assert needle in problem and now in problem


def _role_run(tmp_path, apigateway, iam):
    run = tmt.Run(_settings(tmp_path))
    run._boto_cache.update(apigateway=apigateway, iam=iam)
    return run


@pytest.mark.parametrize(
    ("existing", "denied", "exists"),
    [((tmt.iam_role_name(ROLE),), False, True), ((), False, False), ((), True, None)],
)
def test_reading_the_setting_classifies_the_named_role(
    tmp_path, existing, denied, exists
):
    iam = _IamRoles(existing, denied)
    run = _role_run(tmp_path, _ApiGatewayAccount(ROLE), iam)
    assert run.api_gateway_role() == {"arn": ROLE, "exists": exists}
    assert iam.asked == [tmt.iam_role_name(ROLE)]


def test_an_unset_setting_reads_as_empty_without_asking_iam(tmp_path):
    iam = _IamRoles()
    run = _role_run(tmp_path, _ApiGatewayAccount(""), iam)
    assert run.api_gateway_role() == {"arn": "", "exists": None}
    assert iam.asked == []


def _preflighting(tmp_path, monkeypatch, apigateway):
    class _Iam(_IamRoles):
        def get_account_summary(self):
            return {"SummaryMap": {"RolesQuota": 5000, "Roles": 10}}

    run = _role_run(tmp_path, apigateway, _Iam([tmt.iam_role_name(OTHER_ROLE)]))
    monkeypatch.setattr(run, "identity_problems", lambda: [])
    run._account = "123456789012"
    monkeypatch.setattr(
        run, "terraform_capture", lambda *a: '{"terraform_version": "1.17.1"}'
    )
    monkeypatch.setattr(run, "existing_matches", lambda: [])
    return run


def test_preflight_records_the_setting_before_anything_is_deployed(
    tmp_path, monkeypatch
):
    run = _preflighting(tmp_path, monkeypatch, _ApiGatewayAccount(OTHER_ROLE, ROLE))
    run.phase_preflight()
    assert run.ctx["apiGatewayRoleAtStart"] == {"arn": OTHER_ROLE, "exists": True}
    run.phase_preflight()  # a resumed run's preflight keeps the first answer
    assert run.ctx["apiGatewayRoleAtStart"]["arn"] == OTHER_ROLE


def test_preflight_refuses_when_the_setting_cannot_be_read(tmp_path, monkeypatch):
    run = _preflighting(
        tmp_path, monkeypatch, _ApiGatewayAccount(RuntimeError("AccessDenied"))
    )
    with pytest.raises(tmt.PhaseFailed, match="API Gateway account settings"):
        run.phase_preflight()
    assert run.preflight_passed is False


def _old_destroying(tmp_path, monkeypatch, apigateway):
    run = _role_run(tmp_path, apigateway, _IamRoles([tmt.iam_role_name(ROLE)]))
    order = []
    monkeypatch.setattr(run, "old_state", lambda: {})
    monkeypatch.setattr(run, "save", lambda: order.append("save"))
    monkeypatch.setattr(
        run, "terraform", lambda d, *a, **k: order.append(f"terraform {a[0]}")
    )
    monkeypatch.setattr(run, "terraform_capture", lambda *a: "")
    return run, order


def test_the_setting_is_recorded_before_the_old_destroy_runs(tmp_path, monkeypatch):
    run, order = _old_destroying(tmp_path, monkeypatch, _ApiGatewayAccount(ROLE, ""))
    run.phase_old_destroy()
    assert run.ctx["apiGatewayRoleBeforeOldDestroy"] == ROLE
    assert order == ["save", "terraform apply"]
    run.phase_old_destroy()  # a retried destroy keeps the first attempt's value
    assert run.ctx["apiGatewayRoleBeforeOldDestroy"] == ROLE


def test_an_unreadable_setting_is_recorded_as_unknown_and_the_destroy_runs(
    tmp_path, monkeypatch
):
    run, order = _old_destroying(
        tmp_path, monkeypatch, _ApiGatewayAccount(RuntimeError("Throttling"))
    )
    run.phase_old_destroy()
    assert run.ctx["apiGatewayRoleBeforeOldDestroy"] is None
    assert "terraform apply" in order


def _verifying(tmp_path, monkeypatch, apigateway, iam, **ctx):
    run = _role_run(tmp_path, apigateway, iam)

    class _Ok:
        def head_bucket(self, **k):
            return {}

        def describe_table(self, **k):
            return {}

    run._boto_cache.update(s3=_Ok(), dynamodb=_Ok())
    run.ctx.update(new={}, snapshotTargets={"buckets": ["b"], "tables": ["t"]}, **ctx)
    monkeypatch.setattr(run, "check_users", lambda handles, findings: None)
    return run


def test_verify_after_old_destroy_fails_when_the_destroy_cleared_the_role(
    tmp_path, monkeypatch
):
    run = _verifying(
        tmp_path,
        monkeypatch,
        _ApiGatewayAccount(""),
        _IamRoles([tmt.iam_role_name(ROLE)]),
        apiGatewayRoleBeforeOldDestroy=ROLE,
    )
    with pytest.raises(tmt.PhaseFailed, match="cleared the Region's API Gateway"):
        run.phase_verify_after_old_destroy()


def test_verify_after_old_destroy_fails_when_the_named_role_is_gone(
    tmp_path, monkeypatch
):
    run = _verifying(
        tmp_path,
        monkeypatch,
        _ApiGatewayAccount(ROLE),
        _IamRoles(),
        apiGatewayRoleBeforeOldDestroy=ROLE,
    )
    with pytest.raises(tmt.PhaseFailed, match="deleted that role"):
        run.phase_verify_after_old_destroy()


def test_verify_after_old_destroy_passes_when_the_role_survived(tmp_path, monkeypatch):
    run = _verifying(
        tmp_path,
        monkeypatch,
        _ApiGatewayAccount(ROLE),
        _IamRoles([tmt.iam_role_name(ROLE)]),
        apiGatewayRoleBeforeOldDestroy=ROLE,
    )
    assert ROLE in run.phase_verify_after_old_destroy()


@pytest.mark.parametrize("ctx", [{}, {"apiGatewayRoleBeforeOldDestroy": None}])
def test_verify_after_old_destroy_fails_when_nothing_was_recorded(
    tmp_path, monkeypatch, ctx
):
    run = _verifying(
        tmp_path,
        monkeypatch,
        _ApiGatewayAccount(ROLE),
        _IamRoles([tmt.iam_role_name(ROLE)]),
        **ctx,
    )
    with pytest.raises(tmt.PhaseFailed, match="not recorded before the old destroy"):
        run.phase_verify_after_old_destroy()


def _leftover_checking(tmp_path, monkeypatch, apigateway, iam, start):
    run = _role_run(tmp_path, apigateway, iam)
    monkeypatch.setattr(tmt.Sweeper, "inventory", lambda self: [])
    if start is not None:
        run.ctx["apiGatewayRoleAtStart"] = start
    return run


def test_leftover_check_reports_a_setting_left_naming_a_swept_role(
    tmp_path, monkeypatch
):
    run = _leftover_checking(
        tmp_path,
        monkeypatch,
        _ApiGatewayAccount(ROLE),
        _IamRoles(),
        {"arn": OTHER_ROLE, "exists": True},
    )
    assert run.phase_leftover_check() == "nothing left"
    assert run.ctx["leftovers"] == []  # a finding, so a reap does not retry it
    (finding,) = run.ctx["findings"]
    assert finding.startswith("leftover-check: ") and ROLE in finding


def test_leftover_check_reports_an_unreadable_setting(tmp_path, monkeypatch):
    run = _leftover_checking(
        tmp_path,
        monkeypatch,
        _ApiGatewayAccount(RuntimeError("Throttling")),
        _IamRoles(),
        {"arn": OTHER_ROLE, "exists": True},
    )
    run.phase_leftover_check()
    (finding,) = run.ctx["findings"]
    assert "cannot read the API Gateway account settings" in finding


@pytest.mark.parametrize(
    ("setting", "existing", "start"),
    [
        (ROLE, [tmt.iam_role_name(ROLE)], {"arn": OTHER_ROLE, "exists": True}),
        (ROLE, [], {"arn": ROLE, "exists": False}),
        (ROLE, [], None),  # a run from before the start was recorded
    ],
)
def test_leftover_check_is_quiet_when_the_run_broke_nothing(
    tmp_path, monkeypatch, setting, existing, start
):
    run = _leftover_checking(
        tmp_path, monkeypatch, _ApiGatewayAccount(setting), _IamRoles(existing), start
    )
    run.phase_leftover_check()
    assert run.ctx["findings"] == []


@pytest.mark.parametrize("weeks", range(len(tmt.UPSTREAM_RELEASES)))
def test_no_tag_takes_the_recorded_release_else_the_newest(weeks):
    """Every week of a rotation cycle, so "no tag" cannot pass by rotating."""
    day = _monday() + timedelta(days=7 * weeks)
    assert tmt.resolve_upstream_tag(None, None, day) == (tmt.UPSTREAM_TAG, None)
    for stored in (r.tag for r in tmt.UPSTREAM_RELEASES):
        assert tmt.resolve_upstream_tag(None, stored, day) == (stored, None)


def test_an_explicit_commit_overrides_the_releases_pin(tmp_path, monkeypatch):
    r = tmt.upstream_release("v0.6.4-tf.0")
    other = "a" * 40
    git = _Git(other, f"040000 tree {r.sources[1]}\tsources\n")
    run = _cloning(tmp_path, monkeypatch, r.tag, git, upstream_commit=other)
    assert run.phase_upstream_clone().startswith(f"{r.tag} at {other[:12]}")
    run = _cloning(tmp_path / "b", monkeypatch, r.tag, _Git(r.commit, git.ls_tree))
    run.s.upstream_commit = other
    with pytest.raises(tmt.PhaseFailed, match="the tag has moved"):
        run.phase_upstream_clone()


def test_a_submodule_checked_out_elsewhere_is_refused(tmp_path, monkeypatch):
    r = tmt.upstream_release("v0.6.9-tf.0")
    git = _Git(r.commit, f"160000 commit {r.sources[1]}\tsources\n", "b" * 40)
    run = _cloning(tmp_path, monkeypatch, r.tag, git)
    with pytest.raises(tmt.PhaseFailed, match="sources/ checked out"):
        run.phase_upstream_clone()


def test_verify_after_old_destroy_keeps_earlier_findings_beside_a_healthy_role(
    tmp_path, monkeypatch
):
    run = _verifying(
        tmp_path,
        monkeypatch,
        _ApiGatewayAccount(ROLE),
        _IamRoles([tmt.iam_role_name(ROLE)]),
        apiGatewayRoleBeforeOldDestroy=ROLE,
    )

    class _Gone:
        def head_bucket(self, **k):
            raise RuntimeError("404")

    run._boto_cache["s3"] = _Gone()
    with pytest.raises(tmt.PhaseFailed, match="adopted bucket b is gone"):
        run.phase_verify_after_old_destroy()


class _WritableAccount(_ApiGatewayAccount):
    """``get_account`` as above; ``update_account`` records the value, or raises
    ``refuse`` for a role (``refuse_clear`` too for ``""``), as a missing
    ``iam:PassRole`` would: clearing the setting passes no role."""

    def __init__(self, setting, refuse=None, refuse_clear=False):
        super().__init__(setting)
        self.refuse, self.refuse_clear, self.updates = refuse, refuse_clear, []

    def update_account(self, patchOperations):  # noqa: N803 - boto3 casing
        (op,) = patchOperations
        assert (op["op"], op["path"]) == ("replace", "/cloudwatchRoleArn")
        if self.refuse and (op["value"] or self.refuse_clear):
            self.attempts = [*getattr(self, "attempts", []), op["value"]]
            raise self.refuse
        self.updates.append(op["value"])
        self.settings = [op["value"]]


#: The role upstream's deploy creates for the old deployment ``idpo1``: carries the
#: run's old name, so the sweep selects it.
SWEPT_ROLE = (
    "arn:aws:iam::123456789012:role/idpo1-upstream/idpo1-x-api-apigw-cloudwatch"
)


def _sweeping(tmp_path, monkeypatch, account, start):
    run = tmt.Run(_settings(tmp_path, old_name="idpo1", new_name="idp-m1"))
    iam = _IamRoles([tmt.iam_role_name(SWEPT_ROLE), tmt.iam_role_name(OTHER_ROLE)])
    run._boto_cache.update(apigateway=account, iam=iam)
    if start is not None:
        run.ctx["apiGatewayRoleAtStart"] = start
    swept = []

    def sweep(self):
        swept.extend(
            r for r in [tmt.iam_role_name(SWEPT_ROLE)] if self.owned(r, "roles")
        )
        return list(swept), []

    monkeypatch.setattr(tmt.Sweeper, "sweep", sweep)
    return run, swept


def test_the_sweep_first_sets_the_regions_role_back_to_its_start(tmp_path, monkeypatch):
    account = _WritableAccount(SWEPT_ROLE)
    run, swept = _sweeping(
        tmp_path, monkeypatch, account, {"arn": OTHER_ROLE, "exists": True}
    )
    run.phase_sweep()
    assert account.updates == [OTHER_ROLE]
    assert swept == [tmt.iam_role_name(SWEPT_ROLE)]
    assert run.ctx["findings"] == []


@pytest.mark.parametrize(
    "start", [{"arn": "", "exists": None}, {"arn": OTHER_ROLE, "exists": False}]
)
def test_a_region_that_started_without_a_working_role_is_left_without_one(
    tmp_path, monkeypatch, start
):
    account = _WritableAccount(SWEPT_ROLE)
    run, _ = _sweeping(tmp_path, monkeypatch, account, start)
    run.phase_sweep()
    assert account.updates == [""]


def test_a_refused_restore_clears_the_setting_and_names_the_value(
    tmp_path, monkeypatch
):
    """The build deletes every role under the run's boundary, so keeping the run's
    role would leave the setting naming a deleted role minutes later."""
    account = _WritableAccount(
        SWEPT_ROLE, refuse=RuntimeError("AccessDenied: PassRole")
    )
    run, swept = _sweeping(
        tmp_path, monkeypatch, account, {"arn": OTHER_ROLE, "exists": True}
    )
    run.phase_sweep()
    assert account.attempts == [OTHER_ROLE] and account.updates == [""]
    assert swept == [tmt.iam_role_name(SWEPT_ROLE)]
    (finding,) = run.ctx["findings"]
    assert "now unset" in finding and "update-account" in finding
    assert f"value={OTHER_ROLE}" in finding


def test_a_setting_that_can_be_neither_restored_nor_cleared_is_reported(
    tmp_path, monkeypatch
):
    account = _WritableAccount(
        SWEPT_ROLE, refuse=RuntimeError("AccessDenied"), refuse_clear=True
    )
    run, _ = _sweeping(
        tmp_path, monkeypatch, account, {"arn": OTHER_ROLE, "exists": True}
    )
    run.phase_sweep()
    assert account.attempts == [OTHER_ROLE, ""] and account.updates == []
    (finding,) = run.ctx["findings"]
    assert f"still names {tmt.iam_role_name(SWEPT_ROLE)}" in finding
    assert f"value={OTHER_ROLE}" in finding


def test_a_start_role_of_unknown_existence_is_restored_not_cleared(
    tmp_path, monkeypatch
):
    account = _WritableAccount(SWEPT_ROLE)
    run, _ = _sweeping(
        tmp_path, monkeypatch, account, {"arn": OTHER_ROLE, "exists": None}
    )
    run.phase_sweep()
    assert account.updates == [OTHER_ROLE]
    assert run.ctx["findings"] == []


def test_a_start_recorded_after_upstreams_deploy_is_not_restored(tmp_path, monkeypatch):
    """A context from before the start was recorded at preflight records the
    run's own role, which the sweep then deletes: that says nothing about the
    Region before the run, so the setting is cleared."""
    account = _WritableAccount(SWEPT_ROLE)
    run, _ = _sweeping(
        tmp_path, monkeypatch, account, {"arn": SWEPT_ROLE, "exists": True}
    )
    run.phase_sweep()
    assert account.updates == [""]


@pytest.mark.parametrize(
    ("setting", "start"),
    [
        (OTHER_ROLE, {"arn": OTHER_ROLE, "exists": True}),  # not the run's role
        ("", {"arn": OTHER_ROLE, "exists": True}),
        (SWEPT_ROLE, None),  # a run from before the start was recorded
    ],
)
def test_the_sweep_leaves_a_setting_it_would_not_break_alone(
    tmp_path, monkeypatch, setting, start
):
    account = _WritableAccount(setting)
    run, _ = _sweeping(tmp_path, monkeypatch, account, start)
    run.phase_sweep()
    assert account.updates == []


def test_a_sweep_that_cannot_read_the_setting_reports_it_and_sweeps(
    tmp_path, monkeypatch
):
    account = _WritableAccount(RuntimeError("Throttling"))
    run, swept = _sweeping(
        tmp_path, monkeypatch, account, {"arn": OTHER_ROLE, "exists": True}
    )
    run.phase_sweep()
    (finding,) = run.ctx["findings"]
    assert "cannot read the API Gateway account settings" in finding
    assert swept == [tmt.iam_role_name(SWEPT_ROLE)]


# -- the mcp-datasets variant ----------------------------------------------------

_EXAMPLE_MAIN = """
resource "aws_s3_bucket" "input_bucket" {
  bucket = "x-{y}"
}

module "genai_idp_accelerator" {
  source = "../.."

  # A comment with a brace: {
  api = {
    enabled = true
    label   = "not a } brace"
    knowledge_base = {
      enabled = var.create_knowledge_base
    }
    enable_test_studio = var.enable_test_studio
  }

  rbac = var.rbac
}
"""


def test_the_variant_turns_mcp_on_and_the_base_run_keeps_it_off():
    base = tmt.upstream_tfvars("gitf2", "run1", "us-west-2")
    variant = tmt.upstream_tfvars(
        "gitf2", "run1", "us-west-2", tmt.MCP_DATASETS_VARIANT
    )
    assert "enable_mcp                  = false" in base
    assert "enable_mcp                  = true" in variant
    assert base.replace("= false\n", "") != variant.replace("= true\n", "")


def test_the_datasets_override_restates_the_api_argument_with_both_flags():
    text = tmt.datasets_override(_EXAMPLE_MAIN)
    assert text.count('module "genai_idp_accelerator" {') == 1
    # The example's own api expression is kept whole, with the two flags inside it.
    api = text.split("api = ", 1)[1]
    assert 'label   = "not a } brace"' in api
    assert "enable_test_studio = var.enable_test_studio" in api
    assert "enable_w2_dataset  = true" in api and "enable_fcc_dataset = true" in api
    # Nothing outside the api argument is restated (an override replaces whole
    # arguments, so restating rbac or source would be harmless but is not wanted).
    assert "rbac" not in text and "source" not in text
    # The braces balance: the override is one module block holding one object.
    body = text[text.index("module") :]
    assert tmt._block_end(body, body.index("{")) == len(body.rstrip())


@pytest.mark.parametrize(
    "main_tf, reason",
    [
        ('module "other" {\n  api = {}\n}\n', "no module"),
        ('module "genai_idp_accelerator" {\n  api = local.api\n}\n', "literal"),
        (
            'module "genai_idp_accelerator" {\n  api = {\n    enable_w2_dataset = true\n  }\n}\n',
            "already sets",
        ),
        ('module "genai_idp_accelerator" {\n  api = {\n', "unclosed"),
    ],
)
def test_the_datasets_override_refuses_a_layout_it_cannot_read(main_tf, reason):
    with pytest.raises(ValueError, match=reason):
        tmt.datasets_override(main_tf)


def _rc(address, tf_type, actions=("delete",)):
    return {
        "address": address,
        "type": tf_type,
        "mode": "managed",
        "change": {"actions": list(actions)},
    }


_MCP = tmt.FEATURE_DESTROY_TARGETS[0]


def test_the_guides_targeted_destroy_is_accepted():
    plan = {
        "resource_changes": [
            _rc(f"{_MCP}.aws_cloudformation_stack.agentcore_gateway[0]", "x")
            | {"type": "aws_cloudformation_stack"},
            _rc(
                f"{_MCP}.aws_cognito_resource_server.mcp[0]",
                "aws_cognito_resource_server",
            ),
            _rc(
                f"{_MCP}.aws_lambda_function.agentcore_mcp_handler[0]",
                "aws_lambda_function",
            ),
            _rc(
                f"{_MCP}.aws_cognito_user_pool_client.mcp_client[0]",
                "aws_cognito_user_pool_client",
            ),
            _rc(tmt.FEATURE_DESTROY_TARGETS[1], "aws_cloudformation_stack"),
            _rc(tmt.FEATURE_DESTROY_TARGETS[2], "aws_cloudformation_stack"),
            _rc(
                "module.x.aws_lambda_function.unrelated_dependent",
                "aws_lambda_function",
            ),
            _rc("data.aws_region.current", "aws_region", ("read",)) | {"mode": "data"},
            _rc("module.x.aws_s3_bucket.kept", "aws_s3_bucket", ("no-op",)),
        ]
    }
    assert tmt.feature_destroy_problems(plan) == []


@pytest.mark.parametrize(
    "change",
    [
        # Data the migration keeps.
        _rc("module.x.aws_s3_bucket.test_sets", "aws_s3_bucket"),
        _rc("module.x.aws_dynamodb_table.tracking", "aws_dynamodb_table"),
        _rc("aws_cognito_user_pool.user_pool", "aws_cognito_user_pool"),
        _rc("module.x.aws_cognito_user.admin", "aws_cognito_user"),
        # A setting of a kept bucket or table.
        _rc("module.x.aws_s3_bucket_policy.p", "aws_s3_bucket_policy"),
        _rc("module.x.aws_dynamodb_table_item.i", "aws_dynamodb_table_item"),
        # A stack the guide does not name, and a resource server outside MCP.
        _rc("module.x.aws_cloudformation_stack.other[0]", "aws_cloudformation_stack"),
        _rc("module.x.aws_cognito_resource_server.r", "aws_cognito_resource_server"),
        # Processing resources outside MCP, which the step runs beside: the same
        # rule remove-mcp applies (terraform_migrate.MCP_IN_FLIGHT_TYPES).
        _rc("module.x.aws_sqs_queue.document_queue", "aws_sqs_queue"),
        _rc("module.x.aws_sfn_state_machine.workflow", "aws_sfn_state_machine"),
        # Anything but a delete.
        _rc(tmt.FEATURE_DESTROY_TARGETS[1], "aws_cloudformation_stack", ("create",)),
        _rc(
            f"{_MCP}.aws_lambda_function.f", "aws_lambda_function", ("delete", "create")
        ),
    ],
)
def test_a_targeted_destroy_beyond_the_guide_is_refused(change):
    ok = _rc(tmt.FEATURE_DESTROY_TARGETS[1], "aws_cloudformation_stack")
    problems = tmt.feature_destroy_problems({"resource_changes": [ok, change]})
    assert len(problems) == 1 and problems[0].startswith(change["address"])


def test_a_targeted_destroy_that_deletes_nothing_is_refused():
    assert tmt.feature_destroy_problems({"resource_changes": []}) == [
        "the targeted destroy deletes nothing"
    ]


def test_the_dataset_keys_are_the_ones_both_deployers_write():
    """Read from this repository's deployers, which the new deployment runs: the
    verify phase's no-re-download check is about these keys."""
    for test_set, prefix in tmt.DATASETS:
        name = {"fake-w2": "w2", "realkie-fcc-verified": "fcc"}[test_set]
        source = (
            tmt.REPO_ROOT / "src" / "lambda" / f"{name}_dataset_deployer" / "index.py"
        ).read_text()
        assert re.search(
            rf"^TEST_SET_ID = ['\"]{re.escape(test_set)}['\"]", source, re.M
        )
        assert re.search(
            rf"^DATASET_PREFIX = ['\"]{re.escape(prefix)}['\"]", source, re.M
        )


def test_the_resource_server_identifier_is_the_modules():
    template = (tmt.REPO_ROOT / "template.yaml").read_text()
    block = template.split("  MCPResourceServer:\n", 1)[1].split("\n\n", 1)[0]
    assert f"Identifier: {tmt.MCP_RESOURCE_SERVER}" in block


def test_the_procedure_runs_before_plan_and_the_base_run_skips_it(tmp_path):
    assert tmt.PHASES.index("pre-plan-features") < tmt.PHASES.index("migrate-plan")
    assert tmt.PHASES.index("pre-plan-features") < tmt.PHASES.index("migrate-freeze")
    run = tmt.Run(_settings(tmp_path))
    assert run.phase_pre_plan_features() == "nothing to do for the base variant"
    findings = []
    assert run.verify_features(findings) == "" and findings == []


def test_a_resumed_run_of_another_variant_is_refused():
    recorded = {"oldName": "gitf2", "newName": "gitfnew2", "variant": "mcp-datasets"}
    assert tmt.stored_name_problems(recorded, "gitf2", "gitfnew2", None, "base")
    assert not tmt.stored_name_problems(
        recorded, "gitf2", "gitfnew2", None, "mcp-datasets"
    )
    # A run recorded before variants existed was the base one.
    old = {"oldName": "gitf2", "newName": "gitfnew2"}
    assert not tmt.stored_name_problems(old, "gitf2", "gitfnew2", None, "base")
    assert tmt.stored_name_problems(old, "gitf2", "gitfnew2", None, "mcp-datasets")
    # A fresh work directory has recorded nothing.
    assert not tmt.stored_name_problems({"runId": "x"}, "a", "b", None, "mcp-datasets")


def test_the_variant_is_a_flag_and_the_makefile_passes_it():
    argv = ["--old-name", "gitf2", "--new-name", "gitfnew2"]
    argv += ["--terraform-module-url", "https://example.com/m.zip"]
    argv += ["--terraform-bin", "/bin/true"]
    assert tmt.parse_args(argv).variant == "base"
    assert (
        tmt.parse_args(argv + ["--variant", "mcp-datasets"]).variant == "mcp-datasets"
    )
    makefile = (tmt.REPO_ROOT / "Makefile").read_text()
    assert (
        "$(if $(VARIANT),--variant $(VARIANT),)"
        in makefile.split("_TFMIG_ARGS =", 1)[1].split("\n\n", 1)[0]
    )


class _Gateways(_FakeClients):
    def __init__(self):
        super().__init__()
        self.gateways = [
            {"gatewayId": "g1", "name": "gitf2-abc-api-analytics-gateway"},
            {"gatewayId": "g2", "name": "gitfnew2-analytics-gateway"},
            {"gatewayId": "g3", "name": "someone-analytics-gateway"},
        ]

    def get_paginator(self, name):
        if name == "list_gateways":
            return _Pages("items", self.gateways)
        if name == "list_gateway_targets":
            return _Pages("items", [{"targetId": "t"}])
        return super().get_paginator(name)

    def list_buckets(self):
        return {"Buckets": []}

    def delete_gateway_target(self, gatewayIdentifier, targetId):
        self.deleted.append(f"{gatewayIdentifier}/{targetId}")

    def delete_gateway(self, gatewayIdentifier):
        self.deleted.append(gatewayIdentifier)


def test_the_variants_sweep_deletes_only_the_runs_gateways(tmp_path, monkeypatch):
    run = tmt.Run(_settings(tmp_path, variant=tmt.MCP_DATASETS_VARIANT))
    fake = _Gateways()
    monkeypatch.setattr(run, "boto", fake)
    deleted, errors = tmt.Sweeper(run, {}).sweep()
    assert errors == []
    assert fake.deleted == ["g1/t", "g1", "g2/t", "g2"]
    # The base variant never lists gateways.
    base = tmt.Run(_settings(tmp_path / "b"))
    monkeypatch.setattr(base, "boto", fake)
    assert tmt.Sweeper(base, {})._gateways() == []


class _Stop(Exception):
    pass


@pytest.mark.parametrize(
    "variant, boundary, expected",
    [
        ("base", None, None),
        ("mcp-datasets", None, "EnableMCP=true"),
        ("base", "arn:b", "PermissionsBoundaryArn=arn:b"),
        ("mcp-datasets", "arn:b", "PermissionsBoundaryArn=arn:b,EnableMCP=true"),
    ],
)
def test_the_plan_phase_passes_the_variants_parameters(
    tmp_path, monkeypatch, variant, boundary, expected
):
    run = tmt.Run(
        _settings(tmp_path, variant=variant, upstream_permissions_boundary_arn=boundary)
    )
    seen = {}
    monkeypatch.setattr(run, "terraform_capture", lambda *a: "{}")
    monkeypatch.setattr(run, "secrets", lambda: {"users": [{"username": "u"}]})

    def migrate(phase, *args):
        seen["args"] = list(args)
        raise _Stop

    monkeypatch.setattr(run, "migrate", migrate)
    with pytest.raises(_Stop):
        run.phase_migrate_plan()
    args = seen["args"]
    if expected is None:
        assert "--parameters" not in args
    else:
        assert args[args.index("--parameters") + 1] == expected


def test_the_variants_preflight_needs_pip3(tmp_path, monkeypatch):
    run = tmt.Run(_settings(tmp_path, variant=tmt.MCP_DATASETS_VARIANT))
    monkeypatch.setattr(run, "identity_problems", lambda: [])
    monkeypatch.setattr(tmt.shutil, "which", lambda name: None)
    with pytest.raises(tmt.PhaseFailed, match="pip3"):
        run.phase_preflight()


class _Control:
    class exceptions:
        class ValidationException(Exception):
            pass

    def __init__(self, busy):
        self.busy, self.calls = busy, 0

    def get_paginator(self, name):
        return _Pages("items", [])

    def delete_gateway(self, gatewayIdentifier):
        self.calls += 1
        if self.calls <= self.busy:
            raise self.exceptions.ValidationException("targets still deleting")


def test_a_gateway_delete_retries_while_its_targets_go_and_then_gives_up(monkeypatch):
    monkeypatch.setattr(tmt.time, "sleep", lambda s: None)
    control = _Control(busy=2)
    tmt.delete_gateway(control, "g", timeout=60)
    assert control.calls == 3
    with pytest.raises(_Control.exceptions.ValidationException):
        tmt.delete_gateway(_Control(busy=10**6), "g", timeout=0)


# -- the variant's phase bodies -------------------------------------------------

_GATEWAY_STACK = f"{_MCP}.aws_cloudformation_stack.agentcore_gateway[0]"


def _feature_state(with_datasets=False, env=None):
    def resource(module, rtype, name, attrs):
        return {
            "mode": "managed",
            "module": module,
            "type": rtype,
            "name": name,
            "instances": [{"index_key": 0, "attributes": attrs}],
        }

    api = f"{tmt.UPSTREAM_MODULE_CALL}.module.processing_environment_api[0]"
    resources = [
        resource(
            _MCP,
            "aws_cloudformation_stack",
            "agentcore_gateway",
            {"id": "arn:gw-stack", "name": "gw", "outputs": {"GatewayId": "gw-1"}},
        )
    ]
    if with_datasets:
        for name in ("w2_dataset", "fcc_dataset"):
            resource_ = resource(
                api,
                "aws_cloudformation_stack",
                name,
                {"id": f"arn:{name}", "name": name},
            )
            resources.append(resource_)
        resources.append(
            resource(
                api,
                "aws_lambda_function",
                "w2_dataset_deployer",
                {
                    "environment": [
                        {
                            "variables": env
                            or {"TEST_SET_BUCKET": "tsb", "TRACKING_TABLE": "tt"}
                        }
                    ]
                },
            )
        )
    return {"resources": resources}


class _NotFound(Exception):
    pass


class _FeatureClients:
    """Cognito, CloudFormation and AgentCore, as the phase reads them."""

    class exceptions:
        ResourceNotFoundException = _NotFound

    def __init__(self, gateway_left=False, server_left=False, gateways=1):
        self.gateway_left, self.server_left = gateway_left, server_left
        self.server_reads, self.gateways = 0, gateways

    def __call__(self, service):
        return self

    def describe_resource_server(self, UserPoolId, Identifier):
        self.server_reads += 1
        if self.server_reads > 1 and not self.server_left:
            raise _NotFound(Identifier)
        return {}

    def describe_stacks(self, StackName):
        raise _stack_missing(StackName)

    def get_gateway(self, gatewayIdentifier):
        if not self.gateway_left:
            raise _NotFound("ResourceNotFoundException")
        return {}

    def get_paginator(self, name):
        items = [{"name": "gitfnew2-analytics-gateway"}] * self.gateways
        return _Pages("items", items)


def _feature_run(tmp_path, monkeypatch, plan, variant="mcp", clients=None, **kw):
    run = tmt.Run(_settings(tmp_path, variant=variant))
    run.ctx["old"] = {"user_pool_id": "pool-1"}
    states = [_feature_state(variant == "mcp-datasets", **kw), {"resources": []}]
    calls = []
    monkeypatch.setattr(run, "old_state", lambda: states[0] if not calls else states[1])
    monkeypatch.setattr(run, "terraform", lambda d, *args, log: calls.append(args[0]))
    monkeypatch.setattr(run, "terraform_capture", lambda *a: json.dumps(plan))
    monkeypatch.setattr(run, "boto", clients or _FeatureClients())
    return run, calls


_CLEAN = {"resource_changes": [_rc(_GATEWAY_STACK, "aws_cloudformation_stack")]}


def test_the_mcp_procedure_applies_a_clean_targeted_destroy(tmp_path, monkeypatch):
    run, calls = _feature_run(tmp_path, monkeypatch, _CLEAN)
    assert "gateway" in run.phase_pre_plan_features()
    assert calls == ["plan", "apply"]


def test_a_targeted_destroy_beyond_the_guide_is_never_applied(tmp_path, monkeypatch):
    plan = {
        "resource_changes": _CLEAN["resource_changes"]
        + [_rc("module.x.aws_s3_bucket.input", "aws_s3_bucket")]
    }
    run, calls = _feature_run(tmp_path, monkeypatch, plan)
    with pytest.raises(tmt.PhaseFailed, match="beyond what the guide allows"):
        run.phase_pre_plan_features()
    assert calls == ["plan"]


@pytest.mark.parametrize(
    "clients, finding",
    [
        (_FeatureClients(gateway_left=True), "gateway gw-1 still exists"),
        (_FeatureClients(server_left=True), "still in the pool"),
    ],
)
def test_what_the_destroy_left_behind_is_a_finding(
    tmp_path, monkeypatch, clients, finding
):
    run, _ = _feature_run(tmp_path, monkeypatch, _CLEAN, clients=clients)
    with pytest.raises(tmt.PhaseFailed, match=finding):
        run.phase_pre_plan_features()


def test_an_old_state_without_the_variants_stacks_is_refused(tmp_path, monkeypatch):
    run, calls = _feature_run(tmp_path, monkeypatch, _CLEAN, variant="mcp-datasets")
    monkeypatch.setattr(run, "old_state", lambda: _feature_state(False))
    with pytest.raises(tmt.PhaseFailed, match="not the ones the variant"):
        run.phase_pre_plan_features()
    assert calls == []


def _snapshot(record=True, objects=True, version="1.0", lm="t0"):
    return {
        t: {
            "record": {"datasetVersion": version} if record else None,
            "objects": {f"{p}input/a.png": ["e", lm]} if objects else {},
        }
        for t, p in tmt.DATASETS
    }


def test_datasets_that_never_deployed_stop_the_procedure_before_any_destroy(
    tmp_path, monkeypatch
):
    run, calls = _feature_run(tmp_path, monkeypatch, _CLEAN, variant="mcp-datasets")
    monkeypatch.setattr(run, "dataset_snapshot", lambda b, t: _snapshot(objects=False))
    with pytest.raises(tmt.PhaseFailed, match="did not deploy"):
        run.phase_pre_plan_features()
    assert calls == []


@pytest.mark.parametrize(
    "env",
    [
        {"TEST_SET_BUCKET": "tsb", "TRACKING_TABLE": "tt"},
        {"TESTSET_BUCKET": "tsb", "TRACKING_TABLE": "tt"},
    ],
)
def test_the_dataset_location_is_read_under_either_bucket_name(tmp_path, env):
    run = tmt.Run(_settings(tmp_path))
    insts = tmt.state_instances(_feature_state(True, env=env))
    assert run.dataset_location(insts) == ("tsb", "tt")
    with pytest.raises(tmt.PhaseFailed, match="names no test-set bucket"):
        run.dataset_location(tmt.state_instances(_feature_state(True, env={"X": "y"})))


@pytest.mark.parametrize("gateways, ok", [(1, True), (0, False), (2, False)])
def test_verify_wants_exactly_one_new_gateway(tmp_path, monkeypatch, gateways, ok):
    run = tmt.Run(_settings(tmp_path, variant="mcp"))
    monkeypatch.setattr(run, "boto", _FeatureClients(gateways=gateways))
    findings = []
    run.verify_features(findings)
    assert (findings == []) is ok


@pytest.mark.parametrize(
    "after, finding",
    [
        (_snapshot(), None),
        (_snapshot(lm="t1"), "1 rewritten"),
        (_snapshot(objects=False), "1 objects missing"),
        (_snapshot(version="2.0"), "version changed"),
        (_snapshot(record=False), "record is gone"),
    ],
)
def test_verify_wants_the_datasets_kept_without_a_download(
    tmp_path, monkeypatch, after, finding
):
    run = tmt.Run(_settings(tmp_path, variant="mcp-datasets"))
    monkeypatch.setattr(run, "boto", _FeatureClients())
    (tmp_path / "datasets-before.json").write_text(json.dumps(_snapshot()))
    run.ctx["datasets"] = {"bucket": "tsb", "table": "tt"}
    monkeypatch.setattr(run, "dataset_snapshot", lambda b, t: after)
    findings = []
    run.verify_features(findings)
    if finding is None:
        assert findings == []
    else:
        assert any(finding in f for f in findings), findings


def test_verify_calls_the_variants_checks():
    import ast
    import inspect
    import textwrap

    tree = ast.parse(textwrap.dedent(inspect.getsource(tmt.Run.phase_verify)))
    called = {
        n.func.attr
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
    }
    assert "verify_features" in called


@pytest.mark.parametrize("variant, written", [("mcp", False), ("mcp-datasets", True)])
def test_only_the_datasets_variant_writes_the_override(tmp_path, variant, written):
    run = tmt.Run(_settings(tmp_path, variant=variant))
    run.old_dir.mkdir(parents=True)
    (run.old_dir / "main.tf").write_text(_EXAMPLE_MAIN)
    run.prepare_old_root()
    override = run.old_dir / tmt.DATASETS_OVERRIDE_FILE
    assert override.exists() is written
    if written:
        assert "enable_w2_dataset  = true" in override.read_text()
    assert ("enable_mcp                  = true") in (
        run.old_dir / "terraform.tfvars"
    ).read_text()


def test_the_destroy_targets_only_what_the_variant_deployed(tmp_path, monkeypatch):
    seen = []
    run, calls = _feature_run(tmp_path, monkeypatch, _CLEAN)

    def terraform(d, *args, log):
        calls.append(args[0])
        seen.append(args)

    monkeypatch.setattr(run, "terraform", terraform)
    run.phase_pre_plan_features()
    assert [a for a in seen[0] if a.startswith("-target=")] == [f"-target={_MCP}"]


def test_a_dataset_changed_by_the_destroy_is_a_finding(tmp_path, monkeypatch):
    plan = {
        "resource_changes": [
            _rc(_GATEWAY_STACK, "aws_cloudformation_stack"),
            _rc(tmt.FEATURE_DESTROY_TARGETS[1], "aws_cloudformation_stack"),
            _rc(tmt.FEATURE_DESTROY_TARGETS[2], "aws_cloudformation_stack"),
        ]
    }
    run, _ = _feature_run(tmp_path, monkeypatch, plan, variant="mcp-datasets")
    snaps = [_snapshot(), _snapshot(objects=False)]
    monkeypatch.setattr(run, "dataset_snapshot", lambda b, t: snaps.pop(0))
    with pytest.raises(tmt.PhaseFailed, match="dataset fake-w2 changed"):
        run.phase_pre_plan_features()
    # Unchanged datasets pass.
    run, _ = _feature_run(tmp_path / "b", monkeypatch, plan, variant="mcp-datasets")
    monkeypatch.setattr(run, "dataset_snapshot", lambda b, t: _snapshot())
    assert "datasets unchanged" in run.phase_pre_plan_features()


# ---------------------------------------------------------------------------
# A throttled listing is retried, not read as a leftover or a failed sweep
# ---------------------------------------------------------------------------


def _throttle(code="ThrottlingException"):
    from botocore.exceptions import ClientError

    return ClientError({"Error": {"Code": code, "Message": "Rate exceeded"}}, "Op")


def test_retry_throttled_backs_off_then_returns():
    sleeps, calls = [], []

    def flaky():
        calls.append(1)
        if len(calls) < 4:
            raise _throttle()
        return "ok"

    assert tmt.retry_throttled(flaky, sleep=sleeps.append) == "ok"
    assert sleeps == [2.0, 4.0, 8.0]


def test_retry_throttled_raises_other_errors_at_once_and_a_lasting_throttle():
    from botocore.exceptions import ClientError

    sleeps = []

    def denied():
        raise ClientError({"Error": {"Code": "AccessDenied"}}, "Op")

    with pytest.raises(ClientError):
        tmt.retry_throttled(denied, sleep=sleeps.append)
    assert sleeps == []
    with pytest.raises(ClientError):
        tmt.retry_throttled(
            lambda: (_ for _ in ()).throw(_throttle()), attempts=3, sleep=sleeps.append
        )
    assert len(sleeps) == 2


def test_the_inventory_rides_out_a_throttled_log_group_listing(tmp_path, monkeypatch):
    monkeypatch.setattr(tmt.time, "sleep", lambda s: None)
    for name in (
        "_stacks",
        "_buckets",
        "_tables",
        "_pools",
        "_roles",
        "_keys",
        "_bda",
        "_gateways",
        "_enis",
    ):
        monkeypatch.setattr(tmt.Sweeper, name, lambda self: [])
    attempts = []

    def log_groups(self):
        attempts.append(1)
        if len(attempts) < 3:
            raise _throttle()
        return ["/aws/lambda/left"]

    monkeypatch.setattr(tmt.Sweeper, "_log_groups", log_groups)
    sweeper = tmt.Sweeper(tmt.Run(_settings(tmp_path)), {})
    assert sweeper.inventory() == ["log group /aws/lambda/left"]
    assert len(attempts) == 3


class _ThrottledLogs(_FakeClients):
    """A sweep whose log-group listing is throttled, as in the weekly run."""

    def get_paginator(self, name):
        if name == "describe_log_groups":
            raise _throttle()
        return super().get_paginator(name)


def test_a_failed_listing_does_not_end_the_sweep(tmp_path, monkeypatch):
    """Measured in a weekly run: a throttled log-group listing raised out of the
    sweep, so the retained buckets after it were never deleted. The throttle here
    outlasts every retry, which is the case the retries cannot absorb."""
    monkeypatch.setattr(tmt.time, "sleep", lambda s: None)
    run = tmt.Run(_settings(tmp_path))
    fake = _ThrottledLogs()
    monkeypatch.setattr(run, "boto", fake)
    deleted, errors = tmt.Sweeper(run, {}).sweep()
    assert fake.deleted == ["gitf2-input-x"]
    assert deleted == ["bucket gitf2-input-x"]
    assert len(errors) == 1 and errors[0].startswith("cannot list log groups:")


def test_an_unlistable_kind_is_a_leftover_not_a_crash(tmp_path, monkeypatch):
    monkeypatch.setattr(tmt.time, "sleep", lambda s: None)
    run = tmt.Run(_settings(tmp_path))
    monkeypatch.setattr(run, "boto", _ThrottledLogs())
    left = tmt.Sweeper(run, {}).inventory()
    assert "bucket gitf2-input-x" in left
    assert any(x.startswith("log groups (cannot list:") for x in left)


class _CountingLogs(_FakeClients):
    def __init__(self):
        super().__init__()
        self.described = []

    def describe_log_groups(self, logGroupNamePrefix):
        self.described.append(logGroupNamePrefix)
        return {"logGroups": [{"logGroupName": logGroupNamePrefix}]}


def test_only_recorded_log_groups_outside_the_prefixes_are_described(
    tmp_path, monkeypatch
):
    run = tmt.Run(_settings(tmp_path))
    fake = _CountingLogs()
    monkeypatch.setattr(run, "boto", fake)
    old, new = run.s.old_name, run.s.new_name
    recorded = [f"/aws/lambda/{old}-a", f"/{new}/lambda/B", "/upstream/odd-name"]
    found = tmt.Sweeper(run, {"log_groups": recorded})._log_groups()
    assert fake.described == ["/upstream/odd-name"]
    assert found == ["/upstream/odd-name"]


class _ScanningLogs(_CountingLogs):
    """The prefix scan returns every name the run's prefixes cover."""

    def __init__(self, existing):
        super().__init__()
        self.existing = existing

    def get_paginator(self, name):
        if name != "describe_log_groups":
            return super().get_paginator(name)
        existing = self.existing

        class _ByPrefix:
            def paginate(self, logGroupNamePrefix):
                return [
                    {
                        "logGroups": [
                            {"logGroupName": n}
                            for n in existing
                            if n.startswith(logGroupNamePrefix)
                        ]
                    }
                ]

        return _ByPrefix()


def test_a_recorded_log_group_under_a_prefix_is_still_found_without_a_describe(
    tmp_path, monkeypatch
):
    """The skip is safe only because the prefix scan finds the same name: a
    recorded group under a prefix must still be returned, from the scan."""
    run = tmt.Run(_settings(tmp_path))
    old = run.s.old_name
    recorded = [f"/aws/lambda/{old}-a"]
    fake = _ScanningLogs(existing=recorded)
    monkeypatch.setattr(run, "boto", fake)
    found = tmt.Sweeper(run, {"log_groups": recorded})._log_groups()
    assert fake.described == []
    assert found == recorded


@pytest.mark.parametrize(
    "error, absent",
    [
        (lambda: _stack_missing("x"), True),
        (lambda: _throttle(), False),
        (lambda: _throttle("AccessDenied"), False),
    ],
)
def test_a_stack_probe_reads_only_not_found_as_absent(
    tmp_path, monkeypatch, error, absent
):
    """A throttled or denied describe once read as "no stack", so preflight
    passed with a stack carrying the run's name still standing."""
    monkeypatch.setattr(tmt.time, "sleep", lambda s: None)
    run = tmt.Run(_settings(tmp_path))
    fake = _FakeClients()

    def describe_stacks(StackName):
        raise error()

    fake.describe_stacks = describe_stacks
    monkeypatch.setattr(run, "boto", fake)
    left = tmt.Sweeper(run, {}).inventory()
    unlisted = [x for x in left if x.startswith("stacks (cannot list:")]
    assert (unlisted == []) is absent


def test_a_kms_probe_reads_only_not_found_as_absent(tmp_path, monkeypatch):
    from botocore.exceptions import ClientError

    monkeypatch.setattr(tmt.time, "sleep", lambda s: None)
    run = tmt.Run(_settings(tmp_path))
    fake = _FakeClients()
    calls = {"code": "NotFoundException"}

    def describe_key(KeyId):
        raise ClientError({"Error": {"Code": calls["code"]}}, "DescribeKey")

    fake.describe_key = describe_key
    monkeypatch.setattr(run, "boto", fake)
    sweeper = tmt.Sweeper(run, {"kms_keys": ["k1"]})
    assert sweeper._keys() == []
    calls["code"] = "AccessDeniedException"
    with pytest.raises(ClientError):
        sweeper._keys()


# -- what the run's resources leave behind -------------------------------------

#: The live run's names (2026-12-09): the leftover check reported nothing while
#: five resources the upstream deployment created stood, none of them in a state
#: by that name and none under either name prefix.
LIVE_OLD, LIVE_NEW = "tfm1209o", "tfm1209n"
CRAWLER_ROLE = "tfm1209o-99fhfovn-reporting-crawler-role-c2n56oy8"
CRAWLER_SECURITY = (
    "tfm1209o-99fhfovn-reporting-document-sections-crawler-security-c2n56oy8"
)
NEW_CRAWLER_ROLE = "tfm1209n-DocumentSectionsCrawlerRole-9f5ab699"
NEW_CRAWLER_SECURITY = "tfm1209n-document-sections-crawler-security-config-v2"


def _tf_resource(tf_type, name, attrs, module="", mode="managed", provider="aws"):
    """One resource as ``terraform state pull`` writes it (format version 4)."""
    out = {
        "mode": mode,
        "type": tf_type,
        "name": name,
        "provider": f'provider["registry.terraform.io/hashicorp/{provider}"]',
        "instances": [
            {
                "schema_version": 0,
                "attributes": attrs,
                "sensitive_attributes": [],
                "dependencies": [],
            }
        ],
    }
    if module:
        out["module"] = module
    return out


def _tf_state(resources):
    return {
        "version": 4,
        "terraform_version": "1.17.1",
        "serial": 1,
        "lineage": "00000000-0000-0000-0000-000000000000",
        "outputs": {},
        "resources": resources,
        "check_results": None,
    }


def _upstream_state():
    """The resource shapes of the live run's old (upstream) state, read from that
    run's recorded ``old-before.tfstate``: the attribute names and values each
    derivation reads, plus decoys a derivation must not follow."""
    api = "module.genai_idp_accelerator.module.processing_environment_api[0]"
    reporting = "module.genai_idp_accelerator.module.reporting[0]"
    return _tf_state(
        [
            # Upstream names some Lambdas <Name>-<suffix>, outside both prefixes.
            _tf_resource(
                "aws_lambda_function",
                "configuration_resolver",
                {
                    "function_name": "ConfigurationResolver-bc6zs6hm",
                    "id": "ConfigurationResolver-bc6zs6hm",
                    "logging_config": [
                        {"log_group": "/aws/lambda/ConfigurationResolver-bc6zs6hm"}
                    ],
                },
                module=api,
            ),
            _tf_resource(
                "aws_lambda_function",
                "copy_to_baseline_resolver",
                {
                    "function_name": "CopyToBaselineResolver-bc6zs6hm",
                    "id": "CopyToBaselineResolver-bc6zs6hm",
                },
                module=api,
            ),
            # Under the old prefix: the prefix scan already finds its group.
            _tf_resource(
                "aws_lambda_function",
                "abort_workflow",
                {"function_name": "tfm1209o-99fhfovn-api-abort-workflow"},
                module=api,
            ),
            # A data source names something the state did not create.
            _tf_resource(
                "aws_lambda_function",
                "shared",
                {"function_name": "SharedFunction"},
                mode="data",
            ),
            # A function configured to log into a shared group: only its own
            # default group is derived, never the configured one.
            _tf_resource(
                "aws_lambda_function",
                "logs_elsewhere",
                {
                    "function_name": "LogsElsewhere-bc6zs6hm",
                    "logging_config": [{"log_group": "/shared/application"}],
                },
                module=api,
            ),
            _tf_resource(
                "aws_api_gateway_rest_api",
                "http_api",
                {"id": "mnahv65yji", "name": "tfm1209o-99fhfovn-api-api"},
                module=api,
            ),
            _tf_resource(
                "aws_api_gateway_stage",
                "api",
                {
                    "id": "ags-mnahv65yji-api",
                    "rest_api_id": "mnahv65yji",
                    "stage_name": "api",
                },
                module=api,
            ),
            # A stage of a REST API this state does not manage.
            _tf_resource(
                "aws_api_gateway_stage",
                "foreign",
                {"rest_api_id": "zzzzzzzzzz", "stage_name": "prod"},
                module=api,
            ),
            _tf_resource(
                "aws_api_gateway_deployment",
                "http_api",
                {"rest_api_id": "mnahv65yji", "stage_name": None},
                module=api,
            ),
            _tf_resource(
                "aws_iam_role",
                "document_sections_crawler_role",
                {"name": CRAWLER_ROLE, "path": "/"},
                module=reporting,
            ),
            _tf_resource(
                "aws_glue_security_configuration",
                "document_sections_crawler_security",
                {"name": CRAWLER_SECURITY},
                module=reporting,
            ),
            _tf_resource(
                "aws_glue_crawler",
                "document_sections_crawler",
                {
                    "name": "tfm1209o-99fhfovn-reporting-document-sections-crawler",
                    "role": CRAWLER_ROLE,
                    "security_configuration": CRAWLER_SECURITY,
                },
                module=reporting,
            ),
            # No security configuration: Glue writes to the Region's shared
            # /aws-glue/crawlers, which must never be derived.
            _tf_resource(
                "aws_glue_crawler",
                "plain",
                {"name": "plain-crawler", "role": CRAWLER_ROLE},
                module=reporting,
            ),
            # A role this state does not manage.
            _tf_resource(
                "aws_glue_crawler",
                "foreign_role",
                {
                    "name": "foreign-role-crawler",
                    "role": "arn:aws:iam::000000000000:role/SharedGlueRole",
                    "security_configuration": CRAWLER_SECURITY,
                },
                module=reporting,
            ),
            _tf_resource(
                "aws_kms_alias",
                "encryption_key",
                {
                    "id": "alias/idp-unified-mgrl2kr0",
                    "name": "alias/idp-unified-mgrl2kr0",
                    "target_key_id": "5c22615f-3f61-4aeb-84bf-4c41b41549cc",
                },
            ),
            _tf_resource(
                "aws_kms_alias",
                "shared",
                {"name": "alias/shared-team-key"},
                mode="data",
            ),
        ]
    )


def _module_state():
    """The live run's new state (this repository's module, ``awscc`` types)."""
    return _tf_state(
        [
            _tf_resource(
                "aws_lambda_function",
                "multi_doc_prepare",
                {"function_name": "GENAIIDP-tfm1209n-MultiDocPrepare"},
            ),
            _tf_resource(
                "awscc_apigateway_rest_api",
                "http_api",
                {"id": "41tvjkdr64", "rest_api_id": "41tvjkdr64"},
                provider="awscc",
            ),
            _tf_resource(
                "awscc_apigateway_stage",
                "http_api_stage",
                {
                    "id": "41tvjkdr64|api",
                    "rest_api_id": "41tvjkdr64",
                    "stage_name": "api",
                },
                provider="awscc",
            ),
            _tf_resource("aws_iam_role", "crawler_role", {"name": NEW_CRAWLER_ROLE}),
            _tf_resource(
                "awscc_glue_security_configuration",
                "document_sections_crawler_security_configuration_v2",
                {"id": NEW_CRAWLER_SECURITY, "name": NEW_CRAWLER_SECURITY},
                provider="awscc",
            ),
            _tf_resource(
                "awscc_glue_crawler",
                "document_sections_crawler",
                {
                    "name": "tfm1209n-document-sections-crawler",
                    "role": NEW_CRAWLER_ROLE,
                    "crawler_security_configuration": NEW_CRAWLER_SECURITY,
                },
                provider="awscc",
            ),
            _tf_resource(
                "awscc_kms_alias",
                "customer_managed_encryption_key_alias",
                {
                    "id": "alias/tfm1209n-customer-encryption-key",
                    "alias_name": "alias/tfm1209n-customer-encryption-key",
                },
                provider="awscc",
            ),
        ]
    )


#: What each state's resources leave behind, written out from the live run's
#: listing rather than computed.
UPSTREAM_IMPLIED = [
    f"/aws-glue/crawlers-role/{CRAWLER_ROLE}-{CRAWLER_SECURITY}",
    "/aws/lambda/ConfigurationResolver-bc6zs6hm",
    "/aws/lambda/CopyToBaselineResolver-bc6zs6hm",
    "/aws/lambda/LogsElsewhere-bc6zs6hm",
    "/aws/lambda/tfm1209o-99fhfovn-api-abort-workflow",
    "API-Gateway-Execution-Logs_mnahv65yji/api",
]
MODULE_IMPLIED = [
    f"/aws-glue/crawlers-role/{NEW_CRAWLER_ROLE}-{NEW_CRAWLER_SECURITY}",
    "/aws/lambda/GENAIIDP-tfm1209n-MultiDocPrepare",
    "API-Gateway-Execution-Logs_41tvjkdr64/api",
]
RUN_ALIASES = ["alias/idp-unified-mgrl2kr0", "alias/tfm1209n-customer-encryption-key"]

#: Standing in the account beside the run's leftovers, and not the run's: each is
#: what one of the derivations above would reach if it followed a decoy.
NOT_THE_RUNS_LOG_GROUPS = [
    "/aws-glue/crawlers",
    "/aws-glue/crawlers-role/SharedGlueRole-" + CRAWLER_SECURITY,
    "/aws/lambda/SharedFunction",
    "/aws/lambda/ConfigurationResolver-otherrun",
    "/shared/application",
    "API-Gateway-Execution-Logs_zzzzzzzzzz/prod",
    "API-Gateway-Execution-Logs_mnahv65yji/prod",
]
NOT_THE_RUNS_ALIASES = ["alias/shared-team-key", "alias/idp-unified-otherrun"]


def test_the_upstream_state_implies_exactly_its_runtime_log_groups():
    assert tmt.implied_log_groups(_upstream_state()) == UPSTREAM_IMPLIED


def test_the_module_state_implies_exactly_its_runtime_log_groups():
    assert tmt.implied_log_groups(_module_state()) == MODULE_IMPLIED


def test_a_resource_missing_its_name_has_no_implied_log_group():
    """A REST API without an id, a stage without one, a role without a name and a
    crawler without a role must not pair up through the empty string."""
    state = _tf_state(
        [
            _tf_resource("aws_api_gateway_rest_api", "a", {"id": ""}),
            _tf_resource(
                "aws_api_gateway_stage", "s", {"rest_api_id": "", "stage_name": "api"}
            ),
            _tf_resource("aws_iam_role", "r", {"name": ""}),
            _tf_resource("aws_glue_security_configuration", "c", {"name": "conf"}),
            _tf_resource(
                "aws_glue_crawler", "g", {"role": "", "security_configuration": "conf"}
            ),
            _tf_resource("aws_lambda_function", "f", {"function_name": ""}),
        ]
    )
    assert tmt.implied_log_groups(state) == []


def test_physical_names_record_the_implied_log_groups_and_the_aliases():
    names = tmt.merge_names(
        tmt.physical_names(_upstream_state()), tmt.physical_names(_module_state())
    )
    assert names["log_groups"] == sorted(UPSTREAM_IMPLIED + MODULE_IMPLIED)
    assert names["kms_aliases"] == RUN_ALIASES


class _LeftAccount:
    """An account holding the live run's five leftovers, the module's own, and
    resources of the same kinds that are not the run's. Records every delete."""

    def __init__(self, log_groups, aliases):
        self.log_groups = set(log_groups)
        self.aliases = set(aliases)
        self.deleted = []

    def __call__(self, service):
        return self

    def list_buckets(self):
        return {"Buckets": []}

    def get_paginator(self, name):
        if name == "describe_log_groups":
            groups = self.log_groups

            class _ByPrefix:
                def paginate(self, logGroupNamePrefix):
                    return [
                        {
                            "logGroups": [
                                {"logGroupName": n}
                                for n in sorted(groups)
                                if n.startswith(logGroupNamePrefix)
                            ]
                        }
                    ]

            return _ByPrefix()
        return {
            "list_tables": _Pages("TableNames", []),
            "list_user_pools": _Pages("UserPools", []),
            "list_roles": _Pages("Roles", []),
        }[name]

    def describe_log_groups(self, logGroupNamePrefix):
        return {
            "logGroups": [
                {"logGroupName": n}
                for n in sorted(self.log_groups)
                if n.startswith(logGroupNamePrefix)
            ]
        }

    def describe_key(self, KeyId):
        from botocore.exceptions import ClientError

        if KeyId in self.aliases:
            return {"KeyMetadata": {"KeyId": "k", "KeyState": "PendingDeletion"}}
        raise ClientError({"Error": {"Code": "NotFoundException"}}, "DescribeKey")

    def describe_stacks(self, StackName):
        raise _stack_missing(StackName)

    def describe_network_interfaces(self, **kwargs):
        return {"NetworkInterfaces": []}

    def delete_log_group(self, logGroupName):
        self.deleted.append(("log group", logGroupName))
        self.log_groups.discard(logGroupName)

    def delete_alias(self, AliasName):
        self.deleted.append(("kms alias", AliasName))
        self.aliases.discard(AliasName)


def _left_run(tmp_path, monkeypatch):
    run = tmt.Run(_settings(tmp_path, old_name=LIVE_OLD, new_name=LIVE_NEW))
    account = _LeftAccount(
        UPSTREAM_IMPLIED + MODULE_IMPLIED + NOT_THE_RUNS_LOG_GROUPS,
        RUN_ALIASES + NOT_THE_RUNS_ALIASES,
    )
    monkeypatch.setattr(run, "boto", account)
    run.ctx["oldNames"] = tmt.physical_names(_upstream_state())
    run.ctx["newNames"] = tmt.physical_names(_module_state())
    return run, account


def _recorded(run):
    return tmt.merge_names(run.ctx["oldNames"], run.ctx["newNames"])


def test_the_leftover_listing_is_exactly_the_runs_leftovers(tmp_path, monkeypatch):
    run, _ = _left_run(tmp_path, monkeypatch)
    left = tmt.Sweeper(run, _recorded(run)).inventory()
    assert sorted(left) == sorted(
        [f"log group {n}" for n in UPSTREAM_IMPLIED + MODULE_IMPLIED]
        + [f"kms alias {a}" for a in RUN_ALIASES]
    )


def test_the_sweep_deletes_exactly_the_runs_leftovers(tmp_path, monkeypatch):
    run, account = _left_run(tmp_path, monkeypatch)
    deleted, errors = tmt.Sweeper(run, _recorded(run)).sweep()
    assert errors == []
    assert sorted(account.deleted) == sorted(
        [("log group", n) for n in UPSTREAM_IMPLIED + MODULE_IMPLIED]
        + [("kms alias", a) for a in RUN_ALIASES]
    )
    # What is left is exactly what was never the run's.
    assert account.log_groups == set(NOT_THE_RUNS_LOG_GROUPS)
    assert account.aliases == set(NOT_THE_RUNS_ALIASES)


def test_every_sweep_target_is_recorded_or_under_a_prefix(tmp_path, monkeypatch):
    """The safety rule itself, over every delete the sweep made: each name is in
    one of the run's recorded states or starts with one of its exact prefixes."""
    run, account = _left_run(tmp_path, monkeypatch)
    recorded = _recorded(run)
    tmt.Sweeper(run, recorded).sweep()
    kinds = {"log group": "log_groups", "kms alias": "kms_aliases"}
    assert account.deleted
    for kind, name in account.deleted:
        assert tmt.owned_name(name, LIVE_OLD, LIVE_NEW, recorded[kinds[kind]]), name


def test_with_nothing_recorded_no_runtime_name_is_selected(tmp_path, monkeypatch):
    """Preflight inventories with nothing recorded: the derived kinds must then
    reach only what the prefixes cover, so a prior run's leftovers carrying
    neither name do not block this one, and are not this run's to delete."""
    run, account = _left_run(tmp_path, monkeypatch)
    left = tmt.Sweeper(run, {}).inventory()
    assert sorted(left) == [
        "log group /aws/lambda/tfm1209o-99fhfovn-api-abort-workflow"
    ]


def test_the_leftover_check_fails_while_the_runs_leftovers_stand(tmp_path, monkeypatch):
    run, _ = _left_run(tmp_path, monkeypatch)
    with pytest.raises(tmt.PhaseFailed) as failed:
        run.phase_leftover_check()
    for name in (
        "/aws/lambda/ConfigurationResolver-bc6zs6hm",
        "/aws/lambda/CopyToBaselineResolver-bc6zs6hm",
        "API-Gateway-Execution-Logs_mnahv65yji/api",
        f"/aws-glue/crawlers-role/{CRAWLER_ROLE}-{CRAWLER_SECURITY}",
    ):
        assert f"log group {name}" in run.ctx["leftovers"]
    assert "kms alias alias/idp-unified-mgrl2kr0" in run.ctx["leftovers"]
    assert "11 resources still stand" in str(failed.value)


def test_the_leftover_check_is_clean_after_the_sweep(tmp_path, monkeypatch):
    run, _ = _left_run(tmp_path, monkeypatch)
    tmt.Sweeper(run, _recorded(run)).sweep()
    assert run.phase_leftover_check() == "nothing left"


def _crawler_state(role, configuration, managed_role, managed_configuration):
    resources = [
        _tf_resource(
            "aws_glue_crawler",
            "c",
            {"name": "c", "role": role, "security_configuration": configuration},
        )
    ]
    if managed_role:
        resources.append(_tf_resource("aws_iam_role", "r", {"name": managed_role}))
    if managed_configuration:
        resources.append(
            _tf_resource(
                "aws_glue_security_configuration", "s", {"name": managed_configuration}
            )
        )
    return _tf_state(resources)


@pytest.mark.parametrize(
    ("role", "configuration", "managed_role", "managed_configuration", "implied"),
    [
        # Both managed: the crawler's own group.
        ("tfm-r", "tfm-c", "tfm-r", "tfm-c", ["/aws-glue/crawlers-role/tfm-r-tfm-c"]),
        # A role ARN with a path: its last segment is the role's name.
        (
            "arn:aws:iam::000000000000:role/service/tfm-r",
            "tfm-c",
            "tfm-r",
            "tfm-c",
            ["/aws-glue/crawlers-role/tfm-r-tfm-c"],
        ),
        # The ARN's path is not the role's name.
        ("arn:aws:iam::000000000000:role/tfm-r/other", "tfm-c", "tfm-r", "tfm-c", []),
        # A security configuration this state does not manage.
        ("tfm-r", "shared-c", "tfm-r", "tfm-c", []),
        ("tfm-r", "shared-c", "tfm-r", None, []),
        # A configuration name an empty managed one would pair with.
        ("tfm-r", "", "tfm-r", "", []),
        # Names that would make the derived name ambiguous.
        ("tfm/r", "tfm-c", "tfm/r", "tfm-c", []),
        ("tfm-r", "tfm:c", "tfm-r", "tfm:c", []),
        ("tfm r", "tfm-c", "tfm r", "tfm-c", []),
    ],
)
def test_a_crawler_implies_its_group_only_under_managed_names(
    role, configuration, managed_role, managed_configuration, implied
):
    state = _crawler_state(role, configuration, managed_role, managed_configuration)
    assert tmt.implied_log_groups(state) == implied


@pytest.mark.parametrize(
    ("function", "implied"),
    [
        ("Fn-x", ["/aws/lambda/Fn-x"]),
        (" ", []),
        ("Fn x", []),
        ("arn:aws:lambda:us-west-2:000000000000:function:Fn-x", []),
        (None, []),
        (["Fn-x"], []),
    ],
)
def test_only_a_plain_function_name_implies_a_group(function, implied):
    state = _tf_state(
        [_tf_resource("aws_lambda_function", "f", {"function_name": function})]
    )
    assert tmt.implied_log_groups(state) == implied


def test_a_legacy_deployment_stage_of_a_managed_api_implies_its_group():
    state = _tf_state(
        [
            _tf_resource("aws_api_gateway_rest_api", "a", {"id": "abc123"}),
            _tf_resource(
                "aws_api_gateway_deployment",
                "d",
                {"rest_api_id": "abc123", "stage_name": "prod"},
            ),
        ]
    )
    assert tmt.implied_log_groups(state) == ["API-Gateway-Execution-Logs_abc123/prod"]


@pytest.mark.parametrize(
    ("alias", "kept"),
    [
        ("alias/idp-unified-x", True),
        ("alias/team/idp-unified-x", True),
        ("alias/aws/s3", False),
        ("alias/", False),
        ("alias/ ", False),
        ("idp-unified-x", False),
    ],
)
def test_only_a_whole_customer_alias_is_recorded_and_probed(
    tmp_path, monkeypatch, alias, kept
):
    state = _tf_state([_tf_resource("aws_kms_alias", "a", {"name": alias})])
    assert tmt.physical_names(state)["kms_aliases"] == ([alias] if kept else [])
    # The probe refuses the same names even when a context records one.
    run = tmt.Run(_settings(tmp_path))
    account = _LeftAccount([], [alias])
    monkeypatch.setattr(run, "boto", account)
    assert tmt.Sweeper(run, {"kms_aliases": [alias]})._aliases() == (
        [alias] if kept else []
    )


@pytest.mark.parametrize(
    ("code", "absent"),
    [
        ("NotFoundException", True),
        ("AccessDeniedException", False),
        ("ThrottlingException", False),
    ],
)
def test_an_alias_probe_reads_only_not_found_as_absent(
    tmp_path, monkeypatch, code, absent
):
    """A denied or throttled probe read as "no alias" would let the leftover check
    report clean with the alias standing."""
    from botocore.exceptions import ClientError

    monkeypatch.setattr(tmt.time, "sleep", lambda s: None)
    run = tmt.Run(_settings(tmp_path))
    account = _LeftAccount([], [])

    def describe_key(KeyId):
        raise ClientError({"Error": {"Code": code}}, "DescribeKey")

    account.describe_key = describe_key
    monkeypatch.setattr(run, "boto", account)
    left = tmt.Sweeper(run, {"kms_aliases": ["alias/idp-unified-x"]}).inventory()
    unlisted = [x for x in left if x.startswith("kms aliases (cannot list:")]
    assert (unlisted == []) is absent


def _resumed_run(tmp_path, monkeypatch, targets):
    """A context written before aliases were recorded, whose old state saved
    before detach still names the upstream alias."""
    run, account = _left_run(tmp_path, monkeypatch)
    run.ctx["oldNames"].pop("kms_aliases")
    run.ctx["newNames"].pop("kms_aliases")
    state = _upstream_state()
    state["resources"].append(
        _tf_resource("aws_s3_bucket", "input_bucket", {"bucket": "tfm1209o-in"})
    )
    (tmp_path / "old-before.tfstate").write_text(json.dumps(state))
    if targets is not None:
        run.ctx["snapshotTargets"] = targets
    return run, account


def test_a_resumed_run_recovers_the_alias_from_the_saved_old_state(
    tmp_path, monkeypatch
):
    run, _ = _resumed_run(
        tmp_path, monkeypatch, {"buckets": ["tfm1209o-in"], "tables": []}
    )
    assert "alias/idp-unified-mgrl2kr0" in run.recorded_names()["kms_aliases"]
    with pytest.raises(tmt.PhaseFailed):
        run.phase_leftover_check()
    assert "kms alias alias/idp-unified-mgrl2kr0" in run.ctx["leftovers"]


@pytest.mark.parametrize(
    "targets",
    [
        None,  # this context never took a snapshot
        {"buckets": ["another-runs-bucket"], "tables": []},  # another run's file
    ],
)
def test_a_saved_old_state_that_is_not_this_runs_is_not_read(
    tmp_path, monkeypatch, targets
):
    run, _ = _resumed_run(tmp_path, monkeypatch, targets)
    assert run.recorded_names().get("kms_aliases", []) == []


# -- Lambda VPC network interfaces --------------------------------------------

UUID = "0123abcd-4567-89ef-0123-456789abcdef"


class _Enis:
    """EC2 holding Lambda network interfaces; ``release_after`` describes before an
    in-use one becomes available, as Lambda releases them some minutes after the
    function is deleted. Records every delete."""

    def __init__(self, enis, release_after=0):
        self.enis = {e["NetworkInterfaceId"]: dict(e) for e in enis}
        self.release_after = release_after
        self.describes = 0
        self.deleted = []

    def describe_network_interfaces(self, **kwargs):
        assert kwargs["Filters"] == [
            {"Name": "description", "Values": ["AWS Lambda VPC ENI-*"]}
        ]
        self.describes += 1
        if self.describes > self.release_after:
            for eni in self.enis.values():
                eni["Status"] = "available"
        return {"NetworkInterfaces": [dict(e) for e in self.enis.values()]}

    def delete_network_interface(self, NetworkInterfaceId):
        assert self.enis[NetworkInterfaceId]["Status"] == "available"
        self.deleted.append(NetworkInterfaceId)
        del self.enis[NetworkInterfaceId]


def _eni(eni_id, function, status="available"):
    return {
        "NetworkInterfaceId": eni_id,
        "Description": f"AWS Lambda VPC ENI-{function}-{UUID}",
        "Status": status,
    }


def _eni_run(tmp_path, monkeypatch, ec2):
    run = tmt.Run(_settings(tmp_path))
    fake = _FakeClients()
    monkeypatch.setattr(
        run, "boto", lambda service: ec2 if service == "ec2" else fake(service)
    )
    monkeypatch.setattr(tmt.time, "sleep", lambda s: None)
    monkeypatch.setattr(tmt.teardown_sweeps.time, "sleep", lambda s: None)
    return run


def test_the_leftover_check_lists_the_runs_lambda_network_interfaces(
    tmp_path, monkeypatch
):
    """Two available interfaces of a run's VPC functions blocked a VPC stack's
    deletion after the leftover check had passed: it did not look at them."""
    ec2 = _Enis(
        [
            _eni("eni-1", "gitf2-QueueSender-abc"),
            _eni("eni-2", "recorded-fn", "in-use"),
            _eni("eni-3", "someone-else-fn"),
        ],
        release_after=10**6,
    )
    run = _eni_run(tmp_path, monkeypatch, ec2)
    left = [
        x
        for x in tmt.Sweeper(run, {"functions": ["recorded-fn"]}).inventory()
        if x.startswith("lambda")
    ]
    assert left == [
        "lambda network interface eni-1 (gitf2-QueueSender-abc, available)",
        "lambda network interface eni-2 (recorded-fn, in-use)",
    ]


def test_the_sweep_deletes_the_runs_interfaces_once_lambda_releases_them(
    tmp_path, monkeypatch
):
    ec2 = _Enis(
        [
            _eni("eni-1", "gitf2-QueueSender-abc", "in-use"),
            _eni("eni-3", "someone-else-fn", "in-use"),
        ],
        release_after=2,
    )
    run = _eni_run(tmp_path, monkeypatch, ec2)
    deleted, errors = tmt.Sweeper(run, {}).sweep()
    assert errors == []
    assert ec2.deleted == ["eni-1"]
    assert "lambda network interface eni-1" in deleted
    assert "eni-3" in ec2.enis


def test_an_interface_lambda_never_releases_is_an_error(tmp_path, monkeypatch):
    ec2 = _Enis([_eni("eni-1", "gitf2-fn", "in-use")], release_after=10**6)
    run = _eni_run(tmp_path, monkeypatch, ec2)
    monkeypatch.setattr(tmt, "ENI_SWEEP_WAIT_SECONDS", 0)
    _deleted, errors = tmt.Sweeper(run, {}).sweep()
    assert any("eni-1" in e for e in errors), errors
    assert ec2.deleted == []


def test_a_state_records_its_functions_for_the_interface_sweep():
    state = {
        "resources": [
            {
                "mode": "managed",
                "type": "aws_lambda_function",
                "name": "f",
                "instances": [{"attributes": {"function_name": "recorded-fn"}}],
            }
        ]
    }
    assert tmt.physical_names(state)["functions"] == ["recorded-fn"]


def test_a_failed_migrate_phase_names_the_log_it_wrote_and_its_tail(
    tmp_path, monkeypatch
):
    # A labelled phase (the apply dry run) logs to migrate-<label>.log; the
    # failure used to name migrate-<phase>.log, a file that never existed.
    run = tmt.Run(_settings(tmp_path))
    _fake_cli(run, monkeypatch, 1, stdout="", stderr="Error: plan refused\n")
    with pytest.raises(tmt.PhaseFailed) as failed:
        run.migrate("apply", label="apply-dry-run")
    message = str(failed.value)
    assert "see logs/migrate-apply-dry-run.log" in message
    assert (tmp_path / "logs" / "migrate-apply-dry-run.log").is_file()
    assert message.endswith("Error: plan refused")


def test_a_failed_shell_command_reports_its_log_tail(tmp_path):
    run = tmt.Run(_settings(tmp_path))
    cmd = [
        sys.executable,
        "-c",
        "import sys; sys.stderr.write('Error: boom\\n'); sys.exit(3)",
    ]
    with pytest.raises(tmt.PhaseFailed) as failed:
        run.sh(cmd, "shell.log")
    assert "exited 3" in str(failed.value)
    assert str(failed.value).endswith("Error: boom")


def test_a_failed_forget_of_deleted_table_items_prints_its_log_tail(
    tmp_path, monkeypatch, capsys
):
    run = tmt.Run(_settings(tmp_path))
    item = {
        "type": "aws_dynamodb_table_item",
        "address": "module.idp.aws_dynamodb_table_item.counter",
        "attributes": {"table_name": "gone-table"},
    }
    monkeypatch.setattr(run, "old_state", lambda: {})
    monkeypatch.setattr(tmt, "state_instances", lambda state: [item])

    class _Ddb:
        def describe_table(self, TableName):
            raise RuntimeError("ResourceNotFoundException: no such table")

    monkeypatch.setattr(run, "boto", lambda service: _Ddb())

    def terraform(directory, *args, log, check=True, **kw):
        (run.work / "logs" / log).write_text("Error: state lock held\n")
        return subprocess.CompletedProcess(args, 1)

    monkeypatch.setattr(run, "terraform", terraform)
    run._forget_items_of_deleted_tables()
    assert "old-state-rm.log; last lines:\nError: state lock held" in (
        capsys.readouterr().out
    )
