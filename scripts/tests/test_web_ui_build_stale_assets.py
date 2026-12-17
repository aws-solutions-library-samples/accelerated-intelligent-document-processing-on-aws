# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The UI build removes hashed assets the new build no longer has, and only those.

Vite names every asset after a hash of its content, so a build never overwrites an
earlier build's assets. On a stack upgraded from a release whose web UI bucket used
SSE-S3, those old assets stayed SSE-S3 indefinitely although the bucket now
encrypts with the deployment's key (#2626), which is the one thing a reader of the
KMS guide's upgrade section is told will not happen. The post-build step therefore
syncs ``build/assets/`` with ``--delete``.

Pinned here: the step exists, it is confined to ``assets/`` (``features/`` holds the
extensions' UI bundles, which a bucket-wide ``--delete`` would remove), the prefix is
the one Vite writes (read from the Vite config), and the build role's
``s3:ListBucket`` is limited to that prefix.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml
from gate_premises import load_template

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
VITE_CONFIG = REPO / "src" / "ui" / "vite.config.js"


def _resources() -> dict:
    return load_template(REPO / "template.yaml")["Resources"]


def _post_build() -> list[str]:
    spec = _resources()["UICodeBuildProject"]["Properties"]["Source"]["BuildSpec"]
    return yaml.safe_load(spec)["phases"]["post_build"]["commands"]


def _assets_dir() -> str:
    text = VITE_CONFIG.read_text(encoding="utf-8")
    out = re.search(r"outDir:\s*'([^']+)'", text)
    assert out, "vite.config.js sets no outDir; update this test"
    custom = re.search(r"assetsDir:\s*'([^']+)'", text)
    return f"{out.group(1)}/{custom.group(1) if custom else 'assets'}"


def test_the_build_writes_where_this_test_looks():
    assert _assets_dir() == "build/assets"


def test_stale_assets_are_removed_under_assets_only():
    commands = [c for c in _post_build() if isinstance(c, str)]
    syncs = [c for c in commands if c.startswith("aws s3 sync")]
    assert syncs, "the UI build no longer removes stale hashed assets"
    for command in syncs:
        assert "--delete" in command
        parts = command.split()
        source, destination = parts[3], parts[4]
        assert source.rstrip("/") == _assets_dir()
        assert destination == "s3://${WEBAPP_BUCKET}/assets/", (
            f"{command!r}: a --delete outside assets/ would remove the extensions' "
            f"bundles under features/"
        )
    copy = commands.index("aws s3 cp --recursive build s3://${WEBAPP_BUCKET}/")
    assert all(commands.index(c) > copy for c in syncs), (
        "remove stale assets after the new build is copied, not before"
    )


def test_the_build_role_lists_only_assets():
    role = _resources()["UICodeBuildServiceRole"]["Properties"]
    statements = [
        st
        for policy in role["Policies"]
        for st in policy["PolicyDocument"]["Statement"]
        if isinstance(st, dict) and st.get("Action") == "s3:ListBucket"
    ]
    on_ui_bucket = [st for st in statements if "WebUIBucket" in str(st.get("Resource"))]
    assert on_ui_bucket, "the UI build role cannot list the web UI bucket"
    for st in on_ui_bucket:
        assert st["Condition"] == {"StringLike": {"s3:prefix": "assets/*"}}
