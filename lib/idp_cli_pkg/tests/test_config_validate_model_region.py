# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``config-validate --region`` refuses a model ID that Region cannot call.

The check is ``validate_config``'s (``idp_common.config.merge_utils``), reached
through ``client.config.validate``; this command only passes the Region on.
"""

from __future__ import annotations

import logging

import pytest
import yaml
from click.testing import CliRunner

from idp_cli.cli import cli

pytestmark = pytest.mark.unit

_CONFIG = {
    "classes": [{"name": "invoice", "description": "An invoice"}],
    "extraction": {"model": "eu.amazon.nova-2-lite-v1:0"},
}


def _validate(tmp_path, *extra_args: str):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(_CONFIG), encoding="utf-8")
    logging.disable(logging.CRITICAL)
    try:
        return CliRunner().invoke(
            cli, ["config-validate", "--config-file", str(path), *extra_args]
        )
    finally:
        logging.disable(logging.NOTSET)


def test_a_foreign_geography_fails_for_the_named_region(tmp_path):
    result = _validate(tmp_path, "--region", "us-east-1")

    assert result.exit_code == 1, result.output
    flat = " ".join(result.output.split())
    assert "extraction.model names eu.amazon.nova-2-lite-v1:0" in flat
    assert "cannot be called from us-east-1" in flat


def test_the_same_file_passes_in_its_own_geography(tmp_path):
    result = _validate(tmp_path, "--region", "eu-west-1")

    assert result.exit_code == 0, result.output


def test_without_a_region_the_check_does_not_run(tmp_path):
    result = _validate(tmp_path)

    assert result.exit_code == 0, result.output
