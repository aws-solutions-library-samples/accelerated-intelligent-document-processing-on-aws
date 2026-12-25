# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The publisher runs the linter versions the repository pins, or says it cannot.

The publish lint steps run the same checks as CI, and both linters' verdicts
depend on their version. The publisher used to run whichever `ruff` was first on
PATH, so a newer one failed a tree CI passes, and to print "cfn-lint not
installed, skipping" and report success. These tests drive the resolution with
fake `subprocess`/`shutil` modules: no linter, `uv` or network is needed.
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from rich.console import Console

from idp_sdk._core import publish as publish_mod
from idp_sdk._core.publish import IDPPublisher

pytestmark = pytest.mark.unit

REPO_MAKEFILE = Path(__file__).resolve().parents[4] / "Makefile"
RUFF_PIN = "0.15.13"
_ORIGINAL_PYTHON = os.environ.get("PYTHON")
CFN_PIN = "1.51.0"


class _Completed:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class _Host:
    """A fake host: which tools are on PATH at which version, and what uv provides.

    Installed as the `subprocess` and `shutil` names `publish.py` sees, so nothing
    outside it changes for the duration of a test.
    """

    def __init__(self, on_path=None, uv=False, uv_versions=None, lint_rc=0):
        self.on_path = dict(on_path or {})  # tool -> version
        self.uv = uv
        self.uv_versions = dict(uv_versions or {})  # package==pin -> version
        self.lint_rc = lint_rc
        self.calls = []

    # shutil
    def which(self, name):
        if name == "uv":
            return "/usr/local/bin/uv" if self.uv else None
        return f"/usr/local/bin/{name}" if name in self.on_path else None

    # subprocess
    def run(self, cmd, **kwargs):
        cmd = list(cmd)
        self.calls.append(cmd)
        if cmd[-1] == "--version":
            if cmd[0] == "uv":
                spec = cmd[cmd.index("--from") + 1]
                version = self.uv_versions.get(spec)
                if version is None:
                    return _Completed(returncode=2, stderr="network unavailable")
                return _Completed(stdout=f"{cmd[-2]} {version}\n")
            return _Completed(stdout=f"{cmd[0]} {self.on_path[cmd[0]]}\n")
        return _Completed(returncode=self.lint_rc)

    def __getattr__(self, name):
        return getattr(subprocess, name, None) or getattr(shutil, name)


def _install(monkeypatch, host):
    shutil_shim = type("S", (), {"which": staticmethod(host.which)})()
    monkeypatch.setattr(publish_mod, "shutil", shutil_shim)
    monkeypatch.setattr(publish_mod, "subprocess", host)


def _publisher():
    pub = IDPPublisher(verbose=False)
    pub.console = Console(file=io.StringIO(), width=300, no_color=True)
    return pub


def _text(pub):
    return pub.console.file.getvalue()


def _repo_with_pins(root):
    (root / "Makefile").write_text(
        f"RUFF_VERSION := {RUFF_PIN}\nCFN_LINT_VERSION := {CFN_PIN}\n"
    )
    (root / ".aws-sam").mkdir()
    (root / ".aws-sam" / "idp-main.yaml").write_text("Resources: {}\n")


def _lint_calls(host):
    return [c for c in host.calls if c[-1] != "--version"]


# --- the pin source ---------------------------------------------------------


def test_the_pins_are_read_from_the_repository_makefile():
    """Read from the real Makefile, so a renamed variable fails here, not in a publish."""
    ruff = publish_mod.read_makefile_pin("RUFF_VERSION", str(REPO_MAKEFILE))
    cfn = publish_mod.read_makefile_pin("CFN_LINT_VERSION", str(REPO_MAKEFILE))
    assert ruff and ruff[0].isdigit(), ruff
    assert cfn and cfn[0].isdigit(), cfn


def test_no_makefile_means_no_pin(tmp_path):
    assert publish_mod.read_makefile_pin("RUFF_VERSION", str(tmp_path / "nope")) is None


# --- ruff -------------------------------------------------------------------


def test_the_pinned_ruff_on_path_is_used_as_is(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _repo_with_pins(tmp_path)
    host = _Host(on_path={"ruff": RUFF_PIN}, uv=True)
    _install(monkeypatch, host)

    pub = _publisher()
    assert pub._validate_python_linting() is True
    assert _lint_calls(host) == [["ruff", "check"], ["ruff", "format", "--check"]]


def test_a_newer_ruff_on_path_is_not_used(monkeypatch, tmp_path):
    """The release-validation case: PATH held a newer ruff than the pin."""
    monkeypatch.chdir(tmp_path)
    _repo_with_pins(tmp_path)
    host = _Host(
        on_path={"ruff": "0.17.5"},
        uv=True,
        uv_versions={f"ruff=={RUFF_PIN}": RUFF_PIN},
    )
    _install(monkeypatch, host)

    pub = _publisher()
    assert pub._validate_python_linting() is True
    uv_ruff = ["uv", "tool", "run", "--from", f"ruff=={RUFF_PIN}", "ruff"]
    assert _lint_calls(host) == [
        [*uv_ruff, "check"],
        [*uv_ruff, "format", "--check"],
    ]
    assert "PATH has 0.17.5" in _text(pub)


def test_a_mismatch_uv_cannot_fix_refuses_and_names_both_versions(
    monkeypatch, tmp_path
):
    monkeypatch.chdir(tmp_path)
    _repo_with_pins(tmp_path)
    host = _Host(on_path={"ruff": "0.17.5"}, uv=True, uv_versions={})
    _install(monkeypatch, host)

    pub = _publisher()
    assert pub._validate_python_linting() is False
    assert _lint_calls(host) == []
    text = _text(pub)
    assert RUFF_PIN in text and "0.17.5" in text
    assert "RUFF_VERSION in the Makefile" in text
    assert "--lint off" in text


def test_without_a_pin_the_ruff_on_path_is_used(monkeypatch, tmp_path):
    """No Makefile in the working directory: nothing to honour, so PATH is used."""
    monkeypatch.chdir(tmp_path)
    host = _Host(on_path={"ruff": "0.17.5"})
    _install(monkeypatch, host)

    pub = _publisher()
    assert pub._validate_python_linting() is True
    assert _lint_calls(host) == [["ruff", "check"], ["ruff", "format", "--check"]]


# --- cfn-lint ---------------------------------------------------------------


def test_a_missing_cfn_lint_is_run_at_the_pin_through_uv(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _repo_with_pins(tmp_path)
    host = _Host(uv=True, uv_versions={f"cfn-lint=={CFN_PIN}": CFN_PIN})
    _install(monkeypatch, host)

    pub = _publisher()
    assert pub._validate_cfn_lint() is True
    assert _lint_calls(host) == [
        [
            "uv",
            "tool",
            "run",
            "--from",
            f"cfn-lint=={CFN_PIN}",
            "cfn-lint",
            ".aws-sam/idp-main.yaml",
        ]
    ]
    assert "1 templates checked" in _text(pub)


def test_a_cfn_lint_that_cannot_be_run_fails_the_step(monkeypatch, tmp_path):
    """Neither on PATH nor obtainable: the step fails rather than passing unrun."""
    monkeypatch.chdir(tmp_path)
    _repo_with_pins(tmp_path)
    host = _Host(uv=False)
    _install(monkeypatch, host)

    pub = _publisher()
    assert pub._validate_cfn_lint() is False
    assert _lint_calls(host) == []
    text = _text(pub)
    assert "cfn-lint is not installed" in text
    assert f"cfn-lint=={CFN_PIN}" in text
    assert "linting passed" not in text


def test_lint_off_still_skips_both_linters_without_resolving_them(
    monkeypatch, tmp_path
):
    monkeypatch.chdir(tmp_path)
    _repo_with_pins(tmp_path)
    host = _Host(uv=False)
    _install(monkeypatch, host)

    pub = _publisher()
    pub.lint_enabled = False
    assert pub._validate_python_linting() is True
    assert pub._validate_cfn_lint() is True
    assert host.calls == []


# --- the interpreter the makefile builds use --------------------------------


def _unset_python(monkeypatch):
    """Remove PYTHON for the test and restore the original state afterwards.

    `delenv` alone records nothing to undo when the variable was absent, so a
    value the code under test then writes would outlive the test and reach every
    later subprocess in the session. `setenv` first registers that undo.
    """
    monkeypatch.setenv("PYTHON", "placeholder")
    monkeypatch.delenv("PYTHON")


def test_this_interpreter_is_handed_to_makefile_builds(monkeypatch):
    _unset_python(monkeypatch)
    host = _Host()
    host.run = lambda cmd, **kw: _Completed(returncode=0)  # pip is present
    monkeypatch.setattr(publish_mod, "subprocess", host)

    pub = _publisher()
    pub._export_build_python()
    assert pub.tool_environment()["PYTHON"] == sys.executable
    # Handed to the tools the publish runs, not written into this process.
    assert "PYTHON" not in os.environ


def test_an_interpreter_without_pip_is_not_exported(monkeypatch):
    _unset_python(monkeypatch)
    host = _Host()
    host.run = lambda cmd, **kw: _Completed(returncode=1)  # no pip
    monkeypatch.setattr(publish_mod, "subprocess", host)

    pub = _publisher()
    pub._export_build_python()
    assert "PYTHON" not in os.environ
    assert "PYTHON" not in pub.tool_environment()
    assert "has no pip" in _text(pub)


def test_a_python_already_in_the_environment_is_respected(monkeypatch):
    monkeypatch.setenv("PYTHON", "/opt/python3.13/bin/python3")
    pub = _publisher()
    pub._export_build_python()
    assert os.environ["PYTHON"] == "/opt/python3.13/bin/python3"
    assert pub.tool_environment()["PYTHON"] == "/opt/python3.13/bin/python3"


def test_the_export_does_not_outlive_its_test():
    """Guards `_unset_python`: the tests above must not leak PYTHON (run in order)."""
    assert os.environ.get("PYTHON") in (None, _ORIGINAL_PYTHON)
