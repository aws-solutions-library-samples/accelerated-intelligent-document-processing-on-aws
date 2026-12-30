"""`FeaturePublisher.publish` for an extension whose functions are container images.

`idp-feature-cli publish` builds the extension's images with the accelerator's image
engine, uploads them as an OCI layout under `<extension base>/<version>/images/`,
and stamps the digests and the image bootstrap into the template, through
`idp_sdk._core.extension_images` (whose own tests pin each step). These tests pin
what the publisher does with it:

* the uploaded template holds no publish token, names the layout's digests, and
  points its bootstrap at an image list that is in the bucket;
* the layout reaches the bucket before the template that names it;
* a template with a token left in it is not uploaded, with images or without;
* `IDP_SKIP_DOCKERFILE_IMAGES` refuses an extension that uses such an image before
  anything is built or uploaded;
* the mirror settings reach the UI build's environment even with no image;
* without `idp_sdk`, publish says how to install it;
* the extension's third-party notice is generated from its built images and UI
  project and uploaded beside its images, unless it is turned off.

The checkout is a throwaway copy of the files the image build reads from one, the
engine is replaced by one that writes a small, valid OCI layout, and `sam` is not
run, so nothing here needs Docker or SAM.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
from pathlib import Path
from textwrap import dedent
from types import SimpleNamespace

import boto3
import pytest

from idp_feature_sdk.publisher import FeaturePublisher

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
FEATURE_DIR = "feature-platform/demo-feature"
TEMPLATE = f"{FEATURE_DIR}/template.yaml"
BASE = "extensions/demo-feature"
VERSION = "1.2.3"

_CHECKOUT_FILES = (
    "scripts/image_inventory.py",
    "images/base-images.lock.json",
    "lib/idp_sdk/idp_sdk/_core/cfn_yaml.py",
    "lib/idp_sdk/idp_sdk/_core/oci_ecr.py",
    "lib/idp_sdk/idp_sdk/_core/image_bootstrap_handler.py",
)


def _template(recipe: str = "python", extra: str = "") -> str:
    return (
        dedent(f"""
        AWSTemplateFormatVersion: '2010-09-09'
        Transform: AWS::Serverless-2016-10-31
        Description: demo feat v<FEATURE_VERSION_TOKEN>
        Metadata:
          ArtifactPrefix: '<FEATURE_ARTIFACT_PREFIX_TOKEN>'
          LicenseMode: '<FEATURE_LICENSE_MODE_TOKEN>'
        Parameters:
          MainStackName:
            Type: String
          FeatureBucket:
            Type: String
            Default: <FEATURE_BUCKET_TOKEN>
        Resources:
          ImageRepository:
            Type: AWS::ECR::Repository
          ImageBootstrapFunction:
            Type: AWS::Lambda::Function
            Properties:
              Runtime: python3.12
              Handler: index.handler
              Code:
                ZipFile: <IMAGE_BOOTSTRAP_CODE_TOKEN>
          ImageBootstrap:
            Type: Custom::IdpImageBootstrap
            Properties:
              ServiceToken: !GetAtt ImageBootstrapFunction.Arn
              SourceBucket: '<ARTIFACT_BUCKET_TOKEN>'
              ManifestKey: '<IMAGES_MANIFEST_KEY_TOKEN>'
              ManifestSha256: '<IMAGES_MANIFEST_SHA256_TOKEN>'
              ReadGrant: '<ARTIFACT_BUCKET_TOKEN>/<PUBLIC_ARTIFACTS_PREFIX_TOKEN>/*/images/*'
              Stacks:
                - {TEMPLATE}
          ApiFunction:
            Type: AWS::Serverless::Function
            Metadata:
              IdpImage: {{source: {FEATURE_DIR}/api, recipe: {recipe}}}
            Properties:
              PackageType: Image
              ImageUri: !Sub "${{ImageRepository.RepositoryUri}}@<IMAGE_DIGEST:api>"
        """).strip()
        + "\n"
        + extra
    )


class _FakeEngine:
    """Stands in for `idp_sdk._core.images.build_images`; writes a valid layout."""

    def __init__(self):
        self.calls = 0
        self.modes: list[str] = []
        self.stages: list[str] = []

    def __call__(self, specs, options):
        self.calls += 1
        self.modes.append(options.remote_arm64_builder)
        self.stages.append("images")
        blobs = Path(options.store_dir) / "blobs" / "sha256"
        blobs.mkdir(parents=True, exist_ok=True)

        def put(data: bytes):
            hex_digest = hashlib.sha256(data).hexdigest()
            (blobs / hex_digest).write_bytes(data)
            return f"sha256:{hex_digest}", len(data)

        records = []
        for spec in specs:
            layer = put(f"layer of {spec.key}".encode())
            config = put(json.dumps({"key": spec.key}).encode())
            manifest = put(
                json.dumps(
                    {
                        "schemaVersion": 2,
                        "config": {"digest": config[0], "size": config[1]},
                        "layers": [{"digest": layer[0], "size": layer[1]}],
                    }
                ).encode()
            )
            records.append(
                {
                    "key": spec.key,
                    "digest": manifest[0],
                    "size": manifest[1],
                    "stacks": list(spec.stacks),
                }
            )
        (Path(options.store_dir) / "images.json").write_text(
            json.dumps({"schemaVersion": 1, "images": records})
        )
        return SimpleNamespace(
            records=records, built=[s.key for s in specs], cached=[], store_bytes=1
        )


class _Recording:
    """An S3 client that records the order of the objects written through it."""

    def __init__(self, client):
        self._client = client
        self.written: list[str] = []

    def upload_file(self, filename, bucket, key, **kwargs):
        self.written.append(key)
        return self._client.upload_file(filename, bucket, key, **kwargs)

    def put_object(self, **kwargs):
        self.written.append(kwargs["Key"])
        return self._client.put_object(**kwargs)

    def __getattr__(self, name):
        return getattr(self._client, name)


def _checkout_project(tmp_path: Path, demo: Path, template_text: str) -> Path:
    root = tmp_path / "checkout"
    for relative in _CHECKOUT_FILES:
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / relative, target)
    project = root / FEATURE_DIR
    shutil.copytree(demo, project)
    (project / "api").mkdir()
    (project / "api" / "index.py").write_text("def handler(e, c): return e\n")
    (project / "template.yaml").write_text(template_text)
    return project


@pytest.fixture
def no_sam(monkeypatch):
    """`sam build` and `sam package` skipped: the source template is the packaged one.

    So these tests run in the offline gate, which has no SAM CLI. The returned list
    records each stage that ran (`ui` and `sam`), because `sam package` uploads the
    code zips and a refusal must come before it.
    """
    stages: list[str] = []

    def sam(self, **_kw):
        stages.append("sam")
        return self.project_dir / "template.yaml"

    real_build = FeaturePublisher.build

    def build(self, manifest=None):
        stages.append("ui")
        return real_build(self, manifest)

    monkeypatch.setattr(FeaturePublisher, "_sam_build_and_package", sam)
    monkeypatch.setattr(FeaturePublisher, "build", build)
    return stages


@pytest.fixture
def engine(monkeypatch, no_sam):
    """The image engine replaced, sam skipped, and this checkout's idp_sdk allowed."""
    fake = _FakeEngine()
    fake.stages = no_sam  # records "images" in the same list as "ui" and "sam"
    monkeypatch.setattr(FeaturePublisher, "image_engine", fake)
    # The throwaway checkout's idp_sdk is this repository's, not its own copy.
    monkeypatch.setenv("IDP_ALLOW_FOREIGN_FIRST_PARTY", "1")
    monkeypatch.delenv("IDP_SKIP_DOCKERFILE_IMAGES", raising=False)
    # The publish exports these; set them first so they are restored afterwards.
    monkeypatch.setenv("BUILDKIT_IMAGE", "placeholder")
    return fake


def _objects(bucket: str) -> dict[str, bytes]:
    s3 = boto3.client("s3", region_name="us-east-1")
    listed = s3.list_objects_v2(Bucket=bucket).get("Contents", [])
    return {
        o["Key"]: s3.get_object(Bucket=bucket, Key=o["Key"])["Body"].read()
        for o in listed
    }


def test_an_image_extension_is_published_with_its_layout_and_a_stamped_template(
    tmp_path, demo_feature_project, feature_bucket, engine
):
    project = _checkout_project(tmp_path, demo_feature_project, _template())
    recording = _Recording(boto3.client("s3", region_name="us-east-1"))

    FeaturePublisher(project, s3_client=recording).publish(
        feature_bucket=feature_bucket, region="us-east-1"
    )

    objects = _objects(feature_bucket)
    template = objects[f"{BASE}/template.yaml"].decode()
    assert "_TOKEN>" not in template
    assert "<IMAGE_DIGEST:" not in template
    records = json.loads(objects[f"{BASE}/{VERSION}/images/images.json"])["images"]
    (api,) = records
    assert api["key"] == "demo-feature/api"
    assert api["stacks"] == [TEMPLATE]
    assert f"${{ImageRepository.RepositoryUri}}@{api['digest']}" in template
    manifest_key = next(
        line.split("'")[1] for line in template.splitlines() if "ManifestKey:" in line
    )
    assert manifest_key.startswith(f"{BASE}/{VERSION}/images/manifests/sha256-")
    assert manifest_key in objects
    assert f"ReadGrant: '{feature_bucket}/{BASE}/*/images/*'" in template
    assert f"SourceBucket: '{feature_bucket}'" in template
    assert 'ZipFile: "# Generated by idp-cli publish' in template
    # The layout went up before the template that names it.
    order = recording.written
    assert order.index(manifest_key) < order.index(f"{BASE}/template.yaml")
    assert engine.calls == 1
    # The images are built before sam package uploads the code zips.
    assert engine.stages == ["ui", "images", "sam"]


def test_a_template_with_a_token_left_in_it_is_not_uploaded(
    demo_feature_project, feature_bucket, no_sam
):
    # A template with no image at all is checked too.
    template = demo_feature_project / "template.yaml"
    template.write_text(
        template.read_text() + "Outputs:\n  X:\n    Value: '<STRAY_TOKEN>'\n"
    )

    with pytest.raises(RuntimeError, match="<STRAY_TOKEN>"):
        FeaturePublisher(demo_feature_project).publish(
            feature_bucket=feature_bucket, region="us-east-1"
        )
    assert f"{BASE}/template.yaml" not in _objects(feature_bucket)
    # Refused from the source template, before the UI build and `sam package`.
    assert no_sam == []


def test_an_image_extension_with_a_token_left_uploads_neither_layout_nor_template(
    tmp_path, demo_feature_project, feature_bucket, engine, no_sam
):
    project = _checkout_project(
        tmp_path,
        demo_feature_project,
        _template(extra="Outputs:\n  X:\n    Value: '<STRAY_TOKEN>'\n"),
    )

    with pytest.raises(RuntimeError, match="<STRAY_TOKEN>"):
        FeaturePublisher(project).publish(
            feature_bucket=feature_bucket, region="us-east-1"
        )
    assert not [k for k in _objects(feature_bucket) if k.startswith(BASE)]
    assert engine.calls == 0
    assert no_sam == []


def test_a_token_only_the_packaged_template_holds_is_refused_too(
    demo_feature_project, feature_bucket, monkeypatch
):
    # The packaged template is what is uploaded, and it is not the source the
    # pre-check read, so the template is checked again on the way out.
    packaged = demo_feature_project / "packaged.yaml"
    packaged.write_text(
        (demo_feature_project / "template.yaml").read_text()
        + "Outputs:\n  X:\n    Value: '<PACKAGED_ONLY_TOKEN>'\n"
    )
    monkeypatch.setattr(
        FeaturePublisher, "_sam_build_and_package", lambda self, **_kw: packaged
    )

    with pytest.raises(RuntimeError, match="<PACKAGED_ONLY_TOKEN>"):
        FeaturePublisher(demo_feature_project).publish(
            feature_bucket=feature_bucket, region="us-east-1"
        )
    assert f"{BASE}/template.yaml" not in _objects(feature_bucket)


#: Every extension in this repository, the scaffold included: the pre-check must
#: accept each of them, as the real publish of its packaged template does.
REPOSITORY_EXTENSIONS = sorted(
    path.parent
    for path in (REPO / "feature-platform").glob("*/feature.yaml")
    if (path.parent / "template.yaml").is_file()
)


@pytest.mark.parametrize("project", REPOSITORY_EXTENSIONS, ids=lambda p: p.name)
def test_the_precheck_accepts_every_extension_in_the_repository(project, monkeypatch):
    # Several carry a token-shaped comment (the scaffold explains the
    # `@<IMAGE_DIGEST:<key>>` form), which sam package drops and the check must not
    # read.
    monkeypatch.delenv("IDP_SKIP_DOCKERFILE_IMAGES", raising=False)
    monkeypatch.setenv("BUILDKIT_IMAGE", "placeholder")
    publisher = FeaturePublisher(project)
    manifest = publisher.validate()
    images = publisher._prepare_images(manifest, None)

    publisher._precheck_template(
        manifest, images, f"extensions/{manifest.featureId}", "bucket-us-east-1"
    )

    assert images is not None and images.specs


def test_a_token_in_a_comment_is_not_refused(
    demo_feature_project, feature_bucket, monkeypatch
):
    template = demo_feature_project / "template.yaml"
    source = template.read_text()
    template.write_text(source + "# The publisher fills <SOMETHING_TOKEN> in.\n")
    # What sam package uploads: the same template without its comments.
    packaged = demo_feature_project / "packaged.yaml"
    packaged.write_text(source)
    monkeypatch.setattr(
        FeaturePublisher, "_sam_build_and_package", lambda self, **_kw: packaged
    )

    FeaturePublisher(demo_feature_project).publish(
        feature_bucket=feature_bucket, region="us-east-1"
    )
    assert f"{BASE}/template.yaml" in _objects(feature_bucket)


def test_a_digest_token_only_in_a_comment_names_no_image(
    demo_feature_project, feature_bucket, monkeypatch
):
    # The demo project is outside any checkout: were the comment read as an
    # image, the publish would be refused for that.
    template = demo_feature_project / "template.yaml"
    source = template.read_text()
    template.write_text(
        source + "# A function would pull ${Repo}@<IMAGE_DIGEST:api>.\n"
    )
    # What sam package uploads: the same template without its comments.
    packaged = demo_feature_project / "packaged.yaml"
    packaged.write_text(source)
    monkeypatch.setattr(
        FeaturePublisher, "_sam_build_and_package", lambda self, **_kw: packaged
    )

    FeaturePublisher(demo_feature_project).publish(
        feature_bucket=feature_bucket, region="us-east-1"
    )
    assert f"{BASE}/template.yaml" in _objects(feature_bucket)
    assert not [k for k in _objects(feature_bucket) if "/images/" in k]


def test_a_template_that_is_not_yaml_is_refused_with_a_message(
    demo_feature_project, no_sam
):
    template = demo_feature_project / "template.yaml"
    template.write_text(template.read_text() + "Outputs: [unclosed\n")

    with pytest.raises(RuntimeError, match="cannot read the template"):
        FeaturePublisher(demo_feature_project).publish(
            feature_bucket="unused", region="us-east-1"
        )
    assert no_sam == []


def test_a_pack_wrapper_with_a_token_left_in_it_is_not_uploaded(
    demo_feature_project, feature_bucket, no_sam
):
    from test_pack import _make_pack

    from idp_feature_sdk.pack import PackPublisher

    _make_pack(demo_feature_project)
    wrapper = demo_feature_project / "deploy.yaml"
    wrapper.write_text(
        wrapper.read_text() + "Outputs:\n  X:\n    Value: '<WRAPPER_ONLY_TOKEN>'\n"
    )

    with pytest.raises(RuntimeError, match="<WRAPPER_ONLY_TOKEN>"):
        PackPublisher(demo_feature_project).publish(
            artifacts_bucket=feature_bucket,
            artifacts_prefix="",
            host_template_url="https://example.com/host.yaml",
            region="us-east-1",
        )
    # Refused before the feature itself is built or published.
    assert _objects(feature_bucket) == {}
    assert no_sam == []


def test_a_digest_token_naming_no_planned_image_is_refused_before_any_build(
    tmp_path, demo_feature_project, feature_bucket, engine, no_sam
):
    # Outside an ImageUri the inventory plans no image for it, so nothing could
    # ever stamp it.
    project = _checkout_project(
        tmp_path,
        demo_feature_project,
        _template(
            extra="Outputs:\n  X:\n    Value: 'repo@<IMAGE_DIGEST:not-planned>'\n"
        ),
    )

    with pytest.raises(RuntimeError, match="demo-feature/not-planned"):
        FeaturePublisher(project).publish(
            feature_bucket=feature_bucket, region="us-east-1"
        )
    assert engine.calls == 0
    assert no_sam == []
    assert _objects(feature_bucket) == {}


def test_a_skipped_dockerfile_image_refuses_before_anything_is_built_or_uploaded(
    tmp_path, demo_feature_project, feature_bucket, engine, monkeypatch
):
    project = _checkout_project(
        tmp_path, demo_feature_project, _template(recipe="dockerfile")
    )
    monkeypatch.setenv("IDP_SKIP_DOCKERFILE_IMAGES", "1")

    with pytest.raises(RuntimeError, match="IDP_SKIP_DOCKERFILE_IMAGES"):
        FeaturePublisher(project).publish(
            feature_bucket=feature_bucket, region="us-east-1"
        )
    assert engine.calls == 0
    assert _objects(feature_bucket) == {}


def test_the_remote_arm64_builder_flag_reaches_the_image_engine(
    tmp_path, demo_feature_project, feature_bucket, engine
):
    project = _checkout_project(
        tmp_path, demo_feature_project, _template(recipe="dockerfile")
    )
    FeaturePublisher(project).publish(
        feature_bucket=feature_bucket,
        region="us-east-1",
        image_request={"mirror_flags": {}, "remote_arm64_builder": "never"},
    )
    assert engine.modes == ["never"]


def test_the_mirror_settings_reach_the_ui_build_with_no_image(
    demo_feature_project, monkeypatch
):
    # Set first, so that the value the publish exports is undone afterwards.
    monkeypatch.setenv("npm_config_registry", "placeholder")
    seen = {}

    def build(self, manifest=None):
        seen["registry"] = os.environ.get("npm_config_registry")
        raise RuntimeError("stop after the UI build")

    monkeypatch.setattr(FeaturePublisher, "build", build)
    with pytest.raises(RuntimeError, match="stop after"):
        FeaturePublisher(demo_feature_project).publish(
            feature_bucket="unused",
            region="us-east-1",
            image_request={
                "mirror_flags": {"npm_registry": "https://npm.example.com/"},
                "remote_arm64_builder": None,
            },
        )
    assert seen["registry"] == "https://npm.example.com/"


def test_without_idp_sdk_publish_says_how_to_install_it(
    demo_feature_project, monkeypatch
):
    # A None entry makes `from idp_sdk import IDPClient` raise ImportError.
    monkeypatch.setitem(sys.modules, "idp_sdk", None)
    with pytest.raises(
        RuntimeError, match="pip install -e lib/idp_common_pkg -e lib/idp_sdk"
    ):
        FeaturePublisher(demo_feature_project).publish(
            feature_bucket="unused", region="us-east-1"
        )


def test_an_out_of_tree_extension_is_published_with_the_checkout_it_names(
    tmp_path, demo_feature_project, feature_bucket, engine
):
    """A project in a repository of its own (the checkout beside it, not around it):
    its paths are the project's own, and the published layout names no machine's
    checkout."""
    checkout = _checkout_project(tmp_path, demo_feature_project, _template())
    checkout_root = checkout.parent.parent
    project = tmp_path / "ext-repo" / "features" / "demo-feature"
    shutil.copytree(checkout, project)
    (project / "template.yaml").write_text(
        _template()
        .replace(f"source: {FEATURE_DIR}/api", "source: api")
        .replace(f"- {TEMPLATE}", "- template.yaml")
    )

    FeaturePublisher(project).publish(
        feature_bucket=feature_bucket,
        region="us-east-1",
        image_request={
            "mirror_flags": {},
            "remote_arm64_builder": None,
            "platform_checkout": str(checkout_root),
        },
    )

    objects = _objects(feature_bucket)
    (api,) = json.loads(objects[f"{BASE}/{VERSION}/images/images.json"])["images"]
    assert api["key"] == "demo-feature/api"
    assert api["stacks"] == ["template.yaml"]
    template = objects[f"{BASE}/template.yaml"].decode()
    assert f"${{ImageRepository.RepositoryUri}}@{api['digest']}" in template
    assert str(checkout_root) not in template and str(tmp_path) not in template


class _RealLayerEngine(_FakeEngine):
    """The fake engine, with each image's layer a real tar stream holding a package."""

    #: More files for the layer, ``{path: bytes}``.
    extra_files: dict = {}

    def __call__(self, specs, options):
        import gzip
        import io
        import tarfile

        report = super().__call__(specs, options)
        blobs = Path(options.store_dir) / "blobs" / "sha256"
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w") as tar:
            for name, data in {
                "var/task/leftpad-1.0.dist-info/METADATA": (
                    b"Metadata-Version: 2.4\nName: leftpad\nVersion: 1.0\n"
                    b"License-Expression: MIT\n"
                ),
                "var/task/leftpad-1.0.dist-info/licenses/LICENSE": b"MIT License\nCopyright 2020 Leftpad Authors\n",
                **self.extra_files,
            }.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        layer = gzip.compress(raw.getvalue(), mtime=0)
        digest = hashlib.sha256(layer).hexdigest()
        (blobs / digest).write_bytes(layer)
        images_json = Path(options.store_dir) / "images.json"
        document = json.loads(images_json.read_text())
        for record in document["images"]:
            # The manifest names the layer too, as a real build's does.
            manifest = json.loads(
                (blobs / record["digest"].split(":", 1)[1]).read_bytes()
            )
            manifest["layers"] = [{"digest": f"sha256:{digest}", "size": len(layer)}]
            body = json.dumps(manifest).encode()
            manifest_digest = hashlib.sha256(body).hexdigest()
            (blobs / manifest_digest).write_bytes(body)
            record["digest"] = f"sha256:{manifest_digest}"
            record["size"] = len(body)
            record["layers"] = manifest["layers"]
        images_json.write_text(json.dumps(document))
        report.records = document["images"]
        return report


def _lockfile(project: Path) -> None:
    ui = project / "feature-ui"
    (ui / "package.json").write_text('{"name": "demo-ui", "version": "1.0.0"}')
    (ui / "package-lock.json").write_text(
        json.dumps(
            {
                "lockfileVersion": 3,
                "packages": {
                    "": {"name": "demo-ui"},
                    "node_modules/tiny": {"version": "2.0.0", "license": "ISC"},
                    "node_modules/devtool": {
                        "version": "9.0.0",
                        "license": "MIT",
                        "dev": True,
                    },
                },
            }
        )
    )
    (ui / "node_modules" / "tiny").mkdir(parents=True)
    (ui / "node_modules" / "tiny" / "LICENSE").write_text(
        "ISC License\nCopyright tiny\n"
    )


def test_an_extension_publish_produces_its_third_party_notice(
    tmp_path, demo_feature_project, feature_bucket, engine, monkeypatch
):
    monkeypatch.setattr(FeaturePublisher, "image_engine", _RealLayerEngine())
    monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE", raising=False)
    monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE_STRICT", raising=False)
    project = _checkout_project(tmp_path, demo_feature_project, _template())
    _lockfile(project)

    FeaturePublisher(project).publish(feature_bucket=feature_bucket, region="us-east-1")

    objects = _objects(feature_bucket)
    # Beside ui-bundle.js: the file the extension's UI build wrote, as it wrote it.
    assert (
        objects[f"{BASE}/{VERSION}/THIRD-PARTY-LICENSES.txt"]
        == (project / "feature-ui" / "dist" / "THIRD-PARTY-LICENSES.txt").read_bytes()
    )
    inventory = json.loads(objects[f"{BASE}/{VERSION}/third-party-inventory.json"])
    names = {(c["kind"], c["name"]) for c in inventory["components"]}
    assert ("python", "leftpad") in names  # from the extension's built image
    assert ("npm", "tiny") in names  # from its UI project's lockfile
    assert ("npm", "devtool") not in names  # a development dependency is not shipped
    assert inventory["generatedFrom"]["images"]["count"] == 1
    # Each image carries its own, in the place LMA's images carry theirs.
    text = _image_notice(objects)
    assert text.startswith(
        "The Demo Feature extension container image demo-feature/api includes the "
        "following third-party software/licensing:\n\n"
    )
    # The extension's own address (its Marketplace listing), not the accelerator's.
    assert (
        "\n\n** Demo Feature extension; version 1.2.3 -- "
        "https://aws.amazon.com/marketplace/pp/prodview-XYZ\n" in text
    )
    assert "accelerated-intelligent-document-processing-on-aws" not in text
    assert "\n\n----------------\n\n** leftpad; version 1.0 -- " in text
    assert "\nCopyright 2020 Leftpad Authors\nLicense: MIT\n" in text


def _image_notice(objects: dict[str, bytes]) -> str:
    """``/usr/share/doc/idp/THIRD-PARTY-LICENSES.txt`` of the one published image."""
    import gzip
    import io
    import tarfile

    blobs = f"{BASE}/{VERSION}/images/blobs/sha256/"
    (record,) = json.loads(objects[f"{BASE}/{VERSION}/images/images.json"])["images"]
    manifest = json.loads(objects[blobs + record["digest"].split(":", 1)[1]])
    last = objects[blobs + manifest["layers"][-1]["digest"].split(":", 1)[1]]
    with tarfile.open(fileobj=io.BytesIO(gzip.decompress(last))) as tar:
        member = tar.extractfile("usr/share/doc/idp/THIRD-PARTY-LICENSES.txt")
        assert member is not None
        return member.read().decode()


def test_an_extension_publish_with_the_notice_off_uploads_none(
    tmp_path, demo_feature_project, feature_bucket, engine, monkeypatch
):
    monkeypatch.setenv("IDP_THIRD_PARTY_NOTICE", "off")
    project = _checkout_project(tmp_path, demo_feature_project, _template())
    FeaturePublisher(project).publish(feature_bucket=feature_bucket, region="us-east-1")
    assert not [k for k in _objects(feature_bucket) if "third-party" in k.lower()]


def test_a_strict_extension_publish_with_a_blocker_uploads_nothing(
    tmp_path, demo_feature_project, feature_bucket, engine, monkeypatch
):
    monkeypatch.setenv("IDP_THIRD_PARTY_NOTICE_STRICT", "1")
    monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE", raising=False)
    # The demo UI has no lockfile, so its npm packages are a blocker.
    project = _checkout_project(tmp_path, demo_feature_project, _template())
    with pytest.raises(RuntimeError, match="blockers"):
        FeaturePublisher(project).publish(
            feature_bucket=feature_bucket, region="us-east-1"
        )
    assert not [
        k for k in _objects(feature_bucket) if k.startswith(f"{BASE}/{VERSION}/")
    ]


def test_an_extension_ui_is_listed_from_its_module_graph(
    tmp_path, demo_feature_project, feature_bucket, engine, monkeypatch
):
    monkeypatch.setattr(FeaturePublisher, "image_engine", _RealLayerEngine())
    monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE", raising=False)
    monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE_STRICT", raising=False)
    project = _checkout_project(tmp_path, demo_feature_project, _template())
    _lockfile(project)
    manifest = project / "feature.yaml"
    manifest.write_text(
        manifest.read_text()
        + "\nlicense: the proprietary licence in this extension's LICENSE file\n"
    )
    real_build = FeaturePublisher.build

    def build(self, manifest=None):
        # What the module-graph plugin writes during the UI build.
        tiny = self.project_dir / "feature-ui" / "node_modules" / "tiny" / "index.js"
        Path(os.environ["IDP_UI_MODULE_GRAPH"]).write_text(
            json.dumps(
                {
                    "schemaVersion": 1,
                    "modules": {
                        str(tiny): {"chunks": ["ui-bundle.js"], "renderedLength": 5}
                    },
                    "assets": [],
                    "copiedPackages": [],
                }
            )
        )
        return real_build(self, manifest)

    monkeypatch.setattr(FeaturePublisher, "build", build)
    (project / "feature-ui" / "node_modules" / "tiny" / "package.json").write_text(
        '{"name": "tiny", "version": "2.0.0", "license": "ISC"}'
    )

    FeaturePublisher(project).publish(feature_bucket=feature_bucket, region="us-east-1")

    objects = _objects(feature_bucket)
    text = _image_notice(objects)
    inventory = json.loads(objects[f"{BASE}/{VERSION}/third-party-inventory.json"])
    npm = {c["name"] for c in inventory["components"] if c["kind"] == "npm"}
    assert npm == {"tiny"}  # from the graph: the lockfile's other entries are not named
    assert not [b for b in inventory["blockers"] if "bundled npm packages" in b["name"]]
    assert "proprietary licence in this extension's LICENSE file" in " ".join(
        text.split()
    )
    # The bundle is uploaded as its build wrote it, with no licence comment added.
    assert (
        objects[f"{BASE}/{VERSION}/ui-bundle.js"]
        == (project / "feature-ui" / "dist" / "ui-bundle.js").read_bytes()
    )
    latest = json.loads(objects[f"{BASE}/latest.json"])
    assert hashlib.sha256(
        objects[f"{BASE}/{VERSION}/ui-bundle.js"]
    ).hexdigest() in json.dumps(latest)


def test_an_extension_ui_with_no_module_graph_is_a_blocker(
    tmp_path, demo_feature_project, feature_bucket, engine, monkeypatch
):
    monkeypatch.setattr(FeaturePublisher, "image_engine", _RealLayerEngine())
    monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE", raising=False)
    monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE_STRICT", raising=False)
    project = _checkout_project(tmp_path, demo_feature_project, _template())
    _lockfile(project)
    FeaturePublisher(project).publish(feature_bucket=feature_bucket, region="us-east-1")
    inventory = json.loads(
        _objects(feature_bucket)[f"{BASE}/{VERSION}/third-party-inventory.json"]
    )
    assert [b for b in inventory["blockers"] if "bundled npm packages" in b["name"]]


def test_an_extension_ui_build_that_wrote_no_licence_file_is_a_blocker(
    tmp_path, demo_feature_project, feature_bucket, engine, monkeypatch
):
    monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE", raising=False)
    monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE_STRICT", raising=False)
    project = _checkout_project(tmp_path, demo_feature_project, _template())
    (project / "feature-ui" / "dist" / "THIRD-PARTY-LICENSES.txt").unlink()
    FeaturePublisher(project).publish(feature_bucket=feature_bucket, region="us-east-1")
    objects = _objects(feature_bucket)
    inventory = json.loads(objects[f"{BASE}/{VERSION}/third-party-inventory.json"])
    assert [b for b in inventory["blockers"] if "licence file of" in b["name"]]
    # The rendered notice is uploaded in its place.
    assert objects[f"{BASE}/{VERSION}/THIRD-PARTY-LICENSES.txt"].startswith(b"The ")


def test_a_public_extension_publish_is_strict_by_default(
    tmp_path, demo_feature_project, feature_bucket, engine, monkeypatch
):
    monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE", raising=False)
    monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE_STRICT", raising=False)
    project = _checkout_project(tmp_path, demo_feature_project, _template())
    # No lockfile and no module graph: the UI's packages are a blocker.
    with pytest.raises(
        RuntimeError, match="the publish is public, which makes it strict"
    ):
        FeaturePublisher(project).publish(
            feature_bucket=feature_bucket, region="us-east-1", make_public=True
        )


OWN_LICENCE = b"Copyright Example Corp.\n\nProprietary licence: all rights reserved.\n"


@pytest.mark.parametrize("declared", ["licenseFile", "default"])
def test_an_extension_s_own_licence_file_in_its_image_is_first_party(
    tmp_path, demo_feature_project, feature_bucket, engine, monkeypatch, declared
):
    monkeypatch.setattr(
        FeaturePublisher,
        "image_engine",
        type(
            "E",
            (_RealLayerEngine,),
            {"extra_files": {"var/task/skills/LICENSE": OWN_LICENCE}},
        )(),
    )
    monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE", raising=False)
    monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE_STRICT", raising=False)
    project = _checkout_project(tmp_path, demo_feature_project, _template())
    _lockfile(project)
    (project / "legal").mkdir()
    licence = project / (
        "legal/OWN-LICENSE" if declared == "licenseFile" else "LICENSE"
    )
    licence.write_bytes(OWN_LICENCE)
    manifest = project / "feature.yaml"
    manifest.write_text(
        manifest.read_text()
        + "\nlicense: the proprietary licence in this extension's LICENSE file\n"
        + ("licenseFile: legal/OWN-LICENSE\n" if declared == "licenseFile" else "")
    )

    FeaturePublisher(project).publish(feature_bucket=feature_bucket, region="us-east-1")

    objects = _objects(feature_bucket)
    inventory = json.loads(objects[f"{BASE}/{VERSION}/third-party-inventory.json"])
    assert not [c for c in inventory["components"] if "/var/task/skills" in c["name"]]
    assert not [b for b in inventory["blockers"] if "/var/task/skills" in b["name"]]
    (claim,) = inventory["firstPartyLicenceFiles"]
    assert claim["path"] == "/var/task/skills/LICENSE"
    assert claim["image"] == "demo-feature/api"
    assert claim["sha256"] == hashlib.sha256(OWN_LICENCE).hexdigest()
    # Relative to the extension's directory: no local path is published.
    assert claim["declaredFile"] == (
        "legal/OWN-LICENSE" if declared == "licenseFile" else "LICENSE"
    )
    text = " ".join(_image_notice(objects).split())
    assert (
        "licensed under the proprietary licence in this extension's LICENSE file"
        in text
    )
    assert "is at /var/task/skills/LICENSE" in text


def test_a_declared_licence_file_that_does_not_exist_is_refused(demo_feature_project):
    from idp_feature_sdk.manifest import ManifestError, load_manifest

    manifest = demo_feature_project / "feature.yaml"
    manifest.write_text(
        manifest.read_text()
        + "\nlicense: the proprietary licence\nlicenseFile: MISSING-LICENSE\n"
    )
    with pytest.raises(ManifestError, match="licence file not found"):
        load_manifest(demo_feature_project)
    manifest.write_text(
        manifest.read_text().replace(
            "licenseFile: MISSING-LICENSE", "licenseFile: ../x"
        )
    )
    with pytest.raises(ManifestError):
        load_manifest(demo_feature_project)


def test_a_licence_file_without_a_licence_is_refused(demo_feature_project):
    from idp_feature_sdk.manifest import ManifestError, load_manifest

    (demo_feature_project / "LICENSE").write_bytes(OWN_LICENCE)
    manifest = demo_feature_project / "feature.yaml"
    manifest.write_text(manifest.read_text() + "\nlicenseFile: LICENSE\n")
    with pytest.raises(ManifestError, match="license"):
        load_manifest(demo_feature_project)


def test_a_stock_default_licence_leaves_the_publish_as_it_was(
    tmp_path, demo_feature_project, feature_bucket, engine, monkeypatch
):
    mit = b"MIT License\n\nCopyright 2026 Example\n\nPermission is hereby granted, free of charge, to any person.\n"
    monkeypatch.setattr(
        FeaturePublisher,
        "image_engine",
        type(
            "E", (_RealLayerEngine,), {"extra_files": {"var/task/skills/LICENSE": mit}}
        )(),
    )
    monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE", raising=False)
    monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE_STRICT", raising=False)
    project = _checkout_project(tmp_path, demo_feature_project, _template())
    _lockfile(project)
    (project / "LICENSE").write_bytes(mit)
    manifest = project / "feature.yaml"
    manifest.write_text(manifest.read_text() + "\nlicense: MIT\n")

    FeaturePublisher(project).publish(feature_bucket=feature_bucket, region="us-east-1")

    inventory = json.loads(
        _objects(feature_bucket)[f"{BASE}/{VERSION}/third-party-inventory.json"]
    )
    # No error and no claim: the stock file is listed as it would be anyway.
    assert [
        c
        for c in inventory["components"]
        if c["name"] == "licence files in /var/task/skills"
    ]


def test_an_explicit_stock_licence_file_is_refused(
    tmp_path, demo_feature_project, feature_bucket, engine, monkeypatch
):
    monkeypatch.setattr(FeaturePublisher, "image_engine", _RealLayerEngine())
    monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE", raising=False)
    project = _checkout_project(tmp_path, demo_feature_project, _template())
    _lockfile(project)
    (project / "LICENSE").write_bytes(
        b"MIT License\n\nPermission is hereby granted, free of charge, to any person.\n"
    )
    manifest = project / "feature.yaml"
    manifest.write_text(manifest.read_text() + "\nlicense: MIT\nlicenseFile: LICENSE\n")
    with pytest.raises(Exception, match="holds a standard licence text"):
        FeaturePublisher(project).publish(
            feature_bucket=feature_bucket, region="us-east-1"
        )
