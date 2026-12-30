# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Limit the Analytics agent's SQL to the reporting rows the caller may read.

The reporting database holds a row for every document the stack processed,
whatever its configuration profile, Test Studio runs' documents included, and the
agent's Athena tool runs with the processor's role, which can read all of it. The
document APIs limit a signed-in user to the documents of the profiles in their
``allowedConfigVersions`` and leave out Test Studio run documents for a role
without Test Studio. This module applies the same two limits to every query the
agent writes, in code, before Athena is called:

1. The statement is parsed with sqlglot's Athena (Trino) dialect. Exactly one
   ``SELECT`` query is accepted, which may use ``WITH``, joins, subqueries and set
   operations; anything else is refused.
2. Every reference to a reporting table is resolved lexically (a ``WITH`` name is
   not a table) and replaced by a subquery over that table that keeps only the rows
   the caller may read: ``(SELECT * FROM <table> WHERE <limit>) AS <alias>``. The
   rest of the statement is unchanged, so joins, aggregates and column references
   resolve as they did.
3. The statement Athena receives is the one sqlglot generates from the rewritten
   tree, not the model's text with substitutions. A part of the model's text that
   sqlglot did not read as SQL (a comment, say) is therefore not sent at all, so
   there is no second reading of the query for a table reference to hide in. The
   generated statement is parsed again and every table reference in it must be
   inside a wrapper carrying its limit, or the query is refused.

The limits per table come from :data:`REPORTING_TABLES`, which names, for each
table the stack defines, the column holding the document's configuration profile
and the column holding the document's key. A row's profile must be in the caller's
scope; a row whose document a Test Studio run submitted (its key is under a run's
``<run_id>/`` prefix, or it is a test-run document by its tracking row) is dropped
for a caller without Test Studio. A table with no column for a limit the caller
needs is refused to that caller rather than read unfiltered. Any table not listed,
including ``information_schema`` and any other database, is refused.

**Everything fails closed.** A statement that does not parse, is not one read-only
query, names a table not listed here, uses a table clause the rewrite does not
handle (``TABLESAMPLE``, time travel), or produces a statement the post-check does
not accept is refused with :class:`QueryNotAllowedError`, and nothing is run. A
caller whose limits cannot be read is refused by :mod:`caller_context` before this
module is reached. A caller with no limits (an unscoped Admin or Author) is not
rewritten at all: their statement runs as written.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from idp_common.config_scope import STRICT_UNSCOPED_DENY, is_pattern
from idp_common.reporting.document_objects import (
    TEST_RUN_ID_FOLDER_PATTERN as _TEST_RUN_ID_FOLDER_PATTERN,
)

from .query_validation import QueryNotAllowedError

logger = logging.getLogger(__name__)

DIALECT = "athena"

#: The catalog Athena reads the reporting database from.
DEFAULT_CATALOG = "awsdatacatalog"

#: Athena refuses a query string longer than 262,144 bytes; the limits add a list of
#: profile names and Test Studio run ids, so a rewritten query is kept well inside it.
MAX_SCOPED_QUERY_BYTES = 200_000

#: Profile names are letters, digits, ``-``, ``_`` and ``.``; a scope entry is
#: rendered as a SQL literal only when it is made of characters a SQL literal holds
#: unambiguously. The glob characters are handled separately.
_LIKE_ESCAPE = "\\"


@dataclass(frozen=True)
class TableRule:
    """How one reporting table is limited.

    ``profile_column``: the column holding the configuration profile the row's
    document was processed under, or ``None`` when the table has none.
    ``document_column``: the column holding the row's document key, or ``None``.
    ``holds_documents``: whether the table's rows are about documents at all; the
    stack's own Lambda cost tables are not, so they hold no Test Studio rows.
    """

    profile_column: Optional[str]
    document_column: Optional[str]
    holds_documents: bool = True


_DOCUMENT_ROW = TableRule(
    profile_column="config_version", document_column="document_id"
)
_PROFILE_ROLLUP = TableRule(profile_column="config_version", document_column=None)
_OPERATIONAL = TableRule(
    profile_column=None, document_column=None, holds_documents=False
)

#: Every table of the reporting database the agent may read, and how each is
#: limited. The columns are the ones ``template.yaml`` declares for each
#: ``AWS::Glue::Table`` (and ``save_reporting_data`` writes for the two tables it
#: creates at run time). ``test_query_scope.py::
#: test_every_table_the_template_declares_is_in_the_rule_table`` checks the
#: template's tables against this one; the two run-time tables are outside it.
REPORTING_TABLES: Dict[str, TableRule] = {
    "document_evaluations": _DOCUMENT_ROW,
    "section_evaluations": _DOCUMENT_ROW,
    "attribute_evaluations": _DOCUMENT_ROW,
    "metering": _DOCUMENT_ROW,
    # A review row's queue profile is the document's configuration profile
    # (review_queues.routing: ``document.config_version``).
    "document_reviews": TableRule(
        profile_column="profile", document_column="document_id"
    ),
    # Rollups aggregate many documents into one row, so a Test Studio run's
    # documents cannot be taken out of them.
    "metering_hourly": _PROFILE_ROLLUP,
    "metering_daily": _PROFILE_ROLLUP,
    "metering_docs_hourly": _PROFILE_ROLLUP,
    "metering_docs_daily": _PROFILE_ROLLUP,
    # The stack's own Lambda cost, per function: no document and no profile.
    "control_plane_hourly": _OPERATIONAL,
    "data_plane_lambda_hourly": _OPERATIONAL,
    # Created at run time by save_reporting_data; they record the document but not
    # its profile.
    "rule_validation_summary": TableRule(
        profile_column=None, document_column="document_id"
    ),
    "rule_validation_details": TableRule(
        profile_column=None, document_column="document_id"
    ),
}

#: Tables the reporting crawler creates, one per document class, named with this
#: prefix. save_reporting_data writes ``document_id`` and ``config_version`` on
#: every row; a table missing either column fails in Athena rather than returning
#: unfiltered rows, because the limit names the column.
REPORTING_TABLE_PREFIXES: Dict[str, TableRule] = {
    "document_sections_": _DOCUMENT_ROW,
}

#: Table expression arguments the rewrite carries over. Any other (a sample, a
#: time-travel version, a parenthesised join attached to the table) is refused.
_TABLE_ARGS_KEPT = frozenset({"this", "db", "catalog", "alias"})


def rule_for(table_name: str) -> Optional[TableRule]:
    """The :class:`TableRule` for ``table_name`` (case-insensitive), or ``None``."""
    name = table_name.lower()
    if name in REPORTING_TABLES:
        return REPORTING_TABLES[name]
    for prefix, rule in REPORTING_TABLE_PREFIXES.items():
        if name.startswith(prefix) and len(name) > len(prefix):
            return rule
    return None


@dataclass(frozen=True)
class QueryLimits:
    """The limits to apply. ``config_scope`` is ``None`` for unrestricted."""

    config_scope: Optional[Sequence[str]]
    hide_test_runs: bool

    @property
    def unrestricted(self) -> bool:
        return self.config_scope is None and not self.hide_test_runs


#: Returns ``(run_ids, document_keys)``; see ``caller_context.studio_run_submissions``.
StudioRunLookup = Callable[[], Tuple[List[str], List[str]]]


def _sqlglot():
    try:
        import sqlglot
        from sqlglot import exp
        from sqlglot.optimizer.scope import traverse_scope
    except ImportError as e:  # pragma: no cover - packaging defect
        raise QueryNotAllowedError(
            "The query cannot be checked against your access limits on this "
            "deployment, so it was not run."
        ) from e
    return sqlglot, exp, traverse_scope


# --- the limit predicates -----------------------------------------------------


def _glob_to_like(entry: str) -> str:
    """A scope glob (``*``, ``?``) as a SQL ``LIKE`` pattern with ``\\`` escapes."""
    if "[" in entry:
        raise QueryNotAllowedError(
            "Your configuration scope contains a pattern with a character class "
            "([...]), which cannot be applied to a query, so the query was not run. "
            "Ask an administrator to replace it with * or ? patterns."
        )
    out = []
    for char in entry:
        if char == "*":
            out.append("%")
        elif char == "?":
            out.append("_")
        elif char in ("%", "_", _LIKE_ESCAPE):
            out.append(_LIKE_ESCAPE + char)
        else:
            out.append(char)
    return "".join(out)


def _scope_entries(scope: Sequence[str]) -> Tuple[List[str], List[str]]:
    """Split a scope into exact names and ``LIKE`` patterns.

    The strict-isolation sentinel matches no profile, so it contributes nothing; an
    entry holding a control character cannot be a profile name and is refused
    rather than rendered.
    """
    names: List[str] = []
    patterns: List[str] = []
    for raw in scope:
        entry = str(raw)
        if not entry.strip() or entry == STRICT_UNSCOPED_DENY:
            continue
        if any(ord(char) < 32 or ord(char) == 127 for char in entry):
            raise QueryNotAllowedError(
                "Your configuration scope holds an entry that cannot be applied to a "
                "query, so the query was not run."
            )
        if is_pattern(entry):
            patterns.append(_glob_to_like(entry))
        else:
            names.append(entry)
    return names, patterns


def _profile_condition(exp, column: str, scope: Sequence[str]):
    """``column`` names a profile the scope allows, as ``config_scope.scope_allows``
    decides: exact names, ``*``/``?`` globs, and never an empty or missing name."""
    names, patterns = _scope_entries(scope)
    col = exp.column(column, quoted=True)
    alternatives = []
    if names:
        alternatives.append(col.copy().isin(*[exp.Literal.string(n) for n in names]))
    for pattern in patterns:
        alternatives.append(
            exp.Escape(
                this=exp.Like(this=col.copy(), expression=exp.Literal.string(pattern)),
                expression=exp.Literal.string(_LIKE_ESCAPE),
            )
        )
    if not alternatives:
        return exp.false()
    return exp.and_(
        exp.NEQ(this=col.copy(), expression=exp.Literal.string("")),
        exp.paren(exp.or_(*alternatives)) if len(alternatives) > 1 else alternatives[0],
    )


#: The shape of a Test Studio run id: ``<test set name>-YYYYMMDD-HHMMSS``, the form
#: the test runner gives every run (``_test_run_id`` in ``test_runner``;
#: ``test_query_scope.py`` holds the two together). A run's documents are stored
#: under ``<run id>/``, and their reporting rows keep that key after the run is
#: deleted, when the run is no longer in the run list. So a row whose first folder
#: has this shape is left out too, whether or not its run still exists. A folder an
#: upload happens to give the same shape is left out with it, which only withholds.
#: The batch ids the SDK and CLI generate end in a random suffix and do not match.
#: Deleting a run also deletes its reporting objects
#: (``idp_common.reporting.document_objects``, where the pattern is defined); this
#: filter stays for rows written before that, and for any deletion that failed.
TEST_RUN_ID_FOLDER_PATTERN = _TEST_RUN_ID_FOLDER_PATTERN


def _test_run_condition(exp, column: str, run_ids: List[str], keys: List[str]):
    """``column``'s document was not submitted by a Test Studio run. A row with no
    document key is left out.

    Three tests, each of which leaves a row out: its first folder is a listed run's
    id, its first folder has the run-id shape (:data:`TEST_RUN_ID_FOLDER_PATTERN`,
    which also covers a run since deleted), or its key is a listed test-run
    document's.
    """
    doc = exp.column(column, quoted=True)
    has_folder = exp.GT(
        this=exp.func("strpos", doc.copy(), exp.Literal.string("/")),
        expression=exp.Literal.number(0),
    )
    first_folder = exp.func(
        "split_part", doc.copy(), exp.Literal.string("/"), exp.Literal.number(1)
    )
    conditions = []
    if run_ids:
        under_run = exp.and_(
            has_folder.copy(),
            first_folder.copy().isin(*[exp.Literal.string(r) for r in run_ids]),
        )
        conditions.append(exp.not_(exp.paren(under_run)))
    run_shaped = exp.and_(
        has_folder.copy(),
        exp.RegexpLike(
            this=first_folder.copy(),
            expression=exp.Literal.string(TEST_RUN_ID_FOLDER_PATTERN),
        ),
    )
    conditions.append(exp.not_(exp.paren(run_shaped)))
    if keys:
        conditions.append(
            exp.not_(doc.copy().isin(*[exp.Literal.string(k) for k in keys]))
        )
    return exp.and_(exp.Is(this=doc.copy(), expression=exp.null()).not_(), *conditions)


class _Limiter:
    """Builds, once per query, the ``WHERE`` condition each table needs."""

    def __init__(self, exp, limits: QueryLimits, test_runs: StudioRunLookup):
        self._exp = exp
        self._limits = limits
        self._test_runs = test_runs
        self._runs: Optional[Tuple[List[str], List[str]]] = None

    def _studio(self) -> Tuple[List[str], List[str]]:
        if self._runs is None:
            run_ids, keys = self._test_runs()
            self._runs = (list(run_ids), list(keys))
        return self._runs

    def condition(self, table: str, rule: TableRule):
        exp = self._exp
        parts = []
        if self._limits.config_scope is not None:
            if rule.profile_column is None:
                raise QueryNotAllowedError(
                    f"The table {table} does not record a configuration profile, so "
                    "it cannot be limited to the profiles you have access to and is "
                    "not available to you."
                    + (
                        " Use the document-level tables (metering, "
                        "document_evaluations, document_sections_*) instead."
                        if rule.holds_documents
                        else ""
                    )
                )
            parts.append(
                _profile_condition(exp, rule.profile_column, self._limits.config_scope)
            )
        if self._limits.hide_test_runs and rule.holds_documents:
            if rule.document_column is None:
                raise QueryNotAllowedError(
                    f"The table {table} totals rows across documents, Test Studio "
                    "runs' documents included, which are not available to your role. "
                    "Query the raw metering table instead (filter on its date and "
                    "hour partitions)."
                )
            run_ids, keys = self._studio()
            parts.append(_test_run_condition(exp, rule.document_column, run_ids, keys))
        if not parts:
            return None
        return exp.and_(*parts) if len(parts) > 1 else parts[0]


# --- reading the statement ----------------------------------------------------


def _parse_one_query(sqlglot, exp, sql: str):
    try:
        statements = sqlglot.parse(sql, read=DIALECT)
    except Exception as e:  # sqlglot.errors.ParseError / TokenError
        logger.info(f"Analytics query did not parse: {e}")
        raise QueryNotAllowedError(
            "The query could not be parsed as Athena SQL, so it could not be limited "
            "to the data you have access to and was not run. Simplify it and try "
            "again."
        ) from e
    statements = [s for s in statements if s is not None]
    if len(statements) != 1:
        raise QueryNotAllowedError("Send exactly one SQL statement per query.")
    tree = statements[0]
    if not isinstance(tree, exp.Query):
        raise QueryNotAllowedError(
            "Only a single SELECT query (optionally starting with WITH) can be run "
            "with your access limits; SHOW, DESCRIBE and other statements are not "
            "available. Use get_table_info for table schemas."
        )
    refused = (
        exp.DML,
        exp.DDL,
        exp.Command,
        exp.Into,
        exp.Describe,
    )
    for node in tree.walk():
        if isinstance(node, refused):
            raise QueryNotAllowedError(
                "Only a single read-only SELECT query can be run; this one contains "
                f"a {type(node).__name__.upper()} clause."
            )
    return tree


def _classify_tables(exp, traverse_scope, tree):
    """Every table reference in ``tree``: ``(real_tables, cte_reference_count)``.

    A reference is to a ``WITH`` query when its name is a ``WITH`` name visible in
    its scope; every other reference is to a real table. A reference sqlglot's
    scope walk does not reach is refused, since it can be neither limited nor
    shown to be a ``WITH`` name.
    """
    real = []
    seen = set()
    for scope in traverse_scope(tree):
        cte_names = {name.lower() for name in scope.cte_sources}
        for table in scope.tables:
            seen.add(id(table))
            if (
                not table.args.get("db")
                and not table.args.get("catalog")
                and (table.name.lower() in cte_names)
            ):
                continue
            real.append(table)
    for table in tree.find_all(exp.Table):
        if id(table) not in seen:
            raise QueryNotAllowedError(
                "The query has a table reference that could not be resolved, so it "
                "was not run."
            )
    return real


def _check_cte_names(exp, tree):
    """A ``WITH`` name may not be a reporting table's, so a name never means a
    table in one place and a ``WITH`` query in another."""
    for cte in tree.find_all(exp.CTE):
        name = cte.alias_or_name
        if rule_for(name) is not None or name.lower() == "information_schema":
            raise QueryNotAllowedError(
                f"A WITH query cannot be named {name}, which is the name of a "
                "reporting table. Give it another name."
            )


def _table_rule(table, database: str) -> TableRule:
    name = table.name
    db = table.args.get("db")
    catalog = table.args.get("catalog")
    label = ".".join(p.name for p in table.parts) or "a table function"
    if not name or len(table.parts) > 3:
        raise QueryNotAllowedError(
            f"The query reads {label}, which is not a reporting table."
        )
    if db is not None and db.name.lower() != (database or "").lower():
        raise QueryNotAllowedError(
            f"The query reads {label}; only the reporting database's tables can be "
            "queried."
        )
    if catalog is not None and catalog.name.lower() != DEFAULT_CATALOG:
        raise QueryNotAllowedError(
            f"The query reads {label}; only the reporting database's tables can be "
            "queried."
        )
    rule = rule_for(name)
    if rule is None:
        raise QueryNotAllowedError(
            f"The query reads {label}, which is not one of the reporting tables, so "
            "it cannot be limited to the data you have access to and was not run."
        )
    extra = sorted(k for k, v in table.args.items() if v and k not in _TABLE_ARGS_KEPT)
    if extra:
        raise QueryNotAllowedError(
            f"The query reads {label} with a clause ({', '.join(extra)}) that cannot "
            "be combined with your access limits. Remove it and try again."
        )
    return rule


def _wrap(exp, table, condition):
    """Replace ``table`` with ``(SELECT * FROM table WHERE condition) AS alias``.

    The alias is the table's own, or its name when it has none, so a column
    qualified by either still resolves.
    """
    alias = table.args.get("alias")
    inner = table.copy()
    inner.set("alias", None)
    select = exp.select("*").from_(inner).where(condition)
    if alias is None:
        alias = exp.TableAlias(this=exp.to_identifier(table.name, quoted=True))
    else:
        alias = alias.copy()
    table.replace(exp.Subquery(this=select, alias=alias))


def _verify(
    sqlglot,
    exp,
    traverse_scope,
    sql: str,
    expected: Dict[str, Optional[str]],
    wrapped: int,
) -> None:
    """Re-read the statement about to be sent, and refuse it unless every table
    reference that needs a limit is the ``FROM`` of a wrapper whose ``WHERE`` is
    that table's limit, and there are as many of them as the rewrite produced.

    ``expected`` maps each table name the rewrite planned to its limit's SQL, or
    ``None`` for a table that needs none for this caller; such a table may appear
    in any shape, including inside a subquery of the model's own.
    """
    tree = _parse_one_query(sqlglot, exp, sql)
    limited = 0
    for table in _classify_tables(exp, traverse_scope, tree):
        name = table.name.lower()
        if name not in expected:
            raise _not_limited()
        if expected[name] is None:
            continue
        select = table.parent.parent if table.parent else None
        ok = (
            isinstance(table.parent, exp.From)
            and isinstance(select, exp.Select)
            and isinstance(select.parent, exp.Subquery)
            and [type(e) for e in select.expressions] == [exp.Star]
            and not any(
                select.args.get(k)
                for k in (
                    "joins",
                    "laterals",
                    "group",
                    "having",
                    "qualify",
                    "order",
                    "limit",
                    "offset",
                    "with",
                    "distinct",
                )
            )
            and select.args.get("where") is not None
        )
        if not ok or select.args["where"].this.sql(dialect=DIALECT) != expected[name]:
            raise _not_limited()
        limited += 1
    if limited != wrapped:
        raise _not_limited()


def _not_limited() -> QueryNotAllowedError:
    logger.error(
        "Refused an analytics query: the rewritten statement did not carry the "
        "expected limit on every table reference."
    )
    return QueryNotAllowedError(
        "The query could not be limited to the data you have access to, so it "
        "was not run. Simplify it and try again."
    )


def scope_query(
    sql: str,
    limits: QueryLimits,
    *,
    database: str,
    test_runs: StudioRunLookup,
) -> str:
    """Return ``sql`` limited to the rows ``limits`` allows, or refuse it.

    ``sql`` must already have passed ``validate_read_only_query``. An unrestricted
    caller's statement is returned unchanged. ``test_runs`` is consulted only when
    a table the query reads needs the Test Studio limit.
    """
    if limits.unrestricted:
        return sql
    sqlglot, exp, traverse_scope = _sqlglot()
    tree = _parse_one_query(sqlglot, exp, sql)
    _check_cte_names(exp, tree)
    tables = _classify_tables(exp, traverse_scope, tree)
    limiter = _Limiter(exp, limits, test_runs)
    planned = []
    for table in tables:
        rule = _table_rule(table, database)
        planned.append((table, limiter.condition(table.name.lower(), rule)))
    expected: Dict[str, Optional[str]] = {}
    wrapped = 0
    for table, condition in planned:
        name = table.name.lower()
        if condition is None:
            # Nothing to limit for this caller (an unscoped Viewer reading the
            # stack's Lambda cost); the table is read as written.
            expected[name] = None
            continue
        # A table's limit depends only on its rule, so every reference to one
        # table carries the same condition.
        expected[name] = condition.sql(dialect=DIALECT)
        wrapped += 1
        _wrap(exp, table, condition)
    rewritten = tree.sql(dialect=DIALECT, comments=False)
    if len(rewritten.encode("utf-8")) > MAX_SCOPED_QUERY_BYTES:
        raise QueryNotAllowedError(
            "With your access limits applied the query is longer than Athena "
            "accepts, because of the number of configuration profiles or Test "
            "Studio documents the limits name, so it was not run. Report this to "
            "an administrator."
        )
    _verify(sqlglot, exp, traverse_scope, rewritten, expected, wrapped)
    return rewritten
