# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""`client.publish.build(ecr_repository=...)` and `client.publish.push_images`.

Two properties matter. When the publish would build no image (the checkout's
templates declare none in the digest form), the option must refuse **before**
anything is built, because otherwise a user waits through a full publish to learn
that nothing could be pushed. And when it builds them, the publisher pushes its
local layout before it uploads any template (``IDPPublisher.publish_image_layout``,
tested in ``test_image_publish.py``), ``build`` reports what it pushed, and a
failure is a failed publish whose message is the copier's (which names the call,
the resource and the remedy), not a stack trace.
"""

import shutil

import pytest
from test_oci_ecr import ACCOUNT, FIXTURE, REPO_NAME, FakeEcr

import idp_sdk.operations.publish as pub
from idp_sdk import IDPClient, ImagePushResult
from idp_sdk._core import oci_ecr
from idp_sdk.exceptions import (
    IDPConfigurationError,
    IDPProcessingError,
    IDPValidationError,
)

pytestmark = pytest.mark.unit


def pub_repo_root():
    from pathlib import Path

    return Path(__file__).resolve().parents[4]


REGION = "us-west-2"
REPO_URI = f"{ACCOUNT}.dkr.ecr.{REGION}.amazonaws.com/{REPO_NAME}"
A = "sha256:a7c7f6af0eda769cda7304874fe6f55d94fac5fc15737a01715b9fbd83fb94cf"
B = "sha256:44411c0170d0538a91da3aba1e7a04991930ddfef2e0e2f78e7c8d3fdd3d9cb5"


class RecordingPublisher:
    instances: list = []

    def __init__(self, verbose=False):
        self.headless = self.govcloud = None
        RecordingPublisher.instances.append(self)

    def run(self, args):
        self.args = args


@pytest.fixture
def publisher(monkeypatch):
    RecordingPublisher.instances = []
    monkeypatch.setattr("idp_sdk._core.publish.IDPPublisher", RecordingPublisher)
    return RecordingPublisher


@pytest.fixture
def source_tree(tmp_path):
    (tmp_path / ".aws-sam").mkdir()
    (tmp_path / ".aws-sam" / "idp-main.yaml").write_text("Resources: {}\n")
    (tmp_path / "VERSION").write_text("0.7.0\n")
    return tmp_path


@pytest.fixture
def with_layout(source_tree):
    """The layout where the publisher's image stage will write it."""
    shutil.copytree(FIXTURE, source_tree / pub.LOCAL_IMAGE_LAYOUT_DIR)
    return source_tree


@pytest.fixture
def fake_ecr(monkeypatch):
    fake = FakeEcr()
    monkeypatch.setattr(oci_ecr, "default_ecr_client", lambda region, workers=16: fake)
    return fake


@pytest.fixture
def images_built(monkeypatch):
    """A checkout whose templates declare images in the digest form."""
    monkeypatch.setattr(pub, "_digest_image_count", lambda source_dir: 2)


@pytest.fixture
def no_digest_images(monkeypatch):
    """A checkout whose templates declare no image in the digest form yet."""
    monkeypatch.setattr(pub, "_digest_image_count", lambda source_dir: 0)


class TestBuildGate:
    def test_refused_before_anything_is_built_when_no_image_would_be(
        self, source_tree, publisher, no_digest_images, aws_credentials
    ):
        with pytest.raises(IDPConfigurationError, match="nothing to push") as caught:
            IDPClient(region=REGION).publish.build(
                source_dir=str(source_tree), bucket="b", ecr_repository=REPO_URI
            )

        assert RecordingPublisher.instances == []
        assert pub.LOCAL_IMAGE_LAYOUT_DIR in str(caught.value)

    def test_the_publish_builds_the_layout(self):
        """The image build stage writes the layout; the gate is open."""
        assert pub.PUBLISH_BUILDS_IMAGE_LAYOUT is True

    def test_the_layout_path_is_the_one_the_publisher_writes(self):
        from idp_sdk._core import publish as core

        assert pub.LOCAL_IMAGE_LAYOUT_DIR == core.IMAGE_LAYOUT_DIR

    def test_an_unreadable_inventory_is_refused_before_anything_is_built(
        self, source_tree, publisher, aws_credentials
    ):
        # No scripts/image_inventory.py in this checkout.
        with pytest.raises(IDPConfigurationError, match="image_inventory.py"):
            IDPClient(region=REGION).publish.build(
                source_dir=str(source_tree), bucket="b", ecr_repository=REPO_URI
            )
        assert RecordingPublisher.instances == []

    def test_the_real_inventory_is_counted(self):
        """This checkout's templates are still being converted; the count is read."""
        assert pub._digest_image_count(str(pub_repo_root())) >= 0

    def test_an_invalid_uri_is_refused_before_the_gate(
        self, source_tree, publisher, aws_credentials
    ):
        with pytest.raises(IDPConfigurationError, match="tag or digest"):
            IDPClient(region=REGION).publish.build(
                source_dir=str(source_tree),
                bucket="b",
                ecr_repository=f"{REPO_URI}:latest",
            )

    def test_a_repository_in_another_region_is_refused(
        self, source_tree, publisher, images_built, aws_credentials
    ):
        with pytest.raises(
            IDPConfigurationError, match="us-west-2, but this run is for us-east-1"
        ):
            IDPClient(region="us-east-1").publish.build(
                source_dir=str(source_tree), bucket="b", ecr_repository=REPO_URI
            )

        assert RecordingPublisher.instances == []

    def test_without_the_option_nothing_is_pushed(
        self, source_tree, publisher, aws_credentials
    ):
        result = IDPClient(region=REGION).publish.build(
            source_dir=str(source_tree), bucket="b"
        )

        assert result.success and result.image_push is None


class TestBuildPushes:
    """The publisher pushes, before any template is uploaded; ``build`` reports it."""

    def test_the_option_reaches_the_publisher_and_its_push_is_reported(
        self, with_layout, publisher, images_built, fake_ecr, aws_credentials
    ):
        pushed = oci_ecr.copy_layout(
            oci_ecr.DirSource(str(FIXTURE)),
            REPO_URI,
            expected_region=REGION,
            ecr_client=fake_ecr,
        )

        def run(self, args):
            self.args = args
            self.image_push = pushed

        publisher.run = run
        result = IDPClient(region=REGION).publish.build(
            source_dir=str(with_layout), bucket="b", ecr_repository=REPO_URI
        )

        assert result.success, result.error
        args = RecordingPublisher.instances[0].args
        assert args[args.index("--ecr-repository") + 1] == REPO_URI
        push = result.image_push
        assert isinstance(push, ImagePushResult)
        assert push.images == {"fn-a": f"{REPO_URI}@{A}", "fn-b": f"{REPO_URI}@{B}"}
        assert (push.images_put, push.verified, push.blobs_uploaded) == (2, 2, 4)
        assert push.untagged == []
        assert set(fake_ecr.images) == {A, B}

    def test_without_the_option_no_flag_reaches_the_publisher(
        self, source_tree, publisher, aws_credentials
    ):
        IDPClient(region=REGION).publish.build(source_dir=str(source_tree), bucket="b")

        assert "--ecr-repository" not in RecordingPublisher.instances[0].args

    def test_a_failed_push_fails_the_publish_with_the_publishers_reason(
        self, source_tree, publisher, images_built, aws_credentials
    ):
        def run(self, args):
            self.fatal_error = f"Pushing images to {REPO_URI} failed: KMS refused"
            raise SystemExit(1)

        publisher.run = run
        result = IDPClient(region=REGION).publish.build(
            source_dir=str(source_tree), bucket="b", ecr_repository=REPO_URI
        )

        assert result.success is False
        assert result.error == f"Pushing images to {REPO_URI} failed: KMS refused"
        assert result.template_url is None  # nothing after the push was published


class TestPushImages:
    def test_a_second_push_uploads_nothing(
        self, with_layout, fake_ecr, aws_credentials
    ):
        client = IDPClient(region=REGION)
        client.publish.push_images(REPO_URI, source_dir=str(with_layout))

        again = client.publish.push_images(REPO_URI, source_dir=str(with_layout))

        assert (again.blobs_uploaded, again.images_put, again.images_present) == (
            0,
            0,
            2,
        )

    def test_an_explicit_layout_dir(self, tmp_path, fake_ecr, aws_credentials):
        result = IDPClient(region=REGION).publish.push_images(
            REPO_URI, layout_dir=str(FIXTURE)
        )
        assert result.verified == 2

    @pytest.mark.parametrize(
        "error, sdk_error, text",
        [
            (
                oci_ecr.KmsAccessError(
                    "PutImage", "repo", "KmsException", "disabled", "key policy"
                ),
                IDPProcessingError,
                "key policy",
            ),
            (
                oci_ecr.AccessDeniedError(
                    "PutImage", "repo", "AccessDeniedException", "no", "Grant"
                ),
                IDPProcessingError,
                "Grant",
            ),
            (
                oci_ecr.RepositoryNotFoundError(
                    "ListImages", "repo", "RepositoryNotFoundException", "no", ""
                ),
                IDPConfigurationError,
                "ListImages",
            ),
            (
                oci_ecr.DigestMismatchError(A, B, "ECR PutImage"),
                IDPValidationError,
                "digest mismatch",
            ),
            (oci_ecr.LayoutError("bad layout"), IDPValidationError, "bad layout"),
        ],
    )
    def test_copier_errors_map_onto_sdk_errors(
        self, with_layout, monkeypatch, aws_credentials, error, sdk_error, text
    ):
        def fail(*args, **kwargs):
            raise error

        monkeypatch.setattr(oci_ecr, "copy_layout", fail)
        monkeypatch.setattr(
            oci_ecr, "default_ecr_client", lambda region, workers=16: None
        )

        with pytest.raises(sdk_error, match=text):
            IDPClient(region=REGION).publish.push_images(
                REPO_URI, source_dir=str(with_layout)
            )


def test_an_unexpected_exception_in_the_push_is_still_a_failed_push(
    with_layout, monkeypatch, aws_credentials
):
    def fail(*args, **kwargs):
        raise KeyError("imageId")

    monkeypatch.setattr(oci_ecr, "copy_layout", fail)
    monkeypatch.setattr(oci_ecr, "default_ecr_client", lambda region, workers=16: None)

    with pytest.raises(IDPProcessingError, match="KeyError"):
        IDPClient(region=REGION).publish.push_images(
            REPO_URI, source_dir=str(with_layout)
        )
