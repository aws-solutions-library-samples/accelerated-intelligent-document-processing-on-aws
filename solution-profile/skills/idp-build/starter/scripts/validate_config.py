# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Validate the configuration offline with the IDP accelerator's own checks.

Calls ``IDPClient().config.validate()``, the same check ``idp-cli config-validate``
and ``idp-cli config-upload`` run: YAML syntax, the merge with the system
defaults, the Pydantic models, model ids against the pricing table and the
prompt placeholders. Like ``idp-cli config-validate --strict``, it also fails on a
key the configuration models do not read (a typo) or a deprecated one, which the
SDK reports but does not count against ``valid``. It makes no AWS call.

Usage: python scripts/validate_config.py [CONFIG_FILE]
Exit status 0 means valid, 1 invalid, 2 that the checks could not run.
"""

from __future__ import annotations

import sys
from pathlib import Path

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config" / "config.yaml"


def main(argv: list[str]) -> int:
    config_file = Path(argv[0]) if argv else DEFAULT_CONFIG
    try:
        from idp_sdk import IDPClient
    except ImportError as exc:
        print(f"cannot import idp_sdk ({exc}); run `make setup` first")
        return 2

    result = IDPClient().config.validate(config_file=str(config_file))
    for warning in result.warnings:
        print(f"warning: {warning}")
    for error in result.errors:
        print(f"error: {error}")
    if not result.validation_available:
        print("the checks could not run in this environment; run `make setup`")
        return 2
    for path in result.unknown_fields:
        print(f"error: unknown key {path}, which the configuration does not read")
    for path in result.deprecated_fields:
        print(f"error: deprecated key {path}")
    if not result.valid or result.unknown_fields or result.deprecated_fields:
        print(f"{config_file}: INVALID")
        return 1
    print(f"{config_file}: valid ({result.class_count} classes)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
