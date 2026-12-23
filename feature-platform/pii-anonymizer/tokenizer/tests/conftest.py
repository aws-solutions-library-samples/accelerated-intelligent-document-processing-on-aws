# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Fixtures for the tokenizer suite: Textract-shaped pages, no AWS."""

from __future__ import annotations

import os
import sys
from typing import Any, Dict, List, Optional, Sequence

import pytest

TOKENIZER_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if TOKENIZER_DIR not in sys.path:
    sys.path.insert(0, TOKENIZER_DIR)


@pytest.fixture(autouse=True)
def _aws_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "fakeSecretKeyForTestsOnlyEXAMPLE")
    for name in ("AWS_PROFILE", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(name, raising=False)


def make_page(
    lines: Sequence[str], handwriting: Optional[set] = None
) -> Dict[str, Any]:
    """The four artifacts the host OCR step writes for a page with ``lines``."""
    handwriting = handwriting or set()
    blocks: List[Dict[str, Any]] = [{"BlockType": "PAGE", "Id": "p"}]
    page_lines = []
    for li, text in enumerate(lines):
        words = text.split(" ")
        word_ids = []
        page_words = []
        for wi, word in enumerate(words):
            wid = f"w{li}_{wi}"
            word_ids.append(wid)
            box = {"Left": 0.05 * wi, "Top": 0.05 * li, "Width": 0.04, "Height": 0.02}
            blocks.append(
                {
                    "BlockType": "WORD",
                    "Id": wid,
                    "Text": word,
                    "Confidence": 99.0,
                    "Geometry": {"BoundingBox": box},
                }
            )
            page_words.append({"text": word, "confidence": 99.0, "geometry": box})
        line_block = {
            "BlockType": "LINE",
            "Id": f"l{li}",
            "Text": text,
            "Confidence": 98.25,
            "Relationships": [{"Type": "CHILD", "Ids": word_ids}],
        }
        if li in handwriting:
            line_block["TextType"] = "HANDWRITING"
        blocks.append(line_block)
        page_lines.append(
            {"id": f"l{li}", "text": text, "confidence": 98.25, "words": page_words}
        )
    table = ["| Text | Confidence |", "|:-----|:-----------|"]
    for li, text in enumerate(lines):
        suffix = " (HANDWRITING)" if li in handwriting else ""
        table.append(f"| {text}{suffix} | 98.2 |")
    return {
        "raw_text": {"Blocks": blocks},
        "text_confidence": {"text": "\n".join(table)},
        "page_data": {"schemaVersion": 1, "lines": page_lines, "signatures": []},
        "parsed_text": {"text": "\n\n".join(lines)},
    }


class FakeComprehend:
    """``detect_pii_entities`` returning fixed entities found by substring."""

    def __init__(self, entities: Sequence[tuple]) -> None:
        self.entities = entities
        self.calls: List[Dict[str, Any]] = []

    def detect_pii_entities(self, Text: str, LanguageCode: str) -> Dict[str, Any]:
        self.calls.append({"Text": Text, "LanguageCode": LanguageCode})
        found = []
        for value, entity_type in self.entities:
            start = 0
            while True:
                index = Text.find(value, start)
                if index < 0:
                    break
                found.append(
                    {
                        "Type": entity_type,
                        "BeginOffset": index,
                        "EndOffset": index + len(value),
                        "Score": 0.99,
                    }
                )
                start = index + len(value)
        return {"Entities": found}
