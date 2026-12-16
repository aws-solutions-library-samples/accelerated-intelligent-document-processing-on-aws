# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Which presets the configuration library offers for import."""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

os.environ.setdefault("CONFIGURATION_TABLE_NAME", "test-config-table")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

pytestmark = pytest.mark.unit

BUCKET = "config-bucket"
REPO = Path(__file__).resolve().parents[5]


def _load_index():
    spec = importlib.util.spec_from_file_location(
        "config_resolver_index_library", Path(__file__).with_name("index.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["config_resolver_index_library"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def library(monkeypatch):
    monkeypatch.setenv("CONFIGURATION_BUCKET", BUCKET)
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=BUCKET)
        for name in ("lending-package-sample", "bank-statement-sample"):
            s3.put_object(
                Bucket=BUCKET,
                Key=f"config_library/unified/{name}/config.yaml",
                Body=b"x",
            )
        yield _load_index()


def test_a_preset_deployed_as_managed_profiles_is_not_offered(library):
    result = library.handle_list_config_library({"pattern": "unified"})
    assert result["success"] is True
    assert [i["name"] for i in result["items"]] == ["bank-statement-sample"]


def test_every_preset_left_out_still_exists_and_has_its_managed_copies():
    """The listing leaves a preset out only because its managed profiles exist;
    the preset itself stays, as the stack's default and the copies' source."""
    index = _load_index()
    for pattern, presets in index.PRESETS_DEPLOYED_AS_MANAGED_PROFILES.items():
        for preset, profiles in presets.items():
            assert (
                REPO / "config_library" / pattern / preset / "config.yaml"
            ).is_file()
            for profile in profiles.replace(" and ", ", ").split(", "):
                managed = REPO / "config_library" / "managed_config" / profile
                assert (managed / "config.yaml").is_file(), profile
