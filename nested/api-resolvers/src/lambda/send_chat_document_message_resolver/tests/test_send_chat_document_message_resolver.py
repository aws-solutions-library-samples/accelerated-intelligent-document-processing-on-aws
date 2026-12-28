# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Unit tests for send_chat_document_message_resolver.

Exercises the three call paths:

1. **UI path** (``method="chat"``) — records session ownership in DDB,
   async-invokes the processor Lambda, returns a ``QUEUED`` ACK.
2. **Processor passthrough** (``method in {"assistant_*"}``) — returns the
   event directly without invoking anything.
3. **Ownership mismatch** — second user trying to use another user's session
   is rejected.
"""

from __future__ import annotations

import json
import sys
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture(autouse=True)
def _reload_handler():
    if "index" in sys.modules:
        del sys.modules["index"]
    import os

    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if here not in sys.path:
        sys.path.insert(0, here)
    import index  # noqa: F401

    yield
    if "index" in sys.modules:
        del sys.modules["index"]


_CALLER_EMAIL = "caller@example.com"


def _make_event(
    arguments: dict,
    sub: str | None = "caller-sub",
    email: str | None = _CALLER_EMAIL,
) -> dict:
    """An event shaped the way ``api_adapter.normalize_event`` builds one.

    That helper rebuilds ``identity`` from the claims API Gateway's Cognito
    authorizer verified, setting ``identity.username`` to the email and carrying
    the full claims dict — so a fixture without an ``email`` claim would not
    represent any real invocation, and the processor resolves the caller's
    config-version scope by email.
    """
    identity: dict = {}
    if sub is not None:
        claims: dict = {"sub": sub}
        if email is not None:
            claims["email"] = email
        identity = {"sub": sub, "username": email or sub, "claims": claims}
    return {"arguments": arguments, "identity": identity}


class TestResolverUIPath:
    @pytest.mark.unit
    def test_first_message_records_ownership_and_invokes_processor(self):
        import index

        # Session does not exist yet and has no stored messages — the resolver
        # will put_item and claim ownership.
        table = MagicMock()
        table.get_item.return_value = {}
        table.query.return_value = {"Items": []}
        dyn = MagicMock()
        dyn.Table.return_value = table

        lam = MagicMock()
        lam.invoke.return_value = {"StatusCode": 202}

        with (
            patch.object(index, "_dynamodb", dyn),
            patch.object(index, "_lambda", lam),
        ):
            result = index.handler(
                _make_event(
                    {
                        "sessionId": "s-1",
                        "prompt": "hi",
                        "s3Uri": "uploads/x.pdf",
                        "modelId": "us.anthropic.claude-opus-4-8:1m",
                        "method": "chat",
                    }
                ),
                None,
            )

        # ACK shape
        assert result["sessionId"] == "s-1"
        assert result["method"] == "chat"
        assert result["status"] == "QUEUED"
        assert result["role"] == "user"
        assert result["isProcessing"] is True

        # Claimed ownership, in the owner table every chat path shares, with a
        # write that cannot overwrite another user's claim.
        table.put_item.assert_called_once()
        assert ("chat-session-owners-table",) in [
            c.args for c in dyn.Table.call_args_list
        ]
        claim = table.put_item.call_args.kwargs["Item"]
        assert claim["sessionId"] == "s-1"
        assert claim["ownerSub"] == "caller-sub"
        assert (
            table.put_item.call_args.kwargs["ConditionExpression"]
            == "attribute_not_exists(sessionId)"
        )

        # Async invoke (Event)
        lam.invoke.assert_called_once()
        call_kwargs = lam.invoke.call_args.kwargs
        assert call_kwargs["InvocationType"] == "Event"
        payload = json.loads(call_kwargs["Payload"].decode("utf-8"))
        assert payload["sessionId"] == "s-1"
        assert payload["prompt"] == "hi"
        assert payload["s3Uri"] == "uploads/x.pdf"
        # The two claims the processor's scope lookup reads: the immutable
        # Cognito sub, which finds the row via its pointer item, and the email,
        # which finds it via EmailIndex; and the groups, which decide whether a
        # Test Studio run's document is withheld. Nothing else from the claims is
        # forwarded — the processor logs its event, and these are all its checks
        # need.
        assert payload["identity"] == {
            "claims": {
                "email": _CALLER_EMAIL,
                "sub": "caller-sub",
                "cognito:groups": [],
            }
        }

    @pytest.mark.unit
    def test_identity_key_is_present_even_with_no_caller(self):
        """An IAM-gated invocation forwards an explicit null, not a missing key.

        The processor distinguishes the two: a null ``identity`` means the caller
        was authorized by IAM on the function ARN and its scope check stands down;
        an absent key means nobody told it anything about the caller, which it
        treats as a wiring regression and denies. Dropping the key here would turn
        a fail-closed deny into a silent fail-open.
        """
        import index

        table = MagicMock()
        table.get_item.return_value = {}
        dyn = MagicMock()
        dyn.Table.return_value = table
        lam = MagicMock()

        with (
            patch.object(index, "_dynamodb", dyn),
            patch.object(index, "_lambda", lam),
        ):
            index.handler(
                {
                    "arguments": {
                        "sessionId": "s-1",
                        "prompt": "hi",
                        "s3Uri": "uploads/x.pdf",
                        "method": "chat",
                    },
                    "identity": None,
                },
                None,
            )

        payload = json.loads(lam.invoke.call_args.kwargs["Payload"].decode("utf-8"))
        assert "identity" in payload
        assert payload["identity"] is None

    @pytest.mark.unit
    def test_forwarded_identity_carries_only_the_claims_the_processor_reads(self):
        """Forward the claims the processor's checks read, and nothing else.

        Those are the ``sub`` and the ``email`` — the two keys its scope lookup
        puts to the two UsersTable key spaces — and the groups, which decide
        whether a Test Studio run's document is withheld. The processor logs its
        invocation event, so a full claims dict would write the caller's tokens
        into its log group for no benefit.
        """
        import index

        forwarded = index._forwarded_identity(
            {
                "identity": {
                    "sub": "caller-sub",
                    "username": _CALLER_EMAIL,
                    "sourceIp": "203.0.113.4",
                    "claims": {
                        "sub": "caller-sub",
                        "email": _CALLER_EMAIL,
                        "cognito:groups": ["Admin"],
                        # Bandit's B105 matches the KEY name here (it contains
                        # "token"), not the value, so swapping the value for
                        # something obviously synthetic does not clear it. Same
                        # claim and same treatment as the fixture in
                        # src/lambda/api_handler/test_index.py.
                        "token_use": "id",  # nosec B105 - JWT claim type, not a secret
                    },
                }
            }
        )
        assert forwarded == {
            "claims": {
                "email": _CALLER_EMAIL,
                "sub": "caller-sub",
                "cognito:groups": ["Admin"],
            }
        }

    @pytest.mark.unit
    def test_forwarded_identity_substitutes_nothing_for_a_missing_email_claim(self):
        """No ``email`` claim must forward an empty email, not something else.

        The adapter fills ``identity.username`` from ``cognito:username`` or the
        ``sub`` when there is no ``email`` claim, so a fallback to it can forward a
        value that is not an email address. The processor would then query
        ``EmailIndex`` with an identifier no user row carries, get an empty page,
        and read it as "this caller has no restriction" — an unresolvable caller
        silently promoted to an unrestricted one.

        The ``sub`` travels in its own slot, which is not a substitution: it is put
        only to the pointer key space, and a caller whose ``sub`` no row records is
        denied rather than read as unrestricted.
        """
        import index

        forwarded = index._forwarded_identity(
            {
                "identity": {
                    "username": "d47cb94a-1c2e-4f3a-9b8d-0e1f2a3b4c5d",
                    "sub": "d47cb94a-1c2e-4f3a-9b8d-0e1f2a3b4c5d",
                    "claims": {
                        "sub": "d47cb94a-1c2e-4f3a-9b8d-0e1f2a3b4c5d",
                        "username": "someone",
                        "cognito:groups": ["Author"],
                    },
                }
            }
        )
        assert forwarded == {
            "claims": {
                "email": "",
                "sub": "d47cb94a-1c2e-4f3a-9b8d-0e1f2a3b4c5d",
                "cognito:groups": ["Author"],
            }
        }
        # And NOT None: an identity that exists but carries no email is not the
        # same as no identity, which the processor reads as "stand the check down".
        assert forwarded is not None

    @pytest.mark.unit
    def test_forwarded_identity_denies_on_a_non_dict_identity(self):
        """An unreadable identity must deny, not become the stand-down marker.

        ``None`` tells the processor the transport verified nobody, and it proceeds
        unrestricted. Mapping an identity of the wrong type to ``None`` would be
        the mirror of the missing-email fallback: an unusable identity promoted to
        an unrestricted caller. The processor maps this same shape to a denial, so
        the producer must too.
        """
        import index

        assert index._forwarded_identity({"identity": "not-a-dict"}) == {
            "claims": {"email": "", "sub": "", "cognito:groups": []}
        }
        assert index._forwarded_identity({"identity": ["also", "wrong"]}) == {
            "claims": {"email": "", "sub": "", "cognito:groups": []}
        }
        # Only an explicit null is the stand-down marker.
        assert index._forwarded_identity({"identity": None}) is None

    @pytest.mark.unit
    def test_missing_s3uri_raises(self):
        import index

        table = MagicMock()
        table.get_item.return_value = {}
        dyn = MagicMock()
        dyn.Table.return_value = table

        with (
            patch.object(index, "_dynamodb", dyn),
            patch.object(index, "_lambda", MagicMock()),
            pytest.raises(Exception, match="s3Uri is required"),
        ):
            index.handler(
                _make_event({"sessionId": "s-1", "prompt": "hi", "method": "chat"}),
                None,
            )


class TestResolverProcessorPassthrough:
    @pytest.mark.unit
    def test_assistant_stream_passes_through_without_invoking_processor(self):
        import index

        lam = MagicMock()
        dyn = MagicMock()
        with (
            patch.object(index, "_dynamodb", dyn),
            patch.object(index, "_lambda", lam),
        ):
            result = index.handler(
                _make_event(
                    {
                        "sessionId": "s-1",
                        "prompt": "",
                        "method": "assistant_stream",
                        "content": "Hello",
                        "status": "STREAMING",
                        "role": "assistant",
                        "isProcessing": True,
                    },
                    sub=None,  # IAM/system call, no Cognito identity
                )
                | {"identity": None},
                None,
            )

        # No invoke, no put_item
        lam.invoke.assert_not_called()

        assert result["method"] == "assistant_stream"
        assert result["content"] == "Hello"
        assert result["status"] == "STREAMING"
        assert result["role"] == "assistant"
        assert result["isProcessing"] is True

    @pytest.mark.unit
    def test_assistant_final_default_is_processing_false(self):
        import index

        # When the processor publishes a terminal event without explicitly
        # passing isProcessing, the resolver should default it to False so the
        # UI knows the bubble is done.
        lam = MagicMock()
        dyn = MagicMock()
        with (
            patch.object(index, "_dynamodb", dyn),
            patch.object(index, "_lambda", lam),
        ):
            result = index.handler(
                _make_event(
                    {
                        "sessionId": "s-1",
                        "prompt": "",
                        "method": "assistant_final",
                        "content": "answer",
                        "status": "COMPLETE",
                    },
                    sub=None,
                )
                | {"identity": None},
                None,
            )

        assert result["isProcessing"] is False


class TestResolverProcessorPassthroughOwnership:
    """A pass-through carrying a user identity is held to the session-owner rule
    before anything is published, and never registers an id."""

    _ARGS = {
        "sessionId": "s-1",
        "prompt": "",
        "method": "assistant_final",
        "content": "answer",
        "status": "COMPLETE",
    }

    def _run(self, index, table, event):
        dyn = MagicMock()
        dyn.Table.return_value = table
        lam = MagicMock()
        with patch.object(index, "_dynamodb", dyn), patch.object(index, "_lambda", lam):
            result = index.handler(event, None)
        lam.invoke.assert_not_called()
        return result

    @pytest.mark.unit
    @pytest.mark.parametrize(
        "method",
        ["assistant_status", "assistant_stream", "assistant_final", "assistant_error"],
    )
    def test_another_users_session_is_refused(self, method):
        import index

        table = MagicMock()
        table.get_item.return_value = {"Item": {"sessionId": "s-1", "ownerSub": "a"}}
        with pytest.raises(PermissionError, match="another user"):
            self._run(
                index,
                table,
                _make_event(dict(self._ARGS, method=method), sub="someone-else"),
            )

    @pytest.mark.unit
    def test_an_unowned_session_is_refused_and_not_registered(self):
        import index

        table = MagicMock()
        table.get_item.return_value = {}
        table.query.return_value = {"Items": []}
        with pytest.raises(PermissionError, match="another user"):
            self._run(index, table, _make_event(dict(self._ARGS)))
        table.put_item.assert_not_called()

    @pytest.mark.unit
    def test_an_earlier_ownership_record_is_not_turned_into_an_owner_record(
        self, monkeypatch
    ):
        """A chat turn registers a caller the earlier table names; a pass-through
        claims nothing, so it is refused and writes no owner record."""
        import index

        monkeypatch.setattr(index, "SESSIONS_TABLE", "earlier-sessions")
        owners, earlier, messages = MagicMock(), MagicMock(), MagicMock()
        owners.get_item.return_value = {}
        earlier.get_item.return_value = {
            "Item": {"sessionId": "s-1", "ownerSub": "caller-sub"}
        }
        messages.query.return_value = {"Items": [{"PK": "s-1"}]}
        tables = {
            index.OWNERS_TABLE: owners,
            "earlier-sessions": earlier,
            index.MESSAGES_TABLE: messages,
        }
        dyn = MagicMock()
        dyn.Table.side_effect = lambda name: tables[name]
        with (
            patch.object(index, "_dynamodb", dyn),
            patch.object(index, "_lambda", MagicMock()),
            pytest.raises(PermissionError, match="another user"),
        ):
            index.handler(_make_event(dict(self._ARGS)), None)
        owners.put_item.assert_not_called()
        owners.update_item.assert_not_called()

    @pytest.mark.unit
    def test_an_identity_without_a_sub_is_refused(self):
        import index

        with pytest.raises(PermissionError, match="cannot be verified"):
            self._run(index, MagicMock(), _make_event(dict(self._ARGS), sub=""))

    @pytest.mark.unit
    def test_the_owner_is_passed_through(self):
        import index

        table = MagicMock()
        table.get_item.return_value = {
            "Item": {"sessionId": "s-1", "ownerSub": "caller-sub"}
        }
        result = self._run(index, table, _make_event(dict(self._ARGS)))
        assert result["content"] == "answer"
        assert result["isProcessing"] is False


class TestResolverOwnership:
    @pytest.mark.unit
    def test_different_user_rejected(self):
        import index

        table = MagicMock()
        table.get_item.return_value = {
            "Item": {"sessionId": "s-1", "ownerSub": "owner-a"}
        }
        dyn = MagicMock()
        dyn.Table.return_value = table

        with (
            patch.object(index, "_dynamodb", dyn),
            patch.object(index, "_lambda", MagicMock()),
            pytest.raises(Exception, match="Unauthorized"),
        ):
            index.handler(
                _make_event(
                    {
                        "sessionId": "s-1",
                        "prompt": "hi",
                        "s3Uri": "uploads/x.pdf",
                        "method": "chat",
                    },
                    sub="attacker",
                ),
                None,
            )


class TestResolverOwnerRegistry:
    """The refusals the owner registry adds, each of which must deny the turn."""

    _ARGS = {
        "sessionId": "s-1",
        "prompt": "hi",
        "s3Uri": "uploads/x.pdf",
        "method": "chat",
    }

    def _run(self, index, table, event):
        dyn = MagicMock()
        dyn.Table.return_value = table
        lam = MagicMock()
        with patch.object(index, "_dynamodb", dyn), patch.object(index, "_lambda", lam):
            index.handler(event, None)
        return lam

    @pytest.mark.unit
    def test_an_unconfigured_owner_table_refuses(self, monkeypatch):
        import index

        monkeypatch.setattr(index, "OWNERS_TABLE", "")
        with pytest.raises(PermissionError, match="cannot be verified"):
            self._run(index, MagicMock(), _make_event(dict(self._ARGS)))

    @pytest.mark.unit
    def test_a_caller_with_no_sub_refuses(self):
        import index

        event = _make_event(dict(self._ARGS))
        event["identity"] = {"username": "x", "claims": {"email": "x@example.com"}}
        with pytest.raises(PermissionError, match="cannot be verified"):
            self._run(index, MagicMock(), event)

    @pytest.mark.unit
    def test_a_lookup_error_refuses_rather_than_failing_open(self):
        import index
        from botocore.exceptions import ClientError

        table = MagicMock()
        table.get_item.side_effect = ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException"}}, "GetItem"
        )
        with pytest.raises(PermissionError, match="cannot be verified"):
            self._run(index, table, _make_event(dict(self._ARGS)))

    @pytest.mark.unit
    def test_an_id_with_history_and_no_owner_needs_the_earlier_ownership_row(self):
        import index

        table = MagicMock()
        table.query.return_value = {"Items": [{"PK": "s-1"}]}
        # No owner recorded, and the earlier table names someone else.
        table.get_item.side_effect = [
            {},
            {"Item": {"sessionId": "s-1", "ownerSub": "owner-a"}},
        ]
        with pytest.raises(PermissionError, match="another user"):
            self._run(index, table, _make_event(dict(self._ARGS)))
        table.put_item.assert_not_called()

    @pytest.mark.unit
    def test_the_earlier_ownership_row_registers_its_owner(self):
        import index

        table = MagicMock()
        table.get_item.side_effect = [
            {},
            {"Item": {"sessionId": "s-1", "ownerSub": "caller-sub"}},
        ]
        lam = self._run(index, table, _make_event(dict(self._ARGS)))
        assert table.put_item.call_args.kwargs["Item"]["ownerSub"] == "caller-sub"
        lam.invoke.assert_called_once()

    @pytest.mark.unit
    def test_an_identity_less_invocation_is_not_checked(self):
        import index

        event = {"arguments": dict(self._ARGS), "identity": None}
        table = MagicMock()
        lam = self._run(index, table, event)
        table.get_item.assert_not_called()
        lam.invoke.assert_called_once()
