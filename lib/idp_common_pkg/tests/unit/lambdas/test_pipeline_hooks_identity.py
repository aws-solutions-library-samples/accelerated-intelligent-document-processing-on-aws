# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A pipeline hook cannot change which document a run is processing.

A hook may hand the next step a changed document, inline or as a compressed
reference to a body it stored itself. Later steps rebuild the document from the
stored body (``Document.load_document``), and the tracking row, the input read
and the output prefixes are keyed off the identity that body carries. So the
identity has to be held on the body, not only on the wrapper the dispatcher
returns: these tests drive the real dispatcher and the real ``Document`` against
moto S3, and read the result back the way a later step does.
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

RUN = {
    "id": "w2.pdf",
    "input_bucket": "in",
    "input_key": "w2.pdf",
    "output_bucket": "out",
    "workflow_execution_arn": "arn:aws:states:us-east-1:111122223333:execution:sm:run-1",
    "test_set_id": "ts-1",
    "submission_source": "test-studio",
}
OTHER = {
    "id": "other.pdf",
    "input_bucket": "other-in",
    "input_key": "other.pdf",
    "output_bucket": "other-out",
    "workflow_execution_arn": "arn:aws:states:us-east-1:111122223333:execution:sm:run-2",
    "test_set_id": "ts-2",
    "submission_source": "upload",
}
# The identity a hook result is held to, enumerated from the Document model.
IDENTITY_FIELDS = tuple(RUN)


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


def _document(**over):
    fields = dict(RUN)
    fields.update(over)
    return Document(status=Status.CLASSIFYING, num_pages=1, **fields)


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
    return mod.lambda_handler({"hookPoint": point, "document": inbound}, None)


def _identity_of(doc):
    return {f: getattr(doc, f) for f in IDENTITY_FIELDS}


def _store(s3, key, body):
    s3.put_object(Bucket=BUCKET, Key=key, Body=json.dumps(body).encode("utf-8"))
    return f"s3://{BUCKET}/{key}"


def _legacy_wrapper(compressed):
    """The wrapper shape compress() produced before it carried the identity:
    what an execution in flight across an upgrade still holds."""
    keep = ("document_id", "s3_uri", "timestamp", "status", "num_pages")
    return {**{k: compressed[k] for k in keep}, "sections": [], "compressed": True}


def _assert_refused(out, inbound, field):
    assert out["document"] == inbound, out["results"]
    assert out["documentUpdatedBy"] == []
    reason = out["results"][0]["documentUpdateRejected"]
    expected = "document_id" if field == "id" else field
    assert field in reason or expected in reason, reason


# --- the compressed reference -----------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("field", IDENTITY_FIELDS)
def test_a_body_with_another_identity_behind_a_matching_wrapper_is_refused(
    env, monkeypatch, field
):
    """The wrapper says this document; the body it points at says another."""
    mod, s3 = env
    inbound = _document().compress(BUCKET, "classification")
    ref = _document(**{field: OTHER[field]}).compress(BUCKET, "hook")
    # Make the wrapper agree with the run, so only the body disagrees.
    ref.update({k: inbound[k] for k in inbound if k in IDENTITY_FIELDS})
    ref["document_id"] = inbound["document_id"]

    out = _dispatch(mod, monkeypatch, inbound, ref)

    _assert_refused(out, inbound, field)


@pytest.mark.unit
@pytest.mark.parametrize("field", IDENTITY_FIELDS)
def test_a_thin_reference_to_a_body_with_another_identity_is_refused(
    env, monkeypatch, field
):
    """A hand-rolled reference carries only what the workflow needs, so the body
    holds the only copy of the identity."""
    mod, s3 = env
    inbound = _document().compress(BUCKET, "classification")
    body = _document(**{field: OTHER[field]}).to_dict()
    ref = {
        "compressed": True,
        "s3_uri": _store(s3, "compressed_documents/w2.pdf/hook.json", body),
        "document_id": "w2.pdf",
        "sections": [],
    }

    out = _dispatch(mod, monkeypatch, inbound, ref)

    _assert_refused(out, inbound, field)


@pytest.mark.unit
def test_the_reviewers_shape_of_a_foreign_body_is_refused(env, monkeypatch):
    """Every core identifier differs in the body; the wrapper is the run's."""
    mod, s3 = env
    inbound = _document().compress(BUCKET, "classification")
    other = _document(
        id="someone-else.pdf",
        input_key="someone-else.pdf",
        input_bucket="other-in",
        output_bucket="other-out",
    )
    ref = other.compress(BUCKET, "hook")
    ref["document_id"] = inbound["document_id"]
    for f in ("input_key", "input_bucket", "output_bucket"):
        ref.pop(f, None)

    out = _dispatch(mod, monkeypatch, inbound, ref)

    assert out["document"] == inbound
    assert Document.load_document(out["document"], BUCKET).id == "w2.pdf"


@pytest.mark.unit
def test_an_unreadable_body_is_refused(env, monkeypatch):
    mod, s3 = env
    inbound = _document().compress(BUCKET, "classification")
    ref = {
        "compressed": True,
        "s3_uri": f"s3://{BUCKET}/compressed_documents/w2.pdf/missing.json",
        "document_id": "w2.pdf",
        "sections": [],
    }

    out = _dispatch(mod, monkeypatch, inbound, ref)

    assert out["document"] == inbound
    assert "could not read" in out["results"][0]["documentUpdateRejected"]


@pytest.mark.unit
def test_a_compressed_update_that_keeps_the_identity_is_accepted(env, monkeypatch):
    mod, s3 = env
    inbound = _document().compress(BUCKET, "classification")
    changed = _document()
    changed.num_pages = 7
    ref = changed.compress(BUCKET, "hook")

    out = _dispatch(mod, monkeypatch, inbound, ref)

    assert out["documentUpdatedBy"] == ["f"], out["results"]
    loaded = Document.load_document(out["document"], BUCKET)
    assert loaded.num_pages == 7
    assert _identity_of(loaded) == RUN


@pytest.mark.unit
def test_a_thin_reference_leaves_with_the_runs_identity_on_its_wrapper(
    env, monkeypatch
):
    """So the check on decompress covers it at every later step."""
    mod, s3 = env
    inbound = _document().compress(BUCKET, "classification")
    ref = {
        "compressed": True,
        "s3_uri": _store(
            s3, "compressed_documents/w2.pdf/hook.json", _document().to_dict()
        ),
        "document_id": "w2.pdf",
        "sections": [],
    }

    out = _dispatch(mod, monkeypatch, inbound, ref)

    assert out["documentUpdatedBy"] == ["f"], out["results"]
    for f in IDENTITY_FIELDS:
        if f != "id":
            assert out["document"][f] == RUN[f], f


# --- the inline document -----------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("field", IDENTITY_FIELDS)
@pytest.mark.parametrize("legacy", [False, True], ids=["wrapper", "legacy-wrapper"])
def test_an_inline_document_with_another_identity_is_refused(
    env, monkeypatch, field, legacy
):
    """The inbound wrapper of an older release carries only `document_id`, so
    the run's identity is read from its body."""
    mod, s3 = env
    inbound = _document().compress(BUCKET, "classification")
    if legacy:
        inbound = _legacy_wrapper(inbound)
    inline = _document(**{field: OTHER[field]}).to_dict()
    if field != "id":
        inline["id"] = RUN["id"]

    out = _dispatch(mod, monkeypatch, inbound, inline)

    _assert_refused(out, inbound, field)


@pytest.mark.unit
@pytest.mark.parametrize("field", IDENTITY_FIELDS)
def test_an_inline_document_that_omits_an_identity_field_keeps_the_runs(
    env, monkeypatch, field
):
    """The dispatcher writes an inline document's body, so a field the hook left
    out is written as the run's rather than read as unset."""
    mod, s3 = env
    inbound = _document().compress(BUCKET, "classification")
    inline = _document().to_dict()
    inline.pop(field)

    out = _dispatch(mod, monkeypatch, inbound, inline)

    assert out["documentUpdatedBy"] == ["f"], out["results"]
    assert _identity_of(Document.load_document(out["document"], BUCKET)) == RUN


@pytest.mark.unit
@pytest.mark.parametrize("field", IDENTITY_FIELDS)
def test_an_inline_document_that_clears_an_identity_field_is_refused(
    env, monkeypatch, field
):
    """A field the hook SETS to unset is a change like any other."""
    mod, s3 = env
    inbound = _document().compress(BUCKET, "classification")
    inline = _document().to_dict()
    inline[field] = None

    out = _dispatch(mod, monkeypatch, inbound, inline)

    _assert_refused(out, inbound, field)


@pytest.mark.unit
@pytest.mark.parametrize("legacy", [False, True], ids=["wrapper", "legacy-wrapper"])
def test_an_inline_update_that_keeps_the_identity_is_accepted(env, monkeypatch, legacy):
    mod, s3 = env
    inbound = _document().compress(BUCKET, "classification")
    if legacy:
        inbound = _legacy_wrapper(inbound)
    changed = _document()
    changed.num_pages = 4

    out = _dispatch(mod, monkeypatch, inbound, changed.to_dict())

    assert out["documentUpdatedBy"] == ["f"], out["results"]
    loaded = Document.load_document(out["document"], BUCKET)
    assert loaded.num_pages == 4
    assert _identity_of(loaded) == RUN


@pytest.mark.unit
def test_an_inline_inbound_document_is_its_own_identity(env, monkeypatch):
    mod, s3 = env
    inbound = _document().to_dict()
    inline = _document(output_bucket="other-out").to_dict()

    out = _dispatch(mod, monkeypatch, inbound, inline)

    _assert_refused(out, inbound, "output_bucket")


@pytest.mark.unit
def test_an_unreadable_inbound_body_refuses_the_update(env, monkeypatch):
    """With no identity on the inbound wrapper and no body to read it from,
    nothing can be checked, so the update is not taken."""
    mod, s3 = env
    inbound = _legacy_wrapper(_document().compress(BUCKET, "classification"))
    inbound["s3_uri"] = f"s3://{BUCKET}/compressed_documents/w2.pdf/gone.json"

    out = _dispatch(mod, monkeypatch, inbound, _document().to_dict())

    assert out["document"] == inbound
    assert "could not read" in out["results"][0]["documentUpdateRejected"]


@pytest.mark.unit
def test_chained_hooks_are_each_held_to_the_runs_identity(env, monkeypatch):
    mod, s3 = env
    inbound = _document().compress(BUCKET, "classification")
    first = _dispatch(mod, monkeypatch, inbound, _document().to_dict())["document"]
    ref = _document(input_key="other.pdf").compress(BUCKET, "hook2")
    ref.pop("input_key")

    out = _dispatch(mod, monkeypatch, first, ref)

    assert out["document"] == first


# --- Document.compress / decompress ------------------------------------------


@pytest.mark.unit
def test_compress_puts_the_identity_on_the_wrapper(env):
    wrapper = _document().compress(BUCKET, "step")
    assert wrapper["document_id"] == RUN["id"]
    for f in IDENTITY_FIELDS:
        if f != "id":
            assert wrapper[f] == RUN[f], f


@pytest.mark.unit
@pytest.mark.parametrize("field", IDENTITY_FIELDS)
def test_decompress_refuses_a_body_whose_identity_disagrees_with_the_wrapper(
    env, field
):
    """The check every later step makes, whoever produced the reference."""
    wrapper = _document().compress(BUCKET, "step")
    foreign = _document(**{field: OTHER[field]}).compress(BUCKET, "other")
    wrapper["s3_uri"] = foreign["s3_uri"]

    with pytest.raises(ValueError, match=field if field != "id" else "document_id"):
        Document.load_document(wrapper, BUCKET)


@pytest.mark.unit
def test_decompress_checks_only_what_a_legacy_wrapper_carries(env):
    """A wrapper written before compress() carried the identity is still read."""
    wrapper = _legacy_wrapper(_document().compress(BUCKET, "step"))
    assert _identity_of(Document.load_document(wrapper, BUCKET)) == RUN


@pytest.mark.unit
def test_decompress_accepts_an_unset_field_written_as_empty(env):
    """`None` and an empty string are the same absent value on either side."""
    doc = _document(test_set_id=None, workflow_execution_arn="")
    wrapper = doc.compress(BUCKET, "step")
    wrapper["test_set_id"] = ""
    wrapper["workflow_execution_arn"] = None
    loaded = Document.load_document(wrapper, BUCKET)
    assert loaded.id == RUN["id"]


@pytest.mark.unit
def test_the_dispatcher_and_the_model_hold_the_same_identity(env):
    """The dispatcher does not import idp_common, so it keeps its own copy."""
    from idp_common.models import DOCUMENT_IDENTITY_FIELDS

    mod, _ = env
    assert mod._DOCUMENT_IDENTITY_FIELDS == DOCUMENT_IDENTITY_FIELDS
    assert ("id",) + DOCUMENT_IDENTITY_FIELDS == IDENTITY_FIELDS


@pytest.mark.unit
def test_a_reference_without_document_id_is_judged_by_its_body(env, monkeypatch):
    mod, s3 = env
    inbound = _document().compress(BUCKET, "classification")
    ref = _document(id="other.pdf").compress(BUCKET, "hook")
    del ref["document_id"]

    out = _dispatch(mod, monkeypatch, inbound, ref)

    _assert_refused(out, inbound, "id")


@pytest.mark.unit
@pytest.mark.parametrize(
    "s3_uri",
    [
        f"s3://{BUCKET}/sections/1/result.json",
        "s3://another-bucket/compressed_documents/w2.pdf/x.json",
    ],
    ids=["outside-prefix", "foreign-bucket"],
)
def test_a_reference_that_may_not_be_read_is_refused_unread(env, monkeypatch, s3_uri):
    """The body is read only after the reference is bounded to the working
    bucket's compressed_documents/ prefix."""
    mod, s3 = env
    inbound = _document().compress(BUCKET, "classification")
    ref = _document().compress(BUCKET, "hook")
    ref["s3_uri"] = s3_uri
    reads = []
    real_get = mod._s3.get_object
    monkeypatch.setattr(
        mod._s3, "get_object", lambda **kw: reads.append(kw) or real_get(**kw)
    )

    out = _dispatch(mod, monkeypatch, inbound, ref)

    assert out["document"] == inbound
    assert reads == []


@pytest.mark.unit
@pytest.mark.parametrize("field", [f for f in IDENTITY_FIELDS if f != "id"])
def test_decompress_refuses_a_body_that_sets_what_the_wrapper_leaves_unset(env, field):
    """A wrapper that carries a field as unset names a document without it."""
    wrapper = _document(**{field: None}).compress(BUCKET, "step")
    foreign = _document().compress(BUCKET, "other")
    wrapper["s3_uri"] = foreign["s3_uri"]

    with pytest.raises(ValueError, match=field):
        Document.load_document(wrapper, BUCKET)


@pytest.mark.unit
def test_a_body_that_is_not_a_document_is_refused(env, monkeypatch):
    mod, s3 = env
    inbound = _document().compress(BUCKET, "classification")
    ref = {
        "compressed": True,
        "s3_uri": _store(s3, "compressed_documents/w2.pdf/hook.json", [RUN]),
        "document_id": "w2.pdf",
        "sections": [],
    }

    out = _dispatch(mod, monkeypatch, inbound, ref)

    assert out["document"] == inbound
    assert "not an object" in out["results"][0]["documentUpdateRejected"]


@pytest.mark.unit
def test_a_legacy_inbound_wrapper_without_a_uri_refuses_the_update(env, monkeypatch):
    mod, s3 = env
    inbound = _legacy_wrapper(_document().compress(BUCKET, "classification"))
    del inbound["s3_uri"]

    out = _dispatch(mod, monkeypatch, inbound, _document().to_dict())

    assert out["document"] == inbound
    assert "invalid s3_uri" in out["results"][0]["documentUpdateRejected"]


@pytest.mark.unit
def test_an_accepted_reference_without_document_id_leaves_with_the_runs(
    env, monkeypatch
):
    """So Document.decompress() checks the body's id at every later step."""
    mod, s3 = env
    inbound = _document().compress(BUCKET, "classification")
    ref = _document().compress(BUCKET, "hook")
    del ref["document_id"]

    out = _dispatch(mod, monkeypatch, inbound, ref)

    assert out["documentUpdatedBy"] == ["f"], out["results"]
    assert out["document"]["document_id"] == RUN["id"]


@pytest.mark.unit
@pytest.mark.parametrize("inbound_value,returned_value", [(None, ""), ("", None)])
def test_unset_written_either_way_is_the_same_value(
    env, monkeypatch, inbound_value, returned_value
):
    mod, s3 = env
    inbound = _document(test_set_id=inbound_value).compress(BUCKET, "classification")
    inline = _document(test_set_id=returned_value).to_dict()

    out = _dispatch(mod, monkeypatch, inbound, inline)

    assert out["documentUpdatedBy"] == ["f"], out["results"]


@pytest.mark.unit
def test_a_stored_body_without_an_id_is_read_as_its_input_key(env, monkeypatch):
    """Document.from_dict reads an absent id as input_key, and so does the check."""
    mod, s3 = env
    inbound = _document().compress(BUCKET, "classification")
    body = _document().to_dict()
    del body["id"]
    ref = {
        "compressed": True,
        "s3_uri": _store(s3, "compressed_documents/w2.pdf/hook.json", body),
        "document_id": "w2.pdf",
        "sections": [],
    }

    out = _dispatch(mod, monkeypatch, inbound, ref)

    assert out["documentUpdatedBy"] == ["f"], out["results"]
    assert Document.load_document(out["document"], BUCKET).id == RUN["id"]


@pytest.mark.unit
def test_an_omitted_id_is_the_runs_when_it_is_not_the_input_key(env, monkeypatch):
    """Document.from_dict would read an omitted id as input_key; the run's id is
    another value here, so the stored body has to carry it explicitly."""
    mod, s3 = env
    inbound = _document(id="doc-1").compress(BUCKET, "classification")
    inline = _document(id="doc-1").to_dict()
    del inline["id"]

    out = _dispatch(mod, monkeypatch, inbound, inline)

    assert out["documentUpdatedBy"] == ["f"], out["results"]
    assert Document.load_document(out["document"], BUCKET).id == "doc-1"
