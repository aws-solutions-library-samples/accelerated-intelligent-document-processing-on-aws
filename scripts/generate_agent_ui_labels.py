# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Write the web UI labels the chat agents name, in every translated UI language.

The Quick Start agent and the Agent Chat orchestrator tell the user where things are
("Configuration > View/Edit Configuration", "Test Studio > Test Sets", the Test Set
Generator extension). Their prompts name those screens by their English labels. When
the web UI runs in French (Canada) or Korean, the user sees other labels, so the agent
is given, with each turn, the labels that user's screens show
(``idp_common.ui_language.language_instruction``).

Those labels are read from the same files the UI shows them from, never copied by hand:

- screen, menu and setting labels: the UI's message catalogs, ``src/ui/src/i18n/
  <locale>.json``, by message id, falling back to the English ``defaultMessage`` in
  ``en.json`` where a catalog has no translation (which is what the UI shows there);
- extension names: the ``translations`` map of each bundled extension's
  ``feature.yaml`` (``config_library/extensions-oss.yaml`` lists them) and of each
  entry in ``config_library/extensions-marketplace.yaml``, which is what the catalog
  the release publishes carries and the UI shows (catalog schema 1.2);
- the locales: ``KNOWN_LOCALES`` in ``src/ui/src/i18n/locales.ts`` that have a
  committed catalog, as ``ENABLED_LOCALES`` computes, without English, and with each
  locale's ``LOCALE_DISPLAY_NAMES`` entry.

The output is ``lib/idp_common_pkg/idp_common/ui_language/labels.json``, which ships in
``idp_common`` and so in every function image. Run with no argument to rewrite it, or
``--check`` to fail when it differs from what this script would write
(``scripts/tests/test_agent_ui_labels.py`` runs the check, so a catalog edit to one of
these labels fails there until this script is run again).

``LABEL_IDS`` is the only authored part: which messages the agents' prompts name.
``scripts/tests/test_agent_ui_labels.py`` checks that each one's English text appears
in a prompt, so an entry the prompts no longer use, or a renamed label, fails there.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
I18N = REPO / "src" / "ui" / "src" / "i18n"
LOCALES_TS = I18N / "locales.ts"
OSS_EXTENSIONS = REPO / "config_library" / "extensions-oss.yaml"
MARKETPLACE_EXTENSIONS = REPO / "config_library" / "extensions-marketplace.yaml"
OUTPUT = REPO / "lib" / "idp_common_pkg" / "idp_common" / "ui_language" / "labels.json"

#: The UI messages whose labels the agents' prompts name, in the order the language
#: block lists them. Each id is the message the UI renders at the place the prompt
#: points to: the side navigation entry, the page or table heading, the setting label.
LABEL_IDS = (
    "navigation.quickStart.button",
    "navigation.documents.upload",
    "navigation.configuration.section",
    "navigation.configuration.viewEdit",
    "configuration.profiles.header",
    "configuration.versionsTable.badgeActive",
    "configSchema.classification.sectionLabel",
    "configSchema.classification.documentShape.sectionLabel",
    "configSchema.extraction.sectionLabel",
    "configSchema.extraction.mode.title",
    "configSchema.summarization.sectionLabel",
    "navigation.assistants.section",
    "navigation.assistants.agentChat",
    "topNavigation.role.admin",
    "navigation.extensions.section",
    "navigation.testStudio.section",
    "navigation.testStudio.sets",
)

ENGLISH = "en"


def _ts_string_list(source: str, name: str) -> list[str]:
    match = re.search(rf"export const {name} = \[([^\]]*)\]", source)
    if not match:
        raise SystemExit(f"{LOCALES_TS}: could not find {name}")
    return re.findall(r"'([^']+)'", match.group(1))


def _ts_display_names(source: str) -> dict[str, str]:
    match = re.search(
        r"export const LOCALE_DISPLAY_NAMES[^=]*=\s*\{([^}]*)\}", source, re.S
    )
    if not match:
        raise SystemExit(f"{LOCALES_TS}: could not find LOCALE_DISPLAY_NAMES")
    names = {}
    for key, value in re.findall(
        r"""^\s*'?([A-Za-z-]+)'?\s*:\s*'([^']*)'""", match.group(1), re.M
    ):
        names[key] = value
    return names


def translated_locales() -> list[tuple[str, str]]:
    """``(tag, display name)`` for each enabled locale other than English."""
    source = LOCALES_TS.read_text(encoding="utf-8")
    known = _ts_string_list(source, "KNOWN_LOCALES")
    names = _ts_display_names(source)
    out = []
    for tag in known:
        if tag == ENGLISH or not (I18N / f"{tag}.json").is_file():
            continue
        if tag not in names:
            raise SystemExit(f"{LOCALES_TS}: LOCALE_DISPLAY_NAMES has no {tag!r}")
        out.append((tag, names[tag]))
    return out


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _extension_entries() -> list[dict]:
    """``{featureId, displayName, translations}`` of every catalog extension."""
    entries = []
    oss = yaml.safe_load(OSS_EXTENSIONS.read_text(encoding="utf-8")) or {}
    for item in oss.get("features") or []:
        manifest = yaml.safe_load(
            (REPO / item["path"] / "feature.yaml").read_text(encoding="utf-8")
        )
        entries.append(manifest)
    market = yaml.safe_load(MARKETPLACE_EXTENSIONS.read_text(encoding="utf-8")) or {}
    entries.extend(market.get("features") or [])
    out = []
    for entry in entries:
        if not entry.get("featureId") or not entry.get("displayName"):
            continue
        out.append(
            {
                "featureId": entry["featureId"],
                "displayName": str(entry["displayName"]).strip(),
                "translations": entry.get("translations") or {},
            }
        )
    out.sort(key=lambda e: e["featureId"])
    return out


def _translated_name(translations: dict, tag: str) -> str | None:
    """The name the UI shows for ``tag``, chosen as ``catalogTranslationFor`` in the
    UI chooses: the first entry, by exact tag, then the bare language, then another
    region of it (by tag), that carries a name or a description; then that entry's
    name, or ``None`` (the English name) when it carries only a description."""
    language = tag.split("-")[0].lower()

    def text(key, field: str) -> str | None:
        fields = translations.get(key)
        value = fields.get(field) if isinstance(fields, dict) else None
        return value.strip() if isinstance(value, str) and value.strip() else None

    usable = [
        key
        for key in translations
        if isinstance(key, str)
        and (text(key, "displayName") or text(key, "description"))
    ]
    chosen = (
        next((k for k in usable if k.lower() == tag.lower()), None)
        or next((k for k in usable if k.lower() == language), None)
        or next(
            (k for k in sorted(usable) if k.split("-")[0].lower() == language), None
        )
    )
    return text(chosen, "displayName") if chosen else None


def build() -> dict:
    english = _load_json(I18N / "en.json")
    extensions = _extension_entries()
    locales = {}
    for tag, display_name in translated_locales():
        catalog = _load_json(I18N / f"{tag}.json")
        labels = []
        for message_id in LABEL_IDS:
            if message_id not in english:
                raise SystemExit(f"en.json has no message {message_id!r}")
            source = english[message_id]["defaultMessage"]
            translated = (catalog.get(message_id) or {}).get("message") or source
            labels.append({"id": message_id, "en": source, "label": translated})
        names = [
            {
                "featureId": ext["featureId"],
                "en": ext["displayName"],
                "label": _translated_name(ext["translations"], tag)
                or ext["displayName"],
            }
            for ext in extensions
        ]
        locales[tag] = {
            "displayName": display_name,
            "labels": labels,
            "extensions": names,
        }
    return {
        "generatedBy": "scripts/generate_agent_ui_labels.py",
        "locales": locales,
    }


def render() -> str:
    return json.dumps(build(), ensure_ascii=False, indent=2) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check",
        action="store_true",
        help="fail when the committed file differs from what this script writes",
    )
    args = parser.parse_args(argv)
    text = render()
    if args.check:
        current = OUTPUT.read_text(encoding="utf-8") if OUTPUT.is_file() else ""
        if current != text:
            print(
                f"{OUTPUT.relative_to(REPO)} is out of date with the UI catalogs or "
                "the extension catalog: run python3 scripts/generate_agent_ui_labels.py",
                file=sys.stderr,
            )
            return 1
        return 0
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(text, encoding="utf-8")
    print(f"wrote {OUTPUT.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
