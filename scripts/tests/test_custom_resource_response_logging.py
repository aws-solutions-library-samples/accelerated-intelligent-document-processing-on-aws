# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Custom-resource responses are sent without writing their body to the log.

The ``cfnresponse`` module CloudFormation supplies to an inline (``ZipFile`` /
``InlineCode``) Python function prints the whole response body, ``Data``
included, before it sends it, at every log level. ``NoEcho`` only masks the
value where CloudFormation shows the resource; it does not change what the
function writes to its own log group. So an inline handler whose ``Data`` holds a
value that should not be printed has to send the response itself.

This file asserts three things:

- no inline function whose response ``Data`` carries such a value imports
  ``cfnresponse``. Discovery is by content over every template
  ``scripts/discover_templates.sh`` finds, and a function counts as carrying one
  when it reads Secrets Manager, passes ``noEcho``, or sends a ``Data`` key whose
  name says so;
- the sender ``ResolveOIDCClientSecretFunction`` carries, run on real events with
  stdout and every log record captured, sends the expected response and writes
  neither the value nor the body anywhere;
- the shared sender every packaged custom-resource handler answers through
  (``idp_common.cfn.custom_resource.send``), and the vendored ``cfnresponse.py``
  the remaining packaged functions carry (and the Terraform
  bridge supplies to inline code) log neither the ``Data`` values nor the body.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import logging
import re
import subprocess
import sys
import types
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from gate_premises import load_template

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
VENDORED = REPO / "src/lambda/ipset_updater/cfnresponse.py"

SENSITIVE_KEY = re.compile(
    r"secret|password|passwd|token|credential|private_?key|api_?key", re.I
)
SENTINEL = "s3ntinel-value-0123456789"
STACK_ID = "arn:aws:cloudformation:us-east-1:123456789012:stack/my-stack/guid"
RESPONSE_URL = (
    "https://cloudformation-custom-resource-response.example/x?X-Amz-Signature=abc"
)
CONTEXT = SimpleNamespace(log_stream_name="2026/12/17/[$LATEST]abc")


def _templates() -> list[str]:
    out = subprocess.run(
        ["scripts/discover_templates.sh", "cfn"],
        cwd=REPO,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [line for line in out.split() if line]


def _inline_code(props: dict[str, Any]) -> Any:
    code = props.get("InlineCode")
    if code is None and isinstance(props.get("Code"), dict):
        code = props["Code"].get("ZipFile")
    return code


def _inline_python() -> list[tuple[str, str, str]]:
    """(template, logical id, source) of every inline function that parses as Python."""
    found = []
    for template in _templates():
        resources = load_template(template).get("Resources") or {}
        for lid, res in resources.items():
            if not isinstance(res, dict):
                continue
            code = _inline_code(res.get("Properties") or {})
            if not isinstance(code, str):
                continue
            try:
                ast.parse(code)
            except SyntaxError:
                continue
            found.append((template, lid, code))
    return found


INLINE = _inline_python()


def _imports_cfnresponse(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(
            a.name == "cfnresponse" for a in node.names
        ):
            return True
        if isinstance(node, ast.ImportFrom) and node.module == "cfnresponse":
            return True
    return False


def _data_keys(tree: ast.AST) -> set[str]:
    """Every string key of a dict literal, or subscript assignment, in the source."""
    keys: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            keys.update(
                k.value
                for k in node.keys
                if isinstance(k, ast.Constant) and isinstance(k.value, str)
            )
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Subscript) and isinstance(
                    target.slice, ast.Constant
                ):
                    keys.add(str(target.slice.value))
    return keys


def _send_data_keys(tree: ast.AST) -> set[str]:
    """Keys of the ``Data`` argument of each ``cfnresponse.send`` call.

    A dict literal is read directly; a name is resolved to the dict literals and
    subscript assignments bound to it anywhere in the source.
    """
    keys: set[str] = set()
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and ast.unparse(node.func) in ("cfnresponse.send", "send")
        ):
            continue
        data = node.args[3] if len(node.args) > 3 else None
        for kw in node.keywords:
            if kw.arg == "responseData":
                data = kw.value
        if isinstance(data, ast.Dict):
            keys |= _data_keys(data)
        elif isinstance(data, ast.Name):
            for other in ast.walk(tree):
                if isinstance(other, ast.Assign):
                    for target in other.targets:
                        if isinstance(target, ast.Name) and target.id == data.id:
                            keys |= _data_keys(other.value)
                        if (
                            isinstance(target, ast.Subscript)
                            and isinstance(target.value, ast.Name)
                            and target.value.id == data.id
                            and isinstance(target.slice, ast.Constant)
                        ):
                            keys.add(str(target.slice.value))
    return keys


def _carries_a_value_not_to_print(code: str) -> list[str]:
    """Why an inline source's response must not go through ``cfnresponse``."""
    tree = ast.parse(code)
    why = []
    if "get_secret_value" in code:
        why.append("reads Secrets Manager")
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == "noEcho":
            why.append("passes noEcho")
        if isinstance(node, ast.Call) and len(node.args) > 5:
            if ast.unparse(node.func) == "cfnresponse.send":
                why.append("passes noEcho")
    sensitive = sorted(k for k in _send_data_keys(tree) if SENSITIVE_KEY.search(k))
    if sensitive:
        why.append(f"sends Data keys {sensitive}")
    return why


def test_the_discovery_finds_the_inline_functions():
    """Non-vacuity: an empty list would make the parametrised test collect nothing.

    The main deployment's handlers are container images, and each stack's one
    inline function (the image bootstrap) carries a publish-time token rather than
    Python, so the inline functions left are those of the other templates, such as
    the live checks' throwaway OIDC provider."""
    names = {lid for _t, lid, _c in INLINE}
    assert "IdpFunction" in names, names


@pytest.mark.parametrize(
    "code,expected",
    [
        (
            "import cfnresponse\nx = boto3.client('s').get_secret_value(SecretId=a)",
            True,
        ),
        (
            "import cfnresponse\ncfnresponse.send(e, c, 'S', {}, 'id', noEcho=True)",
            True,
        ),
        (
            "import cfnresponse\ncfnresponse.send(e, c, 'S', {'ClientSecret': v}, 'id')",
            True,
        ),
        (
            "import cfnresponse\nd = {}\nd['ApiKey'] = v\ncfnresponse.send(e, c, 'S', d)",
            True,
        ),
        (
            "import cfnresponse\ncfnresponse.send(e, c, 'S', {'Lowercase': v}, 'id')",
            False,
        ),
    ],
)
def test_the_rule_recognises_a_value_not_to_print(code, expected):
    assert bool(_carries_a_value_not_to_print(code)) is expected


@pytest.mark.parametrize(
    "template,lid,code", INLINE, ids=[f"{t}:{lid}" for t, lid, _c in INLINE]
)
def test_no_inline_function_prints_a_value_through_cfnresponse(template, lid, code):
    if not _imports_cfnresponse(ast.parse(code)):
        return
    why = _carries_a_value_not_to_print(code)
    assert not why, (
        f"{template}:{lid} imports cfnresponse and {', '.join(why)}. CloudFormation's "
        "module prints the whole response body, Data included, to the function's "
        "log; send the response with a sender that does not, as "
        "idp_common.cfn.custom_resource.send does"
    )


# --------------------------------------------------------------------------- #
# ResolveOIDCClientSecretFunction (src/lambda/resolve_oidc_client_secret),
# run on real events
# --------------------------------------------------------------------------- #


RESOLVE_SOURCE = REPO / "src/lambda/resolve_oidc_client_secret/index.py"


def _resolve_code() -> str:
    """The image source of ResolveOIDCClientSecretFunction."""
    return RESOLVE_SOURCE.read_text()


class _Response:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def resolve(monkeypatch):
    """The function's module, with boto3 stubbed and every PUT recorded."""
    sent: list[urllib.request.Request] = []

    def urlopen(request, timeout=None):
        assert timeout, "the PUT must carry a timeout"
        sent.append(request)
        return _Response()

    class _Secrets:
        def get_secret_value(self, SecretId):
            assert SecretId == "arn:aws:secretsmanager:us-east-1:123456789012:secret:x"
            return {"SecretString": SENTINEL}

    fake_boto3 = types.ModuleType("boto3")
    fake_boto3.client = lambda name: _Secrets()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "boto3", fake_boto3)
    # Old code imports cfnresponse; supply the vendored module the Terraform
    # bridge gives inline code, so the run reaches the send rather than an
    # ImportError.
    spec = importlib.util.spec_from_file_location("cfnresponse", VENDORED)
    assert spec and spec.loader
    vendored = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vendored)
    monkeypatch.setitem(sys.modules, "cfnresponse", vendored)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    module = types.ModuleType("resolve_oidc_client_secret")
    exec(compile(_resolve_code(), str(RESOLVE_SOURCE), "exec"), module.__dict__)  # noqa: S102  # nosec B102 - the repository's own template code
    return module, sent


def _event(request_type: str, **extra: Any) -> dict[str, Any]:
    event = {
        "RequestType": request_type,
        "ResponseURL": RESPONSE_URL,
        "StackId": STACK_ID,
        "RequestId": "req-1",
        "LogicalResourceId": "ResolveOIDCClientSecret",
        "ResourceProperties": {
            "SecretArn": "arn:aws:secretsmanager:us-east-1:123456789012:secret:x"
        },
    }
    event.update(extra)
    return event


def _run(resolve, event, capsys, caplog):
    module, sent = resolve
    caplog.set_level(logging.DEBUG)
    module.handler(event, CONTEXT)
    out, err = capsys.readouterr()
    assert len(sent) == 1, "exactly one response is sent"
    request = sent[0]
    body = json.loads(request.data)
    return request, body, out + err + caplog.text


@pytest.mark.parametrize("request_type", ["Create", "Update"])
def test_the_value_is_sent_and_written_nowhere(resolve, capsys, caplog, request_type):
    extra = (
        {"PhysicalResourceId": "my-stack-old-id"} if request_type == "Update" else {}
    )
    request, body, written = _run(
        resolve, _event(request_type, **extra), capsys, caplog
    )

    assert request.get_method() == "PUT"
    assert request.full_url == RESPONSE_URL
    assert request.get_header("Content-type") == ""
    assert body["Status"] == "SUCCESS"
    assert body["Data"] == {"SecretValue": SENTINEL}
    assert body["NoEcho"] is True
    assert body["StackId"] == STACK_ID
    assert body["RequestId"] == "req-1"
    assert body["LogicalResourceId"] == "ResolveOIDCClientSecret"
    expected_id = (
        "my-stack-old-id"
        if request_type == "Update"
        else "my-stack-ResolveOIDCClientSecret"
    )
    assert body["PhysicalResourceId"] == expected_id

    assert SENTINEL not in written, "the value reached stdout or the log"
    assert '"Data"' not in written, "the response body reached stdout or the log"
    assert "X-Amz-Signature" not in written, "the presigned URL reached the log"


def test_a_delete_sends_success_with_no_data(resolve, capsys, caplog):
    _request, body, written = _run(
        resolve, _event("Delete", PhysicalResourceId="my-stack-R"), capsys, caplog
    )
    assert body["Status"] == "SUCCESS"
    assert body["Data"] == {}
    assert body["PhysicalResourceId"] == "my-stack-R"
    assert '"Data"' not in written


def test_a_failure_is_reported_with_its_reason(resolve, capsys, caplog):
    event = _event("Create")
    del event["ResourceProperties"]["SecretArn"]
    _request, body, _written = _run(resolve, event, capsys, caplog)
    assert body["Status"] == "FAILED"
    assert "SecretArn" in body["Reason"]
    assert body["Data"] == {}


def test_a_failed_put_is_logged_not_raised(resolve, monkeypatch, caplog):
    module, _sent = resolve

    def boom(request, timeout=None):
        raise OSError("connection reset")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    caplog.set_level(logging.DEBUG)
    module.handler(_event("Create"), CONTEXT)
    assert "connection reset" in caplog.text
    assert SENTINEL not in caplog.text


def test_only_an_https_url_is_opened(resolve, caplog):
    module, sent = resolve
    module.handler(_event("Create", ResponseURL="file:///etc/passwd"), CONTEXT)
    assert not sent
    assert "not https" in caplog.text


# --------------------------------------------------------------------------- #
# The vendored cfnresponse.py
# --------------------------------------------------------------------------- #


def test_the_vendored_module_logs_no_data_value_and_no_body(
    monkeypatch, capsys, caplog
):
    spec = importlib.util.spec_from_file_location("vendored_cfnresponse", VENDORED)
    assert spec and spec.loader
    vendored = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vendored)
    sent: list[urllib.request.Request] = []

    def urlopen(request, timeout=None):
        sent.append(request)
        return _Response()

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    caplog.set_level(logging.DEBUG)
    vendored.send(
        _event("Create"), CONTEXT, vendored.SUCCESS, {"Value": SENTINEL}, "pid", True
    )
    out, err = capsys.readouterr()
    written = out + err + caplog.text
    assert json.loads(sent[0].data)["Data"] == {"Value": SENTINEL}
    assert SENTINEL not in written
    assert '"Data"' not in written


def test_the_shared_sender_logs_no_data_value_and_no_body(monkeypatch, capsys, caplog):
    """``idp_common.cfn.custom_resource.send``, the sender every packaged
    custom-resource handler answers through, writes neither a ``Data`` value nor
    the body to the log, whatever the level."""
    from idp_common.cfn import custom_resource

    sent: list[urllib.request.Request] = []

    def urlopen(request, timeout=None):
        sent.append(request)
        return _Response()

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    caplog.set_level(logging.DEBUG)
    custom_resource.send(
        _event("Create"),
        custom_resource.Response(
            status="SUCCESS",
            physical_id="pid",
            reason="ok",
            data={"Value": SENTINEL},
            no_echo=True,
        ),
        CONTEXT,
    )
    out, err = capsys.readouterr()
    written = out + err + caplog.text
    assert json.loads(sent[0].data)["Data"] == {"Value": SENTINEL}
    assert SENTINEL not in written
    assert '"Data"' not in written


def test_the_shared_sender_without_a_url_logs_no_data_value(capsys, caplog):
    """A request with no ``ResponseURL`` (a direct invocation) is answered in the
    log only, and that line names the ``Data`` keys, never their values."""
    from idp_common.cfn import custom_resource

    caplog.set_level(logging.DEBUG)
    event = _event("Create")
    event.pop("ResponseURL")
    custom_resource.send(
        event,
        custom_resource.Response(
            status="SUCCESS", physical_id="pid", data={"Value": SENTINEL}, no_echo=True
        ),
        CONTEXT,
    )
    out, err = capsys.readouterr()
    written = out + err + caplog.text
    assert "Value" in written
    assert SENTINEL not in written
