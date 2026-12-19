# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""One extension template's images, for ``idp-feature-cli publish`` (``extension_images``).

What is pinned, and why each one matters:

* **The plan** reads only the template being published, keys its images by the
  template's directory as ``idp-cli publish`` keys a bundled extension's, and
  refuses, before anything is built or uploaded, what the publish could not
  complete: an image ``IDP_SKIP_DOCKERFILE_IMAGES`` leaves out, a bootstrap whose
  ``Stacks`` would select none of the images (which is what a scaffolded project
  had), a template with images and no bootstrap, and a project outside a checkout.
* **Provenance**: the engine that builds the images is the checkout's, or the
  publish refuses, because the bootstrap copying them is built from the checkout.
* **The bake** leaves no publish token, names the content-addressed image list the
  upload then writes, gives the bootstrap role a read grant that covers the layout,
  and refuses an image no token names.
* **The build** runs the engine on the checkout with the extension's own layout,
  the requested remote arm64 builder mode, and the mirror settings exported as
  ``idp-cli publish`` exports them.

The checkout is a throwaway copy of the files the module reads from one (the
image inventory, the base-image lock and the bootstrap's sources), and the engine
is replaced by one that writes a small, valid OCI layout, so nothing runs Docker.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import boto3
import pytest
from moto import mock_aws

from idp_sdk._core import extension_images, image_bootstrap_inline, image_publish

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
TEMPLATE = "feature-platform/my-ext/template.yaml"
BUCKET = "ext-artifacts-us-west-2"
BASE = "extensions/my-ext"
VERSION = "1.0.0"
FOREIGN_TREE_ENV = {extension_images.FOREIGN_OVERRIDE_VARIABLE: "1"}

_CHECKOUT_FILES = (
    "scripts/image_inventory.py",
    "images/base-images.lock.json",
    "lib/idp_sdk/idp_sdk/_core/cfn_yaml.py",
    "lib/idp_sdk/idp_sdk/_core/oci_ecr.py",
    "lib/idp_sdk/idp_sdk/_core/image_bootstrap_handler.py",
)


def extension_template(stacks=TEMPLATE, recipe="python", bootstrap=True):
    """An extension template with two images, shaped like the scaffold's."""
    bootstrap_block = f"""
  ImageBootstrapFunction:
    Type: AWS::Lambda::Function
    Properties:
      Runtime: python3.12
      Handler: index.handler
      Code:
        ZipFile: <IMAGE_BOOTSTRAP_CODE_TOKEN>
  ImageBootstrapRole:
    Type: AWS::IAM::Role
    Properties:
      Policies:
        - PolicyDocument:
            Statement:
              - Effect: Allow
                Action: s3:GetObject
                Resource: !Sub 'arn:${{AWS::Partition}}:s3:::<ARTIFACT_BUCKET_TOKEN>/<PUBLIC_ARTIFACTS_PREFIX_TOKEN>/*/images/*'
  ImageBootstrap:
    Type: Custom::IdpImageBootstrap
    Properties:
      ServiceToken: !GetAtt ImageBootstrapFunction.Arn
      SourceBucket: '<ARTIFACT_BUCKET_TOKEN>'
      ManifestKey: '<IMAGES_MANIFEST_KEY_TOKEN>'
      ManifestSha256: '<IMAGES_MANIFEST_SHA256_TOKEN>'
      Stacks:
        - {stacks}
"""
    return f"""AWSTemplateFormatVersion: '2010-09-09'
Transform: AWS::Serverless-2016-10-31
Resources:
  ImageRepository:
    Type: AWS::ECR::Repository
{bootstrap_block if bootstrap else ""}
  ApiFunction:
    Type: AWS::Serverless::Function
    Metadata:
      IdpImage: {{source: feature-platform/my-ext/api, recipe: {recipe}}}
    Properties:
      PackageType: Image
      ImageUri: !Sub "${{ImageRepository.RepositoryUri}}@<IMAGE_DIGEST:api>"
  WorkerFunction:
    Type: AWS::Serverless::Function
    Metadata:
      IdpImage: {{source: feature-platform/my-ext/worker, recipe: python}}
    Properties:
      PackageType: Image
      ImageUri: !Sub "${{ImageRepository.RepositoryUri}}@<IMAGE_DIGEST:worker>"
"""


def make_checkout(root: Path, template_text: str | None = None) -> Path:
    """A checkout holding what the module reads, one extension and one bystander."""
    for relative in _CHECKOUT_FILES:
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / relative, target)
    project = root / "feature-platform" / "my-ext"
    for name in ("api", "worker"):
        (project / name).mkdir(parents=True)
        (project / name / "index.py").write_text("def handler(e, c): return e\n")
    (project / "template.yaml").write_text(
        template_text if template_text is not None else extension_template()
    )
    # Another extension in the same checkout, which a publish of my-ext must not read.
    other = root / "feature-platform" / "other"
    (other / "fn").mkdir(parents=True)
    (other / "fn" / "index.py").write_text("def handler(e, c): return e\n")
    (other / "template.yaml").write_text(
        extension_template(stacks="feature-platform/other/template.yaml")
        .replace("feature-platform/my-ext/api", "feature-platform/other/fn")
        .replace("feature-platform/my-ext/worker", "feature-platform/other/fn")
    )
    return project


def write_layout(store_dir: Path, specs) -> list[dict]:
    """A small, valid OCI layout and ``images.json`` holding one image per spec."""
    blobs = Path(store_dir) / "blobs" / "sha256"
    blobs.mkdir(parents=True, exist_ok=True)

    def put(data: bytes) -> tuple[str, int]:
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
                    "mediaType": "application/vnd.oci.image.manifest.v1+json",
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
    (Path(store_dir) / "images.json").write_text(
        json.dumps({"schemaVersion": 1, "images": records}, indent=1)
    )
    return records


class FakeEngine:
    """Stands in for ``images.build_images``: records its arguments, writes a layout."""

    def __init__(self):
        self.calls = []

    def __call__(self, specs, options):
        self.calls.append((list(specs), options))
        records = write_layout(options.store_dir, specs)
        return SimpleNamespace(
            records=records,
            built=[s.key for s in specs],
            cached=[],
            store_bytes=1,
        )


@pytest.fixture
def project(tmp_path):
    return make_checkout(tmp_path / "checkout")


def _images(project, environ=None, request=None, logs=None):
    return extension_images.ExtensionImages(
        project,
        project / "template.yaml",
        request,
        environ=FOREIGN_TREE_ENV if environ is None else environ,
        log=(logs.append if logs is not None else lambda _line: None),
    )


def _built(project, **kwargs):
    images = _images(project, **kwargs)
    images.plan()
    images.settings = extension_images.mirror_settings({}, {})
    images.build(region="us-west-2", bucket=BUCKET, build=FakeEngine())
    return images


# --------------------------------------------------------------------------- #
# The plan
# --------------------------------------------------------------------------- #


def test_the_plan_reads_only_this_template_and_keys_images_by_its_directory(project):
    specs = _images(project).plan()

    assert sorted(s.key for s in specs) == ["my-ext/api", "my-ext/worker"]
    assert {s.stacks for s in specs} == {(TEMPLATE,)}
    assert {s.source for s in specs} == {
        "feature-platform/my-ext/api",
        "feature-platform/my-ext/worker",
    }


def test_a_bootstrap_whose_stacks_name_another_template_is_refused(tmp_path):
    # What a project scaffolded from feature-template carried: the scaffold's path.
    project = make_checkout(
        tmp_path / "c",
        extension_template(stacks="feature-platform/feature-template/template.yaml"),
    )
    with pytest.raises(extension_images.ExtensionImageError, match="copy none"):
        _images(project).plan()


def test_a_template_with_images_and_no_bootstrap_is_refused(tmp_path):
    project = make_checkout(tmp_path / "c", extension_template(bootstrap=False))
    with pytest.raises(extension_images.ExtensionImageError, match="nothing would"):
        _images(project).plan()


def test_a_skipped_dockerfile_image_refuses_the_publish_before_anything_builds(
    tmp_path,
):
    project = make_checkout(tmp_path / "c", extension_template(recipe="dockerfile"))
    environ = {**FOREIGN_TREE_ENV, image_publish.SKIP_DOCKERFILE_IMAGES_VARIABLE: "1"}
    with pytest.raises(extension_images.ExtensionImageError, match="my-ext/api"):
        _images(project, environ=environ).plan()
    # Without the opt-out the same template plans, with the dockerfile image in it.
    specs = _images(project).plan()
    assert {s.key: s.recipe for s in specs}["my-ext/api"] == "dockerfile"


def test_a_project_outside_a_checkout_is_refused(tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "template.yaml").write_text(extension_template())
    with pytest.raises(extension_images.ExtensionImageError, match="not inside"):
        _images(outside)


def test_a_template_outside_the_checkout_is_refused(project, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "template.yaml").write_text(extension_template())
    with pytest.raises(extension_images.ExtensionImageError, match="not inside the"):
        extension_images.ExtensionImages(
            project, elsewhere / "template.yaml", environ=FOREIGN_TREE_ENV
        )


def test_a_template_of_the_main_stack_is_refused(project):
    checkout = project.parent.parent
    (checkout / "template.yaml").write_text(
        "AWSTemplateFormatVersion: '2010-09-09'\nResources: {}\n"
    )
    images = extension_images.ExtensionImages(
        checkout, checkout / "template.yaml", environ=FOREIGN_TREE_ENV
    )
    with pytest.raises(extension_images.ExtensionImageError, match="main stack"):
        images.plan()


def test_an_idp_sdk_from_another_tree_is_refused_unless_the_override_is_set(project):
    # This test's idp_sdk is the repository's, not the throwaway checkout's.
    with pytest.raises(extension_images.ExtensionImageError, match="make setup"):
        _images(project, environ={})
    logs = []
    _images(project, logs=logs)
    assert any(extension_images.FOREIGN_OVERRIDE_VARIABLE in line for line in logs)


def test_the_repositorys_own_idp_sdk_is_accepted_without_the_override():
    sample = REPO / "feature-platform" / "sample-feature"
    images = extension_images.ExtensionImages(
        sample, sample / "template.yaml", environ={}
    )
    assert images.checkout == REPO
    assert images.template == "feature-platform/sample-feature/template.yaml"


def test_declares_images_sees_a_digest_token_or_the_bootstrap():
    assert extension_images.declares_images(extension_template())
    assert extension_images.declares_images("ZipFile: <IMAGE_BOOTSTRAP_CODE_TOKEN>")
    assert not extension_images.declares_images(
        "Resources: {}\n<FEATURE_VERSION_TOKEN>"
    )


# --------------------------------------------------------------------------- #
# The build
# --------------------------------------------------------------------------- #


def test_the_build_runs_the_engine_on_the_checkout_into_the_extensions_layout(
    project,
):
    images = _images(project)
    images.plan()
    images.settings = extension_images.mirror_settings({}, {})
    engine = FakeEngine()
    images.build(region="us-west-2", bucket=BUCKET, build=engine)

    ((specs, options),) = engine.calls
    assert Path(options.source_dir) == project.parent.parent
    assert Path(options.store_dir) == project / ".aws-sam" / "images" / "oci"
    assert Path(options.work_dir) == project / ".aws-sam" / "images" / "work"
    # No dockerfile-recipe image: no remote builder is offered.
    assert options.remote_builder is None
    assert set(images.digests) == {"my-ext/api", "my-ext/worker"}


@pytest.mark.parametrize(
    ("mode", "builder"), [("auto", True), ("always", True), ("never", False)]
)
def test_a_dockerfile_image_gets_the_remote_builder_the_flag_allows(
    tmp_path, mode, builder
):
    project = make_checkout(tmp_path / "c", extension_template(recipe="dockerfile"))
    images = _images(
        project, request=extension_images.ImageBuildRequest(remote_arm64_builder=mode)
    )
    images.plan()
    images.settings = extension_images.mirror_settings({}, {})
    engine = FakeEngine()
    images.build(
        region="us-west-2",
        bucket=BUCKET,
        expected_bucket_owner="123456789012",
        build=engine,
    )

    ((_specs, options),) = engine.calls
    assert options.remote_arm64_builder == mode
    if builder:
        assert options.remote_builder.bucket == BUCKET
        assert options.remote_builder.region == "us-west-2"
        assert options.remote_builder.expected_bucket_owner == "123456789012"
    else:
        assert options.remote_builder is None
        assert "--remote-arm64-builder never" in options.remote_unavailable


def test_the_mirror_settings_are_exported_as_idp_cli_publish_exports_them(
    project, monkeypatch
):
    # Set first, so that what the publish exports is undone after the test.
    monkeypatch.setenv("npm_config_registry", "placeholder")
    monkeypatch.setenv("BUILDKIT_IMAGE", "placeholder")
    request = extension_images.ImageBuildRequest(
        mirror_flags={
            "npm_registry": "https://npm.example.com/",
            "registry_mirrors": ["docker.io=mirror.example.com/hub"],
        }
    )
    images = _images(project, request=request)
    images.apply_settings()

    import os

    assert os.environ["npm_config_registry"] == "https://npm.example.com/"
    # The pinned BuildKit image, through the registry mirror.
    assert os.environ["BUILDKIT_IMAGE"].startswith("mirror.example.com/hub/")
    assert "@sha256:" in os.environ["BUILDKIT_IMAGE"]


def test_an_explicit_buildkit_image_goes_through_the_registry_mirror_too():
    from idp_sdk._core.images import settings as image_settings

    digest = "sha256:" + "d" * 64
    chosen = extension_images.mirror_settings(
        {
            "buildkit_image": f"moby/buildkit:v9@{digest}",
            "registry_mirrors": ["docker.io=mirror.example.com/hub"],
        },
        {},
    )
    reference = image_settings.buildkit_reference(
        chosen, image_settings.load_lock(REPO)
    )
    assert reference == f"mirror.example.com/hub/moby/buildkit:v9@{digest}"


def test_an_unknown_or_malformed_mirror_setting_is_refused():
    with pytest.raises(extension_images.ExtensionImageError):
        extension_images.mirror_settings({"registry_mirrors": ["no-equals"]}, {})


# --------------------------------------------------------------------------- #
# The bake and the upload
# --------------------------------------------------------------------------- #


def test_the_bake_leaves_no_token_and_points_the_bootstrap_at_the_layout(project):
    images = _built(project)
    text = (project / "template.yaml").read_text()

    baked = images.bake(text, bucket=BUCKET, extension_base=BASE, version=VERSION)

    assert image_publish.unresolved_tokens(baked) == []
    for key, digest in images.digests.items():
        assert f"@{digest}" in baked, key
    sha256 = image_publish.file_sha256(images.layout_dir / "images.json")
    assert (
        f"ManifestKey: '{BASE}/{VERSION}/images/manifests/sha256-{sha256}.json'"
        in baked
    )
    assert f"ManifestSha256: '{sha256}'" in baked
    assert f"SourceBucket: '{BUCKET}'" in baked
    # The role's read grant covers this version's layout and every earlier one's.
    assert f"s3:::{BUCKET}/{BASE}/*/images/*" in baked
    code = image_bootstrap_inline.yaml_scalar(
        image_bootstrap_inline.build_inline_code(images.checkout)
    )
    assert f"ZipFile: {code}" in baked


def test_the_bake_refuses_an_image_no_token_names(project):
    images = _built(project)
    images.digests["my-ext/stray"] = "sha256:" + "c" * 64
    with pytest.raises(extension_images.ExtensionImageError, match="my-ext/stray"):
        images.bake(
            (project / "template.yaml").read_text(),
            bucket=BUCKET,
            extension_base=BASE,
            version=VERSION,
        )


def test_the_bake_refuses_a_token_naming_no_built_image(project):
    images = _built(project)
    text = (project / "template.yaml").read_text() + "# <IMAGE_DIGEST:missing>\n"
    with pytest.raises(extension_images.ExtensionImageError, match="my-ext/missing"):
        images.bake(text, bucket=BUCKET, extension_base=BASE, version=VERSION)


def test_the_precheck_bakes_the_source_template_before_anything_is_built(project):
    images = _images(project)
    images.plan()  # no build: no layout, no digest yet
    text = (project / "template.yaml").read_text()

    prechecked = images.precheck(text, bucket=BUCKET, extension_base=BASE)

    assert image_publish.unresolved_tokens(prechecked) == []
    assert f"s3:::{BUCKET}/{BASE}/*/images/*" in prechecked
    # The real inline code, so a failure to build it is reported here too.
    assert "# Generated by idp-cli publish" in prechecked
    assert not (project / ".aws-sam").exists()


def test_template_content_drops_comments_and_keeps_every_value():
    text = (
        "# Functions pull ${Repo}@<IMAGE_DIGEST:<key>>.\n"
        "Resources:\n  F:\n    Properties:\n"
        '      ImageUri: !Sub "${Repo}@<IMAGE_DIGEST:api>"\n'
    )
    content = extension_images.template_content(text)

    assert "<IMAGE_DIGEST:<key>>" not in content
    assert "${Repo}@<IMAGE_DIGEST:api>" in content
    assert extension_images.declares_images(content)
    assert not extension_images.declares_images(
        extension_images.template_content(
            "# ${Repo}@<IMAGE_DIGEST:api>\nResources: {}\n"
        )
    )
    with pytest.raises(extension_images.ExtensionImageError, match="cannot read"):
        extension_images.template_content("Resources: [unclosed\n")


def test_the_precheck_refuses_a_token_or_an_image_left_over(project):
    images = _images(project)
    images.plan()
    text = (project / "template.yaml").read_text()
    with pytest.raises(extension_images.ExtensionImageError, match="my-ext/stray"):
        images.precheck(
            text + "# <IMAGE_DIGEST:stray>\n", bucket=BUCKET, extension_base=BASE
        )
    without_worker = text.replace("@<IMAGE_DIGEST:worker>", "@sha256:pinned")
    with pytest.raises(extension_images.ExtensionImageError, match="my-ext/worker"):
        images.precheck(without_worker, bucket=BUCKET, extension_base=BASE)


def test_the_upload_writes_the_list_the_baked_template_names(project, monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    images = _built(project)
    baked = images.bake(
        (project / "template.yaml").read_text(),
        bucket=BUCKET,
        extension_base=BASE,
        version=VERSION,
    )
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-west-2")
        s3.create_bucket(
            Bucket=BUCKET,
            CreateBucketConfiguration={"LocationConstraint": "us-west-2"},
        )
        result = images.upload(s3, BUCKET, f"{BASE}/{VERSION}")
        keys = {
            o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET, Prefix=BASE)["Contents"]
        }

    assert f"ManifestKey: '{result.manifest_key}'" in baked
    assert result.manifest_key in keys
    assert f"{BASE}/{VERSION}/images/images.json" in keys
    blobs = {k for k in keys if "/images/blobs/sha256/" in k}
    # Two images of a config, a layer and a manifest each.
    assert len(blobs) == 6


def test_the_shared_bake_replaces_a_quoted_code_token_whole():
    text = "ZipFile: '<IMAGE_BOOTSTRAP_CODE_TOKEN>'\nB: \"<ARTIFACT_BUCKET_TOKEN>\"\n"
    baked = image_publish.bake_bootstrap_tokens(
        text,
        code='"print(1)"',
        manifest_key="k",
        manifest_sha256="s",
        bucket="b",
        prefix="p",
    )
    assert baked == 'ZipFile: "print(1)"\nB: "b"\n'


# --------------------------------------------------------------------------- #
# The public entry points: IDPClient().publish
# --------------------------------------------------------------------------- #


def _publish_operations():
    from idp_sdk import IDPClient

    return IDPClient(region="us-west-2").publish


def test_the_operation_plans_an_image_template(project, monkeypatch):
    monkeypatch.setenv(extension_images.FOREIGN_OVERRIDE_VARIABLE, "1")
    monkeypatch.setenv("BUILDKIT_IMAGE", "placeholder")
    images = _publish_operations().extension_images(
        str(project),
        str(project / "template.yaml"),
        remote_arm64_builder="never",
        engine=FakeEngine(),
    )
    assert sorted(s.key for s in images.specs) == ["my-ext/api", "my-ext/worker"]
    assert images.request.remote_arm64_builder == "never"
    images.build(region="us-west-2", bucket=BUCKET)
    assert set(images.digests) == {"my-ext/api", "my-ext/worker"}


def test_the_operation_returns_none_for_a_template_without_images_and_exports_the_mirrors(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("npm_config_registry", "placeholder")
    template = tmp_path / "template.yaml"
    template.write_text("Resources:\n  T:\n    Type: AWS::SNS::Topic\n")
    found = _publish_operations().extension_images(
        str(tmp_path),
        str(template),
        mirror_flags={"npm_registry": "https://npm.example.com/"},
    )
    import os

    assert found is None
    assert os.environ["npm_config_registry"] == "https://npm.example.com/"


def test_the_operation_refusals_are_sdk_validation_errors(tmp_path):
    from idp_sdk import IDPValidationError

    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "template.yaml").write_text(extension_template())
    with pytest.raises(IDPValidationError, match="not inside"):
        _publish_operations().extension_images(
            str(outside), str(outside / "template.yaml")
        )
    with pytest.raises(IDPValidationError, match="<LEFT_TOKEN>"):
        _publish_operations().refuse_unresolved_tokens("a: <LEFT_TOKEN>\n", "t.yaml")
    _publish_operations().refuse_unresolved_tokens("a: b\n", "t.yaml")
