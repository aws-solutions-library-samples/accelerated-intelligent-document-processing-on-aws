# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Bulk Skip All Reviews async jobs: the worker step, on moto."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from idp_common.review_queues import bulk_jobs
from idp_common.review_queues import keys as rkeys
from idp_common.review_queues.bulk_jobs import job_view
from idp_common.review_queues.bulk_models import (
    DEFER_SECONDS,
    MAX_JOB_DOCS,
    BulkOutcome,
    BulkSkipRequest,
    DocumentOutcome,
    JobStatus,
)
from idp_common.review_queues.exceptions import ReviewValidationError

from ._bulk_env import ADMIN, REASON, REV, SCOPED, make_env

T0 = datetime(2026, 3, 1, tzinfo=timezone.utc)
T1 = datetime(2026, 3, 31, tzinfo=timezone.utc)
PLENTY = lambda: 800.0  # noqa: E731 - seconds left in the invocation


@pytest.fixture
def env(review_table):
    return make_env(review_table)


def _job(env, caller, keys):
    for k in keys:
        env.doc(k, HITLStatus="Review Pending")
    result = env.service.submit(
        caller,
        BulkSkipRequest(mode="SELECTED", object_keys=list(keys), reason=REASON),
    )
    assert result.run_mode == "ASYNC"
    return result.job_id, env.sent[-1][1]


def _meta(env, job_id):
    return env.jobs.get(job_id)


def _rows(env, job_id):
    return env.jobs.client.query(
        "PK = :pk", None, {":pk": rkeys.bulk_job_pk(job_id)}, 1000, None
    )["Items"]


@pytest.mark.unit
class TestWorkerStep:
    def test_a_selected_job_runs_to_completion_across_pages(self, env):
        keys = [f"d{i:02d}.pdf" for i in range(30)]
        job_id, wake = _job(env, REV, keys)
        assert env.service.run_job_step(job_id, wake, PLENTY) is None
        view = job_view(_meta(env, job_id))
        assert view.status is JobStatus.SUCCEEDED and view.processed == 30
        assert {c.outcome: c.count for c in view.counts}[BulkOutcome.SKIPPED] == 30
        assert all(env.status(k) == "Review Skipped" for k in keys)
        # The lock is released.
        assert env.jobs.acquire_lock("brj-" + "1" * 24, 0)

    def test_a_page_processed_twice_counts_once(self, env):
        job_id, wake = _job(env, REV, [f"d{i}.pdf" for i in range(7)])
        env.service.run_job_step(job_id, wake, PLENTY)
        env.jobs.update(
            job_id, {"Status": "RUNNING", "NextPage": 0}, removes=("FinishedAt",)
        )
        env.service.run_job_step(job_id, wake, PLENTY)
        view = job_view(_meta(env, job_id))
        assert view.processed == 7

    def test_a_result_is_recorded_and_counted_once(self, env):
        job_id, _wake = _job(env, REV, [f"d{i}.pdf" for i in range(7)])
        result = DocumentOutcome(object_key="d0.pdf", outcome=BulkOutcome.SKIPPED)
        assert env.jobs.record_result(job_id, result, 0) is True
        assert env.jobs.record_result(job_id, result, 0) is False
        assert job_view(_meta(env, job_id)).processed == 1

    def test_a_stale_wake_up_is_dropped(self, env):
        job_id, _wake = _job(env, REV, [f"d{i}.pdf" for i in range(7)])
        assert env.service.run_job_step(job_id, "not-the-token", PLENTY) is None
        assert job_view(_meta(env, job_id)).status is JobStatus.QUEUED

    def test_another_running_job_defers_this_one(self, env):
        job_id, wake = _job(env, REV, [f"d{i}.pdf" for i in range(7)])
        assert env.jobs.acquire_lock("brj-" + "2" * 24, 10**15)
        assert env.service.run_job_step(job_id, wake, PLENTY) == DEFER_SECONDS
        assert job_view(_meta(env, job_id)).status is JobStatus.QUEUED

    def test_a_job_waiting_behind_another_is_not_stalled(self, env):
        job_id, wake = _job(env, REV, [f"d{i}.pdf" for i in range(7)])
        assert env.jobs.acquire_lock("brj-" + "2" * 24, 10**15)
        later = datetime.now(timezone.utc) + timedelta(hours=1)
        env.service.clock = lambda: later
        assert env.service.run_job_step(job_id, wake, PLENTY) == DEFER_SECONDS
        view = job_view(_meta(env, job_id), later)
        assert (view.status, view.stalled) == (JobStatus.QUEUED, False)

    def test_a_deep_document_queue_defers_the_step(self, review_table):
        env = make_env(review_table, queue_depth=lambda: 1000)
        job_id, wake = _job(env, REV, [f"d{i}.pdf" for i in range(7)])
        assert env.service.run_job_step(job_id, wake, PLENTY) == DEFER_SECONDS
        assert job_view(_meta(env, job_id)).processed == 0

    def test_out_of_time_continues_from_the_next_page(self, env):
        job_id, wake = _job(env, REV, [f"d{i:02d}.pdf" for i in range(30)])
        left = iter([800.0, 10.0])
        assert env.service.run_job_step(job_id, wake, lambda: next(left)) == 0
        assert job_view(_meta(env, job_id)).processed == 25
        env.service.schedule(job_id, 0)
        assert env.service.run_job_step(job_id, env.sent[-1][1], PLENTY) is None
        assert job_view(_meta(env, job_id)).processed == 30

    def test_a_revoked_scope_fails_the_job(self, review_table):
        env = make_env(review_table, scope_resolver=lambda meta: ["other"])
        env.doc("p.pdf", HITLStatus="Review Pending")
        request = BulkSkipRequest(
            mode="PROFILE",
            profile="claims",
            submitted_from=T0,
            submitted_to=T1,
            reason=REASON,
        )
        result = env.service.create_job(SCOPED, request, "brj-" + "b" * 24, 5)
        assert env.service.run_job_step(result.job_id, env.sent[-1][1], PLENTY) is None
        view = job_view(_meta(env, result.job_id))
        assert (view.status, view.error) == (JobStatus.FAILED, "scope_revoked")

    def test_fail_job_releases_the_lock_and_notifies(self, review_table):
        notifier = MagicMock()
        env = make_env(review_table, notifier=notifier)
        job_id, _ = _job(env, REV, [f"d{i}.pdf" for i in range(7)])
        env.jobs.acquire_lock(job_id, 0)
        env.service.fail_job(job_id, "dead_lettered")
        view = job_view(_meta(env, job_id))
        assert (view.status, view.error) == (JobStatus.FAILED, "dead_lettered")
        notifier.assert_called_once()
        assert env.jobs.acquire_lock("brj-" + "3" * 24, 0)

    def test_stalled_is_computed_from_the_heartbeat(self, env):
        job_id, _ = _job(env, REV, [f"d{i}.pdf" for i in range(7)])
        meta = _meta(env, job_id)
        assert job_view(meta).stalled is False
        later = datetime.now(timezone.utc) + timedelta(hours=1)
        assert job_view(meta, later).stalled is True

    def test_results_page_and_filter(self, env):
        keys = [f"d{i}.pdf" for i in range(7)]
        job_id, wake = _job(env, REV, keys)
        env.doc("d0.pdf", HITLStatus="Review Completed")
        env.service.run_job_step(job_id, wake, PLENTY)
        page = env.service.get_job(REV, job_id, outcome="ALREADY_FINISHED")
        assert [r.object_key for r in page.results] == ["d0.pdf"]
        first = env.service.get_job(REV, job_id, limit=3)
        assert len(first.results) == 3 and first.next_token

    def test_lists_are_per_requester_and_all_for_admins(self, env):
        _job(env, REV, [f"r{i}.pdf" for i in range(7)])
        _job(env, SCOPED, [f"s{i}.pdf" for i in range(7)])
        assert len(env.service.list_jobs(REV).jobs) == 1
        assert len(env.service.list_jobs(ADMIN).jobs) == 2


@pytest.mark.unit
class TestSealedJobTokens:
    def test_job_results_page_with_a_sealed_token(self, env):
        keys = [f"d{i}.pdf" for i in range(7)]
        job_id, wake = _job(env, REV, keys)
        env.service.run_job_step(job_id, wake, PLENTY)
        seen, token = [], None
        for _ in range(10):
            page = env.service.get_job(REV, job_id, limit=3, next_token=token)
            seen.extend(r.object_key for r in page.results)
            token = page.next_token
            if token is None:
                break
            assert token.startswith("pt1.")
            assert not any(k in token for k in keys)
            assert "BRJOB#" not in token and "R#" not in token
        assert sorted(seen) == sorted(keys)

    def test_a_results_token_is_refused_for_another_job_or_outcome(self, env):
        job_id, wake = _job(env, REV, [f"d{i}.pdf" for i in range(7)])
        env.service.run_job_step(job_id, wake, PLENTY)
        other_id, other_wake = _job(env, REV, [f"e{i}.pdf" for i in range(7)])
        token = env.service.get_job(REV, job_id, limit=3).next_token
        assert token
        for kwargs in (
            {"job_id": other_id},
            {"job_id": job_id, "outcome": "SKIPPED"},
        ):
            with pytest.raises(ReviewValidationError) as refused:
                env.service.get_job(
                    REV,
                    kwargs["job_id"],
                    outcome=kwargs.get("outcome"),
                    limit=3,
                    next_token=token,
                )
            assert refused.value.code == "BAD_CURSOR"

    def test_a_job_list_position_that_is_not_a_list_entry_is_refused(self, env):
        """The sealed position is re-validated: only `<utc_iso>#brj-<24 hex>`."""
        token = rkeys.encode_cursor(
            {"sk": "BRJOBS#U#other#brj-" + "a" * 24},
            operation=bulk_jobs.OP_LIST_JOBS,
            principal=REV.reviewer_key,
            listing={"all": False},
        )
        with pytest.raises(ReviewValidationError) as refused:
            env.service.list_jobs(REV, limit=1, next_token=token)
        assert refused.value.code == "BAD_CURSOR"

    def test_the_job_list_token_is_refused_for_another_requester(self, env):
        for n in range(3):
            job_id, wake = _job(env, REV, [f"r{n}-{i}.pdf" for i in range(7)])
            env.service.run_job_step(job_id, wake, PLENTY)
        first = env.service.list_jobs(REV, limit=1)
        assert first.next_token and first.next_token.startswith("pt1.")
        # The full job ids hold a `#`-free 28-character string, which a random
        # ciphertext cannot reproduce by chance, unlike a short `brj-` prefix.
        for job in env.service.list_jobs(REV, limit=10).jobs:
            assert job.job_id not in first.next_token
        second = env.service.list_jobs(REV, limit=1, next_token=first.next_token)
        assert second.jobs and second.jobs[0].job_id != first.jobs[0].job_id
        with pytest.raises(ReviewValidationError) as refused:
            env.service.list_jobs(SCOPED, limit=1, next_token=first.next_token)
        assert refused.value.code == "BAD_CURSOR"


@pytest.mark.unit
class TestRequesterIssuedEmail:
    """A job keeps the requester's address as issued for the worker's re-check, and a
    non-Admin job recorded before that fails closed."""

    def test_a_job_records_the_issued_address_beside_the_display_address(self, env):
        caller = REV.model_copy(
            update={
                "email": "mixed.case@example.com",
                "issued_email": "Mixed.Case@Example.com",
            }
        )
        job_id, _ = _job(env, caller, [f"d{i}.pdf" for i in range(7)])
        meta = _meta(env, job_id)
        assert meta["RequesterIssuedEmail"] == "Mixed.Case@Example.com"
        assert meta["RequesterEmail"] == "mixed.case@example.com"
        # Always written, even when the transport verified no address.
        other, _ = _job(env, SCOPED, [f"s{i}.pdf" for i in range(7)])
        assert "RequesterIssuedEmail" in _meta(env, other)

    def _pre_fix_job(self, review_table, caller, seen):
        env = make_env(
            review_table, scope_resolver=lambda meta: seen.append(meta) or None
        )
        job_id, wake = _job(env, caller, [f"d{i}.pdf" for i in range(7)])
        env.jobs.update(job_id, {"Reason": REASON}, removes=("RequesterIssuedEmail",))
        return env, job_id, wake

    def test_a_non_admin_job_recorded_before_the_fix_fails_closed(
        self, review_table, caplog
    ):
        seen = []
        env, job_id, wake = self._pre_fix_job(review_table, REV, seen)
        with caplog.at_level("WARNING"):
            assert env.service.run_job_step(job_id, wake, PLENTY) is None
        view = job_view(_meta(env, job_id))
        assert (view.status, view.error) == (
            JobStatus.FAILED,
            bulk_jobs.JOB_ERROR_RESUBMIT_REQUIRED,
        )
        assert seen == [], "the scope must not be re-checked with the old address"
        assert view.processed == 0
        assert f"job_id={job_id} code=resubmit_required" in caplog.text
        assert "Rejecting bulk review job step" in caplog.text

    def test_an_admin_job_recorded_before_the_fix_still_runs(self, review_table):
        seen = []
        env, job_id, wake = self._pre_fix_job(review_table, ADMIN, seen)
        assert env.service.run_job_step(job_id, wake, PLENTY) is None
        view = job_view(_meta(env, job_id))
        assert view.status is JobStatus.SUCCEEDED and view.processed == 7


@pytest.mark.unit
class TestRequesterSub:
    def test_the_job_records_the_requester_sub_when_there_is_one(self, env):
        with_sub = REV.model_copy(update={"sub": "sub-1"})
        job_id, _ = _job(env, with_sub, [f"d{i}.pdf" for i in range(7)])
        assert _meta(env, job_id)["RequesterSub"] == "sub-1"
        other, _ = _job(env, SCOPED, [f"s{i}.pdf" for i in range(7)])
        assert "RequesterSub" not in _meta(env, other)


@pytest.mark.unit
class TestCancel:
    def test_a_queued_job_is_cancelled_and_never_starts(self, review_table):
        notifier = MagicMock()
        env = make_env(review_table, notifier=notifier)
        keys = [f"d{i}.pdf" for i in range(7)]
        job_id, wake = _job(env, REV, keys)
        view = env.service.cancel_job(REV, job_id)
        assert view.status is JobStatus.CANCELLED and view.finished_at
        notifier.assert_called_once()
        assert env.service.run_job_step(job_id, wake, PLENTY) is None
        assert job_view(_meta(env, job_id)).processed == 0
        assert all(env.status(k) == "Review Pending" for k in keys)

    def test_a_running_job_stops_before_its_next_page(self, env):
        keys = [f"d{i:02d}.pdf" for i in range(30)]
        job_id, wake = _job(env, REV, keys)
        left = iter([800.0, 10.0])
        assert env.service.run_job_step(job_id, wake, lambda: next(left)) == 0
        env.service.cancel_job(REV, job_id)
        env.service.schedule(job_id, 0)
        assert env.service.run_job_step(job_id, env.sent[-1][1], PLENTY) is None
        view = job_view(_meta(env, job_id))
        # The first page stays skipped; the second never runs.
        assert (view.status, view.processed) == (JobStatus.CANCELLED, 25)
        assert env.status("d29.pdf") == "Review Pending"
        assert env.jobs.acquire_lock("brj-" + "4" * 24, 0)

    def test_a_cancel_during_the_last_page_is_not_overwritten(self, env):
        job_id, wake = _job(env, REV, [f"d{i}.pdf" for i in range(7)])
        real = env.jobs.record_result

        def cancel_midway(*a, **kw):
            if job_view(_meta(env, job_id)).status is not JobStatus.CANCELLED:
                env.service.cancel_job(ADMIN, job_id)
            return real(*a, **kw)

        with patch.object(env.jobs, "record_result", side_effect=cancel_midway):
            env.service.run_job_step(job_id, wake, PLENTY)
        assert job_view(_meta(env, job_id)).status is JobStatus.CANCELLED

    def test_a_finished_job_cannot_be_cancelled(self, env):
        job_id, wake = _job(env, REV, [f"d{i}.pdf" for i in range(7)])
        env.service.run_job_step(job_id, wake, PLENTY)
        with pytest.raises(ReviewValidationError) as e:
            env.service.cancel_job(REV, job_id)
        assert e.value.code == "JOB_FINISHED"

    def test_only_the_requester_or_an_admin_can_cancel(self, env):
        job_id, _ = _job(env, REV, [f"d{i}.pdf" for i in range(7)])
        assert env.service.cancel_job(SCOPED, job_id) is None
        assert job_view(_meta(env, job_id)).status is JobStatus.QUEUED
        assert env.service.cancel_job(ADMIN, job_id).status is JobStatus.CANCELLED


@pytest.mark.unit
class TestDelete:
    def test_a_finished_job_is_deleted_from_every_list(self, env):
        job_id, wake = _job(env, REV, [f"d{i}.pdf" for i in range(7)])
        env.service.run_job_step(job_id, wake, PLENTY)
        assert env.service.delete_job(REV, job_id) is True
        assert env.service.get_job(REV, job_id) is None
        assert env.service.list_jobs(REV).jobs == []
        assert env.service.list_jobs(ADMIN).jobs == []
        assert _rows(env, job_id) == []

    def test_deleting_removes_every_result_and_chunk_row(self, env):
        job_id, wake = _job(env, REV, [f"d{i:02d}.pdf" for i in range(30)])
        env.service.run_job_step(job_id, wake, PLENTY)
        assert len(_rows(env, job_id)) > 30  # results and chunks
        assert env.service.delete_job(REV, job_id) is True
        assert _rows(env, job_id) == []

    def test_a_reused_request_id_after_delete_processes_every_document(self, env):
        keys = [f"d{i}.pdf" for i in range(7)]
        for k in keys:
            env.doc(k, HITLStatus="Review Pending")
        request = BulkSkipRequest(
            mode="SELECTED",
            object_keys=keys,
            reason=REASON,
            client_request_id="req-1",
        )
        first = env.service.submit(REV, request)
        env.service.run_job_step(first.job_id, env.sent[-1][1], PLENTY)
        assert env.service.submit(REV, request).job_id == first.job_id
        assert env.service.delete_job(REV, first.job_id) is True
        for k in keys:
            env.doc(k, HITLStatus="Review Pending")
        second = env.service.submit(REV, request)
        env.service.run_job_step(second.job_id, env.sent[-1][1], PLENTY)
        page = env.service.get_job(REV, second.job_id)
        assert page.job.status is JobStatus.SUCCEEDED
        assert page.job.processed == 7
        assert {r.object_key for r in page.results} == set(keys)
        assert all(env.status(k) == "Review Skipped" for k in keys)

    def test_cancel_then_delete_of_a_running_job_frees_the_lock(self, env):
        job_id, wake = _job(env, REV, [f"d{i:02d}.pdf" for i in range(30)])
        left = iter([800.0, 10.0])
        assert env.service.run_job_step(job_id, wake, lambda: next(left)) == 0
        assert not env.jobs.acquire_lock("brj-" + "5" * 24, 0)  # held by the job
        env.service.cancel_job(REV, job_id)
        assert env.service.delete_job(REV, job_id) is True
        assert env.jobs.acquire_lock("brj-" + "5" * 24, 0)

    def test_a_worker_whose_job_is_gone_frees_the_lock(self, env):
        job_id, wake = _job(env, REV, [f"d{i:02d}.pdf" for i in range(30)])
        left = iter([800.0, 10.0])
        assert env.service.run_job_step(job_id, wake, lambda: next(left)) == 0
        env.jobs.client.delete_item(rkeys.bulk_job_key(job_id))
        assert env.service.run_job_step(job_id, wake, PLENTY) is None
        assert env.jobs.acquire_lock("brj-" + "6" * 24, 0)

    def test_a_delete_during_a_running_page_writes_nothing_back(self, env):
        keys = [f"d{i}.pdf" for i in range(7)]
        job_id, wake = _job(env, REV, keys)
        real = env.jobs.record_result
        calls = []

        def delete_midway(*a, **kw):
            calls.append(a)
            if len(calls) == 3:
                env.service.cancel_job(REV, job_id)
                assert env.service.delete_job(REV, job_id) is True
            return real(*a, **kw)

        with patch.object(env.jobs, "record_result", side_effect=delete_midway):
            assert env.service.run_job_step(job_id, wake, PLENTY) is None
        assert len(calls) == 3  # the worker stopped at the first write after it
        assert env.jobs.get(job_id) is None
        assert _rows(env, job_id) == []
        assert env.jobs.acquire_lock("brj-" + "7" * 24, 0)

    def test_a_cancelled_job_can_be_deleted(self, env):
        job_id, _ = _job(env, REV, [f"d{i}.pdf" for i in range(7)])
        env.service.cancel_job(REV, job_id)
        assert env.service.delete_job(REV, job_id) is True

    def test_an_active_job_is_refused(self, env):
        job_id, _ = _job(env, REV, [f"d{i}.pdf" for i in range(7)])
        with pytest.raises(ReviewValidationError) as e:
            env.service.delete_job(REV, job_id)
        assert e.value.code == "JOB_ACTIVE"
        assert env.service.get_job(REV, job_id) is not None

    def test_another_users_job_is_not_found(self, env):
        job_id, _ = _job(env, REV, [f"d{i}.pdf" for i in range(7)])
        env.service.cancel_job(REV, job_id)
        assert env.service.delete_job(SCOPED, job_id) is False
        assert env.service.get_job(REV, job_id) is not None

    def test_a_job_deleted_between_documents_skips_at_most_one_more(self, env):
        keys = [f"d{i}.pdf" for i in range(7)]
        job_id, wake = _job(env, REV, keys)
        real = env.jobs.record_result

        def delete_after_first(job, result, *a, **kw):
            recorded = real(job, result, *a, **kw)
            if result.object_key == "d0.pdf":
                # Deleted after d0 is recorded and before the next document starts.
                env.service.cancel_job(ADMIN, job_id)
                env.jobs.delete(env.jobs.get(job_id))
            return recorded

        with patch.object(env.jobs, "record_result", side_effect=delete_after_first):
            assert env.service.run_job_step(job_id, wake, PLENTY) is None
        # d0 finished before the job was deleted; the worker stops when it records
        # the next one, and no job record comes back.
        assert [k for k in keys if env.status(k) == "Review Skipped"] == [
            "d0.pdf",
            "d1.pdf",
        ]
        assert env.jobs.get(job_id) is None

    def test_a_heartbeat_does_not_bring_a_deleted_job_back(self, env):
        job_id, _ = _job(env, REV, [f"d{i}.pdf" for i in range(7)])
        env.service.cancel_job(REV, job_id)
        assert env.service.delete_job(REV, job_id) is True

        # The waiting step's heartbeat is a conditional update of an existing row.
        env.service._heartbeat(job_id)

        assert env.jobs.get(job_id) is None

    def test_deleting_a_cancelled_job_frees_the_lock_it_held(self, env):
        job_id, wake = _job(env, REV, [f"d{i:02d}.pdf" for i in range(30)])
        left = iter([800.0, 10.0])
        assert env.service.run_job_step(job_id, wake, lambda: next(left)) == 0
        env.service.cancel_job(REV, job_id)
        assert env.service.delete_job(REV, job_id) is True
        # Another job starts at once, not when the deleted job's lease runs out.
        assert env.jobs.acquire_lock("brj-" + "5" * 24, 0)

    def test_a_job_deleted_during_a_page_stops_and_frees_the_lock(self, env):
        keys = [f"d{i}.pdf" for i in range(7)]
        job_id, wake = _job(env, REV, keys)
        real = env.jobs.record_result

        def delete_midway(*a, **kw):
            if env.jobs.get(job_id) is not None:
                env.service.cancel_job(ADMIN, job_id)
                env.service.delete_job(ADMIN, job_id)
            return real(*a, **kw)

        with patch.object(env.jobs, "record_result", side_effect=delete_midway):
            assert env.service.run_job_step(job_id, wake, PLENTY) is None
        # No META row is brought back holding only counts, and the worker stopped
        # after the document it was on.
        assert env.jobs.get(job_id) is None
        assert sum(env.status(k) == "Review Skipped" for k in keys) == 1
        # Nor is the result row of the document it was on left under the deleted job.
        rows = env.jobs.client.query(
            "PK = :pk", None, {":pk": rkeys.bulk_job_pk(job_id)}, 100, None
        )["Items"]
        assert rkeys.bulk_result_sk("d0.pdf") not in {r["SK"] for r in rows}
        assert env.jobs.acquire_lock("brj-" + "6" * 24, 0)


#: The document limit for the scale test: a tenth of MAX_JOB_DOCS. What the test
#: checks is that a job reaches the limit, stops there and paces its resubmits over
#: many steps, which it does at this size too: each document is a row of its own,
#: and at the shipped 10,000 it was ten times slower. A cost that grew faster than
#: the document count between the two sizes would not be seen here.
SCALE_TEST_DOCS = MAX_JOB_DOCS // 10


@pytest.mark.unit
class TestScale:
    def test_a_job_at_the_document_limit_finishes_with_paced_resubmits(
        self, review_table, monkeypatch
    ):
        monkeypatch.setattr(bulk_jobs, "MAX_JOB_DOCS", SCALE_TEST_DOCS)
        env = make_env(review_table, max_concurrent_workflows=200)
        keys = [f"bulk/{i:05d}.pdf" for i in range(SCALE_TEST_DOCS)]

        def fake_pages(profile, start, end, *, cursor=None, page_size=25):
            offset = int((cursor or {}).get("o", 0))
            chunk = keys[offset : offset + page_size]
            nxt = offset + page_size
            yield chunk, ({"o": nxt} if nxt < len(keys) else None)

        def fake_skip(deps, caller, key, **kw):
            return DocumentOutcome(
                object_key=key, outcome=BulkOutcome.SKIPPED, kind="legacy"
            )

        env.service.selection = MagicMock(pages=fake_pages)
        meta = env.service._new_meta(
            ADMIN,
            BulkSkipRequest(
                mode="PROFILE",
                profile="claims",
                submitted_from=T0,
                submitted_to=T1,
                reason=REASON,
            ),
            "brj-" + "a" * 24,
            kind=bulk_jobs.JobKind.ASYNC,
            status=JobStatus.QUEUED,
            total=0,
        )
        meta["WakeToken"] = "w0"
        env.jobs.create(meta)
        steps = 0
        wake = "w0"
        with patch.object(bulk_jobs, "skip_document", side_effect=fake_skip) as skip:
            while True:
                delay = env.service.run_job_step(meta["JobId"], wake, PLENTY)
                steps += 1
                if delay is None:
                    break
                per_step = skip.call_count
                assert per_step <= env.service.pacing_cap * steps + 25
                env.service.schedule(meta["JobId"], delay)
                wake = env.sent[-1][1]
                assert steps < 2000
        view = job_view(env.jobs.get(meta["JobId"]))
        assert view.status is JobStatus.SUCCEEDED
        assert view.processed == SCALE_TEST_DOCS == view.total
        # The pacing was exercised: the job took many steps, not one.
        assert steps >= SCALE_TEST_DOCS // (env.service.pacing_cap + 25) > 1


def _request(keys, client_request_id="req-9"):
    return BulkSkipRequest(
        mode="SELECTED",
        object_keys=list(keys),
        reason=REASON,
        client_request_id=client_request_id,
    )


@pytest.mark.unit
class TestRequestIds:
    def test_a_second_job_for_the_same_request_id_is_not_created(self, env):
        keys = [f"d{i}.pdf" for i in range(7)]
        for k in keys:
            env.doc(k, HITLStatus="Review Pending")
        first = env.service.submit(REV, _request(keys))
        # A concurrent duplicate: it gets past the lookup, then loses the claim.
        again = env.service.create_job(REV, _request(keys), rkeys.new_bulk_job_id(), 5)
        assert again.job_id == first.job_id
        jobs = env.service.list_jobs(REV).jobs
        assert [j.job_id for j in jobs] == [first.job_id]

    def test_a_request_id_naming_a_deleted_job_is_taken_over(self, env):
        keys = [f"d{i}.pdf" for i in range(7)]
        for k in keys:
            env.doc(k, HITLStatus="Review Pending")
        first = env.service.submit(REV, _request(keys))
        # The job is gone but the request row was left behind.
        env.jobs.client.delete_item(rkeys.bulk_job_key(first.job_id))
        second = env.service.submit(REV, _request(keys))
        assert second.job_id != first.job_id
        assert env.jobs.for_request(REV.reviewer_key, "req-9")["JobId"] == (
            second.job_id
        )

    def test_a_deleted_jobs_request_row_is_kept_when_it_names_another_job(self, env):
        keys = [f"d{i}.pdf" for i in range(7)]
        job_id, _ = _job(env, REV, keys)
        env.service.cancel_job(REV, job_id)
        meta = env.jobs.get(job_id)
        meta["ClientRequestId"] = "req-9"
        env.jobs.client.put_item(
            {**rkeys.bulk_request_key(REV.reviewer_key, "req-9"), "JobId": "other"}
        )
        assert env.jobs.delete(meta) is True
        row = env.jobs.client.get_item(
            rkeys.bulk_request_key(REV.reviewer_key, "req-9")
        )
        assert row["JobId"] == "other"

    def test_an_inline_run_recorded_second_reports_the_first_job(self, env):
        env.doc("a.pdf", HITLStatus="Review Pending")
        first = env.service.submit(REV, _request(["a.pdf"]))
        recorded = env.service._record_sync(
            REV,
            _request(["a.pdf"]),
            rkeys.new_bulk_job_id(),
            [DocumentOutcome(object_key="a.pdf", outcome=BulkOutcome.SKIPPED)],
        )
        assert recorded == first.job_id


@pytest.mark.unit
class TestAJobDeletedWhileItRuns:
    def test_a_total_for_a_deleted_job_is_not_written(self, env):
        with pytest.raises(bulk_jobs.BulkJobGone):
            env.jobs.add_total("brj-" + "8" * 24, 3)
        assert env.jobs.get("brj-" + "8" * 24) is None

    def test_a_page_update_refused_because_the_job_is_gone_frees_the_lock(self, env):
        job_id, wake = _job(env, REV, [f"d{i}.pdf" for i in range(7)])
        real = env.jobs.update

        def gone_on_page_update(jid, sets, **kw):
            if "NextPage" in sets:
                env.jobs.client.delete_item(rkeys.bulk_job_key(jid))
            return real(jid, sets, **kw)

        with patch.object(env.jobs, "update", side_effect=gone_on_page_update):
            assert env.service.run_job_step(job_id, wake, PLENTY) is None
        assert env.jobs.acquire_lock("brj-" + "9" * 24, 0)

    def test_failing_a_job_that_is_gone_frees_its_lock(self, env):
        job_id = "brj-" + "a" * 24
        assert env.jobs.acquire_lock(job_id, 0)
        env.service.fail_job(job_id, "chunk_missing")
        assert env.jobs.acquire_lock("brj-" + "c" * 24, 0)


def _roles(*answers):
    """A ``role_resolver`` that gives each answer in turn (the last one after that);
    an exception instance is raised instead of returned. Records each job it read."""
    calls = []

    def resolver(meta):
        calls.append(meta.get("RequesterUsername"))
        answer = answers[min(len(calls), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    resolver.calls = calls
    return resolver


@pytest.mark.unit
class TestTheRequesterRoleIsReadEveryPage:
    def test_a_requester_who_keeps_the_role_finishes_the_job(self, review_table):
        roles = _roles(frozenset({"Reviewer"}))
        env = make_env(review_table, role_resolver=roles)
        job_id, wake = _job(env, REV, [f"d{i:02d}.pdf" for i in range(30)])
        assert env.service.run_job_step(job_id, wake, PLENTY) is None
        assert job_view(_meta(env, job_id)).status is JobStatus.SUCCEEDED
        # Once per page, by the username recorded at submission.
        assert roles.calls == ["rev", "rev"]

    def test_losing_the_role_stops_the_job_at_its_next_page(self, review_table):
        notifier = MagicMock()
        roles = _roles(frozenset({"Reviewer"}), frozenset({"Viewer"}))
        env = make_env(review_table, role_resolver=roles, notifier=notifier)
        keys = [f"d{i:02d}.pdf" for i in range(30)]
        job_id, wake = _job(env, REV, keys)
        assert env.service.run_job_step(job_id, wake, PLENTY) is None
        view = job_view(_meta(env, job_id))
        assert (view.status, view.error) == (JobStatus.FAILED, "role_revoked")
        # The first page ran; nothing after it.
        assert view.processed == bulk_jobs.PAGE_SIZE
        assert env.status(keys[-1]) == "Review Pending"
        notifier.assert_called_once()
        # The lock is free for the next job.
        assert env.jobs.acquire_lock("brj-" + "c" * 24, 0)

    @pytest.mark.parametrize(
        "now",
        [None, frozenset(), frozenset({"Annotator"})],
        ids=["account-gone-or-disabled", "no-group", "other-role"],
    )
    def test_a_requester_without_the_role_runs_no_page(self, review_table, now):
        env = make_env(review_table, role_resolver=_roles(now))
        job_id, wake = _job(env, REV, [f"d{i}.pdf" for i in range(7)])
        assert env.service.run_job_step(job_id, wake, PLENTY) is None
        view = job_view(_meta(env, job_id))
        assert (view.status, view.error, view.processed) == (
            JobStatus.FAILED,
            "role_revoked",
            0,
        )

    def test_an_admin_job_stops_when_the_requester_is_no_longer_admin(
        self, review_table
    ):
        # Submitted as an Admin (unscoped); still a Reviewer, but the job's
        # authority was Admin's, so it stops rather than run with a wider scope.
        env = make_env(review_table, role_resolver=_roles(frozenset({"Reviewer"})))
        job_id, wake = _job(env, ADMIN, [f"d{i}.pdf" for i in range(7)])
        assert env.service.run_job_step(job_id, wake, PLENTY) is None
        view = job_view(_meta(env, job_id))
        assert (view.status, view.error) == (JobStatus.FAILED, "role_revoked")

    def test_an_unreadable_role_defers_then_stops_the_job(self, review_table):
        env = make_env(review_table, role_resolver=_roles(RuntimeError("throttled")))
        job_id, wake = _job(env, REV, [f"d{i}.pdf" for i in range(7)])
        for attempt in (1, 2):
            assert env.service.run_job_step(job_id, wake, PLENTY) == DEFER_SECONDS
            meta = _meta(env, job_id)
            assert (meta["RoleCheckFailures"], job_view(meta).processed) == (
                attempt,
                0,
            )
        assert env.service.run_job_step(job_id, wake, PLENTY) is None
        view = job_view(_meta(env, job_id))
        assert (view.status, view.error) == (JobStatus.FAILED, "role_check_failed")

    def test_a_read_that_succeeds_again_clears_the_failures(self, review_table):
        roles = _roles(RuntimeError("throttled"), frozenset({"Reviewer"}))
        env = make_env(review_table, role_resolver=roles)
        job_id, wake = _job(env, REV, [f"d{i}.pdf" for i in range(7)])
        assert env.service.run_job_step(job_id, wake, PLENTY) == DEFER_SECONDS
        assert env.service.run_job_step(job_id, wake, PLENTY) is None
        meta = _meta(env, job_id)
        assert job_view(meta).status is JobStatus.SUCCEEDED
        assert "RoleCheckFailures" not in meta
