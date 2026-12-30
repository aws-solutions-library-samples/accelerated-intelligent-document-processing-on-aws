# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Who may delete a fine-tuning job: its starter, or an Admin.

A job records the verified Cognito ``sub`` of whoever started it. Deleting a job
also deletes its custom model deployment, so an Author deletes only a job they
started, and a job that records no starter is an Admin's to delete. Anyone
else is refused with a 403 that says why, since every signed-in user can list
the jobs; a missing job is not found.
"""

import importlib.util
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("TRACKING_TABLE", "IDP-TrackingTable")

pytestmark = pytest.mark.unit


def _load_index():
    spec = importlib.util.spec_from_file_location(
        "finetuning_jobs_index_owner", Path(__file__).with_name("index.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["finetuning_jobs_index_owner"] = module
    spec.loader.exec_module(module)
    return module


index = _load_index()

AUTHOR_SUB = "sub-author"


class _Table:
    """The tracking table rows a fine-tuning job uses, keyed by PK."""

    def __init__(self):
        self.rows = {}
        self.deleted = []

    def get_item(self, Key):
        row = self.rows.get(Key["PK"])
        return {"Item": dict(row)} if row else {}

    def put_item(self, Item):
        self.rows[Item["PK"]] = dict(Item)

    def update_item(self, Key, **_):
        pass

    def delete_item(self, Key):
        self.deleted.append(Key["PK"])
        self.rows.pop(Key["PK"], None)


@pytest.fixture
def table(monkeypatch):
    table = _Table()
    resource = MagicMock()
    resource.Table.return_value = table
    monkeypatch.setattr(index, "dynamodb", resource)
    bedrock = MagicMock()
    monkeypatch.setattr(index, "bedrock_client", bedrock)
    table.bedrock = bedrock
    for job_id, created_by in (
        ("mine", AUTHOR_SUB),
        ("theirs", "sub-someone-else"),
        ("unstamped", None),
    ):
        row = {
            "PK": f"{index.FINETUNING_JOB_PREFIX}{job_id}",
            "SK": "metadata",
            "id": job_id,
            "status": "COMPLETED",
            "customModelDeploymentArn": f"arn:deployment/{job_id}",
        }
        if created_by:
            row["createdBy"] = created_by
        table.put_item(row)
    return table


def _event(field, arguments, groups=("Author",), sub=AUTHOR_SUB):
    claims = {"cognito:groups": list(groups), "email": "a@example.com"}
    if sub:
        claims["sub"] = sub
    return {
        "info": {"fieldName": field},
        "arguments": arguments,
        "identity": {"claims": claims},
    }


def _delete(job_id, **kwargs):
    return index.lambda_handler(
        _event("deleteFinetuningJob", {"jobId": job_id}, **kwargs), None
    )


@pytest.mark.parametrize("job_id", ["theirs", "unstamped"])
def test_an_author_cannot_delete_a_job_they_did_not_start(table, job_id):
    before = dict(table.rows)
    with pytest.raises(PermissionError) as excinfo:
        _delete(job_id)
    assert str(excinfo.value) == index.DELETE_NOT_STARTER_REFUSAL
    assert table.rows == before
    assert table.deleted == []
    table.bedrock.delete_custom_model_deployment.assert_not_called()


def test_a_missing_job_is_not_found(table):
    with pytest.raises(ValueError, match="Job not found: never-existed"):
        _delete("never-existed")
    assert table.deleted == []


def test_an_author_with_no_sub_claim_deletes_nothing(table):
    with pytest.raises(PermissionError):
        _delete("mine", sub="")
    assert table.deleted == []


def test_an_author_deletes_a_job_they_started(table):
    assert _delete("mine") is True
    assert table.deleted == [f"{index.FINETUNING_JOB_PREFIX}mine"]
    table.bedrock.delete_custom_model_deployment.assert_called_once()


@pytest.mark.parametrize("job_id", ["mine", "theirs", "unstamped"])
def test_an_admin_deletes_any_job(table, job_id):
    assert _delete(job_id, groups=("Admin",), sub="sub-admin") is True
    assert table.deleted == [f"{index.FINETUNING_JOB_PREFIX}{job_id}"]


def test_a_new_job_records_its_starter(table, monkeypatch):
    monkeypatch.setattr(
        index,
        "validate_test_set_for_finetuning",
        lambda test_set_id: {"isValid": True, "errors": []},
    )
    monkeypatch.setattr(index, "STEP_FUNCTIONS_ARN", "")
    index.lambda_handler(
        _event(
            "createFinetuningJob",
            {
                "input": {
                    "testSetId": "ts",
                    "baseModel": index.SUPPORTED_BASE_MODELS[0]["id"],
                    "jobName": "j",
                }
            },
        ),
        None,
    )
    (row,) = [
        r for r in table.rows.values() if r["id"] not in ("mine", "theirs", "unstamped")
    ]
    assert row["createdBy"] == AUTHOR_SUB
    # The starter is recorded on the row, never returned by the API.
    assert "createdBy" not in index._format_job_for_graphql(row)
