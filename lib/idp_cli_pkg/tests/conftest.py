# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Test configuration and fixtures for idp_cli tests
"""

import json
import os
import sys
from pathlib import Path
from typing import NamedTuple

import pytest

# Set a region and dummy credentials BEFORE anything imports boto3, for the same
# reason idp_common's conftest does: this package is a deployment CLI and it builds
# boto3 clients inside command bodies, so a client can be constructed during
# collection as well as during a test. CI has neither a region nor credentials, a
# developer machine has both, and `botocore` raises NoRegionError only in the
# former — which is how a suite passes locally and fails in CI. `setdefault` so a
# deliberately-exported region still wins for anyone debugging.
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
os.environ.setdefault("AWS_SESSION_TOKEN", "testing")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")
# No IMDS lookup: without this, a missing credential turns into a multi-second
# connect attempt to 169.254.169.254 rather than an immediate failure.
os.environ.setdefault("AWS_EC2_METADATA_DISABLED", "true")

# Add idp_common_pkg to Python path for testing
# This mirrors the production code's approach of dynamically adding the path
# Since idp_cli_pkg is in lib/, we go up to lib/ level and find idp_common_pkg there
project_root = Path(__file__).parent.parent.parent  # lib/
idp_common_path = project_root / "idp_common_pkg"

if idp_common_path.exists():
    sys.path.insert(0, str(idp_common_path))
else:
    raise RuntimeError(
        f"idp_common_pkg not found at expected location: {idp_common_path}"
    )


@pytest.fixture(autouse=True)
def unstyled_cli_console():
    """
    Render CLI output unstyled at a fixed width, so assertions are about CONTENT.

    Two environment-dependent renderings used to decide whether the suite passed
    (issues 714 and 905):

    - **Colour.** `CliRunner` captures into a non-tty stream, so Rich normally
      disables styling by itself and the suite passes. Set `FORCE_COLOR=1` — or
      run under a pty, as some CI runners do — and Rich highlights, so
      `assert "--config-revision 7" in output` fails on the `\\x1b[1;36m` sitting
      between the flag and its value.
    - **Width.** With no tty Rich falls back to 80 columns and ellipsizes the
      wider table columns, so a test passed standalone and failed in the suite.

    `Console(force_terminal=False)` settles the first: an explicit `False` beats
    `FORCE_COLOR` in the environment, and a non-terminal console emits no ANSI at
    all. Note `no_color=True` is NOT enough — it drops colour but keeps `bold`,
    so escapes still land mid-assertion. `width=200` settles the second; assigning
    the width overrides Rich's detection outright, which is why `COLUMNS` has no
    effect here.

    Autouse and package-wide on purpose. As a per-test fixture this was easy to
    omit from a new test, which then carried the same sensitivity back in.

    `err_console` — the stderr console the payload-bearing commands send their
    progress lines to — is pinned the same way. `CliRunner.result.output` is the
    two streams combined, so an unpinned stderr console would put escapes into the
    text most of this suite asserts on, in exactly the way this fixture exists to
    prevent.

    `idp_cli.display` builds a console of its own at import, and the follow-up
    commands a command prints (the monitoring and `test-result` hints) come from
    it, so it is pinned too. A test that captures it pins it again over this.
    """
    from rich.console import Console

    from idp_cli import cli as cli_module
    from idp_cli import display as display_module

    original = cli_module.console
    original_err = cli_module.err_console
    original_display = display_module.console
    cli_module.console = Console(width=200, force_terminal=False)
    cli_module.err_console = Console(stderr=True, width=200, force_terminal=False)
    display_module.console = Console(width=200, force_terminal=False)
    try:
        yield cli_module.console
    finally:
        cli_module.console = original
        cli_module.err_console = original_err
        display_module.console = original_display


@pytest.fixture(autouse=True)
def hermetic_aws_environment(monkeypatch):
    """
    Make every test see the same AWS environment: a region, dummy credentials, and
    no profile or config file from the machine it runs on.

    The module-level `setdefault` block above covers import time. This covers run
    time, and it removes things rather than adding them: `AWS_PROFILE` and a real
    `~/.aws/config` are present on a developer machine and absent in CI, and a
    command that resolves a profile behaves differently in the two places. Pointing
    both file variables at `os.devnull` is what makes a developer run reproduce a CI
    run, which is the whole point.

    `AWS_PROFILE` is deleted rather than set, because this suite has tests that
    assert what `--profile` does to the session boto3 builds; leaving an ambient one
    in place would let such a test pass for the wrong reason.
    """
    # Set, then deleted: `delenv` on a variable that is absent records nothing to
    # restore, so a profile `main()` sets during the test would outlive it. Setting
    # it first registers the variable, and teardown then removes whatever the test
    # left in it.
    for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
        monkeypatch.setenv(name, "placeholder")
        monkeypatch.delenv(name)
    monkeypatch.setenv("AWS_CONFIG_FILE", os.devnull)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", os.devnull)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    # `main()` records the --profile it was given for the commands the CLI prints
    # (`idp_cli.hints`); a test that runs `main()` with one would otherwise put
    # `--profile` into the printed commands of every later test on the worker.
    from idp_cli import hints

    monkeypatch.setattr(hints, "_invocation_profile", None)


@pytest.fixture(autouse=True)
def _no_leftover_deployment_binding():
    """Start every test with no stack bound through `idp_common.deployment_env`.

    A public SDK operation restores the previous binding when it returns
    (`idp_sdk._core.call_scope.isolated_calls` wraps each one in
    `idp_common.deployment_env.isolated()`), so nothing it bound outlives the call.
    A test that drives a private helper directly (`_configure_config_env`,
    `_run_with_stack`, ...), or a CLI command run in-process, binds in the test's
    own context with nothing to undo it, and the next test on the same worker
    would read that stack's values.
    """
    from idp_common import deployment_env

    deployment_env.clear()
    yield


@pytest.fixture(autouse=True)
def no_outbound_http(monkeypatch):
    """
    Fail loudly if a test reaches the network, naming the URL it tried to reach.

    This package deploys CloudFormation stacks, empties S3 buckets and stops Step
    Functions executions. A test that builds a real client by accident does not fail
    — it succeeds against whatever account the ambient credentials point at, which on
    a developer machine is a live deployment. Dummy credentials are not enough on
    their own: the request is still sent, and `DeleteStack` does not need to succeed
    to be a problem.

    The seam is `botocore.httpsession.URLLib3Session.send`, the single point every
    botocore request passes through on its way out. `moto` short-circuits earlier, on
    botocore's `before-send` event, so a `mock_aws` test never reaches this and needs
    no exemption; a `MagicMock` client never reaches it either. What does reach it is
    exactly the mistake worth catching.
    """
    from botocore.httpsession import URLLib3Session

    def _refuse(self, request):
        raise RuntimeError(
            "This test attempted a real network request to "
            f"{getattr(request, 'url', '<unknown>')}. Use moto (mock_aws) or patch "
            "the client; see the no_outbound_http fixture in tests/conftest.py."
        )

    monkeypatch.setattr(URLLib3Session, "send", _refuse)


class ApiCall(NamedTuple):
    """One AWS API call a command made, as botocore received it."""

    service: str
    operation: str
    params: dict


class ApiCallLog(list):
    """The AWS API calls a command made, in order, with a couple of accessors."""

    def of(self, operation: str) -> list[ApiCall]:
        """Every call to `operation`, e.g. `of("CreateStack")`."""
        return [call for call in self if call.operation == operation]

    def only(self, operation: str) -> ApiCall:
        """The single call to `operation`; fails if there were none or several.

        Asserting "exactly one" is usually the interesting half. A command that
        submits `CreateStack` twice, or that submits it once per page of some
        paginated input, is a defect a `MagicMock` would absorb silently.
        """
        matches = self.of(operation)
        assert len(matches) == 1, (
            f"expected exactly one {operation} call, got {len(matches)}: "
            f"{[c.operation for c in self]}"
        )
        return matches[0]

    def operations(self) -> list[str]:
        return [call.operation for call in self]


@pytest.fixture
def api_calls(monkeypatch):
    """
    Record the AWS API calls a command makes, with the exact parameters botocore got.

    Opt-in, and composes with `moto`: it wraps `BaseClient._make_api_call` and then
    delegates, so under `mock_aws` the call still really happens and the service state
    is still there to read back afterwards.

    It exists because the two questions this CLI is judged on are *which* API call a
    command made and with *what* — which CloudFormation parameters, which capability
    flags, which region, whether `DisableRollback` was set — and for several of those
    `describe_stacks` cannot answer: moto fills every parameter the template declares
    with its default, so a parameter the command never submitted is indistinguishable
    from one it submitted at the default value. The submitted request is the only place
    that distinction is visible.
    """
    from botocore.client import BaseClient

    calls = ApiCallLog()
    original = BaseClient._make_api_call

    def _recording(self, operation_name, api_params):
        calls.append(
            ApiCall(self.meta.service_model.service_name, operation_name, api_params)
        )
        return original(self, operation_name, api_params)

    monkeypatch.setattr(BaseClient, "_make_api_call", _recording)
    return calls


#: The CloudFormation parameters the root template declares that this CLI passes by
#: name. A test template must declare a superset of whatever the command under test
#: submits, because CloudFormation (and moto) reject an undeclared parameter — which
#: is itself the defect that shipped as `EnableHITL` and is worth keeping reachable.
IDP_TEMPLATE_PARAMETERS = (
    "AdminEmail",
    "MaxConcurrentWorkflows",
    "LogLevel",
    "CustomConfigPath",
    "DataRetentionInDays",
    "ErrorThreshold",
    "ExternalIdPType",
    "ExternalIdPEmailMutable",
    "EnableJobsApi",
)


@pytest.fixture
def cfn_template_file(tmp_path):
    """
    Write a small but genuinely valid CloudFormation template and return its path.

    Used with `moto` so the deploy path runs `CreateStack`/`UpdateStack` for real and
    the submitted parameter set can be read back. Real enough for CloudFormation to
    accept and to validate parameters against, and small enough to stay under the
    51,200-byte inline limit — over that the SDK diverts to an S3 upload, which is a
    different code path and not the one most tests mean to exercise.

    Call it with `extra_parameters=` to declare a parameter a specific test submits.
    """

    def _write(
        extra_parameters: tuple[str, ...] = (), outputs: dict | None = None
    ) -> str:
        parameters = {
            name: {"Type": "String", "Default": ""}
            for name in (*IDP_TEMPLATE_PARAMETERS, *extra_parameters)
        }
        template = {
            "AWSTemplateFormatVersion": "2010-09-09",
            "Description": "Test double for the IDP root template",
            "Parameters": parameters,
            "Resources": {"Topic": {"Type": "AWS::SNS::Topic", "Properties": {}}},
            "Outputs": {
                name: {"Value": value}
                for name, value in (
                    outputs
                    or {
                        "ApplicationWebURL": "https://idp.example.invalid/",
                        "S3InputBucketName": "input-bucket",
                        "S3OutputBucketName": "output-bucket",
                    }
                ).items()
            },
        }
        path = tmp_path / "idp-main-test.json"
        path.write_text(json.dumps(template), encoding="utf-8")
        return str(path)

    return _write


FIRST_PARTY_UNDER_TEST = (
    "idp_cli",
    "idp_common",
    "idp_sdk",
)


# Fail fast if a first-party package resolves outside this checkout. These tests import
# the library as an external dependency, so nothing puts its source on `sys.path` and the
# editable-install pointer alone decides which revision runs. On a machine sharing one
# interpreter between checkouts that pointer is rewritten by whoever last ran
# `make test-cicd`, and the wrong tree produces a green run describing other code.
#
# The imports sit inside the function deliberately: this block is appended after a
# module's own imports, and module-level imports there are an E402 lint failure.
#
# Rationale, and the identity-vs-ancestry distinction:
# scripts/tests/first_party_provenance.py
def _assert_first_party_provenance(packages):
    import pathlib as _pathlib
    import sys as _sys

    for ancestor in _pathlib.Path(__file__).resolve().parents:
        gate = ancestor / "scripts" / "tests" / "first_party_provenance.py"
        if not gate.is_file():
            continue
        _sys.path.insert(0, str(gate.parent))
        try:
            from first_party_provenance import assert_resolves_in

            for package in packages:
                assert_resolves_in(package, __file__)
        finally:
            # By value: assert_resolves_in puts this checkout's roots first on
            # sys.path, so position 0 is no longer the entry added above.
            _sys.path.remove(str(gate.parent))
        return


_assert_first_party_provenance(FIRST_PARTY_UNDER_TEST)


# Reuse the data botocore parsed for one AWS session in the next one, so that creating a
# client in a test costs less (#3073), and fail the run if a test changed that data. The
# repository's root conftest.py does this for most suites, but pytest does not load it
# here, because this package has its own pytest.ini. See
# scripts/tests/shared_botocore_cache.py.
def _share_botocore_cache():
    import pathlib as _pathlib
    import sys as _sys

    for ancestor in _pathlib.Path(__file__).resolve().parents:
        helper = ancestor / "scripts" / "tests"
        if not (helper / "shared_botocore_cache.py").is_file():
            continue
        _sys.path.insert(0, str(helper))
        try:
            from shared_botocore_cache import fixture, install

            install()
            return fixture()
        finally:
            _sys.path.pop(0)
    return None


shared_botocore_data = _share_botocore_cache()
