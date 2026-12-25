# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The stack test must put the Region's API Gateway logging role back.

Issue #2924: the template sets the Region-wide ``cloudwatchRoleArn`` to the test
stack's own role and retains both on delete, and the stack test neither recorded
the previous value nor restored it. These tests drive ``apigw_account_role`` and
``stacktest.sh``'s wiring of it with stub clients; nothing reaches AWS.
"""

import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import apigw_account_role as subject  # noqa: E402

STACK = "idp-seller-entitlement-citest"
STACK_ROLE = "idp-seller-entitlement-citest-ApiGatewayCloudWatchRole-ABC123"
PRIOR_ROLE = "shared-apigw-logging-role"


def arn(name: str) -> str:
    return f"arn:aws:iam::111122223333:role/{name}"


class NotFound(Exception):
    def __init__(self, code="NoSuchEntity"):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class ClientError(Exception):
    def __init__(self, code, message):
        super().__init__(f"An error occurred ({code}): {message}")
        self.response = {"Error": {"Code": code, "Message": message}}


class FakeAws:
    """API Gateway, IAM and CloudFormation, holding just what the helper reads."""

    def __init__(self, setting="", roles=(), stack_role=STACK_ROLE, refuse_update=None):
        self.setting = setting
        self.roles = set(roles)
        self.stack_role = stack_role
        self.refuse_update = refuse_update
        self.updates = []
        self.deleted = []
        self.detached = []
        self.describe_error = None

    def __call__(self, service):
        return self

    # apigateway
    def get_account(self):
        return {"cloudwatchRoleArn": self.setting} if self.setting else {}

    def update_account(self, patchOperations):  # noqa: N803 - boto3 casing
        (op,) = patchOperations
        assert (op["op"], op["path"]) == ("replace", "/cloudwatchRoleArn")
        self.updates.append(op["value"])
        if self.refuse_update:
            raise RuntimeError(self.refuse_update)
        self.setting = op["value"]

    # iam
    def get_role(self, RoleName):  # noqa: N803
        if RoleName not in self.roles:
            raise NotFound()
        return {"Role": {"RoleName": RoleName}}

    def list_attached_role_policies(self, RoleName):  # noqa: N803
        if RoleName not in self.roles:
            raise NotFound()
        return {"AttachedPolicies": [{"PolicyArn": "arn:aws:iam::aws:policy/X"}]}

    def detach_role_policy(self, RoleName, PolicyArn):  # noqa: N803
        self.detached.append((RoleName, PolicyArn))

    def list_role_policies(self, RoleName):  # noqa: N803
        return {"PolicyNames": []}

    def delete_role(self, RoleName):  # noqa: N803
        self.roles.discard(RoleName)
        self.deleted.append(RoleName)

    # cloudformation
    def describe_stack_resource(self, StackName, LogicalResourceId):  # noqa: N803
        assert LogicalResourceId == "ApiGatewayCloudWatchRole"
        if self.describe_error:
            raise self.describe_error
        if StackName != STACK or not self.stack_role:
            raise ClientError(
                "ValidationError", f"Stack with id {StackName} does not exist"
            )
        return {"StackResourceDetail": {"PhysicalResourceId": self.stack_role}}


def run(aws, tmp_path, start_setting, start_roles):
    """Record with the account in its starting state, then let the deploy set
    the stack's role, then restore."""
    state = tmp_path / "state.json"
    aws.setting = start_setting
    aws.roles = set(start_roles)
    record_args = ["record", "--region", "us-east-1", "--state-file", str(state)]
    assert subject.main(record_args, aws) == 0
    if aws.stack_role:
        aws.setting = arn(aws.stack_role)
        aws.roles.add(aws.stack_role)
    code = subject.main(
        [
            "restore",
            "--region",
            "us-east-1",
            "--state-file",
            str(state),
            "--stack-name",
            STACK,
        ],
        aws,
    )
    return code, state


@pytest.mark.unit
def test_record_writes_the_setting_and_whether_its_role_exists(tmp_path):
    aws = FakeAws(setting=arn(PRIOR_ROLE), roles={PRIOR_ROLE})
    state = tmp_path / "s.json"
    subject.record(aws, state)
    assert json.loads(state.read_text()) == {"arn": arn(PRIOR_ROLE), "exists": True}


@pytest.mark.unit
def test_the_previous_role_is_put_back_and_the_stack_role_deleted(tmp_path):
    aws = FakeAws()
    code, _ = run(aws, tmp_path, arn(PRIOR_ROLE), {PRIOR_ROLE})
    assert code == 0
    assert aws.setting == arn(PRIOR_ROLE)
    assert aws.deleted == [STACK_ROLE]
    assert PRIOR_ROLE in aws.roles


@pytest.mark.unit
def test_a_setting_unset_before_the_run_is_cleared_again(tmp_path):
    aws = FakeAws()
    code, _ = run(aws, tmp_path, "", set())
    assert code == 0
    assert aws.updates == [""]
    assert aws.setting == ""
    assert aws.deleted == [STACK_ROLE]


@pytest.mark.unit
def test_a_previous_role_that_no_longer_exists_is_not_passed(tmp_path):
    aws = FakeAws()
    code, _ = run(aws, tmp_path, arn("deleted-role"), set())
    assert code == 0
    assert aws.updates == [""]


@pytest.mark.unit
def test_a_refused_restore_keeps_the_role_and_fails(tmp_path, capsys):
    aws = FakeAws(refuse_update="AccessDenied: iam:PassRole")
    code, _ = run(aws, tmp_path, arn(PRIOR_ROLE), {PRIOR_ROLE})
    assert code == 1
    assert aws.setting == arn(STACK_ROLE)
    assert aws.deleted == [], "the role the setting still names must not be deleted"
    err = capsys.readouterr().err
    assert "update-account" in err and arn(PRIOR_ROLE) in err


@pytest.mark.unit
def test_a_setting_changed_by_someone_else_is_left_alone(tmp_path):
    aws = FakeAws()
    state = tmp_path / "s.json"
    subject.record(FakeAws(setting=arn(PRIOR_ROLE), roles={PRIOR_ROLE}), state)
    aws.setting = arn("someone-elses-role")
    aws.roles = {STACK_ROLE, "someone-elses-role"}
    assert subject.restore(aws, state, STACK) == []
    assert aws.updates == []
    assert aws.setting == arn("someone-elses-role")
    assert aws.deleted == [STACK_ROLE]


@pytest.mark.unit
def test_a_deploy_that_never_created_the_role_changes_nothing(tmp_path):
    aws = FakeAws(stack_role=None)
    code, _ = run(aws, tmp_path, arn(PRIOR_ROLE), {PRIOR_ROLE})
    assert code == 0
    assert aws.updates == [] and aws.deleted == []
    assert aws.setting == arn(PRIOR_ROLE)


@pytest.mark.unit
def test_restore_without_a_record_changes_nothing_and_fails(tmp_path):
    aws = FakeAws(setting=arn(STACK_ROLE), roles={STACK_ROLE})
    problems = subject.restore(aws, tmp_path / "missing.json", STACK)
    assert problems and "no record" in problems[0]
    assert aws.updates == [] and aws.deleted == []


@pytest.mark.unit
def test_record_failure_is_reported_as_failure(tmp_path):
    class Unreadable(FakeAws):
        def get_account(self):
            raise RuntimeError("AccessDenied")

    assert (
        subject.main(
            ["record", "--region", "us-east-1", "--state-file", str(tmp_path / "s")],
            Unreadable(),
        )
        == 1
    )


# --- stacktest.sh wiring ------------------------------------------------------

STACKTEST = (HERE / "stacktest.sh").read_text(encoding="utf-8")


@pytest.mark.unit
def test_stacktest_records_before_it_deploys_and_refuses_without_a_record():
    record_at = STACKTEST.index('apigw_account_role.py" record')
    deploy_at = STACKTEST.index("seller-service deploy")
    assert record_at < deploy_at
    record_line = STACKTEST[record_at : STACKTEST.index("\n\n", record_at)]
    assert "|| die" in record_line


@pytest.mark.unit
def test_stacktest_restores_in_the_exit_trap_before_the_stack_is_deleted():
    body = STACKTEST[
        STACKTEST.index("teardown() {") : STACKTEST.index("trap teardown EXIT")
    ]
    restore_at = body.index('apigw_account_role.py" restore')
    assert restore_at < body.index('teardown_test_stack.sh"')
    # Registered before the deploy, so a failed deploy or probe still restores.
    assert STACKTEST.index("trap teardown EXIT") < STACKTEST.index(
        "seller-service deploy"
    )


@pytest.mark.unit
def test_an_unreadable_stack_role_is_a_problem_not_a_success(tmp_path):
    """A throttle or a missing permission says nothing about the role, so the
    restore must fail and keep the record rather than report nothing to do."""
    aws = FakeAws(setting=arn(STACK_ROLE), roles={STACK_ROLE, PRIOR_ROLE})
    state = tmp_path / "s.json"
    subject.record(FakeAws(setting=arn(PRIOR_ROLE), roles={PRIOR_ROLE}), state)
    aws.describe_error = ClientError("Throttling", "Rate exceeded")
    problems = subject.restore(aws, state, STACK)
    assert problems and "Rate exceeded" in problems[0]
    assert aws.updates == [] and aws.deleted == []
    assert json.loads(state.read_text())["arn"] == arn(PRIOR_ROLE)


@pytest.mark.unit
def test_a_retry_after_the_stack_is_gone_still_restores(tmp_path):
    """The first restore is refused; the stack is then deleted; the printed
    restore command, run again, must still put the setting back."""
    aws = FakeAws(refuse_update="AccessDenied")
    code, state = run(aws, tmp_path, arn(PRIOR_ROLE), {PRIOR_ROLE})
    assert code == 1
    assert json.loads(state.read_text())["stackRole"] == STACK_ROLE
    aws.refuse_update = None
    aws.stack_role = None  # the stack has been deleted
    assert subject.restore(aws, state, STACK) == []
    assert aws.setting == arn(PRIOR_ROLE)
    assert aws.deleted == [STACK_ROLE]


@pytest.mark.unit
def test_a_recorded_role_from_an_earlier_run_of_this_stack_is_cleared(tmp_path):
    """A previous run's refused restore left the setting naming its own role;
    this run must not pin the Region to that dead test role again."""
    earlier = f"{STACK}-ApiGatewayCloudWatchRole-OLD999"
    aws = FakeAws()
    code, _ = run(aws, tmp_path, arn(earlier), {earlier})
    assert code == 0
    assert aws.updates == [""]


# --- settle, after the stack is deleted --------------------------------------
#
# The decision `idp-cli delete` makes for a deployment's retained logging role
# (idp_sdk._core.apigw_logging_role), here for this stack's delete path. IAM and
# API Gateway are moto's; the deleted stack's resource list is a fake, because
# moto records no DELETE_SKIPPED.

STACK_ID = (
    "arn:aws:cloudformation:us-east-1:123456789012:stack/"  # arn-partition-ok: test fixture
    f"{STACK}/1"
)
APIGW_TRUST = json.dumps(
    {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"Service": "apigateway.amazonaws.com"},
                "Action": "sts:AssumeRole",
            }
        ],
    }
)


class DeletedStack:
    """``list_stack_resources`` of the deleted stack, by id."""

    def __init__(self, status="DELETE_SKIPPED", error=None):
        self.status = status
        self.error = error

    def get_paginator(self, name):
        assert name == "list_stack_resources"
        outer = self

        class Paginator:
            def paginate(self, StackName):  # noqa: N803 - boto3 casing
                if outer.error:
                    raise outer.error
                assert StackName == STACK_ID
                return [
                    {
                        "StackResourceSummaries": [
                            {
                                "LogicalResourceId": "ApiGatewayCloudWatchRole",
                                "PhysicalResourceId": STACK_ROLE,
                                "ResourceType": "AWS::IAM::Role",
                                "ResourceStatus": outer.status,
                            }
                        ]
                    }
                ]

        return Paginator()


@pytest.fixture
def moto_aws():
    boto3 = pytest.importorskip("boto3")
    moto = pytest.importorskip("moto")
    with moto.mock_aws():
        iam = boto3.client("iam", region_name="us-east-1")
        apigateway = boto3.client("apigateway", region_name="us-east-1")

        def role(name):
            return iam.create_role(RoleName=name, AssumeRolePolicyDocument=APIGW_TRUST)[
                "Role"
            ]["Arn"]

        def setting(value):
            apigateway.update_account(
                patchOperations=[
                    {"op": "replace", "path": "/cloudwatchRoleArn", "value": value}
                ]
            )

        def factory(cfn):
            return lambda service: {
                "iam": iam,
                "apigateway": apigateway,
                "cloudformation": cfn,
            }[service]

        def exists(name):
            return any(r["RoleName"] == name for r in iam.list_roles()["Roles"])

        def current():
            return apigateway.get_account().get("cloudwatchRoleArn") or ""

        yield role, setting, factory, exists, current


def _settle(factory, cfn):
    return subject.main(
        ["settle", "--region", "us-east-1", "--stack-id", STACK_ID],
        clients=factory(cfn),
    )


@pytest.mark.unit
def test_settle_deletes_the_role_once_nothing_names_it(moto_aws, capsys):
    role, setting, factory, exists, current = moto_aws
    role(STACK_ROLE)
    prior = role(PRIOR_ROLE)
    setting(prior)
    assert _settle(factory, DeletedStack()) == 0
    assert not exists(STACK_ROLE)
    assert current() == prior and exists(PRIOR_ROLE)
    assert f"deleted the retained role {STACK_ROLE}" in capsys.readouterr().out


@pytest.mark.unit
def test_settle_keeps_the_role_the_setting_names_and_leaves_the_setting(
    moto_aws, capsys
):
    """Never clear the setting or move it off a role that exists: the role is
    kept, and the note says why and how to hand the setting over."""
    role, setting, factory, exists, current = moto_aws
    ours = role(STACK_ROLE)
    setting(ours)
    assert _settle(factory, DeletedStack()) == 0
    assert exists(STACK_ROLE) and current() == ours
    out = capsys.readouterr().out
    assert f"Kept the retained role {STACK_ROLE}" in out and "update-account" in out


@pytest.mark.unit
def test_settle_touches_no_role_the_stack_did_not_retain(moto_aws):
    role, _setting, factory, exists, _current = moto_aws
    role(STACK_ROLE)
    assert _settle(factory, DeletedStack(status="DELETE_COMPLETE")) == 0
    assert exists(STACK_ROLE)


@pytest.mark.unit
def test_settle_after_a_restore_that_deleted_the_role_has_nothing_to_do(moto_aws):
    _role, _setting, factory, _exists, _current = moto_aws
    assert _settle(factory, DeletedStack()) == 0


@pytest.mark.unit
def test_settle_that_cannot_list_the_stack_is_a_problem(moto_aws, capsys):
    role, _setting, factory, exists, _current = moto_aws
    role(STACK_ROLE)
    code = _settle(factory, DeletedStack(error=ClientError("Throttling", "slow")))
    assert code == 1 and exists(STACK_ROLE)
    assert "was not checked" in capsys.readouterr().err


TEARDOWN = (HERE / "teardown_test_stack.sh").read_text(encoding="utf-8")


@pytest.mark.unit
def test_teardown_settles_the_role_by_the_stack_id_read_before_the_delete():
    """A deleted stack answers only by id, so the id is read first."""
    id_at = TEARDOWN.index("--query 'Stacks[0].StackId'")
    delete_at = TEARDOWN.index("aws cloudformation delete-stack")
    wait_at = TEARDOWN.index("aws cloudformation wait stack-delete-complete")
    settle_at = TEARDOWN.index('apigw_account_role.py" settle')
    assert id_at < delete_at < wait_at < settle_at
    assert '--stack-id "$STACK_ID"' in TEARDOWN[settle_at : settle_at + 200]


@pytest.mark.unit
def test_stacktest_hands_its_interpreter_to_the_teardown():
    body = STACKTEST[
        STACKTEST.index("teardown() {") : STACKTEST.index("trap teardown EXIT")
    ]
    assert 'PYTHON="$PYTHON" "$HERE/teardown_test_stack.sh"' in body
