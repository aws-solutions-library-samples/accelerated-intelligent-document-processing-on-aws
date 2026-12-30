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
  bucket and state machine are read from ``terraform show -json``, so this phase
  does not depend on how ``idp-cli`` resolves a deployment; without the label,
  ``idp-cli`` reads them from the host's Parameter Store contract instead
  (``idp_sdk._core.stack_info``, issue #2880).
* **cli-process**: ``idp-cli process --dir`` and ``idp-cli status --document-id
  --wait`` by ``--stack-name``, under a fresh denied session: the document is
  processed (``COMPLETED``, or ``HITL_IN_PROGRESS`` when the host's routing holds
  it for review, :data:`CLI_PROCESSED_STATUSES`), and the commands' logs say the deployment was resolved through its
  Parameter Store contract and never through CloudFormation
  (:func:`cli_source_problems`). The CloudTrail check below covers this session
  like the others, so a CloudFormation call from either command, even a refused
  one, fails the run (issue #2965).

The host is deployed with ``EnableFeaturePlatform=true`` and
``EnableExtensionTerraformRunner=true`` (:func:`host_parameters`). The extension
Terraform runner (an ECS Fargate task) was removed in 0.7.1; on a Terraform host
the parameter now keeps only the runner's state location: its state bucket, the
permissions boundary its roles carried and the two host values
``/idp/<stack>/ExtensionTerraformStateBucketName`` and
``/idp/<stack>/ExtensionTerraformPermissionsBoundaryArn``, which
``idp-feature-cli deploy --terraform --terraform-state runner`` reads. The bundled
sample extension (:data:`FEATURE_ID`, ``feature-platform/sample-feature``) is then
installed twice, once with its state in a local directory and once with its state
where the runner kept it. Every AWS call the driver makes in these phases is made
by a fresh denied session (one per phase, for the one-hour limit), and the web
UI's API is reached as the UI reaches it: the API and the user pool from the UI's
``runtime-config.json`` (found through ``/idp/<stack>/ApplicationWebUrl``), an
Admin signed in with SRP, and the dispatcher's ``POST <api>/op/<operation>``.

* **extension-deploy**: ``idp-feature-cli deploy --terraform`` with the
  ``--template-url`` of the command ``getExtensionTerraformConfiguration`` returns
  for the web UI's Terraform configuration tab exits 0, and
  ``listInstalledFeatures`` then lists the extension as installed by Terraform
  under ``<stack>-feature-<id>`` (:func:`registration_problems`). That command
  must carry ``--terraform-state runner``: the host kept the runner's state
  location, so the configuration points every install there.
* **extension-replan**: ``terraform plan -detailed-exitcode`` in the extension's
  root configuration is empty, judged as the host's re-plan is.
* **extension-update**: the CLI's update of a Terraform-installed extension,
  ``deploy --terraform`` again into the same root configuration, here with
  ``--log-level DEBUG``: its plan changes something (:func:`update_plan_problems`)
  and the extension's functions, read from Lambda before and after, are the same
  functions and carry ``LOG_LEVEL=DEBUG`` (:func:`log_level_problems`).
* **extension-destroy**: ``deploy --terraform --destroy`` leaves an empty state, no
  registration, and none of the extension's functions, repository, HTTP API or log
  groups (:func:`extension_leftovers`).
* **runner-retired**: the two operations that started and read a runner run are
  refused. ``startExtensionTerraformRun(install)`` and
  ``getExtensionTerraformRun`` must each fail with
  :data:`RUNNER_RETIRED_MESSAGE` (:func:`retired_refusal_problems`), after which
  the extension must still be unregistered with nothing of it standing; the
  host's state must hold none of the runner's resources (its ECS cluster and task
  definition, its task and execution roles, its log group) and must still hold
  the runner's state bucket (:func:`runner_host_problems`).
* **runner-state-deploy**: ``idp-feature-cli deploy --terraform --terraform-state
  runner``, with the same ``--template-url``, from a directory of its own
  (:attr:`Run.runner_state_dir`), exits 0 and registers the extension as the
  local-state install does. The state object where the runner kept it
  (``s3://<ExtensionTerraformStateBucketName>/extensions/<stack>-feature-<id>/terraform.tfstate``,
  :func:`runner_state_key`) must then hold the extension's resources, the bucket
  the host value names must be the state bucket in the host's state, and the
  directory must keep no local state of its own (:func:`runner_state_problems`).
* **runner-state-destroy**: ``deploy --terraform --destroy --terraform-state
  runner`` from the same directory leaves no registration, nothing of the
  extension and no state object, or an empty one.
* **cloudtrail**: once CloudTrail has delivered a refused ``ListStacks`` and a
  refused ``ListResources`` from both the deploy-time probe and a closing marker
  probe made after everything above (:data:`WITNESSES`,
  :func:`missing_witnesses`), so that each source is shown to be delivered, no
  event from
  ``cloudformation.amazonaws.com`` or ``cloudcontrolapi.amazonaws.com`` since the
  run started was made by a denied session (the deploy's, the re-plan's and every
  extension phase's) or by a role whose name starts with ``<stack>-``
  (:func:`classify_events`). The second rule covers the roles the extension's
  installs create, which are named ``<stack>-feature-<id>-...``; the roles the
  local-state install created, read from its state, must all be named so
  (:func:`unattributed_roles`, :meth:`Run.role_coverage`). There is no exception:
  with the label off, ``idp-cli deploy --terraform`` itself reads no label, so a
  refused call fails the run as an allowed one does. Refused calls from a denied
  session are also counted separately: each is something that tried to use
  CloudFormation.
* **extension-teardown**: whatever of the extension still stands goes before the
  host: the local-state install by ``--destroy`` from its directory, the
  runner-state install by ``--destroy --terraform-state runner`` while the state
  object still holds resources. On a run that passed both are gone and this only
  checks.
* **destroy, sweep, leftover-check**: as ``terraform_upgrade_test.py``, whose
  phases these are; the leftover check also lists the extension's functions,
  repository, HTTP API and log groups, which the host's sweep does not reach.

THE HEADLESS MODULE
-------------------
A ``--module-url`` naming the headless module (``idp-terraform-headless-<v>.zip``,
which every release publishes beside the standard one) runs the same test of
that module: the deploy, the re-plan, the label check, the document and the
CloudTrail check, then the teardown, all under the same deny
(:func:`phases_for`). The headless module has no web UI, Cognito or feature
platform, so there is no extension to install and no runner state location: the
extension and runner phases are left out, and so is the cli-process phase,
because the Parameter Store host contract it resolves the deployment through is
published by the feature platform's stack. The host is deployed with the caller's
``--parameters`` only (asking for the feature platform is refused), and the
CloudTrail check has no extension role to cover. This is the apply test of the
headless module that the release validation runs (tier M).

THE ONE-HOUR LIMIT
------------------
Assuming a role from a role session is role chaining, and AWS caps a chained
session at one hour whatever the role's maximum. Every phase that needs the denied
identity assumes the role again at its start (deploy, replan, each extension
command, each API check, and the CloudTrail marker), so each gets a fresh hour.
The deploy itself cannot be refreshed in the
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
* The GovCloud variant, an upgrade of the headless module, and an upgrade from a
  module that used ``awscc`` (docs/terraform.md names it as the one exception).
* Extensions other than the sample one; none of the others is installed here.
* An update from one published version of an extension to another: CI publishes
  one version, so the update changes a parameter of the same version. An update
  with ``--terraform-state runner`` is not run either, only its install and
  destroy.
* A state in the runner's location that the runner itself wrote before 0.7.1, or
  a host upgraded from a release that had the runner: this host is new, so the
  runner-state install writes the only state there is.
* In CI, a host outside a VPC. The CI build passes ``DeployInVPC=true`` and the
  persistent test VPC's ids, so this run deploys the VPC configuration only (the
  retired runner's Fargate task needed the VPC's NAT gateway, which is why it was
  chosen). Run by hand without those parameters, the host is deployed outside a
  VPC.
* What the extension does once installed: its page and API are not driven, and
  the Terraform configuration tab is read only for its CLI command.
* That the extension's roles made a CloudFormation call that event history did
  not return: no event by them is required to be delivered, so the check reads
  what CloudTrail returned for the window and shows only that those roles are
  named so that a call by one would be attributed.
* What ``idp-cli`` does by ``--stack-name`` beyond ``process`` and ``status``
  (the cli-process phase). The configuration, Test Studio, chat and tenancy
  commands read the same contract; ``scripts/tests/test_stack_info_contract.py``
  and ``lib/idp_sdk/tests/unit/test_contract_lookups.py`` stand in for them.

SAFETY
------
The same as ``terraform_upgrade_test.py``: one deployment, one name, nothing
deleted unless it is in this run's state or starts with ``<stack>-``, preflight
refuses a name something already holds, no teardown unless this invocation's
preflight passed and the run created something. This driver creates no IAM role
itself (the deployment and the extension create theirs): the deploy role is
``--deploy-role-arn`` (CI passes its per-run TFDeployRole) or, by default, the
role the caller's own session
belongs to, which must be able to create the extension's resources too.
Credentials are passed to subprocesses in their environment only and never written
to a file or a log; the Admin's password is in ``secrets.json`` (mode 0600).

USAGE
-----
    make stacktest-terraform-no-cloudformation \\
        MODULE_URL=https://.../idp-terraform-<version>.zip [STACK_NAME=nocfn1]

    python3 scripts/sdlc/terraform_no_cloudformation_test.py \\
        --module-url <zip url> [--stack-name nocfn1] [--deploy-role-arn <arn>] \\
        [--work-dir ~/scratch/nocfn1] [--stop-after process] [--resume] [--keep]

Budget about two hours: the apply about half an hour, each of the two documents a few minutes,
the extension's six CLI phases about ten minutes together, the CloudTrail wait up
to half an hour, the destroy twenty minutes to an hour, plus the 25 minutes the
destroy of a VPC deployment waits for Lambda to release the functions' network
interfaces (issue 3044). Measured end to end (December 2026, us-west-2, before that
wait and while the runner still existed): 89 minutes, of which the apply 22, the
extension's four local-state CLI phases 4, the runner's two runs 4, CloudTrail 3
and the destroy 51 (an earlier run of the module without the feature platform
destroyed in 25). The runner-state install and destroy have not been timed; they
run the same module through the same CLI as the local-state ones.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess  # nosec B404 - runs this checkout's own CLIs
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
    "cli-process",
    "extension-deploy",
    "extension-replan",
    "extension-update",
    "extension-destroy",
    "runner-retired",
    "runner-state-deploy",
    "runner-state-destroy",
    "cloudtrail",
    "extension-teardown",
    "destroy",
    "sweep",
    "leftover-check",
)

#: Phases after which the deployment's own resources are gone. The extension's
#: teardown comes first: its resources are not in the host's state, and the
#: host's destroy would take away the API that reports them and the runner's
#: state bucket that one of the installs keeps its state in.
TEARDOWN_PHASES = ("extension-teardown", "destroy", "sweep", "leftover-check")

#: The module variant this test also deploys (``idp-terraform-headless-<v>.zip``).
#: The headless module has no web UI, no Cognito and no feature platform (the
#: headless transform removes the feature platform's nested stack), so it has no
#: API to install an extension through and no runner state: its run is the deploy, the
#: re-plan, the label check, one document, CloudTrail and the teardown. The
#: GovCloud variant is not covered.
HEADLESS = "headless"
SUPPORTED_VARIANTS = (None, HEADLESS)
#: The extension's phases, and those about the retired runner and its state.
EXTENSION_PHASES = (
    "extension-deploy",
    "extension-replan",
    "extension-update",
    "extension-destroy",
    "runner-retired",
    "runner-state-deploy",
    "runner-state-destroy",
    "extension-teardown",
)


#: The phases that need the host's feature platform: the extension's, and
#: ``cli-process``, which addresses the deployment by stack name through the
#: Parameter Store host contract the feature platform's nested stack publishes.
#: The headless transform removes that stack, so a headless run has none of them.
FEATURE_PLATFORM_PHASES = (*EXTENSION_PHASES, "cli-process")


def phases_for(variant: Optional[str]) -> Tuple[str, ...]:
    """The phases a run of the module ``variant`` (None for the standard module)
    runs, in order."""
    if variant == HEADLESS:
        return tuple(p for p in PHASES if p not in FEATURE_PLATFORM_PHASES)
    return PHASES


def module_variant(module_url: str) -> Optional[str]:
    """The variant a module zip URL names, None for the standard module."""
    return tut.module_coordinates(module_url)[1]


#: The host parameters the extension phases need, merged into ``--parameters``.
#: ``EnableExtensionTerraformRunner`` no longer creates a runner (removed in
#: 0.7.1); on a Terraform host it keeps the runner's state location, which the
#: runner-state phases install into.
HOST_EXTENSION_PARAMETERS = (
    ("EnableFeaturePlatform", "true"),
    ("EnableExtensionTerraformRunner", "true"),
)
#: The bundled sample extension (feature-platform/sample-feature/feature.yaml),
#: which every publish puts in the catalog with its Terraform module.
FEATURE_ID = "docs-by-status"
#: The update: the extension's LogLevel parameter, ``INFO`` by default, changed.
UPDATED_LOG_LEVEL = "DEBUG"
#: The two operations that started and read a runner run. They still exist and
#: still need Admin, and both are refused with :data:`RUNNER_RETIRED_MESSAGE`
#: (``RUNNER_REMOVED`` in extension_terraform/index.py).
RETIRED_RUNNER_OPERATIONS = (
    ("startExtensionTerraformRun", {"featureId": FEATURE_ID, "action": "install"}),
    ("getExtensionTerraformRun", {"featureId": FEATURE_ID}),
)
RUNNER_RETIRED_MESSAGE = "The extension Terraform runner was removed in 0.7.1"
#: The ``--terraform-state`` value that names the runner's state location, which
#: ``getExtensionTerraformConfiguration``'s command carries on a host that keeps it
#: (``idp_sdk._core.extension_terraform_host.RUNNER_STATE``).
RUNNER_STATE = "runner"
#: The host value naming the runner's state bucket
#: (``extension_terraform_host.RUNNER_STATE_BUCKET_PARAMETER``).
RUNNER_STATE_BUCKET_PARAMETER = "ExtensionTerraformStateBucketName"
#: The state bucket in the host's state (the translator's snake case of
#: ``ExtensionTerraformStateBucket``).
RUNNER_STATE_BUCKET_RESOURCE = "extension_terraform_state_bucket"
#: What the runner's own resources were named in the host's state: its ECS
#: cluster, task definition, task and execution roles, policies and log group
#: (``ExtensionTerraformRunner*``). None may be left; the state bucket, the runs
#: table and the boundary policy are named otherwise and stay.
RETIRED_RUNNER_RESOURCE_PREFIX = "extension_terraform_runner"

#: The document processed, as the integration test's general-purpose packet.
DOCUMENT = "samples/lending_package.pdf"
#: Seconds between the status polls of ``idp-cli status --wait`` in the
#: cli-process phase.
CLI_STATUS_REFRESH_SECONDS = 20
#: The statuses that mean the cli-process phase's document was processed:
#: completed, or held for human review by the host's routing rules, which the
#: default configuration does for a document with low-confidence fields.
CLI_PROCESSED_STATUSES = ("COMPLETED", "HITL_IN_PROGRESS")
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
#: The sessions of the extension phases: the local-state install, re-plan, update
#: and uninstall, the retired operations' check (the admin user, the listings),
#: the runner-state install and uninstall, and the extension's teardown.
EXTENSION_PURPOSES = (
    "ext-deploy",
    "ext-replan",
    "ext-update",
    "ext-destroy",
    "runner-retired",
    "state-deploy",
    "state-destroy",
    "ext-teardown",
)
#: Sessions that deploy, re-plan and change the extension. Any CloudFormation call
#: from them is a finding.
DEPLOY_PURPOSES = ("deploy", "replan", "cli-process") + EXTENSION_PURPOSES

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


def cli_batch_id(run_id: str) -> str:
    """The batch id ``idp-cli process`` is given in the cli-process phase."""
    return f"nocfn-cli-{run_id}"


def cli_document_status(text: str) -> Optional[str]:
    """The ``status`` of ``idp-cli status --document-id --format json`` output, or
    None when it holds no such object."""
    start = text.find("{")
    if start < 0:
        return None
    try:
        parsed = json.loads(text[start:])
    except ValueError:
        return None
    status = parsed.get("status") if isinstance(parsed, dict) else None
    return status if isinstance(status, str) else None


def cli_source_problems(text: str, stack: str) -> List[str]:
    """What the cli-process phase's ``idp-cli`` logs show about how the deployment
    was found: through its Parameter Store contract (``idp_sdk._core.stack_info``
    logs which source answered), never through CloudFormation. A log that names
    neither proves nothing, so it is a problem too."""
    problems = []
    if f"Resolved {stack} through its Parameter Store contract" not in text:
        problems.append(
            f"idp-cli never logged resolving {stack} through its Parameter Store "
            "contract"
        )
    if f"Resolved {stack} through CloudFormation" in text:
        problems.append(f"idp-cli resolved {stack} through CloudFormation")
    return problems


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


def parse_parameters(text: Optional[str]) -> Dict[str, str]:
    """``"K=V,K2=V2"`` (``--parameters``) as an ordered dict; ValueError for an
    item with no ``=``. A comma splits items only when a ``Key=`` follows it, as it
    does in idp-cli's parser (which also splits on whitespace; this one does not),
    so a list value (``PrivateSubnetIds=a,b``) stays
    one item."""
    out: Dict[str, str] = {}
    for item in re.split(r",(?=\s*[A-Za-z][A-Za-z0-9]*=)", text or ""):
        if not item.strip():
            continue
        key, sep, value = item.partition("=")
        if not sep or not key.strip():
            raise ValueError(f"--parameters item {item!r} is not K=V")
        out[key.strip()] = value.strip()
    return out


def host_parameters(text: Optional[str], variant: Optional[str] = None) -> str:
    """The host deploy's ``--parameters``: the caller's, with
    :data:`HOST_EXTENSION_PARAMETERS` added. ValueError when the caller sets one of
    those to another value, which would leave the extension phases nothing to
    test.

    For the headless module, the caller's alone: it has no feature platform to
    turn on, and ``EnableFeaturePlatform=true`` would make its condition true with
    the nested stack it gates removed. ValueError when the caller asks for it."""
    pairs = parse_parameters(text)
    if variant == HEADLESS:
        for key, value in HOST_EXTENSION_PARAMETERS:
            given = pairs.get(key)
            if given is not None and given.lower() == value:
                raise ValueError(
                    f"--parameters sets {key}={given}, and the headless module has "
                    "no feature platform"
                )
        return ",".join(f"{k}={v}" for k, v in pairs.items())
    for key, value in HOST_EXTENSION_PARAMETERS:
        given = pairs.get(key)
        if given is not None and given.lower() != value:
            raise ValueError(
                f"--parameters sets {key}={given}, and the extension phases need "
                f"{key}={value}"
            )
        pairs[key] = value
    return ",".join(f"{k}={v}" for k, v in pairs.items())


def extension_stack_name(host: str) -> str:
    """The extension's name, as a CloudFormation install would name its stack and
    the runner's state location keys it (``<host>-feature-<id>``)."""
    return f"{host}-feature-{FEATURE_ID}"


def template_url_from_cli_command(text: Optional[str]) -> str:
    """The ``--template-url`` of the ``idp-feature-cli deploy --terraform`` command
    ``getExtensionTerraformConfiguration`` returns for the web UI to show."""
    match = re.search(r"--template-url\s+(\S+)", text or "")
    if not match:
        raise PhaseFailed(
            "getExtensionTerraformConfiguration returned a cliCommand with no "
            f"--template-url: {(text or '')[:300]!r}"
        )
    return match.group(1)


def runtime_api(config: Dict[str, Any]) -> Dict[str, str]:
    """``{"api", "pool", "client"}`` from the web UI's ``runtime-config.json``, the
    values the UI itself signs in and calls the API with."""
    handles = {
        "api": str(config.get("apiBaseUrl") or "").rstrip("/"),
        "pool": str(config.get("userPoolId") or ""),
        "client": str(config.get("userPoolClientId") or ""),
    }
    missing = [k for k, v in handles.items() if not v]
    if missing:
        raise PhaseFailed(
            f"runtime-config.json holds no {', '.join(missing)}: {sorted(config)}"
        )
    return handles


def registration(
    features: Any, feature_id: str = FEATURE_ID
) -> Optional[Dict[str, Any]]:
    """The ``listInstalledFeatures`` entry of ``feature_id``, or None."""
    for entry in features if isinstance(features, list) else []:
        if isinstance(entry, dict) and entry.get("featureId") == feature_id:
            return entry
    return None


def registration_problems(
    features: Any, ext_stack: str, installed: bool, feature_id: str = FEATURE_ID
) -> List[str]:
    """Why the host's ``listInstalledFeatures`` (what the web UI renders its
    extension pages from) disagrees with the extension being installed by
    Terraform under ``ext_stack``, or uninstalled."""
    entry = registration(features, feature_id)
    if not installed:
        if entry is None:
            return []
        return [
            f"{feature_id} is still in listInstalledFeatures after the uninstall "
            f"(installed {entry.get('installedVersion')} as {entry.get('stackName')})"
        ]
    if entry is None:
        return [
            f"{feature_id} is not in listInstalledFeatures: the install did not "
            "register it with the host"
        ]
    problems = []
    if entry.get("deployer") != "terraform":
        problems.append(
            f"listInstalledFeatures says {feature_id} was installed by "
            f"{entry.get('deployer')!r}, not terraform"
        )
    if entry.get("stackName") != ext_stack:
        problems.append(
            f"listInstalledFeatures names {feature_id}'s stack "
            f"{entry.get('stackName')!r}, not {ext_stack}"
        )
    return problems


def lambda_functions(show: Dict[str, Any]) -> List[str]:
    """The function names of every ``aws_lambda_function`` in a ``terraform show
    -json`` of a state."""
    return sorted(
        str((r.get("values") or {}).get("function_name"))
        for r in show_resources(show)
        if r.get("type") == "aws_lambda_function"
        and (r.get("values") or {}).get("function_name")
    )


def iam_role_names(show: Dict[str, Any]) -> List[str]:
    """The names of every ``aws_iam_role`` in a ``terraform show -json``."""
    return sorted(
        str((r.get("values") or {}).get("name"))
        for r in show_resources(show)
        if r.get("type") == "aws_iam_role" and (r.get("values") or {}).get("name")
    )


def update_plan_problems(plan: Optional[Dict[str, int]]) -> List[str]:
    """Why the update's plan (``tut.plan_summary`` of its log) did not change the
    extension: no plan line, or a plan that changes nothing."""
    if plan is None:
        return ["the update's log holds no `Plan:` line, so it applied no plan"]
    if not any(plan.get(k, 0) for k in ("add", "change", "destroy")):
        return [f"the update's plan changes nothing ({plan})"]
    return []


def log_level_problems(
    before: Dict[str, Optional[str]],
    after: Dict[str, Optional[str]],
    expected: str = UPDATED_LOG_LEVEL,
) -> List[str]:
    """Why the functions' ``LOG_LEVEL`` (read from Lambda before and after the
    update) does not show the update in place: the functions were replaced or
    renamed, none changed, or one changed to something else."""
    if set(before) != set(after):
        return [
            "the update did not change the extension in place: its functions were "
            f"{sorted(before)} and are {sorted(after)}"
        ]
    changed = sorted(f for f in after if after[f] != before.get(f))
    if not changed:
        return [
            f"no function's LOG_LEVEL changed ({after}), so the update did not reach "
            "the extension's functions"
        ]
    wrong = {f: after[f] for f in changed if after[f] != expected}
    if wrong:
        return [f"LOG_LEVEL changed to something other than {expected}: {wrong}"]
    return []


def extension_leftovers(listing: Dict[str, List[str]], ext_stack: str) -> List[str]:
    """What of the extension still stands, from name listings ``{"functions",
    "repositories", "apis", "log groups"}``. Its functions, repository and HTTP
    API are named ``<ext_stack>-...`` (ECR in lower case), its log groups
    ``/<ext_stack>/...``; the host's sweep does not reach any of them."""
    prefix = f"{ext_stack}-"
    rules = {
        "functions": ("function", lambda n: n.startswith(prefix)),
        "repositories": ("repository", lambda n: n.startswith(prefix.lower())),
        "apis": ("HTTP API", lambda n: n.startswith(prefix)),
        "log groups": ("log group", lambda n: n.startswith(f"/{ext_stack}/")),
    }
    return sorted(
        f"{label} {name}"
        for kind, (label, keep) in rules.items()
        for name in listing.get(kind) or []
        if keep(name)
    )


def retired_refusal_problems(operation: str, error: Optional[str]) -> List[str]:
    """Why ``operation``'s answer (``error``: the PhaseFailed text the web UI's API
    call raised, None when it answered) is not the refusal of a retired runner
    operation: it was accepted, or refused for another reason."""
    if error is None:
        return [
            f"{operation} was accepted, so the extension Terraform runner is not "
            "retired on this host"
        ]
    if RUNNER_RETIRED_MESSAGE not in error:
        return [
            f"{operation} was refused, but not with {RUNNER_RETIRED_MESSAGE!r}: "
            f"{error[:500]}"
        ]
    return []


def runner_state_key(ext_stack: str) -> str:
    """The extension's state object in the runner's state bucket
    (``extension_terraform_host.state_key``)."""
    return f"extensions/{ext_stack}/terraform.tfstate"


def runner_host_problems(show: Dict[str, Any]) -> List[str]:
    """Why a ``terraform show -json`` of the host does not show the runner retired
    with its state location kept: a resource of the runner is still there, or the
    state bucket is not there exactly once."""
    resources = show_resources(show)
    problems = [
        f"the host's state still holds the retired runner's {r.get('address')}"
        for r in resources
        if str(r.get("type", "")).startswith("aws_ecs_")
        or str(r.get("name", "")).startswith(RETIRED_RUNNER_RESOURCE_PREFIX)
    ]
    buckets = runner_state_buckets(show)
    if len(buckets) != 1:
        problems.append(
            f"expected one {RUNNER_STATE_BUCKET_RESOURCE} in the host's state, found "
            f"{buckets}; was the host deployed with EnableExtensionTerraformRunner=true?"
        )
    return problems


def runner_state_buckets(show: Dict[str, Any]) -> List[str]:
    """The bucket names of every runner state bucket in the host's state."""
    return sorted(
        str((r.get("values") or {}).get("bucket"))
        for r in show_resources(show)
        if r.get("type") == "aws_s3_bucket"
        and r.get("name") == RUNNER_STATE_BUCKET_RESOURCE
    )


def state_resource_count(text: Optional[str]) -> Optional[int]:
    """How many managed resources with an instance a Terraform state (its JSON
    text) holds; None when ``text`` is not a state."""
    try:
        state = json.loads(text or "")
    except ValueError:
        return None
    if not isinstance(state, dict) or not isinstance(state.get("resources", []), list):
        return None
    return sum(
        1
        for r in state.get("resources") or []
        if isinstance(r, dict)
        and r.get("mode", "managed") == "managed"
        and r.get("instances")
    )


def runner_state_problems(
    where: str,
    state: Optional[str],
    installed: bool,
    local_state: Optional[str] = None,
) -> List[str]:
    """Why the runner's state object at ``where`` (its text, None when there is no
    object) and the install directory's own ``terraform.tfstate`` (``local_state``,
    None when there is none) disagree with the extension being installed with
    ``--terraform-state runner``, or uninstalled: after the install the object
    holds its resources and the directory none; after the uninstall the object is
    gone or empty."""
    problems = []
    count = None if state is None else state_resource_count(state)
    if state is not None and count is None:
        problems.append(f"{where} is not a Terraform state: {state[:200]!r}")
    elif installed and not count:
        problems.append(
            f"{where} holds no resource of the extension after the install with "
            f"--terraform-state {RUNNER_STATE}"
            + (" (there is no object)" if state is None else "")
        )
    elif not installed and count:
        problems.append(
            f"{where} still holds {count} resources after the uninstall with "
            f"--terraform-state {RUNNER_STATE}"
        )
    if installed and local_state is not None and state_resource_count(local_state):
        problems.append(
            "the install directory keeps a local state with resources, so the "
            "install did not use the runner's state location"
        )
    return problems


def unattributed_roles(names: Sequence[str], stack_name: str) -> List[str]:
    """The roles :func:`classify_events` would read as unrelated: any whose name
    does not start with ``<stack>-``. A CloudFormation call by one would not be
    seen."""
    return sorted(n for n in names if not str(n).startswith(f"{stack_name}-"))


def summarise(result: Dict[str, Any]) -> str:
    """The run's verdict, findings first."""
    lines = [f"Terraform no-CloudFormation test: {result['status']}"]
    lines.append(
        f"  deployment {result['stackName']} in {result['region']}, module "
        f"{result.get('moduleVersion') or '?'}"
        + (f" ({result['variant']})" if result.get("variant") else "")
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
    ext = result.get("extension") or {}
    if ext:
        lines.append(
            f"Extension: {ext.get('stackName')} {ext.get('version') or ''}, re-plan "
            f"{ext.get('replan') or '?'}, update plan {ext.get('updatePlan') or '?'}"
        )
    retired = result.get("runnerRetired") or {}
    if retired:
        lines.append(
            "Retired runner: "
            + ", ".join(f"{op} {verdict}" for op, verdict in retired.items())
        )
    state = result.get("runnerState") or {}
    if state:
        lines.append(
            f"Runner state: {state.get('where')}, "
            f"{state.get('installedResources', '?')} resource(s) after the install, "
            f"{state.get('afterDestroy') or 'not destroyed'} after the destroy"
        )
    coverage = result.get("roleCoverage") or {}
    if coverage:
        lines.append(
            f"Extension roles named after the deployment: "
            f"{len(coverage.get('extensionRoles') or [])}"
        )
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

    def show(self, directory: Optional[Path] = None) -> Dict[str, Any]:
        """``terraform show -json`` of the deployment's state (or of the root
        configuration in ``directory``). Reads local state only, so it runs with
        the caller's environment."""
        try:
            return json.loads(
                self.terraform_capture(directory or self.dir, "show", "-json") or "{}"
            )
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
        if variant not in SUPPORTED_VARIANTS:
            problems.append(
                f"the {variant} variant is not covered by this test; it deploys the "
                "standard or the headless module"
            )
        if "variant" in self.ctx and self.ctx["variant"] != variant:
            problems.append(
                f"the module is the {variant or 'standard'} variant here but "
                f"{self.ctx['variant'] or 'standard'} in this work directory's run"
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
        parameters = host_parameters(self.s.parameters, self.variant)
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
            # The headless module has no AdminEmail; idp-cli ignores it there.
            "--admin-email",
            self.s.admin_email,
        ]
        if parameters:
            # The feature platform and the runner's state location, for the
            # extension phases (the caller's parameters alone for the headless
            # module).
            args += ["--parameters", parameters]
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
        torn_down = [p for p in TEARDOWN_PHASES if p in self.ctx.get("completed", [])]
        if torn_down:
            self.ctx["replan"] = "not run"
            return (
                f"not run: {', '.join(torn_down)} already completed in this work "
                "directory, so there is no deployment to re-plan"
            )
        verdict = self.replan(self.dir, "replan", "replan.log")
        self.ctx["replan"] = verdict["status"]
        self.save()
        if verdict["status"] != "converged":
            raise PhaseFailed(
                f"the re-plan under the denied session did not converge: "
                f"{verdict['detail']}"
            )
        return verdict["detail"]

    def replan(self, directory: Path, purpose: str, log_name: str) -> Dict[str, Any]:
        """``terraform plan -detailed-exitcode`` in ``directory`` under a fresh
        denied session of ``purpose``, judged by
        ``codebuild_deployment.judge_terraform_replan``."""
        import codebuild_deployment as cbd

        plan_file = "no-cloudformation-replan.tfplan"
        plan_json = None
        with self.denied_identity(purpose):
            proc = self.terraform(
                directory,
                "plan",
                "-input=false",
                "-lock=false",
                "-no-color",
                "-detailed-exitcode",
                f"-out={plan_file}",
                log=log_name,
                timeout=cbd.TERRAFORM_REPLAN_TIMEOUT_SECONDS,
                check=False,
            )
        try:
            if proc.returncode == 2:
                try:
                    plan_json = self.terraform_capture(
                        directory, "show", "-json", plan_file
                    )
                except PhaseFailed:
                    plan_json = None
        finally:
            (directory / plan_file).unlink(missing_ok=True)
        log = self.work / "logs" / log_name
        tail = log.read_text(errors="replace")[-2000:] if log.is_file() else ""
        return cbd.judge_terraform_replan(proc.returncode, plan_json, tail)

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

    def phase_cli_process(self) -> str:
        """``idp-cli process --dir`` and ``idp-cli status --document-id --wait`` by
        ``--stack-name``, under a fresh denied session (issue 2965).

        With no label stack, ``idp-cli`` can address the deployment only through
        its Parameter Store contract, so this is the live read of that path: the
        document must complete, and the logs must say the contract answered. The
        CloudTrail phase then holds these commands to the same rule as every other
        denied session: no CloudFormation call at all, allowed or refused.
        """
        batch = cli_batch_id(self.ctx["runId"])
        source = self.work / "cli-process"
        source.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / DOCUMENT, source / Path(DOCUMENT).name)
        document_id = f"{batch}/{Path(DOCUMENT).name}"
        common = ("--stack-name", self.s.stack_name, "--region", self.s.region)
        self.ctx["cliDocument"] = {"id": document_id, "status": "NOT STARTED"}
        self.save()
        with self.denied_identity("cli-process"):
            code, _ = self.idp_cli(
                "process",
                *common,
                "--dir",
                str(source),
                "--batch-id",
                batch,
                log="cli-process.log",
                check=False,
            )
            if code != 0:
                raise PhaseFailed(
                    f"idp-cli process --dir exited {code}; see logs/cli-process.log; "
                    "last lines:\n"
                    + tmt.log_tail(self.work / "logs" / "cli-process.log")
                )
            self.idp_cli(
                "status",
                *common,
                "--document-id",
                document_id,
                "--wait",
                "--refresh-interval",
                str(CLI_STATUS_REFRESH_SECONDS),
                log="cli-status.log",
                timeout=self.s.document_timeout,
                check=False,
            )
            # The settled status, read the same way: --wait exits 2 for a document
            # held for review as well as for one it could not establish.
            code, out = self.idp_cli(
                "status",
                *common,
                "--document-id",
                document_id,
                "--format",
                "json",
                log="cli-status.log",
                check=False,
            )
        status = cli_document_status(out if isinstance(out, str) else "")
        self.ctx["cliDocument"]["status"] = status or f"exit {code}"
        self.save()
        text = "".join(
            (self.work / "logs" / name).read_text(errors="replace")
            for name in ("cli-process.log", "cli-status.log")
            if (self.work / "logs" / name).is_file()
        )
        problems = cli_source_problems(text, self.s.stack_name)
        if status not in CLI_PROCESSED_STATUSES:
            problems.append(
                f"idp-cli status --document-id {document_id} reports "
                f"{status or 'no status'} (exit {code}), not one of "
                f"{', '.join(CLI_PROCESSED_STATUSES)}; see logs/cli-status.log; "
                "last lines:\n" + tmt.log_tail(self.work / "logs" / "cli-status.log")
            )
        if problems:
            raise PhaseFailed("; ".join(problems))
        return (
            f"{document_id} processed and its status read by --stack-name through "
            "the Parameter Store contract"
        )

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
        headless = self.variant == HEADLESS
        # A headless host has no extension, so there is no extension role to cover.
        coverage_problems, coverage = ([], {}) if headless else self.role_coverage()
        self.ctx["roleCoverage"] = coverage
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
        problems = cloudtrail_problems(classified) + coverage_problems
        if problems:
            raise PhaseFailed("; ".join(problems))
        if headless:
            return (
                "no CloudFormation or Cloud Control call by the deploy or re-plan "
                f"sessions or the deployment's roles; "
                f"{len(classified['probeDenied'])} refused probe call(s), every "
                f"witness delivered after {waited // 60} min (headless: no extension)"
            )
        return (
            f"no CloudFormation or Cloud Control call by the deploy or extension "
            f"sessions or the deployment's roles; "
            f"{len(classified['probeDenied'])} refused probe call(s), every witness "
            f"delivered after {waited // 60} min; the "
            f"{len(coverage.get('extensionRoles') or [])} role(s) the extension's "
            "install created are named after the deployment"
        )

    def role_coverage(self) -> Tuple[List[str], Dict[str, Any]]:
        """Show the CloudTrail check covers the roles the extension's installs
        create: the roles of the local-state install (read from its state in the
        extension-deploy phase; the runner-state install applies the same module
        under the same name, so its roles have the same names) must be named so
        that :func:`classify_events` attributes them to the deployment. Returns the
        problems and what was read."""
        created = list((self.ctx.get("extension") or {}).get("roles") or [])
        problems = [
            f"the role {n} is not named {self.s.stack_name}-..., so a CloudFormation "
            "call by it would be read as unrelated"
            for n in unattributed_roles(created, self.s.stack_name)
        ]
        if not created:
            problems.append(
                "no role of the extension was recorded, so the roles its installs "
                "create are not shown to be named after the deployment"
            )
        return problems, {"extensionRoles": created}

    # -- the extension -----------------------------------------------------------

    @property
    def variant(self) -> Optional[str]:
        """The module variant the URL names: None, or :data:`HEADLESS`."""
        return module_variant(self.s.module_url)

    @property
    def ext_stack(self) -> str:
        return extension_stack_name(self.s.stack_name)

    @property
    def ext_dir(self) -> Path:
        """The extension's root configuration, which ``idp-feature-cli deploy
        --terraform`` writes and keeps the extension's state in."""
        return self.work / "extension" / self.ext_stack

    @property
    def runner_state_dir(self) -> Path:
        """The runner-state install's root configuration: a directory of its own,
        so the local-state install's emptied ``terraform.tfstate`` is never
        mistaken for, or moved into, the runner's state."""
        return self.work / "extension-runner-state" / self.ext_stack

    def feature_cli(self, *args: str, log: str, timeout: int = 3600) -> int:
        """``idp-feature-cli`` from this checkout, its whole output in
        ``logs/<log>``; the exit code."""
        log_path = self.work / "logs" / log
        cmd = [sys.executable, "-m", "idp_feature_sdk.cli", *args]
        with log_path.open("a") as out:
            out.write(
                f"\n$ idp-feature-cli {' '.join(args)}  # "
                f"{datetime.now(timezone.utc).isoformat()}\n"
            )
            out.flush()
            proc = subprocess.run(  # nosec B603 - this checkout's CLI, argv only
                cmd,
                cwd=str(self.work),
                env=self.env(),
                stdout=out,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=timeout,
                check=False,
            )
        return proc.returncode

    def extension_deploy_args(
        self, template_url: str, *extra: str, directory: Optional[Path] = None
    ) -> List[str]:
        args = [
            "deploy",
            "--terraform",
            "--template-url",
            template_url,
            "--host-stack-name",
            self.s.stack_name,
            "--region",
            self.s.region,
            "--terraform-dir",
            str(directory or self.ext_dir),
            "--terraform-bin",
            self.s.terraform_bin,
        ]
        boundary = parse_parameters(self.s.parameters).get("PermissionsBoundaryArn")
        if boundary and "--destroy" not in extra:
            args += ["--permissions-boundary-arn", boundary]
        return args + list(extra)

    def run_feature_cli(self, purpose: str, args: List[str], log: str) -> str:
        """One ``idp-feature-cli`` command under a fresh denied session; raises
        PhaseFailed with the log's tail when it exits non-zero."""
        started = time.monotonic()
        with self.denied_identity(purpose):
            code = self.feature_cli(*args, log=log)
        seconds = round(time.monotonic() - started)
        path = self.work / "logs" / log
        text = path.read_text(errors="replace") if path.is_file() else ""
        if code != 0:
            expired = (
                " The session expired during it." if _EXPIRED_RE.search(text) else ""
            )
            raise PhaseFailed(
                f"idp-feature-cli {' '.join(args[:2])} ({purpose}) exited {code} "
                f"after {seconds // 60} min.{expired} See logs/{log}; last lines:\n"
                f"{tmt.log_tail(path)}"
            )
        return text

    def api_session(self, creds: Dict[str, Any]) -> Tuple[str, str]:
        """``(api base, ID token)`` of an Admin of the deployment, signed in the
        way the web UI signs in: the API and the user pool come from the UI's own
        ``runtime-config.json``, found through the host value
        ``/idp/<stack>/ApplicationWebUrl``. The Admin is created in the user pool
        with ``creds`` (a denied session) on first use."""
        import urllib.request

        ssm = self.denied_client(creds, "ssm")
        name = f"/idp/{self.s.stack_name}/ApplicationWebUrl"
        web = ssm.get_parameter(Name=name)["Parameter"]["Value"].rstrip("/")
        with urllib.request.urlopen(  # nosec B310 - the deployment's own web UI
            f"{web}/runtime-config.json", timeout=60
        ) as r:
            handles = runtime_api(json.loads(r.read()))
        sec = self.secrets()
        admin = sec.get("admin") or {
            "username": f"nocfn-{self.s.stack_name}-admin@example.com",
            "password": tmt.make_password(),
        }
        self.save_secrets({**sec, "admin": admin})
        cognito = self.denied_client(creds, "cognito-idp")
        try:
            cognito.admin_create_user(
                UserPoolId=handles["pool"],
                Username=admin["username"],
                UserAttributes=[
                    {"Name": "email", "Value": admin["username"]},
                    {"Name": "email_verified", "Value": "true"},
                ],
                MessageAction="SUPPRESS",
            )
        except cognito.exceptions.UsernameExistsException:
            pass
        cognito.admin_set_user_password(
            UserPoolId=handles["pool"],
            Username=admin["username"],
            Password=admin["password"],
            Permanent=True,
        )
        cognito.admin_add_user_to_group(
            UserPoolId=handles["pool"], Username=admin["username"], GroupName="Admin"
        )
        token = self.sign_in(
            handles["pool"], handles["client"], admin["username"], admin["password"]
        )
        return handles["api"], token

    def check_registration(self, base: str, token: str, installed: bool) -> str:
        features = self.api(base, token, "listInstalledFeatures", {})
        problems = registration_problems(features, self.ext_stack, installed)
        if problems:
            raise PhaseFailed("; ".join(problems))
        if not installed:
            return f"{FEATURE_ID} not in listInstalledFeatures"
        entry = registration(features) or {}
        return (
            f"listInstalledFeatures: {FEATURE_ID} {entry.get('installedVersion')} "
            "installed by terraform"
        )

    def extension_listing(self, creds: Dict[str, Any]) -> Dict[str, List[str]]:
        """The names :func:`extension_leftovers` reads, listed with ``creds``."""
        lam = self.denied_client(creds, "lambda")
        ecr = self.denied_client(creds, "ecr")
        apis = self.denied_client(creds, "apigatewayv2")
        logs = self.denied_client(creds, "logs")
        listing: Dict[str, List[str]] = {
            "functions": [
                f["FunctionName"]
                for page in lam.get_paginator("list_functions").paginate()
                for f in page.get("Functions", [])
            ],
            "repositories": [
                r["repositoryName"]
                for page in ecr.get_paginator("describe_repositories").paginate()
                for r in page.get("repositories", [])
            ],
            "log groups": [
                g["logGroupName"]
                for page in logs.get_paginator("describe_log_groups").paginate(
                    logGroupNamePrefix=f"/{self.ext_stack}/"
                )
                for g in page.get("logGroups", [])
            ],
        }
        names, token = [], None
        while True:
            page = apis.get_apis(**({"NextToken": token} if token else {}))
            names += [a.get("Name", "") for a in page.get("Items", [])]
            token = page.get("NextToken")
            if not token:
                break
        listing["apis"] = names
        return listing

    def check_nothing_left(self, creds: Dict[str, Any]) -> str:
        left = extension_leftovers(self.extension_listing(creds), self.ext_stack)
        if left:
            raise PhaseFailed(
                f"{len(left)} of the extension's resources still stand: "
                + ", ".join(left[:15])
            )
        return "nothing of the extension stands"

    def extension_state_addresses(self) -> List[str]:
        """The managed resources the extension's own state lists (empty when it
        has no root configuration)."""
        if not (self.ext_dir / "main.tf").is_file():
            return []
        try:
            listed = self.terraform_capture(self.ext_dir, "state", "list").split()
        except PhaseFailed:
            return []
        return tmt.managed_addresses(listed)

    def function_log_levels(
        self, creds: Dict[str, Any], functions: Sequence[str]
    ) -> Dict[str, Optional[str]]:
        lam = self.denied_client(creds, "lambda")
        out: Dict[str, Optional[str]] = {}
        for name in functions:
            config = lam.get_function_configuration(FunctionName=name)
            out[name] = ((config.get("Environment") or {}).get("Variables") or {}).get(
                "LOG_LEVEL"
            )
        return out

    def phase_extension_deploy(self) -> str:
        """``idp-feature-cli deploy --terraform`` of the sample extension, with the
        template URL from the command the host's web UI shows for it, under a
        fresh denied session."""
        with self.denied_identity("ext-deploy") as creds:
            base, token = self.api_session(creds)
            config = self.api(
                base,
                token,
                "getExtensionTerraformConfiguration",
                {"featureId": FEATURE_ID, "action": "install"},
            )
        command = str((config or {}).get("cliCommand") or "")
        if f"--terraform-state {RUNNER_STATE}" not in command:
            raise PhaseFailed(
                "getExtensionTerraformConfiguration's command does not carry "
                f"--terraform-state {RUNNER_STATE}, so the host did not keep the "
                "runner's state location (EnableExtensionTerraformRunner=true): "
                f"{command[:300]!r}"
            )
        template_url = template_url_from_cli_command(config.get("cliCommand"))
        self.ctx["extension"] = {
            "stackName": self.ext_stack,
            "templateUrl": template_url,
            "version": config.get("version"),
            "moduleUrl": config.get("moduleUrl"),
        }
        self.ctx["extensionStarted"] = True
        self.save()
        started = time.monotonic()
        text = self.run_feature_cli(
            "ext-deploy",
            self.extension_deploy_args(template_url),
            "extension-deploy.log",
        )
        seconds = round(time.monotonic() - started)
        plan = tut.plan_summary(text)
        # The runner-state install applies the same module under the same name,
        # so these are the names of the roles its install creates too.
        self.ctx["extension"].update(
            deploySeconds=seconds,
            firstPlan=plan,
            roles=iam_role_names(self.show(self.ext_dir)),
        )
        self.save()
        with self.denied_identity("ext-deploy") as creds:
            base, token = self.api_session(creds)
            registered = self.check_registration(base, token, installed=True)
        created = f"{plan['add']} resources" if plan else "the extension"
        return (
            f"{FEATURE_ID} {config.get('version')} as {self.ext_stack}: {created} "
            f"created in {seconds // 60} min; {registered}"
        )

    def phase_extension_replan(self) -> str:
        verdict = self.replan(self.ext_dir, "ext-replan", "extension-replan.log")
        self.ctx.setdefault("extension", {})["replan"] = verdict["status"]
        self.save()
        if verdict["status"] != "converged":
            raise PhaseFailed(
                "the extension's re-plan under the denied session did not converge: "
                f"{verdict['detail']}"
            )
        return verdict["detail"]

    def phase_extension_update(self) -> str:
        """The CLI's update of a Terraform-installed extension: ``deploy
        --terraform`` again into the same root configuration, here with
        ``LogLevel`` changed, which the functions must then carry."""
        ext = self.ctx.get("extension") or {}
        functions = lambda_functions(self.show(self.ext_dir))
        if not functions:
            raise PhaseFailed("the extension's state holds no Lambda function")
        with self.denied_identity("ext-update") as creds:
            before = self.function_log_levels(creds, functions)
        text = self.run_feature_cli(
            "ext-update",
            self.extension_deploy_args(
                ext["templateUrl"], "--log-level", UPDATED_LOG_LEVEL
            ),
            "extension-update.log",
        )
        plan = tut.plan_summary(text)
        with self.denied_identity("ext-update") as creds:
            after = self.function_log_levels(
                creds, lambda_functions(self.show(self.ext_dir))
            )
        ext.update(updatePlan=plan, logLevels={"before": before, "after": after})
        self.ctx["extension"] = ext
        self.save()
        problems = update_plan_problems(plan) + log_level_problems(before, after)
        if problems:
            raise PhaseFailed("; ".join(problems))
        changed = sum(1 for f in after if after[f] != before.get(f))
        return (
            f"LogLevel {UPDATED_LOG_LEVEL}: plan {plan}, {changed} of "
            f"{len(after)} functions now LOG_LEVEL={UPDATED_LOG_LEVEL}"
        )

    def phase_extension_destroy(self) -> str:
        ext = self.ctx.get("extension") or {}
        self.run_feature_cli(
            "ext-destroy",
            self.extension_deploy_args(ext["templateUrl"], "--destroy"),
            "extension-destroy.log",
        )
        left = self.extension_state_addresses()
        if left:
            raise PhaseFailed(
                f"the extension's state still lists {len(left)} resources after "
                "--destroy: " + ", ".join(left[:10])
            )
        with self.denied_identity("ext-destroy") as creds:
            base, token = self.api_session(creds)
            unregistered = self.check_registration(base, token, installed=False)
            nothing = self.check_nothing_left(creds)
        self.ctx["extensionDestroyed"] = True
        self.save()
        return (
            f"idp-feature-cli deploy --terraform --destroy: {unregistered}; {nothing}"
        )

    # -- the retired runner and its state location ------------------------------

    def phase_runner_retired(self) -> str:
        """The runner's two operations are refused with the retired message and
        start nothing; the host's state holds none of the runner's resources and
        still holds its state bucket."""
        problems = runner_host_problems(self.show())
        verdicts: Dict[str, str] = {}
        unregistered = nothing = ""
        with self.denied_identity("runner-retired") as creds:
            base, token = self.api_session(creds)
            for operation, args in RETIRED_RUNNER_OPERATIONS:
                error: Optional[str] = None
                try:
                    self.api(base, token, operation, dict(args))
                except PhaseFailed as e:
                    error = str(e)
                found = retired_refusal_problems(operation, error)
                problems += found
                verdicts[operation] = (
                    "accepted"
                    if error is None
                    else (
                        "refused for another reason" if found else "refused as retired"
                    )
                )
            self.ctx["runnerRetired"] = verdicts
            self.save()
            # Nothing was started: the extension is still not installed and
            # nothing of it stands.
            try:
                unregistered = self.check_registration(base, token, installed=False)
                nothing = self.check_nothing_left(creds)
            except PhaseFailed as e:
                problems.append(str(e))
        if problems:
            raise PhaseFailed("; ".join(problems))
        return (
            "startExtensionTerraformRun and getExtensionTerraformRun refused with "
            f"{RUNNER_RETIRED_MESSAGE!r}; no runner resource in the host's state, "
            f"its state bucket kept; {unregistered}; {nothing}"
        )

    def runner_state_where(self, creds: Dict[str, Any]) -> Tuple[str, str]:
        """``(bucket, key)`` of the extension's state in the runner's location:
        the bucket the host value names, which must be the state bucket in the
        host's state, read with ``creds``."""
        ssm = self.denied_client(creds, "ssm")
        name = f"/idp/{self.s.stack_name}/{RUNNER_STATE_BUCKET_PARAMETER}"
        try:
            bucket = ssm.get_parameter(Name=name)["Parameter"]["Value"]
        except Exception as e:  # noqa: BLE001 - reported as the phase's failure
            raise PhaseFailed(f"cannot read the host value {name}: {e}") from e
        buckets = runner_state_buckets(self.show())
        if buckets != [bucket]:
            raise PhaseFailed(
                f"{name} names {bucket}, but the host's state holds the runner "
                f"state bucket(s) {buckets}"
            )
        return bucket, runner_state_key(self.ext_stack)

    def read_runner_state(
        self, creds: Dict[str, Any], bucket: str, key: str
    ) -> Optional[str]:
        """The text of the runner's state object, or None when there is none."""
        s3 = self.denied_client(creds, "s3")
        try:
            body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
        except Exception as e:  # noqa: BLE001 - only "no such key" is absence
            code = (getattr(e, "response", None) or {}).get("Error", {}).get("Code")
            if code in ("NoSuchKey", "404", "NotFound"):
                return None
            raise PhaseFailed(f"cannot read s3://{bucket}/{key}: {e}") from e
        return body.decode("utf-8", errors="replace")

    def local_runner_dir_state(self) -> Optional[str]:
        path = self.runner_state_dir / "terraform.tfstate"
        return path.read_text(errors="replace") if path.is_file() else None

    def runner_state_args(self, *extra: str) -> List[str]:
        ext = self.ctx.get("extension") or {}
        if not ext.get("templateUrl"):
            raise PhaseFailed(
                "no template URL was recorded (extension-deploy did not run)"
            )
        return self.extension_deploy_args(
            ext["templateUrl"],
            *extra,
            "--terraform-state",
            RUNNER_STATE,
            directory=self.runner_state_dir,
        )

    def phase_runner_state_deploy(self) -> str:
        """``idp-feature-cli deploy --terraform --terraform-state runner``: the
        install into the runner's state location the host kept, from a directory
        of its own."""
        args = self.runner_state_args()
        self.ctx["runnerStateStarted"] = True
        self.save()
        started = time.monotonic()
        text = self.run_feature_cli("state-deploy", args, "runner-state-deploy.log")
        seconds = round(time.monotonic() - started)
        plan = tut.plan_summary(text)
        with self.denied_identity("state-deploy") as creds:
            bucket, key = self.runner_state_where(creds)
            where = f"s3://{bucket}/{key}"
            state = self.read_runner_state(creds, bucket, key)
            self.ctx["runnerState"] = {
                "where": where,
                "installedResources": state_resource_count(state),
                "firstPlan": plan,
            }
            self.save()
            problems = runner_state_problems(
                where, state, installed=True, local_state=self.local_runner_dir_state()
            )
            if problems:
                raise PhaseFailed("; ".join(problems))
            base, token = self.api_session(creds)
            registered = self.check_registration(base, token, installed=True)
        return (
            f"{self.ctx['runnerState']['installedResources']} resources in {where} "
            f"after {seconds // 60} min; {registered}"
        )

    def phase_runner_state_destroy(self) -> str:
        """``deploy --terraform --destroy --terraform-state runner`` from the same
        directory: no registration, nothing of the extension, and no state."""
        self.run_feature_cli(
            "state-destroy",
            self.runner_state_args("--destroy"),
            "runner-state-destroy.log",
        )
        with self.denied_identity("state-destroy") as creds:
            bucket, key = self.runner_state_where(creds)
            where = f"s3://{bucket}/{key}"
            state = self.read_runner_state(creds, bucket, key)
            after = "no object" if state is None else "an empty state"
            record = self.ctx.setdefault("runnerState", {"where": where})
            record["afterDestroy"] = after
            self.save()
            problems = runner_state_problems(where, state, installed=False)
            if problems:
                raise PhaseFailed("; ".join(problems))
            base, token = self.api_session(creds)
            unregistered = self.check_registration(base, token, installed=False)
            nothing = self.check_nothing_left(creds)
        self.ctx["runnerStateDestroyed"] = True
        self.save()
        return f"{where}: {after}; {unregistered}; {nothing}"

    def phase_extension_teardown(self) -> str:
        """Remove whatever of the extension still stands, before the host goes:
        the local-state install by ``--destroy`` from its directory, the
        runner-state install by ``--destroy --terraform-state runner`` while the
        runner's state object holds resources. On a run that passed, both are
        already gone and this only checks."""
        done = []
        ext = self.ctx.get("extension") or {}
        if self.extension_state_addresses() and ext.get("templateUrl"):
            self.run_feature_cli(
                "ext-teardown",
                self.extension_deploy_args(ext["templateUrl"], "--destroy"),
                "extension-teardown.log",
            )
            done.append("the local-state install destroyed")
        if self.ctx.get("runnerStateStarted") and not self.ctx.get(
            "runnerStateDestroyed"
        ):
            with self.denied_identity("ext-teardown") as creds:
                bucket, key = self.runner_state_where(creds)
                held = state_resource_count(self.read_runner_state(creds, bucket, key))
            if held:
                self.run_feature_cli(
                    "ext-teardown",
                    self.runner_state_args("--destroy"),
                    "extension-teardown.log",
                )
                done.append("the runner-state install destroyed")
            self.ctx["runnerStateDestroyed"] = True
            self.save()
        if not (self.ctx.get("extensionStarted") or self.ctx.get("runnerStateStarted")):
            return "no extension was installed"
        with self.denied_identity("ext-teardown") as creds:
            nothing = self.check_nothing_left(creds)
        return "; ".join(done + [nothing])

    def phase_leftover_check(self) -> str:
        """The upgrade driver's check, plus the extension's functions, repository,
        HTTP API and log groups, which the host's sweep does not reach."""
        extra: List[str] = []
        if self.ctx.get("extensionStarted") or self.ctx.get("runnerStateStarted"):
            try:
                with self.denied_identity("ext-teardown") as creds:
                    extra = extension_leftovers(
                        self.extension_listing(creds), self.ext_stack
                    )
            except Exception as e:  # noqa: BLE001 - reported as a leftover
                extra = [f"the extension's resources (cannot list: {e})"]
        try:
            detail = super().phase_leftover_check()
        except PhaseFailed as e:
            if not extra:
                raise
            self.ctx["leftovers"] = list(self.ctx.get("leftovers") or []) + extra
            raise PhaseFailed(f"{e}; and of the extension: {', '.join(extra[:10])}")
        if extra:
            self.ctx["leftovers"] = extra
            raise PhaseFailed(
                f"{len(extra)} of the extension's resources still stand or could not "
                "be listed: " + ", ".join(extra[:15])
            )
        return detail

    def emergency_teardown(self) -> None:
        """After a failure: the extension first, then the host (as the upgrade
        driver's teardown)."""
        if (
            "extension-teardown" in phases_for(self.variant)
            and "extension-teardown" not in self.ctx["completed"]
        ):
            self._attempt("extension-teardown")
        super().emergency_teardown()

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
            for name in phases_for(self.variant):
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
            "variant": self.variant,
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
            "extension": self.ctx.get("extension"),
            "runnerRetired": self.ctx.get("runnerRetired"),
            "runnerState": self.ctx.get("runnerState"),
            "roleCoverage": self.ctx.get("roleCoverage"),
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
    variant = module_variant(a.module_url)
    try:
        host_parameters(a.parameters, variant)
    except ValueError as e:
        p.error(str(e))
    if a.stop_after and a.stop_after not in phases_for(variant):
        p.error(f"--stop-after {a.stop_after}: a {variant} run has no such phase")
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
