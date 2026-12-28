# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The health-insurance-review sample shows Rules Discovery only to roles that can use it.

The tab lists the host's discovery jobs when it opens and starts one, through
``listDiscoveryJobs`` and ``uploadDiscoveryDocument``. What has to hold:

* ``RULES_DISCOVERY_GROUPS`` in the feature's ``discoveryAccess.ts`` is exactly the
  groups both operations admit in ``scripts/api_rbac_expectations.yaml``;
* the helpers read the groups from a Cognito ID token and admit a user holding any one
  of those groups, and nobody else (run under Node, which strips the types);
* ``App.tsx`` adds the tab only when the helpers admit the signed-in user.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
FEATURE_UI = REPO / "feature-platform" / "sample-health-insurance-review" / "feature-ui"
ACCESS = FEATURE_UI / "src" / "discoveryAccess.ts"
APP = FEATURE_UI / "src" / "App.tsx"
OPERATIONS = ("listDiscoveryJobs", "uploadDiscoveryDocument")


def _declared_groups() -> list[str]:
    found = re.search(
        r"export const RULES_DISCOVERY_GROUPS: readonly string\[\] = \[([^\]]*)\]",
        ACCESS.read_text(encoding="utf-8"),
    )
    assert found, "RULES_DISCOVERY_GROUPS is not a literal list in discoveryAccess.ts"
    return re.findall(r"'([^']+)'", found.group(1))


def test_the_groups_are_those_both_operations_admit() -> None:
    expectations = yaml.safe_load(
        (REPO / "scripts" / "api_rbac_expectations.yaml").read_text(encoding="utf-8")
    )["operations"]
    admitted = [set(expectations[op]["groups"]) for op in OPERATIONS]
    assert all(isinstance(expectations[op]["groups"], list) for op in OPERATIONS)
    assert sorted(_declared_groups()) == sorted(set.intersection(*admitted))


def _token(claims: dict) -> str:
    import base64

    def part(value: dict) -> str:
        raw = json.dumps(value).encode()
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    return f"{part({'alg': 'none'})}.{part(claims)}.signature"


CASES = [
    ("admin", _token({"cognito:groups": ["Admin"]}), True),
    ("author", _token({"cognito:groups": ["Author"]}), True),
    ("reviewer and author", _token({"cognito:groups": ["Reviewer", "Author"]}), True),
    ("viewer", _token({"cognito:groups": ["Viewer"]}), False),
    ("reviewer", _token({"cognito:groups": ["Reviewer"]}), False),
    ("annotator", _token({"cognito:groups": ["Annotator"]}), False),
    ("no groups claim", _token({"sub": "u-1"}), False),
    ("a string, not a list", _token({"cognito:groups": "Admin"}), False),
    # A payload whose base64url form needs '-' or '_' and padding restored.
    ("url-safe payload", _token({"cognito:groups": ["Admin"], "n": "~~~>>>???"}), True),
    ("not a token", "garbage", False),
]


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_helpers_admit_a_user_in_any_of_the_groups(tmp_path: Path) -> None:
    driver = tmp_path / "driver.mts"
    driver.write_text(
        f"import {{ canUseRulesDiscovery, groupsFromIdToken }} from {json.dumps(ACCESS.as_uri())};\n"
        "const tokens = JSON.parse(process.argv[2]);\n"
        "console.log(JSON.stringify(tokens.map((t) => canUseRulesDiscovery(groupsFromIdToken(t)))));\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            "node",
            "--experimental-strip-types",
            "--no-warnings",
            str(driver),
            json.dumps([token for _, token, _ in CASES]),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    got = dict(zip([name for name, _, _ in CASES], json.loads(result.stdout)))
    assert got == {name: allowed for name, _, allowed in CASES}


def test_the_app_adds_the_tab_only_for_an_admitted_user() -> None:
    app = APP.read_text(encoding="utf-8")
    assert "canUseRulesDiscovery(groupsFromIdToken(token))" in app
    assert re.search(
        r"\.\.\.\(discoveryAllowed\s*\?\s*\[\s*\{\s*id: 'discovery'", app
    ), "the Rules Discovery tab must be added only under discoveryAllowed"
    assert app.count("id: 'discovery'") == 1
