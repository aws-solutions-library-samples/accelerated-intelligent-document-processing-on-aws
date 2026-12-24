# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A document's review data is read only by the roles that review.

The review status object, every saved reviewer draft and the base copies a review
keeps are stored in the Output bucket under ``<ObjectKey>/review/``, beside the
document's processing outputs. The operations that serve them (``getReviewItem`` and
the review-queue reads) admit Admin, Reviewer and Annotator, so the object-read path
admits the same groups for those objects and refuses everyone else, whatever their
configuration-profile scope. Driven through the handler against moto, reusing the
fixture of ``test_document_scope.py``.
"""

from __future__ import annotations

import pytest
from test_document_scope import (  # noqa: F401 - `resolver` is a fixture
    BASELINE_BUCKET,
    MINE,
    OUTPUT_BUCKET,
    UNSCOPED_EMAIL,
    _event,
    _page_key,
    resolver,
)

CYCLE = "0123456789abcdef01234"
DRAFT = f"{MINE}/review/drafts/{CYCLE}/1/000001.json"
STATUS = f"{MINE}/review/status.json"
BASE = f"{MINE}/review/base/{CYCLE}/1.json"
CASE_RESULT = f"cases/case-1/step-1/review/result-{CYCLE}.json"
# A document whose own key has a `review` folder in it: its pages are not review data.
FOLDER_DOC = "team/review/letter.pdf"
# A document stored beneath MINE's review prefix: it must not make MINE's drafts
# readable by becoming their longest tracked owner.
NESTED_DOC = f"{MINE}/review/drafts/{CYCLE}/1"

REVIEW_KEYS = [DRAFT, STATUS, BASE, CASE_RESULT]


@pytest.fixture
def review_data(resolver):  # noqa: F811 - the imported fixture
    index, s3, tracking, _users = resolver
    for key in REVIEW_KEYS:
        s3.put_object(Bucket=OUTPUT_BUCKET, Key=key, Body=b'{"EmployeeName": "x"}')
    # copyToBaseline copies a document's whole output prefix, review data included.
    s3.put_object(Bucket=BASELINE_BUCKET, Key=DRAFT, Body=b'{"EmployeeName": "x"}')
    s3.put_object(Bucket=OUTPUT_BUCKET, Key=_page_key(FOLDER_DOC), Body=b"\xff\xd8")
    tracking.put_item(
        Item={"PK": f"doc#{FOLDER_DOC}", "SK": "none", "ObjectKey": FOLDER_DOC}
    )
    return index, tracking


def _uri(key):
    return f"s3://{OUTPUT_BUCKET}/{key}"


@pytest.mark.unit
@pytest.mark.parametrize("key", REVIEW_KEYS)
@pytest.mark.parametrize("groups", [("Viewer",), ("Author",)])
@pytest.mark.parametrize(
    "field", ["getFileContents", "getFilePresignedUrl", "getFilePresignedUrls"]
)
def test_review_data_is_refused_to_a_role_that_does_not_review(
    review_data, key, groups, field
):
    index, _tracking = review_data
    uris = [_uri(key)] if field == "getFilePresignedUrls" else _uri(key)
    with pytest.raises(index.s3_targets.ResourceAccessDenied) as refused:
        index.handler(_event(field, uris, email=UNSCOPED_EMAIL, groups=groups), None)
    assert str(refused.value) == index.document_scope.REFUSAL


@pytest.mark.unit
@pytest.mark.parametrize("groups", [("Admin",), ("Reviewer",), ("Annotator",)])
def test_a_reviewing_role_reads_review_data(review_data, groups):
    index, _tracking = review_data
    result = index.handler(
        _event(
            "getFilePresignedUrls",
            [_uri(key) for key in REVIEW_KEYS],
            email=UNSCOPED_EMAIL,
            groups=groups,
        ),
        None,
    )
    assert len(result["results"]) == len(REVIEW_KEYS)


@pytest.mark.unit
def test_one_review_object_refuses_the_whole_batch(review_data):
    index, _tracking = review_data
    with pytest.raises(index.s3_targets.ResourceAccessDenied):
        index.handler(
            _event(
                "getFilePresignedUrls",
                [_uri(_page_key(MINE)), _uri(DRAFT)],
                email=UNSCOPED_EMAIL,
                groups=("Author",),
            ),
            None,
        )


@pytest.mark.unit
@pytest.mark.parametrize("groups", [("Viewer",), ("Author",)])
def test_a_documents_own_outputs_stay_readable(review_data, groups):
    index, _tracking = review_data
    result = index.handler(
        _event(
            "getFilePresignedUrls",
            [_uri(_page_key(MINE)), _uri(_page_key(FOLDER_DOC))],
            email=UNSCOPED_EMAIL,
            groups=groups,
        ),
        None,
    )
    assert len(result["results"]) == 2


@pytest.mark.unit
def test_a_document_stored_under_a_review_prefix_does_not_unlock_it(review_data):
    index, tracking = review_data
    tracking.put_item(
        Item={"PK": f"doc#{NESTED_DOC}", "SK": "none", "ObjectKey": NESTED_DOC}
    )
    with pytest.raises(index.s3_targets.ResourceAccessDenied):
        index.handler(
            _event("getFileContents", _uri(DRAFT), email=UNSCOPED_EMAIL), None
        )


@pytest.mark.unit
def test_review_parents_are_only_output_bucket_review_segments():
    import document_scope

    def parents(key, bucket=OUTPUT_BUCKET):
        return document_scope.review_artifact_parents(
            bucket, key, output_bucket=OUTPUT_BUCKET
        )

    assert parents(DRAFT) == [MINE]
    assert parents(CASE_RESULT) == ["cases/case-1/step-1"]
    assert parents("review/letter.pdf/pages/1/image.jpg") == []
    assert parents(f"{MINE}/review") == []
    assert parents(DRAFT, bucket="another-bucket") == []


@pytest.mark.unit
@pytest.mark.parametrize(
    "event", [None, {}, {"identity": None}, {"identity": {"claims": None}}]
)
def test_a_missing_identity_holds_no_review_group(event):
    import document_scope

    assert document_scope.may_read_review_data(event) is False


@pytest.mark.unit
@pytest.mark.parametrize("groups", [("Viewer",), ("Author",)])
def test_a_baseline_copy_of_review_data_is_refused_too(review_data, groups):
    index, _tracking = review_data
    with pytest.raises(index.s3_targets.ResourceAccessDenied):
        index.handler(
            _event(
                "getFileContents",
                f"s3://{BASELINE_BUCKET}/{DRAFT}",
                email=UNSCOPED_EMAIL,
                groups=groups,
            ),
            None,
        )


@pytest.mark.unit
def test_a_review_folder_inside_a_tracked_documents_outputs_is_not_review_data(
    review_data,
):
    """`x.pdf` is tracked and `x.pdf/a` is not, so `x.pdf/a/review/...` is a folder
    inside `x.pdf`'s outputs rather than review data: `x.pdf`'s own review data is
    at `x.pdf/review/`, and no tracked document has a review prefix the key is
    under. The refusal for a key with no tracked owner at all is the case-result
    case above."""
    index, _tracking = review_data
    key = f"{MINE}/a/review/notes.json"
    __import__("boto3").client("s3", region_name="us-east-1").put_object(
        Bucket=OUTPUT_BUCKET, Key=key, Body=b"{}"
    )
    result = index.handler(
        _event("getFileContents", _uri(key), email=UNSCOPED_EMAIL), None
    )
    assert "content" in result


@pytest.mark.unit
def test_the_review_segment_is_the_librarys():
    import document_scope

    from idp_common.document_versions import REVIEW_PREFIX_SEGMENT

    assert document_scope._REVIEW_SEGMENT == REVIEW_PREFIX_SEGMENT
