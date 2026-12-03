"""The Config Pairing wizard's reading of host configuration results.

The wizard is in the UI bundle this deployer ships (`feature-ui/src`). Its pure
helpers in `hostConfig.ts` have no imports, so they run here under plain `node`,
which strips the TypeScript types itself. The host's REST API returns
`getConfigVersion`'s `Custom` and `Default` as JSON objects; parsing them as
strings is what made a pair from any base but `default` a copy of `default`.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

MODULE = Path(__file__).resolve().parents[2] / "feature-ui" / "src" / "hostConfig.ts"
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


def _run(calls: list[tuple[str, list]]) -> list[dict]:
    if shutil.which("node") is None:
        reason = (
            "node is not on PATH, and these tests run the wizard's helpers under it"
        )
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
        pytest.fail(f"node could not run hostConfig.ts: {done.stderr.strip()}")
    return json.loads(done.stdout)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ({"classes": [1]}, {"classes": [1]}),
        ('{"classes": [1]}', {"classes": [1]}),
        ("not json", {}),
        (None, {}),
        ([1, 2], {}),
        ('"a string"', {}),
    ],
    ids=["object", "string", "invalid", "null", "array", "json-scalar"],
)
def test_an_awsjson_field_reads_as_an_object(value, expected) -> None:
    (out,) = _run([("awsJsonObject", [value])])
    assert out == {"value": expected}


@pytest.mark.unit
def test_a_base_other_than_default_is_read_from_its_own_object() -> None:
    defaults = {"classes": [{"$id": "Default"}], "ocr": {"backend": "textract"}}
    custom = {"classes": [{"$id": "Invoice"}]}
    (out,) = _run([("baseConfig", ["invoices", defaults, custom])])
    assert out == {
        "value": {
            "config": {"classes": [{"$id": "Invoice"}], "ocr": {"backend": "textract"}}
        }
    }


@pytest.mark.unit
@pytest.mark.parametrize(
    "custom",
    [{}, None, "not json", "{}"],
    ids=["empty", "missing", "invalid", "empty-string"],
)
def test_an_unreadable_base_is_refused_before_anything_is_saved(custom) -> None:
    (out,) = _run([("baseConfig", ["invoices", {"classes": []}, custom])])
    assert "problem" in out["value"]
    assert "invoices" in out["value"]["problem"]


@pytest.mark.unit
def test_the_default_profile_is_read_from_the_defaults() -> None:
    defaults = {"classes": [{"$id": "Default"}]}
    (ok, empty) = _run(
        [
            ("baseConfig", ["default", defaults, {}]),
            ("baseConfig", ["default", None, None]),
        ]
    )
    assert ok == {"value": {"config": defaults}}
    assert "problem" in empty["value"]


@pytest.mark.unit
def test_the_companion_switches_preprocessing_off_explicitly() -> None:
    """The host saves a new profile over `default`, so an absent section would
    keep `default`'s preprocessing; the companion must say it is off."""
    hook = {"enabled": True, "arn": "arn:x", "args": [{"key": "mode", "value": "m"}]}
    (companion,) = _run(
        [("companionConfig", [{"classes": [1], "preprocessing": hook}])]
    )
    assert companion == {
        "value": {
            "classes": [1],
            "preprocessing": {
                "enabled": False,
                "arn": None,
                "featureId": "",
                "onError": "continue",
                "args": [],
            },
        }
    }


@pytest.mark.unit
def test_save_warnings_keep_only_text() -> None:
    (listed, missing) = _run(
        [
            ("saveWarnings", [["Routing rule x tests a policy result.", "", 3, None]]),
            ("saveWarnings", [None]),
        ]
    )
    assert listed == {"value": ["Routing rule x tests a policy result."]}
    assert missing == {"value": []}
