# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""`idp-feature-cli deploy --parameters`, and what an update does with the
parameters it is not given.

The defect: `deploy` had no way to pass a template parameter, and an update of an
installed extension submitted only the parameters the CLI manages, so
CloudFormation gave every other one its template default. Measured live, an
extension's `CoreWorkflowsIamApiUrl` and `CoreWorkflowsIamApiId` went back to
empty on update and a working integration broke.

`deploy` now takes `--parameters key=value,key2=value2`, read by the same parser
as `idp-cli deploy` and `deploy-pack` (`idp_feature_sdk/parameters.py`, a
byte-identical copy of `idp_cli/parameters.py`). A key is checked against the
template's `Parameters` first, and on an update every parameter the stack has
that is not given is submitted with `UsePreviousValue`, as `idp-cli deploy` does
for the host stack (`stack_parameters.stack_parameters`).

CloudFormation is a fake that records the call, because moto's
`ValidateTemplate(TemplateURL=...)` reports no parameters and moto does not model
`UsePreviousValue`: both would leave these assertions passing for the wrong
reason.
"""

from __future__ import annotations

from typing import Any

import boto3
import pytest
from click.testing import CliRunner
from rich.console import Console

from idp_feature_sdk import stack_parameters as sp
from idp_feature_sdk.cli import main
from idp_feature_sdk.pack import create_or_update_stack

pytestmark = pytest.mark.unit

_HOST = "idp-main"
_STACK = f"{_HOST}-feature-demo-feature"
_ARN = "arn:aws:cloudformation:us-east-1:123456789012:stack/x/abc"
_URL = "https://published-bkt.s3.us-east-1.amazonaws.com/extensions/demo-feature/template.yaml"
_SECRET = "do-not-print-me-7f3a"

#: The published template's parameters: (name, default, NoEcho).
_DECLARED = [
    ("MainStackName", None, False),
    ("FeatureBucket", None, False),
    ("HostValueSource", "exports", False),
    ("LogLevel", "INFO", False),
    ("CoreWorkflowsIamApiUrl", "", False),
    ("CoreWorkflowsIamApiId", "", False),
    ("ApiToken", "", True),
]


class _Cfn:
    """Records stack operations; ``stacks`` maps a name to its parameters."""

    def __init__(self, stacks: dict[str, dict[str, str]], defaults=None) -> None:
        self.stacks = stacks
        # The defaults of the template the feature stack runs now.
        self.running_defaults = defaults or {n: d for n, d, _ in _DECLARED}
        self.created: list[dict] = []
        self.updated: list[dict] = []

    def describe_stacks(self, StackName: str):  # noqa: N803 - boto3 casing
        name = _STACK if StackName == _ARN else StackName
        if name not in self.stacks:
            raise RuntimeError(f"ValidationError: Stack with id {name} does not exist")
        return {
            "Stacks": [
                {
                    "StackName": name,
                    "StackId": _ARN,
                    "StackStatus": "UPDATE_COMPLETE",
                    "Parameters": [
                        {"ParameterKey": k, "ParameterValue": v}
                        for k, v in self.stacks[name].items()
                    ],
                }
            ]
        }

    def validate_template(self, TemplateURL: str):  # noqa: N803
        return {
            "Parameters": [
                {
                    "ParameterKey": n,
                    "NoEcho": e,
                    **({"DefaultValue": d} if d is not None else {}),
                }
                for n, d, e in _DECLARED
            ]
        }

    def get_template_summary(self, StackName: str):  # noqa: N803
        return {
            "Parameters": [
                {"ParameterKey": n, **({"DefaultValue": d} if d is not None else {})}
                for n, d in self.running_defaults.items()
            ]
        }

    def create_stack(self, **kwargs):
        self.created.append(kwargs)
        return {"StackId": _ARN}

    def update_stack(self, **kwargs):
        self.updated.append(kwargs)
        return {"StackId": _ARN}


class _Ssm:
    def get_parameter(self, Name: str):  # noqa: N803
        if Name.endswith("/ContractVersion"):
            return {"Parameter": {"Value": "1"}}
        raise RuntimeError("ParameterNotFound")


@pytest.fixture
def aws(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("COLUMNS", "400")
    cfn = _Cfn({_HOST: {}})
    real = boto3.client

    def _client(service, *args, **kwargs):
        if service == "cloudformation":
            return cfn
        if service == "ssm":
            return _Ssm()
        return real(service, *args, **kwargs)

    monkeypatch.setattr(boto3, "client", _client)
    return cfn


def _deploy(*extra: str):
    return CliRunner().invoke(
        main,
        [
            "deploy",
            "--template-url",
            _URL,
            "--host-stack-name",
            _HOST,
            "--region",
            "us-east-1",
            *extra,
        ],
    )


def _sent(call: dict) -> dict[str, Any]:
    return {
        p["ParameterKey"]: (
            "<previous>" if p.get("UsePreviousValue") else p["ParameterValue"]
        )
        for p in call["Parameters"]
    }


def _installed(cfn: _Cfn, **values: str) -> None:
    cfn.stacks[_STACK] = {
        "MainStackName": _HOST,
        "FeatureBucket": "published-bkt",
        "HostValueSource": "ssm",
        "LogLevel": "INFO",
        "CoreWorkflowsIamApiUrl": "",
        "CoreWorkflowsIamApiId": "",
        "ApiToken": "****",
        **values,
    }


# ---------------------------------------------------------------- create
def test_a_create_submits_the_parameters_given(aws):
    result = _deploy(
        "--parameters",
        "CoreWorkflowsIamApiUrl=https://api.example.com/v1?a=1,CoreWorkflowsIamApiId=abc123",
    )
    assert result.exit_code == 0, result.output
    (call,) = aws.created
    sent = _sent(call)
    assert sent["CoreWorkflowsIamApiUrl"] == "https://api.example.com/v1?a=1"
    assert sent["CoreWorkflowsIamApiId"] == "abc123"
    assert sent["MainStackName"] == _HOST and sent["HostValueSource"] == "ssm"
    # Everything else takes its template default on a create.
    assert "LogLevel" not in sent and "<previous>" not in sent.values()


# ---------------------------------------------------------------- update
def test_an_update_without_parameters_keeps_every_value(aws):
    """The incident: the integration's endpoint parameters survive an update
    that does not name them."""
    _installed(aws, CoreWorkflowsIamApiUrl="https://api", CoreWorkflowsIamApiId="abc")
    result = _deploy()
    assert result.exit_code == 0, result.output
    (call,) = aws.updated
    sent = _sent(call)
    assert sent["CoreWorkflowsIamApiUrl"] == "<previous>"
    assert sent["CoreWorkflowsIamApiId"] == "<previous>"
    assert sent["ApiToken"] == "<previous>"
    assert sent["LogLevel"] == "<previous>"
    # The installer's own parameters are still set by it.
    assert sent["MainStackName"] == _HOST
    assert sent["FeatureBucket"] == "published-bkt"
    assert sent["HostValueSource"] == "ssm"


def test_an_update_with_a_changed_value_submits_it(aws):
    _installed(aws, CoreWorkflowsIamApiUrl="https://old", CoreWorkflowsIamApiId="abc")
    result = _deploy("--parameters", "CoreWorkflowsIamApiUrl=https://new")
    assert result.exit_code == 0, result.output
    sent = _sent(aws.updated[0])
    assert sent["CoreWorkflowsIamApiUrl"] == "https://new"
    assert sent["CoreWorkflowsIamApiId"] == "<previous>"


def test_a_dedicated_option_left_off_is_kept_too(aws):
    """`--log-level` used to be the only way to set LogLevel, and leaving it off
    an update reset it to the default."""
    _installed(aws, LogLevel="DEBUG")
    assert _deploy().exit_code == 0
    assert _sent(aws.updated[0])["LogLevel"] == "<previous>"


def test_a_parameters_value_wins_over_the_dedicated_option(aws):
    """As in `idp-cli deploy`, which applies `--parameters` after its options."""
    result = _deploy("--log-level", "WARN", "--parameters", "LogLevel=DEBUG")
    assert result.exit_code == 0, result.output
    assert _sent(aws.created[0])["LogLevel"] == "DEBUG"


# ---------------------------------------------------------------- refusals
def test_an_unknown_key_is_refused_with_the_valid_ones(aws):
    result = _deploy("--parameters", "CoreWorkflowsIamApiURL=https://api")
    assert result.exit_code == 1
    assert "CoreWorkflowsIamApiURL" in result.output
    assert (
        "ApiToken, CoreWorkflowsIamApiId, CoreWorkflowsIamApiUrl, LogLevel"
        in result.output
    )
    assert aws.created == [] and aws.updated == []


@pytest.mark.parametrize("key", ["MainStackName", "FeatureBucket", "HostValueSource"])
def test_a_key_the_installer_sets_is_refused(aws, key):
    result = _deploy("--parameters", f"{key}=other")
    assert result.exit_code == 1
    assert "installer sets" in result.output
    assert aws.created == []


def test_text_the_parser_cannot_read_is_reported_as_idp_cli_reports_it(aws):
    """The shared parser's warning, word for word what `idp-cli deploy` prints."""
    result = _deploy("--parameters", "JustAKey,LogLevel=DEBUG")
    assert result.exit_code == 0, result.output
    assert "JustAKey" in result.output and "expected key=value" in result.output
    assert _sent(aws.created[0])["LogLevel"] == "DEBUG"


def test_parameters_do_not_apply_to_destroy(aws, tmp_path):
    result = CliRunner().invoke(
        main,
        [
            "deploy",
            "--terraform",
            "--destroy",
            "--terraform-dir",
            str(tmp_path),
            "--host-stack-name",
            _HOST,
            "--region",
            "us-east-1",
            "--parameters",
            "LogLevel=DEBUG",
        ],
    )
    assert result.exit_code == 1 and "--destroy" in result.output


# ---------------------------------------------------------------- NoEcho
def test_a_noecho_value_is_never_printed(aws):
    result = _deploy("--parameters", f"ApiToken={_SECRET}", "--wait")
    assert _SECRET not in result.output
    assert "ApiToken = (NoEcho, set)" in result.output
    assert _sent(aws.created[0])["ApiToken"] == _SECRET


def test_a_kept_parameter_is_shown_as_kept(aws):
    _installed(aws, CoreWorkflowsIamApiUrl="https://api")
    result = _deploy()
    assert "CoreWorkflowsIamApiUrl = (previous value kept)" in result.output


# ------------------------------------------------- the rule, against fakes
def _specs(**defaults):
    return {k: sp.ParameterSpec(default=v) for k, v in defaults.items()}


def test_a_value_still_at_an_old_default_follows_a_changed_default():
    """A publish-baked default (a pack's FeatureVersion, a pinned model revision)
    must move to the new release; only a value someone set is kept."""
    params = sp.stack_parameters(
        {},
        declared=_specs(FeatureVersion="2.0.0", Url=""),
        current={"FeatureVersion": "1.0.0", "Url": "https://api"},
        previous_defaults={"FeatureVersion": "1.0.0", "Url": ""},
    )
    assert params == [{"ParameterKey": "Url", "UsePreviousValue": True}]


def test_a_set_value_is_kept_even_when_the_default_changes():
    params = sp.stack_parameters(
        {},
        declared=_specs(LogLevel="WARN"),
        current={"LogLevel": "DEBUG"},
        previous_defaults={"LogLevel": "INFO"},
    )
    assert params == [{"ParameterKey": "LogLevel", "UsePreviousValue": True}]


def test_a_noecho_value_is_kept_whatever_the_defaults_say():
    params = sp.stack_parameters(
        {},
        declared={"Token": sp.ParameterSpec(no_echo=True, default="b")},
        current={"Token": "****"},
        previous_defaults={"Token": "****"},
    )
    assert params == [{"ParameterKey": "Token", "UsePreviousValue": True}]


def test_unreadable_running_defaults_keep_every_value():
    params = sp.stack_parameters(
        {},
        declared=_specs(FeatureVersion="2.0.0"),
        current={"FeatureVersion": "1.0.0"},
        previous_defaults=None,
    )
    assert params == [{"ParameterKey": "FeatureVersion", "UsePreviousValue": True}]


def test_a_parameter_the_new_template_drops_is_not_submitted():
    params = sp.stack_parameters(
        {}, declared=_specs(A="x"), current={"A": "1", "Gone": "2"}
    )
    assert params == [{"ParameterKey": "A", "UsePreviousValue": True}]


def test_a_refused_template_summary_keeps_every_value():
    class _Denied(_Cfn):
        def get_template_summary(self, StackName):  # noqa: N803
            raise RuntimeError("AccessDenied")

    cfn = _Denied({_STACK: {"FeatureVersion": "1.0.0"}})
    console = Console(record=True, width=300)
    create_or_update_stack(
        cfn=cfn,
        stack_name=_STACK,
        template_url=_URL,
        parameters=[],
        wait=False,
        console=console,
        declared_parameters=_specs(FeatureVersion="2.0.0"),
    )
    assert _sent(cfn.updated[0]) == {"FeatureVersion": "<previous>"}
    assert "Could not read the defaults" in console.export_text()
