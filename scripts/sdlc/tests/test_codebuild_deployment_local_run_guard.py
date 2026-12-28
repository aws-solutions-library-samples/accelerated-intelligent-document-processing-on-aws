# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The CI build script refuses to start anywhere but the CI build.

``codebuild_deployment.py``'s first step sweeps the account for resources it
judges leaked by earlier CI runs and deletes them. It took no arguments and read
none, so ``python3 scripts/sdlc/codebuild_deployment.py --help`` on a developer
host ran those sweeps against whatever account the host's credentials reached.
``main()`` now stops before anything touches AWS unless ``CODEBUILD_BUILD_ID`` is
set or ``IDP_SDLC_ALLOW_LOCAL`` is affirmative, and any argument prints usage and
exits.

No test reaches AWS: the in-process tests replace every boto3 entry point with
one that fails the test, and the subprocess test runs with no credentials, no
config files and the instance metadata service disabled.
"""

import os
import subprocess  # nosec B404 - runs this checkout's own script
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SCRIPT = Path(__file__).resolve().parents[1] / "codebuild_deployment.py"


@pytest.fixture
def no_aws(cbd, monkeypatch):
    """Make any boto3 client or session creation fail the test."""

    def _refuse(*_a, **_k):
        raise AssertionError("the guard let the run reach an AWS client")

    monkeypatch.setattr(cbd.boto3, "client", _refuse)
    monkeypatch.setattr(cbd.boto3, "resource", _refuse)
    monkeypatch.setattr(cbd.boto3, "Session", _refuse)
    monkeypatch.setattr(cbd, "install_suite_transcript", _refuse)
    monkeypatch.delenv("CODEBUILD_BUILD_ID", raising=False)
    monkeypatch.delenv("IDP_SDLC_ALLOW_LOCAL", raising=False)
    return cbd


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_help_prints_usage_and_exits_zero_before_any_aws_call(
    no_aws, monkeypatch, capsys, flag
):
    monkeypatch.setattr(sys, "argv", ["codebuild_deployment.py", flag])
    with pytest.raises(SystemExit) as exit_info:
        no_aws.main()
    assert exit_info.value.code == 0
    out = capsys.readouterr().out
    assert out.startswith("usage: python3 scripts/sdlc/codebuild_deployment.py")
    assert "IDP_SDLC_ALLOW_LOCAL=1" in out


def test_an_unknown_argument_prints_usage_and_exits_two(no_aws, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["codebuild_deployment.py", "--dry-run"])
    with pytest.raises(SystemExit) as exit_info:
        no_aws.main()
    assert exit_info.value.code == 2
    err = capsys.readouterr().err
    assert "unknown argument '--dry-run'" in err and "usage:" in err


def test_an_argument_stops_the_run_even_inside_codebuild(no_aws, monkeypatch):
    monkeypatch.setenv("CODEBUILD_BUILD_ID", "project:1234")
    monkeypatch.setattr(sys, "argv", ["codebuild_deployment.py", "--help"])
    with pytest.raises(SystemExit) as exit_info:
        no_aws.main()
    assert exit_info.value.code == 0


def test_a_run_outside_codebuild_is_refused_before_any_aws_call(
    no_aws, monkeypatch, capsys
):
    monkeypatch.setattr(sys, "argv", ["codebuild_deployment.py"])
    with pytest.raises(SystemExit) as exit_info:
        no_aws.main()
    assert exit_info.value.code == 2
    assert "refusing to run outside CodeBuild" in capsys.readouterr().err


@pytest.mark.parametrize("value", ["", "0", "false", "no", "off"])
def test_a_non_affirmative_override_still_refuses(cbd, value):
    refusal = cbd.local_run_refusal([], {"IDP_SDLC_ALLOW_LOCAL": value})
    assert refusal is not None and refusal[0] == 2


def test_codebuild_or_the_override_lets_the_run_start(cbd, capsys):
    assert cbd.local_run_refusal([], {"CODEBUILD_BUILD_ID": "project:1"}) is None
    assert capsys.readouterr().err == ""
    for value in ("1", "true", "YES", "y", "on"):
        assert cbd.local_run_refusal([], {"IDP_SDLC_ALLOW_LOCAL": value}) is None
        # An honoured override says so, because it turns the guard off.
        assert "IDP_SDLC_ALLOW_LOCAL is set" in capsys.readouterr().err


def test_main_checks_the_guard_before_anything_else():
    """The refusal must come before the transcript, the pool-account profile and
    the first sweep, so no AWS client exists when it decides."""
    source = SCRIPT.read_text()
    main = source.split("\ndef main():", 1)[1]
    guard = main.index("local_run_refusal()")
    assert guard < main.index("install_suite_transcript()")
    assert guard < main.index("apply_pool_account_profile()")
    assert guard < main.index("cleanup_stale_bda_blueprints()")


@pytest.mark.parametrize(
    ("args", "code", "stream", "text"),
    [
        (["--help"], 0, "stdout", "usage:"),
        ([], 2, "stderr", "refusing to run outside CodeBuild"),
    ],
)
def test_the_script_itself_stops_with_no_aws_reachable(
    tmp_path, args, code, stream, text
):
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("AWS_")
        and k not in ("CODEBUILD_BUILD_ID", "IDP_TEST_ACCOUNT_PROFILE")
        and k != "IDP_SDLC_ALLOW_LOCAL"
    }
    missing = str(tmp_path / "missing")
    env.update(
        AWS_CONFIG_FILE=missing,
        AWS_SHARED_CREDENTIALS_FILE=missing,
        AWS_EC2_METADATA_DISABLED="true",
        AWS_DEFAULT_REGION="us-east-1",
    )
    proc = subprocess.run(  # nosec B603 - fixed argv, this checkout's script
        [sys.executable, str(SCRIPT), *args],
        cwd=SCRIPT.parents[2],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == code, proc.stderr[-2000:]
    assert text in getattr(proc, stream)
