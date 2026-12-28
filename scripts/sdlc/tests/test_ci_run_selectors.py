# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The autouse fixture in conftest.py must clear every variable that selects a
scheduled run, or a schedule's own variable leaks into the fast-check jobs that
run these tests and makes them act as that scheduled run."""

import ast
import importlib.util
import os
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
GITLAB_CI = HERE.parents[2] / ".gitlab-ci.yml"


def _read_selectors():
    # Read the tuple from this directory's conftest by path: a sibling test tree
    # has its own conftest, so `from conftest import` can resolve to the wrong one.
    tree = ast.parse((HERE / "conftest.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            getattr(t, "id", None) == "CI_RUN_SELECTORS" for t in node.targets
        ):
            return tuple(ast.literal_eval(node.value))
    raise AssertionError("CI_RUN_SELECTORS not found in conftest.py")


CI_RUN_SELECTORS = _read_selectors()


def _conftest():
    # Loaded by path under a private name, for _read_selectors' reason.
    spec = importlib.util.spec_from_file_location(
        "_sdlc_tests_conftest_under_test", HERE / "conftest.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SCHEDULED = re.compile(r'\$CI_PIPELINE_SOURCE\s*==\s*"schedule"')
IDP_VARIABLE = re.compile(r"\$\{?(IDP_[A-Z0-9_]+)")


def schedule_selectors() -> set:
    """Every IDP_ variable read on a rule line that also tests for a scheduled
    pipeline, in any order and alongside any other condition."""
    found = set()
    for line in GITLAB_CI.read_text(encoding="utf-8").splitlines():
        if SCHEDULED.search(line):
            found |= set(IDP_VARIABLE.findall(line))
    return found


def test_the_pattern_finds_the_schedules_it_was_written_for():
    found = schedule_selectors()
    assert {"IDP_RUN_PROBES", "IDP_RUN_TERRAFORM_UPGRADE"} <= found, found


def test_a_selector_is_found_in_any_condition_order(tmp_path, monkeypatch):
    ci = tmp_path / ".gitlab-ci.yml"
    ci.write_text(
        '    - if: $IDP_FOO =~ /true/i && $CI_PIPELINE_SOURCE == "schedule"\n'
        '    - if: $CI_PIPELINE_SOURCE == "schedule" && $CI_COMMIT_REF_NAME == "x"'
        " && ${IDP_BAR}\n"
        "    - if: $IDP_NOT_A_SELECTOR\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(__import__(__name__), "GITLAB_CI", ci)
    assert schedule_selectors() == {"IDP_FOO", "IDP_BAR"}


def test_every_schedule_selector_is_cleared_for_tests():
    conftest = _conftest()
    found = schedule_selectors()
    cleared = set(conftest.inherited_run_selectors({name: "x" for name in found}))
    missing = (found - cleared) | (found - set(CI_RUN_SELECTORS))
    assert not missing, (
        f"add {sorted(missing)} to CI_RUN_SELECTORS in scripts/sdlc/tests/conftest.py"
    )


def test_a_variable_only_a_schedule_carries_is_cleared_by_its_prefix():
    # A schedule's variables are GitLab project settings, not in this tree, so no
    # list derived from the tree can name them all. IDP_TERRAFORM_VPC was such a
    # variable: no rule in .gitlab-ci.yml reads it, only the drivers do.
    conftest = _conftest()
    environ = {
        "IDP_TERRAFORM_VPC": "true",
        "IDP_A_SCHEDULE_VARIABLE_NOT_YET_WRITTEN": "true",
        "CI_PIPELINE_SOURCE": "schedule",
        "CI_JOB_ID": "1",
        "PATH": "/usr/bin",
    }
    assert conftest.inherited_run_selectors(environ) == [
        "CI_PIPELINE_SOURCE",
        "IDP_A_SCHEDULE_VARIABLE_NOT_YET_WRITTEN",
        "IDP_TERRAFORM_VPC",
    ]


def test_a_schedule_variable_does_not_reach_a_test():
    for name in CI_RUN_SELECTORS:
        assert name not in os.environ, name
    leaked = [name for name in os.environ if name.startswith("IDP_")]
    assert not leaked, leaked
