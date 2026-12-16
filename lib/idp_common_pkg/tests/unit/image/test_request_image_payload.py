# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""One request's images are held under Bedrock's total request size (#2567).

Bedrock refuses a request whose payload is too large as "Input is too long for
requested model", whatever its token count, so a long enough section fails at any
per-image resolution. ``reduce_image_payload`` walks a bounded ladder (JPEG
quality, then downscales) until the images fit; ``fit_request_image_payload``
applies it to a Converse request and refuses one it cannot fit with an error that
names the byte budget.

The fixtures are random-noise pages, which JPEG cannot compress much, so the
byte figures move with every rung of the ladder; budgets are passed explicitly
and sized from the fixture's own measured bytes, never from a hard-coded figure.
"""

from __future__ import annotations

import copy
import io
import random
from unittest.mock import MagicMock

import pytest
from PIL import Image

from idp_common import image
from idp_common.image import (
    _PAYLOAD_JPEG_QUALITIES,
    _PAYLOAD_SCALES,
    BEDROCK_IMAGE_MAX_ASPECT_RATIO,
    base64_encoded_size,
    fit_request_image_payload,
    reduce_image_payload,
    request_image_encoded_bytes,
)
from idp_common.utils.bedrock_utils import (
    RequestImagePayloadTooLarge,
    is_image_count_rejection,
    is_image_request_rejection,
    is_input_token_overflow,
)

pytestmark = pytest.mark.unit

SIZE = (200, 260)


def _noise(fmt: str = "JPEG", seed: int = 0, size: tuple[int, int] = SIZE) -> bytes:
    rng = random.Random(seed)
    w, h = size
    img = Image.frombytes(
        "RGB", size, bytes(rng.getrandbits(8) for _ in range(w * h * 3))
    )
    buf = io.BytesIO()
    img.save(buf, format=fmt, **({"quality": 95} if fmt == "JPEG" else {}))
    return buf.getvalue()


def _encoded(images: list[bytes]) -> int:
    return sum(base64_encoded_size(len(d)) for d in images)


def _dims(data: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(data)) as img:
        return img.size


def _request(images: list[bytes], fmt: str = "jpeg") -> list[dict]:
    content: list[dict] = [{"text": "extract"}]
    content.extend({"image": {"format": fmt, "source": {"bytes": d}}} for d in images)
    return [{"role": "user", "content": content}]


@pytest.fixture(scope="module")
def pages() -> list[bytes]:
    return [_noise(seed=i) for i in range(6)]


class TestReduceImagePayload:
    def test_within_budget_is_untouched(self, pages):
        out, fit = reduce_image_payload(pages, max_encoded_bytes=_encoded(pages))
        assert fit is None
        assert out == pages

    def test_over_budget_fits_by_quality_alone_keeping_pixel_size(self, pages):
        budget = int(_encoded(pages) * 0.8)
        out, fit = reduce_image_payload(pages, max_encoded_bytes=budget)
        assert fit is not None and fit.fits
        assert _encoded(out) <= budget
        assert fit.final_encoded_bytes == _encoded(out)
        assert fit.scale == 1.0 and fit.jpeg_quality == _PAYLOAD_JPEG_QUALITIES[0]
        assert [_dims(d) for d in out] == [SIZE] * len(pages)
        assert fit.reencoded == len(pages)
        assert all(
            f is not None and f.final_bytes < f.original_bytes for f in fit.image_fits
        )

    def test_stops_at_the_first_rung_that_fits(self, pages):
        """A tighter budget walks further down the ladder but no further than it
        must: the rung before the one used did NOT fit."""
        at = {}
        for quality in _PAYLOAD_JPEG_QUALITIES:
            at[quality] = _encoded(
                [image._reencode_for_payload(d, quality, 1.0) for d in pages]
            )
        # Between the 70 and 60 rungs: 70 is over, 60 fits.
        budget = (at[70] + at[60]) // 2
        assert at[60] <= budget < at[70]
        out, fit = reduce_image_payload(pages, max_encoded_bytes=budget)
        assert fit.fits and fit.jpeg_quality == 60 and fit.scale == 1.0

    def test_falls_through_to_downscales(self, pages):
        q50 = _encoded([image._reencode_for_payload(d, 50, 1.0) for d in pages])
        out, fit = reduce_image_payload(pages, max_encoded_bytes=int(q50 * 0.8))
        assert fit.fits and fit.scale < 1.0
        assert all(_dims(d)[0] < SIZE[0] for d in out)
        assert f"{fit.scale:.0%} of their size" in fit.describe()

    def test_an_unfittable_set_reports_it_instead_of_raising(self, pages):
        out, fit = reduce_image_payload(pages, max_encoded_bytes=1000)
        assert fit is not None and fit.fits is False
        assert fit.scale == _PAYLOAD_SCALES[-1]
        assert fit.final_encoded_bytes == _encoded(out) > 1000

    def test_the_ladder_is_bounded(self, pages, monkeypatch):
        calls = []
        real = image._reencode_for_payload

        def counting(data, quality, scale):
            calls.append((quality, scale))
            return real(data, quality, scale)

        monkeypatch.setattr(image, "_reencode_for_payload", counting)
        reduce_image_payload(pages, max_encoded_bytes=1)
        rungs = len(_PAYLOAD_JPEG_QUALITIES) + len(_PAYLOAD_SCALES)
        assert len(calls) == rungs * len(pages)

    def test_a_repeated_image_is_re_encoded_once_per_rung(self, pages, monkeypatch):
        """An agent conversation carries one page's bytes once per view of it
        (#2601); each copy must come back as the same re-encoding, done once."""
        calls = []
        real = image._reencode_for_payload

        def counting(data, quality, scale):
            calls.append((quality, scale))
            return real(data, quality, scale)

        monkeypatch.setattr(image, "_reencode_for_payload", counting)
        repeated = [pages[0], pages[1], pages[0], pages[0]]
        reduced, fit = reduce_image_payload(repeated, max_encoded_bytes=1)
        rungs = len(_PAYLOAD_JPEG_QUALITIES) + len(_PAYLOAD_SCALES)
        assert len(calls) == rungs * 2
        assert reduced[0] is reduced[2] is reduced[3]
        assert fit is not None and fit.reencoded == 4
        # The same totals as re-encoding each copy separately.
        assert fit.final_encoded_bytes == _encoded(reduced)

    def test_distinct_images_of_equal_length_are_not_confused(self):
        """The cache is keyed by object, not by content length: two different
        pages of the same size must each come back as their own re-encoding."""
        first = _noise(seed=11)
        second = bytearray(first)
        second[len(second) // 2] ^= 0xFF  # same length, different page
        second = bytes(second)
        assert len(first) == len(second) and first != second
        reduced, fit = reduce_image_payload([first, second], max_encoded_bytes=1)
        assert fit is not None
        alone_first, _ = reduce_image_payload([first], max_encoded_bytes=1)
        alone_second, _ = reduce_image_payload([second], max_encoded_bytes=1)
        assert reduced == alone_first + alone_second

    def test_no_image_ever_grows(self):
        """A flat page JPEG-encodes far smaller than noise, and a tiny PNG can
        come out LARGER as JPEG; that one must be kept as it was."""
        buf = io.BytesIO()
        Image.new("L", (8, 8), 255).save(buf, format="PNG")
        tiny_png = buf.getvalue()
        assert len(image._reencode_for_payload(tiny_png, 80, 1.0)) > len(tiny_png)
        big = _noise(seed=9)
        images = [tiny_png, big]
        out, fit = reduce_image_payload(images, max_encoded_bytes=_encoded(images) - 10)
        assert out[0] is tiny_png and fit.image_fits[0] is None
        assert len(out[1]) < len(big)

    def test_only_the_largest_images_per_request_are_measured(self, pages):
        """Advanced mode attaches a few pages per request, so the budget binds on
        the worst such request, not on the section's total."""
        one = base64_encoded_size(len(pages[0]))
        out, fit = reduce_image_payload(
            pages, max_encoded_bytes=one * 2 + 100, images_per_request=2
        )
        assert fit is None and out == pages
        _out, fit = reduce_image_payload(pages, max_encoded_bytes=one * 2 + 100)
        assert fit is not None

    def test_the_per_request_bound_is_the_largest_images_not_the_smallest(self):
        small = [_noise(seed=i, size=(60, 60)) for i in range(3)]
        big = _noise(seed=7)
        images = small + [big]
        budget = base64_encoded_size(len(big)) - 1
        # The three smallest fit; the largest one alone does not.
        assert _encoded(small) <= budget
        _out, fit = reduce_image_payload(
            images, max_encoded_bytes=budget, images_per_request=3
        )
        assert fit is not None

    def test_fixed_bytes_count_against_the_budget(self, pages):
        total = _encoded(pages)
        _out, fit = reduce_image_payload(
            pages, max_encoded_bytes=total, fixed_encoded_bytes=1
        )
        assert fit is not None

    def test_fixed_bytes_are_counted_on_every_rung(self, pages):
        """Content that cannot be re-encoded still counts after a rung, so a
        budget the images alone would meet at quality 80 needs a lower rung."""
        q80 = _encoded([image._reencode_for_payload(d, 80, 1.0) for d in pages])
        fixed = _encoded(pages) // 4
        budget = q80 + fixed // 2
        _out, fit = reduce_image_payload(
            pages, max_encoded_bytes=budget, fixed_encoded_bytes=fixed
        )
        assert fit.fits and fit.jpeg_quality < 80
        assert fit.final_encoded_bytes <= budget


class TestDownscaleKeepsTheAspectRatioLimit:
    def test_a_page_at_the_padding_margin_is_not_scaled_past_it(self):
        """A 19:1 page (the margin a padded page is left at, #2435) whose short
        side rounds down under the scale would come out past it, so that image
        keeps its pixel size and only its quality changes."""
        w, h = 1995, 105
        assert w / h == pytest.approx(BEDROCK_IMAGE_MAX_ASPECT_RATIO * 0.95)
        assert (int(w * 0.85) / int(h * 0.85)) > BEDROCK_IMAGE_MAX_ASPECT_RATIO * 0.95
        buf = io.BytesIO()
        Image.new("RGB", (w, h), (200, 200, 200)).save(buf, format="PNG")
        out = image._reencode_for_payload(buf.getvalue(), 50, 0.85)
        assert _dims(out) == (w, h)

    def test_a_transparent_page_is_flattened_onto_white(self):
        buf = io.BytesIO()
        Image.new("RGBA", (40, 40), (0, 0, 0, 0)).save(buf, format="PNG")
        out = image._reencode_for_payload(buf.getvalue(), 80, 1.0)
        with Image.open(io.BytesIO(out)) as img:
            assert img.format == "JPEG" and img.mode == "RGB"
            assert min(img.getpixel((20, 20))) > 245  # white, not black

    def test_truncated_bytes_are_left_as_they_are(self):
        """Pillow reads a truncated JPEG's header and fails only when it decodes
        the pixels; that failure must leave the image alone, not escape."""
        data = _noise()[:2000]
        assert image._reencode_for_payload(data, 80, 1.0) is None
        out, fit = reduce_image_payload([data], max_encoded_bytes=10)
        assert out == [data] and fit is not None and fit.fits is False

    def test_an_ordinary_page_is_scaled(self):
        out = image._reencode_for_payload(_noise(), 50, 0.85)
        assert _dims(out) == (int(SIZE[0] * 0.85), int(SIZE[1] * 0.85))


class TestFitRequestImagePayload:
    def test_rewrites_blocks_and_their_format(self):
        pngs = [_noise("PNG", seed=i) for i in range(3)]
        messages = _request(pngs, fmt="png")
        budget = int(_encoded(pngs) * 0.5)
        fit = fit_request_image_payload(messages, max_encoded_bytes=budget)
        assert fit is not None and fit.fits
        blocks = [b["image"] for b in messages[0]["content"] if "image" in b]
        assert all(b["format"] == "jpeg" for b in blocks)
        assert request_image_encoded_bytes(messages) <= budget

    def test_an_image_left_unchanged_keeps_its_declared_format(self):
        buf = io.BytesIO()
        Image.new("L", (8, 8), 255).save(buf, format="PNG")
        tiny_png = buf.getvalue()
        big = _noise(seed=9)
        messages = _request([tiny_png, big], fmt="png")
        fit = fit_request_image_payload(
            messages, max_encoded_bytes=_encoded([tiny_png, big]) - 10
        )
        assert fit is not None and fit.image_fits[0] is None
        blocks = [b["image"] for b in messages[0]["content"] if "image" in b]
        assert blocks[0]["format"] == "png" and blocks[0]["source"]["bytes"] is tiny_png
        assert blocks[1]["format"] == "jpeg"

    def test_bytearray_payloads_are_counted_and_reduced(self, pages):
        messages = _request([bytearray(d) for d in pages])
        assert request_image_encoded_bytes(messages) == _encoded(pages)
        budget = int(_encoded(pages) * 0.8)
        assert fit_request_image_payload(messages, max_encoded_bytes=budget)
        assert request_image_encoded_bytes(messages) <= budget

    def test_the_refusal_survives_pickle_and_copy(self):
        import pickle

        err = RequestImagePayloadTooLarge(
            "m", encoded_bytes=3, max_encoded_bytes=2, images=1
        )
        for clone in (pickle.loads(pickle.dumps(err)), copy.copy(err)):
            assert type(clone) is RequestImagePayloadTooLarge
            assert (str(clone), clone.encoded_bytes, clone.max_encoded_bytes) == (
                "m",
                3,
                2,
            )
            assert clone.images == 1

    def test_tool_result_images_are_counted_and_reduced(self, pages):
        messages = [
            {
                "role": "user",
                "content": [
                    {
                        "toolResult": {
                            "toolUseId": "t",
                            "content": [
                                {"image": {"format": "jpeg", "source": {"bytes": d}}}
                                for d in pages
                            ],
                        }
                    }
                ],
            }
        ]
        assert request_image_encoded_bytes(messages) == _encoded(pages)
        budget = int(_encoded(pages) * 0.8)
        assert fit_request_image_payload(messages, max_encoded_bytes=budget)
        assert request_image_encoded_bytes(messages) <= budget

    def test_document_blocks_count_but_are_not_rewritten(self, pages):
        doc = b"%PDF-1.4 " + b"x" * 5000
        messages = _request(pages)
        messages[0]["content"].append(
            {"document": {"format": "pdf", "name": "d", "source": {"bytes": doc}}}
        )
        assert request_image_encoded_bytes(messages) == _encoded(pages) + (
            base64_encoded_size(len(doc))
        )
        fit_request_image_payload(messages, max_encoded_bytes=_encoded(pages))
        assert messages[0]["content"][-1]["document"]["source"]["bytes"] is doc

    def test_an_unfittable_request_is_refused_naming_bytes_and_left_unchanged(
        self, pages
    ):
        messages = _request(pages)
        before = copy.deepcopy(messages)
        with pytest.raises(RequestImagePayloadTooLarge) as ei:
            fit_request_image_payload(messages, max_encoded_bytes=1000)
        assert messages == before
        err = ei.value
        msg = str(err)
        assert "1,000-byte budget" in msg and "token count" in msg
        assert f"JPEG quality 50 at {_PAYLOAD_SCALES[-1]:.0%} of their size" in msg
        assert err.max_encoded_bytes == 1000
        assert err.encoded_bytes == _encoded(pages)
        assert err.images == len(pages)
        # Never read as a token overflow (whose remedies are a bigger window or
        # shards), always as a deterministic image rejection fewer images fix.
        assert is_input_token_overflow(err) is False
        assert is_image_request_rejection(err) is True
        assert is_image_count_rejection(err) is True
        wrapped = RuntimeError("wrapped")
        wrapped.__cause__ = err
        assert is_image_request_rejection(wrapped) is True

    def test_the_refusal_is_not_retried(self, pages):
        from idp_common.utils.transient_errors import is_transient_error

        with pytest.raises(RequestImagePayloadTooLarge) as ei:
            fit_request_image_payload(_request(pages), max_encoded_bytes=1000)
        assert is_transient_error(ei.value) is False

    def test_the_matcher_is_by_type_not_wording(self):
        """The error's own wording must not be what makes it an image
        rejection: the same text on a plain ValueError is not one."""
        assert (
            is_image_request_rejection(
                ValueError("over the 1,000-byte budget for the images in one request")
            )
            is False
        )


class TestTheBudgetConstant:
    def test_it_sits_under_the_measured_rejection_with_margin(self):
        """#2567 measured one model in one Region: 31.1 MB of base64 image data
        accepted, 32.0 MB rejected. The budget must stay well under the
        accepted figure, because the request's text counts too."""
        assert image.BEDROCK_REQUEST_MAX_IMAGE_ENCODED_BYTES <= 0.85 * 31_100_000


@pytest.fixture
def client():
    from idp_common.bedrock.client import BedrockClient

    c = BedrockClient(region="us-west-2", metrics_enabled=False)
    c._client = MagicMock()
    c._client.converse.return_value = {
        "output": {"message": {"content": [{"text": "ok"}]}},
        "usage": {"inputTokens": 10, "outputTokens": 5, "totalTokens": 15},
    }
    return c


def _sent_bytes(client) -> int:
    return request_image_encoded_bytes(
        client._client.converse.call_args.kwargs["messages"]
    )


class TestInvokeModelAppliesTheBudget:
    def _invoke(self, client, content):
        return client.invoke_model(
            model_id="us.anthropic.claude-sonnet-5",
            system_prompt="s",
            content=content,
        )

    def test_an_over_budget_request_is_reduced_before_the_call(
        self, client, pages, monkeypatch
    ):
        budget = int(_encoded(pages) * 0.8)
        monkeypatch.setattr(image, "BEDROCK_REQUEST_MAX_IMAGE_ENCODED_BYTES", budget)
        content = _request(pages)[0]["content"]
        original = copy.deepcopy(content)
        self._invoke(client, content)
        assert _sent_bytes(client) <= budget
        # The caller's own blocks are not rewritten.
        assert content == original

    def test_a_request_within_budget_is_sent_as_it_is(self, client, pages):
        content = _request(pages)[0]["content"]
        self._invoke(client, content)
        assert _sent_bytes(client) == _encoded(pages)

    def test_an_unfittable_request_is_refused_before_bedrock(
        self, client, pages, monkeypatch
    ):
        monkeypatch.setattr(image, "BEDROCK_REQUEST_MAX_IMAGE_ENCODED_BYTES", 1000)
        with pytest.raises(RequestImagePayloadTooLarge):
            self._invoke(client, _request(pages)[0]["content"])
        client._client.converse.assert_not_called()
