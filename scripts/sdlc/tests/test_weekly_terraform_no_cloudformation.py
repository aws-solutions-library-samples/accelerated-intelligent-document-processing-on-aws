# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The weekly Terraform no-CloudFormation schedule
(``IDP_RUN_TERRAFORM_NO_CLOUDFORMATION=true``).

Pinned here, offline:

* the variable counts on a scheduled pipeline only, and is refused beside every
  other schedule selector, because the run replaces the primary suite;
* the choice reaches the build in ``ci_run_options.json`` and is read back there;
* the run is labelled in the summary, the failure email and both Slack posts, and
  leaves the UX review stack, the dependency audit, the edge sweep and the nightly
  story jobs alone;
* the build runs the driver against the module it published, with the run's
  TFDeployRole as the role the deny is applied on top of, the boundary, and the
  build's time budget, and cleans the run's IAM up whatever happens;
* the CI role can read CloudTrail, which the driver's last check needs.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import codebuild_deployment as cbd
import pytest
import terraform_no_cloudformation_test as nocfn
import yaml

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
CI_CONFIG = REPO_ROOT / ".gitlab-ci.yml"
PIPELINE_TEMPLATE = REPO_ROOT / "scripts" / "sdlc" / "cfn" / "codepipeline-s3.yml"
LABEL = "WEEKLY TERRAFORM NO-CLOUDFORMATION RUN"
VAR = "IDP_RUN_TERRAFORM_NO_CLOUDFORMATION"
MODULE = "https://ci/0.6.20.dev1/terraform/idp-terraform-0.6.20.dev1.zip"


@pytest.fixture
def itd():
    import integration_test_deployment as module

    return module


@pytest.fixture(scope="module")
def config():
    return yaml.safe_load(CI_CONFIG.read_text(encoding="utf-8"))


# -- the job side -----------------------------------------------------------------


@pytest.mark.parametrize("source", ["merge_request_event", "push", "web", ""])
def test_the_variable_counts_on_a_schedule_only(itd, source):
    assert (
        itd.terraform_no_cloudformation_requested(
            {VAR: "true", "CI_PIPELINE_SOURCE": source}
        )
        is False
    )


def test_a_schedule_carrying_it_requests_the_run(itd):
    assert itd.terraform_no_cloudformation_requested(
        {VAR: " TRUE ", "CI_PIPELINE_SOURCE": "schedule"}
    )
    assert not itd.terraform_no_cloudformation_requested(
        {VAR: "false", "CI_PIPELINE_SOURCE": "schedule"}
    )


@pytest.mark.parametrize(
    "clash",
    [
        {"IDP_RUN_PROBES": "true"},
        {"IDP_TEST_REGION": "eu-central-1"},
        {"IDP_IAC": "terraform"},
        {"IDP_RUN_TERRAFORM_MIGRATION": "true"},
        {"IDP_RUN_TERRAFORM_UPGRADE": "true"},
    ],
)
def test_it_is_refused_beside_another_selector(itd, clash):
    env = {VAR: "true", "CI_PIPELINE_SOURCE": "schedule", **clash}
    with pytest.raises(ValueError, match="cannot be combined"):
        itd.terraform_no_cloudformation_requested(env)


def test_the_choice_travels_in_the_run_options(itd, tmp_path):
    options = itd.write_ci_run_options(
        str(tmp_path / "o.json"),
        environ={VAR: "true", "CI_PIPELINE_SOURCE": "schedule"},
    )
    assert options["terraform_no_cloudformation"] is True
    assert cbd.terraform_no_cloudformation_mode(environ={}, options=options) is True
    assert (
        cbd.terraform_no_cloudformation_mode(
            environ={}, options={"terraform_no_cloudformation": False}
        )
        is False
    )
    plain = itd.write_ci_run_options(
        str(tmp_path / "p.json"), environ={"CI_PIPELINE_SOURCE": "schedule"}
    )
    assert plain["terraform_no_cloudformation"] is False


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
            "max_wait": itd.NO_CLOUDFORMATION_RUN_MONITOR_MAX_WAIT_SECONDS,
            "handoff_after": itd.NO_CLOUDFORMATION_RUN_MONITOR_HANDOFF_SECONDS,
        }
    ]
    written = json.loads((tmp_path / itd.CI_RUN_OPTIONS_FILE).read_text())
    assert written["terraform_no_cloudformation"] is True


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
    build = cbd.TERRAFORM_NO_CLOUDFORMATION_MIN_TIMEOUT_MINUTES * 60
    handoff = itd.NO_CLOUDFORMATION_RUN_MONITOR_HANDOFF_SECONDS
    max_wait = itd.NO_CLOUDFORMATION_RUN_MONITOR_MAX_WAIT_SECONDS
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
    assert int(minutes) >= cbd.TERRAFORM_NO_CLOUDFORMATION_MIN_TIMEOUT_MINUTES


def test_both_slack_posts_name_the_run_and_keep_it_out_of_the_nightly_label():
    text = CI_CONFIG.read_text(encoding="utf-8")
    assert text.count(f'"🚫 {LABEL} · "') == 2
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
        "$IDP_RUN_TERRAFORM_NO_CLOUDFORMATION =~ /^\\s*true\\s*$/i",
        "when": "never",
    }
    rules = config[job]["rules"]
    assert rule in rules, job
    # Before the first rule that would run the job on a develop schedule.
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
        ({"IDP_RUN_TERRAFORM_MIGRATION": "true"}, "IDP_RUN_TERRAFORM_MIGRATION"),
        ({"IDP_RUN_TERRAFORM_UPGRADE": "true"}, "IDP_RUN_TERRAFORM_UPGRADE"),
        ({"IDP_RUN_PROBES": "true"}, "IDP_RUN_PROBES"),
        (
            {"IDP_TEST_REGION": "eu-central-1", "AWS_REGION": "eu-central-1"},
            "eu-central-1",
        ),
    ],
)
def test_the_build_refuses_what_the_run_cannot_combine_with(env, word):
    assert cbd.terraform_no_cloudformation_unsupported_reason({}) is None
    reason = cbd.terraform_no_cloudformation_unsupported_reason(env)
    assert reason is not None and word in reason


def test_the_summary_and_subject_are_labelled():
    env = {VAR: "true"}
    assert cbd.label_ci_run("body", env).startswith(f"🚫 {LABEL}")
    assert cbd.label_ci_run("body", {}) == "body"
    assert LABEL.lower() in cbd.failure_subject("idp-x", env)


def test_the_run_leaves_the_review_stack_alone():
    options = {"pipeline_source": "schedule", "ref": "develop"}
    assert cbd.ux_nightly_update_requested(options, environ={}) is True
    assert (
        cbd.ux_nightly_update_requested(
            {**options, "terraform_no_cloudformation": True}, {}
        )
        is False
    )
    assert cbd.ux_nightly_update_requested(options, environ={VAR: "true"}) is False


def test_a_build_too_short_for_the_run_is_refused(monkeypatch):
    class _CodeBuild:
        def __init__(self, minutes):
            self.minutes = minutes

        def batch_get_builds(self, ids):
            return {"builds": [{"timeoutInMinutes": self.minutes}]}

    monkeypatch.setenv("CODEBUILD_BUILD_ID", "b:1")
    short = cbd.TERRAFORM_NO_CLOUDFORMATION_MIN_TIMEOUT_MINUTES - 1
    reason = cbd.terraform_no_cloudformation_timeout_shortfall(_CodeBuild(short))
    assert reason is not None and "codepipeline" in reason
    enough = cbd.TERRAFORM_NO_CLOUDFORMATION_MIN_TIMEOUT_MINUTES
    assert cbd.terraform_no_cloudformation_timeout_shortfall(_CodeBuild(enough)) is None


def test_main_refuses_before_publish_and_dispatches_the_driver():
    source = (REPO_ROOT / "scripts" / "sdlc" / "codebuild_deployment.py").read_text()
    main = source.split("\ndef main():", 1)[1]
    check = main.index("terraform_no_cloudformation_timeout_shortfall()")
    assert check < main.index("publish_success = True")
    assert main.index("terraform_no_cloudformation_unsupported_reason()") < check
    # A build without the test VPC is refused before publish too.
    vpc_check = main.index("terraform_no_cloudformation_vpc_shortfall()")
    assert vpc_check < main.index("publish_success = True")
    branch = main.split("# A weekly Terraform-migration run ends here", 1)[1]
    branch = branch.split("os._exit(", 1)[0]
    assert "if migration or upgrade or no_cloudformation or cfn_upgrade:" in branch
    assert "ok, migration_summary = run_terraform_no_cloudformation(" in branch


TEST_VPC_ENV = {
    "IDP_TEST_VPC_ID": "vpc-1",
    "IDP_TEST_PRIVATE_SUBNET_IDS": "subnet-a,subnet-b",
    "IDP_TEST_LAMBDA_SG_ID": "sg-1",
    "IDP_TEST_APIGW_VPCE_ID": "vpce-1",
}


def _run_with_fakes(monkeypatch, tmp_path, returncode=0, assumable=True, test_vpc=True):
    seen: dict = {"cleanup": [], "prompts": []}
    for key, value in TEST_VPC_ENV.items():
        if test_vpc:
            monkeypatch.setenv(key, value)
        else:
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(
        cbd, "_invoke_bedrock", lambda prompt: seen["prompts"].append(prompt) or "• a"
    )
    monkeypatch.setattr(cbd, "ci_region", lambda: "us-east-1")
    monkeypatch.setattr(cbd, "terraform_work_directory", lambda n: str(tmp_path / n))
    monkeypatch.setattr(cbd, "_caller_principal_arn", lambda: "arn:cb")
    monkeypatch.setattr(
        cbd,
        "create_iam_resources",
        lambda name, **k: (
            seen.setdefault("iam", (name, k))
            and ("arn:role", f"arn:aws:iam::1:policy/{name}-B")
        ),
    )
    monkeypatch.setattr(cbd, "_wait_until_assumable", lambda arn: assumable)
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
        (work / "summary.txt").write_text("Terraform no-CloudFormation test: PASS\n")

        class _P:
            pass

        _P.returncode = returncode
        return _P()

    monkeypatch.setattr(cbd.subprocess, "run", fake_run)
    seen["result"] = cbd.run_terraform_no_cloudformation(
        "idp-1111-235959", MODULE, "tf"
    )
    return seen


def _arg(cmd, flag):
    return cmd[cmd.index(flag) + 1]


def test_the_driver_runs_on_this_builds_module_with_the_deny_on_the_tfdeployrole(
    monkeypatch, tmp_path
):
    seen = _run_with_fakes(monkeypatch, tmp_path)
    ok, summary = seen["result"]
    assert ok
    cmd = seen["cmd"]
    assert cmd[1] == "scripts/sdlc/terraform_no_cloudformation_test.py"
    assert _arg(cmd, "--module-url") == MODULE
    assert _arg(cmd, "--stack-name") == "idp-1111-235959"
    # The deny is applied on top of the role a Terraform nightly deploys with.
    assert _arg(cmd, "--deploy-role-arn") == "arn:role"
    # The destroy runs as the same role, without the deny.
    assert _arg(cmd, "--terraform-assume-role-arn") == "arn:role"
    # The host goes into the persistent test VPC, as it did while the retired
    # runner's task needed the VPC's NAT gateway.
    assert _arg(cmd, "--parameters") == (
        "PermissionsBoundaryArn=arn:aws:iam::1:policy/idp-1111-235959-B,"
        "DeployInVPC=true,VpcId=vpc-1,PrivateSubnetIds=subnet-a,subnet-b,"
        "LambdaSubnetIds=subnet-a,subnet-b,LambdaSecurityGroupId=sg-1,"
        "ApiGatewayVpcEndpointId=vpce-1"
    )
    assert _arg(cmd, "--expected-account") == "123456789012"
    assert _arg(cmd, "--admin-email") == cbd.SUPPRESS_INVITE_ADMIN_EMAIL
    # The run's TFDeployRole still carries the runner host's grants.
    assert seen["iam"] == (
        "idp-1111-235959",
        {"terraform_deployer_arn": "arn:cb", "extension_runner": True},
    )
    assert seen["cleanup"] == ["idp-1111-235959"]
    deadline = int(_arg(cmd, "--deadline-seconds"))
    assert (
        seen["timeout"] - deadline
        == cbd.TERRAFORM_NO_CLOUDFORMATION_RESERVE_SECONDS - 300
    )
    assert "no-CloudFormation test: PASS" in summary
    # The argv parses with the driver's own parser.
    argv = list(cmd[2:])
    argv[argv.index("--terraform-bin") + 1] = "/bin/true"
    settings = nocfn.parse_args(argv)
    assert settings.deploy_role_arn == "arn:role"
    assert settings.module_url == MODULE
    # ...and the driver hands the host deploy every VPC parameter whole, the
    # subnet lists included.
    host = nocfn.parse_parameters(nocfn.host_parameters(settings.parameters))
    assert host["DeployInVPC"] == "true"
    assert host["PrivateSubnetIds"] == "subnet-a,subnet-b"
    assert host["LambdaSubnetIds"] == "subnet-a,subnet-b"
    assert host["EnableExtensionTerraformRunner"] == "true"


def test_the_vpc_shortfall_names_the_missing_test_vpc_and_its_remedy():
    assert cbd.terraform_no_cloudformation_vpc_shortfall(dict(TEST_VPC_ENV)) is None
    for missing in TEST_VPC_ENV:
        env = {k: v for k, v in TEST_VPC_ENV.items() if k != missing}
        reason = cbd.terraform_no_cloudformation_vpc_shortfall(env)
        assert reason is not None and "CreateTestVpc=true" in reason


def test_a_build_with_no_test_vpc_is_refused_before_anything_is_created(
    monkeypatch, tmp_path
):
    seen = _run_with_fakes(monkeypatch, tmp_path, test_vpc=False)
    ok, summary = seen["result"]
    assert not ok and "test VPC, which is not configured" in summary
    assert "iam" not in seen and "cmd" not in seen
    assert seen["cleanup"] == []


def test_a_failed_driver_fails_the_run_with_its_own_analysis(monkeypatch, tmp_path):
    seen = _run_with_fakes(monkeypatch, tmp_path, returncode=1)
    ok, summary = seen["result"]
    assert not ok
    assert summary.startswith("🤖 AI FAILURE ANALYSIS")
    assert "no-CloudFormation" in seen["prompts"][0]
    assert seen["cleanup"] == ["idp-1111-235959"]


def test_an_unusable_role_runs_no_driver_and_still_cleans_up(monkeypatch, tmp_path):
    seen = _run_with_fakes(monkeypatch, tmp_path, assumable=False)
    ok, summary = seen["result"]
    assert not ok and "not usable" in summary
    assert "cmd" not in seen
    assert seen["cleanup"] == ["idp-1111-235959"]


def test_the_ci_role_can_look_up_cloudtrail_events():
    """The driver's cloudtrail phase runs as the build. Read the grant from the
    template rather than trusting the comment beside it."""

    class _Loader(_YamlLoaderBase):
        pass

    _Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
    doc = yaml.load(PIPELINE_TEMPLATE.read_text(), Loader=_Loader)  # noqa: S506 - safe-loader subclass
    # A policy behind an intrinsic (``!If``) loads as None and is skipped.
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
        and "cloudtrail:LookupEvents" in (s.get("Action") or [])
    ]
    assert granted, "no role in codepipeline-s3.yml is granted cloudtrail:LookupEvents"
    # Read only: nothing else from CloudTrail rides along.
    assert all(s["Action"] == ["cloudtrail:LookupEvents"] for s in granted)


# -- the TFDeployRole of a runner host ---------------------------------------------
# The runner was removed in 0.7.1, so a host deployed with
# EnableExtensionTerraformRunner=true no longer creates ECS resources; the grants
# below are still added to the run's TFDeployRole and are held to the same bounds.

SERVICE_ROLE_TEMPLATE = (
    REPO_ROOT
    / "iam-roles"
    / "cloudformation-management"
    / "IDP-Cloudformation-Service-Role.yaml"
)
RUNNER_HOST_TEMPLATE = (
    REPO_ROOT / "feature-platform" / "main-stack-extensions" / "template.yaml"
)


def _deploy_role_statements(**kw):
    doc = cbd.terraform_deploy_role_template(SERVICE_ROLE_TEMPLATE.read_text(), **kw)
    role = doc["Resources"]["TerraformDeployRole"]["Properties"]
    return [
        s for policy in role["Policies"] for s in policy["PolicyDocument"]["Statement"]
    ]


def _sids(statements):
    return {s.get("Sid") for s in statements}


def test_only_the_runner_hosts_deploy_role_may_create_the_runners_ecs_resources():
    runner_sids = {s["Sid"] for s in cbd.TERRAFORM_EXTENSION_RUNNER_ROLE_ADDITIONS}
    assert not runner_sids & _sids(_deploy_role_statements())
    assert runner_sids <= _sids(_deploy_role_statements(extension_runner=True))
    # The service role customers deploy CloudFormation stacks with is unchanged:
    # it grants nothing in ECS, because no CloudFormation stack creates the runner.
    assert "ecs:" not in SERVICE_ROLE_TEMPLATE.read_text()


def test_the_runner_grant_passes_roles_to_ecs_tasks_only_and_starts_nothing():
    (passing,) = [
        s
        for s in cbd.TERRAFORM_EXTENSION_RUNNER_ROLE_ADDITIONS
        if "iam:PassRole" in s["Action"]
    ]
    assert passing["Action"] == ["iam:PassRole"]
    assert passing["Condition"] == {
        "StringEquals": {
            "iam:PassedToService": {"Fn::Sub": "ecs-tasks.${AWS::URLSuffix}"}
        }
    }
    assert [r["Fn::Sub"] for r in passing["Resource"]] == [
        "arn:${AWS::Partition}:iam::${AWS::AccountId}:role/${ManagedStackNamePrefix}*"
    ]
    actions = {
        a
        for s in cbd.TERRAFORM_EXTENSION_RUNNER_ROLE_ADDITIONS
        for a in s["Action"]
        if a.startswith("ecs:")
    }
    # The deploying identity creates the cluster and the task definition; only
    # the host's own function starts a task.
    assert not {"ecs:RunTask", "ecs:StartTask", "ecs:*"} & actions


def test_ecs_calls_that_take_a_resource_are_limited_to_the_runs_own_names():
    """A cluster call on "*" would let the run delete or retag any cluster in the
    shared CI account; the runner's cluster and task family both start with the
    managed stack-name prefix."""
    # The ECS calls that take no resource ARN, and so the only ones granted on "*".
    calls_on_any_resource = {
        "ecs:CreateCluster",
        "ecs:RegisterTaskDefinition",
        "ecs:DeregisterTaskDefinition",
        "ecs:DescribeTaskDefinition",
    }
    ecs = [
        s
        for s in cbd.TERRAFORM_EXTENSION_RUNNER_ROLE_ADDITIONS
        if any(a.startswith("ecs:") for a in s["Action"])
    ]
    for statement in ecs:
        if statement["Resource"] == "*":
            assert set(statement["Action"]) <= calls_on_any_resource, statement
        else:
            assert [r["Fn::Sub"] for r in statement["Resource"]] == [
                "arn:${AWS::Partition}:ecs:${AWS::Region}:${AWS::AccountId}:"
                "cluster/${ManagedStackNamePrefix}*",
                "arn:${AWS::Partition}:ecs:${AWS::Region}:${AWS::AccountId}:"
                "task-definition/${ManagedStackNamePrefix}*",
            ]
    scoped = {a for s in ecs if s["Resource"] != "*" for a in s["Action"]}
    assert {"ecs:DeleteCluster", "ecs:TagResource"} <= scoped


def test_the_runner_host_declares_no_ecs_resource():
    """The runner (an ECS cluster and Fargate task definition) was removed in
    0.7.1. A host deployed with EnableExtensionTerraformRunner=true keeps only the
    runner's state location, so the extension template declares no ECS resource,
    and a new one fails here rather than in the weekly run, where the TFDeployRole
    would need a grant for it."""

    class _Loader(_YamlLoaderBase):
        pass

    _Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
    doc = yaml.load(RUNNER_HOST_TEMPLATE.read_text(), Loader=_Loader)  # noqa: S506 - safe-loader subclass
    ecs = sorted(
        logical
        for logical, body in doc["Resources"].items()
        if str(body.get("Type", "")).startswith("AWS::ECS::")
    )
    assert ecs == []
    # The state location stays behind the same condition.
    kept = {
        logical: body.get("Condition")
        for logical, body in doc["Resources"].items()
        if logical
        in (
            "ExtensionTerraformStateBucket",
            "ExtensionTerraformStateBucketNameParameter",
            "ExtensionTerraformPermissionsBoundaryArnParameter",
        )
    }
    assert kept == {
        "ExtensionTerraformStateBucket": "IsExtensionTerraformRunner",
        "ExtensionTerraformStateBucketNameParameter": "IsExtensionTerraformRunner",
        "ExtensionTerraformPermissionsBoundaryArnParameter": (
            "IsExtensionTerraformRunner"
        ),
    }
