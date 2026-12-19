# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Publishing the image layout and stamping the digests (``idp_sdk/_core/image_publish``).

What is pinned, and why each one matters:

* **The upload** puts every blob a stack's image bootstrap reads under
  ``<prefix>/<version>/images/`` and ``images.json`` last, and a second upload of
  the same layout puts nothing. The S3 side is ``moto``, so what landed is read
  back rather than inferred from calls; the order is read from a recording client.
* **Stamping** resolves every ``<IMAGE_DIGEST:key>`` and refuses a key that no
  built image has, because a function whose ``ImageUri`` names nothing cannot be
  created, and CloudFormation finds that out only after creating everything else.
* **The token gate** refuses an upload while any publish token survives, in the
  main template, a nested copy, an extension template and a transformed one.
* **The publisher** builds only what it publishes, leaves out an extension whose
  image it left out instead of publishing a template it cannot stamp, pushes to
  ``--ecr-repository`` before it uploads anything, and fails when an image it
  built is stamped nowhere.
"""

from __future__ import annotations

import io
import json
import shutil
from pathlib import Path

import boto3
import pytest
from moto import mock_aws
from rich.console import Console
from test_oci_ecr import ACCOUNT, FIXTURE, REPO_NAME, FakeEcr
from test_publish_layers_and_validation import (
    _NESTED_STACK,
    _main_template_tree,
    _sam_stub,
    _write,
)

from idp_sdk._core import image_publish, oci_ecr
from idp_sdk._core import publish as publish_mod
from idp_sdk._core.cfn_yaml import load_cfn_yaml
from idp_sdk._core.images import ImageSpec
from idp_sdk._core.publish import IDPPublisher
from idp_sdk.operations import publish as operations

pytestmark = pytest.mark.unit

REGION = "us-west-2"
BUCKET = "artifacts-us-west-2"
PREFIX_AND_VERSION = "idp/0.7.0"
REPO_URI = f"{ACCOUNT}.dkr.ecr.{REGION}.amazonaws.com/{REPO_NAME}"
DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64
FIXTURE_RECORDS = json.loads((FIXTURE / "images.json").read_text())["images"]


def _blob_keys(s3):
    found = s3.list_objects_v2(Bucket=BUCKET, Prefix=f"{PREFIX_AND_VERSION}/images/")
    return sorted(o["Key"] for o in found.get("Contents", []))


def _all_blobs():
    blobs = set()
    for record in FIXTURE_RECORDS:
        blobs.add(record["digest"])
        manifest = json.loads(
            (FIXTURE / "blobs" / "sha256" / record["digest"][7:]).read_bytes()
        )
        blobs.add(manifest["config"]["digest"])
        blobs.update(layer["digest"] for layer in manifest["layers"])
    return blobs


def _key(digest):
    return f"{PREFIX_AND_VERSION}/images/blobs/sha256/{digest[7:]}"


FIXTURE_SHA256 = image_publish.file_sha256(FIXTURE / "images.json")
IMAGES_JSON_KEY = f"{PREFIX_AND_VERSION}/images/images.json"
CONTENT_KEY = f"{PREFIX_AND_VERSION}/images/manifests/sha256-{FIXTURE_SHA256}.json"


@pytest.fixture
def s3(aws_credentials):
    with mock_aws():
        client = boto3.client("s3", region_name=REGION)
        client.create_bucket(
            Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION}
        )
        yield client


class _Recording:
    """An S3 client that records the keys it writes, in order, and forwards."""

    def __init__(self, inner):
        self.inner = inner
        self.writes = []

    def upload_file(self, path, bucket, key, **kwargs):
        self.writes.append(key)
        return self.inner.upload_file(path, bucket, key, **kwargs)

    def put_object(self, **kwargs):
        self.writes.append(kwargs["Key"])
        return self.inner.put_object(**kwargs)

    def __getattr__(self, name):
        return getattr(self.inner, name)


# --------------------------------------------------------------------------- #
# Upload
# --------------------------------------------------------------------------- #


def test_the_layout_lands_where_the_bootstrap_reads_it_and_images_json_last(s3):
    recording = _Recording(s3)
    result = image_publish.upload_layout(
        recording, BUCKET, PREFIX_AND_VERSION, FIXTURE, workers=1
    )

    expected = sorted([_key(d) for d in _all_blobs()] + [IMAGES_JSON_KEY, CONTENT_KEY])
    assert _blob_keys(s3) == expected
    assert recording.writes[-2:] == [CONTENT_KEY, IMAGES_JSON_KEY]
    assert result.images_json_key == "idp/0.7.0/images/images.json"
    assert result.manifest_sha256 == FIXTURE_SHA256
    assert (result.blobs_uploaded, result.blobs_total) == (len(_all_blobs()),) * 2
    assert result.manifest_uploaded is True
    assert result.content_manifest_uploaded is True
    # Byte for byte, so the bootstrap's digest checks hold.
    for digest in _all_blobs():
        body = s3.get_object(Bucket=BUCKET, Key=_key(digest))["Body"].read()
        assert image_publish.hashlib.sha256(body).hexdigest() == digest[7:]


def test_a_second_upload_of_the_same_layout_uploads_nothing(s3):
    image_publish.upload_layout(s3, BUCKET, PREFIX_AND_VERSION, FIXTURE)
    recording = _Recording(s3)

    again = image_publish.upload_layout(recording, BUCKET, PREFIX_AND_VERSION, FIXTURE)

    assert recording.writes == []
    assert (again.blobs_uploaded, again.bytes_uploaded) == (0, 0)
    assert again.manifest_uploaded is False
    assert again.content_manifest_uploaded is False
    assert again.manifest_key == CONTENT_KEY


def test_a_blob_of_the_wrong_size_is_replaced(s3):
    image_publish.upload_layout(s3, BUCKET, PREFIX_AND_VERSION, FIXTURE)
    digest = FIXTURE_RECORDS[0]["digest"]
    s3.put_object(Bucket=BUCKET, Key=_key(digest), Body=b"truncated")

    again = image_publish.upload_layout(s3, BUCKET, PREFIX_AND_VERSION, FIXTURE)

    assert again.blobs_uploaded == 1
    body = s3.get_object(Bucket=BUCKET, Key=_key(digest))["Body"].read()
    assert body == (FIXTURE / "blobs" / "sha256" / digest[7:]).read_bytes()


def test_a_changed_images_json_is_rewritten(s3, tmp_path):
    layout = tmp_path / "oci"
    shutil.copytree(FIXTURE, layout)
    image_publish.upload_layout(s3, BUCKET, PREFIX_AND_VERSION, layout)
    data = json.loads((layout / "images.json").read_text())
    data["images"] = data["images"][:1]
    (layout / "images.json").write_text(json.dumps(data))

    again = image_publish.upload_layout(s3, BUCKET, PREFIX_AND_VERSION, layout)

    assert again.manifest_uploaded is True
    for key in (again.images_json_key, again.manifest_key):
        published = s3.get_object(Bucket=BUCKET, Key=key)["Body"].read()
        assert published == (layout / "images.json").read_bytes()


def test_manifests_only_uploads_what_verify_mode_reads(s3):
    result = image_publish.upload_layout(
        s3, BUCKET, PREFIX_AND_VERSION, FIXTURE, manifests_only=True
    )

    expected = sorted(
        [_key(r["digest"]) for r in FIXTURE_RECORDS] + [IMAGES_JSON_KEY, CONTENT_KEY]
    )
    assert _blob_keys(s3) == expected
    assert result.manifests_only and result.blobs_total == len(FIXTURE_RECORDS)
    # The bootstrap's verify mode reads exactly these through its S3 source.
    prefix, name = oci_ecr.split_manifest_key(result.manifest_key)
    source = oci_ecr.S3Source(BUCKET, prefix, s3_client=s3, manifest_name=name)
    assert len(oci_ecr.load_images_manifest(source, result.manifest_sha256)) == 2


def test_the_content_key_is_a_function_of_the_hash_the_bootstrap_reads_back():
    key = image_publish.content_manifest_key("idp/0.7.0/", "sha256:" + "B" * 64)

    assert key == f"idp/0.7.0/images/manifests/sha256-{'b' * 64}.json"
    assert oci_ecr.split_manifest_key(key) == (
        "idp/0.7.0/images",
        f"manifests/sha256-{'b' * 64}.json",
    )
    with pytest.raises(image_publish.ImagePublishError, match="not a SHA-256"):
        image_publish.content_manifest_key("idp/0.7.0", "abc")


def test_the_content_addressed_list_goes_up_only_after_every_blob(s3):
    """Each time the content-addressed key is written, every blob it names is there."""
    seen = []

    class Checking(_Recording):
        def put_object(self, **kwargs):
            if kwargs["Key"] == CONTENT_KEY:
                seen.append(set(_blob_keys(self.inner)))
            return super().put_object(**kwargs)

    image_publish.upload_layout(
        Checking(s3), BUCKET, PREFIX_AND_VERSION, FIXTURE, workers=4
    )

    every_blob = {_key(d) for d in _all_blobs()}
    assert seen and all(every_blob <= present for present in seen)


def test_a_republish_with_another_list_leaves_the_earlier_content_key_intact(
    s3, tmp_path
):
    """images.json is replaced; the key a deploying stack was stamped with is not."""
    layout = tmp_path / "oci"
    shutil.copytree(FIXTURE, layout)
    first = image_publish.upload_layout(s3, BUCKET, PREFIX_AND_VERSION, layout)
    data = json.loads((layout / "images.json").read_text())
    data["images"] = data["images"][:1]
    (layout / "images.json").write_text(json.dumps(data))

    second = image_publish.upload_layout(s3, BUCKET, PREFIX_AND_VERSION, layout)

    assert second.manifest_key != first.manifest_key
    assert second.images_json_key == first.images_json_key
    assert second.content_manifest_uploaded and second.manifest_uploaded
    earlier = s3.get_object(Bucket=BUCKET, Key=first.manifest_key)["Body"].read()
    assert earlier == (FIXTURE / "images.json").read_bytes()
    latest = s3.get_object(Bucket=BUCKET, Key=second.images_json_key)["Body"].read()
    assert latest == (layout / "images.json").read_bytes()


def test_a_missing_blob_is_refused_before_anything_is_uploaded(s3, tmp_path):
    layout = tmp_path / "oci"
    shutil.copytree(FIXTURE, layout)
    manifest = json.loads(
        (layout / "blobs" / "sha256" / FIXTURE_RECORDS[1]["digest"][7:]).read_bytes()
    )
    (layout / "blobs" / "sha256" / manifest["config"]["digest"][7:]).unlink()

    with pytest.raises(image_publish.ImagePublishError, match="is missing from"):
        image_publish.upload_layout(s3, BUCKET, PREFIX_AND_VERSION, layout)
    assert _blob_keys(s3) == []


@pytest.mark.parametrize(
    "records, match",
    [
        ([{"key": "a", "digest": DIGEST_A}, {"key": "a", "digest": DIGEST_B}], "twice"),
        ([{"key": "a", "digest": "sha256:short"}], "no sha256 digest"),
        ([{"digest": DIGEST_A}], "no key"),
    ],
)
def test_a_malformed_image_list_is_refused(records, match):
    with pytest.raises(image_publish.ImagePublishError, match=match):
        image_publish.image_digests(records)


def test_an_unreadable_images_json_is_refused(tmp_path):
    (tmp_path / "images.json").write_text("{not json")
    with pytest.raises(image_publish.ImagePublishError, match="cannot read"):
        image_publish.read_records(tmp_path)
    (tmp_path / "images.json").write_text("{}")
    with pytest.raises(image_publish.ImagePublishError, match="no image list"):
        image_publish.read_records(tmp_path)


# --------------------------------------------------------------------------- #
# Stamping and the token gate
# --------------------------------------------------------------------------- #


def test_every_token_is_replaced_by_its_digest_and_the_keys_are_recorded():
    text = (
        'ImageUri: !Sub "${ImageRepositoryUri}@<IMAGE_DIGEST:api-handler>"\n'
        "Description: dmn-engine <IMAGE_DIGEST:dmn-engine>, tracing\n"
    )
    stamped, used = image_publish.stamp_image_digests(
        text, {"api-handler": DIGEST_A, "dmn-engine": DIGEST_B}
    )

    assert stamped == (
        f'ImageUri: !Sub "${{ImageRepositoryUri}}@{DIGEST_A}"\n'
        f"Description: dmn-engine {DIGEST_B}, tracing\n"
    )
    assert used == {"api-handler", "dmn-engine"}
    assert image_publish.unresolved_tokens(stamped) == []


def test_an_extension_template_is_stamped_from_its_own_scope():
    stamped, used = image_publish.stamp_image_digests(
        "x@<IMAGE_DIGEST:hook>",
        {"hook": DIGEST_A, "pii-anonymizer/hook": DIGEST_B},
        scope="pii-anonymizer",
    )
    assert stamped == f"x@{DIGEST_B}" and used == {"pii-anonymizer/hook"}


def test_a_token_naming_no_built_image_is_refused_with_every_key():
    with pytest.raises(image_publish.ImagePublishError) as error:
        image_publish.stamp_image_digests(
            "<IMAGE_DIGEST:b> <IMAGE_DIGEST:a> <IMAGE_DIGEST:kept>",
            {"kept": DIGEST_A},
            where="the main template",
        )
    assert "the main template names images this publish did not build: a, b" in str(
        error.value
    )


@pytest.mark.parametrize(
    "token",
    [
        "<IMAGE_DIGEST:api-handler>",
        "<IMAGE_DIGEST:>",
        "<ARTIFACT_BUCKET_TOKEN>",
        "<docsplit_testset_deployer_HASH_TOKEN>",
        "<IMAGES_MANIFEST_KEY_TOKEN>",
        "<VERSION>",
        "<BUILD_DATE_TIME>",
        "<PUBLIC_SAMPLE_UDOP_MODEL>",
    ],
)
def test_every_kind_of_publish_token_is_found(token):
    with pytest.raises(image_publish.UnresolvedTokenError, match="still holds"):
        image_publish.refuse_unresolved_tokens(f"a: '{token}'\n", "t.yaml")


def test_html_and_comparisons_in_a_template_are_not_tokens():
    text = "<p><em>Stack: x, v1.0, now</em></p> a <b> if x < 10 and y > 2 <br/>\n"
    assert image_publish.unresolved_tokens(text) == []


def test_the_refusal_names_at_most_ten_tokens():
    text = " ".join(f"<T{i}_TOKEN>" for i in range(12))
    with pytest.raises(image_publish.UnresolvedTokenError, match="and 2 more"):
        image_publish.refuse_unresolved_tokens(text, "t.yaml")


def test_unused_images_are_named():
    assert image_publish.unused_images({"a": DIGEST_A, "b": DIGEST_B}, ["a"]) == ["b"]


# --------------------------------------------------------------------------- #
# The publisher
# --------------------------------------------------------------------------- #


def _publisher(s3=None):
    pub = IDPPublisher(verbose=False)
    pub.console = Console(file=io.StringIO(), width=300, no_color=True)
    pub.bucket = BUCKET
    pub.region = REGION
    pub.prefix = "idp"
    pub.version = "0.7.0"
    pub.prefix_and_version = PREFIX_AND_VERSION
    pub.main_template = "idp-main.yaml"
    pub.s3_client = s3
    return pub


def _text(pub):
    return pub.console.file.getvalue()


@pytest.fixture
def layout_dir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    shutil.copytree(FIXTURE, tmp_path / publish_mod.IMAGE_LAYOUT_DIR)
    return tmp_path


def test_the_publisher_uploads_the_layout_and_names_it_in_the_bootstrap(s3, layout_dir):
    pub = _publisher(s3)
    result = pub.publish_image_layout()

    assert result.blobs_uploaded == len(_all_blobs())
    tokens = pub.image_bootstrap_replacements()
    assert tokens["<IMAGES_MANIFEST_KEY_TOKEN>"] == CONTENT_KEY
    assert tokens["<IMAGES_MANIFEST_SHA256_TOKEN>"] == FIXTURE_SHA256
    assert pub.image_digests == {r["key"]: r["digest"] for r in FIXTURE_RECORDS}


def test_with_no_image_the_bootstrap_names_no_manifest(s3, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, f"{publish_mod.IMAGE_LAYOUT_DIR}/images.json", '{"images": []}')
    pub = _publisher(s3)

    assert pub.publish_image_layout() is None
    tokens = pub.image_bootstrap_replacements()
    assert tokens["<IMAGES_MANIFEST_KEY_TOKEN>"] == ""
    assert _blob_keys(s3) == []


def test_with_an_ecr_repository_the_images_are_pushed_and_only_manifests_uploaded(
    s3, layout_dir, monkeypatch
):
    fake = FakeEcr()
    monkeypatch.setattr(oci_ecr, "default_ecr_client", lambda region, workers=16: fake)
    pub = _publisher(s3)
    pub.ecr_repository = REPO_URI

    result = pub.publish_image_layout()

    assert set(fake.images) == {r["digest"] for r in FIXTURE_RECORDS}
    assert pub.image_push.blobs_uploaded == 4
    assert result.manifests_only is True
    assert _blob_keys(s3) == sorted(
        [_key(r["digest"]) for r in FIXTURE_RECORDS] + [IMAGES_JSON_KEY, CONTENT_KEY]
    )


def test_a_failed_push_uploads_nothing_to_s3(s3, layout_dir, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise oci_ecr.KmsAccessError(
            "PutImage", REPO_URI, "KmsException", "disabled", "enable the key"
        )

    monkeypatch.setattr(oci_ecr, "copy_layout", refuse)
    monkeypatch.setattr(oci_ecr, "default_ecr_client", lambda region, workers=16: None)
    pub = _publisher(s3)
    pub.ecr_repository = REPO_URI

    with pytest.raises(Exception, match="enable the key"):
        pub.publish_image_layout()
    assert pub.fatal_error.startswith(f"Pushing images to {REPO_URI} failed")
    assert _blob_keys(s3) == []


def test_the_ecr_repository_flag_is_parsed(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    pub = _publisher()
    pub.check_parameters(["b", "p", REGION, "--ecr-repository", REPO_URI])
    assert pub.ecr_repository == REPO_URI
    with pytest.raises(SystemExit):
        _publisher().check_parameters(["b", "p", REGION, "--ecr-repository"])


def _spec(key, *stacks, recipe="python"):
    return ImageSpec(key, recipe, f"src/{key}", stacks=tuple(stacks))


def test_only_images_of_published_templates_are_built(monkeypatch):
    pub = _publisher()
    monkeypatch.setattr(
        pub,
        "published_template_scopes",
        lambda: {"template.yaml", "feature-platform/pii-anonymizer/template.yaml"},
    )
    specs = [
        _spec("api", "template.yaml"),
        _spec("pii-anonymizer/hook", "feature-platform/pii-anonymizer/template.yaml"),
        _spec("feature-template/x", "feature-platform/feature-template/template.yaml"),
        _spec("unknown"),
    ]
    assert [s.key for s in pub._published_image_specs(specs)] == [
        "api",
        "pii-anonymizer/hook",
        "unknown",
    ]


def test_the_published_scopes_are_the_root_closure_and_the_bundled_extensions():
    """Read from the real checkout: the inventory and extensions-oss.yaml."""
    repo = Path(__file__).resolve().parents[4]
    with pytest.MonkeyPatch.context() as patch:
        patch.chdir(repo)
        scopes = _publisher().published_template_scopes()
    assert {"template.yaml", "nested/workflows/template.yaml"} <= scopes
    assert "feature-platform/sample-feature/template.yaml" in scopes
    assert "feature-platform/feature-template/template.yaml" not in scopes


def test_an_extension_whose_image_is_left_out_is_not_published_at_all(monkeypatch):
    """Not built, not in the catalog: its template could only carry a token."""
    pub = _publisher()
    monkeypatch.setattr(
        pub,
        "_bundled_feature_dirs",
        lambda: ["feature-platform/decision-model-decider", "feature-platform/other"],
    )
    pub.images_left_out = ["decision-model-decider/decider"]
    specs = [
        _spec("decision-model-decider/ui-deployer"),
        _spec("other/fn"),
        _spec("api"),
    ]

    kept = pub._without_left_out_extensions(specs)

    assert [s.key for s in kept] == ["other/fn", "api"]
    assert pub.extensions_left_out == ["decision-model-decider"]
    assert "decision-model-decider (decision-model-decider/decider)" in _text(pub)


def test_the_feature_stage_skips_a_left_out_extension(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for name in ("decision-model-decider", "sample-feature"):
        (tmp_path / "feature-platform" / name).mkdir(parents=True)
    pub = _publisher()
    pub.images_left_out = ["decision-model-decider/decider"]
    monkeypatch.setattr(
        pub,
        "_bundled_feature_dirs",
        lambda: [
            "feature-platform/decision-model-decider",
            "feature-platform/sample-feature",
        ],
    )
    built = []

    def build_one(feature_dir, *_args):
        built.append(feature_dir.name)
        return [], {"featureId": feature_dir.name}

    monkeypatch.setattr(pub, "_build_and_upload_single_feature", build_one)

    _hash, _files, entries = pub.build_and_upload_sample_features()

    assert built == ["sample-feature"]
    assert [e["featureId"] for e in entries] == ["sample-feature"]


def test_an_image_stamped_nowhere_fails_the_publish():
    pub = _publisher()
    pub.image_digests = {"api": DIGEST_A, "pii-anonymizer/hook": DIGEST_B}
    pub.stamped_image_keys = {"api"}

    with pytest.raises(Exception, match="no uploaded template names them: pii"):
        pub.check_every_image_is_stamped(main_rebuilt=True)


def test_a_main_template_not_rebuilt_is_not_expected_to_have_been_stamped():
    pub = _publisher()
    pub.image_digests = {"api": DIGEST_A, "pii-anonymizer/hook": DIGEST_B}
    pub.stamped_image_keys = {"pii-anonymizer/hook"}

    pub.check_every_image_is_stamped(main_rebuilt=False)
    with pytest.raises(Exception, match="names them: api"):
        pub.check_every_image_is_stamped(main_rebuilt=True)


_STAMPED_MAIN = """\
  Fn:
    Type: AWS::Lambda::Function
    Properties:
      PackageType: Image
      ImageUri: !Sub "${ImageRepositoryUri}@<IMAGE_DIGEST:api>"
"""


def _main_tree_with_images(root, nested_text):
    _main_template_tree(root)
    built = root / ".aws-sam" / "build" / "template.yaml"
    built.write_text(
        built.read_text().replace(
            "Resources:\n", "Resources:\n" + _NESTED_STACK + _STAMPED_MAIN, 1
        )
    )
    _write(root, ".aws-sam/build/NESTEDSTACK/template.yaml", nested_text)


@mock_aws
def test_the_main_template_and_its_nested_copies_are_stamped_before_sam_package(
    monkeypatch, tmp_path, aws_credentials
):
    monkeypatch.chdir(tmp_path)
    nested = (
        'Resources:\n  N:\n    Properties:\n      ImageUri: "r@<IMAGE_DIGEST:dmn>"\n'
    )
    _main_tree_with_images(tmp_path, nested)
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=BUCKET)
    pub = _publisher(s3)
    pub.skip_validation = True
    pub.image_digests = {"api": DIGEST_A, "dmn": DIGEST_B}
    run, calls = _sam_stub(tmp_path)
    monkeypatch.setattr(pub, "run_subprocess_with_logging", run)

    pub.build_main_template("webui.zip", [{"component": "main"}])

    main = (tmp_path / ".aws-sam" / "build" / "idp-main.yaml").read_text()
    nested_copy = (tmp_path / ".aws-sam/build/NESTEDSTACK/template.yaml").read_text()
    assert f"@{DIGEST_A}" in main and "<IMAGE_DIGEST" not in main
    assert nested_copy == nested.replace("<IMAGE_DIGEST:dmn>", DIGEST_B)
    assert pub.stamped_image_keys == {"api", "dmn"}
    assert calls[-1][1] == "Main template SAM package"


@pytest.mark.parametrize(
    "nested, message",
    [
        (
            'Resources:\n  N:\n    Properties:\n      U: "r@<IMAGE_DIGEST:gone>"\n',
            "gone",
        ),
        (
            "Resources:\n  N:\n    Properties:\n      B: <ARTIFACT_BUCKET_TOKEN>\n",
            "TOKEN",
        ),
    ],
    ids=["unknown-image", "leftover-token"],
)
@mock_aws
def test_a_nested_copy_that_cannot_be_resolved_stops_before_sam_package(
    nested, message, monkeypatch, tmp_path, aws_credentials
):
    monkeypatch.chdir(tmp_path)
    _main_tree_with_images(tmp_path, nested)
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=BUCKET)
    pub = _publisher(s3)
    pub.image_digests = {"api": DIGEST_A}
    run, calls = _sam_stub(tmp_path)
    monkeypatch.setattr(pub, "run_subprocess_with_logging", run)

    with pytest.raises(SystemExit):
        pub.build_main_template("webui.zip", [{"component": "main"}])

    assert message in _text(pub)
    assert [name for _, name in calls] == ["Main template SAM build"]
    assert "Contents" not in s3.list_objects_v2(Bucket=BUCKET)


@mock_aws
def test_a_template_upload_with_a_token_left_in_it_is_refused(
    monkeypatch, tmp_path, aws_credentials
):
    monkeypatch.chdir(tmp_path)
    path = _write(tmp_path, "packaged.yaml", "A: <IMAGE_DIGEST:api>\n")
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=BUCKET)
    pub = _publisher(s3)

    with pytest.raises(SystemExit):
        pub._upload_template_to_s3(str(path), "idp/idp-main.yaml", "Main template")

    assert "<IMAGE_DIGEST:api>" in _text(pub)
    assert "Contents" not in s3.list_objects_v2(Bucket=BUCKET)


def test_a_transformed_template_with_a_token_left_in_it_is_refused(tmp_path):
    path = _write(tmp_path, "idp-headless.yaml", "A: <IMAGES_MANIFEST_KEY_TOKEN>\n")
    with pytest.raises(image_publish.UnresolvedTokenError):
        operations._refuse_a_non_ascii_template(str(path))
    operations._refuse_a_non_ascii_template(str(tmp_path / "absent.yaml"))


def test_build_reports_the_layout_and_the_left_out_extensions():
    class Done:
        image_push = None
        layout_upload = image_publish.LayoutUploadResult(
            prefix="p/images",
            manifest_key="p/images/images.json",
            manifest_sha256="0" * 64,
            images=3,
        )
        extensions_left_out = ["decision-model-decider"]

    push, layout, left_out = operations._publisher_images(Done())
    assert push is None
    assert (layout.manifest_key, layout.images) == ("p/images/images.json", 3)
    assert left_out == ["decision-model-decider"]
    assert operations._publisher_images(object()) == (None, None, [])


# --------------------------------------------------------------------------- #
# The real tree: every token resolved, every image used
# --------------------------------------------------------------------------- #

REPO = Path(__file__).resolve().parents[4]


def _fake_digest(key):
    return "sha256:" + image_publish.hashlib.sha256(key.encode()).hexdigest()


def _real_publish_specs(pub):
    """The images a publish of this checkout builds, as the publisher selects them."""
    from idp_sdk._core.images import specs_from_inventory

    with pytest.MonkeyPatch.context() as patch:
        patch.chdir(REPO)
        specs = specs_from_inventory(REPO)
        return pub._without_left_out_extensions(
            pub._buildable_image_specs(pub._published_image_specs(specs), environ={})
        )


def _as_sam_build_output(path):
    """A source template as ``sam build`` writes it: parsed, comments gone."""
    import yaml

    from idp_sdk._core.cfn_yaml import load_cfn_template

    return yaml.safe_dump(load_cfn_template(str(path)), sort_keys=False, width=4096)


def test_the_root_bootstrap_copies_exactly_the_root_stacks_images():
    """``ImageBootstrap.Stacks`` is the list the inventory derives.

    A template missing from it would deploy functions whose images were never
    copied; an extension's template in it would copy, into the root's repository,
    images nothing there runs, the decider's several gigabytes among them.
    """
    import importlib.util

    from idp_sdk._core.cfn_yaml import load_cfn_template

    spec = importlib.util.spec_from_file_location(
        "_inventory_for_stacks", REPO / "scripts" / "image_inventory.py"
    )
    module = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    template = load_cfn_template(str(REPO / "template.yaml"))
    stacks = template["Resources"]["ImageBootstrap"]["Properties"]["Stacks"]

    assert stacks == module.root_stack_templates(REPO)


def test_every_image_token_in_the_published_templates_resolves_and_every_image_is_used(
    tmp_path, monkeypatch, aws_credentials
):
    """The root template, its nested copies and every bundled extension, for real.

    The main template goes through ``build_main_template`` (``sam`` stubbed), so
    every token it substitutes and the digest stamping run on the real text, and
    the gate refuses what is left. Each bundled extension's template is stamped in
    its own scope the way its upload stamps it. Then every image the publish
    would build must have been named by one of them.
    """
    pub = _publisher()
    specs = _real_publish_specs(pub)
    assert specs, "the inventory found no image to check"
    pub.image_digests = {s.key: _fake_digest(s.key) for s in specs}

    for name in ("src", "lib", "config_library", "samples"):
        (tmp_path / name).symlink_to(REPO / name)
    build = tmp_path / ".aws-sam" / "build"
    main_text = _as_sam_build_output(REPO / "template.yaml")
    _write(tmp_path, ".aws-sam/build/template.yaml", main_text)
    for resource in load_cfn_yaml(main_text)["Resources"].values():
        url = (resource.get("Properties") or {}).get("TemplateURL")
        if isinstance(url, str) and "://" not in url:
            source = REPO / url.split("/.aws-sam/")[0] / "template.yaml"
            _write(build, url, _as_sam_build_output(source))
    monkeypatch.chdir(tmp_path)

    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=BUCKET)
        pub.s3_client = s3
        pub.skip_validation = True
        pub.layout_upload = image_publish.LayoutUploadResult(
            prefix=f"{PREFIX_AND_VERSION}/images",
            manifest_key=f"{PREFIX_AND_VERSION}/images/images.json",
            manifest_sha256="0" * 64,
        )
        run, calls = _sam_stub(tmp_path)
        monkeypatch.setattr(pub, "run_subprocess_with_logging", run)
        pub.build_main_template("webui/webui-0.zip", [{"component": "main"}])

    assert calls[-1][1] == "Main template SAM package", _text(pub)
    for path in [
        build / "idp-main.yaml",
        *publish_mod.nested_build_templates(
            (build / "idp-main.yaml").read_text(), str(build)
        ),
    ]:
        assert image_publish.unresolved_tokens(Path(path).read_text()) == [], path

    for feature_dir in pub._bundled_feature_dirs():
        text = _as_sam_build_output(REPO / feature_dir / "template.yaml")
        baked = text.replace("<FEATURE_VERSION_TOKEN>", "1.0.0").replace(
            "<FEATURE_ARTIFACT_PREFIX_TOKEN>", "idp/extensions/x"
        )
        # The extension's own image bootstrap, as _upload_sample_feature_artifacts
        # bakes it (the inline code is built from the checkout).
        monkeypatch.chdir(REPO)
        baked = pub.bake_feature_bootstrap(baked)
        stamped = pub.stamp_image_digests(
            baked, feature_dir, scope=Path(feature_dir).name
        )
        assert image_publish.unresolved_tokens(stamped) == [], feature_dir

    pub.check_every_image_is_stamped(main_rebuilt=True)


def test_an_extension_template_is_uploaded_stamped_from_its_own_scope(
    tmp_path, monkeypatch, s3
):
    """Through the real upload: the feature's ``hook`` is ``<directory>/hook``.

    A root image with the same short key exists too, so stamping without the scope
    would publish the root's digest into the extension's template.
    """
    from types import SimpleNamespace

    monkeypatch.chdir(tmp_path)
    feature_dir = tmp_path / "feature-platform" / "pii-anonymizer"
    packaged = _write(
        feature_dir,
        ".aws-sam/packaged.yaml",
        'Resources:\n  Hook:\n    Properties:\n      ImageUri: "r@<IMAGE_DIGEST:hook>"\n'
        "      V: '<FEATURE_VERSION_TOKEN>'\n",
    )
    bundle = _write(feature_dir, "feature-ui/dist/ui-bundle.js", 'v="1.0.0"\n')
    manifest = SimpleNamespace(
        featureId="pii-anonymizer",
        version="1.0.0",
        template=SimpleNamespace(path="template.yaml"),
        displayName="PII",
        description="",
        iconUrl="",
        capabilities=[],
        defaultParameters={},
        marketplace=SimpleNamespace(productCode="", listingUrl=""),
        configPreset=None,
        agentSource=None,
    )
    pub = _publisher(s3)
    pub.image_digests = {"hook": DIGEST_A, "pii-anonymizer/hook": DIGEST_B}

    pub._upload_sample_feature_artifacts(
        feature_dir, manifest, bundle, packaged_template_path=packaged
    )

    body = (
        s3.get_object(Bucket=BUCKET, Key="idp/extensions/pii-anonymizer/template.yaml")[
            "Body"
        ]
        .read()
        .decode()
    )
    assert f"r@{DIGEST_B}" in body and DIGEST_A not in body
    assert image_publish.unresolved_tokens(body) == []
    assert pub.stamped_image_keys == {"pii-anonymizer/hook"}


def test_the_upload_bakes_the_extensions_own_image_bootstrap(tmp_path, monkeypatch, s3):
    """Through the real upload: the bootstrap's code, list, bucket and prefix are set.

    An extension stack copies its own images, so the uploaded template must carry the
    inline bootstrap code (built from the checkout) and name the release's
    content-addressed image list; any token left would make the publish refuse it.
    """
    from types import SimpleNamespace

    from idp_sdk._core import image_bootstrap_inline

    feature_dir = tmp_path / "feature-platform" / "sample-feature"
    packaged = _write(
        feature_dir,
        ".aws-sam/packaged.yaml",
        "Resources:\n"
        "  ImageBootstrapFunction:\n    Properties:\n      Code:\n"
        "        ZipFile: '<IMAGE_BOOTSTRAP_CODE_TOKEN>'\n"
        "  ImageBootstrap:\n    Properties:\n"
        "      SourceBucket: '<ARTIFACT_BUCKET_TOKEN>'\n"
        "      ManifestKey: '<IMAGES_MANIFEST_KEY_TOKEN>'\n"
        "      ManifestSha256: '<IMAGES_MANIFEST_SHA256_TOKEN>'\n"
        "      Read: 'arn:s3:::<ARTIFACT_BUCKET_TOKEN>/<PUBLIC_ARTIFACTS_PREFIX_TOKEN>/*/images/*'\n"
        "      V: '<FEATURE_VERSION_TOKEN>'\n",
    )
    bundle = _write(feature_dir, "feature-ui/dist/ui-bundle.js", 'v="1.0.0"\n')
    manifest = SimpleNamespace(
        featureId="sample-feature",
        version="1.0.0",
        template=SimpleNamespace(path="template.yaml"),
        displayName="Sample",
        description="",
        iconUrl="",
        capabilities=[],
        defaultParameters={},
        marketplace=SimpleNamespace(productCode="", listingUrl=""),
        configPreset=None,
        agentSource=None,
    )
    pub = _publisher(s3)
    pub.image_digests = {}
    key = f"{PREFIX_AND_VERSION}/images/manifests/sha256-{'c' * 64}.json"
    pub.layout_upload = image_publish.LayoutUploadResult(
        prefix=f"{PREFIX_AND_VERSION}/images",
        manifest_key=key,
        manifest_sha256="c" * 64,
    )
    # The inline code is built from the checkout being published.
    monkeypatch.chdir(REPO)

    pub._upload_sample_feature_artifacts(
        feature_dir, manifest, bundle, packaged_template_path=packaged
    )

    body = (
        s3.get_object(Bucket=BUCKET, Key="idp/extensions/sample-feature/template.yaml")[
            "Body"
        ]
        .read()
        .decode()
    )
    resources = load_cfn_yaml(body)["Resources"]
    code = resources["ImageBootstrapFunction"]["Properties"]["Code"]["ZipFile"]
    assert code == image_bootstrap_inline.build_inline_code(REPO)
    props = resources["ImageBootstrap"]["Properties"]
    assert props["SourceBucket"] == BUCKET
    assert props["ManifestKey"] == key
    assert props["ManifestSha256"] == "c" * 64
    assert props["Read"] == f"arn:s3:::{BUCKET}/idp/*/images/*"
