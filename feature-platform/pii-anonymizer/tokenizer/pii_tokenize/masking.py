# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The page images models and reviewers see in tokenize mode.

Reviewers see the tokenized page image in both modes: each tokenized value whited
out with its token drawn in its place, and every Textract ``SIGNATURE`` and
``LAYOUT_FIGURE`` block blacked out, placed with the OCR geometry. The modes differ
in what models receive:

* ``text_only`` (the default): a plain placeholder at the page's image, so a prompt
  that still sends ``{DOCUMENT_IMAGE}`` sends only that placeholder and no model
  receives page pixels. The tokenized image is written beside it as the page's
  review image, which no pipeline step reads.
* ``masked``: the tokenized image is the page image, so models receive it too.

Anything the tokenized image does not cover (a value no method detected, text in a
figure Textract did not report, content OCR did not read) is visible: to models in
``masked`` mode, and to reviewers in both. The extension documentation says so.

The original page image is kept in the extension's restricted bucket, to which no
role but the tokenizer's is granted access; that copy is written by the hook, not
here.
"""

from __future__ import annotations

import io
from typing import Any, Dict, Iterable, List

from PIL import Image, ImageDraw, ImageFont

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


#: Smallest font, in pixels, a token is drawn at before it is left to overflow its box.
MIN_FONT_PX = 6


def _pixel_box(box: Dict[str, float], width: int, height: int) -> List[float]:
    return [
        max(0.0, box["Left"] - BOX_PADDING) * width,
        max(0.0, box["Top"] - BOX_PADDING) * height,
        min(1.0, box["Left"] + box["Width"] + BOX_PADDING) * width,
        min(1.0, box["Top"] + box["Height"] + BOX_PADDING) * height,
    ]


def _fitted_font(draw: Any, text: str, box_width: float, box_height: float) -> Any:
    """The largest default font, at most the box's height, that fits ``text`` across it."""
    size = max(MIN_FONT_PX, int(box_height * 0.8))
    while True:
        font = ImageFont.load_default(size=size)
        left, _top, right, _bottom = draw.textbbox((0, 0), text, font=font)
        if right - left <= box_width or size <= MIN_FONT_PX:
            return font
        size -= 1


def tokenized_image(
    image_bytes: bytes,
    regions: Iterable[Dict[str, Any]],
    black_boxes: Iterable[Dict[str, float]],
) -> bytes:
    """``image_bytes`` with each tokenized region whited out and its token drawn in it.

    A region is ``{"box": <normalised box>, "label": "[PII_NAME_0001]"}``, one per
    run of words a token replaced on a line, so the image says what the tokenized
    text and fields say. ``black_boxes`` (signatures, layout figures) have no token
    and are filled black. Re-encoded as JPEG.
    """
    with Image.open(io.BytesIO(image_bytes)) as source:
        image = source.convert("RGB")
    width, height = image.size
    draw = ImageDraw.Draw(image)
    for box in black_boxes:
        left, top, right, bottom = _pixel_box(box, width, height)
        if right > left and bottom > top:
            draw.rectangle([left, top, right, bottom], fill=(0, 0, 0))
    for region in regions:
        left, top, right, bottom = _pixel_box(region["box"], width, height)
        if right <= left or bottom <= top:
            continue
        draw.rectangle(
            [left, top, right, bottom], fill=(255, 255, 255), outline=(160, 160, 160)
        )
        label = str(region.get("label") or "")
        if not label:
            continue
        font = _fitted_font(draw, label, right - left, bottom - top)
        draw.text(
            ((left + right) / 2, (top + bottom) / 2),
            label,
            font=font,
            fill=(20, 20, 20),
            anchor="mm",
        )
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
