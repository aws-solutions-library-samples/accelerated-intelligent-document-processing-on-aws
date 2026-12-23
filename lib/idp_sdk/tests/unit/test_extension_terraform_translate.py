# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The extension translator call (``extension_terraform.translate_template``), which
``idp-cli publish --terraform`` and ``idp-feature-cli publish --terraform`` share."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from idp_sdk import IDPClient
from idp_sdk._core import extension_terraform as ext


def _writes_module(seen=None, stdout="warning: w\nwrote m\n"):
    def run(cmd, env, **kwargs):
        if seen is not None:
            seen["cmd"], seen["env"] = cmd, env
        out = Path(cmd[cmd.index("--out") + 1])
        out.mkdir(parents=True)
        (out / "idp-terraform.json").write_text("{}")
        return subprocess.CompletedProcess(cmd, 0, stdout, "")

    return run


def test_the_translator_runs_in_extension_mode(tmp_path, monkeypatch):
    seen: dict = {}
    monkeypatch.setattr(subprocess, "run", _writes_module(seen))
    logged: list[str] = []
    out = ext.translate_template(
        tmp_path, tmp_path / "t.yaml", tmp_path / "m", offline=True, log=logged.append
    )
    assert out == tmp_path / "m"
    assert seen["cmd"][1:4] == ["-m", "idp_tf.cli", str(tmp_path / "t.yaml")]
    assert "--extension" in seen["cmd"] and "--offline" in seen["cmd"]
    assert seen["env"]["PYTHONPATH"].startswith(
        str(tmp_path / "terraform" / "translator")
    )
    assert logged == ["warning: w"]


def test_a_published_template_is_translated_online(tmp_path, monkeypatch):
    seen: dict = {}
    monkeypatch.setattr(subprocess, "run", _writes_module(seen))
    ext.translate_template(tmp_path, tmp_path / "t.yaml", tmp_path / "m")
    assert "--offline" not in seen["cmd"]


def test_an_earlier_output_is_replaced(tmp_path, monkeypatch):
    stale = tmp_path / "m" / "stale.tf"
    stale.parent.mkdir()
    stale.write_text("old")
    monkeypatch.setattr(subprocess, "run", _writes_module())
    ext.translate_template(tmp_path, tmp_path / "t.yaml", tmp_path / "m")
    assert not stale.exists()


def test_a_translator_failure_carries_its_message(tmp_path, monkeypatch):
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, env, **kw: subprocess.CompletedProcess(
            cmd, 1, "", "There are unpublished metrics.\ntranslation failed: Strays"
        ),
    )
    with pytest.raises(ext.ExtensionTerraformError) as caught:
        ext.translate_template(tmp_path, tmp_path / "t.yaml", tmp_path / "m")
    assert "Strays" in str(caught.value)
    assert "unpublished metrics" not in str(caught.value)


def test_a_translator_that_writes_no_manifest_is_a_failure(tmp_path, monkeypatch):
    def run(cmd, env, **kwargs):
        Path(cmd[cmd.index("--out") + 1]).mkdir(parents=True)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(ext.ExtensionTerraformError, match="no idp-terraform.json"):
        ext.translate_template(tmp_path, tmp_path / "t.yaml", tmp_path / "m")


def test_the_operation_is_the_same_translation(tmp_path, monkeypatch):
    seen: dict = {}
    monkeypatch.setattr(subprocess, "run", _writes_module(seen))
    out = IDPClient(region="us-west-2").terraform.translate_extension_template(
        str(tmp_path), str(tmp_path / "t.yaml"), str(tmp_path / "m")
    )
    assert out == tmp_path / "m" and "--extension" in seen["cmd"]
