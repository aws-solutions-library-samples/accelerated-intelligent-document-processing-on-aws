# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The data generator feature's ``DockerBuildRun``: its template half.

Issue #1824. The feature (``feature-platform/idp-data-generator``) builds its
AgentCore Runtime image during deployment with CodeBuild, and its ``DockerBuildRun``
custom resource starts that build and answers CloudFormation when the image is in
ECR. The behaviour is tested beside its handler; this file pins the template half,
which no handler test can see:

* the resource's service-token function is built from the feature's own handler;
* that handler polls through crhelper and can schedule its own polls;
* its EventBridge grant is limited to what the polls need.

The host's two build resources this file also covered (the unified pattern's and
the multi-document-discovery stack's ``DockerBuildRun``) are gone: their functions
are container images built when the release is published and copied into the
stack by the root's image bootstrap. ``scripts/tests/test_pattern_stack_images.py``
pins that no CodeBuild project, ECR repository or build custom resource is left in
those stacks.

The template is read through the repository's CloudFormation-tolerant YAML loader,
loaded by path.
"""

from __future__ import annotations

import functools
import importlib.util
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CFN_YAML = _REPO_ROOT / "lib" / "idp_sdk" / "idp_sdk" / "_core" / "cfn_yaml.py"

_FEATURE_DIR = _REPO_ROOT / "feature-platform" / "idp-data-generator"

#: Every stack with a DockerBuildRun.
ALL_TEMPLATES = {"idp-data-generator": _FEATURE_DIR / "template.yaml"}


@functools.lru_cache(maxsize=None)
def _cfn_yaml() -> Any:
    spec = importlib.util.spec_from_file_location("_cfn_yaml_for_wiring", _CFN_YAML)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@functools.lru_cache(maxsize=None)
def _resources(name: str) -> dict:
    text = ALL_TEMPLATES[name].read_text(encoding="utf-8")
    return (_cfn_yaml().load_cfn_yaml(text) or {})["Resources"]


def _build_run(name: str) -> dict:
    resource = _resources(name)["DockerBuildRun"]
    assert resource["Type"] in ("Custom::CodeBuildRun", "Custom::DockerBuild")
    return resource


def _service_token_function(name: str) -> tuple[str, dict]:
    token = _build_run(name)["Properties"]["ServiceToken"]
    logical_id = token["!GetAtt"].split(".")[0]
    return logical_id, _resources(name)[logical_id]


def _role_statements(name: str) -> list[dict]:
    _, function = _service_token_function(name)
    role_id = function["Properties"]["Role"]["!GetAtt"].split(".")[0]
    role = _resources(name)[role_id]
    statements = []
    for policy in role["Properties"]["Policies"]:
        statements.extend(policy["PolicyDocument"]["Statement"])
    return statements


def _grants(statements: list[dict], action: str) -> list[Any]:
    found = []
    for statement in statements:
        actions = statement.get("Action")
        actions = [actions] if isinstance(actions, str) else actions or []
        if statement.get("Effect") == "Allow" and action in actions:
            found.append(statement["Resource"])
    return found


# --------------------------------------------------------------------------- #
# The data generator feature (feature-platform/idp-data-generator)
#
# It runs the same build-and-wait job, but as an independent feature stack it
# keeps its own handler inside its own directory: a feature is versioned and
# published as its own artifact, so a handler taken from the host's src/ would
# change the feature's code without a feature version bump. That handler polls
# through crhelper like the host's. It has no rollback shortcut, because its
# image is tagged `latest` and the AgentCore runtime re-pulls `latest` on every
# update, so rebuilding on rollback is what restores the previous image.
# --------------------------------------------------------------------------- #


def test_the_feature_handler_lives_inside_the_feature():
    _, function = _service_token_function("idp-data-generator")
    resolved = (_FEATURE_DIR / function["Properties"]["CodeUri"]).resolve()

    assert resolved == (_FEATURE_DIR / "docker_build_lambda").resolve()
    assert resolved.is_relative_to(_FEATURE_DIR.resolve())


def test_the_feature_handler_polls_through_crhelper():
    _, function = _service_token_function("idp-data-generator")
    handler_dir = _FEATURE_DIR / function["Properties"]["CodeUri"]
    requirements = (handler_dir / "requirements.txt").read_text(encoding="utf-8")
    source = (handler_dir / "index.py").read_text(encoding="utf-8")

    assert any(line.startswith("crhelper") for line in requirements.splitlines())
    assert "@HELPER.poll_create" in source and "@HELPER.poll_update" in source


def test_the_feature_handler_can_schedule_its_own_polls():
    statements = _role_statements("idp-data-generator")

    assert _grants(statements, "events:PutRule") == [
        {
            "!Sub": "arn:${AWS::Partition}:events:${AWS::Region}:${AWS::AccountId}"
            ":rule/DockerBuildRun*"
        }
    ]
    assert _grants(statements, "lambda:AddPermission")


def test_the_feature_can_only_grant_eventbridge_invoke():
    statements = [
        s
        for s in _role_statements("idp-data-generator")
        if "lambda:AddPermission" in (s.get("Action") or [])
    ]

    assert len(statements) == 1
    assert statements[0]["Condition"] == {
        "StringEquals": {"lambda:Principal": {"!Sub": "events.${AWS::URLSuffix}"}}
    }
