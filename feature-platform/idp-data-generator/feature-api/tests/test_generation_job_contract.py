# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The generation job's reader and senders agree with its contract.

The bootstrap processor reads jobs from the generator's queue, and two senders
write them: this feature API, for the web UI, and host Quick Start, which finds
the queue in the installed-features registry. Quick Start lives in another tree and
deploys with the host, so a key renamed on either side would break generation with
no failing test: the sender keeps sending, and the reader falls back to a default.

``contracts/generation-job.schema.json`` is the contract, and it allows no key it
does not declare. This file holds the reader and this API to it:

* the keys the processor reads from a job body, found by reading its source, are
  exactly the schema's properties, and each key it indexes with no default is
  required;
* every message this API sends, for each request shape below, validates.

Quick Start's messages are validated against the same file in
``lib/idp_common_pkg/tests/unit/synthesis/test_quick_start_tools.py``. The reader
is held by reading all of its source, the senders by the messages these tests make
them build: a key only a request shape no test sends would set is not seen.
"""

from __future__ import annotations

import ast
import importlib.util
import json
from pathlib import Path

import jsonschema
import pytest

_FEATURE_DIR = Path(__file__).resolve().parents[2]
_SCHEMA_PATH = _FEATURE_DIR / "contracts" / "generation-job.schema.json"
_PROCESSOR = _FEATURE_DIR / "bootstrap-processor" / "index.py"
_HANDLER = _FEATURE_DIR / "feature-api" / "handler.py"

pytestmark = pytest.mark.unit


def _schema() -> dict:
    return json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))


def reads_of(source: str, name: str = "body") -> tuple[set[str], set[str]]:
    """``(keys read with .get, keys read by subscript)`` from variable ``name``."""
    by_get: set[str] = set()
    by_index: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == name
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            by_get.add(node.args[0].value)
        elif (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Name)
            and node.value.id == name
            and isinstance(node.slice, ast.Constant)
            and isinstance(node.slice.value, str)
        ):
            by_index.add(node.slice.value)
    return by_get, by_index


def test_the_schema_is_a_valid_closed_draft_2020_12_schema():
    schema = _schema()
    jsonschema.Draft202012Validator.check_schema(schema)
    assert schema.get("additionalProperties") is False
    assert set(schema["required"]) <= set(schema["properties"])


def test_the_processor_reads_exactly_the_declared_keys():
    by_get, by_index = reads_of(_PROCESSOR.read_text(encoding="utf-8"))
    read = by_get | by_index
    assert read, "read no job-body keys from the processor; the body variable moved"
    declared = set(_schema()["properties"])
    assert read - declared == set(), (
        f"the processor reads keys the contract does not declare: {read - declared}"
    )
    assert declared - read == set(), (
        f"the contract declares keys the processor never reads: {declared - read}"
    )
    required = set(_schema()["required"])
    assert by_index <= required, (
        f"the processor indexes {by_index - required} with no default, so the "
        "contract must require them"
    )


@pytest.mark.parametrize(
    "source,expected",
    [
        ('body.get("a")', ({"a"}, set())),
        ('body.get("a", 3)', ({"a"}, set())),
        ('body["b"]', (set(), {"b"})),
        ('record["body"]', (set(), set())),
        ('other.get("c")', (set(), set())),
        ("body.get(key)", (set(), set())),
    ],
)
def test_the_read_scan_reads_each_shape(source, expected):
    assert reads_of(source) == expected


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-west-2")
    # The handler imports its vendored siblings (cognito_groups) as the Lambda
    # runtime does, from its own directory.
    monkeypatch.syspath_prepend(str(_HANDLER.parent))
    spec = importlib.util.spec_from_file_location(
        "generation_job_contract_feature_api", _HANDLER
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    sent: list[dict] = []
    monkeypatch.setattr(module, "_reserve_test_set", lambda dest: None)
    monkeypatch.setattr(
        module, "_enqueue", lambda message: sent.append(message) or message["jobId"]
    )
    module.sent = sent
    return module


@pytest.mark.parametrize(
    "handler,body",
    [
        ("_handle_generate", {"prompt": "paystubs", "testSetName": "Paystubs"}),
        (
            "_handle_generate",
            {
                "schema": {"type": "object", "properties": {}},
                "configVersion": "v1",
                "className": "Paystub",
                "testSetId": "existing-set",
                "docCount": 2,
                "augment": True,
                "scenario": "late payments",
            },
        ),
        (
            "_handle_generate_from_config",
            {"versionName": "v1", "className": "Paystub", "testSetName": "Paystubs"},
        ),
        (
            "_handle_generate_from_config",
            {"versionName": "v1", "className": "Paystub", "testSetId": "existing-set"},
        ),
    ],
)
@pytest.mark.parametrize(
    "writer",
    [{"admin": True, "scope": None}, {"admin": False, "scope": ["claims-*"]}],
    ids=["admin", "scoped"],
)
def test_every_message_the_api_sends_is_a_generation_job(api, handler, body, writer):
    # The profile rule is test_profile_write_rule.py's subject; here it allows.
    api._profile_write_refusal = lambda profile, writer: None
    if not writer["admin"]:
        body = {
            **body,
            **{
                k: "claims-" + body[k]
                for k in ("configVersion", "versionName")
                if k in body
            },
        }
    response = getattr(api, handler)(body, writer)
    assert response["statusCode"] == 202, response
    (message,) = api.sent
    jsonschema.Draft202012Validator(_schema()).validate(message)
