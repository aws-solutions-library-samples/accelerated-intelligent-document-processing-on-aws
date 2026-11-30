# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""`listFinetuningJobs` bounds the filtered scan that finds the jobs.

The filter is sparse against the TrackingTable, which holds a row per document in
the deployment, so "scan until `LastEvaluatedKey` is absent" costs the whole
document history — and the operation's declared policy is `ANY`, meaning any
authenticated caller, including one in no group, which self-signup produces. The
request is a single cheap HTTP call.

`nextToken` was already accepted as an `ExclusiveStartKey` but never returned, so
there was no way for a caller to ask for less than everything, and no way for the
resolver to hand back a resume point after stopping.
"""

import importlib.util
import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("TRACKING_TABLE", "IDP-TrackingTable")

pytestmark = pytest.mark.unit


def _load_index():
    spec = importlib.util.spec_from_file_location(
        "finetuning_jobs_index", Path(__file__).with_name("index.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["finetuning_jobs_index"] = module
    spec.loader.exec_module(module)
    return module


index = _load_index()

#: The verified caller every listing here pages as.
PRINCIPAL = "sub:test"


@pytest.fixture(autouse=True)
def page_token_key(monkeypatch):
    """A moto KMS key that seals this listing's page tokens (the table stays a double)."""
    import boto3
    from moto import mock_aws

    from idp_common import page_tokens

    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")  # nosec B105 - moto dummy
    with mock_aws():
        arn = boto3.client("kms", region_name="us-east-1").create_key()["KeyMetadata"][
            "Arn"
        ]
        monkeypatch.setenv(page_tokens.KEY_ARN_ENV, arn)
        page_tokens.clear_client_cache()
        yield arn
    page_tokens.clear_client_cache()


def _load_sibling_range_resolver():
    """The date-range resolver, for the capacity-parity comparison."""
    spec = importlib.util.spec_from_file_location(
        "_range_resolver_for_parity",
        Path(__file__).resolve().parents[1]
        / "list_documents_range_resolver"
        / "index.py",
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["_range_resolver_for_parity"] = module
    spec.loader.exec_module(module)
    return module


class _EndlessTable:
    """A table whose scan never runs out of pages."""

    def __init__(self, items_per_page=0, rcu_per_page=113.0):
        self.calls = 0
        self._items_per_page = items_per_page
        self.rcu_per_page = rcu_per_page

    def scan(self, **kwargs):
        self.calls += 1
        items = [
            {
                "PK": f"finetuning#{self.calls}-{i}",
                "SK": "metadata",
                "id": f"{self.calls}-{i}",
                "jobName": "j",
                "testSetId": "t",
                "baseModelId": "m",
                "status": "COMPLETED",
                "createdAt": "2026-01-01T00:00:00Z",
            }
            for i in range(self._items_per_page)
        ]
        return {
            "Items": items,
            "LastEvaluatedKey": {"PK": f"p{self.calls}", "SK": "s"},
            # What a real filtered Scan page costs, measured in-region: 113 RCU mean.
            "ConsumedCapacity": {"CapacityUnits": self.rcu_per_page},
        }


class _Context:
    def __init__(self, remaining_ms):
        self._remaining_ms = remaining_ms

    def get_remaining_time_in_millis(self):
        return self._remaining_ms


@pytest.fixture
def endless(monkeypatch):
    def _configure(items_per_page=0, rcu_per_page=113.0):
        table = _EndlessTable(items_per_page, rcu_per_page)
        monkeypatch.setattr(index.dynamodb, "Table", lambda _name: table)
        return table

    return _configure


class TestTheScanIsBounded:
    def test_the_capacity_budget_stops_an_endless_scan(self, endless):
        """Bounded on what DynamoDB reports spending, not on a page count.

        A page is anywhere from a few KB to 1 MB, so a page cap is a budget only if
        every page is the same size. Capacity is the quantity the caller is charged.
        """
        table = endless(rcu_per_page=113.0)

        result = index.list_finetuning_jobs({}, None, PRINCIPAL)

        expected_pages = -(-index.MAX_SCAN_CAPACITY_UNITS // 113)
        assert table.calls == expected_pages
        assert result["nextToken"], "stopped without a way to resume"
        assert result["complete"] is False

    def test_an_expensive_page_exhausts_the_budget_sooner(self, endless):
        """The point of measuring rather than counting: one 1 MB page is 128 units."""
        table = endless(rcu_per_page=float(index.MAX_SCAN_CAPACITY_UNITS))

        result = index.list_finetuning_jobs({}, None, PRINCIPAL)

        assert table.calls == 1
        assert result["nextToken"]

    def test_a_cheap_page_buys_more_pages(self, endless):
        table = endless(rcu_per_page=1.0)

        index.list_finetuning_jobs({}, None, PRINCIPAL)

        assert table.calls == index.MAX_SCAN_CAPACITY_UNITS

    def test_a_shrinking_invocation_clock_stops_the_scan(self, endless):
        table = endless()

        result = index.list_finetuning_jobs(
            {}, _Context(index.SCAN_TIME_RESERVE_MS - 1), PRINCIPAL
        )

        assert table.calls == 1, "should stop after the first page"
        assert result["nextToken"]
        assert result["complete"] is False

    def test_a_finite_scan_still_returns_no_token(self, monkeypatch):
        class _OnePage:
            def scan(self, **kwargs):
                return {"Items": []}

        monkeypatch.setattr(index.dynamodb, "Table", lambda _name: _OnePage())

        result = index.list_finetuning_jobs({}, None, PRINCIPAL)

        assert result["nextToken"] is None
        assert result["items"] == []
        assert result["complete"] is True

    def test_the_resume_token_is_a_usable_exclusive_start_key(self, endless):
        endless()
        first = index.list_finetuning_jobs({}, None, PRINCIPAL)

        captured = {}

        class _Recording:
            def scan(self, **kwargs):
                captured.update(kwargs)
                return {"Items": []}

        index.dynamodb.Table = lambda _name: _Recording()  # noqa: E731
        index.list_finetuning_jobs({"nextToken": first["nextToken"]}, None, PRINCIPAL)

        expected_pages = -(-index.MAX_SCAN_CAPACITY_UNITS // 113)
        assert captured["ExclusiveStartKey"] == {
            "PK": f"p{expected_pages}",
            "SK": "s",
        }

    def test_the_resume_token_is_sealed(self, endless):
        endless()
        token = index.list_finetuning_jobs({}, None, PRINCIPAL)["nextToken"]

        import base64

        assert token.startswith("pt1.")
        body = token.split(".", 2)[2]
        decoded = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        # Markers holding a character base64url never produces (`"`, `#`), so a
        # random ciphertext cannot match them by chance.
        for marker in ('"PK"', '"SK"', "doc#"):
            assert marker not in token
            assert marker.encode() not in decoded

    def test_a_crafted_start_key_is_refused(self, endless):
        import json

        table = endless()
        crafted = json.dumps({"PK": "doc#x", "SK": "none"})
        with pytest.raises(ValueError, match="BAD_CURSOR"):
            index.list_finetuning_jobs({"nextToken": crafted}, None, PRINCIPAL)
        assert table.calls == 0, "a crafted start key must never reach the scan"

    def test_a_token_from_another_caller_is_refused(self, endless):
        table = endless()
        token = index.list_finetuning_jobs({}, None, PRINCIPAL)["nextToken"]
        calls = table.calls
        with pytest.raises(ValueError, match="BAD_CURSOR"):
            index.list_finetuning_jobs({"nextToken": token}, None, "sub:someone-else")
        assert table.calls == calls

    def test_the_handler_binds_the_token_to_the_verified_caller(self, endless):
        endless()

        def event(sub, **arguments):
            return {
                "info": {"fieldName": "listFinetuningJobs"},
                "arguments": arguments,
                "identity": {"claims": {"sub": sub}},
            }

        token = index.lambda_handler(event("sub-1"), None)["nextToken"]
        assert index.lambda_handler(event("sub-1", nextToken=token), None)
        with pytest.raises(ValueError, match="BAD_CURSOR"):
            index.lambda_handler(event("sub-2", nextToken=token), None)


class TestThePageSizeIsClampedNotDefaulted:
    def test_an_oversized_limit_cannot_raise_the_page_size(self, endless):
        """The clamp bounds the SCAN, so an oversized limit stops at the page cap
        rather than at the requested number. With a token outstanding the collected
        rows are all returned (see the faithful-token tests below), so assert on the
        clamp and the work done rather than on the response length."""
        table = endless(items_per_page=3)

        result = index.list_finetuning_jobs({"limit": 10_000}, None, PRINCIPAL)

        assert index._clamped_limit(10_000) == index.MAX_PAGE_SIZE
        expected_pages = -(-index.MAX_SCAN_CAPACITY_UNITS // 113)
        assert table.calls == expected_pages, (
            "an oversized limit must be bounded by the capacity budget, not honoured"
        )
        assert result["nextToken"]
        assert result["complete"] is False

    def test_an_absent_limit_gets_the_default(self):
        assert index._clamped_limit(None) == index.DEFAULT_PAGE_SIZE

    def test_a_non_positive_limit_is_raised_to_one(self):
        assert index._clamped_limit(0) == 1
        assert index._clamped_limit(-5) == 1


class TestThePageCapIsDerivedAndTheTokenIsFaithful:
    def test_the_budget_does_not_exceed_the_group_gated_siblings(self):
        """An `ANY` operation must not buy more capacity than a group-gated one.

        The sibling's figure is RECOMPUTED from its own constants, not written down
        here. The previous version of this test hardcoded 2,191 while its docstring
        claimed it caught either side moving, which it did not: raising the sibling's
        cap would have left this green.
        """
        sibling = _load_sibling_range_resolver()
        # Worst case for a span of MAX_RANGE_DAYS: the start is floored to a shard
        # boundary, adding one shard on top of N * SHARDS_PER_DAY. Each Query is
        # eventually consistent, so 0.5 RCU.
        sibling_queries = sibling.MAX_RANGE_DAYS * sibling.SHARDS_PER_DAY + 1
        sibling_budget_rcu = sibling_queries * 0.5

        assert index.MAX_SCAN_CAPACITY_UNITS <= sibling_budget_rcu, (
            f"this ANY operation allows {index.MAX_SCAN_CAPACITY_UNITS} read units "
            f"while the group-gated date-range operation allows "
            f"{sibling_budget_rcu:.0f} ({sibling_queries} queries x 0.5). Recompute "
            "the parity before raising either."
        )

    def test_nothing_collected_is_dropped_when_a_token_is_returned(self):
        """A token that resumes AFTER the last scanned page cannot return rows
        truncated out of this response, so truncating with one outstanding loses them
        from every page — a result that looks faithfully paginable and is not."""
        table = _EndlessTable(items_per_page=3)
        index.dynamodb.Table = lambda _name: table  # noqa: E731

        result = index.list_finetuning_jobs({"limit": 4}, None, PRINCIPAL)

        assert result["nextToken"], "expected an outstanding token"
        # Two pages of 3 reach len(items) >= 4; all 6 must come back, not 4.
        assert len(result["items"]) == 6, (
            f"collected 6 jobs, returned {len(result['items'])} — the rest are "
            "returned by no page at all"
        )

    def test_the_scan_stops_as_soon_as_the_page_is_satisfied(self):
        table = _EndlessTable(items_per_page=3)
        index.dynamodb.Table = lambda _name: table  # noqa: E731

        index.list_finetuning_jobs({"limit": 4}, None, PRINCIPAL)

        assert table.calls == 2, (
            "kept scanning past the point the caller's page was satisfied"
        )

    def test_a_completed_scan_is_still_truncated_to_the_page_size(self):
        """With no token outstanding the result set is complete and correctly
        ordered, so returning the newest `limit` is faithful."""

        class _OnePage:
            calls = 0

            def scan(self, **kwargs):
                _OnePage.calls += 1
                return {
                    "Items": [
                        {
                            "PK": f"finetuning#{i}",
                            "SK": "metadata",
                            "id": str(i),
                            "jobName": "j",
                            "testSetId": "t",
                            "baseModelId": "m",
                            "status": "COMPLETED",
                            "createdAt": f"2026-01-{i + 1:02d}T00:00:00Z",
                        }
                        for i in range(9)
                    ]
                }

        index.dynamodb.Table = lambda _name: _OnePage()  # noqa: E731

        result = index.list_finetuning_jobs({"limit": 4}, None, PRINCIPAL)

        assert result["nextToken"] is None
        assert len(result["items"]) == 4
        # Newest first, so the highest createdAt.
        assert result["items"][0]["jobId"] == "8"

    def test_the_response_says_when_it_is_partial(self, endless):
        """`complete` is in the RESPONSE, not only in the operator log: a truncated
        list of jobs is indistinguishable from a short one to whoever is looking."""
        endless(items_per_page=1)

        result = index.list_finetuning_jobs({"limit": 10_000}, None, PRINCIPAL)

        assert result["complete"] is False
        assert result["nextToken"]

    def test_the_functions_timeout_leaves_room_for_the_scan_reserve(self):
        """Same premise check as the date-range resolver's: the function must
        outlive its own reserve without outliving the dispatcher's window by enough
        to matter."""
        from pathlib import Path

        template = (Path(__file__).resolve().parents[5] / "template.yaml").read_text()
        block = template.split("  FinetuningJobsResolverFunction:", 1)[1].split(
            "\n  Fine", 1
        )[0][:3000]
        timeout = int(
            next(
                line.split("Timeout:")[1]
                for line in block.splitlines()
                if line.strip().startswith("Timeout:")
            )
        )

        assert (index.SCAN_TIME_RESERVE_MS / 1000) < timeout <= 30, (
            f"Timeout {timeout}s: must exceed the {index.SCAN_TIME_RESERVE_MS}ms "
            "reserve, and must not outlive the dispatcher's 20s window by enough to "
            "buy orphaned work"
        )


def test_an_unknown_field_is_a_wiring_error_logged_as_an_error(caplog):
    """A field this resolver does not serve is a template or dispatcher fault: an
    ERROR with its stack, not a refused argument at WARNING."""
    import logging

    with caplog.at_level(logging.WARNING):
        with pytest.raises(ValueError, match="Unknown field"):
            index.lambda_handler({"info": {"fieldName": "noSuchField"}}, None)
    errors = [r for r in caplog.records if "Unknown field" in r.getMessage()]
    assert [r.levelno for r in errors] == [logging.ERROR]
    assert errors[0].stack_info
    assert not [r for r in caplog.records if r.getMessage().startswith("Rejecting")]


def test_a_bad_argument_is_still_a_warning_without_a_stack(endless, caplog):
    import json
    import logging

    endless()
    with caplog.at_level(logging.WARNING):
        with pytest.raises(ValueError, match="BAD_CURSOR"):
            index.lambda_handler(
                {
                    "info": {"fieldName": "listFinetuningJobs"},
                    "arguments": {
                        "nextToken": json.dumps({"PK": "doc#x", "SK": "none"})
                    },
                    "identity": {"claims": {"sub": "sub-1"}},
                },
                None,
            )
    rejected = [
        r
        for r in caplog.records
        if r.getMessage().startswith("Rejecting listFinetuningJobs")
    ]
    assert len(rejected) == 1 and rejected[0].levelno == logging.WARNING
    assert not rejected[0].exc_info
