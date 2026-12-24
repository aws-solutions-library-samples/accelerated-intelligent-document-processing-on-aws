# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every review and Test Studio Inbox notice carries a message key the web UI words.

The server stores each notice's English ``title`` and ``body`` and, beside them, a
``message_key`` and its ``message_args``; the web UI words the key in the reader's
language (``src/ui/src/components/inbox/server-messages.ts``). The two sides are held
together by one fixture, ``server-messages.fixture.json`` next to the UI's tests: this
suite asserts it is exactly what the notices send today, one entry per message key, and
the UI suite asserts that its English wording of each entry is the stored English.

Regenerate the fixture after changing a notice::

    IDP_WRITE_SERVER_MESSAGE_FIXTURE=1 pytest tests/unit/review_queues/test_server_message_keys.py
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from idp_common import mcp_credentials, notifications
from idp_common.review_queues import notify as review_notify
from idp_common.review_queues import testset_docs
from idp_common.review_queues.bulk_jobs import job_view
from idp_common.review_queues.models import QueueRef, ReviewItemRecord

from ._case_item import KEY as CASE_KEY
from ._case_item import case_subject

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[5]
FIXTURE = REPO / "src/ui/src/components/inbox/__tests__/server-messages.fixture.json"


def _item(**overrides):
    fields = dict(
        doc_key="batch/invoice 7.pdf",
        cycle_id="c1",
        profile="profile-a",
        queue="Escalation",
        state="open",
        version=3,
        enqueued_at="2026-12-24T00:00:00.000Z",
        enqueued_at_ms=1,
        owner_email="ann@example.com",
        owner_key="ann@example.com",
        lease_expires_at_ms=500,
        claimed_at_ms=400,
    )
    fields.update(overrides)
    return ReviewItemRecord(**fields)


def _job(**kw):
    return job_view(
        {
            "JobId": "brj-" + "c" * 24,
            "Status": "SUCCEEDED",
            "Mode": "SELECTED",
            "Kind": "ASYNC",
            "Reason": "Duplicate document",
            "RequesterKey": "rev@x",
            "Total": 7,
            "Processed": 6,
            "Counts": {"SKIPPED": 5},
            "CreatedAt": "2026-01-01T00:00:00.000Z",
            **kw,
        }
    )


_DOC = {
    "objectKey": "tests/w2-0001.pdf",
    "testSetId": "w2-set",
    "assignedTo": "ann@example.com",
    "assignedAt": "2026-12-24T00:00:00Z",
}

_MCP_ROW = {
    "clientId": "4abc0def1ghi2jkl3mno4pqr5s",
    "name": "claims-bot",
    "expiresAt": "2027-01-07T00:00:00Z",
}

#: Every notice, sent once for each wording it has.
SENDS = [
    lambda: review_notify.queue_items_waiting(
        type("S", (), {"try_announce": lambda self, ref, now: True})(),
        QueueRef(profile="profile-a", queue="Escalation"),
        (["Annotator"], []),
        0,
    ),
    lambda: review_notify.item_reassigned(_item(), "bob@example.com"),
    *[
        (lambda r: lambda: review_notify.claim_released(_item(), "bob@example.com", r))(
            reason
        )
        for reason in (
            "force_release",
            "move",
            "reprocessed",
            "reassign",
            "take_over",
            "skipped",
            "something_new",
        )
    ],
    lambda: review_notify.claim_expiring(_item()),
    lambda: review_notify.claim_expired(_item()),
    lambda: review_notify.task_reminder(_item()),
    lambda: review_notify.task_reminder(_item(doc_key=CASE_KEY, case=case_subject())),
    lambda: review_notify.bulk_job_finished(_job()),
    lambda: review_notify.bulk_job_finished(_job(Counts={"SKIPPED": 5, "FAILED": 1})),
    lambda: review_notify.bulk_job_finished(
        _job(Counts={"SKIPPED": 4, "FAILED": 1, "NOT_ATTEMPTED": 1})
    ),
    lambda: review_notify.bulk_job_finished(_job(Status="CANCELLED")),
    lambda: review_notify.bulk_job_finished(_job(Status="FAILED")),
    lambda: review_notify.bulk_job_finished(
        _job(Status="FAILED", Error="role_revoked")
    ),
    lambda: testset_docs.notify_assigned(dict(_DOC), "admin@example.com"),
    lambda: testset_docs.notify_assigned(dict(_DOC), ""),
    lambda: testset_docs.notify_unassigned(dict(_DOC)),
    lambda: testset_docs.notify_reminder(dict(_DOC)),
    # Not a review notice, but on the same fixture so the web UI words it too.
    lambda: notifications.notify(
        type_id="mcp.credential_expiring",
        **mcp_credentials.expiry_notice(_MCP_ROW),
        users=["owner@example.com"],
    ),
]


def _sent() -> list[dict]:
    out = []
    with (
        patch("idp_common.review_queues.notify.notify") as review,
        patch("idp_common.notifications.notify") as test_studio,
    ):
        for send in SENDS:
            send()
    for call in [*review.call_args_list, *test_studio.call_args_list]:
        kw = call.kwargs
        out.append(
            {
                "messageKey": kw.get("message_key"),
                "messageArgs": kw.get("message_args"),
                "title": kw["title"],
                "body": kw["body"],
            }
        )
    return out


def test_every_notice_carries_a_message_key_and_its_arguments():
    sent = _sent()
    assert len(sent) == len(SENDS)
    for entry in sent:
        assert entry["messageKey"], entry
        assert isinstance(entry["messageArgs"], dict), entry
        for value in entry["messageArgs"].values():
            assert isinstance(value, (str, int)), entry


def test_the_ui_fixture_is_what_the_notices_send():
    sent = _sent()
    if os.environ.get("IDP_WRITE_SERVER_MESSAGE_FIXTURE"):
        FIXTURE.write_text(json.dumps(sent, indent=2, ensure_ascii=False) + "\n")
    assert json.loads(FIXTURE.read_text()) == sent, (
        "the notices changed: regenerate the fixture (see this module's docstring) "
        "and word any new message key in server-messages.ts"
    )


def test_every_notice_function_is_sent_here():
    """Each function of the two notice modules that posts a notice is in ``SENDS``,
    so a notice added later cannot stay unbound to the fixture (and so to the UI)."""
    import ast
    import inspect

    posting = set()
    for module in (review_notify, testset_docs):
        tree = ast.parse(inspect.getsource(module))
        for node in tree.body:
            if not isinstance(node, ast.FunctionDef) or node.name.startswith("_"):
                continue
            calls = {
                c.func.id
                for c in ast.walk(node)
                if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
            }
            if "_post" in calls:
                posting.add((module.__name__, node.name))
    called = set()
    with (
        patch("idp_common.review_queues.notify.notify"),
        patch("idp_common.notifications.notify"),
    ):
        spies = []
        for module_name, name in sorted(posting):
            module = sys.modules[module_name]
            original = getattr(module, name)

            def spy(*a, _n=(module_name, name), _f=original, **k):
                called.add(_n)
                return _f(*a, **k)

            spies.append(patch.object(module, name, spy))
        for spy_patch in spies:
            spy_patch.start()
        try:
            for send in SENDS:
                send()
        finally:
            for spy_patch in spies:
                spy_patch.stop()
    assert posting - called == set()


def test_an_unknown_release_reason_keeps_its_generic_wording():
    with patch("idp_common.review_queues.notify.notify") as sent:
        review_notify.claim_released(_item(), "bob@example.com", "something_new")
    kw = sent.call_args.kwargs
    assert kw["message_key"] == "review.claimReleased.ended"
    assert kw["body"] == "Your claim ended. Your draft is kept."
