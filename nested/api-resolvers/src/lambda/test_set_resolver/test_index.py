# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for test_set_resolver — getTestSetDocuments.

The resolver builds its S3 and DynamoDB clients at import time, so each test
imports the module inside moto with the env vars already set (same pattern as
get_file_contents_resolver/test_index.py).
"""

import importlib
from pathlib import Path

import boto3
import pytest
import yaml
from moto import mock_aws

from idp_common import page_tokens, testset_scope
from idp_common.api_arguments import encode_opaque_token
from idp_common.review_queues.queue_defs import DEFAULT_RELEASE_REASONS

TEST_SET_BUCKET = "test-set-bucket"
TRACKING_TABLE = "tracking-table"
TEST_SET_ID = "my-set"


def _event(field, arguments, groups=("Admin",)):
    return {
        "info": {"fieldName": field},
        "arguments": arguments,
        "identity": {"claims": {"cognito:groups": list(groups)}},
    }


def _seed_document(s3, name, sections=(1,)):
    s3.put_object(
        Bucket=TEST_SET_BUCKET,
        Key=f"{TEST_SET_ID}/input/{name}",
        Body=b"%PDF-1.4 fake",
    )
    for n in sections:
        s3.put_object(
            Bucket=TEST_SET_BUCKET,
            Key=f"{TEST_SET_ID}/baseline/{name}/sections/{n}/result.json",
            Body=b'{"inference_result": {}}',
        )


@pytest.fixture
def resolver(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("TEST_SET_BUCKET", TEST_SET_BUCKET)
    monkeypatch.setenv("TRACKING_TABLE", TRACKING_TABLE)
    monkeypatch.setenv("INPUT_BUCKET", "input-bucket")
    monkeypatch.setenv("TEST_SET_COPY_QUEUE_URL", "https://sqs/queue")
    monkeypatch.delenv("S3_ENDPOINT_URL", raising=False)
    with mock_aws():
        # The key getTestSetDocuments seals its page tokens with.
        key_arn = boto3.client("kms", region_name="us-east-1").create_key()[
            "KeyMetadata"
        ]["Arn"]
        monkeypatch.setenv(page_tokens.KEY_ARN_ENV, key_arn)
        page_tokens.clear_client_cache()
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=TEST_SET_BUCKET)
        ddb = boto3.client("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=TRACKING_TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        ddb.put_item(
            TableName=TRACKING_TABLE,
            Item={
                "PK": {"S": f"testset#{TEST_SET_ID}"},
                "SK": {"S": "metadata"},
                "id": {"S": TEST_SET_ID},
                "name": {"S": "my set"},
                "status": {"S": "COMPLETED"},
                "createdAt": {"S": "2026-01-01T00:00:00Z"},
            },
        )

        # Import after mock + env are in place so the module-level clients
        # bind to moto.
        import index

        importlib.reload(index)
        yield index, s3
    page_tokens.clear_client_cache()


@pytest.mark.unit
def test_lists_documents_with_sections(resolver):
    index, s3 = resolver
    _seed_document(s3, "doc-a.pdf", sections=(1, 2, 10))
    _seed_document(s3, "doc-b.png")

    result = index.handler(
        _event("getTestSetDocuments", {"testSetId": TEST_SET_ID}), None
    )

    assert result["nextToken"] is None
    docs = {d["objectKey"]: d for d in result["documents"]}
    assert set(docs) == {"doc-a.pdf", "doc-b.png"}
    assert docs["doc-a.pdf"]["inputKey"] == f"{TEST_SET_ID}/input/doc-a.pdf"
    assert docs["doc-a.pdf"]["size"] > 0
    assert docs["doc-a.pdf"]["lastModified"]
    # Numeric sort: 1, 2, 10 (not 1, 10, 2)
    assert [s["sectionId"] for s in docs["doc-a.pdf"]["sections"]] == ["1", "2", "10"]
    assert (
        docs["doc-b.png"]["sections"][0]["baselineKey"]
        == f"{TEST_SET_ID}/baseline/doc-b.png/sections/1/result.json"
    )


@pytest.mark.unit
def test_handles_nested_input_names(resolver):
    index, s3 = resolver
    _seed_document(s3, "folder/nested doc.pdf")

    result = index.handler(
        _event("getTestSetDocuments", {"testSetId": TEST_SET_ID}), None
    )

    (doc,) = result["documents"]
    assert doc["objectKey"] == "folder/nested doc.pdf"
    assert doc["sections"] == [
        {
            "sectionId": "1",
            "baselineKey": f"{TEST_SET_ID}/baseline/folder/nested doc.pdf/sections/1/result.json",
        }
    ]


@pytest.mark.unit
def test_pagination_round_trip(resolver):
    index, s3 = resolver
    for i in range(5):
        _seed_document(s3, f"doc-{i}.pdf")

    first = index.handler(
        _event("getTestSetDocuments", {"testSetId": TEST_SET_ID, "limit": 2}), None
    )
    assert len(first["documents"]) == 2
    assert first["nextToken"]

    second = index.handler(
        _event(
            "getTestSetDocuments",
            {"testSetId": TEST_SET_ID, "limit": 3, "nextToken": first["nextToken"]},
        ),
        None,
    )
    assert len(second["documents"]) == 3
    assert second["nextToken"] is None
    all_names = {d["objectKey"] for d in first["documents"] + second["documents"]}
    assert all_names == {f"doc-{i}.pdf" for i in range(5)}


@pytest.mark.unit
def test_object_key_filter_returns_single_document(resolver):
    index, s3 = resolver
    _seed_document(s3, "doc-a.pdf", sections=(1, 2))
    _seed_document(s3, "doc-a.pdf.bak")  # same-prefix sibling must be excluded
    _seed_document(s3, "doc-b.pdf")

    result = index.handler(
        _event(
            "getTestSetDocuments",
            {"testSetId": TEST_SET_ID, "objectKey": "doc-a.pdf"},
        ),
        None,
    )
    (doc,) = result["documents"]
    assert doc["objectKey"] == "doc-a.pdf"
    assert [s["sectionId"] for s in doc["sections"]] == ["1", "2"]


@pytest.mark.unit
def test_object_key_traversal_rejected(resolver):
    index, _ = resolver
    with pytest.raises(Exception, match="Invalid object key"):
        index.handler(
            _event(
                "getTestSetDocuments",
                {"testSetId": TEST_SET_ID, "objectKey": "../other/secret.pdf"},
            ),
            None,
        )


@pytest.mark.unit
def test_missing_baseline_yields_empty_sections(resolver):
    index, s3 = resolver
    s3.put_object(
        Bucket=TEST_SET_BUCKET,
        Key=f"{TEST_SET_ID}/input/orphan.pdf",
        Body=b"x",
    )

    result = index.handler(
        _event("getTestSetDocuments", {"testSetId": TEST_SET_ID}), None
    )
    (doc,) = result["documents"]
    assert doc["sections"] == []


@pytest.mark.unit
def test_unknown_test_set_rejected(resolver):
    index, _ = resolver
    with pytest.raises(Exception, match="not found"):
        index.handler(_event("getTestSetDocuments", {"testSetId": "no-such-set"}), None)


@pytest.mark.unit
@pytest.mark.parametrize("bad_id", ["../other", "a/b", "set#1", ""])
def test_invalid_test_set_id_rejected(resolver, bad_id):
    index, _ = resolver
    with pytest.raises(Exception, match="Invalid test set id"):
        index.handler(_event("getTestSetDocuments", {"testSetId": bad_id}), None)


@pytest.mark.unit
@pytest.mark.parametrize("groups", [(), ("Viewer",), ("Reviewer",)])
def test_rbac_denies_non_admin_author(resolver, groups):
    index, _ = resolver
    with pytest.raises(Exception, match="Unauthorized"):
        index.handler(
            _event("getTestSetDocuments", {"testSetId": TEST_SET_ID}, groups=groups),
            None,
        )


# --------------------------------------------------------------------------
# Test Studio queues: settings, listing, claim, skip and Home › Tasks
# --------------------------------------------------------------------------

HITL_TABLE = "hitl-table"
ANNOTATOR = "ann@example.com"


def _caller(groups, email):
    return {"claims": {"cognito:groups": list(groups), "email": email}}


# --------------------------------------------------------------------------
# claimTestSetDocument: the dispatch group set is the expectations entry's
# --------------------------------------------------------------------------

_REPO = Path(__file__).resolve().parents[5]
_ROLES = ("Admin", "Author", "Reviewer", "Annotator", "Viewer")


def _claim_entry():
    spec = yaml.safe_load(
        (_REPO / "scripts" / "api_rbac_expectations.yaml").read_text(encoding="utf-8")
    )
    return spec["operations"]["claimTestSetDocument"]


def _claim_event(groups, entry):
    return {
        "info": {"fieldName": "claimTestSetDocument"},
        "arguments": dict(entry["args"]),
        "identity": _caller(groups, ANNOTATOR),
    }


@pytest.fixture
def scoped_resolver(resolver, monkeypatch):
    """The resolver with the probe's test set in every Annotator's scope, and every
    caller unrestricted by profile."""
    from idp_common import config_scope

    index, _ = resolver
    entry = _claim_entry()
    monkeypatch.setattr(
        testset_scope,
        "get_allowed_test_sets",
        lambda email, users_table=None, **_: [entry["args"]["testSetId"]],
    )
    monkeypatch.setattr(
        config_scope, "resolve_allowed_config_versions", lambda *a, **k: None
    )
    return index


@pytest.mark.unit
def test_each_group_the_claim_entry_lists_reaches_not_found(scoped_resolver):
    """A listed group passes every group check and reaches the missing test set.

    This drives the resolver with the groups the expectations file declares, so
    a dispatch table or a resolver check that refuses a declared group fails here
    rather than in the live matrix.
    """
    index = scoped_resolver
    entry = _claim_entry()
    test_set_id = entry["args"]["testSetId"]
    for groups in [[g] for g in entry["groups"]] + [["Admin", "Annotator"]]:
        with pytest.raises(index.ResourceNotFound, match=test_set_id):
            index.handler(_claim_event(groups, entry), None)


_OMITTED_ROLES = [r for r in _ROLES if r not in _claim_entry()["groups"]]


@pytest.mark.unit
@pytest.mark.parametrize("role", _OMITTED_ROLES)
def test_a_group_the_claim_entry_omits_is_refused_by_the_dispatch(
    scoped_resolver, role
):
    index = scoped_resolver
    entry = _claim_entry()
    with pytest.raises(
        Exception,
        match=rf"^Unauthorized: 'claimTestSetDocument' requires "
        rf"{' or '.join(entry['groups'])} group$",
    ):
        index.handler(_claim_event([role], entry), None)


@pytest.fixture
def queues(resolver, monkeypatch):
    """The resolver plus the HITL table holding Test Studio document items."""
    index, s3 = resolver
    monkeypatch.setenv("HITL_TABLE_NAME", HITL_TABLE)
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    hitl = ddb.create_table(
        TableName=HITL_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": attr, "AttributeType": "S"}
            for attr in ("PK", "SK", "OwnerPK", "OwnerSK")
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "OwnerIndex",
                "KeySchema": [
                    {"AttributeName": "OwnerPK", "KeyType": "HASH"},
                    {"AttributeName": "OwnerSK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    tracking = ddb.Table(TRACKING_TABLE)
    tracking.update_item(
        Key={"PK": f"testset#{TEST_SET_ID}", "SK": "metadata"},
        UpdateExpression="SET QueueEligibleAnnotators = :a, TimeLimitMinutes = :t",
        ExpressionAttributeValues={":a": [ANNOTATOR], ":t": 60},
    )
    return index, hitl, tracking


def _put_doc_item(hitl, object_key, **attributes):
    hitl.put_item(
        Item={
            "PK": f"TSDOC#{TEST_SET_ID}",
            "SK": f"D#{object_key}",
            "TestSetId": TEST_SET_ID,
            "ObjectKey": object_key,
            **attributes,
        }
    )


def _metadata(tracking):
    return tracking.get_item(Key={"PK": f"testset#{TEST_SET_ID}", "SK": "metadata"})[
        "Item"
    ]


@pytest.mark.unit
def test_an_admin_updates_the_queue_settings(queues):
    index, _, tracking = queues
    result = index.handler(
        _event(
            "updateTestSetQueue",
            {
                "input": {
                    "testSetId": TEST_SET_ID,
                    "description": "  Invoices first  ",
                    "priority": 70,
                    "timeLimitMinutes": 120,
                    "checklist": ["Check totals", "  ", "Check dates"],
                }
            },
        ),
        None,
    )
    assert result == {
        "testSetId": TEST_SET_ID,
        "description": "Invoices first",
        "priority": 70,
        "claimLeaseMinutes": 120,
        "eligibleAnnotators": [ANNOTATOR],
        "checklist": ["Check totals", "Check dates"],
        # Never saved for this set, so the review queues' defaults.
        "releaseReasons": list(DEFAULT_RELEASE_REASONS),
    }
    meta = _metadata(tracking)
    assert meta["QueuePriority"] == 70
    assert meta["TimeLimitMinutes"] == 120


@pytest.mark.unit
@pytest.mark.parametrize("lease", [1, 0, 480])
def test_an_author_cannot_set_the_time_limit_through_update_test_set(queues, lease):
    """The time limit is a queue setting, which updateTestSetQueue keeps for Admins."""
    index, _, tracking = queues
    before = _metadata(tracking)
    with pytest.raises(
        PermissionError, match="only an Admin can set claimLeaseMinutes"
    ):
        index.handler(
            _event(
                "updateTestSet",
                {
                    "input": {
                        "id": TEST_SET_ID,
                        "description": "changed",
                        "claimLeaseMinutes": lease,
                    }
                },
                groups=("Author",),
            ),
            None,
        )
    assert _metadata(tracking) == before


@pytest.mark.unit
def test_an_author_still_updates_a_test_sets_description(queues):
    index, _, tracking = queues
    result = index.handler(
        _event(
            "updateTestSet",
            {"input": {"id": TEST_SET_ID, "description": "changed"}},
            groups=("Author",),
        ),
        None,
    )
    assert result["description"] == "changed"
    assert _metadata(tracking)["description"] == "changed"


@pytest.mark.unit
def test_an_admin_sets_the_time_limit_through_update_test_set(queues):
    index, _, tracking = queues
    result = index.handler(
        _event(
            "updateTestSet",
            {"input": {"id": TEST_SET_ID, "claimLeaseMinutes": 90}},
        ),
        None,
    )
    assert result["claimLeaseMinutes"] == 90
    assert _metadata(tracking)["TimeLimitMinutes"] == 90


@pytest.mark.unit
def test_every_admin_only_input_names_a_field_an_author_may_call(resolver):
    """An entry for an Admin-only operation would be dead: the floor refuses it."""
    index, _ = resolver
    assert index.ADMIN_ONLY_INPUTS
    for field, names in index.ADMIN_ONLY_INPUTS.items():
        assert field not in index.ADMIN_ONLY_FIELDS
        assert names


@pytest.mark.unit
@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"priority": 101}, "priority must be 0-100"),
        ({"eligibleAnnotators": ["not-an-email"]}, "must contain email addresses"),
        ({"checklist": [f"item {i}" for i in range(21)]}, "at most 20 items"),
        ({"releaseReasons": [f"r{i}" for i in range(21)]}, "1 to 20 reasons"),
        ({}, "Nothing to update"),
    ],
)
def test_invalid_queue_settings_are_refused_before_any_write(queues, data, message):
    index, _, tracking = queues
    before = _metadata(tracking)
    with pytest.raises(ValueError, match=message):
        index.update_test_set_queue({"input": {"testSetId": TEST_SET_ID, **data}})
    assert _metadata(tracking) == before


@pytest.mark.unit
def test_queue_settings_for_an_unknown_set_are_not_found(queues):
    index, _, _ = queues
    with pytest.raises(index.ResourceNotFound):
        index.update_test_set_queue({"input": {"testSetId": "nope", "priority": 1}})


@pytest.mark.unit
def test_only_an_admin_may_change_queue_settings(queues):
    index, _, _ = queues
    with pytest.raises(Exception, match="requires Admin group"):
        index.handler(
            _event(
                "updateTestSetQueue",
                {"input": {"testSetId": TEST_SET_ID, "priority": 1}},
                groups=("Author",),
            ),
            None,
        )


@pytest.mark.unit
def test_an_annotator_lists_only_the_queues_that_name_them(queues):
    index, _, tracking = queues
    tracking.put_item(
        Item={
            "PK": "testset#other-set",
            "SK": "metadata",
            "id": "other-set",
            "status": "COPYING",
            "createdAt": "2026-01-02T00:00:00Z",
        }
    )
    tracking.update_item(
        Key={"PK": f"testset#{TEST_SET_ID}", "SK": "metadata"},
        UpdateExpression="SET SummaryVersion = :v, SummaryCount = :c, "
        "QueuePendingDocs = :p",
        ExpressionAttributeValues={":v": index.SUMMARY_VERSION, ":c": 3, ":p": 2},
    )

    as_annotator = {
        "identity": _caller(["Annotator"], ANNOTATOR.upper()),
        "info": {"fieldName": "listTestSetQueues"},
        "arguments": {},
    }
    listed = index.handler(as_annotator, None)
    assert [q["id"] for q in listed] == [TEST_SET_ID]
    queue = listed[0]
    assert queue["summaryStatus"] == index.SUMMARY_READY
    assert (queue["pendingDocs"], queue["name"]) == (2, "my set")
    assert queue["eligibleAnnotators"] == [ANNOTATOR]

    as_admin = {**as_annotator, "identity": _caller(["Admin"], "admin@example.com")}
    by_id = {q["id"]: q for q in index.handler(as_admin, None)}
    assert set(by_id) == {TEST_SET_ID, "other-set"}
    # A set still copying gets no summary request; its name falls back to its id.
    assert by_id["other-set"]["summaryStatus"] == index.SUMMARY_BUILDING
    assert by_id["other-set"]["name"] == "other-set"


REVIEWER = "rev@example.com"


@pytest.fixture
def reviewer_scope(monkeypatch):
    """Set a Reviewer's resolved `allowedConfigVersions` (None = unrestricted)."""
    from idp_common import config_scope

    state = {"scope": None}
    monkeypatch.setattr(
        config_scope, "resolve_allowed_config_versions", lambda *a, **k: state["scope"]
    )
    return state


@pytest.mark.unit
@pytest.mark.parametrize("scope", [None, ["lending"]], ids=["unscoped", "in-scope"])
def test_a_reviewer_is_refused_the_test_studio_queues(
    queues, reviewer_scope, scope, caplog
):
    """Test-set work belongs to Annotators: a Reviewer works Production review queues
    only, whatever their profile scope, and the refusal is a `PermissionError`."""
    index, _, tracking = queues
    tracking.update_item(
        Key={"PK": f"testset#{TEST_SET_ID}", "SK": "metadata"},
        UpdateExpression="SET configVersion = :c",
        ExpressionAttributeValues={":c": "lending"},
    )
    reviewer_scope["scope"] = scope
    event = {
        "identity": _caller(["Reviewer"], REVIEWER),
        "info": {"fieldName": "listTestSetQueues"},
        "arguments": {},
    }
    with caplog.at_level("WARNING"), pytest.raises(PermissionError):
        index.handler(event, None)
    assert "Forbidden" in caplog.text


@pytest.mark.unit
@pytest.mark.parametrize("scope", [None, ["lending"]], ids=["unscoped", "in-scope"])
def test_a_reviewer_is_refused_a_test_set_claim(queues, reviewer_scope, scope, caplog):
    index, hitl, tracking = queues
    tracking.update_item(
        Key={"PK": f"testset#{TEST_SET_ID}", "SK": "metadata"},
        UpdateExpression="SET configVersion = :c",
        ExpressionAttributeValues={":c": "lending"},
    )
    reviewer_scope["scope"] = scope
    _put_doc_item(hitl, "x.pdf")
    event = {
        "identity": _caller(["Reviewer"], REVIEWER),
        "info": {"fieldName": "claimTestSetDocument"},
        "arguments": {"testSetId": TEST_SET_ID, "objectKey": "x.pdf"},
    }
    with caplog.at_level("WARNING"), pytest.raises(PermissionError):
        index.handler(event, None)
    assert "Forbidden" in caplog.text
    # The claim function itself refuses too, not only the dispatch.
    with pytest.raises(PermissionError, match="only Annotators"):
        index.claim_test_set_document(
            {"testSetId": TEST_SET_ID, "objectKey": "x.pdf"},
            {"identity": _caller(["Reviewer"], REVIEWER)},
        )
    item = hitl.get_item(Key={"PK": f"TSDOC#{TEST_SET_ID}", "SK": "D#x.pdf"})["Item"]
    assert not item.get("AssignedTo")


@pytest.mark.unit
def test_a_new_drafting_run_writes_no_scope_profile():
    """The stored `ScopeProfile` attribute is no longer written or removed: the
    Reviewer profile rule it served is gone (stored values are left in place)."""
    source = (Path(__file__).resolve().parent / "index.py").read_text(encoding="utf-8")
    assert "ScopeProfile" not in source
    assert "SCOPE_PROFILE_ATTRIBUTE" not in source


@pytest.mark.unit
def test_an_annotator_listed_on_the_queue_claims_an_open_document(queues):
    index, hitl, tracking = queues
    _put_doc_item(hitl, "a.pdf")
    claimed = index.claim_test_set_document(
        {"testSetId": TEST_SET_ID, "objectKey": "a.pdf"},
        {"identity": _caller(["Annotator"], ANNOTATOR)},
    )
    assert claimed["assignedTo"] == ANNOTATOR
    assert claimed["objectKey"] == "a.pdf"
    item = hitl.get_item(Key={"PK": f"TSDOC#{TEST_SET_ID}", "SK": "D#a.pdf"})["Item"]
    assert item["AssignedBy"] == ANNOTATOR
    assert _metadata(tracking)["QueueAssignedDocs"] == 1

    # A second claim of the same document is refused, naming who holds it.
    with pytest.raises(ValueError, match="ALREADY_CLAIMED"):
        index.claim_test_set_document(
            {"testSetId": TEST_SET_ID, "objectKey": "a.pdf"},
            {"identity": _caller(["Annotator"], ANNOTATOR)},
        )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("identity", "message"),
    [
        (_caller(["Admin"], "admin@example.com"), "only Annotators"),
        (_caller(["Annotator"], "other@example.com"), "aren't listed on this queue"),
    ],
)
def test_a_claim_is_refused_to_anyone_not_listed_on_the_queue(
    queues, identity, message
):
    index, hitl, _ = queues
    _put_doc_item(hitl, "a.pdf")
    with pytest.raises(PermissionError, match=f"^NOT_ELIGIBLE: .*{message}"):
        index.claim_test_set_document(
            {"testSetId": TEST_SET_ID, "objectKey": "a.pdf"}, {"identity": identity}
        )
    item = hitl.get_item(Key={"PK": f"TSDOC#{TEST_SET_ID}", "SK": "D#a.pdf"})["Item"]
    assert "Assignee" not in item


@pytest.mark.unit
@pytest.mark.parametrize(
    "args",
    [
        {"testSetId": "bad id!", "objectKey": "a.pdf"},
        {"testSetId": TEST_SET_ID, "objectKey": "../a.pdf"},
        {"testSetId": TEST_SET_ID, "objectKey": "/a.pdf"},
        {"testSetId": TEST_SET_ID},
    ],
)
def test_claim_and_release_refuse_malformed_identifiers(queues, args):
    index, _, _ = queues
    event = {"identity": _caller(["Annotator"], ANNOTATOR)}
    with pytest.raises(ValueError, match="^Invalid"):
        index.claim_test_set_document(args, event)
    with pytest.raises(ValueError, match="^Invalid"):
        index.release_test_set_document(args, event)


@pytest.mark.unit
def test_releasing_hands_the_document_back_to_the_queue(queues):
    index, hitl, tracking = queues
    _put_doc_item(hitl, "a.pdf")
    event = {"identity": _caller(["Annotator"], ANNOTATOR)}
    index.claim_test_set_document(
        {"testSetId": TEST_SET_ID, "objectKey": "a.pdf"}, event
    )

    result = index.release_test_set_document(
        {
            "testSetId": TEST_SET_ID,
            "objectKey": "a.pdf",
            "reason": "Out of time",
            "reviewNote": "  back tomorrow  ",
        },
        event,
    )

    assert result == {"testSetId": TEST_SET_ID, "objectKey": "a.pdf", "released": True}
    item = hitl.get_item(Key={"PK": f"TSDOC#{TEST_SET_ID}", "SK": "D#a.pdf"})["Item"]
    assert "Assignee" not in item and "OwnerPK" not in item
    # The skip is recorded with the document: who, why, and the note.
    [skip] = item["SkipHistory"]
    assert (skip["by"], skip["reason"], skip["note"]) == (
        ANNOTATOR.lower(),
        "Out of time",
        "back tomorrow",
    )
    meta = _metadata(tracking)
    assert (meta["QueueAssignedDocs"], meta["QueuePendingDocs"]) == (0, 1)


@pytest.mark.unit
@pytest.mark.parametrize("reason", [None, "", "Lunch"])
def test_a_release_needs_a_reason_from_the_sets_list(queues, reason):
    """Refused before the assignment ends."""
    index, hitl, _ = queues
    _put_doc_item(hitl, "b.pdf")
    event = {"identity": _caller(["Annotator"], ANNOTATOR)}
    index.claim_test_set_document(
        {"testSetId": TEST_SET_ID, "objectKey": "b.pdf"}, event
    )
    with pytest.raises(ValueError, match="REASON_REQUIRED"):
        index.release_test_set_document(
            {"testSetId": TEST_SET_ID, "objectKey": "b.pdf", "reason": reason}, event
        )
    item = hitl.get_item(Key={"PK": f"TSDOC#{TEST_SET_ID}", "SK": "D#b.pdf"})["Item"]
    assert "Assignee" in item and "SkipHistory" not in item


@pytest.mark.unit
def test_a_set_with_its_own_release_reasons_checks_against_them(queues):
    index, hitl, _ = queues
    index.update_test_set_queue(
        {"input": {"testSetId": TEST_SET_ID, "releaseReasons": ["Needs a tax expert"]}}
    )
    _put_doc_item(hitl, "c.pdf")
    event = {"identity": _caller(["Annotator"], ANNOTATOR)}
    index.claim_test_set_document(
        {"testSetId": TEST_SET_ID, "objectKey": "c.pdf"}, event
    )
    with pytest.raises(ValueError, match="REASON_REQUIRED"):
        index.release_test_set_document(
            {"testSetId": TEST_SET_ID, "objectKey": "c.pdf", "reason": "Out of time"},
            event,
        )
    index.release_test_set_document(
        {
            "testSetId": TEST_SET_ID,
            "objectKey": "c.pdf",
            "reason": "Needs a tax expert",
        },
        event,
    )


@pytest.mark.unit
def test_my_tasks_lists_only_sets_the_caller_may_still_open(queues, monkeypatch):
    index, hitl, _ = queues
    _put_doc_item(hitl, "a.pdf", Classes=["Invoice"], AlertCount=2)
    hitl.put_item(
        Item={
            "PK": "TSDOC#revoked-set",
            "SK": "D#b.pdf",
            "TestSetId": "revoked-set",
            "ObjectKey": "b.pdf",
        }
    )
    store = index._doc_store()
    for test_set_id, key in ((TEST_SET_ID, "a.pdf"), ("revoked-set", "b.pdf")):
        store.assign(test_set_id, key, ANNOTATOR, assigned_by="admin", time_limit=60)

    checked = []

    def scope(event, test_set_id, **_kwargs):
        checked.append(test_set_id)
        if test_set_id == "revoked-set":
            raise index.TestSetAccessDenied("no longer in scope")

    monkeypatch.setattr(index, "assert_can_access_test_set", scope)
    tasks = index.list_my_test_set_tasks(
        {"identity": _caller(["Annotator"], ANNOTATOR)}
    )

    assert sorted(checked) == sorted(["revoked-set", TEST_SET_ID])
    assert [(t["testSetId"], t["objectKey"]) for t in tasks] == [(TEST_SET_ID, "a.pdf")]
    assert tasks[0]["assignedTo"] == ANNOTATOR
    assert (tasks[0]["documentClasses"], tasks[0]["alertCount"]) == (["Invoice"], 2)


@pytest.mark.unit
def test_my_tasks_is_empty_for_a_caller_with_no_email(queues):
    index, _, _ = queues
    assert index.list_my_test_set_tasks({"identity": {"claims": {}}}) == []


@pytest.mark.unit
def test_get_annotation_queue_returns_the_set_name(queues, monkeypatch):
    """The breadcrumb names the set from the metadata this query already reads."""
    index, _, _ = queues
    monkeypatch.setattr(index, "_harvest_active_label_job", lambda *a: None)
    monkeypatch.setattr(index, "_ensure_summaries", lambda *a: ("READY", 0))

    result = index.handler(
        _event("getAnnotationQueue", {"testSetId": TEST_SET_ID}), None
    )

    assert (result["testSetId"], result["name"]) == (TEST_SET_ID, "my set")


@pytest.mark.unit
def test_get_annotation_queue_returns_the_declared_profile(queues, monkeypatch):
    """The editor offers the classes of the profile the set declares.

    Without it the editor fell back to the active profile, which may define none
    of the set's classes, and the structure controls were never offered.
    """
    index, _, tracking = queues
    monkeypatch.setattr(index, "_harvest_active_label_job", lambda *a: None)
    monkeypatch.setattr(index, "_ensure_summaries", lambda *a: ("READY", 0))
    event = _event("getAnnotationQueue", {"testSetId": TEST_SET_ID})

    assert index.handler(event, None)["configVersion"] is None

    tracking.update_item(
        Key={"PK": f"testset#{TEST_SET_ID}", "SK": "metadata"},
        UpdateExpression="SET configVersion = :c",
        ExpressionAttributeValues={":c": "extractbenchpro"},
    )
    assert index.handler(event, None)["configVersion"] == "extractbenchpro"


# --- BatchGetItem UnprocessedKeys --------------------------------------------
#
# DynamoDB returns keys it did not read under throttling in ``UnprocessedKeys``.
# These tests drive both BatchGetItem sites through a botocore Stubber, which
# validates every queued response against the DynamoDB service model, so the
# response shapes are the service's own rather than hand-written guesses. The
# stubbed client is the one ``db_client`` holds, and ``boto3.resource`` is pointed
# at it too, so code that builds its own resource is driven by the same stubs.
# A Stubber raises once its queue is empty, so no loop here can run unbounded.


def _wire_testset(set_id):
    return {
        "PK": {"S": f"testset#{set_id}"},
        "SK": {"S": "metadata"},
        "id": {"S": set_id},
        "name": {"S": set_id},
    }


def _wire_key(pk):
    return {
        "PK": {"S": pk},
        "SK": {"S": "metadata" if pk.startswith("testset#") else "none"},
    }


@pytest.fixture
def stubbed_ddb(resolver, monkeypatch):
    from botocore.stub import Stubber

    from idp_common.dynamodb import client as ddb_client_module

    index, _ = resolver
    resource = index.db_client.dynamodb
    monkeypatch.setattr(index.boto3, "resource", lambda *a, **k: resource)
    sleeps = []
    monkeypatch.setattr(ddb_client_module, "_backoff_sleep", sleeps.append)
    stubber = Stubber(resource.meta.client)
    with stubber:
        yield index, stubber, sleeps


def _batch_request(pks):
    """The request the first call must carry: every key, none dropped.

    Expected parameters are compared before the resource layer serializes them,
    so they are plain values rather than wire-format attribute values.
    """
    keys = [{k: v["S"] for k, v in _wire_key(pk).items()} for pk in pks]
    return {"RequestItems": {TRACKING_TABLE: {"Keys": keys}}}


def _batch_response(items, unprocessed_pks=()):
    response = {"Responses": {TRACKING_TABLE: items}}
    response["UnprocessedKeys"] = (
        {TRACKING_TABLE: {"Keys": [_wire_key(pk) for pk in unprocessed_pks]}}
        if unprocessed_pks
        else {}
    )
    return response


@pytest.mark.unit
def test_test_set_listing_retries_unprocessed_keys(stubbed_ddb):
    index, stubber, sleeps = stubbed_ddb
    stubber.add_response(
        "query",
        {
            "Items": [
                {"PK": {"S": "testset#a"}, "SK": {"S": "metadata"}},
                {"PK": {"S": "testset#b"}, "SK": {"S": "metadata"}},
            ]
        },
    )
    stubber.add_response(
        "batch_get_item",
        _batch_response([_wire_testset("a")], ["testset#b"]),
        _batch_request(["testset#a", "testset#b"]),
    )
    # Explicit terminator: nothing left unprocessed.
    stubber.add_response("batch_get_item", _batch_response([_wire_testset("b")]))

    records = index._load_test_set_records()

    assert sorted(r["id"] for r in records) == ["a", "b"]
    assert sleeps == [1], "the retry must back off before re-submitting"
    stubber.assert_no_pending_responses()


@pytest.mark.unit
def test_test_set_listing_never_returns_a_partial_batch(stubbed_ddb, caplog):
    """Keys still unprocessed after the retry bound must not yield a short list.

    The helper raises, and the listing falls back to the full scan.
    """
    index, stubber, sleeps = stubbed_ddb
    stubber.add_response(
        "query",
        {
            "Items": [
                {"PK": {"S": "testset#a"}, "SK": {"S": "metadata"}},
                {"PK": {"S": "testset#b"}, "SK": {"S": "metadata"}},
            ]
        },
    )
    stubber.add_response(
        "batch_get_item", _batch_response([_wire_testset("a")], ["testset#b"])
    )
    for _ in range(5):
        stubber.add_response("batch_get_item", _batch_response([], ["testset#b"]))
    stubber.add_response(
        "scan", {"Items": [_wire_testset("a"), _wire_testset("b")], "Count": 2}
    )

    with caplog.at_level("WARNING"):
        records = index._load_test_set_records()

    assert sorted(r["id"] for r in records) == ["a", "b"]
    # The fallback must be reached by the retry bound, not by any other error.
    assert "unprocessed keys remain" in caplog.text
    stubber.assert_no_pending_responses()


@pytest.mark.unit
def test_claim_state_keeps_rows_read_when_keys_stay_unprocessed(
    stubbed_ddb, monkeypatch, caplog
):
    """A document left unread loses its claim state, loudly; the rows that were
    read keep theirs rather than being discarded with the batch."""
    index, stubber, sleeps = stubbed_ddb
    monkeypatch.setattr(
        index, "_run_id_by_object_key", lambda _id, _meta=None: ({}, "run1")
    )
    docs = [{"objectKey": "a.pdf"}, {"objectKey": "b.pdf"}, {"objectKey": "c.pdf"}]
    unclaimed = {"PK": {"S": "doc#run1/c.pdf"}, "SK": {"S": "none"}}
    claimed = {
        "PK": {"S": "doc#run1/a.pdf"},
        "SK": {"S": "none"},
        "HITLReviewOwner": {"S": "alice"},
        "HITLStatus": {"S": "Completed"},
    }
    stubber.add_response(
        "batch_get_item", _batch_response([claimed, unclaimed], ["doc#run1/b.pdf"])
    )
    for _ in range(5):
        stubber.add_response("batch_get_item", _batch_response([], ["doc#run1/b.pdf"]))

    with caplog.at_level("WARNING"):
        state = index._claim_state_for_documents(TEST_SET_ID, {}, docs)

    assert state == {
        "a.pdf": {"owner": "alice", "status": "Completed", "exists": True},
        "c.pdf": {"owner": "", "status": "", "exists": True},
    }
    assert "Could not read claim state" in caplog.text
    assert "unprocessed keys remain" in caplog.text
    stubber.assert_no_pending_responses()


@pytest.mark.unit
def test_claim_state_retries_unprocessed_keys(stubbed_ddb, monkeypatch):
    index, stubber, sleeps = stubbed_ddb
    monkeypatch.setattr(
        index, "_run_id_by_object_key", lambda _id, _meta=None: ({}, "run1")
    )
    docs = [{"objectKey": "a.pdf"}, {"objectKey": "b.pdf"}]
    item_b = {
        "PK": {"S": "doc#run1/b.pdf"},
        "SK": {"S": "none"},
        "HITLReviewOwner": {"S": "bob"},
    }
    stubber.add_response(
        "batch_get_item",
        _batch_response([], ["doc#run1/b.pdf"]),
        _batch_request(["doc#run1/a.pdf", "doc#run1/b.pdf"]),
    )
    stubber.add_response("batch_get_item", _batch_response([item_b]))

    state = index._claim_state_for_documents(TEST_SET_ID, {}, docs)

    assert state == {"b.pdf": {"owner": "bob", "status": "", "exists": True}}
    stubber.assert_no_pending_responses()


# --------------------------------------------------------------------------
# A configuration profile the caller names is held to allowedConfigVersions
# --------------------------------------------------------------------------

_NAMED_PROFILE_OPS = (
    # (field, arguments, handler function the dispatch reaches)
    (
        "generateDraftLabels",
        {"input": {"testSetId": TEST_SET_ID, "configVersion": "{v}"}},
        "generate_draft_labels",
    ),
    (
        "reextractTestSetDocument",
        {
            "input": {
                "testSetId": TEST_SET_ID,
                "objectKey": "doc-a.pdf",
                "configVersion": "{v}",
            }
        },
        "reextract_test_set_document",
    ),
    (
        "estimateReviewEffort",
        {"testSetId": TEST_SET_ID, "configVersion": "{v}"},
        "estimate_review_effort",
    ),
)


def _with_version(arguments, version):
    import json

    return json.loads(json.dumps(arguments).replace("{v}", version))


@pytest.fixture
def profile_scoped(resolver, monkeypatch):
    """An Author scoped to ``lending-*``, with every other check on the path open."""
    from unittest import mock

    index, _ = resolver
    monkeypatch.setattr(
        index, "resolve_allowed_config_versions", lambda *a, **k: ["lending-*"]
    )
    monkeypatch.setattr(index, "_assert_set_access", lambda *a, **k: None)
    monkeypatch.setattr(index, "_assert_assignee", lambda *a, **k: None)
    monkeypatch.setattr(index, "_refresh_summary", lambda *a, **k: None)
    reached = {}
    for _, _, function in _NAMED_PROFILE_OPS:
        reached[function] = mock.MagicMock(return_value={"ok": True})
        monkeypatch.setattr(index, function, reached[function])
    return index, reached


@pytest.mark.unit
@pytest.mark.parametrize(
    "field,arguments,function",
    _NAMED_PROFILE_OPS,
    ids=[o[0] for o in _NAMED_PROFILE_OPS],
)
def test_a_named_profile_outside_scope_is_refused(
    profile_scoped, field, arguments, function
):
    index, reached = profile_scoped
    with pytest.raises(index.ResourceAccessDenied):
        index.handler(
            _event(field, _with_version(arguments, "payroll"), groups=("Author",)),
            None,
        )
    reached[function].assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize(
    "field,arguments,function",
    _NAMED_PROFILE_OPS,
    ids=[o[0] for o in _NAMED_PROFILE_OPS],
)
def test_a_named_profile_inside_scope_is_served(
    profile_scoped, field, arguments, function
):
    index, reached = profile_scoped
    index.handler(
        _event(field, _with_version(arguments, "lending-v2"), groups=("Author",)), None
    )
    reached[function].assert_called_once()


@pytest.mark.unit
def test_no_named_profile_uses_the_sets_own_and_checks_nothing(profile_scoped):
    index, reached = profile_scoped
    index.handler(
        _event("estimateReviewEffort", {"testSetId": TEST_SET_ID}, groups=("Author",)),
        None,
    )
    reached["estimate_review_effort"].assert_called_once()


@pytest.mark.unit
def test_an_admin_naming_any_profile_is_served(profile_scoped):
    index, reached = profile_scoped
    index.handler(
        _event(
            "estimateReviewEffort",
            {"testSetId": TEST_SET_ID, "configVersion": "payroll"},
            groups=("Admin",),
        ),
        None,
    )
    reached["estimate_review_effort"].assert_called_once()


@pytest.mark.unit
@pytest.mark.parametrize(
    "field,arguments,function",
    _NAMED_PROFILE_OPS,
    ids=[o[0] for o in _NAMED_PROFILE_OPS],
)
def test_naming_the_sets_own_profile_is_served_like_omitting_it(
    profile_scoped, monkeypatch, field, arguments, function
):
    """The UI names the set's own profile on a re-extract. That profile is used
    unchecked when omitted, so naming it is not refused either."""
    index, reached = profile_scoped
    monkeypatch.setattr(
        index, "_resolve_set_config_version", lambda *a, **k: ("payroll", "test-set")
    )
    index.handler(
        _event(field, _with_version(arguments, "payroll"), groups=("Author",)), None
    )
    reached[function].assert_called_once()


@pytest.mark.unit
def test_naming_a_profile_other_than_the_sets_own_is_still_refused(
    profile_scoped, monkeypatch
):
    index, reached = profile_scoped
    monkeypatch.setattr(
        index, "_resolve_set_config_version", lambda *a, **k: ("lending-v1", "test-set")
    )
    with pytest.raises(index.ResourceAccessDenied):
        index.handler(
            _event(
                "estimateReviewEffort",
                {"testSetId": TEST_SET_ID, "configVersion": "payroll"},
                groups=("Author",),
            ),
            None,
        )
    reached["estimate_review_effort"].assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize(
    "token",
    [
        "not-a-token",
        "1abc-raw-s3-continuation-token",
        "match:50",
        # The encoded format this listing issued before its tokens were sealed.
        encode_opaque_token("1abc-raw-s3-continuation-token", listing="my-set/input/"),
    ],
)
def test_a_page_token_this_listing_did_not_issue_is_a_client_error(resolver, token):
    """Handed to S3 as is, a made-up token came back as InvalidArgument: a 500."""
    index, s3 = resolver
    _seed_document(s3, "doc-0.pdf")

    with pytest.raises(ValueError, match="^BAD_CURSOR: nextToken is not valid"):
        index.handler(
            _event(
                "getTestSetDocuments", {"testSetId": TEST_SET_ID, "nextToken": token}
            ),
            None,
        )


@pytest.mark.unit
def test_a_page_token_from_another_listing_is_refused(resolver):
    """The token is bound to the prefix it pages through."""
    index, s3 = resolver
    for i in range(3):
        _seed_document(s3, f"doc-{i}.pdf")
    first = index.handler(
        _event("getTestSetDocuments", {"testSetId": TEST_SET_ID, "limit": 1}), None
    )
    assert first["nextToken"]

    with pytest.raises(ValueError, match="^BAD_CURSOR: nextToken is not valid"):
        index.handler(
            _event(
                "getTestSetDocuments",
                {
                    "testSetId": TEST_SET_ID,
                    "objectKey": "doc-1.pdf",
                    "nextToken": first["nextToken"],
                },
            ),
            None,
        )


@pytest.mark.unit
@pytest.mark.parametrize("bucket_type", ["output", "", "INPUT"])
def test_an_unknown_bucket_type_is_a_client_error(resolver, bucket_type):
    """listBucketFiles raised a bare Exception for these, which answered 500."""
    index, _s3 = resolver

    with pytest.raises(ValueError, match="bucketType must be one of"):
        index.handler(
            _event("listBucketFiles", {"bucketType": bucket_type, "filePattern": "*"}),
            None,
        )


# --------------------------------------------------------------------------- #
# Granting the test set on the Annotator's own user row
# --------------------------------------------------------------------------- #
USERS_TABLE = "users-table"
MIXED = "Mixed.Case@Example.com"


def _users_table():
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    return ddb.create_table(
        TableName=USERS_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "email", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "EmailIndex",
                "KeySchema": [{"AttributeName": "email", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _account(email=MIXED, sub="sub-mixed"):
    return {"sub": sub, "email": email, "groups": frozenset({"Annotator"})}


@pytest.mark.unit
def test_a_mixed_case_annotator_is_granted_on_their_existing_row(resolver, monkeypatch):
    """The assignee arrives lowercased; the row User Management stored keeps the
    capitals. The grant lands on that row (and its scope) rather than a new one."""
    index, _ = resolver
    monkeypatch.setenv("USERS_TABLE_NAME", USERS_TABLE)
    table = _users_table()
    table.put_item(
        Item={
            "PK": "USER#mixed",
            "SK": "USER#mixed",
            "email": MIXED,
            "allowedConfigVersions": ["acme-*"],
        }
    )

    index._grant_allowed_test_set(MIXED.lower(), TEST_SET_ID, _account())

    rows = table.scan()["Items"]
    assert len(rows) == 1, "a second, lowercased user row was created"
    assert rows[0]["PK"] == "USER#mixed"
    assert rows[0]["allowedTestSets"] == [TEST_SET_ID]
    assert rows[0]["allowedConfigVersions"] == ["acme-*"]


@pytest.mark.unit
def test_a_new_row_keeps_the_address_as_cognito_stores_it(resolver, monkeypatch):
    index, _ = resolver
    monkeypatch.setenv("USERS_TABLE_NAME", USERS_TABLE)
    table = _users_table()

    index._grant_allowed_test_set(MIXED.lower(), TEST_SET_ID, _account())

    (row,) = table.scan()["Items"]
    assert row["email"] == MIXED
    assert row["cognitoSub"] == "sub-mixed"
    assert row["allowedTestSets"] == [TEST_SET_ID]


@pytest.mark.unit
def test_cognito_account_returns_the_stored_email():
    from datetime import datetime, timezone

    from idp_common.review_queues.annotators import cognito_account

    class _Cognito:
        def list_users(self, **kwargs):
            return {
                "Users": [
                    {
                        "Username": "u-1",
                        "UserCreateDate": datetime(2026, 1, 1, tzinfo=timezone.utc),
                        "Attributes": [
                            {"Name": "sub", "Value": "sub-1"},
                            {"Name": "email", "Value": MIXED},
                        ],
                    }
                ]
            }

        def admin_list_groups_for_user(self, **kwargs):
            return {"Groups": [{"GroupName": "Annotator"}]}

    account = cognito_account("pool", MIXED.lower(), client_factory=_Cognito)

    assert account["email"] == MIXED
    assert account["sub"] == "sub-1"
    assert account["groups"] == frozenset({"Annotator"})


def _pages(index, arguments, identity_claims=None, limit=10):
    tokens, names, token = [], [], None
    for _ in range(limit):
        args = dict(arguments, **({"nextToken": token} if token else {}))
        event = _event("getTestSetDocuments", args)
        if identity_claims is not None:
            event["identity"]["claims"].update(identity_claims)
        page = index.handler(event, None)
        names += [d["objectKey"] for d in page["documents"]]
        token = page["nextToken"]
        if not token:
            break
        tokens.append(token)
    return names, tokens


@pytest.mark.unit
@pytest.mark.parametrize("search", [None, "doc"])
def test_the_page_token_is_sealed_and_pages_the_whole_set(resolver, search):
    """Listing and search pages both: every document once, through sealed tokens."""
    index, s3 = resolver
    for i in range(5):
        _seed_document(s3, f"doc-{i}.pdf")
    args = {"testSetId": TEST_SET_ID, "limit": 2}
    if search:
        args["search"] = search

    names, tokens = _pages(index, args)

    assert sorted(names) == [f"doc-{i}.pdf" for i in range(5)]
    assert len(tokens) == 2
    for token in tokens:
        assert token.startswith(page_tokens.SEALED_PREFIX)
        for revealing in ("match:", TEST_SET_ID, "doc-"):
            assert revealing not in token


@pytest.mark.unit
def test_a_page_token_from_another_caller_is_refused(resolver):
    index, s3 = resolver
    for i in range(3):
        _seed_document(s3, f"doc-{i}.pdf")
    _, tokens = _pages(index, {"testSetId": TEST_SET_ID, "limit": 1}, {"sub": "a"})
    assert tokens

    event = _event(
        "getTestSetDocuments", {"testSetId": TEST_SET_ID, "nextToken": tokens[0]}
    )
    event["identity"]["claims"]["sub"] = "b"
    with pytest.raises(ValueError, match="^BAD_CURSOR: nextToken is not valid"):
        index.handler(event, None)


@pytest.mark.unit
def test_a_search_page_token_is_refused_for_another_search(resolver):
    index, s3 = resolver
    for i in range(3):
        _seed_document(s3, f"doc-{i}.pdf")
    _, tokens = _pages(index, {"testSetId": TEST_SET_ID, "limit": 1, "search": "doc"})
    assert tokens

    for other in ({"search": "doc-1"}, {}):
        with pytest.raises(ValueError, match="^BAD_CURSOR: nextToken is not valid"):
            index.handler(
                _event(
                    "getTestSetDocuments",
                    {"testSetId": TEST_SET_ID, "nextToken": tokens[0], **other},
                ),
                None,
            )


@pytest.mark.unit
def test_an_expired_page_token_is_refused(resolver, monkeypatch):
    index, s3 = resolver
    for i in range(3):
        _seed_document(s3, f"doc-{i}.pdf")
    _, tokens = _pages(index, {"testSetId": TEST_SET_ID, "limit": 1})
    assert tokens
    later = page_tokens.time.time() + page_tokens.TOKEN_TTL_SECONDS + 3600
    monkeypatch.setattr(page_tokens.time, "time", lambda: later)

    with pytest.raises(ValueError, match="^BAD_CURSOR: nextToken is not valid"):
        index.handler(
            _event(
                "getTestSetDocuments",
                {"testSetId": TEST_SET_ID, "nextToken": tokens[0]},
            ),
            None,
        )
