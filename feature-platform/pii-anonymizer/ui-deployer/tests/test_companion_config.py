"""The Config Pairing wizard's companion profile.

The wizard is in the UI bundle this deployer ships (`feature-ui/src`). Its
`companionConfig.ts` has no imports, so it runs here under plain `node`, which
strips the TypeScript types itself. The host saves a new profile on top of the
stack's `default` profile, so a companion that leaves `preprocessing` out keeps
`default`'s; the companion must say its preprocessing is off.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from idp_common.config.models import PreprocessingConfig

MODULE = (
    Path(__file__).resolve().parents[2] / "feature-ui" / "src" / "companionConfig.ts"
)
IN_CI = bool(os.getenv("CI") or os.getenv("GITLAB_CI") or os.getenv("GITHUB_ACTIONS"))

HARNESS = """
import * as m from %s;
let input = '';
process.stdin.on('data', (d) => (input += d)).on('end', () => {
  const out = JSON.parse(input).map(([name, args]) => {
    if (typeof m[name] !== 'function') return { value: m[name] };
    const before = structuredClone(args);
    try {
      const value = m[name](...args);
      return { value, argsUnchanged: JSON.stringify(args) === JSON.stringify(before) };
    } catch (e) {
      return { error: String(e && e.message) };
    }
  });
  process.stdout.write(JSON.stringify(out));
});
"""

OFF = {
    "enabled": False,
    "arn": None,
    "featureId": "",
    "onError": "continue",
    "args": [],
}


def _run(calls: list[tuple[str, list]]) -> list[dict]:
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
        pytest.fail(f"node could not run companionConfig.ts: {done.stderr.strip()}")
    return json.loads(done.stdout)


@pytest.mark.unit
def test_the_companion_switches_preprocessing_off_explicitly() -> None:
    hook = {"enabled": True, "arn": "arn:x", "args": [{"key": "mode", "value": "m"}]}
    (companion,) = _run(
        [("companionConfig", [{"classes": [1], "preprocessing": hook}])]
    )
    assert companion["value"] == {"classes": [1], "preprocessing": OFF}


@pytest.mark.unit
def test_a_base_without_preprocessing_still_gets_the_off_section() -> None:
    (companion,) = _run([("companionConfig", [{"classes": [1]}])])
    assert companion["value"] == {"classes": [1], "preprocessing": OFF}


@pytest.mark.unit
def test_the_base_is_not_changed() -> None:
    hook = {"enabled": True, "arn": "arn:x"}
    base = {"classes": [1], "extraction": {"model": "m"}, "preprocessing": hook}
    (companion,) = _run([("companionConfig", [base])])
    assert companion["argsUnchanged"] is True
    assert companion["value"]["extraction"] == base["extraction"]


@pytest.mark.unit
def test_the_host_reads_the_off_section_as_switched_off() -> None:
    (off,) = _run([("PREPROCESSING_OFF", [])])
    assert set(off["value"]) <= set(PreprocessingConfig.model_fields)
    assert PreprocessingConfig(**off["value"]).enabled is False
