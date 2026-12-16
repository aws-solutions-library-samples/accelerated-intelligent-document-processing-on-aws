"""Unit tests for the progressive-summary callback in deploy_and_test_stack.

A run once showed "No deployment summary found" in GitLab even though it
finished: the ONLY S3 upload happened after the whole primary suite, and a slow
Step 12 pushed that past the monitor handoff. deploy_and_test_stack now takes a
progress_cb it calls after each parallel step's verdict, once the pool has
drained, and after each sequential step, so a current snapshot is in S3 before
the handoff. These tests pin: the callback fires progressively, sequential-step
results accumulate between calls, and a callback exception never fails the
suite.
"""

import pytest

pytestmark = pytest.mark.unit


class _Completed:
    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr


def _stub_suite(
    cbd, monkeypatch, *, parallel_ok=True, seq_ok=True, order=None, upload_rc=0
):
    """Stub IAM/deploy/step functions so deploy_and_test_stack runs fast, no AWS.

    Replaces PARALLEL_TEST_STEPS / SEQUENTIAL_TEST_STEPS with tiny fake steps.
    `order`, a list, receives each command and each step as it runs. `upload_rc`
    is the exit code of the configuration upload.
    """
    monkeypatch.setattr(
        cbd, "create_iam_resources", lambda s: ("role-arn", "boundary-arn")
    )

    def fake_run_command(cmd, check=True, timeout=cbd.DEFAULT_COMMAND_TIMEOUT):
        if order is not None:
            order.append(cmd)
        if "describe-stacks" in cmd:
            return _Completed(stdout="CREATE_COMPLETE")
        if "config-upload" in cmd:
            return _Completed(
                returncode=upload_rc,
                stderr="✗ Error: no such stack\n" if upload_rc else "",
            )
        return _Completed(stdout="")

    monkeypatch.setattr(cbd, "run_command", fake_run_command)
    # Keep the deadline kill sweep from touching anything real.
    monkeypatch.setattr(cbd, "_kill_running_commands", lambda: None)

    def mk(ok, err="boom"):
        def step(stack_name):
            if order is not None:
                order.append("a step")
            return {"success": ok} if ok else {"success": False, "error": err}

        return step

    monkeypatch.setattr(
        cbd,
        "PARALLEL_TEST_STEPS",
        [
            (mk(parallel_ok), "Step 3", "Default config", "d"),
            (mk(parallel_ok), "Step 4", "Blueprint mode", "b"),
        ],
    )
    monkeypatch.setattr(
        cbd,
        "SEQUENTIAL_TEST_STEPS",
        [
            (mk(seq_ok), "Step 11", "test-compare", "c"),
            (mk(seq_ok), "Step 12", "API RBAC", "r"),
        ],
    )


def test_progress_cb_fires_progressively(cbd, monkeypatch):
    _stub_suite(cbd, monkeypatch)
    snapshots = []
    # capture a shallow copy of statuses at each callback
    cbd_deploy = cbd.deploy_and_test_stack

    def cb(step_results):
        snapshots.append(
            {k: v["status"] for k, v in step_results.items()}
        )

    result = cbd_deploy("idp-x", "a@b.com", "https://t", progress_cb=cb)

    assert result["success"] is True
    # At least: once per parallel verdict (2), once after the pool drains and
    # once per sequential step (2) = 5.
    assert len(snapshots) >= 5
    # The first snapshot with the whole pool done: parallel steps passed,
    # sequential still cancelled (not yet run).
    first = next(
        snap
        for snap in snapshots
        if snap["Step 3: Default config"] != "cancelled"
        and snap["Step 4: Blueprint mode"] != "cancelled"
    )
    assert first["Step 3: Default config"] == "passed"
    assert first["Step 4: Blueprint mode"] == "passed"
    assert first["Step 11: test-compare"] == "cancelled"
    assert first["Step 12: API RBAC"] == "cancelled"
    # Last snapshot: everything passed.
    last = snapshots[-1]
    assert last["Step 11: test-compare"] == "passed"
    assert last["Step 12: API RBAC"] == "passed"


def test_progress_cb_fires_on_sequential_failure(cbd, monkeypatch):
    _stub_suite(cbd, monkeypatch, seq_ok=False)
    snapshots = []

    def cb(step_results):
        snapshots.append({k: v["status"] for k, v in step_results.items()})

    result = cbd.deploy_and_test_stack("idp-x", "a@b.com", "https://t", progress_cb=cb)

    assert result["success"] is False
    assert result["failure_type"] == "test"
    # The failing sequential step's status is captured in the final snapshot.
    assert snapshots[-1]["Step 11: test-compare"] == "failed"


def test_progress_cb_fires_after_parallel_failure(cbd, monkeypatch):
    _stub_suite(cbd, monkeypatch, parallel_ok=False)
    snapshots = []

    def cb(step_results):
        snapshots.append({k: v["status"] for k, v in step_results.items()})

    result = cbd.deploy_and_test_stack("idp-x", "a@b.com", "https://t", progress_cb=cb)

    assert result["success"] is False
    # The post-parallel snapshot was published, and so was one per sequential
    # step, because a parallel failure no longer stops the suite.
    assert len(snapshots) >= 5
    statuses = snapshots[-1]
    assert "failed" in statuses.values()


def test_a_parallel_failure_does_not_stop_the_other_steps(cbd, monkeypatch):
    # A nightly reports what is broken. One failing step used to kill the rest
    # of the pool and skip the sequential steps, so every later answer was lost.
    _stub_suite(cbd, monkeypatch)
    monkeypatch.setattr(
        cbd,
        "PARALLEL_TEST_STEPS",
        [
            (lambda s: {"success": False, "error": "boom"}, "Step 3", "Default config", "d"),
            (lambda s: {"success": True}, "Step 4", "Blueprint mode", "b"),
        ],
    )

    result = cbd.deploy_and_test_stack("idp-x", "a@b.com", "https://t")

    statuses = {k: v["status"] for k, v in result["step_results"].items()}
    assert result["success"] is False
    assert result["failure_type"] == "test"
    assert statuses["Step 3: Default config"] == "failed"
    assert statuses["Step 4: Blueprint mode"] == "passed"
    assert statuses["Step 11: test-compare"] == "passed"
    assert statuses["Step 12: API RBAC"] == "passed"
    assert not cbd.ABORT_TESTS.is_set()


def test_every_failure_is_named_in_the_error(cbd, monkeypatch):
    _stub_suite(cbd, monkeypatch, parallel_ok=False, seq_ok=False)

    def crash(stack_name):
        raise RuntimeError("step crashed")

    monkeypatch.setattr(
        cbd,
        "SEQUENTIAL_TEST_STEPS",
        [
            (crash, "Step 11", "test-compare", "c"),
            (lambda s: {"success": False, "error": "denied"}, "Step 12", "API RBAC", "r"),
        ],
    )

    result = cbd.deploy_and_test_stack("idp-x", "a@b.com", "https://t")

    statuses = {k: v["status"] for k, v in result["step_results"].items()}
    for key in (
        "Step 3: Default config",
        "Step 4: Blueprint mode",
        "Step 11: test-compare",
        "Step 12: API RBAC",
    ):
        assert statuses[key] == "failed", key
    for step in ("Step 3", "Step 4", "Step 11", "Step 12"):
        assert f"{step}: " in result["error"], result["error"]
    assert "step crashed" in result["error"]
    assert "Step 12: API RBAC failed: denied" in result["error"]


def test_progress_cb_exception_does_not_fail_suite(cbd, monkeypatch):
    _stub_suite(cbd, monkeypatch)

    def boom(step_results):
        raise RuntimeError("s3 down")

    # A raising callback must be swallowed — the suite still passes.
    result = cbd.deploy_and_test_stack("idp-x", "a@b.com", "https://t", progress_cb=boom)
    assert result["success"] is True


def test_no_progress_cb_is_fine(cbd, monkeypatch):
    _stub_suite(cbd, monkeypatch)
    # Omitting the callback (default None) must work unchanged.
    result = cbd.deploy_and_test_stack("idp-x", "a@b.com", "https://t")
    assert result["success"] is True


# --------------------------------------------------------------------------- #
# Review Routing is switched off before the first step. A new stack has it on,
# and a document that needs review would then wait for a reviewer the suite
# does not have.
# --------------------------------------------------------------------------- #
SWITCH_OFF_COMMAND = (
    "idp-cli config-upload --stack-name idp-x "
    "--config-file scripts/sdlc/config/review-routing-off.yaml "
    "--config-version default"
)


def test_review_routing_is_switched_off_before_the_first_step(cbd, monkeypatch):
    order = []
    _stub_suite(cbd, monkeypatch, order=order)

    result = cbd.deploy_and_test_stack("idp-x", "a@b.com", "https://t")

    assert result["success"] is True
    assert order.count(SWITCH_OFF_COMMAND) == 1, order
    assert order.count("a step") == 4, order
    switched = order.index(SWITCH_OFF_COMMAND)
    # After the stack is up, and ahead of every step.
    assert any("describe-stacks" in entry for entry in order[:switched]), order
    assert "a step" not in order[:switched], order


def test_a_failed_switch_off_stops_before_the_steps(cbd, monkeypatch):
    order = []
    _stub_suite(cbd, monkeypatch, order=order, upload_rc=1)
    snapshots = []

    result = cbd.deploy_and_test_stack(
        "idp-x", "a@b.com", "https://t", progress_cb=snapshots.append
    )

    error = (
        "Could not switch Review Routing off in the default profile: "
        "the configuration upload exited 1: ✗ Error: no such stack"
    )
    assert result == {
        "stack_name": "idp-x",
        "success": False,
        "failure_type": "deploy",
        "error": error,
        "convergence_failed": False,
        "parity_failed": False,
        # A failed row of its own, which the summary reads.
        "step_results": {
            cbd.REVIEW_ROUTING_OFF_ROW: {"status": "failed", "error": error}
        },
    }
    assert SWITCH_OFF_COMMAND in order
    assert "a step" not in order, order
    assert snapshots == []


# --------------------------------------------------------------------------- #
# Primary-suite deploy retry on the transient CloudWatch Logs create race
# (mirrors the probe retry; the primary suite previously had none).
# --------------------------------------------------------------------------- #
def _cwl_race_events():
    # Shape _is_transient_logs_race matches: a CREATE_FAILED on an
    # AWS::Logs::LogGroup whose reason contains "does not exist".
    return [
        {
            "resource_type": "AWS::Logs::LogGroup",
            "logical_id": "SomeFunctionLogGroup",
            "status": "CREATE_FAILED",
            "reason": "The specified log group does not exist.",
        }
    ]


def test_primary_deploy_retries_transient_logs_race(cbd, monkeypatch):
    _stub_suite(cbd, monkeypatch)  # tests all pass once deploy succeeds
    calls = {"deploy": 0, "cleanup": []}
    monkeypatch.setattr(
        cbd, "cleanup_stack", lambda r: calls["cleanup"].append(r["stack_name"])
    )
    monkeypatch.setattr(cbd, "_capture_cf_events", lambda r, *n: None)

    # First deploy attempt hits the CWL race; second succeeds.
    def fake_attempt(stack_name, admin_email, template_url):
        calls["deploy"] += 1
        if calls["deploy"] == 1:
            return {
                "stack_name": stack_name,
                "success": False,
                "failure_type": "deploy",
                "error": "Stack deployment failed: log group does not exist",
                "cf_events": _cwl_race_events(),
            }
        return {"stack_name": stack_name, "success": True}

    monkeypatch.setattr(cbd, "_deploy_primary_stack_attempt", fake_attempt)

    result = cbd.deploy_and_test_stack("idp-x", "a@b.com", "https://t")
    assert result["success"] is True
    assert calls["deploy"] == 2  # retried exactly once
    assert calls["cleanup"] == ["idp-x"]  # rolled-back stack torn down before retry


def test_primary_deploy_no_retry_on_non_transient_failure(cbd, monkeypatch):
    _stub_suite(cbd, monkeypatch)
    calls = {"deploy": 0}
    monkeypatch.setattr(cbd, "cleanup_stack", lambda r: None)

    # A genuine (non-race) deploy failure must NOT be retried.
    def fake_attempt(stack_name, admin_email, template_url):
        calls["deploy"] += 1
        return {
            "stack_name": stack_name,
            "success": False,
            "failure_type": "deploy",
            "error": "CREATE_FAILED: IAM role policy invalid",
            "cf_events": [
                {
                    "resource_type": "AWS::IAM::Role",
                    "status": "CREATE_FAILED",
                    "reason": "MalformedPolicyDocument",
                }
            ],
        }

    monkeypatch.setattr(cbd, "_deploy_primary_stack_attempt", fake_attempt)

    result = cbd.deploy_and_test_stack("idp-x", "a@b.com", "https://t")
    assert result["success"] is False
    assert calls["deploy"] == 1  # no retry
    assert result["failure_type"] == "deploy"


def test_a_wedged_step_is_failed_at_the_deadline_and_the_suite_aborts(
    cbd, monkeypatch
):
    """Joining every step must not let one that never returns hold the build."""
    import threading

    _stub_suite(cbd, monkeypatch)
    release = threading.Event()
    killed = []
    monkeypatch.setattr(cbd, "_kill_running_commands", lambda: killed.append(True))
    monkeypatch.setattr(cbd, "SUITE_POOL_DEADLINE_SECONDS", 0.5)
    monkeypatch.setattr(
        cbd,
        "PARALLEL_TEST_STEPS",
        [
            (lambda s: {"success": True}, "Step 3", "Default config", "d"),
            (
                lambda s: release.wait(30) or {"success": True},
                "Step 4",
                "Blueprint mode",
                "b",
            ),
        ],
    )
    sequential_ran = []
    monkeypatch.setattr(
        cbd,
        "SEQUENTIAL_TEST_STEPS",
        [
            (
                lambda s: sequential_ran.append(s) or {"success": True},
                "Step 12",
                "API RBAC",
                "r",
            )
        ],
    )
    try:
        result = cbd.deploy_and_test_stack("idp-x", "a@b.com", "https://t")
        statuses = {k: v["status"] for k, v in result["step_results"].items()}
        assert result["success"] is False
        assert statuses["Step 3: Default config"] == "passed"
        assert statuses["Step 4: Blueprint mode"] == "failed"
        assert "deadline" in result["step_results"]["Step 4: Blueprint mode"]["error"]
        assert cbd.ABORT_TESTS.is_set() and killed
        # The pool's abandoned thread may still be on the stack.
        assert sequential_ran == []
        assert statuses["Step 12: API RBAC"] == "cancelled"
    finally:
        release.set()


def test_a_deadline_with_every_step_done_still_fails_the_run(cbd, monkeypatch):
    """The deadline can fire after the last step finished but before it was
    collected. Nothing is then marked failed, yet the sequential steps were
    skipped, and a run that skipped them must not report success."""
    import concurrent.futures

    _stub_suite(cbd, monkeypatch)

    def late_as_completed(futures, timeout=None):
        concurrent.futures.wait(futures)
        raise cbd.FuturesTimeoutError()
        yield  # pragma: no cover - makes this a generator, like the real one

    monkeypatch.setattr(cbd, "as_completed", late_as_completed)
    result = cbd.deploy_and_test_stack("idp-x", "a@b.com", "https://t")

    assert result["success"] is False
    assert "passed its deadline" in result["error"]
    assert result["step_results"]["Step 11: test-compare"]["status"] == "cancelled"


class _Timeout:
    """A CodeBuild client answering batch_get_builds with one timeout."""

    def __init__(self, minutes):
        self.minutes = minutes

    def batch_get_builds(self, ids):
        return {"builds": [{"timeoutInMinutes": self.minutes}]}


def test_the_pool_deadline_keeps_the_terraform_destroy_reserve(cbd, monkeypatch):
    """A pool running to its full deadline must not spend the destroy's reserve."""
    monkeypatch.setenv("CODEBUILD_BUILD_ID", "b:1")
    reserve = cbd.TERRAFORM_TEARDOWN_RESERVE_SECONDS
    sequential = cbd.SEQUENTIAL_STEPS_ALLOWANCE_SECONDS
    admitted = cbd.TERRAFORM_SUITE_ALLOWANCE_SECONDS + reserve
    # The least time a run is admitted with: the deadline is cut to the floor,
    # and the floor plus the sequential steps still fit ahead of the reserve.
    deadline = cbd.suite_pool_deadline_seconds(
        object(), 0.0, codebuild=_Timeout(180), now=180 * 60 - admitted
    )
    assert deadline == cbd.TERRAFORM_POOL_DEADLINE_FLOOR_SECONDS
    assert deadline + sequential + reserve <= admitted
    # Between the floor and the full deadline it tracks the time left.
    ten_more = cbd.suite_pool_deadline_seconds(
        object(), 0.0, codebuild=_Timeout(180), now=180 * 60 - admitted - 600
    )
    assert ten_more == deadline + 600
    # With plenty left, the full deadline applies.
    assert (
        cbd.suite_pool_deadline_seconds(object(), 0.0, codebuild=_Timeout(600), now=0)
        == cbd.SUITE_POOL_DEADLINE_SECONDS
    )


def test_the_pool_deadline_is_the_full_one_off_terraform_or_when_unreadable(
    cbd, monkeypatch
):
    monkeypatch.setenv("CODEBUILD_BUILD_ID", "b:1")
    assert (
        cbd.suite_pool_deadline_seconds(None, 0.0, codebuild=_Timeout(1), now=10**6)
        == cbd.SUITE_POOL_DEADLINE_SECONDS
    )
    monkeypatch.delenv("CODEBUILD_BUILD_ID")
    assert (
        cbd.suite_pool_deadline_seconds(object(), 0.0, now=10**6)
        == cbd.SUITE_POOL_DEADLINE_SECONDS
    )


def test_a_verdict_finished_at_the_deadline_is_kept(cbd, monkeypatch):
    """A step that completed as the deadline expired is not yielded by
    as_completed; its own verdict must stand, not be overwritten or dropped."""
    import concurrent.futures

    _stub_suite(cbd, monkeypatch)
    monkeypatch.setattr(
        cbd,
        "PARALLEL_TEST_STEPS",
        [
            (lambda s: {"success": False, "error": "real"}, "Step 3", "Default", "d"),
            (lambda s: {"success": True}, "Step 4", "Blueprint mode", "b"),
        ],
    )

    def late_as_completed(futures, timeout=None):
        concurrent.futures.wait(futures)
        raise cbd.FuturesTimeoutError()
        yield  # pragma: no cover - makes this a generator, like the real one

    monkeypatch.setattr(cbd, "as_completed", late_as_completed)
    result = cbd.deploy_and_test_stack("idp-x", "a@b.com", "https://t")

    rows = result["step_results"]
    assert rows["Step 3: Default"] == {"status": "failed", "error": "real"}
    assert rows["Step 4: Blueprint mode"]["status"] == "passed"
    assert "Step 3: Default failed: real" in result["error"]


def test_each_parallel_verdict_is_published_as_it_lands(cbd, monkeypatch):
    """A pool running toward its deadline can outlast the monitor's handoff, so
    the summary must hold each finished step before the pool drains."""
    _stub_suite(cbd, monkeypatch)
    snapshots = []

    def cb(step_results):
        snapshots.append({k: v["status"] for k, v in step_results.items()})

    cbd.deploy_and_test_stack("idp-x", "a@b.com", "https://t", progress_cb=cb)

    pool = ("Step 3: Default config", "Step 4: Blueprint mode")
    # One snapshot with exactly one pool step recorded, before the second lands.
    assert any(
        sum(snap[name] != "cancelled" for name in pool) == 1 for snap in snapshots
    ), snapshots
