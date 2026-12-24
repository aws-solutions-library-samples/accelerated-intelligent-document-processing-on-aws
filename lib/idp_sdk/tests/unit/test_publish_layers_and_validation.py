# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for `IDPPublisher`'s packaging checks, lint gates and main template.

The publisher builds no Lambda layer: every function is a container image, built
by the image stage (`idp_sdk/_core/images`) and pinned by digest. What lives here:

**The lint and syntax gates.** `_validate_python_syntax` gets a file with a real
`SyntaxError`. `_validate_python_linting` and `_validate_cfn_lint` get a
stand-in `subprocess` whose recorded argv lists are asserted on, because "which
command did it run" is the entire content of those methods — and because a gate
that runs the wrong command, or stops after the first of two, passes a broken
tree.

**The main template build.** `build_main_template` substitutes every token,
stamps the image digests into the main template and the nested copies `sam
build` made, refuses a template that still holds a token or a non-ASCII
character, and uploads both keys.
"""

from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
from pathlib import Path

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws
from rich.console import Console

from idp_sdk._core import publish as publish_mod
from idp_sdk._core.publish import IDPPublisher

_BUCKET = "artifacts-bucket"
_PREFIX = "idp"
_VERSION = "0.6.9"
_REGION = "us-east-1"


def _publisher(s3=None):
    pub = IDPPublisher(verbose=False)
    pub.bucket = _BUCKET
    pub.prefix = _PREFIX
    pub.version = _VERSION
    pub.prefix_and_version = f"{_PREFIX}/{_VERSION}"
    pub.main_template = "idp-main.yaml"
    pub.region = _REGION
    pub.console = Console(file=io.StringIO(), width=300, no_color=True)
    pub.s3_client = s3
    return pub


def _text(pub):
    return pub.console.file.getvalue()


def _write(root, rel_path, content="x\n"):
    path = root / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


class _Completed:
    """The three attributes `publish.py` reads off a `CompletedProcess`."""

    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class _SubprocessShim:
    """Stands in for the `subprocess` module as `publish.py` sees it.

    Installed as the module-level `subprocess` name rather than by patching the
    stdlib module itself, so nothing outside `publish.py` changes behaviour for
    the duration of a test. Unknown attributes fall through to the real module.
    """

    def __init__(self, handler):
        self._handler = handler
        self.calls = []

    def run(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        return self._handler(list(cmd))

    def __getattr__(self, name):
        return getattr(subprocess, name)


class _ShutilShim:
    """`shutil` with a fixed `which` answer; everything else is the real module."""

    def __init__(self, which_result):
        self._which_result = which_result

    def which(self, name):
        return self._which_result

    def __getattr__(self, name):
        return getattr(shutil, name)


# ---------------------------------------------------------------------------
# _verify_packaged_templates_exist
# ---------------------------------------------------------------------------


def test_packaged_template_verification_adds_only_components_that_lack_a_package(
    monkeypatch, tmp_path
):
    """The backfill skips `main`/`lib`, skips what is already queued, adds the rest.

    `main` and `lib` have no `packaged.yaml` by construction, so a check that did
    not special-case them would force a full rebuild on every single publish —
    the failure mode that looks like "smart detection does nothing".
    """
    monkeypatch.chdir(tmp_path)
    for component in (
        "nested/api-resolvers",
        "nested/multi-doc-discovery",
        "nested/workflows",
        "feature-platform/main-stack-extensions",
    ):
        _write(tmp_path, f"{component}/.aws-sam/packaged.yaml", "Resources: {}\n")
    # A decoy inside the right directory but under the wrong filename.
    _write(tmp_path, "patterns/unified/.aws-sam/packaged.yml", "Resources: {}\n")

    pending = [
        {
            "component": "nested/bedrockkb",
            "dependencies": ["nested/bedrockkb/src"],
            "changed_dependencies": ["nested/bedrockkb/src"],
            "checksum_file": "nested/bedrockkb/.checksum",
            "current_checksum": "seeded",
            "current_dep_checksums": {},
        }
    ]

    pub = _publisher()
    pub._verify_packaged_templates_exist(pending)

    assert [item["component"] for item in pending] == [
        "nested/bedrockkb",
        "patterns/unified",
    ]
    added = pending[1]
    assert added["changed_dependencies"] == ["packaged.yaml missing"]
    assert added["checksum_file"] == "patterns/unified/.checksum"
    assert added["current_checksum"]
    # The already-queued component was not duplicated or rewritten.
    assert pending[0]["current_checksum"] == "seeded"
    assert "patterns/unified/packaged.yaml missing" in _text(pub)


def test_packaged_template_verification_records_checksums_for_the_paths_it_finds(
    monkeypatch, tmp_path
):
    """The backfilled entry must carry usable checksums, or the retry is wasted.

    `update_component_checksum` writes whatever is in `current_dep_checksums`,
    so an entry with an empty map would persist a checksum describing nothing
    and the component would rebuild again on the next publish forever.
    """
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, "nested/bedrockkb/template.yaml", "Resources: {}\n")
    _write(tmp_path, "nested/bedrockkb/src/handler.py", "def h(): pass\n")

    pending = []
    _publisher()._verify_packaged_templates_exist(pending)

    bedrockkb = next(i for i in pending if i["component"] == "nested/bedrockkb")
    assert set(bedrockkb["current_dep_checksums"]) == {
        "nested/bedrockkb/src",
        "nested/bedrockkb/template.yaml",
    }
    assert all(len(v) == 64 for v in bedrockkb["current_dep_checksums"].values())
    # A component whose dependencies are entirely absent records none of them.
    unified = next(i for i in pending if i["component"] == "patterns/unified")
    assert unified["current_dep_checksums"] == {}


# ---------------------------------------------------------------------------
# _validate_python_syntax
# ---------------------------------------------------------------------------


def test_python_syntax_validation_accepts_a_tree_of_valid_modules(
    monkeypatch, tmp_path
):
    monkeypatch.chdir(tmp_path)
    _write(
        tmp_path, "src/lambda/one/index.py", "def handler(event, ctx):\n    return 1\n"
    )
    _write(tmp_path, "src/lambda/two/index.py", "import os\n\nVALUE = os.sep\n")
    _write(tmp_path, "src/lambda/two/notes.txt", "this is not python\n")

    assert _publisher()._validate_python_syntax("src") is True


def test_python_syntax_validation_reports_the_offending_file(monkeypatch, tmp_path):
    """The path has to be in the output or the operator cannot act on it.

    A real `SyntaxError` is used rather than a stubbed compiler: the value of
    this gate is that `sam build` would otherwise package the broken handler and
    the failure would surface as a Lambda import error after deployment.
    """
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, "src/lambda/good/index.py", "VALUE = 1\n")
    _write(tmp_path, "src/lambda/bad/index.py", "def broken(:\n    pass\n")

    pub = _publisher()
    assert pub._validate_python_syntax("src") is False

    text = _text(pub)
    assert os.path.join("src", "lambda", "bad", "index.py") in text
    assert "Python syntax error" in text


def test_python_syntax_validation_of_a_missing_directory_passes(monkeypatch, tmp_path):
    """`os.walk` over an absent path yields nothing, so the gate is vacuous there.

    Recorded because it means a typo in the directory name turns this gate off
    silently rather than failing.
    """
    monkeypatch.chdir(tmp_path)
    assert _publisher()._validate_python_syntax("no-such-directory") is True


# ---------------------------------------------------------------------------
# _validate_python_linting
# ---------------------------------------------------------------------------


def test_python_linting_runs_ruff_check_then_ruff_format_check(monkeypatch, tmp_path):
    """Both ruff invocations must run, in that order, with no extra arguments.

    These are the two commands CI's `lint-cicd` runs, and the publisher exists
    partly to catch locally what CI would otherwise catch after a push. A
    publisher that ran only `ruff check` would let a formatting failure through
    to CI.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(publish_mod, "shutil", _ShutilShim("/usr/local/bin/ruff"))
    shim = _SubprocessShim(lambda cmd: _Completed(returncode=0))
    monkeypatch.setattr(publish_mod, "subprocess", shim)

    pub = _publisher()
    assert pub._validate_python_linting() is True
    assert shim.calls == [["ruff", "check"], ["ruff", "format", "--check"]]
    assert "Python linting passed" in _text(pub)


def test_a_ruff_check_failure_stops_before_the_format_check(monkeypatch, tmp_path):
    """Short-circuiting is asserted through the recorded argv list.

    If the format check ran anyway its output would be appended to the report,
    and the operator would see two failures for one cause.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(publish_mod, "shutil", _ShutilShim("/usr/local/bin/ruff"))
    shim = _SubprocessShim(
        lambda cmd: _Completed(returncode=1, stdout="app.py:1:1: F401 unused import")
    )
    monkeypatch.setattr(publish_mod, "subprocess", shim)

    pub = _publisher()
    assert pub._validate_python_linting() is False
    assert shim.calls == [["ruff", "check"]]
    assert "F401 unused import" in _text(pub)


def test_a_format_check_failure_is_reported_separately_from_a_lint_failure(
    monkeypatch, tmp_path
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(publish_mod, "shutil", _ShutilShim("/usr/local/bin/ruff"))

    def handler(cmd):
        if cmd == ["ruff", "check"]:
            return _Completed(returncode=0)
        return _Completed(returncode=1, stdout="Would reformat: publish.py")

    shim = _SubprocessShim(handler)
    monkeypatch.setattr(publish_mod, "subprocess", shim)

    pub = _publisher()
    assert pub._validate_python_linting() is False
    assert len(shim.calls) == 2
    text = _text(pub)
    assert "formatting check failed" in text
    assert "Would reformat: publish.py" in text


def test_linting_is_skipped_entirely_when_disabled(monkeypatch, tmp_path):
    """`--no-lint` must not run ruff at all, not merely ignore its result."""
    monkeypatch.chdir(tmp_path)
    shim = _SubprocessShim(lambda cmd: _Completed(returncode=1))
    monkeypatch.setattr(publish_mod, "subprocess", shim)

    pub = _publisher()
    pub.lint_enabled = False
    assert pub._validate_python_linting() is True
    assert shim.calls == []


# ---------------------------------------------------------------------------
# _validate_cfn_lint
# ---------------------------------------------------------------------------


def _packaged_template_tree(root):
    """Packaged templates in the three places `_validate_cfn_lint` looks.

    Includes the decoys that must not be linted: a nested directory with no
    `.aws-sam`, and an `.aws-sam` holding a differently named yaml.
    """
    _write(root, ".aws-sam/idp-main.yaml", "Resources: {}\n")
    _write(root, "nested/api-resolvers/.aws-sam/packaged.yaml", "Resources: {}\n")
    _write(root, "nested/bedrockkb/.aws-sam/packaged.yaml", "Resources: {}\n")
    _write(root, "nested/multi-doc-discovery/template.yaml", "Resources: {}\n")
    _write(root, "nested/multi-doc-discovery/.aws-sam/build/template.yaml", "R: {}\n")
    _write(root, "patterns/unified/.aws-sam/packaged.yaml", "Resources: {}\n")


def test_cfn_lint_lints_the_packaged_templates_it_can_find_and_nothing_else(
    monkeypatch, tmp_path
):
    """Discovery is by exact packaged path, asserted against a tree with decoys.

    `nested/multi-doc-discovery` has an `.aws-sam` directory but no
    `packaged.yaml`, which is exactly the state a component in mid-build is in;
    linting its build-directory template instead would report errors about an
    intermediate artifact.
    """
    monkeypatch.chdir(tmp_path)
    _packaged_template_tree(tmp_path)
    shim = _SubprocessShim(lambda cmd: _Completed(returncode=0))
    monkeypatch.setattr(publish_mod, "subprocess", shim)
    monkeypatch.setattr(publish_mod, "shutil", _ShutilShim("/usr/local/bin/cfn-lint"))

    pub = _publisher()
    assert pub._validate_cfn_lint() is True

    linted = [cmd[1] for cmd in shim.calls]
    assert all(cmd[0] == "cfn-lint" for cmd in shim.calls)
    assert set(linted) == {
        ".aws-sam/idp-main.yaml",
        os.path.join("nested", "api-resolvers", ".aws-sam", "packaged.yaml"),
        os.path.join("nested", "bedrockkb", ".aws-sam", "packaged.yaml"),
        os.path.join("patterns", "unified", ".aws-sam", "packaged.yaml"),
    }
    assert "4 templates checked" in _text(pub)


def test_a_headless_publish_for_a_commercial_region_lints_the_main_template(
    monkeypatch, tmp_path
):
    """Every release Region publishes with --headless (issue #2296), so a
    headless publish must lint the packaged main and nested templates as a
    standard one does. It used to skip the main template, and lint an
    idp-headless.yaml only if one was already on disk, which is the previous
    Region's: the headless template is generated after this step."""
    monkeypatch.chdir(tmp_path)
    _packaged_template_tree(tmp_path)
    _write(tmp_path, ".aws-sam/idp-headless.yaml", "Resources: {}\n")
    shim = _SubprocessShim(lambda cmd: _Completed(returncode=0))
    monkeypatch.setattr(publish_mod, "subprocess", shim)
    monkeypatch.setattr(publish_mod, "shutil", _ShutilShim("/usr/local/bin/cfn-lint"))

    pub = _publisher()
    pub.region = "us-west-2"
    pub.headless = True
    assert pub._validate_cfn_lint() is True

    linted = {cmd[1] for cmd in shim.calls}
    assert ".aws-sam/idp-main.yaml" in linted
    assert ".aws-sam/idp-headless.yaml" not in linted
    assert os.path.join("nested", "api-resolvers", ".aws-sam", "packaged.yaml") in (
        linted
    )
    assert "Skipping main template lint" not in _text(pub)


def test_a_headless_publish_for_a_govcloud_region_still_skips_the_main_template(
    monkeypatch, tmp_path
):
    """In a GovCloud Region the main template holds resource types that do not
    exist there, so it is not linted; this is unchanged."""
    monkeypatch.chdir(tmp_path)
    _packaged_template_tree(tmp_path)
    shim = _SubprocessShim(lambda cmd: _Completed(returncode=0))
    monkeypatch.setattr(publish_mod, "subprocess", shim)
    monkeypatch.setattr(publish_mod, "shutil", _ShutilShim("/usr/local/bin/cfn-lint"))

    pub = _publisher()
    pub.region = "us-gov-west-1"
    pub.headless = True
    assert pub._validate_cfn_lint() is True
    assert ".aws-sam/idp-main.yaml" not in {cmd[1] for cmd in shim.calls}
    assert "Skipping main template lint" in _text(pub)


def test_cfn_lint_fails_when_the_linter_is_not_installed(monkeypatch, tmp_path):
    """A missing `cfn-lint` is a failure that says how to proceed, never a pass.

    It used to print "not installed, skipping" and return success, so a publish
    log read as validated when no template had been linted. `--lint off` is the
    explicit way to skip the check.
    """
    monkeypatch.chdir(tmp_path)
    _packaged_template_tree(tmp_path)
    shim = _SubprocessShim(lambda cmd: _Completed(returncode=1))
    monkeypatch.setattr(publish_mod, "subprocess", shim)
    monkeypatch.setattr(publish_mod, "shutil", _ShutilShim(None))

    pub = _publisher()
    assert pub._validate_cfn_lint() is False
    assert shim.calls == []
    text = _text(pub)
    assert "cfn-lint is not installed" in text
    assert "linting passed" not in text


def test_cfn_lint_passes_vacuously_when_no_packaged_template_exists(
    monkeypatch, tmp_path
):
    monkeypatch.chdir(tmp_path)
    shim = _SubprocessShim(lambda cmd: _Completed(returncode=0))
    monkeypatch.setattr(publish_mod, "subprocess", shim)
    monkeypatch.setattr(publish_mod, "shutil", _ShutilShim("/usr/local/bin/cfn-lint"))

    pub = _publisher()
    assert pub._validate_cfn_lint() is True
    assert shim.calls == []
    assert "No packaged templates found to lint" in _text(pub)


def test_cfn_lint_fails_on_an_error_line_and_tolerates_a_warning_line(
    monkeypatch, tmp_path
):
    """`E####` at the start of a line fails the publish; `W####` does not.

    The repository carries ~112 pre-existing cfn-lint warnings, so treating them
    as failures would block every publish. The classification is by line prefix,
    which is what the next test probes for its edges.
    """
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, ".aws-sam/idp-main.yaml", "Resources: {}\n")
    monkeypatch.setattr(publish_mod, "shutil", _ShutilShim("/usr/local/bin/cfn-lint"))

    warn_only = _SubprocessShim(
        lambda cmd: _Completed(
            returncode=1, stdout="W1030 Empty default for parameter Foo\n"
        )
    )
    monkeypatch.setattr(publish_mod, "subprocess", warn_only)
    pub = _publisher()
    assert pub._validate_cfn_lint() is True
    assert "found 1 warnings (continuing)" in _text(pub)

    errored = _SubprocessShim(
        lambda cmd: _Completed(
            returncode=1,
            stdout="E3003 Required property Handler missing\nW1030 Empty default\n",
        )
    )
    monkeypatch.setattr(publish_mod, "subprocess", errored)
    pub = _publisher()
    assert pub._validate_cfn_lint() is False
    text = _text(pub)
    assert "E3003 Required property Handler missing" in text


def test_long_cfn_lint_output_is_truncated_with_a_count_of_what_was_hidden(
    monkeypatch, tmp_path
):
    """Errors cap at ten and warnings at five, each with a remainder count.

    The repository carries ~112 pre-existing warnings, so printing them all
    buried the lines that mattered. The count of hidden findings is the part that
    has to survive truncation — without it, the operator cannot tell a
    ten-error template from a two-hundred-error one.
    """
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, ".aws-sam/idp-main.yaml", "Resources: {}\n")
    monkeypatch.setattr(publish_mod, "shutil", _ShutilShim("/usr/local/bin/cfn-lint"))

    errors = "".join(f"E300{i % 10} error number {i}\n" for i in range(14))
    monkeypatch.setattr(
        publish_mod,
        "subprocess",
        _SubprocessShim(lambda cmd: _Completed(returncode=1, stdout=errors)),
    )
    pub = _publisher()
    assert pub._validate_cfn_lint() is False
    assert "... and 4 more errors" in _text(pub)

    warnings = "".join(f"W103{i % 10} warning number {i}\n" for i in range(8))
    monkeypatch.setattr(
        publish_mod,
        "subprocess",
        _SubprocessShim(lambda cmd: _Completed(returncode=1, stdout=warnings)),
    )
    pub = _publisher()
    assert pub._validate_cfn_lint() is True
    assert "found 8 warnings (continuing)" in _text(pub)
    assert "... and 3 more warnings" in _text(pub)


def test_a_rule_code_that_is_not_at_the_start_of_a_line_is_not_a_finding(
    monkeypatch, tmp_path
):
    """The classifier anchors on the line start, so resource types do not match.

    A line like `AWS::EC2::Instance E3003 ...` contains a rule code but is not a
    finding line; classifying it as an error would fail publishes over their own
    log formatting. Five digits (`E30031`) must not match either — the `\\b` is
    what stops a longer code being read as a shorter one.
    """
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, ".aws-sam/idp-main.yaml", "Resources: {}\n")
    monkeypatch.setattr(publish_mod, "shutil", _ShutilShim("/usr/local/bin/cfn-lint"))
    monkeypatch.setattr(
        publish_mod,
        "subprocess",
        _SubprocessShim(
            lambda cmd: _Completed(
                returncode=1,
                stdout=(
                    "  AWS::EC2::Instance E3003 mentioned mid-line\n"
                    "E30031 five digits\n"
                    "\n"
                    "Some prose about W1030 in the middle\n"
                ),
            )
        ),
    )

    pub = _publisher()
    assert pub._validate_cfn_lint() is True
    text = _text(pub)
    assert "found errors" not in text
    assert "warnings (continuing)" not in text


def test_a_nonzero_cfn_lint_exit_with_unclassifiable_output_is_reported_as_a_pass(
    monkeypatch, tmp_path
):
    """DEFECT: cfn-lint failing for a reason other than a finding is read as success.

    `_validate_cfn_lint` (publish.py:3341-3363) ignores the return code except
    as a trigger for parsing, and only lines matching `^E\\d{4}\\b` or
    `^W\\d{4}\\b` are collected. A cfn-lint invocation that exits nonzero
    *without* producing a finding line — an unreadable file, a bad argument, an
    internal traceback, a version whose output format changed — contributes
    nothing to either list, so the method reaches its final branch and prints
    "CloudFormation linting passed".

    Observable consequence: the publish reports the template as linted when it
    was never successfully linted. The gate turns itself off, and the only
    evidence is the absence of findings, which is indistinguishable from a clean
    template. This is the same shape as the repository's stated recurring defect
    class — a control that exists but produces no signal.

    The test pins current behaviour, including the misleading success line.
    """
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, ".aws-sam/idp-main.yaml", "Resources: {}\n")
    monkeypatch.setattr(publish_mod, "shutil", _ShutilShim("/usr/local/bin/cfn-lint"))
    monkeypatch.setattr(
        publish_mod,
        "subprocess",
        _SubprocessShim(
            lambda cmd: _Completed(
                returncode=2,
                stderr=(
                    "Traceback (most recent call last):\n"
                    "  File cfnlint/__main__.py, line 1\n"
                    "RuntimeError: could not read template\n"
                ),
            )
        ),
    )

    pub = _publisher()
    assert pub._validate_cfn_lint() is True
    assert "CloudFormation linting passed (1 templates checked)" in _text(pub)
    # The traceback is not even shown, so there is nothing in the log to notice.
    assert "RuntimeError" not in _text(pub)


def test_headless_mode_skips_the_main_template_until_it_has_been_transformed(
    monkeypatch, tmp_path
):
    """A headless publish for a GovCloud Region lints the main template only in
    its transformed form.

    The untransformed template still declares CloudFront/Cognito/UI resources
    that do not exist in GovCloud and that the headless transformer strips. A
    headless publish for a commercial Region lints the main template as a
    standard one does (see
    test_a_headless_publish_for_a_commercial_region_lints_the_main_template).
    """
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, ".aws-sam/idp-main.yaml", "Resources: {}\n")
    shim = _SubprocessShim(lambda cmd: _Completed(returncode=0))
    monkeypatch.setattr(publish_mod, "subprocess", shim)
    monkeypatch.setattr(publish_mod, "shutil", _ShutilShim("/usr/local/bin/cfn-lint"))

    pub = _publisher()
    pub.headless = True
    pub.region = "us-gov-west-1"
    assert pub._validate_cfn_lint() is True
    assert shim.calls == []
    assert "headless transformation runs later" in _text(pub)

    # Once the transformed template exists, that is what gets linted.
    _write(tmp_path, ".aws-sam/idp-headless.yaml", "Resources: {}\n")
    shim = _SubprocessShim(lambda cmd: _Completed(returncode=0))
    monkeypatch.setattr(publish_mod, "subprocess", shim)
    pub = _publisher()
    pub.headless = True
    pub.region = "us-gov-west-1"
    assert pub._validate_cfn_lint() is True
    assert [cmd[1] for cmd in shim.calls] == [".aws-sam/idp-headless.yaml"]


def test_govcloud_mode_skips_the_main_template_but_still_lints_the_nested_ones(
    monkeypatch, tmp_path
):
    """GovCloud defers the main template and has no transformed file to substitute."""
    monkeypatch.chdir(tmp_path)
    _packaged_template_tree(tmp_path)
    shim = _SubprocessShim(lambda cmd: _Completed(returncode=0))
    monkeypatch.setattr(publish_mod, "subprocess", shim)
    monkeypatch.setattr(publish_mod, "shutil", _ShutilShim("/usr/local/bin/cfn-lint"))

    pub = _publisher()
    pub.govcloud = True
    assert pub._validate_cfn_lint() is True

    linted = [cmd[1] for cmd in shim.calls]
    assert ".aws-sam/idp-main.yaml" not in linted
    assert len(linted) == 3
    assert "GovCloud transformation runs later" in _text(pub)


def test_the_headless_nested_skip_names_a_directory_that_no_longer_exists(
    monkeypatch, tmp_path
):
    """DEFECT: the headless nested-stack skip list was not renamed with the stack.

    publish.py:3307 reads `headless_skip_nested = {"appsync"} if self.headless
    else set()`, and the comment two lines above it says the stack to skip is
    "currently: nested/api-resolvers, which contains AWS::AppSync::*". The
    comment and the value disagree: the directory was renamed from
    `nested/appsync` to `nested/api-resolvers`, and the set still holds the old
    leaf name. There is no `nested/appsync` in the repository, so the skip
    matches nothing and `nested/api-resolvers` is linted in headless mode.

    Observable consequence: whichever way round it should be, the code and its
    own comment cannot both be right. If the skip is still needed, headless
    publishes lint a template whose resources the transformer removes; if it is
    not (AppSync having been removed from the product entirely), the set is dead
    code that will silently start skipping a real directory if anything is ever
    named `appsync` again.

    This test pins the current behaviour — `nested/api-resolvers` IS linted in
    headless mode — so that fixing it in either direction is a deliberate,
    visible change. The skip applies only to a headless publish for a GovCloud
    Region; a commercial one skips no nested stack.
    """
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, ".aws-sam/idp-headless.yaml", "Resources: {}\n")
    _write(tmp_path, "nested/api-resolvers/.aws-sam/packaged.yaml", "Resources: {}\n")
    _write(tmp_path, "nested/appsync/.aws-sam/packaged.yaml", "Resources: {}\n")
    shim = _SubprocessShim(lambda cmd: _Completed(returncode=0))
    monkeypatch.setattr(publish_mod, "subprocess", shim)
    monkeypatch.setattr(publish_mod, "shutil", _ShutilShim("/usr/local/bin/cfn-lint"))

    pub = _publisher()
    pub.headless = True
    pub.region = "us-gov-west-1"
    pub._validate_cfn_lint()

    linted = [cmd[1] for cmd in shim.calls]
    assert (
        os.path.join("nested", "api-resolvers", ".aws-sam", "packaged.yaml") in linted
    )
    # The skip only bites on the old directory name.
    assert os.path.join("nested", "appsync", ".aws-sam", "packaged.yaml") not in linted


def test_cfn_lint_is_skipped_entirely_when_linting_is_disabled(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _packaged_template_tree(tmp_path)
    shim = _SubprocessShim(lambda cmd: _Completed(returncode=1))
    monkeypatch.setattr(publish_mod, "subprocess", shim)

    pub = _publisher()
    pub.lint_enabled = False
    assert pub._validate_cfn_lint() is True
    assert shim.calls == []


# ---------------------------------------------------------------------------
# build_main_template
# ---------------------------------------------------------------------------

_TEMPLATE_WITH_TOKENS = """\
Description: IDP <VERSION> built <BUILD_DATE_TIME>
Parameters:
  ArtifactBucket:
    Default: <ARTIFACT_BUCKET_TOKEN>
  ArtifactPrefix:
    Default: <ARTIFACT_PREFIX_TOKEN>
  PublicArtifactsBucket:
    Default: <PUBLIC_ARTIFACTS_BUCKET_TOKEN>
  PublicArtifactsPrefix:
    Default: <PUBLIC_ARTIFACTS_PREFIX_TOKEN>
Resources:
  WebUI:
    Properties:
      Zip: <WEBUI_ZIPFILE_TOKEN>
  Config:
    Properties:
      Files: '<CONFIG_FILES_LIST_TOKEN>'
  Samples:
    Properties:
      Files: '<SAMPLE_FILES_LIST_TOKEN>'
  SampleFeatures:
    Properties:
      Hash: <SAMPLE_FEATURES_HASH_TOKEN>
      List: '<SAMPLE_FEATURES_LIST_TOKEN>'
"""


def _main_template_tree(root):
    _write(root, ".aws-sam/build/template.yaml", _TEMPLATE_WITH_TOKENS)
    _write(root, "src/lambda/other/index.py", "def handler(e, c): return 1\n")
    _write(root, "config_library/pattern/config.yaml", "classes: []\n")
    _write(root, "config_library/pricing.yaml", "models: []\n")


def _sam_stub(root, ok=True):
    """Stand in for `run_subprocess_with_logging`, writing SAM's output file.

    `sam package` is the step that produces `.aws-sam/idp-main.yaml`, and the
    upload afterwards is asserted on that file's bytes — so the stub has to
    create it, or the test would pass against a publisher that uploaded nothing.
    """
    calls = []

    def run(cmd, component_name, cwd=None, realtime=False):
        calls.append((list(cmd), component_name))
        if ok and "--output-template-file" in cmd:
            out = cmd[cmd.index("--output-template-file") + 1]
            os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
            with open(out, "w") as handle:
                handle.write("PACKAGED BY SAM\n")
        return ok, _Completed(returncode=0 if ok else 1)

    return run, calls


@mock_aws
def test_build_main_template_substitutes_every_token_and_uploads_both_keys(
    monkeypatch, tmp_path, aws_credentials
):
    """Token substitution is what the main template build is *for*.

    Each token below drives something at deploy time: the artifact bucket and
    prefix tell every nested stack and custom resource where to fetch artifacts
    from, the Web UI bundle key names the bundle the deployer copies, and the
    config/sample
    file lists are consumed by custom resources that copy those files into the
    stack's own buckets. A token left unsubstituted deploys a stack that
    references the literal string `<ARTIFACT_BUCKET_TOKEN>`.

    The two S3 keys are asserted by reading them back: the versioned copy is
    what the Web UI's update indicator points at, and publishing it under the
    wrong name is invisible until an operator tries to upgrade.
    """
    monkeypatch.chdir(tmp_path)
    _main_template_tree(tmp_path)
    s3 = boto3.client("s3", region_name=_REGION)
    s3.create_bucket(Bucket=_BUCKET)

    pub = _publisher(s3)
    pub.skip_validation = True
    run, calls = _sam_stub(tmp_path)
    monkeypatch.setattr(pub, "run_subprocess_with_logging", run)

    pub.build_main_template(
        "webui-cafe0001.zip",
        [{"component": "main"}],
        sample_features_hash="feat0003",
        sample_features_list=["sample-feature"],
    )

    built = (tmp_path / ".aws-sam" / "build" / "idp-main.yaml").read_text()
    # Nothing of the form `<SOMETHING>` may survive: an unresolved placeholder is
    # deployed verbatim as a bucket name, an S3 key or a JSON list.
    assert re.findall(r"<[A-Za-z_0-9]+>", built) == []

    assert f"Description: IDP {_VERSION} built " in built
    assert f"Default: {_BUCKET}" in built
    # The two prefix tokens must not collapse into each other: the artifact
    # prefix carries the version, the public-artifacts prefix deliberately does
    # not (the update-check resolver lists sibling versions under it).
    assert f"Default: {_PREFIX}/{_VERSION}\n" in built
    assert f"Default: {_PREFIX}\n" in built
    assert "Zip: webui-cafe0001.zip" in built
    assert "Hash: feat0003" in built
    assert "List: '[\"sample-feature\"]'" in built
    # The config file list is the sorted relative paths under config_library.
    assert '\'["pattern/config.yaml", "pricing.yaml"]\'' in built

    # Both templates land in S3 carrying the packaged bytes.
    for key in (
        f"{_PREFIX}/idp-main.yaml",
        f"{_PREFIX}/idp-main_{_VERSION}.yaml",
    ):
        assert s3.get_object(Bucket=_BUCKET, Key=key)["Body"].read() == (
            b"PACKAGED BY SAM\n"
        )
    # And the version pointer the update indicator reads.
    s3.head_object(Bucket=_BUCKET, Key=f"{_PREFIX}/idp-main-latest.json")

    # sam build then sam package, in that order, against the right files.
    assert [name for _, name in calls] == [
        "Main template SAM build",
        "Main template SAM package",
    ]
    build_cmd = calls[0][0]
    assert build_cmd == [
        "sam",
        "build",
        "--parallel",
        "--template-file",
        "template.yaml",
    ]
    package_cmd = calls[1][0]
    assert package_cmd[:4] == [
        "sam",
        "package",
        "--template-file",
        "idp-main.yaml",
    ]
    assert package_cmd[package_cmd.index("--s3-bucket") + 1] == _BUCKET
    assert package_cmd[package_cmd.index("--s3-prefix") + 1] == f"{_PREFIX}/{_VERSION}"


# Tokens the publisher used to substitute for the in-stack CodeBuild image builds
# of the unified pattern, multi-doc discovery and the workflows DMN engine. Those
# images are now built at publish time, so the publisher no longer writes these
# tokens, and a root template still naming one would deploy the literal string.
_RETIRED_SOURCE_ZIP_TOKENS = (
    "<UNIFIED_SOURCE_ZIPFILE_TOKEN>",
    "<UNIFIED_IMAGE_VERSION>",
    "<MULTI_DOC_DISCOVERY_BUILD_HASH_TOKEN>",
    "<MULTI_DOC_DISCOVERY_SOURCE_ZIPFILE_TOKEN>",
    "<WORKFLOWS_DMN_ENGINE_BUILD_HASH_TOKEN>",
    "<WORKFLOWS_DMN_ENGINE_SOURCE_ZIPFILE_TOKEN>",
)


@pytest.mark.parametrize("token", _RETIRED_SOURCE_ZIP_TOKENS)
def test_the_root_template_names_no_retired_source_zip_token(token):
    """The real `template.yaml` carries no token the publisher stopped writing."""
    root_template = Path(__file__).resolve().parents[4] / "template.yaml"
    assert token not in root_template.read_text(encoding="utf-8")


@mock_aws
def test_the_container_flag_is_appended_to_the_sam_build_only_when_set(
    monkeypatch, tmp_path, aws_credentials
):
    """`--use-container` changes what SAM builds against, so its presence matters."""
    monkeypatch.chdir(tmp_path)
    _main_template_tree(tmp_path)
    s3 = boto3.client("s3", region_name=_REGION)
    s3.create_bucket(Bucket=_BUCKET)

    pub = _publisher(s3)
    pub.skip_validation = True
    pub.use_container_flag = "--use-container"
    run, calls = _sam_stub(tmp_path)
    monkeypatch.setattr(pub, "run_subprocess_with_logging", run)

    pub.build_main_template("webui.zip", [{"component": "main"}])

    assert calls[0][0][-1] == "--use-container"


@mock_aws
def test_an_up_to_date_main_template_is_uploaded_without_being_rebuilt(
    monkeypatch, tmp_path, aws_credentials
):
    """With nothing to rebuild, SAM is never invoked and the existing package ships.

    This is the fast path most publishes take. It still has to upload — a
    template present locally but absent from S3 (a new version prefix) must be
    put — so the check is that the object appears without `sam` running.
    """
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, ".aws-sam/idp-main.yaml", "ALREADY PACKAGED\n")
    s3 = boto3.client("s3", region_name=_REGION)
    s3.create_bucket(Bucket=_BUCKET)

    pub = _publisher(s3)
    pub.skip_validation = True
    run, calls = _sam_stub(tmp_path)
    monkeypatch.setattr(pub, "run_subprocess_with_logging", run)

    pub.build_main_template("webui.zip", [])

    assert calls == []
    assert "Main template is up to date" in _text(pub)
    assert (
        s3.get_object(Bucket=_BUCKET, Key=f"{_PREFIX}/idp-main.yaml")["Body"].read()
        == b"ALREADY PACKAGED\n"
    )


@mock_aws
def test_a_failed_build_deletes_the_main_checksum_before_exiting(
    monkeypatch, tmp_path, aws_credentials
):
    """The checksum must not survive a failure, or the next run skips the rebuild.

    This is the most consequential error path in the method: `.checksum` left in
    place after a failed build is precisely the state in which the *following*
    publish believes `main` is current and uploads whatever stale
    `.aws-sam/idp-main.yaml` happens to be on disk.
    """
    monkeypatch.chdir(tmp_path)
    _main_template_tree(tmp_path)
    _write(tmp_path, ".checksum", '{"combined": "stale"}')
    s3 = boto3.client("s3", region_name=_REGION)
    s3.create_bucket(Bucket=_BUCKET)

    pub = _publisher(s3)
    run, calls = _sam_stub(tmp_path, ok=False)
    monkeypatch.setattr(pub, "run_subprocess_with_logging", run)

    with pytest.raises(SystemExit) as excinfo:
        pub.build_main_template("webui.zip", [{"component": "main"}])

    assert excinfo.value.code == 1
    assert not (tmp_path / ".checksum").exists()
    assert "SAM build failed" in _text(pub)
    # It stopped at the build; packaging was never attempted.
    assert [name for _, name in calls] == ["Main template SAM build"]


_NESTED_STACK = """\
  NESTEDSTACK:
    Type: AWS::CloudFormation::Stack
    Properties:
      TemplateURL: NESTEDSTACK/template.yaml
"""


@pytest.mark.parametrize(
    ("main_extra", "nested_text"),
    [
        # The main template itself, written as the escape `sam build` emits.
        ('Metadata:\n  Note: "a \\u2014 b"\n', "Resources: {}\n"),
        # A nested copy the main `sam package` would upload.
        ("", 'Description: "a \\u2014 b"\nResources: {}\n'),
    ],
    ids=["main-template", "nested-copy"],
)
@mock_aws
def test_a_non_ascii_main_or_nested_template_stops_before_sam_package(
    main_extra, nested_text, monkeypatch, tmp_path, aws_credentials
):
    """``GetTemplate`` returns a non-ASCII character as ``?`` (template_ascii).

    The main ``sam package`` uploads both the main template and the nested
    copies ``sam build`` wrote beside it, so the check has to run before it: the
    failure must stop at the build, delete the checksum, and upload nothing.
    """
    monkeypatch.chdir(tmp_path)
    _main_template_tree(tmp_path)
    built = tmp_path / ".aws-sam" / "build" / "template.yaml"
    built.write_text(
        built.read_text().replace("Resources:\n", "Resources:\n" + _NESTED_STACK, 1)
        + main_extra
    )
    _write(tmp_path, ".aws-sam/build/NESTEDSTACK/template.yaml", nested_text)
    _write(tmp_path, ".checksum", '{"combined": "stale"}')
    s3 = boto3.client("s3", region_name=_REGION)
    s3.create_bucket(Bucket=_BUCKET)

    pub = _publisher(s3)
    pub.skip_validation = True
    run, calls = _sam_stub(tmp_path)
    monkeypatch.setattr(pub, "run_subprocess_with_logging", run)

    with pytest.raises(SystemExit) as excinfo:
        pub.build_main_template("webui.zip", [{"component": "main"}])

    assert excinfo.value.code == 1
    assert "U+2014 EM DASH" in _text(pub)
    assert [name for _, name in calls] == ["Main template SAM build"]
    assert not (tmp_path / ".checksum").exists()
    assert "Contents" not in s3.list_objects_v2(Bucket=_BUCKET)


@mock_aws
def test_an_ascii_main_template_with_a_nested_copy_is_packaged(
    monkeypatch, tmp_path, aws_credentials
):
    """The control: the same tree, all ASCII, reaches ``sam package``."""
    monkeypatch.chdir(tmp_path)
    _main_template_tree(tmp_path)
    built = tmp_path / ".aws-sam" / "build" / "template.yaml"
    built.write_text(
        built.read_text().replace("Resources:\n", "Resources:\n" + _NESTED_STACK, 1)
    )
    _write(tmp_path, ".aws-sam/build/NESTEDSTACK/template.yaml", "Resources: {}\n")
    s3 = boto3.client("s3", region_name=_REGION)
    s3.create_bucket(Bucket=_BUCKET)

    pub = _publisher(s3)
    pub.skip_validation = True
    run, calls = _sam_stub(tmp_path)
    monkeypatch.setattr(pub, "run_subprocess_with_logging", run)

    pub.build_main_template("webui.zip", [{"component": "main"}])

    assert [name for _, name in calls] == [
        "Main template SAM build",
        "Main template SAM package",
    ]


@mock_aws
def test_a_failed_sam_package_deletes_the_checksum_after_the_build_succeeded(
    monkeypatch, tmp_path, aws_credentials
):
    """Packaging is a separate failure from building, and reaches the same handler.

    Worth separating because the build having succeeded means `.aws-sam/build`
    now holds a plausible tree; leaving `.checksum` in place would let the next
    publish package *that* tree without rebuilding it, so the checksum deletion
    matters more here than on a build failure, not less.
    """
    monkeypatch.chdir(tmp_path)
    _main_template_tree(tmp_path)
    _write(tmp_path, ".checksum", '{"combined": "stale"}')
    s3 = boto3.client("s3", region_name=_REGION)
    s3.create_bucket(Bucket=_BUCKET)

    calls = []

    def run(cmd, component_name, cwd=None, realtime=False):
        calls.append(component_name)
        return component_name != "Main template SAM package", _Completed()

    pub = _publisher(s3)
    monkeypatch.setattr(pub, "run_subprocess_with_logging", run)

    with pytest.raises(SystemExit) as excinfo:
        pub.build_main_template("webui.zip", [{"component": "main"}])

    assert excinfo.value.code == 1
    assert calls == ["Main template SAM build", "Main template SAM package"]
    assert not (tmp_path / ".checksum").exists()
    assert "SAM package failed" in _text(pub)
    # The token-substituted template was written before packaging was attempted.
    assert (tmp_path / ".aws-sam" / "build" / "idp-main.yaml").is_file()


@mock_aws
def test_a_successful_package_that_produced_no_output_file_is_caught(
    monkeypatch, tmp_path, aws_credentials
):
    """A "successful" package with no packaged template must not upload nothing.

    `sam package` reporting success without writing its output file is what a
    disk-full or a permission problem in `.aws-sam/` looks like. Without this
    check the upload would raise a less intelligible error from boto3, and on an
    S3 client that tolerated it the release would advertise a key that was never
    written.
    """
    monkeypatch.chdir(tmp_path)
    _main_template_tree(tmp_path)
    _write(tmp_path, ".checksum", '{"combined": "stale"}')
    s3 = boto3.client("s3", region_name=_REGION)
    s3.create_bucket(Bucket=_BUCKET)

    pub = _publisher(s3)
    pub.skip_validation = True
    # Reports success but writes no `--output-template-file`.
    monkeypatch.setattr(
        pub,
        "run_subprocess_with_logging",
        lambda cmd, component_name, cwd=None, realtime=False: (True, _Completed()),
    )

    with pytest.raises(SystemExit) as excinfo:
        pub.build_main_template("webui.zip", [{"component": "main"}])

    assert excinfo.value.code == 1
    assert not (tmp_path / ".checksum").exists()
    text = _text(pub)
    assert "Packaged template not found at .aws-sam/idp-main.yaml" in text


@mock_aws
def test_a_crash_inside_the_sam_build_step_still_deletes_the_checksum(
    monkeypatch, tmp_path, aws_credentials
):
    """An exception is as fatal as a nonzero exit, and must clear the checksum too.

    `run_subprocess_with_logging` raising — `sam` not on PATH, an OSError
    spawning it — takes a different route out of the method than a failed exit
    code, and that route has to reach the same handler or a crashed build would
    leave `main` marked current.
    """
    monkeypatch.chdir(tmp_path)
    _main_template_tree(tmp_path)
    _write(tmp_path, ".checksum", '{"combined": "stale"}')
    s3 = boto3.client("s3", region_name=_REGION)
    s3.create_bucket(Bucket=_BUCKET)

    def exploding(cmd, component_name, cwd=None, realtime=False):
        raise FileNotFoundError("sam: command not found")

    pub = _publisher(s3)
    monkeypatch.setattr(pub, "run_subprocess_with_logging", exploding)

    with pytest.raises(SystemExit) as excinfo:
        pub.build_main_template("webui.zip", [{"component": "main"}])

    assert excinfo.value.code == 1
    assert not (tmp_path / ".checksum").exists()
    assert "sam: command not found" in _text(pub)


@mock_aws
def test_the_uploaded_template_url_is_the_one_handed_to_cloudformation(
    monkeypatch, tmp_path, aws_credentials
):
    """Validation runs against the *uploaded* unversioned key, over HTTPS.

    CloudFormation fetches the template itself, so the URL has to name the
    bucket, the region and the unversioned key — a versioned URL would validate
    the wrong object on a republish, and a path-style URL for the wrong region
    would 301.
    """
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, ".aws-sam/idp-main.yaml", "ALREADY PACKAGED\n")
    s3 = boto3.client("s3", region_name=_REGION)
    s3.create_bucket(Bucket=_BUCKET)

    validated = []

    class _AcceptingCloudFormation:
        def validate_template(self, **kwargs):
            validated.append(kwargs)
            return {"Parameters": []}

    pub = _publisher(s3)
    pub.cf_client = _AcceptingCloudFormation()
    pub.build_main_template("webui.zip", [])

    assert validated == [
        {
            "TemplateURL": (
                f"https://s3.{_REGION}.amazonaws.com/{_BUCKET}/{_PREFIX}/idp-main.yaml"
            )
        }
    ]
    assert "Template validation passed" in _text(pub)


@mock_aws
def test_a_python_syntax_error_in_src_stops_the_main_build(
    monkeypatch, tmp_path, aws_credentials
):
    """The syntax gate runs before SAM, so a broken handler never gets packaged."""
    monkeypatch.chdir(tmp_path)
    _main_template_tree(tmp_path)
    _write(tmp_path, "src/lambda/bad/index.py", "def broken(:\n    pass\n")
    _write(tmp_path, ".checksum", '{"combined": "stale"}')
    s3 = boto3.client("s3", region_name=_REGION)
    s3.create_bucket(Bucket=_BUCKET)

    pub = _publisher(s3)
    run, calls = _sam_stub(tmp_path)
    monkeypatch.setattr(pub, "run_subprocess_with_logging", run)

    with pytest.raises(SystemExit):
        pub.build_main_template("webui.zip", [{"component": "main"}])

    assert calls == []
    assert not (tmp_path / ".checksum").exists()
    assert "Python syntax validation failed" in _text(pub)


@mock_aws
def test_a_cloudformation_validation_error_deletes_the_checksum_and_exits(
    monkeypatch, tmp_path, aws_credentials
):
    """A template CloudFormation rejects must not be recorded as a good build.

    `validate_template` is reached only when `--skip-validation` is off, and its
    `ClientError` has its own handler — the one that distinguishes "your
    template is invalid" from every other failure in the method.
    """
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, ".aws-sam/idp-main.yaml", "ALREADY PACKAGED\n")
    _write(tmp_path, ".checksum", '{"combined": "stale"}')
    s3 = boto3.client("s3", region_name=_REGION)
    s3.create_bucket(Bucket=_BUCKET)

    class _RejectingCloudFormation:
        def validate_template(self, **kwargs):
            raise ClientError(
                {
                    "Error": {
                        "Code": "ValidationError",
                        "Message": "Template format error: unresolved token",
                    }
                },
                "ValidateTemplate",
            )

    pub = _publisher(s3)
    pub.cf_client = _RejectingCloudFormation()

    with pytest.raises(SystemExit) as excinfo:
        pub.build_main_template("webui.zip", [])

    assert excinfo.value.code == 1
    assert not (tmp_path / ".checksum").exists()
    text = _text(pub)
    assert "CloudFormation template validation failed" in text
    assert "unresolved token" in text


@mock_aws
def test_skip_validation_reports_the_skip_rather_than_silently_omitting_it(
    monkeypatch, tmp_path, aws_credentials
):
    """`--skip-validation` must be visible in the log; a silent skip reads as a pass."""
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, ".aws-sam/idp-main.yaml", "ALREADY PACKAGED\n")
    s3 = boto3.client("s3", region_name=_REGION)
    s3.create_bucket(Bucket=_BUCKET)

    pub = _publisher(s3)
    pub.skip_validation = True
    pub.cf_client = None  # would raise if validation were attempted
    pub.build_main_template("webui.zip", [])

    assert "Skipping CloudFormation template validation" in _text(pub)
