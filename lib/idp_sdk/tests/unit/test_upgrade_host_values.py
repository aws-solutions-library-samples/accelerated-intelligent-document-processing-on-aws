# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""``client.upgrade.host_values`` / ``reapply_extensions`` and the Terraform deploy's
host-value check: which extensions are chosen, and what happens when a step fails.

The core functions are tested in ``test_host_value_drift.py``; here they are
replaced where the test is about the orchestration around them.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from idp_sdk import IDPClient
from idp_sdk._core import host_value_drift as drift
from idp_sdk.exceptions import IDPStackError

pytestmark = pytest.mark.unit


def _ext(feature, source="ssm", names=("UserPoolClientId",)):
    return drift.Extension(
        feature_id=feature,
        stack_name=f"H-feature-{feature}",
        stack_id=f"H-feature-{feature}",
        region="us-west-2",
        host_values=list(names),
        source=source,
        status="UPDATE_COMPLETE",
        template_body="{}",
    )


@pytest.fixture
def client(monkeypatch):
    c = IDPClient(stack_name="H", region="us-west-2")
    cfn = SimpleNamespace(meta=SimpleNamespace(region_name="us-west-2"))
    monkeypatch.setattr(
        c.upgrade, "_host_value_clients", lambda: (cfn, "ssm", "ddb", "s3")
    )
    monkeypatch.setattr(c.upgrade, "_staging_bucket", lambda: "bucket")
    monkeypatch.setattr(c.upgrade, "_cfn_for", lambda region: cfn)
    monkeypatch.setattr(drift, "versions", lambda ssm, host: {"UserPoolClientId": 2})
    # A host that publishes no Parameter Store contract unless a test says so, so
    # that no extension on HostValueSource=exports is switched to ssm (#2883).
    monkeypatch.setattr(drift, "publishes_contract", lambda ssm, host: False)
    return c


def test_reapply_after_an_update_follows_the_values_not_the_prediction(
    client, monkeypatch
):
    extensions = [
        _ext("reads-changed"),
        _ext("reads-unchanged", names=("UserPoolId",)),
        _ext("exports", source="exports"),
        _ext("missed", names=("WebUIBucketName",)),
    ]
    monkeypatch.setattr(client.upgrade, "_extensions", lambda *a: extensions)
    monkeypatch.setattr(
        drift,
        "snapshot",
        lambda ssm, host: {
            "UserPoolClientId": "new",
            "UserPoolId": "p",
            "WebUIBucketName": "w2",
        },
    )
    calls: List[Dict[str, Any]] = []

    def fake_reapply(cfn, s3, bucket, region, extension, names, source=None, pins=None):
        calls.append(
            {
                "feature": extension.feature_id,
                "names": names,
                "bucket": bucket,
                "pins": pins,
            }
        )
        return drift.ReapplyResult(
            extension.feature_id, extension.stack_name, "updated", names=names
        )

    monkeypatch.setattr(drift, "reapply", fake_reapply)
    # The prediction named only UserPoolClientId; WebUIBucketName changed as well.
    plan = drift.HostValuePlan(
        host="H",
        before={"UserPoolClientId": "old", "UserPoolId": "p", "WebUIBucketName": "w1"},
    )
    results = client.upgrade.reapply_extensions(stack_name="H", plan=plan)
    assert [c["feature"] for c in calls] == ["reads-changed", "missed"]
    assert (
        calls[0]["names"] == ["UserPoolClientId"] and calls[0]["bucket"]() == "bucket"
    )
    assert calls[0]["pins"] == {"UserPoolClientId": 2}
    assert all(r.ok for r in results)


def test_reapply_of_named_extensions_refuses_an_unknown_id(client, monkeypatch):
    monkeypatch.setattr(client.upgrade, "_extensions", lambda *a: [_ext("a")])
    with pytest.raises(ValueError, match="no installed extension b"):
        client.upgrade.reapply_extensions(stack_name="H", extension_ids=["b"])


def test_reapply_of_stale_extensions_uses_the_history(client, monkeypatch):
    ext = _ext("a")
    monkeypatch.setattr(client.upgrade, "_extensions", lambda *a: [ext])
    monkeypatch.setattr(
        drift,
        "stale_extensions",
        lambda ssm, host, exts: [(ext, ["UserPoolClientId"], ["UserPoolId"])],
    )
    seen = []
    monkeypatch.setattr(
        drift,
        "reapply",
        lambda cfn, s3, bucket, region, extension, names, source=None, pins=None: (
            seen.append(names) or drift.ReapplyResult("a", "s", "updated")
        ),
    )
    client.upgrade.reapply_extensions(stack_name="H", stale=True)
    assert seen == [["UserPoolClientId", "UserPoolId"]]


def test_host_values_with_no_published_values_does_not_run(client, monkeypatch):
    monkeypatch.setattr(drift, "snapshot", lambda ssm, host: {})
    plan = client.upgrade.host_values(stack_name="H", template_url="https://x/t")
    assert not plan.ran and "publishes no host values" in plan.notes[0]


def _published_none(client, monkeypatch):
    """The plan of a pre-flight that stopped because the host published nothing."""
    monkeypatch.setattr(drift, "snapshot", lambda ssm, host: {})
    plan = client.upgrade.host_values(stack_name="H", template_url="https://x/t")
    assert not plan.ran and plan.before == {}
    return plan


def test_after_an_update_that_created_the_host_values_the_note_says_so(
    client, monkeypatch
):
    """An own-backend Terraform upgrade from 0.6.x creates /idp/<host>/ in its
    apply; the report printed after it must not repeat the earlier reading as
    current (measured live: 23 parameters existed while the note said none)."""
    plan = _published_none(client, monkeypatch)
    monkeypatch.setattr(
        drift, "snapshot", lambda ssm, host: {"UserPoolId": "p", "WebUIBucketName": "w"}
    )
    lines = client.upgrade.lines_after_update(plan, stack_name="H")
    assert lines == [
        "Note: H published no host values (/idp/H/) before this update and "
        "publishes 2 after it; no installed extension was reading them from "
        "Parameter Store before the update"
    ]
    assert not any("publishes no host values" in line for line in lines)


def test_after_an_update_that_created_none_the_note_says_none_before_or_after(
    client, monkeypatch
):
    plan = _published_none(client, monkeypatch)
    lines = client.upgrade.lines_after_update(plan, stack_name="H")
    assert lines == [
        "Note: H publishes no host values (/idp/H/), before or after this update, "
        "so no extension reads them from Parameter Store"
    ]


def test_after_an_update_a_failed_reread_claims_only_the_state_before_it(
    client, monkeypatch
):
    plan = _published_none(client, monkeypatch)

    def refuse(ssm, host):
        raise RuntimeError("denied")

    monkeypatch.setattr(drift, "snapshot", refuse)
    (line,) = client.upgrade.lines_after_update(plan, stack_name="H")
    assert line.startswith("Note: H published no host values (/idp/H/) before")
    assert "could not be read" in line and "denied" in line


def test_after_an_update_a_plan_that_ran_prints_its_own_lines(client, monkeypatch):
    plan = drift.HostValuePlan(host="H", before={"UserPoolId": "p"})
    plan.notes.append("something")

    def unexpected(ssm, host):
        raise AssertionError("a pre-flight that ran is not read again")

    monkeypatch.setattr(drift, "snapshot", unexpected)
    assert client.upgrade.lines_after_update(plan, stack_name="H") == plan.lines()


def test_a_change_set_that_cannot_be_created_treats_every_value_as_one_that_may_change(
    client, monkeypatch
):
    from idp_sdk._core import stack as stack_module

    monkeypatch.setattr(
        drift,
        "snapshot",
        lambda ssm, host: {"UserPoolClientId": "c", "UserPoolId": "p"},
    )
    monkeypatch.setattr(
        drift, "registrations", lambda ssm, ddb, host: [{"featureId": "a"}]
    )
    monkeypatch.setattr(client.upgrade, "_extensions", lambda *a: [_ext("a")])
    monkeypatch.setattr(
        stack_module.StackDeployer, "__init__", lambda self, region=None: None
    )
    monkeypatch.setattr(
        stack_module.StackDeployer, "_get_stack_parameters", lambda self, n: {"A": "1"}
    )
    monkeypatch.setattr(
        stack_module.StackDeployer, "_get_template_parameters", lambda self, **k: {"A"}
    )

    def refuse(*args, **kwargs):
        raise RuntimeError("the change set of the update failed: denied")

    monkeypatch.setattr(drift, "create_host_change_set", refuse)
    monkeypatch.setattr(
        drift,
        "assess",
        lambda cfn, host, prediction, exts: drift.HostValuePlan(
            host=host, prediction=prediction
        ),
    )
    plan = client.upgrade.host_values(
        stack_name="H", template_url="https://x/t", rehearse=False
    )
    assert set(plan.prediction.changes) == {"UserPoolClientId", "UserPoolId"}
    assert all(
        c.certainty == drift.MAY_CHANGE for c in plan.prediction.changes.values()
    )
    assert not plan.prediction.complete
    assert plan.before == {"UserPoolClientId": "c", "UserPoolId": "p"}


def _blocked_plan():
    plan = drift.HostValuePlan(host="H", before={"UserPoolClientId": "c"})
    plan.affected = [
        drift.Affected(_ext("a"), ["UserPoolClientId"], "its stack is gone")
    ]
    return plan


def test_the_terraform_check_refuses_a_blocked_plan_unless_allowed(client, monkeypatch):
    monkeypatch.setattr(
        client.upgrade,
        "host_values_from_terraform_plan",
        lambda plan_json, stack_name: _blocked_plan(),
    )
    with pytest.raises(IDPStackError, match="its stack is gone"):
        client.stack._terraform_host_value_check({}, "H", allow_stale=False)
    assert (
        client.stack._terraform_host_value_check({}, "H", allow_stale=True) is not None
    )


def test_the_terraform_check_never_lifts_a_refusal_cloudformation_would_make(
    client, monkeypatch
):
    plan = drift.HostValuePlan(host="H", hard_refusals=["imports H-UserPoolId"])
    monkeypatch.setattr(
        client.upgrade,
        "host_values_from_terraform_plan",
        lambda plan_json, stack_name: plan,
    )
    with pytest.raises(IDPStackError, match="imports H-UserPoolId"):
        client.stack._terraform_host_value_check({}, "H", allow_stale=True)


def test_a_terraform_check_that_cannot_run_lets_the_apply_go_on(client, monkeypatch):
    def broken(plan_json, stack_name):
        raise RuntimeError("denied")

    monkeypatch.setattr(client.upgrade, "host_values_from_terraform_plan", broken)
    assert client.stack._terraform_host_value_check({}, "H", allow_stale=False) is None


def test_the_terraform_form_reads_the_plan(client, monkeypatch):
    monkeypatch.setattr(drift, "snapshot", lambda ssm, host: {"UserPoolId": "p1"})
    monkeypatch.setattr(
        drift, "registrations", lambda ssm, ddb, host: [{"featureId": "a"}]
    )
    monkeypatch.setattr(
        client.upgrade, "_extensions", lambda *a: [_ext("a", names=("UserPoolId",))]
    )
    monkeypatch.setattr(drift, "rehearse", lambda *a: None)
    monkeypatch.setattr(drift, "_list_imports", lambda cfn, export: [])
    plan_json = {
        "resource_changes": [
            {
                "address": "module.idp.aws_ssm_parameter.p",
                "type": "aws_ssm_parameter",
                "change": {
                    "actions": ["update"],
                    "before": {"name": "/idp/H/UserPoolId", "value": "p1"},
                    "after": {"name": "/idp/H/UserPoolId", "value": "p2"},
                },
            }
        ]
    }
    plan = client.upgrade.host_values_from_terraform_plan(plan_json, stack_name="H")
    assert [a.extension.feature_id for a in plan.affected] == ["a"]
    assert plan.prediction.changes["UserPoolId"].new_value == "p2"
    assert plan.ok()


def test_a_pre_flight_that_stops_after_the_snapshot_keeps_it(client, monkeypatch):
    """The snapshot is what the re-apply after the update compares against, so a
    later failure (here the extension scan) must not throw it away."""
    monkeypatch.setattr(drift, "snapshot", lambda ssm, host: {"UserPoolClientId": "c"})
    monkeypatch.setattr(
        drift, "registrations", lambda ssm, ddb, host: [{"featureId": "a"}]
    )

    def broken(*args, **kwargs):
        raise RuntimeError("ListBuckets denied")

    monkeypatch.setattr(client.upgrade, "_predict_from_change_set", broken)
    plan = client.upgrade.host_values(stack_name="H", template_url="https://x/t")
    assert plan.before == {"UserPoolClientId": "c"}
    assert plan.prediction.changes["UserPoolClientId"].certainty == drift.MAY_CHANGE
    assert any("could not finish" in g for g in plan.prediction.gaps)


def test_an_extension_that_records_no_host_values_is_not_reapplied(client, monkeypatch):
    reads_nothing = _ext("none", names=())
    unknown = _ext("unknown")
    unknown.host_values = None
    monkeypatch.setattr(
        client.upgrade, "_extensions", lambda *a: [reads_nothing, unknown]
    )
    monkeypatch.setattr(
        drift, "snapshot", lambda ssm, host: {"UserPoolClientId": "new"}
    )
    seen = []
    monkeypatch.setattr(
        drift,
        "reapply",
        lambda cfn, s3, bucket, region, extension, names, source=None, pins=None: (
            seen.append(extension.feature_id)
            or drift.ReapplyResult(extension.feature_id, "s", "updated")
        ),
    )
    plan = drift.HostValuePlan(host="H", before={"UserPoolClientId": "old"})
    client.upgrade.reapply_extensions(stack_name="H", plan=plan)
    assert seen == ["unknown"]


def test_an_extension_the_override_left_stale_is_skipped_not_attempted(
    client, monkeypatch
):
    """--allow-stale-extensions promised to leave it stale; attempting it anyway
    fails and turns a successful host update into an error."""
    ghost = _ext("ghost")
    live = _ext("live")
    monkeypatch.setattr(client.upgrade, "_extensions", lambda *a: [ghost, live])
    monkeypatch.setattr(
        drift, "snapshot", lambda ssm, host: {"UserPoolClientId": "new"}
    )
    attempted = []
    monkeypatch.setattr(
        drift,
        "reapply",
        lambda cfn, s3, bucket, region, extension, names, source=None, pins=None: (
            attempted.append(extension.feature_id)
            or drift.ReapplyResult(extension.feature_id, "s", "updated")
        ),
    )
    plan = drift.HostValuePlan(host="H", before={"UserPoolClientId": "old"})
    plan.affected = [
        drift.Affected(ghost, ["UserPoolClientId"], "its stack does not exist"),
        drift.Affected(live, ["UserPoolClientId"], None),
    ]
    results = client.upgrade.reapply_extensions(stack_name="H", plan=plan)
    assert attempted == ["live"]
    skipped = next(r for r in results if r.feature_id == "ghost")
    assert skipped.outcome == "skipped" and skipped.ok
    assert "its stack does not exist" in skipped.detail


def test_the_terraform_pre_flight_keeps_its_snapshot_when_a_later_step_fails(
    client, monkeypatch
):
    monkeypatch.setattr(drift, "snapshot", lambda ssm, host: {"UserPoolId": "p"})
    monkeypatch.setattr(
        drift, "registrations", lambda ssm, ddb, host: [{"featureId": "a"}]
    )

    def broken(*args, **kwargs):
        raise RuntimeError("scan denied")

    monkeypatch.setattr(client.upgrade, "_assess", broken)
    plan = client.upgrade.host_values_from_terraform_plan({}, stack_name="H")
    assert plan.before == {"UserPoolId": "p"}
    assert any("could not finish" in g for g in plan.prediction.gaps)


def test_the_terraform_reapply_reports_an_error_when_it_cannot_run(client, monkeypatch):
    def broken(**kwargs):
        raise RuntimeError("denied")

    monkeypatch.setattr(client.upgrade, "reapply_extensions", broken)
    plan = drift.HostValuePlan(host="H", before={"UserPoolId": "p"})
    lines, results, error = client.stack._terraform_reapply(plan, "H", False)
    assert results is None and error and "could not run (denied)" in error
    assert client.stack._terraform_reapply(None, "H", False) == ([], None, None)


def test_an_extension_in_another_region_is_rehearsed_and_reapplied_there(monkeypatch):
    """The CloudFormation client follows the extension's stackRegion; the staged
    template's URL names the host's Region, where the staging bucket is."""
    from idp_sdk.operations import upgrade as upgrade_module

    c = IDPClient(stack_name="H", region="us-west-2")
    host_cfn = SimpleNamespace(
        region="us-west-2", meta=SimpleNamespace(region_name="us-west-2")
    )
    monkeypatch.setattr(
        c.upgrade, "_host_value_clients", lambda: (host_cfn, "ssm", "ddb", "s3")
    )
    monkeypatch.setattr(c.upgrade, "_staging_bucket", lambda: "bucket")
    monkeypatch.setattr(drift, "versions", lambda ssm, host: {"UserPoolClientId": 2})
    asked = []

    def fake_client(service, region_name=None, config=None):
        asked.append((service, region_name))
        return SimpleNamespace(region=region_name)

    monkeypatch.setattr(upgrade_module.boto3, "client", fake_client)
    far = _ext("far")
    far.region = "eu-west-1"
    monkeypatch.setattr(c.upgrade, "_extensions", lambda *a: [far])
    monkeypatch.setattr(
        drift, "snapshot", lambda ssm, host: {"UserPoolClientId": "new"}
    )
    used = []
    monkeypatch.setattr(
        drift,
        "reapply",
        lambda cfn, s3, bucket, region, extension, names, source=None, pins=None: (
            used.append(("reapply", cfn.region, region))
            or drift.ReapplyResult(extension.feature_id, "s", "updated")
        ),
    )
    monkeypatch.setattr(
        drift,
        "rehearse",
        lambda cfn, s3, bucket, region, extension, pins=None: used.append(
            ("rehearse", cfn.region, region)
        ),
    )
    plan = drift.HostValuePlan(host="H", before={"UserPoolClientId": "old"})
    c.upgrade.reapply_extensions(stack_name="H", plan=plan)
    affected = drift.HostValuePlan(host="H")
    affected.affected = [drift.Affected(far, ["UserPoolClientId"], None)]
    monkeypatch.setattr(drift, "assess", lambda cfn, host, prediction, exts: affected)
    c.upgrade._assess(drift.HostValuePlan(host="H"), host_cfn, "ssm", "ddb", "s3", True)
    assert ("cloudformation", "eu-west-1") in asked
    assert used == [
        ("reapply", "eu-west-1", "us-west-2"),
        ("rehearse", "eu-west-1", "us-west-2"),
    ]


# ---------------------------------------------------------------------------
# Switching extensions still on HostValueSource=exports to ssm once the host
# publishes the Parameter Store contract (#2883).
# ---------------------------------------------------------------------------


def _recording_reapply(monkeypatch, outcome="updated", detail="UPDATE_COMPLETE"):
    calls: List[Dict[str, Any]] = []

    def fake(cfn, s3, bucket, region, extension, names, source=None, pins=None):
        calls.append(
            {"feature": extension.feature_id, "source": source, "names": names}
        )
        return drift.ReapplyResult(
            extension.feature_id, extension.stack_name, outcome, detail, names=names
        )

    monkeypatch.setattr(drift, "reapply", fake)
    return calls


def _after_update(client, monkeypatch, extensions, contract=True, **kwargs):
    monkeypatch.setattr(client.upgrade, "_extensions", lambda *a: extensions)
    monkeypatch.setattr(drift, "publishes_contract", lambda ssm, host: contract)
    monkeypatch.setattr(
        drift, "snapshot", lambda ssm, host: {"UserPoolClientId": "same"}
    )
    plan = drift.HostValuePlan(host="H", before={"UserPoolClientId": "same"})
    return client.upgrade.reapply_extensions(stack_name="H", plan=plan, **kwargs)


def test_after_a_host_update_an_exports_extension_is_switched_to_ssm(
    client, monkeypatch
):
    calls = _recording_reapply(monkeypatch)
    results = _after_update(
        client, monkeypatch, [_ext("on-ssm"), _ext("on-exports", source="exports")]
    )
    # No value changed, so only the switch is applied.
    assert calls == [
        {"feature": "on-exports", "source": "ssm", "names": ["UserPoolClientId"]}
    ]
    (result,) = results
    assert result.ok and result.outcome == "updated"
    assert result.detail.startswith("switched to HostValueSource=ssm")


def test_no_switch_while_the_host_publishes_no_contract(client, monkeypatch):
    calls = _recording_reapply(monkeypatch)
    results = _after_update(
        client, monkeypatch, [_ext("on-exports", source="exports")], contract=False
    )
    assert calls == [] and results == []


def test_switch_to_ssm_false_leaves_exports_extensions(client, monkeypatch):
    calls = _recording_reapply(monkeypatch)
    _after_update(
        client,
        monkeypatch,
        [_ext("on-exports", source="exports")],
        switch_to_ssm=False,
    )
    assert calls == []


@pytest.mark.parametrize(
    "extension",
    [
        # A template before 0.7.0 declares no HostValueSource and cannot switch.
        _ext("pre-070", source=None),
        _ext("tf", source="exports"),
    ],
    ids=["no-parameter", "terraform"],
)
def test_an_extension_that_cannot_switch_is_left_alone(client, monkeypatch, extension):
    if extension.feature_id == "tf":
        extension.deployer = drift.DEPLOYER_TERRAFORM
    calls = _recording_reapply(monkeypatch)
    _after_update(client, monkeypatch, [extension])
    assert calls == []


def test_named_extensions_are_never_switched_implicitly(client, monkeypatch):
    calls = _recording_reapply(monkeypatch)
    monkeypatch.setattr(
        client.upgrade, "_extensions", lambda *a: [_ext("x", source="exports")]
    )
    monkeypatch.setattr(drift, "publishes_contract", lambda ssm, host: True)
    client.upgrade.reapply_extensions(stack_name="H", extension_ids=["x"])
    assert [c["source"] for c in calls] == [None]


def test_the_stale_sweep_switches_exports_extensions_too(client, monkeypatch):
    calls = _recording_reapply(monkeypatch)
    monkeypatch.setattr(
        client.upgrade,
        "_extensions",
        lambda *a: [_ext("on-exports", source="exports")],
    )
    monkeypatch.setattr(drift, "publishes_contract", lambda ssm, host: True)
    monkeypatch.setattr(drift, "stale_extensions", lambda ssm, host, exts: [])
    client.upgrade.reapply_extensions(stack_name="H", stale=True)
    assert [(c["feature"], c["source"]) for c in calls] == [("on-exports", "ssm")]


@pytest.mark.parametrize("outcome", ["failed", "refused"])
def test_a_switch_that_fails_is_a_warning_not_a_failure(client, monkeypatch, outcome):
    """The extension keeps reading the exports, which works, so the host update
    must not be reported as failed because of it."""
    _recording_reapply(monkeypatch, outcome=outcome, detail="AccessDenied")
    (result,) = _after_update(
        client, monkeypatch, [_ext("on-exports", source="exports")]
    )
    assert result.outcome == "skipped" and result.ok
    assert "not switched to HostValueSource=ssm" in result.detail
    assert "AccessDenied" in result.detail
    assert "--stack-name H --extension on-exports --host-value-source ssm" in (
        result.detail
    )


def test_a_contract_that_cannot_be_read_leaves_exports_extensions(client, monkeypatch):
    from botocore.exceptions import ClientError

    def denied(ssm, host):
        raise ClientError({"Error": {"Code": "AccessDeniedException"}}, "GetParameter")

    calls = _recording_reapply(monkeypatch)
    monkeypatch.setattr(
        client.upgrade,
        "_extensions",
        lambda *a: [_ext("on-exports", source="exports")],
    )
    monkeypatch.setattr(drift, "publishes_contract", denied)
    monkeypatch.setattr(
        drift, "snapshot", lambda ssm, host: {"UserPoolClientId": "same"}
    )
    plan = drift.HostValuePlan(host="H", before={"UserPoolClientId": "same"})
    assert client.upgrade.reapply_extensions(stack_name="H", plan=plan) == []
    assert calls == []


def test_a_switch_cloudformation_found_nothing_to_update_is_not_reported_as_done(
    client, monkeypatch
):
    _recording_reapply(
        monkeypatch,
        outcome="unchanged",
        detail="CloudFormation found nothing to update",
    )
    (result,) = _after_update(
        client, monkeypatch, [_ext("on-exports", source="exports")]
    )
    assert result.outcome == "skipped" and result.ok
    assert result.detail.startswith("not switched to HostValueSource=ssm (unchanged:")
