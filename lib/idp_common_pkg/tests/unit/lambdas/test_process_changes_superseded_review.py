# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""processChanges records an Admin's saved edits to a finished review.

An Admin may save edits to, and so reprocess, a document whose review has
finished. That supersedes the review, and the document's review history
(``HITLReviewHistory``) records it with the entry a reprocess records
(``idp_common.run_plan.reprocess.superseded_review_entry``): who saved the edits,
when, the step the run starts at, and the review that was superseded. The web
UI's Review Activity lists that entry.
"""

import importlib.util
import os
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from idp_common.run_plan import reprocess
from idp_common.run_plan.models import RunKind, RunPlan

_REPO_ROOT = os.path.join(os.path.dirname(__file__), "../../../../..")

_ENV = {
    "AWS_REGION": "us-east-1",
    "INPUT_BUCKET": "input-bucket",
    "OUTPUT_BUCKET": "output-bucket",
    "QUEUE_URL": "https://sqs.us-east-1.amazonaws.com/1/q",
    "WORKING_BUCKET": "working-bucket",
    "TRACKING_TABLE": "tracking",
}

#: The review attributes of the row before the call, as read_review_record answers.
_RECORD = {
    "HITLStatus": "Review Completed",
    "HITLReviewedBy": "reviewer",
    "HITLReviewedByEmail": "reviewer@example.com",
    "HITLReviewHistory": [{"action": "complete", "user": "reviewer@example.com"}],
}

#: The planned run the response lists.
_PLANNED = MagicMock(steps=[], start_step="policy_rule_validation")


@pytest.fixture
def resolver():
    with patch.dict(os.environ, _ENV):
        with patch("boto3.client"), patch("boto3.resource"):
            spec = importlib.util.spec_from_file_location(
                "process_changes_superseded_review_index",
                os.path.join(
                    _REPO_ROOT,
                    "nested/api-resolvers/src/lambda/process_changes_resolver/index.py",
                ),
            )
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            yield mod


def _event():
    """An Admin caller: a finished review refuses every other role."""
    return {
        "info": {"fieldName": "processChanges"},
        "identity": {
            "username": "admin-user",
            "claims": {
                "email": "admin@example.com",
                "cognito:username": "admin-user",
                "sub": "0000-admin-sub",
                "cognito:groups": ["Admin"],
            },
        },
        "arguments": {"objectKey": "packet.pdf", "modifiedSections": []},
    }


def _run(resolver, hitl_status, record=None):
    """Call processChanges on a document in this review state.

    Returns the response, the document service double, and the order in which
    the history was appended and the run was sent.
    """
    document = MagicMock()
    document.hitl_status = hitl_status
    document.hitl_sections_pending = []
    document.hitl_sections_completed = ["1"]
    document.sections = []
    document.pages = {}
    service = MagicMock()
    service.get_document.return_value = document
    service.read_review_record.return_value = dict(
        _RECORD if record is None else record
    )
    order = []
    service.append_review_history.side_effect = lambda *a, **k: order.append("history")

    def send(*args, **kwargs):
        order.append("sent")
        return "message-id"

    plan = RunPlan(kind=RunKind.SAVED_EDITS, start="policy_rule_validation")
    with (
        patch.dict(os.environ, _ENV),
        patch.object(resolver, "create_document_service", return_value=service),
        patch.object(resolver.boto3, "resource", return_value=MagicMock()),
        patch.object(resolver, "_processing_mode", return_value=MagicMock()),
        patch.object(resolver, "_run_plan_for", return_value=plan),
        patch.object(resolver, "_planned_run_for", return_value=_PLANNED),
        patch.object(resolver, "clear_for_start", return_value=()),
        patch.object(resolver, "send_run", side_effect=send),
    ):
        response = resolver.handler(_event(), None)
    return response, service, order


def _entries(service):
    return [
        entry
        for call in service.append_review_history.call_args_list
        for entry in call.args[1]
    ]


@pytest.mark.unit
@pytest.mark.parametrize(
    "status", ["Review Completed", "Review Skipped", "Completed", "COMPLETED"]
)
def test_saved_edits_to_a_finished_review_are_recorded(resolver, status):
    response, service, order = _run(resolver, status, {**_RECORD, "HITLStatus": status})

    assert response["success"] is True
    (entry,) = _entries(service)
    assert service.append_review_history.call_args.args[0] == "packet.pdf"
    assert entry["action"] == reprocess.SUPERSEDED_BY_REPROCESS
    assert entry["user"] == "admin@example.com"
    assert entry["requestedVia"] == "api"
    assert entry["runKind"] == RunKind.SAVED_EDITS.value
    assert entry["startStep"] == "policy_rule_validation"
    assert entry["supersededStatus"] == status
    assert entry["supersededReviewBy"] == "reviewer@example.com"
    datetime.fromisoformat(entry["timestamp"])
    # Recorded before the run is queued, so a failed append queues nothing.
    assert order == ["history", "sent"]


@pytest.mark.unit
def test_the_entry_is_the_one_a_reprocess_records(resolver):
    """One writer of the entry's shape: the resolver calls the library builder."""
    with patch.object(
        reprocess,
        "superseded_review_entry",
        wraps=reprocess.superseded_review_entry,
    ) as builder:
        _, service, _ = _run(resolver, "Review Completed")
    builder.assert_called_once()
    record, _document = builder.call_args.args
    assert record == _RECORD
    assert builder.call_args.kwargs == {
        "actor": "admin@example.com",
        "requested_via": "api",
        "run_kind": RunKind.SAVED_EDITS,
        "start": "policy_rule_validation",
    }
    assert len(_entries(service)) == 1


@pytest.mark.unit
@pytest.mark.parametrize(
    "dropped, expected",
    [(("email",), "admin-user"), (("email", "cognito:username"), "0000-admin-sub")],
)
def test_a_caller_with_no_email_is_recorded_by_username(resolver, dropped, expected):
    """As the reprocess resolver names who asked: the email claim alone, else the
    ``cognito:username`` claim, else the ``sub``."""
    event = _event()
    for claim in dropped:
        del event["identity"]["claims"][claim]
    document = MagicMock(hitl_status="Review Completed", sections=[], pages={})
    service = MagicMock()
    service.get_document.return_value = document
    service.read_review_record.return_value = dict(_RECORD)
    plan = RunPlan(kind=RunKind.SAVED_EDITS, start="policy_rule_validation")
    with (
        patch.dict(os.environ, _ENV),
        patch.object(resolver, "create_document_service", return_value=service),
        patch.object(resolver.boto3, "resource", return_value=MagicMock()),
        patch.object(resolver, "_processing_mode", return_value=MagicMock()),
        patch.object(resolver, "_run_plan_for", return_value=plan),
        patch.object(resolver, "_planned_run_for", return_value=_PLANNED),
        patch.object(resolver, "clear_for_start", return_value=()),
        patch.object(resolver, "send_run", return_value="message-id"),
    ):
        resolver.handler(event, None)
    (entry,) = _entries(service)
    assert entry["user"] == expected


@pytest.mark.unit
def test_a_failed_append_queues_no_run(resolver):
    document = MagicMock(hitl_status="Review Completed", sections=[], pages={})
    service = MagicMock()
    service.get_document.return_value = document
    service.read_review_record.return_value = dict(_RECORD)
    service.append_review_history.side_effect = RuntimeError("write failed")
    plan = RunPlan(kind=RunKind.SAVED_EDITS, start="policy_rule_validation")
    sender = MagicMock(return_value="message-id")
    with (
        patch.dict(os.environ, _ENV),
        patch.object(resolver, "create_document_service", return_value=service),
        patch.object(resolver.boto3, "resource", return_value=MagicMock()),
        patch.object(resolver, "_processing_mode", return_value=MagicMock()),
        patch.object(resolver, "_run_plan_for", return_value=plan),
        patch.object(resolver, "_planned_run_for", return_value=_PLANNED),
        patch.object(resolver, "clear_for_start", return_value=()),
        patch.object(resolver, "send_run", sender),
    ):
        response = resolver.handler(_event(), None)
    assert response["success"] is False
    sender.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize("status", [None, "InProgress", "PendingReview"])
def test_a_review_that_is_not_finished_records_no_supersede(resolver, status):
    """An open review is completed by the save, not superseded, and a document
    with no review has nothing to supersede."""
    _, service, _ = _run(resolver, status)
    assert not [
        e
        for e in _entries(service)
        if e.get("action") == reprocess.SUPERSEDED_BY_REPROCESS
    ]
    service.read_review_record.assert_not_called()
