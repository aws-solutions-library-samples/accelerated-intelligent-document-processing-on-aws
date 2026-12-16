# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A hook cannot move a document to another configuration profile or revision.

The run's configuration pin (``config_version``, ``config_revision``) and the
provenance that describes it (``config_source``, ``config_mapping_prefix``) are
set at queue time. A pipeline hook may return a changed document, and that
document reaches later steps in one of two shapes: an inline dict the dispatcher
stores in the working bucket, or a compressed reference to a body the hook wrote
itself. Either way a later step loads it with ``Document.load_document``, which
rebuilds the document from the stored body, so holding the pin on the returned
wrapper alone is not enough. These tests drive the real dispatcher and the real
``Document.decompress`` against moto S3, and read the pin back the way a later
step does.
"""

import importlib
import json
import os
import sys

import boto3
import pytest
from moto import mock_aws

from idp_common.models import Document, Status

LAMBDA_DIR = os.path.abspath(
    os.path.join(
        os.path.dirname(__file__),
        "../../../../../patterns/unified/src/pipeline_hooks_function",
    )
)
BUCKET = "working-bucket"
REGION = "us-east-1"

RUN_PIN = {
    "config_version": "pinned-v1",
    "config_revision": 3,
    "config_source": "metadata",
    "config_mapping_prefix": "lending/",
}
HOOK_PIN = {
    "config_version": "other-v9",
    "config_revision": 7,
    "config_source": "explicit-request",
    "config_mapping_prefix": "claims/",
}


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")  # nosec B105 - moto dummy
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")  # nosec B105 - moto dummy
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("AWS_REGION", REGION)
    monkeypatch.setenv("CONFIGURATION_TABLE_NAME", "ConfigTable")
    monkeypatch.setenv("WORKING_BUCKET", BUCKET)
    sys.path.insert(0, LAMBDA_DIR)
    sys.modules.pop("index", None)
    try:
        with mock_aws():
            s3 = boto3.client("s3", region_name=REGION)
            s3.create_bucket(Bucket=BUCKET)
            mod = importlib.import_module("index")
            monkeypatch.setattr(mod, "_resolve_active_version", lambda *a, **k: "x")
            monkeypatch.setattr(mod._dynamodb, "Table", lambda name: object())
            yield mod, s3
    finally:
        sys.path.remove(LAMBDA_DIR)
        sys.modules.pop("index", None)
        sys.modules.pop("hook_errors", None)
        sys.modules.pop("hook_point_reachability", None)


def _document(pin):
    return Document(
        id="w2.pdf",
        input_bucket="in",
        input_key="w2.pdf",
        output_bucket="out",
        status=Status.CLASSIFYING,
        num_pages=1,
        **pin,
    )


def _dispatch(mod, monkeypatch, inbound, updated, point="postClassification"):
    hook = {
        "featureId": "f",
        "arn": "arn:f",
        "order": 1,
        "onError": "continue",
        "allowDocumentUpdate": True,
    }
    monkeypatch.setattr(mod, "_read_hooks_from_config", lambda *a, **k: [hook])
    monkeypatch.setattr(
        mod,
        "_invoke_hook",
        lambda h, p: {
            "featureId": "f",
            "arn": "arn:f",
            "ok": True,
            "result": {"updatedDocument": updated},
        },
    )
    out = mod.lambda_handler({"hookPoint": point, "document": inbound}, None)
    assert out["documentUpdatedBy"] == ["f"], out["results"]
    return out["document"]


def _pin_of(obj):
    if isinstance(obj, Document):
        return {k: getattr(obj, k) for k in RUN_PIN}
    return {k: obj.get(k) for k in RUN_PIN}


def _body(s3, wrapper):
    key = wrapper["s3_uri"].split("/", 3)[3]
    return json.loads(s3.get_object(Bucket=BUCKET, Key=key)["Body"].read())


@pytest.mark.unit
@pytest.mark.parametrize("point", ["postClassification", "postprocessing"])
def test_an_inline_update_keeps_the_runs_pin_in_wrapper_and_body(
    env, monkeypatch, point
):
    mod, s3 = env
    inbound = _document(RUN_PIN).compress(BUCKET, "classification")
    inline = _document(HOOK_PIN).to_dict()

    out = _dispatch(mod, monkeypatch, inbound, inline, point)

    assert _pin_of(out) == RUN_PIN
    assert _pin_of(_body(s3, out)) == RUN_PIN
    assert _pin_of(Document.load_document(out, BUCKET)) == RUN_PIN


@pytest.mark.unit
def test_a_compressed_update_the_hook_stored_keeps_the_runs_pin(
    env, monkeypatch, caplog
):
    mod, s3 = env
    inbound = _document(RUN_PIN).compress(BUCKET, "classification")
    # The hook stores its own body and returns the wrapper idp_common makes, so
    # wrapper and body agree with each other and disagree with the run.
    hook_ref = _document(HOOK_PIN).compress(BUCKET, "hook")
    assert _pin_of(_body(s3, hook_ref)) == HOOK_PIN

    out = _dispatch(mod, monkeypatch, inbound, hook_ref)

    assert out["s3_uri"] == hook_ref["s3_uri"]  # the hook's content is kept
    assert _pin_of(out) == RUN_PIN
    assert _pin_of(Document.load_document(out, BUCKET)) == RUN_PIN
    # Each restored field is named in a warning, so the change is visible.
    warned = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    for field in RUN_PIN:
        assert any(f" {field} " in m for m in warned), (field, warned)


@pytest.mark.unit
def test_a_hand_rolled_reference_without_the_pin_keeps_the_runs_pin(env, monkeypatch):
    """A compressed reference need not carry the pin keys at all; the body the
    hook wrote then holds the only copy, and it is not the run's."""
    mod, s3 = env
    inbound = _document(RUN_PIN).compress(BUCKET, "classification")
    hook_ref = _document(HOOK_PIN).compress(BUCKET, "hook")
    thin = {k: hook_ref[k] for k in ("compressed", "s3_uri", "document_id", "sections")}

    out = _dispatch(mod, monkeypatch, inbound, thin)

    assert _pin_of(out) == RUN_PIN
    assert _pin_of(Document.load_document(out, BUCKET)) == RUN_PIN


@pytest.mark.unit
def test_an_unpinned_run_stays_unpinned(env, monkeypatch):
    """No pin at queue time means later steps resolve the active profile. A hook
    naming one is still moving the document, so None is held like any value."""
    mod, s3 = env
    unpinned = dict.fromkeys(RUN_PIN)
    inbound = _document(unpinned).compress(BUCKET, "classification")

    out = _dispatch(mod, monkeypatch, inbound, _document(HOOK_PIN).to_dict())

    assert _pin_of(out) == unpinned
    assert _pin_of(Document.load_document(out, BUCKET)) == unpinned


@pytest.mark.unit
def test_chained_hooks_cannot_move_the_pin_between_them(env, monkeypatch):
    """The second hook's inbound is the first hook's output, so a pin the first
    hook moved would become the value the second is held to."""
    mod, s3 = env
    inbound = _document(RUN_PIN).compress(BUCKET, "classification")
    first = _dispatch(mod, monkeypatch, inbound, _document(HOOK_PIN).to_dict())
    second = _dispatch(
        mod, monkeypatch, first, _document(HOOK_PIN).compress(BUCKET, "hook2")
    )

    assert _pin_of(Document.load_document(second, BUCKET)) == RUN_PIN


@pytest.mark.unit
class TestDecompressTakesThePinFromTheWrapper:
    """``Document.decompress`` reads the pin from the wrapper when it carries
    one, as it does the review result references."""

    def test_the_wrapper_value_wins_over_the_body(self, env):
        _, s3 = env
        ref = _document(HOOK_PIN).compress(BUCKET, "hook")
        ref.update(RUN_PIN)
        ref["config_revision"] = "3"  # wrappers cross JSON; revision is coerced

        assert _pin_of(Document.decompress(BUCKET, ref)) == RUN_PIN

    def test_a_wrapper_without_the_keys_falls_back_to_the_body(self, env):
        _, s3 = env
        ref = _document(RUN_PIN).compress(BUCKET, "step")
        for key in RUN_PIN:
            del ref[key]

        assert _pin_of(Document.decompress(BUCKET, ref)) == RUN_PIN

    def test_an_explicit_null_in_the_wrapper_clears_the_body_value(self, env):
        _, s3 = env
        ref = _document(HOOK_PIN).compress(BUCKET, "hook")
        ref.update(dict.fromkeys(RUN_PIN))

        assert _pin_of(Document.decompress(BUCKET, ref)) == dict.fromkeys(RUN_PIN)
