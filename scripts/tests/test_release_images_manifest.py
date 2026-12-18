# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The release check compares every Region's ``images.json``.

Each Region's publish stamps the digests of its own image build into that Region's
templates, so two Regions whose ``images.json`` differ serve templates that pin
different images under one version number. ``scripts/release.py`` reads each
Region's manifest anonymously, as its other artifact checks do, and reports any
difference, or a Region it could not read, as a problem that keeps the release a
draft. The HTTP fetch is replaced here; the Regions come from the real
``scripts/aws-release.sh``.
"""

from __future__ import annotations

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


def _serve(monkeypatch, release, bodies):
    """``fetch`` answers each Region's images.json URL from ``bodies``."""
    fetched = []

    def fetch(url):
        fetched.append(url)
        for region, body in bodies.items():
            if f"s3.{region}." in url:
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
    assert len(fetched) == len(regions) > 1
    assert all(url.endswith("/1.2.3/images/images.json") for url in fetched)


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

    def fetch(url):
        if url.endswith("idp-main-latest.json"):
            return '{"version": "1.2.3"}'
        return "Description: x (v1.2.3)\n"

    monkeypatch.setattr(release, "fetch", fetch)

    assert release.verify_artifacts("1.2.3") == ["images differ"]
