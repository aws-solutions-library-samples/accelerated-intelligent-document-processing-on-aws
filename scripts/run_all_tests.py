# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Discover and run every Python test suite in the repo, several roots at once.

Why not a single ``pytest`` from the repo root? Several packages ship their own
``tests/conftest.py``; pytest imports them all as the module ``tests.conftest``
and aborts with ``ImportPathMismatchError`` / duplicate-plugin errors. Each
package/Lambda also has its own mini-environment (relative imports, per-dir
conftest, ``sys.modules`` shims). So each test *root* must run as a SEPARATE
pytest invocation.

Separate invocations do not have to take turns. The running roots share a number of
CPUs, ``TEST_CPUS`` (default: every CPU this process may use). A root counts as one CPU,
or as one per worker if it is in ``LARGE_ROOTS``, and starts when it fits. Its output is
printed as one block when it ends. ``TEST_CPUS=1`` runs one root at a time and shows
the output as it is produced, for a debugging run.

The maintenance hazard with a hand-written list of roots (the old ``make test``)
is that a brand-new test directory is silently never run. This script removes
that hazard: it DISCOVERS every directory containing ``test_*.py`` and checks it
against two explicit registries — ``RUN_ROOTS`` (run in the gate) and
``QUARANTINE`` (known-excluded, each with a reason). A directory in NEITHER list
is a hard error, so adding tests in a new location forces a conscious decision
here.

It also decides the verdict on the **standing-failure baseline** declared in
``.claude/skills/full-test-battery/SKILL.md``, because this is the process that has the
results. A failure nobody declared is red, as before; a declared failure that did
not occur is now red too, so a row cannot outlive its cause and become a waiver
over a passing test. Each root's results are written as JUnit XML under
``test-reports/``, alongside a ``run_all_tests.json`` summary, for a reader to
inspect — the verdict never reads them back, so there is no stale-artifact path
through it. See ``scripts/standing_failures.py``.

``--ci`` is what ``make test-packages-cicd`` runs in both CIs: the registered roots that
no coverage tree in ``scripts/check_coverage_debt.py`` measures. ``make
coverage-all-cicd`` and idp_common's ``test-cicd`` run the others on the same pull
request. The list is calculated, so registering a root is all it takes to run it in CI.

Usage:
    python scripts/run_all_tests.py            # run the gate (unit-level suites)
    python scripts/run_all_tests.py --ci       # run the CI package job's share of it
    python scripts/run_all_tests.py --list     # print the plan, run nothing
    python scripts/run_all_tests.py --integration   # run only integration suites
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from first_party_paths import pinned_environment  # noqa: E402
from hermetic_aws_env import hermetic_aws_env  # noqa: E402
from standing_failures import (  # noqa: E402
    BaselineError,
    compare,
    declared_failures,
    describe,
)

REPO_ROOT = Path(__file__).resolve().parent.parent

# Where each root's JUnit XML and the run summary land. Gitignored: it is a
# record of one machine's run, not a repository fact.
REPORT_DIR = REPO_ROOT / "test-reports"

# Directories that are NOT source test roots (build output, deps, vendored copies).
PRUNE_DIR_MARKERS = (
    "/.venv/",
    "/node_modules/",
    "/.aws-sam/",
    "/build/lib/",
    "/site-packages/",
    "/.git/",
    "/.pytest_cache/",
    # scratch/ is gitignored (local benchmarks, cloned tools, throwaway work);
    # never part of the gate. CI never sees it, so prune it locally too.
    "/scratch/",
    # `.ai-review/base/` is a whole copy of the tree at the merge base, written
    # into the review worktree by scripts/sdlc/ai_mr_review.py. Same hazard as
    # the worktrees below, and the one case where this repository's own tooling
    # creates the copy. Gitignored, so CI never sees it.
    "/.ai-review/",
    # Two gitignored, locally-staged copies of lib/idp_common_pkg that the
    # idp-data-generator feature's build drops next to its Lambda sources. They
    # hold library code only (no tests/ dir), so every test_*.py they contain is
    # a duplicate of one in lib/idp_common_pkg. CI never sees them; a developer
    # machine that has built that feature does. They cannot be matched by a
    # shared substring -- `/idp-data-generator/` would also prune
    # feature-platform/idp-data-generator/feature-api/tests, which is a real
    # registered suite -- so each copy root is named.
    "/idp-data-generator/idp_common_pkg/",
    "/idp-data-generator/bootstrap-processor/idp_common_pkg/",
    # Agent worktrees: `git worktree` checkouts of this same repo, created under
    # .claude/worktrees/ when work is delegated to a subagent. Every test file in
    # the repo therefore appears once per live worktree, so without this the guard
    # reports the entire suite as "unregistered test roots" and the gate fails for
    # a reason that has nothing to do with the code under test. They are also
    # gitignored, so CI never sees them.
    "/.claude/worktrees/",
)

# Generated files that are never source tests. `make srt-scan` nbconverts every
# notebook to "<nb>-converted.py" (gitignored); notebooks named test_*.ipynb
# therefore leave behind test_*-converted.py artifacts that would otherwise make
# notebooks/ look like an unregistered test root.
PRUNE_FILE_SUFFIXES = ("-converted.py",)

# --- Registry 1: roots RUN in the fast (non-integration) gate -----------------
# Each entry is a path relative to the repo root. They are run as independent
# `pytest -m "not integration" <root>` invocations. Verified green headless.
RUN_ROOTS = [
    "lib/idp_common_pkg/tests",
    "lib/idp_cli_pkg/tests",
    "lib/idp_sdk/tests",
    "lib/idp_feature_sdk/tests",
    "feature-platform/main-stack-extensions/tests",
    # Seller entitlement service (Marketplace signing/entitlement).
    "feature-platform/seller-entitlement-service/tests",
    # ConfBench Test Set extension. test_planner.py self-skips unless
    # huggingface_hub + pyarrow are installed (ingest/planner.py imports both at
    # module scope); the other three modules run unconditionally. Install
    # feature-platform/confbench-testset/tests/requirements.txt to run all of it.
    "feature-platform/confbench-testset/tests",
    "feature-platform/feature-template/feature-api/tests",
    "feature-platform/idp-data-generator/feature-api/tests",
    "feature-platform/decision-model-decider/ui-deployer/tests",
    "feature-platform/pii-anonymizer/feature-api/tests",
    "feature-platform/pii-anonymizer/hook/tests",
    "feature-platform/pii-anonymizer/tokenizer/tests",
    "feature-platform/pii-anonymizer/ui-deployer/tests",
    "feature-platform/feature-template/ui-deployer/tests",
    "feature-platform/sample-feature/feature-api/tests",
    "feature-platform/sample-feature/ui-deployer/tests",
    "feature-platform/sample-health-insurance-review/feature-api/tests",
    "feature-platform/sample-health-insurance-review/hook/tests",
    "feature-platform/sample-health-insurance-review/ui-deployer/tests",
    # Structural assertions on patterns/unified/statemachine/workflow.asl.json —
    # invariants that live in the state machine (retry policies, failure routing)
    # where no Python test can see them. Pure JSON parsing, no AWS clients.
    "patterns/unified/tests",
    # Benchmark harness analysis/orchestration code. It decides what a release
    # report *claims* and which config a run actually executes, so a bug here
    # becomes a wrong published number rather than a visible failure — which is
    # exactly what happened at v0.6.5. Pure dict/YAML logic, no AWS.
    "benchmarks/tests",
    # CloudFormation -> Terraform translator and its custom-resource bridge.
    "terraform/translator/tests",
    "terraform/bridge/tests",
    # S3 Vectors custom resource. The directory root, not its `tests` subdirectory:
    # `test_handler.py` sits beside `handler.py` and the nested suite is reached by
    # nesting under this entry. `conftest.py` here stubs `cfnresponse` and supplies
    # a region and placeholder credentials, which is what makes the handler
    # importable outside Lambda.
    "nested/bedrockkb/src/s3_vectors_manager",
    "nested/bedrockkb/src/get_adjusted_stack_name/tests",
    "nested/bedrockkb/src/get_seed_urls/tests",
    "nested/workflows/src/workflows_api/tests",
    "nested/workflows/src/workflow_steps/tests",
    "nested/workflows/src/document_signal/tests",
    "nested/workflows/src/workflow_triggers/tests",
    # Configuration Profile revision operations: group gate + profile-level scope.
    "nested/api-resolvers/src/lambda/configuration_resolver",
    "nested/api-resolvers/src/lambda/get_file_contents_resolver",
    # listFinetuningJobs is an ANY operation that runs a sparse filtered scan of
    # the whole TrackingTable, so its page/time bound is the only thing between an
    # authenticated caller and a full-history read.
    "nested/api-resolvers/src/lambda/finetuning_jobs_resolver",
    # Chat-session ownership: the refusal must reach the caller as an
    # authorization denial rather than being laundered into a 500 by the
    # handler's catch-all.
    # The discovery upload path's bucket/key constraint: `bucket` and `prefix` are
    # request arguments and this function's role holds write on the discovery bucket.
    "nested/api-resolvers/src/lambda/discovery_upload_resolver",
    "nested/api-resolvers/src/lambda/delete_agent_chat_session_resolver",
    "nested/api-resolvers/src/lambda/get_agent_chat_messages_resolver",
    "nested/api-resolvers/src/lambda/get_sample_document_resolver",
    "nested/api-resolvers/src/lambda/get_stepfunction_execution_resolver",
    "nested/api-resolvers/src/lambda/value_protection_resolver",
    "nested/api-resolvers/src/lambda/list_agent_chat_sessions_resolver/tests",
    # Guards the vendored config_scope copies against drifting from the canonical
    # idp_common module — a scope matcher that differs per call site is a
    # privilege-escalation bug — plus the fail-closed scope lookup and the
    # getDocumentCount filtering that makes its `scope_filtered` declaration true.
    "nested/api-resolvers/src/lambda/list_documents_gsi_resolver",
    # Sibling of the above: the same fail-closed scope-lookup contract on the
    # date-range list, and the reviewer-owner matching that an absent email claim
    # would otherwise widen.
    "nested/api-resolvers/src/lambda/list_documents_range_resolver",
    # Inbox and review-queue resolvers: the dispatcher contract (group gate,
    # caller from verified claims, exact error classes) over a stub service.
    "nested/api-resolvers/src/lambda/notifications_resolver",
    "nested/api-resolvers/src/lambda/review_queues_resolver",
    "nested/api-resolvers/src/lambda/bulk_review_resolver",
    "nested/api-resolvers/src/lambda/bulk_review_worker",
    # syncBdaIdp mutates the BDA project linked to a Configuration Profile, so a
    # caller whose scope cannot be resolved must be refused in-band.
    "nested/api-resolvers/src/lambda/sync_bda_idp_resolver",
    "nested/api-resolvers/src/lambda/send_chat_document_message_resolver/tests",
    # Configuration-revision pinning on a test run.
    "nested/api-resolvers/src/lambda/test_runner",
    # The other half of that: a stored run's configuration is read back in the
    # current config format, the same way on both storage shapes, so comparing two
    # runs captured either side of a format change reports only real differences.
    "nested/api-resolvers/src/lambda/test_results_resolver",
    "nested/api-resolvers/src/lambda/test_set_resolver",
    # Reprocess resolver: output-data deletion on reprocess (nested-stack
    # namespace handling). Arrived with #719 unregistered, which made `make test`
    # fail on develop and — the reason this guard exists — meant its 5 tests were
    # never actually run. Verified green headless.
    "nested/api-resolvers/src/lambda/reprocess_document_resolver",
    "nested/api-resolvers/src/lambda/upload_resolver",
    "nested/bedrockkb/src/start_ingestion_job_custom_resource",
    "samples/lambda-hook-inference/GENAIIDP-cohere-parse-hook",
    "samples/lambda-hook-inference/GENAIIDP-mistral-ocr-hook",
    # Registered rather than quarantined: it was excluded on the stated ground
    # that "test_local.py is a manual local-run script; collects zero pytest
    # tests", which is false -- it collects 6 and all 6 pass. The real
    # obstruction is a module-scope `from index import lambda_handler`, which
    # collides with the identically-named modules in its sibling hook
    # directories, so it fails only when collected alongside them. This runner
    # invokes each root in its own subprocess, so it runs clean here, and six
    # green tests that were excluded from every gate are now gated.
    "samples/lambda-hook-inference/GENAIIDP-w2-copy-consistency",
    # The solution profile's starter configuration repository: its offline tests
    # (the configuration validates, every class is a JSON Schema) must stay green
    # on every release, or the starter ships broken.
    "solution-profile/skills/idp-build/starter/tests",
    # The handlers that were inline code in template.yaml, moved to their own
    # directories when every function became an image.
    "src/lambda/cognito_email_domain_verify",
    "src/lambda/configuration_copy",
    "src/lambda/data_mart_migration_dispatcher",
    "src/lambda/get_domain",
    "src/lambda/backfill_gsi_attributes",
    "src/lambda/dashboard_merger",
    "src/lambda/initialize_counter",
    "src/lambda/read_previous_idp_pattern",
    "src/lambda/update_settings",
    "src/lambda/resolve_oidc_client_secret",
    "src/lambda/test_set_bucket_auto_delete",
    "src/lambda/upgrade_neutraliser",
    "src/lambda/test_set_bucket_notification",
    "src/lambda/webui_client_oauth_urls",
    # The prebuilt web UI's deployer (WebUIDeployment).
    "src/lambda/webui_deployer",
    # The supplied key's CloudFront decrypt-grant check.
    "src/lambda/customer_managed_kms_key_grant_check",
    "src/lambda/agentcore_gateway_manager",
    "src/lambda/api_handler",
    "src/lambda/batch_pre_processor",
    "src/lambda/bda_ocr_project/tests",
    "src/lambda/calculate_capacity",
    "src/lambda/chat_stream_processor/tests",
    "src/lambda/chat_with_document_processor/tests",
    "src/lambda/circuit_breaker_manager",
    "src/lambda/complete_section_review",
    # ExtractBench Pro deployer: the stratified sample and the never-fail-the-stack
    # handler paths.
    "src/lambda/extractbenchpro_dataset_deployer",
    "src/lambda/external_idp_group_mapping",
    "src/lambda/finetuning_deployment_handler",
    "src/lambda/finetuning_job_creator/tests",
    "src/lambda/job_tracker",
    # Status lookup: a refused document must return its refusal reason as `error`,
    # or the SDK and CLI report it as "Unknown error".
    "src/lambda/lookup_function",
    "src/lambda/mcp_credential_manager",
    "src/lambda/mcp_default_credential",
    "src/lambda/mcp_identity_interceptor",
    "src/lambda/mcp_interceptor_attach",
    "src/lambda/queue_processor",
    "src/lambda/queue_sender",
    # Review queue sweeper: the no-table path, the deadline and the wiring.
    "src/lambda/review_queue_sweeper",
    "src/lambda/save_reporting_data",
    # Section vector sweep (#2176): segments, the deadline and the combined result.
    "src/lambda/section_vector_sweep",
    # Test run sweeper: admission, the deadline bound, and the enqueue throttle
    # it shares with the read resolver. The derivation it calls is tested in
    # idp_common; this suite pins that a sweep which does nothing fails (#1620).
    "src/lambda/test_run_sweeper",
    # The CodeBuild-run handler (today only the root's UI build calls it), whose ECR
    # image verification is the bounded image-scan wait and the presence poll. An unbounded wait here fails the stack at CloudFormation's
    # one-hour custom-resource limit with an error that names the cfn-response
    # path instead of image scanning (#1336, same terminal state as #1310).
    # `crhelper` is a Lambda-layer dependency and is stubbed by the suite.
    "src/lambda/start_codebuild",
    # Custom-resource handlers under the contract (idp_common.cfn).
    "nested/bedrockkb/src/opensearch_index_custom_resource/tests",
    "feature-platform/idp-data-generator/agentcore_runtime_lambda",
    "src/lambda/test_file_copier",
    "src/lambda/textract_insights_ocr_project/tests",
    # The US<->EU model swap table. Its reverse direction decides which model a
    # stack redeployed across regions ends up on, and it silently answered with
    # two end-of-life models until this suite existed.
    "src/lambda/update_configuration",
    "src/lambda/user_management",
    "src/lambda/version_check_resolver",
    "src/lambda/workflow_tracker",
    "config_library",
    # SDLC CodeBuild harness unit tests (deployment-variant probe framework).
    # Run the sdlc/tests subdir specifically — the parent `scripts` root stays
    # quarantined because a bare `pytest scripts` mis-collects test_api_rbac.py.
    "scripts/sdlc/tests",
    # General scripts/ unit tests: the check_data_plane_tags and run-registry
    # tests, and the repo-script gates (the Python arn:aws: partition checker).
    # Run the tests/ subdir specifically for the same "mis-collect from scripts
    # root" reason as scripts/sdlc/tests above. Listed ONCE — it was registered
    # twice, under two comments, when the second set of gates was added, which
    # ran the whole 1,000-test suite twice per `make test` (~3.5 min each) and
    # printed the root twice in the failed-roots summary.
    "scripts/tests",
    # Dependency-vulnerability gate (dep_audit.py) unit tests. Registered as a
    # subdir for the same reason as scripts/sdlc/tests above.
    "scripts/security/tests",
    # SRT gate helpers (ci_paths.py) plus the guard that keeps gitignored
    # build-artifact paths out of the committed scripts/srt/issues.json baseline.
    # Same registration reason as the three above.
    "scripts/srt/tests",
]

# --- The slow roots, which start before all others, slowest first --------------
# A slow root that starts late runs alone at the end while the other CPUs are idle.
# Re-derive both lists by TIMING, never by counting tests: `test-reports/` holds one
# JUnit file per root, and the sum of its test times is the root's one-process time.
# The rest of RUN_ROOTS follows in its own order, which hardly matters: most of those
# roots take a few seconds.

# Over two minutes in one process. Each gets half of the CPUs as pytest-xdist workers,
# so that two of them, or one and several small roots, keep the host busy. Smaller
# roots get no workers, because starting a worker takes longer than most of them run.
LARGE_ROOTS = (
    "lib/idp_common_pkg/tests",
    "scripts/tests",
    "lib/idp_sdk/tests",
    "terraform/translator/tests",
    "feature-platform/main-stack-extensions/tests",
    "scripts/sdlc/tests",
    "lib/idp_cli_pkg/tests",
    "lib/idp_feature_sdk/tests",
)

# 20 seconds to two minutes in one process.
MEDIUM_ROOTS = (
    "src/lambda/complete_section_review",
    "nested/api-resolvers/src/lambda/configuration_resolver",
    "nested/api-resolvers/src/lambda/get_file_contents_resolver",
    "nested/api-resolvers/src/lambda/upload_resolver",
    "feature-platform/confbench-testset/tests",
    "src/lambda/calculate_capacity",
    "patterns/unified/tests",
    "benchmarks/tests",
    "nested/api-resolvers/src/lambda/test_set_resolver",
    "src/lambda/user_management",
    "src/lambda/queue_processor",
    "feature-platform/idp-data-generator/feature-api/tests",
)

# --- Registry 2: roots explicitly EXCLUDED, each with a reason ----------------
# These are known-not-runnable in the shared gate. Kept here (not silently
# dropped) so the "unclassified dir" check stays meaningful and the reason is
# discoverable. Revisit periodically.
QUARANTINE = {
    "scripts": (
        "Not a test suite — scripts/test_api_rbac.py is the live RBAC harness "
        "(run via `make api-test`); pytest mis-collects its test_email() helper."
    ),
    "src/lambda/ocr_benchmark_deployer": (
        "Requires huggingface_hub, which is not a test dependency."
    ),
    "samples/lambda-hook-inference/GENAIIDP-chandra-ocr-hook": (
        "test_local.py is a manual local-run script; collects zero pytest tests."
    ),
    # Vendored/internal helper trees that contain test_*.py but are not suites.
    "lib/idp_sdk/idp_sdk/_core": (
        "Source tree, not a test root (contains helper modules named test_*)."
    ),
    # Operator-run agent scripts. Every one drives real Bedrock, Athena or
    # DynamoDB against a deployed stack, so they are run by hand, never in a gate,
    # and `norecursedirs` in lib/idp_common_pkg/pytest.ini keeps pytest from
    # collecting them. Registered here rather than pruned above so that the
    # exclusion carries the registry's ratchets: the directory appears in
    # `--list`, it has to be named in docs/testing.md, and -- because nesting
    # under a QUARANTINE entry deliberately does not inherit the exclusion -- a
    # NEW subdirectory of manual_tests/ fails this guard instead of being
    # silently accepted, which a substring prune marker would have allowed.
    "lib/idp_common_pkg/manual_tests/agents": (
        "Operator-run scripts that call real Bedrock/Athena against a deployed "
        "stack; run by hand, excluded from pytest collection by "
        "lib/idp_common_pkg/pytest.ini's norecursedirs."
    ),
}


def discover_test_roots() -> set[str]:
    """Return the set of repo-relative dirs that directly contain a test_*.py."""
    roots: set[str] = set()
    for path in REPO_ROOT.rglob("test_*.py"):
        posix = "/" + path.as_posix().replace(REPO_ROOT.as_posix() + "/", "")
        if any(marker in posix for marker in PRUNE_DIR_MARKERS):
            continue
        if path.name.endswith(PRUNE_FILE_SUFFIXES):
            continue
        rel_dir = path.parent.relative_to(REPO_ROOT).as_posix()
        roots.add(rel_dir)
    return roots


def classify(discovered: set[str]) -> tuple[list[str], list[str]]:
    """Split discovered roots against the registries; error on any unknown.

    A discovered dir counts as "known" if it equals a registered RUN or
    QUARANTINE entry, or is nested under a **RUN** entry -- several roots
    register a parent ``tests`` dir that owns nested subdirs, and those nested
    dirs genuinely do run.

    Nesting under a QUARANTINE entry deliberately does NOT count. It used to,
    and that quietly inverted the guard's purpose: quarantining ``scripts``
    accepted every future test directory anywhere beneath it, so a new suite
    under ``scripts/`` satisfied this check while being run by nothing. A probe
    confirmed it -- ``scripts/probe_area/test_probe.py`` containing
    ``assert False`` left the whole suite green and never appeared in
    ``--list``. An exclusion should cover what somebody decided to exclude, not
    everything that later appears underneath it, so each excluded directory is
    now named on its own.
    """
    run_prefixes = [r.rstrip("/") for r in RUN_ROOTS]
    exact = {r.rstrip("/") for r in (*RUN_ROOTS, *QUARANTINE)}

    def is_known(d: str) -> bool:
        if d in exact:
            return True
        return any(d.startswith(k + "/") for k in run_prefixes)

    unknown = sorted(d for d in discovered if not is_known(d))
    if unknown:
        lines = "\n".join(f"  - {d}" for d in unknown)
        raise SystemExit(
            "ERROR: found test directories not registered in "
            f"scripts/run_all_tests.py:\n{lines}\n\n"
            "Add each to RUN_ROOTS (if it should run in the gate) or to "
            "QUARANTINE with a reason. This guard exists so new tests are never "
            "silently skipped."
        )
    # Only run registered roots that still exist on disk.
    run = [r for r in RUN_ROOTS if (REPO_ROOT / r).exists()]
    quarantined = sorted(QUARANTINE)
    return run, quarantined


def ci_roots(roots: list[str]) -> list[str]:
    """The roots `make test-packages-cicd` runs: those no coverage tree measures.

    `idp_common` drops out by the same rule, because it is one of the trees.
    `COVERAGE_CICD_SKIP` in the Makefile, which leaves trees out of the CI coverage run,
    is not read here on purpose: `scripts/tests/test_src_lambda_tests_in_ci.py` reads it,
    works out the coverage side for itself, and names any suite that neither side runs.
    """
    from check_coverage_debt import TREES, tree_test_dirs

    measured = {directory for tree in TREES for directory in tree_test_dirs(tree)}
    return [
        root
        for root in roots
        if not any(root == d or root.startswith(d + "/") for d in measured)
    ]


# pytest-xdist workers for each root of an `--integration` run, which runs one root at a
# time: "auto" is one per CPU, and "0" or "1" is none. Other runs read TEST_CPUS.
_PYTEST_WORKERS = os.environ.get("PYTEST_WORKERS", "auto")

# Worker variables that have no effect on the default run or on `--ci`. Setting one
# without TEST_CPUS is an error: ignored, it would leave somebody believing that a run is
# capped. Beside TEST_CPUS it is accepted, because `make premerge` passes both to every
# gate, and `terraform-binary-tests` reads PYTEST_XDIST.
_REPLACED_BY_TEST_CPUS = ("PYTEST_WORKERS", "PYTEST_XDIST")

_POLL_SECONDS = 0.1
_STOP_GRACE_SECONDS = 5


def _cpu_limit() -> int:
    """How many CPUs the running roots may count for together."""
    value = os.environ.get("TEST_CPUS", "")
    if not value:
        from coverage_all import cpu_count

        return cpu_count()
    if not value.isdecimal() or int(value) < 1:
        raise SystemExit(
            f"ERROR: TEST_CPUS must be a whole number of 1 or more, not {value!r}."
        )
    return int(value)


def _cpus_for(root: str, limit: int) -> int:
    """The CPUs one root counts for, which is also its number of workers.

    Processes that a suite's own tests start are not counted, so the load can
    briefly exceed ``TEST_CPUS``.
    """
    if root not in LARGE_ROOTS or limit == 1:
        return 1
    return max(2, limit // 2)


class _Run(NamedTuple):
    """One root's pytest process while it runs."""

    process: subprocess.Popen[str]
    # None when the process writes straight to this one's stdout.
    log: IO[str] | None
    began: float


def _stop(processes: list[subprocess.Popen[str]]) -> None:
    """End every process. Ctrl-C reaches them too, so give them time to stop first."""
    for end in ("terminate", "kill"):
        deadline = time.monotonic() + _STOP_GRACE_SECONDS
        for process in processes:
            try:
                process.wait(max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                getattr(process, end)()
    for process in processes:
        process.wait()


def _run_roots(
    roots: list[str], cpus: dict[str, int], limit: int, start: Callable[[str], _Run]
) -> Iterator[tuple[str, int, float]]:
    """Run every root within ``limit`` CPUs; yield (root, exit code, seconds) at each end.

    One loop polls the processes, rather than one thread waiting on each, so that
    Ctrl-C arrives in the code that can stop them all.
    """
    waiting = list(roots)
    running: dict[str, _Run] = {}
    try:
        while waiting or running:
            free = limit - sum(cpus[root] for root in running)
            for root in list(waiting):
                if cpus[root] <= free:
                    free -= cpus[root]
                    waiting.remove(root)
                    running[root] = start(root)
            ended = [r for r, run in running.items() if run.process.poll() is not None]
            if not ended:
                time.sleep(_POLL_SECONDS)
            for root in ended:
                run = running.pop(root)
                seconds = time.monotonic() - run.began
                code = run.process.returncode
                result = {0: "passed", 5: "no tests collected"}.get(
                    code, f"FAILED (exit {code})"
                )
                print(f"\n=== {root}: {result} after {seconds:.0f} s ===", flush=True)
                if run.log:
                    run.log.seek(0)
                    print(run.log.read().rstrip(), flush=True)
                    run.log.close()
                yield root, code, seconds
    finally:
        _stop([run.process for run in running.values()])


def _xdist_available() -> bool:
    try:
        import xdist  # noqa: F401

        return True
    except ImportError:
        return False


def _junit_path(root: str) -> Path:
    """One XML per root, named after the root so the file says what it covers."""
    return REPORT_DIR / f"{root.strip('/').replace('/', '_')}.xml"


def _display_path(path: Path) -> str:
    """Repo-relative if it is inside the tree, absolute otherwise."""
    try:
        return path.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def _report_bases(root: str) -> list[Path]:
    """Directories a JUnit ``file`` attribute could be relative to, deepest first.

    pytest writes paths relative to the *rootdir* it computed for that
    invocation, which is an ancestor-or-self of the root we passed (several
    packages here carry their own ``pytest.ini``, so it is rarely the repo root).
    The XML does not record which, so resolve by trying each candidate and taking
    the one that names a file that exists.
    """
    bases: list[Path] = []
    base = (REPO_ROOT / root).resolve()
    while True:
        bases.append(base)
        if base == REPO_ROOT or REPO_ROOT not in base.parents:
            break
        base = base.parent
    return bases


def _node_id(file_attr: str, classname: str, name: str, root: str) -> str:
    """Rebuild a repo-relative pytest node id from one JUnit ``testcase``.

    ``classname`` is the dotted module path plus any enclosing classes, so the
    classes are whatever it holds beyond the module. If it does not start with
    the module (an unusual importmode, or a collection error whose testcase
    carries no module at all) fall back to ``path::name``, which still names the
    file and so still reports something a reader can act on.
    """
    resolved = None
    for base in _report_bases(root):
        candidate = base / file_attr
        if candidate.is_file():
            resolved = candidate.relative_to(REPO_ROOT).as_posix()
            break
    path = resolved or file_attr
    module = file_attr[:-3].replace("/", ".") if file_attr.endswith(".py") else ""
    parts = [path]
    if module and classname.startswith(module + "."):
        parts += classname[len(module) + 1 :].split(".")
    parts.append(name)
    return "::".join(parts)


def failing_node_ids(xml_path: Path, root: str) -> list[str]:
    """The node ids of every failing or erroring test in one root's JUnit XML.

    A missing or unparseable file yields nothing, which the caller treats as an
    *unexplained* failure for a root that exited non-zero rather than as a pass —
    "no findings" and "could not read the findings" must not look alike.
    """
    if not xml_path.is_file():
        return []
    try:
        tree = ET.parse(xml_path)  # noqa: S314 - pytest's own output, not input
    except ET.ParseError:
        return []
    found: list[str] = []
    for case in tree.iter("testcase"):
        if case.find("failure") is None and case.find("error") is None:
            continue
        found.append(
            _node_id(
                case.get("file", ""),
                case.get("classname", ""),
                case.get("name", ""),
                root,
            )
        )
    return found


def _write_summary(payload: dict[str, object]) -> None:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (REPORT_DIR / "run_all_tests.json").write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def _head_commit() -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else "unknown"


def run_gate(roots: list[str], integration: bool, ci: bool = False) -> int:
    marker = "integration" if integration else "not integration"
    python = os.environ.get("PYTHON") or sys.executable
    xdist = _xdist_available()
    if not xdist:
        print("⚠️ pytest-xdist not installed — one process per root", flush=True)
    if integration:
        # One root at a time: these suites share the real AWS account they call.
        order, limit = roots, 1
        cpus = dict.fromkeys(roots, 1)
        workers = dict.fromkeys(roots, _PYTEST_WORKERS)
    else:
        slow = [root for root in (*LARGE_ROOTS, *MEDIUM_ROOTS) if root in roots]
        order = [*slow, *(root for root in roots if root not in slow)]
        limit = _cpu_limit()
        cpus = {root: _cpus_for(root, limit) if xdist else 1 for root in roots}
        workers = {root: str(count) for root, count in cpus.items()}

    # Pin this checkout's own first-party packages onto every child's PYTHONPATH.
    # Without it `import idp_common` follows the editable-install pointer in the
    # interpreter's site-packages, which on a host sharing one interpreter between
    # checkouts names whichever tree last ran an install — so the gate reports on
    # that tree, and reports green while doing it, because the package it imported
    # is a real revision of this one (#1094). Built once: the value is absolute and
    # identical for every root.
    #
    # Then strip the machine's AWS environment, exactly as `$(HERMETIC_AWS)` strips
    # it from every pytest invocation written as a `make` recipe. This runner is what
    # `make test` invokes and it went through no such wrapper, so the whole-suite
    # local gate was exactly as exposed as a bare `pytest` while every CI recipe was
    # protected — `make test` was not equivalent to what CI runs, in a dimension
    # nobody was tracking. Measured over the registered roots in a bare environment,
    # with botocore's real send replaced by a recorder that raises: requests that
    # would have been sent reached CloudWatch `PutMetricData`, DynamoDB, S3 and
    # Secrets Manager, signed with whatever credentials the machine could resolve,
    # and most of them were writes into whichever account the developer is signed in
    # to. Issue #1398.
    #
    # `-m "not integration"` is not a substitute: every escaping request came from a
    # test nobody had marked, which is the whole reason they escaped.
    #
    # NOT under `--integration`, and that split is the same one `make/hermetic_aws.mk`
    # draws between `$(PYTEST_HERMETIC)` and `$(PYTEST_FIRST_PARTY)`: the
    # integration-marked suites exist to call real AWS, so stripping the credentials
    # and the region would remove the thing they test. The pin above applies to both,
    # because needing real credentials is not a reason to lose track of which
    # checkout is under test.
    child_env = pinned_environment(REPO_ROOT)
    if not integration:
        child_env = hermetic_aws_env(child_env)

    def start(root: str) -> _Run:
        xml_path = _junit_path(root)
        xml_path.unlink(missing_ok=True)
        uses_workers = xdist and workers[root] not in ("0", "1", "")
        parallel = ["-n", workers[root]] if uses_workers else []
        options = " ".join(["-m", f"'{marker}'", *parallel])
        print(f"started {root} (pytest {options})", flush=True)
        # A file, not a pipe: nothing has to drain it while the root runs.
        log = None if limit == 1 else tempfile.TemporaryFile("w+", errors="replace")
        process = subprocess.Popen(
            [
                python,
                "-m",
                "pytest",
                "-m",
                marker,
                *parallel,
                "-q",
                "-p",
                "no:cacheprovider",
                # xunit1 is what carries the `file` attribute on each testcase;
                # xunit2 drops it, leaving only a dotted classname that cannot be
                # turned back into a path when two suites share a module name.
                "-o",
                "junit_family=xunit1",
                f"--junitxml={xml_path}",
                root,
            ],
            cwd=REPO_ROOT,
            env=child_env,
            stdout=log,
            stderr=subprocess.STDOUT if log else None,
            text=True,
        )
        return _Run(process, log, time.monotonic())

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    print(f"{len(roots)} test roots on {limit} CPU(s)", flush=True)
    ended = {
        root: (code, seconds)
        for root, code, seconds in _run_roots(order, cpus, limit, start)
    }

    # Everything below reads the results in the order of `roots`, so that the verdict
    # and the report never depend on which root finished first.
    failures: list[str] = []
    unexplained: list[str] = []
    observed: set[str] = set()
    per_root: list[dict[str, object]] = []
    for root in roots:
        code, seconds = ended[root]
        xml_path = _junit_path(root)
        root_failures = failing_node_ids(xml_path, root)
        observed.update(root_failures)
        # Exit code 5 == "no tests collected for this marker", which is fine, except in
        # the package job: every root it runs is there because it holds tests.
        failed = code not in ((0,) if ci else (0, 5))
        if failed:
            failures.append(root)
            if not root_failures:
                unexplained.append(root)
        per_root.append(
            {
                "root": root,
                "exitCode": code,
                "failed": failed,
                "failing": sorted(root_failures),
                "junit": _display_path(xml_path),
                "seconds": round(seconds, 1),
            }
        )

    print("\n" + "=" * 70)
    if failures:
        print(f"{len(failures)} test root(s) reported failures:")
        for f in failures:
            print(f"  - {f}")

    if integration or ci:
        # The declared baseline describes the whole non-integration battery, so
        # neither of these runs can be compared with it: a declared row for a root
        # they leave out would read as "did not fail here" for the trivial reason
        # that it was never run. Report and exit on the roots themselves, which also
        # means that a declared failure is still a failure in CI.
        _write_summary(
            {
                "schemaVersion": 1,
                "generated": datetime.now(timezone.utc).isoformat(),
                "commit": _head_commit(),
                "marker": marker,
                "roots": per_root,
                "baselineCompared": False,
                "verdict": "red" if failures else "green",
            }
        )
        if failures:
            return 1
        print(f"✅ All {len(roots)} test roots passed.")
        return 0

    try:
        declared = declared_failures()
    except BaselineError as exc:
        print(f"\n❌ the standing-failure baseline cannot be read: {exc}")
        _write_summary(
            {
                "schemaVersion": 1,
                "generated": datetime.now(timezone.utc).isoformat(),
                "commit": _head_commit(),
                "marker": marker,
                "roots": per_root,
                "baselineError": str(exc),
            }
        )
        return 1

    verdict = compare(observed, {row.node_id for row in declared})
    print()
    print(describe(verdict))
    for root in unexplained:
        print(
            f"❌ {root} exited non-zero but its JUnit XML names no failing test — "
            "a crash, an internal pytest error, or a failure before anything could "
            "be collected. Read the output above; this is the one kind of failure "
            "the baseline cannot cover, because it keys on test node ids and there "
            "is none. (A module that fails to *import* does produce an entry, under "
            "a synthetic name, so that case is declarable like any other.)"
        )

    _write_summary(
        {
            "schemaVersion": 1,
            "generated": datetime.now(timezone.utc).isoformat(),
            "commit": _head_commit(),
            "marker": marker,
            "roots": per_root,
            "observed": list(verdict.observed),
            "declared": list(verdict.declared),
            "unexpected": list(verdict.unexpected),
            "resolved": list(verdict.resolved),
            "unexplainedRoots": unexplained,
            "baselineCompared": True,
            "verdict": "green" if verdict.agrees and not unexplained else "red",
        }
    )

    if not verdict.agrees or unexplained:
        return 1
    if verdict.declared:
        print(
            f"✅ {len(roots)} test roots ran; the only failures are the "
            f"{len(verdict.declared)} declared standing failure(s)."
        )
    else:
        print(f"✅ All {len(roots)} test roots passed.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--list", action="store_true", help="print the plan and exit (run nothing)"
    )
    parser.add_argument(
        "--integration",
        action="store_true",
        help="run integration-marked tests instead of the default gate",
    )
    parser.add_argument(
        "--ci",
        action="store_true",
        help="only the roots no coverage tree measures (make test-packages-cicd)",
    )
    args = parser.parse_args()

    if not (args.integration or args.list or os.environ.get("TEST_CPUS")):
        for name in _REPLACED_BY_TEST_CPUS:
            if name in os.environ:
                raise SystemExit(
                    f"ERROR: {name} has no effect on this run. Set TEST_CPUS to the "
                    "number of CPUs that all suites may use together, for example "
                    "TEST_CPUS=4."
                )

    discovered = discover_test_roots()
    run, quarantined = classify(discovered)
    if args.ci:
        run = ci_roots(run)

    if args.list:
        print(f"RUN ({len(run)} roots):")
        for r in run:
            print(f"  + {r}")
        print(f"\nQUARANTINE ({len(quarantined)} roots):")
        for q in quarantined:
            print(f"  - {q}: {QUARANTINE[q]}")
        return 0

    try:
        return run_gate(run, integration=args.integration, ci=args.ci)
    except KeyboardInterrupt:
        print("\nInterrupted: every running suite was stopped.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
