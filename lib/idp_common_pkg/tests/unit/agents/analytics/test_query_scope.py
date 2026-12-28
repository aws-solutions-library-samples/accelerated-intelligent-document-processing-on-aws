# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The Analytics agent's SQL is limited to the reporting rows the caller may read.

Two kinds of test. The rewrite tests run the rewritten statement in SQLite over a
fixture ``metering`` table, so what they assert is which rows a query returns, not
the shape of the text; SQLite stands in for Athena only for the predicates the
rewrite adds (``IN``, ``LIKE ... ESCAPE``, ``strpos``, ``split_part``, registered
below with Trino's meaning). The refusal tests assert that a query the rewrite
cannot limit is refused before anything runs. ``TestTheAthenaTool`` checks the
tool sends the rewritten statement, and the original only for an unrestricted
caller.
"""

from __future__ import annotations

import re
import sqlite3
from unittest.mock import MagicMock, patch

import pytest

from idp_common.agents.analytics import query_scope
from idp_common.agents.analytics.query_scope import (
    REPORTING_TABLES,
    TEST_RUN_ID_FOLDER_PATTERN,
    QueryLimits,
    scope_query,
)
from idp_common.agents.analytics.query_validation import QueryNotAllowedError
from idp_common.agents.common import caller_context
from idp_common.config_scope import STRICT_UNSCOPED_DENY

pytestmark = pytest.mark.unit

DB = "stack-reporting-db"

# document_id, config_version, v. Each row's v is a distinct power of two, so the
# SUM a query returns names exactly which rows it read.
ROWS = [
    ("lending/a.pdf", "lending", 1),
    ("run-1/a.pdf", "lending", 2),  # under a Test Studio run's prefix
    ("b.pdf", "other", 4),  # another profile
    ("c.pdf", "w2-2024", 8),  # matched by the glob w2-*
    ("labels/doc.pdf", "lending", 16),  # a test-run document by its tracking row
    (None, "lending", 32),  # no document key
    ("d.pdf", "", 64),  # no profile recorded
    ("e.pdf", None, 128),  # no profile recorded
    ("axb.pdf", "axb", 256),  # matched by a_b only if _ were a wildcard
    ("run-1x/a.pdf", "lending", 512),  # a folder that merely starts like a run id
    # A run since deleted: no longer in the run list, its key still has a run id's
    # shape (<test set name>-YYYYMMDD-HHMMSS) and its reporting rows remain.
    ("Gone-Set-20261224-211240/a.pdf", "lending", 1024),
]
ALL = sum(v for _, _, v in ROWS)

RUNS = (["run-1"], ["labels/doc.pdf"])

SCOPED_AUTHOR = QueryLimits(config_scope=["lending", "w2-*"], hide_test_runs=False)
VIEWER = QueryLimits(config_scope=None, hide_test_runs=True)
SCOPED_VIEWER = QueryLimits(config_scope=["lending", "w2-*"], hide_test_runs=True)
UNRESTRICTED = QueryLimits(config_scope=None, hide_test_runs=False)


def _runs():
    return RUNS


def _no_runs_lookup():
    raise AssertionError(
        "the Test Studio runs were read for a caller who has Test Studio"
    )


def _sqlite():
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA case_sensitive_like=ON")  # LIKE is case-sensitive in Trino
    conn.create_function("strpos", 2, lambda s, t: None if s is None else s.find(t) + 1)
    conn.create_function(
        "split_part",
        3,
        lambda s, d, n: None if s is None else (s.split(d) + [""] * n)[n - 1],
    )
    conn.create_function(
        "regexp_like",
        2,
        lambda s, p: None if s is None else re.search(p, s) is not None,
    )
    conn.execute(f'ATTACH DATABASE ":memory:" AS "{DB}"')
    for schema in ("main", f'"{DB}"'):
        for table in ("metering", "document_sections_w2", "document_evaluations"):
            conn.execute(
                f"CREATE TABLE {schema}.{table} "
                '("document_id", "config_version", "v", "date")'
            )
            conn.executemany(
                f"INSERT INTO {schema}.{table} VALUES (?, ?, ?, '2026-01-01')", ROWS
            )
    conn.execute('CREATE TABLE control_plane_hourly ("est_lambda_cost")')
    conn.execute("INSERT INTO control_plane_hourly VALUES (1.5)")
    return conn


def _run(sql, limits, test_runs=_runs):
    rewritten = scope_query(sql, limits, database=DB, test_runs=test_runs)
    return _sqlite().execute(rewritten).fetchall(), rewritten


def _total(sql, limits, test_runs=_runs):
    rows, _ = _run(sql, limits, test_runs)
    return rows[0][0]


# The rows each caller may read, by the v values above.
# profiles lending, w2-*; Test Studio rows kept
AUTHOR_ROWS = 1 + 2 + 8 + 16 + 32 + 512 + 1024
# every profile; Test Studio rows (a deleted run's too) and keyless rows out
VIEWER_ROWS = ALL - 2 - 16 - 32 - 1024
SCOPED_VIEWER_ROWS = 1 + 8 + 512


class TestTheRowsAQueryReturns:
    def test_unrestricted_caller_runs_the_query_as_written(self):
        sql = 'SELECT SUM("v") FROM metering -- a comment'
        assert (
            scope_query(sql, UNRESTRICTED, database=DB, test_runs=_no_runs_lookup)
            == sql
        )

    def test_scoped_caller_reads_only_their_profiles(self):
        assert (
            _total('SELECT SUM("v") FROM metering', SCOPED_AUTHOR, _no_runs_lookup)
            == AUTHOR_ROWS
        )

    def test_viewer_reads_no_test_studio_rows(self):
        assert _total('SELECT SUM("v") FROM metering', VIEWER) == VIEWER_ROWS

    def test_scoped_viewer_gets_both_limits(self):
        assert (
            _total('SELECT SUM("v") FROM metering', SCOPED_VIEWER) == SCOPED_VIEWER_ROWS
        )

    @pytest.mark.parametrize(
        "sql",
        [
            'SELECT SUM(m."v") FROM metering m',
            'SELECT SUM(m."v") FROM metering AS m',
            'SELECT SUM("metering"."v") FROM "metering"',
            'SELECT SUM("v") FROM METERING',
            f'SELECT SUM("v") FROM "{DB}"."metering"',
            f'SELECT SUM(x."v") FROM "{DB}".metering x',
            'SELECT SUM("v") FROM document_sections_w2',
            'SELECT SUM("v") FROM (SELECT * FROM metering WHERE "v" > 0) t',
            'WITH a AS (SELECT * FROM metering) SELECT SUM("v") FROM a',
            "WITH a AS (SELECT * FROM metering), b AS (SELECT * FROM a) "
            'SELECT SUM("v") FROM b',
            'SELECT SUM("v") FROM (WITH x AS (SELECT * FROM metering) SELECT * FROM x) y',
            'SELECT (SELECT SUM("v") FROM metering)',
            'SELECT SUM("v") FROM (SELECT "v" FROM metering UNION ALL '
            "SELECT 0 FROM document_evaluations WHERE 1 = 0) u",
        ],
    )
    def test_every_form_of_table_reference_is_limited(self, sql):
        assert _total(sql, SCOPED_VIEWER) == SCOPED_VIEWER_ROWS

    def test_both_sides_of_a_join_are_limited(self):
        sql = (
            'SELECT SUM(m."v") FROM metering m JOIN document_sections_w2 d '
            'ON m."v" = d."v"'
        )
        assert _total(sql, SCOPED_VIEWER) == SCOPED_VIEWER_ROWS
        sql = (
            'SELECT SUM(d."v") FROM (SELECT 1 AS "v") m '
            'LEFT JOIN document_sections_w2 d ON d."v" = 2'
        )
        assert _total(sql, SCOPED_VIEWER) is None  # run-1/a.pdf is not joined

    def test_a_subquery_in_where_is_limited(self):
        sql = (
            'SELECT COUNT(*) FROM document_evaluations WHERE "document_id" IN '
            '(SELECT "document_id" FROM metering WHERE "config_version" = \'other\')'
        )
        assert _total(sql, SCOPED_VIEWER) == 0
        sql = (
            "SELECT COUNT(*) FROM document_evaluations e WHERE EXISTS "
            '(SELECT 1 FROM metering m WHERE m."v" = e."v" AND m."v" = 4)'
        )
        assert _total(sql, SCOPED_VIEWER) == 0

    def test_each_branch_of_a_union_is_limited(self):
        rows, _ = _run(
            'SELECT "v" FROM metering UNION SELECT "v" FROM document_sections_w2 '
            "ORDER BY 1",
            SCOPED_VIEWER,
        )
        assert [r[0] for r in rows] == [1, 8, 512]

    def test_a_with_name_shadowing_nothing_still_limits_the_table_underneath(self):
        # The derived table defines x; the outer reference is to the real table.
        sql = (
            'SELECT SUM(b."v") FROM (WITH x AS (SELECT 1 AS "v") SELECT * FROM x) a '
            "CROSS JOIN metering b"
        )
        assert _total(sql, SCOPED_VIEWER) == SCOPED_VIEWER_ROWS

    def test_an_alias_that_matches_a_with_name_is_still_the_table(self):
        sql = 'WITH x AS (SELECT 1 AS "v") SELECT SUM("v") FROM metering AS x'
        assert _total(sql, SCOPED_VIEWER) == SCOPED_VIEWER_ROWS

    def test_a_comment_is_not_sent(self):
        _, rewritten = _run(
            'SELECT SUM("v") FROM metering /* FROM other */ -- trailing', SCOPED_VIEWER
        )
        assert "/*" not in rewritten and "--" not in rewritten

    def test_profile_patterns_follow_scope_allows(self):
        assert (
            _total("SELECT COUNT(*) FROM metering", QueryLimits(["a_b"], False))
            == 0  # _ is literal; axb is not a_b
        )
        assert (
            _total('SELECT SUM("v") FROM metering', QueryLimits(["a?b"], False)) == 256
        )
        assert (
            _total('SELECT SUM("v") FROM metering', QueryLimits(["*"], False))
            == ALL - 64 - 128  # a set scope never matches a missing profile
        )

    def test_strict_isolation_with_no_scope_reads_nothing(self):
        limits = QueryLimits([STRICT_UNSCOPED_DENY], False)
        assert _total("SELECT COUNT(*) FROM metering", limits) == 0

    def test_a_deleted_run_is_left_out_with_no_run_listed(self):
        # Every run deleted, so the run list is empty: the rows its documents left
        # in the reporting tables are still left out, by the run id's shape.
        total = _total('SELECT SUM("v") FROM metering', VIEWER, lambda: ([], []))
        assert total & 1024 == 0
        assert total == ALL - 32 - 1024
        assert (
            TEST_RUN_ID_FOLDER_PATTERN
            in _run('SELECT SUM("v") FROM metering', VIEWER, lambda: ([], []))[1]
        )

    def test_the_run_id_shape_is_the_test_runners(self):
        # The pattern names the shape the test runner gives a run id; a batch id
        # the SDK generates (a random suffix after the timestamp) does not match.
        from pathlib import Path

        root = Path(__file__).resolve().parents[6]
        runner = (
            root / "nested/api-resolvers/src/lambda/test_runner/index.py"
        ).read_text()
        assert "{test_set_name}-{at.strftime('%Y%m%d-%H%M%S')}" in runner
        sdk = (root / "lib/idp_sdk/idp_sdk/_core/ids.py").read_text()
        assert "{prefix}-{timestamp}-{secrets.token_hex(_SUFFIX_BYTES)}" in sdk
        assert re.search(TEST_RUN_ID_FOLDER_PATTERN, "RealKIE-FCC-20261224-211240")
        assert not re.search(
            TEST_RUN_ID_FOLDER_PATTERN, "batch-20261224-211240-1a2b3c4d"
        )

    def test_a_table_with_nothing_to_hide_from_this_caller_is_read_as_is(self):
        rows, rewritten = _run(
            'SELECT SUM("est_lambda_cost") FROM control_plane_hourly', VIEWER
        )
        assert rows == [(1.5,)]
        assert "WHERE" not in rewritten.upper()

    def test_such_a_table_inside_the_models_own_subquery_is_accepted(self):
        # The model's subquery has the shape of a wrapper; it is not one, and a
        # table needing no limit may be read in any shape.
        rows, _ = _run(
            'SELECT SUM(t."est_lambda_cost") FROM (SELECT * FROM '
            'control_plane_hourly WHERE "est_lambda_cost" > 0) AS t '
            'CROSS JOIN (SELECT * FROM metering WHERE "v" = 1) AS m',
            VIEWER,
        )
        assert rows == [(1.5,)]

    def test_test_runs_are_read_once_per_query(self):
        calls = []

        def lookup():
            calls.append(1)
            return RUNS

        _run(
            "SELECT 1 FROM metering JOIN document_sections_w2 ON 1 = 1", VIEWER, lookup
        )
        assert len(calls) == 1


class TestRefusals:
    @pytest.mark.parametrize(
        "sql, message",
        [
            ('SELECT "v" FROM metering WHERE (', "could not be parsed"),
            ("SELECT 1; SELECT 2", "exactly one"),
            ("SHOW TABLES", "SHOW, DESCRIBE"),
            ("DESCRIBE metering", "SHOW, DESCRIBE"),
            ("SELECT * FROM unknown_table", "not one of the reporting tables"),
            ("SELECT * FROM document_sections_", "not one of the reporting tables"),
            ("SELECT * FROM information_schema.tables", "only the reporting database"),
            ("SELECT * FROM other_db.metering", "only the reporting database"),
            (
                f'SELECT * FROM other_catalog."{DB}".metering',
                "only the reporting database",
            ),
            ('SELECT * FROM "metering$partitions"', "not one of the reporting tables"),
            ("SELECT * FROM TABLE(foo())", "not a reporting table"),
            ("WITH metering AS (SELECT 1) SELECT * FROM metering", "cannot be named"),
            ("WITH Metering AS (SELECT 1) SELECT * FROM x", "cannot be named"),
            ("SELECT * FROM metering TABLESAMPLE BERNOULLI (10)", "cannot be combined"),
            (
                "SELECT * FROM metering FOR TIMESTAMP AS OF TIMESTAMP '2024-01-01'",
                "cannot be combined",
            ),
            ("INSERT INTO metering SELECT * FROM metering", "SELECT"),
        ],
    )
    def test_refused_for_a_limited_caller(self, sql, message):
        with pytest.raises(QueryNotAllowedError, match=message):
            scope_query(sql, SCOPED_VIEWER, database=DB, test_runs=_runs)

    def test_a_rollup_is_refused_to_a_caller_without_test_studio(self):
        for table in (
            "metering_hourly",
            "metering_daily",
            "metering_docs_hourly",
            "metering_docs_daily",
        ):
            with pytest.raises(QueryNotAllowedError, match="raw metering"):
                scope_query(
                    f"SELECT * FROM {table}", VIEWER, database=DB, test_runs=_runs
                )

    def test_a_rollup_is_limited_by_profile_for_a_scoped_author(self):
        rewritten = scope_query(
            "SELECT * FROM metering_daily",
            SCOPED_AUTHOR,
            database=DB,
            test_runs=_no_runs_lookup,
        )
        assert "'lending'" in rewritten

    @pytest.mark.parametrize(
        "table",
        [
            "rule_validation_summary",
            "rule_validation_details",
            "control_plane_hourly",
            "data_plane_lambda_hourly",
        ],
    )
    def test_a_table_with_no_profile_is_refused_to_a_scoped_caller(self, table):
        with pytest.raises(
            QueryNotAllowedError, match="does not record a configuration"
        ):
            scope_query(
                f"SELECT * FROM {table}",
                SCOPED_AUTHOR,
                database=DB,
                test_runs=_no_runs_lookup,
            )

    def test_rule_validation_is_limited_for_an_unscoped_viewer(self):
        rewritten = scope_query(
            "SELECT * FROM rule_validation_summary",
            VIEWER,
            database=DB,
            test_runs=_runs,
        )
        assert "'run-1'" in rewritten

    def test_a_character_class_in_the_scope_is_refused(self):
        with pytest.raises(QueryNotAllowedError, match="character class"):
            scope_query(
                "SELECT * FROM metering",
                QueryLimits(["uc[12]"], False),
                database=DB,
                test_runs=_runs,
            )

    def test_a_control_character_in_the_scope_is_refused(self):
        with pytest.raises(QueryNotAllowedError, match="cannot be applied"):
            scope_query(
                "SELECT * FROM metering",
                QueryLimits(["a\x01b"], False),
                database=DB,
                test_runs=_runs,
            )

    def test_a_query_too_long_once_limited_is_refused(self, monkeypatch):
        monkeypatch.setattr(query_scope, "MAX_SCOPED_QUERY_BYTES", 100)
        with pytest.raises(QueryNotAllowedError, match="longer than Athena accepts"):
            scope_query(
                "SELECT * FROM metering", SCOPED_VIEWER, database=DB, test_runs=_runs
            )

    def test_a_statement_the_post_check_does_not_accept_is_refused(self, monkeypatch):
        # A wrapper that drops its condition must not reach Athena.
        def unlimited_wrap(exp, table, condition):
            alias = table.args.get("alias") or exp.TableAlias(
                this=exp.to_identifier(table.name, quoted=True)
            )
            inner = table.copy()
            inner.set("alias", None)
            table.replace(exp.Subquery(this=exp.select("*").from_(inner), alias=alias))

        monkeypatch.setattr(query_scope, "_wrap", unlimited_wrap)
        with pytest.raises(QueryNotAllowedError, match="could not be limited"):
            scope_query(
                "SELECT * FROM metering", SCOPED_VIEWER, database=DB, test_runs=_runs
            )

    def test_a_failed_test_run_lookup_runs_nothing(self):
        def failing():
            raise PermissionError("cannot read")

        with pytest.raises(PermissionError):
            scope_query(
                "SELECT * FROM metering", VIEWER, database=DB, test_runs=failing
            )


def test_every_table_the_template_declares_is_in_the_rule_table():
    """The rule table names every reporting table the stack defines, with the
    columns that table actually has."""
    import pathlib

    import yaml

    class _Loader(yaml.SafeLoader):
        pass

    def _any(loader, _suffix, node):
        if isinstance(node, yaml.ScalarNode):
            return loader.construct_scalar(node)
        if isinstance(node, yaml.SequenceNode):
            return loader.construct_sequence(node, deep=True)
        return loader.construct_mapping(node, deep=True)

    _Loader.add_multi_constructor("!", _any)
    root = pathlib.Path(__file__).resolve().parents[6]
    template = yaml.load((root / "template.yaml").read_text(), Loader=_Loader)
    declared = {}
    for resource in template["Resources"].values():
        if resource.get("Type") != "AWS::Glue::Table":
            continue
        table = resource["Properties"]["TableInput"]
        columns = {c["Name"] for c in table["StorageDescriptor"]["Columns"]}
        columns |= {c["Name"] for c in table.get("PartitionKeys") or []}
        declared[table["Name"]] = columns
    assert declared, "no Glue tables found in template.yaml"
    for name, columns in declared.items():
        rule = REPORTING_TABLES.get(name)
        assert rule is not None, f"{name} has no entry in REPORTING_TABLES"
        for column in (rule.profile_column, rule.document_column):
            assert column is None or column in columns, (name, column)
        if rule.holds_documents and rule.document_column is None:
            assert "document_id" not in columns, name
        if rule.profile_column is None:
            assert "config_version" not in columns, name


class TestTheAthenaTool:
    CONFIG = {
        "aws_region": "us-east-1",
        "athena_database": DB,
        "athena_output_location": "s3://results-bucket/athena-results/",
    }

    def _athena(self, mock_boto3):
        athena = MagicMock()
        mock_boto3.client.return_value = athena
        athena.start_query_execution.return_value = {"QueryExecutionId": "q-1"}
        athena.get_query_execution.return_value = {
            "QueryExecution": {"Status": {"State": "FAILED", "StateChangeReason": "x"}}
        }
        return athena

    def _sent(self, athena):
        return athena.start_query_execution.call_args.kwargs["QueryString"]

    @patch("idp_common.agents.analytics.tools.athena_tool.boto3")
    def test_an_admin_query_is_sent_as_written(self, mock_boto3):
        from idp_common.agents.analytics.tools.athena_tool import run_athena_query

        athena = self._athena(mock_boto3)
        run_athena_query('SELECT "v" FROM metering', self.CONFIG)
        assert self._sent(athena) == 'SELECT "v" FROM metering'

    @patch("idp_common.agents.analytics.tools.athena_tool.boto3")
    def test_a_viewer_query_is_sent_limited(self, mock_boto3, monkeypatch):
        from idp_common.agents.analytics.tools.athena_tool import run_athena_query

        athena = self._athena(mock_boto3)
        monkeypatch.setattr(caller_context, "studio_run_submissions", _runs)
        with caller_context.caller_scope(
            {"cognito:groups": ["Viewer"], "sub": "v"}, config_scope=None
        ):
            result = run_athena_query('SELECT "v" FROM metering', self.CONFIG)
        sent = self._sent(athena)
        assert "'run-1'" in sent and "'labels/doc.pdf'" in sent
        assert result["query"] == 'SELECT "v" FROM metering'
        # The fixture's Athena run fails; the agent is told limits were added.
        assert "Row limits" in result["note"]

    @patch("idp_common.agents.analytics.tools.athena_tool.boto3")
    def test_a_scoped_caller_query_is_sent_limited(self, mock_boto3, monkeypatch):
        from idp_common.agents.analytics.tools.athena_tool import run_athena_query

        athena = self._athena(mock_boto3)
        monkeypatch.setattr(
            caller_context, "caller_config_scope", lambda _c: ["lending"]
        )
        monkeypatch.setattr(caller_context, "studio_run_submissions", _no_runs_lookup)
        with caller_context.caller_scope({"cognito:groups": ["Author"], "sub": "a"}):
            run_athena_query('SELECT "v" FROM metering', self.CONFIG)
        assert "IN ('lending')" in self._sent(athena)

    @pytest.mark.parametrize("failure", ["no_caller", "scope_lookup", "test_runs"])
    @patch("idp_common.agents.analytics.tools.athena_tool.boto3")
    def test_unreadable_limits_run_nothing(self, mock_boto3, monkeypatch, failure):
        from idp_common.agents.analytics.tools.athena_tool import run_athena_query

        def refuse(*_a, **_k):
            raise PermissionError("Unauthorized")

        def broken(*_a, **_k):
            raise RuntimeError("DynamoDB unavailable")

        claims = {"cognito:groups": ["Viewer"], "sub": "v"}
        if failure == "no_caller":
            scope = caller_context.caller_scope(None)
        elif failure == "scope_lookup":
            monkeypatch.setattr(caller_context, "caller_config_scope", refuse)
            scope = caller_context.caller_scope(claims)
        else:
            monkeypatch.setattr(caller_context, "studio_run_submissions", broken)
            scope = caller_context.caller_scope(claims, config_scope=None)
        with scope:
            result = run_athena_query('SELECT "v" FROM metering', self.CONFIG)
        assert result["state"] == "NOT_RUN"
        assert "access limits" in result["error"]
        mock_boto3.client.assert_not_called()

    @patch("idp_common.agents.analytics.tools.athena_tool.boto3")
    def test_a_refused_query_runs_nothing(self, mock_boto3):
        from idp_common.agents.analytics.tools.athena_tool import run_athena_query

        with caller_context.caller_scope(
            {"cognito:groups": ["Viewer"]}, config_scope=None
        ):
            result = run_athena_query(
                "SELECT * FROM information_schema.tables", self.CONFIG
            )
        assert result["state"] == "NOT_RUN"
        mock_boto3.client.assert_not_called()


class TestCallerLimits:
    def test_groups_decide_the_test_studio_limit(self):
        for groups, hidden in (
            (["Viewer"], True),
            (["Reviewer"], True),
            (["Author"], False),
            (["Annotator"], False),
            (["Admin"], False),
        ):
            with caller_context.caller_scope(
                {"cognito:groups": groups}, config_scope=None
            ):
                assert caller_context.reporting_limits().hide_test_runs is hidden

    def test_operator_scope_is_unrestricted(self, monkeypatch):
        def no_lookup(*_a, **_k):
            raise AssertionError("an operator's turn looked up a scope or a document")

        monkeypatch.setattr(caller_context, "caller_config_scope", no_lookup)
        monkeypatch.setattr(caller_context, "_tracking_table", no_lookup)
        with caller_context.operator_scope():
            assert caller_context.reporting_limits().unrestricted
            caller_context.authorize_document("run-1/a.pdf")
            caller_context.authorize_stack_wide_read("fetch_recent_records")
            caller_context.authorize_profile("any-profile")
        # The block restores the caller recorded around it (the suite's Admin).
        assert caller_context.current_claims()["cognito:groups"] == ["Admin"]

    def test_a_resolved_scope_is_used_without_a_lookup(self, monkeypatch):
        def no_lookup(*_a, **_k):
            raise AssertionError("a resolved scope was looked up again")

        monkeypatch.setattr(caller_context, "caller_config_scope", no_lookup)
        with caller_context.caller_scope(
            {"cognito:groups": ["Author"]}, config_scope=["lending"]
        ):
            assert caller_context.reporting_limits().config_scope == ["lending"]
            caller_context.authorize_profile("lending")
            with pytest.raises(PermissionError):
                caller_context.authorize_profile("other")

    def test_studio_run_submissions_reads_the_index(self, monkeypatch):
        table = MagicMock()
        pages = {
            "testrun": [
                {"Items": [{"PK": "testrun#run-1"}], "LastEvaluatedKey": {"k": 1}},
                {"Items": [{"PK": "testrun#run-2"}]},
            ],
            "test-document": [
                {"Items": [{"PK": "doc#run-1/a.pdf"}, {"PK": "doc#labels/x.pdf"}]}
            ],
        }

        def query(**kwargs):
            assert kwargs["IndexName"] == "TypeDateIndex"
            item_type = kwargs["KeyConditionExpression"].get_expression()["values"][1]
            return pages[item_type].pop(0)

        table.query.side_effect = query
        monkeypatch.setattr(caller_context, "_tracking_table", lambda: table)
        _backfill(monkeypatch, "SUCCEEDED")
        assert caller_context.studio_run_submissions() == (
            ["run-1", "run-2"],
            ["labels/x.pdf"],
        )


class TestTheRunListCoversTheSharedRule:
    """Every row the shared test-run rule hides is in a list the filter reads.

    ``testrun_documents.has_test_run_marker`` hides a document by its row's own
    markers wherever its key is; the filter reads those documents only from the
    ``test-document`` partition of ``TypeDateIndex``. So the tracking-table writer
    must put every marked row there, or a marked document outside a run's folder
    would be left out of a listing and still be counted in a Viewer's query.
    """

    @pytest.mark.parametrize(
        "markers",
        [
            {"test_set_id": "set-1"},
            {"submission_source": "test-studio"},
            {"submission_source": "pii-anonymizer"},
            {"submission_source": "test-studio", "test_set_id": "set-1"},
            {},
        ],
    )
    def test_a_marked_row_is_written_to_the_partition_the_filter_reads(self, markers):
        from idp_common import testrun_documents
        from idp_common.dynamodb.service import DocumentDynamoDBService
        from idp_common.models import Document, Status

        document = Document(
            id="labels/a.pdf",
            input_key="labels/a.pdf",
            status=Status.QUEUED,
            initial_event_time="2026-12-01T00:00:00Z",
            **markers,
        )
        service = DocumentDynamoDBService.__new__(DocumentDynamoDBService)
        item = service._document_to_create_item(document)

        listed = item["ItemType"] == caller_context.TEST_DOCUMENT_ITEM_TYPE
        assert listed is testrun_documents.has_test_run_marker(item)

    def test_the_item_types_are_the_writers(self):
        from idp_common.dynamodb import service

        assert caller_context.TEST_RUN_ITEM_TYPE == service.ITEM_TYPE_TEST_RUN
        assert caller_context.TEST_DOCUMENT_ITEM_TYPE == (
            service.ITEM_TYPE_TEST_DOCUMENT
        )


def _backfill(monkeypatch, *statuses):
    """The backfill state machine's newest execution, as ListExecutions returns it."""
    monkeypatch.setenv(caller_context.INDEX_BACKFILL_STATE_MACHINE_ENV, "arn:sm")
    sfn = MagicMock()
    sfn.list_executions.return_value = {
        "executions": [{"status": status} for status in statuses]
    }
    monkeypatch.setattr(caller_context, "_sfn", lambda: sfn)
    return sfn


@pytest.fixture(autouse=True)
def _fresh_run_cache():
    caller_context._STUDIO_RUNS_CACHE.clear()
    yield
    caller_context._STUDIO_RUNS_CACHE.clear()


class TestTheRunListIsReadOnlyWhenComplete:
    def _table(self, monkeypatch):
        table = MagicMock()
        table.query.return_value = {"Items": [{"PK": "testrun#run-1"}]}
        monkeypatch.setattr(caller_context, "_tracking_table", lambda: table)
        return table

    @pytest.mark.parametrize("status", ["RUNNING", "FAILED", "TIMED_OUT", "ABORTED"])
    def test_an_unfinished_or_failed_backfill_refuses(self, monkeypatch, status):
        table = self._table(monkeypatch)
        _backfill(monkeypatch, status)
        with pytest.raises(caller_context.StudioRunsUnavailable):
            caller_context.studio_run_submissions()
        table.query.assert_not_called()

    def test_no_way_to_check_refuses(self, monkeypatch):
        self._table(monkeypatch)
        monkeypatch.delenv(
            caller_context.INDEX_BACKFILL_STATE_MACHINE_ENV, raising=False
        )
        with pytest.raises(caller_context.StudioRunsUnavailable):
            caller_context.studio_run_submissions()

    @pytest.mark.parametrize("statuses", [("SUCCEEDED",), ()])
    def test_a_finished_or_never_needed_backfill_reads_the_index(
        self, monkeypatch, statuses
    ):
        self._table(monkeypatch)
        sfn = _backfill(monkeypatch, *statuses)
        assert caller_context.studio_run_submissions() == (["run-1"], [])
        sfn.list_executions.assert_called_once_with(
            stateMachineArn="arn:sm", maxResults=1
        )

    def test_a_complete_read_is_reused_for_the_ttl_only(self, monkeypatch):
        table = self._table(monkeypatch)
        _backfill(monkeypatch, "SUCCEEDED")
        clock = [1000.0]
        monkeypatch.setattr("time.monotonic", lambda: clock[0])
        caller_context.studio_run_submissions()
        caller_context.studio_run_submissions()
        assert table.query.call_count == 2  # one read: two item types
        clock[0] += caller_context.STUDIO_RUNS_CACHE_TTL_SECONDS + 1
        caller_context.studio_run_submissions()
        assert table.query.call_count == 4

    def test_a_refusal_is_not_cached(self, monkeypatch):
        table = self._table(monkeypatch)
        _backfill(monkeypatch, "RUNNING")
        with pytest.raises(caller_context.StudioRunsUnavailable):
            caller_context.studio_run_submissions()
        _backfill(monkeypatch, "SUCCEEDED")
        assert caller_context.studio_run_submissions() == (["run-1"], [])
        assert table.query.call_count == 2

    @patch("idp_common.agents.analytics.tools.athena_tool.boto3")
    def test_the_tool_says_why_and_runs_nothing(self, mock_boto3, monkeypatch):
        from idp_common.agents.analytics.tools.athena_tool import run_athena_query

        self._table(monkeypatch)
        _backfill(monkeypatch, "RUNNING")
        with caller_context.caller_scope(
            {"cognito:groups": ["Viewer"]}, config_scope=None
        ):
            result = run_athena_query(
                'SELECT "v" FROM metering', {"athena_database": DB}
            )
        assert result["state"] == "NOT_RUN"
        assert "still being prepared" in result["error"]
        mock_boto3.client.assert_not_called()


#: Exactly the code that records the operator as a turn's caller (the test asserts
#: equality, so this is the expected set, not a carve-out): the SDK's chat, which
#: `idp-cli chat` is built on, and the manual agent scripts, all of which run in the operator's own
#: process with the operator's own AWS credentials. Each reason is that file's own.
OPERATOR_SCOPE_CALLERS = {
    # IDPClient.chat: the SDK's chat, run with the caller's boto3 credentials.
    # `idp-cli chat` streams through it (`client.chat.stream_message`), so it
    # records nothing itself.
    "lib/idp_sdk/idp_sdk/_core/chat_processor.py",
    # A developer's script that builds the Analytics agent and asks it one question
    # from the command line, with the developer's own credentials.
    "lib/idp_common_pkg/manual_tests/agents/test_analytics.py",
    # A developer's script that sends questions to the orchestrator and its
    # sub-agents from the command line, with the developer's own credentials.
    "lib/idp_common_pkg/manual_tests/agents/test_orchestrator_with_subagents.py",
    # A developer's script that streams one orchestrator turn and prints its events,
    # with the developer's own credentials.
    "lib/idp_common_pkg/manual_tests/agents/test_streaming_events.py",
}


def test_operator_scope_is_used_only_by_the_operators_own_chat():
    """No component serving a signed-in user records the operator as its caller.

    Every tracked Python file outside the tests is read, so a new caller anywhere
    fails here rather than in a directory nobody listed.
    """
    import pathlib
    import subprocess

    root = pathlib.Path(__file__).resolve().parents[6]
    if not (root / ".git").exists():
        pytest.skip("needs a git checkout to list the tracked files")
    files = subprocess.run(
        ["git", "ls-files", "*.py"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    users = {
        path
        for path in files
        if "/tests/" not in f"/{path}"
        and not path.endswith("agents/common/caller_context.py")
        and "operator_scope(" in (root / path).read_text(errors="ignore")
    }
    assert users == OPERATOR_SCOPE_CALLERS
