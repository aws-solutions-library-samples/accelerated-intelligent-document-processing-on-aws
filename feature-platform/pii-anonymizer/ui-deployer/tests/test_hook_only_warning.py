# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The Config Pairing wizard warns when its base profile is hook-only (#2864).

A hook-only profile neither checks this extension's hook arguments nor refuses the
hook, and the anonymizer's detection pass (and the tokenizer's ``llm`` method) call
Bedrock directly. `hookOnly.ts` has no imports, so it runs here under plain `node`,
as `test_tokenize_config.py` runs `tokenizeConfig.ts`. The wizard reads the flag
from the host's `getConfigVersions`, so the query must select it, and falls back
to a query without it for a host whose schema predates the field.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "feature-ui" / "src"
MODULE = SRC / "hookOnly.ts"
IN_CI = bool(os.getenv("CI") or os.getenv("GITLAB_CI") or os.getenv("GITHUB_ACTIONS"))

HARNESS = """
import * as m from %s;
let input = '';
process.stdin.on('data', (d) => (input += d)).on('end', () => {
  const out = JSON.parse(input).map(([name, args]) => m[name](...args));
  process.stdout.write(JSON.stringify({ out, url: m.HOOK_ONLY_DOCS_URL }));
});
"""

HOOK_ONLY = {"versionName": "locked", "requireLambdaHook": True}
OPEN = {"versionName": "open", "requireLambdaHook": False}
REDACT = {"tokenize": False}
TOKENIZE = {"tokenize": True}


def _run(calls: list[tuple[str, list]]) -> dict:
    if shutil.which("node") is None:
        reason = "node is not on PATH, and these tests run the wizard's helper under it"
        if IN_CI:
            pytest.fail(f"{reason}. CI must run them, so give this job node.")
        pytest.skip(reason)
    done = subprocess.run(
        ["node", "--input-type=module", "-e", HARNESS % json.dumps(str(MODULE))],
        input=json.dumps(calls),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    if done.returncode != 0:
        pytest.fail(f"node could not run hookOnly.ts: {done.stderr.strip()}")
    return json.loads(done.stdout)


def _warning(base: dict | None, choices: dict) -> str | None:
    return _run([("hookOnlyBaseWarning", [base, choices])])["out"][0]


@pytest.mark.unit
def test_a_hook_only_base_is_warned_about_in_the_redaction_modes() -> None:
    warning = _warning(HOOK_ONLY, REDACT)
    assert warning and "hook-only" in warning
    assert "calls Amazon Bedrock directly" in warning
    assert "LambdaHook" in warning
    assert "Redact copy and stop" in warning
    assert "Redact copy and continue" in warning


@pytest.mark.unit
@pytest.mark.parametrize("base", [OPEN, {"versionName": "unset"}, None])
def test_no_warning_unless_the_base_is_hook_only(base: dict | None) -> None:
    assert _warning(base, REDACT) is None
    assert _warning(base, TOKENIZE) is None


@pytest.mark.unit
def test_tokenize_mode_is_not_warned_about() -> None:
    # The wizard's tokenize profile selects no model: Comprehend and regex call
    # none, and it writes no llm_model_id for the llm method.
    assert _warning(HOOK_ONLY, TOKENIZE) is None
    profile = (SRC / "tokenizeConfig.ts").read_text(encoding="utf-8")
    assert "llm_model_id" not in profile


@pytest.mark.unit
def test_the_link_names_the_hook_only_section_of_the_published_page() -> None:
    url = _run([])["url"]
    assert url.endswith(
        "/lambda-hook-inference/#features-turned-off-while-the-active-profile-is-hook-only"
    )
    heading = "### Features turned off while the active profile is hook-only"
    doc = SRC.parents[3] / "docs" / "lambda-hook-inference.md"
    assert heading in doc.read_text(encoding="utf-8")


@pytest.mark.unit
def test_the_wizard_requests_the_flag_and_shows_the_warning() -> None:
    query = (SRC / "hostGraphql.ts").read_text(encoding="utf-8")
    pattern = r"getConfigVersions\s*\{.*?versions\s*\{([^}]*)\}"
    selection = re.search(pattern, query, re.S)
    assert selection and "requireLambdaHook" in selection.group(1).split()
    # The fallback strips exactly the field, and is what the retry sends.
    assert "GET_CONFIG_VERSIONS.replace(' requireLambdaHook', '')" in query
    assert "queryConfigVersions(GET_CONFIG_VERSIONS_LEGACY)" in query
    view = (SRC / "ConfigPairingView.tsx").read_text(encoding="utf-8")
    assert "hookOnlyBaseWarning(" in view
    # Shown before saving and kept in the saved-with-warnings list on both paths.
    assert view.count("hookOnlyWarning ? [hookOnlyWarning] : []") == 2
