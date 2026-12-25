"""Catalog translations: an extension's name and description in other languages."""

from __future__ import annotations

from pathlib import Path

import pytest

from idp_feature_sdk.manifest import ManifestError, load_manifest
from idp_feature_sdk.translations import TranslationsError, normalize_translations

REPO = Path(__file__).resolve().parents[3]


def _with(project: Path, text: str) -> Path:
    manifest = project / "feature.yaml"
    manifest.write_text(manifest.read_text() + "\n" + text, encoding="utf-8")
    return project


def test_a_manifest_without_translations_has_none(demo_feature_project: Path) -> None:
    assert load_manifest(demo_feature_project).translations == {}


def test_translations_are_parsed_and_normalised(demo_feature_project: Path) -> None:
    _with(
        demo_feature_project,
        "translations:\n"
        "  ko:\n"
        "    displayName: 데모\n"
        "  fr-CA:\n"
        "    displayName: Démo\n"
        "    description: |\n"
        "      Une démonstration.\n",
    )
    m = load_manifest(demo_feature_project)
    # Sorted by tag, and the block scalar's trailing newline stripped.
    assert list(m.translations) == ["fr-CA", "ko"]
    assert m.translations["fr-CA"] == {
        "displayName": "Démo",
        "description": "Une démonstration.",
    }
    assert m.translations["ko"] == {"displayName": "데모"}


@pytest.mark.parametrize(
    "text",
    [
        "translations:\n  en:\n    displayName: Demo\n",
        "translations:\n  en-GB:\n    displayName: Demo\n",
        "translations:\n  French:\n    displayName: Démo\n",
        "translations:\n  fr-CA:\n    title: Démo\n",
        "translations:\n  fr-CA: {}\n",
        "translations:\n  fr-CA: Démo\n",
        "translations:\n  fr-CA:\n    displayName: ''\n",
        f"translations:\n  fr-CA:\n    displayName: {'x' * 121}\n",
    ],
)
def test_the_schema_refuses_a_malformed_map(
    demo_feature_project: Path, text: str
) -> None:
    with pytest.raises(ManifestError, match="translations"):
        load_manifest(_with(demo_feature_project, text))


@pytest.mark.parametrize(
    ("raw", "match"),
    [
        (["fr-CA"], "must be a mapping"),
        ({"en": {"displayName": "x"}}, "is English"),
        ({"en-US": {"displayName": "x"}}, "is English"),
        ({"fr_CA": {"displayName": "x"}}, "not a language tag"),
        ({"fr-CA": "x"}, "must be a mapping"),
        ({"fr-CA": {"name": "x"}}, "not translatable"),
        ({"fr-CA": {"displayName": 3}}, "must be a string"),
        ({"fr-CA": {"description": "x" * 1501}}, "the limit is 1500"),
    ],
)
def test_the_normaliser_refuses_what_the_publisher_must_not_write(raw, match) -> None:
    """``idp-cli publish`` applies it to extensions-marketplace.yaml, which no JSON
    schema checks, so it holds the same rules as the manifest schema."""
    with pytest.raises(TranslationsError, match=match):
        normalize_translations(raw, where="test")


def test_empty_fields_and_empty_languages_are_dropped() -> None:
    assert normalize_translations(None, where="t") == {}
    assert normalize_translations(
        {
            "ko": {"displayName": "  ", "description": None},
            "fr-CA": {"description": " d "},
        },
        where="t",
    ) == {"fr-CA": {"description": "d"}}


def test_every_bundled_extension_loads_with_its_translations() -> None:
    """The text shipped with the bundled extensions passes the schema. A missing
    translation is not a failure (the UI shows the English), so this checks only
    that what is there loads."""
    loaded = {
        feature_yaml.parent.name: load_manifest(feature_yaml.parent).translations
        for feature_yaml in sorted((REPO / "feature-platform").glob("*/feature.yaml"))
    }
    assert loaded, "no bundled feature.yaml found"
    assert any("fr-CA" in t for t in loaded.values())


def test_a_normaliser_refusal_reaches_the_caller_as_a_manifest_error(
    demo_feature_project: Path, monkeypatch
) -> None:
    """The schema refuses every map the normaliser does today; if the two drift, the
    normaliser's refusal still reaches the author as a ManifestError."""
    from idp_feature_sdk import manifest as manifest_module

    def refuse(raw, *, where):
        raise TranslationsError(f"{where}: refused")

    monkeypatch.setattr(manifest_module, "normalize_translations", refuse)
    _with(demo_feature_project, "translations:\n  fr-CA:\n    displayName: Démo\n")
    with pytest.raises(ManifestError, match="feature.yaml: refused"):
        load_manifest(demo_feature_project)
