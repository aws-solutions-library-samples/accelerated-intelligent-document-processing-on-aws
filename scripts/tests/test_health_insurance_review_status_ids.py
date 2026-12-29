# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The health-insurance-review page words exactly the ids its hook writes.

The claims page words a claim status and a rule result by id and shows any other
value as sent, so an id renamed on one side would leave English on a translated
page without an error. What has to hold:

* the claim statuses ``hook/handler.py`` writes (its ``_STATUS_*`` constants) are the
  keys of ``STATUS_META`` and the members of ``ClaimStatus`` in the feature UI;
* the rule results the handler counts (``counts.get("...")``) are the values that
  ``recommendationMessage`` words and ``recommendationIndicator`` colours.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
FEATURE = REPO / "feature-platform" / "sample-health-insurance-review"
HANDLER = FEATURE / "hook" / "handler.py"
STATUS_META = FEATURE / "feature-ui" / "src" / "statusMeta.ts"
TYPES = FEATURE / "feature-ui" / "src" / "types.ts"


def _handler_statuses(source: str) -> set[str]:
    return set(re.findall(r'^_STATUS_\w+ = "([^"]+)"', source, re.MULTILINE))


def _handler_results(source: str) -> set[str]:
    return set(re.findall(r'counts\.get\("([^"]+)"', source))


def _page_statuses(source: str) -> set[str]:
    found = re.search(r"STATUS_META: Record<.*?> = \{(.*?)\n\};", source, re.DOTALL)
    assert found, "STATUS_META is not an object literal in statusMeta.ts"
    return set(re.findall(r"^  ([A-Z_]+): \{", found.group(1), re.MULTILINE))


def _type_statuses(source: str) -> set[str]:
    found = re.search(r"export type ClaimStatus =(.*?);", source, re.DOTALL)
    assert found, "ClaimStatus is not a union of literals in types.ts"
    return set(re.findall(r"'([^']+)'", found.group(1)))


def _page_results(source: str, function: str) -> set[str]:
    found = re.search(rf"export function {function}\(.*?\n\}}\n", source, re.DOTALL)
    assert found, f"{function} is not a function in statusMeta.ts"
    return set(re.findall(r"case '([^']+)':", found.group(0)))


def test_the_page_words_the_statuses_the_handler_writes() -> None:
    written = _handler_statuses(HANDLER.read_text(encoding="utf-8"))
    worded = _page_statuses(STATUS_META.read_text(encoding="utf-8"))
    typed = _type_statuses(TYPES.read_text(encoding="utf-8"))
    assert written, "no _STATUS_* constant found in hook/handler.py"
    assert worded == written, (
        f"STATUS_META words {sorted(worded)}, the handler writes {sorted(written)}"
    )
    assert typed == written, (
        f"ClaimStatus lists {sorted(typed)}, the handler writes {sorted(written)}"
    )


def test_the_page_words_the_rule_results_the_handler_counts() -> None:
    counted = _handler_results(HANDLER.read_text(encoding="utf-8"))
    page = STATUS_META.read_text(encoding="utf-8")
    assert counted, 'no counts.get("...") found in hook/handler.py'
    for function in ("recommendationMessage", "recommendationIndicator"):
        handled = _page_results(page, function)
        assert handled == counted, (
            f"{function} handles {sorted(handled)}, the handler counts {sorted(counted)}"
        )
