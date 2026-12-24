# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for the data-mart rollup Lambda.

Two modes: ``hourly`` (writes ``metering_hourly`` + ``control_plane_hourly``)
and ``daily`` (writes ``metering_daily`` from ``metering_hourly``).

Coverage focus:
- Mode dispatch (hourly vs daily)
- Idempotency (skip if partition already written)
- Time-window math (previous UTC hour / previous UTC day)
- Metering SQL shape (INSERT INTO ... SELECT with correct WHERE)
- Control-plane discovery (all IDP Lambdas minus data-plane)
- CloudWatch metric aggregation → row shape
- Component-label mapping heuristic
"""

import importlib.util
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest


# Load the Lambda module by path so we don't need it on the sys.path.
def _load_module():
    spec = importlib.util.spec_from_file_location(
        "data_mart_rollup",
        os.path.join(
            os.path.dirname(__file__),
            "../../../../../src/lambda/data_mart_rollup/index.py",
        ),
    )
    assert spec and spec.loader, "Could not load rollup Lambda module"
    with patch.dict(
        os.environ,
        {
            "REPORTING_DATABASE": "idp-reporting",
            "REPORTING_BUCKET": "test-reporting-bucket",
            "STACK_NAME": "idp-test-stack",
            "ATHENA_WORKGROUP": "primary",
        },
    ):
        with patch("boto3.client"):
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
    # Prepopulate the document_sections_* discovery cache to an empty list.
    # Rationale: the metering_hourly / metering_docs_hourly rollup INSERTs
    # call ``_build_doc_class_cte`` → ``_discover_document_sections_tables``
    # → ``_run_athena_query_with_results`` which paginates via
    # ``athena_client.get_query_results``. Under this file's patched
    # ``boto3.client``, that call returns a MagicMock whose ``get("NextToken")``
    # is always truthy — so the paginator ``while True:`` loop would spin
    # without a sleep and burn CPU + memory (past incident: had to reboot
    # the EC2 host). Prepopulating the cache short-circuits discovery to
    # ``[]``, so ``_build_doc_class_cte`` returns the empty-CTE fragment
    # instantly. Tests that specifically want to verify discovery behavior
    # override this cache directly.
    module._document_sections_tables_cache = []
    # The same hazard, on the module's other hand-rolled paginators.
    # ``_get_resources_by_tag`` and ``_feature_stack_names`` both loop until
    # ``response.get("PaginationToken")`` is falsy, which never happens for a
    # MagicMock response — so a test that reaches either one without stubbing
    # it spins a sleepless ``while True``, exactly as above.
    #
    # Every test that reaches the tag queries today stubs the function it
    # calls, so this default is for the ones that do not: one empty page with
    # no continuation token. It is set on the client rather than on either
    # function so that it covers whichever of them a future test reaches,
    # including one added later. A test wanting real pages overrides
    # ``get_resources`` directly, as the pagination tests do.
    module.tagging_client.get_resources.return_value = {
        "ResourceTagMappingList": [],
        "PaginationToken": "",
    }
    return module


@pytest.fixture
def rollup():
    """Reload the module fresh per test so global boto3 mocks don't leak."""
    return _load_module()


@pytest.mark.unit
class TestModeDispatch:
    def test_default_mode_is_hourly(self, rollup):
        """Ad-hoc console invocations with no payload default to hourly
        — the more common case. Failing safe = do the more useful thing."""
        with (
            patch.object(rollup, "_run_hourly", return_value={"mode": "hourly"}) as h,
            patch.object(rollup, "_run_daily") as d,
        ):
            result = rollup.handler({}, None)
        h.assert_called_once()
        d.assert_not_called()
        assert result["mode"] == "hourly"

    def test_explicit_daily_mode(self, rollup):
        with (
            patch.object(rollup, "_run_hourly") as h,
            patch.object(rollup, "_run_daily", return_value={"mode": "daily"}) as d,
        ):
            result = rollup.handler({"mode": "daily"}, None)
        h.assert_not_called()
        d.assert_called_once()
        assert result["mode"] == "daily"

    def test_unknown_mode_raises(self, rollup):
        with pytest.raises(ValueError, match="Unknown rollup mode"):
            rollup.handler({"mode": "weekly"}, None)

    def test_hourly_permanent_failure_reraises_as_valueerror(self, rollup):
        """Round-18 review fix (#209): the ``_run_hourly`` aggregator
        used to ``except Exception → raise RuntimeError`` which
        demoted ValueError (PERMANENT — DLQ immediately) to
        RuntimeError (RETRYABLE — burn both async-retry attempts).
        Now the class is preserved: if ANY sub-rollup raised
        ValueError, the aggregate raises ValueError.
        """
        with (
            patch.object(
                rollup, "_rollup_metering_hourly", side_effect=ValueError("permanent")
            ),
            patch.object(
                rollup, "_rollup_metering_docs_hourly", return_value={"skipped": False}
            ),
            patch.object(
                rollup, "_rollup_control_plane_hourly", return_value={"skipped": False}
            ),
        ):
            with pytest.raises(ValueError, match="permanent"):
                rollup._run_hourly()

    def test_hourly_retryable_failure_stays_runtimeerror(self, rollup):
        """Complement to the permanent test above: a RuntimeError from
        a sub-rollup (transient throttle, etc.) must remain
        RuntimeError so async retry replays.
        """
        with (
            patch.object(
                rollup,
                "_rollup_metering_hourly",
                side_effect=RuntimeError("throttled"),
            ),
            patch.object(
                rollup, "_rollup_metering_docs_hourly", return_value={"skipped": False}
            ),
            patch.object(
                rollup, "_rollup_control_plane_hourly", return_value={"skipped": False}
            ),
        ):
            with pytest.raises(RuntimeError, match="throttled"):
                rollup._run_hourly()


@pytest.mark.unit
class TestTimeWindows:
    """Time math is load-bearing — a bug here writes the wrong partition
    and either misses a whole hour of data or double-counts it."""

    def test_previous_hour_wraps_over_midnight(self, rollup):
        """00:00 UTC processes the previous day's last hour (23)."""
        with patch.object(rollup, "datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 8, 18, 0, 0, tzinfo=timezone.utc)
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            date, hour = rollup._previous_hour()
        assert date == "2026-08-17"
        assert hour == "23"

    def test_previous_hour_normal_case(self, rollup):
        with patch.object(rollup, "datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 8, 18, 14, 5, tzinfo=timezone.utc)
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            date, hour = rollup._previous_hour()
        assert date == "2026-08-18"
        assert hour == "13"

    def test_previous_day(self, rollup):
        with patch.object(rollup, "datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 8, 18, 0, 15, tzinfo=timezone.utc)
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            date = rollup._previous_day()
        assert date == "2026-08-17"

    def test_hour_window_returns_utc_bounds(self, rollup):
        start, end = rollup._hour_window("2026-08-18", "14")
        assert start == datetime(2026, 8, 18, 14, 0, tzinfo=timezone.utc)
        assert end == datetime(2026, 8, 18, 15, 0, tzinfo=timezone.utc)

    def test_anchor_from_event_time_pins_retry_to_trigger_time(self, rollup):
        """Async retry must roll up the ORIGINAL trigger's hour, not
        wall-clock. If EventBridge fires at 14:05 UTC for hour 13 and
        the first attempt fails at 15:07 UTC (crossing hour boundary),
        the retry must still target hour 13 — not accidentally start
        rolling up hour 14 by using datetime.now()."""
        event = {"time": "2026-08-18T14:05:00Z"}
        anchor = rollup._parse_anchor_time(event)
        assert anchor == datetime(2026, 8, 18, 14, 5, tzinfo=timezone.utc)
        date, hour = rollup._previous_hour(anchor)
        assert (date, hour) == ("2026-08-18", "13")

    def test_anchor_without_event_time_falls_back_to_now(self, rollup):
        """Manual `aws lambda invoke` payloads don't include a `time`
        field. Fall back to wall-clock so the escape hatch keeps working."""
        with patch.object(rollup, "datetime") as mock_dt:
            mock_dt.now.return_value = datetime(
                2026, 8, 18, 15, 30, tzinfo=timezone.utc
            )
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            # patch also patches datetime.fromisoformat inside the module,
            # so provide a passthrough
            mock_dt.fromisoformat.side_effect = datetime.fromisoformat
            anchor = rollup._parse_anchor_time({})
        assert anchor.hour == 15

    def test_anchor_malformed_event_time_falls_back_to_now(self, rollup):
        """A garbage `time` field must not crash the rollup — fall back
        to now() with a warning. Prod ain't the place to enforce ISO 8601."""
        with patch.object(rollup, "datetime") as mock_dt:
            mock_dt.now.return_value = datetime(
                2026, 8, 18, 15, 30, tzinfo=timezone.utc
            )
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            # fromisoformat is called on the raw string — make it raise
            mock_dt.fromisoformat.side_effect = ValueError("not iso")
            anchor = rollup._parse_anchor_time({"time": "definitely-not-a-timestamp"})
        assert anchor.hour == 15

    def test_anchor_prefers_state_machine_anchor_over_event_time(self, rollup):
        """Migration state-machine tasks receive ``event["anchor"]``
        stamped once by the dispatcher; every task in the state machine
        must pin to that shared anchor rather than re-resolving its own
        ``now()``. Regression pin for the cross-midnight anchor-drift
        defect: if InitialPurge, PlanChunks and BackfillDailyRange
        each fall back to their own ``now()``, an execution crossing
        UTC midnight sees the purge and rebuild windows disagree by
        one day and the oldest daily partition never gets rebuilt."""
        event = {
            "anchor": "2026-09-22T23:55:00Z",
            "time": "2026-09-22T23:59:00Z",  # would resolve differently
        }
        anchor = rollup._parse_anchor_time(event)
        # ``anchor`` wins over ``time``.
        assert anchor == datetime(2026, 9, 22, 23, 55, tzinfo=timezone.utc)


@pytest.mark.unit
class TestMeteringHourlyRollup:
    """The core value-add: partition + skip-if-exists + INSERT SQL."""

    def test_skips_when_partition_already_written(self, rollup):
        """Idempotency guard — if the target partition has any rows, we
        MUST NOT run the INSERT again. Duplicate EventBridge fires would
        double-count otherwise."""
        with (
            patch.object(rollup, "_partition_already_written", return_value=True),
            patch.object(rollup, "_run_athena") as mock_athena,
        ):
            result = rollup._rollup_metering_hourly("2026-08-18", "13")
        assert result["skipped"] is True
        assert result["reason"] == "partition_exists"
        mock_athena.assert_not_called()

    def test_insert_sql_filters_to_target_partition(self, rollup):
        """The INSERT ... SELECT must scope to the target (date, hour)
        via a WHERE clause with partition columns — otherwise we'd
        scan (and re-aggregate) the whole table."""
        captured_sql = []
        with (
            patch.object(rollup, "_partition_already_written", return_value=False),
            patch.object(
                rollup,
                "_run_athena",
                side_effect=lambda sql, **_kw: captured_sql.append(sql) or "qid-123",
            ),
        ):
            result = rollup._rollup_metering_hourly("2026-08-18", "13")
        assert result["skipped"] is False
        assert result["query_execution_id"] == "qid-123"
        sql = captured_sql[0]
        assert "INSERT INTO" in sql
        assert '"metering_hourly"' in sql
        assert "FROM" in sql and '"metering"' in sql
        assert "date = '2026-08-18'" in sql
        assert "hour = '13'" in sql
        # Must GROUP BY the rollup dimensions
        assert "GROUP BY" in sql
        # Pages + doc counts DO NOT belong in this table — they fan out
        # by service_api. They live in metering_docs_hourly instead.
        assert "sum_pages" not in sql, (
            "metering_hourly must NOT compute sum_pages — number_of_pages "
            "is stamped on every metering row and grouping by service_api "
            "would multiply pages by the number of (service_api, unit) "
            "combinations a doc touched (6x for a typical doc)."
        )
        assert "n_doc_events" not in sql, (
            "metering_hourly must NOT compute n_doc_events — same "
            "fan-out problem as sum_pages. Doc-grain counts belong "
            "in metering_docs_hourly."
        )

    def test_hourly_insert_passes_idempotency_key(self, rollup):
        """Round-16 review fix: on Lambda async retry, ``start_query_execution``
        must receive a stable ``ClientRequestToken`` so Athena returns the
        SAME QueryExecutionId instead of double-writing the partition
        against propagation-lagged Glue metadata.

        Round-17 review fix: the key MUST also be 32-128 chars —
        Athena's ClientRequestToken rejects shorter tokens at boto3
        client-side validation before the query ever reaches Athena,
        which turned every hourly/daily rollup into a total outage.
        """
        captured_kwargs = {}
        with (
            patch.object(rollup, "_partition_already_written", return_value=False),
            patch.object(
                rollup,
                "_run_athena",
                side_effect=lambda sql, **kw: captured_kwargs.update(kw) or "qid",
            ),
        ):
            rollup._rollup_metering_hourly("2026-08-27", "13")
        # A stable, deterministic idempotency key must have been passed,
        # keyed on (table, date, hour).
        assert "idempotency_key" in captured_kwargs
        tok = captured_kwargs["idempotency_key"]
        assert "metering_hourly" in tok
        assert "2026-08-27" in tok
        assert "13" in tok
        # Athena's hard requirement: 32-128 chars.
        assert 32 <= len(tok) <= 128, (
            f"ClientRequestToken length {len(tok)} outside Athena's 32-128 range: {tok!r}"
        )
        # Alphabet: letters, digits, dash, underscore. Anything else
        # (whitespace, dots from dates, colons from timestamps) has to
        # have been sanitized out.
        import re as _re

        assert _re.fullmatch(r"[A-Za-z0-9_-]+", tok), (
            f"ClientRequestToken has invalid chars: {tok!r}"
        )

    def test_all_four_rollup_idempotency_keys_clear_athena_length_floor(self, rollup):
        """Round-17 blocker regression pin: all four rollup INSERTs
        (metering_hourly, metering_docs_hourly, metering_daily,
        metering_docs_daily) must produce ClientRequestToken values in
        Athena's 32-128 range. The round-16 f-string keys built 25-34
        chars, so 3 of 4 rollup fires threw ParamValidationError at
        boto3 client-side validation on every scheduled invocation.
        """
        for table, date, hour in [
            ("metering_hourly", "2026-08-27", "13"),
            ("metering_docs_hourly", "2026-08-27", "13"),
            ("metering_daily", "2026-08-27", None),
            ("metering_docs_daily", "2026-08-27", None),
        ]:
            k = rollup._idempotency_key(table, date, hour)
            assert 32 <= len(k) <= 128, (
                f"Idempotency key for {table} ({len(k)} chars): {k!r}"
            )

    def test_idempotency_key_distinct_partitions_never_collide_with_long_stack_name(
        self, rollup, monkeypatch
    ):
        """Round-18 review fix (#249): the round-17 implementation
        prepended the (long) stack-scoped prefix and truncated the
        whole key at 128 chars. On a stack whose name is long enough
        (well within CFN's 128-char stack-name limit), truncation
        would chop the trailing (table, date, hour) discriminator and
        distinct partitions could collide on the same Athena
        ClientRequestToken. Athena's dedup would then return the
        earlier query's SUCCEEDED QueryExecutionId and the second
        INSERT would silently no-op — the rollup would appear healthy
        while some partitions were missing.

        Fix: place the discriminator FIRST, then the prefix. Any
        truncation eats stack-name bloat, not distinguishing state.
        """
        # A worst-case stack name that would definitely blow the 128
        # cap if the prefix went first.
        long_stack = "idp-dev-" + ("verylongname" * 12)
        monkeypatch.setattr(rollup, "STACK_NAME", long_stack)
        monkeypatch.setattr(
            rollup, "_IDEMPOTENCY_KEY_PREFIX", f"idp-rollup-{long_stack}"
        )
        keys = set()
        for table, date, hour in [
            ("metering_hourly", "2026-08-27", "13"),
            ("metering_hourly", "2026-08-27", "14"),
            ("metering_hourly", "2026-08-28", "13"),
            ("metering_docs_hourly", "2026-08-27", "13"),
            ("metering_daily", "2026-08-27", None),
            ("metering_docs_daily", "2026-08-27", None),
        ]:
            k = rollup._idempotency_key(table, date, hour)
            assert 32 <= len(k) <= 128, (
                f"{table}/{date}/{hour}: length {len(k)} outside 32-128: {k!r}"
            )
            assert k not in keys, (
                f"COLLISION on {table}/{date}/{hour}: {k!r} — long-stack "
                f"truncation just chopped the discriminator (round-18 #249)"
            )
            keys.add(k)


@pytest.mark.unit
class TestMeteringDocsHourlyRollup:
    """Doc-grain rollup fixes the fan-out bug: number_of_pages is a
    document-level value stamped identically on every metering row for
    that doc, so ``SUM(number_of_pages) GROUP BY service_api`` returns
    6× the true page count for a doc that hit 6 (service_api, unit)
    combinations. metering_docs_hourly aggregates at (hour, config_version)
    grain via a MAX-per-doc subquery.
    """

    def test_docs_rollup_sql_uses_doc_grain_subquery(self, rollup):
        """The SQL MUST use MAX(number_of_pages) per document in an inner
        subquery before aggregating — otherwise pages fan out by
        service_api count."""
        captured = []
        with (
            patch.object(rollup, "_partition_already_written", return_value=False),
            patch.object(
                rollup,
                "_run_athena",
                side_effect=lambda sql, **_kw: captured.append(sql) or "qid-docs",
            ),
        ):
            result = rollup._rollup_metering_docs_hourly("2026-08-18", "13")
        assert result["skipped"] is False
        sql = captured[0]
        assert '"metering_docs_hourly"' in sql
        # Doc-grain subquery — MAX-collapses pages before outer aggregate.
        # The doc_class widening (grain now includes document_class) added a
        # LEFT JOIN with the doc_class CTE, so the metering table is aliased
        # ``m`` and the column reference is now ``m.number_of_pages``.
        assert "MAX(m.number_of_pages)" in sql or "MAX(number_of_pages)" in sql
        # Grain is (hour_ts, config_version, document_class) — NOT service_api
        # / unit. The CTE prefix ``WITH doc_class AS (SELECT ...)`` is stripped
        # so the outer-SELECT slice below isn't polluted by the CTE's inner
        # SELECT (which selects nulls for the fallback-only path).
        _after_insert = sql.split("INSERT", 1)[1]
        _after_cte = (
            _after_insert.split(")", 1)[1]
            if "WITH doc_class" in _after_insert
            else _after_insert
        )
        outer_select_cols = _after_cte.split("SELECT", 1)[1].split("FROM", 1)[0]
        assert "service_api" not in outer_select_cols, (
            "Outer SELECT must not include service_api or unit as dims — "
            "that's the fan-out bug this table exists to avoid."
        )
        assert "date = '2026-08-18'" in sql
        assert "hour = '13'" in sql

    def test_docs_rollup_skips_when_partition_exists(self, rollup):
        """Idempotency guard."""
        with (
            patch.object(rollup, "_partition_already_written", return_value=True),
            patch.object(rollup, "_run_athena") as mock_athena,
        ):
            result = rollup._rollup_metering_docs_hourly("2026-08-18", "13")
        assert result["skipped"] is True
        mock_athena.assert_not_called()


@pytest.mark.unit
class TestMeteringDailyRollup:
    def test_reads_from_metering_hourly_not_raw(self, rollup):
        """The daily rollup reads the already-aggregated ``metering_hourly``
        table, not raw ``metering``. Reading raw would defeat the purpose
        of the hourly rollup (same GB scan, twice the work).
        """
        captured_sql = []
        with (
            patch.object(rollup, "_partition_already_written", return_value=False),
            patch.object(rollup, "_require_hourly_matches_raw_metering"),
            patch.object(
                rollup,
                "_run_athena",
                side_effect=lambda sql, **_kw: captured_sql.append(sql) or "qid-456",
            ),
        ):
            rollup._run_daily()
        # Two INSERTs — one to metering_daily (cost), one to metering_docs_daily
        # (volume/pages). Both read from their sibling hourly rollup, not raw.
        joined = " ".join(captured_sql)
        assert '"metering_daily"' in joined
        assert '"metering_docs_daily"' in joined
        assert '"metering_hourly"' in joined
        assert '"metering_docs_hourly"' in joined
        # metering_daily is cost-only — no fanned-out volume columns
        cost_sql = next(s for s in captured_sql if '"metering_daily"' in s)
        assert "sum_pages" not in cost_sql
        assert "n_doc_events" not in cost_sql
        # metering_docs_daily has doc-grain fields
        docs_sql = next(s for s in captured_sql if '"metering_docs_daily"' in s)
        assert "SUM(n_docs)" in docs_sql
        assert "SUM(sum_pages)" in docs_sql

    def test_daily_skip_when_partition_exists(self, rollup):
        with (
            patch.object(rollup, "_partition_already_written", return_value=True),
            patch.object(rollup, "_require_hourly_matches_raw_metering"),
            patch.object(rollup, "_run_athena") as mock_athena,
        ):
            result = rollup._run_daily()
        assert result["skipped"] is True
        mock_athena.assert_not_called()

    def test_daily_raises_when_hourly_missing_a_populated_hour(self, rollup):
        """Missing any hour that RAW metering has data for must abort the
        daily rollup — that's the "hourly rollup transiently failed" case
        the guard exists to catch. Async retry will replay after the
        hourly catches up."""

        # Simulate: raw has hours 00-23 with data; metering_hourly missing hour 23
        # (the exact boundary case where the 23:xx hourly rollup failed retries).
        raw_hours = [[f"{h:02d}"] for h in range(24)]
        hourly_hours = [[f"{h:02d}"] for h in range(23)]

        def fake_query(sql, **_kwargs):
            return (
                raw_hours
                if '"metering"' in sql and "hourly" not in sql
                else hourly_hours
            )

        with (
            patch.object(rollup, "_partition_already_written", return_value=False),
            patch.object(
                rollup, "_run_athena_query_with_results", side_effect=fake_query
            ),
        ):
            with pytest.raises(RuntimeError, match="missing hours"):
                rollup._run_daily()

    def test_daily_check_passes_when_hourly_matches_raw(self, rollup):
        """Sanity — every hour that has raw data is rolled up. Guard passes
        even when the day is only partially populated (e.g. deploy day)."""
        # Deploy-day scenario: raw metering has hours 12-19 only.
        # metering_hourly has the same hours 12-19. Should PASS the guard.
        partial_hours = [[f"{h:02d}"] for h in range(12, 20)]
        captured_sql = []

        def fake_query(_sql, **_kwargs):
            return partial_hours  # both queries return the same partial set

        with (
            patch.object(rollup, "_partition_already_written", return_value=False),
            patch.object(
                rollup, "_run_athena_query_with_results", side_effect=fake_query
            ),
            patch.object(
                rollup,
                "_run_athena",
                side_effect=lambda sql, **_kw: captured_sql.append(sql) or "qid-789",
            ),
        ):
            result = rollup._run_daily()
        assert result["skipped"] is False
        # The INSERT must actually run when the check passes.
        assert any("INSERT INTO" in s for s in captured_sql)

    def test_daily_check_passes_when_day_has_no_data_at_all(self, rollup):
        """A day with zero raw metering data (idle stack, holiday) should
        NOT block the daily rollup — the INSERT writes zero rows, but the
        partition is 'sealed' with a legitimate empty result."""
        empty = []

        def fake_query(_sql, **_kwargs):
            return empty

        captured_sql = []
        with (
            patch.object(rollup, "_partition_already_written", return_value=False),
            patch.object(
                rollup, "_run_athena_query_with_results", side_effect=fake_query
            ),
            patch.object(
                rollup,
                "_run_athena",
                side_effect=lambda sql, **_kw: captured_sql.append(sql) or "qid-empty",
            ),
        ):
            result = rollup._run_daily()
        assert result["skipped"] is False
        assert any("INSERT INTO" in s for s in captured_sql)

    def test_daily_check_passes_when_hourly_is_empty_deploy_day(self, rollup):
        """Deploy-day case: raw ``metering`` has hours that predate the
        rollup Lambda existing, and ``metering_hourly`` is completely
        empty for the target date. The hourly cron only ever targets
        ``previous_hour(anchor)``, so those pre-deploy hours will never
        be backfilled. The guard must treat empty hourly as "first run"
        and skip — a strict guard here would poison the first-ever daily
        rollup forever (idempotency skip). Regression pin for round-3
        review finding: first-daily-after-deploy fails permanently.

        Round-13 review fix: ``_hourly_ever_written`` now also probes raw
        metering on PRIOR dates — a stack running >24h with a broken
        hourly rollup would previously mask as deploy-day (both hourly
        and target-date-only signals empty). This test simulates the
        genuine day-1 deploy: raw has target-date-only data, and NEITHER
        the hourly-prior probe NOR the raw-prior probe returns anything.
        """
        # Raw metering: 5 hours on TARGET date. Hourly: EMPTY. Prior-date
        # probes (WHERE date < 'X') return empty in the true day-1 case.
        raw_hours = [[f"{h:02d}"] for h in range(0, 5)]
        hourly_hours = []

        calls = {"n": 0}

        def fake_query(sql, **_kwargs):
            calls["n"] += 1
            # Prior-date probes (LIMIT 1 with WHERE date < ...) — the
            # round-13 fix probes BOTH metering_hourly and raw metering
            # here. A genuine day-1 deploy has zero rows on both.
            if "WHERE date <" in sql:
                return []
            if 'FROM "reporting"."metering_hourly"' in sql or "metering_hourly" in sql:
                return hourly_hours
            return raw_hours

        captured_sql = []
        with (
            patch.object(rollup, "_partition_already_written", return_value=False),
            patch.object(
                rollup, "_run_athena_query_with_results", side_effect=fake_query
            ),
            patch.object(
                rollup,
                "_run_athena",
                side_effect=lambda sql, **_kw: (
                    captured_sql.append(sql) or "qid-first-run"
                ),
            ),
        ):
            result = rollup._run_daily()
        assert result["skipped"] is False
        # The INSERT must actually run — the guard must not have blocked us.
        assert any("INSERT INTO" in s for s in captured_sql)

    def test_daily_check_fires_on_multi_day_outage_masking_as_deploy_day(self, rollup):
        """Round-13 review fix: a multi-day hourly outage would previously
        look identical to a legitimate deploy-day (metering_hourly empty
        on target AND on every prior date), and the guard would
        incorrectly SKIP, letting a 0-doc daily land and lock idempotently.

        The fix: ``_hourly_ever_written`` also probes raw ``metering`` on
        prior dates — if raw shows the stack was processing docs before
        the target date, this can't be day-1, so the guard MUST fire on
        empty target-date hourly.
        """
        raw_hours = [[f"{h:02d}"] for h in range(0, 5)]
        hourly_hours = []  # target-date hourly empty

        def fake_query(sql, **_kwargs):
            # Prior-date HOURLY probe (day-1 signal 1) — empty.
            if 'FROM "reporting"."metering_hourly"' in sql and "WHERE date <" in sql:
                return []
            # Prior-date RAW probe (day-1 signal 2) — POPULATED, so we're
            # NOT day-1. The stack was up on prior dates but the hourly
            # rollup wasn't running (outage). Guard MUST fire.
            if 'FROM "reporting"."metering"' in sql and "WHERE date <" in sql:
                return [["1"]]
            if 'FROM "reporting"."metering_hourly"' in sql or "metering_hourly" in sql:
                return hourly_hours
            return raw_hours

        with (
            patch.object(rollup, "_partition_already_written", return_value=False),
            patch.object(
                rollup, "_run_athena_query_with_results", side_effect=fake_query
            ),
            patch.object(rollup, "_run_athena") as mock_athena,
        ):
            with pytest.raises(RuntimeError, match="systematic failure"):
                rollup._run_daily()
        mock_athena.assert_not_called()  # INSERT must not fire

    def test_daily_check_ignores_raw_hours_before_earliest_hourly(self, rollup):
        """Round-3 fix: the guard scopes its "raw ⊆ hourly" check to hours
        ≥ the earliest hour actually written to ``metering_hourly``.
        Any earlier raw hour is treated as pre-deploy history that the
        hourly cron will never backfill (see the deploy-day case above).
        """
        # Raw has 00..09; hourly starts at 05 (deploy at 05:00).
        raw_hours = [[f"{h:02d}"] for h in range(0, 10)]
        hourly_hours = [[f"{h:02d}"] for h in range(5, 10)]

        def fake_query(sql, **_kwargs):
            if "metering_hourly" in sql:
                return hourly_hours
            return raw_hours

        captured_sql = []
        with (
            patch.object(rollup, "_partition_already_written", return_value=False),
            patch.object(
                rollup, "_run_athena_query_with_results", side_effect=fake_query
            ),
            patch.object(
                rollup,
                "_run_athena",
                side_effect=lambda sql, **_kw: captured_sql.append(sql) or "qid-scoped",
            ),
        ):
            result = rollup._run_daily()
        # Hours 00-04 exist in raw but predate hourly rollup — must NOT
        # trigger the missing-hours error. INSERT should run.
        assert result["skipped"] is False
        assert any("INSERT INTO" in s for s in captured_sql)

    def test_dropped_hourly_and_empty_raw_treats_as_day_one(self, rollup):
        """Round-16 review fix (regression of round-15): a dropped
        hourly table with NO raw-metering history → day-1 signal
        (return False so ``is_deploy_day`` becomes True).
        """

        def fake_query(sql, **_kwargs):
            if "metering_hourly" in sql:
                raise RuntimeError("TABLE_NOT_FOUND: metering_hourly does not exist")
            return []  # raw metering has no prior-date rows either

        with patch.object(
            rollup, "_run_athena_query_with_results", side_effect=fake_query
        ):
            assert rollup._hourly_ever_written(before_date="2026-08-27") is False

    def test_dropped_hourly_but_raw_has_history_returns_true(self, rollup):
        """Round-16 review fix: if hourly is missing but raw metering
        still has prior-date rows, we are NOT day-1. Round-15's fix
        returned False here, misclassifying a real outage as deploy-day
        and letting a 0-doc daily land. Now: fall through to raw probe;
        raw with prior data → return True → guard fires as expected.
        """

        def fake_query(sql, **_kwargs):
            if "metering_hourly" in sql:
                raise RuntimeError("TABLE_NOT_FOUND: metering_hourly does not exist")
            # Raw metering has prior-date history — NOT day-1.
            return [["1"]]

        with patch.object(
            rollup, "_run_athena_query_with_results", side_effect=fake_query
        ):
            assert rollup._hourly_ever_written(before_date="2026-08-27") is True

    def test_daily_guards_only_sub_hourly_of_the_daily_being_written(self, rollup):
        """Round-15 review fix #4: when metering_daily is already
        committed but metering_docs_daily is not, an unrelated gap in
        ``metering_hourly`` must NOT block the docs-daily write. Guard
        only ``metering_docs_hourly`` in that case.
        """
        raw_hours = [[f"{h:02d}"] for h in range(0, 5)]
        docs_hourly_hours = [[f"{h:02d}"] for h in range(0, 5)]

        def fake_query(sql, **_kwargs):
            if "WHERE date <" in sql:
                return []  # deploy-day-ish probe
            if 'FROM "reporting"."metering_hourly"' in sql:
                # Intentionally return a GAP — this should NOT be checked
                # because metering_daily is already written.
                return [["00"], ["04"]]
            if 'FROM "reporting"."metering_docs_hourly"' in sql:
                return docs_hourly_hours
            return raw_hours  # raw

        def partition_written(table, date, hour=None):  # noqa: ARG001
            return table == "metering_daily"

        captured_sql = []
        with (
            patch.object(
                rollup, "_partition_already_written", side_effect=partition_written
            ),
            patch.object(
                rollup, "_run_athena_query_with_results", side_effect=fake_query
            ),
            patch.object(
                rollup,
                "_run_athena",
                side_effect=lambda sql, **_kw: captured_sql.append(sql) or "qid",
            ),
        ):
            result = rollup._run_daily()
        # metering_daily skipped (already written); docs-daily INSERT
        # must have fired despite the fake gap in metering_hourly.
        assert result["metering_daily"] == {"skipped": True}
        assert result["metering_docs_daily"]["skipped"] is False
        # DATABASE comes from the test fixture env var; assert only the
        # table-name and INSERT verb.
        assert any(
            "INSERT INTO" in s and "metering_docs_daily" in s for s in captured_sql
        )
        # The metering_hourly gap MUST not have triggered a guard raise
        # (its daily is idempotency-skipped, so the gap can't affect us).
        assert not any(
            "INSERT INTO" in s and '"metering_daily"' in s for s in captured_sql
        )


@pytest.mark.unit
class TestTagPaginatorsTerminateUnderTheFixture:
    """The fixture must not let a hand-rolled paginator spin forever.

    ⚠️ The module pages the tag API with ``while True`` until
    ``response.get("PaginationToken")`` is falsy. A MagicMock returns a truthy
    MagicMock for that, so the loop is endless and sleepless: it burns CPU and
    memory rather than failing, and a whole-file run simply never finishes. It
    is the same trap the ``_document_sections_tables_cache`` prepopulation in
    the loader exists to avoid, on a different client.

    This asserts the loader's PRECONDITION rather than the looping behaviour,
    deliberately. A test that called the paginator to prove it terminates would
    hang instead of failing if the default were removed, and a hanging test
    reports nothing at all — so the precondition is asserted instead of the
    loop.
    """

    def test_the_tagging_client_answers_with_a_real_terminating_page(self, rollup):
        response = rollup.tagging_client.get_resources()
        assert isinstance(response, dict), (
            "the tagging client returns a MagicMock, so any unstubbed "
            "hand-rolled paginator in the module will loop forever"
        )
        assert not response.get("PaginationToken"), (
            "the continuation token is truthy, so the paginator's `while True` "
            "never breaks"
        )

    def test_feature_stack_discovery_terminates_without_a_stub(self, rollup):
        """Safe to call only because the assertions above hold."""
        assert rollup._feature_stack_names("idp-test-stack") == []


@pytest.mark.unit
class TestControlPlaneDiscovery:
    """Discovery is subtractive: all IDP Lambdas in the stack TREE minus
    data-plane (allowlist model, §10.3). Nested-stack Lambdas MUST be
    included — a Lambda in a nested stack carries the nested stack's
    aws:cloudformation:stack-name tag, not the root stack's. Filtering by
    root name alone missed 57 of 68 Lambdas on this repo's live topology."""

    def test_stack_tree_bfs_walks_nested_stacks(self, rollup):
        """Regression: enumerate_stack_tree must recurse into nested stacks.
        Skipping this walk was the bug that silently invisible-ed every
        Lambda under nested/api-resolvers/ (test-results, test-runner,
        config-mgmt, capacity-planner, finetuning, user-mgmt, etc.)."""
        # Map of stack name → its list_stack_resources page(s).
        pages_by_stack = {
            "root": [
                {
                    "StackResourceSummaries": [
                        {
                            "ResourceType": "AWS::CloudFormation::Stack",
                            "PhysicalResourceId": "arn:aws:cloudformation:us-east-1:1:stack/root-APIRESOLVERSTACK/abc",
                        },
                        {
                            "ResourceType": "AWS::CloudFormation::Stack",
                            "PhysicalResourceId": "arn:aws:cloudformation:us-east-1:1:stack/root-BEDROCKKB/def",
                        },
                        {
                            "ResourceType": "AWS::Lambda::Function",
                            "PhysicalResourceId": "root-something",
                        },
                    ]
                }
            ],
            "root-APIRESOLVERSTACK": [
                {
                    "StackResourceSummaries": [
                        {
                            "ResourceType": "AWS::CloudFormation::Stack",
                            "PhysicalResourceId": "arn:aws:cloudformation:us-east-1:1:stack/root-APIRESOLVERSTACK-DEEP/xyz",
                        }
                    ]
                }
            ],
        }

        def paginate(**kwargs):
            return iter(
                pages_by_stack.get(
                    kwargs["StackName"], [{"StackResourceSummaries": []}]
                )
            )

        paginator = MagicMock()
        paginator.paginate.side_effect = paginate
        cfn = MagicMock()
        cfn.get_paginator.return_value = paginator

        with patch("boto3.client", return_value=cfn):
            tree = rollup._enumerate_stack_tree("root")
        # BFS: root, then its direct children, then grandchildren.
        assert tree == [
            "root",
            "root-APIRESOLVERSTACK",
            "root-BEDROCKKB",
            "root-APIRESOLVERSTACK-DEEP",
        ]

    def test_discovery_subtracts_data_plane_across_full_tree(self, rollup):
        """Discovery scopes BOTH the ``all_idp`` list AND the ``data_plane``
        subtraction to the full stack tree, not just the root. On a shared
        account with multiple IDP stacks, only THIS stack's data-plane
        Lambdas are subtracted from THIS stack's control-plane list."""
        stack_tree = ["idp-test-stack", "idp-test-stack-APIRESOLVERSTACK-abc"]
        # Root-stack Lambda (previously the only one seen) + a nested one
        # (which the old code missed).
        all_idp = [
            "arn:aws:lambda:us-east-1:1:function:OCRFunction",  # root, data plane
            "arn:aws:lambda:us-east-1:1:function:TestResultsResolver",  # nested, control
            "arn:aws:lambda:us-east-1:1:function:ConfigResolver",  # nested, control
        ]
        data_plane = ["arn:aws:lambda:us-east-1:1:function:OCRFunction"]

        def fake_get(tags):
            if tags == {"aws:cloudformation:stack-name": stack_tree}:
                return list(all_idp)
            if tags == {
                "aws:cloudformation:stack-name": stack_tree,
                "idp:plane": ["data"],
            }:
                return list(data_plane)
            return []

        with (
            patch.object(rollup, "_enumerate_stack_tree", return_value=stack_tree),
            patch.object(rollup, "_get_resources_by_tag", side_effect=fake_get),
        ):
            control = rollup._discover_control_plane_lambdas()
        assert set(control) == {
            "arn:aws:lambda:us-east-1:1:function:TestResultsResolver",
            "arn:aws:lambda:us-east-1:1:function:ConfigResolver",
        }

    def test_stack_tree_and_data_plane_query_run_once_per_invocation(self, rollup):
        """Both hourly plane rollups need the stack tree and the data-plane ARN
        set, and neither can change mid-invocation. They used to be re-derived
        independently — a second ``ListStackResources`` walk across every nested
        stack plus a second Tagging API query on every hourly fire."""
        stack_tree = ["idp-test-stack", "idp-test-stack-APIRESOLVERSTACK-abc"]
        data_plane = ["arn:aws:lambda:us-east-1:1:function:OCRFunction"]

        def fake_get(tags):
            if "idp:plane" in tags:
                return list(data_plane)
            return list(data_plane) + [
                "arn:aws:lambda:us-east-1:1:function:TestResultsResolver"
            ]

        with (
            patch.object(
                rollup, "_enumerate_stack_tree", return_value=stack_tree
            ) as walk,
            patch.object(
                rollup, "_get_resources_by_tag", side_effect=fake_get
            ) as tag_query,
        ):
            control = rollup._discover_control_plane_lambdas()
            data = rollup._discover_data_plane_lambdas()

        assert control == ["arn:aws:lambda:us-east-1:1:function:TestResultsResolver"]
        assert data == data_plane
        assert walk.call_count == 1, (
            f"stack tree walked {walk.call_count}x for one invocation — the "
            f"per-invocation cache is not being used"
        )
        # One query for the full set, one for the idp:plane=data subset. Without
        # the cache the data-plane subset is fetched twice (3 calls total).
        assert tag_query.call_count == 2, (
            f"{tag_query.call_count} tag queries for one invocation; expected 2 "
            f"(all-IDP + data-plane, each fetched once)"
        )

    def test_handler_clears_the_discovery_caches(self, rollup):
        """The caches must NOT survive across invocations: a stack update
        between rollup fires can add or remove Lambdas, and a warm container
        would otherwise keep reporting the old topology."""
        rollup._stack_tree_cache = ["stale-stack"]
        rollup._data_plane_arn_cache = ["arn:aws:lambda:us-east-1:1:function:Stale"]
        with patch.object(rollup, "_run_hourly", return_value={}):
            rollup.handler({"mode": "hourly"}, None)
        assert rollup._stack_tree_cache is None
        assert rollup._data_plane_arn_cache is None

    def test_warns_on_probable_untagged_data_plane(self, rollup, caplog):
        """A Lambda with a doc-processing name that lacks the data tag
        is drift-detector fodder — WARN log for the operator to fix."""
        import logging

        stack_tree = ["idp-test-stack"]
        all_idp = [
            "arn:aws:lambda:us-east-1:1:function:MyExtractionFunctionRedacted",
        ]

        def fake_get(tags):
            if tags == {"aws:cloudformation:stack-name": stack_tree}:
                return list(all_idp)
            return []

        with (
            patch.object(rollup, "_enumerate_stack_tree", return_value=stack_tree),
            patch.object(rollup, "_get_resources_by_tag", side_effect=fake_get),
        ):
            with caplog.at_level(logging.WARNING):
                control = rollup._discover_control_plane_lambdas()

        assert control  # still returned
        assert any("untagged data-plane Lambda" in m for m in caplog.messages), (
            f"Expected WARN about probable untagged data-plane Lambda, "
            f"got: {caplog.messages!r}"
        )

    def test_returns_empty_when_stack_name_missing(self, rollup):
        with patch.object(rollup, "STACK_NAME", ""):
            assert rollup._discover_control_plane_lambdas() == []


@pytest.mark.unit
class TestComponentMapping:
    """Component labels drive the dashboard's drill-down grouping. A
    wrong label makes the row appear under the wrong bucket, not the
    wrong cost total — mild but user-visible."""

    def test_monitoring_dashboard(self, rollup):
        assert (
            rollup._component_for_function("MonitoringMetricsServiceFn")
            == "monitor-dashboard"
        )

    def test_monitor_agent(self, rollup):
        assert (
            rollup._component_for_function("ScheduledMonitorAgentLambda")
            == "monitor-agent"
        )

    def test_test_set_mgmt(self, rollup):
        assert (
            rollup._component_for_function("TestSetResolverFunction") == "test-set-mgmt"
        )

    def test_test_runner(self, rollup):
        assert rollup._component_for_function("TestRunnerFunction") == "test-runner"

    def test_test_file_copier(self, rollup):
        """Regression: ``TestFileCopierFunction`` used to fall through to
        ``other-control`` because the heuristic only matched ``filecopy``
        (missing the 'ier' variant). Now covered explicitly."""
        assert rollup._component_for_function("TestFileCopierFunction") == "test-runner"

    def test_doc_chat_maps_correctly(self, rollup):
        """User chat with a specific document lands under ``doc-chat``,
        separate from the analytics-agent chat (which is SQL-driven)."""
        assert (
            rollup._component_for_function("ChatWithDocumentProcessorFunction")
            == "doc-chat"
        )
        assert (
            rollup._component_for_function("ChatStreamProcessorFunction") == "doc-chat"
        )

    def test_user_mgmt_maps_correctly(self, rollup):
        assert rollup._component_for_function("UserManagementFunction") == "user-mgmt"
        assert rollup._component_for_function("UserSyncFunction") == "user-mgmt"

    def test_api_dispatch_maps_correctly(self, rollup):
        """Every UI page load hits these — high-volume, worth breaking out."""
        assert rollup._component_for_function("LookupFunction") == "api-dispatch"
        assert rollup._component_for_function("ApiHandlerFunction") == "api-dispatch"
        assert (
            rollup._component_for_function("HttpApiDispatcherFunction")
            == "api-dispatch"
        )

    def test_agent_processor_folds_into_analytics_agent(self, rollup):
        assert (
            rollup._component_for_function("AgentProcessorFunction")
            == "analytics-agent"
        )

    def test_agentcore_lambdas_get_their_own_bucket(self, rollup):
        """AgentCore (MCP-based agent runtime) must NOT fall through to
        ``other-control``. Rule is placed before the analytics-agent
        rule so ``AgentCoreMCPHandler`` / ``AgentCoreGatewayManager``
        match ``agentcore`` and not the broader agent patterns (which
        they wouldn't match anyway, but the ordering guards against a
        future rule change)."""
        assert (
            rollup._component_for_function("AgentCoreMCPHandlerFunction")
            == "agent-core"
        )
        assert (
            rollup._component_for_function("AgentCoreGatewayManagerFunction")
            == "agent-core"
        )

    def test_blueprint_optimization(self, rollup):
        assert (
            rollup._component_for_function("BlueprintOptimizationFunction")
            == "blueprint-optimization"
        )

    def test_circuit_breaker(self, rollup):
        assert (
            rollup._component_for_function("CircuitBreakerManagerFunction")
            == "circuit-breaker"
        )

    def test_version_check(self, rollup):
        assert (
            rollup._component_for_function("VersionCheckResolverFunction")
            == "version-check"
        )

    def test_config_mgmt(self, rollup):
        assert rollup._component_for_function("ConfigResolverFunction") == "config-mgmt"

    def test_rollup_self(self, rollup):
        assert (
            rollup._component_for_function("DataMartRollupFunction") == "rollup-lambda"
        )

    def test_unknown_falls_back_to_other_control(self, rollup):
        assert rollup._component_for_function("SomeNewFeatureLambda") == "other-control"

    # Round-24 UI polish: data-plane Lambdas got component labels so
    # data_plane_lambda_hourly rows aren't all "other-control". The
    # CFN-generated names look like ``PATTERNSTACK-2UBGW8-OCRFunction-xxxx``,
    # so the rules match on the embedded stage name.
    def test_data_plane_ocr_labeled_correctly(self, rollup):
        assert (
            rollup._component_for_function(
                "idp-dev-qs1-PATTERNSTACK-2UBGW8A18HIT-OCRFunction-Gy5XmlBGm6Pw"
            )
            == "ocr"
        )

    def test_data_plane_extraction_labeled_correctly(self, rollup):
        assert (
            rollup._component_for_function(
                "idp-dev-qs1-PATTERNSTACK-2UBGW8-ExtractionFunction-HT9q3aE71EHQ"
            )
            == "extraction"
        )

    def test_data_plane_workflow_tracker_labeled_correctly(self, rollup):
        assert (
            rollup._component_for_function("idp-dev-qs1-WorkflowTracker-jZQqRb0JT5pj")
            == "workflow-tracker"
        )

    def test_data_plane_bda_labeled_correctly(self, rollup):
        """Every BDA Lambda labels as ``bda``, and a function whose name merely
        contains the substring ``bda`` (as ``lambda`` does) must NOT.

        The rules name each BDA Lambda explicitly rather than relying on a
        ``(^|[^a-z])bda`` word boundary. That boundary was added in round-24 to
        stop ``lambda`` matching, but it also rejected ``InvokeBDAFunction`` —
        lowercased, ``invoke*bda*function`` has the letter ``e`` before ``bda``
        — so the BDA-mode invoke Lambda fell through to ``other-control``.
        """
        for logical_id in (
            "InvokeBDAFunction",
            "BDAProcessResultsFunction",
            "BDACompletionFunction",
            "BDAOCRProjectFunction",
        ):
            name = f"idp-dev-qs1-PATTERNSTACK-2UB-{logical_id}-oMD38Jhsv6C0"
            assert rollup._component_for_function(name) == "bda", logical_id
        # Regression pin for the failed round-24 attempt where a bare
        # ``bda`` substring matched ``lambda`` and everything unlabeled
        # got labeled as "bda".
        assert rollup._component_for_function("SomeNewFeatureLambda") != "bda"
        assert rollup._component_for_function("idp-dev-qs1-GetDomainLambda-x") != "bda"

    def test_bda_process_results_beats_the_process_results_stage_rule(self, rollup):
        """``BDAProcessResultsFunction`` contains ``processresultsfunction``, so
        the pipeline ``process-results`` rule would claim it if it were ordered
        first. BDA rules are placed above the pipeline stages for this reason."""
        assert (
            rollup._component_for_function(
                "idp-dev-qs1-PATTERNSTACK-2UB-BDAProcessResultsFunction-oMD38J"
            )
            == "bda"
        )
        # …while the genuine pipeline stage still resolves to process-results.
        assert (
            rollup._component_for_function(
                "idp-dev-qs1-PATTERNSTACK-2UB-ProcessResultsFunction-oMD38J"
            )
            == "process-results"
        )

    def test_rule_validation_beats_the_classification_stage_rule(self, rollup):
        """``RuleValidationPolicyClassificationFunction`` contains
        ``classificationfunction`` — the ``rulevalidation`` rule must be ordered
        above ``classificationfunction`` or it is labelled ``classification``."""
        for logical_id in (
            "RuleValidationFunction",
            "RuleValidationOrchestrationFunction",
            "RuleValidationPolicyClassificationFunction",
        ):
            name = f"idp-dev-qs1-PATTERNSTACK-2UB-{logical_id}-oMD38Jhsv6C0"
            assert rollup._component_for_function(name) == "rule-validation", logical_id
        # …while the genuine classification stage is unaffected.
        assert (
            rollup._component_for_function(
                "idp-dev-qs1-PATTERNSTACK-2UB-ClassificationFunction-oMD38J"
            )
            == "classification"
        )

    def test_remaining_ingest_lambdas_are_labeled(self, rollup):
        """The four data-plane Lambdas round-24 missed. Their
        ``data_plane_lambda_hourly`` rows used to carry
        ``component='other-control'`` — a label saying "control" inside the
        data-plane table. See
        ``scripts/tests/test_data_plane_component_labels.py`` for the full
        allowlist ↔ label invariant."""
        expected = {
            "BatchPreProcessorFunction": "batch-ingest",
            "JobTracker": "job-tracker",
            "PostProcessingDecompressor": "post-processing",
            "CompleteSectionReviewFunction": "hitl-review",
        }
        for logical_id, component in expected.items():
            name = f"idp-dev-qs1-{logical_id}-jZQqRb0JT5pj"
            assert rollup._component_for_function(name) == component, logical_id


@pytest.mark.unit
class TestControlPlaneRowBuilding:
    def test_zero_activity_yields_no_row(self, rollup):
        """A control-plane Lambda that didn't run this hour must not
        emit a row — otherwise ``control_plane_hourly`` is padded with
        zero-cost noise the dashboard has to filter."""
        rows = rollup._build_control_plane_rows(
            function_name="MyFn",
            own_component="monitor-dashboard",
            hour_ts=datetime(2026, 8, 18, 13, 0, tzinfo=timezone.utc),
            metrics={"duration_ms": 0.0, "invocations": 0.0},
        )
        assert rows == []

    def test_row_no_bedrock_emits_one_null_model_row(self, rollup):
        """Component that didn't call Bedrock this hour → one row with
        bedrock_model=None capturing Lambda+Athena cost only."""
        with patch.object(
            rollup, "_get_lambda_memory_mb", return_value=(512, "x86_64")
        ):
            rows = rollup._build_control_plane_rows(
                function_name="TestRunnerFunction",
                own_component="test-runner",
                hour_ts=datetime(2026, 8, 18, 13, 0, tzinfo=timezone.utc),
                metrics={
                    "duration_ms": 5000.0,
                    "invocations": 3.0,
                    "athena_by_component": {
                        None: {"bytes": 1_000_000.0, "queries": 0.0}
                    },
                    "bedrock_by_component_model": {},
                },
            )
        assert len(rows) == 1
        r = rows[0]
        assert r["bedrock_model"] is None
        assert r["invocations"] == 3
        assert r["duration_ms_sum"] == 5000
        assert r["athena_bytes_sum"] == 1_000_000
        assert r["bedrock_tokens_in"] == 0
        assert r["bedrock_tokens_out"] == 0
        assert r["est_lambda_cost"] > 0
        assert r["est_athena_cost"] > 0
        assert r["est_bedrock_cost"] == 0.0

    def test_row_per_bedrock_model(self, rollup, monkeypatch):
        """A component that called two Bedrock models emits one row per
        model, each with the correct per-model pricing applied."""
        # Inject per-token prices matching config_library/pricing.yaml.
        monkeypatch.setattr(
            rollup,
            "_bedrock_pricing_map",
            {
                "bedrock/us.anthropic.claude-opus-4-1": {
                    "inputTokens": 15.0e-6,
                    "outputTokens": 75.0e-6,
                },
                "bedrock/us.anthropic.claude-haiku-4-5": {
                    "inputTokens": 1.0e-6,
                    "outputTokens": 5.0e-6,
                },
            },
        )
        with patch.object(
            rollup, "_get_lambda_memory_mb", return_value=(1024, "arm64")
        ):
            rows = rollup._build_control_plane_rows(
                function_name="AnalyticsAgentFn",
                own_component="analytics-agent",
                hour_ts=datetime(2026, 8, 18, 13, 0, tzinfo=timezone.utc),
                metrics={
                    "duration_ms": 10_000.0,
                    "invocations": 5.0,
                    "athena_by_component": {None: {"bytes": 0.0, "queries": 0.0}},
                    "bedrock_by_component_model": {
                        (None, "us.anthropic.claude-opus-4-1"): {
                            "in": 1000,
                            "out": 500,
                        },
                        (None, "us.anthropic.claude-haiku-4-5"): {
                            "in": 2000,
                            "out": 1000,
                        },
                    },
                },
            )
        assert len(rows) == 2
        by_model = {r["bedrock_model"]: r for r in rows}
        # Opus: $15/M input, $75/M output → 1000 * 15e-6 + 500 * 75e-6 = 0.0525
        opus = by_model["us.anthropic.claude-opus-4-1"]
        assert opus["bedrock_tokens_in"] == 1000
        assert opus["bedrock_tokens_out"] == 500
        expected_opus = 1000 * 15.0e-6 + 500 * 75.0e-6
        assert abs(opus["est_bedrock_cost"] - expected_opus) < 1e-9
        # Haiku 4.5: $1/M input, $5/M output
        haiku = by_model["us.anthropic.claude-haiku-4-5"]
        expected_haiku = 2000 * 1.0e-6 + 1000 * 5.0e-6
        assert abs(haiku["est_bedrock_cost"] - expected_haiku) < 1e-9

    def test_shared_columns_stamped_once_not_fanned_out_across_models(
        self, rollup, monkeypatch
    ):
        """Round-5 blocker: invocations/duration/athena_bytes/est_lambda_cost/
        est_athena_cost must be stamped on ONE row per (function, hour), not
        replicated across every per-model row. Otherwise
        ``SUM(invocations) GROUP BY function_name`` fans out by the number of
        Bedrock models the function touched — same bug class as the round-2
        sum_pages blocker.
        """
        monkeypatch.setattr(
            rollup,
            "_bedrock_pricing_map",
            {
                "bedrock/model-a": {"inputTokens": 1e-6, "outputTokens": 1e-6},
                "bedrock/model-b": {"inputTokens": 1e-6, "outputTokens": 1e-6},
                "bedrock/model-c": {"inputTokens": 1e-6, "outputTokens": 1e-6},
            },
        )
        with patch.object(
            rollup, "_get_lambda_memory_mb", return_value=(1024, "arm64")
        ):
            rows = rollup._build_control_plane_rows(
                function_name="MultiModelAgentFn",
                own_component="analytics-agent",
                hour_ts=datetime(2026, 8, 18, 13, 0, tzinfo=timezone.utc),
                metrics={
                    "duration_ms": 60_000.0,
                    "invocations": 5.0,
                    # 50 GB → distinctive number. queries=0 so the 10 MB
                    # per-query floor cannot bind and this stays a pure
                    # bytes-priced assertion, which is what it is pinning.
                    "athena_by_component": {
                        None: {"bytes": 50_000_000_000, "queries": 0.0}
                    },
                    "bedrock_by_component_model": {
                        (None, "model-a"): {"in": 10, "out": 10},
                        (None, "model-b"): {"in": 20, "out": 20},
                        (None, "model-c"): {"in": 30, "out": 30},
                    },
                },
            )
        assert len(rows) == 3
        # SUM across models must equal the function-hour truth — NOT 3× it.
        assert sum(r["invocations"] for r in rows) == 5
        assert sum(r["duration_ms_sum"] for r in rows) == 60_000
        assert sum(r["athena_bytes_sum"] for r in rows) == 50_000_000_000
        # est_lambda_cost + est_athena_cost also non-fanned.
        total_lambda = sum(r["est_lambda_cost"] for r in rows)
        total_athena = sum(r["est_athena_cost"] for r in rows)
        # 60s * 1GB @ arm64 $1.3334e-5/GB-s + 5 * ($0.20/1M) = ~$0.0008
        assert total_lambda > 0
        # 50 GB / 1 TB (decimal, matches AWS billing) * $5 = 0.25.
        # Round-10 review fix: was using TiB (1024**4 ≈ 1.0995e12) and
        # under-counting by ~9.5%. Test now pins the corrected math.
        assert 0.24 < total_athena < 0.26
        # Every model's own per-model column carries its own value on every row.
        by_model = {r["bedrock_model"]: r for r in rows}
        assert by_model["model-a"]["bedrock_tokens_in"] == 10
        assert by_model["model-b"]["bedrock_tokens_in"] == 20
        assert by_model["model-c"]["bedrock_tokens_in"] == 30

    def test_empty_string_model_does_not_steal_shared_columns(
        self, rollup, monkeypatch
    ):
        """Round-15 review fix #5: a malformed CW dimension can emit
        ``Model=""``. That used to sort FIRST under
        ``sorted(bedrock_by_component_model.keys())`` (now keyed
        ``(component, model)``) and steal invocations /
        duration / athena_bytes / est_lambda_cost / est_athena_cost from
        the real model rows, so a downstream
        ``WHERE bedrock_model='us.anthropic.claude-opus-4-1'`` query
        would see 0 for all shared cols. The fix filters empty-string
        model keys before row construction; their tokens are dropped
        (lesser evil) and the real model keeps its shared columns.
        """
        monkeypatch.setattr(
            rollup,
            "_bedrock_pricing_map",
            {
                "bedrock/us.anthropic.claude-opus-4-1": {
                    "inputTokens": 15e-6,
                    "outputTokens": 75e-6,
                },
            },
        )
        with patch.object(
            rollup, "_get_lambda_memory_mb", return_value=(1024, "arm64")
        ):
            rows = rollup._build_control_plane_rows(
                function_name="AgentWithMalformedMetric",
                own_component="analytics-agent",
                hour_ts=datetime(2026, 8, 27, 13, 0, tzinfo=timezone.utc),
                metrics={
                    "duration_ms": 60_000.0,
                    "invocations": 5.0,
                    "athena_by_component": {None: {"bytes": 0.0, "queries": 0.0}},
                    "bedrock_by_component_model": {
                        (None, ""): {"in": 999, "out": 999},  # malformed Model dim
                        (None, "us.anthropic.claude-opus-4-1"): {
                            "in": 1000,
                            "out": 500,
                        },
                    },
                },
            )
        # Exactly one row (empty-string model filtered), and the real
        # model carries the shared columns.
        assert len(rows) == 1
        r = rows[0]
        assert r["bedrock_model"] == "us.anthropic.claude-opus-4-1"
        assert r["invocations"] == 5  # NOT stolen by ""
        assert r["duration_ms_sum"] == 60_000
        assert r["bedrock_tokens_in"] == 1000
        assert r["bedrock_tokens_out"] == 500

    def test_bedrock_cost_1M_input_sonnet_tokens_is_3_dollars(
        self, rollup, monkeypatch
    ):
        """Regression pin for the earlier 1000× overstate.

        AWS charges $3 per MILLION Sonnet input tokens. Prices in
        ConfigurationTable are per-TOKEN (3e-6). 1M tokens × 3e-6 = $3.00.
        A prior version had the wrong unit and overstated by 1000×.
        """
        monkeypatch.setattr(
            rollup,
            "_bedrock_pricing_map",
            {
                "bedrock/us.anthropic.claude-sonnet-4-20250514": {
                    "inputTokens": 3.0e-6,
                    "outputTokens": 15.0e-6,
                }
            },
        )
        with patch.object(
            rollup, "_get_lambda_memory_mb", return_value=(1024, "arm64")
        ):
            rows = rollup._build_control_plane_rows(
                function_name="AnalyticsAgentFn",
                own_component="analytics-agent",
                hour_ts=datetime(2026, 8, 18, 13, 0, tzinfo=timezone.utc),
                metrics={
                    "duration_ms": 1.0,
                    "invocations": 1.0,
                    "athena_by_component": {None: {"bytes": 0.0, "queries": 0.0}},
                    "bedrock_by_component_model": {
                        (None, "us.anthropic.claude-sonnet-4-20250514"): {
                            "in": 1_000_000,
                            "out": 0,
                        },
                    },
                },
            )
        # 1_000_000 * 3e-6 = 3.00 — NOT 3000.
        assert abs(rows[0]["est_bedrock_cost"] - 3.00) < 1e-6

    def test_lambda_cost_scales_with_actual_memory_at_same_arch(self, rollup):
        """Memory contribution: 4 GB → 8× the cost of 512 MB, holding
        architecture (and per-request cost) constant."""
        with patch.object(
            rollup, "_get_lambda_memory_mb", return_value=(4096, "arm64")
        ):
            rows_4gb = rollup._build_control_plane_rows(
                function_name="BigFn",
                own_component="test-runner",
                hour_ts=datetime(2026, 8, 18, 13, 0, tzinfo=timezone.utc),
                metrics={"duration_ms": 5000.0, "invocations": 1.0},
            )
        with patch.object(rollup, "_get_lambda_memory_mb", return_value=(512, "arm64")):
            rows_512 = rollup._build_control_plane_rows(
                function_name="SmallFn",
                own_component="test-runner",
                hour_ts=datetime(2026, 8, 18, 13, 0, tzinfo=timezone.utc),
                metrics={"duration_ms": 5000.0, "invocations": 1.0},
            )
        # Ratio isn't exactly 8 because the per-request cost is a fixed
        # additive term that doesn't scale with memory. Loosening the
        # tolerance to ±0.1 keeps the intent — 4 GB is materially more
        # than 512 MB — while accounting for the constant request term.
        assert (
            abs(rows_4gb[0]["est_lambda_cost"] / rows_512[0]["est_lambda_cost"] - 8)
            < 0.1
        )

    def test_x86_64_priced_higher_than_arm64_at_same_memory(self, rollup):
        """Same memory, same duration, different arch → x86_64 is
        ~25% more per GB-second. Confirms the arch dim isn't ignored."""
        with patch.object(
            rollup, "_get_lambda_memory_mb", return_value=(1024, "arm64")
        ):
            rows_arm = rollup._build_control_plane_rows(
                function_name="ArmFn",
                own_component="test-runner",
                hour_ts=datetime(2026, 8, 18, 13, 0, tzinfo=timezone.utc),
                metrics={"duration_ms": 5000.0, "invocations": 1.0},
            )
        with patch.object(
            rollup, "_get_lambda_memory_mb", return_value=(1024, "x86_64")
        ):
            rows_x86 = rollup._build_control_plane_rows(
                function_name="X86Fn",
                own_component="test-runner",
                hour_ts=datetime(2026, 8, 18, 13, 0, tzinfo=timezone.utc),
                metrics={"duration_ms": 5000.0, "invocations": 1.0},
            )
        ratio = rows_x86[0]["est_lambda_cost"] / rows_arm[0]["est_lambda_cost"]
        # 0.0000166667 / 0.0000133334 ≈ 1.25 (per-request cost is tiny).
        assert 1.20 < ratio < 1.30

    def test_lambda_constants_match_the_shipped_lambda_pricing(self, rollup):
        """The rollup prices Lambda from its own constants, not the config table,
        so pin them to the shipped `lambda/duration` and `lambda/requests` rows.
        Every function is arm64 since 0.7.0, so the arm64 constant is the one
        that must equal `lambda/duration`; a copy nothing compared is how the
        x86_64 rate outlived the move to arm64 by a release."""
        raw, _ = _shipped_pricing_config()
        prices = {
            (entry["name"], unit["name"]): float(unit["price"])
            for entry in raw["pricing"]
            for unit in entry["units"]
        }
        assert (
            rollup.LAMBDA_ARM64_GB_SECOND_PRICE
            == prices[("lambda/duration", "gb_seconds")]
        )
        assert rollup.LAMBDA_REQUEST_PRICE == pytest.approx(
            prices[("lambda/requests", "requests")], rel=1e-12, abs=0
        )

    def test_lambda_cost_includes_per_request_price(self, rollup):
        """Per-request cost ($0.20/1M) must be added — previously omitted
        entirely, undercounting by ~20% for high-invocation, short-duration
        Lambdas (LookupFunction: 100+ req/hour, <100ms each)."""
        with patch.object(
            rollup, "_get_lambda_memory_mb", return_value=(128, "x86_64")
        ):
            rows = rollup._build_control_plane_rows(
                function_name="ManyInvokesFn",
                own_component="api-dispatch",
                hour_ts=datetime(2026, 8, 18, 13, 0, tzinfo=timezone.utc),
                metrics={
                    "duration_ms": 0.001,  # essentially zero duration
                    "invocations": 1_000_000.0,
                },
            )
        # 1M invocations × $0.20/1M = $0.20 request cost dominates.
        assert rows[0]["est_lambda_cost"] >= 0.20 - 0.001

    # ------------------------------------------------------------------
    # Athena's 10 MB-per-query minimum.
    # ------------------------------------------------------------------

    def _athena_rows(self, rollup, bytes_, queries, component="rollup-lambda"):
        with patch.object(
            rollup, "_get_lambda_memory_mb", return_value=(512, "x86_64")
        ):
            return rollup._build_control_plane_rows(
                function_name="DataMartRollupFunction",
                own_component=component,
                hour_ts=datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc),
                metrics={
                    "duration_ms": 30_000.0,
                    "invocations": 1.0,
                    "athena_by_component": {
                        component: {"bytes": bytes_, "queries": queries}
                    },
                    "bedrock_by_component_model": {},
                },
            )

    def test_athena_cost_applies_the_10mb_per_query_minimum(self, rollup):
        """Athena bills a MINIMUM of 10 MB per query. Pricing on bytes
        scanned alone understates by the ratio of the floor to the real
        scan, which is largest exactly where this solution lives: many
        tiny queries.

        The numbers are the ones measured on a live stack over 24h — 264
        queries scanning 4.79 MiB in total. Bytes-only pricing returned
        $0.0000251, which reads as free on the dashboard and is
        indistinguishable from a broken metric. The floor puts it at
        $0.0138, 551x higher.
        """
        rows = self._athena_rows(rollup, bytes_=4.79 * 1024**2, queries=264)
        assert len(rows) == 1
        cost = rows[0]["est_athena_cost"]
        expected = (264 * 10 * 1024**2 / 10**12) * 5.0
        assert abs(cost - expected) < 1e-9
        # And pin the direction against the old behaviour, so a revert to
        # bytes-only pricing fails here rather than just moving a number.
        bytes_only = (4.79 * 1024**2 / 10**12) * 5.0
        assert cost > bytes_only * 500

    def test_athena_cost_uses_actual_bytes_when_they_exceed_the_floor(self, rollup):
        """The floor is a minimum, not a replacement. A query scanning
        50 GB must price at 50 GB, not at 10 MB — clamping the wrong way
        round would understate every large scan.
        """
        rows = self._athena_rows(rollup, bytes_=50_000_000_000, queries=1)
        expected = (50_000_000_000 / 10**12) * 5.0
        assert abs(rows[0]["est_athena_cost"] - expected) < 1e-9

    def test_athena_cost_falls_back_to_bytes_when_query_count_is_missing(self, rollup):
        """If the SampleCount read came back empty (a CloudWatch gap on
        that statistic), the floor has no multiplier. Pricing must then
        degrade to bytes-only rather than collapsing to zero — the old
        under-count is still better than losing the row's cost entirely.
        """
        rows = self._athena_rows(rollup, bytes_=50_000_000_000, queries=0)
        expected = (50_000_000_000 / 10**12) * 5.0
        assert abs(rows[0]["est_athena_cost"] - expected) < 1e-9

    def test_athena_queries_is_recorded_on_the_row(self, rollup):
        """The query count has to be IN the table. est_athena_cost is
        driven by it whenever the floor binds, so without the column
        nobody can audit the cost figure from the row — which is the
        complaint that produced this change.
        """
        rows = self._athena_rows(rollup, bytes_=5_000_000, queries=264)
        assert rows[0]["athena_queries"] == 264
        # athena_bytes_sum stays the bytes ACTUALLY scanned. Overwriting it
        # with billable bytes would make the table lie about what the
        # queries did.
        assert rows[0]["athena_bytes_sum"] == 5_000_000

    # ------------------------------------------------------------------
    # Per-component attribution within one Lambda.
    # ------------------------------------------------------------------

    def _two_component_rows(self, rollup, monkeypatch):
        """One Lambda, two components — a real configuration of the
        agent-chat processor.

        ``_component_for_function("AgentProcessorFunction")`` returns
        ``analytics-agent``, so that is the function's own component. The
        orchestrator builds each specialised agent as a *tool* in the same
        process, so ``chat-orchestrator`` is emitted from that same
        invocation. Both labels are reachable together; pairing this
        function with any other own-component would pin a state the mapping
        cannot produce.
        """
        monkeypatch.setattr(
            rollup,
            "_bedrock_pricing_map",
            {"bedrock/m1": {"inputTokens": 1e-6, "outputTokens": 1e-6}},
        )
        with patch.object(
            rollup, "_get_lambda_memory_mb", return_value=(1024, "arm64")
        ):
            return rollup._build_control_plane_rows(
                function_name="AgentProcessorFunction",
                own_component="analytics-agent",
                hour_ts=datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc),
                metrics={
                    "duration_ms": 60_000.0,
                    "invocations": 7.0,
                    "athena_by_component": {
                        "analytics-agent": {"bytes": 1_000_000, "queries": 4},
                        "chat-orchestrator": {"bytes": 3_000_000, "queries": 20},
                    },
                    "bedrock_by_component_model": {
                        ("analytics-agent", "m1"): {"in": 100, "out": 10},
                        ("chat-orchestrator", "m1"): {"in": 5000, "out": 900},
                    },
                },
            )

    def test_two_components_in_one_lambda_do_not_collapse(self, rollup, monkeypatch):
        """The defect this fixes: the orchestrator and its sub-agents run
        in the same Lambda, so a per-function label filed every one of
        them under ``analytics-agent``. The emitted ``Component`` is the
        only thing that can tell them apart, so it must survive into the
        rows.
        """
        rows = self._two_component_rows(rollup, monkeypatch)
        by_component = {r["component"]: r for r in rows}
        assert set(by_component) == {"analytics-agent", "chat-orchestrator"}
        # Tokens stay with the component that spent them — not merged, and
        # not both attributed to the function's own label.
        assert by_component["analytics-agent"]["bedrock_tokens_in"] == 100
        assert by_component["chat-orchestrator"]["bedrock_tokens_in"] == 5000
        assert (
            by_component["chat-orchestrator"]["est_bedrock_cost"]
            > by_component["analytics-agent"]["est_bedrock_cost"]
        )

    def test_lambda_compute_is_stamped_once_on_its_own_component(
        self, rollup, monkeypatch
    ):
        """Duration/Invocations are AWS/Lambda metrics with no custom
        dimensions, so a function hosting two components cannot have its
        compute split between them. The failure mode to exclude here is
        replicating it onto both rows — then
        ``SUM(invocations) GROUP BY function_name`` fans out by the
        component count. Same bug class as the round-5 model fan-out.

        Stamping it on whichever component sorts first is the other
        failure mode, and it cannot be caught from this fixture: every
        component the agent-chat processor hosts sorts after
        ``analytics-agent``, so the function's own component IS the
        alphabetically-first one and the two rules agree. It is pinned
        separately by
        ``test_compute_is_not_stamped_on_the_alphabetically_first_component``.
        """
        rows = self._two_component_rows(rollup, monkeypatch)
        assert sum(r["invocations"] for r in rows) == 7
        assert sum(r["duration_ms_sum"] for r in rows) == 60_000
        carriers = [r for r in rows if r["invocations"]]
        assert len(carriers) == 1
        assert carriers[0]["component"] == "analytics-agent"

    def test_compute_is_not_stamped_on_the_alphabetically_first_component(
        self, rollup, monkeypatch
    ):
        """Compute goes to the function's OWN component, which is not the
        same rule as "the component that sorts first" even though the two
        agree for the agent-chat processor.

        The component labels here are deliberately synthetic: no real
        function in this repo hosts a component sorting before its own,
        so the discriminating case has to be constructed. What is being
        pinned is the rule in ``_build_control_plane_rows``, not a
        configuration — a reader should not take this pair for one.
        """
        monkeypatch.setattr(
            rollup,
            "_bedrock_pricing_map",
            {"bedrock/m1": {"inputTokens": 1e-6, "outputTokens": 1e-6}},
        )
        with patch.object(
            rollup, "_get_lambda_memory_mb", return_value=(1024, "arm64")
        ):
            rows = rollup._build_control_plane_rows(
                function_name="SomeFunction",
                own_component="zzz-own",
                hour_ts=datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc),
                metrics={
                    "duration_ms": 60_000.0,
                    "invocations": 7.0,
                    "athena_by_component": {
                        "aaa-other": {"bytes": 3_000_000, "queries": 20},
                        "zzz-own": {"bytes": 1_000_000, "queries": 4},
                    },
                    "bedrock_by_component_model": {},
                },
            )
        carriers = [r for r in rows if r["invocations"]]
        assert len(carriers) == 1
        assert carriers[0]["component"] == "zzz-own"
        # The alphabetically-first component carries none of the compute.
        assert sorted(r["component"] for r in rows)[0] == "aaa-other"

    def test_athena_is_stamped_once_per_component_not_once_per_function(
        self, rollup, monkeypatch
    ):
        """Athena carries ``Component``, so unlike compute it DOES split.
        Each component must carry its own bytes and query count, and the
        per-function total must still be recoverable by summing.
        """
        rows = self._two_component_rows(rollup, monkeypatch)
        by_component = {r["component"]: r for r in rows}
        assert by_component["analytics-agent"]["athena_bytes_sum"] == 1_000_000
        assert by_component["analytics-agent"]["athena_queries"] == 4
        assert by_component["chat-orchestrator"]["athena_bytes_sum"] == 3_000_000
        assert by_component["chat-orchestrator"]["athena_queries"] == 20
        assert sum(r["athena_bytes_sum"] for r in rows) == 4_000_000
        assert sum(r["athena_queries"] for r in rows) == 24

    def test_athena_stamped_once_across_a_components_model_rows(
        self, rollup, monkeypatch
    ):
        """A component with two Bedrock models gets two rows. Its Athena
        columns must land on exactly one of them, or summing by component
        double-counts the scan.
        """
        monkeypatch.setattr(
            rollup,
            "_bedrock_pricing_map",
            {
                "bedrock/m1": {"inputTokens": 1e-6, "outputTokens": 1e-6},
                "bedrock/m2": {"inputTokens": 1e-6, "outputTokens": 1e-6},
            },
        )
        with patch.object(
            rollup, "_get_lambda_memory_mb", return_value=(1024, "arm64")
        ):
            rows = rollup._build_control_plane_rows(
                function_name="AgentProcessorFunction",
                own_component="analytics-agent",
                hour_ts=datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc),
                metrics={
                    "duration_ms": 1000.0,
                    "invocations": 1.0,
                    "athena_by_component": {
                        "analytics-agent": {"bytes": 2_000_000, "queries": 8}
                    },
                    "bedrock_by_component_model": {
                        ("analytics-agent", "m1"): {"in": 1, "out": 1},
                        ("analytics-agent", "m2"): {"in": 2, "out": 2},
                    },
                },
            )
        assert len(rows) == 2
        assert sum(r["athena_bytes_sum"] for r in rows) == 2_000_000
        assert sum(r["athena_queries"] for r in rows) == 8

    def test_metric_without_a_component_dim_falls_back_to_the_lambdas_own(
        self, rollup, monkeypatch
    ):
        """A ``None`` component key means the emitted metric carried no
        ``Component`` dim. Resolve it to the Lambda's own component rather
        than inventing a label or dropping the usage.
        """
        monkeypatch.setattr(
            rollup,
            "_bedrock_pricing_map",
            {"bedrock/m1": {"inputTokens": 1e-6, "outputTokens": 1e-6}},
        )
        with patch.object(
            rollup, "_get_lambda_memory_mb", return_value=(512, "x86_64")
        ):
            rows = rollup._build_control_plane_rows(
                function_name="SomeFn",
                own_component="feature:idp-monitor",
                hour_ts=datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc),
                metrics={
                    "duration_ms": 1000.0,
                    "invocations": 1.0,
                    "athena_by_component": {None: {"bytes": 500, "queries": 2}},
                    "bedrock_by_component_model": {(None, "m1"): {"in": 10, "out": 10}},
                },
            )
        assert len(rows) == 1
        assert rows[0]["component"] == "feature:idp-monitor"
        assert rows[0]["athena_queries"] == 2
        assert rows[0]["bedrock_tokens_in"] == 10

    def test_an_idle_component_discovered_by_list_metrics_makes_no_row(self, rollup):
        """``ListMetrics`` answers about the metric's whole retention
        window, not about this hour, so a component that ran one query
        last week is still discovered today with zero bytes and zero
        queries. Under the old function-level sum that was a harmless
        ``+= 0``; now that each component becomes a ROW it would invent a
        row — and make an idle component look present on the dashboard.
        """
        with patch.object(
            rollup, "_get_lambda_memory_mb", return_value=(512, "x86_64")
        ):
            rows = rollup._build_control_plane_rows(
                function_name="SomeFn",
                own_component="config-mgmt",
                hour_ts=datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc),
                metrics={
                    "duration_ms": 1000.0,
                    "invocations": 1.0,
                    "athena_by_component": {
                        "config-mgmt": {"bytes": 0.0, "queries": 0.0},
                        "stale-component": {"bytes": 0.0, "queries": 0.0},
                    },
                    "bedrock_by_component_model": {},
                },
            )
        assert [r["component"] for r in rows] == ["config-mgmt"]
        assert rows[0]["athena_queries"] == 0

    def test_custom_metric_activity_survives_a_native_metric_gap(self, rollup):
        """A function with Athena usage but no Duration/Invocations for
        the hour (a CloudWatch gap on the native side) must still produce
        a row. Dropping it would lose real, dimensioned spend — and the
        partition idempotency skip makes that permanent.
        """
        with patch.object(
            rollup, "_get_lambda_memory_mb", return_value=(512, "x86_64")
        ):
            rows = rollup._build_control_plane_rows(
                function_name="SomeFn",
                own_component="test-results",
                hour_ts=datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc),
                metrics={
                    "duration_ms": 0.0,
                    "invocations": 0.0,
                    "athena_by_component": {
                        "test-results": {"bytes": 1000, "queries": 12}
                    },
                    "bedrock_by_component_model": {},
                },
            )
        assert len(rows) == 1
        assert rows[0]["est_athena_cost"] > 0
        assert rows[0]["invocations"] == 0

    def test_no_all_zero_row_for_a_host_that_did_nothing_itself(self, rollup):
        """Same native-metric gap as above, but the hour's only usage sits
        under a CO-HOSTED component. The own-component row then has
        nothing to carry — no compute, because there was none, and no
        Athena, because that belongs to the other component — so forcing
        one into existence emits an all-zero row the dashboard has to
        filter out again.

        The distinction from the test above is which component the usage
        landed on, not whether there was any: keep both.
        """
        with patch.object(
            rollup, "_get_lambda_memory_mb", return_value=(512, "x86_64")
        ):
            rows = rollup._build_control_plane_rows(
                function_name="AgentProcessorFunction",
                own_component="analytics-agent",
                hour_ts=datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc),
                metrics={
                    "duration_ms": 0.0,
                    "invocations": 0.0,
                    "athena_by_component": {
                        "chat-orchestrator": {"bytes": 1000, "queries": 12}
                    },
                    "bedrock_by_component_model": {},
                },
            )
        assert [r["component"] for r in rows] == ["chat-orchestrator"]
        # The usage itself is still reported — this must not become a
        # reason to drop the hour.
        assert rows[0]["est_athena_cost"] > 0

    def test_the_compute_guard_agrees_with_the_cost_it_gates(self, rollup):
        """The "is there compute?" test must read the same normalised values
        the cost is computed from, not ``metrics`` a second time.
        ``invocations`` is int-cast, so a sub-1 value is truthy in the dict
        and zero in the cost — reading the dict would add an own-component
        row whose every column is zero, which is what the guard exists to
        prevent.

        The 0.4 is synthetic: a CloudWatch ``Invocations`` Sum is a whole
        count, so this input is not reachable from the real emitter. It is
        here because the two spellings of the predicate are otherwise
        indistinguishable, and the dict one reads as the more natural
        simplification.
        """
        with patch.object(
            rollup, "_get_lambda_memory_mb", return_value=(512, "x86_64")
        ):
            rows = rollup._build_control_plane_rows(
                function_name="AgentProcessorFunction",
                own_component="analytics-agent",
                hour_ts=datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc),
                metrics={
                    "duration_ms": 0.0,
                    "invocations": 0.4,
                    "athena_by_component": {
                        "chat-orchestrator": {"bytes": 1000, "queries": 12}
                    },
                    "bedrock_by_component_model": {},
                },
            )
        assert [r["component"] for r in rows] == ["chat-orchestrator"]

    def test_compute_still_lands_when_the_host_has_no_other_usage(self, rollup):
        """The guard above must not cost the opposite case: a function that
        ran but whose own component emitted no Athena or Bedrock still
        needs a row, or its compute vanishes from the hour.
        """
        with patch.object(
            rollup, "_get_lambda_memory_mb", return_value=(512, "x86_64")
        ):
            rows = rollup._build_control_plane_rows(
                function_name="AgentProcessorFunction",
                own_component="analytics-agent",
                hour_ts=datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc),
                metrics={
                    "duration_ms": 5_000.0,
                    "invocations": 3.0,
                    "athena_by_component": {
                        "chat-orchestrator": {"bytes": 1000, "queries": 12}
                    },
                    "bedrock_by_component_model": {},
                },
            )
        by_component = {r["component"]: r for r in rows}
        assert set(by_component) == {"analytics-agent", "chat-orchestrator"}
        assert by_component["analytics-agent"]["invocations"] == 3
        assert by_component["analytics-agent"]["est_lambda_cost"] > 0
        assert sum(r["invocations"] for r in rows) == 3

    def test_bedrock_read_keys_results_by_the_emitted_component(self, rollup):
        """The ``Component`` dim has to be read off the signature, not just
        requested. Every other test in this class feeds
        ``_build_control_plane_rows`` a pre-split dict, so discarding the
        dim HERE — the one place it is extracted — left the whole
        component split untested while reading green. Found by mutating
        the extraction to ``component = None`` and watching nothing fail.
        """
        emitted = [
            {"Name": "Component", "Value": "analytics-agent"},
            {"Name": "FunctionName", "Value": "AgentProcessorFunction"},
            {"Name": "Model", "Value": "us.anthropic.claude-sonnet-5"},
        ]
        mock_cw = MagicMock()
        mock_cw.list_metrics.side_effect = lambda **_k: {
            "Metrics": [
                {
                    "Namespace": "IDPControlPlane",
                    "MetricName": "BedrockInputTokens",
                    "Dimensions": emitted,
                }
            ]
        }
        mock_cw.get_metric_data.side_effect = lambda MetricDataQueries, **_k: {  # noqa: N803
            "MetricDataResults": [
                {"Id": q["Id"], "Values": [7.0]} for q in MetricDataQueries
            ]
        }
        with patch.object(rollup, "cloudwatch_client", mock_cw):
            result = rollup._get_bedrock_tokens_by_component_model(
                function_name="AgentProcessorFunction",
                hour_start=datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc),
                hour_end=datetime(2026, 12, 4, 4, 0, tzinfo=timezone.utc),
            )
        assert ("analytics-agent", "us.anthropic.claude-sonnet-5") in result, (
            f"Component dim did not reach the result key: {list(result)}. "
            f"Keyed on the model alone, the orchestrator and its "
            f"sub-agents collapse into one label again."
        )

    def test_flatten_cw_response_missing_values(self, rollup):
        """CloudWatch returns an empty Values list when there's no data
        for the query. We treat missing as 0.0 — the alternative
        (raising) would fail rollups for any Lambda that idled all hour."""
        response = {
            "MetricDataResults": [
                {"Id": "duration", "Values": [1234.5]},
                {"Id": "invocations", "Values": []},
                {"Id": "ab0", "Values": []},
            ]
        }
        result = rollup._flatten_cw_response(response)
        assert result["duration"] == 1234.5
        assert result["invocations"] == 0.0
        assert result["ab0"] == 0.0

    def test_flatten_cw_response_filters_nan(self, rollup):
        """A NaN value slipping through would poison a downstream int()
        cast. _flatten_cw_response must drop NaN before summing."""
        response = {
            "MetricDataResults": [
                {"Id": "duration", "Values": [1000.0, float("nan"), 500.0]},
            ]
        }
        result = rollup._flatten_cw_response(response)
        assert result["duration"] == 1500.0

    def test_partition_check_reraises_on_transient_error(self, rollup):
        """A transient Athena throttle on the idempotency probe must NOT
        fall through to fail-open — that would let an INSERT run against
        an already-populated partition and permanently double-count.
        The F4 fix switched the primary probe to S3 ListObjectsV2 (much
        cheaper); the Athena SELECT-1 is the fallback when S3 can't
        answer. To exercise the fallback path (which is where the
        re-raise semantic lives), we force ``REPORTING_BUCKET=""`` so
        the S3 branch is skipped."""
        with (
            patch.object(rollup, "REPORTING_BUCKET", ""),
            patch.object(
                rollup,
                "_run_athena_query_with_results",
                side_effect=RuntimeError("ThrottlingException: Rate exceeded"),
            ),
        ):
            with pytest.raises(RuntimeError, match="Throttling"):
                rollup._partition_already_written(
                    table="metering_hourly", date="2026-08-18", hour="13"
                )

    def test_partition_check_swallows_only_table_missing(self, rollup):
        """First deploy: the rollup tables exist per the CFN template
        but Athena's Glue catalog view may transiently report them as
        missing until the first partition materializes. TABLE_NOT_FOUND
        is the ONE error we treat as 'not yet written' — everything else
        propagates.

        Fallback-path only — F4's S3 List primary probe short-circuits
        before reaching the Athena SELECT; force the fallback by
        clearing REPORTING_BUCKET."""
        with (
            patch.object(rollup, "REPORTING_BUCKET", ""),
            patch.object(
                rollup,
                "_run_athena_query_with_results",
                side_effect=RuntimeError(
                    "TABLE_NOT_FOUND: metering_hourly does not exist"
                ),
            ),
        ):
            assert (
                rollup._partition_already_written(
                    table="metering_hourly", date="2026-08-18", hour="13"
                )
                is False
            )

    def test_athena_query_uses_full_dim_signature_from_list_metrics(self, rollup):
        """Round-4 regression pin: CloudWatch matches metrics on their
        **full** dimension set. Emitter publishes AthenaBytesScanned with
        ``[Component, FunctionName]``; a GetMetricData with only
        ``[FunctionName]`` matches nothing and silently returns 0.

        The rollup must ListMetrics first (subset filter is fine there) to
        discover the full dim signature the emitter used, then
        GetMetricData with that exact signature. This test pins that the
        emitted 2-dim identity reaches the get_metric_data call intact.
        """
        get_captured: list = []

        emitted_dims = [
            {"Name": "Component", "Value": "analytics-agent"},
            {"Name": "FunctionName", "Value": "ChatStreamProcessorFunction"},
        ]

        def fake_list_metrics(**_kwargs):
            return {
                "Metrics": [
                    {
                        "Namespace": "IDPControlPlane",
                        "MetricName": "AthenaBytesScanned",
                        "Dimensions": emitted_dims,
                    }
                ]
            }

        def fake_get_metric_data(MetricDataQueries, **_kwargs):  # noqa: N803
            get_captured.extend(MetricDataQueries)
            return {
                "MetricDataResults": [
                    {"Id": q["Id"], "Values": [42.0]} for q in MetricDataQueries
                ]
            }

        mock_cw = MagicMock()
        mock_cw.list_metrics.side_effect = fake_list_metrics
        mock_cw.get_metric_data.side_effect = fake_get_metric_data

        with patch.object(rollup, "cloudwatch_client", mock_cw):
            result = rollup._get_cw_metrics_for_function(
                function_name="ChatStreamProcessorFunction",
                hour_start=datetime(2026, 8, 18, 13, 0, tzinfo=timezone.utc),
                hour_end=datetime(2026, 8, 18, 14, 0, tzinfo=timezone.utc),
            )
        # Athena query must have used the FULL emitted dim signature —
        # NOT a FunctionName-only subset.
        # We might see other queries; grab all queries touching AthenaBytesScanned.
        athena_queries = [
            q
            for q in get_captured
            if q.get("MetricStat", {}).get("Metric", {}).get("MetricName")
            == "AthenaBytesScanned"
        ]
        assert athena_queries, "No AthenaBytesScanned query issued"
        for q in athena_queries:
            dims = q["MetricStat"]["Metric"]["Dimensions"]
            names = {d["Name"] for d in dims}
            assert names == {"Component", "FunctionName"}, (
                f"Expected [Component, FunctionName] (emitter's shape), "
                f"got {names}. Subset match returns 0 datapoints in real CloudWatch."
            )
        # Both statistics must be read off that signature — Sum for the
        # bytes and SampleCount for the query count the 10 MB-per-query
        # floor needs. A single-Stat read is how the floor silently stops
        # being applied.
        stats = {q["MetricStat"]["Stat"] for q in athena_queries}
        assert stats == {"Sum", "SampleCount"}, (
            f"Expected both Sum and SampleCount on AthenaBytesScanned, got "
            f"{stats}. Without SampleCount there is no query count and "
            f"est_athena_cost falls back to bytes-only, which understates."
        )
        # And the value must have reached the caller, keyed by the emitted
        # Component rather than collapsed onto the function.
        assert result["athena_by_component"] == {
            "analytics-agent": {"bytes": 42.0, "queries": 42.0}
        }


@pytest.mark.unit
class TestBedrockPricing:
    """Pricing is loaded from the ConfigurationTable (single source of
    truth shared with data-plane cost math). Tests inject a fake pricing
    map into the module cache to bypass the DynamoDB call.
    """

    @pytest.fixture(autouse=True)
    def _pricing_map(self, rollup, monkeypatch):
        # Prices below are per-TOKEN USD, matching config_library/pricing.yaml.
        fake = {
            "bedrock/us.anthropic.claude-opus-4-1-abc": {
                "inputTokens": 15.0e-6,
                "outputTokens": 75.0e-6,
            },
            "bedrock/us.anthropic.claude-sonnet-4-20250514": {
                "inputTokens": 3.0e-6,
                "outputTokens": 15.0e-6,
            },
            "bedrock/eu.anthropic.claude-sonnet-4-5-20250929-v1:0": {
                "inputTokens": 3.0e-6,
                "outputTokens": 15.0e-6,
            },
            "bedrock/global.anthropic.claude-opus-4-7": {
                "inputTokens": 15.0e-6,
                "outputTokens": 75.0e-6,
            },
            "bedrock/us.anthropic.claude-3-5-haiku-20241022-v1:0": {
                "inputTokens": 0.8e-6,
                "outputTokens": 4.0e-6,
            },
            "bedrock/us.amazon.nova-lite-v1:0": {
                "inputTokens": 6.0e-8,
                "outputTokens": 2.4e-7,
            },
            "bedrock/us.amazon.nova-2-lite-v1:0": {
                "inputTokens": 3.0e-7,
                "outputTokens": 2.5e-6,
            },
        }
        monkeypatch.setattr(rollup, "_bedrock_pricing_map", fake)
        yield

    def test_opus_pricing(self, rollup):
        p = rollup._bedrock_price_for_model("us.anthropic.claude-opus-4-1-abc")
        assert p["in"] == 15.0e-6
        assert p["out"] == 75.0e-6

    def test_sonnet_pricing(self, rollup):
        p = rollup._bedrock_price_for_model("us.anthropic.claude-sonnet-4-20250514")
        assert p["in"] == 3.0e-6

    def test_unknown_model_is_unpriced(self, rollup):
        """An unknown model must NOT get Sonnet defaults (which silently
        overcounts Nova-Lite by 50× and undercounts Opus by 5×), and must not
        read as free either: its rates are None, so the row's Bedrock cost is
        NULL (#1964). An ERROR log names the config gap.
        """
        p = rollup._bedrock_price_for_model("some-brand-new-model")
        assert p == {"in": None, "out": None}

    def test_none_model_falls_back(self, rollup):
        p = rollup._bedrock_price_for_model(None)
        assert p == rollup.DEFAULT_BEDROCK_PRICE_PER_TOKEN

    def test_eu_region_id_matches_when_config_has_it(self, rollup):
        """Config keys are the exact ``bedrock/<full-model-id>`` shape used
        by data-plane cost math — no region-prefix stripping needed here.
        The eu/global variants ARE in config_library/pricing.yaml.
        """
        p = rollup._bedrock_price_for_model(
            "eu.anthropic.claude-sonnet-4-5-20250929-v1:0"
        )
        assert p["in"] == 3.0e-6
        assert p["out"] == 15.0e-6

    def test_global_region_id_matches_when_config_has_it(self, rollup):
        p = rollup._bedrock_price_for_model("global.anthropic.claude-opus-4-7")
        assert p["in"] == 15.0e-6
        assert p["out"] == 75.0e-6

    def test_nova_lite_bare_id(self, rollup):
        """Nova Lite v1 config entry — different pricing tier than Nova-2."""
        p = rollup._bedrock_price_for_model("us.amazon.nova-lite-v1:0")
        assert p["in"] == 6.0e-8
        assert p["out"] == 2.4e-7

    def test_nova_2_lite_priced_correctly(self, rollup):
        """Regression pin for round-4 finding: Nova-2 Lite was previously
        priced as Sonnet fallback (10× over on input, 6× on output).
        """
        p = rollup._bedrock_price_for_model("us.amazon.nova-2-lite-v1:0")
        # $0.30/M input, $2.50/M output → 3.0e-7 / 2.5e-6 per token.
        assert p["in"] == 3.0e-7
        assert p["out"] == 2.5e-6


@pytest.mark.unit
class TestIsAthenaTableMissing:
    """Round-20 review fix (#269): unambiguous markers must still bind
    to the specific ``table`` argument — otherwise a probe of
    ``metering_hourly`` would false-positive on a
    ``TABLE_NOT_FOUND: metering_docs_hourly`` error for a different table.
    """

    def test_unambiguous_marker_with_matching_table_returns_true(self, rollup):
        exc = RuntimeError(
            "TABLE_NOT_FOUND: table `awsdatacatalog.reporting.metering_hourly` does not exist"
        )
        assert rollup._is_athena_table_missing(exc, "metering_hourly") is True

    def test_unambiguous_marker_with_different_table_returns_false(self, rollup):
        """Regression pin for the round-20 finding: a
        TABLE_NOT_FOUND error about ``metering_docs_hourly`` must NOT
        satisfy a probe of ``metering_hourly``.
        """
        exc = RuntimeError("TABLE_NOT_FOUND: metering_docs_hourly does not exist")
        assert rollup._is_athena_table_missing(exc, "metering_hourly") is False

    def test_unambiguous_marker_no_table_arg_returns_true(self, rollup):
        """Bare shape probe (no table binding requested) still matches."""
        exc = RuntimeError("EntityNotFoundException: something")
        assert rollup._is_athena_table_missing(exc, None) is True

    def test_column_not_found_does_not_false_positive(self, rollup):
        """A ``does not exist`` error about a COLUMN must not satisfy
        a table-binding probe.
        """
        exc = RuntimeError("Column 'foo' does not exist in table 'metering_hourly'")
        # No unambiguous marker; only the bound-to-table forms match.
        assert rollup._is_athena_table_missing(exc, "metering_hourly") is False


@pytest.mark.unit
class TestCachedFailureRestart:
    """Round-20 review fixes for the cached-failure detection path
    (#1937 probe-swallow, #1949 dropped-token)."""

    def test_probe_transient_error_defaults_to_restart(self, rollup):
        """Round-20 fix (#1937): if the probe itself fails 3× in a row,
        we can't determine whether the returned QID is a cached failure
        — defaulting to trust would loop us right back into the
        cached-failure trap the round-19 fix was meant to break. Fix:
        default to RESTART on probe exhaustion.
        """
        from botocore.exceptions import ClientError

        athena = MagicMock()
        athena.start_query_execution.side_effect = [
            {"QueryExecutionId": "cached-failed-qid"},
            {"QueryExecutionId": "fresh-qid"},
        ]
        athena.get_query_execution.side_effect = ClientError(
            {"Error": {"Code": "ThrottlingException"}}, "GetQueryExecution"
        )
        with (
            patch.object(rollup, "athena_client", athena),
            patch.object(rollup, "_wait_for_athena"),
            patch.object(rollup, "time"),
        ):
            qid = rollup._run_athena(
                "SELECT 1",
                idempotency_key="idp-rollup-test-daily-2026-08-27" + "-pad" * 3,
            )
        # We MUST have restarted (2 start_query_execution calls).
        assert athena.start_query_execution.call_count == 2
        assert qid == "fresh-qid"

    def test_probe_exhausted_with_s3_manifest_skips_restart(self, rollup):
        """Design-safe patch for reviewer finding #7 (data_mart_rollup:
        probe-exhaustion + cached-success double-write). When
        ``get_query_execution`` is throttled for all 3 probe attempts,
        the previous default-to-FAILED behavior would restart a query
        that may have already succeeded → permanent 2× rows in the
        partition. The design-safe fix uses an independent success
        signal — Athena writes ``<query_id>-manifest.txt`` to the
        OutputLocation ONLY on INSERT INTO success. If manifest exists,
        we skip the restart (and round-23's cached_success suppresses
        the AthenaBytesScanned re-emit).
        """
        from botocore.exceptions import ClientError

        athena = MagicMock()
        athena.start_query_execution.return_value = {"QueryExecutionId": "orig-qid"}
        athena.get_query_execution.side_effect = ClientError(
            {"Error": {"Code": "ThrottlingException"}}, "GetQueryExecution"
        )
        s3 = MagicMock()
        s3.head_object.return_value = {"ContentLength": 42}  # manifest present
        with (
            patch.object(rollup, "athena_client", athena),
            patch.object(rollup, "s3_client", s3),
            patch.object(rollup, "QUERY_OUTPUT_LOCATION", "s3://b/prefix/"),
            patch.object(rollup, "_wait_for_athena") as wait_mock,
            patch.object(rollup, "time"),
        ):
            qid = rollup._run_athena(
                "SELECT 1",
                idempotency_key="idp-rollup-test-daily-2026-08-30" + "-pad" * 3,
            )
        # Only one start_query_execution — restart branch NOT taken.
        assert athena.start_query_execution.call_count == 1
        assert qid == "orig-qid"
        # Manifest lookup happened at the expected key.
        s3.head_object.assert_called_once_with(
            Bucket="b", Key="prefix/orig-qid-manifest.txt"
        )
        # cached_success → _wait_for_athena called with emit_self_cost=False
        # so AthenaBytesScanned does NOT double-emit.
        wait_mock.assert_called_once()
        assert wait_mock.call_args.kwargs.get("emit_self_cost") is False

    def test_probe_exhausted_without_s3_manifest_still_restarts(self, rollup):
        """The manifest probe MUST fail-safe: if the key is not present
        (query failed, or is still running, or never wrote a manifest),
        we default to the pre-existing restart branch — same behavior
        as before this fix. This guards against the manifest-missing
        case regressing the round-19/20 cached-failure escape."""
        from botocore.exceptions import ClientError

        athena = MagicMock()
        athena.start_query_execution.side_effect = [
            {"QueryExecutionId": "cached-failed-qid"},
            {"QueryExecutionId": "fresh-qid"},
        ]
        athena.get_query_execution.side_effect = ClientError(
            {"Error": {"Code": "ThrottlingException"}}, "GetQueryExecution"
        )
        s3 = MagicMock()
        s3.head_object.side_effect = ClientError(
            {"Error": {"Code": "404"}}, "HeadObject"
        )
        with (
            patch.object(rollup, "athena_client", athena),
            patch.object(rollup, "s3_client", s3),
            patch.object(rollup, "QUERY_OUTPUT_LOCATION", "s3://b/prefix/"),
            patch.object(rollup, "_wait_for_athena"),
            patch.object(rollup, "time"),
        ):
            qid = rollup._run_athena(
                "SELECT 1",
                idempotency_key="idp-rollup-test-daily-2026-08-30" + "-pad" * 3,
            )
        # Restart DID fire (2 start_query_execution calls).
        assert athena.start_query_execution.call_count == 2
        assert qid == "fresh-qid"

    def test_probe_exhausted_with_s3_error_defaults_to_restart(self, rollup):
        """Any error from ``s3_client.head_object`` (throttle, timeout,
        AccessDenied, transient network) must be treated as "no positive
        confirmation" — the manifest probe fails-safe to the restart
        branch. NEVER fail-open, because a spurious "SUCCEEDED" would
        suppress the restart of a genuinely-cached-failure query and
        lose that partition's data permanently."""
        from botocore.exceptions import BotoCoreError, ClientError

        athena = MagicMock()
        athena.start_query_execution.side_effect = [
            {"QueryExecutionId": "cached-failed-qid"},
            {"QueryExecutionId": "fresh-qid"},
        ]
        athena.get_query_execution.side_effect = ClientError(
            {"Error": {"Code": "ThrottlingException"}}, "GetQueryExecution"
        )
        s3 = MagicMock()
        s3.head_object.side_effect = BotoCoreError()
        with (
            patch.object(rollup, "athena_client", athena),
            patch.object(rollup, "s3_client", s3),
            patch.object(rollup, "QUERY_OUTPUT_LOCATION", "s3://b/prefix/"),
            patch.object(rollup, "_wait_for_athena"),
            patch.object(rollup, "time"),
        ):
            qid = rollup._run_athena(
                "SELECT 1",
                idempotency_key="idp-rollup-test-daily-2026-08-30" + "-pad" * 3,
            )
        # Fail-safe: restart fires despite the S3 error.
        assert athena.start_query_execution.call_count == 2
        assert qid == "fresh-qid"

    def test_cached_failure_restart_uses_fresh_token_not_none(self, rollup):
        """Round-20 fix (#1949): on cached-failure restart, DON'T drop
        the ClientRequestToken entirely — that forfeits Athena's dedup
        for the logical write and enables double-INSERT under Lambda
        hard-timeout race. Instead, append a fresh salt so Athena
        treats it as a new logical write while still deduping any
        concurrent retry of THIS attempt.
        """
        athena = MagicMock()
        athena.start_query_execution.side_effect = [
            {"QueryExecutionId": "cached-failed-qid"},
            {"QueryExecutionId": "fresh-qid"},
        ]
        athena.get_query_execution.return_value = {
            "QueryExecution": {"Status": {"State": "FAILED"}}
        }
        with (
            patch.object(rollup, "athena_client", athena),
            patch.object(rollup, "_wait_for_athena"),
        ):
            rollup._run_athena(
                "SELECT 1",
                idempotency_key="idp-rollup-test-metering_hourly-2026-08-27-13",
            )
        # First call had the ORIGINAL token; second call MUST have a token,
        # not None, and it MUST be different from the first.
        first_kwargs = athena.start_query_execution.call_args_list[0].kwargs
        second_kwargs = athena.start_query_execution.call_args_list[1].kwargs
        assert "ClientRequestToken" in first_kwargs
        assert "ClientRequestToken" in second_kwargs, (
            "restart MUST preserve dedup — round-20 finding #1949"
        )
        assert first_kwargs["ClientRequestToken"] != second_kwargs["ClientRequestToken"]


@pytest.mark.unit
class TestPricingUnavailableRaises:
    """Round-20 review fix (#1720): when the pricing map failed to
    load AND control-plane rows have bedrock activity, the rollup MUST
    raise so async retry replays with a fresh pricing load — otherwise
    the S3 idempotency skip locks est_bedrock_cost=0 for the hour
    forever.
    """

    def test_raises_when_pricing_unavailable_and_bedrock_rows_present(self, rollup):
        arns = ["arn:aws:lambda:us-east-1:1:function:AgentFn"]

        def cw_side_effect(function_name, hour_start, hour_end):  # noqa: ARG001
            return {
                "duration_ms": 100.0,
                "invocations": 1.0,
                "bedrock_by_component_model": {
                    (None, "anthropic.claude-opus"): {"in": 1, "out": 1}
                },
            }

        with (
            patch.object(rollup, "_s3_object_exists", return_value=False),
            patch.object(rollup, "_discover_control_plane_lambdas", return_value=arns),
            patch.object(
                rollup, "_get_cw_metrics_for_function", side_effect=cw_side_effect
            ),
            patch.object(rollup, "_get_lambda_memory_mb", return_value=(512, "x86_64")),
            # Simulate pricing-load failure.
            patch.object(rollup, "_load_bedrock_pricing_from_config", return_value={}),
        ):
            # Trip the unavailable flag directly (production sets it inside
            # _load_bedrock_pricing_from_config on the failure/empty path).
            rollup._bedrock_pricing_unavailable = True
            with pytest.raises(RuntimeError, match="pricing map was unavailable"):
                rollup._rollup_control_plane_hourly("2026-08-27", "13")

    def test_writes_when_pricing_unavailable_but_no_bedrock_activity(self, rollup):
        """Rows without bedrock activity — empty pricing is harmless
        (nothing to price), rollup should still write.
        """
        arns = ["arn:aws:lambda:us-east-1:1:function:NonBedrockFn"]

        def cw_side_effect(function_name, hour_start, hour_end):  # noqa: ARG001
            return {
                "duration_ms": 100.0,
                "invocations": 1.0,
                "bedrock_by_component_model": {},  # no bedrock calls
            }

        with (
            patch.object(rollup, "_s3_object_exists", return_value=False),
            patch.object(rollup, "_discover_control_plane_lambdas", return_value=arns),
            patch.object(
                rollup, "_get_cw_metrics_for_function", side_effect=cw_side_effect
            ),
            patch.object(rollup, "_get_lambda_memory_mb", return_value=(512, "x86_64")),
            patch.object(rollup, "_load_bedrock_pricing_from_config", return_value={}),
            patch.object(rollup, "_write_parquet") as write,
        ):
            rollup._bedrock_pricing_unavailable = True
            result = rollup._rollup_control_plane_hourly("2026-08-27", "13")
        write.assert_called_once()
        assert result["skipped"] is False


@pytest.mark.unit
class TestControlPlaneRollupFanOut:
    """Round-14 review fixes — total-outage detection and stable row order."""

    def test_total_fetch_failure_raises_instead_of_locking_empty_partition(
        self, rollup
    ):
        """Round-14 finding #1: when EVERY per-function CloudWatch fetch
        fails, ``rows`` stays empty and the old ``no_activity`` skip path
        masked the total outage as a legitimate zero-activity hour. The
        idempotency guard would then lock the partition forever and no
        async retry / DLQ ever fires. Fix: raise so Lambda's retry policy
        replays the hour and the DLQ alarm eventually pages oncall.
        """
        arns = [
            "arn:aws:lambda:us-east-1:1:function:FnA",
            "arn:aws:lambda:us-east-1:1:function:FnB",
        ]
        with (
            patch.object(rollup, "_s3_object_exists", return_value=False),
            patch.object(rollup, "_discover_control_plane_lambdas", return_value=arns),
            patch.object(
                rollup,
                "_get_cw_metrics_for_function",
                side_effect=RuntimeError("CW throttled"),
            ),
            patch.object(rollup, "_write_parquet") as write,
        ):
            with pytest.raises(RuntimeError, match="all .* function fetches failed"):
                rollup._rollup_control_plane_hourly("2026-08-27", "13")
        write.assert_not_called()

    def test_partial_fetch_failure_still_writes_surviving_rows(self, rollup):
        """A single flaky function must NOT tank the whole partition —
        the survivor rows still write to parquet."""
        arns = [
            "arn:aws:lambda:us-east-1:1:function:FnGood",
            "arn:aws:lambda:us-east-1:1:function:FnBad",
        ]

        def cw_side_effect(function_name, hour_start, hour_end):  # noqa: ARG001
            if function_name == "FnBad":
                raise RuntimeError("throttled")
            return {
                "duration_ms": 100.0,
                "invocations": 1.0,
                "bedrock_by_component_model": {},
            }

        with (
            patch.object(rollup, "_s3_object_exists", return_value=False),
            patch.object(rollup, "_discover_control_plane_lambdas", return_value=arns),
            patch.object(
                rollup,
                "_get_cw_metrics_for_function",
                side_effect=cw_side_effect,
            ),
            patch.object(rollup, "_get_lambda_memory_mb", return_value=(512, "x86_64")),
            patch.object(rollup, "_write_parquet") as write,
        ):
            result = rollup._rollup_control_plane_hourly("2026-08-27", "13")
        assert result["skipped"] is False
        assert result["rows"] >= 1
        write.assert_called_once()
        # Written rows come from FnGood only.
        written_rows = write.call_args[0][0]
        assert all(r["function_name"] == "FnGood" for r in written_rows)

    def test_rows_are_sorted_by_function_name_then_bedrock_model(self, rollup):
        """Round-14 finding #2: sort must key on ``bedrock_model``, not the
        non-existent ``model`` field. A wrong key silently collapsed the
        sort to function-name-only, hiding a future divergence in
        ``_build_control_plane_rows`` iteration order that would break
        the round-8 shared-columns-on-first-model invariant.
        """
        arns = [
            "arn:aws:lambda:us-east-1:1:function:ZFunction",
            "arn:aws:lambda:us-east-1:1:function:AFunction",
        ]

        def cw_side_effect(function_name, hour_start, hour_end):  # noqa: ARG001
            return {
                "duration_ms": 100.0,
                "invocations": 1.0,
                "bedrock_by_component_model": {
                    (None, "zz.model"): {"in": 1, "out": 1},
                    (None, "aa.model"): {"in": 1, "out": 1},
                },
            }

        with (
            patch.object(rollup, "_s3_object_exists", return_value=False),
            patch.object(rollup, "_discover_control_plane_lambdas", return_value=arns),
            patch.object(
                rollup,
                "_get_cw_metrics_for_function",
                side_effect=cw_side_effect,
            ),
            patch.object(rollup, "_get_lambda_memory_mb", return_value=(512, "x86_64")),
            patch.object(
                rollup,
                "_bedrock_pricing_map",
                {"bedrock/zz.model": {"inputTokens": 0.0, "outputTokens": 0.0}},
            ),
            patch.object(rollup, "_write_parquet") as write,
        ):
            rollup._rollup_control_plane_hourly("2026-08-27", "13")
        written_rows = write.call_args[0][0]
        # AFunction rows come before ZFunction; within each function
        # bedrock_model=aa.model precedes zz.model.
        ordered = [(r["function_name"], r["bedrock_model"]) for r in written_rows]
        assert ordered == sorted(ordered)
        assert ordered[0][0] == "AFunction"
        assert ordered[-1][0] == "ZFunction"


@pytest.mark.unit
class TestDataPlaneLambdaRollup:
    """Round-23 review coverage for the round-22 additions: the new
    ``data_plane_lambda_hourly`` rollup and its sibling helpers.
    """

    def test_discover_data_plane_lambdas_uses_data_tag(self, rollup):
        with (
            patch.object(rollup, "_enumerate_stack_tree", return_value=["root"]),
            patch.object(
                rollup, "_get_resources_by_tag", return_value=["arn:...:function:X"]
            ) as gr,
        ):
            arns = rollup._discover_data_plane_lambdas()
        # The tag filter MUST include idp:plane=data and be scoped to
        # the discovered stack tree.
        gr.assert_called_once()
        (tags,) = gr.call_args.args
        assert tags == {
            "aws:cloudformation:stack-name": ["root"],
            "idp:plane": ["data"],
        }
        assert arns == ["arn:...:function:X"]

    def test_data_plane_rollup_skips_when_partition_exists(self, rollup):
        with (
            patch.object(rollup, "_s3_object_exists", return_value=True),
            patch.object(rollup, "_write_parquet") as write,
        ):
            result = rollup._rollup_data_plane_lambda_hourly("2026-08-27", "13")
        assert result == {"skipped": True, "reason": "partition_exists"}
        write.assert_not_called()

    def test_data_plane_rollup_writes_expected_row_shape(self, rollup):
        """A single active Lambda produces one Lambda-only row (no
        bedrock_model, no athena_bytes_sum, no bedrock_tokens_*, no
        est_bedrock_cost / est_athena_cost)."""
        arns = ["arn:aws:lambda:us-east-1:1:function:OCRFunction"]

        cw = MagicMock()
        # Duration + Invocations for one hour.
        cw.get_metric_data.return_value = {
            "MetricDataResults": [
                {"Id": "d", "Values": [12000.0]},
                {"Id": "i", "Values": [3.0]},
            ]
        }
        with (
            patch.object(rollup, "_s3_object_exists", return_value=False),
            patch.object(rollup, "_discover_data_plane_lambdas", return_value=arns),
            patch.object(rollup, "cloudwatch_client", cw),
            patch.object(rollup, "_get_lambda_memory_mb", return_value=(1024, "arm64")),
            patch.object(rollup, "_write_parquet") as write,
        ):
            result = rollup._rollup_data_plane_lambda_hourly("2026-08-27", "13")
        assert result["skipped"] is False
        assert result["rows"] == 1
        # Verify _write_parquet was called with the data_plane_lambda schema.
        write.assert_called_once()
        _, kwargs = write.call_args
        assert kwargs.get("schema_name") == "data_plane_lambda"
        written_rows = write.call_args[0][0]
        assert len(written_rows) == 1
        r = written_rows[0]
        # Only Lambda-only columns present. Bedrock/Athena keys forbidden
        # so a future accidental schema drift is caught at test time.
        assert set(r.keys()) == {
            "hour_ts",
            "function_name",
            "component",
            "invocations",
            "duration_ms_sum",
            "est_lambda_cost",
        }
        assert r["function_name"] == "OCRFunction"
        assert r["invocations"] == 3
        assert r["duration_ms_sum"] == 12000
        # 12s at 1GB arm64 → 12 * 1.3334e-5 = ~$0.00016 + 3 * $0.0000002 ≈ $0.00016
        assert r["est_lambda_cost"] > 0

    def test_data_plane_rollup_drops_zero_activity_rows(self, rollup):
        arns = [
            "arn:aws:lambda:us-east-1:1:function:IdleFn",
            "arn:aws:lambda:us-east-1:1:function:ActiveFn",
        ]
        cw = MagicMock()

        def cw_side_effect(**kwargs):
            # queries=[Duration(Id=d), Invocations(Id=i)]; return zeros for
            # IdleFn, real numbers for ActiveFn (identified via dim).
            fn = kwargs["MetricDataQueries"][0]["MetricStat"]["Metric"]["Dimensions"][
                0
            ]["Value"]
            if fn == "IdleFn":
                return {
                    "MetricDataResults": [
                        {"Id": "d", "Values": []},
                        {"Id": "i", "Values": []},
                    ]
                }
            return {
                "MetricDataResults": [
                    {"Id": "d", "Values": [100.0]},
                    {"Id": "i", "Values": [1.0]},
                ]
            }

        cw.get_metric_data.side_effect = cw_side_effect
        with (
            patch.object(rollup, "_s3_object_exists", return_value=False),
            patch.object(rollup, "_discover_data_plane_lambdas", return_value=arns),
            patch.object(rollup, "cloudwatch_client", cw),
            patch.object(rollup, "_get_lambda_memory_mb", return_value=(512, "x86_64")),
            patch.object(rollup, "_write_parquet") as write,
        ):
            result = rollup._rollup_data_plane_lambda_hourly("2026-08-27", "13")
        assert result["skipped"] is False
        # IdleFn dropped, ActiveFn written.
        written_rows = write.call_args[0][0]
        assert [r["function_name"] for r in written_rows] == ["ActiveFn"]

    def test_data_plane_rollup_no_lambdas_soft_skips(self, rollup):
        """Fresh install has no data-plane Lambdas yet — must NOT raise."""
        with (
            patch.object(rollup, "_s3_object_exists", return_value=False),
            patch.object(rollup, "_discover_data_plane_lambdas", return_value=[]),
        ):
            result = rollup._rollup_data_plane_lambda_hourly("2026-08-27", "13")
        assert result == {"skipped": True, "reason": "no_data_lambdas"}

    def test_data_plane_rollup_total_outage_raises(self, rollup):
        """Round-14 pattern: if EVERY function's fetch fails, refuse to
        write an empty partition — S3 idempotency would lock the hour
        into a permanent hole. Async retry must replay."""
        arns = ["arn:aws:lambda:us-east-1:1:function:FnA"]
        cw = MagicMock()
        cw.get_metric_data.side_effect = RuntimeError("CW throttled")
        with (
            patch.object(rollup, "_s3_object_exists", return_value=False),
            patch.object(rollup, "_discover_data_plane_lambdas", return_value=arns),
            patch.object(rollup, "cloudwatch_client", cw),
        ):
            with pytest.raises(RuntimeError, match="all .* function fetches failed"):
                rollup._rollup_data_plane_lambda_hourly("2026-08-27", "13")

    def test_write_parquet_data_plane_schema_dispatch(self, rollup):
        """The ``schema_name='data_plane_lambda'`` dispatch was
        added in this commit; verify it uses the minimal Lambda-only
        schema (round-22 audit caught the missing dispatch that would
        have silently applied the control-plane schema to data-plane
        rows, filling Bedrock/Athena columns with null junk)."""
        import io as _io

        import pyarrow.parquet as _pq

        rows = [
            {
                "hour_ts": datetime(2026, 8, 27, 13, 0, tzinfo=timezone.utc),
                "function_name": "OCRFunction",
                "component": "ocr",
                "invocations": 5,
                "duration_ms_sum": 50000,
                "est_lambda_cost": 0.001,
            }
        ]
        s3 = MagicMock()
        with (
            patch.object(rollup, "_s3_object_exists", return_value=False),
            patch.object(rollup, "s3_client", s3),
        ):
            rollup._write_parquet(rows, "test-key", schema_name="data_plane_lambda")
        # Read back the uploaded bytes and inspect the schema.
        put_kwargs = s3.put_object.call_args.kwargs
        body = put_kwargs["Body"]
        pf = _pq.ParquetFile(_io.BytesIO(body))
        col_names = set(pf.schema_arrow.names)
        # Must NOT contain control-plane-only columns.
        for forbidden in (
            "bedrock_model",
            "athena_bytes_sum",
            "bedrock_tokens_in",
            "bedrock_tokens_out",
            "est_athena_cost",
            "est_bedrock_cost",
        ):
            assert forbidden not in col_names, (
                f"data_plane_lambda schema leaked control-plane column: {forbidden}"
            )
        assert col_names == {
            "hour_ts",
            "function_name",
            "component",
            "invocations",
            "duration_ms_sum",
            "est_lambda_cost",
        }

    # ------------------------------------------------------------------
    # Writer schema <-> Glue table parity.
    # ------------------------------------------------------------------

    #: Glue column type -> the pyarrow type the writer must declare for it.
    _GLUE_TO_ARROW = {
        "string": "string",
        "bigint": "int64",
        "double": "double",
        "timestamp": "timestamp[ms, tz=UTC]",
    }

    #: ``_write_parquet`` schema name -> the Glue table logical id it feeds.
    _SCHEMA_TO_GLUE_TABLE = {
        "control_plane": "ControlPlaneHourlyTable",
        "data_plane_lambda": "DataPlaneLambdaHourlyTable",
    }

    @pytest.mark.parametrize(
        "schema_name,logical_id", sorted(_SCHEMA_TO_GLUE_TABLE.items())
    )
    def test_writer_schema_matches_the_glue_table(
        self, rollup, schema_name, logical_id
    ):
        """The Parquet writer's schema and the Glue table's Columns are two
        hand-maintained lists of the same thing, in two files, and nothing
        tied them together.

        Either direction of drift is silent. A column in Glue that the
        writer never writes reads NULL forever; a column the writer emits
        that Glue does not declare is invisible to every query. Neither
        raises, so the table just quietly answers wrong — and because
        rollup partitions are immutable, every hour written before anyone
        notices keeps the wrong shape.

        Name ORDER is asserted, not just membership: Athena resolves these
        Parquet columns by name, but a positional reader exists in
        principle and appending is free, so keeping the two orders equal
        costs nothing and removes the question.

        Parametrised over every schema ``_write_parquet`` knows, so a new
        rollup table is covered without editing this test — adding a
        schema branch without a mapping entry fails the closure test below.
        """
        import io as _io
        import re as _re
        from pathlib import Path as _Path

        import pyarrow.parquet as _pq
        import yaml as _yaml

        class _CfnLoader(_yaml.SafeLoader):
            """CFN short-form tags are not valid YAML tags; keep the value."""

        def _passthrough(loader, _suffix, node):
            if isinstance(node, _yaml.ScalarNode):
                return loader.construct_scalar(node)
            if isinstance(node, _yaml.SequenceNode):
                return loader.construct_sequence(node, deep=True)
            return loader.construct_mapping(node, deep=True)

        _CfnLoader.add_multi_constructor("!", _passthrough)

        # Derive the root from the module UNDER TEST (src/lambda/<fn>/index.py)
        # rather than from this file, so the two cannot disagree about which
        # checkout is being measured.
        repo_root = _Path(rollup.__file__).resolve().parents[3]
        template = _yaml.load(
            (repo_root / "template.yaml").read_text(encoding="utf-8"),
            Loader=_CfnLoader,
        )
        resource = template["Resources"][logical_id]
        glue_columns = resource["Properties"]["TableInput"]["StorageDescriptor"][
            "Columns"
        ]
        glue_names = [c["Name"] for c in glue_columns]
        glue_types = [c["Type"] for c in glue_columns]

        # Drive the real writer so the schema under test is the one that
        # ships, not a copy of it restated here.
        row = {}
        for name, gtype in zip(glue_names, glue_types):
            if gtype == "timestamp":
                row[name] = datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc)
            elif gtype == "string":
                row[name] = "x"
            elif gtype == "bigint":
                row[name] = 1
            else:
                row[name] = 1.0
        s3 = MagicMock()
        with (
            patch.object(rollup, "_s3_object_exists", return_value=False),
            patch.object(rollup, "s3_client", s3),
        ):
            rollup._write_parquet([row], "k", schema_name=schema_name)
        body = s3.put_object.call_args.kwargs["Body"]
        arrow_schema = _pq.ParquetFile(_io.BytesIO(body)).schema_arrow

        assert list(arrow_schema.names) == glue_names, (
            f"{logical_id} and the '{schema_name}' writer schema disagree. "
            f"Glue: {glue_names}. Writer: {list(arrow_schema.names)}."
        )
        for name, gtype in zip(glue_names, glue_types):
            expected = self._GLUE_TO_ARROW[gtype]
            actual = str(arrow_schema.field(name).type)
            # pyarrow renders the tz-aware timestamp with a space; normalise.
            assert _re.sub(r"\s+", "", actual) == _re.sub(r"\s+", "", expected), (
                f"{logical_id}.{name} is Glue '{gtype}' but the writer "
                f"declares '{actual}'."
            )

    def test_every_writer_schema_has_a_glue_table_mapping(self, rollup):
        """Closure over the parity test above: a new ``schema_name`` branch
        in ``_write_parquet`` with no entry in ``_SCHEMA_TO_GLUE_TABLE``
        would be silently unchecked, which is the state that made the
        parity gap possible in the first place.

        Read from the module SOURCE rather than by calling the writer,
        because the branches are inline ``if``/``elif`` on a string and
        there is no registry to enumerate.
        """
        import re as _re
        from pathlib import Path as _Path

        source = _Path(rollup.__file__).read_text(encoding="utf-8")
        branches = set(_re.findall(r'schema_name == "([a-z_]+)"', source))
        assert branches, "Found no schema_name branches - did the writer change shape?"
        assert branches == set(self._SCHEMA_TO_GLUE_TABLE), (
            f"_write_parquet knows {sorted(branches)} but the parity test "
            f"maps {sorted(self._SCHEMA_TO_GLUE_TABLE)}."
        )

    def test_write_parquet_control_plane_schema_carries_athena_queries(self, rollup):
        """``athena_queries`` must reach the Parquet file. ``est_athena_cost``
        is driven by it whenever the 10 MB-per-query floor binds, so without
        the column the cost cannot be audited from the row — and the Glue
        table declaring a column the writer never writes reads as NULL
        forever, silently.

        The column must also be LAST: the Glue table is Parquet with no
        ``parquet.column.index.access``, so partitions written before it
        existed resolve by name and read NULL. Moving it earlier would be
        safe for name resolution and wrong for any positional reader.
        """
        import io as _io

        import pyarrow.parquet as _pq

        rows = [
            {
                "hour_ts": datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc),
                "function_name": "DataMartRollupFunction",
                "component": "rollup-lambda",
                "bedrock_model": None,
                "invocations": 1,
                "duration_ms_sum": 30_000,
                "athena_bytes_sum": 5_000_000,
                "athena_queries": 264,
                "bedrock_tokens_in": 0,
                "bedrock_tokens_out": 0,
                "est_lambda_cost": 0.001,
                "est_athena_cost": 0.0138,
                "est_bedrock_cost": 0.0,
            }
        ]
        s3 = MagicMock()
        with (
            patch.object(rollup, "_s3_object_exists", return_value=False),
            patch.object(rollup, "s3_client", s3),
        ):
            rollup._write_parquet(rows, "test-key", schema_name="control_plane")
        body = s3.put_object.call_args.kwargs["Body"]
        pf = _pq.ParquetFile(_io.BytesIO(body))
        names = list(pf.schema_arrow.names)
        assert "athena_queries" in names
        assert names[-1] == "athena_queries", (
            f"athena_queries must be the LAST column so pre-existing "
            f"partitions read it as NULL; got {names}"
        )
        table = pf.read()
        assert table.column("athena_queries").to_pylist() == [264]

    def test_write_parquet_rejects_unknown_schema_name(self, rollup):
        with (
            patch.object(rollup, "_s3_object_exists", return_value=False),
            patch.object(rollup, "s3_client", MagicMock()),
        ):
            with pytest.raises(ValueError, match="unknown schema_name"):
                rollup._write_parquet([], "test-key", schema_name="bogus")


# ---------------------------------------------------------------------------
# Backfill mode — repopulate rollup partitions for a caller-supplied window
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestBackfillMode:
    """``mode: 'backfill'`` iterates hours in [start, end) and re-runs the
    four per-document hourly rollups. Idempotent — already-written
    partitions are no-ops via the existing HeadObject skip.
    """

    def test_backfill_mode_dispatches_to_run_backfill(self, rollup):
        with patch.object(
            rollup, "_run_backfill", return_value={"mode": "backfill"}
        ) as bf:
            result = rollup.handler(
                {
                    "mode": "backfill",
                    "start": "2026-09-01T00:00:00Z",
                    "end": "2026-09-02T00:00:00Z",
                },
                None,
            )
        bf.assert_called_once()
        assert result["mode"] == "backfill"

    def test_backfill_requires_start_and_end(self, rollup):
        with pytest.raises(ValueError, match="requires 'start' and 'end'"):
            rollup.handler({"mode": "backfill"}, None)
        with pytest.raises(ValueError, match="requires 'start' and 'end'"):
            rollup.handler({"mode": "backfill", "start": "2026-09-01T00:00:00Z"}, None)

    def test_backfill_iterates_hours_and_calls_all_four_rollups(self, rollup):
        """A 3-hour window must invoke all four hourly rollups per hour —
        12 calls total. Order matters only within an hour (all four
        run before advancing) so the accumulator's per-hour bookkeeping
        stays consistent."""
        calls = []

        def _rec(label):
            def _fn(date, hour):
                calls.append((label, date, hour))
                return {"skipped": False}

            return _fn

        with (
            patch.object(rollup, "_rollup_metering_hourly", side_effect=_rec("mh")),
            patch.object(
                rollup, "_rollup_metering_docs_hourly", side_effect=_rec("mdh")
            ),
            patch.object(
                rollup, "_rollup_control_plane_hourly", side_effect=_rec("cph")
            ),
            patch.object(
                rollup, "_rollup_data_plane_lambda_hourly", side_effect=_rec("dph")
            ),
        ):
            result = rollup._run_backfill(
                "2026-09-01T00:00:00Z", "2026-09-01T03:00:00Z"
            )
        # 3 hours × 4 rollups = 12 calls.
        assert len(calls) == 12
        # Each hour must have all four labels present.
        for hour in ("00", "01", "02"):
            hour_calls = {label for label, _d, h in calls if h == hour}
            assert hour_calls == {"mh", "mdh", "cph", "dph"}, (
                f"Hour {hour} missing rollups: {hour_calls}"
            )
        # Every call must have the correct date (no boundary bugs).
        assert all(d == "2026-09-01" for _l, d, _h in calls)
        # Result accumulator: 3 hours, all succeeded.
        assert result["hours_attempted"] == 3
        assert result["hours_succeeded"] == 3
        assert result["hours_failed"] == 0
        assert result["hours_partial"] == 0
        assert result["failures"] == []

    def test_backfill_records_partial_failures_and_continues(self, rollup):
        """If one rollup fails for one hour, the other three still write
        and the accumulator classifies the hour as 'partial'. Iteration
        continues to the next hour rather than aborting the whole
        backfill — matches the reconciler's use case, where an
        individual gap shouldn't block filling in others."""

        def _ok(_d, _h):
            return {"skipped": False}

        def _fail_first_hour_only(date, hour):
            if hour == "00":
                raise RuntimeError("transient athena hiccup")
            return {"skipped": False}

        with (
            patch.object(
                rollup, "_rollup_metering_hourly", side_effect=_fail_first_hour_only
            ),
            patch.object(rollup, "_rollup_metering_docs_hourly", side_effect=_ok),
            patch.object(rollup, "_rollup_control_plane_hourly", side_effect=_ok),
            patch.object(rollup, "_rollup_data_plane_lambda_hourly", side_effect=_ok),
        ):
            result = rollup._run_backfill(
                "2026-09-01T00:00:00Z", "2026-09-01T02:00:00Z"
            )
        assert result["hours_attempted"] == 2
        assert result["hours_succeeded"] == 1  # hour 01
        assert result["hours_partial"] == 1  # hour 00: mh failed, other 3 ok
        assert result["hours_failed"] == 0
        assert len(result["failures"]) == 1
        assert result["failures"][0]["hour"] == "00"
        assert result["failures"][0]["table"] == "metering_hourly"
        assert "transient athena hiccup" in result["failures"][0]["error"]

    def test_backfill_rejects_reversed_range(self, rollup):
        with pytest.raises(ValueError, match="strictly before"):
            rollup._run_backfill("2026-09-02T00:00:00Z", "2026-09-01T00:00:00Z")

    def test_backfill_rejects_malformed_timestamp(self, rollup):
        with pytest.raises(ValueError, match="ISO 8601"):
            rollup._run_backfill("not a timestamp", "2026-09-01T00:00:00Z")

    def test_backfill_bound_naive_datetime_treated_as_utc(self, rollup):
        """Timezone-naive ISO strings must be treated as UTC (matches the
        pipeline's queue-time convention) — not raise on the missing tz."""
        parsed = rollup._parse_backfill_bound("2026-09-01T00:00:00", "start")
        assert parsed.tzinfo is not None
        assert parsed.utcoffset().total_seconds() == 0


@pytest.mark.unit
class TestBackfillMigrateDeprecatedNoOp:
    """``mode: 'backfill_migrate'`` is deprecated — the migration moved
    to the ``DataMartMigrationStateMachine`` in 2.0. The mode is kept
    as a NO-OP so any queued async retries from the pre-SFN Lambda-only
    design succeed cleanly (rather than DLQ-firing an alarm the operator
    has to interpret). See CHANGELOG + docs/reporting-sql-layer.md."""

    def test_deprecated_backfill_migrate_returns_noop(self, rollup):
        result = rollup.handler({"mode": "backfill_migrate", "days": 30}, None)
        assert result.get("deprecated") is True
        assert "no-op" in result.get("action", "").lower()
        assert result["mode"] == "backfill_migrate"

    def test_deprecated_mode_does_not_touch_ssm_s3_or_athena(self, rollup):
        """Whatever the payload, the deprecated no-op must not modify
        any live state — an accidental invocation must not perturb
        production."""
        with (
            patch.object(rollup, "boto3", MagicMock()) as mock_boto3,
            patch.object(rollup, "_purge_s3_prefix") as purge,
            patch.object(rollup, "_run_backfill") as bf,
        ):
            rollup.handler(
                {"mode": "backfill_migrate", "days": 30, "start": "x", "end": "y"},
                None,
            )
        # No AWS SDK client instantiated for a no-op path.
        # (boto3 module mock — client() may not even be called.)
        purge.assert_not_called()
        bf.assert_not_called()
        # get_parameter / put_parameter must not have been touched either.
        # (The boto3 module is patched, so any client.get_parameter call
        # would go through mock_boto3.client(...).get_parameter().)
        client_calls = mock_boto3.client.mock_calls
        assert all("ssm" not in str(c).lower() for c in client_calls), (
            f"deprecated mode must not touch SSM; got {client_calls}"
        )


@pytest.mark.unit
class TestCheckMarkerState:
    """``mode: 'check_marker_state'`` — SFN's first task. Reads the SSM
    marker, parses it, returns a routing decision the state machine's
    Choice state consumes. Three outcomes:
      * completed matching days → short_circuit
      * in_progress matching days → skip_purge
      * absent / unrecognised / different days → full flow
    """

    def test_absent_marker_returns_full_flow_routing(self, rollup):
        with patch.object(rollup, "boto3", MagicMock()) as mock_boto3:
            ssm_mock = mock_boto3.client.return_value
            ssm_mock.exceptions.ParameterNotFound = type(
                "ParameterNotFound", (Exception,), {}
            )
            ssm_mock.get_parameter.side_effect = ssm_mock.exceptions.ParameterNotFound()
            result = rollup.handler({"mode": "check_marker_state", "days": 30}, None)
        assert result["state"] == "absent"
        assert result["should_short_circuit"] is False
        assert result["should_skip_purge"] is False

    def test_completed_marker_matching_days_returns_short_circuit(self, rollup):
        with patch.object(rollup, "boto3", MagicMock()) as mock_boto3:
            ssm_mock = mock_boto3.client.return_value
            ssm_mock.exceptions.ParameterNotFound = type(
                "ParameterNotFound", (Exception,), {}
            )
            ssm_mock.get_parameter.return_value = {
                "Parameter": {
                    "Value": "days=30;state=completed;completed_at=2026-09-04T12:00:00+00:00"
                }
            }
            result = rollup.handler({"mode": "check_marker_state", "days": 30}, None)
        assert result["state"] == "completed"
        assert result["should_short_circuit"] is True
        assert result["should_skip_purge"] is False

    def test_in_progress_marker_matching_days_returns_skip_purge(self, rollup):
        """THE KEY retry-safety routing test. A prior state-machine run
        purged and started backfill, then Lambda timed out mid-chunk.
        A restart reads the marker and MUST route to skip_purge (not
        short_circuit and not full_flow)."""
        with patch.object(rollup, "boto3", MagicMock()) as mock_boto3:
            ssm_mock = mock_boto3.client.return_value
            ssm_mock.exceptions.ParameterNotFound = type(
                "ParameterNotFound", (Exception,), {}
            )
            ssm_mock.get_parameter.return_value = {
                "Parameter": {
                    "Value": "days=30;state=in_progress;started_at=2026-09-04T12:00:00+00:00"
                }
            }
            result = rollup.handler({"mode": "check_marker_state", "days": 30}, None)
        assert result["state"] == "in_progress"
        assert result["should_short_circuit"] is False
        assert result["should_skip_purge"] is True

    def test_different_days_treated_as_fresh_migration(self, rollup):
        """Marker says days=30 completed, request is for days=45 → not
        the same migration → full flow."""
        with patch.object(rollup, "boto3", MagicMock()) as mock_boto3:
            ssm_mock = mock_boto3.client.return_value
            ssm_mock.exceptions.ParameterNotFound = type(
                "ParameterNotFound", (Exception,), {}
            )
            ssm_mock.get_parameter.return_value = {
                "Parameter": {"Value": "days=30;state=completed;completed_at=x"}
            }
            result = rollup.handler({"mode": "check_marker_state", "days": 45}, None)
        assert result["state"] == "unrecognised"
        assert result["should_short_circuit"] is False
        assert result["should_skip_purge"] is False

    def test_ssm_read_error_propagates(self, rollup):
        """A non-``ParameterNotFound`` SSM error (throttle, IAM denial,
        service outage) MUST propagate — coercing it to ``state=absent``
        routes the state machine's Choice into the destructive
        InitialPurge branch on a stack whose migration was already
        completed. Preferred behaviour: the state machine's Lambda-error
        Retry catches transient SDK errors up to 6× with backoff, and a
        persistent failure fails the execution visibly rather than
        silently destroying customer rollup data on a routine
        CustomResource re-fire."""
        with patch.object(rollup, "boto3", MagicMock()) as mock_boto3:
            ssm_mock = mock_boto3.client.return_value
            ssm_mock.exceptions.ParameterNotFound = type(
                "ParameterNotFound", (Exception,), {}
            )
            ssm_mock.get_parameter.side_effect = RuntimeError("SSM regional outage")
            with pytest.raises(RuntimeError, match="SSM regional outage"):
                rollup.handler({"mode": "check_marker_state", "days": 30}, None)


@pytest.mark.unit
class TestWriteMarker:
    """``mode: 'write_marker'`` — writes the SSM marker to either
    ``state=in_progress`` (called after purge, before backfill) or
    ``state=completed`` (called at the terminal WriteCompletedMarker
    step in the state machine)."""

    def test_write_in_progress_marker(self, rollup):
        with patch.object(rollup, "boto3", MagicMock()) as mock_boto3:
            ssm_mock = mock_boto3.client.return_value
            result = rollup.handler(
                {"mode": "write_marker", "state": "in_progress", "days": 30},
                None,
            )
        ssm_mock.put_parameter.assert_called_once()
        put_kwargs = ssm_mock.put_parameter.call_args.kwargs
        assert "state=in_progress" in put_kwargs["Value"]
        assert "days=30" in put_kwargs["Value"]
        assert put_kwargs["Overwrite"] is True
        assert result["state"] == "in_progress"
        assert result["days"] == 30
        assert "state=in_progress" in result["marker"]

    def test_write_completed_marker(self, rollup):
        with patch.object(rollup, "boto3", MagicMock()) as mock_boto3:
            ssm_mock = mock_boto3.client.return_value
            result = rollup.handler(
                {"mode": "write_marker", "state": "completed", "days": 45},
                None,
            )
        put_kwargs = ssm_mock.put_parameter.call_args.kwargs
        assert "state=completed" in put_kwargs["Value"]
        assert "days=45" in put_kwargs["Value"]
        assert result["state"] == "completed"

    def test_write_marker_rejects_invalid_state(self, rollup):
        with patch.object(rollup, "boto3", MagicMock()):
            with pytest.raises(ValueError, match="'in_progress' or 'completed'"):
                rollup.handler(
                    {"mode": "write_marker", "state": "bogus", "days": 30},
                    None,
                )


@pytest.mark.unit
class TestPurgeRollupPrefixes:
    """``mode: 'purge_rollup_prefixes'`` — Task-mode wrapper around
    ``_purge_rollup_window`` that the state machine invokes for the
    initial purge. Deletes date-partitioned parquet under the four
    per-document rollup prefixes, scoped to ``[anchor - days, anchor)``.
    """

    def _mock_paginator_with_dates(self, dates_by_prefix):
        """Build a paginator mock that, for each ``Prefix=`` param,
        returns a single page whose ``CommonPrefixes`` are the
        ``date=YYYY-MM-DD/`` sub-prefixes named in ``dates_by_prefix``.
        Mirrors the shape S3 ``ListObjectsV2 Delimiter="/"`` returns.
        """

        def paginate(**kwargs):
            table_prefix = kwargs["Prefix"]
            common = [
                {"Prefix": f"{table_prefix}date={d}/"}
                for d in dates_by_prefix.get(table_prefix, [])
            ]
            return iter([{"CommonPrefixes": common}])

        pag = MagicMock()
        pag.paginate.side_effect = paginate
        return pag

    def test_purge_covers_all_four_prefixes_within_window(self, rollup):
        """Every table gets its in-window date= partitions purged."""
        # Windowed anchor: 2026-09-22 00:00 UTC → start = 2026-08-23 00:00 UTC.
        # In-window dates chosen so every table has at least one hit.
        in_window_dates = ["2026-08-23", "2026-09-01", "2026-09-21"]
        dates = {
            "metering_hourly/": in_window_dates,
            "metering_daily/": in_window_dates,
            "metering_docs_hourly/": in_window_dates,
            "metering_docs_daily/": in_window_dates,
        }
        purged: list = []

        def _fake_purge(bucket, prefix):
            purged.append((bucket, prefix))
            return 7  # arbitrary — assertion is on which prefixes, not counts

        with (
            patch.object(rollup, "_purge_s3_prefix", side_effect=_fake_purge),
            patch.object(
                rollup.s3_client,
                "get_paginator",
                return_value=self._mock_paginator_with_dates(dates),
            ),
        ):
            result = rollup.handler(
                {
                    "mode": "purge_rollup_prefixes",
                    "days": 30,
                    "time": "2026-09-22T00:00:00Z",
                },
                None,
            )
        # Every table × every in-window date should be deleted.
        assert len(purged) == 4 * len(in_window_dates)
        purged_prefixes = sorted(p for _b, p in purged)
        for table in (
            "metering_hourly/",
            "metering_daily/",
            "metering_docs_hourly/",
            "metering_docs_daily/",
        ):
            for d in in_window_dates:
                assert f"{table}date={d}/" in purged_prefixes
        assert result["total"] == 4 * len(in_window_dates) * 7
        assert result["window_start"].startswith("2026-08-23")
        assert result["window_end"].startswith("2026-09-22")

    def test_purge_bounded_window_preserves_out_of_window_partitions(self, rollup):
        """Regression pin for the data-loss defect: a stack that has been
        running longer than the migration window (default 30 d, retention
        default 365 d) must keep its older rollup partitions intact. The
        purge is scoped to date= partitions inside [anchor - days,
        anchor); partitions outside that half-open range must NOT be
        deleted, or the older aggregates would be silently destroyed and
        never rebuilt (``_plan_migration_chunks`` and
        ``_run_backfill_daily_range`` both hard-reject days > 90)."""
        # Mix of in-window and out-of-window dates. Anchor is
        # 2026-09-22T14:00Z, days=30 → window date range [2026-08-23,
        # 2026-09-22] (both bounds inclusive; anchor date IS included
        # per the F4 correctness fix — deleting only up to the day
        # before the anchor left the anchor date's pre-widening
        # partitions in place and the chunks that follow short-circuited
        # on HeadObject-skip, leaving up to 23 hours of the anchor day
        # silently NULL for document_class).
        dates = {
            "metering_hourly/": [
                "2025-11-01",  # ← 10+ months old, MUST NOT be purged
                "2026-06-15",  # ← 3 months old, MUST NOT be purged
                "2026-08-22",  # ← 1 day before window start, MUST NOT
                "2026-08-23",  # ← window start (inclusive) — purge
                "2026-09-10",  # ← inside window — purge
                "2026-09-22",  # ← ANCHOR DATE, MUST be purged (F4)
                "2026-09-25",  # ← after anchor (future) — MUST NOT
            ],
            "metering_daily/": [],
            "metering_docs_hourly/": [],
            "metering_docs_daily/": [],
        }
        purged: list = []
        with (
            patch.object(
                rollup,
                "_purge_s3_prefix",
                side_effect=lambda b, p: (purged.append(p), 5)[1],
            ),
            patch.object(
                rollup.s3_client,
                "get_paginator",
                return_value=self._mock_paginator_with_dates(dates),
            ),
        ):
            rollup.handler(
                {
                    "mode": "purge_rollup_prefixes",
                    "days": 30,
                    "anchor": "2026-09-22T14:00:00Z",
                },
                None,
            )
        # In-window partitions purged (start, mid, anchor).
        assert "metering_hourly/date=2026-08-23/" in purged
        assert "metering_hourly/date=2026-09-10/" in purged
        assert "metering_hourly/date=2026-09-22/" in purged
        # Older-than-window and future-of-anchor partitions preserved.
        assert "metering_hourly/date=2025-11-01/" not in purged
        assert "metering_hourly/date=2026-06-15/" not in purged
        assert "metering_hourly/date=2026-08-22/" not in purged
        assert "metering_hourly/date=2026-09-25/" not in purged

    def test_purge_ignores_non_date_common_prefixes(self, rollup):
        """The Glue crawler occasionally creates auxiliary metadata
        under a table prefix (symlinks, non-date sub-prefixes). Those
        MUST NOT be routed through the purge — only ``date=YYYY-MM-DD/``
        entries qualify. Regression pin."""

        # Inject a mix of date and non-date CommonPrefixes.
        def paginate(**kwargs):
            tp = kwargs["Prefix"]
            common = []
            if tp == "metering_hourly/":
                common = [
                    {"Prefix": "metering_hourly/date=2026-09-10/"},
                    {"Prefix": "metering_hourly/_symlink_format_manifest/"},
                    {"Prefix": "metering_hourly/some_other_junk/"},
                ]
            return iter([{"CommonPrefixes": common}])

        pag = MagicMock()
        pag.paginate.side_effect = paginate
        purged: list = []
        with (
            patch.object(
                rollup,
                "_purge_s3_prefix",
                side_effect=lambda b, p: (purged.append(p), 1)[1],
            ),
            patch.object(rollup.s3_client, "get_paginator", return_value=pag),
        ):
            rollup.handler(
                {
                    "mode": "purge_rollup_prefixes",
                    "days": 30,
                    "time": "2026-09-22T00:00:00Z",
                },
                None,
            )
        assert purged == ["metering_hourly/date=2026-09-10/"]

    def test_purge_task_does_not_touch_control_plane_prefixes(self, rollup):
        """`control_plane_hourly/` and `data_plane_lambda_hourly/` prefixes
        are OUT of scope — they're written by different rollup arms with
        different schemas and are not affected by the document_class
        widening. Regression pin."""
        # Track the Prefix argument passed to get_paginator's paginate
        # calls — that is what determines which tables are scanned.
        seen_prefixes: list = []

        def paginate(**kwargs):
            seen_prefixes.append(kwargs["Prefix"])
            return iter([{"CommonPrefixes": []}])

        pag = MagicMock()
        pag.paginate.side_effect = paginate
        with (
            patch.object(rollup, "_purge_s3_prefix", return_value=0),
            patch.object(rollup.s3_client, "get_paginator", return_value=pag),
        ):
            rollup.handler(
                {
                    "mode": "purge_rollup_prefixes",
                    "days": 30,
                    "time": "2026-09-22T00:00:00Z",
                },
                None,
            )
        assert "control_plane_hourly/" not in seen_prefixes
        assert "data_plane_lambda_hourly/" not in seen_prefixes

    def test_purge_rejects_out_of_range_days(self, rollup):
        for bad in (0, -1, 91, 365):
            with pytest.raises(ValueError, match="out of range"):
                rollup.handler(
                    {
                        "mode": "purge_rollup_prefixes",
                        "days": bad,
                        "time": "2026-09-22T00:00:00Z",
                    },
                    None,
                )


@pytest.mark.unit
class TestPlanMigrationChunks:
    """``mode: 'plan_migration_chunks'`` — returns the list of
    ``(start, end)`` time ranges the state machine's Map iterates.
    Each chunk covers ``chunk_hours`` of the retention window."""

    def test_plan_produces_expected_chunk_count(self, rollup):
        result = rollup.handler(
            {
                "mode": "plan_migration_chunks",
                "days": 30,
                "chunk_hours": 24,
                "time": "2026-09-22T00:00:00Z",
            },
            None,
        )
        # 30 days × 24 h / 24 h per chunk = 30 chunks.
        assert result["count"] == 30
        assert len(result["chunks"]) == 30

    def test_plan_chunks_cover_full_window_with_no_gaps(self, rollup):
        """The Map iterator's chunks must cover [now-days, now-hour]
        contiguously with no gaps and no overlaps."""
        result = rollup.handler(
            {
                "mode": "plan_migration_chunks",
                "days": 5,
                "chunk_hours": 24,
                "time": "2026-09-22T00:00:00Z",
            },
            None,
        )
        chunks = result["chunks"]
        # Each chunk's end == next chunk's start (contiguous).
        for prev, nxt in zip(chunks, chunks[1:]):
            assert prev["end"] == nxt["start"], (
                f"chunks must be contiguous; got prev.end={prev['end']!r} "
                f"nxt.start={nxt['start']!r}"
            )

    def test_plan_partial_last_chunk_when_chunk_size_doesnt_divide(self, rollup):
        """If ``days × 24 / chunk_hours`` is not integer, the LAST chunk
        must be shorter — not overflow past the anchor."""
        result = rollup.handler(
            {
                "mode": "plan_migration_chunks",
                "days": 1,  # 24 hours total
                "chunk_hours": 10,  # 3 chunks: 10 + 10 + 4
                "time": "2026-09-22T00:00:00Z",
            },
            None,
        )
        assert result["count"] == 3
        # Anchor is 2026-09-22T00:00:00Z, window is [now-1d, now] =
        # [2026-09-21T00, 2026-09-22T00]. Chunks (in order):
        assert result["chunks"][0]["start"].startswith("2026-09-21T00:00:00")
        assert result["chunks"][-1]["end"].startswith("2026-09-22T00:00:00")

    def test_plan_rejects_out_of_range_days(self, rollup):
        for bad in (0, -1, 91, 365):
            with pytest.raises(ValueError, match="out of range"):
                rollup.handler({"mode": "plan_migration_chunks", "days": bad}, None)

    def test_plan_rejects_out_of_range_chunk_hours(self, rollup):
        for bad in (0, -1, 169, 1000):
            with pytest.raises(ValueError, match="chunk_hours=.*out of range"):
                rollup.handler(
                    {
                        "mode": "plan_migration_chunks",
                        "days": 30,
                        "chunk_hours": bad,
                    },
                    None,
                )

    def test_plan_caps_total_chunks_at_720_by_scaling_chunk_hours(self, rollup):
        """Regression pin for the Step Functions 256 KB state-quota
        defect: at Days=90 with chunk_hours=1 the Map's accumulated
        ``$.chunk_results`` would exceed the SFN quota and the Catch
        would fire on ``States.DataLimitExceeded`` before
        ``CheckMigrationSuccess`` could aggregate. The plan now
        auto-scales ``chunk_hours`` upward so the total chunk count
        never exceeds 720 (the Days=30 default). For Days=90 that
        means chunk_hours effectively becomes 3."""
        result = rollup.handler(
            {
                "mode": "plan_migration_chunks",
                "days": 90,
                "chunk_hours": 1,  # would produce 2160 chunks without the cap
                "time": "2026-09-22T00:00:00Z",
            },
            None,
        )
        # Cap enforced.
        assert result["count"] <= 720
        # Retry blast radius grew from 1 h to at most 3 h per chunk.
        # No chunk should span more than the effective chunk_hours.
        for chunk in result["chunks"]:
            start = datetime.fromisoformat(chunk["start"])
            end = datetime.fromisoformat(chunk["end"])
            span_hours = (end - start).total_seconds() / 3600
            assert span_hours <= 3.0

    def test_plan_days_30_default_unchanged_by_cap(self, rollup):
        """Days=30 at chunk_hours=1 already produces exactly 720
        chunks — the cap fires at ``requested_chunk_count > 720``
        (strict), so this default path is unchanged."""
        result = rollup.handler(
            {
                "mode": "plan_migration_chunks",
                "days": 30,
                "chunk_hours": 1,
                "time": "2026-09-22T00:00:00Z",
            },
            None,
        )
        assert result["count"] == 720

    def test_plan_off_midnight_fire_covers_earliest_day_end_to_end(self, rollup):
        """Regression: off-midnight CustomResource fires must produce a
        plan whose earliest day is FULLY covered (24 hours in
        metering_hourly), so ``_run_backfill_daily_range``'s per-day
        aggregation for that day sums all 24 hours rather than the tail
        slice implied by the anchor's hour-of-day.

        Prior behaviour: ``start = end - timedelta(days=days)`` without
        top-of-day truncation gave a 14:35 UTC fire a start of
        ``(anchor.replace(minute=0)) - 30d`` = ``anchor_date - 30d
        14:00``, so ``metering_hourly`` for the earliest day had rows
        only for hours 14-23 (10 rows). ``_run_backfill_daily_range``
        then aggregated ``metering_daily`` for that day from those 10
        rows — the earliest daily row was short 14 hours of data.

        Fixed by truncating ``start`` to top-of-day. Every day in the
        planned range now has 24-hour coverage in ``metering_hourly``.
        """
        result = rollup.handler(
            {
                "mode": "plan_migration_chunks",
                "days": 30,
                "chunk_hours": 1,
                "time": "2026-09-22T14:35:00Z",  # off-midnight fire
            },
            None,
        )
        chunks = result["chunks"]
        assert chunks, "expected non-empty plan"
        # First chunk starts at top-of-day, not mid-hour.
        assert chunks[0]["start"] == "2026-08-23T00:00:00+00:00"
        # Last chunk ends at top-of-anchor-hour (still exclusive of the
        # current in-flight hour).
        assert chunks[-1]["end"] == "2026-09-22T14:00:00+00:00"
        # Total hours covered: 30 days × 24 + 14 (hours 00-13 of anchor day) = 734.
        assert result["count"] == 30 * 24 + 14


@pytest.mark.unit
class TestCheckHoursFailed:
    """``mode: 'check_hours_failed'`` — aggregates the Map state's
    chunk results. Returns all_hours_clean=True only if EVERY chunk
    reported hours_failed=0."""

    def test_all_clean_chunks_returns_all_hours_clean(self, rollup):
        chunk_results = [
            {
                "backfill": {
                    "hours_attempted": 24,
                    "hours_succeeded": 24,
                    "hours_failed": 0,
                    "hours_partial": 0,
                }
            }
            for _ in range(30)
        ]
        result = rollup.handler(
            {"mode": "check_hours_failed", "chunk_results": chunk_results},
            None,
        )
        assert result["all_hours_clean"] is True
        assert result["total_failed"] == 0
        assert result["total_succeeded"] == 24 * 30
        assert result["failing_chunks"] == []

    def test_one_failing_chunk_marks_not_clean(self, rollup):
        """Any chunk with hours_failed > 0 → all_hours_clean=False.
        Partial-hour failures (some rollup arms wrote, some didn't for
        one hour) do NOT block completion."""
        chunk_results = [
            {"backfill": {"hours_attempted": 24, "hours_failed": 0}},
            {
                "backfill": {
                    "hours_attempted": 24,
                    "hours_failed": 2,
                    "start": "2026-08-24T00:00:00Z",
                    "end": "2026-08-25T00:00:00Z",
                    "failures": [{"hour": "13"}, {"hour": "14"}],
                }
            },
            {"backfill": {"hours_attempted": 24, "hours_failed": 0}},
        ]
        result = rollup.handler(
            {"mode": "check_hours_failed", "chunk_results": chunk_results},
            None,
        )
        assert result["all_hours_clean"] is False
        assert result["total_failed"] == 2
        assert len(result["failing_chunks"]) == 1
        assert result["failing_chunks"][0]["hours_failed"] == 2

    def test_partial_hours_block_migration_completion(self, rollup):
        """2.1.2 fix: hours_partial > 0 (some rollup arms wrote, others
        didn't) MUST block WriteCompletedMarker. Before this fix the
        aggregator only inspected hours_failed, so 38 chunks reporting
        partial (all metering arms fell on the Athena Idempotent-
        parameters error while control_plane/data_plane arms cached-
        succeeded from a prior execution) would have written a
        completed-migration marker over an empty metering_hourly table.
        The migration IS the reconciler for these tables; a partial
        chunk maps directly to customer rows silently missing."""
        chunk_results = [
            {
                "backfill": {
                    "hours_attempted": 24,
                    "hours_succeeded": 20,
                    "hours_partial": 4,
                    "hours_failed": 0,
                }
            }
        ]
        result = rollup.handler(
            {"mode": "check_hours_failed", "chunk_results": chunk_results},
            None,
        )
        assert result["all_hours_clean"] is False
        assert result["total_partial"] == 4
        assert len(result["failing_chunks"]) == 1
        assert result["failing_chunks"][0]["hours_partial"] == 4

    def test_empty_chunk_results_reported_unclean(self, rollup):
        """Degenerate case — no chunks AND no daily result means the
        aggregator saw no work at all. The state machine contract
        should never reach this state (0-day window is rejected by
        _plan_migration_chunks) but if it does, the aggregator must
        report ``all_hours_clean=False`` so the state machine goes to
        MigrationHadFailures rather than writing a completed marker
        over an empty table set. Prior behaviour (returning True on
        zero work) would have short-circuited to WriteCompletedMarker
        without any rows populated."""
        result = rollup.handler(
            {"mode": "check_hours_failed", "chunk_results": []},
            None,
        )
        assert result["all_hours_clean"] is False
        assert result["total_attempted"] == 0

    def test_accepts_bare_payload_or_backfill_wrapper(self, rollup):
        """Depending on the Map state's ResultSelector, the chunk
        result could arrive as {backfill: {...}} or bare {...}. The
        aggregator must handle both."""
        bare = [{"hours_attempted": 5, "hours_failed": 1}]
        wrapped = [{"backfill": {"hours_attempted": 5, "hours_failed": 1}}]
        r1 = rollup.handler({"mode": "check_hours_failed", "chunk_results": bare}, None)
        r2 = rollup.handler(
            {"mode": "check_hours_failed", "chunk_results": wrapped}, None
        )
        assert r1["total_failed"] == 1
        assert r2["total_failed"] == 1

    def test_daily_result_included_in_aggregation(self, rollup):
        """State machine passes daily_result as a separate field
        (ASL has no ArrayConcat). Aggregator must combine both."""
        chunk_results = [
            {"backfill": {"hours_attempted": 24, "hours_failed": 0}} for _ in range(30)
        ]
        daily_result = {
            "hours_attempted": 30,
            "hours_succeeded": 30,
            "hours_failed": 0,
        }
        result = rollup.handler(
            {
                "mode": "check_hours_failed",
                "chunk_results": chunk_results,
                "daily_result": daily_result,
            },
            None,
        )
        assert result["all_hours_clean"] is True
        # 30 chunk × 24 hours attempted + 30 daily attempted
        assert result["total_attempted"] == 24 * 30 + 30

    def test_daily_failure_blocks_completion(self, rollup):
        """If daily has any failed days, migration is not clean → marker
        stays in_progress → operator can restart to resume."""
        chunk_results = [
            {"backfill": {"hours_attempted": 24, "hours_failed": 0}} for _ in range(30)
        ]
        daily_result = {
            "hours_attempted": 30,
            "hours_failed": 3,
        }
        result = rollup.handler(
            {
                "mode": "check_hours_failed",
                "chunk_results": chunk_results,
                "daily_result": daily_result,
            },
            None,
        )
        assert result["all_hours_clean"] is False
        assert result["total_failed"] == 3


@pytest.mark.unit
class TestBackfillDailyRange:
    """``mode: backfill_daily_range`` iterates each day in the retention
    window and invokes ``_run_daily`` per day. Fills metering_daily and
    metering_docs_daily during migration — without this, those tables
    stay empty for 30 days waiting for scheduled 00:15 UTC runs."""

    def test_iterates_each_day_in_range(self, rollup):
        called_anchors: list = []

        def _fake_run_daily(anchor):
            called_anchors.append(anchor)
            return {
                "metering_daily": {"skipped": False},
                "metering_docs_daily": {"skipped": False},
            }

        with patch.object(rollup, "_run_daily", side_effect=_fake_run_daily):
            result = rollup.handler(
                {
                    "mode": "backfill_daily_range",
                    "days": 3,
                    "time": "2026-09-22T00:00:00Z",
                },
                None,
            )
        # 3 days → 3 _run_daily invocations.
        assert len(called_anchors) == 3
        assert result["hours_attempted"] == 3
        assert result["hours_succeeded"] == 3
        assert result["hours_failed"] == 0

    def test_day_error_recorded_not_aborted(self, rollup):
        """One failing day should be recorded as hours_failed, not
        block subsequent days."""

        def _fake_run_daily(anchor):
            if anchor.day == 21:
                raise RuntimeError("simulated Athena error")
            return {
                "metering_daily": {"skipped": False},
                "metering_docs_daily": {"skipped": False},
            }

        with patch.object(rollup, "_run_daily", side_effect=_fake_run_daily):
            result = rollup.handler(
                {
                    "mode": "backfill_daily_range",
                    "days": 3,
                    "time": "2026-09-22T00:00:00Z",
                },
                None,
            )
        assert result["hours_attempted"] == 3
        assert result["hours_failed"] == 1
        assert result["hours_succeeded"] == 2
        assert len(result["failures"]) == 1

    # ``test_partial_day_counted_as_partial`` was removed with the
    # ``elif md_ok or mdd_ok`` branch in ``_run_backfill_daily_range``
    # — the branch was unreachable in production (``_run_daily`` raises
    # on any sub-INSERT failure, so it never returns a shape with an
    # ``error`` key) and the test only passed by mocking a shape the
    # code doesn't produce. Real per-table failures land in the
    # ``except`` branch below via ``_run_daily``'s raise and are
    # covered by ``test_daily_range_days_that_raise_count_as_failed``.

    def test_rejects_out_of_range_days(self, rollup):
        for bad in (0, -1, 91, 365):
            with pytest.raises(ValueError, match="out of range"):
                rollup.handler({"mode": "backfill_daily_range", "days": bad}, None)


@pytest.mark.unit
class TestPurgeS3PrefixHelper:
    """``_purge_s3_prefix`` — used by ``purge_rollup_prefixes`` mode
    and (previously) by ``_run_backfill_migrate``. Batches S3
    DeleteObjects at 1000 keys per call (the AWS hard cap)."""

    def test_purge_batches_deletes_over_1000(self, rollup):
        """S3 DeleteObjects caps at 1000 keys per call. A prefix with
        2500 objects must issue 3 batched deletes (1000, 1000, 500)."""
        big_page = {
            "Contents": [{"Key": f"metering_hourly/f{i}.parquet"} for i in range(2500)]
        }
        with patch.object(rollup, "s3_client", MagicMock()) as mock_s3:
            mock_s3.get_paginator.return_value.paginate.return_value = [big_page]
            # Return an explicit dict with no Errors key so
            # ``_purge_s3_prefix``'s response.Errors check treats each
            # batch as fully successful. Without this, MagicMock's
            # default ``.get("Errors")`` returns another MagicMock
            # (truthy), which would trip the RuntimeError guard added
            # for the DeleteObjects partial-failure surfacing.
            mock_s3.delete_objects.return_value = {}
            deleted = rollup._purge_s3_prefix("test-bucket", "metering_hourly/")
        assert deleted == 2500
        assert mock_s3.delete_objects.call_count == 3
        batch_sizes = [
            len(call.kwargs["Delete"]["Objects"])
            for call in mock_s3.delete_objects.call_args_list
        ]
        assert batch_sizes == [1000, 1000, 500]

    def test_purge_raises_when_delete_objects_reports_errors(self, rollup):
        """S3 ``DeleteObjects`` with ``Quiet=True`` still returns any
        ``Errors``; a silent partial-failure would leave old-schema
        parquet in place and cause ``_partition_already_written`` to
        skip the widening rewrite. ``_purge_s3_prefix`` must surface
        those failures so SFN's InitialPurge Retry re-fires (idempotent
        on the survivors)."""
        page = {"Contents": [{"Key": "metering_hourly/a.parquet"}]}
        with patch.object(rollup, "s3_client", MagicMock()) as mock_s3:
            mock_s3.get_paginator.return_value.paginate.return_value = [page]
            mock_s3.delete_objects.return_value = {
                "Errors": [
                    {
                        "Key": "metering_hourly/a.parquet",
                        "Code": "AccessDenied",
                        "Message": "denied",
                    }
                ]
            }
            with pytest.raises(RuntimeError, match="DeleteObjects reported"):
                rollup._purge_s3_prefix("test-bucket", "metering_hourly/")

    def test_purge_requires_bucket_and_prefix(self, rollup):
        with pytest.raises(ValueError, match="requires bucket and prefix"):
            rollup._purge_s3_prefix("", "metering_hourly/")
        with pytest.raises(ValueError, match="requires bucket and prefix"):
            rollup._purge_s3_prefix("test-bucket", "")

    def test_migrate_handler_rejects_unknown_mode(self, rollup):
        """Ensure new modes don't silently swallow typos."""
        with pytest.raises(ValueError, match="Unknown rollup mode"):
            rollup.handler({"mode": "planmigrationchunks"}, None)  # typo


@pytest.mark.unit
class TestMarkerVersionComparison:
    """The SSM migration marker now carries a ``version=<x>`` segment,
    and ``_check_marker_state`` compares BOTH ``days`` AND ``version``.
    Without this, a future schema-widening release that bumps
    MigrationVersion but keeps Days=30 would short-circuit against a
    completed marker from the prior version — the exact silent-no-op
    bug this fix prevents."""

    def test_completed_marker_same_version_short_circuits(self, rollup):
        """Matching days AND version → should_short_circuit=True."""
        with patch.object(rollup, "boto3") as mock_boto3:
            mock_ssm = MagicMock()
            mock_boto3.client.return_value = mock_ssm
            mock_ssm.get_parameter.return_value = {
                "Parameter": {
                    "Value": "days=30;version=v1;state=completed;completed_at=2026-09-22T00:00:00Z"
                }
            }
            result = rollup._check_marker_state(30, version="v1")
        assert result["should_short_circuit"] is True
        assert result["should_skip_purge"] is False
        assert result["state"] == "completed"
        assert result["version"] == "v1"

    def test_completed_marker_different_version_full_flow(self, rollup):
        """Days match but version differs → must NOT short-circuit — this
        is the case where the next schema-widening release ships and needs
        a fresh migration despite an existing completed marker."""
        with patch.object(rollup, "boto3") as mock_boto3:
            mock_ssm = MagicMock()
            mock_boto3.client.return_value = mock_ssm
            mock_ssm.get_parameter.return_value = {
                "Parameter": {
                    "Value": "days=30;version=v1;state=completed;completed_at=2026-09-22T00:00:00Z"
                }
            }
            result = rollup._check_marker_state(30, version="v2")
        assert result["should_short_circuit"] is False
        assert result["should_skip_purge"] is False

    def test_in_progress_marker_same_version_skips_purge(self, rollup):
        """Matching days AND version + state=in_progress → skip purge
        (resume mid-migration retry semantics)."""
        with patch.object(rollup, "boto3") as mock_boto3:
            mock_ssm = MagicMock()
            mock_boto3.client.return_value = mock_ssm
            mock_ssm.get_parameter.return_value = {
                "Parameter": {
                    "Value": "days=30;version=v1;state=in_progress;started_at=2026-09-22T00:00:00Z"
                }
            }
            result = rollup._check_marker_state(30, version="v1")
        assert result["should_short_circuit"] is False
        assert result["should_skip_purge"] is True

    def test_in_progress_marker_different_version_full_flow(self, rollup):
        """A stuck in_progress marker from a prior version MUST NOT resume
        — its purge state is irrelevant to a different-version migration."""
        with patch.object(rollup, "boto3") as mock_boto3:
            mock_ssm = MagicMock()
            mock_boto3.client.return_value = mock_ssm
            mock_ssm.get_parameter.return_value = {
                "Parameter": {
                    "Value": "days=30;version=v1;state=in_progress;started_at=2026-09-22T00:00:00Z"
                }
            }
            result = rollup._check_marker_state(30, version="v2")
        assert result["should_short_circuit"] is False
        assert result["should_skip_purge"] is False

    def test_legacy_marker_without_version_full_flow(self, rollup):
        """A marker written before version support (no ``version=`` segment)
        is treated as MISMATCH — routes to full flow. Silent-accept was
        rejected because it would reintroduce the original bug on the
        NEXT schema change."""
        with patch.object(rollup, "boto3") as mock_boto3:
            mock_ssm = MagicMock()
            mock_boto3.client.return_value = mock_ssm
            mock_ssm.get_parameter.return_value = {
                "Parameter": {
                    "Value": "days=30;state=completed;completed_at=2026-09-22T00:00:00Z"
                }
            }
            result = rollup._check_marker_state(30, version="v1")
        assert result["should_short_circuit"] is False
        assert result["state"] == "unrecognised"

    def test_version_none_ignores_version_axis(self, rollup):
        """When the caller doesn't pass a version (direct SFN invocations
        with pre-versioning input shape), fall back to days-only
        comparison — preserves the original contract."""
        with patch.object(rollup, "boto3") as mock_boto3:
            mock_ssm = MagicMock()
            mock_boto3.client.return_value = mock_ssm
            mock_ssm.get_parameter.return_value = {
                "Parameter": {
                    "Value": "days=30;state=completed;completed_at=2026-09-22T00:00:00Z"
                }
            }
            result = rollup._check_marker_state(30, version=None)
        assert result["should_short_circuit"] is True

    def test_write_marker_includes_version_segment(self, rollup):
        """``_write_marker(state='completed', days=30, version='v1')``
        must produce a payload whose ``_check_marker_state`` round-trips."""
        with patch.object(rollup, "boto3") as mock_boto3:
            mock_ssm = MagicMock()
            mock_boto3.client.return_value = mock_ssm
            rollup._write_marker("completed", 30, version="v1")
            call_kwargs = mock_ssm.put_parameter.call_args.kwargs
            value = call_kwargs["Value"]
        assert "days=30" in value
        assert "version=v1" in value
        assert "state=completed" in value

    def test_write_marker_no_version_omits_segment(self, rollup):
        """Backward-compat: when version isn't supplied, no ``version=``
        segment is emitted (preserves the pre-versioning payload shape)."""
        with patch.object(rollup, "boto3") as mock_boto3:
            mock_ssm = MagicMock()
            mock_boto3.client.return_value = mock_ssm
            rollup._write_marker("completed", 30, version=None)
            value = mock_ssm.put_parameter.call_args.kwargs["Value"]
        assert "version=" not in value
        assert "days=30" in value
        assert "state=completed" in value


@pytest.mark.unit
class TestBackfillArmsFilter:
    """2.1.5 fix: ``_run_backfill(arms=...)`` restricts which per-hour
    rollup arms fire. The migration state machine passes
    ``arms=["metering_hourly", "metering_docs_hourly"]`` because those
    are the ONLY two rollup tables whose schema the widening deploy
    changed; running the other two during migration was scope creep
    that (a) doubled per-chunk time and (b) surfaced empty-CW-hour
    partial failures that blocked WriteCompletedMarker."""

    def test_arms_none_runs_all_four(self, rollup):
        """Backward-compat: the reconciler calls without ``arms`` and
        must still get all four arms fired (its contract)."""
        with (
            patch.object(rollup, "_rollup_metering_hourly") as mh,
            patch.object(rollup, "_rollup_metering_docs_hourly") as mdh,
            patch.object(rollup, "_rollup_control_plane_hourly") as cph,
            patch.object(rollup, "_rollup_data_plane_lambda_hourly") as dph,
        ):
            r = rollup._run_backfill(
                "2026-08-23T14:00:00+00:00", "2026-08-23T15:00:00+00:00"
            )
        assert mh.call_count == 1
        assert mdh.call_count == 1
        assert cph.call_count == 1
        assert dph.call_count == 1
        assert set(r["arms"]) == {
            "metering_hourly",
            "metering_docs_hourly",
            "control_plane_hourly",
            "data_plane_lambda_hourly",
        }

    def test_arms_subset_runs_only_listed(self, rollup):
        """Migration's arms=[metering_hourly, metering_docs_hourly]
        must skip the two non-metering arms entirely — not even called."""
        with (
            patch.object(rollup, "_rollup_metering_hourly") as mh,
            patch.object(rollup, "_rollup_metering_docs_hourly") as mdh,
            patch.object(rollup, "_rollup_control_plane_hourly") as cph,
            patch.object(rollup, "_rollup_data_plane_lambda_hourly") as dph,
        ):
            r = rollup._run_backfill(
                "2026-08-23T14:00:00+00:00",
                "2026-08-23T16:00:00+00:00",  # 2 hours
                arms=["metering_hourly", "metering_docs_hourly"],
            )
        assert mh.call_count == 2
        assert mdh.call_count == 2
        assert cph.call_count == 0
        assert dph.call_count == 0
        assert r["arms"] == ["metering_hourly", "metering_docs_hourly"]
        assert r["hours_succeeded"] == 2
        assert r["hours_partial"] == 0
        assert r["hours_failed"] == 0

    def test_arms_unknown_label_rejected(self, rollup):
        """A typo in the ``arms`` list should be rejected loudly — a
        silent skip would produce chunks that report 'succeeded' without
        actually writing the intended tables."""
        with pytest.raises(ValueError, match="unknown labels"):
            rollup._run_backfill(
                "2026-08-23T14:00:00+00:00",
                "2026-08-23T15:00:00+00:00",
                arms=["metering_hourly", "metrring_docs_hourly"],  # typo
            )

    def test_handler_rejects_non_list_arms(self, rollup):
        """Payload validation — arms must be a list, not a scalar."""
        with pytest.raises(ValueError, match="'arms' must be a list"):
            rollup.handler(
                {
                    "mode": "backfill",
                    "start": "2026-08-23T14:00:00+00:00",
                    "end": "2026-08-23T15:00:00+00:00",
                    "arms": "metering_hourly",  # should be a list
                },
                None,
            )


@pytest.mark.unit
class TestBuildDocClassCteDateFilter:
    """2.1.4 fix: ``_build_doc_class_cte(target_date=...)`` MUST inject a
    ``WHERE date BETWEEN <D-1> AND <D+1>`` on every UNION arm so Athena
    partition-prunes the ``document_sections_*`` scans.

    Without this, one hourly rollup INSERT fanned out 20 tables × 30-day
    partitions = 600 concurrent S3 GETs, and 720 migration chunks stacked
    against S3's per-prefix 5500 GET/s cap → HIVE_S3_THROTTLING on every
    chunk (2026-09-22 live incident on idp-dev-qs1)."""

    def test_target_date_injects_partition_filter(self, rollup):
        """CTE with target_date must include a partition-pruning WHERE."""
        rollup._document_sections_tables_cache = [
            "document_sections_invoice",
            "document_sections_w2",
        ]
        cte = rollup._build_doc_class_cte(target_date="2026-08-23")
        # Both UNION arms must carry the filter, with the ±1 day slop.
        assert cte.count("WHERE date BETWEEN '2026-08-22' AND '2026-08-24'") == 2
        assert '"document_sections_invoice"' in cte
        assert '"document_sections_w2"' in cte

    def test_no_target_date_omits_filter(self, rollup):
        """Backward-compat: calling without target_date leaves the CTE
        unfiltered (matches pre-2.1.4 behavior for any callers that don't
        yet pass target_date)."""
        rollup._document_sections_tables_cache = ["document_sections_invoice"]
        cte = rollup._build_doc_class_cte()
        assert "WHERE date BETWEEN" not in cte
        # The inner ``WHERE doc_type IS NOT NULL`` on the outer SELECT stays.
        assert "WHERE doc_type IS NOT NULL" in cte

    def test_date_slop_covers_month_boundary(self, rollup):
        """Date arithmetic must handle month/year boundaries — a naive
        string bump would break at the end of the month."""
        rollup._document_sections_tables_cache = ["document_sections_invoice"]
        cte = rollup._build_doc_class_cte(target_date="2026-08-31")
        assert "WHERE date BETWEEN '2026-08-30' AND '2026-09-01'" in cte

    def test_no_tables_returns_empty_cte(self, rollup):
        """Zero doc_sections tables (fresh stack) — CTE yields no rows;
        outer LEFT JOIN produces NULL → COALESCE falls through to
        ``'unknown'``. Empty-CTE behavior must be preserved when
        target_date is provided too (defensive)."""
        rollup._document_sections_tables_cache = []
        cte = rollup._build_doc_class_cte(target_date="2026-08-23")
        assert "WHERE 1 = 0" in cte


@pytest.mark.unit
class TestReconcileMode:
    """``mode: 'reconcile'`` re-runs the four per-doc hourly rollups over
    the trailing 24 h. Idempotent — already-written partitions are no-ops.
    Fires at :35 of each hour on a separate EventBridge rule so it can
    fill in gaps left by a missed :05 hourly.
    """

    def test_reconcile_dispatches_to_run_reconcile(self, rollup):
        with patch.object(
            rollup,
            "_run_reconcile",
            return_value={"mode": "backfill", "hours_attempted": 24},
        ) as recon:
            result = rollup.handler(
                {"mode": "reconcile", "time": "2026-09-21T12:35:00Z"}, None
            )
        recon.assert_called_once()
        # Anchor passed to _run_reconcile is the trigger time.
        (anchor_arg,), _ = recon.call_args
        assert anchor_arg.isoformat() == "2026-09-21T12:35:00+00:00"
        assert result["hours_attempted"] == 24

    def test_reconcile_scans_trailing_24_hours(self, rollup):
        """Bounds: end = trigger truncated to top of hour; start = end - 24 h.
        This ensures the reconciler never chases the CURRENT hour (still
        in flight) and covers a full day of possibly-missed partitions."""
        captured_bounds = []

        def _fake_backfill(start_raw, end_raw):
            captured_bounds.append((start_raw, end_raw))
            return {"hours_attempted": 24, "hours_succeeded": 24}

        with (
            patch.object(rollup, "_run_backfill", side_effect=_fake_backfill),
            # The daily self-heal arm, stubbed because this test is about the
            # hourly bounds. Unstubbed it reaches a real Athena poll — see
            # ``test_reconcile_delegates_the_hourly_range_unwrapped`` below.
            patch.object(rollup, "_run_daily", return_value={"mode": "daily"}),
        ):
            # Trigger at 12:35 UTC → end should truncate to 12:00,
            # start should be 24 h earlier at 12:00 of the prior day.
            anchor = datetime(2026, 9, 21, 12, 35, 0, tzinfo=timezone.utc)
            rollup._run_reconcile(anchor)
        assert captured_bounds == [
            ("2026-09-20T12:00:00+00:00", "2026-09-21T12:00:00+00:00")
        ]

    def test_reconcile_delegates_the_hourly_range_unwrapped(self, rollup):
        """The hourly half of the reconciler is a straight delegation to
        ``_run_backfill``: same idempotency, same failure handling, same
        result shape, returned without wrapping. Changes to backfill
        semantics therefore apply to the reconciler automatically.

        The reconciler as a whole is **not** just that delegation — it
        also attempts a daily self-heal for the previous full UTC day
        (``_run_daily``), whose result it files under ``"daily"``. That
        second arm is this test's other half, and the two tests below
        cover its failure isolation and its anchor.

        Both arms are stubbed here, and the daily one has to be: left
        real, ``_run_daily`` → ``_require_hourly_matches_raw_metering``
        → ``_run_athena`` → ``_wait_for_athena`` polls a mocked Athena
        client that never reports a terminal state, so the call sat in
        ``time.sleep`` for the poll's full 300 s default and then raised
        ``TimeoutError`` — which ``_run_reconcile`` catches, so the test
        passed and reported nothing while costing five minutes of wall
        clock. Two tests in this class were in that state (#1380). The
        sleep budget in ``tests/conftest.py`` is what now fails a unit
        test that reaches a real poll ladder instead of waiting it out.
        """
        with (
            patch.object(
                rollup,
                "_run_backfill",
                return_value={
                    "mode": "backfill",
                    "hours_attempted": 24,
                    "hours_succeeded": 24,
                },
            ) as bf,
            patch.object(
                rollup,
                "_run_daily",
                return_value={"mode": "daily", "target_date": "2026-09-20"},
            ) as daily,
        ):
            anchor = datetime(2026, 9, 21, 12, 35, 0, tzinfo=timezone.utc)
            result = rollup._run_reconcile(anchor)
        bf.assert_called_once()
        # Reconciler returns whatever backfill returned — no wrapping.
        assert result["mode"] == "backfill"
        assert result["hours_attempted"] == 24
        assert result["hours_succeeded"] == 24
        # ... plus the daily self-heal's own result, under its own key, and
        # anchored on the reconcile trigger rather than on wall-clock now.
        daily.assert_called_once_with(anchor)
        assert result["daily"] == {"mode": "daily", "target_date": "2026-09-20"}
        assert "daily_error" not in result

    def test_reconcile_isolates_a_failing_daily_self_heal(self, rollup):
        """A daily-only failure must not propagate into the hourly result.

        The daily arm's own docstring is explicit that it is isolated:
        the completeness guard raises when the hourly cron itself failed
        for that day, and the hourly reconcile above is unaffected by
        that. So the failure is recorded as ``daily_error`` and the
        backfill result is returned intact — the reconciler does not
        raise, because raising would send the whole :35 fire to the DLQ
        over an arm that the next fire retries anyway.
        """
        with (
            patch.object(
                rollup,
                "_run_backfill",
                return_value={
                    "mode": "backfill",
                    "hours_attempted": 24,
                    "hours_succeeded": 23,
                },
            ),
            patch.object(
                rollup,
                "_run_daily",
                side_effect=RuntimeError("metering_hourly is missing hours ['07']"),
            ),
        ):
            anchor = datetime(2026, 9, 21, 12, 35, 0, tzinfo=timezone.utc)
            result = rollup._run_reconcile(anchor)
        # Hourly result survives intact.
        assert result["hours_attempted"] == 24
        assert result["hours_succeeded"] == 23
        # The daily failure is reported, not swallowed silently...
        assert "missing hours" in result["daily_error"]
        # ... and no partial daily result is filed alongside it.
        assert "daily" not in result


@pytest.mark.unit
class TestDocumentClassInRollupSQL:
    """Grain-widening pins: every rollup INSERT must include the
    ``document_class`` column and GROUP BY it, with a
    ``COALESCE(m.document_class, dc.document_class, 'unknown')`` that
    falls back through the document_sections_* JOIN to a sentinel.

    The four rollup SQLs sit in four separate functions and the same
    column order is asserted positionally against the Glue table's
    column list — the invariant is worth pinning per-table so a future
    refactor that reorders one column in one INSERT fails here.
    """

    def _capture_sql(self, rollup, fn_name, *args, **kwargs):
        captured = []
        with (
            patch.object(rollup, "_partition_already_written", return_value=False),
            patch.object(
                rollup,
                "_run_athena",
                side_effect=lambda sql, **_kw: captured.append(sql) or "qid-x",
            ),
            patch.object(rollup, "_partition_produced_rows", return_value=True),
        ):
            getattr(rollup, fn_name)(*args, **kwargs)
        assert captured, f"{fn_name} did not submit an Athena query"
        return captured[0]

    def test_metering_hourly_insert_names_document_class_in_column_list(self, rollup):
        sql = self._capture_sql(rollup, "_rollup_metering_hourly", "2026-09-22", "13")
        assert "document_class" in sql, (
            "metering_hourly INSERT must include the document_class "
            "column — the four rollup tables were widened to (config_version, "
            "document_class, service_api, unit) in this MR."
        )
        # The COALESCE fallback is what makes historical NULLs still
        # produce a resolved class via the document_sections_* JOIN.
        assert "COALESCE(m.document_class" in sql, (
            "metering_hourly must use COALESCE(m.document_class, "
            "dc.document_class, 'unknown') so a NULL from pre-widening "
            "raw metering rows resolves via the doc_class CTE fallback."
        )

    def _assert_group_by_covers_document_class(self, sql, group_by_position: int):
        """The SQL uses positional GROUP BY (``GROUP BY 1, 2, 3, ...``)
        rather than column names, so the check is: is
        ``document_class`` at the expected position in the SELECT list
        AND is that position present in the GROUP BY?
        """
        import re

        # Find the position of the ``document_class`` column in the
        # OUTER SELECT list. The hourly / docs_hourly INSERT wraps its
        # SELECT in ``WITH doc_class AS (SELECT ...)``, so a naive
        # ``SELECT ... FROM`` regex matches the CTE's inner SELECT and
        # the outer FROM together. Strip the WITH clause by walking
        # paren depth up to the CTE's closing ``)`` at depth 0, then
        # match the outer SELECT in what remains.
        outer_sql = sql
        with_match = re.search(r"\bWITH\b\s+\w+\s+AS\s+\(", sql, re.IGNORECASE)
        if with_match:
            depth = 1
            i = with_match.end()
            while i < len(sql) and depth > 0:
                if sql[i] == "(":
                    depth += 1
                elif sql[i] == ")":
                    depth -= 1
                i += 1
            outer_sql = sql[i:]
        select_block = re.search(
            r"SELECT\s+(.*?)\s+FROM\b",
            outer_sql,
            re.IGNORECASE | re.DOTALL,
        )
        assert select_block, (
            f"outer SELECT ... FROM not found in SQL (after stripping WITH):\n{outer_sql}"
        )
        # Split on comma at outer paren depth — the aggregates are simple
        # enough here that a naive split is safe.
        depth = 0
        items = [""]
        for ch in select_block.group(1):
            if ch == "(":
                depth += 1
                items[-1] += ch
            elif ch == ")":
                depth -= 1
                items[-1] += ch
            elif ch == "," and depth == 0:
                items.append("")
            else:
                items[-1] += ch
        # Match either ``... AS document_class`` (metering_hourly /
        # metering_docs_hourly INSERT from raw metering) or bare
        # ``document_class`` (metering_daily / metering_docs_daily
        # INSERT from an already-widened hourly rollup — the column
        # already carries the right name).
        positions = [
            i + 1
            for i, item in enumerate(items)
            if re.search(
                r"(?:\bAS\s+document_class\b|(?<!\.)\bdocument_class\b\s*$)",
                item.strip(),
                re.IGNORECASE,
            )
        ]
        assert positions, (
            f"document_class column not found in SELECT list — SQL:\n{sql}"
        )
        assert positions[0] == group_by_position, (
            f"document_class expected at SELECT position "
            f"{group_by_position}, got {positions[0]}"
        )
        # Now confirm the GROUP BY covers that position.
        group_match = re.search(
            r"GROUP\s+BY\s+(.*?)(?:$|\bORDER\b|\bLIMIT\b|\bHAVING\b|;)",
            sql,
            re.IGNORECASE | re.DOTALL,
        )
        assert group_match, f"GROUP BY not found in SQL:\n{sql}"
        group_by = group_match.group(1)
        grouped_positions = {int(n) for n in re.findall(r"\b\d+\b", group_by)}
        assert group_by_position in grouped_positions, (
            f"GROUP BY {group_by} does not cover document_class position "
            f"{group_by_position}. Without it, every class folds into "
            f"one row per (config_version, service_api, unit) and hides "
            f"the grain the widening is designed to expose."
        )

    def test_metering_hourly_group_by_widens_to_include_document_class(self, rollup):
        sql = self._capture_sql(rollup, "_rollup_metering_hourly", "2026-09-22", "13")
        # SELECT list: hour_ts(1), config_version(2), document_class(3),
        # service_api(4), unit(5), SUM(...)(6), SUM(...)(7), ...
        self._assert_group_by_covers_document_class(sql, group_by_position=3)

    def test_metering_docs_hourly_insert_names_document_class(self, rollup):
        sql = self._capture_sql(
            rollup, "_rollup_metering_docs_hourly", "2026-09-22", "13"
        )
        assert "document_class" in sql
        assert "COALESCE(m.document_class" in sql, (
            "metering_docs_hourly must use the same fallback COALESCE — "
            "otherwise per-class doc counts on historical rows would "
            "route to the null bucket."
        )
        # SELECT list: hour_ts(1), config_version(2), document_class(3),
        # then aggregate columns.
        self._assert_group_by_covers_document_class(sql, group_by_position=3)

    def test_metering_daily_insert_names_document_class(self, rollup):
        with (
            patch.object(rollup, "_partition_already_written", return_value=False),
            patch.object(
                rollup, "_require_hourly_matches_raw_metering", return_value=None
            ),
            patch.object(rollup, "_partition_produced_rows", return_value=True),
        ):
            captured = []
            with patch.object(
                rollup,
                "_run_athena",
                side_effect=lambda sql, **_kw: captured.append(sql) or "qid-x",
            ):
                rollup._run_daily(datetime(2026, 9, 22, 0, 15, 0, tzinfo=timezone.utc))
            # _run_daily submits TWO INSERTs — metering_daily first,
            # metering_docs_daily second. Both must carry document_class.
            assert len(captured) >= 2, (
                "_run_daily must submit both metering_daily and "
                "metering_docs_daily INSERTs"
            )
            for sql in captured[:2]:
                assert "document_class" in sql, (
                    "daily rollup INSERT missing document_class column — "
                    "the widened grain must propagate from hourly to daily."
                )
                # metering_daily / metering_docs_daily SELECT lists both
                # have document_class at position 3 (after day + config_version).
                self._assert_group_by_covers_document_class(sql, group_by_position=3)


@pytest.mark.unit
class TestEmptyPartitionSentinel:
    """F11 pin: the sentinel + TTL machinery that stops the reconciler
    from re-attempting 0-row partitions.

    These behaviours had no direct coverage — the reviewer flagged them
    as ``_partition_marked_empty`` / ``_mark_partition_empty`` /
    ``_partition_produced_rows`` / ``_EMPTY_SENTINEL_TTL_SECONDS``. Each
    is a small S3 call, but each is load-bearing for the "stop looping
    on empty" invariant.
    """

    def test_ttl_is_less_than_reconciler_scan_window(self, rollup):
        # The sentinel TTL must be < the reconciler's 24 h trailing
        # scope, so every empty hour gets at least one re-check pass
        # while it is still in scope. See the F3 note in the block
        # comment above _EMPTY_SENTINEL_TTL_SECONDS.
        assert rollup._EMPTY_SENTINEL_TTL_SECONDS < 24 * 3600, (
            "empty-partition sentinel TTL must be strictly less than "
            "the reconciler's 24 h window or expired hours fall out of "
            "scope before they can be re-probed"
        )

    def test_partition_marked_empty_returns_false_when_head_object_404(self, rollup):
        # ClientError with a 404-family code → sentinel absent → False.
        from botocore.exceptions import ClientError

        rollup.s3_client = MagicMock()
        rollup.s3_client.head_object.side_effect = ClientError(
            {"Error": {"Code": "404"}}, "HeadObject"
        )
        assert (
            rollup._partition_marked_empty("metering_hourly", "2026-09-22", "13")
            is False
        )

    def test_partition_marked_empty_returns_true_within_ttl(self, rollup):
        # LastModified 1 h ago (well inside the 12 h TTL) → sentinel is
        # fresh → True.
        rollup.s3_client = MagicMock()
        rollup.s3_client.head_object.return_value = {
            "LastModified": datetime.now(timezone.utc) - timedelta(hours=1)
        }
        assert (
            rollup._partition_marked_empty("metering_hourly", "2026-09-22", "13")
            is True
        )

    def test_partition_marked_empty_returns_false_past_ttl(self, rollup):
        # LastModified 13 h ago (past the 12 h TTL) → treat as expired
        # → False, so the reconciler re-checks for late data.
        rollup.s3_client = MagicMock()
        rollup.s3_client.head_object.return_value = {
            "LastModified": datetime.now(timezone.utc) - timedelta(hours=13)
        }
        assert (
            rollup._partition_marked_empty("metering_hourly", "2026-09-22", "13")
            is False
        )

    def test_mark_partition_empty_writes_zero_byte_sentinel(self, rollup):
        rollup.s3_client = MagicMock()
        rollup._mark_partition_empty("metering_hourly", "2026-09-22", "13")
        rollup.s3_client.put_object.assert_called_once()
        kwargs = rollup.s3_client.put_object.call_args.kwargs
        assert kwargs["Key"].endswith("metering_hourly/date=2026-09-22/hour=13/_empty")
        assert kwargs["Body"] == b""

    def test_mark_partition_empty_daily_variant_omits_hour_segment(self, rollup):
        rollup.s3_client = MagicMock()
        rollup._mark_partition_empty("metering_daily", "2026-09-22")
        kwargs = rollup.s3_client.put_object.call_args.kwargs
        assert kwargs["Key"].endswith("metering_daily/date=2026-09-22/_empty")

    def test_partition_produced_rows_returns_false_on_sentinel_only(self, rollup):
        # Only the ``_empty`` sentinel present → no data parquet → False.
        rollup.s3_client = MagicMock()
        rollup.s3_client.list_objects_v2.return_value = {
            "Contents": [{"Key": "metering_hourly/date=2026-09-22/hour=13/_empty"}]
        }
        assert (
            rollup._partition_produced_rows("metering_hourly", "2026-09-22", "13")
            is False
        )

    def test_partition_produced_rows_returns_true_when_parquet_present(self, rollup):
        rollup.s3_client = MagicMock()
        rollup.s3_client.list_objects_v2.return_value = {
            "Contents": [
                {"Key": "metering_hourly/date=2026-09-22/hour=13/abcd-1234.parquet"}
            ]
        }
        assert (
            rollup._partition_produced_rows("metering_hourly", "2026-09-22", "13")
            is True
        )


@pytest.mark.unit
class TestMigrationNonceFolding:
    """F11 pin: ``_MIGRATION_NONCE`` folded into ``_idempotency_key`` so
    a post-purge re-INSERT generates a fresh Athena ClientRequestToken.

    Two full-flow migration executions inside Athena's 24 h dedup
    window would otherwise both hash the same (table, date, hour) →
    the second execution reuses the first's cached SUCCEEDED
    QueryExecutionId → no parquet lands. The nonce is what breaks that
    tie.
    """

    def test_idempotency_key_stable_when_no_nonce(self, rollup):
        rollup._MIGRATION_NONCE = None
        k1 = rollup._idempotency_key("metering_hourly", "2026-09-22", "13")
        k2 = rollup._idempotency_key("metering_hourly", "2026-09-22", "13")
        assert k1 == k2, (
            "no-nonce keys must be stable — this is what makes routine "
            "hourly / reconciler retries dedup against Athena's cache"
        )

    def test_idempotency_key_diverges_between_nonces(self, rollup):
        rollup._MIGRATION_NONCE = "2026-09-22T14:00:00Z"
        k1 = rollup._idempotency_key("metering_hourly", "2026-09-22", "13")
        rollup._MIGRATION_NONCE = "2026-09-22T15:00:00Z"
        k2 = rollup._idempotency_key("metering_hourly", "2026-09-22", "13")
        assert k1 != k2, (
            "two migration executions with different anchors must "
            "generate different ClientRequestTokens for the same "
            "partition — otherwise Athena's 24 h dedup cache returns "
            "the first execution's cached SUCCEEDED for the second's "
            "post-purge re-INSERT and the parquet never lands"
        )

    def test_nonce_present_diverges_from_nonce_absent(self, rollup):
        rollup._MIGRATION_NONCE = None
        k_none = rollup._idempotency_key("metering_hourly", "2026-09-22", "13")
        rollup._MIGRATION_NONCE = "2026-09-22T14:00:00Z"
        k_nonce = rollup._idempotency_key("metering_hourly", "2026-09-22", "13")
        assert k_none != k_nonce, (
            "a nonced migration key must differ from the routine "
            "cron's no-nonce key — otherwise a reconciler running "
            "against the same partition mid-migration would collide"
        )


@pytest.mark.unit
class TestCheckLakeState:
    """F11 pin: ``_check_lake_state`` short-circuits the full-flow
    branch on a fresh install (empty raw metering). Runs 720 chunks +
    daily backfill against zero rows otherwise — ~20 min of workgroup
    time producing no useful state."""

    def test_returns_is_empty_true_when_no_metering_objects(self, rollup):
        rollup.s3_client = MagicMock()
        rollup.s3_client.list_objects_v2.return_value = {"KeyCount": 0}
        result = rollup._check_lake_state()
        assert result.get("is_empty") is True

    def test_returns_is_empty_false_when_metering_has_data(self, rollup):
        rollup.s3_client = MagicMock()
        rollup.s3_client.list_objects_v2.return_value = {
            "KeyCount": 1,
            "Contents": [{"Key": "metering/date=2026-09-22/hour=13/abcd.parquet"}],
        }
        result = rollup._check_lake_state()
        assert result.get("is_empty") is False


@pytest.mark.unit
class TestMigrationInProgressGate:
    """F4 pin: scheduled cron modes (``hourly`` / ``daily`` / ``reconcile``)
    must defer while the SSM migration marker records
    ``state=in_progress``. Without this gate the reconciler + migration
    chunks would race on the same post-purge partition — different
    ClientRequestTokens (nonce vs no-nonce) mean Athena's dedup cannot
    help, and both would INSERT, duplicating every affected row's
    ``sum_cost`` / ``n_docs`` / ``sum_pages``."""

    def _stub_ssm(self, rollup, marker_value):
        # Patch _migration_marker_name to a stable name and stub the
        # ssm_client.get_parameter response.
        rollup._migration_marker_name = lambda: "/idp/test-stack/marker"
        # ``_migration_in_progress`` creates the client with
        # ``boto3.client("ssm")`` at call time, so patch that.
        ssm = MagicMock()
        if marker_value is None:
            from botocore.exceptions import ClientError

            ssm.get_parameter.side_effect = ClientError(
                {"Error": {"Code": "ParameterNotFound"}}, "GetParameter"
            )
        else:
            ssm.get_parameter.return_value = {"Parameter": {"Value": marker_value}}
        return patch("boto3.client", return_value=ssm)

    def test_gate_blocks_hourly_when_marker_in_progress(self, rollup):
        rollup._migration_marker_name = lambda: "/idp/test-stack/marker"
        with patch.object(rollup, "_migration_in_progress", return_value=True):
            with patch.object(rollup, "_run_hourly") as run_hourly:
                result = rollup.handler({"mode": "hourly"}, MagicMock())
        run_hourly.assert_not_called()
        assert result.get("skipped") == "migration_in_progress"
        assert result.get("mode") == "hourly"

    def test_gate_blocks_daily_when_marker_in_progress(self, rollup):
        with patch.object(rollup, "_migration_in_progress", return_value=True):
            with patch.object(rollup, "_run_daily") as run_daily:
                result = rollup.handler({"mode": "daily"}, MagicMock())
        run_daily.assert_not_called()
        assert result.get("skipped") == "migration_in_progress"

    def test_gate_blocks_reconcile_when_marker_in_progress(self, rollup):
        with patch.object(rollup, "_migration_in_progress", return_value=True):
            with patch.object(rollup, "_run_reconcile") as run_reconcile:
                result = rollup.handler({"mode": "reconcile"}, MagicMock())
        run_reconcile.assert_not_called()
        assert result.get("skipped") == "migration_in_progress"

    def test_gate_allows_hourly_when_marker_completed(self, rollup):
        # Completed marker → migration is done → cron runs normally.
        with patch.object(rollup, "_migration_in_progress", return_value=False):
            with patch.object(
                rollup, "_run_hourly", return_value={"mode": "hourly", "ok": True}
            ) as run_hourly:
                result = rollup.handler({"mode": "hourly"}, MagicMock())
        run_hourly.assert_called_once()
        assert result.get("ok") is True

    def test_gate_does_not_block_state_machine_task_modes(self, rollup):
        # ``backfill``, ``backfill_daily_range``, ``purge_rollup_prefixes``,
        # etc. ARE the migration — they must bypass the in-progress gate
        # or the state machine would deadlock against its own marker.
        with patch.object(rollup, "_migration_in_progress", return_value=True):
            with patch.object(
                rollup,
                "_run_backfill_daily_range",
                return_value={"mode": "backfill_daily_range"},
            ) as bdr:
                result = rollup.handler(
                    {
                        "mode": "backfill_daily_range",
                        "days": 30,
                        "anchor": "2026-09-22T14:00:00Z",
                    },
                    MagicMock(),
                )
        bdr.assert_called_once()
        assert result.get("mode") == "backfill_daily_range"

    def test_migration_in_progress_parses_semicolon_delimited_marker(self, rollup):
        # A well-formed marker string with state=in_progress AND a
        # fresh started_at should return True from
        # _migration_in_progress; state=completed False.
        rollup._migration_marker_name = lambda: "/idp/test-stack/marker"
        fresh_started_at = (
            datetime.now(timezone.utc) - timedelta(minutes=5)
        ).isoformat()
        ssm = MagicMock()
        ssm.get_parameter.return_value = {
            "Parameter": {
                "Value": (
                    f"days=30;version=v1;state=in_progress;"
                    f"anchor=2026-09-22T14:00:00Z;started_at={fresh_started_at}"
                )
            }
        }
        with patch("boto3.client", return_value=ssm):
            assert rollup._migration_in_progress() is True

        ssm.get_parameter.return_value = {
            "Parameter": {
                "Value": "days=30;version=v1;state=completed;anchor=2026-09-22T14:00:00Z"
            }
        }
        with patch("boto3.client", return_value=ssm):
            assert rollup._migration_in_progress() is False

    def test_migration_in_progress_opens_gate_when_marker_is_stale(self, rollup):
        # A marker stuck at state=in_progress past the age bound
        # (default 2 h) must open the gate so scheduled rollups
        # resume — the exact "purged window + muted reconciler" gap
        # this bound was added to prevent.
        rollup._migration_marker_name = lambda: "/idp/test-stack/marker"
        stale_started_at = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
        ssm = MagicMock()
        ssm.get_parameter.return_value = {
            "Parameter": {
                "Value": (
                    f"days=30;version=v1;state=in_progress;"
                    f"anchor=2026-09-22T14:00:00Z;started_at={stale_started_at}"
                )
            }
        }
        with patch("boto3.client", return_value=ssm):
            assert rollup._migration_in_progress() is False, (
                "A stale in_progress marker must open the gate — "
                "otherwise a hung state-machine execution disables "
                "every scheduled rollup indefinitely, past 24 h the "
                "reconciler's window has slid off the purged range, "
                "and the DataMartRollupAbsenceAlarm cannot see it "
                "because the Lambda IS being invoked."
            )

    def test_migration_in_progress_opens_gate_when_started_at_missing(self, rollup):
        # A marker with state=in_progress but no readable started_at
        # is treated as "definitely older than the bound" so the gate
        # opens. Treating an unreadable timestamp as fresh would
        # reproduce the indefinite-hold the bound was added to
        # prevent, so the choice is deliberate.
        rollup._migration_marker_name = lambda: "/idp/test-stack/marker"
        ssm = MagicMock()
        ssm.get_parameter.return_value = {
            "Parameter": {"Value": "days=30;version=v1;state=in_progress"}
        }
        with patch("boto3.client", return_value=ssm):
            assert rollup._migration_in_progress() is False

    def test_migration_in_progress_accepts_iso_z_suffix(self, rollup):
        # ``_write_marker`` emits ``started_at=<iso>`` where <iso>
        # may end in ``Z`` (Python's ``datetime.utcnow().isoformat()
        # + 'Z'`` shape) — the parser must accept both ``Z`` and
        # ``+00:00``.
        rollup._migration_marker_name = lambda: "/idp/test-stack/marker"
        fresh_z = (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        ssm = MagicMock()
        ssm.get_parameter.return_value = {
            "Parameter": {
                "Value": (f"days=30;version=v1;state=in_progress;started_at={fresh_z}")
            }
        }
        with patch("boto3.client", return_value=ssm):
            assert rollup._migration_in_progress() is True


@pytest.mark.unit
class TestDocumentSectionsDiscovery:
    """F2 + F3 pin: the discovery function must (a) re-raise on
    permission / not-found errors so a regression fires the DLQ
    alarm rather than silently bucketing every historical row as
    'unknown', and (b) validate ALL columns
    ``_build_doc_class_cte`` reads, not just ``date``.
    """

    def _table_shape(
        self,
        name: str,
        *,
        partition_keys=("date", "hour"),
        columns=("document_id", "document_class", "section_id", "type"),
    ):
        """Mimic a Glue ``get_tables`` TableList entry."""
        return {
            "Name": name,
            "PartitionKeys": [{"Name": k} for k in partition_keys],
            "StorageDescriptor": {
                "Columns": [{"Name": c} for c in columns],
            },
        }

    def _stub_glue(self, rollup, table_list):
        rollup._document_sections_tables_cache = None
        glue = MagicMock()
        paginator = MagicMock()
        paginator.paginate.return_value = [{"TableList": table_list}]
        glue.get_paginator.return_value = paginator
        return patch("boto3.client", return_value=glue)

    def test_re_raises_on_access_denied(self, rollup):
        from botocore.exceptions import ClientError

        rollup._document_sections_tables_cache = None
        glue = MagicMock()
        paginator = MagicMock()
        paginator.paginate.side_effect = ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": "denied"}},
            "GetTables",
        )
        glue.get_paginator.return_value = paginator
        with patch("boto3.client", return_value=glue):
            with pytest.raises(ClientError) as excinfo:
                rollup._discover_document_sections_tables()
        assert (
            excinfo.value.response.get("Error", {}).get("Code")
            == "AccessDeniedException"
        )

    def test_re_raises_on_entity_not_found(self, rollup):
        from botocore.exceptions import ClientError

        rollup._document_sections_tables_cache = None
        glue = MagicMock()
        paginator = MagicMock()
        paginator.paginate.side_effect = ClientError(
            {"Error": {"Code": "EntityNotFoundException", "Message": "no db"}},
            "GetTables",
        )
        glue.get_paginator.return_value = paginator
        with patch("boto3.client", return_value=glue):
            with pytest.raises(ClientError):
                rollup._discover_document_sections_tables()

    def test_open_fallback_on_transient_client_error(self, rollup):
        # A throttle or transient service error is NOT re-raised —
        # falls back to an empty list so the rollup fires with
        # 'unknown' bucketing rather than blocking the whole hour.
        from botocore.exceptions import ClientError

        rollup._document_sections_tables_cache = None
        glue = MagicMock()
        paginator = MagicMock()
        paginator.paginate.side_effect = ClientError(
            {"Error": {"Code": "ThrottlingException", "Message": "rate"}},
            "GetTables",
        )
        glue.get_paginator.return_value = paginator
        with patch("boto3.client", return_value=glue):
            assert rollup._discover_document_sections_tables() == []

    def test_validates_document_id_column(self, rollup):
        # A crawler-emitted variant lacking ``document_id`` must be
        # skipped — the CTE's SELECT would otherwise fail
        # COLUMN_NOT_FOUND at Athena time and blank the whole rollup.
        table = self._table_shape(
            "document_sections_bad",
            columns=("document_class", "section_id", "type"),
        )
        with self._stub_glue(rollup, [table]):
            assert rollup._discover_document_sections_tables() == []

    def test_validates_document_class_column(self, rollup):
        # A variant lacking ``document_class`` must be skipped for
        # the same reason.
        table = self._table_shape(
            "document_sections_bad",
            columns=("document_id", "section_id", "type"),
        )
        with self._stub_glue(rollup, [table]):
            assert rollup._discover_document_sections_tables() == []

    def test_accepts_table_with_full_column_set(self, rollup):
        table = self._table_shape("document_sections_invoice")
        with self._stub_glue(rollup, [table]):
            result = rollup._discover_document_sections_tables()
        assert result == ["document_sections_invoice"]


def _load_with_env(**env):
    """Load the rollup module with ``IDP_TF_RESOURCE_DIRECTORY`` as given."""
    with patch.dict(os.environ):
        os.environ.pop("IDP_TF_RESOURCE_DIRECTORY", None)
        os.environ.update(env)
        return _load_module()


@pytest.mark.unit
class TestStackNameTag:
    """The tag the rollup finds a deployment's functions by.

    A CloudFormation deployment's functions carry CloudFormation's own
    ``aws:cloudformation:stack-name``; that key is reserved, so a Terraform
    deployment tags them ``idp:stack-name`` and sets ``IDP_TF_RESOURCE_DIRECTORY``
    on this function. Getting the default wrong finds no function in every
    CloudFormation deployment, which is all of them today.
    """

    def test_a_cloudformation_deployment_uses_cloudformations_tag(self):
        assert _load_with_env()._STACK_NAME_TAG == "aws:cloudformation:stack-name"

    def test_a_terraform_deployment_uses_the_idp_tag(self):
        module = _load_with_env(
            IDP_TF_RESOURCE_DIRECTORY="s3://b/terraform/cfn-resource-directory.json"
        )
        assert module._STACK_NAME_TAG == "idp:stack-name"


@pytest.mark.unit
def test_bedrock_pricing_load_skips_a_price_the_pricing_page_reads_differently():
    """The rollup prices by the rule the save path enforces (#1903).

    ``float()`` read ``nan`` as NaN and ``1_000`` as 1000.0, so a stored price the
    Pricing page shows as unpriced (``Number('1_000')`` is NaN) was priced here.
    A model whose only units are invalid is left out, as one with no units is.
    """
    from idp_common.config.models import STORED_PRICING_CONTEXT, PricingConfig

    module = _load_with_env(CONFIGURATION_TABLE_NAME="t")
    merged = PricingConfig.model_validate(
        {
            "pricing": [
                {
                    "name": "bedrock/m",
                    "units": [
                        {"name": "inputTokens", "price": "nan"},
                        {"name": "outputTokens", "price": "2.0E-6"},
                        {"name": "cacheReadInputTokens", "price": "1_000"},
                        {"name": "cacheWriteInputTokens", "price": " 3.0E-6 "},
                    ],
                },
                {
                    "name": "bedrock/bad",
                    "units": [{"name": "inputTokens", "price": "inf"}],
                },
            ]
        },
        context=STORED_PRICING_CONTEXT,
    )
    manager = MagicMock()
    manager.get_merged_pricing.return_value = merged
    with patch("idp_common.config.ConfigurationManager", return_value=manager):
        loaded = module._load_bedrock_pricing_from_config()
    assert loaded == {
        "bedrock/m": {"outputTokens": 2.0e-6, "cacheWriteInputTokens": 3.0e-6}
    }


@pytest.mark.unit
def test_bedrock_pricing_load_prices_a_default_model_a_saved_table_omits(
    monkeypatch,
):
    """The rollup reads the per-row merge, not the saved table alone (#1886).

    A stack that saved the Pricing page before a release added a model holds a
    saved table without it; the hourly Bedrock cost columns must still price it.
    Runs through the real ``ConfigurationManager`` against moto's DynamoDB.
    """
    import boto3
    from moto import mock_aws

    from idp_common.config import ConfigurationManager
    from idp_common.config.constants import CONFIG_TYPE_DEFAULT_PRICING
    from idp_common.config.models import PricingConfig

    default = {
        "pricing": [
            {
                "name": "bedrock/old",
                "units": [{"name": "inputTokens", "price": "1.0E-6"}],
            },
            {
                "name": "bedrock/new",
                "units": [{"name": "inputTokens", "price": "3.0E-6"}],
            },
        ]
    }
    saved = {
        "pricing": [
            {
                "name": "bedrock/old",
                "units": [{"name": "inputTokens", "price": "2.0E-6"}],
            }
        ]
    }
    with mock_aws():
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        monkeypatch.delenv("CONFIGURATION_BUCKET", raising=False)
        boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName="t",
            KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "Configuration", "AttributeType": "S"}
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        manager = ConfigurationManager(table_name="t")
        manager.save_configuration(
            CONFIG_TYPE_DEFAULT_PRICING, PricingConfig(**default)
        )
        manager.save_custom_pricing(PricingConfig(**saved))

        module = _load_with_env(CONFIGURATION_TABLE_NAME="t")
        loaded = module._load_bedrock_pricing_from_config()

    assert loaded == {
        "bedrock/old": {"inputTokens": 2.0e-6},
        "bedrock/new": {"inputTokens": 3.0e-6},
    }


def _shipped_pricing_config():
    import yaml

    from idp_common.config.models import STORED_PRICING_CONTEXT, PricingConfig

    path = os.path.join(
        os.path.dirname(__file__), "../../../../../config_library/pricing.yaml"
    )
    with open(path) as f:
        raw = yaml.safe_load(f)
    return raw, lambda doc: PricingConfig.model_validate(
        doc, context=STORED_PRICING_CONTEXT
    )


def _rows_for(module, model, tokens_in, tokens_out):
    with patch.object(module, "_get_lambda_memory_mb", return_value=(1024, "arm64")):
        return module._build_control_plane_rows(
            function_name="AnalyticsAgentFn",
            own_component="analytics-agent",
            hour_ts=datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc),
            metrics={
                "duration_ms": 1.0,
                "invocations": 1.0,
                "athena_by_component": {},
                "bedrock_by_component_model": {
                    (None, model): {"in": tokens_in, "out": tokens_out},
                },
            },
        )


def _loaded_rollup(doc):
    """The rollup module with ``doc`` as the merged pricing, through the real loader."""
    _raw, validate = _shipped_pricing_config()
    module = _load_with_env(CONFIGURATION_TABLE_NAME="t")
    manager = MagicMock()
    manager.get_merged_pricing.return_value = validate(doc)
    with patch("idp_common.config.ConfigurationManager", return_value=manager):
        module._load_bedrock_pricing_from_config()
    return module


@pytest.mark.unit
class TestUnpricedBedrockCostIsNull:
    """A Bedrock row the pricing cannot price is NULL, not $0.00 (#1964).

    ``_pick`` answered 0.0 for a unit the model's entry does not list and a model
    with no entry got ``{in: 0.0, out: 0.0}``, so ``control_plane_hourly`` stored
    a measured-looking zero. The ``metering`` table records the same gap as NULL.
    The entry is a shipped one from ``config_library/pricing.yaml``, read through
    the rollup's real pricing loader.
    """

    @staticmethod
    def _entry():
        raw, _validate = _shipped_pricing_config()
        entry = next(
            e
            for e in raw["pricing"]
            if e["name"].startswith("bedrock/")
            and {"inputTokens", "outputTokens"} <= {u["name"] for u in e["units"]}
        )
        rates = {u["name"]: float(u["price"]) for u in entry["units"]}
        return entry, rates

    def test_a_fully_priced_shipped_model_is_priced(self):
        entry, rates = self._entry()
        module = _loaded_rollup({"pricing": [entry]})
        model = entry["name"].split("/", 1)[1]
        (row,) = _rows_for(module, model, 1000, 200)
        expected = 1000 * rates["inputTokens"] + 200 * rates["outputTokens"]
        assert row["est_bedrock_cost"] == pytest.approx(expected)
        assert expected > 0

    def test_a_unit_the_entry_does_not_list_makes_the_row_unpriced(self):
        entry, rates = self._entry()
        without_output = {
            "name": entry["name"],
            "units": [u for u in entry["units"] if u["name"] != "outputTokens"],
        }
        module = _loaded_rollup({"pricing": [without_output]})
        model = entry["name"].split("/", 1)[1]
        (row,) = _rows_for(module, model, 1000, 200)
        assert row["est_bedrock_cost"] is None
        # No output tokens: the missing rate costs nothing, so the row prices.
        (row,) = _rows_for(module, model, 1000, 0)
        assert row["est_bedrock_cost"] == pytest.approx(1000 * rates["inputTokens"])

    def test_an_unreadable_price_makes_the_row_unpriced(self):
        entry, _rates = self._entry()
        bad = {
            "name": entry["name"],
            "units": [
                {**u, "price": "0x10"} if u["name"] == "inputTokens" else u
                for u in entry["units"]
            ],
        }
        module = _loaded_rollup({"pricing": [bad]})
        (row,) = _rows_for(module, entry["name"].split("/", 1)[1], 1000, 200)
        assert row["est_bedrock_cost"] is None

    def test_a_model_with_no_entry_is_unpriced(self):
        entry, _rates = self._entry()
        module = _loaded_rollup({"pricing": [entry]})
        (row,) = _rows_for(module, "vendor.unpriced-model-v1:0", 1000, 200)
        assert row["est_bedrock_cost"] is None
        # Lambda compute on the same row is still costed.
        assert row["est_lambda_cost"] > 0

    def test_the_null_cost_is_written_as_a_parquet_null(self):
        import io as _io

        import pyarrow.parquet as _pq

        entry, _rates = self._entry()
        module = _loaded_rollup({"pricing": [entry]})
        rows = _rows_for(module, "vendor.unpriced-model-v1:0", 1000, 200)
        s3 = MagicMock()
        with (
            patch.object(module, "_s3_object_exists", return_value=False),
            patch.object(module, "s3_client", s3),
        ):
            module._write_parquet(rows, "k", schema_name="control_plane")
        table = _pq.read_table(_io.BytesIO(s3.put_object.call_args.kwargs["Body"]))
        assert table.column("est_bedrock_cost").to_pylist() == [None]
        assert table.column("bedrock_tokens_in").to_pylist() == [1000]


def _repeated_name_tables():
    """Pricing tables that repeat a shipped entry's name, built from the shipped entry.

    ``split``: the first row lists every unit, the second relists one unit at its
    real rate after the first gave it a wrong one — so a reader that keeps only
    the last row loses the other units, and one that keeps only the first row
    prices the relisted unit wrong. ``later_invalid``: the second row relists the
    unit with a price that cannot be read, which leaves it unpriced.
    """
    raw, _validate = _shipped_pricing_config()
    entry = next(
        e
        for e in raw["pricing"]
        if e["name"].startswith("bedrock/")
        and {"inputTokens", "outputTokens"} <= {u["name"] for u in e["units"]}
    )
    relisted = next(u for u in entry["units"] if u["name"] == "outputTokens")
    first = {
        "name": entry["name"],
        "units": [
            {**u, "price": "9.0"} if u["name"] == "outputTokens" else u
            for u in entry["units"]
        ],
    }
    split = [first, {"name": entry["name"], "units": [relisted]}]
    later_invalid = [
        entry,
        {"name": entry["name"], "units": [{**relisted, "price": "0x10"}]},
    ]
    return entry, split, later_invalid


@pytest.mark.unit
class TestRepeatedPricingName:
    """Every cost reader resolves a repeated pricing entry name the same way (#1964).

    ``build_pricing_map`` combined same-named entries while this rollup's loader
    and the web UI's ``toPricingLookup`` kept only the last one, so one table
    priced differently in the cost report, the control-plane table and the
    document cost panel. ``metering-cost.test.ts`` pins the UI to the same tables.
    """

    def test_the_loader_combines_same_named_entries_like_build_pricing_map(self):
        from idp_common.config.models import IDPConfig
        from idp_common.reporting.pricing import build_pricing_map

        entry, split, later_invalid = _repeated_name_tables()
        for table in (split, later_invalid):
            module = _loaded_rollup({"pricing": table})
            reference = build_pricing_map(
                IDPConfig.model_validate({"pricing": table}).pricing
            )
            expected = {
                k: {u: v for u, v in units.items() if v is not None}
                for k, units in reference.items()
            }
            assert module._bedrock_pricing_map == expected

        rates = {u["name"]: float(u["price"]) for u in entry["units"]}
        module = _loaded_rollup({"pricing": split})
        price = module._bedrock_price_for_model(entry["name"].split("/", 1)[1])
        assert price == {"in": rates["inputTokens"], "out": rates["outputTokens"]}
        module = _loaded_rollup({"pricing": later_invalid})
        price = module._bedrock_price_for_model(entry["name"].split("/", 1)[1])
        assert price == {"in": rates["inputTokens"], "out": None}
