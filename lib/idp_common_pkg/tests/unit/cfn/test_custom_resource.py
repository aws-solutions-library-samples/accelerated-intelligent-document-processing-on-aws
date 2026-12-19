# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The custom-resource contract: the Delete table, adoption, and always answering."""

from __future__ import annotations

import json
import threading
import urllib.error
from typing import Any, Dict, List

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from idp_common.cfn import custom_resource as cr
from idp_common.cfn import testing

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _fresh_cache():
    cr._STATUS_CACHE.clear()
    cr._STATUS_DENIED.clear()
    yield
    cr._STATUS_CACHE.clear()
    cr._STATUS_DENIED.clear()


class _Cfn:
    """A CloudFormation client whose DescribeStacks answers as told."""

    def __init__(self, status: Any = "DELETE_IN_PROGRESS", error: Any = None):
        self.status = status
        self.error = error
        self.calls: List[Dict[str, Any]] = []

    def describe_stacks(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return {"Stacks": [{"StackStatus": self.status}]}

    def describe_stack_resources(
        self, **kwargs
    ):  # pragma: no cover - must not be called
        raise AssertionError("DescribeStackResources truncates at 100 resources")


@pytest.fixture
def cfn(monkeypatch):
    fake = _Cfn()
    monkeypatch.setattr(cr, "client", lambda service, region="": fake)
    return fake


def _denied() -> ClientError:
    return ClientError(
        {
            "Error": {
                "Code": "AccessDenied",
                "Message": "not authorized to DescribeStacks",
            }
        },
        "DescribeStacks",
    )


#: The refusal a reverted role produced, measured on a real rollback (identifiers
#: shortened).
REVERTED_ROLE_REFUSAL = (
    "User: arn:aws:sts::123456789012:assumed-role/stack-FnRole-X/stack-Fn-Y is not "  # arn-partition-ok: a test fixture
    "authorized to perform: cloudformation:DescribeStacks on resource: "
    "arn:aws:cloudformation:us-east-1:123456789012:stack/test-stack/0f0e0d0c because "  # arn-partition-ok: a test fixture
    "no identity-based policy allows the cloudformation:DescribeStacks action"
)


def _refused(code: str, message: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": message}}, "DescribeStacks")


# --- the status and its classification ----------------------------------------------


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
def test_each_row_of_the_table_is_classified(row, cfn):
    status, stack_id, kind = row
    cfn.status = status
    if status is None and kind is cr.DeleteKind.UNKNOWN:
        # Unreachable, not refused: a refused read is a rollback's (tested below).
        cfn.error = EndpointConnectionError(endpoint_url="https://cloudformation")
    event = testing.event("Delete", physical_id="p", stack_id=stack_id)
    assert cr.classify_delete(event) is kind


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "created"])
@pytest.mark.parametrize(
    "cleanup",
    [cr.DeleteAction.DESTROY, cr.DeleteAction.KEEP],
    ids=["cleanup-destroys", "cleanup-keeps"],
)
def test_the_action_matches_the_design_table(row, adopted, cleanup):
    kind = row[2]
    assert cr.delete_action(kind, adopted, cleanup) is testing.expected_action(
        kind, adopted, cleanup
    )


def test_the_rollback_status_deletes_arrive_in_is_a_rollback():
    """Measured: rollback Deletes arrive in UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS.
    A contract keyed on UPDATE_ROLLBACK_IN_PROGRESS alone would call this a cleanup."""
    event = testing.event("Delete", physical_id="p")
    kind = cr.classify_delete(event, "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS")
    assert kind is cr.DeleteKind.UPDATE_ROLLBACK
    assert cr.delete_action(kind, adopted=True) is cr.DeleteAction.KEEP


@pytest.mark.parametrize(
    "status",
    [
        "UPDATE_IN_PROGRESS",
        "CREATE_IN_PROGRESS",
        "UPDATE_ROLLBACK_FAILED_TYPO",
        "IMPORT_ROLLBACK_IN_PROGRESS",
        "ROLLBACK_COMPLETE",
        "",
    ],
)
def test_an_unexpected_status_keeps(status):
    event = testing.event("Delete", physical_id="p")
    kind = cr.classify_delete(event, status or None, read=False)
    if status == "UPDATE_ROLLBACK_FAILED_TYPO":
        # still an UPDATE_ROLLBACK* status: the prefix is the rule
        assert kind is cr.DeleteKind.UPDATE_ROLLBACK
    else:
        assert kind is cr.DeleteKind.UNKNOWN
        assert cr.delete_action(kind, adopted=False) is cr.DeleteAction.KEEP


def test_update_cleanup_cannot_remove_created():
    with pytest.raises(ValueError):
        cr.delete_action(
            cr.DeleteKind.UPDATE_CLEANUP, False, cr.DeleteAction.REMOVE_CREATED
        )


def test_the_status_is_read_from_the_owning_stack_once_per_request(cfn):
    event = testing.event("Delete", physical_id="p")
    assert cr.stack_status(event) == "DELETE_IN_PROGRESS"
    assert cr.stack_status(event) == "DELETE_IN_PROGRESS"
    assert cfn.calls == [{"StackName": testing.STACK_ID}]
    other = dict(event, RequestId="another")
    cr.stack_status(other)
    assert len(cfn.calls) == 2


@pytest.mark.parametrize(
    "error",
    [
        EndpointConnectionError(endpoint_url="https://cloudformation"),
        ClientError(
            {"Error": {"Code": "Throttling", "Message": "Rate exceeded"}},
            "DescribeStacks",
        ),
    ],
    ids=["unreachable", "throttled"],
)
def test_an_unreachable_status_is_none_and_a_delete_keeps(cfn, error):
    cfn.error = error
    event = testing.event("Delete", physical_id="p")
    assert cr.stack_status(event) is None
    assert not cr.status_denied(event)
    assert cr.classify_delete(event) is cr.DeleteKind.UNKNOWN


@pytest.mark.parametrize("code", sorted(cr.DENIED_CODES))
def test_a_refused_status_read_is_an_update_rollback(cfn, code):
    """Measured: a rollback puts a role the update changed in place back to the previous
    release's policy before it sends the rollback Deletes, so the new handler's own
    DescribeStacks is refused at exactly the Delete that must run its rollback action."""
    cfn.error = _refused(code, REVERTED_ROLE_REFUSAL)
    event = testing.event("Delete", physical_id="p")
    assert cr.stack_status(event) is None
    assert cr.status_denied(event)
    assert cr.classify_delete(event) is cr.DeleteKind.UPDATE_ROLLBACK
    # Only this request: another request reads the status afresh.
    cfn.error = None
    cfn.status = "DELETE_IN_PROGRESS"
    other = dict(event, RequestId="another")
    assert cr.classify_delete(other) is cr.DeleteKind.STACK_DELETE
    assert not cr.status_denied(other)


@pytest.mark.parametrize(
    "message",
    [
        "User: x is not authorized to perform: cloudformation:DescribeStacks on "
        "resource: y because no permissions boundary allows the "
        "cloudformation:DescribeStacks action",
        "User: x is not authorized to perform: cloudformation:DescribeStacks on "
        "resource: y with an explicit deny in a service control policy",
        "User: x is not authorized to perform: cloudformation:DescribeStacks on "
        "resource: y because no service control policy allows the "
        "cloudformation:DescribeStacks action",
        "not authorized to DescribeStacks",
    ],
    ids=["boundary", "scp-deny", "scp-allow-missing", "unspecified"],
)
def test_a_refusal_that_is_not_the_roles_own_policy_keeps(monkeypatch, cfn, message):
    """A boundary or a service control policy can refuse the read on any Delete, a
    stack delete or a renamed resource's cleanup among them, so it is not a rollback."""
    cfn.error = _refused("AccessDenied", message)
    event = testing.event("Delete", physical_id="p")
    assert cr.classify_delete(event) is cr.DeleteKind.UNKNOWN
    assert not cr.status_denied(event)
    seen: List[str] = []
    monkeypatch.setattr(cr, "send", lambda event, response, context=None: None)
    cr.run(
        event,
        None,
        create=lambda r: None,
        destroy=lambda r: seen.append("destroy"),
    )
    assert seen == []


@pytest.mark.parametrize("adopted, expected", [(False, ["remove_created"]), (True, [])])
def test_a_refused_status_read_runs_the_rollback_action_of_a_created_resource(
    monkeypatch, cfn, adopted, expected
):
    sent: List[Any] = []
    monkeypatch.setattr(
        cr, "send", lambda event, response, context=None: sent.append(response)
    )
    cfn.error = _refused("AccessDenied", REVERTED_ROLE_REFUSAL)
    seen: List[str] = []
    physical = cr.physical_id_with("thing", adopted=adopted)
    event = testing.event("Delete", physical_id=physical)
    cr.run(
        event,
        None,
        create=lambda r: None,
        destroy=lambda r: seen.append("destroy"),
        remove_created=lambda r: seen.append("remove_created"),
    )
    assert seen == expected
    assert len(sent) == 1 and sent[0].status == cr.SUCCESS


def test_the_terraform_bridge_is_classified_without_calling_cloudformation(cfn):
    event = testing.event(
        "Delete", physical_id="p", stack_id=testing.TERRAFORM_STACK_ID
    )
    assert cr.classify_delete(event) is cr.DeleteKind.TERRAFORM
    assert cr.stack_status(event) is None
    assert cfn.calls == []


def test_the_region_comes_from_the_stack_arn(monkeypatch):
    seen = []

    class _C(_Cfn):
        pass

    monkeypatch.setattr(
        cr, "client", lambda service, region="": seen.append(region) or _C()
    )
    event = testing.event(
        "Delete",
        physical_id="p",
        stack_id="arn:aws-us-gov:cloudformation:us-gov-west-1:1:stack/s/g",
    )
    cr.stack_status(event)
    assert seen == ["us-gov-west-1"]


# --- physical ids ------------------------------------------------------------------


def test_the_default_physical_id_is_stable_and_keeps_an_incoming_one():
    create = testing.event("Create", logical_id="R")
    assert cr.default_physical_id(create) == "test-stack-R"
    assert cr.default_physical_id(dict(create, PhysicalResourceId="x")) == "x"
    assert cr.default_physical_id({"LogicalResourceId": "R"}) == "R"


def test_the_companion_record_round_trips():
    pid = cr.physical_id_with(
        "base|with;odd=chars", adopted=True, companion={"previous": ["a", "b"]}
    )
    base, record = cr.split_physical_id(pid)
    assert base == "base|with;odd=chars"
    assert record == {"adopted": True, "previous": ["a", "b"]}
    assert cr.physical_id_with("plain") == "plain"
    assert cr.split_physical_id("plain") == ("plain", {})


def test_a_damaged_companion_record_reads_as_none():
    assert cr.split_physical_id("base;idp=***") == ("base;idp=***", {})
    assert cr.split_physical_id(None) == ("", {})


def test_an_oversized_companion_keeps_only_the_adoption_flag():
    pid = cr.physical_id_with("b", adopted=True, companion={"big": "x" * 5000})
    _base, record = cr.split_physical_id(pid)
    assert record == {"adopted": True, "overflow": True}
    assert len(pid) < 200


# --- run(): the dispatcher ----------------------------------------------------------


def _calls():
    seen: List[str] = []

    def create(request):
        seen.append("create")
        return cr.Created(
            physical_id="thing",
            data={"Name": "n"},
            adopted=request.properties.get("Exists") == "yes",
        )

    def update(request):
        seen.append("update")
        return cr.Updated(data={"Name": "u"})

    def destroy(request):
        seen.append("destroy")
        return "destroyed"

    def remove_created(request):
        seen.append("remove")
        return "removed"

    return seen, dict(
        create=create, update=update, destroy=destroy, remove_created=remove_created
    )


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "created"])
def test_run_calls_only_the_callback_the_table_names(monkeypatch, row, adopted):
    status, stack_id, kind = row
    harness = testing.Harness(monkeypatch, status)
    seen, callbacks = _calls()
    pid = cr.physical_id_with("thing", adopted=adopted)
    event = testing.event("Delete", physical_id=pid, stack_id=stack_id)
    response = harness.invoke(lambda e, c: cr.run(e, c, **callbacks), event)
    expected = testing.expected_action(kind, adopted)
    assert (
        seen
        == {
            cr.DeleteAction.DESTROY: ["destroy"],
            cr.DeleteAction.REMOVE_CREATED: ["remove"],
            cr.DeleteAction.KEEP: [],
        }[expected]
    )
    assert response.status == cr.SUCCESS
    assert response.physical_id == pid


def test_a_handler_with_nothing_to_delete_reads_no_status(monkeypatch):
    """No status read: a Delete with nothing to remove has nothing to decide."""
    harness = testing.Harness(monkeypatch, "DELETE_IN_PROGRESS")
    response = harness.invoke(
        lambda e, c: cr.run(e, c, create=lambda r: None, remove_created=None),
        testing.event("Delete", physical_id="p"),
    )
    assert response.status == cr.SUCCESS and response.physical_id == "p"
    assert harness.status_reads == 0


def test_update_cleanup_keep_is_honoured(monkeypatch):
    harness = testing.Harness(monkeypatch, "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS")
    seen, callbacks = _calls()
    event = testing.event("Delete", physical_id="thing")
    harness.invoke(
        lambda e, c: cr.run(e, c, update_cleanup=cr.DeleteAction.KEEP, **callbacks),
        event,
    )
    assert seen == []


def test_remove_created_defaults_to_destroy_and_none_means_nothing(monkeypatch):
    harness = testing.Harness(
        monkeypatch, "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS"
    )
    seen, callbacks = _calls()
    callbacks.pop("remove_created")
    event = testing.event("Delete", physical_id="thing")
    harness.invoke(lambda e, c: cr.run(e, c, **callbacks), event)
    assert seen == ["destroy"]
    seen.clear()
    harness.invoke(lambda e, c: cr.run(e, c, remove_created=None, **callbacks), event)
    assert seen == []


def test_create_records_adoption_in_the_physical_id(monkeypatch):
    harness = testing.Harness(monkeypatch, "CREATE_IN_PROGRESS")
    _seen, callbacks = _calls()
    response = harness.invoke(
        lambda e, c: cr.run(e, c, **callbacks),
        testing.event("Create", {"Exists": "yes"}),
    )
    assert response.physical_id == testing.adopted_id("thing")
    assert response.data == {"Name": "n", "Adopted": "true"}
    response = harness.invoke(
        lambda e, c: cr.run(e, c, **callbacks),
        testing.event("Create", {"Exists": "no"}),
    )
    assert response.physical_id == "thing"
    assert "Adopted" not in response.data


def test_update_keeps_the_physical_id_it_was_sent(monkeypatch):
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    _seen, callbacks = _calls()
    pid = testing.adopted_id("thing")
    response = harness.invoke(
        lambda e, c: cr.run(e, c, **callbacks),
        testing.event("Update", physical_id=pid, old_properties={}),
    )
    assert response.physical_id == pid
    assert response.data == {"Name": "u"}


def test_an_update_may_mean_a_replacement(monkeypatch):
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    response = harness.invoke(
        lambda e, c: cr.run(
            e, c, create=lambda r: None, update=lambda r: cr.Updated(physical_id="new")
        ),
        testing.event("Update", physical_id="old"),
    )
    assert response.physical_id == "new"


def test_update_defaults_to_create_and_keeps_the_id(monkeypatch):
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    seen, callbacks = _calls()
    callbacks.pop("update")
    response = harness.invoke(
        lambda e, c: cr.run(e, c, **callbacks),
        testing.event("Update", physical_id="kept"),
    )
    assert seen == ["create"]
    assert response.physical_id == "kept"


@pytest.mark.parametrize(
    "status,routed",
    [("UPDATE_IN_PROGRESS", "update"), ("CREATE_IN_PROGRESS", "create")],
)
def test_a_create_during_an_update_can_be_handled_as_an_update(
    monkeypatch, status, routed
):
    harness = testing.Harness(monkeypatch, status)
    seen, callbacks = _calls()
    old_seen: List[Any] = []

    def update(request):
        old_seen.append(request.old_properties)
        seen.append("update")
        return cr.Updated(data={"X": "1"})

    callbacks["update"] = update
    response = harness.invoke(
        lambda e, c: cr.run(e, c, create_during_upgrade="update", **callbacks),
        testing.event("Create", {"A": "1"}),
    )
    assert seen == [routed]
    if routed == "update":
        assert old_seen == [{}]
        assert response.physical_id == "test-stack-Resource"


def test_request_upgrade_is_a_create_during_update_in_progress(monkeypatch):
    testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    assert cr.Request(testing.event("Create")).upgrade
    assert not cr.Request(testing.event("Update", physical_id="p")).upgrade
    testing.Harness(monkeypatch, "CREATE_IN_PROGRESS")
    assert not cr.Request(testing.event("Create")).upgrade


def test_create_during_upgrade_is_validated():
    with pytest.raises(ValueError):
        cr.run(
            testing.event("Create"),
            None,
            create=lambda r: None,
            create_during_upgrade="x",
        )


# --- always answering ----------------------------------------------------------------


def _boom(request):
    raise RuntimeError("it broke")


@pytest.mark.parametrize("request_type", ["Create", "Update"])
def test_a_failed_create_or_update_answers_failed(monkeypatch, request_type):
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    response = harness.invoke(
        lambda e, c: cr.run(e, c, create=_boom, update=_boom),
        testing.event(
            request_type, physical_id=None if request_type == "Create" else "p"
        ),
    )
    assert response.status == cr.FAILED
    assert "RuntimeError: it broke" in response.reason
    if request_type == "Create":
        # What the failed Create made is unknown, and the id says so.
        assert cr.split_physical_id(response.physical_id) == (
            "test-stack-Resource",
            {"failed": True},
        )
    else:
        assert response.physical_id == "p"


@pytest.mark.parametrize(
    "status",
    ["UPDATE_ROLLBACK_IN_PROGRESS", "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS"],
)
def test_a_failure_during_a_rollback_is_answered_with_success(monkeypatch, status):
    harness = testing.Harness(monkeypatch, status)
    response = harness.invoke(
        lambda e, c: cr.run(e, c, create=_boom, update=_boom),
        testing.event("Update", physical_id="p"),
    )
    assert response.status == cr.SUCCESS
    assert "it broke" in response.reason


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
def test_a_failed_delete_fails_only_in_the_destroy_rows(monkeypatch, row):
    status, stack_id, kind = row
    harness = testing.Harness(monkeypatch, status)
    response = harness.invoke(
        lambda e, c: cr.run(e, c, create=_boom, destroy=_boom, remove_created=_boom),
        testing.event("Delete", physical_id="p", stack_id=stack_id),
    )
    acted = testing.expected_action(kind, False) is not cr.DeleteAction.KEEP
    if kind in cr.DESTROY_KINDS:
        assert response.status == cr.FAILED
    else:
        assert response.status == cr.SUCCESS
        if acted:
            assert "skipped" in response.reason


def test_an_unknown_request_type_answers_failed(monkeypatch):
    harness = testing.Harness(monkeypatch, None)
    response = harness.invoke(
        lambda e, c: cr.run(e, c, create=lambda r: None),
        testing.event("Frobnicate", physical_id="p"),
    )
    assert response.status == cr.FAILED


class _Context:
    log_stream_name = "2026/12/18/[$LATEST]abc"

    def __init__(self, remaining_ms):
        self.remaining_ms = remaining_ms

    def get_remaining_time_in_millis(self):
        return self.remaining_ms


def test_a_handler_that_overruns_is_answered_before_the_deadline(monkeypatch):
    monkeypatch.setattr(cr, "TIMEOUT_MARGIN_SECONDS", 0)
    harness = testing.Harness(monkeypatch, "CREATE_IN_PROGRESS")
    release = threading.Event()

    def slow(request):
        release.wait(5)
        return cr.Created()

    worker = threading.Thread(
        target=cr.run,
        args=(testing.event("Create"), _Context(200)),
        kwargs={"create": slow},
    )
    worker.start()
    for _ in range(100):
        if harness.responses:
            break
        threading.Event().wait(0.05)
    assert [r.status for r in harness.responses] == [cr.FAILED]
    assert "timeout" in harness.responses[0].reason
    release.set()
    worker.join(5)
    # The late finish sends nothing more.
    assert len(harness.responses) == 1


def test_a_handler_that_finishes_cancels_the_timer(monkeypatch):
    harness = testing.Harness(monkeypatch, "CREATE_IN_PROGRESS")
    cr.run(testing.event("Create"), _Context(60_000), create=lambda r: cr.Created())
    assert [r.status for r in harness.responses] == [cr.SUCCESS]


# --- answer_delete, for crhelper handlers --------------------------------------------


def test_answer_delete_answers_a_delete_and_nothing_else(monkeypatch):
    harness = testing.Harness(monkeypatch, "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS")
    seen: List[str] = []
    assert not cr.answer_delete(
        testing.event("Create"), None, destroy=lambda r: seen.append("d")
    )
    assert not cr.answer_delete({"not": "a cfn event"}, None)
    assert harness.responses == []
    assert cr.answer_delete(
        testing.event("Delete", physical_id="p"),
        None,
        destroy=lambda r: seen.append("d"),
        update_cleanup=cr.DeleteAction.KEEP,
    )
    assert seen == []
    assert [r.status for r in harness.responses] == [cr.SUCCESS]


def test_is_custom_resource_event():
    assert cr.is_custom_resource_event(testing.event("Delete", physical_id="p"))
    assert not cr.is_custom_resource_event({"RequestType": "Delete"})
    assert not cr.is_custom_resource_event("Delete")
    assert not cr.is_custom_resource_event({"httpMethod": "GET"})


# --- send ---------------------------------------------------------------------------


class _Reply:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_send_puts_the_response_to_an_https_url(monkeypatch):
    sent = []

    def urlopen(request, timeout):
        sent.append(
            (request.full_url, request.get_method(), json.loads(request.data), timeout)
        )
        return _Reply()

    monkeypatch.setattr(cr.urllib.request, "urlopen", urlopen)
    event = testing.event("Create")
    cr.send(event, cr.Response(cr.SUCCESS, "pid", "ok", {"K": "v"}), _Context(1))
    url, method, body, timeout = sent[0]
    assert method == "PUT" and url == event["ResponseURL"]
    assert body["Status"] == "SUCCESS" and body["PhysicalResourceId"] == "pid"
    assert body["Data"] == {"K": "v"} and body["RequestId"] == event["RequestId"]
    assert body["Reason"].startswith("ok (log stream")
    assert timeout == cr.RESPONSE_TIMEOUT_SECONDS


def test_send_refuses_a_url_that_is_not_https(monkeypatch):
    monkeypatch.setattr(
        cr.urllib.request, "urlopen", lambda *a, **k: pytest.fail("must not be called")
    )
    cr.send(
        dict(testing.event("Create"), ResponseURL="http://x"),
        cr.Response(cr.SUCCESS, "p"),
    )
    cr.send(dict(testing.event("Create"), ResponseURL=""), cr.Response(cr.SUCCESS, "p"))


def test_send_retries_and_never_raises(monkeypatch):
    attempts = []

    def urlopen(request, timeout):
        attempts.append(1)
        raise urllib.error.URLError("down")

    monkeypatch.setattr(cr.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(cr.time, "sleep", lambda s: None)
    cr.send(testing.event("Create"), cr.Response(cr.SUCCESS, "p"))
    assert len(attempts) == cr.RESPONSE_ATTEMPTS


def test_send_truncates_a_long_reason(monkeypatch):
    bodies = []
    monkeypatch.setattr(
        cr.urllib.request,
        "urlopen",
        lambda request, timeout: bodies.append(json.loads(request.data)) or _Reply(),
    )
    cr.send(testing.event("Create"), cr.Response(cr.FAILED, "p", "x" * 10_000))
    assert len(bodies[0]["Reason"]) == cr.MAX_REASON


def test_the_contract_never_calls_describe_stack_resources():
    import inspect

    assert "describe_stack_resources" not in inspect.getsource(cr)


# --- rename, replacement or removal in UPDATE_COMPLETE_CLEANUP_IN_PROGRESS ----------


class _ListingCfn:
    def __init__(self, pages=None, error=None):
        self.pages = pages or [[]]
        self.error = error
        self.calls = []

    def list_stack_resources(self, StackName, NextToken=None):
        self.calls.append((StackName, NextToken))
        if self.error is not None:
            raise self.error
        index = int(NextToken or 0)
        page = {"StackResourceSummaries": self.pages[index]}
        if index + 1 < len(self.pages):
            page["NextToken"] = str(index + 1)
        return page

    def describe_stack_resources(
        self, **kwargs
    ):  # pragma: no cover - must not be called
        raise AssertionError("DescribeStackResources truncates at 100 resources")


def _cleanup_event():
    return testing.event(
        "Delete", physical_id="p", logical_id="Resource", resource_type="Custom::Test"
    )


@pytest.mark.parametrize(
    "pages,expected",
    [
        (
            [
                [testing.resource("Other", "Custom::Other")],
                [testing.resource("Resource", "Custom::Test")],
            ],
            cr.Cleanup.REPLACED,
        ),
        (
            [
                [
                    testing.resource(
                        "Resource",
                        "Custom::Test",
                        "DELETE_IN_PROGRESS",
                        physical_id="p",
                    ),
                    testing.resource("ResourceG2", "Custom::Test"),
                ]
            ],
            cr.Cleanup.RENAMED,
        ),
        (
            [
                [
                    testing.resource(
                        "Resource",
                        "Custom::Test",
                        "DELETE_IN_PROGRESS",
                        physical_id="p",
                    ),
                    testing.resource("Other", "Custom::Other"),
                ]
            ],
            cr.Cleanup.REMOVED,
        ),
        (
            [[testing.resource("ResourceG2", "Custom::Test", "DELETE_COMPLETE")]],
            cr.Cleanup.REMOVED,
        ),
    ],
    ids=[
        "replaced-on-page-2",
        "renamed",
        "removed",
        "deleted-successor-is-no-successor",
    ],
)
def test_a_cleanup_delete_is_classified_from_the_resource_list(
    monkeypatch, pages, expected
):
    fake = _ListingCfn(pages)
    monkeypatch.setattr(cr, "client", lambda service, region="": fake)
    assert cr.classify_cleanup(_cleanup_event()) is expected
    assert fake.calls[0] == (testing.STACK_ID, None)


def test_an_unreadable_resource_list_is_unknown(monkeypatch):
    fake = _ListingCfn(error=_denied())
    monkeypatch.setattr(cr, "client", lambda service, region="": fake)
    assert cr.classify_cleanup(_cleanup_event()) is cr.Cleanup.UNKNOWN
    terraform = dict(_cleanup_event(), StackId=testing.TERRAFORM_STACK_ID)
    assert cr.stack_resources(terraform) is None


@pytest.mark.parametrize(
    "resources,cleanup", testing.CLEANUP_ROWS, ids=lambda v: getattr(v, "value", None)
)
def test_destroy_unless_renamed_keeps_only_a_renamed_or_unknown_resource(
    monkeypatch, resources, cleanup
):
    harness = testing.Harness(
        monkeypatch, "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS", resources
    )
    seen, callbacks = _calls()
    harness.invoke(
        lambda e, c: cr.run(
            e, c, update_cleanup=cr.DeleteAction.DESTROY_UNLESS_RENAMED, **callbacks
        ),
        _cleanup_event(),
    )
    expected = testing.expected_action(
        cr.DeleteKind.UPDATE_CLEANUP,
        False,
        cr.DeleteAction.DESTROY_UNLESS_RENAMED,
        cleanup,
    )
    assert seen == (["destroy"] if expected is cr.DeleteAction.DESTROY else [])
    assert expected is cr.delete_action(
        cr.DeleteKind.UPDATE_CLEANUP,
        False,
        cr.DeleteAction.DESTROY_UNLESS_RENAMED,
        cleanup,
    )


def test_the_resource_list_is_read_only_for_that_choice(monkeypatch):
    """Read for the default, rename-aware choice; not for DESTROY or KEEP."""
    reads = []
    testing.Harness(monkeypatch, "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS")
    monkeypatch.setattr(cr, "stack_resources", lambda e: reads.append(1) or [])
    seen, callbacks = _calls()
    cr.run(_cleanup_event(), None, update_cleanup=cr.DeleteAction.DESTROY, **callbacks)
    assert seen == ["destroy"] and reads == []
    seen.clear()
    cr.run(_cleanup_event(), None, **callbacks)
    assert reads == [1] and seen == ["destroy"]  # an empty list: a removal


def test_the_resource_still_listed_under_its_own_id_is_not_a_replacement(monkeypatch):
    """The resource being cleaned up may still be listed with its own physical id and
    a status that is not DELETE_*; only another physical id under its logical id is a
    replacement. With a same-type successor that is a rename, which keeps."""
    fake = _ListingCfn(
        [
            [
                testing.resource(
                    "Resource", "Custom::Test", "UPDATE_COMPLETE", physical_id="p"
                ),
                testing.resource("ResourceG2", "Custom::Test"),
            ]
        ]
    )
    monkeypatch.setattr(cr, "client", lambda service, region="": fake)
    assert cr.classify_cleanup(_cleanup_event()) is cr.Cleanup.RENAMED


def test_a_successor_holding_the_same_state_is_a_rename_whatever_its_type(monkeypatch):
    event = dict(
        _cleanup_event(), PhysicalResourceId=cr.physical_id_with("gw-1", adopted=True)
    )
    fake = _ListingCfn(
        [
            [
                testing.resource(
                    "NewThing", "Custom::Other", physical_id=cr.physical_id_with("gw-1")
                )
            ]
        ]
    )
    monkeypatch.setattr(cr, "client", lambda service, region="": fake)
    assert cr.classify_cleanup(event) is cr.Cleanup.RENAMED


def test_the_default_cleanup_keeps_state_a_renamed_successor_adopted(monkeypatch):
    """a handler using the default must not destroy what
    the renamed resource adopted."""
    harness = testing.Harness(
        monkeypatch,
        "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS",
        [testing.resource("ResourceG2", "Custom::Test")],
    )
    seen, callbacks = _calls()
    harness.invoke(lambda e, c: cr.run(e, c, **callbacks), _cleanup_event())
    assert seen == []


def test_a_first_create_that_adopted_keeps_the_state_when_it_rolls_back(monkeypatch):
    harness = testing.Harness(monkeypatch, "ROLLBACK_IN_PROGRESS")
    seen, callbacks = _calls()
    harness.invoke(
        lambda e, c: cr.run(e, c, **callbacks),
        testing.event("Delete", physical_id=testing.adopted_id("thing")),
    )
    assert seen == []
    harness.invoke(
        lambda e, c: cr.run(e, c, **callbacks),
        testing.event("Delete", physical_id="thing"),
    )
    assert seen == ["destroy"]


@pytest.mark.parametrize(
    "status,expected",
    [
        ("UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS", []),
        ("ROLLBACK_IN_PROGRESS", []),
        ("DELETE_IN_PROGRESS", ["destroy"]),
    ],
)
def test_a_failed_create_removes_nothing_on_a_rollback(monkeypatch, status, expected):
    """What it made or adopted is unknown, so neither rollback removes anything; a
    real deletion still destroys what the id names."""
    harness = testing.Harness(monkeypatch, status)
    seen, callbacks = _calls()
    pid = cr.physical_id_with("test-stack-Resource", companion={"failed": True})
    harness.invoke(
        lambda e, c: cr.run(e, c, **callbacks), testing.event("Delete", physical_id=pid)
    )
    assert seen == expected


def test_create_failed_carries_what_the_create_made(monkeypatch):
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")

    def create(request):
        raise cr.CreateFailed(
            "step two broke", physical_id="runtime-1", companion={"made": True}
        )

    response = harness.invoke(
        lambda e, c: cr.run(e, c, create=create), testing.event("Create")
    )
    assert response.status == cr.FAILED and response.reason == "step two broke"
    assert cr.split_physical_id(response.physical_id) == ("runtime-1", {"made": True})
    seen, callbacks = _calls()
    harness.status = "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS"
    harness.invoke(
        lambda e, c: cr.run(e, c, **callbacks),
        testing.event("Delete", physical_id=response.physical_id),
    )
    assert seen == ["remove"]


@pytest.mark.parametrize(
    "old,new,expected",
    [
        ("UpdateDefaultConfig", "UpdateDefaultConfigG2", cr.Cleanup.RENAMED),
        ("UpdateDefaultConfigG2", "UpdateDefaultConfigG3", cr.Cleanup.RENAMED),
        ("UpdateDefaultConfigG9", "UpdateDefaultConfigG10", cr.Cleanup.RENAMED),
        ("UpdateDefaultConfigG2", "UpdateSchemaConfigG3", cr.Cleanup.REMOVED),
        ("WidgetG2", "WidgetsG3", cr.Cleanup.REMOVED),
    ],
)
def test_every_generation_of_a_generic_resource_is_its_successor(
    monkeypatch, old, new, expected
):
    """A later release renames ``ResourceG2`` to ``ResourceG3``, which does not
    extend the old id; the generic type alone is no sign, so without the
    generation rule that cleanup Delete would read as a removal and destroy."""
    fake = _ListingCfn(
        [
            [
                testing.resource(
                    old,
                    cr.GENERIC_CUSTOM_RESOURCE_TYPE,
                    "DELETE_IN_PROGRESS",
                    physical_id="old-id",
                ),
                testing.resource(
                    new, cr.GENERIC_CUSTOM_RESOURCE_TYPE, physical_id="new-id"
                ),
            ]
        ]
    )
    monkeypatch.setattr(cr, "client", lambda service, region="": fake)
    event = testing.event(
        "Delete",
        physical_id="old-id",
        logical_id=old,
        resource_type=cr.GENERIC_CUSTOM_RESOURCE_TYPE,
    )
    assert cr.classify_cleanup(event) is expected


def _generic_event(logical_id):
    return testing.event(
        "Delete",
        physical_id="kb-1/ds-web",
        logical_id=logical_id,
        resource_type=cr.GENERIC_CUSTOM_RESOURCE_TYPE,
    )


@pytest.mark.parametrize(
    "listed,expected",
    [
        # A sibling of the generic type, holding other state: no successor.
        ([("StartS3IngestionJob", "kb-1/ds-s3")], cr.Cleanup.REMOVED),
        # The rename convention: the logical id extended, the same type.
        ([("StartWebIngestionJobG2", "kb-1/ds-web-2")], cr.Cleanup.RENAMED),
        # The same state under another logical id.
        ([("Other", "kb-1/ds-web")], cr.Cleanup.RENAMED),
    ],
    ids=["generic-sibling", "rename-convention", "same-state"],
)
def test_the_generic_type_alone_is_no_sign_of_a_rename(monkeypatch, listed, expected):
    """a web to S3 switch removes StartWebIngestionJob while StartS3IngestionJob,
    of the same generic type, stays; that is a removal, not a rename."""
    fake = _ListingCfn(
        [
            [
                testing.resource(
                    "StartWebIngestionJob",
                    cr.GENERIC_CUSTOM_RESOURCE_TYPE,
                    "DELETE_IN_PROGRESS",
                    physical_id="kb-1/ds-web",
                )
            ]
            + [
                testing.resource(lid, cr.GENERIC_CUSTOM_RESOURCE_TYPE, physical_id=pid)
                for lid, pid in listed
            ]
        ]
    )
    monkeypatch.setattr(cr, "client", lambda service, region="": fake)
    assert cr.classify_cleanup(_generic_event("StartWebIngestionJob")) is expected
