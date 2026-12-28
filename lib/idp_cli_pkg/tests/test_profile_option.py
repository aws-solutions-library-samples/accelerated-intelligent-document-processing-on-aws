# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Tests for --profile option handling in CLI
"""

import os
import sys
from unittest.mock import MagicMock, patch

import pytest


@pytest.mark.unit
def test_profile_option_sets_environment_variable():
    """Test that --profile option sets AWS_DEFAULT_PROFILE environment variable"""
    # Save original sys.argv and env
    original_argv = sys.argv.copy()
    original_env = os.environ.get("AWS_DEFAULT_PROFILE")

    try:
        # Simulate command with --profile
        sys.argv = ["idp-cli", "--profile", "test-profile", "status", "--help"]

        # Import and call main
        from idp_cli.cli import main

        # Mock cli() to prevent actual command execution
        with patch("idp_cli.cli.cli") as mock_cli:
            main()

            # Verify environment variable was set
            assert os.environ.get("AWS_DEFAULT_PROFILE") == "test-profile"
            # Verify cli() was called
            mock_cli.assert_called_once()

    finally:
        # Restore original state
        sys.argv = original_argv
        if original_env:
            os.environ["AWS_DEFAULT_PROFILE"] = original_env
        elif "AWS_DEFAULT_PROFILE" in os.environ:
            del os.environ["AWS_DEFAULT_PROFILE"]


@pytest.mark.unit
def test_profile_option_anywhere_in_command():
    """Test that --profile can be placed anywhere in the command"""
    original_argv = sys.argv.copy()
    original_env = os.environ.get("AWS_DEFAULT_PROFILE")

    try:
        # Test with --profile at the end
        sys.argv = ["idp-cli", "status", "--help", "--profile", "my-profile"]

        from idp_cli.cli import main

        with patch("idp_cli.cli.cli"):
            main()
            assert os.environ.get("AWS_DEFAULT_PROFILE") == "my-profile"

    finally:
        sys.argv = original_argv
        if original_env:
            os.environ["AWS_DEFAULT_PROFILE"] = original_env
        elif "AWS_DEFAULT_PROFILE" in os.environ:
            del os.environ["AWS_DEFAULT_PROFILE"]


@pytest.mark.unit
def test_no_profile_option_does_not_set_env():
    """Test that without --profile, environment variable is not set"""
    original_argv = sys.argv.copy()
    original_env = os.environ.get("AWS_DEFAULT_PROFILE")

    try:
        # Clear the env var first
        if "AWS_DEFAULT_PROFILE" in os.environ:
            del os.environ["AWS_DEFAULT_PROFILE"]

        sys.argv = ["idp-cli", "status", "--help"]

        from idp_cli.cli import main

        with patch("idp_cli.cli.cli"):
            main()
            # Verify environment variable was not set
            assert "AWS_DEFAULT_PROFILE" not in os.environ

    finally:
        sys.argv = original_argv
        if original_env:
            os.environ["AWS_DEFAULT_PROFILE"] = original_env
        elif "AWS_DEFAULT_PROFILE" in os.environ:
            del os.environ["AWS_DEFAULT_PROFILE"]


@pytest.mark.unit
def test_profile_option_removed_from_argv():
    """Test that --profile is removed from sys.argv before Click processes it"""
    original_argv = sys.argv.copy()
    original_env = os.environ.get("AWS_DEFAULT_PROFILE")

    try:
        sys.argv = ["idp-cli", "--profile", "test-profile", "status", "--help"]

        from idp_cli.cli import main

        with patch("idp_cli.cli.cli"):
            main()
            # Verify --profile was removed from sys.argv
            assert "--profile" not in sys.argv
            assert "test-profile" not in sys.argv

    finally:
        sys.argv = original_argv
        if original_env:
            os.environ["AWS_DEFAULT_PROFILE"] = original_env
        elif "AWS_DEFAULT_PROFILE" in os.environ:
            del os.environ["AWS_DEFAULT_PROFILE"]


# --------------------------------------------------------------------------------------
# Both spellings, repeats, and what the run is given
#
# Every test below changes the process environment only through `main()` and relies
# on the autouse `hermetic_aws_environment` fixture in conftest to put it back: that
# fixture registers AWS_PROFILE and AWS_DEFAULT_PROFILE with monkeypatch whether or
# not they were set, so a profile `main()` sets does not survive the test.
# --------------------------------------------------------------------------------------


def _run_main(monkeypatch, argv):
    """Run `main()` with `argv`, Click stubbed out; return what Click would see."""
    from idp_cli import cli as cli_module

    monkeypatch.setattr("sys.argv", list(argv))
    with patch.object(cli_module, "cli") as mock_cli:
        cli_module.main()
    mock_cli.assert_called_once()
    return sys.argv[1:]


@pytest.mark.unit
@pytest.mark.parametrize(
    "argv",
    [
        ["idp-cli", "--profile=acct-b", "status", "--stack-name", "s"],
        ["idp-cli", "status", "--stack-name", "s", "--profile=acct-b"],
        ["idp-cli", "status", "--profile", "acct-b", "--stack-name", "s"],
    ],
    ids=["equals-first", "equals-last", "space-separated"],
)
def test_both_spellings_select_the_profile_for_the_run(monkeypatch, argv):
    """`--profile=NAME` is the same option as `--profile NAME`.

    It used to be recognised only space-separated, so `--profile=acct-b` reached
    Click as an unknown option of the command, or, where a command accepted one,
    ran under the default credentials: the account the user did not ask for.
    """
    from idp_cli import hints

    remaining = _run_main(monkeypatch, argv)

    assert remaining == ["status", "--stack-name", "s"]
    assert os.environ["AWS_PROFILE"] == "acct-b"
    assert os.environ["AWS_DEFAULT_PROFILE"] == "acct-b"
    assert hints.invocation_profile() == "acct-b"
    assert hints.command("status", stack_name="s") == (
        "idp-cli status --stack-name s --profile acct-b"
    )


@pytest.mark.unit
def test_the_profile_overrides_an_ambient_aws_profile(monkeypatch):
    """An AWS_PROFILE already in the environment does not win over --profile.

    Setting only AWS_DEFAULT_PROFILE left it in force for every process that reads
    AWS_PROFILE first (the AWS CLI, SAM, Terraform).
    """
    from botocore.session import Session as CoreSession

    monkeypatch.setenv("AWS_PROFILE", "ambient")
    _run_main(monkeypatch, ["idp-cli", "status", "--profile=acct-b"])

    assert os.environ["AWS_PROFILE"] == "acct-b"
    assert os.environ["AWS_DEFAULT_PROFILE"] == "acct-b"
    # The profile a boto3 session of this run resolves, read without loading it
    # (the config file is os.devnull here, so loading a named profile raises).
    assert CoreSession().get_config_variable("profile") == "acct-b"


@pytest.mark.unit
def test_the_same_profile_twice_is_accepted_and_removed_both_times(monkeypatch):
    remaining = _run_main(
        monkeypatch,
        ["idp-cli", "--profile", "acct-b", "status", "--profile=acct-b"],
    )

    assert remaining == ["status"]
    assert os.environ["AWS_PROFILE"] == "acct-b"


@pytest.mark.unit
@pytest.mark.parametrize(
    "argv",
    [
        ["idp-cli", "--profile", "acct-a", "status", "--profile", "acct-b"],
        ["idp-cli", "--profile=acct-a", "status", "--profile", "acct-b"],
        ["idp-cli", "--profile", "acct-a", "status", "--profile=acct-b"],
    ],
    ids=["space-space", "equals-space", "space-equals"],
)
def test_two_different_profiles_are_refused(monkeypatch, capsys, argv):
    """Two accounts on one command line is a mistake to report, not to resolve.

    The second occurrence used to be passed through to Click untouched.
    """
    from idp_cli import cli as cli_module

    monkeypatch.setattr("sys.argv", list(argv))
    with patch.object(cli_module, "cli") as mock_cli:
        with pytest.raises(SystemExit) as exit_info:
            cli_module.main()

    assert exit_info.value.code == 2
    mock_cli.assert_not_called()
    assert "AWS_PROFILE" not in os.environ
    assert "AWS_DEFAULT_PROFILE" not in os.environ
    assert "acct-a, acct-b" in capsys.readouterr().out


@pytest.mark.unit
@pytest.mark.parametrize(
    "argv",
    [
        ["idp-cli", "status", "--profile"],
        ["idp-cli", "status", "--profile="],
        ["idp-cli", "status", "--profile", "--stack-name", "s"],
    ],
    ids=["at-the-end", "empty-equals", "followed-by-an-option"],
)
def test_a_profile_with_no_name_is_refused(monkeypatch, capsys, argv):
    """No name must not mean the default credentials: that is another account."""
    from idp_cli import cli as cli_module

    monkeypatch.setattr("sys.argv", list(argv))
    with patch.object(cli_module, "cli") as mock_cli:
        with pytest.raises(SystemExit) as exit_info:
            cli_module.main()

    assert exit_info.value.code == 2
    mock_cli.assert_not_called()
    assert "AWS_PROFILE" not in os.environ
    assert "--profile needs an AWS profile name" in capsys.readouterr().out


@pytest.mark.unit
def test_a_profile_after_a_double_dash_is_left_for_the_command(monkeypatch):
    """`--` ends option parsing, for Click and so for the global option too."""
    remaining = _run_main(monkeypatch, ["idp-cli", "status", "--", "--profile", "x"])

    assert remaining == ["status", "--", "--profile", "x"]
    assert "AWS_PROFILE" not in os.environ


@pytest.mark.unit
@pytest.mark.parametrize(
    "profile_args",
    [["--profile", "acct-b"], ["--profile=acct-b"]],
    ids=["space-separated", "equals"],
)
def test_a_command_with_its_own_profile_option_is_given_the_global_one(
    monkeypatch, profile_args
):
    """`remove-deleted-stack-resources --profile x` passes x to the sweep.

    main() takes every --profile out of the arguments, so that command's own option
    is never set by Click; it is handed the profile main() recorded instead. Before,
    the space-separated form reached the sweep as no profile at all.
    """
    from idp_cli import cli as cli_module

    client = MagicMock()
    client.stack.cleanup_orphaned.return_value = MagicMock(results={})
    monkeypatch.setattr(
        "sys.argv",
        ["idp-cli", "remove-deleted-stack-resources", "--dry-run", *profile_args],
    )
    with patch.object(cli_module, "IDPClient", return_value=client):
        with pytest.raises(SystemExit):
            cli_module.main()

    assert client.stack.cleanup_orphaned.call_args.kwargs["profile"] == "acct-b"


@pytest.mark.unit
def test_the_hermetic_fixture_removes_a_profile_main_sets(monkeypatch):
    """The profile `main()` puts into the environment does not outlive the test.

    `monkeypatch.delenv` on a variable that is absent records nothing to restore,
    so the autouse fixture used to let a profile set during a test reach every later
    test on the worker, each then building boto3 sessions for a profile that does
    not exist. This drives the fixture's own body with a fresh MonkeyPatch and
    undoes it, as pytest's teardown does.
    """
    from tests.conftest import hermetic_aws_environment

    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_PROFILE", raising=False)
    body = hermetic_aws_environment.__wrapped__
    inner = pytest.MonkeyPatch()
    try:
        body(inner)
        _run_main(inner, ["idp-cli", "status", "--profile=acct-b"])
        assert os.environ["AWS_PROFILE"] == "acct-b"
    finally:
        inner.undo()

    assert "AWS_PROFILE" not in os.environ
    assert "AWS_DEFAULT_PROFILE" not in os.environ
