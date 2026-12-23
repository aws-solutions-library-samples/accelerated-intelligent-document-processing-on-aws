# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The hook points end to end over moto S3 and DynamoDB, with a fake Comprehend."""

from __future__ import annotations

import gzip
import io
import json
from typing import Any, Dict, Optional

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


def _seed_document(
    s3, pages: Dict[str, list], parsed_texts: Optional[Dict[str, str]] = None
) -> Dict[str, Any]:
    doc_pages = {}
    for pid, lines in pages.items():
        art = make_page(lines)
        if parsed_texts and pid in parsed_texts:
            art["parsed_text"] = {"text": parsed_texts[pid]}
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


_PAGE_FILES = (
    "image.jpg",
    "review-image.jpg",
    "rawText.json",
    "textConfidence.json",
    "pageData.json",
    "result.json",
)


def _write_manifest(s3, run_id: str) -> Dict[str, str]:
    """A host run manifest pinning the current version of every page-1 object."""
    prefix = f"{DOC}/pages/1/"
    files = []
    for version in (
        s3.list_object_versions(Bucket=OUTPUT, Prefix=prefix).get("Versions") or []
    ):
        if version["IsLatest"]:
            files.append({"key": version["Key"], "version_id": version["VersionId"]})
    s3.put_object(
        Bucket=OUTPUT,
        Key=f"{DOC}/runs/{run_id}/manifest.json",
        Body=json.dumps({"run_id": run_id, "files": files}).encode(),
    )
    return {f["key"]: f["version_id"] for f in files}


def _reprocess_ocr(s3, lines) -> Dict[str, Any]:
    """What Reprocess and the OCR step do: new, untokenized page artifacts."""
    return _seed_document(s3, {"1": lines})


def test_a_reprocess_keeps_the_tokenized_versions_an_earlier_run_pins(aws):
    s3, vault, _ = aws
    clients = _clients(s3, vault, entities=[("Alex Jones", "NAME")])
    ref = _seed_document(s3, {"1": ["Dear Alex Jones,"]})
    run_post_ocr({"document": ref, "argsMap": {}}, clients, BUCKETS)
    pinned = _write_manifest(s3, "run-1")
    assert set(pinned) == {f"{DOC}/pages/1/{n}" for n in _PAGE_FILES}

    ref = _reprocess_ocr(s3, ["Dear Alex Jones,"])
    run_post_ocr({"document": ref, "argsMap": {}}, clients, BUCKETS)

    # The earlier run's bytes are still there, by the VersionId its manifest holds,
    # and they are the tokenized ones.
    for key, version_id in pinned.items():
        body = s3.get_object(Bucket=OUTPUT, Key=key, VersionId=version_id)
        assert body["Metadata"].get("pii-tokenized") == "true", key
        assert b"Alex" not in body["Body"].read()
    # Nothing untokenized survives: every version is the current one or a pinned one.
    for version in (
        s3.list_object_versions(Bucket=OUTPUT, Prefix=f"{DOC}/pages/1/").get("Versions")
        or []
    ):
        assert (
            version["IsLatest"] or pinned.get(version["Key"]) == version["VersionId"]
        ), version["Key"]
        body = s3.get_object(
            Bucket=OUTPUT, Key=version["Key"], VersionId=version["VersionId"]
        )
        assert b"Alex" not in body["Body"].read()


def test_a_pinned_version_holding_values_is_still_deleted(aws):
    s3, vault, _ = aws
    clients = _clients(s3, vault, entities=[("Alex Jones", "NAME")])
    # A run from before the feature was on: its manifest pins untokenized artifacts.
    ref = _seed_document(s3, {"1": ["Dear Alex Jones,"]})
    pinned = _write_manifest(s3, "run-0")
    run_post_ocr({"document": ref, "argsMap": {}}, clients, BUCKETS)
    for key, version_id in pinned.items():
        remaining = {
            v["VersionId"]
            for v in s3.list_object_versions(Bucket=OUTPUT, Prefix=key).get("Versions")
            or []
            if v["Key"] == key
        }
        assert version_id not in remaining, f"untokenized pinned {key} survived"


def test_an_unreadable_manifest_falls_back_to_deleting_every_prior_version(aws):
    s3, vault, _ = aws
    clients = _clients(s3, vault, entities=[("Alex Jones", "NAME")])
    ref = _seed_document(s3, {"1": ["Dear Alex Jones,"]})
    run_post_ocr({"document": ref, "argsMap": {}}, clients, BUCKETS)
    s3.put_object(
        Bucket=OUTPUT, Key=f"{DOC}/runs/run-1/manifest.json", Body=b"not json"
    )
    ref = _reprocess_ocr(s3, ["Dear Alex Jones,"])
    run_post_ocr({"document": ref, "argsMap": {}}, clients, BUCKETS)
    versions = (
        s3.list_object_versions(Bucket=OUTPUT, Prefix=f"{DOC}/pages/1/").get("Versions")
        or []
    )
    assert all(v["IsLatest"] for v in versions)


def test_tokenized_json_artifacts_are_marked(aws):
    s3, vault, _ = aws
    ref = _seed_document(s3, {"1": ["Dear Alex Jones,"]})
    clients = _clients(s3, vault, entities=[("Alex Jones", "NAME")])
    run_post_ocr({"document": ref, "argsMap": {}}, clients, BUCKETS)
    for name in ("rawText.json", "textConfidence.json", "pageData.json", "result.json"):
        head = s3.head_object(Bucket=OUTPUT, Key=f"{DOC}/pages/1/{name}")
        assert head["Metadata"].get("pii-tokenized") == "true", name


# A marriage-certificate table: the markdown keeps "ELEANOR ROSE SMITH" in one cell,
# the Textract lines split it over two lines with other cells between them.
_CERT_LINES = [
    "FIRST SPOUSE DATA",
    "ELEANOR ROSE",
    "DATE OF BIRTH",
    "SMITH",
    "STATE OF CALIFORNIA",
]
_CERT_MARKDOWN = (
    "| FIRST SPOUSE DATA | |\n| FULL NAME | ELEANOR ROSE SMITH |\n"
    "| DATE OF BIRTH | |\n\nSTATE OF CALIFORNIA"
)


def _page_texts(s3, pid: str = "1") -> str:
    base = f"s3://{OUTPUT}/{DOC}/pages/{pid}"
    return "".join(
        _read(s3, f"{base}/{name}")["Body"].read().decode()
        for name in (
            "rawText.json",
            "textConfidence.json",
            "pageData.json",
            "result.json",
        )
    )


def test_a_name_the_line_text_hides_is_found_on_the_parsed_text(aws):
    s3, vault, _ = aws
    ref = _seed_document(s3, {"1": _CERT_LINES}, {"1": _CERT_MARKDOWN})
    # Found only where the full name appears whole, as Comprehend did on the table row.
    clients = _clients(s3, vault, entities=[("ELEANOR ROSE SMITH", "NAME")])
    args = {"detect_on_parsed_text": "true"}
    out = run_post_ocr({"document": ref, "argsMap": args}, clients, BUCKETS)
    assert out["detectOnParsedText"] is True
    text = _page_texts(s3)
    for word in ("ELEANOR", "ROSE", "SMITH"):
        assert word not in text, f"{word} survived in the page artifacts"
    assert TOKEN_RE.search(text)
    # The detector saw both renderings of the page.
    seen = [c["Text"] for c in clients.comprehend.calls]
    assert any("| FULL NAME |" in t for t in seen)
    assert any(t.startswith("FIRST SPOUSE DATA\nELEANOR ROSE") for t in seen)


def test_the_parsed_text_pass_is_off_by_default(aws):
    s3, vault, _ = aws
    ref = _seed_document(s3, {"1": _CERT_LINES}, {"1": _CERT_MARKDOWN})
    clients = _clients(s3, vault, entities=[("ELEANOR ROSE SMITH", "NAME")])
    out = run_post_ocr({"document": ref, "argsMap": {}}, clients, BUCKETS)
    assert out["detectOnParsedText"] is False
    assert len(clients.comprehend.calls) == 1
    raw = _read(s3, f"s3://{OUTPUT}/{DOC}/pages/1/rawText.json")["Body"].read().decode()
    assert "ELEANOR ROSE" in raw


def test_the_value_found_on_the_parsed_text_is_restored(aws):
    s3, vault, _ = aws
    ref = _seed_document(s3, {"1": _CERT_LINES}, {"1": _CERT_MARKDOWN})
    clients = _clients(s3, vault, entities=[("ELEANOR ROSE SMITH", "NAME")])
    run_post_ocr(
        {"document": ref, "argsMap": {"detect_on_parsed_text": "true"}},
        clients,
        BUCKETS,
    )
    from pii_tokenize.vault import DynamoVaultStore

    loaded = DynamoVaultStore(vault).load(DOC)
    spellings = {r.first_spelling for r in loaded.by_token.values()}
    assert "ELEANOR ROSE SMITH" in spellings
    assert {"ELEANOR ROSE", "SMITH"} <= spellings


def test_a_line_that_only_shares_a_word_is_not_tokenized(aws):
    s3, vault, _ = aws
    lines = _CERT_LINES + ["ROSE GARDEN COMPANY"]
    ref = _seed_document(s3, {"1": lines}, {"1": _CERT_MARKDOWN})
    clients = _clients(s3, vault, entities=[("ELEANOR ROSE SMITH", "NAME")])
    run_post_ocr(
        {"document": ref, "argsMap": {"detect_on_parsed_text": "true"}},
        clients,
        BUCKETS,
    )
    raw = _read(s3, f"s3://{OUTPUT}/{DOC}/pages/1/rawText.json")["Body"].read().decode()
    assert "ROSE GARDEN COMPANY" in raw


def test_detect_on_parsed_text_must_be_true_or_false():
    with pytest.raises(SettingsError, match="true or false"):
        parse_settings({"detect_on_parsed_text": "maybe"})
    assert parse_settings({"detect_on_parsed_text": "TRUE"}).detect_on_parsed_text
    assert not parse_settings({}).detect_on_parsed_text


def _mark_handwriting(s3, pid: str, word: str) -> None:
    key = f"{DOC}/pages/{pid}/rawText.json"
    raw = json.loads(s3.get_object(Bucket=OUTPUT, Key=key)["Body"].read())
    for block in raw["Blocks"]:
        if block["BlockType"] == "WORD" and block["Text"] == word:
            block["TextType"] = "HANDWRITING"
    s3.put_object(Bucket=OUTPUT, Key=key, Body=json.dumps(raw).encode())


def _misread_document(s3, handwritten: bool):
    lines = ["Hello", "new name Vacentine", "Dear Jane Valentine"]
    ref = _seed_document(s3, {"1": lines})
    if handwritten:
        _mark_handwriting(s3, "1", "Vacentine")
    return ref


def test_a_handwritten_misreading_of_a_detected_name_is_tokenized(aws):
    s3, vault, _ = aws
    ref = _misread_document(s3, handwritten=True)
    clients = _clients(s3, vault, entities=[("Jane Valentine", "NAME")])
    args = {"match_misread_names": "true"}
    out = run_post_ocr({"document": ref, "argsMap": args}, clients, BUCKETS)
    assert out["matchMisreadNames"] is True
    text = _page_texts(s3)
    assert "Vacentine" not in text and "Valentine" not in text


def test_a_printed_word_near_a_name_is_left_alone(aws):
    s3, vault, _ = aws
    ref = _misread_document(s3, handwritten=False)
    clients = _clients(s3, vault, entities=[("Jane Valentine", "NAME")])
    args = {"match_misread_names": "true"}
    run_post_ocr({"document": ref, "argsMap": args}, clients, BUCKETS)
    assert "Vacentine" in _page_texts(s3)


def test_misread_matching_is_off_by_default(aws):
    s3, vault, _ = aws
    ref = _misread_document(s3, handwritten=True)
    clients = _clients(s3, vault, entities=[("Jane Valentine", "NAME")])
    out = run_post_ocr({"document": ref, "argsMap": {}}, clients, BUCKETS)
    assert out["matchMisreadNames"] is False
    assert "Vacentine" in _page_texts(s3)


def test_misread_matching_needs_six_letters_and_the_same_first_letter():
    from pii_tokenize.ocr_artifacts import misread_name_variants
    from pii_tokenize.vault import TokenVault

    vault = TokenVault("doc")
    vault.token_for("Jane Valentine", "NAME", "1")

    def raw(*words):
        return {
            "Blocks": [
                {"BlockType": "WORD", "Text": w, "TextType": "HANDWRITING"}
                for w in words
            ]
        }

    assert misread_name_variants(raw("Vacentine"), vault) == ["Vacentine"]
    assert misread_name_variants(raw("Walentine"), vault) == []  # first letter differs
    assert misread_name_variants(raw("Valent"), vault) == []  # too far
    assert misread_name_variants(raw("Valentine"), vault) == []  # already a name
    assert misread_name_variants(raw("Jane"), vault) == []  # under six letters


def test_match_misread_names_must_be_true_or_false():
    with pytest.raises(SettingsError, match="true or false"):
        parse_settings({"match_misread_names": "yes"})
    assert parse_settings({"match_misread_names": "true"}).match_misread_names


class _RowsOnlyComprehend(FakeComprehend):
    """Finds the entity only in the confidence file's table rows ("| line | 98.2 |")."""

    def detect_pii_entities(self, Text: str, LanguageCode: str) -> Dict[str, Any]:
        if "| " not in Text:
            self.calls.append({"Text": Text, "LanguageCode": LanguageCode})
            return {"Entities": []}
        return super().detect_pii_entities(Text, LanguageCode)


def _judge_clients(s3, vault):
    return Clients(
        s3=s3,
        vault_table=vault,
        comprehend=_RowsOnlyComprehend([("ELIZABETH V. VANCE", "NAME")]),
        config_table=None,
    )


def test_a_name_only_found_on_the_confidence_rows_is_tokenized(aws):
    s3, vault, _ = aws
    lines = [
        "Signed on the date",
        "HON. ELIZABETH V. VANCE",
        "District Family Court Judge",
    ]
    ref = _seed_document(s3, {"1": lines})
    args = {"detect_on_confidence_text": "true"}
    out = run_post_ocr(
        {"document": ref, "argsMap": args}, _judge_clients(s3, vault), BUCKETS
    )
    assert out["detectOnConfidenceText"] is True
    text = _page_texts(s3)
    assert "VANCE" not in text and "ELIZABETH" not in text
    assert "District Family Court Judge" in text


def test_the_confidence_pass_is_off_by_default(aws):
    s3, vault, _ = aws
    lines = ["Signed on the date", "HON. ELIZABETH V. VANCE"]
    ref = _seed_document(s3, {"1": lines})
    out = run_post_ocr(
        {"document": ref, "argsMap": {}}, _judge_clients(s3, vault), BUCKETS
    )
    assert out["detectOnConfidenceText"] is False
    assert "VANCE" in _page_texts(s3)


def test_a_confidence_score_is_never_taken_for_a_value():
    from pii_tokenize.detect import Span
    from pii_tokenize.ocr_artifacts import text_confidence_values

    text = "| Text | Confidence |\n| Jane Doe | 98.2 |"
    start = text.index("Jane Doe")

    def detector(_text):
        return [
            Span(start, start + len("Jane Doe | 98.2"), "NAME", {"fake"}),
            Span(text.index("98.2"), text.index("98.2") + 4, "NAME", {"fake"}),
        ]

    values = [v for v, _ in text_confidence_values({"text": text}, [detector])]
    assert values == ["Jane Doe"]


def test_detect_on_confidence_text_must_be_true_or_false():
    with pytest.raises(SettingsError, match="true or false"):
        parse_settings({"detect_on_confidence_text": "1"})
    assert parse_settings(
        {"detect_on_confidence_text": "true"}
    ).detect_on_confidence_text


def test_a_value_detected_across_a_handwriting_marker_is_tokenized_everywhere(aws):
    s3, vault, _ = aws
    lines = ["Dear bank", "Jane Smith", "please update my name"]
    markdown = "Dear bank\n\nJane Smith (HANDWRITING) please update my name"
    ref = _seed_document(s3, {"1": lines}, {"1": markdown})
    seen = []
    marker = " (HANDWRITING)"

    class OverReachingComprehend(FakeComprehend):
        """Reports "Jane Smith" and runs the span on over a marker right after it,
        or over the blanks it left: the shape that minted a value no line holds."""

        def detect_pii_entities(self, Text, LanguageCode):
            seen.append(Text)
            start = Text.find("Jane Smith")
            if start < 0:
                return {"Entities": []}
            end = start + len("Jane Smith")
            if Text[end : end + len(marker)] in (marker, " " * len(marker)):
                end += len(marker)
            return {
                "Entities": [
                    {
                        "Type": "NAME",
                        "BeginOffset": start,
                        "EndOffset": end,
                        "Score": 0.9,
                    }
                ]
            }

    clients = Clients(
        s3=s3,
        vault_table=vault,
        comprehend=OverReachingComprehend([]),
        config_table=None,
    )
    args = {"detect_on_parsed_text": "true", "detect_on_confidence_text": "true"}
    run_post_ocr({"document": ref, "argsMap": args}, clients, BUCKETS)
    # The parsed and confidence passes never show the detector a marker.
    assert not any("(HANDWRITING)" in text for text in seen[1:])
    assert "Jane Smith" not in _page_texts(s3)


_ADDRESS_LINES = [
    "Home address:",
    "2006 Upton Drive",
    "Henderson",
    "NV 89052",
    "Branch offices:",
    "740 Larkspur Lane",
    "918 Brindle Court",
]
#: Textract's markdown joins consecutive lines into one paragraph, as it did on the
#: live check's page, so neither address keeps a comma or line break to split on.
_ADDRESS_MARKDOWN = (
    "Home address: 2006 Upton Drive Henderson NV 89052\n\n"
    "Branch offices: 740 Larkspur Lane 918 Brindle Court"
)


@pytest.mark.parametrize(
    "args",
    [
        {"detect_on_parsed_text": "true"},
        {"detect_on_parsed_text": "true", "detect_on_confidence_text": "true"},
    ],
)
def test_an_address_the_markdown_joins_is_minted_as_its_components(aws, args):
    s3, vault, _ = aws
    ref = _seed_document(s3, {"1": _ADDRESS_LINES}, {"1": _ADDRESS_MARKDOWN})
    # Found only on the markdown, where each paragraph reads as one address.
    clients = _clients(
        s3,
        vault,
        entities=[
            ("2006 Upton Drive Henderson NV 89052", "ADDRESS"),
            ("740 Larkspur Lane 918 Brindle Court", "ADDRESS"),
        ],
    )
    run_post_ocr({"document": ref, "argsMap": args}, clients, BUCKETS)
    from pii_tokenize.vault import DynamoVaultStore

    loaded = DynamoVaultStore(vault).load(DOC)
    by_spelling = {r.first_spelling: r.entity_type for r in loaded.by_token.values()}
    assert by_spelling == {
        "2006 Upton Drive": "ADDRESS",
        "Henderson": "CITY",
        "NV": "STATE",
        "89052": "ZIP",
        "740 Larkspur Lane": "ADDRESS",
        "918 Brindle Court": "ADDRESS",
    }
    raw = json.loads(
        _read(s3, f"s3://{OUTPUT}/{DOC}/pages/1/rawText.json")["Body"].read().decode()
    )
    lines = [b["Text"] for b in raw["Blocks"] if b.get("BlockType") == "LINE"]
    # Every address line keeps tokens of its own ("NV 89052" holds two); none is
    # blanked by one token standing for the whole run.
    for line in lines[1:4] + lines[5:]:
        assert line.strip() and not TOKEN_RE.sub("", line).strip(), line
    markdown = (
        _read(s3, f"s3://{OUTPUT}/{DOC}/pages/1/result.json")["Body"].read().decode()
    )
    assert len(TOKEN_RE.findall(markdown)) == 6


def test_a_name_the_markdown_keeps_whole_is_still_minted_whole(aws):
    """The address exception leaves names alone: a full name stays one value."""
    s3, vault, _ = aws
    ref = _seed_document(s3, {"1": _CERT_LINES}, {"1": _CERT_MARKDOWN})
    clients = _clients(s3, vault, entities=[("ELEANOR ROSE SMITH", "NAME")])
    run_post_ocr(
        {"document": ref, "argsMap": {"detect_on_parsed_text": "true"}},
        clients,
        BUCKETS,
    )
    from pii_tokenize.vault import DynamoVaultStore

    spellings = {
        r.first_spelling for r in DynamoVaultStore(vault).load(DOC).by_token.values()
    }
    assert "ELEANOR ROSE SMITH" in spellings


class _ByRendering(FakeComprehend):
    """Answers the confidence table differently from the other renderings, as
    Comprehend did on the live check's page: there a row holding only "NV 89052" was
    found whole, as a type of its own."""

    def __init__(self, lines_entities, table_entities):
        super().__init__(lines_entities)
        self.table = FakeComprehend(table_entities)

    def detect_pii_entities(self, Text: str, LanguageCode: str):
        if Text.lstrip().startswith("|"):
            self.calls.append({"Text": Text, "LanguageCode": LanguageCode})
            return self.table.detect_pii_entities(Text, LanguageCode)
        return super().detect_pii_entities(Text, LanguageCode)


def test_a_line_found_whole_does_not_undo_the_split_of_its_components(aws):
    s3, vault, _ = aws
    lines = ["Home address:", "2006 Upton Drive", "Henderson", "NV 89052"]
    ref = _seed_document(s3, {"1": lines})
    clients = _clients(s3, vault)
    clients.comprehend = _ByRendering(
        [
            ("2006 Upton Drive", "ADDRESS"),
            ("Henderson", "ADDRESS"),
            ("NV 89052", "ADDRESS"),
        ],
        [("NV 89052", "LICENSE_PLATE"), ("Henderson", "NAME")],
    )
    run_post_ocr(
        {"document": ref, "argsMap": {"detect_on_confidence_text": "true"}},
        clients,
        BUCKETS,
    )
    from pii_tokenize.vault import DynamoVaultStore

    loaded = DynamoVaultStore(vault).load(DOC)
    by_spelling = {r.first_spelling: r.entity_type for r in loaded.by_token.values()}
    assert by_spelling == {
        "2006 Upton Drive": "ADDRESS",
        "Henderson": "CITY",
        "NV": "STATE",
        "89052": "ZIP",
    }
    assert any(c["Text"].lstrip().startswith("|") for c in clients.comprehend.calls), (
        "the confidence pass did not run, so this proves nothing"
    )


class _PagedS3:
    """Lists the runs prefix over two pages and refuses every head_object."""

    def __init__(self, manifests: Dict[str, Dict[str, Any]]):
        self.manifests = manifests
        self.deleted: list = []

    def list_object_versions(self, **kwargs):
        prefix = kwargs["Prefix"]
        if prefix.endswith("/runs/"):
            keys = sorted(self.manifests)
            if "KeyMarker" not in kwargs:
                return {
                    "Versions": [{"Key": keys[0], "IsLatest": True}],
                    "IsTruncated": True,
                    "NextKeyMarker": keys[0],
                    "NextVersionIdMarker": "m",
                }
            return {"Versions": [{"Key": k, "IsLatest": True} for k in keys[1:]]}
        return {
            "Versions": [
                {"Key": prefix, "VersionId": "new"},
                {"Key": prefix, "VersionId": "old"},
            ]
        }

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(json.dumps(self.manifests[Key]).encode())}

    def head_object(self, **kwargs):
        from botocore.exceptions import ClientError

        raise ClientError({"Error": {"Code": "403"}}, "HeadObject")

    def delete_object(self, **kwargs):
        self.deleted.append(kwargs["VersionId"])


def test_every_page_of_manifests_is_read_and_an_unreadable_version_is_deleted():
    from pii_tokenize.service import PinnedVersions, _purge_prior_versions

    key = f"{DOC}/pages/1/rawText.json"
    s3 = _PagedS3(
        {
            f"{DOC}/runs/a/manifest.json": {"files": []},
            f"{DOC}/runs/b/manifest.json": {
                "files": [{"key": key, "version_id": "old"}]
            },
        }
    )
    pinned = PinnedVersions(s3, DOC)
    assert pinned.pinned(OUTPUT) == {(key, "old")}
    # Pinned, but its metadata cannot be read, so it is not known to hold tokens.
    assert _purge_prior_versions(s3, OUTPUT, key, "new", pinned) == 1
    assert s3.deleted == ["old"]
