# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The autouse fixture in conftest.py must clear every variable that selects a
scheduled run, or a schedule's own variable leaks into the fast-check jobs that
run these tests and makes them act as that scheduled run."""

import ast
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

SCHEDULE_SELECTOR = re.compile(
    r'\$CI_PIPELINE_SOURCE == "schedule"'
    r'(?: && \$CI_COMMIT_BRANCH == "[^"]+")?'
    r" && \$(IDP_[A-Z_]+)"
)


def schedule_selectors() -> set:
    return set(SCHEDULE_SELECTOR.findall(GITLAB_CI.read_text(encoding="utf-8")))


def test_the_pattern_finds_the_schedules_it_was_written_for():
    found = schedule_selectors()
    assert {"IDP_RUN_PROBES", "IDP_RUN_TERRAFORM_UPGRADE"} <= found, found


def test_every_schedule_selector_is_cleared_for_tests():
    missing = schedule_selectors() - set(CI_RUN_SELECTORS)
    assert not missing, (
        f"add {sorted(missing)} to CI_RUN_SELECTORS in scripts/sdlc/tests/conftest.py"
    )


def test_a_schedule_variable_does_not_reach_a_test():
    import os

    for name in CI_RUN_SELECTORS:
        assert name not in os.environ, name
