"""Offline tests for the Amazon S3 Vectors mappings (``idp_tf.aws_mappers_s3vectors``),
which carry section vector search's bucket and index (#2176)."""

from __future__ import annotations

import re
from typing import Any

import pytest
from idp_tf import mapper_registry
from idp_tf.awscc_schema import AwsccSchema
from idp_tf.translate import TranslationError, Translator

KEY_ARN = "arn:aws:kms:us-east-1:111122223333:key/abc"


@pytest.fixture(scope="module")
def vendored() -> AwsccSchema:
    from idp_tf.cli import VENDORED_SCHEMA

    return AwsccSchema(VENDORED_SCHEMA)


def main_tf(resources: dict[str, Any], schema: AwsccSchema) -> str:
    return Translator({"Resources": resources}, schema, mode="aws").render()["main.tf"]


def block(text: str, header: str) -> str:
    start = text.index(header)
    return text[start : text.index("\n}\n", start) + 2]


def norm(text: str) -> str:
    return re.sub(r"[ \t]+", " ", text)


BUCKET = {
    "Type": "AWS::S3Vectors::VectorBucket",
    "Properties": {
        "EncryptionConfiguration": {"SseType": "aws:kms", "KmsKeyArn": KEY_ARN}
    },
}
INDEX = {
    "Type": "AWS::S3Vectors::Index",
    "Properties": {
        "VectorBucketArn": {"Fn::GetAtt": ["Bucket", "VectorBucketArn"]},
        "IndexName": "sections",
        "DataType": "float32",
        "Dimension": 1024,
        "DistanceMetric": "cosine",
        "MetadataConfiguration": {
            "NonFilterableMetadataKeys": ["document_id", "page_ids"]
        },
        "Tags": [{"Key": "idp:embedding", "Value": "cohere.embed-v4:0@1024"}],
    },
}


def test_the_bucket_gets_a_lower_case_generated_name_and_its_key(vendored):
    tf = norm(
        block(
            main_tf({"Bucket": BUCKET}, vendored),
            'resource "aws_s3vectors_vector_bucket" "bucket"',
        )
    )
    assert (
        'vector_bucket_name = lower("${substr("${var.stack_name}-Bucket", 0, 54)}-'
        in tf
    )
    assert (
        f'encryption_configuration = [{{ sse_type = "aws:kms", kms_key_arn = "{KEY_ARN}" }}]'
        in tf
    )


def test_the_index_names_its_bucket_by_name(vendored):
    tf = norm(
        block(
            main_tf({"Bucket": BUCKET, "Index": INDEX}, vendored),
            'resource "aws_s3vectors_index" "index"',
        )
    )
    assert (
        "vector_bucket_name = aws_s3vectors_vector_bucket.bucket.vector_bucket_name"
        in tf
    )
    assert 'index_name = "sections"' in tf and "dimension = 1024" in tf
    assert 'distance_metric = "cosine"' in tf and 'data_type = "float32"' in tf
    assert (
        'metadata_configuration {\n non_filterable_metadata_keys = ["document_id", "page_ids"]\n }'
        in tf
    )
    assert '"idp:embedding" = "cohere.embed-v4:0@1024"' in tf


def test_refs_and_getatts_are_the_arns(vendored):
    tr = Translator(
        {"Resources": {"Bucket": BUCKET, "Index": INDEX}}, vendored, mode="aws"
    )
    tr.render()
    assert tr.ref("Index") == "aws_s3vectors_index.index.index_arn"
    assert tr.getatt("Index", "IndexArn") == "aws_s3vectors_index.index.index_arn"
    assert tr.ref("Bucket") == "aws_s3vectors_vector_bucket.bucket.vector_bucket_arn"


def test_an_index_naming_a_bucket_outside_the_template_is_refused(vendored):
    index = {
        **INDEX,
        "Properties": {
            **INDEX["Properties"],
            "VectorBucketArn": "arn:aws:s3vectors:us-east-1:111122223333:bucket/x",
        },
    }
    with pytest.raises(TranslationError, match="VectorBucketArn"):
        main_tf({"Index": index}, vendored)


def test_an_unnamed_index_is_refused(vendored):
    props = {k: v for k, v in INDEX["Properties"].items() if k != "IndexName"}
    with pytest.raises(TranslationError, match="IndexName"):
        main_tf({"Bucket": BUCKET, "Index": {**INDEX, "Properties": props}}, vendored)


def test_neither_type_was_ever_awscc_so_nothing_is_adopted(vendored):
    tr = Translator(
        {"Resources": {"Bucket": BUCKET, "Index": INDEX}}, vendored, mode="aws"
    )
    tr.render()
    assert not mapper_registry.needs_adoption(tr, tr.plans["Bucket"])
    assert not mapper_registry.needs_adoption(tr, tr.plans["Index"])


def test_both_types_are_stateful_so_the_plan_guard_refuses_a_replacement(vendored):
    """Replacing either loses every stored vector, so `idp-cli deploy --terraform`
    must see both in statefulAddresses and refuse a plan that destroys them."""
    from idp_tf import safety

    tr = Translator(
        {"Resources": {"Bucket": BUCKET, "Index": INDEX}}, vendored, mode="aws"
    )
    tr.render()
    assert safety.stateful_reason(tr, "Bucket") and safety.stateful_reason(tr, "Index")
    addresses = safety.stateful_addresses(tr)
    assert "aws_s3vectors_vector_bucket.bucket" in addresses
    assert "aws_s3vectors_index.index" in addresses
