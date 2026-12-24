# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The order of a test stack's teardown: the stack first, its `-iam` stack after.

Issue #2753. Every test stack is deployed, and so deleted, through the
CloudFormation service role its `<stack>-iam` stack holds. `cleanup_stack` used
to delete that stack whatever had happened to the main delete, and print
"Cleanup completed" either way: when `idp-cli delete --wait` gave up while the
delete went on, or the delete failed, the role went first and the main stack was
left DELETE_FAILED with no role a retry could use, while the run reported a
clean teardown.

Two layers are pinned here:

* `teardown_sweeps.wait_for_stack_delete`, driven through a real boto3 client
  under botocore's Stubber, so the responses (and the "does not exist" error) are
  the shapes CloudFormation's API model allows;
* `codebuild_deployment.cleanup_stack` against a small in-memory account in
  which the main stack's delete *needs* the role: removing the `-iam` stack while
  the main stack is still deleting turns it DELETE_FAILED, exactly as
  CloudFormation does. The ordering is therefore read off the account's end
  state, not off which function was called first.

No test reaches AWS: the Stubber client has fake credentials and a fixed region,
and every other client is replaced.
"""

from datetime import datetime, timezone
from types import SimpleNamespace

import boto3
import pytest
from botocore.stub import Stubber

pytestmark = pytest.mark.unit

STACK = "idp-1220-101010"
IAM_STACK = f"{STACK}-iam"
ROLE_GONE_REASON = (
    "Role arn:aws:iam::123456789012:role/x is invalid or cannot be assumed"
)


# --------------------------------------------------------------------------- #
# wait_for_stack_delete, through botocore's Stubber
# --------------------------------------------------------------------------- #


def _cfn_client():
    return boto3.client(
        "cloudformation",
        region_name="us-east-1",
        aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
        aws_secret_access_key="fake-secret-key-EXAMPLE",
    )


def _stack(status, reason=None):
    stack = {
        "StackName": STACK,
        "StackId": f"arn:aws:cloudformation:us-east-1:123456789012:stack/{STACK}/1",
        "CreationTime": "2026-12-20T00:00:00Z",
        "StackStatus": status,
    }
    if reason:
        stack["StackStatusReason"] = reason
    return {"Stacks": [stack]}


def _add_status(stubber, status, reason=None):
    stubber.add_response(
        "describe_stacks", _stack(status, reason), {"StackName": STACK}
    )


def _add_gone(stubber):
    stubber.add_client_error(
        "describe_stacks",
        service_error_code="ValidationError",
        service_message=f"Stack with id {STACK} does not exist",
        expected_params={"StackName": STACK},
    )


class _Clock:
    """A fake monotonic clock that `sleep` advances."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds

    def __call__(self):
        return self.now


def _wait(ts, cf, clock, wait_seconds=120, poll_seconds=30):
    return ts.wait_for_stack_delete(
        cf,
        STACK,
        wait_seconds=wait_seconds,
        poll_seconds=poll_seconds,
        sleep=clock.sleep,
        clock=clock,
    )


@pytest.fixture
def ts(cbd):
    return cbd.teardown_sweeps


def test_a_stack_still_deleting_is_waited_for_until_it_is_gone(ts):
    cf, clock = _cfn_client(), _Clock()
    with Stubber(cf) as stub:
        _add_status(stub, "DELETE_IN_PROGRESS")
        _add_status(stub, "DELETE_IN_PROGRESS")
        _add_gone(stub)
        outcome = _wait(ts, cf, clock)
        stub.assert_no_pending_responses()
    assert outcome.deleted and not outcome.timed_out
    assert outcome.finding() == ""
    assert clock.sleeps == [30, 30]


def test_delete_complete_read_by_id_counts_as_deleted(ts):
    cf, clock = _cfn_client(), _Clock()
    with Stubber(cf) as stub:
        _add_status(stub, "DELETE_COMPLETE")
        outcome = _wait(ts, cf, clock)
    assert outcome.deleted
    assert clock.sleeps == []


def test_a_stack_already_gone_is_deleted_without_waiting(ts):
    cf, clock = _cfn_client(), _Clock()
    with Stubber(cf) as stub:
        _add_gone(stub)
        outcome = _wait(ts, cf, clock)
        stub.assert_no_pending_responses()
    assert outcome.deleted
    assert clock.sleeps == []


def test_delete_failed_is_final_and_carries_its_reason(ts):
    cf, clock = _cfn_client(), _Clock()
    with Stubber(cf) as stub:
        _add_status(stub, "DELETE_IN_PROGRESS")
        _add_status(stub, "DELETE_FAILED", ROLE_GONE_REASON)
        outcome = _wait(ts, cf, clock)
        stub.assert_no_pending_responses()
    assert not outcome.deleted and not outcome.timed_out
    assert outcome.status == "DELETE_FAILED"
    assert outcome.reason == ROLE_GONE_REASON
    finding = outcome.finding()
    assert STACK in finding and "DELETE_FAILED" in finding
    assert ROLE_GONE_REASON in finding
    # Final: one poll interval, then no more reads (the stub would refuse one).
    assert clock.sleeps == [30]


def test_a_status_the_delete_never_reached_is_final(ts):
    # `idp-cli delete` failed before CloudFormation started deleting.
    cf, clock = _cfn_client(), _Clock()
    with Stubber(cf) as stub:
        _add_status(stub, "CREATE_COMPLETE")
        outcome = _wait(ts, cf, clock)
    assert not outcome.deleted and outcome.status == "CREATE_COMPLETE"
    assert clock.sleeps == []


def test_a_delete_still_in_progress_at_the_deadline_times_out(ts):
    cf, clock = _cfn_client(), _Clock()
    with Stubber(cf) as stub:
        for _ in range(5):
            _add_status(stub, "DELETE_IN_PROGRESS")
        outcome = _wait(ts, cf, clock, wait_seconds=120, poll_seconds=30)
        stub.assert_no_pending_responses()
    assert not outcome.deleted and outcome.timed_out
    assert outcome.status == "DELETE_IN_PROGRESS"
    assert "after waiting 120s" in outcome.finding()
    # Bounded: reads at 0, 30, 60, 90 and 120 seconds, then it stops.
    assert clock.sleeps == [30, 30, 30, 30]


def test_an_unreadable_status_is_retried_and_never_read_as_gone(ts):
    cf, clock = _cfn_client(), _Clock()
    with Stubber(cf) as stub:
        stub.add_client_error("describe_stacks", service_error_code="Throttling")
        _add_gone(stub)
        outcome = _wait(ts, cf, clock)
    assert outcome.deleted
    assert clock.sleeps == [30]

    cf, clock = _cfn_client(), _Clock()
    with Stubber(cf) as stub:
        for _ in range(3):
            stub.add_client_error("describe_stacks", service_error_code="AccessDenied")
        outcome = _wait(ts, cf, clock, wait_seconds=60)
    assert not outcome.deleted and outcome.timed_out
    assert outcome.status == "UNKNOWN" and "AccessDenied" in outcome.reason


# --------------------------------------------------------------------------- #
# cleanup_stack, against an account in which the delete needs the role
# --------------------------------------------------------------------------- #


class _Account:
    """The main stack and its `-iam` stack, by status.

    `idp-cli delete` starts the main delete. Each describe_stacks of the main
    stack advances it one step; after `steps` reads it is gone, provided the
    service role (the `-iam` stack) still exists. If the role is gone first, it
    ends DELETE_FAILED with CloudFormation's reason, as in the CI account.
    """

    def __init__(self, steps=2, *, fails=False, never_finishes=False, exists=True):
        self.main = "CREATE_COMPLETE" if exists else None
        self.main_reason = ""
        self.iam_stack = "CREATE_COMPLETE"
        self.steps = steps
        self.fails = fails
        self.never_finishes = never_finishes
        self.events = []

    # The `idp-cli delete --wait` command, which here gives up early (exit -1,
    # run_command's timeout) while CloudFormation goes on deleting.
    def run_command(self, cmd, **_kw):
        if "idp-cli delete" in cmd:
            self.events.append("delete main")
            if self.main is not None:
                self.main = "DELETE_IN_PROGRESS"
            return SimpleNamespace(returncode=-1, stdout="", stderr="timed out")
        status = self.main or "NOT_FOUND"
        return SimpleNamespace(returncode=0, stdout=status, stderr="")

    def describe_stacks(self, StackName):  # noqa: N803
        assert StackName == STACK, StackName
        self.events.append(f"read main ({self.main})")
        if self.main == "DELETE_IN_PROGRESS" and not self.never_finishes:
            if self.iam_stack is None:
                self.main, self.main_reason = "DELETE_FAILED", ROLE_GONE_REASON
            elif self.fails:
                self.main = "DELETE_FAILED"
                self.main_reason = "The bucket you tried to delete is not empty"
            else:
                self.steps -= 1
                if self.steps <= 0:
                    self.main = None
        if self.main is None:
            raise _ValidationError(f"Stack with id {STACK} does not exist")
        stack = {"StackName": STACK, "StackStatus": self.main}
        if self.main_reason:
            stack["StackStatusReason"] = self.main_reason
        return {"Stacks": [stack]}

    def cleanup_iam_resources(self, stack_name):
        assert stack_name == STACK
        self.events.append(f"delete -iam (main {self.main})")
        self.iam_stack = None
        return []


class _ValidationError(Exception):
    def __init__(self, message):
        super().__init__(f"An error occurred (ValidationError): {message}")
        self.response = {"Error": {"Code": "ValidationError", "Message": message}}


@pytest.fixture
def account(cbd, monkeypatch, real_stack_delete_confirmation):
    def install(acct):
        monkeypatch.setattr(cbd, "run_command", acct.run_command)
        monkeypatch.setattr(cbd, "cleanup_iam_resources", acct.cleanup_iam_resources)
        monkeypatch.setattr(
            cbd.boto3,
            "client",
            lambda service, **_kw: {"cloudformation": acct}[service],
        )
        monkeypatch.setattr(cbd, "cancel_bedrock_ingestion_jobs", lambda s: None)
        monkeypatch.setattr(cbd, "_read_stack_kms_key", lambda s: (None, []))
        monkeypatch.setattr(cbd, "_schedule_stack_kms_key", lambda s, k: [])
        monkeypatch.setattr(cbd, "_record_stack_for_sweep", lambda s: (None, []))
        # The 2742 crawler stop, when present, reads its own clients.
        if hasattr(cbd, "_stop_crawlers_before_delete"):
            monkeypatch.setattr(cbd, "_stop_crawlers_before_delete", lambda *a, **k: [])
        monkeypatch.setattr(cbd, "STACK_DELETE_POLL_SECONDS", 0)
        monkeypatch.setattr(cbd, "STACK_DELETE_CONFIRM_SECONDS", 0.5)
        return acct

    return install


def test_the_iam_stack_is_deleted_only_after_the_main_stack_is_gone(cbd, account):
    acct = account(_Account(steps=2))

    findings = cbd.cleanup_stack({"stack_name": STACK})

    assert findings == []
    assert findings.stack_deleted is True
    # The account's end state: both gone, and the main one never failed.
    assert acct.main is None and acct.iam_stack is None
    # The -iam stack went only once the main stack read as gone.
    assert acct.events[-1] == "delete -iam (main None)"
    assert acct.events.index("delete main") < acct.events.index(
        "delete -iam (main None)"
    )


def test_a_failed_main_delete_keeps_the_iam_stack_and_is_a_finding(
    cbd, account, capsys
):
    acct = account(_Account(fails=True))

    findings = cbd.cleanup_stack({"stack_name": STACK})

    assert acct.iam_stack == "CREATE_COMPLETE"  # kept, so a retry has the role
    assert not any(e.startswith("delete -iam") for e in acct.events)
    assert findings.stack_deleted is False
    assert len(findings) == 1
    finding = findings[0]
    assert finding == findings.stack_finding
    assert STACK in finding and "DELETE_FAILED" in finding
    assert "The bucket you tried to delete is not empty" in finding
    assert f"{IAM_STACK}" in finding and "kept" in finding
    out = capsys.readouterr().out
    assert "Cleanup completed" not in out
    assert "✅ stack deleted" not in out


def test_a_main_delete_still_running_at_the_deadline_keeps_the_iam_stack(cbd, account):
    acct = account(_Account(never_finishes=True))

    findings = cbd.cleanup_stack({"stack_name": STACK})

    assert acct.iam_stack == "CREATE_COMPLETE"
    assert acct.main == "DELETE_IN_PROGRESS"
    assert findings.stack_deleted is False
    assert len(findings) == 1
    assert "DELETE_IN_PROGRESS" in findings[0] and "after waiting" in findings[0]


def test_a_stack_already_gone_still_has_its_iam_stack_deleted(cbd, account):
    acct = account(_Account(exists=False))

    findings = cbd.cleanup_stack({"stack_name": STACK})

    assert findings == [] and findings.stack_deleted is True
    assert acct.iam_stack is None


def test_a_callers_own_resources_go_after_the_stack_and_before_its_iam_stack(
    cbd, account
):
    """The ECR repository probe's repository is removed with a role the -iam
    stack holds, and the stack's functions name it, so it goes in between."""
    acct = account(_Account(steps=2))

    def _remove():
        acct.events.append(f"remove own (main {acct.main}, iam {acct.iam_stack})")
        return []

    findings = cbd.cleanup_stack({"stack_name": STACK}, before_iam_cleanup=_remove)

    assert findings == [] and findings.stack_deleted is True
    own = acct.events.index("remove own (main None, iam CREATE_COMPLETE)")
    assert own < acct.events.index("delete -iam (main None)")


def test_what_the_callers_removal_reports_is_a_finding(cbd, account):
    acct = account(_Account())

    findings = cbd.cleanup_stack(
        {"stack_name": STACK}, before_iam_cleanup=lambda: ["repository r still exists"]
    )

    assert findings == ["repository r still exists"]
    assert findings.stack_deleted is True and acct.iam_stack is None


def test_a_removal_that_raises_is_a_finding_and_the_iam_stack_still_goes(cbd, account):
    acct = account(_Account())

    def _raise():
        raise RuntimeError("ExpiredToken")

    findings = cbd.cleanup_stack({"stack_name": STACK}, before_iam_cleanup=_raise)

    assert findings == ["the probe's own resources were not removed: ExpiredToken"]
    assert acct.iam_stack is None


def test_a_stack_left_standing_keeps_the_callers_resources_and_says_so(cbd, account):
    acct = account(_Account(fails=True))
    called = []

    findings = cbd.cleanup_stack(
        {"stack_name": STACK}, before_iam_cleanup=lambda: called.append(1) or []
    )

    assert called == []
    assert findings.stack_deleted is False
    assert findings[1] == (
        "the probe's own resources were kept with the stack it left standing"
    )
    assert acct.iam_stack == "CREATE_COMPLETE"


def test_cleanup_iam_false_leaves_the_iam_stack_to_its_caller(cbd, account):
    """The CloudFormation-upgrade driver deletes its stack here while the pre-stack
    belongs to run_cfn_upgrade, which deletes it after the driver."""
    acct = account(_Account())
    called = []

    findings = cbd.cleanup_stack(
        {"stack_name": STACK},
        cleanup_iam=False,
        before_iam_cleanup=lambda: called.append(acct.main) or [],
    )

    assert findings == [] and findings.stack_deleted is True
    assert acct.main is None
    assert acct.iam_stack == "CREATE_COMPLETE"
    assert not any(e.startswith("delete -iam") for e in acct.events)
    assert called == [None]


def test_a_failed_main_delete_fails_the_runs_teardown_verdict(cbd, account):
    account(_Account(fails=True))

    teardown = cbd.teardown_primary_stack({"stack_name": STACK, "success": True}, STACK)

    assert teardown["retained"] is False
    assert len(teardown["findings"]) == 1
    summary = cbd.build_consolidated_summary(
        STACK, {"stack_name": STACK, "success": True, "teardown": teardown}, [], True
    )
    assert "OVERALL: FAIL" in summary
    assert "DELETE_FAILED" in summary


# --------------------------------------------------------------------------- #
# The callers whose verdict did not read cleanup_stack's findings
# --------------------------------------------------------------------------- #


def _not_deleted():
    return _deleted_or_not(False)


def _deleted_or_not(deleted):
    finding = "" if deleted else f"stack {STACK} was not deleted: final status X"
    return SimpleNamespace(stack_deleted=deleted, stack_finding=finding)


def test_a_stack_left_standing_fails_a_result_that_had_passed(cbd):
    result: dict = {"success": True}
    cbd._fold_stack_delete_failure(result, _not_deleted())
    assert result["success"] is False
    assert result["failure_type"] == "teardown"
    assert "was not deleted" in result["error"]


def test_an_earlier_failure_is_kept_first(cbd):
    result: dict = {"success": False, "error": "deploy broke", "failure_type": "deploy"}
    cbd._fold_stack_delete_failure(result, _not_deleted())
    assert result["failure_type"] == "deploy"
    assert result["error"].startswith("deploy broke; teardown: stack")


def test_a_deleted_stack_or_a_plain_list_changes_nothing(cbd):
    for teardown in (_deleted_or_not(True), [], None, ["an IAM finding"]):
        result = {"success": True}
        cbd._fold_stack_delete_failure(result, teardown)
        assert result == {"success": True}, teardown


def test_a_probe_whose_stack_is_left_standing_fails(cbd, monkeypatch):
    monkeypatch.setattr(
        cbd,
        "create_iam_resources",
        lambda stack_name, shared_boundary=False: ("role-arn", "boundary-arn"),
    )
    monkeypatch.setattr(cbd, "generate_stack_name", lambda: "idp-1220-000000")
    monkeypatch.setattr(
        cbd,
        "run_command",
        lambda cmd, **_kw: SimpleNamespace(
            returncode=0, stdout="CREATE_COMPLETE", stderr=""
        ),
    )
    monkeypatch.setattr(
        cbd,
        "cleanup_stack",
        lambda result: cbd.TeardownFindings(
            ["stack x was not deleted"],
            stack_deleted=False,
            stack_finding="stack x was not deleted",
        ),
    )
    probe = SimpleNamespace(
        name="p",
        stack_suffix="p",
        deploy_params={},
        validate_fn=lambda stack_name: {"success": True},
    )

    result = cbd._run_probe_attempt(probe, "a@b.com", "https://tmpl", {})

    assert result["success"] is False
    assert result["failure_type"] == "teardown"
    assert result["error"] == "stack x was not deleted"


def test_the_primary_retry_stops_when_the_rolled_back_stack_did_not_delete(
    cbd, monkeypatch
):
    # A redeploy under the same name cannot work while the stack stands, so the
    # retry ends and the stack's finding is reported with the deploy failure.
    from test_progressive_summary import _cwl_race_events, _stub_suite

    _stub_suite(cbd, monkeypatch)
    attempts = []
    monkeypatch.setattr(cbd, "_capture_cf_events", lambda r, *n: None)
    monkeypatch.setattr(
        cbd,
        "cleanup_stack",
        lambda r: cbd.TeardownFindings(
            ["stack idp-x was not deleted"],
            stack_deleted=False,
            stack_finding="stack idp-x was not deleted",
        ),
    )

    def fake_attempt(stack_name, admin_email, template_url):
        attempts.append(stack_name)
        return {
            "stack_name": stack_name,
            "success": False,
            "failure_type": "deploy",
            "error": "log group does not exist",
            "cf_events": _cwl_race_events(),
        }

    monkeypatch.setattr(cbd, "_deploy_primary_stack_attempt", fake_attempt)

    result = cbd.deploy_and_test_stack("idp-x", "a@b.com", "https://t")

    assert attempts == ["idp-x"]  # not redeployed
    assert result["success"] is False
    assert result["failure_type"] == "deploy"
    assert result["error"] == (
        "log group does not exist; teardown: stack idp-x was not deleted"
    )
    assert "retried_transient_logs_race" not in result


def test_a_probe_does_not_retry_over_a_stack_left_standing(cbd, monkeypatch):
    # The first attempt hit the retried deploy race and its stack did not
    # delete. A retry would run under a new name, and its result would replace
    # this one, so the stack left standing would go unreported.
    from test_progressive_summary import _cwl_race_events

    names = iter(["idp-1220-000001", "idp-1220-000002"])
    deployed = []
    monkeypatch.setattr(cbd, "generate_stack_name", lambda: next(names))
    monkeypatch.setattr(
        cbd,
        "create_iam_resources",
        lambda stack_name, shared_boundary=False: ("role-arn", "boundary-arn"),
    )

    def _run_command(cmd, **_kw):
        if "idp-cli deploy" in cmd:
            deployed.append(cmd)
            raise RuntimeError("Stack deployment failed: log group does not exist")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(cbd, "run_command", _run_command)
    monkeypatch.setattr(
        cbd,
        "_capture_cf_events",
        lambda result, *names: result.update(cf_events=_cwl_race_events()),
    )
    monkeypatch.setattr(
        cbd,
        "cleanup_stack",
        lambda r: cbd.TeardownFindings(
            [f"stack {r['stack_name']} was not deleted"],
            stack_deleted=False,
            stack_finding=f"stack {r['stack_name']} was not deleted",
        ),
    )
    probe = SimpleNamespace(
        name="p",
        stack_suffix="p",
        deploy_params={},
        requires_vpc=False,
        validate_fn=lambda stack_name: {"success": True},
    )

    result = cbd.deploy_and_test_probe(probe, "a@b.com", "https://tmpl")

    assert len(deployed) == 1  # not retried
    assert result["success"] is False
    assert "stack idp-1220-000001-p was not deleted" in result["error"]
    assert "retried_transient_logs_race" not in result


def test_a_malformed_request_is_not_read_as_a_deleted_stack(ts):
    # ValidationError is CloudFormation's catch-all 400: only the "does not
    # exist" message says the stack is gone, so this one keeps the role.
    cf, clock = _cfn_client(), _Clock()
    with Stubber(cf) as stub:
        for _ in range(3):
            stub.add_client_error(
                "describe_stacks",
                service_error_code="ValidationError",
                service_message="1 validation error detected: Value at "
                "'stackName' failed to satisfy constraint",
            )
        outcome = _wait(ts, cf, clock, wait_seconds=60)
    assert not outcome.deleted and outcome.status == "UNKNOWN"
    assert "failed to satisfy constraint" in outcome.reason


def test_a_client_that_cannot_be_built_is_not_a_deleted_stack(
    cbd, monkeypatch, real_stack_delete_confirmation
):
    def _no_client(*_a, **_k):
        raise RuntimeError("no credentials")

    monkeypatch.setattr(cbd.boto3, "client", _no_client)
    outcome = cbd._confirm_stack_deleted(STACK)
    assert not outcome.deleted and outcome.status == "UNKNOWN"
    assert "no credentials" in outcome.reason


# --------------------------------------------------------------------------- #
# A delete that failed only on roles already deleted is retried once
#
# These fakes are hand-built event pages, with nested stacks read by ARN as
# CloudFormation names them. Each event carries every field DescribeStackEvents
# requires, and `test_the_hand_built_event_pages_match_the_api_model` hands every
# page the fakes below produce to botocore's Stubber, which validates a response
# against the API model, so a shape the real API cannot return fails there.
# --------------------------------------------------------------------------- #

NESTED_ARN = (
    "arn:aws:cloudformation:us-east-1:123456789012:stack/"
    f"{STACK}-APIRESOLVERSTACK-1ABC/0ddacc20"
)
ROLE = f"{STACK}-A-TestResultsResolverFuncti-fkmPP3WcJPRv"
DENIED = (
    "User: arn:aws:sts::123456789012:assumed-role/x/AWSCloudFormation is not "
    "authorized to perform: iam:DeleteRolePolicy on resource: role "
    f"{ROLE} because no identity-based policy allows the iam:DeleteRolePolicy action"
)


def _event(stack, logical, kind, status, physical=""):
    return {
        "StackId": f"arn:aws:cloudformation:us-east-1:123456789012:stack/{stack}/1",
        "EventId": f"{logical}-{status}",
        "Timestamp": datetime(2026, 12, 21, tzinfo=timezone.utc),
        "StackName": stack,
        "LogicalResourceId": logical,
        "ResourceType": kind,
        "ResourceStatus": status,
        "PhysicalResourceId": physical,
    }


class _Events:
    """describe_stack_events, newest first, for the parent and one nested stack."""

    def __init__(self, nested_failures, earlier_parent_failure=None):
        self.pages = {
            STACK: [
                _event(STACK, STACK, "AWS::CloudFormation::Stack", "DELETE_FAILED"),
                _event(
                    STACK,
                    "APIRESOLVERSTACK",
                    "AWS::CloudFormation::Stack",
                    "DELETE_FAILED",
                    NESTED_ARN,
                ),
                _event(
                    STACK, STACK, "AWS::CloudFormation::Stack", "DELETE_IN_PROGRESS"
                ),
            ]
            + ([earlier_parent_failure] if earlier_parent_failure else []),
            NESTED_ARN: [
                _event(
                    "nested", "nested", "AWS::CloudFormation::Stack", "DELETE_FAILED"
                )
            ]
            + nested_failures
            + [
                _event(
                    "nested",
                    "nested",
                    "AWS::CloudFormation::Stack",
                    "DELETE_IN_PROGRESS",
                )
            ],
        }

    def describe_stack_events(self, StackName, NextToken=None):  # noqa: N803
        return {"StackEvents": self.pages[StackName]}


class _NoSuchEntity(Exception):
    def __init__(self):
        super().__init__("An error occurred (NoSuchEntity) when calling GetRole")
        self.response = {"Error": {"Code": "NoSuchEntity"}}


class _Iam:
    def __init__(self, existing=()):
        self.existing = set(existing)
        self.reads = []

    def get_role(self, RoleName):  # noqa: N803
        self.reads.append(RoleName)
        if RoleName not in self.existing:
            raise _NoSuchEntity()
        return {"Role": {"RoleName": RoleName}}


def _role_failed(physical=ROLE):
    return _event(
        "nested",
        "TestResultsResolverFunctionRole",
        "AWS::IAM::Role",
        "DELETE_FAILED",
        physical,
    )


def test_a_failure_only_on_a_deleted_role_in_a_nested_stack_is_retryable(ts):
    iam = _Iam()
    roles = ts.deleted_roles_behind_delete_failure(
        _Events([_role_failed(), _role_failed()]), iam, STACK
    )
    assert roles == [ROLE]
    assert iam.reads == [ROLE]  # read once, though the role failed twice


def test_a_role_that_still_exists_is_not_retryable(ts):
    assert (
        ts.deleted_roles_behind_delete_failure(
            _Events([_role_failed()]), _Iam(existing=[ROLE]), STACK
        )
        is None
    )


def test_any_other_failed_resource_is_not_retryable(ts):
    bucket = _event("nested", "Bucket", "AWS::S3::Bucket", "DELETE_FAILED", "b")
    assert (
        ts.deleted_roles_behind_delete_failure(
            _Events([_role_failed(), bucket]), _Iam(), STACK
        )
        is None
    )


def test_a_failure_from_an_earlier_delete_attempt_is_not_read(ts):
    """Only the latest attempt counts: an older bucket failure before the parent's
    DELETE_IN_PROGRESS does not stop a retry the current failure qualifies for."""
    older = _event(STACK, "Bucket", "AWS::S3::Bucket", "DELETE_FAILED", "b")
    roles = ts.deleted_roles_behind_delete_failure(
        _Events([_role_failed()], earlier_parent_failure=older), _Iam(), STACK
    )
    assert roles == [ROLE]


def test_no_failure_to_read_is_not_retryable(ts):
    assert ts.deleted_roles_behind_delete_failure(_Events([]), _Iam(), STACK) is None


class _FailsOnceAccount(_Account):
    """The first delete ends DELETE_FAILED on a role already gone; the next one
    completes, as CloudFormation does once it reads the role as deleted."""

    def __init__(self):
        super().__init__(steps=1)
        self.deletes = 0

    def run_command(self, cmd, **kw):
        if "idp-cli delete" in cmd:
            self.deletes += 1
        return super().run_command(cmd, **kw)

    def describe_stacks(self, StackName):  # noqa: N803
        if self.main == "DELETE_IN_PROGRESS" and self.deletes == 1:
            self.events.append("read main (DELETE_IN_PROGRESS)")
            self.main, self.main_reason = "DELETE_FAILED", DENIED
            return {
                "Stacks": [
                    {
                        "StackName": STACK,
                        "StackStatus": self.main,
                        "StackStatusReason": self.main_reason,
                    }
                ]
            }
        return super().describe_stacks(StackName)


def test_a_delete_that_failed_on_a_deleted_role_is_retried_once_and_completes(
    cbd, account, monkeypatch
):
    acct = account(_FailsOnceAccount())
    asked = []
    monkeypatch.setattr(
        cbd,
        "_deleted_roles_behind_delete_failure",
        lambda stack: asked.append(stack) or [ROLE],
    )

    findings = cbd.cleanup_stack({"stack_name": STACK})

    assert asked == [STACK]
    assert acct.deletes == 2
    assert findings == [] and findings.stack_deleted is True
    assert acct.main is None and acct.iam_stack is None
    assert acct.events[-1] == "delete -iam (main None)"


def test_a_delete_failure_that_does_not_qualify_is_not_retried(
    cbd, account, monkeypatch
):
    acct = account(_FailsOnceAccount())
    monkeypatch.setattr(cbd, "_deleted_roles_behind_delete_failure", lambda s: None)

    findings = cbd.cleanup_stack({"stack_name": STACK})

    assert acct.deletes == 1
    assert findings.stack_deleted is False
    assert acct.iam_stack == "CREATE_COMPLETE"


def test_a_delete_still_running_at_the_deadline_is_not_retried(
    cbd, account, monkeypatch
):
    """The status gate: only DELETE_FAILED is final. A delete still running when the
    confirmation window ends is not read for failures, whatever they would say."""
    acct = account(_Account(never_finishes=True))
    asked = []
    monkeypatch.setattr(
        cbd,
        "_deleted_roles_behind_delete_failure",
        lambda stack: asked.append(stack) or [ROLE],
    )

    findings = cbd.cleanup_stack({"stack_name": STACK})

    assert asked == []
    assert acct.events.count("delete main") == 1
    assert findings.stack_deleted is False
    assert "after a second delete" not in findings.stack_finding


def test_a_failed_retry_says_a_second_delete_was_made(cbd, account, monkeypatch):
    acct = account(_Account(fails=True))
    monkeypatch.setattr(cbd, "_deleted_roles_behind_delete_failure", lambda s: [ROLE])

    findings = cbd.cleanup_stack({"stack_name": STACK})

    assert acct.events.count("delete main") == 2
    assert findings.stack_deleted is False
    assert "after a second delete" in findings.stack_finding
    assert acct.iam_stack == "CREATE_COMPLETE"


class _PagedEvents(_Events):
    """The parent's latest attempt split across two pages."""

    def describe_stack_events(self, StackName, NextToken=None):  # noqa: N803
        events = self.pages[StackName]
        if StackName != STACK:
            return {"StackEvents": events}
        if NextToken is None:
            return {"StackEvents": events[:1], "NextToken": "page-2"}
        assert NextToken == "page-2"
        return {"StackEvents": events[1:]}


def test_the_latest_attempt_is_read_across_pages(ts):
    roles = ts.deleted_roles_behind_delete_failure(
        _PagedEvents([_role_failed()]), _Iam(), STACK
    )
    assert roles == [ROLE]


def test_a_role_failure_with_no_physical_id_is_not_retryable(ts):
    assert (
        ts.deleted_roles_behind_delete_failure(
            _Events([_role_failed(physical="")]), _Iam(), STACK
        )
        is None
    )


class _DeepEvents:
    """Nested stacks failing one inside another, deeper than the walk follows."""

    def __init__(self, depth):
        self.depth = depth

    def describe_stack_events(self, StackName, NextToken=None):  # noqa: N803
        level = 0 if StackName == STACK else int(StackName.rsplit("/", 1)[-1])
        name = STACK if level == 0 else f"nested-{level}"
        child = f"arn:aws:cloudformation:us-east-1:123456789012:stack/n/{level + 1}"
        events = [_event(name, name, "AWS::CloudFormation::Stack", "DELETE_FAILED")]
        if level < self.depth:
            events.append(
                _event(
                    name,
                    f"N{level}",
                    "AWS::CloudFormation::Stack",
                    "DELETE_FAILED",
                    child,
                )
            )
        else:
            events.append(_role_failed())
        events.append(
            _event(name, name, "AWS::CloudFormation::Stack", "DELETE_IN_PROGRESS")
        )
        return {"StackEvents": events}


def test_nesting_deeper_than_the_walk_follows_is_not_retryable(ts):
    within = ts.MAX_NESTED_STACK_DEPTH
    assert ts.deleted_roles_behind_delete_failure(
        _DeepEvents(within), _Iam(), STACK
    ) == [ROLE]
    assert (
        ts.deleted_roles_behind_delete_failure(_DeepEvents(within + 1), _Iam(), STACK)
        is None
    )


def test_a_nested_stack_failure_its_own_events_do_not_explain_is_not_retryable(ts):
    """A nested stack can end DELETE_FAILED with no failed resource in its own
    events. It is recorded as itself, so a deleted role failing beside it does not
    make the delete look retryable (#2788)."""
    parent_role = _event(
        STACK, "AdminRole", "AWS::IAM::Role", "DELETE_FAILED", f"{STACK}-AdminRole"
    )
    events = _Events([], earlier_parent_failure=None)
    events.pages[STACK].insert(1, parent_role)

    assert ts.deleted_roles_behind_delete_failure(events, _Iam(), STACK) is None


def _every_fake_event_page():
    pages = []
    for fake in (
        _Events([_role_failed()]),
        _Events(
            [],
            earlier_parent_failure=_event(
                STACK, "Bucket", "AWS::S3::Bucket", "DELETE_FAILED", "b"
            ),
        ),
    ):
        pages += [{"StackEvents": events} for events in fake.pages.values()]
    deep = _DeepEvents(2)
    pages.append(deep.describe_stack_events(STACK))
    for level in (1, 2):
        pages.append(
            deep.describe_stack_events(
                f"arn:aws:cloudformation:us-east-1:123456789012:stack/n/{level}"
            )
        )
    return pages


def test_the_hand_built_event_pages_match_the_api_model():
    """Stubber.add_response validates each page against DescribeStackEvents'
    output shape and raises on a field the model lacks or a required one missing."""
    cf = _cfn_client()
    stub = Stubber(cf)
    pages = _every_fake_event_page()
    for page in pages:
        stub.add_response("describe_stack_events", page)
    assert len(pages) >= 6
