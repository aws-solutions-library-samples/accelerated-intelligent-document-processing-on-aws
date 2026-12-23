# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Caller-supplied document attributes (#1851, increment 1).

The S3 intake path is exercised end to end against moto's S3 and DynamoDB: an
object is uploaded with real user metadata (and, for the sidecar route, a real
second object), ``Document.from_s3_event`` reads it with a real ``head_object``,
and the document is written to and read back from a real tracking table. moto
lower-cases user-metadata names the way S3 does, which is the behaviour the
inline route's name mapping depends on.
"""

import hashlib
import json
import logging
import math

import boto3
import pytest
from moto import mock_aws

from idp_common import document_attributes as da
from idp_common.dynamodb.client import DynamoDBClient
from idp_common.dynamodb.service import DocumentDynamoDBService
from idp_common.models import Document, Status

REGION = "us-east-1"
BUCKET = "attr-input-bucket"
OTHER_BUCKET = "attr-other-bucket"
TABLE = "attr-tracking-table"


def _s3():
    client = boto3.client("s3", region_name=REGION)
    client.create_bucket(Bucket=BUCKET)
    client.create_bucket(Bucket=OTHER_BUCKET)
    return client


def _event(key, bucket=BUCKET):
    return {
        "detail": {"bucket": {"name": bucket}, "object": {"key": key}},
        "time": "2026-11-20T00:00:00Z",
    }


def _service():
    boto3.resource("dynamodb", region_name=REGION).create_table(
        TableName=TABLE,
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
    return DocumentDynamoDBService(
        dynamodb_client=DynamoDBClient(table_name=TABLE, region=REGION)
    )


def _raw_item(key):
    return (
        boto3.resource("dynamodb", region_name=REGION)
        .Table(TABLE)
        .get_item(Key={"PK": f"doc#{key}", "SK": "none"})["Item"]
    )


# --------------------------------------------------------------------------- #
# The rules
# --------------------------------------------------------------------------- #
@pytest.mark.unit
@pytest.mark.parametrize(
    "key",
    ["a", "account_id", "case-ref", "0abc", "a" * 63, "x_1-2"],
)
def test_keys_matching_the_rule_are_accepted(key):
    assert da.key_problem(key) is None


@pytest.mark.unit
@pytest.mark.parametrize(
    "key",
    [
        "",
        "A",
        "Account",
        "_lead",
        "-lead",
        "a" * 64,
        "a b",
        "a.b",
        "a/b",
        "é",
        5,
        "abc\n",
        "abc\r\n",
    ],
)
def test_keys_outside_the_rule_are_refused(key):
    assert da.key_problem(key) is not None


@pytest.mark.unit
@pytest.mark.parametrize(
    "value",
    [
        "",
        "ACME-0042",
        "x" * da.MAX_STRING_BYTES,
        0,
        -3,
        2.5,
        True,
        False,
        0.0,
        da.MAX_FLOAT_MAGNITUDE,
        -da.MAX_FLOAT_MAGNITUDE,
        da.MIN_FLOAT_MAGNITUDE,
        da.MAX_SAFE_INTEGER,
        ["a", 1, True],
        ["x"] * da.MAX_LIST_ITEMS,
        [],
    ],
)
def test_values_within_the_rules_are_accepted(value):
    assert da.value_problem(value) is None


@pytest.mark.unit
@pytest.mark.parametrize(
    "value",
    [
        None,
        {"nested": "object"},
        [["nested"]],
        [{"a": 1}],
        "x" * (da.MAX_STRING_BYTES + 1),
        "é" * (da.MAX_STRING_BYTES // 2 + 1),  # bound is bytes, not characters
        ["x"] * (da.MAX_LIST_ITEMS + 1),
        ["x" * (da.MAX_STRING_BYTES + 1)],
        math.inf,
        math.nan,
        1e200,
        -1e200,
        1e16,
        1e-200,
        5e-324,
        "\ud800",
        ["ok", "\udfff"],
        da.MAX_SAFE_INTEGER + 1,
        -(da.MAX_SAFE_INTEGER + 1),
    ],
)
def test_values_outside_the_rules_are_refused(value):
    assert da.value_problem(value) is not None


@pytest.mark.unit
def test_count_bound_keeps_the_first_keys_in_sorted_order():
    candidate = {f"k{i:03d}": "v" for i in range(da.MAX_ATTRIBUTES + 5)}
    intake = da.sanitize_attributes(candidate)
    assert len(intake.attributes) == da.MAX_ATTRIBUTES
    assert sorted(intake.attributes) == sorted(candidate)[: da.MAX_ATTRIBUTES]
    assert [k for k, _ in intake.dropped] == sorted(candidate)[da.MAX_ATTRIBUTES :]


@pytest.mark.unit
def test_total_size_bound_is_enforced():
    # 40 strings of 1000 bytes each is ~41 KB, over the 32 KB total.
    candidate = {f"k{i:02d}": "x" * 1000 for i in range(40)}
    intake = da.sanitize_attributes(candidate)
    assert intake.dropped
    assert da.serialized_size(intake.attributes) <= da.MAX_TOTAL_BYTES
    assert all("larger than" in why for _, why in intake.dropped)
    # Adding any dropped key back would break the bound, so nothing was dropped
    # that fitted.
    first_dropped = intake.dropped[0][0]
    trial = dict(intake.attributes, **{first_dropped: candidate[first_dropped]})
    assert da.serialized_size(trial) > da.MAX_TOTAL_BYTES


@pytest.mark.unit
def test_validate_raises_naming_every_problem():
    with pytest.raises(da.AttributeValidationError) as exc:
        da.validate_attributes({"Bad": "x", "ok": "y", "nested": {"a": 1}})
    message = str(exc.value)
    assert "'Bad'" in message and "'nested'" in message and "'ok'" not in message


@pytest.mark.unit
@pytest.mark.parametrize("bad", [None, [], "a=b", 3])
def test_validate_refuses_a_non_object(bad):
    with pytest.raises(da.AttributeValidationError):
        da.validate_attributes(bad)


@pytest.mark.unit
def test_an_invalid_key_is_quoted_bounded():
    intake = da.sanitize_attributes({"A" * 5000: "v"})
    ((key, _),) = intake.dropped
    assert len(key) <= 70


# --------------------------------------------------------------------------- #
# The Document model
# --------------------------------------------------------------------------- #
@pytest.mark.unit
def test_a_document_without_attributes_serialises_without_the_key():
    data = Document(id="k", input_key="k").to_dict()
    assert "attributes" not in data
    assert Document.from_dict(data).attributes == {}


@pytest.mark.unit
def test_attributes_round_trip_through_to_dict_and_from_dict():
    attrs = {"account_id": "ACME-0042", "amount": 12.5, "flags": ["a", True]}
    doc = Document(id="k", input_key="k", attributes=dict(attrs))
    restored = Document.from_dict(json.loads(doc.to_json()))
    assert restored.attributes == attrs


# --------------------------------------------------------------------------- #
# S3 intake, end to end
# --------------------------------------------------------------------------- #
@pytest.mark.unit
@mock_aws
def test_inline_metadata_is_read_with_hyphens_as_underscores():
    s3 = _s3()
    s3.put_object(
        Bucket=BUCKET,
        Key="in/doc.pdf",
        Body=b"%PDF",
        Metadata={"idp-attr-account-id": "ACME-0042", "config-version": "v1"},
    )
    doc = Document.from_s3_event(_event("in/doc.pdf"), "out")
    assert doc.attributes == {"account_id": "ACME-0042"}
    assert doc.config_version == "v1"
    assert doc.processing_issues == []


@pytest.mark.unit
@mock_aws
def test_an_upload_without_attributes_produces_the_same_document_as_before():
    s3 = _s3()
    s3.put_object(Bucket=BUCKET, Key="in/plain.pdf", Body=b"%PDF")
    doc = Document.from_s3_event(_event("in/plain.pdf"), "out")
    assert doc.attributes == {}
    assert doc.processing_issues == []
    assert "attributes" not in doc.to_dict()


@pytest.mark.unit
@mock_aws
def test_the_sidecar_route_reads_a_typed_set():
    s3 = _s3()
    attrs = {"case-ref": "C-1", "amount": 42, "tags": ["x", "y"], "urgent": True}
    s3.put_object(
        Bucket=BUCKET, Key="in/doc.pdf" + da.SIDECAR_SUFFIX, Body=json.dumps(attrs)
    )
    s3.put_object(
        Bucket=BUCKET,
        Key="in/doc.pdf",
        Body=b"%PDF",
        Metadata={
            da.SIDECAR_URI_METADATA_KEY: f"s3://{BUCKET}/in/doc.pdf"
            + da.SIDECAR_SUFFIX,
            "idp-attr-urgent": "inline-wins",
        },
    )
    doc = Document.from_s3_event(_event("in/doc.pdf"), "out")
    assert doc.attributes == {**attrs, "urgent": "inline-wins"}
    assert doc.processing_issues == []


@pytest.mark.unit
@mock_aws
@pytest.mark.parametrize(
    "uri_template, body, reason_fragment",
    [
        (
            "s3://" + OTHER_BUCKET + "/in/doc.pdf" + da.SIDECAR_SUFFIX,
            b"{}",
            "input bucket",
        ),
        ("s3://" + BUCKET + "/in/doc.json", b"{}", "does not end in"),
        ("https://example.invalid/x" + da.SIDECAR_SUFFIX, None, "not an s3://"),
        (
            "s3://" + BUCKET + "/in/doc.pdf" + da.SIDECAR_SUFFIX,
            None,
            "could not be read",
        ),
        (
            "s3://" + BUCKET + "/in/doc.pdf" + da.SIDECAR_SUFFIX,
            b"[1, 2]",
            "not a JSON object",
        ),
        (
            "s3://" + BUCKET + "/in/doc.pdf" + da.SIDECAR_SUFFIX,
            b"{not json",
            "not valid",
        ),
        (
            "s3://" + BUCKET + "/in/doc.pdf" + da.SIDECAR_SUFFIX,
            json.dumps({"k": "x" * da.MAX_TOTAL_BYTES}).encode(),
            "larger than",
        ),
    ],
)
def test_a_rejected_sidecar_is_dropped_with_a_warning(
    uri_template, body, reason_fragment
):
    s3 = _s3()
    if body is not None:
        bucket, _, key = uri_template[len("s3://") :].partition("/")
        s3.put_object(Bucket=bucket, Key=key, Body=body)
    s3.put_object(
        Bucket=BUCKET,
        Key="in/doc.pdf",
        Body=b"%PDF",
        Metadata={da.SIDECAR_URI_METADATA_KEY: uri_template, "idp-attr-ok": "kept"},
    )
    doc = Document.from_s3_event(_event("in/doc.pdf"), "out")
    assert doc.attributes == {"ok": "kept"}
    (issue,) = doc.processing_issues
    assert issue.code == da.ISSUE_ATTRIBUTES_DROPPED
    assert issue.severity == "warning" and issue.stage == "ingest"
    assert issue.details["dropped_count"] == 1
    assert reason_fragment in issue.details["dropped"][0]["reason"]


@pytest.mark.unit
@mock_aws
def test_invalid_inline_attributes_are_dropped_and_the_document_still_builds():
    s3 = _s3()
    s3.put_object(
        Bucket=BUCKET,
        Key="in/doc.pdf",
        Body=b"%PDF",
        Metadata={
            "idp-attr-good": "yes",
            "idp-attr-": "empty name",
            "idp-attr-" + "a" * 70: "too long a name",
            "idp-attr-big": "x" * (da.MAX_STRING_BYTES + 1),
        },
    )
    doc = Document.from_s3_event(_event("in/doc.pdf"), "out")
    assert doc.attributes == {"good": "yes"}
    (issue,) = doc.processing_issues
    assert issue.details["dropped_count"] == 3
    # Keys and reasons only: no value reaches the issue.
    rendered = json.dumps(issue.to_dict())
    assert "too long a name" not in rendered and "x" * 100 not in rendered


@pytest.mark.unit
@mock_aws
def test_attribute_values_are_not_logged(caplog):
    s3 = _s3()
    s3.put_object(
        Bucket=BUCKET,
        Key="in/doc.pdf",
        Body=b"%PDF",
        Metadata={
            "idp-attr-account-id": "SECRET-ACCOUNT-9",
            "idp-attr-Bad": "SECRET-2",
        },
    )
    with caplog.at_level(logging.DEBUG, logger="idp_common"):
        Document.from_s3_event(_event("in/doc.pdf"), "out")
    # Our own log lines only: botocore's DEBUG wire log echoes response headers,
    # and Lambda runs it at INFO, where it is silent.
    ours = "\n".join(
        r.getMessage() for r in caplog.records if r.name.startswith("idp_common")
    )
    assert "SECRET-ACCOUNT-9" not in ours
    assert "SECRET-2" not in ours
    # The name is still visible, so a missing attribute is debuggable.
    assert "idp-attr-account-id" in ours


@pytest.mark.unit
@mock_aws
def test_read_attributes_false_skips_them():
    s3 = _s3()
    s3.put_object(
        Bucket=BUCKET, Key="in/doc.pdf", Body=b"%PDF", Metadata={"idp-attr-a": "1"}
    )
    doc = Document.from_s3_event(_event("in/doc.pdf"), "out", read_attributes=False)
    assert doc.attributes == {}


@pytest.mark.unit
def test_sidecar_keys_are_recognised():
    assert da.is_sidecar_key("a/b.pdf" + da.SIDECAR_SUFFIX)
    assert not da.is_sidecar_key("a/b.pdf")
    assert not da.is_sidecar_key("a/b.json")


# --------------------------------------------------------------------------- #
# encode_for_upload -> S3 -> intake reproduces the set exactly
# --------------------------------------------------------------------------- #
@pytest.mark.unit
@mock_aws
@pytest.mark.parametrize(
    "attrs, expect_sidecar",
    [
        ({"account_id": "ACME-0042", "region": "eu"}, False),
        ({"case-ref": "C-1"}, True),  # a hyphenated key cannot go inline
        ({"amount": 3}, True),  # non-strings cannot go inline
        ({"name": "Zoë"}, True),  # non-ASCII cannot go inline
        ({f"k{i:02d}": "x" * 100 for i in range(30)}, True),  # over S3's 2 KB
        # A header's surrounding whitespace is stripped in transit, and SigV4
        # signs it collapsed, so a padded value cannot go inline.
        ({"account_id": " ACME-0042 "}, True),
        ({"note": "trailing "}, True),
        ({"note": "two  spaces"}, True),
        ({"note": "one space"}, False),
    ],
)
def test_encoded_upload_round_trips_through_intake(attrs, expect_sidecar):
    s3 = _s3()
    key = "in/doc.pdf"
    metadata, body = da.encode_for_upload(attrs, {"config-version": "v1"})
    assert (body is not None) is expect_sidecar
    if body is not None:
        s3.put_object(Bucket=BUCKET, Key=key + da.SIDECAR_SUFFIX, Body=body)
        metadata[da.SIDECAR_URI_METADATA_KEY] = (
            f"s3://{BUCKET}/{key}{da.SIDECAR_SUFFIX}"
        )
    s3.put_object(Bucket=BUCKET, Key=key, Body=b"%PDF", Metadata=metadata)
    doc = Document.from_s3_event(_event(key), "out")
    assert doc.attributes == attrs
    assert doc.config_version == "v1"
    assert doc.processing_issues == []


@pytest.mark.unit
@mock_aws
def test_a_padded_value_round_trips_when_the_transport_trims_headers():
    """moto keeps a header's whitespace, so the test above would pass with a padded
    value inline. A real receiver strips it; this models that on the inline
    names, so the value survives only if it travelled in the sidecar."""
    s3 = _s3()
    key = "in/padded.pdf"
    attrs = {"account_id": "  ACME-0042 ", "region": "eu"}
    metadata, body = da.encode_for_upload(attrs, {"config-version": "v1"})
    metadata = {
        name: (" ".join(v.split()) if name.startswith(da.METADATA_PREFIX) else v)
        for name, v in metadata.items()
    }
    if body is not None:
        s3.put_object(Bucket=BUCKET, Key=key + da.SIDECAR_SUFFIX, Body=body)
        metadata[da.SIDECAR_URI_METADATA_KEY] = (
            f"s3://{BUCKET}/{key}{da.SIDECAR_SUFFIX}"
        )
    s3.put_object(Bucket=BUCKET, Key=key, Body=b"%PDF", Metadata=metadata)
    doc = Document.from_s3_event(_event(key), "out")
    assert doc.attributes == attrs


# --------------------------------------------------------------------------- #
# Tracking table
# --------------------------------------------------------------------------- #
@pytest.mark.unit
@mock_aws
def test_attributes_are_written_on_create_and_read_back():
    service = _service()
    attrs = {
        "account_id": "ACME-0042",
        "amount": 12.5,
        "count": 3,
        "flags": [True, "x"],
    }
    service.create_document(
        Document(
            id="a/x.pdf",
            input_key="a/x.pdf",
            status=Status.QUEUED,
            queued_time="2026-11-20T00:00:00+00:00",
            attributes=dict(attrs),
        )
    )
    assert "DocumentAttributes" in _raw_item("a/x.pdf")
    restored = service.get_document("a/x.pdf").attributes
    assert restored == attrs
    # Native types, not Decimal (which compares equal and serialises nowhere).
    assert type(restored["amount"]) is float and type(restored["count"]) is int
    assert type(restored["flags"][0]) is bool


@pytest.mark.unit
@mock_aws
def test_a_document_without_attributes_writes_no_attribute():
    service = _service()
    service.create_document(
        Document(
            id="a/y.pdf",
            input_key="a/y.pdf",
            status=Status.QUEUED,
            queued_time="2026-11-20T00:00:00+00:00",
        )
    )
    assert "DocumentAttributes" not in _raw_item("a/y.pdf")
    assert service.get_document("a/y.pdf").attributes == {}


def _schema_fields(type_name, field_name=None):
    """``{field: type}`` of a type in the UI API schema, or of one field's args.

    Parsed for syntax only: the file declares AWS scalars and directives that a
    full ``build_schema`` does not know, and only declarations are asserted here.
    """
    import pathlib

    from graphql import parse, print_ast

    schema = (
        pathlib.Path(__file__).resolve().parents[4]
        / "nested/api-resolvers/src/api/schema.graphql"
    )
    for definition in parse(schema.read_text()).definitions:
        name = getattr(definition, "name", None)
        if name is None or name.value != type_name:
            continue
        fields = definition.fields or []
        if field_name is None:
            return {f.name.value: print_ast(f.type) for f in fields}
        for f in fields:
            if f.name.value == field_name:
                return {a.name.value: print_ast(a.type) for a in f.arguments}
    return {}


@pytest.mark.unit
@mock_aws
def test_the_tracking_items_attribute_field_is_declared_in_the_schema():
    """#1851: typed clients read ``Document`` from ``schema.graphql``, so every
    key the tracking writer adds for attributes must be declared there. The keys
    are derived from the writer (a document with attributes against one without),
    not typed here, and the derived set must not be empty."""
    service = _service()
    for key, attrs in (("a/with.pdf", {"account_id": "A"}), ("a/without.pdf", {})):
        service.create_document(
            Document(
                id=key,
                input_key=key,
                status=Status.QUEUED,
                queued_time="2026-11-20T00:00:00+00:00",
                attributes=attrs,
            )
        )
    added = set(_raw_item("a/with.pdf")) - set(_raw_item("a/without.pdf"))
    assert added, "the writer stored no attribute-only key"

    declared = _schema_fields("Document")
    assert declared, "Document type not found in schema.graphql"
    for key in added:
        assert declared.get(key) == "AWSJSON", key


@pytest.mark.unit
def test_upload_document_declares_the_attributes_argument():
    # The dispatcher validates arguments against this schema (its generated
    # api_validation_spec.json), so an undeclared argument is refused there.
    assert _schema_fields("Mutation", "uploadDocument").get("attributes") == "AWSJSON"


@pytest.mark.unit
@mock_aws
def test_a_whole_document_update_keeps_the_stored_attributes():
    service = _service()
    doc = Document(
        id="a/z.pdf",
        input_key="a/z.pdf",
        status=Status.QUEUED,
        queued_time="2026-11-20T00:00:00+00:00",
        attributes={"account_id": "A"},
    )
    service.create_document(doc)
    # An update from a document object that carries no attributes (a payload
    # rebuilt by a later step) must not clear them.
    service.update_document(
        Document(id="a/z.pdf", input_key="a/z.pdf", status=Status.COMPLETED)
    )
    assert service.get_document("a/z.pdf").attributes == {"account_id": "A"}


@pytest.mark.unit
def test_the_drop_issue_carries_the_modules_code_and_bounds_what_it_names():
    from idp_common.models import attributes_dropped_issue

    dropped = [(f"k{i}", "reason") for i in range(da.MAX_DROPPED_NAMED + 5)]
    issue = attributes_dropped_issue(dropped)
    assert issue.code == da.ISSUE_ATTRIBUTES_DROPPED
    assert issue.details["dropped_count"] == da.MAX_DROPPED_NAMED + 5
    assert len(issue.details["dropped"]) == da.MAX_DROPPED_NAMED


@pytest.mark.unit
def test_document_attributes_does_not_import_models():
    """One direction only: models uses this module, never the reverse, so the
    two do not form an import cycle."""
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(da))
    imported = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    } | {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert not any(name.startswith("idp_common") for name in imported), imported


@pytest.mark.unit
@mock_aws
def test_a_deeply_nested_sidecar_is_dropped_and_costs_nothing_else():
    """A sidecar within the size bound can nest deeply enough to exhaust the JSON
    parser's stack. It must be dropped with a warning, and the document must keep
    its configuration pin and its valid inline attributes."""
    s3 = _s3()
    depth = da.MAX_TOTAL_BYTES // 2 - 8
    s3.put_object(
        Bucket=BUCKET,
        Key="in/doc.pdf" + da.SIDECAR_SUFFIX,
        Body=b'{"a":' + b"[" * depth + b"]" * depth + b"}",
    )
    s3.put_object(
        Bucket=BUCKET,
        Key="in/doc.pdf",
        Body=b"%PDF",
        Metadata={
            "config-version": "v1",
            da.SIDECAR_URI_METADATA_KEY: f"s3://{BUCKET}/in/doc.pdf"
            + da.SIDECAR_SUFFIX,
            "idp-attr-ok": "kept",
        },
    )
    doc = Document.from_s3_event(_event("in/doc.pdf"), "out")
    assert doc.config_version == "v1"
    assert doc.attributes == {"ok": "kept"}
    (issue,) = doc.processing_issues
    assert issue.code == da.ISSUE_ATTRIBUTES_DROPPED


@pytest.mark.unit
def test_an_unexpected_failure_reading_attributes_is_reported_not_raised():
    class Exploding(dict):
        def get(self, *args, **kwargs):
            raise RuntimeError("boom")

    intake = da.read_object_attributes(
        Exploding(), BUCKET, s3_client=None, document_key="k"
    )
    assert intake.attributes == {}
    assert intake.dropped and "RuntimeError" in intake.dropped[0][1]


@pytest.mark.unit
@mock_aws
def test_the_float_bounds_are_inside_what_the_tracking_table_stores():
    """The extreme accepted magnitudes really are writable AND readable back, so
    the bound is not looser than the tracking table and its readers allow."""
    service = _service()
    attrs = {"big": da.MAX_FLOAT_MAGNITUDE, "small": da.MIN_FLOAT_MAGNITUDE}
    assert da.validate_attributes(attrs) == attrs
    service.create_document(
        Document(
            id="a/f.pdf",
            input_key="a/f.pdf",
            status=Status.QUEUED,
            queued_time="2026-11-20T00:00:00+00:00",
            attributes=attrs,
        )
    )
    assert service.get_document("a/f.pdf").attributes == attrs


@pytest.mark.unit
@mock_aws
def test_a_lone_surrogate_in_a_sidecar_drops_that_value_only():
    s3 = _s3()
    s3.put_object(
        Bucket=BUCKET,
        Key="in/doc.pdf" + da.SIDECAR_SUFFIX,
        Body=b'{"bad": "\\ud800", "good": "y"}',
    )
    s3.put_object(
        Bucket=BUCKET,
        Key="in/doc.pdf",
        Body=b"%PDF",
        Metadata={
            "config-version": "v1",
            da.SIDECAR_URI_METADATA_KEY: f"s3://{BUCKET}/in/doc.pdf"
            + da.SIDECAR_SUFFIX,
        },
    )
    doc = Document.from_s3_event(_event("in/doc.pdf"), "out")
    assert doc.config_version == "v1"
    assert doc.attributes == {"good": "y"}
    (issue,) = doc.processing_issues
    assert issue.details["dropped"][0]["key"] == "bad"


@pytest.mark.unit
@mock_aws
def test_two_inline_names_for_one_key_are_both_dropped():
    s3 = _s3()
    s3.put_object(
        Bucket=BUCKET,
        Key="in/doc.pdf",
        Body=b"%PDF",
        Metadata={
            "idp-attr-case-ref": "A",
            "idp-attr-case_ref": "B",
            "idp-attr-x": "1",
        },
    )
    doc = Document.from_s3_event(_event("in/doc.pdf"), "out")
    assert doc.attributes == {"x": "1"}
    (issue,) = doc.processing_issues
    assert issue.details["dropped"][0]["key"] == "case_ref"


@pytest.mark.unit
@mock_aws
def test_the_drop_warning_log_names_keys_never_values(caplog):
    s3 = _s3()
    s3.put_object(
        Bucket=BUCKET,
        Key="in/doc.pdf",
        Body=b"%PDF",
        Metadata={
            "idp-attr-big": "SECRET-VALUE-" + "x" * da.MAX_STRING_BYTES,
            "idp-attr-kept": "SECRET-ACCEPTED",
        },
    )
    with caplog.at_level(logging.DEBUG, logger="idp_common"):
        Document.from_s3_event(_event("in/doc.pdf"), "out")
    ours = [r.getMessage() for r in caplog.records if r.name.startswith("idp_common")]
    assert any("big" in m for m in ours)
    assert not any("SECRET-VALUE" in m for m in ours)
    assert not any("SECRET-ACCEPTED" in m for m in ours)


class _RecordingS3:
    """Records the sidecar read, to pin that it is bounded at the request AND at
    the read, so neither a missing Range nor an unbounded read() goes unseen."""

    def __init__(self, body):
        self.body, self.calls, self.read_sizes = body, [], []

    def get_object(self, **kwargs):
        self.calls.append(kwargs)
        outer = self

        class _Body:
            def read(self, size=-1):
                outer.read_sizes.append(size)
                return outer.body if size < 0 else outer.body[:size]

        return {"Body": _Body()}


@pytest.mark.unit
def test_the_sidecar_read_is_bounded_at_the_request_and_the_read():
    client = _RecordingS3(b'{"a": "b"}')
    intake = da.read_object_attributes(
        {da.SIDECAR_URI_METADATA_KEY: f"s3://{BUCKET}/k" + da.SIDECAR_SUFFIX},
        BUCKET,
        client,
        document_key="k",
    )
    assert intake.attributes == {"a": "b"}
    (call,) = client.calls
    assert call["Range"] == f"bytes=0-{da.MAX_TOTAL_BYTES}"
    assert client.read_sizes == [da.MAX_TOTAL_BYTES + 1]


@pytest.mark.unit
def test_the_total_bound_is_measured_in_utf8_bytes_not_escaped_json():
    """25 values of 1024 UTF-8 bytes each fit the 32 KB total; escaped as
    \\uXXXX they would measure about three times as much and be dropped."""
    attrs = {f"k{i:02d}": "é" * 512 for i in range(25)}
    assert da.sanitize_attributes(attrs).attributes == attrs


@pytest.mark.unit
@mock_aws
@pytest.mark.parametrize("value", ["line\nbreak", "tab\there", "bell\x07"])
def test_a_non_printable_string_travels_by_sidecar_and_arrives_intact(value):
    s3 = _s3()
    metadata, body = da.encode_for_upload({"note": value})
    assert body is not None
    s3.put_object(Bucket=BUCKET, Key="in/d.pdf" + da.SIDECAR_SUFFIX, Body=body)
    metadata[da.SIDECAR_URI_METADATA_KEY] = (
        f"s3://{BUCKET}/in/d.pdf" + da.SIDECAR_SUFFIX
    )
    s3.put_object(Bucket=BUCKET, Key="in/d.pdf", Body=b"%PDF", Metadata=metadata)
    assert Document.from_s3_event(_event("in/d.pdf"), "out").attributes == {
        "note": value
    }


@pytest.mark.unit
@mock_aws
@pytest.mark.parametrize(
    "body",
    [
        b'{"\\ud800": "x", "ok": "y"}',
        b'{"\\udfffbad": "x", "ok": "y"}',
        b'{"ok": "y", "Key\\ud83d": ["\\ud800"]}',
    ],
)
def test_a_lone_surrogate_in_a_sidecar_key_is_dropped_not_raised(body):
    """The key fails the rule; quoting it in the drop warning must not raise, or
    the document is never queued."""
    s3 = _s3()
    s3.put_object(Bucket=BUCKET, Key="in/doc.pdf" + da.SIDECAR_SUFFIX, Body=body)
    s3.put_object(
        Bucket=BUCKET,
        Key="in/doc.pdf",
        Body=b"%PDF",
        Metadata={
            "config-version": "v7",
            da.SIDECAR_URI_METADATA_KEY: f"s3://{BUCKET}/in/doc.pdf"
            + da.SIDECAR_SUFFIX,
        },
    )
    doc = Document.from_s3_event(_event("in/doc.pdf"), "out")
    assert doc.config_version == "v7"
    assert doc.attributes == {"ok": "y"}
    (issue,) = doc.processing_issues
    json.dumps(issue.to_dict()).encode("utf-8")  # storable and renderable


@pytest.mark.unit
@mock_aws
def test_the_configuration_pin_survives_an_attribute_read_that_raises(monkeypatch):
    """Second layer behind the catch-all: attributes are read after the control
    keys, so even an exception escaping them cannot cost the pin."""
    s3 = _s3()
    s3.put_object(
        Bucket=BUCKET, Key="in/doc.pdf", Body=b"%PDF", Metadata={"config-version": "v7"}
    )

    def boom(*args, **kwargs):
        raise RuntimeError("escaped")

    monkeypatch.setattr(da, "read_object_attributes", boom)
    doc = Document.from_s3_event(_event("in/doc.pdf"), "out")
    assert doc.config_version == "v7"
    assert doc.attributes == {}


@pytest.mark.unit
@pytest.mark.parametrize(
    "sidecar_key",
    [
        "other/doc.pdf" + da.SIDECAR_SUFFIX,  # another prefix
        "in/other.pdf" + da.SIDECAR_SUFFIX,  # another document beside it
        "in/doc" + da.SIDECAR_SUFFIX,  # a near miss on the name
        "in/doc.pdf/x" + da.SIDECAR_SUFFIX,  # below the document's key
    ],
)
def test_a_sidecar_that_is_not_the_documents_own_is_never_read(sidecar_key):
    """Intake reads the sidecar with the stack's role, so it must accept only the
    one key beside the document; any other key is refused before any read."""
    client = _RecordingS3(b'{"account_id": "someone-else"}')
    intake = da.read_object_attributes(
        {da.SIDECAR_URI_METADATA_KEY: f"s3://{BUCKET}/{sidecar_key}"},
        BUCKET,
        client,
        document_key="in/doc.pdf",
    )
    assert intake.attributes == {}
    assert client.calls == []
    ((what, reason),) = intake.dropped
    assert what == "(sidecar)"
    assert "not the document's key" in reason


@pytest.mark.unit
def test_the_documents_own_sidecar_is_read():
    client = _RecordingS3(b'{"account_id": "mine"}')
    intake = da.read_object_attributes(
        {da.SIDECAR_URI_METADATA_KEY: f"s3://{BUCKET}/in/doc.pdf" + da.SIDECAR_SUFFIX},
        BUCKET,
        client,
        document_key="in/doc.pdf",
    )
    assert intake.attributes == {"account_id": "mine"}
    assert da.sidecar_key_for("in/doc.pdf") == "in/doc.pdf" + da.SIDECAR_SUFFIX


_OWN_SIDECAR_URI = f"s3://{BUCKET}/in/doc.pdf" + da.SIDECAR_SUFFIX
_SIGNED_BODY = b'{"account_id": "mine"}'


def _read_signed(body, digest):
    metadata = {da.SIDECAR_URI_METADATA_KEY: _OWN_SIDECAR_URI}
    if digest is not None:
        metadata[da.SIDECAR_SHA256_METADATA_KEY] = digest
    return da.read_object_attributes(
        metadata, BUCKET, _RecordingS3(body), document_key="in/doc.pdf"
    )


@pytest.mark.unit
def test_a_sidecar_that_no_longer_matches_its_upload_is_dropped():
    """The upload was signed with one sidecar's hash and the object at that key
    now holds another (a later mint for the same key wrote it): the sidecar is
    dropped, with one drop entry, rather than taken as this upload's."""
    intake = _read_signed(
        b'{"account_id": "someone-else"}', da.sidecar_sha256(_SIGNED_BODY)
    )
    assert intake.attributes == {}
    ((what, reason),) = intake.dropped
    assert what == "(sidecar)"
    assert "does not match" in reason


@pytest.mark.unit
@pytest.mark.parametrize(
    "digest",
    [
        hashlib.sha256(_SIGNED_BODY).hexdigest(),
        hashlib.sha256(_SIGNED_BODY).hexdigest().upper(),
    ],
    ids=["lower", "upper"],
)
def test_a_sidecar_matching_its_upload_is_read(digest):
    intake = _read_signed(_SIGNED_BODY, digest)
    assert intake.attributes == {"account_id": "mine"}
    assert intake.dropped == []


@pytest.mark.unit
def test_a_sidecar_with_no_signed_hash_is_read_as_before():
    """The SDK and the PII anonymizer write sidecars without the hash."""
    intake = _read_signed(_SIGNED_BODY, None)
    assert intake.attributes == {"account_id": "mine"}
    assert intake.dropped == []
