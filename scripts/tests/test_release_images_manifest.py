# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The release check compares every Region's ``images.json``.

Each Region's publish stamps the digests of its own image build into that Region's
templates, so two Regions whose ``images.json`` differ serve templates that pin
different images under one version number. ``scripts/release.py`` reads each
Region's manifest anonymously, as its other artifact checks do, and reports any
difference, or a Region it could not read, as a problem that keeps the release a
draft. Each Region must also serve the same bytes under the content-addressed key
the templates name as ``ManifestKey``. The HTTP fetch is replaced here; the Regions come from the real
``scripts/aws-release.sh``.
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def release(monkeypatch):
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    try:
        import release as module
    finally:
        sys.path.pop(0)
    monkeypatch.setattr(module, "say", lambda *_a, **_k: None)
    return module


def _serve(monkeypatch, release, bodies, content=None):
    """``fetch`` answers each Region's images.json URL from ``bodies``.

    The content-addressed URL is answered from ``content`` when it names the
    Region, else with the Region's images.json body.
    """
    fetched = []
    content = content or {}

    def fetch(url):
        fetched.append(url)
        for region, body in bodies.items():
            if f"s3.{region}." in url:
                if "/images/manifests/" in url and region in content:
                    body = content[region]
                if isinstance(body, Exception):
                    raise body
                return body
        raise AssertionError(f"unexpected URL {url}")

    monkeypatch.setattr(release, "fetch", fetch)
    return fetched


def test_identical_manifests_in_every_region_are_not_a_problem(monkeypatch, release):
    regions = [r for r, _, _ in release.publish_targets()]
    fetched = _serve(monkeypatch, release, {r: '{"images": []}' for r in regions})

    assert release.images_manifest_problems("1.2.3") == []
    assert len(fetched) == 2 * len(regions) > 2
    digest = hashlib.sha256(b'{"images": []}').hexdigest()
    assert all(
        url.endswith(("/1.2.3/images/images.json", f"/manifests/sha256-{digest}.json"))
        for url in fetched
    )
    assert sum("/1.2.3/images/manifests/sha256-" in url for url in fetched) == len(
        regions
    )


def test_a_region_without_the_content_addressed_list_is_reported(monkeypatch, release):
    regions = [r for r, _, _ in release.publish_targets()]
    bodies = {r: '{"images": []}' for r in regions}
    _serve(
        monkeypatch,
        release,
        bodies,
        content={
            regions[0]: OSError("HTTP Error 404: Not Found"),
            regions[-1]: '{"images": ["other"]}',
        },
    )

    problems = release.images_manifest_problems("1.2.3")

    assert len(problems) == 2
    assert problems[0].startswith(f"{regions[0]}: could not read ")
    assert "/1.2.3/images/manifests/sha256-" in problems[0]
    assert problems[1].startswith(f"{regions[-1]}: ")
    assert "does not hold the bytes of images.json" in problems[1]


def test_a_region_with_another_manifest_is_reported(monkeypatch, release):
    regions = [r for r, _, _ in release.publish_targets()]
    bodies = {r: '{"images": []}' for r in regions}
    bodies[regions[-1]] = '{"images": [{"key": "fn"}]}'
    _serve(monkeypatch, release, bodies)

    problems = release.images_manifest_problems("1.2.3")

    assert len(problems) == 1
    assert "different images.json" in problems[0] and regions[-1] in problems[0]


def test_a_region_whose_manifest_cannot_be_read_is_reported(monkeypatch, release):
    regions = [r for r, _, _ in release.publish_targets()]
    bodies = {r: '{"images": []}' for r in regions}
    bodies[regions[0]] = OSError("HTTP Error 403: Forbidden")
    _serve(monkeypatch, release, bodies)

    problems = release.images_manifest_problems("1.2.3")

    assert problems == [
        f"{regions[0]}: could not read "
        f"{release.base_url(*release.publish_targets()[0])}/1.2.3/images/images.json "
        "(HTTP Error 403: Forbidden)"
    ]


def test_the_artifact_verification_includes_the_comparison(monkeypatch, release):
    """``verify_artifacts`` is what the release flow calls; the check must be in it."""
    monkeypatch.setattr(release, "url_status", lambda url: 200)
    monkeypatch.setattr(
        release, "images_manifest_problems", lambda version: ["images differ"]
    )
    monkeypatch.setattr(release, "terraform_module_problems", lambda version: [])

    def fetch(url):
        if url.endswith("idp-main-latest.json"):
            return '{"version": "1.2.3"}'
        return "Description: x (v1.2.3)\n"

    monkeypatch.setattr(release, "fetch", fetch)

    assert release.verify_artifacts("1.2.3") == ["images differ"]
