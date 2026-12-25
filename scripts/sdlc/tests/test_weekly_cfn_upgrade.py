# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The weekly CloudFormation-upgrade schedule (``IDP_RUN_CFN_UPGRADE=true``).

Pinned here, offline:

* the variable counts on a scheduled pipeline only, and is refused beside every
  other schedule selector, in both directions, because the run replaces the
  primary suite and so does each weekly Terraform run;
* the choice reaches the build in ``ci_run_options.json`` and is read back there;
* the run is labelled in the summary, the failure email and both Slack posts, and
  leaves the UX review stack, the dependency audit, the edge sweep and the nightly
  story jobs alone;
* the build resolves the release before publishing, runs the driver against the
  template it published with the run's service role and boundary and the build's
  time budget, and deletes the run's IAM only once the stack is gone;
* the CI role may call ListImports, which `idp-cli upgrade check` needs to name the
  extension.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import cfn_upgrade_test as cut
import codebuild_deployment as cbd
import pytest
import yaml

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
CI_CONFIG = REPO_ROOT / ".gitlab-ci.yml"
PIPELINE_TEMPLATE = REPO_ROOT / "scripts" / "sdlc" / "cfn" / "codepipeline-s3.yml"
LABEL = "WEEKLY CLOUDFORMATION UPGRADE RUN"
VAR = "IDP_RUN_CFN_UPGRADE"
TEMPLATE = "https://s3.us-east-1.amazonaws.com/b-us-east-1/codebuild-x/idp-main.yaml"
SOURCE = {
    "version": "0.6.18",
    "template_url": "https://s3/rel/idp-main_0.6.18.yaml",
    "pointer_url": "https://s3/rel/idp-main-latest.json",
    "extension": {"version": "0.2.2"},
}

#: The other selectors of what a scheduled run does, as each job-side function
#: names them, and the function that reads each weekly Terraform one.
OTHER_WEEKLY = {
    "IDP_RUN_TERRAFORM_MIGRATION": "terraform_migration_requested",
    "IDP_RUN_TERRAFORM_UPGRADE": "terraform_upgrade_requested",
    "IDP_RUN_TERRAFORM_NO_CLOUDFORMATION": "terraform_no_cloudformation_requested",
}
BUILD_REFUSALS = {
    "IDP_RUN_TERRAFORM_MIGRATION": "terraform_migration_unsupported_reason",
    "IDP_RUN_TERRAFORM_UPGRADE": "terraform_upgrade_unsupported_reason",
    "IDP_RUN_TERRAFORM_NO_CLOUDFORMATION": "terraform_no_cloudformation_unsupported_reason",
}


@pytest.fixture
def itd():
    import integration_test_deployment as module

    return module


@pytest.fixture(scope="module")
def config():
    return yaml.safe_load(CI_CONFIG.read_text(encoding="utf-8"))


# -- the job side ------------------------------------------------------------------


@pytest.mark.parametrize("source", ["merge_request_event", "push", "web", ""])
def test_the_variable_counts_on_a_schedule_only(itd, source):
    assert (
        itd.cfn_upgrade_requested({VAR: "true", "CI_PIPELINE_SOURCE": source}) is False
    )


def test_a_schedule_carrying_it_requests_the_run(itd):
    assert itd.cfn_upgrade_requested({VAR: " TRUE ", "CI_PIPELINE_SOURCE": "schedule"})
    assert not itd.cfn_upgrade_requested(
        {VAR: "false", "CI_PIPELINE_SOURCE": "schedule"}
    )


@pytest.mark.parametrize(
    "clash",
    [
        {"IDP_RUN_PROBES": "true"},
        {"IDP_TEST_REGION": "eu-central-1"},
        {"IDP_IAC": "terraform"},
        *({name: "true"} for name in OTHER_WEEKLY),
    ],
)
def test_it_is_refused_beside_another_selector(itd, clash):
    env = {VAR: "true", "CI_PIPELINE_SOURCE": "schedule", **clash}
    with pytest.raises(ValueError, match="cannot be combined"):
        itd.cfn_upgrade_requested(env)


@pytest.mark.parametrize("other, reader", sorted(OTHER_WEEKLY.items()))
def test_each_weekly_terraform_run_refuses_it_in_turn(itd, other, reader):
    env = {other: "true", "CI_PIPELINE_SOURCE": "schedule"}
    assert getattr(itd, reader)(env) is True
    with pytest.raises(ValueError, match=VAR):
        getattr(itd, reader)({**env, VAR: "true"})


def test_the_choice_travels_in_the_run_options(itd, tmp_path):
    options = itd.write_ci_run_options(
        str(tmp_path / "o.json"),
        environ={VAR: "true", "CI_PIPELINE_SOURCE": "schedule"},
    )
    assert options["cfn_upgrade"] is True
    assert cbd.cfn_upgrade_mode(environ={}, options=options) is True
    assert cbd.cfn_upgrade_mode(environ={}, options={"cfn_upgrade": False}) is False
    plain = itd.write_ci_run_options(
        str(tmp_path / "p.json"), environ={"CI_PIPELINE_SOURCE": "schedule"}
    )
    assert plain["cfn_upgrade"] is False


def test_main_watches_the_run_as_long_as_the_build_can_run(itd, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CI_PIPELINE_SOURCE", "schedule")
    monkeypatch.setenv(VAR, "true")
    seen: list[dict] = []
    monkeypatch.setattr(itd, "create_deployment_package", lambda *a, **k: None)
    monkeypatch.setattr(itd, "upload_to_s3", lambda *a, **k: "v1")
    monkeypatch.setattr(itd, "monitor_pipeline", lambda *a, **k: seen.append(k) or True)
    with pytest.raises(SystemExit):
        itd.main()
    assert seen == [
        {
            "max_wait": itd.CFN_UPGRADE_RUN_MONITOR_MAX_WAIT_SECONDS,
            "handoff_after": itd.CFN_UPGRADE_RUN_MONITOR_HANDOFF_SECONDS,
        }
    ]
    written = json.loads((tmp_path / itd.CI_RUN_OPTIONS_FILE).read_text())
    assert written["cfn_upgrade"] is True


def test_main_stops_when_the_run_options_cannot_be_written(itd, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CI_PIPELINE_SOURCE", "schedule")
    monkeypatch.setenv(VAR, "true")
    started = []
    monkeypatch.setattr(itd, "write_ci_run_options", lambda *a, **k: None)
    monkeypatch.setattr(itd, "create_deployment_package", lambda *a, **k: None)
    monkeypatch.setattr(itd, "upload_to_s3", lambda *a, **k: started.append(1))
    monkeypatch.setattr(itd, "monitor_pipeline", lambda *a, **k: started.append(2))
    with pytest.raises(SystemExit) as raised:
        itd.main()
    assert raised.value.code == 1
    assert started == []


def test_the_monitor_and_the_job_outlast_the_build(itd, config):
    build = cbd.CFN_UPGRADE_MIN_TIMEOUT_MINUTES * 60
    handoff = itd.CFN_UPGRADE_RUN_MONITOR_HANDOFF_SECONDS
    max_wait = itd.CFN_UPGRADE_RUN_MONITOR_MAX_WAIT_SECONDS
    assert handoff - build >= 5 * 60
    assert max_wait > handoff
    hours, minutes = re.fullmatch(
        r"(\d+)h(\d+)m", config["integration_tests"]["timeout"]
    ).groups()
    assert (int(hours) * 60 + int(minutes)) * 60 - max_wait >= 10 * 60


def test_the_template_timeout_meets_what_the_run_needs():
    (minutes,) = re.findall(
        r"^\s*TimeoutInMinutes:\s*(\d+)\s*$",
        PIPELINE_TEMPLATE.read_text(),
        re.MULTILINE,
    )
    assert int(minutes) >= cbd.CFN_UPGRADE_MIN_TIMEOUT_MINUTES


def test_both_slack_posts_name_the_run_and_keep_it_out_of_the_nightly_label():
    text = CI_CONFIG.read_text(encoding="utf-8")
    assert text.count(f'"⏫ {LABEL} · "') == 2
    assert text.count(f'"{VAR}", "").strip().lower() == "true"') == 2
    assert text.count("or no_cloudformation_run or cfn_upgrade_run\n") == 2


@pytest.mark.parametrize(
    "job",
    [
        "dep_audit",
        "edge_sweep",
        "ai_ux_test_stories_nightly",
        "ai_ux_test_stories_digest",
    ],
)
def test_the_schedule_does_not_run_the_nightly_only_jobs(config, job):
    rule = {
        "if": '$CI_PIPELINE_SOURCE == "schedule" && '
        "$IDP_RUN_CFN_UPGRADE =~ /^\\s*true\\s*$/i",
        "when": "never",
    }
    rules = config[job]["rules"]
    assert rule in rules, job
    first_run = next(
        i
        for i, r in enumerate(rules)
        if "develop" in str(r.get("if", "")) and r.get("when") != "never"
    )
    assert rules.index(rule) < first_run, job


# -- the build side ------------------------------------------------------------------


@pytest.mark.parametrize(
    "env, word",
    [
        ({"IDP_IAC": "terraform"}, "IDP_IAC"),
        *(({name: "true"}, name) for name in BUILD_REFUSALS),
        ({"IDP_RUN_PROBES": "true"}, "IDP_RUN_PROBES"),
        (
            {"IDP_TEST_REGION": "eu-central-1", "AWS_REGION": "eu-central-1"},
            "eu-central-1",
        ),
    ],
)
def test_the_build_refuses_what_the_run_cannot_combine_with(env, word):
    assert cbd.cfn_upgrade_unsupported_reason({}) is None
    reason = cbd.cfn_upgrade_unsupported_reason(env)
    assert reason is not None and word in reason


@pytest.mark.parametrize("other, refusal", sorted(BUILD_REFUSALS.items()))
def test_each_weekly_terraform_build_refuses_it_in_turn(other, refusal):
    assert getattr(cbd, refusal)({other: "true"}) is None
    reason = getattr(cbd, refusal)({other: "true", VAR: "true"})
    assert reason is not None and VAR in reason


def test_the_summary_and_subject_are_labelled():
    env = {VAR: "true"}
    assert cbd.label_ci_run("body", env).startswith(f"⏫ {LABEL}")
    assert cbd.label_ci_run("body", {}) == "body"
    assert LABEL.lower() in cbd.failure_subject("idp-x", env)
    assert LABEL.lower() not in cbd.failure_subject("idp-x", {})


def test_the_run_leaves_the_review_stack_alone():
    options = {"pipeline_source": "schedule", "ref": "develop"}
    assert cbd.ux_nightly_update_requested(options, environ={}) is True
    assert (
        cbd.ux_nightly_update_requested({**options, "cfn_upgrade": True}, {}) is False
    )
    assert cbd.ux_nightly_update_requested(options, environ={VAR: "true"}) is False


def test_a_build_too_short_for_the_run_is_refused(monkeypatch):
    class _CodeBuild:
        def __init__(self, minutes):
            self.minutes = minutes

        def batch_get_builds(self, ids):
            return {"builds": [{"timeoutInMinutes": self.minutes}]}

    monkeypatch.setenv("CODEBUILD_BUILD_ID", "b:1")
    short = cbd.CFN_UPGRADE_MIN_TIMEOUT_MINUTES - 1
    reason = cbd.cfn_upgrade_timeout_shortfall(_CodeBuild(short))
    assert reason is not None and "codepipeline" in reason
    enough = cbd.CFN_UPGRADE_MIN_TIMEOUT_MINUTES
    assert cbd.cfn_upgrade_timeout_shortfall(_CodeBuild(enough)) is None


def test_main_refuses_and_resolves_before_publish_and_dispatches_the_driver():
    source = (REPO_ROOT / "scripts" / "sdlc" / "codebuild_deployment.py").read_text()
    main = source.split("\ndef main():", 1)[1]
    published = main.index("publish_success = True")
    check = main.index("cfn_upgrade_timeout_shortfall()")
    assert main.index("cfn_upgrade_unsupported_reason()") < check < published
    assert main.index("resolve_cfn_upgrade_source(ci_region())") < published
    branch = main.split("# A weekly Terraform-migration run ends here", 1)[1]
    branch = branch.split("os._exit(", 1)[0]
    assert "if migration or upgrade or no_cloudformation or cfn_upgrade:" in branch
    assert "ok, migration_summary = run_cfn_upgrade(" in branch
    assert "source=cfn_upgrade_from," in branch


def _run_with_fakes(monkeypatch, tmp_path, returncode=0, deleted=True, role=True):
    seen: dict = {"cleanup": [], "prompts": []}
    monkeypatch.setattr(
        cbd, "_invoke_bedrock", lambda prompt: seen["prompts"].append(prompt) or "• a"
    )
    monkeypatch.setattr(cbd, "ci_region", lambda: "us-east-1")
    monkeypatch.setattr(cbd, "terraform_work_directory", lambda n: str(tmp_path / n))
    monkeypatch.setattr(
        cbd,
        "create_iam_resources",
        lambda name, **k: (
            seen.setdefault("iam", (name, k))
            and (
                ("arn:aws:iam::1:role/r", f"arn:aws:iam::1:policy/{name}-B")
                if role
                else (None, None)
            )
        ),
    )

    class _Deletion:
        def __init__(self, gone):
            self.deleted = gone

        def finding(self):
            return "idp-1111-235959 is DELETE_FAILED"

    def _confirm(name):
        seen.setdefault("confirmed", []).append(name)
        gone = deleted(name) if callable(deleted) else deleted
        return _Deletion(gone)

    monkeypatch.setattr(cbd, "_confirm_stack_deleted", _confirm)
    monkeypatch.setattr(
        cbd, "cleanup_iam_resources", lambda name: seen["cleanup"].append(name) or []
    )
    monkeypatch.setattr(cbd, "build_timeout_minutes", lambda *a: 240)

    class _Sts:
        def get_caller_identity(self):
            return {"Account": "123456789012"}

    monkeypatch.setattr(cbd.boto3, "client", lambda service, **k: _Sts())

    def fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["timeout"] = kwargs.get("timeout")
        work = Path(cmd[cmd.index("--work-dir") + 1])
        (work / "summary.txt").write_text("CloudFormation upgrade test: PASS\n")

        class _P:
            pass

        _P.returncode = returncode
        return _P()

    monkeypatch.setattr(cbd.subprocess, "run", fake_run)
    seen["result"] = cbd.run_cfn_upgrade(
        "idp-1111-235959", TEMPLATE, started=None, source=SOURCE
    )
    return seen


def _arg(cmd, flag):
    return cmd[cmd.index(flag) + 1]


def test_the_driver_runs_on_this_builds_template_through_the_service_role(
    monkeypatch, tmp_path
):
    seen = _run_with_fakes(monkeypatch, tmp_path)
    ok, summary = seen["result"]
    assert ok
    cmd = seen["cmd"]
    assert cmd[1] == "scripts/sdlc/cfn_upgrade_test.py"
    assert _arg(cmd, "--to-template-url") == TEMPLATE
    # The release main() resolved before publishing, not a second resolution.
    assert _arg(cmd, "--from-version") == "0.6.18"
    assert _arg(cmd, "--stack-name") == "idp-1111-235959"
    assert _arg(cmd, "--role-arn") == "arn:aws:iam::1:role/r"
    assert _arg(cmd, "--permissions-boundary-arn") == (
        "arn:aws:iam::1:policy/idp-1111-235959-B"
    )
    assert _arg(cmd, "--expected-account") == "123456789012"
    assert _arg(cmd, "--admin-email") == cbd.SUPPRESS_INVITE_ADMIN_EMAIL
    # A per-run boundary, as a nightly's, not the shared probe policy.
    assert seen["iam"] == ("idp-1111-235959", {})
    assert seen["cleanup"] == ["idp-1111-235959"]
    deadline = int(_arg(cmd, "--deadline-seconds"))
    assert seen["timeout"] - deadline == cbd.CFN_UPGRADE_RESERVE_SECONDS - 300
    assert "FROM: release 0.6.18" in summary and "upgrade test: PASS" in summary
    # The argv parses with the driver's own parser, and the extension template is
    # the one the same publish wrote beside the main template.
    settings = cut.parse_args(list(cmd[2:]))
    assert settings.role_arn == "arn:aws:iam::1:role/r"
    assert settings.from_version == "0.6.18"
    assert settings.to_extension_template_url == (
        "https://s3.us-east-1.amazonaws.com/b-us-east-1/codebuild-x/extensions/"
        f"{cbd.CFN_UPGRADE_EXTENSION_ID}/template.yaml"
    )
    assert cbd.CFN_UPGRADE_EXTENSION_ID == cut.DEFAULT_EXTENSION_ID


def test_a_failed_driver_fails_the_run_with_its_own_analysis(monkeypatch, tmp_path):
    seen = _run_with_fakes(monkeypatch, tmp_path, returncode=1)
    ok, summary = seen["result"]
    assert not ok
    assert summary.startswith("🤖 AI FAILURE ANALYSIS")
    assert "CloudFormation-upgrade" in seen["prompts"][0]
    assert seen["cleanup"] == ["idp-1111-235959"]


def test_a_stack_left_standing_keeps_the_service_role(monkeypatch, tmp_path):
    """The stack deletes through the role the pre-stack holds; deleting it first
    would leave a later retry nothing to delete with."""
    seen = _run_with_fakes(monkeypatch, tmp_path, returncode=1, deleted=False)
    ok, summary = seen["result"]
    assert not ok
    assert seen["cleanup"] == []
    assert "IAM cleanup skipped" in summary and "DELETE_FAILED" in summary


def test_an_extension_stack_left_standing_keeps_the_service_role(monkeypatch, tmp_path):
    """The extension stack deletes through the same service role as the main
    stack, so the pre-stack waits for both."""
    extension = cbd.cfn_upgrade_extension_stack_name("idp-1111-235959", SOURCE)
    seen = _run_with_fakes(
        monkeypatch,
        tmp_path,
        returncode=1,
        deleted=lambda name: name != extension,
    )
    ok, summary = seen["result"]
    assert not ok
    assert seen["confirmed"] == ["idp-1111-235959", extension]
    assert seen["cleanup"] == []
    assert "IAM cleanup skipped" in summary


def test_the_extension_stack_is_the_drivers_own_name():
    assert cbd.cfn_upgrade_extension_stack_name("s", None) == (
        f"s-feature-{cut.DEFAULT_EXTENSION_ID}"
    )
    source = {"extension": {"feature_id": "pii-anonymizer"}}
    assert (
        cbd.cfn_upgrade_extension_stack_name("s", source) == "s-feature-pii-anonymizer"
    )


def test_no_service_role_runs_no_driver_and_still_cleans_up(monkeypatch, tmp_path):
    seen = _run_with_fakes(monkeypatch, tmp_path, role=False)
    ok, summary = seen["result"]
    assert not ok and "service role" in summary
    assert "cmd" not in seen
    assert seen["cleanup"] == ["idp-1111-235959"]


def test_the_ci_role_can_list_the_importers_of_an_export():
    """`idp-cli upgrade check` runs as the build; without ListImports it cannot name
    the extension. Read the grant from the template rather than its comment."""

    class _Loader(_YamlLoaderBase):
        pass

    _Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
    doc = yaml.load(PIPELINE_TEMPLATE.read_text(), Loader=_Loader)  # noqa: S506 - safe-loader subclass
    statements = [
        s
        for res in doc["Resources"].values()
        if res.get("Type") == "AWS::IAM::Role"
        for policy in (res.get("Properties") or {}).get("Policies") or []
        if isinstance(policy, dict)
        for s in (policy.get("PolicyDocument") or {}).get("Statement") or []
        if isinstance(s, dict)
    ]
    granted = [
        s
        for s in statements
        if s.get("Effect") == "Allow"
        and "cloudformation:ListImports" in (s.get("Action") or [])
    ]
    assert granted, (
        "no role in codepipeline-s3.yml is granted cloudformation:ListImports"
    )
    assert all(s["Action"] == ["cloudformation:ListImports"] for s in granted)
