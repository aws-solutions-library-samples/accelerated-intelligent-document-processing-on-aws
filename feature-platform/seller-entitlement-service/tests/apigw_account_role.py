# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Record and restore the Region's API Gateway CloudWatch role around a stack test.

The Seller Entitlement Service template declares ``AWS::ApiGateway::Account``,
which sets the Region-wide account setting ``cloudwatchRoleArn`` to the stack's
own ``ApiGatewayCloudWatchRole``. Both are ``DeletionPolicy: Retain``, which is
right for a seller's real deployment (other APIs in the account rely on the
setting) and wrong for a throwaway test stack: after teardown the setting still
names the test stack's role, so that role cannot be deleted without turning off
API Gateway logging for every API in the Region, and the value the setting held
before the test is gone (CloudTrail keeps it for 90 days).

``stacktest.sh`` therefore calls this helper twice:

* ``record`` before the deploy writes the current setting, and whether the role
  it names exists, to a state file. The stack test refuses to deploy when this
  fails, because the deploy overwrites the only copy of the value.
* ``restore`` at teardown (including after a failed deploy or a failed probe)
  puts the recorded value back, but only when the setting now names the test
  stack's own role: a setting somebody else changed during the run is left
  alone. When the recorded role no longer exists, or is the test stack's own
  role, the setting is cleared instead, since passing a deleted role would be
  refused. Once the setting no longer names the stack's role, the retained role
  is deleted. When the setting cannot be put back, the role is kept and the
  command to restore it by hand is printed.

``teardown_test_stack.sh`` calls it once more, as ``settle`` once the stack is
deleted, which makes the decision ``idp-cli delete`` makes for a deployment's
retained logging role (``idp_sdk._core.apigw_logging_role``): the role is kept,
with a note, while the setting names it, and deleted once nothing does. It never
clears the setting or moves it off a role that exists. After a ``restore`` that
deleted the role it finds nothing to do. After a teardown run on its own, it
deletes the role when nothing uses it, and says why it is kept when it is.

The resolved role name is written back into the state file before anything is
changed, so a ``restore`` run again after a refusal, once the stack is gone,
still knows which role to put the setting back from. A recorded value naming an
earlier run's role of this stack (a run whose restore was refused) is treated
as not pre-existing, so the setting is cleared rather than pinned to it.

This follows the sweep in ``scripts/sdlc/terraform_migration_test.py``
(``hand_back_api_gateway_role``), with one deliberate difference: that sweep
clears the setting when the restore is refused, because its build deletes the
run's role anyway, while this helper leaves the setting and the role in place
and fails, so nothing in the Region loses its logging role. Exit status: 0 when nothing is left to do, 1 when
a problem was reported, 2 on a usage error.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROLE_LOGICAL_ID = "ApiGatewayCloudWatchRole"

ClientFactory = Callable[[str], Any]


def _error_code(exc: BaseException) -> Optional[str]:
    return getattr(exc, "response", {}).get("Error", {}).get("Code")


def role_name(arn: str) -> str:
    """The role name an IAM role ARN carries (the last path segment)."""
    return arn.rsplit("/", 1)[-1]


def role_exists(iam: Any, arn: str) -> Optional[bool]:
    """Whether the role ``arn`` names exists; None when that cannot be read."""
    try:
        iam.get_role(RoleName=role_name(arn))
        return True
    except Exception as e:  # noqa: BLE001 - classified below
        return False if _error_code(e) == "NoSuchEntity" else None


def current_setting(apigateway: Any) -> str:
    """The Region's ``cloudwatchRoleArn`` (``""`` when unset)."""
    return apigateway.get_account().get("cloudwatchRoleArn") or ""


def set_setting(apigateway: Any, arn: str) -> Optional[str]:
    """Set ``cloudwatchRoleArn`` (``""`` clears it); why it was refused, or None."""
    try:
        apigateway.update_account(
            patchOperations=[
                {"op": "replace", "path": "/cloudwatchRoleArn", "value": arn}
            ]
        )
    except Exception as e:  # noqa: BLE001 - the caller reports it
        return str(e) or type(e).__name__
    return None


def stack_role_name(cloudformation: Any, stack_name: str) -> Optional[str]:
    """The physical name of the stack's API Gateway CloudWatch role, or None when
    the stack or the resource is not there (a deploy that failed before it).

    Any other error (throttling, expired credentials, a missing permission)
    raises: it says nothing about whether the role exists."""
    try:
        detail = cloudformation.describe_stack_resource(
            StackName=stack_name, LogicalResourceId=ROLE_LOGICAL_ID
        )["StackResourceDetail"]
    except Exception as e:
        if _error_code(e) == "ValidationError" and "does not exist" in str(e):
            return None
        raise
    return detail.get("PhysicalResourceId") or None


def earlier_run_role(name: str, stack_name: str) -> bool:
    """Whether role ``name`` is one CloudFormation generated for this stack's
    ``ApiGatewayCloudWatchRole`` (``<stack>-<logical id>-<suffix>``)."""
    return name.startswith(f"{stack_name}-{ROLE_LOGICAL_ID}-")


def delete_role(iam: Any, name: str) -> Optional[str]:
    """Delete role ``name`` after detaching its policies; why that failed, or
    None. A role already gone is not a failure."""
    try:
        attached = iam.list_attached_role_policies(RoleName=name)
        for policy in attached.get("AttachedPolicies", []):
            iam.detach_role_policy(RoleName=name, PolicyArn=policy["PolicyArn"])
        for policy_name in iam.list_role_policies(RoleName=name).get("PolicyNames", []):
            iam.delete_role_policy(RoleName=name, PolicyName=policy_name)
        iam.delete_role(RoleName=name)
    except Exception as e:  # noqa: BLE001 - the caller reports it
        if _error_code(e) == "NoSuchEntity":
            return None
        return str(e) or type(e).__name__
    return None


def record(clients: ClientFactory, state_file: Path) -> Dict[str, Any]:
    """Write the current setting and whether its role exists to ``state_file``.

    Raises when the setting cannot be read, so the caller does not deploy."""
    arn = current_setting(clients("apigateway"))
    state = {"arn": arn, "exists": role_exists(clients("iam"), arn) if arn else None}
    state_file.write_text(json.dumps(state), encoding="utf-8")
    return state


def restore(clients: ClientFactory, state_file: Path, stack_name: str) -> List[str]:
    """Put the recorded setting back and delete the stack's retained role.

    Returns one message per problem; an empty list means nothing is left."""
    try:
        start = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return [
            f"no record of the API Gateway account setting from before the run "
            f"({e}); it was not changed"
        ]

    apigateway = clients("apigateway")
    iam = clients("iam")
    try:
        stack_role = stack_role_name(clients("cloudformation"), stack_name)
    except Exception as e:  # noqa: BLE001 - reported
        return [
            f"cannot read the role of stack {stack_name}: {e}; the API Gateway "
            f"account setting was not changed, and the record is kept"
        ]
    if stack_role:
        if start.get("stackRole") != stack_role:
            start["stackRole"] = stack_role
            state_file.write_text(json.dumps(start), encoding="utf-8")
    else:
        # A restore run again after the stack is gone falls back to the role an
        # earlier restore recorded.
        stack_role = start.get("stackRole")
    try:
        arn = current_setting(apigateway)
    except Exception as e:  # noqa: BLE001 - reported
        return [f"cannot read the API Gateway account setting: {e}"]

    if not stack_role:
        # The stack does not hold the role and no earlier restore recorded one:
        # the deploy never created it, so it cannot have set the setting to it.
        return []

    problems: List[str] = []
    if arn and role_name(arn) == stack_role:
        start_arn = start.get("arn") or ""
        if start_arn and (
            role_name(start_arn) == stack_role
            or earlier_run_role(role_name(start_arn), stack_name)
        ):
            start_arn = ""
        target = start_arn if start_arn and start.get("exists") is not False else ""
        problem = set_setting(apigateway, target)
        if problem is not None:
            problems.append(
                f"could not set the Region's API Gateway CloudWatch role back to "
                f"{target or 'unset'} ({problem}); it still names {stack_role}, "
                f"which is therefore kept. Restore it with `aws apigateway "
                f"update-account --patch-operations "
                f"op=replace,path=/cloudwatchRoleArn,value={target}` as a "
                f"principal that may pass that role, then delete {stack_role}"
            )
            return problems
        print(
            f"the Region's API Gateway CloudWatch role is back to {target or 'unset'}",
            flush=True,
        )
    elif arn != (start.get("arn") or ""):
        print(
            f"the Region's API Gateway CloudWatch role was changed to {arn or 'unset'} "
            "by something other than this stack during the run; it is left alone",
            flush=True,
        )

    problem = delete_role(iam, stack_role)
    if problem is not None:
        problems.append(f"could not delete the retained role {stack_role}: {problem}")
    else:
        print(f"deleted the retained role {stack_role}", flush=True)
    return problems


def _logging_role_module() -> Any:
    """``idp_sdk._core.apigw_logging_role``, the decision ``idp-cli delete``
    makes for a deployment's retained logging role. This checkout's copy when
    the interpreter has none installed."""
    # The SDK's own decision, imported from its internal module on purpose: this
    # stack's delete path must make the same one, not a copy of it.
    try:
        from idp_sdk._core import apigw_logging_role as module  # noqa: TID251
    except ImportError:
        sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "lib" / "idp_sdk"))
        from idp_sdk._core import apigw_logging_role as module  # noqa: TID251
    return module


def settle(clients: ClientFactory, stack_id: str, region: str) -> List[str]:
    """After the stack is deleted, settle its retained logging role the way
    ``idp-cli delete`` does (``apigw_logging_role.settle_stack``): keep it while
    the Region's setting names it, delete it once nothing does, and never clear
    the setting or move it off a role that exists.

    ``stack_id`` is the deleted stack's id, since a deleted stack answers only by
    id. Prints what the user must know; returns one message per problem."""
    try:
        module = _logging_role_module()
    except Exception as e:  # noqa: BLE001 - reported, nothing was changed
        return [
            f"the retained API Gateway CloudWatch role of {stack_id} was not "
            f"checked: the IDP SDK could not be imported ({e})"
        ]
    try:
        settlements = module.settle_stack(
            clients("cloudformation"),
            clients("apigateway"),
            clients("iam"),
            stack_id,
            region,
        )
    except Exception as e:  # noqa: BLE001 - reported, nothing was changed
        return [
            f"cannot list the resources of the deleted stack {stack_id}: {e}; its "
            "retained API Gateway CloudWatch role, if any, was not checked"
        ]
    problems: List[str] = []
    for settled in settlements:
        if settled.action == module.DELETED:
            print(f"deleted the retained role {settled.role_name}", flush=True)
        if not settled.note:
            continue
        if settled.action == module.KEPT or settled.action == module.ABSENT:
            problems.append(settled.note)
        else:
            print(settled.note, flush=True)
    return problems


def _boto_clients(region: str) -> ClientFactory:
    import boto3

    session = boto3.session.Session(region_name=region)
    return lambda service: session.client(service)


def main(
    argv: Optional[List[str]] = None, clients: Optional[ClientFactory] = None
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("record", help="record the setting before the deploy")
    rec.add_argument("--region", required=True)
    rec.add_argument("--state-file", required=True, type=Path)
    res = sub.add_parser("restore", help="restore it at teardown")
    res.add_argument("--region", required=True)
    res.add_argument("--state-file", required=True, type=Path)
    res.add_argument("--stack-name", required=True)
    stl = sub.add_parser(
        "settle", help="settle the retained role once the stack is deleted"
    )
    stl.add_argument("--region", required=True)
    stl.add_argument("--stack-id", required=True)
    args = parser.parse_args(argv)
    clients = clients or _boto_clients(args.region)

    if args.command == "record":
        try:
            state = record(clients, args.state_file)
        except Exception as e:  # noqa: BLE001 - reported, and the caller stops
            print(f"cannot read the API Gateway account setting: {e}", file=sys.stderr)
            return 1
        print(
            "recorded the Region's API Gateway CloudWatch role: "
            f"{state['arn'] or 'unset'}",
            flush=True,
        )
        return 0

    if args.command == "settle":
        problems = settle(clients, args.stack_id, args.region)
    else:
        problems = restore(clients, args.state_file, args.stack_name)
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
