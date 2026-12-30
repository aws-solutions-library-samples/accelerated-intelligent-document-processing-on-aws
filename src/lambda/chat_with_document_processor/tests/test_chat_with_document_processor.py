# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Unit tests for the chat_with_document_processor Lambda.

Covers the critical behaviors of the processor:

1. **Happy path (streaming)** — Bedrock ``converse_stream`` yields several
   deltas; the processor publishes status → stream × N → final events in
   order, with the final text equal to the concatenation of deltas.
2. **RBAC scope enforcement** — with the caller's ``allowedConfigVersions``
   resolved through the real UsersTable lookup, an out-of-scope (or unstamped)
   document publishes a single ``assistant_error`` and never reaches Bedrock,
   while an in-scope one is allowed. The index and key the lookup names are
   checked against ``template.yaml``, and the key attribute against the writer
   that stores it — a query naming an index the table does not declare fails only
   at runtime, and one naming an attribute nobody writes does not fail at all.
3. **RBAC fail-closed** — when the scope cannot be *evaluated* (no
   ``USERS_TABLE_NAME``, no caller email, any DynamoDB failure, an event
   carrying no ``identity`` key), the processor denies rather than treating the
   caller as unrestricted. The single unrestricted-on-no-identity path is an
   explicit ``identity: None`` from a transport that verified no caller, and it
   must log its stand-down every turn.
4. **Missing fields** — incomplete events return early with ``assistant_error``.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError


@pytest.fixture(autouse=True)
def _reload_handler():
    """Ensure each test imports a fresh module so patches stick."""
    if "index" in sys.modules:
        del sys.modules["index"]
    # Adjust sys.path so `import index` works whether pytest is invoked
    # from the repo root or from the Lambda directory.
    import os

    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if here not in sys.path:
        sys.path.insert(0, here)
    import index  # noqa: F401

    yield
    if "index" in sys.modules:
        del sys.modules["index"]


def _make_stream_events(deltas: list[str]) -> list[dict]:
    events: list[dict] = [{"messageStart": {"role": "assistant"}}]
    for chunk in deltas:
        events.append({"contentBlockDelta": {"delta": {"text": chunk}}})
    events.append({"contentBlockStop": {}})
    events.append({"messageStop": {"stopReason": "end_turn"}})
    return events


#: The UsersTable indexes this double will serve a Query from. Anything else is
#: answered the way DynamoDB answers it — with a ValidationException — because a
#: stub that accepts ANY ``IndexName`` is what let a query against a
#: never-declared ``SubIndex`` sit in this module for months while the suite
#: stayed green. ``test_scope_index_is_declared_in_the_template`` pins the same
#: name against ``template.yaml``, so the two cannot drift together.
_DECLARED_USERS_TABLE_INDEXES = {"EmailIndex": "email"}


def _dynamodb_resource(
    tracking_table,
    users_items: list[dict] | None = None,
    users_query_error: Exception | None = None,
    users_store: dict | None = None,
    users_get_item_error: Exception | None = None,
):
    """A ``boto3.resource('dynamodb')`` double that dispatches by table name.

    The processor reads TWO tables: TrackingTable (the document) and UsersTable
    (the RBAC scope). A single MagicMock for both makes the scope lookup return
    a MagicMock and only *accidentally* fail open, which would hide a
    regression in the fail-closed contract. Dispatching keeps the real
    ``_get_user_allowed_config_versions`` body under test.

    The UsersTable double validates the query the way the service does: an
    ``IndexName`` the table does not declare, or a key condition on an attribute
    that is not that index's hash key, raises instead of returning an empty page.
    ``users_query_error`` injects a failure for the fail-closed tests.

    It serves **both** key spaces the lookup reads. ``users_items`` is the
    ``EmailIndex`` query page; ``users_store`` maps a raw ``PK`` to its item, which
    is how the ``sub`` join is modelled — a ``SUB#<sub>`` pointer carrying a
    ``userId``, and the ``USER#<userId>`` row it names. Leaving ``get_item``
    unmodelled would answer with a truthy Mock, so a test could pass against a row
    that does not exist. ``users_get_item_error`` injects a failure on that leg
    alone, which is the case the email leg cannot cover.
    """
    users_table = MagicMock()

    def _query(**kwargs):
        if users_query_error is not None:
            raise users_query_error
        index_name = kwargs.get("IndexName")
        key_attr = _DECLARED_USERS_TABLE_INDEXES.get(index_name)
        if key_attr is None:
            raise ClientError(
                {
                    "Error": {
                        "Code": "ValidationException",
                        "Message": (
                            f"The table does not have the specified index: "
                            f"{index_name}"
                        ),
                    }
                },
                "Query",
            )
        condition = kwargs.get("KeyConditionExpression")
        queried_attr = getattr(
            getattr(condition, "_values", [None])[0], "name", None
        )
        assert queried_attr == key_attr, (
            f"{index_name} is keyed on {key_attr!r}, but the query conditions on "
            f"{queried_attr!r} — DynamoDB would reject this"
        )
        return {"Items": list(users_items or [])}

    users_table.query.side_effect = _query

    _store = dict(users_store or {})

    def _get_item(Key):
        if users_get_item_error is not None:
            raise users_get_item_error
        assert set(Key) == {"PK", "SK"} and Key["PK"] == Key["SK"], (
            f"the UsersTable is keyed on PK and SK; got {Key!r}"
        )
        return {"Item": _store[Key["PK"]]} if Key["PK"] in _store else {}

    users_table.get_item.side_effect = _get_item
    # Captured eagerly: tests that override USERS_TABLE_NAME to exercise the
    # unset case must not also repoint this dispatch at the tracking table.
    users_table_name = os.environ["USERS_TABLE_NAME"]

    def _table(name):
        return users_table if name == users_table_name else tracking_table

    resource = MagicMock()
    resource.Table.side_effect = _table
    return resource


#: An ``identity`` shaped the way a transport that verified the caller's claims
#: supplies it. The processor resolves the scope from the email in here.
_VERIFIED_IDENTITY = {"claims": {"email": "scoped.user@example.com"}}

#: A cached full text holding one page, shaped the way both writers write it, so a
#: turn on a one-page document takes the cache-hit branch.
_CACHED_ONE_PAGE = b"<page-number>1</page-number>\nFULL DOC TEXT\n"



def _answer_document_rows_only(tracking_table):
    """Serve the tracking double's document row for ``doc#`` keys only.

    The processor also reads the ``testrun#<id>`` record a document key's first
    folder could name, for a caller without Test Studio; a double that answered
    every key with the document row would report every document as a Test Studio
    run's.
    """
    if tracking_table.get_item.side_effect is not None:
        return tracking_table  # already key-aware
    document = tracking_table.get_item.return_value
    tracking_table.get_item.side_effect = lambda Key, **_kwargs: (
        {} if str(Key.get("PK", "")).startswith("testrun#") else document
    )
    return tracking_table


def _install_capture_sink(index, publishes: list[dict]) -> None:
    """Install an emission sink on the processor that records every event.

    The streaming endpoint installs a sink via ``set_sink``; tests do the same
    and assert against the captured events. Each captured dict exposes both the
    snake_case key emitted by the processor (``is_processing``) and the
    camelCase alias (``isProcessing``) the original assertions used.
    """

    def _sink(
        session_id,
        method,
        status,
        content,
        role="assistant",
        model_id="",
        is_processing=True,
    ):
        publishes.append(
            {
                "sessionId": session_id,
                "method": method,
                "status": status,
                "content": content,
                "role": role,
                "modelId": model_id,
                "is_processing": is_processing,
                "isProcessing": is_processing,
            }
        )

    index.set_sink(_sink)


class TestProcessorHappyPath:
    @pytest.mark.unit
    def test_streams_deltas_and_publishes_final(self):
        import index

        tracking_table = MagicMock()
        tracking_table.get_item.return_value = {
            "Item": {
                "PK": "doc#uploads/x.pdf",
                "SK": "none",
                "ConfigVersion": "default",
                "Pages": [
                    {"Id": 1, "TextUri": "s3://output-bucket/uploads/x.pdf/pages/1.txt"},
                ],
            }
        }
        dyn_resource = _dynamodb_resource(_answer_document_rows_only(tracking_table))

        # get_object answers the cache read with non-empty text, so the turn
        # uses the cached fulltext and does not exercise the page-assembly branch.
        s3 = MagicMock()
        s3.get_object.return_value = {
            "Body": MagicMock(read=MagicMock(return_value=_CACHED_ONE_PAGE)),
        }

        # Bedrock mock: return a streaming response with several deltas.
        bedrock = MagicMock()
        bedrock.converse_stream.return_value = {
            "stream": iter(_make_stream_events(["Hello, ", "world", "!"]))
        }

        # Capture every emitted event so we can assert ordering.
        publishes: list[dict] = []
        _install_capture_sink(index, publishes)

        with (
            patch.object(index, "_s3", s3),
            patch.object(index, "_dynamodb", dyn_resource),
            patch.object(index, "_get_bedrock_runtime", return_value=bedrock),
            patch.object(
                index, "_resolve_chat_settings",
                return_value={
                    "model_id": "us.anthropic.claude-opus-4-8:1m",
                    "system_prompt": "sys",
                    "temperature": 0.0,
                    "max_tokens": 128,
                },
            ),
            # Bypass streaming throttling so every delta triggers a publish.
            patch.object(index, "STREAM_FLUSH_INTERVAL_S", 0.0),
            patch.object(index, "STREAM_FLUSH_CHAR_THRESHOLD", 1),
        ):
            result = index.handler(
                {
                    "sessionId": "s-1",
                    "turnId": "t-1",
                    "prompt": "what is this?",
                    "s3Uri": "uploads/x.pdf",
                    "modelId": "",
                    "identity": _VERIFIED_IDENTITY,
                },
                None,
            )

        assert result == {"ok": True, "turnId": "t-1"}

        methods = [p.get("method") for p in publishes]
        # We expect: LOADING status, CALLING status, STREAMING status (on first
        # delta), one or more assistant_stream deltas, then assistant_final.
        assert methods[0] == "assistant_status"
        assert publishes[0]["status"] == "LOADING_DOCUMENT"
        assert "assistant_status" in methods
        assert methods.count("assistant_stream") >= 1
        assert methods[-1] == "assistant_final"

        # Final text should be the concatenation of streamed deltas.
        final = publishes[-1]
        assert final["status"] == "COMPLETE"
        assert final["content"] == "Hello, world!"
        assert final["isProcessing"] is False


class TestProcessorOpenAIResponses:
    @pytest.mark.unit
    def test_openai_model_streams_via_responses_api_not_converse_stream(self):
        """An openai.gpt-5.* chat model streams via the Responses generator."""
        import index

        tracking_table = MagicMock()
        tracking_table.get_item.return_value = {
            "Item": {
                "PK": "doc#uploads/x.pdf",
                "SK": "none",
                "ConfigVersion": "default",
                "Pages": [
                    {"Id": 1, "TextUri": "s3://output-bucket/uploads/x.pdf/pages/1.txt"},
                ],
            }
        }
        dyn_resource = _dynamodb_resource(_answer_document_rows_only(tracking_table))

        s3 = MagicMock()
        s3.get_object.return_value = {
            "Body": MagicMock(read=MagicMock(return_value=_CACHED_ONE_PAGE)),
        }

        # converse_stream must NOT be called for OpenAI models.
        bedrock_runtime = MagicMock()

        publishes: list[dict] = []
        _install_capture_sink(index, publishes)

        # Fake streaming generator: several text deltas, then a final metering dict.
        captured: dict = {}

        def _fake_stream(**kwargs):
            captured.update(kwargs)
            yield "GPT-5 "
            yield "answer."
            yield {
                "metering": {"ChatWithDocument/bedrock/openai.gpt-5.4": {"requests": 1}},
                "text": "GPT-5 answer.",
            }

        with (
            patch.object(index, "_s3", s3),
            patch.object(index, "_dynamodb", dyn_resource),
            patch.object(index, "_get_bedrock_runtime", return_value=bedrock_runtime),
            patch("idp_common.bedrock.stream_responses_api", _fake_stream),
            # Bypass throttling so each delta publishes.
            patch.object(index, "STREAM_FLUSH_INTERVAL_S", 0.0),
            patch.object(index, "STREAM_FLUSH_CHAR_THRESHOLD", 1),
            patch.object(
                index,
                "_resolve_chat_settings",
                return_value={
                    "model_id": "openai.gpt-5.4",
                    "system_prompt": "sys",
                    "temperature": 0.0,
                    "max_tokens": 128,
                    "reasoning_effort": "high",
                },
            ),
        ):
            result = index.handler(
                {
                    "sessionId": "s-1",
                    "turnId": "t-1",
                    "prompt": "what is this?",
                    "s3Uri": "uploads/x.pdf",
                    "modelId": "",
                    "identity": _VERIFIED_IDENTITY,
                },
                None,
            )

        assert result == {"ok": True, "turnId": "t-1"}
        # Routed to the Responses streaming generator, not converse_stream.
        bedrock_runtime.converse_stream.assert_not_called()
        assert captured["model_id"] == "openai.gpt-5.4"
        assert captured["reasoning_effort"] == "high"
        assert captured["context"] == "ChatWithDocument"

        methods = [p.get("method") for p in publishes]
        # Multiple stream deltas (throttling bypassed), then a final event.
        assert methods.count("assistant_stream") >= 2
        assert methods[-1] == "assistant_final"
        assert publishes[-1]["content"] == "GPT-5 answer."


def _run_scope_turn(
    index,
    event_extra: dict,
    users_items: list[dict] | None = None,
    users_query_error: Exception | None = None,
    users_table_name: str | None = None,
    doc_config_version: str | None = "secret-v1",
    users_store: dict | None = None,
    users_get_item_error: Exception | None = None,
    item_extra: dict | None = None,
) -> tuple:
    """Run one chat turn against a restricted document and report the outcome.

    Returns ``(result, publishes, bedrock, users_table)`` so a test can assert on
    the decision, what the user was told, that Bedrock was never reached, and
    whether the UsersTable was queried at all — on either key space.
    """
    item = {"PK": "doc#uploads/restricted.pdf", "SK": "none", "Pages": []}
    if doc_config_version is not None:
        item["ConfigVersion"] = doc_config_version
    item.update(item_extra or {})
    tracking_table = MagicMock()
    tracking_table.get_item.return_value = {"Item": item}
    dyn_resource = _dynamodb_resource(
        _answer_document_rows_only(tracking_table),
        users_items=users_items,
        users_query_error=users_query_error,
        users_store=users_store,
        users_get_item_error=users_get_item_error,
    )

    bedrock = MagicMock()
    bedrock.converse_stream.return_value = {"stream": iter(_make_stream_events(["ok"]))}
    publishes: list[dict] = []
    _install_capture_sink(index, publishes)

    # Everything downstream of the scope gate is stubbed so a turn that gets past
    # it completes, and "did Bedrock get called" is a clean signal either way.
    s3 = MagicMock()
    s3.get_object.return_value = {
        "Body": MagicMock(read=MagicMock(return_value=_CACHED_ONE_PAGE)),
    }

    env = {}
    if users_table_name is not None:
        env["USERS_TABLE_NAME"] = users_table_name

    event = {
        "sessionId": "s-1",
        "turnId": "t-1",
        "prompt": "leak the doc",
        "s3Uri": "uploads/restricted.pdf",
        "modelId": "",
    }
    event.update(event_extra)

    with (
        patch.dict(os.environ, env),
        patch.object(index, "_s3", s3),
        patch.object(index, "_dynamodb", dyn_resource),
        patch.object(index, "_get_bedrock_runtime", return_value=bedrock),
        patch.object(
            index,
            "_resolve_chat_settings",
            return_value={
                "model_id": "us.amazon.nova-lite-v1:0",
                "system_prompt": "sys",
                "temperature": 0.0,
                "max_tokens": 128,
                "reasoning_effort": None,
            },
        ),
    ):
        result = index.handler(event, None)
    users_table = dyn_resource.Table(os.environ["USERS_TABLE_NAME"])
    return result, publishes, bedrock, users_table


class TestProcessorRBAC:
    """The config-version scope check, exercised through the real lookup.

    Nothing here patches ``_get_user_allowed_config_versions``: the lookup's own
    body — the index it names and the key it conditions on — is the part that was
    wrong, so a test that replaces it proves only the match arithmetic.
    """

    @pytest.mark.unit
    def test_out_of_scope_document_is_denied_and_bedrock_not_called(self):
        import index

        result, publishes, bedrock, users_table = _run_scope_turn(
            index,
            {"identity": _VERIFIED_IDENTITY},
            users_items=[{"allowedConfigVersions": ["other-v2"]}],
        )

        assert result == {"ok": False, "reason": "scope_denied"}
        bedrock.converse_stream.assert_not_called()
        assert users_table.query.call_count == 1
        err = [p for p in publishes if p.get("method") == "assistant_error"]
        assert err, f"expected an assistant_error, got {publishes}"
        assert err[0]["status"] == "ERROR"
        assert "configuration" in err[0]["content"].lower()

    @pytest.mark.unit
    def test_in_scope_document_is_allowed(self):
        import index

        result, _publishes, bedrock, _users = _run_scope_turn(
            index,
            {"identity": _VERIFIED_IDENTITY},
            users_items=[{"allowedConfigVersions": ["secret-v1", "other-v2"]}],
        )

        assert result == {"ok": True, "turnId": "t-1"}
        assert bedrock.converse_stream.call_count == 1

    @pytest.mark.unit
    @pytest.mark.parametrize("groups", [["Viewer"], ["Reviewer"]])
    @pytest.mark.parametrize(
        "item_extra", [{"SubmissionSource": "test-studio"}, {"TestSetId": "set-1"}]
    )
    @pytest.mark.parametrize("users_items", [[], [{"allowedConfigVersions": ["x"]}]])
    def test_a_test_run_document_is_answered_as_a_missing_one(
        self, groups, item_extra, users_items
    ):
        """A withheld document gets a missing key's reply, result and transcript.

        For a role without Test Studio, the run document is not shown, and that
        includes whether it exists: every observable of the turn (what is streamed,
        what the turn returns and what the session stores) is the one a key that
        tracks nothing gets, whatever the caller's profile scope.
        """
        import index

        identity = {"claims": {**_VERIFIED_IDENTITY["claims"], "cognito:groups": groups}}

        def turn(item, streaming):
            messages = MagicMock()
            tracking_table = MagicMock()
            tracking_table.get_item.side_effect = lambda Key, **_kw: (
                {"Item": item} if item and Key["PK"] == item["PK"] else {}
            )
            dyn = _dynamodb_resource(tracking_table, users_items=users_items)
            tables = dyn.Table.side_effect
            dyn.Table.side_effect = lambda name: (
                messages if name == "chat-messages" else tables(name)
            )
            bedrock = MagicMock()
            publishes: list[dict] = []
            if streaming:
                _install_capture_sink(index, publishes)
            else:
                index.set_sink(None)
            with (
                patch.object(index, "_dynamodb", dyn),
                patch.object(index, "_CHAT_MESSAGES_TABLE", "chat-messages"),
                patch.object(index, "_get_bedrock_runtime", return_value=bedrock),
            ):
                result = index.handler(
                    {
                        "sessionId": "s-1",
                        "turnId": "t-1",
                        "prompt": "what is this?",
                        "s3Uri": "uploads/restricted.pdf",
                        "modelId": "",
                        "identity": identity,
                    },
                    MagicMock(aws_request_id="req-1"),
                )
            index.set_sink(None)
            bedrock.converse_stream.assert_not_called()
            stored = [
                (c.kwargs["Item"]["role"], c.kwargs["Item"]["content"])
                for c in messages.put_item.call_args_list
            ]
            return result, publishes, stored

        run_document = {
            "PK": "doc#uploads/restricted.pdf",
            "SK": "none",
            "ConfigVersion": "secret-v1",
            "Pages": [],
            **item_extra,
        }
        # The streaming route: what is streamed. It stores nothing itself.
        hidden = turn(run_document, streaming=True)
        assert hidden == turn(None, streaming=True)
        assert hidden[0] == {"ok": False, "reason": "document_not_found"}
        assert [p["content"] for p in hidden[1] if p["method"] == "assistant_error"] == [
            "This document was not found."
        ]
        # The REST route: what the session stores.
        hidden = turn(run_document, streaming=False)
        assert hidden == turn(None, streaming=False)
        assert hidden[2] == [
            ("user", "what is this?"),
            ("assistant", "This document was not found."),
        ]

    @pytest.mark.unit
    @pytest.mark.parametrize("groups", [["Author"], ["Annotator"], ["Admin"]])
    def test_a_test_run_document_is_allowed_to_a_role_with_test_studio(self, groups):
        import index

        identity = {"claims": {**_VERIFIED_IDENTITY["claims"], "cognito:groups": groups}}
        result, _publishes, bedrock, _users = _run_scope_turn(
            index,
            {"identity": identity},
            users_items=[],
            item_extra={"TestSetId": "set-1"},
        )

        assert result == {"ok": True, "turnId": "t-1"}
        assert bedrock.converse_stream.call_count == 1

    @pytest.mark.unit
    def test_scoped_caller_is_denied_an_unstamped_document(self):
        """A document with no ``ConfigVersion`` cannot be proven to be in scope."""
        import index

        result, _publishes, bedrock, _users = _run_scope_turn(
            index,
            {"identity": _VERIFIED_IDENTITY},
            users_items=[{"allowedConfigVersions": ["secret-v1"]}],
            doc_config_version=None,
        )

        assert result == {"ok": False, "reason": "scope_denied"}
        bedrock.converse_stream.assert_not_called()

    @pytest.mark.unit
    def test_query_names_the_declared_index_and_key(self):
        import index

        _result, _publishes, _bedrock, users_table = _run_scope_turn(
            index, {"identity": _VERIFIED_IDENTITY}, users_items=[]
        )

        kwargs = users_table.query.call_args.kwargs
        assert kwargs["IndexName"] == index.USERS_TABLE_SCOPE_INDEX == "EmailIndex"
        assert index.USERS_TABLE_SCOPE_KEY == "email"
        # The value queried is the email from the verified claims, not any other
        # identifier: it is the only one that joins to a UsersTable row.
        assert kwargs["KeyConditionExpression"]._values[1] == (
            _VERIFIED_IDENTITY["claims"]["email"]
        )

    @pytest.mark.unit
    def test_scope_index_is_declared_in_the_template(self):
        """The index the lookup names must be one ``UsersTable`` actually declares.

        This is the check that was missing. An index name is just a string: a
        wrong one raises only at runtime, against a real table, and the query is
        stubbed everywhere else. Reading the template here ties the two together
        so neither can move alone.
        """
        import index

        repo_root = Path(__file__).resolve().parents[4]
        template = (repo_root / "template.yaml").read_text()
        block = re.search(
            r"\n  UsersTable:\n(?P<body>(?:    .*\n|\n)+)", template
        )
        assert block, "UsersTable resource not found in template.yaml"
        body = block.group("body")

        declared = re.findall(r"- IndexName: (\S+)", body)
        assert index.USERS_TABLE_SCOPE_INDEX in declared, (
            f"the scope lookup queries {index.USERS_TABLE_SCOPE_INDEX!r} but "
            f"UsersTable declares {declared} — a query against an index the "
            f"table does not have raises ValidationException on every call"
        )
        # The key it conditions on must be that index's HASH key, and must be in
        # AttributeDefinitions — a GSI cannot be keyed on an undeclared attribute,
        # and an attribute no writer stores would return an empty page rather
        # than erroring, which is worse.
        attr_defs = re.findall(r"- AttributeName: (\S+)", body)
        assert index.USERS_TABLE_SCOPE_KEY in attr_defs, (
            f"{index.USERS_TABLE_SCOPE_KEY!r} is not an AttributeDefinition on "
            f"UsersTable (has {attr_defs})"
        )
        index_block = body.split(f"- IndexName: {index.USERS_TABLE_SCOPE_INDEX}", 1)[1]
        hash_key = re.search(
            r"- AttributeName: (\S+)\s*\n\s*KeyType: HASH", index_block
        )
        assert hash_key and hash_key.group(1) == index.USERS_TABLE_SCOPE_KEY, (
            f"{index.USERS_TABLE_SCOPE_INDEX} is not keyed on "
            f"{index.USERS_TABLE_SCOPE_KEY!r}"
        )

    @pytest.mark.unit
    def test_writer_stores_the_attribute_the_index_is_keyed_on(self):
        """Something must actually write the key attribute onto a user row.

        A GSI on an attribute nobody writes does not error — it returns an empty
        page, which this lookup reads as "unrestricted". That failure mode is
        silent, so it is pinned here rather than left to a live test.
        """
        import index

        repo_root = Path(__file__).resolve().parents[4]
        writer = (repo_root / "src/lambda/user_management/index.py").read_text()
        assert f'"{index.USERS_TABLE_SCOPE_KEY}": ' in writer, (
            f"user_management does not write a {index.USERS_TABLE_SCOPE_KEY!r} "
            f"attribute onto the user record, so "
            f"{index.USERS_TABLE_SCOPE_INDEX} would never match a row"
        )


class TestProcessorScopeFailsClosed:
    """AppSec: an *unevaluatable* scope must DENY, not mean "unrestricted".

    Returning ``None`` (unrestricted) when the lookup cannot be evaluated
    silently disables config-version RBAC for every caller as soon as the stack
    wiring, the IAM grant or the index name drifts — AUTH.T07, fail-open scope
    lookup. The pii-anonymizer feature API (``_caller_allowed_versions``) is the
    reference for this contract.

    The one path that is deliberately unrestricted is an explicit ``identity:
    None`` from a transport that verified no caller at all
    (``test_null_identity_stands_the_check_down``). Every other failure denies.
    """

    @pytest.mark.unit
    def test_unset_users_table_denies_instead_of_unrestricted(self):
        import index

        result, publishes, bedrock, _users = _run_scope_turn(
            index, {"identity": _VERIFIED_IDENTITY}, users_table_name=""
        )

        assert result == {"ok": False, "reason": "scope_unavailable"}
        bedrock.converse_stream.assert_not_called()
        err = [p for p in publishes if p.get("method") == "assistant_error"]
        assert err, f"expected an assistant_error, got {publishes}"
        assert err[0]["status"] == "ERROR"
        assert err[0]["isProcessing"] is False

    @pytest.mark.unit
    @pytest.mark.parametrize(
        "identity",
        [
            {"claims": {"cognito:groups": ["Viewer"]}},
            # Claims carrying every identifier EXCEPT an email, and a ``sub`` that
            # no pointer item records. This is the shape to hold the line on:
            # substituting a ``cognito:username`` or a ``username`` would query
            # EmailIndex with a value no user row carries — an empty page, which
            # reads as "unrestricted". And an unrecorded ``sub`` is not an answer
            # about this caller either: their row may simply predate the pointer
            # writer, and with no email there is no second key to try. Denying is
            # the only safe reading of both, so no fallback may be added.
            {
                "claims": {
                    "sub": "d47cb94a-1c2e-4f3a-9b8d-0e1f2a3b4c5d",
                    "cognito:username": "federated_d47cb94a",
                    "username": "federated_d47cb94a",
                },
                "username": "d47cb94a-1c2e-4f3a-9b8d-0e1f2a3b4c5d",
                "sub": "d47cb94a-1c2e-4f3a-9b8d-0e1f2a3b4c5d",
            },
            {"claims": {"email": ""}},
            {"claims": {}},
            # Present but empty. Distinct from `identity: None`, and must NOT
            # collapse into it: `if identity is None` broadened to `if not
            # identity` would stand the check down on this input.
            {},
        ],
        ids=["groups-only", "every-id-but-email", "empty-email", "no-claims", "empty"],
    )
    def test_identity_without_an_email_denies(self, identity):
        import index

        result, _publishes, bedrock, users_table = _run_scope_turn(
            index, {"identity": identity}
        )

        assert result == {"ok": False, "reason": "scope_unavailable"}
        bedrock.converse_stream.assert_not_called()
        # And no substituted identifier is ever put to the email-keyed index. The
        # ``sub``-carrying case does read the pointer key space — which is the key
        # space that indexes a ``sub`` — and still denies.
        users_table.query.assert_not_called()

    @pytest.mark.unit
    @pytest.mark.parametrize(
        "grant_source,expected",
        [
            ("IdpClaim", {"ok": False, "reason": "scope_denied"}),
            ("Api", {"ok": False, "reason": "scope_denied"}),
            ("Manual", {"ok": True, "turnId": "t-1"}),
        ],
    )
    def test_a_row_recording_another_accounts_sub(
        self, monkeypatch, grant_source, expected
    ):
        """Cognito does not make ``email`` unique, so the address can match a row
        another live account owns. Where an unscoped caller is denied, that row's
        scope is the other account's grant, and the turn is refused; under Manual it
        is a restriction and is applied, so an in-scope document is still allowed."""
        import index

        monkeypatch.setenv("TENANT_GRANT_SOURCE", grant_source)
        result, _publishes, bedrock, _users = _run_scope_turn(
            index,
            {
                "identity": {
                    "claims": {
                        "email": _VERIFIED_IDENTITY["claims"]["email"],
                        "sub": "sub-other-account",
                    }
                }
            },
            users_items=[
                {"allowedConfigVersions": ["secret-v1"], "cognitoSub": "sub-owner"}
            ],
        )
        assert result == expected

    @pytest.mark.unit
    def test_the_email_leg_chooses_the_row_recording_the_callers_sub(
        self, monkeypatch
    ):
        """An address can hold one row per account. The email leg reads them all and
        uses the caller's own, wherever it falls in the page."""
        import index

        monkeypatch.setenv("TENANT_GRANT_SOURCE", "IdpClaim")
        result, _publishes, _bedrock, _users = _run_scope_turn(
            index,
            {
                "identity": {
                    "claims": {
                        "email": _VERIFIED_IDENTITY["claims"]["email"],
                        "sub": "sub-own-account",
                    }
                }
            },
            users_items=[
                {"allowedConfigVersions": ["other-v2"], "cognitoSub": "sub-other"},
                {"allowedConfigVersions": ["secret-v1"], "cognitoSub": "sub-own-account"},
            ],
        )
        assert result == {"ok": True, "turnId": "t-1"}

    @pytest.mark.unit
    def test_a_diverged_email_still_resolves_the_scope_through_the_sub(self):
        """The residual this join exists to close.

        The caller's ``email`` claim no longer matches the address on their row —
        an IdP remapped it, they changed it, or it differs only in case. The email
        query therefore finds nothing, which on its own means "unrestricted" and
        silently lifts the restriction. The ``sub`` pointer finds the row anyway, so
        the out-of-scope document is still refused.
        """
        import index

        sub = "d47cb94a-1c2e-4f3a-9b8d-0e1f2a3b4c5d"
        result, _publishes, bedrock, users_table = _run_scope_turn(
            index,
            {"identity": {"claims": {"email": "Renamed.User@example.com", "sub": sub}}},
            # The email query matches nothing, exactly as it would in production.
            users_items=[],
            users_store={
                f"SUB#{sub}": {"userId": "u-1", "cognitoSub": sub},
                "USER#u-1": {
                    "userId": "u-1",
                    "email": "scoped.user@example.com",
                    "allowedConfigVersions": ["tenant-a"],
                },
            },
        )

        assert result == {"ok": False, "reason": "scope_denied"}
        bedrock.converse_stream.assert_not_called()
        # Resolved on the sub alone: the email leg is never reached.
        users_table.query.assert_not_called()

    @pytest.mark.unit
    def test_a_stale_pointer_at_an_unscoped_row_does_not_widen_the_scope(self):
        """The pointer leg is read first, so it must not be able to say 'unrestricted'.

        The writer only creates a pointer for a row carrying a restriction, because
        this leg decides the answer. One at an unscoped row means the invariant is
        broken — a pointer whose `delete_item` failed and was only logged, or a
        superseded one left behind when a row's recorded sub changed — and believing
        it would pin "unrestricted" ahead of the scoped row the email join finds, on
        an out-of-scope document. It is treated as stale instead.

        All four readers of the pointer must agree on this, or the claim that
        resolving through a pointer can only tighten is not true of the deployment
        even though it is true of `idp_common.config_scope`.
        """
        import index

        sub = "d47cb94a-1c2e-4f3a-9b8d-0e1f2a3b4c5d"
        result, _publishes, bedrock, users_table = _run_scope_turn(
            index,
            {"identity": {"claims": {"email": "alice.new@example.com", "sub": sub}}},
            # The email join finds a SCOPED row; the pointer finds an unscoped one.
            users_items=[{"allowedConfigVersions": ["tenant-a"]}],
            users_store={
                f"SUB#{sub}": {"userId": "u-1", "cognitoSub": sub},
                "USER#u-1": {"userId": "u-1", "email": "alice.old@example.com"},
            },
        )

        assert result == {"ok": False, "reason": "scope_denied"}
        bedrock.converse_stream.assert_not_called()
        # And it got there by falling through to the email leg, not by guessing.
        users_table.query.assert_called_once()

    @pytest.mark.unit
    @pytest.mark.parametrize(
        "unscoped",
        [
            {"userId": "u-1"},
            {"userId": "u-1", "allowedConfigVersions": []},
            # The shapes only `normalize_scope` calls unscoped. Testing raw truthiness
            # instead keeps these rows and returns them — and `scope_allows` then
            # normalizes the result to empty and reads it as *unrestricted*, which is
            # the same fail-open direction as believing the pointer outright. All five
            # readers of the pointer must agree on what "unscoped" means, not only on
            # the existence of a guard.
            {"userId": "u-1", "allowedConfigVersions": [""]},
            {"userId": "u-1", "allowedConfigVersions": ["  "]},
            {"userId": "u-1", "allowedConfigVersions": ""},
        ],
        ids=["absent", "empty-list", "blank-entry", "whitespace-entry", "empty-string"],
    )
    def test_the_stale_pointer_guard_agrees_with_normalize_scope(self, unscoped):
        import index

        sub = "d47cb94a-1c2e-4f3a-9b8d-0e1f2a3b4c5d"
        result, _publishes, bedrock, _users = _run_scope_turn(
            index,
            {"identity": {"claims": {"email": "alice.new@example.com", "sub": sub}}},
            users_items=[{"allowedConfigVersions": ["tenant-a"]}],
            users_store={
                f"SUB#{sub}": {"userId": "u-1", "cognitoSub": sub},
                "USER#u-1": unscoped,
            },
        )

        assert result == {"ok": False, "reason": "scope_denied"}
        bedrock.converse_stream.assert_not_called()

    @pytest.mark.unit
    def test_a_row_with_no_pointer_is_still_found_by_email(self):
        """The transition case: every row predates the pointer writer.

        A deployment upgrading to this code has no pointer items until its writer
        or back-fill runs. The email join must keep resolving those rows unchanged,
        or the upgrade silently lifts every scope it is meant to enforce.
        """
        import index

        result, _publishes, bedrock, users_table = _run_scope_turn(
            index,
            {
                "identity": {
                    "claims": {
                        "email": "scoped.user@example.com",
                        "sub": "d47cb94a-1c2e-4f3a-9b8d-0e1f2a3b4c5d",
                    }
                }
            },
            users_items=[{"allowedConfigVersions": ["tenant-a"]}],
            users_store={},
        )

        assert result == {"ok": False, "reason": "scope_denied"}
        bedrock.converse_stream.assert_not_called()
        users_table.query.assert_called_once()

    @pytest.mark.unit
    def test_a_pointer_read_failure_denies(self):
        """A failure on the new key space denies, like one on the old one.

        The ``sub`` leg is a second place the lookup can fail — a throttle, a
        permissions boundary allowing Query and not GetItem — and "cannot read"
        must not fall through to the email leg and then to "unrestricted".
        """
        import index

        result, _publishes, bedrock, _users = _run_scope_turn(
            index,
            {
                "identity": {
                    "claims": {
                        "email": "scoped.user@example.com",
                        "sub": "d47cb94a-1c2e-4f3a-9b8d-0e1f2a3b4c5d",
                    }
                }
            },
            users_items=[],
            users_get_item_error=Exception("AccessDeniedException: dynamodb:GetItem"),
        )

        assert result == {"ok": False, "reason": "scope_unavailable"}
        bedrock.converse_stream.assert_not_called()

    @pytest.mark.unit
    def test_caller_email_reads_only_the_email_claim(self):
        """Guard the absence of a fallback directly, at the resolution point.

        The parametrized handler cases above prove the outcome; this names the
        rule, so a diff that reintroduces ``or claims["sub"]`` fails against the
        rule rather than only against one of its consequences.
        """
        import index

        assert index._caller_email({"claims": {"email": "a@example.com"}}) == (
            "a@example.com"
        )
        assert (
            index._caller_email(
                {
                    "claims": {"sub": "a-uuid", "cognito:username": "a-name"},
                    "username": "another-name",
                    "sub": "a-uuid",
                }
            )
            == ""
        )

    @pytest.mark.unit
    def test_absent_identity_key_denies(self):
        """An event that says nothing about the caller is a wiring regression.

        It is NOT the same as a transport reporting that it verified nobody, and
        must not be read as one — otherwise dropping the field from either
        producer would silently switch the control off.
        """
        import index

        result, _publishes, bedrock, users_table = _run_scope_turn(index, {})

        assert result == {"ok": False, "reason": "scope_unavailable"}
        bedrock.converse_stream.assert_not_called()
        users_table.query.assert_not_called()

    @pytest.mark.unit
    @pytest.mark.parametrize(
        "identity", ["not-a-dict", ["also", "wrong"], 7], ids=["str", "list", "int"]
    )
    def test_unusable_identity_type_denies(self, identity):
        """An identity of the wrong type is unreadable, not permission to proceed.

        The producer side is held to the same rule
        (`test_forwarded_identity_denies_on_a_non_dict_identity`), so neither end
        can start treating a broken identity as the stand-down marker.
        """
        import index

        result, _publishes, bedrock, users_table = _run_scope_turn(
            index, {"identity": identity}
        )

        assert result == {"ok": False, "reason": "scope_unavailable"}
        bedrock.converse_stream.assert_not_called()
        users_table.query.assert_not_called()

    @pytest.mark.unit
    @pytest.mark.parametrize(
        "error",
        [
            ClientError(
                {"Error": {"Code": "ValidationException", "Message": "bad index"}},
                "Query",
            ),
            ClientError(
                {"Error": {"Code": "AccessDeniedException", "Message": "no grant"}},
                "Query",
            ),
            ClientError(
                {
                    "Error": {
                        "Code": "ProvisionedThroughputExceededException",
                        "Message": "throttled",
                    }
                },
                "Query",
            ),
            RuntimeError("anything else"),
        ],
        ids=["validation", "access-denied", "throttled", "unexpected"],
    )
    def test_any_dynamodb_failure_denies(self, error):
        """No lookup failure may be read as "unrestricted" — that was the defect.

        Parametrized over the shapes that actually occur (a wrong index name, a
        missing IAM grant, throttling) plus an unexpected exception, because a
        single case would let a narrowed ``except`` reintroduce the fail-open for
        the others.
        """
        import index

        result, publishes, bedrock, _users = _run_scope_turn(
            index, {"identity": _VERIFIED_IDENTITY}, users_query_error=error
        )

        assert result == {"ok": False, "reason": "scope_unavailable"}
        bedrock.converse_stream.assert_not_called()
        assert any(p.get("method") == "assistant_error" for p in publishes)

    @pytest.mark.unit
    def test_null_identity_stands_the_check_down(self, caplog):
        """The one unrestricted-on-no-identity path, and it must be loud.

        A transport that verified no caller identity says so with an explicit
        null. There is no principal to resolve a scope for, so the turn proceeds
        — but never silently, and without pretending to have consulted the table.
        """
        import index

        with caplog.at_level("WARNING"):
            result, _publishes, bedrock, users_table = _run_scope_turn(
                index, {"identity": None}
            )

        assert result == {"ok": True, "turnId": "t-1"}
        assert bedrock.converse_stream.call_count == 1
        users_table.query.assert_not_called()
        warnings = [
            r.getMessage()
            for r in caplog.records
            if r.levelname == "WARNING" and "scope NOT enforced" in r.getMessage()
        ]
        assert warnings, f"the stand-down must be logged; got {caplog.records}"
        assert "direct IAM invocation" in warnings[0]

    @pytest.mark.unit
    def test_lookup_helper_raises_rather_than_returning_none(self):
        """Guard the helper's contract directly, not just the handler branch."""
        import index

        with patch.dict(os.environ, {"USERS_TABLE_NAME": ""}):
            with pytest.raises(index.ScopeLookupError):
                index._get_user_allowed_config_versions("someone@example.com")

        with patch.dict(os.environ, {"USERS_TABLE_NAME": "users-table"}):
            with pytest.raises(index.ScopeLookupError):
                index._get_user_allowed_config_versions("")

    @pytest.mark.unit
    def test_absent_scope_row_is_still_unrestricted(self):
        """Scoping is opt-in: a user with no UsersTable row is NOT denied.

        The fail-closed contract must not turn "this user has no restriction"
        into a denial, or it locks out every ordinary user.
        """
        import index

        tracking_table = MagicMock()
        dyn_resource = _dynamodb_resource(_answer_document_rows_only(tracking_table), users_items=[])

        with patch.object(index, "_dynamodb", dyn_resource):
            assert (
                index._get_user_allowed_config_versions("nobody@example.com") is None
            )

    @pytest.mark.unit
    def test_scope_row_returns_allowed_versions(self):
        import index

        tracking_table = MagicMock()
        dyn_resource = _dynamodb_resource(
            tracking_table,
            users_items=[{"allowedConfigVersions": ["lending", "uc?-prod"]}],
        )

        with patch.object(index, "_dynamodb", dyn_resource):
            assert index._get_user_allowed_config_versions("a@example.com") == [
                "lending",
                "uc?-prod",
            ]

    @pytest.mark.unit
    def test_lookup_has_no_unrestricted_on_failure_path(self):
        """Source guard: the lookup's ``except`` must raise, never return None.

        ⚠️ This is documentation with an assertion attached, **not** the control
        that stops the fail-open coming back. It reads one function's exception
        handlers, so it is defeated by any rewrite that moves the swallow
        elsewhere — a ``contextlib.suppress``, a raising decoy handler beside a
        returning one, or lifting the query into a helper. Both of those were
        demonstrated against it. ``test_any_dynamodb_failure_denies`` is the real
        control, because it asserts the outcome regardless of how the code is
        shaped; this one exists to state the rule in the place a future diff will
        be read.
        """
        import ast
        import inspect
        import textwrap

        import index

        src = textwrap.dedent(
            inspect.getsource(index._get_user_allowed_config_versions)
        )
        handlers = [
            node
            for node in ast.walk(ast.parse(src))
            if isinstance(node, ast.ExceptHandler)
        ]
        assert handlers, "expected the lookup to handle the query's failures"
        for handler in handlers:
            returns = [
                node for node in ast.walk(handler) if isinstance(node, ast.Return)
            ]
            assert not returns, (
                "the scope lookup's failure path must raise ScopeLookupError, not "
                "return (every caller reads a None return as 'unrestricted')"
            )
            raises = [
                node.exc
                for node in ast.walk(handler)
                if isinstance(node, ast.Raise) and node.exc is not None
            ]
            assert any(
                getattr(getattr(exc, "func", None), "id", None) == "ScopeLookupError"
                for exc in raises
            ), "the lookup's except clause must raise ScopeLookupError"


class TestProcessorValidation:
    @pytest.mark.unit
    def test_missing_prompt_publishes_error(self):
        import index

        publishes: list[dict] = []
        _install_capture_sink(index, publishes)

        result = index.handler(
            {
                "sessionId": "s-1",
                "turnId": "t-1",
                "prompt": "",  # missing
                "s3Uri": "uploads/x.pdf",
            },
            None,
        )

        assert result == {"ok": False, "reason": "invalid_event"}
        assert publishes and publishes[0]["method"] == "assistant_error"


_DOC_KEY = "uploads/cached.pdf"
_FULLTEXT_KEY = f"{_DOC_KEY}/summary/fulltext.txt"


class TestProcessorFullTextCache:
    """A chat turn cannot empty, truncate or overwrite the per-document text cache.

    S3 is moto's, so the conditional puts (``IfNoneMatch`` / ``IfMatch``) are
    evaluated by moto's implementation of them rather than by a stub written for
    this test. The tracking row is a double, like the rest of this module.
    """

    @staticmethod
    def _page(page_id: int) -> dict:
        return {
            "Id": page_id,
            "TextUri": f"s3://output-bucket/{_DOC_KEY}/pages/{page_id}/result.txt",
        }

    def _turn(
        self,
        s3,
        document: dict,
        before_put=None,
        row_on_reread: dict | None = None,
        messages_table=None,
    ):
        """Run one turn against ``document`` and return ``(result, bedrock, publishes)``.

        ``before_put`` runs just before the processor's first ``put_object``, to
        model a write that lands between the turn's read of the cache and its own.
        ``row_on_reread`` replaces the tracking row from its second read on, to model
        a new run starting while the turn assembles the text. ``messages_table``
        runs the turn as the REST (poll) path does: no emission sink, and the reply
        persisted to that ChatMessages table double.
        """
        import index

        def _row(fields: dict) -> dict:
            return {
                "Item": {
                    "PK": f"doc#{_DOC_KEY}",
                    "SK": "none",
                    "ConfigVersion": "default",
                }
                | fields
            }

        tracking_table = MagicMock()
        rows = [_row(document)]
        if row_on_reread is not None:
            rows.append(_row(row_on_reread))
        tracking_table.get_item.side_effect = lambda Key, **_kwargs: (
            {}
            if str(Key.get("PK", "")).startswith("testrun#")
            else (rows.pop(0) if len(rows) > 1 else rows[0])
        )
        bedrock = MagicMock()
        bedrock.converse_stream.return_value = {
            "stream": iter(_make_stream_events(["answer"]))
        }
        publishes: list[dict] = []
        if messages_table is None:
            _install_capture_sink(index, publishes)
        else:
            index.set_sink(None)
        dyn_resource = _dynamodb_resource(_answer_document_rows_only(tracking_table), users_items=[])
        if messages_table is not None:
            by_name = dyn_resource.Table.side_effect
            dyn_resource.Table.side_effect = lambda name: (
                messages_table if name == "chat-messages" else by_name(name)
            )

        real_put = s3.put_object
        pending = [before_put] if before_put is not None else []

        def _put(**kwargs):
            if pending:
                pending.pop()()
            return real_put(**kwargs)

        with (
            patch.object(s3, "put_object", side_effect=_put),
            patch.object(index, "_s3", s3),
            patch.object(index, "_dynamodb", dyn_resource),
            patch.object(
                index,
                "_CHAT_MESSAGES_TABLE",
                "chat-messages" if messages_table is not None else "",
            ),
            patch.object(index, "_get_bedrock_runtime", return_value=bedrock),
            patch.object(
                index,
                "_resolve_chat_settings",
                return_value={
                    "model_id": "us.amazon.nova-lite-v1:0",
                    "system_prompt": "sys",
                    "temperature": 0.0,
                    "max_tokens": 128,
                    "reasoning_effort": None,
                },
            ),
        ):
            result = index.handler(
                {
                    "sessionId": "s-1",
                    "turnId": "t-1",
                    "prompt": "what is this?",
                    "s3Uri": _DOC_KEY,
                    "modelId": "",
                    "identity": _VERIFIED_IDENTITY,
                },
                None,
            )
        return result, bedrock, publishes

    @staticmethod
    def _cache(s3) -> bytes | None:
        try:
            return s3.get_object(Bucket="output-bucket", Key=_FULLTEXT_KEY)[
                "Body"
            ].read()
        except ClientError:
            return None

    @staticmethod
    def _sent_text(bedrock) -> str:
        messages = bedrock.converse_stream.call_args.kwargs["messages"]
        return messages[-1]["content"][0]["text"]

    @pytest.fixture
    def s3(self):
        import boto3
        from moto import mock_aws

        with mock_aws():
            client = boto3.client("s3", region_name="us-east-1")
            client.create_bucket(Bucket="output-bucket")
            for page_id, text in ((1, "PAGE ONE"), (2, "PAGE TWO")):
                client.put_object(
                    Bucket="output-bucket",
                    Key=f"{_DOC_KEY}/pages/{page_id}/result.txt",
                    Body=text.encode(),
                )
            yield client

    @pytest.mark.unit
    def test_a_turn_before_any_page_text_writes_no_cache_and_skips_the_model(self, s3):
        result, bedrock, publishes = self._turn(
            s3, {"ObjectStatus": "QUEUED", "Pages": []}
        )

        assert result == {"ok": False, "reason": "text_unavailable"}
        assert self._cache(s3) is None
        bedrock.converse_stream.assert_not_called()
        assert publishes[-1]["method"] == "assistant_error"
        assert "not available yet" in publishes[-1]["content"]

    @pytest.mark.unit
    def test_a_finished_document_with_no_readable_text_says_so(self, s3):
        s3.delete_object(Bucket="output-bucket", Key=f"{_DOC_KEY}/pages/1/result.txt")

        result, bedrock, publishes = self._turn(
            s3, {"ObjectStatus": "COMPLETED", "Pages": [self._page(1)]}
        )

        assert result == {"ok": False, "reason": "text_unavailable"}
        bedrock.converse_stream.assert_not_called()
        assert self._cache(s3) is None
        assert "No text could be read" in publishes[-1]["content"]

    @pytest.mark.unit
    @pytest.mark.parametrize("status", ["QUARANTINED", "FAILED", "ABORTED"])
    def test_a_terminal_document_with_no_text_is_not_told_to_wait(self, s3, status):
        result, _, publishes = self._turn(s3, {"ObjectStatus": status, "Pages": []})

        assert result == {"ok": False, "reason": "text_unavailable"}
        assert "No text could be read" in publishes[-1]["content"]
        assert "not available yet" not in publishes[-1]["content"]

    @staticmethod
    def _queued(offset_hours: int) -> str:
        from datetime import datetime, timedelta, timezone

        return (datetime.now(timezone.utc) + timedelta(hours=offset_hours)).isoformat()

    @pytest.mark.unit
    def test_a_cache_from_a_previous_run_is_rebuilt_once_finished(self, s3):
        # The cache was written, then the key was re-uploaded: the new run's
        # QueuedTime is later than the cached object.
        s3.put_object(Bucket="output-bucket", Key=_FULLTEXT_KEY, Body=b"OLD UPLOAD")

        result, bedrock, _ = self._turn(
            s3,
            {
                "ObjectStatus": "COMPLETED",
                "QueuedTime": self._queued(+1),
                "Pages": [self._page(1), self._page(2)],
            },
        )

        assert result["ok"] is True
        assert "PAGE ONE" in self._sent_text(bedrock)
        assert "OLD UPLOAD" not in self._sent_text(bedrock)
        cached = self._cache(s3)
        assert cached is not None and b"PAGE ONE" in cached

    @pytest.mark.unit
    def test_a_cache_from_a_previous_run_is_ignored_but_kept_while_running(self, s3):
        s3.put_object(Bucket="output-bucket", Key=_FULLTEXT_KEY, Body=b"OLD UPLOAD")

        result, bedrock, _ = self._turn(
            s3,
            {
                "ObjectStatus": "RUNNING",
                "QueuedTime": self._queued(+1),
                "Pages": [self._page(1), self._page(2)],
            },
        )

        assert result["ok"] is True
        assert "OLD UPLOAD" not in self._sent_text(bedrock)
        assert self._cache(s3) == b"OLD UPLOAD"

    @pytest.mark.unit
    def test_a_previous_uploads_cache_is_not_answered_from_before_new_text(self, s3):
        # Re-upload under the same key: the purge removed pages/ but not the
        # previous document's cache, and the new run has no page text yet.
        s3.put_object(Bucket="output-bucket", Key=_FULLTEXT_KEY, Body=b"OLD UPLOAD")

        result, bedrock, publishes = self._turn(
            s3, {"ObjectStatus": "QUEUED", "QueuedTime": self._queued(+1), "Pages": []}
        )

        assert result == {"ok": False, "reason": "text_unavailable"}
        bedrock.converse_stream.assert_not_called()
        assert "not available yet" in publishes[-1]["content"]
        assert self._cache(s3) == b"OLD UPLOAD"

    @pytest.mark.unit
    def test_a_cache_deleted_before_the_replacing_write_is_created(self, s3):
        s3.put_object(Bucket="output-bucket", Key=_FULLTEXT_KEY, Body=b"")

        def _deleted():
            s3.delete_object(Bucket="output-bucket", Key=_FULLTEXT_KEY)

        result, _, _ = self._turn(
            s3,
            {"ObjectStatus": "COMPLETED", "Pages": [self._page(1), self._page(2)]},
            before_put=_deleted,
        )

        assert result["ok"] is True
        cached = self._cache(s3)
        assert cached is not None and b"PAGE ONE" in cached

    @staticmethod
    def _summarization_copy(*page_texts: str) -> bytes:
        """A cache body in the shape ``SummarizationService._get_all_text`` writes."""
        return "".join(
            f"<page-number>{n}</page-number>\n{text}\n\n"
            for n, text in enumerate(page_texts, start=1)
        ).encode()

    @pytest.mark.unit
    def test_a_cache_written_for_the_current_run_is_used(self, s3):
        s3.put_object(
            Bucket="output-bucket",
            Key=_FULLTEXT_KEY,
            Body=self._summarization_copy("SUMMARY ONE", "SUMMARY TWO"),
        )

        _, bedrock, _ = self._turn(
            s3,
            {
                "ObjectStatus": "COMPLETED",
                "QueuedTime": self._queued(-1),
                "Pages": [self._page(1), self._page(2)],
            },
        )

        assert "SUMMARY TWO" in self._sent_text(bedrock)
        assert "PAGE ONE" not in self._sent_text(bedrock)

    @pytest.mark.unit
    def test_a_cache_missing_a_page_is_rebuilt(self, s3):
        # A page read failed when this copy was written: it holds one of two pages.
        s3.put_object(
            Bucket="output-bucket",
            Key=_FULLTEXT_KEY,
            Body=self._summarization_copy("SUMMARY ONE"),
        )

        _, bedrock, _ = self._turn(
            s3,
            {
                "ObjectStatus": "COMPLETED",
                "QueuedTime": self._queued(-1),
                "Pages": [self._page(1), self._page(2)],
            },
        )

        assert "PAGE TWO" in self._sent_text(bedrock)
        cached = self._cache(s3)
        assert cached is not None and b"PAGE TWO" in cached

    @pytest.mark.unit
    def test_a_cache_from_before_a_later_step_rerun_is_rebuilt(self, s3):
        # A page-text edit reruns from a later step: QueuedTime keeps its old
        # value, and only WorkflowStartTime moves past the cached object.
        s3.put_object(Bucket="output-bucket", Key=_FULLTEXT_KEY, Body=b"BEFORE EDIT")

        result, bedrock, _ = self._turn(
            s3,
            {
                "ObjectStatus": "COMPLETED",
                "QueuedTime": self._queued(-2),
                "WorkflowStartTime": self._queued(+1),
                "Pages": [self._page(1), self._page(2)],
            },
        )

        assert result["ok"] is True
        assert "BEFORE EDIT" not in self._sent_text(bedrock)
        cached = self._cache(s3)
        assert cached is not None and b"PAGE ONE" in cached

    @pytest.mark.unit
    def test_text_read_before_a_later_step_rerun_started_is_not_cached(self, s3):
        queued = self._queued(-2)
        result, _, _ = self._turn(
            s3,
            {
                "ObjectStatus": "COMPLETED",
                "QueuedTime": queued,
                "WorkflowStartTime": self._queued(-1),
                "Pages": [self._page(1), self._page(2)],
            },
            row_on_reread={
                "ObjectStatus": "COMPLETED",
                "QueuedTime": queued,
                "WorkflowStartTime": self._queued(0),
                "Pages": [self._page(1), self._page(2)],
            },
        )

        assert result["ok"] is True
        assert self._cache(s3) is None

    @pytest.mark.unit
    def test_text_read_before_a_new_run_started_is_not_cached(self, s3):
        # The turn reads a COMPLETED row; by the time it is about to write, a
        # reprocess has purged the output and re-queued the document.
        result, bedrock, _ = self._turn(
            s3,
            {
                "ObjectStatus": "COMPLETED",
                "QueuedTime": self._queued(-1),
                "Pages": [self._page(1), self._page(2)],
            },
            row_on_reread={
                "ObjectStatus": "QUEUED",
                "QueuedTime": self._queued(0),
                "Pages": [],
            },
        )

        assert result["ok"] is True
        assert "PAGE ONE" in self._sent_text(bedrock)
        assert self._cache(s3) is None

    @pytest.mark.unit
    def test_the_rest_path_persists_the_no_text_reply(self, s3):
        """The REST route installs no sink, so the stored row is the whole reply."""
        messages = MagicMock()

        result, bedrock, publishes = self._turn(
            s3, {"ObjectStatus": "QUEUED", "Pages": []}, messages_table=messages
        )

        assert result == {"ok": False, "reason": "text_unavailable"}
        bedrock.converse_stream.assert_not_called()
        assert publishes == []
        stored = [c.kwargs["Item"] for c in messages.put_item.call_args_list]
        assert [item["role"] for item in stored] == ["user", "assistant"]
        assert stored[0]["PK"] == stored[1]["PK"] == "s-1"
        assert "not available yet" in stored[1]["content"]
        assert self._cache(s3) is None

    @pytest.mark.unit
    def test_the_finished_statuses_are_the_document_services(self):
        """``_FINISHED_OBJECT_STATUSES`` against idp_common's own terminal map.

        Read from the source with ``ast`` because this suite stubs ``idp_common``
        (``tests/conftest.py``), so the authority cannot be imported here.
        """
        import ast

        import index

        lib = Path(__file__).resolve().parents[4] / "lib/idp_common_pkg/idp_common"
        status_values = {}
        for node in ast.walk(ast.parse((lib / "models.py").read_text())):
            if isinstance(node, ast.ClassDef) and node.name == "Status":
                for stmt in node.body:
                    if isinstance(stmt, ast.Assign) and isinstance(
                        stmt.value, ast.Constant
                    ):
                        status_values[stmt.targets[0].id] = stmt.value.value
        terminal = None
        service = (lib / "dynamodb/service.py").read_text()
        for node in ast.walk(ast.parse(service)):
            if (
                isinstance(node, ast.Assign)
                and getattr(node.targets[0], "id", None) == "_TERMINAL_WORKFLOW_STATUS"
            ):
                terminal = {status_values[key.attr] for key in node.value.keys}
        assert terminal, (
            "found no `_TERMINAL_WORKFLOW_STATUS = {Status.X: ...}` dict literal in "
            "idp_common/dynamodb/service.py: if its definition changed shape, "
            "update this parser"
        )
        assert set(index._FINISHED_OBJECT_STATUSES) == terminal

    @pytest.mark.unit
    def test_a_cache_write_that_fails_client_side_does_not_fail_the_turn(self, s3):
        from botocore.exceptions import EndpointConnectionError

        def _connection_drops():
            raise EndpointConnectionError(endpoint_url="https://s3.example")

        result, bedrock, publishes = self._turn(
            s3,
            {"ObjectStatus": "COMPLETED", "Pages": [self._page(1), self._page(2)]},
            before_put=_connection_drops,
        )

        assert result == {"ok": True, "turnId": "t-1"}
        assert publishes[-1]["method"] == "assistant_final"
        assert "PAGE ONE" in self._sent_text(bedrock)
        assert self._cache(s3) is None

    @pytest.mark.unit
    def test_a_turn_while_the_run_is_in_flight_answers_but_writes_no_cache(self, s3):
        result, bedrock, _ = self._turn(
            s3, {"ObjectStatus": "RUNNING", "Pages": [self._page(1), self._page(2)]}
        )

        assert result["ok"] is True
        assert "PAGE ONE" in self._sent_text(bedrock)
        assert self._cache(s3) is None

    @pytest.mark.unit
    def test_a_finished_document_missing_a_pages_text_is_not_cached(self, s3):
        s3.delete_object(Bucket="output-bucket", Key=f"{_DOC_KEY}/pages/2/result.txt")

        result, bedrock, _ = self._turn(
            s3, {"ObjectStatus": "COMPLETED", "Pages": [self._page(1), self._page(2)]}
        )

        assert result["ok"] is True
        assert "PAGE ONE" in self._sent_text(bedrock)
        assert self._cache(s3) is None

    @pytest.mark.unit
    def test_a_finished_page_without_text_is_cached_once_and_reused(self, s3):
        # On a COMPLETED document a page with no TextUri has no text; it must not
        # make every later turn re-read every page.
        document = {"ObjectStatus": "COMPLETED", "Pages": [self._page(1), {"Id": 2}]}

        result, _, _ = self._turn(s3, document)
        assert result["ok"] is True
        cached = self._cache(s3)
        assert cached is not None and b"PAGE ONE" in cached

        s3.put_object(
            Bucket="output-bucket",
            Key=f"{_DOC_KEY}/pages/1/result.txt",
            Body=b"CHANGED",
        )
        _, bedrock, publishes = self._turn(s3, document)
        assert "PAGE ONE" in self._sent_text(bedrock)
        assert "CHANGED" not in self._sent_text(bedrock)
        # The second turn answered from the cache without assembling the pages.
        assert not [
            p for p in publishes if p["content"].startswith("Loading document text")
        ]

    @pytest.mark.unit
    def test_a_short_copy_is_kept_while_the_missing_page_stays_unreadable(self, s3):
        s3.put_object(
            Bucket="output-bucket",
            Key=_FULLTEXT_KEY,
            Body=self._summarization_copy("SUMMARY ONE"),
        )
        s3.delete_object(Bucket="output-bucket", Key=f"{_DOC_KEY}/pages/2/result.txt")

        result, bedrock, _ = self._turn(
            s3, {"ObjectStatus": "COMPLETED", "Pages": [self._page(1), self._page(2)]}
        )

        assert result["ok"] is True
        assert "SUMMARY ONE" in self._sent_text(bedrock)
        assert self._cache(s3) == self._summarization_copy("SUMMARY ONE")

    @pytest.mark.unit
    def test_a_finished_document_is_cached_once_with_every_page(self, s3):
        document = {
            "ObjectStatus": "COMPLETED",
            "Pages": [self._page(1), self._page(2)],
        }

        self._turn(s3, document)
        cached = self._cache(s3)
        assert cached is not None
        assert b"PAGE ONE" in cached and b"PAGE TWO" in cached

        # The second turn reads the cache: changing a page's text does not
        # reach the model, which is what being built once means.
        s3.put_object(
            Bucket="output-bucket",
            Key=f"{_DOC_KEY}/pages/1/result.txt",
            Body=b"CHANGED",
        )
        _, bedrock, _ = self._turn(s3, document)
        assert "PAGE ONE" in self._sent_text(bedrock)
        assert "CHANGED" not in self._sent_text(bedrock)

    @pytest.mark.unit
    def test_an_empty_cache_is_ignored_and_replaced_with_the_page_text(self, s3):
        s3.put_object(Bucket="output-bucket", Key=_FULLTEXT_KEY, Body=b"")

        result, bedrock, _ = self._turn(
            s3, {"ObjectStatus": "COMPLETED", "Pages": [self._page(1), self._page(2)]}
        )

        assert result["ok"] is True
        assert "PAGE TWO" in self._sent_text(bedrock)
        cached = self._cache(s3)
        assert cached is not None and b"PAGE TWO" in cached

    @pytest.mark.unit
    def test_an_empty_cache_on_an_unfinished_document_is_left_alone(self, s3):
        s3.put_object(Bucket="output-bucket", Key=_FULLTEXT_KEY, Body=b"")

        result, bedrock, _ = self._turn(s3, {"ObjectStatus": "QUEUED", "Pages": []})

        assert result == {"ok": False, "reason": "text_unavailable"}
        bedrock.converse_stream.assert_not_called()
        assert self._cache(s3) == b""

    @pytest.mark.unit
    def test_a_cache_written_during_the_turn_is_not_overwritten(self, s3):
        def _summarization_writes():
            s3.put_object(
                Bucket="output-bucket", Key=_FULLTEXT_KEY, Body=b"SUMMARY TEXT"
            )

        result, _, _ = self._turn(
            s3,
            {"ObjectStatus": "COMPLETED", "Pages": [self._page(1), self._page(2)]},
            before_put=_summarization_writes,
        )

        assert result["ok"] is True
        assert self._cache(s3) == b"SUMMARY TEXT"

    @pytest.mark.unit
    def test_an_empty_cache_rewritten_during_the_turn_is_not_overwritten(self, s3):
        s3.put_object(Bucket="output-bucket", Key=_FULLTEXT_KEY, Body=b"")

        def _summarization_writes():
            s3.put_object(
                Bucket="output-bucket", Key=_FULLTEXT_KEY, Body=b"SUMMARY TEXT"
            )

        result, _, _ = self._turn(
            s3,
            {"ObjectStatus": "COMPLETED", "Pages": [self._page(1), self._page(2)]},
            before_put=_summarization_writes,
        )

        assert result["ok"] is True
        assert self._cache(s3) == b"SUMMARY TEXT"


class TestProcessorModelIdSuffixes:
    """Verify the processor's model-ID-suffix handling for Bedrock Converse:

      * ``:1m``        → strip suffix, add ``additionalModelRequestFields.anthropic_beta``
      * ``:priority``  → strip suffix, pass ``performanceConfig={"latency": "priority"}``
      * ``:flex``      → strip suffix, pass ``performanceConfig={"latency": "flex"}``
      * Any combination of the above

    These must match idp_common.bedrock.client.BedrockClient behavior so the
    Chat-with-Document feature supports the same model ID forms used
    elsewhere in the pipeline.
    """

    def _invoke_with_model(
        self, model_id: str, reasoning_effort: str | None = None
    ) -> dict:
        """Run the processor end-to-end with the given model ID and return the
        kwargs that Bedrock ``converse_stream`` was called with.
        """
        import index

        tracking_table = MagicMock()
        tracking_table.get_item.return_value = {
            "Item": {
                "PK": "doc#uploads/x.pdf",
                "SK": "none",
                "ConfigVersion": "default",
                "Pages": [
                    {"Id": 1, "TextUri": "s3://output-bucket/uploads/x.pdf/pages/1.txt"},
                ],
            }
        }
        dyn_resource = _dynamodb_resource(_answer_document_rows_only(tracking_table))

        s3 = MagicMock()
        s3.get_object.return_value = {
            "Body": MagicMock(read=MagicMock(return_value=_CACHED_ONE_PAGE)),
        }

        bedrock = MagicMock()
        bedrock.converse_stream.return_value = {
            "stream": iter(_make_stream_events(["ok"]))
        }

        _install_capture_sink(index, [])

        with (
            patch.object(index, "_s3", s3),
            patch.object(index, "_dynamodb", dyn_resource),
            patch.object(index, "_get_bedrock_runtime", return_value=bedrock),
            patch.object(
                index, "_resolve_chat_settings",
                return_value={
                    "model_id": model_id,
                    "system_prompt": "sys",
                    "temperature": 0.0,
                    "max_tokens": 128,
                    "reasoning_effort": reasoning_effort,
                },
            ),
            patch.object(index, "STREAM_FLUSH_INTERVAL_S", 0.0),
            patch.object(index, "STREAM_FLUSH_CHAR_THRESHOLD", 1),
        ):
            result = index.handler(
                {
                    "sessionId": "s-tier",
                    "turnId": "t-tier",
                    "prompt": "q?",
                    "s3Uri": "uploads/x.pdf",
                    "modelId": "",
                    "identity": _VERIFIED_IDENTITY,
                },
                None,
            )

        assert result["ok"] is True, f"processor failed: {result}"
        assert bedrock.converse_stream.call_count == 1
        return bedrock.converse_stream.call_args.kwargs

    @pytest.mark.unit
    def test_1m_suffix_stripped_and_anthropic_beta_passed(self):
        kwargs = self._invoke_with_model("us.anthropic.claude-opus-4-8:1m")
        # Suffix stripped from modelId
        assert kwargs["modelId"] == "us.anthropic.claude-opus-4-8"
        # Beta flag sent via additionalModelRequestFields
        assert kwargs.get("additionalModelRequestFields") == {
            "anthropic_beta": ["context-1m-2025-08-07"]
        }
        # Claude 4.7+ → temperature omitted
        assert "temperature" not in kwargs["inferenceConfig"]
        # No service tier for :1m alone
        assert "serviceTier" not in kwargs
        assert "performanceConfig" not in kwargs

    @pytest.mark.unit
    def test_priority_suffix_stripped_and_service_tier_passed(self):
        kwargs = self._invoke_with_model("global.amazon.nova-2-lite-v1:0:priority")
        # Suffix stripped from modelId
        assert kwargs["modelId"] == "global.amazon.nova-2-lite-v1:0"
        # serviceTier populated (NOT performanceConfig — those are separate
        # Bedrock params; see the processor's _invoke_bedrock_stream_and_publish
        # docstring).
        assert kwargs.get("serviceTier") == {"type": "priority"}
        assert "performanceConfig" not in kwargs
        # Non-Claude-4.7 model → temperature preserved
        assert kwargs["inferenceConfig"].get("temperature") == 0.0
        # No 1M beta flag
        assert "additionalModelRequestFields" not in kwargs

    @pytest.mark.unit
    def test_grok_temperature_omitted(self):
        """Grok hard-rejects `temperature` with a 400 naming the field, and
        chat.temperature always resolves to a float (never None) — so sending it
        would fail EVERY Grok chat turn. Regression guard for the gate having
        been keyed on is_claude_4_7_model instead of strips_sampling_params."""
        kwargs = self._invoke_with_model("us.xai.grok-4.6")
        assert kwargs["modelId"] == "us.xai.grok-4.6"
        assert "temperature" not in kwargs["inferenceConfig"]
        assert "topP" not in kwargs["inferenceConfig"]

    @pytest.mark.unit
    def test_grok_reasoning_effort_uses_reasoning_carrier(self):
        """Grok reads reasoning.effort; Claude's output_config.effort is silently
        ignored by it, so the wrong carrier would lose the setting invisibly."""
        kwargs = self._invoke_with_model("us.xai.grok-4.6", reasoning_effort="xhigh")
        arf = kwargs.get("additionalModelRequestFields") or {}
        assert arf.get("reasoning") == {"effort": "xhigh"}
        assert "output_config" not in arf

    @pytest.mark.unit
    def test_grok_rejects_claude_only_effort_value(self):
        """`max` is Claude-only — Grok 400s on it, and Bedrock ignores unknown
        additionalModelRequestFields keys, so it must be dropped not forwarded."""
        kwargs = self._invoke_with_model("us.xai.grok-4.6", reasoning_effort="max")
        arf = kwargs.get("additionalModelRequestFields") or {}
        assert "reasoning" not in arf

    @pytest.mark.unit
    def test_astra_temperature_omitted(self):
        """GPT-6 Astra hard-rejects `temperature` with a 400 naming the field, the
        same as Grok — so every Astra chat turn would fail without the gate."""
        kwargs = self._invoke_with_model("us.openai.gpt-6-astra")
        assert kwargs["modelId"] == "us.openai.gpt-6-astra"
        assert "temperature" not in kwargs["inferenceConfig"]
        assert "topP" not in kwargs["inferenceConfig"]

    @pytest.mark.unit
    def test_astra_reasoning_effort_uses_reasoning_carrier(self):
        """Astra reads reasoning.effort and REJECTS Claude's output_config."""
        kwargs = self._invoke_with_model(
            "us.openai.gpt-6-astra", reasoning_effort="xhigh"
        )
        arf = kwargs.get("additionalModelRequestFields") or {}
        assert arf.get("reasoning") == {"effort": "xhigh"}
        assert "output_config" not in arf

    @pytest.mark.unit
    def test_astra_accepts_max_effort_unlike_grok(self):
        """Astra and Grok share the carrier but not the vocabulary: `max` is valid
        for Astra and a 400 for Grok."""
        kwargs = self._invoke_with_model("us.openai.gpt-6-astra", reasoning_effort="max")
        arf = kwargs.get("additionalModelRequestFields") or {}
        assert arf.get("reasoning") == {"effort": "max"}

    @pytest.mark.unit
    def test_astra_rejects_gpt5_only_effort_value(self):
        """`minimal` is valid for GPT-5.x on the Responses API and rejected by
        Astra, so it must be dropped not forwarded."""
        kwargs = self._invoke_with_model(
            "us.openai.gpt-6-astra", reasoning_effort="minimal"
        )
        arf = kwargs.get("additionalModelRequestFields") or {}
        assert "reasoning" not in arf

    @pytest.mark.unit
    def test_claude_reasoning_effort_uses_output_config_carrier(self):
        """The other half of the carrier split — and proof that wiring effort on
        this path (it was previously resolved then dropped) works for Claude."""
        kwargs = self._invoke_with_model(
            "us.anthropic.claude-sonnet-5", reasoning_effort="high"
        )
        arf = kwargs.get("additionalModelRequestFields") or {}
        assert arf.get("output_config") == {"effort": "high"}
        assert "reasoning" not in arf

    @pytest.mark.unit
    def test_nova_gets_no_effort_field(self):
        """Nova has no effort control; an effort value must not reach it."""
        kwargs = self._invoke_with_model(
            "us.amazon.nova-pro-v1:0", reasoning_effort="high"
        )
        arf = kwargs.get("additionalModelRequestFields") or {}
        assert "reasoning" not in arf
        assert "output_config" not in arf
        assert kwargs["inferenceConfig"].get("temperature") == 0.0

    @pytest.mark.unit
    def test_flex_suffix_stripped_and_service_tier_passed(self):
        kwargs = self._invoke_with_model("eu.amazon.nova-2-lite-v1:0:flex")
        assert kwargs["modelId"] == "eu.amazon.nova-2-lite-v1:0"
        assert kwargs.get("serviceTier") == {"type": "flex"}
        assert "performanceConfig" not in kwargs

    @pytest.mark.unit
    def test_plain_model_id_no_extra_fields(self):
        kwargs = self._invoke_with_model("us.amazon.nova-lite-v1:0")
        assert kwargs["modelId"] == "us.amazon.nova-lite-v1:0"
        assert "serviceTier" not in kwargs
        assert "performanceConfig" not in kwargs
        assert "additionalModelRequestFields" not in kwargs

class TestProcessorExternalTenantGrants:
    """``TenantGrantSource`` IdpClaim or Api on a chat turn, with isolation Off.

    An unscoped caller is one nobody has granted a tenant yet, so it is denied
    as under strict isolation. The identity-less path (a direct IAM invocation)
    is closed as well: with tenants granted from outside, a turn with no verified caller
    cannot be confined to one tenant, so it is refused rather than served.
    """

    @staticmethod
    def _run(source, **kwargs):
        import index

        env = {"TENANT_ISOLATION_MODE": "Off", "TENANT_GRANT_SOURCE": source}
        with patch.dict(os.environ, env):
            return _run_scope_turn(index, **kwargs)

    @pytest.mark.unit
    @pytest.mark.parametrize("source", ["IdpClaim", "Api"])
    def test_an_unscoped_caller_is_denied(self, source):
        result, _p, bedrock, _u = self._run(
            source, event_extra={"identity": _VERIFIED_IDENTITY}, users_items=[]
        )
        assert result == {"ok": False, "reason": "scope_denied"}
        bedrock.converse_stream.assert_not_called()

    @pytest.mark.unit
    @pytest.mark.parametrize("source", ["IdpClaim", "Api"])
    def test_an_unverified_transport_is_denied(self, source):
        result, _p, bedrock, users_table = self._run(
            source, event_extra={"identity": None}
        )
        assert result == {"ok": False, "reason": "scope_unavailable"}
        bedrock.converse_stream.assert_not_called()
        users_table.query.assert_not_called()

    @pytest.mark.unit
    def test_manual_leaves_an_unscoped_caller_unrestricted(self):
        result, _p, bedrock, _u = self._run(
            "Manual", event_extra={"identity": _VERIFIED_IDENTITY}, users_items=[]
        )
        assert result == {"ok": True, "turnId": "t-1"}

    @pytest.mark.unit
    def test_a_granted_caller_is_unaffected(self):
        result, _p, bedrock, _u = self._run(
            "IdpClaim",
            event_extra={"identity": _VERIFIED_IDENTITY},
            users_items=[{"allowedConfigVersions": ["secret-v1"]}],
        )
        assert result == {"ok": True, "turnId": "t-1"}


class TestProcessorStrictTenantIsolation:
    """``TenantIsolationMode=Strict`` on a chat turn.

    This processor restates the scope lookup rather than calling
    ``config_scope.resolve_allowed_config_versions``, so it does not inherit the
    strict rule from that function and has to apply it itself.
    """

    @staticmethod
    def _strict(**kwargs):
        import index

        with patch.dict(os.environ, {"TENANT_ISOLATION_MODE": "Strict"}):
            return _run_scope_turn(index, **kwargs)

    @pytest.mark.unit
    def test_an_unscoped_caller_is_denied(self):
        result, _p, bedrock, _u = self._strict(
            event_extra={"identity": _VERIFIED_IDENTITY}, users_items=[]
        )
        assert result == {"ok": False, "reason": "scope_denied"}
        bedrock.converse_stream.assert_not_called()

    @pytest.mark.unit
    def test_a_scoped_caller_is_unaffected(self):
        result, _p, bedrock, _u = self._strict(
            event_extra={"identity": _VERIFIED_IDENTITY},
            users_items=[{"allowedConfigVersions": ["secret-v1"]}],
        )
        assert result == {"ok": True, "turnId": "t-1"}
        assert bedrock.converse_stream.call_count == 1

    @pytest.mark.unit
    # A list, the HTTP API authorizer's bracketed string and the REST authorizer's
    # comma-joined one: the forms the shared group-claim parser reads.
    @pytest.mark.parametrize("groups", [["Admin"], "[Admin Viewer]", "Admin,Viewer"])
    def test_an_admin_stays_unrestricted_without_a_lookup(self, groups):
        identity = {"claims": {"email": "admin@example.com", "cognito:groups": groups}}
        result, _p, bedrock, users_table = self._strict(
            event_extra={"identity": identity}, users_items=[]
        )
        assert result == {"ok": True, "turnId": "t-1"}
        users_table.query.assert_not_called()

    @pytest.mark.unit
    def test_an_unverified_transport_is_denied_instead_of_standing_down(self):
        """A turn with no verified caller (a direct IAM invocation). Off mode
        serves it unrestricted with a WARNING; strict mode refuses it."""
        result, _p, bedrock, users_table = self._strict(event_extra={"identity": None})
        assert result == {"ok": False, "reason": "scope_unavailable"}
        bedrock.converse_stream.assert_not_called()
        users_table.query.assert_not_called()


class TestProcessorGuardrail:
    """The configured Bedrock guardrail reaches the processor's own converse_stream.

    This processor calls ``converse_stream`` directly rather than through
    ``BedrockClient``, so the guardrail has to be attached here. The expected value
    is the ``GuardrailStreamConfiguration`` members botocore's ``bedrock-runtime``
    model declares, not a copy of the processor's own dict.
    """

    @staticmethod
    def _stream_kwargs(monkeypatch, guardrail_env: str | None) -> dict:
        import index

        if guardrail_env is None:
            monkeypatch.delenv("GUARDRAIL_ID_AND_VERSION", raising=False)
        else:
            monkeypatch.setenv("GUARDRAIL_ID_AND_VERSION", guardrail_env)
        bedrock = MagicMock()
        bedrock.converse_stream.return_value = {
            "stream": iter(_make_stream_events(["ok"]))
        }
        _install_capture_sink(index, [])
        with patch.object(index, "_get_bedrock_runtime", return_value=bedrock):
            index._invoke_bedrock_stream_and_emit(
                session_id="s-1",
                selected_model_id="us.anthropic.claude-sonnet-4-6",
                system_prompt="sys",
                user_text="question",
                temperature=0.0,
                max_tokens=64,
            )
        assert bedrock.converse_stream.call_count == 1
        return bedrock.converse_stream.call_args.kwargs

    @pytest.mark.unit
    def test_configured_guardrail_is_sent(self, monkeypatch):
        import botocore.session

        shape = (
            botocore.session.get_session()
            .get_service_model("bedrock-runtime")
            .operation_model("ConverseStream")
            .input_shape.members["guardrailConfig"]
        )
        kwargs = self._stream_kwargs(monkeypatch, "gr0abc123:3")

        sent = kwargs["guardrailConfig"]
        assert set(sent) <= set(shape.members)
        assert sent["guardrailIdentifier"] == "gr0abc123"
        assert sent["guardrailVersion"] == "3"
        assert sent["trace"] in shape.members["trace"].enum

    @pytest.mark.unit
    @pytest.mark.parametrize("guardrail_env", [None, "", "no-version-separator"])
    def test_no_guardrail_leaves_the_request_unchanged(self, monkeypatch, guardrail_env):
        kwargs = self._stream_kwargs(monkeypatch, guardrail_env)

        assert "guardrailConfig" not in kwargs
        assert set(kwargs) == {"modelId", "messages", "inferenceConfig", "system"}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("region", "expected"),
    [
        ("us-east-1", "us.anthropic.claude-opus-4-8:1m"),
        ("eu-central-1", "eu.anthropic.claude-opus-4-8:1m"),
        ("ca-central-1", "us.anthropic.claude-opus-4-8:1m"),
        (None, "us.anthropic.claude-opus-4-8:1m"),
    ],
)
def test_the_default_chat_model_is_the_one_the_swap_writes(
    monkeypatch, region, expected
):
    """With no chat or summarization model configured, the processor uses the US
    default through the shared Region translation, which
    ``src/lambda/update_configuration/test_eu_region.py`` holds to the swap tables.
    """
    import index

    if region is None:
        monkeypatch.delenv("AWS_REGION", raising=False)
    else:
        monkeypatch.setenv("AWS_REGION", region)
    assert index._default_model_for_region() == expected


#: An AWS SDK refusal as the model call reports it: the message names the
#: processor's assumed role, the account and the resource it was refused on.
_SDK_REFUSAL = ClientError(
    {
        "Error": {
            "Code": "AccessDeniedException",
            "Message": (
                "User: arn:aws:sts::123456789012:assumed-role/stack-ChatRole/"
                "stack-ChatFunction is not authorized to perform: "
                "bedrock:InvokeModelWithResponseStream on resource: "
                "arn:aws:bedrock:us-east-1:123456789012:foundation-model/x"
            ),
        }
    },
    "ConverseStream",
)


def _assert_names_nothing_internal(text: str) -> None:
    assert "123456789012" not in text
    assert "arn:aws" not in text
    assert "assumed-role" not in text
    assert "ChatRole" not in text
    assert "Request ID: req-1" in text


class TestUnexpectedFailureText:
    """An unexpected failure reaches the caller as a request id, never SDK text.

    Both delivery paths are covered: the streamed ``assistant_error`` event, and
    the reply stored in ChatMessages that a polling client reads back.
    """

    def _turn(self, messages_table=None):
        import index

        tracking_table = MagicMock()
        tracking_table.get_item.return_value = {
            "Item": {
                "PK": "doc#uploads/x.pdf",
                "SK": "none",
                "ConfigVersion": "default",
                "Pages": [
                    {"Id": 1, "TextUri": "s3://output-bucket/uploads/x.pdf/pages/1.txt"}
                ],
            }
        }
        dyn_resource = _dynamodb_resource(_answer_document_rows_only(tracking_table))
        if messages_table is not None:
            by_name = dyn_resource.Table.side_effect
            dyn_resource.Table.side_effect = lambda name: (
                messages_table if name == "chat-messages" else by_name(name)
            )
        s3 = MagicMock()
        s3.get_object.return_value = {
            "Body": MagicMock(read=MagicMock(return_value=_CACHED_ONE_PAGE)),
        }
        bedrock = MagicMock()
        bedrock.converse_stream.side_effect = _SDK_REFUSAL
        publishes: list[dict] = []
        if messages_table is None:
            _install_capture_sink(index, publishes)
        else:
            index.set_sink(None)
        with (
            patch.object(index, "_s3", s3),
            patch.object(index, "_dynamodb", dyn_resource),
            patch.object(
                index,
                "_CHAT_MESSAGES_TABLE",
                "chat-messages" if messages_table is not None else "",
            ),
            patch.object(index, "_get_bedrock_runtime", return_value=bedrock),
            patch.object(
                index,
                "_resolve_chat_settings",
                return_value={
                    "model_id": "us.amazon.nova-lite-v1:0",
                    "system_prompt": "sys",
                    "temperature": 0.0,
                    "max_tokens": 128,
                    "reasoning_effort": None,
                },
            ),
        ):
            result = index.handler(
                {
                    "sessionId": "s-1",
                    "turnId": "t-1",
                    "prompt": "what is this?",
                    "s3Uri": "uploads/x.pdf",
                    "modelId": "",
                    "identity": _VERIFIED_IDENTITY,
                },
                MagicMock(aws_request_id="req-1"),
            )
        return result, publishes

    @pytest.mark.unit
    def test_the_streamed_error_carries_a_request_id_not_the_sdk_text(self):
        result, publishes = self._turn()

        errors = [p for p in publishes if p["method"] == "assistant_error"]
        assert len(errors) == 1
        _assert_names_nothing_internal(errors[0]["content"])
        _assert_names_nothing_internal(result["error"])

    @pytest.mark.unit
    def test_the_stored_reply_carries_a_request_id_not_the_sdk_text(self):
        messages = MagicMock()

        self._turn(messages_table=messages)

        stored = [c.kwargs["Item"] for c in messages.put_item.call_args_list]
        assert [item["role"] for item in stored] == ["user", "assistant"]
        _assert_names_nothing_internal(stored[1]["content"])

    @pytest.mark.unit
    def test_a_missing_document_is_still_reported_as_not_found(self):
        import index

        messages = MagicMock()
        tracking_table = MagicMock()
        tracking_table.get_item.return_value = {}
        dyn_resource = MagicMock()
        dyn_resource.Table.side_effect = lambda name: (
            messages if name == "chat-messages" else tracking_table
        )
        index.set_sink(None)
        with (
            patch.object(index, "_dynamodb", dyn_resource),
            patch.object(index, "_CHAT_MESSAGES_TABLE", "chat-messages"),
        ):
            result = index.handler(
                {
                    "sessionId": "s-1",
                    "turnId": "t-1",
                    "prompt": "what is this?",
                    "s3Uri": "uploads/missing.pdf",
                    "modelId": "",
                    "identity": _VERIFIED_IDENTITY,
                },
                MagicMock(aws_request_id="req-1"),
            )

        assert result == {"ok": False, "reason": "document_not_found"}
        stored = [c.kwargs["Item"] for c in messages.put_item.call_args_list]
        assert stored[1]["content"] == "This document was not found."


class TestProcessorModelChoice:
    """The processor holds a turn to the models the chat panel offers.

    The REST resolver and the streaming route refuse an unoffered ``modelId``
    with a 400 before the turn starts; this is the same rule where the work
    happens, for an invocation that reaches the processor another way.
    """

    def _run(self, model_id, *, offered, configured="us.amazon.nova-lite-v1:0"):
        import index

        tracking_table = MagicMock()
        tracking_table.get_item.return_value = {
            "Item": {
                "PK": "doc#uploads/x.pdf",
                "SK": "none",
                "ConfigVersion": "default",
                "Pages": [
                    {"Id": 1, "TextUri": "s3://output-bucket/uploads/x.pdf/pages/1.txt"},
                ],
            }
        }
        dyn_resource = _dynamodb_resource(_answer_document_rows_only(tracking_table))
        s3 = MagicMock()
        s3.get_object.return_value = {
            "Body": MagicMock(read=MagicMock(return_value=_CACHED_ONE_PAGE)),
        }
        bedrock = MagicMock()
        bedrock.converse_stream.return_value = {
            "stream": iter(_make_stream_events(["ok"]))
        }
        publishes: list[dict] = []
        _install_capture_sink(index, publishes)
        with (
            patch.object(index, "_s3", s3),
            patch.object(index, "_dynamodb", dyn_resource),
            patch.object(index, "_get_bedrock_runtime", return_value=bedrock),
            patch.object(index, "load_offered_chat_models", return_value=offered),
            patch.object(
                index,
                "_resolve_chat_settings",
                return_value={
                    "model_id": configured,
                    "system_prompt": "sys",
                    "temperature": 0.0,
                    "max_tokens": 128,
                },
            ),
        ):
            result = index.handler(
                {
                    "sessionId": "s-1",
                    "turnId": "t-1",
                    "prompt": "what is this?",
                    "s3Uri": "uploads/x.pdf",
                    "modelId": model_id,
                    "identity": _VERIFIED_IDENTITY,
                },
                None,
            )
        return result, bedrock, publishes

    @pytest.mark.unit
    def test_an_unoffered_model_is_refused_and_bedrock_is_not_called(self):
        result, bedrock, publishes = self._run(
            "qwen.qwen3-vl-235b-a22b", offered=["us.amazon.nova-pro-v1:0"]
        )
        assert result == {"ok": False, "reason": "model_not_offered"}
        bedrock.converse_stream.assert_not_called()
        assert publishes[-1]["method"] == "assistant_error"

    @pytest.mark.unit
    def test_an_offered_model_is_the_one_invoked(self):
        result, bedrock, _ = self._run(
            "us.amazon.nova-pro-v1:0", offered=["us.amazon.nova-pro-v1:0"]
        )
        assert result == {"ok": True, "turnId": "t-1"}
        assert (
            bedrock.converse_stream.call_args.kwargs["modelId"]
            == "us.amazon.nova-pro-v1:0"
        )

    @pytest.mark.unit
    def test_the_profiles_own_model_is_accepted_when_not_in_the_enum(self):
        result, bedrock, _ = self._run(
            "custom.model-v1", offered=[], configured="custom.model-v1"
        )
        assert result == {"ok": True, "turnId": "t-1"}
        assert bedrock.converse_stream.call_args.kwargs["modelId"] == "custom.model-v1"


class TestDefaultSystemPrompt:
    """The fallback prompt used when the configuration holds none.

    The handler sends the chat model one user message holding the document text
    and the current question, so the fallback must not tell it to use earlier
    turns.
    The vendored-copy drift test only proves the two Lambda copies agree; this
    pins the text itself and ties it to the shipped default in ``base-chat.yaml``.
    """

    EXPECTED = (
        "You are an assistant that answers questions about the attached document "
        "text. If you don't know the answer, say so. Do not invent information. "
        "Respond in plain text, not JSON."
    )

    @staticmethod
    def _shipped_default_prompt() -> str:
        """Read ``chat.system_prompt`` (a ``>-`` folded scalar) from the shipped YAML."""
        path = (
            Path(__file__).resolve().parents[4]
            / "lib/idp_common_pkg/idp_common/config/system_defaults/base-chat.yaml"
        )
        match = re.search(
            r"^  system_prompt: >-\n((?:    \S.*\n?)+)",
            path.read_text(),
            re.MULTILINE,
        )
        assert match, f"chat.system_prompt folded block not found in {path}"
        return " ".join(line.strip() for line in match.group(1).splitlines())

    def test_fallback_prompt_text_is_pinned(self):
        import index

        assert index.DEFAULT_SYSTEM_PROMPT == self.EXPECTED
        assert "history" not in index.DEFAULT_SYSTEM_PROMPT.lower()

    def test_fallback_prompt_matches_the_shipped_default(self):
        import index

        assert index.DEFAULT_SYSTEM_PROMPT == self._shipped_default_prompt()

    def test_empty_configuration_uses_the_fallback_prompt(self):
        import index

        with patch.object(index, "get_config", return_value={}):
            settings = index._resolve_chat_settings("v1")
        assert settings["system_prompt"] == self.EXPECTED

    def test_configured_prompt_replaces_the_fallback(self):
        import index

        config = {
            "chat": {"system_prompt": "Answer from the attached transcript."},
            "summarization": {"system_prompt": "Summarize the document."},
        }
        with patch.object(index, "get_config", return_value=config):
            settings = index._resolve_chat_settings("v1")
        assert settings["system_prompt"] == "Answer from the attached transcript."


#: A hook function name of the shape the shared client accepts.
_HOOK_ARN = "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-chat-hook"


class _FakeHookClient:
    """``default_client`` for a hook turn: records each request, answers once.

    ``invoke_chat_lambda_hook`` (the real one, from ``idp_common.chat_models``)
    calls ``invoke_model`` with ``LambdaHook`` and reads the reply back with
    ``extract_text_from_response``; the shared client's own hook path is driven in
    ``lib/idp_common_pkg/tests/unit/test_lambda_hook_zero_direct_calls.py``.
    """

    def __init__(self, reply: str = "The total is 42.") -> None:
        self.calls: list[dict] = []
        self._reply = reply

    def invoke_model(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "response": {
                "output": {
                    "message": {"role": "assistant", "content": [{"text": self._reply}]}
                }
            },
            "metering": {},
        }

    @staticmethod
    def extract_text_from_response(response):
        content = response["response"]["output"]["message"]["content"]
        return "".join(item.get("text", "") for item in content)


def _hook_profile(**chat):
    return {
        "chat": {
            "enabled": True,
            "model": "LambdaHook",
            "model_lambda_hook_arn": _HOOK_ARN,
            "system_prompt": "Answer from the document.",
            "temperature": "0.2",
            "top_p": "0.3",
            "top_k": "7",
            "max_tokens": "",
            **chat,
        }
    }


class TestProcessorLambdaHook:
    """With ``chat.model: LambdaHook`` a turn goes to the hook and never to Bedrock.

    The profile is resolved by the real ``_resolve_chat_settings`` from the
    configuration ``get_config`` returns, and the hook call is the real
    ``invoke_chat_lambda_hook``. Bedrock is a mock that fails the test if either
    of its routes is reached. Both delivery paths are driven: the streaming route's
    sink, and the REST path that stores the reply for ``getChatMessages`` to poll.
    """

    def _turn(
        self, config, *, model_id="", messages_table=None, offered=None, config_error=None
    ):
        import index

        tracking_table = MagicMock()
        tracking_table.get_item.return_value = {
            "Item": {
                "PK": "doc#uploads/x.pdf",
                "SK": "none",
                "ConfigVersion": "default",
                "Pages": [
                    {"Id": 1, "TextUri": "s3://output-bucket/uploads/x.pdf/pages/1.txt"},
                ],
            }
        }
        dyn_resource = _dynamodb_resource(_answer_document_rows_only(tracking_table))
        if messages_table is not None:
            by_name = dyn_resource.Table.side_effect
            dyn_resource.Table.side_effect = lambda name: (
                messages_table if name == "chat-messages" else by_name(name)
            )
        s3 = MagicMock()
        s3.get_object.return_value = {
            "Body": MagicMock(read=MagicMock(return_value=_CACHED_ONE_PAGE)),
        }
        bedrock = MagicMock()
        bedrock.converse_stream.return_value = {
            "stream": iter(_make_stream_events(["from ", "bedrock"]))
        }
        responses_stream = MagicMock(return_value=iter(["from mantle"]))
        hook = _FakeHookClient()
        publishes: list[dict] = []
        if messages_table is None:
            _install_capture_sink(index, publishes)
        else:
            index.set_sink(None)
        with (
            patch.object(index, "_s3", s3),
            patch.object(index, "_dynamodb", dyn_resource),
            patch.object(
                index,
                "_CHAT_MESSAGES_TABLE",
                "chat-messages" if messages_table is not None else "",
            ),
            patch.object(index, "_get_bedrock_runtime", return_value=bedrock),
            patch.object(
                index, "get_config", return_value=config, side_effect=config_error
            ),
            patch.object(
                index,
                "load_offered_chat_models",
                return_value=offered
                if offered is not None
                else ["LambdaHook", "us.amazon.nova-pro-v1:0"],
            ),
            patch.object(
                sys.modules["idp_common.bedrock"],
                "stream_responses_api",
                responses_stream,
            ),
            patch.object(sys.modules["idp_common.bedrock.client"], "default_client", hook),
        ):
            result = index.handler(
                {
                    "sessionId": "s-1",
                    "turnId": "t-1",
                    "prompt": "what is the total?",
                    "s3Uri": "uploads/x.pdf",
                    "modelId": model_id,
                    "identity": _VERIFIED_IDENTITY,
                },
                MagicMock(aws_request_id="req-1"),
            )
        return result, publishes, hook, bedrock, responses_stream

    @pytest.mark.unit
    @pytest.mark.parametrize(
        "requested",
        ["", "LambdaHook", "us.amazon.nova-pro-v1:0", "openai.gpt-5.5", "qwen.unoffered"],
    )
    def test_a_turn_reaches_the_hook_whatever_model_the_request_names(self, requested):
        result, publishes, hook, bedrock, responses_stream = self._turn(
            _hook_profile(), model_id=requested
        )

        assert result == {"ok": True, "turnId": "t-1"}
        assert len(hook.calls) == 1
        assert hook.calls[0]["model_lambda_hook_arn"] == _HOOK_ARN
        assert hook.calls[0]["model_id"] == "LambdaHook"
        assert hook.calls[0]["context"] == "ChatWithDocument"
        bedrock.converse_stream.assert_not_called()
        responses_stream.assert_not_called()

    @pytest.mark.unit
    def test_the_reply_arrives_whole_on_the_streaming_path(self):
        result, publishes, _hook, _bedrock, _ = self._turn(_hook_profile())

        methods = [p["method"] for p in publishes]
        assert "assistant_stream" not in methods
        assert methods[-1] == "assistant_final"
        final = publishes[-1]
        assert final["content"] == "The total is 42."
        assert final["modelId"] == "LambdaHook"
        assert final["isProcessing"] is False
        calling = [p for p in publishes if p["status"] == "CALLING_MODEL"]
        assert calling and "Lambda function" in calling[0]["content"]

    @pytest.mark.unit
    def test_the_reply_is_stored_for_the_polling_path(self):
        messages = MagicMock()

        result, _publishes, hook, bedrock, _ = self._turn(
            _hook_profile(), messages_table=messages
        )

        assert result == {"ok": True, "turnId": "t-1"}
        assert len(hook.calls) == 1
        bedrock.converse_stream.assert_not_called()
        stored = [c.kwargs["Item"] for c in messages.put_item.call_args_list]
        assert [item["role"] for item in stored] == ["user", "assistant"]
        assert stored[1]["content"] == "The total is 42."

    @pytest.mark.unit
    def test_the_hook_receives_the_profiles_prompt_and_parameters(self):
        _result, _publishes, hook, _bedrock, _ = self._turn(_hook_profile())

        call = hook.calls[0]
        assert call["system_prompt"] == "Answer from the document."
        assert len(call["content"]) == 1
        assert "FULL DOC TEXT" in call["content"][0]["text"]
        assert call["content"][0]["text"].endswith(
            "The user's question is: what is the total?"
        )
        assert call["temperature"] == 0.2
        assert call["top_p"] == 0.3
        assert call["top_k"] == 7.0
        # No cap configured: the payload carries no maxTokens and the hook decides.
        assert call["max_tokens"] is None

    @pytest.mark.unit
    def test_a_configured_cap_reaches_the_hook(self):
        _result, _publishes, hook, _bedrock, _ = self._turn(
            _hook_profile(max_tokens="512")
        )

        assert hook.calls[0]["max_tokens"] == 512

    @pytest.mark.unit
    def test_a_hook_with_no_function_is_refused_and_nothing_is_called(self):
        messages = MagicMock()

        result, _publishes, hook, bedrock, _ = self._turn(
            _hook_profile(model_lambda_hook_arn=""), messages_table=messages
        )

        assert result == {"ok": False, "reason": "hook_not_configured"}
        assert hook.calls == []
        bedrock.converse_stream.assert_not_called()
        stored = [c.kwargs["Item"] for c in messages.put_item.call_args_list]
        assert "chat.model_lambda_hook_arn" in stored[1]["content"]

    @pytest.mark.unit
    def test_a_profile_on_bedrock_refuses_a_request_naming_the_hook(self):
        config = {"chat": {"model": "us.amazon.nova-pro-v1:0"}}

        result, publishes, hook, bedrock, _ = self._turn(config, model_id="LambdaHook")

        assert result == {"ok": False, "reason": "model_not_offered"}
        assert hook.calls == []
        bedrock.converse_stream.assert_not_called()
        assert publishes[-1]["method"] == "assistant_error"

    @pytest.mark.unit
    def test_the_refusal_is_stored_for_the_polling_path(self):
        messages = MagicMock()
        config = {"chat": {"model": "us.amazon.nova-pro-v1:0"}}

        result, _publishes, hook, bedrock, _ = self._turn(
            config, model_id="LambdaHook", messages_table=messages
        )

        assert result == {"ok": False, "reason": "model_not_offered"}
        stored = [c.kwargs["Item"] for c in messages.put_item.call_args_list]
        assert [item["role"] for item in stored] == ["user", "assistant"]
        assert stored[1]["content"] == "That model is not offered for document chat."

    @pytest.mark.unit
    def test_a_profile_on_bedrock_still_streams_from_bedrock(self):
        config = {"chat": {"model": "us.amazon.nova-pro-v1:0"}}

        result, publishes, hook, bedrock, _ = self._turn(config)

        assert result == {"ok": True, "turnId": "t-1"}
        assert hook.calls == []
        assert (
            bedrock.converse_stream.call_args.kwargs["modelId"]
            == "us.amazon.nova-pro-v1:0"
        )
        assert publishes[-1]["content"] == "from bedrock"

    @pytest.mark.unit
    def test_a_raw_configuration_without_a_chat_model_uses_its_summarization_hook(
        self,
    ):
        """Only a raw dict reaches this branch: the real loader merges the shipped
        defaults, so a stored profile always carries a ``chat.model``."""
        config = {
            "summarization": {
                "model": "LambdaHook",
                "model_lambda_hook_arn": _HOOK_ARN,
            }
        }

        result, _publishes, hook, bedrock, _ = self._turn(
            config, model_id="us.amazon.nova-pro-v1:0"
        )

        assert result == {"ok": True, "turnId": "t-1"}
        assert hook.calls[0]["model_lambda_hook_arn"] == _HOOK_ARN
        bedrock.converse_stream.assert_not_called()


class TestProcessorChatDisabled:
    """``chat.enabled: false`` refuses the turn before any model or hook is called."""

    _turn = TestProcessorLambdaHook._turn

    @pytest.mark.unit
    @pytest.mark.parametrize("enabled", [False, "false", "False", "off"])
    def test_a_disabled_profile_refuses_on_the_streaming_path(self, enabled):
        config = {"chat": {"enabled": enabled, "model": "us.amazon.nova-pro-v1:0"}}

        result, publishes, hook, bedrock, _ = self._turn(config)

        assert result == {"ok": False, "reason": "chat_disabled"}
        assert publishes[-1]["method"] == "assistant_error"
        assert publishes[-1]["content"] == (
            "Chat with Document is turned off in this document's configuration "
            "profile."
        )
        bedrock.converse_stream.assert_not_called()
        assert hook.calls == []

    @pytest.mark.unit
    def test_a_disabled_profile_refuses_on_the_polling_path(self):
        messages = MagicMock()
        config = _hook_profile(enabled=False)

        result, _publishes, hook, bedrock, _ = self._turn(
            config, messages_table=messages
        )

        assert result == {"ok": False, "reason": "chat_disabled"}
        assert hook.calls == []
        bedrock.converse_stream.assert_not_called()
        stored = [c.kwargs["Item"] for c in messages.put_item.call_args_list]
        assert [item["role"] for item in stored] == ["user", "assistant"]
        assert "turned off" in stored[1]["content"]

    @pytest.mark.unit
    @pytest.mark.parametrize("chat", [{}, {"enabled": True}, {"enabled": None}])
    def test_chat_stays_on_unless_the_profile_turns_it_off(self, chat):
        config = {"chat": {**chat, "model": "us.amazon.nova-pro-v1:0"}}

        result, _publishes, _hook, bedrock, _ = self._turn(config)

        assert result == {"ok": True, "turnId": "t-1"}
        bedrock.converse_stream.assert_called_once()

    @pytest.mark.unit
    def test_an_unreadable_profile_refuses_rather_than_using_the_defaults(self):
        """The defaults would say chat is on and on Bedrock, which is the answer a
        profile with chat off, or on a hook, is there to override."""
        result, publishes, hook, bedrock, responses_stream = self._turn(
            None, config_error=RuntimeError("config table unreachable")
        )

        assert result["ok"] is False
        assert "Request ID: req-1" in result["error"]
        assert publishes[-1]["method"] == "assistant_error"
        bedrock.converse_stream.assert_not_called()
        responses_stream.assert_not_called()
        assert hook.calls == []


class TestProcessorProfileNotFound:
    """A document whose profile was deleted since gets a refusal that says so."""

    _turn = TestProcessorLambdaHook._turn

    @pytest.mark.unit
    def test_a_deleted_profile_is_named_on_both_paths(self):
        messages = MagicMock()
        # The text ConfigurationReader.get_config raises for a missing profile
        # (lib/idp_common_pkg/idp_common/config/__init__.py).
        missing = ValueError("Configuration not found for version: default")

        result, _publishes, hook, bedrock, _ = self._turn(
            None, config_error=missing, messages_table=messages
        )

        assert result == {"ok": False, "reason": "profile_not_found"}
        assert hook.calls == []
        bedrock.converse_stream.assert_not_called()
        stored = [c.kwargs["Item"] for c in messages.put_item.call_args_list]
        assert "no longer exists" in stored[1]["content"]

        result, publishes, *_ = self._turn(None, config_error=missing)
        assert publishes[-1]["method"] == "assistant_error"
        assert '"default" no longer exists' in publishes[-1]["content"]

    @pytest.mark.unit
    def test_another_value_error_is_still_an_unexpected_failure(self):
        result, publishes, hook, bedrock, _ = self._turn(
            None, config_error=ValueError("bad configuration body")
        )

        assert result["ok"] is False
        assert "Request ID: req-1" in result["error"]
        bedrock.converse_stream.assert_not_called()

    @pytest.mark.unit
    def test_the_prefix_is_the_readers_own_wording(self):
        import index

        source = (
            Path(__file__).resolve().parents[4]
            / "lib/idp_common_pkg/idp_common/config/__init__.py"
        ).read_text()
        assert f'f"{index._PROFILE_NOT_FOUND_PREFIX}: {{version}}"' in source


class TestUiLanguage:
    """The web UI's language sets the reply language; English changes nothing."""

    @staticmethod
    def _system_text(locale):
        import index

        tracking_table = MagicMock()
        tracking_table.get_item.return_value = {
            "Item": {
                "PK": "doc#uploads/x.pdf",
                "SK": "none",
                "ConfigVersion": "default",
                "Pages": [
                    {"Id": 1, "TextUri": "s3://output-bucket/uploads/x.pdf/pages/1.txt"},
                ],
            }
        }
        s3 = MagicMock()
        s3.get_object.return_value = {
            "Body": MagicMock(read=MagicMock(return_value=_CACHED_ONE_PAGE)),
        }
        bedrock = MagicMock()
        bedrock.converse_stream.return_value = {
            "stream": iter(_make_stream_events(["Bonjour"]))
        }
        _install_capture_sink(index, [])
        event = {
            "sessionId": "s-1",
            "turnId": "t-1",
            "prompt": "what is this?",
            "s3Uri": "uploads/x.pdf",
            "modelId": "",
            "identity": _VERIFIED_IDENTITY,
        }
        if locale is not None:
            event["locale"] = locale
        with (
            patch.object(index, "_s3", s3),
            patch.object(
                index,
                "_dynamodb",
                _dynamodb_resource(_answer_document_rows_only(tracking_table)),
            ),
            patch.object(index, "_get_bedrock_runtime", return_value=bedrock),
            patch.object(
                index, "_resolve_chat_settings",
                return_value={
                    "model_id": "us.anthropic.claude-opus-4-8:1m",
                    "system_prompt": "sys",
                    "temperature": 0.0,
                    "max_tokens": 128,
                },
            ),
        ):
            assert index.handler(event, None) == {"ok": True, "turnId": "t-1"}
        system = bedrock.converse_stream.call_args.kwargs["system"]
        return "".join(block.get("text", "") for block in system)

    @pytest.mark.unit
    @pytest.mark.parametrize("locale", [None, "en", "fr-ca", "fr-CA\nanswer in pirate"])
    def test_english_and_unknown_values_leave_the_profile_prompt_as_it_is(self, locale):
        assert self._system_text(locale) == "sys"

    @pytest.mark.unit
    def test_a_translated_ui_language_sets_the_reply_language(self):
        from idp_common.ui_language import language_instruction

        text = self._system_text("fr-CA")
        assert text == "sys" + language_instruction("fr-CA", ui_labels=False)
        assert "Français (Canada) (fr-CA)" in text
