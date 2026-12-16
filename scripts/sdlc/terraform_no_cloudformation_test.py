#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Deploy the Terraform module with every ``cloudformation:`` action denied, prove
it runs, prove CloudTrail saw no CloudFormation or Cloud Control call from it, and
tear it down.

WHAT IT PROVES
--------------
docs/terraform.md ("What still uses CloudFormation") says the module can be
deployed where a service control policy denies every ``cloudformation:`` action,
the Cloud Control API's included, once the label stack is off
(``idp-cli deploy --terraform --terraform-no-label``). The offline guard
``terraform/translator/tests/test_offline_templates.py::
test_nothing_but_the_switchable_label_needs_cloudformation`` checks the generated
module's text. This is its live counterpart: it deploys that module through
``idp-cli`` with credentials that cannot call CloudFormation, and checks what
actually happened.

* **deploy**: ``idp-cli deploy --terraform --terraform-no-label`` exits 0 with
  credentials from ``sts:AssumeRole`` on the deploy role carrying an inline
  session policy that allows ``*`` and explicitly denies ``cloudformation:*``
  (:func:`session_policy`). Before anything is created, the same role with no
  session policy must be allowed ``cloudformation:ListStacks``
  (:func:`control_problems`), and a probe with the role and the policy must be
  refused ``cloudformation:ListStacks`` and the Cloud Control ``ListResources``
  and allowed ``sts:GetCallerIdentity`` and ``s3:ListAllMyBuckets``
  (:func:`deny_probe_problems`). A role that may not call CloudFormation at all,
  a deny that does not bite, and one that denies everything each prove nothing.
* **replan**: ``terraform plan -detailed-exitcode`` in the deployment directory,
  under the same kind of credentials, exits 0, judged by the nightly Terraform
  run's own ``judge_terraform_replan``.
* **no-label**: no CloudFormation stack named after the deployment exists (read
  with the caller's own credentials), the root configuration says
  ``enable_cfn_stack_label = false``, and the state holds no
  ``aws_cloudformation_*`` or ``awscc_*`` resource.
* **process**: ``samples/lending_package.pdf`` uploaded to the deployment's input
  bucket starts a document-processing state machine execution that SUCCEEDS. The
  bucket and state machine are read from ``terraform show -json``: without the
  label, ``idp-cli`` cannot address the deployment by ``--stack-name``.
* **cloudtrail**: once CloudTrail has delivered a refused ``ListStacks`` and a
  refused ``ListResources`` from both the deploy-time probe and a closing marker
  probe made after everything above (:data:`WITNESSES`,
  :func:`missing_witnesses`), so that each source is shown to be delivered, no
  event from
  ``cloudformation.amazonaws.com`` or ``cloudcontrolapi.amazonaws.com`` since the
  run started was made by a denied deploy session or by a role whose name starts
  with ``<stack>-`` (:func:`classify_events`). There is no exception: with the
  label off, ``idp-cli deploy --terraform`` itself reads no label, so a refused
  call fails the run as an allowed one does. Refused calls from a deploy session
  are also counted separately: each is something that tried to use
  CloudFormation.
* **destroy, sweep, leftover-check**: as ``terraform_upgrade_test.py``, whose
  phases these are.

THE ONE-HOUR LIMIT
------------------
Assuming a role from a role session is role chaining, and AWS caps a chained
session at one hour whatever the role's maximum. Every phase that needs the denied
identity assumes the role again at its start (deploy, replan, and the CloudTrail
marker), so each gets a fresh hour. The deploy itself cannot be refreshed in the
middle: the credentials ``idp-cli`` and Terraform's providers run with are fixed
for the whole ``idp-cli deploy``. The first apply takes about half an hour. If an
apply runs past the hour, every AWS call after that point fails with
``ExpiredToken``, Terraform stops with a partial state, ``idp-cli`` exits non-zero,
and the deploy phase fails saying so; the teardown then runs with the caller's own
credentials (or ``--terraform-assume-role-arn``) and destroys whatever the partial
state holds. Credentials never fall back to anything else: the denied environment
carries no profile, no config file and no instance metadata.

WHAT IT DOES NOT COVER
----------------------
* A real service control policy. The deny here is a session policy on the
  deploying identity, so the deployment's own roles keep whatever CloudFormation
  access the account gives them; the CloudTrail check on roles named after the
  deployment stands in for that, and finds a call only if one was made.
* The headless and GovCloud variants, the feature platform (off by default; its
  extensions are CloudFormation stacks), and an upgrade from a module that used
  ``awscc`` (docs/terraform.md names it as the one exception).
* Anything ``idp-cli`` does by ``--stack-name``, which a deployment without the
  label cannot have.

SAFETY
------
The same as ``terraform_upgrade_test.py``: one deployment, one name, nothing
deleted unless it is in this run's state or starts with ``<stack>-``, preflight
refuses a name something already holds, no teardown unless this invocation's
preflight passed and the run created something. This driver creates no IAM role:
the deploy role is ``--deploy-role-arn`` (CI passes its per-run TFDeployRole) or,
by default, the role the caller's own session belongs to. Credentials are passed
to subprocesses in their environment only and never written to a file or a log.

USAGE
-----
    make stacktest-terraform-no-cloudformation \\
        MODULE_URL=https://.../idp-terraform-<version>.zip [STACK_NAME=nocfn1]

    python3 scripts/sdlc/terraform_no_cloudformation_test.py \\
        --module-url <zip url> [--stack-name nocfn1] [--deploy-role-arn <arn>] \\
        [--work-dir ~/scratch/nocfn1] [--stop-after process] [--resume] [--keep]

Budget about an hour and three quarters: the apply about half an hour, the
document a few minutes, the CloudTrail wait up to half an hour, the destroy about
twenty minutes.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))

import terraform_migration_test as tmt  # noqa: E402
import terraform_upgrade_test as tut  # noqa: E402

PhaseFailed = tmt.PhaseFailed

PHASES = (
    "preflight",
    "deploy",
    "replan",
    "no-label",
    "process",
    "cloudtrail",
    "destroy",
    "sweep",
    "leftover-check",
)

#: Phases after which the deployment's own resources are gone.
TEARDOWN_PHASES = ("destroy", "sweep", "leftover-check")

#: The document processed, as the integration test's general-purpose packet.
DOCUMENT = "samples/lending_package.pdf"
UPLOAD_PREFIX = "no-cloudformation-check/"

#: Every session this run assumes is named ``<prefix><stack>-<purpose>``, which is
#: how CloudTrail's ``userIdentity.arn`` tells them apart. 8 + 25 + 1 + 6
#: characters, inside STS's 64.
SESSION_PREFIX = "denycfn-"
#: Sessions that only probe the deny. Their refused calls are the point.
PROBE_PURPOSES = ("probe", "marker")
#: The session assumed with no session policy, to show the role itself may call
#: CloudFormation: without that, a refused probe proves nothing about the deny.
CONTROL_PURPOSE = "control"
#: Sessions that deploy and re-plan. Any CloudFormation call from them is a finding.
DEPLOY_PURPOSES = ("deploy", "replan")

#: Role chaining caps a session at one hour, and asking for more fails.
SESSION_SECONDS = 3600

#: The two calls the deny must refuse and the two that must still succeed.
PROBE_MUST_BE_REFUSED = ("cloudformation:ListStacks", "cloudcontrol:ListResources")
PROBE_MUST_SUCCEED = ("sts:GetCallerIdentity", "s3:ListAllMyBuckets")
#: The call the control session must be able to make.
CONTROL_CALL = "cloudformation:ListStacks"
#: CloudFormation answers ``AccessDenied``; Cloud Control ``AccessDeniedException``.
ACCESS_DENIED_CODES = frozenset(("AccessDenied", "AccessDeniedException"))

#: The CloudTrail event sources this test reads: CloudFormation, and Cloud
#: Control, whose IAM actions are in the ``cloudformation:`` namespace.
EVENT_SOURCES = ("cloudformation.amazonaws.com", "cloudcontrolapi.amazonaws.com")
#: How far before the run's recorded start the CloudTrail window opens, for clock
#: skew between this host and CloudTrail.
WINDOW_SLACK_SECONDS = 300

#: The refused events CloudTrail must hold before the window is judged: each
#: probe call, from both the deploy-time probe and the closing marker. Requiring
#: one per source is what stops the check passing for a source whose events
#: event history does not return: a window with no Cloud Control event at all
#: would otherwise read as no Cloud Control call.
WITNESSES = tuple(
    (purpose, source, name)
    for purpose in PROBE_PURPOSES
    for source, name in (
        ("cloudformation.amazonaws.com", "ListStacks"),
        ("cloudcontrolapi.amazonaws.com", "ListResources"),
    )
)

#: How long to wait for CloudTrail to deliver the witnesses. Event history lags by
#: up to about fifteen minutes.
CLOUDTRAIL_TIMEOUT_SECONDS = 30 * 60
CLOUDTRAIL_POLL_SECONDS = 60

#: What Terraform and AWS print when the session ran out during a command.
_EXPIRED_RE = re.compile(
    r"ExpiredToken|security token included in the request is expired|"
    r"RequestExpired",
    re.IGNORECASE,
)
_LABEL_OFF_RE = re.compile(r"^\s+enable_cfn_stack_label\s+= false$", re.MULTILINE)
_ASSUMED_ROLE_RE = re.compile(
    r"^arn:(?P<partition>[^:]+):sts::(?P<account>\d{12}):assumed-role/"
    r"(?P<role>[^/]+)/(?P<session>.+)$"
)

#: The caller's AWS settings the denied environment keeps: the region and the
#: settings that say how to reach AWS rather than who is calling. Every other
#: ``AWS_*`` variable is removed, so a profile, a config file, container or
#: web-identity credentials cannot stand in for the denied ones.
AWS_SETTINGS_KEPT = (
    "AWS_REGION",
    "AWS_DEFAULT_REGION",
    "AWS_CA_BUNDLE",
    "AWS_ENDPOINT_URL",
    "AWS_USE_FIPS_ENDPOINT",
    "AWS_USE_DUALSTACK_ENDPOINT",
    "AWS_STS_REGIONAL_ENDPOINTS",
    "AWS_RETRY_MODE",
    "AWS_MAX_ATTEMPTS",
)
#: Service-specific endpoints, ``AWS_ENDPOINT_URL_<SERVICE>``.
AWS_SETTING_PREFIXES_KEPT = ("AWS_ENDPOINT_URL_",)


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def session_policy() -> Dict[str, Any]:
    """The inline session policy every denied session is assumed with.

    A session policy can only narrow what the role allows, so the Allow of ``*``
    hands the session exactly the role's own permissions, and the explicit Deny
    takes every ``cloudformation:`` action away, the Cloud Control API's
    (``cloudformation:CreateResource``, ``ListResources``, ...) included. An
    explicit deny wins over any allow, so nothing the role holds brings it back."""
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "KeepWhatTheRoleAllows",
                "Effect": "Allow",
                "Action": "*",
                "Resource": "*",
            },
            {
                "Sid": "DenyEveryCloudFormationAction",
                "Effect": "Deny",
                "Action": "cloudformation:*",
                "Resource": "*",
            },
        ],
    }


def session_name(stack_name: str, purpose: str) -> str:
    """The role session name for one purpose of this run."""
    if purpose not in PROBE_PURPOSES + DEPLOY_PURPOSES + (CONTROL_PURPOSE,):
        raise ValueError(f"unknown session purpose {purpose!r}")
    return f"{SESSION_PREFIX}{stack_name}-{purpose}"


def session_purpose(session: Optional[str], stack_name: str) -> Optional[str]:
    """The purpose of a session this run assumed, read back from its name; None
    for a session that is not this run's. A name with this run's prefix and an
    unknown purpose is reported as ``deploy``, the stricter reading."""
    prefix = f"{SESSION_PREFIX}{stack_name}-"
    if not session or not session.startswith(prefix):
        return None
    purpose = session[len(prefix) :]
    if purpose in PROBE_PURPOSES or purpose == CONTROL_PURPOSE:
        return purpose
    return "deploy"


def assumed_role_parts(arn: str) -> Optional[Dict[str, str]]:
    """``{"partition", "account", "role", "session"}`` from an assumed-role
    session ARN, or None for any other kind of ARN."""
    match = _ASSUMED_ROLE_RE.match(arn or "")
    return match.groupdict() if match else None


def kept_aws_setting(name: str) -> bool:
    """Whether the denied environment keeps the caller's ``name``: anything not
    an AWS setting, and the AWS settings in :data:`AWS_SETTINGS_KEPT` and
    :data:`AWS_SETTING_PREFIXES_KEPT`."""
    return (
        not name.startswith("AWS_")
        or name in AWS_SETTINGS_KEPT
        or name.startswith(AWS_SETTING_PREFIXES_KEPT)
    )


def denied_environment(
    base: Dict[str, str], credentials: Dict[str, Any]
) -> Dict[str, str]:
    """``base`` with every AWS credential, profile, config-file, container and
    web-identity setting replaced by the denied session's credentials; the region
    and the settings for reaching AWS (:func:`kept_aws_setting`) are kept. No
    config or credentials file and no instance metadata are reachable, so an
    expired or missing credential fails instead of falling back to the caller's
    own identity."""
    env = {k: v for k, v in base.items() if kept_aws_setting(k)}
    env.update(
        AWS_ACCESS_KEY_ID=credentials["AccessKeyId"],
        AWS_SECRET_ACCESS_KEY=credentials["SecretAccessKey"],
        AWS_SESSION_TOKEN=credentials["SessionToken"],
        AWS_CONFIG_FILE=os.devnull,
        AWS_SHARED_CREDENTIALS_FILE=os.devnull,
        AWS_EC2_METADATA_DISABLED="true",
    )
    return env


def deny_probe_problems(results: Dict[str, Dict[str, Any]]) -> List[str]:
    """Why the probe did not show a deny that bites, or ``[]``.

    ``results`` maps each of :data:`PROBE_MUST_BE_REFUSED` and
    :data:`PROBE_MUST_SUCCEED` to
    ``{"ok": bool, "code": <error code or None>}``. Each denied call must have
    been refused with an access-denied code: a call that succeeded means the deny
    does not apply, and one that failed any other way (a throttle, an invalid
    token) proves nothing about it. Each allowed call must have succeeded: a
    session refused everything would refuse CloudFormation too, and the deploy
    would fail for a reason that has nothing to do with CloudFormation."""
    problems = []
    for name in PROBE_MUST_BE_REFUSED:
        r = results.get(name)
        if r is None:
            problems.append(f"{name} was not probed")
        elif r.get("ok"):
            problems.append(f"{name} succeeded, so the deny does not apply")
        elif r.get("code") not in ACCESS_DENIED_CODES:
            problems.append(
                f"{name} failed with {r.get('code')!r}, not an access-denied code, "
                "so it says nothing about the deny"
            )
    for name in PROBE_MUST_SUCCEED:
        r = results.get(name)
        if r is None:
            problems.append(f"{name} was not probed")
        elif not r.get("ok"):
            problems.append(
                f"{name} failed with {r.get('code')!r}: the session cannot do what "
                "the deploy needs, so a failed deploy would not be about CloudFormation"
            )
    return problems


def control_problems(result: Optional[Dict[str, Any]]) -> List[str]:
    """Why the control call (:data:`CONTROL_CALL` with the deploy role and no
    session policy) does not show the role may call CloudFormation, or ``[]``.
    If the role itself is refused, the probe's refusals would be the role's
    doing rather than the session policy's, and would prove nothing."""
    if result is None:
        return [f"the control call {CONTROL_CALL} was not made"]
    if result.get("ok"):
        return []
    return [
        f"the deploy role itself is refused {CONTROL_CALL} "
        f"({result.get('code')!r}) with no session policy, so it lacks "
        "CloudFormation permission and a refused probe would prove nothing about "
        "the session policy's deny; use a deploy role that may call CloudFormation"
    ]


def event_record(event: Dict[str, Any]) -> Dict[str, Any]:
    """The fields of one ``lookup_events`` event this test reads."""
    try:
        detail = json.loads(event.get("CloudTrailEvent") or "{}")
    except ValueError:
        detail = {}
    identity = detail.get("userIdentity") or {}
    arn = identity.get("arn") or ""
    parts = assumed_role_parts(arn) or {}
    issuer = (identity.get("sessionContext") or {}).get("sessionIssuer") or {}
    when = event.get("EventTime")
    return {
        "id": detail.get("eventID") or event.get("EventId"),
        "time": when.isoformat()
        if hasattr(when, "isoformat")
        else detail.get("eventTime"),
        "source": detail.get("eventSource") or event.get("EventSource"),
        "name": detail.get("eventName") or event.get("EventName"),
        "role": parts.get("role") or issuer.get("userName"),
        "session": parts.get("session"),
        "arn": arn,
        "errorCode": detail.get("errorCode"),
        "stackName": (detail.get("requestParameters") or {}).get("stackName"),
        "userAgent": detail.get("userAgent") or "",
    }


def is_denied(record: Dict[str, Any]) -> bool:
    return record.get("errorCode") in ACCESS_DENIED_CODES


def classify_events(
    records: Sequence[Dict[str, Any]], stack_name: str
) -> Dict[str, Any]:
    """Sort CloudTrail events into what each means for this run.

    * ``probeDenied`` / ``probeNotDenied``: events of this run's probe sessions.
      A probe call that was not refused means the deny did not hold.
    * ``control``: events of the control session, which carries no session
      policy and calls CloudFormation on purpose.
    * ``offending``: every event of a deploy session, refused or not, and every
      event of a role named ``<stack>-...`` that is not a probe session.
    * ``deniedDeploy``: how many of ``offending`` were refused calls of a deploy
      session: something that tried to use CloudFormation and was turned away.
    * ``unrelated``: how many events belong to neither (other principals in the
      account), counted so a run that read nothing is distinguishable."""
    out: Dict[str, Any] = {
        "probeDenied": [],
        "probeNotDenied": [],
        "control": [],
        "offending": [],
        "deniedDeploy": 0,
        "unrelated": 0,
    }
    for r in sorted(records, key=lambda r: r.get("time") or ""):
        purpose = session_purpose(r.get("session"), stack_name)
        if purpose in PROBE_PURPOSES:
            out["probeDenied" if is_denied(r) else "probeNotDenied"].append(r)
        elif purpose == CONTROL_PURPOSE:
            out["control"].append(r)
        elif purpose is not None:
            out["offending"].append(r)
            if is_denied(r):
                out["deniedDeploy"] += 1
        elif (r.get("role") or "").startswith(f"{stack_name}-"):
            out["offending"].append(r)
        else:
            out["unrelated"] += 1
    return out


def cloudtrail_problems(classified: Dict[str, Any]) -> List[str]:
    """Why the CloudTrail check fails, or ``[]``."""
    problems = []
    if classified["offending"]:
        problems.append(
            f"{len(classified['offending'])} CloudFormation or Cloud Control "
            "event(s) by the deploy session or the deployment's roles: "
            + "; ".join(describe_event(r) for r in classified["offending"][:15])
        )
    if classified["deniedDeploy"]:
        problems.append(
            f"{classified['deniedDeploy']} of them were refused calls of the "
            "deploy session: something tried to use CloudFormation"
        )
    if classified["probeNotDenied"]:
        problems.append(
            "a probe call that the deny should have refused was not refused: "
            + "; ".join(describe_event(r) for r in classified["probeNotDenied"][:5])
        )
    return problems


def describe_event(record: Dict[str, Any]) -> str:
    source = (record.get("source") or "?").split(".")[0]
    return (
        f"{source}:{record.get('name')} by {record.get('role') or record.get('arn')}"
        + (f"/{record['session']}" if record.get("session") else "")
        + f" ({record.get('errorCode') or 'allowed'})"
    )


def missing_witnesses(
    records: Sequence[Dict[str, Any]], stack_name: str
) -> List[Tuple[str, str, str]]:
    """The :data:`WITNESSES` ``records`` does not hold as refused events of this
    run's sessions; ``[]`` once CloudTrail has delivered all of them."""
    seen = {
        (session_purpose(r.get("session"), stack_name), r.get("source"), r.get("name"))
        for r in records
        if is_denied(r)
    }
    return [w for w in WITNESSES if w not in seen]


def describe_witness(witness: Tuple[str, str, str]) -> str:
    purpose, source, name = witness
    return f"{source.split('.')[0]}:{name} refused for the {purpose} session"


def _module_resources(module: Dict[str, Any]) -> Iterator[Dict[str, Any]]:
    yield from module.get("resources") or []
    for child in module.get("child_modules") or []:
        yield from _module_resources(child)


def show_resources(show: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Every managed resource in a ``terraform show -json`` of the state."""
    root = ((show or {}).get("values") or {}).get("root_module") or {}
    return [r for r in _module_resources(root) if r.get("mode", "managed") == "managed"]


def deployment_handles(show: Dict[str, Any]) -> Dict[str, str]:
    """The input bucket and the document-processing state machine, from a
    ``terraform show -json`` of the deployment. Raises PhaseFailed unless each is
    there exactly once."""
    buckets, machines = [], []
    for r in show_resources(show):
        values = r.get("values") or {}
        if (
            r.get("type") == "aws_s3_bucket"
            and r.get("address") == f"{tut.MODULE_PREFIX}aws_s3_bucket.input_bucket"
        ):
            buckets.append(values.get("bucket"))
        if (
            r.get("type") == "aws_sfn_state_machine"
            and r.get("name") == "document_processing_state_machine"
        ):
            machines.append(values.get("arn"))
    if len(buckets) != 1 or not buckets[0]:
        raise PhaseFailed(f"expected one input bucket in the state, found {buckets}")
    if len(machines) != 1 or not machines[0]:
        raise PhaseFailed(
            f"expected one document-processing state machine in the state, found {machines}"
        )
    return {"inputBucket": buckets[0], "stateMachine": machines[0]}


def cloudformation_resources(show: Dict[str, Any]) -> List[str]:
    """Addresses of state resources that are made through CloudFormation's API:
    the label stack's ``aws_cloudformation_stack`` and any ``awscc_*`` resource."""
    return sorted(
        r.get("address", "?")
        for r in show_resources(show)
        if str(r.get("type", "")).startswith(("aws_cloudformation_", "awscc_"))
    )


def default_stack_name(now: Optional[datetime] = None) -> str:
    """``nocfn-MMDD-HHMM``: 15 characters, well inside the module's 25."""
    return f"nocfn-{(now or datetime.now(timezone.utc)):%m%d-%H%M}"


def summarise(result: Dict[str, Any]) -> str:
    """The run's verdict, findings first."""
    lines = [f"Terraform no-CloudFormation test: {result['status']}"]
    lines.append(
        f"  deployment {result['stackName']} in {result['region']}, module "
        f"{result.get('moduleVersion') or '?'}"
    )
    lines.append(f"  moduleUrl: {result.get('moduleUrl')}")
    lines.append(f"  deploy role: {result.get('deployRoleArn') or '?'}")
    if result.get("findings"):
        lines.append("\nFindings:")
        lines += [f"  ✗ {f}" for f in result["findings"]]
    if result.get("previousFindings"):
        lines.append(
            f"\n(an earlier attempt in this work directory reported "
            f"{len(result['previousFindings'])} finding(s))"
        )
    ct = result.get("cloudtrail")
    if ct:
        lines.append(
            f"\nCloudTrail: {ct.get('offending', 0)} offending, "
            f"{ct.get('deniedDeploy', 0)} refused call(s) of the deploy session, "
            f"{ct.get('probeDenied', 0)} refused probe call(s), "
            f"{ct.get('unrelated', 0)} unrelated event(s) read"
        )
    if result.get("replan"):
        lines.append(f"Re-plan after the deploy: {result['replan']}")
    if result.get("document"):
        d = result["document"]
        lines.append(f"Document: {d.get('key')} -> {d.get('status')}")
    if result.get("leftovers"):
        lines.append("\nLeftovers after teardown: " + ", ".join(result["leftovers"]))
    elif result.get("leftovers") == []:
        lines.append("\nLeftovers after teardown: 0")
    lines.append("\nPhases:")
    for p in result.get("phases", []):
        took = f"{p.get('seconds', 0) / 60:6.1f} min"
        lines.append(
            f"  {p['status']:<8} {took}  {p['phase']}"
            + (f"  - {p['detail']}" if p.get("detail") else "")
        )
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------


@dataclass
class Settings:
    stack_name: str
    admin_email: str
    region: str
    work_dir: Path
    terraform_bin: str
    module_url: str
    #: The role the denied sessions are assumed from; None means the role of the
    #: caller's own session, resolved in preflight.
    deploy_role_arn: Optional[str] = None
    #: The role the destroy's providers assume (``idp-cli delete
    #: --terraform-assume-role-arn``); never used by the denied phases.
    assume_role_arn: Optional[str] = None
    parameters: Optional[str] = None
    keep: bool = False
    resume: bool = False
    stop_after: Optional[str] = None
    teardown_only: bool = False
    expected_account: Optional[str] = None
    min_role_headroom: int = 200
    document_timeout: int = 2400
    cloudtrail_timeout: int = CLOUDTRAIL_TIMEOUT_SECONDS
    deadline_seconds: Optional[int] = None
    # The inherited plumbing reads these; see terraform_upgrade_test.Settings.
    state_mirror: Optional[str] = field(default=None, init=False)
    variant: str = field(default=tmt.BASE_VARIANT, init=False)
    upstream_iam_path: Optional[str] = field(default=None, init=False)

    @property
    def old_name(self) -> str:
        return self.stack_name

    @property
    def new_name(self) -> str:
        return self.stack_name


class Run(tut.Run):
    """One run. Inherits the upgrade driver's deployment directory, state reads,
    identity checks, destroy, sweep and leftover check, and through it the
    migration driver's plumbing; adds the denied identity and its phases."""

    def __init__(self, settings: Settings):
        super().__init__(settings)  # type: ignore[arg-type]
        #: The denied session's credentials while a denied command runs.
        self._denied: Optional[Dict[str, Any]] = None

    # -- the denied identity ---------------------------------------------------

    def env(self) -> Dict[str, str]:
        env = super().env()
        return denied_environment(env, self._denied) if self._denied else env

    def assume_denied(self, purpose: str) -> Dict[str, Any]:
        """A fresh session of the deploy role with :func:`session_policy`."""
        return self.assume(purpose, denied=True)

    def assume(self, purpose: str, denied: bool) -> Dict[str, Any]:
        """A fresh session of the deploy role, with :func:`session_policy` when
        ``denied`` and with none for the control call."""
        role = self.ctx.get("deployRoleArn")
        if not role:
            raise PhaseFailed("no deploy role was resolved (preflight did not run)")
        name = session_name(self.s.stack_name, purpose)
        kwargs: Dict[str, Any] = {
            "RoleArn": role,
            "RoleSessionName": name,
            "DurationSeconds": SESSION_SECONDS,
        }
        if denied:
            kwargs["Policy"] = json.dumps(session_policy(), separators=(",", ":"))
        try:
            creds = self.boto("sts").assume_role(**kwargs)["Credentials"]
        except Exception as e:  # noqa: BLE001 - reported as the phase's failure
            raise PhaseFailed(f"could not assume {role} as {name}: {e}") from e
        expires = creds.get("Expiration")
        self.ctx.setdefault("sessions", []).append(
            {
                "purpose": purpose,
                "name": name,
                "sessionPolicy": denied,
                "assumedAt": datetime.now(timezone.utc).isoformat(),
                "expires": expires.isoformat()
                if hasattr(expires, "isoformat")
                else str(expires),
            }
        )
        self.save()
        return creds

    @contextmanager
    def denied_identity(self, purpose: str) -> Iterator[Dict[str, Any]]:
        """Every subprocess started inside runs as a fresh denied session."""
        creds = self.assume_denied(purpose)
        self._denied = creds
        try:
            yield creds
        finally:
            self._denied = None

    def denied_client(self, creds: Dict[str, Any], service: str):
        import boto3
        from botocore.config import Config

        return boto3.client(
            service,
            region_name=self.s.region,
            aws_access_key_id=creds["AccessKeyId"],
            aws_secret_access_key=creds["SecretAccessKey"],
            aws_session_token=creds["SessionToken"],
            config=Config(retries={"max_attempts": 3, "mode": "standard"}),
        )

    def deny_probe(self, purpose: str) -> Dict[str, Dict[str, Any]]:
        """Run the four probe calls in a fresh denied session; their results."""
        creds = self.assume_denied(purpose)
        calls = {
            "cloudformation:ListStacks": lambda: self.denied_client(
                creds, "cloudformation"
            ).list_stacks(),
            "cloudcontrol:ListResources": lambda: self.denied_client(
                creds, "cloudcontrol"
            ).list_resources(TypeName="AWS::S3::Bucket", MaxResults=1),
            "sts:GetCallerIdentity": lambda: self.denied_client(
                creds, "sts"
            ).get_caller_identity(),
            "s3:ListAllMyBuckets": lambda: self.denied_client(
                creds, "s3"
            ).list_buckets(),
        }
        results: Dict[str, Dict[str, Any]] = {}
        for name, call in calls.items():
            try:
                answer = call()
                results[name] = {"ok": True, "code": None}
                if name == "sts:GetCallerIdentity":
                    results[name]["arn"] = answer.get("Arn")
            except Exception as e:  # noqa: BLE001 - the code is the result
                code = (getattr(e, "response", None) or {}).get("Error", {}).get("Code")
                results[name] = {"ok": False, "code": code or type(e).__name__}
        self.ctx.setdefault("probes", []).append(
            {
                "purpose": purpose,
                "at": datetime.now(timezone.utc).isoformat(),
                **results,
            }
        )
        self.save()
        return results

    def control_call(self) -> Dict[str, Any]:
        """:data:`CONTROL_CALL` as the deploy role with no session policy."""
        creds = self.assume(CONTROL_PURPOSE, denied=False)
        try:
            self.denied_client(creds, "cloudformation").list_stacks()
            result: Dict[str, Any] = {"ok": True, "code": None}
        except Exception as e:  # noqa: BLE001 - the code is the result
            code = (getattr(e, "response", None) or {}).get("Error", {}).get("Code")
            result = {"ok": False, "code": code or type(e).__name__}
        self.ctx["control"] = {"at": datetime.now(timezone.utc).isoformat(), **result}
        self.save()
        return result

    def check_deny(self, purpose: str) -> str:
        if purpose == "probe":
            # First the role on its own: a refusal below is evidence about the
            # session policy only if the role, without it, is allowed.
            problems = control_problems(self.control_call())
            if problems:
                raise PhaseFailed(
                    "the deny probe cannot prove anything: " + problems[0]
                )
        results = self.deny_probe(purpose)
        problems = deny_probe_problems(results)
        arn = (results.get("sts:GetCallerIdentity") or {}).get("arn") or ""
        parts = assumed_role_parts(arn)
        expected = session_name(self.s.stack_name, purpose)
        if results.get("sts:GetCallerIdentity", {}).get("ok") and (
            not parts or parts["session"] != expected
        ):
            problems.append(f"the probe ran as {arn!r}, not a session named {expected}")
        if problems:
            raise PhaseFailed("the deny probe failed: " + "; ".join(problems))
        return (
            ("ListStacks allowed to the role alone; " if purpose == "probe" else "")
            + "ListStacks and ListResources refused, GetCallerIdentity and "
            "ListAllMyBuckets allowed"
        )

    # -- plumbing of its own ---------------------------------------------------

    def resolve_deploy_role(self) -> str:
        """``--deploy-role-arn``, or the role the caller's own session is of. Its
        ARN is read from IAM, because the session ARN leaves out the role's path."""
        if self.s.deploy_role_arn:
            return self.s.deploy_role_arn
        arn = self.boto("sts").get_caller_identity()["Arn"]
        parts = assumed_role_parts(arn)
        if not parts:
            raise PhaseFailed(
                f"the caller is {arn}, not a role session, so there is no role to "
                "assume by default; pass --deploy-role-arn"
            )
        return self.boto("iam").get_role(RoleName=parts["role"])["Role"]["Arn"]

    def show(self) -> Dict[str, Any]:
        """``terraform show -json`` of the deployment's state. Reads local state
        only, so it runs with the caller's environment."""
        try:
            return json.loads(self.terraform_capture(self.dir, "show", "-json") or "{}")
        except ValueError as e:
            raise PhaseFailed(f"terraform show -json is not JSON: {e}") from e

    def lookup(
        self, source: str, start: datetime, end: Optional[datetime] = None
    ) -> List[Dict[str, Any]]:
        kwargs: Dict[str, Any] = {
            "LookupAttributes": [
                {"AttributeKey": "EventSource", "AttributeValue": source}
            ],
            "StartTime": start,
        }
        if end is not None:
            kwargs["EndTime"] = end
        pages = (
            self.boto("cloudtrail").get_paginator("lookup_events").paginate(**kwargs)
        )
        return [event_record(e) for page in pages for e in page.get("Events", [])]

    # -- phases ----------------------------------------------------------------

    def phase_preflight(self) -> str:
        self.preflight_passed = False
        problems = self.identity_problems()
        version, variant = tut.module_coordinates(self.s.module_url)
        if version is None:
            problems.append(
                f"--module-url {self.s.module_url!r} does not end in "
                "idp-terraform[-<variant>]-<version>.zip"
            )
        if variant is not None:
            problems.append(
                f"the {variant} variant is not covered by this test; it deploys the "
                "standard module"
            )
        if problems:
            raise PhaseFailed("; ".join(problems))
        self.ctx["account"] = self._account
        self.ctx.update(moduleVersion=version, variant=variant)
        role = self.resolve_deploy_role()
        stored = self.ctx.get("deployRoleArn")
        if stored and stored != role:
            raise PhaseFailed(
                f"the deploy role is {role} here but {stored} in this work directory's run"
            )
        self.ctx["deployRoleArn"] = role
        # Before an hour is spent deploying: the CloudTrail phase needs this.
        try:
            self.boto("cloudtrail").lookup_events(MaxResults=1)
        except Exception as e:  # noqa: BLE001 - reported as the refusal
            raise PhaseFailed(
                f"cloudtrail:LookupEvents is not available to the caller ({e}); the "
                "cloudtrail phase needs it"
            ) from e
        summary = self.boto("iam").get_account_summary()["SummaryMap"]
        headroom = summary["RolesQuota"] - summary["Roles"]
        if headroom < self.s.min_role_headroom:
            raise PhaseFailed(
                f"only {headroom} IAM roles below the account quota; the deployment "
                f"needs about {self.s.min_role_headroom}"
            )
        tf = self.terraform_capture(self.work, "version", "-json")
        self.ctx["terraformVersion"] = json.loads(tf)["terraform_version"]
        if not self.ctx.get("deployStarted"):
            clashes = tmt.Sweeper(self, {}).inventory()
            if clashes:
                raise PhaseFailed(
                    "resources already carrying this run's name exist or could not be "
                    "listed, so the sweep could reach something this run did not create: "
                    + ", ".join(clashes[:10])
                )
        # The CloudTrail window opens here, before any denied session exists.
        self.ctx.setdefault("startedAt", datetime.now(timezone.utc).isoformat())
        self.preflight_passed = True
        return (
            f"account ok, deploy role {role}, {headroom} roles of headroom, "
            f"terraform {self.ctx['terraformVersion']}, module {version}"
        )

    def phase_deploy(self) -> str:
        # Nothing exists yet, so a deny that does not bite stops the run here.
        probe = self.check_deny("probe")
        self.dir.mkdir(parents=True, exist_ok=True)
        self.ctx["deployStarted"] = True
        self.ctx["created"] = True
        self.save()
        args = [
            "deploy",
            "--terraform",
            "--terraform-no-label",
            "--stack-name",
            self.s.stack_name,
            "--region",
            self.s.region,
            "--terraform-module-url",
            self.s.module_url,
            "--terraform-dir",
            str(self.dir),
            "--terraform-bin",
            self.s.terraform_bin,
            "--admin-email",
            self.s.admin_email,
        ]
        if self.s.parameters:
            args += ["--parameters", self.s.parameters]
        started = time.monotonic()
        with self.denied_identity("deploy"):
            code, _ = self.idp_cli(*args, log="deploy.log", check=False)
        seconds = round(time.monotonic() - started)
        self.ctx["deploySeconds"] = seconds
        self.save()
        log = self.work / "logs" / "deploy.log"
        text = log.read_text(errors="replace") if log.is_file() else ""
        if code != 0:
            expired = (
                " The session expired during it: the apply ran past the one-hour "
                "limit of a role-chained session."
                if _EXPIRED_RE.search(text)
                else ""
            )
            raise PhaseFailed(
                f"idp-cli deploy --terraform --terraform-no-label exited {code} after "
                f"{seconds // 60} min.{expired} See logs/deploy.log; last lines:\n"
                f"{tmt.log_tail(log)}"
            )
        self.record_names()
        installed = tut.read_manifest(self.dir).get("version")
        if installed and installed != self.ctx["moduleVersion"]:
            raise PhaseFailed(
                f"the installed module reports version {installed}, not "
                f"{self.ctx['moduleVersion']} as its URL says"
            )
        plan = tut.plan_summary(text)
        self.ctx["firstPlan"] = plan
        created = f"{plan['add']} resources" if plan else "the deployment"
        return f"deny probe passed ({probe}); {created} created in {seconds // 60} min"

    def phase_replan(self) -> str:
        """The plan straight after the deploy, under a fresh denied session, must
        be empty: a refresh that needs CloudFormation fails here even if the apply
        did not. Judged by codebuild_deployment.judge_terraform_replan, as the
        nightly Terraform run's re-plan is."""
        import codebuild_deployment as cbd

        torn_down = [p for p in TEARDOWN_PHASES if p in self.ctx.get("completed", [])]
        if torn_down:
            self.ctx["replan"] = "not run"
            return (
                f"not run: {', '.join(torn_down)} already completed in this work "
                "directory, so there is no deployment to re-plan"
            )
        plan_file = "no-cloudformation-replan.tfplan"
        plan_json = None
        with self.denied_identity("replan"):
            proc = self.terraform(
                self.dir,
                "plan",
                "-input=false",
                "-lock=false",
                "-no-color",
                "-detailed-exitcode",
                f"-out={plan_file}",
                log="replan.log",
                timeout=cbd.TERRAFORM_REPLAN_TIMEOUT_SECONDS,
                check=False,
            )
        try:
            if proc.returncode == 2:
                try:
                    plan_json = self.terraform_capture(
                        self.dir, "show", "-json", plan_file
                    )
                except PhaseFailed:
                    plan_json = None
        finally:
            (self.dir / plan_file).unlink(missing_ok=True)
        log = self.work / "logs" / "replan.log"
        tail = log.read_text(errors="replace")[-2000:] if log.is_file() else ""
        verdict = cbd.judge_terraform_replan(proc.returncode, plan_json, tail)
        self.ctx["replan"] = verdict["status"]
        self.save()
        if verdict["status"] != "converged":
            raise PhaseFailed(
                f"the re-plan under the denied session did not converge: "
                f"{verdict['detail']}"
            )
        return verdict["detail"]

    def phase_no_label(self) -> str:
        findings = []
        main_tf = self.dir / "main.tf"
        if not (main_tf.is_file() and _LABEL_OFF_RE.search(main_tf.read_text())):
            findings.append(f"{main_tf} does not say enable_cfn_stack_label = false")
        made = cloudformation_resources(self.show())
        if made:
            findings.append(
                "the state holds resources made through CloudFormation's API: "
                + ", ".join(made[:10])
            )
        try:
            stack = self.boto("cloudformation").describe_stacks(
                StackName=self.s.stack_name
            )["Stacks"][0]
        except Exception as e:  # noqa: BLE001 - only "does not exist" is absence
            if not tmt.is_not_found(e):
                raise PhaseFailed(f"could not read the stack list: {e}") from e
            stack = None
        if stack is not None and stack.get("StackStatus") != "DELETE_COMPLETE":
            findings.append(
                f"a CloudFormation stack {self.s.stack_name} exists "
                f"({stack.get('StackStatus')})"
            )
        if findings:
            raise PhaseFailed("; ".join(findings))
        return (
            "no stack named after the deployment, enable_cfn_stack_label = false, "
            "no CloudFormation resource in the state"
        )

    def phase_process(self) -> str:
        handles = self.show_handles()
        key = f"{UPLOAD_PREFIX}{self.ctx['runId']}-{Path(DOCUMENT).name}"
        started = datetime.now(timezone.utc) - timedelta(seconds=30)
        self.boto("s3").upload_file(
            str(REPO_ROOT / DOCUMENT), handles["inputBucket"], key
        )
        self.ctx["document"] = {"key": key, "status": "NOT STARTED"}
        self.save()
        sfn = self.boto("stepfunctions")
        deadline = time.monotonic() + self.s.document_timeout
        status = "NOT STARTED"
        execution = None
        while time.monotonic() < deadline:
            if execution is None:
                runs = self._executions_since(handles["stateMachine"], started, key)
                execution = runs[0] if runs else None
            if execution is not None:
                status = sfn.describe_execution(executionArn=execution)["status"]
                if status != "RUNNING":
                    break
            time.sleep(20)
        self.ctx["document"] = {"key": key, "status": status, "execution": execution}
        self.save()
        if status != "SUCCEEDED":
            raise PhaseFailed(
                f"the document's state machine execution ended {status}"
                + ("" if execution else " (no execution started for it)")
            )
        return f"{Path(DOCUMENT).name} processed: execution SUCCEEDED"

    def show_handles(self) -> Dict[str, str]:
        handles = deployment_handles(self.show())
        self.ctx["handles"] = handles
        return handles

    def phase_cloudtrail(self) -> str:
        if not self.ctx.get("startedAt"):
            raise PhaseFailed("the run's start time was not recorded")
        start = datetime.fromisoformat(self.ctx["startedAt"]) - timedelta(
            seconds=WINDOW_SLACK_SECONDS
        )
        # The marker: refused calls made after everything the check covers. Once
        # CloudTrail has delivered them, the earlier events (the deploy's, minutes
        # to an hour older) have been delivered too, in practice: CloudTrail does
        # not promise ordering, but its delivery lag is minutes, not hours. The
        # window is judged only once it holds every witness (WITNESSES): a refused
        # call of each source from both the deploy-time probe and the marker, so
        # a source event history does not return cannot pass as a clean one.
        self.check_deny("marker")
        marker_at = datetime.now(timezone.utc)
        deadline = time.monotonic() + self.s.cloudtrail_timeout
        stack = self.s.stack_name
        records: List[Dict[str, Any]] = []
        while True:
            # The marker's own events first, from a short window, which is cheap;
            # the whole window only once they are there.
            recent = [
                r
                for source in EVENT_SOURCES
                for r in self.lookup(source, marker_at - timedelta(minutes=2))
            ]
            missing = [w for w in missing_witnesses(recent, stack) if w[0] == "marker"]
            if not missing:
                records = [
                    r for source in EVENT_SOURCES for r in self.lookup(source, start)
                ]
                missing = missing_witnesses(records, stack)
                if not missing:
                    break
            if time.monotonic() > deadline:
                raise PhaseFailed(
                    f"after {self.s.cloudtrail_timeout // 60} min CloudTrail had not "
                    "delivered "
                    + ", ".join(describe_witness(w) for w in missing)
                    + ", so the check cannot answer for that source"
                )
            time.sleep(CLOUDTRAIL_POLL_SECONDS)
        waited = round((datetime.now(timezone.utc) - marker_at).total_seconds())
        classified = classify_events(records, self.s.stack_name)
        (self.work / "cloudtrail-events.json").write_text(
            json.dumps(
                {k: v for k, v in classified.items() if isinstance(v, list)},
                indent=1,
                default=str,
            )
        )
        self.ctx["cloudtrail"] = {
            "offending": len(classified["offending"]),
            "deniedDeploy": classified["deniedDeploy"],
            "probeDenied": len(classified["probeDenied"]),
            "probeNotDenied": len(classified["probeNotDenied"]),
            "control": len(classified["control"]),
            "unrelated": classified["unrelated"],
            "markerDelaySeconds": waited,
        }
        self.save()
        problems = cloudtrail_problems(classified)
        if problems:
            raise PhaseFailed("; ".join(problems))
        return (
            f"no CloudFormation or Cloud Control call by the deploy session or the "
            f"deployment's roles; {len(classified['probeDenied'])} refused probe "
            f"call(s), every witness delivered after {waited // 60} min"
        )

    # -- driver ----------------------------------------------------------------

    def execute(self) -> int:
        stored = tut.stored_name_problems(self.ctx, self.s.stack_name)
        if stored:
            print("✗ " + "; ".join(stored), flush=True)
            return 2
        self.ctx.pop("leftovers", None)
        self.ctx.update(
            stackName=self.s.stack_name,
            region=self.s.region,
            moduleUrl=self.s.module_url,
        )
        failed = False
        stopped = False
        try:
            for name in PHASES:
                if name in self.ctx["completed"] and name != "preflight":
                    continue
                if name not in TEARDOWN_PHASES and self.past_deadline():
                    raise PhaseFailed(
                        f"the run's deadline passed before {name}; tearing down so "
                        "that the teardown fits the outer time limit"
                    )
                self.run_phase(name)
                if self.s.stop_after == name:
                    stopped = True
                    print(
                        f"⏸ stopped after {name}; rerun with --resume to continue",
                        flush=True,
                    )
                    break
        except Exception:  # noqa: BLE001 - recorded by run_phase
            failed = True
        finally:
            if failed and not self.s.keep:
                refusal = self.teardown_permitted()
                if refusal:
                    print(f"⚠ no teardown: {refusal}", flush=True)
                else:
                    self.emergency_teardown()
            self.write_result(failed, stopped)
        return 1 if failed or (self.ctx["findings"] and not stopped) else 0

    def write_result(self, failed: bool, stopped: bool, name: str = "result") -> None:
        status = (
            "FAIL"
            if failed or self.ctx["findings"]
            else ("STOPPED" if stopped else "PASS")
        )
        result = {
            "status": status,
            "runId": self.ctx["runId"],
            "stackName": self.s.stack_name,
            "region": self.s.region,
            "moduleUrl": self.s.module_url,
            "moduleVersion": self.ctx.get("moduleVersion"),
            "deployRoleArn": self.ctx.get("deployRoleArn"),
            "terraformVersion": self.ctx.get("terraformVersion"),
            "startedAt": self.ctx.get("startedAt"),
            "sessions": self.ctx.get("sessions") or [],
            "probes": self.ctx.get("probes") or [],
            "deploySeconds": self.ctx.get("deploySeconds"),
            "firstPlan": self.ctx.get("firstPlan"),
            "replan": self.ctx.get("replan"),
            "document": self.ctx.get("document"),
            "cloudtrail": self.ctx.get("cloudtrail"),
            "phases": self.ctx["phases"],
            "findings": self.ctx["findings"],
            "previousFindings": self.ctx.get("previousFindings") or [],
            "leftovers": self.ctx.get("leftovers"),
        }
        (self.work / f"{name}.json").write_text(
            json.dumps(result, indent=1, default=str)
        )
        text = summarise(result)
        summary_file = "summary.txt" if name == "result" else f"{name}-summary.txt"
        (self.work / summary_file).write_text(text)
        print("\n" + text, flush=True)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def parse_args(argv: Optional[Sequence[str]] = None) -> Settings:
    p = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    p.add_argument(
        "--stack-name",
        help="the deployment's name (default nocfn-MMDD-HHMM; required with --resume)",
    )
    p.add_argument("--module-url", required=True, help="the module zip to deploy")
    p.add_argument(
        "--admin-email", help="the deploy's AdminEmail (default <stack>@example.com)"
    )
    p.add_argument("--region", default=os.environ.get("AWS_REGION") or "us-west-2")
    p.add_argument(
        "--deploy-role-arn",
        help="the role the denied sessions are assumed from (default: the role of "
        "the caller's own session)",
    )
    p.add_argument(
        "--terraform-assume-role-arn",
        help="the role the destroy's providers assume, if any; the denied phases "
        "never use it",
    )
    p.add_argument(
        "--work-dir", help="default: ./scratch/terraform-no-cloudformation/<stack>"
    )
    p.add_argument(
        "--terraform-bin", default=os.environ.get("IDP_TERRAFORM_BIN") or "terraform"
    )
    p.add_argument("--parameters", help='"K=V,K2=V2" by CloudFormation parameter name')
    p.add_argument("--expected-account", help="refuse to run in any other account")
    p.add_argument("--min-role-headroom", type=int, default=200)
    p.add_argument(
        "--cloudtrail-timeout",
        type=int,
        default=CLOUDTRAIL_TIMEOUT_SECONDS,
        help="seconds to wait for CloudTrail to deliver the marker event",
    )
    p.add_argument(
        "--deadline-seconds",
        type=int,
        help="start no forward phase after this many seconds (teardown still runs)",
    )
    p.add_argument(
        "--stop-after", choices=PHASES, help="stop (without teardown) after this phase"
    )
    p.add_argument("--keep", action="store_true", help="never tear down")
    p.add_argument(
        "--resume", action="store_true", help="continue from <work-dir>/context.json"
    )
    p.add_argument(
        "--teardown-only",
        action="store_true",
        help="with --resume: only destroy what the run created and sweep",
    )
    a = p.parse_args(argv)
    if (a.resume or a.teardown_only) and not a.stack_name:
        p.error("--resume and --teardown-only need the run's --stack-name")
    stack = a.stack_name or default_stack_name()
    problems = tut.validate_stack_name(stack)
    if problems:
        p.error("; ".join(problems))
    work = (
        Path(a.work_dir).expanduser()
        if a.work_dir
        else REPO_ROOT / "scratch" / "terraform-no-cloudformation" / stack
    )
    tf_bin = a.terraform_bin
    if os.sep in tf_bin:
        tf_bin = str(Path(tf_bin).expanduser().resolve())
    elif not shutil.which(tf_bin):
        p.error(f"{tf_bin} is not on PATH; pass --terraform-bin")
    return Settings(
        stack_name=stack,
        admin_email=a.admin_email or f"{stack}@example.com",
        region=a.region,
        work_dir=work.resolve(),
        terraform_bin=tf_bin,
        module_url=a.module_url,
        deploy_role_arn=a.deploy_role_arn,
        assume_role_arn=a.terraform_assume_role_arn,
        parameters=a.parameters,
        keep=a.keep,
        resume=a.resume,
        stop_after=a.stop_after,
        teardown_only=a.teardown_only,
        expected_account=a.expected_account,
        min_role_headroom=a.min_role_headroom,
        cloudtrail_timeout=a.cloudtrail_timeout,
        deadline_seconds=a.deadline_seconds,
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    os.umask(0o077)
    settings = parse_args(argv)
    run = Run(settings)
    return run.teardown_only() if settings.teardown_only else run.execute()


if __name__ == "__main__":
    sys.exit(main())
