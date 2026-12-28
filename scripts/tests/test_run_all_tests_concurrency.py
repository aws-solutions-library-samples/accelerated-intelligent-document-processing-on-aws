# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``run_all_tests.run_gate`` runs suites side by side without checking less.

``make test`` and ``make test-packages-cicd`` both go through it. The ways a
concurrent runner can go quietly wrong are what is asserted here: it overloads the
host, it loses a suite's failure, it mixes two suites' output, or its verdict depends
on which suite happened to finish first.

No suite is run. :class:`Machine` stands in for ``subprocess.Popen`` and ends one
suite each time the runner sleeps, so every test decides the order in which suites
finish instead of racing for it.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import types
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]

#: Five suites the runner gives one process each.
SMALL = [
    "src/lambda/get_domain",
    "src/lambda/job_tracker",
    "src/lambda/api_handler",
    "src/lambda/queue_sender",
    "src/lambda/test_file_copier",
]

pytestmark = pytest.mark.unit

_REAL_POPEN = subprocess.Popen


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> types.ModuleType:
    """`scripts/run_all_tests.py`, writing its reports under ``tmp_path``."""
    path = REPO_ROOT / "scripts" / "run_all_tests.py"
    spec = importlib.util.spec_from_file_location("_run_all_tests_concurrency", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "REPORT_DIR", tmp_path / "reports")
    for name in ("TEST_CPUS", "PYTEST_WORKERS", "PYTEST_XDIST"):
        monkeypatch.delenv(name, raising=False)
    return module


class Suite:
    """One pytest process, as far as the runner can tell."""

    def __init__(self, command: list[str], stdout) -> None:
        self.root = command[-1]
        self.workers = command[command.index("-n") + 1] if "-n" in command else None
        self.stdout = stdout
        self.returncode: int | None = None
        self.terminated = False
        self.ignores_terminate = False
        self.killed = False
        self.reaped = False

    @property
    def cpus(self) -> int:
        return int(self.workers) if self.workers else 1

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        if self.killed:
            self.returncode = -9
        if self.returncode is None:
            raise subprocess.TimeoutExpired(self.root, timeout or 0)
        self.reaped = True
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        if not self.ignores_terminate:
            self.returncode = -15

    def kill(self) -> None:
        self.killed = True


class Machine:
    """Replaces the pytest processes, and ends one of them at every sleep."""

    def __init__(
        self, exit_codes: dict[str, int] | None = None, newest_first: bool = False
    ) -> None:
        self.exit_codes = exit_codes or {}
        self.newest_first = newest_first
        self.suites: list[Suite] = []
        self.running: list[Suite] = []
        self.peak = 0
        self.first_wave: list[str] | None = None

    def install(self, monkeypatch: pytest.MonkeyPatch, module) -> "Machine":
        monkeypatch.setattr(module.subprocess, "Popen", self.start)
        monkeypatch.setattr(module.time, "sleep", self.sleep)
        return self

    def start(self, command, *args, **kwargs):
        if "pytest" not in command:  # `git rev-parse`, for the report
            return _REAL_POPEN(command, *args, **kwargs)
        suite = Suite(command, kwargs.get("stdout"))
        self.suites.append(suite)
        self.running.append(suite)
        self.peak = max(self.peak, sum(s.cpus for s in self.running))
        return suite

    def sleep(self, _seconds: float) -> None:
        assert self.running, "the runner is waiting while no suite is running"
        if self.first_wave is None:
            self.first_wave = self.started
        suite = self.running.pop(-1 if self.newest_first else 0)
        if suite.stdout is not None:
            for line in range(3):
                suite.stdout.write(f"{suite.root} line {line}\n")
        suite.returncode = self.exit_codes.get(suite.root, 0)

    @property
    def started(self) -> list[str]:
        return [suite.root for suite in self.suites]


@pytest.mark.parametrize("limit", [1, 2, 3, 4, 5, 18])
def test_running_suites_never_count_for_more_than_the_limit(
    runner, monkeypatch, limit: int
) -> None:
    """Over every registered suite, and the whole limit is used."""
    monkeypatch.setenv("TEST_CPUS", str(limit))
    machine = Machine().install(monkeypatch, runner)

    assert runner.run_gate(list(runner.RUN_ROOTS), integration=False) == 0

    assert machine.peak == limit
    assert sorted(machine.started) == sorted(runner.RUN_ROOTS)


def test_small_suites_share_the_machine(runner, monkeypatch) -> None:
    """Four of five start together at a limit of 4; the fifth waits for a free CPU."""
    monkeypatch.setenv("TEST_CPUS", "4")
    machine = Machine().install(monkeypatch, runner)

    runner.run_gate(SMALL, integration=False)

    assert machine.first_wave == SMALL[:4]
    assert machine.started == SMALL


@pytest.mark.parametrize(("limit", "workers"), [(1, None), (4, "2"), (18, "9")])
def test_a_large_suite_gets_half_of_the_limit(
    runner, monkeypatch, limit: int, workers: str | None
) -> None:
    """An explicit share, never `-n auto`, which asks for the whole host."""
    monkeypatch.setenv("TEST_CPUS", str(limit))
    machine = Machine().install(monkeypatch, runner)

    runner.run_gate(["terraform/translator/tests", SMALL[0]], integration=False)

    assert {s.root: s.workers for s in machine.suites} == {
        "terraform/translator/tests": workers,
        SMALL[0]: None,
    }


def test_slow_suites_start_first(runner, monkeypatch) -> None:
    """Slowest first, so that none of them is left running alone at the end."""
    monkeypatch.setenv("TEST_CPUS", "4")
    machine = Machine().install(monkeypatch, runner)
    slow = [*runner.LARGE_ROOTS, *runner.MEDIUM_ROOTS]

    runner.run_gate(list(runner.RUN_ROOTS), integration=False)

    # A one-process suite may overtake a large one that does not fit yet, so this
    # compares the sets, and the order only where nothing can overtake.
    assert machine.started[0] == slow[0]
    assert set(machine.started[: len(slow)]) == set(slow)


def test_every_slow_suite_is_registered_once(runner) -> None:
    """A renamed suite would otherwise lose its share and its place in silence."""
    slow = [*runner.LARGE_ROOTS, *runner.MEDIUM_ROOTS]
    assert set(slow) <= set(runner.RUN_ROOTS)
    assert len(slow) == len(set(slow))


@pytest.mark.parametrize("failing", [SMALL[0], SMALL[-1]])
@pytest.mark.parametrize("ci", [False, True])
def test_one_failing_suite_fails_the_run_after_the_others_finish(
    runner, monkeypatch, capsys, failing: str, ci: bool
) -> None:
    monkeypatch.setenv("TEST_CPUS", "2")
    machine = Machine({failing: 1}).install(monkeypatch, runner)

    assert runner.run_gate(SMALL, integration=False, ci=ci) == 1

    assert machine.started == SMALL
    summary = capsys.readouterr().out.split("=" * 70)[-1]
    assert f"  - {failing}\n" in summary
    assert not [root for root in SMALL if root != failing and root in summary]


@pytest.mark.parametrize(("ci", "expected"), [(True, 1), (False, 0)])
def test_a_suite_that_collects_nothing_fails_only_the_package_job(
    runner, monkeypatch, ci: bool, expected: int
) -> None:
    """pytest exits 5. The package job runs whole suites, so an empty one is a fault."""
    Machine({SMALL[1]: 5}).install(monkeypatch, runner)
    assert runner.run_gate(SMALL, integration=False, ci=ci) == expected


def test_a_declared_known_failure_still_fails_the_package_job(
    runner, monkeypatch
) -> None:
    node = f"{SMALL[0]}/test_index.py::test_x"
    Machine({SMALL[0]: 1}).install(monkeypatch, runner)
    monkeypatch.setattr(
        runner, "failing_node_ids", lambda _xml, root: [node] * (root == SMALL[0])
    )
    monkeypatch.setattr(
        runner, "declared_failures", lambda: [types.SimpleNamespace(node_id=node)]
    )

    assert runner.run_gate(SMALL, integration=False) == 0
    assert runner.run_gate(SMALL, integration=False, ci=True) == 1


def test_each_suite_is_printed_as_one_block(runner, monkeypatch, capsys) -> None:
    monkeypatch.setenv("TEST_CPUS", "4")
    Machine({SMALL[2]: 1}, newest_first=True).install(monkeypatch, runner)

    runner.run_gate(SMALL, integration=False)

    out = capsys.readouterr().out
    for root in SMALL:
        lines = "".join(f"{root} line {n}\n" for n in range(3))
        assert lines in out, f"the output of {root} was split up"
        assert out.index(f"started {root}") < out.index(lines)
    assert f"=== {SMALL[2]}: FAILED (exit 1) after 0 s ===" in out


def test_a_limit_of_one_shows_output_as_it_is_produced(runner, monkeypatch) -> None:
    """A suite that inherits stdout is visible while it runs, which a log is not."""
    monkeypatch.setenv("TEST_CPUS", "1")
    machine = Machine().install(monkeypatch, runner)

    runner.run_gate(SMALL, integration=False)

    assert machine.peak == 1
    assert [suite.stdout for suite in machine.suites] == [None] * len(SMALL)


def test_the_result_does_not_depend_on_which_suite_finishes_first(
    runner, monkeypatch, capsys
) -> None:
    monkeypatch.setenv("TEST_CPUS", "4")
    codes = {SMALL[1]: 1, SMALL[3]: 2}
    seen = []
    for newest_first in (False, True):
        Machine(codes, newest_first).install(monkeypatch, runner)
        code = runner.run_gate(SMALL, integration=False)
        report = json.loads((runner.REPORT_DIR / "run_all_tests.json").read_text())
        roots = [(r["root"], r["exitCode"]) for r in report["roots"]]
        summary = capsys.readouterr().out.split("=" * 70)[-1]
        seen.append((code, roots, report["unexplainedRoots"], summary))

    assert seen[0] == seen[1]
    assert [root for root, _ in seen[0][1]] == SMALL


@pytest.mark.parametrize("value", ["0", "-2", "1.5", "all"])
def test_an_invalid_limit_stops_the_run(runner, monkeypatch, value: str) -> None:
    monkeypatch.setenv("TEST_CPUS", value)
    machine = Machine().install(monkeypatch, runner)

    with pytest.raises(SystemExit, match="TEST_CPUS"):
        runner.run_gate(SMALL, integration=False)
    assert not machine.suites


@pytest.mark.parametrize("name", ["PYTEST_WORKERS", "PYTEST_XDIST"])
@pytest.mark.parametrize("flags", [[], ["--ci"]])
def test_a_worker_variable_with_no_effect_is_refused(
    runner, monkeypatch, name: str, flags: list[str]
) -> None:
    """Ignoring it would leave somebody believing a run is capped when it is not."""
    monkeypatch.setenv(name, "4")
    monkeypatch.setattr(sys, "argv", ["run_all_tests.py", *flags])
    machine = Machine().install(monkeypatch, runner)

    with pytest.raises(SystemExit, match=f"{name}.*TEST_CPUS"):
        runner.main()
    assert not machine.suites


def test_an_old_worker_variable_is_accepted_beside_the_limit(
    runner, monkeypatch
) -> None:
    """`make premerge TEST_CPUS=4 PYTEST_XDIST="-n 4"` caps the Terraform tests too."""
    monkeypatch.setattr(runner, "discover_test_roots", lambda: set(runner.RUN_ROOTS))
    monkeypatch.setattr(sys, "argv", ["run_all_tests.py", "--ci"])
    monkeypatch.setenv("PYTEST_XDIST", "-n 4")
    monkeypatch.setenv("TEST_CPUS", "4")
    machine = Machine().install(monkeypatch, runner)

    assert runner.main() == 0
    assert machine.suites


def test_an_interrupted_run_leaves_no_suite_running(runner, monkeypatch) -> None:
    monkeypatch.setenv("TEST_CPUS", "3")
    machine = Machine().install(monkeypatch, runner)

    def interrupt(_seconds: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(runner.time, "sleep", interrupt)
    monkeypatch.setattr(runner, "_STOP_GRACE_SECONDS", 0)
    with pytest.raises(KeyboardInterrupt):
        runner.run_gate(SMALL, integration=False)

    assert machine.started == SMALL[:3]
    assert all(suite.terminated for suite in machine.suites)


def test_a_suite_that_ignores_the_first_signal_is_killed_and_reaped(
    runner, monkeypatch
) -> None:
    monkeypatch.setattr(runner, "_STOP_GRACE_SECONDS", 0)
    polite, stubborn = (Suite(["pytest", root], stdout=None) for root in SMALL[:2])
    stubborn.ignores_terminate = True

    runner._stop([polite, stubborn])

    assert polite.terminated and not polite.killed
    assert stubborn.killed
    assert polite.reaped and stubborn.reaped


def test_the_package_job_starts_exactly_the_suites_no_tree_measures(
    runner, monkeypatch
) -> None:
    """`ci_roots` is what the CI-coverage check credits, so `--ci` has to run it."""
    # The real discovery walks the whole checkout, node_modules included.
    monkeypatch.setattr(runner, "discover_test_roots", lambda: set(runner.RUN_ROOTS))
    monkeypatch.setattr(sys, "argv", ["run_all_tests.py", "--ci"])
    machine = Machine().install(monkeypatch, runner)

    assert runner.main() == 0

    assert sorted(machine.started) == sorted(runner.ci_roots(runner.RUN_ROOTS))
    assert "terraform/translator/tests" in machine.started


def test_the_integration_run_keeps_one_suite_at_a_time(runner, monkeypatch) -> None:
    """Those suites call real AWS, so they stay out of each other's way."""
    monkeypatch.setenv("TEST_CPUS", "8")
    monkeypatch.setattr(runner, "_PYTEST_WORKERS", "4")
    machine = Machine().install(monkeypatch, runner)
    alone = []
    end_one = machine.sleep
    monkeypatch.setattr(
        runner.time,
        "sleep",
        lambda seconds: (alone.append(len(machine.running)), end_one(seconds)),
    )

    assert runner.run_gate(SMALL, integration=True) == 0

    assert alone == [1] * len(SMALL)
    assert {suite.workers for suite in machine.suites} == {"4"}


def test_the_gitlab_job_shares_out_its_own_cpu_limit() -> None:
    """A pod sees every CPU of its node, so the runner cannot find the limit itself."""
    jobs = yaml.safe_load((REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"))
    variables = jobs["package_tests"]["variables"]
    assert variables["TEST_CPUS"] == variables["KUBERNETES_CPU_LIMIT"]


def test_each_gitlab_job_pins_xdist_auto_to_its_own_cpu_limit() -> None:
    """With psutil, `-n auto` counts the node's physical cores, not the pod's limit.

    So every GitLab job that sets PYTEST_XDIST_AUTO_NUM_WORKERS must set it to its own
    KUBERNETES_CPU_LIMIT, and the two jobs that run `-n auto` must set it (#3075).
    """
    jobs = yaml.safe_load((REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"))
    pinned = {
        name: job["variables"]
        for name, job in jobs.items()
        if isinstance(job, dict)
        and "PYTEST_XDIST_AUTO_NUM_WORKERS" in (job.get("variables") or {})
    }
    assert {"unit_tests", "terraform_checks"} <= set(pinned), sorted(pinned)
    for name, variables in pinned.items():
        assert (
            variables["PYTEST_XDIST_AUTO_NUM_WORKERS"]
            == variables["KUBERNETES_CPU_LIMIT"]
        ), name


def test_each_github_job_running_xdist_auto_pins_it_to_the_runner_size() -> None:
    """A hosted ubuntu-latest runner has 4 vCPUs but 2 physical cores (#3075)."""
    workflow = yaml.safe_load(
        (REPO_ROOT / ".github/workflows/developer-tests.yml").read_text(
            encoding="utf-8"
        )
    )
    pinned = {
        name: (job.get("env") or {}).get("PYTEST_XDIST_AUTO_NUM_WORKERS")
        for name, job in workflow["jobs"].items()
    }
    pinned = {name: value for name, value in pinned.items() if value is not None}
    assert pinned == {"unit_tests": "4", "terraform_checks": "4"}, pinned
