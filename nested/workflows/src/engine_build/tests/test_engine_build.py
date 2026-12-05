# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The engine-build custom resource: build once per source hash, clean up on delete."""

import importlib.util
import sys
from pathlib import Path
from unittest import mock

import pytest
from botocore.exceptions import ClientError

HANDLER = Path(__file__).resolve().parents[1] / "index.py"


@pytest.fixture
def build(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    crhelper = mock.MagicMock()
    crhelper.CfnResource.return_value.Data = {}
    identity = lambda fn: fn  # noqa: E731
    for name in ("create", "update", "poll_create", "poll_update", "delete"):
        setattr(crhelper.CfnResource.return_value, name, identity)
    monkeypatch.setitem(sys.modules, "crhelper", crhelper)
    spec = importlib.util.spec_from_file_location("engine_build_index", HANDLER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.CODEBUILD = mock.MagicMock()
    module.S3 = mock.MagicMock()
    module.HELPER.Data = {}
    return module


def _missing():
    return ClientError({"Error": {"Code": "404"}}, "HeadObject")


EVENT = {
    "ResourceProperties": {
        "ProjectName": "p",
        "BucketName": "b",
        "BuildHash": "0123456789abcdef",
    }
}


def test_an_existing_jar_is_not_rebuilt(build):
    assert build.start_build(EVENT, None) == "dmn-engine/0123456789abcdef.jar"
    build.CODEBUILD.start_build.assert_not_called()
    assert build.HELPER.Data["JarKey"] == "dmn-engine/0123456789abcdef.jar"
    assert (
        build.poll_build({**EVENT, "CrHelperData": {}}, None)
        == "dmn-engine/0123456789abcdef.jar"
    )


def test_a_missing_jar_is_built_with_its_key(build):
    build.S3.head_object.side_effect = _missing()
    build.CODEBUILD.start_build.return_value = {"build": {"id": "b-1"}}
    build.start_build(EVENT, None)
    overrides = build.CODEBUILD.start_build.call_args.kwargs[
        "environmentVariablesOverride"
    ]
    assert overrides == [
        {
            "name": "JAR_KEY",
            "value": "dmn-engine/0123456789abcdef.jar",
            "type": "PLAINTEXT",
        }
    ]
    assert build.HELPER.Data["build_id"] == "b-1"


def test_polling_waits_then_checks_the_jar_exists(build):
    event = {**EVENT, "CrHelperData": {"build_id": "b-1"}}
    build.CODEBUILD.batch_get_builds.return_value = {
        "builds": [{"buildStatus": "IN_PROGRESS"}]
    }
    assert build.poll_build(event, None) is None
    build.CODEBUILD.batch_get_builds.return_value = {
        "builds": [{"buildStatus": "SUCCEEDED"}]
    }
    build.S3.head_object.side_effect = _missing()
    with pytest.raises(RuntimeError, match="stored no jar"):
        build.poll_build(event, None)
    build.S3.head_object.side_effect = None
    assert build.poll_build(event, None) == "dmn-engine/0123456789abcdef.jar"


def test_a_failed_build_names_its_status(build):
    build.CODEBUILD.batch_get_builds.return_value = {
        "builds": [{"buildStatus": "FAILED"}]
    }
    with pytest.raises(RuntimeError, match="ended FAILED"):
        build.poll_build({**EVENT, "CrHelperData": {"build_id": "b-1"}}, None)


@pytest.mark.parametrize("value", ["", "short", "0123456789ABCDEF", "../../etc/passwd"])
def test_a_build_hash_that_is_not_a_content_hash_is_refused(build, value):
    with pytest.raises(ValueError):
        build.jar_key(value)


def test_delete_removes_only_its_own_jar(build):
    build.delete(
        {**EVENT, "PhysicalResourceId": "dmn-engine/0123456789abcdef.jar"}, None
    )
    build.S3.delete_object.assert_called_once_with(
        Bucket="b", Key="dmn-engine/0123456789abcdef.jar"
    )
    build.S3.delete_object.reset_mock()
    build.delete({**EVENT, "PhysicalResourceId": "something-else"}, None)
    build.S3.delete_object.assert_not_called()
