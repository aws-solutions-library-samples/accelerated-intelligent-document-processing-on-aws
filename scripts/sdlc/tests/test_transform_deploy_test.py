"""Unit tests for the --headless / --govcloud transform DEPLOY test runner.

`transform_deploy_test.py` is the only tier that deploys a *transformed*
template. Everything below runs with no AWS and no subprocess: `run_command`,
the IAM helpers, `cleanup_stack` and `run_inference_test` are all monkeypatched.

The properties pinned here are the ones that decide whether a green run means
anything:

  * each variant's structural assertions actually FAIL when the thing the
    transform is supposed to remove is still present (issues #676/#677 shapes),
  * the sample-document test is not skipped silently,
  * teardown ALWAYS runs — including when validation fails or the deploy raises,
  * --headless is deployed WITHOUT --admin-email (the headless template has no
    AdminEmail parameter; passing one is a CloudFormation ValidationError),
  * a commercial --govcloud run overrides the GovCloud config preset, whose
    model IDs would otherwise fail the document test for the wrong reason.
"""

import json
from types import SimpleNamespace

import codebuild_deployment as cbd
import pytest
import transform_deploy_test as tdt

pytestmark = pytest.mark.unit

_STUB_BOUNDARY_ARN = "arn:aws:iam::123456789012:policy/stub-PermissionsBoundary"


class _Out:
    def __init__(self, stdout=""):
        self.stdout = stdout


@pytest.fixture
def wired(monkeypatch):
    """Patch every AWS/subprocess touchpoint; record what the runner did."""
    calls = {
        "commands": [],
        "cleanups": [],
        "inference": [],
        "resources": {},
        "outputs": {},
        "parameters": {},
        "status": "CREATE_COMPLETE",
        "inference_ok": True,
        "deploy_raises": None,
        "switch_off_fails": False,
    }

    def fake_run_command(cmd, **kwargs):
        calls["commands"].append(cmd)
        if "idp-cli deploy" in cmd:
            if calls["deploy_raises"]:
                raise RuntimeError(calls["deploy_raises"])
            return _Out("deployed")
        if "config-upload" in cmd and calls["switch_off_fails"]:
            return SimpleNamespace(
                stdout="", stderr="✗ Error: AccessDenied\n", returncode=1
            )
        if "describe-stacks" in cmd and "StackStatus" in cmd:
            return _Out(calls["status"])
        if "list-stack-resources" in cmd:
            return _Out(json.dumps([[k, v] for k, v in calls["resources"].items()]))
        if "Outputs" in cmd:
            return _Out(json.dumps([[k, v] for k, v in calls["outputs"].items()]))
        if "Parameters" in cmd:
            return _Out(json.dumps([[k, v] for k, v in calls["parameters"].items()]))
        return _Out("")

    monkeypatch.setattr(tdt.cbd, "run_command", fake_run_command)
    monkeypatch.setattr(
        tdt.cbd,
        "create_iam_resources",
        # Deploys go through the CFN service role, which only permits
        # iam:CreateRole for roles carrying the boundary it was created with — so
        # the boundary ARN is always non-empty here.
        lambda name, shared_boundary=False: ("role-arn", _STUB_BOUNDARY_ARN),
    )
    monkeypatch.setattr(
        tdt.cbd, "cleanup_stack", lambda r: calls["cleanups"].append(r["stack_name"])
    )
    monkeypatch.setattr(tdt.cbd, "_capture_cf_events", lambda result, *names: None)
    monkeypatch.setattr(tdt.cbd, "generate_stack_name", lambda: "idp-0101-000000")

    def fake_inference(stack_name, sample, batch_id, *a, **k):
        calls["inference"].append((stack_name, sample, batch_id))
        return calls["inference_ok"]

    monkeypatch.setattr(tdt.cbd, "run_inference_test", fake_inference)
    return calls


CORE = {
    "InputBucket": "AWS::S3::Bucket",
    "OutputBucket": "AWS::S3::Bucket",
    "TrackingTable": "AWS::DynamoDB::Table",
    "PATTERNSTACK": "AWS::CloudFormation::Stack",
    "ImageBootstrap": "Custom::IdpImageBootstrap",
    "UpgradeNeutraliser": "Custom::IdpUpgradeNeutraliser",
}


def _run(variant_key, wired, **kwargs):
    variant = tdt._variants_by_key()[variant_key]
    defaults = dict(admin_email="me@example.com", region="us-east-1")
    defaults.update(kwargs)
    return tdt.run_variant(variant, **defaults)


# --- headless ---------------------------------------------------------------


def test_headless_passes_on_a_correctly_transformed_stack(wired):
    wired["resources"] = dict(CORE)
    result = _run("headless", wired)
    assert result["success"], result.get("error")
    assert wired["inference"], "the sample document test did not run"


def test_headless_fails_if_ui_survived(wired):
    """--headless means the UI is gone; a surviving UserPool is a real failure."""
    wired["resources"] = {**CORE, "UserPool": "AWS::Cognito::UserPool"}
    result = _run("headless", wired)
    assert not result["success"]
    assert "UserPool" in result["error"]


def test_headless_fails_if_the_ui_deployer_survived(wired):
    """The prebuilt UI's deployer is UI: a surviving one is a headless failure."""
    wired["resources"] = {**CORE, "WebUIDeployment": "Custom::IdpWebUIDeployment"}
    result = _run("headless", wired)
    assert not result["success"]
    assert "WebUIDeployment" in result["error"]


@pytest.mark.parametrize("variant_key", ["headless", "govcloud"])
@pytest.mark.parametrize("missing", ["ImageBootstrap", "UpgradeNeutraliser"])
def test_both_variants_fail_without_the_image_release_resources(
    wired, variant_key, missing
):
    """Neither transform may remove the image bootstrap or the neutraliser."""
    wired["resources"] = {
        **{k: v for k, v in CORE.items() if k != missing},
        "UserPool": "AWS::Cognito::UserPool",
    }
    if variant_key == "headless":
        del wired["resources"]["UserPool"]
    result = _run(variant_key, wired)
    assert not result["success"]
    assert f"image release resource missing: {missing}" in result["error"]
    assert not wired["inference"]


def test_headless_fails_if_processing_core_was_stripped(wired):
    """A deploy that succeeds but cannot process documents is still broken."""
    wired["resources"] = {k: v for k, v in CORE.items() if k != "PATTERNSTACK"}
    result = _run("headless", wired)
    assert not result["success"]
    assert "PATTERNSTACK" in result["error"]


def test_headless_fails_if_application_web_url_still_exported(wired):
    wired["resources"] = dict(CORE)
    wired["outputs"] = {"ApplicationWebURL": "https://example.com"}
    result = _run("headless", wired)
    assert not result["success"]
    assert "ApplicationWebURL" in result["error"]


def test_headless_deploys_without_admin_email(wired):
    """The headless template has no AdminEmail parameter — passing it is fatal."""
    wired["resources"] = dict(CORE)
    _run("headless", wired)
    deploy = next(c for c in wired["commands"] if "idp-cli deploy" in c)
    assert "--headless" in deploy
    assert "--admin-email" not in deploy


# --- govcloud ---------------------------------------------------------------


def test_govcloud_passes_on_a_correctly_transformed_stack(wired):
    wired["resources"] = {**CORE, "UserPool": "AWS::Cognito::UserPool"}
    wired["parameters"] = {"WebUIHosting": "APIGateway"}
    result = _run("govcloud", wired)
    assert result["success"], result.get("error")


def test_govcloud_fails_if_cloudfront_survived(wired):
    wired["resources"] = {
        **CORE,
        "UserPool": "AWS::Cognito::UserPool",
        "CloudFrontDistribution": "AWS::CloudFront::Distribution",
    }
    wired["parameters"] = {"WebUIHosting": "APIGateway"}
    result = _run("govcloud", wired)
    assert not result["success"]
    assert "CloudFront" in result["error"]


def test_govcloud_fails_if_lwa_chat_stream_handler_survived(wired):
    """Issue #677 exactly: the Function URL went but its LWA handler did not."""
    wired["resources"] = {
        **CORE,
        "UserPool": "AWS::Cognito::UserPool",
        "ChatStreamProcessorFunction": "AWS::Lambda::Function",
    }
    wired["parameters"] = {"WebUIHosting": "APIGateway"}
    result = _run("govcloud", wired)
    assert not result["success"]
    assert "ChatStreamProcessorFunction" in result["error"]


def test_govcloud_fails_if_lambda_function_url_survived(wired):
    wired["resources"] = {
        **CORE,
        "UserPool": "AWS::Cognito::UserPool",
        "SomeUrl": "AWS::Lambda::Url",
    }
    wired["parameters"] = {"WebUIHosting": "APIGateway"}
    result = _run("govcloud", wired)
    assert not result["success"]
    assert "Function URL" in result["error"]


def test_govcloud_keeps_the_ui(wired):
    """Unlike --headless, --govcloud RETAINS Cognito/the UI."""
    wired["resources"] = dict(CORE)  # no UserPool
    wired["parameters"] = {"WebUIHosting": "APIGateway"}
    result = _run("govcloud", wired)
    assert not result["success"]
    assert "UserPool" in result["error"]


def test_commercial_govcloud_run_overrides_the_govcloud_preset(wired):
    """Otherwise the doc test fails on GovCloud model IDs, not on the transform."""
    wired["resources"] = {**CORE, "UserPool": "AWS::Cognito::UserPool"}
    wired["parameters"] = {"WebUIHosting": "APIGateway"}
    _run("govcloud", wired, region="us-east-1")
    deploy = next(c for c in wired["commands"] if "idp-cli deploy" in c)
    assert "ConfigurationPreset=lending-package-sample" in deploy


def test_real_govcloud_run_keeps_the_govcloud_preset(wired):
    wired["resources"] = {**CORE, "UserPool": "AWS::Cognito::UserPool"}
    wired["parameters"] = {"WebUIHosting": "APIGateway"}
    _run("govcloud", wired, region="us-gov-west-1")
    deploy = next(c for c in wired["commands"] if "idp-cli deploy" in c)
    assert "ConfigurationPreset" not in deploy


# --- Review Routing ---------------------------------------------------------
#
# A new stack with a review table has Review Routing on, and a document that
# needs review then waits for a reviewer. --govcloud keeps the table, so its
# default profile is switched off before the sample document runs. --headless
# has no review table: it is created off and nothing is uploaded.


def _switch_off_commands(wired):
    return [c for c in wired["commands"] if "config-upload" in c]


def test_govcloud_switches_review_routing_off_before_the_document_test(
    wired, monkeypatch
):
    _structurally_sound("govcloud", wired)
    seen_by_the_document_test = []

    def fake_inference(stack_name, sample, batch_id, *a, **k):
        seen_by_the_document_test.extend(wired["commands"])
        return True

    monkeypatch.setattr(tdt.cbd, "run_inference_test", fake_inference)

    result = _run("govcloud", wired, region="us-gov-west-1")

    assert result["success"], result.get("error")
    command = (
        f"idp-cli config-upload --stack-name {result['stack_name']} "
        f"--config-file {cbd.REVIEW_ROUTING_OFF_CONFIG} "
        "--config-version default --region us-gov-west-1"
    )
    assert _switch_off_commands(wired) == [command]
    assert command in seen_by_the_document_test, "the document test ran first"
    # After the deploy reached COMPLETE, and ahead of the structural checks.
    commands = wired["commands"]
    switched = commands.index(command)
    assert any("StackStatus" in c for c in commands[:switched])
    assert not any("list-stack-resources" in c for c in commands[:switched])


def test_headless_does_not_switch_review_routing_off(wired):
    _structurally_sound("headless", wired)
    result = _run("headless", wired)
    assert result["success"], result.get("error")
    assert wired["inference"], "the sample document test did not run"
    assert _switch_off_commands(wired) == []


def test_a_failed_switch_off_fails_the_govcloud_variant_before_validation(wired):
    _structurally_sound("govcloud", wired)
    wired["switch_off_fails"] = True

    result = _run("govcloud", wired)

    assert not result["success"]
    # The stack deployed, so this is not a deploy failure.
    assert result["failure_type"] == "test"
    assert result["error"] == (
        "Could not switch Review Routing off in the default profile: "
        "the configuration upload exited 1: ✗ Error: AccessDenied"
    )
    assert len(_switch_off_commands(wired)) == 1
    assert not any("list-stack-resources" in c for c in wired["commands"])
    assert wired["inference"] == [], "the document test ran with Review Routing on"
    assert wired["cleanups"] == [result["stack_name"]]


def test_an_existing_stack_keeps_its_review_routing_setting(wired):
    """Validate-only mode: the caller owns the stack and its configuration."""
    _structurally_sound("govcloud", wired)
    result = _run("govcloud", wired, existing_stack="idp-someone-elses")
    assert result["success"], result.get("error")
    assert _switch_off_commands(wired) == []


# --- lifecycle --------------------------------------------------------------


def test_stack_is_torn_down_on_success(wired):
    wired["resources"] = dict(CORE)
    result = _run("headless", wired)
    assert wired["cleanups"] == [result["stack_name"]]


def test_stack_is_torn_down_when_validation_fails(wired):
    wired["resources"] = {**CORE, "UserPool": "AWS::Cognito::UserPool"}
    result = _run("headless", wired)
    assert not result["success"]
    assert wired["cleanups"] == [result["stack_name"]]


def test_stack_is_torn_down_when_the_deploy_raises(wired):
    wired["deploy_raises"] = "boom"
    result = _run("headless", wired)
    assert not result["success"]
    assert result["failure_type"] == "deploy"
    assert wired["cleanups"] == [result["stack_name"]]


def test_keep_leaves_the_stack_up(wired):
    wired["resources"] = dict(CORE)
    _run("headless", wired, keep=True)
    assert wired["cleanups"] == []


def test_failed_deploy_status_is_reported_and_not_validated(wired):
    wired["status"] = "ROLLBACK_COMPLETE"
    result = _run("headless", wired)
    assert not result["success"]
    assert result["failure_type"] == "deploy"
    assert "ROLLBACK_COMPLETE" in result["error"]
    assert wired["inference"] == [], "must not run the doc test on a failed deploy"


def test_skip_doc_test_does_not_run_inference(wired):
    wired["resources"] = dict(CORE)
    result = _run("headless", wired, skip_doc_test=True)
    assert result["success"]
    assert wired["inference"] == []
    assert not any("sample document processed" in c for c in result["checks"])


def _structurally_sound(variant_key, wired):
    """Put `wired` in the state that gets `variant_key` past its own checks.

    The document test runs only when the structural assertions found nothing, so
    a test about the document test has to satisfy them first — and each variant
    wants something different: `--headless` requires Cognito to be *gone*, while
    `--govcloud` requires it to be *kept* and hosted on API Gateway. Reaching the
    doc test from a parametrised test means asking the variant rather than
    hardcoding one variant's answer.
    """
    if variant_key == "govcloud":
        wired["resources"] = {**CORE, "UserPool": "AWS::Cognito::UserPool"}
        wired["parameters"] = {"WebUIHosting": "APIGateway"}
    else:
        wired["resources"] = dict(CORE)


#: Every variant whose validator runs the sample-document test. Parametrised
#: over rather than written for `headless` alone: the two validators carry
#: byte-identical doc-test blocks, so a property asserted on one of them is
#: asserted on half the sites that implement it, and the half left uncovered is
#: free to drift. Deleting the reason-forwarding from the `govcloud` block left
#: this whole suite green when only `headless` was exercised.
DOC_TEST_VARIANTS = ["headless", "govcloud"]


@pytest.mark.parametrize("variant_key", DOC_TEST_VARIANTS)
def test_doc_test_failure_fails_the_variant(wired, variant_key):
    """A stub returning a bare `False` carries no reason, and must still fail.

    `inference_failure_reason` tolerates that rather than raising, so the
    variant reports the failure with a placeholder where the reason would go.
    """
    _structurally_sound(variant_key, wired)
    wired["inference_ok"] = False
    result = _run(variant_key, wired)
    assert not result["success"]
    assert "did not process" in result["error"]
    assert "reason not recorded" in result["error"]


@pytest.mark.parametrize("variant_key", DOC_TEST_VARIANTS)
def test_a_doc_test_failure_reports_why_it_failed(wired, variant_key):
    """The reason, not just the verdict.

    `_run_sample_document_test` is the variant's only document assertion, so
    this `error` field is where a reader learns whether the document failed to
    process, produced no output, or produced the wrong output. It used to say
    only "did not process successfully" for all three.
    """
    _structurally_sound(variant_key, wired)
    wired["inference_ok"] = cbd.InferenceTestOutcome(
        False, "no result file at pages/1/result.json after download-results"
    )
    result = _run(variant_key, wired)
    assert not result["success"]
    assert "no result file at pages/1/result.json" in result["error"]


@pytest.mark.parametrize("variant_key", DOC_TEST_VARIANTS)
def test_the_doc_test_actually_ran_for_this_variant(wired, variant_key):
    """Guards the two tests above from asserting about a test that never ran.

    Both reach the doc test only if the variant's structural checks passed, and
    a `_structurally_sound` that stopped being sound for one variant would make
    them fail on the *structural* error instead — still red, so still honest,
    but for the wrong reason. This fails on the setup rather than on the
    property, and names the variant.
    """
    _structurally_sound(variant_key, wired)
    result = _run(variant_key, wired)
    assert result["success"], result.get("error")
    assert wired["inference"], f"{variant_key} never ran the sample-document test"


def test_existing_stack_mode_neither_deploys_nor_tears_down(wired):
    wired["resources"] = dict(CORE)
    result = _run("headless", wired, existing_stack="idp-someone-elses")
    assert result["stack_name"] == "idp-someone-elses"
    assert not any("idp-cli deploy" in c for c in wired["commands"])
    assert wired["cleanups"] == []


def test_report_returns_false_when_any_variant_failed():
    assert tdt._print_report([{"name": "a", "success": True}]) is True
    assert (
        tdt._print_report(
            [{"name": "a", "success": True}, {"name": "b", "success": False}]
        )
        is False
    )


def test_variants_reuse_the_shared_ci_machinery():
    """Guard the no-drift property: this runner must not fork the deploy logic."""
    for attr in (
        "generate_stack_name",
        "create_iam_resources",
        "cleanup_stack",
        "run_command",
        "run_inference_test",
        "switch_off_review_routing",
    ):
        assert hasattr(cbd, attr), f"codebuild_deployment.{attr} went away"


# --- split runs (--phase), for CI runners whose credentials last one hour ------

_GOV_REGION = "us-gov-west-1"


def _phase(wired, tmp_path, phase, *extra):
    state = tmp_path / "state.json"
    argv = ["govcloud", "--region", _GOV_REGION, "--phase", phase]
    argv += ["--state-file", str(state), *extra]
    return tdt.main(argv), state


def _passing_govcloud(wired):
    wired["resources"] = {**CORE, "UserPool": "AWS::Cognito::UserPool"}
    wired["parameters"] = {"WebUIHosting": "APIGateway"}


def test_deploy_phase_records_the_stack_and_leaves_it_up(wired, tmp_path):
    _passing_govcloud(wired)
    rc, state = _phase(wired, tmp_path, "deploy")
    assert rc == 0
    recorded = json.loads(state.read_text())
    assert recorded == {
        "variant": "govcloud",
        "stack_name": "idp-0101-000000-govcloud",
        "region": _GOV_REGION,
    }
    assert wired["cleanups"] == [], "teardown is the teardown phase's job"
    assert wired["inference"] == [], "validation is the test phase's job"


def test_deploy_phase_records_the_stack_even_when_the_deploy_raises(wired, tmp_path):
    """The teardown job must be able to reap a half-made stack."""
    wired["deploy_raises"] = "boom"
    rc, state = _phase(wired, tmp_path, "deploy")
    assert rc == 1
    assert json.loads(state.read_text())["stack_name"] == "idp-0101-000000-govcloud"
    assert wired["cleanups"] == []


def test_deploy_phase_fails_on_a_rolled_back_stack(wired, tmp_path):
    wired["status"] = "ROLLBACK_COMPLETE"
    rc, _ = _phase(wired, tmp_path, "deploy")
    assert rc == 1


def test_test_phase_validates_the_recorded_stack_without_deploying(wired, tmp_path):
    _passing_govcloud(wired)
    _phase(wired, tmp_path, "deploy")
    wired["commands"].clear()
    rc, _ = _phase(wired, tmp_path, "test")
    assert rc == 0
    assert not any("idp-cli deploy" in c for c in wired["commands"])
    assert [i[0] for i in wired["inference"]] == ["idp-0101-000000-govcloud"]
    assert wired["cleanups"] == []


def test_test_phase_fails_when_nothing_was_deployed(wired, tmp_path):
    rc, _ = _phase(wired, tmp_path, "test")
    assert rc == 1


def test_teardown_phase_deletes_only_the_recorded_stack(wired, tmp_path):
    _passing_govcloud(wired)
    _phase(wired, tmp_path, "deploy")
    rc, _ = _phase(wired, tmp_path, "teardown")
    assert rc == 0
    assert wired["cleanups"] == ["idp-0101-000000-govcloud"]


def test_teardown_phase_is_a_noop_when_nothing_was_deployed(wired, tmp_path):
    rc, _ = _phase(wired, tmp_path, "teardown")
    assert rc == 0
    assert wired["cleanups"] == []


def test_teardown_phase_fails_when_resources_are_left_behind(
    wired, tmp_path, monkeypatch
):
    _passing_govcloud(wired)
    _phase(wired, tmp_path, "deploy")
    monkeypatch.setattr(tdt.cbd, "cleanup_stack", lambda r: ["policy still attached"])
    rc, _ = _phase(wired, tmp_path, "teardown")
    assert rc == 1


@pytest.mark.parametrize(
    "stack_name",
    [
        "IDP-govcloud-dev",  # a long-lived stack in the same account
        "idp-0101-000000-govcloud-extra",
        "idp-0101-000000-headless",  # wrong variant for a govcloud run
        "",
    ],
)
def test_teardown_refuses_a_state_file_naming_another_stack(
    wired, tmp_path, stack_name
):
    """Teardown force-deletes what the file names, so the name is checked first."""
    state = tmp_path / "state.json"
    state.write_text(
        json.dumps(
            {"variant": "govcloud", "stack_name": stack_name, "region": _GOV_REGION}
        )
    )
    rc, _ = _phase(wired, tmp_path, "teardown")
    assert rc == 2
    assert wired["cleanups"] == []


def test_teardown_refuses_a_state_file_from_another_region(wired, tmp_path):
    _passing_govcloud(wired)
    _phase(wired, tmp_path, "deploy")
    rc = tdt.main(
        [
            "govcloud",
            "--region",
            "us-gov-east-1",
            "--phase",
            "teardown",
            "--state-file",
            str(tmp_path / "state.json"),
        ]
    )
    assert rc == 2
    assert wired["cleanups"] == []


@pytest.mark.parametrize("extra", [["--keep"], ["--stack-name", "idp-x"]])
def test_phase_rejects_arguments_that_would_bypass_the_state_file(
    wired, tmp_path, extra
):
    rc, _ = _phase(wired, tmp_path, "deploy", *extra)
    assert rc == 2
    assert not any("idp-cli deploy" in c for c in wired["commands"])


def test_a_variant_whose_stack_is_left_standing_fails(wired, monkeypatch):
    # The variant passed; its stack delete did not complete, so it fails (#2753).
    wired["resources"] = dict(CORE)
    finding = "stack idp-0101-000000-headless was not deleted: final status X"
    monkeypatch.setattr(
        tdt.cbd,
        "cleanup_stack",
        lambda r: tdt.cbd.TeardownFindings(
            [finding], stack_deleted=False, stack_finding=finding
        ),
    )
    result = _run("headless", wired)
    assert result["success"] is False
    assert result["failure_type"] == "teardown"
    assert result["error"] == finding
