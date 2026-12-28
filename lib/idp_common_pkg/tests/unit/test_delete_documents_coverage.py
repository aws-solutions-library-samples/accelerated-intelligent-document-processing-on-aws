# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Unit tests for `idp_common.delete_documents`, the deletion path behind
`idp-cli delete` and the UI's delete action.

**This module destroys customer data, so its failure modes are asymmetric.** Deleting
too little leaves orphaned rows and S3 bytes that cost money and confuse the next
listing — recoverable, and visible. Deleting too much is unrecoverable. Both directions
are therefore asserted, and where a selector is broader than its documentation says, the
test pins the actual breadth rather than the intended one.

Five things shape these tests.

**The list-entry cleanup has three fallback strategies and they are asserted
separately.** `delete_list_entries_robust` tries an exact shard+timestamp delete, then a
filtered query of the computed shard, then the two adjacent shards. Each exists because
the one before it misses a real case — a list entry can sit in a neighbouring shard when
the queued time and the list write straddle a 4-hour boundary. A test that only covers
the happy path passes with all three collapsed into one, and the symptom of losing the
fallbacks is an orphaned row in a list nobody notices.

**The output-bucket purge is version-aware on purpose.** That bucket has versioning
enabled and prior runs' output bytes are pinned as noncurrent versions, so a plain
`delete_object` would add a delete marker and leak the bytes forever. The tests assert
that versions *and* delete markers are enumerated and passed to `delete_objects`, and
that batching respects the API's 1000-key limit.

**Partial failure must be reported, not swallowed.** Every step of
`delete_single_document` catches its own exception, appends to `errors`, and continues,
with `success` derived from `errors` at the end. That is the right shape — one failed
step should not abandon the rest of the cleanup — but it means `success` is the only
signal, so it is asserted for each step independently.

**Shard arithmetic is asserted at the boundaries**, since 6 shards of 4 hours means the
interesting inputs are 0, 3, 4, 23 and the invalid ones either side.

**An empty selection has one meaning, so a failure cannot use it.** The two selectors
return `List[str]`, and `[]` is the ordinary answer for "that batch holds no documents"
— which is why a handler that returned `[]` for a missing selector or a throttled scan
reported a failure as a successful no-op. `TestASelectorFailureIsNotReportedAsSuccess`
asserts the outcome the *caller* sees for each class of failure, not merely that
something was raised somewhere inside, and derives its DynamoDB faults from the
botocore service model rather than from a hand-written error shape.

No AWS call is made: the table and S3 client are `MagicMock`s throughout.
"""

from __future__ import annotations

from datetime import datetime
from functools import lru_cache
from unittest.mock import DEFAULT, MagicMock

import pytest
from boto3.dynamodb.types import TypeDeserializer
from botocore.exceptions import BotoCoreError, ClientError, EndpointConnectionError

from idp_common.delete_documents import (
    RETRY_MAX_ATTEMPTS,
    RETRY_MAX_BACKOFF_SECONDS,
    _call_with_retry,
    _delete_run_records,
    _get_adjacent_shards,
    _query_shard_for_object_key,
    _scan_all_document_keys,
    _try_exact_list_deletion,
    calculate_shard,
    delete_documents,
    delete_list_entries_robust,
    delete_single_document,
    get_documents_by_batch,
    get_documents_by_pattern,
    list_entry_names_document,
)

KEY = "batch-1/invoice.pdf"
QUEUED = "2025-09-10T12:03:27.256164+00:00"

#: How a double tells the module's two `query` calls apart. Both go through
#: `_call_with_retry` with the same bound method, so the *arguments* are the only
#: discriminator — and the shard query carries no `FilterExpression` any more, so
#: `ProjectionExpression` is what is left. Named here so a shape change breaks one
#: constant rather than silently disarming a test class; see
#: `_table_whose_shard_query_faults`.
_SHARD_QUERY_PROJECTION = "PK, SK, ObjectKey"
_RUN_RECORD_PROJECTION = "PK, SK"

#: The list-entry key the cascade computes from ``QUEUED`` — hour 12 falls in shard 03.
#: Spelled out because several tests need to distinguish the row strategy 1 aimed at from
#: another row for the same document, and "a row was deleted" is not the same claim.
EXACT_PK = "list#2025-09-10#s#03"
EXACT_SK = f"ts#{QUEUED}#id#{KEY}"


#: Output keys belonging to ``KEY``. The purge is scoped to the document, so a fixture
#: key has to be one of the document's own outputs for the mechanics tests to exercise
#: the mechanics rather than the breadth — the unanchored prefix used to delete any key
#: at all, which is what #1133 was about. Shapes taken from what the pipeline writes:
#: ``{input_key}/sections/...``, ``{input_key}/summary/...``, ``{input_key}/runs/...``.
OUT1 = f"{KEY}/sections/1/result.json"
OUT2 = f"{KEY}/summary/summary.json"


def _own_outputs(count: int) -> list:
    """``count`` distinct output keys under ``KEY``."""
    return [f"{KEY}/runs/r{i}/manifest.json" for i in range(count)]


def _condition_parts(condition) -> list:
    """Flatten a boto3 `ConditionBase` into its operators and literal values.

    `repr()` on these objects is just the class and address, so a test that greps the
    repr for a value passes or fails for reasons unrelated to the expression. boto3's
    own `get_expression()` is the stable public accessor, so the tree is walked through
    that instead.
    """
    if not hasattr(condition, "get_expression"):
        return [condition]
    expression = condition.get_expression()
    parts = [expression["operator"]]
    for value in expression["values"]:
        parts.extend(_condition_parts(value))
    return parts


class _ListingFailure:
    """A paginator page that raises when the loop touches it.

    ``paginate`` returns an iterator, so a page that must fail cannot simply be an
    exception instance in the list — the loop would bind it and carry on. Raising from
    ``get`` is what puts the fault inside the loop body, where the real one occurs.
    """

    def __init__(self, message: str) -> None:
        self._message = message

    def get(self, *_args, **_kwargs):
        raise RuntimeError(self._message)


def _list_row(marker: str, pk: str = "list#2025-09-10#s#03") -> dict:
    """A shard row that actually names ``KEY``, which the selection now requires.

    These fixtures used to carry rows like ``{"SK": "a"}``. That was sound while the
    selection was a server-side ``FilterExpression`` — anything the double returned was
    a match by construction. It is a client-side predicate now
    (``list_entry_names_document``, because the sort-key half cannot be a ``Query``
    filter — #1366), so a row has to name the document or the assertions below would be
    pinning that three non-matching rows are correctly ignored.
    """
    return {"PK": pk, "SK": f"ts#{marker}#id#{KEY}"}


def _table() -> MagicMock:
    table = MagicMock()
    table.get_item.return_value = {}
    table.query.return_value = {"Items": []}
    table.scan.return_value = {"Items": []}
    table.delete_item.return_value = {}
    return table


@pytest.fixture(autouse=True)
def recorded_sleeps(monkeypatch) -> list:
    """The retry ladder sleeps; this suite must not, and the durations are assertable.

    `_call_with_retry` backs off between attempts, so every test that raises a *transient*
    fault — the modelled throttles below, and the whole retry class — would otherwise
    spend real seconds asleep. Patching it here rather than per test keeps the wall clock
    honest for the fault-propagation tests as well, which care about the outcome and not
    the delay, and hands the retry tests the sequence to assert.

    Note what is patched: `time.sleep` in the stdlib module, since `delete_documents.time`
    *is* the stdlib module rather than a local reference. `monkeypatch` undoes it and
    nothing else in this file sleeps, so the reach is one test at a time. It masks nothing
    about the ladder's shape — each of the four retry constants is pinned by an assertion
    on the recorded sequence or the attempt count, so changing any of them fails here.
    """
    slept: list[float] = []
    monkeypatch.setattr(
        "idp_common.delete_documents.time.sleep", lambda seconds: slept.append(seconds)
    )
    return slept


def _s3(pages: list | None = None, input_pages=None) -> MagicMock:
    """An S3 double whose version listing answers per bucket.

    ``pages`` is the Output bucket's listing and ``input_pages`` the Input bucket's;
    both purges list versions now (#2166), so one shared answer would hand the output
    fixture to the input purge as well — and an ``iter(...)`` fixture would be consumed
    by whichever ran first. ``input_pages`` may be a callable taking the ``Prefix``, for
    a bulk delete whose documents need different answers.
    """
    s3 = MagicMock()
    paginator = MagicMock()

    def paginate(*, Bucket, Prefix):
        if Bucket == "in":
            if callable(input_pages):
                return input_pages(Prefix)
            return input_pages if input_pages is not None else [{}]
        return pages if pages is not None else [{}]

    paginator.paginate.side_effect = paginate
    s3.get_paginator.return_value = paginator
    # The delete first lists ``<key>/`` in the Input bucket for documents stored
    # beneath the key (``list_objects_v2``). That listing answers "none" here, apart
    # from the version listings the fixtures above describe.
    nested_listing = MagicMock()
    nested_listing.paginate.return_value = [{}]
    s3.get_paginator.side_effect = lambda name: (
        nested_listing if name == "list_objects_v2" else DEFAULT
    )
    return s3


def _fail_version_listings(s3):
    """Refuse every version listing, leaving the nested-document listing working."""
    listing = s3.get_paginator.side_effect

    def get_paginator(name):
        if name == "list_object_versions":
            raise RuntimeError("no access")
        return listing(name)

    s3.get_paginator.side_effect = get_paginator


@pytest.mark.unit
class TestCalculateShard:
    """calculate_shard: 6 four-hour shards per day, and the inputs that are refused."""

    @pytest.mark.parametrize(
        "hour, expected",
        [
            (0, "00"),
            (3, "00"),  # last hour of shard 0
            (4, "01"),  # first hour of shard 1
            (11, "02"),
            (12, "03"),
            (19, "04"),
            (20, "05"),
            (23, "05"),  # last hour of the day
        ],
    )
    def test_each_shard_boundary(self, hour, expected):
        # The boundaries are the whole behaviour: an off-by-one puts a document's list
        # entry in a shard the deleter will not look in, and the row is orphaned.
        date, shard = calculate_shard(f"2025-09-10T{hour:02d}:30:00+00:00")
        assert (date, shard) == ("2025-09-10", expected)

    def test_the_shard_is_zero_padded(self):
        # The PK is built by string concatenation, so "1" instead of "01" silently
        # addresses a shard that does not exist.
        assert calculate_shard("2025-09-10T05:00:00Z")[1] == "01"

    @pytest.mark.parametrize(
        "timestamp, fragment",
        [
            ("", "non-empty string"),
            (None, "non-empty string"),
            (12345, "non-empty string"),
            ("2025-09-10 12:03:27", "missing 'T' separator"),
            ("2025-09-10T1203", "missing ':' separator"),
            ("2025-09-10T24:00:00", "Invalid hour"),
            ("2025-09-10T99:00:00", "Invalid hour"),
        ],
    )
    def test_invalid_timestamps_are_refused_with_a_reason(self, timestamp, fragment):
        # The message matters: this raises into a caller that logs and falls back, so a
        # generic failure would leave no way to tell a malformed record from a miss.
        with pytest.raises(ValueError, match=fragment):
            calculate_shard(timestamp)

    def test_a_non_numeric_hour_is_refused(self):
        with pytest.raises(ValueError):
            calculate_shard("2025-09-10Tab:00:00")


@pytest.mark.unit
class TestAdjacentShards:
    """_get_adjacent_shards: the neighbours searched when the computed shard misses."""

    @pytest.mark.parametrize(
        "shard, expected_suffixes",
        [
            ("00", ["01"]),  # no shard below 0
            ("01", ["00", "02"]),
            ("04", ["03", "05"]),
            ("05", ["04"]),  # no shard above 5
        ],
    )
    def test_the_range_is_clamped_to_the_six_real_shards(
        self, shard, expected_suffixes
    ):
        # Emitting "list#...#s#-1" or "#s#06" would query a PK that cannot exist,
        # turning the fallback into a no-op that still looks like it ran.
        result = _get_adjacent_shards("2025-09-10", shard)
        assert result == [f"list#2025-09-10#s#{s}" for s in expected_suffixes]

    def test_a_non_numeric_shard_yields_no_neighbours(self):
        assert _get_adjacent_shards("2025-09-10", "xx") == []

    def test_neighbours_never_cross_into_another_date(self):
        # A documented limit rather than a bug: an entry that lands in shard 05 of the
        # previous day is not reachable from shard 00 of this one. Pinned so that if
        # cross-date search is ever added, this test says so.
        assert all(
            "2025-09-10" in pk for pk in _get_adjacent_shards("2025-09-10", "00")
        )


@pytest.mark.unit
class TestTryExactListDeletion:
    """_try_exact_list_deletion: ALL_OLD is how a real delete is distinguished."""

    def test_returned_attributes_mean_an_entry_was_deleted(self):
        table = _table()
        table.delete_item.return_value = {"Attributes": {"PK": "p"}}
        assert _try_exact_list_deletion(table, "pk", "sk", KEY) is True
        assert table.delete_item.call_args.kwargs["ReturnValues"] == "ALL_OLD"

    def test_no_attributes_means_nothing_was_there(self):
        # DynamoDB's delete_item succeeds on a missing key, so without ReturnValues the
        # caller could not tell a delete from a no-op and would skip its fallbacks.
        table = _table()
        table.delete_item.return_value = {}
        assert _try_exact_list_deletion(table, "pk", "sk", KEY) is False

    def test_a_failed_delete_raises_rather_than_reading_as_nothing_to_delete(self):
        # `False` is what the caller records as "no list entry was deleted", with no
        # error — so a handler here returning it for a *failure* reported an orphaned
        # row as a completed delete (#1238). Both families are covered because a
        # handler narrowed to service errors alone still converts the other one.
        for failure in (
            _modelled_error("DeleteItem", "ThrottlingException"),
            EndpointConnectionError(endpoint_url="https://dynamodb.example/"),
            RuntimeError("something this module did not expect"),
        ):
            table = _table()
            table.delete_item.side_effect = failure
            with pytest.raises(type(failure)):
                _try_exact_list_deletion(table, "pk", "sk", KEY)


@pytest.mark.unit
class TestQueryShardForObjectKey:
    """_query_shard_for_object_key: filtered query, fully paginated."""

    def test_items_are_collected_across_every_page(self):
        # A single-page test passes with the pagination loop deleted, and a truncated
        # result here means list entries survive the delete.
        table = _table()
        pages = [_list_row("a"), _list_row("b"), _list_row("c")]
        # A non-matching row on a later page, so this test sees the selection as well
        # as the pagination: with every row matching, a branch that appended
        # unconditionally would produce an identical result.
        stranger = {"PK": "pk", "SK": "ts#z#id#someone/else.pdf"}
        table.query.side_effect = [
            {"Items": [pages[0]], "LastEvaluatedKey": {"PK": "p"}},
            {"Items": [pages[1], stranger], "LastEvaluatedKey": {"PK": "p2"}},
            {"Items": [pages[2]]},
        ]
        assert [i["SK"] for i in _query_shard_for_object_key(table, "pk", KEY)] == [
            row["SK"] for row in pages
        ]

    def test_the_continuation_key_is_passed_back(self):
        table = _table()
        table.query.side_effect = [
            {"Items": [], "LastEvaluatedKey": {"PK": "cursor"}},
            {"Items": []},
        ]
        _query_shard_for_object_key(table, "pk", KEY)
        assert table.query.call_args_list[1].kwargs["ExclusiveStartKey"] == {
            "PK": "cursor"
        }

    def test_both_shapes_of_list_entry_are_selected(self):
        """Two shapes exist in the table and both have to be found.

        Older entries carry ``ObjectKey`` as an attribute; every entry encodes the key
        in its sort key as ``ts#<timestamp>#id#<key>``. Matching only one shape leaves
        the other orphaned in the document list.

        ⚠️ **This asserts the selection, not the expression.** The previous version of
        this test asserted that ``contains(SK, :obj_id)`` appeared in the call's
        ``FilterExpression`` — and that is a string DynamoDB refuses, because a key
        attribute is not allowed in a ``Query`` filter. The table here is a
        ``MagicMock``, which accepts any expression, so the assertion held while the
        shipped query raised ``ValidationException`` on every call and no list entry
        was ever deleted (#1366). Replacing the mock with ``moto`` does not fix that:
        measured on moto 5.1.8, moto accepts the same expression and returns filtered
        items. Nothing short of a real endpoint can tell the two apart at run time, so
        the string is guarded at source by
        ``scripts/tests/test_dynamodb_query_filter_keys.py`` and what is asserted here
        is the behaviour that string was supposed to produce.
        """
        by_attribute = {"PK": "pk", "SK": "ts#2026-01-01T00:00:00#id#elsewhere"}
        by_attribute["ObjectKey"] = KEY
        by_sort_key = {"PK": "pk", "SK": f"ts#2026-01-01T01:00:00#id#{KEY}"}
        someone_else = {
            "PK": "pk",
            "SK": "ts#2026-01-01T02:00:00#id#other/doc.pdf",
            "ObjectKey": "other/doc.pdf",
        }
        table = _table()
        table.query.return_value = {"Items": [by_attribute, by_sort_key, someone_else]}

        selected = _query_shard_for_object_key(table, "pk", KEY)

        assert selected == [by_attribute, by_sort_key], (
            "both shapes must be selected and another document's row must not be"
        )

    def test_a_prefix_sibling_is_never_selected_for_deletion(self):
        """⚠️ Over-matching here deletes a **different document's** list row.

        The object key is the terminal segment of the sort key, so a substring test
        matched every document whose key merely starts with this one —
        ``invoices/report.pdf`` selected ``invoices/report.pdf.bak`` and
        ``invoices/report.pdf (1).pdf``, both ordinary names and both carrying their own
        ``ObjectKey``. Every row this function returns is then deleted by key, so the
        sibling disappeared from the document list while its tracking record and its S3
        bytes survived: #1238's orphan, created by the cleanup meant to prevent it.

        Asserted at this level rather than only on the predicate because this is the
        function whose output feeds the delete, and because the same collision sat in a
        *parity* matrix that compared the two implementations to each other — both
        agreed, and both were wrong. Agreement is not correctness.
        """
        target = {"PK": "pk", "SK": f"ts#t1#id#{KEY}", "ObjectKey": KEY}
        siblings = [
            {"PK": "pk", "SK": f"ts#t2#id#{KEY}.bak", "ObjectKey": f"{KEY}.bak"},
            {
                "PK": "pk",
                "SK": f"ts#t3#id#{KEY} (1).pdf",
                "ObjectKey": f"{KEY} (1).pdf",
            },
        ]
        table = _table()
        table.query.return_value = {"Items": [target, *siblings]}

        assert _query_shard_for_object_key(table, "pk", KEY) == [target], (
            "a prefix sibling was selected for deletion"
        )

    def test_the_query_names_no_key_attribute_in_a_filter(self):
        """The repair itself: the shard query carries no ``FilterExpression`` at all.

        Stated as a property of the call rather than of a string, because the failure
        this guards is "DynamoDB refuses the request", and the only filter it would
        accept here is one that cannot express the sort-key half.
        """
        table = _table()
        _query_shard_for_object_key(table, "pk", KEY)
        kwargs = table.query.call_args.kwargs
        assert "FilterExpression" not in kwargs
        assert kwargs["ProjectionExpression"] == "PK, SK, ObjectKey", (
            "the three attributes the predicate and the delete read, and no more"
        )

    @pytest.mark.parametrize(
        "entry, expected",
        [
            ({"ObjectKey": KEY}, True),
            ({"SK": f"ts#2026-01-01T00:00:00#id#{KEY}"}, True),
            (
                {"ObjectKey": "other.pdf", "SK": "ts#2026-01-01T00:00:00#id#other.pdf"},
                False,
            ),
            ({}, False),
            ({"SK": None}, False),
            ({"SK": 7}, False),
            ({"ObjectKey": KEY, "SK": None}, True),
            ({"SK": f"ts#2026-01-01T00:00:00#id#{KEY}.bak"}, False),
            ({"SK": f"ts#2026-01-01T00:00:00#id#{KEY} (1).pdf"}, False),
            ({"SK": f"ts#2026-01-01T00:00:00#id#prefix-{KEY}"}, False),
            ({"SK": f"ts#2026-01-01T00:00:00#id#backup/{KEY}"}, False),
            ({"SK": f"ts#2026-01-01T00:00:00#id#a#id#{KEY}"}, False),
            ({"SK": "ts#2026-01-01T00:00:00#id#a#id#b", "ObjectKey": "a#id#b"}, False),
            ({"SK": "ts#2026-01-01T00:00:00#id#no-match"}, False),
        ],
        ids=[
            "attribute-match",
            "sort-key-match",
            "another-document",
            "neither-attribute",
            "null-sort-key",
            "non-string-sort-key",
            "attribute-wins-over-a-null-sort-key",
            "a-right-extension-is-a-different-document",
            "and-so-is-a-renamed-copy",
            "a-left-extension-is-a-different-document",
            "a-deeper-path-with-the-same-basename",
            "a-key-containing-the-delimiter-is-not-the-target",
            "and-that-document-is-not-selected-either",
            "a-sort-key-naming-some-other-document",
        ],
    )
    def test_the_selection_predicate(self, entry, expected):
        """The predicate alone, including the shapes a malformed row arrives in.

        A non-string ``SK`` cannot occur on this table, whose sort key is ``S``, but
        ``f"#id#…" in 7`` is a ``TypeError`` rather than a miss — and this predicate
        runs inside the loop that selects rows for deletion, so an exception here
        aborts a delete rather than narrowing it.
        """
        assert list_entry_names_document(entry, KEY) is expected

    @pytest.mark.parametrize(
        "paginate, guard",
        [
            (_query_shard_for_object_key, "pk"),
            (_delete_run_records, None),
        ],
        ids=["shard-query", "run-records"],
    )
    def test_a_bare_mock_response_does_not_paginate_for_ever(self, paginate, guard):
        """The double, not DynamoDB, is what makes this loop dangerous.

        `MagicMock().get("LastEvaluatedKey")` auto-creates a truthy attribute — measured:
        `bool(mock.get(...))` is `True` while `"x" in mock` is `False` — so a continuation
        read with `.get()` never terminates against a bare mock. Both paginating loops here
        drive deletes, so the failure mode is an unbounded delete loop rather than a slow
        test. The call counter is what makes this assertable: a runaway fails on the sixth
        call instead of hanging the suite.
        """
        table = MagicMock()
        calls = {"n": 0}

        def query(**kwargs):
            calls["n"] += 1
            if calls["n"] > 5:
                raise AssertionError("the pagination loop did not terminate")
            return MagicMock()  # a response double that answers anything

        table.query.side_effect = query

        if guard is None:
            paginate(table, KEY)
        else:
            paginate(table, guard, KEY)

        assert calls["n"] == 1

    def test_a_failed_query_raises_instead_of_returning_an_empty_list(self):
        # The reported defect (#1238). `[]` is the answer for "this shard holds no entry
        # for the document", so a faulted query returning it is indistinguishable from
        # absence — and absence is reported as a successful delete.
        for failure in (
            _modelled_error("Query", "ThrottlingException"),
            EndpointConnectionError(endpoint_url="https://dynamodb.example/"),
            RuntimeError("no"),
        ):
            table = _table()
            table.query.side_effect = failure
            with pytest.raises(type(failure)):
                _query_shard_for_object_key(table, "pk", KEY)

    def test_a_fault_part_way_through_pagination_discards_nothing_silently(self):
        # The worst-reported shape: page one's entries were collected, page two threw,
        # and `[]` came back — so the entries already found were never deleted and the
        # caller heard nothing.
        table = _table()
        # The throttle is supplied once per attempt the ladder is allowed: a
        # `side_effect` list one entry short raises `StopIteration` from the mock on the
        # retry, and the test would then pass or fail for the double's reasons.
        table.query.side_effect = [
            {"Items": [{"SK": "a"}], "LastEvaluatedKey": {"PK": "p"}},
            *(
                _modelled_error("Query", "ProvisionedThroughputExceededException")
                for _ in range(RETRY_MAX_ATTEMPTS)
            ),
        ]
        with pytest.raises(ClientError):
            _query_shard_for_object_key(table, "pk", KEY)


@pytest.mark.unit
class TestDeleteListEntriesRobust:
    """The three-strategy cascade, asserted one strategy at a time."""

    def test_strategy_one_short_circuits_the_rest(self):
        # An exact hit must not go on to query shards: those are scans with filters and
        # cost real capacity on every delete.
        table = _table()
        table.delete_item.return_value = {"Attributes": {}}
        assert delete_list_entries_robust(table, KEY, {"QueuedTime": QUEUED}) is True
        table.query.assert_not_called()

    def test_the_exact_key_is_built_from_the_queued_time(self):
        table = _table()
        table.delete_item.return_value = {"Attributes": {}}
        delete_list_entries_robust(table, KEY, {"QueuedTime": QUEUED})
        assert table.delete_item.call_args.kwargs["Key"] == {
            "PK": "list#2025-09-10#s#03",
            "SK": f"ts#{QUEUED}#id#{KEY}",
        }

    def test_initial_event_time_is_the_fallback_timestamp(self):
        # Documents queued before QueuedTime was written carry only InitialEventTime.
        table = _table()
        table.delete_item.return_value = {"Attributes": {}}
        delete_list_entries_robust(table, KEY, {"InitialEventTime": QUEUED})
        assert table.delete_item.call_args.kwargs["Key"]["PK"] == "list#2025-09-10#s#03"

    def test_queued_time_wins_when_both_are_present(self):
        table = _table()
        table.delete_item.return_value = {"Attributes": {}}
        delete_list_entries_robust(
            table,
            KEY,
            {"QueuedTime": QUEUED, "InitialEventTime": "2025-01-01T00:00:00Z"},
        )
        assert table.delete_item.call_args.kwargs["Key"]["PK"] == "list#2025-09-10#s#03"

    def test_strategy_two_deletes_what_the_shard_query_finds(self):
        table = _table()
        # Exact delete misses, then the query finds one entry which deletes cleanly.
        table.delete_item.side_effect = [{}, {"Attributes": {"x": 1}}]
        table.query.return_value = {"Items": [_list_row("...")]}
        assert delete_list_entries_robust(table, KEY, {"QueuedTime": QUEUED}) is True

    def test_strategy_three_searches_the_adjacent_shards(self):
        # This is the case the whole cascade exists for: the list write landed one
        # shard over from where the queued time computes to.
        table = _table()
        table.delete_item.side_effect = [{}, {"Attributes": {"x": 1}}]
        table.query.side_effect = [
            {"Items": []},  # computed shard: nothing
            # neighbour: hit
            {"Items": [_list_row("sk", pk="list#2025-09-10#s#02")]},
            {"Items": []},
        ]
        assert delete_list_entries_robust(table, KEY, {"QueuedTime": QUEUED}) is True
        queried = [
            c.kwargs["KeyConditionExpression"] for c in table.query.call_args_list
        ]
        assert len(queried) >= 2, "the adjacent shards were never searched"

    def test_no_metadata_means_no_strategy_runs_at_all(self):
        """With no metadata the function cannot do anything, and says so by returning False.

        Worth pinning explicitly because the name says "robust": every strategy is
        gated on `document_metadata`, so a document whose tracking record was already
        gone leaves its list entry behind permanently. The caller records this as
        `list_entries: False` with no error, so it is reported but not as a failure.
        """
        table = _table()
        assert delete_list_entries_robust(table, KEY, None) is False
        table.delete_item.assert_not_called()
        table.query.assert_not_called()

    def test_metadata_without_any_timestamp_runs_no_strategy(self):
        table = _table()
        assert delete_list_entries_robust(table, KEY, {"Status": "COMPLETED"}) is False
        table.delete_item.assert_not_called()

    def test_an_unparseable_timestamp_is_survived(self):
        # A malformed record must not abort the surrounding document delete.
        table = _table()
        assert (
            delete_list_entries_robust(table, KEY, {"QueuedTime": "garbage"}) is False
        )

    def test_a_delete_failure_on_a_found_entry_reaches_the_caller(self):
        # The entry was found and could not be removed, which is the orphaned-row case
        # exactly. `False` here would be recorded as `list_entries: False` with no error.
        table = _table()
        table.delete_item.side_effect = [
            {},
            *(_modelled_error("DeleteItem", "ThrottlingException") for _ in range(4)),
        ]
        table.query.return_value = {"Items": [_list_row("s", pk="p")]}
        with pytest.raises(ClientError):
            delete_list_entries_robust(table, KEY, {"QueuedTime": QUEUED})

    def test_a_fault_on_the_exact_key_still_lets_the_fallbacks_run(self):
        """Strategy 1 is a guess at one key; the fallbacks look for the row wherever it is.

        `TransactionConflictException` is the live shape — a concurrent write on the same
        item, which this ladder and botocore's own both classify as not worth retrying —
        and raising it on the spot skipped the two strategies that exist because the exact
        key can miss. The row being gone is the outcome that matters, so a fault on the
        guess is reported only if nothing else found the entry.
        """
        table = _table()
        table.delete_item.side_effect = [
            _modelled_error("DeleteItem", "TransactionConflictException"),
            {"Attributes": {"PK": EXACT_PK}},  # the fallback removes that same row
        ]
        table.query.return_value = {"Items": [{"PK": EXACT_PK, "SK": EXACT_SK}]}

        assert delete_list_entries_robust(table, KEY, {"QueuedTime": QUEUED}) is True
        assert table.query.call_count >= 1, "the fallback shard query never ran"

    def test_a_fallback_removing_a_different_row_does_not_excuse_the_fault(self):
        """The witness is **that key**, not "something was deleted".

        Strategy 2's filter matches every list row for the document, and a document
        re-uploaded under a fresh `QueuedTime` can hold more than one — so a fallback
        removing a different row says nothing about the row strategy 1 failed on.
        Discarding the fault on that basis reports a possibly-orphaned row as a completed
        delete, which is #1238's own shape re-created inside the fix for it: measured, the
        weaker condition gives `success=True, list_entries=True, document_record=True` with
        the exact row's fate unknown and the record that leads back to it gone.
        """
        table = _table()
        table.delete_item.side_effect = [
            _modelled_error("DeleteItem", "TransactionConflictException"),
            {
                "Attributes": {"PK": EXACT_PK}
            },  # a DIFFERENT row, under another timestamp
        ]
        table.query.return_value = {
            "Items": [{"PK": EXACT_PK, "SK": f"ts#2025-09-10T13:00:00+00:00#id#{KEY}"}]
        }

        with pytest.raises(ClientError) as raised:
            delete_list_entries_robust(table, KEY, {"QueuedTime": QUEUED})

        assert raised.value.response["Error"]["Code"] == "TransactionConflictException"

    def test_the_whole_document_delete_reports_that_case_as_a_failure(self):
        # The same case one frame out, where the consequence lives: the record that leads
        # back to the unaccounted-for row must not be deleted.
        table = _table()
        table.get_item.return_value = {
            "Item": {"PK": f"doc#{KEY}", "QueuedTime": QUEUED}
        }
        table.delete_item.side_effect = [
            _modelled_error("DeleteItem", "TransactionConflictException"),
            {"Attributes": {"PK": EXACT_PK}},
        ]

        def query(**kwargs):
            if "FilterExpression" in kwargs:
                return {
                    "Items": [
                        {"PK": EXACT_PK, "SK": f"ts#2025-09-10T13:00:00+00:00#id#{KEY}"}
                    ]
                }
            return {"Items": []}

        table.query.side_effect = query

        result = delete_single_document(KEY, table, _s3(), "in", "out")

        assert result["success"] is False
        assert result["deleted"]["document_record"] is False

    def test_a_fault_on_the_exact_key_is_reported_when_nothing_else_found_the_row(self):
        # Held, not discarded: nothing was removed and the one call that might have
        # removed it faulted, so whether the row is still there is unknown.
        table = _table()
        table.delete_item.side_effect = _modelled_error(
            "DeleteItem", "TransactionConflictException"
        )
        table.query.return_value = {"Items": []}

        with pytest.raises(ClientError) as raised:
            delete_list_entries_robust(table, KEY, {"QueuedTime": QUEUED})

        assert raised.value.response["Error"]["Code"] == "TransactionConflictException"

    def test_a_shard_query_fault_is_not_swallowed_by_the_enclosing_handler(self):
        """The half that made the narrow fix inert, asserted from the enclosing frame.

        `_query_shard_for_object_key` raising is not by itself a behaviour change:
        strategy 2's own `except Exception` caught it, logged it and returned `False`, so
        the caller still read a successful delete. This asserts the propagation at the
        boundary the caller actually uses, which is the only place it is observable.
        """
        table = _table()
        table.query.side_effect = _modelled_error("Query", "ThrottlingException")
        with pytest.raises(ClientError) as raised:
            delete_list_entries_robust(table, KEY, {"QueuedTime": QUEUED})
        assert raised.value.response["Error"]["Code"] == "ThrottlingException"


@pytest.mark.unit
class TestDeleteRunRecords:
    """_delete_run_records: every run item, paginated, idempotent."""

    def test_all_run_items_are_deleted_and_counted(self):
        table = _table()
        table.query.return_value = {
            "Items": [
                {"PK": "doc#k", "SK": "run#1"},
                {"PK": "doc#k", "SK": "run#2"},
            ]
        }
        assert _delete_run_records(table, "k") == 2
        assert table.delete_item.call_count == 2

    def test_pagination_is_followed(self):
        table = _table()
        table.query.side_effect = [
            {
                "Items": [{"PK": "doc#k", "SK": "run#1"}],
                "LastEvaluatedKey": {"PK": "c"},
            },
            {"Items": [{"PK": "doc#k", "SK": "run#2"}]},
        ]
        assert _delete_run_records(table, "k") == 2
        assert table.query.call_args_list[1].kwargs["ExclusiveStartKey"] == {"PK": "c"}

    def test_a_document_with_no_runs_returns_zero(self):
        # Idempotence: the delete path calls this unconditionally.
        assert _delete_run_records(_table(), "k") == 0

    def test_one_failed_item_does_not_stop_the_others(self):
        table = _table()
        table.query.return_value = {
            "Items": [
                {"PK": "doc#k", "SK": "run#1"},
                {"PK": "doc#k", "SK": "run#2"},
            ]
        }
        table.delete_item.side_effect = [RuntimeError("no"), None]
        assert _delete_run_records(table, "k") == 1

    def test_an_aws_fault_on_a_run_item_reaches_the_caller(self):
        """The count is the only thing the caller records, so a swallowed throttle here
        reports a partial cleanup as a complete one. The non-AWS case above keeps
        going on purpose — run items are many and independent — but a fault is a fault
        for the next item too."""
        table = _table()
        table.query.return_value = {
            "Items": [{"PK": "doc#k", "SK": "run#1"}, {"PK": "doc#k", "SK": "run#2"}]
        }
        table.delete_item.side_effect = _modelled_error(
            "DeleteItem", "ThrottlingException"
        )

        with pytest.raises(ClientError):
            _delete_run_records(table, "k")

    def test_a_faulted_run_record_query_reaches_the_caller(self):
        table = _table()
        table.query.side_effect = _modelled_error("Query", "ThrottlingException")

        with pytest.raises(ClientError):
            _delete_run_records(table, "k")

    def test_only_run_items_are_projected(self):
        # The projection keeps the query cheap; run items can be numerous.
        table = _table()
        _delete_run_records(table, "k")
        assert table.query.call_args.kwargs["ProjectionExpression"] == "PK, SK"


@pytest.mark.unit
class TestDeleteSingleDocument:
    """delete_single_document: the whole per-document cleanup and its error reporting."""

    def test_a_dry_run_deletes_nothing(self):
        # The safety valve. It must return before the first mutating call, not merely
        # report differently at the end.
        table = _table()
        s3 = _s3()
        result = delete_single_document(KEY, table, s3, "in", "out", dry_run=True)
        s3.delete_object.assert_not_called()
        s3.delete_objects.assert_not_called()
        table.delete_item.assert_not_called()
        assert result["success"] is True
        assert result["deleted"]["input_file"] is False

    def test_a_dry_run_still_reads_the_metadata(self):
        # It has to, to report anything useful -- and a read is safe.
        table = _table()
        delete_single_document(KEY, table, _s3(), "in", "out", dry_run=True)
        table.get_item.assert_called_once()

    def test_every_version_of_the_input_key_is_purged(self):
        # The input bucket is versioned, so a versionless delete_object only adds a
        # delete marker and leaves the upload as a noncurrent version for
        # DataRetentionInDays (#2166). Every version and marker goes, by VersionId.
        s3 = _s3(
            input_pages=[
                {
                    "Versions": [
                        {"Key": KEY, "VersionId": "i1"},
                        {"Key": KEY, "VersionId": "i2"},
                    ],
                    "DeleteMarkers": [{"Key": KEY, "VersionId": "idm"}],
                }
            ]
        )
        result = delete_single_document(KEY, _table(), s3, "in", "out")
        s3.delete_object.assert_not_called()
        calls = [
            c.kwargs
            for c in s3.delete_objects.call_args_list
            if c.kwargs["Bucket"] == "in"
        ]
        assert [c["Delete"]["Objects"] for c in calls] == [
            [
                {"Key": KEY, "VersionId": "i1"},
                {"Key": KEY, "VersionId": "i2"},
                {"Key": KEY, "VersionId": "idm"},
            ]
        ]
        assert result["deleted"]["input_file"] is True
        assert result["deleted"]["input_versions"] == 3
        assert result["success"] is True

    def test_the_input_purge_takes_the_exact_key_only(self):
        # The listing is by byte prefix, so it returns neighbours: `a.pdf` must not
        # reach `a.pdf.bak`, `a.pdf2` or anything "beneath" it. Unlike the output
        # bucket, nothing of the document lives under `{key}/` in the input bucket — a
        # key there is another upload.
        neighbours = [f"{KEY}.bak", f"{KEY}2", f"{KEY}/x.pdf"]
        s3 = _s3(
            input_pages=[
                {
                    "Versions": [
                        {"Key": k, "VersionId": f"n{i}"}
                        for i, k in enumerate(neighbours)
                    ]
                    + [{"Key": KEY, "VersionId": "mine"}],
                    "DeleteMarkers": [{"Key": neighbours[0], "VersionId": "ndm"}],
                }
            ]
        )
        result = delete_single_document(KEY, _table(), s3, "in", "out")
        sent = [
            o
            for c in s3.delete_objects.call_args_list
            if c.kwargs["Bucket"] == "in"
            for o in c.kwargs["Delete"]["Objects"]
        ]
        assert sent == [{"Key": KEY, "VersionId": "mine"}]
        assert result["deleted"]["input_versions"] == 1
        paginate = s3.get_paginator.return_value.paginate
        assert paginate.call_args_list[0].kwargs == {"Bucket": "in", "Prefix": KEY}

    def test_the_input_purge_is_paginated(self):
        s3 = _s3(
            input_pages=[
                {"Versions": [{"Key": KEY, "VersionId": "i1"}]},
                {"DeleteMarkers": [{"Key": KEY, "VersionId": "i2"}]},
            ]
        )
        result = delete_single_document(KEY, _table(), s3, "in", "out")
        assert result["deleted"]["input_versions"] == 2

    def test_a_refused_input_purge_is_reported_not_counted(self):
        # The #1366 shape on the input side: a role holding s3:ListBucketVersions but
        # not s3:DeleteObjectVersion gets a 200 whose Errors refuse every key.
        s3 = _s3(input_pages=[{"Versions": [{"Key": KEY, "VersionId": "i1"}]}])
        s3.delete_objects.return_value = {
            "Errors": [{"Key": KEY, "VersionId": "i1", "Code": "AccessDenied"}]
        }
        result = delete_single_document(KEY, _table(), s3, "in", "out")
        assert result["success"] is False
        assert result["deleted"]["input_file"] is False
        assert result["deleted"]["input_versions"] == 0
        assert any(
            "from input bucket" in e and "AccessDenied" in e for e in result["errors"]
        ), result["errors"]

    def test_input_refusals_survive_a_later_input_batch_failure(self):
        # The input purge shares the output purge's accumulation, so it shares the way
        # of losing a refusal: a later batch raising past the retry ladder.
        versions = [{"Key": KEY, "VersionId": f"i{i}"} for i in range(1001)]
        s3 = _s3(input_pages=[{"Versions": versions}])
        s3.delete_objects.side_effect = [
            {"Errors": [{"Key": KEY, "VersionId": "i0", "Code": "AccessDenied"}]},
            RuntimeError("batch 2 of DeleteObjects failed"),
        ]
        result = delete_single_document(KEY, _table(), s3, "in", "out")
        message = next(e for e in result["errors"] if "from input bucket" in e)
        assert "batch 2" in message and "AccessDenied" in message, message
        assert result["deleted"]["input_versions"] == 999
        assert result["deleted"]["input_file"] is False

    def test_a_failed_input_purge_falls_back_to_the_versionless_delete(self):
        # A caller refused the versioned purge must still leave the upload no longer
        # current, which is what the versionless delete gave every caller before.
        s3 = _s3(input_pages=[_ListingFailure("AccessDenied on ListObjectVersions")])
        # No attributes sidecar beside this document, so the fallback deletes only
        # the upload (test_delete_input_versions_moto covers one that has a sidecar).
        s3.head_object.side_effect = ClientError(
            {"Error": {"Code": "404", "Message": "Not Found"}}, "HeadObject"
        )
        result = delete_single_document(KEY, _table(), s3, "in", "out")
        s3.delete_object.assert_called_once_with(Bucket="in", Key=KEY)
        assert result["success"] is False
        assert result["errors"][0].startswith("Error deleting from input bucket")

    def test_a_failed_fallback_is_reported_too(self):
        s3 = _s3(input_pages=[_ListingFailure("denied")])
        s3.delete_object.side_effect = RuntimeError("also denied")
        result = delete_single_document(KEY, _table(), s3, "in", "out")
        assert any(
            "versionless fallback" in e and "also denied" in e for e in result["errors"]
        )

    def test_a_completed_purge_issues_no_versionless_delete(self):
        # The fallback would add a fresh delete marker over a key just purged clean.
        s3 = _s3(input_pages=[{"Versions": [{"Key": KEY, "VersionId": "i1"}]}])
        delete_single_document(KEY, _table(), s3, "in", "out")
        s3.delete_object.assert_not_called()

    def test_an_input_key_with_no_versions_is_already_gone(self):
        # A re-run of a delete, or a key that never reached the bucket: nothing is held,
        # so this is the idempotent success a versionless delete_object also reported.
        s3 = _s3(input_pages=[{}])
        result = delete_single_document(KEY, _table(), s3, "in", "out")
        assert result["deleted"]["input_file"] is True
        assert result["deleted"]["input_versions"] == 0
        assert result["success"] is True

    def test_every_output_version_and_delete_marker_is_purged(self):
        # The output bucket is versioned and prior runs' bytes are pinned as noncurrent
        # versions, so a versionless delete would add a marker and leak them forever.
        # Delete markers are included for the same reason: one left behind keeps the
        # key alive.
        s3 = _s3(
            [
                {
                    "Versions": [{"Key": OUT1, "VersionId": "v1"}],
                    "DeleteMarkers": [{"Key": OUT1, "VersionId": "dm1"}],
                }
            ]
        )
        result = delete_single_document(KEY, _table(), s3, "in", "out")
        # The bucket is asserted as well: a `delete_objects` missing it raises against a
        # real client and nothing against a double, so the argument list is pinned whole.
        assert s3.delete_objects.call_args.kwargs["Bucket"] == "out"
        sent = s3.delete_objects.call_args.kwargs["Delete"]["Objects"]
        assert sent == [
            {"Key": OUT1, "VersionId": "v1"},
            {"Key": OUT1, "VersionId": "dm1"},
        ]
        assert result["deleted"]["output_files"] == 2

    def test_an_entry_without_a_version_id_is_skipped(self):
        s3 = _s3([{"Versions": [{"Key": OUT1}, {"Key": OUT2, "VersionId": "v2"}]}])
        result = delete_single_document(KEY, _table(), s3, "in", "out")
        assert result["deleted"]["output_files"] == 1

    def test_deletions_are_batched_at_the_api_limit(self):
        # delete_objects rejects more than 1000 keys, and a document with many runs can
        # exceed that. Exercised just over the boundary so an off-by-one shows up.
        versions = [
            {"Key": key, "VersionId": f"v{i}"}
            for i, key in enumerate(_own_outputs(1001))
        ]
        s3 = _s3([{"Versions": versions}])
        result = delete_single_document(KEY, _table(), s3, "in", "out")
        batches = [
            c.kwargs["Delete"]["Objects"] for c in s3.delete_objects.call_args_list
        ]
        assert [len(b) for b in batches] == [1000, 1]
        assert result["deleted"]["output_files"] == 1001

    def test_the_output_purge_is_paginated(self):
        s3 = _s3(
            [
                {"Versions": [{"Key": OUT1, "VersionId": "v1"}]},
                {"Versions": [{"Key": OUT2, "VersionId": "v2"}]},
            ]
        )
        result = delete_single_document(KEY, _table(), s3, "in", "out")
        assert result["deleted"]["output_files"] == 2

    def test_a_refused_purge_is_not_counted_as_a_deletion(self):
        """``DeleteObjects`` answers **200** for a batch it refused entirely.

        Per-key outcomes come back in an ``Errors`` array and the S3 service model
        declares no exception for them — measured: ``DeleteObjects`` output members are
        ``['Deleted', 'RequestCharged', 'Errors']`` and its modelled error list is
        empty. So nothing raises, the retry ladder returns normally, and counting
        ``len(batch)`` reported a wholly denied purge as a completed one.

        That is the second half of #1366 and the more dangerous one: with the
        enumeration permitted but the versioned delete refused — which is exactly what
        granting ``s3:ListBucketVersions`` alone would produce, since SAM's
        ``S3CrudPolicy`` carries neither versioned action — the document would be
        delisted and reported deleted while every byte of its output stayed in the
        bucket.
        """
        s3 = _s3([{"Versions": [{"Key": OUT1, "VersionId": "v1"}]}])
        s3.delete_objects.return_value = {
            "Errors": [
                {
                    "Key": OUT1,
                    "VersionId": "v1",
                    "Code": "AccessDenied",
                    "Message": "Access Denied",
                }
            ]
        }

        result = delete_single_document(KEY, _table(), s3, "in", "out")

        assert result["success"] is False, "a refused purge was reported as a success"
        assert result["deleted"]["output_files"] == 0
        assert any("AccessDenied" in message for message in result["errors"]), (
            f"the refusal did not reach the caller: {result['errors']}"
        )
        # ⚠️ **Which step failed is part of the answer, not decoration.** The two
        # failures on this path leave different things behind — a list-entry failure
        # keeps the tracking record and a purge failure does not — so both documentation
        # tiers tell the reader to act on *which* step it was. A message that reported
        # only the cause would make that undecidable.
        assert any("from output bucket" in message for message in result["errors"]), (
            f"the failing step is not identified: {result['errors']}"
        )

    def test_a_partly_refused_purge_counts_only_what_went(self):
        """The count has to be what was deleted, not what was attempted.

        ``Quiet=True`` suppresses the ``Deleted`` array, so the only way to know is
        ``len(batch) - len(Errors)``; a report of "3 deleted" for a batch of three where
        one was refused is the same miscount as the whole-batch case, just quieter.
        """
        versions = [
            {"Key": f"{KEY}/sections/{i}.json", "VersionId": f"v{i}"} for i in range(3)
        ]
        s3 = _s3([{"Versions": versions}])
        s3.delete_objects.return_value = {
            "Errors": [
                {
                    "Key": versions[2]["Key"],
                    "VersionId": "v2",
                    "Code": "AccessDenied",
                    "Message": "Access Denied",
                }
            ]
        }

        result = delete_single_document(KEY, _table(), s3, "in", "out")

        assert result["deleted"]["output_files"] == 2
        assert result["success"] is False

    def test_a_failed_document_record_delete_is_reported(self):
        """The last step on the path, and the one with no test until now.

        Every other step's failure handler is exercised somewhere in this file; this
        one's was not, so the mutation that broke its error reporting went unnoticed.
        It matters more than its position suggests: this is the delete that makes the
        document disappear from the list, so a failure here is the case where the user
        is told the document is gone and it is not.
        """
        table = _table()
        table.get_item.return_value = {
            "Item": {"PK": f"doc#{KEY}", "QueuedTime": QUEUED}
        }
        # The list-entry cascade succeeds, so the record delete is reached; only the
        # final `delete_item` on the document record faults.
        table.delete_item.side_effect = [
            {"Attributes": {"x": 1}},  # strategy 1 removes the list entry
            _modelled_error("DeleteItem", "AccessDeniedException"),
        ]

        result = delete_single_document(KEY, table, _s3(), "in", "out")

        assert result["deleted"]["list_entries"] is True
        assert result["deleted"]["document_record"] is False
        assert result["success"] is False, (
            "the document record was not deleted and the delete was reported as a "
            "success"
        )
        assert any("AccessDenied" in message for message in result["errors"]), (
            f"the cause did not reach the caller: {result['errors']}"
        )

    def test_a_refusal_does_not_abandon_the_remaining_versions(self):
        """⚠️ Reporting the failure must not reclaim **less** than staying silent did.

        The refusal is almost always a missing permission, identical for every
        remaining key, so stopping at the first refused batch purges less and reports
        no more. Measured on the shape that exposes it — 1,510 versions across two
        listing pages, one key refused in the first 1,000-key batch — raising inside
        the loop left 510 versions never attempted, where the code this replaces
        purged all 1,510 (and called it a success). So the failures accumulate and the
        raise happens after the last batch.

        Asserted on the number of ``delete_objects`` calls, because the returned count
        alone is produced with or without the remaining batches being attempted.
        """
        versions = [
            {"Key": f"{KEY}/sections/{i}.json", "VersionId": f"v{i}"}
            for i in range(1510)
        ]
        s3 = _s3([{"Versions": versions[:1000]}, {"Versions": versions[1000:]}])
        refused = {
            "Key": versions[0]["Key"],
            "VersionId": "v0",
            "Code": "AccessDenied",
            "Message": "Access Denied",
        }
        s3.delete_objects.side_effect = [
            {"Errors": [refused]},  # first 1000-key batch: one key refused
            {},  # second batch, which must still be attempted
        ]

        result = delete_single_document(KEY, _table(), s3, "in", "out")

        assert s3.delete_objects.call_count == 2, (
            "the batch after the refusal was never attempted"
        )
        assert result["deleted"]["output_files"] == 1509
        assert result["success"] is False
        assert any("AccessDenied" in message for message in result["errors"])

    def test_refusals_already_seen_survive_a_later_batch_failure(self):
        """⚠️ Accumulating is what makes losing them possible.

        The immediate-raise form could not drop a refusal because it never got past
        one. Holding them until the last batch means anything that fails afterwards —
        a later ``DeleteObjects`` batch that raises past the retry ladder — would
        otherwise replace the refusal with its own message, and the caller would be told
        the batch broke and never learn that versions were denied.
        """
        versions = [
            {"Key": key, "VersionId": f"v{i}"}
            for i, key in enumerate(_own_outputs(1001))
        ]
        s3 = _s3([{"Versions": versions}])
        s3.delete_objects.side_effect = [
            {
                "Errors": [
                    {
                        "Key": versions[0]["Key"],
                        "VersionId": "v0",
                        "Code": "AccessDenied",
                    }
                ]
            },
            RuntimeError("batch 2 of DeleteObjects failed"),
        ]

        result = delete_single_document(KEY, _table(), s3, "in", "out")

        assert result["success"] is False
        joined = " ".join(result["errors"])
        assert "batch 2" in joined, "the batch failure is not reported"
        assert "AccessDenied" in joined, (
            f"the refusal seen in batch 1 was discarded: {result['errors']}"
        )
        assert result["deleted"]["output_files"] == 999

    def test_a_listing_failure_deletes_nothing_and_is_reported(self):
        """The whole listing is read before the first delete.

        Deleting page by page made the next page's ``VersionIdMarker`` name a version
        that had just been deleted, and moto ended the listing there with the remainder
        never attempted (``test_delete_input_versions_moto.py`` measures it). Listing
        first means a fault on page 2 leaves the document intact and reported, so a
        retry finds the same versions.
        """
        s3 = _s3(
            iter(
                [
                    {"Versions": [{"Key": OUT1, "VersionId": "v1"}]},
                    _ListingFailure("page 2 of ListObjectVersions failed"),
                ]
            )
        )

        result = delete_single_document(KEY, _table(), s3, "in", "out")

        assert result["success"] is False
        assert any("page 2" in e for e in result["errors"]), result["errors"]
        out_calls = [
            c for c in s3.delete_objects.call_args_list if c.kwargs["Bucket"] == "out"
        ]
        assert out_calls == [], "a partial listing was acted on"

    def test_a_malformed_errors_array_cannot_produce_a_negative_count(self):
        """The count is by key identity, not by subtraction.

        ``len(batch) - len(Errors)`` goes negative when the array does not correspond
        one-to-one with the batch — a duplicated or malformed entry is enough — and a
        negative number of deleted objects is a report nobody can act on.
        """
        s3 = _s3([{"Versions": [{"Key": OUT1, "VersionId": "v1"}]}])
        s3.delete_objects.return_value = {
            "Errors": [
                {"Key": OUT1, "VersionId": "v1", "Code": "AccessDenied"},
                {"Key": OUT1, "VersionId": "v1", "Code": "AccessDenied"},
                {"Key": "unrelated", "VersionId": "vX", "Code": "InternalError"},
            ]
        }

        result = delete_single_document(KEY, _table(), s3, "in", "out")

        assert result["deleted"]["output_files"] == 0
        assert result["deleted"]["output_files"] >= 0
        assert result["success"] is False

    def test_a_purge_with_no_refusals_is_unaffected(self):
        """The ordinary case, asserted so the check above cannot be vacuous.

        S3 omits ``Errors`` when nothing was refused. This reads membership rather than
        ``.get()`` for the reason the pagination loops in this module do — a bare
        ``MagicMock`` auto-creates a truthy value for any key — so the shape that must
        keep working is "the key is absent".
        """
        s3 = _s3([{"Versions": [{"Key": OUT1, "VersionId": "v1"}]}])
        s3.delete_objects.return_value = {"ResponseMetadata": {"HTTPStatusCode": 200}}

        result = delete_single_document(KEY, _table(), s3, "in", "out")

        assert result["deleted"]["output_files"] == 1
        assert result["errors"] == []
        assert result["success"] is True

    def test_a_sibling_sharing_the_key_as_a_byte_prefix_is_not_purged(self):
        """The assertion that matters: what the purge leaves alone (#1133).

        This block deletes **all object versions and delete markers** it finds, which is
        deliberate for the target document — the output bucket is versioned and prior
        runs' bytes are pinned as noncurrent versions. It means a prefix collision
        destroyed a sibling document's entire output history, not just its current
        objects.

        ⚠️ **An S3 `Prefix` is a byte prefix, not a path segment.** `Prefix=` is still the
        bare key, so the server does the coarse narrowing and the listing is unchanged;
        what decides deletion is a client-side predicate. Asserted by naming the sibling
        keys, because a count would pass while deleting the wrong two objects.
        """
        s3 = _s3(
            [
                {
                    "Versions": [
                        {
                            "Key": "invoice.pdf/sections/1/result.json",
                            "VersionId": "v1",
                        },
                        {"Key": "invoice.pdf", "VersionId": "v2"},
                        {
                            "Key": "invoice.pdf.bak/sections/1/result.json",
                            "VersionId": "v3",
                        },
                        {
                            "Key": "invoice.pdf-v2/summary/summary.json",
                            "VersionId": "v4",
                        },
                    ],
                    "DeleteMarkers": [
                        {
                            "Key": "invoice.pdf/runs/r0/manifest.json",
                            "VersionId": "dm1",
                        },
                        {
                            "Key": "invoice.pdf.bak/runs/r0/manifest.json",
                            "VersionId": "dm2",
                        },
                    ],
                }
            ]
        )

        result = delete_single_document("invoice.pdf", _table(), s3, "in", "out")

        sent = {
            o["Key"] for o in s3.delete_objects.call_args.kwargs["Delete"]["Objects"]
        }
        assert sent == {
            "invoice.pdf/sections/1/result.json",
            "invoice.pdf",
            "invoice.pdf/runs/r0/manifest.json",
        }
        for sibling in (
            "invoice.pdf.bak/sections/1/result.json",
            "invoice.pdf-v2/summary/summary.json",
            "invoice.pdf.bak/runs/r0/manifest.json",
        ):
            assert sibling not in sent, (
                f"{sibling} belongs to another document and would be DESTROYED, "
                "including its noncurrent versions"
            )
        assert result["deleted"]["output_files"] == 3

    def test_the_listing_prefix_is_still_the_bare_key(self):
        """The narrowing is client-side on purpose. A `Prefix` with a delimiter would
        miss anything written AT the document's own key, and the document's own key is
        included in what belongs to it — so the server-side prefix stays coarse and the
        predicate decides."""
        s3 = _s3()
        delete_single_document("invoice.pdf", _table(), s3, "in", "out")
        paginate = s3.get_paginator.return_value.paginate
        assert paginate.call_args.kwargs == {"Bucket": "out", "Prefix": "invoice.pdf"}

    def test_the_document_record_is_deleted_when_metadata_was_found(self):
        table = _table()
        table.get_item.return_value = {
            "Item": {"PK": f"doc#{KEY}", "QueuedTime": QUEUED}
        }
        table.delete_item.return_value = {"Attributes": {}}
        result = delete_single_document(KEY, table, _s3(), "in", "out")
        assert result["deleted"]["document_record"] is True
        assert {"PK": f"doc#{KEY}", "SK": "none"} in [
            c.kwargs.get("Key") for c in table.delete_item.call_args_list
        ]

    def test_no_metadata_means_no_document_record_delete(self):
        # Nothing to delete, and issuing one would be a wasted write on every retry.
        table = _table()
        result = delete_single_document(KEY, table, _s3(), "in", "out")
        assert result["deleted"]["document_record"] is False

    @pytest.mark.parametrize(
        "failing, fragment",
        [
            ("get_item", "Error getting document metadata"),
            ("input_listing", "Error deleting from input bucket"),
        ],
    )
    def test_each_step_reports_its_own_failure(self, failing, fragment):
        table = _table()
        if failing == "get_item":
            s3 = _s3()
            table.get_item.side_effect = RuntimeError("boom")
        else:
            s3 = _s3(input_pages=[_ListingFailure("boom")])
        result = delete_single_document(KEY, table, s3, "in", "out")
        assert result["success"] is False
        assert any(fragment in e for e in result["errors"])

    def test_an_output_purge_failure_does_not_abandon_the_rest(self):
        # The ordering matters: if an S3 failure aborted the function, the DynamoDB rows
        # would survive and the document would keep appearing in listings.
        table = _table()
        table.get_item.return_value = {"Item": {"PK": f"doc#{KEY}"}}
        s3 = _s3()
        _fail_version_listings(s3)
        result = delete_single_document(KEY, table, s3, "in", "out")
        assert result["success"] is False
        assert result["deleted"]["document_record"] is True, (
            "the tracking record was left behind after an S3 failure"
        )

    def test_success_is_true_only_when_no_step_errored(self):
        result = delete_single_document(KEY, _table(), _s3(), "in", "out")
        assert result["errors"] == []
        assert result["success"] is True


@pytest.mark.unit
class TestReviewQueuePurge:
    """delete_single_document's optional review_store: the review partition is purged.

    A document routed to a review queue owns an item, drafts and history in the review
    store. Without the purge they outlive the document and a reviewer can claim a
    document that no longer exists.
    """

    def test_the_review_partition_is_purged_and_counted(self):
        store = MagicMock()
        store.purge_document.return_value = 3
        result = delete_single_document(
            KEY, _table(), _s3(), "in", "out", review_store=store
        )
        store.purge_document.assert_called_once()
        args, kwargs = store.purge_document.call_args
        assert args == (KEY,)
        # The timestamp is a timezone-aware ISO string, since the store compares it
        # against claim expiry times written the same way.
        assert datetime.fromisoformat(kwargs["now_iso"]).tzinfo is not None
        assert result["deleted"]["review_items"] == 3
        assert result["success"] is True

    def test_without_a_review_store_nothing_is_purged(self):
        result = delete_single_document(KEY, _table(), _s3(), "in", "out")
        assert result["deleted"]["review_items"] == 0
        assert result["success"] is True

    def test_a_dry_run_does_not_purge_the_review_partition(self):
        store = MagicMock()
        delete_single_document(
            KEY, _table(), _s3(), "in", "out", dry_run=True, review_store=store
        )
        store.purge_document.assert_not_called()

    def test_a_purge_failure_is_reported_and_the_rest_of_the_cleanup_continues(self):
        table = _table()
        table.get_item.return_value = {"Item": {"PK": f"doc#{KEY}"}}
        store = MagicMock()
        store.purge_document.side_effect = RuntimeError("store down")
        result = delete_single_document(
            KEY, table, _s3(), "in", "out", review_store=store
        )
        assert result["success"] is False
        assert result["errors"] == ["Error purging review queue items: store down"]
        assert result["deleted"]["review_items"] == 0
        assert result["deleted"]["document_record"] is True, (
            "a review-store failure abandoned the tracking-record delete"
        )

    def test_the_batch_wrapper_passes_the_store_to_every_document(self):
        store = MagicMock()
        store.purge_document.return_value = 1
        result = delete_documents(
            ["a", "b"], _table(), _s3(), "in", "out", review_store=store
        )
        assert [c.args[0] for c in store.purge_document.call_args_list] == ["a", "b"]
        assert [r["deleted"]["review_items"] for r in result["results"]] == [1, 1]


@pytest.mark.unit
class TestDeleteDocuments:
    """delete_documents: the batch wrapper and continue_on_error."""

    def test_counts_are_tallied_across_documents(self):
        table = _table()
        s3 = _s3()
        result = delete_documents(["a", "b"], table, s3, "in", "out")
        assert result["total_count"] == 2
        assert result["deleted_count"] == 2
        assert result["failed_count"] == 0
        assert result["success"] is True

    def test_an_empty_list_succeeds_vacuously(self):
        result = delete_documents([], _table(), _s3(), "in", "out")
        assert result == {
            "success": True,
            "deleted_count": 0,
            "failed_count": 0,
            "total_count": 0,
            "results": [],
            "dry_run": False,
        }

    def test_continue_on_error_processes_every_document(self):
        # The default, and the right one for a bulk delete: one inaccessible object
        # should not strand the rest of the batch half-deleted.
        table = _table()
        # The first document's input listing faults; the others' succeed.
        s3 = _s3(
            input_pages=lambda key: [_ListingFailure("no")] if key == "a" else [{}]
        )
        result = delete_documents(["a", "b", "c"], table, s3, "in", "out")
        assert result["failed_count"] == 1
        assert result["deleted_count"] == 2
        assert len(result["results"]) == 3

    def test_continue_on_error_false_stops_at_the_first_failure(self):
        table = _table()
        # The first document's input listing faults; the others' succeed.
        s3 = _s3(
            input_pages=lambda key: [_ListingFailure("no")] if key == "a" else [{}]
        )
        result = delete_documents(
            ["a", "b", "c"], table, s3, "in", "out", continue_on_error=False
        )
        assert result["failed_count"] == 1
        assert len(result["results"]) == 1, "it kept going after the first failure"

    def test_the_dry_run_flag_is_reported_and_propagated(self):
        s3 = _s3()
        result = delete_documents(["a"], _table(), s3, "in", "out", dry_run=True)
        assert result["dry_run"] is True
        s3.delete_object.assert_not_called()

    def test_an_unexpected_error_is_recorded_per_document(self):
        # delete_single_document catches its own step failures, so reaching this handler
        # means something outside those steps broke. It still must not lose the key.
        table = _table()
        table.get_item.side_effect = None
        s3 = _s3()
        s3.get_paginator.side_effect = None
        result = delete_documents(["a"], table, s3, "in", "out")
        assert result["results"][0]["object_key"] == "a"


@pytest.mark.unit
class TestScanAllDocumentKeys:
    """_scan_all_document_keys: paginated scan with an optional status filter."""

    def test_every_page_is_collected(self):
        table = _table()
        table.scan.side_effect = [
            {"Items": [{"ObjectKey": "a"}], "LastEvaluatedKey": {"PK": "c"}},
            {"Items": [{"ObjectKey": "b"}]},
        ]
        assert len(_scan_all_document_keys(table)) == 2
        assert table.scan.call_args_list[1].kwargs["ExclusiveStartKey"] == {"PK": "c"}

    def test_without_a_filter_only_document_items_are_selected(self):
        # The scan is table-wide, so without the doc# condition it would also return
        # list and run items and the caller would try to delete them as documents.
        table = _table()
        _scan_all_document_keys(table)
        parts = _condition_parts(table.scan.call_args.kwargs["FilterExpression"])
        assert "begins_with" in parts
        assert "doc#" in parts
        assert "AND" not in parts, "an unrequested condition was added"

    def test_a_status_filter_is_ANDed_onto_the_document_condition(self):
        table = _table()
        _scan_all_document_keys(table, status_filter="FAILED")
        parts = _condition_parts(table.scan.call_args.kwargs["FilterExpression"])
        assert parts[0] == "AND"
        assert "doc#" in parts, "the doc# restriction was replaced rather than extended"
        assert "FAILED" in parts


@pytest.mark.unit
class TestGetDocumentsByBatch:
    """get_documents_by_batch: the selector that feeds a bulk delete."""

    def test_matching_documents_are_returned(self):
        table = _table()
        table.scan.return_value = {
            "Items": [
                {"ObjectKey": "batch-1/a.pdf"},
                {"ObjectKey": "batch-2/b.pdf"},
            ]
        }
        assert get_documents_by_batch(table, "batch-1") == ["batch-1/a.pdf"]

    def test_a_batch_id_selects_only_documents_under_that_batch(self):
        """The assertion that matters here is what is **not** selected (#1133).

        This result feeds `delete_documents`, so an over-match destroys documents the
        caller did not name and the failure direction is unrecoverable. The selector was
        an unanchored substring — `batch-1` also took `batch-10/…` and
        `archive/batch-1x/…` — while the parameter was documented as a prefix.

        ⚠️ **Matching the old docstring literally would not have fixed it.**
        `"batch-10/b.pdf".startswith("batch-1")` is true, so a bare prefix test still
        takes the neighbouring batch. The delimiter is what makes it correct, and that is
        the layout's own meaning: every site that writes a batch id into a key writes
        `f"{batch_id}/..."`.

        The negative members are spelled out individually rather than asserted as a
        count, so a future change that re-broadens the match names which key it took.
        """
        table = _table()
        table.scan.return_value = {
            "Items": [
                {"ObjectKey": "batch-1/a.pdf"},
                {"ObjectKey": "batch-1/nested/deep.pdf"},
                {"ObjectKey": "batch-10/b.pdf"},
                {"ObjectKey": "archive/batch-1x/c.pdf"},
                {"ObjectKey": "batch-2/d.pdf"},
                {"ObjectKey": "prefixed-batch-1/e.pdf"},
            ]
        }

        selected = get_documents_by_batch(table, "batch-1")

        assert selected == ["batch-1/a.pdf", "batch-1/nested/deep.pdf"]
        for not_selected in (
            "batch-10/b.pdf",
            "archive/batch-1x/c.pdf",
            "batch-2/d.pdf",
            "prefixed-batch-1/e.pdf",
        ):
            assert not_selected not in selected, (
                f"{not_selected} would be DELETED by a request for batch-1"
            )

    def test_an_empty_batch_id_is_refused_rather_than_selecting_anything(self):
        """The largest case the delimiter closes, and the one worth naming.

        The empty string is a substring of every key, so ``batch_id in object_key`` was
        **universally true**: measured against a four-key table, ``batch_id=""`` selected
        all four — including a key sharing no prefix with anything — and every selected
        key was passed to the deleter. Requiring the delimiter makes it select none,
        since no key starts with ``"/"``.

        ⚠️ **Reachability is narrower than "an empty argument deletes everything", and
        the distinction is worth keeping straight.** Both shipped entry points refuse a
        falsy selector *before* this function is reached — the SDK raises
        ``IDPConfigurationError("Must specify either batch_id or pattern")`` when both
        are falsy, and the CLI counts selectors with ``if x`` and exits 1 at zero. So
        the unbounded selection was reachable by a **direct call** to this public
        library function, not from ``idp-cli delete-documents`` or
        ``client.batch.delete_documents``.

        It is still worth a named test rather than a footnote: the guard lives in a
        different layer from the defect, so a refactor that moves or drops it re-opens
        an unbounded delete, and this function is exported for callers who have no
        guard at all.

        The refusal is now what closes it, and it is the stronger form: no key can be
        returned at all, and the scan is never issued, so neither reading of an empty
        selector — "everything" or "nothing" — can reach the deleter. `""` is not a
        batch and a caller who wants every document asks with `pattern="*"`.
        """
        table = _table()
        table.scan.return_value = {
            "Items": [
                {"ObjectKey": "batch-1/a.pdf"},
                {"ObjectKey": "batch-10/b.pdf"},
                {"ObjectKey": "archive/batch-1x/c.pdf"},
                {"ObjectKey": "other/d.pdf"},
            ]
        }

        with pytest.raises(ValueError, match="batch_id"):
            get_documents_by_batch(table, "")
        table.scan.assert_not_called()

    def test_a_batch_id_given_with_a_trailing_slash_behaves_the_same(self):
        """`--batch-id batch-1/` is an easy thing to type and must not select nothing."""
        table = _table()
        table.scan.return_value = {"Items": [{"ObjectKey": "batch-1/a.pdf"}]}
        assert get_documents_by_batch(table, "batch-1/") == ["batch-1/a.pdf"]

    def test_the_substring_behaviour_is_still_available_explicitly(self):
        """Narrowing the batch selector removes no capability: a caller who wants the
        broad match asks for it by pattern, where the breadth is visible in what they
        typed rather than implied by a parameter documented as a prefix."""
        table = _table()
        table.scan.return_value = {
            "Items": [
                {"ObjectKey": "batch-1/a.pdf"},
                {"ObjectKey": "batch-10/b.pdf"},
            ]
        }
        assert get_documents_by_pattern(table, "*batch-1*") == [
            "batch-1/a.pdf",
            "batch-10/b.pdf",
        ]

    def test_an_item_with_no_object_key_is_skipped(self):
        table = _table()
        table.scan.return_value = {"Items": [{"PK": "doc#x"}]}
        assert get_documents_by_batch(table, "batch") == []

    def test_a_scan_error_reaches_the_caller_instead_of_reading_as_no_matches(self):
        # Deleting nothing is the safe direction and a raise keeps it -- nothing is
        # selected either way. What `[]` cannot do is tell the caller apart from "no
        # matches", which is why the fault is not converted into one.
        table = _table()
        table.scan.side_effect = RuntimeError("throttled")
        with pytest.raises(RuntimeError, match="throttled"):
            get_documents_by_batch(table, "batch")

    def test_the_status_filter_is_forwarded(self):
        table = _table()
        get_documents_by_batch(table, "b", status_filter="COMPLETED")
        parts = _condition_parts(table.scan.call_args.kwargs["FilterExpression"])
        assert "COMPLETED" in parts


@pytest.mark.unit
class TestGetDocumentsByPattern:
    """get_documents_by_pattern: fnmatch globbing."""

    @pytest.mark.parametrize(
        "pattern, expected",
        [
            ("batch-1/*", ["batch-1/a.pdf"]),
            ("*/invoice*.pdf", ["batch-2/invoice-9.pdf"]),
            ("*2025*", ["2025/old.pdf"]),
            ("batch-?/a.pdf", ["batch-1/a.pdf"]),
            ("nomatch*", []),
        ],
    )
    def test_each_documented_pattern_form(self, pattern, expected):
        table = _table()
        table.scan.return_value = {
            "Items": [
                {"ObjectKey": "batch-1/a.pdf"},
                {"ObjectKey": "batch-2/invoice-9.pdf"},
                {"ObjectKey": "2025/old.pdf"},
            ]
        }
        assert get_documents_by_pattern(table, pattern) == expected

    def test_a_star_does_not_stop_at_a_slash(self):
        # fnmatch is not glob: `*` spans path separators. That makes `batch-*` broader
        # than a shell user expects, and this selector also feeds a delete.
        table = _table()
        table.scan.return_value = {"Items": [{"ObjectKey": "batch-1/sub/deep.pdf"}]}
        assert get_documents_by_pattern(table, "batch-1/*") == ["batch-1/sub/deep.pdf"]

    def test_a_scan_error_reaches_the_caller_instead_of_reading_as_no_matches(self):
        table = _table()
        table.scan.side_effect = RuntimeError("no")
        with pytest.raises(RuntimeError, match="no"):
            get_documents_by_pattern(table, "*")


# ---------------------------------------------------------------------------
# What the caller is told when a selection cannot be made (#1187)
# ---------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _dynamodb_client():
    """A DynamoDB client built offline, for its **modelled** exception classes.

    No call is made and no credential is used: botocore builds the client, and its
    `exceptions` factory, from the bundled service model alone. Placeholder credentials
    are passed explicitly because the gated pytest wrapper strips the AWS environment.
    """
    import botocore.session

    return botocore.session.get_session().create_client(
        "dynamodb",
        region_name="us-east-1",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",
    )


def _scan_error_codes() -> list[str]:
    """Every error shape the service model declares for ``Scan``.

    Derived, not listed. A hand-written set of codes records a belief about what
    DynamoDB raises, and the decision under test here — that no class arising in the
    scan may be turned into an empty selection — is only as good as the set it was made
    against. Five today, and every one of them is an operational fault rather than
    anything a caller could have got right: three throttles, a missing table, and a
    server-side error. The generic codes botocore does not model per operation
    (`AccessDeniedException`, `ValidationException`) arrive as the same `ClientError`.
    """
    model = _dynamodb_client().meta.service_model
    return sorted(shape.name for shape in model.operation_model("Scan").error_shapes)


def _operation_error_codes(operation: str) -> list[str]:
    """Every error shape the service model declares for ``operation``.

    Same reasoning as `_scan_error_codes`, for the two operations the delete path issues
    against a shard: a belief about which faults DynamoDB can answer a `Query` or a
    `DeleteItem` with is exactly the thing that should not be hand-written here.
    """
    model = _dynamodb_client().meta.service_model
    return sorted(shape.name for shape in model.operation_model(operation).error_shapes)


def _modelled_error(operation: str, code: str) -> ClientError:
    """The exception boto3 itself raises for ``code`` on ``operation``.

    An HTTP status is included because that is how a 5xx arrives — the retry decision for
    `InternalServerError` is made on the status rather than the code — and a fixture
    without one would test a shape the service never sends.
    """
    return _dynamodb_client().exceptions.from_code(code)(
        {
            "Error": {"Code": code, "Message": f"{code} from the service"},
            "ResponseMetadata": {
                "HTTPStatusCode": 500 if code == "InternalServerError" else 400
            },
        },
        operation,
    )


def _modelled_scan_error(code: str) -> ClientError:
    """The exception boto3 itself raises for ``code`` on a ``Scan``."""
    return _modelled_error("Scan", code)


def _numeric_object_key():
    """The value the resource layer yields for an ``ObjectKey`` stored as a number.

    `Table.scan` deserializes attributes before the caller sees them, so a record whose
    key was written as `N` arrives as a `Decimal` and neither selector can match it.
    Taken from boto3's own deserializer rather than invented, because the point of the
    fixture is that the failure is one the table can really produce.
    """
    return TypeDeserializer().deserialize({"N": "5"})


def _populated_table() -> MagicMock:
    """A table holding two documents of `batch-2`, so a selector has work to do."""
    table = _table()
    table.scan.return_value = {
        "Items": [{"ObjectKey": "batch-2/a.pdf"}, {"ObjectKey": "batch-2/b.pdf"}]
    }
    return table


@pytest.mark.unit
class TestASelectorFailureIsNotReportedAsSuccess:
    """The outcome a caller reads when the selection could not be made.

    The defect (#1187) was not that something raised — it did, inside the selector —
    but that the raise was converted into `[]` and the deleter then returned
    `success=True, deleted_count=0, total_count=0`. Measured on the code before this
    change, against a two-document table with `batch_id=None`: the selector logged
    `'NoneType' object has no attribute 'rstrip'` at ERROR and returned `[]`, and the
    delete reported exactly that success.

    So every assertion here is about what the caller gets back, driven the way a direct
    library caller drives it — select, then delete what was selected — and each class
    of failure is covered separately, since narrowing a handler one class at a time is
    how the other classes quietly lose their guarantee. The reachable path is the direct
    one: the CLI and the SDK both refuse a falsy selector in their own layer first.
    """

    def _select_and_delete(self, table, s3, batch_id=..., pattern=...):
        """Select, then delete the selection — one operation from where the caller sits.

        That is where the wrong signal showed: the selector's ERROR line went to the log
        while the *return value* of the pair said the delete had succeeded.
        """
        if pattern is ...:
            keys = get_documents_by_batch(table, batch_id)
        else:
            keys = get_documents_by_pattern(table, pattern)
        return delete_documents(keys, table, s3, "in", "out")

    def test_a_missing_batch_selector_is_refused_rather_than_reported_as_a_no_op(self):
        table, s3 = _populated_table(), _s3()

        with pytest.raises(TypeError, match="batch_id"):
            self._select_and_delete(table, s3, batch_id=None)

        assert s3.delete_object.call_count == 0
        assert table.delete_item.call_count == 0

    def test_a_missing_pattern_selector_is_refused_rather_than_reported_as_a_no_op(
        self,
    ):
        table, s3 = _populated_table(), _s3()

        with pytest.raises(TypeError, match="pattern"):
            self._select_and_delete(table, s3, pattern=None)

        assert s3.delete_object.call_count == 0

    @pytest.mark.parametrize(
        "bad",
        [None, 0, 7, b"batch-2", ["batch-2"], {"batch_id": "batch-2"}],
        ids=["none", "zero", "int", "bytes", "list", "dict"],
    )
    def test_any_non_string_selector_is_refused_by_both_selectors(self, bad):
        """A `batch_id` read out of a record can be any of these, not only `None`.

        `bytes` is the one worth spelling out: before this it raised a `TypeError` in
        the batch selector and was swallowed like the rest, while `0` raised an
        `AttributeError` — two classes and one silent `[]`, which is why the refusal is
        by type at the entry rather than by class at the handler.
        """
        for call in (get_documents_by_batch, get_documents_by_pattern):
            table = _populated_table()
            with pytest.raises(TypeError, match="must be a str"):
                call(table, bad)
            table.scan.assert_not_called()

    def test_an_empty_selector_is_refused_by_both_selectors(self):
        for call, name in (
            (get_documents_by_batch, "batch_id"),
            (get_documents_by_pattern, "pattern"),
        ):
            table = _populated_table()
            with pytest.raises(ValueError, match=name):
                call(table, "")
            table.scan.assert_not_called()

    def test_a_batch_that_holds_nothing_still_reports_success(self):
        """The refusal must not swallow the ordinary answer.

        An empty batch is not an error — cleaning up after a run that produced nothing
        is a legitimate no-op — and that is the whole reason `[]` cannot also stand for
        a failure. If this test and the ones above cannot both pass, the fix is wrong.
        """
        result = self._select_and_delete(_populated_table(), _s3(), batch_id="batch-9")

        assert result["success"] is True
        assert (result["deleted_count"], result["total_count"]) == (0, 0)

    def test_the_derived_set_of_scan_faults_is_not_empty(self):
        """The one premise the parametrisation below cannot assert about itself.

        Deriving the codes from the service model is what keeps them from being a
        hand-written belief about DynamoDB. But a derived set can also come back
        **empty**, and `@pytest.mark.parametrize` over an empty list collects as one
        *skip*, not a failure — measured here by replacing the derivation with `[]`:
        `1 failed, 14 passed, 1 skipped`, where the one failure is this test and the
        skip is the per-class check silently covering nothing. Without this, a
        botocore whose model no longer answers for `Scan` — a renamed accessor, a
        trimmed bundle — would take the whole propagation guarantee out and leave the
        gate green.

        What is deliberately **not** asserted here is that each code maps to a
        `ClientError`, although that is the premise behind treating one
        `except ClientError` as the plausible narrowing. `exceptions.from_code`
        synthesises a `ClientError` subclass for *any* string, so an `issubclass`
        check passes for a code the model does not declare at all and cannot fail:
        measured, appending an invented code left the class at `21 passed`. That
        premise is a property of how botocore generates its exception classes rather
        than of this service model, so the case for the separate `BotoCoreError` test
        beside the parametrised one has to stand on its own.
        """
        assert _scan_error_codes(), "no Scan fault came back from the service model"

    @pytest.mark.parametrize("code", _scan_error_codes())
    def test_every_fault_the_service_model_declares_for_scan_reaches_the_caller(
        self, code
    ):
        """A throttle, a missing table or a server error is not "the batch is empty".

        Each of these used to be logged and returned as `[]`, which both callers report
        as a success: the SDK as `BatchDeletionResult(success=True, deleted_count=0)`,
        the CLI as "No documents found for batch: …" with exit 0. The error code is
        asserted too, because a caller that wants to retry a throttle needs to be able
        to tell it from a missing table.
        """
        table, s3 = _populated_table(), _s3()
        table.scan.side_effect = _modelled_scan_error(code)

        with pytest.raises(ClientError) as raised:
            self._select_and_delete(table, s3, batch_id="batch-2")

        assert raised.value.response["Error"]["Code"] == code
        assert s3.delete_object.call_count == 0

    def test_a_client_side_botocore_failure_reaches_the_caller(self):
        """The other family: the request never got as far as a service error.

        `EndpointConnectionError` is a `BotoCoreError`, not a `ClientError`, so a
        handler narrowed to service errors alone would still convert this one into an
        empty selection.
        """
        table = _populated_table()
        table.scan.side_effect = EndpointConnectionError(
            endpoint_url="https://dynamodb.us-east-1.amazonaws.com/"
        )

        with pytest.raises(BotoCoreError):
            self._select_and_delete(table, _s3(), batch_id="batch-2")

    def test_a_fault_part_way_through_pagination_is_not_reported_as_an_empty_batch(
        self,
    ):
        """Losing pages already collected is the worst-reported version of this.

        Measured before the change: the first page's keys were discarded with the
        exception and `[]` came back, so a batch of any size read as empty whenever the
        second page was throttled.
        """
        table, s3 = _populated_table(), _s3()
        # The throttle is supplied once per attempt the retry ladder is allowed. One
        # entry short and the mock raises `StopIteration` on the retry instead, so the
        # test would be passing or failing for the double's reasons rather than the
        # module's.
        table.scan.side_effect = [
            {
                "Items": [{"ObjectKey": "batch-2/a.pdf"}],
                "LastEvaluatedKey": {"PK": "x"},
            },
            *(
                _modelled_scan_error("ProvisionedThroughputExceededException")
                for _ in range(RETRY_MAX_ATTEMPTS)
            ),
        ]

        with pytest.raises(ClientError):
            self._select_and_delete(table, s3, batch_id="batch-2")

        assert s3.delete_object.call_count == 0
        # The attempt count, not just the raise: this test supplies one throttle per
        # allowed attempt, so without it the test passes whether the scan is retried or
        # not — measured, removing the ladder from the scan left it green.
        assert table.scan.call_count == 1 + RETRY_MAX_ATTEMPTS, (
            "the throttled scan page was not retried before failing"
        )

    def test_a_throttled_scan_is_retried_before_the_selection_fails(self):
        """The selector path gets the same ladder, and the count is what says so.

        A throttle on the scan fails the *whole* batch delete once it propagates (#1187),
        so a momentary one must be retried first. Asserted on attempts, because a raise
        alone is produced with or without the ladder.
        """
        table = _populated_table()
        table.scan.side_effect = [
            _modelled_scan_error("ThrottlingException"),
            {"Items": [{"ObjectKey": "batch-2/a.pdf"}]},
        ]

        assert get_documents_by_batch(table, "batch-2") == ["batch-2/a.pdf"]
        assert table.scan.call_count == 2

    @pytest.mark.parametrize(
        "call, selector",
        [(get_documents_by_batch, "batch-2"), (get_documents_by_pattern, "batch-2/*")],
        ids=["batch", "pattern"],
    )
    def test_a_record_with_no_readable_key_is_not_reported_as_a_complete_delete(
        self, call, selector
    ):
        """The partial selection, which is the only case that deleted anything.

        A record with neither a ``doc#`` partition key nor a string ``ObjectKey`` has
        unknown membership, so it must stop the selection before the delete rather than
        be skipped: the handler this replaced returned the list built so far, and of two
        matching documents the first was deleted and reported as a complete success.
        DynamoDB cannot return such a record from this scan (``PK`` is a string hash key
        and the filter requires ``doc#``); a record that *does* carry ``PK`` is selected
        by it, which ``TestSelectionReadsThePartitionKey`` covers.
        """
        table, s3 = _populated_table(), _s3()
        table.scan.return_value = {
            "Items": [
                {"ObjectKey": "batch-2/a.pdf"},
                {"ObjectKey": _numeric_object_key()},
                {"ObjectKey": "batch-2/b.pdf"},
            ]
        }

        with pytest.raises(TypeError, match="neither a 'doc#' partition key"):
            keys = call(table, selector)
            delete_documents(keys, table, s3, "in", "out")

        assert s3.delete_object.call_count == 0


def _tracking_record(key: str, object_key=..., sk: str = "none") -> dict:
    """A tracking record as `Table.scan` yields it: ``PK`` is always a string.

    ``object_key`` defaults to ``key``, which is what every pipeline writer stores;
    pass another value for a malformed record, or ``None`` for a ``NULL`` attribute.
    Omit the attribute entirely with ``object_key=_ABSENT``.
    """
    item = {"PK": f"doc#{key}", "SK": sk}
    if object_key is ...:
        item["ObjectKey"] = key
    elif object_key is not _ABSENT:
        item["ObjectKey"] = object_key
    return item


_ABSENT = object()


@pytest.mark.unit
class TestSelectionReadsThePartitionKey:
    """#2165: one record with an unreadable ``ObjectKey`` must not fail the delete.

    Selection reads the document key from ``PK`` (the table's declared string hash key
    and the identity the deleter addresses), so a record whose ``ObjectKey`` is a
    number, ``NULL`` or absent is selected on the same terms as every other record,
    and a warning counts it.
    """

    @pytest.mark.parametrize(
        "malformed",
        [_numeric_object_key(), None, _ABSENT],
        ids=["decimal", "null", "absent"],
    )
    @pytest.mark.parametrize(
        "call, selector",
        [(get_documents_by_batch, "batch-2"), (get_documents_by_pattern, "batch-2/*")],
        ids=["batch", "pattern"],
    )
    def test_a_malformed_object_key_is_selected_by_its_partition_key(
        self, call, selector, malformed, caplog
    ):
        table, s3 = _table(), _s3()
        table.scan.return_value = {
            "Items": [
                _tracking_record("batch-2/a.pdf"),
                _tracking_record("batch-2/m.pdf", object_key=malformed),
                _tracking_record("batch-3/other.pdf", object_key=malformed),
                _tracking_record("batch-2/b.pdf"),
            ]
        }

        with caplog.at_level("WARNING", logger="idp_common.delete_documents"):
            keys = call(table, selector)

        assert keys == ["batch-2/a.pdf", "batch-2/m.pdf", "batch-2/b.pdf"]
        warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
        assert len(warnings) == 1, warnings
        # Only the selected record is named: `batch-3/other.pdf` is just as malformed
        # but outside the selection, and naming it would read as having deleted it.
        assert warnings[0].startswith("1 selected tracking record(s)"), warnings[0]
        assert "doc#batch-2/m.pdf" in warnings[0]
        assert "batch-3" not in warnings[0]

        result = delete_documents(keys, table, s3, "in", "out")
        assert result["total_count"] == 3
        assert [r["object_key"] for r in result["results"]] == keys

    def test_well_formed_records_log_no_warning(self, caplog):
        table = _table()
        table.scan.return_value = {"Items": [_tracking_record("batch-2/a.pdf")]}
        with caplog.at_level("WARNING", logger="idp_common.delete_documents"):
            assert get_documents_by_batch(table, "batch-2") == ["batch-2/a.pdf"]
        assert not [r for r in caplog.records if r.levelname == "WARNING"]

    def test_the_partition_key_wins_over_a_disagreeing_object_key(self):
        """``PK`` is what the deleter rebuilds as ``doc#<key>``, so it is the identity."""
        table = _table()
        table.scan.return_value = {
            "Items": [_tracking_record("batch-2/a.pdf", object_key="batch-9/a.pdf")]
        }
        assert get_documents_by_batch(table, "batch-2") == ["batch-2/a.pdf"]
        assert get_documents_by_batch(table, "batch-9") == []

    @pytest.mark.parametrize(
        "call, selector",
        [(get_documents_by_batch, "batch-2"), (get_documents_by_pattern, "*")],
        ids=["batch", "pattern"],
    )
    def test_a_string_partition_key_that_is_not_a_document_is_refused(
        self, call, selector
    ):
        """A ``list#`` row (excluded by the scan filter) must not be read as a document,
        neither by slicing its ``PK`` nor by falling back to its ``ObjectKey``."""
        table = _table()
        table.scan.return_value = {
            "Items": [
                _tracking_record("batch-2/a.pdf"),
                {"PK": "list#2026-11-20#s01", "SK": "x", "ObjectKey": "batch-2/x.pdf"},
            ]
        }
        with pytest.raises(TypeError, match="neither a 'doc#' partition key"):
            call(table, selector)

    @pytest.mark.parametrize(
        "call, selector",
        [(get_documents_by_batch, "batch-2"), (get_documents_by_pattern, "batch-2/*")],
        ids=["batch", "pattern"],
    )
    def test_a_document_with_run_records_is_selected_once(self, call, selector):
        """Each output-version run adds a ``run#<id>`` record under the same ``PK``,
        carrying ``ObjectKey`` too; selecting per record listed the document per run."""
        table, s3 = _table(), _s3()
        table.scan.return_value = {
            "Items": [
                _tracking_record("batch-2/a.pdf"),
                _tracking_record("batch-2/a.pdf", sk="run#r1"),
                _tracking_record("batch-2/b.pdf", sk="run#r1"),
                _tracking_record("batch-2/a.pdf", sk="run#r2"),
                _tracking_record("batch-2/b.pdf"),
            ]
        }
        keys = call(table, selector)
        assert keys == ["batch-2/a.pdf", "batch-2/b.pdf"]
        assert delete_documents(keys, table, s3, "in", "out")["total_count"] == 2


#: How the retryability partition below is expected to fall, by error code. Written out
#: rather than computed from the same checkers the implementation consults, which would
#: assert nothing. Taken from botocore's throttling and transient tables, which this
#: ladder consults and which are the same in botocore 1.42.97 and 1.44.22; the two
#: write-conflict shapes are the ones worth reading twice — those two checkers do not
#: treat either as retryable, so this ladder does not retry them, while a bare client
#: does retry `ReplicatedWriteConflictException` beneath it: `legacy` mode through a 409
#: policy of its own, `standard` mode through `ModeledRetryableChecker`, because the
#: service model marks it retryable (`test_botocore_retry_defaults.py` measures it).
RETRYABLE_BY_CODE = {
    "ThrottlingException": True,
    "ProvisionedThroughputExceededException": True,
    "RequestLimitExceeded": True,
    "InternalServerError": True,
    "ResourceNotFoundException": False,
    "ConditionalCheckFailedException": False,
    "ItemCollectionSizeLimitExceededException": False,
    "TransactionConflictException": False,
    "ReplicatedWriteConflictException": False,
}


@pytest.mark.unit
class TestAListEntryFaultIsNotReportedAsADeletedDocument:
    """What the *caller* reads when a list-entry query or delete faults (#1238).

    The defect was not that nothing raised. `_query_shard_for_object_key` caught its own
    exception and returned `[]`, the cascade above it caught anything the strategies
    raised and returned `False`, and `delete_single_document` records `False` as
    `list_entries: False` **with no error** — so `success` stayed `True` while a row
    stayed in the document list. Every assertion here is therefore about the returned
    result, not about something being raised somewhere inside.

    ⚠️ **One fixture detail inverts the result if it is got wrong.** `_delete_run_records`
    issues a `query` of its own against the same table, so a double that throttles *every*
    `query` makes the pre-fix code report `success=False` too — for the run-records
    failure, which has nothing to do with this defect — and the difference disappears.
    Only the shard query carries a `FilterExpression`, and that is what is throttled here.
    """

    @staticmethod
    def _table_whose_shard_query_faults(failure: BaseException) -> MagicMock:
        table = _table()
        table.get_item.return_value = {
            "Item": {"PK": f"doc#{KEY}", "QueuedTime": QUEUED}
        }

        def query(**kwargs):
            # ⚠️ **This discriminator is load bearing, so it refuses to guess.** It used
            # to read `"FilterExpression" in kwargs` — the shard query carried one and the
            # run-record query did not. When the shard query stopped carrying a
            # `FilterExpression` (it named the sort key, which DynamoDB refuses in a
            # `Query` filter — #1366) that test became "no call faults at all", and every
            # test in this class passed while asserting nothing: measured, 9 of them went
            # green on a `success is False` that was now `True`. A double that stops
            # recognising the call under test has to fail rather than fall through, which
            # is why the `else` below raises instead of returning an empty page.
            projection = kwargs.get("ProjectionExpression")
            if projection == _SHARD_QUERY_PROJECTION:
                raise failure
            if projection == _RUN_RECORD_PROJECTION:
                return {"Items": []}
            raise AssertionError(
                "this double no longer recognises the query it is meant to fault; "
                f"ProjectionExpression={projection!r}. Update "
                "_SHARD_QUERY_PROJECTION / _RUN_RECORD_PROJECTION rather than letting "
                "this class pass vacuously."
            )

        # A callable side_effect raises on every call, so the retry ladder cannot run the
        # double out of responses — a list would end in `StopIteration` instead.
        table.query.side_effect = query
        return table

    @pytest.mark.parametrize("code", _operation_error_codes("Query"))
    def test_every_modelled_query_fault_is_reported_as_a_failed_delete(self, code):
        table = self._table_whose_shard_query_faults(_modelled_error("Query", code))

        result = delete_single_document(KEY, table, _s3(), "in", "out")

        assert result["success"] is False
        assert result["deleted"]["list_entries"] is False
        assert any(code in message for message in result["errors"]), (
            f"a {code} on the shard query was not reported to the caller"
        )

    def test_the_derived_query_and_delete_fault_sets_are_not_empty(self):
        """The premise the parametrisation cannot assert about itself.

        `@pytest.mark.parametrize` over an empty list collects as a *skip*, not a
        failure, so a service model that stopped answering for these operations would
        take the whole guarantee out and leave the gate green.
        """
        assert _operation_error_codes("Query"), "no Query fault came from the model"
        assert _operation_error_codes("DeleteItem"), "no DeleteItem fault came back"

    def test_a_client_side_failure_is_reported_too(self):
        # `EndpointConnectionError` is a `BotoCoreError`, so a handler narrowed to
        # service errors alone would still turn this one into a successful delete.
        table = self._table_whose_shard_query_faults(
            EndpointConnectionError(endpoint_url="https://dynamodb.example/")
        )

        result = delete_single_document(KEY, table, _s3(), "in", "out")

        assert result["success"] is False
        assert result["deleted"]["list_entries"] is False

    def test_the_batch_wrapper_counts_it_as_a_failure(self):
        """The surface the web UI reads: it returns `deleted_count > 0 or failed_count
        == 0`, so this pair of counters is what flipped the reported outcome."""
        table = self._table_whose_shard_query_faults(
            _modelled_error("Query", "ThrottlingException")
        )

        result = delete_documents([KEY], table, _s3(), "in", "out")

        assert (result["success"], result["failed_count"]) == (False, 1)
        assert result["deleted_count"] == 0

    def test_the_document_record_is_kept_so_the_retry_can_finish_the_job(self):
        """A reported failure has to be one the user can act on.

        Every list-entry strategy is reached through the document record's `QueuedTime`.
        Deleting that record after a failed cleanup left the orphaned row unreachable: the
        retry found no metadata, ran no strategy, and reported `success=True` with the row
        still listed. So the record stays, and the second pass is asserted to complete.
        """
        failure = _modelled_error("Query", "ThrottlingException")
        table = self._table_whose_shard_query_faults(failure)

        first = delete_single_document(KEY, table, _s3(), "in", "out")

        assert first["success"] is False
        assert first["deleted"]["document_record"] is False
        assert {"PK": f"doc#{KEY}", "SK": "none"} not in [
            call.kwargs.get("Key") for call in table.delete_item.call_args_list
        ], "the record a retry needs to locate the list entry was deleted"

        # Second pass, the throttle over: the entry is found, deleted, and the record goes.
        table.query.side_effect = None
        table.query.return_value = {"Items": []}
        table.delete_item.return_value = {"Attributes": {"PK": "p"}}

        second = delete_single_document(KEY, table, _s3(), "in", "out")

        assert second["success"] is True
        assert second["deleted"]["list_entries"] is True
        assert second["deleted"]["document_record"] is True

    def test_an_s3_failure_still_does_not_hold_the_record_back(self):
        # The narrowing is to a list-entry failure specifically. An S3 problem must not
        # leave the tracking rows behind, or the document keeps appearing in listings.
        table = _table()
        table.get_item.return_value = {"Item": {"PK": f"doc#{KEY}"}}
        s3 = _s3()
        _fail_version_listings(s3)

        result = delete_single_document(KEY, table, s3, "in", "out")

        assert result["success"] is False
        assert result["deleted"]["document_record"] is True


@pytest.mark.unit
class TestAThrottleIsRetriedBeforeItBecomesAFailure:
    """`_call_with_retry`: the ladder that keeps the stricter reporting above usable.

    Propagating a fault and retrying nothing would turn a momentary throttle into a
    user-visible failed delete. Every assertion here counts *attempts* — a retry that is
    reasoned about rather than executed is not a retry — and the sleeps come from the
    module-level `recorded_sleeps` fixture, so the ladder's shape is asserted without
    the suite waiting for it.

    The engine throughout is `unittest.mock` with botocore's own modelled exception
    classes. **No DynamoDB and no `moto`**: what is under test is this module's reaction
    to a fault, and a fixture that cannot be made to throttle on demand cannot test it.
    """

    def test_a_throttle_that_clears_is_retried_and_then_succeeds(self, recorded_sleeps):
        table = _table()
        table.delete_item.side_effect = [
            _modelled_error("DeleteItem", "ThrottlingException"),
            _modelled_error("DeleteItem", "ThrottlingException"),
            {"Attributes": {"PK": "p"}},
        ]

        assert _try_exact_list_deletion(table, "pk", "sk", KEY) is True
        assert table.delete_item.call_count == 3
        assert recorded_sleeps == [0.2, 0.4]

    def test_a_sustained_throttle_raises_after_exactly_the_attempt_budget(
        self, recorded_sleeps
    ):
        table = _table()
        table.delete_item.side_effect = _modelled_error(
            "DeleteItem", "ThrottlingException"
        )

        with pytest.raises(ClientError) as raised:
            _try_exact_list_deletion(table, "pk", "sk", KEY)

        assert raised.value.response["Error"]["Code"] == "ThrottlingException"
        assert table.delete_item.call_count == RETRY_MAX_ATTEMPTS
        assert len(recorded_sleeps) == RETRY_MAX_ATTEMPTS - 1

    def test_the_original_fault_is_raised_and_not_a_wrapper(self):
        # A caller that inspects the error code — to tell a throttle from a missing table
        # — needs the exception the service sent, not something this module invented.
        original = _modelled_error("Query", "ProvisionedThroughputExceededException")
        table = _table()
        table.query.side_effect = original

        with pytest.raises(ClientError) as raised:
            _query_shard_for_object_key(table, "pk", KEY)

        assert raised.value is original

    @pytest.mark.parametrize(
        "code",
        sorted(set(_operation_error_codes("DeleteItem")) | {"ThrottlingException"}),
    )
    def test_each_modelled_fault_is_retried_only_if_another_attempt_could_help(
        self, code, recorded_sleeps
    ):
        """The partition, per code, with the universe closed over the service model.

        A code the model declares and this table does not name fails here rather than
        going untested, so a botocore release that adds one is a red test rather than a
        silent gap. Retrying a `ValidationException` or a missing table only delays the
        error while holding the caller; not retrying a throttle is the defect this whole
        change exists to avoid.
        """
        assert code in RETRYABLE_BY_CODE, (
            f"{code} is declared by the service model but this test says nothing about "
            "whether it should be retried"
        )
        table = _table()
        table.delete_item.side_effect = _modelled_error("DeleteItem", code)

        with pytest.raises(ClientError):
            _try_exact_list_deletion(table, "pk", "sk", KEY)

        if RETRYABLE_BY_CODE[code]:
            assert table.delete_item.call_count == RETRY_MAX_ATTEMPTS
            assert recorded_sleeps, f"{code} was not retried"
        else:
            assert table.delete_item.call_count == 1, f"{code} should not be retried"
            assert recorded_sleeps == []

    def test_a_non_aws_exception_is_raised_on_the_first_attempt(self, recorded_sleeps):
        # A bug in this module does not become correct on a second attempt.
        table = _table()
        table.query.side_effect = RuntimeError("a mistake in this module")

        with pytest.raises(RuntimeError):
            _query_shard_for_object_key(table, "pk", KEY)

        assert table.query.call_count == 1
        assert recorded_sleeps == []

    def test_a_connection_failure_is_retried(self, recorded_sleeps):
        # The client-side family: no service error came back at all.
        table = _table()
        table.query.side_effect = EndpointConnectionError(
            endpoint_url="https://dynamodb.example/"
        )

        with pytest.raises(BotoCoreError):
            _query_shard_for_object_key(table, "pk", KEY)

        assert table.query.call_count == RETRY_MAX_ATTEMPTS

    def test_the_backoff_grows_and_is_capped(self, monkeypatch, recorded_sleeps):
        """Bounded on purpose: this ladder sits *above* the client's own.

        A bare `boto3.resource("dynamodb")` retries beneath it in botocore's default
        mode (`legacy`, 10 DynamoDB attempts, before botocore 1.44.0; `standard`, 4,
        from 1.44.0), so the two layers multiply. The cap is what
        keeps the worst case this one adds a number that can be stated.
        """
        monkeypatch.setattr("idp_common.delete_documents.RETRY_MAX_ATTEMPTS", 8)
        table = _table()
        table.delete_item.side_effect = _modelled_error(
            "DeleteItem", "ThrottlingException"
        )

        with pytest.raises(ClientError):
            _try_exact_list_deletion(table, "pk", "sk", KEY)

        assert recorded_sleeps == [0.2, 0.4, 0.8, 1.6, 2.0, 2.0, 2.0]
        assert max(recorded_sleeps) <= RETRY_MAX_BACKOFF_SECONDS

    def test_the_helper_returns_the_call_result_untouched(self):
        # The ordinary path: one call, one return value, nothing added.
        call = MagicMock(return_value={"Items": [1, 2]})
        assert _call_with_retry("a read", call, Key={"PK": "p"}) == {"Items": [1, 2]}
        call.assert_called_once_with(Key={"PK": "p"})

    def test_the_ladder_stops_once_its_seconds_budget_is_spent(self, monkeypatch):
        """The limit that binds when each attempt is slow, which is the real case.

        One attempt here is a whole *client* call, and a client in botocore's `legacy`
        mode (the default before 1.44.0) spends up to 25.5s of its own retries inside one of them for
        DynamoDB — so four attempts of this ladder is up to 103s, past the 60s timeout on
        the delete resolver and the 29s on its dispatcher. A ladder that outlives its
        caller reports nothing at all.

        ⚠️ **The clock advances inside the call, not per read of `monotonic`.** A tick list
        consumed by each `monotonic()` read cannot tell this budget apart from one measuring
        only the sleeps — measured: with a tick list, starting the clock at the first
        *failure* rather than at entry leaves the test green, and that mutant bounds
        precisely the thing this budget exists to bound. With time passing per attempt it
        fails, because the mutant then affords a fourth attempt.
        """
        clock = {"now": 0.0}
        monkeypatch.setattr(
            "idp_common.delete_documents.time.monotonic", lambda: clock["now"]
        )
        table = _table()

        def a_slow_throttled_call(**kwargs):
            clock["now"] += 2.0  # each attempt is a whole client call, and slow
            raise _modelled_error("DeleteItem", "ThrottlingException")

        table.delete_item.side_effect = a_slow_throttled_call

        with pytest.raises(ClientError):
            _try_exact_list_deletion(table, "pk", "sk", KEY)

        assert table.delete_item.call_count == 3, (
            "the ladder kept retrying past its wall-clock budget"
        )

    def test_a_classifier_that_breaks_does_not_replace_the_service_fault(
        self, monkeypatch, recorded_sleeps
    ):
        """`RetryContext` is botocore-internal, so the classification can break.

        If a future botocore reads an attribute off the response object that the shim here
        does not carry, an unguarded classifier would raise `AttributeError` and the real
        service fault would be reachable only through `__context__`. The guard degrades to
        "do not retry" instead, which still gives the caller the fault it must report.
        """

        class Broken:
            def is_retryable(self, context):
                raise AttributeError("'_HttpStatus' object has no attribute 'headers'")

        monkeypatch.setattr("idp_common.delete_documents._THROTTLED_CHECKER", Broken())
        table = _table()
        table.delete_item.side_effect = _modelled_error(
            "DeleteItem", "ThrottlingException"
        )

        with pytest.raises(ClientError) as raised:
            _try_exact_list_deletion(table, "pk", "sk", KEY)

        assert raised.value.response["Error"]["Code"] == "ThrottlingException"
        assert table.delete_item.call_count == 1
        assert recorded_sleeps == []

    def test_the_seconds_budget_does_not_shorten_the_ordinary_ladder(self):
        # The budget must not cost the fast case any attempts: 1.4s of sleeps against a
        # 5s budget, so all four attempts run when each call returns immediately.
        table = _table()
        table.delete_item.side_effect = _modelled_error(
            "DeleteItem", "ThrottlingException"
        )

        with pytest.raises(ClientError):
            _try_exact_list_deletion(table, "pk", "sk", KEY)

        assert table.delete_item.call_count == RETRY_MAX_ATTEMPTS

    def test_a_retried_delete_that_already_landed_reports_nothing_deleted(self):
        """The residual worth knowing, in the direction that is safe.

        `DeleteItem` without a condition is idempotent, so a retry cannot delete twice or
        corrupt anything. What it can do is lose the *report*: if the first attempt
        removed the row and its response was lost, the retry returns no `Attributes` and
        this reads as "there was nothing to delete". That understates what happened; it
        never overstates it, and the caller's remedy — look again — is harmless.
        """
        table = _table()
        table.delete_item.side_effect = [
            _modelled_error("DeleteItem", "ThrottlingException"),
            {},  # the row is gone, but ALL_OLD cannot say who removed it
        ]

        assert _try_exact_list_deletion(table, "pk", "sk", KEY) is False
        assert table.delete_item.call_count == 2
