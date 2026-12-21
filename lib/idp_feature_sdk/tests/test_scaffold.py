# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Tests for ``idp_feature_sdk.scaffold``.

The scaffold copies the live ``feature-template/`` directory from the repo
checkout, which we locate by walking up from cwd. The tests stage a fake
template in a temp directory and chdir into a sibling so the same lookup
finds it without depending on the real on-disk template (keeps tests fast
and self-contained).
"""

from __future__ import annotations

from pathlib import Path
from textwrap import dedent

import pytest

from idp_feature_sdk.scaffold import (
    ScaffoldError,
    ScaffoldOptions,
    _substitute_in_file,
    find_feature_template,
    scaffold_feature,
)


def _stage_fake_template(repo_root: Path) -> Path:
    """Create a minimal ``subscription-features/feature-platform/feature-template/`` layout.

    Mirrors the placeholder shape of the real scaffold (``my-feature``,
    ``My Feature``, ``0.1.0``) across the files :mod:`scaffold` substitutes
    into. Returns the template directory.
    """
    template = (
        repo_root / "subscription-features" / "feature-platform" / "feature-template"
    )
    template.mkdir(parents=True)

    (template / "feature.yaml").write_text(
        dedent("""
            featureId: my-feature
            displayName: My Feature
            version: 0.1.0
            template:
              path: template.yaml
            ui:
              bundlePath: feature-ui/dist/ui-bundle.js
        """).strip(),
        encoding="utf-8",
    )
    (template / "template.yaml").write_text(
        "Default: my-feature\nDisplayName: My Feature\n", encoding="utf-8"
    )
    (template / "README.md").write_text(
        "# My Feature\nfeatureId: my-feature, version 0.1.0.\n", encoding="utf-8"
    )

    api = template / "feature-api"
    api.mkdir()
    (api / "handler.py").write_text(
        '"""Hello from my-feature API."""\n', encoding="utf-8"
    )

    ui_src = template / "feature-ui" / "src"
    ui_src.mkdir(parents=True)
    (template / "feature-ui" / "package.json").write_text(
        '{"name": "my-feature-ui", "version": "0.1.0"}\n', encoding="utf-8"
    )
    (ui_src / "App.tsx").write_text("// My Feature root component\n", encoding="utf-8")
    (ui_src / "entry.tsx").write_text(
        dedent("""
            window.IdpFeatures.register('my-feature', {
              Component: App,
              version: '0.1.0',
              displayName: 'My Feature',
            });
        """).strip(),
        encoding="utf-8",
    )

    # Things scaffold_feature must NOT copy (to avoid leaking dev artifacts).
    (template / "feature-ui" / "node_modules").mkdir()
    (template / "feature-ui" / "node_modules" / ".bin").mkdir()
    (template / "feature-ui" / "dist").mkdir()
    (template / "feature-ui" / "dist" / "ui-bundle.js").write_text(
        "ignored\n", encoding="utf-8"
    )
    (api / "__pycache__").mkdir()
    (api / "__pycache__" / "handler.cpython-311.pyc").write_text(
        "junk\n", encoding="utf-8"
    )

    return template


@pytest.fixture
def fake_repo(tmp_path: Path, monkeypatch) -> Path:
    """Stage a fake repo with feature-template/ and chdir into it.

    Returns the repo root so tests can assert on absolute paths created
    underneath.
    """
    repo = tmp_path / "fake-idp-repo"
    repo.mkdir()
    _stage_fake_template(repo)
    monkeypatch.chdir(repo)
    return repo


def test_substitute_in_file_replaces_all_three_placeholders(tmp_path: Path) -> None:
    """The internal substitution helper handles all 3 placeholders together."""
    target = tmp_path / "f.txt"
    target.write_text(
        "id=my-feature name='My Feature' v=0.1.0 (my-feature again)\n",
        encoding="utf-8",
    )
    _substitute_in_file(
        target,
        feature_id="docs-by-status",
        display_name="Docs By Status",
        version="2.0.0",
    )
    assert target.read_text(encoding="utf-8") == (
        "id=docs-by-status name='Docs By Status' v=2.0.0 (docs-by-status again)\n"
    )


def test_find_feature_template_walks_up_from_cwd(fake_repo: Path) -> None:
    """``find_feature_template`` discovers the scaffold from a sibling cwd."""
    nested = fake_repo / "some" / "subdir"
    nested.mkdir(parents=True)
    import os

    os.chdir(nested)
    expected = (
        fake_repo / "subscription-features" / "feature-platform" / "feature-template"
    ).resolve()
    assert find_feature_template() == expected


def test_find_feature_template_returns_none_when_missing(
    tmp_path: Path, monkeypatch
) -> None:
    """Returns None outside any IDP checkout so the CLI can show a friendly error."""
    monkeypatch.chdir(tmp_path)
    assert find_feature_template() is None


def test_scaffold_creates_project_with_substituted_placeholders(
    fake_repo: Path,
) -> None:
    """End-to-end: scaffold copies + substitutes + skips dev artifacts."""
    target = fake_repo / "my-new-feature"
    result = scaffold_feature(
        ScaffoldOptions(
            project_dir=target,
            feature_id="docs-by-status",
            display_name="Docs By Status",
            version="2.0.0",
        )
    )

    assert result == target.resolve()
    assert target.is_dir()

    # All known placeholders gone from substituted files.
    manifest = (target / "feature.yaml").read_text(encoding="utf-8")
    assert "my-feature" not in manifest
    assert "My Feature" not in manifest
    assert "0.1.0" not in manifest
    assert "featureId: docs-by-status" in manifest
    assert "displayName: Docs By Status" in manifest
    assert "version: 2.0.0" in manifest

    entry = (target / "feature-ui" / "src" / "entry.tsx").read_text(encoding="utf-8")
    assert "register('docs-by-status'" in entry
    assert "version: '2.0.0'" in entry
    assert "displayName: 'Docs By Status'" in entry

    pkg = (target / "feature-ui" / "package.json").read_text(encoding="utf-8")
    assert '"version": "2.0.0"' in pkg
    assert '"name": "docs-by-status-ui"' in pkg

    # Dev artifacts must NOT have been copied.
    assert not (target / "feature-ui" / "node_modules").exists()
    assert not (target / "feature-ui" / "dist").exists()
    assert not (target / "feature-api" / "__pycache__").exists()


_IMAGE_FUNCTION = (
    "Resources:\n  FeatureApiFunction:\n    Metadata:\n      IdpImage: "
    "{{source: {prefix}feature-api, recipe: python}}\n"
)


@pytest.mark.parametrize("inside", [True, False], ids=["inside-checkout", "outside"])
def test_scaffold_points_the_image_sources_at_the_new_project(
    fake_repo: Path, tmp_path: Path, inside: bool
) -> None:
    """An image source is repository-relative; a copy that kept the scaffold's would
    build the scaffold's code instead of the project's."""
    # The fixture stages the legacy subscription-features/ layout; the template's
    # sources name the open-source path either way, as the real scaffold's do.
    template = (
        fake_repo
        / "subscription-features/feature-platform/feature-template/template.yaml"
    )
    template.write_text(
        _IMAGE_FUNCTION.format(prefix="feature-platform/feature-template/"),
        encoding="utf-8",
    )
    target = (
        fake_repo / "features" / "docs-by-status"
        if inside
        else tmp_path / "elsewhere" / "docs-by-status"
    )
    scaffold_feature(
        ScaffoldOptions(
            project_dir=target, feature_id="docs-by-status", display_name="D"
        )
    )

    text = (target / "template.yaml").read_text(encoding="utf-8")
    expected = "features/docs-by-status/feature-api" if inside else "feature-api"
    assert f"{{source: {expected}, recipe: python}}" in text
    assert "feature-template" not in text


def test_scaffold_points_the_image_bootstrap_at_the_new_template(
    fake_repo: Path,
) -> None:
    """ImageBootstrap copies the images whose `stacks` name its Stacks entry; a copy
    that kept the scaffold's path would copy none of the project's images, and every
    function would then fail to create."""
    template = (
        fake_repo
        / "subscription-features/feature-platform/feature-template/template.yaml"
    )
    template.write_text(
        _IMAGE_FUNCTION.format(prefix="feature-platform/feature-template/")
        + "  ImageBootstrap:\n    Properties:\n      Stacks:\n"
        "        - feature-platform/feature-template/template.yaml\n",
        encoding="utf-8",
    )
    target = fake_repo / "features" / "docs-by-status"
    scaffold_feature(
        ScaffoldOptions(
            project_dir=target, feature_id="docs-by-status", display_name="D"
        )
    )

    text = (target / "template.yaml").read_text(encoding="utf-8")
    assert "        - features/docs-by-status/template.yaml\n" in text
    assert "feature-template" not in text


def test_the_checkout_root_is_found_in_either_layout(tmp_path: Path) -> None:
    from idp_feature_sdk.scaffold import _checkout_root

    assert (
        _checkout_root(tmp_path / "feature-platform" / "feature-template") == tmp_path
    )
    legacy = (
        tmp_path / "subscription-features" / "feature-platform" / "feature-template"
    )
    assert _checkout_root(legacy) == tmp_path
    assert _checkout_root(tmp_path / "loose" / "feature-template") == tmp_path / "loose"


def test_a_scaffold_without_a_template_is_left_alone(tmp_path: Path) -> None:
    from idp_feature_sdk.scaffold import _retarget_image_sources

    _retarget_image_sources(tmp_path / "template.yaml", tmp_path, tmp_path / "p")
    assert not (tmp_path / "template.yaml").exists()


def test_the_real_scaffold_names_its_own_image_sources() -> None:
    """The retargeting above has something to retarget in the real scaffold."""
    real = Path(__file__).resolve().parents[3] / "feature-platform" / "feature-template"
    text = (real / "template.yaml").read_text(encoding="utf-8")
    assert "IdpImage: {source: feature-platform/feature-template/feature-api," in text
    assert "IdpImage: {source: feature-platform/feature-template/ui-deployer," in text
    assert "        - feature-platform/feature-template/template.yaml\n" in text


def test_scaffold_default_version_is_010(fake_repo: Path) -> None:
    """Omitting --version keeps the template's 0.1.0 default."""
    target = fake_repo / "default-version-feature"
    scaffold_feature(
        ScaffoldOptions(
            project_dir=target,
            feature_id="my-feature-2",
            display_name="My Feature 2",
        )
    )
    manifest = (target / "feature.yaml").read_text(encoding="utf-8")
    assert "version: 0.1.0" in manifest


def test_scaffold_refuses_to_overwrite_existing_directory(fake_repo: Path) -> None:
    """Scaffolding into an existing directory raises ScaffoldError."""
    target = fake_repo / "existing"
    target.mkdir()
    with pytest.raises(ScaffoldError, match="already exists"):
        scaffold_feature(
            ScaffoldOptions(
                project_dir=target,
                feature_id="x",
                display_name="X",
            )
        )


def test_scaffold_raises_when_template_missing(tmp_path: Path, monkeypatch) -> None:
    """Scaffolding without a checkout (no feature-template/ found) is rejected."""
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ScaffoldError, match="feature-template/ not found"):
        scaffold_feature(
            ScaffoldOptions(
                project_dir=tmp_path / "nope",
                feature_id="x",
                display_name="X",
            )
        )


# --------------------------------------------------------------------------- #
# A project scaffolded outside the checkout (published with --platform-checkout)
# --------------------------------------------------------------------------- #

_CHECKOUT_FUNCTION = (
    "  UpgradeNeutraliserFunction:\n    Metadata:\n      IdpImage: "
    "{source: src/lambda/upgrade_neutraliser, recipe: python}\n"
)


@pytest.mark.parametrize("inside", [True, False], ids=["inside-checkout", "outside"])
def test_scaffold_names_the_checkouts_own_code_through_the_placeholder_outside_it(
    fake_repo: Path, tmp_path: Path, inside: bool
) -> None:
    """The neutraliser's source is the checkout's; from outside the checkout it can be
    named only through ``${IDP_PLATFORM_CHECKOUT}``, quoted so the flow mapping
    still parses, and its first-party requirement likewise."""
    template_dir = fake_repo / "subscription-features/feature-platform/feature-template"
    (template_dir / "template.yaml").write_text(
        _IMAGE_FUNCTION.format(prefix="feature-platform/feature-template/")
        + _CHECKOUT_FUNCTION,
        encoding="utf-8",
    )
    (template_dir / "ui-deployer").mkdir()
    (template_dir / "ui-deployer" / "requirements.txt").write_text(
        "# the contract\n../../../lib/idp_common_pkg[cfn]\nboto3\n", encoding="utf-8"
    )
    target = (
        fake_repo / "features" / "docs-by-status"
        if inside
        else tmp_path / "elsewhere" / "docs-by-status"
    )
    scaffold_feature(
        ScaffoldOptions(
            project_dir=target, feature_id="docs-by-status", display_name="D"
        )
    )

    import yaml

    text = (target / "template.yaml").read_text(encoding="utf-8")
    sources = {
        name: body["Metadata"]["IdpImage"]["source"]
        for name, body in yaml.safe_load(text)["Resources"].items()
    }
    requirements = (target / "ui-deployer" / "requirements.txt").read_text()
    if inside:
        assert sources["UpgradeNeutraliserFunction"] == "src/lambda/upgrade_neutraliser"
        assert "../../../lib/idp_common_pkg[cfn]" in requirements
    else:
        assert sources["UpgradeNeutraliserFunction"] == (
            "${IDP_PLATFORM_CHECKOUT}/src/lambda/upgrade_neutraliser"
        )
        assert requirements == (
            "# the contract\n${IDP_PLATFORM_CHECKOUT}/lib/idp_common_pkg[cfn]\nboto3\n"
        )


def test_the_real_scaffold_outside_the_checkout_plans_with_platform_checkout(
    tmp_path_factory, monkeypatch
) -> None:
    """End to end on the real scaffold: scaffolded outside the checkout, its images
    plan against the named checkout with project-relative paths."""
    repo = Path(__file__).resolve().parents[3]
    monkeypatch.chdir(repo)
    monkeypatch.setenv("IDP_ALLOW_FOREIGN_FIRST_PARTY", "1")
    monkeypatch.setenv("BUILDKIT_IMAGE", "placeholder")
    target = tmp_path_factory.mktemp("ext-repo") / "features" / "docs-by-status"
    scaffold_feature(
        ScaffoldOptions(
            project_dir=target, feature_id="docs-by-status", display_name="D"
        )
    )

    from idp_sdk import IDPClient

    images = IDPClient(region="us-west-2").publish.extension_images(
        str(target),
        str(target / "template.yaml"),
        platform_checkout=str(repo),
        remote_arm64_builder="never",
    )
    assert images.template == "template.yaml"
    assert {s.key: s.source for s in images.specs} == {
        "docs-by-status/feature-api": "feature-api",
        "docs-by-status/ui-deployer": "ui-deployer",
        "docs-by-status/upgrade-neutraliser": (
            "${IDP_PLATFORM_CHECKOUT}/src/lambda/upgrade_neutraliser"
        ),
    }


def test_requirements_under_node_modules_are_left_alone(tmp_path: Path) -> None:
    """A bundler's own vendored files are not the project's requirements."""
    from idp_feature_sdk.scaffold import _retarget_first_party_requirements

    vendored = tmp_path / "feature-ui" / "node_modules" / "pkg" / "requirements.txt"
    vendored.parent.mkdir(parents=True)
    vendored.write_text("../../../lib/idp_common_pkg\n", encoding="utf-8")
    own = tmp_path / "ui-deployer" / "requirements.txt"
    own.parent.mkdir()
    own.write_text("../../../lib/idp_common_pkg[cfn]\n", encoding="utf-8")

    _retarget_first_party_requirements(tmp_path)

    assert vendored.read_text() == "../../../lib/idp_common_pkg\n"
    assert own.read_text() == "${IDP_PLATFORM_CHECKOUT}/lib/idp_common_pkg[cfn]\n"


def test_only_the_neutralisers_source_is_named_through_the_checkout(
    fake_repo: Path, tmp_path: Path
) -> None:
    """A project directory of the scaffold's that happens to be called src/ is the
    project's own code, not the checkout's."""
    template_dir = fake_repo / "subscription-features/feature-platform/feature-template"
    (template_dir / "template.yaml").write_text(
        _IMAGE_FUNCTION.format(prefix="feature-platform/feature-template/src/")
        + _CHECKOUT_FUNCTION,
        encoding="utf-8",
    )
    target = tmp_path / "elsewhere" / "docs-by-status"
    scaffold_feature(
        ScaffoldOptions(
            project_dir=target, feature_id="docs-by-status", display_name="D"
        )
    )
    text = (target / "template.yaml").read_text(encoding="utf-8")
    assert "{source: src/feature-api, recipe: python}" in text
    assert "source: '${IDP_PLATFORM_CHECKOUT}/src/lambda/upgrade_neutraliser'" in text
