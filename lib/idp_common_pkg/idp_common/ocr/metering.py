# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The metering key a Textract page is recorded under, answerable without OCR.

``OcrService`` records every Textract page under
``OCR/textract/<api><features>``, and the pricing table prices it under
``textract/<api><features>``. Building that key here, from the features alone,
lets a caller that prices OCR before running it (a cost estimate) name the same
key the OCR step will record, so the two cannot drift.

This module imports only the standard library.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Optional, Union

__all__ = [
    "OCR_METERING_CONTEXT",
    "textract_api_name",
    "textract_feature_combo",
    "textract_metering_key",
]

OCR_METERING_CONTEXT = "OCR"

Features = Optional[Union[bool, Iterable[str]]]


def _feature_set(features: Features) -> frozenset[str]:
    """The features requested: those of a non-empty list, as ``OcrService`` reads
    ``enhanced_features``; anything else, a tuple or a string included, is none."""
    if isinstance(features, list) and features:
        return frozenset(features)
    return frozenset()


def textract_api_name(features: Features) -> str:
    """``analyze_document`` when any feature is requested, else ``detect_document_text``.

    ``features`` is ``OcrService.enhanced_features``: a list of Textract feature
    names. Any other value, including an empty list, a tuple, a string or
    ``False``, requests none, as it does in ``OcrService``.
    """
    return "analyze_document" if _feature_set(features) else "detect_document_text"


def textract_feature_combo(features: Features) -> str:
    """The pricing suffix for a set of Textract features.

    One of ``-Tables+Forms``, ``-Tables``, ``-Forms``, ``-Layout``,
    ``-Signatures``, or ``""``.

    Layout is included free with Forms or Tables, and Signatures is included free
    with Forms, Tables and Layout, so the suffix leaves a feature out when it is
    free in combination and it contributes nothing to metered cost. Per the Amazon
    Textract pricing page (https://aws.amazon.com/textract/pricing/): "Signatures
    feature is included free of cost with any combination of Forms, Tables, Queries,
    and Layout", and correspondingly for Layout with Forms/Tables/Queries. AWS emits
    no usage type at all for a feature that is free in combination, which is what
    our bills show (long stretches of ``SyncTablesPagesProcessed`` with no
    ``SyncLayoutPagesProcessed`` and no ``SyncSignaturesPagesProcessed`` despite
    both features being enabled).

    Signatures used ALONE is billed (~$0.0035/page), which is why the
    ``-Signatures`` key exists. Revisit alongside ``config_library/pricing.yaml``
    if Textract's usage types or footnotes change.
    """
    chosen = _feature_set(features)
    has_tables = "TABLES" in chosen
    has_forms = "FORMS" in chosen
    if has_tables and has_forms:
        return "-Tables+Forms"
    if has_tables:
        return "-Tables"
    if has_forms:
        return "-Forms"
    if "LAYOUT" in chosen:
        return "-Layout"
    if "SIGNATURES" in chosen:
        return "-Signatures"
    return ""


def textract_metering_key(
    features: Features, context: str = OCR_METERING_CONTEXT
) -> str:
    """The metering key ``OcrService`` records a Textract page under.

    ``<context>/textract/<api><features>``, for example
    ``OCR/textract/analyze_document-Layout``. Its unit is ``pages``.
    """
    return (
        f"{context}/textract/{textract_api_name(features)}"
        f"{textract_feature_combo(features)}"
    )
