# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The hook points end to end over moto S3 and DynamoDB, with a fake Comprehend."""

from __future__ import annotations

import gzip
import io
import json
from typing import Any, Dict

import boto3
import pytest
from conftest import FakeComprehend, make_page
from moto import mock_aws
from pii_tokenize.service import (
    Buckets,
    Clients,
    RefusedConfiguration,
    check_configuration,
    restored_result_key,
    run_post_ocr,
    run_postprocessing,
    run_preprocessing,
)
from pii_tokenize.settings import SettingsError, parse_settings
from pii_tokenize.vault import TOKEN_RE
from PIL import Image

pytestmark = pytest.mark.unit

WORKING, OUTPUT, RESTRICTED = "working", "output", "restricted"
DOC = "inbox/letter.pdf"


def _jpeg(color=(255, 255, 255), size=(200, 100)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, format="JPEG")
    return out.getvalue()


@pytest.fixture
def aws():
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        for bucket in (WORKING, OUTPUT, RESTRICTED):
            s3.create_bucket(Bucket=bucket)
        # The host's Output bucket is versioned.
        s3.put_bucket_versioning(
            Bucket=OUTPUT, VersioningConfiguration={"Status": "Enabled"}
        )
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        vault = ddb.create_table(
            TableName="vault",
            KeySchema=[
                {"AttributeName": "documentId", "KeyType": "HASH"},
                {"AttributeName": "sk", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "documentId", "AttributeType": "S"},
                {"AttributeName": "sk", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        config = ddb.create_table(
            TableName="config",
            KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "Configuration", "AttributeType": "S"}
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield s3, vault, config


def _put(s3, key: str, value: Any) -> str:
    s3.put_object(Bucket=OUTPUT, Key=key, Body=json.dumps(value).encode())
    return f"s3://{OUTPUT}/{key}"


def _seed_document(s3, pages: Dict[str, list]) -> Dict[str, Any]:
    doc_pages = {}
    for pid, lines in pages.items():
        art = make_page(lines)
        base = f"{DOC}/pages/{pid}"
        s3.put_object(
            Bucket=OUTPUT,
            Key=f"{base}/image.jpg",
            Body=_jpeg(),
            ContentType="image/jpeg",
        )
        doc_pages[pid] = {
            "page_id": pid,
            "image_uri": f"s3://{OUTPUT}/{base}/image.jpg",
            "raw_text_uri": _put(s3, f"{base}/rawText.json", art["raw_text"]),
            "text_confidence_uri": _put(
                s3, f"{base}/textConfidence.json", art["text_confidence"]
            ),
            "ocr_page_data_uri": _put(s3, f"{base}/pageData.json", art["page_data"]),
            "parsed_text_uri": _put(s3, f"{base}/result.json", art["parsed_text"]),
        }
    document = {
        "id": DOC,
        "input_key": DOC,
        "config_version": "pii-tok",
        "pages": doc_pages,
        "sections": [],
    }
    s3.put_object(
        Bucket=WORKING, Key="compressed/doc.json", Body=json.dumps(document).encode()
    )
    return {"compressed": True, "s3_uri": f"s3://{WORKING}/compressed/doc.json"}


def _read(s3, uri: str):
    bucket, key = uri[5:].split("/", 1)
    return s3.get_object(Bucket=bucket, Key=key)


def _clients(s3, vault, config=None, entities=()):
    return Clients(
        s3=s3,
        vault_table=vault,
        comprehend=FakeComprehend(entities),
        config_table=config,
    )


BUCKETS = Buckets(working=WORKING, output=OUTPUT, restricted=RESTRICTED)


def test_post_ocr_tokenizes_every_artifact_and_replaces_the_image(aws):
    s3, vault, _ = aws
    ref = _seed_document(
        s3, {"1": ["Dear Alex Jones,", "SSN 123-45-6789"], "2": ["ALEX JONES signed"]}
    )
    clients = _clients(s3, vault, entities=[("Alex Jones", "NAME")])
    out = run_post_ocr({"document": ref, "argsMap": {}}, clients, BUCKETS)

    assert out["pages"] == 2 and out["distinctValues"] == 2
    for pid in ("1", "2"):
        base = f"s3://{OUTPUT}/{DOC}/pages/{pid}"
        for name in (
            "rawText.json",
            "textConfidence.json",
            "pageData.json",
            "result.json",
        ):
            text = _read(s3, f"{base}/{name}")["Body"].read().decode()
            assert (
                "Alex" not in text and "ALEX" not in text and "123-45-6789" not in text
            )
            assert TOKEN_RE.search(text), f"{name} on page {pid} holds no token"
        image = _read(s3, f"{base}/image.jpg")
        assert image["Metadata"]["pii-tokenized"] == "true"
        assert image["Metadata"]["pii-image-mode"] == "text_only"
        original = s3.get_object(
            Bucket=RESTRICTED, Key=f"originals/{DOC}/pages/{pid}/image.jpg"
        )
        assert original["Body"].read() == _jpeg()
    items = vault.scan()["Items"]
    assert all(int(i["expiresAt"]) > 0 for i in items)
    assert {i["sk"].split("#")[0] for i in items} == {"TOKEN", "META"}


def test_a_second_run_keeps_tokens_and_the_original_image(aws):
    s3, vault, _ = aws
    ref = _seed_document(s3, {"1": ["Dear Alex Jones,"]})
    clients = _clients(s3, vault, entities=[("Alex Jones", "NAME")])
    run_post_ocr({"document": ref, "argsMap": {}}, clients, BUCKETS)
    first = _read(s3, f"s3://{OUTPUT}/{DOC}/pages/1/result.json")["Body"].read()
    # Reprocessing re-runs OCR, which writes the original artifacts again.
    _seed_document(s3, {"1": ["Dear Alex Jones,"]})
    s3.put_object(  # but the image is already the protected one on this path
        Bucket=OUTPUT,
        Key=f"{DOC}/pages/1/image.jpg",
        Body=_jpeg((235, 235, 235)),
        Metadata={"pii-tokenized": "true"},
    )
    run_post_ocr({"document": ref, "argsMap": {}}, clients, BUCKETS)
    assert _read(s3, f"s3://{OUTPUT}/{DOC}/pages/1/result.json")["Body"].read() == first
    original = s3.get_object(
        Bucket=RESTRICTED, Key=f"originals/{DOC}/pages/1/image.jpg"
    )
    assert original["Body"].read() == _jpeg(), (
        "the stored original must not be replaced"
    )


def test_the_vault_is_saved_before_any_page_is_rewritten(aws, monkeypatch):
    s3, vault, _ = aws
    ref = _seed_document(s3, {"1": ["Dear Alex Jones,"]})
    clients = _clients(s3, vault, entities=[("Alex Jones", "NAME")])
    import pii_tokenize.service as service

    def fail(**kwargs):
        raise RuntimeError("page rewrite failed")

    monkeypatch.setattr(service, "tokenize_page", fail)
    with pytest.raises(RuntimeError, match="page rewrite failed"):
        run_post_ocr({"document": ref, "argsMap": {}}, clients, BUCKETS)
    assert any(
        str(item.get("sk", "")).startswith("TOKEN#") for item in vault.scan()["Items"]
    ), "a minted token must be restorable even when the rewrite fails"


def test_a_rerun_after_the_original_expired_reprotects_the_current_image(aws):
    s3, vault, _ = aws
    ref = _seed_document(s3, {"1": ["Dear Alex Jones,"]})
    clients = _clients(s3, vault, entities=[("Alex Jones", "NAME")])
    s3.put_object(
        Bucket=OUTPUT,
        Key=f"{DOC}/pages/1/image.jpg",
        Body=_jpeg((235, 235, 235)),
        Metadata={"pii-tokenized": "true"},
    )
    run_post_ocr({"document": ref, "argsMap": {}}, clients, BUCKETS)
    image = s3.get_object(Bucket=OUTPUT, Key=f"{DOC}/pages/1/image.jpg")
    assert image["Metadata"]["pii-tokenized"] == "true"
    listed = s3.list_objects_v2(Bucket=RESTRICTED, Prefix=f"originals/{DOC}/")
    assert listed.get("KeyCount", 0) == 0, "a protected image is not an original"


def _token_drawn(data: bytes, box) -> bool:
    """Whether a normalised box of a page image is whited out with text drawn in it."""
    with Image.open(io.BytesIO(data)) as image:
        grey = image.convert("L")
        w, h = grey.size
        crop = grey.crop(
            (int(box[0] * w), int(box[1] * h), int(box[2] * w), int(box[3] * h))
        )
        pixels = list(crop.tobytes())  # mode L: one byte per pixel
    light = sum(p > 200 for p in pixels)
    dark = sum(p < 100 for p in pixels)
    return light > len(pixels) // 2 and dark > 0


def test_masked_mode_draws_the_token_over_the_tokenized_words(aws):
    s3, vault, _ = aws
    seeded = _jpeg(size=(1000, 500), color=(40, 40, 40))
    ref = _seed_document(s3, {"1": ["Alex Jones"]})
    s3.put_object(Bucket=OUTPUT, Key=f"{DOC}/pages/1/image.jpg", Body=seeded)
    clients = _clients(s3, vault, entities=[("Alex Jones", "NAME")])
    out = run_post_ocr(
        {"document": ref, "argsMap": {"image_mode": "masked"}}, clients, BUCKETS
    )
    data = _read(s3, f"s3://{OUTPUT}/{DOC}/pages/1/image.jpg")["Body"].read()
    # The two words' boxes span Left 0 to 0.09, Top 0 to 0.02.
    assert _token_drawn(data, (0.0, 0.0, 0.09, 0.02))
    with Image.open(io.BytesIO(data)) as image:
        kept = image.convert("L").getpixel((800, 400))
        assert isinstance(kept, int) and kept < 100, "the rest is kept"
    assert "updatedDocument" not in out, "masked mode needs no review image"
    assert not s3.list_objects_v2(
        Bucket=OUTPUT, Prefix=f"{DOC}/pages/1/review-image.jpg"
    ).get("KeyCount")


def test_text_only_mode_shows_reviewers_the_tokenized_page(aws):
    s3, vault, _ = aws
    ref = _seed_document(s3, {"1": ["Alex Jones"]})
    s3.put_object(
        Bucket=OUTPUT,
        Key=f"{DOC}/pages/1/image.jpg",
        Body=_jpeg(size=(1000, 500), color=(40, 40, 40)),
    )
    clients = _clients(s3, vault, entities=[("Alex Jones", "NAME")])
    out = run_post_ocr({"document": ref, "argsMap": {}}, clients, BUCKETS)

    model_image = _read(s3, f"s3://{OUTPUT}/{DOC}/pages/1/image.jpg")["Body"].read()
    with Image.open(io.BytesIO(model_image)) as image:
        assert len(set(image.convert("L").tobytes())) <= 3, "models get a placeholder"
    review = f"s3://{OUTPUT}/{DOC}/pages/1/review-image.jpg"
    assert _token_drawn(_read(s3, review)["Body"].read(), (0.0, 0.0, 0.09, 0.02))
    page = out["updatedDocument"]["pages"]["1"]
    assert page["review_image_uri"] == review
    assert page["image_uri"].endswith("/pages/1/image.jpg"), "models still read this"


def _with_unboxed_words(monkeypatch):
    import pii_tokenize.service as service

    real = service.tokenize_page

    def unboxed(**kwargs):
        result = real(**kwargs)
        result.unboxed_words = 1
        return result

    monkeypatch.setattr(service, "tokenize_page", unboxed)


def test_text_only_mode_skips_the_review_image_of_a_page_it_cannot_cover(
    aws, monkeypatch
):
    s3, vault, _ = aws
    ref = _seed_document(s3, {"1": ["Alex Jones"]})
    s3.put_object(
        Bucket=OUTPUT, Key=f"{DOC}/pages/1/image.jpg", Body=_jpeg(size=(1000, 500))
    )
    _with_unboxed_words(monkeypatch)
    clients = _clients(s3, vault, entities=[("Alex Jones", "NAME")])
    out = run_post_ocr({"document": ref, "argsMap": {}}, clients, BUCKETS)

    assert out["reviewImagesSkipped"] == ["1"]
    with pytest.raises(Exception):
        s3.head_object(Bucket=OUTPUT, Key=f"{DOC}/pages/1/review-image.jpg")
    model_image = _read(s3, f"s3://{OUTPUT}/{DOC}/pages/1/image.jpg")["Body"].read()
    with Image.open(io.BytesIO(model_image)) as image:
        assert len(set(image.convert("L").tobytes())) <= 3, "still a placeholder"


def test_masked_mode_refuses_a_page_it_cannot_cover(aws, monkeypatch):
    s3, vault, _ = aws
    ref = _seed_document(s3, {"1": ["Alex Jones"]})
    s3.put_object(
        Bucket=OUTPUT, Key=f"{DOC}/pages/1/image.jpg", Body=_jpeg(size=(1000, 500))
    )
    _with_unboxed_words(monkeypatch)
    clients = _clients(s3, vault, entities=[("Alex Jones", "NAME")])
    with pytest.raises(ValueError, match="no bounding box"):
        run_post_ocr(
            {"document": ref, "argsMap": {"image_mode": "masked"}}, clients, BUCKETS
        )


def test_a_document_over_the_inline_limit_reports_its_review_images_unrecorded(
    aws, monkeypatch
):
    s3, vault, _ = aws
    ref = _seed_document(s3, {"1": ["Alex Jones"]})
    s3.put_object(
        Bucket=OUTPUT, Key=f"{DOC}/pages/1/image.jpg", Body=_jpeg(size=(1000, 500))
    )
    import pii_tokenize.service as service

    monkeypatch.setattr(service, "MAX_INLINE_DOCUMENT_BYTES", 10)
    clients = _clients(s3, vault, entities=[("Alex Jones", "NAME")])
    out = run_post_ocr({"document": ref, "argsMap": {}}, clients, BUCKETS)

    assert "updatedDocument" not in out, "the dispatcher would drop it silently"
    assert "inline limit" in out["reviewImagesNotRecorded"]
    assert _read(s3, f"s3://{OUTPUT}/{DOC}/pages/1/review-image.jpg")


def test_postprocessing_writes_the_restored_result_to_the_restricted_bucket(aws):
    s3, vault, _ = aws
    ref = _seed_document(s3, {"1": ["Dear Alex Jones,"]})
    clients = _clients(s3, vault, entities=[("Alex Jones", "NAME")])
    run_post_ocr({"document": ref, "argsMap": {}}, clients, BUCKETS)
    tokenized = {"inference_result": {"name": "[PII_NAME_0001]", "total": "42"}}
    uri = _put(s3, f"{DOC}/sections/1/result.json", tokenized)
    document = json.loads(
        s3.get_object(Bucket=WORKING, Key="compressed/doc.json")["Body"].read()
    )
    document["sections"] = [
        {"section_id": "1", "extraction_result_uri": uri},
        {"section_id": "2"},
    ]
    s3.put_object(
        Bucket=WORKING, Key="compressed/doc.json", Body=json.dumps(document).encode()
    )

    out = run_postprocessing({"document": ref}, clients, BUCKETS)
    assert out["skippedSections"] == ["2"], "a section with no result is reported"

    restored = json.loads(
        s3.get_object(Bucket=RESTRICTED, Key=restored_result_key(DOC, "1"))[
            "Body"
        ].read()
    )
    assert restored["inference_result"] == {"name": "Alex Jones", "total": "42"}
    assert out["unresolvedTokens"] == 0
    # The host's own result keeps its tokens.
    assert json.loads(_read(s3, uri)["Body"].read()) == tokenized


def _config_item(config: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "Configuration": "Config#pii-tok",
        "_config_storage": "compressed",
        "_compressed_config": gzip.compress(json.dumps(config).encode()),
    }


_POST = {
    "enabled": True,
    "arn": "arn:hook",
    "featureId": "pii-anonymizer",
    "onError": "fail",
}
_PRE = {
    "enabled": True,
    "arn": "arn:hook",
    "featureId": "pii-anonymizer",
    "onError": "fail",
}
_GOOD_CONFIG = {
    "preprocessing": _PRE,
    "ocr": {
        "backend": "textract",
        "postHook": [
            {"featureId": "pii-anonymizer", "arn": "arn:hook", "onError": "fail"}
        ],
    },
    "postprocessing": _POST,
}


def test_a_bda_document_behind_a_compressed_wrapper_is_refused(aws):
    """The queue processor stamps use_bda on the compressed wrapper only."""
    s3, vault, config = aws
    ref = _seed_document(s3, {"1": ["x"]})
    config.put_item(Item=_config_item(_GOOD_CONFIG))
    with pytest.raises(RefusedConfiguration, match="Blueprint mode"):
        run_preprocessing(
            {"document": {**ref, "use_bda": True}},
            _clients(s3, vault, config),
            "arn:hook",
        )


def test_preprocessing_accepts_a_protectable_profile(aws):
    s3, vault, config = aws
    ref = _seed_document(s3, {"1": ["x"]})
    config.put_item(Item=_config_item(_GOOD_CONFIG))
    out = run_preprocessing({"document": ref}, _clients(s3, vault, config), "arn:hook")
    assert out == {
        "halt": False,
        "mode": "tokenize_and_restore",
        "configurationChecked": True,
    }


@pytest.mark.parametrize(
    "document, config, reason",
    [
        ({"use_bda": True}, _GOOD_CONFIG, "Blueprint mode"),
        ({}, {**_GOOD_CONFIG, "use_bda": True}, "Blueprint mode"),
        # The flag's name since the rename, which a profile saved now carries alone.
        ({"use_aws_blueprints": True}, _GOOD_CONFIG, "Blueprint mode"),
        ({}, {**_GOOD_CONFIG, "use_aws_blueprints": "true"}, "Blueprint mode"),
        # Both names present: the current one decides, as in the config migration.
        (
            {},
            {**_GOOD_CONFIG, "use_aws_blueprints": True, "use_bda": False},
            "Blueprint mode",
        ),
        ({}, {"ocr": {**_GOOD_CONFIG["ocr"], "backend": "bedrock"}}, "ocr.backend"),
        ({}, {"ocr": {"backend": "textract"}}, "does not run the PII tokenizer"),
        (
            {},
            {
                "ocr": {
                    "postHook": [
                        {
                            "featureId": "pii-anonymizer",
                            "arn": "arn:hook",
                            "onError": "continue",
                        }
                    ]
                }
            },
            "onError: fail",
        ),
        (
            {},
            {"ocr": _GOOD_CONFIG["ocr"], "preprocessing": _PRE},
            "postprocessing does not run",
        ),
        (
            {},
            {
                **_GOOD_CONFIG,
                "ocr": {
                    "backend": "textract",
                    "postHook": [{"featureId": "pii-anonymizer", "onError": "fail"}],
                },
            },
            "ocr.postHook does not run",
        ),
        (
            {},
            {
                **_GOOD_CONFIG,
                "postprocessing": {
                    "enabled": True,
                    "arn": "arn:redaction-hook",
                    "featureId": "pii-anonymizer",
                    "onError": "fail",
                },
            },
            "postprocessing does not run",
        ),
        (
            {},
            {
                **_GOOD_CONFIG,
                "ocr": {
                    "backend": "textract",
                    "postHook": [
                        {
                            "featureId": "pii-anonymizer",
                            "arn": "arn:hook",
                            "onError": "fail",
                            "order": 0,
                        },
                        {"featureId": "audit-export", "arn": "arn:other", "order": 0},
                    ],
                },
            },
            "runs before the PII tokenizer",
        ),
        (
            {},
            {**_GOOD_CONFIG, "preprocessing": {**_PRE, "onError": "continue"}},
            "preprocessing must declare onError: fail",
        ),
        (
            {},
            {k: v for k, v in _GOOD_CONFIG.items() if k != "preprocessing"},
            "preprocessing does not run",
        ),
        (
            {},
            {
                "ocr": _GOOD_CONFIG["ocr"],
                "postprocessing": {**_POST, "onError": "continue"},
            },
            "postprocessing must declare onError: fail",
        ),
    ],
)
def test_a_profile_this_mode_cannot_protect_is_refused(document, config, reason):
    problems = check_configuration(document, config, "arn:hook")
    assert any(reason in p for p in problems), problems


def test_preprocessing_refuses_when_the_profile_cannot_be_read(aws):
    s3, vault, config = aws
    ref = _seed_document(s3, {"1": ["x"]})
    with pytest.raises(RefusedConfiguration, match="not found"):
        run_preprocessing({"document": ref}, _clients(s3, vault, config), "arn:hook")


def test_llm_detection_off_means_no_model_is_called(aws):
    s3, vault, _ = aws
    ref = _seed_document(s3, {"1": ["Alex Jones"]})

    class _NoBedrock:
        def converse(self, **_):
            raise AssertionError("no model may be called with the llm method off")

    clients = _clients(s3, vault, entities=[("Alex Jones", "NAME")])
    clients.bedrock = _NoBedrock()
    run_post_ocr(
        {"document": ref, "argsMap": {"detection_methods": "comprehend,regex"}},
        clients,
        BUCKETS,
    )


@pytest.mark.parametrize(
    "args, message",
    [
        ({"detection_methods": "comprehend,ocr"}, "detection_methods"),
        ({"detection_methods": "llm"}, "llm_model_id"),
        ({"image_mode": "full"}, "image_mode"),
        (
            {"custom_patterns": '[{"name": "x", "pattern": "(a+)+$"}]'},
            "nests a quantifier",
        ),
        ({"language_code": "fr"}, "language_code"),
        ({"comprehend_min_score": "50"}, "between 0 and 1"),
        ({"comprehend_min_score": "nan"}, "between 0 and 1"),
        (
            {
                "detection_methods": "comprehend",
                "custom_patterns": '[{"name": "m", "pattern": "MB-[0-9]{6}"}]',
            },
            "regex is not among",
        ),
    ],
)
def test_invalid_settings_are_refused(args, message):
    with pytest.raises(SettingsError, match=message):
        parse_settings(args)


def test_no_prior_version_of_a_rewritten_artifact_survives(aws):
    s3, vault, _ = aws
    ref = _seed_document(s3, {"1": ["Dear Alex Jones,"]})
    clients = _clients(s3, vault, entities=[("Alex Jones", "NAME")])
    run_post_ocr({"document": ref, "argsMap": {}}, clients, BUCKETS)
    prefix = f"{DOC}/pages/1/"
    versions = (
        s3.list_object_versions(Bucket=OUTPUT, Prefix=prefix).get("Versions") or []
    )
    by_key: Dict[str, int] = {}
    for version in versions:
        by_key[version["Key"]] = by_key.get(version["Key"], 0) + 1
    assert set(by_key) == {
        f"{prefix}{n}"
        for n in (
            "image.jpg",
            "review-image.jpg",
            "rawText.json",
            "textConfidence.json",
            "pageData.json",
            "result.json",
        )
    }
    assert set(by_key.values()) == {1}, f"prior versions survived: {by_key}"
    for version in versions:
        body = s3.get_object(
            Bucket=OUTPUT, Key=version["Key"], VersionId=version["VersionId"]
        )
        assert b"Alex" not in body["Body"].read()
