"""What the ui-deployer sends registerFeature: the host values the template reads
(the RegisterFeature resource's HostValues) and the artifact it was installed from."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

_HANDLER_DIR = Path(__file__).resolve().parents[1]
_STACK = "arn:aws:cloudformation:us-west-2:123456789012:stack/IDP-feature-docs/abc"


def _load(monkeypatch):
    monkeypatch.setenv("FEATURE_ID", "docs-by-status")
    monkeypatch.setenv("FEATURE_DISPLAY_NAME", "Sample: Document Status")
    monkeypatch.setenv("FEATURE_VERSION", "0.2.6")
    monkeypatch.setenv("MAIN_STACK_NAME", "IDP")
    monkeypatch.setenv("WEBUI_BUCKET", "webui")
    monkeypatch.setenv("FEATURE_BUCKET", "artifacts")
    monkeypatch.setenv("FEATURE_ARTIFACT_PREFIX", "idp-cli/extensions/docs-by-status")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-west-2")
    sys.path.insert(0, str(_HANDLER_DIR))
    sys.modules.pop("handler", None)
    module = importlib.import_module("handler")
    sys.path.remove(str(_HANDLER_DIR))
    return module


class _Sts:
    def get_caller_identity(self):
        return {"Arn": "arn:aws:sts::123456789012:assumed-role/r/s"}


def test_a_reinstall_registers_the_host_values_and_the_artifact(monkeypatch):
    mod = _load(monkeypatch)
    sent = []
    monkeypatch.setattr(mod, "_invoke_register", lambda field, args: sent.append(args))
    monkeypatch.setattr(mod, "_bundle_ui", lambda: "features/docs-by-status/v0.2.6/")
    monkeypatch.setattr(mod.boto3, "client", lambda service, **_: _Sts())
    monkeypatch.setattr(
        mod.registration,
        "stack_parameters",
        lambda stack_id, cloudformation=None: {"values": {"A": "b"}, "noEcho": []},
    )
    request = mod.custom_resource.Request(
        {
            "RequestType": "Update",
            "StackId": _STACK,
            "ResourceProperties": {"HostValues": ["WebUIBucketName", "UserPoolId"]},
            "OldResourceProperties": {},
        }
    )
    mod._reinstall(request)
    (args,) = sent
    payload = args["input"]
    assert payload["hostValues"] == ["UserPoolId", "WebUIBucketName"]
    assert payload["artifact"] == {
        "bucket": "artifacts",
        "prefix": "idp-cli/extensions/docs-by-status",
        "version": "0.2.6",
        "deployer": "cloudformation",
        "parameters": {"values": {"A": "b"}, "noEcho": []},
    }


def test_a_resource_without_host_values_sends_none(monkeypatch):
    mod = _load(monkeypatch)
    sent = []
    monkeypatch.setattr(mod, "_invoke_register", lambda field, args: sent.append(args))
    monkeypatch.setattr(mod.boto3, "client", lambda service, **_: _Sts())
    monkeypatch.setattr(
        mod.registration, "stack_parameters", lambda stack_id, cloudformation=None: None
    )
    mod._register("features/x/", _STACK)
    assert "hostValues" not in sent[0]["input"]
    assert "parameters" not in sent[0]["input"]["artifact"]
