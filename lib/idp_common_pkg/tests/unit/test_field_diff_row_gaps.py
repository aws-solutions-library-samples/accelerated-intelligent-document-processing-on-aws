# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``field_diff.row_gaps``: the rows of two lists not matched by content, by gap.

The apply-review merge reads the gaps to tell a row removed or added (one side
empty) and rows changed in place (the same number each side) from a gap that does
not say which row became which (#3042). ``aligned_rows`` is built from them.
"""

import pytest

from idp_common import field_diff
from idp_common.field_diff import aligned_rows, row_gaps, row_gaps_capped

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("before", "after", "gaps"),
    [
        pytest.param([1, 2, 3], [1, 2, 3], [], id="equal"),
        pytest.param([1, 2, 3], [1, 3], [([1], [])], id="removed"),
        pytest.param([1, 2], [9, 1, 2], [([], [0])], id="added"),
        pytest.param([1, 2, 3], [1, 5, 3], [([1], [1])], id="changed-in-place"),
        pytest.param([1, 2, 3, 4], [1, 5, 4], [([1, 2], [1])], id="uneven"),
        pytest.param([1, 2], [7, 8, 1], [([], [0, 1]), ([1], [])], id="two-gaps"),
        pytest.param([], [1], [([], [0])], id="from-empty"),
    ],
)
def test_the_gaps(before, after, gaps):
    assert row_gaps(before, after) == gaps


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ([1, 2, 3, 4], [1, 5, 4]),
        ([1, 2], [7, 8, 1]),
        ([{"a": 1}, {"a": 2}], [{"a": 2}, {"a": 3}, {"a": 1}]),
    ],
)
def test_aligned_rows_pairs_each_gap_by_position(before, after):
    expected = []
    for gap_b, gap_a in row_gaps(before, after):
        paired = min(len(gap_b), len(gap_a))
        expected += list(zip(gap_b[:paired], gap_a[:paired]))
        expected += [(b, None) for b in gap_b[paired:]]
        expected += [(None, a) for a in gap_a[paired:]]

    assert aligned_rows(before, after) == expected


def test_rows_too_many_to_align_are_one_gap_and_say_so(monkeypatch):
    monkeypatch.setattr(field_diff, "MAX_ALIGNMENT_CELLS", 4)

    assert row_gaps_capped([0, 1, 2, 3, 4], [0, 2, 3, 4, 9]) == (
        [([1, 2, 3, 4], [1, 2, 3, 4])],
        True,
    )
    assert row_gaps_capped([0, 1, 2], [0, 2]) == ([([1], [])], False)
