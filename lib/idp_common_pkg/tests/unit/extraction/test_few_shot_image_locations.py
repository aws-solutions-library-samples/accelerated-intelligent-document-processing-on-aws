# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Where a few-shot example's image path may be read from.

An example's ``x-aws-idp-image-path`` (or legacy ``imagePath``) is part of a
configuration profile, so its images are read from where configuration lives: the
deployment's Configuration bucket. ``_get_image_files_from_path`` is the one
resolver every reader goes through (classification and extraction examples, and
the embeddings labeler), and it checks the bucket and the key before anything is
listed or read:

* an ``s3://`` path in another bucket is refused;
* a key or folder that is empty or not a canonical relative path is refused;
* a ``ROOT_DIR`` path that leaves ``ROOT_DIR`` is refused;
* inside a Lambda function with no Configuration bucket, every ``s3://`` path is
  refused.

A refused path degrades to a text-only example, as an unreadable one already does.
"""

from unittest.mock import patch

import pytest

from idp_common.utils.few_shot_example_builder import (
    ExampleImageLocationRefused,
    _get_image_files_from_path,
    build_few_shot_extraction_examples_content,
)

pytestmark = pytest.mark.unit

CONFIG_BUCKET = "config-bucket"


@pytest.fixture
def deployed(monkeypatch):
    monkeypatch.setenv("CONFIGURATION_BUCKET", CONFIG_BUCKET)
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "extraction")
    monkeypatch.delenv("ROOT_DIR", raising=False)


@pytest.fixture
def listing():
    with patch(
        "idp_common.s3.list_images_from_path",
        return_value=[f"s3://{CONFIG_BUCKET}/examples/a.png"],
    ) as listed:
        yield listed


class TestTheConfigurationBucketIsTheOnlyS3Location:
    @pytest.mark.parametrize(
        "path",
        [
            "s3://input-bucket/customer-a/statement.png",
            "s3://output-bucket/customer-a/pages/",
            "s3://config-bucket-2/examples/a.png",
            "s3://config-bucke/examples/a.png",
        ],
    )
    def test_another_bucket_is_refused_before_anything_is_listed(
        self, deployed, listing, path
    ):
        with pytest.raises(ExampleImageLocationRefused):
            _get_image_files_from_path(path)
        listing.assert_not_called()

    @pytest.mark.parametrize(
        "path",
        [
            f"s3://{CONFIG_BUCKET}/",
            f"s3://{CONFIG_BUCKET}",
            f"s3://{CONFIG_BUCKET}/a/../b/",
            f"s3://{CONFIG_BUCKET}//examples/",
        ],
    )
    def test_a_whole_bucket_or_a_non_canonical_key_is_refused(
        self, deployed, listing, path
    ):
        with pytest.raises(ExampleImageLocationRefused):
            _get_image_files_from_path(path)
        listing.assert_not_called()

    def test_a_file_in_the_configuration_bucket_is_read(self, deployed, listing):
        path = f"s3://{CONFIG_BUCKET}/config_library/unified/x/example-images/a.jpg"
        assert _get_image_files_from_path(path) == [path]

    def test_a_folder_in_the_configuration_bucket_is_listed(self, deployed, listing):
        path = f"s3://{CONFIG_BUCKET}/examples/"
        assert _get_image_files_from_path(path) == [
            f"s3://{CONFIG_BUCKET}/examples/a.png"
        ]
        listing.assert_called_once_with(path)

    def test_a_relative_key_is_a_key_in_the_configuration_bucket(
        self, deployed, listing
    ):
        assert _get_image_files_from_path("examples/a.jpg") == [
            f"s3://{CONFIG_BUCKET}/examples/a.jpg"
        ]

    @pytest.mark.parametrize("path", ["../examples/a.jpg", "/examples/a.jpg", ""])
    def test_a_relative_key_that_is_not_canonical_is_refused(
        self, deployed, listing, path
    ):
        with pytest.raises(ExampleImageLocationRefused):
            _get_image_files_from_path(path)
        listing.assert_not_called()

    def test_a_lambda_with_no_configuration_bucket_reads_no_s3_path(
        self, monkeypatch, listing
    ):
        monkeypatch.delenv("CONFIGURATION_BUCKET", raising=False)
        monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "extraction")
        with pytest.raises(ExampleImageLocationRefused):
            _get_image_files_from_path("s3://any-bucket/examples/a.png")

    def test_a_local_run_reads_an_s3_path_with_the_callers_credentials(
        self, monkeypatch
    ):
        monkeypatch.delenv("CONFIGURATION_BUCKET", raising=False)
        monkeypatch.delenv("AWS_LAMBDA_FUNCTION_NAME", raising=False)
        assert _get_image_files_from_path("s3://my-bucket/examples/a.png") == [
            "s3://my-bucket/examples/a.png"
        ]


class TestALocalPathStaysInsideRootDir:
    @pytest.fixture
    def root(self, tmp_path, monkeypatch):
        monkeypatch.delenv("CONFIGURATION_BUCKET", raising=False)
        monkeypatch.delenv("AWS_LAMBDA_FUNCTION_NAME", raising=False)
        inside = tmp_path / "root"
        (inside / "examples").mkdir(parents=True)
        (inside / "examples" / "a.png").write_bytes(b"x")
        (tmp_path / "outside.png").write_bytes(b"x")
        monkeypatch.setenv("ROOT_DIR", str(inside))
        return inside

    def test_a_file_inside_root_dir_is_read(self, root):
        assert _get_image_files_from_path("examples/a.png") == [
            str(root / "examples" / "a.png")
        ]

    @pytest.mark.parametrize("path", ["../outside.png", "examples/../../outside.png"])
    def test_a_path_that_climbs_out_is_refused(self, root, path):
        with pytest.raises(ExampleImageLocationRefused):
            _get_image_files_from_path(path)

    def test_an_absolute_path_is_refused(self, root, tmp_path):
        with pytest.raises(ExampleImageLocationRefused):
            _get_image_files_from_path(str(tmp_path / "outside.png"))


class TestARefusedPathIsATextOnlyExample:
    def test_the_example_keeps_its_text_and_no_image_is_read(self, deployed, caplog):
        target_class = {
            "$id": "Statement",
            "x-aws-idp-document-type": "Statement",
            "type": "object",
            "properties": {},
            "x-aws-idp-examples": [
                {
                    "name": "e",
                    "x-aws-idp-attributes-prompt": "expected attributes are: {}",
                    "x-aws-idp-image-path": "s3://input-bucket/other/doc.png",
                }
            ],
        }
        with patch("idp_common.s3.get_binary_content") as read:
            with caplog.at_level("WARNING"):
                content = build_few_shot_extraction_examples_content(target_class)

        assert content == [{"text": "expected attributes are: {}"}]
        read.assert_not_called()
        assert "without images" in caplog.text
