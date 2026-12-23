# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""ConfigurationCopyFunction: copy the listed files from the artifacts bucket.

Create and Update copy each listed file under the source prefix to the target
bucket (under the target prefix when one is given), skip blank entries, and keep
going past a file that fails, answering the count copied. Delete copies nothing and
removes nothing. The ResponseURL is kept out of the log.
"""

from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path

import pytest

from idp_common.cfn import testing

pytestmark = pytest.mark.unit

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
_spec = importlib.util.spec_from_file_location(
    "configuration_copy_index", _HERE / "index.py"
)
assert _spec and _spec.loader
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

STACK_ID = "arn:aws:cloudformation:us-east-1:123456789012:stack/IDP1/guid"
RESPONSE_URL = "https://cloudformation-custom-resource-response.example/r?sig=secret"


class _S3:
    def __init__(self, failing=()):
        self.failing = set(failing)
        self.copies = []

    def copy_object(self, CopySource, Bucket, Key):
        if CopySource["Key"] in self.failing:
            raise RuntimeError("NoSuchKey")
        self.copies.append((CopySource["Bucket"], CopySource["Key"], Bucket, Key))


@pytest.fixture
def world(monkeypatch):
    state = {"s3": _S3(), "sent": [], "clients": []}

    def client(name, *args, **kwargs):
        state["clients"].append((name, kwargs.get("endpoint_url")))
        return state["s3"]

    def send(event, context, status, data, reason=None, physicalResourceId=None):
        state["sent"].append(
            {
                "status": status,
                "data": data,
                "reason": reason,
                "physical": physicalResourceId,
            }
        )

    monkeypatch.setattr(mod.boto3, "client", client)
    state["status"] = None
    monkeypatch.setattr(
        mod.custom_resource,
        "stack_status",
        lambda event: (
            None if mod.custom_resource.is_terraform(event) else state["status"]
        ),
    )
    monkeypatch.setattr(
        mod.custom_resource,
        "send",
        lambda event, response, context=None: send(
            event,
            context,
            response.status,
            response.data,
            reason=response.reason,
            physicalResourceId=response.physical_id,
        ),
    )
    monkeypatch.delenv("S3_ENDPOINT_URL", raising=False)
    return state


def _event(request, files, target_prefix=None):
    props = {
        "SourceBucket": "artifacts",
        "SourcePrefix": "idp/0.7.0/config_library",
        "TargetBucket": "config-bucket",
        "FileList": files,
    }
    if target_prefix is not None:
        props["TargetPrefix"] = target_prefix
    return {
        "RequestType": request,
        "ResponseURL": RESPONSE_URL,
        "StackId": STACK_ID,
        "LogicalResourceId": "CopyConfigurationFiles",
        "ResourceProperties": props,
    }


@pytest.mark.parametrize("request_type", ["Create", "Update"])
def test_every_listed_file_is_copied_and_blank_entries_skipped(world, request_type):
    mod.handler(_event(request_type, ["a/config.yaml", " ", "b.json"]), None)

    assert world["s3"].copies == [
        (
            "artifacts",
            "idp/0.7.0/config_library/a/config.yaml",
            "config-bucket",
            "a/config.yaml",
        ),
        ("artifacts", "idp/0.7.0/config_library/b.json", "config-bucket", "b.json"),
    ]
    (sent,) = world["sent"]
    assert sent["status"] == mod.custom_resource.SUCCESS
    assert sent["data"] == {"CopiedFiles": 2}
    assert sent["physical"] == "IDP1-CopyConfigurationFiles"


def test_a_target_prefix_is_applied(world):
    mod.handler(_event("Create", ["x.yaml"], target_prefix="config_library"), None)

    assert world["s3"].copies[0][3] == "config_library/x.yaml"


def test_a_file_that_fails_is_skipped_and_the_rest_copied(world):
    world["s3"].failing = {"idp/0.7.0/config_library/missing.yaml"}

    mod.handler(_event("Create", ["missing.yaml", "present.yaml"]), None)

    assert [c[3] for c in world["s3"].copies] == ["present.yaml"]
    assert world["sent"][0]["data"] == {"CopiedFiles": 1}


def test_delete_copies_nothing(world):
    mod.handler(_event("Delete", ["a.yaml"]), None)

    assert world["s3"].copies == []
    assert world["sent"][0]["status"] == mod.custom_resource.SUCCESS


def test_a_malformed_request_answers_failed(world):
    event = _event("Create", ["a.yaml"])
    del event["ResourceProperties"]["SourceBucket"]

    mod.handler(event, None)

    assert world["sent"][0]["status"] == mod.custom_resource.FAILED


def test_a_vpc_endpoint_switches_to_virtual_host_addressing(world, monkeypatch):
    monkeypatch.setenv(
        "S3_ENDPOINT_URL", "https://bucket.vpce-1.s3.us-east-1.vpce.amazonaws.com"
    )

    mod.handler(_event("Create", []), None)

    assert world["clients"] == [
        ("s3", "https://bucket.vpce-1.s3.us-east-1.vpce.amazonaws.com")
    ]


def test_the_response_url_is_not_logged(world, caplog):
    caplog.set_level(logging.INFO)

    mod.handler(_event("Create", []), None)

    assert "sig=secret" not in caplog.text
    assert "CopyConfigurationFiles" in caplog.text


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "created"])
def test_a_delete_does_nothing_in_any_row(world, row, adopted):
    """This resource removes nothing on any Delete (the contract's table never
    reaches a callback), and every Delete is answered SUCCESS."""
    status, stack_id, _kind = row
    world["status"] = status
    event = _event("Delete", ["a.yaml"])
    event["StackId"] = stack_id
    event["PhysicalResourceId"] = mod.custom_resource.physical_id_with(
        "IDP1-Resource", adopted=adopted
    )

    mod.handler(event, None)

    assert [s["status"] for s in world["sent"]] == [mod.custom_resource.SUCCESS]
    assert not world["clients"]


@pytest.fixture
def root_level():
    root = logging.getLogger()
    before = root.level
    yield root
    root.setLevel(before)


@pytest.mark.parametrize(
    "value, expected",
    [("WARN", logging.WARNING), ("DEBUG", logging.DEBUG), (None, logging.INFO)],
)
def test_the_log_level_comes_from_log_level(monkeypatch, root_level, value, expected):
    """The function's LogLevel parameter, not a hardcoded INFO."""
    if value is None:
        monkeypatch.delenv("LOG_LEVEL", raising=False)
    else:
        monkeypatch.setenv("LOG_LEVEL", value)
    spec = importlib.util.spec_from_file_location(
        "configuration_copy_level", _HERE / "index.py"
    )
    assert spec and spec.loader
    spec.loader.exec_module(importlib.util.module_from_spec(spec))

    assert root_level.level == expected
