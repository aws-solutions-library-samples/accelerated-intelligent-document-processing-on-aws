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
        self.pushed_from = Path(path)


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
    # The copy of the state is written outside the deployment directory, and gone.
    assert root not in runner.pushed_from.parents
    assert not runner.pushed_from.exists()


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


def test_a_removed_resource_that_acts_keeps_its_order_against_kept_ones():
    """A removed resource whose delete does something (here an inline policy) keeps
    its record of the kept role, so its delete still comes before the role's
    destroy. Only inert removals lose theirs."""
    state = {
        "resources": [
            {
                "module": "module.idp",
                "mode": "managed",
                "type": "aws_iam_role_policy",
                "name": "old_policy",
                "instances": [
                    {
                        "dependencies": [
                            "module.idp.aws_iam_role.kept",
                            "module.idp.x.gone",
                        ]
                    }
                ],
            },
            {
                "module": "module.idp",
                "mode": "managed",
                "type": "aws_lambda_invocation",
                "name": "old_cr",
                "instances": [{"dependencies": ["module.idp.aws_iam_role.kept"]}],
            },
        ]
    }
    declared = {"module.idp.aws_iam_role.kept"}
    forgotten = {"module.idp.aws_lambda_invocation.old_cr"}
    assert tf.strip_boundary_dependencies(state, declared, forgotten) == 1
    policy, cr = state["resources"]
    assert policy["instances"][0]["dependencies"] == [
        "module.idp.aws_iam_role.kept",
        "module.idp.x.gone",
    ]
    # Forgotten: its forget changes nothing in AWS.
    assert cr["instances"][0]["dependencies"] == []


def test_removed_blocks_are_read_as_forgotten(tmp_path):
    _write(tmp_path / "main.tf", 'module "idp" {\n  source = "./.idp-module"\n}\n')
    _write(
        tmp_path / ".idp-module" / "removed.tf",
        "removed {\n  from = module.patternstack.aws_lambda_invocation.x[0]\n\n"
        "  lifecycle {\n    destroy = false\n  }\n}\n",
    )
    found = tf.configuration_addresses(tmp_path)
    assert found is not None
    assert found[1] == {"module.idp.module.patternstack.aws_lambda_invocation.x"}


def test_a_remote_module_is_logged_and_left_alone(tmp_path, caplog):
    root = _root(tmp_path, module_source="https://example.com/idp.zip")
    runner = FakeRunner(_state())
    with caplog.at_level("INFO"):
        assert tf.rewrite_boundary_dependencies(runner, root) == 0
    assert runner.pushed is None
    assert "Not rewriting the recorded dependencies" in caplog.text


def _installed_root(tmp_path: Path) -> Path:
    """A root that calls the module from a remote source, as a root configuration
    of its own does, with the module where `terraform init` installed it."""
    _write(
        tmp_path / "main.tf",
        'module "idp" {\n  source = "s3::https://s3-us-east-1.amazonaws.com/b/idp.zip"\n}\n',
    )
    installed = tmp_path / ".terraform" / "modules" / "idp"
    _write(
        installed / "main.tf",
        'resource "aws_lambda_function" "f" {\n}\n'
        'module "workflowsstack" {\n  source = "./modules/workflowsstack"\n}\n',
    )
    _write(
        installed / "modules" / "workflowsstack" / "main.tf",
        'resource "aws_lambda_permission" "p" {\n}\n',
    )
    _write(
        tmp_path / ".terraform" / "modules" / "modules.json",
        json.dumps(
            {
                "Modules": [
                    {"Key": "", "Source": "", "Dir": "."},
                    {
                        "Key": "idp",
                        "Source": "s3::https://s3-us-east-1.amazonaws.com/b/idp.zip",
                        "Dir": ".terraform/modules/idp",
                    },
                    {
                        "Key": "idp.workflowsstack",
                        "Source": "./modules/workflowsstack",
                        "Dir": ".terraform/modules/idp/modules/workflowsstack",
                    },
                ]
            }
        ),
    )
    return tmp_path


def test_declared_addresses_follow_a_remote_module_terraform_init_installed(tmp_path):
    assert tf.declared_resource_addresses(_installed_root(tmp_path)) == DECLARED


def test_rewrite_follows_a_remote_module_terraform_init_installed(tmp_path):
    runner = FakeRunner(_state())
    assert tf.rewrite_boundary_dependencies(runner, _installed_root(tmp_path)) == 3
    assert runner.pushed["serial"] == 8


def test_a_dry_run_counts_without_pushing(tmp_path):
    runner = FakeRunner(_state())
    root = _installed_root(tmp_path)
    assert tf.rewrite_boundary_dependencies(runner, root, push=False) == 3
    assert runner.pushed is None


def test_installed_modules_without_a_record_is_empty(tmp_path):
    assert tf.installed_modules(tmp_path) == {}


class TestRewriteDependenciesOperation:
    def _run(self, monkeypatch, root, state, apply):
        from idp_sdk import IDPClient

        runner = FakeRunner(state)
        monkeypatch.setattr(tf, "TerraformRunner", lambda binary, directory: runner)
        result = IDPClient(region="us-west-2").terraform.rewrite_dependencies(
            str(root), apply=apply
        )
        return result, runner

    def test_a_dry_run_reports_and_pushes_nothing(self, monkeypatch, tmp_path):
        result, runner = self._run(
            monkeypatch, _installed_root(tmp_path), _state(), False
        )
        assert result.ok and not result.applied
        assert result.details["removedDependencies"] == 3
        assert result.changes == [
            "remove 3 recorded dependencies on resources the configuration no "
            "longer declares"
        ]
        assert runner.pushed is None

    def test_apply_pushes_the_rewritten_state(self, monkeypatch, tmp_path):
        result, runner = self._run(
            monkeypatch, _installed_root(tmp_path), _state(), True
        )
        assert result.ok and result.applied
        assert runner.pushed["serial"] == 8

    def test_nothing_to_rewrite_says_the_cycle_has_another_cause(
        self, monkeypatch, tmp_path
    ):
        state = _state()
        tf.strip_boundary_dependencies(state, DECLARED)
        result, runner = self._run(monkeypatch, _installed_root(tmp_path), state, True)
        assert result.ok and not result.applied and not result.changes
        assert any("another cause" in n for n in result.notes)
        assert runner.pushed is None

    def test_an_uninstalled_remote_module_is_refused(self, monkeypatch, tmp_path):
        root = _root(tmp_path, module_source="https://example.com/idp.zip")
        result, runner = self._run(monkeypatch, root, _state(), True)
        assert not result.ok
        assert "terraform init" in result.findings[0]
        assert runner.pushed is None
