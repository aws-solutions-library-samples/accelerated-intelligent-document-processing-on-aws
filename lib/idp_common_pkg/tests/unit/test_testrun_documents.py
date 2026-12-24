# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""``idp_common.testrun_documents``: which documents a Test Studio run submitted,
and who may read them; the vendored copies; and the ``document_scope`` refusal
built on it."""

from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from idp_common import document_scope, testrun_documents

REPO_ROOT = next(
    parent
    for parent in Path(__file__).resolve().parents
    if (parent / "lib" / "idp_common_pkg").is_dir()
)
CANONICAL = REPO_ROOT / "lib/idp_common_pkg/idp_common/testrun_documents.py"
_LAMBDA = REPO_ROOT / "nested/api-resolvers/src/lambda"
# The resolvers that carry no idp_common layer and so vendor the module.
VENDORED = [
    _LAMBDA / "list_documents_gsi_resolver/testrun_documents.py",
    _LAMBDA / "list_documents_range_resolver/testrun_documents.py",
    _LAMBDA / "get_file_contents_resolver/testrun_documents.py",
]


@pytest.mark.unit
@pytest.mark.parametrize("vendored", VENDORED, ids=lambda p: p.parent.name)
def test_vendored_copy_matches_canonical(vendored):
    assert vendored.read_text() == CANONICAL.read_text(), (
        f"{vendored} has drifted from {CANONICAL}. Re-sync with:\n"
        f"  cp {CANONICAL.relative_to(REPO_ROOT)} {vendored.relative_to(REPO_ROOT)}"
    )


@pytest.mark.unit
def test_every_resolver_that_imports_the_module_without_the_layer_has_a_copy():
    """A resolver importing the bare module name must ship the vendored copy."""
    importers = sorted(
        path.parent
        for path in _LAMBDA.glob("*/*.py")
        if any(
            line.split("#")[0].strip() == "import testrun_documents"
            for line in path.read_text().splitlines()
        )
    )
    assert importers, "no resolver imports the vendored module"
    assert set(importers) == {path.parent for path in VENDORED}


@pytest.mark.unit
@pytest.mark.parametrize(
    "groups,allowed",
    [
        (["Admin"], True),
        (["Author"], True),
        (["Annotator"], True),
        (["Viewer", "Author"], True),
        (["Viewer"], False),
        (["Reviewer"], False),
        (["Viewer", "Reviewer"], False),
        ([], False),
    ],
)
def test_who_may_read_test_run_documents(groups, allowed):
    assert testrun_documents.may_read_test_run_documents(groups) is allowed


@pytest.mark.unit
def test_groups_from_claims_accepts_a_single_string():
    assert testrun_documents.groups_from_claims({"cognito:groups": "Viewer"}) == [
        "Viewer"
    ]
    assert testrun_documents.groups_from_claims(None) == []


@pytest.mark.unit
@pytest.mark.parametrize(
    "key,item,runs,expected",
    [
        ("r/a.pdf", {"TestSetId": "s"}, set(), True),
        ("a.pdf", {"SubmissionSource": "test-studio"}, set(), True),
        # Another internal source is not Test Studio.
        ("a.pdf", {"SubmissionSource": "pii-anonymizer"}, set(), False),
        ("run-1/a.pdf", {}, {"run-1"}, True),
        ("run-1/a.pdf", None, {"run-1"}, True),
        ("invoices/a.pdf", {}, {"run-1"}, False),
        ("a.pdf", {}, {"a.pdf"}, False),
        ("run-1/", {}, {"run-1"}, False),
    ],
)
def test_is_test_run_document(key, item, runs, expected):
    asked = []

    def run_exists(run_id):
        asked.append(run_id)
        return run_id in runs

    assert testrun_documents.is_test_run_document(key, item, run_exists) is expected
    if testrun_documents.has_test_run_marker(item):
        assert asked == [], "a marker decides without reading the run record"


def _tracking_table():
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    return ddb.create_table(
        TableName="Tracking",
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


@pytest.mark.unit
@mock_aws
def test_run_record_lookup_reads_each_run_once():
    table = _tracking_table()
    table.put_item(Item=testrun_documents.run_record_key("run-1"))
    lookup = testrun_documents.RunRecordLookup(lambda: table)
    assert lookup("run-1") is True
    assert lookup("run-1") is True
    assert lookup("other") is False
    assert lookup.reads == 2


def _claims(*groups):
    return {"cognito:groups": list(groups)}


@pytest.mark.unit
@mock_aws
def test_document_scope_refuses_a_test_run_document_to_a_viewer_or_reviewer():
    table = _tracking_table()
    table.put_item(
        Item={"PK": "doc#run-1/a.pdf", "SK": "none", "SubmissionSource": "test-studio"}
    )
    table.put_item(Item={"PK": "doc#up/b.pdf", "SK": "none"})
    for groups in (("Viewer",), ("Reviewer",)):
        with pytest.raises(PermissionError) as refused:
            document_scope.assert_not_hidden_test_run_document(
                _claims(*groups), "run-1/a.pdf", tracking_table=table
            )
        assert str(refused.value) == document_scope.REFUSAL
        document_scope.assert_not_hidden_test_run_document(
            _claims(*groups), "up/b.pdf", tracking_table=table
        )
    for groups in (("Admin",), ("Author",), ("Annotator",)):
        document_scope.assert_not_hidden_test_run_document(
            _claims(*groups), "run-1/a.pdf", tracking_table=table
        )


@pytest.mark.unit
def test_document_scope_reads_nothing_for_a_caller_with_test_studio():
    def table():
        raise AssertionError("an Author's request must not read the table")

    document_scope.assert_not_hidden_test_run_document(
        _claims("Author"), "run-1/a.pdf", tracking_table=table
    )
    assert (
        document_scope.hides_test_run_document(
            ["Author"], "run-1/a.pdf", tracking_table=table
        )
        is False
    )


@pytest.mark.unit
@mock_aws
def test_is_test_run_document_key_reads_the_row_and_the_run_record():
    table = _tracking_table()
    table.put_item(Item=testrun_documents.run_record_key("run-1"))
    table.put_item(Item={"PK": "doc#up/c.pdf", "SK": "none", "TestSetId": "ts-1"})
    table.put_item(Item={"PK": "doc#up/b.pdf", "SK": "none"})
    is_run = document_scope.is_test_run_document_key
    # The key rule, for a row that is present or not.
    assert is_run("run-1/a.pdf", tracking_table=table) is True
    # A row marker, read from the table or taken from the row in hand.
    assert is_run("up/c.pdf", tracking_table=table) is True
    assert is_run("up/b.pdf", tracking_table=table, item={"TestSetId": "x"}) is True
    assert is_run("up/b.pdf", tracking_table=table) is False
    assert is_run("missing.pdf", tracking_table=table) is False


@pytest.mark.unit
@mock_aws
def test_hides_test_run_document_is_the_role_rule_over_the_document_rule():
    table = _tracking_table()
    table.put_item(Item=testrun_documents.run_record_key("run-1"))
    runs = testrun_documents.RunRecordLookup(table)
    for groups in (["Viewer"], ["Reviewer"], []):
        assert document_scope.hides_test_run_document(
            groups, "run-1/a.pdf", tracking_table=table, run_exists=runs
        )
        assert not document_scope.hides_test_run_document(
            groups, "up/b.pdf", tracking_table=table, run_exists=runs
        )
    # The shared lookup read each folder's run record once (run-1 and up) for
    # every call above.
    assert runs.reads == 2
    for groups in (["Admin"], ["Author"], ["Annotator"], ["Viewer", "Author"]):
        assert not document_scope.hides_test_run_document(
            groups, "run-1/a.pdf", tracking_table=table
        )
