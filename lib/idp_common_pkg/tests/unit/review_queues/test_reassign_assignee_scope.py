# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""An Admin assigns an item only to an Annotator whose configuration scope admits it.

The assignee's own calls are held to their ``allowedConfigVersions``
(``test_item_operations_profile_scope.py``), so an item outside it could never be
opened, released or finished by them. ``reassign`` therefore resolves the
assignee's scope and refuses such an assignment before anything is written or
anyone is notified. A lookup that fails refuses as well, and an item inside the
scope is still assigned.
"""

import time
from unittest.mock import MagicMock

import pytest

from idp_common.review_queues.caller_scope import user_scope_lookup
from idp_common.review_queues.directory import QueueDirectory
from idp_common.review_queues.exceptions import ReviewValidationError
from idp_common.review_queues.models import (
    CallerContext,
    ReviewItemRecord,
    UserInfo,
)
from idp_common.review_queues.queue_defs import QueueDefinition
from idp_common.review_queues.service import ReviewQueueService
from idp_common.review_queues.store import ReviewStore, item_to_dynamo

ANN = "ann@example.com"
ADMIN_ANN = "boss@example.com"
CYCLE = "0" * 21
IN_SCOPE = "profile-a"
OUT_OF_SCOPE = "profile-b"

ADMIN = CallerContext(
    reviewer_key="admin@example.com",
    email="admin@example.com",
    groups=frozenset({"Admin"}),
    is_admin=True,
)


def _lookup(email):
    groups = {
        ANN: {"Annotator"},
        ADMIN_ANN: {"Admin", "Annotator"},
    }.get(email)
    return UserInfo(
        email=email,
        exists=groups is not None,
        groups=frozenset(groups or ()),
        issued_email=email.capitalize(),
        sub=f"sub-{email}",
    )


def _service(review_table, monkeypatch, scope_lookup):
    monkeypatch.setenv("HITL_TABLE_NAME", review_table)
    directory = QueueDirectory()
    directory.queue_defs.put(
        QueueDefinition(id="claims", eligible_annotators=[ANN, ADMIN_ANN]),
        create=True,
    )
    directory.invalidate()
    return ReviewQueueService(
        ReviewStore(review_table),
        directory,
        notifier=MagicMock(),
        s3=MagicMock(),
        user_lookup=_lookup,
        scope_lookup=scope_lookup,
    )


_clock = [int(time.time() * 1000)]


def _seed(service, doc_key, profile):
    _clock[0] += 1000
    record = ReviewItemRecord(
        doc_key=doc_key,
        cycle_id=CYCLE,
        profile=profile,
        queue="claims",
        state="OPEN",
        enqueued_at="2026-12-23T00:00:00.000Z",
        enqueued_at_ms=_clock[0],
        sections=["1"],
        version=1,
    )
    service.store.client.put_item(item_to_dynamo(record))


@pytest.mark.unit
class TestReassignHoldsTheAssigneeToTheirScope:
    def test_an_item_outside_the_assignees_scope_is_refused(
        self, review_table, monkeypatch
    ):
        service = _service(review_table, monkeypatch, lambda info: [IN_SCOPE])
        _seed(service, "out.pdf", OUT_OF_SCOPE)
        with pytest.raises(ReviewValidationError) as exc:
            service.reassign(ADMIN, "out.pdf", CYCLE, ANN)
        assert exc.value.code == "ASSIGNEE_NOT_ELIGIBLE"
        assert service.store.get_item("out.pdf").state == "OPEN"
        service.notify.item_reassigned.assert_not_called()

    def test_an_item_inside_the_assignees_scope_is_assigned(
        self, review_table, monkeypatch
    ):
        service = _service(review_table, monkeypatch, lambda info: [IN_SCOPE])
        _seed(service, "in.pdf", IN_SCOPE)
        view = service.reassign(ADMIN, "in.pdf", CYCLE, ANN)
        assert view.state == "CLAIMED"
        service.notify.item_reassigned.assert_called_once()

    def test_an_unrestricted_assignee_is_assigned_any_profile(
        self, review_table, monkeypatch
    ):
        service = _service(review_table, monkeypatch, lambda info: None)
        _seed(service, "any.pdf", OUT_OF_SCOPE)
        assert service.reassign(ADMIN, "any.pdf", CYCLE, ANN).state == "CLAIMED"

    def test_a_failed_scope_lookup_refuses_the_assignment(
        self, review_table, monkeypatch
    ):
        def broken(info):
            raise RuntimeError("table unavailable")

        service = _service(review_table, monkeypatch, broken)
        _seed(service, "x.pdf", IN_SCOPE)
        with pytest.raises(ReviewValidationError) as exc:
            service.reassign(ADMIN, "x.pdf", CYCLE, ANN)
        assert exc.value.code == "ASSIGNEE_NOT_ELIGIBLE"
        assert service.store.get_item("x.pdf").state == "OPEN"
        service.notify.item_reassigned.assert_not_called()

    def test_an_admin_assignee_is_not_looked_up(self, review_table, monkeypatch):
        lookup = MagicMock(return_value=[IN_SCOPE])
        service = _service(review_table, monkeypatch, lookup)
        _seed(service, "a.pdf", OUT_OF_SCOPE)
        assert service.reassign(ADMIN, "a.pdf", CYCLE, ADMIN_ANN).state == "CLAIMED"
        lookup.assert_not_called()

    def test_the_lookup_receives_the_stored_address_and_sub(
        self, review_table, monkeypatch
    ):
        lookup = MagicMock(return_value=None)
        service = _service(review_table, monkeypatch, lookup)
        _seed(service, "k.pdf", IN_SCOPE)
        service.reassign(ADMIN, "k.pdf", CYCLE, ANN)
        info = lookup.call_args.args[0]
        assert info.issued_email == ANN.capitalize()
        assert info.sub == f"sub-{ANN}"


@pytest.mark.unit
def test_user_scope_lookup_passes_the_issued_identity(monkeypatch):
    calls = {}

    def fake_resolve(email, **kwargs):
        calls["email"] = email
        calls.update(kwargs)
        return ["p"]

    monkeypatch.setattr(
        "idp_common.review_queues.caller_scope.resolve_allowed_config_versions",
        fake_resolve,
    )
    lookup = user_scope_lookup(
        cache={}, dynamodb=object(), users_table_name="UsersTable"
    )
    info = UserInfo(
        email="mixed@example.com",
        exists=True,
        issued_email="Mixed@Example.com",
        sub="abc",
    )
    assert lookup(info) == ["p"]
    assert calls["email"] == "Mixed@Example.com"
    assert calls["caller_sub"] == "abc"
    assert calls["users_table_name"] == "UsersTable"


@pytest.mark.unit
def test_user_scope_lookup_builds_its_dynamodb_resource_once_on_first_use(
    monkeypatch,
):
    built = []
    resource = object()

    def fake_resource(name):
        built.append(name)
        return resource

    seen = []
    monkeypatch.setattr("boto3.resource", fake_resource)
    monkeypatch.setattr(
        "idp_common.review_queues.caller_scope.resolve_allowed_config_versions",
        lambda email, **kwargs: seen.append(kwargs["dynamodb"]),
    )
    monkeypatch.setenv("USERS_TABLE_NAME", "UsersFromEnv")
    lookup = user_scope_lookup(cache={})
    assert built == []
    info = UserInfo(email="a@example.com", exists=True, issued_email="a@example.com")
    lookup(info)
    lookup(info)
    assert built == ["dynamodb"]
    assert seen == [resource, resource]


@pytest.mark.unit
def test_cognito_user_lookup_reports_the_stored_address_and_sub():
    from idp_common.review_queues.annotators import cognito_user_lookup

    client = MagicMock()
    client.list_users.return_value = {
        "Users": [
            {
                "Username": "u1",
                "Attributes": [
                    {"Name": "email", "Value": "Mixed@Example.com"},
                    {"Name": "sub", "Value": "abc-123"},
                ],
            }
        ]
    }
    client.admin_list_groups_for_user.return_value = {
        "Groups": [{"GroupName": "Annotator"}]
    }
    info = cognito_user_lookup("pool", client_factory=lambda: client)(
        "mixed@example.com"
    )
    assert info is not None
    assert info.groups == frozenset({"Annotator"})
    assert info.issued_email == "Mixed@Example.com"
    assert info.sub == "abc-123"


@pytest.mark.unit
def test_the_service_factory_wires_a_scope_lookup(monkeypatch):
    monkeypatch.setattr(
        "idp_common.review_queues.service.create_review_store", lambda: MagicMock()
    )
    monkeypatch.setattr(
        "idp_common.docs_service.create_document_service",
        lambda mode: MagicMock(),
    )
    from idp_common.review_queues.service import create_review_queue_service

    service = create_review_queue_service()
    assert service is not None
    assert service.scope_lookup is not None
