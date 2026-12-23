# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The predicate that leaves metering's Lambda rows out of an all-in total.

Per-document metering holds the pipeline Lambdas' own compute, which
``data_plane_lambda_hourly`` prices as well, so a total adding both hourly tables
to metering cost must exclude those rows from the metering side. Every place that
publishes the predicate is read here and the predicate it states is RUN against
rows built the way the writer builds them: ``calculate_lambda_metering`` produces
the metering keys, ``iter_metering_rows`` splits them into the ``context`` and
``service_api`` columns ``SaveReportingData`` writes, and ``metering_hourly`` is
the rollup's ``GROUP BY service_api, unit`` over raw ``metering``, which drops
``context``. SQLite's ``LIKE`` has Athena's ``%`` and ``_`` wildcards and no
default escape character, and ``case_sensitive_like`` makes it case-sensitive as
Athena's is, so a mis-cased pattern fails here as it would there.
"""

from __future__ import annotations

import re
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from idp_common.agents.analytics import schema_provider
from idp_common.reporting.pricing import iter_metering_rows
from idp_common.utils.lambda_metering import calculate_lambda_metering

_REPO = Path(__file__).resolve().parents[6]

#: The predicate the docs carried before, which matched none of the Lambda rows.
_OLD_PATTERN = "%/lambda/%"

#: ``service_api NOT LIKE '<p>'``, ``"service_api" NOT LIKE '<p>'`` and the
#: rollup docstring's "exclude ``service_api LIKE '<p>'``".
_PREDICATE = re.compile(
    r"\"?service_api\"?\s+(?:NOT\s+)?LIKE\s+'([^']*lambda[^']*)'", re.IGNORECASE
)


def _metering() -> dict:
    """One document's metering, with the shapes the pipeline writes."""
    metering = {}
    for step in ("OCR", "Classification", "Extraction"):
        metering.update(
            calculate_lambda_metering(
                step, SimpleNamespace(memory_limit_in_mb=1024), time.time() - 2
            )
        )
    metering.update(
        {
            # LambdaHook OCR: an external provider's cost, which must be kept.
            "OCR/lambda_hook/GENAIIDP-mistral-ocr-hook": {"invocations": 1},
            "OCR/textract/analyze_document-Layout": {"pages": 2},
            "Extraction/bedrock/us.anthropic.claude-sonnet-5": {"inputTokens": 900},
        }
    )
    return metering


def _tables() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.execute("PRAGMA case_sensitive_like = ON")
    db.execute(
        "CREATE TABLE metering (context TEXT, service_api TEXT, unit TEXT, value REAL)"
    )
    db.executemany(
        "INSERT INTO metering VALUES (?, ?, ?, ?)",
        list(iter_metering_rows(_metering())),
    )
    # The rollup selects m.service_api and m.unit, unchanged, and drops context.
    db.execute(
        "CREATE TABLE metering_hourly AS SELECT service_api, unit, SUM(value) AS sum_value "
        "FROM metering GROUP BY service_api, unit"
    )
    return db


def _kept(pattern: str, table: str) -> set:
    rows = _tables().execute(
        f"SELECT service_api FROM {table} WHERE service_api NOT LIKE ?",  # nosec B608
        (pattern,),
    )
    return {r[0] for r in rows}


_LAMBDA_ROWS = {"lambda/requests", "lambda/duration"}
_OTHER_ROWS = {
    "lambda_hook/GENAIIDP-mistral-ocr-hook",
    "textract/analyze_document-Layout",
    "bedrock/us.anthropic.claude-sonnet-5",
}


def _agent_prompt() -> str:
    from idp_common.agents.analytics.agent import create_analytics_agent

    with (
        patch(
            "idp_common.agents.analytics.config.load_python_plot_generation_examples",
            return_value="",
        ),
        patch(
            "idp_common.agents.common.config.load_result_format_description",
            return_value="",
        ),
        patch("idp_common.agents.analytics.agent.strands.Agent") as agent,
    ):
        create_analytics_agent(
            {
                "aws_region": "us-east-1",
                "athena_database": "db",
                "athena_output_location": "s3://b/r/",
            },
            MagicMock(),
        )
    return agent.call_args.kwargs["system_prompt"]


def _source(name: str) -> str:
    """The text one publisher of the predicate shows, read when a test runs."""
    if name == "agent prompt":
        return _agent_prompt()
    if name == "rollup description":
        return schema_provider.get_rollup_tables_description()
    if name == "database overview":
        stub = MagicMock()
        stub.classes = []
        return schema_provider.get_database_overview(config=stub)
    return (_REPO / name).read_text(encoding="utf-8")


_SOURCES = (
    "agent prompt",
    "rollup description",
    "database overview",
    "docs/reporting-sql-layer.md",
    "docs/reporting-database.md",
    "src/lambda/data_mart_rollup/index.py",
)


@pytest.mark.unit
def test_the_rows_have_the_shapes_the_writer_stores():
    """``service_api`` holds no context prefix: the key splits at its first ``/``."""
    rows = {r[0] for r in _tables().execute("SELECT service_api FROM metering")}
    assert rows == _LAMBDA_ROWS | _OTHER_ROWS
    contexts = _tables().execute(
        "SELECT DISTINCT context FROM metering WHERE service_api LIKE 'lambda/%'"
    )
    assert {r[0] for r in contexts} == {"OCR", "Classification", "Extraction"}


@pytest.mark.unit
@pytest.mark.parametrize("table", ["metering", "metering_hourly"])
def test_the_old_predicate_excludes_nothing(table):
    """Why the predicate changed: with no context prefix there is no ``/`` before
    ``lambda``, so the Lambda rows stayed in the total."""
    assert _kept(_OLD_PATTERN, table) == _LAMBDA_ROWS | _OTHER_ROWS


@pytest.mark.unit
@pytest.mark.parametrize("source", _SOURCES)
@pytest.mark.parametrize("table", ["metering", "metering_hourly"])
def test_each_published_predicate_excludes_exactly_the_lambda_rows(source, table):
    patterns = set(_PREDICATE.findall(_source(source)))
    assert patterns, f"{source} states no service_api LIKE predicate"
    for pattern in patterns:
        assert _kept(pattern, table) == _OTHER_ROWS, (source, pattern)
