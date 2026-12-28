# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A stand-in tracking table holding Test Studio run records, for routing tests."""

from __future__ import annotations

from typing import Iterable, Optional

from idp_common.review_queues import routing
from idp_common.testrun_documents import TEST_RUN_PK_PREFIX

TRACKING = "tracking-table"


class RunTable:
    """Answers ``get_item`` for ``testrun#<id>`` records; counts every read."""

    def __init__(self, runs: Iterable[str] = (), error: Optional[Exception] = None):
        self.runs = set(runs)
        self.error = error
        self.reads: list[str] = []

    def get_item(self, Key, **kwargs):  # noqa: N803 - boto3's spelling
        pk = Key["PK"]
        self.reads.append(pk)
        if self.error is not None:
            raise self.error
        assert pk.startswith(TEST_RUN_PK_PREFIX), f"read a document row {pk}"
        if pk[len(TEST_RUN_PK_PREFIX) :] in self.runs:
            return {"Item": {"PK": pk}}
        return {}


def use_tracking_table(monkeypatch, table: RunTable) -> RunTable:
    """Route with ``table`` as the stack's tracking table and an empty memo."""
    monkeypatch.setenv("TRACKING_TABLE", TRACKING)
    monkeypatch.setitem(routing._TRACKING_TABLES, TRACKING, table)
    monkeypatch.setattr(routing, "_RUN_RECORDS", {})
    return table
