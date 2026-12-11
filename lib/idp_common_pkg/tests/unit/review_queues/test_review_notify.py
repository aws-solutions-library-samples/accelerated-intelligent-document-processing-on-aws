# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Review-queue Inbox notices: who receives them, how they are chunked, and that a
failed notice never fails the claim, disposition or sweep that sent it."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from idp_common.notifications.links import (
    case_item_link,
    document_edit_link,
    validate_link,
)
from idp_common.notifications.models import MAX_GROUPS, MAX_USERS
from idp_common.review_queues import notify as review_notify
from idp_common.review_queues.models import QueueRef, ReviewItemRecord

from ._case_item import KEY as CASE_KEY
from ._case_item import case_subject

NOTIFY = "idp_common.review_queues.notify.notify"


def _item(**overrides):
    fields = dict(
        doc_key="batch/2026/invoice 7.pdf",
        cycle_id="c1",
        profile="profile-a",
        queue="Escalation",
        state="open",
        version=3,
        enqueued_at="2026-10-18T00:00:00.000Z",
        enqueued_at_ms=1,
        owner_email="ann@example.com",
        owner_key="RT#ann@example.com",
        lease_expires_at_ms=500,
        claimed_at_ms=400,
    )
    fields.update(overrides)
    return ReviewItemRecord(**fields)


#: The notices about one item: (send, type id, idempotency key).
NOTICES = [
    (
        lambda i: review_notify.item_reassigned(i, "bob@example.com"),
        "review.item_reassigned",
        "review-reassign:c1#3",
    ),
    (
        lambda i: review_notify.claim_released(i, "bob@example.com", "move"),
        "review.claim_released",
        "review-release:c1#3",
    ),
    (
        review_notify.claim_expiring,
        "review.claim_expiring",
        "review-lease-warn:c1:500",
    ),
    (
        review_notify.claim_expired,
        "review.claim_expired",
        "review-lease-expired:c1:500",
    ),
    (
        review_notify.task_reminder,
        "review.task_reminder",
        "review-task-reminder:c1:400",
    ),
]


@pytest.mark.unit
class TestPost:
    def test_dedupes_and_lowercases_users_and_drops_empty_entries(self):
        with patch(NOTIFY) as sent:
            calls = review_notify._post(
                type_id="t",
                title="x",
                body="y",
                link="/l",
                users=[" Ann@Example.com", "ann@example.com", ""],
                groups=["Admin", "Admin", ""],
            )
        assert calls == 2
        assert sent.call_args_list[0].kwargs["users"] == ["ann@example.com"]
        assert sent.call_args_list[1].kwargs["groups"] == ["Admin"]
        assert all(
            c.kwargs["source"] == review_notify.SOURCE for c in sent.call_args_list
        )

    def test_chunks_recipients_to_the_service_limits(self):
        users = [f"u{i}@example.com" for i in range(MAX_USERS + 1)]
        groups = [f"g{i}" for i in range(MAX_GROUPS + 1)]
        with patch(NOTIFY) as sent:
            calls = review_notify._post(
                type_id="t", title="x", body="y", link="/l", users=users, groups=groups
            )
        assert calls == 4
        sizes = [
            (len(c.kwargs["users"]), len(c.kwargs["groups"]))
            for c in sent.call_args_list
        ]
        assert sizes == [(MAX_USERS, 0), (1, 0), (0, MAX_GROUPS), (0, 1)]

    def test_no_recipients_sends_nothing(self):
        with patch(NOTIFY) as sent:
            assert review_notify._post(type_id="t", title="x", body="y", link="/l") == 0
        sent.assert_not_called()

    def test_a_failing_notice_is_counted_and_never_raised(self):
        with (
            patch(NOTIFY, side_effect=RuntimeError("inbox down")),
            patch("idp_common.metrics.put_metric") as metric,
        ):
            calls = review_notify._post(
                type_id="t", title="x", body="y", link="/l", users=["a@example.com"]
            )
        assert calls == 1
        metric.assert_called_once_with("ReviewNoticeFailures", 1)


@pytest.mark.unit
class TestNotices:
    def test_item_links_open_the_document_edit_page(self):
        assert document_edit_link("a/b c.pdf") == "/documents/a%2Fb%20c.pdf/edit"
        assert not hasattr(review_notify, "review_item_link")

    def test_queue_items_waiting_is_debounced_by_the_store(self):
        ref = QueueRef(profile="profile-a", queue="default")
        members = (["Annotator"], ["ann@example.com"])
        store = SimpleNamespace(try_announce=lambda ref, now_ms: False)
        with patch(NOTIFY) as sent:
            assert review_notify.queue_items_waiting(store, ref, members, 0) is False
            sent.assert_not_called()
            store.try_announce = lambda ref, now_ms: True
            assert review_notify.queue_items_waiting(store, ref, members, 0) is True
        assert sent.call_args.kwargs["dedupe_key"] == "review-queue:profile-a#default"

    def test_queue_items_waiting_survives_a_failing_debounce(self):
        def boom(ref, now_ms):
            raise RuntimeError("ddb")

        store = SimpleNamespace(try_announce=boom)
        ref = QueueRef(profile="p", queue="q")
        with patch(NOTIFY) as sent, patch("idp_common.metrics.put_metric"):
            assert (
                review_notify.queue_items_waiting(store, ref, ([], ["a@x.com"]), 0)
                is False
            )
        sent.assert_not_called()
        # Nobody to tell: nothing is even attempted.
        assert review_notify.queue_items_waiting(store, ref, ([], []), 0) is False

    @pytest.mark.parametrize(("send", "type_id", "key"), NOTICES)
    def test_each_notice_names_the_document_and_is_idempotent(self, send, type_id, key):
        with patch(NOTIFY) as sent:
            send(_item())
        kwargs = sent.call_args.kwargs
        assert kwargs["type_id"] == type_id
        assert kwargs["idempotency_key"] == key
        assert kwargs["title"].startswith("invoice 7.pdf")
        assert kwargs["link"] == document_edit_link("batch/2026/invoice 7.pdf")

    @pytest.mark.parametrize(("send", "type_id", "key"), NOTICES)
    def test_a_case_item_notice_names_its_case_and_links_its_page(
        self, send, type_id, key
    ):
        title = case_subject().title
        with patch(NOTIFY) as sent:
            send(_item(doc_key=CASE_KEY, case=case_subject()))
        kwargs = sent.call_args.kwargs
        assert (kwargs["type_id"], kwargs["idempotency_key"]) == (type_id, key)
        assert kwargs["title"].startswith(title)
        assert CASE_KEY not in kwargs["title"] + kwargs["body"]
        if type_id in ("review.item_reassigned", "review.task_reminder"):
            assert f"**{title}**" in kwargs["body"]
        assert kwargs["link"] == case_item_link(CASE_KEY)

    def test_a_reminder_asks_for_answers_on_a_case_item(self):
        with patch(NOTIFY) as sent:
            review_notify.task_reminder(_item())
            review_notify.task_reminder(_item(doc_key=CASE_KEY, case=case_subject()))
        document, case = (c.kwargs["body"] for c in sent.call_args_list)
        assert document.endswith("Annotate and complete it from My Work › Tasks.")
        assert case.endswith("still open. Answer it from My Work › Tasks.")

    def test_a_case_item_link_is_an_internal_route_to_its_page(self):
        link = case_item_link(CASE_KEY)
        assert link == "/review-queues/cases/" + CASE_KEY.replace("#", "%23")
        assert validate_link(link) == link

    def test_owner_notices_need_an_owner(self):
        with patch(NOTIFY) as sent:
            for send in (
                review_notify.claim_expiring,
                review_notify.claim_expired,
                review_notify.task_reminder,
            ):
                send(_item(owner_email=None))
        sent.assert_not_called()

    def test_a_skipped_review_says_the_document_completes_without_the_draft(self):
        with patch(NOTIFY) as sent:
            review_notify.claim_released(_item(), "bob@example.com", "skipped")
        body = sent.call_args.kwargs["body"]
        assert body == (
            "The review was skipped; the document completes with its machine results."
        )
        assert sent.call_args.kwargs["users"] == ["bob@example.com"]

    def test_there_is_no_removed_notice(self):
        # Remove from queue is gone (Skip review replaced it): no branch names it.
        source = Path(review_notify.__file__).read_text()
        assert '"removed"' not in source and "removed the document" not in source

    def test_a_take_over_says_an_admin_carries_on_from_the_draft(self):
        with patch(NOTIFY) as sent:
            review_notify.claim_released(_item(), "bob@example.com", "take_over")
        body = sent.call_args.kwargs["body"]
        assert body == (
            "An Admin took over the item to finish it. Your draft stays with it."
        )
        assert sent.call_args.kwargs["users"] == ["bob@example.com"]

    def test_an_unknown_release_reason_still_says_the_draft_is_kept(self):
        with patch(NOTIFY) as sent:
            review_notify.claim_released(_item(), "bob@example.com", "something-new")
        assert sent.call_args.kwargs["body"] == "Your claim ended. Your draft is kept."


@pytest.mark.unit
class TestBulkJobFinished:
    def _job(self, **kw):
        from idp_common.review_queues.bulk_jobs import job_view

        meta = {
            "JobId": "brj-" + "c" * 24,
            "Status": "SUCCEEDED",
            "Mode": "SELECTED",
            "Kind": "ASYNC",
            "Reason": "Duplicate document",
            "RequesterKey": "rev@x",
            "Total": 3,
            "Processed": 3,
            "Counts": {"SKIPPED": 3},
            "CreatedAt": "2026-01-01T00:00:00.000Z",
            **kw,
        }
        return job_view(meta)

    def test_the_requester_is_told_with_a_link_to_the_job(self):
        from idp_common.notifications.links import bulk_job_link

        job = self._job()
        with patch(NOTIFY) as sent:
            review_notify.bulk_job_finished(job)
        kwargs = sent.call_args.kwargs
        assert kwargs["type_id"] == "review.bulk_job_finished"
        assert kwargs["users"] == ["rev@x"]
        assert (
            kwargs["link"] == bulk_job_link(job.job_id) == f"/my-work/jobs/{job.job_id}"
        )
        assert kwargs["severity"] == "info"
        assert kwargs["dedupe_key"] == f"bulk-job-{job.job_id}"
        assert "3 skipped of 3" in kwargs["title"]

    def test_failures_raise_the_severity(self):
        with patch(NOTIFY) as sent:
            review_notify.bulk_job_finished(
                self._job(Counts={"SKIPPED": 2, "RESUBMIT_FAILED": 1})
            )
        assert sent.call_args.kwargs["severity"] == "warning"
        with patch(NOTIFY) as sent:
            review_notify.bulk_job_finished(self._job(Status="FAILED", Error="boom"))
        assert sent.call_args.kwargs["title"] == "Bulk Skip All Reviews failed"
