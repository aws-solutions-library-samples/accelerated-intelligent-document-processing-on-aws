# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A page image beyond the aspect ratio limit is padded to it, not sent as is (#2435).

Amazon Nova rejects an image whose long side is more than 20 times its short side
with a non-retryable ValidationException, and every resize in ``idp_common.image``
preserves the ratio, so before this the page failed on every attempt. The fit now
pads the short side with white until the ratio is inside the limit, ahead of the
byte and pixel fits, and keeps it inside the limit through them.

The limit is the one constant ``BEDROCK_IMAGE_MAX_ASPECT_RATIO``; every expected
value below is derived from it rather than restated, so the tests hold if the
figure changes.
"""

from __future__ import annotations

import io
import logging
import random

import pytest
from PIL import Image

from idp_common.image import (
    BEDROCK_IMAGE_MAX_ASPECT_RATIO,
    BEDROCK_IMAGE_MAX_DIMENSION,
    BEDROCK_MANY_IMAGE_MAX_DIMENSION,
    ImageFit,
    aspect_ratio,
    fit_image_to_bedrock_limit,
    fit_images_in_request,
    prepare_bedrock_image_attachment,
)

pytestmark = pytest.mark.unit

LIMIT = BEDROCK_IMAGE_MAX_ASPECT_RATIO


def _encode(img: Image.Image, fmt: str = "PNG") -> bytes:
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def _noise(rng: random.Random, count: int) -> bytes:
    """``bytes(rng.getrandbits(8) for _ in range(count))``, computed faster.

    Each ``getrandbits(8)`` draws one 32-bit word and keeps its top byte, and
    ``randbytes`` writes the same words least-significant byte first, so every
    fourth byte of it is the same sequence. The pixels must be the same: a
    strip's encoded size decides how far a byte-bound fit scales it, which is
    what several cases here are placed against. The strips run to tens of
    millions of bytes, and drawing them one byte at a time was most of this
    file's cost. Drawn in slices so the four-times copy stays small.
    """
    chunk = 1 << 20
    parts = []
    for start in range(0, count, chunk):
        parts.append(rng.randbytes(4 * min(chunk, count - start))[3::4])
    return b"".join(parts)


def _strip(width: int, height: int, mode: str = "RGB", fmt: str = "PNG") -> bytes:
    """A page with content: deterministic noise, so a pixel that moved is visible."""
    rng = random.Random(width * 31 + height)
    bands = len(Image.new(mode, (1, 1)).getbands())
    raw = _noise(rng, width * height * bands)
    img = Image.frombytes(mode, (width, height), raw)
    return _encode(img, fmt)


def test_the_noise_is_the_sequence_drawn_a_byte_at_a_time() -> None:
    """The premise of ``_noise``, across a slice boundary and on a ragged end."""
    count = (1 << 20) + 7
    rng = random.Random(3)
    expected = bytes(rng.getrandbits(8) for _ in range(count))
    assert _noise(random.Random(3), count) == expected


def _size(data: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(data)) as img:
        return img.size


def _ratio(data: bytes) -> float:
    return aspect_ratio(*_size(data))


# ----------------------------------------------------------------- the defect


def test_the_limit_is_finite_and_above_an_ordinary_page() -> None:
    """Guards the constant the rest derive from: a None or 0 here would make every
    test below pass vacuously, and a limit near 1.3:1 would pad every page."""
    assert 2.0 < LIMIT < 1000.0


def test_a_tall_page_is_padded_inside_the_limit() -> None:
    width, height = 100, int(100 * LIMIT * 1.2)  # 20% over the limit
    data = _strip(width, height)
    assert _ratio(data) > LIMIT

    fitted, fit = fit_image_to_bedrock_limit(data)

    assert _ratio(fitted) <= LIMIT
    new_w, new_h = _size(fitted)
    assert new_h == height, "the long side is left exactly as it was"
    assert new_w > width, "the short side is the one extended"
    assert isinstance(fit, ImageFit)
    assert fit.passes == 0, "nothing needed resizing"
    assert "aspect ratio" in fit.reason and "padded" in fit.reason
    assert (fit.original_width, fit.original_height) == (width, height)
    assert (fit.final_width, fit.final_height) == (new_w, new_h)


def test_a_wide_page_is_padded_at_the_bottom() -> None:
    width, height = int(100 * LIMIT * 1.2), 100
    fitted, fit = fit_image_to_bedrock_limit(_strip(width, height))
    new_w, new_h = _size(fitted)
    assert new_w == width and new_h > height
    assert aspect_ratio(new_w, new_h) <= LIMIT
    assert fit is not None


def test_padding_keeps_every_original_pixel_in_place_and_fills_white() -> None:
    width, height = 200, int(200 * LIMIT * 1.5)
    data = _strip(width, height)
    fitted, _ = fit_image_to_bedrock_limit(data)

    with (
        Image.open(io.BytesIO(data)) as before,
        Image.open(io.BytesIO(fitted)) as after,
    ):
        after = after.convert("RGB")
        assert (
            after.crop((0, 0, width, height)).tobytes()
            == before.convert("RGB").tobytes()
        ), "lossless padding must not move or alter the page's pixels"
        margin = after.crop((width, 0, after.size[0], height))
        assert margin.getextrema() == ((255, 255), (255, 255), (255, 255))


@pytest.mark.parametrize("ratio", [LIMIT, LIMIT * 0.975, LIMIT * 0.95])
def test_a_page_within_the_limit_that_needs_no_fit_is_untouched(ratio) -> None:
    """A page Nova accepts, and that needs no downscale, is sent byte-identical."""
    width = 200
    data = _strip(width, int(width * ratio))
    assert _ratio(data) <= LIMIT
    fitted, fit = fit_image_to_bedrock_limit(data)
    assert fitted is data and fit is None


@pytest.mark.parametrize(
    "size", [(161, 3220), (322, 6440), (371, 7420), (200, 3990), (210, 4001)]
)
def test_a_page_at_or_just_under_the_limit_survives_a_downscale(size) -> None:
    """A page at exactly 20:1 (or a hair under) is legal as it stands, but a
    downscale truncates its short side and pushes it over: 161x3220 capped at
    2,000 px used to come out 99x1999, 20.19:1. Such pages are padded to the
    margin too, so the downscale cannot take them over."""
    assert LIMIT * 0.95 < aspect_ratio(*size) <= LIMIT
    fitted, _ = fit_image_to_bedrock_limit(
        _strip(*size), max_dimension=BEDROCK_MANY_IMAGE_MAX_DIMENSION
    )
    w, h = _size(fitted)
    assert max(w, h) <= BEDROCK_MANY_IMAGE_MAX_DIMENSION
    assert aspect_ratio(w, h) <= LIMIT * 0.95, (w, h)


@pytest.mark.parametrize(
    "size,max_dimension",
    [
        ((1000, 30000), BEDROCK_IMAGE_MAX_DIMENSION),  # padded, then byte-bound
        ((474, 9000), BEDROCK_IMAGE_MAX_DIMENSION),  # 18.99:1, not padded first
        ((480, 9100), BEDROCK_IMAGE_MAX_DIMENSION),
        ((600, 11390), BEDROCK_IMAGE_MAX_DIMENSION),
        ((161, 3220), BEDROCK_MANY_IMAGE_MAX_DIMENSION),
    ],
)
def test_fitting_a_fitted_image_again_is_a_no_op(size, max_dimension) -> None:
    """Extraction and assessment fit a page when it is loaded and again when it
    is attached, and the second fit must change nothing: otherwise the bytes sent
    differ from what metadata.image_downscale records, with a second, unlabelled
    warning. Noise strips are byte-bound after the dimension cap, so the
    downscale's rounding of the short side is what this exercises."""
    first, fit = fit_image_to_bedrock_limit(_strip(*size), max_dimension=max_dimension)
    assert fit is not None
    assert aspect_ratio(*_size(first)) <= LIMIT * 0.95
    second, refit = fit_image_to_bedrock_limit(first, max_dimension=max_dimension)
    assert refit is None and second is first


def test_a_top_up_after_the_downscale_is_recorded_and_logged(caplog) -> None:
    """A page just inside the limit that its downscale takes past the margin is
    padded in the fit loop, and that is as visible as the padding up front."""
    with caplog.at_level(logging.WARNING, logger="idp_common.image"):
        _, fit = fit_image_to_bedrock_limit(_strip(474, 9000), image_label="page 4")
    assert fit is not None
    assert "after the downscale" in fit.reason and "padded to" in fit.reason
    assert any(
        "page 4" in r.getMessage() and "came out of its downscale" in r.getMessage()
        for r in caplog.records
    )


def test_the_reason_says_which_limits_were_measured_after_padding() -> None:
    """When padding is followed by a byte-driven downscale, the byte figure in the
    reason is the padded image's, and the reason says so."""
    _, fit = fit_image_to_bedrock_limit(_strip(1000, 30000))
    assert fit is not None
    assert "padded" in fit.reason and "after padding, encoded size" in fit.reason


def test_the_downscale_before_padding_resamples_rather_than_drops_rows() -> None:
    """The strip is downscaled to the cap before it is padded, and that is where
    the page's pixels come from, so it must use LANCZOS: NEAREST keeps one row in
    every few and turns a page of thin rules into solid black and white bands."""
    width, height = 400, 60000
    img = Image.new("L", (width, height), 255)
    for y in range(0, height, 8):
        img.paste(0, (0, y, width, y + 1))
    fitted, _ = fit_image_to_bedrock_limit(_encode(img))
    with Image.open(io.BytesIO(fitted)) as out:
        grey = out.convert("L")
        rows = [grey.getpixel((width // 20, y)) for y in range(grey.size[1])]
    assert all(isinstance(v, int) for v in rows)
    # Each output row averages ~7.5 input rows, one of them ink: mid-light grey,
    # never solid black.
    assert min(rows) > 64, min(rows)  # pyright: ignore[reportOperatorIssue]


def test_a_page_one_pixel_over_the_limit_is_padded() -> None:
    width = 200
    data = _strip(width, int(width * LIMIT) + 1)
    fitted, fit = fit_image_to_bedrock_limit(data)
    assert fit is not None and _ratio(fitted) <= LIMIT


def test_an_ordinary_page_is_returned_byte_identical() -> None:
    data = _strip(850, 1100)
    fitted, fit = fit_image_to_bedrock_limit(data)
    assert fitted is data and fit is None


def test_max_aspect_ratio_none_turns_the_padding_off() -> None:
    data = _strip(100, int(100 * LIMIT * 2))
    fitted, fit = fit_image_to_bedrock_limit(data, max_aspect_ratio=None)
    assert fitted is data and fit is None


# ------------------------------------------- the ratio survives the later fits


def test_pad_then_dimension_cap_keeps_both_limits() -> None:
    """The reported shape: a long strip whose long side is also over 8,000 px, so
    the pad is followed by a proportional downscale, which truncates the short
    side and so nudges the ratio up."""
    data = _strip(850, 20000)
    fitted, fit = fit_image_to_bedrock_limit(data)
    w, h = _size(fitted)
    assert max(w, h) <= BEDROCK_IMAGE_MAX_DIMENSION
    assert aspect_ratio(w, h) <= LIMIT
    assert fit is not None and fit.passes >= 1
    assert "aspect ratio" in fit.reason and "downscaled to the" in fit.reason


def test_a_strip_past_the_decompression_bomb_limit_once_padded_still_fits() -> None:
    """Padding is added at the size that will be sent, not at full resolution.
    A 600x60000 strip is 36 Mpx, which Pillow opens; padded at full size it would
    be about 189 Mpx, past Pillow's limit, and the fit raised."""
    data = _encode(Image.new("L", (600, 60000), 255))
    fitted, fit = fit_image_to_bedrock_limit(data)
    w, h = _size(fitted)
    assert max(w, h) <= BEDROCK_IMAGE_MAX_DIMENSION
    assert aspect_ratio(w, h) <= LIMIT
    assert fit is not None
    # One resize ran (to the cap, before padding), and it is recorded as such.
    assert fit.passes == 1
    assert "px per side" in fit.reason


@pytest.mark.parametrize(
    "max_dimension", [BEDROCK_MANY_IMAGE_MAX_DIMENSION, 1999, 997, 400]
)
@pytest.mark.parametrize("height", [8001, 9973, 12345, 20000, 40007])
def test_the_ratio_holds_after_any_downscale_target(
    max_dimension: int, height: int
) -> None:
    """Attacks the pad margin: odd heights and odd caps, so int() truncation of
    the short side lands at every fractional position."""
    width = max(1, int(height / (LIMIT * 1.7)))
    img = Image.new("L", (width, height), 0)
    data = _encode(img)
    fitted, _ = fit_image_to_bedrock_limit(data, max_dimension=max_dimension)
    w, h = _size(fitted)
    assert max(w, h) <= max_dimension
    assert aspect_ratio(w, h) <= LIMIT, (w, h)


def test_the_many_image_request_fit_pads_too() -> None:
    """``fit_images_in_request`` re-fits every image of a >20-image request; a
    strip in it must come out inside both the 2,000 px cap and the ratio."""
    strip = _strip(300, 9000)
    page = _strip(850, 1100)
    blocks = [{"image": {"format": "png", "source": {"bytes": page}}}] * 20
    blocks = [
        dict(b, image=dict(b["image"], source=dict(b["image"]["source"])))
        for b in blocks
    ]
    blocks.append({"image": {"format": "png", "source": {"bytes": strip}}})
    messages = [{"role": "user", "content": blocks}]
    fit_images_in_request(messages)
    sent = messages[0]["content"][-1]["image"]["source"]["bytes"]
    w, h = _size(sent)
    assert max(w, h) <= BEDROCK_MANY_IMAGE_MAX_DIMENSION
    assert aspect_ratio(w, h) <= LIMIT


# ----------------------------------------------------- formats and image modes


def test_the_attachment_choke_point_pads_and_declares_the_right_format() -> None:
    """Every Bedrock attachment goes through prepare_bedrock_image_attachment, so
    this is what stops classification, assessment and OCR sending the page."""
    block = prepare_bedrock_image_attachment(_strip(300, int(300 * LIMIT * 1.3)))
    sent = block["image"]["source"]["bytes"]
    assert _ratio(sent) <= LIMIT
    assert block["image"]["format"] == "png"


def test_a_jpeg_page_stays_jpeg() -> None:
    data = _strip(300, int(300 * LIMIT * 1.3), fmt="JPEG")
    block = prepare_bedrock_image_attachment(data)
    assert block["image"]["format"] == "jpeg"
    assert _ratio(block["image"]["source"]["bytes"]) <= LIMIT


@pytest.mark.parametrize("fmt", ["GIF", "WEBP"])
def test_other_formats_are_padded_as_png_and_declared_as_png(fmt: str) -> None:
    data = _strip(120, int(120 * LIMIT * 1.3), fmt=fmt)
    block = prepare_bedrock_image_attachment(data)
    assert block["image"]["format"] == "png"
    assert _ratio(block["image"]["source"]["bytes"]) <= LIMIT


def test_a_padded_gif_that_also_needs_a_downscale_is_not_re_quantized() -> None:
    """Padding re-encodes a GIF page as PNG; the downscale that follows must keep
    that format, not go back to GIF and re-quantize the page to 256 colours."""
    data = _strip(400, 9000, fmt="GIF")
    assert _ratio(data) > LIMIT
    fitted, fit = fit_image_to_bedrock_limit(data)
    assert fit is not None and fit.passes >= 1
    with Image.open(io.BytesIO(fitted)) as out:
        assert out.format == "PNG"
        assert max(out.size) <= BEDROCK_IMAGE_MAX_DIMENSION
        assert aspect_ratio(*out.size) <= LIMIT


@pytest.mark.parametrize("mode", ["1", "L", "LA", "RGBA", "CMYK", "I;16"])
def test_every_image_mode_pads_without_raising(mode: str) -> None:
    width, height = 60, int(60 * LIMIT * 1.4)
    img = Image.new(mode, (width, height))
    fmt = "JPEG" if mode == "CMYK" else "PNG"
    fitted, fit = fit_image_to_bedrock_limit(_encode(img, fmt))
    assert fit is not None and _ratio(fitted) <= LIMIT
    # The margin is white whatever the mode: in CMYK, Pillow's "white" is
    # (255, 255, 255, 255), which is black ink.
    with Image.open(io.BytesIO(fitted)) as out:
        corner = out.convert("RGB").getpixel((out.size[0] - 1, 0))
    assert corner == (255, 255, 255), (mode, corner)


@pytest.mark.parametrize("mode", ["I;16", "I"])
def test_a_high_bit_depth_page_keeps_its_content(mode: str) -> None:
    """A 16-bit page (how Pillow opens a 16-bit PNG or TIFF) must be rescaled to
    8 bits, not converted directly: a direct conversion clips everything above
    255 to white, and the model is sent a blank page."""
    width, height = 60, int(60 * LIMIT * 1.4)
    img = Image.new(mode, (width, height), 60000)
    ink = Image.new(mode, (width // 2, height // 2), 5000)
    img.paste(ink, (0, 0))
    # Pillow writes I;16 as PNG; mode I needs TIFF.
    fitted, fit = fit_image_to_bedrock_limit(
        _encode(img, "PNG" if mode == "I;16" else "TIFF")
    )
    assert fit is not None and _ratio(fitted) <= LIMIT
    with Image.open(io.BytesIO(fitted)) as out:
        grey = out.convert("L")
        ink_px, paper_px = grey.getpixel((1, 1)), grey.getpixel((width - 1, height - 1))
    assert isinstance(ink_px, int) and isinstance(paper_px, int)
    assert ink_px < 64, "the ink is still dark"
    assert paper_px > 192, "the paper is still light"


def test_a_16_bit_page_is_rescaled_even_when_its_values_are_small() -> None:
    """I;16 says the data is 16-bit, so it is always divided down: a page whose
    brightest value is 255 is near-black in 16 bits, and must not come back
    near-white because it happens to fit in 8."""
    img = Image.new("I;16", (60, int(60 * LIMIT * 1.4)), 255)
    fitted, _ = fit_image_to_bedrock_limit(_encode(img))
    with Image.open(io.BytesIO(fitted)) as out:
        assert out.convert("L").getpixel((1, 1)) in (0, 1)  # 255 / 257


def test_a_float_page_in_zero_to_one_keeps_its_content() -> None:
    """A float TIFF page whose values are a fraction of white is scaled up, not
    rendered black."""
    width, height = 60, int(60 * LIMIT * 1.4)
    img = Image.new("F", (width, height), 1.0)
    img.paste(0.0, (0, 0, width // 2, height // 2))
    fitted, _ = fit_image_to_bedrock_limit(_encode(img, "TIFF"))
    with Image.open(io.BytesIO(fitted)) as out:
        grey = out.convert("L")
        ink_px, paper_px = grey.getpixel((1, 1)), grey.getpixel((width - 1, height - 1))
    assert (ink_px, paper_px) == (0, 255)


def test_a_palette_page_with_transparency_gets_an_opaque_white_margin() -> None:
    img = Image.new("P", (60, int(60 * LIMIT * 1.4)), 0)
    img.info["transparency"] = 0
    fitted, _ = fit_image_to_bedrock_limit(_encode(img))
    with Image.open(io.BytesIO(fitted)) as out:
        rgba = out.convert("RGBA")
        assert rgba.getpixel((rgba.size[0] - 1, 0)) == (255, 255, 255, 255)


# ------------------------------------------------------------------ visibility


def test_padding_is_logged_naming_the_page_and_the_ratio(caplog) -> None:
    data = _strip(300, int(300 * LIMIT * 1.5))
    with caplog.at_level(logging.WARNING, logger="idp_common.image"):
        fit_image_to_bedrock_limit(data, image_label="page 7")
    messages = [r.getMessage() for r in caplog.records]
    assert any(
        "page 7" in m and f"{LIMIT * 1.5:.1f}:1" in m and "padded" in m
        for m in messages
    ), messages


def test_padding_is_logged_even_when_per_image_logging_is_off(caplog) -> None:
    """log_fit=False exists to collapse 25 identical downscale warnings into one;
    a padded page changes what the model sees and is rare, so it is never hidden."""
    data = _strip(300, int(300 * LIMIT * 1.5))
    with caplog.at_level(logging.WARNING, logger="idp_common.image"):
        fit_image_to_bedrock_limit(data, log_fit=False)
    assert any("padded" in r.getMessage() for r in caplog.records)


def test_no_warning_for_an_ordinary_page(caplog) -> None:
    with caplog.at_level(logging.WARNING, logger="idp_common.image"):
        fit_image_to_bedrock_limit(_strip(850, 1100))
    assert not caplog.records
