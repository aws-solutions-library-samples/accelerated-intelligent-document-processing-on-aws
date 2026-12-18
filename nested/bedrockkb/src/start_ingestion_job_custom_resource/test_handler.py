# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for the StartIngestionJobFunction custom resource handler.

Run with::

    cd nested/bedrockkb/src/start_ingestion_job_custom_resource
    python -m pytest test_handler.py -v
"""

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from idp_common.cfn import custom_resource as cr
from idp_common.cfn import testing

sys.path.insert(0, str(Path(__file__).parent))


@pytest.fixture
def mock_client():
    """Patch the module-level bedrock-agent client."""
    import handler

    client = MagicMock()
    client.exceptions.ResourceNotFoundException = type(
        "ResourceNotFoundException", (Exception,), {}
    )
    client.exceptions.ConflictException = type("ConflictException", (Exception,), {})
    with patch.object(handler, "CLIENT", client):
        yield client


@pytest.fixture(autouse=True)
def fast_sleep():
    """Make the polling loop instant."""
    with patch("time.sleep"):
        yield


def _list_jobs_pages(jobs):
    return [{"ingestionJobSummaries": jobs}]


def test_delete_with_no_running_jobs_succeeds(mock_client):
    import handler

    paginator = MagicMock()
    paginator.paginate.return_value = _list_jobs_pages([])
    mock_client.get_paginator.return_value = paginator

    handler.stop_running_ingestion_jobs("kb-1", "ds-1")

    mock_client.stop_ingestion_job.assert_not_called()


def test_delete_stops_in_progress_job_and_polls_to_terminal(mock_client):
    import handler

    paginator = MagicMock()

    def paginate(knowledgeBaseId, dataSourceId, filters):
        status = filters[0]["values"][0]
        if status == "IN_PROGRESS":
            return _list_jobs_pages([{"ingestionJobId": "job-1"}])
        return _list_jobs_pages([])

    paginator.paginate.side_effect = paginate
    mock_client.get_paginator.return_value = paginator

    mock_client.get_ingestion_job.side_effect = [
        {"ingestionJob": {"status": "STOPPING"}},
        {"ingestionJob": {"status": "STOPPED"}},
    ]

    handler.stop_running_ingestion_jobs("kb-1", "ds-1")

    mock_client.stop_ingestion_job.assert_called_once_with(
        knowledgeBaseId="kb-1", dataSourceId="ds-1", ingestionJobId="job-1"
    )
    assert mock_client.get_ingestion_job.call_count == 2


def test_delete_tolerates_resource_not_found_on_stop(mock_client):
    import handler

    paginator = MagicMock()
    paginator.paginate.return_value = _list_jobs_pages([{"ingestionJobId": "job-1"}])
    mock_client.get_paginator.return_value = paginator

    mock_client.stop_ingestion_job.side_effect = (
        mock_client.exceptions.ResourceNotFoundException()
    )
    mock_client.get_ingestion_job.side_effect = (
        mock_client.exceptions.ResourceNotFoundException()
    )

    handler.stop_running_ingestion_jobs("kb-1", "ds-1")


def test_delete_tolerates_conflict_on_stop(mock_client):
    import handler

    paginator = MagicMock()
    paginator.paginate.return_value = _list_jobs_pages([{"ingestionJobId": "job-1"}])
    mock_client.get_paginator.return_value = paginator

    mock_client.stop_ingestion_job.side_effect = (
        mock_client.exceptions.ConflictException()
    )
    mock_client.get_ingestion_job.return_value = {"ingestionJob": {"status": "STOPPED"}}

    handler.stop_running_ingestion_jobs("kb-1", "ds-1")


def test_delete_does_not_raise_when_list_fails(mock_client):
    import handler

    paginator = MagicMock()
    paginator.paginate.side_effect = RuntimeError("API unavailable")
    mock_client.get_paginator.return_value = paginator

    handler.stop_running_ingestion_jobs("kb-1", "ds-1")

    mock_client.stop_ingestion_job.assert_not_called()


def test_delete_times_out_without_raising(mock_client):
    import handler

    paginator = MagicMock()
    paginator.paginate.return_value = _list_jobs_pages([{"ingestionJobId": "job-1"}])
    mock_client.get_paginator.return_value = paginator

    mock_client.get_ingestion_job.return_value = {
        "ingestionJob": {"status": "STOPPING"}
    }

    monotonic = iter([0.0, 0.0] + [handler.MAX_WAIT_SECONDS + 1] * 100)

    with patch("time.monotonic", side_effect=lambda: next(monotonic)):
        handler.stop_running_ingestion_jobs("kb-1", "ds-1")


def _cfn_event(request_type, properties, physical_id=None, stack_id=testing.STACK_ID):
    return testing.event(
        request_type, properties, physical_id=physical_id, stack_id=stack_id
    )


PROPS = {"knowledgeBaseId": "kb-1", "dataSourceId": "ds-1"}


def test_lambda_handler_delete_always_sends_success(mock_client, monkeypatch):
    import handler

    harness = testing.Harness(monkeypatch, "DELETE_IN_PROGRESS")
    paginator = MagicMock()
    paginator.paginate.return_value = _list_jobs_pages([])
    mock_client.get_paginator.return_value = paginator

    response = harness.invoke(
        handler.lambda_handler, _cfn_event("Delete", PROPS, physical_id="kb-1/ds-1")
    )
    assert response.status == "SUCCESS"


def test_lambda_handler_delete_recovers_ids_from_physical_resource_id(
    mock_client, monkeypatch
):
    import handler

    harness = testing.Harness(monkeypatch, "DELETE_IN_PROGRESS")
    paginator = MagicMock()
    paginator.paginate.return_value = _list_jobs_pages([])
    mock_client.get_paginator.return_value = paginator

    harness.invoke(
        handler.lambda_handler,
        _cfn_event("Delete", {}, physical_id="kb-from-physid/ds-from-physid"),
    )

    # Confirm we attempted to list jobs against the parsed-out ids.
    paginator.paginate.assert_any_call(
        knowledgeBaseId="kb-from-physid",
        dataSourceId="ds-from-physid",
        filters=[{"attribute": "STATUS", "operator": "EQ", "values": ["STARTING"]}],
    )


def test_lambda_handler_create_starts_job(mock_client, monkeypatch):
    import handler

    harness = testing.Harness(monkeypatch, "CREATE_IN_PROGRESS")
    mock_client.start_ingestion_job.return_value = {
        "ingestionJob": {"ingestionJobId": "job-1"}
    }
    response = harness.invoke(handler.lambda_handler, _cfn_event("Create", PROPS))

    mock_client.start_ingestion_job.assert_called_once()
    base, record = cr.split_physical_id(response.physical_id)
    assert base == "kb-1/ds-1"
    assert record == {"job": "job-1"}


# --- the custom-resource contract ------------------------------------------------


def test_create_adopts_a_job_that_is_already_running(mock_client, monkeypatch):
    """A running job (ConflictException) used to fail nothing but was not recorded;
    now it is adopted, so a rollback does not stop it."""
    import handler

    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    mock_client.start_ingestion_job.side_effect = (
        mock_client.exceptions.ConflictException("running")
    )
    response = harness.invoke(handler.lambda_handler, _cfn_event("Create", PROPS))
    assert response.status == "SUCCESS"
    assert cr.split_physical_id(response.physical_id) == (
        "kb-1/ds-1",
        {"adopted": True},
    )


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "created"])
def test_delete_follows_the_table(mock_client, monkeypatch, row, adopted):
    import handler

    status, stack_id, kind = row
    harness = testing.Harness(monkeypatch, status)
    paginator = MagicMock()
    paginator.paginate.return_value = _list_jobs_pages(
        [{"ingestionJobId": "job-other", "status": "IN_PROGRESS"}]
    )
    mock_client.get_paginator.return_value = paginator
    mock_client.get_ingestion_job.return_value = {"ingestionJob": {"status": "STOPPED"}}
    companion = {} if adopted else {"job": "job-mine"}
    pid = cr.physical_id_with("kb-1/ds-1", adopted=adopted, companion=companion)

    response = harness.invoke(
        handler.lambda_handler,
        _cfn_event("Delete", PROPS, physical_id=pid, stack_id=stack_id),
    )
    assert response.status == "SUCCESS"
    stopped = {
        c.kwargs["ingestionJobId"]
        for c in mock_client.stop_ingestion_job.call_args_list
    }
    action = testing.expected_action(kind, adopted)
    expected = {
        cr.DeleteAction.DESTROY: {"job-other"},
        cr.DeleteAction.REMOVE_CREATED: {"job-mine"},
        cr.DeleteAction.KEEP: set(),
    }[action]
    assert stopped == expected, (kind, adopted)


def test_the_cleanup_delete_does_not_stop_the_successors_job(mock_client, monkeypatch):
    """What the old code did: the replaced resource's Delete stopped the job its
    successor had just started."""
    import handler

    harness = testing.Harness(monkeypatch, "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS")
    harness.invoke(
        handler.lambda_handler, _cfn_event("Delete", PROPS, physical_id="kb-1/ds-1")
    )
    mock_client.stop_ingestion_job.assert_not_called()
    mock_client.get_paginator.assert_not_called()


@pytest.mark.parametrize(
    "cleanup,stops",
    [
        (cr.Cleanup.REMOVED, True),
        (cr.Cleanup.REPLACED, True),
        (cr.Cleanup.RENAMED, False),
        (cr.Cleanup.UNKNOWN, False),
    ],
    ids=lambda v: getattr(v, "value", str(v)),
)
def test_a_cleanup_delete_stops_jobs_only_when_the_data_source_goes(
    mock_client, monkeypatch, cleanup, stops
):
    """Review: an update that removes the data source must still stop its running
    jobs, or the data source cannot be deleted; a rename leaves the successor's job."""
    import handler

    testing.Harness(monkeypatch, "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS")
    monkeypatch.setattr(cr, "classify_cleanup", lambda _event: cleanup)
    # (the classification itself, over this template's resources, is the next test)
    paginator = MagicMock()
    paginator.paginate.return_value = _list_jobs_pages(
        [{"ingestionJobId": "job-other", "status": "IN_PROGRESS"}]
    )
    mock_client.get_paginator.return_value = paginator
    mock_client.get_ingestion_job.return_value = {"ingestionJob": {"status": "STOPPED"}}
    handler.lambda_handler(_cfn_event("Delete", PROPS, physical_id="kb-1/ds-1"), None)
    stopped = {
        c.kwargs["ingestionJobId"]
        for c in mock_client.stop_ingestion_job.call_args_list
    }
    assert stopped == ({"job-other"} if stops else set())


def _template_job_resources():
    """The two job resources as nested/bedrockkb/template.yaml declares them."""
    import pathlib

    import yaml

    class _Loader(yaml.SafeLoader):
        pass

    _Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
    path = pathlib.Path(__file__).resolve().parents[2] / "template.yaml"
    resources = yaml.load(path.read_text(), Loader=_Loader)["Resources"]
    return {
        name: body["Type"]
        for name, body in resources.items()
        if name in ("StartWebIngestionJob", "StartS3IngestionJob")
    }


def test_switching_the_data_source_stops_the_removed_one_s_jobs(
    mock_client, monkeypatch
):
    """Round 2's finding: the two job resources share the generic type, so the one
    that remains must not read as the removed one's successor. Driven through the
    real classifier, over the types the template declares."""
    import handler

    types = _template_job_resources()
    assert set(types) == {"StartWebIngestionJob", "StartS3IngestionJob"}
    assert types["StartWebIngestionJob"] == types["StartS3IngestionJob"]
    testing.Harness(
        monkeypatch,
        "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS",
        [
            testing.resource(
                "StartWebIngestionJob",
                types["StartWebIngestionJob"],
                "DELETE_IN_PROGRESS",
                physical_id="kb-1/ds-web",
            ),
            testing.resource(
                "StartS3IngestionJob",
                types["StartS3IngestionJob"],
                physical_id="kb-1/ds-s3",
            ),
        ],
    )
    paginator = MagicMock()
    paginator.paginate.return_value = _list_jobs_pages(
        [{"ingestionJobId": "job-web", "status": "IN_PROGRESS"}]
    )
    mock_client.get_paginator.return_value = paginator
    mock_client.get_ingestion_job.return_value = {"ingestionJob": {"status": "STOPPED"}}
    event = _cfn_event("Delete", PROPS, physical_id="kb-1/ds-web")
    event["LogicalResourceId"] = "StartWebIngestionJob"
    event["ResourceType"] = types["StartWebIngestionJob"]
    handler.lambda_handler(event, None)
    stopped = {
        c.kwargs["ingestionJobId"]
        for c in mock_client.stop_ingestion_job.call_args_list
    }
    assert stopped == {"job-web"}
