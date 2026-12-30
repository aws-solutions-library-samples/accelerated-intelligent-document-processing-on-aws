# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The Config Pairing wizard saves each profile it builds as a copy of its base.

The wizard clones the base profile's whole effective configuration, routing rules
and class patterns included. The host saves a Save as Profile whose copied settings
no longer pass its save checks with a warning only when ``customConfig`` names the
source in ``copyOf``, as the host's own copy flow does; without it the save is
refused. ``hostGraphql.ts`` reaches the host through a window global and imports
nothing but ``./i18n.generated.ts``; both hold only TypeScript that plain ``node``
strips, so it runs here under plain ``node``.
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
CLIENT = SRC / "hostGraphql.ts"
VIEW = SRC / "ConfigPairingView.tsx"
IN_CI = bool(os.getenv("CI") or os.getenv("GITLAB_CI") or os.getenv("GITHUB_ACTIONS"))

HARNESS = """
const sent = [];
globalThis.window = {
  IdpFeatureHost: {
    generateClient: () => ({
      graphql: async (operation) => {
        sent.push(operation.variables);
        return { data: { updateConfiguration: { success: true, warnings: [] } } };
      },
    }),
  },
};
const m = await import(%s);
await m.saveConfigVersion('base__pii_target', { classes: [1] }, 'd', 'base');
process.stdout.write(JSON.stringify(sent));
"""


def _sent() -> list[dict]:
    if shutil.which("node") is None:
        reason = "node is not on PATH, and this test runs the wizard's client under it"
        if IN_CI:
            pytest.fail(f"{reason}. CI must run it, so give this job node.")
        pytest.skip(reason)
    done = subprocess.run(
        ["node", "--input-type=module", "-e", HARNESS % json.dumps(str(CLIENT))],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    if done.returncode != 0:
        pytest.fail(f"node could not run hostGraphql.ts: {done.stderr.strip()}")
    return json.loads(done.stdout)


@pytest.mark.unit
def test_a_saved_profile_names_its_source_in_copy_of() -> None:
    (variables,) = _sent()
    assert variables["versionName"] == "base__pii_target"
    custom = json.loads(variables["customConfig"])
    assert custom == {"classes": [1], "saveAsVersion": True, "copyOf": "base"}


@pytest.mark.unit
def test_every_save_in_the_wizard_passes_the_base_profile() -> None:
    calls = re.findall(r"saveConfigVersion\(([^;]*?)\);", VIEW.read_text(), re.S)
    assert len(calls) == 3, "expected the companion, initiating and tokenize saves"
    for call in calls:
        last = [part.strip() for part in call.split(",") if part.strip()][-1]
        assert last == "base.value", f"a save does not name its source: {call!r}"
