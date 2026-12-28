# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The hook-only policy the web UI reads is what the library says now (#2611).

``scripts/generate_hook_only_policy.py`` writes
``idp_common.config.hook_only.hook_only_policy_as_dict()`` to
``src/ui/src/constants/hook-only-policy.json``. The Configuration page restricts
model choices and turns features off from that file, so a stale copy would make the
page and the save-time check disagree.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
GENERATOR = REPO / "scripts" / "generate_hook_only_policy.py"

pytestmark = pytest.mark.unit


def _generator():
    spec = importlib.util.spec_from_file_location(
        "generate_hook_only_policy", GENERATOR
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_committed_policy_file_is_current():
    generator = _generator()
    assert generator.main(["--check"]) == 0, (
        "Regenerate with: python3 scripts/generate_hook_only_policy.py"
    )
    policy = json.loads(generator.TARGET.read_text())
    assert policy["setting"] == "model_routing.require_lambda_hook"
    assert policy["lambdaHookModel"] == "LambdaHook"
    assert policy["hookableSettings"] and policy["refusedFeatures"]


def test_a_stale_file_fails_the_check_and_is_rewritten(tmp_path, monkeypatch, capsys):
    generator = _generator()
    stale = tmp_path / "hook-only-policy.json"
    stale.write_text("{}\n")
    monkeypatch.setattr(generator, "TARGET", stale)
    monkeypatch.setattr(generator, "REPO_ROOT", tmp_path)
    assert generator.main(["--check"]) == 1
    assert "is stale" in capsys.readouterr().err
    assert generator.main([]) == 0
    assert "wrote" in capsys.readouterr().out
    assert generator.main(["--check"]) == 0
    assert json.loads(stale.read_text()) == json.loads(generator.render())
