# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The publisher bakes each extension's image bootstrap into its template.

An extension stack copies its own images with the main stack's bootstrap, so its
template carries the same inline code token and the same manifest tokens, plus the
bucket and prefix its role may read. The template is baked after ``sam package``,
which may quote a scalar; these tests feed every bundled extension template, as is
and with the code token quoted both ways, through the same steps the publisher runs
(``_upload_sample_feature_artifacts``): the two feature tokens, the bootstrap, the
digest stamp and the refusal of any token left, then parse the result.
"""

from __future__ import annotations

import io
import re
import types
from pathlib import Path

import pytest
from rich.console import Console

from idp_sdk._core import image_bootstrap_inline, image_publish
from idp_sdk._core.cfn_yaml import load_cfn_yaml
from idp_sdk._core.publish import IDPPublisher

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
FEATURES = sorted(
    p.parent.name
    for p in (REPO / "feature-platform").glob("*/template.yaml")
    if "ImageBootstrap:" in p.read_text(encoding="utf-8")
)
MANIFEST_KEY = "idp/0.7.0/images/manifests/sha256-" + "a" * 64 + ".json"
MANIFEST_SHA = "a" * 64


def _publisher() -> IDPPublisher:
    pub = IDPPublisher(verbose=False)
    pub.console = Console(file=io.StringIO(), width=300, no_color=True)
    pub.bucket = "artifacts-bucket"
    pub.region = "us-west-2"
    pub.prefix = "idp"
    pub.version = "0.7.0"
    pub.prefix_and_version = "idp/0.7.0"
    pub.layout_upload = types.SimpleNamespace(
        manifest_key=MANIFEST_KEY, manifest_sha256=MANIFEST_SHA
    )
    return pub


def _bake(pub: IDPPublisher, feature: str, text: str) -> str:
    """What ``_upload_sample_feature_artifacts`` does to a packaged template."""
    text = text.replace("<FEATURE_VERSION_TOKEN>", "9.9.9").replace(
        "<FEATURE_ARTIFACT_PREFIX_TOKEN>", f"idp/extensions/{feature}"
    )
    text = pub.bake_feature_bootstrap(text)
    digests = {
        f"{feature}/{key}": "sha256:" + "b" * 64
        for key in image_publish.DIGEST_TOKEN.findall(text)
    }
    pub.image_digests = digests
    text = pub.stamp_image_digests(text, feature, scope=feature)
    # Tokens a third-party publish substitutes; a bundled template may carry them.
    text = re.sub(
        r"<FEATURE_(?:BUCKET|PRODUCT_CODE|LISTING_URL|LICENSE_MODE)_TOKEN>", "x", text
    )
    pub.refuse_unresolved_tokens(text, feature)
    return text


def test_every_bundled_extension_with_functions_has_a_bootstrap():
    assert {
        "confbench-testset",
        "decision-model-decider",
        "idp-data-generator",
        "pii-anonymizer",
        "sample-feature",
        "sample-health-insurance-review",
    } <= set(FEATURES)


@pytest.mark.parametrize("quote", ["", "'", '"'])
@pytest.mark.parametrize("feature", FEATURES)
def test_the_baked_template_carries_the_bootstrap_code_and_manifest(
    feature, quote, monkeypatch
):
    monkeypatch.chdir(REPO)
    source = (REPO / "feature-platform" / feature / "template.yaml").read_text(
        encoding="utf-8"
    )
    token = image_bootstrap_inline.PLACEHOLDER
    # sam package writes no comments (some here spell a token as an example).
    uncommented = re.sub(r"(?m)^\s*#.*\n", "", source)
    packaged = uncommented.replace(
        f"ZipFile: {token}", f"ZipFile: {quote}{token}{quote}"
    )
    assert packaged.count(token) == 1

    baked = _bake(_publisher(), feature, packaged)

    resources = load_cfn_yaml(baked)["Resources"]
    code = resources["ImageBootstrapFunction"]["Properties"]["Code"]["ZipFile"]
    assert code == image_bootstrap_inline.build_inline_code(REPO)
    props = resources["ImageBootstrap"]["Properties"]
    assert props["SourceBucket"] == "artifacts-bucket"
    assert props["ManifestKey"] == MANIFEST_KEY
    assert props["ManifestSha256"] == MANIFEST_SHA
    assert props["ReleaseVersion"] == "9.9.9"
    assert props["Stacks"] == [f"feature-platform/{feature}/template.yaml"]
    statements = [
        s
        for p in resources["ImageBootstrapRole"]["Properties"]["Policies"]
        for s in p["PolicyDocument"]["Statement"]
    ]
    (read,) = [s for s in statements if s.get("Action") == "s3:GetObject"]
    assert "artifacts-bucket/idp/*/images/*" in str(read["Resource"])


def test_a_publish_with_no_image_names_no_manifest(monkeypatch):
    monkeypatch.chdir(REPO)
    pub = _publisher()
    pub.layout_upload = None
    text = "SourceBucket: '<ARTIFACT_BUCKET_TOKEN>'\nManifestKey: '<IMAGES_MANIFEST_KEY_TOKEN>'\n"
    assert pub.bake_feature_bootstrap(text) == (
        "SourceBucket: 'artifacts-bucket'\nManifestKey: ''\n"
    )
