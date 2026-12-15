# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The page image models and reviewers see in tokenize mode.

Two image modes:

* ``text_only`` (the default): the page image is replaced by a plain placeholder,
  so a prompt that still sends ``{DOCUMENT_IMAGE}`` sends only that placeholder and
  no model receives page pixels. Nothing refuses such a prompt; removing the
  placeholder from the prompts only saves the tokens it costs.
* ``masked``: the page image is blacked out over every tokenized word, every
  Textract ``SIGNATURE`` block and every ``LAYOUT_FIGURE`` block, placed with the
  OCR geometry. Anything the mask misses — a value no method detected, text in a
  figure Textract did not report — is visible to the model. The extension
  documentation says so.

The original page image is kept in the extension's restricted bucket, to which no
role but the tokenizer's is granted access; that copy is written by the hook, not
here.
"""

from __future__ import annotations

import io
from typing import Any, Dict, Iterable, List

from PIL import Image, ImageDraw

#: Padding added around each box, as a fraction of the page size.
BOX_PADDING = 0.004
MASK_BLOCK_TYPES = frozenset({"SIGNATURE", "LAYOUT_FIGURE"})


def mask_boxes_from_textract(raw_text: Dict[str, Any]) -> List[Dict[str, float]]:
    boxes = []
    for block in raw_text.get("Blocks") or []:
        if block.get("BlockType") in MASK_BLOCK_TYPES:
            box = (block.get("Geometry") or {}).get("BoundingBox")
            if box:
                boxes.append(
                    {k: float(box[k]) for k in ("Left", "Top", "Width", "Height")}
                )
    return boxes


def mask_image(image_bytes: bytes, boxes: Iterable[Dict[str, float]]) -> bytes:
    """``image_bytes`` with each normalised box filled black, re-encoded as JPEG."""
    with Image.open(io.BytesIO(image_bytes)) as source:
        image = source.convert("RGB")
    width, height = image.size
    draw = ImageDraw.Draw(image)
    for box in boxes:
        left = max(0.0, box["Left"] - BOX_PADDING) * width
        top = max(0.0, box["Top"] - BOX_PADDING) * height
        right = min(1.0, box["Left"] + box["Width"] + BOX_PADDING) * width
        bottom = min(1.0, box["Top"] + box["Height"] + BOX_PADDING) * height
        if right > left and bottom > top:
            draw.rectangle([left, top, right, bottom], fill=(0, 0, 0))
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=90)
    return out.getvalue()


def placeholder_image(image_bytes: bytes) -> bytes:
    """A plain light-grey JPEG the size of the original page, carrying no content."""
    with Image.open(io.BytesIO(image_bytes)) as source:
        size = source.size
    image = Image.new("RGB", size, (235, 235, 235))
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=60)
    return out.getvalue()
