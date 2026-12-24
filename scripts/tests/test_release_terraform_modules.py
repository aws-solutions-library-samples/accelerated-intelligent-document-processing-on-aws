# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every Region's release carries the standard and the headless Terraform module.

``scripts/aws-release.sh`` publishes each Region with ``--terraform --headless``,
which uploads the standard module and the headless one beside it, each with its
versions index and ``-latest.json`` pointer (issue #2296). ``scripts/release.py``
then reads both pointers in every Region anonymously, as its other artifact checks
do, and reports a pointer naming another version, a module URL outside that
Region's versioned prefix, or a zip or index that is not anonymously readable.
The HTTP calls are replaced here; the Regions come from the real release script.
"""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "aws-release.sh"

pytestmark = pytest.mark.unit


@pytest.fixture
def release(monkeypatch):
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    try:
        import release as module
    finally:
        sys.path.pop(0)
    monkeypatch.setattr(module, "say", lambda *_a, **_k: None)
    return module


def _publish_lines() -> list[list[str]]:
    return [
        shlex.split(line)
        for line in SCRIPT.read_text().splitlines()
        if line.strip().startswith("idp-cli publish")
    ]


def test_every_region_publishes_the_standard_and_the_headless_module():
    lines = _publish_lines()
    assert len(lines) > 1
    for args in lines:
        assert "--terraform" in args, args
        assert "--headless" in args, args
        # The headless module is public only because the publish is.
        assert "--public" in args, args


def _pointers(release, version):
    """Every pointer URL the check reads, each answered with a correct pointer."""
    bodies = {}
    for region, basename, prefix in release.publish_targets():
        b = release.base_url(region, basename, prefix)
        for variant in release.TERRAFORM_VARIANTS:
            stem = f"idp-terraform-{variant}" if variant else "idp-terraform"
            bodies[f"{b}/terraform/{stem}-latest.json"] = json.dumps(
                {
                    "version": version,
                    "moduleUrl": f"{b}/{version}/terraform/{stem}-{version}.zip",
                    "sha256": "0" * 64,
                }
            )
    return bodies


def _serve(monkeypatch, release, bodies, status=None):
    fetched, headed = [], []

    def fetch(url):
        fetched.append(url)
        answer = bodies[url]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def url_status(url):
        headed.append(url)
        for needle, code in (status or {}).items():
            if needle in url:
                return code
        return 200

    monkeypatch.setattr(release, "fetch", fetch)
    monkeypatch.setattr(release, "url_status", url_status)
    return fetched, headed


def test_both_modules_in_every_region_are_not_a_problem(monkeypatch, release):
    regions = [r for r, _, _ in release.publish_targets()]
    fetched, headed = _serve(monkeypatch, release, _pointers(release, "1.2.3"))

    assert release.terraform_module_problems("1.2.3") == []
    assert len(fetched) == 2 * len(regions)
    assert sum(u.endswith("idp-terraform-headless-latest.json") for u in fetched) == (
        len(regions)
    )
    assert sum(
        u.endswith("/1.2.3/terraform/idp-terraform-headless-1.2.3.zip") for u in headed
    ) == len(regions)
    assert sum(u.endswith("idp-terraform-headless-versions.json") for u in headed) == (
        len(regions)
    )


def test_a_region_without_the_headless_module_is_reported(monkeypatch, release):
    region = release.publish_targets()[-1][0]
    bodies = _pointers(release, "1.2.3")
    for url in bodies:
        if f"s3.{region}." in url and "headless" in url:
            bodies[url] = OSError("HTTP Error 403: Forbidden")
    _serve(monkeypatch, release, bodies)

    problems = release.terraform_module_problems("1.2.3")

    assert len(problems) == 1
    assert problems[0].startswith(f"{region}: the headless Terraform module: ")
    assert "could not read" in problems[0] and "403" in problems[0]


def test_a_stale_or_misplaced_pointer_is_reported(monkeypatch, release):
    region = release.publish_targets()[0][0]
    stale = json.dumps(
        {
            "version": "1.2.2",
            "moduleUrl": "https://s3.us-east-1.amazonaws.com/other/x.zip",
        }
    )
    bodies = _pointers(release, "1.2.3")
    for url in list(bodies):
        if f"s3.{region}." in url and url.endswith(
            "idp-terraform-headless-latest.json"
        ):
            bodies[url] = stale
    _serve(monkeypatch, release, bodies)

    problems = release.terraform_module_problems("1.2.3")

    assert len(problems) == 2
    assert all(
        p.startswith(f"{region}: the headless Terraform module") for p in problems
    )
    assert "names 1.2.2" in problems[0]
    assert "other/x.zip" in problems[1]


def test_a_module_or_index_that_is_not_public_is_reported(monkeypatch, release):
    _serve(
        monkeypatch,
        release,
        _pointers(release, "1.2.3"),
        status={"idp-terraform-1.2.3.zip": 403, "idp-terraform-headless-versions": 404},
    )
    regions = [r for r, _, _ in release.publish_targets()]

    problems = release.terraform_module_problems("1.2.3")

    assert len(problems) == 2 * len(regions)
    assert sum(
        "standard Terraform module" in p and "returned 403" in p for p in problems
    ) == len(regions)
    assert sum(
        "headless Terraform module" in p and "returned 404" in p for p in problems
    ) == len(regions)


def test_the_artifact_verification_includes_the_module_check(monkeypatch, release):
    """``verify_artifacts`` is what the release flow calls; the check must be in it."""
    monkeypatch.setattr(release, "url_status", lambda url: 200)
    monkeypatch.setattr(release, "images_manifest_problems", lambda version: [])
    monkeypatch.setattr(
        release, "terraform_module_problems", lambda version: ["no headless module"]
    )

    def fetch(url):
        if url.endswith("idp-main-latest.json"):
            return '{"version": "1.2.3"}'
        return "Description: x (v1.2.3)\n"

    monkeypatch.setattr(release, "fetch", fetch)

    assert release.verify_artifacts("1.2.3") == ["no headless module"]


def test_the_dry_run_names_every_artifact_check(release, monkeypatch):
    """``make release DRY_RUN=1`` prints one line per check the verification
    makes, and the verification makes exactly the checks the dry run names."""
    called = []
    for _, name in release.ARTIFACT_CHECKS:
        assert callable(getattr(release, name)), name
        monkeypatch.setattr(
            release, name, lambda version, name=name: called.append(name) or []
        )
    assert release.verify_artifacts("9.9.9") == []
    assert called == [name for _, name in release.ARTIFACT_CHECKS]
    assert set(called) >= {
        "template_problems",
        "images_manifest_problems",
        "terraform_module_problems",
    }

    lines = release.dry_run_verify_lines()
    assert len(lines) == len(release.ARTIFACT_CHECKS)
    text = " ".join(lines)
    for needle in ("images.json", "Terraform module", "latest pointer"):
        assert needle in text, text

    source = (REPO_ROOT / "scripts" / "release.py").read_text()
    # The dry run prints those lines rather than a sentence of its own.
    assert "for line in dry_run_verify_lines():" in source
