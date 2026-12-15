# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The review-time provider actions: reveal and edit protection, with their audit."""

from __future__ import annotations

import json
import time

import boto3
import pytest
from moto import mock_aws
from pii_tokenize import review
from pii_tokenize.vault import DynamoVaultStore, TokenVault

pytestmark = pytest.mark.unit

DOC = "batch/letter.pdf"
CALLER = {"sub": "sub-1", "username": "alice"}


@pytest.fixture
def aws():
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="restricted")
        ddb = boto3.resource("dynamodb", region_name="us-east-1")

        def table(name, sort):
            return ddb.create_table(
                TableName=name,
                KeySchema=[
                    {"AttributeName": "documentId", "KeyType": "HASH"},
                    {"AttributeName": sort, "KeyType": "RANGE"},
                ],
                AttributeDefinitions=[
                    {"AttributeName": "documentId", "AttributeType": "S"},
                    {"AttributeName": sort, "AttributeType": "S"},
                ],
                BillingMode="PAY_PER_REQUEST",
            )

        yield s3, table("vault", "sk"), table("audit", "at")


def _seed(vault_table, expires_in=3600):
    vault = TokenVault(DOC)
    vault.token_for("Jane Smith", "NAME", "1")
    vault.token_for("JANE SMITH", "NAME", "3")
    DynamoVaultStore(vault_table).save(vault, int(time.time()) + expires_in)


def _reveal(aws, content, page_ids=("1",), now=None):
    s3, vault, audit = aws
    return review.reveal(
        {
            "documentId": DOC,
            "content": content,
            "pageIds": list(page_ids),
            "caller": CALLER,
        },
        s3=s3,
        vault_table=vault,
        audit_table=audit,
        restricted_bucket="restricted",
        now=now,
    )


def test_reveal_restores_values_and_signs_the_original_images(aws):
    s3, vault, audit = aws
    _seed(vault)
    s3.put_object(
        Bucket="restricted", Key=f"originals/{DOC}/pages/1/image.jpg", Body=b"jpg"
    )
    content = {
        "inference_result": {"name": "[PII_NAME_0001]"},
        "explainability_info": [{"name": {"geometry": [{"page": 3}]}}],
    }
    out = _reveal(aws, content, page_ids=("1", "2"))
    assert out["status"] == "ok"
    assert out["content"]["inference_result"] == {"name": "JANE SMITH"}, (
        "the page-3 spelling"
    )
    assert out["detokenization"]["status"] == "complete"
    assert set(out["pageImages"]) == {"1"}, "page 2 has no original, so no URL"
    assert f"originals/{DOC}/pages/1/image.jpg" in out["pageImages"]["1"]
    assert "Expires" in out["pageImages"]["1"]
    (record,) = audit.scan()["Items"]
    assert record["action"] == "reveal" and record["callerSub"] == "sub-1"
    assert record["tokens"] == 1 and record["pages"] == 2
    assert "Jane" not in json.dumps(record, default=str) and "JANE" not in json.dumps(
        record, default=str
    )


def test_an_expired_vault_shows_the_warning_and_no_values(aws):
    _, vault, audit = aws
    _seed(vault, expires_in=-60)
    out = _reveal(aws, {"inference_result": {"name": "[PII_NAME_0001]"}})
    assert out["status"] == "expired"
    assert out["content"] == {"inference_result": {"name": "[PII_NAME_0001]"}}
    assert out["pageImages"] == {}
    assert audit.scan()["Items"][0]["expired"] == 1


def test_a_document_with_no_vault_is_unavailable_not_expired(aws):
    _, _vault, audit = aws
    out = _reveal(aws, {"inference_result": {"name": "[PII_NAME_0001]"}})
    assert out["status"] == "unavailable"
    (record,) = audit.scan()["Items"]
    assert record["unavailable"] == 1 and record["expired"] == 0


def test_a_document_with_no_vault_and_no_tokens_is_simply_shown(aws):
    out = _reveal(aws, {"inference_result": {"total": "42"}})
    assert out["status"] == "ok"


def test_edits_reuse_known_tokens_and_mint_typed_new_ones(aws):
    _, vault, audit = aws
    _seed(vault)
    out = review.protect_edits(
        {
            "documentId": DOC,
            "edits": [
                {"value": "jane  smith", "previous": "[PII_NAME_0001]"},
                {"value": "Janet Smith", "previous": "[PII_NAME_0001]"},
                {"value": "B-77", "previous": ""},
            ],
            "caller": CALLER,
        },
        vault_table=vault,
        audit_table=audit,
        retention_days=30,
    )
    assert out["tokens"] == ["[PII_NAME_0001]", "[PII_NAME_0002]", "[PII_PII_0001]"]
    stored = DynamoVaultStore(vault).load(DOC)
    assert stored.record("[PII_NAME_0002]").first_spelling == "Janet Smith"
    (record,) = audit.scan()["Items"]
    assert (
        record["action"] == "tokenize"
        and record["minted"] == 2
        and record["edits"] == 3
    )


def test_an_edit_does_not_extend_the_vaults_retention(aws):
    _, vault, audit = aws
    _seed(vault, expires_in=600)
    before = int(
        vault.get_item(Key={"documentId": DOC, "sk": "META"})["Item"]["expiresAt"]
    )
    review.protect_edits(
        {
            "documentId": DOC,
            "edits": [{"value": "Brand New Name", "previous": "[PII_NAME_0001]"}],
            "caller": CALLER,
        },
        vault_table=vault,
        audit_table=audit,
        retention_days=30,
    )
    items = vault.scan()["Items"]
    assert {
        int(i["expiresAt"]) for i in items if i["sk"] in ("META",) or "0002" in i["sk"]
    } == {before}


def test_edits_after_retention_are_refused_not_stored_expired(aws):
    _, vault, audit = aws
    _seed(vault, expires_in=-60)
    before = len(vault.scan()["Items"])
    out = review.protect_edits(
        {
            "documentId": DOC,
            "edits": [{"value": "Janet Smith", "previous": "[PII_NAME_0001]"}],
            "caller": CALLER,
        },
        vault_table=vault,
        audit_table=audit,
        retention_days=30,
    )
    assert out == {"status": "expired"}
    assert len(vault.scan()["Items"]) == before, "no token minted"
    (record,) = audit.scan()["Items"]
    assert record["action"] == "tokenize" and record["expired"] == 1


def test_a_punctuation_only_edit_is_written_as_typed(aws):
    _, vault, audit = aws
    _seed(vault)
    out = review.protect_edits(
        {
            "documentId": DOC,
            "edits": [
                {"value": "-", "previous": "[PII_NAME_0001]"},
                {"value": "  ", "previous": "[PII_NAME_0001]"},
            ],
            "caller": CALLER,
        },
        vault_table=vault,
        audit_table=audit,
        retention_days=30,
    )
    assert out == {"status": "ok", "tokens": ["-", "  "]}


def test_a_case_only_correction_keeps_the_token_and_is_restored(aws):
    _, vault, audit = aws
    _seed(vault)
    out = review.protect_edits(
        {
            "documentId": DOC,
            "edits": [{"value": "Jane SMITH", "previous": "[PII_NAME_0001]"}],
            "caller": CALLER,
        },
        vault_table=vault,
        audit_table=audit,
        retention_days=30,
    )
    assert out["tokens"] == ["[PII_NAME_0001]"]
    stored = DynamoVaultStore(vault).load(DOC)
    assert stored.record("[PII_NAME_0001]").spelling_for_page("3") == "Jane SMITH"
    (record,) = audit.scan()["Items"]
    assert record["respelled"] == 1 and record["minted"] == 0


def test_a_page_id_outside_this_document_is_never_signed(aws):
    s3, vault, _ = aws
    _seed(vault)
    s3.put_object(
        Bucket="restricted", Key=f"originals/{DOC}/pages/1/image.jpg", Body=b"j"
    )
    # S3 keys are literal, so this object exists at exactly the key a crafted page
    # id would build; only the identifier check keeps it out of the answer.
    crafted = f"originals/{DOC}/pages/../../other.pdf/pages/1/image.jpg"
    s3.put_object(Bucket="restricted", Key=crafted, Body=b"j")
    out = _reveal(
        aws,
        {"inference_result": {"name": "[PII_NAME_0001]"}},
        page_ids=("1", "../../other.pdf/pages/1"),
    )
    assert set(out["pageImages"]) == {"1"}
