# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""``scripts/feature_upgrade_neutraliser.py --template`` for an extension outside the checkout.

An out-of-tree extension (one in a repository of its own, published with
``idp-feature-cli publish --platform-checkout``) carries the same neutraliser block
as a bundled one. What differs, and is pinned here:

* the function's image source is the checkout's, named
  ``${IDP_PLATFORM_CHECKOUT}/src/lambda/upgrade_neutraliser`` and quoted, because a
  ``${...}`` value cannot stand unquoted in a YAML flow mapping;
* the released side comes from the extension's own repository
  (``--released-ref``) or is named (``--released-backer``), not from this
  checkout's tags, and the template's current custom-resource functions are always
  targets;
* the checkout ``--platform-checkout`` or ``IDP_PLATFORM_CHECKOUT`` names must be
  the script's own, so the block and the function it builds come from one release;
* a template of this checkout given with ``--template`` keeps the bundled block.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import feature_upgrade_neutraliser as fun  # noqa: E402
import image_inventory  # noqa: E402

SAMPLE = REPO_ROOT / "feature-platform" / "sample-feature" / "template.yaml"


@pytest.fixture
def template(tmp_path_factory) -> Path:
    """sample-feature's template, copied outside the checkout, with no block."""
    project = tmp_path_factory.mktemp("ext-repo") / "features" / "sample"
    project.mkdir(parents=True)
    path = project / "template.yaml"
    path.write_text(fun._without_block(SAMPLE.read_text(encoding="utf-8")))
    return path


def _resources(path: Path) -> dict:
    return image_inventory.load_text(path.read_text(encoding="utf-8"))["Resources"]


def _clear(monkeypatch) -> None:
    monkeypatch.delenv("IDP_PLATFORM_CHECKOUT", raising=False)


def test_the_out_of_tree_block_names_the_checkouts_source_and_the_templates_backers(
    template: Path, monkeypatch
) -> None:
    _clear(monkeypatch)
    assert fun.main(["--check", "--template", str(template)]) == 1
    assert fun.main(["--write", "--template", str(template)]) == 0
    assert fun.main(["--check", "--template", str(template)]) == 0

    resources = _resources(template)
    function = resources["UpgradeNeutraliserFunction"]
    assert function["Metadata"]["IdpImage"]["source"] == (
        "${IDP_PLATFORM_CHECKOUT}/src/lambda/upgrade_neutraliser"
    )
    assert "source: '${IDP_PLATFORM_CHECKOUT}/src/lambda/upgrade_neutraliser'" in (
        template.read_text()
    )
    targets = resources["UpgradeNeutraliser"]["Properties"]["Targets"]
    current = fun.current_backers(image_inventory.load_text(SAMPLE.read_text()))
    assert set(targets) == current and current


def test_the_released_side_is_named_or_read_from_the_extensions_own_repository(
    template: Path, monkeypatch
) -> None:
    _clear(monkeypatch)
    repo = template.parent.parent.parent
    old = template.read_text().replace("UiDeployerFunction", "OldUiDeployerFunction")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "init", "-q", "."], cwd=repo, check=True)
    current = template.read_text()
    template.write_text(old)
    subprocess.run([*git, "add", "-A"], cwd=repo, check=True)
    subprocess.run([*git, "commit", "-qm", "v1"], cwd=repo, check=True)
    subprocess.run([*git, "tag", "v1.0.0"], cwd=repo, check=True)
    template.write_text(current)

    assert (
        fun.main(
            [
                "--write",
                "--template",
                str(template),
                "--released-ref",
                "v1.0.0",
                "--released-backer",
                "GoneFunction",
            ]
        )
        == 0
    )
    targets = _resources(template)["UpgradeNeutraliser"]["Properties"]["Targets"]
    assert {"OldUiDeployerFunction", "GoneFunction"} <= set(targets)
    with pytest.raises(SystemExit, match="does not exist at v1.0.0"):
        fun.released_backers_at(template.parent / "absent.yaml", ["v1.0.0"])


def test_the_named_checkout_must_be_the_scripts_own(
    template: Path, tmp_path: Path, monkeypatch
) -> None:
    _clear(monkeypatch)
    assert (
        fun.main(
            [
                "--check",
                "--template",
                str(template),
                "--platform-checkout",
                str(REPO_ROOT),
            ]
        )
        == 1
    )
    other = tmp_path / "other-checkout"
    shutil.copytree(REPO_ROOT / fun.NEUTRALISER_SOURCE, other / fun.NEUTRALISER_SOURCE)
    with pytest.raises(SystemExit, match="this script is"):
        fun.main(
            ["--check", "--template", str(template), "--platform-checkout", str(other)]
        )
    monkeypatch.setenv("IDP_PLATFORM_CHECKOUT", str(other))
    with pytest.raises(SystemExit, match="IDP_PLATFORM_CHECKOUT names"):
        fun.main(["--check", "--template", str(template)])
    with pytest.raises(SystemExit, match="not a checkout"):
        fun.main(
            [
                "--check",
                "--template",
                str(template),
                "--platform-checkout",
                str(tmp_path),
            ]
        )


def test_a_template_of_this_checkout_keeps_the_bundled_block(monkeypatch) -> None:
    _clear(monkeypatch)
    assert fun.main(["--check", "--template", str(SAMPLE)]) == 0
    assert "source: src/lambda/upgrade_neutraliser," in SAMPLE.read_text()
    # Its released side is this checkout's tags; naming one is refused.
    assert (
        fun.main(["--check", "--template", str(SAMPLE), "--released-backer", "X"]) == 1
    )


def test_the_out_of_tree_options_need_a_template() -> None:
    for option in ("--released-ref", "--released-backer", "--platform-checkout"):
        with pytest.raises(SystemExit):
            fun.main(["--check", option, "x"])


def test_a_template_inside_the_checkout_in_another_layout_is_refused(
    monkeypatch, capsys
) -> None:
    """Inside the checkout is decided by containment, as the publish decides it: a
    template there that is not feature-platform/<name>/template.yaml is refused
    rather than given the out-of-tree block."""
    _clear(monkeypatch)
    legacy = (
        REPO_ROOT
        / "scratch"
        / f"neutraliser-probe-{os.getpid()}"
        / "subscription-features"
        / "feature-platform"
        / "my-ext"
    )
    legacy.mkdir(parents=True, exist_ok=True)
    try:
        template = legacy / "template.yaml"
        before = fun._without_block(SAMPLE.read_text(encoding="utf-8"))
        template.write_text(before)
        assert fun.main(["--write", "--template", str(template)]) == 1
        assert "is inside this checkout" in capsys.readouterr().err
        assert template.read_text() == before
    finally:
        shutil.rmtree(REPO_ROOT / "scratch" / f"neutraliser-probe-{os.getpid()}")
