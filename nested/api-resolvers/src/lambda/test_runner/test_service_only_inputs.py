# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""
A forced class or section grouping reaches a run only through Test Studio.

``documentClass`` and ``documentSections`` replace classification, so they decide
what a document's ground truth says once its review is completed. Only the Test
Studio resolver sends them, on its direct invoke for ``generateDraftLabels`` and
``reextractTestSetDocument``, after those operations' own checks (per-set scope, the
assignee, and an Author editing authored ground truth only). ``TestRunInput`` does
not declare them, and the dispatcher checks an input object's shape but not its
fields, so the runner refuses them on a request through the REST API.
"""

import importlib.util
import json
import os
import re
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from idp_common.forced_sections import encode_forced_sections  # type: ignore

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("TRACKING_TABLE", "tracking")
os.environ.setdefault("CONFIG_TABLE", "config")
os.environ.setdefault("FILE_COPY_QUEUE_URL", "https://sqs.example/queue")

OBJECT_KEY = "lending_package.pdf"
GROUPING = encode_forced_sections(
    [{"section_id": "7", "classification": "W2", "page_indices": [0]}]
)
SCHEMA = (Path(__file__).resolve().parents[2] / "api" / "schema.graphql").read_text(
    encoding="utf-8"
)


def _load(name):
    spec = importlib.util.spec_from_file_location(
        name, Path(__file__).with_name("index.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def index():
    module = _load("test_runner_index_service_only_inputs")
    module.sqs = MagicMock()
    module.dynamodb = MagicMock()
    module._get_test_set = MagicMock(
        return_value={"name": "lending", "fileCount": 3, "latestVersion": 0}
    )
    module._active_config_version = MagicMock(return_value="default")
    module._capture_config = MagicMock(return_value={"Config": {"notes": "x"}})
    module._published_revision = MagicMock(return_value=1)
    module._store_test_run_metadata = MagicMock()
    # Admins and direct invokes are not scoped; keep the scope lookup out of it.
    module._require_profile_in_scope = MagicMock()
    module._require_revision_may_run = MagicMock()
    return module


def _input(**extra):
    run_input = {
        "testSetId": "lending",
        "draftLabeling": True,
        "objectKeys": [OBJECT_KEY],
    }
    run_input.update(extra)
    return run_input


def _api_event(groups, **extra):
    return {
        "info": {"fieldName": "startTestRun"},
        "arguments": {"input": _input(**extra)},
        "identity": {
            "claims": {"cognito:groups": list(groups), "email": "u@example.com"}
        },
    }


def _direct_event(**extra):
    return {
        "info": {"fieldName": "startTestRun"},
        "arguments": {"input": _input(**extra)},
    }


def _queued_body(index):
    return json.loads(index.sqs.send_message.call_args.kwargs["MessageBody"])


SERVICE_ONLY = {"documentSections": GROUPING, "documentClass": "W2"}


@pytest.mark.unit
class TestRestApiRequest:
    @pytest.mark.parametrize("groups", [["Author"], ["Admin"]], ids=["author", "admin"])
    @pytest.mark.parametrize("name", sorted(SERVICE_ONLY))
    def test_a_service_only_input_is_refused_before_anything_is_written(
        self, index, groups, name
    ):
        with pytest.raises(ValueError, match=f"{name} is not an input of startTestRun"):
            index.handler(_api_event(groups, **{name: SERVICE_ONLY[name]}), None)
        index._get_test_set.assert_not_called()
        index._store_test_run_metadata.assert_not_called()
        index.sqs.send_message.assert_not_called()

    @pytest.mark.parametrize("name", sorted(SERVICE_ONLY))
    def test_a_null_or_empty_value_is_absent(self, index, name):
        index.handler(_api_event(["Author"], **{name: None}), None)
        index.handler(_api_event(["Author"], **{name: ""}), None)
        assert name not in _queued_body(index)

    def test_a_run_with_only_declared_inputs_still_starts(self, index):
        result = index.handler(_api_event(["Author"]), None)
        assert result["status"] == "QUEUED"
        body = _queued_body(index)
        assert "documentSections" not in body and "documentClass" not in body


@pytest.mark.unit
class TestTestStudioInvoke:
    @pytest.mark.parametrize("name", sorted(SERVICE_ONLY))
    def test_the_resolver_invoke_still_forwards_it(self, index, name):
        index.handler(_direct_event(**{name: SERVICE_ONLY[name]}), None)
        assert _queued_body(index)[name] == SERVICE_ONLY[name]


@pytest.mark.unit
def test_service_only_inputs_are_not_declared_on_the_run_input():
    """If the schema starts declaring one, it has stopped being service-only and
    this refusal has to be revisited rather than left to contradict the schema."""
    match = re.search(r"input TestRunInput \{(.*?)\n\}", SCHEMA, re.S)
    assert match
    declared = set(re.findall(r"^\s*(\w+)\s*:", match.group(1), re.M))
    assert "testSetId" in declared
    index_module = _load("test_runner_index_service_only_schema")
    assert not declared & set(index_module.SERVICE_ONLY_RUN_INPUTS)
