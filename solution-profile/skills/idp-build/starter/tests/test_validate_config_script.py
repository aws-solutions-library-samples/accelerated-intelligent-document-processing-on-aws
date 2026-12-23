# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""scripts/validate_config.py fails on a key the configuration does not read."""

from __future__ import annotations

import importlib.util
from pathlib import Path

STARTER = Path(__file__).resolve().parent.parent
CONFIG = STARTER / "config" / "config.yaml"


def _main():
    spec = importlib.util.spec_from_file_location(
        "starter_validate_config", STARTER / "scripts" / "validate_config.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.main


def test_the_shipped_configuration_passes() -> None:
    assert _main()([str(CONFIG)]) == 0


def test_an_unknown_key_fails(tmp_path: Path, capsys) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(
        CONFIG.read_text(encoding="utf-8") + "\nnot_a_setting_the_models_read: 1\n",
        encoding="utf-8",
    )
    assert _main()([str(config)]) == 1
    assert "not_a_setting_the_models_read" in capsys.readouterr().out
