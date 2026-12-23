# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Tests for `idp_sdk._core.image_bootstrap_handler`, the image bootstrap custom resource.

The handler is driven the way CloudFormation drives it: an event in, and a response
PUT to the pre-signed ``ResponseURL``, captured here from ``urllib``. The AWS services
it calls are in-memory fakes that make the checks the real ones make (ECR's
``DescribeImages`` fails the whole call for one missing digest, an ``IMMUTABLE``
repository refuses a second ``PutImage`` of the same tag, CloudFormation's
``ListImports`` answers an unimported export with a ``ValidationError``), so a test
asserts both what the handler answered and what it changed.

The layouts are built here, in memory, from a few small blobs, because the handler's
behaviour depends on which digests two generations share, which a test must control.
"""

import hashlib
import io
import json
import logging
import shutil
import threading
import urllib.error

import boto3
import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from moto import mock_aws
from test_oci_ecr import FIXTURE

from idp_sdk._core import image_bootstrap_handler as h
from idp_sdk._core import image_publish, oci_ecr

REGION = "us-west-2"
ACCOUNT = "123456789012"
REPO_NAME = "idp1-imagerepository-abc"
REPO_URI = f"{ACCOUNT}.dkr.ecr.{REGION}.amazonaws.com/{REPO_NAME}"
BUCKET = "artifacts-bucket"
STACK_ID = f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:stack/IDP1/0a1b2c3d"
FUNCTION_ARN = (
    f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:IDP1-ImageBootstrapFunction-x"
)
OCI = "application/vnd.oci.image.manifest.v1+json"
RESPONSE_URL = (
    "https://cloudformation-custom-resource-response.s3.amazonaws.com/r?sig=x"
)


def sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def client_error(operation, code, message="", status=400):
    return ClientError(
        {
            "Error": {"Code": code, "Message": message},
            "ResponseMetadata": {"HTTPStatusCode": status},
        },
        operation,
    )


# --- a layout, in S3 -------------------------------------------------------------


class Layouts:
    """Builds OCI layouts into a fake bucket, one image list per version.

    Each list is written as the publisher writes it: under its content-addressed
    key, which ``key`` returns because it is what the templates are stamped with,
    and as ``images.json`` (``legacy_key``), which a re-publish replaces.
    """

    def __init__(self, s3):
        self.s3 = s3

    def publish(self, version, images):
        """``images`` is ``key -> list of layer bytes``; returns ``key -> digest``."""
        prefix = f"idp/{version}/images"
        records, digests = [], {}
        for key, layers in images.items():
            config = json.dumps({"architecture": "arm64", "key": key}).encode()
            descriptors = []
            for data in [config] + list(layers):
                self.s3.put(f"{prefix}/blobs/sha256/{sha(data)[7:]}", data)
                descriptors.append({"digest": sha(data), "size": len(data)})
            manifest = json.dumps(
                {
                    "schemaVersion": 2,
                    "mediaType": OCI,
                    "config": dict(
                        descriptors[0],
                        mediaType="application/vnd.oci.image.config.v1+json",
                    ),
                    "layers": [
                        dict(d, mediaType="application/vnd.oci.image.layer.v1.tar+gzip")
                        for d in descriptors[1:]
                    ],
                },
                separators=(",", ":"),
            ).encode()
            self.s3.put(f"{prefix}/blobs/sha256/{sha(manifest)[7:]}", manifest)
            records.append({"key": key, "digest": sha(manifest), "mediaType": OCI})
            digests[key] = sha(manifest)
        index = json.dumps({"schemaVersion": 1, "images": records}).encode()
        index_sha256 = hashlib.sha256(index).hexdigest()
        content_key = f"{prefix}/manifests/sha256-{index_sha256}.json"
        self.s3.put(content_key, index)
        self.s3.put(f"{prefix}/images.json", index)
        return {
            "key": content_key,
            "legacy_key": f"{prefix}/images.json",
            "sha256": index_sha256,
            "digests": digests,
        }


class FakeS3:
    def __init__(self):
        self.objects = {}
        self.lock = threading.Lock()

    def put(self, key, data):
        self.objects[(BUCKET, key)] = data

    def get_object(self, Bucket, Key, Range=None):
        data = self.objects.get((Bucket, Key))
        if data is None:
            raise client_error(
                "GetObject", "NoSuchKey", "The specified key does not exist."
            )
        if Range:
            first, last = (int(x) for x in Range[len("bytes=") :].split("-"))
            data = data[first : last + 1]
        return {"Body": io.BytesIO(data)}


class FakeEcr:
    """An in-memory IMMUTABLE ECR repository, safe across threads."""

    def __init__(self):
        self.lock = threading.Lock()
        self.blobs = {}
        self.uploads = {}
        self.images = {}  # digest -> (manifest bytes, set of tags)
        self.calls = []
        self.deleted = []

    def _call(self, name, kw):
        assert kw.pop("registryId") == ACCOUNT
        assert kw.pop("repositoryName") == REPO_NAME
        with self.lock:
            self.calls.append(name)

    def writes(self):
        return [
            c
            for c in self.calls
            if c in ("InitiateLayerUpload", "PutImage", "BatchDeleteImage")
        ]

    def batch_check_layer_availability(self, **kw):
        self._call("BatchCheckLayerAvailability", kw)
        return {
            "layers": [
                {"layerDigest": d, "layerAvailability": "AVAILABLE"}
                for d in kw["layerDigests"]
                if d in self.blobs
            ],
            "failures": [],
        }

    def initiate_layer_upload(self, **kw):
        self._call("InitiateLayerUpload", kw)
        with self.lock:
            upload_id = f"u{len(self.uploads) + len(self.blobs)}-{len(self.calls)}"
            self.uploads[upload_id] = bytearray()
        return {"uploadId": upload_id, "partSize": 64}

    def upload_layer_part(self, **kw):
        self._call("UploadLayerPart", kw)
        buffer = self.uploads[kw["uploadId"]]
        assert kw["partFirstByte"] == len(buffer)
        buffer.extend(kw["layerPartBlob"])
        return {"lastByteReceived": kw["partLastByte"]}

    def complete_layer_upload(self, **kw):
        self._call("CompleteLayerUpload", kw)
        data = bytes(self.uploads.pop(kw["uploadId"]))
        assert sha(data) == kw["layerDigests"][0]
        with self.lock:
            self.blobs[sha(data)] = data
        return {"layerDigest": sha(data)}

    def list_images(self, **kw):
        self._call("ListImages", kw)
        ids = []
        for digest, (_, tags) in self.images.items():
            ids.extend({"imageDigest": digest, "imageTag": t} for t in sorted(tags))
            if not tags:
                ids.append({"imageDigest": digest})
        return {"imageIds": ids}

    def put_image(self, **kw):
        self._call("PutImage", kw)
        manifest = kw["imageManifest"].encode()
        digest = sha(manifest)
        parsed = json.loads(manifest)
        for descriptor in [parsed["config"]] + parsed["layers"]:
            if descriptor["digest"] not in self.blobs:
                raise client_error("PutImage", "LayersNotFoundException", "missing")
        with self.lock:
            if digest in self.images and kw.get("imageTag") in self.images[digest][1]:
                raise client_error("PutImage", "ImageAlreadyExistsException", "exists")
            self.images.setdefault(digest, (manifest, set()))[1].add(kw["imageTag"])
        return {"image": {"imageId": {"imageDigest": digest}}}

    def describe_images(self, **kw):
        self._call("DescribeImages", kw)
        wanted = [i["imageDigest"] for i in kw["imageIds"]]
        if any(d not in self.images for d in wanted):
            raise client_error("DescribeImages", "ImageNotFoundException", "not found")
        return {
            "imageDetails": [
                {
                    "imageDigest": d,
                    "imageTags": sorted(self.images[d][1]),
                    "imageManifestMediaType": OCI,
                }
                for d in wanted
            ]
        }

    def batch_delete_image(self, **kw):
        self._call("BatchDeleteImage", kw)
        deleted = []
        for image_id in kw["imageIds"]:
            with self.lock:
                if self.images.pop(image_id["imageDigest"], None) is not None:
                    deleted.append({"imageDigest": image_id["imageDigest"]})
                    self.deleted.append(image_id["imageDigest"])
        return {"imageIds": deleted, "failures": []}


class FakeCloudFormation:
    def __init__(self, status="CREATE_IN_PROGRESS", imports=None):
        self.status = status
        self.imports = imports or {}
        self.calls = []

    def describe_stacks(self, StackName):
        self.calls.append(("DescribeStacks", StackName))
        if self.status is None:
            raise client_error(
                "DescribeStacks",
                "ValidationError",
                f"Stack with id {StackName} does not exist",
            )
        if isinstance(self.status, Exception):
            raise self.status
        return {"Stacks": [{"StackId": StackName, "StackStatus": self.status}]}

    def list_imports(self, ExportName, NextToken=None):
        self.calls.append(("ListImports", ExportName, NextToken))
        value = self.imports.get(ExportName)
        if isinstance(value, Exception):
            raise value
        if not value:
            raise client_error(
                "ListImports",
                "ValidationError",
                f"Export '{ExportName}' is not imported by any stack.",
            )
        pages = value if isinstance(value[0], list) else [value]
        index = int(NextToken or 0)
        response = {"Imports": pages[index]}
        if index + 1 < len(pages):
            response["NextToken"] = str(index + 1)
        return response

    def list_stack_resources(self, StackName, NextToken=None):
        """``self.resources``: pages of ``(logical id, status[, physical id])``, or an
        exception."""
        self.calls.append(("ListStackResources", StackName, NextToken))
        resources = getattr(self, "resources", [[]])
        if isinstance(resources, Exception):
            raise resources
        index = int(NextToken or 0)
        response = {
            "StackResourceSummaries": [
                {
                    "LogicalResourceId": row[0],
                    "ResourceStatus": row[1],
                    "PhysicalResourceId": row[2] if len(row) > 2 else f"IDP1-{row[0]}",
                }
                for row in resources[index]
            ]
        }
        if index + 1 < len(resources):
            response["NextToken"] = str(index + 1)
        return response


class FakeLambda:
    def __init__(self):
        self.invocations = []

    def invoke(self, FunctionName, InvocationType, Payload):
        self.invocations.append(
            {
                "FunctionName": FunctionName,
                "InvocationType": InvocationType,
                "Payload": json.loads(Payload),
            }
        )
        return {"StatusCode": 202}


GOOD_KEY_META = {
    "AWSAccountId": ACCOUNT,
    "KeyManager": "CUSTOMER",
    "KeySpec": "SYMMETRIC_DEFAULT",
    "KeyUsage": "ENCRYPT_DECRYPT",
    "KeyState": "Enabled",
}


class FakeKms:
    """``DescribeKey``: the metadata set here, or a ``NotFoundException``."""

    def __init__(self):
        self.keys = {}
        self.calls = []

    def describe_key(self, KeyId):
        self.calls.append(KeyId)
        if KeyId not in self.keys:
            raise client_error("DescribeKey", "NotFoundException", f"{KeyId} not found")
        return {"KeyMetadata": dict(self.keys[KeyId], KeyId=KeyId)}


class FakeDynamoDB:
    """``DescribeTable``: ``self.tables[name]`` is the table's KMS key ARN ("" for
    none), or an exception; a missing name is ``ResourceNotFoundException``."""

    def __init__(self):
        self.tables = {}
        #: ``name -> index names`` the table has; a table named only here has no key.
        self.indexes = {}
        self.calls = []

    def describe_table(self, TableName):
        self.calls.append(TableName)
        if TableName not in self.tables and TableName not in self.indexes:
            raise client_error(
                "DescribeTable", "ResourceNotFoundException", f"{TableName} not found"
            )
        key = self.tables.get(TableName, "")
        if isinstance(key, Exception):
            raise key
        table = {"TableName": TableName}
        if TableName in self.indexes:
            table["GlobalSecondaryIndexes"] = [
                {"IndexName": name, "IndexStatus": "ACTIVE"}
                for name in self.indexes[TableName]
            ]
        if key:
            table["SSEDescription"] = {
                "Status": "ENABLED",
                "SSEType": "KMS",
                "KMSMasterKeyArn": key,
            }
        return {"Table": table}


class Context:
    """A Lambda context whose remaining time follows ``seconds`` (then its last value)."""

    def __init__(self, seconds=(900.0,)):
        self.seconds = list(seconds)
        self.lock = threading.Lock()
        self.invoked_function_arn = FUNCTION_ARN
        self.log_stream_name = "2026/12/17/[$LATEST]abc"

    def get_remaining_time_in_millis(self):
        with self.lock:
            value = self.seconds.pop(0) if len(self.seconds) > 1 else self.seconds[0]
        return int(value * 1000)


class World:
    def __init__(self, monkeypatch, status="CREATE_IN_PROGRESS", imports=None):
        self.s3 = FakeS3()
        self.ecr = FakeEcr()
        self.cfn = FakeCloudFormation(status, imports)
        self.lam = FakeLambda()
        self.kms = FakeKms()
        self.dynamodb = FakeDynamoDB()
        self.layouts = Layouts(self.s3)
        self.responses = []
        self.clock = [1_000_000.0]
        self.services = {
            "s3": self.s3,
            "ecr": self.ecr,
            "cloudformation": self.cfn,
            "lambda": self.lam,
            "kms": self.kms,
            "dynamodb": self.dynamodb,
        }
        monkeypatch.setattr(h, "client", lambda service, region: self.services[service])
        monkeypatch.setattr(h, "now", lambda: self.clock[0])
        monkeypatch.setattr(h.urllib.request, "urlopen", self._urlopen)
        monkeypatch.setattr(h.time, "sleep", lambda _s: None)
        self.fail_puts = 0

    def _urlopen(self, request, timeout=None):
        assert request.get_method() == "PUT"
        assert request.full_url == RESPONSE_URL
        if self.fail_puts:
            self.fail_puts -= 1
            raise urllib.error.URLError("connection reset")
        body = request.data
        assert len(body) <= 4096, "CloudFormation refuses a response over 4096 bytes"
        self.responses.append(json.loads(body))

        class _Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        return _Response()

    @property
    def response(self):
        assert len(self.responses) == 1, self.responses
        return self.responses[0]

    def run(self, event, context=None):
        self.responses.clear()
        return h.handler(event, context or Context())


def copy_props(layout=None, **extra):
    props = {
        "ServiceToken": FUNCTION_ARN,
        "Mode": "copy",
        "RepositoryUri": REPO_URI,
        "UrlSuffix": "amazonaws.com",
        "SourceBucket": BUCKET,
        "ManifestKey": layout["key"] if layout else "",
        "ManifestSha256": layout["sha256"] if layout else "",
        "ReleaseVersion": "0.7.0",
    }
    props.update(extra)
    return props


def event(request, props, old=None, physical=None, logical="ImageBootstrap"):
    body = {
        "RequestType": request,
        "ResponseURL": RESPONSE_URL,
        "StackId": STACK_ID,
        "RequestId": "req-1",
        "ResourceType": "Custom::IdpImageBootstrap",
        "LogicalResourceId": logical,
        "ResourceProperties": props,
    }
    if old is not None:
        body["OldResourceProperties"] = old
    if physical is not None:
        body["PhysicalResourceId"] = physical
    return body


@pytest.fixture
def world(monkeypatch):
    return World(monkeypatch)


def layer(n, size=150):
    return (f"layer-{n}-".encode() * size)[:size]


# --- copy: Create --------------------------------------------------------------------


class TestCreate:
    def test_create_copies_every_image_and_answers_with_the_generation(self, world):
        v1 = world.layouts.publish("1", {"a": [layer(1), layer(2)], "b": [layer(1)]})

        world.run(event("Create", copy_props(v1)))

        response = world.response
        assert response["Status"] == "SUCCESS", response["Reason"]
        assert response["PhysicalResourceId"] == h.generation_id(
            set(v1["digests"].values())
        )
        assert response["Data"] == {"RepositoryUri": REPO_URI, "ImageCount": "2"}
        assert set(world.ecr.images) == set(v1["digests"].values())
        for digest in v1["digests"].values():
            assert world.ecr.images[digest][1] == {oci_ecr.content_tag(digest)}
        # The shared layer went up once.
        assert world.ecr.calls.count("CompleteLayerUpload") == 4

    def test_a_release_with_no_layout_copies_nothing(self, world):
        world.run(event("Create", copy_props()))

        assert world.response["Status"] == "SUCCESS"
        assert "no image layout" in world.response["Reason"]
        assert world.ecr.calls == []

    def test_a_manifest_replaced_after_publishing_is_refused(self, world):
        v1 = world.layouts.publish("1", {"a": [layer(1)]})

        world.run(event("Create", copy_props(legacy(v1), ManifestSha256="0" * 64)))

        assert world.response["Status"] == "FAILED"
        assert "digest mismatch" in world.response["Reason"]
        assert world.ecr.writes() == []

    def test_a_failed_create_answers_with_a_stable_physical_id(self, world):
        world.run(
            event(
                "Create", copy_props({"key": "idp/1/images/images.json", "sha256": ""})
            )
        )

        assert world.response["Status"] == "FAILED"
        assert world.response["PhysicalResourceId"] == "IDP1-ImageBootstrap"

    def test_a_dual_stack_repository_host_is_refused(self, world):
        v1 = world.layouts.publish("1", {"a": [layer(1)]})
        uri = f"{ACCOUNT}.dkr-ecr.{REGION}.on.aws/{REPO_NAME}"

        world.run(event("Create", copy_props(v1, RepositoryUri=uri)))

        assert world.response["Status"] == "FAILED"
        assert "standard ECR endpoint" in world.response["Reason"]

    def test_an_unknown_mode_fails(self, world):
        world.run(event("Create", copy_props(Mode="mirror")))

        assert world.response["Status"] == "FAILED"
        assert "Mode 'mirror'" in world.response["Reason"]


# --- copy: Update and the two generations ------------------------------------------------


def repo_digests(world):
    return set(world.ecr.images)


class TestUpdateGarbageCollection:
    def test_keeps_exactly_the_current_and_previous_generations(self, world):
        world.cfn.status = "UPDATE_IN_PROGRESS"
        v1 = world.layouts.publish("1", {"a": [layer(1)], "b": [layer(2)]})
        v2 = world.layouts.publish("2", {"a": [layer(1)], "b": [layer(3)]})
        v3 = world.layouts.publish("3", {"a": [layer(4)], "b": [layer(3)]})
        d1, d2, d3 = (set(v["digests"].values()) for v in (v1, v2, v3))
        world.run(event("Create", copy_props(v1)))

        world.run(event("Update", copy_props(v2), old=copy_props(v1), physical="p"))
        assert world.response["Status"] == "SUCCESS"
        assert repo_digests(world) == d1 | d2

        world.run(event("Update", copy_props(v3), old=copy_props(v2), physical="p"))
        assert world.response["Status"] == "SUCCESS"
        assert repo_digests(world) == d2 | d3
        assert set(world.ecr.deleted) == d1 - d2 - d3
        assert "1 images of older generations deleted" in world.response["Reason"]

    def test_an_unchanged_update_keeps_the_images_in_use_for_the_next_one(self, world):
        """The gap a tag-based record had: A, B, B again, then C must keep B."""
        world.cfn.status = "UPDATE_IN_PROGRESS"
        va = world.layouts.publish("a", {"f": [layer(10)]})
        vb = world.layouts.publish("b", {"f": [layer(11)]})
        vc = world.layouts.publish("c", {"f": [layer(12)]})
        da, db, dc = (set(v["digests"].values()) for v in (va, vb, vc))
        world.run(event("Create", copy_props(va)))
        world.run(event("Update", copy_props(vb), old=copy_props(va), physical="p"))

        world.ecr.calls.clear()
        world.run(
            event(
                "Update",
                copy_props(vb, ReleaseVersion="0.7.1"),
                old=copy_props(vb),
                physical="p",
            )
        )
        assert world.response["Status"] == "SUCCESS"
        assert (
            "PutImage" not in world.ecr.calls
            and "InitiateLayerUpload" not in world.ecr.calls
        )
        assert repo_digests(world) == db

        world.run(event("Update", copy_props(vc), old=copy_props(vb), physical="p"))
        assert repo_digests(world) == db | dc
        assert da.isdisjoint(repo_digests(world))

    def test_an_unreadable_previous_manifest_deletes_nothing(self, world):
        world.cfn.status = "UPDATE_IN_PROGRESS"
        v1 = world.layouts.publish("1", {"a": [layer(1)]})
        v2 = world.layouts.publish("2", {"a": [layer(2)]})
        stray = world.layouts.publish("0", {"a": [layer(0)]})
        world.run(event("Create", copy_props(stray)))
        world.run(event("Create", copy_props(v1)))
        del world.s3.objects[(BUCKET, v1["key"])]

        world.run(event("Update", copy_props(v2), old=copy_props(v1), physical="p"))

        assert world.response["Status"] == "SUCCESS"
        assert (
            "previous manifest unreadable, nothing deleted" in world.response["Reason"]
        )
        assert "BatchDeleteImage" not in world.ecr.calls
        assert set(stray["digests"].values()) <= repo_digests(world)

    def test_an_image_tagged_by_someone_else_is_kept(self, world):
        world.cfn.status = "UPDATE_IN_PROGRESS"
        v1 = world.layouts.publish("1", {"a": [layer(1)]})
        v2 = world.layouts.publish("2", {"a": [layer(2)]})
        v3 = world.layouts.publish("3", {"a": [layer(3)]})
        world.run(event("Create", copy_props(v1)))
        foreign = v1["digests"]["a"]
        world.ecr.images[foreign][1].add("release-candidate")
        world.run(event("Update", copy_props(v2), old=copy_props(v1), physical="p"))

        world.run(event("Update", copy_props(v3), old=copy_props(v2), physical="p"))

        assert foreign in repo_digests(world)
        assert "1 kept as not the bootstrap's" in world.response["Reason"]

    def test_create_during_an_update_collects_nothing(self, world):
        """A Create (a new resource in an upgrade) has no previous generation."""
        world.cfn.status = "UPDATE_IN_PROGRESS"
        stray = world.layouts.publish("0", {"a": [layer(0)]})
        v1 = world.layouts.publish("1", {"a": [layer(1)]})
        world.run(event("Create", copy_props(stray)))

        world.run(event("Create", copy_props(v1)))

        assert "BatchDeleteImage" not in world.ecr.calls
        assert set(stray["digests"].values()) <= repo_digests(world)

    def test_verify_mode_never_collects(self, world):
        world.cfn.status = "UPDATE_IN_PROGRESS"
        v1 = world.layouts.publish("1", {"a": [layer(1)]})
        v2 = world.layouts.publish("2", {"a": [layer(2)]})
        world.run(event("Create", copy_props(v1)))
        world.run(event("Create", copy_props(v2)))

        world.run(
            event(
                "Update",
                copy_props(v2, Mode="verify"),
                old=copy_props(v1, Mode="verify"),
                physical="p",
            )
        )

        assert world.response["Status"] == "SUCCESS"
        assert "BatchDeleteImage" not in world.ecr.calls


# --- the two ManifestKey forms ---------------------------------------------------------


def legacy(layout):
    """``layout`` named the way a publish before the content-addressed copy named it."""
    return dict(layout, key=layout["legacy_key"])


class TestManifestKeyForms:
    def test_a_legacy_images_json_key_is_still_read(self, world):
        v1 = world.layouts.publish("1", {"a": [layer(1)], "b": [layer(2)]})

        world.run(event("Create", copy_props(legacy(v1))))

        assert world.response["Status"] == "SUCCESS", world.response["Reason"]
        assert repo_digests(world) == set(v1["digests"].values())

    def test_a_content_addressed_key_is_read_from_the_same_layout(self, world):
        v1 = world.layouts.publish("1", {"a": [layer(1)], "b": [layer(2)]})
        del world.s3.objects[(BUCKET, v1["legacy_key"])]

        world.run(event("Create", copy_props(v1)))

        assert world.response["Status"] == "SUCCESS", world.response["Reason"]
        assert repo_digests(world) == set(v1["digests"].values())

    def test_a_key_whose_hash_is_not_manifest_sha256_is_refused(self, world):
        v1 = world.layouts.publish("1", {"a": [layer(1)]})
        v2 = world.layouts.publish("2", {"a": [layer(2)]})

        world.run(event("Create", copy_props(v1, ManifestSha256=v2["sha256"])))

        assert world.response["Status"] == "FAILED"
        assert "ManifestSha256" in world.response["Reason"]
        assert v1["sha256"] in world.response["Reason"]
        assert world.ecr.writes() == []

    def test_a_content_addressed_key_whose_bytes_differ_is_refused(self, world):
        """With no ManifestSha256 the name's own hash still checks the bytes."""
        v1 = world.layouts.publish("1", {"a": [layer(1)]})
        v2 = world.layouts.publish("2", {"a": [layer(2)]})
        world.s3.put(v1["key"], world.s3.objects[(BUCKET, v2["key"])])

        world.run(event("Create", copy_props(v1, ManifestSha256="")))

        assert world.response["Status"] == "FAILED"
        assert "digest mismatch" in world.response["Reason"]
        assert world.ecr.writes() == []

    @pytest.mark.parametrize(
        "key",
        [
            "idp/1/images/other.json",
            "idp/1/images/manifests/sha256-abc.json",
            "idp/1/images/manifests/" + "a" * 64 + ".json",
            "idp/1/images/blobs/sha256-" + "a" * 64 + ".json",
        ],
    )
    def test_a_key_of_neither_form_is_refused(self, world, key):
        world.run(event("Create", copy_props({"key": key, "sha256": ""})))

        assert world.response["Status"] == "FAILED"
        assert "names neither an images.json" in world.response["Reason"]

    def _stray_then(self, world):
        """A repository holding a stray image and version 1's, deployed by its key."""
        world.cfn.status = "UPDATE_IN_PROGRESS"
        stray = world.layouts.publish("0", {"a": [layer(0)]})
        v1 = world.layouts.publish("1", {"a": [layer(1)]})
        world.run(event("Create", copy_props(stray)))
        world.run(event("Create", copy_props(v1)))
        # Version 1 is published again with other images while the stack still
        # names the first publish in its properties.
        world.layouts.publish("1", {"a": [layer(7)]})
        v2 = world.layouts.publish("2", {"a": [layer(2)]})
        return stray, v1, v2

    def test_gc_reads_the_previous_generation_from_its_content_addressed_key(
        self, world
    ):
        stray, v1, v2 = self._stray_then(world)

        world.run(event("Update", copy_props(v2), old=copy_props(v1), physical="p"))

        assert world.response["Status"] == "SUCCESS", world.response["Reason"]
        assert repo_digests(world) == set(v1["digests"].values()) | set(
            v2["digests"].values()
        )
        assert set(world.ecr.deleted) == set(stray["digests"].values())

    def test_gc_from_a_legacy_key_after_a_republish_deletes_nothing(self, world):
        """The legacy key now holds the re-publish's list, which fails the check."""
        stray, v1, v2 = self._stray_then(world)

        world.run(
            event("Update", copy_props(v2), old=copy_props(legacy(v1)), physical="p")
        )

        assert world.response["Status"] == "SUCCESS", world.response["Reason"]
        assert "previous manifest unreadable" in world.response["Reason"]
        assert world.ecr.deleted == []


# --- a re-publish while a stack deploys ---------------------------------------------------


@pytest.fixture
def moto_world(world, aws_credentials):
    """The handler's world with a moto bucket the real publisher uploads into."""
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(
            Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION}
        )
        world.services["s3"] = s3
        yield world


def _republish_race(world, tmp_path):
    """Publish version V, stamp a stack event from it, then publish V again.

    The second publish has a different image list (one image fewer), so it
    replaces ``images.json`` at the fixed key. Returns the first publish's
    upload result, which is what the deploying stack's template was stamped with.
    """
    s3 = world.services["s3"]
    layout = tmp_path / "oci"

    shutil.copytree(FIXTURE, layout)
    first = image_publish.upload_layout(s3, BUCKET, "idp/0.7.0", layout)
    data = json.loads((layout / "images.json").read_text())
    data["images"] = data["images"][:1]
    (layout / "images.json").write_text(json.dumps(data))
    image_publish.upload_layout(s3, BUCKET, "idp/0.7.0", layout)
    plain = s3.get_object(Bucket=BUCKET, Key="idp/0.7.0/images/images.json")
    assert plain["Body"].read() == (layout / "images.json").read_bytes()
    assert first.manifest_sha256 != image_publish.file_sha256(layout / "images.json")
    return first


class TestRepublishDuringDeploy:
    def test_the_bootstrap_reads_the_list_its_template_was_stamped_with(
        self, moto_world, tmp_path
    ):
        first = _republish_race(moto_world, tmp_path)
        stamped = {"key": first.manifest_key, "sha256": first.manifest_sha256}

        moto_world.run(event("Create", copy_props(stamped)))

        assert moto_world.response["Status"] == "SUCCESS", moto_world.response["Reason"]
        records = json.loads((FIXTURE / "images.json").read_text())["images"]
        assert len(records) == 2
        assert repo_digests(moto_world) == {r["digest"] for r in records}

    def test_the_legacy_plain_key_fails_in_the_same_sequence(
        self, moto_world, tmp_path
    ):
        """Why the stamp moved: the plain key now holds the second publish's list."""
        first = _republish_race(moto_world, tmp_path)
        stamped = {"key": first.images_json_key, "sha256": first.manifest_sha256}

        moto_world.run(event("Create", copy_props(stamped)))

        assert moto_world.response["Status"] == "FAILED"
        assert "digest mismatch" in moto_world.response["Reason"]
        assert moto_world.ecr.writes() == []


# --- Delete --------------------------------------------------------------------------


class TestDelete:
    @pytest.mark.parametrize(
        "status, why",
        [
            ("DELETE_IN_PROGRESS", "the stack is being deleted"),
            ("UPDATE_COMPLETE_CLEANUP_IN_PROGRESS", "replaced or renamed"),
            (
                "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS",
                "an update is rolling back",
            ),
            ("ROLLBACK_IN_PROGRESS", "a failed stack create"),
            (None, "no CloudFormation stack status"),
        ],
    )
    def test_delete_changes_nothing_and_says_why(self, world, status, why):
        v1 = world.layouts.publish("1", {"a": [layer(1)]})
        world.run(event("Create", copy_props(v1)))
        before = dict(world.ecr.images)
        world.ecr.calls.clear()
        world.cfn.status = status

        world.run(event("Delete", copy_props(v1), physical="images-1234"))

        assert world.response["Status"] == "SUCCESS"
        assert world.response["PhysicalResourceId"] == "images-1234"
        assert why in world.response["Reason"]
        assert world.ecr.calls == [] and world.ecr.images == before

    def test_a_stack_delete_and_a_rename_are_told_apart(self):
        stack_delete = h.classify_delete("DELETE_IN_PROGRESS")
        rename = h.classify_delete("UPDATE_COMPLETE_CLEANUP_IN_PROGRESS")
        assert stack_delete != rename
        assert "EmptyOnDelete" in stack_delete and "successor" in rename

    def test_delete_succeeds_when_the_stack_status_is_unreachable(self, world):
        world.cfn.status = EndpointConnectionError(
            endpoint_url="https://cloudformation"
        )

        world.run(event("Delete", copy_props(), physical="images-1"))

        assert world.response["Status"] == "SUCCESS"

    def test_delete_of_the_preflight_is_a_no_op_too(self, world):
        world.cfn.status = "DELETE_IN_PROGRESS"

        world.run(
            event("Delete", preflight_props(), physical="IDP1-ImageBootstrapPreflight")
        )

        assert world.response["Status"] == "SUCCESS"
        assert not [c for c in world.cfn.calls if c[0] == "ListImports"]


# --- rollback ---------------------------------------------------------------------------


class TestRollback:
    def test_an_error_during_an_update_rollback_is_answered_with_success(self, world):
        """A failed rollback strands the stack; the previous images are already there."""
        world.cfn.status = "UPDATE_ROLLBACK_IN_PROGRESS"
        gone = {"key": "idp/0/images/images.json", "sha256": ""}

        world.run(
            event("Update", copy_props(gone), old=copy_props(), physical="images-9")
        )

        assert world.response["Status"] == "SUCCESS"
        assert "ignored so that the rollback completes" in world.response["Reason"]
        assert world.response["PhysicalResourceId"] == "images-9"

    def test_the_same_error_outside_a_rollback_fails(self, world):
        world.cfn.status = "UPDATE_IN_PROGRESS"
        gone = {"key": "idp/0/images/images.json", "sha256": ""}

        world.run(
            event("Update", copy_props(gone), old=copy_props(), physical="images-9")
        )

        assert world.response["Status"] == "FAILED"
        assert world.response["PhysicalResourceId"] == "images-9"

    def test_a_rollback_update_restores_the_previous_generation_and_keeps_both(
        self, world
    ):
        world.cfn.status = "UPDATE_IN_PROGRESS"
        v1 = world.layouts.publish("1", {"a": [layer(1)]})
        v2 = world.layouts.publish("2", {"a": [layer(2)]})
        world.run(event("Create", copy_props(v1)))
        world.run(event("Update", copy_props(v2), old=copy_props(v1), physical="p"))
        world.cfn.status = "UPDATE_ROLLBACK_IN_PROGRESS"

        world.run(event("Update", copy_props(v1), old=copy_props(v2), physical="p"))

        assert world.response["Status"] == "SUCCESS"
        assert world.response["PhysicalResourceId"] == h.generation_id(
            set(v1["digests"].values())
        )
        assert repo_digests(world) == set(v1["digests"].values()) | set(
            v2["digests"].values()
        )


# --- preflight -------------------------------------------------------------------------


EXPORTS = [
    "IDP1-RegisterFeatureFunctionArn",
    "IDP1-RegisterFeatureHooksFunctionArn",
    "IDP1-ApplyFeatureConfigPresetFunctionArn",
    "IDP1-DmnEngineFunctionArn",
]


def preflight_props(name="IDP1", **extra):
    props = {
        "ServiceToken": FUNCTION_ARN,
        "Mode": "preflight",
        "StackName": name,
        "StackNameMaxLength": "25",
        "ExportsChangingThisRelease": list(EXPORTS),
        "ReleaseVersion": "0.7.0",
    }
    props.update(extra)
    return props


class TestPreflight:
    def test_a_new_stack_with_a_long_name_is_refused(self, world):
        name = "a-stack-name-of-26-chars-x"

        world.run(
            event("Create", preflight_props(name), logical="ImageBootstrapPreflight")
        )

        assert world.response["Status"] == "FAILED"
        assert (
            f"Stack Name ({name}) length (26) too long - max length 25"
            in world.response["Reason"]
        )

    def test_a_name_of_exactly_the_limit_is_accepted(self, world):
        world.run(event("Create", preflight_props("x" * 25)))

        assert world.response["Status"] == "SUCCESS", world.response["Reason"]
        assert world.response["PhysicalResourceId"] == "IDP1-ImageBootstrap"

    def test_a_long_name_refusal_is_logged_at_the_default_level(self, world, caplog):
        """The stack name check's refusal reaches the log at the stack's default
        LogLevel of WARN (it was StacknameCheckFunction's)."""
        with caplog.at_level(logging.WARNING):
            world.run(event("Create", preflight_props("a-stack-name-of-26-chars-x")))

        assert world.response["Status"] == "FAILED"
        assert any(
            "too long" in r.getMessage() or "too long" in (r.exc_text or "")
            for r in caplog.records
            if r.levelno >= logging.WARNING
        )

    def test_an_accepted_name_logs_nothing_at_the_default_level(self, world, caplog):
        with caplog.at_level(logging.WARNING):
            world.run(event("Create", preflight_props("x" * 25)))

        assert world.response["Status"] == "SUCCESS"
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]

    def test_an_upgraded_stack_is_not_refused_for_its_name(self, world):
        """The resource is new on an upgrade, so Create arrives during an update."""
        world.cfn.status = "UPDATE_IN_PROGRESS"

        world.run(event("Create", preflight_props("x" * 40)))

        assert world.response["Status"] == "SUCCESS"

    def test_an_imported_export_refuses_and_names_every_importer(self, world):
        world.cfn.status = "UPDATE_IN_PROGRESS"
        world.cfn.imports = {
            EXPORTS[0]: [["IDP1-pii-anonymizer"], ["IDP1-health-review"]],
            EXPORTS[3]: ["customer-stack"],
        }

        world.run(
            event("Update", preflight_props(), old=preflight_props(), physical="p")
        )

        reason = world.response["Reason"]
        assert world.response["Status"] == "FAILED"
        assert (
            f"{EXPORTS[0]} is imported by IDP1-health-review, IDP1-pii-anonymizer"
            in reason
        )
        assert f"{EXPORTS[3]} is imported by customer-stack" in reason
        assert "Update those stacks to this release first" in reason
        assert world.response["PhysicalResourceId"] == "p"

    #: The previous release's pattern stack repository, as CloudFormation names it.
    OLD_PATTERN_REPO = (
        "123456789012.dkr.ecr.us-east-1.amazonaws.com/"
        "idp1-patternstack-1nxmv2frv4jgd-ecrrepository-2mimk0w7pog2"
    )

    def test_the_old_pattern_repository_as_the_external_one_is_refused(self, world):
        """The upgrade's cleanup empties and deletes the previous pattern stack's
        ECRRepository, so a customer repository that is that one would lose every
        image, the released ones included."""
        world.cfn.status = "UPDATE_IN_PROGRESS"
        props = preflight_props(ExternalImageRepositoryUri=self.OLD_PATTERN_REPO)

        world.run(event("Update", props, old=preflight_props(), physical="p"))

        assert world.response["Status"] == "FAILED"
        reason = world.response["Reason"]
        assert "idp1-patternstack-1nxmv2frv4jgd-ecrrepository-2mimk0w7pog2" in reason
        assert "previous pattern stack" in reason

    @pytest.mark.parametrize(
        "uri",
        [
            "",
            "123456789012.dkr.ecr.us-east-1.amazonaws.com/my-idp-images",
            # Another stack's pattern repository is not deleted by this update.
            "123456789012.dkr.ecr.us-east-1.amazonaws.com/"
            "idp2-patternstack-abc-ecrrepository-def",
        ],
    )
    def test_any_other_external_repository_passes(self, world, uri):
        world.cfn.status = "UPDATE_IN_PROGRESS"
        props = preflight_props(ExternalImageRepositoryUri=uri)

        world.run(event("Update", props, old=preflight_props(), physical="p"))

        assert world.response["Status"] == "SUCCESS", world.response["Reason"]

    def test_the_import_check_runs_on_create_too(self, world):
        world.cfn.status = "UPDATE_IN_PROGRESS"
        world.cfn.imports = {EXPORTS[1]: ["IDP1-feature"]}

        world.run(event("Create", preflight_props()))

        assert world.response["Status"] == "FAILED"
        assert "IDP1-feature" in world.response["Reason"]

    def test_no_importer_passes(self, world):
        world.cfn.status = "UPDATE_IN_PROGRESS"

        world.run(
            event("Update", preflight_props(), old=preflight_props(), physical="p")
        )

        assert world.response["Status"] == "SUCCESS"
        assert [c[1] for c in world.cfn.calls if c[0] == "ListImports"] == EXPORTS

    @pytest.mark.parametrize(
        "status",
        ["UPDATE_ROLLBACK_IN_PROGRESS", "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS"],
    )
    def test_a_rollback_skips_the_checks(self, world, status):
        world.cfn.status = status
        world.cfn.imports = {EXPORTS[0]: ["IDP1-feature"]}

        world.run(
            event(
                "Update", preflight_props("x" * 40), old=preflight_props(), physical="p"
            )
        )

        assert world.response["Status"] == "SUCCESS"
        assert not [c for c in world.cfn.calls if c[0] == "ListImports"]

    def test_under_terraform_the_name_is_checked_and_imports_are_not(self, world):
        world.cfn.status = None
        world.cfn.imports = {EXPORTS[0]: ["IDP1-feature"]}

        world.run(event("Create", preflight_props("x" * 30)))
        assert world.response["Status"] == "FAILED"

        world.run(event("Create", preflight_props()))
        assert world.response["Status"] == "SUCCESS"
        assert not [c for c in world.cfn.calls if c[0] == "ListImports"]

    def test_an_unexpected_list_imports_error_fails_closed(self, world):
        world.cfn.status = "UPDATE_IN_PROGRESS"
        world.cfn.imports = {
            EXPORTS[2]: client_error("ListImports", "AccessDenied", "denied")
        }

        world.run(
            event("Update", preflight_props(), old=preflight_props(), physical="p")
        )

        assert world.response["Status"] == "FAILED"
        assert (
            "ListImports for IDP1-ApplyFeatureConfigPresetFunctionArn failed"
            in world.response["Reason"]
        )

    def test_an_unreachable_cloudformation_api_is_named(self, world):
        world.cfn.status = EndpointConnectionError(
            endpoint_url="https://cloudformation"
        )

        world.run(event("Create", preflight_props()))

        assert world.response["Status"] == "FAILED"
        assert f"com.amazonaws.{REGION}.cloudformation" in world.response["Reason"]


# --- the tracking table's indexes ------------------------------------------------------

INDEXES = ["TypeDateIndex", "TypeDateIndexV2", "AttributeLookupIndex"]
TABLE = "IDP1-TrackingTable-1ABCDEFGHIJ"


def index_props(**extra):
    return preflight_props(
        TrackingTableLogicalId="TrackingTable",
        TrackingTableIndexes=list(INDEXES),
        **extra,
    )


def index_event(request="Update", stack_id=STACK_ID):
    old = index_props() if request == "Update" else None
    body = event(
        request,
        index_props(),
        old=old,
        physical="p" if old else None,
        logical="ImageBootstrapPreflight",
    )
    body["StackId"] = stack_id
    return body


def with_table(world, live, status="UPDATE_IN_PROGRESS"):
    """A stack whose TrackingTable has the indexes ``live``."""
    world.cfn.status = status
    world.cfn.resources = [[("TrackingTable", "UPDATE_COMPLETE", TABLE)]]
    world.dynamodb.indexes[TABLE] = list(live)


def published(version, region=REGION):
    bucket = h.PUBLISHED_BUCKETS[region]
    return (
        f"https://s3.{region}.amazonaws.com/{bucket}/artifacts/genai-idp/"
        f"idp-main_{version}.yaml"
    )


class TestTrackingTableIndexes:
    """DynamoDB adds one global secondary index per update, so a stack whose
    TrackingTable lacks two of the template's indexes (0.6.13 or earlier) would fail
    at the table. The preflight reads the live table and refuses at the start."""

    @pytest.mark.parametrize("request_type", ["Update", "Create"])
    def test_a_table_with_every_index_passes(self, world, request_type):
        with_table(world, INDEXES)

        world.run(index_event(request_type))

        assert world.response["Status"] == "SUCCESS", world.response["Reason"]
        assert world.dynamodb.calls == [TABLE]
        assert "tracking-table indexes to add: 0" in world.response["Reason"]

    def test_one_missing_index_passes(self, world):
        """The ordinary upgrade from 0.6.14 to 0.6.16: one index to add."""
        with_table(world, INDEXES[:2])

        world.run(index_event())

        assert world.response["Status"] == "SUCCESS", world.response["Reason"]
        assert "tracking-table indexes to add: 1" in world.response["Reason"]

    @pytest.mark.parametrize("request_type", ["Update", "Create"])
    def test_two_missing_indexes_are_refused_naming_the_step(self, world, request_type):
        """Create is the upgrade from a release without this resource."""
        with_table(world, INDEXES[:1])

        world.run(index_event(request_type))

        assert world.response["Status"] == "FAILED"
        reason = world.response["Reason"]
        assert "This stack predates 0.6.14" in reason
        assert f"its TrackingTable, {TABLE}, lacks 2 of the indexes" in reason
        assert "TypeDateIndexV2, AttributeLookupIndex" in reason
        assert "DynamoDB adds only one index per update" in reason
        assert f"Upgrade to 0.6.16 using {published('0.6.16')} first" in reason
        assert "0.5.16" not in reason
        assert h.MIGRATION_PAGE in reason
        assert reason.endswith(
            "Nothing was changed. (log stream 2026/12/17/[$LATEST]abc)"
        )

    def test_three_missing_indexes_name_both_steps(self, world):
        with_table(world, [])

        world.run(index_event())

        reason = world.response["Reason"]
        assert world.response["Status"] == "FAILED"
        assert "This stack predates 0.5.1" in reason
        # 0.5.16 was never published in ca-central-1, so no URL is given for it.
        assert (
            "Upgrade to 0.5.16 and then to 0.6.16, with their templates, first, "
            "then to this release" in reason
        )
        assert h.MIGRATION_PAGE in reason

    @pytest.mark.parametrize("region", sorted(h.PUBLISHED_BUCKETS))
    def test_every_published_region_gets_its_own_template(self, world, region):
        with_table(world, INDEXES[:1])

        world.run(index_event(stack_id=STACK_ID.replace(REGION, region)))

        assert f"using {published('0.6.16', region)} first" in world.response["Reason"]

    def test_a_region_with_no_published_template_is_told_to_publish(self, world):
        with_table(world, INDEXES[:1])

        world.run(index_event(stack_id=STACK_ID.replace(REGION, "ap-south-1")))

        reason = world.response["Reason"]
        assert world.response["Status"] == "FAILED"
        assert "https://s3." not in reason
        assert (
            "Upgrade to 0.6.16 (the project publishes no template in ap-south-1: "
            "publish 0.6.16 yourself with idp-cli publish) first" in reason
        )
        assert h.MIGRATION_PAGE in reason

    def test_the_worst_case_reason_is_sent_whole(self, world):
        """CloudFormation refuses a response over 4096 bytes and the handler cuts the
        reason at MAX_REASON; the refusal must fit with its URLs intact."""
        world.cfn.status = "UPDATE_IN_PROGRESS"
        long_table = "x" * 255
        world.cfn.resources = [[("TrackingTable", "UPDATE_COMPLETE", long_table)]]
        world.dynamodb.indexes[long_table] = INDEXES[:1]

        world.run(index_event(stack_id=STACK_ID.replace(REGION, "ca-central-1")))

        reason = world.response["Reason"]
        assert not reason.endswith("..."), len(reason)
        assert len(reason) < h.MAX_REASON
        assert reason.count("https://") == 2

    def test_a_stack_without_the_table_has_nothing_to_check(self, world):
        """This update creates the table, with every index."""
        world.cfn.status = "UPDATE_IN_PROGRESS"
        world.cfn.resources = [[("SomethingElse", "UPDATE_COMPLETE")]]

        world.run(index_event())

        assert world.response["Status"] == "SUCCESS", world.response["Reason"]
        assert world.dynamodb.calls == []

    @pytest.mark.parametrize(
        "error",
        [
            client_error("DescribeTable", "AccessDeniedException", "not authorized"),
            client_error("DescribeTable", "ResourceNotFoundException", "not found"),
            EndpointConnectionError(endpoint_url="https://dynamodb"),
        ],
    )
    def test_an_unreadable_table_fails_closed(self, world, error):
        with_table(world, INDEXES)
        world.dynamodb.tables[TABLE] = error

        world.run(index_event())

        assert world.response["Status"] == "FAILED"
        reason = world.response["Reason"]
        assert (
            f"Could not read the indexes of this stack's TrackingTable ({TABLE}) with "
            "DescribeTable" in reason
        )
        assert "Nothing was changed" in reason

    def test_unlisted_resources_fail_closed(self, world):
        world.cfn.status = "UPDATE_IN_PROGRESS"
        world.cfn.resources = client_error("ListStackResources", "AccessDenied", "no")

        world.run(index_event())

        assert world.response["Status"] == "FAILED"
        assert (
            "Could not list this stack's resources to check the tracking table's "
            "indexes" in world.response["Reason"]
        )

    def test_a_new_stack_reads_no_table(self, world):
        with_table(world, [], status="CREATE_IN_PROGRESS")

        world.run(index_event("Create"))

        assert world.response["Status"] == "SUCCESS", world.response["Reason"]
        assert world.dynamodb.calls == []
        assert not [c for c in world.cfn.calls if c[0] == "ListStackResources"]

    def test_a_rollback_reads_no_table(self, world):
        with_table(world, [], status="UPDATE_ROLLBACK_IN_PROGRESS")

        world.run(index_event())

        assert world.response["Status"] == "SUCCESS", world.response["Reason"]
        assert world.dynamodb.calls == []

    def test_under_terraform_no_table_is_read(self, world):
        """The provider adds indexes one at a time, so the check has no job there."""
        with_table(world, [])
        world.cfn.status = TestUnderTheTerraformBridge.DENIED

        world.run(index_event(stack_id=BRIDGE_STACK_ID))

        assert world.response["Status"] == "SUCCESS", world.response["Reason"]
        assert world.dynamodb.calls == [] and world.cfn.calls == []

    def test_the_steps_and_buckets_are_the_upgrade_checks(self):
        """idp-cli upgrade check names the same releases and templates."""
        from idp_sdk._core import upgrade

        steps = upgrade.INTERMEDIATE_RELEASES["TrackingTable"]
        assert h.INDEX_STEP_RELEASES == tuple(release for release, _ in steps)
        assert h.PUBLISHED_BUCKETS == upgrade.PUBLISHED_BUCKETS
        for region in h.PUBLISHED_BUCKETS:
            assert published("0.6.16", region) == upgrade.published_template_url(
                "0.6.16", region
            )


# --- verify ------------------------------------------------------------------------------


EXTERNAL = f"999999999999.dkr.ecr.{REGION}.amazonaws.com/team/idp-images"


class TestVerify:
    def _external(self, world):
        # The fake repository checks its own name; point it at the external one.
        world.ecr._call = lambda name, kw: world.ecr.calls.append(name)

    def test_every_image_present_passes_without_writing(self, world):
        v1 = world.layouts.publish("1", {"a": [layer(1)], "b": [layer(2)]})
        world.run(event("Create", copy_props(v1)))
        self._external(world)
        world.ecr.calls.clear()

        world.run(
            event("Create", copy_props(v1, Mode="verify", RepositoryUri=EXTERNAL))
        )

        assert world.response["Status"] == "SUCCESS", world.response["Reason"]
        assert world.response["Data"]["RepositoryUri"] == EXTERNAL
        assert world.ecr.writes() == [] and "CompleteLayerUpload" not in world.ecr.calls

    def test_a_missing_image_fails_and_is_named(self, world):
        v1 = world.layouts.publish("1", {"a": [layer(1)], "b": [layer(2)]})
        world.run(event("Create", copy_props(v1)))
        self._external(world)
        del world.ecr.images[v1["digests"]["b"]]
        world.ecr.calls.clear()

        world.run(
            event("Create", copy_props(v1, Mode="verify", RepositoryUri=EXTERNAL))
        )

        reason = world.response["Reason"]
        assert world.response["Status"] == "FAILED"
        assert f"1 missing: b@{v1['digests']['b']}" in reason
        assert f"idp-cli publish --ecr-repository {EXTERNAL}" in reason
        assert world.ecr.writes() == []

    def test_a_repository_in_another_region_is_refused(self, world):
        v1 = world.layouts.publish("1", {"a": [layer(1)]})
        other = "999999999999.dkr.ecr.eu-west-1.amazonaws.com/idp-images"

        world.run(event("Create", copy_props(v1, Mode="verify", RepositoryUri=other)))

        assert world.response["Status"] == "FAILED"
        assert "is in eu-west-1" in world.response["Reason"]

    def test_a_host_of_another_partition_is_refused(self, world):
        v1 = world.layouts.publish("1", {"a": [layer(1)]})
        china = f"999999999999.dkr.ecr.{REGION}.amazonaws.com.cn/idp-images"

        world.run(event("Create", copy_props(v1, Mode="verify", RepositoryUri=china)))

        assert world.response["Status"] == "FAILED"
        assert "standard ECR endpoint" in world.response["Reason"]


# --- continuation ------------------------------------------------------------------------


class TestContinuation:
    def _big(self, world):
        return world.layouts.publish(
            "1", {f"img{n}": [layer(100 + n, 4000)] for n in range(6)}
        )

    def test_a_copy_past_the_deadline_continues_and_only_the_last_answers(self, world):
        v1 = self._big(world)
        # Two blob starts fit; after that 60 s are left, under the 120 s reserve.
        first = Context([900.0, 900.0, 60.0])

        result = world.run(event("Create", copy_props(v1)), first)

        assert result == {"Status": "CONTINUED"}
        assert world.responses == []
        assert len(world.lam.invocations) == 1
        call = world.lam.invocations[0]
        assert (
            call["FunctionName"] == FUNCTION_ARN and call["InvocationType"] == "Event"
        )
        payload = call["Payload"]
        state = payload[h.CONTINUATION_KEY]
        assert state["invocation"] == 2 and state["stackStatus"] == "CREATE_IN_PROGRESS"
        assert payload["ResponseURL"] == RESPONSE_URL
        assert "PutImage" not in world.ecr.calls

        world.clock[0] += 900
        world.run(payload, Context([900.0]))

        assert world.response["Status"] == "SUCCESS", world.response["Reason"]
        assert set(world.ecr.images) == set(v1["digests"].values())

    def test_an_invocation_that_makes_no_progress_fails(self, world):
        v1 = self._big(world)

        world.run(event("Create", copy_props(v1)), Context([60.0]))

        assert world.response["Status"] == "FAILED"
        assert "made no progress" in world.response["Reason"]
        assert world.lam.invocations == []

    def test_a_chain_past_the_service_timeout_fails(self, world):
        v1 = self._big(world)
        payload = event("Create", copy_props(v1))
        payload[h.CONTINUATION_KEY] = {
            "invocation": 4,
            "startedAt": world.clock[0] - 3600 + h.ANSWER_MARGIN + 100,
            "stackStatus": "CREATE_IN_PROGRESS",
        }

        world.run(payload)

        assert world.response["Status"] == "FAILED"
        assert (
            "did not finish within the resource's ServiceTimeout"
            in world.response["Reason"]
        )
        assert world.ecr.calls == []

    def test_the_whole_chain_answers_before_the_service_timeout(
        self, world, monkeypatch
    ):
        """End to end, through the handler, with a clock that every blob advances.

        Each blob takes 300 s and one worker copies them in turn, so an invocation
        fits two; the last answer must come before CloudFormation stops waiting at
        3600 s, whether it is a success or the chain's own named failure.
        """
        monkeypatch.setattr(h, "COPY_WORKERS", 1)
        # 3,000-byte layers at 10 bytes a second: the deadline's estimate is the
        # 300 s each one takes on the clock.
        monkeypatch.setattr(h, "BLOB_BYTES_PER_SECOND", 10)
        v1 = world.layouts.publish(
            "1", {f"img{n}": [layer(200 + n, 3000)] for n in range(16)}
        )
        complete = world.ecr.complete_layer_upload

        def slow_complete(**kw):
            # Ten bytes a second, as the deadline assumes: 300 s per layer.
            world.clock[0] += len(world.ecr.uploads[kw["uploadId"]]) / 10
            return complete(**kw)

        world.ecr.complete_layer_upload = slow_complete
        first_start = world.clock[0]
        event_now = event("Create", copy_props(v1))
        answered = None
        for _ in range(h.MAX_INVOCATIONS + 1):
            start = world.clock[0]
            context = ClockContext(world, start + 900)
            world.run(event_now, context)
            assert world.clock[0] <= start + 900, "an invocation ran past its timeout"
            if world.responses:
                answered = world.responses[0]
                break
            event_now = world.lam.invocations[-1]["Payload"]
        assert answered is not None, "the chain never answered"
        assert world.clock[0] - first_start < 3600 - h.ANSWER_MARGIN + 1
        assert answered["Status"] == "FAILED", answered["Reason"]
        assert "ServiceTimeout" in answered["Reason"]

    def test_a_short_service_timeout_bounds_the_last_invocation(
        self, world, monkeypatch
    ):
        """With ServiceTimeout 1500 the third invocation is admitted at 1200 s and
        has 900 s of its own, but only 240 s of the chain: it must start nothing."""
        monkeypatch.setattr(h, "COPY_WORKERS", 1)
        monkeypatch.setattr(h, "BLOB_BYTES_PER_SECOND", 10)
        v1 = world.layouts.publish(
            "1", {f"img{n}": [layer(400 + n, 3000)] for n in range(10)}
        )
        complete = world.ecr.complete_layer_upload

        def slow_complete(**kw):
            world.clock[0] += len(world.ecr.uploads[kw["uploadId"]]) / 10
            return complete(**kw)

        world.ecr.complete_layer_upload = slow_complete
        first_start = world.clock[0]
        event_now = event("Create", copy_props(v1, ServiceTimeout="1500"))
        for _ in range(h.MAX_INVOCATIONS + 1):
            world.run(event_now, ClockContext(world, world.clock[0] + 900))
            if world.responses:
                break
            event_now = world.lam.invocations[-1]["Payload"]
        assert world.clock[0] - first_start <= 1500 - h.ANSWER_MARGIN
        assert world.response["Status"] == "FAILED"
        assert "ServiceTimeout" in world.response["Reason"]

    def test_a_chain_that_fits_completes_across_invocations(self, world, monkeypatch):
        monkeypatch.setattr(h, "COPY_WORKERS", 1)
        # 3,000-byte layers at 10 bytes a second: the deadline's estimate is the
        # 300 s each one takes on the clock.
        monkeypatch.setattr(h, "BLOB_BYTES_PER_SECOND", 10)
        v1 = world.layouts.publish(
            "1", {f"img{n}": [layer(300 + n, 3000)] for n in range(3)}
        )
        complete = world.ecr.complete_layer_upload

        def slow_complete(**kw):
            # Ten bytes a second, as the deadline assumes: 300 s per layer.
            world.clock[0] += len(world.ecr.uploads[kw["uploadId"]]) / 10
            return complete(**kw)

        world.ecr.complete_layer_upload = slow_complete
        event_now = event("Create", copy_props(v1))
        for invocation in range(h.MAX_INVOCATIONS):
            world.run(event_now, ClockContext(world, world.clock[0] + 900))
            if world.responses:
                break
            event_now = world.lam.invocations[-1]["Payload"]
        assert world.response["Status"] == "SUCCESS", world.response["Reason"]
        assert invocation >= 1, (
            "the test needs more than one invocation to mean anything"
        )
        assert set(world.ecr.images) == set(v1["digests"].values())
        first = world.lam.invocations[0]["Payload"][h.CONTINUATION_KEY]["startedAt"]
        assert first == 1_000_000.0, (
            "the chain's clock starts when the first invocation does"
        )

    def test_a_chain_stops_when_the_stack_moved_on(self, world):
        v1 = self._big(world)
        world.cfn.status = "ROLLBACK_IN_PROGRESS"
        payload = event("Create", copy_props(v1))
        payload[h.CONTINUATION_KEY] = {
            "invocation": 2,
            "startedAt": world.clock[0],
            "stackStatus": "CREATE_IN_PROGRESS",
        }

        world.run(payload)

        assert world.response["Status"] == "FAILED"
        assert (
            "moved from CREATE_IN_PROGRESS to ROLLBACK_IN_PROGRESS"
            in world.response["Reason"]
        )
        assert world.ecr.calls == []

    def test_too_many_invocations_fail(self, world):
        payload = event("Create", copy_props(self._big(world)))
        payload[h.CONTINUATION_KEY] = {
            "invocation": h.MAX_INVOCATIONS + 1,
            "startedAt": world.clock[0],
            "stackStatus": "CREATE_IN_PROGRESS",
        }

        world.run(payload)

        assert world.response["Status"] == "FAILED"


# --- the response -----------------------------------------------------------------------


class ClockContext:
    """A Lambda context whose remaining time is read from the world's clock."""

    def __init__(self, world, ends_at):
        self.world = world
        self.ends_at = ends_at
        self.invoked_function_arn = FUNCTION_ARN
        self.log_stream_name = "stream"

    def get_remaining_time_in_millis(self):
        return int((self.ends_at - self.world.clock[0]) * 1000)


class TestRoundOneFixes:
    def test_a_delete_with_an_unknown_mode_still_succeeds(self, world):
        world.cfn.status = "DELETE_IN_PROGRESS"

        world.run(event("Delete", copy_props(Mode="mirror"), physical="images-1"))

        assert world.response["Status"] == "SUCCESS"

    def test_a_chain_refused_during_a_rollback_lets_the_rollback_complete(self, world):
        world.cfn.status = "UPDATE_ROLLBACK_IN_PROGRESS"
        payload = event("Update", copy_props(), old=copy_props(), physical="images-9")
        payload[h.CONTINUATION_KEY] = {
            "invocation": h.MAX_INVOCATIONS + 1,
            "startedAt": world.clock[0],
            "stackStatus": "UPDATE_ROLLBACK_IN_PROGRESS",
        }

        world.run(payload)

        assert world.response["Status"] == "SUCCESS"
        assert world.response["Data"] == {"RepositoryUri": REPO_URI}

    def test_a_stack_that_moved_on_during_the_copy_collects_nothing(self, world):
        """The race of a stale invocation with a newer operation."""
        world.cfn.status = "UPDATE_IN_PROGRESS"
        v1 = world.layouts.publish("1", {"a": [layer(1)]})
        v2 = world.layouts.publish("2", {"a": [layer(2)]})
        v3 = world.layouts.publish("3", {"a": [layer(3)]})
        world.run(event("Create", copy_props(v1)))
        world.run(event("Update", copy_props(v2), old=copy_props(v1), physical="p"))
        statuses = iter(["UPDATE_IN_PROGRESS", "UPDATE_ROLLBACK_IN_PROGRESS"])
        world.cfn.describe_stacks = lambda StackName: {
            "Stacks": [{"StackStatus": next(statuses)}]
        }

        world.run(event("Update", copy_props(v3), old=copy_props(v2), physical="p"))

        assert "nothing deleted" in world.response["Reason"]
        assert set(v1["digests"].values()) <= repo_digests(world)

    def test_access_denied_on_a_create_is_retried_while_iam_propagates(
        self, world, monkeypatch
    ):
        v1 = world.layouts.publish("1", {"a": [layer(1)]})
        check = world.ecr.batch_check_layer_availability
        denials = [2]

        def denied_twice(**kw):
            if denials[0]:
                denials[0] -= 1
                raise client_error(
                    "BatchCheckLayerAvailability", "AccessDeniedException", "no"
                )
            return check(**kw)

        world.ecr.batch_check_layer_availability = denied_twice
        sleeps = []
        monkeypatch.setattr(
            h.time,
            "sleep",
            lambda s: (
                sleeps.append(s),
                world.clock.__setitem__(0, world.clock[0] + s),
            ),
        )

        world.run(event("Create", copy_props(v1)))

        assert world.response["Status"] == "SUCCESS", world.response["Reason"]
        assert sleeps == [h.IAM_RETRY_INTERVAL, h.IAM_RETRY_INTERVAL]

    def test_access_denied_that_outlasts_propagation_fails(self, world, monkeypatch):
        v1 = world.layouts.publish("1", {"a": [layer(1)]})

        def always_denied(**kw):
            raise client_error(
                "BatchCheckLayerAvailability", "AccessDeniedException", "no"
            )

        world.ecr.batch_check_layer_availability = always_denied
        monkeypatch.setattr(
            h.time, "sleep", lambda s: world.clock.__setitem__(0, world.clock[0] + s)
        )

        world.run(event("Create", copy_props(v1)))

        assert world.response["Status"] == "FAILED"
        assert "AccessDenied" in world.response["Reason"]

    def test_access_denied_on_an_update_is_not_retried(self, world, monkeypatch):
        world.cfn.status = "UPDATE_IN_PROGRESS"
        v1 = world.layouts.publish("1", {"a": [layer(1)]})

        def always_denied(**kw):
            raise client_error(
                "BatchCheckLayerAvailability", "AccessDeniedException", "no"
            )

        world.ecr.batch_check_layer_availability = always_denied
        sleeps = []
        monkeypatch.setattr(h.time, "sleep", sleeps.append)

        world.run(event("Update", copy_props(v1), old=copy_props(v1), physical="p"))

        assert world.response["Status"] == "FAILED" and sleeps == []


class TestRoundTwoFixes:
    def _updates(self, world):
        world.cfn.status = "UPDATE_IN_PROGRESS"
        v1 = world.layouts.publish("1", {"a": [layer(1)]})
        v2 = world.layouts.publish("2", {"a": [layer(2)]})
        v3 = world.layouts.publish("3", {"a": [layer(3)]})
        world.run(event("Create", copy_props(v1)))
        world.run(event("Update", copy_props(v2), old=copy_props(v1), physical="p"))
        return v1, v2, v3

    def test_a_newer_update_with_the_same_status_is_told_apart(self, world):
        """Both read UPDATE_IN_PROGRESS; the update's start time differs."""
        v1, v2, v3 = self._updates(world)
        times = iter(["2026-12-17T10:00:00", "2026-12-17T10:20:00"])
        world.cfn.describe_stacks = lambda StackName: {
            "Stacks": [
                {"StackStatus": "UPDATE_IN_PROGRESS", "LastUpdatedTime": next(times)}
            ]
        }

        world.run(event("Update", copy_props(v3), old=copy_props(v2), physical="p"))

        assert "nothing deleted" in world.response["Reason"]
        assert set(v1["digests"].values()) <= repo_digests(world)

    def test_an_unreadable_status_before_the_collection_deletes_nothing(self, world):
        v1, v2, v3 = self._updates(world)
        answers = iter([{"Stacks": [{"StackStatus": "UPDATE_IN_PROGRESS"}]}])

        def describe(StackName):
            try:
                return next(answers)
            except StopIteration:
                raise client_error(
                    "DescribeStacks", "Throttling", "slow down"
                ) from None

        world.cfn.describe_stacks = describe

        world.run(event("Update", copy_props(v3), old=copy_props(v2), physical="p"))

        assert world.response["Status"] == "SUCCESS"
        assert "unreadable before the collection" in world.response["Reason"]
        assert set(v1["digests"].values()) <= repo_digests(world)

    def test_a_stale_continuation_stops_before_uploading(self, world):
        """A continuation from an earlier update meets a newer one with the same status."""
        world.cfn.status = "UPDATE_IN_PROGRESS"
        v1 = world.layouts.publish("1", {"a": [layer(1)]})
        world.cfn.describe_stacks = lambda StackName: {
            "Stacks": [
                {
                    "StackStatus": "UPDATE_IN_PROGRESS",
                    "LastUpdatedTime": "2026-12-17T10:20:00",
                }
            ]
        }
        payload = event("Update", copy_props(v1), old=copy_props(v1), physical="p")
        payload[h.CONTINUATION_KEY] = {
            "invocation": 2,
            "startedAt": world.clock[0],
            "stackStatus": "UPDATE_IN_PROGRESS",
            "stackOperation": "UPDATE_IN_PROGRESS@2026-12-17T10:00:00",
        }

        world.run(payload)

        assert world.response["Status"] == "FAILED"
        assert "a newer stack operation" in world.response["Reason"]
        assert world.ecr.calls == []

    def test_an_unreadable_status_at_the_start_deletes_nothing(self, world):
        v1, v2, v3 = self._updates(world)
        answers = iter([None, {"Stacks": [{"StackStatus": "UPDATE_IN_PROGRESS"}]}])

        def describe(StackName):
            answer = next(answers)
            if answer is None:
                raise client_error("DescribeStacks", "Throttling", "slow down")
            return answer

        world.cfn.describe_stacks = describe

        world.run(event("Update", copy_props(v3), old=copy_props(v2), physical="p"))

        assert world.response["Status"] == "SUCCESS"
        assert "nothing deleted" in world.response["Reason"]
        assert set(v1["digests"].values()) <= repo_digests(world)

    def test_access_denied_after_a_repository_change_is_retried(
        self, world, monkeypatch
    ):
        world.cfn.status = "UPDATE_IN_PROGRESS"
        v1 = world.layouts.publish("1", {"a": [layer(1)]})
        check = world.ecr.batch_check_layer_availability
        denials = [1]

        def denied_once(**kw):
            if denials[0]:
                denials[0] -= 1
                raise client_error(
                    "BatchCheckLayerAvailability", "AccessDeniedException", "no"
                )
            return check(**kw)

        world.ecr.batch_check_layer_availability = denied_once
        monkeypatch.setattr(
            h.time, "sleep", lambda s: world.clock.__setitem__(0, world.clock[0] + s)
        )
        old = copy_props(v1, Mode="verify", RepositoryUri=EXTERNAL)

        world.run(event("Update", copy_props(v1), old=old, physical="p"))

        assert world.response["Status"] == "SUCCESS", world.response["Reason"]


class TestResponse:
    def test_the_response_carries_the_request_identity_and_the_log_stream(self, world):
        world.run(event("Create", copy_props()))

        response = world.response
        assert response["StackId"] == STACK_ID and response["RequestId"] == "req-1"
        assert response["LogicalResourceId"] == "ImageBootstrap"
        assert "log stream 2026/12/17/[$LATEST]abc" in response["Reason"]

    def test_a_long_reason_is_cut_to_fit(self, world, monkeypatch):
        monkeypatch.setattr(
            h, "copy", lambda *a: (_ for _ in ()).throw(h.BootstrapError("x" * 9000))
        )

        world.run(event("Create", copy_props()))

        assert len(world.response["Reason"]) <= h.MAX_REASON

    def test_a_failed_put_is_retried(self, world):
        world.fail_puts = 2

        world.run(event("Create", copy_props()))

        assert world.response["Status"] == "SUCCESS"

    def test_a_response_url_that_is_not_https_is_not_called(self, world):
        bad = event("Create", copy_props())
        bad["ResponseURL"] = "file:///etc/passwd"

        result = h.handler(bad, Context())

        assert world.responses == [] and result["Status"] == "SUCCESS"

    def test_the_response_url_is_not_logged(self, world, caplog):
        caplog.set_level("INFO")

        world.run(event("Create", copy_props()))

        assert "sig=x" not in caplog.text


# --- kms-key-check -------------------------------------------------------------------

KEY = f"arn:aws:kms:{REGION}:{ACCOUNT}:key/1234abcd-12ab-34cd-56ef-1234567890ab"
OTHER_KEY = f"arn:aws:kms:{REGION}:{ACCOUNT}:key/0987dcba-09fe-87dc-65ba-ab0987654321"
BRIDGE_STACK_ID = f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:stack/IDP1/terraform"


def key_props(key):
    return {
        "ServiceToken": FUNCTION_ARN,
        "Mode": "kms-key-check",
        "StackName": "IDP1",
        "KeyArn": key,
    }


def key_event(request, new, old=None, physical=None, stack_id=STACK_ID):
    body = event(
        request,
        key_props(new),
        old=None if old is None else key_props(old),
        physical=physical,
        logical="CustomerManagedKmsKeyCheck",
    )
    body["StackId"] = stack_id
    return body


#: The stack's tracking table, which the template names as the key check's witness.
WITNESS_TABLE = "IDP1-TrackingTable-ABC123"
WITNESS = ("TrackingTable", "UPDATE_COMPLETE", WITNESS_TABLE)


def upgrade_key_event(key):
    """The renamed check's Create during an upgrade, with the template's properties."""
    body = key_event("Create", key)
    body["ResourceProperties"]["OwnKeyLogicalId"] = "CustomerManagedEncryptionKey"
    body["ResourceProperties"]["KeyWitnessLogicalId"] = "TrackingTable"
    return body


def status_reads(world):
    return [c for c in world.cfn.calls if c[0] == "DescribeStacks"]


class TestKmsKeyCheck:
    """``CustomerManagedKmsKeyArn`` is fixed when the stack is created (#2016).

    Ported with the check from its own function: an update that changes the value is
    refused in either direction except while the stack rolls back, a create that adds
    a key to an existing stack is refused, a key on a new stack is checked, and the
    empty default calls nothing.
    """

    @pytest.mark.parametrize(
        "old,new",
        [("", KEY), (KEY, ""), (KEY, OTHER_KEY)],
        ids=["set-on-existing", "cleared", "swapped"],
    )
    def test_a_change_in_either_direction_is_refused(self, world, old, new):
        world.cfn.status = "UPDATE_IN_PROGRESS"

        world.run(key_event("Update", new, old, physical="IDP1-kms-key-check"))

        assert world.response["Status"] == "FAILED"
        assert "fixed when the stack is created" in world.response["Reason"]
        assert world.response["PhysicalResourceId"] == "IDP1-kms-key-check"
        assert world.kms.calls == []

    def test_an_unchanged_value_passes_without_reading_anything(self, world):
        world.cfn.status = RuntimeError("must not be read")

        world.run(key_event("Update", KEY, KEY, physical="p"))

        assert world.response["Status"] == "SUCCESS"
        assert world.response["Data"] == {"KeyArn": KEY}
        assert status_reads(world) == [] and world.kms.calls == []

    @pytest.mark.parametrize(
        "status", ["UPDATE_ROLLBACK_IN_PROGRESS", "ROLLBACK_IN_PROGRESS"]
    )
    def test_a_rollback_restoring_the_previous_value_passes(self, world, status):
        world.cfn.status = status

        world.run(key_event("Update", "", KEY, physical="p"))

        assert world.response["Status"] == "SUCCESS"
        assert world.response["Data"] == {"KeyArn": ""}

    @pytest.mark.parametrize(
        "status,stack_id",
        [
            (client_error("DescribeStacks", "Throttling", "Rate exceeded"), STACK_ID),
            (None, STACK_ID),
            (RuntimeError("must not be read"), BRIDGE_STACK_ID),
        ],
        ids=["lookup-error", "no-stack", "terraform"],
    )
    def test_a_change_fails_closed_when_the_status_is_not_a_rollback(
        self, world, status, stack_id
    ):
        world.cfn.status = status

        world.run(key_event("Update", KEY, "", physical="p", stack_id=stack_id))

        assert world.response["Status"] == "FAILED"
        assert "fixed when the stack is created" in world.response["Reason"]

    def test_the_empty_default_on_a_new_stack_reads_only_the_status(self, world):
        world.run(key_event("Create", ""))

        assert world.response["Status"] == "SUCCESS"
        assert world.response["Data"] == {"KeyArn": ""}
        assert world.response["PhysicalResourceId"] == "IDP1-kms-key-check"
        assert [c[0] for c in world.cfn.calls] == ["DescribeStacks"]
        assert world.kms.calls == [] and world.dynamodb.calls == []

    def test_the_empty_default_under_terraform_makes_no_call(self, world):
        world.cfn.status = RuntimeError("must not be read")

        world.run(key_event("Create", "", stack_id=BRIDGE_STACK_ID))

        assert world.response["Status"] == "SUCCESS"
        assert world.cfn.calls == [] and world.kms.calls == []

    def test_a_key_given_to_an_existing_stack_on_upgrade_is_refused(self, world):
        world.cfn.status = "UPDATE_IN_PROGRESS"
        world.kms.keys[KEY] = GOOD_KEY_META

        world.run(key_event("Create", KEY))

        assert world.response["Status"] == "FAILED"
        assert "only be set when a stack is created" in world.response["Reason"]
        assert world.kms.calls == []

    def test_a_key_added_to_a_stack_holding_its_own_key_is_refused(self, world):
        """With OwnKeyLogicalId the refusal reads the stack: its own key resource
        exists, so the stack was created without a supplied key."""
        world.cfn.status = "UPDATE_IN_PROGRESS"
        world.cfn.resources = [
            [("ImageRepository", "UPDATE_COMPLETE")],
            [("CustomerManagedEncryptionKey", "CREATE_COMPLETE")],
        ]
        world.kms.keys[KEY] = GOOD_KEY_META
        body = key_event("Create", KEY)
        body["ResourceProperties"]["OwnKeyLogicalId"] = "CustomerManagedEncryptionKey"

        world.run(body)

        assert world.response["Status"] == "FAILED"
        assert "only be set when a stack is created" in world.response["Reason"]
        assert world.kms.calls == []
        assert [c[2] for c in world.cfn.calls if c[0] == "ListStackResources"] == [
            None,
            "1",
        ]

    @pytest.mark.parametrize(
        "resources",
        [
            [
                [("ImageRepository", "UPDATE_COMPLETE")],
                [("Other", "CREATE_COMPLETE"), WITNESS],
            ],
            [[("CustomerManagedEncryptionKey", "DELETE_COMPLETE"), WITNESS]],
        ],
        ids=["absent", "deleted"],
    )
    def test_an_upgrade_of_a_stack_created_with_the_key_validates_it(
        self, world, resources
    ):
        """7.6: the renamed check's Create arrives during UPDATE_IN_PROGRESS on a stack
        created with this key; the key its data is encrypted with is the same, so it
        is checked like a new stack's, not refused."""
        world.cfn.status = "UPDATE_IN_PROGRESS"
        world.cfn.resources = resources
        world.dynamodb.tables[WITNESS_TABLE] = KEY
        world.kms.keys[KEY] = GOOD_KEY_META

        world.run(upgrade_key_event(KEY))

        assert world.response["Status"] == "SUCCESS", world.response["Reason"]
        assert world.response["Data"] == {"KeyArn": KEY}
        assert world.dynamodb.calls == [WITNESS_TABLE]
        assert world.kms.calls == [KEY]

    def test_an_upgrade_that_swaps_the_supplied_key_is_refused(self, world):
        """The renamed check is created, so there is no OldResourceProperties to
        compare; the stack's tracking table still names the key it was created with,
        and a different key is refused as an Update would refuse it."""
        world.cfn.status = "UPDATE_IN_PROGRESS"
        world.cfn.resources = [[("Other", "UPDATE_COMPLETE"), WITNESS]]
        world.dynamodb.tables[WITNESS_TABLE] = KEY
        world.kms.keys[OTHER_KEY] = GOOD_KEY_META

        world.run(upgrade_key_event(OTHER_KEY))

        assert world.response["Status"] == "FAILED"
        reason = world.response["Reason"]
        assert "fixed when the stack is created" in reason
        assert KEY in reason and OTHER_KEY in reason
        assert world.kms.calls == []

    def test_an_upgrade_that_clears_the_supplied_key_is_refused(self, world):
        """No own key resource: the stack was created with a supplied key, so an empty
        value is a change, refused before the stack would create a key of its own."""
        world.cfn.status = "UPDATE_IN_PROGRESS"
        world.cfn.resources = [[("Other", "UPDATE_COMPLETE"), WITNESS]]
        world.dynamodb.tables[WITNESS_TABLE] = KEY

        world.run(upgrade_key_event(""))

        assert world.response["Status"] == "FAILED"
        assert "fixed when the stack is created" in world.response["Reason"]
        assert world.kms.calls == [] and world.dynamodb.calls == []

    def test_an_upgrade_of_a_stack_holding_its_own_key_keeps_it(self, world):
        world.cfn.status = "UPDATE_IN_PROGRESS"
        world.cfn.resources = [
            [("CustomerManagedEncryptionKey", "UPDATE_COMPLETE"), WITNESS]
        ]

        world.run(upgrade_key_event(""))

        assert world.response["Status"] == "SUCCESS", world.response["Reason"]
        assert world.response["Data"] == {"KeyArn": ""}
        assert world.kms.calls == [] and world.dynamodb.calls == []

    @pytest.mark.parametrize(
        "resources,table",
        [
            ([[("Other", "UPDATE_COMPLETE")]], KEY),
            ([[("Other", "UPDATE_COMPLETE"), WITNESS]], ""),
            (
                [[("Other", "UPDATE_COMPLETE"), WITNESS]],
                client_error("DescribeTable", "AccessDeniedException", "denied"),
            ),
            (
                [
                    [
                        ("Other", "UPDATE_COMPLETE"),
                        ("TrackingTable", "UPDATE_COMPLETE", ""),
                    ]
                ],
                KEY,
            ),
        ],
        ids=["no-witness", "no-sse", "denied", "no-physical-id"],
    )
    def test_an_upgrade_whose_created_key_cannot_be_read_is_refused(
        self, world, resources, table
    ):
        """Fail closed: a supplied key is accepted on upgrade only once the key the
        stack's data is encrypted with has been read and matches."""
        world.cfn.status = "UPDATE_IN_PROGRESS"
        world.cfn.resources = resources
        world.dynamodb.tables[WITNESS_TABLE] = table
        world.kms.keys[KEY] = GOOD_KEY_META

        world.run(upgrade_key_event(KEY))

        assert world.response["Status"] == "FAILED"
        assert "Nothing was changed" in world.response["Reason"]
        assert world.kms.calls == []

    def test_an_upgrade_whose_resources_cannot_be_listed_is_refused(self, world):
        world.cfn.status = "UPDATE_IN_PROGRESS"
        world.cfn.resources = client_error("ListStackResources", "AccessDenied", "no")
        world.kms.keys[KEY] = GOOD_KEY_META
        body = key_event("Create", KEY)
        body["ResourceProperties"]["OwnKeyLogicalId"] = "CustomerManagedEncryptionKey"

        world.run(body)

        assert world.response["Status"] == "FAILED"
        assert "list this stack's resources" in world.response["Reason"]
        assert world.kms.calls == []

    @pytest.mark.parametrize(
        "status,stack_id",
        [
            ("CREATE_IN_PROGRESS", STACK_ID),
            (None, STACK_ID),
            (RuntimeError("must not be read"), BRIDGE_STACK_ID),
        ],
        ids=["new-stack", "no-stack", "terraform-bridge"],
    )
    def test_a_good_key_on_a_new_stack_passes_and_is_echoed(
        self, world, status, stack_id
    ):
        world.cfn.status = status
        world.kms.keys[KEY] = GOOD_KEY_META

        world.run(key_event("Create", KEY, stack_id=stack_id))

        assert world.response["Status"] == "SUCCESS", world.response["Reason"]
        assert world.response["Data"] == {"KeyArn": KEY}
        assert world.response["PhysicalResourceId"] == "IDP1-kms-key-check"
        assert world.kms.calls == [KEY]
        if stack_id == BRIDGE_STACK_ID:
            assert status_reads(world) == []

    @pytest.mark.parametrize(
        "error",
        [
            client_error("DescribeStacks", "ValidationError", "Rate exceeded"),
            client_error("DescribeStacks", "AccessDenied", "not authorized"),
        ],
        ids=["throttled", "denied"],
    )
    def test_only_a_missing_stack_reads_as_no_stack(self, world, error):
        world.cfn.status = error
        world.kms.keys[KEY] = GOOD_KEY_META

        world.run(key_event("Create", KEY))

        assert world.response["Status"] == "FAILED"
        assert "Could not read this stack's status" in world.response["Reason"]
        assert world.kms.calls == []

    @pytest.mark.parametrize(
        "field,value,needle",
        [
            ("AWSAccountId", "999988887777", "account"),
            ("KeyManager", "AWS", "AWS managed"),
            ("KeySpec", "RSA_2048", "symmetric"),
            ("KeyUsage", "SIGN_VERIFY", "ENCRYPT_DECRYPT"),
            ("KeyState", "PendingDeletion", "Enabled"),
            ("KeyState", "Disabled", "Enabled"),
        ],
    )
    def test_an_unusable_key_is_refused_with_its_reason(
        self, world, field, value, needle
    ):
        world.kms.keys[KEY] = dict(GOOD_KEY_META, **{field: value})

        world.run(key_event("Create", KEY))

        assert world.response["Status"] == "FAILED"
        assert needle in world.response["Reason"]

    def test_a_key_in_another_region_is_refused(self, world):
        other = KEY.replace(REGION, "eu-west-1")
        world.kms.keys[other] = GOOD_KEY_META

        world.run(key_event("Create", other))

        assert world.response["Status"] == "FAILED"
        assert "Region" in world.response["Reason"]

    def test_a_key_that_cannot_be_described_is_refused(self, world):
        world.run(key_event("Create", KEY))

        assert world.response["Status"] == "FAILED"
        assert "NotFoundException" in world.response["Reason"]

    def test_a_delete_always_succeeds(self, world):
        world.cfn.status = client_error("DescribeStacks", "AccessDenied", "denied")

        world.run(key_event("Delete", KEY, physical="IDP1-kms-key-check"))

        assert world.response["Status"] == "SUCCESS"
        assert world.response["PhysicalResourceId"] == "IDP1-kms-key-check"
        assert world.kms.calls == []

    def test_a_refused_key_change_is_logged_at_the_default_level(self, world, caplog):
        """The verdict reaches the log at the stack's default LogLevel of WARN: the
        response body, which carries the reason, is not logged."""
        world.cfn.status = "UPDATE_IN_PROGRESS"

        with caplog.at_level(logging.WARNING):
            world.run(key_event("Update", "", KEY, physical="IDP1-kms-key-check"))

        assert world.response["Status"] == "FAILED"
        warned = [
            r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
        ]
        assert any(
            m.startswith("FAILED: ") and "fixed when the stack is created" in m
            for m in warned
        )

    def test_an_accepted_key_is_not_logged_at_warning(self, world, caplog):
        """A pass is logged at INFO, so the default LogLevel of WARN stays quiet."""
        with caplog.at_level(logging.INFO):
            world.run(key_event("Create", ""))

        assert world.response["Status"] == "SUCCESS"
        passes = [r for r in caplog.records if r.getMessage().startswith("SUCCESS: ")]
        assert [r.levelno for r in passes] == [logging.INFO]


class TestContract:
    """The custom-resource contract (``idp_common.cfn.custom_resource``), which this
    inline handler cannot import and so carries in its own lines: every Delete, in
    every mode and every row of the contract's table, is answered SUCCESS with the
    physical id it was sent, and calls nothing but DescribeStacks. Doing nothing is
    the most conservative row of the table, and the right one here: on a stack delete
    the repository's EmptyOnDelete removes the images, and in every other row the
    images or the checks belong to the stack that remains."""

    ROWS = [
        ("DELETE_IN_PROGRESS", STACK_ID),
        ("ROLLBACK_IN_PROGRESS", STACK_ID),
        ("UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS", STACK_ID),
        ("UPDATE_ROLLBACK_IN_PROGRESS", STACK_ID),
        ("UPDATE_COMPLETE_CLEANUP_IN_PROGRESS", STACK_ID),
        (RuntimeError("the bridge's stack is never read"), BRIDGE_STACK_ID),
        (client_error("DescribeStacks", "AccessDenied", "not authorized"), STACK_ID),
    ]

    @pytest.mark.parametrize(
        "status,stack_id",
        ROWS,
        ids=[
            "stack-delete",
            "create-rollback",
            "rollback-cleanup",
            "update-rollback",
            "update-cleanup",
            "terraform",
            "unreadable",
        ],
    )
    @pytest.mark.parametrize(
        "props",
        [copy_props(), {"Mode": "verify"}, preflight_props(), key_props(KEY)],
        ids=["copy", "verify", "preflight", "kms-key-check"],
    )
    def test_every_delete_is_answered_without_acting(
        self, world, status, stack_id, props
    ):
        world.cfn.status = status
        body = event("Delete", props, physical="pid-1")
        body["StackId"] = stack_id

        world.run(body)

        assert world.response["Status"] == "SUCCESS"
        assert world.response["PhysicalResourceId"] == "pid-1"
        assert {c[0] for c in world.cfn.calls} <= {"DescribeStacks"}
        assert world.ecr.calls == [] and world.kms.calls == []
        assert world.lam.invocations == []

    @pytest.mark.parametrize(
        "status",
        [
            "UPDATE_ROLLBACK_IN_PROGRESS",
            "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS",
            "UPDATE_ROLLBACK_COMPLETE",
            "UPDATE_ROLLBACK_FAILED",
        ],
    )
    def test_every_update_rollback_status_is_a_rollback(self, status):
        """The contract's rule is the UPDATE_ROLLBACK prefix, not one status."""
        assert h.in_rollback(status)

    def test_an_update_that_completed_is_not_a_rollback(self):
        assert not h.in_rollback("UPDATE_COMPLETE_CLEANUP_IN_PROGRESS")
        assert not h.in_rollback(None)


class TestUnderTheTerraformBridge:
    """The Terraform bridge sends ``arn:...:stack/<name>/terraform``, which names no
    stack. No mode may call CloudFormation for it: a Terraform deployment may run
    where a service control policy denies every ``cloudformation:`` action, and a
    refused ``DescribeStacks`` in the preflight would fail the whole apply. Here
    every CloudFormation read raises, as it would under such a policy."""

    DENIED = client_error("DescribeStacks", "AccessDenied", "explicit deny")

    def bridged(self, request, props, **kw):
        body = event(request, props, **kw)
        body["StackId"] = BRIDGE_STACK_ID
        return body

    @pytest.mark.parametrize("request_type", ["Create", "Update"])
    def test_the_preflight_passes_without_calling_cloudformation(
        self, world, request_type
    ):
        world.cfn.status = self.DENIED
        world.cfn.imports = {EXPORTS[0]: ["IDP1-feature"]}
        old = preflight_props() if request_type == "Update" else None

        world.run(self.bridged(request_type, preflight_props(), old=old))

        assert world.response["Status"] == "SUCCESS", world.response["Reason"]
        assert world.cfn.calls == []

    def test_the_preflight_still_refuses_a_long_name(self, world):
        world.cfn.status = self.DENIED

        world.run(self.bridged("Create", preflight_props("x" * 30)))

        assert world.response["Status"] == "FAILED"
        assert "too long - max length 25" in world.response["Reason"]
        assert world.cfn.calls == []

    @pytest.mark.parametrize("request_type", ["Create", "Update"])
    def test_a_copy_runs_without_calling_cloudformation(self, world, request_type):
        world.cfn.status = self.DENIED
        v1 = world.layouts.publish("1", {"a": [layer(1), layer(2)]})
        old = copy_props(v1) if request_type == "Update" else None

        world.run(
            self.bridged(
                request_type,
                copy_props(v1),
                old=old,
                physical="p" if old else None,
            )
        )

        assert world.response["Status"] == "SUCCESS", world.response["Reason"]
        assert set(world.ecr.images) == set(v1["digests"].values())
        assert world.cfn.calls == []

    def test_a_stack_status_is_still_read_for_a_cloudformation_stack(self, world):
        """Control: the same preflight under a CloudFormation stack id reads the
        status, so the assertions above are not passing for want of a read."""
        world.cfn.status = self.DENIED

        world.run(event("Create", preflight_props()))

        assert world.response["Status"] == "FAILED"
        assert status_reads(world)
