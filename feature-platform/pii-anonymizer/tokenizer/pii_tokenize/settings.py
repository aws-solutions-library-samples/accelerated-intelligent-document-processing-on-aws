# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The hook's settings, read from the ``args`` the configuration gives the hook.

The dispatcher passes a hook's ``args`` as ``argsMap`` (string keys, string values).
Every key has a default, so a hook entry with no args runs Comprehend plus the
built-in regex patterns, text only, with the default entity types.

=========================  ===================================================
``detection_methods``      Comma list of ``comprehend``, ``regex``, ``llm``.
                           Default ``comprehend,regex``.
``comprehend_entity_types``  Comma list, or ``default`` for every type except
                           ``DATE_TIME``.
``comprehend_min_score``   Float, default 0.5.
``language_code``          ``en`` (default) or ``es``.
``builtin_patterns``       Comma list of built-in pattern names, ``all``
                           (default) or ``none``.
``custom_patterns``        JSON list of ``{name, pattern, entityType}``.
``llm_model_id``           Model for the ``llm`` method.
``image_mode``             ``text_only`` (default) or ``masked``.
``detect_on_parsed_text``  ``true`` or ``false`` (default). Also run the detectors
                           on each page's ``result.json`` text (Textract's markdown,
                           where a table row stays together) and tokenize every value
                           found there. Catches names the one-line-per-block text
                           loses to table layout. Doubles the detector calls.
``detect_on_confidence_text``  ``true`` or ``false`` (default). Also run the detectors
                           on each page's ``textConfidence.json`` text (one table row
                           per Textract line) and tokenize every value found there.
                           Some names are only detected whole in that shape. Adds one
                           more detector call per page.
``match_misread_names``    ``true`` or ``false`` (default). Also tokenize a handwritten
                           word (Textract ``TextType`` HANDWRITING) that is one edit
                           (two for 9+ letters) from a name already detected on the
                           document, so an OCR misreading such as "Vacentine" for
                           "Valentine" is tokenized. Never applied to printed words.
=========================  ===================================================

Retention is not a hook setting: it is the stack parameter ``TokenizeRetentionDays``,
applied to the vault's TTL and to the restricted bucket's lifecycle alike, so the
vault, the original page images and the restored output cannot expire at different
times.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional

from .patterns import BUILTIN_PATTERNS, PatternError, validate_custom_pattern

METHODS = ("comprehend", "regex", "llm")
IMAGE_MODES = ("text_only", "masked")
LANGUAGES = ("en", "es")


class SettingsError(ValueError):
    """The hook's args are invalid; the hook fails rather than guessing."""


@dataclass
class Settings:
    methods: List[str] = field(default_factory=lambda: ["comprehend", "regex"])
    comprehend_entity_types: Optional[List[str]] = None
    comprehend_min_score: float = 0.5
    language_code: str = "en"
    builtin_patterns: Optional[List[str]] = None
    custom_patterns: List[Dict[str, Any]] = field(default_factory=list)
    llm_model_id: str = ""
    image_mode: str = "text_only"
    detect_on_parsed_text: bool = False
    detect_on_confidence_text: bool = False
    match_misread_names: bool = False


def _list(value: Optional[str]) -> List[str]:
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def parse_settings(args: Mapping[str, Any]) -> Settings:
    settings = Settings()
    if args.get("detection_methods"):
        methods = [m.lower() for m in _list(str(args["detection_methods"]))]
        unknown = [m for m in methods if m not in METHODS]
        if unknown or not methods:
            raise SettingsError(f"detection_methods must be from {METHODS}: {unknown}")
        settings.methods = methods
    types = str(args.get("comprehend_entity_types") or "default").strip()
    if types.lower() != "default":
        settings.comprehend_entity_types = [t.upper() for t in _list(types)]
    if args.get("comprehend_min_score"):
        try:
            settings.comprehend_min_score = float(args["comprehend_min_score"])
        except ValueError as exc:
            raise SettingsError("comprehend_min_score must be a number") from exc
        # A score is a probability. 50, read as a percentage, would drop every
        # Comprehend finding and let the document through untokenized.
        if not 0.0 <= settings.comprehend_min_score <= 1.0:
            raise SettingsError("comprehend_min_score must be between 0 and 1")
    language = str(args.get("language_code") or "en").lower()
    if language not in LANGUAGES:
        raise SettingsError(f"language_code must be one of {LANGUAGES}")
    settings.language_code = language
    builtin = str(args.get("builtin_patterns") or "all").strip().lower()
    if builtin == "none":
        settings.builtin_patterns = []
    elif builtin != "all":
        names = _list(builtin)
        unknown = [n for n in names if n not in BUILTIN_PATTERNS]
        if unknown:
            raise SettingsError(f"unknown builtin_patterns: {unknown}")
        settings.builtin_patterns = names
    if args.get("custom_patterns"):
        try:
            specs = json.loads(str(args["custom_patterns"]))
        except json.JSONDecodeError as exc:
            raise SettingsError("custom_patterns must be a JSON list") from exc
        if not isinstance(specs, list) or not all(isinstance(s, dict) for s in specs):
            raise SettingsError("custom_patterns must be a JSON list of objects")
        for spec in specs:
            try:
                validate_custom_pattern(spec)
            except PatternError as exc:
                raise SettingsError(str(exc)) from exc
        settings.custom_patterns = specs
    settings.llm_model_id = str(args.get("llm_model_id") or "")
    if "llm" in settings.methods and not settings.llm_model_id:
        raise SettingsError("the llm detection method needs llm_model_id")
    image_mode = str(args.get("image_mode") or "text_only").lower()
    if image_mode not in IMAGE_MODES:
        raise SettingsError(f"image_mode must be one of {IMAGE_MODES}")
    settings.image_mode = image_mode
    parsed = str(args.get("detect_on_parsed_text") or "false").strip().lower()
    if parsed not in ("true", "false"):
        raise SettingsError("detect_on_parsed_text must be true or false")
    settings.detect_on_parsed_text = parsed == "true"
    confidence = str(args.get("detect_on_confidence_text") or "false").strip().lower()
    if confidence not in ("true", "false"):
        raise SettingsError("detect_on_confidence_text must be true or false")
    settings.detect_on_confidence_text = confidence == "true"
    misread = str(args.get("match_misread_names") or "false").strip().lower()
    if misread not in ("true", "false"):
        raise SettingsError("match_misread_names must be true or false")
    settings.match_misread_names = misread == "true"
    if "regex" not in settings.methods:
        if settings.custom_patterns:
            # Dropping them silently would leave an identifier the admin asked to
            # protect untokenized.
            raise SettingsError(
                "custom_patterns are set but regex is not among detection_methods"
            )
        settings.builtin_patterns = []
    return settings
