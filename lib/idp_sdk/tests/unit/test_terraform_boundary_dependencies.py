# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The rewrite of recorded dependencies that cross what the module still declares
(terraform_deploy.rewrite_boundary_dependencies), offline. The cycle it prevents
is reproduced with real binaries in
scripts/tests/test_terraform_stale_dependency_cycle.py."""

from __future__ import annotations

import json
from pathlib import Path

from idp_sdk._core import terraform_deploy as tf


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _root(tmp_path: Path, module_source: str = "./.idp-module") -> Path:
    _write(
        tmp_path / "main.tf",
        f'module "idp" {{\n  source = "{module_source}"\n}}\n'
        'resource "terraform_data" "own" {\n  input = 1\n}\n',
    )
    _write(
        tmp_path / ".idp-module" / "main.tf",
        'resource "aws_lambda_function" "f" {\n}\n'
        'data "aws_caller_identity" "me" {\n}\n'
        'module "workflowsstack" {\n  count  = 1\n  source = "./modules/workflowsstack"\n}\n',
    )
    _write(
        tmp_path / ".idp-module" / "modules" / "workflowsstack" / "main.tf",
        'resource "aws_lambda_permission" "p" {\n}\n',
    )
    return tmp_path


def test_declared_addresses_follow_local_module_calls(tmp_path):
    assert tf.declared_resource_addresses(_root(tmp_path)) == {
        "terraform_data.own",
        "module.idp.aws_lambda_function.f",
        "module.idp.data.aws_caller_identity.me",
        "module.idp.module.workflowsstack.aws_lambda_permission.p",
    }


def test_declared_addresses_are_unknown_for_a_remote_module(tmp_path):
    root = _root(tmp_path, module_source="https://example.com/idp.zip")
    assert tf.declared_resource_addresses(root) is None


def _state() -> dict:
    def res(module, rtype, name, deps):
        out = {"mode": "managed", "type": rtype, "name": name, "instances": []}
        if module:
            out["module"] = module
        out["instances"].append({"attributes": {}, "dependencies": list(deps)})
        return out

    return {
        "version": 4,
        "serial": 7,
        "lineage": "abc",
        "resources": [
            # Kept, depending on a kept function and on a sleep the module dropped.
            res(
                "module.idp.module.workflowsstack[0]",
                "aws_lambda_permission",
                "p",
                [
                    "module.idp.aws_lambda_function.f",
                    "module.idp.module.workflowsstack.time_sleep.old_iam",
                ],
            ),
            res(
                "module.idp", "aws_lambda_function", "f", ["module.idp.time_sleep.gone"]
            ),
            # Gone, depending on another gone resource and on a kept one.
            res(
                "module.idp",
                "time_sleep",
                "gone",
                [
                    "module.idp.aws_iam_role.gone_role",
                    "module.idp.aws_lambda_function.f",
                ],
            ),
            res("module.idp", "aws_iam_role", "gone_role", []),
        ],
    }


DECLARED = {
    "module.idp.aws_lambda_function.f",
    "module.idp.module.workflowsstack.aws_lambda_permission.p",
}


def test_no_recorded_dependency_crosses_the_boundary():
    state = _state()
    assert tf.strip_boundary_dependencies(state, DECLARED) == 3
    deps = {r["name"]: r["instances"][0]["dependencies"] for r in state["resources"]}
    assert deps == {
        "p": ["module.idp.aws_lambda_function.f"],
        "f": [],
        "gone": ["module.idp.aws_iam_role.gone_role"],
        "gone_role": [],
    }
    # A second pass finds nothing.
    assert tf.strip_boundary_dependencies(state, DECLARED) == 0


class FakeRunner:
    def __init__(self, state):
        self.state = state
        self.pushed = None

    def state_pull(self):
        return json.loads(json.dumps(self.state))

    def state_push(self, path):
        assert Path(path).stat().st_mode & 0o077 == 0
        self.pushed = json.loads(Path(path).read_text())


def _declared_root(tmp_path: Path) -> Path:
    _write(
        tmp_path / "main.tf",
        'module "idp" {\n  source = "./.idp-module"\n}\n',
    )
    _write(
        tmp_path / ".idp-module" / "main.tf",
        'resource "aws_lambda_function" "f" {\n}\n'
        'module "workflowsstack" {\n  source = "./modules/workflowsstack"\n}\n',
    )
    _write(
        tmp_path / ".idp-module" / "modules" / "workflowsstack" / "main.tf",
        'resource "aws_lambda_permission" "p" {\n}\n',
    )
    return tmp_path


def test_rewrite_pushes_the_rewritten_state_with_a_higher_serial(tmp_path):
    root = _declared_root(tmp_path)
    runner = FakeRunner(_state())
    assert tf.rewrite_boundary_dependencies(runner, root) == 3
    assert runner.pushed["serial"] == 8
    assert runner.pushed["lineage"] == "abc"
    assert not (root / tf.DEPENDENCY_REWRITE_FILE).exists()


def test_rewrite_pushes_nothing_when_nothing_crosses(tmp_path):
    root = _declared_root(tmp_path)
    state = _state()
    tf.strip_boundary_dependencies(state, DECLARED)
    runner = FakeRunner(state)
    assert tf.rewrite_boundary_dependencies(runner, root) == 0
    assert runner.pushed is None


def test_rewrite_pushes_nothing_without_state(tmp_path):
    runner = FakeRunner({})
    assert tf.rewrite_boundary_dependencies(runner, _declared_root(tmp_path)) == 0
    assert runner.pushed is None
