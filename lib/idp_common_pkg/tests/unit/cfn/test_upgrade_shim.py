# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The upgrade shim: the handler encoding, and what it answers and what it passes on.

The shim runs inside the previous release's functions, as the module
``idp_upgrade_shim`` of a layer, with ``idp_upgrade_shim_pass.json`` beside it. These
tests load it that way: copied into a directory under that name, with a pass-through
list, and imported from there.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
import types
from pathlib import Path

import pytest

from idp_common.cfn import testing, upgrade_shim

pytestmark = pytest.mark.unit

HANDLERS = [
    "index.handler",
    "handler.lambda_handler",
    "sub/toy_mod.lambda_handler",
    "a-b.c_d",
    "src/x__y.z",
    "app.run_main_",
]


@pytest.mark.parametrize("handler", HANDLERS)
def test_the_encoding_round_trips_into_one_identifier(handler):
    encoded = upgrade_shim.encode(handler)
    assert encoded.isidentifier()
    assert upgrade_shim.decode(encoded) == handler


def test_the_encoding_is_the_one_the_design_names():
    assert upgrade_shim.encode("index.handler") == "h_index_dhandler"


@pytest.mark.parametrize(
    "name", ["index_dhandler", "h_bad_x", "h_trailing_", "__path__"]
)
def test_decode_refuses_what_encode_cannot_produce(name):
    with pytest.raises(ValueError):
        upgrade_shim.decode(name)


@pytest.fixture(params=["layer copy", "source file"])
def layer(request, tmp_path, monkeypatch):
    """The shim with ``CodeBuildRun`` passed through: as a layer installs it (a copy
    named ``idp_upgrade_shim`` with its pass-through file beside it), and loaded from
    this package's source file with the list set directly, so that coverage measures
    the file the layer is built from."""
    if request.param == "layer copy":
        python = tmp_path / "python"
        python.mkdir()
        shutil.copy(upgrade_shim.__file__, python / "idp_upgrade_shim.py")
        (python / "idp_upgrade_shim_pass.json").write_text(json.dumps(["CodeBuildRun"]))
        path = python / "idp_upgrade_shim.py"
    else:
        path = Path(upgrade_shim.__file__)
    spec = importlib.util.spec_from_file_location("idp_upgrade_shim_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if request.param == "source file":
        module.PASS_DELETE = frozenset({"CodeBuildRun"})
    module.mode = request.param
    calls = []
    old = types.ModuleType("old_handler_mod")
    old.handler = lambda event, context: calls.append(event) or "old"
    monkeypatch.setitem(sys.modules, "old_handler_mod", old)
    sent = []

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(
        module.urllib.request,
        "urlopen",
        lambda request, timeout: sent.append(json.loads(request.data)) or _Response(),
    )
    return module, calls, sent


def _shimmed(module, original="old_handler_mod.handler"):
    return getattr(module, upgrade_shim.encode(original))


def test_the_pass_list_is_read_from_beside_the_module(layer):
    module, _calls, _sent = layer
    if module.mode != "layer copy":
        pytest.skip("only the layer copy reads the list from a file")
    assert module.PASS_DELETE == frozenset({"CodeBuildRun"})


def test_without_a_pass_file_nothing_is_passed(tmp_path):
    shutil.copy(upgrade_shim.__file__, tmp_path / "idp_upgrade_shim.py")
    spec = importlib.util.spec_from_file_location(
        "shim_no_pass", tmp_path / "idp_upgrade_shim.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.PASS_DELETE == frozenset()


def test_a_cloudformation_delete_is_answered_without_the_old_handler(layer):
    module, calls, sent = layer
    event = testing.event(
        "Delete", logical_id="TestSetBucketAutoDelete", physical_id="pid"
    )
    assert _shimmed(module)(event, None) is None
    assert calls == []
    assert sent and sent[0]["Status"] == "SUCCESS"
    assert sent[0]["PhysicalResourceId"] == "pid"
    assert sent[0]["LogicalResourceId"] == "TestSetBucketAutoDelete"


def test_a_delete_on_the_pass_list_reaches_the_old_handler(layer):
    module, calls, sent = layer
    event = testing.event("Delete", logical_id="CodeBuildRun")
    assert _shimmed(module)(event, None) == "old"
    assert calls == [event] and sent == []


@pytest.mark.parametrize("request_type", ["Create", "Update"])
def test_other_cloudformation_requests_reach_the_old_handler(layer, request_type):
    module, calls, sent = layer
    event = testing.event(request_type, logical_id="TestSetBucketAutoDelete")
    _shimmed(module)(event, None)
    assert calls == [event] and sent == []


def test_runtime_traffic_reaches_the_old_handler(layer):
    module, calls, _sent = layer
    for event in ({"Records": []}, {"RequestType": "Delete"}, ["not", "a", "dict"]):
        _shimmed(module)(event, None)
    assert len(calls) == 3


def test_the_probe_is_answered_by_the_shim(layer):
    module, calls, _sent = layer
    answer = _shimmed(module)({"idpUpgradeShimProbe": True}, None)
    assert answer == {"idpUpgradeShim": "ok", "original": "old_handler_mod.handler"}
    assert calls == []


def test_an_import_error_is_kept_so_a_delete_is_still_answered(layer, capsys):
    module, _calls, sent = layer
    handler = _shimmed(module, "no_such_module_anywhere.handler")
    assert "import failed" in capsys.readouterr().out
    handler(testing.event("Delete", logical_id="X"), None)
    assert sent and sent[0]["Status"] == "SUCCESS"
    with pytest.raises(ModuleNotFoundError):
        handler({"idpUpgradeShimProbe": True}, None)


def test_a_response_url_that_is_not_https_is_refused(layer):
    module, _calls, sent = layer
    event = testing.event("Delete", logical_id="X")
    event["ResponseURL"] = "http://example.com/r"
    with pytest.raises(ValueError):
        _shimmed(module)(event, None)
    assert sent == []


def test_an_unencoded_attribute_is_an_attribute_error(layer):
    module, _calls, _sent = layer
    with pytest.raises(AttributeError):
        module.handler  # noqa: B018 - the attribute lookup is the test
    with pytest.raises(AttributeError):
        module.h_bad_x  # noqa: B018 - the attribute lookup is the test


def test_the_shim_imports_only_the_standard_library():
    import ast

    tree = ast.parse(Path(upgrade_shim.__file__).read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.add((node.module or "").split(".")[0])
    assert names <= set(sys.stdlib_module_names), names - set(sys.stdlib_module_names)


def test_every_invocation_logs_what_answered_it(layer, capsys):
    """The live evidence reads these lines: one per invocation, naming the answer."""
    module, _calls, _sent = layer
    handler = _shimmed(module)
    capsys.readouterr()
    handler({"idpUpgradeShimProbe": True}, None)
    handler(testing.event("Delete", logical_id="X"), None)
    handler(testing.event("Delete", logical_id="CodeBuildRun"), None)
    handler(testing.event("Update", logical_id="Y"), None)
    handler({"Records": []}, None)
    lines = [ln for ln in capsys.readouterr().out.splitlines() if "UPGRADE SHIM" in ln]
    assert [ln.split()[2] for ln in lines] == [
        "answered",
        "skipped",
        "passing",
        "passing",
        "passing",
    ]
    assert "request-delete" in lines[1] and "X" in lines[1]
