# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Legacy Skip All Reviews records ``skip_all`` in the document history."""

import pytest

from idp_common.document_history import DocumentHistoryStore
from tests.unit.document_history._table import history_items

from .test_legacy_skip import KEY, TABLE, _row, _seed, _skip, table  # noqa: F401


@pytest.mark.unit
def test_skip_all_recorded_with_history_id(table):  # noqa: F811
    _seed(table, HITLStatus="Review Pending", HITLTriggered=True, ExpiresAfter=7)
    _skip(table, reason="Duplicate document", history=DocumentHistoryStore(TABLE))
    [record] = _row(table)["HITLReviewHistory"]
    (item,) = history_items(table, KEY)
    assert item["Event"] == "skip_all" and item["SourceId"] == record["historyId"]
    assert item["Actor"] == "bob@x"
    assert item["Details"]["reason"] == "Duplicate document"
    assert sorted(item["Details"]["skipped_sections"]) == ["1", "2"]
    assert int(item["ExpiresAfter"]) == 7


@pytest.mark.unit
def test_refused_skip_records_nothing(table):  # noqa: F811
    _seed(table, HITLStatus="Review Skipped", HITLTriggered=True)
    with pytest.raises(Exception):
        _skip(table, history=DocumentHistoryStore(TABLE))
    assert history_items(table, KEY) == []
