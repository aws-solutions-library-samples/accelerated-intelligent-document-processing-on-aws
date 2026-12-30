# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A hook cannot move a run to another configuration profile or revision.

The steps after a hook build their document with ``Document.decompress`` and
loads the configuration named by the document's ``config_version`` and
``config_revision``. The pipeline-hooks dispatcher holds both to the run's own
values, so these tests read its result back the way a later step does. A hook
here loads the document, moves it to another profile and revision, marks the
content, and returns it inline or as a compressed reference to a body it wrote.
"""

import importlib
import json
import os
import sys

import boto3
import pytest
from moto import mock_aws

from idp_common.hooks import load_hook_document, updated_document_result
from idp_common.models import Document, Status

LAMBDA_DIR = os.path.abspath(
    os.path.join(
        os.path.dirname(__file__),
        "../../../../../patterns/unified/src/pipeline_hooks_function",
    )
)
_LOCAL_MODULES = ("index", "hook_errors", "hook_point_reachability", "review_results")
BUCKET = "working"
DOC_KEY = "statements/sample-0042.pdf"
HOOK_PIN = ("other-profile", 9)
# What updated_document_result does with a document this small: below the
# threshold it is returned inline, and at zero it is compressed.
RETURN_SHAPES = {"inline": 200, "compressed": 0}


@pytest.fixture(autouse=True)
def _path_setup():
    sys.path.insert(0, LAMBDA_DIR)
    yield
    sys.path.remove(LAMBDA_DIR)
    for name in _LOCAL_MODULES:
        sys.modules.pop(name, None)


@pytest.fixture
def s3():
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        yield client


def _reload(monkeypatch):
    monkeypatch.setenv("CONFIGURATION_TABLE_NAME", "ConfigTable")
    monkeypatch.setenv("WORKING_BUCKET", BUCKET)
    for name in _LOCAL_MODULES:
        sys.modules.pop(name, None)
    return importlib.import_module("index")


def _run_wrapper(version, revision):
    """The wrapper a step hands the dispatcher, written by Document.compress."""
    document = Document(
        id=DOC_KEY,
        input_bucket="input",
        input_key=DOC_KEY,
        output_bucket="output",
        status=Status.CLASSIFYING,
        num_pages=1,
        config_version=version,
        config_revision=revision,
    )
    return document.compress(BUCKET, "classification")


def _repinning_hook(size_threshold_kb):
    def hook(event):
        document = load_hook_document(event, BUCKET)
        document.config_version, document.config_revision = HOOK_PIN
        document.metadata["changed_by"] = "repinning-hook"
        return updated_document_result(
            document, BUCKET, size_threshold_kb=size_threshold_kb
        )

    return hook


def _dispatch(mod, monkeypatch, inbound, hook):
    hooks = [
        {
            "featureId": "f",
            "arn": "arn:f",
            "order": 1,
            "onError": "continue",
            "allowDocumentUpdate": True,
        }
    ]
    returned = []

    def _invoke(h, payload):
        result = hook(json.loads(json.dumps(payload)))
        returned.append(result["updatedDocument"])
        return {"featureId": "f", "arn": "arn:f", "ok": True, "result": result}

    monkeypatch.setattr(mod, "_read_hooks_from_config", lambda *a, **k: hooks)
    monkeypatch.setattr(mod, "_resolve_active_version", lambda *a, **k: "lending")
    monkeypatch.setattr(mod._dynamodb, "Table", lambda name: object())
    monkeypatch.setattr(mod, "_invoke_hook", _invoke)
    out = mod.lambda_handler(
        {"hookPoint": "postClassification", "document": inbound}, None
    )
    return out, returned[0]


def _body(s3, wrapper):
    key = wrapper["s3_uri"].split(f"s3://{BUCKET}/", 1)[1]
    return json.loads(s3.get_object(Bucket=BUCKET, Key=key)["Body"].read())


@pytest.mark.unit
@pytest.mark.parametrize("shape", sorted(RETURN_SHAPES))
@pytest.mark.parametrize("run_pin", [("lending", 7), ("lending", None)])
class TestLaterStepsLoadTheRunsProfile:
    def test_a_hook_cannot_move_the_run_to_another_profile_or_revision(
        self, monkeypatch, s3, shape, run_pin
    ):
        mod = _reload(monkeypatch)
        out, returned = _dispatch(
            mod,
            monkeypatch,
            _run_wrapper(*run_pin),
            _repinning_hook(RETURN_SHAPES[shape]),
        )
        assert returned.get("compressed", False) is (shape == "compressed")
        assert out["documentUpdatedBy"] == ["f"]

        later = Document.decompress(BUCKET, out["document"])

        assert later.metadata["changed_by"] == "repinning-hook"  # the update landed
        assert (later.config_version, later.config_revision) == run_pin
        wrapper = out["document"]
        assert (wrapper["config_version"], wrapper["config_revision"]) == run_pin

    def test_the_body_a_later_step_reads(self, monkeypatch, s3, shape, run_pin):
        mod = _reload(monkeypatch)
        out, _ = _dispatch(
            mod,
            monkeypatch,
            _run_wrapper(*run_pin),
            _repinning_hook(RETURN_SHAPES[shape]),
        )
        body = _body(s3, out["document"])
        # The dispatcher writes an inline document's body itself, so it holds the
        # pin there. A compressed reference points at the hook's own body, which
        # keeps the hook's values; the wrapper is what decompress takes them from.
        expected = run_pin if shape == "inline" else HOOK_PIN
        assert (body["config_version"], body["config_revision"]) == expected


#: The settings a routing rule changed for the run: an escalated model.
RUN_OVERRIDES = {"extraction.model": "us.anthropic.claude-sonnet-4-6"}


def _overrides_wrapper(overrides):
    document = Document(
        id=DOC_KEY,
        input_bucket="input",
        input_key=DOC_KEY,
        output_bucket="output",
        status=Status.CLASSIFYING,
        num_pages=1,
        config_version="lending",
        config_revision=7,
        config_overrides=overrides,
    )
    return document.compress(BUCKET, "classification")


def _overriding_hook(size_threshold_kb, overrides):
    """A hook that writes ``overrides`` (None drops them, as a hook built on an
    older Document, or one that rebuilds the dict, does)."""

    def hook(event):
        document = load_hook_document(event, BUCKET)
        document.config_overrides = overrides
        document.metadata["changed_by"] = "overriding-hook"
        return updated_document_result(
            document, BUCKET, size_threshold_kb=size_threshold_kb
        )

    return hook


@pytest.mark.unit
@pytest.mark.parametrize("shape", sorted(RETURN_SHAPES))
class TestLaterStepsKeepTheRunsOverrides:
    """C6: the overrides decide the configuration too, so a hook cannot drop,
    change or add them."""

    @pytest.mark.parametrize(
        "returned", [None, {}, {"extraction.model": "us.amazon.nova-lite-v1:0"}]
    )
    def test_a_hook_cannot_drop_or_change_them(self, monkeypatch, s3, shape, returned):
        mod = _reload(monkeypatch)

        out, _ = _dispatch(
            mod,
            monkeypatch,
            _overrides_wrapper(RUN_OVERRIDES),
            _overriding_hook(RETURN_SHAPES[shape], returned),
        )

        later = Document.decompress(BUCKET, out["document"])
        assert later.metadata["changed_by"] == "overriding-hook"
        assert later.config_overrides == RUN_OVERRIDES

    def test_a_hook_cannot_add_them_to_a_run_that_has_none(
        self, monkeypatch, s3, shape
    ):
        """A hook could repoint a model a save would refuse (model_choices)."""
        mod = _reload(monkeypatch)

        out, _ = _dispatch(
            mod,
            monkeypatch,
            _run_wrapper("lending", 7),
            _overriding_hook(RETURN_SHAPES[shape], {"extraction.model": "any"}),
        )

        later = Document.decompress(BUCKET, out["document"])
        assert later.metadata["changed_by"] == "overriding-hook"
        assert not later.config_overrides

    def test_the_wrapper_carries_them(self, monkeypatch, s3, shape):
        mod = _reload(monkeypatch)

        out, _ = _dispatch(
            mod,
            monkeypatch,
            _overrides_wrapper(RUN_OVERRIDES),
            _overriding_hook(RETURN_SHAPES[shape], None),
        )

        assert out["document"]["config_overrides"] == RUN_OVERRIDES


@pytest.mark.unit
def test_a_routing_tables_answer_may_change_them(monkeypatch):
    """The entry kind a later release lets change the overrides on purpose."""
    mod = _reload(monkeypatch)
    doc = {"config_overrides": {"extraction.model": "larger"}}

    mod._hold_run_overrides(
        doc,
        {"config_overrides": RUN_OVERRIDES},
        {"featureId": "routing:t", "kind": "routing_table"},
        wrapper=True,
    )

    assert doc["config_overrides"] == {"extraction.model": "larger"}


@pytest.mark.unit
def test_the_log_names_keys_only(monkeypatch, caplog):
    mod = _reload(monkeypatch)
    doc = {"config_overrides": {"extraction.model": "a-model-id"}}

    mod._hold_run_overrides(
        doc, {"config_overrides": RUN_OVERRIDES}, {"featureId": "f"}, wrapper=False
    )

    assert "extraction.model" in caplog.text
    assert "a-model-id" not in caplog.text
    assert RUN_OVERRIDES["extraction.model"] not in caplog.text
