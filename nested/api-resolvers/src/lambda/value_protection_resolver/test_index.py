# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The value-protection resolver: who may reveal, and what reaches the provider."""

import io
import json
import os

os.environ.setdefault("AWS_DEFAULT_REGION", "us-west-2")
os.environ.setdefault("AWS_REGION", "us-west-2")
os.environ.setdefault("AWS_ACCOUNT_ID", "111122223333")
os.environ.setdefault("TRACKING_TABLE", "tracking")

import index  # noqa: E402
import pytest  # noqa: E402

pytestmark = pytest.mark.unit

ARN = "arn:aws:lambda:us-west-2:111122223333:function:IDP1-feature-pii-PiiTokenizer-abc"


def _event(field, groups, **arguments):
    return {
        "info": {"fieldName": field},
        "identity": {
            "username": "alice",
            "claims": {"sub": "s-1", "cognito:groups": groups},
        },
        "arguments": arguments,
    }


class _Lambda:
    def __init__(self, response=None, error=None):
        self.calls = []
        self.response = response or {}
        self.error = error

    def invoke(self, **kwargs):
        self.calls.append(json.loads(kwargs["Payload"]))
        out = {"Payload": io.BytesIO(json.dumps(self.response).encode())}
        if self.error:
            out["FunctionError"] = self.error
        return out


class _Tracking:
    """A tracking table holding the rows a case puts in ``items``, keyed by PK.

    Every document key is tracked unless a case says otherwise (a row of ``None``):
    a role without Test Studio is refused a key no document is tracked under.
    """

    def __init__(self):
        self.items = {}

    def get_item(self, Key, **_kwargs):
        pk = Key["PK"]
        if pk not in self.items and pk.startswith("doc#"):
            return {"Item": {"PK": pk}}
        item = self.items.get(pk)
        return {"Item": item} if item is not None else {}


@pytest.fixture
def wired(monkeypatch):
    """Scope allowed, document tracked under profile p1, provider configured."""
    state = {
        "scope_checked": [],
        "config": {"value_protection": {"enabled": True, "arn": ARN}},
    }
    monkeypatch.setattr(
        index.document_scope,
        "require_document_scope",
        lambda event, keys, **kw: state["scope_checked"].extend(keys),
    )
    monkeypatch.setattr(
        index.document_scope, "tracked_config_version", lambda table, key: "p1"
    )
    state["tracking"] = _Tracking()
    monkeypatch.setattr(index, "_tracking_table", lambda: state["tracking"])
    monkeypatch.setattr(index, "get_config", lambda version, as_model: state["config"])
    fake = _Lambda(
        {"status": "ok", "content": {"name": "Jane"}, "pageImages": {"1": "https://x"}}
    )
    monkeypatch.setattr(index, "_lambda", fake)
    state["lambda"] = fake
    return state


@pytest.mark.parametrize(
    "groups, message",
    [
        (["Reviewer"], "PiiRevealer"),
        (["PiiRevealer"], "review role"),
        (["Viewer", "PiiRevealer"], "review role"),
        ([], "review role"),
    ],
)
def test_reveal_needs_a_review_role_and_the_revealer_group(wired, groups, message):
    event = _event("revealProtectedValues", groups, objectKey="doc.pdf", content="{}")
    with pytest.raises(PermissionError, match=message):
        index.lambda_handler(event, None)
    assert wired["lambda"].calls == [], "nothing may reach the provider"
    assert wired["scope_checked"] == []


@pytest.mark.parametrize(
    "field, args",
    [
        ("revealProtectedValues", {"objectKey": "d", "content": "not json"}),
        ("protectReviewEdits", {"objectKey": "d", "edits": "not json"}),
    ],
)
def test_a_refusal_is_not_pre_empted_by_bad_arguments(wired, monkeypatch, field, args):
    event = _event(field, ["Reviewer"], **args)
    with pytest.raises(PermissionError, match="PiiRevealer"):
        index.lambda_handler(event, None)

    def refuse(event, keys, **kw):
        raise PermissionError("Unauthorized: out of scope")

    monkeypatch.setattr(index.document_scope, "require_document_scope", refuse)
    event = _event(field, ["Reviewer", "PiiRevealer"], **args)
    with pytest.raises(PermissionError, match="out of scope"):
        index.lambda_handler(event, None)


def test_a_scope_refusal_stops_the_reveal(wired, monkeypatch):
    def refuse(event, keys, **kw):
        raise PermissionError("Unauthorized: out of scope")

    monkeypatch.setattr(index.document_scope, "require_document_scope", refuse)
    event = _event(
        "revealProtectedValues",
        ["Reviewer", "PiiRevealer"],
        objectKey="d",
        content="{}",
    )
    with pytest.raises(PermissionError, match="out of scope"):
        index.lambda_handler(event, None)
    assert wired["lambda"].calls == []


def test_reveal_sends_the_content_and_returns_the_providers_answer(wired):
    event = _event(
        "revealProtectedValues",
        ["Reviewer", "PiiRevealer"],
        objectKey="doc.pdf",
        content=json.dumps({"name": "[PII_NAME_0001]"}),
        pageIds=["1"],
    )
    out = index.lambda_handler(event, None)
    assert out == {
        "status": "ok",
        "content": {"name": "Jane"},
        "pageImages": {"1": "https://x"},
        "detokenization": None,
        "pageImagesOmitted": 0,
    }
    (call,) = wired["lambda"].calls
    assert call == {
        "action": "reveal",
        "documentId": "doc.pdf",
        "content": {"name": "[PII_NAME_0001]"},
        "pageIds": ["1"],
        "caller": {"sub": "s-1", "username": "alice"},
    }
    assert wired["scope_checked"] == ["doc.pdf"]


#: A Test Studio run's document, by each of the three markers that recognise one.
_RUN_DOCUMENTS = {
    "test-set-id": ("doc.pdf", {"doc#doc.pdf": {"TestSetId": "ts-1"}}),
    "submission-source": (
        "doc.pdf",
        {"doc#doc.pdf": {"SubmissionSource": "test-studio"}},
    ),
    "run-folder": (
        "run-7/doc.pdf",
        {"doc#run-7/doc.pdf": {}, "testrun#run-7": {"PK": "testrun#run-7"}},
    ),
}


@pytest.mark.parametrize("field", ["revealProtectedValues", "protectReviewEdits"])
@pytest.mark.parametrize("marker", sorted(_RUN_DOCUMENTS))
def test_a_reviewer_is_refused_a_test_studio_run_document(wired, field, marker):
    """Refused as every other read of such a document refuses a caller without Test
    Studio, before the profile is read or the provider called."""
    key, rows = _RUN_DOCUMENTS[marker]
    wired["tracking"].items.update(rows)
    event = _event(
        field, ["Reviewer", "PiiRevealer"], objectKey=key, content="{}", edits="[]"
    )
    with pytest.raises(PermissionError, match="^Unauthorized: you are not permitted"):
        index.lambda_handler(event, None)
    assert wired["lambda"].calls == []


@pytest.mark.parametrize("field", ["revealProtectedValues", "protectReviewEdits"])
def test_a_reviewer_is_refused_an_untracked_key_like_a_withheld_one(wired, field):
    wired["tracking"].items["doc#gone/doc.pdf"] = None
    event = _event(
        field,
        ["Reviewer", "PiiRevealer"],
        objectKey="gone/doc.pdf",
        content="{}",
        edits="[]",
    )
    with pytest.raises(PermissionError) as refused:
        index.lambda_handler(event, None)
    assert str(refused.value) == (
        "Unauthorized: you are not permitted to act on that document."
    )
    assert wired["lambda"].calls == []


@pytest.mark.parametrize("role", ["Admin", "Author"])
def test_a_test_studio_role_reveals_a_test_studio_run_document(wired, role):
    key, rows = _RUN_DOCUMENTS["submission-source"]
    wired["tracking"].items.update(rows)
    event = _event(
        "revealProtectedValues", [role, "PiiRevealer"], objectKey=key, content="{}"
    )
    assert index.lambda_handler(event, None)["status"] == "ok"


def test_a_profile_without_value_protection_reveals_nothing(wired):
    wired["config"] = {"value_protection": {"enabled": False}}
    event = _event(
        "revealProtectedValues", ["Admin", "PiiRevealer"], objectKey="d", content="{}"
    )
    assert index.lambda_handler(event, None) == {"status": "not_protected"}
    assert wired["lambda"].calls == []


def test_edits_on_a_profile_without_value_protection_are_refused(wired):
    wired["config"] = {"value_protection": {"enabled": False}}
    event = _event(
        "protectReviewEdits",
        ["Admin", "PiiRevealer"],
        objectKey="d",
        edits='[{"value": "Jane Smith", "previous": "[PII_NAME_0001]"}]',
    )
    out = index.lambda_handler(event, None)
    assert out == {"status": "not_protected"}
    assert "Jane" not in str(out)
    assert wired["lambda"].calls == []


@pytest.mark.parametrize(
    "arn",
    [
        "arn:aws:lambda:us-west-2:999999999999:function:elsewhere",
        "arn:aws:lambda:eu-west-1:111122223333:function:elsewhere",
        "arn:aws:s3:::bucket",
        "",
    ],
)
def test_a_provider_outside_this_account_and_region_is_refused(wired, arn):
    wired["config"] = {"value_protection": {"enabled": True, "arn": arn}}
    event = _event(
        "revealProtectedValues", ["Admin", "PiiRevealer"], objectKey="d", content="{}"
    )
    with pytest.raises(RuntimeError, match="misconfigured"):
        index.lambda_handler(event, None)
    assert wired["lambda"].calls == []


def test_a_provider_failure_is_an_error_not_an_empty_answer(wired):
    wired["lambda"].error = "Unhandled"
    event = _event(
        "revealProtectedValues", ["Admin", "PiiRevealer"], objectKey="d", content="{}"
    )
    with pytest.raises(RuntimeError, match="provider failed"):
        index.lambda_handler(event, None)


def test_an_untracked_document_is_refused(wired, monkeypatch):
    monkeypatch.setattr(
        index.document_scope,
        "tracked_config_version",
        lambda t, k: index.document_scope.ABSENT,
    )
    event = _event(
        "revealProtectedValues", ["Admin", "PiiRevealer"], objectKey="d", content="{}"
    )
    with pytest.raises(PermissionError, match="no tracked document"):
        index.lambda_handler(event, None)


def test_protect_edits_returns_one_token_per_edit(wired):
    wired["lambda"].response = {"tokens": ["[PII_NAME_0001]", "[PII_NAME_0002]"]}
    edits = [{"value": "Jane", "previous": "[PII_NAME_0001]"}, {"value": "Ann"}]
    event = _event(
        "protectReviewEdits",
        ["Reviewer", "PiiRevealer"],
        objectKey="doc.pdf",
        edits=json.dumps(edits),
    )
    out = index.lambda_handler(event, None)
    assert out == {"status": "ok", "tokens": ["[PII_NAME_0001]", "[PII_NAME_0002]"]}
    (call,) = wired["lambda"].calls
    assert call["action"] == "tokenize"
    assert call["edits"] == [
        {"value": "Jane", "previous": "[PII_NAME_0001]"},
        {"value": "Ann", "previous": ""},
    ]


@pytest.mark.parametrize("state", ["expired", "unavailable"])
def test_protect_edits_passes_on_an_expired_vault(wired, state):
    wired["lambda"].response = {"status": state}
    event = _event(
        "protectReviewEdits",
        ["Admin", "PiiRevealer"],
        objectKey="d",
        edits=[{"value": "Jane"}],
    )
    assert index.lambda_handler(event, None) == {"status": state}


def test_protect_edits_refuses_a_short_answer(wired):
    wired["lambda"].response = {"tokens": ["[PII_NAME_0001]"]}
    edits = [{"value": "Jane"}, {"value": "Ann"}]
    event = _event(
        "protectReviewEdits", ["Admin", "PiiRevealer"], objectKey="d", edits=edits
    )
    with pytest.raises(RuntimeError, match="wrong number"):
        index.lambda_handler(event, None)


@pytest.mark.parametrize("edits", ["not json", [{"value": 3}], [{}] * 501])
def test_protect_edits_validates_its_input(wired, edits):
    event = _event(
        "protectReviewEdits", ["Admin", "PiiRevealer"], objectKey="d", edits=edits
    )
    with pytest.raises(ValueError):
        index.lambda_handler(event, None)
    assert wired["lambda"].calls == []


def test_an_unknown_field_is_refused():
    with pytest.raises(ValueError, match="Unknown operation"):
        index.lambda_handler(_event("somethingElse", ["Admin"]), None)


def test_no_value_reaches_the_log_at_debug(wired, caplog):
    import logging

    caplog.set_level(logging.DEBUG)
    wired["lambda"].response = {"tokens": ["[PII_NAME_0001]"]}
    edits = [{"value": "Jane Q Typed", "previous": "[PII_NAME_0001]"}]
    event = _event(
        "protectReviewEdits", ["Reviewer", "PiiRevealer"], objectKey="d", edits=edits
    )
    index.lambda_handler(event, None)
    reveal = _event(
        "revealProtectedValues",
        ["Reviewer", "PiiRevealer"],
        objectKey="d",
        content='{"x": "Secret Spelling"}',
    )
    index.lambda_handler(reveal, None)
    assert "Jane Q Typed" not in caplog.text and "Secret Spelling" not in caplog.text


@pytest.mark.parametrize("page", ["../../other.pdf/pages/1", "1/../2", "", "a" * 65])
def test_a_page_id_that_is_not_a_plain_identifier_is_refused(wired, page):
    event = _event(
        "revealProtectedValues",
        ["Reviewer", "PiiRevealer"],
        objectKey="doc.pdf",
        content="{}",
        pageIds=["1", page],
    )
    with pytest.raises(ValueError, match="plain page identifiers"):
        index.lambda_handler(event, None)
    assert wired["lambda"].calls == []


def test_a_bad_page_id_past_the_cap_is_still_refused(wired):
    pages = [str(n) for n in range(index.MAX_PAGES)] + ["../x"]
    event = _event(
        "revealProtectedValues",
        ["Reviewer", "PiiRevealer"],
        objectKey="doc.pdf",
        content="{}",
        pageIds=pages,
    )
    with pytest.raises(ValueError, match="plain page identifiers"):
        index.lambda_handler(event, None)
