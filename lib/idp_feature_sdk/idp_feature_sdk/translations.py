# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Per-language catalog text: an extension's name and description in other languages.

The host's web UI lists an extension under its catalog entry's ``displayName`` and
``description`` in the extension catalog and the side navigation, before the extension
is installed, so the extension's own UI bundle cannot supply that text in the user's
language. The catalog entry therefore carries it, as an optional ``translations`` map
keyed by language tag::

    translations:
      fr-CA:
        displayName: "Générateur de jeux de tests"
        description: "Générez des jeux de tests ..."
      ko:
        displayName: "..."

``displayName`` and ``description`` at the top level stay the English text, and are
what a language without an entry, or an entry without that field, shows. An extension
author writes the map in ``feature.yaml`` (an open-source extension) or on the entry in
``extensions-marketplace.yaml``; ``idp-cli publish`` copies it, normalised by
:func:`normalize_translations`, into ``catalog.json`` (catalog schema 1.2), and the
host's ``listCatalogFeatures`` returns it as ``translations``. A host older than
catalog schema 1.2 ignores the map and shows the English.

English is the top-level text, so a tag for English (``en``, ``en-*``) is refused
rather than silently shadowing it.
"""

from __future__ import annotations

import re
from typing import Any, Dict

#: A language tag as the host's UI names its languages: a language subtag, then
#: optional region or script subtags (``fr-CA``, ``ko``, ``pt-BR``, ``zh-Hant``).
LOCALE_PATTERN = re.compile(r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$")

#: The fields a translation may carry, with their limits in
#: ``feature-manifest.schema.json``: the English name's, and half as much again as
#: the English description's 1000 characters, since a translation runs longer.
TRANSLATABLE_FIELDS: Dict[str, int] = {"displayName": 120, "description": 1500}


class TranslationsError(ValueError):
    """A ``translations`` map that cannot be published, naming what is wrong."""


def _is_english(tag: str) -> bool:
    return tag == "en" or tag.startswith("en-")


def normalize_translations(raw: Any, *, where: str) -> Dict[str, Dict[str, str]]:
    """The ``translations`` map as ``catalog.json`` carries it.

    ``raw`` is the value from ``feature.yaml`` or ``extensions-marketplace.yaml``;
    ``None`` or an empty map gives ``{}``. Each value is stripped of surrounding
    whitespace (a YAML block scalar ends in a newline), and an empty one is dropped,
    so the UI falls back to the English for that field. Raises
    :class:`TranslationsError` naming ``where`` and the offending key for anything
    else: a non-mapping, a tag that is not a language tag or is English, a field
    other than ``displayName`` and ``description``, a value that is not a string, or
    one over its length limit.
    """
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise TranslationsError(
            f"{where}: translations must be a mapping of language tag to "
            f"{{displayName, description}}, got {type(raw).__name__}"
        )
    out: Dict[str, Dict[str, str]] = {}
    for tag, fields in raw.items():
        if not isinstance(tag, str) or not LOCALE_PATTERN.match(tag):
            raise TranslationsError(
                f"{where}: translations key {tag!r} is not a language tag such as "
                "fr-CA or ko"
            )
        if _is_english(tag):
            raise TranslationsError(
                f"{where}: translations key {tag!r} is English; the English text is "
                "the top-level displayName and description"
            )
        if not isinstance(fields, dict):
            raise TranslationsError(
                f"{where}: translations.{tag} must be a mapping with displayName "
                f"and/or description, got {type(fields).__name__}"
            )
        entry: Dict[str, str] = {}
        for name, value in fields.items():
            if name not in TRANSLATABLE_FIELDS:
                raise TranslationsError(
                    f"{where}: translations.{tag}.{name} is not translatable; only "
                    f"{', '.join(TRANSLATABLE_FIELDS)} are"
                )
            if value is None:
                continue
            if not isinstance(value, str):
                raise TranslationsError(
                    f"{where}: translations.{tag}.{name} must be a string, got "
                    f"{type(value).__name__}"
                )
            text = value.strip()
            limit = TRANSLATABLE_FIELDS[name]
            if len(text) > limit:
                raise TranslationsError(
                    f"{where}: translations.{tag}.{name} is {len(text)} characters; "
                    f"the limit is {limit}"
                )
            if text:
                entry[name] = text
        if entry:
            out[tag] = entry
    return dict(sorted(out.items()))
