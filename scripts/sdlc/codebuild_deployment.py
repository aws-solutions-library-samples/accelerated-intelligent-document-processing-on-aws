#!/usr/bin/env python3
"""
CodeBuild Deployment Script

Handles IDP stack deployment and testing in AWS CodeBuild environment.
"""

import hashlib
import json
import os
import pathlib
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from collections import namedtuple
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FuturesTimeoutError
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from textwrap import dedent

import boto3
import yaml
from botocore.config import Config as _BotoConfig

# Sibling module — CodeBuild runs this as `python3 scripts/sdlc/...`, so the
# script's own directory is not necessarily on sys.path for a plain import.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
# The in-repo library, for the ONE shared rule this script borrows: which state a
# Step Functions execution's terminal failure is attributable to. `make setup` has
# installed idp_common by the time CodeBuild runs this, but the checkout is put on
# sys.path anyway so the revision read is the one being deployed rather than whatever
# an editable-install pointer happens to name (the pattern check_retired_models.py
# uses). It goes directly after the script's own directory, ahead of PYTHONPATH and
# site-packages. Appended, it lost to a copy on PYTHONPATH, a regular install or a
# static .pth editable install; it beat only a setuptools finder-mode editable
# install, whose finder runs after the sys.path search (#1747).
# `idp_common.stepfunctions_history` imports nothing outside the standard library, so
# this costs no dependency.
sys.path.insert(
    1,
    os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "lib",
        "idp_common_pkg",
    ),
)
import jobs_api_probe  # noqa: E402
import teardown_sweeps  # noqa: E402
from failure_agent import (  # noqa: E402
    _update_configuration_module,
    build_evidence_brief,
    fetch_full_build_log,
    redact_report,
    regional_model_id,
    run_failure_agent,
)

from idp_common.stepfunctions_history import (  # noqa: E402
    TASK_LEVEL_FAILURE_EVENTS,
    failed_child,
    failing_state,
    failing_state_is_resolvable,
    to_chronological,
)

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

# Cap test/monitor commands so a hung inference run cannot consume the
# CodeBuild job timeout and prevent stack cleanup from running (leaks ~116
# IAM roles). Known-slow commands (publish, deploy --wait, delete --wait)
# pass explicit larger timeouts.
DEFAULT_COMMAND_TIMEOUT = 3600

# Sentinel admin email that makes the template create the admin user WITHOUT
# sending the Cognito invite (MessageAction=SUPPRESS). Used for ALL CI stacks so
# many-stacks-per-run deploys don't exhaust Cognito's low default daily email
# quota. MUST match the SuppressAdminInvite condition in template.yaml.
SUPPRESS_INVITE_ADMIN_EMAIL = "citest@suppress.welcome.email"

# Where this script tees its own combined output. Everything the suite emits --
# including every subprocess, because run_command pipes child stdout/stderr and
# re-prints it through Python -- lands here in the order this process saw it.
#
# This file exists because the CodeBuild log stream is NOT a reliable source for
# the failure analysis that runs at the end of the build. CodeBuild batches
# stdout to CloudWatch, and the suite's parallel steps interleave, so a
# `get_log_events` walk performed mid-build can return a prefix that is missing
# lines already written. That is not hypothetical: on one nightly run the agent
# captured 1942 lines and stopped ~50 lines short of the three lines that
# identified the failure, reported "root cause not fully determined", and
# hypothesised a timeout that had not happened. The same stream read afterwards
# held all of it.
SUITE_TRANSCRIPT_PATH = os.environ.get(
    "IDP_SUITE_TRANSCRIPT", "/tmp/idp-suite-transcript.log"
)  # nosec B108 - isolated CodeBuild environment

# S3 prefix under the source bucket holding one JSON evidence bundle plus the
# suite transcript per build. Teardown destroys the stack's log groups, Step
# Functions histories and tracking table, so anything not copied out before
# `cleanup_stack` is unrecoverable; a bundle here survives independently of the
# stack and of the CodeBuild log retention.
DIAGNOSTICS_S3_PREFIX = "ci-diagnostics"

# S3 prefix holding one marker object per deliberately retained stack, named for
# the stack and carrying the UTC instant it may be reaped.
#
# A marker rather than a CloudFormation stack tag: tagging an existing stack
# means `update-stack`, which would redeploy the very stack being preserved for
# inspection. The marker is written once, read by the startup reaper, and
# deleted when the stack is reaped.
RETENTION_S3_PREFIX = "ci-retained"

# S3 prefix holding one record per torn-down stack whose Lambda network interfaces
# Lambda had not released by the end of that run's teardown wait
# (teardown_sweeps.sweep_lambda_enis), named for the stack. A later run's startup
# sweep (cleanup_stale_lambda_enis) deletes each recorded interface once it is
# detached, then the record.
LAMBDA_ENI_RECORD_S3_PREFIX = "ci-lambda-enis"

# How long a retained failed stack is kept before the startup reaper takes it.
#
# Bounded hard, because retention is measured in IAM roles rather than in
# dollars: one IDP stack carries ~122 roles against an account quota of 5000,
# and role exhaustion fails EVERY deploy in the account -- the condition the
# stale-stack reaper was written for after ~600 leaked roles did exactly that.
# A day of retained failures is affordable; a week is not.
KEEP_FAILED_STACK_HOURS = float(os.environ.get("IDP_KEEP_FAILED_STACK_HOURS", "12"))
KEEP_FAILED_STACK_MAX_HOURS = 24.0

# Ceiling on stacks retained at once, whatever their TTL. The binding constraint
# is the role quota above, so this is the number that keeps a bad night (four
# failures in one day has happened) from consuming the headroom every other
# pipeline in the account needs. On reaching it a failing run tears down as it
# always did and says which markers held the slots.
MAX_RETAINED_STACKS = int(os.environ.get("IDP_MAX_RETAINED_STACKS", "6"))

# Retention is opt-OUT: every failing run keeps its stack unless this is set to
# a falsey value. Set IDP_KEEP_FAILED_STACK=0 to restore unconditional teardown.
KEEP_FAILED_STACK = os.environ.get(
    "IDP_KEEP_FAILED_STACK", "1"
).strip().lower() not in (
    "",
    "0",
    "false",
    "no",
    "off",
)

#: How long the parallel steps may run before the suite gives up on the ones
#: still running. A passing pool takes about half an hour, and a failing step
#: runs to its own verdict rather than stopping the others, so this bounds only a
#: wedged step: one whose commands are each inside DEFAULT_COMMAND_TIMEOUT but
#: which never returns. A Terraform run may cut it (suite_pool_deadline_seconds).
SUITE_POOL_DEADLINE_SECONDS = 75 * 60
#: The least a Terraform run's cut deadline may be: comfortably above a passing
#: pool, so a slow but healthy pool is not failed at it.
TERRAFORM_POOL_DEADLINE_FLOOR_SECONDS = 45 * 60
#: What the sequential steps after the pool are given when a Terraform run's
#: pool deadline is sized: Step 12's RBAC matrix plus Step 17's wait of up to 15
#: minutes for a GuardDuty verdict. An estimate, not a measurement.
SEQUENTIAL_STEPS_ALLOWANCE_SECONDS = 25 * 60

# Set when the parallel pool passes SUITE_POOL_DEADLINE_SECONDS: newly started
# commands abort immediately, and _kill_running_commands() terminates in-flight
# ones so abandoned test threads cannot keep mutating the stack during cleanup.
# A failing step does not set it; every step runs to its own verdict.
ABORT_TESTS = threading.Event()
_RUNNING_PROCS = set()
_RUNNING_PROCS_LOCK = threading.Lock()

# Per-thread opt-out of the suite's abort machinery (ABORT_TESTS). The APIGW
# hosting test runs on its OWN thread concurrently with the primary suite (to
# overlap the
# two ~30m stack deploys), but it operates on an independent stack — a primary-
# suite abort must NOT kill its in-flight deploy. Threads that set
# _thread_local.never_abort mark their run_command subprocesses non-abortable:
# they are neither registered in _RUNNING_PROCS nor refused when ABORT_TESTS is
# set, so the kill sweep can't touch them.
_thread_local = threading.local()


def _kill_proc_group(proc):
    """Best-effort SIGKILL of a subprocess's entire process group."""
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _kill_running_commands():
    """Kill the process groups of all in-flight run_command subprocesses."""
    with _RUNNING_PROCS_LOCK:
        procs = list(_RUNNING_PROCS)
    for proc in procs:
        _kill_proc_group(proc)


class _Tee:
    """A text stream that writes through to the real stream and to a transcript.

    Installed over `sys.stdout` and `sys.stderr` so the transcript holds the
    suite's whole output without any call site having to know about it. The
    write-through is what keeps the CodeBuild console log unchanged.

    The lock covers only the transcript. The underlying stream does its own
    locking, and holding one lock across both writes would mean a blocked
    console write could stall every test thread's logging.
    """

    def __init__(self, stream, sink):
        self._stream = stream
        self._sink = sink
        self._lock = threading.Lock()

    def write(self, data):
        try:
            with self._lock:
                self._sink.write(data)
        except Exception:  # noqa: BLE001 - diagnostics must never break output
            pass
        return self._stream.write(data)

    def flush(self):
        try:
            with self._lock:
                self._sink.flush()
        except Exception:  # noqa: BLE001
            pass
        self._stream.flush()

    # Delegated so the tee is substitutable for the stream it replaces. `rich`
    # and `subprocess` both ask about these, and a missing one surfaces as an
    # AttributeError from inside an unrelated library.
    def isatty(self):
        return self._stream.isatty()

    def fileno(self):
        return self._stream.fileno()

    def writable(self):
        return True

    @property
    def encoding(self):
        # `or` rather than a getattr default: a stream can carry the attribute
        # set to None, and a consumer that reads it expects a usable codec name.
        return getattr(self._stream, "encoding", None) or "utf-8"


def install_suite_transcript(path=SUITE_TRANSCRIPT_PATH):
    """Tee this process's stdout and stderr into `path`.

    Line-buffered on purpose: the failure analysis reads this file from inside
    the same process that is writing it, so a block-buffered transcript would be
    missing its most recent -- and most relevant -- lines at exactly the moment
    it is read.

    Best effort. A transcript that cannot be opened costs the analysis its
    preferred source and nothing else, since `fetch_full_build_log` still falls
    back to the CloudWatch stream.

    Args:
        path: Transcript file to create.

    Returns:
        The path on success, or None if the transcript could not be opened.
    """
    try:
        sink = open(path, "w", buffering=1, encoding="utf-8", errors="replace")  # noqa: SIM115
    except Exception as e:  # noqa: BLE001
        print(f"⚠️  Could not open suite transcript at {path}: {e}")
        return None
    sys.stdout = _Tee(sys.stdout, sink)
    sys.stderr = _Tee(sys.stderr, sink)
    print(f"📝 Suite transcript: {path}")
    return path


def run_command(cmd, check=True, timeout=DEFAULT_COMMAND_TIMEOUT, env=None):
    """Run shell command and return result

    Args:
        cmd: Command to run
        check: Raise exception if command fails
        timeout: Timeout in seconds (default: DEFAULT_COMMAND_TIMEOUT).
            With check=False a timeout returns a failed result instead of
            raising, so cleanup paths always continue.
        env: The command's whole environment, or None to inherit this
            process's. Credentials go here rather than into ``cmd``, which is
            printed.

    Commands run from test-pool threads (anything off the main thread) are
    abortable: when the parallel pool passes its deadline, in-flight ones are
    killed and new ones refuse to start, so abandoned test threads cannot keep
    mutating the stack while cleanup deletes it.
    """
    # Abortable = runs on a test-pool thread AND has not opted out. The APIGW
    # hosting thread opts out (never_abort) so the primary suite's deadline kill
    # sweep leaves its independent-stack deploy untouched.
    abortable = (
        threading.current_thread() is not threading.main_thread()
        and not getattr(_thread_local, "never_abort", False)
    )
    if abortable and ABORT_TESTS.is_set():
        raise Exception(f"Command aborted (test suite passed its deadline): {cmd}")
    print(f"Running: {cmd}")
    # start_new_session puts the shell and everything it spawns (idp-cli,
    # docker, sam) in its own process group so timeout/abort can kill the
    # whole tree, not just the shell.
    proc = subprocess.Popen(
        cmd,
        shell=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
        env=env,
    )  # nosec B602 nosemgrep: python.lang.security.audit.subprocess-shell-true.subprocess-shell-true - hardcoded commands, no user input
    if abortable:
        with _RUNNING_PROCS_LOCK:
            _RUNNING_PROCS.add(proc)
        # Close the race with the deadline kill sweep: if ABORT_TESTS was set
        # between the check above and registration, the sweep may have already
        # run and missed this proc — kill it ourselves.
        if ABORT_TESTS.is_set():
            _kill_proc_group(proc)
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        returncode = proc.returncode
    except subprocess.TimeoutExpired:
        _kill_proc_group(proc)
        # Bounded drain: a descendant that escaped the process group (its own
        # setsid) can hold the pipes open forever — losing partial output is
        # better than hanging the timeout path that guarantees progress.
        try:
            stdout, stderr = proc.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            stdout, stderr = "", ""
        returncode = -1
        msg = f"Command timed out after {timeout}s: {cmd}"
        print(msg)
        if check:
            raise Exception(msg)
        stderr = (stderr or "") + f"\n{msg}"
    finally:
        if abortable:
            with _RUNNING_PROCS_LOCK:
                _RUNNING_PROCS.discard(proc)
    result = subprocess.CompletedProcess(cmd, returncode, stdout, stderr)
    if result.stdout:
        print(result.stdout)
    if result.stderr:
        print(result.stderr, file=sys.stderr)
    if check and result.returncode != 0:
        print(f"Command failed with exit code {result.returncode}")
        raise Exception(f"Command failed: {cmd}")
    return result


def get_env_var(name, default=None):
    """Get environment variable with optional default"""
    value = os.environ.get(name, default)
    if value is None:
        raise Exception(f"Environment variable {name} is required")
    return value


def generate_stack_name():
    """Generate unique stack name with timestamp including seconds"""
    timestamp = datetime.now().strftime("%m%d-%H%M%S")  # Format: MMDD-HHMMSS
    return f"idp-{timestamp}"


# ---------------------------------------------------------------------------
# Step 0 startup sweeps: the shared outcome vocabulary
#
# Every `cleanup_stale_*` reaper in this module reaps resources leaked by PRIOR
# runs, and all six of them used to answer the same question the same wrong way.
# Each had a single top-level `except Exception` whose body was one `print`,
# returned no value, and was called from `main()` as a bare statement — so a run
# whose enumeration was refused considered ZERO targets, established nothing
# about the account, and ended green, indistinguishable from a run that
# enumerated and found nothing to reap. One `⚠️` line on an otherwise-green
# nightly is not read, which is why that went unnoticed for months (#1391).
#
# #1433 removed the shape from the bucket sweep. This is the same removal for
# the rest of the class (#1434).
#
# Three states, and the third is load-bearing:
#   * `[]`     — the sweep demonstrably ran: it enumerated its targets and
#                considered every one of them. "Nothing to reap" is this state.
#   * `[...]`  — it did not. Either the enumeration failed outright, or iteration
#                gave out part-way and the targets past that point were never
#                looked at. Partial is not clean.
#   * `None`   — the caller does not have the result. Distinct because folding it
#                into `[]` reproduces the defect one level up: a table that
#                reports a sweep fine because nothing told it otherwise.
#
# What is NOT a finding: one resource that would not delete. That is legitimately
# best effort — the loop names it, the rest are still reaped, the next run tries
# again — and one stuck resource must not cost a night's deploy.
#
# None of them raises, and that contract is deliberate rather than inherited:
# these are Step 0, so raising would abandon the deploy, the suite and the
# teardown before any of them produced a signal. The outcome reaches the verdict
# through `main()`'s consolidated status table instead of through control flow.
#
# The transient class is handled in the client rather than at the decision point:
# every sweep's clients carry `_THROTTLE_RETRY_CONFIG` (adaptive, 10 attempts),
# so `SlowDown`/`Throttling`/5xx is retried and what reaches a handler is a
# durable condition — a denied call, expired credentials, a region or account the
# role cannot read. That is the premise every fail-closed handler below decides
# on, and it is derived rather than asserted in prose: the per-client check in
# `tests/test_startup_sweep_outcomes.py` walks the call graph out from
# STARTUP_SWEEPS, asserts one case per client construction in that closure, and
# names any built without the config — so a new one added under a sweep fails
# there instead of making this paragraph false again (#1445). Read the count off
# that walk rather than from here: several clients were missing it when the check
# was written, including the retention-marker read and the ownership probe both
# the bucket and policy sweeps enumerate through, and a number in this comment
# would start going stale on the next client added.
#
# The retention-marker WRITE (`retain_failed_stack`) is covered by the same check
# through a stated root rather than a call edge, because the sweeps read what it
# writes: a throttle there tears down the stack a failed run asked to keep.
#
# That premise is what a handler may decide ON; it is not a licence to treat
# every unanswerable condition as the permissive answer. Where a call did not
# answer, the item is left alone and reported in its own counter — the age gates
# (`_listing_age_seconds`) and the retention-marker read (`_retention_markers`)
# both do this, and the second splits by WHICH call failed, since a marker whose
# body cannot be parsed is genuinely one nobody can understand while a marker
# whose read was refused says nothing either way (#1445).
# ---------------------------------------------------------------------------

#: Opens every Step 0 sweep finding, so the outcome is readable by something
#: other than a reader noticing an emoji in a six-figure-line build log.
#:
#: Spelled with no word from exemption_discovery.NAME_VOCABULARY — it is the
#: opposite of a carve-out, and a registry entry could say nothing useful
#: about it.
SWEEP_NOT_COMPLETED = "SWEEP NOT COMPLETED:"

#: The name #1433 gave this marker while the bucket sweep was the only one
#: returning an outcome. Kept so that change's assertions keep naming what they
#: were written against, now that every sweep shares the one marker.
STALE_BUCKET_SWEEP_FINDING = SWEEP_NOT_COMPLETED


def _sweep_finding(detail):
    """A Step 0 sweep's "I did not complete" outcome: printed, and returned."""
    finding = f"{SWEEP_NOT_COMPLETED} {detail}"
    print(f"❌ {finding}")
    return [finding]


#: One Step 0 sweep. `func` is its name in this module, `label` the label its row
#: carries in the consolidated status table, `fails_run` whether a sweep that did
#: not complete ends the run red, and `why` the reason for that one decision.
StartupSweep = namedtuple("StartupSweep", "func label fails_run why")

#: The Step 0 sweeps. `fails_run` is a judgement **per member** carrying its own
#: `why`, because the consequence of an inert sweep differs by an order of
#: magnitude across these and one reason covering all six would be false for at
#: least one of them. Read by `main()`, by `build_consolidated_summary` and by
#: the tests, so a sweep this module grows later is either wired into the verdict
#: or fails rather than passing quietly.
STARTUP_SWEEPS = (
    StartupSweep(
        func="cleanup_stale_bda_blueprints",
        label="Stale BDA blueprint sweep",
        fails_run=False,
        why=(
            "Reported in the table, not fatal. An inert sweep here leaves idp- "
            "Bedrock Data Automation blueprints and projects behind, and whether "
            "that reaches an account quota has not been measured here. Ending a "
            "night's run red on a consequence nobody has established would "
            "assert a severity this repository cannot support, so it gets the "
            "row — which is what #1391 was actually about, a log line nobody "
            "read — and not the exit code. Measuring a quota is what would flip "
            "this, in this one place. The decision survives this sweep's second "
            "finding source unchanged: when the account's stacks cannot be "
            "enumerated, every name is left in place (#1440), so what that costs "
            "is the same unmeasured leak the rest of this reason is about."
        ),
    ),
    StartupSweep(
        func="cleanup_stale_textract_insights",
        label="Stale Textract Insights sweep",
        fails_run=False,
        why=(
            "Reported in the table, not fatal. Step 18's own teardown deletes the "
            "project and blueprints it created, so this sweep only collects what a "
            "run that died before its teardown left, a project and a handful of "
            "blueprints per such run. Ending a night's deploy red over a listing "
            "that did not answer would cost every other signal the run gives for "
            "a leak that grows by one dead run at a time; the row makes a sweep "
            "that keeps not completing visible long before those reach the "
            "account's blueprint quota (#2809)."
        ),
    ),
    StartupSweep(
        func="cleanup_stale_apigw_test_vpcs",
        label="Stale apigw test VPC sweep",
        fails_run=True,
        why=(
            "Fatal. The ceiling is five VPCs per region and this sweep is the "
            "only thing that removes the historical `<run stack>-apigw-vpc` "
            "stacks left by the older harness that stood up a VPC per run, so "
            "an inert sweep walks the account into a "
            "bound that fails every VPC-requiring deploy — and VPC teardown has "
            "its own orphaned-ENI mode, so what it leaves gets harder to remove "
            "the longer it sits. The limit is stated in this reaper's own stuck- "
            "stack message, so the consequence is in the tree rather than "
            "assumed."
        ),
    ),
    StartupSweep(
        func="cleanup_stale_terraform_deployments",
        label="Dead-run Terraform deployment sweep",
        fails_run=True,
        why=(
            "Fatal, for the stack sweep's reason one level down. A Terraform "
            "deployment is not a CloudFormation stack, so nothing else in this "
            "list can delete it: the stack sweep sees only its label, and keeps "
            "every stack of a run whose state this sweep could not consider. An "
            "inert sweep therefore leaves a whole deployment standing — every "
            "Lambda, table, queue and role behind the label — until somebody "
            "destroys it by hand."
        ),
    ),
    StartupSweep(
        func="cleanup_stale_terraform_migrations",
        label="Dead-run Terraform-migration sweep",
        fails_run=True,
        why=(
            "Fatal, because a dead migration run leaves two deployments, and the "
            "old one is the separate upstream implementation, whose resources "
            "carry upstream's own names: no name-based sweep here recognises "
            "them, so the run's mirrored Terraform state is the only route to "
            "them. A failure here is bounded the way the Terraform sweep's is: "
            "counted beside the state, and abandoned to a note for a person once "
            "retrying stops being worth it, so one run cannot fail every build."
        ),
    ),
    StartupSweep(
        func="cleanup_stale_idp_stacks",
        label="Stale idp- stack sweep",
        fails_run=True,
        why=(
            "Fatal, and the most serious of the six. A leaked stack holds every "
            "resource inside it, so an inert sweep leaks buckets, tables, roles, "
            "log groups and ENIs transitively — one leaked run costs ~122 IAM "
            "roles against the account's RolesPerAccount quota, and this "
            "reaper's docstring records the time that accumulated far enough to "
            "fail every deploy in the account. Nothing else converges those: a "
            "run whose own teardown was interrupted is exactly the run that "
            "cannot clean up after itself."
        ),
    ),
    StartupSweep(
        func="cleanup_stale_idp_buckets",
        label="Stale idp- bucket sweep",
        fails_run=True,
        why=(
            "Fatal; the decision #1433 took and the reason this registry exists. "
            "This is the only thing that removes the test buckets CloudFormation "
            "cannot, because a non-empty bucket survives its own stack's "
            "deletion, so an inert sweep reaps nothing on every run and the cost "
            "accrues against an account nobody is watching."
        ),
    ),
    StartupSweep(
        func="cleanup_stale_idp_roles",
        label="Leaked idp- IAM role sweep",
        fails_run=True,
        why=(
            "Fatal, and it has to run BEFORE the policy sweep below rather than "
            "beside it. These roles are not a teardown failure: "
            "nested/bedrockkb declares two of them `DeletionPolicy: Retain` so "
            "that a customer's deployer need not hold `iam:DeleteRole` (#315), "
            "so CloudFormation leaks them BY DESIGN on every run and no stack "
            "owns them afterwards. They cost two quotas at once — "
            "RolesPerAccount, where exhaustion fails every deploy in the "
            "account and 2,019 were standing when this was written, and "
            "PoliciesPerAccount, because a retained role NAMES its run's "
            "boundary policy and DeletePolicy refuses while one does. That "
            "second one is the ordering: the policy sweep was selecting those "
            "policies correctly and reporting `Reaped 0/578` because IAM "
            "refused every delete, so an inert role sweep makes an inert policy "
            "sweep too."
        ),
    ),
    StartupSweep(
        func="cleanup_stale_idp_policies",
        label="Orphaned idp- IAM policy sweep",
        fails_run=True,
        why=(
            "Fatal, on terms `main()` has already settled for this same resource "
            "class: a leaked IAM pre-stack or managed policy fails the run when "
            "the teardown verification finds one, and an inert sweep is how the "
            "ones a PRIOR run leaked stay leaked. Both names it reaps outlive "
            "their run permanently — no stack owns either, so the stack sweep "
            "cannot see them and nothing else will ever take them."
        ),
    ),
    StartupSweep(
        func="cleanup_stale_idp_kms_keys",
        label="Dead-run retained KMS key sweep",
        fails_run=False,
        why=(
            "Reported in the table, not fatal. What an inert sweep costs is the "
            "monthly charge of each customer-managed key a dead run's stack "
            "retained (template.yaml keeps CustomerManagedEncryptionKey on a "
            "stack delete, #2235), accruing until somebody schedules them: money, "
            "and no deploy, quota or test that has been seen to fail on it. The "
            "teardown of a run's own stack already schedules its key and fails "
            "that run when it cannot, so this sweep catches only the keys of runs "
            "whose own teardown never got that far, and ending a night's run red "
            "over those would put a cost question on the verdict."
        ),
    ),
    StartupSweep(
        func="cleanup_stale_ci_diagnostics",
        label="CI diagnostics expiry",
        fails_run=False,
        why=(
            "Reported in the table, not fatal, and this is the member a blanket "
            "'a leak reaches a quota' reason would be wrong about. The cost of "
            "an inert expiry is S3 storage for evidence bundles past their "
            "30-day window and nothing else: no quota, no deploy, no test. "
            "Ending a run red over that is disproportionate, and a red mark whose "
            "cause is month-old diagnostics objects is how a reader learns to "
            "stop reading the verdict — the failure mode #1391 was."
        ),
    ),
    StartupSweep(
        func="cleanup_stale_lambda_enis",
        label="Recorded Lambda ENI sweep",
        fails_run=False,
        why=(
            "Reported in the table, not fatal. What an inert sweep leaves is the "
            "detached Lambda network interfaces earlier runs recorded (the "
            "weekly Terraform VPC run left one per subnet), each holding one "
            "private address in a subnet of the pipeline's persistent test VPC "
            "and a reference to its security group. That VPC "
            "is never deleted, so no delete is blocked by them; what they "
            "approach is the subnets' free addresses, about 187 in each of two "
            "/24 subnets on 2026-12-24, which a leak of one address per subnet a "
            "week takes years to reach. An interface that stays attached is "
            "named in this sweep's log on every run and is not a finding, like "
            "any one resource a Step 0 sweep cannot delete. Ending a run red "
            "over that slow leak would put it ahead of every signal the deploy "
            "and the suite give."
        ),
    ),
)


def _report_sweep_not_completed(func, findings):
    """Print, and return, the one-line reason a Step 0 sweep failed the run.

    The print is unconditional while the returned reason is a candidate: `main()`
    keeps the first reason it has, so a real deploy failure is never masked, but
    a sweep that did not complete says so in the log either way.

    The sweep is named from STARTUP_SWEEPS rather than passed in, so the reason a
    reader is sent after cannot drift from the row they will look at.
    """
    label = next((s.label for s in STARTUP_SWEEPS if s.func == func), func)
    reason = f"{label} did not complete: {'; '.join(findings)}"
    print(f"❌ {reason}")
    return reason


def _first_failure_reason(existing, candidate):
    """Keep the run's FIRST one-line root cause; a later one is a candidate only.

    A function rather than an inline `existing or candidate`, because this is the
    one decision in the verdict that a mutation sample could not kill: inverting
    it mis-attributes the 💥 line and the failure email without changing whether
    the run fails, so nothing short of running `main()` end to end notices. Named
    here, it is one site with a direct test instead of one per caller with none.
    """
    return existing or candidate


#: Stacks the Step 0 stack and bucket sweeps leave standing, the only two sweeps
#: that read this set. The stack sweep spares each one and its `-iam` pre-stack
#: (`_is_exempt_stack_or_pre_stack`); the bucket sweep spares every bucket named
#: for it (`_named_for_exempt_stack`). Every Step 0 sweep that selects by name
#: reaps only names carrying a run prefix (`_IDP_RUN_PREFIX_RE`), and no name
#: opening with a member's carries one, which test_startup_sweep_outcomes.py
#: computes for every member, so the run-prefix requirement already passes these
#: stacks and their buckets over. The two sweeps still ask the set first, as a
#: second line behind that requirement: they are the two that once selected by
#: a bare `idp-` prefix, and without the set a change to the run-prefix pattern
#: alone would reach a stack that outlives every run, updated in place rather
#: than created per run. Each sweep asks the set ahead of its age gate and of the
#: run-prefix protection it applies, so a name it spares is counted as not
#: examined, never reported as an item whose age could not be established
#: (#1445). The BDA, IAM-role, IAM-policy and KMS-key sweeps do not read the set:
#: each has always reaped only names carrying a run prefix.
#: Registered in scripts/tests/gate_exemptions.json.
SWEEP_EXEMPT_STACK_NAMES = frozenset({"idp-ux-nightly", "idp-loadprobe"})


def _named_for_exempt_stack(name: str) -> bool:
    """Whether `name` is named for a SWEEP_EXEMPT_STACK_NAMES stack: `<stack>-…`.

    The bucket sweep's match; the stack sweep's is
    `_is_exempt_stack_or_pre_stack`, and no other sweep reads the set. Every
    bucket the stack has is declared in `template.yaml`, the one template it
    deploys that declares any, and none is named there, so CloudFormation names
    each `<stack>-<LogicalId>-<suffix>`, lowercased; the `-iam` pre-stack
    declares no bucket. CloudFormation shortens such a name where it would run
    past S3's 63 characters, so it opens with the stack's name and a hyphen
    wherever it fits whole, and none is that name alone. The match is known to
    reach them only while the member has no capital letter and is short enough
    for every one of those names to fit, both of which
    test_startup_sweep_outcomes.py computes for every member over every bucket
    `template.yaml` declares. It stops at the hyphen because a bucket name
    cannot hold `_` and no bucket of that stack is named without a separator, so
    a wider match could only spare another stack's buckets: `idp-ux-nightly2`
    does not match.
    """
    return any(name.startswith(f"{stack}-") for stack in SWEEP_EXEMPT_STACK_NAMES)


def _is_exempt_stack_or_pre_stack(name: str) -> bool:
    """Whether `name` is a SWEEP_EXEMPT_STACK_NAMES stack or its `-iam` pre-stack.

    The stack sweep's match, two names where the bucket sweep's
    `_named_for_exempt_stack` takes every `<stack>-…`, and kept to those two on
    purpose. That sweep reaches it only for top-level stacks, having passed over
    every nested stack first, so the long-lived stack's nested stacks never
    depend on it. These two are the names counted as long-lived. Any other
    top-level stack named `<stack>-…` is a stack of its own, such as a throwaway
    somebody named after the long-lived stack, or a feature extension installed
    into it under the default stack name `<stack>-feature-<id>`. It carries no
    run prefix, so the stack sweep keeps it too, and counts it as not named for
    a test run rather than as the long-lived stack's.
    """
    return any(name in (stack, f"{stack}-iam") for stack in SWEEP_EXEMPT_STACK_NAMES)


def cleanup_stale_bda_blueprints():
    """Delete idp- BDA projects, blueprint versions and blueprints whose run is over.

    THREE enumerations, and any one failing leaves nothing that can be deleted
    safely, so each produces a finding: `list_blueprints` and
    `list_data_automation_projects` in one block, then, when a name those two
    returned carries a run prefix, the account's surviving stacks through
    `_live_idp_run_prefixes`. Returns the Step 0 sweep outcome described at
    STARTUP_SWEEPS: an empty list only if every listing it made answered and
    every idp- blueprint and project in them was considered. Never raises.

    A name is reaped only when it carries a run prefix (`_IDP_RUN_PREFIX_RE`, the
    leading `idp-MMDD-HHMMSS`) and no stack of that run survives in any status
    but `DELETE_COMPLETE` — the question the bucket, role and policy reapers ask,
    answered the way they answer it. It is asked of the run rather than of a
    stack because where the stack name ends inside a BDA name cannot be read off
    the name: a class's blueprint is `<stack>-<class>-<uuid8>`, a configuration
    version's project `<stack>-<version>` and its bootstrap blueprint
    `<project>-bootstrap-<uuid8>`, the BDA-as-OCR project
    `<stack>_OCR_StdOutput`, and a probe or transform deploy test names its stack
    `idp-MMDD-HHMMSS-<suffix>`. The run prefix is the part every one of those
    shares with the stack that created it. Every surviving status protects,
    because a stack mid-cleanup, rolling back, under review, failed, or retained
    for inspection still owns what it created, and a retained stack is kept
    precisely so that what it holds can be examined. A name with no run prefix
    is never reaped here: nothing ties it to a run whose end could be
    established.

    Three answers per run rather than two (#1440) — live, over, and unanswered —
    and only "over" deletes. "Unanswered" is the stack enumeration not
    completing: `_live_idp_run_prefixes` raises rather than returning the stacks
    it had read, since a partial set would read every run on a missing page as
    over. Then nothing is deleted and the sweep reports itself incomplete ONCE,
    however many names it listed, counting the ones that carry a run prefix,
    which are the names the enumeration was to decide. At most one paginated
    call per sweep, rather than a question per name, also keeps the sweep's own
    requests from causing the throttling it would then have to report. None is
    made for a listing in which no name carries a run prefix: nothing in it can
    be deleted, so it is considered whole without the stacks, and a stack
    enumeration that would have failed cannot report the sweep incomplete over
    names it never deletes.

    The BDA listings are read BEFORE the stacks, and with no age gate that order
    is what keeps a starting run safe. A BDA resource is created by a stack that
    already exists, so a stack enumeration taken after the listing sees the
    owner of everything the listing returned, while that owner is up. Read the
    other way round, a run whose stack and first resources both appeared
    between the two reads would be listed and not protected.

    The run-prefix rule alone keeps a SWEEP_EXEMPT_STACK_NAMES stack's
    blueprints and projects, so this sweep does not read that set, any more than
    the IAM-role and IAM-policy sweeps do. A member's name carries no run
    prefix, and neither does any name that opens with it, which
    `test_startup_sweep_outcomes.py` computes for every member; the summary line
    counts those names among the ones with no run prefix. Such a stack names its
    BDA-as-OCR project after itself in every commercial-partition deploy, so
    while one stands this sweep's listing is never empty, and when it lists
    nothing else, the stacks are not read at all.

    One blueprint or project that would not delete stays best effort and is NOT a
    finding — the loops below name it and the next run takes it.
    """
    print("🧹 Cleaning up stale BDA blueprints...")

    # Enumeration, in its own block: everything below is about the blueprints and
    # projects these two listings returned, so a failure here means there is no
    # sweep to report on.
    try:
        bda_client = boto3.client(
            "bedrock-data-automation", config=_THROTTLE_RETRY_CONFIG
        )

        # Collect all idp- blueprints and projects
        paginator = bda_client.get_paginator("list_blueprints")
        blueprints = []
        for page in paginator.paginate(blueprintStageFilter="LIVE"):
            for bp in page.get("blueprints", []):
                name = bp.get("blueprintName", "")
                arn = bp.get("blueprintArn", "")
                if name.startswith("idp-") and "aws:blueprint" not in arn:
                    blueprints.append((name, arn))

        projects = []
        for p in bda_client.list_data_automation_projects().get("projects", []):
            name = p.get("projectName", "")
            arn = p.get("projectArn", "")
            if name.startswith("idp-"):
                projects.append((name, arn))
    except Exception as e:  # noqa: BLE001
        return _sweep_finding(
            "could not enumerate the account's BDA blueprints and projects, so 0 "
            "of an unknown number of stale idp- ones were considered and none "
            f"was deleted: {e}"
        )

    if not blueprints and not projects:
        print("✅ No stale BDA resources found")
        return []

    prefixed = [n for n, _ in blueprints + projects if _IDP_RUN_PREFIX_RE.match(n)]
    try:
        live_runs = _live_idp_run_prefixes() if prefixed else set()
    except Exception as e:  # noqa: BLE001
        return _sweep_finding(
            "could not enumerate the account's surviving CloudFormation stacks "
            f"({_aws_error_code(e) or type(e).__name__}), so none of the "
            f"{len(prefixed)} idp- blueprint(s) and project(s) it listed with a "
            "run prefix could be established as left over from a run that is "
            f"over, and none was deleted: {e}"
        )

    try:

        def _is_stale(name):
            """Stale only where the name's run prefix has no surviving stack.

            Where a listed name carries a run prefix, the set is the one
            `_live_idp_run_prefixes` read in full, so a run missing from it is
            one the enumeration established is over, rather than one it failed
            to read. A name with no run prefix is never stale.
            """
            match = _IDP_RUN_PREFIX_RE.match(name)
            return match is not None and match.group(1) not in live_runs

        # Step 1: Delete projects first (blueprints are referenced by projects)
        deleted_projects = 0
        for name, arn in projects:
            if _is_stale(name):
                try:
                    bda_client.delete_data_automation_project(projectArn=arn)
                    deleted_projects += 1
                except Exception as e:
                    print(f"  ⚠️ Failed to delete project {name}: {e}")
                    time.sleep(1)

        if deleted_projects:
            time.sleep(5)

        # Step 2: Delete blueprint versions then base blueprints
        deleted_bps = 0
        for name, arn in blueprints:
            if _is_stale(name):
                try:
                    try:
                        bda_client.delete_blueprint(
                            blueprintArn=arn, blueprintVersion="1"
                        )
                    except Exception:
                        pass
                    time.sleep(0.3)
                    bda_client.delete_blueprint(blueprintArn=arn)
                    deleted_bps += 1
                except Exception as e:
                    print(f"  ⚠️ Failed to delete blueprint {name}: {e}")
                    time.sleep(0.5)

        matches = [_IDP_RUN_PREFIX_RE.match(name) for name, _ in blueprints + projects]
        kept = [m.group(1) for m in matches if m and m.group(1) in live_runs]
        unprefixed = matches.count(None)
        print(
            f"✅ Cleaned up {deleted_projects} project(s), {deleted_bps} blueprint(s) "
            f"(skipped {len(kept)} name(s) of {len(set(kept))} live run(s), "
            f"{unprefixed} name(s) with no run prefix)"
        )
        return []
    except Exception as e:  # noqa: BLE001
        # Not a per-resource delete failure — those are caught in the loops above
        # and never arrive here. This is the selection or iteration itself giving
        # out, which leaves everything after it unconsidered.
        return _sweep_finding(
            "the BDA sweep gave out part-way through the blueprints and projects "
            f"it listed, so an unknown number were never considered: {e}"
        )


#: The most versions the harness tries to delete of one Textract Insights
#: blueprint before deleting the blueprint itself. A blueprint the suite creates
#: has one version (the sync versions each blueprint once and pins that version in
#: its project); the bound only stops a service that keeps answering a versioned
#: delete without ``ResourceNotFoundException`` from looping forever.
_TEXTRACT_BLUEPRINT_VERSION_LIMIT = 10


def _textract_insights_absence(exc):
    """Why Textract Insights is not there to sweep, or None when it is.

    The two answers `textract_insights_unavailable` reads as "this Region or
    account has no Textract Insights": no endpoint, or the service's own refusal
    of an account outside its access list. Where either holds, nothing can have
    been created here, so a sweep has nothing to do. Every other error is a
    listing that did not answer.
    """
    from botocore.exceptions import EndpointConnectionError

    if isinstance(exc, EndpointConnectionError):
        return f"no Amazon Textract Insights endpoint here ({exc})"
    message = (getattr(exc, "response", None) or {}).get("Error", {}).get(
        "Message"
    ) or ""
    if (
        _aws_error_code(exc) == "AccessDeniedException"
        and _TEXTRACT_INSIGHTS_NOT_ALLOWLISTED in message
    ):
        return f"this account has no Amazon Textract Insights access here: {message}"
    return None


def _textract_insights_listing(call, key, name_field, arn_field, **kwargs):
    """Every `(name, arn)` a paginated Textract Insights list call returns.

    Followed by `NextToken` by hand: the client has no paginator for these
    operations. Raises whatever the call raises, so a listing that gave out
    part-way is never mistaken for a complete one.
    """
    found = []
    token = None
    while True:
        args = dict(kwargs, MaxResults=100)
        if token:
            args["NextToken"] = token
        page = call(**args)
        for item in page.get(key, []) or []:
            found.append((item.get(name_field, "") or "", item.get(arn_field, "")))
        token = page.get("NextToken")
        if not token:
            return found


def _delete_textract_insights_blueprint(client, arn):
    """Delete a Textract Insights blueprint's versions, then the blueprint.

    Textract refuses to delete a blueprint while a version of it exists, so the
    versions go first, from 1 upwards until the service answers
    ``ResourceNotFoundException``. Returns ``(True, "")`` once the blueprint
    itself is gone, or ``(False, detail)``; never raises, because every caller is
    best-effort teardown.
    """
    for version in range(1, _TEXTRACT_BLUEPRINT_VERSION_LIMIT + 1):
        try:
            client.delete_blueprint(BlueprintArn=arn, BlueprintVersion=str(version))
        except Exception as e:  # noqa: BLE001 - the base delete below decides
            if _aws_error_code(e) != "ResourceNotFoundException":
                print(f"  ⚠️ could not delete version {version} of {arn}: {e}")
            break
    try:
        client.delete_blueprint(BlueprintArn=arn)
    except Exception as e:  # noqa: BLE001 - reported to the caller
        if _aws_error_code(e) == "ResourceNotFoundException":
            return True, ""
        return False, str(e)
    return True, ""


def cleanup_stale_textract_insights():
    """Delete idp- Textract Insights projects and blueprints whose run is over.

    The Textract Insights counterpart of `cleanup_stale_bda_blueprints`, and it
    decides the same way: a name is reaped only when it carries a run prefix
    (`_IDP_RUN_PREFIX_RE`) and no stack of that run survives in any status but
    `DELETE_COMPLETE`, read once through `_live_idp_run_prefixes` and only when a
    listed name carries a run prefix. Step 18 names its project
    `<stack>-test-textract-insights` and each class's blueprint
    `<stack>-<class>-<hash>`, the stack's Textract Insights OCR project is
    `<stack>-ocr`, and a CI stack is named `idp-MMDD-HHMMSS[-suffix]`, so each of
    those opens with its run's prefix. A CloudFormation stack delete removes none
    of them (#2809); `idp-cli delete --wait` removes the projects the stack's
    configuration table records and their blueprints (#2978), but only when that
    delete is waited for and succeeds, and the blueprints count against an account
    quota that, once full, refuses every new blueprint.

    Listings first, stacks second, for the BDA sweep's reason: a project or
    blueprint is created by a stack that already exists, so a stack listing taken
    after it sees the owner of everything it returned.

    A Region or account without Textract Insights holds nothing this could have
    created, so its refusal is the quiet path rather than a finding. Returns the
    Step 0 sweep outcome described at STARTUP_SWEEPS and never raises. Projects
    go before blueprints, because a project holds a version of each blueprint it
    uses; one that will not delete stays best effort and is NOT a finding.
    """
    print("🧹 Cleaning up stale Textract Insights projects and blueprints...")

    try:
        client = boto3.client("textract", config=_THROTTLE_RETRY_CONFIG)
        if not hasattr(client, "list_projects"):
            print(
                "⏭️  this botocore has no Amazon Textract Insights operations, so "
                "no run on it can have created any to sweep"
            )
            return []
        try:
            projects = _textract_insights_listing(
                client.list_projects, "Projects", "ProjectName", "ProjectArn"
            )
        except Exception as e:  # noqa: BLE001 - absence is decided below
            absent = _textract_insights_absence(e)
            if absent is None:
                raise
            print(f"⏭️  Nothing to sweep: {absent}")
            return []
        blueprints = _textract_insights_listing(
            client.list_blueprints,
            "Blueprints",
            "BlueprintName",
            "BlueprintArn",
            ResourceOwner="ACCOUNT",
        )
    except Exception as e:  # noqa: BLE001
        return _sweep_finding(
            "could not enumerate the account's Textract Insights projects and "
            "blueprints, so 0 of an unknown number of stale idp- ones were "
            f"considered and none was deleted: {e}"
        )

    projects = [(n, a) for n, a in projects if n.startswith("idp-")]
    blueprints = [(n, a) for n, a in blueprints if n.startswith("idp-")]
    if not projects and not blueprints:
        print("✅ No stale Textract Insights resources found")
        return []

    prefixed = [n for n, _ in projects + blueprints if _IDP_RUN_PREFIX_RE.match(n)]
    try:
        live_runs = _live_idp_run_prefixes() if prefixed else set()
    except Exception as e:  # noqa: BLE001
        return _sweep_finding(
            "could not enumerate the account's surviving CloudFormation stacks "
            f"({_aws_error_code(e) or type(e).__name__}), so none of the "
            f"{len(prefixed)} idp- Textract Insights project(s) and blueprint(s) "
            "it listed with a run prefix could be established as left over from "
            f"a run that is over, and none was deleted: {e}"
        )

    try:

        def _is_stale(name):
            match = _IDP_RUN_PREFIX_RE.match(name)
            return match is not None and match.group(1) not in live_runs

        deleted_projects = 0
        for name, arn in projects:
            if _is_stale(name):
                try:
                    client.delete_project(ProjectArn=arn)
                    deleted_projects += 1
                except Exception as e:  # noqa: BLE001 - best effort per item
                    print(f"  ⚠️ Failed to delete Textract Insights project {name}: {e}")

        if deleted_projects:
            time.sleep(5)

        deleted_bps = 0
        for name, arn in blueprints:
            if _is_stale(name):
                ok, detail = _delete_textract_insights_blueprint(client, arn)
                if ok:
                    deleted_bps += 1
                else:
                    print(
                        f"  ⚠️ Failed to delete Textract Insights blueprint {name}: "
                        f"{detail}"
                    )

        matches = [_IDP_RUN_PREFIX_RE.match(n) for n, _ in projects + blueprints]
        kept = [m.group(1) for m in matches if m and m.group(1) in live_runs]
        print(
            f"✅ Cleaned up {deleted_projects} Textract Insights project(s), "
            f"{deleted_bps} blueprint(s) (skipped {len(kept)} name(s) of "
            f"{len(set(kept))} live run(s), {matches.count(None)} name(s) with no "
            "run prefix)"
        )
        return []
    except Exception as e:  # noqa: BLE001
        return _sweep_finding(
            "the Textract Insights sweep gave out part-way through the projects "
            f"and blueprints it listed, so an unknown number were never "
            f"considered: {e}"
        )


def delete_textract_insights_project(stack_name, config_version):
    """Delete the Textract Insights project a config version synced, and its blueprints.

    `idp-cli config-sync-blueprints` names the project
    `<stack>-<config_version>` and pins one version of each class's blueprint in
    it. A CloudFormation stack delete removes neither (#2809), and
    `idp-cli delete --wait` does so only when that delete is waited for and
    succeeds (#2978), so Step 18 calls this from its own teardown: the project first, since it holds a
    version of each blueprint, then every blueprint it pinned. Best effort and
    never raises; what it misses is the Step 0 sweep's on a later run. Returns the
    number of blueprints deleted, or None when there was no such project or the
    project could not be listed or deleted.
    """
    project_name = f"{stack_name}-{config_version}"
    try:
        client = boto3.client("textract", config=_THROTTLE_RETRY_CONFIG)
        listed = _textract_insights_listing(
            client.list_projects, "Projects", "ProjectName", "ProjectArn"
        )
        arns = [arn for name, arn in listed if name == project_name]
        if not arns:
            print(f"  ⏭️  no Textract Insights project {project_name} to delete")
            return None
        pinned = []
        for arn in arns:
            custom = client.get_project(ProjectArn=arn).get("CustomConfiguration")
            pinned += [
                bp["BlueprintArn"]
                for bp in (custom or {}).get("Blueprints") or []
                if bp.get("BlueprintArn")
            ]
            client.delete_project(ProjectArn=arn)
            print(f"  ✓ deleted Textract Insights project {project_name}")
    except Exception as e:  # noqa: BLE001 - best-effort teardown
        print(f"  ⚠️  could not delete Textract Insights project {project_name}: {e}")
        return None
    deleted = 0
    for arn in dict.fromkeys(pinned):
        ok, detail = _delete_textract_insights_blueprint(client, arn)
        if ok:
            deleted += 1
        else:
            print(f"  ⚠️  could not delete Textract Insights blueprint {arn}: {detail}")
    print(f"  ✓ deleted {deleted}/{len(set(pinned))} Textract Insights blueprint(s)")
    return deleted


#: The module source `idp-cli publish --terraform` prints: an HTTPS S3 URL ending
#: in the versioned module zip (`<prefix>/<version>/terraform/idp-terraform-<version>.zip`).
_TERRAFORM_MODULE_URL_PATTERN = (
    r"https://s3\.\S+?/terraform/idp-terraform-[^\s/]+?\.zip"
)


#: The heading `print_deployment_urls` prints above the main module's URL.
_TERRAFORM_MAIN_MODULE_HEADING = "🧱 Terraform module source:"


def build_publish_command(bucket_basename, prefix, region, iac=None):
    """`idp-cli publish`, with `--terraform` on a Terraform run so the same build
    also translates and uploads the module the deploy will use.

    The dockerfile-recipe images (the decision-model decider and the Test Set
    Generator's container) are left out: no CI suite deploys the extensions that use
    them, and from this x86_64 runner the publish would otherwise build the decider
    in an AWS CodeBuild arm64 build in the CI account on every pipeline (about 8
    minutes and 2.7 GB). The project's release does build them
    (scripts/aws-release.sh); only CI leaves them out.

    The third-party sources step is left out too (`--no-third-party-sources`):
    this is a developer publish, no CI suite reads `sources/`, and fetching them
    would make every deploy depend on their upstreams being reachable. The release
    publishes them."""
    cmd = (
        "IDP_SKIP_DOCKERFILE_IMAGES=1 "
        f"idp-cli publish --source-dir . --bucket-basename {bucket_basename} "
        f"--prefix {prefix} --region {region} --no-third-party-sources"
    )
    if (iac or IAC_CLOUDFORMATION) == IAC_TERRAFORM:
        cmd += " --terraform"
    return cmd


def parse_publish_output(stdout, iac=None):
    """{"template_url", "terraform_module_url"} from `idp-cli publish` output.

    Raises when the template URL is missing, and on a Terraform run when the
    module URL is: a Terraform deploy without one would fall back to the latest
    PUBLISHED module, which is not the code under test.
    """
    # Remove line breaks that might split the URL in terminal output
    clean_stdout = (stdout or "").replace("\n", "").replace("\r", "")
    template_url_match = re.search(r"https://s3\..*?idp-main\.yaml", clean_stdout)
    if not template_url_match:
        raise Exception("Failed to extract template URL from publish output")
    artifacts = {
        "template_url": template_url_match.group(0),
        "terraform_module_url": None,
    }
    if (iac or IAC_CLOUDFORMATION) == IAC_TERRAFORM:
        # The URL on the line after the MAIN module's heading. A publish that also
        # built the headless or GovCloud module prints those under headings of
        # their own ("Terraform <variant> module source:"), and their zips match
        # the same pattern, so the first matching URL is not necessarily it.
        lines = (stdout or "").splitlines()
        module_match = None
        for index, line in enumerate(lines):
            if line.strip().endswith(_TERRAFORM_MAIN_MODULE_HEADING):
                following = next((n for n in lines[index + 1 :] if n.strip()), "")
                module_match = re.search(_TERRAFORM_MODULE_URL_PATTERN, following)
                break
        if not module_match:
            raise Exception(
                "Failed to extract the Terraform module URL from publish output"
            )
        artifacts["terraform_module_url"] = module_match.group(0)
    return artifacts


def ci_account_id(environ: dict | None = None) -> str:
    """The CI account: IDP_ACCOUNT_ID, defaulting to the shared CI account."""
    env = os.environ if environ is None else environ
    return env.get("IDP_ACCOUNT_ID", "020432867916")


def seed_previous_terraform_pointer(bucket, prefix, region, source):
    """Name ``source`` as the latest Terraform module under ``prefix``, before
    the publish that writes this build's module there.

    `idp-cli publish --terraform` translates against the module the prefix's
    latest pointer names, and writes ``moved`` blocks for every address that
    changed since it (``previous_release_module`` in the SDK). A release
    publish finds the previous release there. A CI prefix is new on every
    build, so without this its publish finds no pointer and translates with no
    previous module, and an upgrade from ``source`` plans to destroy and create
    every resource whose address changed instead of moving it. Inline role
    policies are where that does damage: 0.6.16 labelled them by position and
    later modules by name, and destroying an old address deletes the policy the
    new address has just written, because an inline policy is identified by its
    role and its name.

    ``source`` is :func:`resolve_terraform_upgrade_from`'s result. The publish
    overwrites the pointer with this build's module afterwards.
    """
    from idp_sdk._core import terraform_deploy as tf  # noqa: TID251

    key = tf.pointer_key(prefix)
    body = tf.build_pointer(source["version"], source["module_url"], source["sha256"])
    boto3.client("s3", region_name=region).put_object(
        Bucket=bucket,
        Key=key,
        Body=(json.dumps(body, indent=2) + "\n").encode(),
        ContentType="application/json",
    )
    print(
        f"🧱 Terraform module translated against release {source['version']} "
        f"(s3://{bucket}/{key} names it until this build's module replaces it)"
    )


def publish_artifacts(iac=None, previous_terraform=None):
    """Run `idp-cli publish` and return what it uploaded (parse_publish_output).

    ``previous_terraform`` (a :func:`resolve_terraform_upgrade_from` result) is
    the release the Terraform module is translated against; see
    :func:`seed_previous_terraform_pointer`."""
    print("📦 Publishing templates to S3...")

    # Get AWS account ID and region
    account_id = ci_account_id()
    region = get_env_var("AWS_DEFAULT_REGION", "us-east-1")

    # Generate bucket name and prefix
    bucket_basename = f"genaiic-sdlc-sourcecode-{account_id}"
    prefix = f"codebuild-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    if previous_terraform:
        seed_previous_terraform_pointer(
            f"{bucket_basename}-{region}", prefix, region, previous_terraform
        )

    # Run idp-cli publish — cold-cache Docker/UI builds can run long
    cmd = build_publish_command(bucket_basename, prefix, region, iac)
    result = run_command(cmd, timeout=3 * 3600)

    try:
        artifacts = parse_publish_output(result.stdout, iac)
    except Exception as e:
        print(f"❌ {e}")
        raise
    print(f"✅ Template published: {artifacts['template_url']}")
    if artifacts["terraform_module_url"]:
        print(f"✅ Terraform module published: {artifacts['terraform_module_url']}")
    return artifacts


def publish_templates():
    """Run publish.py to build and upload templates to S3; the template URL."""
    return publish_artifacts()["template_url"]


def validate_headless_template(main_template_url):
    """Validate the `--headless` template variant through real CloudFormation.

    WHY THIS EXISTS. Nothing in CI has ever exercised the `--headless` template
    transform. The deployment-variant probes all deploy the STANDARD template
    with different parameters (see the Probe list; `jobsapi` was once called
    "headless" but tests the EnableJobsApi *parameter*, not the transform), and
    the transform's only other coverage is offline unit tests. That gap shipped a
    template CloudFormation rejects outright: the `SuppressAdminInvite` condition
    referenced the `AdminEmail` parameter that headless removes, so for six weeks
    EVERY headless deploy failed at validation with

        Template format error: Unresolved dependencies [AdminEmail].
        Cannot reference resources in the Conditions block of the template

    before creating a single resource. `publish --headless` does run exactly this
    check — but no CI job invokes it.

    WHY IT IS CHEAP. It reuses the PACKAGED template the publish step just built
    (`.aws-sam/idp-main.yaml`), so there is no second SAM build: one S3 put plus
    one ValidateTemplate call. Validating the packaged template also closes the
    gap the offline unit tests cannot — they transform the *source*
    `template.yaml`, which differs from the packaged artifact (SAM expansion,
    nested-stack URLs).

    Deliberately does NOT deploy a headless stack. This proves the template is
    well-formed and every reference resolves; it does not prove a headless stack
    stands up. That would need its own ~1h probe.

    Returns (ok: bool, detail: str) and never raises — a failure here must be
    reported in the verdict, not crash the harness before the primary suite runs.
    """
    from urllib.parse import urlparse

    print("🔎 Validating the --headless template variant...")

    packaged = os.path.join(".aws-sam", "idp-main.yaml")
    if not os.path.exists(packaged):
        return False, f"packaged template not found at {packaged}"

    # Derive bucket/prefix/region from the published main-template URL
    # (https://s3.<region>.amazonaws.com/<bucket>/<prefix>/idp-main.yaml) so this
    # lands beside it rather than recomputing the timestamped prefix.
    parsed = urlparse(main_template_url)
    host_parts = parsed.netloc.split(".")
    region = (
        host_parts[1]
        if len(host_parts) > 2
        else get_env_var("AWS_DEFAULT_REGION", "us-east-1")
    )
    path_parts = [p for p in parsed.path.split("/") if p]
    if len(path_parts) < 2:
        return False, f"could not parse bucket/prefix from {main_template_url}"
    bucket, key_prefix = path_parts[0], "/".join(path_parts[1:-1])

    out_path = os.path.join(".aws-sam", "idp-headless.yaml")
    try:
        from idp_sdk import IDPClient

        result = IDPClient().publish.transform_template_headless(packaged, out_path)
        if not result.success:
            return False, f"headless transform reported failure: {result.error}"
    except Exception as e:  # noqa: BLE001
        return False, f"headless transform raised: {e}"

    key = f"{key_prefix}/idp-headless.yaml" if key_prefix else "idp-headless.yaml"
    url = f"https://s3.{region}.amazonaws.com/{bucket}/{key}"
    try:
        boto3.client("s3", region_name=region).upload_file(
            out_path, bucket, key, ExtraArgs={"ContentType": "text/yaml"}
        )
        boto3.client("cloudformation", region_name=region).validate_template(
            TemplateURL=url
        )
    except Exception as e:  # noqa: BLE001
        return False, f"{e}"

    print(f"✅ Headless template validated: {url}")
    return True, url


# boto3's default retry mode is "legacy" (max ~4 attempts, no adaptive
# rate-limiting). When the primary suite + N probes each create their IAM stack
# at once, the account-wide (low, non-adjustable) IAM mutating-call rate is
# exceeded and iam:CreatePolicy fails with "Throttling: Rate exceeded (reached
# max retries: 4)" — killing the whole probe at Step 0, BEFORE any deploy (so
# the CFN transient-race retry can't help). "adaptive" mode adds client-side
# rate-limiting + more attempts to ride through the throttle. Launch stagger
# reduces the burst; this rides out what stagger doesn't fully eliminate.
_THROTTLE_RETRY_CONFIG = _BotoConfig(retries={"max_attempts": 10, "mode": "adaptive"})

#: Error codes `_retry_transient_aws_call` treats as "try again later". Any reply
#: with an HTTP status of 500 or above counts too, whatever its code. Everything
#: else (AccessDenied, NoSuchEntity, EntityAlreadyExists, a validation error) is
#: an answer that waiting will not change, so it is raised at once.
_TRANSIENT_AWS_ERROR_CODES = frozenset(
    {
        "Throttling",
        "ThrottlingException",
        "TooManyRequestsException",
        "RequestLimitExceeded",
        "ServiceUnavailable",
        "ServiceUnavailableException",
        "InternalFailure",
        "InternalError",
    }
)
_TRANSIENT_RETRY_ATTEMPTS = 8
_TRANSIENT_RETRY_BASE_DELAY = 1.0
_TRANSIENT_RETRY_MAX_DELAY = 30.0


def _is_transient_aws_error(exc: BaseException) -> bool:
    """Whether a boto error is a throttle or a server-side fault."""
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return False
    if (response.get("Error") or {}).get("Code") in _TRANSIENT_AWS_ERROR_CODES:
        return True
    status = (response.get("ResponseMetadata") or {}).get("HTTPStatusCode")
    return isinstance(status, int) and status >= 500


def _retry_transient_aws_call(fn, *, attempts=_TRANSIENT_RETRY_ATTEMPTS):
    """Call ``fn()``, retrying a throttle or 5xx with capped, jittered backoff.

    A second line behind `_THROTTLE_RETRY_CONFIG`: the client's own adaptive
    retries are already spent by the time an error reaches here. That is what
    happened to the pipeline-hooks step's AttachRolePolicy ("reached max retries:
    10") while other runs' teardowns held the account-wide IAM mutating-call rate.
    The backoff is exponential from 1s, capped at 30s, with equal jitter so that
    concurrent callers spread out; `attempts` bounds the total. A non-transient
    error, and a transient one on the last attempt, is raised unchanged.

    `terraform_migration_test.retry_throttled` is the sibling for that driver's
    sweep: throttles only, no jitter, no 5xx. It is not imported here because
    that module is a separate driver, and its narrower code set would leave the
    5xx answers this harness sees unretried.
    """
    rng = secrets.SystemRandom()
    for attempt in range(attempts):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - re-raised unless transient
            if attempt == attempts - 1 or not _is_transient_aws_error(exc):
                raise
            cap = min(
                _TRANSIENT_RETRY_MAX_DELAY, _TRANSIENT_RETRY_BASE_DELAY * 2**attempt
            )
            delay = cap / 2 + rng.uniform(0, cap / 2)
            print(
                f"    transient AWS error (attempt {attempt + 1}/{attempts}), "
                f"retrying in {delay:.1f}s: {exc}"
            )
            time.sleep(delay)
    raise AssertionError("unreachable")  # pragma: no cover - loop always returns


# The service-role template requires the IDP stack name to start with this
# prefix: CloudFormation derives generated role names from the stack name, and
# the role may only create/re-permission roles matching `<prefix>*`. Every stack
# name this module builds comes from generate_stack_name(), which starts "idp-".
MANAGED_STACK_NAME_PREFIX = "idp"

# One account-wide boundary policy shared by every probe / transform deploy test,
# never deleted. The primary suite gets its own per-stack policy instead (see
# create_iam_resources) because test_step13_permission_boundaries asserts against
# the boundary that stack actually deployed with.
SHARED_BOUNDARY_POLICY_NAME = "idp-cicd-shared-PermissionsBoundary"
#: The region the nightly, the probe run and every button press build in. Same
#: value as integration_test_deployment.PRIMARY_CI_REGION.
PRIMARY_CI_REGION = "us-east-1"
#: Every region holding CI infrastructure: PRIMARY_CI_REGION plus
#: integration_test_deployment.REGION_RUN_REGIONS, which
#: test_weekly_region_runs.py keeps in step with this. The startup sweeps reap
#: GLOBAL IAM roles and policies whose run has no stack left, so they must look
#: for that stack in every region a run can be in, not only the build's own.
CI_INFRA_REGIONS = ("us-east-1", "eu-central-1", "ca-central-1")


def ci_region(environ: dict | None = None) -> str:
    """The region this build runs in. CodeBuild sets both variables."""
    env = os.environ if environ is None else environ
    return env.get("AWS_REGION") or env.get("AWS_DEFAULT_REGION") or PRIMARY_CI_REGION


def _region_type(environ: dict | None = None) -> str | None:
    """``eu`` or ``ca`` for a build the model swap covers, else None."""
    region = ci_region(environ)
    if region.startswith("eu-"):
        return "eu"
    if region.startswith("ca-"):
        return "ca"
    return None


def _model_swapper():
    """The product's own `swap_model_ids`, from the UpdateConfiguration Lambda.

    Loaded from source rather than copied, so the harness swaps a config exactly
    as a stack deploy swaps its shipped defaults.
    """
    return _update_configuration_module().swap_model_ids


def regional_config_file(config_path: str, environ: dict | None = None) -> str:
    """`config_path`, or a copy with its model ids swapped for an EU or CA build.

    A stack deployed outside the US has its shipped defaults swapped to models its
    region can call, but a configuration uploaded afterwards is stored as written,
    which the product documents (docs/eu-region-model-support.md). A suite config
    naming `us.` models would then fail on its first Bedrock call in eu-central-1,
    and on the ones ca-central-1 cannot call. Uploading the swapped copy is what a
    user in that region would do. In PRIMARY_CI_REGION, and any other region the
    swap does not cover, the path comes back unchanged.

    It swaps and does not filter: an id the region cannot call that has no swap
    row (in CA_UNAVAILABLE_MODELS without a CA_MODEL_MAPPINGS entry) is uploaded
    as written and fails at its first call, and swap_model_ids rewrites ids held
    as mapping values, not list items. test_weekly_region_runs.py asserts no
    config the suite uploads names an unavailable id after the swap. One swapped
    copy is written per config contents and region, and reused.
    """
    import yaml

    region = ci_region(environ)
    region_type = _region_type(environ)
    if region_type is None:
        return config_path
    with open(config_path, "rb") as f:
        raw = f.read()
    # Keyed on the contents, not the path: the harness rewrites some of the
    # files it uploads (the hook configs in /tmp) between uploads.
    key = (hashlib.sha256(raw).hexdigest(), region_type)
    cached = _REGIONAL_CONFIGS.get(key)
    if cached is not None and os.path.exists(cached):
        return cached
    config = yaml.safe_load(raw)
    swapped = _model_swapper()(config, region_type)
    if swapped == config:
        return config_path
    fd, out_path = tempfile.mkstemp(
        prefix=f"citest-{region_type}-",
        suffix=".yaml",
        dir="/tmp",  # nosec B108
    )
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        yaml.safe_dump(swapped, f, sort_keys=False)
    print(f"🌍 Swapped model ids in {config_path} for {region} → {out_path}")
    _REGIONAL_CONFIGS[key] = out_path
    return out_path


#: (sha256 of the config, region type) -> the swapped copy regional_config_file()
#: wrote.
_REGIONAL_CONFIGS: dict[tuple[str, str], str] = {}


#: Sets `hitl.enabled: false` and nothing else. A new stack has Review Routing
#: on, and a document that needs review then waits in a review queue for a
#: reviewer, which no test deployment has.
REVIEW_ROUTING_OFF_CONFIG = "scripts/sdlc/config/review-routing-off.yaml"


def switch_off_review_routing(stack_name, region=None):
    """Switch Review Routing off in the default profile of a test deployment.

    Uploads REVIEW_ROUTING_OFF_CONFIG to the `default` profile, which changes
    that one setting and keeps the rest of the profile. Profiles a step creates
    afterwards start from `default`, so they are off too. Run it once the stack
    is deployed and before the first document is processed.

    Returns {"success": True}, or {"success": False, "error": ...} when the
    upload did not exit 0.
    """
    region_flag = f" --region {region}" if region else ""
    cmd = f"idp-cli config-upload --stack-name {stack_name} --config-file {regional_config_file(REVIEW_ROUTING_OFF_CONFIG)} --config-version default{region_flag}"
    result = run_command(cmd, check=False)
    returncode = getattr(result, "returncode", 0)
    if returncode != 0:
        output = getattr(result, "stderr", "") or getattr(result, "stdout", "") or ""
        detail = output.strip().splitlines()[-1] if output.strip() else "no output"
        return {
            "success": False,
            "error": f"the configuration upload exited {returncode}: {detail}",
        }
    print("✅ Review Routing is off in the default profile")
    return {"success": True}


#: The long-lived review stack the MR UX test (scripts/sdlc/ai_ux_test.py) runs
#: against, updated in place by the SCHEDULED build only. Its membership of
#: SWEEP_EXEMPT_STACK_NAMES is what keeps the Step 0 stack sweep off it and its
#: -iam pre-stack, and the bucket sweep off its buckets; the BDA, IAM-role and
#: IAM-policy sweeps cannot reap its names, because they reap only names carrying
#: a run prefix and none of its names does. A test pins that membership, so
#: renaming one without the other fails.
UX_NIGHTLY_STACK_NAME = "idp-ux-nightly"
#: The long-lived stack the weekly load probe (scripts/sdlc/load_probe.py) runs
#: against. The load-probe schedule's build updates it in place to that run's
#: template (creating it on first use), then probes it, so the probe always
#: measures current code. A SWEEP_EXEMPT_STACK_NAMES member for the same reason as
#: the review stack: it has to outlive every run.
LOAD_PROBE_STACK_NAME = "idp-loadprobe"
#: Where the probe writes its report in the build, and the S3 key the GitLab
#: load_probe job reads it back from: beside the build summary, under
#: deploy/summaries/, the one prefix the runner role may read.
LOAD_PROBE_REPORT_DIR = "load-probe"
LOAD_PROBE_REPORT_KEY = "deploy/summaries/{build}.load-probe.json"
#: The probe's own deadline is 45 minutes (load_probe.py --deadline-minutes);
#: this bounds the subprocess a little above it.
LOAD_PROBE_TIMEOUT_SECONDS = 70 * 60
#: Written at the zip root by scripts/sdlc/integration_test_deployment.py: the one
#: fact CodeBuild cannot otherwise see, namely which GitLab pipeline source started
#: the run. Read fail-closed.
CI_RUN_OPTIONS_FILE = "ci_run_options.json"
#: How long after main() starts it will wait for the update before reporting it as
#: still running. CloudFormation carries on server-side either way. It counts from
#: main()'s start, and the two bounds it must stay inside count from earlier ones:
#: CodeBuild's 180-minute project timeout from the build's start, and the GitLab
#: monitor's 110-minute handoff (MONITOR_HANDOFF_SECONDS) from the monitor's, both
#: before the pipeline's source stage, the build's provisioning and its install
#: phase, none of which main() sees. So a slow update leaves the verdict alone only
#: while those phases, plus what main() does after the join, fit in the 20 minutes
#: left below the handoff. Nothing measures that allowance;
#: test_ux_nightly_update.py pins the headroom, so narrowing it is deliberate.
UX_NIGHTLY_JOIN_DEADLINE_SECONDS = 90 * 60
#: The timeout on the update's `idp-cli deploy --wait`, inside the deadline above.
UX_NIGHTLY_DEPLOY_TIMEOUT_SECONDS = 85 * 60
#: How long after main() starts it will wait for the deployment-variant probes
#: before reporting the ones still running as failed. Only the weekly
#: variant-probe run launches them. Like UX_NIGHTLY_JOIN_DEADLINE_SECONDS it counts
#: from main()'s start, and it sits 30 minutes below the 180-minute project timeout
#: the template declares (scripts/sdlc/cfn/codepipeline-s3.yml; a project deployed
#: from an older template is shorter, and probe_run_timeout_shortfall() refuses a
#: probe run on one), so the final summary and the
#: failure email are written even when a probe hangs; without it the build is
#: killed mid-join and neither is. test_weekly_variant_probes.py pins the headroom.
#: The 30 minutes is an unmeasured, reviewed allowance for the install phase before
#: main() starts plus the summary, email and Slack post after the join; it is the
#: number with the least slack of the five deadlines that test pins.
PROBE_JOIN_DEADLINE_SECONDS = 150 * 60
#: The project timeout a probe run needs: the join deadline plus that allowance.
#: probe_run_timeout_shortfall() checks the running build against it.
PROBE_RUN_MIN_TIMEOUT_MINUTES = PROBE_JOIN_DEADLINE_SECONDS // 60 + 30
#: Set to false/0/no/off, or to an empty value, to turn the update off without a
#: commit; unset, the schedule decides. An empty value is off, as it is for
#: IDP_KEEP_FAILED_STACK, so an entry declared with a blank value cannot leave the
#: update running. The CodeBuild project is CloudFormation-managed
#: (scripts/sdlc/cfn/codepipeline-s3.yml), so a value set on it by hand is lost
#: the next time that template's environment is updated; declared in the
#: template's EnvironmentVariables, it lasts.
UX_NIGHTLY_DISABLE_ENV = "IDP_UX_NIGHTLY_UPDATE"


def _arn_partition(identity: dict) -> str:
    """The partition (``aws``, ``aws-us-gov``, ...) of a get_caller_identity reply.

    IAM ARNs built by hand must carry it, or every GovCloud call that names a
    policy by ARN is rejected before it reaches the policy. Read from the
    caller's own ARN rather than the region, so it needs no extra call and no
    config lookup; a reply without one (test fakes) means the commercial one.
    """
    arn = identity.get("Arn") or ""
    parts = arn.split(":")
    return parts[1] if len(parts) > 1 and parts[0] == "arn" and parts[1] else "aws"


def _ensure_boundary_policy(iam_client, account_id, policy_name, partition="aws"):
    """Idempotently ensure a permissions-boundary policy exists; return its ARN.

    Reads before writing on purpose: iam:CreatePolicy counts against the low,
    non-adjustable account-wide IAM *mutating* call rate that
    _THROTTLE_RETRY_CONFIG exists to ride out, while iam:GetPolicy does not. For
    the shared probe boundary that makes the steady state after the first run
    cost zero mutating calls, which is what concurrently launched probes need.
    """
    boundary_arn = f"arn:{partition}:iam::{account_id}:policy/{policy_name}"

    try:
        iam_client.get_policy(PolicyArn=boundary_arn)
        print(f"ℹ️ Permissions boundary already exists: {policy_name}")
        return boundary_arn
    except iam_client.exceptions.NoSuchEntityException:
        pass

    # {Action:*, Resource:*} deliberately. The service role's
    # CreateOrChangeRolesOnlyWithBoundary condition compares the boundary ARN and
    # never its contents, so a wide document still exercises the delegation
    # end-to-end, whereas a boundary sized to real least privilege would break
    # the deployed Lambdas this suite then tests. This is a disposable CI
    # account: do NOT copy this document into a customer deployment, where the
    # boundary is the entire containment argument for the service role. See
    # iam-roles/cloudformation-management/README.md.
    boundary_policy = {
        "Version": "2012-10-17",
        "Statement": [{"Effect": "Allow", "Action": "*", "Resource": "*"}],
    }
    try:
        iam_client.create_policy(
            PolicyName=policy_name,
            PolicyDocument=json.dumps(boundary_policy),
            Description="CI permissions boundary for IDP integration-test deployments",
        )
        print(f"✅ Created permissions boundary: {policy_name}")
    except iam_client.exceptions.EntityAlreadyExistsException:
        # Raced with a concurrent probe creating the shared policy.
        print(f"ℹ️ Permissions boundary already exists: {policy_name}")

    return boundary_arn


def create_iam_resources(
    stack_name,
    shared_boundary=False,
    terraform_deployer_arn=None,
    terraform_migration=False,
    extension_runner=False,
):
    """Create the permissions boundary, then the CFN service role that requires it.

    That order is a hard requirement, not a preference. The service-role
    template's CreatedRolePermissionsBoundaryArn is REQUIRED with no default,
    because its iam:CreateRole grant is gated on
    `StringEquals iam:PermissionsBoundary: !Ref CreatedRolePermissionsBoundaryArn`
    — the condition that stops the role being a transitive account admin
    (issue #927). So the policy must exist and its ARN be known BEFORE
    create_stack; creating the role first fails the CreateStack call outright
    with "Parameters: [CreatedRolePermissionsBoundaryArn] must have values".

    The returned boundary ARN must also be passed as the IDP stack's own
    PermissionsBoundaryArn parameter. The two must be the SAME value or every
    iam:CreateRole in the deploy is denied by that condition — an empty
    PermissionsBoundaryArn is no longer a usable mode for a deploy that runs
    through this service role.

    shared_boundary=False (primary suite): a per-stack boundary policy, torn down
    by cleanup_iam_resources.
    shared_boundary=True (manual probes, transform deploy tests): the shared
    account-wide policy, so a concurrent sweep adds no iam:CreatePolicy calls to
    the burst.

    terraform_deployer_arn (Terraform runs): the pre-stack is
    terraform_deploy_role_template's, the customer service-role template plus a
    sibling role trusting that principal, and the role returned is that sibling,
    which Terraform's providers assume. The customer template is read, never
    changed.

    extension_runner (with terraform_deployer_arn): the Terraform deploy role also
    gets TERRAFORM_EXTENSION_RUNNER_ROLE_ADDITIONS, the ECS grants a host deployed
    with EnableExtensionTerraformRunner=true needed while it created the extension
    Terraform runner (removed in 0.7.1; see that constant).

    Returns (role_arn, boundary_arn), or (None, None) on failure.
    """
    print(f"[{stack_name}] Creating IAM resources...")

    try:
        # Step 0a: the boundary policy, which the service role stack requires.
        iam_client = boto3.client("iam", config=_THROTTLE_RETRY_CONFIG)
        identity = boto3.client("sts").get_caller_identity()
        account_id = identity["Account"]
        boundary_name = (
            SHARED_BOUNDARY_POLICY_NAME
            if shared_boundary
            else f"{stack_name}-PermissionsBoundary"
        )
        boundary_arn = _ensure_boundary_policy(
            iam_client, account_id, boundary_name, _arn_partition(identity)
        )

        # Step 0b: the service role itself.
        cf_client = boto3.client("cloudformation", config=_THROTTLE_RETRY_CONFIG)
        iam_stack_name = f"{stack_name}-iam"

        # Deploy IAM CloudFormation stack
        with open(
            "iam-roles/cloudformation-management/IDP-Cloudformation-Service-Role.yaml",
            "r",
        ) as f:
            template_body = f.read()
        parameters = [
            {
                "ParameterKey": "CreatedRolePermissionsBoundaryArn",
                "ParameterValue": boundary_arn,
            },
            # Passed explicitly rather than relying on the template's
            # default, so a change to that default cannot silently
            # narrow which stacks this role may deploy.
            {
                "ParameterKey": "ManagedStackNamePrefix",
                "ParameterValue": MANAGED_STACK_NAME_PREFIX,
            },
        ]
        output_key = "ServiceRoleArn"
        if terraform_deployer_arn:
            template_body = json.dumps(
                terraform_deploy_role_template(
                    template_body,
                    terraform_migration=terraform_migration,
                    extension_runner=extension_runner,
                )
            )
            parameters.append(
                {
                    "ParameterKey": "TerraformDeployerPrincipalArn",
                    "ParameterValue": terraform_deployer_arn,
                }
            )
            output_key = TERRAFORM_DEPLOY_ROLE_OUTPUT

        try:
            cf_client.create_stack(
                StackName=iam_stack_name,
                TemplateBody=template_body,
                Capabilities=["CAPABILITY_NAMED_IAM"],
                Parameters=parameters,
            )

            # Wait for stack creation to complete
            waiter = cf_client.get_waiter("stack_create_complete")
            waiter.wait(
                StackName=iam_stack_name, WaiterConfig={"MaxAttempts": 30, "Delay": 10}
            )

            print(f"[{stack_name}] ✅ Created IAM stack: {iam_stack_name}")

        except cf_client.exceptions.AlreadyExistsException:
            print(f"[{stack_name}] ℹ️ IAM stack already exists: {iam_stack_name}")

        # Get outputs from the stack
        response = cf_client.describe_stacks(StackName=iam_stack_name)
        outputs = response["Stacks"][0].get("Outputs", [])

        role_arn = None
        for output in outputs:
            if output["OutputKey"] == output_key:
                role_arn = output["OutputValue"]
                break

        if not role_arn:
            raise Exception(f"Could not find {output_key} in stack outputs")

        return role_arn, boundary_arn

    except Exception as e:
        print(f"[{stack_name}] ❌ Failed to create IAM resources: {e}")
        return None, None


def _aws_error_code(exc):
    """The AWS error code carried by a botocore ClientError, or "" otherwise.

    Read off the response payload rather than caught by exception class, because
    the class is minted per client instance (`iam_client.exceptions.*`), so a
    helper handed a client cannot name it and a `WaiterError` carries no class
    of ours at all. Both of those were how a failed delete reached a caller that
    then printed success.
    """
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        return str(response.get("Error", {}).get("Code", ""))
    return ""


def _policy_attachment_detail(iam_client, policy_arn):
    """ " (attached to: ...)" for a policy IAM refuses to delete, or "".

    Best effort and purely explanatory: the finding stands whether or not this
    resolves, so every failure here is swallowed.
    """
    try:
        attached = iam_client.list_entities_for_policy(PolicyArn=policy_arn)
    except Exception:  # noqa: BLE001
        return ""
    names = [
        role.get("RoleName", "") for role in attached.get("PolicyRoles", []) if role
    ]
    names += [
        user.get("UserName", "") for user in attached.get("PolicyUsers", []) if user
    ]
    names = [name for name in names if name]
    if not names:
        return ""
    shown = ", ".join(sorted(names)[:5])
    return f" (attached to: {shown})"


def _roles_holding_policy_as_boundary(iam_client, policy_arn):
    """Role names using ``policy_arn`` as their permissions boundary.

    ⚠️ ``PolicyUsageFilter="PermissionsBoundary"`` is the whole point, and the
    distinction it draws is the one that hid this leak for three months.
    ``list_policies`` reports **two independent counters** —
    ``AttachmentCount`` for roles the policy is *attached* to, and
    ``PermissionsBoundaryUsageCount`` for roles that name it as their *boundary*
    — and ``DeletePolicy`` refuses while **either** is non-zero. Every orphaned
    boundary policy in this account reads ``AttachmentCount: 0``, which looks
    exactly like "nothing holds this" to anyone checking the obvious counter,
    while being held by 2-3 roles through the other one.

    Returns [] on an API error: the caller is deciding what to delete, so an
    unreadable answer must not read as "no roles hold it" — it falls through to
    ``DeletePolicy``, which stays the only authority on whether the policy went.
    """
    try:
        paginator = iam_client.get_paginator("list_entities_for_policy")
        names = []
        for page in paginator.paginate(
            PolicyArn=policy_arn, PolicyUsageFilter="PermissionsBoundary"
        ):
            names += [
                role.get("RoleName", "")
                for role in page.get("PolicyRoles", [])
                if role.get("RoleName")
            ]
        return names
    except Exception:  # noqa: BLE001
        return []


def _delete_iam_role(iam_client, role_name):
    """Delete one IAM role, clearing what IAM requires first. Returns (gone, detail).

    ``DeleteRole`` refuses while a role has inline policies, attached managed
    policies or an instance-profile membership, so all three are cleared first.
    `gone` is True when the role is no longer there, which includes the case
    where it never was.

    Scoped by the caller, never by this function: it deletes whatever role it is
    given. `cleanup_stale_idp_roles` selects by an `idp-` run prefix and
    `cleanup_iam_resources` by a run's permissions boundary, and the CodeBuild
    role's own `iam:*` grant is bounded at `role/idp-*`, so a selection bug here
    cannot reach a role whose name does not start `idp-`. That bound is wider
    than this harness's runs: it also covers a SWEEP_EXEMPT_STACK_NAMES stack's
    roles, which `cleanup_stale_idp_roles` passes over only because no name
    opening with a member's carries a run prefix, and every `idp-` role created
    under a run's boundary, which `cleanup_iam_resources` deletes with that run
    whichever stack it belongs to.
    """
    try:
        for page in iam_client.get_paginator("list_attached_role_policies").paginate(
            RoleName=role_name
        ):
            for policy in page.get("AttachedPolicies", []):
                iam_client.detach_role_policy(
                    RoleName=role_name, PolicyArn=policy["PolicyArn"]
                )
        for page in iam_client.get_paginator("list_role_policies").paginate(
            RoleName=role_name
        ):
            for name in page.get("PolicyNames", []):
                iam_client.delete_role_policy(RoleName=role_name, PolicyName=name)
        for page in iam_client.get_paginator(
            "list_instance_profiles_for_role"
        ).paginate(RoleName=role_name):
            for profile in page.get("InstanceProfiles", []):
                iam_client.remove_role_from_instance_profile(
                    InstanceProfileName=profile["InstanceProfileName"],
                    RoleName=role_name,
                )
    except Exception as e:  # noqa: BLE001
        code = _aws_error_code(e)
        if code == "NoSuchEntity":
            return True, "not present"
        # Reported, not raised: DeleteRole below is the authority on whether the
        # role went, and it may still succeed (a role with nothing attached
        # reaches here only because a LISTING failed).
        print(f"  ⚠️ {role_name}: could not fully clear before delete — {e}")

    try:
        iam_client.delete_role(RoleName=role_name)
        return True, ""
    except Exception as e:  # noqa: BLE001
        code = _aws_error_code(e)
        if code == "NoSuchEntity":
            return True, "not present"
        return False, str(e)


def _delete_managed_policy(iam_client, policy_arn):
    """Delete one customer-managed policy. Returns (gone, detail).

    `gone` is True when the policy is no longer there, which includes the case
    where it never was. Non-default versions are pruned first because
    DeletePolicy refuses while any exist, and a CloudFormation-managed policy
    that outlived its stack usually has some — pruning is opportunistic, and
    DeletePolicy remains the only authority on whether the policy is gone.
    """
    try:
        for version in iam_client.list_policy_versions(PolicyArn=policy_arn).get(
            "Versions", []
        ):
            if not version.get("IsDefaultVersion"):
                iam_client.delete_policy_version(
                    PolicyArn=policy_arn, VersionId=version["VersionId"]
                )
    except Exception:  # noqa: BLE001
        pass

    try:
        iam_client.delete_policy(PolicyArn=policy_arn)
        return True, ""
    except Exception as e:  # noqa: BLE001
        code = _aws_error_code(e)
        if code == "NoSuchEntity":
            return True, "not present"
        if code == "DeleteConflict":
            return (
                False,
                f"still in use{_policy_attachment_detail(iam_client, policy_arn)}",
            )
        return False, str(e)


def _stack_scoped_policies(iam_client, stack_name):
    """{PolicyName: Arn} for customer-managed policies named `<stack_name>[-*]`.

    Covers both of the names a run creates — `<stack_name>-PermissionsBoundary`,
    made outside CloudFormation, and `<stack_name>-iam-PassRolePolicy`, made by
    the pre-stack — without having to know either in advance.

    Raises on an API error. The caller turns that into a finding: a sweep that
    could not enumerate its targets has not established that there are none.
    """
    found = {}
    paginator = iam_client.get_paginator("list_policies")
    for page in paginator.paginate(Scope="Local"):
        for policy in page.get("Policies", []):
            name = policy.get("PolicyName", "")
            if name == stack_name or name.startswith(f"{stack_name}-"):
                found[name] = policy.get("Arn", "")
    return found


def _iam_stack_presence(cf_client, iam_stack_name):
    """(present, detail) for the service-role pre-stack.

    present is True, False, or None for "could not be determined" — which the
    caller must treat as a finding rather than as an absence.
    """
    try:
        stacks = cf_client.describe_stacks(StackName=iam_stack_name).get("Stacks", [])
    except Exception as e:  # noqa: BLE001
        if "does not exist" in str(e):
            return False, ""
        return None, f"could not read stack {iam_stack_name}: {e}"
    if not stacks:
        return False, ""
    status = stacks[0].get("StackStatus", "UNKNOWN")
    if status == "DELETE_COMPLETE":
        return False, ""
    reason = stacks[0].get("StackStatusReason")
    return True, (
        f"stack {iam_stack_name} still present ({status}"
        + (f": {reason}" if reason else "")
        + ")"
    )


def verify_iam_resources_gone(stack_name):
    """Assert this run's IAM pre-stack and stack-scoped policies are really gone.

    Returns a list of finding strings; an EMPTY list is the only thing that
    means verified-gone. This is the check #1391 asks for: after a run, no
    `<stack_name>-iam` stack and no `<stack_name>-*` managed policy may remain.

    Read entirely from the account — `describe_stacks` and `list_policies` —
    never from a flag the cleanup set about itself. A cleanup that announced
    itself and did nothing is the defect; "the cleanup function ran" is the same
    claim one level up, and three runs' worth of orphaned policies accumulated
    behind it.

    An API error is a `UNVERIFIED:` finding, not a pass. A check that cannot
    enumerate its targets has not found them absent — the shape that left the
    stale-bucket sweep permanently inert behind a warning.
    """
    findings = []

    try:
        cf_client = boto3.client("cloudformation", config=_THROTTLE_RETRY_CONFIG)
        present, detail = _iam_stack_presence(cf_client, f"{stack_name}-iam")
        if present is None:
            findings.append(f"UNVERIFIED: {detail}")
        elif present:
            findings.append(f"LEFT BEHIND: {detail}")
    except Exception as e:  # noqa: BLE001
        findings.append(f"UNVERIFIED: could not check {stack_name}-iam: {e}")

    try:
        iam_client = boto3.client("iam", config=_THROTTLE_RETRY_CONFIG)
        for name, arn in sorted(_stack_scoped_policies(iam_client, stack_name).items()):
            findings.append(
                f"LEFT BEHIND: managed policy {name}"
                f"{_policy_attachment_detail(iam_client, arn)}"
            )
    except Exception as e:  # noqa: BLE001
        findings.append(
            f"UNVERIFIED: could not list {stack_name}-* managed policies: {e}"
        )

    for finding in findings:
        print(f"[{stack_name}] ❌ IAM teardown — {finding}")
    if not findings:
        print(
            f"[{stack_name}] ✅ Verified gone: {stack_name}-iam stack and every "
            f"{stack_name}-* managed policy"
        )
    return findings


def cleanup_iam_resources(stack_name):
    """Delete the IAM pre-stack and this run's permissions boundary, then verify.

    Returns verify_iam_resources_gone's findings: an EMPTY list means the
    account demonstrably carries nothing named for this run.

    Order matters: the boundary is attached to every role the IDP stack created,
    and IAM refuses to delete a policy still in use as a boundary, so the IDP
    stack (deleted by our caller, cleanup_stack) and then the service-role stack
    must go first.

    The two deletes sit in separate blocks and neither can skip the other or the
    verification. They shared one `try` before, under an inner
    `except ClientError` that does not catch a `WaiterError` — so a stack-delete
    wait that timed out skipped the boundary-policy delete entirely, leaving
    `⚠️ Failed to delete IAM stack` as the only trace of a policy leaked against
    a per-account quota.

    Only `<stack_name>-PermissionsBoundary` is deleted here. The shared probe
    boundary (SHARED_BOUNDARY_POLICY_NAME) never matches that name and so
    survives, which is what lets concurrent probes share it. Any OTHER
    `<stack_name>-*` policy the verification finds is reported rather than
    deleted: those belong to CloudFormation, and deleting one out from under a
    stack that outlived its delete attempt would trade a leak for drift.
    `cleanup_stale_idp_policies` takes them once their run has no stacks left.
    """
    print(f"[{stack_name}] Cleaning up IAM stack...")

    iam_stack_name = f"{stack_name}-iam"
    try:
        # Adaptive retry: concurrent teardown of primary + probe IAM stacks
        # also bursts CFN/IAM mutating calls.
        cf_client = boto3.client("cloudformation", config=_THROTTLE_RETRY_CONFIG)
        try:
            cf_client.delete_stack(StackName=iam_stack_name)
            waiter = cf_client.get_waiter("stack_delete_complete")
            waiter.wait(
                StackName=iam_stack_name, WaiterConfig={"MaxAttempts": 30, "Delay": 10}
            )
            print(f"[{stack_name}] ✅ Deleted IAM stack: {iam_stack_name}")
        except Exception as e:  # noqa: BLE001
            if "does not exist" in str(e):
                print(f"[{stack_name}] ℹ️ IAM stack not found: {iam_stack_name}")
            else:
                print(f"[{stack_name}] ⚠️ Failed to delete IAM stack: {e}")
    except Exception as e:  # noqa: BLE001
        print(
            f"[{stack_name}] ⚠️ Could not reach CloudFormation for {iam_stack_name}: {e}"
        )

    # The per-stack boundary policy is created outside CloudFormation, so
    # nothing deletes it implicitly. Left behind it is a slow leak against the
    # account's managed-policy quota, one policy per CI run, and the failure it
    # eventually produces lands on an unrelated deploy.
    boundary_name = f"{stack_name}-PermissionsBoundary"
    try:
        iam_client = boto3.client("iam", config=_THROTTLE_RETRY_CONFIG)
        identity = boto3.client(
            "sts", config=_THROTTLE_RETRY_CONFIG
        ).get_caller_identity()
        account_id = identity["Account"]
        partition = _arn_partition(identity)
        boundary_arn = f"arn:{partition}:iam::{account_id}:policy/{boundary_name}"
        # ⚠️ The boundary cannot be deleted while any role still NAMES it as a
        # boundary, and this deploy leaves two that do, on purpose.
        # `nested/bedrockkb/template.yaml` declares StartIngestionJobFunctionRole
        # and DataSourceSchedulerRole `DeletionPolicy: Retain` so that deleting
        # the stack does not require the deployer's `iam:DeleteRole` (issue
        # #315) — right for a customer, and the reason given there,
        # "orphaning it is harmless", is true of the role and false of what it
        # holds: each retained role pins this run's boundary policy permanently.
        #
        # So the retained roles go first, HERE in the CI harness rather than by
        # changing the template, which would reopen #315 for every deployer.
        # Selected by boundary usage rather than by name, so the set is exactly
        # the roles that would block the delete, and a third retained role added
        # to any nested stack later is covered without being named.
        #
        # Left behind, this cost 2,019 roles (~40% of the account's 5,000 role
        # quota, oldest 2026-04-20) and 582 undeletable boundary policies, while
        # teardown logged one `⚠️ Permissions boundary not deleted` line a run
        # and the policy sweep reported `Reaped 0/578`. Role exhaustion fails
        # EVERY deploy in the account.
        held_by = _roles_holding_policy_as_boundary(iam_client, boundary_arn)
        for role_name in sorted(held_by):
            role_gone, role_detail = _delete_iam_role(iam_client, role_name)
            if role_gone:
                print(f"[{stack_name}] ✅ Deleted retained role: {role_name}")
            else:
                print(
                    f"[{stack_name}] ⚠️ Retained role not deleted: {role_name} "
                    f"— {role_detail}"
                )
        gone, detail = _delete_managed_policy(iam_client, boundary_arn)
        if gone:
            suffix = f" ({detail})" if detail else ""
            print(
                f"[{stack_name}] ✅ Deleted permissions boundary: "
                f"{boundary_name}{suffix}"
            )
        else:
            print(
                f"[{stack_name}] ⚠️ Permissions boundary not deleted: "
                f"{boundary_name} — {detail}"
            )
    except Exception as e:  # noqa: BLE001
        print(
            f"[{stack_name}] ⚠️ Could not delete permissions boundary "
            f"{boundary_name}: {e}"
        )

    return verify_iam_resources_gone(stack_name)


def skipped_step(reason: str) -> dict:
    """The result a test step returns when it did not run, and why.

    `success` is True so a skip does not fail the run, and `skipped` with its
    `reason` is what keeps it from being read as a pass: step_result_row turns it
    into a `skipped` row, which every summary renders as skipped with the reason.
    Every step that declines to run returns this rather than a bare
    `{"success": True}`, which renders as a pass.
    """
    print(f"  ⏭️  SKIPPED: {reason}")
    return {"success": True, "skipped": True, "reason": reason}


def warned_step(warning: str) -> dict:
    """The result of a step that ran but could not verify all it checks.

    Like a skip it keeps `success` True, so it does not fail the run, and its
    `warning` makes step_result_row record a `warning` row rather than a pass.
    """
    print(f"  ⚠️  WARNING: {warning}")
    return {"success": True, "warning": warning}


def step_result_row(result: dict) -> dict:
    """The step_results row for one step's returned result.

    A row is ``{"status": "passed" | "skipped" | "warning" | "failed", "error":
    str}``; a skipped row also carries ``skip_reason`` and a warning row
    ``warning``. A skip or a warning keeps ``success`` True on the result, so it
    never fails the verdict; it is told apart here, and only here, so the summary
    does not render a step that did not run, or did not verify what it checks,
    as passed. A skip that gives no reason still renders as a skip, saying so.

    The reason and the warning are passed through `redact_report`: they can hold
    a raw SDK exception (an AccessDenied names the caller's role ARN), and they
    reach the PASS summary's deterministic block, which nothing else redacts.
    """
    if result.get("success"):
        if result.get("skipped"):
            reason = result.get("reason") or result.get("detail") or ""
            return {
                "status": "skipped",
                "error": "",
                "skip_reason": redact_report(reason) if reason else "no reason given",
            }
        if "warning" in result:
            warning = result["warning"]
            return {
                "status": "warning",
                "error": "",
                "warning": redact_report(warning)
                if warning
                else "no warning text given",
            }
        return {"status": "passed", "error": ""}
    return {"status": "failed", "error": result.get("error", "Unknown error")}


def test_step3_default_config(stack_name):
    """Step 3: Test with default config (Pipeline mode)"""
    print("Step 3: Testing with default config (Pipeline mode)...")
    batch_id = "test-default"
    sample_file = "lending_package.pdf"
    verify_string = "ANYTOWN, USA 12345"
    result_location = "pages/1/result.json"
    content_path = "text"

    def verify_extraction(json_data):
        inference_result = json_data.get("inference_result", {})
        if not inference_result:
            return False, "No inference_result found"
        total_fields = len(inference_result)
        if total_fields == 0:
            return False, "inference_result is empty"
        populated_fields = sum(
            1 for v in inference_result.values() if v not in [None, [], {}]
        )
        min_expected_fields = 3
        if total_fields < min_expected_fields:
            return (
                False,
                f"Expected at least {min_expected_fields} fields, found {total_fields}",
            )
        if populated_fields == 0:
            return False, "No fields contain extracted data (all null/empty)"
        return True, f"{populated_fields}/{total_fields} fields populated"

    def verify_classification(json_data):
        doc_class = json_data.get("document_class", {}).get("type")
        if not doc_class:
            return False, "No document_class.type found"
        if doc_class == "none":
            return False, "Document classified as 'none' (no class detected)"
        return True, f"Classified as '{doc_class}'"

    additional_checks = [
        ("Extraction verification", "sections/1/result.json", verify_extraction),
        (
            "Classification verification",
            "sections/1/result.json",
            verify_classification,
        ),
    ]

    outcome = run_inference_test(
        stack_name,
        sample_file,
        batch_id,
        verify_string,
        result_location,
        content_path,
        None,
        "samples",
        additional_checks,
    )
    if not outcome:
        return {
            "success": False,
            "error": f"Default config test failed: {inference_failure_reason(outcome)}",
        }

    return inference_step_result(outcome)


def test_step4_bda_mode(stack_name):
    """Step 4: Upload and test BDA config (sync without activation for parallel execution)"""
    print("Step 4: Testing with Blueprint mode...")
    config_version = "test-bda"
    config_path = "config_library/unified/lending-package-sample/config.yaml"

    with open(config_path, "r") as f:
        config_content = f.read()

    # Blueprint mode on the default service (Bedrock Data Automation). The flag
    # is `use_aws_blueprints`, formerly `use_bda`; either spelling is flipped, and
    # a preset carrying neither fails here rather than letting this step run
    # Pipeline mode under a BDA label.
    bda_config_content = config_content.replace(
        "use_aws_blueprints: false", "use_aws_blueprints: true"
    ).replace("use_bda: false", "use_aws_blueprints: true")
    if "use_aws_blueprints: true" not in bda_config_content:
        raise RuntimeError(
            f"{config_path} sets neither use_aws_blueprints nor use_bda to false, "
            "so the BDA step cannot switch it to Blueprint mode"
        )

    with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmp:
        tmp.write(bda_config_content)
        bda_config_path = tmp.name

    try:
        print("Uploading BDA config (use_aws_blueprints: true)")
        cmd = f"idp-cli config-upload --stack-name {stack_name} --config-file {regional_config_file(bda_config_path)} --config-version {config_version}"
        run_command(cmd)

        print("Syncing BDA config to create blueprints (without activation)")
        cmd = f"idp-cli config-sync-blueprints --stack-name {stack_name} --config-version {config_version}"
        run_command(cmd)
        print("✅ BDA config synced (will use --config-version for inference)")

        batch_id = "test-bda"
        sample_file = "lending_package.pdf"
        verify_string = "ANYTOWN, USA 12345"
        bda_result_location = "pages/1/parsedResult.json"
        content_path = "text"

        def verify_bda_extraction(json_data):
            inference_result = json_data.get("inference_result", {})
            if not inference_result:
                return False, "No inference_result found in BDA output"
            total_fields = len(inference_result)
            populated_fields = sum(
                1 for v in inference_result.values() if v not in [None, [], {}]
            )
            min_expected_fields = 3
            if total_fields < min_expected_fields:
                return (
                    False,
                    f"Expected at least {min_expected_fields} fields, found {total_fields}",
                )
            if populated_fields == 0:
                return False, "No fields contain extracted data (all null/empty)"
            return True, f"{populated_fields}/{total_fields} fields populated by BDA"

        bda_additional_checks = [
            (
                "BDA extraction verification",
                "sections/1/result.json",
                verify_bda_extraction,
            ),
        ]

        outcome = run_inference_test(
            stack_name,
            sample_file,
            batch_id,
            verify_string,
            bda_result_location,
            content_path,
            config_version,
            "samples",
            bda_additional_checks,
        )
        if not outcome:
            return {
                "success": False,
                "error": f"BDA config test failed: {inference_failure_reason(outcome)}",
            }

        return inference_step_result(outcome)
    finally:
        os.unlink(bda_config_path)


#: The answer Amazon Textract Insights gives an account outside its access list.
_TEXTRACT_INSIGHTS_NOT_ALLOWLISTED = "allow listed"

#: The prefix of every IAM denial: the request was refused before the service
#: was reached, which hides the service's own answer, so the probe cannot tell
#: whether the service is available here.
_IAM_REFUSAL = "is not authorized to perform"

#: The one IAM denial a missing grant on the role produces. Only this one is
#: fixed by redeploying the role's stack; an explicit deny, a service or resource
#: control policy, a permissions boundary or a session policy is not.
_IAM_NO_GRANT = "because no identity-based policy allows"


class TextractInsightsRefusedByIam(RuntimeError):
    """IAM refused the CI role's Textract Insights probe in this Region."""


def _textract_insights_iam_refusal(message: str, region: str) -> str:
    """The error for an IAM refusal of the probe, naming the remedy it points to.

    scripts/sdlc/cfn/codepipeline-s3.yml grants the CodeBuild role the Textract
    Insights operations in every Region, so a refusal for want of any allowing
    identity policy means the ``genaiic-sdlc-codepipeline`` stack in this Region
    was last deployed from a revision before that grant, and redeploying it is the
    fix. Any other IAM refusal is a deny somewhere else, which a redeploy does not
    change. Either way the step fails: skipping would hide every Textract Insights
    regression wherever the refusal applies.
    """
    unknown = (
        f"IAM refused the CI CodeBuild role's textract:ListBlueprints in {region}, "
        "so whether Amazon Textract Insights is available here is unknown. "
    )
    if _IAM_NO_GRANT in message:
        remedy = (
            "No identity policy on the role allows it, yet "
            "scripts/sdlc/cfn/codepipeline-s3.yml grants it, so the "
            f"genaiic-sdlc-codepipeline stack in {region} predates that grant: "
            "redeploy it from the current template (scripts/sdlc/cfn/README.md, "
            "'A second CI region'). "
        )
    else:
        remedy = (
            "This is a deny from an explicit policy statement, a service or "
            "resource control policy, a permissions boundary or a session "
            "policy, which redeploying the pipeline stack does not change: find "
            "the policy IAM names below. "
        )
    return f"{unknown}{remedy}IAM said: {message}"


def textract_insights_unavailable(client=None):
    """Why Amazon Textract Insights cannot be used here, or None when it can.

    Textract Insights is available in fewer Regions than the stack, and an account
    can need access before it answers. The weekly regional runs deploy where it
    does not answer, so the steps that need it skip there instead of failing for a
    reason that is not a defect. Only the service's own refusals count: any other
    error is raised, so a real failure is not reported as a skip.
    """
    from botocore.exceptions import ClientError, EndpointConnectionError

    client = client or boto3.client("textract")
    if not hasattr(client, "list_blueprints"):
        return "this botocore has no Amazon Textract Insights operations"
    try:
        client.list_blueprints(ResourceOwner="SERVICE", MaxResults=1)
    except EndpointConnectionError as e:
        return f"no Amazon Textract Insights endpoint here ({e})"
    except ClientError as e:
        err = e.response.get("Error", {})
        if err.get("Code") == "AccessDeniedException" and (
            _TEXTRACT_INSIGHTS_NOT_ALLOWLISTED in (err.get("Message") or "")
        ):
            return f"this account has no Amazon Textract Insights access here: {err.get('Message')}"
        message = err.get("Message") or ""
        if err.get("Code") == "AccessDeniedException" and _IAM_REFUSAL in message:
            region = getattr(getattr(client, "meta", None), "region_name", None)
            raise TextractInsightsRefusedByIam(
                _textract_insights_iam_refusal(message, region or "this Region")
            ) from e
        raise
    return None


def _textract_insights_preset(blueprint_mode: bool) -> str:
    """The lending preset as a Textract Insights profile, written to a temp file.

    ``blueprint_mode`` True gives Blueprint mode on Textract Insights; False gives
    Pipeline mode with the Textract Insights OCR backend. Set through the parsed
    YAML rather than a string replacement, so a preset that spells the flag either
    way, or not at all, still gets the setting under test.
    """
    path = "config_library/unified/lending-package-sample/config.yaml"
    with open(path, "r") as f:
        config = yaml.safe_load(f)
    config.pop("use_bda", None)
    config["use_aws_blueprints"] = blueprint_mode
    if blueprint_mode:
        config["blueprint_service"] = "textract-insights"
    else:
        config.setdefault("ocr", {})["backend"] = "textract-insights"
    with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmp:
        yaml.safe_dump(config, tmp, sort_keys=False)
        return tmp.name


def _document_metering(stack_name: str, document_key: str) -> dict:
    """The metering the tracking table records for ``document_key``."""
    cf = boto3.client("cloudformation")
    table = cf.describe_stack_resource(
        StackName=stack_name, LogicalResourceId="TrackingTable"
    )["StackResourceDetail"]["PhysicalResourceId"]
    item = (
        boto3.client("dynamodb")
        .get_item(
            TableName=table,
            Key={"PK": {"S": f"doc#{document_key}"}, "SK": {"S": "none"}},
        )
        .get("Item")
        or {}
    )
    raw = (item.get("Metering") or {}).get("S") or "{}"
    try:
        return json.loads(raw)
    except ValueError:
        return {}


def _metering_check(stack_name, document_key, prefix, what):
    """An error naming what ran instead, or None when ``prefix`` keys are metered."""
    metering = _document_metering(stack_name, document_key)
    if any(key.startswith(prefix) for key in metering):
        return None
    return (
        f"the document was not metered as {what} (no {prefix}* key); metering "
        f"keys were {sorted(metering)}"
    )


def test_step18_textract_insights_blueprint_mode(stack_name):
    """Step 18: Blueprint mode on Amazon Textract Insights.

    Syncs the lending preset to a Textract Insights project, processes the lending
    package on it, and checks both the extraction and that the document really ran
    on Textract Insights: a profile whose project is not on Textract Insights would
    still extract, on Bedrock Data Automation or in Pipeline mode.
    """
    print("Step 18: Testing Blueprint mode on Amazon Textract Insights...")
    reason = textract_insights_unavailable()
    if reason:
        return skipped_step(reason)

    config_version = "test-textract-insights"
    config_path = _textract_insights_preset(blueprint_mode=True)
    try:
        cmd = (
            f"idp-cli config-upload --stack-name {stack_name} "
            f"--config-file {regional_config_file(config_path)} "
            f"--config-version {config_version}"
        )
        run_command(cmd)
        run_command(
            f"idp-cli config-sync-blueprints --stack-name {stack_name} "
            f"--config-version {config_version} --direction idp-to-bda"
        )
        batch_id = "test-textract-insights"
        sample_file = "lending_package.pdf"

        def verify_extraction(json_data):
            inference_result = json_data.get("inference_result", {})
            populated = sum(
                1 for v in inference_result.values() if v not in [None, "", [], {}]
            )
            if len(inference_result) < 3 or populated == 0:
                return False, (
                    f"{populated}/{len(inference_result)} fields populated; expected "
                    "at least 3 fields with data"
                )
            return True, f"{populated}/{len(inference_result)} fields populated"

        outcome = run_inference_test(
            stack_name,
            sample_file,
            batch_id,
            "ANYTOWN, USA 12345",
            "pages/1/parsedResult.json",
            "text",
            config_version,
            "samples",
            [("Extraction verification", "sections/1/result.json", verify_extraction)],
        )
        if not outcome:
            return {
                "success": False,
                "error": "Textract Insights Blueprint mode test failed: "
                f"{inference_failure_reason(outcome)}",
            }
        error = _metering_check(
            stack_name,
            f"{batch_id}/{sample_file}",
            "TextractInsights/",
            "Amazon Textract Insights Blueprint mode",
        )
        if error:
            return {
                "success": False,
                "error": f"Textract Insights Blueprint mode: {error}",
            }
        return inference_step_result(outcome)
    finally:
        os.unlink(config_path)
        # The sync created a project and one blueprint per class, which a
        # CloudFormation stack delete does not remove (`idp-cli delete --wait`
        # does only when that delete is waited for and succeeds, #2978), and which
        # count against the account's blueprint quota (#2809).
        delete_textract_insights_project(stack_name, config_version)


def test_step19_textract_insights_ocr(stack_name):
    """Step 19: Pipeline mode with the Amazon Textract Insights OCR backend.

    Processes the lending package with ``ocr.backend: textract-insights`` and checks
    the page text, the extraction, and that the pages were metered as Textract
    Insights OCR rather than by another backend.
    """
    print("Step 19: Testing the Amazon Textract Insights OCR backend...")
    reason = textract_insights_unavailable()
    if reason:
        return skipped_step(reason)

    config_version = "test-textract-insights-ocr"
    config_path = _textract_insights_preset(blueprint_mode=False)
    try:
        cmd = (
            f"idp-cli config-upload --stack-name {stack_name} "
            f"--config-file {regional_config_file(config_path)} "
            f"--config-version {config_version}"
        )
        run_command(cmd)
        batch_id = "test-textract-insights-ocr"
        sample_file = "lending_package.pdf"

        def verify_extraction(json_data):
            inference_result = json_data.get("inference_result", {})
            populated = sum(
                1 for v in inference_result.values() if v not in [None, "", [], {}]
            )
            if populated == 0:
                return False, "No fields contain extracted data"
            return True, f"{populated}/{len(inference_result)} fields populated"

        outcome = run_inference_test(
            stack_name,
            sample_file,
            batch_id,
            "ANYTOWN, USA 12345",
            "pages/1/result.json",
            "text",
            config_version,
            "samples",
            [("Extraction verification", "sections/1/result.json", verify_extraction)],
        )
        if not outcome:
            return {
                "success": False,
                "error": "Textract Insights OCR test failed: "
                f"{inference_failure_reason(outcome)}",
            }
        error = _metering_check(
            stack_name,
            f"{batch_id}/{sample_file}",
            "OCR/textract-insights/",
            "Amazon Textract Insights OCR",
        )
        if error:
            return {"success": False, "error": f"Textract Insights OCR: {error}"}
        return inference_step_result(outcome)
    finally:
        os.unlink(config_path)


def test_step5_rule_validation(stack_name):
    """Step 5: Test rule validation"""
    print("Step 5: Testing rule validation...")
    config_version = "rule-validation"
    config_path = "config_library/unified/rule-validation/config.yaml"
    # The bank statement the preset's policy rules are written for. Its name is
    # what makes every policy class of the preset apply to it.
    sample_file = "bank-statement-multipage.pdf"
    sample_dir = "samples"
    batch_id = "test-rules"
    verify_string = "statement_identity"
    result_location = "rule_validation/sections/section_1_responses.json"
    content_path = "responses.statement_identity.0.policy_type"

    print(f"Uploading rule validation config from: {config_path}")
    cmd = f"idp-cli config-upload --stack-name {stack_name} --config-file {regional_config_file(config_path)} --config-version {config_version}"
    run_command(cmd)

    def verify_rule_results(json_data):
        responses = json_data.get("responses", {})
        if not responses:
            return False, "No rule responses found"
        total_rules = 0
        passed_rules = 0
        failed_rules = 0
        for rule_name, rule_list in responses.items():
            if isinstance(rule_list, list):
                for rule in rule_list:
                    total_rules += 1
                    result = rule.get("result", "").lower()
                    if "pass" in result:
                        passed_rules += 1
                    elif "fail" in result:
                        failed_rules += 1
        if total_rules == 0:
            return False, "No rules were evaluated"
        return (
            True,
            f"{total_rules} rules evaluated ({passed_rules} passed, {failed_rules} failed)",
        )

    rule_additional_checks = [
        (
            "Rule validation results",
            "rule_validation/sections/section_1_responses.json",
            verify_rule_results,
        ),
    ]

    outcome = run_inference_test(
        stack_name,
        sample_file,
        batch_id,
        verify_string,
        result_location,
        content_path,
        config_version,
        sample_dir,
        rule_additional_checks,
    )
    if not outcome:
        return {
            "success": False,
            "error": f"Rule validation test failed: "
            f"{inference_failure_reason(outcome)}",
        }

    return inference_step_result(outcome)


def test_step6_multi_document(stack_name):
    """Step 6: Test multi-document batch processing"""
    print("Step 6: Testing multi-document batch processing...")
    batch_id = "test-multi-batch"
    sample_dir = "samples/w2"
    file_pattern = "W2_XL_input_clean_100[0-2].pdf"

    try:
        print("Processing 3 W-2 documents in parallel...")
        cmd = f"idp-cli run-inference --stack-name {stack_name} --dir {sample_dir} --file-pattern '{file_pattern}' --batch-id {batch_id} --monitor"
        run_command(cmd)

        result_dir = f"/tmp/result-{batch_id}"  # nosec B108
        cmd = f"idp-cli download-results --stack-name {stack_name} --batch-id {batch_id} --output-dir {result_dir}"
        run_command(cmd)

        print("Verifying all documents processed successfully...")
        cmd = f"find {result_dir} -path '*/sections/*/result.json' | wc -l"
        result = run_command(cmd, check=False)
        extraction_count = int(result.stdout.strip())

        if extraction_count < 3:
            print(f"❌ Expected 3 documents processed, found {extraction_count}")
            return {
                "success": False,
                "error": f"Multi-document batch test failed: only {extraction_count}/3 documents processed",
            }

        print(
            f"✅ Multi-document batch test passed: {extraction_count} documents processed successfully"
        )
        return {"success": True}

    except Exception as e:
        print(f"❌ Multi-document batch test failed: {e}")
        return {
            "success": False,
            "error": f"Multi-document batch test failed: {str(e)}",
        }


def test_step7_test_studio(stack_name):
    """Step 7: Test Studio - Run evaluation against pre-deployed test set using idp-cli test-result"""
    print("Step 7: Testing Test Studio with pre-deployed test set...")

    try:
        cf_client = boto3.client("cloudformation")
        stack_response = cf_client.describe_stacks(StackName=stack_name)
        outputs = stack_response["Stacks"][0].get("Outputs", [])

        test_set_bucket = None
        for output in outputs:
            if output["OutputKey"] == "S3TestSetBucketName":
                test_set_bucket = output["OutputValue"]
                break

        if not test_set_bucket:
            return skipped_step("S3TestSetBucketName not found in stack outputs")

        s3_client = boto3.client("s3")
        try:
            try:
                response = s3_client.list_objects_v2(
                    Bucket=test_set_bucket, Delimiter="/", MaxKeys=10
                )
            except Exception as e:  # noqa: BLE001 - kept green, as before
                # Not a skip: the stack published this bucket, so a refused
                # listing may be a deployment defect rather than nothing to run.
                return warned_step(f"could not list the test set bucket: {e}")
            test_sets = [
                prefix["Prefix"].rstrip("/")
                for prefix in response.get("CommonPrefixes", [])
            ]

            if not test_sets:
                return skipped_step(f"no test sets found in {test_set_bucket}")

            print(f"Found test sets: {', '.join(test_sets)}")

            test_set_name = None
            for preferred in ["fake-w2", "realkie-fcc-verified"]:
                if preferred in test_sets:
                    test_set_name = preferred
                    break
            if not test_set_name:
                test_set_name = test_sets[0]

            print(
                f"Running test against test set: {test_set_name} (limited to 3 documents)"
            )
            print(f"Using config version: {test_set_name}")

            # Run test inference
            cmd = f"idp-cli run-inference --stack-name {stack_name} --test-set {test_set_name} --config-version {test_set_name} --context 'CI/CD smoke test' --number-of-files 3"
            result = run_command(cmd, check=False)

            if result.returncode != 0:
                print("⚠️  Test set processing failed")
                return {
                    "success": False,
                    "error": f"Test Studio test failed for {test_set_name}",
                }

            # Extract test run ID from output
            test_run_id = None
            for line in result.stdout.split("\n"):
                if "Test run started:" in line:
                    test_run_id = line.split("Test run started:")[1].strip()
                    break

            if not test_run_id:
                # The inference ran; only its verification did not.
                return warned_step(
                    "the test run started but its run ID could not be read from "
                    "the run-inference output, so the result was not verified"
                )

            print(f"Test run ID: {test_run_id}")
            print("Retrieving test results using idp-cli test-result...")

            # Use idp-cli test-result command to get results (triggers evaluation and waits)
            cmd = f"idp-cli test-result --stack-name {stack_name} --test-run-id {test_run_id} --wait --timeout 600"
            result = run_command(cmd, check=False)

            if result.returncode != 0:
                print("❌ Test result retrieval failed")
                return {
                    "success": False,
                    "error": "Test Studio test result retrieval failed",
                }

            # Parse output for accuracy check
            overall_accuracy = None
            for line in result.stdout.split("\n"):
                if "Overall Accuracy:" in line:
                    # Extract percentage (e.g., "Overall Accuracy: 95.45%")
                    parts = line.split(":")
                    if len(parts) >= 2:
                        accuracy_str = parts[1].strip().rstrip("%")
                        try:
                            overall_accuracy = float(accuracy_str) / 100.0
                        except ValueError:
                            pass
                    break

            if overall_accuracy is None:
                return warned_step(
                    "the test run completed, but its accuracy could not be read "
                    "from the test-result output"
                )
            if overall_accuracy <= 0.30:
                return warned_step(
                    f"low accuracy on {test_set_name}: {overall_accuracy:.2%} "
                    "(threshold: 30%)"
                )
            print(
                f"✅ Test Studio test completed: {test_set_name} with {overall_accuracy:.2%} accuracy"
            )
            return {"success": True}

        except Exception as e:  # noqa: BLE001 - kept green, as before
            # The step started (the bucket was listed above), so a crash
            # here is a step that ran and did not finish: a warning.
            return warned_step(f"the step raised before it finished: {e}")

    except Exception as e:
        print(f"❌ Test Studio test failed: {e}")
        return {"success": False, "error": f"Test Studio test failed: {str(e)}"}


def summarize_list_sections(sections, list_field):
    """Total rows in ``list_field`` across sections, plus a per-section report.

    ``sections`` is ``[(result_json_path, payload), ...]``. Returns
    ``(total_rows, ["section 1: pages 1-6, 193 rows", ...])``.

    Kept as a pure function so the aggregation that #750 got wrong is unit
    tested: reading only the first section made a boundary mis-split look like
    lost extraction rows.
    """
    total = 0
    report = []
    for path, payload in sections:
        section_id = path.rsplit("/", 2)[-2]
        rows = len(payload.get("inference_result", {}).get(list_field) or [])
        pages = payload.get("split_document", {}).get("page_indices") or []
        # page_indices are 0-based; report the 1-based page numbers a human sees.
        page_range = f"{min(pages) + 1}-{max(pages) + 1}" if pages else "unknown"
        total += rows
        report.append(f"section {section_id}: pages {page_range}, {rows} rows")
    return total, report


def test_step8_agentic_extraction(stack_name):
    """Step 8: Test agentic extraction with large table"""
    print("Step 8: Testing agentic extraction with Nuveen (532 fund items)...")

    try:
        print("Uploading nuveen.yaml configuration...")
        cmd = f"idp-cli config-upload --stack-name {stack_name} --config-file {regional_config_file('scripts/sdlc/config/nuveen.yaml')} --config-version agentic-nuveen --no-validate"
        run_command(cmd, check=False)

        print(
            "Running agentic extraction on samples/Nuveen.pdf (this will take ~9 minutes)..."
        )
        cmd = f"idp-cli run-inference --stack-name {stack_name} --dir samples/ --file-pattern Nuveen.pdf --config-version agentic-nuveen --monitor"
        result = run_command(cmd, check=False)

        if result.returncode != 0:
            print("❌ Agentic extraction command failed")
            return {"success": False, "error": "Agentic extraction command failed"}

        batch_id = None
        for line in result.stdout.split("\n"):
            if "Batch ID:" in line:
                batch_id = line.split("Batch ID:")[1].strip()
                break

        if batch_id:
            print(f"Downloading results for batch: {batch_id}")
            result_dir = f"/tmp/result-agentic-{batch_id}"  # nosec B108
            cmd = f"idp-cli download-results --stack-name {stack_name} --batch-id {batch_id} --output-dir {result_dir}"
            run_command(cmd, check=False)

            # Read EVERY section, not `head -1`. Row completeness and section
            # count are separate properties and this step used to conflate them:
            # a classification mis-split (#750) left 193 of 532 rows in
            # sections/1, and the failure was reported as "expected 532 fund
            # items, got 193" — an extraction defect that never happened. Each
            # dimension now fails with its own message so the failure names the
            # subsystem that actually broke.
            cmd = f"find {result_dir} -path '*/sections/*/result.json' -type f"
            find_result = run_command(cmd, check=False)
            result_files = sorted(
                (p for p in find_result.stdout.split("\n") if p.strip()),
                key=lambda p: (
                    int(p.rsplit("/", 2)[-2]) if p.rsplit("/", 2)[-2].isdigit() else 0
                ),
            )

            if not result_files:
                print("❌ Result file not found")
                return {
                    "success": False,
                    "error": "Agentic extraction test failed: result file not found",
                }

            sections = []
            for path in result_files:
                with open(path, "r") as f:
                    sections.append((path, json.load(f)))

            doc_class = sections[0][1].get("document_class", {}).get("type")
            if doc_class == "Estimated2024AnnualTaxableDistributions":
                print(f"  ✓ Document class correct: {doc_class}")
            else:
                print(f"❌ Unexpected document class: {doc_class}")
                return {
                    "success": False,
                    "error": f"Agentic extraction test failed: unexpected document class '{doc_class}'",
                }

            total_funds, per_section = summarize_list_sections(
                sections, "FundInformation"
            )
            for line in per_section:
                print(f"    {line}")

            # Nuveen.pdf is ONE document. More than one section means the
            # classifier split it (boundary detection), which is a different bug
            # from losing rows — and it is silent otherwise, because each section
            # can still be 100% complete and the document still reaches COMPLETED.
            if len(sections) != 1:
                print(
                    f"❌ Classification over-split the document: expected 1 section, got {len(sections)}"
                )
                return {
                    "success": False,
                    "error": (
                        f"Agentic extraction test failed: classification over-split "
                        f"Nuveen.pdf into {len(sections)} sections (expected 1); "
                        f"{'; '.join(per_section)}. This is a document_boundary "
                        f"defect, not an extraction defect - see #750."
                    ),
                }

            if total_funds == 532:
                print(f"  ✓ FundInformation count correct: {total_funds} items")
                print("✅ Agentic extraction test completed successfully")
                return {"success": True}

            print(f"❌ FundInformation count mismatch: expected 532, got {total_funds}")
            return {
                "success": False,
                "error": (
                    f"Agentic extraction test failed: expected 532 fund items, got "
                    f"{total_funds} across {len(sections)} section(s) "
                    f"({'; '.join(per_section)})"
                ),
            }
        else:
            print("❌ Could not extract batch ID from output")
            return {
                "success": False,
                "error": "Agentic extraction test failed: could not extract batch ID",
            }

    except Exception as e:
        print(f"❌ Agentic extraction test failed: {e}")
        return {"success": False, "error": f"Agentic extraction test failed: {str(e)}"}


def test_step9_single_doc_discovery(stack_name):
    """Step 9: Test single-document discovery"""
    print("Step 9: Testing single-document discovery...")

    try:
        sample_file = "samples/insurance_package_single.pdf"
        config_version = "test-discovery"
        print(f"Running discovery on {sample_file}...")
        print(f"Saving to config version: {config_version}")
        print("This will take approximately 3-5 minutes...")

        cmd = f"idp-cli discover --stack-name {stack_name} -d {sample_file} --config-version {config_version}"
        run_command(cmd, check=True, timeout=300)

        print("Verifying discovered class saved to configuration...")

        config_file = "/tmp/discovery-config.yaml"  # nosec B108
        cmd = f"idp-cli config-download --stack-name {stack_name} --config-version {config_version} --output {config_file}"
        run_command(cmd, check=True)

        import yaml

        with open(config_file, "r") as f:
            config_data = yaml.safe_load(f)

        classes = config_data.get("classes", [])
        if len(classes) == 0:
            print(f"❌ No classes found in config version {config_version}")
            return {
                "success": False,
                "error": f"Single-document discovery test failed: no classes found in config version {config_version}",
            }

        discovered_class = classes[0]
        doc_class = discovered_class.get("$id", "Unknown")
        num_properties = len(discovered_class.get("properties", {}))
        print(f"  ✓ Discovered class: {doc_class}")
        print(f"  ✓ Properties: {num_properties} top-level fields")
        print(
            f"✅ Discovery test completed: schema saved to config version {config_version}"
        )
        return {"success": True}

    except Exception as e:
        print(f"❌ Single-document discovery test failed: {e}")
        return {
            "success": False,
            "error": f"Single-document discovery test failed: {str(e)}",
        }


def test_step10_multi_doc_discovery(stack_name):
    """Step 10: Test multi-document discovery"""
    print("Step 10: Testing multi-document discovery...")

    try:
        test_dir = "/tmp/multidoc-test"  # nosec B108
        import shutil

        if os.path.exists(test_dir):
            shutil.rmtree(test_dir)
        os.makedirs(test_dir)

        sample_files = [
            ("samples/w2/W2_XL_input_clean_1000.pdf", "w2_1.pdf"),
            ("samples/w2/W2_XL_input_clean_1001.pdf", "w2_2.pdf"),
            ("samples/bank-statement-multipage.pdf", "bank_statement.pdf"),
            ("samples/insurance_package_single.pdf", "insurance.pdf"),
        ]

        for src, dest_name in sample_files:
            dest = f"{test_dir}/{dest_name}"
            if not os.path.exists(src):
                raise FileNotFoundError(f"Sample file not found: {src}")
            shutil.copy(src, dest)
            if not os.path.exists(dest):
                raise RuntimeError(f"Failed to copy {src} to {dest}")

        copied_files = len(os.listdir(test_dir))
        print(f"  ✓ Copied {copied_files} sample documents to {test_dir}")

        if copied_files != len(sample_files):
            raise RuntimeError(
                f"Expected {len(sample_files)} files but found {copied_files}"
            )

        print(f"Running multi-document discovery on {test_dir}...")
        print("This will take approximately 2-3 minutes...")

        cmd = f"idp-cli discover-multidoc --dir {test_dir} -o /tmp/multidoc-schemas"
        run_command(cmd, check=True, timeout=240)

        cmd = "find /tmp/multidoc-schemas -name '*.json' | wc -l"
        count_result = run_command(cmd, check=True)
        schema_count = (
            int(count_result.stdout.strip()) if count_result.stdout.strip() else 0
        )

        if schema_count == 0:
            print("❌ Multi-document discovery completed but no schemas found")
            return {
                "success": False,
                "error": "Multi-document discovery test failed: no schemas generated",
            }

        print(f"  ✓ Generated {schema_count} schema(s)")

        cmd = "find /tmp/multidoc-schemas -name '*.json' | head -1"
        first_schema = run_command(cmd, check=True).stdout.strip()
        if not first_schema:
            print("❌ Could not find generated schema file")
            return {
                "success": False,
                "error": "Multi-document discovery test failed: could not find generated schema file",
            }

        with open(first_schema, "r") as f:
            schema_json = json.load(f)

        if "$schema" not in schema_json or "properties" not in schema_json:
            print("❌ Generated schema missing required fields ($schema, properties)")
            return {
                "success": False,
                "error": "Multi-document discovery test failed: schema missing required fields",
            }

        print("  ✓ Schema structure validated")
        print("✅ Multi-document discovery test completed")
        return {"success": True}

    except Exception as e:
        print(f"❌ Multi-document discovery test failed: {e}")
        return {
            "success": False,
            "error": f"Multi-document discovery test failed: {str(e)}",
        }


QUICK_START_PROFILE = "integration-quick-start"
QUICK_START_CLASS = "IntegrationPaystub"
QUICK_START_PROMPT = (
    "Employee paystubs that list the employer, the pay period end date, "
    "the gross pay and the net pay"
)
QUICK_START_FIELD_HINTS = ("employer name", "pay period end date", "net pay")
QUICK_START_MODEL = "us.anthropic.claude-sonnet-4-6"
QUICK_START_ATTEMPTS = 2


def quick_start_model(environ: dict | None = None) -> str:
    """The authoring model, swapped for an EU or CA build as an uploaded config is."""
    region_type = _region_type(environ)
    if region_type is None:
        return QUICK_START_MODEL
    return _model_swapper()({"model": QUICK_START_MODEL}, region_type)["model"]


def quick_start_bootstrap_command(stack_name, environ: dict | None = None):
    hints = " ".join(f'--field-hint "{hint}"' for hint in QUICK_START_FIELD_HINTS)
    return (
        f"idp-cli bootstrap --stack-name {stack_name} "
        f'--prompt "{QUICK_START_PROMPT}" --class-name {QUICK_START_CLASS} '
        f"--target-profile {QUICK_START_PROFILE} {hints} "
        f"--model-id {quick_start_model(environ)} --count 1"
    )


def quick_start_profile_problem(config_data):
    """Why a downloaded Quick Start profile is not the one bootstrap was asked for.

    Returns ``None`` when the profile holds the requested class with at least one
    leaf field per hint, nested or not. Field names are the model's choice, so only
    the count is held.
    """
    from idp_common.synthesis.schema_bridge import leaf_field_paths

    classes = (config_data or {}).get("classes") or []
    target = next(
        (
            c
            for c in classes
            if QUICK_START_CLASS in (c.get("$id"), c.get("x-aws-idp-document-type"))
        ),
        None,
    )
    if target is None:
        found = [c.get("$id") for c in classes]
        return f"class {QUICK_START_CLASS} not in profile {QUICK_START_PROFILE} (found {found})"
    fields = leaf_field_paths(target)
    if len(fields) < len(QUICK_START_FIELD_HINTS):
        return (
            f"class {QUICK_START_CLASS} has {len(fields)} field(s), fewer than the "
            f"{len(QUICK_START_FIELD_HINTS)} it was asked for"
        )
    return None


def run_quick_start_bootstrap(stack_name):
    """Run `idp-cli bootstrap`, once more if it fails; return the last problem.

    Authoring is one model call that must return a valid schema, and a failed
    step fails the run, so one retry keeps a single bad response from costing it.
    A suite that has passed its deadline (ABORT_TESTS) is not retried. Returns
    None once a run reports saving the profile.
    """
    saved = f"Config profile: {QUICK_START_PROFILE}"
    problem = None
    for attempt in range(1, QUICK_START_ATTEMPTS + 1):
        try:
            result = run_command(quick_start_bootstrap_command(stack_name), timeout=600)
        except Exception as e:
            if ABORT_TESTS.is_set():
                raise
            problem = str(e)
        else:
            if saved in (result.stdout or ""):
                return None
            problem = (
                f"idp-cli bootstrap did not report saving profile {QUICK_START_PROFILE}"
            )
        print(f"  ⚠️ Bootstrap attempt {attempt} of {QUICK_START_ATTEMPTS}: {problem}")
    return problem


def test_step16_quick_start_bootstrap(stack_name):
    """Step 16: Quick Start's headless path authors a schema and saves a profile.

    `idp-cli bootstrap` shares the schema authoring and profile write the Quick
    Start agent's tools use. It names no starting profile, so the catalog is empty
    and the catalog match does not run. It saves its own profile and never activates
    it, so it is safe in the parallel pool.
    """
    print("Step 16: Testing Quick Start bootstrap (idp-cli bootstrap)...")

    try:
        problem = run_quick_start_bootstrap(stack_name)
        if problem:
            return {
                "success": False,
                "error": f"Quick Start bootstrap test failed: {problem}",
            }

        config_file = "/tmp/quick-start-bootstrap-config.yaml"  # nosec B108
        cmd = (
            f"idp-cli config-download --stack-name {stack_name} "
            f"--config-version {QUICK_START_PROFILE} --output {config_file}"
        )
        run_command(cmd, check=True)

        import yaml

        with open(config_file, "r") as f:
            problem = quick_start_profile_problem(yaml.safe_load(f))
        if problem:
            print(f"❌ {problem}")
            return {
                "success": False,
                "error": f"Quick Start bootstrap test failed: {problem}",
            }

        print(f"  ✓ Profile {QUICK_START_PROFILE} holds class {QUICK_START_CLASS}")
        print("✅ Quick Start bootstrap test completed")
        return {"success": True}

    except Exception as e:
        print(f"❌ Quick Start bootstrap test failed: {e}")
        return {
            "success": False,
            "error": f"Quick Start bootstrap test failed: {str(e)}",
        }


def test_step12_api_rbac(stack_name):
    """Step 12: API RBAC authorization tests (static scan + dynamic matrix).

    Runs sequentially (the only sequential step) because the dynamic harness
    temporarily enables ADMIN_USER_PASSWORD_AUTH on the UI app client and
    restores it — unsafe to interleave with the parallel suite. Creates
    temporary Cognito users, exercises every API op across all roles +
    unauthenticated + token negatives, then tears the users down.
    """
    print("Step 12: API RBAC authorization tests (static + dynamic)...")
    report_dir = "/tmp/api-test-results"  # nosec B108
    region = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
    # IDP_SECTEST_STRICT_INPUT=true: this branch deploys the central dispatcher
    # input-shape validation, so malformed args now get a clean 400 (not a silent
    # 200 or resolver 5xx). Enable strict input-validation so the security suite
    # HARD-FAILS on any op that ISN'T cleanly rejected — turning the new
    # enforcement into a regression gate (was WARN-only / GAP-SEC-INPUT before
    # this feature existed). An env override is honored if already set.
    strict = os.environ.get("IDP_SECTEST_STRICT_INPUT", "true")
    # The matrix's createUser[Admin] cell makes a real create (and so an emailed
    # Cognito invitation) only on the run the nightly primary schedule asked for;
    # every other run makes the validation-only call. See
    # integration_test_deployment.rbac_real_create_requested for the quota.
    real_create = "1" if rbac_real_create_option(read_ci_run_options()) else "0"
    cmd = (
        f"IDP_SECTEST_STRICT_INPUT={strict} {RBAC_REAL_CREATE_ENV}={real_create} "
        f"make api-test STACK_NAME={stack_name} REGION={region} REPORT_DIR={report_dir}"
    )
    result = run_command(cmd, check=False, timeout=1800)
    if result.returncode != 0:
        # The failing cells themselves, so the summary row (and the Slack post
        # read from it) says what failed; the full report is in the build log.
        return {
            "success": False,
            "error": rbac_failure_detail(
                f"{result.stdout or ''}\n{result.stderr or ''}"
            ),
        }
    return {"success": True}


#: A failing cell in `make api-test`'s RESULT block: "✗ op[role]: detail" for a
#: failure, "🛑 op[role]: detail" for a check that could not be run.
_RBAC_CELL = re.compile(r"^(?:✗|🛑)\s+(\S+?\[[^\]]*\]):")
_RBAC_TOTALS = re.compile(r"^(\d+) checks: .*\((\d+) hard fail\)$")


def rbac_failure_detail(output):
    """One line naming what made `make api-test` fail.

    The dynamic matrix prints its failing cells after "=== RESULT ===" and ends
    with a totals line; this names the first two cells and counts the rest. Only
    the ``op[role]`` names are quoted: this text reaches the summary, the failure
    email and Slack. With no RESULT block (the static scan or the harness itself
    failed) it says so and points at the build log rather than quoting raw
    output, which could carry an identifier from the stack under test.
    """
    cells, totals, in_result = [], None, False
    for line in (output or "").splitlines():
        text = line.strip()
        if text == "=== RESULT ===":
            cells, totals, in_result = [], None, True
            continue
        if not in_result:
            continue
        cell = _RBAC_CELL.match(text)
        if cell:
            cells.append(cell.group(1))
            continue
        found = _RBAC_TOTALS.match(text)
        if found:
            totals = found.groups()
            in_result = False
    if cells:
        named = ", ".join(cells[:2])
        if len(cells) > 2:
            named += f" +{len(cells) - 2} more"
        if totals:
            named += f" ({totals[1]} hard fail of {totals[0]} checks)"
        return f"API RBAC matrix: {named}"
    return (
        "API RBAC static scan or harness failed before the matrix reported "
        "(see the build log)"
    )


def test_step11_test_compare(stack_name):
    """Step 11: Test Compare - Compare results from multiple test runs using idp-cli test-compare"""
    print("Step 11: Testing test-compare command...")

    try:
        cf_client = boto3.client("cloudformation")
        stack_response = cf_client.describe_stacks(StackName=stack_name)
        outputs = stack_response["Stacks"][0].get("Outputs", [])

        test_set_bucket = None
        for output in outputs:
            if output["OutputKey"] == "S3TestSetBucketName":
                test_set_bucket = output["OutputValue"]
                break

        if not test_set_bucket:
            return skipped_step("S3TestSetBucketName not found in stack outputs")

        s3_client = boto3.client("s3")
        try:
            try:
                response = s3_client.list_objects_v2(
                    Bucket=test_set_bucket, Delimiter="/", MaxKeys=10
                )
            except Exception as e:  # noqa: BLE001 - kept green, as before
                # Not a skip: the stack published this bucket, so a refused
                # listing may be a deployment defect rather than nothing to run.
                return warned_step(f"could not list the test set bucket: {e}")
            test_sets = [
                prefix["Prefix"].rstrip("/")
                for prefix in response.get("CommonPrefixes", [])
            ]

            if not test_sets:
                return skipped_step(f"no test sets found in {test_set_bucket}")

            print(f"Found test sets: {', '.join(test_sets)}")

            test_set_name = None
            for preferred in ["fake-w2", "realkie-fcc-verified"]:
                if preferred in test_sets:
                    test_set_name = preferred
                    break
            if not test_set_name:
                test_set_name = test_sets[0]

            print(
                f"Running 2 test inferences against test set: {test_set_name} (limited to 2 documents each)"
            )

            # Run first test inference
            test_run_ids = []
            for i in range(2):
                print(f"\nRunning test inference {i + 1}/2...")
                cmd = f"idp-cli run-inference --stack-name {stack_name} --test-set {test_set_name} --config-version {test_set_name} --context 'CI/CD test-compare test {i + 1}' --number-of-files 2"
                result = run_command(cmd, check=False)

                if result.returncode != 0:
                    print(f"⚠️  Test inference {i + 1} failed")
                    return {
                        "success": False,
                        "error": f"Test inference {i + 1} failed for test-compare",
                    }

                # Extract test run ID from output
                test_run_id = None
                for line in result.stdout.split("\n"):
                    if "Test run started:" in line:
                        test_run_id = line.split("Test run started:")[1].strip()
                        break

                if not test_run_id:
                    print(f"⚠️  Could not extract test run ID {i + 1} from output")
                    return {
                        "success": False,
                        "error": f"Could not extract test run ID {i + 1}",
                    }

                test_run_ids.append(test_run_id)
                print(f"Test run {i + 1} ID: {test_run_id}")

                # Wait for test run to complete before starting next one.
                # 600s, matching Step 7's budget for the same fake-w2 test set:
                # the wait spans queue -> OCR -> classify -> extract -> assess ->
                # evaluate, and since eda68b256 moved this step into the parallel
                # pool it competes with Steps 3-10/13-14 on the shared stack. The
                # inherited 300s was tuned when it ran sequentially with the
                # stack to itself and times out under that contention (a 2-doc
                # run was still in flight at 303s while Step 7's 3-doc run on the
                # same test set was likewise unfinished at 305s).
                print(f"Waiting for test run {i + 1} to complete...")
                cmd = f"idp-cli test-result --stack-name {stack_name} --test-run-id {test_run_id} --wait --timeout 600"
                result = run_command(cmd, check=False)

                if result.returncode != 0:
                    print(f"⚠️  Test run {i + 1} completion check failed")
                    return {
                        "success": False,
                        "error": f"Test run {i + 1} completion failed",
                    }

            # Compare the two test runs and save to JSON for validation
            print(f"\nComparing test runs: {', '.join(test_run_ids)}")

            # Create temp directory for comparison output
            import tempfile

            with tempfile.TemporaryDirectory() as tmpdir:
                cmd = f"idp-cli test-compare --stack-name {stack_name} --test-run-ids '{','.join(test_run_ids)}' --output-dir {tmpdir}"
                result = run_command(cmd, check=False)

                if result.returncode != 0:
                    print("❌ test-compare command failed")
                    return {"success": False, "error": "test-compare command failed"}

                # Find and load the comparison JSON file
                comparison_files = [
                    f
                    for f in os.listdir(tmpdir)
                    if f.startswith("comparison-") and f.endswith(".json")
                ]

                if not comparison_files:
                    print("⚠️  No comparison JSON file generated")
                    return {
                        "success": False,
                        "error": "No comparison JSON file generated",
                    }

                comparison_file = os.path.join(tmpdir, comparison_files[0])

                with open(comparison_file, "r") as f:
                    comparison_data = json.load(f)

                # Validate JSON structure contains expected data
                if "metrics" not in comparison_data:
                    print("⚠️  Comparison data missing 'metrics' field")
                    return {
                        "success": False,
                        "error": "Comparison data missing 'metrics' field",
                    }

                metrics = comparison_data["metrics"]

                # Verify both test runs are in metrics
                missing_runs = [tid for tid in test_run_ids if tid not in metrics]
                if missing_runs:
                    print(
                        f"⚠️  Test runs missing from comparison: {', '.join(missing_runs)}"
                    )
                    return {
                        "success": False,
                        "error": f"Test runs missing from comparison: {', '.join(missing_runs)}",
                    }

                # Verify each test run has required metric fields
                required_metrics = ["overallAccuracy", "totalCost"]
                for test_run_id in test_run_ids:
                    run_metrics = metrics[test_run_id]
                    missing_metrics = [
                        m for m in required_metrics if m not in run_metrics
                    ]

                    if missing_metrics:
                        print(
                            f"⚠️  Test run {test_run_id} missing metrics: {', '.join(missing_metrics)}"
                        )
                        return {
                            "success": False,
                            "error": f"Test run missing metrics: {', '.join(missing_metrics)}",
                        }

                print("  ✓ Comparison JSON contains both test runs")
                print("  ✓ All required metrics present")
                print("✅ test-compare test completed successfully")
                return {"success": True}

        except Exception as e:  # noqa: BLE001 - kept green, as before
            # The step started (the bucket was listed above), so a crash
            # here is a step that ran and did not finish: a warning.
            return warned_step(f"the step raised before it finished: {e}")

    except Exception as e:
        print(f"❌ test-compare test failed: {e}")
        return {"success": False, "error": f"test-compare test failed: {str(e)}"}


def test_step13_permission_boundaries(stack_name):
    """Verify the deployed IAM roles actually carry the permissions boundary.

    Every deploy here now passes a non-empty PermissionsBoundaryArn — the CFN
    service role denies iam:CreateRole for a role that lacks the boundary it was
    created with — so the template's HasPermissionsBoundary condition should
    attach that boundary to every AWS::IAM::Role it creates. This is the only
    place that behavior is asserted end-to-end, and it closes a real gap: a
    template change that drops the PermissionsBoundary from a role would
    otherwise ship silently.

    Read-only IAM (list stack role resources + iam:GetRole), safe in the
    parallel pool. Samples up to 25 roles to bound API calls. Fails if any
    checked role is missing its boundary.
    """
    print("Step 13: Verifying IAM permissions boundaries are attached...")
    try:
        cf = boto3.client("cloudformation", config=_THROTTLE_RETRY_CONFIG)
        iam = boto3.client("iam", config=_THROTTLE_RETRY_CONFIG)

        # Collect AWS::IAM::Role physical ids from the stack + its nested stacks.
        role_names = []
        stacks_to_scan = [stack_name]
        scanned = set()
        while stacks_to_scan:
            sn = stacks_to_scan.pop()
            if sn in scanned:
                continue
            scanned.add(sn)
            paginator = cf.get_paginator("list_stack_resources")
            for page in paginator.paginate(StackName=sn):
                for r in page.get("StackResourceSummaries", []):
                    rtype = r.get("ResourceType")
                    if rtype == "AWS::IAM::Role":
                        pid = r.get("PhysicalResourceId")
                        if pid:
                            role_names.append(pid)
                    elif rtype == "AWS::CloudFormation::Stack":
                        nested = r.get("PhysicalResourceId")
                        if nested:
                            stacks_to_scan.append(nested)

        if not role_names:
            return {"success": False, "error": "No IAM roles found in stack to check"}

        sample = role_names[:25]
        missing = []
        checked = 0
        for rn in sample:
            try:
                role = iam.get_role(RoleName=rn)["Role"]
            except Exception:  # noqa: BLE001 — role may be a path/ARN edge case
                continue
            checked += 1
            if not role.get("PermissionsBoundary"):
                missing.append(rn)

        if checked == 0:
            return {
                "success": False,
                "error": "Could not read any role for boundary check",
            }
        if missing:
            return {
                "success": False,
                "error": (
                    f"{len(missing)}/{checked} sampled roles missing a "
                    f"PermissionsBoundary (e.g. {missing[0]})"
                ),
            }
        print(
            f"✅ All {checked} sampled IAM roles carry a permissions boundary "
            f"(of {len(role_names)} total)"
        )
        return {"success": True}
    except Exception as e:  # noqa: BLE001
        print(f"❌ Permission-boundary check failed: {e}")
        return {"success": False, "error": f"Permission-boundary check failed: {e}"}


# Tracking statuses at which step 15 stops waiting for a document. They are the
# ones `terminal_document_status` can produce for a finished execution (including
# HITL_IN_PROGRESS, where a document whose abort did not take waits for a
# reviewer indefinitely), FAILED written at ingest by a reject mapping, ABORTED
# written by `abortWorkflow`, and the malware gate's QUARANTINED and
# MALWARE_SCAN_FAILED.
_CPM_SETTLED_STATUSES = frozenset(
    {
        "COMPLETED",
        "FAILED",
        "ABORTED",
        "REJECTED",
        "REDACTED_SUPERSEDED",
        "HITL_IN_PROGRESS",
        "QUARANTINED",
        "MALWARE_SCAN_FAILED",
    }
)
# The abort is one synchronous resolver call (Timeout: 60). Read for longer than
# the function can run, and do not retry: a retried abort holds the `finally`
# for minutes before the mappings are dropped. A missed abort leaves a document
# unsettled, and the cleanup then leaves what it reads in place rather than
# failing it.
_CPM_ABORT_CLIENT_CONFIG = _BotoConfig(
    read_timeout=120, connect_timeout=10, retries={"total_max_attempts": 1}
)
# Bound on waiting for step 15's aborted documents to settle before cleanup.
_CPM_SETTLE_TIMEOUT_SECONDS = 300
_CPM_SETTLE_POLL_SECONDS = 10


#: The nested API resolver stack's logical id in template.yaml, and the abort
#: resolver's logical id inside it. Held against both templates by
#: scripts/tests/test_resolver_direct_invoke_wiring.py, since a rename would
#: otherwise leave this step unable to abort anything while still passing.
_CPM_API_STACK = "APIRESOLVERSTACK"
_CPM_API_STACK_BEFORE_APPSYNC_REMOVAL = "APPSYNCSTACK"
_CPM_ABORT_FUNCTION = "AbortWorkflowResolverFunction"


def _cpm_abort_function(cf, stack_name):
    """Physical name of the stack's `abortWorkflow` resolver Lambda, or None.

    The function is a resource of the nested API resolver stack (`APIRESOLVERSTACK`;
    `APPSYNCSTACK` on stacks deployed before the AppSync removal). It has no stack
    output, so it is read from the nested stack's resources.
    """
    for page in cf.get_paginator("list_stack_resources").paginate(StackName=stack_name):
        for r in page.get("StackResourceSummaries", []):
            if r.get("ResourceType") == "AWS::CloudFormation::Stack" and r.get(
                "LogicalResourceId"
            ) in (_CPM_API_STACK, _CPM_API_STACK_BEFORE_APPSYNC_REMOVAL):
                detail = cf.describe_stack_resource(
                    StackName=r["PhysicalResourceId"],
                    LogicalResourceId=_CPM_ABORT_FUNCTION,
                )
                return detail["StackResourceDetail"]["PhysicalResourceId"]
    return None


def _cpm_invoke_abort(lam, function_name, keys):
    """Abort `keys` through the product's own `abortWorkflow` resolver.

    A direct invoke carries no `identity`, which the resolver admits on IAM (the
    same route `abortTestRuns` and the SDK use), so this needs no Cognito token.
    The resolver does what the UI's abort does: a QUEUED document is written
    ABORTED, conditionally, so the queue processor refuses to start it; a running
    one has its execution stopped and is written ABORTED. Reimplementing that here
    would be a second copy of a race the resolver already handles (#1612).

    Never raises: an abort that could not be made leaves the settle wait to report
    the document as still in flight.
    """
    try:
        response = lam.invoke(
            FunctionName=function_name,
            InvocationType="RequestResponse",
            Payload=json.dumps(
                {
                    "info": {"fieldName": "abortWorkflow"},
                    "arguments": {"objectKeys": keys},
                }
            ),
        )
        body = response["Payload"].read()
        result = json.loads(body) if body else {}
        if response.get("FunctionError"):
            print(f"  ⚠️  abortWorkflow raised: {result}")
            return
        print(f"  {result.get('message', 'abortWorkflow returned no message')}")
        # A document that already finished is reported as not abortable, which
        # is expected here and needs no action.
        for err in result.get("errors") or []:
            print(f"    {err}")
    except Exception as e:  # noqa: BLE001
        print(f"  ⚠️  could not invoke abortWorkflow: {e}")


def _cpm_settle(
    keys,
    *,
    observe,
    timeout,
    interval,
    clock=time.monotonic,
    sleep=time.sleep,
    stop=lambda: False,
):
    """Wait, bounded, until every key's document has stopped moving.

    `observe(key)` returns `(status, execution_arn, execution_status)`: the
    tracking row's ObjectStatus (None with no row), its WorkflowExecutionArn and
    that execution's Step Functions status (both None when it never started). A
    document is settled when its status is terminal and its execution, if any, is
    no longer RUNNING -- an ABORTED row alone is not enough, because the resolver
    writes ABORTED even when its StopExecution call failed.

    Returns `(unsettled, keep_rows)`. `unsettled` describes every document still
    in flight when the bound was hit, or when `stop()` (the run's ABORT_TESTS)
    turned true; it is reported, never failed on, since the step asserts routing
    only. `keep_rows` holds the documents aborted before any execution started
    (ABORTED with no execution), which happens in two ways, and in both the row
    is what refuses them later:

    * held at the malware gate (MALWARE_SCANNING, the integration deploy's
      default): no message is on the queue yet, and the ABORTED row is what
      stops the scan verdict from admitting the document;
    * QUEUED, with scanning off: the message may still be on the queue, and the
      queue processor refuses to start a document only while its row reads
      ABORTED.

    With no row at all either path starts the document, and it then fails at OCR
    on the deleted object. Those rows must be left in place.
    """
    deadline = clock() + timeout
    pending = list(keys)
    keep_rows = set()
    last = {}
    while True:
        still = []
        for key in pending:
            try:
                status, arn, execution_status = observe(key)
            except Exception as e:  # noqa: BLE001
                last[key] = f"unreadable ({e})"
                still.append(key)
                continue
            last[key] = f"status={status!r} execution={execution_status!r}"
            if status is None:
                continue  # no row: nothing was ingested, nothing to wait for
            if status in _CPM_SETTLED_STATUSES and execution_status != "RUNNING":
                if status == "ABORTED" and not arn:
                    keep_rows.add(key)
                continue
            still.append(key)
        pending = still
        if not pending or clock() >= deadline or stop():
            break
        sleep(interval)
    return [f"{key}: {last[key]}" for key in pending], keep_rows


def test_step15_config_prefix_mappings(stack_name):
    """Verify a config prefix mapping actually routes a document at ingest.

    This is the one layer the offline suites structurally cannot reach. The
    precedence rules are exhaustively covered as a pure function, and each Lambda's
    wiring is covered with the resolver stubbed -- but the thing that failed in
    practice was the COMPOSITION: a mapping as the API stores it, against the key an
    upload actually creates, resolved by the real ingest Lambda. A deployment whose
    three mappings were all saved without a trailing slash resolved every upload by
    its own tag with no mapping applied, and every layer was individually correct.

    What this asserts, per conflict mode, with and without an upload tag:

      bob1/ (mapping)  untagged -> the mapping's profile
                       tagged   -> the mapping's profile, tag overridden
      bob2/ (metadata) tagged   -> the tag's profile, mapping deferred
      bob3/ (reject)   tagged   -> the document is FAILED, with a reason

    Reads the tracking row rather than waiting for extraction: resolution happens in
    `queue_sender` when the object lands, so the provenance fields are the thing
    under test and they are written seconds after upload. That keeps this step cheap
    enough for the parallel pool while still exercising a real S3 event, a real
    DynamoDB mapping item and the real resolver.

    Mappings are written through `PrefixMappingStore` -- the same code path
    `putConfigPrefixMapping` uses -- so this needs no Cognito token. Cleans up its
    mappings, objects and tracking rows on the way out, including on failure, so a
    reject mapping cannot be left behind to fail an unrelated step. Before deleting
    anything its documents read, it aborts them through `abortWorkflow` and waits
    (bounded) for them to settle, so they end ABORTED rather than FAILED.
    """
    print("Step 15: Testing config prefix mappings end to end...")

    from idp_common.config.prefix_mappings import PrefixMappingStore

    outputs = _stack_outputs(stack_name)
    input_bucket = outputs.get("S3InputBucketName")
    tracking_table = outputs.get("TrackingTableName")
    if not input_bucket or not tracking_table:
        return {
            "success": False,
            "error": "stack outputs lack S3InputBucketName or TrackingTableName",
        }

    cf = boto3.client("cloudformation", config=_THROTTLE_RETRY_CONFIG)
    config_table = None
    for page in cf.get_paginator("list_stack_resources").paginate(StackName=stack_name):
        for r in page.get("StackResourceSummaries", []):
            if (
                r.get("ResourceType") == "AWS::DynamoDB::Table"
                and r.get("LogicalResourceId") == "ConfigurationTable"
            ):
                config_table = r.get("PhysicalResourceId")
    if not config_table:
        return {"success": False, "error": "could not locate the ConfigurationTable"}

    s3 = boto3.client("s3", config=_THROTTLE_RETRY_CONFIG)
    ddb = boto3.client("dynamodb", config=_THROTTLE_RETRY_CONFIG)
    store = PrefixMappingStore(
        boto3.resource("dynamodb", config=_THROTTLE_RETRY_CONFIG).Table(config_table)
    )

    run = f"cpm-{int(time.time())}"
    # ⚠️ The two profiles must DIFFER, and the mapping's must EXIST.
    #
    # If they were the same name the resolver would see agreement rather than a
    # conflict -- deliberately not a conflict -- so `metadata` precedence would
    # resolve to `prefix-mapping` and this step would assert its way to a false
    # pass. And if the MAPPING's profile did not exist the resolver would flag it
    # unresolvable and fall through, which looks the same from the tracking row as
    # a mapping that never matched: the exact confusion this step exists to detect.
    #
    # So the mapping gets a per-run profile created here, and the tag gets
    # `default`, which every deployment has. The tag's profile is not existence-
    # checked by the resolver (only the mapping's is), but using a real one keeps
    # the `metadata`-precedence document processable rather than leaving a
    # deliberately-broken workflow behind on a shared stack.
    mapped_profile = f"{run}-mapped"
    tagged_profile = "default"
    prefixes = {}
    uploaded = []
    # The reject-mode tagged upload is FAILED at ingest by design; it has no
    # workflow to stop.
    rejected_by_design = set()
    created_profile = False

    def _row(key, attempts=30):
        """The tracking row for one key, once ingest has written it."""
        for _ in range(attempts):
            item = ddb.get_item(
                TableName=tracking_table,
                Key={"PK": {"S": f"doc#{key}"}, "SK": {"S": "none"}},
            ).get("Item")
            if item and ("ConfigSource" in item or "ObjectStatus" in item):
                return item
            time.sleep(4)
        return None

    try:
        sample = os.path.join("samples", "lending_package.pdf")
        if not os.path.exists(sample):
            return {"success": False, "error": f"missing sample document {sample}"}
        with open(sample, "rb") as fh:
            body = fh.read()

        # A real second profile, through the product's own path.
        cmd = (
            f"idp-cli config-upload --stack-name {stack_name} "
            f"--config-file {regional_config_file('config_library/unified/lending-package-sample/config.yaml')} "
            f"--config-version {mapped_profile}"
        )
        run_command(cmd)
        created_profile = True
        print(f"  created profile {mapped_profile}")

        for n, mode in enumerate(["mapping", "metadata", "reject"], start=1):
            prefix = f"{run}-bob{n}/"
            prefixes[prefix] = mode
            store.put(
                prefix,
                mapped_profile,
                metadata_precedence=mode,
                description=f"integration step 15 ({mode})",
                actor="codebuild@integration",
            )
        print(f"  created 3 mappings under {run}-bob1..3/")

        # One untagged and one tagged upload per prefix.
        for prefix, mode in prefixes.items():
            for name, metadata in (
                ("untagged.pdf", {}),
                ("tagged.pdf", {"config-version": tagged_profile}),
            ):
                key = f"{prefix}{name}"
                kwargs = {"Bucket": input_bucket, "Key": key, "Body": body}
                if metadata:
                    kwargs["Metadata"] = metadata
                s3.put_object(**kwargs)
                uploaded.append(key)
                if mode == "reject" and metadata:
                    rejected_by_design.add(key)
        print(f"  uploaded {len(uploaded)} documents")

        failures = []
        for prefix, mode in prefixes.items():
            for name in ("untagged.pdf", "tagged.pdf"):
                key = f"{prefix}{name}"
                item = _row(key)
                if not item:
                    failures.append(f"{key}: no tracking row appeared")
                    continue
                source = (item.get("ConfigSource") or {}).get("S")
                recorded_prefix = (item.get("ConfigMappingPrefix") or {}).get("S")
                status = (item.get("ObjectStatus") or {}).get("S")
                reason = (item.get("ConfigAssignmentError") or {}).get("S")

                tagged = name == "tagged.pdf"
                if mode == "reject" and tagged:
                    # The one combination that must NOT process.
                    if source != "rejected" or status != "FAILED" or not reason:
                        failures.append(
                            f"{key}: a reject mapping should fail the document with "
                            f"a reason, got source={source!r} status={status!r} "
                            f"reason={reason!r}"
                        )
                elif mode == "metadata" and tagged:
                    if source != "metadata":
                        failures.append(
                            f"{key}: the mapping should have deferred to the "
                            f"upload's tag, got source={source!r}"
                        )
                    elif recorded_prefix != prefix:
                        failures.append(
                            f"{key}: the mapping prefix must be recorded even when "
                            f"the mapping LOSES, got {recorded_prefix!r}"
                        )
                else:
                    # Every other combination: the mapping decided.
                    if source != "prefix-mapping":
                        failures.append(
                            f"{key}: expected the mapping to apply "
                            f"({mode}, tagged={tagged}), got source={source!r} "
                            f"prefix={recorded_prefix!r} -- a mapping saved without "
                            f"its trailing slash matches nothing and looks like this"
                        )
                    elif recorded_prefix != prefix:
                        failures.append(
                            f"{key}: wrong mapping recorded, {recorded_prefix!r}"
                        )

        if failures:
            return {
                "success": False,
                "error": "config prefix mapping routing is wrong: "
                + "; ".join(failures),
            }

        print("  ✓ all 6 combinations routed as configured")
        return {"success": True}

    except Exception as e:
        return {"success": False, "error": f"Config prefix mapping check failed: {e}"}
    finally:
        # Stop this step's own documents BEFORE deleting anything they read. The
        # routing assertion is done seconds after upload, while five of the six
        # are still queued or running; deleting their object, row and profile
        # under them used to fail each one at OCRStep, and every nightly then
        # reported those failures as noise for the failure analyst to explain.
        # Aborted executions end ABORTED, which the failure report does not list
        # (it reads FAILED executions only).
        to_stop = [k for k in uploaded if k not in rejected_by_design]
        if to_stop:
            try:
                abort_fn = _cpm_abort_function(cf, stack_name)
                if not abort_fn:
                    print("  ⚠️  no abortWorkflow resolver found; not aborting")
            except Exception as e:  # noqa: BLE001
                abort_fn = None
                print(f"  ⚠️  could not locate the abortWorkflow resolver: {e}")
            if abort_fn:
                print(f"  aborting {len(to_stop)} documents through abortWorkflow")
                try:
                    lam = boto3.client("lambda", config=_CPM_ABORT_CLIENT_CONFIG)
                except Exception as e:  # noqa: BLE001 - never replace the result
                    lam = None
                    print(f"  ⚠️  could not create a Lambda client: {e}")
                if lam is not None:
                    _cpm_invoke_abort(lam, abort_fn, to_stop)
        # Drop the mappings next, straight after the abort and before the wait.
        # Their prefixes are run-scoped, so no other step's upload can match
        # them meanwhile, and resolution happened at ingest, so in-flight
        # documents no longer read them.
        for prefix in prefixes:
            try:
                store.delete(prefix)
            except Exception as e:  # noqa: BLE001
                print(f"  ⚠️  could not delete mapping {prefix}: {e}")
        keep_rows = set()
        in_flight = set()
        sfn = None
        if to_stop:
            try:
                sfn = boto3.client("stepfunctions", config=_THROTTLE_RETRY_CONFIG)
            except Exception as e:  # noqa: BLE001 - never replace the result
                print(f"  ⚠️  could not create a Step Functions client: {e}")
        if to_stop and sfn is not None:

            def _observe(key):
                item = (
                    ddb.get_item(
                        TableName=tracking_table,
                        Key={"PK": {"S": f"doc#{key}"}, "SK": {"S": "none"}},
                        ConsistentRead=True,
                    ).get("Item")
                    or {}
                )
                status = (item.get("ObjectStatus") or {}).get("S")
                arn = (item.get("WorkflowExecutionArn") or {}).get("S")
                execution_status = (
                    sfn.describe_execution(executionArn=arn).get("status")
                    if arn
                    else None
                )
                return status, arn, execution_status

            unsettled, keep_rows = _cpm_settle(
                to_stop,
                observe=_observe,
                timeout=_CPM_SETTLE_TIMEOUT_SECONDS,
                interval=_CPM_SETTLE_POLL_SECONDS,
                stop=ABORT_TESTS.is_set,
            )
            if unsettled:
                # An unsettled document was not stopped -- its abort did not take,
                # or the wait was cut short -- so it may still start or be running.
                # Deleting what it reads would fail it at OCR, the failure this
                # cleanup exists to prevent, so its object, its row and the
                # profile are left for the stack teardown instead.
                in_flight = {entry.split(": ", 1)[0] for entry in unsettled}
                print(
                    f"  ⚠️  {len(unsettled)} documents were still in flight; leaving "
                    f"their objects, rows and profile {mapped_profile} for the stack "
                    f"teardown (routing was already asserted): " + "; ".join(unsettled)
                )
        for key in uploaded:
            if key in in_flight:
                continue
            try:
                s3.delete_object(Bucket=input_bucket, Key=key)
                # A document aborted before any execution started keeps its
                # ABORTED row: it is what refuses the scan verdict's admission
                # (held at the malware gate) or the queued message (scanning
                # off); see _cpm_settle. The row goes with the stack.
                if key not in keep_rows:
                    ddb.delete_item(
                        TableName=tracking_table,
                        Key={"PK": {"S": f"doc#{key}"}, "SK": {"S": "none"}},
                    )
            except Exception as e:  # noqa: BLE001
                print(f"  ⚠️  could not clean up {key}: {e}")
        # Last, and only after the mappings are gone: `deleteConfigVersion` refuses
        # while a mapping still names the profile, which is a guard this feature
        # adds and which this cleanup order respects rather than fights.
        if created_profile and not in_flight:
            try:
                ddb.delete_item(
                    TableName=config_table,
                    Key={"Configuration": {"S": f"Config#{mapped_profile}"}},
                )
            except Exception as e:  # noqa: BLE001
                print(f"  ⚠️  could not delete profile {mapped_profile}: {e}")


# ---------------------------------------------------------------------------
# Step 14: pipeline hooks (preprocessing / postprocessing)
# ---------------------------------------------------------------------------
#
# The pipeline-hook mechanism — the platform's supported way for a feature or an
# admin to inject business logic into document processing — had NO end-to-end
# coverage before this step, at any of its seven extension points. Unit tests
# cover the dispatcher with fakes, but nothing exercised the parts that only
# exist on a real stack:
#
#   * the real dispatcher Lambda reading a hook out of a real config version,
#   * `UpdateSchemaConfigG2` actually publishing the hook config sections, so the
#     fields an admin edits exist in the deployed schema,
#   * a hook Lambda cleared by the dispatcher's tag/name IAM condition,
#   * a hook's `updatedDocument` surviving into the PERSISTED document (the
#     tracking row), not just the state machine's output.
#
# It is a genuine gap rather than a theoretical one: a hook that silently never
# fires looks identical to one that ran and decided to do nothing — the workflow
# still succeeds, the document still reaches COMPLETED, and the hook Lambda
# writes no logs. That exact failure mode shipped once already (#599).
#
# The test is deliberately self-contained: it creates its own hook Lambda + role,
# registers the hook in its OWN config version (never the active one, so it
# cannot disturb the parallel steps sharing this stack), processes one document
# pinned to that version, then deletes everything it made. A leftover hook ARN
# would be actively harmful — a stale ARN at a flat point with onError:fail fails
# every subsequent document — so teardown runs in a `finally`.
# Naming here has to satisfy TWO different IAM policies at once, which is why it
# is not simply `GENAIIDP-*`:
#
#   * The CI CodeBuild role (scripts/sdlc/cfn/codepipeline-s3.yml) scopes its
#     `iam:*` to `role/idp-*` and its `lambda:*` to `function:idp-*`. A
#     `GENAIIDP-` prefixed role or function is AccessDenied — which is exactly
#     how this step first failed in the pipeline.
#   * The host dispatcher (patterns/unified/template.yaml) will only invoke a
#     hook that EITHER is named `GENAIIDP-*` OR carries the `idp:feature-id` tag.
#
# So the resources are named `idp-*` for the CI role, and the dispatcher is
# satisfied via the TAG path instead of the name path. That is also the more
# representative test: tagging is how installed Feature Platform features clear
# the check, while the `GENAIIDP-*` name is the admin escape hatch.
_HOOK_FN_PREFIX = "idp-citest-hook"
_HOOK_FEATURE_ID = "ci-hook-test"  # value of the idp:feature-id tag

# Marker the hook writes into the document; asserted in the persisted document.
_HOOK_MARKER_KEY = "ci_hook_marker"

# The error name a failing `onError: fail` hook surfaces as. It is the exception
# class name raised by the dispatcher (patterns/unified/src/pipeline_hooks_function/
# hook_errors.py) — Step Functions matches a Lambda task error by the function
# error payload's `errorType`, which the Python runtime sets to the class
# `__name__` — and it is also the `Error` of the Fail states the hook catchers
# route to. The offline tests tie those two spellings together; this constant is
# the third, checked against a real execution.
_HOOK_FATAL_ERROR = "HookFatalError"

# Config version + hook point for the onError:fail phase. postOcr is deliberate:
# it is one of the six post-step points whose States.ALL catcher routes to the
# point's policy step, which continues forward only when no hook there gates, so
# the fail policy is tested where it used to be swallowed; and aborting there costs
# only OCR (no Bedrock classification/extraction spend).
_HOOK_FAIL_CONFIG_VERSION = "test-pipeline-hooks-fail"

# Inline source for the test hook. Uses `idp_common.hooks` — the documented
# helper pair — so this doubles as a check that the published contract works
# against a real stack (a hook built by hand would test our own scaffolding
# instead of the API we tell feature authors to use).
_HOOK_SOURCE = '''
import os
from idp_common.hooks import load_hook_document, updated_document_result

MARKER_KEY = os.environ["MARKER_KEY"]


def lambda_handler(event, context):
    """Mutate the document so the test can prove the hook ran AND that its
    change propagated. Reads its own settings from `args`, like a real hook.

    The marker goes into a SECTION's `attributes` (and `summary_report_uri` as a
    document-level backstop) because those are fields `Document.to_dict()`
    actually serializes. Note `Document.metadata` is a runtime-only field that
    to_dict() drops entirely — writing the marker there looks correct and
    silently never persists.
    """
    # WORKING_BUCKET is required to resolve the COMPRESSED document reference the
    # dispatcher hands over at postprocessing; load_hook_document raises without
    # it. Read explicitly so a missing env var fails with a clear message here
    # rather than deep inside idp_common.
    working_bucket = os.environ.get("WORKING_BUCKET") or ""
    if not working_bucket:
        raise RuntimeError(
            "WORKING_BUCKET is not set on this hook Lambda; a compressed "
            "document reference cannot be resolved"
        )
    args = {a["key"]: a.get("value") for a in (event.get("args") or [])}
    point = event.get("hookPoint")

    # Deliberate failure path, used by the onError:fail phase (#919). Raised
    # BEFORE anything else so the failure is unambiguously this and not an S3 or
    # import problem: the dispatcher must turn it into HookFatalError, and the
    # hook state's FIRST catcher must abort the document rather than leave it to
    # the States.ALL route through the policy step.
    if str(args.get("fail", "")).lower() == "true":
        raise RuntimeError(f"ci-hook deliberate failure at {point} (onError:fail test)")

    document = load_hook_document(event, working_bucket=working_bucket)

    marker = {
        "hookPoint": point,
        "note": args.get("note", ""),
        # Proves the hook saw a real, populated document rather than a stub.
        "saw_sections": len(document.sections or []),
        "saw_status": str(getattr(document, "status", "")),
        # HITL fields are omitted when falsy, so absent == no HITL.
        "saw_hitl_status": (event.get("document") or {}).get("hitl_status"),
    }

    # postprocessing runs last, so only its marker is the final persisted value;
    # tag the document-level field with the point so the assertion can tell which
    # hook wrote it.
    document.summary_report_uri = f"{MARKER_KEY}:{point}"

    # Section attributes are what a real hook mutates, and they round-trip.
    # `setdefault`-style write so an existing extraction result is preserved.
    for section in document.sections or []:
        if section.attributes is None:
            section.attributes = {}
        if isinstance(section.attributes, dict):
            section.attributes[MARKER_KEY] = marker
            break

    return updated_document_result(
        document,
        working_bucket=working_bucket,
        ciHookRan=True,
        ciHookPoint=point,
    )
'''


def _hook_iam_role(iam, role_name):
    """Create (idempotently) an execution role for the test hook Lambda.

    Needs basic logs plus read/write on the working bucket: `load_hook_document`
    resolves a compressed reference from S3, and `updated_document_result` may
    spill a large document back.
    """
    trust = json.dumps(
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Principal": {"Service": "lambda.amazonaws.com"},
                    "Action": "sts:AssumeRole",
                }
            ],
        }
    )
    # Every call goes through `_retry_transient_aws_call`: the account-wide IAM
    # mutating-call rate is shared with every other run's setup and teardown, and
    # a throttle here used to fail the whole step. A retried CreateRole whose
    # first attempt landed answers EntityAlreadyExists, which reads the role.
    try:
        role_arn = _retry_transient_aws_call(
            lambda: iam.create_role(RoleName=role_name, AssumeRolePolicyDocument=trust)
        )["Role"]["Arn"]
    except iam.exceptions.EntityAlreadyExistsException:
        role_arn = _retry_transient_aws_call(lambda: iam.get_role(RoleName=role_name))[
            "Role"
        ]["Arn"]
    _retry_transient_aws_call(
        lambda: iam.attach_role_policy(
            RoleName=role_name,
            PolicyArn="arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
        )
    )
    _retry_transient_aws_call(
        lambda: iam.put_role_policy(
            RoleName=role_name,
            PolicyName="hook-s3-kms",
            PolicyDocument=json.dumps(
                {
                    "Version": "2012-10-17",
                    "Statement": [
                        {
                            "Effect": "Allow",
                            "Action": ["s3:GetObject", "s3:PutObject"],
                            "Resource": "arn:aws:s3:::*/compressed_documents/*",
                        },
                        {
                            "Effect": "Allow",
                            "Action": [
                                "kms:Decrypt",
                                "kms:Encrypt",
                                "kms:GenerateDataKey",
                                "kms:DescribeKey",
                            ],
                            "Resource": "*",
                        },
                    ],
                }
            ),
        )
    )
    return role_arn


def _dump_hook_logs(fn_name, limit=40):
    """Print the hook Lambda's recent log lines.

    Called only when Step 14 fails. A pipeline round-trip is ~70 minutes, so the
    single most valuable thing a failure can do is carry the hook's own
    traceback out with it instead of forcing another cycle to learn one fact.
    Best-effort: never raises, and says so when there is nothing to show (no log
    group means the hook was never invoked at all, which is itself the answer).
    """
    lg = f"/aws/lambda/{fn_name}"
    try:
        logs = boto3.client("logs", config=_THROTTLE_RETRY_CONFIG)
        streams = logs.describe_log_streams(
            logGroupName=lg, orderBy="LastEventTime", descending=True, limit=3
        ).get("logStreams", [])
        if not streams:
            print(f"  [diag] no log streams in {lg} — the hook was never invoked")
            return
        print(f"  [diag] last log lines from {lg}:")
        for st in streams[:2]:
            ev = logs.get_log_events(
                logGroupName=lg,
                logStreamName=st["logStreamName"],
                limit=limit,
                startFromHead=False,
            ).get("events", [])
            for e in ev:
                msg = (e.get("message") or "").rstrip()
                if msg:
                    print(f"    | {msg[:300]}")
    except Exception as exc:  # noqa: BLE001 — diagnostics must never mask the real failure
        print(f"  [diag] could not read {lg}: {exc}")


def _wait_lambda_ready(lam, fn_name, attempts=20, delay=3):
    """Block until the function has no update in flight.

    Lambda rejects a second mutating call while one is pending
    (ResourceConflictException: "The operation cannot be performed at this time.
    An update is in progress"), so the create -> tag -> configure sequence has to
    wait between steps.
    """
    for _ in range(attempts):
        try:
            cfg = lam.get_function_configuration(FunctionName=fn_name)
        except Exception:  # noqa: BLE001 — transient during creation
            time.sleep(delay)
            continue
        if cfg.get("State") in (None, "Active") and cfg.get("LastUpdateStatus") in (
            None,
            "Successful",
        ):
            return True
        time.sleep(delay)
    print(f"  ⚠️  {fn_name} still not settled; continuing")
    return False


# How long to keep looking for OUR execution after run-inference returns, and how
# often to re-check. `--monitor` is not a dependable barrier: it aborts on any
# internal error and still exits 0, so the step must wait on the thing it
# actually needs (a SUCCEEDED execution pinned to our config version) rather than
# on the CLI's say-so. The document takes ~80-120s in practice.
_TARGET_WAIT_SECS = 600
_TARGET_POLL_SECS = 20


def _find_target_execution(sfn, sm_arn, config_version, status_filter="SUCCEEDED"):
    """(execution_arn, scanned) for the execution in `status_filter` pinned to
    `config_version`, or (None, scanned).

    Identified by the execution INPUT's `document.config_version`, which is exact:
    only our document is pinned to that version. Matching on hook point instead
    would latch onto another parallel step's execution, since every execution
    emits both hook results.

    `status_filter` is FAILED for the onError:fail phase, whose whole point is an
    execution that must NOT succeed.
    """
    scanned = 0
    next_token = None
    while scanned < 300:
        kwargs = {
            "stateMachineArn": sm_arn,
            "statusFilter": status_filter,
            "maxResults": 100,
        }
        if next_token:
            kwargs["nextToken"] = next_token
        page = sfn.list_executions(**kwargs)
        for ex in page.get("executions", []):
            scanned += 1
            try:
                raw = (
                    sfn.describe_execution(executionArn=ex["executionArn"]).get("input")
                    or "{}"
                )
                doc_in = json.loads(raw).get("document") or {}
            except (ValueError, TypeError, KeyError):
                continue
            if doc_in.get("config_version") == config_version:
                return ex["executionArn"], scanned
        next_token = page.get("nextToken")
        if not next_token:
            break
    return None, scanned


def _resolve_working_bucket(stack_name):
    """Physical name of the stack's WorkingBucket.

    The hook Lambda MUST know this: at `postprocessing` the dispatcher hands over
    a COMPRESSED document reference, and `idp_common.hooks.load_hook_document`
    raises outright ("carries a compressed document reference but no working
    bucket was given") unless WORKING_BUCKET is set. There is no stack Output for
    it — the template only passes it down to nested stacks — so it is resolved
    from the stack's resources.
    """
    cf = boto3.client("cloudformation", config=_THROTTLE_RETRY_CONFIG)
    for page in cf.get_paginator("list_stack_resources").paginate(StackName=stack_name):
        for r in page.get("StackResourceSummaries", []):
            if (
                r.get("ResourceType") == "AWS::S3::Bucket"
                and r.get("LogicalResourceId") == "WorkingBucket"
            ):
                return r.get("PhysicalResourceId") or ""
    return ""


def _hook_lambda_runtime():
    """Lambda runtime string matching the interpreter building the hook zip.

    Falls back to python3.12 if the build interpreter is outside the range Lambda
    supports, since a wrong-but-supported runtime at least fails with a clear
    import error rather than an InvalidParameterValueException at create time.
    """
    import sys

    minor = sys.version_info.minor
    if sys.version_info.major == 3 and 9 <= minor <= 13:
        return f"python3.{minor}"
    print(
        f"  ⚠️  build interpreter python3.{minor} has no matching Lambda runtime; "
        f"falling back to python3.12"
    )
    return "python3.12"


def _build_hook_zip(path):
    """Zip the hook source together with idp_common and its import-time deps.

    `make setup` has already installed idp_common into the build environment, so
    every package is located by IMPORTING it and walking its real directory,
    rather than assuming a shared site-packages parent. That matters because the
    packages are not necessarily siblings: idp_common may be an editable install
    pointing into the repo while its dependencies live in site-packages, and an
    earlier version of this helper silently produced a zip with idp_common but
    NO pydantic — which fails only at Lambda import time, in CI, where it is
    expensive to debug.
    """
    import importlib
    import zipfile

    # idp_common[core] needs these at import time (config.models imports
    # pydantic). Deliberately explicit: a broad site-packages sweep would push
    # the zip past Lambda's 50MB direct-upload limit.
    # The closure is what `idp_common.hooks` actually pulls in at import time:
    # load_hook_document -> Document.decompress -> idp_common.utils ->
    # idp_common.config.models -> configuration_manager, which imports BOTH
    # pydantic and yaml. Omitting yaml produced a ModuleNotFoundError at cold
    # start that no offline test caught, so this list is validated by actually
    # invoking the deployed function (see the zip self-check below and the
    # dry-run procedure in CI_TEST_COVERAGE.md).
    required = [
        "idp_common",
        "pydantic",
        "pydantic_core",
        "annotated_types",
        "yaml",  # PyYAML — imported by idp_common.config.configuration_manager
    ]
    # `_yaml` is PyYAML's optional C extension; boto3/botocore are provided by
    # the Lambda runtime, so they are deliberately NOT vendored (they would push
    # the zip past the 50MB direct-upload limit).
    optional = ["typing_extensions", "typing_inspection", "_yaml"]

    def _add_module(zf, mod_name, required_flag):
        try:
            mod = importlib.import_module(mod_name)
        except ImportError:
            if required_flag:
                raise RuntimeError(
                    f"Cannot build the hook zip: {mod_name!r} is not importable. "
                    f"Run `make setup` first."
                ) from None
            return False
        src = mod.__file__ or ""
        if not src:
            return False
        # A package (has __init__.py) is added as a directory tree; a bare
        # module as its single file.
        if os.path.basename(src).startswith("__init__."):
            pkg_dir = os.path.dirname(os.path.abspath(src))
            base = os.path.dirname(pkg_dir)
            for root, _dirs, files in os.walk(pkg_dir):
                if "__pycache__" in root:
                    continue
                for fn in files:
                    if fn.endswith((".pyc", ".pyo")):
                        continue
                    full = os.path.join(root, fn)
                    zf.write(full, os.path.relpath(full, base))
        else:
            zf.write(os.path.abspath(src), os.path.basename(src))
        return True

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("index.py", _HOOK_SOURCE)
        for name in required:
            _add_module(zf, name, True)
        for name in optional:
            _add_module(zf, name, False)

    # Fail loudly here rather than at Lambda cold start: a zip missing pydantic
    # imports fine locally and dies with ModuleNotFoundError only in CI.
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        expected = ["index.py", "idp_common/hooks/__init__.py"]
        # Every REQUIRED third-party package must be present, not just a
        # hand-picked one: the yaml omission slipped through a pydantic-only check.
        expected += [f"{pkg}/" for pkg in required if pkg != "idp_common"]
        for want in expected:
            if not any(n == want or n.startswith(want) for n in names):
                raise RuntimeError(
                    f"Hook zip is missing {want!r} — the Lambda would fail at "
                    f"import time ({len(names)} entries built)"
                )
    return path


def _onerror_fail_hook_config(base_cfg, hook_arn):
    """Return a copy of `base_cfg` with the CI hook registered as a GATE.

    Pure, and it must not mutate `base_cfg` — phase 1's config is still live on
    the stack when this runs, and the caller reuses the same dict. Extracted so
    the unit suite can assert the registration it produces rather than assert
    that certain substrings appear in the caller's source.

    The point must be a `<step>.postHook` one. A flat point (preprocessing /
    postprocessing) would not exercise #919 at all: `PreprocessingHook` already
    routed its `States.ALL` catcher to a Fail state, so it was fail-closed
    before the fix.
    """
    import copy

    cfg = copy.deepcopy(base_cfg)
    cfg.setdefault("ocr", {})
    cfg["ocr"]["postHook"] = [
        {
            "featureId": _HOOK_FEATURE_ID,
            "arn": hook_arn,
            "order": 1,
            # The whole point of this phase.
            "onError": "fail",
            "args": [{"key": "fail", "value": "true"}],
            # The hook never gets far enough to return a document, and an
            # observe-only registration keeps the failure unambiguous.
            "allowDocumentUpdate": False,
        }
    ]
    return cfg


def _read_execution_history(sfn, execution_arn, max_pages=12):
    """Return `(states_entered, error, cause)` for one Step Functions execution.

    Paginates `get_execution_history`, collecting every `stateEnteredEventDetails`
    name and the last `executionFailedEventDetails`. `max_pages` bounds the walk
    so a pathological history cannot hang the pipeline; at 1000 events per page
    that is 12,000 events, far more than one document produces.

    Split out of `_assert_onerror_fail_aborts` deliberately. The judgement it
    feeds is the whole point of Step 14's second phase, and it used to be
    unreachable offline — the only thing the unit suite could do was assert that
    certain substrings appeared in the function's source, which proves nothing
    about what the code decides. This signature takes `sfn` as a parameter, so
    `scripts/sdlc/tests/test_pipeline_hook_step.py` drives it with a fake client
    and real API-shaped responses, including the multi-page case.
    """
    entered = set()
    exec_error = ""
    exec_cause = ""
    token = None
    pages = 0
    while pages < max_pages:
        kwargs = {"executionArn": execution_arn, "maxResults": 1000}
        if token:
            kwargs["nextToken"] = token
        history = sfn.get_execution_history(**kwargs)
        for event in history.get("events", []):
            name = (event.get("stateEnteredEventDetails") or {}).get("name")
            if name:
                entered.add(name)
            failed = event.get("executionFailedEventDetails") or {}
            if failed:
                exec_error = failed.get("error") or ""
                exec_cause = failed.get("cause") or ""
        token = history.get("nextToken")
        pages += 1
        if not token:
            break
    return entered, exec_error, exec_cause


def _judge_onerror_fail_abort(entered, exec_error, exec_cause):
    """Verdict on a FAILED execution: did the `onError: fail` gate actually hold?

    Pure — no AWS, no I/O — so the unit suite can drive every branch. Returns
    `None` if the gate held, otherwise the operator-facing error string.

    Two things must hold, and neither is implied by the other:

      * the execution failed with `HookFatalError`, the name the ASL catcher
        matches. Any other error means the dispatcher raised something else or
        the catcher never matched, and a catcher on a name that never surfaces
        reproduces #919 one level up.
      * `ClassificationStep` was never entered. A FAILED execution alone does not
        prove the gate held: pre-fix the `States.ALL` catcher routed the document
        FORWARD, so it could have run every later step and failed for an
        unrelated reason.
    """
    if exec_error != _HOOK_FATAL_ERROR:
        return (
            f"The execution failed with error={exec_error!r} rather than "
            f"{_HOOK_FATAL_ERROR!r} (cause={exec_cause[:200]!r}). Either the "
            f"dispatcher raised something else or the hook state's catcher did not "
            f"match — a catcher on a name that never surfaces reproduces #919 one "
            f"level up"
        )
    if "ClassificationStep" in entered:
        return (
            "onError:fail failed the execution but the document still went "
            "FORWARD: ClassificationStep was entered after the gating postOcr "
            "hook failed. The fatal catcher must precede States.ALL so the "
            "document never reaches the next step."
        )
    return None


def _judge_onerror_fail_no_failed_execution(succeeded_arn):
    """Verdict when the poll found no FAILED execution. Always an error string.

    Pure, for the same reason as `_judge_onerror_fail_abort`. The distinction it
    draws is the diagnostically important one: a SUCCEEDED execution pinned to
    the fail config version means the policy was IGNORED (#919, fail-open),
    whereas no execution at all means the document never started and the policy
    was never exercised. Collapsing the two would send the next reader to the
    wrong place.
    """
    if succeeded_arn:
        return (
            f"onError:fail was IGNORED: the execution pinned to "
            f"{_HOOK_FAIL_CONFIG_VERSION!r} SUCCEEDED even though its postOcr "
            f"hook failed ({succeeded_arn.rsplit(':', 1)[-1]}). Neither route "
            f"stopped it: the hook state's HookFatalError catcher did not match, "
            f"and the PostOcrHookPolicyStep it fell through to reported no gate "
            f"(failClosed absent or false) — fail-open, the class of issue #919."
        )
    return (
        f"No FAILED execution pinned to config_version="
        f"{_HOOK_FAIL_CONFIG_VERSION!r} within {_TARGET_WAIT_SECS}s, and no "
        f"SUCCEEDED one either — the document may never have started, so the "
        f"fail policy was not exercised"
    )


def _assert_onerror_fail_aborts(stack_name, sm_arn, hook_arn, base_cfg, suffix):
    """Prove that `onError: fail` at a POST-STEP hook point aborts the document.

    Returns None on success, or an error string.

    This is the live half of the #919 fix. The dispatcher always implemented the
    policy, but each post-step hook state caught `States.ALL` and routed FORWARD
    — and `States.ALL` matches the dispatcher's fail-policy error too, so the
    document carried on as though the hook had succeeded. A hook that gates for a
    reason (PII redaction, compliance) was silently ignored. Nothing in any suite
    exercised the policy against a real state machine, which is why the gap
    survived: the offline tests assert the catcher ORDER in the ASL, and this
    asserts that the ordering does what it claims once deployed.

    The hook is registered in its own config version at `postOcr` with
    `args: fail=true`, so it raises. Three things must then hold:

      1. the execution ends FAILED (not SUCCEEDED with a swallowed hook error);
      2. its error is `HookFatalError` — the name the catcher matches, so a
         rename that breaks the match cannot pass here either;
      3. `ClassificationStep` was never entered, i.e. the document did NOT
         proceed past the gate. This is the assertion that would have caught the
         original bug: pre-fix, the execution SUCCEEDED and every later step ran.

    Uses a uniquely named copy of the sample so the deliberately FAILED document
    cannot be confused with (or overwrite) any other step's tracking row.
    """
    import yaml

    print(
        f"  Phase 2: onError:fail must abort the document (#919, {_HOOK_FATAL_ERROR})"
    )

    cfg = _onerror_fail_hook_config(base_cfg, hook_arn)
    fail_cfg_path = "/tmp/citest-hook-config-fail.yaml"  # nosec B108
    with open(fail_cfg_path, "w") as f:
        yaml.safe_dump(cfg, f, sort_keys=False)
    run_command(
        f"idp-cli config-upload --stack-name {stack_name} "
        f"--config-file {regional_config_file(fail_cfg_path)} "
        f"--config-version {_HOOK_FAIL_CONFIG_VERSION}",
        check=True,
    )

    # A distinct input key, so this FAILED document is unmistakably ours.
    fail_dir = tempfile.mkdtemp(prefix="citest-hookfail-")
    doc_name = f"hookfail-{suffix}.pdf"
    shutil.copyfile("samples/lending_package.pdf", os.path.join(fail_dir, doc_name))
    # check=False: the document is MEANT to fail, so run-inference --monitor may
    # well report a non-zero exit. The assertions below are the barrier.
    run_command(
        f"idp-cli run-inference --stack-name {stack_name} "
        f"--dir {fail_dir} --file-pattern {doc_name} "
        f"--batch-id {_HOOK_FAIL_CONFIG_VERSION} "
        f"--config-version {_HOOK_FAIL_CONFIG_VERSION} --monitor",
        check=False,
        timeout=900,
    )

    sfn = boto3.client("stepfunctions", config=_THROTTLE_RETRY_CONFIG)
    target_arn = None
    deadline = time.time() + _TARGET_WAIT_SECS
    while True:
        target_arn, scanned = _find_target_execution(
            sfn, sm_arn, _HOOK_FAIL_CONFIG_VERSION, status_filter="FAILED"
        )
        if target_arn or time.time() > deadline:
            break
        print(
            f"  (no FAILED execution for {_HOOK_FAIL_CONFIG_VERSION} yet; "
            f"scanned {scanned}, retrying in {_TARGET_POLL_SECS}s)"
        )
        time.sleep(_TARGET_POLL_SECS)

    if not target_arn:
        succeeded_arn, _ = _find_target_execution(
            sfn, sm_arn, _HOOK_FAIL_CONFIG_VERSION, status_filter="SUCCEEDED"
        )
        return _judge_onerror_fail_no_failed_execution(succeeded_arn)

    # Read the history in full: the states entered, plus the execution's error.
    entered, exec_error, exec_cause = _read_execution_history(sfn, target_arn)
    verdict = _judge_onerror_fail_abort(entered, exec_error, exec_cause)
    if verdict:
        return verdict
    print(
        f"  ✓ execution {target_arn.rsplit(':', 1)[-1]} FAILED with "
        f"{exec_error} and never entered ClassificationStep "
        f"({len(entered)} states entered)"
    )
    return None


def test_step14_pipeline_hooks(stack_name):
    """Step 14: End-to-end pipeline-hook test (postprocessing + preprocessing).

    Deploys a real hook Lambda, registers it in a DEDICATED config version at
    both standalone hook points, processes one document pinned to that version,
    and asserts four things that only a live stack can show:

      1. the hook sections survive the config write/read round-trip, so the
         dispatcher has something to call (and the deployed schema carries them);
      2. the dispatcher actually INVOKED the hook at BOTH points (`invoked >= 1`
         in the state machine's `HookResults`, plus the config version it
         resolved) — the assertion that distinguishes "ran and did nothing" from
         "never called";
      3. the `updatedDocument` was ACCEPTED rather than refused by the
         dispatcher's guardrails (`documentUpdatedBy` non-empty);
      4. the mutation reached the PERSISTED document (the tracking row), and is
         the POSTPROCESSING marker — i.e. the last writer won.

    Then a second phase (`_assert_onerror_fail_aborts`) registers the same hook at
    the POST-STEP `postOcr` point with `onError: fail` and makes it fail, and
    asserts the document is ABORTED rather than carried forward (#919). The first
    phase deliberately uses `onError: continue` everywhere, so before this the
    fail policy was never exercised live at all.

    Uses its own config version, so it never perturbs the parallel steps sharing
    this stack. Everything it creates is removed in `finally`.
    """
    print("Step 14: Testing pipeline hooks end-to-end...")

    config_version = "test-pipeline-hooks"
    suffix = stack_name.split("-")[-1][:8].lower() or "ci"
    fn_name = f"{_HOOK_FN_PREFIX}-{suffix}"
    role_name = f"{fn_name}-role"
    zip_path = "/tmp/citest-hook.zip"  # nosec B108
    lam = boto3.client("lambda", config=_THROTTLE_RETRY_CONFIG)
    iam = boto3.client("iam", config=_THROTTLE_RETRY_CONFIG)
    created_fn = created_role = False
    outcome = {"ok": False}

    try:
        import yaml

        # --- 1. Deploy the hook Lambda -------------------------------------
        working_bucket = _resolve_working_bucket(stack_name)
        if not working_bucket:
            return {
                "success": False,
                "error": (
                    f"Could not resolve the WorkingBucket for {stack_name}; the "
                    f"hook cannot resolve compressed document references without it"
                ),
            }
        print(f"  Creating hook Lambda {fn_name} (working bucket {working_bucket})...")
        role_arn = _hook_iam_role(iam, role_name)
        created_role = True
        _build_hook_zip(zip_path)
        # IAM role propagation to Lambda is eventually consistent.
        time.sleep(12)
        with open(zip_path, "rb") as f:
            code = f.read()
        for attempt in range(5):
            try:
                lam.create_function(
                    FunctionName=fn_name,
                    # Match the runtime to the interpreter that BUILT the zip.
                    # pydantic_core ships a compiled extension
                    # (_pydantic_core.cpython-3XX-*.so), so a zip built on 3.12
                    # and run on a 3.13 Lambda (or vice versa) fails at cold
                    # start with an opaque ModuleNotFoundError. Hardcoding 3.12
                    # happens to match today's buildspec, but would break
                    # silently the day that buildspec's python is bumped.
                    Runtime=_hook_lambda_runtime(),
                    Role=role_arn,
                    Handler="index.lambda_handler",
                    Code={"ZipFile": code},
                    Timeout=120,
                    MemorySize=512,
                    Environment={
                        "Variables": {
                            "MARKER_KEY": _HOOK_MARKER_KEY,
                            "WORKING_BUCKET": working_bucket,
                        }
                    },
                    # Load-bearing, not metadata: the dispatcher's ABAC
                    # condition (StringLike aws:ResourceTag/idp:feature-id)
                    # is the ONLY thing authorizing it to invoke a function
                    # not named GENAIIDP-*. Without this tag every dispatch
                    # fails closed with AccessDenied.
                    Tags={"idp:feature-id": _HOOK_FEATURE_ID},
                )
                created_fn = True
                break
            except lam.exceptions.ResourceConflictException:
                lam.update_function_code(FunctionName=fn_name, ZipFile=code)
                created_fn = True
                break
            except Exception as exc:  # noqa: BLE001 — role not yet assumable
                if attempt == 4:
                    raise
                print(f"    create_function retry {attempt + 1}: {exc}")
                time.sleep(10)
        hook_arn = (
            lam.get_function(FunctionName=fn_name)
            .get("Configuration", {})
            .get("FunctionArn", "")
        )
        if not hook_arn:
            return {
                "success": False,
                "error": f"Could not resolve the ARN of hook Lambda {fn_name}",
            }
        # Tag AND set the environment unconditionally rather than relying on
        # create_function's Tags/Environment: the ResourceConflictException path
        # above reuses a function left by an interrupted earlier run, and
        # update_function_code sets NEITHER. An untagged function fails every
        # dispatch closed with AccessDenied; one without WORKING_BUCKET raises
        # inside load_hook_document the moment it is handed a compressed
        # document reference (which is what `postprocessing` always gets).
        lam.tag_resource(Resource=hook_arn, Tags={"idp:feature-id": _HOOK_FEATURE_ID})
        _wait_lambda_ready(lam, fn_name)
        lam.update_function_configuration(
            FunctionName=fn_name,
            Environment={
                "Variables": {
                    "MARKER_KEY": _HOOK_MARKER_KEY,
                    "WORKING_BUCKET": working_bucket,
                }
            },
        )
        _wait_lambda_ready(lam, fn_name)
        env_now = (
            lam.get_function_configuration(FunctionName=fn_name)
            .get("Environment", {})
            .get("Variables", {})
        )
        if env_now.get("WORKING_BUCKET") != working_bucket:
            return {
                "success": False,
                "error": (
                    f"Hook Lambda {fn_name} has WORKING_BUCKET="
                    f"{env_now.get('WORKING_BUCKET')!r}, expected "
                    f"{working_bucket!r}; load_hook_document would raise on the "
                    f"compressed document reference it receives"
                ),
            }
        tags = lam.list_tags(Resource=hook_arn).get("Tags", {})
        if tags.get("idp:feature-id") != _HOOK_FEATURE_ID:
            return {
                "success": False,
                "error": (
                    f"Hook Lambda {fn_name} is missing the idp:feature-id tag "
                    f"(got {tags!r}); the dispatcher would fail closed with "
                    f"AccessDenied because the function is not named GENAIIDP-*"
                ),
            }
        print(f"  ✓ Hook Lambda ready: {hook_arn} (tagged idp:feature-id)")

        # --- 2. Register the hook in a DEDICATED config version ------------
        # Start from the stack's own default config so the version is valid.
        base = "/tmp/citest-hook-config.yaml"  # nosec B108
        run_command(
            f"idp-cli config-download --stack-name {stack_name} "
            f"--config-version default --output {base}",
            check=True,
        )
        with open(base, "r") as f:
            cfg = yaml.safe_load(f) or {}

        # Pristine copy for phase 2 (onError:fail), which registers a POST-STEP
        # hook from the stack's default config rather than from this version's
        # flat sections.
        import copy

        base_cfg = copy.deepcopy(cfg)

        # Assertion 3: the deployed SCHEMA must expose these sections. Checked
        # against the downloaded config's own shape below (see schema check).
        for point in ("preprocessing", "postprocessing"):
            cfg[point] = {
                "enabled": True,
                # Same id as the Lambda's idp:feature-id tag, so the config and
                # the ABAC grant cannot drift apart.
                "featureId": _HOOK_FEATURE_ID,
                "arn": hook_arn,
                # `continue` on BOTH points: a hook fault must not fail the
                # document and turn a coverage test into a flaky gate. The
                # invoked-count assertion is what proves it ran.
                "onError": "continue",
                "args": [{"key": "note", "value": f"ci-{point}"}],
                "allowDocumentUpdate": True,
            }
        with open(base, "w") as f:
            yaml.safe_dump(cfg, f, sort_keys=False)

        run_command(
            f"idp-cli config-upload --stack-name {stack_name} "
            f"--config-file {regional_config_file(base)} --config-version {config_version}",
            check=True,
        )
        # Round-trip check: the flat hook sections must survive the config
        # write/read path (they are dropped if a model field is missing —
        # exactly the regression the config-model tests guard offline).
        rt = "/tmp/citest-hook-config-rt.yaml"  # nosec B108
        run_command(
            f"idp-cli config-download --stack-name {stack_name} "
            f"--config-version {config_version} --output {rt}",
            check=True,
        )
        with open(rt, "r") as f:
            rt_cfg = yaml.safe_load(f) or {}
        for point in ("preprocessing", "postprocessing"):
            section = rt_cfg.get(point) or {}
            if section.get("arn") != hook_arn:
                return {
                    "success": False,
                    "error": (
                        f"{point} hook did not survive the config round-trip "
                        f"(arn={section.get('arn')!r}) — the dispatcher would "
                        f"find no hook to call"
                    ),
                }
        print("  ✓ Both hook sections survived the config round-trip")

        # --- 3. Process a document pinned to that version ------------------
        print("  Processing a document with the hook registered...")
        batch_id = "test-pipeline-hooks"
        # `--dir` takes a DIRECTORY (file_okay=False) and run-inference has no
        # short flags at all, so `-d <file>` is rejected outright. Select the one
        # document with --file-pattern, exactly as Steps 6/8 do.
        run_command(
            f"idp-cli run-inference --stack-name {stack_name} "
            f"--dir samples/ --file-pattern lending_package.pdf "
            f"--batch-id {batch_id} "
            f"--config-version {config_version} --monitor",
            check=True,
            timeout=900,
        )

        # --- 4. Assert the dispatcher INVOKED the hook ---------------------
        cf = boto3.client("cloudformation", config=_THROTTLE_RETRY_CONFIG)
        outputs = {
            o["OutputKey"]: o["OutputValue"]
            for o in cf.describe_stacks(StackName=stack_name)["Stacks"][0].get(
                "Outputs", []
            )
        }
        sm_arn = outputs.get("StateMachineArn", "")
        if not sm_arn:
            return {
                "success": False,
                "error": "StateMachineArn missing from stack outputs",
            }

        # Locate OUR execution, then read its history IN FULL.
        #
        # Two traps here, both hit in real pipeline runs:
        #
        # 1. Step 14 shares this state machine with the other parallel steps, and
        #    since PreprocessingHook is the first Task state a run from the
        #    beginning enters and PostprocessingHook is on the shared tail, EVERY
        #    such execution emits both hook results (invoked=0 for a hook-less
        #    config). Matching on hook point alone latches onto a
        #    foreign execution. So the target execution is identified by its
        #    INPUT's config_version — only our document is pinned to it — via a
        #    cheap describe_execution, with no history scan at all.
        #
        # 2. get_execution_history(reverseOrder=True, maxResults=200) returns the
        #    NEWEST 200 events. PreprocessingHook is the FIRST task, so on any
        #    execution with >200 events (a multi-section document — measured at
        #    240 events for one real doc) that window never reaches it, while
        #    PostprocessingHook near the end is always found. That asymmetry is
        #    exactly the "No preprocessing dispatcher result" failure. The history
        #    is therefore paginated FORWARD and in full.
        sfn = boto3.client("stepfunctions", config=_THROTTLE_RETRY_CONFIG)

        # Do NOT trust `--monitor` as the barrier. It aborts on any internal
        # error and still exits 0 — a missing DocumentState enum value made it
        # bail after 21s with "Monitoring error: 1 validation error for
        # DocumentStatus", so the scan ran while the document was still QUEUED
        # and reported a false "no execution found". Poll for our execution
        # until it appears, up to a deadline.
        target_arn = None
        scanned = 0
        deadline = time.time() + _TARGET_WAIT_SECS
        while True:
            target_arn, scanned = _find_target_execution(sfn, sm_arn, config_version)
            if target_arn or time.time() > deadline:
                break
            print(
                f"  (our execution not SUCCEEDED yet; scanned {scanned}, "
                f"retrying in {_TARGET_POLL_SECS}s)"
            )
            time.sleep(_TARGET_POLL_SECS)

        if not target_arn:
            return {
                "success": False,
                "error": (
                    f"No SUCCEEDED execution found whose input pins "
                    f"config_version={config_version!r} (scanned {scanned}) within "
                    f"{_TARGET_WAIT_SECS}s. The document either failed to process "
                    f"or was not pinned to that version by run-inference "
                    f"--config-version."
                ),
            }
        print(
            f"  ✓ found our execution ({scanned} scanned): {target_arn.rsplit(':', 1)[-1]}"
        )

        found = {}
        hist_token = None
        pages = 0
        while pages < 12:
            hkw = {"executionArn": target_arn, "maxResults": 1000}
            if hist_token:
                hkw["nextToken"] = hist_token
            hist = sfn.get_execution_history(**hkw)
            for event in hist.get("events", []):
                det = event.get("taskSucceededEventDetails") or {}
                out = det.get("output") or ""
                if '"hookPoint"' not in out:
                    continue
                try:
                    payload = json.loads(out).get("Payload") or {}
                except (ValueError, TypeError):
                    continue
                point = payload.get("hookPoint")
                if point in ("preprocessing", "postprocessing"):
                    found[point] = payload
            hist_token = hist.get("nextToken")
            pages += 1
            if not hist_token:
                break
        print(f"  (read {pages} history page(s); hook points found: {sorted(found)})")

        for point in ("preprocessing", "postprocessing"):
            payload = found.get(point)
            if not payload:
                return {
                    "success": False,
                    "error": (
                        f"No {point} dispatcher result for configVersion "
                        f"{config_version!r} in {scanned} scanned SUCCEEDED "
                        f"execution(s) — either the {point} hook state is not "
                        f"wired into the state machine, or our document's "
                        f"execution did not resolve that config version"
                    ),
                }
            if payload.get("invoked", 0) < 1:
                return {
                    "success": False,
                    "error": (
                        f"{point} dispatcher reported invoked=0 (resolved "
                        f"configVersion={payload.get('configVersion')!r}); the "
                        f"hook was registered in {config_version!r} but never "
                        f"called"
                    ),
                }
            print(
                f"  ✓ {point}: invoked={payload['invoked']} "
                f"configVersion={payload.get('configVersion')!r}"
            )

        # --- 5. Assert the mutation reached the PERSISTED document ---------
        # postprocessing is the last writer, so its marker is the one that must
        # survive into the tracking row.
        post = found["postprocessing"]
        if not post.get("documentUpdatedBy"):
            return {
                "success": False,
                "error": (
                    "postprocessing hook ran but the dispatcher recorded no "
                    "documentUpdatedBy — its updatedDocument was refused "
                    f"(results={json.dumps(post.get('results'))[:400]})"
                ),
            }
        print(f"  ✓ document updated by {post['documentUpdatedBy']}")

        # The marker must appear in the PERSISTED document, and must be the
        # POSTPROCESSING one: both hooks write `summary_report_uri`, so the value
        # that survives proves the LAST writer's mutation is what got persisted.
        marker_seen = _find_marker_in_tracking(stack_name, outputs)
        if not marker_seen:
            return {
                "success": False,
                "error": (
                    f"Hook ran and its update was accepted, but no tracking row "
                    f"carries SummaryReportUri starting with {_HOOK_MARKER_KEY!r} "
                    f"— the mutation did not survive into the persisted document"
                ),
            }
        if "postprocessing" not in marker_seen:
            return {
                "success": False,
                "error": (
                    f"The persisted marker is not the postprocessing one "
                    f"({marker_seen}) — the final document does not reflect the "
                    f"LAST hook to run"
                ),
            }
        print(f"  ✓ marker persisted to the tracking row: {marker_seen}")

        # --- 6. onError:fail must ABORT the document (#919) ----------------
        fail_err = _assert_onerror_fail_aborts(
            stack_name, sm_arn, hook_arn, base_cfg, suffix
        )
        if fail_err:
            return {"success": False, "error": fail_err}

        print(
            "✅ Pipeline-hook end-to-end test passed (preprocessing + "
            "postprocessing + onError:fail gating)"
        )
        outcome["ok"] = True
        return {"success": True}

    except Exception as e:  # noqa: BLE001
        print(f"❌ Pipeline-hook test failed: {e}")
        return {"success": False, "error": f"Pipeline-hook test failed: {e}"}

    finally:
        # On failure, carry the hook's own logs out with the error — a pipeline
        # round-trip is ~70 minutes, so guessing costs far more than dumping.
        if not outcome["ok"] and created_fn:
            _dump_hook_logs(fn_name)
        # Teardown is NOT optional: a leftover hook ARN pointing at a deleted
        # Lambda is exactly the stale-ARN state that fails every subsequent
        # document at a flat hook point. The config version is disposable (never
        # activated), but the Lambda + role must go.
        if created_fn:
            try:
                lam.delete_function(FunctionName=fn_name)
                print(f"  ✓ deleted hook Lambda {fn_name}")
            except Exception as exc:  # noqa: BLE001
                print(f"  ⚠️  could not delete hook Lambda {fn_name}: {exc}")
            # Lambda creates the function's log group on its first invocation
            # and deleting the function leaves it (#2809).
            _delete_hook_log_group(fn_name)
        if created_role:
            for call, kwargs in (
                (
                    iam.delete_role_policy,
                    {"RoleName": role_name, "PolicyName": "hook-s3-kms"},
                ),
                (
                    iam.detach_role_policy,
                    {
                        "RoleName": role_name,
                        "PolicyArn": "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
                    },
                ),
                (iam.delete_role, {"RoleName": role_name}),
            ):
                try:
                    call(**kwargs)
                except Exception:  # noqa: BLE001 — best-effort teardown
                    pass
            print(f"  ✓ deleted hook role {role_name}")


def _delete_hook_log_group(fn_name):
    """Delete the log group Lambda created for the Step 14 hook function.

    The hook function declares none, so Lambda creates
    `/aws/lambda/<function>` on its first invocation, and deleting the function
    leaves it. Best effort: an absent group is the outcome wanted, and any other
    failure is printed and left for a later cleanup.
    """
    group = f"/aws/lambda/{fn_name}"
    try:
        boto3.client("logs", config=_THROTTLE_RETRY_CONFIG).delete_log_group(
            logGroupName=group
        )
        print(f"  ✓ deleted hook log group {group}")
    except Exception as exc:  # noqa: BLE001 - best-effort teardown
        if _aws_error_code(exc) == "ResourceNotFoundException":
            return
        print(f"  ⚠️  could not delete hook log group {group}: {exc}")


def _find_marker_in_tracking(stack_name, outputs):
    """Return the persisted marker value from the tracking row, or None.

    The hook writes its marker to `summary_report_uri`, which the DynamoDB
    document service persists as the `SummaryReportUri` attribute. That choice is
    deliberate: the tracking row stores only a REDUCED view of each section
    (`Id`/`Class`/`PageIds`/`OutputJSONUri`) and drops section `attributes`
    entirely, so a marker written only into section attributes proves the
    in-flight mutation but can never be observed here. `Document.metadata` is
    worse still — `to_dict()` drops it before serialization.

    Checks the `SummaryReportUri` attribute explicitly rather than string-matching
    the whole item, so a failure says which document was found and what it held.
    """
    table_name = outputs.get("TrackingTableName")
    if not table_name:
        # Not exported by every template revision; fall back to a resource lookup.
        cf = boto3.client("cloudformation", config=_THROTTLE_RETRY_CONFIG)
        for page in cf.get_paginator("list_stack_resources").paginate(
            StackName=stack_name
        ):
            for r in page.get("StackResourceSummaries", []):
                if (
                    r.get("ResourceType") == "AWS::DynamoDB::Table"
                    and r.get("LogicalResourceId") == "TrackingTable"
                ):
                    table_name = r.get("PhysicalResourceId")
                    break
    if not table_name:
        print("  ⚠️  could not locate the tracking table")
        return None

    ddb = boto3.client("dynamodb", config=_THROTTLE_RETRY_CONFIG)
    for page in ddb.get_paginator("scan").paginate(
        TableName=table_name,
        # filtered-scan-ok: bounded to a fresh smoke-test stack, and the
        # paginator pages to completion, so no match can be missed.
        FilterExpression="begins_with(PK, :p)",
        ExpressionAttributeValues={":p": {"S": "doc#"}},
        PaginationConfig={"MaxItems": 500},
    ):
        for item in page.get("Items", []):
            uri = (item.get("SummaryReportUri") or {}).get("S") or ""
            if uri.startswith(_HOOK_MARKER_KEY):
                pk = (item.get("PK") or {}).get("S", "?")
                # postprocessing runs last, so it must be the final writer.
                return f"{pk} -> SummaryReportUri={uri!r}"
    return None


# EICAR, assembled at runtime rather than written as one literal.
#
# Split so this source file does not itself contain the signature: a repository
# checkout, a CI artifact and a developer laptop all get scanned by endpoint
# tools, and a file carrying the intact string is quarantined by them — which
# would break the checkout rather than test anything. The scanner under test sees
# the joined bytes, which is all that matters.
# ⚠️ Two NAMED fragments joined by `+`, not adjacent string literals.
# `ruff format` folds adjacent literals into one, which silently reassembled
# the intact signature in this file — the split has to survive the formatter,
# and a variable reference is the only form that does.
_EICAR_HEAD = "X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-"
_EICAR_TAIL = "ANTIVIRUS-TEST-FILE!$H+H*"
_EICAR = _EICAR_HEAD + _EICAR_TAIL


def test_step17_malware_gate(stack_name):
    """Step 17: the malware-scanning ingest gate refuses a known-bad upload.

    Uses EICAR — the industry-standard harmless probe every scanner recognises,
    and the one GuardDuty's own documentation uses in its THREATS_FOUND example.
    Nothing malicious is involved: the file is an ASCII string.

    What this asserts, in order of what it would catch:

    1. The document reaches **QUARANTINED**. That is the gate working.
    2. **No Step Functions execution exists for it.** This is the property the
       whole design is for, and it is the one a status check alone would miss: a
       document could be marked QUARANTINED *after* being processed and the
       status would look identical.
    3. The verdict is **recorded on the row** (threat name included), because the
       UI reads it from there and a quarantine nobody can explain is not usable.
    4. The object is **still in the input bucket**, carrying GuardDuty's tag.
       Deliberate: the sample is evidence, and this pins the documented
       disposition rather than a silent delete.

    ⚠️ **This step is allowed to be slow and is allowed to be inconclusive.**
    GuardDuty's scan latency is not under our control and has no SLA, so a
    verdict that has not arrived within the budget is reported as a WARNING
    rather than a failure — the alternative is a suite that goes red on
    somebody else's queue depth. A verdict that arrives and says the wrong thing
    IS a failure.
    """
    import time

    print("Step 17: Testing the malware-scanning ingest gate (EICAR)...")

    # The deploy's mode is overridable (IDP_INTEGRATION_MALWARE_MODE), so this
    # step has to agree with it rather than assume CREATE_PLAN. Reported as a
    # skip, not a pass: with the gate off the upload below would be processed
    # normally, and asserting QUARANTINED against a stack that is not gating
    # would fail for a reason that is not a defect.
    malware_mode = os.environ.get("IDP_INTEGRATION_MALWARE_MODE", "CREATE_PLAN")
    if malware_mode == "DISABLED":
        return skipped_step(
            "the stack was deployed with MalwareScanning=DISABLED, so there is no "
            "gate to exercise"
        )

    outputs = _stack_outputs(stack_name)
    input_bucket = outputs.get("S3InputBucketName") or outputs.get("InputBucketName")
    if not input_bucket:
        cf = boto3.client("cloudformation")
        input_bucket = cf.describe_stack_resource(
            StackName=stack_name, LogicalResourceId="InputBucket"
        )["StackResourceDetail"]["PhysicalResourceId"]

    s3 = boto3.client("s3")
    ddb = boto3.client("dynamodb")
    sfn = boto3.client("stepfunctions")
    cf = boto3.client("cloudformation")
    table_name = cf.describe_stack_resource(
        StackName=stack_name, LogicalResourceId="TrackingTable"
    )["StackResourceDetail"]["PhysicalResourceId"]

    key = f"malware-gate-test-{int(time.time())}.txt"
    s3.put_object(Bucket=input_bucket, Key=key, Body=_EICAR.encode("ascii"))
    print(f"  uploaded s3://{input_bucket}/{key}")

    # Budget: GuardDuty normally returns in well under a minute, but the scan is
    # asynchronous with no published latency guarantee.
    # Read FIRST, then check the clock — a plain `while time.time() < deadline`
    # does zero iterations if the budget has already gone, and would then report
    # "no tracking row" without ever having looked. That is the one distinction
    # this step's own error messages claim to make ("never ingested" against
    # "verdict still coming"), so getting it backwards here would make the step
    # lie about which it saw.
    deadline = time.time() + 15 * 60
    item = None
    status = None
    while True:
        got = ddb.get_item(
            TableName=table_name,
            Key={"PK": {"S": f"doc#{key}"}, "SK": {"S": "none"}},
        ).get("Item")
        if got:
            item = got
            status = (got.get("ObjectStatus") or {}).get("S")
            if status not in (None, "MALWARE_SCANNING"):
                break
        if time.time() >= deadline:
            break
        time.sleep(10)

    if item is None:
        return {
            "success": False,
            "error": (
                f"No tracking row for {key} after upload — the gate did not even "
                "record the document, so ingest is broken rather than the scan"
            ),
        }

    if status == "MALWARE_SCANNING":
        # Inconclusive, not wrong: see the docstring.
        return {
            "success": True,
            "warning": (
                f"{key} was still MALWARE_SCANNING after 15 min — no GuardDuty "
                "verdict arrived in the budget. The gate held the document "
                "(nothing was processed), but the verdict path is unverified. "
                "Check the malware-verdict DLQ and the QueueSender log."
            ),
        }

    if status != "QUARANTINED":
        return {
            "success": False,
            "error": (
                f"EICAR upload reached status {status!r}, expected QUARANTINED. "
                "A known-bad file was not refused by the gate."
            ),
        }

    # The property a status check cannot give us: nothing ran.
    if (item.get("WorkflowExecutionArn") or {}).get("S"):
        return {
            "success": False,
            "error": (
                f"{key} is QUARANTINED but carries WorkflowExecutionArn="
                f"{item['WorkflowExecutionArn']['S']!r} — a workflow ran for a "
                "document the gate refused, so its bytes reached the pipeline"
            ),
        }
    sm_arn = outputs.get("StateMachineArn")
    if sm_arn:
        running = sfn.list_executions(stateMachineArn=sm_arn, maxResults=100).get(
            "executions", []
        )
        if any(key in (e.get("name") or "") for e in running):
            return {
                "success": False,
                "error": f"a Step Functions execution exists naming {key}",
            }

    result = (item.get("MalwareScanResult") or {}).get("S")
    threat = (item.get("MalwareScanThreat") or {}).get("S")
    if result != "THREATS_FOUND":
        return {
            "success": False,
            "error": (
                f"{key} is QUARANTINED but MalwareScanResult={result!r}; the UI "
                "reads the verdict from the row, so a quarantine with no recorded "
                "reason cannot be explained to a reviewer"
            ),
        }
    if not threat:
        return {
            "success": False,
            "error": f"{key} records no MalwareScanThreat; expected a threat name",
        }

    # Documented disposition: the object stays, tagged, as evidence.
    try:
        tags = {
            t["Key"]: t["Value"]
            for t in s3.get_object_tagging(Bucket=input_bucket, Key=key).get(
                "TagSet", []
            )
        }
    except Exception as e:  # noqa: BLE001
        return {
            "success": False,
            "error": f"quarantined object {key} is no longer readable: {e}",
        }
    scan_tag = tags.get("GuardDutyMalwareScanStatus")
    if scan_tag != "THREATS_FOUND":
        return {
            "success": False,
            "error": (
                f"object tag GuardDutyMalwareScanStatus={scan_tag!r}, expected "
                "THREATS_FOUND"
            ),
        }

    print(f"  ✅ QUARANTINED, threat={threat!r}, no execution, object tagged")
    return {"success": True, "detail": f"threat={threat}"}


# Single source of truth for the smoke-test suite: (func, step, name,
# description). The parallel runner, the success summary, and the AI
# failure-analysis prompt are all derived from this list — add or remove a
# test here only. Step 12 runs sequentially after the parallel steps.
PARALLEL_TEST_STEPS = [
    (
        test_step3_default_config,
        "Step 3",
        "Default config",
        "Default config inference (Pipeline mode)",
    ),
    (
        test_step4_bda_mode,
        "Step 4",
        "Blueprint mode",
        "Blueprint mode config and inference",
    ),
    (
        test_step18_textract_insights_blueprint_mode,
        "Step 18",
        "Textract Insights Blueprint mode",
        "Blueprint mode on Amazon Textract Insights: sync and inference",
    ),
    (
        test_step19_textract_insights_ocr,
        "Step 19",
        "Textract Insights OCR",
        "Pipeline mode with the Amazon Textract Insights OCR backend",
    ),
    (
        test_step5_rule_validation,
        "Step 5",
        "Rule validation",
        "Rule validation config and processing",
    ),
    (
        test_step6_multi_document,
        "Step 6",
        "Multi-document batch",
        "Multi-document batch processing",
    ),
    (
        test_step7_test_studio,
        "Step 7",
        "Test Studio",
        "Test Studio evaluation (idp-cli test-result)",
    ),
    # Step 8: the earlier hang was NOT an extraction regression — nuveen.yaml set
    # extraction.agentic.enabled without extraction.mode, so the merge silently
    # reverted to simple single-pass, which times out on the 532-row/17-page doc.
    # Fixed by converting nuveen.yaml to native v0.6 (mode: advanced); live-
    # validated at ~305s extraction / 532 rows. Re-enabled.
    #
    # The "got 193 of 532" failure that followed was not extraction either: the
    # #653 boundary rules read this document's repeated running header as an
    # opening header block and split it (#750). Fixed by the BOUNDARY sentence in
    # nuveen.yaml's class description (the rules' own PRECEDENCE escape hatch),
    # and the step now checks row completeness and section count separately.
    (
        test_step8_agentic_extraction,
        "Step 8",
        "Agentic extraction",
        "Agentic extraction with large tables",
    ),
    (
        test_step9_single_doc_discovery,
        "Step 9",
        "Single-doc discovery",
        "Single-document discovery",
    ),
    (
        test_step10_multi_doc_discovery,
        "Step 10",
        "Multi-doc discovery",
        "Multi-document discovery",
    ),
    # Step 11 (test-compare) only runs inferences against a test set — same
    # shape as Steps 3-10 with no shared-stack mutation — so it is safe to run
    # in the parallel pool. (Previously sequential for no functional reason.)
    (
        test_step11_test_compare,
        "Step 11",
        "test-compare",
        "Test comparison (idp-cli test-compare)",
    ),
    # Step 13: read-only IAM check that the deployed roles carry the permissions
    # boundary (probes no longer test this, so the primary suite must). Safe in
    # the parallel pool — no shared-stack mutation.
    (
        test_step13_permission_boundaries,
        "Step 13",
        "Permission boundaries",
        "IAM permissions boundaries attached to deployed roles",
    ),
    # Step 15: the composition no offline suite can see -- a mapping as the API
    # stores it, against the key an upload creates, resolved by the real ingest
    # Lambda. Reads tracking-row provenance rather than waiting for extraction, so
    # it is cheap enough for the parallel pool; creates its own profile, mappings
    # and documents and always deletes the mappings (anything else it leaves is
    # run-scoped and goes with the stack), so it does not mutate shared stack
    # state other steps depend on.
    (
        test_step15_config_prefix_mappings,
        "Step 15",
        "Config prefix mappings",
        "Config prefix mapping routing at ingest (all three conflict modes)",
    ),
    # Step 14: pipeline hooks. Safe in the parallel pool — it registers its hook
    # in its OWN config version and never activates it, so the other steps
    # (which use `default` or their own versions) are unaffected. It does create
    # a Lambda + role, both removed in its own `finally`.
    (
        test_step14_pipeline_hooks,
        "Step 14",
        "Pipeline hooks",
        "Pipeline hooks end-to-end (preprocessing + postprocessing, mutation persisted)",
    ),
    (
        test_step16_quick_start_bootstrap,
        "Step 16",
        "Quick Start bootstrap",
        "Quick Start schema authoring saves a profile (idp-cli bootstrap)",
    ),
]
# Step 12 stays sequential: its dynamic RBAC harness temporarily flips
# ADMIN_USER_PASSWORD_AUTH on the shared UI app client (a stack-wide auth
# mutation) and restores it, so interleaving it with API-hitting parallel
# tests would corrupt them. Runs alone after the parallel pool drains.
SEQUENTIAL_TEST_STEPS = [
    (
        test_step12_api_rbac,
        "Step 12",
        "API RBAC",
        "API RBAC authorization tests (static scan + dynamic matrix)",
    ),
    # Step 17 is sequential for a different reason from Step 12: it is not a
    # stack-wide mutation, it is just slow and bursty. It waits on an external
    # scan for up to 15 minutes, and running it alongside the parallel pool would
    # add its wait to the pool's wall clock for no benefit, since a document
    # held at the gate is not a failure.
    (
        test_step17_malware_gate,
        "Step 17",
        "Malware gate",
        "Malware-scanning ingest gate refuses a known-bad (EICAR) upload",
    ),
]
ALL_TEST_STEPS = PARALLEL_TEST_STEPS + SEQUENTIAL_TEST_STEPS


#: The malware-scanning modes the integration deploy accepts.
_INTEGRATION_MALWARE_MODES = ("CREATE_PLAN", "GATE_ONLY", "DISABLED")


def _integration_malware_mode():
    """The ``MalwareScanning`` mode for the primary integration deploy.

    Separate from the deploy function, and pure, so it is testable without
    reaching an AWS call: the validation has to run before the deploy, and a
    test that drove the deploy to reach it would make real IAM calls.

    Defaults to ``CREATE_PLAN`` so the nightly suite exercises the gate. The
    override exists because the two ways `CREATE_PLAN` fails are both outside
    this template and both fail the WHOLE suite rather than step 17: the
    deployment role needs `guardduty:*` applied out of band, and the account
    needs a free slot against the 25-plan-per-Region quota. Either missing gives
    a stack ``CREATE_FAILED`` before any test runs, and with the mode hardcoded
    there was no way to get a pipeline green again without a code change.
    """
    mode = os.environ.get("IDP_INTEGRATION_MALWARE_MODE", "CREATE_PLAN")
    if mode not in _INTEGRATION_MALWARE_MODES:
        raise ValueError(
            f"IDP_INTEGRATION_MALWARE_MODE must be one of "
            f"{', '.join(_INTEGRATION_MALWARE_MODES)}, got {mode!r}"
        )
    if mode != "CREATE_PLAN":
        print(
            f"⚠️  MalwareScanning={mode} (from IDP_INTEGRATION_MALWARE_MODE). "
            f"The malware gate step will report a skip rather than exercising "
            f"GuardDuty."
        )
    return mode


# ---------------------------------------------------------------------------
# The IaC switch: deploy the primary stack with CloudFormation (the default) or
# with Terraform, from the module `idp-cli publish --terraform` builds.
#
# What a Terraform run changes, and nothing else: publish also builds the module;
# the deploy is `idp-cli deploy --terraform`; the health check reads the
# CloudFormation label stack and `terraform output`; teardown is
# `idp-cli delete --terraform` plus the sweeps of what it retains; and the failure
# evidence is the tail of the Terraform log instead of stack events. The numbered
# steps run unchanged: they address the deployment by its stack name, and the
# SDK's hook answers their CloudFormation resource lookups from the label stack's
# resource directory (install_terraform_stack_hook, for this process; every
# `idp-cli` subprocess gets it from `import idp_sdk`).
#
# The variant probes and the weekly region runs stay CloudFormation-only, and a
# Terraform run that asks for either is refused (terraform_unsupported_reason).
# ---------------------------------------------------------------------------

IAC_VARIABLE = "IDP_IAC"
IAC_CLOUDFORMATION = "cloudformation"
IAC_TERRAFORM = "terraform"
IAC_MODES = (IAC_CLOUDFORMATION, IAC_TERRAFORM)

#: The binary `idp-cli deploy/delete --terraform` runs: `terraform`, `tofu` or a
#: path. When it is the default and not on PATH, ensure_terraform_binary installs
#: the pinned release below.
TERRAFORM_BIN_VARIABLE = "IDP_TERRAFORM_BIN"
#: Where each run's root configuration, local state and module download live.
#: Outside the checkout on purpose: the directory holds a provider binary of
#: several hundred megabytes and a copy of the module's Python, and the offline
#: gates walk the checkout (basedpyright reads gitignored trees too).
TERRAFORM_WORK_ROOT_VARIABLE = "IDP_TERRAFORM_WORK_ROOT"

#: The Terraform release a run installs when none is on PATH, by the installer
#: and lock file the offline Terraform gate uses (scripts/terraform_check.py and
#: scripts/terraform_binaries.lock.json): the archive is installed only when its
#: SHA-256 equals both the vendor's published SHA256SUMS entry and the committed
#: one. Must be a `terraform@<version>` entry in that lock file.
TERRAFORM_BINARY_SPEC = "terraform@1.17.1"

#: Where the run's Terraform state lives, under the CI source bucket: one prefix
#: per deployment, holding the state (S3 backend), the root configuration the
#: deploy runs from, and `run.json`. The startup reaper
#: (cleanup_stale_terraform_deployments) destroys from it when a build died
#: before its own teardown.
TERRAFORM_STATE_PREFIX = "terraform-runs/"
TERRAFORM_STATE_KEY = "terraform.tfstate"
TERRAFORM_RUN_RECORD = "run.json"
#: The root-configuration files kept beside the state, so a later run can destroy
#: the deployment without this build's work directory.
TERRAFORM_ROOT_FILES = ("main.tf", "terraform.tfvars", "backend.tf")
TERRAFORM_BACKEND_FILE = "backend.tf"
#: Beside the state: how many times the startup reaper has failed to destroy
#: this run. Not counted toward the prefix's age, so recording an attempt does
#: not reset the age gate.
TERRAFORM_REAP_ATTEMPTS_KEY = "reap-attempts.json"
#: Failed reaps of one run after which the reaper stops failing builds over it
#: and reports it, non-fatally, for a person to destroy by hand. Every build runs
#: the reaper, so without this one undestroyable deployment would fail every
#: later build, the CloudFormation nightlies included.
TERRAFORM_REAP_MAX_ATTEMPTS = 3
#: The reaper's bound on one dead run's destroy, well under the 180-minute build
#: budget so a stuck destroy cannot take a build's own suite with it. A destroy
#: that times out again after a first attempt is reported, not fatal.
TERRAFORM_REAP_TIMEOUT_SECONDS = 30 * 60
#: How much longer a Terraform destroy takes when the deployment's functions are
#: in a VPC: its root module waits 25 minutes after deleting them before it
#: deletes their roles, so Lambda can release their network interfaces
#: (``ENI_RELEASE_DURATION`` in terraform/translator/idp_tf/translate.py, issue
#: 3044). Every time budget that holds such a destroy adds it.
TERRAFORM_ENI_RELEASE_SECONDS = 25 * 60
#: Added to the reaper's bound for such a deployment, the wait plus a margin: the
#: wait comes at the end of the destroy, so a 30-minute bound would kill every reap.
TERRAFORM_REAP_VPC_EXTRA_SECONDS = TERRAFORM_ENI_RELEASE_SECONDS + 5 * 60
_TFVARS_IN_VPC = re.compile(
    r'^\s*(deploy_in_vpc\s*=\s*"true"|api_gateway_visibility\s*=\s*"PRIVATE")\s*$',
    re.M,
)


def terraform_reap_timeout(tfvars_text: str) -> int:
    """The reaper's bound on destroying a run whose ``terraform.tfvars`` is
    ``tfvars_text``: longer when its functions are in a VPC."""
    if _TFVARS_IN_VPC.search(tfvars_text or ""):
        return TERRAFORM_REAP_TIMEOUT_SECONDS + TERRAFORM_REAP_VPC_EXTRA_SECONDS
    return TERRAFORM_REAP_TIMEOUT_SECONDS


#: The marker every Terraform label stack's description carries
#: (idp_common.utils.terraform_stack.TERRAFORM_SUFFIX, not imported here because
#: the stack sweep runs in every build).
_TERRAFORM_LABEL_MARKER = "(Terraform)"

#: The per-run role Terraform's providers assume: a sibling of the CloudFormation
#: service role in the run's `-iam` pre-stack, with that role's permissions plus
#: Cloud Control, trusting only the identity this build runs as. See
#: terraform_deploy_role_template. Named so the CodeBuild role's
#: `sts:AssumeRole` grant (scripts/sdlc/cfn/codepipeline-s3.yml) can be scoped to
#: `role/idp-*-TFDeployRole`.
TERRAFORM_DEPLOY_ROLE_SUFFIX = "-TFDeployRole"
TERRAFORM_DEPLOY_ROLE_OUTPUT = "TerraformDeployRoleArn"

#: What the build keeps back for the suite and the teardown, out of the
#: CodeBuild project's timeout, before it starts the steps. Both are estimates,
#: not measurements of this run. The suite's share is the least pool deadline a
#: Terraform run may have plus the sequential steps' allowance, derived so the two
#: cannot drift apart; a Terraform destroy of the whole stack plus the
#: retained-resource sweep is budgeted at 40 minutes. A Terraform run that does
#: not have both left after publish and deploy is refused, and torn down, rather
#: than killed mid-destroy by the project timeout with its resources standing.
TERRAFORM_SUITE_ALLOWANCE_SECONDS = (
    TERRAFORM_POOL_DEADLINE_FLOOR_SECONDS + SEQUENTIAL_STEPS_ALLOWANCE_SECONDS
)
TERRAFORM_TEARDOWN_RESERVE_SECONDS = 40 * 60


def terraform_teardown_reserve_seconds(environ=None, options=None) -> int:
    """TERRAFORM_TEARDOWN_RESERVE_SECONDS, plus TERRAFORM_ENI_RELEASE_SECONDS when
    this build deploys into the test VPC (terraform_vpc_mode), whose destroy waits
    for Lambda to release the functions' network interfaces."""
    if terraform_vpc_mode(environ, options):
        return TERRAFORM_TEARDOWN_RESERVE_SECONDS + TERRAFORM_ENI_RELEASE_SECONDS
    return TERRAFORM_TEARDOWN_RESERVE_SECONDS


#: Files in the run's Terraform directory holding each `idp-cli` command's
#: output. `idp-cli deploy --terraform` streams `init` and `apply` to stderr, so
#: this is the Terraform log, and its tail is the failure evidence.
TERRAFORM_DEPLOY_LOG = "idp-cli-deploy.log"
TERRAFORM_DELETE_LOG = "idp-cli-delete.log"
TERRAFORM_LOG_TAIL_LINES = 120

#: The re-plan after apply (check_terraform_convergence): its output, and the
#: saved plan `show -json` reads. The plan file holds every planned value,
#: sensitive ones in clear, so it is deleted once read and never copied to S3.
TERRAFORM_REPLAN_LOG = "terraform-replan.log"
TERRAFORM_REPLAN_PLAN_FILE = "replan.tfplan"
#: A refresh of every resource through Cloud Control, which is most of a plan's
#: time; an estimate, well under the suite allowance below.
TERRAFORM_REPLAN_TIMEOUT_SECONDS = 45 * 60
#: How many changed addresses the failure names before it summarises the rest.
TERRAFORM_REPLAN_LISTED_CHANGES = 25
#: The step_results row the re-plan's verdict is reported under.
TERRAFORM_CONVERGENCE_STEP = "Step 2b: Terraform re-plan after apply is empty"
#: The step_results row a Terraform run refused before the steps reports under.
TERRAFORM_STEPS_REFUSED_ROW = "Steps not started (too little build time left)"
#: The step_results row a run reports under when Review Routing could not be
#: switched off, so the steps were not started.
REVIEW_ROUTING_OFF_ROW = "Steps not started (Review Routing could not be switched off)"

#: The resource-parity check (check_terraform_parity): a CloudFormation twin of
#: the same commit, deployed beside the Terraform deployment, compared with it by
#: terraform/tools/parity.py against that tool's baseline. Opt-in per schedule,
#: and only on a Terraform run: the variable the schedule carries, the field it
#: reaches the build in, and the suffix of the twin's stack name.
TERRAFORM_PARITY_VARIABLE = "IDP_TERRAFORM_PARITY"
TERRAFORM_PARITY_OPTION = "terraform_parity"
TERRAFORM_PARITY_TWIN_SUFFIX = "cfn"
#: The step_results row the parity verdict is reported under.
TERRAFORM_PARITY_STEP = (
    "Step 2c: Terraform deployment matches its CloudFormation twin "
    "(terraform/tools/parity.py)"
)
#: How long the parity check waits, after the Terraform deploy and its re-plan,
#: for the twin's deploy to finish. The two deploys start together, so this is
#: the margin by which the CloudFormation deploy may be the slower one.
TERRAFORM_PARITY_TWIN_WAIT_SECONDS = 60 * 60
#: How many differences the row names before it summarises the rest.
TERRAFORM_PARITY_LISTED_DIFFERENCES = 25


#: Heads the consolidated summary, and marks the failure email's subject, on a
#: Terraform run, so its result is never read as the CloudFormation nightly's.
#: The Terraform schedule runs every night too, so the label names the deploy
#: tool, which is what tells the two apart, rather than relying on cadence.
TERRAFORM_RUN_LABEL = "NIGHTLY TERRAFORM RUN"


@dataclass
class TerraformRun:
    """What a Terraform deploy of the primary stack needs beside the stack name.

    ``role_arn`` is filled in by the deploy attempt, once the run's `-iam`
    pre-stack has created the role; the teardown reads it from here.
    """

    module_url: str
    directory: str
    binary: str
    state_bucket: str = ""
    role_arn: str | None = None

    def state_prefix(self, stack_name: str) -> str:
        return f"{TERRAFORM_STATE_PREFIX}{stack_name}/"


def iac_mode(environ: dict | None = None, options: dict | None = None) -> str:
    """How this run deploys the primary stack: ``cloudformation`` or ``terraform``.

    ``IDP_IAC`` in the environment wins, which is how a run started by hand
    selects it. In CI the GitLab job's environment does not reach CodeBuild, so
    integration_test_deployment.py records the schedule's choice in
    ci_run_options.json as ``iac`` and that is read next. Neither set means
    CloudFormation. An unknown value raises ValueError rather than falling back:
    a typo deploying with CloudFormation would report a Terraform result that
    never ran.
    """
    env = os.environ if environ is None else environ
    value = str(env.get(IAC_VARIABLE, "")).strip().lower()
    if not value and isinstance(options, dict):
        value = str(options.get("iac") or "").strip().lower()
    value = value or IAC_CLOUDFORMATION
    if value not in IAC_MODES:
        raise ValueError(
            f"{IAC_VARIABLE} must be one of {', '.join(IAC_MODES)}, got {value!r}"
        )
    return value


def terraform_run(environ: dict | None = None) -> bool:
    """Whether this build deploys with Terraform. main() writes the resolved mode
    back to IDP_IAC, so this reads the environment only."""
    env = os.environ if environ is None else environ
    return str(env.get(IAC_VARIABLE, "")).strip().lower() == IAC_TERRAFORM


def terraform_unsupported_reason(environ: dict | None = None) -> str | None:
    """Why this build cannot run in Terraform mode, or None when it can.

    The variant probes deploy their own stacks with CloudFormation parameters
    and the weekly region runs have no published Terraform module path tested
    outside PRIMARY_CI_REGION, so both stay CloudFormation-only. Combining
    either with Terraform is refused rather than half-honoured: running the
    CloudFormation probes beside a Terraform primary would label a mixed run as
    one or the other.
    """
    env = os.environ if environ is None else environ
    if variant_probe_run(env) or (
        str(env.get("IDP_TEST_APIGW_HOSTING", "false")).strip().lower() == "true"
    ):
        return (
            f"{IAC_VARIABLE}=terraform cannot run the deployment-variant probes: "
            "they deploy through CloudFormation only. Run the probes on their "
            "own schedule, or unset IDP_RUN_PROBES / IDP_TEST_APIGW_HOSTING."
        )
    region = region_run(env)
    if region is not None:
        return (
            f"{IAC_VARIABLE}=terraform runs in {PRIMARY_CI_REGION} only; this "
            f"build is in {region}, a weekly region run, which stays CloudFormation."
        )
    return None


#: The weekly Terraform VPC run: a Terraform run whose primary stack is deployed
#: into the persistent test VPC (the ids _test_vpc_params reads). The schedule
#: carries IDP_TERRAFORM_VPC=true beside IDP_IAC=terraform, and the choice reaches
#: the build in ci_run_options.json as ``terraform_vpc``.
TERRAFORM_VPC_VARIABLE = "IDP_TERRAFORM_VPC"
TERRAFORM_VPC_RUN_LABEL = "WEEKLY TERRAFORM VPC RUN"


def terraform_vpc_mode(
    environ: dict | None = None, options: dict | None = None
) -> bool:
    """Whether this build deploys the Terraform primary stack into the test VPC:
    IDP_TERRAFORM_VPC in the environment (a run started by hand), else the
    schedule's choice in ci_run_options.json. main() writes the answer back."""
    env = os.environ if environ is None else environ
    value = str(env.get(TERRAFORM_VPC_VARIABLE, "")).strip().lower()
    if not value and isinstance(options, dict):
        value = "true" if options.get("terraform_vpc") is True else ""
    return value == "true"


def terraform_vpc_param_pairs(environ: dict | None = None) -> list[str]:
    """The `--parameters` pairs a Terraform VPC run adds to the primary ones.

    Empty when this is not a VPC run. Raises ValueError when it is one and the
    persistent test VPC's ids are absent: unlike a requires_vpc probe, which
    skips, this run exists only to deploy into a VPC, so deploying without one
    would report a VPC result for a stack that was not in a VPC.
    """
    env = os.environ if environ is None else environ
    if not terraform_vpc_mode(env):
        return []
    if not terraform_run(env):
        raise ValueError(
            f"{TERRAFORM_VPC_VARIABLE}=true needs {IAC_VARIABLE}=terraform: the "
            "VPC settings are applied by the Terraform deploy only"
        )
    if terraform_parity_mode(env):
        raise ValueError(
            f"{TERRAFORM_VPC_VARIABLE}=true cannot be combined with "
            f"{TERRAFORM_PARITY_VARIABLE}=true: the parity check's CloudFormation "
            "twin is deployed outside the VPC"
        )
    vpc = _test_vpc_params(env)
    if vpc is None:
        raise ValueError(
            f"{TERRAFORM_VPC_VARIABLE}=true, but the persistent test VPC is not "
            "configured (IDP_TEST_VPC_ID / IDP_TEST_PRIVATE_SUBNET_IDS / "
            "IDP_TEST_LAMBDA_SG_ID / IDP_TEST_APIGW_VPCE_ID)"
        )
    return [f"{key}={value}" for key, value in vpc.items()]


def terraform_work_directory(stack_name: str, environ: dict | None = None) -> str:
    """The absolute ``--terraform-dir`` for this run's deployment."""
    env = os.environ if environ is None else environ
    root = env.get(TERRAFORM_WORK_ROOT_VARIABLE) or os.path.join(
        os.path.expanduser("~"), ".idp-terraform-runs"
    )
    return os.path.abspath(os.path.join(root, stack_name))


def _terraform_check():
    """scripts/terraform_check.py, the offline gate's installer and pins."""
    scripts_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import terraform_check

    return terraform_check


def ensure_terraform_binary(environ: dict | None = None, *, installer=None) -> str:
    """The absolute path of the Terraform binary this run uses.

    ``IDP_TERRAFORM_BIN`` (default ``terraform``) found on PATH is used as is. The
    default not on PATH, which is the CodeBuild image, gets TERRAFORM_BINARY_SPEC
    from terraform_check's installer, which refuses an archive whose checksum is
    not the locked one. A binary named explicitly and not found raises, because
    installing a different one in its place would test something nobody asked
    for.
    """
    env = os.environ if environ is None else environ
    wanted = env.get(TERRAFORM_BIN_VARIABLE) or "terraform"
    found = shutil.which(wanted)
    if found:
        return os.path.abspath(found)
    if wanted != "terraform":
        raise RuntimeError(
            f"{TERRAFORM_BIN_VARIABLE}={wanted!r} was not found on PATH or as a path"
        )
    check = _terraform_check()
    binary = check.Binary.parse(TERRAFORM_BINARY_SPEC)
    cache = Path(os.path.dirname(terraform_work_directory("x", env))) / "tools"
    plat = check.current_platform()
    print(f"📥 Installing {binary} ({plat}) with scripts/terraform_check.py")
    try:
        path = (installer or check.install)(binary, cache, plat)
    except check.GateError as e:
        raise RuntimeError(str(e)) from None
    print(f"✅ {binary} installed at {path} (checksum matches the lock file)")
    return str(path)


def write_terraform_pins(directory: str) -> str:
    """Write the offline gate's provider-override file into ``directory``.

    The same file, from the same function, that scripts/terraform_check.py writes
    before its `init`: exact versions for the aws, awscc and time providers, from
    scripts/terraform_binaries.lock.json and the vendored awscc schema. Without it
    `init` would take the newest provider releases on the day.
    """
    check = _terraform_check()
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, check.OVERRIDE_FILE)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(check.override_tf(check.gate_providers([])))
    return path


def render_terraform_backend(bucket: str, key: str, region: str) -> str:
    """An S3 backend block: the state in the CI bucket, encrypted at rest."""
    return "\n".join(
        [
            "# Written by scripts/sdlc/codebuild_deployment.py: this run's state,",
            "# kept in the CI bucket so a later run can destroy the deployment.",
            "terraform {",
            '  backend "s3" {',
            f"    bucket  = {json.dumps(bucket)}",
            f"    key     = {json.dumps(key)}",
            f"    region  = {json.dumps(region)}",
            "    encrypt = true",
            # S3-native state locking (Terraform 1.10 and later; the pinned
            # TERRAFORM_BINARY_SPEC is newer), so the reaper of a later build and
            # a run still destroying cannot write the same state at once.
            "    use_lockfile = true",
            "  }",
            "}",
            "",
        ]
    )


def _terraform_state_bucket(environ: dict | None = None) -> str:
    """The CI source bucket, which publish already uploads to and the build role
    holds `s3:*` on."""
    env = os.environ if environ is None else environ
    return f"genaiic-sdlc-sourcecode-{ci_account_id(env)}-{ci_region(env)}"


def _caller_principal_arn(sts=None) -> str:
    """The IAM principal this build runs as, for the deploy role's trust policy.

    An assumed-role session ARN (`arn:...:sts::<acct>:assumed-role/<role>/<session>`)
    names the role, which is what a trust policy takes. The role path is not in
    the session ARN; the CodeBuild role is created without one.
    """
    arn = (sts or boto3.client("sts")).get_caller_identity()["Arn"]
    match = re.match(r"^arn:([^:]+):sts::(\d{12}):assumed-role/([^/]+)/", arn)
    if match:
        partition, account, role = match.groups()
        return f"arn:{partition}:iam::{account}:role/{role}"
    return arn


class _CfnLongFormLoader(_YamlLoaderBase):
    """Reads a CloudFormation template with short-form intrinsics rewritten to
    long form (`!Sub x` → `{"Fn::Sub": x}`), so it can be re-emitted as JSON.
    A safe loader whose one addition returns plain data."""


def _cfn_long_form(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    if suffix == "Ref":
        return {"Ref": value}
    if suffix == "GetAtt" and isinstance(value, str):
        value = value.split(".", 1)
    return {f"Fn::{suffix}": value}


_CfnLongFormLoader.add_multi_constructor("!", _cfn_long_form)


#: What a Terraform-migration run's deploy role holds beyond a nightly's: the
#: driver's preflight reads the account's IAM role count against its quota
#: (iam:GetAccountSummary, which takes no resource but "*") before two
#: deployments holding several hundred roles between them are started. Read-only.
TERRAFORM_MIGRATION_ROLE_ADDITIONS = (
    {
        "Sid": "TerraformMigrationRoleQuotaRead",
        "Effect": "Allow",
        "Action": ["iam:GetAccountSummary"],
        "Resource": "*",
    },
)


#: What a Terraform host with EnableExtensionTerraformRunner=true needed beyond
#: the service role, which grants nothing in ECS, while that host created the
#: extension Terraform runner. The runner was removed in 0.7.1: such a host now
#: keeps only the runner's state location (its bucket, boundary policy and host
#: values), which the service role's own grants cover, and creates no ECS
#: resource (test_weekly_terraform_no_cloudformation.py::
#: test_the_runner_host_declares_no_ecs_resource), so nothing a deploy makes uses
#: these grants. The weekly no-CloudFormation run deploys such a host
#: (run_terraform_no_cloudformation) and still adds them. The cluster and
#: task-definition lifecycle the aws provider's aws_ecs_cluster and
#: aws_ecs_task_definition call: CreateCluster,
#: RegisterTaskDefinition, DescribeTaskDefinition and DeregisterTaskDefinition on
#: "*", because they take no resource ARN, and every other call on the clusters and
#: task definitions whose names start with the managed prefix, which the runner's
#: cluster (``<stack>-FeaturePlatformStack-ExtensionTerraformRunnerCluster-<hash>``)
#: and task family (``<stack>-extension-terraform-runner``) did; and iam:PassRole to
#: ecs-tasks only, which registering a task
#: definition with a task and an execution role requires, on the same role-name
#: prefix the service role's own PassRole grant already covers (``role/idp*``).
TERRAFORM_EXTENSION_RUNNER_ROLE_ADDITIONS = (
    {
        "Sid": "TerraformExtensionRunnerClusterAndTaskDefinition",
        "Effect": "Allow",
        "Action": [
            "ecs:CreateCluster",
            "ecs:RegisterTaskDefinition",
            "ecs:DeregisterTaskDefinition",
            "ecs:DescribeTaskDefinition",
        ],
        "Resource": "*",
    },
    {
        "Sid": "TerraformExtensionRunnerOwnClusterAndTaskDefinition",
        "Effect": "Allow",
        "Action": [
            "ecs:DeleteCluster",
            "ecs:DescribeClusters",
            "ecs:UpdateCluster",
            "ecs:UpdateClusterSettings",
            "ecs:PutClusterCapacityProviders",
            "ecs:TagResource",
            "ecs:UntagResource",
            "ecs:ListTagsForResource",
        ],
        "Resource": [
            {
                "Fn::Sub": "arn:${AWS::Partition}:ecs:${AWS::Region}:${AWS::AccountId}:"
                "cluster/${ManagedStackNamePrefix}*"
            },
            {
                "Fn::Sub": "arn:${AWS::Partition}:ecs:${AWS::Region}:${AWS::AccountId}:"
                "task-definition/${ManagedStackNamePrefix}*"
            },
        ],
    },
    {
        "Sid": "TerraformExtensionRunnerPassRoleToEcsTasks",
        "Effect": "Allow",
        "Action": ["iam:PassRole"],
        "Resource": [
            {
                "Fn::Sub": "arn:${AWS::Partition}:iam::${AWS::AccountId}:"
                "role/${ManagedStackNamePrefix}*"
            },
        ],
        "Condition": {
            "StringEquals": {
                "iam:PassedToService": {"Fn::Sub": "ecs-tasks.${AWS::URLSuffix}"}
            }
        },
    },
)


def terraform_deploy_role_template(
    service_role_template_text: str,
    terraform_migration: bool = False,
    extension_runner: bool = False,
) -> dict:
    """The CI pre-stack for a Terraform run: the customer service-role template
    plus a sibling role Terraform assumes.

    Derived, not copied, so the two cannot drift: the sibling carries the service
    role's own inline policies by value — every scoping it has (the boundary
    condition on role creation, the name-prefix limits, the denies) — plus
    `cloudcontrol:*` for the awscc resources, and a Deny on changing itself
    mirroring the one that protects the service role. Its trust admits only the
    principal passed as TerraformDeployerPrincipalArn (this build's role), not
    the CloudFormation service: CloudFormation assumes the service role, and the
    customer-published template, whose trust is unchanged here, is not edited.
    """
    import copy

    doc = yaml.load(service_role_template_text, Loader=_CfnLongFormLoader)  # nosec B506 - safe-loader subclass
    service = doc["Resources"]["CloudFormationServiceRole"]
    role = copy.deepcopy(service)
    props = role["Properties"]
    props["RoleName"] = {"Fn::Sub": "${AWS::StackName}" + TERRAFORM_DEPLOY_ROLE_SUFFIX}
    props["AssumeRolePolicyDocument"] = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "AllowOnlyThisRunsTerraformDeployer",
                "Effect": "Allow",
                "Principal": {"AWS": {"Ref": "TerraformDeployerPrincipalArn"}},
                "Action": "sts:AssumeRole",
            }
        ],
    }
    deny_self = None
    for policy in props.get("Policies", []):
        for statement in policy["PolicyDocument"]["Statement"]:
            if statement.get("Sid") == "DenyModifyingThisServiceRole":
                deny_self = copy.deepcopy(statement)
    if deny_self is None:
        raise ValueError(
            "the service-role template has no DenyModifyingThisServiceRole "
            "statement to mirror onto the Terraform deploy role"
        )
    deny_self["Sid"] = "DenyModifyingThisTerraformDeployRole"
    deny_self["Resource"] = {
        "Fn::Sub": "arn:${AWS::Partition}:iam::${AWS::AccountId}:role/"
        "${AWS::StackName}" + TERRAFORM_DEPLOY_ROLE_SUFFIX
    }
    props["Policies"].append(
        {
            "PolicyName": "TerraformDeployAdditions",
            "PolicyDocument": {
                "Version": "2012-10-17",
                "Statement": [
                    {
                        # The awscc provider creates resources through Cloud
                        # Control, which then calls each service as this role, so
                        # the service grants above still decide what it can do.
                        "Sid": "TerraformCloudControl",
                        "Effect": "Allow",
                        "Action": ["cloudcontrol:*"],
                        "Resource": "*",
                    },
                    {
                        # Cloud Control's AWS::IAM::ManagedPolicy delete handler
                        # lists what a policy is attached to before deleting it,
                        # which CloudFormation's own handling never needed. Read
                        # only, and only on the policies the service role's
                        # ManagedPoliciesWithinNamePrefix lets this role create.
                        "Sid": "TerraformManagedPolicyEntities",
                        "Effect": "Allow",
                        "Action": ["iam:ListEntitiesForPolicy"],
                        "Resource": [
                            {
                                "Fn::Sub": "arn:${AWS::Partition}:iam::${AWS::AccountId}:"
                                "policy/${ManagedStackNamePrefix}*"
                            },
                            {
                                "Fn::Sub": "arn:${AWS::Partition}:iam::${AWS::AccountId}:"
                                "policy/*/${ManagedStackNamePrefix}*"
                            },
                        ],
                    },
                    *(
                        copy.deepcopy(list(TERRAFORM_MIGRATION_ROLE_ADDITIONS))
                        if terraform_migration
                        else []
                    ),
                    *(
                        copy.deepcopy(list(TERRAFORM_EXTENSION_RUNNER_ROLE_ADDITIONS))
                        if extension_runner
                        else []
                    ),
                    deny_self,
                ],
            },
        }
    )
    doc["Parameters"]["TerraformDeployerPrincipalArn"] = {
        "Type": "String",
        "Description": "The IAM principal allowed to assume the Terraform deploy role.",
        "AllowedPattern": r"^arn:[a-z0-9-]+:iam::\d{12}:(role|user)/.+$",
    }
    doc["Resources"]["TerraformDeployRole"] = role
    doc.setdefault("Outputs", {})[TERRAFORM_DEPLOY_ROLE_OUTPUT] = {
        "Description": "ARN of the role Terraform's providers assume for this run",
        "Value": {"Fn::GetAtt": ["TerraformDeployRole", "Arn"]},
    }
    return doc


def _wait_until_assumable(role_arn, sts=None, attempts=12, delay=10):
    """Wait out IAM propagation of a role this run just created.

    A new role's trust policy can refuse sts:AssumeRole for some seconds after
    CreateRole returns, and `init` would then fail the whole deploy on it.
    """
    client = sts or boto3.client("sts")
    for attempt in range(1, attempts + 1):
        try:
            client.assume_role(
                RoleArn=role_arn,
                RoleSessionName="idp-tf-propagation",
                DurationSeconds=900,
            )
            return True
        except Exception as e:  # noqa: BLE001
            if attempt == attempts:
                print(f"⚠️ {role_arn} still not assumable: {e}")
                return False
            time.sleep(delay)
    return False


class _assumed_role_default_session:
    """Run boto3's default session as ``role_arn`` for the duration.

    The retained-resource sweep deletes log groups and other resources the build
    role has no grant on; the Terraform deploy role created them and can delete
    them. Switches boto3.DEFAULT_SESSION, which every `boto3.client(...)` in the
    SDK helpers reads, and restores it on exit. Only used on the main thread
    after the suite, when no other thread is making calls that matter.
    """

    def __init__(self, role_arn):
        self.role_arn = role_arn
        self._saved = None

    def __enter__(self):
        self._saved = boto3.DEFAULT_SESSION
        if not self.role_arn:
            return self
        creds = boto3.client("sts").assume_role(
            RoleArn=self.role_arn, RoleSessionName="idp-tf-sweep", DurationSeconds=3600
        )["Credentials"]
        boto3.setup_default_session(
            aws_access_key_id=creds["AccessKeyId"],
            aws_secret_access_key=creds["SecretAccessKey"],
            aws_session_token=creds["SessionToken"],
            region_name=ci_region(),
        )
        return self

    def __exit__(self, *exc):
        boto3.DEFAULT_SESSION = self._saved
        return False


def install_terraform_stack_hook():
    """Route this process's CloudFormation resource lookups through the label stack.

    Several steps and the teardown read the stack's resources with boto3 here,
    not through `idp-cli`. For a Terraform deployment CloudFormation itself knows
    only the label's one resource; the hook (the one `import idp_sdk` installs)
    answers ListStackResources, DescribeStackResource(s) and nested DescribeStacks
    from the resource directory instead, and passes every other call and every
    CloudFormation stack through unchanged. It attaches to clients created after
    this call, so main() calls it before the first CloudFormation client.
    """
    from idp_common.utils.terraform_stack import install

    install()


def _primary_param_pairs(permissions_boundary_arn, malware_mode):
    """The `--parameters` pairs both deploy paths pass, in one place, so the
    Terraform deploy carries exactly the CloudFormation deploy's parameters."""
    return [
        # Must equal the service role's CreatedRolePermissionsBoundaryArn.
        f"PermissionsBoundaryArn={permissions_boundary_arn}",
        f"MalwareScanning={malware_mode}",
        # MCP is off by default, and the deploy path's MCP resources (gateway,
        # interceptor, credential registry) are exercised only if it is on.
        "EnableMCP=true",
    ]


def build_terraform_deploy_command(stack_name, admin_email, terraform, param_pairs):
    """`idp-cli deploy --terraform`, with the pairs as ONE quoted `--parameters`
    value for the reason the CloudFormation deploy gives (issue #1371).

    No `--role-arn`: that is the CloudFormation service role, which only
    CloudFormation can assume. Terraform's providers assume the run's Terraform
    deploy role instead (`--terraform-assume-role-arn`), a sibling of the service
    role with the same scoping. No `--wait`: the Terraform deploy always waits.
    """
    cmd = (
        f"idp-cli deploy --terraform --stack-name {shlex.quote(stack_name)}"
        f" --admin-email {shlex.quote(admin_email)}"
        f" --terraform-module-url {shlex.quote(terraform.module_url)}"
        f" --terraform-dir {shlex.quote(terraform.directory)}"
        f" --terraform-bin {shlex.quote(terraform.binary)}"
    )
    if terraform.role_arn:
        cmd += f" --terraform-assume-role-arn {shlex.quote(terraform.role_arn)}"
    return cmd + f' --parameters "{",".join(param_pairs)}"'


def build_terraform_delete_command(stack_name, terraform):
    """`idp-cli delete --terraform`. `--force-delete-all` is refused with
    `--terraform`, so what it retains is swept by cleanup_terraform_deployment."""
    cmd = (
        f"idp-cli delete --terraform --stack-name {shlex.quote(stack_name)}"
        f" --terraform-dir {shlex.quote(terraform.directory)}"
        f" --terraform-bin {shlex.quote(terraform.binary)}"
    )
    if terraform.role_arn:
        cmd += f" --terraform-assume-role-arn {shlex.quote(terraform.role_arn)}"
    return cmd + " --force"


def judge_terraform_health(label_stdout, output_returncode):
    """(healthy, detail) for a Terraform deployment.

    Healthy means the CloudFormation label stack exists in a COMPLETE state with
    a description carrying ``(Terraform)``, and `terraform output` succeeded. A
    stack of that name WITHOUT the marker is a CloudFormation stack, which a
    Terraform deploy must never be reported as having produced.
    """
    from idp_common.utils.terraform_stack import TERRAFORM_SUFFIX

    text = (label_stdout or "").strip()
    status, _, description = text.partition("\t")
    if not text or "does not exist" in text:
        return False, "the label stack does not exist"
    if "COMPLETE" not in status or "ROLLBACK" in status:
        return False, f"the label stack is {status or 'in an unknown state'}"
    if TERRAFORM_SUFFIX not in description:
        return False, (
            f"the stack's description carries no {TERRAFORM_SUFFIX} marker, so it "
            "is not a Terraform deployment's label stack"
        )
    if output_returncode != 0:
        return False, f"`terraform output` exited {output_returncode}"
    return True, f"label stack {status}, terraform output readable"


def _write_terraform_log(directory, name, result):
    """Keep one `idp-cli` command's output beside its state. Best effort."""
    try:
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, name), "w", encoding="utf-8") as handle:
            handle.write(f"$ {result.args}\n")
            handle.write(result.stdout or "")
            handle.write(result.stderr or "")
            handle.write(f"\n[exit {result.returncode}]\n")
    except OSError as e:
        print(f"⚠️ Could not write {name}: {e}")


def terraform_log_tail(directory, lines=TERRAFORM_LOG_TAIL_LINES):
    """The last ``lines`` of the run's Terraform logs, newest command last.

    This is the Terraform run's failure evidence: there are no stack events, and
    `apply` names the failing resource and the provider's error in its output.
    """
    chunks = []
    for name in (TERRAFORM_DEPLOY_LOG, TERRAFORM_REPLAN_LOG, TERRAFORM_DELETE_LOG):
        path = os.path.join(directory, name)
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                chunks.append(
                    f"--- {name} ---\n" + "".join(handle.readlines()[-lines:])
                )
        except OSError:
            continue
    return "\n".join(chunks) or f"(no Terraform log found under {directory})"


def stage_terraform_root(stack_name, admin_email, terraform, param_pairs, s3=None):
    """Write the root configuration, backend and provider pins, and copy them to
    the state prefix, BEFORE `init`.

    `idp-cli deploy --terraform` would write main.tf and terraform.tfvars itself,
    but only once it starts; a build killed during the apply would then leave
    state in S3 with nothing to destroy it from. Writing them first with the
    SDK's own writer (the deploy then rewrites main.tf to point at the module it
    extracts locally, and keeps the tfvars) and copying them up means the reaper
    always has the configuration the state belongs to. `run.json` records what it
    needs beside them.
    """
    # Private SDK module on purpose: the writer `deploy --terraform` itself uses.
    from idp_sdk._core import terraform_deploy as tf  # noqa: TID251

    region = ci_region()
    directory = Path(terraform.directory)
    manifest = tf.load_module_manifest(terraform.module_url)
    parameters = dict(pair.split("=", 1) for pair in param_pairs)
    tf.write_root_config(
        directory,
        region=region,
        module_url=terraform.module_url,
        stack_name=stack_name,
        admin_email=admin_email,
        parameters=parameters,
        manifest=manifest,
        assume_role_arn=terraform.role_arn,
    )
    prefix = terraform.state_prefix(stack_name)
    (directory / TERRAFORM_BACKEND_FILE).write_text(
        render_terraform_backend(
            terraform.state_bucket, prefix + TERRAFORM_STATE_KEY, region
        )
    )
    pins = write_terraform_pins(str(directory))
    client = s3 or boto3.client("s3", config=_THROTTLE_RETRY_CONFIG)
    for name in (*TERRAFORM_ROOT_FILES, os.path.basename(pins)):
        client.put_object(
            Bucket=terraform.state_bucket,
            Key=prefix + name,
            Body=(directory / name).read_bytes(),
            ServerSideEncryption="AES256",
        )
    record = {
        "stack_name": stack_name,
        "region": region,
        "module_url": terraform.module_url,
        "role_arn": terraform.role_arn,
        "terraform": TERRAFORM_BINARY_SPEC,
        "build_id": os.environ.get("CODEBUILD_BUILD_ID", ""),
        "staged_at": datetime.now(tz=timezone.utc).isoformat(),
    }
    client.put_object(
        Bucket=terraform.state_bucket,
        Key=prefix + TERRAFORM_RUN_RECORD,
        Body=json.dumps(record, indent=2).encode(),
        ServerSideEncryption="AES256",
    )
    print(
        f"[{stack_name}] 🗄️  state and configuration in s3://{terraform.state_bucket}/{prefix}"
    )


def remove_terraform_state(stack_name, terraform, s3=None):
    """Delete the state prefix once the deployment is destroyed, so the reaper
    does not try again. Returns a finding string, or None."""
    client = s3 or boto3.client("s3", config=_THROTTLE_RETRY_CONFIG)
    prefix = terraform.state_prefix(stack_name)
    try:
        paginator = client.get_paginator("list_object_versions")
        for page in paginator.paginate(Bucket=terraform.state_bucket, Prefix=prefix):
            for item in page.get("Versions", []) + page.get("DeleteMarkers", []):
                client.delete_object(
                    Bucket=terraform.state_bucket,
                    Key=item["Key"],
                    VersionId=item["VersionId"],
                )
    except Exception as e:  # noqa: BLE001
        return f"state prefix s3://{terraform.state_bucket}/{prefix} not removed: {e}"
    return None


def terraform_suite_time_shortfall(started, codebuild=None, now=None):
    """Why this Terraform run cannot start the steps, or None.

    Mirrors probe_run_timeout_shortfall: the build's own timeout, read from
    CodeBuild, less what publish and deploy have already used, must still hold
    the suite allowance AND the teardown reserve. A Terraform deployment killed
    mid-destroy by the project timeout leaves its resources standing until the
    startup reaper of a later run, so the steps are not started into that.
    Unreadable (no build id, no permission) is None: a known shortfall is
    refused, an unknown one is not.
    """
    build_id = os.environ.get("CODEBUILD_BUILD_ID", "")
    if not build_id:
        return None
    try:
        client = codebuild or boto3.client("codebuild")
        minutes = int(
            client.batch_get_builds(ids=[build_id])["builds"][0]["timeoutInMinutes"]
        )
    except Exception as error:  # noqa: BLE001
        print(f"⚠️ Could not read this build's timeout ({error}); not checking it")
        return None
    elapsed = (time.monotonic() if now is None else now) - started
    remaining = minutes * 60 - elapsed
    reserve = terraform_teardown_reserve_seconds()
    needed = TERRAFORM_SUITE_ALLOWANCE_SECONDS + reserve
    if remaining >= needed:
        return None
    return (
        f"publish and deploy left {int(remaining // 60)} min of this build's "
        f"{minutes}-min timeout, and a Terraform run keeps "
        f"{TERRAFORM_SUITE_ALLOWANCE_SECONDS // 60} min for the suite plus "
        f"{reserve // 60} min for the destroy; the "
        "steps were not started, so the teardown has time to finish"
    )


#: What _sweep_terraform_resource_directory deletes, by type, with the build's own
#: grants (scripts/sdlc/cfn/codepipeline-s3.yml gives it these on `idp-*`). Every
#: other type in the directory is reported as left behind.
_DIRECTORY_SWEEP_TYPES = (
    "AWS::S3::Bucket",
    "AWS::DynamoDB::Table",
    "AWS::Lambda::Function",
    "AWS::StepFunctions::StateMachine",
)


def _directory_entries(node):
    for entry in node.get("resources", []) or []:
        yield entry
    for child in (node.get("nested") or {}).values():
        yield from _directory_entries(child)


def _sweep_terraform_resource_directory(cf, stack_name, deployer=None, clients=None):
    """Delete what a label stack's resource directory names, before the label goes.

    For a Terraform deployment with NO state left to destroy it from (its build
    died before the state backend existed, or the prefix was removed by hand):
    the label stack is the last record of what the deployment created, and the
    stack reaper deleting it would leave everything behind it unfindable. This
    deletes the types in _DIRECTORY_SWEEP_TYPES and returns the rest, as
    `<type> <physical id>` strings, for the caller to report.
    """
    outputs = {
        o["OutputKey"]: o["OutputValue"]
        for o in cf.describe_stacks(StackName=stack_name)["Stacks"][0].get(
            "Outputs", []
        )
    }
    url = outputs.get("TerraformResourceDirectory", "")
    if not url.startswith("s3://"):
        return [f"{stack_name}: label stack names no resource directory"]
    clients = clients or {}
    s3 = clients.get("s3") or boto3.client("s3", config=_THROTTLE_RETRY_CONFIG)
    bucket, _, key = url[len("s3://") :].partition("/")
    root = json.loads(s3.get_object(Bucket=bucket, Key=key)["Body"].read())["root"]
    if deployer is None:
        # The deleters `--force-delete-all` uses (see _sweep_terraform_retained).
        from idp_sdk._core.stack import StackDeployer  # noqa: TID251

        deployer = StackDeployer(region=ci_region())
    lam = clients.get("lambda") or boto3.client("lambda", config=_THROTTLE_RETRY_CONFIG)
    sfn = clients.get("stepfunctions") or boto3.client(
        "stepfunctions", config=_THROTTLE_RETRY_CONFIG
    )
    delete = {
        "AWS::S3::Bucket": deployer._empty_and_delete_bucket,
        "AWS::DynamoDB::Table": deployer._delete_dynamodb_table,
        "AWS::Lambda::Function": lambda p: lam.delete_function(FunctionName=p),
        "AWS::StepFunctions::StateMachine": lambda p: sfn.delete_state_machine(
            stateMachineArn=p
        ),
    }
    left = []
    for entry in _directory_entries(root):
        kind = entry.get("ResourceType", "")
        physical = entry.get("PhysicalResourceId", "")
        if kind in delete and physical:
            try:
                delete[kind](physical)
                continue
            except Exception as e:  # noqa: BLE001
                left.append(f"{kind} {physical} ({e})")
                continue
        if kind != "AWS::CloudFormation::Stack":
            left.append(f"{kind} {physical}")
    return left


def _changed_paths(before, after, unknown, path=()):
    """Every leaf attribute path at which a planned change differs.

    ``unknown`` is the change's ``after_unknown`` at the same position: a value
    known only after apply counts as changed, since nothing says it will equal
    the stored one. Objects are compared key by key and equal-length lists item
    by item; anything else that differs is changed at its own path.
    """
    if unknown is True:
        return [path]
    if isinstance(before, dict) and isinstance(after, dict):
        unknown = unknown if isinstance(unknown, dict) else {}
        found = []
        for key in sorted(set(before) | set(after) | set(unknown)):
            found += _changed_paths(
                before.get(key), after.get(key), unknown.get(key), (*path, key)
            )
        return found
    if (
        isinstance(before, list)
        and isinstance(after, list)
        and len(before) == len(after)
    ):
        unknown = unknown if isinstance(unknown, list) else []
        found = []
        for index, (old, new) in enumerate(zip(before, after)):
            mark = unknown[index] if index < len(unknown) else None
            found += _changed_paths(old, new, mark, (*path, index))
        return found
    return [] if before == after else [path]


def _describe_change(change):
    """One line naming an address, its actions and the attribute paths it
    changes. Paths only: the values can be sensitive and the line is printed."""
    detail = change.get("change") or {}
    actions = "/".join(detail.get("actions") or ["?"])
    line = f"{change.get('address', '?')} ({actions})"
    if detail.get("actions") == ["update"]:
        paths = [
            ".".join(str(part) for part in path)
            for path in _changed_paths(
                detail.get("before"), detail.get("after"), detail.get("after_unknown")
            )
        ]
        if paths:
            shown = ", ".join(paths[:8])
            more = f" and {len(paths) - 8} more" if len(paths) > 8 else ""
            line += f": {shown}{more}"
    return line


def judge_terraform_replan(returncode, plan_json, log_tail=""):
    """The verdict on the re-plan after apply, from `plan -detailed-exitcode`'s
    exit status and the saved plan's `show -json` text.

    Returns ``{"status", "detail", "changes"}``. ``status`` is ``converged``
    (exit 0), ``drift`` (exit 2, whatever the changes are), or ``error`` (exit 1, a timeout, or a plan that could not be read):
    the re-plan did not answer, so whether the module converges is unknown.
    ``changes`` holds the description lines of the changes. Only ``converged``
    passes.
    """
    verdict = {"status": "error", "detail": "", "changes": []}
    if returncode == 0:
        verdict.update(status="converged", detail="the re-plan after apply is empty")
        return verdict
    if returncode != 2:
        tail = (log_tail or "").strip()[-600:]
        verdict["detail"] = (
            f"`terraform plan -detailed-exitcode` exited {returncode}, so whether "
            "the module converges is unknown"
            + (f"; plan output ends: {tail}" if tail else "")
        )
        return verdict
    try:
        plan = json.loads(plan_json or "")
    except ValueError:
        verdict["detail"] = (
            "the re-plan after apply is not empty (exit 2), and its saved plan "
            "could not be read to name the changes"
        )
        return verdict
    for change in plan.get("resource_changes") or []:
        if (change.get("change") or {}).get("actions") == ["no-op"]:
            continue
        verdict["changes"].append(_describe_change(change))
    for name, output in sorted((plan.get("output_changes") or {}).items()):
        actions = (output or {}).get("actions") or ["?"]
        if actions != ["no-op"]:
            verdict["changes"].append(f"output.{name} ({'/'.join(actions)})")
    if not verdict["changes"]:
        verdict["changes"].append(
            "exit 2 with no resource or output change in the saved plan"
        )
    listed = verdict["changes"][:TERRAFORM_REPLAN_LISTED_CHANGES]
    rest = len(verdict["changes"]) - len(listed)
    verdict.update(
        status="drift",
        detail=(
            f"the re-plan after apply is not empty: {len(verdict['changes'])} "
            "change(s), so the module does not converge: "
            + "; ".join(listed)
            + (f"; and {rest} more" if rest > 0 else "")
        ),
    )
    return verdict


def check_terraform_convergence(terraform):
    """Re-plan the deployment straight after its apply; the plan must be empty.

    `plan -detailed-exitcode` exits 0 for an empty plan, 2 for a non-empty one
    and 1 on error. `-lock=false` because the plan writes no state and its saved
    plan is never applied, while a plan killed by the timeout would leave the S3
    lock file behind and block the run's own destroy. The plan's text goes to TERRAFORM_REPLAN_LOG rather than the
    build log, which gets the bounded list judge_terraform_replan makes from the
    saved plan's JSON. That JSON carries sensitive values in clear, so it is read
    here without being echoed, and the saved plan is deleted afterwards.
    """
    binary = shlex.quote(terraform.binary)
    directory = shlex.quote(terraform.directory)
    log_path = os.path.join(terraform.directory, TERRAFORM_REPLAN_LOG)
    plan_path = os.path.join(terraform.directory, TERRAFORM_REPLAN_PLAN_FILE)
    replan = run_command(
        f"TF_IN_AUTOMATION=1 {binary} -chdir={directory} plan -input=false "
        "-lock=false -no-color -detailed-exitcode "
        f"-out={TERRAFORM_REPLAN_PLAN_FILE} "
        f"> {shlex.quote(log_path)} 2>&1",
        check=False,
        timeout=TERRAFORM_REPLAN_TIMEOUT_SECONDS,
    )
    log_tail = ""
    try:
        with open(log_path, encoding="utf-8", errors="replace") as handle:
            log_tail = handle.read()[-2000:]
    except OSError:
        pass
    plan_json = None
    if replan.returncode == 2:
        try:
            shown = subprocess.run(  # nosec B603 - fixed argv, no shell
                [
                    terraform.binary,
                    f"-chdir={terraform.directory}",
                    "show",
                    "-json",
                    TERRAFORM_REPLAN_PLAN_FILE,
                ],
                capture_output=True,
                text=True,
                check=False,
                timeout=600,
                env={**os.environ, "TF_IN_AUTOMATION": "1"},
            )
            plan_json = shown.stdout if shown.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired) as e:
            print(f"⚠️ Could not read the re-plan's saved plan: {e}")
    try:
        os.remove(plan_path)
    except OSError:
        pass
    verdict = judge_terraform_replan(replan.returncode, plan_json, log_tail)
    icon = "✅" if verdict["status"] == "converged" else "❌"
    print(f"{icon} Terraform re-plan after apply: {verdict['detail']}")
    return verdict


def terraform_convergence_rows(convergence):
    """The step_results row for a re-plan verdict: ``{}`` for a run that made
    none (CloudFormation), otherwise one row, failed on drift or error and
    passed otherwise."""
    if not convergence:
        return {}
    if convergence["status"] != "converged":
        return {
            TERRAFORM_CONVERGENCE_STEP: {
                "status": "failed",
                "error": convergence["detail"],
            }
        }
    return {TERRAFORM_CONVERGENCE_STEP: {"status": "passed", "error": ""}}


# ---------------------------------------------------------------------------
# Resource parity: the Terraform deployment against a CloudFormation twin
#
# A Terraform run whose schedule also carries IDP_TERRAFORM_PARITY=true deploys
# the same commit's template with CloudFormation as a second stack (the twin),
# with the parameters the Terraform deploy passes, at the same time as the
# Terraform deploy. Once both are up and the re-plan has run, terraform/tools/
# parity.py (`make terraform-parity`) compares them resource by resource against
# its baseline, and the verdict is a row of the step table. The twin is then torn
# down while the suite runs against the Terraform deployment, on its own thread,
# in a `finally`, so every exit of the run reaches it, and main() joins that
# teardown before the run's verdict is written.
#
# What fails the run is the tool's own judgement (Report.ok): an unexplained
# difference, a resource on one side only, a resource whose Cloud Control
# identifier was refused, or a stale baseline entry. A type Cloud Control cannot
# read is listed and does not fail it. A twin that did not
# deploy, or a comparison that could not run, fails the row as an error, which
# the row's wording keeps apart from a difference.
# ---------------------------------------------------------------------------


def terraform_parity_mode(
    environ: dict | None = None, options: dict | None = None
) -> bool:
    """Whether this build runs the parity check: IDP_TERRAFORM_PARITY in the
    environment (a run started by hand), else the schedule's choice in
    ci_run_options.json. main() writes the answer back to the environment."""
    env = os.environ if environ is None else environ
    value = str(env.get(TERRAFORM_PARITY_VARIABLE, "")).strip().lower()
    if not value and isinstance(options, dict):
        value = "true" if options.get(TERRAFORM_PARITY_OPTION) is True else ""
    return value == "true"


def terraform_parity_unsupported_reason(environ: dict | None = None) -> str | None:
    """Why this build cannot run the parity check, or None. It compares a
    Terraform deployment with its twin, so it needs a Terraform run."""
    if not terraform_run(environ):
        return (
            f"{TERRAFORM_PARITY_VARIABLE}=true needs {IAC_VARIABLE}=terraform: the "
            "parity check compares the Terraform deployment with a CloudFormation "
            "twin, and a CloudFormation run has no Terraform deployment"
        )
    return None


def terraform_parity_twin_name(stack_name: str) -> str:
    """The twin's stack name: the run's own name plus a suffix, so the startup
    sweeps treat it as one of this run's stacks."""
    return f"{stack_name}-{TERRAFORM_PARITY_TWIN_SUFFIX}"


def _terraform_parity_tool():
    """terraform/tools/parity.py, loaded by path: it is a script, not a package."""
    import importlib.util

    repo_root = os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    path = os.path.join(repo_root, "terraform", "tools", "parity.py")
    spec = importlib.util.spec_from_file_location("idp_terraform_parity", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    # Registered before it runs: its dataclasses resolve their module through
    # sys.modules, and fail to define without it.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _role_session(role_arn):
    """A boto3 session as ``role_arn``, built without touching the default
    session, which other threads of this build are using."""
    creds = boto3.client("sts").assume_role(
        RoleArn=role_arn, RoleSessionName="idp-tf-parity", DurationSeconds=3600
    )["Credentials"]
    return boto3.Session(
        aws_access_key_id=creds["AccessKeyId"],
        aws_secret_access_key=creds["SecretAccessKey"],
        aws_session_token=creds["SessionToken"],
        region_name=ci_region(),
    )


def judge_terraform_parity(report):
    """{"status", "detail"} from a parity.Report: ``same`` when the tool's own
    verdict (Report.ok) passes, ``differs`` otherwise.

    The detail names each finding by resource and property path only. The
    tool's per-property text carries both sides' values, and some resources Cloud
    Control reads return a secret among their properties (a Cognito app client's
    secret is one), so values stay out of the build log, the way the re-plan's
    planned values do.
    """
    # Refusals first: one is a defect in the tool, and the list is truncated.
    findings = [f"{who} (identifier refused)" for who in report.refused]
    findings += [f"{who} {prop}" for who, prop, _ in report.differences]
    findings += [f"{who} (only in CloudFormation)" for who in report.only_cfn]
    findings += [f"{who} (only in Terraform)" for who in report.only_tf]
    findings += [f"stale baseline entry {kind} {path}" for kind, path in report.stale]
    tally = (
        f"{len(report.differences)} unexplained difference(s), "
        f"{len(report.only_cfn)} resource(s) only in CloudFormation, "
        f"{len(report.only_tf)} only in Terraform, "
        f"{len(report.refused)} whose Cloud Control identifier was refused, "
        f"{len(report.stale)} stale baseline entr(y/ies)"
    )
    context = (
        f"{report.compared} resources compared, "
        f"{len(report.explained)} difference(s) explained by "
        "terraform/tools/parity_baseline.json, "
        f"{len(report.unreadable)} resource(s) Cloud Control cannot read, "
        f"{len(report.policy_unread)} queue(s) compared without their policy, "
        f"{len(report.through_target)} per-target polic(y/ies) compared through "
        "their targets, "
        f"{len(getattr(report, 'by_translation', []))} resource(s) on one side "
        "because the translation drops or adds them"
    )
    if report.ok:
        return {"status": "same", "detail": f"{tally}; {context}", "findings": []}
    listed = findings[:TERRAFORM_PARITY_LISTED_DIFFERENCES]
    more = len(findings) - len(listed)
    # Led by the tally, because the summary table shows a row's first 120
    # characters; "differs:" keeps a finding apart from "not compared:".
    detail = (
        f"differs: {tally} ({context}): "
        + "; ".join(listed)
        + (f"; and {more} more" if more else "")
    )
    return {"status": "differs", "detail": detail, "findings": findings}


def check_terraform_parity(twin_name, stack_name, role_arn, *, session=None, tool=None):
    """Compare the Terraform deployment ``stack_name`` with its CloudFormation
    twin ``twin_name`` through terraform/tools/parity.py, as ``role_arn``.

    As the Terraform deploy role because the build role holds no Cloud Control
    grant (see terraform_deploy_role_template), and that role reads every
    resource either deployment has, both being named under the run's prefix.
    Returns judge_terraform_parity's verdict, or ``{"status": "error"}`` when the
    comparison could not run at all, which is not a parity finding.
    """
    try:
        tool = tool or _terraform_parity_tool()
        session = session or _role_session(role_arn)
        cfn = session.client("cloudformation", config=_THROTTLE_RETRY_CONFIG)
        baseline = json.loads(tool.BASELINE.read_text(encoding="utf-8"))["entries"]
        report = tool.compare(
            tool.cfn_tree(cfn, twin_name),
            tool.tf_tree(cfn, session.client("s3"), stack_name),
            # One read per paired resource on each side: ride out throttling
            # rather than lose the whole comparison to one ThrottlingException.
            session.client("cloudcontrol", config=_THROTTLE_RETRY_CONFIG),
            session.client("lambda", config=_THROTTLE_RETRY_CONFIG),
            baseline,
            # The tool's per-resource lines carry property values; see
            # judge_terraform_parity for why those are not printed.
            log=lambda _line: None,
            # Builds compound Cloud Control identifiers, and reads each queue's
            # policy, which is how a queue policy is compared.
            cfn=cfn,
            sqs=session.client("sqs", config=_THROTTLE_RETRY_CONFIG),
        )
    except (Exception, SystemExit) as e:  # noqa: BLE001 - reported as the row
        verdict = {
            "status": "error",
            "detail": f"not compared: the parity check could not run: {type(e).__name__}: {e}",
            "findings": [],
        }
        print(f"❌ Terraform/CloudFormation parity: {verdict['detail']}")
        return verdict
    verdict = judge_terraform_parity(report)
    icon = "✅" if verdict["status"] == "same" else "❌"
    print(f"{icon} Terraform/CloudFormation parity: {verdict['detail']}")
    for finding in verdict["findings"]:
        print(f"    {finding}")
    return verdict


def terraform_parity_rows(parity):
    """The step_results row for a parity verdict: ``{}`` when none was made,
    otherwise one row, passed only when the tool found the two the same."""
    if not parity:
        return {}
    if parity["status"] != "same":
        return {TERRAFORM_PARITY_STEP: {"status": "failed", "error": parity["detail"]}}
    return {TERRAFORM_PARITY_STEP: {"status": "passed", "error": ""}}


class TerraformParityTwin:
    """The CloudFormation twin's lifetime, on a thread of its own.

    start() deploys the twin through the primary CloudFormation deploy attempt
    (the same `-iam` pre-stack, boundary and `--parameters` pairs the Terraform
    deploy uses); compare() waits for that deploy and runs the parity check;
    release() lets the thread tear the twin down; join() waits for the teardown
    and returns its findings. The teardown sits in the thread's `finally`, so a
    failed deploy, a failed comparison and a run that never calls compare() all
    reach it, and main() calls release() and join() on every path out of the
    primary suite. The thread opts out of the suite's deadline abort, as a
    probe's does: the twin is an independent stack.
    """

    def __init__(
        self, stack_name, admin_email, template_url, *, deploy=None, teardown=None
    ):
        self.stack_name = stack_name
        self.twin_name = terraform_parity_twin_name(stack_name)
        self.admin_email = admin_email
        self.template_url = template_url
        self._deploy = deploy or _deploy_primary_stack_attempt
        self._teardown = teardown or (lambda name: cleanup_stack({"stack_name": name}))
        self._deployed = threading.Event()
        self._released = threading.Event()
        self.deploy_result: dict | None = None
        self._executor = None
        self._future = None

    def _run(self):
        _thread_local.never_abort = True
        try:
            print(
                f"🪞 Deploying the CloudFormation twin {self.twin_name} for parity..."
            )
            try:
                self.deploy_result = self._deploy(
                    self.twin_name, self.admin_email, self.template_url
                )
            except Exception as e:  # noqa: BLE001
                self.deploy_result = {"success": False, "error": str(e)}
            self._deployed.set()
            if self.deploy_result.get("success"):
                self._released.wait()
        finally:
            self._deployed.set()
            print(f"🧹 Tearing down the CloudFormation twin {self.twin_name}...")
            findings = self._teardown(self.twin_name)
        return findings

    def start(self):
        self._executor = ThreadPoolExecutor(max_workers=1)
        self._future = self._executor.submit(self._run)
        return self

    def compare(self, role_arn, *, wait_seconds=None, check=None):
        """The parity verdict: an error when the twin did not deploy in time or
        failed to deploy, else check_terraform_parity's."""
        wait = (
            TERRAFORM_PARITY_TWIN_WAIT_SECONDS if wait_seconds is None else wait_seconds
        )
        if not self._deployed.wait(wait):
            return {
                "status": "error",
                "detail": (
                    f"not compared: the CloudFormation twin {self.twin_name} had "
                    f"not finished deploying {wait // 60} minutes after the "
                    "Terraform deployment"
                ),
                "findings": [],
            }
        result = self.deploy_result or {}
        if not result.get("success"):
            cause = _twin_root_cause(result.get("cf_events"))
            return {
                "status": "error",
                "detail": (
                    f"not compared: the CloudFormation twin {self.twin_name} did "
                    f"not deploy: {result.get('error', 'reason not recorded')}"
                    + (f"; first failure: {cause}" if cause else "")
                ),
                "findings": [],
            }
        return (check or check_terraform_parity)(
            self.twin_name, self.stack_name, role_arn
        )

    def release(self):
        self._released.set()

    def join(self, timeout=None):
        """Release the twin and wait for its teardown, for at most ``timeout``
        seconds (None waits for it); its findings, or one naming the twin when
        the teardown raised or had not finished in time.

        On a timeout the twin's thread is left running and the run goes on to
        the Terraform teardown, so that teardown keeps its time reserve; a twin
        that outlives the build is the startup stack sweep's, by its run prefix.
        """
        self.release()
        if self._future is None:
            return []
        try:
            findings = list(self._future.result(timeout=timeout) or [])
        except FuturesTimeoutError:
            findings = [
                f"{self.twin_name}: its teardown had not finished when the "
                "Terraform destroy's time reserve was reached; it is left running, "
                "and to cleanup_stale_idp_stacks if the build ends first"
            ]
        except Exception as e:  # noqa: BLE001
            findings = [f"{self.twin_name}: the twin's teardown raised {e}"]
        finally:
            self._executor.shutdown(wait=False)
        return [f"parity twin: {f}" for f in findings]


def _twin_root_cause(events):
    """``<logical id> (<type>) <status>: <reason>`` for the first concrete
    failure among a twin's captured CloudFormation events, or ""."""
    real = [e for e in (events or []) if isinstance(e, dict) and "status" in e]
    if not real:
        return ""
    first = _filter_root_cause_events(real)[0]
    return (
        f"{first.get('logical_id', '?')} ({first.get('resource_type', '?')}) "
        f"{first.get('status', '')}: {first.get('reason', '')}"
    )[:300]


def terraform_parity_join_seconds(started, codebuild=None, now=None):
    """How long main() may wait for the twin's teardown: what is left of this
    build's timeout less the Terraform destroy's reserve, never negative. None
    when the timeout cannot be read, which waits, as an unknown shortfall is
    not refused elsewhere either."""
    minutes = build_timeout_minutes(codebuild)
    if minutes is None:
        return None
    elapsed = (time.monotonic() if now is None else now) - started
    return max(0.0, minutes * 60 - elapsed - terraform_teardown_reserve_seconds())


def suite_pool_deadline_seconds(terraform, started, codebuild=None, now=None):
    """The parallel pool's deadline for this run.

    SUITE_POOL_DEADLINE_SECONDS, except on a Terraform run, where it is also cut
    to what the build has left once the destroy's reserve and the sequential
    steps' allowance are kept back. Without that cut a pool running to its full
    deadline would spend the reserve, and a Terraform deployment killed
    mid-destroy by the project timeout leaves its resources standing.
    terraform_suite_time_shortfall refuses a run with less than the suite
    allowance left, and that allowance is the floor plus the sequential steps',
    so an admitted run's cut pool never drops below
    TERRAFORM_POOL_DEADLINE_FLOOR_SECONDS. An unreadable build timeout keeps the
    full deadline.
    """
    if terraform is None:
        return SUITE_POOL_DEADLINE_SECONDS
    left = terraform_parity_join_seconds(started, codebuild=codebuild, now=now)
    if left is None:
        return SUITE_POOL_DEADLINE_SECONDS
    return max(
        TERRAFORM_POOL_DEADLINE_FLOOR_SECONDS,
        min(SUITE_POOL_DEADLINE_SECONDS, left - SEQUENTIAL_STEPS_ALLOWANCE_SECONDS),
    )


def start_terraform_parity_twin(parity, terraform, stack_name, admin_email, url):
    """The started twin of a parity run, or None on any other run."""
    if not parity or terraform is None:
        return None
    # Started with the Terraform deploy, so the two deploys overlap.
    return TerraformParityTwin(stack_name, admin_email, url).start()


def join_terraform_parity_twin(twin, started):
    """The twin's teardown findings for the run's teardown verdict, ``[]`` when
    the run has no twin. Bounded by terraform_parity_join_seconds."""
    if twin is None:
        return []
    return twin.join(timeout=terraform_parity_join_seconds(started))


def resolve_terraform_parity(options, stack_name, environ=None):
    """Whether this build runs the parity check; written back to the
    environment. Raises ValueError when it cannot (see
    terraform_parity_unsupported_reason)."""
    env = os.environ if environ is None else environ
    parity = terraform_parity_mode(env, options)
    env[TERRAFORM_PARITY_VARIABLE] = "true" if parity else ""
    if parity:
        refusal = terraform_parity_unsupported_reason(env)
        if refusal:
            raise ValueError(refusal)
        print(
            "🪞 Parity: a CloudFormation twin "
            f"({terraform_parity_twin_name(stack_name)}) is deployed beside the "
            "Terraform deployment and compared with it"
        )
    return parity


def _deploy_primary_terraform_attempt(stack_name, admin_email, terraform):
    """One Terraform deploy + health check of the primary stack.

    The same boundary as the CloudFormation attempt and the same parameters. The
    `-iam` pre-stack also carries the run's Terraform deploy role, which both
    providers assume; the root configuration, S3 backend and provider pins are
    written and copied beside the state before `idp-cli deploy --terraform` runs
    `init`. On failure the result carries the Terraform log tail where the
    CloudFormation attempt carries `cf_events`.
    """
    result = {
        "stack_name": stack_name,
        "success": False,
        "failure_type": "deploy",
        "iac": IAC_TERRAFORM,
    }
    print("Step 0: Creating IAM resources...")
    role_arn, permissions_boundary_arn = create_iam_resources(
        stack_name, terraform_deployer_arn=_caller_principal_arn()
    )
    if not role_arn or not permissions_boundary_arn:
        result["error"] = "Failed to create required IAM resources"
        return result
    terraform.role_arn = role_arn
    if not _wait_until_assumable(role_arn):
        result["error"] = f"the Terraform deploy role {role_arn} never became assumable"
        return result

    print("Step 1: Deploying with Terraform...")
    param_pairs = (
        _primary_param_pairs(permissions_boundary_arn, _integration_malware_mode())
        + terraform_vpc_param_pairs()
    )
    try:
        stage_terraform_root(stack_name, admin_email, terraform, param_pairs)
    except Exception as e:  # noqa: BLE001
        result["error"] = f"could not stage the Terraform root configuration: {e}"
        return result
    cmd = build_terraform_deploy_command(
        stack_name, admin_email, terraform, param_pairs
    )
    deploy = run_command(cmd, check=False, timeout=3 * 3600)
    _write_terraform_log(terraform.directory, TERRAFORM_DEPLOY_LOG, deploy)

    print("Step 2: Verifying the Terraform deployment...")
    label = run_command(
        f"aws cloudformation describe-stacks --stack-name {shlex.quote(stack_name)} "
        "--query 'Stacks[0].[StackStatus,Description]' --output text",
        check=False,
    )
    output = run_command(
        f"{shlex.quote(terraform.binary)} -chdir={shlex.quote(terraform.directory)} "
        # Only the exit status is wanted. `output -json` prints sensitive outputs
        # in clear, and run_command echoes stdout into the build log.
        "output -json >/dev/null",
        check=False,
    )
    healthy, detail = judge_terraform_health(
        label.stdout if label.returncode == 0 else label.stderr, output.returncode
    )
    if deploy.returncode == 0 and healthy:
        print(f"✅ Terraform deployment completed ({detail})")
        print("Step 2b: Re-planning the Terraform deployment...")
        return {
            "stack_name": stack_name,
            "success": True,
            "iac": IAC_TERRAFORM,
            # Reported as a step by deploy_and_test_stack, which still runs the
            # suite: a module that does not converge is a defect of its own, and
            # the suite's result is worth having beside it.
            "convergence": check_terraform_convergence(terraform),
        }

    detail = (
        f"idp-cli deploy --terraform exit {deploy.returncode}; {detail}"
        if deploy.returncode != 0
        else detail
    )
    print(f"❌ Terraform deployment unhealthy: {detail}")
    result["error"] = f"Terraform deployment failed: {detail}"
    result["terraform_log_tail"] = terraform_log_tail(terraform.directory)
    return result


def _terraform_retained_resources(terraform):
    """What `idp-cli delete --terraform` will leave standing, read BEFORE it runs.

    The delete removes the retained resources from the state and then destroys
    the rest, so afterwards the state no longer names them. The same SDK helpers
    the delete uses compute the list here, from the state and the module's
    manifest. Returns None when it cannot be read, which the caller reports.
    """
    # Private SDK module on purpose: these are the helpers `delete --terraform`
    # itself uses, and no public API returns the retained list before the delete.
    from idp_sdk._core import terraform_deploy as tf  # noqa: TID251

    runner = tf.TerraformRunner(terraform.binary, Path(terraform.directory))
    manifest = tf.read_manifest_from_dir(Path(terraform.directory))
    state = runner.show_state()
    remove, _absent = tf.retained_state_addresses(
        tf.retained_with_adopted_sources(
            manifest.get("retainedAddresses") or [], manifest
        ),
        runner.state_list(),
    )
    return tf.retained_report(state, remove)


def _terraform_lambda_functions(terraform):
    """The names of the Lambda functions in this deployment's Terraform state."""
    from idp_sdk._core import terraform_deploy as tf  # noqa: TID251

    runner = tf.TerraformRunner(terraform.binary, Path(terraform.directory))
    return sorted(
        str((res.get("values") or {}).get("function_name"))
        for res in tf._state_resources(runner.show_state())
        if res.get("type") in TERRAFORM_LAMBDA_FUNCTION_TYPES
        and (res.get("values") or {}).get("function_name")
    )


#: The Terraform resource types the translator emits for a Lambda function.
TERRAFORM_LAMBDA_FUNCTION_TYPES = ("aws_lambda_function", "awscc_lambda_function")

#: The Terraform resource types the translator emits for a Glue crawler.
TERRAFORM_GLUE_CRAWLER_TYPES = ("aws_glue_crawler", "awscc_glue_crawler")


def _terraform_glue_crawlers(terraform):
    """The names of the Glue crawlers in this deployment's Terraform state."""
    from idp_sdk._core import terraform_deploy as tf  # noqa: TID251

    runner = tf.TerraformRunner(terraform.binary, Path(terraform.directory))
    return sorted(
        str((res.get("values") or {}).get("name"))
        for res in tf._state_resources(runner.show_state())
        if res.get("type") in TERRAFORM_GLUE_CRAWLER_TYPES
        and (res.get("values") or {}).get("name")
    )


def _sweep_lambda_enis_of(stack_name, functions):
    """`teardown_sweeps.sweep_lambda_enis` for named functions. Never raises."""
    if not functions:
        return []
    record = teardown_sweeps.StackRecord(
        stack_name=stack_name, functions=list(functions)
    )
    releasing = []
    try:
        findings = teardown_sweeps.sweep_lambda_enis(
            record,
            boto3.client("ec2", config=_THROTTLE_RETRY_CONFIG),
            deferred=releasing,
        )
    except Exception as e:  # noqa: BLE001
        return [f"Lambda ENI sweep of {stack_name} did not run: {e}"]
    return findings + record_lambda_enis_for_later(stack_name, releasing)


def record_lambda_enis_for_later(stack_name, enis):
    """Hand ``enis`` (teardown_sweeps.sweep_lambda_enis's ``deferred``) to a later
    run's cleanup_stale_lambda_enis. Returns findings; never raises.

    The interfaces are Lambda's own and still being released, which the Lambda
    Developer Guide bounds at twenty minutes, except that an orphaned one (its
    function's execution role gone before Lambda deleted it) is never deleted by
    Lambda at all. Either way nothing in this run can delete one while it is
    attached, and failing the run over that would report a teardown defect that
    the next run's startup sweep resolves. Recorded, they are not a finding.
    Unrecorded (no bucket, or the write failed) nothing would ever take them, so
    each is a finding, exactly as before this hand-over existed.
    """
    if not enis:
        return []
    ids = ", ".join(sorted(e["id"] for e in enis))
    bucket = _diagnostics_bucket()
    key = f"{LAMBDA_ENI_RECORD_S3_PREFIX}/{stack_name}.json"
    try:
        if not bucket:
            raise RuntimeError("SOURCE_BUCKET is unset")
        boto3.client("s3", config=_THROTTLE_RETRY_CONFIG).put_object(
            Bucket=bucket,
            Key=key,
            Body=json.dumps(
                {
                    "stack_name": stack_name,
                    "region": ci_region(),
                    "build_id": os.environ.get("CODEBUILD_BUILD_ID", ""),
                    "recorded_at": datetime.now(tz=timezone.utc).isoformat(),
                    "enis": enis,
                },
                indent=2,
            ).encode(),
            ContentType="application/json",
        )
    except Exception as e:  # noqa: BLE001
        return [
            f"Lambda ENI(s) of {stack_name} still attached and not recorded for a "
            f"later sweep ({e}): {ids}"
        ]
    print(
        f"[{stack_name}] 📝 Recorded Lambda ENI(s) still being released for the "
        f"next run's startup sweep: {ids} (s3://{bucket}/{key})"
    )
    return []


def _sweep_terraform_retained(stack_name, retained, deployer=None):
    """Delete what the Terraform delete retained, as `--force-delete-all` does for
    a CloudFormation stack: tables, then log groups (plus those Lambda created on
    its own under the stack's prefix), then buckets with the logging bucket last,
    then the KMS key that encrypted them (scheduled for deletion, the only way a
    key goes), then this run's IAM roles.

    Returns the resources that could not be deleted, as strings.
    """
    if deployer is None:
        # The deleters `--force-delete-all` uses, which no public API exposes
        # for resources that are no longer part of any stack.
        from idp_sdk._core.stack import StackDeployer  # noqa: TID251

        deployer = StackDeployer(region=ci_region())
    errors = []
    retained = retained or {}
    for table in retained.get("dynamodb_tables", []):
        try:
            deployer._delete_dynamodb_table(table["physical_id"])
        except Exception as e:  # noqa: BLE001
            errors.append(f"DynamoDB table {table['physical_id']}: {e}")
    log_groups = [lg["physical_id"] for lg in retained.get("log_groups", [])]
    try:
        log_groups += [
            name
            for name in deployer._discover_auto_created_log_groups(stack_name)
            if name not in log_groups
        ]
    except Exception as e:  # noqa: BLE001
        errors.append(f"auto-created log groups of {stack_name} not listed: {e}")
    for name in log_groups:
        try:
            deployer._delete_log_group(name)
        except Exception as e:  # noqa: BLE001
            if "ResourceNotFound" not in str(e):
                errors.append(f"log group {name}: {e}")
    buckets = sorted(
        retained.get("s3_buckets", []),
        key=lambda b: "logging" in str(b.get("logical_id", "")).lower(),
    )
    for bucket in buckets:
        try:
            deployer._empty_and_delete_bucket(bucket["physical_id"])
        except Exception as e:  # noqa: BLE001
            errors.append(f"S3 bucket {bucket['physical_id']}: {e}")
    keys = retained_kms_keys(retained)
    if keys:
        # The same handling as the migration test's sweep: the minimum pending
        # window, and a key already pending deletion counts as swept. Stdlib-only
        # module, so importing it here costs nothing.
        from terraform_migration_test import schedule_key_deletion

        kms = boto3.client("kms", config=_THROTTLE_RETRY_CONFIG)
        for key in keys:
            try:
                schedule_key_deletion(kms, key)
            except Exception as e:  # noqa: BLE001
                errors.append(f"KMS key {key}: {e}")
    for role in retained_iam_roles(stack_name, retained):
        try:
            _delete_retained_role(role)
        except Exception as e:  # noqa: BLE001
            if "NoSuchEntity" not in str(e):
                errors.append(f"IAM role {role}: {e}")
    return errors


#: Retained-resource types the sweep deletes from ``other`` (the SDK puts every
#: type it has no category for there).
RETAINED_ROLE_TYPES = ("aws_iam_role", "AWS::IAM::Role")


def retained_iam_roles(stack_name, retained):
    """Names of the IAM roles this run retained, and only this run's: a role is
    swept only when its name starts with ``<stack>-``, the prefix every role the
    module generates carries (DOCUMENTKB's knowledge-base ingestion roles are
    retained by design and were left behind)."""
    out = []
    for other in (retained or {}).get("other") or []:
        name = str(other.get("physical_id") or "")
        if other.get("type") in RETAINED_ROLE_TYPES and name.startswith(
            f"{stack_name}-"
        ):
            out.append(name)
    return out


#: Retained-resource types the sweep schedules for deletion from ``other``. The
#: translator emits ``awscc_kms_key`` for the template's CustomerManagedEncryptionKey
#: (DeletionPolicy Retain); the others are the same key under another provider.
RETAINED_KMS_KEY_TYPES = ("awscc_kms_key", "aws_kms_key", "AWS::KMS::Key")


def retained_kms_keys(retained):
    """Key ids of the KMS keys in this run's retained set. Every one is this
    run's: the set is read from this deployment's own state, and a key has no
    name to share with another run."""
    return [
        str(other["physical_id"])
        for other in (retained or {}).get("other") or []
        if other.get("type") in RETAINED_KMS_KEY_TYPES and other.get("physical_id")
    ]


def _delete_retained_role(name):
    iam = boto3.client("iam", config=_THROTTLE_RETRY_CONFIG)
    for page in iam.get_paginator("list_attached_role_policies").paginate(
        RoleName=name
    ):
        for policy in page["AttachedPolicies"]:
            iam.detach_role_policy(RoleName=name, PolicyArn=policy["PolicyArn"])
    for page in iam.get_paginator("list_role_policies").paginate(RoleName=name):
        for policy in page["PolicyNames"]:
            iam.delete_role_policy(RoleName=name, PolicyName=policy)
    for page in iam.get_paginator("list_instance_profiles_for_role").paginate(
        RoleName=name
    ):
        for profile in page["InstanceProfiles"]:
            iam.remove_role_from_instance_profile(
                InstanceProfileName=profile["InstanceProfileName"], RoleName=name
            )
    iam.delete_role(RoleName=name)


def cleanup_terraform_deployment(result, terraform, iam=True, delete_timeout=3 * 3600):
    """Destroy this run's Terraform deployment, its retained resources, then IAM.

    Returns findings in cleanup_stack's sense: empty means verified. Unlike the
    CloudFormation path, a failed destroy IS a finding: the state stays in the CI
    bucket, so cleanup_stale_terraform_deployments in a later run retries it,
    but until then every resource of the deployment is standing.

    CloudFormation-only steps are skipped with a note: there are no stack events
    to read, and no nested stacks whose status to report. ``iam=False`` is the
    startup reaper's call, which leaves the dead run's `-iam` pre-stack to the
    stack sweep.
    """
    stack_name = result.get("stack_name")
    findings = []
    print(f"🧹 Starting Terraform cleanup for deployment: {stack_name}")
    print(
        f"[{stack_name}] ℹ️  Terraform mode: the stack-status read and stack "
        "events are CloudFormation-only and not read here"
    )
    try:
        cancel_bedrock_ingestion_jobs(stack_name)
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ Ingestion-job cancel failed: {e}")

    retained = None
    try:
        retained = _terraform_retained_resources(terraform)
    except Exception as e:  # noqa: BLE001
        print(f"[{stack_name}] ⚠️ Could not read what the delete will retain: {e}")
    # The deployment's Lambda functions, read from the state before the destroy
    # empties it: Lambda names each one in the description of the VPC network
    # interfaces it made for it, which can outlive the function.
    functions = None
    try:
        functions = _terraform_lambda_functions(terraform)
    except Exception as e:  # noqa: BLE001
        findings.append(
            "the Terraform state's Lambda functions could not be read before the "
            f"delete, so their detached VPC network interfaces were not swept: {e}"
        )
    # A running Glue crawler cannot be destroyed (issue #2742): stop it first.
    # Logged, not a finding: the destroy's own result says whether it mattered.
    try:
        crawlers = _terraform_glue_crawlers(terraform)
    except Exception as e:  # noqa: BLE001
        crawlers = []
        print(
            f"[{stack_name}] ⚠️ the Terraform state's Glue crawlers could not be "
            f"read, so none was stopped before the delete: {e}"
        )
    if crawlers:
        _stop_crawlers_before_delete(stack_name, crawlers=crawlers)

    delete = run_command(
        build_terraform_delete_command(stack_name, terraform),
        check=False,
        timeout=delete_timeout,
    )
    _write_terraform_log(terraform.directory, TERRAFORM_DELETE_LOG, delete)
    # run_command reports a timeout as returncode -1; the reaper reads this.
    result["delete_returncode"] = delete.returncode
    destroyed = delete.returncode == 0
    if not destroyed:
        findings.append(
            f"idp-cli delete --terraform exited {delete.returncode}; the state "
            f"stays in s3://{terraform.state_bucket}/{terraform.state_prefix(stack_name)} "
            "for a later run's cleanup_stale_terraform_deployments, and the "
            "deployment's resources stand until then"
        )
    else:
        print(f"[{stack_name}] ✅ Terraform destroy completed")

    if retained is None:
        findings.append(
            "the Terraform state could not be read before the delete, so the "
            "resources it retains were not swept"
        )
    else:
        # The sweep deletes as the deploy role, which created them and holds the
        # grants (log groups among them) the build role does not.
        try:
            with _assumed_role_default_session(terraform.role_arn):
                errors = _sweep_terraform_retained(stack_name, retained)
        except Exception as e:  # noqa: BLE001
            errors = [f"could not assume {terraform.role_arn} for the sweep: {e}"]
        for error in errors:
            print(f"[{stack_name}] ⚠️ retained resource not deleted: {error}")
            findings.append(f"retained resource not deleted: {error}")
        swept = set(retained_iam_roles(stack_name, retained)) | set(
            retained_kms_keys(retained)
        )
        for other in retained.get("other") or []:
            # A swept resource that failed is already a finding, from `errors`.
            if str(other.get("physical_id") or "") in swept:
                continue
            # The categories the sweep cannot delete. Retained by design, but
            # this run created them and nothing else will remove them.
            findings.append(
                f"retained resource of a kind the sweep does not delete: "
                f"{other.get('type')} {other.get('physical_id') or other.get('logical_id')}"
            )

    if destroyed and functions:
        findings += _sweep_lambda_enis_of(stack_name, functions)

    state_removed = destroyed
    if destroyed and terraform.state_bucket:
        gone = remove_terraform_state(stack_name, terraform)
        if gone:
            findings.append(gone)
            state_removed = False

    if not iam:
        return findings
    if not state_removed:
        # The `-iam` pre-stack holds the deploy role and the boundary, which a
        # later reap of the state still in the CI bucket assumes. Deleting it now
        # would leave a state nothing can destroy.
        findings.append(
            f"{stack_name}-iam and its boundary were kept: the Terraform state is "
            "not confirmed empty, and a later reap of it runs as that stack's "
            "deploy role"
        )
        print(
            f"[{stack_name}] ⏸️  IAM cleanup skipped — the Terraform state is not "
            "confirmed empty, so the deploy role stays for the reaper"
        )
        return findings
    return findings + cleanup_iam_resources(stack_name)


def _deploy_role_is_gone(role_arn, iam=None):
    """True only when IAM says the role does not exist. Any other answer
    (reachable role, no permission to read it, an error) is False, so the caller
    keeps the old behaviour of assuming it."""
    if not role_arn:
        return False
    try:
        client = iam or boto3.client("iam", config=_THROTTLE_RETRY_CONFIG)
        client.get_role(RoleName=str(role_arn).rsplit("/", 1)[-1])
    except Exception as e:  # noqa: BLE001
        code = (getattr(e, "response", None) or {}).get("Error", {}).get("Code")
        return code == "NoSuchEntity"
    return False


def _terraform_state_listing(bucket, s3=None, prefix=None):
    """{stack_name: {"keys": [...], "newest": datetime | None}} under ``prefix``
    (TERRAFORM_STATE_PREFIX by default). Raises when the listing does not
    complete. A key outside the prefix is skipped rather than parsed, so the
    nightly's listing and the migration's never read each other's runs."""
    prefix = prefix or TERRAFORM_STATE_PREFIX
    client = s3 or boto3.client("s3", config=_THROTTLE_RETRY_CONFIG)
    runs = {}
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for item in page.get("Contents", []):
            if not item["Key"].startswith(prefix):
                continue
            rest = item["Key"][len(prefix) :]
            stack_name, sep, name = rest.partition("/")
            if not sep or not name:
                continue
            run = runs.setdefault(stack_name, {"keys": [], "newest": None})
            run["keys"].append(item["Key"])
            if name == TERRAFORM_REAP_ATTEMPTS_KEY:
                continue
            modified = item.get("LastModified")
            if modified and (run["newest"] is None or modified > run["newest"]):
                run["newest"] = modified
    return runs


def _reap_terraform_run(stack_name, bucket, keys, s3=None):
    """Destroy one dead run's Terraform deployment from its state prefix.

    Downloads the root configuration beside the state into a scratch directory,
    then does what this run's own teardown does: read the retained list, run
    `idp-cli delete --terraform` as the run's deploy role (bounded by
    terraform_reap_timeout), sweep what it retained, and remove the
    prefix. Returns ``{"findings": [...], "timed_out": bool}``; no findings
    means destroyed.
    """
    client = s3 or boto3.client("s3", config=_THROTTLE_RETRY_CONFIG)
    prefix = f"{TERRAFORM_STATE_PREFIX}{stack_name}/"
    with tempfile.TemporaryDirectory(prefix="idp-tf-reap-") as tmp:
        record = {}
        for key in keys:
            name = key[len(prefix) :]
            if (
                name in (TERRAFORM_STATE_KEY, TERRAFORM_REAP_ATTEMPTS_KEY)
                or "/" in name
            ):
                continue
            body = client.get_object(Bucket=bucket, Key=key)["Body"].read()
            if name == TERRAFORM_RUN_RECORD:
                record = json.loads(body)
            else:
                Path(tmp, name).write_bytes(body)
        if not Path(tmp, "main.tf").is_file():
            return {
                "findings": [
                    f"{stack_name}: state in s3://{bucket}/{prefix} has no main.tf "
                    "beside it, so it cannot be destroyed from there; destroy it "
                    "by hand"
                ],
                "timed_out": False,
            }
        role_arn = record.get("role_arn")
        if _deploy_role_is_gone(role_arn):
            # The run's `-iam` pre-stack was deleted while its state still stood;
            # assuming the role can only fail. Destroy with this build's own
            # credentials instead; a destroy they cannot do is reported as a
            # finding and counted toward abandoning the run.
            print(
                f"[{stack_name}] ⚠️ the deploy role {role_arn} no longer exists; "
                "destroying with this build's own credentials"
            )
            role_arn = None
        terraform = TerraformRun(
            module_url=record.get("module_url", ""),
            directory=tmp,
            binary=ensure_terraform_binary(),
            state_bucket=bucket,
            role_arn=role_arn,
        )
        init = run_command(
            f"{shlex.quote(terraform.binary)} -chdir={shlex.quote(tmp)} init -input=false",
            check=False,
            timeout=1800,
        )
        if init.returncode != 0:
            return {
                "findings": [
                    f"{stack_name}: terraform init from the saved state failed"
                ],
                "timed_out": init.returncode == -1,
            }
        outcome = {"stack_name": stack_name}
        tfvars = Path(tmp, "terraform.tfvars")
        findings = cleanup_terraform_deployment(
            outcome,
            terraform,
            iam=False,
            delete_timeout=terraform_reap_timeout(
                tfvars.read_text() if tfvars.is_file() else ""
            ),
        )
        return {
            "findings": [f"{stack_name}: {f}" for f in findings],
            "timed_out": outcome.get("delete_returncode") == -1,
        }


def _reap_attempts(client, bucket, prefix, keys):
    """The failed-reap count recorded beside a run's state, 0 when none."""
    key = prefix + TERRAFORM_REAP_ATTEMPTS_KEY
    if key not in keys:
        return 0
    try:
        body = client.get_object(Bucket=bucket, Key=key)["Body"].read()
        return int(json.loads(body).get("failures", 0))
    except Exception:  # noqa: BLE001
        # Unreadable counts as one: retried, and still bounded.
        return 1


def _record_reap_failure(client, bucket, prefix, failures, findings):
    try:
        client.put_object(
            Bucket=bucket,
            Key=prefix + TERRAFORM_REAP_ATTEMPTS_KEY,
            Body=json.dumps(
                {
                    "failures": failures,
                    "last_failed_at": datetime.now(tz=timezone.utc).isoformat(),
                    "last_findings": findings[:5],
                },
                indent=2,
            ).encode(),
            ServerSideEncryption="AES256",
        )
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ could not record the failed reap at s3://{bucket}/{prefix}: {e}")


def _manual_destroy_note(stack_name, bucket, failures):
    prefix = f"{TERRAFORM_STATE_PREFIX}{stack_name}/"
    return (
        f"Terraform deployment {stack_name} could not be destroyed by "
        f"{failures} reap attempt(s) and is no longer retried by builds. Its state "
        f"and configuration are in s3://{bucket}/{prefix}. To destroy it by hand: "
        f"`aws s3 cp --recursive s3://{bucket}/{prefix} <dir>` (then delete the "
        f"copied terraform.tfstate and {TERRAFORM_REAP_ATTEMPTS_KEY}, since the "
        "backend holds the state), `terraform -chdir=<dir> init`, "
        f"`idp-cli delete --terraform --stack-name {stack_name} --terraform-dir "
        f"<dir> --force`, then `aws s3 rm --recursive s3://{bucket}/{prefix}`."
    )


def cleanup_stale_terraform_deployments(
    pending: set | None = None, abandoned: list | None = None
):
    """Destroy Terraform deployments a dead build left behind (Step 0 sweep).

    A Terraform run keeps its state, and the configuration that state belongs
    to, under TERRAFORM_STATE_PREFIX in the CI bucket, and removes the prefix
    once its own teardown has destroyed the deployment. A prefix still there
    later is a run whose build died first. Stale by the stack reaper's rule
    (IDP_STACK_STALE_AGE_SECONDS since the prefix was last written; a run still
    in flight writes its state within that), it is destroyed here as its own
    teardown would have done it.

    ``pending`` receives every run with a state prefix still standing after this
    sweep, young or not; cleanup_stale_idp_stacks keeps those runs' stacks, so
    the `-iam` pre-stack holding the deploy role, and the label, outlive the
    attempt and a later run can try again.

    Runs before the stack sweep, because the label stack and the deploy role are
    what this needs. Returns findings in the Step 0 contract.

    A failed reap is fatal only while it is still worth retrying: each failure is
    counted beside the state (TERRAFORM_REAP_ATTEMPTS_KEY), and from the
    TERRAFORM_REAP_MAX_ATTEMPTS-th on, or on a destroy that times out again after
    a first attempt, the run goes to ``abandoned`` instead: a note naming the
    prefix and the commands to run by hand, which main() prints and puts in the
    summary without failing the build. The run's stacks stay kept, so a person
    still has what the destroy needs.
    """
    print("🧹 Destroying Terraform deployments left by dead builds...")
    try:
        bucket = _terraform_state_bucket()
        runs = _terraform_state_listing(bucket)
    except Exception as e:  # noqa: BLE001
        return _sweep_finding(
            "could not list the Terraform state prefixes, so no dead run's "
            f"deployment was considered: {e}"
        )
    now = datetime.now(tz=timezone.utc)
    findings = []
    age_unestablishable = []
    for stack_name, run in sorted(runs.items()):
        if pending is not None:
            pending.add(stack_name)
        age = _listing_age_seconds(run["newest"], now)
        if age is None:
            age_unestablishable.append(stack_name)
            continue
        if age < IDP_STACK_STALE_AGE_SECONDS:
            print(
                f"  [{stack_name}] state younger than the age gate — may be in flight"
            )
            continue
        client = boto3.client("s3", config=_THROTTLE_RETRY_CONFIG)
        prefix = f"{TERRAFORM_STATE_PREFIX}{stack_name}/"
        prior = _reap_attempts(client, bucket, prefix, run["keys"])
        if prior >= TERRAFORM_REAP_MAX_ATTEMPTS:
            note = _manual_destroy_note(stack_name, bucket, prior)
            print(f"⚠️ {note}")
            if abandoned is not None:
                abandoned.append(note)
            continue
        print(f"[{stack_name}] destroying a dead run's Terraform deployment...")
        try:
            outcome = _reap_terraform_run(stack_name, bucket, run["keys"])
        except Exception as e:  # noqa: BLE001
            outcome = {
                "findings": [f"{stack_name}: reap failed: {e}"],
                "timed_out": False,
            }
        if not outcome["findings"]:
            if pending is not None:
                pending.discard(stack_name)
            continue
        failures = prior + 1
        _record_reap_failure(client, bucket, prefix, failures, outcome["findings"])
        if failures >= TERRAFORM_REAP_MAX_ATTEMPTS or (
            outcome["timed_out"] and prior >= 1
        ):
            note = _manual_destroy_note(stack_name, bucket, failures)
            print(f"⚠️ {note}")
            if abandoned is not None:
                abandoned.append(note)
        else:
            findings.extend(outcome["findings"])
    _report_age_unestablishable(
        age_unestablishable,
        "the age gate cannot be satisfied, and this path runs terraform destroy on "
        "a deployment that may still be under test",
    )
    if not runs:
        print("✅ No Terraform state left by a dead run")
    return [_sweep_finding(f)[0] for f in findings] if findings else []


def _deploy_primary_stack_attempt(stack_name, admin_email, template_url):
    """One deploy+health-check attempt for the primary shared stack.

    Creates IAM, runs `idp-cli deploy --wait`, and verifies the stack reached a
    COMPLETE status. On failure returns a result dict with failure_type="deploy"
    and captured `cf_events` so the caller can classify it (e.g. the transient
    CloudWatch Logs race via _is_transient_logs_race) and decide whether to
    retry. Returns {"success": True} on a healthy deploy.
    """
    result = {"stack_name": stack_name, "success": False, "failure_type": "deploy"}
    # Step 0: Create IAM resources
    print("Step 0: Creating IAM resources...")
    role_arn, permissions_boundary_arn = create_iam_resources(stack_name)
    if not role_arn or not permissions_boundary_arn:
        result["error"] = "Failed to create required IAM resources"
        return result

    # Step 1: Deploy using template URL
    print("Step 1: Deploying stack...")
    cmd = f"idp-cli deploy --stack-name {stack_name} --template-url {template_url} --admin-email {admin_email} --wait"
    cmd += f" --role-arn {role_arn}"
    # MalwareScanning on the PRIMARY stack rather than as its own variant probe,
    # which is a deliberate choice about what gets tested.
    #
    # A variant probe deploys and feature-smokes; it would prove the GuardDuty
    # plan and the EventBridge rule exist. What it could not prove is the thing
    # the gate actually risks: that every document still reaches COMPLETED with
    # the gate in the path. The gate withholds the SQS message for EVERY upload,
    # so a defect in it does not degrade one feature — it stalls ingest. Putting
    # it on the primary stack means the whole functional suite, every document it
    # processes and every status it asserts, runs through the gate, and a stall
    # fails those tests rather than passing a smoke check.
    #
    # Cost of this choice, stated: every integration document now waits for a
    # real GuardDuty scan before processing, and the stack consumes one of the 25
    # protected buckets allowed per account per Region. Left fail-closed
    # (AllowUnscannableDocuments defaults false) so an unscannable sample fails
    # the suite loudly instead of being quietly admitted.
    #
    # ⚠️ **Each run consumes one of the 25 Malware Protection plans allowed per
    # account per Region.** Deletion is tied to the stack delete, so the normal
    # teardown path releases the slot — but an orphaned stack from a cancelled
    # run keeps its plan. If the quota is reached, the symptom is a deploy
    # failing with `MalwareProtectionPlanLimitExceeded` on the
    # `MalwareProtectionPlan` resource. The failed-stack reaper handles the
    # cleanup; if the quota needs an immediate workaround, deleting leftover
    # test stacks (or switching one run to `GATE_ONLY` against a plan the
    # account already has) frees a slot.
    #
    # ⚠️ **Overridable from the environment, because the two ways this fails are
    # both outside the template and both fail the WHOLE suite rather than step
    # 15.** `CREATE_PLAN` needs `guardduty:*` on the deployment role — the
    # `IDP-Cloudformation-Service-Role` change in this repository has to have
    # been applied to the CI account out of band — and it needs a free slot
    # against the 25-plan quota. Either missing gives a stack `CREATE_FAILED`
    # before any test runs, and with the mode hardcoded there is no way to get a
    # pipeline green again without a code change. `IDP_INTEGRATION_MALWARE_MODE`
    # lets an operator drop to `GATE_ONLY` or `DISABLED` for a run; the default
    # stays `CREATE_PLAN` so the gate is exercised unless somebody decides
    # otherwise.
    malware_mode = _integration_malware_mode()
    # ⚠️ `--parameters` is ONE Click option taking ONE value, so the pairs are
    # built as a list, comma-joined and shell-quoted — the same shape the other
    # two deploy call sites in this repository use, and adopted here because the
    # separator is load-bearing and an f-string concatenation hides that.
    #
    # Appending a second pair after a space made the shell hand Click only the
    # first token; the second became a positional argument, `idp-cli deploy`
    # exited 2 with "Got unexpected extra argument", and no stack was created at
    # all (issue #1371). Joining and quoting removes the whole class rather than
    # the one occurrence: a pair added to this list cannot reintroduce it.
    #
    # Note the CLI's own `parse_parameters` treats whitespace inside the value as
    # a pair boundary, so the grammar is not what rejected the broken command —
    # Click did, before the grammar was ever reached. A test that exercises only
    # the grammar passes on the broken form.
    param_pairs = _primary_param_pairs(permissions_boundary_arn, malware_mode)
    cmd += f' --parameters "{",".join(param_pairs)}"'
    # Full nested-stack creation can legitimately run long; don't let the default
    # test-command timeout kill a healthy in-progress deploy. check=False so a
    # rollback is captured (with cf_events) and classified rather than raising.
    deploy = run_command(cmd, check=False, timeout=3 * 3600)

    # Step 2: Verify stack status
    print("Step 2: Verifying stack status...")
    status = run_command(
        f"aws cloudformation describe-stacks --stack-name {stack_name} "
        "--query 'Stacks[0].StackStatus' --output text",
        check=False,
    )
    if "COMPLETE" in status.stdout and "ROLLBACK" not in status.stdout:
        print("✅ Deployment completed")
        return {"stack_name": stack_name, "success": True}

    # Failed/rolled-back — capture CF events so _is_transient_logs_race can see
    # whether this was the known LogGroup create race (and thus retryable).
    detail = status.stdout.strip() or f"idp-cli deploy exit {deploy.returncode}"
    print(f"❌ Stack status: {detail}")
    result["error"] = f"Stack deployment failed with status: {detail}"
    _capture_cf_events(result, stack_name)
    return result


def deploy_and_test_stack(
    stack_name,
    admin_email,
    template_url,
    progress_cb=None,
    terraform=None,
    run_started=None,
    parity_twin=None,
):
    """Deploy and test the unified IDP stack.

    terraform, a TerraformRun, deploys it with Terraform instead of
    CloudFormation (IDP_IAC=terraform). The steps are the same either way.

    parity_twin, a started TerraformParityTwin (Terraform runs with
    IDP_TERRAFORM_PARITY=true), is compared with the Terraform deployment after
    the re-plan and before the steps, and released for teardown straight after,
    so the twin does not stand for the length of the suite. The verdict is the
    TERRAFORM_PARITY_STEP row; like the re-plan's it fails the run without
    stopping the steps. A deployment that never became healthy makes no
    comparison and reports no row; the twin is torn down by main() either way.

    progress_cb, if given, is called with the current step_results dict after
    each parallel step's verdict, once the pool has drained, and after each
    sequential step. It lets main() publish a running summary to S3 BEFORE the
    whole primary suite finishes, so the GitLab monitor's handoff (110 min after
    the CI job starts, MONITOR_HANDOFF_SECONDS) finds a current snapshot even
    when the suite runs long. Best effort: a callback error must never fail the
    suite.
    """
    print(f"Starting deployment: {stack_name}")

    def _emit(step_results):
        if progress_cb is None:
            return
        try:
            progress_cb(step_results)
        except Exception as e:  # noqa: BLE001
            print(f"⚠️ progress_cb failed (non-fatal): {e}")

    try:
        # Steps 0-2: create IAM, deploy, verify — with a one-shot retry for the
        # known transient CloudWatch Logs create-consistency race
        # (_is_transient_logs_race). The probes already retry this
        # (_run_probe_attempt); the primary suite did NOT, so a race on the
        # shared stack failed the whole pipeline. A rolled-back stack + its IAM
        # are torn down before the retry so the redeploy is clean and reuses no
        # partially-created resources. Any OTHER deploy failure returns
        # immediately (no retry) so real regressions surface fast.
        deploy_result = None
        for attempt in range(1, PROBE_TRANSIENT_MAX_ATTEMPTS + 1):
            if terraform is not None:
                # No retry: the transient race is classified from CloudFormation
                # events, which a Terraform apply does not produce, and a failed
                # apply is not rolled back, so a second apply would resume the
                # first rather than test a clean deploy.
                deploy_result = _deploy_primary_terraform_attempt(
                    stack_name, admin_email, terraform
                )
                break
            deploy_result = _deploy_primary_stack_attempt(
                stack_name, admin_email, template_url
            )
            if deploy_result.get("success"):
                break
            if attempt < PROBE_TRANSIENT_MAX_ATTEMPTS and _is_transient_logs_race(
                deploy_result
            ):
                print(
                    f"♻️ Primary stack hit the transient CloudWatch Logs "
                    f"create-consistency race (attempt {attempt}/"
                    f"{PROBE_TRANSIENT_MAX_ATTEMPTS}); tearing down and "
                    "redeploying a fresh stack once..."
                )
                # Reclaim the rolled-back stack + IAM so the retry starts clean
                # (same stack name; cleanup is idempotent/best-effort). The
                # teardown findings are printed but deliberately not carried:
                # the next attempt recreates both resources under the same
                # names, so the verdict belongs to the teardown that follows
                # the LAST attempt, which main() reads. A stack that did not
                # delete cannot be redeployed under its name, so that ends the
                # retry and is surfaced with the deploy failure (issue #2753).
                teardown = cleanup_stack({"stack_name": stack_name})
                if not getattr(teardown, "stack_deleted", True):
                    _fold_stack_delete_failure(deploy_result, teardown)
                    return deploy_result
                deploy_result["retried_transient_logs_race"] = True
                continue
            # Not the transient race (or out of attempts) — surface it.
            return deploy_result

        if not deploy_result.get("success"):
            return deploy_result

        print("✅ Stack is healthy")

        # The re-plan's verdict leads the step table, because it describes the
        # deployment the steps then use, and it is carried on every return from
        # here on so no early exit drops it.
        convergence = deploy_result.get("convergence")
        convergence_rows = terraform_convergence_rows(convergence)
        convergence_failed = bool(convergence) and (
            convergence["status"] != "converged"
        )

        # Before the time check below, so the time the comparison takes is
        # counted against what the steps have left.
        if parity_twin is not None and terraform is not None:
            parity = parity_twin.compare(terraform.role_arn)
            parity_twin.release()
            convergence_rows.update(terraform_parity_rows(parity))
        else:
            parity = None
        parity_failed = bool(parity) and parity["status"] != "same"

        if terraform is not None:
            shortfall = terraform_suite_time_shortfall(
                time.monotonic() if run_started is None else run_started
            )
            if shortfall:
                print(f"❌ Not starting the steps: {shortfall}")
                return {
                    "stack_name": stack_name,
                    "success": False,
                    "failure_type": "deploy",
                    "iac": IAC_TERRAFORM,
                    "error": f"Terraform run refused before the steps: {shortfall}",
                    "convergence_failed": convergence_failed,
                    "parity_failed": parity_failed,
                    # The refusal is a failed row of its own: the summary reads
                    # the rows in preference to `success`, so the re-plan's row
                    # alone, when it passed, would render this run as a pass.
                    "step_results": {
                        **convergence_rows,
                        TERRAFORM_STEPS_REFUSED_ROW: {
                            "status": "failed",
                            "error": shortfall,
                        },
                    },
                }

        # The stack is new, so Review Routing is on, and a document that needs
        # review would wait for a reviewer instead of completing. No step
        # reviews one, so the steps run with it off.
        switched = switch_off_review_routing(stack_name)
        if not switched.get("success"):
            error = (
                "Could not switch Review Routing off in the default profile: "
                f"{switched.get('error')}"
            )
            print(f"❌ Not starting the steps: {error}")
            refused = {
                "stack_name": stack_name,
                "success": False,
                "failure_type": "deploy",
                "error": error,
                "convergence_failed": convergence_failed,
                "parity_failed": parity_failed,
                # A failed row of its own, as for the refusal above: the summary
                # reads the rows in preference to `success`, so a re-plan row that
                # passed would otherwise render this run as a pass.
                "step_results": {
                    **convergence_rows,
                    REVIEW_ROUTING_OFF_ROW: {"status": "failed", "error": error},
                },
            }
            if terraform is not None:
                refused["iac"] = IAC_TERRAFORM
            return refused

        # Every step runs to its own verdict, and a failure in one does not stop
        # the others. A nightly exists to report what is broken, and stopping at
        # the first failure hid every later answer: the rest of the pool was
        # SIGKILLed and reported as not run, and the sequential steps never
        # started. What makes it safe to let them finish is that every step is
        # joined before this function returns, so none is still mutating the
        # stack when the caller cleans up. The one exception is the pool's
        # deadline (suite_pool_deadline_seconds): a step still running then is
        # reported as failed and the suite aborts (ABORT_TESTS), which kills its
        # commands and refuses new ones, but a thread blocked inside an SDK call
        # is abandoned rather than joined. That is the price of a wedged step
        # costing its own verdict instead of holding the build to its timeout
        # with no summary and the stack standing.
        print(f"\n{'=' * 80}")
        print("Running the parallel steps (every step runs to its own verdict)...")
        print(f"{'=' * 80}\n")

        parallel_tests = [
            (func, f"{step}: {name}") for func, step, name, _ in PARALLEL_TEST_STEPS
        ]

        # Per-step status for the consolidated end-of-run summary table. A step
        # stays "cancelled" only if the suite never reached it.
        step_results = dict(convergence_rows)
        step_results.update(
            {
                f"{step}: {name}": {"status": "cancelled", "error": ""}
                for _, step, name, _ in ALL_TEST_STEPS
            }
        )

        # (step name, error), in the order the failures were seen.
        failures = []
        pool_deadline = suite_pool_deadline_seconds(
            terraform, time.monotonic() if run_started is None else run_started
        )

        def _record(test_name, result=None, exc=None):
            if exc is not None:
                err = str(exc)
                print(f"❌ {test_name} exception: {err}")
                step_results[test_name] = {"status": "failed", "error": err}
                failures.append((test_name, err))
                return
            row = step_result_row(result)
            step_results[test_name] = row
            if row["status"] == "passed":
                print(f"✅ {test_name} passed")
            elif row["status"] == "skipped":
                print(f"⏭️  {test_name} skipped: {row['skip_reason']}")
            elif row["status"] == "warning":
                print(f"⚠️  {test_name} passed with a warning: {row['warning']}")
            else:
                print(f"❌ {test_name} failed: {row['error']}")
                failures.append((test_name, row["error"]))

        # No `with` block: its shutdown(wait=True) would join a wedged step on
        # the deadline path below, which is the wait the deadline exists to end.
        executor = ThreadPoolExecutor(max_workers=8)
        futures = {
            executor.submit(func, stack_name): name for func, name in parallel_tests
        }
        timed_out = False
        try:
            for future in as_completed(futures, timeout=pool_deadline):
                test_name = futures[future]
                try:
                    _record(test_name, future.result())
                except Exception as e:  # noqa: BLE001 - one step's crash is its verdict
                    _record(test_name, exc=e)
                # A snapshot per verdict, not only once the pool drains: a pool
                # running toward its deadline can outlast the monitor's handoff,
                # and the summary must already hold what has finished by then.
                _emit(step_results)
        except FuturesTimeoutError:
            timed_out = True
            minutes = int(pool_deadline // 60)
            why = (
                ""
                if pool_deadline >= SUITE_POOL_DEADLINE_SECONDS
                else ", cut from "
                f"{SUITE_POOL_DEADLINE_SECONDS // 60} so the Terraform destroy keeps "
                "its reserve of the build's remaining time"
            )
            recorded = {name for name, _ in failures} | {
                name
                for name, row in step_results.items()
                if row["status"] in ("passed", "skipped", "warning")
            }
            for future, test_name in futures.items():
                if test_name in recorded:
                    continue
                if future.done():
                    # Finished in the instant the deadline expired, so
                    # as_completed never yielded it: its verdict still counts.
                    try:
                        _record(test_name, future.result())
                    except Exception as e:  # noqa: BLE001 - its crash is its verdict
                        _record(test_name, exc=e)
                    continue
                _record(
                    test_name,
                    {
                        "success": False,
                        "error": f"still running at the suite's {minutes}-minute "
                        f"deadline{why}; aborted",
                    },
                )
            # Stop the abandoned threads mutating the stack while it is cleaned
            # up: new commands refuse to start and in-flight ones are killed.
            ABORT_TESTS.set()
            _kill_running_commands()
        executor.shutdown(wait=not timed_out, cancel_futures=True)

        # And once the pool has drained, which also records the deadline's
        # verdicts. The monitor hands off 110 minutes after the CI job starts
        # (MONITOR_HANDOFF_SECONDS in integration_test_deployment.py); the
        # per-verdict snapshots above are what keep a long pool inside it.
        _emit(step_results)

        # The sequential steps run whatever the pool's verdict was. They are
        # sequential because of what they do to the stack while they run, not
        # because they depend on the pool passing. After a deadline abort they
        # do not run: the pool's abandoned threads may still be on the stack.
        sequential_steps = [] if timed_out else SEQUENTIAL_TEST_STEPS
        for func, step, name, _ in sequential_steps:
            print(f"\n{'=' * 80}")
            print(f"Running {step} ({name}) sequentially...")
            print(f"{'=' * 80}\n")

            key = f"{step}: {name}"
            try:
                _record(key, func(stack_name))
            except Exception as e:  # noqa: BLE001 - one step's crash is its verdict
                _record(key, exc=e)
            _emit(step_results)

        if timed_out and not failures:
            # The deadline fired after the last step finished but before it was
            # collected: nothing is marked failed, yet the sequential steps were
            # skipped, so this run did not pass.
            failures.append(
                ("Sequential steps", "not run: the parallel pool passed its deadline")
            )
        if failures:
            names = ", ".join(name for name, _ in failures)
            print(f"\n❌ {len(failures)} step(s) failed: {names}")
            return {
                "stack_name": stack_name,
                "success": False,
                "failure_type": "test",
                "error": "; ".join(f"{name} failed: {err}" for name, err in failures),
                "step_results": step_results,
            }

        if convergence_failed:
            # Every step passed and the run still fails: the module did not
            # converge. "drift" and "error" are told apart in the message.
            label = (
                "does not converge"
                if convergence["status"] == "drift"
                else "re-plan could not run"
            )
            print(f"❌ All steps passed, but the Terraform deployment {label}")
            return {
                "stack_name": stack_name,
                "success": False,
                "failure_type": "deploy",
                "iac": IAC_TERRAFORM,
                "error": f"{TERRAFORM_CONVERGENCE_STEP} failed: {convergence['detail']}",
                "convergence_failed": True,
                "parity_failed": parity_failed,
                "step_results": step_results,
            }

        if parity_failed:
            # Every step passed and the module converged; the deployment is not
            # the one CloudFormation makes from the same template.
            print(
                "❌ All steps passed, but the Terraform deployment does not match "
                "its CloudFormation twin"
            )
            return {
                "stack_name": stack_name,
                "success": False,
                "failure_type": "deploy",
                "iac": IAC_TERRAFORM,
                "error": f"{TERRAFORM_PARITY_STEP} failed: {parity['detail']}",
                "parity_failed": True,
                "step_results": step_results,
            }

        not_plain = [
            f"{name} ({row['status']})"
            for name, row in step_results.items()
            if row["status"] in ("skipped", "warning")
        ]
        if not_plain:
            print(f"✅ No step failed; not plain passes: {', '.join(not_plain)}")
        else:
            print("✅ All tests passed")
        return {
            "stack_name": stack_name,
            "success": True,
            "step_results": step_results,
        }

    except Exception as e:
        print(f"❌ Testing failed: {e}")
        return {
            "stack_name": stack_name,
            "success": False,
            "failure_type": "deploy",
            "error": f"Deployment/testing failed: {str(e)}",
        }


class InferenceTestOutcome:
    """Whether an inference test passed, and if not, why.

    `run_inference_test` printed its reason and returned a bare `False`, so every
    caller could say only that the step "failed" and the step result that reached
    the failure report carried a fixed string like "BDA config test failed". The
    reason was in the build log, hundreds of lines above, and the report named
    the wrong thing to go looking at: a monitor race that declared a batch failed
    before it started reads as "no output was produced", which sends a reader to
    Step Functions, where there is no failed execution to find because nothing
    ever ran.

    Falsy when the test failed, so the existing `if not run_inference_test(...)`
    call sites keep their meaning, with the reason available alongside.

    `unrun_checks` names each additional check that did not run because its
    output file was not in the downloaded results (#2775). It does not change the
    verdict; `inference_step_result` turns it into a warning row so the summary
    does not list the step as passed with a check it never made.
    """

    __slots__ = ("passed", "reason", "unrun_checks")

    def __init__(self, passed, reason="", unrun_checks=()):
        self.passed = bool(passed)
        self.reason = reason
        self.unrun_checks = list(unrun_checks)

    def __bool__(self):
        return self.passed

    def __repr__(self):
        return (
            f"InferenceTestOutcome(passed={self.passed!r}, reason={self.reason!r}, "
            f"unrun_checks={self.unrun_checks!r})"
        )


def inference_step_result(outcome) -> dict:
    """A passing inference step's result: a pass, or a warning naming what did not run.

    For the steps whose verdict `run_inference_test` decides, once it passed.
    Where one of its additional checks found no output file to read, the step ran
    and could not verify everything it checks, which is what `warned_step` is
    for, so the summary lists it as a warning rather than as passed (#2775).
    Tolerates a plain truthy stub, as `inference_failure_reason` does.
    """
    unrun = getattr(outcome, "unrun_checks", None) or []
    if unrun:
        return warned_step("; ".join(unrun))
    return {"success": True}


def inference_failure_reason(outcome, fallback="reason not recorded"):
    """The reason an inference test failed, for a step's `error` field.

    Tolerates an `outcome` that is a plain bool. Tests monkeypatch
    `run_inference_test` with stubs that return one, and so may a caller written
    before `InferenceTestOutcome` existed; a step report that loses the reason is
    worse than one that never had it, but an `AttributeError` here would replace
    the whole failure report with a traceback about the reporting code.

    Args:
        outcome: What `run_inference_test` returned.
        fallback: Used when the outcome carries no reason.

    Returns:
        The failure reason, or `fallback`.
    """
    return getattr(outcome, "reason", "") or fallback


def run_inference_test(
    stack_name,
    sample_file,
    batch_id,
    verify_string,
    result_location,
    content_path,
    config_version=None,
    sample_dir="samples",
    additional_checks=None,
    region=None,
) -> InferenceTestOutcome:
    """Run inference test and verify results

    ``region`` is forwarded to the shelled-out ``idp-cli`` calls. Without it the
    CLI resolves its region from the environment or the profile, which need not
    be the region the stack was deployed to: the stack then reads as absent, or
    as "not in a valid state for operations", while being healthy in the region
    the caller actually asked for. Optional, so existing callers -- which run
    where the environment already names the right region -- are unaffected.

    Args:
        stack_name: Name of the CloudFormation stack
        sample_file: Name of the sample file to process
        batch_id: Batch ID for this test run
        verify_string: String to verify in the main result
        result_location: Path to the main result file (relative to document directory)
        content_path: Dot-separated path to content in JSON (e.g., "pages.0.text")
        config_version: Optional config version to use
        sample_dir: Directory containing sample files
        additional_checks: Optional list of (check_name, file_path, verify_func) tuples
                          where verify_func takes JSON and returns (success: bool, message: str)

    Returns:
        An `InferenceTestOutcome`: falsy when the test failed, and carrying the
        reason so the caller's step result can say what went wrong rather than
        only that something did.

        The return type is **annotated** rather than left implicit, and that is
        the only guard on a *new* failure path. The five existing ones each have
        a test asserting their reason; a sixth added later has none by
        construction, and a bare `return False` there is falsy, so every caller
        still fails correctly and the reason silently degrades to
        "reason not recorded" with nothing red. With the annotation it is one
        `make typecheck` error, on both CIs.
    """
    try:
        # Run inference
        print(f"Running inference with batch-id: {batch_id}...")
        region_flag = f" --region {region}" if region else ""
        cmd = f"idp-cli run-inference --stack-name {stack_name} --dir {sample_dir} --file-pattern {sample_file} --batch-id {batch_id} --monitor{region_flag}"
        if config_version:
            cmd += f" --config-version {config_version}"
        run_command(cmd)
        print("✅ Inference completed")

        # Download results
        print("Downloading results...")
        result_dir = f"/tmp/result-{batch_id}"  # nosec B108 - isolated CodeBuild environment
        cmd = f"idp-cli download-results --stack-name {stack_name} --batch-id {batch_id} --output-dir {result_dir}{region_flag}"
        run_command(cmd)

        # Verify result content
        print("Verifying result content...")

        # Find result file
        cmd = f"find {result_dir} -path '*/{result_location}' | head -1"
        result = run_command(cmd, check=False)
        result_file = result.stdout.strip()

        if not result_file:
            cmd = f"find {result_dir} -name 'result.json' | head -10"
            debug_result = run_command(cmd, check=False)
            print("Found result.json files:")
            print(debug_result.stdout)
            print(f"❌ No result file found at {result_location}")
            return InferenceTestOutcome(
                False, f"no result file at {result_location} after download-results"
            )

        # Verify content
        with open(result_file, "r") as f:
            result_json = json.load(f)

        text_content = result_json
        for key in content_path.split("."):
            if key.isdigit():
                text_content = text_content[int(key)]
            else:
                text_content = text_content[key]

        if verify_string not in str(text_content):
            print(
                f"❌ Text content does not contain expected string: '{verify_string}'"
            )
            print(f"Actual text starts with: '{str(text_content)[:100]}...'")
            return InferenceTestOutcome(
                False,
                f"{result_location} at {content_path} does not contain "
                f"{verify_string!r}; starts with {str(text_content)[:100]!r}",
            )

        print(f"✅ Found expected verification string: '{verify_string}'")

        # Run additional verification checks
        unrun_checks = []
        if additional_checks:
            for check_name, check_path, verify_func in additional_checks:
                print(f"Running additional check: {check_name}...")

                # Find the check file
                cmd = f"find {result_dir} -path '*/{check_path}' | head -1"
                check_result = run_command(cmd, check=False)
                check_file = check_result.stdout.strip()

                if not check_file:
                    # Not a failure, as it never was, but no longer silent: the
                    # step's row becomes a warning naming the check (#2775).
                    unrun_checks.append(
                        f"{check_name} did not run: no {check_path} in the "
                        "downloaded results"
                    )
                    print(f"⚠️  {unrun_checks[-1]}")
                    continue

                # Load and verify
                try:
                    with open(check_file, "r") as f:
                        check_json = json.load(f)

                    success, message = verify_func(check_json)
                    if not success:
                        print(f"❌ {check_name} failed: {message}")
                        return InferenceTestOutcome(
                            False, f"{check_name} failed: {message}"
                        )

                    print(f"✅ {check_name} passed: {message}")
                except Exception as e:
                    print(f"❌ {check_name} error: {e}")
                    return InferenceTestOutcome(
                        False, f"{check_name} raised {type(e).__name__}: {e}"
                    )

        return InferenceTestOutcome(True, unrun_checks=unrun_checks)

    except Exception as e:
        print(f"❌ Inference test failed: {e}")
        # Covers the idp-cli invocations themselves: a non-zero
        # `run-inference --monitor` or `download-results` raises out of
        # `run_command`, and the exception text is the only account of it.
        return InferenceTestOutcome(
            False, f"inference test raised {type(e).__name__}: {e}"
        )


def get_codebuild_logs():
    """Get CodeBuild logs from CloudWatch"""
    try:
        # Get CodeBuild build ID from environment
        build_id = os.environ.get("CODEBUILD_BUILD_ID", "")
        if not build_id:
            return "CodeBuild logs not available (not running in CodeBuild)"

        # Wait for logs to propagate to CloudWatch
        time.sleep(10)

        # Extract log group and stream from build ID
        log_group = f"/aws/codebuild/{build_id.split(':')[0]}"
        log_stream = build_id.split(":")[-1]

        # Get the NEWEST events (startFromHead=False): a long build exceeds
        # one get_log_events page (~10K events / 1MB), and callers take the
        # tail of what we return — the first page would give them lines from
        # the start of the build instead of the failure at the end.
        logs_client = boto3.client("logs")
        response = logs_client.get_log_events(
            logGroupName=log_group, logStreamName=log_stream, startFromHead=False
        )

        # Extract log messages
        log_messages = []
        for event in response.get("events", []):
            log_messages.append(event["message"])

        return "\n".join(log_messages)

    except Exception as e:
        return f"Failed to retrieve CodeBuild logs: {str(e)}"


# A nested-stack CodeBuild custom resource (e.g. MULTIDOCDISCOVERYSTACK's
# DockerBuildRun) reports failure to CloudFormation as nothing more than a status.
# The evidence chain dead-ends at the CloudFormation boundary, so no amount of
# prompt tuning can explain WHY the image build failed — the real cause (a pip
# BrokenPipeError, a Docker layer error, an ECR auth failure) lives only in that
# build's own CloudWatch stream. These markers are what tell us to go follow that
# trail, one per handler wording, compared lowercased:
#
# * "build did not complete - status:" -- src/lambda/start_codebuild, which
#   serves both DockerBuildRun resources (#1824);
# * "codebuild failed with status" -- the feature-platform data generator's
#   handler, and the multi-doc-discovery handler of releases before #1824;
# * "did not complete within" -- the time-budget failure of those same two
#   handlers, which is the one release v0.6.14's upgrade validation hit.
_CODEBUILD_CR_FAILURE_MARKERS = (
    "build did not complete - status:",
    "codebuild failed with status",
    "did not complete within",
)

# Lines of the failing build's log to attach. The interesting part (the failing
# command + its traceback + the buildspec phase summary) is always at the tail.
_CODEBUILD_LOG_TAIL_LINES = 120

# Build statuses that represent a settled failure worth reporting on. Notably
# EXCLUDES IN_PROGRESS: a still-running build carries no failure phase, so
# treating it as "the failure" produces an empty, misleading report.
_TERMINAL_BUILD_FAILURE_STATUSES = ("FAILED", "FAULT", "TIMED_OUT", "STOPPED")


def _codebuild_projects_in_stack(cf_client, stack_name):
    """Logical-id → project name for every CodeBuild project in a stack."""
    projects = {}
    try:
        paginator = cf_client.get_paginator("describe_stack_resources")
        pages = paginator.paginate(StackName=stack_name)
    except Exception:
        # describe_stack_resources isn't paginated in all botocore versions.
        try:
            pages = [cf_client.describe_stack_resources(StackName=stack_name)]
        except Exception:
            return projects
    try:
        for page in pages:
            for res in page.get("StackResources", []):
                if res.get("ResourceType") == "AWS::CodeBuild::Project":
                    projects[res.get("LogicalResourceId", "")] = res.get(
                        "PhysicalResourceId", ""
                    )
    except Exception:
        pass
    return projects


def _codebuild_log_tail(build, tail_lines=_CODEBUILD_LOG_TAIL_LINES):
    """Tail of a build's CloudWatch log stream, plus its console URL."""
    logs_info = build.get("logs", {}) or {}
    group = logs_info.get("groupName")
    stream = logs_info.get("streamName")
    deep_link = logs_info.get("deepLink", "")
    if not group or not stream:
        return "", deep_link
    try:
        logs_client = boto3.client("logs")
        response = logs_client.get_log_events(
            logGroupName=group, logStreamName=stream, startFromHead=False
        )
        messages = [e.get("message", "") for e in response.get("events", [])]
        return "\n".join(messages[-tail_lines:]), deep_link
    except Exception as e:  # noqa: BLE001
        return f"(could not read {group}/{stream}: {e})", deep_link


def get_codebuild_failure_details(stack_name, failed_events, max_projects=3):
    """Follow a CodeBuild custom-resource failure down to the real build error.

    When a nested stack fails because its Docker-image CodeBuild run failed, the
    CloudFormation reason is only "CodeBuild failed with status: FAILED". This
    resolves the CodeBuild project from the *nested* stack that reported the
    failure (the project is a resource in that same stack), finds its most recent
    non-successful build, and returns that build's phase error + log tail so the
    summary can name the actual cause.

    Must be called BEFORE stack teardown — the nested stacks and their builds'
    log streams are needed. Returns a list of dicts; empty when nothing matched
    (so a summary prompt can simply omit the section).
    """
    triggering = [
        ev
        for ev in failed_events or []
        if isinstance(ev, dict)
        and any(
            marker in (ev.get("reason") or "").lower()
            for marker in _CODEBUILD_CR_FAILURE_MARKERS
        )
    ]
    if not triggering:
        return []

    cf_client = boto3.client("cloudformation")
    cb_client = boto3.client("codebuild")
    details = []
    seen_projects = set()

    for ev in triggering:
        # The failing custom resource lives in a nested stack; its `stack_name`
        # is what get_cloudformation_logs recorded when it walked that stack.
        owning_stack = ev.get("stack_name") or stack_name
        for logical_id, project_name in _codebuild_projects_in_stack(
            cf_client, owning_stack
        ).items():
            if not project_name or project_name in seen_projects:
                continue
            if len(seen_projects) >= max_projects:
                break
            seen_projects.add(project_name)
            try:
                ids = cb_client.list_builds_for_project(
                    projectName=project_name, sortOrder="DESCENDING"
                ).get("ids", [])
                if not ids:
                    continue
                # Inspect the few most recent builds and report the newest one
                # that reached a TERMINAL FAILURE. Matching on "not SUCCEEDED"
                # would also match IN_PROGRESS — and since an update and the
                # rollback that follows it can each start a build, the newest
                # build is often still running when we look. An in-progress build has no
                # FAILED/FAULT/TIMED_OUT phase, so it yields an empty
                # phase_error and a partial log tail, and next() would stop
                # there and never reach the build that actually failed.
                builds = cb_client.batch_get_builds(ids=ids[:5]).get("builds", [])
                failed = next(
                    (
                        b
                        for b in builds
                        if b.get("buildStatus") in _TERMINAL_BUILD_FAILURE_STATUSES
                    ),
                    None,
                )
                if not failed:
                    continue
                phase_error = next(
                    (
                        (p.get("contexts") or [{}])[0].get("message", "")
                        for p in reversed(failed.get("phases", []))
                        if p.get("phaseStatus") in ("FAILED", "FAULT", "TIMED_OUT")
                    ),
                    "",
                )
                log_tail, deep_link = _codebuild_log_tail(failed)
                details.append(
                    {
                        "stack_name": owning_stack,
                        "logical_id": logical_id,
                        "project_name": project_name,
                        "build_id": failed.get("id", ""),
                        "build_status": failed.get("buildStatus", ""),
                        "failed_phase": next(
                            (
                                p.get("phaseType", "")
                                for p in failed.get("phases", [])
                                if p.get("phaseStatus")
                                in ("FAILED", "FAULT", "TIMED_OUT")
                            ),
                            "",
                        ),
                        "phase_error": phase_error,
                        "log_url": deep_link,
                        "log_tail": log_tail,
                    }
                )
            except Exception as e:  # noqa: BLE001
                details.append(
                    {
                        "stack_name": owning_stack,
                        "project_name": project_name,
                        "error": f"Could not retrieve CodeBuild detail: {e}",
                    }
                )
    return details


def _recovery_command(stack_name):
    """The CORRECT recovery command for the stack's actual current state.

    `continue-update-rollback` is valid ONLY from UPDATE_ROLLBACK_FAILED. A
    CREATE that rolled back lands in ROLLBACK_FAILED, where the only way forward
    is delete-stack — recommending continue-update-rollback there just errors out
    (the model guessed wrong on exactly this case), so the command is decided in
    Python from the real status instead of being left to the model.
    """
    try:
        cf_client = boto3.client("cloudformation")
        status = (
            cf_client.describe_stacks(StackName=stack_name)
            .get("Stacks", [{}])[0]
            .get("StackStatus", "")
        )
    except Exception:  # noqa: BLE001
        status = ""

    if status == "UPDATE_ROLLBACK_FAILED":
        return (
            f"aws cloudformation continue-update-rollback --stack-name {stack_name}",
            status,
        )
    if status in ("ROLLBACK_FAILED", "ROLLBACK_COMPLETE", "CREATE_FAILED"):
        # A CREATE rollback cannot be continued or updated — the stack must go.
        return (
            f"aws cloudformation delete-stack --stack-name {stack_name}",
            status,
        )
    return ("", status)


def _is_deliberate_hook_fail_execution(sfn, execution_arn):
    """True if `execution_arn` is step 14's own `onError: fail` probe.

    Step 14 phase 2 (`_assert_onerror_fail_aborts`) deliberately FAILS one
    document to prove the `onError: fail` gate aborts it. That execution then
    sits in the shared test stack for the rest of the pipeline run, and
    `get_workflow_failure_details` lists FAILED executions to feed the
    Bedrock-grounded failure summary. Without this filter, a LATER and entirely
    unrelated step's failure could be summarised as caused by
    `HookFatalError: ci-hook deliberate failure at postOcr (onError:fail test)`
    — naming a deliberate success as the root cause of someone else's problem,
    in a report whose whole purpose is to avoid guessing.

    Matched on the execution INPUT's `document.config_version`, the same exact
    identifier `_find_target_execution` uses to locate the probe in the first
    place. Matching on the error name (`HookFatalError`) instead would also
    swallow a GENUINE fail-policy abort raised by a real hook, which is real
    evidence and must still be reported.
    """
    try:
        raw = sfn.describe_execution(executionArn=execution_arn).get("input") or "{}"
        doc_in = json.loads(raw).get("document") or {}
    except Exception:  # noqa: BLE001
        # Unreadable input — keep the execution. Dropping real evidence is worse
        # than the occasional misleading line.
        return False
    return doc_in.get("config_version") == _HOOK_FAIL_CONFIG_VERSION


# Extra FAILED executions to list so that excluding step 14's deliberate failure
# cannot crowd a genuine one out of the window.
_HOOK_FAIL_EVIDENCE_MARGIN = 3

# How far back from the terminal failure to read the execution history when naming the
# state that failed. The failure event itself is always on the first page; the failing
# state's StateEntered is the EARLIER of the two and routinely is not. A multi-section
# document runs to several hundred events (five to seven per task invocation, over 55
# states and three inline Maps), so a single 25-event page reached the state only on the
# smallest executions — and a window too short to hold it is why the answer has to be
# allowed to come back unknown rather than guessed at.
_FAILURE_HISTORY_PAGE_SIZE = 100
_FAILURE_HISTORY_MAX_PAGES = 5


def _fetch_failure_window(sfn, execution_arn):
    """History events around an execution's terminal failure, newest-first.

    Pages backwards from the failure rather than forwards from the start of the
    execution, and stops as soon as the window can name the failing state — checked
    after each page rather than by counting events, because how far back the state sits
    depends on the shape of the execution, not on a number. Reading the whole history
    instead would be thousands of events on a large document, almost all irrelevant,
    for every failed execution in the summary.
    """
    events = []
    next_token = None
    for _ in range(_FAILURE_HISTORY_MAX_PAGES):
        kwargs = {
            "executionArn": execution_arn,
            "reverseOrder": True,
            "maxResults": _FAILURE_HISTORY_PAGE_SIZE,
        }
        if next_token:
            kwargs["nextToken"] = next_token
        page = sfn.get_execution_history(**kwargs)
        events.extend(page.get("events", []))
        next_token = page.get("nextToken")
        if not next_token or failing_state_is_resolvable(
            events, more_pages=bool(next_token)
        ):
            break
    return events


#: How many history pages the snapshot reads of each failed child execution.
#: ``failed_child`` lists one failed child per Map Run and follows only the Map Run
#: the failure ended in. A child's history is read oldest-first, so the bound caps it
#: at 5,000 events, far above a section's; one longer would lose its terminal failure.
_FAILED_CHILD_MAX_PAGES = 5


def _failed_child_details(sfn, events):
    """The failed child execution a DISTRIBUTED Map failure is in, or ``None``.

    A DISTRIBUTED Map's iterations run as child executions, so a document whose
    section failed in one ends on ``MapRunFailed`` and a Fail state such as
    ``ProcessSectionsFailed``, and its own history holds neither the state that
    failed nor its error. Those are on the child, which
    ``idp_common.stepfunctions_history.failed_child`` finds through the Map Run,
    following a section child's own shard Map Run down to the shard that failed.
    Read only when the newest task-level failure in ``events`` is a Map Run's, so
    a Map Run that succeeded earlier in the execution is not searched.
    """
    task_failures = [
        event.get("type")
        for event in to_chronological(events)
        if event.get("type") in TASK_LEVEL_FAILURE_EVENTS
    ]
    if not task_failures or task_failures[-1] != "MapRunFailed":
        return None
    try:
        child = failed_child(sfn, events, max_pages=_FAILED_CHILD_MAX_PAGES)
    except Exception as e:  # noqa: BLE001
        return {"error": f"(could not read the Map Run's child executions: {e})"}
    if child is None:
        return {"error": "(no failed child execution found for the Map Run)"}
    failure = child.get("failure") or {}
    return {
        "execution_arn": child.get("executionArn", ""),
        "name": child.get("name", ""),
        "depth": child.get("depth"),
        "error": failure.get("error") or "(no error field)",
        "cause": (failure.get("cause") or "(no cause field)")[:2000],
        "failed_state": failure.get("state") or "(unknown state)",
    }


def get_workflow_failure_details(stack_name, max_executions=5):
    """Capture the real cause of a document processing failure before teardown.

    When a smoke test fails because a document didn't process, the tracking
    table / batch monitor only surface a generic "Unknown error" — the actual
    exception (a Lambda traceback, a Bedrock/BDA InvokeDataAutomationAsync
    error, a validation failure) lives in the Step Functions execution history
    and is destroyed when cleanup_stack deletes the stack. This snapshots the
    failed executions' error/cause so the summary can name the true root cause
    instead of echoing "Unknown error".

    Returns a list of {execution_arn, name, error, cause, failed_state} dicts
    (empty if none found or the stack has no reachable state machine). An
    execution that failed in a DISTRIBUTED Map's child execution also carries
    ``failed_child``: that child's {execution_arn, name, depth, error, cause,
    failed_state}, or {error} saying why it could not be named. The top-level
    fields stay the document execution's own, so ``failed_state`` names the Map.
    """
    try:
        cf = boto3.client("cloudformation")
        outputs = {
            o["OutputKey"]: o["OutputValue"]
            for o in cf.describe_stacks(StackName=stack_name)["Stacks"][0].get(
                "Outputs", []
            )
        }
        state_machine_arn = outputs.get("StateMachineArn", "")
        if not state_machine_arn:
            return []

        sfn = boto3.client("stepfunctions")
        failed = sfn.list_executions(
            stateMachineArn=state_machine_arn,
            statusFilter="FAILED",
            maxResults=min(max_executions + _HOOK_FAIL_EVIDENCE_MARGIN, 100),
        ).get("executions", [])

        details = []
        for execution in failed:
            if len(details) >= max_executions:
                break
            arn = execution["executionArn"]
            # Step 14's onError:fail probe FAILS on purpose; reporting it as
            # evidence would misname the root cause of a later step's failure.
            if _is_deliberate_hook_fail_execution(sfn, arn):
                continue
            # Walk the execution history for the terminal failure event, which
            # carries the concrete error + cause (Lambda stack trace, service
            # exception) that the tracking table flattens to "Unknown error".
            error = cause = failed_state = ""
            child = None
            try:
                events = _fetch_failure_window(sfn, arn)
                for event in events:
                    for key in (
                        "executionFailedEventDetails",
                        "taskFailedEventDetails",
                        "lambdaFunctionFailedEventDetails",
                    ):
                        detail = event.get(key)
                        if detail:
                            error = error or detail.get("error", "")
                            cause = cause or detail.get("cause", "")
                # Which state failed is NOT "the newest state transition in the
                # window". A Catch that routes to a Fail state enters that handler
                # before the terminal ExecutionFailed arrives, and FailStateEntered
                # matches a StateEntered suffix like any other transition — so the
                # newest one names the error handler, and sends whoever reads this
                # summary to the wrong log group (#1168). The rule is shared with the
                # error analyzer, which had the same bug (#1139): see
                # idp_common.stepfunctions_history.
                failed_state = failing_state(events) or ""
                child = _failed_child_details(sfn, events)
            except Exception as e:  # noqa: BLE001
                cause = f"(could not read execution history: {e})"

            details.append(
                {
                    "execution_arn": arn,
                    "name": execution.get("name", ""),
                    "error": error or "(no error field)",
                    # Causes can be huge (full traceback) — cap so the summary
                    # prompt stays small while keeping the actionable head.
                    "cause": (cause or "(no cause field)")[:2000],
                    "failed_state": failed_state or "(unknown state)",
                    **({"failed_child": child} if child else {}),
                }
            )
        return details

    except Exception as e:  # noqa: BLE001
        return [{"error": f"Failed to retrieve workflow failure details: {str(e)}"}]


def _stack_output(cf, stack_name, key):
    """Return one stack output value, or '' when absent."""
    try:
        for output in cf.describe_stacks(StackName=stack_name)["Stacks"][0].get(
            "Outputs", []
        ):
            if output.get("OutputKey") == key:
                return output.get("OutputValue", "")
    except Exception:  # noqa: BLE001 - diagnostics must never raise
        pass
    return ""


def snapshot_execution_inventory(stack_name, max_per_status=20):
    """List the state machine's executions in EVERY status, not just FAILED.

    `get_workflow_failure_details` answers "what crashed", by listing
    `statusFilter="FAILED"`. When nothing crashed it correctly returns an empty
    list, and an empty list cannot distinguish the two cases that matter most
    once a test has failed anyway:

      * executions ran and succeeded, so the test's own assertion is wrong, and
      * no execution exists at all, so the document never entered the pipeline.

    The second is what a monitor race looks like, and reading `[]` as "no
    product crash" -- correct -- then stopping is how a nightly failure went
    undiagnosed. Counting executions per status separates them in one call.

    Args:
        stack_name: Stack whose state machine to inventory.
        max_per_status: Cap per status, so a large batch cannot produce an
            unbounded bundle.

    Returns:
        Dict of status -> {"count", "executions": [...]}, or {"error": ...}.
    """
    try:
        cf = boto3.client("cloudformation")
        state_machine_arn = _stack_output(cf, stack_name, "StateMachineArn")
        if not state_machine_arn:
            return {"error": "stack has no StateMachineArn output"}

        sfn = boto3.client("stepfunctions", config=_THROTTLE_RETRY_CONFIG)
        inventory = {}
        for status in ("RUNNING", "SUCCEEDED", "FAILED", "TIMED_OUT", "ABORTED"):
            try:
                page = sfn.list_executions(
                    stateMachineArn=state_machine_arn,
                    statusFilter=status,
                    maxResults=max_per_status,
                )
            except Exception as e:  # noqa: BLE001
                inventory[status] = {"error": str(e)}
                continue
            executions = [
                {
                    "name": e.get("name", ""),
                    "started": str(e.get("startDate", "")),
                    "stopped": str(e.get("stopDate", "")),
                }
                for e in page.get("executions", [])
            ]
            inventory[status] = {"count": len(executions), "executions": executions}
        return inventory
    except Exception as e:  # noqa: BLE001
        return {"error": f"Failed to inventory executions: {e}"}


def snapshot_tracking_rows(stack_name, max_items=50):
    """Copy out the tracking table rows that say where each document got to.

    This is the table the batch monitor reads, and the row's absence is exactly
    what the monitor reports as a failure. Reading it at failure time therefore
    answers the question the monitor's own verdict cannot: whether the row was
    missing because the document was never ingested, or because the monitor
    looked before QueueSender wrote it and the row is there now.

    The table is destroyed with the stack, so this has to happen before
    teardown or not at all.

    Args:
        stack_name: Stack whose TrackingTable to read.
        max_items: Cap on rows copied.

    Returns:
        Dict with the table name and the rows read, or {"error": ...}.
    """
    try:
        cf = boto3.client("cloudformation")
        table_name = cf.describe_stack_resource(
            StackName=stack_name, LogicalResourceId="TrackingTable"
        )["StackResourceDetail"]["PhysicalResourceId"]

        ddb = boto3.client("dynamodb")
        scanned = ddb.scan(TableName=table_name, Limit=max_items)
        rows = []
        for item in scanned.get("Items", []):
            # Only the fields that locate a document in the pipeline; the full
            # item carries large nested processing detail.
            rows.append(
                {
                    key: list(value.values())[0]
                    for key, value in item.items()
                    if key
                    in (
                        "PK",
                        "SK",
                        "ObjectKey",
                        "ObjectStatus",
                        "QueuedTime",
                        "WorkflowStartTime",
                        "CompletionTime",
                    )
                }
            )
        return {
            "table": table_name,
            "row_count": len(rows),
            "scanned_count": scanned.get("ScannedCount", 0),
            "rows": rows,
        }
    except Exception as e:  # noqa: BLE001
        return {"error": f"Failed to read tracking table: {e}"}


def generate_publish_failure_summary(publish_error):
    """Generate summary for publish/build failures"""
    try:
        # Build errors sit at the end of the log; a bounded tail keeps the
        # prompt small instead of shipping the entire (potentially huge) log.
        log_tail = "\n".join(get_codebuild_logs().split("\n")[-400:])
        prompt = dedent(f"""
        You are a build system analyst. Analyze this publish/build failure and provide specific technical guidance.

        Publish Error: {publish_error}

        Build Logs (last 400 lines):
        {log_tail}

        ANALYZE THE LOGS FOR ALL ERROR TYPES:
        - Python linting/formatting errors (ruff check failed, code formatting check failed)
        - Python syntax errors (py_compile failures, SyntaxError, IndentationError)
        - UI build failures (npm ci errors, package-lock.json sync issues, missing @esbuild packages)
        - AWS/Infrastructure errors (S3 access denied, CloudFormation validation failed, SAM build/package failures)
        - Missing prerequisites (aws/sam not found, version requirements not met)
        - File system errors (missing files, permission denied, disk space issues)
        - Dependency issues (pip install failures, missing Python packages, Docker build errors)
        - Lambda validation failures (missing idp_common in builds, import test failures)

        Create a summary focused on BUILD/PUBLISH issues with bullet points:

        🔧 BUILD FAILURE ANALYSIS

        📋 Component Status:
        • UI Build: FAILED - npm dependency issues
        • Lambda Build: SUCCESS - All patterns built correctly
        • Template Publish: FAILED - S3 access denied

        🔍 Technical Root Cause:
        • Extract exact error messages from logs (ruff, npm, pip, aws, sam errors)
        • Identify specific missing packages, version conflicts, or permission issues
        • Focus on build-time errors, not deployment errors
        • Check AWS credentials, S3 bucket permissions, and file access issues

        💡 Fix Commands:
        • Provide specific commands based on actual error found
        • For linting: run ruff format . && ruff check --fix .
        • For npm: cd src/ui && rm package-lock.json && npm install
        • For AWS S3: aws s3 ls s3://bucket-name to test access
        • For permissions: chmod +x script.sh or check IAM policies

        Keep each bullet point under 75 characters. Use sub-bullets for details.
        
        IMPORTANT: Respond ONLY with the bullet format above. Do not include any text before or after.
        """)

        return _invoke_bedrock(prompt)

    except Exception as e:
        return f"⚠️ Failed to generate build failure summary: {e}"


def get_cloudformation_logs(stack_name):
    """Get CloudFormation stack events for error analysis"""
    try:
        cf_client = boto3.client("cloudformation")
        all_failed_events = []

        # Get events from main stack
        all_events = []
        next_token = None

        while True:
            if next_token:
                response = cf_client.describe_stack_events(
                    StackName=stack_name, NextToken=next_token
                )
            else:
                response = cf_client.describe_stack_events(StackName=stack_name)

            events = response.get("StackEvents", [])
            all_events.extend(events)

            next_token = response.get("NextToken")
            if not next_token:
                break

        # Filter for failed events and extract nested stack ARNs
        nested_stack_arns = []
        for event in all_events:
            status = event.get("ResourceStatus", "")
            if "FAILED" in status or "ROLLBACK" in status:
                all_failed_events.append(
                    {
                        "stack_name": stack_name,
                        "timestamp": event.get("Timestamp", "").isoformat()
                        if event.get("Timestamp")
                        else "",
                        "resource_type": event.get("ResourceType", ""),
                        "logical_id": event.get("LogicalResourceId", ""),
                        "status": status,
                        "reason": event.get(
                            "ResourceStatusReason", "No reason provided"
                        ),
                    }
                )

                # Extract nested stack ARN from CREATE_FAILED events
                if (
                    status == "CREATE_FAILED"
                    and event.get("ResourceType") == "AWS::CloudFormation::Stack"
                    and "Embedded stack arn:aws:cloudformation:"
                    in event.get("ResourceStatusReason", "")
                ):
                    reason = event.get("ResourceStatusReason", "")
                    start = reason.find("arn:aws:cloudformation:")
                    end = reason.find(" was not successfully created")
                    if start != -1 and end != -1:
                        nested_arn = reason[start:end]
                        nested_stack_arns.append(nested_arn)

        # Get events from nested stacks
        for nested_arn in nested_stack_arns:
            try:
                nested_events = []
                next_token = None

                while True:
                    if next_token:
                        response = cf_client.describe_stack_events(
                            StackName=nested_arn, NextToken=next_token
                        )
                    else:
                        response = cf_client.describe_stack_events(StackName=nested_arn)

                    events = response.get("StackEvents", [])
                    nested_events.extend(events)

                    next_token = response.get("NextToken")
                    if not next_token:
                        break

                # Add failed events from nested stack
                for event in nested_events:
                    status = event.get("ResourceStatus", "")
                    if "FAILED" in status or "ROLLBACK" in status:
                        all_failed_events.append(
                            {
                                "stack_name": nested_arn.split("/")[
                                    -2
                                ],  # Extract stack name from ARN
                                "timestamp": event.get("Timestamp", "").isoformat()
                                if event.get("Timestamp")
                                else "",
                                "resource_type": event.get("ResourceType", ""),
                                "logical_id": event.get("LogicalResourceId", ""),
                                "status": status,
                                "reason": event.get(
                                    "ResourceStatusReason", "No reason provided"
                                ),
                            }
                        )

            except Exception:
                # Skip nested stacks we can't access
                continue

        return _filter_root_cause_events(all_failed_events)

    except Exception as e:
        return [{"error": f"Failed to retrieve CloudFormation logs: {str(e)}"}]


def _filter_root_cause_events(failed_events):
    """Drop cancellation-cascade noise so only concrete failures reach Bedrock.

    A full rollback emits hundreds of 'Resource creation cancelled' and
    ROLLBACK_* status events downstream of a handful of real failures;
    filtering them here shrinks the summary prompt ~50x and lets the model
    focus on actual ResourceStatusReasons.
    """
    cascade_markers = (
        "Resource creation cancelled",
        "cancelled",
        "Rollback requested by user",
        "No reason provided",
    )
    root_causes = [
        e
        for e in failed_events
        if "FAILED" in e.get("status", "")
        and not any(m in e.get("reason", "") for m in cascade_markers)
    ]
    # If filtering removed everything (unexpected event shapes), fall back to
    # the raw list rather than sending the model nothing. Cap either way.
    events = root_causes or failed_events
    events.sort(key=lambda e: e.get("timestamp", ""))
    return events[:20]


def _invoke_bedrock(prompt):
    """Invoke Bedrock with a prompt and return the response text, redacted.

    Every model-written summary reaches S3, the failure email, a GitLab artifact
    and the team's chat channel, so the text goes through the same redactor as
    the failure agent's report (`failure_agent.redact_report`) before it is
    returned. That applies to every caller, the success narrative included, so
    account ids and addresses in any of them read `[account]` and `[email]`.
    """
    region = ci_region()
    bedrock = boto3.client("bedrock-runtime", region_name=region)
    # No sampling params (temperature/top_p/top_k) are sent. idp_common's
    # bedrock client strips all three for Opus 4.8 (_CLAUDE_4_7_BASE_NAMES).
    # Live rejections are recorded for other models in that set (its comments,
    # and docs/benchmarking/studies/greedy-decoding-tool-use.md), but none for
    # Opus 4.8 itself, so measure before adding any of them back.
    response = bedrock.invoke_model(
        modelId=regional_model_id("us.anthropic.claude-opus-4-8", region),
        body=json.dumps(
            {
                "anthropic_version": "bedrock-2023-05-31",
                "max_tokens": 4000,
                "messages": [{"role": "user", "content": prompt}],
            }
        ),
    )
    response_body = json.loads(response["body"].read())
    # Opus 4.8 may emit thinking blocks before the text block — take the
    # first text block rather than assuming content[0] is text.
    for block in response_body["content"]:
        if block.get("type") == "text":
            return redact_report(block["text"])
    # No text block (e.g. truncated response) — raise so callers fall back to
    # their manual summary instead of silently printing nothing.
    raise ValueError(
        f"Bedrock response contained no text block "
        f"(stop_reason={response_body.get('stop_reason')})"
    )


def terraform_failure_prompt(result, stack_name):
    """The analysis prompt for a failed Terraform deploy.

    The CloudFormation prompt's evidence (stack events, nested CodeBuild builds,
    the stack's recovery command) does not exist for a Terraform deployment, so
    this one is built from the Terraform log tail instead. `apply` prints the
    failing resource address and the provider's error, which is what the stack
    events carry for CloudFormation.
    """
    log_tail = result.get("terraform_log_tail") or "(no Terraform log captured)"
    convergence = ""
    if result.get("convergence_failed"):
        convergence = (
            "\n    The apply itself succeeded. The run failed because the re-plan "
            "straight after\n    it (`terraform plan -detailed-exitcode`, "
            f"{TERRAFORM_REPLAN_LOG} below) was not\n    empty or could not run: "
            "the deployment does not converge. The changed\n    addresses and "
            "attribute paths are in the deployment error; for drift the root\n    "
            "cause is those changes, not an `Error:` block, so name them.\n"
        )
    if result.get("parity_failed"):
        convergence += (
            "\n    The run also failed, or failed only, because the deployment does "
            "not match a\n    CloudFormation deployment of the same template "
            "(terraform/tools/parity.py):\n    the resources and property paths "
            "are in the deployment error. Name them;\n    they are not an "
            "`Error:` block in the log.\n"
        )
    return dedent(f"""
    A Terraform deployment of the IDP accelerator (`idp-cli deploy --terraform`)
    failed. Analyze the Terraform output to determine the root cause.
    {convergence}
    Deployment name: {stack_name}

    Deployment error:
    {result.get("error", "")}

    Tail of the Terraform log (init and apply output, then the re-plan's):
    {log_tail}

    GROUNDING RULES — follow strictly:
    • Base the root cause ONLY on an `Error:` block or a concrete line actually
      present above, and name the resource address it is reported against.
    • A failed apply is NOT rolled back; resources created before the error
      remain until the run's teardown destroys them. Do not describe a rollback.
    • If no error is present in the log, say the root cause was NOT captured.
      Do NOT guess at IAM/quota/API-limit causes with no evidence.

    Provide analysis in this format:

    🚀 DEPLOYMENT RESULT

    📋 Status: {stack_name} FAILED (Terraform) - [one-line root cause, or "root cause not captured"]

    🔍 Root Cause:
    • Quote the exact error and the resource address it names
    • If nothing concrete was captured, say so explicitly

    💡 Fix Guidance:
    • Only suggest fixes that follow from the evidence above

    Keep each bullet point under 75 characters.
    Respond ONLY with the format above, no other text.
    """)


def pass_summary_test_lines(step_results):
    """The per-test list of a PASS summary, and its pass/skip/warning count.

    Read from the run's step_results rows, so a step that was skipped is listed
    as skipped with its reason, and one that passed with a warning as such,
    rather than ticked: neither fails the run, and a list that ticks every step
    says each ran and verified what it checks. A step with no row (a result
    built without step_results) is listed as passed, which is all a successful
    result without rows can say. Returns ``(lines, counts)``, ``counts`` being
    e.g. ``"16 passed, 2 skipped"``.
    """
    rows = step_results or {}
    lines = []
    tally = {"passed": 0, "skipped": 0, "with a warning": 0, "other": 0}
    for i, (_, step, name, desc) in enumerate(ALL_TEST_STEPS, 1):
        row = rows.get(f"{step}: {name}")
        status = "passed" if row is None else row.get("status")
        head = f"• Test {i} ({step}): {desc}"
        # Trimmed like the consolidated table's detail: a reason can be a raw
        # SDK exception string.
        if status == "passed":
            tally["passed"] += 1
            lines.append(f"{head} ✓")
        elif status == "skipped":
            tally["skipped"] += 1
            reason = (row.get("skip_reason") or "no reason given")[:120]
            lines.append(f"{head} ⏭️ SKIPPED — {reason}")
        elif status == "warning":
            tally["with a warning"] += 1
            warning = (row.get("warning") or "no warning text given")[:120]
            lines.append(f"{head} ⚠️ WARNING — {warning}")
        else:
            # Unreachable on a successful result today; never ticked if it is.
            tally["other"] += 1
            lines.append(f"{head} ❓ {status}")
    counts = ", ".join(
        f"{n} {label}" for label, n in tally.items() if n or label == "passed"
    )
    return "\n".join(lines), counts


def generate_deployment_summary(result, stack_name, template_url):
    """Generate deployment summary using Bedrock API.

    Case routing (success / infrastructure failure / test failure) is done in
    Python from result["failure_type"] — the model is only asked to explain,
    never to decide pass/fail (earlier prompt-based routing misclassified
    failures and leaked its scratchpad into the summary).
    """
    try:
        error_text = result.get("error", "")

        # Case C: success — Bedrock writes a short PASS narrative (the user
        # asked for a Bedrock report on both pass and fail). The deterministic
        # test list is always included below the narrative, and if Bedrock is
        # unavailable the except-clause fallback still yields a usable summary.
        if result.get("success"):
            test_lines, counts = pass_summary_test_lines(result.get("step_results"))
            deterministic = dedent(f"""
            🚀 DEPLOYMENT RESULTS

            📋 Stack Status: {stack_name} deployed successfully
            📦 Template: {template_url}

            ✅ No Test Failed ({counts}):
            {{test_lines}}
            """).format(test_lines=test_lines)

            success_prompt = dedent(f"""
            An IDP CloudFormation deployment succeeded and no post-deployment
            smoke test failed. Write a brief, upbeat PASS report.

            Stack Name: {stack_name}
            Template: {template_url}
            Tests ({counts}; a line marked SKIPPED did not run, and one marked
            WARNING ran but did not verify everything it checks, for the reason
            given):
            {test_lines}

            GROUNDING RULES — follow strictly:
            • State only what the evidence supports: the deploy succeeded, the
              tests marked ✓ passed, the tests marked SKIPPED did not run, and
              the tests marked WARNING ran with the warning given. Never
              describe a skipped or warned test as a plain pass. Do NOT invent
              metrics, timings, or coverage claims not present above.
            • If any test was skipped or warned, name it and its reason in one
              bullet.
            • Remind the reader (one bullet) that these are deploy + smoke
              checks, not exhaustive functional coverage.

            Provide the report in this format:

            🚀 DEPLOYMENT RESULTS — ✅ PASS

            📋 Status: {stack_name} deployed; {counts}

            ✅ What passed:
            • One concise bullet naming the test areas covered
            • Only if a test was skipped or warned: one bullet naming it and why
            • One bullet noting these are deploy + smoke checks, not full coverage

            Keep each bullet under 75 characters.
            Respond ONLY with the format above, no other text.
            """)
            try:
                narrative = _invoke_bedrock(success_prompt)
            except Exception as e:  # noqa: BLE001
                # Bedrock down / no text block — the deterministic list alone is
                # a complete, accurate PASS summary.
                print(f"⚠️ Bedrock PASS narrative unavailable ({e}); using list only")
                return deterministic
            return f"{narrative}\n\n{deterministic}"

        # Case B: infrastructure failure — the deploy itself failed, so pull
        # CloudFormation events for root cause. failure_type is set where the
        # failure is classified in deploy_and_test_stack; "deploy" is also the
        # safe default when the field is missing (e.g. exception result dicts
        # built in main), since CF-event analysis degrades gracefully.
        if (
            result.get("failure_type", "deploy") != "test"
            and result.get("iac") == IAC_TERRAFORM
        ):
            return _invoke_bedrock(terraform_failure_prompt(result, stack_name))
        if result.get("failure_type", "deploy") != "test":
            # Use pre-captured events when the caller saved them before the
            # stack was torn down (the APIGW/VPC hosting test deletes its
            # throwaway stack in a finally block, so a post-cleanup fetch by
            # stack name would find nothing).
            logs = result.get("cf_events")
            if logs is None:
                print(f"🔍 Getting CloudFormation logs for: {stack_name}")
                try:
                    logs = get_cloudformation_logs(stack_name)
                    print(f"✅ Retrieved {len(logs)} CF events for {stack_name}")
                except Exception as e:
                    print(f"⚠️ Exception getting CF logs for {stack_name}: {e}")
                    logs = [{"error": f"Exception: {str(e)}", "stack_name": stack_name}]

            # A CodeBuild custom resource reports only "CodeBuild failed with
            # status: FAILED" to CloudFormation, so follow that trail into the
            # failing build's own log stream. Prefer pre-captured details.
            codebuild_failures = result.get("codebuild_failures")
            if codebuild_failures is None:
                try:
                    codebuild_failures = get_codebuild_failure_details(stack_name, logs)
                    if codebuild_failures:
                        print(
                            f"✅ Captured {len(codebuild_failures)} CodeBuild "
                            "failure detail(s)"
                        )
                except Exception as e:  # noqa: BLE001
                    print(f"⚠️ Could not capture CodeBuild failure detail: {e}")
                    codebuild_failures = []

            # Order events chronologically here rather than asking the model to
            # do it: the FIRST concrete failure is what caused the rollback, and
            # anything after it (notably a DELETE_FAILED mid-rollback) is a
            # SEPARATE, secondary fault that blocked the rollback. Conflating the
            # two sends readers chasing the wrong resource.
            ordered = [e for e in logs if isinstance(e, dict)]
            primary = ordered[0] if ordered else {}
            secondary = [
                e
                for e in ordered[1:]
                if e.get("status") in ("DELETE_FAILED", "UPDATE_ROLLBACK_FAILED")
                or "failed to delete" in (e.get("reason") or "").lower()
            ]
            recovery_cmd, live_status = _recovery_command(stack_name)

            cf_prompt = dedent(f"""
            An AWS CloudFormation deployment failed. Analyze the error events to
            determine the root cause.

            Stack Name: {stack_name}
            Current stack status: {live_status or "unknown (already deleted)"}

            Deployment error:
            {error_text}

            CloudFormation error events (may span multiple stacks — e.g. a
            throwaway VPC stack AND the IDP stack; the real failure can be in
            either, so read the `stack_name` field on each event):
            {json.dumps(logs, indent=2)}

            PRIMARY failure (earliest concrete event — this CAUSED the rollback):
            {json.dumps(primary, indent=2)}

            SECONDARY failures that BLOCKED the rollback (may be empty; these did
            NOT cause the deploy to fail, they only prevented clean teardown):
            {json.dumps(secondary, indent=2)}

            Failing CodeBuild build detail (AUTHORITATIVE when present: a
            CloudFormation reason of "CodeBuild failed with status: FAILED" is a
            dead end, and `phase_error` / the tail of `log_tail` below hold the
            REAL cause — e.g. a pip network error, a Docker build error, an ECR
            auth failure):
            {json.dumps(codebuild_failures, indent=2)}

            GROUNDING RULES — follow strictly:
            • Base the root cause ONLY on a concrete ResourceStatusReason or
              CodeBuild phase_error/log_tail line actually present above. Do NOT
              invent causes.
            • If CodeBuild detail IS present, the root cause is the error inside
              that build — quote the specific failing command/exception from
              phase_error or log_tail. Do NOT stop at "CodeBuild failed".
            • Report the PRIMARY failure as the root cause. If SECONDARY failures
              are present, report them separately and explicitly as having
              blocked the rollback, not as the cause of the deploy failure.
            • If the events list is empty or every entry has only an "error"
              field (retrieval failed / stack already deleted), you MUST say the
              root cause was NOT captured and recommend re-running with
              `idp-cli deploy --no-rollback` to preserve the failed resources.
              Do NOT guess at IAM/quota/API-limit causes with no evidence.
            • For the recovery command, use EXACTLY this (it was derived from the
              stack's real status; do not substitute your own):
              {recovery_cmd or "aws cloudformation describe-stacks --stack-name " + stack_name}
              Never suggest `continue-update-rollback` unless it appears above —
              it is invalid for anything other than UPDATE_ROLLBACK_FAILED.

            Provide analysis in this format:

            🚀 DEPLOYMENT RESULT

            📋 Status: {stack_name} FAILED - [one-line root cause, or "root cause not captured"]

            🔍 Root Cause (primary):
            • Quote the exact error that caused the failure (from CodeBuild
              phase_error/log_tail when present, else the ResourceStatusReason)
            • Name the stack + logical resource that failed (from the events)
            • If nothing concrete was captured, say so explicitly

            ⚠️ Also blocked rollback (omit this whole section if none):
            • Name the resource + quote its reason, and state it is secondary

            💡 Fix Commands:
            • The recovery command given above, verbatim
            • Any further command supported by the evidence
            {"• Failing build log: " + (codebuild_failures[0].get("log_url") or "n/a") if codebuild_failures else ""}

            Keep each bullet point under 75 characters, except URLs which may run long.
            Respond ONLY with the format above, no other text.
            """)
            return _invoke_bedrock(cf_prompt)

        # Case A: smoke test failure — deploy succeeded, a test step failed.

        # When a document failed to process, the test's own error is a generic
        # "Unknown error" (the tracking table flattens the real cause). Pull the
        # Step Functions execution failure now — the stack still exists (summary
        # runs before cleanup_stack) but will be gone by the time anyone reads
        # this. Prefer pre-captured details if the caller already snapshotted.
        workflow_failures = result.get("workflow_failures")
        if workflow_failures is None:
            print(f"🔍 Capturing Step Functions failures for: {stack_name}")
            workflow_failures = get_workflow_failure_details(stack_name)
        if workflow_failures:
            print(f"✅ Captured {len(workflow_failures)} workflow failure(s)")

        # Tier 1: agentic root-cause analysis. Gated on IDP_FAILURE_AGENT=1;
        # returns None (never raises) when disabled or unable to finish, in which
        # case we fall through to the single-shot summary below. The agent can
        # follow evidence the single-shot path cannot reach — Lambda logs, Step
        # Functions histories, git history — because it runs while the stack is
        # still alive. It is strictly advisory: pass/fail was decided in Python.
        agent_report = run_failure_agent(stack_name, error_text, workflow_failures)
        if agent_report:
            return agent_report

        # Tier 2 (fallback): one Bedrock call over the deterministic evidence
        # bundle. The bundle replaces what used to be a blind `[-150:]` log tail —
        # in job 28666687 that tail held only the concurrent teardown's bucket
        # inventory while the real traceback sat ~1,090 lines earlier, so the
        # model correctly but uselessly reported "root cause not captured".
        # build_evidence_brief greps the FULL (paginated) log for failure signals
        # and filters the known noise classes instead.
        log_tail = build_evidence_brief(
            stack_name, error_text, workflow_failures, fetch_full_build_log()
        )
        suite_reference = "\n".join(
            f"• {step}: {desc}" for _, step, _, desc in ALL_TEST_STEPS
        )

        test_prompt = dedent(f"""
        An IDP deployment succeeded but a post-deployment smoke test failed.

        Stack Name: {stack_name}

        Test error (this is often a GENERIC wrapper like "Unknown error" or
        "BDA config test failed" — it is NOT necessarily the root cause):
        {error_text}

        Test suite reference:
        {suite_reference}

        Step Functions execution failures (the AUTHORITATIVE root cause when
        present — the `cause` field holds the real Lambda traceback / service
        exception behind a generic "Unknown error"):
        {json.dumps(workflow_failures, indent=2)}

        Evidence brief — failure excerpts grepped from the FULL build log with
        surrounding context, noise classes (pip output, teardown inventory, table
        borders) removed. Every step runs to its own verdict, so several failed
        steps are several reported failures, but they share one stack: look for
        one cause behind them before reporting each separately. One exception:
        "exit code -9" lines are SIGKILLs from the suite's deadline sweep, so
        steps that failed with one at the deadline are collateral of that single
        event; report the deadline, not each step. A command's own timeout
        shows as "Command timed out" and exit code -1. Steps 3-10/13-14
        run concurrently against one shared stack and share one log stream, so
        their output interleaves — correlate by timestamp, not adjacency:
        {log_tail}

        GROUNDING RULES — follow strictly:
        • Base the root cause ONLY on evidence actually present above (the
          Step Functions `cause`/`error`, a concrete log line, or the test
          error). Do NOT invent likely causes.
        • If the Step Functions failures list is empty or contains only an
          "error" field (capture failed), and no concrete cause appears in the
          logs, you MUST say the root cause was not captured and recommend how
          to capture it — do NOT guess at IAM/region/quota/config causes.
        • Quote exact strings; never paraphrase an error you cannot see.

        Provide analysis in this format:

        🚀 DEPLOYMENT RESULTS

        📋 Test Status: FAILED - [which step/test failed, from the error]

        🔍 Root Cause Analysis:
        • Quote the exact error/cause from the Step Functions failure or logs
        • If no concrete cause is present, state: "Root cause not captured"
        • Identify which test step failed and what it validates

        💡 Fix Guidance:
        • Only suggest fixes that follow from evidence above
        • If root cause not captured, say what evidence to collect next
        • Reference relevant CLI commands if applicable

        Keep each bullet point under 75 characters.
        Respond ONLY with the format above, no other text.
        """)
        return _invoke_bedrock(test_prompt)

    except Exception as e:
        # Manual summary when Bedrock unavailable — still include the real
        # error so the job log is actionable without AI analysis
        return dedent(f"""
        DEPLOYMENT SUMMARY (MANUAL)

        Deployment result {stack_name} : {"SUCCESS" if result.get("success") else "FAILED"}

        Error: {result.get("error", "None")}

        (AI analysis unavailable: {e})
        """)


def cancel_bedrock_ingestion_jobs(stack_name):
    """Quiesce the stack's knowledge base ingestion before the stack is deleted.

    Bedrock refuses to delete a data source while an ingestion job runs, and the
    stack's schedule starts one every 30 minutes, so stopping the running jobs alone
    leaves a window in which the schedule starts another before the delete reaches
    the data source. This is the SDK's ``kb_ingestion.quiesce_stack``, which
    ``idp-cli delete`` also runs: it disables the stack's ingestion schedules first,
    then stops every running job on its data sources and waits a bounded time,
    listing the jobs again on every poll so one started during the wait is stopped
    too. Never raises; what it could not do is printed and the delete goes ahead.
    """
    print(f"[{stack_name}] Quiescing Bedrock knowledge base ingestion...")
    try:
        from idp_sdk._core import kb_ingestion  # noqa: TID251

        findings = kb_ingestion.quiesce_stack(
            boto3.client("cloudformation", config=_THROTTLE_RETRY_CONFIG),
            boto3.client("scheduler", config=_THROTTLE_RETRY_CONFIG),
            boto3.client("bedrock-agent", config=_THROTTLE_RETRY_CONFIG),
            stack_name,
        )
    except Exception as e:  # noqa: BLE001 - printed; the delete goes ahead
        print(f"[{stack_name}] ⚠️ Knowledge base ingestion not quiesced: {e}")
        return
    for finding in findings:
        print(f"[{stack_name}] ⚠️ {finding}")
    if not findings:
        print(f"[{stack_name}] ✅ No ingestion schedule or job left running")


#: template.yaml's stack-created KMS key. `DeletionPolicy: Retain`, so the stack
#: delete leaves it standing and billed; the teardown schedules its deletion
#: (#2235). A stack given `CustomerManagedKmsKeyArn` has no such resource.
STACK_KMS_KEY_LOGICAL_ID = "CustomerManagedEncryptionKey"


def _read_stack_kms_key(stack_name):
    """The physical id of the stack's retained KMS key, read BEFORE its delete.

    Returns `(key_id, findings)`. `key_id` is None when there is nothing to
    schedule: the stack is gone, or it has no such resource because a key ARN
    was supplied (CloudFormation answers both with `ValidationError`). Any other
    failure is a finding, because then whether the delete leaves a key behind is
    unknown. Never raises.
    """
    try:
        cf = boto3.client("cloudformation", config=_THROTTLE_RETRY_CONFIG)
        detail = cf.describe_stack_resource(
            StackName=stack_name, LogicalResourceId=STACK_KMS_KEY_LOGICAL_ID
        )["StackResourceDetail"]
    except Exception as e:  # noqa: BLE001
        if _aws_error_code(e) == "ValidationError":
            return None, []
        return None, [
            f"could not read {STACK_KMS_KEY_LOGICAL_ID} before the stack delete, "
            f"so a retained KMS key may be left behind unscheduled: {e}"
        ]
    return (detail.get("PhysicalResourceId") or None), []


def _schedule_stack_kms_key(stack_name, key_id):
    """Schedule the retained key's deletion once its stack is confirmed gone.

    Returns findings. A key already pending deletion, or no longer there, is done
    (`schedule_key_deletion` answers False). A stack still standing keeps its
    key, which is still in use: that is not this key's finding, and once the
    stack goes the Step 0 key sweep (`cleanup_stale_idp_kms_keys`) schedules it.
    Never raises.
    """
    if not key_id:
        return []
    try:
        # Shared with the Terraform teardown's sweep (_sweep_terraform_retained),
        # so both handle a retained key the same way. Stdlib-only module.
        from terraform_migration_test import schedule_key_deletion

        cf = boto3.client("cloudformation", config=_THROTTLE_RETRY_CONFIG)
        try:
            stacks = cf.describe_stacks(StackName=stack_name)["Stacks"]
        except Exception as e:  # noqa: BLE001
            if _aws_error_code(e) != "ValidationError":
                raise
            stacks = []
        standing = [s for s in stacks if s.get("StackStatus") != "DELETE_COMPLETE"]
        if standing:
            print(
                f"[{stack_name}] ℹ️ stack still {standing[0].get('StackStatus')}, "
                f"so its KMS key {key_id} is left for the Step 0 key sweep"
            )
            return []
        kms = boto3.client("kms", config=_THROTTLE_RETRY_CONFIG)
        if schedule_key_deletion(kms, key_id):
            print(f"[{stack_name}] 🔑 retained KMS key {key_id} scheduled for deletion")
        else:
            print(
                f"[{stack_name}] 🔑 retained KMS key {key_id} already pending deletion"
            )
        return []
    except Exception as e:  # noqa: BLE001
        finding = f"retained KMS key {key_id} not scheduled for deletion: {e}"
        print(f"[{stack_name}] ❌ {finding}")
        return [finding]


#: How long cleanup_stack waits, after `idp-cli delete --wait` returns, for the
#: stack to reach DELETE_COMPLETE. The command has normally waited already; this
#: bounds the case where it gave up (a timeout, an error) while the delete went on.
STACK_DELETE_CONFIRM_SECONDS = 30 * 60
STACK_DELETE_POLL_SECONDS = teardown_sweeps.STACK_DELETE_POLL_SECONDS


class TeardownFindings(list):
    """cleanup_stack's findings, plus whether the stack itself was deleted.

    A list, so every caller that reads the findings as one keeps working.
    ``stack_finding`` is the stack delete's own finding, empty when the stack
    reached DELETE_COMPLETE, for a caller whose verdict does not take the IAM
    findings (the deploy-variant probes).
    """

    def __init__(self, findings=(), stack_deleted=True, stack_finding=""):
        super().__init__(findings)
        self.stack_deleted = stack_deleted
        self.stack_finding = stack_finding


def _confirm_stack_deleted(stack_name):
    """`teardown_sweeps.wait_for_stack_delete` with this run's client.

    Never raises: a client that cannot be built is an UNKNOWN outcome, which
    keeps the IAM pre-stack like any other delete not confirmed complete.
    """
    try:
        cf = boto3.client("cloudformation", config=_THROTTLE_RETRY_CONFIG)
        return teardown_sweeps.wait_for_stack_delete(
            cf,
            stack_name,
            wait_seconds=STACK_DELETE_CONFIRM_SECONDS,
            poll_seconds=STACK_DELETE_POLL_SECONDS,
        )
    except Exception as e:  # noqa: BLE001
        return teardown_sweeps.StackDeleteOutcome(
            stack_name, "UNKNOWN", f"status not readable: {e}"
        )


def _deleted_roles_behind_delete_failure(stack_name):
    """`teardown_sweeps.deleted_roles_behind_delete_failure` with this run's clients.

    Never raises: anything it cannot read means "do not retry", and the stack's
    DELETE_FAILED stays a finding.
    """
    try:
        cf = boto3.client("cloudformation", config=_THROTTLE_RETRY_CONFIG)
        iam = boto3.client("iam", config=_THROTTLE_RETRY_CONFIG)
        return teardown_sweeps.deleted_roles_behind_delete_failure(cf, iam, stack_name)
    except Exception as e:  # noqa: BLE001
        print(f"[{stack_name}] could not read why the delete failed: {e}")
        return None


def cleanup_stack(result, cleanup_iam=True, before_iam_cleanup=None):
    """Delete this run's IDP stack, then its IAM pre-stack and boundary policy,
    and schedule the deletion of the KMS key the stack delete retains.

    ``cleanup_iam=False`` leaves the IAM pre-stack and boundary to the caller that
    created them: the CloudFormation-upgrade driver deletes its stack here, but
    the pre-stack belongs to run_cfn_upgrade, which deletes it after the driver.

    ``before_iam_cleanup``, when given, is called once the stack is confirmed
    deleted and before the IAM pre-stack goes, and returns findings (empty when
    it removed everything). A stack left standing does not call it and is a
    finding instead.

    Every driver that deploys a CloudFormation stack tears it down here (the
    integration run and its parity twin, the deploy-variant stack tests and the
    transform tests), so this is also where `teardown_sweeps` removes the two
    Knowledge Base roles the stack keeps and its Lambda functions' detached VPC
    network interfaces, both selected by the stack's own resource list read
    before the delete.

    Returns TeardownFindings: the stack delete's own finding (when it did not
    complete), then cleanup_iam_resources', then the KMS key's, then the
    sweep's. An EMPTY list means the teardown was verified; anything else names
    what is still standing. ``stack_deleted`` and ``stack_finding`` say the
    same about the stack alone.

    The IAM pre-stack is deleted only once the stack is confirmed
    DELETE_COMPLETE (or absent), read back from CloudFormation rather than from
    the delete command's exit code (issue #2753). The stack is deleted through
    the CloudFormation service role that pre-stack holds, so deleting the
    pre-stack while the stack is still deleting, or after its delete failed,
    leaves it DELETE_FAILED with no role any retry can use. A stack that ends
    DELETE_FAILED, any other final status, or still in progress at the deadline
    keeps the pre-stack, and is a finding naming the stack, its status and
    CloudFormation's reason; cleanup_stale_idp_stacks deletes the pre-stack on a
    later run once the stack is gone. This function does not delete the boundary
    policy then either, but `idp-cli delete` may have: its post-delete cleanup
    deletes `<stack>-PermissionsBoundary` whatever the stack's final status, and
    IAM lets it only once no role uses the policy as a boundary.

    An exception from the delete command, or from the ingestion-job cancel
    before it, cannot skip that check: it sits outside the `try`.
    """
    stack_name = result.get("stack_name")
    print(f"🧹 Starting cleanup for stack: {stack_name}")
    # Read before the delete: afterwards the stack, and with it the only record
    # of which key it created, is gone.
    kms_key_id, kms_findings = _read_stack_kms_key(stack_name)
    # Likewise the retained Knowledge Base roles and the Lambda functions whose
    # VPC network interfaces outlive the delete (teardown_sweeps).
    sweep_record, sweep_findings = _record_stack_for_sweep(stack_name)
    try:
        # Check stack status first
        cmd_result = run_command(
            f"aws cloudformation describe-stacks --stack-name {stack_name} --query 'Stacks[0].StackStatus' --output text",
            check=False,
        )
        stack_status = (
            cmd_result.stdout.strip() if cmd_result.returncode == 0 else "NOT_FOUND"
        )

        print(f"[{stack_name}] stack status: {stack_status}")

        # Cancel any running Bedrock ingestion jobs before stack deletion
        cancel_bedrock_ingestion_jobs(stack_name)
        # ...and stop a running Glue crawler, which the delete cannot remove.
        _stop_crawlers_before_delete(stack_name, sweep_record)

        # Delete the stack and wait for completion (includes all cleanup via
        # --force-delete-all). Bucket emptying + CloudFront/KB teardown can
        # run long; with check=False a timeout returns a failed result rather
        # than raising. Its exit code is printed, not trusted: the stack's
        # status is read back below either way.
        print(f"[{stack_name}] attempting stack deletion...")
        delete = run_command(
            f"idp-cli delete --stack-name {stack_name} --force --empty-buckets --force-delete-all --wait",
            check=False,
            timeout=3 * 3600,
        )
        if delete.returncode != 0:
            print(f"[{stack_name}] ⚠️ idp-cli delete exited {delete.returncode}")
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ [{stack_name}] stack delete did not run to the end: {e}")

    # Outside the block above on purpose, so nothing in it can skip the check.
    deletion = _confirm_stack_deleted(stack_name)
    retried = False
    if deletion.status == "DELETE_FAILED":
        gone = _deleted_roles_behind_delete_failure(stack_name)
        if gone:
            # Once, straight away: the failure was on roles already deleted, so a
            # second delete reads them as gone and completes. The first delete's
            # cleanup may have deleted `<stack>-PermissionsBoundary` (the SDK tries
            # whatever the stack's status, #2788), and that does not stop the
            # retry: IAM refuses to delete a policy any role still uses as its
            # boundary, so it is gone only if no role carrying it is left, and
            # the retry's work on the failed roles is to read them, find them
            # gone, and move on, which needs no boundary.
            print(
                f"[{stack_name}] ↻ delete failed only on role(s) already deleted "
                f"({', '.join(gone)}); deleting the stack once more"
            )
            retried = True
            try:
                retry = run_command(
                    f"idp-cli delete --stack-name {stack_name} --force --empty-buckets --force-delete-all --wait",
                    check=False,
                    timeout=3 * 3600,
                )
                if retry.returncode != 0:
                    print(f"[{stack_name}] ⚠️ idp-cli delete exited {retry.returncode}")
            except Exception as e:  # noqa: BLE001 - the check below still runs
                print(f"⚠️ [{stack_name}] the second delete did not run to the end: {e}")
            deletion = _confirm_stack_deleted(stack_name)
    stack_finding = ""
    if deletion.deleted:
        print(f"[{stack_name}] ✅ stack deleted (DELETE_COMPLETE)")
    else:
        stack_finding = (
            f"{deletion.finding()}"
            + (" after a second delete" if retried else "")
            + f"; {stack_name}-iam was kept, because the stack deletes through "
            "the service role it holds and a retry needs it"
        )
        print(f"[{stack_name}] ❌ {stack_finding}")

    kms_findings += _schedule_stack_kms_key(stack_name, kms_key_id)
    # Before the IAM cleanup: a retained role names this run's boundary policy,
    # and IAM refuses to delete a policy a role still names.
    sweep_findings += _sweep_stack_after_delete(sweep_record)

    # Resources a caller created beside the stack with a role the IAM pre-stack
    # holds (the ECR repository probe's repository), removed while that role
    # still exists. Only once the stack is gone: its functions name them.
    extra_findings = []
    if before_iam_cleanup is not None:
        if deletion.deleted:
            try:
                extra_findings = list(before_iam_cleanup() or [])
            except Exception as e:  # noqa: BLE001 - reported, never skips IAM cleanup
                extra_findings = [f"the probe's own resources were not removed: {e}"]
        else:
            extra_findings = [
                "the probe's own resources were kept with the stack it left standing"
            ]
        for finding in extra_findings:
            print(f"[{stack_name}] ❌ {finding}")
    iam_findings = (
        cleanup_iam_resources(stack_name) if deletion.deleted and cleanup_iam else []
    )
    return TeardownFindings(
        ([stack_finding] if stack_finding else [])
        + extra_findings
        + iam_findings
        + kms_findings
        + sweep_findings,
        stack_deleted=deletion.deleted,
        stack_finding=stack_finding,
    )


def _record_stack_for_sweep(stack_name):
    """`teardown_sweeps.record_stack` for this run's stack, read BEFORE its delete.

    Returns `(record, findings)`. An unreadable record is a finding and no
    record, because the sweep then cannot know which roles and interfaces were
    this stack's, and selecting them any other way could reach another run's.
    Never raises.
    """
    try:
        cf = boto3.client("cloudformation", config=_THROTTLE_RETRY_CONFIG)
        return teardown_sweeps.record_stack(cf, stack_name), []
    except Exception as e:  # noqa: BLE001
        return None, [
            f"could not record {stack_name}'s retained roles and Lambda functions "
            f"before the delete, so neither was swept: {e}"
        ]


def _stop_crawlers_before_delete(stack_name, record=None, crawlers=None):
    """`teardown_sweeps.stop_crawlers` for a stack about to be deleted.

    The crawlers are ``crawlers`` when given (the Terraform teardown reads them
    from its state), else ``record``'s, else read from the stack now. A crawler
    that will not stop is logged and returned, never raised, so the delete is
    still attempted (issue #2742). Never raises.
    """
    try:
        glue = boto3.client("glue", config=_THROTTLE_RETRY_CONFIG)
        if crawlers is not None:
            return teardown_sweeps.stop_crawlers(glue, crawlers, stack_name)
        if record is not None:
            return teardown_sweeps.stop_crawlers(glue, record.crawlers, stack_name)
        cf = boto3.client("cloudformation", config=_THROTTLE_RETRY_CONFIG)
        return teardown_sweeps.stop_stack_crawlers(cf, glue, stack_name)
    except Exception as e:  # noqa: BLE001 - logged; the delete goes ahead
        print(f"[{stack_name}] ⚠️ Glue crawlers not stopped before the delete: {e}")
        return [f"Glue crawlers not stopped: {e}"]


def _stop_stale_stacks_crawlers(cf, stack_names):
    """Stop the crawlers of every stack the stale-stack reaper is about to delete.

    Each stack's crawlers are read from its own resource list; a stack whose list
    cannot be read is logged and skipped. All crawlers are then stopped and waited
    on together. Never raises.
    """
    crawlers = []
    for name in stack_names:
        try:
            record = teardown_sweeps.record_stack(cf, name)
        except Exception as e:  # noqa: BLE001 - logged; the delete goes ahead
            print(f"[{name}] ⚠️ Glue crawlers not read, so none was stopped: {e}")
            continue
        crawlers += record.crawlers
    if not crawlers:
        return []
    return _stop_crawlers_before_delete("stale idp- stacks", crawlers=crawlers)


def _sweep_stack_after_delete(record):
    """`teardown_sweeps.sweep_after_delete` with this run's clients. Never raises."""
    if record is None or record.absent:
        return []
    releasing = []
    try:
        findings = teardown_sweeps.sweep_after_delete(
            record,
            boto3.client("cloudformation", config=_THROTTLE_RETRY_CONFIG),
            boto3.client("iam", config=_THROTTLE_RETRY_CONFIG),
            boto3.client("ec2", config=_THROTTLE_RETRY_CONFIG),
            deferred_enis=releasing,
        )
    except Exception as e:  # noqa: BLE001
        return [f"teardown sweep of {record.stack_name} did not run: {e}"]
    return findings + record_lambda_enis_for_later(record.stack_name, releasing)


def teardown_primary_stack(result, stack_name, terraform=None):
    """Tear this run's resources down, or retain them deliberately and say so.

    Returns {"retained": bool, "findings": [str, ...]}. An empty `findings` on
    a non-retained run means the teardown was *verified*, not merely attempted.

    The two exits were asymmetric in a way that leaked (#1391). Retention is
    opt-OUT (IDP_KEEP_FAILED_STACK, default on), so a failing run kept its stack
    for inspection and skipped cleanup_stack **entirely** — leaving its `-iam`
    pre-stack at CREATE_COMPLETE and its `-PermissionsBoundary` policy standing.
    The startup stack reaper later removed the stacks, but nothing had ever
    removed the policy, so every retained failure leaked one managed policy
    permanently against a per-account quota.

    Retaining those two *with* the stack is still right: the retained stack's
    roles carry that boundary, and deleting the stack later needs that service
    role, so tearing either down now would leave something that can no longer be
    deleted cleanly. What changed is that the retention is reported as the
    deferral it is, and `cleanup_stale_idp_policies` reaps the policy once the
    run has no stacks left.

    With ``terraform`` (a TerraformRun) a failed deployment is never retained.
    Its state is local to this build and ends with it, and the reapers that take
    a retained stack later delete CloudFormation stacks, which for a Terraform
    deployment is only the label; everything behind it would leak. The evidence
    a retained stack would offer is collected before this runs instead.
    """
    if terraform is not None:
        if not result.get("success"):
            print(
                f"[{stack_name}] ℹ️  Terraform mode: the failed deployment is torn "
                "down, not retained — its state does not outlive this build"
            )
        return {
            "retained": False,
            "findings": cleanup_terraform_deployment(result, terraform),
        }
    if not result.get("success") and retain_failed_stack(stack_name):
        print(f"[{stack_name}] ⏸️  teardown skipped — stack retained for inspection")
        print(
            f"[{stack_name}]     kept with it: {stack_name}-iam and "
            f"{stack_name}-PermissionsBoundary — the retained stack's roles carry "
            "that boundary and its deletion needs that service role. Once the "
            "retention marker expires, cleanup_stale_idp_stacks reaps the stack, "
            "and its -iam stack on a later run once the stack is gone; "
            "cleanup_stale_idp_policies reaps the boundary."
        )
        return {"retained": True, "findings": []}

    return {"retained": False, "findings": cleanup_stack(result)}


# ---------------------------------------------------------------------------
# API Gateway Web UI hosting test
#
# Separate from the primary shared-stack test suite (Steps 3-11), which deploys
# once with default hosting (CloudFront). This phase deploys a SECOND throwaway
# IDP stack configured for API-Gateway Web UI hosting in its GLOBAL (regional,
# internet-facing, NO VPC) form: WebUIHosting=APIGateway +
# ApiGatewayVisibility=GLOBAL. It exercises the S3-proxy REST API hosting code
# and fetches the UI over HTTP, without consuming VPC quota. It is one of the
# PROBE_VARIANTS, so it runs on the weekly variant-probe run, not every run.
#
# The PRIVATE/VPC variant is a probe too (`apigwpriv`), and it deploys into the
# persistent test VPC (and skips itself when the CI account has none) rather
# than standing up its own: a throwaway VPC per run
# leaked VPCs (Lambda ENIs blocking teardown) and exhausted the 5-VPC quota under
# parallel pipelines. The self-contained VPC template
# (scripts/sdlc/apigw-hosting-test-vpc.yaml) is retained for manual use. delete_apigw_test_vpc / the startup reaper below
# remain to clean up any historical *-apigw-vpc stragglers.
#
# Gated by IDP_RUN_PROBES on a scheduled pipeline (variant_probe_run()); the
# legacy IDP_TEST_APIGW_HOSTING=true also turns the probes on.
# ---------------------------------------------------------------------------


def _is_authorization_error(exc):
    """True if `exc` is an IAM authorization refusal rather than a real failure.

    Matched on the error code, not the message, because the message wording
    differs per service. EC2 answers `UnauthorizedOperation`; CloudFormation,
    IAM and Cognito answer `AccessDenied` / `AccessDeniedException`.
    """
    code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
    return code in ("UnauthorizedOperation", "AccessDenied", "AccessDeniedException")


def _force_delete_vpc_stack_enis(vpc_stack_name):
    """Delete detached Lambda ENIs that block a test VPC stack's teardown.

    IDP deploys VPC-attached Lambdas (e.g. DashboardMergerFunction). When the
    IDP stack is deleted, its ENIs linger in 'available' state for a while;
    CloudFormation then can't delete the subnets/security group, so the VPC
    stack goes DELETE_FAILED and the VPC leaks — eventually exhausting the
    account's VPC quota and rolling back every later apigw hosting test. This
    reaps the orphaned (unattached) ENIs so the stack delete can proceed.

    Returns (deleted, denied): how many ENIs went away, and whether any attempt
    failed on authorization. The second value matters because the two outcomes
    read identically in the log ("swept 0") but mean opposite things: nothing to
    sweep is fine, while `UnauthorizedOperation` means this role cannot clear
    the blocker no matter how many times the reaper runs. That silent
    equivalence let a missing `ec2:DeleteNetworkInterface` keep one stack stuck
    for eleven weeks while every run paid two 15-minute waiters for it.

    `denied` means the ENI *delete* was refused, and only that. Nothing else may
    set it — see the handlers below.

    Best effort — never raises.
    """
    deleted = 0
    denied = False
    try:
        cf = boto3.client("cloudformation", config=_THROTTLE_RETRY_CONFIG)
        outputs = {
            o["OutputKey"]: o["OutputValue"]
            for o in cf.describe_stacks(StackName=vpc_stack_name)["Stacks"][0].get(
                "Outputs", []
            )
        }
        vpc_id = outputs.get("VpcId", "")
        if not vpc_id:
            return 0, False
        ec2 = boto3.client("ec2", config=_THROTTLE_RETRY_CONFIG)
        enis = ec2.describe_network_interfaces(
            Filters=[{"Name": "vpc-id", "Values": [vpc_id]}]
        ).get("NetworkInterfaces", [])
        for eni in enis:
            # Only unattached ENIs are safe to delete directly; attached ones
            # (VPC endpoint / NAT) are removed by CloudFormation with their
            # owning resource.
            if eni.get("Status") != "available" or eni.get("Attachment"):
                continue
            eni_id = eni["NetworkInterfaceId"]
            try:
                ec2.delete_network_interface(NetworkInterfaceId=eni_id)
                deleted += 1
                print(f"[{vpc_stack_name}]   force-deleted orphaned ENI {eni_id}")
            except Exception as e:  # noqa: BLE001
                # `denied` is set HERE and nowhere else, because this is the only
                # call whose refusal means "this role cannot delete an ENI". The
                # caller treats it as proof the blocker is still attached and
                # skips the retry on that basis, so a refusal from anything else
                # must not reach it: a missing DescribeStacks or
                # DescribeNetworkInterfaces would otherwise skip the delete on
                # every build forever, and send the reader to a grant that is
                # already present.
                if _is_authorization_error(e):
                    denied = True
                print(f"[{vpc_stack_name}]   ⚠️ could not delete ENI {eni_id}: {e}")
    except Exception as e:  # noqa: BLE001
        # A sweep that could not be read tells us nothing about the blocker, so
        # it is not a refusal to delete. The error text names the action that
        # failed; the retry proceeds on the chance the stack deletes anyway.
        print(f"[{vpc_stack_name}]   ⚠️ ENI sweep could not run: {e}")
    return deleted, denied


def _stack_status(cf, stack_name):
    """Current stack status, or "" if it cannot be read."""
    try:
        return cf.describe_stacks(StackName=stack_name)["Stacks"][0]["StackStatus"]
    except Exception:  # noqa: BLE001
        return ""


def delete_apigw_test_vpc(vpc_stack_name):
    """Delete the test VPC stack, recovering from ENI-blocked DELETE_FAILED.

    Sweeping the orphaned ENIs is the only mechanism that actually frees the
    VPC, so the whole function is arranged around getting to the sweep cheaply
    and saying clearly when it could not run.

    A stack found already in DELETE_FAILED does not get a plain delete first:
    re-issuing it re-attempts the same resources and fails the same way, so the
    waiter is spent to learn nothing. The cost of getting that wrong is
    measured — one stack sat DELETE_FAILED for eleven weeks and the
    plain-delete-first order paid two 15-minute waiters for it at the head of
    nearly every pipeline run, which is the integration stage's 56→77min step
    change.

    RetainResources is not an option here, and the reason is worth stating so it
    is not retried. Retaining the resources that failed means retaining the
    security group and the private subnets, which are children of the VPC;
    CloudFormation then attempts the VPC and DeleteVpc fails with
    DependencyViolation because those children still exist. Retaining the VPC as
    well does delete the stack record, and leaves the VPC alive with no stack —
    invisible to every reaper here, because cleanup_stale_apigw_test_vpcs finds
    leaks by listing stacks. A DELETE_FAILED stack is ugly and discoverable,
    which is the better of the two states.

    Returns True if the stack is gone, False if it was left stuck. The caller
    reports those separately: a reaper that prints the same summary either way
    is the defect this function was changed to fix, one level up.

    Best effort — never raises.
    """
    print(f"[{vpc_stack_name}] Deleting test VPC...")
    cf = boto3.client("cloudformation", config=_THROTTLE_RETRY_CONFIG)

    def _attempt():
        cf.delete_stack(StackName=vpc_stack_name)
        cf.get_waiter("stack_delete_complete").wait(
            StackName=vpc_stack_name, WaiterConfig={"MaxAttempts": 60, "Delay": 15}
        )

    already_stuck = _stack_status(cf, vpc_stack_name) == "DELETE_FAILED"
    if already_stuck:
        print(
            f"[{vpc_stack_name}] already DELETE_FAILED — skipping the plain delete "
            f"(it would re-attempt the same resources) and sweeping ENIs first"
        )
    else:
        try:
            _attempt()
            print(f"[{vpc_stack_name}] ✅ Test VPC deleted")
            return True
        except Exception as e:  # noqa: BLE001
            print(
                f"[{vpc_stack_name}] ⚠️ First delete failed ({e}); "
                f"sweeping ENIs and retrying"
            )
        # Give the ENIs a moment to detach before sweeping.
        time.sleep(30)

    swept, denied = _force_delete_vpc_stack_enis(vpc_stack_name)
    print(f"[{vpc_stack_name}] swept {swept} orphaned ENI(s)")
    if swept:
        # Deleting an ENI does not release its security-group dependency
        # synchronously, so a delete issued immediately after the sweep can
        # still fail on the group the sweep just freed — and that costs the full
        # waiter, not 30 seconds. This window is the same eventual consistency
        # case 2 below describes; settling here is what stops the stack being
        # carried to another run.
        time.sleep(30)
    if denied:
        # A permission gap, not a transient. Say so in the words that identify
        # it, because the symptom ("swept 0") is identical to having nothing to
        # sweep and the cause is not in this repository's code at all.
        print(
            f"[{vpc_stack_name}] 🔑 HARNESS PERMISSION GAP: the ENI sweep was "
            f"refused. The CodeBuild role is missing the EC2 network-interface "
            f"teardown grant from CodeBuildEC2VPCPolicy in "
            f"scripts/sdlc/cfn/codepipeline-s3.yml — check that policy rather "
            f"than the conditional one on CodeBuildRole, whose DeployInVPC "
            f"condition is false whenever VpcId is empty. Until it is granted "
            f"this stack cannot be cleared from here at all."
        )

    # Skip the retry on BOTH conjuncts below and on nothing less: the sweep was
    # refused, AND the stack was already DELETE_FAILED when this run started.
    # Together those mean the blocking ENIs are still attached to a stack whose
    # delete has already been tried against them, so the attempt cannot
    # succeed. Either one alone must still retry — a first-time DELETE_FAILED
    # may clear on a second attempt even if the sweep was refused, and a refused
    # sweep says nothing about a stack that was healthy a moment ago.
    #
    # In particular the skip must never key on the sweep having found nothing.
    # `swept == 0` has three causes and only the first wants skipping:
    #
    #   1. the sweep was refused, so any blocking ENI is still attached.
    #   2. ENIs were the blocker and an earlier run already deleted them, but
    #      that run's own retry failed because releasing the security-group
    #      dependency is eventually consistent. Nothing is left to sweep and the
    #      retry is what finishes the job.
    #   3. the stack is DELETE_FAILED for a reason that was never ENIs — a
    #      DeleteNatGateway, ReleaseAddress or DeleteVpcEndpoints failure — where
    #      a per-run retry eventually clears a transient.
    #
    # Cases 2 and 3 have nothing of this mechanism's kind to find, and skipping
    # them would make this function a no-op on every build while the VPC stayed
    # leaked — the outcome it exists to prevent. A per-run waiter is the right
    # price for avoiding that.
    if already_stuck and denied:
        print(
            f"[{vpc_stack_name}] ❌ the sweep was refused and the stack was "
            f"already DELETE_FAILED, so the blocking ENIs are still there and a "
            f"retry would re-attempt the same resources. Not spending the "
            f"waiter; the stack stays discoverable for the next run."
        )
        return False

    try:
        _attempt()
        print(f"[{vpc_stack_name}] ✅ Test VPC deleted (after ENI sweep)")
        return True
    except Exception as e:  # noqa: BLE001
        print(
            f"[{vpc_stack_name}] ❌ Test VPC still failed to delete after ENI "
            f"sweep: {e}. The stack stays DELETE_FAILED and discoverable; the "
            f"startup reaper will retry on the next run."
        )
        return False


def _listing_age_seconds(created, now):
    """Age in seconds of a listing's creation timestamp, or None if unestablishable.

    The one age computation behind every age gate in this module, so they cannot
    answer the same question differently — four siblings deciding it
    independently and reaching opposite answers is what #1445 was about.

    None is returned for an absent value, one that is not a datetime, and one
    that is naive (no tzinfo) — subtracting a naive datetime from an aware `now`
    raises, which inside a reaper's blanket `except` abandons the whole sweep
    rather than skipping one item.

    ⚠️ Every caller must read None as "the age gate cannot be satisfied", never
    as old enough. An age that cannot be established is not the same claim as
    being old enough to delete, and an API answer that cannot establish
    something is not evidence for it — these gates are the last thing between a
    listing and a delete call against a shared CI account.
    """
    if not isinstance(created, datetime) or created.tzinfo is None:
        return None
    return (now - created).total_seconds()


def _report_age_unestablishable(names, consequence):
    """Name every item a sweep left alone because its age was not establishable.

    One site for every age gate here, so what they say about the same decision
    cannot drift, with the `consequence` naming what the sweep in question would
    have done. Named rather than only counted: this should not happen, and a
    silent skip leaves the resource accumulating with nothing saying which one.

    Reported in its own counter rather than folded into the too-young one,
    because "younger than the gate" and "age unknown" are different facts and
    only the second needs looking at. Silent when the list is empty — a sweep
    that reports something on every green deploy trains the reader to ignore the
    row, which is the failure #1391 was.
    """
    for name in sorted(names):
        print(
            f"  ⚠️ {name}: age not establishable from the listing — NOT reaped "
            f"({consequence})"
        )


# Only reap <run stack>-apigw-vpc stacks older than this, so a run still
# tearing its VPC stack down is never raced. Historical leaks are always far
# older.
APIGW_VPC_STALE_AGE_SECONDS = 2 * 3600


def cleanup_stale_apigw_test_vpcs():
    """Reap OLD leftover apigw test VPC stacks (defense in depth).

    Routine CI no longer creates test VPCs (the every-run apigw test is the
    no-VPC GLOBAL variant), so this exists to clean up historical
    `<run stack>-apigw-vpc` stragglers, named for a run (`_IDP_RUN_PREFIX_RE`), whose
    teardown failed. A VPC stack with any other name, a manual test's included,
    is not one this harness created and is left for whoever deployed it.
    Left unchecked these hold VPCs until the account hits its quota.

    Age-gated (APIGW_VPC_STALE_AGE_SECONDS): only stacks older than the
    threshold are deleted, so a run still tearing its VPC stack down is never
    raced. The gate fails CLOSED and its skip is reported in
    its own counter: a stack whose `CreationTime` the listing did not carry has
    an age that cannot be established, which is not the same claim as being old
    enough to delete (#1445).

    ONE enumeration, `list_stacks`, and it is what selection reads, so a failure
    there means no `*-apigw-vpc` stack was considered. Returns the Step 0 sweep
    outcome described at STARTUP_SWEEPS: an empty list only if the listing
    answered and every candidate in it was considered. Never raises.

    A stack this reaper could not delete stays best effort and is NOT a finding —
    `delete_apigw_test_vpc` returns False, the stuck one is named below, and the
    next run tries again.
    """
    print("🧹 Cleaning up stale apigw test VPC stacks...")

    # Enumeration and selection in one block: `list_stacks` is paginated, so the
    # iteration IS the enumeration and a page that never arrives is
    # indistinguishable from one that was never asked for. Either way the stacks
    # past that point were not considered, which is the same claim.
    try:
        cf = boto3.client("cloudformation", config=_THROTTLE_RETRY_CONFIG)
        # Compare CreationTime against server-side "now" (a stack's own
        # DeletionTime is unavailable pre-delete, and Date.now-style local
        # clocks can skew); use a timezone-aware now from the newest stack's tz.
        now = datetime.now(tz=timezone.utc)
        stale, skipped_young = [], 0
        age_unestablishable = []
        paginator = cf.get_paginator("list_stacks")
        for page in paginator.paginate(
            StackStatusFilter=[
                "CREATE_COMPLETE",
                "CREATE_FAILED",
                "ROLLBACK_COMPLETE",
                "ROLLBACK_FAILED",
                "DELETE_FAILED",
                "UPDATE_COMPLETE",
                "UPDATE_ROLLBACK_COMPLETE",
            ]
        ):
            for s in page.get("StackSummaries", []):
                name = s.get("StackName", "")
                # A run's test VPC stack is `<run stack>-apigw-vpc`, so it carries
                # the run prefix; any other `idp-…-apigw-vpc` is not this
                # harness's to delete.
                if not name.endswith("-apigw-vpc") or _run_prefix_of(name) is None:
                    continue
                age = _listing_age_seconds(s.get("CreationTime"), now)
                if age is None:
                    # Fails CLOSED, like every other guard in this layer: with no
                    # age the gate cannot be satisfied, and this path deletes a
                    # VPC that may be an in-flight manual test.
                    age_unestablishable.append(name)
                    continue
                if age >= APIGW_VPC_STALE_AGE_SECONDS:
                    stale.append(name)
                else:
                    skipped_young += 1
                    print(
                        f"[{name}] skipping — only {age / 60:.0f}m old "
                        f"(its run may still be tearing it down)"
                    )
    except Exception as e:  # noqa: BLE001
        return _sweep_finding(
            "did not get through the account's CloudFormation stacks, so an "
            "unknown number of stale *-apigw-vpc stacks were never considered "
            f"and none was reaped: {e}"
        )

    try:
        _report_age_unestablishable(
            age_unestablishable,
            "the age gate cannot be satisfied, and this path deletes a VPC that "
            "may still be in use",
        )
        if not stale:
            print(
                f"✅ No stale apigw test VPC stacks to reap "
                f"({skipped_young} young stack(s) skipped)"
            )
            return []

        # Count the two outcomes apart. Printing "Reaped N" for everything this
        # reaper merely *attempted* is how a stack that cannot be deleted reads
        # as a stack that was: the summary line is the only part of this a human
        # looks at, and it said success on every one of the eleven weeks the
        # leak survived.
        reaped, stuck = [], []
        for name in stale:
            print(f"[{name}] reaping stale test VPC stack...")
            (reaped if delete_apigw_test_vpc(name) else stuck).append(name)
        if reaped:
            print(f"✅ Reaped {len(reaped)} stale apigw test VPC stack(s)")
        if stuck:
            print(
                f"❌ {len(stuck)} stale apigw test VPC stack(s) left stuck: "
                f"{', '.join(stuck)}. Each still holds a VPC against the "
                f"account's limit of 5 and needs a human."
            )
        return []
    except Exception as e:  # noqa: BLE001
        # Not a stuck stack — `delete_apigw_test_vpc` swallows those and returns
        # False. This is the reaping loop itself giving out, leaving the stacks
        # after it unattempted.
        return _sweep_finding(
            "the apigw test VPC sweep gave out part-way through the stale stacks "
            f"it selected, so an unknown number were never attempted: {e}"
        )


def _diagnostics_bucket():
    """The bucket diagnostics and retention markers live in.

    The source bucket, because the build already reads its code from there and
    so already has access to it -- and because it outlives every test stack by
    construction, which a bucket belonging to the stack under test does not.
    """
    return os.environ.get("SOURCE_BUCKET", "")


def persist_diagnostics_bundle(stack_name, bundle, transcript_path=None):
    """Copy the failure evidence somewhere that outlives the stack.

    Teardown destroys the stack's log groups, Step Functions histories and
    tracking table within minutes of the failure, and the CodeBuild stream is
    both batched and subject to log retention. So whatever is not copied out
    here is gone by the time anyone reads the Slack message.

    Best effort throughout: a diagnostics upload must never be the reason a
    build's cleanup does not run.

    Args:
        stack_name: Stack the evidence belongs to.
        bundle: JSON-serialisable evidence dict.
        transcript_path: Suite transcript to upload alongside it, if any.

    Returns:
        The `s3://` URI of the bundle, or None if nothing could be uploaded.
    """
    bucket = _diagnostics_bucket()
    if not bucket:
        print("⚠️  SOURCE_BUCKET unset — diagnostics bundle not persisted")
        return None

    build_id = os.environ.get("CODEBUILD_BUILD_ID", "local").replace(":", "_")
    # Keyed by build AND stack: one build deploys the primary stack plus up to
    # four deployment-variant probe stacks, and each can fail on its own.
    base = f"{DIAGNOSTICS_S3_PREFIX}/{build_id}/{stack_name}"
    try:
        s3 = boto3.client("s3")
        key = f"{base}/evidence.json"
        s3.put_object(
            Bucket=bucket,
            Key=key,
            Body=json.dumps(bundle, indent=2, default=str).encode(),
            ContentType="application/json",
        )
        uri = f"s3://{bucket}/{key}"
        print(f"📦 Diagnostics bundle: {uri}")

        if transcript_path and os.path.exists(transcript_path):
            # Flush first: this process is still writing the file it is reading.
            try:
                sys.stdout.flush()
            except Exception:  # noqa: BLE001
                pass
            transcript_key = f"{base}/suite-transcript.log"
            s3.upload_file(transcript_path, bucket, transcript_key)
            print(f"📦 Suite transcript: s3://{bucket}/{transcript_key}")
        return uri
    except Exception as e:  # noqa: BLE001
        print(f"⚠️  Could not persist diagnostics bundle: {e}")
        return None


def collect_failure_evidence(stack_name, result):
    """Build the evidence bundle for a failed run, before anything is deleted.

    Args:
        stack_name: Stack that failed.
        result: The run result dict, for its error text.

    Returns:
        A JSON-serialisable dict.
    """
    print(f"🔍 Collecting failure evidence for {stack_name}...")
    return {
        "stack_name": stack_name,
        "build_id": os.environ.get("CODEBUILD_BUILD_ID", ""),
        "commit": os.environ.get("CI_COMMIT_SHA", ""),
        "collected_at": datetime.now(tz=timezone.utc).isoformat(),
        "error": result.get("error", ""),
        "failed_step": result.get("failed_step", ""),
        # Both halves of the Step Functions picture: what failed, and what ran
        # at all. The second is the one an empty first cannot stand in for.
        "workflow_failures": result.get("workflow_failures")
        or get_workflow_failure_details(stack_name),
        "execution_inventory": snapshot_execution_inventory(stack_name),
        "tracking_rows": snapshot_tracking_rows(stack_name),
        # Terraform runs only: there are no stack events, and the deploy's own
        # output is the record of what was created and what failed.
        **(
            {"terraform_log_tail": result.get("terraform_log_tail")}
            if result.get("iac") == IAC_TERRAFORM
            else {}
        ),
    }


def _retention_markers(s3, bucket):
    """Return ({stack_name: keep_until_iso}, {stack_name: why the read failed}).

    TWO failure classes, and they are different facts about a marker rather than
    two spellings of one (#1445):

      * the GetObject ANSWERED and what came back cannot be understood — not
        JSON, or JSON with no `keep_until`. That is "a marker nobody can parse",
        and it lands in the first dict with an empty value, which reads as
        expired: a marker that cannot be understood must not protect its stack
        forever, which is the leak the reaper exists to stop.
      * the GetObject DID NOT answer — a denial, expired credentials, a retry
        budget the client exhausted. That establishes nothing about what the
        marker says, so it lands in the SECOND dict and the caller keeps the
        stack. "Could not read it this run" converges on the next run, where the
        same call is made again; expiring on it reaps a stack a failed run
        deliberately asked to keep, however young, since the marker overrides
        the age gate.

    The split is structural — which call is inside which `try` — rather than a
    test on an exception class, so it does not depend on botocore raising a
    recognisable type for every durable condition. `_THROTTLE_RETRY_CONFIG` on
    the caller's client has already absorbed the `SlowDown`/`Throttling`/5xx
    class by the time anything arrives here, so the second dict holds the
    durable conditions; those do not become readable by being retried once more
    inside this loop, and nothing here reaps on them.
    """
    markers, unreadable = {}, {}
    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=f"{RETENTION_S3_PREFIX}/"):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            name = key.rsplit("/", 1)[-1].removesuffix(".json")
            if not name:
                continue
            try:
                raw = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
            except Exception as e:  # noqa: BLE001
                # The API did not answer. Nothing is established about what this
                # marker says, so the caller must not act as though it said
                # "expired".
                unreadable[name] = str(e)
                continue
            try:
                markers[name] = json.loads(raw.decode()).get("keep_until", "")
            except Exception:  # noqa: BLE001
                # The answer arrived and is unintelligible. An unreadable marker
                # must not protect a stack forever.
                markers[name] = ""
    return markers, unreadable


def retain_failed_stack(stack_name):
    """Mark a failed stack to be kept for inspection instead of torn down now.

    Retention is what makes the evidence a snapshot cannot anticipate reachable:
    a live stack still has its Step Functions histories, its tracking table and
    its Lambda log groups, and a snapshot only holds what it was written to
    collect.

    Two bounds, both enforced here rather than left to the TTL:

      * the TTL is clamped to `KEEP_FAILED_STACK_MAX_HOURS`, and
      * at `MAX_RETAINED_STACKS` already held, this declines and the caller
        tears down as usual.

    Both exist because the cost of retention is IAM roles (~122 per stack
    against an account quota of 5000) and role exhaustion fails every deploy in
    the account, which is a worse outcome than losing one stack's evidence.

    Args:
        stack_name: Stack to retain.

    Returns:
        True if the stack should be kept (caller must skip cleanup), else False.
    """
    if not KEEP_FAILED_STACK:
        return False
    bucket = _diagnostics_bucket()
    if not bucket:
        print("⚠️  SOURCE_BUCKET unset — cannot record retention, tearing down")
        return False

    hours = min(KEEP_FAILED_STACK_HOURS, KEEP_FAILED_STACK_MAX_HOURS)
    try:
        s3 = boto3.client("s3", config=_THROTTLE_RETRY_CONFIG)
        now = datetime.now(tz=timezone.utc)
        readable, unreadable = _retention_markers(s3, bucket)
        live = {
            name: until
            for name, until in readable.items()
            if _keep_until_in_future(until, now)
        }
        # A marker whose read FAILED counts against the ceiling, because the
        # reaper keeps its stack for the same reason (#1445) — so the slot is
        # genuinely occupied and the ~122 IAM roles behind it are genuinely
        # held. Treating it as free would let the count drift below the number
        # of stacks actually retained, which is the quota exhaustion this
        # ceiling exists to bound. A marker that merely cannot be PARSED is
        # already in `readable` with an empty value and does not hold a slot:
        # the reaper reaps it.
        held = {**{name: "could not be read" for name in unreadable}, **live}
        if stack_name not in held and len(held) >= MAX_RETAINED_STACKS:
            print(
                f"⚠️  {len(held)} stack(s) already retained "
                f"(ceiling {MAX_RETAINED_STACKS}) — tearing {stack_name} down "
                "instead so the account's IAM role headroom is not consumed."
            )
            for name, until in sorted(held.items()):
                print(f"     holding a slot: {name} until {until}")
            return False

        keep_until = now + timedelta(hours=hours)
        s3.put_object(
            Bucket=bucket,
            Key=f"{RETENTION_S3_PREFIX}/{stack_name}.json",
            Body=json.dumps(
                {
                    "stack_name": stack_name,
                    "keep_until": keep_until.isoformat(),
                    "build_id": os.environ.get("CODEBUILD_BUILD_ID", ""),
                    "retained_at": now.isoformat(),
                },
                indent=2,
            ).encode(),
            ContentType="application/json",
        )
        print(
            f"🔒 RETAINED for inspection: {stack_name}\n"
            f"     reaped after: {keep_until.isoformat()} ({hours:g}h)\n"
            f"     delete sooner with: idp-cli delete --stack-name {stack_name} "
            "--force --empty-buckets --force-delete-all --wait\n"
            f"     then: aws s3 rm s3://{bucket}/{RETENTION_S3_PREFIX}/{stack_name}.json"
        )
        return True
    except Exception as e:  # noqa: BLE001
        print(f"⚠️  Could not record retention for {stack_name}: {e}")
        return False


def _keep_until_in_future(keep_until, now):
    """Whether a marker's `keep_until` is a parseable instant still ahead of now.

    An unparseable or empty value reads as expired. That direction is
    deliberate: a marker that cannot be understood would otherwise protect its
    stack indefinitely, which is precisely the leak the reaper exists to stop.
    """
    if not keep_until:
        return False
    try:
        parsed = datetime.fromisoformat(str(keep_until).replace("Z", "+00:00"))
    except ValueError:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed > now


def _expired_retention_markers(bucket, now):
    """Return the three answers a retention marker can give, not two.

    `({stack_name: until} still protected, [expired], {name: why unreadable})`.

    The third is separate because it is a different claim: an expired marker
    says the run's own deadline has passed, which positively licenses reaping
    even a stack younger than the age gate, while a marker whose read did not
    answer says nothing at all — see `_retention_markers` for the split. Folding
    the third into the second is what let one failed GetObject reap a stack a
    failed run asked to keep (#1445).
    """
    s3 = boto3.client("s3", config=_THROTTLE_RETRY_CONFIG)
    readable, unreadable = _retention_markers(s3, bucket)
    protected, expired = {}, []
    for name, until in readable.items():
        if _keep_until_in_future(until, now):
            protected[name] = until
        else:
            expired.append(name)
    return protected, expired, unreadable


def _drop_retention_marker(bucket, stack_name):
    """Delete a retention marker once its stack has been reaped."""
    try:
        boto3.client("s3", config=_THROTTLE_RETRY_CONFIG).delete_object(
            Bucket=bucket, Key=f"{RETENTION_S3_PREFIX}/{stack_name}.json"
        )
    except Exception as e:  # noqa: BLE001
        print(f"  ⚠️ could not delete retention marker for {stack_name}: {e}")


# How long an evidence bundle is kept. Long enough that a failure found on a
# Monday is still diagnosable the following week, which is the window that
# matters for a nightly run nobody reads until the next working day.
DIAGNOSTICS_RETENTION_SECONDS = 30 * 24 * 3600  # 30d


def cleanup_stale_ci_diagnostics():
    """Expire evidence bundles older than DIAGNOSTICS_RETENTION_SECONDS.

    Pruned here rather than by an S3 lifecycle rule because the bucket these
    live in is not created by this repository's templates -- it is referenced by
    name (`BucketNamePrefix`) and also holds the published templates and the
    pipeline's source archive. A lifecycle rule would therefore have to be
    applied by hand outside the tree, which is the kind of configuration that
    silently stops matching the code that depends on it. A startup reaper is the
    pattern the rest of this script already uses, and it is in version control.

    ONE enumeration, `list_objects_v2` over the diagnostics prefix. Returns the
    Step 0 sweep outcome described at STARTUP_SWEEPS: an empty list only if the
    listing answered and every object under the prefix was considered. Never
    raises. Of the six sweeps this is the one whose finding does NOT fail the
    run — see its `why` in STARTUP_SWEEPS.

    The window fails CLOSED and its skip is reported in its own counter, the
    same way as the age gates above: an object whose `LastModified` the
    listing did not carry has an age that cannot be established, which is not
    the same claim as being past the retention window (#1445).

    An object that would not delete stays best effort and is NOT a finding.
    """
    bucket = _diagnostics_bucket()
    if not bucket:
        # No bucket is named, so there is nothing to enumerate and no claim to
        # make in either direction. `None`, not `[]`: this sweep did not run, and
        # "did not run" reading as "ran and found nothing" is the conflation this
        # return value exists to remove.
        return None
    print("🧹 Expiring old CI diagnostics bundles...")

    # Enumeration and selection in one block, for the same reason as the stack
    # sweeps: the listing is paginated, so a page that never arrives and a page
    # never asked for leave the same objects unconsidered.
    try:
        s3 = boto3.client("s3", config=_THROTTLE_RETRY_CONFIG)
        now = datetime.now(tz=timezone.utc)
        stale = []
        age_unestablishable = []
        paginator = s3.get_paginator("list_objects_v2")
        for page in paginator.paginate(
            Bucket=bucket, Prefix=f"{DIAGNOSTICS_S3_PREFIX}/"
        ):
            for obj in page.get("Contents", []):
                age = _listing_age_seconds(obj.get("LastModified"), now)
                if age is None:
                    # Already the closed direction before #1445 — an object with
                    # no usable `LastModified` was never selected — but silently,
                    # and a naive one abandoned the whole sweep. Through the
                    # shared helper it is one skipped object, in the same counter
                    # the other gates use.
                    age_unestablishable.append(obj["Key"])
                elif age > DIAGNOSTICS_RETENTION_SECONDS:
                    stale.append(obj["Key"])
    except Exception as e:  # noqa: BLE001
        return _sweep_finding(
            "did not get through the diagnostics prefix, so an unknown number of "
            f"evidence bundles past their retention window were never expired: {e}"
        )

    try:
        _report_age_unestablishable(
            age_unestablishable,
            "the retention window cannot be applied, and this path deletes the "
            "evidence bundle",
        )
        if not stale:
            print("✅ No expired diagnostics bundles")
            return []
        deleted = 0
        for key in stale:
            try:
                s3.delete_object(Bucket=bucket, Key=key)
                deleted += 1
            except Exception as e:  # noqa: BLE001
                print(f"  ⚠️ could not delete {key}: {e}")
        print(f"✅ Expired {deleted}/{len(stale)} diagnostics object(s)")
        return []
    except Exception as e:  # noqa: BLE001
        # Not a per-object delete failure — those are caught in the loop above.
        return _sweep_finding(
            "the diagnostics expiry gave out part-way through the objects it "
            f"listed, so an unknown number were never expired: {e}"
        )


def cleanup_stale_lambda_enis():
    """Delete the Lambda network interfaces earlier runs recorded, once detached.

    A run's teardown records, under LAMBDA_ENI_RECORD_S3_PREFIX, each interface
    of its own functions that Lambda had not released when the teardown's wait
    ended (record_lambda_enis_for_later). Nothing is selected by a name: each
    interface is looked up by the id its run recorded, and deleted only while
    its description is still the one recorded, a Lambda ENI description naming
    that run's function, and its status is ``available``. One still attached is
    left for the next run. A record is deleted once none of its interfaces is
    left, so a record standing means interfaces standing.

    ONE enumeration, `list_objects_v2` over the record prefix. Returns the Step 0
    sweep outcome described at STARTUP_SWEEPS: an empty list only if the listing
    answered and every record was considered; None when no bucket is named. An
    interface or record that could not be read or deleted is best effort and NOT
    a finding. Never raises.
    """
    bucket = _diagnostics_bucket()
    if not bucket:
        return None
    print("🧹 Deleting Lambda ENIs earlier runs recorded as still being released...")
    try:
        s3 = boto3.client("s3", config=_THROTTLE_RETRY_CONFIG)
        keys = []
        paginator = s3.get_paginator("list_objects_v2")
        for page in paginator.paginate(
            Bucket=bucket, Prefix=f"{LAMBDA_ENI_RECORD_S3_PREFIX}/"
        ):
            keys += [obj["Key"] for obj in page.get("Contents", [])]
    except Exception as e:  # noqa: BLE001
        return _sweep_finding(
            "did not get through the Lambda ENI records, so an unknown number of "
            f"detached interfaces earlier runs recorded were never deleted: {e}"
        )
    if not keys:
        print("✅ No Lambda ENIs recorded by an earlier run")
        return []
    try:
        for key in sorted(keys):
            _sweep_recorded_lambda_enis(s3, bucket, key)
        return []
    except Exception as e:  # noqa: BLE001
        # Not a per-record failure: those are handled inside the helper.
        return _sweep_finding(
            "the Lambda ENI sweep gave out part-way through the records it "
            f"listed, so an unknown number were never considered: {e}"
        )


def _sweep_recorded_lambda_enis(s3, bucket, key):
    """One record of cleanup_stale_lambda_enis. Best effort; prints its outcome."""
    try:
        record = json.loads(s3.get_object(Bucket=bucket, Key=key)["Body"].read())
        stack_name = str(record["stack_name"])
        enis = list(record["enis"])
        ec2 = boto3.client(
            "ec2",
            region_name=str(record.get("region") or ci_region()),
            config=_THROTTLE_RETRY_CONFIG,
        )
    except Exception as e:  # noqa: BLE001
        print(f"  ⚠️ Lambda ENI record {key} not read, kept: {e}")
        return
    standing = []
    for eni in enis:
        eni_id = str(eni.get("id") or "")
        try:
            found = ec2.describe_network_interfaces(NetworkInterfaceIds=[eni_id])[
                "NetworkInterfaces"
            ]
        except Exception as e:  # noqa: BLE001
            if "InvalidNetworkInterfaceID.NotFound" in str(e):
                continue
            print(f"  ⚠️ [{stack_name}] Lambda ENI {eni_id} not read, kept: {e}")
            standing.append(eni_id)
            continue
        if not found:
            continue
        current = found[0]
        description = current.get("Description") or ""
        match = teardown_sweeps.LAMBDA_ENI_DESCRIPTION_RE.match(description)
        if (
            description != eni.get("description")
            or not match
            or not match.group("function").startswith(f"{stack_name}-")
        ):
            # An id is never reused, so this is not expected; it is still not an
            # interface this record can vouch for.
            print(
                f"  ⚠️ [{stack_name}] {eni_id} no longer carries the description "
                f"its run recorded ({description!r}); left alone"
            )
            standing.append(eni_id)
            continue
        if current.get("Status") != "available":
            print(
                f"  ⏳ [{stack_name}] Lambda ENI {eni_id} still "
                f"{current.get('Status')} ({current.get('InterfaceType')}), recorded "
                f"{record.get('recorded_at')}; kept for the next run"
            )
            standing.append(eni_id)
            continue
        try:
            ec2.delete_network_interface(NetworkInterfaceId=eni_id)
            print(f"  ✅ [{stack_name}] Deleted detached Lambda ENI {eni_id}")
        except Exception as e:  # noqa: BLE001
            if "InvalidNetworkInterfaceID.NotFound" in str(e):
                continue
            print(f"  ⚠️ [{stack_name}] Lambda ENI {eni_id} not deleted: {e}")
            standing.append(eni_id)
    if standing:
        return
    try:
        s3.delete_object(Bucket=bucket, Key=key)
        print(f"  ✅ [{stack_name}] every recorded Lambda ENI is gone; record removed")
    except Exception as e:  # noqa: BLE001
        print(f"  ⚠️ [{stack_name}] Lambda ENI record {key} not deleted: {e}")


# Reap idp- test stacks (main, -iam, and probe stacks) older than this. A CI
# run completes in well under 2h, so anything older is a leftover from a run
# whose own cleanup was interrupted (e.g. creds expired mid-teardown, which is
# how the ~600 orphaned IAM roles accumulated). Age-gated so a concurrently
# running pipeline's in-flight stacks are never touched.
IDP_STACK_STALE_AGE_SECONDS = 3 * 3600  # 3h


def _main_stack_state(cf, name: str):
    """``("gone", None)``, ``("exists", status)`` or ``("unknown", error)`` for
    the stack called ``name``, asked with describe_stacks rather than read from a
    listing: the reaper's own list_stacks filter omits DELETE_IN_PROGRESS (and
    several wedged states), which are exactly the states in which deleting the
    stack's -iam pre-stack strands it.

    Only an answer :func:`_is_stack_gone` accepts counts as gone; any other
    failure, a throttle or a denial included, establishes nothing, so the caller
    keeps the service role.
    """
    try:
        stacks = cf.describe_stacks(StackName=name).get("Stacks", [])
    except Exception as e:  # noqa: BLE001
        return ("gone", None) if _is_stack_gone(e) else ("unknown", str(e))
    live = [st.get("StackStatus", "") for st in stacks]
    live = [x for x in live if x != "DELETE_COMPLETE"]
    return ("exists", live[0]) if live else ("gone", None)


def _main_stack_converges(status: str) -> bool:
    """Whether a main stack in ``status`` resolves without a person.

    A *_IN_PROGRESS stack is still deploying or deleting. A *_COMPLETE one is
    in the listing: inside the age gate, a later run's age gate deletes it; with
    an age that could not be established, it is reported on its own line by the
    age gate instead. Neither warrants a warning here. REVIEW_IN_PROGRESS (a change set nobody executes) and every
    *_FAILED state stay where they are, so those are reported.
    """
    if status == "REVIEW_IN_PROGRESS" or status.endswith("_FAILED"):
        return False
    return status.endswith("_IN_PROGRESS") or status.endswith("_COMPLETE")


def cleanup_stale_idp_stacks(terraform_runs=None, abandoned: list | None = None):
    """Reap OLD leftover idp- test stacks so their IAM roles don't leak (defense in depth).

    Terraform runs: ``terraform_runs`` is the set of runs whose Terraform state
    is still in the CI bucket (cleanup_stale_terraform_deployments fills it), and
    every stack of such a run is kept, because its `-iam` pre-stack holds the
    role the state can be destroyed with and its label stack is the record of
    what was created. A stale label stack with NO state left has its resource
    directory swept (_sweep_terraform_resource_directory) before it is deleted,
    and what that sweep could not delete is a finding. With ``terraform_runs``
    None (the state listing failed) every run with a Terraform label stack is
    kept, since whether its state survives is unknown.

    Every run's cleanup_stack/cleanup_iam_resources deletes its own stacks, but
    if that cleanup is interrupted (creds expire mid-teardown, job killed), the
    stack — and crucially its `-iam` helper stack holding the CFServiceRole +
    permissions boundary + per-run roles — is orphaned. Hundreds of these
    accumulated and exhausted the account's RolesPerAccount quota, failing every
    deploy. This startup reaper converges the account back to clean regardless
    of whether any individual run finished its own cleanup.

    Targets top-level stacks whose name carries a run prefix (idp-MMDD-HHMMSS,
    `_IDP_RUN_PREFIX_RE`, the name generate_stack_name() gives): main deploy
    stacks, their `-iam` stacks, and the -apigw/-waf/-apigwpriv/-jobsapi probe
    stacks + their -iam stacks. A stack whose name merely opens with `idp-` is
    not one this harness deployed and is never a candidate. A
    `-iam` stack is deleted only once its main stack no longer exists, asked with
    describe_stacks: the main stack deletes through the CFServiceRole the `-iam`
    stack holds, and deleting both in one pass stranded the main stack
    DELETE_FAILED with no role to retry through. Until then the `-iam` stack is
    deferred to a later run. A main stack in any *_IN_PROGRESS state is
    waited for quietly. One that waiting will not resolve (a terminal state, or
    DELETE_FAILED before this run's retry), or whose existence could not be
    established, is reported with a warning and a count, and appended to
    ``abandoned`` for the run's summary; neither is a sweep finding, since every
    stack was considered. Keeping the `-iam` stack also keeps the run's prefix
    live for cleanup_stale_idp_roles/_policies, which is what spares the
    CFServiceRole and boundary policy the retry deletes through.
    Age-gated (IDP_STACK_STALE_AGE_SECONDS) so a concurrent pipeline's in-flight
    run is never deleted. Never raises. Skips *-apigw-vpc (owned
    by cleanup_stale_apigw_test_vpcs), the persistent pipeline stack, and each
    SWEEP_EXEMPT_STACK_NAMES stack and its `-iam` pre-stack, whose names carry
    no run prefix, so the run-prefix requirement already passes them over; the
    set is asked first as a second line behind it. Only those two names
    (`_is_exempt_stack_or_pre_stack`) are counted as long-lived; any other
    top-level stack named for that stack carries no run prefix either and is
    counted as not named for a test run. This sweep and the bucket sweep are
    the only Step 0 sweeps that read that set.

    ONE enumeration of targets, `list_stacks`. Returns the Step 0 sweep outcome
    described at STARTUP_SWEEPS: an empty list only if the listing answered and
    every top-level idp- stack in it was considered.

    The retention-marker read is NOT part of that claim and keeps its own
    handler. Its failure does not leave a stack unconsidered — the sweep still
    enumerates and reaps — it narrows the PROTECTION the age gate is applied
    with, which is a different fact and already reported where it happens. A
    stack whose delete call fails stays best effort and is NOT a finding either.

    Retention markers are the one exception to the age gate, in both directions:
    a stack a failing run deliberately kept is skipped while its marker is in
    the future, and reaped as soon as the marker expires even if it is younger
    than the gate. Protection is matched on the RUN PREFIX, so a retained
    `idp-MMDD-HHMMSS` also protects its `-iam` stack -- without which the reaper
    would delete the service role and permissions boundary out from under the
    very stack being preserved, leaving something that can no longer be deleted
    cleanly.

    THREE answers from a marker, not two, and the third keeps the stack (#1445):
    a marker that cannot be PARSED expires, because one nobody can understand
    must not pin a retention slot forever, while a marker whose read did not
    ANSWER establishes nothing — that run's stacks are left in place and
    reported in their own counter, and the next run makes the same call again.
    The age gate fails closed on the same reasoning, in its own counter too: a
    stack whose `CreationTime` the listing did not carry has an age that cannot
    be established, which is not the same claim as being old enough to delete.
    Neither is a sweep finding: every stack the listing returned was considered,
    and ending a night's run red for a skipped item would make the row that
    reports a genuinely inert sweep worth less. A SWEEP_EXEMPT_STACK_NAMES stack
    and its `-iam` pre-stack are skipped ahead of the markers and the age gate
    both, so neither is ever in either counter: each is counted as not
    examined, whatever its `CreationTime` or a retention marker in its name says.
    That stack's nested stacks are passed over by the top-level filter first, as
    every nested stack is, so the count is of top-level stacks like every other
    count here.
    """
    print("🧹 Cleaning up stale idp- test stacks (IAM role leak guard)...")

    # Enumeration and selection in one block: `list_stacks` is paginated, so the
    # iteration IS the enumeration and a page that never arrives leaves the same
    # stacks unconsidered as a listing that was refused outright.
    try:
        cf = boto3.client("cloudformation", config=_THROTTLE_RETRY_CONFIG)
        now = datetime.now(tz=timezone.utc)
        stale, skipped_young = [], 0
        skipped_retained = 0
        skipped_long_lived = 0
        skipped_not_run = 0
        age_unestablishable = []
        #: {run_prefix: why} for a run whose marker read did not answer. Its own
        #: counter rather than folded into `skipped_retained`, because "retained
        #: on purpose" and "cannot tell whether it was retained" are different
        #: facts and only the second needs looking at.
        markers_unreadable = {}

        bucket = _diagnostics_bucket()
        protected, expired, unreadable = ({}, [], {})
        if bucket:
            try:
                protected, expired, unreadable = _expired_retention_markers(bucket, now)
            except Exception as e:  # noqa: BLE001
                # Failing to read markers must not stop the reaper, but it must
                # not silently un-protect a retained stack either: with no
                # markers read, the age gate alone decides, and a retained stack
                # older than the gate would be reaped. Say so.
                print(f"  ⚠️ could not read retention markers ({e}); age gate only")
        if protected:
            print(f"  ({len(protected)} stack(s) retained for inspection:)")
            for name, until in sorted(protected.items()):
                print(f"     {name} until {until}")

        paginator = cf.get_paginator("list_stacks")
        summaries = [
            summary
            for page in paginator.paginate(
                StackStatusFilter=[
                    "CREATE_COMPLETE",
                    "CREATE_FAILED",
                    "ROLLBACK_COMPLETE",
                    "ROLLBACK_FAILED",
                    "DELETE_FAILED",
                    "UPDATE_COMPLETE",
                    "UPDATE_ROLLBACK_COMPLETE",
                ]
            )
            for summary in page.get("StackSummaries", [])
        ]
        listed_status = {
            summary.get("StackName", ""): summary.get("StackStatus", "")
            for summary in summaries
        }
        # Terraform label stacks, by the marker in their description. Listed
        # first so a run's `-iam` pre-stack can be kept with its label.
        labels = {
            summary.get("StackName", "")
            for summary in summaries
            if _TERRAFORM_LABEL_MARKER in (summary.get("TemplateDescription") or "")
        }
        kept_terraform_runs = set(terraform_runs or ())
        if terraform_runs is None:
            # A label with no run prefix is never selected below, so only a
            # run's label has a run to keep.
            for label in labels:
                label_run = _run_prefix_of(label)
                if label_run is not None:
                    kept_terraform_runs.add(label_run)
        skipped_terraform = 0
        directory_sweeps = []
        for s in summaries:
            name = s.get("StackName", "")
            # Only our timestamped test stacks (idp-MMDD-HHMMSS[...]). The
            # apigw-vpc reaper owns *-apigw-vpc; skip those here.
            if not name.startswith("idp-") or name.endswith("-apigw-vpc"):
                continue
            # Only reap TOP-LEVEL stacks: nested stacks (RootId set) are
            # deleted by their parent, and deleting a parent cascades.
            if s.get("RootId") or s.get("ParentId"):
                continue
            if _is_exempt_stack_or_pre_stack(name):
                skipped_long_lived += 1
                continue
            run_prefix = _run_prefix_of(name)
            if run_prefix is None:
                # Not a name this harness gives a stack (generate_stack_name), so
                # it is somebody else's, however it opens: never a candidate.
                skipped_not_run += 1
                continue
            if run_prefix in kept_terraform_runs:
                skipped_terraform += 1
                continue
            if run_prefix in protected:
                skipped_retained += 1
                continue
            # Before the age gate AND before the expiry override: the read
            # of this run's marker did not answer, so whether the run asked
            # for the stack to be kept is unknown. Keeping it costs a
            # retention slot until the next run re-reads the marker, which
            # is the same call and converges; reaping it destroys the
            # evidence a failed run deliberately preserved (#1445).
            if run_prefix in unreadable:
                markers_unreadable[run_prefix] = unreadable[run_prefix]
                continue
            age = _listing_age_seconds(s.get("CreationTime"), now)
            # An expired marker overrides the age gate: the run that wrote it
            # asked for the stack to be kept until a deadline that has now
            # passed, which is a stronger statement than "too young to be a
            # leak" and is the only thing that frees up a retention slot.
            if run_prefix in expired:
                stale.append(name)
            elif (
                age is not None
                and age >= IDP_STACK_STALE_AGE_SECONDS
                and (name in labels)
            ):
                stale.append(name)
                directory_sweeps.append(name)
            elif age is None:
                # Fails CLOSED, with its own counter: the listing carried no
                # usable `CreationTime`, so the age gate cannot be satisfied,
                # and this path deletes a run's stacks.
                age_unestablishable.append(name)
            elif age >= IDP_STACK_STALE_AGE_SECONDS:
                stale.append(name)
            else:
                skipped_young += 1
    except Exception as e:  # noqa: BLE001
        return _sweep_finding(
            "did not get through the account's CloudFormation stacks, so an "
            "unknown number of stale idp- stacks were never considered and none "
            f"was reaped — every one of them still holds its IAM roles: {e}"
        )

    try:
        if skipped_retained:
            print(f"  ({skipped_retained} retained idp- stack(s) skipped)")
        if skipped_young:
            print(f"  ({skipped_young} young idp- stack(s) skipped — may be in-flight)")
        if skipped_terraform:
            print(
                f"  ({skipped_terraform} stack(s) of Terraform runs with state still "
                "in the CI bucket kept for cleanup_stale_terraform_deployments)"
            )
        if skipped_long_lived:
            print(
                f"  ({skipped_long_lived} named for a long-lived stack, not examined)"
            )
        if skipped_not_run:
            print(
                f"  ({skipped_not_run} idp- stack(s) not named for a test run, "
                "not examined)"
            )
        for run_prefix, why in sorted(markers_unreadable.items()):
            print(
                f"  ⚠️ {run_prefix}: retention marker could not be read ({why}) "
                "— NOT reaped, since whether this run asked to keep its stacks "
                "is unknown; the next run re-reads the marker"
            )
        _report_age_unestablishable(
            age_unestablishable,
            "the age gate cannot be satisfied, and this path deletes a run's "
            "stacks and the IAM stack behind them",
        )
        if not stale:
            print("✅ No stale idp- test stacks to reap")
            # Still drop expired markers: a marker whose stack is already gone
            # has nothing to reap here, and leaving it would hold one of the
            # MAX_RETAINED_STACKS slots forever.
            if bucket:
                for name in expired:
                    _drop_retention_marker(bucket, name)
            return []

        # Main and probe stacks are deleted here; each -iam stack only once its
        # main stack is gone (see below).
        non_iam = [n for n in stale if not n.endswith("-iam")]
        iam_stacks = [n for n in stale if n.endswith("-iam")]
        # A Terraform label stack with no state behind it: sweep what its
        # resource directory names first, since deleting the label deletes the
        # last record of them.
        left_behind = []
        for name in directory_sweeps:
            try:
                left = _sweep_terraform_resource_directory(cf, name)
            except Exception as e:  # noqa: BLE001
                left = [f"resource directory not read: {e}"]
            if left:
                left_behind.append(f"{name}: {len(left)} left ({'; '.join(left[:5])})")
        # A running Glue crawler cannot be deleted (issue #2742): stop every
        # stale stack's crawlers first, all of them before one shared wait.
        _stop_stale_stacks_crawlers(cf, non_iam)
        issued = set()
        for name in non_iam:
            try:
                print(f"[{name}] reaping stale idp- stack...")
                cf.delete_stack(StackName=name)
                issued.add(name)
            except Exception as e:  # noqa: BLE001
                print(f"[{name}] ⚠️ delete failed: {e}")
        # A -iam stack holds the CFServiceRole its main stack deletes through.
        # delete_stack only STARTS a delete, so deleting the -iam stack in the
        # same pass removed the role while the main stack was still deleting;
        # the main delete then failed part-way ("security token ... invalid")
        # and every later night's retry failed too ("role ... cannot be
        # assumed"), leaving it DELETE_FAILED for good. So a -iam stack is
        # deleted only once its main stack no longer exists; until then the
        # role stays and the -iam stack is reaped on a later run.
        #
        # Waiting converges for a main stack in any *_IN_PROGRESS state (still
        # deleting, or a deploy still in flight). It does not for a terminal
        # state: the role is still kept, so a retry can work, and the pair is
        # printed as a warning with a count -- not returned as a sweep finding,
        # since the sweep did consider every stack. A main stack that was
        # DELETE_FAILED in this run's listing was just retried with its role
        # kept, and gets its own line.
        deferred_iam, stuck_mains, unestablished_mains = [], {}, {}
        retried_mains = []
        for name in iam_stacks:
            main = name[: -len("-iam")]
            state, detail = _main_stack_state(cf, main)
            if state != "gone":
                deferred_iam.append(name)
                if state == "unknown":
                    unestablished_mains[main] = detail
                elif main in issued and listed_status.get(main) == "DELETE_FAILED":
                    retried_mains.append(main)
                elif _main_stack_converges(str(detail)):
                    print(
                        f"[{name}] deferred: its main stack {main} is "
                        f"{detail}, and may need this stack's service role"
                    )
                else:
                    stuck_mains[main] = detail  # waiting won't do it
                continue
            try:
                print(f"[{name}] reaping stale idp- stack...")
                cf.delete_stack(StackName=name)
            except Exception as e:  # noqa: BLE001
                print(f"[{name}] ⚠️ delete failed: {e}")
        print(
            f"✅ Issued delete for {len(stale) - len(deferred_iam)} stale idp- "
            f"stack(s) ({len(non_iam)} main/probe + "
            f"{len(iam_stacks) - len(deferred_iam)} -iam)"
            + (
                f"; {len(deferred_iam)} -iam stack(s) deferred until their main "
                "stack is gone"
                if deferred_iam
                else ""
            )
        )

        # Drop the markers whose stacks were just reaped. A marker left behind
        # would hold one of the MAX_RETAINED_STACKS slots for a stack that no
        # longer exists, and enough of those would turn retention off for
        # everyone while appearing to be on.
        if bucket:
            for name in expired:
                _drop_retention_marker(bucket, name)
        # Reported, not returned: the sweep considered every stack, and ending
        # every build red until a person fixes a wedged stack would make this
        # row worth less as the report of a sweep that genuinely did not run.
        for main, status in sorted(stuck_mains.items()):
            print(
                f"  ⚠️ {main}-iam kept: its main stack {main} is {status}, which "
                "waiting will not resolve; its roles stay until that stack is "
                "deleted (read its events)"
            )
        for main in sorted(retried_mains):
            print(
                f"  ⚠️ {main}-iam kept: its main stack {main} was DELETE_FAILED "
                "and has been retried this run with its service role kept; if it "
                "fails again its roles stay until it is deleted (read its events)"
            )
        for main, why in sorted(unestablished_mains.items()):
            print(
                f"  ⚠️ {main}-iam kept: could not establish whether {main} still "
                f"exists ({why}); keeping the service role, re-checked next run"
            )
        if stuck_mains or retried_mains or unestablished_mains:
            print(
                f"  ({len(stuck_mains)} -iam stack(s) held by a wedged main stack, "
                f"{len(retried_mains)} by a retried failed delete, "
                f"{len(unestablished_mains)} by an unanswered existence check)"
            )
        # Not fatal, and a person still has to act: said again in the run's
        # summary, since a wedged pair pins a run's roles against RolesPerAccount.
        if abandoned is not None:
            abandoned.extend(
                f"{main}-iam kept: its main stack {main} is {status} "
                "(delete it, then the -iam stack goes on a later run)"
                for main, status in sorted(stuck_mains.items())
            )
            abandoned.extend(
                f"{main}-iam kept: its main stack {main} was DELETE_FAILED and a "
                "delete was retried this run; if this note recurs, the retry is "
                "failing too (read its events)"
                for main in sorted(retried_mains)
            )
            abandoned.extend(
                f"{main}-iam kept: could not establish whether {main} exists ({why})"
                for main, why in sorted(unestablished_mains.items())
            )
        if left_behind:
            return _sweep_finding(
                "deleted Terraform label stack(s) with no state left, and their "
                "resource directories named resources this sweep cannot delete, "
                "which now have no record: " + " | ".join(left_behind)
            )
        return []
    except Exception as e:  # noqa: BLE001
        # Not a per-stack delete failure — those are caught in the loop above.
        # This is the reaping pass itself giving out, leaving the stacks after
        # it unattempted.
        return _sweep_finding(
            "the idp- stack sweep gave out part-way through the stale stacks it "
            f"selected, so an unknown number were never attempted: {e}"
        )


# Reap idp- test buckets older than this. Same rationale as the stack reaper:
# a run's `idp-cli delete` deletes its buckets, but if interrupted (creds
# expire mid-teardown), buckets with content survive — CloudFormation skips
# non-empty buckets, so the stack reaper above can't remove them. Thousands can
# accumulate. Age-gated + protected against any prefix with a live stack so a
# concurrent pipeline's in-flight buckets are never touched.
IDP_BUCKET_STALE_AGE_SECONDS = 6 * 3600  # 6h

# idp- run-prefix: "idp-MMDD-HHMMSS", the name generate_stack_name() gives every
# stack this harness deploys (a probe or transform test appends "-<suffix>"). A
# bucket name is "idp-MMDD-HHMMSS[-suffix]-<role>bucket-<rand>"; we group by
# this prefix so a bucket is protected iff its RUN still has any CloudFormation
# stack. It is also what makes a name the harness's to reap at all: every Step 0
# sweep that selects by name reaps only a name carrying this prefix, so a name
# that merely opens with "idp-" (the publish artifacts bucket, a custom-config
# staging bucket, another team's stack) is never a candidate. The digits may not
# run on, so a longer number after "idp-" is not read as a run.
_IDP_RUN_PREFIX_RE = re.compile(r"^(idp-\d{4}-\d{6})(?!\d)")

#: Name prefixes of the S3 buckets idp-cli and idp-feature-cli create and keep
#: across runs: the default publish artifacts bucket
#: (`idp-accelerator-artifacts-<account>-<region>`, DEFAULT_ARTIFACTS_BUCKET_PREFIX
#: in idp_sdk/_core/s3_security.py and idp_feature_sdk/s3_owner.py) and the
#: bucket `idp-cli deploy --custom-config` stages a configuration in
#: (`idp-cli-config-<account>-<region>-<suffix>`, idp_sdk/_core/stack.py). Neither
#: carries a run prefix, so the bucket sweep would not select one anyway; it asks
#: this first as well, because deleting the artifacts bucket fails every
#: concurrent publish in the account.
CLI_BUCKET_NAME_PREFIXES = ("idp-accelerator-artifacts-", "idp-cli-config-")


def _is_cli_bucket(name: str) -> bool:
    """Whether `name` is a bucket idp-cli or idp-feature-cli keeps across runs."""
    return name.startswith(CLI_BUCKET_NAME_PREFIXES)


def _run_prefix_of(name: str):
    """The `idp-MMDD-HHMMSS` run prefix `name` opens with, or None."""
    match = _IDP_RUN_PREFIX_RE.match(name)
    return match.group(1) if match else None


def _live_idp_run_prefixes():
    """Run-prefixes (idp-MMDD-HHMMSS) that still have ANY CloudFormation stack.

    A bucket, role, policy or BDA resource whose run-prefix is in this set
    belongs to a run that isn't fully torn down (possibly in-flight), so it must
    NOT be reaped. Includes stacks in every non-terminal and terminal-but-present
    state: every `StackStatus` but `DELETE_COMPLETE`, a set
    `test_startup_sweep_outcomes.py` reads off botocore's own model, so a status
    CloudFormation adds later fails there rather than reading as gone here.

    Raises if any page of the listing cannot be read, rather than returning the
    prefixes read so far. Every caller reaps what is NOT in the set, so a partial
    set would read each run on an unread page as over, on a path that deletes.

    The stacks are listed in every region in CI_INFRA_REGIONS, and the build's own
    region if it is not one of them. IAM roles and policies are global, so a
    region run's sweep that listed only its own region would read every
    us-east-1 run, a retained failed stack included, as over and reap its IAM;
    and the nightly would do the same to a region run's.
    """
    prefixes = set()
    for region in _live_run_regions():
        prefixes |= _live_idp_run_prefixes_in(region)
    return prefixes


def _live_run_regions() -> list[str]:
    """CI_INFRA_REGIONS, plus the build's own region if it is not one of them."""
    regions: list[str] = list(CI_INFRA_REGIONS)
    own = ci_region()
    if own not in regions:
        regions.append(own)
    return regions


def _live_idp_run_prefixes_in(region: str) -> set:
    """The run-prefixes with a stack in `region`; raises on an unread page."""
    prefixes = set()
    cf = boto3.client(
        "cloudformation", region_name=region, config=_THROTTLE_RETRY_CONFIG
    )
    paginator = cf.get_paginator("list_stacks")
    # All statuses EXCEPT DELETE_COMPLETE (a completed delete means the stack is
    # gone, so its buckets — if any survived — are fair game).
    statuses = [
        "CREATE_IN_PROGRESS",
        "CREATE_FAILED",
        "CREATE_COMPLETE",
        "ROLLBACK_IN_PROGRESS",
        "ROLLBACK_FAILED",
        "ROLLBACK_COMPLETE",
        "DELETE_IN_PROGRESS",
        "DELETE_FAILED",
        "UPDATE_IN_PROGRESS",
        "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS",
        "UPDATE_COMPLETE",
        "UPDATE_FAILED",
        "UPDATE_ROLLBACK_IN_PROGRESS",
        "UPDATE_ROLLBACK_FAILED",
        "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS",
        "UPDATE_ROLLBACK_COMPLETE",
        "REVIEW_IN_PROGRESS",
        "IMPORT_IN_PROGRESS",
        "IMPORT_COMPLETE",
        "IMPORT_ROLLBACK_IN_PROGRESS",
        "IMPORT_ROLLBACK_FAILED",
        "IMPORT_ROLLBACK_COMPLETE",
    ]
    for page in paginator.paginate(StackStatusFilter=statuses):
        for s in page.get("StackSummaries", []):
            name = s.get("StackName", "")
            m = _IDP_RUN_PREFIX_RE.match(name)
            if m:
                prefixes.add(m.group(1))
    return prefixes


def cleanup_stale_idp_buckets():
    """Reap OLD leftover idp- test S3 buckets whose run is fully torn down.

    Companion to cleanup_stale_idp_stacks: buckets leak independently of stacks
    because CloudFormation cannot delete a non-empty bucket, so an interrupted
    `idp-cli delete` leaves the bucket behind even after the stack is gone.
    Thousands accumulated this way. This converges them back regardless.

    Safety: only a bucket whose name carries a run prefix (idp-MMDD-HHMMSS,
    `_IDP_RUN_PREFIX_RE`) is a candidate, as in the IAM-role, IAM-policy, KMS
    and BDA sweeps. It used to take any old `idp-` bucket no live run owned,
    and so deleted the CI account's publish artifacts bucket
    (`idp-accelerator-artifacts-<account>-<region>`) under a concurrent
    publish. A bucket idp-cli or idp-feature-cli keeps across runs
    (CLI_BUCKET_NAME_PREFIXES) is set aside first, and a bucket named for a
    SWEEP_EXEMPT_STACK_NAMES stack next; neither name carries a run prefix, so
    both checks are a second line behind the first, kept so that a change to
    the run-prefix pattern cannot reach those buckets on its own.
    A run bucket is deleted only if BOTH
      * its run-prefix has NO surviving CloudFormation stack
        (so no in-flight/partly-deployed run owns it), AND
      * its age is KNOWN and exceeds IDP_BUCKET_STALE_AGE_SECONDS (a backstop
        for a brand-new bucket whose stack hasn't registered yet).

    Both fail CLOSED, the age one included (#1445): a bucket whose
    `CreationDate` the listing did not carry has an age that cannot be
    established, which is not the same claim as being old enough to delete, and
    this path empties the bucket before deleting it. It is reported in its own
    counter rather than folded into the too-young one, because "younger than the
    gate" and "age unknown" are different facts and only the second needs
    looking at. A bucket of a SWEEP_EXEMPT_STACK_NAMES stack is set aside before
    either is asked, so it is counted as not examined, whatever its
    `CreationDate` says, and is never in that counter.

    Returns a list of finding strings; an EMPTY list means the sweep demonstrably
    ran — it enumerated the account and considered every `idp-` bucket in it.
    "Nothing to reap" is an empty list; "could not look" is not. The caller folds
    a non-empty list into the run verdict (see main), because the harm here is
    cumulative and invisible: a sweep that cannot enumerate its targets reaps
    nothing every night, and a warning on an otherwise-green run is what let it
    go unnoticed for months (#1391).

    Best effort — **never raises**, and that contract is deliberate rather than
    inherited. This is Step 0: raising here would abandon the deploy, the test
    suite and the teardown before any of them ran, trading a leak that converges
    on the next run for a lost night's signal on the first S3 throttle. The
    failure is made visible in the verdict instead of in control flow.

    Two kinds of failure, which used to share one `except` and must not:
      * **Enumeration** — `_live_idp_run_prefixes` or `list_buckets`. Zero
        targets were considered, so nothing about the account was established.
        A finding.
      * **One bucket's delete** — legitimately best effort. One stuck bucket
        (BucketNotEmpty, a replication hold) must not fail a deploy, the loop
        names it, and the next run tries again. NOT a finding.
    """
    print("🧹 Cleaning up stale idp- test buckets (S3 leak guard)...")

    # Enumeration, in its own block: everything below is about buckets this
    # listing returned, so a failure here means there is no sweep to report on.
    # _THROTTLE_RETRY_CONFIG (adaptive, 10 attempts) rides out the transient
    # SlowDown/Throttling class before it can reach the handler, so what lands
    # here is a durable condition — a denied call, expired credentials, a region
    # or account the role cannot read — not a momentary one.
    try:
        s3 = boto3.client("s3", config=_THROTTLE_RETRY_CONFIG)
        s3r = boto3.resource("s3", config=_THROTTLE_RETRY_CONFIG)
        now = datetime.now(tz=timezone.utc)
        protected = _live_idp_run_prefixes()
        listed = s3.list_buckets().get("Buckets", [])
    except Exception as e:  # noqa: BLE001
        return _sweep_finding(
            "could not enumerate the account's buckets, so 0 of an unknown "
            "number of stale idp- buckets were considered and none was "
            f"reaped: {e}"
        )

    try:
        stale, skipped_protected, skipped_young = [], 0, 0
        skipped_long_lived = 0
        not_run_buckets = 0
        age_unestablishable = []
        for b in listed:
            name = b.get("Name", "")
            if not name.startswith("idp-"):
                continue
            if _is_cli_bucket(name):
                not_run_buckets += 1
                continue
            if _named_for_exempt_stack(name):
                skipped_long_lived += 1
                continue
            run = _run_prefix_of(name)
            if run is None:
                # Not a name this harness gives a bucket, so nothing ties it to a
                # run whose end could be established: never a candidate.
                not_run_buckets += 1
                continue
            if run in protected:
                skipped_protected += 1
                continue
            age = _listing_age_seconds(b.get("CreationDate"), now)
            if age is None:
                # Fails CLOSED, like the live-stack guard above it: with no age
                # the gate cannot be satisfied, and this path empties a bucket
                # before deleting it, so being wrong destroys its contents.
                age_unestablishable.append(name)
                continue
            if age < IDP_BUCKET_STALE_AGE_SECONDS:
                skipped_young += 1
                continue
            stale.append(name)

        if skipped_protected or skipped_young:
            print(
                f"  ({skipped_protected} protected by a live stack, "
                f"{skipped_young} younger than the age gate — skipped)"
            )
        if skipped_long_lived:
            print(
                f"  ({skipped_long_lived} named for a long-lived stack, not examined)"
            )
        if not_run_buckets:
            print(
                f"  ({not_run_buckets} idp- bucket(s) not named for a test run, "
                "not examined)"
            )
        _report_age_unestablishable(
            age_unestablishable,
            "the age gate cannot be satisfied, and this path empties the bucket "
            "before deleting it",
        )
        if not stale:
            print("✅ No stale idp- test buckets to reap")
            return []

        deleted = 0
        for name in stale:
            try:
                # Empty first — versions, delete markers, and objects — then
                # delete the (now empty) bucket. Per-bucket on purpose: this is
                # the best-effort half, so one failure costs one bucket and the
                # next run takes it.
                s3r.Bucket(name).object_versions.delete()
                s3.delete_bucket(Bucket=name)
                deleted += 1
            except Exception as e:  # noqa: BLE001
                print(f"[{name}] ⚠️ bucket delete failed: {e}")
        print(f"✅ Reaped {deleted}/{len(stale)} stale idp- test bucket(s)")
        return []
    except Exception as e:  # noqa: BLE001
        # Not a per-bucket delete failure — those are caught in the loop above
        # and never arrive here. This is the selection or iteration itself
        # giving out part-way, which leaves the buckets after it unconsidered.
        # Partial is not clean, so it is a finding for the same reason
        # enumeration is. An undateable `CreationDate` used to arrive here as a
        # TypeError and cost the whole sweep; `_listing_age_seconds` answers
        # None for it instead, so that shape is now one skipped bucket.
        return _sweep_finding(
            "the sweep gave out part-way through the buckets it listed, so an "
            f"unknown number were never considered: {e}"
        )


# Reap orphaned idp- run-scoped IAM managed policies older than this. Same
# rationale as the stack and bucket reapers, with one difference that makes it
# load-bearing: a managed policy is NOT owned by any stack once its run is torn
# down, so the stack reaper cannot reach it, and managed policies are a
# per-account quota — the eventual failure lands on an unrelated deploy.
IDP_POLICY_STALE_AGE_SECONDS = 6 * 3600  # 6h


def _policy_age_seconds(policy, now):
    """Age of a `list_policies` entry in seconds, or None if not establishable.

    The field name is the only thing specific to policies here; the three ways
    an age can fail to be establishable, and the rule that None means "the age
    gate cannot be satisfied" rather than "old enough", are shared with the
    other three gates in `_listing_age_seconds`.
    """
    return _listing_age_seconds(policy.get("CreateDate"), now)


def cleanup_stale_idp_policies():
    """Reap orphaned `idp-MMDD-HHMMSS*` IAM managed policies whose run is gone.

    Two names leak here. `<stack>-PermissionsBoundary` is created outside
    CloudFormation by create_iam_resources, so nothing removes it implicitly;
    `<stack>-iam-PassRolePolicy` belongs to the pre-stack and survives a
    pre-stack delete that did not complete. Either one outliving its run is
    permanent: no stack owns it, so cleanup_stale_idp_stacks cannot see it.

    A SWEEP_EXEMPT_STACK_NAMES stack's policies are kept by the first condition
    below alone, so this sweep does not read that set: `idp-ux-nightly`'s
    boundary and its pre-stack's PassRole policy carry no run prefix, and
    neither does any name that opens with a member's, which
    `test_startup_sweep_outcomes.py` computes for every member and measures on
    this sweep with no run live.

    Safety — a policy is deleted only if ALL of:
      * its name carries a run prefix (idp-MMDD-HHMMSS), which is also what
        excludes SHARED_BOUNDARY_POLICY_NAME: the shared probe boundary is named
        for no run, so it can never match and concurrent probes keep sharing it,
      * that run has NO surviving CloudFormation stack — so an in-flight run, and
        a stack deliberately retained for inspection, are both untouchable, and
      * its age is KNOWN and exceeds IDP_POLICY_STALE_AGE_SECONDS, a backstop for
        the window between creating the boundary and the stack that will protect
        it.

    Every one of those three fails CLOSED, the age one included: a policy whose
    `CreateDate` the listing did not carry has an age that cannot be
    established, which is not the same claim as being old enough to delete, and
    this is the one path here that issues `delete_policy` against a shared CI
    account. It is reported in its own counter rather than folded into the
    too-young one, because "younger than the gate" and "age unknown" are
    different facts and only the second needs looking at. The distinction is the
    same one verify_iam_resources_gone draws between a finding and an
    `UNVERIFIED:` — an API answer that cannot establish something is not
    evidence for it.

    Convergent rather than immediate: the stack reaper above only *issues* its
    deletes, and keeps a run's `-iam` stack until its main stack is gone, so a
    run reaped this minute still has stacks and is skipped here for a further
    run after that. Never raises.

    TWO enumerations — `_live_idp_run_prefixes` (ListStacks) and `list_policies`
    — and the first runs before the second because without the protected-prefix
    set there is no safe selection to make, so either failing is the same claim:
    nothing was considered. Returns the Step 0 sweep outcome described at
    STARTUP_SWEEPS, an empty list only if both answered and every run-prefixed
    local policy was considered.

    A policy that would not delete stays best effort and is NOT a finding — it is
    named loudly below and the next run takes it.
    """
    print("🧹 Cleaning up orphaned idp- IAM managed policies (quota leak guard)...")

    # Enumeration and selection in one block: `list_policies` is paginated, so
    # the iteration IS the enumeration, and `_live_idp_run_prefixes` failing
    # removes the protection selection depends on rather than merely a listing.
    try:
        iam = boto3.client("iam", config=_THROTTLE_RETRY_CONFIG)
        now = datetime.now(tz=timezone.utc)
        protected = _live_idp_run_prefixes()

        stale, skipped_protected, skipped_young = [], 0, 0
        # Not spelled with a word from exemption_discovery.NAME_VOCABULARY (an
        # earlier `unknown_age` was discovered through `KNOWN_`), because this
        # is not a gate carve-out and no registry entry could say anything
        # useful about it: the members are whatever the live listing failed to
        # date, so there is no authored judgement to write and no ratchet that
        # could test one.
        age_unestablishable = []
        paginator = iam.get_paginator("list_policies")
        for page in paginator.paginate(Scope="Local"):
            for policy in page.get("Policies", []):
                name = policy.get("PolicyName", "")
                match = _IDP_RUN_PREFIX_RE.match(name)
                if not match:
                    continue
                if match.group(1) in protected:
                    skipped_protected += 1
                    continue
                age = _policy_age_seconds(policy, now)
                if age is None:
                    # Age not establishable, so the age gate cannot be satisfied.
                    # Named rather than counted: this should not happen, and a
                    # silent skip would leave a policy accumulating against the
                    # quota with nothing saying which one.
                    age_unestablishable.append(name)
                    continue
                if age < IDP_POLICY_STALE_AGE_SECONDS:
                    skipped_young += 1
                    continue
                stale.append((name, policy.get("Arn", "")))
    except Exception as e:  # noqa: BLE001
        return _sweep_finding(
            "could not enumerate the account's local IAM managed policies (or "
            "the live stacks that protect them), so 0 of an unknown number of "
            "orphaned idp- policies were considered and none was deleted — each "
            f"one is permanent, since no stack owns it: {e}"
        )

    try:
        if skipped_protected or skipped_young:
            print(
                f"  ({skipped_protected} protected by a live stack, "
                f"{skipped_young} younger than the age gate — skipped)"
            )
        _report_age_unestablishable(
            age_unestablishable,
            "the age gate cannot be satisfied, and this path deletes",
        )
        if not stale:
            print("✅ No orphaned idp- IAM managed policies to reap")
            return []

        deleted = 0
        for name, arn in sorted(stale):
            gone, detail = _delete_managed_policy(iam, arn)
            if gone:
                deleted += 1
            else:
                # Loud, because this is the path on which the quota keeps
                # filling: the policy is still there and nothing else will take
                # it until whatever holds it is gone.
                print(f"[{name}] ⚠️ managed policy NOT deleted — {detail}")
        print(f"✅ Reaped {deleted}/{len(stale)} orphaned idp- IAM managed policy/ies")
        return []
    except Exception as e:  # noqa: BLE001
        # Not a per-policy delete failure — `_delete_managed_policy` reports
        # those through its `(gone, detail)` pair and the loop names them. This
        # is the reaping pass itself giving out.
        return _sweep_finding(
            "the orphaned idp- IAM policy sweep gave out part-way through the "
            f"policies it selected, so an unknown number were never deleted: {e}"
        )


IDP_ROLE_STALE_AGE_SECONDS = 6 * 3600  # 6h, matching the policy gate

#: Roles deleted per run by `cleanup_stale_idp_roles`. Bounded because the
#: backlog this reaper was written against was 2,019 roles and clearing one costs
#: ~6 IAM calls, so an unbounded first pass would spend ~12,000 mutating calls
#: against a throttled API before the deploy it precedes had started. The sweep is
#: convergent, not immediate: each run takes a bite and reports what remains, so
#: the backlog drains over successive runs with no run paying for all of it.
IDP_MAX_ROLE_REAPS = int(os.environ.get("IDP_MAX_ROLE_REAPS", "200"))


def cleanup_stale_idp_roles():
    """Reap `idp-MMDD-HHMMSS*` IAM roles whose run has no CloudFormation stack left.

    These are not teardown failures. `nested/bedrockkb/template.yaml` declares
    two roles `DeletionPolicy: Retain` so that deleting the stack does not
    require the deployer's `iam:DeleteRole` (issue #315) — correct for a
    customer, and it means CloudFormation leaves them behind by design on every
    single run. Nothing in the account owns them afterwards, so no stack sweep
    can see them, exactly as for the orphaned policies above.

    Two quotas, and the second is why this is fatal rather than tidy:

      * **RolesPerAccount (5,000).** 2,019 leaked `idp-` roles across 452 run
        prefixes were standing when this was written, oldest 2026-04-20, growing
        ~6/run. Role exhaustion fails EVERY deploy in the account, not just this
        harness's.
      * **PoliciesPerAccount.** A retained role NAMES its run's
        `<stack>-PermissionsBoundary` as its boundary, and `DeletePolicy` refuses
        while any role does, so each retained role also pins a managed policy
        permanently. That is why 582 of those were standing with
        `AttachmentCount: 0` and `cleanup_stale_idp_policies` reported
        `Reaped 0/578`: it was selecting them correctly and IAM was refusing
        every delete. Reaping roles here is what lets that sweep work at all,
        so the two run in this order.

    A SWEEP_EXEMPT_STACK_NAMES stack's roles are kept by the first condition
    below alone, so this sweep does not read that set. That stack's roles, its
    `-iam` pre-stack's service role (`idp-ux-nightly-iam-CFServiceRole`) and,
    where it deploys a bastion host, that host's role, named
    `idp-ux-nightlyBastionHost-Role` with no separator, carry no run prefix,
    and neither does any name that opens with a member's, which
    `test_startup_sweep_outcomes.py` computes for every member and measures on
    this sweep with no run live. That premise is what keeps them on a path whose
    `role/idp-*` grant reaches every one of them.

    Safety — a role is deleted only if ALL of:
      * its name carries a run prefix (idp-MMDD-HHMMSS), which is also the bound
        on this role's own `iam:*` grant (`role/idp-*`),
      * that run has NO surviving CloudFormation stack — so an in-flight run, and
        a stack deliberately retained for inspection, are both untouchable, and
      * its age is KNOWN and exceeds IDP_ROLE_STALE_AGE_SECONDS.

    Every one of those fails CLOSED, the age one included, on the same reasoning
    `cleanup_stale_idp_policies` sets out: an age that cannot be established is
    not the same claim as being old enough to delete.

    Never raises. A role that would not delete is named and left for the next
    run; the ENUMERATIONS failing is a finding, because then nothing was
    considered.
    """
    print("🧹 Cleaning up leaked idp- IAM roles (role quota leak guard)...")

    try:
        iam = boto3.client("iam", config=_THROTTLE_RETRY_CONFIG)
        now = datetime.now(tz=timezone.utc)
        protected = _live_idp_run_prefixes()

        stale, skipped_protected, skipped_young = [], 0, 0
        age_unestablishable = []
        for page in iam.get_paginator("list_roles").paginate():
            for role in page.get("Roles", []):
                name = role.get("RoleName", "")
                match = _IDP_RUN_PREFIX_RE.match(name)
                if not match:
                    continue
                if match.group(1) in protected:
                    skipped_protected += 1
                    continue
                age = _listing_age_seconds(role.get("CreateDate"), now)
                if age is None:
                    age_unestablishable.append(name)
                    continue
                if age < IDP_ROLE_STALE_AGE_SECONDS:
                    skipped_young += 1
                    continue
                stale.append(name)
    except Exception as e:  # noqa: BLE001
        return _sweep_finding(
            "could not enumerate the account's IAM roles (or the live stacks "
            "that protect them), so 0 of an unknown number of leaked idp- roles "
            "were considered and none was deleted — each one is permanent, since "
            f"no stack owns it, and each pins a managed policy too: {e}"
        )

    try:
        if skipped_protected or skipped_young:
            print(
                f"  ({skipped_protected} protected by a live stack, "
                f"{skipped_young} younger than the age gate — skipped)"
            )
        _report_age_unestablishable(
            age_unestablishable,
            "the age gate cannot be satisfied, and this path strips a role's "
            "inline and attached policies before deleting it",
        )
        if not stale:
            print("✅ No leaked idp- IAM roles to reap")
            return []

        batch = sorted(stale)[:IDP_MAX_ROLE_REAPS]
        deleted = 0
        for name in batch:
            gone, detail = _delete_iam_role(iam, name)
            if gone:
                deleted += 1
            else:
                print(f"[{name}] ⚠️ role NOT deleted — {detail}")
        remaining = len(stale) - deleted
        print(f"✅ Reaped {deleted}/{len(batch)} leaked idp- IAM role(s)")
        if remaining > 0:
            # Named every run so the backlog's direction is visible in a job log.
            # A figure that stops falling means this sweep has stopped working,
            # which is otherwise indistinguishable from it having nothing to do.
            print(
                f"  ℹ️ {remaining} leaked role(s) still standing (capped at "
                f"{IDP_MAX_ROLE_REAPS}/run) — the next run takes the next batch"
            )
        return []
    except Exception as e:  # noqa: BLE001
        return _sweep_finding(
            "the leaked idp- IAM role sweep gave out part-way through the roles "
            f"it selected, so an unknown number were never deleted: {e}"
        )


#: template.yaml's description of CustomerManagedEncryptionKey, with the stack's
#: name in the one group. Matched whole: a key is attributed to a stack only by
#: this exact sentence, which every key the template has retained since it began
#: retaining them carries (the earlier description named no stack, and those keys
#: were deleted with their stacks). Held to the template's literal by
#: test_cfn_teardown_kms_key.py.
STACK_KMS_KEY_DESCRIPTION_RE = re.compile(
    r"Encrypts the data of IDP stack (\S+); kept when the stack is deleted"
)

#: The key states the Step 0 key sweep schedules from. A key in any other state is
#: already being deleted, or is mid-creation or unavailable, and is left alone.
KMS_KEY_REAPABLE_STATES = ("Enabled", "Disabled")

#: Only schedule a dead run's key once it is older than this, the bucket and role
#: gates' value. The run-prefix protection already keeps a running run's key; this
#: is the backstop against a stack listing that has not caught up yet.
IDP_KMS_KEY_STALE_AGE_SECONDS = 6 * 3600


def cleanup_stale_idp_kms_keys():
    """Schedule the deletion of the KMS keys dead idp- runs' stacks retained.

    template.yaml's CustomerManagedEncryptionKey is `DeletionPolicy: Retain`, so
    every stack delete that is not this harness's own teardown — the stack sweep
    reaping a retained failure or an interrupted run, a manual delete — leaves
    the key standing and billed, owned by nothing. Each is billed per month
    until deleted, and a key can only be scheduled for deletion, here with the
    minimum 7-day window (#2235).

    THREE enumerations: the account's surviving stacks
    (`_live_idp_run_prefixes`), `list_keys` in this build's region, and a
    `describe_key` per key, which is the only place a key's description is
    readable. A key that could not be described is a finding, since any of
    them may be one of ours; the sweep still schedules the rest.

    A key is scheduled only if ALL of:
      * its description is exactly STACK_KMS_KEY_DESCRIPTION_RE, naming a stack
        whose name carries a run prefix (idp-MMDD-HHMMSS). A key the template
        did not create, or that names no run, is never touched;
      * it is in a KMS_KEY_REAPABLE_STATES state;
      * that run has NO surviving CloudFormation stack in any region the stacks
        are listed in, so an in-flight run, and a stack retained for inspection,
        keep their keys; and
      * its age is KNOWN and exceeds IDP_KMS_KEY_STALE_AGE_SECONDS, failing
        closed as every age gate here does.

    A SWEEP_EXEMPT_STACK_NAMES stack's key is kept by the first condition alone,
    so this sweep does not read that set: no name opening with a member's carries
    a run prefix, which test_startup_sweep_outcomes.py computes for every member.

    Never raises. A key that would not schedule is named and left for the next
    run.
    """
    print("🧹 Scheduling deletion of KMS keys retained by dead idp- runs...")

    try:
        protected = _live_idp_run_prefixes()
        kms = boto3.client("kms", config=_THROTTLE_RETRY_CONFIG)
        now = datetime.now(tz=timezone.utc)
        listed = [
            key["KeyId"]
            for page in kms.get_paginator("list_keys").paginate()
            for key in page.get("Keys", [])
        ]
    except Exception as e:  # noqa: BLE001
        return _sweep_finding(
            "could not enumerate the account's KMS keys (or the live stacks that "
            "protect them), so 0 of an unknown number of keys retained by dead "
            f"idp- runs were considered, and each is billed until deleted: {e}"
        )

    try:
        stale, undescribed = [], []
        skipped_protected = skipped_young = skipped_state = 0
        age_unestablishable = []
        for key_id in listed:
            try:
                meta = kms.describe_key(KeyId=key_id)["KeyMetadata"]
            except Exception as e:  # noqa: BLE001
                if _aws_error_code(e) != "NotFoundException":
                    undescribed.append(f"{key_id}: {e}")
                continue
            match = STACK_KMS_KEY_DESCRIPTION_RE.fullmatch(meta.get("Description", ""))
            run = _IDP_RUN_PREFIX_RE.match(match.group(1)) if match else None
            if not run:
                continue
            stack = match.group(1)
            if meta.get("KeyState") not in KMS_KEY_REAPABLE_STATES:
                skipped_state += 1
                continue
            if run.group(1) in protected:
                skipped_protected += 1
                continue
            age = _listing_age_seconds(meta.get("CreationDate"), now)
            if age is None:
                age_unestablishable.append(f"{key_id} ({stack})")
                continue
            if age < IDP_KMS_KEY_STALE_AGE_SECONDS:
                skipped_young += 1
                continue
            stale.append((key_id, stack))

        if skipped_protected or skipped_young or skipped_state:
            print(
                f"  ({skipped_protected} protected by a live stack, "
                f"{skipped_young} younger than the age gate, {skipped_state} "
                "already pending deletion or not usable — skipped)"
            )
        _report_age_unestablishable(
            age_unestablishable,
            "the age gate cannot be satisfied, and this path schedules a KMS key's "
            "deletion, after which nothing it encrypted can be read",
        )

        # The teardown's helper: the minimum window, and a key that went pending
        # since it was described counts as done. Stdlib-only module.
        from terraform_migration_test import schedule_key_deletion

        scheduled = 0
        for key_id, stack in sorted(stale):
            try:
                schedule_key_deletion(kms, key_id)
                scheduled += 1
            except Exception as e:  # noqa: BLE001
                print(f"[{stack}] ⚠️ KMS key {key_id} NOT scheduled for deletion — {e}")
        if stale:
            print(
                f"✅ Scheduled {scheduled}/{len(stale)} KMS key(s) retained by dead "
                "idp- runs for deletion"
            )
        elif not undescribed:
            print("✅ No KMS keys retained by dead idp- runs")
    except Exception as e:  # noqa: BLE001
        return _sweep_finding(
            "the dead-run KMS key sweep gave out part-way through the keys it "
            f"listed, so an unknown number were never scheduled for deletion: {e}"
        )

    if undescribed:
        return _sweep_finding(
            f"could not describe {len(undescribed)} of {len(listed)} KMS key(s), so "
            "whether any is a key a dead idp- run retained is unknown and none of "
            f"those was scheduled: {'; '.join(sorted(undescribed)[:5])}"
        )
    return []


#: The body WebUIProxyMethod's 4xx integration response returns, from the
#: ResponseTemplates in nested/api-resolvers/template.yaml.
WEB_UI_PROXY_NOT_FOUND_BODY = "Not Found"

#: Accept headers the missing-asset probe sends: curl's default, a browser's
#: image request, a type no response template is keyed under, and none at all
#: (an empty value makes curl omit the header).
WEB_UI_PROXY_PROBE_ACCEPTS = ("*/*", "image/webp,*/*;q=0.8", "text/css", "")


def _csp_directives(csp):
    """Directive name (lowercased) -> list of sources, keeping the FIRST occurrence.

    Browsers read directive names case-insensitively, end a name or a source at
    ASCII whitespace only (so a non-breaking space joins the name to its first
    source), and enforce only the first occurrence of a repeated directive, so the
    probe judges the same list.
    """
    directives = {}
    for chunk in csp.split(";"):
        words = [w for w in re.split(r"[\t\n\f\r ]+", chunk) if w]
        if words:
            directives.setdefault(words[0].lower(), words[1:])
    return directives


def _url_origin(url):
    """``scheme://host[:port]`` of ``url``, lowercased."""
    parts = urllib.parse.urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower()


def _csp_foreign_sources(sources, own_origin):
    """The sources in a CSP source list that admit content from another origin.

    A single-quoted source ('self', 'none', 'unsafe-inline', a nonce or a hash)
    names no host. The Web UI's own origin written out as a host source is the
    same thing as 'self'. Every other source (a host, a wildcard, or a scheme
    such as https: or data:) admits content from somewhere else.
    """
    return [
        s
        for s in sources
        if not (len(s) > 1 and s.startswith("'") and s.endswith("'"))
        and s.lower().rstrip("/") != own_origin
    ]


def validate_apigw_global_hosting(stack_name):
    """Assert the deployed stack serves the Web UI on a GLOBAL (REGIONAL) REST API.

    This is the no-VPC APIGateway hosting path (WebUIHosting=APIGateway +
    ApiGatewayVisibility=GLOBAL): the Web UI is served as an S3 proxy on a
    regional, internet-facing REST API. Because it IS reachable, validate both
    structurally and by actually fetching the UI:
      * the REST API "{stack}-api" has endpoint type REGIONAL,
      * the stack's ApplicationWebURL output is the execute-api /api URL, and
      * an HTTP GET of that URL returns 200 with HTML (the S3-proxy served UI),
        carrying a Content-Security-Policy whose script-src and style-src name
        no origin but the Web UI's own.
    """
    apig = boto3.client("apigateway")
    cf = boto3.client("cloudformation")

    # 1. REST API is REGIONAL (GLOBAL visibility maps to a REGIONAL endpoint)
    api_name = f"{stack_name}-api"
    apis = apig.get_rest_apis(limit=500).get("items", [])
    match = next((a for a in apis if a.get("name") == api_name), None)
    if not match:
        return {"success": False, "error": f"REST API {api_name} not found"}
    types = match.get("endpointConfiguration", {}).get("types", [])
    if "REGIONAL" not in types:
        return {
            "success": False,
            "error": f"REST API {api_name} endpoint types={types}, expected REGIONAL",
        }

    # 2. ApplicationWebURL output points at the execute-api /api URL
    outputs = {
        o["OutputKey"]: o["OutputValue"]
        for o in cf.describe_stacks(StackName=stack_name)["Stacks"][0].get(
            "Outputs", []
        )
    }
    web_url = outputs.get("ApplicationWebURL", "")
    if "execute-api" not in web_url or "/api" not in web_url:
        return {
            "success": False,
            "error": f"ApplicationWebURL={web_url!r} is not an execute-api /api URL",
        }

    # 3. The UI actually loads over HTTP (S3-proxy hosting served the app), and
    # its response headers are inspected from that SAME request — a second fetch
    # could answer differently (a throttled 5xx comes from DEFAULT_5XX, which
    # deliberately carries no CSP) and would blame the template for a transient.
    # Unlike the PRIVATE variant this endpoint is internet-reachable, so we can
    # do a real end-to-end fetch instead of only checking structure.
    fetch = run_command(
        f"curl -s -o /dev/null -D - -w '\\n%{{http_code}}' -L {web_url}", check=False
    )
    lines = fetch.stdout.splitlines()
    http_code = lines[-1].strip() if lines else ""
    if http_code != "200":
        return {
            "success": False,
            "error": f"GET {web_url} returned HTTP {http_code!r}, expected 200",
        }

    # 4. The SPA document carries a Content-Security-Policy, and it survived API
    # Gateway's static-value parsing intact.
    #
    # This mode has no CloudFront ResponseHeadersPolicy, so the CSP is a static
    # response-parameter value on the S3-proxy method — a single-quoted string
    # whose interior also contains single quotes (`'self'` and friends). Nothing
    # offline can confirm the service strips only the outer pair: a mis-parse
    # would leave `script-src self ...`, which every browser reads as a *host*
    # named "self", blocking the app's own bundles. Requiring the quoted keyword
    # in the response is what makes that failure loud here instead of being
    # discovered as a blank page in a GovCloud deployment.
    #
    # `-L` means the dump can hold several header blocks; only the FINAL response
    # is the document the browser renders, so parse back from the last status line.
    header_lines = lines[:-1]
    status_lines = [
        i for i, line in enumerate(header_lines) if line.upper().startswith("HTTP/")
    ]
    final_block = header_lines[status_lines[-1] :] if status_lines else header_lines
    csp = next(
        (
            line.split(":", 1)[1].strip()
            for line in final_block
            if line.lower().startswith("content-security-policy:")
        ),
        None,
    )
    if not csp:
        return {
            "success": False,
            "error": (
                f"GET {web_url} returned no Content-Security-Policy header; "
                "the WebUIProxyMethod integration response that serves index.html "
                "should set one"
            ),
        }
    if csp.startswith("'"):
        # The other half of the same mis-parse: API Gateway left the *outer*
        # quotes on, so the first directive reads `'script-src` and browsers
        # discard it. script-src then falls back to `default-src 'self'`, so the
        # policy in force is no longer the one written, while the header still
        # looks present.
        # Only the LEADING quote is checked: a policy legitimately ends with one
        # whenever its last source is a keyword (`frame-ancestors 'none'`).
        return {
            "success": False,
            "error": (
                "Content-Security-Policy still carries the API Gateway "
                f"static-value quotes, so its first directive is invalid: {csp!r}"
            ),
        }
    directives = _csp_directives(csp)
    script_src = directives.get("script-src")
    if script_src is None:
        return {
            "success": False,
            "error": f"Content-Security-Policy declares no script-src: {csp!r}",
        }
    # Source ORDER is not significant in CSP, so match on membership.
    if "'self'" not in script_src:
        return {
            "success": False,
            "error": (
                "Content-Security-Policy lost its quoted keywords in transit "
                f"(expected 'self' among the script-src sources): {csp!r}"
            ),
        }
    blanket = [s for s in script_src if s in ("https:", "http:", "*")]
    if blanket:
        return {
            "success": False,
            "error": (
                f"Content-Security-Policy script-src allows any origin via {blanket}: "
                f"{csp!r}"
            ),
        }
    # The Web UI loads its scripts and styles from its own origin only (the
    # editor bundle is self-hosted), so script-src and style-src name no other
    # origin. A style-src that is absent falls back to default-src, which is
    # then the list a browser applies to styles. The -elem and -attr variants
    # override the base directive where present, so each one sent is judged too.
    own_origin = _url_origin(web_url)
    overrides = [
        f"{base}-{kind}"
        for base in ("script-src", "style-src")
        for kind in ("elem", "attr")
        if f"{base}-{kind}" in directives
    ]
    for name in ("script-src", "style-src", *overrides):
        sources = directives.get(name)
        if sources is None and name == "style-src":
            name, sources = "default-src", directives.get("default-src")
        if sources is None:
            return {
                "success": False,
                "error": (
                    "Content-Security-Policy declares neither style-src nor "
                    f"default-src, so styles may load from any origin: {csp!r}"
                ),
            }
        foreign = _csp_foreign_sources(sources, own_origin)
        if foreign:
            return {
                "success": False,
                "error": (
                    f"Content-Security-Policy {name} names {foreign}, which is not "
                    f"the Web UI's own origin {own_origin!r}; the Web UI loads its "
                    "scripts and styles from its own origin only (a stack still "
                    f"on 0.7.0 lists a third-party host here): {csp!r}"
                ),
            }

    # 5. An asset that does not exist answers with the fixed error body, not
    # S3's error document. The offline test (test_web_ui_proxy_error_bodies.py)
    # asserts the template's shape; only a deployed API shows which response
    # template the service actually selects, and the request's Accept header may
    # take part in that choice, so the request is made with several, including
    # one matching no template key and one with no Accept header.
    missing_asset = f"{web_url.rstrip('/')}/assets/idp-probe-missing-asset.js"
    for accept in WEB_UI_PROXY_PROBE_ACCEPTS:
        probe = run_command(
            f"curl -s -H 'Accept: {accept}' -w '\\n%{{http_code}}' {missing_asset}",
            check=False,
        )
        body, _, code = probe.stdout.rpartition("\n")
        code = code.strip()
        if code != "404" or body.strip() != WEB_UI_PROXY_NOT_FOUND_BODY:
            return {
                "success": False,
                "error": (
                    f"GET of a missing Web UI asset (Accept: {accept}) returned HTTP "
                    f"{code!r} with a {len(body)}-byte body, expected 404 with the "
                    f"fixed {WEB_UI_PROXY_NOT_FOUND_BODY!r} body; the S3 integration "
                    "response template was not applied"
                ),
            }

    print(f"✅ GLOBAL REST API serving Web UI: {web_url} (types={types}, HTTP 200)")
    print(f"   CSP: {csp}")
    print("   Missing asset: HTTP 404 with the fixed body")
    return {"success": True, "web_url": web_url, "csp": csp}


def _stack_outputs(stack_name):
    """Return the deployed stack's Outputs as a {key: value} dict."""
    cf = boto3.client("cloudformation")
    return {
        o["OutputKey"]: o["OutputValue"]
        for o in cf.describe_stacks(StackName=stack_name)["Stacks"][0].get(
            "Outputs", []
        )
    }


def validate_apigw_private_hosting(stack_name):
    """Assert the stack serves the Web UI on a PRIVATE REST API (VPC-only).

    ApiGatewayVisibility=PRIVATE + DeployInVPC=true: the REST API is reachable
    ONLY through the VPC execute-api interface endpoint, so — unlike the GLOBAL
    probe — we CANNOT HTTP-fetch it from CodeBuild (which is not in the test
    VPC). Validate structurally:
      * the REST API "{stack}-api" has endpoint type PRIVATE, and
      * it carries a resource policy (the private API denies traffic not from
        its VPCE, so a policy MUST be present).
    """
    apig = boto3.client("apigateway")
    api_name = f"{stack_name}-api"
    apis = apig.get_rest_apis(limit=500).get("items", [])
    match = next((a for a in apis if a.get("name") == api_name), None)
    if not match:
        return {"success": False, "error": f"REST API {api_name} not found"}
    types = match.get("endpointConfiguration", {}).get("types", [])
    if "PRIVATE" not in types:
        return {
            "success": False,
            "error": f"REST API {api_name} endpoint types={types}, expected PRIVATE",
        }
    # A PRIVATE REST API must carry a resource policy binding it to the VPCE;
    # without one it would be unreachable (or, worse, open). get_rest_apis
    # returns `policy` as an escaped JSON string when set.
    if not match.get("policy"):
        return {
            "success": False,
            "error": f"PRIVATE REST API {api_name} has no resource policy (VPCE binding)",
        }
    print(
        f"✅ PRIVATE REST API present with resource policy: {api_name} (types={types})"
    )
    return {"success": True, "api_name": api_name, "endpoint_types": types}


def validate_jobs_api(stack_name):
    """Assert the Jobs REST API deployed (EnableJobsApi=true + VPC) and answers.

    Structurally first:
      * the stack exposes the ApiGatewayEndpoint output (only present when
        EnableJobsApi=true / the Jobs API + Cognito M2M client deployed), and
      * that output is an execute-api URL for a real REST API.
    Then by calling it. The Jobs API is a PRIVATE API Gateway reachable only
    through the stack's VPC endpoint, so CodeBuild cannot call it directly;
    jobs_api_probe.run deploys a throwaway Lambda into the stack's private
    subnets, calls the API from there with a client-credentials token, asserts
    the create, get, not-found, bad-request, server-error and no-token answers,
    and deletes the Lambda and its role. See jobs_api_probe.py for each check.
    """
    outputs = _stack_outputs(stack_name)
    jobs_url = outputs.get("ApiGatewayEndpoint", "")
    if not jobs_url:
        return {
            "success": False,
            "error": (
                "Stack has no ApiGatewayEndpoint output — the Jobs API "
                "did not deploy (EnableJobsApi=true expected)"
            ),
        }
    if "execute-api" not in jobs_url:
        return {
            "success": False,
            "error": f"ApiGatewayEndpoint={jobs_url!r} is not an execute-api URL",
        }
    # Confirm the underlying REST API actually exists (the output is a !Sub, so
    # it is always a well-formed string even if the API failed to create).
    apig = boto3.client("apigateway")
    api_id = jobs_url.split("//", 1)[-1].split(".", 1)[0]
    try:
        api = apig.get_rest_api(restApiId=api_id)
    except Exception as e:  # noqa: BLE001
        return {
            "success": False,
            "error": f"Jobs API {api_id} from ApiGatewayEndpoint not found: {e}",
        }
    print(f"✅ Jobs API deployed: {jobs_url} (restApiId={api.get('id')})")
    print("🔎 Calling the Jobs API from inside the VPC...")
    try:
        called = jobs_api_probe.run(stack_name)
    except Exception as e:  # noqa: BLE001
        return {
            "success": False,
            "jobs_url": jobs_url,
            "error": f"Jobs API probe could not run: {type(e).__name__}: {e}",
        }
    if not called.get("success"):
        return {"success": False, "jobs_url": jobs_url, **called}
    print(f"✅ Jobs API answered from the VPC: {called['jobs_api_checks']}")
    return {"success": True, "jobs_url": jobs_url, **called}


def _stack_resource_id(cfn, stack_name, logical_id):
    """The physical id of one resource of a stack, or None when it has none.

    Looked up by name: ``describe_stack_resources`` returns at most 100
    resources, and both the main and the pattern stack hold more.
    """
    from botocore.exceptions import ClientError

    try:
        return cfn.describe_stack_resource(
            StackName=stack_name, LogicalResourceId=logical_id
        )["StackResourceDetail"]["PhysicalResourceId"]
    except ClientError as e:
        if "does not exist" in str(e):
            return None
        raise


def validate_ocr_projects_disabled(stack_name):
    """Assert a stack deployed with both OCR project switches off works.

    EnableBDAOCRProject=false and EnableTextractInsightsOCRProject=false leave out
    the two stack-scoped OCR projects (issue #2575). Validate:
      * neither project custom resource is in the pattern stack,
      * the OCR function's two project ARN variables are empty, and
      * the lending package processes end to end in Pipeline mode (Step 3), which
        uses Textract OCR and so needs neither project.
    """
    cfn = boto3.client("cloudformation", config=_THROTTLE_RETRY_CONFIG)
    pattern = _stack_resource_id(cfn, stack_name, "PATTERNSTACK")
    if not pattern:
        return {"success": False, "error": "no PATTERNSTACK resource in the stack"}
    present = [n for n in OCR_PROJECT_RESOURCES if _stack_resource_id(cfn, pattern, n)]
    if present:
        return {
            "success": False,
            "error": f"switched-off OCR project resources were created: {present}",
        }
    ocr_function = _stack_resource_id(cfn, pattern, "OCRFunction")
    if not ocr_function:
        return {"success": False, "error": "no OCRFunction in the pattern stack"}
    # A throttled read here failed the probe while other runs' teardowns were
    # calling Lambda in the same account, so it gets the adaptive client and the
    # second-line retry the pipeline-hooks step uses.
    lam = boto3.client("lambda", config=_THROTTLE_RETRY_CONFIG)
    env = (
        _retry_transient_aws_call(
            lambda: lam.get_function_configuration(FunctionName=ocr_function)
        )
        .get("Environment", {})
        .get("Variables", {})
    )
    set_arns = {k: env.get(k) for k in OCR_PROJECT_ARN_VARIABLES if env.get(k)}
    if set_arns:
        return {"success": False, "error": f"OCR project ARNs are set: {set_arns}"}
    print("✅ Neither OCR project was created, and the OCR function names none")
    processed = test_step3_default_config(stack_name)
    if not processed.get("success"):
        return {
            "success": False,
            "error": f"Pipeline mode without the OCR projects: {processed.get('error')}",
        }
    return {"success": True}


#: The pattern-stack resources the two OCR project switches leave out.
OCR_PROJECT_RESOURCES = (
    "BDAOCRProjectG2",
    "BDAOCRProjectFunction",
    "TextractInsightsOCRProjectG2",
    "TextractInsightsOCRProjectFunction",
)
OCR_PROJECT_ARN_VARIABLES = ("BDA_OCR_PROJECT_ARN", "TEXTRACT_INSIGHTS_OCR_PROJECT_ARN")


def validate_waf_enabled(stack_name):
    """Assert the WAFv2 IP allow-list WebACL deployed and is associated.

    WAFAllowedIPv4Ranges set to a non-default CIDR creates a REGIONAL WebACL
    "{stack}-api-acl" (DefaultAction=Block + an allow-list rule) associated with
    the REST API stage. Validate:
      * a REGIONAL WebACL named "{stack}-api-acl" exists, and
      * it is associated with at least one resource (the API stage).
    """
    waf = boto3.client("wafv2")
    acl_name = f"{stack_name}-api-acl"
    acls = waf.list_web_acls(Scope="REGIONAL", Limit=100).get("WebACLs", [])
    match = next((a for a in acls if a.get("Name") == acl_name), None)
    if not match:
        return {
            "success": False,
            "error": f"WAFv2 WebACL {acl_name} not found (WAF not enabled?)",
        }
    acl_arn = match["ARN"]
    resources = waf.list_resources_for_web_acl(
        WebACLArn=acl_arn, ResourceType="API_GATEWAY"
    ).get("ResourceArns", [])
    if not resources:
        return {
            "success": False,
            "error": f"WebACL {acl_name} is not associated with any API Gateway stage",
        }
    print(f"✅ WAF WebACL {acl_name} associated with {len(resources)} resource(s)")
    return {"success": True, "web_acl_arn": acl_arn, "associated": resources}


# ---------------------------------------------------------------------------
# ZAP DAST probe
#
# Dynamic Application Security Testing of the deployed UI REST API using the
# official OWASP ZAP Docker image. Complements the RBAC probe (authorization
# semantics) and SRT (static code) with the class of bugs neither can see:
# injection (XSS/SQLi/…), missing security headers, TLS/cookie flags, and info
# leaks against the RUNNING API.
#
# Why a probe (own throwaway stack) and not a primary-suite step: the scan needs
# a Cognito token, which means temporarily enabling ADMIN_USER_PASSWORD_AUTH on
# the app client — the exact stack-wide mutation that forces Step 12 (RBAC) to
# run sequentially. On the probe's OWN stack that flip is safe and the whole
# thing runs fully concurrently with everything else (zero added wall-clock).
#
# The UI API is a single Cognito-gated route POST /op/{field} with NO OpenAPI
# spec, so ZAP's spider finds nothing to crawl. We SEED the scan by generating a
# minimal OpenAPI 3 doc from scripts/api_rbac_expectations.yaml (the same op
# source-of-truth the RBAC tests use), giving ZAP one authenticated request per
# operation to attack.
#
# WARN-only for now: findings are reported (build log + S3 report) but do not
# fail the build. Promote high-confidence rules to FAIL in scripts/sdlc/
# zap-rules.conf once the baseline is triaged (the path SRT took).
# ---------------------------------------------------------------------------

ZAP_DOCKER_IMAGE = os.environ.get("ZAP_DOCKER_IMAGE", "ghcr.io/zaproxy/zaproxy:stable")
# Passive baseline (spider + passive rules, no attack payloads) every run.
# Active scan (real injection/XSS payloads) is opt-in via IDP_ZAP_ACTIVE so the
# intrusive traffic runs on demand/nightly, not on every MR — and wall-clock
# stays flat. Only ever run against these throwaway probe stacks.
ZAP_ACTIVE_SCAN = os.environ.get("IDP_ZAP_ACTIVE", "false").lower() == "true"
ZAP_RULES_CONF = os.path.join(os.path.dirname(__file__), "zap-rules.conf")


def _zap_op_fields():
    """The set of UI API operation names, from the RBAC expectations file.

    This is the shared op source-of-truth (also consumed by scan_api_rbac.py and
    test_api_rbac.py). Returns a sorted list of field names; raises if the file
    is missing/empty so a silently-empty scan can't look like a pass.
    """
    import yaml

    expectations = os.path.join(
        os.path.dirname(__file__), os.pardir, "api_rbac_expectations.yaml"
    )
    with open(expectations) as fh:
        spec = yaml.safe_load(fh)
    ops = sorted((spec.get("operations") or {}).keys())
    if not ops:
        raise RuntimeError(
            f"No operations found in {expectations}; refusing an empty ZAP scan"
        )
    return ops


def generate_zap_openapi(api_base, fields):
    """Build a minimal OpenAPI 3 doc describing the UI API for ZAP.

    Every operation is the same shape — POST {api_base}/op/{field} with a JSON
    body {"arguments": {}} — so we emit one path per field. ZAP imports this as
    its scan surface (a spider would find nothing on this single-route API).

    Returns the spec as a dict (the caller writes it as JSON).
    """
    # api_base is like https://<id>.execute-api.<region>.amazonaws.com/api
    from urllib.parse import urlsplit

    parts = urlsplit(api_base)
    server_url = f"{parts.scheme}://{parts.netloc}"
    base_path = parts.path.rstrip("/")  # e.g. "/api"

    paths = {}
    for field in fields:
        paths[f"{base_path}/op/{field}"] = {
            "post": {
                "operationId": field,
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "properties": {"arguments": {"type": "object"}},
                            },
                            "example": {"arguments": {}},
                        }
                    },
                },
                "responses": {"200": {"description": "op result"}},
            }
        }
    return {
        "openapi": "3.0.0",
        "info": {"title": "IDP UI API (ZAP DAST seed)", "version": "1.0"},
        "servers": [{"url": server_url}],
        "paths": paths,
    }


def _parse_zap_rule_tally(scan_stdout):
    """Parse ZAP's rule-outcome tally line from zap-api-scan.py stdout.

    zap-api-scan prints a summary like:
      "FAIL-NEW: 0  FAIL-INPROG: 0  WARN-NEW: 3  WARN-INPROG: 0  INFO: 0
       IGNORE: 1  PASS: 114"
    This is the count of RULES (not alerts) by outcome — the PASS count shows how
    much was actually exercised, which the alert list alone doesn't convey.
    Returns a dict of {label: int} for the labels present, or {} if not found.
    """
    labels = (
        "FAIL-NEW",
        "FAIL-INPROG",
        "WARN-NEW",
        "WARN-INPROG",
        "INFO",
        "IGNORE",
        "PASS",
    )
    tally = {}
    for label in labels:
        m = re.search(rf"{re.escape(label)}:\s*(\d+)", scan_stdout)
        if m:
            tally[label] = int(m.group(1))
    return tally


def _zap_ignored_plugin_ids(rules_conf_path):
    """Plugin ids marked IGNORE in zap-rules.conf (format: '<id>\\t<action>\\t..').

    zap-api-scan's `-c` file only controls the WARN/FAIL/PASS gating tier;
    purely INFORMATIONAL alerts still land in the JSON report regardless. So the
    report parser applies the IGNORE list itself, keeping the printed findings
    consistent with the rules-conf intent (an IGNORE'd id shows nowhere).
    """
    ids = set()
    try:
        with open(rules_conf_path) as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split()
                if len(parts) >= 2 and parts[1].upper() == "IGNORE":
                    ids.add(parts[0])
    except OSError:
        pass
    return ids


def _parse_zap_alerts(report_json_path, ignore_ids=None):
    """Summarize a ZAP JSON report into {risk: count} + a flat alert list.

    ZAP's JSON report nests alerts under site[].alerts[]; each alert has a
    'riskcode' ("0"=Info, "1"=Low, "2"=Medium, "3"=High) and 'riskdesc'.
    Returns (counts_by_risk, alerts) — counts keyed by the human risk label.
    Alerts whose pluginid is in ignore_ids (from zap-rules.conf IGNORE lines) are
    dropped from BOTH the counts and the list, so the report matches the
    rules-conf intent for informational alerts too.
    """
    ignore_ids = ignore_ids or set()
    with open(report_json_path) as fh:
        report = json.load(fh)
    risk_label = {"0": "Informational", "1": "Low", "2": "Medium", "3": "High"}
    counts = {"High": 0, "Medium": 0, "Low": 0, "Informational": 0}
    alerts = []
    for site in report.get("site", []):
        for alert in site.get("alerts", []):
            if str(alert.get("pluginid", "")) in ignore_ids:
                continue  # muted in zap-rules.conf (applies to Info alerts too)
            label = risk_label.get(str(alert.get("riskcode", "0")), "Informational")
            counts[label] = counts.get(label, 0) + 1
            instances = alert.get("instances", []) or []
            # A few sample affected URLs (deduped) so the summary is actionable
            # without needing the full HTML report.
            sample_urls = []
            for inst in instances:
                uri = inst.get("uri", "")
                if uri and uri not in sample_urls:
                    sample_urls.append(uri)
                if len(sample_urls) >= 3:
                    break
            alerts.append(
                {
                    "risk": label,
                    "name": alert.get("alert") or alert.get("name", ""),
                    "pluginid": alert.get("pluginid", ""),
                    "count": len(instances) or int(alert.get("count", 0) or 0),
                    # 'solution' is ZAP's remediation guidance (HTML-ish); keep a
                    # trimmed plain-ish version for the log.
                    "solution": (alert.get("solution", "") or "").strip(),
                    "sample_urls": sample_urls,
                }
            )
    # High→Info, then most-instances first, so the log leads with what matters.
    order = {"High": 0, "Medium": 1, "Low": 2, "Informational": 3}
    alerts.sort(key=lambda a: (order.get(a["risk"], 9), -a["count"]))
    return counts, alerts


def _upload_zap_report(stack_name, workdir):
    """Upload the ZAP HTML/JSON reports to the SDLC source bucket. Best effort.

    Returns the s3:// URL of the HTML report (or "" if not uploaded), so the
    build log and the GitLab after_script can point at it.
    """
    bucket = os.environ.get("SOURCE_BUCKET", "")
    build_id = os.environ.get("CODEBUILD_BUILD_ID", "")
    if not bucket:
        print("ℹ️ Skipping ZAP report upload (no SOURCE_BUCKET)")
        return ""
    tag = build_id.split(":")[-1] if build_id else stack_name
    s3 = boto3.client("s3")
    html_url = ""
    for name, ctype in (
        ("zap-report.html", "text/html"),
        ("zap-report.json", "application/json"),
    ):
        path = os.path.join(workdir, name)
        if not os.path.exists(path):
            continue
        key = f"deploy/zap/{stack_name}-{tag}-{name}"
        try:
            with open(path, "rb") as fh:
                s3.put_object(Bucket=bucket, Key=key, Body=fh.read(), ContentType=ctype)
            print(f"📁 ZAP report uploaded to s3://{bucket}/{key}")
            if name.endswith(".html"):
                html_url = f"s3://{bucket}/{key}"
        except Exception as e:  # noqa: BLE001
            print(f"⚠️ Failed to upload ZAP report {name}: {e}")
    return html_url


def _persist_zap_report(workdir):
    """Copy the ZAP report files to a stable local dir and return {name: path}.

    The scan writes reports into a random /tmp/zap-XXXX workdir; a manual run
    (no SOURCE_BUCKET/S3 upload) otherwise has no obvious path to open. Copy them
    to IDP_ZAP_REPORT_DIR if set, else leave them in the workdir (which is NOT
    deleted) and just return the paths so the report can print them. Best effort.
    """
    names = ("zap-report.html", "zap-report.json", "zap-report.md")
    dest_dir = os.environ.get("IDP_ZAP_REPORT_DIR", "").strip()
    out = {}
    if dest_dir:
        try:
            os.makedirs(dest_dir, exist_ok=True)
        except OSError as e:
            print(f"⚠️ Could not create IDP_ZAP_REPORT_DIR {dest_dir!r}: {e}")
            dest_dir = ""
    for name in names:
        src = os.path.join(workdir, name)
        if not os.path.exists(src):
            continue
        if dest_dir:
            dst = os.path.join(dest_dir, name)
            try:
                shutil.copy(src, dst)
                out[name] = os.path.abspath(dst)
            except OSError as e:  # noqa: BLE001
                print(f"⚠️ Could not copy ZAP report {name} to {dest_dir}: {e}")
                out[name] = os.path.abspath(src)
        else:
            out[name] = os.path.abspath(src)
    return out


def validate_zap_dast(stack_name):
    """Run an authenticated OWASP ZAP DAST scan against the deployed UI API.

    Resolves the API base + Cognito ids from the stack, mints an ID token
    (temporarily enabling ADMIN_USER_PASSWORD_AUTH on this probe's OWN app
    client and always restoring it), seeds a minimal OpenAPI doc from the op
    source-of-truth, and runs zap-api-scan.py in the official ZAP Docker image
    with the token injected on every request via ZAP's `replacer`.

    WARN-only: returns success=True even with findings, carrying the alert
    counts + report URL for the consolidated summary. The `# TODO promote`
    marks where to gate the build once zap-rules.conf is triaged.
    """
    # rbac_common lives in scripts/; add it to the path (this file is in
    # scripts/sdlc/). Shared with test_api_rbac.py so stack resolution + the
    # auth-flow capture/restore can't drift.
    sys.path.insert(
        0, os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
    )
    import rbac_common

    # Preflight: the scan needs a working Docker daemon (to `docker run` the ZAP
    # image). That requires PrivilegedMode:true on the app-sdlc CodeBuild project
    # (scripts/sdlc/cfn/codepipeline-s3.yml) — which only takes effect once that
    # SDLC pipeline stack is (re)deployed. If Docker isn't usable, SKIP (not
    # fail): a scan that can't run is an ENVIRONMENT gap, not a security finding,
    # and this is a WARN-only probe. Mirrors how VPC-requiring probes skip when
    # their infra is absent. `docker info` is a cheap daemon-reachability check.
    probe_check = run_command("docker info", check=False, timeout=60)
    if probe_check.returncode != 0:
        msg = (
            "Docker daemon unavailable — skipping ZAP DAST scan. Enable it by "
            "deploying the SDLC pipeline stack with PrivilegedMode:true on the "
            "app-sdlc CodeBuild project (scripts/sdlc/cfn/codepipeline-s3.yml)."
        )
        print(f"⏭️  {msg}")
        return {"success": True, "skipped": True, "detail": msg}

    region = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
    try:
        ctx = rbac_common.resolve_stack(stack_name, region)
    except Exception as e:  # noqa: BLE001
        return {"success": False, "error": f"Could not resolve UI API: {e}"}

    api_base = ctx["api_base"]
    if not api_base:
        return {
            "success": False,
            "error": "Stack has no HttpApiEndpoint output — UI API not deployed",
        }

    # The workdir is bind-mounted into the ZAP container (`docker run -v
    # {workdir}:/zap/wrk`). The mount itself works from /tmp in CodeBuild dind
    # (verified). The catch: CodeBuild runs the build as root, so the workdir is
    # root-owned, but the official ZAP image runs zap-api-scan.py as the non-root
    # `zap` user — which can READ the seeded openapi.json (world-readable) but
    # CANNOT WRITE the report back, so ZAP dies with
    # `PermissionError: [Errno 13] ... /zap/wrk/zap-report.html` and produces no
    # report (previously misread as a mount failure). chmod 0o777 the workdir so
    # the container's non-root user can write the report. (Contents are a
    # throwaway OpenAPI seed + ZAP reports — no secrets; the token lives in a
    # separate options file, also 0o777 here but never uploaded.)
    # nosec B103 - accepted: the report is written by the ZAP image's non-root
    # `zap` user, whose uid we don't control, into this root-owned bind mount,
    # so a narrower mask makes the scan fail (see the comment above). Scope is a
    # throwaway per-run mkdtemp dir in a single-tenant, ephemeral CodeBuild
    # container holding only an OpenAPI seed and ZAP reports.
    workdir = tempfile.mkdtemp(prefix="zap-")
    os.chmod(workdir, 0o777)  # nosec B103
    email = "zap-dast@example.invalid"
    password = "Aa1!" + secrets.token_urlsafe(24)
    token = None
    try:
        # Own stack → this app-client auth-flow flip is safe (nothing else uses
        # it). Always restored in finally.
        rbac_common.enable_admin_auth(ctx)
        rbac_common.create_cognito_user(ctx, email, "Admin", password)
        token = rbac_common.get_id_token(ctx, email, password)
        # nosec B105 - the "None" literal is the string the AWS CLI prints for a
        # null `--query` result (`--output text`), i.e. the sentinel for "no
        # token was minted", not a credential. Bandit's heuristic fires only
        # because the compared variable is named `token`.
        if not token or token == "None":  # nosec B105
            return {"success": False, "error": "Failed to mint Cognito ID token"}

        fields = _zap_op_fields()
        spec = generate_zap_openapi(api_base, fields)
        spec_path = os.path.join(workdir, "openapi.json")
        with open(spec_path, "w") as fh:
            json.dump(spec, fh)
        print(
            f"🕷️  ZAP DAST: {len(fields)} operations seeded, target {api_base} "
            f"(active_scan={ZAP_ACTIVE_SCAN})"
        )

        # ZAP `replacer` injects the raw ID token into the Authorization header
        # on every request (the API Gateway authorizer expects the raw token,
        # no "Bearer " prefix). Write the replacer settings — including the token
        # — to a ZAP config-file loaded via `-configfile`, NOT onto the command
        # line: run_command prints every cmd it runs, so a token on argv would
        # leak into the CodeBuild/CloudWatch log. The options file lives only in
        # the mounted workdir and is never uploaded (only zap-report.* are).
        options_prop = os.path.join(workdir, "zap-options.prop")
        with open(options_prop, "w") as fh:
            fh.write(
                "replacer.full_list(0).description=auth\n"
                "replacer.full_list(0).enabled=true\n"
                "replacer.full_list(0).matchtype=REQ_HEADER\n"
                "replacer.full_list(0).matchstr=Authorization\n"
                "replacer.full_list(0).regex=false\n"
                f"replacer.full_list(0).replacement={token}\n"
            )
        rules_flag = ""
        if os.path.exists(ZAP_RULES_CONF):
            import shutil

            shutil.copy(ZAP_RULES_CONF, os.path.join(workdir, "zap-rules.conf"))
            rules_flag = "-c zap-rules.conf"
        # zap-api-scan runs passive by default; active scan is its default too,
        # so DISABLE active unless opted in (-S = safe mode, no active attacks).
        active_flag = "" if ZAP_ACTIVE_SCAN else "-S"
        docker_cmd = (
            f"docker run --rm -v {workdir}:/zap/wrk:rw {ZAP_DOCKER_IMAGE} "
            f"zap-api-scan.py -t /zap/wrk/openapi.json -f openapi {active_flag} "
            f"{rules_flag} "
            '-z "-configfile /zap/wrk/zap-options.prop" '
            "-J zap-report.json -r zap-report.html -w zap-report.md"
        )
        # zap-api-scan exits non-zero when it FINDS issues (WARN/FAIL rules) —
        # that is not a probe failure in WARN mode, so check=False and rely on
        # the parsed report. Cap runtime so a hung scan can't eat the job.
        scan_run = run_command(docker_cmd, check=False, timeout=45 * 60)
        # ZAP prints a one-line rule tally, e.g.
        #   "FAIL-NEW: 0  FAIL-INPROG: 0  WARN-NEW: 3  WARN-INPROG: 0  INFO: 0
        #    IGNORE: 1  PASS: 114"
        # Capture it so the report shows EVERY rule outcome (not just alerts) —
        # 114 PASS is as meaningful as the 3 WARN for "what got tested".
        rule_tally = _parse_zap_rule_tally(getattr(scan_run, "stdout", "") or "")

        report_json = os.path.join(workdir, "zap-report.json")
        if not os.path.exists(report_json):
            # The daemon was up (preflight passed) but the scan still produced no
            # report — e.g. the ZAP image failed to pull, or zap-api-scan errored
            # before writing output. That's a tooling/environment problem, not a
            # security finding, so SKIP rather than fail this WARN-only probe.
            msg = (
                "ZAP produced no JSON report (image pull or scan startup failed) "
                "— skipping DAST for this run."
            )
            print(f"⏭️  {msg}")
            return {"success": True, "skipped": True, "detail": msg}
        counts, alerts = _parse_zap_alerts(
            report_json, ignore_ids=_zap_ignored_plugin_ids(ZAP_RULES_CONF)
        )
        report_url = _upload_zap_report(stack_name, workdir)
        # Copy the HTML/JSON/MD reports to a stable local dir so a manual run
        # (no SOURCE_BUCKET) can still open them — the workdir is a random
        # /tmp/zap-XXXX. IDP_ZAP_REPORT_DIR overrides the destination.
        local_reports = _persist_zap_report(workdir)

        summary = (
            f"High={counts.get('High', 0)} Medium={counts.get('Medium', 0)} "
            f"Low={counts.get('Low', 0)} Info={counts.get('Informational', 0)}"
        )
        # Detailed, self-contained report in the build log (so the findings are
        # actionable without opening the HTML report). Scope line first, then
        # EVERY alert (not just High/Medium) with its risk, instance count,
        # sample affected URLs, and remediation hint.
        print(f"\n{'=' * 72}")
        print("🔎 ZAP DAST scan report")
        print(f"{'=' * 72}")
        print(f"  Target:      {api_base}")
        print(f"  Operations:  {len(fields)} seeded (POST /op/<field>)")
        print(
            f"  Mode:        {'active scan' if ZAP_ACTIVE_SCAN else 'passive baseline'}"
        )
        if rule_tally:
            # Full rule-outcome tally — shows EVERYTHING that ran, not just the
            # alerts. e.g. "114 PASS · 3 WARN · 0 FAIL · 1 IGNORE".
            fails = rule_tally.get("FAIL-NEW", 0) + rule_tally.get("FAIL-INPROG", 0)
            warns = rule_tally.get("WARN-NEW", 0) + rule_tally.get("WARN-INPROG", 0)
            print(
                f"  Rules:       {rule_tally.get('PASS', 0)} PASS · {warns} WARN · "
                f"{fails} FAIL · {rule_tally.get('IGNORE', 0)} IGNORE"
            )
        print(f"  Alerts:      {summary}")
        if alerts:
            print("  Findings (most severe first):")
            for a in alerts:
                print(f"    • [{a['risk']}] {a['name']} — {a['count']} instance(s)")
                for u in a.get("sample_urls", []):
                    print(f"        {u}")
                if a.get("solution"):
                    fix = " ".join(a["solution"].split())[:200]
                    print(f"        ↳ fix: {fix}")
        else:
            print("  No alerts raised.")
        # Where to read the full report.
        html_local = local_reports.get("zap-report.html")
        if html_local:
            print(f"  Report:      {html_local}")
            print("               (open in a browser for the full findings view)")
        if local_reports.get("zap-report.json"):
            print(f"               {local_reports['zap-report.json']}")
        if report_url:
            print(f"  Report (S3): {report_url}")
        print(f"{'=' * 72}\n")

        # TODO promote: once zap-rules.conf is triaged, gate the build here, e.g.
        #   if counts.get("High", 0) > 0: return {"success": False, ...}
        # For now WARN-only: always succeed, carry the findings in the result.
        return {
            "success": True,
            "zap_alerts": counts,
            "zap_summary": summary,
            "zap_findings": alerts,
            "operations_scanned": len(fields),
            "rule_tally": rule_tally,
            "target": api_base,
            "report_url": report_url,
            "report_files": local_reports,
            "active_scan": ZAP_ACTIVE_SCAN,
        }
    except Exception as e:  # noqa: BLE001
        return {"success": False, "error": f"ZAP DAST scan error: {e}"}
    finally:
        # Always clean up the test user + the app-client auth-flow flip, even on
        # error (mirrors the RBAC harness's finally).
        try:
            rbac_common.delete_cognito_user(ctx, email)
        except Exception:  # noqa: BLE001
            pass
        try:
            rbac_common.restore_auth_flows(ctx)
        except Exception:  # noqa: BLE001
            pass


# The live tenant-isolation harness the `tenancy` probe runs, and the document it
# pushes through the stack. Both are the ones `make verify-tenant-isolation` uses,
# so the probe and the manual check cannot drift apart.
_REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), os.pardir, os.pardir)
)
TENANT_ISOLATION_HARNESS = os.path.join(
    _REPO_ROOT, "scripts", "security", "live_checks", "verify_tenant_isolation.py"
)
TENANT_ISOLATION_DOCUMENT = os.path.join(_REPO_ROOT, "samples", "lending_package.pdf")
# The harness bounds each of its own waits (document processing, the access point
# stack's create and delete) at ten minutes; this is the outer backstop.
TENANT_ISOLATION_TIMEOUT_SECONDS = 60 * 60

# The harness prints one row per check as "<OUTCOME>  <check> — <detail>" and ends
# with "<passed>/<total> PASS". The outcomes are idp_sdk's TenantVerifyOutcome values
# (SKIP among them, which the harness counts as not passing).
_TENANCY_TALLY_RE = re.compile(r"^(\d+)/(\d+) PASS\s*$", re.MULTILINE)
TENANCY_ROW_OUTCOMES = ("PASS", "FAIL", "SKIP", "ERROR")
_TENANCY_ROW_RE = re.compile(
    rf"^({'|'.join(TENANCY_ROW_OUTCOMES)}) +(\S.*)$", re.MULTILINE
)


def _parse_tenancy_rows(stdout):
    """(tally, rows) from the harness output: tally is (passed, total) or None."""
    tallies = _TENANCY_TALLY_RE.findall(stdout or "")
    tally = (int(tallies[-1][0]), int(tallies[-1][1])) if tallies else None
    rows = [
        (m.group(1), m.group(2).strip()) for m in _TENANCY_ROW_RE.finditer(stdout or "")
    ]
    return tally, rows


def validate_tenant_isolation(stack_name):
    """Run the live tenant-isolation harness against a TenantIsolationMode=Strict stack.

    This is scripts/security/live_checks/verify_tenant_isolation.py, unchanged and
    run as a subprocess, so a probe verdict means the same as a manual
    `make verify-tenant-isolation` against the same stack. It declares two
    throwaway tenants, asserts each one's users read their own document and are
    refused the other's, asserts the strict-mode ingest refusals, deploys the
    generated per-tenant access point template and asserts cross-tenant uploads are
    refused, and removes everything it created in a finally.

    Passes only when all of these hold, because each one alone has a vacuous form:
      * the harness exited 0 (it exits 0 only when every row is PASS),
      * it printed its final "<passed>/<total> PASS" tally with passed == total > 0
        (an exit 0 with no tally means it never reached the end), and
      * at least one row came from `client.tenancy.verify` — the cross-tenant
        read refusals the probe exists for — so a run whose verify step returned
        no checks cannot pass on the other rows alone.
    """
    region = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
    cmd = " ".join(
        shlex.quote(part)
        for part in (
            sys.executable,
            TENANT_ISOLATION_HARNESS,
            "--stack-name",
            stack_name,
            "--region",
            region,
            "--document",
            TENANT_ISOLATION_DOCUMENT,
            "--yes",
        )
    )
    run = run_command(cmd, check=False, timeout=TENANT_ISOLATION_TIMEOUT_SECONDS)
    tally, rows = _parse_tenancy_rows(getattr(run, "stdout", "") or "")
    not_passed = [f"{outcome} {check}" for outcome, check in rows if outcome != "PASS"]
    verify_rows = [check for _, check in rows if check.startswith("verify: ")]
    result = {
        "tenancy_checks": f"{tally[0]}/{tally[1]}" if tally else "no tally",
        "tenancy_failed_checks": not_passed,
    }

    if run.returncode != 0:
        detail = "; ".join(not_passed[:5]) or (run.stderr or "").strip()[-300:]
        result.update(
            success=False,
            error=(
                f"tenant-isolation harness exited {run.returncode} "
                f"({result['tenancy_checks']}): {detail or 'no output'}"
            ),
        )
        return result
    if tally is None or tally[1] == 0 or tally[0] != tally[1]:
        result.update(
            success=False,
            error=(
                "tenant-isolation harness exited 0 without a complete PASS tally "
                f"({result['tenancy_checks']}), so it did not demonstrably run"
            ),
        )
        return result
    if not verify_rows:
        result.update(
            success=False,
            error=(
                "tenant-isolation harness reported no `verify:` rows, so no "
                "cross-tenant read refusal was asserted"
            ),
        )
        return result

    print(f"✅ Tenant isolation holds on {stack_name}: {result['tenancy_checks']} PASS")
    result["success"] = True
    return result


# The live tokenize-and-restore check the `piitok` probe runs: the same script as
# `make stacktest-pii-tokenize`, so the probe and the manual check cannot drift.
PII_TOKENIZE_HARNESS = os.path.join(_REPO_ROOT, "scripts", "pii_tokenize_live_check.py")
# Installing the extension, processing one page and uninstalling. The harness
# bounds its own document wait at 30 minutes; this is the outer backstop.
PII_TOKENIZE_TIMEOUT_SECONDS = 75 * 60
_PII_TOKENIZE_TALLY_RE = re.compile(r"^(\d+)/(\d+) PASS\s*$", re.MULTILINE)
_PII_TOKENIZE_ROW_RE = re.compile(
    r"^\s*\[(PASS|FAIL|ERROR|SKIP) *\] ([^:]+): (.*)$", re.MULTILINE
)
#: The checks a passing run must have reported. An exit 0 needs every reported
#: check to pass, but not that these ran, so each is required by name.
PII_TOKENIZE_REQUIRED_CHECKS = (
    "document-completes",
    "no-value-in-output-artifacts",
    "tokenized-fields",
    "restored-fields",
)


def validate_pii_tokenize(stack_name):
    """Run the PII tokenize-and-restore live check against a throwaway host stack.

    scripts/pii_tokenize_live_check.py, run as a subprocess with --install and
    --uninstall: it installs the PII Anonymization extension from this checkout,
    pushes one generated document through a temporary tokenize profile, checks no
    synthetic value survives in the Output bucket and that the extracted and
    restored fields are right, then removes the profile, the document, the
    extension stack and the two buckets that stack retains. The host stack is the
    probe's own and is torn down by the probe runner.

    Passes only when the harness exited 0, printed a complete "<n>/<n> PASS" tally
    with n > 0, and reported every check in PII_TOKENIZE_REQUIRED_CHECKS.
    """
    region = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
    cmd = " ".join(
        shlex.quote(part)
        for part in (
            sys.executable,
            PII_TOKENIZE_HARNESS,
            "--stack-name",
            stack_name,
            "--region",
            region,
            "--install",
            "--uninstall",
        )
    )
    run = run_command(cmd, check=False, timeout=PII_TOKENIZE_TIMEOUT_SECONDS)
    stdout = getattr(run, "stdout", "") or ""
    tally = _PII_TOKENIZE_TALLY_RE.findall(stdout)
    rows = _PII_TOKENIZE_ROW_RE.findall(stdout)
    reported = {name for _, name, _ in rows}
    not_passed = [
        f"{outcome} {name}: {detail}"
        for outcome, name, detail in rows
        if outcome != "PASS"
    ]
    result = {
        "pii_tokenize_checks": f"{tally[-1][0]}/{tally[-1][1]}"
        if tally
        else "no tally",
        "pii_tokenize_failed_checks": not_passed,
    }
    if run.returncode != 0:
        detail = "; ".join(not_passed[:5]) or (run.stderr or "").strip()[-300:]
        result.update(
            success=False,
            error=(
                f"PII tokenize check exited {run.returncode} "
                f"({result['pii_tokenize_checks']}): {detail or 'no output'}"
            ),
        )
        return result
    missing = [name for name in PII_TOKENIZE_REQUIRED_CHECKS if name not in reported]
    if not tally or tally[-1][1] == "0" or tally[-1][0] != tally[-1][1] or missing:
        result.update(
            success=False,
            error=(
                "PII tokenize check exited 0 without a complete run "
                f"({result['pii_tokenize_checks']}; missing {', '.join(missing) or 'none'})"
            ),
        )
        return result
    print(
        f"✅ PII tokenize and restore holds on {stack_name}: {result['pii_tokenize_checks']} PASS"
    )
    result["success"] = True
    return result


# ---------------------------------------------------------------------------
# The ECR repository probe: `idp-cli publish --ecr-repository` into a repository
# the run owns, then a stack deployed from that publish with
# `idp-cli deploy --ecr-repository` (ExternalImageRepositoryUri).
#
# The CI build role holds no ECR grant, so every ECR and S3 call of this probe
# runs as the run's own deploy role: the probe's `-iam` pre-stack is created
# with the sibling role a Terraform run uses (terraform_deploy_role_template),
# which carries the service role's own grants (`ecr:*`, `s3:*`) and trusts only
# this build's principal. The stack itself is still deployed through the
# CloudFormation service role of the same pre-stack, as every probe's is.
# ---------------------------------------------------------------------------


@dataclass
class ProbePreparation:
    """What a probe's ``prepare_fn`` set up before the deploy.

    ``template_url`` replaces the build's template, ``deploy_params`` and
    ``deploy_args`` are added to the deploy command, ``cleanup`` is called by
    cleanup_stack once the stack is deleted and returns findings, and
    ``details`` is merged into the probe's result. ``prepare_fn`` sets
    ``cleanup`` as soon as it has created anything, so a failure part-way still
    removes it.
    """

    template_url: str | None = None
    deploy_params: dict | None = None
    deploy_args: list | None = None
    cleanup: Callable[[], list] | None = None
    details: dict | None = None


#: How long the probe's own publish may run. It runs on the build's warm image
#: cache, so it builds nothing new; what it does is push every image to the
#: repository and package the templates under its own prefix.
ECR_PROBE_PUBLISH_TIMEOUT_SECONDS = 50 * 60
#: Seconds of the deploy role's session. Assuming a role from a role session is
#: role chaining, which AWS caps at one hour, so each step assumes it afresh.
ECR_PROBE_SESSION_SECONDS = 3600


def ecr_probe_repository_name(stack_name: str) -> str:
    """The probe's repository: named after its stack, so it is this run's alone."""
    return f"{stack_name}-images"


def ecr_probe_publish_prefix(stack_name: str) -> str:
    """The artifacts-bucket prefix of the probe's own publish, which nothing
    else in the build writes, so the teardown may delete everything under it."""
    return f"{stack_name}-ecr"


def ecr_probe_bucket_basename(account: str) -> str:
    """The artifacts bucket basename the probe publishes into: the build's own
    (publish_artifacts), named after the account the probe's role is in rather
    than after ci_account_id(), so a run in another account never reads or
    creates a bucket named after the CI account."""
    return f"genaiic-sdlc-sourcecode-{account}"


def ecr_repository_policy(account: str, region: str, partition: str = "aws") -> dict:
    """The pull grant the stack's functions need on a repository it does not own:
    the statement the template gives its own ImageRepository
    (`LambdaPullForThisAccountsFunctions`), for this account's functions only."""
    suffix = "amazonaws.com.cn" if partition == "aws-cn" else "amazonaws.com"
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "LambdaPullForThisAccountsFunctions",
                "Effect": "Allow",
                "Principal": {"Service": f"lambda.{suffix}"},
                "Action": ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"],
                "Condition": {
                    "StringLike": {
                        "aws:sourceArn": f"arn:{partition}:lambda:{region}:{account}:function:*"
                    }
                },
            }
        ],
    }


def build_ecr_publish_command(bucket_basename, prefix, region, repository_uri):
    """CI's publish (build_publish_command) with ``--ecr-repository``."""
    return (
        build_publish_command(bucket_basename, prefix, region)
        + f" --ecr-repository {shlex.quote(repository_uri)}"
    )


def _role_credentials_env(role_arn, session_name, sts=None) -> dict:
    """This process's environment with the credentials of ``role_arn`` in place
    of any profile or ambient credentials, for one subprocess."""
    creds = (sts or boto3.client("sts")).assume_role(
        RoleArn=role_arn,
        RoleSessionName=session_name[:64],
        DurationSeconds=ECR_PROBE_SESSION_SECONDS,
    )["Credentials"]
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE")
        and not k.startswith("AWS_CONTAINER_")
    }
    env.update(
        AWS_ACCESS_KEY_ID=creds["AccessKeyId"],
        AWS_SECRET_ACCESS_KEY=creds["SecretAccessKey"],
        AWS_SESSION_TOKEN=creds["SessionToken"],
    )
    return env


def _role_boto_session(role_arn, session_name, sts=None):
    env = _role_credentials_env(role_arn, session_name, sts=sts)
    return boto3.Session(
        aws_access_key_id=env["AWS_ACCESS_KEY_ID"],
        aws_secret_access_key=env["AWS_SECRET_ACCESS_KEY"],
        aws_session_token=env["AWS_SESSION_TOKEN"],
        region_name=ci_region(),
    )


def _delete_s3_prefix_versions(s3, bucket, prefix) -> int:
    """Delete every version and delete marker under ``prefix``; the count."""
    deleted = 0
    paginator = s3.get_paginator("list_object_versions")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        keys = [
            {"Key": v["Key"], "VersionId": v["VersionId"]}
            for v in page.get("Versions", []) + page.get("DeleteMarkers", [])
        ]
        for start in range(0, len(keys), 1000):
            batch = keys[start : start + 1000]
            s3.delete_objects(Bucket=bucket, Delete={"Objects": batch, "Quiet": True})
            deleted += len(batch)
    return deleted


def remove_ecr_probe_resources(session, repository_name, bucket, prefix) -> list:
    """Delete the probe's repository with its images and its publish's objects,
    then read both back. Returns findings; empty when both are gone."""
    findings = []
    ecr = session.client("ecr")
    try:
        ecr.delete_repository(repositoryName=repository_name, force=True)
        print(f"🧹 deleted ECR repository {repository_name} and its images")
    except ecr.exceptions.RepositoryNotFoundException:
        pass
    except Exception as e:  # noqa: BLE001 - read back below
        findings.append(f"ECR repository {repository_name} delete failed: {e}")
    try:
        ecr.describe_repositories(repositoryNames=[repository_name])
        findings.append(f"ECR repository {repository_name} still exists")
    except ecr.exceptions.RepositoryNotFoundException:
        pass
    except Exception as e:  # noqa: BLE001
        findings.append(f"ECR repository {repository_name} could not be read back: {e}")
    s3 = session.client("s3")
    try:
        count = _delete_s3_prefix_versions(s3, bucket, prefix + "/")
        print(f"🧹 deleted {count} object version(s) under s3://{bucket}/{prefix}/")
        left = s3.list_object_versions(Bucket=bucket, Prefix=prefix + "/", MaxKeys=1)
        if left.get("Versions") or left.get("DeleteMarkers"):
            findings.append(f"s3://{bucket}/{prefix}/ still holds objects")
    except Exception as e:  # noqa: BLE001
        findings.append(f"s3://{bucket}/{prefix}/ was not emptied: {e}")
    return findings


def prepare_ecr_repository_probe(stack_name, deploy_role_arn, prep):
    """Create the probe's repository, fill it with `idp-cli publish
    --ecr-repository`, and point the deploy at that publish's template with
    `idp-cli deploy --ecr-repository`. Raises on any failure; ``prep.cleanup``
    is set before the first resource is created."""
    region = ci_region()
    session = _role_boto_session(deploy_role_arn, f"{stack_name}-ecr")
    account = session.client("sts").get_caller_identity()["Account"]
    name = ecr_probe_repository_name(stack_name)
    bucket_basename = ecr_probe_bucket_basename(account)
    bucket = f"{bucket_basename}-{region}"
    prefix = ecr_probe_publish_prefix(stack_name)

    def cleanup():
        # A fresh session: the one above may have expired by the teardown.
        return remove_ecr_probe_resources(
            _role_boto_session(deploy_role_arn, f"{stack_name}-ecrclean"),
            name,
            bucket,
            prefix,
        )

    ecr = session.client("ecr")
    # Raises RepositoryAlreadyExistsException for a name this probe did not
    # create, before the cleanup is armed, so that repository and its prefix are
    # left alone.
    repo = ecr.create_repository(
        repositoryName=name,
        imageTagMutability="IMMUTABLE",
        encryptionConfiguration={"encryptionType": "AES256"},
        tags=[{"Key": "idp:probe", "Value": stack_name}],
    )["repository"]
    prep.cleanup = cleanup
    uri = repo["repositoryUri"]
    partition = repo["repositoryArn"].split(":")[1]
    ecr.set_repository_policy(
        repositoryName=name,
        policyText=json.dumps(ecr_repository_policy(account, region, partition)),
    )
    print(f"📦 created ECR repository {uri}")

    started = time.monotonic()
    publish = run_command(
        build_ecr_publish_command(bucket_basename, prefix, region, uri),
        check=False,
        timeout=ECR_PROBE_PUBLISH_TIMEOUT_SECONDS,
        env=_role_credentials_env(deploy_role_arn, f"{stack_name}-ecrpub"),
    )
    if publish.returncode != 0:
        raise RuntimeError(
            f"idp-cli publish --ecr-repository exited {publish.returncode}: "
            + ((publish.stderr or "").strip()[-400:] or "no output")
        )
    template_url = parse_publish_output(publish.stdout)["template_url"]
    if f"/{prefix}/" not in template_url:
        raise RuntimeError(
            f"the publish printed {template_url}, which is not under its prefix {prefix}"
        )
    images = ecr.describe_images(repositoryName=name).get("imageDetails", [])
    if not images:
        raise RuntimeError(f"the publish pushed no image to {uri}")
    prep.template_url = template_url
    prep.deploy_args = ["--ecr-repository", uri]
    prep.details = {
        "ecr_repository_uri": uri,
        "ecr_publish_minutes": round((time.monotonic() - started) / 60, 1),
        "ecr_images_pushed_at_least": len(images),
    }
    _ECR_PROBE_REPOSITORIES[stack_name] = uri
    _ECR_PROBE_DEPLOY_ROLES[stack_name] = deploy_role_arn
    print(
        f"📦 published {template_url} with its images in {uri} "
        f"({prep.details['ecr_publish_minutes']} min)"
    )


#: The repository URI each ECR probe stack was deployed with, for its validator,
#: which is called with the stack name only.
_ECR_PROBE_REPOSITORIES: dict[str, str] = {}
#: The deploy role each ECR probe stack was prepared with. The validator reads
#: the stack's functions as that role: the build role's Lambda grant covers only
#: functions named ``idp-*``, and the stack also has functions named
#: ``GENAIIDP-<stack>-*`` (MultiDocPrepare), so ``lambda:GetFunction`` on those is
#: denied to it.
_ECR_PROBE_DEPLOY_ROLES: dict[str, str] = {}


def image_uri_repository(image_uri: str) -> str:
    """``<registry>/<name>`` of an image URI, without its tag or digest."""
    base = image_uri.split("@", 1)[0]
    head, _, tail = base.rpartition("/")
    if ":" in tail:
        tail = tail.split(":", 1)[0]
    return f"{head}/{tail}" if head else tail


def judge_external_repository_functions(functions: dict, repository_uri: str) -> list:
    """Problems with ``functions`` ({name: ImageUri or None}) for a stack that
    must pull every image from ``repository_uri``: none found, a zip function
    among the image ones is not counted, and any image from elsewhere is one."""
    problems = []
    images = {n: u for n, u in functions.items() if u}
    if not images:
        problems.append("no container-image function was found to check")
    for name, uri in sorted(images.items()):
        if image_uri_repository(uri) != repository_uri:
            problems.append(f"{name} pulls {uri}, not from {repository_uri}")
        elif "@sha256:" not in uri:
            problems.append(f"{name} names its image by tag, not by digest: {uri}")
    return problems


def _stack_image_functions(cfn, lam, stack_name) -> dict:
    """{function name: ImageUri or None} for the Lambda functions of a stack."""
    found = {}
    paginator = cfn.get_paginator("list_stack_resources")
    for page in paginator.paginate(StackName=stack_name):
        for res in page.get("StackResourceSummaries", []):
            if res.get("ResourceType") != "AWS::Lambda::Function":
                continue
            name = res.get("PhysicalResourceId")
            if not name:
                continue
            code = lam.get_function(FunctionName=name).get("Code", {})
            found[name] = (
                code.get("ImageUri") if code.get("RepositoryType") == "ECR" else None
            )
    return found


def validate_external_image_repository(stack_name):
    """Assert a stack deployed with ExternalImageRepositoryUri uses it and works.

    * the stack created no ImageRepository of its own, and its
      ExternalImageRepositoryUri is the probe's repository (the deploy got as
      far as this only because its ImageBootstrap found every image there);
    * every container-image function of the root and pattern stacks pulls from
      the probe's repository, by digest;
    * the lending package processes end to end (Step 3).
    """
    uri = _ECR_PROBE_REPOSITORIES.get(stack_name)
    if not uri:
        return {
            "success": False,
            "error": "no ECR repository was prepared for this stack",
        }
    role = _ECR_PROBE_DEPLOY_ROLES.get(stack_name)
    if not role:
        return {
            "success": False,
            "error": "no deploy role was recorded for this stack's ECR probe",
        }
    cfn = boto3.client("cloudformation")
    # As the deploy role, like the probe's preparation and cleanup: see
    # _ECR_PROBE_DEPLOY_ROLES for why the build role cannot read these functions.
    try:
        lam = _role_boto_session(role, f"{stack_name}-ecrval").client("lambda")
    except Exception as e:  # noqa: BLE001 - the stack deployed; validation failed
        return {
            "success": False,
            "error": f"could not assume the deploy role to read the functions: {e}",
        }
    if _stack_resource_id(cfn, stack_name, "ImageRepository"):
        return {
            "success": False,
            "error": "the stack created ImageRepository although ExternalImageRepositoryUri is set",
        }
    params = {
        p["ParameterKey"]: p.get("ParameterValue", "")
        for p in cfn.describe_stacks(StackName=stack_name)["Stacks"][0].get(
            "Parameters", []
        )
    }
    if params.get("ExternalImageRepositoryUri") != uri:
        return {
            "success": False,
            "error": (
                f"ExternalImageRepositoryUri is {params.get('ExternalImageRepositoryUri')!r}, "
                f"not {uri}"
            ),
        }
    functions = _stack_image_functions(cfn, lam, stack_name)
    pattern = _stack_resource_id(cfn, stack_name, "PATTERNSTACK")
    if pattern:
        functions.update(_stack_image_functions(cfn, lam, pattern))
    else:
        return {"success": False, "error": "no PATTERNSTACK resource in the stack"}
    problems = judge_external_repository_functions(functions, uri)
    if problems:
        return {"success": False, "error": "; ".join(problems[:5])}
    checked = sum(1 for u in functions.values() if u)
    print(f"✅ {checked} image functions pull from {uri}, by digest")
    processed = test_step3_default_config(stack_name)
    if not processed.get("success"):
        return {
            "success": False,
            "error": f"processing with an external repository: {processed.get('error')}",
        }
    return {"success": True, "ecr_functions_checked": checked}


def _capture_cf_events(result, *stack_names):
    """Snapshot CF failure events from candidate stacks before teardown.

    The APIGW hosting test can fail either in its throwaway IDP stack or in the
    self-contained VPC stack it stands up first; both are deleted in a finally
    block, so events must be captured while the stacks still exist. Passing all
    candidates (and dropping ones that were never created) means the summary
    sees the stack that actually rolled back — previously we only captured the
    IDP stack, so a VPC-creation failure surfaced as "<stack> does not exist".
    """
    events = []
    for name in stack_names:
        try:
            stack_events = get_cloudformation_logs(name)
        except Exception as e:  # noqa: BLE001
            stack_events = [{"error": f"Exception: {str(e)}", "stack_name": name}]
        # get_cloudformation_logs returns a single {"error": ...} entry when a
        # stack doesn't exist; keep only real failure events so a genuine
        # rollback in a sibling stack isn't buried under "does not exist" noise.
        real = [e for e in stack_events if "error" not in e]
        events.extend(real)
    # If every candidate yielded only "does not exist"/errors, keep a note so
    # the summary can say evidence was unavailable rather than showing nothing.
    result["cf_events"] = events or [
        {"error": "No CloudFormation events captured", "stacks": list(stack_names)}
    ]

    # Snapshot the failing nested CodeBuild build's error + log tail NOW, for the
    # same reason as the events above: resolving the project requires the nested
    # stack to still exist, and teardown deletes it. Without this the summary can
    # only ever report "CodeBuild failed with status: FAILED".
    if events:
        try:
            details = get_codebuild_failure_details(stack_names[0], events)
            if details:
                result["codebuild_failures"] = details
                print(f"✅ Captured {len(details)} CodeBuild failure detail(s)")
        except Exception as e:  # noqa: BLE001
            print(f"⚠️ Could not capture CodeBuild failure detail: {e}")


# ---------------------------------------------------------------------------
# Deployment-variant probe framework
#
# A "probe" is a self-contained *deploy-a-config-variant + smoke-check-its-
# distinguishing-feature* unit: it stands up its OWN throwaway IDP stack with a
# set of extra CloudFormation parameters, runs a validator against the deployed
# stack, and tears the stack down in a finally — all concurrently with the
# primary functional suite (Steps 3-12, which run on ONE default-hosting stack).
#
# This is a table of Probe(...) rows that a concurrent launcher iterates. Adding
# a new deployment permutation is one table row + a validator, not a copy-pasted
# deploy/validate/cleanup function.
#
# CONSTRAINTS (learned the hard way — see the VPC-quota incident in
# scripts/sdlc/docs/CI_TEST_COVERAGE.md):
#   * Probes are DEPLOY + FEATURE-SMOKE ONLY, not full functional coverage. A
#     variant can deploy clean yet still have a doc-processing regression that
#     only the primary suite would catch. Keep that expectation explicit.
#   * Each concurrent probe deploys a FULL IDP stack (+ IAM role/boundary) at
#     the same time as the primary suite and any other in-flight pipeline. That
#     is bounded stack/IAM quota, so fan-out is capped at
#     DEFAULT_PROBE_MAX_CONCURRENCY.
#   * VPC-requiring variants (jobsapi, PRIVATE hosting) do NOT create a VPC per
#     run anymore. A single PERSISTENT test VPC is owned by the pipeline stack
#     (scripts/sdlc/cfn/codepipeline-s3.yml, CreateTestVpc) and passed to every
#     run via env vars (IDP_TEST_VPC_ID / IDP_TEST_PRIVATE_SUBNET_IDS /
#     IDP_TEST_LAMBDA_SG_ID / IDP_TEST_APIGW_VPCE_ID). Probes REFERENCE it
#     (never mutate/create/destroy it), so VPCs no longer bound probe
#     concurrency and the 5-VPC quota is never approached. If those env vars are
#     unset (CreateTestVpc=false), a requires_vpc probe SKIPS itself with a note.
# ---------------------------------------------------------------------------

# name:         human-readable label (summary + AI failure analysis).
# stack_suffix: appended to the generated stack name (e.g. "apigw" ->
#               "idp-MMDD-HHMMSS-apigw"); keep short and DNS/CFN-safe.
# deploy_params: dict of EXTRA CFN parameter key->value merged into the deploy
#               (PermissionsBoundaryArn is added automatically). VPC params are
#               NOT listed here — set requires_vpc and they are injected at
#               runtime from the persistent-test-VPC env vars.
# validate_fn:  callable(stack_name) -> {"success": bool, ...}; asserts the
#               variant's distinguishing feature (endpoint type, reachable URL,
#               API responds, ...). Must not raise for an expected failure —
#               return {"success": False, "error": ...} instead.
# requires_vpc: True if the variant needs the persistent test VPC. Its
#               DeployInVPC/VpcId/PrivateSubnetIds/LambdaSubnetIds/
#               LambdaSecurityGroupId/ApiGatewayVpcEndpointId params are injected
#               from env at runtime; the probe skips (not fails) if the VPC env
#               vars are absent.
# prepare_fn:   optional callable(stack_name, deploy_role_arn, ProbePreparation),
#               run after the probe's IAM pre-stack and before its deploy, for a
#               probe that must create something of its own first (the ECR
#               repository probe). Such a probe's pre-stack also holds a deploy
#               role this build may assume, and what it creates is removed by
#               ProbePreparation.cleanup once the stack is deleted.
Probe = namedtuple(
    "Probe",
    [
        "name",
        "stack_suffix",
        "deploy_params",
        "validate_fn",
        "requires_vpc",
        "prepare_fn",
    ],
    defaults=[False, None],
)

# Max concurrent probes. Each probe deploys a FULL IDP stack concurrently with
# the primary suite's stack AND any other in-flight pipeline. VPCs NO LONGER
# bound this (a single persistent pipeline-owned test VPC is shared read-only —
# see the framework header), so the cap only guards bounded stack/IAM quota. Set
# high enough to run every default probe in parallel; override with
# IDP_PROBE_MAX_CONCURRENCY.
DEFAULT_PROBE_MAX_CONCURRENCY = 9

# Seconds of launch stagger PER probe index (probe i waits i * this before its
# deploy). Spreads the concurrent CreateLogGroup/CreateProject/CreatePolicy burst
# that drives the AWS control-plane races (_TRANSIENT_DEPLOY_RACES + IAM rate
# limit) so the same resource types across stacks don't overlap their create
# windows. 120s per launch index, so the LAST probe starts (probes - 1) × 120s late
# — negligible against a ~30-min deploy, and it prevents the burst rather than
# recovering from it. Only applies when probes actually run (the weekly
# variant-probe schedule, or IDP_RUN_PROBES=true). 0 disables.
DEFAULT_PROBE_LAUNCH_STAGGER_SECS = 120


def _resolve_probe_launch_stagger():
    """Per-index probe launch stagger (secs) from IDP_PROBE_LAUNCH_STAGGER_SECS.

    Non-negative float; malformed/negative → default. 0 = no stagger (all probes
    launch at once, the pre-mitigation behavior).
    """
    raw = get_env_var(
        "IDP_PROBE_LAUNCH_STAGGER_SECS", str(DEFAULT_PROBE_LAUNCH_STAGGER_SECS)
    )
    try:
        secs = float(raw)
    except (TypeError, ValueError):
        print(
            f"⚠️ Invalid IDP_PROBE_LAUNCH_STAGGER_SECS={raw!r}; "
            f"using default {DEFAULT_PROBE_LAUNCH_STAGGER_SECS}"
        )
        return float(DEFAULT_PROBE_LAUNCH_STAGGER_SECS)
    return secs if secs >= 0 else float(DEFAULT_PROBE_LAUNCH_STAGGER_SECS)


# The probe table. The primary suite (Steps 3-12) still runs separately on ONE
# default-hosting (CloudFront) stack; these are ADDITIONAL deploy+smoke probes
# of alternative deployment permutations, each on its own throwaway stack.
PROBE_VARIANTS = [
    # An image repository the customer owns (ExternalImageRepositoryUri). The
    # probe creates an ECR repository of its own, publishes this checkout into it
    # with `idp-cli publish --ecr-repository` under a prefix of its own, deploys
    # that publish's template with `idp-cli deploy --ecr-repository`, checks every
    # image function pulls from the repository by digest and processes the
    # lending package, and deletes the repository with its images and the
    # publish's objects once the stack is gone. First in the table, so it starts
    # with no launch stagger: it is the longest probe, and its first part is a
    # publish rather than the stack-create burst the stagger spreads.
    Probe(
        name="Own ECR repository (ExternalImageRepositoryUri)",
        stack_suffix="ecrrepo",
        deploy_params={},
        validate_fn=validate_external_image_repository,
        requires_vpc=False,
        prepare_fn=prepare_ecr_repository_probe,
    ),
    # No VPC. GLOBAL visibility = regional internet-facing REST API serving the
    # SPA as an S3 proxy. Asserts REGIONAL endpoint, ApplicationWebURL is the
    # execute-api /api URL, and a real HTTP GET returns 200.
    Probe(
        name="APIGateway hosting (GLOBAL, no VPC)",
        stack_suffix="apigw",
        deploy_params={
            "WebUIHosting": "APIGateway",
            "ApiGatewayVisibility": "GLOBAL",
        },
        validate_fn=validate_apigw_global_hosting,
    ),
    # WAFv2 IP allow-list (no VPC). A non-default WAFAllowedIPv4Ranges creates a
    # REGIONAL WebACL (DefaultAction=Block + allow-list) associated with the API
    # stage. Structural check (WebACL exists + associated). Uses APIGateway
    # hosting so there is a REST API stage to associate the WebACL with.
    Probe(
        name="WAF-enabled (IP allow-list, no VPC)",
        stack_suffix="waf",
        deploy_params={
            "WebUIHosting": "APIGateway",
            "ApiGatewayVisibility": "GLOBAL",
            # Any non-default CIDR turns WAF on; 10.0.0.0/8 is arbitrary.
            "WAFAllowedIPv4Ranges": "10.0.0.0/8",
        },
        validate_fn=validate_waf_enabled,
    ),
    # PRIVATE API Gateway hosting (needs the persistent test VPC). The REST API
    # is VPC-only, so CodeBuild can't fetch it — structural check (endpoint type
    # PRIVATE + resource policy present). VPC params injected from env.
    Probe(
        name="APIGateway hosting (PRIVATE, VPC)",
        stack_suffix="apigwpriv",
        deploy_params={
            "WebUIHosting": "APIGateway",
            "ApiGatewayVisibility": "PRIVATE",
        },
        validate_fn=validate_apigw_private_hosting,
        requires_vpc=True,
    ),
    # Jobs REST API (needs the persistent test VPC). EnableJobsApi=true stands
    # up a private API GW + /jobs Lambdas. Structural check (ApiGatewayEndpoint
    # output + the REST API exists). VPC params injected from env. NOTE: this
    # exercises the additive EnableJobsApi CFN parameter on the STANDARD
    # template — NOT the `idp-cli deploy --headless` template transform.
    Probe(
        name="Jobs API (VPC)",
        stack_suffix="jobsapi",
        deploy_params={"EnableJobsApi": "true"},
        validate_fn=validate_jobs_api,
        requires_vpc=True,
    ),
    # OWASP ZAP DAST scan of the deployed UI REST API. Default hosting
    # (CloudFront) → the REST API is REGIONAL/internet-reachable so CodeBuild can
    # scan it (NOT requires_vpc — a PRIVATE API would be unreachable). Its own
    # stack means the Cognito auth-flow flip needed to mint a token is isolated,
    # so it runs fully concurrently. WARN-only (see validate_zap_dast). Gated by
    # IDP_TEST_ZAP (see run_variant_probes filtering in main()).
    Probe(
        name="ZAP DAST scan",
        stack_suffix="zapdast",
        deploy_params={},
        validate_fn=validate_zap_dast,
        requires_vpc=False,
    ),
    # Tenant isolation (TenantIsolationMode=Strict, no VPC). Runs the live
    # tenant-isolation harness (validate_tenant_isolation): two throwaway tenants,
    # cross-tenant read and upload refusals, the strict-mode ingest refusals and the
    # generated per-tenant access points. Its own stack, because Strict changes the
    # Input/Output bucket policies and refuses uploads outside every tenant's
    # prefixes, which the primary suite's default-mode stack must not see. Unlike
    # the structural probes above it processes a real document per tenant, and it
    # creates two IAM roles and one CloudFormation stack of its own, all removed in
    # the harness's finally.
    Probe(
        name="Tenant isolation (Strict, no VPC)",
        stack_suffix="tenancy",
        deploy_params={"TenantIsolationMode": "Strict"},
        validate_fn=validate_tenant_isolation,
        requires_vpc=False,
    ),
    # Both deploy-time OCR projects switched off (issue #2575): the stack an
    # account that denies Bedrock Data Automation or Textract Insights deploys.
    # Asserts neither project exists, the OCR function names no project, and a
    # Pipeline mode document processes end to end.
    Probe(
        name="OCR projects off (no BDA or Textract Insights project)",
        stack_suffix="noocrproj",
        deploy_params={
            "EnableBDAOCRProject": "false",
            "EnableTextractInsightsOCRProject": "false",
        },
        validate_fn=validate_ocr_projects_disabled,
        requires_vpc=False,
    ),
    # PII Anonymization tokenize-and-restore (no stack parameter of its own). The
    # check installs the extension from the checkout on the probe's host, pushes
    # one generated document with synthetic values through a temporary tokenize
    # profile against real Textract and Comprehend, and removes everything it
    # created, including the two buckets the extension's template retains.
    Probe(
        name="PII tokenize and restore",
        stack_suffix="piitok",
        deploy_params={},
        validate_fn=validate_pii_tokenize,
        requires_vpc=False,
    ),
    # --- Adding a future variant: one row + a validator ----------------------
    # deploy_params are extra CFN params; validate_fn is a new
    # callable(stack_name) -> {"success": bool, ...}. Set requires_vpc=True to
    # get the persistent-test-VPC params injected. Remember: DEPLOY +
    # FEATURE-SMOKE only, not full functional coverage. Candidates: BYO S3 VPC
    # endpoint, custom domain, GovCloud (deploy-only where the account allows).
]


def _test_vpc_params(environ: dict | None = None):
    """Resolve the persistent-test-VPC CFN params from env, or None if unset.

    Returns the dict of VPC params a requires_vpc probe must pass, populated
    from the pipeline-stack env vars (IDP_TEST_VPC_ID / IDP_TEST_PRIVATE_SUBNET_IDS
    / IDP_TEST_LAMBDA_SG_ID / IDP_TEST_APIGW_VPCE_ID). Returns None when the
    core ids are absent (CreateTestVpc=false). A requires_vpc probe then SKIPS
    itself; the weekly Terraform VPC and no-CloudFormation runs, which exist to
    deploy into it, refuse instead.
    Subnet lists are passed verbatim as comma-joined
    values — idp-cli's --parameters parser splits only on commas followed by a
    `key=`, so an embedded subnet list survives.
    """
    env = os.environ if environ is None else environ
    vpc_id = env.get("IDP_TEST_VPC_ID", "").strip()
    subnets = env.get("IDP_TEST_PRIVATE_SUBNET_IDS", "").strip()
    sg_id = env.get("IDP_TEST_LAMBDA_SG_ID", "").strip()
    vpce_id = env.get("IDP_TEST_APIGW_VPCE_ID", "").strip()
    if not (vpc_id and subnets and sg_id and vpce_id):
        return None
    return {
        "DeployInVPC": "true",
        "VpcId": vpc_id,
        "PrivateSubnetIds": subnets,
        "LambdaSubnetIds": subnets,
        "LambdaSecurityGroupId": sg_id,
        "ApiGatewayVpcEndpointId": vpce_id,
    }


# One redeploy after a transient-only deploy failure (see
# _is_transient_logs_race). 2 = original attempt + 1 retry; a genuine config
# error fails identically both times and still surfaces.
PROBE_TRANSIENT_MAX_ATTEMPTS = 2


# Known AWS eventual-consistency (control-plane propagation) races that a fresh
# redeploy re-rolls. Each entry is (resource_type, reason_substring, statuses)
# matched case-insensitively on reason against an event whose status is in
# statuses. These are the ONLY failures retried: they are non-deterministic (a
# clean redeploy usually passes), whereas a real config/permission/template error
# fails IDENTICALLY every time and must surface, not be masked. Verified from
# real CI runs:
#   * LogGroup: an AWS::Logs::LogGroup with RetentionInDays makes CFN issue
#     CreateLogGroup then PutRetentionPolicy; under heavy concurrent stack
#     creation (~250 log groups at once) CWL isn't read-your-write consistent, so
#     the second call hits the not-yet-propagated group → "does not exist".
#   * CodeBuild service role: a nested stack's AWS::CodeBuild::Project is created
#     right after its service role; IAM role/trust-policy propagation is
#     eventually consistent, so CodeBuild's CreateProject trust validation
#     occasionally races the new role → "is not authorized to perform:
#     sts:AssumeRole on service role ... trust policy configured".
#   * S3 bucket-config OperationAborted: S3 permits only one conditional
#     bucket-config write at a time, so concurrent CFN operations on the same
#     bucket (notification config vs bucket policy vs auto-delete) collide →
#     "A conflicting conditional operation is currently in progress". Seen as a
#     DELETE_FAILED during rollback, which wedges the stack in ROLLBACK_FAILED.
#     This is now fixed at the source (retry ladder + best-effort delete +
#     DependsOn ordering in template.yaml); the entry remains as a backstop for
#     any other bucket-config resource that hits the same S3 constraint.
_TRANSIENT_DEPLOY_RACES = (
    ("AWS::Logs::LogGroup", "does not exist", ("CREATE_FAILED",)),
    ("AWS::CodeBuild::Project", "sts:assumerole on service role", ("CREATE_FAILED",)),
    (
        "Custom::S3BucketNotification",
        "conflicting conditional operation",
        ("CREATE_FAILED", "DELETE_FAILED", "UPDATE_FAILED"),
    ),
)


def _is_transient_deploy_race(result):
    """True iff the deploy rolled back on a KNOWN transient AWS-consistency race.

    NOT a blanket "retry any rollback": matched tightly to resource type +
    message + status (see _TRANSIENT_DEPLOY_RACES) so genuine
    config/permission/template errors — which fail identically on a redeploy —
    still surface. Requirements:
      * failure_type must be "deploy" (never a validation failure), and
      * some captured event matches a known-racy (resource type, reason
        substring, status) triple. Most races are CREATE_FAILED on the
        initiating resource; collateral rolled-back resources carry "Resource
        creation cancelled", which this deliberately does NOT match. A few
        (S3 bucket-config conflicts) surface as DELETE_FAILED mid-rollback, so
        the matchable statuses are per-entry rather than CREATE_FAILED-only.
    """
    if result.get("failure_type") != "deploy":
        return False
    for ev in result.get("cf_events") or []:
        if not isinstance(ev, dict):
            continue
        status = ev.get("status")
        rtype = ev.get("resource_type")
        reason = (ev.get("reason") or "").lower()
        for race_type, race_substr, race_statuses in _TRANSIENT_DEPLOY_RACES:
            if rtype == race_type and status in race_statuses and race_substr in reason:
                return True
    return False


# Back-compat alias: the CWL-race-only name kept so existing call sites/tests
# that reference it continue to work while the detector now covers more races.
_is_transient_logs_race = _is_transient_deploy_race


def _run_probe_attempt(probe, admin_email, template_url, vpc_params):
    """One deploy+validate+teardown attempt for a probe (fresh stack + IAM).

    Generates its OWN stack name and creates/deletes its own IAM so that a retry
    reuses no names and leaves nothing behind — cleanup always runs in finally.
    Returns the same result-dict shape as deploy_and_test_probe.
    """
    stack_name = f"{generate_stack_name()}-{probe.stack_suffix}"
    result = {"stack_name": stack_name, "success": False, "probe": probe.name}
    prepare_fn = getattr(probe, "prepare_fn", None)
    prep = ProbePreparation() if prepare_fn else None
    deploy_role_arn = None
    try:
        # Probes share ONE account-wide boundary policy rather than creating one
        # each, which keeps iam:CreatePolicy out of a concurrent sweep's burst.
        # They cannot skip the boundary: the service role only permits
        # iam:CreateRole for roles carrying exactly this ARN, so a deploy through
        # it with an empty PermissionsBoundaryArn is denied on its first role.
        if prep is None:
            role_arn, boundary_arn = create_iam_resources(
                stack_name, shared_boundary=True
            )
        else:
            role_arn, boundary_arn, deploy_role_arn = (
                _create_probe_iam_with_deploy_role(stack_name)
            )
        if not role_arn or not boundary_arn:
            raise Exception(f"Failed to create IAM resources for probe {probe.name!r}")
        if prep is not None:
            print(f"Probe [{probe.name}]: preparing...")
            prepare_fn(stack_name, deploy_role_arn, prep)
            result.update(prep.details or {})

        # idp-cli --parameters takes ONE comma-separated key=value string. The
        # probe's extra params, then any injected VPC params. idp-cli's parser
        # splits only on commas preceding a `key=`, so the comma-joined subnet
        # list is safe.
        merged = {**probe.deploy_params, **((prep and prep.deploy_params) or {})}
        merged.update(vpc_params)
        # Must equal the service role's CreatedRolePermissionsBoundaryArn.
        param_pairs = [f"PermissionsBoundaryArn={boundary_arn}"]
        param_pairs += [f"{k}={v}" for k, v in merged.items()]
        params = ",".join(param_pairs)
        url = (prep and prep.template_url) or template_url
        extra = " ".join(shlex.quote(a) for a in ((prep and prep.deploy_args) or []))
        cmd = (
            f"idp-cli deploy --stack-name {stack_name} --template-url {url} "
            f"--admin-email {admin_email} --wait --role-arn {role_arn} "
            f'--parameters "{params}"' + (f" {extra}" if extra else "")
        )
        print(f"Probe [{probe.name}]: deploying stack {stack_name}...")
        run_command(cmd, timeout=3 * 3600)

        status = run_command(
            f"aws cloudformation describe-stacks --stack-name {stack_name} "
            "--query 'Stacks[0].StackStatus' --output text"
        )
        if "COMPLETE" not in status.stdout:
            result["error"] = f"Deploy status: {status.stdout.strip()}"
            result["failure_type"] = "deploy"
            _capture_cf_events(result, stack_name)
            return result

        validation = probe.validate_fn(stack_name)
        result.update(validation)
        if not validation.get("success"):
            result["failure_type"] = "test"
        return result
    except Exception as e:  # noqa: BLE001
        print(f"❌ Probe [{probe.name}] exception: {e}")
        result["error"] = str(e)
        result["failure_type"] = "deploy"
        _capture_cf_events(result, stack_name)
        return result
    finally:
        # A probe's IAM teardown findings are printed by the verification but do
        # NOT change its verdict: a probe uses the shared boundary policy, so it
        # creates no per-run policy of its own, and in CI probes run only on the
        # weekly variant-probe schedule. A stack delete that did not complete
        # does (issue #2753): the stack, and the -iam stack kept for it, stand.
        # So does a resource the probe created beside its stack and could not
        # remove (prep.cleanup): nothing else in the build would ever remove it.
        if prep is None:
            _fold_stack_delete_failure(
                result, cleanup_stack({"stack_name": stack_name})
            )
        else:
            before = _probe_cleanup_recorder(prep)
            teardown = cleanup_stack(
                {"stack_name": stack_name}, before_iam_cleanup=before
            )
            _fold_stack_delete_failure(result, teardown)
            _fold_probe_resource_findings(result, before.findings)


class _probe_cleanup_recorder:
    """``prep.cleanup`` as cleanup_stack's ``before_iam_cleanup``, keeping what it
    returned so the probe's verdict can take it. ``findings`` is None when it was
    never called (the stack was left standing, which is reported on its own)."""

    def __init__(self, prep):
        self.prep = prep
        self.findings = None

    def __call__(self):
        try:
            self.findings = list(self.prep.cleanup() or []) if self.prep.cleanup else []
        except Exception as e:  # noqa: BLE001 - a finding, like the others
            self.findings = [f"the probe's own resources were not removed: {e}"]
        return self.findings


def _fold_probe_resource_findings(result, findings):
    """Fail ``result`` when the probe's own resources were not removed."""
    if not findings:
        return
    result["success"] = False
    detail = "; ".join(findings)
    earlier = result.get("error")
    result["error"] = f"{earlier}; teardown: {detail}" if earlier else detail
    result.setdefault("failure_type", "teardown")


def _create_probe_iam_with_deploy_role(stack_name):
    """A probe's `-iam` pre-stack that also holds a deploy role this build may
    assume: (service role ARN, boundary ARN, deploy role ARN), or Nones.

    The pre-stack is the one a Terraform run creates (create_iam_resources with
    terraform_deployer_arn): the customer service-role template unchanged, plus
    a sibling carrying the same grants and trusting only this build. The stack
    is deployed through the service role, as every probe's is; the sibling is
    for what the probe does itself."""
    deploy_role_arn, boundary_arn = create_iam_resources(
        stack_name,
        shared_boundary=True,
        terraform_deployer_arn=_caller_principal_arn(),
    )
    if not deploy_role_arn or not boundary_arn:
        return None, None, None
    outputs = (
        boto3.client("cloudformation")
        .describe_stacks(StackName=f"{stack_name}-iam")["Stacks"][0]
        .get("Outputs", [])
    )
    service_role_arn = next(
        (o["OutputValue"] for o in outputs if o["OutputKey"] == "ServiceRoleArn"), None
    )
    if not service_role_arn or not _wait_until_assumable(deploy_role_arn):
        return None, None, None
    return service_role_arn, boundary_arn, deploy_role_arn


def _fold_stack_delete_failure(result, teardown):
    """Fail ``result`` when its stack's delete did not complete.

    ``teardown`` is cleanup_stack's TeardownFindings. The stack's finding is
    appended to any error the result already carries, and an earlier
    failure_type is kept, since the deploy or test failure came first.
    ``stack_left_standing`` is set so that no retry replaces this result.
    """
    finding = getattr(teardown, "stack_finding", "")
    if getattr(teardown, "stack_deleted", True) or not finding:
        return
    result["success"] = False
    result["stack_left_standing"] = True
    earlier = result.get("error")
    result["error"] = f"{earlier}; teardown: {finding}" if earlier else finding
    result.setdefault("failure_type", "teardown")


def deploy_and_test_probe(probe, admin_email, template_url):
    """Deploy + validate + tear down ONE deployment-variant probe.

    Stands up a throwaway IDP stack with the probe's extra CFN params (plus, for
    requires_vpc probes, the persistent-test-VPC params from env), runs its
    validator, and ALWAYS tears the stack down (finally). Runs on its own pool
    thread and opts that thread out of the primary suite's abort
    machinery (_thread_local.never_abort) so the primary suite's deadline kill sweep
    cannot terminate this independent-stack deploy mid-flight. CF failure events
    are captured before teardown so the AI summary can name the root cause.

    A requires_vpc probe with no test-VPC env vars configured returns a SKIPPED
    result (success=True, skipped=True) — it is absent infra, not a failure.

    A deploy that rolls back on the KNOWN-TRANSIENT CloudWatch Logs create
    consistency race (_is_transient_logs_race) is retried ONCE on a fresh stack;
    every other failure (validation, or any other deploy error) returns
    immediately without retry so real regressions surface fast.

    Returns a result dict shaped like the primary suite's:
    {"stack_name", "success", "probe", ["error", "failure_type", "skipped", ...]}.
    """
    _thread_local.never_abort = True

    # Resolve VPC params up front so a requires_vpc probe skips cleanly (before
    # creating any IAM/stack) when the persistent test VPC isn't configured.
    vpc_params = {}
    if probe.requires_vpc:
        vpc_params = _test_vpc_params()
        if vpc_params is None:
            msg = (
                f"Probe [{probe.name}] SKIPPED — requires the persistent test "
                "VPC but IDP_TEST_* env vars are unset (CreateTestVpc=false)"
            )
            print(f"⏭️  {msg}")
            return {
                "stack_name": f"<{probe.stack_suffix} probe>",
                "success": True,
                "skipped": True,
                "probe": probe.name,
                "detail": msg,
            }

    result = None
    for attempt in range(1, PROBE_TRANSIENT_MAX_ATTEMPTS + 1):
        result = _run_probe_attempt(probe, admin_email, template_url, vpc_params)
        if result.get("success"):
            return result
        # Retry ONLY the tightly-scoped CWL create race, and only if attempts
        # remain. The prior attempt's stack + IAM are already torn down (its
        # finally), so the retry is a clean, independent redeploy.
        # Never when that stack's delete did not complete: a retry's result would
        # replace this one, and the stack left standing would go unreported.
        if (
            attempt < PROBE_TRANSIENT_MAX_ATTEMPTS
            and _is_transient_logs_race(result)
            and not result.get("stack_left_standing")
        ):
            print(
                f"♻️ Probe [{probe.name}] hit the transient CloudWatch Logs "
                f"create-consistency race (attempt {attempt}/"
                f"{PROBE_TRANSIENT_MAX_ATTEMPTS}); redeploying a fresh stack once..."
            )
            result["retried_transient_logs_race"] = True
            continue
        return result
    return result


def resolve_probe_concurrency(num_probes):
    """Resolve the probe fan-out cap from IDP_PROBE_MAX_CONCURRENCY.

    Clamped to [1, num_probes]: never spins up more workers than there are
    probes, and a malformed/<=0 override falls back to the conservative
    default rather than deploying an unbounded number of concurrent stacks.
    """
    raw = get_env_var("IDP_PROBE_MAX_CONCURRENCY", str(DEFAULT_PROBE_MAX_CONCURRENCY))
    try:
        cap = int(raw)
    except (TypeError, ValueError):
        print(
            f"⚠️ Invalid IDP_PROBE_MAX_CONCURRENCY={raw!r}; "
            f"using default {DEFAULT_PROBE_MAX_CONCURRENCY}"
        )
        cap = DEFAULT_PROBE_MAX_CONCURRENCY
    if cap < 1:
        cap = DEFAULT_PROBE_MAX_CONCURRENCY
    return max(1, min(cap, num_probes))


def run_variant_probes(admin_email, template_url, probes=None, results=None):
    """Run the deployment-variant probes concurrently, capped at the quota budget.

    Intended to run on its OWN supervisor thread so its probe deploys overlap
    the primary suite's ~30m deploy (the caller in main() submits it to a
    single-worker executor). Internally it fans out to at most
    IDP_PROBE_MAX_CONCURRENCY probes at a time — the budget that bounds how many
    full IDP stacks deploy at once (VPCs no longer bound this: VPC-requiring
    probes share one persistent pipeline-owned test VPC read-only).

    Each probe deploys/validates/tears-down its own throwaway stack and opts out
    of the suite's abort independently, so one probe failing (or the primary suite
    failing or passing its deadline) never affects the others. Returns a list of per-probe result dicts
    (order not significant; each carries its own "probe" label; VPC-requiring
    probes with no test VPC configured come back skipped=True).

    `results`, when given, is the list each finished probe is appended to as it
    finishes, so a caller that stops waiting (join_variant_probes at its
    deadline) still holds the probes that completed.
    """
    probes = PROBE_VARIANTS if probes is None else probes
    # The ZAP DAST probe is individually gateable (it needs Docker/PrivilegedMode
    # and pulls the ZAP image); default on, set IDP_TEST_ZAP=false to skip it
    # without disabling the other probes.
    if get_env_var("IDP_TEST_ZAP", "true").lower() != "true":
        skipped = [p.name for p in probes if p.stack_suffix == "zapdast"]
        probes = [p for p in probes if p.stack_suffix != "zapdast"]
        for name in skipped:
            print(f"⏭️  Skipping probe [{name}] (IDP_TEST_ZAP=false)")
    if not probes:
        print("ℹ️ No deployment-variant probes configured")
        return [] if results is None else results

    cap = resolve_probe_concurrency(len(probes))
    print(
        f"🚀 Launching {len(probes)} deployment-variant probe(s) "
        f"(max {cap} concurrent) alongside the primary suite..."
    )
    for p in probes:
        print(f"   • {p.name} (stack suffix -{p.stack_suffix})")

    # Stagger probe launches so the primary suite + N probes don't all fire
    # their CreateLogGroup / CreateProject bursts at the same instant. These
    # deploys hit two AWS control-plane eventual-consistency races
    # (_TRANSIENT_DEPLOY_RACES: CWL "log group does not exist";
    # CodeBuild "sts:AssumeRole on service role" trust propagation) whose
    # probability rises with concurrent-create burst load. Spreading launches by
    # a few seconds each flattens the burst and AVOIDS the race up front — much
    # cheaper than the rollback + teardown + retry it would otherwise trigger.
    # Probability reducer, NOT a guarantee (a single stack can still race), so
    # the one-shot retry stays as the backstop. Tunable/disable via
    # IDP_PROBE_LAUNCH_STAGGER_SECS (0 = simultaneous, old behavior).
    stagger = _resolve_probe_launch_stagger()

    def _staggered_deploy(probe, launch_index):
        if stagger and launch_index:
            time.sleep(launch_index * stagger)
        return deploy_and_test_probe(probe, admin_email, template_url)

    results = [] if results is None else results
    # No `with`: match the primary suite's pattern — shutdown(wait=True) in a
    # finally, never an implicit join that could burn the job timeout.
    executor = ThreadPoolExecutor(max_workers=cap)
    try:
        futures = {
            executor.submit(_staggered_deploy, probe, i): probe
            for i, probe in enumerate(probes)
        }
        for future in as_completed(futures):
            probe = futures[future]
            try:
                results.append(future.result())
            except Exception as e:  # noqa: BLE001
                # deploy_and_test_probe already catches its own exceptions, so
                # this is a last-resort guard (e.g. the thread died) — record a
                # failure rather than losing the probe from the summary.
                print(f"❌ Probe [{probe.name}] supervisor exception: {e}")
                results.append(
                    {
                        "stack_name": f"<{probe.stack_suffix} probe>",
                        "success": False,
                        "error": str(e),
                        "failure_type": "deploy",
                        "probe": probe.name,
                    }
                )
    finally:
        executor.shutdown(wait=True)
    return results


#: The stack states an in-place update can start from. Any other settled state
#: needs an operator first, so the update reports it instead of trying.
_UX_NIGHTLY_UPDATABLE_STATUSES = frozenset(
    {"CREATE_COMPLETE", "UPDATE_COMPLETE", "UPDATE_ROLLBACK_COMPLETE"}
)
#: Where update_ux_nightly_stack decided its outcome, as the summary row names it.
_UX_NIGHTLY_PHASES = frozenset({"precheck", "iam", "stack", "thread"})
#: A CloudFormation StackStatus in the only shape the summary row prints one.
_UX_NIGHTLY_STATUS_RE = re.compile(r"[A-Z_]{1,64}")
#: CloudFormation's answer to an update that would change nothing. On the -iam
#: refresh it arrives as an exception, and from `idp-cli deploy` as a non-zero exit
#: whose output carries it, which is the night the stack is already current.
_UX_NIGHTLY_NO_UPDATES = "No updates are to be performed"
#: The summary row for each outcome: the status row() renders it with, and fixed
#: text whose slots are filled only from sanitised fields, so no exception text or
#: URL can reach the table the GitLab job reads its verdict from. Keyed by state,
#: or by state and reason for a skip.
_UX_NIGHTLY_ROW_TEXT = {
    "updated": (
        "passed",
        "Updated in place to tonight's template — {status} in {minutes} min",
    ),
    "up_to_date": ("passed", "Already on tonight's template — nothing to update"),
    "not_requested": ("skipped", "Not updated — not a scheduled develop run"),
    "skipped/not_deployed": (
        "skipped",
        "Not updated — the stack is not deployed in this account",
    ),
    "skipped/busy": (
        "skipped",
        "Not updated — another operation was in progress ({status})",
    ),
    "skipped/boundary_not_its_own": (
        "warning",
        "Not updated — its permissions boundary is neither its own nor the shared one",
    ),
    "failed": (
        "warning",
        "Update did not complete — {status} after {minutes} min ({phase})",
    ),
    "running": (
        "warning",
        "Still updating when the run ended — {minutes} min so far; "
        "CloudFormation carries on",
    ),
    "not_started": ("cancelled", "Not started (publish failed)"),
}
_UX_NIGHTLY_UNREPORTED_ROW = ("cancelled", "Not reported")


def read_ci_run_options(path: str = CI_RUN_OPTIONS_FILE) -> dict:
    """The options integration_test_deployment.py wrote at the zip root, or {}.

    Fail-closed by construction. A missing, unreadable or malformed file, or one
    holding anything but a JSON object, reads as no options, and no options is a
    run that leaves the review stack alone.

    The file also carries ``iac``, which selects a Terraform run (iac_mode), and
    for that field no options means CloudFormation. That default is safe only
    because the GitLab job makes a failed write fatal on a Terraform schedule
    (integration_test_deployment.main): a Terraform schedule whose file went
    missing would otherwise run, and report, the CloudFormation suite.
    """
    try:
        with open(path, encoding="utf-8") as handle:
            options = json.load(handle)
    except (OSError, ValueError):
        return {}
    return options if isinstance(options, dict) else {}


#: What Step 12 tells scripts/test_api_rbac.py: ``1`` for the real createUser[Admin]
#: create, ``0`` for the validation-only call. Unset (a run by hand), the harness
#: keeps making the real create.
RBAC_REAL_CREATE_ENV = "IDP_RBAC_REAL_CREATE"


def rbac_real_create_option(options: dict) -> bool:
    """Whether the run options ask for the RBAC matrix's real createUser create.

    Only an explicit ``True`` counts, which integration_test_deployment writes only
    on a scheduled pipeline carrying ``IDP_RBAC_REAL_CREATE=true`` (the nightly
    primary schedule). A missing file, a missing key or any other value is the
    validation-only call, so a run that cannot say it is the nightly does not send
    an invitation email.
    """
    return isinstance(options, dict) and options.get("rbac_real_create") is True


def ux_nightly_update_requested(options: dict, environ: dict | None = None) -> bool:
    """Whether this run updates UX_NIGHTLY_STACK_NAME in place.

    Only the nightly schedule on develop does. The MR and develop buttons run the
    same build, and the review stack must neither take a template from an unmerged
    branch nor move twice in a night, so the pipeline source and the ref both have
    to say so. UX_NIGHTLY_DISABLE_ENV set to a false or an empty value in the
    build's environment turns the update off without a commit (its comment says
    where it lasts); unset, the schedule decides.

    The weekly variant-probe schedule is also a scheduled run of develop, and its
    options say ``variant_probes``. It leaves the review stack alone, so the stack
    still moves once a night, and the probe run does not add that stack's update
    to the burst its own probe stacks already make.

    A weekly region run leaves it alone too. Its options say ``region_run``, and
    the build itself is outside PRIMARY_CI_REGION, where the review stack is not.
    Either is enough.

    So does a Terraform run (options ``iac``, or IDP_IAC in the build's
    environment): it is a scheduled run of develop too, and the review stack is a
    CloudFormation stack the nightly moves.

    And so does the weekly load-probe run (options ``load_probe``): it updates its
    own long-lived stack, LOAD_PROBE_STACK_NAME, and nothing else.
    """
    env = os.environ if environ is None else environ
    switch = str(env.get(UX_NIGHTLY_DISABLE_ENV, "true")).strip().lower()
    if switch in ("", "0", "false", "no", "off"):
        return False
    return (
        isinstance(options, dict)
        and options.get("pipeline_source") == "schedule"
        and options.get("ref") == "develop"
        and options.get("variant_probes") is not True
        and not options.get("region_run")
        and region_run(env) is None
        and str(options.get("iac") or "").strip().lower() != IAC_TERRAFORM
        and not terraform_run(env)
        and options.get("terraform_migration") is not True
        and not terraform_migration_mode(env)
        and options.get("terraform_upgrade") is not True
        and not terraform_upgrade_mode(env)
        and options.get("terraform_no_cloudformation") is not True
        and not terraform_no_cloudformation_mode(env)
        and options.get("cfn_upgrade") is not True
        and not cfn_upgrade_mode(env)
        and not load_probe_options(options)
    )


def _is_stack_gone(exc: Exception) -> bool:
    """Whether a DescribeStacks failure says the stack does not exist.

    CloudFormation answers a missing stack with the code ValidationError and a
    message saying the stack "does not exist", and both are required here.
    ValidationError is its catch-all 400, so a malformed request carries the same
    code, and only the message says the stack is absent. Every other failure, a
    throttle or a denial included, is not an answer about it.
    """
    return _aws_error_code(exc) == "ValidationError" and "does not exist" in str(exc)


def _described_parameter(stack: dict, key: str) -> str:
    """One parameter's value off a DescribeStacks entry, or "" when it has none."""
    for parameter in stack.get("Parameters") or []:
        if parameter.get("ParameterKey") == key:
            return str(parameter.get("ParameterValue") or "")
    return ""


def update_ux_nightly_stack(template_url: str, stack_name: str | None = None) -> dict:
    """Update a long-lived stack in place to tonight's template. Never raises.

    `stack_name` defaults to UX_NIGHTLY_STACK_NAME; the load-probe run passes
    LOAD_PROBE_STACK_NAME (ensure_load_probe_stack).

    The thread main() submits beside the primary suite on the scheduled run. The
    stack is long-lived and shared, so two rules shape everything here: it only
    ever moves the stack forward, and nothing it does can reach the run's verdict.

    So it opts its thread out of the deadline kill sweep, because the primary
    suite's abort must not kill an update of a different stack mid-flight. It deletes
    nothing and calls none of this module's teardown paths, because the stack has
    to outlive every run, and it never disables the stack's CloudFront
    distribution, which the stack serves its web UI from. Its result is a counts-only outcome for
    ux_nightly_row, and an unexpected exception anywhere is one more outcome,
    `failed` in phase `thread`, rather than a traceback in a worker.

    Before deploying it checks two things idp-cli does not. The stack must be
    settled, because `idp-cli deploy` against a stack with an operation in progress
    switches to monitoring it, and can exit 0 without applying tonight's template. And
    it must run under its own -iam pre-stack and boundary or the shared ones, never
    a run's, because a run's are deleted at that run's teardown. The -iam template
    is then refreshed in place: create_iam_resources is create-only, so the role
    would otherwise never gain a permission granted after the stack was first
    deployed.

    The deploy passes no --custom-config and no --admin-email, which the update
    path does not need; parameters keep their previous values. Success is
    read back off the stack, by status and by LastUpdatedTime, rather than off the
    exit code, since an exit of 0 alone can mean nothing was applied.
    """
    _thread_local.never_abort = True
    name = stack_name or UX_NIGHTLY_STACK_NAME
    started_mono = time.monotonic()
    started_utc = datetime.now(timezone.utc)

    def outcome(
        state: str, reason: str = "", phase: str = "", status: str = ""
    ) -> dict:
        return {
            "state": state,
            "reason": reason,
            "phase": phase,
            "status": status,
            "minutes": round((time.monotonic() - started_mono) / 60, 1),
        }

    iam_stack_name = f"{name}-iam"
    try:
        cf = boto3.client("cloudformation", config=_THROTTLE_RETRY_CONFIG)
        try:
            stack = cf.describe_stacks(StackName=name)["Stacks"][0]
        except Exception as e:  # noqa: BLE001
            if _is_stack_gone(e):
                return outcome("skipped", reason="not_deployed", phase="precheck")
            print(f"⚠️ {name}: could not read the stack: {e}")
            return outcome("failed", phase="precheck")
        status = str(stack.get("StackStatus", ""))
        if status.endswith("_IN_PROGRESS"):
            return outcome("skipped", reason="busy", phase="precheck", status=status)
        if status not in _UX_NIGHTLY_UPDATABLE_STATUSES:
            return outcome("failed", phase="precheck", status=status)

        boundary = _described_parameter(stack, "PermissionsBoundaryArn")
        try:
            iam_stack = cf.describe_stacks(StackName=iam_stack_name)["Stacks"][0]
        except Exception as e:  # noqa: BLE001
            if _is_stack_gone(e):
                return outcome(
                    "skipped", reason="boundary_not_its_own", phase="precheck"
                )
            print(f"⚠️ Could not read {iam_stack_name}: {e}")
            return outcome("failed", phase="precheck")
        created_boundary = _described_parameter(
            iam_stack, "CreatedRolePermissionsBoundaryArn"
        )
        policy_name = boundary.partition(":policy/")[2]
        its_own = policy_name in (
            f"{name}-PermissionsBoundary",
            SHARED_BOUNDARY_POLICY_NAME,
        )
        if not (boundary and created_boundary == boundary and its_own):
            return outcome("skipped", reason="boundary_not_its_own", phase="precheck")

        try:
            with open(
                "iam-roles/cloudformation-management/"
                "IDP-Cloudformation-Service-Role.yaml",
                encoding="utf-8",
            ) as handle:
                body = handle.read()
            cf.update_stack(
                StackName=iam_stack_name,
                TemplateBody=body,
                Capabilities=["CAPABILITY_NAMED_IAM"],
                Parameters=[
                    {
                        "ParameterKey": "CreatedRolePermissionsBoundaryArn",
                        "UsePreviousValue": True,
                    },
                    {
                        "ParameterKey": "ServiceRolePermissionsBoundaryArn",
                        "UsePreviousValue": True,
                    },
                    {
                        "ParameterKey": "ManagedStackNamePrefix",
                        "UsePreviousValue": True,
                    },
                ],
            )
        except Exception as e:  # noqa: BLE001
            if _UX_NIGHTLY_NO_UPDATES not in str(e):
                print(f"⚠️ {iam_stack_name} template not refreshed: {e}")
                return outcome("failed", phase="iam")
        else:
            try:
                cf.get_waiter("stack_update_complete").wait(
                    StackName=iam_stack_name,
                    WaiterConfig={"MaxAttempts": 60, "Delay": 15},
                )
            except Exception as e:  # noqa: BLE001
                print(f"⚠️ {iam_stack_name} update did not complete: {e}")
                return outcome("failed", phase="iam")

        role_arn = _stack_output(cf, iam_stack_name, "ServiceRoleArn")
        if not role_arn:
            print(f"⚠️ {iam_stack_name} has no ServiceRoleArn output")
            return outcome("failed", phase="iam")

        result = run_command(
            f"idp-cli deploy --stack-name {name} "
            f"--template-url {template_url} --role-arn {role_arn} --wait",
            check=False,
            timeout=UX_NIGHTLY_DEPLOY_TIMEOUT_SECONDS,
        )

        after = cf.describe_stacks(StackName=name)["Stacks"][0]
        status = str(after.get("StackStatus", ""))
        updated_at = after.get("LastUpdatedTime")
        if isinstance(updated_at, datetime) and updated_at.tzinfo is None:
            updated_at = updated_at.replace(tzinfo=timezone.utc)
        fresh = isinstance(updated_at, datetime) and updated_at >= started_utc
        if status == "UPDATE_COMPLETE" and fresh:
            return outcome("updated", status=status)
        output = " ".join(f"{result.stdout or ''} {result.stderr or ''}".split())
        if not fresh and (result.returncode == 0 or _UX_NIGHTLY_NO_UPDATES in output):
            return outcome("up_to_date", status=status)
        return outcome("failed", phase="stack", status=status)
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ {name}: update raised {type(e).__name__}: {e}")
        return outcome("failed", phase="thread")


def load_probe_options(options: dict) -> dict:
    """The load-probe request in ci_run_options.json, or {} when there is none.

    Only the load-probe schedule asks for it (IDP_RUN_LOAD_PROBE, written by
    integration_test_deployment.write_ci_run_options), and only a scheduled run
    is honoured. Like the review-stack guard, this is a correctness guard, not a
    security control: an MR-button run executes the MR's own harness.
    """
    if not isinstance(options, dict) or options.get("pipeline_source") != "schedule":
        return {}
    request = options.get("load_probe")
    return request if isinstance(request, dict) and request.get("requested") else {}


def load_probe_stack_refusal(stack_name: str) -> str:
    """Why this build refuses to update and probe `stack_name`, or "" when it may.

    The run updates the stack in place before probing it, so it must be a
    long-lived stack this harness owns: LOAD_PROBE_STACK_NAME, which is in
    SWEEP_EXEMPT_STACK_NAMES. Never the review stack, which nothing but the
    nightly may move, and never an arbitrary stack named on a schedule.
    """
    if stack_name == UX_NIGHTLY_STACK_NAME:
        return f"{stack_name} is the UX review stack; the load probe must not use it"
    if stack_name != LOAD_PROBE_STACK_NAME:
        return (
            f"IDP_LOAD_PROBE_STACK={stack_name!r}: this build only updates and probes "
            f"{LOAD_PROBE_STACK_NAME}, the long-lived stack registered for it"
        )
    return ""


def ensure_load_probe_stack(stack_name: str, template_url: str) -> dict:
    """Bring the long-lived load-probe stack to this run's template. Never raises.

    An existing stack is updated in place exactly as the review stack is
    (update_ux_nightly_stack). A missing one is created the way the primary suite
    creates its stack, under its own -iam pre-stack and boundary, which is the
    shape that update path then accepts, with termination protection on and the
    purpose=load-probe tag. Returns {"state": ..., ...}: created, updated,
    up_to_date, or failed/skipped with a reason.
    """
    cf = boto3.client("cloudformation", config=_THROTTLE_RETRY_CONFIG)
    try:
        cf.describe_stacks(StackName=stack_name)
    except Exception as e:  # noqa: BLE001
        if not _is_stack_gone(e):
            return {"state": "failed", "phase": "precheck", "reason": str(e)[:200]}
        print(f"🆕 {stack_name} does not exist yet: creating it")
        role_arn, boundary_arn = create_iam_resources(stack_name)
        if not role_arn or not boundary_arn:
            return {
                "state": "failed",
                "phase": "iam",
                "reason": "create_iam_resources failed",
            }
        pairs = _primary_param_pairs(boundary_arn, _integration_malware_mode())
        cmd = (
            f"idp-cli deploy --stack-name {stack_name} --template-url {template_url} "
            f"--admin-email {SUPPRESS_INVITE_ADMIN_EMAIL} --role-arn {role_arn} --wait"
            f' --parameters "{",".join(pairs)}"'
        )
        run_command(cmd, check=False, timeout=3 * 3600)
        try:
            status = cf.describe_stacks(StackName=stack_name)["Stacks"][0][
                "StackStatus"
            ]
        except Exception as e2:  # noqa: BLE001
            return {"state": "failed", "phase": "stack", "reason": str(e2)[:200]}
        if status != "CREATE_COMPLETE":
            return {"state": "failed", "phase": "stack", "status": status}
        try:
            cf.update_termination_protection(
                EnableTerminationProtection=True, StackName=stack_name
            )
        except Exception as e3:  # noqa: BLE001
            print(f"⚠️ {stack_name}: termination protection not enabled: {e3}")
        try:  # best effort: tags only on creation, and never fail the run over them
            stack = cf.describe_stacks(StackName=stack_name)["Stacks"][0]
            cf.update_stack(
                StackName=stack_name,
                UsePreviousTemplate=True,
                RoleARN=role_arn,
                Capabilities=[
                    "CAPABILITY_IAM",
                    "CAPABILITY_NAMED_IAM",
                    "CAPABILITY_AUTO_EXPAND",
                ],
                Parameters=[
                    {"ParameterKey": q["ParameterKey"], "UsePreviousValue": True}
                    for q in stack.get("Parameters", [])
                ],
                Tags=[{"Key": "purpose", "Value": "load-probe"}],
            )
            cf.get_waiter("stack_update_complete").wait(
                StackName=stack_name, WaiterConfig={"MaxAttempts": 120, "Delay": 15}
            )
        except Exception as e4:  # noqa: BLE001
            print(f"⚠️ {stack_name}: purpose tag not applied: {e4}")
        return {"state": "created", "status": "CREATE_COMPLETE"}
    return update_ux_nightly_stack(template_url, stack_name=stack_name)


def run_load_probe(request: dict, template_url: str) -> tuple[bool, str]:
    """The load-probe run: bring the stack to this run's template, then probe it.

    Replaces the primary suite, the headless check and the variant probes, the way
    run_terraform_migration does. The verdict is the probe's: green only when the
    stack is current AND the probe passed. A stack that could not be brought to
    this run's template is a red run, because a green probe of old code would
    report on software that no longer ships.
    """
    stack_name = str(request.get("stack") or LOAD_PROBE_STACK_NAME).strip()
    region = str(
        request.get("region") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
    )
    refusal = load_probe_stack_refusal(stack_name)
    if refusal:
        return False, f"❌ load probe refused: {refusal}"
    print(f"🧪 Load-probe run: stack {stack_name} ({region}), template {template_url}")

    stack_outcome = ensure_load_probe_stack(stack_name, template_url)
    print(f"   stack outcome: {stack_outcome}")
    if stack_outcome.get("state") not in ("created", "updated", "up_to_date"):
        return False, (
            f"❌ {stack_name} could not be brought to this run's template "
            f"({stack_outcome}); the probe did not run, so it does not report on old code"
        )

    args = [
        "python3",
        "scripts/sdlc/load_probe.py",
        "--stack-name",
        stack_name,
        "--region",
        region,
        "--cleanup",
        "on-pass",
        "--report-dir",
        LOAD_PROBE_REPORT_DIR,
    ]
    if request.get("decider_arn"):
        args += ["--decision-model-endpoint", str(request["decider_arn"])]
    extra = str(request.get("args") or "").split()
    cmd = " ".join(shlex.quote(a) for a in args + extra)
    probe = run_command(cmd, check=False, timeout=LOAD_PROBE_TIMEOUT_SECONDS)
    ok = probe.returncode == 0

    reports = sorted(pathlib.Path(LOAD_PROBE_REPORT_DIR).glob("*/report.json"))
    report_note = "no report.json was written"
    if reports:
        report_note = f"report {reports[-1]}"
        bucket = os.environ.get("SOURCE_BUCKET", "")
        build_id = os.environ.get("CODEBUILD_BUILD_ID", "")
        if bucket and build_id:
            key = LOAD_PROBE_REPORT_KEY.format(build=build_id.split(":")[-1])
            try:
                boto3.client("s3").put_object(
                    Bucket=bucket, Key=key, Body=reports[-1].read_bytes()
                )
                report_note += f" (uploaded to s3://{bucket}/{key})"
            except Exception as e:  # noqa: BLE001
                report_note += f" (upload failed: {e})"
    tail = "\n".join(
        ((probe.stdout or "") + (probe.stderr or "")).strip().splitlines()[-25:]
    )
    verdict = {0: "passed", 1: "FAILED", 2: "refused (exit 2)"}.get(
        probe.returncode, f"exit {probe.returncode}"
    )
    summary = (
        f"🧪 WEEKLY LOAD PROBE — {stack_name} ({stack_outcome.get('state')} to this run's template): "
        f"probe {verdict}; {report_note}\n\n{tail}"
    )
    return ok, summary


def join_ux_nightly_update(
    future: Future,
    executor: ThreadPoolExecutor,
    *,
    started: float,
    clock: Callable[[], float] = time.monotonic,
    deadline: float = UX_NIGHTLY_JOIN_DEADLINE_SECONDS,
) -> dict:
    """The update's outcome, waiting at most until `deadline` after `started`.

    Counted from main()'s start rather than from this call, so however long the
    primary suite took, the wait never runs past UX_NIGHTLY_JOIN_DEADLINE_SECONDS
    after main() began. CodeBuild's timeout and the GitLab monitor's handoff count
    from earlier starts, so this keeps a slow update from reaching them only within
    the allowance the constant's comment describes. An update still going at the
    deadline is reported as `running` and
    left alone: CloudFormation carries it on server-side, and the thread ends with
    the process at os._exit.

    Never raises, and shuts the executor down without waiting on every path,
    because waiting is the very join this bounds. `clock` is injectable so the
    bound is testable without sleeping.
    """
    remaining = max(0.0, deadline - (clock() - started))
    try:
        outcome = future.result(timeout=remaining)
    except FuturesTimeoutError:
        executor.shutdown(wait=False)
        return {"state": "running", "minutes": round((clock() - started) / 60, 1)}
    except Exception:  # noqa: BLE001
        executor.shutdown(wait=False)
        return {"state": "failed", "phase": "thread"}
    executor.shutdown(wait=False)
    if isinstance(outcome, dict):
        return outcome
    return {"state": "failed", "phase": "thread"}


def probe_run_timeout_shortfall(codebuild=None) -> str | None:
    """Why this build's timeout cannot hold a probe run, or None.

    The template carries the timeout a probe run needs, but the live project keeps
    whatever its stack was last updated to, and a project left short is killed
    mid-join with no summary written. Reading the build's own timeout lets the run
    say so at the start instead. Unreadable (no build id, no permission) is None:
    the check reports a known shortfall, it does not refuse an unknown.

    It cannot see the other half of the prerequisite: a schedule running before
    the buildspec that exports IDP_RUN_PROBES is deployed never enables the
    probes, never reaches this check, and passes green having run none. The only
    sign of that is the summary reporting no probes.
    """
    build_id = os.environ.get("CODEBUILD_BUILD_ID", "")
    if not build_id:
        return None
    try:
        client = codebuild or boto3.client("codebuild")
        minutes = int(
            client.batch_get_builds(ids=[build_id])["builds"][0]["timeoutInMinutes"]
        )
    except Exception as error:  # noqa: BLE001
        print(f"⚠️ Could not read this build's timeout ({error}); not checking it")
        return None
    if minutes >= PROBE_RUN_MIN_TIMEOUT_MINUTES:
        return None
    return (
        f"this build's timeout is {minutes} min, and a probe run needs at least "
        f"{PROBE_RUN_MIN_TIMEOUT_MINUTES}; update the CI account's codepipeline "
        "stack (scripts/sdlc/cfn/codepipeline-s3.yml) before the next probe run"
    )


def join_variant_probes(
    future: Future,
    executor: ThreadPoolExecutor,
    *,
    started: float,
    clock: Callable[[], float] = time.monotonic,
    deadline: float = PROBE_JOIN_DEADLINE_SECONDS,
    finished: list[dict] | None = None,
) -> list[dict]:
    """The probes' results, waiting at most until `deadline` after `started`.

    A supervisor still running at the deadline is reported as one failed entry,
    after the probes in `finished` (the list run_variant_probes appends to as
    each probe completes), rather than waited for: the build would otherwise reach CodeBuild's timeout
    mid-join and be killed before the final summary and failure email exist. Its
    probe stacks are left to the startup reapers, and its threads end with the
    process at os._exit. A supervisor that died is reported the same way.

    Never raises, and shuts the executor down without waiting on every path.
    `clock` is injectable so the bound is testable without sleeping.
    """
    remaining = max(0.0, deadline - (clock() - started))
    try:
        results = future.result(timeout=remaining)
    except FuturesTimeoutError:
        executor.shutdown(wait=False)
        minutes = round((clock() - started) / 60, 1)
        return list(finished or []) + [
            {
                "stack_name": "<probe supervisor>",
                "success": False,
                "error": (
                    f"probes still running {minutes} min after the build started; "
                    "stopped waiting so the summary is written before CodeBuild's "
                    "timeout"
                ),
                "failure_type": "deploy",
                "probe": "probe supervisor",
            }
        ]
    except Exception as e:  # noqa: BLE001
        # run_variant_probes catches per-probe failures itself; this only fires
        # if the supervisor thread itself died.
        executor.shutdown(wait=False)
        print(f"❌ Deployment-variant probe supervisor exception: {e}")
        return list(finished or []) + [
            {
                "stack_name": "<probe supervisor>",
                "success": False,
                "error": str(e),
                "failure_type": "deploy",
                "probe": "probe supervisor",
            }
        ]
    executor.shutdown(wait=False)
    return list(results or [])


def ux_nightly_row(outcome: dict | None) -> tuple[str, str]:
    """(status, text) for the UX review stack's summary row. Never raises.

    The row sits in the table fetch_summary_verdict scans for `OVERALL: PASS` and
    `OVERALL: FAIL`, so its text comes from _UX_NIGHTLY_ROW_TEXT alone and every
    slot is sanitised: the status to a bare upper-case word that cannot spell
    OVERALL, the phase to its fixed set, and the minutes to a number. No exception
    text and no URL is ever included, so nothing the update ran into can forge or
    bury the verdict line, and a malformed outcome renders as not reported rather
    than raising while the summary is built.
    """
    if not isinstance(outcome, dict):
        return _UX_NIGHTLY_UNREPORTED_ROW
    state = outcome.get("state")
    reason = outcome.get("reason")
    if state == "skipped" and isinstance(reason, str):
        state = f"skipped/{reason}"
    entry = _UX_NIGHTLY_ROW_TEXT.get(state) if isinstance(state, str) else None
    if entry is None:
        return _UX_NIGHTLY_UNREPORTED_ROW
    status = outcome.get("status")
    if not (
        isinstance(status, str)
        and _UX_NIGHTLY_STATUS_RE.fullmatch(status)
        and "OVERALL" not in status
    ):
        status = "UNKNOWN"
    phase = outcome.get("phase")
    if not (isinstance(phase, str) and phase in _UX_NIGHTLY_PHASES):
        phase = "unknown"
    minutes = outcome.get("minutes")
    if (
        isinstance(minutes, bool)
        or not isinstance(minutes, (int, float))
        or not -1e6 < minutes < 1e6
    ):
        minutes = 0.0
    row_status, template = entry
    text = template.format(status=status, phase=phase, minutes=f"{minutes:.1f}")
    return row_status, text


def publish_summary_to_s3(summary_text):
    """Upload the deployment summary to the SDLC source bucket.

    The GitLab job fetches this file directly (deterministic key derived from
    the CodeBuild build id) instead of scraping it out of CloudWatch Logs,
    which truncates on long builds. Best effort — never fails the build.
    """
    bucket = os.environ.get("SOURCE_BUCKET", "")
    build_id = os.environ.get("CODEBUILD_BUILD_ID", "")
    if not bucket or not build_id:
        print("ℹ️ Skipping summary upload (not running in CodeBuild)")
        return
    key = f"deploy/summaries/{build_id.split(':')[-1]}.txt"
    try:
        boto3.client("s3").put_object(
            Bucket=bucket, Key=key, Body=summary_text.encode("utf-8")
        )
        print(f"📁 Summary uploaded to s3://{bucket}/{key}")
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ Failed to upload summary to S3: {e}")


#: Heads the consolidated summary, and marks the failure email's subject, on the
#: weekly variant-probe run, so its result is never read as the nightly's.
VARIANT_PROBE_RUN_LABEL = "WEEKLY VARIANT-PROBE RUN"


def variant_probe_run(environ: dict | None = None) -> bool:
    """Whether IDP_RUN_PROBES asks for the deployment-variant probes.

    In CI the buildspec sets it from the ``idp-run-probes`` S3 object metadata,
    which integration_test_deployment.py writes only on the weekly variant-probe
    schedule, and normalises every other value to ``false``.
    """
    env = os.environ if environ is None else environ
    return str(env.get("IDP_RUN_PROBES", "false")).strip().lower() == "true"


def label_variant_probe_run(summary_text: str, environ: dict | None = None) -> str:
    """The summary, headed with VARIANT_PROBE_RUN_LABEL on the weekly probe run."""
    if not variant_probe_run(environ):
        return summary_text
    return (
        f"🔬 {VARIANT_PROBE_RUN_LABEL} — the deployment-variant probes ran beside "
        "the primary suite. This is not the nightly result.\n\n" + summary_text
    )


#: Heads the consolidated summary, and marks the failure email's subject, on a
#: weekly region run, followed by the region, so its result is never read as the
#: nightly's.
REGION_RUN_LABEL = "WEEKLY REGION RUN"


def region_run(environ: dict | None = None) -> str | None:
    """The region of a weekly region run, or None in PRIMARY_CI_REGION.

    The build runs in the region of the pipeline that started it, and only a
    weekly region schedule uploads to a pipeline outside PRIMARY_CI_REGION
    (integration_test_deployment.region_run_requested), so the build's own region
    is the whole answer and no flag needs to travel with the zip.
    """
    region = ci_region(environ)
    return None if region == PRIMARY_CI_REGION else region


def label_region_run(summary_text: str, environ: dict | None = None) -> str:
    """The summary, headed with REGION_RUN_LABEL and the region on a region run."""
    region = region_run(environ)
    if region is None:
        return summary_text
    return (
        f"🌍 {REGION_RUN_LABEL} · {region} — the primary suite ran in {region}. "
        "This is not the nightly result.\n\n" + summary_text
    )


def label_terraform_run(summary_text: str, environ: dict | None = None) -> str:
    """The summary, headed with TERRAFORM_RUN_LABEL on a Terraform run."""
    if not terraform_run(environ):
        return summary_text
    if terraform_vpc_mode(environ):
        return (
            f"🧱 {TERRAFORM_VPC_RUN_LABEL} — the primary suite ran against a "
            "Terraform deployment of the accelerator in the persistent test VPC "
            "(DeployInVPC=true). This is not the CloudFormation nightly result.\n\n"
            + summary_text
        )
    return (
        f"🧱 {TERRAFORM_RUN_LABEL} — the primary suite ran against a Terraform "
        "deployment of the accelerator. This is not the CloudFormation nightly "
        "result.\n\n" + summary_text
    )


def label_ci_run(summary_text: str, environ: dict | None = None) -> str:
    """The summary with every label that applies: probe run, region run,
    Terraform run, migration run, upgrade run, no-CloudFormation run,
    CloudFormation-upgrade run."""
    return label_cfn_upgrade_run(
        label_terraform_no_cloudformation_run(
            label_terraform_upgrade_run(
                label_terraform_migration_run(
                    label_terraform_run(
                        label_region_run(
                            label_variant_probe_run(summary_text, environ), environ
                        ),
                        environ,
                    ),
                    environ,
                ),
                environ,
            ),
            environ,
        ),
        environ,
    )


def failure_subject(stack_name: str, environ: dict | None = None) -> str:
    """The failure email's subject, naming the weekly run it came from if any."""
    labels = []
    if variant_probe_run(environ):
        labels.append(VARIANT_PROBE_RUN_LABEL.lower())
    region = region_run(environ)
    if region is not None:
        labels.append(f"{REGION_RUN_LABEL.lower()} · {region}")
    if terraform_run(environ):
        labels.append(
            (
                TERRAFORM_VPC_RUN_LABEL
                if terraform_vpc_mode(environ)
                else TERRAFORM_RUN_LABEL
            ).lower()
        )
    env = os.environ if environ is None else environ
    if str(env.get(TERRAFORM_MIGRATION_VARIABLE, "")).strip().lower() == "true":
        labels.append(TERRAFORM_MIGRATION_RUN_LABEL.lower())
    if str(env.get(TERRAFORM_UPGRADE_VARIABLE, "")).strip().lower() == "true":
        labels.append(TERRAFORM_UPGRADE_RUN_LABEL.lower())
    if str(env.get(TERRAFORM_NO_CLOUDFORMATION_VARIABLE, "")).strip().lower() == "true":
        labels.append(TERRAFORM_NO_CLOUDFORMATION_RUN_LABEL.lower())
    if str(env.get(CFN_UPGRADE_VARIABLE, "")).strip().lower() == "true":
        labels.append(CFN_UPGRADE_RUN_LABEL.lower())
    if not labels:
        return f"IDP CI failure: {stack_name}"
    return f"IDP CI failure ({'; '.join(labels)}): {stack_name}"


def build_consolidated_summary(
    stack_name,
    primary_result,
    probe_results,
    publish_success,
    startup_sweep_findings=None,
    ux_nightly_update=None,
):
    """Build the deterministic end-of-run status table for EVERY test.

    Independent of Bedrock — this ALWAYS renders (the GitLab log needs a
    reliable "here is every test and its status" view even when Bedrock is
    unavailable). Covers the Step 0 startup sweeps, the publish step, the primary
    suite's per-step results (from result["step_results"]), and each
    deployment-variant probe. The Bedrock pass/fail narrative is layered on top
    of this, not instead of it.

    `ux_nightly_update` is the outcome of the in-place update of
    UX_NIGHTLY_STACK_NAME, from join_ux_nightly_update, rendered as one row of
    its own after the probes by ux_nightly_row. It never reaches `overall_ok`:
    that stack is a shared review fixture, not something this run tested, so its
    update is reported and is never part of the verdict. `None`, which every
    caller but main()'s final one passes, renders no section at all.

    `startup_sweep_findings` maps a STARTUP_SWEEPS `func` to that sweep's return
    value. Per sweep: an empty list renders a passed row; a non-empty one renders
    a row that fails the whole table if the sweep's `fails_run` says so and a
    warning row if not; and `None` — including a sweep absent from the mapping —
    renders as neither, because "nobody reported" and "reported clean" being one
    row is the defect this section exists to remove, one level up.

    The sweeps are in the table rather than left as log lines because this table
    is the artifact a reader actually opens — printed, uploaded to S3 and mailed
    on failure — and a sweep that could not enumerate its targets reaped nothing
    on every run behind a `⚠️` in a six-figure-line log (#1391, #1434).

    A `warning` row is reported without failing the table. A Step 0 sweep whose
    `fails_run` is False uses it, and so does the UX review stack's in-place
    update, so the row says what happened while the verdict stays what the
    deploy and the suite made it.

    Returns the summary text; the caller prints and uploads it.
    """
    lines = []
    overall_ok = True

    def row(status, label, detail=""):
        icon = {
            "passed": "✅",
            "failed": "❌",
            "warning": "⚠️",
            "skipped": "⏭️",
            "cancelled": "⚪",
        }.get(status, "❓")
        text = f"  {icon} {label}"
        if detail:
            # Keep the table readable — trim long errors.
            text += f" — {detail[:120]}"
        return text

    # Step 0 startup sweeps, one row each, driven off STARTUP_SWEEPS so a sweep
    # added to that registry cannot reach the table without a row or reach the
    # verdict without a decision.
    lines.append("🧹 Startup sweeps (resources leaked by PRIOR runs)")
    reported = startup_sweep_findings or {}
    for sweep in STARTUP_SWEEPS:
        findings = reported.get(sweep.func)
        if findings:
            for finding in findings:
                lines.append(
                    row(
                        "failed" if sweep.fails_run else "warning", sweep.label, finding
                    )
                )
            if sweep.fails_run:
                overall_ok = False
        elif findings is None:
            # The caller does not have this sweep's result. NOT rendered as a
            # pass: "nobody reported" and "reported clean" being the same row is
            # the defect this section exists to remove, one level up.
            lines.append(row("cancelled", sweep.label, "not reported"))
        else:
            lines.append(row("passed", f"{sweep.label} (enumerated, swept)"))

    # Publish / build
    lines.append("")
    lines.append("📦 Build & Publish")
    if publish_success:
        lines.append(row("passed", "Publish templates to S3"))
    else:
        lines.append(row("failed", "Publish templates to S3"))
        overall_ok = False

    # Primary shared-stack suite (Steps 3-12)
    lines.append("")
    lines.append(f"🧪 Primary suite (shared stack {stack_name})")
    if not publish_success:
        lines.append(row("cancelled", "Not run (publish failed)"))
    else:
        step_results = (primary_result or {}).get("step_results")
        if step_results:
            for label, info in step_results.items():
                # A skipped or warning row shows why; neither fails
                # the verdict, which only a failed row does.
                detail = (
                    info.get("skip_reason")
                    or info.get("warning")
                    or info.get("error", "")
                )
                lines.append(row(info["status"], label, detail))
                if info["status"] == "failed":
                    overall_ok = False
        else:
            # Deploy failed before any step ran (or an exception result dict
            # with no step_results) — reflect the primary result directly.
            if (primary_result or {}).get("success"):
                lines.append(row("passed", "All steps passed"))
            else:
                lines.append(
                    row(
                        "failed",
                        "Deployment/health check",
                        (primary_result or {}).get("error", "Unknown error"),
                    )
                )
                overall_ok = False

    # Teardown of this run's own IAM resources. Rendered from the verification
    # read back off the account, never from the fact that a cleanup was called:
    # "the cleanup ran" is the claim that let three runs' permissions-boundary
    # policies survive while the log said cleanup was handled.
    lines.append("")
    lines.append("🧹 Teardown (IAM pre-stack, boundary policy, retained KMS key)")
    teardown = (primary_result or {}).get("teardown")
    if not publish_success or teardown is None:
        lines.append(row("cancelled", "Not reached"))
    elif teardown.get("retained"):
        lines.append(
            row(
                "skipped",
                f"Retained for inspection — {stack_name}-iam and its boundary "
                "policy are reaped with the retention marker",
            )
        )
    elif teardown.get("findings"):
        for finding in teardown["findings"]:
            lines.append(row("failed", "Teardown", finding))
        overall_ok = False
    else:
        lines.append(
            row(
                "passed", f"Verified gone: {stack_name}-iam and {stack_name}-* policies"
            )
        )

    # Deployment-variant probes
    lines.append("")
    lines.append("🔬 Deployment-variant probes")
    if not probe_results:
        lines.append(row("cancelled", "None run"))
    else:
        for pr in probe_results:
            name = pr.get("probe", "probe")
            if pr.get("skipped"):
                lines.append(row("skipped", name, pr.get("detail", "")))
            elif pr.get("success"):
                lines.append(row("passed", name))
            else:
                lines.append(row("failed", name, pr.get("error", "Unknown error")))
                overall_ok = False

    if ux_nightly_update is not None:
        lines.append("")
        lines.append(
            f"🌙 UX review stack ({UX_NIGHTLY_STACK_NAME}, updated in place — "
            "never part of the verdict)"
        )
        status, text = ux_nightly_row(ux_nightly_update)
        lines.append(row(status, text))

    header = "🎉 OVERALL: PASS" if overall_ok else "💥 OVERALL: FAIL"
    banner = "=" * 72
    return "\n".join(
        [banner, "CONSOLIDATED TEST SUMMARY", banner, "", *lines, "", header, banner]
    )


def send_failure_notification(subject, summary_text):
    """Publish the failure summary to the SDLC SNS topic (email fan-out).

    Gated on IDP_FAILURE_SNS_TOPIC (set by the pipeline template). Best
    effort — a notification failure must never mask the build result.
    """
    topic_arn = os.environ.get("IDP_FAILURE_SNS_TOPIC", "")
    if not topic_arn:
        print("ℹ️ IDP_FAILURE_SNS_TOPIC not set — skipping failure email")
        return
    try:
        boto3.client("sns").publish(
            TopicArn=topic_arn,
            # SNS subjects are capped at 100 chars
            Subject=subject[:100],
            Message=summary_text,
        )
        print(f"📧 Failure notification published to {topic_arn}")
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ Failed to publish failure notification: {e}")


# ---------------------------------------------------------------------------
# Weekly Terraform-migration run (IDP_RUN_TERRAFORM_MIGRATION=true)
#
# Instead of the primary suite, the build runs scripts/sdlc/terraform_migration_test.py:
# it deploys a pinned awslabs/genai-idp-terraform release (a different one each week,
# TERRAFORM_MIGRATION_UPSTREAM_TAG), migrates it in place onto
# the module this build published, verifies, and destroys both. Every AWS call the
# driver and its subprocesses make (upstream's Terraform and the `aws` commands its
# provisioners run, `idp-cli`, boto3) goes through one AWS profile that assumes this
# run's TFDeployRole, created by the same `-iam` pre-stack a Terraform nightly uses,
# with credential_source=EcsContainer so the SDKs refresh it for the whole run.
#
# Upstream puts no permissions boundary on any role and names many roles and
# policies from fixed strings, which that role refuses: it may create only roles
# carrying the run's boundary, under role/<ManagedStackNamePrefix>*. The driver
# therefore adds the run's boundary and an IAM path starting with the prefix
# (terraform_migration_upstream_iam_path) to every upstream role and policy through
# Terraform override files, which clears both conditions without widening the role;
# see the terraform-migration section of scripts/sdlc/docs/CI_TEST_COVERAGE.md.
# ---------------------------------------------------------------------------

TERRAFORM_MIGRATION_VARIABLE = "IDP_RUN_TERRAFORM_MIGRATION"
#: The driver's ``--upstream-tag`` on every migration run: the release for the
#: run's week, rotating through the releases the driver pins (UPSTREAM_RELEASES
#: and rotated_upstream_tag in terraform_migration_test.py), so weekly runs cover
#: each in turn and the summary names the one this run took. A reap passes it too,
#: and the driver keeps the release the dead run's context recorded.
TERRAFORM_MIGRATION_UPSTREAM_TAG = "rotate"
#: The line the GitLab job's after_script reads the build's summary from (its
#: `sed -n '/<marker>/,$p'` over the CodeBuild log, in .gitlab-ci.yml). Every
#: path that ends a build with a summary prints it first.
DEPLOYMENT_SUMMARY_LOG_MARKER = "🤖 Generating deployment summary with Bedrock..."
#: Heads the summary and marks the failure email on a migration run, so its result
#: is never read as a nightly's.
TERRAFORM_MIGRATION_RUN_LABEL = "WEEKLY TERRAFORM MIGRATION RUN"
#: The CodeBuild project timeout a migration run needs (`TimeoutInMinutes` in
#: scripts/sdlc/cfn/codepipeline-s3.yml). Measured, the driver took 166 minutes end
#: to end (76 of them waiting on DynamoDB's time-to-live intervals), and publish and
#: the `-iam` pre-stack come in front of it. A build whose own timeout is lower is
#: refused before publish (terraform_migration_timeout_shortfall) rather than run
#: into its deadline. The driver's deadline is derived from the build's own
#: timeout, read from CodeBuild; this value stands in only when that cannot be read.
TERRAFORM_MIGRATION_MIN_TIMEOUT_MINUTES = 240
#: What the driver's failure teardown needs (measured: 18 for the new deployment's
#: delete and 8 for the old one's, plus the sweep), and the `-iam` cleanup after it.
TERRAFORM_MIGRATION_RESERVE_SECONDS = 45 * 60
TERRAFORM_MIGRATION_PROFILE = "idp-terraform-migration"
#: Where a migration run keeps both Terraform states, the driver's context and the
#: new root's configuration (the driver's ``--state-mirror``), beside the run's
#: ``run.json``, in the CI state bucket. A prefix of its own rather than under
#: TERRAFORM_STATE_PREFIX: a migration run's prefix holds two roots and no top-level
#: ``main.tf``, which the nightly's reaper would report as undestroyable on every
#: build. cleanup_stale_terraform_migrations is its reaper.
TERRAFORM_MIGRATION_STATE_PREFIX = "terraform-migration-runs/"
#: How long the reaper gives the driver's ``--teardown-only`` for one dead run.
#: Longer than TERRAFORM_REAP_TIMEOUT_SECONDS on purpose: the driver's measured
#: teardown of both deployments was 27 minutes in a work directory that already
#: held both roots, and the reaper first re-clones the pinned upstream (with its
#: `sources/` submodule) and initialises both roots.
TERRAFORM_MIGRATION_REAP_TIMEOUT_SECONDS = 60 * 60


def terraform_migration_mode(
    environ: dict | None = None, options: dict | None = None
) -> bool:
    """Whether this build runs the migration test: IDP_RUN_TERRAFORM_MIGRATION in
    the environment (a run started by hand), else the schedule's choice in
    ci_run_options.json. main() writes the answer back to the environment."""
    env = os.environ if environ is None else environ
    value = str(env.get(TERRAFORM_MIGRATION_VARIABLE, "")).strip().lower()
    if not value and isinstance(options, dict):
        value = "true" if options.get("terraform_migration") is True else ""
    return value == "true"


def terraform_migration_unsupported_reason(environ: dict | None = None) -> str | None:
    """Why this build cannot be a migration run, or None. The run replaces the
    primary suite, so it combines with nothing that changes the primary suite."""
    env = os.environ if environ is None else environ
    if terraform_run(env):
        return (
            f"{TERRAFORM_MIGRATION_VARIABLE}=true cannot be combined with "
            f"{IAC_VARIABLE}=terraform: the migration run replaces the primary suite"
        )
    if str(env.get(CFN_UPGRADE_VARIABLE, "")).strip().lower() == "true":
        return (
            f"{TERRAFORM_MIGRATION_VARIABLE}=true cannot be combined with "
            f"{CFN_UPGRADE_VARIABLE}=true; give each its own schedule"
        )
    if variant_probe_run(env):
        return (
            f"{TERRAFORM_MIGRATION_VARIABLE}=true cannot be combined with "
            "IDP_RUN_PROBES=true; give each its own schedule"
        )
    region = region_run(env)
    if region is not None:
        return (
            f"{TERRAFORM_MIGRATION_VARIABLE}=true runs in {PRIMARY_CI_REGION} only; "
            f"this build is in {region}"
        )
    return None


def label_terraform_migration_run(
    summary_text: str, environ: dict | None = None
) -> str:
    env = os.environ if environ is None else environ
    if str(env.get(TERRAFORM_MIGRATION_VARIABLE, "")).strip().lower() != "true":
        return summary_text
    return (
        f"🔀 {TERRAFORM_MIGRATION_RUN_LABEL} — a genai-idp-terraform deployment was "
        "migrated in place onto this build's Terraform module. This is not the "
        "nightly result.\n\n" + summary_text
    )


def terraform_migration_names(stack_name: str) -> tuple[str, str]:
    """(old, new) deployment names for a run, from its ``idp-MMDD-HHMMSS`` name.

    The new deployment is the run's own stack name, so it matches
    _IDP_RUN_PREFIX_RE and the startup sweeps reap what a dead build left of it.
    The old one cannot: upstream builds IAM role names from its prefix, the
    longest is the prefix plus 51 characters (measured), and IAM caps role names
    at 64, so the prefix can be at most 13 characters, while a run-prefix name is
    15. It is ``idpo`` plus the run's MMDDHHMM (12 characters): it starts with
    MANAGED_STACK_NAME_PREFIX, which the deploy role requires, and neither name
    contains the other, which the driver's sweep requires. No name-based startup
    sweep therefore reaches what a dead build left of the old deployment; its
    mirrored state does (cleanup_stale_terraform_migrations).
    """
    match = _IDP_RUN_PREFIX_RE.match(stack_name)
    if not match:
        raise ValueError(f"{stack_name!r} is not an idp-MMDD-HHMMSS run name")
    run = match.group(1)
    digits = run[4:8] + run[9:13]
    return f"{MANAGED_STACK_NAME_PREFIX}o{digits}", run


def terraform_migration_upstream_iam_path(new_name: str) -> str:
    """The IAM path every upstream role and managed policy of the run is created
    under: ``/<run>-upstream/``. It starts with MANAGED_STACK_NAME_PREFIX, so
    ``role/<path><name>`` falls inside the deploy role's ``role/idp*`` grant
    whatever upstream names the role, and it carries the run's name, so what a dead
    build left is found by path."""
    return f"/{new_name}-upstream/"


def terraform_migration_state_mirror(bucket: str, new_name: str) -> str:
    """The driver's ``--state-mirror`` for a run: its prefix in the state bucket."""
    return f"s3://{bucket}/{TERRAFORM_MIGRATION_STATE_PREFIX}{new_name}/"


def render_migration_aws_config(role_arn: str, region: str) -> str:
    """An AWS config file whose one profile assumes ``role_arn`` from the
    container's credentials, refreshed by every SDK and the CLI as they expire."""
    return (
        f"[profile {TERRAFORM_MIGRATION_PROFILE}]\n"
        f"role_arn = {role_arn}\n"
        "credential_source = EcsContainer\n"
        "role_session_name = idp-terraform-migration\n"
        f"region = {region}\n"
    )


def terraform_migration_driver_command(
    old_name,
    new_name,
    module_url,
    terraform_bin,
    work_dir,
    region,
    account,
    boundary_arn,
    state_mirror=None,
):
    """The driver's argv. No ``--terraform-assume-role-arn``: the driver and every
    process it starts already run as the run's TFDeployRole through the AWS
    profile (render_migration_aws_config), and that role's trust admits only the
    build's principal, so asking it to assume itself is refused — by the SDK's
    own lookups in ``migrate plan`` and by the new root's providers alike. The
    upstream release rotates (TERRAFORM_MIGRATION_UPSTREAM_TAG)."""
    mirror = ["--state-mirror", state_mirror] if state_mirror else []
    return [
        sys.executable,
        "scripts/sdlc/terraform_migration_test.py",
        "--old-name",
        old_name,
        "--new-name",
        new_name,
        "--region",
        region,
        "--work-dir",
        work_dir,
        "--terraform-bin",
        terraform_bin,
        "--terraform-module-url",
        module_url,
        "--expected-account",
        account,
        "--upstream-iam-path",
        terraform_migration_upstream_iam_path(new_name),
        "--upstream-permissions-boundary-arn",
        boundary_arn,
        "--upstream-tag",
        TERRAFORM_MIGRATION_UPSTREAM_TAG,
        *mirror,
    ]


def build_timeout_minutes(codebuild=None) -> int | None:
    """This build's own timeout in minutes, read from CodeBuild, or None when it
    cannot be read (no build id, no permission)."""
    build_id = os.environ.get("CODEBUILD_BUILD_ID", "")
    if not build_id:
        return None
    try:
        client = codebuild or boto3.client("codebuild")
        return int(
            client.batch_get_builds(ids=[build_id])["builds"][0]["timeoutInMinutes"]
        )
    except Exception as error:  # noqa: BLE001
        print(f"⚠️ Could not read this build's timeout ({error})")
        return None


def terraform_migration_timeout_shortfall(codebuild=None) -> str | None:
    """Why this build is too short for a migration run, or None. Checked before
    publish, so a project that has not been given the longer timeout fails in
    minutes and says what to change, instead of reaching the driver's deadline
    hours in. An unreadable timeout is not refused."""
    minutes = build_timeout_minutes(codebuild)
    if minutes is None or minutes >= TERRAFORM_MIGRATION_MIN_TIMEOUT_MINUTES:
        return None
    return (
        f"this build's timeout is {minutes} min, and a Terraform-migration run needs "
        f"at least {TERRAFORM_MIGRATION_MIN_TIMEOUT_MINUTES}; update the CI account's "
        "codepipeline stack (scripts/sdlc/cfn/codepipeline-s3.yml) first"
    )


def terraform_migration_budget(
    elapsed_seconds: float,
    limit_minutes: int | None = None,
    reserve_seconds: int = TERRAFORM_MIGRATION_RESERVE_SECONDS,
    fallback_minutes: int = TERRAFORM_MIGRATION_MIN_TIMEOUT_MINUTES,
) -> tuple[int, int]:
    """(driver deadline, driver timeout) in seconds, given how long the build has
    already run and its timeout (``limit_minutes``; None falls back to
    TERRAFORM_MIGRATION_MIN_TIMEOUT_MINUTES). The deadline leaves
    TERRAFORM_MIGRATION_RESERVE_SECONDS of the build's limit for the driver's
    teardown and the `-iam` cleanup; the timeout is the hard stop, five minutes
    short of the limit. Derived from the build's own limit, so the deadline moves
    with the project's timeout rather than with a constant beside it."""
    limit = (limit_minutes or fallback_minutes) * 60
    left = limit - int(elapsed_seconds)
    return max(left - reserve_seconds, 0), max(left - 300, 0)


#: How much of the driver's newest logs a failure analysis reads: the failing
#: phase's command output ends there, as a Terraform apply's error does.
TERRAFORM_MIGRATION_ANALYSIS_LOGS = 3
TERRAFORM_MIGRATION_ANALYSIS_LOG_LINES = 150


def migration_failure_evidence(work_dir: str) -> str:
    """The tails of the driver's most recently written logs, newest first.

    The driver writes one log per command under ``<work dir>/logs``, so the
    newest ones belong to the phase that failed and to the teardown after it."""
    logs = sorted(
        (p for p in Path(work_dir, "logs").glob("*") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )[:TERRAFORM_MIGRATION_ANALYSIS_LOGS]
    parts = []
    for path in logs:
        lines = path.read_text(errors="replace").splitlines()
        tail = "\n".join(lines[-TERRAFORM_MIGRATION_ANALYSIS_LOG_LINES:])
        parts.append(
            f"--- {path.name} (last {len(lines[-TERRAFORM_MIGRATION_ANALYSIS_LOG_LINES:])} lines) ---\n{tail}"
        )
    return "\n\n".join(parts) or "(the driver wrote no logs)"


MIGRATION_ANALYSIS_DESCRIPTION = (
    "The weekly Terraform-migration integration test of the IDP accelerator "
    "failed. It deploys a pinned awslabs/genai-idp-terraform release, migrates "
    "it in place onto this repository's Terraform module with every phase of "
    "`idp-cli terraform migrate-from-genai-idp-terraform`, verifies, and "
    "destroys both deployments."
)


def generate_migration_failure_summary(
    summary_text: str, evidence: str, description: str = MIGRATION_ANALYSIS_DESCRIPTION
) -> str:
    """An AI analysis of a failed migration or upgrade run, from the driver's own
    summary (which names the failing phase) and the tails of its newest logs.
    ``description`` says what the run does. Never raises: a failed analysis is
    reported in place of one."""
    try:
        prompt = dedent(f"""
        {description} Identify the failing phase and its root cause.

        Driver summary:
        {summary_text}

        Newest driver logs:
        {evidence}

        Respond with bullet points, each under 75 characters, under these headings:

        🔍 Failing phase and root cause:
        🧹 Was teardown complete (any leftovers named)?
        💡 Fix: the specific change to make, naming the file, resource or
           permission involved. If an IAM permission is missing, name it exactly.
        """)
        return "🤖 AI FAILURE ANALYSIS\n\n" + _invoke_bedrock(prompt)
    except Exception as e:  # noqa: BLE001 - the run's result must still be sent
        return f"⚠️ Failed to generate the migration failure analysis: {e}"


def _migration_iam_kept_reason(new_name, bucket=None, client=None):
    """Why this migration run's `-iam` pre-stack must stay, or None.

    The pre-stack holds the deploy role a later reap of the run's mirror assumes.
    The driver removes its mirror only once nothing is left, so a mirror that
    stands (for a run that created something) means the state is not confirmed
    empty. A mirror that cannot be read counts as standing: deleting the role
    cannot be undone, keeping it can."""
    try:
        bucket = bucket or _terraform_state_bucket()
        client = client or boto3.client("s3", config=_THROTTLE_RETRY_CONFIG)
        runs = _terraform_state_listing(
            bucket, s3=client, prefix=TERRAFORM_MIGRATION_STATE_PREFIX
        )
        run = runs.get(new_name)
        if run is None:
            return None
        prefix = f"{TERRAFORM_MIGRATION_STATE_PREFIX}{new_name}/"
        if not _migration_run_created_anything(client, bucket, prefix, run["keys"]):
            return None
    except Exception as e:  # noqa: BLE001
        return (
            f"could not confirm the run's Terraform state is empty ({e}); "
            f"{new_name}-iam was kept"
        )
    return (
        f"the run's Terraform state mirror still stands, so {new_name}-iam, which "
        "holds the deploy role a reap of it runs as, was kept"
    )


def run_terraform_migration(stack_name, module_url, terraform_bin, started=None):
    """Run the migration driver under this run's TFDeployRole. Returns
    ``(success, summary_text)``; never raises. ``started`` is the build's
    ``time.monotonic()`` at start, for the time budget."""
    old_name, new_name = terraform_migration_names(stack_name)
    region = ci_region()
    work_dir = terraform_work_directory(f"migration-{new_name}")
    os.makedirs(work_dir, exist_ok=True)
    summary = ""
    success = False
    try:
        role_arn, boundary_arn = create_iam_resources(
            new_name,
            terraform_deployer_arn=_caller_principal_arn(),
            terraform_migration=True,
        )
        if not role_arn or not boundary_arn or not _wait_until_assumable(role_arn):
            return False, f"❌ the run's TFDeployRole for {new_name} was not usable"
        config_path = os.path.join(work_dir, "aws-config")
        with open(config_path, "w") as f:
            f.write(render_migration_aws_config(role_arn, region))
        env = dict(os.environ)
        for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
            env.pop(name, None)
        env.update(
            AWS_CONFIG_FILE=config_path,
            AWS_PROFILE=TERRAFORM_MIGRATION_PROFILE,
            AWS_SDK_LOAD_CONFIG="1",
        )
        account = boto3.client("sts").get_caller_identity()["Account"]
        bucket = _terraform_state_bucket()
        mirror = terraform_migration_state_mirror(bucket, new_name)
        record = {
            "old_name": old_name,
            "new_name": new_name,
            "region": region,
            "role_arn": role_arn,
            "boundary_arn": boundary_arn,
            "upstream_iam_path": terraform_migration_upstream_iam_path(new_name),
            "module_url": module_url,
            "account": account,
            "build_id": os.environ.get("CODEBUILD_BUILD_ID", ""),
            "staged_at": datetime.now(tz=timezone.utc).isoformat(),
        }
        # Before the driver, which creates nothing until its preflight has written
        # the mirror: the record is what lets a later build tear this run down.
        boto3.client("s3", config=_THROTTLE_RETRY_CONFIG).put_object(
            Bucket=bucket,
            Key=f"{TERRAFORM_MIGRATION_STATE_PREFIX}{new_name}/{TERRAFORM_RUN_RECORD}",
            Body=json.dumps(record, indent=2).encode(),
            ServerSideEncryption="AES256",
        )
        cmd = terraform_migration_driver_command(
            old_name,
            new_name,
            module_url,
            terraform_bin,
            work_dir,
            region,
            account,
            boundary_arn,
            state_mirror=mirror,
        )
        deadline, timeout = terraform_migration_budget(
            time.monotonic() - started if started is not None else 0,
            build_timeout_minutes(),
        )
        cmd += ["--deadline-seconds", str(deadline)]
        print(
            f"🔀 Terraform migration run: {old_name} -> {new_name} "
            f"(deadline {deadline // 60} min, hard stop {timeout // 60} min)"
        )
        try:
            proc = subprocess.run(cmd, env=env, timeout=timeout, check=False)
            success = proc.returncode == 0
        except subprocess.TimeoutExpired:
            summary = (
                f"❌ the migration driver ran past {timeout // 60} minutes and was "
                "stopped; its teardown may not have finished\n\n"
            )
        summary_path = os.path.join(work_dir, "summary.txt")
        if os.path.isfile(summary_path):
            with open(summary_path) as f:
                summary += f.read()
        else:
            summary += "❌ the migration driver wrote no summary"
    except Exception as e:  # noqa: BLE001 - reported as the run's result
        summary += f"❌ the migration run failed before the driver finished: {e}"
    finally:
        kept = _migration_iam_kept_reason(new_name)
        if kept:
            summary += f"\n⚠️ IAM cleanup skipped: {kept}"
        else:
            for finding in cleanup_iam_resources(new_name):
                summary += f"\n⚠️ IAM cleanup: {finding}"
    if not success:
        analysis = generate_migration_failure_summary(
            summary, migration_failure_evidence(work_dir)
        )
        # First: chat posts keep only the start of the summary.
        summary = f"{analysis}\n\n{summary}"
    return success, summary


# ---------------------------------------------------------------------------
# Weekly Terraform-upgrade run (IDP_RUN_TERRAFORM_UPGRADE=true)
#
# Instead of the primary suite, the build runs scripts/sdlc/terraform_upgrade_test.py:
# it deploys the module of the newest published release (FROM, resolved from the
# public release bucket's idp-terraform-latest.json pointer, the same pointer
# `idp-cli deploy --terraform` reads by default), seeds it, upgrades it in place to
# the module this build published (TO), proves nothing was lost and that the re-plan
# after the upgrade is empty, and tears it down. Terraform's providers run as this
# run's TFDeployRole, created by the same `-iam` pre-stack a Terraform nightly uses;
# the driver's own reads and seeding run as the build, as a nightly's steps do.
# ---------------------------------------------------------------------------

TERRAFORM_UPGRADE_VARIABLE = "IDP_RUN_TERRAFORM_UPGRADE"
#: Heads the summary and marks the failure email on an upgrade run, so its result
#: is never read as a nightly's.
TERRAFORM_UPGRADE_RUN_LABEL = "WEEKLY TERRAFORM UPGRADE RUN"
#: The CodeBuild project timeout an upgrade run needs. The driver budgets about two
#: and a half hours end to end (its own docstring: the first apply, the seed
#: documents, the upgrade apply and the destroy), and publish and the `-iam`
#: pre-stack come in front of it. The project's 240 covers it; a shorter build is
#: refused before publish (terraform_upgrade_timeout_shortfall).
TERRAFORM_UPGRADE_MIN_TIMEOUT_MINUTES = 210
#: What the driver's failure teardown needs: one deployment's destroy (about
#: twenty minutes) and the sweep, and the `-iam` cleanup after it.
TERRAFORM_UPGRADE_RESERVE_SECONDS = 35 * 60
#: The newest release's module is read from the public release bucket of the run's
#: Region. The pointer names its version; the module itself is then taken from that
#: version's own key, which a later publish never overwrites (docs/terraform.md,
#: "Getting the module"), and its bytes are held to the pointer's checksum.
_RELEASE_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def terraform_upgrade_mode(
    environ: dict | None = None, options: dict | None = None
) -> bool:
    """Whether this build runs the upgrade test: IDP_RUN_TERRAFORM_UPGRADE in the
    environment (a run started by hand), else the schedule's choice in
    ci_run_options.json. main() writes the answer back to the environment."""
    env = os.environ if environ is None else environ
    value = str(env.get(TERRAFORM_UPGRADE_VARIABLE, "")).strip().lower()
    if not value and isinstance(options, dict):
        value = "true" if options.get("terraform_upgrade") is True else ""
    return value == "true"


def terraform_upgrade_unsupported_reason(environ: dict | None = None) -> str | None:
    """Why this build cannot be an upgrade run, or None. The run replaces the
    primary suite, so it combines with nothing that changes the primary suite."""
    env = os.environ if environ is None else environ
    if terraform_run(env):
        return (
            f"{TERRAFORM_UPGRADE_VARIABLE}=true cannot be combined with "
            f"{IAC_VARIABLE}=terraform: the upgrade run replaces the primary suite"
        )
    if str(env.get(TERRAFORM_MIGRATION_VARIABLE, "")).strip().lower() == "true":
        return (
            f"{TERRAFORM_UPGRADE_VARIABLE}=true cannot be combined with "
            f"{TERRAFORM_MIGRATION_VARIABLE}=true; give each its own schedule"
        )
    if str(env.get(CFN_UPGRADE_VARIABLE, "")).strip().lower() == "true":
        return (
            f"{TERRAFORM_UPGRADE_VARIABLE}=true cannot be combined with "
            f"{CFN_UPGRADE_VARIABLE}=true; give each its own schedule"
        )
    if variant_probe_run(env):
        return (
            f"{TERRAFORM_UPGRADE_VARIABLE}=true cannot be combined with "
            "IDP_RUN_PROBES=true; give each its own schedule"
        )
    region = region_run(env)
    if region is not None:
        return (
            f"{TERRAFORM_UPGRADE_VARIABLE}=true runs in {PRIMARY_CI_REGION} only; "
            f"this build is in {region}"
        )
    return None


def label_terraform_upgrade_run(summary_text: str, environ: dict | None = None) -> str:
    env = os.environ if environ is None else environ
    if str(env.get(TERRAFORM_UPGRADE_VARIABLE, "")).strip().lower() != "true":
        return summary_text
    return (
        f"⏫ {TERRAFORM_UPGRADE_RUN_LABEL} — a deployment of the newest published "
        "release's Terraform module was upgraded in place to this build's. This is "
        "not the nightly result.\n\n" + summary_text
    )


def terraform_upgrade_timeout_shortfall(codebuild=None) -> str | None:
    """Why this build is too short for an upgrade run, or None; checked before
    publish, as terraform_migration_timeout_shortfall is."""
    minutes = build_timeout_minutes(codebuild)
    if minutes is None or minutes >= TERRAFORM_UPGRADE_MIN_TIMEOUT_MINUTES:
        return None
    return (
        f"this build's timeout is {minutes} min, and a Terraform-upgrade run needs "
        f"at least {TERRAFORM_UPGRADE_MIN_TIMEOUT_MINUTES}; update the CI account's "
        "codepipeline stack (scripts/sdlc/cfn/codepipeline-s3.yml) first"
    )


def _fetch_public_https(url: str) -> bytes:
    if not url.startswith("https://"):
        raise ValueError(f"refusing to read a non-HTTPS URL: {url}")
    import urllib.request

    with urllib.request.urlopen(url, timeout=120) as resp:  # nosec B310 - https only
        return resp.read()


def resolve_upgrade_source(region: str) -> tuple[dict | None, str | None]:
    """``(source, None)`` from :func:`resolve_terraform_upgrade_from`, or
    ``(None, reason)`` when the release cannot be resolved. main() resolves it
    before publishing, so a failure here is reported as itself rather than as a
    failed build."""
    try:
        return resolve_terraform_upgrade_from(region), None
    except Exception as e:  # noqa: BLE001 - reported as the run's result
        return None, f"the release to upgrade from could not be resolved: {e}"


def resolve_terraform_upgrade_from(
    region: str, fetch: Callable[[str], bytes] | None = None
) -> dict:
    """The module an upgrade run deploys first: the newest published release's.

    Reads the release bucket's ``idp-terraform-latest.json`` for ``region`` once,
    the pointer `idp-cli deploy --terraform` reads when given no module (its
    TEMPLATE_URLS and idp_sdk.default_terraform_pointer_url, imported rather than
    restated). The pointer is overwritten by every publish, so only its
    ``version`` and ``sha256`` are taken from it, together, from that one read; the
    module URL returned is that version's own key, which no publish overwrites,
    and the bytes there must hash to the pointer's ``sha256``. A pointer whose
    ``moduleUrl`` is not that key is refused rather than followed: it would mean
    the release layout changed, and the run would no longer know what it deploys.

    Returns ``{"module_url", "version", "sha256", "pointer_url"}``; raises
    ValueError naming what is wrong.
    """
    from idp_cli.cli import TEMPLATE_URLS
    from idp_sdk import default_terraform_pointer_url

    read = fetch or _fetch_public_https
    template_url = TEMPLATE_URLS.get(region)
    if not template_url:
        raise ValueError(f"no published release bucket is known for {region}")
    pointer_url = default_terraform_pointer_url(template_url)
    try:
        pointer = json.loads(read(pointer_url))
    except ValueError as e:
        raise ValueError(f"{pointer_url} is not JSON: {e}") from e
    if not isinstance(pointer, dict):
        raise ValueError(f"{pointer_url} is not a JSON object")
    version = pointer.get("version")
    sha = pointer.get("sha256")
    if not isinstance(version, str) or not _RELEASE_VERSION_RE.match(version):
        raise ValueError(f"{pointer_url} names no release version: {version!r}")
    if not isinstance(sha, str) or not _SHA256_RE.match(sha):
        raise ValueError(f"{pointer_url} names no sha256: {sha!r}")
    base = template_url.rpartition("/")[0]
    module_url = f"{base}/{version}/terraform/idp-terraform-{version}.zip"
    if pointer.get("moduleUrl") != module_url:
        raise ValueError(
            f"{pointer_url} names moduleUrl {pointer.get('moduleUrl')!r}, not the "
            f"release's own key {module_url}"
        )
    actual = hashlib.sha256(read(module_url)).hexdigest()
    if actual != sha:
        raise ValueError(
            f"{module_url} has sha256 {actual}, but {pointer_url} says {sha}"
        )
    return {
        "module_url": module_url,
        "version": version,
        "sha256": sha,
        "pointer_url": pointer_url,
    }


def terraform_upgrade_driver_command(
    stack_name,
    admin_email,
    from_module_url,
    to_module_url,
    terraform_bin,
    work_dir,
    region,
    account,
    role_arn,
    boundary_arn,
):
    """The upgrade driver's argv. The boundary is the first deploy's one
    parameter, and the upgrade repeats it from that deploy's tfvars as a customer's
    would; both deploys' providers assume the run's TFDeployRole."""
    return [
        sys.executable,
        "scripts/sdlc/terraform_upgrade_test.py",
        "--stack-name",
        stack_name,
        "--admin-email",
        admin_email,
        "--region",
        region,
        "--from-module-url",
        from_module_url,
        "--to-module-url",
        to_module_url,
        "--work-dir",
        work_dir,
        "--terraform-bin",
        terraform_bin,
        "--terraform-assume-role-arn",
        role_arn,
        "--expected-account",
        account,
        "--parameters",
        f"PermissionsBoundaryArn={boundary_arn}",
    ]


def run_terraform_upgrade(
    stack_name, module_url, terraform_bin, started=None, source=None
):
    """Run the upgrade driver from the newest published release's module to
    ``module_url`` (this build's). Returns ``(success, summary_text)``; never
    raises. ``started`` is the build's ``time.monotonic()`` at start. ``source``
    is the release main() resolved before publishing, which ``module_url`` was
    translated against; without it the release is resolved here."""
    region = ci_region()
    work_dir = terraform_work_directory(f"upgrade-{stack_name}")
    os.makedirs(work_dir, exist_ok=True)
    summary = ""
    success = False
    iam_created = False
    try:
        source = source or resolve_terraform_upgrade_from(region)
        summary += (
            f"FROM: release {source['version']} ({source['module_url']}, sha256 "
            f"{source['sha256'][:12]}…, named by {source['pointer_url']})\n"
            f"TO: this build ({module_url})\n\n"
        )
        print(f"⏫ Terraform upgrade run: {source['version']} -> this build")
        role_arn, boundary_arn = create_iam_resources(
            stack_name, terraform_deployer_arn=_caller_principal_arn()
        )
        iam_created = True
        if not role_arn or not boundary_arn or not _wait_until_assumable(role_arn):
            return False, summary + (
                f"❌ the run's TFDeployRole for {stack_name} was not usable"
            )
        account = boto3.client("sts").get_caller_identity()["Account"]
        cmd = terraform_upgrade_driver_command(
            stack_name,
            SUPPRESS_INVITE_ADMIN_EMAIL,
            source["module_url"],
            module_url,
            terraform_bin,
            work_dir,
            region,
            account,
            role_arn,
            boundary_arn,
        )
        deadline, timeout = terraform_migration_budget(
            time.monotonic() - started if started is not None else 0,
            build_timeout_minutes(),
            reserve_seconds=TERRAFORM_UPGRADE_RESERVE_SECONDS,
            fallback_minutes=TERRAFORM_UPGRADE_MIN_TIMEOUT_MINUTES,
        )
        cmd += ["--deadline-seconds", str(deadline)]
        print(f"⏫ deadline {deadline // 60} min, hard stop {timeout // 60} min")
        try:
            proc = subprocess.run(cmd, timeout=timeout, check=False)  # nosec B603
            success = proc.returncode == 0
        except subprocess.TimeoutExpired:
            summary += (
                f"❌ the upgrade driver ran past {timeout // 60} minutes and was "
                "stopped; its teardown may not have finished\n\n"
            )
        summary_path = os.path.join(work_dir, "summary.txt")
        if os.path.isfile(summary_path):
            with open(summary_path) as f:
                summary += f.read()
        else:
            summary += "❌ the upgrade driver wrote no summary"
    except Exception as e:  # noqa: BLE001 - reported as the run's result
        summary += f"❌ the upgrade run failed before the driver finished: {e}"
    finally:
        if iam_created:
            for finding in cleanup_iam_resources(stack_name):
                summary += f"\n⚠️ IAM cleanup: {finding}"
    if not success:
        analysis = generate_migration_failure_summary(
            summary,
            migration_failure_evidence(work_dir),
            description=TERRAFORM_UPGRADE_ANALYSIS_DESCRIPTION,
        )
        summary = f"{analysis}\n\n{summary}"
    return success, summary


TERRAFORM_UPGRADE_ANALYSIS_DESCRIPTION = (
    "The weekly Terraform-upgrade integration test of the IDP accelerator failed. "
    "It deploys the newest published release's Terraform module, seeds it, "
    "upgrades it in place with `idp-cli deploy --terraform` to the module built "
    "from the commit under test, verifies identities, data, sign-in, processing "
    "and an empty re-plan, and destroys the deployment."
)


# ---------------------------------------------------------------------------
# Weekly Terraform no-CloudFormation run (IDP_RUN_TERRAFORM_NO_CLOUDFORMATION=true)
#
# Instead of the primary suite, the build runs
# scripts/sdlc/terraform_no_cloudformation_test.py against the module this build
# published: `idp-cli deploy --terraform --terraform-no-label` with credentials
# that deny every `cloudformation:` action (an sts:AssumeRole of this run's
# TFDeployRole with a session policy denying `cloudformation:*`), an empty re-plan
# under the same deny, no label stack, a processed document, the sample
# extension installed, re-planned, updated and uninstalled with `idp-feature-cli
# deploy --terraform`, the retired runner's two API operations refused, the
# extension installed and uninstalled again with `--terraform-state runner` in the
# state location the host kept for it, and no CloudFormation or Cloud Control call
# in CloudTrail by those sessions or the deployment's roles; then it tears the
# deployment down. The TFDeployRole comes from the same `-iam` pre-stack a
# Terraform nightly uses, with the ECS grants a runner host needed before the
# runner was removed (TERRAFORM_EXTENSION_RUNNER_ROLE_ADDITIONS, still added); the
# driver's own reads, upload and
# CloudTrail lookup run as the build, and its destroy's providers assume the
# TFDeployRole without the deny.
# ---------------------------------------------------------------------------

TERRAFORM_NO_CLOUDFORMATION_VARIABLE = "IDP_RUN_TERRAFORM_NO_CLOUDFORMATION"
#: Heads the summary and marks the failure email on a no-CloudFormation run, so
#: its result is never read as a nightly's.
TERRAFORM_NO_CLOUDFORMATION_RUN_LABEL = "WEEKLY TERRAFORM NO-CLOUDFORMATION RUN"
#: The CodeBuild project timeout the run needs. The driver budgets about two
#: hours end to end (its own docstring: the apply, one document, the extension's
#: install, re-plan, update and uninstall, its runner-state install and uninstall, up
#: to half an hour of CloudTrail delivery, the destroy), and publish and the `-iam`
#: pre-stack come in front of it. A shorter build is refused before publish
#: (terraform_no_cloudformation_timeout_shortfall).
#: The run deploys into the VPC, so its destroy also waits
#: TERRAFORM_ENI_RELEASE_SECONDS for Lambda's network interfaces, which this adds.
TERRAFORM_NO_CLOUDFORMATION_MIN_TIMEOUT_MINUTES = (
    180 + TERRAFORM_ENI_RELEASE_SECONDS // 60
)
#: What the driver's failure teardown needs: the extension's (the CLI's destroy,
#: of the local-state install, the runner-state one or both), one deployment's
#: destroy (25 and 51 minutes in two local
#: runs of the same module size, before the destroy waited for the network
#: interfaces, which adds TERRAFORM_ENI_RELEASE_SECONDS) and the sweep, and the
#: `-iam` cleanup after it.
TERRAFORM_NO_CLOUDFORMATION_RESERVE_SECONDS = 80 * 60 + TERRAFORM_ENI_RELEASE_SECONDS


def terraform_no_cloudformation_mode(
    environ: dict | None = None, options: dict | None = None
) -> bool:
    """Whether this build runs the no-CloudFormation test:
    IDP_RUN_TERRAFORM_NO_CLOUDFORMATION in the environment (a run started by
    hand), else the schedule's choice in ci_run_options.json. main() writes the
    answer back to the environment."""
    env = os.environ if environ is None else environ
    value = str(env.get(TERRAFORM_NO_CLOUDFORMATION_VARIABLE, "")).strip().lower()
    if not value and isinstance(options, dict):
        value = "true" if options.get("terraform_no_cloudformation") is True else ""
    return value == "true"


def terraform_no_cloudformation_unsupported_reason(
    environ: dict | None = None,
) -> str | None:
    """Why this build cannot be a no-CloudFormation run, or None. The run replaces
    the primary suite, so it combines with nothing that changes the primary suite,
    nor with the other weekly Terraform runs that replace it too."""
    env = os.environ if environ is None else environ
    name = TERRAFORM_NO_CLOUDFORMATION_VARIABLE
    if terraform_run(env):
        return (
            f"{name}=true cannot be combined with {IAC_VARIABLE}=terraform: the "
            "no-CloudFormation run replaces the primary suite"
        )
    for other in (
        TERRAFORM_MIGRATION_VARIABLE,
        TERRAFORM_UPGRADE_VARIABLE,
        CFN_UPGRADE_VARIABLE,
    ):
        if str(env.get(other, "")).strip().lower() == "true":
            return (
                f"{name}=true cannot be combined with {other}=true; give each its "
                "own schedule"
            )
    if variant_probe_run(env):
        return (
            f"{name}=true cannot be combined with IDP_RUN_PROBES=true; give each "
            "its own schedule"
        )
    region = region_run(env)
    if region is not None:
        return (
            f"{name}=true runs in {PRIMARY_CI_REGION} only; this build is in {region}"
        )
    return None


def label_terraform_no_cloudformation_run(
    summary_text: str, environ: dict | None = None
) -> str:
    env = os.environ if environ is None else environ
    if str(env.get(TERRAFORM_NO_CLOUDFORMATION_VARIABLE, "")).strip().lower() != "true":
        return summary_text
    return (
        f"🚫 {TERRAFORM_NO_CLOUDFORMATION_RUN_LABEL} — this build's Terraform module "
        "was deployed with every cloudformation: action denied, and CloudTrail was "
        "checked for CloudFormation calls. This is not the nightly result.\n\n"
        + summary_text
    )


def terraform_no_cloudformation_timeout_shortfall(codebuild=None) -> str | None:
    """Why this build is too short for a no-CloudFormation run, or None; checked
    before publish, as terraform_upgrade_timeout_shortfall is."""
    minutes = build_timeout_minutes(codebuild)
    if minutes is None or minutes >= TERRAFORM_NO_CLOUDFORMATION_MIN_TIMEOUT_MINUTES:
        return None
    return (
        f"this build's timeout is {minutes} min, and a Terraform no-CloudFormation "
        f"run needs at least {TERRAFORM_NO_CLOUDFORMATION_MIN_TIMEOUT_MINUTES}; "
        "update the CI account's codepipeline stack "
        "(scripts/sdlc/cfn/codepipeline-s3.yml) first"
    )


#: Why a no-CloudFormation run cannot start without the persistent test VPC.
TERRAFORM_NO_CLOUDFORMATION_NO_VPC_TEXT = (
    "the no-CloudFormation run deploys its host into the persistent test VPC, "
    "which is not configured (IDP_TEST_VPC_ID / IDP_TEST_PRIVATE_SUBNET_IDS / "
    "IDP_TEST_LAMBDA_SG_ID / IDP_TEST_APIGW_VPCE_ID); deploy the CI account's "
    "codepipeline stack with CreateTestVpc=true (scripts/sdlc/cfn/codepipeline-s3.yml)"
)


def terraform_no_cloudformation_vpc_shortfall(
    environ: dict | None = None,
) -> str | None:
    """Why this build has no test VPC for a no-CloudFormation run, or None;
    checked before publish, as the timeout is, so a build without one stops in
    seconds. run_terraform_no_cloudformation checks again before it creates
    anything."""
    if _test_vpc_params(environ) is None:
        return TERRAFORM_NO_CLOUDFORMATION_NO_VPC_TEXT
    return None


def terraform_no_cloudformation_driver_command(
    stack_name,
    admin_email,
    module_url,
    terraform_bin,
    work_dir,
    region,
    account,
    role_arn,
    boundary_arn,
    vpc_params=None,
):
    """The no-CloudFormation driver's argv. The denied sessions are assumed from
    the run's TFDeployRole (``--deploy-role-arn``), so the deny applies on top of
    exactly the identity a Terraform nightly deploys with; the destroy's providers
    assume the same role without it. The boundary is a deploy parameter, as on the
    upgrade run, followed by ``vpc_params`` (:func:`_test_vpc_params`) when given."""
    pairs = [f"PermissionsBoundaryArn={boundary_arn}"]
    pairs += [f"{key}={value}" for key, value in (vpc_params or {}).items()]
    return [
        sys.executable,
        "scripts/sdlc/terraform_no_cloudformation_test.py",
        "--stack-name",
        stack_name,
        "--admin-email",
        admin_email,
        "--region",
        region,
        "--module-url",
        module_url,
        "--work-dir",
        work_dir,
        "--terraform-bin",
        terraform_bin,
        "--deploy-role-arn",
        role_arn,
        "--terraform-assume-role-arn",
        role_arn,
        "--expected-account",
        account,
        "--parameters",
        ",".join(pairs),
    ]


def run_terraform_no_cloudformation(
    stack_name, module_url, terraform_bin, started=None
):
    """Run the no-CloudFormation driver against ``module_url`` (this build's).
    Returns ``(success, summary_text)``; never raises. ``started`` is the build's
    ``time.monotonic()`` at start, for the time budget."""
    region = ci_region()
    work_dir = terraform_work_directory(f"nocfn-{stack_name}")
    os.makedirs(work_dir, exist_ok=True)
    summary = f"MODULE: this build ({module_url})\n\n"
    success = False
    iam_created = False
    try:
        print("🚫 Terraform no-CloudFormation run: this build's module")
        # The host goes into the persistent test VPC. That was chosen for the
        # extension Terraform runner's Fargate task, which needed the VPC's NAT
        # gateway: the CI account's VPC Block Public Access (block-ingress) drops
        # the replies to traffic through the default VPC's internet gateway. The
        # runner was removed in 0.7.1, and the run still deploys into the VPC, so
        # it keeps testing the configuration it has been measured with. Refused
        # before anything is created when the test VPC is not configured.
        vpc_params = _test_vpc_params()
        if vpc_params is None:
            return False, summary + f"❌ {TERRAFORM_NO_CLOUDFORMATION_NO_VPC_TEXT}"
        # The driver deploys the host with EnableExtensionTerraformRunner=true,
        # which keeps the runner's state location for the runner-state phases.
        role_arn, boundary_arn = create_iam_resources(
            stack_name,
            terraform_deployer_arn=_caller_principal_arn(),
            extension_runner=True,
        )
        iam_created = True
        if not role_arn or not boundary_arn or not _wait_until_assumable(role_arn):
            return False, summary + (
                f"❌ the run's TFDeployRole for {stack_name} was not usable"
            )
        account = boto3.client("sts").get_caller_identity()["Account"]
        cmd = terraform_no_cloudformation_driver_command(
            stack_name,
            SUPPRESS_INVITE_ADMIN_EMAIL,
            module_url,
            terraform_bin,
            work_dir,
            region,
            account,
            role_arn,
            boundary_arn,
            vpc_params=vpc_params,
        )
        deadline, timeout = terraform_migration_budget(
            time.monotonic() - started if started is not None else 0,
            build_timeout_minutes(),
            reserve_seconds=TERRAFORM_NO_CLOUDFORMATION_RESERVE_SECONDS,
            fallback_minutes=TERRAFORM_NO_CLOUDFORMATION_MIN_TIMEOUT_MINUTES,
        )
        cmd += ["--deadline-seconds", str(deadline)]
        print(f"🚫 deadline {deadline // 60} min, hard stop {timeout // 60} min")
        try:
            proc = subprocess.run(cmd, timeout=timeout, check=False)  # nosec B603
            success = proc.returncode == 0
        except subprocess.TimeoutExpired:
            summary += (
                f"❌ the no-CloudFormation driver ran past {timeout // 60} minutes "
                "and was stopped; its teardown may not have finished\n\n"
            )
        summary_path = os.path.join(work_dir, "summary.txt")
        if os.path.isfile(summary_path):
            with open(summary_path) as f:
                summary += f.read()
        else:
            summary += "❌ the no-CloudFormation driver wrote no summary"
    except Exception as e:  # noqa: BLE001 - reported as the run's result
        summary += (
            f"❌ the no-CloudFormation run failed before the driver finished: {e}"
        )
    finally:
        if iam_created:
            for finding in cleanup_iam_resources(stack_name):
                summary += f"\n⚠️ IAM cleanup: {finding}"
    if not success:
        analysis = generate_migration_failure_summary(
            summary,
            migration_failure_evidence(work_dir),
            description=TERRAFORM_NO_CLOUDFORMATION_ANALYSIS_DESCRIPTION,
        )
        summary = f"{analysis}\n\n{summary}"
    return success, summary


TERRAFORM_NO_CLOUDFORMATION_ANALYSIS_DESCRIPTION = (
    "The weekly Terraform no-CloudFormation integration test of the IDP "
    "accelerator failed. It deploys the Terraform module built from the commit "
    "under test with `idp-cli deploy --terraform --terraform-no-label`, using "
    "credentials whose session policy denies every cloudformation: action, then "
    "checks an empty re-plan under the same deny, that no label stack exists, that "
    "a document is processed, installs, re-plans, updates and uninstalls the sample "
    "extension with `idp-feature-cli deploy --terraform` under the same deny, "
    "checks that the retired extension Terraform runner's API operations "
    "(startExtensionTerraformRun, getExtensionTerraformRun) are refused, "
    "installs and uninstalls the extension again with `--terraform-state runner` "
    "in the runner's state bucket the host kept, checks that CloudTrail recorded "
    "no CloudFormation or Cloud Control call by any of those sessions or the "
    "deployment's roles, and destroys the deployment."
)


# ---------------------------------------------------------------------------
# Weekly CloudFormation-upgrade run (IDP_RUN_CFN_UPGRADE=true)
#
# Instead of the primary suite, the build runs scripts/sdlc/cfn_upgrade_test.py: it
# deploys the newest published release's CloudFormation template (FROM, resolved
# from the public release bucket's idp-main-latest.json pointer, then taken from
# that release's own idp-main_<version>.yaml), installs that release's published
# docs-by-status extension, seeds a document, an Admin and a profile, proves that
# updating the main stack first is refused by `idp-cli upgrade check` and by
# ImageBootstrapPreflight naming the extension, then updates the extension and the
# main stack to what this build published, runs Step 3, checks the extension,
# the seed and the neutraliser, and deletes both stacks. Every stack goes through
# this run's `-iam` CloudFormation service role, as a nightly's does.
# ---------------------------------------------------------------------------

CFN_UPGRADE_VARIABLE = "IDP_RUN_CFN_UPGRADE"
#: Heads the summary and marks the failure email on a CloudFormation-upgrade run,
#: so its result is never read as a nightly's.
CFN_UPGRADE_RUN_LABEL = "WEEKLY CLOUDFORMATION UPGRADE RUN"
#: The CodeBuild project timeout the run needs. The driver took 78 minutes end to
#: end in one run from 0.6.18 (its own docstring has the phases), and publish and
#: the `-iam` pre-stack come in front of it: the publish took 24 minutes on a warm
#: host, and a cold CI cache takes longer. 180 leaves an hour for a slow update or
#: a slow publish; the project's 240 covers it, and a shorter build is refused
#: before publish (cfn_upgrade_timeout_shortfall).
CFN_UPGRADE_MIN_TIMEOUT_MINUTES = 180
#: What the driver's failure teardown needs: the extension's delete, the main
#: stack's delete with its retained buckets (14 minutes for both in the measured
#: run, so this allows for a slow one), and the `-iam` cleanup after it.
CFN_UPGRADE_RESERVE_SECONDS = 40 * 60
#: The extension the run installs (cfn_upgrade_test.DEFAULT_EXTENSION_ID).
CFN_UPGRADE_EXTENSION_ID = "docs-by-status"


def cfn_upgrade_mode(environ: dict | None = None, options: dict | None = None) -> bool:
    """Whether this build runs the CloudFormation-upgrade test: IDP_RUN_CFN_UPGRADE
    in the environment (a run started by hand), else the schedule's choice in
    ci_run_options.json. main() writes the answer back to the environment."""
    env = os.environ if environ is None else environ
    value = str(env.get(CFN_UPGRADE_VARIABLE, "")).strip().lower()
    if not value and isinstance(options, dict):
        value = "true" if options.get("cfn_upgrade") is True else ""
    return value == "true"


def cfn_upgrade_unsupported_reason(environ: dict | None = None) -> str | None:
    """Why this build cannot be a CloudFormation-upgrade run, or None. The run
    replaces the primary suite, so it combines with nothing that changes the
    primary suite, nor with the weekly Terraform runs that replace it too."""
    env = os.environ if environ is None else environ
    name = CFN_UPGRADE_VARIABLE
    if terraform_run(env):
        return (
            f"{name}=true cannot be combined with {IAC_VARIABLE}=terraform: the "
            "CloudFormation-upgrade run replaces the primary suite"
        )
    for other in (
        TERRAFORM_MIGRATION_VARIABLE,
        TERRAFORM_UPGRADE_VARIABLE,
        TERRAFORM_NO_CLOUDFORMATION_VARIABLE,
    ):
        if str(env.get(other, "")).strip().lower() == "true":
            return (
                f"{name}=true cannot be combined with {other}=true; give each its "
                "own schedule"
            )
    if variant_probe_run(env):
        return (
            f"{name}=true cannot be combined with IDP_RUN_PROBES=true; give each "
            "its own schedule"
        )
    region = region_run(env)
    if region is not None:
        return (
            f"{name}=true runs in {PRIMARY_CI_REGION} only; this build is in {region}"
        )
    return None


def label_cfn_upgrade_run(summary_text: str, environ: dict | None = None) -> str:
    env = os.environ if environ is None else environ
    if str(env.get(CFN_UPGRADE_VARIABLE, "")).strip().lower() != "true":
        return summary_text
    return (
        f"⏫ {CFN_UPGRADE_RUN_LABEL} — a CloudFormation stack of the newest "
        "published release, with an extension installed, was upgraded in place to "
        "this build's. This is not the nightly result.\n\n" + summary_text
    )


def cfn_upgrade_timeout_shortfall(codebuild=None) -> str | None:
    """Why this build is too short for a CloudFormation-upgrade run, or None;
    checked before publish, as terraform_upgrade_timeout_shortfall is."""
    minutes = build_timeout_minutes(codebuild)
    if minutes is None or minutes >= CFN_UPGRADE_MIN_TIMEOUT_MINUTES:
        return None
    return (
        f"this build's timeout is {minutes} min, and a CloudFormation-upgrade run "
        f"needs at least {CFN_UPGRADE_MIN_TIMEOUT_MINUTES}; update the CI account's "
        "codepipeline stack (scripts/sdlc/cfn/codepipeline-s3.yml) first"
    )


def resolve_cfn_upgrade_source(region: str) -> tuple[dict | None, str | None]:
    """``(source, None)`` from :func:`resolve_cfn_upgrade_from`, or
    ``(None, reason)``; resolved before publish, as resolve_upgrade_source is."""
    try:
        return resolve_cfn_upgrade_from(region, CFN_UPGRADE_EXTENSION_ID), None
    except Exception as e:  # noqa: BLE001 - reported as the run's result
        return None, f"the release to upgrade from could not be resolved: {e}"


def _template_description_version(text: str) -> str | None:
    match = re.search(r"^Description:.*\(v(\d+\.\d+\.\d+)\)", text, re.MULTILINE)
    return match.group(1) if match else None


def resolve_cfn_upgrade_from(
    region: str,
    extension_id: str,
    version: str | None = None,
    fetch: Callable[[str], bytes] | None = None,
) -> dict:
    """The release a CloudFormation-upgrade run deploys first, and its extension.

    Reads the release bucket's ``idp-main-latest.json`` for ``region`` once (the
    pointer the web UI's update indicator reads, beside TEMPLATE_URLS's
    ``idp-main.yaml``, imported rather than restated) unless ``version`` names the
    release. Only its ``version`` is taken from it: the template is that version's
    own ``idp-main_<version>.yaml``, which no publish overwrites, and the pointer's
    ``templateUrl`` must be that key or it is refused, since it would mean the
    release layout changed. The template's Description must name the version.

    The extension comes from that release's own catalog,
    ``<version>/config_library/catalog.json``: its ``artifactBucket`` and
    ``artifactPrefix`` locate the version-free ``template.yaml``, which every
    publish overwrites, so the template read there must report the catalog's
    ``latestVersion`` as its ``InstalledVersion`` and reference this release's
    artifacts (``<prefix>/<version>/``), or it is refused as another release's.

    Returns ``{"version", "template_url", "template_sha256", "pointer_url",
    "catalog_url", "extension": {"feature_id", "version", "template_url",
    "template_sha256", "template_text", "artifact_bucket"}}``; raises ValueError
    naming what is wrong.
    """
    from idp_cli.cli import TEMPLATE_URLS
    from idp_feature_sdk.host_values import load_template_text

    read = fetch or _fetch_public_https
    latest_url = TEMPLATE_URLS.get(region)
    if not latest_url:
        raise ValueError(f"no published release bucket is known for {region}")
    base = latest_url.rpartition("/")[0]
    pointer_url = f"{base}/idp-main-latest.json"
    if version is None:
        try:
            pointer = json.loads(read(pointer_url))
        except ValueError as e:
            raise ValueError(f"{pointer_url} is not JSON: {e}") from e
        if not isinstance(pointer, dict):
            raise ValueError(f"{pointer_url} is not a JSON object")
        version = pointer.get("version")
        if not isinstance(version, str) or not _RELEASE_VERSION_RE.match(version):
            raise ValueError(f"{pointer_url} names no release version: {version!r}")
        expected = f"{base}/idp-main_{version}.yaml"
        if pointer.get("templateUrl") != expected:
            raise ValueError(
                f"{pointer_url} names templateUrl {pointer.get('templateUrl')!r}, "
                f"not the release's own key {expected}"
            )
    elif not _RELEASE_VERSION_RE.match(version):
        raise ValueError(f"{version!r} is not a release version")
    template_url = f"{base}/idp-main_{version}.yaml"
    template = read(template_url)
    named = _template_description_version(template.decode("utf-8", "replace"))
    if named != version:
        raise ValueError(
            f"{template_url}'s Description names release {named!r}, not {version}"
        )

    catalog_url = f"{base}/{version}/config_library/catalog.json"
    try:
        catalog = json.loads(read(catalog_url))
    except ValueError as e:
        raise ValueError(f"{catalog_url} is not JSON: {e}") from e
    entry = next(
        (
            f
            for f in (catalog.get("features") if isinstance(catalog, dict) else None)
            or []
            if isinstance(f, dict) and f.get("featureId") == extension_id
        ),
        None,
    )
    if not entry or not entry.get("artifactBucket") or not entry.get("artifactPrefix"):
        raise ValueError(
            f"{catalog_url} lists no published {extension_id} with an artifact "
            "bucket and prefix"
        )
    ext_version = entry.get("latestVersion")
    ext_url = (
        f"https://s3.{region}.amazonaws.com/{entry['artifactBucket']}/"
        f"{entry['artifactPrefix']}/template.yaml"
    )
    ext_bytes = read(ext_url)
    ext_text = ext_bytes.decode("utf-8")
    installed = (
        (load_template_text(ext_text).get("Outputs") or {}).get("InstalledVersion")
        or {}
    ).get("Value")
    if installed != ext_version:
        raise ValueError(
            f"{ext_url} reports InstalledVersion {installed!r}, but release "
            f"{version}'s catalog lists {extension_id} {ext_version}: the "
            "version-free template is another release's"
        )
    release_prefix = entry["artifactPrefix"].partition("/extensions/")[0]
    if f"{release_prefix}/{version}/" not in ext_text:
        raise ValueError(
            f"{ext_url} references no artifact of release {version} "
            f"({release_prefix}/{version}/): it is another release's"
        )
    return {
        "version": version,
        "template_url": template_url,
        "template_sha256": hashlib.sha256(template).hexdigest(),
        "pointer_url": pointer_url,
        "catalog_url": catalog_url,
        "extension": {
            "feature_id": extension_id,
            "version": ext_version,
            "template_url": ext_url,
            "template_sha256": hashlib.sha256(ext_bytes).hexdigest(),
            "template_text": ext_text,
            "artifact_bucket": entry["artifactBucket"],
        },
    }


def cfn_upgrade_driver_command(
    stack_name,
    admin_email,
    template_url,
    work_dir,
    region,
    account,
    role_arn,
    boundary_arn,
    from_version,
):
    """The CloudFormation-upgrade driver's argv. Every stack it creates or updates
    goes through the run's service role, and the boundary that role requires is
    both stacks' PermissionsBoundaryArn. ``from_version`` is the release main()
    resolved before publishing, so the driver deploys exactly that one."""
    return [
        sys.executable,
        "scripts/sdlc/cfn_upgrade_test.py",
        "--stack-name",
        stack_name,
        "--admin-email",
        admin_email,
        "--region",
        region,
        "--to-template-url",
        template_url,
        "--from-version",
        from_version,
        "--work-dir",
        work_dir,
        "--role-arn",
        role_arn,
        "--permissions-boundary-arn",
        boundary_arn,
        "--expected-account",
        account,
    ]


def cfn_upgrade_extension_stack_name(stack_name, source=None):
    """The extension stack the upgrade driver installs (``<stack>-feature-<id>``,
    cfn_upgrade_test.Run.extension_stack), for the resolved release's extension
    or the driver's default one."""
    feature_id = ((source or {}).get("extension") or {}).get("feature_id")
    return f"{stack_name}-feature-{feature_id or CFN_UPGRADE_EXTENSION_ID}"


def run_cfn_upgrade(stack_name, template_url, started=None, source=None):
    """Run the CloudFormation-upgrade driver from the newest published release to
    ``template_url`` (this build's). Returns ``(success, summary_text)``; never
    raises. ``started`` is the build's ``time.monotonic()`` at start. ``source`` is
    the release main() resolved before publishing; without it it is resolved here.
    The `-iam` pre-stack is deleted afterwards only once the driver's stack is
    confirmed gone, for the reason cleanup_stack keeps it otherwise."""
    region = ci_region()
    work_dir = terraform_work_directory(f"cfnup-{stack_name}")
    os.makedirs(work_dir, exist_ok=True)
    summary = ""
    success = False
    iam_created = False
    try:
        source = source or resolve_cfn_upgrade_from(region, CFN_UPGRADE_EXTENSION_ID)
        summary += (
            f"FROM: release {source['version']} ({source['template_url']}, named by "
            f"{source['pointer_url']}), with {CFN_UPGRADE_EXTENSION_ID} "
            f"{source['extension']['version']}\n"
            f"TO: this build ({template_url})\n\n"
        )
        print(f"⏫ CloudFormation upgrade run: {source['version']} -> this build")
        role_arn, boundary_arn = create_iam_resources(stack_name)
        iam_created = True
        if not role_arn or not boundary_arn:
            return False, summary + (
                f"❌ the run's CloudFormation service role for {stack_name} was not "
                "created"
            )
        account = boto3.client("sts").get_caller_identity()["Account"]
        cmd = cfn_upgrade_driver_command(
            stack_name,
            SUPPRESS_INVITE_ADMIN_EMAIL,
            template_url,
            work_dir,
            region,
            account,
            role_arn,
            boundary_arn,
            source["version"],
        )
        deadline, timeout = terraform_migration_budget(
            time.monotonic() - started if started is not None else 0,
            build_timeout_minutes(),
            reserve_seconds=CFN_UPGRADE_RESERVE_SECONDS,
            fallback_minutes=CFN_UPGRADE_MIN_TIMEOUT_MINUTES,
        )
        cmd += ["--deadline-seconds", str(deadline)]
        print(f"⏫ deadline {deadline // 60} min, hard stop {timeout // 60} min")
        try:
            proc = subprocess.run(cmd, timeout=timeout, check=False)  # nosec B603
            success = proc.returncode == 0
        except subprocess.TimeoutExpired:
            summary += (
                f"❌ the CloudFormation-upgrade driver ran past {timeout // 60} "
                "minutes and was stopped; its teardown may not have finished\n\n"
            )
        summary_path = os.path.join(work_dir, "summary.txt")
        if os.path.isfile(summary_path):
            with open(summary_path) as f:
                summary += f.read()
        else:
            summary += "❌ the CloudFormation-upgrade driver wrote no summary"
    except Exception as e:  # noqa: BLE001 - reported as the run's result
        summary += (
            f"❌ the CloudFormation-upgrade run failed before the driver finished: {e}"
        )
    finally:
        if iam_created:
            deletion = _confirm_stack_deleted(stack_name)
            if deletion.deleted:
                # The extension stack deletes through the same service role, so
                # the pre-stack is kept while it stands as well.
                deletion = _confirm_stack_deleted(
                    cfn_upgrade_extension_stack_name(stack_name, source)
                )
            if deletion.deleted:
                for finding in cleanup_iam_resources(stack_name):
                    summary += f"\n⚠️ IAM cleanup: {finding}"
            else:
                summary += (
                    f"\n⚠️ IAM cleanup skipped: {deletion.finding()}; {stack_name}-iam "
                    "and its boundary policy were kept, because the stack deletes "
                    "through the service role they hold and a retry needs it"
                )
    if not success:
        analysis = generate_migration_failure_summary(
            summary,
            migration_failure_evidence(work_dir),
            description=CFN_UPGRADE_ANALYSIS_DESCRIPTION,
        )
        summary = f"{analysis}\n\n{summary}"
    return success, summary


CFN_UPGRADE_ANALYSIS_DESCRIPTION = (
    "The weekly CloudFormation-upgrade integration test of the IDP accelerator "
    "failed. It deploys the newest published release's CloudFormation template "
    "and that release's docs-by-status extension, seeds a document, a user and a "
    "configuration profile, checks that updating the main stack before the "
    "extension is refused by `idp-cli upgrade check` and by ImageBootstrapPreflight, "
    "updates the extension and then the main stack to the templates built from "
    "the commit under test, runs the integration suite's Step 3, verifies the "
    "extension, the seeded data, the upgrade shim and the neutraliser, and deletes "
    "both stacks."
)


#: The driver's context beside run.json in a migration run's mirror
#: (MIRROR_CONTEXT in terraform_migration_test.py).
TERRAFORM_MIGRATION_CONTEXT_KEY = "context.json"


def _migration_run_created_anything(client, bucket, prefix, keys) -> bool:
    """Whether the mirrored context says the run created something. No context,
    or one that cannot be read, counts as created: the reap then runs, and the
    driver's own checks decide."""
    key = prefix + TERRAFORM_MIGRATION_CONTEXT_KEY
    if key not in keys:
        return True
    try:
        context = json.loads(client.get_object(Bucket=bucket, Key=key)["Body"].read())
    except Exception:  # noqa: BLE001
        return True
    return bool(context.get("created"))


def _remove_s3_prefix(client, bucket, prefix) -> None:
    """Delete every object version and delete marker under ``prefix``."""
    paginator = client.get_paginator("list_object_versions")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for item in page.get("Versions", []) + page.get("DeleteMarkers", []):
            client.delete_object(
                Bucket=bucket, Key=item["Key"], VersionId=item["VersionId"]
            )


def _reap_terraform_migration(new_name, bucket, keys, s3=None):
    """Tear down one dead migration run from its mirror: the driver's own
    ``--resume --teardown-only``, in a scratch work directory it rebuilds from the
    mirror, as the run's TFDeployRole, with the names and IAM path its
    ``run.json`` records. The driver's own checks still decide what it may delete
    (stored names, account, a run that created something). Returns
    ``{"findings": [...], "timed_out": bool}``; no findings means destroyed, the
    `-iam` pre-stack included."""
    client = s3 or boto3.client("s3", config=_THROTTLE_RETRY_CONFIG)
    prefix = f"{TERRAFORM_MIGRATION_STATE_PREFIX}{new_name}/"
    if prefix + TERRAFORM_RUN_RECORD not in keys:
        return {
            "findings": [
                f"{new_name}: s3://{bucket}/{prefix} has no {TERRAFORM_RUN_RECORD}, "
                "so the run's role and names are unknown; destroy it by hand"
            ],
            "timed_out": False,
        }
    record = json.loads(
        client.get_object(Bucket=bucket, Key=prefix + TERRAFORM_RUN_RECORD)[
            "Body"
        ].read()
    )
    if not _migration_run_created_anything(client, bucket, prefix, keys):
        # Refused before it created anything (a preflight that failed, say): the
        # build already removed its `-iam` pre-stack, so there is no role to
        # assume and nothing to destroy. Read with this build's own credentials.
        print(f"[{new_name}] the dead run created nothing; removing its mirror")
        _remove_s3_prefix(client, bucket, prefix)
        return {
            "findings": [f"{new_name}: {f}" for f in cleanup_iam_resources(new_name)],
            "timed_out": False,
        }
    with tempfile.TemporaryDirectory(prefix="idp-tfmig-reap-") as tmp:
        env = dict(os.environ)
        if _deploy_role_is_gone(record["role_arn"]):
            # The run's `-iam` pre-stack was deleted while its state still stood;
            # assuming the role can only fail. Tear down with this build's own
            # credentials, and let the driver's findings report what they cannot do.
            print(
                f"[{new_name}] ⚠️ the deploy role {record['role_arn']} no longer "
                "exists; tearing down with this build's own credentials"
            )
        else:
            config_path = os.path.join(tmp, "aws-config")
            with open(config_path, "w") as f:
                f.write(
                    render_migration_aws_config(record["role_arn"], record["region"])
                )
            for name in (
                "AWS_ACCESS_KEY_ID",
                "AWS_SECRET_ACCESS_KEY",
                "AWS_SESSION_TOKEN",
            ):
                env.pop(name, None)
            env.update(
                AWS_CONFIG_FILE=config_path,
                AWS_PROFILE=TERRAFORM_MIGRATION_PROFILE,
                AWS_SDK_LOAD_CONFIG="1",
            )
        cmd = terraform_migration_driver_command(
            record["old_name"],
            new_name,
            record["module_url"],
            ensure_terraform_binary(),
            os.path.join(tmp, "work"),
            record["region"],
            record["account"],
            record["boundary_arn"],
            state_mirror=f"s3://{bucket}/{prefix}",
        ) + ["--resume", "--teardown-only"]
        try:
            proc = subprocess.run(
                cmd,
                env=env,
                timeout=TERRAFORM_MIGRATION_REAP_TIMEOUT_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {
                "findings": [
                    f"{new_name}: the migration teardown ran past "
                    f"{TERRAFORM_MIGRATION_REAP_TIMEOUT_SECONDS // 60} minutes"
                ],
                "timed_out": True,
            }
    if proc.returncode != 0:
        return {
            "findings": [
                f"{new_name}: the migration teardown exited {proc.returncode}; its "
                "log is above"
            ],
            "timed_out": False,
        }
    return {
        "findings": [f"{new_name}: {f}" for f in cleanup_iam_resources(new_name)],
        "timed_out": False,
    }


def _manual_migration_destroy_note(new_name, bucket, failures):
    prefix = f"{TERRAFORM_MIGRATION_STATE_PREFIX}{new_name}/"
    return (
        f"Terraform-migration run {new_name} could not be torn down by {failures} "
        f"reap attempt(s) and is no longer retried by builds. Its states, context "
        f"and run.json are in s3://{bucket}/{prefix}. To tear it down by hand, run "
        "scripts/sdlc/terraform_migration_test.py with --resume --teardown-only, "
        f"--state-mirror s3://{bucket}/{prefix} and the names, role, IAM path and "
        "boundary run.json records, then delete the `-iam` pre-stack and the "
        "prefix."
    )


def cleanup_stale_terraform_migrations(
    pending: set | None = None, abandoned: list | None = None
):
    """Tear down Terraform-migration runs a dead build left behind (Step 0 sweep).

    A migration run records `run.json` under TERRAFORM_MIGRATION_STATE_PREFIX
    before its driver starts, and the driver mirrors both states, its context and
    the new root there, removing the prefix once a teardown found nothing left. A
    prefix still there later is a run whose build died first.

    Stale by IDP_STACK_STALE_AGE_SECONDS since the prefix was last written. The
    driver writes the mirror at the end of every phase, and its longest phase (a
    DynamoDB time-to-live wait, about an hour) is well inside that gate, so a run
    still in flight is never reaped; and only one integration build runs at a time
    (the `integration_deploy` resource group), so none is.

    ``pending`` receives every run with a prefix still standing after this sweep,
    young or not, so cleanup_stale_idp_stacks keeps its `-iam` pre-stack, whose
    role the teardown runs as. Failed reaps are counted and abandoned to a note
    after TERRAFORM_REAP_MAX_ATTEMPTS, as cleanup_stale_terraform_deployments
    does, so one run that cannot be torn down does not fail every later build.
    """
    print("🧹 Tearing down Terraform-migration runs left by dead builds...")
    try:
        bucket = _terraform_state_bucket()
        runs = _terraform_state_listing(bucket, prefix=TERRAFORM_MIGRATION_STATE_PREFIX)
    except Exception as e:  # noqa: BLE001
        return _sweep_finding(
            "could not list the Terraform-migration state prefixes, so no dead "
            f"migration run was considered: {e}"
        )
    now = datetime.now(tz=timezone.utc)
    findings = []
    age_unestablishable = []
    for new_name, run in sorted(runs.items()):
        if pending is not None:
            pending.add(new_name)
        age = _listing_age_seconds(run["newest"], now)
        if age is None:
            age_unestablishable.append(new_name)
            continue
        if age < IDP_STACK_STALE_AGE_SECONDS:
            print(f"  [{new_name}] mirror younger than the age gate — may be in flight")
            continue
        client = boto3.client("s3", config=_THROTTLE_RETRY_CONFIG)
        prefix = f"{TERRAFORM_MIGRATION_STATE_PREFIX}{new_name}/"
        prior = _reap_attempts(client, bucket, prefix, run["keys"])
        if prior >= TERRAFORM_REAP_MAX_ATTEMPTS:
            note = _manual_migration_destroy_note(new_name, bucket, prior)
            print(f"⚠️ {note}")
            if abandoned is not None:
                abandoned.append(note)
            continue
        print(f"[{new_name}] tearing down a dead Terraform-migration run...")
        try:
            outcome = _reap_terraform_migration(new_name, bucket, run["keys"])
        except Exception as e:  # noqa: BLE001
            outcome = {
                "findings": [f"{new_name}: reap failed: {e}"],
                "timed_out": False,
            }
        if not outcome["findings"]:
            if pending is not None:
                pending.discard(new_name)
            continue
        failures = prior + 1
        _record_reap_failure(client, bucket, prefix, failures, outcome["findings"])
        if failures >= TERRAFORM_REAP_MAX_ATTEMPTS or (
            outcome["timed_out"] and prior >= 1
        ):
            note = _manual_migration_destroy_note(new_name, bucket, failures)
            print(f"⚠️ {note}")
            if abandoned is not None:
                abandoned.append(note)
        else:
            findings.extend(outcome["findings"])
    _report_age_unestablishable(
        age_unestablishable,
        "the age gate cannot be satisfied, and this path runs terraform destroy on "
        "a migration run that may still be under test",
    )
    if not runs:
        print("✅ No Terraform-migration state left by a dead run")
    return [_sweep_finding(f)[0] for f in findings] if findings else []


#: Set to an affirmative value to run this script outside CodeBuild on purpose.
LOCAL_RUN_OVERRIDE_VARIABLE = "IDP_SDLC_ALLOW_LOCAL"
#: The CodeBuild variable that marks a run as the CI build itself.
CODEBUILD_BUILD_ID_VARIABLE = "CODEBUILD_BUILD_ID"
_AFFIRMATIVE = ("1", "true", "yes", "y", "on")
USAGE = f"""usage: python3 scripts/sdlc/codebuild_deployment.py

The CI integration-test build, run by the pipeline's CodeBuild project. It takes no
arguments; what it runs is chosen by environment variables and ci_run_options.json.

Its first step sweeps the account for resources it judges leaked by earlier CI
runs, and deletes them: stacks, buckets (emptied first), IAM roles and policies,
KMS keys and log groups. Run anywhere but the CI build, that deletes resources
in whatever account the current credentials reach.

It therefore refuses to start unless {CODEBUILD_BUILD_ID_VARIABLE} is set (CodeBuild
sets it) or {LOCAL_RUN_OVERRIDE_VARIABLE}=1 is given for a deliberate run in an
account made for it, such as a leased test-pool account.
To run one stack test against a live stack, use scripts/sdlc/run_stacktest.py.
"""


def local_run_refusal(argv=None, environ=None):
    """``(exit code, text)`` when this run must stop before it touches AWS, or
    None to go ahead. Any argument stops it, ``-h``/``--help`` with exit 0 and
    anything else with exit 2, because the script takes none; with no argument,
    a run outside CodeBuild without the override stops with exit 2."""
    args = list(sys.argv[1:] if argv is None else argv)
    env = os.environ if environ is None else environ
    if args:
        if args[0] in ("-h", "--help"):
            return 0, USAGE
        return 2, f"unknown argument {args[0]!r}\n\n{USAGE}"
    if str(env.get(CODEBUILD_BUILD_ID_VARIABLE, "")).strip():
        return None
    if str(env.get(LOCAL_RUN_OVERRIDE_VARIABLE, "")).strip().lower() in _AFFIRMATIVE:
        print(
            f"⚠️ {LOCAL_RUN_OVERRIDE_VARIABLE} is set: running outside CodeBuild, "
            "and the startup sweeps will delete resources in this account",
            file=sys.stderr,
        )
        return None
    return 2, (
        f"refusing to run outside CodeBuild ({CODEBUILD_BUILD_ID_VARIABLE} is not "
        f"set)\n\n{USAGE}"
    )


def main():
    """Main execution function"""
    # Before anything else, and before any AWS client exists: the startup sweeps
    # delete resources in whatever account the credentials reach.
    refusal = local_run_refusal()
    if refusal is not None:
        code, text = refusal
        print(text, file=sys.stdout if code == 0 else sys.stderr)
        sys.exit(code)
    # Before anything else prints: everything after this line is also written to
    # a local transcript, which is what the end-of-build failure analysis reads
    # instead of racing CloudWatch for its own output.
    transcript_path = install_suite_transcript()
    # A leased pool account (scripts/test_pool/lease.py), before any client exists.
    from pool_account_profile import apply_pool_account_profile

    apply_pool_account_profile()
    main_started = time.monotonic()

    print("Starting CodeBuild deployment process...")

    # Every CI stack (primary + all probes) uses the sentinel admin email that
    # makes the template SUPPRESS the Cognito invite email. No CI test signs in
    # via the emailed temp password (Step 12 RBAC creates its own users), and
    # each stack's admin invite burns Cognito's low daily email quota — the
    # primary plus every probe stack on a weekly run exhausts it and rolls back
    # the deploy.
    # Must match the SuppressAdminInvite condition in template.yaml.
    admin_email = SUPPRESS_INVITE_ADMIN_EMAIL
    stack_name = generate_stack_name()

    print(f"Stack Name: {stack_name}")
    print(f"Admin Email: {admin_email} (Cognito invite suppressed)")

    # initialize AI summary
    ai_summary = ""
    publish_success = False
    stack_success = False
    # Primary-suite + probe results, initialized so the consolidated summary
    # renders even if publish fails before either runs.
    result = None
    probe_results = []
    # One-line root cause carried onto the final 🎉/💥 line so the job result
    # is actionable even if the AI summary generation itself breaks.
    failure_reason = ""

    # How the primary stack is deployed (IDP_IAC, or the schedule's choice in
    # ci_run_options.json). Resolved before anything touches the account, and
    # written back to the environment so the labels and every subprocess read
    # the same answer. A value this build cannot honour ends the run here, red,
    # before a sweep or a deploy.
    run_options = read_ci_run_options()
    terraform = None
    migration = False
    upgrade = False
    upgrade_from = None
    no_cloudformation = False
    cfn_upgrade = False
    cfn_upgrade_from = None
    parity = False
    parity_twin = None
    try:
        iac = iac_mode(options=run_options)
        os.environ[IAC_VARIABLE] = iac
        migration = terraform_migration_mode(options=run_options)
        os.environ[TERRAFORM_MIGRATION_VARIABLE] = "true" if migration else ""
        os.environ[TERRAFORM_VPC_VARIABLE] = (
            "true" if terraform_vpc_mode(options=run_options) else ""
        )
        if migration:
            refusal = (
                terraform_migration_unsupported_reason()
                or terraform_migration_timeout_shortfall()
            )
            if refusal:
                raise ValueError(refusal)
            print("🔀 Weekly Terraform-migration run: the primary suite does not run")
            terraform_bin = ensure_terraform_binary()
        upgrade = terraform_upgrade_mode(options=run_options)
        os.environ[TERRAFORM_UPGRADE_VARIABLE] = "true" if upgrade else ""
        if upgrade:
            refusal = (
                terraform_upgrade_unsupported_reason()
                or terraform_upgrade_timeout_shortfall()
            )
            if refusal:
                raise ValueError(refusal)
            print("⏫ Weekly Terraform-upgrade run: the primary suite does not run")
            terraform_bin = ensure_terraform_binary()
        no_cloudformation = terraform_no_cloudformation_mode(options=run_options)
        os.environ[TERRAFORM_NO_CLOUDFORMATION_VARIABLE] = (
            "true" if no_cloudformation else ""
        )
        if no_cloudformation:
            refusal = (
                terraform_no_cloudformation_unsupported_reason()
                or terraform_no_cloudformation_timeout_shortfall()
                or terraform_no_cloudformation_vpc_shortfall()
            )
            if refusal:
                raise ValueError(refusal)
            print(
                "🚫 Weekly Terraform no-CloudFormation run: the primary suite does "
                "not run"
            )
            terraform_bin = ensure_terraform_binary()
        cfn_upgrade = cfn_upgrade_mode(options=run_options)
        os.environ[CFN_UPGRADE_VARIABLE] = "true" if cfn_upgrade else ""
        if cfn_upgrade:
            refusal = (
                cfn_upgrade_unsupported_reason() or cfn_upgrade_timeout_shortfall()
            )
            if refusal:
                raise ValueError(refusal)
            print(
                "⏫ Weekly CloudFormation-upgrade run: the primary suite does not run"
            )
        if iac == IAC_TERRAFORM:
            refusal = terraform_unsupported_reason()
            if refusal:
                raise ValueError(refusal)
            print(
                f"🧱 IaC: Terraform (work directory {terraform_work_directory(stack_name)})"
            )
            install_terraform_stack_hook()
            terraform_bin = ensure_terraform_binary()
        else:
            print("IaC: CloudFormation")
        parity = resolve_terraform_parity(run_options, stack_name)
        # The VPC run is refused here, before a sweep or a deploy, rather than at
        # the deploy: after the parity choice is in the environment, because it
        # refuses that combination, and on either IaC branch, because it refuses a
        # CloudFormation run too.
        if terraform_vpc_param_pairs():
            print("🧱 Weekly Terraform VPC run: DeployInVPC=true in the test VPC")
    except Exception as e:  # noqa: BLE001
        refusal_text = label_ci_run(f"❌ Run refused before deploying anything: {e}")
        print(refusal_text)
        publish_summary_to_s3(refusal_text)
        send_failure_notification(
            failure_subject(stack_name), f"Stack: {stack_name}\n\n{refusal_text}"
        )
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(1)

    # Step 0: Clean up stale resources leaked by PRIOR runs whose own cleanup
    # was interrupted (creds expiring mid-teardown is the usual cause). These
    # startup reapers converge the account back to clean regardless — otherwise
    # leaked test VPCs exhaust the VPC quota, and leaked -iam stacks' roles
    # exhaust the RolesPerAccount quota (which failed every deploy once ~600
    # roles had accumulated). All but the BDA and Textract Insights sweeps are
    # age-gated so a concurrent pipeline's in-flight run is never touched; those
    # two are gated on their run's surviving stacks instead.
    #
    # Every sweep's outcome is BOUND here rather than printed and forgotten: a
    # sweep whose enumeration failed considered nothing, and a `⚠️` on an
    # otherwise-green run is how that stayed unnoticed for months (#1391, #1434).
    # What each outcome then does to the verdict is decided per sweep below,
    # against the `fails_run` judgement in STARTUP_SWEEPS.
    bda_sweep_findings = cleanup_stale_bda_blueprints()
    textract_insights_sweep_findings = cleanup_stale_textract_insights()
    apigw_vpc_sweep_findings = cleanup_stale_apigw_test_vpcs()
    # Before the stack sweep: a dead Terraform run's label stack and its `-iam`
    # pre-stack (which holds the role its state is destroyed with) must still be
    # standing when it is destroyed, and the stack sweep keeps every stack of a
    # run whose state is still in the bucket afterwards. None when the listing
    # failed, which the stack sweep reads as "keep every Terraform-labelled run".
    terraform_runs_left: set | None = set()
    terraform_reaps_abandoned: list[str] = []
    terraform_sweep_findings = cleanup_stale_terraform_deployments(
        terraform_runs_left, terraform_reaps_abandoned
    )
    if terraform_sweep_findings and not terraform_runs_left:
        terraform_runs_left = None
    # The same contract for a dead migration run, whose `-iam` pre-stack holds the
    # role its teardown runs as. A failed listing makes the set unknown, which the
    # stack sweep reads as "keep every Terraform-labelled run".
    migration_runs_left: set = set()
    migration_sweep_findings = cleanup_stale_terraform_migrations(
        migration_runs_left, terraform_reaps_abandoned
    )
    if migration_sweep_findings and not migration_runs_left:
        terraform_runs_left = None
    elif terraform_runs_left is not None:
        terraform_runs_left |= migration_runs_left
    iam_stacks_kept: list[str] = []
    stale_stack_findings = cleanup_stale_idp_stacks(
        terraform_runs=terraform_runs_left, abandoned=iam_stacks_kept
    )
    # Buckets last: a stack the reaper above just deleted frees its buckets for
    # reaping here (CloudFormation can't delete a non-empty bucket, so they'd
    # otherwise leak — thousands accumulated this way).
    stale_bucket_findings = cleanup_stale_idp_buckets()
    # Managed policies after the stacks, for the same reason and with the same
    # protection: a policy is only reaped once its run has no stacks left, so
    # this converges the ones a retained failure deliberately left behind (and
    # the ones already orphaned by runs that predate the verification below).
    # Roles BEFORE policies, and the order is load-bearing rather than tidy: a
    # role retained by `DeletionPolicy: Retain` NAMES its run's boundary policy
    # as its permissions boundary, and IAM refuses DeletePolicy while any role
    # does — so the policy sweep below was selecting its targets correctly and
    # reporting `Reaped 0/578`. Reaping the roles is what lets it delete
    # anything, so a run that did them the other way round would reclaim the
    # roles and still leak every policy until the NEXT run.
    stale_role_findings = cleanup_stale_idp_roles()
    stale_policy_findings = cleanup_stale_idp_policies()
    # After the stack sweep, for the bucket sweep's reason: a run is reaped here
    # only once it has no stack left, so this takes the keys of the stacks that
    # sweep removed on an earlier run (a delete it starts is still in progress).
    stale_kms_key_findings = cleanup_stale_idp_kms_keys()
    # Evidence bundles from runs long since diagnosed. Not reaped by an S3
    # lifecycle rule because the bucket is not managed by this repository.
    diagnostics_sweep_findings = cleanup_stale_ci_diagnostics()
    # Lambda network interfaces an earlier run's teardown recorded because
    # Lambda had not released them yet; any order is safe, as each is selected
    # by its recorded id.
    lambda_eni_sweep_findings = cleanup_stale_lambda_enis()

    # Keyed by function name so the status table can pair each result with its
    # STARTUP_SWEEPS row without this dict having to repeat the labels.
    startup_sweep_findings = {
        "cleanup_stale_bda_blueprints": bda_sweep_findings,
        "cleanup_stale_textract_insights": textract_insights_sweep_findings,
        "cleanup_stale_apigw_test_vpcs": apigw_vpc_sweep_findings,
        "cleanup_stale_terraform_deployments": terraform_sweep_findings,
        "cleanup_stale_terraform_migrations": migration_sweep_findings,
        "cleanup_stale_idp_stacks": stale_stack_findings,
        "cleanup_stale_idp_buckets": stale_bucket_findings,
        "cleanup_stale_idp_roles": stale_role_findings,
        "cleanup_stale_idp_policies": stale_policy_findings,
        "cleanup_stale_idp_kms_keys": stale_kms_key_findings,
        "cleanup_stale_ci_diagnostics": diagnostics_sweep_findings,
        "cleanup_stale_lambda_enis": lambda_eni_sweep_findings,
    }

    ux_nightly_requested = ux_nightly_update_requested(run_options)
    ux_nightly_outcome = (
        {"state": "not_started"} if ux_nightly_requested else {"state": "not_requested"}
    )
    ux_nightly_future = None
    ux_nightly_executor = None

    # Step 1: Publish templates to S3
    # The module an upgrade run deploys is translated against the release it
    # upgrades from, as a release publish is (seed_previous_terraform_pointer),
    # so that release is resolved first, and a run that cannot resolve it stops
    # here under that name rather than as a failed build.
    upgrade_refusal = None
    if upgrade:
        upgrade_from, upgrade_refusal = resolve_upgrade_source(ci_region())
    # The CloudFormation-upgrade run's release, likewise before publish, so that a
    # release that cannot be resolved is reported as itself.
    if cfn_upgrade:
        cfn_upgrade_from, upgrade_refusal = resolve_cfn_upgrade_source(ci_region())
    if upgrade_refusal:
        print(f"❌ {upgrade_refusal}")
        failure_reason = upgrade_refusal
    else:
        try:
            artifacts = publish_artifacts(
                IAC_TERRAFORM if migration or upgrade or no_cloudformation else iac,
                previous_terraform=upgrade_from,
            )
            template_url = artifacts["template_url"]
            print(f"Publish script ran successfully template url {template_url}")
            if iac == IAC_TERRAFORM:
                terraform = TerraformRun(
                    module_url=artifacts["terraform_module_url"],
                    directory=terraform_work_directory(stack_name),
                    binary=terraform_bin,
                    state_bucket=_terraform_state_bucket(),
                )
            publish_success = True
        except Exception as e:
            print(f"❌ Publish failed: {e}")
            failure_reason = f"publish/build failed: {e}"
            ai_summary = generate_publish_failure_summary(str(e))

    # A weekly Terraform-migration run ends here, and so do a weekly
    # Terraform-upgrade run, a weekly Terraform no-CloudFormation run and a weekly
    # CloudFormation-upgrade run: the driver replaces the primary suite, the
    # headless check and the probes, and its own summary is the result.
    if migration or upgrade or no_cloudformation or cfn_upgrade:
        if publish_success and cfn_upgrade:
            ok, migration_summary = run_cfn_upgrade(
                stack_name,
                template_url,
                started=main_started,
                source=cfn_upgrade_from,
            )
        elif publish_success and migration:
            ok, migration_summary = run_terraform_migration(
                stack_name,
                artifacts["terraform_module_url"],
                terraform_bin,
                started=main_started,
            )
        elif publish_success and no_cloudformation:
            ok, migration_summary = run_terraform_no_cloudformation(
                stack_name,
                artifacts["terraform_module_url"],
                terraform_bin,
                started=main_started,
            )
        elif publish_success:
            ok, migration_summary = run_terraform_upgrade(
                stack_name,
                artifacts["terraform_module_url"],
                terraform_bin,
                started=main_started,
                source=upgrade_from,
            )
        elif upgrade_refusal:
            ok, migration_summary = False, f"❌ {upgrade_refusal}"
        else:
            # The publish analysis main() already ran (generate_publish_failure_
            # summary) is the only diagnosis this run gets; keep it.
            ok, migration_summary = False, f"❌ publish failed: {failure_reason}"
            if ai_summary:
                migration_summary += f"\n\n{ai_summary}"
        text = label_ci_run(
            ("✅ PASSED\n\n" if ok else "❌ FAILED\n\n") + migration_summary
        )
        # The GitLab job reads the summary from deploy/summaries/, and from the
        # log from this marker on when that read fails; without the line a failed
        # read leaves the job and both Slack posts reporting "no deployment
        # summary" for a run that wrote one.
        print(DEPLOYMENT_SUMMARY_LOG_MARKER)
        print(text)
        publish_summary_to_s3(text)
        if not ok:
            send_failure_notification(
                failure_subject(stack_name), f"Stack: {stack_name}\n\n{text}"
            )
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(0 if ok else 1)

    # The weekly load-probe run ends here too: it replaces the primary suite, the
    # headless check and the probes. It updates LOAD_PROBE_STACK_NAME in place to
    # this run's template, probes it, and its summary is the result. It posts
    # nothing to Slack or email: a red run is the probe's own result.
    load_probe_request = load_probe_options(run_options)
    if load_probe_request:
        if publish_success:
            ok, probe_summary = run_load_probe(load_probe_request, template_url)
        else:
            ok, probe_summary = False, f"❌ publish failed: {failure_reason}"
        text = label_ci_run(
            ("✅ PASSED\n\n" if ok else "❌ FAILED\n\n") + probe_summary
        )
        print(DEPLOYMENT_SUMMARY_LOG_MARKER)
        print(text)
        publish_summary_to_s3(text)
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(0 if ok else 1)

    # Step 1a: Validate the --headless template variant against real
    # CloudFormation, reusing the packaged template publish just built. Failure
    # does NOT short-circuit here — the primary suite still runs so its signal
    # isn't lost — it is folded into the final verdict below.
    headless_ok, headless_detail = True, ""
    if publish_success:
        headless_ok, headless_detail = validate_headless_template(template_url)
        if not headless_ok:
            print(f"❌ Headless template validation failed: {headless_detail}")

    if publish_success:
        # Step 2: Launch the deployment-variant probes on their OWN supervisor
        # thread FIRST so their ~30m stack deploys overlap the primary suite's
        # ~30m deploy instead of running after it. Each probe uses an independent
        # throwaway stack and opts out of the suite's abort machinery, so
        # probes and the primary suite are fully isolated. The supervisor
        # internally caps concurrent probes at the quota budget
        # (IDP_PROBE_MAX_CONCURRENCY).
        #
        # DEFAULT OFF, and on in CI only for the WEEKLY variant-probe schedule.
        # Standing up the primary and every probe stack at once bursts the
        # account-wide control planes (CWL log-group create consistency,
        # CodeBuild role-trust propagation, IAM CreatePolicy rate limit) — a
        # recurring source of flaky failures unrelated to the code under test.
        # The burst is inside ONE run, so the shared resource_group that
        # serialises deploys does not remove it; what bounds it is the launch
        # stagger (IDP_PROBE_LAUNCH_STAGGER_SECS), the concurrency cap
        # (IDP_PROBE_MAX_CONCURRENCY) and the one-shot retry. That is why the
        # probes run on their own weekly schedule rather than the nightly: a
        # probe failure fails that run only, and cannot be read as a nightly
        # product regression. The weekly schedule carries IDP_RUN_PROBES=true;
        # integration_test_deployment.py turns it into the `idp-run-probes` S3
        # object metadata and the buildspec exports it here. Run one probe by
        # hand with `make stacktest-*` (scripts/sdlc/run_stacktest.py /
        # .claude/skills/run-stack-tests/SKILL.md). (IDP_TEST_APIGW_HOSTING=true is still
        # honored as a legacy alias, now held to the same probe-run timeout as the
        # schedule: on a project below 180 minutes it is refused, not run.)
        probes_enabled = (
            variant_probe_run()
            or get_env_var("IDP_TEST_APIGW_HOSTING", "false").lower() == "true"
        )
        probes_future = None
        probes_executor = None
        probes_finished: list[dict] = []
        if probes_enabled:
            print(
                "\n🚀 Launching deployment-variant probes concurrently with "
                "the primary suite...\n"
            )
            if not variant_probe_run():
                print(
                    "⚠️ Probes enabled by the legacy IDP_TEST_APIGW_HOSTING alias, "
                    "not the weekly schedule: the run is not labelled as the weekly "
                    "variant-probe run"
                )
            probes_executor = ThreadPoolExecutor(max_workers=1)
            # Every probe run, the legacy alias's included, is joined against
            # PROBE_JOIN_DEADLINE_SECONDS, so every one is held to the timeout
            # that deadline needs.
            shortfall = probe_run_timeout_shortfall()
            if shortfall:
                # Reported through the join like any probe failure, so the run is
                # red and the summary says why, without launching probe stacks
                # CodeBuild would kill before their results are written.
                print(f"❌ Not launching the probes: {shortfall}")
                probes_future = probes_executor.submit(
                    lambda: [
                        {
                            "stack_name": "<probe supervisor>",
                            "success": False,
                            "error": shortfall,
                            "failure_type": "deploy",
                            "probe": "probe supervisor",
                        }
                    ]
                )
            else:
                probes_future = probes_executor.submit(
                    run_variant_probes,
                    admin_email,
                    template_url,
                    results=probes_finished,
                )
        else:
            print("ℹ️ Skipping deployment-variant probes (disabled)")

        if ux_nightly_requested:
            print(
                f"\n🌙 Updating {UX_NIGHTLY_STACK_NAME} in place to tonight's "
                "template, alongside the suite...\n"
            )
            ux_nightly_executor = ThreadPoolExecutor(max_workers=1)
            ux_nightly_future = ux_nightly_executor.submit(
                update_ux_nightly_stack, template_url
            )

        # Step 2b: Deploy + test the primary shared stack (runs concurrently
        # with the APIGW thread above).
        print(f"🚀 Starting deployment for stack: {stack_name}")

        # Publish a PROGRESSIVE summary after each primary-suite milestone so the
        # GitLab monitor's handoff always finds a current snapshot in S3
        # — even when the primary suite itself runs long (a slow Step 12 pushed
        # a run's only upload past the handoff, so after_script saw "No summary
        # found" despite the run finishing fine). Marked IN-PROGRESS; overwritten
        # by the interim (post-primary) and final (post-probe) uploads below.
        def _publish_progress(step_results):
            partial = {
                "stack_name": stack_name,
                # success unknown mid-run; build_consolidated_summary derives
                # PASS/FAIL from the per-step statuses, not this flag.
                "success": False,
                "step_results": step_results,
            }
            snapshot = build_consolidated_summary(
                stack_name, partial, [], publish_success, startup_sweep_findings
            )
            snapshot = (
                "⏳ IN-PROGRESS SUMMARY (primary suite still running; "
                "probes not yet joined — updated as steps complete)\n\n" + snapshot
            )
            publish_summary_to_s3(snapshot)

        parity_twin = start_terraform_parity_twin(
            parity, terraform, stack_name, admin_email, template_url
        )

        try:
            result = deploy_and_test_stack(
                stack_name,
                admin_email,
                template_url,
                progress_cb=_publish_progress,
                terraform=terraform,
                run_started=main_started,
                parity_twin=parity_twin,
            )
            if not result["success"]:
                print(f"[{stack_name}] ❌ Failed")
            else:
                stack_success = True
                print(f"[{stack_name}] ✅ Success")
        except Exception as e:
            print(f"[{stack_name}] ❌ Exception: {e}")
            # Add failed result for exception cases
            result = {"stack_name": stack_name, "success": False, "error": str(e)}

        result.setdefault("iac", iac)
        if not result["success"]:
            failure_reason = result.get("error", "Unknown error")
            if terraform is not None:
                result.setdefault(
                    "terraform_log_tail", terraform_log_tail(terraform.directory)
                )

        # Step 3: Generate deployment summary using Bedrock (but don't print
        # yet). Must run before cleanup_stack so CF events still exist for
        # deploy-failure analysis.
        try:
            ai_summary = generate_deployment_summary(result, stack_name, template_url)
        except Exception as e:
            ai_summary = f"⚠️ Failed to generate deployment summary: {e}"

        # Step 3a: Copy the evidence out while the stack still has it. Teardown
        # destroys the Step Functions histories, the tracking table and every
        # log group within minutes, so this is the last point at which any of it
        # can be read. Ordered after the summary deliberately: the agent runs
        # against the live stack and may already have put what it found into
        # `result`, which the bundle prefers over re-querying.
        diagnostics_uri = None
        if not result["success"]:
            try:
                diagnostics_uri = persist_diagnostics_bundle(
                    stack_name,
                    collect_failure_evidence(stack_name, result),
                    transcript_path,
                )
            except Exception as e:  # noqa: BLE001
                print(f"⚠️  Failure evidence collection failed: {e}")

        # Step 4: clean up the primary stack (the APIGW thread cleans up its own
        # stack in its finally block) -- unless this run is keeping it for
        # inspection, in which case the startup reapers take it, its pre-stack
        # and its boundary policy once the retention marker expires.
        #
        # Reached on BOTH the success and the failure path, and the result is a
        # verification read back off the account rather than a cleanup message.
        #
        # The parity twin first: its thread makes boto3 calls on the default
        # session, which the Terraform teardown switches to the deploy role.
        # Released after the comparison, it has normally been deleting while
        # the suite ran; on an early failure this waits for its deploy too, but
        # never into the Terraform destroy's time reserve.
        twin_findings = join_terraform_parity_twin(parity_twin, main_started)
        result["teardown"] = teardown_primary_stack(
            result, stack_name, terraform=terraform
        )
        result["teardown"]["findings"] = (
            list(result["teardown"].get("findings") or []) + twin_findings
        )

        if diagnostics_uri:
            ai_summary = f"{ai_summary}\n\n📦 Evidence bundle: {diagnostics_uri}"

        # Step 4a: Upload an INTERIM summary now — BEFORE blocking on the probe
        # join below. The probes can run well past the GitLab monitor's ~45-min
        # handoff (main() stays alive under CodeBuild's own longer timeout), so
        # if we only uploaded after the join, after_script would fetch the S3
        # summary key before it exists and report "No summary found" (exactly
        # what happened once the probe count grew from 1 to 4). Publishing the
        # primary result here guarantees the handoff always finds at least that;
        # Step 5 overwrites it with the full consolidated version once probes
        # finish. Marked INTERIM so a reader knows probe rows may still be
        # pending.
        interim = build_consolidated_summary(
            stack_name, result, probe_results, publish_success, startup_sweep_findings
        )
        interim = (
            "⏳ INTERIM SUMMARY (primary suite done; deployment-variant probes "
            "may still be running — final summary overwrites this)\n\n" + interim
        )
        interim = label_ci_run(interim)
        if ai_summary:
            interim = f"{interim}\n\n{ai_summary}"
        publish_summary_to_s3(interim)

        # Step 4b: Join the concurrent deployment-variant probes and fold in
        # their results. A probe failure marks the overall run failed but does
        # not affect the already-completed primary suite result.
        if probes_future is not None:
            print(f"\n{'=' * 80}")
            print("Waiting for deployment-variant probes...")
            print(f"{'=' * 80}\n")
            probe_results = join_variant_probes(
                probes_future,
                probes_executor,
                started=main_started,
                finished=probes_finished,
            )

            for probe_result in probe_results:
                probe_name = probe_result.get("probe", "deployment-variant probe")
                if probe_result.get("skipped"):
                    print(
                        f"⏭️  Probe [{probe_name}] skipped: {probe_result.get('detail', '')}"
                    )
                    continue
                if probe_result.get("success"):
                    print(f"✅ Probe [{probe_name}] passed")
                    continue
                stack_success = False
                probe_error = probe_result.get("error", "Unknown error")
                print(f"❌ Probe [{probe_name}] failed: {probe_error}")
                if not failure_reason:
                    failure_reason = f"Probe [{probe_name}] failed: {probe_error}"
                # The primary summary was generated before this join and may say
                # that no test failed — analyze each probe failure too (its CF
                # events were captured before the throwaway stack teardown).
                try:
                    probe_summary = generate_deployment_summary(
                        probe_result,
                        probe_result.get("stack_name", "<probe stack>"),
                        template_url,
                    )
                except Exception as e:  # noqa: BLE001
                    probe_summary = f"⚠️ Failed to generate probe summary: {e}"
                ai_summary = (
                    f"{ai_summary}\n\n"
                    f"--- Deployment-variant probe: {probe_name} (Step 4b) ---\n"
                    f"{probe_summary}"
                )

        if ux_nightly_future is not None:
            ux_nightly_outcome = join_ux_nightly_update(
                ux_nightly_future, ux_nightly_executor, started=main_started
            )
            print(f"🌙 {UX_NIGHTLY_STACK_NAME}: {ux_nightly_outcome.get('state')}")

    # Fold the headless-template gate (Step 1a) into the verdict. Applied HERE,
    # not at the check itself, because stack_success is assigned (not and-ed) by
    # the primary suite above, so an early False would be overwritten.
    if not headless_ok:
        stack_success = False
        if not failure_reason:
            failure_reason = f"--headless template validation failed: {headless_detail}"

    # Fold the teardown verification (Step 4) into the verdict. A leaked IAM
    # pre-stack or managed policy is a per-account quota consumed, so the
    # failure it produces surfaces at an unrelated deploy days later with
    # nothing to connect it back — which is why this is a run failure and not a
    # warning. A warning-level line is exactly what three runs' orphaned
    # policies, one of them from a run that passed, accumulated behind.
    teardown_findings = (result or {}).get("teardown", {}).get("findings") or []
    if teardown_findings:
        stack_success = False
        detail = "; ".join(teardown_findings)
        # Either teardown's findings include more than IAM: a Terraform one's the
        # destroy and the retained-resource sweep, a CloudFormation one's the
        # retained KMS key (#2235).
        what = "Teardown"
        print(f"[{stack_name}] ❌ {what} NOT verified: {detail}")
        if not failure_reason:
            failure_reason = f"{what} not verified: {detail}"

    # Fold the Step 0 sweeps into the verdict, on the same terms as the teardown
    # above: a sweep that could not enumerate reaps nothing on *every* run and
    # the cost accrues silently against an account nobody is watching (#1391).
    #
    # Applied here rather than at the sweeps themselves, which are Step 0:
    # raising there would cost the whole night's deploy, suite and teardown,
    # which on a durable denial buys nothing and on a transient would be a bad
    # trade. This keeps every other signal the run produces and ends it red with
    # a named reason instead. An already-set `failure_reason` wins, so a real
    # deploy failure is never masked by a sweep.
    #
    # ONE BLOCK PER SWEEP, and only for the sweeps whose `fails_run` is True —
    # see STARTUP_SWEEPS, where that decision is recorded per member with its own
    # reason. The BDA blueprint sweep, the Textract Insights sweep and the
    # diagnostics expiry get their table row and no verdict flip; writing those
    # decisions as one loop over the registry would read as one rule applied to
    # a set of lookalikes, which is the defect this fix is the second half of.
    if terraform_sweep_findings:
        stack_success = False
        reason = _report_sweep_not_completed(
            "cleanup_stale_terraform_deployments", terraform_sweep_findings
        )
        failure_reason = _first_failure_reason(failure_reason, reason)
    if migration_sweep_findings:
        stack_success = False
        reason = _report_sweep_not_completed(
            "cleanup_stale_terraform_migrations", migration_sweep_findings
        )
        failure_reason = _first_failure_reason(failure_reason, reason)
    if stale_stack_findings:
        stack_success = False
        reason = _report_sweep_not_completed(
            "cleanup_stale_idp_stacks", stale_stack_findings
        )
        failure_reason = _first_failure_reason(failure_reason, reason)
    if apigw_vpc_sweep_findings:
        stack_success = False
        reason = _report_sweep_not_completed(
            "cleanup_stale_apigw_test_vpcs", apigw_vpc_sweep_findings
        )
        failure_reason = _first_failure_reason(failure_reason, reason)
    if stale_bucket_findings:
        stack_success = False
        reason = _report_sweep_not_completed(
            "cleanup_stale_idp_buckets", stale_bucket_findings
        )
        failure_reason = _first_failure_reason(failure_reason, reason)
    if stale_role_findings:
        stack_success = False
        reason = _report_sweep_not_completed(
            "cleanup_stale_idp_roles", stale_role_findings
        )
        failure_reason = _first_failure_reason(failure_reason, reason)
    if stale_policy_findings:
        stack_success = False
        reason = _report_sweep_not_completed(
            "cleanup_stale_idp_policies", stale_policy_findings
        )
        failure_reason = _first_failure_reason(failure_reason, reason)

    # Step 5: Print the deterministic consolidated status table FIRST (always
    # renders, Bedrock or not — the GitLab log needs a reliable "every test +
    # status" view), then the Bedrock pass/fail narrative(s). Both are uploaded
    # to S3 so the GitLab job can fetch the full report.
    consolidated = build_consolidated_summary(
        stack_name,
        result,
        probe_results,
        publish_success,
        startup_sweep_findings,
        ux_nightly_update=ux_nightly_outcome,
    )
    consolidated = label_ci_run(consolidated)
    if terraform_reaps_abandoned:
        # Not fatal by design (TERRAFORM_REAP_MAX_ATTEMPTS), so it is said here,
        # in the summary every reader gets, rather than only in the build log.
        consolidated += "\n\n⚠️ TERRAFORM DEPLOYMENTS NEEDING A MANUAL DESTROY\n" + (
            "\n".join(f"• {note}" for note in terraform_reaps_abandoned)
        )
    if iam_stacks_kept:
        # Not fatal either: the stack sweep kept a -iam stack (and the run's
        # roles in it) because its main stack is not gone. Each note says
        # whether a person needs to act; only a wedged main stack does.
        consolidated += "\n\n⚠️ IDP -IAM STACKS KEPT — MAIN STACK NOT GONE\n" + (
            "\n".join(f"• {note}" for note in iam_stacks_kept)
        )
    print(f"\n{consolidated}\n")

    print(f"\n{DEPLOYMENT_SUMMARY_LOG_MARKER}")
    full_summary = consolidated
    if ai_summary:
        print(ai_summary)
        full_summary = f"{consolidated}\n\n{ai_summary}"
    publish_summary_to_s3(full_summary)

    # Check final status after all cleanups are done. Use os._exit so the
    # concurrent.futures atexit hook doesn't block on abandoned test threads
    # that are still failing out against the (now deleted) stack.
    if stack_success:
        print(f"🎉 Stack: {stack_name} deployment completed successfully!")
        exit_code = 0
    else:
        reason_suffix = f" — {failure_reason}" if failure_reason else ""
        print(f"💥 Stack: {stack_name} deployment failed!{reason_suffix}")
        send_failure_notification(
            failure_subject(stack_name),
            f"Stack: {stack_name}\nRoot cause: {failure_reason or 'unknown'}\n\n"
            f"{full_summary or 'No summary available.'}",
        )
        exit_code = 1
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(exit_code)


if __name__ == "__main__":
    main()
