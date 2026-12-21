# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""What a classification reply can make the service log, and how long the
packet parse may walk a reply's page range.

A model's reply can quote the document, so every value a log line takes from it
is cut to ``utils.LOGGED_REPLY_TEXT_CHARS`` characters, and a list of them is
capped at ``utils.LOGGED_REPLY_VALUES`` entries: the bound the packet path's
warnings already used. And a segment's page range comes from the reply, so the
walk over it is clamped to the pages the call was shown rather than run for as
many ordinals as the reply names.
"""

import json
import logging
from typing import Any, Dict, Optional
from unittest.mock import patch

import pytest

from idp_common import utils
from idp_common.classification import service as service_module
from idp_common.classification.class_confidence import (
    confidence_from_candidates,
    parse_candidates,
)
from idp_common.classification.service import ClassificationService
from idp_common.models import Document, Page

#: Stands in for document text the model quoted, and is longer than the bound.
QUOTED = "Jane Doe, account 12345678, routing 021000021, " * 4
CUT = QUOTED[: utils.LOGGED_REPLY_TEXT_CHARS]
OVER = QUOTED[: utils.LOGGED_REPLY_TEXT_CHARS + 1]


def _assert_bounded(text: str) -> None:
    assert len(QUOTED) > utils.LOGGED_REPLY_TEXT_CHARS + 1
    assert CUT in text, "the value is still identifiable"
    assert OVER not in text, "but no more of it than the bound"


def _config(enforce: bool) -> Dict[str, Any]:
    return {
        "classes": [
            {
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "$id": name,
                "x-aws-idp-document-type": name,
                "type": "object",
                "description": f"A {name}",
                "properties": {},
            }
            for name in ("invoice", "receipt")
        ],
        "classification": {
            "model": "us.amazon.nova-2-lite-v1:0",
            "system_prompt": "classify",
            "task_prompt": "{CLASS_NAMES_AND_DESCRIPTIONS}\n{DOCUMENT_TEXT}",
            "granularity": "page",
            "enforceValidClasses": enforce,
            "maxValidationRetries": 1,
        },
    }


def _reply(body: Any) -> Dict[str, Any]:
    return {
        "response": {"output": {"message": {"content": [{"text": json.dumps(body)}]}}},
        "metering": {"bedrock": {"inputTokens": 100, "outputTokens": 20}},
    }


def _classify_page(body: Dict[str, Any], *, enforce: bool):
    with patch("boto3.Session"):
        service = ClassificationService(
            region="us-west-2", config=_config(enforce), backend="bedrock"
        )
    with (
        patch("idp_common.s3.get_text_content", return_value="text"),
        patch("idp_common.image.prepare_image", return_value=b"img"),
        patch(
            "idp_common.image.prepare_bedrock_image_attachment",
            return_value={"image": "b64"},
        ),
        patch.object(service, "_invoke_bedrock_model", return_value=_reply(body)),
    ):
        return service.classify_page_bedrock(
            page_id="1", text_uri="s3://b/t.txt", image_uri="s3://b/i.jpg"
        )


@pytest.mark.unit
class TestThePageLevelPathBoundsTheClass:
    def test_an_unknown_class_with_validation_off(self, caplog):
        with caplog.at_level(logging.INFO):
            result = _classify_page({"class": QUOTED}, enforce=False)

        assert result.classification.doc_type == QUOTED, "the class is stored whole"
        messages = [r.getMessage() for r in caplog.records]
        assert any("Unknown document type" in m for m in messages)
        assert any("classified as" in m for m in messages)
        assert any("Parsed classification response" in m for m in messages)
        _assert_bounded(caplog.text)

    def test_an_invalid_class_with_validation_on(self, caplog):
        with caplog.at_level(logging.INFO):
            result = _classify_page({"class": QUOTED}, enforce=True)

        assert result.classification.doc_type == "unclassified"
        assert QUOTED in result.classification.metadata["validation_error"], (
            "the stored error keeps the class whole"
        )
        messages = [r.getMessage() for r in caplog.records]
        assert any("Invalid class" in m for m in messages)
        assert any("model returned invalid class" in m for m in messages)
        # The stored error and the log line share one outcome clause.
        outcome = "after 2 attempt(s); assigned fallback 'unclassified'."
        assert result.classification.metadata["validation_error"].endswith(outcome)
        assert any(
            "model returned invalid class" in m and m.endswith(outcome)
            for m in messages
        )
        _assert_bounded(caplog.text)

    def test_the_parse_line_names_keys_and_never_logs_a_reason(self, caplog):
        with caplog.at_level(logging.INFO):
            _classify_page(
                {"class": "invoice", "classification_reason": QUOTED}, enforce=True
            )

        line = next(
            r.getMessage()
            for r in caplog.records
            if "Parsed classification response" in r.getMessage()
        )
        assert "'classification_reason'" in line
        assert "'invoice'" in line
        assert CUT not in caplog.text


@pytest.mark.unit
class TestTheConfidenceReadersBoundTheReplyValue:
    def test_an_unparseable_confidence(self, caplog):
        with caplog.at_level(logging.WARNING):
            assert utils.parse_confidence(QUOTED) is None
        assert "unparseable" in caplog.text
        _assert_bounded(caplog.text)

    def test_an_out_of_range_confidence(self, caplog):
        long_number = "-" + "9" * 200
        with caplog.at_level(logging.WARNING):
            assert utils.parse_confidence(long_number) is None
        assert "out-of-range" in caplog.text
        assert long_number[: utils.LOGGED_REPLY_TEXT_CHARS] in caplog.text
        assert long_number[: utils.LOGGED_REPLY_TEXT_CHARS + 1] not in caplog.text

    def test_a_non_numeric_blueprint_confidence(self, caplog):
        with caplog.at_level(logging.WARNING):
            assert utils.parse_blueprint_confidence(QUOTED) is None
        _assert_bounded(caplog.text)

    def test_a_container_is_shown_by_type(self, caplog):
        with caplog.at_level(logging.WARNING):
            assert utils.parse_confidence([QUOTED]) is None
        assert "<list>" in caplog.text
        assert CUT not in caplog.text

    def test_a_candidate_name_in_the_context(self, caplog):
        with caplog.at_level(logging.WARNING):
            assert parse_candidates([{"class": QUOTED, "probability": "x"}]) == []
        assert "candidate" in caplog.text
        _assert_bounded(caplog.text)

    def test_a_dropped_candidate(self, caplog):
        with caplog.at_level(logging.DEBUG):
            parse_candidates(
                [{"class": QUOTED, "probability": 0.5}], valid_classes={"invoice"}
            )
        assert "Dropping candidate class" in caplog.text
        _assert_bounded(caplog.text)

    def test_a_class_absent_from_its_candidates(self, caplog):
        candidates = [
            {"class": f"{QUOTED}{n}", "probability": 0.01}
            for n in range(utils.LOGGED_REPLY_VALUES + 5)
        ]
        with caplog.at_level(logging.WARNING):
            assert confidence_from_candidates(candidates, QUOTED + "x") is None
        assert "absent from its own candidate list" in caplog.text
        _assert_bounded(caplog.text)
        assert "'... 5 more'" in caplog.text


@pytest.mark.unit
class TestLoggedReplyValue:
    @pytest.mark.parametrize(
        ("value", "shown"),
        [
            ("short", "'short'"),
            (None, "None"),
            (True, "True"),
            (7, "7"),
            (0.5, "0.5"),
            ({"k": "v"}, "<dict>"),
        ],
    )
    def test_shapes(self, value, shown):
        assert utils.logged_reply_value(value) == shown

    def test_an_integer_too_long_to_print_does_not_raise(self):
        import sys

        huge = 10 ** (sys.get_int_max_str_digits() + 10)
        assert utils.logged_reply_value(huge) == "<int>"


class _WalkTooLong(AssertionError):
    pass


def _bounded_range(limit: int):
    """A ``range`` that refuses a walk longer than ``limit``, so the unclamped
    walk fails at once instead of running for the reply's whole range."""

    def bounded(*args):
        r = range(*args)
        if len(r) > limit:
            raise _WalkTooLong(f"walk of {len(r)} ordinals")
        return r

    return bounded


def _document(page_ids) -> Document:
    return Document(
        id="doc",
        input_key="doc.pdf",
        pages={p: Page(page_id=p, raw_text_uri=f"s3://b/{p}.txt") for p in page_ids},
    )


def _parse(segment: Dict[str, Any], window: Optional[list], pages):
    with patch("boto3.Session"):
        service = ClassificationService(
            region="us-west-2", config=_config(enforce=False), backend="bedrock"
        )
    return service._parse_model_segments(
        [segment], _document(pages), window_page_ids=window
    )


@pytest.mark.unit
class TestTheRangeWalkIsClamped:
    HUGE = 10**18

    @pytest.mark.parametrize(
        ("start", "end", "expected"),
        [
            (1, 4, ["1", "2", "3", "4"]),
            (2, 3, ["2", "3"]),
            (3, HUGE, ["3", "4"]),
            (-HUGE, 2, ["1", "2"]),
            (-HUGE, HUGE, ["1", "2", "3", "4"]),
        ],
    )
    def test_a_window(self, monkeypatch, start, end, expected):
        monkeypatch.setattr(service_module, "range", _bounded_range(10), raising=False)
        segments = _parse(
            {"ordinal_start_page": start, "ordinal_end_page": end, "type": "invoice"},
            ["1", "2", "3", "4"],
            ["1", "2", "3", "4"],
        )
        assert [s.page_ids for s in segments] == [expected]

    def test_a_window_whose_ordinals_map_to_other_page_ids(self, monkeypatch):
        monkeypatch.setattr(service_module, "range", _bounded_range(10), raising=False)
        segments = _parse(
            {"ordinal_start_page": 2, "ordinal_end_page": self.HUGE, "type": "invoice"},
            ["5", "6", "7"],
            ["5", "6", "7"],
        )
        assert [s.page_ids for s in segments] == [["6", "7"]]

    def test_a_range_past_the_window_covers_nothing(self, monkeypatch, caplog):
        monkeypatch.setattr(service_module, "range", _bounded_range(10), raising=False)
        with caplog.at_level(logging.WARNING):
            segments = _parse(
                {
                    "ordinal_start_page": self.HUGE,
                    "ordinal_end_page": self.HUGE + 1,
                    "type": "invoice",
                },
                ["1", "2"],
                ["1", "2"],
            )
        assert segments == []
        assert "covers no page" in caplog.text

    @pytest.mark.parametrize(
        ("start", "end", "expected"),
        [
            (2, 3, ["2", "3"]),
            (3, HUGE, ["3", "4"]),
            (-HUGE, 1, ["1"]),
        ],
    )
    def test_no_window(self, monkeypatch, start, end, expected):
        monkeypatch.setattr(service_module, "range", _bounded_range(10), raising=False)
        segments = _parse(
            {"ordinal_start_page": start, "ordinal_end_page": end, "type": "invoice"},
            None,
            ["1", "2", "3", "4"],
        )
        assert [s.page_ids for s in segments] == [expected]

    def test_the_guard_fires_on_an_unclamped_walk(self):
        """The bounded ``range`` is what makes the tests above able to fail."""
        with pytest.raises(_WalkTooLong):
            _bounded_range(10)(1, self.HUGE)


@pytest.mark.unit
class TestTheSectionLabelingPathBoundsTheClass:
    """Split-then-classify labels each segment through
    ``_invoke_with_class_validation``; its re-prompt and fallback lines cut the
    class like the page path's, and the returned error keeps it whole."""

    def test_an_invalid_class(self, caplog):
        with patch("boto3.Session"):
            service = ClassificationService(
                region="us-west-2", config=_config(enforce=True), backend="bedrock"
            )
        config = service._get_classification_config(service.STAGE_CLASSIFICATION)
        with (
            patch.object(
                service, "_invoke_bedrock_model", return_value=_reply({"class": QUOTED})
            ),
            caplog.at_level(logging.WARNING),
        ):
            doc_type, *_, error = service._invoke_with_class_validation(
                [{"text": "segment"}], config, "segment 1"
            )

        assert doc_type == "unclassified"
        assert error is not None and QUOTED in error
        messages = [r.getMessage() for r in caplog.records]
        assert any("re-prompting with valid classes" in m for m in messages)
        assert any("assigned fallback" in m for m in messages)
        _assert_bounded(caplog.text)


#: A page ordinal longer than the bound, which the reply can hold as a JSON
#: integer of up to ``sys.get_int_max_str_digits()`` digits.
LONG_ORDINAL = int("7" * (utils.LOGGED_REPLY_TEXT_CHARS + 30))


@pytest.mark.unit
class TestALongOrdinalIsCutInTheSegmentWarnings:
    @pytest.mark.parametrize(
        ("segment", "warning"),
        [
            (
                {"ordinal_start_page": LONG_ORDINAL, "ordinal_end_page": 1},
                "ends before it starts",
            ),
            (
                {"ordinal_start_page": LONG_ORDINAL, "ordinal_end_page": LONG_ORDINAL},
                "covers no page",
            ),
        ],
    )
    def test_it(self, caplog, segment, warning):
        with caplog.at_level(logging.WARNING):
            assert _parse({**segment, "type": "invoice"}, ["1", "2"], ["1", "2"]) == []
        assert warning in caplog.text
        digits = str(LONG_ORDINAL)
        assert digits[: utils.LOGGED_REPLY_TEXT_CHARS] in caplog.text
        assert digits[: utils.LOGGED_REPLY_TEXT_CHARS + 1] not in caplog.text


@pytest.mark.unit
class TestLoggedReplyValuesNeverRaises:
    def test_values_that_are_not_strings(self):
        import sys

        huge = 10 ** (sys.get_int_max_str_digits() + 10)
        assert utils.logged_reply_values([huge, {"k": QUOTED}, 7]) == [
            "<int>",
            "<dict>",
            "7",
        ]


@pytest.mark.unit
class TestTheUnwindowedClampFollowsThePageIds:
    """Without a window an ordinal is a page ID, so the span is the document's
    own integer page IDs, which need not start at 1."""

    @pytest.mark.parametrize(
        ("start", "end", "expected"),
        [
            (11, 10**18, ["11", "12"]),
            (-(10**18), 10, ["10"]),
        ],
    )
    def test_ids_from_ten(self, monkeypatch, start, end, expected):
        monkeypatch.setattr(service_module, "range", _bounded_range(10), raising=False)
        segments = _parse(
            {"ordinal_start_page": start, "ordinal_end_page": end, "type": "invoice"},
            None,
            ["10", "11", "12"],
        )
        assert [s.page_ids for s in segments] == [expected]
