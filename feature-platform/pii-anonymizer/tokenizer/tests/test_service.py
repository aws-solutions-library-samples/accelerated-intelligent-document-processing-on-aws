# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The hook points end to end over moto S3 and DynamoDB, with a fake Comprehend."""

from __future__ import annotations

import gzip
import io
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import boto3
import pytest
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

from conftest import FakeComprehend, make_page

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
    s3,
    pages: Dict[str, list],
    parsed_texts: Optional[Dict[str, str]] = None,
    start_time: Optional[str] = "default",
) -> Dict[str, Any]:
    """Write the OCR artifacts and the compressed document a postOcr run reads.

    The document carries a ``start_time`` a minute before the artifacts, as the
    host's queue processor stamps one on every run; ``start_time=None`` leaves it
    out.
    """
    if start_time == "default":
        start_time = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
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
    if start_time is not None:
        document["start_time"] = start_time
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


PAGE_FILES = (
    "rawText.json",
    "textConfidence.json",
    "pageData.json",
    "result.json",
    "image.jpg",
)


def _page_versions(s3, prefix=f"{DOC}/pages/"):
    listed = s3.list_object_versions(Bucket=OUTPUT, Prefix=prefix)
    return [
        v["Key"]
        for v in [*listed.get("Versions", []), *listed.get("DeleteMarkers", [])]
    ]


def test_a_tokenizer_failure_leaves_no_page_artifact_in_the_output_bucket(
    aws, monkeypatch
):
    """Page 1 is rewritten, page 2 fails its residual check: every page artifact
    goes, the untokenized ones and the tokenized ones alike, with every version this
    run wrote (the document carries a start time, as the host's do)."""
    s3, vault, _ = aws
    ref = _seed_document(s3, {"1": ["Dear Alex Jones,"], "2": ["SSN 123-45-6789"]})
    clients = _clients(s3, vault, entities=[("Alex Jones", "NAME")])
    import pii_tokenize.service as service
    from pii_tokenize.ocr_artifacts import ResidualPII

    real = service.tokenize_page

    def fail_on_page_two(**kwargs):
        if kwargs["page_id"] == "2":
            raise ResidualPII("the value tokenized as [PII_SSN_0001] is still present")
        return real(**kwargs)

    monkeypatch.setattr(service, "tokenize_page", fail_on_page_two)
    # A second version of an artifact written during this run, so the first is
    # noncurrent and still newer than the start time.
    s3.put_object(Bucket=OUTPUT, Key=f"{DOC}/pages/2/rawText.json", Body=b"{}")
    with pytest.raises(ResidualPII):
        run_post_ocr({"document": ref, "argsMap": {}}, clients, BUCKETS)
    assert _page_versions(s3) == []
    # The original image of page 1 is the extension's, in its restricted bucket.
    assert s3.get_object(Bucket=RESTRICTED, Key=f"originals/{DOC}/pages/1/image.jpg")


def test_cleanup_leaves_a_document_stored_beneath_this_one(aws):
    """Uploads at `foo` and `foo/pages/x.pdf` both write under `foo/pages/`; the
    cleanup of `foo` removes only its own `pages/<page id>/<file>` artifacts."""
    from pii_tokenize.service import remove_page_artifacts

    s3, _, _ = aws
    _seed_document(s3, {"1": ["Dear Alex Jones,"]})
    nested = [
        f"{DOC}/pages/x.pdf/pages/1/result.json",
        f"{DOC}/pages/x.pdf/runs/r1/manifest.json",
    ]
    for key in nested:
        s3.put_object(Bucket=OUTPUT, Key=key, Body=b"{}")

    remove_page_artifacts(s3, BUCKETS, None, input_key=DOC)

    assert sorted(_page_versions(s3)) == sorted(nested)


def test_a_failure_before_any_rewrite_removes_the_untokenized_artifacts(aws):
    s3, vault, _ = aws
    ref = _seed_document(s3, {"1": ["Dear Alex Jones,"]})
    with pytest.raises(SettingsError):
        run_post_ocr(
            {"document": ref, "argsMap": {"image_mode": "sideways"}},
            _clients(s3, vault),
            BUCKETS,
        )
    assert _page_versions(s3) == []


def test_the_tokenizer_stops_before_the_lambda_timeout_and_cleans_up(aws):
    s3, vault, _ = aws
    ref = _seed_document(s3, {"1": ["Dear Alex Jones,"], "2": ["Hi Alex Jones"]})
    clients = _clients(s3, vault, entities=[("Alex Jones", "NAME")])
    import pii_tokenize.service as service

    # Time runs out once page 1 is rewritten.
    left = iter([600_000] * 7 + [service.CLEANUP_RESERVE_MS - 1] * 50)
    with pytest.raises(service.TokenizerOutOfTime, match="rewriting page 2"):
        run_post_ocr(
            {"document": ref, "argsMap": {}},
            clients,
            BUCKETS,
            remaining_ms=lambda: next(left),
        )
    assert _page_versions(s3) == []


def test_enough_time_left_does_not_stop_the_tokenizer(aws):
    s3, vault, _ = aws
    ref = _seed_document(s3, {"1": ["Dear Alex Jones,"]})
    clients = _clients(s3, vault, entities=[("Alex Jones", "NAME")])
    out = run_post_ocr(
        {"document": ref, "argsMap": {}}, clients, BUCKETS, remaining_ms=lambda: 600_000
    )
    assert out["pages"] == 1
    assert sorted(_page_versions(s3)) == sorted(
        [f"{DOC}/pages/1/{name}" for name in PAGE_FILES]
        + [f"{DOC}/pages/1/review-image.jpg"]
    )


def test_cleanup_touches_only_page_artifacts_in_the_output_bucket(aws, monkeypatch):
    s3, vault, _ = aws
    ref = _seed_document(s3, {"1": ["Dear Alex Jones,"]})
    document = json.loads(
        s3.get_object(Bucket=WORKING, Key="compressed/doc.json")["Body"].read()
    )
    # A page image somewhere else, and a section result beside the pages. The
    # image the document no longer names is still under its pages, so it goes.
    s3.put_object(Bucket=WORKING, Key="elsewhere/pages/1/image.jpg", Body=b"x")
    document["pages"]["1"]["image_uri"] = f"s3://{WORKING}/elsewhere/pages/1/image.jpg"
    s3.put_object(Bucket=OUTPUT, Key=f"{DOC}/sections/1/result.json", Body=b"{}")
    s3.put_object(
        Bucket=WORKING, Key="compressed/doc.json", Body=json.dumps(document).encode()
    )
    import pii_tokenize.service as service

    def fail(**kwargs):
        raise RuntimeError("page rewrite failed")

    monkeypatch.setattr(service, "tokenize_page", fail)
    with pytest.raises(RuntimeError, match="page rewrite failed"):
        run_post_ocr(
            {"document": ref, "argsMap": {}},
            _clients(s3, vault, entities=[("Alex Jones", "NAME")]),
            BUCKETS,
        )
    assert _page_versions(s3) == []
    assert s3.get_object(Bucket=WORKING, Key="elsewhere/pages/1/image.jpg")
    assert s3.get_object(Bucket=OUTPUT, Key=f"{DOC}/sections/1/result.json")


def test_a_cleanup_failure_does_not_hide_the_tokenizer_failure(
    aws, monkeypatch, caplog
):
    s3, vault, _ = aws
    ref = _seed_document(s3, {"1": ["Dear Alex Jones,"]})
    import pii_tokenize.service as service

    def fail(**kwargs):
        raise RuntimeError("page rewrite failed")

    monkeypatch.setattr(service, "tokenize_page", fail)
    real_delete = s3.delete_objects

    def deny_raw_text(**kwargs):
        objects = kwargs["Delete"]["Objects"]
        denied = [o for o in objects if o["Key"].endswith("rawText.json")]
        kwargs["Delete"]["Objects"] = [o for o in objects if o not in denied]
        response = real_delete(**kwargs)
        response["Errors"] = [
            {"Key": o["Key"], "VersionId": o["VersionId"], "Code": "AccessDenied"}
            for o in denied
        ]
        return response

    monkeypatch.setattr(s3, "delete_objects", deny_raw_text)
    with pytest.raises(RuntimeError, match="page rewrite failed"):
        run_post_ocr(
            {"document": ref, "argsMap": {}},
            _clients(s3, vault, entities=[("Alex Jones", "NAME")]),
            BUCKETS,
        )
    # Every other artifact was still removed, and the one left is named.
    assert _page_versions(s3) == [f"{DOC}/pages/1/rawText.json"]
    assert f"could not remove {DOC}/pages/1/rawText.json" in caplog.text


def test_a_long_document_is_cleaned_up_in_a_few_calls(aws, monkeypatch):
    """One paged listing of the pages and batched deletes, not calls per artifact."""
    s3, vault, _ = aws
    ref = _seed_document(
        s3, {str(n): [f"Page {n} for Alex Jones"] for n in range(1, 41)}
    )
    import pii_tokenize.service as service

    def fail(**kwargs):
        raise RuntimeError("page rewrite failed")

    monkeypatch.setattr(service, "tokenize_page", fail)
    calls = {"list_object_versions": 0, "delete_objects": 0, "delete_object": 0}
    for name in calls:
        real = getattr(s3, name)

        def counted(_real=real, _name=name, **kwargs):
            calls[_name] += 1
            return _real(**kwargs)

        monkeypatch.setattr(s3, name, counted)
    monkeypatch.setattr(service, "_DELETE_BATCH", 150)
    with pytest.raises(RuntimeError, match="page rewrite failed"):
        run_post_ocr(
            {"document": ref, "argsMap": {}},
            _clients(s3, vault, entities=[("Alex Jones", "NAME")]),
            BUCKETS,
        )
    # 40 pages x 5 artifacts = 200 objects: two batches, no single deletes.
    assert calls == {"list_object_versions": 1, "delete_objects": 2, "delete_object": 0}
    assert _page_versions(s3) == []


def test_a_document_that_cannot_be_read_is_cleaned_up_from_its_reference(aws):
    s3, vault, _ = aws
    _seed_document(s3, {"1": ["Dear Alex Jones,"]})
    # The host's reference to a compressed document that is not there.
    ref = {
        "compressed": True,
        "s3_uri": f"s3://{WORKING}/compressed_documents/{DOC}/1700000000000_ocr_state.json",
    }
    with pytest.raises(Exception, match="NoSuchKey"):
        run_post_ocr({"document": ref, "argsMap": {}}, _clients(s3, vault), BUCKETS)
    assert _page_versions(s3) == []


def test_an_unreadable_reference_of_another_shape_removes_nothing(aws):
    s3, vault, _ = aws
    _seed_document(s3, {"1": ["Dear Alex Jones,"]})
    ref = {"compressed": True, "s3_uri": f"s3://{WORKING}/somewhere/else.json"}
    with pytest.raises(Exception, match="NoSuchKey"):
        run_post_ocr({"document": ref, "argsMap": {}}, _clients(s3, vault), BUCKETS)
    assert len(_page_versions(s3)) == len(PAGE_FILES)


def test_a_failed_run_keeps_the_versions_an_earlier_run_pinned(aws, monkeypatch):
    """An earlier run's page artifacts are noncurrent versions its manifest pins
    for download_version; a reprocess put delete markers over them. The failed
    run removes what it wrote and leaves those, and the keys stay deleted."""
    import time
    from datetime import datetime, timedelta, timezone

    import pii_tokenize.service as service

    s3, vault, _ = aws
    key = f"{DOC}/pages/1/rawText.json"
    earlier = s3.put_object(Bucket=OUTPUT, Key=key, Body=b"earlier run")["VersionId"]
    s3.delete_object(Bucket=OUTPUT, Key=key)  # the reprocess purge
    # The sleeps put the start time strictly between the earlier run's versions and
    # this run's: S3 (and moto) stamp LastModified to the second, and the cleanup
    # tells the two apart only by that stamp.
    time.sleep(1.1)
    started = datetime.now(timezone.utc).isoformat()
    time.sleep(1.1)
    ref = _seed_document(s3, {"1": ["Dear Alex Jones,"]}, start_time=started)
    monkeypatch.setattr(service, "_CLOCK_ALLOWANCE", timedelta(0))

    def fail(**kwargs):
        raise RuntimeError("page rewrite failed")

    monkeypatch.setattr(service, "tokenize_page", fail)
    with pytest.raises(RuntimeError, match="page rewrite failed"):
        run_post_ocr(
            {"document": ref, "argsMap": {}},
            _clients(s3, vault, entities=[("Alex Jones", "NAME")]),
            BUCKETS,
        )
    listed = s3.list_objects_v2(Bucket=OUTPUT, Prefix=f"{DOC}/pages/")
    assert listed.get("KeyCount") == 0, "no current page artifact is left"
    pinned = s3.get_object(Bucket=OUTPUT, Key=key, VersionId=earlier)
    assert pinned["Body"].read() == b"earlier run"
    remaining = s3.list_object_versions(Bucket=OUTPUT, Prefix=f"{DOC}/pages/")
    assert [v["VersionId"] for v in remaining.get("Versions", [])] == [earlier]
    assert len(remaining.get("DeleteMarkers", [])) == 1


def test_with_no_start_time_every_version_and_marker_goes(aws, monkeypatch):
    """A document with no start time: earlier runs' versions cannot be told apart,
    so the cleanup removes them too, which is the safe direction."""
    import pii_tokenize.service as service

    s3, vault, _ = aws
    key = f"{DOC}/pages/1/rawText.json"
    s3.put_object(Bucket=OUTPUT, Key=key, Body=b"earlier run")
    s3.delete_object(Bucket=OUTPUT, Key=key)
    ref = _seed_document(s3, {"1": ["Dear Alex Jones,"]}, start_time=None)

    def fail(**kwargs):
        raise RuntimeError("page rewrite failed")

    monkeypatch.setattr(service, "tokenize_page", fail)
    with pytest.raises(RuntimeError, match="page rewrite failed"):
        run_post_ocr(
            {"document": ref, "argsMap": {}},
            _clients(s3, vault, entities=[("Alex Jones", "NAME")]),
            BUCKETS,
        )
    assert _page_versions(s3) == []


def test_a_current_version_older_than_the_start_is_still_removed(aws, monkeypatch):
    """A start time later than the artifacts cannot leave one readable."""
    import pii_tokenize.service as service

    s3, vault, _ = aws
    ref = _seed_document(
        s3, {"1": ["Dear Alex Jones,"]}, start_time="2999-01-01T00:00:00+00:00"
    )

    def fail(**kwargs):
        raise RuntimeError("page rewrite failed")

    monkeypatch.setattr(service, "tokenize_page", fail)
    with pytest.raises(RuntimeError, match="page rewrite failed"):
        run_post_ocr(
            {"document": ref, "argsMap": {}},
            _clients(s3, vault, entities=[("Alex Jones", "NAME")]),
            BUCKETS,
        )
    assert _page_versions(s3) == []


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


_RERUN = [{"type": "run_from", "start_at": "classification", "profile": "careful"}]


def _with_table(**over):
    table = {
        "id": "ocr-quality",
        "stage": "post_ocr",
        "order": 20,
        "rules": [{"id": "long", "actions": _RERUN}],
        **over,
    }
    return {**_GOOD_CONFIG, "routing": {"tables": [table]}}


@pytest.mark.parametrize(
    "over",
    [
        {},
        {"order": "20"},
        {"rules": [], "default_outcome": {"actions": _RERUN}},
    ],
)
def test_a_table_that_can_run_the_document_again_first_is_refused(over):
    problems = check_configuration({}, _with_table(**over), "arn:hook")
    assert len(problems) == 1 and "routing table ocr-quality" in problems[0], problems


@pytest.mark.parametrize(
    "over",
    [
        {"order": 100},
        {"order": None},
        {"enabled": False},
        {"stage": "post_classification"},
        {"rules": [{"id": "long", "enabled": False, "actions": _RERUN}]},
        {"rules": [{"id": "long", "actions": []}]},
    ],
)
def test_a_table_that_cannot_skip_the_tokenizer_is_not_refused(over):
    assert check_configuration({}, _with_table(**over), "arn:hook") == []


@pytest.mark.parametrize("own", [{}, {"routing": {"max_consecutive_placements": 2}}])
def test_the_tables_of_default_count_for_a_profile_that_stores_none(aws, own):
    s3, vault, config = aws
    ref = _seed_document(s3, {"1": ["x"]})
    config.put_item(Item=_config_item({**_GOOD_CONFIG, **own}))
    config.put_item(
        Item={**_config_item(_with_table()), "Configuration": "Config#default"}
    )
    with pytest.raises(RefusedConfiguration, match="routing table ocr-quality"):
        run_preprocessing({"document": ref}, _clients(s3, vault, config), "arn:hook")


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
