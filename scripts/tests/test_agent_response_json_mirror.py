# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The server's result search and the chat's TypeScript mirror agree.

`find_agent_response_json` and `is_valid_agent_response` in
`idp_common/agents/common/response_utils.py` decide which JSON object in an
agent's reply is its text, table or chart result. `findAgentResponseJson` and
`isValidAgentResponse` in `src/ui/src/utils/agent-response-json.ts` are a
hand-maintained copy that Agent Chat uses on the reply it receives, so that the
chat shows the same table or chart the server would have chosen.

The pin is a shared fixture table: this module asserts the Python side over it,
and the vitest suite beside the table asserts the TypeScript side over the same
file, so a change to either rule that is not matched in the other fails on one
side. The table holds the recorded French reply in
`lib/idp_common_pkg/tests/unit/agents/common/data/`, and replies whose string
values hold `{` and `}`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from idp_common.agents.common import response_utils
from idp_common.agents.common.response_utils import (
    find_agent_response_json,
    is_valid_agent_response,
)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]

FIXTURES = (
    REPO_ROOT
    / "src"
    / "ui"
    / "src"
    / "utils"
    / "__tests__"
    / "agent-response-json.fixtures.json"
)

_TABLE = json.loads(FIXTURES.read_text(encoding="utf-8"))
CASES = _TABLE["cases"]
VALIDITY = _TABLE["validity"]


def _reply(case: dict) -> str:
    if "reply" in case:
        return case["reply"]
    return (REPO_ROOT / case["replyFile"]).read_text(encoding="utf-8")


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_the_server_finds_the_tabled_result(case):
    assert find_agent_response_json(_reply(case)) == case["expected"]


@pytest.mark.parametrize("candidate,valid", VALIDITY)
def test_the_server_validity_rule_matches_the_table(candidate, valid):
    assert is_valid_agent_response(candidate) is valid


MIRROR = REPO_ROOT / "src" / "ui" / "src" / "utils" / "agent-response-json.ts"
MIRROR_SUITE = FIXTURES.parent / "agent-response-json.test.ts"


def test_the_mirror_and_its_suite_still_read_this_table():
    # Without the mirror, or with a suite that no longer reads the table, this
    # module would pass while nothing checked the client.
    assert "findAgentResponseJson" in MIRROR.read_text(encoding="utf-8")
    assert FIXTURES.name in MIRROR_SUITE.read_text(encoding="utf-8")


def test_the_scan_bound_is_the_same_on_both_sides():
    # The table cannot reach the bound, so the two constants are compared here.
    match = re.search(
        r"export const MAX_FAILED_DECODES = (\d+);", MIRROR.read_text(encoding="utf-8")
    )
    assert match is not None
    assert int(match.group(1)) == response_utils.MAX_FAILED_DECODES


def test_the_table_covers_the_recorded_reply():
    # A fixture table that shrinks is a check that quietly stops checking.
    assert any("replyFile" in c for c in CASES)
    assert len(CASES) >= 16
