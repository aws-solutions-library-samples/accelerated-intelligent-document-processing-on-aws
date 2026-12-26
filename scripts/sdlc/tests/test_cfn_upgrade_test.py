# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Offline tests for the CloudFormation in-place upgrade test driver.

`cfn_upgrade_test.py` deploys a real release with an extension and upgrades it, so
what can be checked without AWS is what decides whether a green run means
anything:

  * the release it starts from is the published one: the pointer, the
    version-pinned template, the release's own catalog and an extension template
    that really is that release's, each refused when inconsistent;
  * the refusal of the premature update is judged on what the migration page
    promises -- ImageBootstrapPreflight first, naming the extension stack and each
    export, nothing guarded touched before it, rolled back -- and on nothing looser;
  * which exports the refusal must name is computed from the two templates, and
    the build's own extension imports none of the exports the build changes;
  * the shim, neutraliser and leftover judgements read the shapes Lambda,
    CloudFormation and the neutraliser's log produce;
  * a failed phase tears down extension first, and a preflight that refused tears
    nothing down;
  * the Makefile target refuses to run without the template URL.
"""

import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import cfn_upgrade_test as cut
import codebuild_deployment as cbd
import pytest

from idp_feature_sdk.host_values import load_template_text

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
STACK = "xc-cfnup-1"
EXT = f"{STACK}-feature-docs-by-status"
T0 = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)


def _t(seconds: int) -> datetime:
    return T0 + timedelta(seconds=seconds)


# -- names, URLs, templates ----------------------------------------------------------


@pytest.mark.parametrize("name", ["xc-cfnup-1", "idp-1222-060000", "A1"])
def test_a_usable_stack_name_passes(name):
    assert cut.validate_stack_name(name) == []


@pytest.mark.parametrize("name", ["1abc", "has_underscore", "x" * 26, ""])
def test_an_unusable_stack_name_is_refused(name):
    assert cut.validate_stack_name(name)


def test_a_name_that_differs_from_the_work_directorys_run_is_refused():
    assert cut.stored_name_problems({"stackName": "a"}, "b")
    assert cut.stored_name_problems({"stackName": "a"}, "a") == []
    assert cut.stored_name_problems({}, "a") == []


@pytest.mark.parametrize(
    "url, expected",
    [
        (
            "https://s3.us-west-2.amazonaws.com/b-us-west-2/xc/idp-main.yaml",
            ("b-us-west-2", "xc/idp-main.yaml"),
        ),
        (
            "https://b.s3.us-east-1.amazonaws.com/p/q/idp-main.yaml",
            ("b", "p/q/idp-main.yaml"),
        ),
    ],
)
def test_s3_location_reads_both_url_styles(url, expected):
    assert cut.s3_location(url) == expected


@pytest.mark.parametrize(
    "url", ["http://s3.us-west-2.amazonaws.com/b/k", "https://example.com/b/k", ""]
)
def test_s3_location_refuses_anything_else(url):
    with pytest.raises(ValueError):
        cut.s3_location(url)


def test_the_extension_template_sits_beside_the_main_template():
    assert cut.extension_template_url(
        "https://s3.r.amazonaws.com/b/xc/idp-main.yaml", "docs-by-status"
    ) == ("https://s3.r.amazonaws.com/b/xc/extensions/docs-by-status/template.yaml")


def test_template_version_reads_the_description():
    assert cut.template_version({"Description": "IDP (SO9027) (v0.6.18)"}) == "0.6.18"
    assert cut.template_version({"Description": "x (v0.7.0.dev1)"}) == "0.7.0.dev1"
    assert cut.template_version({"Description": "no version"}) is None


@pytest.fixture(scope="module")
def build_template():
    return load_template_text((REPO_ROOT / "template.yaml").read_text())


#: The shape of a 0.6.18 extension template, as SAM packages it (long form).
OLD_EXTENSION = {
    "Resources": {
        "Role": {
            "Properties": {
                "Policies": [
                    {
                        "Resource": {
                            "Fn::ImportValue": {
                                "Fn::Sub": "${MainStackName}-RegisterFeatureFunctionArn"
                            }
                        }
                    }
                ]
            }
        },
        "Fn": {
            "Properties": {
                "Table": {"Fn::ImportValue": {"Fn::Sub": "${MainStackName}-Tracking"}}
            }
        },
    },
    "Outputs": {"InstalledVersion": {"Value": "0.2.2"}},
}


def test_the_build_template_names_the_feature_platform_exports_it_changes(
    build_template,
):
    changing = cut.changing_export_suffixes(build_template)
    assert "RegisterFeatureFunctionArn" in changing
    assert all("${" not in c for c in changing)


def test_the_expected_importers_are_the_changing_exports_the_extension_imports(
    build_template,
):
    assert cut.imported_export_suffixes(OLD_EXTENSION) == [
        "RegisterFeatureFunctionArn",
        "Tracking",
    ]
    assert cut.expected_importers(OLD_EXTENSION, build_template) == [
        "RegisterFeatureFunctionArn"
    ]


def test_the_builds_own_extension_imports_none_of_the_exports_the_build_changes(
    build_template,
):
    """The migration page's premise: a current extension can be updated first
    because it imports nothing the main stack's update changes."""
    sample = load_template_text(
        (
            REPO_ROOT / "feature-platform" / "sample-feature" / "template.yaml"
        ).read_text()
    )
    assert cut.imported_export_suffixes(sample)
    assert cut.expected_importers(sample, build_template) == []


def test_a_console_update_keeps_every_parameter_the_new_template_still_declares():
    params = cut.previous_value_parameters(["A", "Gone", "B"], ["A", "B", "New"])
    assert params == [
        {"ParameterKey": "A", "UsePreviousValue": True},
        {"ParameterKey": "B", "UsePreviousValue": True},
    ]


# -- idp-cli upgrade check -----------------------------------------------------------

REFUSAL = (
    f"✗ {STACK}-RegisterFeatureFunctionArn is imported by {EXT}. This release "
    "changes that export's value, and CloudFormation cannot update an export "
    "while it is imported, so the stack's preflight would refuse the update."
)


def test_upgrade_check_naming_the_extension_is_read_as_naming_it():
    v = cut.upgrade_check_verdict(
        REFUSAL, 1, STACK, EXT, ["RegisterFeatureFunctionArn"]
    )
    assert v == {
        "refused": True,
        "named": ["RegisterFeatureFunctionArn"],
        "missing": [],
        "unlisted": False,
    }


def test_a_wrapped_refusal_still_names_it():
    wrapped = REFUSAL.replace(" is imported by ", " is\n   imported by ")
    v = cut.upgrade_check_verdict(
        wrapped, 1, STACK, EXT, ["RegisterFeatureFunctionArn"]
    )
    assert v["named"] == ["RegisterFeatureFunctionArn"]


def test_a_refusal_naming_another_importer_does_not_count():
    other = REFUSAL.replace(EXT, f"{STACK}-something-else")
    v = cut.upgrade_check_verdict(other, 1, STACK, EXT, ["RegisterFeatureFunctionArn"])
    assert v["missing"] == ["RegisterFeatureFunctionArn"]


def test_a_check_that_could_not_list_importers_says_so():
    text = (
        "⚠ the importers of the exports this release changes cannot be listed "
        "(AccessDenied); the stack's own preflight checks them"
    )
    v = cut.upgrade_check_verdict(text, 0, STACK, EXT, ["RegisterFeatureFunctionArn"])
    assert v["unlisted"] and not v["refused"]


def test_to_shim_count_reads_the_plan_line():
    text = (
        "Stack x: UPDATE_COMPLETE, deployed release 0.6.18, template release 0.7.0.\n"
        "The update replaces 37 previous-release functions that back custom\n"
        "resources."
    )
    assert cut.to_shim_count(text) == 37
    assert cut.to_shim_count("Stack x: nothing") is None


# -- the refused update --------------------------------------------------------------


def _ev(seconds, logical, status, rtype="AWS::IAM::Role", reason="") -> Dict[str, Any]:
    return {
        "Timestamp": _t(seconds),
        "LogicalResourceId": logical,
        "ResourceStatus": status,
        "ResourceType": rtype,
        "ResourceStatusReason": reason,
    }


PREFLIGHT_REASON = (
    "Received response status [FAILED] from custom resource. Message returned: "
    "BootstrapError: This release changes the value of exports that other stacks "
    f"import, and CloudFormation cannot update an export while it is imported. "
    f"{STACK}-RegisterFeatureFunctionArn is imported by {EXT}. Update those stacks "
    "to this release first. Then update this stack. Nothing was changed. (log)"
)


def _refused_update() -> List[Dict[str, Any]]:
    events = [
        _ev(0, STACK, "UPDATE_IN_PROGRESS", "AWS::CloudFormation::Stack"),
        _ev(5, "ImageBootstrapRole", "CREATE_COMPLETE"),
        _ev(10, "ImageBootstrapFunction", "CREATE_COMPLETE", "AWS::Lambda::Function"),
        _ev(
            20,
            "ImageBootstrapPreflight",
            "CREATE_FAILED",
            "Custom::IdpImageBootstrap",
            PREFLIGHT_REASON,
        ),
        _ev(21, STACK, "UPDATE_ROLLBACK_IN_PROGRESS", "AWS::CloudFormation::Stack"),
        _ev(90, STACK, "UPDATE_ROLLBACK_COMPLETE", "AWS::CloudFormation::Stack"),
    ]
    return events


def test_the_promised_refusal_passes():
    assert (
        cut.premature_update_problems(
            _refused_update(), STACK, EXT, ["RegisterFeatureFunctionArn"]
        )
        == []
    )


def test_events_in_any_order_are_read_the_same():
    events = list(reversed(_refused_update()))
    assert (
        cut.premature_update_problems(
            events, STACK, EXT, ["RegisterFeatureFunctionArn"]
        )
        == []
    )


def test_a_refusal_from_another_resource_is_not_the_preflights():
    events = _refused_update()
    events.insert(
        3, _ev(15, "TrackingTable", "UPDATE_FAILED", "AWS::DynamoDB::Table", "boom")
    )
    problems = cut.premature_update_problems(
        events, STACK, EXT, ["RegisterFeatureFunctionArn"]
    )
    assert any("first resource to fail was TrackingTable" in p for p in problems)


def test_a_refusal_that_does_not_name_the_extension_fails():
    events = _refused_update()
    events[3]["ResourceStatusReason"] = PREFLIGHT_REASON.replace(EXT, "other-stack")
    problems = cut.premature_update_problems(
        events, STACK, EXT, ["RegisterFeatureFunctionArn"]
    )
    assert any("does not name" in p for p in problems)


def test_a_refusal_must_say_nothing_was_changed():
    events = _refused_update()
    events[3]["ResourceStatusReason"] = PREFLIGHT_REASON.replace(
        "Nothing was changed.", ""
    )
    problems = cut.premature_update_problems(
        events, STACK, EXT, ["RegisterFeatureFunctionArn"]
    )
    assert any("Nothing was changed" in p for p in problems)


def test_every_expected_export_must_be_named():
    problems = cut.premature_update_problems(
        _refused_update(),
        STACK,
        EXT,
        ["RegisterFeatureFunctionArn", "ApplyFeatureConfigPresetFunctionArn"],
    )
    assert len(problems) == 1 and "ApplyFeatureConfigPresetFunctionArn" in problems[0]


@pytest.mark.parametrize(
    "rtype",
    ["AWS::Lambda::Function", "Custom::Thing", "AWS::CloudFormation::CustomResource"],
)
def test_a_guarded_resource_completed_before_the_refusal_fails(rtype):
    events = _refused_update()
    events.insert(2, _ev(8, "SomethingElse", "UPDATE_COMPLETE", rtype))
    problems = cut.premature_update_problems(
        events, STACK, EXT, ["RegisterFeatureFunctionArn"]
    )
    assert any("SomethingElse" in p for p in problems)


def test_a_role_or_one_put_back_during_the_rollback_is_not_a_change():
    events = _refused_update()
    events.append(_ev(40, "OldFn", "UPDATE_COMPLETE", "AWS::Lambda::Function"))
    events.append(_ev(30, "SomeRole", "CREATE_COMPLETE", "AWS::IAM::Role"))
    assert (
        cut.premature_update_problems(
            events, STACK, EXT, ["RegisterFeatureFunctionArn"]
        )
        == []
    )


def test_an_update_that_did_not_roll_back_fails():
    events = [
        e
        for e in _refused_update()
        if e["ResourceStatus"] != "UPDATE_ROLLBACK_COMPLETE"
    ]
    problems = cut.premature_update_problems(
        events, STACK, EXT, ["RegisterFeatureFunctionArn"]
    )
    assert any("UPDATE_ROLLBACK_COMPLETE" in p for p in problems)


def test_an_update_where_nothing_failed_fails():
    events = [_ev(0, STACK, "UPDATE_COMPLETE", "AWS::CloudFormation::Stack")]
    problems = cut.premature_update_problems(
        events, STACK, EXT, ["RegisterFeatureFunctionArn"]
    )
    assert "no resource failed before the rollback" in problems


# -- after the upgrade ---------------------------------------------------------------


def test_resource_ran_wants_a_completion_in_this_update():
    events = [
        _ev(-100, "UpgradeNeutraliser", "CREATE_COMPLETE", "Custom::X"),
        _ev(50, "UpgradeNeutraliser", "CREATE_IN_PROGRESS", "Custom::X"),
    ]
    assert cut.resource_ran(events, "UpgradeNeutraliser", T0) is None
    events.append(_ev(60, "UpgradeNeutraliser", "CREATE_COMPLETE", "Custom::X"))
    assert cut.resource_ran(events, "UpgradeNeutraliser", T0) == "CREATE_COMPLETE"


def test_the_neutraliser_record_counts_what_it_shimmed():
    record = "neutralise: " + json.dumps(
        {"shimmed": [{"name": "a"}, {"name": "b"}], "targets": []}
    )
    assert cut.neutraliser_shimmed(["other line", f"[WARNING] x {record}\n"]) == 2
    assert cut.neutraliser_shimmed(["restore: {}"]) is None
    assert cut.neutraliser_shimmed(["neutralise: {not json"]) is None


def test_a_shimmed_function_is_found_by_its_handler_or_its_layer():
    functions = [
        {"FunctionName": f"{STACK}-A", "Handler": "idp_upgrade_shim.h_index_dhandler"},
        {
            "FunctionName": f"{EXT}-B",
            "Handler": "index.handler",
            "Layers": [{"Arn": f"arn:l:layer:{EXT}-idp-upgrade-shim:3"}],
        },
        {"FunctionName": f"{STACK}-C", "Handler": "index.handler", "Layers": []},
        {"FunctionName": "other-D", "Handler": "idp_upgrade_shim.h_x"},
    ]
    assert cut.shimmed_functions(functions, f"{STACK}-") == [f"{STACK}-A", f"{EXT}-B"]


@pytest.mark.parametrize(
    "name, owned",
    [
        (STACK, True),
        (f"{STACK}-PATTERNSTACK-1", True),
        (EXT, True),
        (f"{STACK}-iam", False),
        (f"{STACK}-iam-CloudFormationServiceRole-1", False),
        (f"{STACK}-PermissionsBoundary", False),
        (f"{STACK}2-x", False),
        ("idp-other", False),
    ],
)
def test_only_the_runs_own_names_are_owned(name, owned):
    assert cut.owned_by_run(name, STACK) is owned


def test_bucket_names_are_owned_case_folded():
    assert cut.owned_by_run(f"{STACK}-inputbucket-abc", STACK.upper(), lower=True)


@pytest.mark.parametrize(
    "name, owned",
    [
        (f"/{STACK}/lambda/X", True),
        (f"/{EXT}/lambda/UiDeployerFunction", True),
        (f"/aws/lambda/{STACK}-Fn", True),
        (f"{STACK}-UpgradeNeutraliserFunctionLogGroup-ABC", True),
        (f"/{STACK}2/lambda/X", False),
        (f"/aws/lambda/{STACK}-iam-x", False),
        ("/aws/codebuild/x", False),
    ],
)
def test_only_the_runs_log_groups_are_owned(name, owned):
    assert cut.owned_log_group(name, STACK) is owned


def test_the_summary_leads_with_the_findings():
    text = cut.summarise(
        {
            "status": "FAIL",
            "stackName": STACK,
            "region": "us-west-2",
            "fromVersion": "0.6.18",
            "toVersion": "0.7.0",
            "extensionId": "docs-by-status",
            "extensionStack": EXT,
            "fromExtensionVersion": "0.2.2",
            "toExtensionVersion": "0.2.6",
            "findings": ["verify: broke"],
            "notes": ["ListImports refused"],
            "premature": "refused by ImageBootstrapPreflight: x",
            "leftovers": [],
            "phases": [{"phase": "verify", "status": "FAIL", "seconds": 60}],
        }
    )
    assert text.splitlines()[0] == "CloudFormation upgrade test: FAIL"
    assert text.index("✗ verify: broke") < text.index("Phases:")
    assert "⚠ ListImports refused" in text
    assert "0.6.18 -> 0.7.0" in text and "0.2.2 -> 0.2.6" in text
    assert "Leftovers after teardown: 0" in text


# -- the release it starts from ------------------------------------------------------

BASE = "https://s3.us-west-2.amazonaws.com/aws-ml-blog-us-west-2/artifacts/genai-idp"
EXT_TEMPLATE = (
    "Resources:\n  F:\n    Properties:\n      CodeUri: s3://aws-ml-blog-us-west-2/"
    "artifacts/genai-idp/0.6.18/abc\nOutputs:\n  InstalledVersion:\n"
    "    Value: 0.2.2\n"
)


def _published(**override):
    objects = {
        f"{BASE}/idp-main-latest.json": json.dumps(
            {"version": "0.6.18", "templateUrl": f"{BASE}/idp-main_0.6.18.yaml"}
        ),
        f"{BASE}/idp-main_0.6.18.yaml": "Description: IDP (SO9027) (v0.6.18)\n",
        f"{BASE}/0.6.18/config_library/catalog.json": json.dumps(
            {
                "features": [
                    {
                        "featureId": "docs-by-status",
                        "latestVersion": "0.2.2",
                        "artifactBucket": "aws-ml-blog-us-west-2",
                        "artifactPrefix": "artifacts/genai-idp/extensions/docs-by-status",
                    }
                ]
            }
        ),
        f"{BASE}/extensions/docs-by-status/template.yaml": EXT_TEMPLATE,
    }
    objects.update(override)
    read = []

    def fetch(url):
        read.append(url)
        if url not in objects:
            raise AssertionError(f"unexpected read of {url}")
        return objects[url].encode()

    return fetch, read


def test_the_newest_release_and_its_extension_are_resolved():
    fetch, read = _published()
    source = cbd.resolve_cfn_upgrade_from("us-west-2", "docs-by-status", fetch=fetch)
    assert source["version"] == "0.6.18"
    assert source["template_url"] == f"{BASE}/idp-main_0.6.18.yaml"
    assert source["extension"]["version"] == "0.2.2"
    assert source["extension"]["artifact_bucket"] == "aws-ml-blog-us-west-2"
    assert source["extension"]["template_text"] == EXT_TEMPLATE
    # The pointer is read once, first.
    assert read[0].endswith("idp-main-latest.json") and len(read) == 4


def test_a_pinned_version_reads_no_pointer():
    fetch, read = _published()
    cbd.resolve_cfn_upgrade_from(
        "us-west-2", "docs-by-status", version="0.6.18", fetch=fetch
    )
    assert not any(u.endswith("latest.json") for u in read)


def test_a_pointer_that_names_another_key_is_refused():
    fetch, _ = _published(
        **{
            f"{BASE}/idp-main-latest.json": json.dumps(
                {"version": "0.6.18", "templateUrl": f"{BASE}/idp-main.yaml"}
            )
        }
    )
    with pytest.raises(ValueError, match="not the release's own key"):
        cbd.resolve_cfn_upgrade_from("us-west-2", "docs-by-status", fetch=fetch)


def test_a_template_of_another_release_is_refused():
    fetch, _ = _published(
        **{f"{BASE}/idp-main_0.6.18.yaml": "Description: (v0.6.17)\n"}
    )
    with pytest.raises(ValueError, match="names release '0.6.17'"):
        cbd.resolve_cfn_upgrade_from("us-west-2", "docs-by-status", fetch=fetch)


def test_an_extension_template_of_a_later_release_is_refused():
    """The extension template is version-free: once the next release is
    published it is that release's, and installing it would test the wrong pair."""
    later = EXT_TEMPLATE.replace("0.2.2", "0.2.6")
    fetch, _ = _published(**{f"{BASE}/extensions/docs-by-status/template.yaml": later})
    with pytest.raises(ValueError, match="another release's"):
        cbd.resolve_cfn_upgrade_from("us-west-2", "docs-by-status", fetch=fetch)


def test_an_extension_template_without_the_releases_artifacts_is_refused():
    other = EXT_TEMPLATE.replace("/0.6.18/", "/0.7.0/")
    fetch, _ = _published(**{f"{BASE}/extensions/docs-by-status/template.yaml": other})
    with pytest.raises(ValueError, match="references no artifact of release 0.6.18"):
        cbd.resolve_cfn_upgrade_from("us-west-2", "docs-by-status", fetch=fetch)


def test_a_release_without_the_extension_is_refused():
    fetch, _ = _published(
        **{f"{BASE}/0.6.18/config_library/catalog.json": json.dumps({"features": []})}
    )
    with pytest.raises(ValueError, match="lists no published docs-by-status"):
        cbd.resolve_cfn_upgrade_from("us-west-2", "docs-by-status", fetch=fetch)


def test_a_region_with_no_release_bucket_is_refused():
    with pytest.raises(ValueError, match="no published release bucket"):
        cbd.resolve_cfn_upgrade_from(
            "ap-south-2", "docs-by-status", fetch=lambda u: b""
        )


# -- the run -------------------------------------------------------------------------


def _settings(tmp_path, **kw):
    return cut.Settings(
        stack_name=STACK,
        admin_email="a@example.com",
        region="us-west-2",
        work_dir=tmp_path,
        to_template_url="https://s3.us-west-2.amazonaws.com/b/xc/idp-main.yaml",
        to_extension_template_url="https://s3.us-west-2.amazonaws.com/b/xc/extensions/docs-by-status/template.yaml",
        **kw,
    )


def _scripted(run, fail=None):
    order = []

    def make(name):
        def phase():
            order.append(name)
            if name == "preflight":
                run.preflight_passed = name != fail
            if name == "deploy-from":
                run.ctx["deployStarted"] = run.ctx["created"] = True
            if name == "install-extension":
                run.ctx["extensionStarted"] = True
            if name == "leftover-check":
                run.ctx["leftovers"] = []
            if name == fail:
                raise cut.PhaseFailed("boom")
            return "ok"

        return phase

    for name in cut.PHASES:
        setattr(run, "phase_" + name.replace("-", "_"), make(name))
    return order


def test_a_failed_phase_deletes_the_extension_before_the_main_stack(tmp_path):
    run = cut.Run(_settings(tmp_path))
    order = _scripted(run, fail="seed")
    assert run.execute() == 1
    assert order[order.index("seed") + 1 :] == [
        "delete-extension",
        "delete-main",
        "sweep",
        "leftover-check",
    ]
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["status"] == "FAIL"
    assert (
        (tmp_path / "summary.txt")
        .read_text()
        .startswith("CloudFormation upgrade test: FAIL")
    )


def test_a_refused_preflight_tears_nothing_down(tmp_path):
    run = cut.Run(_settings(tmp_path))
    order = _scripted(run, fail="preflight")
    assert run.execute() == 1
    assert order == ["preflight"]


def test_keep_stops_before_the_teardown(tmp_path):
    run = cut.Run(_settings(tmp_path, keep=True))
    order = _scripted(run)
    assert run.execute() == 0
    assert "delete-main" not in order and order[-1] == "verify"
    assert json.loads((tmp_path / "result.json").read_text())["status"] == "STOPPED"


def test_a_passing_run_runs_every_phase_in_order(tmp_path):
    run = cut.Run(_settings(tmp_path))
    order = _scripted(run)
    assert run.execute() == 0
    assert tuple(order) == cut.PHASES


def test_the_argv_defaults_the_extension_template_beside_the_main_one(tmp_path):
    s = cut.parse_args(
        [
            "--stack-name",
            STACK,
            "--to-template-url",
            "https://s3.us-west-2.amazonaws.com/b/xc/idp-main.yaml",
            "--work-dir",
            str(tmp_path),
        ]
    )
    assert s.to_extension_template_url.endswith(
        "/xc/extensions/docs-by-status/template.yaml"
    )
    assert s.admin_email == cbd.SUPPRESS_INVITE_ADMIN_EMAIL


def test_the_make_target_refuses_without_a_template_url():
    proc = subprocess.run(
        ["make", "-s", "stacktest-cfn-upgrade"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "TO_TEMPLATE_URL is not set" in proc.stderr


def test_a_failing_cli_command_logs_its_stdout_once_and_reports_its_tail(
    tmp_path, monkeypatch
):
    # The inherited wrapper appends the CLI's stdout to the log, so this driver's
    # override must not append it again.
    run = cut.Run(_settings(tmp_path))

    def sh(cmd, log, timeout=0, check=True):
        return subprocess.CompletedProcess(
            cmd, 1, stdout="Stack update failed: UPDATE_ROLLBACK_COMPLETE\n"
        )

    monkeypatch.setattr(run, "sh", sh)
    with pytest.raises(cut.PhaseFailed) as failed:
        run.idp_cli("deploy", "--stack-name", STACK, log="update-main.log")
    assert str(failed.value).endswith("Stack update failed: UPDATE_ROLLBACK_COMPLETE")
    log = (tmp_path / "logs" / "update-main.log").read_text()
    assert log.count("UPDATE_ROLLBACK_COMPLETE") == 1


def _write_log(run, name, text):
    (run.work / "logs" / name).write_text(text)


class _S3:
    def put_object(self, **kw):
        return {}


def test_a_failed_extension_install_reports_its_log_tail(tmp_path, monkeypatch):
    run = cut.Run(_settings(tmp_path))
    run.ctx["source"] = {
        "extension": {
            "template_text": "Resources: {}",
            "artifact_bucket": "b",
            "version": "0.2.7",
        }
    }
    monkeypatch.setattr(run, "boto", lambda service: _S3())

    def feature_cli(*args, log):
        _write_log(run, log, "Error: the extension template was refused\n")
        return 1

    monkeypatch.setattr(run, "feature_cli", feature_cli)
    monkeypatch.setattr(
        run, "wait_stack", lambda name, timeout=None: "ROLLBACK_COMPLETE"
    )
    with pytest.raises(cut.PhaseFailed) as failed:
        run.phase_install_extension()
    assert str(failed.value).endswith("Error: the extension template was refused")


def test_a_failed_extension_update_reports_its_log_tail(tmp_path, monkeypatch):
    run = cut.Run(_settings(tmp_path))
    run.ctx["toExtensionVersion"] = "0.2.8"
    monkeypatch.setattr(run, "outputs", lambda name: {"InstalledVersion": "0.2.7"})

    def feature_cli(*args, log):
        _write_log(run, log, "Error: the extension update was refused\n")
        return 1

    monkeypatch.setattr(run, "feature_cli", feature_cli)
    monkeypatch.setattr(
        run, "wait_stack", lambda name, timeout=None: "UPDATE_ROLLBACK_COMPLETE"
    )
    with pytest.raises(cut.PhaseFailed) as failed:
        run.phase_update_extension()
    assert str(failed.value).endswith("Error: the extension update was refused")


def _fake_upgrade_check(run, monkeypatch, code, text):
    def upgrade_check(log):
        _write_log(run, f"{log}.stdout", text)
        return code, text

    monkeypatch.setattr(run, "upgrade_check", upgrade_check)


def test_a_premature_update_the_check_passed_reports_its_output(tmp_path, monkeypatch):
    run = cut.Run(_settings(tmp_path))
    run.ctx.update(
        expectedImporters=["ExportA"],
        prematureStartedAt=datetime.now(timezone.utc).isoformat(),
        fromVersion="0.7.0",
        fromExtensionVersion="0.2.7",
    )
    _fake_upgrade_check(
        run, monkeypatch, 0, "Upgrade check passed: nothing to wait for"
    )
    monkeypatch.setattr(
        cut,
        "upgrade_check_verdict",
        lambda *a: {"unlisted": False, "refused": False, "missing": []},
    )
    monkeypatch.setattr(run, "stack", lambda name=None: {})
    monkeypatch.setattr(
        run, "wait_stack", lambda name, timeout=None: "UPDATE_ROLLBACK_COMPLETE"
    )
    monkeypatch.setattr(run, "stack_events", lambda name, since: [])
    monkeypatch.setattr(
        cut, "premature_update_problems", lambda *a: ["the preflight did not refuse"]
    )
    monkeypatch.setattr(cut, "template_version", lambda stack: "0.7.0")
    monkeypatch.setattr(run, "extension_problems", lambda *a, **kw: ([], None))
    with pytest.raises(cut.PhaseFailed) as failed:
        run.phase_premature_update()
    # A compound failure: the tail comes after every one-line problem.
    problems, _, tail = str(failed.value).partition("\nlast lines of ")
    assert "must wait for the extension" in problems
    assert problems.endswith("the preflight did not refuse")
    assert tail.endswith("Upgrade check passed: nothing to wait for")


def test_an_upgrade_check_still_refusing_reports_its_output(tmp_path, monkeypatch):
    run = cut.Run(_settings(tmp_path))
    run.ctx["toVersion"] = "0.7.1"
    monkeypatch.setattr(run, "stack", lambda name=None: {})
    monkeypatch.setattr(cut, "template_version", lambda stack: "0.7.0")
    _fake_upgrade_check(run, monkeypatch, 1, "Refused: an extension imports ExportA")
    with pytest.raises(cut.PhaseFailed) as failed:
        run.phase_update_main()
    assert str(failed.value).endswith("Refused: an extension imports ExportA")


def test_an_upgrade_check_after_with_no_refusal_lines_reports_its_output(
    tmp_path, monkeypatch
):
    run = cut.Run(_settings(tmp_path))
    _fake_upgrade_check(run, monkeypatch, 1, "Upgrade blocked: reworded reason")
    with pytest.raises(cut.PhaseFailed) as failed:
        run.phase_upgrade_check_after()
    assert str(failed.value).endswith("Upgrade blocked: reworded reason")


def test_an_upgrade_check_after_names_its_refusal_lines(tmp_path, monkeypatch):
    run = cut.Run(_settings(tmp_path))
    _fake_upgrade_check(run, monkeypatch, 1, "header\n  \u2717 ExportA is imported\n")
    with pytest.raises(cut.PhaseFailed) as failed:
        run.phase_upgrade_check_after()
    assert str(failed.value).endswith("\u2717 ExportA is imported")
