#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Write the hook-only profile rules the web UI applies, from the library.

The Configuration page restricts model choices, and turns off the features with
no hook path, while a profile is hook-only (``model_routing.require_lambda_hook``).
The rules come from ``idp_common.config.hook_only``, which derives them from the
LambdaHook coverage inventory (``idp_common.config.lambda_hook_coverage``). The UI
cannot import Python, so the rules are GENERATED into a committed JSON file, and
``lib/idp_common_pkg/tests/unit/config/test_hook_only.py`` fails when it differs
from what the library says now. Run this when that test fails:

    python3 scripts/generate_hook_only_policy.py           # rewrite the file
    python3 scripts/generate_hook_only_policy.py --check   # exit 1 if stale
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
TARGET = REPO_ROOT / "src" / "ui" / "src" / "constants" / "hook-only-policy.json"


def render() -> str:
    """The file's content, from the library in this checkout."""
    sys.path.insert(0, str(REPO_ROOT / "lib" / "idp_common_pkg"))
    from idp_common.config.hook_only import hook_only_policy_as_dict

    return json.dumps(hook_only_policy_as_dict(), indent=2, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="exit 1 if stale")
    args = parser.parse_args(argv)
    content = render()
    current = TARGET.read_text() if TARGET.exists() else ""
    if args.check:
        if current != content:
            print(
                f"{TARGET.relative_to(REPO_ROOT)} is stale; run "
                "python3 scripts/generate_hook_only_policy.py",
                file=sys.stderr,
            )
            return 1
        return 0
    if current != content:
        TARGET.write_text(content)
        print(f"wrote {TARGET.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
