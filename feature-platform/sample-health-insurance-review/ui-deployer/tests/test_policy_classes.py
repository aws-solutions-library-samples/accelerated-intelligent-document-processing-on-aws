"""The Rules Discovery tab's reading of policy classes from the host.

The tab is in the UI bundle this deployer ships (`feature-ui/src`). Its pure
reader in `policyClasses.ts` has no imports, so it runs here under plain `node`,
which strips the TypeScript types itself. The host's REST API returns
`getConfigVersion`'s `Custom` and `Default` as JSON objects; parsing them as
strings is what kept the "Discovered rules" panel empty.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

MODULE = Path(__file__).resolve().parents[2] / "feature-ui" / "src" / "policyClasses.ts"
IN_CI = bool(os.getenv("CI") or os.getenv("GITLAB_CI") or os.getenv("GITHUB_ACTIONS"))

HARNESS = """
import * as m from %s;
let input = '';
process.stdin.on('data', (d) => (input += d)).on('end', () => {
  const out = JSON.parse(input).map(([fn, args]) => {
    try {
      return { value: m[fn](...args) };
    } catch (e) {
      return { error: String(e && e.message) };
    }
  });
  process.stdout.write(JSON.stringify(out));
});
"""

CLASS = {
    "$id": "claims",
    "x-aws-idp-policy-type": "Claims",
    "description": "Claim rules",
    "rule_properties": {"max_amount": {"description": "Amount under 1000"}},
}
PARSED = {
    "policyType": "Claims",
    "description": "Claim rules",
    "rules": [{"name": "max_amount", "description": "Amount under 1000"}],
}


def _run(calls: list[tuple[str, list]]) -> list[dict]:
    if shutil.which("node") is None:
        reason = "node is not on PATH, and these tests run the tab's reader under it"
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
        pytest.fail(f"node could not run policyClasses.ts: {done.stderr.strip()}")
    return json.loads(done.stdout)


@pytest.mark.unit
@pytest.mark.parametrize(
    "custom",
    [{"policy_classes": [CLASS]}, json.dumps({"policy_classes": [CLASS]})],
    ids=["object", "string"],
)
def test_policy_classes_are_read_from_custom(custom) -> None:
    (out,) = _run(
        [("policyClassesFrom", [{"success": True, "Custom": custom, "Default": {}}])]
    )
    assert out == {"value": [PARSED]}


@pytest.mark.unit
def test_default_is_read_when_custom_names_no_policy_classes() -> None:
    result = {"success": True, "Custom": {}, "Default": {"policy_classes": [CLASS]}}
    (out,) = _run([("policyClassesFrom", [result])])
    assert out == {"value": [PARSED]}


@pytest.mark.unit
def test_a_refusal_throws_its_message() -> None:
    result = {
        "success": False,
        "error": {"type": "Unauthorized", "message": "Not in your scope"},
    }
    (out,) = _run([("policyClassesFrom", [result])])
    assert out == {"error": "Not in your scope"}


@pytest.mark.unit
@pytest.mark.parametrize(
    "result",
    [None, {"success": True}, {"success": True, "Custom": "not json"}],
    ids=["missing", "no-config", "invalid"],
)
def test_nothing_to_read_is_an_empty_list(result) -> None:
    (out,) = _run([("policyClassesFrom", [result])])
    assert out == {"value": []}


@pytest.mark.unit
def test_an_awsjson_field_reads_as_an_object() -> None:
    (obj, text, bad) = _run(
        [
            ("awsJsonObject", [{"a": 1}]),
            ("awsJsonObject", ['{"a": 1}']),
            ("awsJsonObject", ["["]),
        ]
    )
    assert (obj, text, bad) == ({"value": {"a": 1}}, {"value": {"a": 1}}, {"value": {}})
