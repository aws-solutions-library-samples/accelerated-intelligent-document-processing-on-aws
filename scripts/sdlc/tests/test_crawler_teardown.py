# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""A stack's running Glue crawler is stopped before the stack is deleted (#2742).

CloudFormation cannot delete a running crawler, and every IDP stack carries one
(``DocumentSectionsCrawler`` in ``template.yaml``) on a daily schedule, so a
teardown that started during a scheduled crawl failed. Pinned here:

* ``teardown_sweeps.stop_crawlers`` stops a RUNNING crawler and waits until it is
  READY; leaves a READY one alone; waits on a STOPPING one without stopping it;
  tolerates ``CrawlerNotRunningException`` and ``CrawlerStoppingException``; and
  gives up at its deadline with a finding instead of raising. Glue is a botocore
  ``Stubber``, so a call the helper should not make fails the test;
* every teardown path that deletes an IDP deployment stops the crawlers first:
  ``cleanup_stack``, the harness's Terraform teardown, the stale-stack reaper,
  the Continuum run, and the destroys of the Terraform migration, upgrade and
  no-CloudFormation drivers (which deploy ``template.yaml`` through the
  translator, so their crawler names come from the Terraform state);
* the harness wrapper's own body is run with Glue stubbed, not patched out;
* the only product template declaring a crawler is ``template.yaml``, so those
  paths are the ones that need it;
* the two roles that run a teardown (the CI CodeBuild role and the GovCloud
  runner role) may read and stop their stacks' crawlers, and no others.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import boto3
import pytest
import teardown_sweeps as ts
import yaml
from botocore.exceptions import ClientError
from botocore.stub import Stubber
from test_iam_trust_policy_partitions import load_template
from test_stale_bucket_reaper import _as_list, _runs_as_role, _statements_for_role

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
STACK = "idp-1220-101010"
CRAWLER = f"{STACK}-document-sections-crawler"
CRAWLER2 = f"{STACK}-apigw-document-sections-crawler"
ROOT_ID = f"arn:aws:cloudformation:us-west-2:111122223333:stack/{STACK}/aaa"


def _glue():
    return boto3.client(
        "glue",
        region_name="us-west-2",
        aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
        aws_secret_access_key="testing",
    )


def _state(stub, name, state):
    stub.add_response(
        "get_crawler", {"Crawler": {"Name": name, "State": state}}, {"Name": name}
    )


def _stopped(stub, name):
    stub.add_response("stop_crawler", {}, {"Name": name})


def _stop_error(stub, name, code):
    stub.add_client_error(
        "stop_crawler", service_error_code=code, expected_params={"Name": name}
    )


class _Clock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def _run(glue, crawlers, wait_seconds=60, poll_seconds=15):
    clock = _Clock()
    logs = []
    findings = ts.stop_crawlers(
        glue,
        crawlers,
        STACK,
        log=logs.append,
        wait_seconds=wait_seconds,
        poll_seconds=poll_seconds,
        sleep=clock.sleep,
        clock=clock,
    )
    return findings, logs, clock


# --------------------------------------------------------------------------- #
# The helper, against stubbed Glue.
# --------------------------------------------------------------------------- #


def test_a_running_crawler_is_stopped_and_waited_until_ready():
    glue = _glue()
    with Stubber(glue) as stub:
        _state(stub, CRAWLER, "RUNNING")
        _stopped(stub, CRAWLER)
        _state(stub, CRAWLER, "STOPPING")
        _state(stub, CRAWLER, "READY")
        findings, logs, clock = _run(glue, [CRAWLER])
        stub.assert_no_pending_responses()
    assert findings == []
    assert clock.sleeps == [15]
    assert any("READY" in line and CRAWLER in line for line in logs)


def test_a_ready_crawler_is_not_stopped_and_not_waited_on():
    glue = _glue()
    with Stubber(glue) as stub:
        _state(stub, CRAWLER, "READY")
        findings, _logs, clock = _run(glue, [CRAWLER])
        stub.assert_no_pending_responses()
    assert findings == [] and clock.sleeps == []


def test_a_stopping_crawler_is_waited_on_without_a_second_stop():
    glue = _glue()
    with Stubber(glue) as stub:
        _state(stub, CRAWLER, "STOPPING")
        _state(stub, CRAWLER, "STOPPING")
        _state(stub, CRAWLER, "READY")
        findings, _logs, clock = _run(glue, [CRAWLER])
        stub.assert_no_pending_responses()
    assert findings == [] and clock.sleeps == [15]


@pytest.mark.parametrize(
    "code", ["CrawlerNotRunningException", "CrawlerStoppingException"]
)
def test_a_stop_that_finds_nothing_to_stop_is_tolerated(code):
    """The crawler finished, or began stopping, between the read and the stop."""
    glue = _glue()
    with Stubber(glue) as stub:
        _state(stub, CRAWLER, "RUNNING")
        _stop_error(stub, CRAWLER, code)
        _state(stub, CRAWLER, "READY")
        findings, _logs, _clock = _run(glue, [CRAWLER])
        stub.assert_no_pending_responses()
    assert findings == []


def test_a_crawler_not_ready_by_the_deadline_is_a_finding_not_an_exception():
    glue = _glue()
    with Stubber(glue) as stub:
        _state(stub, CRAWLER, "RUNNING")
        _stopped(stub, CRAWLER)
        # t=0, 15, 30: still stopping; the deadline is 30s.
        for _ in range(3):
            _state(stub, CRAWLER, "STOPPING")
        findings, logs, clock = _run(glue, [CRAWLER], wait_seconds=30)
        stub.assert_no_pending_responses()
    assert clock.sleeps == [15, 15]
    assert len(findings) == 1
    assert CRAWLER in findings[0] and "STOPPING" in findings[0]
    assert any("attempted anyway" in line for line in logs)


def test_a_refused_stop_is_a_finding_and_the_others_still_stop():
    glue = _glue()
    with Stubber(glue) as stub:
        # sorted(): CRAWLER2 ("...-apigw-...") is handled before CRAWLER.
        _state(stub, CRAWLER2, "RUNNING")
        _stop_error(stub, CRAWLER2, "AccessDeniedException")
        _state(stub, CRAWLER, "RUNNING")
        _stopped(stub, CRAWLER)
        _state(stub, CRAWLER, "READY")
        findings, _logs, _clock = _run(glue, [CRAWLER, CRAWLER2])
        stub.assert_no_pending_responses()
    assert len(findings) == 1
    assert CRAWLER2 in findings[0] and "AccessDenied" in findings[0]


def test_a_crawler_already_gone_needs_nothing():
    glue = _glue()
    with Stubber(glue) as stub:
        stub.add_client_error(
            "get_crawler",
            service_error_code="EntityNotFoundException",
            expected_params={"Name": CRAWLER},
        )
        findings, _logs, clock = _run(glue, [CRAWLER])
        stub.assert_no_pending_responses()
    assert findings == [] and clock.sleeps == []


def test_several_crawlers_share_one_wait():
    glue = _glue()
    with Stubber(glue) as stub:
        _state(stub, CRAWLER2, "RUNNING")
        _stopped(stub, CRAWLER2)
        _state(stub, CRAWLER, "RUNNING")
        _stopped(stub, CRAWLER)
        _state(stub, CRAWLER2, "STOPPING")
        _state(stub, CRAWLER, "READY")
        _state(stub, CRAWLER2, "READY")
        findings, _logs, clock = _run(glue, [CRAWLER, CRAWLER2])
        stub.assert_no_pending_responses()
    assert findings == [] and clock.sleeps == [15]


def test_the_cli_adapters_error_text_is_read_for_the_tolerated_codes():
    """continuum_pentest's CLI adapter raises with the code only in the message."""

    class _Cli:
        def __init__(self):
            self.states = ["RUNNING", "READY"]

        def get_crawler(self, Name):  # noqa: N803
            return {"Crawler": {"Name": Name, "State": self.states.pop(0)}}

        def stop_crawler(self, Name):  # noqa: N803
            raise RuntimeError(
                "aws glue stop-crawler failed (254): An error occurred "
                "(CrawlerNotRunningException) when calling the StopCrawler operation"
            )

    findings, _logs, _clock = _run(_Cli(), [CRAWLER])
    assert findings == []


def test_stop_stack_crawlers_reads_the_stack_and_never_raises():
    class _Cfn:
        def describe_stacks(self, StackName):  # noqa: N803
            return {"Stacks": [{"StackId": ROOT_ID, "StackStatus": "CREATE_COMPLETE"}]}

        def list_stack_resources(self, StackName):  # noqa: N803
            return {
                "StackResourceSummaries": [
                    {
                        "LogicalResourceId": "DocumentSectionsCrawler",
                        "ResourceType": "AWS::Glue::Crawler",
                        "PhysicalResourceId": CRAWLER,
                    }
                ]
            }

    glue = _glue()
    with Stubber(glue) as stub:
        _state(stub, CRAWLER, "READY")
        assert ts.stop_stack_crawlers(_Cfn(), glue, STACK, log=lambda _m: None) == []
        stub.assert_no_pending_responses()

    class _Denied:
        def describe_stacks(self, StackName):  # noqa: N803
            raise ClientError(
                {"Error": {"Code": "AccessDenied", "Message": "no"}}, "DescribeStacks"
            )

    findings = ts.stop_stack_crawlers(_Denied(), glue, STACK, log=lambda _m: None)
    assert len(findings) == 1 and "AccessDenied" in findings[0]


# --------------------------------------------------------------------------- #
# Every teardown path stops the crawlers before its delete.
# --------------------------------------------------------------------------- #


def test_the_harness_wrapper_never_raises(cbd, monkeypatch):
    def _no_client(*_a, **_k):
        raise RuntimeError("no credentials")

    monkeypatch.setattr(cbd.boto3, "client", _no_client)
    findings = cbd._stop_crawlers_before_delete(STACK, crawlers=[CRAWLER])
    assert len(findings) == 1 and "no credentials" in findings[0]


def test_cleanup_stack_still_deletes_when_the_stop_fails(cbd, monkeypatch):
    """The stop's own failure must not keep the delete from being attempted."""
    commands = []
    record = ts.StackRecord(stack_name=STACK, stack_ids=[ROOT_ID], crawlers=[CRAWLER])
    monkeypatch.setattr(cbd, "_read_stack_kms_key", lambda s: (None, []))
    monkeypatch.setattr(cbd, "_schedule_stack_kms_key", lambda s, k: [])
    monkeypatch.setattr(cbd, "cancel_bedrock_ingestion_jobs", lambda s: None)
    monkeypatch.setattr(cbd, "_record_stack_for_sweep", lambda s: (record, []))
    monkeypatch.setattr(cbd, "_sweep_stack_after_delete", lambda r: [])
    monkeypatch.setattr(cbd, "cleanup_iam_resources", lambda s: [])
    monkeypatch.setattr(
        cbd,
        "run_command",
        lambda cmd, **k: (
            commands.append(cmd)
            or SimpleNamespace(returncode=0, stdout="CREATE_COMPLETE", stderr="")
        ),
    )

    def _no_client(*_a, **_k):
        raise RuntimeError("no credentials")

    monkeypatch.setattr(cbd.boto3, "client", _no_client)
    assert cbd.cleanup_stack({"stack_name": STACK}) == []
    assert any("idp-cli delete" in c for c in commands)


def test_the_terraform_teardown_stops_its_state_crawlers_before_the_destroy(
    cbd, monkeypatch, tmp_path
):
    order = []
    terraform = SimpleNamespace(
        directory=str(tmp_path), state_bucket="", role_arn="arn:role"
    )
    monkeypatch.setattr(cbd, "cancel_bedrock_ingestion_jobs", lambda s: None)
    monkeypatch.setattr(cbd, "_terraform_retained_resources", lambda t: {})
    monkeypatch.setattr(cbd, "_terraform_lambda_functions", lambda t: [])
    monkeypatch.setattr(cbd, "_terraform_glue_crawlers", lambda t: [CRAWLER])
    monkeypatch.setattr(cbd, "build_terraform_delete_command", lambda s, t: "destroy")
    monkeypatch.setattr(
        cbd,
        "run_command",
        lambda cmd, **k: (
            order.append(cmd)
            or SimpleNamespace(args=cmd, returncode=0, stdout="", stderr="")
        ),
    )
    monkeypatch.setattr(
        cbd,
        "_stop_crawlers_before_delete",
        lambda s, r=None, crawlers=None: order.append(("stop", s, crawlers)) or [],
    )
    monkeypatch.setattr(cbd, "_assumed_role_default_session", _NullContext)
    monkeypatch.setattr(cbd, "_sweep_terraform_retained", lambda s, r: [])
    monkeypatch.setattr(cbd, "cleanup_iam_resources", lambda s: [])
    cbd.cleanup_terraform_deployment({"stack_name": STACK}, terraform)
    assert order[:2] == [("stop", STACK, [CRAWLER]), "destroy"]


class _NullContext:
    def __init__(self, *_a):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False


def test_the_terraform_crawlers_are_read_from_the_state(cbd, monkeypatch, tmp_path):
    from idp_sdk._core import terraform_deploy as tf

    state = {
        "values": {
            "root_module": {
                "child_modules": [
                    {
                        "resources": [
                            {"type": "awscc_glue_crawler", "values": {"name": CRAWLER}},
                            {"type": "aws_glue_crawler", "values": {"name": CRAWLER2}},
                            {"type": "aws_iam_role", "values": {"name": "r"}},
                        ]
                    }
                ]
            }
        }
    }

    class _Runner:
        def __init__(self, binary, directory):
            pass

        def show_state(self):
            return state

    monkeypatch.setattr(tf, "TerraformRunner", _Runner)
    run = SimpleNamespace(binary="terraform", directory=str(tmp_path))
    assert cbd._terraform_glue_crawlers(run) == sorted([CRAWLER, CRAWLER2])


def test_the_stale_stack_reaper_stops_crawlers_before_its_deletes(cbd, monkeypatch):
    from test_stale_stack_reaper import _FakeCfn, _summary

    old = cbd.IDP_STACK_STALE_AGE_SECONDS + 3600
    events = []

    class _Cfn(_FakeCfn):
        def list_stack_resources(self, StackName):  # noqa: N803
            return {
                "StackResourceSummaries": [
                    {
                        "LogicalResourceId": "DocumentSectionsCrawler",
                        "ResourceType": "AWS::Glue::Crawler",
                        "PhysicalResourceId": f"{StackName}-document-sections-crawler",
                    }
                ]
            }

        def delete_stack(self, StackName):  # noqa: N803
            events.append(("delete", StackName))
            super().delete_stack(StackName)

    fake = _Cfn([_summary("idp-0709-211927", old), _summary("idp-0709-211928", old)])
    monkeypatch.setattr(cbd.boto3, "client", lambda name, *a, **k: fake)
    monkeypatch.setattr(
        cbd,
        "_stop_crawlers_before_delete",
        lambda s, r=None, crawlers=None: events.append(("stop", crawlers)) or [],
    )
    cbd.cleanup_stale_idp_stacks()
    assert events[0] == (
        "stop",
        [
            "idp-0709-211927-document-sections-crawler",
            "idp-0709-211928-document-sections-crawler",
        ],
    )
    assert {e[1] for e in events[1:]} == {"idp-0709-211927", "idp-0709-211928"}


def test_the_continuum_teardown_stops_the_crawler_before_the_delete(monkeypatch):
    import continuum_pentest as cp

    calls = []
    states = ["RUNNING", "READY"]

    class _Aws:
        def run(self, service, operation, *args, **kw):
            calls.append((service, operation))
            if (service, operation) == ("cloudformation", "describe-stacks"):
                deleted = ("cloudformation", "delete-stack") in calls
                status = "DELETE_COMPLETE" if deleted else "CREATE_COMPLETE"
                return {
                    "Stacks": [
                        {"StackName": STACK, "StackId": ROOT_ID, "StackStatus": status}
                    ]
                }
            if (service, operation) == ("cloudformation", "list-stack-resources"):
                return {
                    "StackResourceSummaries": [
                        {
                            "LogicalResourceId": "DocumentSectionsCrawler",
                            "ResourceType": "AWS::Glue::Crawler",
                            "PhysicalResourceId": CRAWLER,
                        }
                    ]
                }
            if (service, operation) == ("glue", "get-crawler"):
                assert args == ("--name", CRAWLER)
                return {"Crawler": {"Name": CRAWLER, "State": states.pop(0)}}
            return {}

        def try_run(self, *a, **k):
            return self.run(*a, **k)

    state = SimpleNamespace(
        get=lambda k: {"idp_stack_owned": True, "idp_stack": STACK}.get(k)
    )
    monkeypatch.setattr(cp, "say", lambda _m: None)
    errors = cp.teardown(SimpleNamespace(keep_agent_space=True), _Aws(), None, state)
    assert errors == []
    assert calls.index(("glue", "stop-crawler")) < calls.index(
        ("cloudformation", "delete-stack")
    )


# --------------------------------------------------------------------------- #
# Which stacks carry a crawler, and the CI role's grant.
# --------------------------------------------------------------------------- #


def test_the_only_product_crawler_is_the_idp_stacks_own():
    """`record_stack` walks nested stacks, and the Terraform paths read every
    crawler in the translated state, so a crawler added to a nested IDP template is
    covered already. One added to a template deployed as its own stack (a feature
    extension, say) is not, unless the path that deletes that stack stops its
    crawlers: this fails so that the author decides."""

    class Loader(_YamlLoaderBase):
        pass

    Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
    paths = subprocess.run(
        ["bash", "scripts/discover_templates.sh", "cfn"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert paths, "template discovery returned nothing"
    found = set()
    for rel in paths:
        doc = yaml.load((REPO / rel).read_text(encoding="utf-8"), Loader) or {}
        for logical, res in (doc.get("Resources") or {}).items():
            if isinstance(res, dict) and res.get("Type") == "AWS::Glue::Crawler":
                found.add((rel, logical))
    assert found == {("template.yaml", "DocumentSectionsCrawler")}


CFN_DIR = Path(__file__).resolve().parents[1] / "cfn"

#: Each role that runs a teardown of this harness, and the crawler scope it gets:
#: the CI CodeBuild role, and the GovCloud runner role `govcloud_teardown` uses.
TEARDOWN_ROLES = [
    ("codepipeline-s3.yml", "CodeBuildRole", ":crawler/idp-*"),
    ("govcloud-runner.yml", "RunnerRole", ":crawler/idp-????-??????-govcloud*"),
]


@pytest.mark.parametrize("action", ["glue:GetCrawler", "glue:StopCrawler"])
@pytest.mark.parametrize(("template_name", "role", "scope"), TEARDOWN_ROLES)
def test_each_teardown_role_may_read_and_stop_its_crawlers(
    template_name, role, scope, action
):
    template = load_template(CFN_DIR / template_name)
    statements = _statements_for_role(template, role)
    assert statements, f"no statements found for {role} in {template_name}"

    def _resources(statement):
        return [
            r if isinstance(r, str) else str(r.get("Fn::Sub"))
            for r in _as_list(statement.get("Resource"))
        ]

    granted = [
        s
        for s in statements
        if s.get("Effect") == "Allow"
        and action.lower() in {a.lower() for a in _as_list(s.get("Action"))}
    ]
    assert granted, f"{role} does not grant {action}"
    assert all(r.endswith(scope) for s in granted for r in _resources(s)), (
        f"{action} is granted beyond {scope}"
    )


#: Each teardown role, and the schedule scope it gets for the knowledge base
#: quiesce `idp-cli delete` runs before the delete (idp_sdk._core.kb_ingestion).
QUIESCE_ROLES = [
    ("codepipeline-s3.yml", "CodeBuildRole", ":schedule/default/idp-*"),
    (
        "govcloud-runner.yml",
        "RunnerRole",
        ":schedule/default/idp-????-??????-govcloud*",
    ),
]


@pytest.mark.parametrize(("template_name", "role", "scope"), QUIESCE_ROLES)
def test_each_teardown_role_may_quiesce_knowledge_base_ingestion(
    template_name, role, scope
):
    """The delete disables the ingestion schedules (GetSchedule, UpdateSchedule,
    which passes the schedule's role again) and stops the running jobs; without the
    grants each step is refused, logged, and the delete races the schedule again."""
    statements = [
        s
        for s in _statements_for_role(load_template(CFN_DIR / template_name), role)
        if s.get("Effect") == "Allow"
    ]

    def _resources(statement):
        return [
            r if isinstance(r, str) else str(r.get("Fn::Sub"))
            for r in _as_list(statement.get("Resource"))
        ]

    def _granting(action):
        return [
            s
            for s in statements
            if action.lower() in {a.lower() for a in _as_list(s.get("Action"))}
        ]

    for action in ("scheduler:GetSchedule", "scheduler:UpdateSchedule"):
        granted = _granting(action)
        assert granted, f"{role} does not grant {action}"
        assert all(r.endswith(scope) for s in granted for r in _resources(s)), (
            f"{action} is granted beyond {scope}"
        )
    for action in ("bedrock:ListIngestionJobs", "bedrock:StopIngestionJob"):
        assert _granting(action), f"{role} does not grant {action}"
    passed_to = set()
    for s in _granting("iam:PassRole"):
        cond = (s.get("Condition") or {}).get("StringEquals") or {}
        for v in _as_list(cond.get("iam:PassedToService")):
            passed_to.add(v if isinstance(v, str) else str(v.get("Fn::Sub")))
    assert "scheduler.${AWS::URLSuffix}" in passed_to, (
        f"{role} cannot pass a role to EventBridge Scheduler"
    )


def test_the_ci_codebuild_role_runs_the_harness():
    assert _runs_as_role(
        load_template(CFN_DIR / "codepipeline-s3.yml"), "CodeBuildRole"
    )


# --------------------------------------------------------------------------- #
# The harness wrapper's own body, with Glue stubbed (not the wrapper patched).
# --------------------------------------------------------------------------- #


def _client_factory(glue, cf=None):
    def _client(service, *_a, **_k):
        if service == "glue":
            return glue
        if service == "cloudformation" and cf is not None:
            return cf
        raise AssertionError(f"unexpected client {service}")

    return _client


def _fast_stop(monkeypatch):
    """Keep the real stop, with no real sleeping."""
    real = ts.stop_crawlers

    def _stop(glue, crawlers, stack_name, **kw):
        kw.setdefault("sleep", lambda _s: None)
        return real(glue, crawlers, stack_name, **kw)

    monkeypatch.setattr(ts, "stop_crawlers", _stop)


def test_the_wrapper_stops_the_named_crawlers(cbd, monkeypatch):
    glue = _glue()
    _fast_stop(monkeypatch)
    monkeypatch.setattr(cbd.boto3, "client", _client_factory(glue))
    with Stubber(glue) as stub:
        _state(stub, CRAWLER, "RUNNING")
        _stopped(stub, CRAWLER)
        _state(stub, CRAWLER, "READY")
        assert cbd._stop_crawlers_before_delete(STACK, crawlers=[CRAWLER]) == []
        stub.assert_no_pending_responses()


def test_the_wrapper_stops_the_records_crawlers(cbd, monkeypatch):
    glue = _glue()
    _fast_stop(monkeypatch)
    monkeypatch.setattr(cbd.boto3, "client", _client_factory(glue))
    record = ts.StackRecord(stack_name=STACK, crawlers=[CRAWLER])
    with Stubber(glue) as stub:
        _state(stub, CRAWLER, "RUNNING")
        _stopped(stub, CRAWLER)
        _state(stub, CRAWLER, "READY")
        assert cbd._stop_crawlers_before_delete(STACK, record) == []
        stub.assert_no_pending_responses()


def test_the_wrapper_reads_the_stack_when_it_has_no_record(cbd, monkeypatch):
    class _Cfn:
        def describe_stacks(self, StackName):  # noqa: N803
            return {"Stacks": [{"StackId": ROOT_ID, "StackStatus": "CREATE_COMPLETE"}]}

        def list_stack_resources(self, StackName):  # noqa: N803
            return {
                "StackResourceSummaries": [
                    {
                        "LogicalResourceId": "DocumentSectionsCrawler",
                        "ResourceType": "AWS::Glue::Crawler",
                        "PhysicalResourceId": CRAWLER,
                    }
                ]
            }

    glue = _glue()
    _fast_stop(monkeypatch)
    monkeypatch.setattr(cbd.boto3, "client", _client_factory(glue, _Cfn()))
    with Stubber(glue) as stub:
        _state(stub, CRAWLER, "RUNNING")
        _stopped(stub, CRAWLER)
        _state(stub, CRAWLER, "READY")
        assert cbd._stop_crawlers_before_delete(STACK) == []
        stub.assert_no_pending_responses()


def test_a_crawler_that_disappears_during_the_wait_is_not_a_finding():
    glue = _glue()
    with Stubber(glue) as stub:
        _state(stub, CRAWLER, "RUNNING")
        _stopped(stub, CRAWLER)
        stub.add_client_error(
            "get_crawler",
            service_error_code="EntityNotFoundException",
            expected_params={"Name": CRAWLER},
        )
        findings, _logs, _clock = _run(glue, [CRAWLER])
        stub.assert_no_pending_responses()
    assert findings == []


# --------------------------------------------------------------------------- #
# The Terraform test drivers' destroys (migration, upgrade, no-CloudFormation).
# --------------------------------------------------------------------------- #


def _tf_state(*crawlers):
    """A `terraform state pull` document holding ``crawlers`` and one other
    resource."""
    resources = [
        {
            "mode": "managed",
            "type": kind,
            "name": "document_sections_crawler",
            "instances": [{"attributes": {"name": name}}],
        }
        for kind, name in crawlers
    ]
    resources.append(
        {
            "mode": "managed",
            "type": "aws_iam_role",
            "name": "r",
            "instances": [{"attributes": {"name": "role"}}],
        }
    )
    return {"resources": resources}


def test_the_migration_driver_reads_crawlers_from_the_state():
    import terraform_migration_test as tmt

    state = _tf_state(("awscc_glue_crawler", CRAWLER), ("aws_glue_crawler", CRAWLER2))
    assert tmt.state_crawlers(state) == sorted([CRAWLER, CRAWLER2])
    assert tmt.state_crawlers({}) == []


def _tmt_run(tmp_path):
    import terraform_migration_test as tmt

    return tmt, tmt.Run(
        tmt.Settings(
            old_name="gitf2",
            new_name="gitfnew2",
            region="us-west-2",
            work_dir=tmp_path,
            terraform_bin="terraform",
            module_url="https://example.com/m.zip",
        )
    )


def test_the_migration_run_stops_the_states_crawlers(tmp_path, monkeypatch):
    _tmt, run = _tmt_run(tmp_path)
    glue = _glue()
    run._boto_cache["glue"] = glue
    _fast_stop(monkeypatch)
    with Stubber(glue) as stub:
        _state(stub, CRAWLER, "RUNNING")
        _stopped(stub, CRAWLER)
        _state(stub, CRAWLER, "READY")
        state = _tf_state(("aws_glue_crawler", CRAWLER))
        assert run.stop_crawlers(state, "gitfnew2") == []
        stub.assert_no_pending_responses()
    # No crawler in the state: no Glue client is made at all.
    run._boto_cache.clear()
    assert run.stop_crawlers({}, "gitfnew2") == [] and not run._boto_cache


def test_the_migration_new_destroy_stops_crawlers_first(tmp_path, monkeypatch):
    import json

    _tmt, run = _tmt_run(tmp_path)
    run.new_dir.mkdir(parents=True, exist_ok=True)
    (run.new_dir / "main.tf").write_text("")
    order = []
    state = _tf_state(("awscc_glue_crawler", CRAWLER))
    monkeypatch.setattr(run, "terraform_capture", lambda *a: json.dumps(state))
    monkeypatch.setattr(run, "save", lambda: None)
    monkeypatch.setattr(
        run, "stop_crawlers", lambda s, n: order.append(("stop", n, s)) or []
    )
    monkeypatch.setattr(run, "idp_cli", lambda *a, **k: order.append("delete"))
    run.phase_new_destroy()
    assert order == [("stop", "gitfnew2", state), "delete"]


def test_the_migration_old_destroy_stops_crawlers_first(tmp_path, monkeypatch):
    _tmt, run = _tmt_run(tmp_path)
    order = []
    state = _tf_state(("aws_glue_crawler", CRAWLER))
    monkeypatch.setattr(run, "old_state", lambda: state)
    monkeypatch.setattr(run, "save", lambda: None)
    monkeypatch.setattr(run, "api_gateway_role", lambda: {"arn": ""})
    monkeypatch.setattr(run, "terraform_capture", lambda *a: "")
    monkeypatch.setattr(
        run, "stop_crawlers", lambda s, n: order.append(("stop", n, s)) or []
    )
    monkeypatch.setattr(
        run, "terraform", lambda d, *a, **k: order.append(f"terraform {a[0]}")
    )
    run.phase_old_destroy()
    assert order == [("stop", "gitf2", state), "terraform apply"]


def test_the_no_cloudformation_driver_inherits_the_upgrade_destroy():
    import terraform_no_cloudformation_test as tnc
    import terraform_upgrade_test as tut

    assert tnc.Run.phase_destroy is tut.Run.phase_destroy


def test_the_upgrade_drivers_destroy_stops_crawlers_first(tmp_path, monkeypatch):
    import terraform_upgrade_test as tut

    run = tut.Run(
        tut.Settings(
            stack_name="tfup1",
            admin_email="admin@example.com",
            region="us-west-2",
            work_dir=tmp_path,
            terraform_bin="terraform",
            from_module_url="https://example.com/idp-terraform-0.6.14.zip",
            to_module_url="https://example.com/idp-terraform-0.6.15.zip",
        )
    )
    run.dir.mkdir(parents=True, exist_ok=True)
    (run.dir / "main.tf").write_text("")
    order = []
    state = _tf_state(("aws_glue_crawler", CRAWLER))
    monkeypatch.setattr(run, "record_names", lambda: {})
    monkeypatch.setattr(run, "state", lambda: state)
    monkeypatch.setattr(
        run, "stop_crawlers", lambda s, n: order.append(("stop", n, s)) or []
    )
    monkeypatch.setattr(run, "idp_cli", lambda *a, **k: order.append("delete"))
    run.phase_destroy()
    assert order == [("stop", "tfup1", state), "delete"]


#: The teardown role whose ec2:DeleteNetworkInterface is held to network
#: interface ARNs. The commercial CodeBuild role's grant is on '*' with its own
#: reason in codepipeline-s3.yml (its test VPC is a throwaway stack), so it is
#: not listed here.
ENI_SWEEP_ROLES = [
    ("govcloud-runner.yml", "RunnerRole"),
]


@pytest.mark.parametrize(("template_name", "role"), ENI_SWEEP_ROLES)
def test_the_govcloud_teardown_role_may_sweep_lambda_interfaces(template_name, role):
    """The teardown's Lambda network interface sweep lists the interfaces named for
    the stack's functions and deletes the detached ones. Without both grants it
    only warned in GovCloud. The delete is bounded to network interfaces of this
    account and Region, with partition-safe ARNs."""
    statements = [
        s
        for s in _statements_for_role(load_template(CFN_DIR / template_name), role)
        if s.get("Effect") == "Allow"
    ]

    def _granting(action):
        return [
            s
            for s in statements
            if action.lower() in {a.lower() for a in _as_list(s.get("Action"))}
        ]

    describe = _granting("ec2:DescribeNetworkInterfaces")
    assert describe, f"{role} does not grant ec2:DescribeNetworkInterfaces"
    assert all(
        (s.get("Condition") or {}).get("StringEquals", {}).get("aws:RequestedRegion")
        for s in describe
    ), "ec2:DescribeNetworkInterfaces is not bounded to the Region"

    delete = _granting("ec2:DeleteNetworkInterface")
    assert delete, f"{role} does not grant ec2:DeleteNetworkInterface"
    for s in delete:
        resources = [
            r if isinstance(r, str) else str(r.get("Fn::Sub"))
            for r in _as_list(s.get("Resource"))
        ]
        assert resources == [
            "arn:${AWS::Partition}:ec2:${AWS::Region}:${AWS::AccountId}"
            ":network-interface/*"
        ], resources
        assert len(_as_list(s.get("Action"))) == 1, "keep the delete on its own"
