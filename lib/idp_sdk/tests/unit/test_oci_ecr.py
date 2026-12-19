# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Tests for `idp_sdk._core.oci_ecr`, the OCI-layout-to-ECR copier.

The copier's correctness is a property of the exact calls it makes: which blobs it
uploads, in what parts, with which bytes, and which manifests it stores verbatim.
So most tests here drive a real botocore ECR client through `Stubber`, which fails
on any call that is not expected, in order, with exactly these parameters. A test
that expects nothing after an error therefore also proves the copier made no
further call. Stubber is order-sensitive, so those tests run with one worker per
pool; `TestConcurrentCopy` covers the thread pools with an in-memory ECR instead.

The layout under `fixtures/oci_layout_two_images` (its two layer blobs base64-encoded
in `oci_layout_two_images.layers.json`) was built by BuildKit
(`docker buildx build --platform linux/arm64 --output type=oci,rewrite-timestamp=true`)
from two `FROM scratch` Dockerfiles whose first `COPY` is the same file, so the two
images share one layer blob, as the per-function images share the base and
`idp_common` layers.
"""

import atexit
import base64
import hashlib
import json
import shutil
import tempfile
import threading
from pathlib import Path

import boto3
import pytest
from botocore.stub import Stubber

from idp_sdk._core import oci_ecr

_FIXTURES = Path(__file__).parent / "fixtures"


def _materialise_fixture_layout():
    """A complete copy of the fixture layout in a temporary directory.

    The two gzip layer blobs are committed base64-encoded beside the layout, so no
    binary file is tracked, and are written back here byte for byte.
    """
    root = Path(tempfile.mkdtemp(prefix="oci-layout-")) / "layout"
    shutil.copytree(_FIXTURES / "oci_layout_two_images", root)
    layers = json.loads((_FIXTURES / "oci_layout_two_images.layers.json").read_text())
    for digest, encoded in layers["layers"].items():
        data = base64.b64decode(encoded)
        assert hashlib.sha256(data).hexdigest() == digest.split(":")[1]
        (root / "blobs" / "sha256" / digest.split(":")[1]).write_bytes(data)
    atexit.register(shutil.rmtree, root.parent, True)
    return root


FIXTURE = _materialise_fixture_layout()
REGION = "us-west-2"
ACCOUNT = "123456789012"
REPO_NAME = "idp/images"
REPO_URI = f"{ACCOUNT}.dkr.ecr.{REGION}.amazonaws.com/{REPO_NAME}"
ECR_PART = 10 * 1024 * 1024

# What the fixture holds (read back from it in `test_fixture_is_what_the_tests_assume`).
A = "sha256:a7c7f6af0eda769cda7304874fe6f55d94fac5fc15737a01715b9fbd83fb94cf"
B = "sha256:44411c0170d0538a91da3aba1e7a04991930ddfef2e0e2f78e7c8d3fdd3d9cb5"
CONFIG_A = "sha256:d0a528e5096d6905fc8a1949757d8a59ad07d238ffc467bccb5d0da4e448c8d4"
CONFIG_B = "sha256:7e23182cada7049d43d57d31c3b1338eb24b0e72ba6486d33f5e0e5628a26f1d"
SHARED = "sha256:edff8244539b11f5bd07be9e04b255265eda172533aa2626df1fa4ee74e6abdd"
LAYER_B = "sha256:5416f2229d308e9d33416f95d84ae6ff8f6e1f1102b209de851f5be55da9dff3"
SIZES = {CONFIG_A: 584, CONFIG_B: 779, SHARED: 181, LAYER_B: 182}
OCI = "application/vnd.oci.image.manifest.v1+json"


def blob(digest, root=FIXTURE):
    return (root / "blobs" / "sha256" / digest.split(":")[1]).read_bytes()


def sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


@pytest.fixture
def ecr(aws_credentials):
    return boto3.client("ecr", region_name=REGION)


@pytest.fixture
def stub(ecr):
    with Stubber(ecr) as stubber:
        yield stubber
        stubber.assert_no_pending_responses()


def copier(ecr, root=FIXTURE, **options):
    options.setdefault("workers", 1)
    options.setdefault("manifest_workers", 1)
    options.setdefault("put_workers", 1)
    return oci_ecr.Copier(
        oci_ecr.parse_repository_uri(REPO_URI),
        oci_ecr.DirSource(str(root)),
        ecr_client=ecr,
        **options,
    )


def images(root=FIXTURE):
    return oci_ecr.load_images_manifest(oci_ecr.DirSource(str(root)))


def repo(**params):
    return {"registryId": ACCOUNT, "repositoryName": REPO_NAME, **params}


# --- stub helpers: one per ECR call, so a test reads as its call sequence ---------


def expect_check(stub, available=(), order=(CONFIG_A, SHARED, CONFIG_B, LAYER_B)):
    stub.add_response(
        "batch_check_layer_availability",
        {
            "layers": [
                {
                    "layerDigest": d,
                    "layerAvailability": "AVAILABLE",
                    "layerSize": SIZES.get(d, 1),
                }
                for d in order
                if d in available
            ],
            "failures": [
                {
                    "layerDigest": d,
                    "failureCode": "MissingLayerDigest",
                    "failureReason": "x",
                }
                for d in order
                if d not in available
            ],
        },
        repo(layerDigests=list(order)),
    )


def expect_upload(stub, digest, data, part_size=ECR_PART, upload_id=None):
    upload_id = upload_id or f"up-{digest[7:15]}"
    stub.add_response(
        "initiate_layer_upload",
        {"uploadId": upload_id, "partSize": part_size},
        repo(),
    )
    for first in range(0, len(data), part_size):
        last = min(first + part_size, len(data)) - 1
        stub.add_response(
            "upload_layer_part",
            {"uploadId": upload_id, "lastByteReceived": last},
            repo(
                uploadId=upload_id,
                partFirstByte=first,
                partLastByte=last,
                layerPartBlob=data[first : last + 1],
            ),
        )
    stub.add_response(
        "complete_layer_upload",
        {"uploadId": upload_id, "layerDigest": digest},
        repo(uploadId=upload_id, layerDigests=[digest]),
    )


def expect_list(stub, present=None):
    ids = []
    for digest, tags in (present or {}).items():
        if not tags:
            ids.append({"imageDigest": digest})
        ids.extend({"imageDigest": digest, "imageTag": t} for t in tags)
    # Real ECR answers an empty repository with "imageIds": [] (measured), but the
    # model gives the list a minimum length of 1 and Stubber validates replies
    # against it, so the stub omits the key; the copier reads both the same way.
    stub.add_response(
        "list_images", {"imageIds": ids} if ids else {}, repo(maxResults=1000)
    )


def expect_put(stub, digest, root=FIXTURE, returned=None, tag=True):
    params = repo(
        imageManifest=blob(digest, root).decode(),
        imageManifestMediaType=OCI,
        imageDigest=digest,
    )
    if tag:
        params["imageTag"] = oci_ecr.content_tag(digest)
    stub.add_response(
        "put_image",
        {
            "image": {
                "imageId": {"imageDigest": returned or digest},
                "imageManifestMediaType": OCI,
            }
        },
        params,
    )


def expect_describe(stub, digests, found=None, tag=True):
    found = digests if found is None else found
    stub.add_response(
        "describe_images",
        {
            "imageDetails": [
                {
                    "imageDigest": d,
                    "imageTags": [oci_ecr.content_tag(d)] if tag else [],
                    "imageManifestMediaType": OCI,
                }
                for d in found
            ]
        },
        repo(imageIds=[{"imageDigest": d} for d in digests]),
    )


def test_fixture_is_what_the_tests_assume():
    records = images()
    assert [(r["key"], r["digest"]) for r in records] == [("fn-a", A), ("fn-b", B)]
    for digest in (A, B, CONFIG_A, CONFIG_B, SHARED, LAYER_B):
        assert sha(blob(digest)) == digest
    manifest_b = json.loads(blob(B))
    assert [layer["digest"] for layer in manifest_b["layers"]] == [SHARED, LAYER_B]
    assert {d: len(blob(d)) for d in SIZES} == SIZES


class TestCopySequence:
    def test_first_copy_into_an_empty_repository(self, ecr, stub):
        """Every blob once (the shared layer too), largest first, then both images."""
        expect_check(stub)
        for digest in sorted(SIZES, key=lambda d: (-SIZES[d], d)):
            expect_upload(stub, digest, blob(digest))
        expect_list(stub)
        expect_put(stub, A)
        expect_put(stub, B)
        expect_describe(stub, [A, B])

        result = copier(ecr).copy(images())

        assert result.complete
        assert result.blobs_total == 4 and result.blobs_uploaded == 4
        assert result.bytes_uploaded == sum(SIZES.values())
        assert (result.images_put, result.images_tagged, result.images_present) == (
            2,
            0,
            0,
        )
        assert result.part_sizes == [ECR_PART]
        assert result.calls["UploadLayerPart"] == 4
        assert result.verify.ok and result.verify.found == 2
        assert result.image_uris() == {
            "fn-a": f"{REPO_URI}@{A}",
            "fn-b": f"{REPO_URI}@{B}",
        }

    def test_skip_path_makes_only_the_check_calls(self, ecr, stub):
        """A re-run uploads nothing and puts nothing. Stubber refuses any other call."""
        expect_check(stub, available=set(SIZES))
        expect_list(stub, {A: [oci_ecr.content_tag(A)], B: [oci_ecr.content_tag(B)]})
        expect_describe(stub, [A, B])

        result = copier(ecr).copy(images())

        assert result.complete and result.blobs_uploaded == 0
        assert (result.images_put, result.images_tagged, result.images_present) == (
            0,
            0,
            2,
        )
        assert (
            "InitiateLayerUpload" not in result.calls and "PutImage" not in result.calls
        )

    def test_present_image_without_its_content_tag_is_retagged(self, ecr, stub):
        """An image present but untagged would be exposed to an untagged-expiry rule."""
        expect_check(stub, available=set(SIZES))
        expect_list(stub, {A: [oci_ecr.content_tag(A)], B: []})
        expect_put(stub, B)
        expect_describe(stub, [A, B])

        result = copier(ecr).copy(images())

        assert (result.images_put, result.images_tagged, result.images_present) == (
            0,
            1,
            1,
        )

    def test_only_the_missing_blob_is_uploaded(self, ecr, stub):
        """An update that changed one layer copies that layer and the new image."""
        expect_check(stub, available={CONFIG_A, SHARED, CONFIG_B})
        expect_upload(stub, LAYER_B, blob(LAYER_B))
        expect_list(stub, {A: [oci_ecr.content_tag(A)]})
        expect_put(stub, B)
        expect_describe(stub, [A, B])

        result = copier(ecr).copy(images())

        assert result.blobs_uploaded == 1 and result.bytes_uploaded == SIZES[LAYER_B]
        assert (result.images_put, result.images_present) == (1, 1)

    def test_untagged_mode_puts_without_a_tag(self, ecr, stub):
        expect_check(stub, available=set(SIZES))
        expect_list(stub)
        expect_put(stub, A, tag=False)
        expect_put(stub, B, tag=False)
        expect_describe(stub, [A, B], tag=False)

        result = copier(ecr, tag_images=False).copy(images())

        assert result.images_put == 2 and result.verify.untagged == []

    def test_already_exists_on_put_is_not_an_error(self, ecr, stub):
        """A concurrent copier (or a duplicated async invocation) won the race."""
        expect_check(stub, available=set(SIZES))
        expect_list(stub)
        stub.add_client_error("put_image", "ImageAlreadyExistsException", "exists")
        expect_put(stub, B)
        expect_describe(stub, [A, B])

        result = copier(ecr).copy(images())

        assert result.complete
        assert (result.images_put, result.images_present) == (1, 1)


def synthetic_layout(tmp_path, layer):
    """A one-image layout whose only layer is `layer`, written the way BuildKit lays it out."""
    root = tmp_path / "layout"
    blobs = root / "blobs" / "sha256"
    blobs.mkdir(parents=True)
    (root / "oci-layout").write_text('{"imageLayoutVersion": "1.0.0"}')
    config = json.dumps({"architecture": "arm64", "os": "linux"}).encode()
    manifest = json.dumps(
        {
            "schemaVersion": 2,
            "mediaType": OCI,
            "config": {
                "mediaType": "application/vnd.oci.image.config.v1+json",
                "digest": sha(config),
                "size": len(config),
            },
            "layers": [
                {
                    "mediaType": "application/vnd.oci.image.layer.v1.tar+gzip",
                    "digest": sha(layer),
                    "size": len(layer),
                }
            ],
        }
    ).encode()
    for data in (config, layer, manifest):
        (blobs / sha(data)[7:]).write_bytes(data)
    (root / "images.json").write_text(
        json.dumps(
            {"schemaVersion": 1, "images": [{"key": "big", "digest": sha(manifest)}]}
        )
    )
    return root, sha(config), sha(layer), sha(manifest)


class TestPartSizes:
    @pytest.mark.parametrize(
        "length, part, expected",
        [
            (25, 10, [(0, 9), (10, 19), (20, 24)]),
            (20, 10, [(0, 9), (10, 19)]),
            (1, 10, [(0, 0)]),
        ],
    )
    def test_parts_follow_the_part_size_ecr_returns(
        self, ecr, stub, tmp_path, length, part, expected
    ):
        layer = bytes(range(256)) * (length // 256 + 1)
        layer = layer[:length]
        root, config, layer_digest, manifest = synthetic_layout(tmp_path, layer)
        stub.add_response(
            "batch_check_layer_availability",
            {"layers": [{"layerDigest": config, "layerAvailability": "AVAILABLE"}]},
            repo(layerDigests=[config, layer_digest]),
        )
        stub.add_response(
            "initiate_layer_upload", {"uploadId": "u", "partSize": part}, repo()
        )
        for first, last in expected:
            stub.add_response(
                "upload_layer_part",
                {"lastByteReceived": last},
                repo(
                    uploadId="u",
                    partFirstByte=first,
                    partLastByte=last,
                    layerPartBlob=layer[first : last + 1],
                ),
            )
        stub.add_response(
            "complete_layer_upload",
            {"layerDigest": layer_digest},
            repo(uploadId="u", layerDigests=[layer_digest]),
        )
        expect_list(stub)
        expect_put(stub, manifest, root=root)
        expect_describe(stub, [manifest])

        result = copier(ecr, root=root).copy(images(root))

        assert result.calls["UploadLayerPart"] == len(expected)
        assert result.part_sizes == [part]

    def test_real_part_size_boundary(self, ecr, stub, tmp_path):
        """One byte over ECR's 10 MiB part: a full first part, then a one-byte part."""
        layer = b"\x5a" * (ECR_PART + 1)
        root, config, layer_digest, manifest = synthetic_layout(tmp_path, layer)
        stub.add_response(
            "batch_check_layer_availability",
            {"layers": [{"layerDigest": config, "layerAvailability": "AVAILABLE"}]},
            repo(layerDigests=[config, layer_digest]),
        )
        expect_upload(stub, layer_digest, layer, upload_id="u")
        expect_list(stub)
        expect_put(stub, manifest, root=root)
        expect_describe(stub, [manifest])

        result = copier(ecr, root=root).copy(images(root))

        assert result.calls["UploadLayerPart"] == 2
        assert result.bytes_uploaded == ECR_PART + 1


def corrupt(tmp_path, digest, data=None):
    root = tmp_path / "layout"
    shutil.copytree(FIXTURE, root)
    path = root / "blobs" / "sha256" / digest.split(":")[1]
    original = path.read_bytes()
    path.write_bytes(
        data if data is not None else bytes([original[0] ^ 1]) + original[1:]
    )
    return root


class TestDigestMismatch:
    def test_source_layer_that_does_not_match_is_never_completed(
        self, ecr, stub, tmp_path
    ):
        """Same size, different bytes. The upload stops before its last part is sent."""
        root = corrupt(tmp_path, LAYER_B)
        expect_check(stub, available={CONFIG_A, SHARED, CONFIG_B})
        stub.add_response(
            "initiate_layer_upload", {"uploadId": "u", "partSize": ECR_PART}, repo()
        )

        with pytest.raises(oci_ecr.DigestMismatchError) as caught:
            copier(ecr, root=root).copy(images(root))

        assert caught.value.digest == LAYER_B
        assert caught.value.actual == sha(blob(LAYER_B, root))
        assert "rebuild it" in str(caught.value)

    def test_source_blob_of_the_wrong_size_is_refused_before_any_upload(
        self, ecr, stub, tmp_path
    ):
        root = corrupt(tmp_path, LAYER_B, data=blob(LAYER_B) + b"x")
        expect_check(stub, available={CONFIG_A, SHARED, CONFIG_B})

        with pytest.raises(
            oci_ecr.DigestMismatchError,
            match="the manifest says 182 bytes, the layout holds 183",
        ):
            copier(ecr, root=root).copy(images(root))

    def test_corrupt_manifest_makes_no_ecr_call(self, ecr, stub, tmp_path):
        root = corrupt(tmp_path, B)

        with pytest.raises(
            oci_ecr.DigestMismatchError, match="manifest of image 'fn-b'"
        ):
            copier(ecr, root=root).copy(images(root))

    def test_ecr_computing_another_digest_fails_the_put(self, ecr, stub):
        expect_check(stub, available=set(SIZES))
        expect_list(stub)
        expect_put(stub, A, returned=B)

        with pytest.raises(oci_ecr.DigestMismatchError) as caught:
            copier(ecr).copy(images())

        assert caught.value.where == "ECR PutImage" and caught.value.actual == B

    def test_ecr_rejecting_the_layer_digest_is_a_mismatch(self, ecr, stub):
        expect_check(stub, available={CONFIG_A, SHARED, CONFIG_B})
        stub.add_response(
            "initiate_layer_upload", {"uploadId": "u", "partSize": ECR_PART}, repo()
        )
        stub.add_response(
            "upload_layer_part",
            {"lastByteReceived": 181},
            repo(
                uploadId="u",
                partFirstByte=0,
                partLastByte=181,
                layerPartBlob=blob(LAYER_B),
            ),
        )
        stub.add_client_error(
            "complete_layer_upload", "InvalidLayerException", "digest mismatch"
        )

        with pytest.raises(
            oci_ecr.DigestMismatchError, match="ECR CompleteLayerUpload"
        ):
            copier(ecr).copy(images())

    def test_images_json_hash_is_checked_when_given(self):
        source = oci_ecr.DirSource(str(FIXTURE))
        good = hashlib.sha256((FIXTURE / "images.json").read_bytes()).hexdigest()
        assert len(oci_ecr.load_images_manifest(source, expected_sha256=good)) == 2
        with pytest.raises(oci_ecr.DigestMismatchError, match="images.json"):
            oci_ecr.load_images_manifest(source, expected_sha256="0" * 64)


class _DictS3:
    """An S3 client holding objects in a dict, recording the keys it is asked for."""

    def __init__(self, objects):
        self.objects = dict(objects)
        self.gets = []

    def get_object(self, Bucket, Key, Range=None):  # noqa: N803 - boto3's names
        self.gets.append(Key)
        return {"Body": _Body(self.objects[Key])}


FIXTURE_LIST = (FIXTURE / "images.json").read_bytes()
FIXTURE_LIST_SHA256 = hashlib.sha256(FIXTURE_LIST).hexdigest()


class TestManifestKeys:
    """The two ``ManifestKey`` forms: ``images.json`` and the content-addressed one."""

    CONTENT = f"manifests/sha256-{FIXTURE_LIST_SHA256}.json"

    @pytest.mark.parametrize(
        "key, expected",
        [
            ("idp/0.7.0/images/images.json", ("idp/0.7.0/images", "images.json")),
            ("images.json", ("", "images.json")),
            (
                f"idp/0.7.0/images/manifests/sha256-{'a' * 64}.json",
                ("idp/0.7.0/images", f"manifests/sha256-{'a' * 64}.json"),
            ),
            (
                f"manifests/sha256-{'a' * 64}.json",
                ("", f"manifests/sha256-{'a' * 64}.json"),
            ),
            ("idp/0.7.0/images/index.json", None),
            (f"idp/0.7.0/images/manifests/sha256-{'A' * 64}.json", None),
            (f"idp/0.7.0/images/manifests/sha256-{'a' * 63}.json", None),
            (f"idp/0.7.0/images/other/sha256-{'a' * 64}.json", None),
            ("", None),
        ],
    )
    def test_split_manifest_key(self, key, expected):
        assert oci_ecr.split_manifest_key(key) == expected

    def _source(self, objects):
        s3 = _DictS3(objects)
        source = oci_ecr.S3Source(
            "artifacts", "v/images", s3_client=s3, manifest_name=self.CONTENT
        )
        return source, s3

    def test_the_named_list_is_read_and_its_bytes_checked_by_the_name(self):
        other = b'{"schemaVersion": 1, "images": []}'
        source, s3 = self._source(
            {f"v/images/{self.CONTENT}": FIXTURE_LIST, "v/images/images.json": other}
        )

        assert len(oci_ecr.load_images_manifest(source)) == 2
        assert s3.gets == [f"v/images/{self.CONTENT}"]

    def test_bytes_that_do_not_match_the_name_are_refused(self):
        source, _ = self._source({f"v/images/{self.CONTENT}": FIXTURE_LIST + b" "})

        with pytest.raises(oci_ecr.DigestMismatchError, match=self.CONTENT):
            oci_ecr.load_images_manifest(source)

    def test_a_name_and_a_manifest_sha256_that_disagree_are_refused_unread(self):
        source, s3 = self._source({f"v/images/{self.CONTENT}": FIXTURE_LIST})

        with pytest.raises(
            oci_ecr.LayoutError, match="differs from ManifestSha256 0000"
        ):
            oci_ecr.load_images_manifest(source, "0" * 64)
        assert s3.gets == []
        assert len(oci_ecr.load_images_manifest(source, FIXTURE_LIST_SHA256)) == 2

    def test_blobs_are_read_from_the_layout_prefix_not_the_manifest_directory(self):
        record = json.loads(FIXTURE_LIST)["images"][0]
        blob_key = f"v/images/blobs/sha256/{record['digest'][7:]}"
        source, s3 = self._source({blob_key: b"x"})

        assert source.read_blob(record["digest"]) == b"x"
        assert s3.gets == [blob_key]


class TestAwsErrors:
    def test_kms_failure_on_put_names_the_key_policy(self, ecr, stub):
        expect_check(stub, available=set(SIZES))
        expect_list(stub)
        stub.add_client_error(
            "put_image",
            "KmsException",
            "The KMS key is disabled",
            http_status_code=400,
            response_meta={},
        )

        with pytest.raises(oci_ecr.KmsAccessError) as caught:
            copier(ecr).copy(images())

        message = str(caught.value)
        assert (
            caught.value.operation == "PutImage" and caught.value.code == "KmsException"
        )
        assert "key policy" in message and REPO_NAME in message

    def test_access_denied_naming_kms_is_a_kms_error(self, ecr, stub):
        expect_check(stub, available={CONFIG_A, SHARED, CONFIG_B})
        stub.add_client_error(
            "initiate_layer_upload",
            "AccessDeniedException",
            "User is not authorized to perform: kms:GenerateDataKey on resource: key/x",
        )

        with pytest.raises(oci_ecr.KmsAccessError):
            copier(ecr).copy(images())

    def test_access_denied_names_the_iam_action(self, ecr, stub):
        expect_check(stub, available={CONFIG_A, SHARED, CONFIG_B})
        stub.add_client_error(
            "initiate_layer_upload", "AccessDeniedException", "not authorized"
        )

        with pytest.raises(
            oci_ecr.AccessDeniedError, match="ecr:InitiateLayerUpload"
        ) as caught:
            copier(ecr).copy(images())

        assert not isinstance(caught.value, oci_ecr.KmsAccessError)

    def test_missing_repository(self, ecr, stub):
        stub.add_client_error(
            "batch_check_layer_availability",
            "RepositoryNotFoundException",
            "no such repository",
        )

        with pytest.raises(
            oci_ecr.RepositoryNotFoundError, match="Create the repository first"
        ):
            copier(ecr).copy(images())

    def test_s3_source_kms_denial(self, aws_credentials):
        s3 = boto3.client("s3", region_name=REGION)
        with Stubber(s3) as s3_stub:
            s3_stub.add_client_error(
                "get_object",
                "AccessDenied",
                "User is not authorized to perform kms:Decrypt",
                http_status_code=403,
                expected_params={"Bucket": "artifacts", "Key": "v/images/images.json"},
            )
            source = oci_ecr.S3Source("artifacts", "v/images/", s3_client=s3)
            with pytest.raises(
                oci_ecr.KmsAccessError, match="kms:Decrypt on the bucket's key"
            ):
                oci_ecr.load_images_manifest(source)

    def test_s3_source_missing_key_is_a_layout_error(self, aws_credentials):
        s3 = boto3.client("s3", region_name=REGION)
        with Stubber(s3) as s3_stub:
            s3_stub.add_client_error(
                "get_object", "NoSuchKey", "gone", http_status_code=404
            )
            source = oci_ecr.S3Source("artifacts", "v/images", s3_client=s3)
            with pytest.raises(
                oci_ecr.LayoutError, match="s3://artifacts/v/images/images.json"
            ):
                oci_ecr.load_images_manifest(source)

    def test_unexpected_availability_failure_is_raised(self, ecr, stub):
        stub.add_response(
            "batch_check_layer_availability",
            {
                "failures": [
                    {
                        "layerDigest": CONFIG_A,
                        "failureCode": "InvalidLayerDigest",
                        "failureReason": "bad",
                    }
                ]
            },
        )
        with pytest.raises(oci_ecr.AwsCallError, match="InvalidLayerDigest"):
            copier(ecr).copy(images())


class TestS3Source:
    def test_copy_reads_ranged_parts_from_s3(self, ecr, stub, aws_credentials):
        """The bootstrap's source: manifests whole, blob parts by Range."""
        s3 = boto3.client("s3", region_name=REGION)
        prefix = "idp/0.7.0/images"
        with Stubber(s3) as s3_stub:

            def expect_get(name, data, range_=None):
                params = {"Bucket": "artifacts", "Key": f"{prefix}/{name}"}
                if range_:
                    params["Range"] = range_
                s3_stub.add_response("get_object", {"Body": _Body(data)}, params)

            expect_get("images.json", (FIXTURE / "images.json").read_bytes())
            expect_get(f"blobs/sha256/{A[7:]}", blob(A))
            expect_check(stub, available={CONFIG_A}, order=(CONFIG_A, SHARED))
            expect_get(f"blobs/sha256/{SHARED[7:]}", blob(SHARED), "bytes=0-180")
            expect_upload(stub, SHARED, blob(SHARED))
            expect_list(stub)
            expect_put(stub, A)
            expect_describe(stub, [A])

            source = oci_ecr.S3Source("artifacts", prefix, s3_client=s3)
            result = oci_ecr.copy_layout(
                source,
                REPO_URI,
                keys=["fn-a"],
                ecr_client=ecr,
                workers=1,
                manifest_workers=1,
                put_workers=1,
            )
            s3_stub.assert_no_pending_responses()

        assert result.complete and result.digests == {"fn-a": A}


class _Body:
    def __init__(self, data):
        self._data = data

    def read(self):
        return self._data


class TestDeadlineAndVerify:
    def test_deadline_defers_every_unstarted_blob_and_puts_nothing(self, ecr, stub):
        expect_check(stub)

        result = copier(ecr, deadline=lambda: 60.0).copy(images())

        assert not result.complete
        assert result.remaining_blobs == sorted(SIZES, key=lambda d: (-SIZES[d], d))
        assert result.verify is None and "PutImage" not in result.calls

    def test_resuming_after_the_deadline_copies_only_what_is_left(self, ecr, stub):
        expect_check(stub, available={CONFIG_A, CONFIG_B})
        expect_upload(stub, LAYER_B, blob(LAYER_B))
        expect_upload(stub, SHARED, blob(SHARED))
        expect_list(stub)
        expect_put(stub, A)
        expect_put(stub, B)
        expect_describe(stub, [A, B])

        result = copier(ecr, deadline=lambda: 900.0).copy(images())

        assert result.complete and result.blobs_uploaded == 2

    def test_image_missing_after_the_copy_fails_the_copy(self, ecr, stub):
        expect_check(stub, available=set(SIZES))
        expect_list(stub, {A: [oci_ecr.content_tag(A)], B: [oci_ecr.content_tag(B)]})
        expect_describe(stub, [A, B], found=[A])

        with pytest.raises(oci_ecr.IncompleteCopyError) as caught:
            copier(ecr).copy(images())

        assert caught.value.missing == [B]

    def test_verify_reports_missing_digests_through_a_listing(self, ecr, stub):
        """DescribeImages fails the whole call for one missing digest."""
        stub.add_client_error("describe_images", "ImageNotFoundException", "not found")
        expect_list(stub, {A: [oci_ecr.content_tag(A)]})
        expect_describe(stub, [A])

        verify = copier(ecr).verify([A, B])

        assert verify.missing == [B] and verify.found == 1 and not verify.ok

    def test_the_listing_fallback_still_checks_the_media_type(self, ecr, stub):
        """The images found through the listing are described, not taken on trust."""
        stub.add_client_error("describe_images", "ImageNotFoundException", "not found")
        expect_list(stub, {A: [oci_ecr.content_tag(A)]})
        stub.add_response(
            "describe_images",
            {
                "imageDetails": [
                    {
                        "imageDigest": A,
                        "imageTags": [oci_ecr.content_tag(A)],
                        "imageManifestMediaType": "application/vnd.docker.distribution.manifest.v2+json",
                    }
                ]
            },
            repo(imageIds=[{"imageDigest": A}]),
        )

        verify = copier(ecr).verify([A, B], {A: OCI, B: OCI})

        assert verify.missing == [B] and verify.media_type_mismatch == [A]

    def test_an_image_deleted_after_the_listing_counts_as_missing(self, ecr, stub):
        stub.add_client_error("describe_images", "ImageNotFoundException", "not found")
        expect_list(stub, {A: [oci_ecr.content_tag(A)]})
        stub.add_client_error("describe_images", "ImageNotFoundException", "not found")

        verify = copier(ecr).verify([A, B])

        assert verify.missing == [A, B] and verify.found == 0


class TestLambdaImageHost:
    def test_the_standard_host_in_the_stack_region_is_accepted(self):
        ref = oci_ecr.parse_repository_uri(REPO_URI)
        oci_ecr.require_lambda_image_host(ref, REGION, "amazonaws.com")

    @pytest.mark.parametrize(
        "uri, region, suffix",
        [
            (
                f"{ACCOUNT}.dkr.ecr-fips.{REGION}.amazonaws.com/x/y",
                REGION,
                "amazonaws.com",
            ),
            (f"{ACCOUNT}.dkr-ecr.{REGION}.on.aws/x/y", REGION, "amazonaws.com"),
            (REPO_URI, "us-east-1", "amazonaws.com"),
            (REPO_URI, REGION, "amazonaws.com.cn"),
        ],
    )
    def test_any_other_host_is_refused(self, uri, region, suffix):
        ref = oci_ecr.parse_repository_uri(uri)
        with pytest.raises(oci_ecr.RepositoryUriError, match="standard ECR endpoint"):
            oci_ecr.require_lambda_image_host(ref, region, suffix)


class TestRepositoryUri:
    @pytest.mark.parametrize(
        "uri, region, name",
        [
            (
                "123456789012.dkr.ecr.us-east-1.amazonaws.com/idp-images",
                "us-east-1",
                "idp-images",
            ),
            (
                "123456789012.dkr.ecr.us-gov-west-1.amazonaws.com/a/b_c.d",
                "us-gov-west-1",
                "a/b_c.d",
            ),
            (
                "123456789012.dkr.ecr.cn-north-1.amazonaws.com.cn/idp",
                "cn-north-1",
                "idp",
            ),
            (
                "123456789012.dkr.ecr-fips.us-east-1.amazonaws.com/idp",
                "us-east-1",
                "idp",
            ),
            (
                "123456789012.dkr.ecr.eusc-de-east-1.amazonaws.eu/idp",
                "eusc-de-east-1",
                "idp",
            ),
            ("123456789012.dkr-ecr.us-east-1.on.aws/idp", "us-east-1", "idp"),
        ],
    )
    def test_valid(self, uri, region, name):
        ref = oci_ecr.parse_repository_uri(uri)
        assert (ref.account, ref.region, ref.name, ref.uri) == (
            "123456789012",
            region,
            name,
            uri,
        )
        assert ref.image_uri(A) == f"{uri}@{A}"

    @pytest.mark.parametrize(
        "uri, message",
        [
            (f"{REPO_URI}:latest", "tag or digest"),
            (f"{REPO_URI}@{A}", "tag or digest"),
            (f"https://{REPO_URI}", "without a scheme"),
            ("public.ecr.aws/lambda/python", "not an ECR repository URI"),
            (
                "123456789012.dkr.ecr.us-west-2.amazonaws.com/UPPER",
                "not a valid ECR repository name",
            ),
            ("", "not an ECR repository URI"),
            (
                "123456789012.dkr.ecr.us-west-2.attacker.example/idp",
                "not an ECR repository URI",
            ),
        ],
    )
    def test_invalid(self, uri, message):
        with pytest.raises(oci_ecr.RepositoryUriError, match=message):
            oci_ecr.parse_repository_uri(uri)

    def test_other_region_is_refused(self):
        with pytest.raises(
            oci_ecr.RepositoryUriError, match="only from a repository in its own"
        ):
            oci_ecr.parse_repository_uri(REPO_URI, expected_region="us-east-1")


class TestImagesManifest:
    @pytest.mark.parametrize(
        "document, message",
        [
            (
                {"schemaVersion": 2, "images": [{"key": "a", "digest": A}]},
                "schemaVersion 2",
            ),
            ({"schemaVersion": 1, "images": []}, "lists no images"),
            (
                {
                    "schemaVersion": 1,
                    "images": [{"key": "a", "digest": A}, {"key": "a", "digest": B}],
                },
                "twice",
            ),
            (
                {"schemaVersion": 1, "images": [{"key": "a", "digest": "sha256:abc"}]},
                "sha256:<64 hex>",
            ),
            ({"schemaVersion": 1, "images": [{"digest": A}]}, "has no key"),
            (
                {
                    "schemaVersion": 1,
                    "images": [{"key": "a", "digest": A, "stacks": "root"}],
                },
                "stacks field",
            ),
        ],
    )
    def test_invalid(self, document, message):
        with pytest.raises(oci_ecr.LayoutError, match=message):
            oci_ecr.parse_images_manifest(json.dumps(document).encode())

    def test_not_json(self):
        with pytest.raises(oci_ecr.LayoutError, match="not valid JSON"):
            oci_ecr.parse_images_manifest(b"{")

    def test_select_by_stack_keeps_records_that_do_not_say(self):
        records = [
            {"key": "root", "digest": A, "stacks": ["template.yaml"]},
            {
                "key": "feature",
                "digest": B,
                "stacks": ["feature-platform/x/template.yaml"],
            },
            {"key": "legacy", "digest": A},
        ]
        chosen = oci_ecr.select_images(records, stacks=["template.yaml"])
        assert [r["key"] for r in chosen] == ["root", "legacy"]

    def test_select_unknown_key_is_refused(self):
        with pytest.raises(oci_ecr.LayoutError, match="no image with key nope"):
            oci_ecr.select_images(images(), keys=["nope"])

    def test_not_a_layout_directory(self, tmp_path):
        with pytest.raises(oci_ecr.LayoutError, match="no oci-layout file"):
            oci_ecr.DirSource(str(tmp_path))
        with pytest.raises(oci_ecr.LayoutError, match="does not exist"):
            oci_ecr.DirSource(str(tmp_path / "absent"))

    def test_image_index_is_refused(self, ecr, tmp_path):
        root = tmp_path / "layout"
        shutil.copytree(FIXTURE, root)
        index = json.dumps(
            {
                "schemaVersion": 2,
                "mediaType": "application/vnd.oci.image.index.v1+json",
                "manifests": [],
            }
        ).encode()
        (root / "blobs" / "sha256" / sha(index)[7:]).write_bytes(index)
        (root / "images.json").write_text(
            json.dumps(
                {"schemaVersion": 1, "images": [{"key": "i", "digest": sha(index)}]}
            )
        )

        with pytest.raises(oci_ecr.LayoutError, match="image index"):
            copier(ecr, root=root).copy(images(root))

    def test_media_type_disagreement_is_refused(self, ecr, tmp_path):
        root = tmp_path / "layout"
        shutil.copytree(FIXTURE, root)
        doc = json.loads((root / "images.json").read_text())
        doc["images"][0]["mediaType"] = (
            "application/vnd.docker.distribution.manifest.v2+json"
        )
        (root / "images.json").write_text(json.dumps(doc))

        with pytest.raises(oci_ecr.LayoutError, match="images.json says"):
            copier(ecr, root=root).copy(images(root))


class TestGarbageCollect:
    def test_deletes_only_managed_images_outside_the_keep_set(self, ecr, stub):
        old = "sha256:" + "1" * 64
        foreign = "sha256:" + "2" * 64
        untagged = "sha256:" + "3" * 64
        expect_list(
            stub,
            {
                A: [oci_ecr.content_tag(A)],
                B: [oci_ecr.content_tag(B)],
                old: [oci_ecr.content_tag(old)],
                foreign: ["latest"],
                untagged: [],
            },
        )
        stub.add_response(
            "batch_delete_image",
            {"imageIds": [{"imageDigest": old}, {"imageDigest": untagged}]},
            repo(imageIds=[{"imageDigest": old}, {"imageDigest": untagged}]),
        )

        result = oci_ecr.garbage_collect(copier(ecr), [A, B])

        assert result.deleted == [old, untagged]
        assert result.kept_foreign == [foreign]

    def test_dry_run_deletes_nothing(self, ecr, stub):
        old = "sha256:" + "1" * 64
        expect_list(stub, {A: [oci_ecr.content_tag(A)], old: []})

        assert oci_ecr.garbage_collect(copier(ecr), [A], dry_run=True).deleted == [old]

    def test_empty_keep_set_is_refused(self, ecr):
        with pytest.raises(ValueError, match="empty keep set"):
            oci_ecr.garbage_collect(copier(ecr), [])


class FakeEcr:
    """An in-memory ECR with the checks the real one makes, safe across threads."""

    def __init__(self):
        self.lock = threading.Lock()
        self.blobs = {}
        self.uploads = {}
        self.upload_count = 0
        self.images = {}
        self.calls = []

    def _call(self, name, kwargs):
        assert kwargs.pop("registryId") == ACCOUNT
        assert kwargs.pop("repositoryName") == REPO_NAME
        with self.lock:
            self.calls.append(name)

    def batch_check_layer_availability(self, **kw):
        self._call("check", kw)
        assert 1 <= len(kw["layerDigests"]) <= 100, "ECR takes at most 100 per call"
        layers = [
            {"layerDigest": d, "layerAvailability": "AVAILABLE"}
            for d in kw["layerDigests"]
            if d in self.blobs
        ]
        return {"layers": layers, "failures": []}

    def initiate_layer_upload(self, **kw):
        self._call("initiate", kw)
        with self.lock:
            self.upload_count += 1
            upload_id = f"u{self.upload_count}"
            self.uploads[upload_id] = bytearray()
        return {"uploadId": upload_id, "partSize": 100}

    def upload_layer_part(self, **kw):
        self._call("part", kw)
        buffer = self.uploads[kw["uploadId"]]
        assert kw["partFirstByte"] == len(buffer), (
            "parts of one upload must arrive in order"
        )
        assert len(kw["layerPartBlob"]) <= 100
        buffer.extend(kw["layerPartBlob"])
        return {"lastByteReceived": kw["partLastByte"]}

    def complete_layer_upload(self, **kw):
        self._call("complete", kw)
        data = bytes(self.uploads.pop(kw["uploadId"]))
        assert sha(data) == kw["layerDigests"][0]
        with self.lock:
            self.blobs[sha(data)] = data
        return {"layerDigest": sha(data)}

    def list_images(self, **kw):
        self._call("list", kw)
        return {
            "imageIds": [
                {"imageDigest": d, "imageTag": t}
                for d, (_, tags) in self.images.items()
                for t in tags
            ]
        }

    def put_image(self, **kw):
        self._call("put", kw)
        manifest = kw["imageManifest"].encode()
        digest = sha(manifest)
        for descriptor in [json.loads(manifest)["config"]] + json.loads(manifest)[
            "layers"
        ]:
            assert descriptor["digest"] in self.blobs
        with self.lock:
            self.images.setdefault(digest, (manifest, set()))[1].add(kw["imageTag"])
        return {"image": {"imageId": {"imageDigest": digest}}}

    def describe_images(self, **kw):
        self._call("describe", kw)
        assert 1 <= len(kw["imageIds"]) <= 100, "ECR takes at most 100 per call"
        return {
            "imageDetails": [
                {
                    "imageDigest": i["imageDigest"],
                    "imageTags": sorted(self.images[i["imageDigest"]][1]),
                }
                for i in kw["imageIds"]
                if i["imageDigest"] in self.images
            ]
        }


class TestConcurrentCopy:
    def test_parallel_copy_stores_every_byte_once_and_a_rerun_stores_nothing(
        self, tmp_path
    ):
        """16 workers, 100-byte parts: every blob arrives whole, in order, exactly once."""
        fake = FakeEcr()
        first = copier(fake, workers=16, manifest_workers=16, put_workers=4).copy(
            images()
        )

        assert first.blobs_uploaded == 4
        assert fake.calls.count("complete") == 4
        assert fake.calls.count("part") == sum((s + 99) // 100 for s in SIZES.values())
        for digest in SIZES:
            assert fake.blobs[digest] == blob(digest)
        assert {d: m for d, (m, _) in fake.images.items()} == {A: blob(A), B: blob(B)}

        fake.calls.clear()
        second = copier(fake, workers=16).copy(images())

        assert second.blobs_uploaded == 0 and second.images_present == 2
        assert sorted(fake.calls) == ["check", "describe", "list"]

    def test_one_failing_blob_stops_the_rest(self, tmp_path):
        """One worker, largest blob first and corrupt: nothing after it is started."""
        root = corrupt(tmp_path, CONFIG_B)
        fake = FakeEcr()

        with pytest.raises(oci_ecr.DigestMismatchError):
            copier(fake, root=root, workers=1).copy(images(root))

        assert fake.calls.count("initiate") == 1
        assert fake.calls.count("put") == 0

    def test_a_copier_can_run_again_after_a_failure(self, tmp_path):
        """The stop flag and the counters belong to one copy, not to the Copier."""
        root = corrupt(tmp_path, CONFIG_B)
        fake = FakeEcr()
        reused = copier(fake, root=root, workers=1)
        with pytest.raises(oci_ecr.DigestMismatchError):
            reused.copy(images(root))
        (root / "blobs" / "sha256" / CONFIG_B[7:]).write_bytes(blob(CONFIG_B))

        result = reused.copy(images(root))

        assert result.complete and result.remaining_blobs == []
        assert result.blobs_uploaded == 4 and result.calls["InitiateLayerUpload"] == 4

    def test_every_batched_call_stays_within_ecrs_limit_of_100(self, tmp_path):
        """101 images, each with its own layer: 102 blobs to check and 101 to describe."""
        root = many_image_layout(tmp_path, 101)
        fake = FakeEcr()

        result = copier(fake, root=root, workers=8).copy(images(root))

        assert result.complete and result.verify.found == 101
        assert fake.calls.count("check") == 2
        assert fake.calls.count("describe") == 2


def many_image_layout(tmp_path, count):
    """`count` images sharing one config, each with a distinct one-part layer."""
    root = tmp_path / "many"
    blobs = root / "blobs" / "sha256"
    blobs.mkdir(parents=True)
    (root / "oci-layout").write_text('{"imageLayoutVersion": "1.0.0"}')
    config = b'{"architecture": "arm64", "os": "linux"}'
    (blobs / sha(config)[7:]).write_bytes(config)
    records = []
    for index in range(count):
        layer = f"layer {index}".encode()
        (blobs / sha(layer)[7:]).write_bytes(layer)
        manifest = json.dumps(
            {
                "schemaVersion": 2,
                "mediaType": OCI,
                "config": {
                    "mediaType": "application/vnd.oci.image.config.v1+json",
                    "digest": sha(config),
                    "size": len(config),
                },
                "layers": [
                    {
                        "mediaType": "application/vnd.oci.image.layer.v1.tar+gzip",
                        "digest": sha(layer),
                        "size": len(layer),
                    }
                ],
            }
        ).encode()
        (blobs / sha(manifest)[7:]).write_bytes(manifest)
        records.append({"key": f"img-{index}", "digest": sha(manifest)})
    (root / "images.json").write_text(
        json.dumps({"schemaVersion": 1, "images": records})
    )
    return root


class TestReviewRegressions:
    def test_the_deadline_is_read_when_each_blob_starts(self, ecr, stub):
        """Two blobs fit, then time runs out: the rest are deferred, mid-copy."""
        clock = iter([900.0, 900.0, 60.0, 60.0])
        expect_check(stub)
        expect_upload(stub, CONFIG_B, blob(CONFIG_B))
        expect_upload(stub, CONFIG_A, blob(CONFIG_A))

        result = copier(ecr, deadline=lambda: next(clock)).copy(images())

        assert not result.complete
        assert result.blobs_uploaded == 2
        assert result.remaining_blobs == [LAYER_B, SHARED]

    def test_the_deadline_counts_the_blobs_own_upload_time(self, ecr, stub):
        """A blob is not started when the time left covers the reserve but not it."""
        expect_check(stub)
        # 125 s left: the reserve (120 s) plus 5 s, at 100 bytes per second, fits
        # the 181- and 182-byte layers (1.8 s) and not the 584- and 779-byte configs.
        expect_upload(stub, LAYER_B, blob(LAYER_B))
        expect_upload(stub, SHARED, blob(SHARED))

        result = copier(ecr, deadline=lambda: 125.0, blob_bytes_per_second=100).copy(
            images()
        )

        assert not result.complete
        assert result.remaining_blobs == [CONFIG_B, CONFIG_A]
        assert result.blobs_uploaded == 2

    def test_the_blob_estimate_is_capped_so_a_huge_blob_still_starts(self, ecr):
        huge = 3 * 1024**3
        plain = copier(ecr)
        assert plain.blob_seconds(huge) == oci_ecr.MAX_BLOB_ESTIMATE_SECONDS
        assert plain.blob_seconds(2 * 1024 * 1024) == pytest.approx(1.0)
        # A fresh 900 s invocation always has room for the largest estimate.
        assert oci_ecr.DEFAULT_RESERVE_SECONDS + oci_ecr.MAX_BLOB_ESTIMATE_SECONDS < 890
        assert copier(ecr, blob_bytes_per_second=None).blob_seconds(huge) == 0.0

    def test_verify_reports_images_missing_their_content_tag(self, ecr, stub):
        expect_describe(stub, [A, B], tag=False)

        verify = copier(ecr).verify([A, B])

        assert verify.ok and verify.untagged == sorted([A, B])

    def test_verify_lists_the_repository_once_however_many_batches_miss(
        self, ecr, stub
    ):
        digests = ["sha256:%064x" % n for n in range(150)]
        stub.add_client_error("describe_images", "ImageNotFoundException", "not found")
        expect_list(stub, {d: [oci_ecr.content_tag(d)] for d in digests[1:]})
        expect_describe(stub, digests[1:100])
        stub.add_client_error("describe_images", "ImageNotFoundException", "not found")
        expect_describe(stub, digests[100:])

        verify = copier(ecr).verify(digests)

        assert verify.missing == [digests[0]] and verify.found == 149

    def test_list_images_follows_next_token(self, ecr, stub):
        other = "sha256:" + "4" * 64
        stub.add_response(
            "list_images",
            {
                "imageIds": [{"imageDigest": A, "imageTag": oci_ecr.content_tag(A)}],
                "nextToken": "page2",
            },
            repo(maxResults=1000),
        )
        stub.add_response(
            "list_images",
            {"imageIds": [{"imageDigest": other}]},
            repo(maxResults=1000, nextToken="page2"),
        )

        result = oci_ecr.garbage_collect(copier(ecr), [A], dry_run=True)

        assert result.deleted == [other]

    def test_gc_keeps_images_whose_tags_only_look_like_content_tags(self, ecr, stub):
        signature = "sha256:" + "5" * 64
        release = "sha256:" + "6" * 64
        expect_list(
            stub,
            {
                A: [oci_ecr.content_tag(A)],
                signature: [oci_ecr.content_tag(A) + ".sig"],
                release: ["sha256-release-candidate"],
            },
        )

        result = oci_ecr.garbage_collect(copier(ecr), [A], dry_run=True)

        assert result.deleted == [] and result.kept_foreign == [signature, release]

    def test_tag_conflict_message_does_not_repeat_itself(self, ecr, stub):
        expect_check(stub, available=set(SIZES))
        expect_list(stub)
        stub.add_client_error(
            "put_image", "ImageTagAlreadyExistsException", "tag exists"
        )

        with pytest.raises(oci_ecr.AwsCallError) as caught:
            copier(ecr).copy(images())

        message = str(caught.value)
        assert message.count("PutImage on") == 1
        assert "tag exists" in message and "pushed it by hand" in message

    def test_s3_transport_failure_is_a_copier_error(self):
        from botocore.exceptions import EndpointConnectionError

        class Unreachable:
            def get_object(self, **kwargs):
                raise EndpointConnectionError(endpoint_url="https://s3.example")

        source = oci_ecr.S3Source("artifacts", "v/images", s3_client=Unreachable())
        with pytest.raises(oci_ecr.AwsCallError, match="EndpointConnectionError"):
            oci_ecr.load_images_manifest(source)

    def test_unreadable_local_file_is_a_layout_error(self, tmp_path):
        root = tmp_path / "layout"
        root.mkdir()
        (root / "oci-layout").write_text("{}")
        (root / "images.json").mkdir()

        with pytest.raises(oci_ecr.LayoutError, match="cannot read images.json"):
            oci_ecr.load_images_manifest(oci_ecr.DirSource(str(root)))


class TestRoundTwoRegressions:
    def test_images_left_untagged_are_logged(self, ecr, stub):
        """A retag ECR answers with 'already exists' leaves the image untagged."""
        lines = []
        expect_check(stub, available=set(SIZES))
        expect_list(stub, {A: [], B: []})
        stub.add_client_error("put_image", "ImageAlreadyExistsException", "exists")
        stub.add_client_error("put_image", "ImageAlreadyExistsException", "exists")
        expect_describe(stub, [A, B], tag=False)

        result = copier(ecr, log=lines.append).copy(images())

        assert result.verify.untagged == sorted([A, B])
        assert (result.images_tagged, result.images_present) == (0, 2)
        assert any("without their content tag" in line for line in lines)

    def test_a_manifest_that_is_not_utf8_is_a_layout_error(self, ecr, stub):
        manifest = oci_ecr.ImageManifest(
            digest=A, data=b"\xff\xfe", media_type=OCI, blobs=[]
        )
        with pytest.raises(oci_ecr.LayoutError, match="not UTF-8"):
            copier(ecr).put_image(manifest)
