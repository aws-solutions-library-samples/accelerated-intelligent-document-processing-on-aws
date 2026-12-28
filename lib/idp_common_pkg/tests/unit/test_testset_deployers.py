# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The stack's test-set deployers never replace a test set they did not create.

Each deployer is a CloudFormation custom resource that writes one test set under a
fixed id (``docsplit``, ``fake-w2``, ...) on every create and update. A user can
create a set with that id from Test Studio, and an unconditional write would
replace that set's row, and the deployment would add the dataset's files to its
folder. The deployer's own row is told apart by its ``source``; it must still be
refreshed on an update.
"""

import copy
import functools
import importlib.util
import os
import pathlib
import re
import sys
import types
from unittest.mock import MagicMock, patch

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from tests.unit.notifications._cfn_yaml import REPO_ROOT, load_cfn_yaml

LAMBDA_ROOT = REPO_ROOT / "src" / "lambda"
TABLE_NAME = "tracking-for-deployers"
BUCKET_NAME = "test-set-bucket"

#: deployer directory -> (test set id, the `source` already on deployed stacks' rows,
#: extra positional args of create_testset_record). The source is a literal on
#: purpose: a deployer whose constant drifted from what its existing rows carry
#: would read its own row as someone else's set on every later update.
DEPLOYERS = {
    "docsplit_testset_deployer": (
        "docsplit",
        "huggingface:jordyvl/rvl_cdip_n_mp",
        ({"invoice": 1},),
    ),
    "fcc_dataset_deployer": (
        "realkie-fcc-verified",
        "huggingface:amazon-agi/RealKIE-FCC-Verified",
        (),
    ),
    "w2_dataset_deployer": (
        "fake-w2",
        "huggingface:singhsays/fake-w2-us-tax-form-dataset",
        ({"train": 1},),
    ),
    "ocr_benchmark_deployer": (
        "ocr-benchmark",
        "huggingface:getomni-ai/ocr-benchmark",
        ({"BANK_CHECK": 1},),
    ),
}

# Imported by a deployer but absent from the test environment; the code under
# test never reaches them.
_STUBBED_IMPORTS = ("huggingface_hub", "pypdf")


#: Module names a deployer directory may ship a copy of its own; each load binds
#: to its own copy, and the name is restored to what it was afterwards.
_PER_DEPLOYER_MODULES = ("log_sanitizer",)


def _from_directory(module, directory):
    path = getattr(module, "__file__", None)
    return bool(path) and pathlib.Path(path).resolve().is_relative_to(directory)


def _load(directory, root=LAMBDA_ROOT):
    """Import one deployer's index.py with its own sibling modules.

    What the load adds to ``sys.modules`` is removed afterwards only when it is a
    stub or a module from the deployer's own directory. Everything else it
    imported for the first time stays. ``patch.dict(sys.modules)`` used to undo
    the whole load, and that removed numpy, which ``pyarrow`` imports: numpy's C
    extension cannot be initialised twice in one process, so the next test to
    import numpy failed with "cannot load module more than once per process",
    and which test that was depended on the order the suite ran in.
    """
    lambda_dir = pathlib.Path(root, directory).resolve()
    stubs = {}
    for name in _STUBBED_IMPORTS:
        try:
            importlib.import_module(name)
        except ImportError:
            stubs[name] = MagicMock(name=name)
    restore = {
        name: sys.modules[name]
        for name in (*stubs, *_PER_DEPLOYER_MODULES)
        if name in sys.modules
    }
    before = set(sys.modules)
    try:
        with (
            patch.dict(os.environ),
            patch.object(sys, "path", [str(lambda_dir), *sys.path]),
        ):
            for name in _PER_DEPLOYER_MODULES:
                sys.modules.pop(name, None)
            sys.modules.update(stubs)
            spec = importlib.util.spec_from_file_location(
                f"deployer_{directory}", lambda_dir / "index.py"
            )
            assert spec is not None and spec.loader is not None
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
    finally:
        for name in set(sys.modules) - before:
            if name in stubs or _from_directory(sys.modules[name], lambda_dir):
                del sys.modules[name]
        for name in (*stubs, *_PER_DEPLOYER_MODULES):
            sys.modules.pop(name, None)
        sys.modules.update(restore)
    return module


def test_a_load_keeps_the_third_party_modules_it_imported(tmp_path, monkeypatch):
    """A module the load imported for the first time from outside the deployer's
    directory stays imported, and the deployer's own sibling module does not.

    The third-party module here is a stand-in for numpy, which cannot be imported
    a second time in one process once it is dropped from ``sys.modules``.
    """
    site = tmp_path / "site"
    site.mkdir()
    (site / "b71_third_party_probe.py").write_text("VALUE = 1\n")
    deployer_dir = tmp_path / "lambda" / "probe_deployer"
    deployer_dir.mkdir(parents=True)
    (deployer_dir / "b71_sibling_probe.py").write_text("VALUE = 2\n")
    (deployer_dir / "index.py").write_text(
        "import b71_third_party_probe\nimport b71_sibling_probe\n"
    )
    monkeypatch.syspath_prepend(str(site))
    try:
        module = _load("probe_deployer", root=tmp_path / "lambda")
        kept = sys.modules.get("b71_third_party_probe")
        assert kept is not None and kept is module.b71_third_party_probe
        assert "b71_sibling_probe" not in sys.modules
    finally:
        sys.modules.pop("b71_third_party_probe", None)
        sys.modules.pop("b71_sibling_probe", None)


def _tracking_table_definition():
    """The parent template's TrackingTable keys and indexes, as create_table takes them.

    A copy of one parse per process: parsing ``template.yaml`` was most of the
    cost of every test here, and create_table must not share nested lists between
    tests.
    """
    return copy.deepcopy(_parsed_tracking_table_definition())


@functools.lru_cache(maxsize=1)
def _parsed_tracking_table_definition():
    props = load_cfn_yaml(REPO_ROOT / "template.yaml")["Resources"]["TrackingTable"][
        "Properties"
    ]
    definition = {
        key: props[key]
        for key in ("AttributeDefinitions", "KeySchema", "GlobalSecondaryIndexes")
    }
    assert {k["AttributeName"] for k in definition["KeySchema"]} == {"PK", "SK"}
    return definition


#: The environment both deployer fixtures load a module under (fake credentials).
_DEPLOYER_ENV = {
    "AWS_DEFAULT_REGION": "us-east-1",
    "AWS_REGION": "us-east-1",
    "AWS_ACCESS_KEY_ID": "AKIA" + "IOSFODNN7EXAMPLE",
    "AWS_SECRET_ACCESS_KEY": "testing",
    "TRACKING_TABLE": TABLE_NAME,
    "TESTSET_BUCKET": BUCKET_NAME,
}


@pytest.fixture(params=sorted(DEPLOYERS))
def deployer(request):
    """(module, test set id, extra create args, table, s3, responses) per deployer."""
    env = _DEPLOYER_ENV
    test_set_id, source, extra = DEPLOYERS[request.param]
    with mock_aws(), patch.dict(os.environ, env):
        module = _load(request.param)
        table = boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName=TABLE_NAME,
            BillingMode="PAY_PER_REQUEST",
            **_tracking_table_definition(),
        )
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=BUCKET_NAME)
        responses = []

        def send(event, response, context=None):
            responses.append((response.status, response.data))

        with (
            patch.object(module, "dynamodb", boto3.resource("dynamodb")),
            patch.object(module, "s3_client", s3),
            patch.object(module, "TRACKING_TABLE", TABLE_NAME),
            patch.object(module, "TESTSET_BUCKET", BUCKET_NAME),
            patch.object(module.custom_resource, "send", send),
        ):
            yield types.SimpleNamespace(
                module=module,
                test_set_id=test_set_id,
                source=source,
                extra=extra,
                table=table,
                s3=s3,
                responses=responses,
            )


def _event(request_type="Update", version="2.0"):
    return {
        "RequestType": request_type,
        "ResourceProperties": {
            "DatasetVersion": version,
            "DatasetDescription": "from the stack",
        },
    }


def _user_row(d):
    """A set a user created in Test Studio under the deployer's id."""
    return {
        "PK": f"testset#{d.test_set_id}",
        "SK": "metadata",
        "ItemType": "testset",
        "InitialEventTime": "2026-01-01T00:00:00Z",
        "id": d.test_set_id,
        "name": d.test_set_id,
        "description": "mine",
        "fileCount": 4,
        "source": "uploaded",
        "status": "COMPLETED",
        "createdAt": "2026-01-01T00:00:00Z",
    }


def _user_set(d):
    row = _user_row(d)
    d.table.put_item(Item=row)
    return row


def _own_set(d, version="1.0"):
    row = {
        "PK": f"testset#{d.test_set_id}",
        "SK": "metadata",
        "ItemType": "testset",
        "InitialEventTime": "2026-01-01T00:00:00Z",
        "id": d.test_set_id,
        "name": "old name",
        "fileCount": 3,
        "source": d.source,
        "status": "COMPLETED",
        "datasetVersion": version,
        "createdAt": "2026-01-01T00:00:00Z",
    }
    d.table.put_item(Item=row)
    return row


def _row(d):
    key = {"PK": f"testset#{d.test_set_id}", "SK": "metadata"}
    return d.table.get_item(Key=key).get("Item")


def _create(d, version="2.0"):
    d.module.create_testset_record(version, "from the stack", 9, *d.extra)


def _deploy_writes_folder_and_row(d):
    """Stand-in for deploy_dataset: what the real one writes, minus the download."""

    def deploy(version, description):
        d.s3.put_object(
            Bucket=BUCKET_NAME, Key=f"{d.module.DATASET_PREFIX}input/a.pdf", Body=b"x"
        )
        _create(d, version)
        return {"DatasetVersion": version}

    return deploy


def _folder_keys(d):
    listed = d.s3.list_objects_v2(Bucket=BUCKET_NAME, Prefix=d.module.DATASET_PREFIX)
    return [o["Key"] for o in listed.get("Contents", [])]


@pytest.mark.unit
class TestDeployerLeavesAUserSetAlone:
    @pytest.mark.parametrize("request_type", ["Create", "Update"])
    def test_a_user_set_with_the_id_is_neither_replaced_nor_written_into(
        self, deployer, request_type
    ):
        d = deployer
        original = _user_set(d)

        deploy = MagicMock(side_effect=_deploy_writes_folder_and_row(d))
        with patch.object(d.module, "deploy_dataset", deploy):
            d.module.handler(_event(request_type), None)

        deploy.assert_not_called()

        assert _row(d) == original
        assert _folder_keys(d) == []
        # Reported, not failed: a name clash must not block a stack update.
        [(status, data)] = d.responses
        assert status == d.module.custom_resource.SUCCESS
        assert data["Status"] == "ID_IN_USE"
        assert d.test_set_id in data["Message"]

    def test_a_user_set_created_during_the_deployment_survives(self, deployer):
        # The up-front check passed; the set appears before the row is written.
        d = deployer
        created = {}

        def deploy(version, description):
            created["row"] = _user_set(d)
            _create(d, version)

        with patch.object(d.module, "deploy_dataset", deploy):
            d.module.handler(_event(), None)

        assert _row(d) == created["row"]
        [(status, data)] = d.responses
        assert status == d.module.custom_resource.SUCCESS
        assert data["Status"] == "DEPLOYMENT_FAILED"

    def test_a_failed_claim_deploys_nothing(self, deployer):
        # A claim failing for any reason other than the condition is not a clash;
        # it takes the non-blocking error path and writes no files.
        d = deployer
        deploy = MagicMock(side_effect=_deploy_writes_folder_and_row(d))
        failure = ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException"}}, "PutItem"
        )

        with (
            patch.object(d.module, "deploy_dataset", deploy),
            patch.object(d.module, "_put_own_row", side_effect=failure),
        ):
            d.module.handler(_event(), None)

        deploy.assert_not_called()
        assert _folder_keys(d) == []
        assert d.responses[0][1]["Status"] == "DEPLOYMENT_FAILED"

    def test_a_create_during_the_deployment_is_refused_by_the_claim(self, deployer):
        # Test Studio's create paths write with attribute_not_exists(PK); the claim
        # is what makes that refuse while the dataset's files are being written.
        d = deployer
        seen = {}

        def deploy(version, description):
            seen["claim"] = _row(d)
            try:
                d.table.put_item(
                    Item={**_user_row(d), "name": "a user's set"},
                    ConditionExpression="attribute_not_exists(PK)",
                )
            except ClientError as e:
                seen["refused"] = e.response["Error"]["Code"]
            return _deploy_writes_folder_and_row(d)(version, description)

        with patch.object(d.module, "deploy_dataset", deploy):
            d.module.handler(_event("Create"), None)

        assert seen["claim"]["status"] == "UPDATING"
        assert seen["claim"]["source"] == d.source
        assert seen["refused"] == "ConditionalCheckFailedException"
        assert _row(d)["status"] == "COMPLETED"

    def test_discovery_during_the_deployment_does_not_lock_it_out(self, deployer):
        # getTestSets registers a folder that has files and no row, as an upload.
        # Files land before the final record, so without the claim a poll in that
        # window would make the deployer's own set look foreign on every update.
        d = deployer

        def deploy_with_a_poll_mid_run(version, description):
            d.s3.put_object(
                Bucket=BUCKET_NAME,
                Key=f"{d.module.DATASET_PREFIX}input/a.pdf",
                Body=b"x",
            )
            try:
                d.table.put_item(
                    Item={**_user_row(d), "name": d.test_set_id},
                    ConditionExpression="attribute_not_exists(PK)",
                )
            except ClientError:
                pass
            _create(d, version)
            return {"DatasetVersion": version}

        with patch.object(d.module, "deploy_dataset", deploy_with_a_poll_mid_run):
            d.module.handler(_event("Create", version="1.0"), None)
            d.module.handler(_event("Update", version="2.0"), None)

        row = _row(d)
        assert row["source"] == d.source
        assert row["datasetVersion"] == "2.0"
        assert [r[1].get("Status") for r in d.responses] == [None, None]

    def test_the_record_writers_refuse_a_user_set(self, deployer):
        d = deployer
        original = _user_set(d)

        for write in (
            lambda: _create(d),
            lambda: d.module.create_failed_testset_record("2.0", "boom"),
        ):
            with pytest.raises(ClientError) as raised:
                write()
            assert (
                raised.value.response["Error"]["Code"]
                == "ConditionalCheckFailedException"
            )
        assert _row(d) == original

    def test_a_description_refresh_refuses_a_user_set(self, deployer):
        d = deployer
        if not hasattr(d.module, "update_description_only"):
            pytest.skip("this deployer has no description-only refresh")
        original = _user_set(d)

        with pytest.raises(ClientError) as raised:
            d.module.update_description_only("from the stack")

        assert raised.value.response["Error"]["Code"] == (
            "ConditionalCheckFailedException"
        )

        assert _row(d) == original


@pytest.mark.unit
class TestDeployerStillRefreshesItsOwnSet:
    def test_a_new_stack_creates_the_set(self, deployer):
        d = deployer

        with patch.object(d.module, "deploy_dataset", _deploy_writes_folder_and_row(d)):
            d.module.handler(_event("Create"), None)

        row = _row(d)
        assert row["source"] == d.module.DATASET_SOURCE
        assert row["datasetVersion"] == "2.0"
        assert row["status"] == "COMPLETED"
        assert _folder_keys(d) == [f"{d.module.DATASET_PREFIX}input/a.pdf"]

    def test_an_update_to_a_new_version_replaces_its_own_row(self, deployer):
        d = deployer
        _own_set(d, version="1.0")

        with patch.object(d.module, "deploy_dataset", _deploy_writes_folder_and_row(d)):
            d.module.handler(_event(version="2.0"), None)

        row = _row(d)
        assert row["datasetVersion"] == "2.0"
        assert row["fileCount"] == 9
        assert d.responses[0][1] == {"DatasetVersion": "2.0"}

    def test_a_failure_marks_its_own_row_failed(self, deployer):
        d = deployer
        _own_set(d, version="1.0")

        def deploy(version, description):
            raise RuntimeError("download failed")

        with patch.object(d.module, "deploy_dataset", deploy):
            d.module.handler(_event(), None)

        row = _row(d)
        assert row["status"] == "FAILED"
        assert row["source"] == d.module.DATASET_SOURCE

    def test_a_run_that_died_mid_deployment_is_redeployed(self, deployer):
        # A Lambda timeout reaches neither the error path nor CloudFormation, so
        # the claim stays UPDATING with some files in place. The retry at the same
        # version must deploy again, not read that as a finished deployment.
        d = deployer

        def dies_after_one_file(version, description):
            d.s3.put_object(
                Bucket=BUCKET_NAME,
                Key=f"{d.module.DATASET_PREFIX}input/a.pdf",
                Body=b"x",
            )
            raise SystemExit("timed out")

        with patch.object(d.module, "deploy_dataset", dies_after_one_file):
            with pytest.raises(SystemExit):
                d.module.handler(_event(version="2.0"), None)
        assert _row(d)["status"] == "UPDATING"

        deploy = MagicMock(side_effect=_deploy_writes_folder_and_row(d))
        with patch.object(d.module, "deploy_dataset", deploy):
            d.module.handler(_event(version="2.0"), None)

        deploy.assert_called_once()
        assert _row(d)["status"] == "COMPLETED"

    def test_a_finished_deployment_at_the_same_version_is_not_redone(self, deployer):
        # The other half: only COMPLETED is skipped, and it still is.
        d = deployer
        _own_set(d, version="2.0")
        d.s3.put_object(
            Bucket=BUCKET_NAME, Key=f"{d.module.DATASET_PREFIX}input/a.pdf", Body=b"x"
        )

        deploy = MagicMock()
        with patch.object(d.module, "deploy_dataset", deploy):
            d.module.handler(_event(version="2.0"), None)

        deploy.assert_not_called()
        assert _row(d)["status"] == "COMPLETED"

    def test_a_description_refresh_updates_its_own_row(self, deployer):
        d = deployer
        if not hasattr(d.module, "update_description_only"):
            pytest.skip("this deployer has no description-only refresh")
        _own_set(d)

        d.module.update_description_only("new words")

        assert _row(d)["description"] == "new words"

    def test_the_source_marker_is_what_the_record_writers_stamp(self, deployer):
        # The conditions compare `source`; a writer stamping a different value would make
        # the deployer treat its own row as a user's on the next update.
        d = deployer
        _create(d)
        created = _row(d)["source"]
        d.module.create_failed_testset_record("2.0", "boom")

        assert created == _row(d)["source"] == d.module.DATASET_SOURCE == d.source


#: deployer directory -> the `source` already on its rows, for a deployer that writes
#: several fixed ids from one custom resource (``TEST_SETS`` maps id -> name).
MULTI_SET_DEPLOYERS = {
    "extractbenchpro_dataset_deployer": "huggingface:llamaindex/ExtractBenchPro",
}


@pytest.fixture(params=sorted(MULTI_SET_DEPLOYERS))
def multi_set_deployer(request):
    """(module, ids, table, s3, responses) for a deployer writing several ids."""
    env = _DEPLOYER_ENV
    with mock_aws(), patch.dict(os.environ, env):
        module = _load(request.param)
        table = boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName=TABLE_NAME,
            BillingMode="PAY_PER_REQUEST",
            **_tracking_table_definition(),
        )
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=BUCKET_NAME)
        responses = []

        def send(event, response, context=None):
            responses.append((response.status, response.data))

        with (
            patch.object(module, "dynamodb", boto3.resource("dynamodb")),
            patch.object(module, "s3_client", s3),
            patch.object(module, "TRACKING_TABLE", TABLE_NAME),
            patch.object(module, "TESTSET_BUCKET", BUCKET_NAME),
            patch.object(module.custom_resource, "send", send),
        ):
            yield types.SimpleNamespace(
                module=module,
                ids=sorted(module.TEST_SETS),
                source=MULTI_SET_DEPLOYERS[request.param],
                table=table,
                s3=s3,
                responses=responses,
            )


def _multi_row(d, test_set_id):
    key = {"PK": f"testset#{test_set_id}", "SK": "metadata"}
    return d.table.get_item(Key=key).get("Item")


def _multi_user_row(test_set_id):
    return {
        "PK": f"testset#{test_set_id}",
        "SK": "metadata",
        "ItemType": "testset",
        "InitialEventTime": "2026-01-01T00:00:00Z",
        "id": test_set_id,
        "name": test_set_id,
        "description": "mine",
        "fileCount": 4,
        "source": "uploaded",
        "status": "COMPLETED",
        "createdAt": "2026-01-01T00:00:00Z",
    }


def _multi_deploy(d):
    """Stand-in for deploy_dataset: a file and a COMPLETED row per id."""

    def deploy(version, descriptions, remaining=None):
        for test_set_id in d.ids:
            d.s3.put_object(
                Bucket=BUCKET_NAME, Key=f"{test_set_id}/input/a.pdf", Body=b"x"
            )
            d.module.create_testset_record(test_set_id, version, "from the stack", 1)
        return {"DatasetVersion": version}

    return deploy


def _multi_event(version="2.0", request_type="Update"):
    return {
        "RequestType": request_type,
        "ResourceProperties": {"DatasetVersion": version},
    }


@pytest.mark.unit
class TestMultiSetDeployerLeavesUserSetsAlone:
    @pytest.mark.parametrize("held", [0, -1])
    def test_a_user_set_on_any_id_refuses_every_id(self, multi_set_deployer, held):
        d = multi_set_deployer
        user_id = d.ids[held]
        d.table.put_item(Item=_multi_user_row(user_id))
        deploy = MagicMock()
        with patch.object(d.module, "deploy_dataset", deploy):
            d.module.handler(_multi_event(), None)

        status, data = d.responses[-1]
        assert status == "SUCCESS" and data["Status"] == "ID_IN_USE"
        deploy.assert_not_called()
        assert _multi_row(d, user_id) == _multi_user_row(user_id)
        for other in d.ids:
            if other != user_id:
                assert _multi_row(d, other) is None, f"{other} was claimed"
        assert "Contents" not in d.s3.list_objects_v2(Bucket=BUCKET_NAME)

    def test_a_user_set_created_after_the_check_is_still_refused(
        self, multi_set_deployer
    ):
        d = multi_set_deployer
        user_id = d.ids[-1]
        real_check = d.module.held_by_another_set

        def check_then_race(test_set_id):
            held = real_check(test_set_id)
            if test_set_id == user_id:
                d.table.put_item(Item=_multi_user_row(user_id))
            return held

        deploy = MagicMock()
        with (
            patch.object(d.module, "held_by_another_set", check_then_race),
            patch.object(d.module, "deploy_dataset", deploy),
        ):
            d.module.handler(_multi_event(), None)

        status, data = d.responses[-1]
        assert status == "SUCCESS" and data["Status"] == "ID_IN_USE"
        deploy.assert_not_called()
        assert _multi_row(d, user_id) == _multi_user_row(user_id)

    def test_a_lost_race_puts_the_claimed_rows_back(self, multi_set_deployer):
        # An update finds both of its own sets, claims the first, and then loses
        # the second id to a user's set. The first set must be left as it was,
        # COMPLETED, not UPDATING under a deployment that never runs.
        d = multi_set_deployer
        for test_set_id in d.ids:
            d.module.create_testset_record(test_set_id, "1.0", "old", 1)
        before = {tid: _multi_row(d, tid) for tid in d.ids}
        first, last = list(d.module.TEST_SETS)[0], list(d.module.TEST_SETS)[-1]
        real_claim = d.module.claim_row

        def race_then_claim(test_set_id, version):
            if test_set_id == last:
                d.table.put_item(Item=_multi_user_row(last))
            return real_claim(test_set_id, version)

        deploy = MagicMock()
        with (
            patch.object(d.module, "claim_row", race_then_claim),
            patch.object(d.module, "deploy_dataset", deploy),
        ):
            d.module.handler(_multi_event("2.0"), None)

        status, data = d.responses[-1]
        assert status == "SUCCESS" and data["Status"] == "ID_IN_USE"
        deploy.assert_not_called()
        assert _multi_row(d, first) == before[first]
        assert _multi_row(d, last) == _multi_user_row(last)

    def test_its_own_rows_are_refreshed_on_an_update(self, multi_set_deployer):
        d = multi_set_deployer
        for test_set_id in d.ids:
            d.module.create_testset_record(test_set_id, "1.0", "old", 1)
        with patch.object(d.module, "deploy_dataset", _multi_deploy(d)):
            d.module.handler(_multi_event("2.0"), None)

        status, _ = d.responses[-1]
        assert status == "SUCCESS"
        for test_set_id in d.ids:
            row = _multi_row(d, test_set_id)
            assert row["datasetVersion"] == "2.0" and row["status"] == "COMPLETED"
            assert row["source"] == d.source == d.module.DATASET_SOURCE

    def test_a_failed_record_does_not_replace_a_user_set(self, multi_set_deployer):
        d = multi_set_deployer
        user_id = d.ids[0]
        d.table.put_item(Item=_multi_user_row(user_id))
        with pytest.raises(ClientError):
            d.module.create_failed_testset_record(user_id, "2.0", "boom")
        assert _multi_row(d, user_id) == _multi_user_row(user_id)


def test_every_test_set_deployer_is_covered():
    # A new fixed-id deployer added without this coverage fails here: one writing a
    # single id declares TEST_SET_ID, one writing several declares TEST_SETS.
    single = {
        path.parent.name
        for path in LAMBDA_ROOT.glob("*/index.py")
        if "TEST_SET_ID =" in path.read_text(encoding="utf-8")
    }
    multi = {
        path.parent.name
        for path in LAMBDA_ROOT.glob("*/index.py")
        if re.search(r"^TEST_SETS\s*=", path.read_text(encoding="utf-8"), re.M)
    }
    assert single == set(DEPLOYERS)
    assert multi == set(MULTI_SET_DEPLOYERS)


# --- the custom-resource contract's Delete ------------------------------------


from idp_common.cfn import custom_resource as cr  # noqa: E402
from idp_common.cfn import testing as cr_testing  # noqa: E402


def _status_is(monkeypatch, status):
    """The stack status the contract reads, and a record of every read. The deployer
    fixtures already capture the response through ``custom_resource.send``."""
    reads = []

    def stack_status(event):
        reads.append(event)
        return None if cr.is_terraform(event) else status

    monkeypatch.setattr(cr, "stack_status", stack_status)
    return reads


#: One row of the contract's table, the stack delete, stands for all of them. Each
#: deployer passes neither ``destroy`` nor ``remove_created``, so ``run`` answers its
#: Delete before it reads the stack status, and every row runs the same lines.
#: ``reads == []`` below is what holds that for every row at once: a deployer that
#: gained a Delete callback would read the status in each of them, including this
#: one, where a callback that removes only on a rollback Delete would not otherwise
#: be seen.
DELETE_ROW = next(
    row for row in cr_testing.DELETE_ROWS if row[2] is cr.DeleteKind.STACK_DELETE
)


@pytest.mark.unit
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "created"])
def test_a_delete_keeps_the_set(deployer, monkeypatch, adopted):
    """The deployer's test set outlives the resource: a Delete removes neither its
    row nor its files, and is answered SUCCESS. One row of the contract's table is
    enough because ``custom_resource.run`` answers a Delete with no ``destroy`` and
    no ``remove_created`` before it classifies it (see ``DELETE_ROW``)."""
    status, stack_id, _kind = DELETE_ROW
    d = deployer
    d.module.create_testset_record("2.0", "from the stack", 1, *d.extra)
    d.s3.put_object(
        Bucket=BUCKET_NAME, Key=f"{d.module.DATASET_PREFIX}input/a.pdf", Body=b"x"
    )
    before = (_row(d), _folder_keys(d))
    reads = _status_is(monkeypatch, status)
    pid = cr.physical_id_with("test-stack-Resource", adopted=adopted)
    d.module.handler(
        cr_testing.event("Delete", physical_id=pid, stack_id=stack_id), None
    )
    assert d.responses == [(cr.SUCCESS, {})]
    assert (_row(d), _folder_keys(d)) == before
    # Nothing to decide, so the stack status is not even read.
    assert reads == []


@pytest.mark.unit
def test_a_multi_set_delete_keeps_every_set(multi_set_deployer, monkeypatch):
    status, stack_id, _kind = DELETE_ROW
    d = multi_set_deployer
    for test_set_id in d.ids:
        d.module.create_testset_record(test_set_id, "2.0", "from the stack", 1)
    before = [_multi_row(d, test_set_id) for test_set_id in d.ids]
    reads = _status_is(monkeypatch, status)
    d.module.handler(
        cr_testing.event("Delete", physical_id="p", stack_id=stack_id), None
    )
    assert d.responses == [(cr.SUCCESS, {})]
    assert [_multi_row(d, test_set_id) for test_set_id in d.ids] == before
    # As for the single-set deployers: the status is not read, so no row of the
    # contract's table can make it remove anything.
    assert reads == []


@pytest.mark.unit
def test_a_create_over_its_own_deployed_version_adopts_it(deployer, monkeypatch):
    """A Create (a new logical id during an upgrade) finds this deployer's COMPLETED
    row at the same version, with its files, and keeps it instead of redeploying."""
    d = deployer
    d.module.create_testset_record("2.0", "old text", 1, *d.extra)
    d.s3.put_object(
        Bucket=BUCKET_NAME, Key=f"{d.module.DATASET_PREFIX}input/a.pdf", Body=b"x"
    )
    files = _folder_keys(d)
    _status_is(monkeypatch, "UPDATE_IN_PROGRESS")
    deploy = MagicMock()
    with patch.object(d.module, "deploy_dataset", deploy):
        d.module.handler(
            cr_testing.event(
                "Create", {"DatasetVersion": "2.0", "DatasetDescription": "new text"}
            ),
            None,
        )
    [(status, data)] = d.responses
    assert status == cr.SUCCESS and "already exists" in data["Message"]
    deploy.assert_not_called()
    assert _row(d)["status"] == "COMPLETED"
    assert _folder_keys(d) == files
