# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``classification.granularity: packet`` — one call per packet, with images (#1328).

Packet-level classification existed as ``classificationMethod:
textbasedHolisticClassification`` and three things were impossible with it:

- **It could not see images.** The call sent one text block and nothing else, so
  no setting produced packet-level classification that could read page layout —
  and layout is most of what tells you where a document starts.
- **It never substituted ``{FEW_SHOT_EXAMPLES}``**, the same defect the
  context-pages path had, so a configured example reached the model as a literal
  placeholder string.
- **It had no windowing.** A packet larger than the context window failed
  outright.

⚠️ **And it was unreachable from the UI.** ``task_prompt`` was a single key
shared by both methods and there has never been a packet-shaped default anywhere
in the tree — not in ``base-classification.yaml``, not in any preset. Selecting
holistic in the dropdown therefore sent the page prompt (which asks for
``{"class", "document_boundary"}``) to the segments parser, and the document
failed with "No segments found in the classification result". That is why
``granularity`` gets its own prompt keys under ``classification.packet`` rather
than reusing the flat ones, and why a *legacy* holistic configuration — method
set, granularity empty — must keep using its own hand-written flat prompt
instead of being handed the new default.
"""

from __future__ import annotations

import copy
import io
import json
import logging
import pickle
import sys
from typing import Any, Dict, List, Optional
from unittest.mock import patch

import pytest
from botocore.stub import Stubber

from idp_common.bedrock import client as bedrock_client_module
from idp_common.bedrock.client import BedrockClient
from idp_common.classification.models import Segment
from idp_common.classification.service import ClassificationService
from idp_common.config.merge_utils import merge_config_with_defaults
from idp_common.models import Document, Page, Status
from idp_common.utils.transient_errors import TransientError

PACKET_PROMPT = (
    "<document-types>\n{CLASS_NAMES_AND_DESCRIPTIONS}\n</document-types>\n"
    "<few-shot-examples>\n{FEW_SHOT_EXAMPLES}\n</few-shot-examples>\n"
    "Return a segments array.\n"
    "<document-text>\n{DOCUMENT_TEXT}\n</document-text>\n"
    "<document-images>\n{DOCUMENT_IMAGE}\n</document-images>\n"
)


def _png() -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (1, 1), "white").save(buffer, format="PNG")
    return buffer.getvalue()


def _classes(*names: str, examples: bool = False) -> List[Dict[str, Any]]:
    out = []
    for name in names:
        entry: Dict[str, Any] = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": name,
            "x-aws-idp-document-type": name,
            "type": "object",
            "description": f"A {name}",
            "properties": {},
        }
        if examples:
            entry["x-aws-idp-examples"] = [
                {
                    "x-aws-idp-name": f"{name}-example",
                    "x-aws-idp-class-prompt": f"A {name} looks like this.",
                }
            ]
        out.append(entry)
    return out


def _service(
    *,
    granularity: str = "packet",
    classes: Optional[List[Dict[str, Any]]] = None,
    packet: Optional[Dict[str, Any]] = None,
    **classification: Any,
) -> ClassificationService:
    cfg: Dict[str, Any] = {
        "model": "us.amazon.nova-2-lite-v1:0",
        "system_prompt": "You classify pages.",
        "task_prompt": "page prompt {DOCUMENT_TEXT} {DOCUMENT_IMAGE}",
        "granularity": granularity,
        "confidence": {"mode": "off"},
        "packet": {
            "system_prompt": "You split packets.",
            "task_prompt": PACKET_PROMPT,
            "window_pages": "0",
            "overlap_pages": "2",
            **(packet or {}),
        },
    }
    cfg.update(classification)
    return ClassificationService(
        region="us-west-2",
        config={
            "classes": classes
            if classes is not None
            else _classes("invoice", "receipt"),
            "classification": cfg,
        },
    )


def _document(page_count: int, *, with_images: bool = True) -> Document:
    return Document(
        id="doc-1",
        input_key="doc.pdf",
        pages={
            str(i): Page(
                page_id=str(i),
                image_uri=f"s3://b/{i}.jpg" if with_images else None,
                parsed_text_uri=f"s3://b/{i}.txt",
            )
            for i in range(1, page_count + 1)
        },
    )


def _bedrock_reply(segments: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "response": {
            "output": {
                "message": {"content": [{"text": json.dumps({"segments": segments})}]}
            }
        },
        "metering": {"Classification/bedrock/nova": {"inputTokens": 100}},
    }


# --------------------------------------------------------------------------
# Granularity resolution and back-compatibility
# --------------------------------------------------------------------------


@pytest.mark.unit
class TestGranularityResolution:
    """`granularity` is now the only setting: `classificationMethod` was removed
    in config format 0.8 and is converted to it on every config read by
    `migrations.v07_to_v08`. The conversion — including the prompt relocation a
    holistic config needs — is covered in
    `tests/unit/config/test_v07_to_v08_migration.py`; what is left here is that
    the service reads the resolved value."""

    def test_the_default_is_page(self):
        service = _service(granularity="")
        assert service.granularity == ClassificationService.GRANULARITY_PAGE

    @pytest.mark.parametrize("value", ["page", "packet"])
    def test_the_configured_value_is_what_the_service_uses(self, value):
        assert _service(granularity=value).granularity == value

    def test_a_legacy_config_is_migrated_before_the_service_sees_it(self):
        """End to end through the real config path, so the service and the
        migration cannot disagree about what a stored config means."""
        service = _service(
            granularity="",
            classificationMethod="textbasedHolisticClassification",
        )
        assert service.granularity == ClassificationService.GRANULARITY_PACKET

    def test_an_unknown_granularity_is_refused_rather_than_defaulted(self):
        """The two values produce different prompts, different parsers and an
        N-fold difference in call count, so picking one silently would be a cost
        and accuracy decision the operator did not make."""
        with pytest.raises(Exception, match="granularity must be"):
            _service(granularity="holistic")

    def test_the_deprecated_field_is_gone_from_the_model(self):
        """Not hidden, removed. A dropdown saying "deprecated, ignored when
        granularity is set" is a worse UI than no dropdown, and two readable
        homes for one setting needs a precedence rule every future reader has to
        know about."""
        service = _service(granularity="page")
        assert not hasattr(service.config.classification, "classificationMethod")
        assert not hasattr(service, "classification_method")


@pytest.mark.unit
class TestPromptResolution:
    def test_packet_granularity_uses_the_packet_prompts(self):
        service = _service(granularity="packet")
        config = service._get_classification_config()
        assert "Return a segments array." in config["task_prompt"]
        assert config["system_prompt"] == "You split packets."

    def test_page_granularity_uses_the_flat_prompts(self):
        service = _service(granularity="page")
        config = service._get_classification_config()
        assert config["task_prompt"].startswith("page prompt")
        assert config["system_prompt"] == "You classify pages."

    def test_a_legacy_holistic_config_keeps_its_own_hand_written_prompt(self):
        """⚠️ The back-compat case that matters most, and it is now the
        migration that delivers it: the only way holistic ever worked was a
        hand-written packet-shaped flat task_prompt, so `granularity: packet`
        alone would have the service read the shipped `packet.task_prompt`
        instead — ours, not theirs. `migrations.v07_to_v08` relocates the flat
        prompt into `packet` for exactly this reason.

        ⚠️ **Two things have to be right for this to test the relocation at
        all**, and getting either wrong leaves a passing test that proves
        nothing. The prompt must be packet-shaped — naming both `segments` and
        `ordinal_start_page`, the keys the parser reads — or `_is_packet_shaped`
        refuses it and nothing is copied. And the config must be MERGED with the
        shipped defaults, because those always supply `packet.task_prompt`: on an
        unmerged config that key defaults to `""` and `_stage_prompt` falls back
        to the flat prompt, so the assertion below passes with the relocation
        removed entirely. A real deployment is always merged.
        """
        hand_written = (
            "my own holistic prompt: return segments with ordinal_start_page "
            "and ordinal_end_page {DOCUMENT_TEXT}"
        )
        service = ClassificationService(
            region="us-west-2",
            config=merge_config_with_defaults(
                {
                    "classes": _classes("invoice", "receipt"),
                    "classification": {
                        "model": "us.amazon.nova-2-lite-v1:0",
                        "classificationMethod": "textbasedHolisticClassification",
                        "system_prompt": "You split packets, by hand.",
                        "task_prompt": hand_written,
                        "confidence": {"mode": "off"},
                    },
                },
                validate=False,
            ),
        )
        assert service.granularity == ClassificationService.GRANULARITY_PACKET
        config = service._get_classification_config()
        assert config["task_prompt"] == hand_written
        assert config["system_prompt"] == "You split packets, by hand."

    def test_an_empty_packet_prompt_uses_the_shipped_one_and_warns(self, caplog):
        """⚠️ This asserted the opposite until a live stack showed why it was
        wrong: an empty packet prompt used to fall back to the PAGE prompt, and
        that fallback cannot work. The page prompt asks for one class plus a
        document_boundary, so the model answers in page shape and the segments
        parser finds nothing — every document failed with "No segments found".

        An empty packet prompt is the ordinary state of a profile saved before
        `classification.packet` existed, so this was reachable by switching an
        existing profile to `granularity: packet`. The read path now backfills
        the field; this is the service-level net underneath it, and the shipped
        default is the only fallback with the right output shape.
        """
        import logging

        service = _service(granularity="packet", packet={"task_prompt": ""})
        with caplog.at_level(logging.WARNING):
            config = service._get_classification_config()
        assert not config["task_prompt"].startswith("page prompt"), (
            "fell back to the page prompt, which the segments parser cannot read"
        )
        assert "segments" in config["task_prompt"]
        assert "SHIPPED default" in caplog.text


@pytest.mark.unit
class TestPacketConfidenceBlocks:
    def test_packet_granularity_splices_the_per_segment_block(self):
        service = _service(
            granularity="packet",
            confidence={
                "mode": "topk",
                "top_k_candidates": 3,
                "task_prompt_topk": "PAGE BLOCK for this page",
                "task_prompt_topk_packet": "PACKET BLOCK per segment "
                "{TOP_K_CANDIDATES}",
            },
        )
        prompt = service._get_classification_config()["task_prompt"]
        assert "PACKET BLOCK per segment 2" in prompt
        assert "PAGE BLOCK" not in prompt

    def test_an_absent_packet_block_falls_back_to_the_page_block(self):
        """Keeps a custom configuration written before packet granularity
        working, rather than silently dropping the confidence request."""
        service = _service(
            granularity="packet",
            confidence={
                "mode": "verbalized",
                "task_prompt_verbalized": "PAGE BLOCK",
                "task_prompt_verbalized_packet": "",
            },
        )
        assert "PAGE BLOCK" in service._get_classification_config()["task_prompt"]

    def test_a_migrated_legacy_config_gets_the_per_segment_block(self):
        """A legacy holistic config used to get NO composed block, with a
        warning, because its prompt was hand-written and there was no output
        shape to describe. The migration relocates that prompt into
        `classification.packet`, so there is no longer a packet config without a
        packet prompt — and the per-segment block is always the right one.

        Merged with the defaults, and packet-shaped, for the reason spelled out
        in `test_a_legacy_holistic_config_keeps_its_own_hand_written_prompt`:
        unmerged, this passes whether or not the relocation happened."""
        service = ClassificationService(
            region="us-west-2",
            config=merge_config_with_defaults(
                {
                    "classes": _classes("invoice", "receipt"),
                    "classification": {
                        "model": "us.amazon.nova-2-lite-v1:0",
                        "classificationMethod": "textbasedHolisticClassification",
                        "system_prompt": "You split packets, by hand.",
                        "task_prompt": (
                            "my own prompt: return segments with "
                            "ordinal_start_page {DOCUMENT_TEXT}"
                        ),
                        "confidence": {
                            "mode": "topk",
                            "task_prompt_topk": "PAGE BLOCK",
                            "task_prompt_topk_packet": "PACKET BLOCK per segment",
                        },
                    },
                },
                validate=False,
            ),
        )
        prompt = service._get_classification_config()["task_prompt"]
        assert "PACKET BLOCK per segment" in prompt
        assert "PAGE BLOCK" not in prompt
        # And it is still the operator's own prompt that was composed into.
        assert "my own prompt" in prompt


# --------------------------------------------------------------------------
# Windowing
# --------------------------------------------------------------------------


@pytest.mark.unit
class TestWindowing:
    def test_zero_window_pages_never_windows(self):
        """Legacy holistic behaviour, kept reachable: the only way to guarantee
        the model sees the packet as one whole."""
        service = _service(packet={"window_pages": "0"})
        pages = [str(i) for i in range(1, 51)]
        assert service._packet_windows(pages) == [pages]

    def test_a_packet_smaller_than_the_window_is_one_window(self):
        service = _service(packet={"window_pages": "20", "overlap_pages": "2"})
        pages = [str(i) for i in range(1, 11)]
        assert service._packet_windows(pages) == [pages]

    def test_a_packet_exactly_the_window_size_is_one_window(self):
        service = _service(packet={"window_pages": "10", "overlap_pages": "2"})
        pages = [str(i) for i in range(1, 11)]
        assert service._packet_windows(pages) == [pages]

    def test_a_larger_packet_is_split_with_overlap(self):
        service = _service(packet={"window_pages": "5", "overlap_pages": "2"})
        windows = service._packet_windows([str(i) for i in range(1, 13)])
        assert windows == [
            ["1", "2", "3", "4", "5"],
            ["4", "5", "6", "7", "8"],
            ["7", "8", "9", "10", "11"],
            ["10", "11", "12"],
        ]

    def test_every_page_appears_in_at_least_one_window(self):
        service = _service(packet={"window_pages": "7", "overlap_pages": "3"})
        pages = [str(i) for i in range(1, 41)]
        covered = {pid for window in service._packet_windows(pages) for pid in window}
        assert covered == set(pages)

    def test_zero_overlap_produces_disjoint_windows(self):
        service = _service(packet={"window_pages": "4", "overlap_pages": "0"})
        windows = service._packet_windows([str(i) for i in range(1, 10)])
        assert windows == [
            ["1", "2", "3", "4"],
            ["5", "6", "7", "8"],
            ["9"],
        ]

    def test_an_overlap_at_least_as_large_as_the_window_is_refused(self):
        """Each window would cover no new pages, so a long packet would cost one
        call per page while claiming to be the cost-saving granularity."""
        with pytest.raises(Exception, match="must be smaller than window_pages"):
            _service(packet={"window_pages": "4", "overlap_pages": "4"})


# --------------------------------------------------------------------------
# Merging windows
# --------------------------------------------------------------------------


@pytest.mark.unit
class TestMergeWindowSegments:
    def test_a_single_window_is_used_directly(self):
        """The model's own segments, not a re-fold of them: their scores and
        candidates are kept, as on the unwindowed path that preceded this."""
        service = _service()
        segments = [Segment(page_ids=["1", "2"], doc_class="invoice", confidence=0.7)]
        merged = service._merge_window_segments([segments], ["1", "2"])
        assert len(merged) == 1 and merged[0] is segments[0]

    def test_a_single_window_reply_is_put_in_page_order(self):
        """A reply may list the later document first. The segments are the
        model's own objects, reordered, never re-folded."""
        service = _service()
        later = Segment(page_ids=["3", "4"], doc_class="receipt", confidence=0.6)
        earlier = Segment(page_ids=["1", "2"], doc_class="invoice", confidence=0.7)
        merged = service._merge_window_segments(
            [[later, earlier]], ["1", "2", "3", "4"]
        )
        assert merged == [earlier, later]
        assert merged[0] is earlier and merged[1] is later

    def test_a_segment_with_no_pages_is_skipped_with_a_warning(self, caplog):
        """The single-window sort reads each segment's first page, so an empty
        segment would raise IndexError. The reply parser already drops one, so
        this guards callers that build segments some other way."""
        service = _service()
        kept = Segment(page_ids=["1", "2"], doc_class="invoice", confidence=0.7)
        with caplog.at_level(logging.WARNING):
            merged = service._merge_window_segments(
                [[Segment(page_ids=[], doc_class="receipt"), kept]], ["1", "2"]
            )
        assert merged == [kept] and merged[0] is kept
        assert "cover no page" in caplog.text

    def test_the_earlier_window_wins_for_an_overlapping_page(self):
        """The overlap pages are window k's trailing pages and window k+1's
        leading pages. Window k saw everything before them; window k+1 sees only
        what follows. 'Does a new document start here?' is answered mostly by
        what came before, so window k's verdict is taken."""
        service = _service()
        merged = service._merge_window_segments(
            [
                [Segment(page_ids=["1", "2", "3"], doc_class="invoice")],
                [Segment(page_ids=["3", "4"], doc_class="receipt")],
            ],
            ["1", "2", "3", "4"],
        )
        # Page 3 keeps invoice from the first window.
        assert [(s.page_ids, s.doc_class) for s in merged] == [
            (["1", "2", "3"], "invoice"),
            (["4"], "receipt"),
        ]

    def test_a_boundary_inside_a_later_window_survives_the_merge(self):
        service = _service()
        merged = service._merge_window_segments(
            [
                [Segment(page_ids=["1", "2", "3"], doc_class="invoice")],
                [
                    Segment(page_ids=["3", "4"], doc_class="invoice"),
                    Segment(page_ids=["5", "6"], doc_class="invoice"),
                ],
            ],
            ["1", "2", "3", "4", "5", "6"],
        )
        # Same class throughout, so only the reported start at page 5 splits it.
        assert [s.page_ids for s in merged] == [["1", "2", "3", "4"], ["5", "6"]]

    def test_merged_segments_are_in_document_page_order(self):
        service = _service()
        merged = service._merge_window_segments(
            [
                [Segment(page_ids=["1", "2"], doc_class="invoice")],
                [Segment(page_ids=["2", "3"], doc_class="receipt")],
            ],
            ["1", "2", "3"],
        )
        assert merged[0].start_page == "1"
        assert merged[-1].end_page == "3"

    def test_the_merge_leaves_a_page_no_window_covered_for_placement(self):
        """The merge only folds what the windows reported; a page none of them
        covered is placed afterwards by ``_place_pages_no_segment_holds`` (#2037),
        which ``TestPagesTheModelPlacedInNoSegment`` exercises."""
        service = _service()
        merged = service._merge_window_segments(
            [
                [Segment(page_ids=["1"], doc_class="invoice")],
                [Segment(page_ids=["3"], doc_class="invoice")],
            ],
            ["1", "2", "3"],
        )
        covered = [pid for s in merged for pid in s.page_ids]
        assert covered == ["1", "3"]

    def test_overlapping_segments_in_one_call_keep_each_page_once(self, caplog):
        """#1654: one call reporting segments that share pages. The rule is the
        windowed one — the segment reported first keeps the page — so the
        answer does not depend on whether the packet was windowed."""
        import logging

        service = _service()
        with caplog.at_level(logging.WARNING):
            merged = service._merge_window_segments(
                [
                    [
                        Segment(page_ids=["1", "2", "3"], doc_class="invoice"),
                        Segment(page_ids=["3", "4"], doc_class="receipt"),
                        Segment(page_ids=["4"], doc_class="receipt"),
                    ]
                ],
                ["1", "2", "3", "4"],
            )
        assert [(s.page_ids, s.doc_class) for s in merged] == [
            (["1", "2", "3"], "invoice"),
            (["4"], "receipt"),
        ]
        assert "overlapping segments" in caplog.text

    def test_an_overlap_does_not_merge_two_documents_of_one_class(self):
        """The later segment lost its first page to an earlier segment of the
        same call, so its first remaining page still opens a document. Without
        that, the fold would join two invoices into one section silently."""
        service = _service()
        merged = service._merge_window_segments(
            [
                [
                    Segment(page_ids=["1", "2", "3"], doc_class="invoice"),
                    Segment(page_ids=["3", "4", "5", "6"], doc_class="invoice"),
                ]
            ],
            ["1", "2", "3", "4", "5", "6"],
        )
        assert [s.page_ids for s in merged] == [["1", "2", "3"], ["4", "5", "6"]]

    def test_an_unlabelled_splitting_overlap_keeps_its_boundary(self):
        """The splitting call returns no class, so every page folds under one
        label and only the boundary separates documents."""
        service = _service()
        merged = service._merge_window_segments(
            [[Segment(page_ids=["1", "2", "3"]), Segment(page_ids=["3", "4"])]],
            ["1", "2", "3", "4"],
        )
        assert [s.page_ids for s in merged] == [["1", "2", "3"], ["4"]]

    def test_a_segment_resuming_after_a_claimed_run_opens_a_document(self):
        service = _service()
        merged = service._merge_window_segments(
            [
                [
                    Segment(page_ids=["2", "3"], doc_class="invoice"),
                    Segment(page_ids=["1", "2", "3", "4", "5"], doc_class="invoice"),
                ]
            ],
            ["1", "2", "3", "4", "5"],
        )
        assert [s.page_ids for s in merged] == [["1"], ["2", "3"], ["4", "5"]]

    def test_a_leading_overlap_lost_to_an_earlier_window_still_continues(self):
        """Across windows the leading overlap is the earlier window's, and the
        pages after it continue that window's document — unchanged."""
        service = _service()
        merged = service._merge_window_segments(
            [
                [Segment(page_ids=["1", "2", "3"], doc_class="invoice")],
                [Segment(page_ids=["3", "4", "5"], doc_class="invoice")],
            ],
            ["1", "2", "3", "4", "5"],
        )
        assert [s.page_ids for s in merged] == [["1", "2", "3", "4", "5"]]

    def test_candidates_survive_where_a_segment_is_one_reported_segment(self):
        service = _service()
        ranked = [{"class": "invoice", "probability": 0.9}]
        other = [{"class": "receipt", "probability": 0.8}]
        merged = service._merge_window_segments(
            [
                [
                    Segment(
                        page_ids=["1", "2"], doc_class="invoice", candidates=ranked
                    ),
                    Segment(page_ids=["2", "3"], doc_class="receipt", candidates=other),
                ]
            ],
            ["1", "2", "3"],
        )
        assert [(s.page_ids, s.candidates) for s in merged] == [
            (["1", "2"], ranked),
            (["3"], other),
        ]

    @staticmethod
    def _segments(*ranges: tuple, doc_class: Optional[str] = "invoice") -> list:
        return [
            Segment(
                page_ids=[str(p) for p in range(first, last + 1)],
                doc_class=doc_class,
            )
            for first, last in ranges
        ]

    def test_nested_suffix_segments_each_keep_their_document(self):
        """#2389: a reply listing 1-6, 2-6, ..., 6-6 reported a start on every
        page. Claimed in reply order, 1-6 took every page and the five starts
        nested inside it were dropped, folding six documents into one."""
        service = _service()
        pages = [str(p) for p in range(1, 7)]
        merged = service._merge_window_segments(
            [self._segments(*[(first, 6) for first in range(1, 7)])], pages
        )
        assert [s.page_ids for s in merged] == [[p] for p in pages]

    def test_a_whole_packet_segment_does_not_swallow_the_documents_inside_it(self):
        service = _service()
        pages = ["1", "2", "3", "4"]
        merged = service._merge_window_segments(
            [self._segments((1, 4), (2, 2), (3, 3), (4, 4))], pages
        )
        assert [s.page_ids for s in merged] == [["1"], ["2"], ["3"], ["4"]]

    def test_a_nested_reply_gives_the_same_documents_in_either_order(self):
        """The same two segments, listed wide-first and nested-first, describe
        the same packet and must give the same sections."""
        service = _service()
        pages = ["1", "2", "3", "4", "5"]
        wide, inner = self._segments((1, 5), (2, 3))
        wide_first = service._merge_window_segments([[wide, inner]], pages)
        inner_first = service._merge_window_segments([[inner, wide]], pages)
        assert [s.page_ids for s in wide_first] == [["1"], ["2", "3"], ["4", "5"]]
        assert [s.page_ids for s in inner_first] == [s.page_ids for s in wide_first]

    def test_a_nested_segment_of_another_class_splits_the_enclosing_one(self):
        service = _service()
        (outer,) = self._segments((1, 5))
        (inner,) = self._segments((3, 3), doc_class="receipt")
        merged = service._merge_window_segments(
            [[outer, inner]], ["1", "2", "3", "4", "5"]
        )
        assert [(s.page_ids, s.doc_class) for s in merged] == [
            (["1", "2"], "invoice"),
            (["3"], "receipt"),
            (["4", "5"], "invoice"),
        ]

    def test_the_smallest_nested_segment_claims_first(self):
        """2-4 is inside 1-5 and 3-3 is inside both; 3-3 keeps page 3, 2-4 the
        pages around it, and 1-5 what is left."""
        service = _service()
        (outer,) = self._segments((1, 5))
        (middle,) = self._segments((2, 4), doc_class="receipt")
        (inner,) = self._segments((3, 3))
        merged = service._merge_window_segments(
            [[outer, middle, inner]], ["1", "2", "3", "4", "5"]
        )
        assert [(s.page_ids, s.doc_class) for s in merged] == [
            (["1"], "invoice"),
            (["2"], "receipt"),
            (["3"], "invoice"),
            (["4"], "receipt"),
            (["5"], "invoice"),
        ]

    def test_a_nested_segment_claims_ahead_of_its_enclosers_only(self):
        """3-4 lies inside 2-5 only. It claims before 2-5, but 1-3 shares page
        3 with it without enclosing it, so 1-3, reported first, keeps page 3."""
        service = _service()
        (first,) = self._segments((1, 3))
        (outer,) = self._segments((2, 5), doc_class="receipt")
        (inner,) = self._segments((3, 4))
        merged = service._merge_window_segments(
            [[first, outer, inner]], ["1", "2", "3", "4", "5"]
        )
        assert [(s.page_ids, s.doc_class) for s in merged] == [
            (["1", "2", "3"], "invoice"),
            (["4"], "invoice"),
            (["5"], "receipt"),
        ]

    def test_nested_siblings_that_overlap_keep_reply_order(self):
        """2-3 and 3-4 are both inside 1-4 and share page 3; between the two
        the one reported first keeps it."""
        service = _service()
        (outer,) = self._segments((1, 4))
        (left,) = self._segments((2, 3), doc_class="receipt")
        (right,) = self._segments((3, 4))
        merged = service._merge_window_segments(
            [[outer, left, right]], ["1", "2", "3", "4"]
        )
        assert [(s.page_ids, s.doc_class) for s in merged] == [
            (["1"], "invoice"),
            (["2", "3"], "receipt"),
            (["4"], "invoice"),
        ]

    def test_a_partial_overlap_does_not_depend_on_where_a_nested_segment_sits(self):
        """1-4 and 4-6 only share page 4, which 1-4 reported first. 2-2 lies
        inside 1-4; wherever the reply lists it, page 4 stays with 1-4."""
        service = _service()
        (outer,) = self._segments((1, 4))
        (inner,) = self._segments((2, 2), doc_class="receipt")
        (later,) = self._segments((4, 6), doc_class="receipt")
        pages = ["1", "2", "3", "4", "5", "6"]
        expected = [
            (["1"], "invoice"),
            (["2"], "receipt"),
            (["3", "4"], "invoice"),
            (["5", "6"], "receipt"),
        ]
        for reply in ([outer, inner, later], [outer, later, inner]):
            merged = service._merge_window_segments([reply], pages)
            assert [(s.page_ids, s.doc_class) for s in merged] == expected

    def test_a_page_goes_to_the_innermost_segment_then_the_first_reported(self):
        """1-5, 5-7 and 4-5 cover page 5. 4-5 lies inside 1-5, so 1-5 is set
        aside there; of 5-7 and 4-5, which only overlap, 5-7 was reported first.
        No order of whole segments gives this, which is why it is per page."""
        service = _service()
        (wide,) = self._segments((1, 5))
        (right,) = self._segments((5, 7), doc_class="receipt")
        (inner,) = self._segments((4, 5))
        merged = service._merge_window_segments(
            [[wide, right, inner]], [str(p) for p in range(1, 8)]
        )
        assert [(s.page_ids, s.doc_class) for s in merged] == [
            (["1", "2", "3"], "invoice"),
            (["4"], "invoice"),
            (["5", "6", "7"], "receipt"),
        ]

    def test_two_segments_over_the_same_pages_are_not_nested(self):
        """Strictly inside, not equal: two 3-4 segments are not nested in each
        other, so neither claims ahead of 1-3 and page 3 stays with the segment
        reported first."""
        service = _service()
        merged = service._merge_window_segments(
            [
                self._segments((1, 3))
                + self._segments((3, 4), (3, 4), doc_class="receipt")
            ],
            ["1", "2", "3", "4"],
        )
        assert [(s.page_ids, s.doc_class) for s in merged] == [
            (["1", "2", "3"], "invoice"),
            (["4"], "receipt"),
        ]

    def test_nesting_is_judged_within_one_call_not_across_windows(self):
        """A later window's segment lying inside an earlier window's is not
        nested in this sense: the earlier window still wins its pages."""
        service = _service()
        merged = service._merge_window_segments(
            [
                self._segments((1, 4)),
                self._segments((3, 4), doc_class="receipt")
                + self._segments((5, 6), doc_class="receipt"),
            ],
            ["1", "2", "3", "4", "5", "6"],
        )
        assert [(s.page_ids, s.doc_class) for s in merged] == [
            (["1", "2", "3", "4"], "invoice"),
            (["5", "6"], "receipt"),
        ]

    def test_one_call_and_two_windows_resolve_an_overlap_the_same_way(self):
        """The same page claims, delivered as one call or split across two
        windows, produce the same segments."""
        service = _service()
        first = Segment(page_ids=["1", "2", "3"], doc_class="invoice")
        second = Segment(page_ids=["2", "3", "4"], doc_class="receipt")
        one_call = service._merge_window_segments(
            [[first, second]], ["1", "2", "3", "4"]
        )
        two_windows = service._merge_window_segments(
            [[first], [second]], ["1", "2", "3", "4"]
        )
        assert [(s.page_ids, s.doc_class) for s in one_call] == [
            (s.page_ids, s.doc_class) for s in two_windows
        ]

    def test_a_segment_confidence_survives_the_merge(self):
        service = _service()
        merged = service._merge_window_segments(
            [
                [Segment(page_ids=["1", "2"], doc_class="invoice", confidence=0.8)],
                [Segment(page_ids=["3"], doc_class="receipt", confidence=0.6)],
            ],
            ["1", "2", "3"],
        )
        assert [s.confidence for s in merged] == [0.8, 0.6]


# --------------------------------------------------------------------------
# Request content
# --------------------------------------------------------------------------


@pytest.mark.unit
class TestPacketRequestContent:
    def test_the_packet_call_sends_page_images(self):
        """The capability the old holistic path did not have at all: it sent one
        text block and nothing else."""
        service = _service()
        document = _document(3)
        with (
            patch("idp_common.s3.get_text_content", return_value="page text"),
            patch("idp_common.image.prepare_image", return_value=_png()),
            patch.object(service, "_invoke_bedrock_model") as invoke,
        ):
            invoke.return_value = _bedrock_reply(
                [{"ordinal_start_page": 1, "ordinal_end_page": 3, "type": "invoice"}]
            )
            service.packet_classify_document(document)
            content = invoke.call_args.kwargs["content"]

        assert sum(1 for block in content if "image" in block) == 3

    def test_each_image_is_labelled_with_its_ordinal(self):
        """The model is asked for page RANGES, so it has to be able to say which
        image it is looking at. Unlabelled images in a 20-page request leave it
        counting attachments, and a miscount shifts every boundary."""
        service = _service()
        document = _document(2)
        with (
            patch("idp_common.s3.get_text_content", return_value="page text"),
            patch("idp_common.image.prepare_image", return_value=_png()),
            patch.object(service, "_invoke_bedrock_model") as invoke,
        ):
            invoke.return_value = _bedrock_reply(
                [{"ordinal_start_page": 1, "ordinal_end_page": 2, "type": "invoice"}]
            )
            service.packet_classify_document(document)
            text = "".join(
                block["text"]
                for block in invoke.call_args.kwargs["content"]
                if "text" in block
            )
        assert "<page-number>1</page-number> (document page 1)" in text
        assert "<page-number>2</page-number> (document page 2)" in text

    def test_images_off_sends_none_and_loads_none(self):
        service = _service(modality={"images": False})
        document = _document(3)
        with (
            patch("idp_common.s3.get_text_content", return_value="page text"),
            patch("idp_common.image.prepare_image") as prepare,
            patch.object(service, "_invoke_bedrock_model") as invoke,
        ):
            invoke.return_value = _bedrock_reply(
                [{"ordinal_start_page": 1, "ordinal_end_page": 3, "type": "invoice"}]
            )
            service.packet_classify_document(document)
            content = invoke.call_args.kwargs["content"]
        prepare.assert_not_called()
        assert not any("image" in block for block in content)

    def test_the_packet_call_substitutes_few_shot_examples(self):
        """The same defect the context path had: the placeholder reached the
        model as a literal string and every configured example was dropped."""
        service = _service(classes=_classes("invoice", "receipt", examples=True))
        document = _document(1)
        with (
            patch("idp_common.s3.get_text_content", return_value="page text"),
            patch("idp_common.image.prepare_image", return_value=_png()),
            patch.object(service, "_invoke_bedrock_model") as invoke,
        ):
            invoke.return_value = _bedrock_reply(
                [{"ordinal_start_page": 1, "ordinal_end_page": 1, "type": "invoice"}]
            )
            service.packet_classify_document(document)
            text = "".join(
                block["text"]
                for block in invoke.call_args.kwargs["content"]
                if "text" in block
            )
        assert "{FEW_SHOT_EXAMPLES}" not in text
        assert "A invoice looks like this." in text

    def test_the_per_page_text_is_labelled_by_ordinal_and_page_id(self):
        service = _service()
        rendered = service._format_paged_text({"6": "six", "7": "seven"}, ["6", "7"])
        assert "<page-number>1</page-number> (document page 6)" in rendered
        assert "<page-number>2</page-number> (document page 7)" in rendered
        assert "six" in rendered and "seven" in rendered

    def test_a_page_with_no_text_renders_the_placeholder(self):
        service = _service()
        rendered = service._format_paged_text({}, ["1"])
        assert "[No text content for page 1]" in rendered


# --------------------------------------------------------------------------
# End to end
# --------------------------------------------------------------------------


@pytest.mark.unit
class TestPacketClassifyDocument:
    def test_one_window_produces_sections_from_the_models_segments(self):
        service = _service()
        document = _document(4)
        with (
            patch("idp_common.s3.get_text_content", return_value="page text"),
            patch("idp_common.image.prepare_image", return_value=_png()),
            patch.object(service, "_invoke_bedrock_model") as invoke,
        ):
            invoke.return_value = _bedrock_reply(
                [
                    {
                        "ordinal_start_page": 1,
                        "ordinal_end_page": 2,
                        "type": "invoice",
                    },
                    {
                        "ordinal_start_page": 3,
                        "ordinal_end_page": 4,
                        "type": "receipt",
                    },
                ]
            )
            result = service.packet_classify_document(document)

        assert invoke.call_count == 1
        assert [s.page_ids for s in result.sections] == [["1", "2"], ["3", "4"]]
        assert [s.classification for s in result.sections] == ["invoice", "receipt"]

    def test_overlapping_segments_never_put_a_page_in_two_sections(self):
        """#1654, through the real parse and section builder: a wide segment
        followed by narrower ones covering some of the same pages. 2-2 lies
        inside 1-3, so it keeps page 2 and 1-3 resumes after it (#2389); 3-4
        only overlaps 1-3, so page 3 stays with the segment reported first."""
        service = _service()
        document = _document(4)
        with (
            patch("idp_common.s3.get_text_content", return_value="page text"),
            patch("idp_common.image.prepare_image", return_value=_png()),
            patch.object(service, "_invoke_bedrock_model") as invoke,
        ):
            invoke.return_value = _bedrock_reply(
                [
                    {"ordinal_start_page": 1, "ordinal_end_page": 3, "type": "invoice"},
                    {"ordinal_start_page": 2, "ordinal_end_page": 2, "type": "receipt"},
                    {"ordinal_start_page": 3, "ordinal_end_page": 4, "type": "receipt"},
                ]
            )
            result = service.packet_classify_document(document)

        placed = [pid for s in result.sections for pid in s.page_ids]
        assert sorted(placed) == ["1", "2", "3", "4"]
        assert [(s.page_ids, s.classification) for s in result.sections] == [
            (["1"], "invoice"),
            (["2"], "receipt"),
            (["3"], "invoice"),
            (["4"], "receipt"),
        ]

    def test_nested_segments_each_become_a_section(self):
        """#2389, through the real parse and section builder: a whole-packet
        segment listed before the documents inside it."""
        service = _service()
        document = _document(4)
        reply = [{"ordinal_start_page": 1, "ordinal_end_page": 4, "type": "invoice"}]
        reply += [
            {"ordinal_start_page": n, "ordinal_end_page": n, "type": "invoice"}
            for n in (2, 3, 4)
        ]
        with (
            patch("idp_common.s3.get_text_content", return_value="page text"),
            patch("idp_common.image.prepare_image", return_value=_png()),
            patch.object(service, "_invoke_bedrock_model") as invoke,
        ):
            invoke.return_value = _bedrock_reply(reply)
            result = service.packet_classify_document(document)

        assert invoke.call_count == 1
        assert [s.page_ids for s in result.sections] == [["1"], ["2"], ["3"], ["4"]]

    def test_a_long_packet_makes_one_call_per_window_and_merges(self):
        service = _service(packet={"window_pages": "4", "overlap_pages": "1"})
        document = _document(8)

        # Windows: [1-4], [4-7], [7-8].
        replies = [
            _bedrock_reply(
                [{"ordinal_start_page": 1, "ordinal_end_page": 4, "type": "invoice"}]
            ),
            _bedrock_reply(
                [
                    {
                        "ordinal_start_page": 1,
                        "ordinal_end_page": 1,
                        "type": "invoice",
                    },
                    {
                        "ordinal_start_page": 2,
                        "ordinal_end_page": 4,
                        "type": "receipt",
                    },
                ]
            ),
            _bedrock_reply(
                [{"ordinal_start_page": 1, "ordinal_end_page": 2, "type": "receipt"}]
            ),
        ]
        with (
            patch("idp_common.s3.get_text_content", return_value="page text"),
            patch("idp_common.image.prepare_image", return_value=_png()),
            patch.object(
                service, "_invoke_bedrock_model", side_effect=replies
            ) as invoke,
        ):
            result = service.packet_classify_document(document)

        assert invoke.call_count == 3
        assert [s.page_ids for s in result.sections] == [
            ["1", "2", "3", "4"],
            ["5", "6", "7", "8"],
        ]
        assert [s.classification for s in result.sections] == ["invoice", "receipt"]

    def test_metering_is_accumulated_across_windows(self):
        service = _service(packet={"window_pages": "2", "overlap_pages": "0"})
        document = _document(4)
        reply = _bedrock_reply(
            [{"ordinal_start_page": 1, "ordinal_end_page": 2, "type": "invoice"}]
        )
        with (
            patch("idp_common.s3.get_text_content", return_value="page text"),
            patch("idp_common.image.prepare_image", return_value=_png()),
            patch.object(service, "_invoke_bedrock_model", return_value=reply),
        ):
            result = service.packet_classify_document(document)

        assert result.metering["Classification/bedrock/nova"]["inputTokens"] == 200

    def test_one_window_failing_does_not_discard_the_others(self):
        """On a long packet that would turn a transient throttle into a total
        loss of the document's boundaries."""
        service = _service(packet={"window_pages": "2", "overlap_pages": "0"})
        document = _document(4)
        replies = [
            _bedrock_reply(
                [{"ordinal_start_page": 1, "ordinal_end_page": 2, "type": "invoice"}]
            ),
            RuntimeError("throttled"),
        ]
        with (
            patch("idp_common.s3.get_text_content", return_value="page text"),
            patch("idp_common.image.prepare_image", return_value=_png()),
            patch.object(service, "_invoke_bedrock_model", side_effect=replies),
        ):
            result = service.packet_classify_document(document)

        assert [s.page_ids for s in result.sections] == [["1", "2"]]
        assert any("throttled" in e for e in result.errors)

    def test_every_window_failing_fails_the_document_with_the_reasons(self):
        service = _service(packet={"window_pages": "2", "overlap_pages": "0"})
        document = _document(4)
        with (
            patch("idp_common.s3.get_text_content", return_value="page text"),
            patch("idp_common.image.prepare_image", return_value=_png()),
            patch.object(
                service,
                "_invoke_bedrock_model",
                side_effect=RuntimeError("throttled"),
            ),
        ):
            result = service.packet_classify_document(document)

        assert any("produced no segments" in e for e in result.errors)

    def test_the_deprecated_alias_still_works(self):
        """``holistic_classify_document`` is a public method name that notebooks
        and external callers use."""
        service = _service()
        document = _document(1)
        with (
            patch("idp_common.s3.get_text_content", return_value="page text"),
            patch("idp_common.image.prepare_image", return_value=_png()),
            patch.object(service, "_invoke_bedrock_model") as invoke,
        ):
            invoke.return_value = _bedrock_reply(
                [{"ordinal_start_page": 1, "ordinal_end_page": 1, "type": "invoice"}]
            )
            result = service.holistic_classify_document(document)
        assert result.sections[0].classification == "invoice"

    def test_classify_document_dispatches_on_granularity(self):
        service = _service(granularity="packet")
        document = _document(2)
        with (
            patch("idp_common.s3.get_text_content", return_value="page text"),
            patch("idp_common.image.prepare_image", return_value=_png()),
            patch.object(service, "_invoke_bedrock_model") as invoke,
            patch.object(service, "classify_page") as page_call,
        ):
            invoke.return_value = _bedrock_reply(
                [{"ordinal_start_page": 1, "ordinal_end_page": 2, "type": "invoice"}]
            )
            service.classify_document(document)
        page_call.assert_not_called()
        assert invoke.call_count == 1

    def test_a_single_class_configuration_still_skips_the_backend(self):
        service = _service(classes=_classes("invoice"), sectionSplitting="disabled")
        with patch.object(service, "_invoke_bedrock_model") as invoke:
            result = service.packet_classify_document(_document(3))
        invoke.assert_not_called()
        assert result.sections[0].classification == "invoice"

    def test_a_document_with_no_pages_fails_cleanly(self):
        service = _service()
        result = service.packet_classify_document(
            Document(id="d", input_key="d.pdf", pages={})
        )
        assert any("no pages" in e for e in result.errors)


# --------------------------------------------------------------------------
# The OCR-none trap
@pytest.mark.unit
class TestAWindowTooLargeForTheModelIsSplit:
    """#1676: ``window_pages`` is a page count, so a window under it can still
    exceed the model's input once its page images are attached. Such a window
    is split and retried rather than failing the document.

    The fake sits under ``_invoke_bedrock_model`` (at ``bedrock.invoke_model``)
    so the production wrapper, including its error annotation, is on the path,
    and it refuses with the real botocore exception shape and Bedrock wording.
    """

    LIMIT = 4  # page images one request may carry before the fake refuses
    #: What the fake says when it refuses. Overridden by the image-count subclass.
    REFUSAL_MESSAGE = "Input is too long for requested model."
    REFUSAL_CODE = "ValidationException"
    # Ground truth the fake answers from: pages 1-6 are one invoice, 7 onwards one
    # receipt. Each call reports a segment per document it can see.
    TRUTH = {str(p): ("invoice" if p <= 6 else "receipt") for p in range(1, 21)}

    def _fake_bedrock(
        self, calls: List[List[str]], limit: Optional[int] = None, refuse=None
    ):
        import re

        from botocore.exceptions import ClientError

        limit = self.LIMIT if limit is None else limit

        def invoke_model(**kwargs):
            content = kwargs["content"]
            text = "".join(
                block.get("text", "") for block in content if isinstance(block, dict)
            )
            # Each page is named in its text block and again in its image label.
            page_ids = list(dict.fromkeys(re.findall(r"\(document page (\d+)\)", text)))
            calls.append(page_ids)
            images = sum(1 for block in content if "image" in block)
            if refuse(page_ids) if refuse else images > limit:
                raise ClientError(
                    {
                        "Error": {
                            "Code": self.REFUSAL_CODE,
                            "Message": self.REFUSAL_MESSAGE,
                        }
                    },
                    "Converse",
                )
            segments: List[Dict[str, Any]] = []
            for ordinal, page_id in enumerate(page_ids, start=1):
                doc_class = self.TRUTH[page_id]
                if segments and segments[-1]["type"] == doc_class:
                    segments[-1]["ordinal_end_page"] = ordinal
                else:
                    segments.append(
                        {
                            "ordinal_start_page": ordinal,
                            "ordinal_end_page": ordinal,
                            "type": doc_class,
                        }
                    )
            return _bedrock_reply(segments)

        return invoke_model

    def _run(
        self,
        *,
        pages: int = 10,
        limit: Optional[int] = None,
        refuse=None,
        calls: Optional[List[List[str]]] = None,
        **packet,
    ):
        service = _service(
            packet={"window_pages": "20", "overlap_pages": "1", **packet},
            modality={"images": True},
        )
        document = _document(pages)
        # Passed in by a caller that needs the calls when the run raises.
        calls = [] if calls is None else calls
        with (
            patch("idp_common.s3.get_text_content", return_value="page text"),
            patch("idp_common.image.prepare_image", return_value=_png()),
            patch(
                "idp_common.bedrock.invoke_model",
                side_effect=self._fake_bedrock(calls, limit, refuse),
            ),
        ):
            result = service.packet_classify_document(document)
        return result, calls

    def _run_with(self, message: str, code: str = "ValidationException"):
        self.REFUSAL_MESSAGE, self.REFUSAL_CODE = message, code
        return self._run()

    def test_the_document_is_classified_instead_of_failed(self):
        result, calls = self._run()

        assert result.status != Status.FAILED
        assert result.errors == []
        assert [(s.page_ids, s.classification) for s in result.sections] == [
            (["1", "2", "3", "4", "5", "6"], "invoice"),
            (["7", "8", "9", "10"], "receipt"),
        ]
        # The first call was the whole 10-page window, refused.
        assert calls[0] == [str(p) for p in range(1, 11)]
        assert len(calls) > 1

    def test_every_page_lands_in_exactly_one_section(self):
        result, _ = self._run()
        placed = [pid for s in result.sections for pid in s.page_ids]
        assert sorted(placed, key=int) == [str(p) for p in range(1, 11)]

    def test_the_halves_repeat_the_overlap_pages_as_context(self):
        _, calls = self._run(overlap_pages="1")
        # 10 -> [1-5] refused -> [1-2] ok, [2-5] ok ; [5-10] refused -> ...
        assert calls[1] == ["1", "2", "3", "4", "5"]
        assert calls[2] == ["1", "2"]
        assert calls[3] == ["2", "3", "4", "5"]
        assert calls[4] == ["5", "6", "7", "8", "9", "10"]

    def test_a_single_page_that_does_not_fit_is_reported_not_retried_forever(self):
        result, calls = self._run(pages=3, limit=0)

        assert result.status == Status.FAILED
        # Every call is refused. Splitting stops at one page, and each one-page
        # window is reported once rather than retried.
        assert calls == [["1", "2", "3"], ["1"], ["2", "3"], ["2"], ["3"]]
        refused = [e for e in result.errors if e.startswith("Packet window")]
        assert [e.split("(pages ")[1].split(")")[0] for e in refused] == [
            "1-1",
            "2-2",
            "3-3",
        ]

    def test_a_split_that_does_not_shrink_is_not_retried(self):
        """The loop checks termination itself instead of trusting the helper.
        The fake gives up with a non-overflow error after a few calls, so a
        missing check fails this test instead of looping forever."""
        from botocore.exceptions import ClientError

        service = _service(packet={"window_pages": "20"}, modality={"images": True})
        calls = []

        def invoke_model(**kwargs):
            calls.append(1)
            if len(calls) > 5:
                raise RuntimeError("runaway retry loop")
            raise ClientError(
                {
                    "Error": {
                        "Code": "ValidationException",
                        "Message": "Input is too long for requested model.",
                    }
                },
                "Converse",
            )

        with (
            patch("idp_common.s3.get_text_content", return_value="page text"),
            patch("idp_common.image.prepare_image", return_value=_png()),
            patch("idp_common.bedrock.invoke_model", side_effect=invoke_model),
            patch.object(
                service,
                "_split_overflowing_window",
                # Distinct from the window, so the de-duplication cannot hide
                # a missing guard; the first half shrinks and the second does
                # not, so a guard that accepts either half shrinking fails too.
                side_effect=lambda ids: (ids[:1], ids[1:] + ids[:1]),
            ),
        ):
            result = service.packet_classify_document(_document(4))

        assert len(calls) == 1
        assert result.status == Status.FAILED

    def test_a_re_prompt_failing_for_another_reason_still_raises(self, monkeypatch):
        """Only an overflowing re-prompt keeps the first answer; a throttle on
        the re-prompt fails the window as it always did."""
        service = _service(packet={"window_pages": "20"})
        bad = {"ordinal_start_page": 1, "ordinal_end_page": 2, "type": "po"}
        replies = [_segments_reply(bad), RuntimeError("ThrottlingException")]

        def invoke(*, content, config):
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

        monkeypatch.setattr(service, "_invoke_bedrock_model", invoke)
        with patch("idp_common.s3.get_text_content", return_value="page text"):
            merged, _, errors = service._packet_segments(_document(2))

        assert merged == []
        assert any("ThrottlingException" in e for e in errors)

    def test_window_pages_zero_is_never_split(self):
        """``0`` asks for one call over the whole packet and documents that it
        fails outright rather than degrading, so it keeps doing exactly that."""
        result, calls = self._run(window_pages="0")

        assert result.status == Status.FAILED
        assert calls == [[str(p) for p in range(1, 11)]]

    def test_a_model_that_refuses_everything_costs_a_bounded_number_of_calls(self):
        """Every request refused, down to single pages: the calls made for
        split windows stop at twice the page count, and the rest are reported."""
        result, calls = self._run(pages=20, refuse=lambda ids: True, overlap_pages="2")

        assert len(calls) == 1 + 2 * 20
        assert result.status == Status.FAILED
        assert any("used all 40 calls allowed" in e for e in result.errors)

    def test_no_window_is_requested_twice(self):
        """The overlap makes neighbouring halves produce the same smaller
        window; it is requested once."""
        _, calls = self._run(pages=20, refuse=lambda ids: "7" in ids, overlap_pages="2")
        assert len({tuple(c) for c in calls}) == len(calls)

    def test_one_page_too_large_on_its_own_fails_only_that_page(self):
        result, calls = self._run(
            pages=20, refuse=lambda ids: "7" in ids, overlap_pages="2"
        )

        window_errors = [e for e in result.errors if e.startswith("Packet window")]
        assert len(window_errors) == 1 and "(pages 7-7)" in window_errors[0]
        placed = sorted((pid for s in result.sections for pid in s.page_ids), key=int)
        assert placed == [str(p) for p in range(1, 21) if p != 7]
        assert len(calls) <= 1 + 2 * 20

    def test_a_re_prompt_that_overflows_keeps_the_first_answer_and_its_metering(
        self, monkeypatch, caplog
    ):
        """The class-validation re-prompt is longer than the first request, so
        it can be the one refused. The first answer's billed tokens stay in the
        metering, its invalid segment gets the fallback, and the window is not
        split over a request the model already answered."""
        from botocore.exceptions import ClientError

        service = _service(packet={"window_pages": "20"})
        bad = {"ordinal_start_page": 1, "ordinal_end_page": 2, "type": "po"}
        replies = [
            {**_segments_reply(bad), "metering": {"m": {"inputTokens": 700}}},
            ClientError(
                {
                    "Error": {
                        "Code": "ValidationException",
                        "Message": "Input is too long for requested model.",
                    }
                },
                "Converse",
            ),
        ]
        invoked = []

        def invoke(*, content, config):
            invoked.append(1)
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

        monkeypatch.setattr(service, "_invoke_bedrock_model", invoke)
        with patch("idp_common.s3.get_text_content", return_value="page text"):
            merged, metering, errors = service._packet_segments(_document(2))

        assert len(invoked) == 2
        assert [(s.page_ids, s.doc_class) for s in merged] == [
            (["1", "2"], "unclassified")
        ]
        assert metering == {"m": {"inputTokens": 700}}
        assert errors == []
        # The fallback line counts the answers actually received.
        assert "invalid class(es) after 1 attempt(s)" in caplog.text

    def test_another_error_is_not_split(self):
        service = _service(packet={"window_pages": "20"}, modality={"images": True})
        document = _document(6)
        with (
            patch("idp_common.s3.get_text_content", return_value="page text"),
            patch("idp_common.image.prepare_image", return_value=_png()),
            patch(
                "idp_common.bedrock.invoke_model",
                side_effect=RuntimeError("ThrottlingException: slow down"),
            ) as invoke,
        ):
            result = service.packet_classify_document(document)

        assert invoke.call_count == 1
        assert result.status == Status.FAILED

    @pytest.mark.parametrize("overlap", [0, 1, 2, 5, 19])
    def test_splitting_always_shrinks_and_covers_the_window(self, overlap):
        service = _service(packet={"window_pages": "20", "overlap_pages": "0"})
        service._page_input().packet.overlap_pages = overlap
        for total in range(2, 31):
            window = [str(p) for p in range(1, total + 1)]
            first, second = service._split_overflowing_window(window)
            assert 0 < len(first) < total
            assert 0 < len(second) < total
            assert first[0] == window[0] and second[-1] == window[-1]
            assert set(first) | set(second) == set(window)
            # Each split must shrink by a fraction of the window, not by one
            # page, or the number of calls grows far faster than the pages.
            if total >= 8:
                assert len(second) <= 3 * total // 4 + 1, (total, overlap)
        assert service._split_overflowing_window(["1"]) is None


@pytest.mark.unit
class TestAWindowWithTooManyImagesIsSplit(TestAWindowTooLargeForTheModelIsSplit):
    """#1705: the Converse API limits how many images one message may carry, so
    with page images on a window can be refused for its image count however few
    tokens it holds — a rejection worded as an image rejection, not as an input
    overflow, which the split used not to recognise. Halving the window fixes
    that refusal exactly as it fixes an overflow.

    The inherited tests re-run with the image-count wording. Only those whose
    first call is refused and split actually depend on it (the classified
    document, the halves, the single page, the bounded and refused-page cases);
    the rest pass with or without the feature and are inherited for the bounds
    they pin, not as coverage of it. The wording itself is the one
    ``is_image_request_rejection`` records; the refusals Bedrock actually returns
    are pinned verbatim in ``MEASURED_IMAGE_COUNT_REFUSALS`` below."""

    REFUSAL_MESSAGE = "too many images in request"


#: What Bedrock Converse returned, verbatim, for a request over the model's
#: images-per-request cap (measured 2026-11-01 with 101 and 1001 small images).
#: The two Claude families word the same limit differently, so both are pinned.
#: Nova 2 Lite accepted 1001 images, and Nova Pro refused that many as an input
#: token overflow, which the split already handled.
MEASURED_IMAGE_COUNT_REFUSALS = (
    # Claude Sonnet 4.5 (limit 100) and Sonnet 4.6 (limit 600).
    "An error occurred (ValidationException) when calling the Converse operation "
    "(reached max retries: 0): The model returned the following errors: too many "
    "images and documents: 101 + 0 > 100",
    # Claude Haiku 4.5 (limit 100).
    "An error occurred (ValidationException) when calling the Converse operation "
    "(reached max retries: 0): The model returned the following errors: Too much "
    "media: 0 document pages + 101 images > 100",
)


@pytest.mark.unit
class TestOnlyARefusalAboutImageCountIsSplit:
    """The split is for refusals a smaller request fixes. These are judged
    through the shared matchers in ``bedrock_utils``, the ones extraction uses."""

    @pytest.mark.parametrize(
        "message",
        [
            "too many images in request",
            "image exceed max allowed size for many-image requests: 2000 pixels",
            *MEASURED_IMAGE_COUNT_REFUSALS,
        ],
    )
    def test_a_count_dependent_rejection_is_split(self, message):
        _, calls = TestAWindowWithTooManyImagesIsSplit()._run_with(message)
        assert len(calls) > 1

    @pytest.mark.parametrize(
        ("code", "message"),
        [
            # One image too large on its own: no window is small enough.
            ("ValidationException", "image exceeds maximum size of 5 MB"),
            ("ValidationException", "image dimensions exceed 8000 pixels"),
        ],
    )
    def test_any_other_image_error_is_not_split(self, code, message):
        _, calls = TestAWindowWithTooManyImagesIsSplit()._run_with(message, code=code)
        assert len(calls) == 1

    def test_a_throttle_that_mentions_images_is_not_split(self):
        """A throttle is transient, so it fails the classification step for the
        state machine to retry (#2034) rather than being split into smaller
        windows that the same limit would throttle."""
        runner = TestAWindowWithTooManyImagesIsSplit()
        runner.REFUSAL_CODE = "ThrottlingException"
        runner.REFUSAL_MESSAGE = "Rate exceeded: too many images in flight"
        calls: List[List[str]] = []
        with pytest.raises(TransientError):
            runner._run(calls=calls)
        assert len(calls) == 1


# --------------------------------------------------------------------------


@pytest.mark.unit
class TestPacketTextUnavailable:
    """A packet call with no OCR text anywhere used to send every page as the
    literal string ``[No text content for page N]`` and return a confident class
    derived from nothing — a document that completes green with fabricated
    boundaries, which is worse than a failure because nothing downstream can
    tell it apart from a real one."""

    # Under a real OCR backend, a packet whose every page was read and is blank
    # completes instead; see test_blank_packet_document.py.

    def test_no_text_anywhere_with_a_text_only_prompt_fails(self):
        service = _service(packet={"task_prompt": "text only {DOCUMENT_TEXT}"})
        service.config.ocr.backend = "none"
        document = _document(3, with_images=False)
        with patch.object(service, "_invoke_bedrock_model") as invoke:
            result = service.packet_classify_document(document)
        invoke.assert_not_called()
        assert any("no text to classify" in e for e in result.errors)
        assert any("ocr backend of 'none'" in e.lower() for e in result.errors)

    def test_the_message_names_both_remedies(self):
        service = _service(packet={"task_prompt": "text only {DOCUMENT_TEXT}"})
        service.config.ocr.backend = "none"
        result = service.packet_classify_document(_document(1, with_images=False))
        message = " ".join(result.errors)
        assert "OCR backend" in message
        assert "images" in message

    def test_no_text_but_images_on_proceeds(self):
        """A packet call with images and no OCR is a legitimate image-only
        configuration, not the trap."""
        service = _service(modality={"images": True})
        document = _document(2)
        with (
            patch("idp_common.s3.get_text_content", side_effect=Exception("no ocr")),
            patch("idp_common.image.prepare_image", return_value=_png()),
            patch.object(service, "_invoke_bedrock_model") as invoke,
        ):
            invoke.return_value = _bedrock_reply(
                [{"ordinal_start_page": 1, "ordinal_end_page": 2, "type": "invoice"}]
            )
            result = service.packet_classify_document(document)
        assert invoke.call_count == 1
        assert result.sections[0].classification == "invoice"

    def test_one_page_with_text_is_enough_to_proceed(self):
        """A packet with a few image-only pages is ordinary; the guard is about
        a packet with no text at all.

        The text is supplied by URI rather than as a list of reads in order, and
        the request is checked for it: with a positional list, any read beyond
        the third raised, the prompt held ``[Error loading page N content]`` for
        every page, and the test passed on the call count alone.
        """
        service = _service(modality={"images": False})
        document = _document(3)
        page_two = "Invoice 0042, total due 118.00"
        texts = {page.parsed_text_uri: "" for page in document.pages.values()}
        texts[document.pages["2"].parsed_text_uri] = page_two
        with (
            patch("idp_common.s3.get_text_content", side_effect=texts.__getitem__),
            patch.object(service, "_invoke_bedrock_model") as invoke,
        ):
            invoke.return_value = _bedrock_reply(
                [{"ordinal_start_page": 1, "ordinal_end_page": 3, "type": "invoice"}]
            )
            result = service.packet_classify_document(document)
        assert invoke.call_count == 1
        sent = "".join(
            block["text"]
            for block in invoke.call_args.kwargs["content"]
            if "text" in block
        )
        assert page_two in sent
        assert "[Error loading page" not in sent
        assert result.sections[0].page_ids == ["1", "2", "3"]


@pytest.mark.unit
class TestPacketPageTextIsReadOnce:
    """At packet granularity each page's text is read from S3 once.

    The no-text guard (``_packet_text_verdict``) reads every page to decide
    whether there is anything to send, and the packet call, the splitting call
    and section classification each used to read every page again. They are
    now handed the text the guard read, so the request carries exactly what the
    guard decided on.
    """

    @pytest.mark.parametrize("strategy", ["combined", "split_then_classify"])
    def test_each_page_is_read_once_and_its_text_reaches_the_model(self, strategy):
        service = _service(strategy=strategy, modality={"images": False})
        document = _document(3)
        texts = {
            page.parsed_text_uri: f"page {page_id} says invoice number 00{page_id}"
            for page_id, page in document.pages.items()
        }
        # One reply serves every call: the packet and splitting calls read
        # "segments", section classification reads "class".
        reply = _bedrock_reply(
            [{"ordinal_start_page": 1, "ordinal_end_page": 3, "type": "invoice"}]
        )
        reply["response"]["output"]["message"]["content"][0]["text"] = json.dumps(
            {
                "segments": [
                    {"ordinal_start_page": 1, "ordinal_end_page": 3, "type": "invoice"}
                ],
                "class": "invoice",
            }
        )
        with (
            patch(
                "idp_common.s3.get_text_content", side_effect=texts.__getitem__
            ) as read,
            patch.object(
                service, "_invoke_bedrock_model", return_value=reply
            ) as invoke,
        ):
            result = service.classify_document(document)

        assert result.status != Status.FAILED, result.errors
        assert invoke.call_count == (2 if strategy == "split_then_classify" else 1)
        reads = [call.args[0] for call in read.call_args_list]
        assert sorted(reads) == sorted(texts)
        # Every request carries the text that was read: the packet or splitting
        # call sees every page, and section classification sees the pages it
        # labels (the opening two, by default).
        sent = [
            "".join(
                block["text"] for block in call.kwargs["content"] if "text" in block
            )
            for call in invoke.call_args_list
        ]
        assert all(text in sent[0] for text in texts.values())
        if strategy == "split_then_classify":
            labelled = [texts[document.pages[p].parsed_text_uri] for p in ("1", "2")]
            assert all(text in sent[1] for text in labelled)


# --------------------------------------------------------------------------
# Per-segment confidence
# --------------------------------------------------------------------------


@pytest.mark.unit
class TestPacketConfidence:
    """⚠️ A live defect, found by running this against Nova 2 Lite on a 6-page
    packet and not by any test here.

    In the default `topk` mode the packet prompt asks each segment for ranked
    candidates. The model answered with them — `candidates: [{class, probability}
    ...]` on every segment — and every segment still came back **unscored**,
    because the parse read only a `confidence` key and nothing looked at the key
    the request had asked for. Output tokens bought and discarded, which is the
    same shape as the page-path defect in GitHub #673.

    The fix routes the packet parse through `resolve_class_and_confidence`, the
    same function the page path uses, so the two cannot disagree about what
    counts as a reported confidence.
    """

    def _segment(self, **extra):
        base = {"ordinal_start_page": 1, "ordinal_end_page": 2, "type": "invoice"}
        base.update(extra)
        return base

    def test_a_candidates_list_yields_a_confidence(self):
        service = _service()
        segments = service._parse_model_segments(
            [
                self._segment(
                    candidates=[
                        {"class": "invoice", "probability": 0.95},
                        {"class": "receipt", "probability": 0.03},
                    ]
                )
            ],
            _document(2),
        )
        assert segments[0].confidence == pytest.approx(0.95)

    def test_the_candidates_are_carried_on_the_segment(self):
        """They are what makes the score interpretable — '95% invoice, 3%
        receipt' says what else the pages could have been."""
        service = _service()
        segments = service._parse_model_segments(
            [
                self._segment(
                    candidates=[
                        {"class": "invoice", "probability": 0.8},
                        {"class": "receipt", "probability": 0.2},
                    ]
                )
            ],
            _document(2),
        )
        assert [c["class"] for c in segments[0].candidates] == ["invoice", "receipt"]

    def test_an_explicit_confidence_still_wins(self):
        """Precedence matches the page path: a prompt that asks for a number
        means it."""
        service = _service()
        segments = service._parse_model_segments(
            [
                self._segment(
                    confidence=0.42,
                    candidates=[{"class": "invoice", "probability": 0.95}],
                )
            ],
            _document(2),
        )
        assert segments[0].confidence == pytest.approx(0.42)

    def test_neither_key_leaves_the_segment_unscored(self):
        service = _service()
        segments = service._parse_model_segments([self._segment()], _document(2))
        assert segments[0].confidence is None
        assert segments[0].candidates == []

    def test_a_forced_class_ignores_both(self):
        service = _service()
        segments = service._parse_model_segments(
            [
                self._segment(
                    confidence=0.9,
                    candidates=[{"class": "invoice", "probability": 0.9}],
                )
            ],
            _document(2),
            forced_class="invoice",
        )
        assert segments[0].confidence is None
        assert segments[0].candidates == []

    def test_the_confidence_reaches_the_section_and_the_candidates_the_pages(self):
        service = _service()
        document = _document(2)
        with (
            patch("idp_common.s3.get_text_content", return_value="page text"),
            patch("idp_common.image.prepare_image", return_value=_png()),
            patch.object(service, "_invoke_bedrock_model") as invoke,
        ):
            invoke.return_value = _bedrock_reply(
                [
                    {
                        "ordinal_start_page": 1,
                        "ordinal_end_page": 2,
                        "type": "invoice",
                        "candidates": [
                            {"class": "invoice", "probability": 0.88},
                            {"class": "receipt", "probability": 0.1},
                        ],
                    }
                ]
            )
            result = service.packet_classify_document(document)

        assert result.sections[0].confidence == pytest.approx(0.88)
        # Persisted on a DECLARED Page field, so it survives the Step Functions
        # hop and reaches DynamoDB (GitHub #565 is that distinction).
        for page_id in ("1", "2"):
            persisted = result.pages[page_id].classification_candidates
            # Asserted non-None separately: the field is Optional, and `or []`
            # would quietly turn "nothing was persisted" into a passing empty
            # comparison, which is the failure this test exists to catch.
            assert persisted is not None
            assert [c["class"] for c in persisted] == ["invoice", "receipt"]

    def test_an_out_of_vocabulary_candidate_is_dropped_from_the_list(self):
        """Shared with the page path via resolve_class_and_confidence: a model
        that invents a class to fill the list must not have it persisted."""
        service = _service()
        segments = service._parse_model_segments(
            [
                self._segment(
                    candidates=[
                        {"class": "invoice", "probability": 0.7},
                        {"class": "mystery", "probability": 0.3},
                    ]
                )
            ],
            _document(2),
        )
        assert [c["class"] for c in segments[0].candidates] == ["invoice"]


@pytest.mark.unit
class TestAModelRefusingImagesNamesTheSetting:
    """⚠️ A model that does not accept images refuses the request, and its own
    message does not mention the setting that caused it.

    Issue #1328 asked for the combination to be refused when a configuration is
    saved. It is annotated at the call instead: deciding it up front needs a
    per-model vision list this repository does not have —
    `model_config_limits.yaml` carries token limits only — which would go stale
    every time a model is added, and a stale entry refuses a configuration for a
    model that **does** accept images. Bedrock already knows the answer; the only
    thing missing was the pointer to `modality.images`.

    ⚠️ **These drive `_invoke_bedrock_model` with `bedrock.invoke_model` patched,
    not the other way round**, because that is where the annotation lives — and it
    lives there because it is the one choke point every classification request
    goes through: page-level, packet, splitting and section classification. An earlier version
    annotated only the packet call site, which would have missed page
    granularity, the default. Stubbing `_invoke_bedrock_model` instead, as these
    tests first did, bypasses the code under test entirely.
    """

    CONFIG = {
        "model_id": "us.amazon.nova-micro-v1:0",
        "system_prompt": "s",
        "temperature": 0.0,
        "top_k": 5,
        "top_p": 0.1,
        "max_tokens": 100,
    }
    REFUSAL = "This model does not support image input"

    def _invoke(self, monkeypatch, exc, content):
        from idp_common import bedrock as bedrock_mod

        service = _service(granularity="packet", modality={"images": True})
        monkeypatch.setattr(
            bedrock_mod,
            "invoke_model",
            lambda *a, **k: (_ for _ in ()).throw(exc),
        )
        with pytest.raises(type(exc)) as excinfo:
            service._invoke_bedrock_model(content=content, config=dict(self.CONFIG))
        return excinfo.value

    def test_the_matcher_accepts_the_real_refusal_wordings(self):
        from idp_common.classification.service import _looks_like_an_image_refusal

        for message in (
            "ValidationException: This model does not support image input",
            "ValidationException: does not support multimodal content",
            "ValidationException: vision is not supported for this model",
            "ValidationException: unsupported modality: image",
        ):
            assert _looks_like_an_image_refusal(Exception(message)), message

    def test_the_matcher_rejects_a_throttle_a_timeout_or_a_sizing_error(self):
        """⚠️ These can mention an image and are not capability refusals. "Turn
        images off" is the wrong remedy for an image that was too large on a model
        that does accept them."""
        from idp_common.classification.service import _looks_like_an_image_refusal

        for message in (
            "ThrottlingException: Too many requests",
            "ThrottlingException: image request throttled, retry later",
            "Read timeout on endpoint URL",
            "ValidationException: image exceeds maximum size of 5 MB",
            "ValidationException: invalid base64 image data",
            "ValidationException: malformed image",
        ):
            assert not _looks_like_an_image_refusal(Exception(message)), message

    #: Each mentions an image, a vision or a multimodal input, so the
    #: capability markers match it — and each is a request the model accepts
    #: images on, refused for its size or its image count.
    SIZE_REFUSALS = (
        "Input is too long for requested model: the request carries 25 page images",
        "prompt is too long: 230000 tokens > 200000 maximum (multimodal input)",
        "Input Tokens Exceeded for vision request",
        "too many images in request",
        "image exceed max allowed size for many-image requests: 2000 pixels",
        *MEASURED_IMAGE_COUNT_REFUSALS,
    )

    @pytest.mark.parametrize("message", SIZE_REFUSALS)
    def test_an_overflow_or_image_rejection_gets_no_capability_hint(
        self, monkeypatch, message
    ):
        """#1705: "set modality.images to false" is the wrong advice for a
        request that was too large or carried too many images on a model that
        accepts them. Classified by the shared ``bedrock_utils`` matchers."""
        from botocore.exceptions import ClientError

        from idp_common.classification.service import _IMAGE_REFUSAL_MARKERS
        from idp_common.utils import bedrock_utils

        # Premises, so the case cannot pass vacuously: a capability marker is
        # present, and the shared matchers do classify the message.
        assert any(m in message.lower() for m in _IMAGE_REFUSAL_MARKERS)
        err = ClientError(
            {"Error": {"Code": "ValidationException", "Message": message}}, "Converse"
        )
        assert bedrock_utils.is_input_token_overflow(
            err
        ) or bedrock_utils.is_image_request_rejection(err)

        raised = self._invoke(monkeypatch, err, [{"image": {}}])
        assert "modality.images" not in str(raised)
        assert message in str(raised)

    def test_image_blocks_are_counted_at_any_nesting(self):
        from idp_common.classification.service import _count_image_blocks

        assert _count_image_blocks([{"text": "x"}]) == 0
        assert _count_image_blocks([{"image": {}}, {"image": {"format": "png"}}]) == 2
        # The builders nest image blocks inside a few-shot example's content.
        assert _count_image_blocks([{"content": [{"image": {}}, {"text": "t"}]}]) == 1

    def test_it_survives_the_real_botocore_exception_shape(self, monkeypatch):
        """⚠️ The shape production raises, and the one a naive implementation
        fails on. The non-retryable Bedrock branch re-raises the original
        `ClientError`, whose `__init__` takes `(error_response, operation_name)`,
        so `raise type(exc)(message)` throws `TypeError` inside the handler and
        the operator ends up with LESS information than before. A test raising
        `ValueError` cannot see that, because `ValueError` takes one argument."""
        from botocore.exceptions import ClientError

        err = ClientError(
            {"Error": {"Code": "ValidationException", "Message": self.REFUSAL}},
            "Converse",
        )
        raised = self._invoke(monkeypatch, err, [{"image": {}}])
        message = str(raised)
        assert self.REFUSAL in message, "the original error must survive"
        assert "classification.combined.llm.modality.images" in message
        assert "nova-micro" in message
        assert isinstance(raised, ClientError), "the class must be preserved"

    @pytest.mark.parametrize(
        ("stage", "setting"),
        [
            ("classification", "classification.combined.llm.modality.images"),
            (
                "splitting",
                "classification.split_then_classify.splitting.llm.modality.images",
            ),
            (
                "section_classification",
                "classification.split_then_classify.section_classification.llm.modality.images",
            ),
        ],
    )
    def test_the_hint_names_the_setting_of_the_call_that_failed(self, stage, setting):
        """Each call has its own modality (config format 0.9), so the hint must
        name the one that sent the images — pointing a split-then-classify user
        at the combined setting would send them to a block their strategy never runs."""
        from idp_common.classification.service import _annotate_image_refusal

        exc = ValueError(self.REFUSAL)
        _annotate_image_refusal(exc, [{"image": {}}], {**self.CONFIG, "stage": stage})
        assert setting in str(exc)

    def test_the_model_name_comes_from_the_key_production_sets(self, monkeypatch):
        """`model_id`, not `model`: `_get_classification_config` builds
        `model_id` and `_invoke_bedrock_model` reads it, so reading `model` always
        fell through to a placeholder — invisible to a test that passed `model`."""
        service = _service(granularity="packet", modality={"images": True})
        assert "model_id" in service._get_classification_config()
        raised = self._invoke(
            monkeypatch,
            ValueError(f"ValidationException: {self.REFUSAL}"),
            [{"image": {}}],
        )
        assert "nova-micro" in str(raised)
        assert "this model" not in str(raised)

    def test_an_unrelated_failure_is_re_raised_untouched(self, monkeypatch):
        raised = self._invoke(
            monkeypatch, ValueError("ThrottlingException"), [{"image": {}}]
        )
        assert "modality.images" not in str(raised)

    def test_a_sizing_error_gets_no_capability_hint(self, monkeypatch):
        raised = self._invoke(
            monkeypatch,
            ValueError("ValidationException: image exceeds maximum size of 5 MB"),
            [{"image": {}}],
        )
        assert "modality.images" not in str(raised)

    def test_no_hint_when_the_request_carried_no_images(self, monkeypatch):
        """A text-only request cannot have been refused for images it did not
        send, so attributing it to `modality.images` would be wrong."""
        raised = self._invoke(
            monkeypatch,
            ValueError(f"ValidationException: {self.REFUSAL}"),
            [{"text": "page text"}],
        )
        assert "modality.images" not in str(raised)

    def test_the_hint_covers_the_page_path_not_only_packet(self, monkeypatch):
        """⚠️ The reason this lives in `_invoke_bedrock_model`. Page granularity
        is the DEFAULT, so a hint on the packet call site alone would miss the
        common case — fixing the instance and not the class."""
        service = _service(granularity="page", modality={"images": True})
        from idp_common import bedrock as bedrock_mod

        monkeypatch.setattr(
            bedrock_mod,
            "invoke_model",
            lambda *a, **k: (_ for _ in ()).throw(
                ValueError(f"ValidationException: {self.REFUSAL}")
            ),
        )
        with pytest.raises(ValueError) as excinfo:
            service._invoke_bedrock_model(
                content=[{"image": {}}], config=dict(self.CONFIG)
            )
        assert "classification.combined.llm.modality.images" in str(excinfo.value)


def _segments_reply(*segments: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "response": {
            "output": {
                "message": {
                    "content": [{"text": json.dumps({"segments": list(segments)})}]
                }
            }
        },
        "metering": {},
    }


@pytest.mark.unit
class TestPacketGranularityHonoursClassValidation:
    """⚠️ `enforceValidClasses`, `maxValidationRetries` and the fallback class now
    apply on combined PACKET granularity, as they already did on page
    granularity and on section classification.

    They used not to. An out-of-vocabulary segment class was logged "using
    anyway" and kept, so the three settings were silently inert on one of the
    class-assigning paths while the configuration panel showed them as in force.
    """

    def _run(self, monkeypatch, replies, **classification):
        service = _service(classes=_classes("invoice", "receipt"), **classification)
        calls: List[List[Dict[str, Any]]] = []
        queue = list(replies)

        def invoke(*, content, config):
            calls.append(content)
            return queue.pop(0)

        monkeypatch.setattr(service, "_invoke_bedrock_model", invoke)
        segments, _ = service._classify_one_packet_window(
            document=_document(2),
            config=service._get_classification_config(),
            pages_content={"1": "a", "2": "b"},
            window_page_ids=["1", "2"],
            window_label="1/1",
            send_images=False,
            forced_class=None,
        )
        return segments, calls

    BAD = {"ordinal_start_page": 1, "ordinal_end_page": 2, "type": "purchase_order"}
    GOOD = {"ordinal_start_page": 1, "ordinal_end_page": 2, "type": "invoice"}

    def test_an_invalid_class_is_re_prompted_and_corrected(self, monkeypatch):
        segments, calls = self._run(
            monkeypatch, [_segments_reply(self.BAD), _segments_reply(self.GOOD)]
        )
        assert [s.doc_class for s in segments] == ["invoice"]
        assert len(calls) == 2, "one retry"
        retry_text = json.dumps(calls[1])
        assert "purchase_order" in retry_text, "the retry names the rejected class"
        assert "invoice" in retry_text and "receipt" in retry_text

    def test_retries_exhausted_assign_the_fallback_unscored(self, monkeypatch):
        segments, calls = self._run(
            monkeypatch,
            [_segments_reply(self.BAD)] * 3,
            maxValidationRetries=2,
        )
        assert len(calls) == 3
        assert segments[0].doc_class == "unclassified"
        assert segments[0].confidence is None, "a fallback is not a prediction"
        assert segments[0].candidates == []

    def test_a_configured_fallback_class_is_used(self, monkeypatch):
        segments, _ = self._run(
            monkeypatch,
            [_segments_reply(self.BAD)] * 3,
            invalidClassFallback="receipt",
        )
        assert segments[0].doc_class == "receipt"

    def test_enforcement_off_keeps_the_class_and_makes_one_call(self, monkeypatch):
        """Legacy behaviour, preserved exactly when the operator opts out."""
        segments, calls = self._run(
            monkeypatch, [_segments_reply(self.BAD)], enforceValidClasses=False
        )
        assert len(calls) == 1
        assert segments[0].doc_class == "purchase_order"

    def test_only_the_invalid_segment_is_replaced(self, monkeypatch):
        """A valid segment in the same window keeps its class and its score."""
        two = (
            {"ordinal_start_page": 1, "ordinal_end_page": 1, "type": "invoice"},
            {"ordinal_start_page": 2, "ordinal_end_page": 2, "type": "purchase_order"},
        )
        segments, _ = self._run(
            monkeypatch, [_segments_reply(*two)] * 3, maxValidationRetries=2
        )
        assert [s.doc_class for s in segments] == ["invoice", "unclassified"]

    def test_a_regex_forced_class_is_not_validated(self, monkeypatch):
        """The operator's document-name match already decided the class."""
        service = _service(classes=_classes("invoice"))
        calls = []

        def invoke(*, content, config):
            calls.append(1)
            return _segments_reply(self.BAD)

        monkeypatch.setattr(service, "_invoke_bedrock_model", invoke)
        segments, _ = service._classify_one_packet_window(
            document=_document(2),
            config=service._get_classification_config(),
            pages_content={"1": "a", "2": "b"},
            window_page_ids=["1", "2"],
            window_label="1/1",
            send_images=False,
            forced_class="invoice",
        )
        assert len(calls) == 1
        assert segments[0].doc_class == "invoice"


#: A normal-length answer that is not JSON: what the model sent in #2035.
_PROSE = "The packet holds an invoice on pages 1-2 and a receipt on pages 3-4."
_JSON_ONLY_RE_PROMPT = "Reply with only the JSON object"


def _reply_text(
    text: str, input_tokens: int, stop_reason: str = "end_turn"
) -> Dict[str, Any]:
    return {
        "response": {
            "output": {"message": {"content": [{"text": text}]}},
            "stopReason": stop_reason,
        },
        "metering": {"Classification/bedrock/nova": {"inputTokens": input_tokens}},
    }


_STUBBED_MODEL = "us.amazon.nova-2-lite-v1:0"


def _converse_reply(text: str, input_tokens: int) -> Dict[str, Any]:
    return {
        "output": {"message": {"role": "assistant", "content": [{"text": text}]}},
        "stopReason": "end_turn",
        "usage": {
            "inputTokens": input_tokens,
            "outputTokens": 20,
            "totalTokens": input_tokens + 20,
        },
        "metrics": {"latencyMs": 1},
    }


@pytest.mark.unit
class TestAReplyThatIsNotJsonIsRetriedOnce:
    """#2035: a reply that is not JSON used to fail the window, and with it a
    one-window document, on the first attempt. It now gets one re-prompt asking
    for the JSON only, on the same loop as the class-validation re-prompt, and
    every call made is metered once."""

    TWO_SEGMENTS = json.dumps(
        {
            "segments": [
                {"ordinal_start_page": 1, "ordinal_end_page": 2, "type": "invoice"},
                {"ordinal_start_page": 3, "ordinal_end_page": 4, "type": "receipt"},
            ]
        }
    )

    def _classify(self, replies: List[Dict[str, Any]], **classification: Any):
        service = _service(**classification)
        calls: List[List[Dict[str, Any]]] = []
        queue = list(replies)

        def invoke(*, content, config):
            calls.append(content)
            return queue.pop(0)

        with (
            patch("idp_common.s3.get_text_content", return_value="page text"),
            patch("idp_common.image.prepare_image", return_value=_png()),
            patch.object(service, "_invoke_bedrock_model", side_effect=invoke),
        ):
            result = service.packet_classify_document(_document(4))
        return result, calls

    def test_a_reply_that_is_not_json_is_re_prompted_and_the_document_classified(
        self,
    ):
        result, calls = self._classify(
            [_reply_text(_PROSE, 300), _reply_text(self.TWO_SEGMENTS, 700)]
        )

        assert result.status != Status.FAILED, result.errors
        assert [(s.page_ids, s.classification) for s in result.sections] == [
            (["1", "2"], "invoice"),
            (["3", "4"], "receipt"),
        ]
        assert len(calls) == 2, "one re-prompt"
        first_text = "".join(b.get("text", "") for b in calls[0])
        assert _JSON_ONLY_RE_PROMPT not in first_text
        assert calls[1][:-1] == calls[0], "the re-prompt repeats the request"
        assert _JSON_ONLY_RE_PROMPT in calls[1][-1]["text"]
        # Single-turn: the failed reply is not in the request, so it is not cited.
        assert "previous reply" not in calls[1][-1]["text"]
        # Both calls were billed, so both are counted, each once.
        assert result.metering["Classification/bedrock/nova"]["inputTokens"] == 1000

    def test_the_re_prompt_is_made_with_class_validation_off(self):
        """It is not a validation retry, so turning validation off leaves it on."""
        result, calls = self._classify(
            [_reply_text(_PROSE, 300), _reply_text(self.TWO_SEGMENTS, 700)],
            enforceValidClasses=False,
        )
        assert len(calls) == 2
        assert len(result.sections) == 2

    def test_two_replies_that_are_not_json_fail_with_a_clear_error(self):
        result, calls = self._classify(
            [_reply_text(_PROSE, 300), _reply_text(_PROSE, 700)]
        )

        assert len(calls) == 2, "one re-prompt, then the window fails"
        assert result.status == Status.FAILED
        assert result.sections == []
        failure = next(e for e in result.errors if "produced no segments" in e)
        assert "Document doc-1" in failure
        assert "could not be parsed as JSON" in failure
        assert result.metering["Classification/bedrock/nova"]["inputTokens"] == 1000

    def test_the_re_prompt_goes_through_the_real_client(self, monkeypatch):
        """End to end: the real service and the real ``BedrockClient``, with only
        the ``bedrock-runtime`` client's replies stubbed. A botocore ``Stubber``
        rather than moto, which does not implement ``bedrock-runtime``; it wraps
        the client ``BedrockClient`` builds itself, from the region and placeholder
        credentials the suite's ``conftest.py`` sets."""
        default = bedrock_client_module.default_client
        # A fresh client, built by BedrockClient and restored after the test.
        monkeypatch.setattr(default, "_client", None)
        runtime = default.client
        requests: List[Dict[str, Any]] = []
        runtime.meta.events.register(
            "before-parameter-build.bedrock-runtime.Converse",
            lambda params, **_kwargs: requests.append(params),
        )
        monkeypatch.setattr(default, "_put_metric", lambda *a, **k: None)
        backoffs: List[int] = []
        monkeypatch.setattr(
            BedrockClient,
            "_backoff_within_invocation",
            lambda _self, retry_count: backoffs.append(retry_count) or 0.0,
        )

        with Stubber(runtime) as stubber:
            stubber.add_response("converse", _converse_reply(_PROSE, 300))
            stubber.add_response("converse", _converse_reply(self.TWO_SEGMENTS, 700))
            with patch("idp_common.s3.get_text_content", return_value="page text"):
                result = _service(modality={"images": False}).packet_classify_document(
                    _document(4, with_images=False)
                )
            stubber.assert_no_pending_responses()

        assert result.errors == []
        assert [(s.page_ids, s.classification) for s in result.sections] == [
            (["1", "2"], "invoice"),
            (["3", "4"], "receipt"),
        ]
        assert len(requests) == 2, "the first reply and one re-prompt"
        re_prompt = requests[1]["messages"][-1]["content"][-1]["text"]
        assert _JSON_ONLY_RE_PROMPT in re_prompt
        assert backoffs == [], "a service re-prompt, not a client-level retry"
        # Both replies were billed, so both are counted, each once.
        assert result.metering == {
            f"Classification/bedrock/{_STUBBED_MODEL}": {
                "inputTokens": 1000,
                "outputTokens": 40,
                "totalTokens": 1040,
                "requests": 2,
            }
        }

    def test_a_valid_first_reply_makes_one_call(self):
        result, calls = self._classify([_reply_text(self.TWO_SEGMENTS, 700)])

        assert len(calls) == 1
        assert len(result.sections) == 2
        assert result.metering["Classification/bedrock/nova"]["inputTokens"] == 700

    def test_an_unparseable_reply_to_a_class_re_prompt_keeps_the_first_answer(
        self, caplog
    ):
        """The first answer is in hand, so it is kept with the fallback for its
        invalid class, as when the class re-prompt overflows."""
        bad_class = json.dumps(
            {
                "segments": [
                    {"ordinal_start_page": 1, "ordinal_end_page": 4, "type": "po"}
                ]
            }
        )
        result, calls = self._classify(
            [_reply_text(bad_class, 300), _reply_text(_PROSE, 700)]
        )

        assert len(calls) == 2
        assert [(s.page_ids, s.classification) for s in result.sections] == [
            (["1", "2", "3", "4"], "unclassified")
        ]
        assert result.metering["Classification/bedrock/nova"]["inputTokens"] == 1000
        assert (
            "the reply to the validation re-prompt could not be parsed as JSON"
            in caplog.text
        )
        assert "after 2 request(s); kept the previous answer" in caplog.text
        assert "still returned invalid class(es)" not in caplog.text

    #: Replies that arrive, are billed, cannot be used, and are not re-prompted:
    #: an empty content array and no segments. A reply whose segments are all
    #: rejected is re-prompted; see ``TestAReplyWhoseEverySegmentIsRejected``.
    UNUSABLE_REPLIES = {
        "empty content": {
            "response": {"output": {"message": {"content": []}}},
            "metering": {"Classification/bedrock/nova": {"inputTokens": 300}},
        },
        "no segments": _reply_text(json.dumps({"segments": []}), 300),
    }

    @pytest.mark.parametrize("reply", sorted(UNUSABLE_REPLIES))
    def test_an_unusable_reply_fails_the_window_and_is_metered(self, reply):
        result, calls = self._classify([self.UNUSABLE_REPLIES[reply]])

        assert len(calls) == 1
        assert result.status == Status.FAILED
        assert result.metering["Classification/bedrock/nova"]["inputTokens"] == 300

    @pytest.mark.parametrize(
        "unusable",
        [
            json.dumps({"segments": []}),
            # Every segment rejected: the re-prompt budget for that slip must not
            # outrank keeping the answer already in hand (#2695).
            json.dumps(
                {"segments": [{"ordinal_start_page": 1, "ordinal_end_page": 4}]}
            ),
        ],
        ids=["no segments", "every segment rejected"],
    )
    def test_an_unusable_reply_to_a_class_re_prompt_keeps_the_first_answer(
        self, caplog, unusable
    ):
        bad_class = json.dumps(
            {
                "segments": [
                    {"ordinal_start_page": 1, "ordinal_end_page": 4, "type": "po"}
                ]
            }
        )
        result, calls = self._classify(
            [
                _reply_text(bad_class, 300),
                _reply_text(unusable, 700),
                _reply_text(bad_class, 1),
            ]
        )

        assert len(calls) == 2
        assert [(s.page_ids, s.classification) for s in result.sections] == [
            (["1", "2", "3", "4"], "unclassified")
        ]
        assert result.metering["Classification/bedrock/nova"]["inputTokens"] == 1000
        assert "the reply to the validation re-prompt was unusable" in caplog.text

    def test_a_reply_cut_off_at_max_tokens_is_not_re_prompted(self):
        """A re-prompt would have the same max_tokens and be cut off again."""
        truncated = '{"segments": [{"ordinal_start_page": 1, "ordinal_end'
        result, calls = self._classify(
            [
                _reply_text(truncated, 300, stop_reason="max_tokens"),
                _reply_text(self.TWO_SEGMENTS, 700),
            ]
        )

        assert len(calls) == 1
        assert result.status == Status.FAILED
        failure = next(e for e in result.errors if "produced no segments" in e)
        assert "Document doc-1" in failure
        assert "cut off at max_tokens" in failure
        assert result.metering["Classification/bedrock/nova"]["inputTokens"] == 300

    def test_a_cut_off_reply_holding_a_number_too_long_to_read_is_not_re_prompted(
        self,
    ):
        """The decoder refuses the number before it reaches the cut, so the reply
        raises ValueError rather than JSONDecodeError; it is still cut off."""
        truncated = (
            '{"segments": [{"ordinal_start_page": '
            + "1" * (sys.get_int_max_str_digits() + 1)
            + ', "ordinal_end'
        )
        result, calls = self._classify(
            [
                _reply_text(truncated, 300, stop_reason="max_tokens"),
                _reply_text(self.TWO_SEGMENTS, 700),
            ]
        )

        assert len(calls) == 1
        assert result.status == Status.FAILED
        assert any("cut off at max_tokens" in e for e in result.errors)
        assert result.metering["Classification/bedrock/nova"]["inputTokens"] == 300


def _segments_text(*segments: Any) -> str:
    return json.dumps({"segments": list(segments)})


#: The keys a combined packet call's segments must carry, as the re-prompt names
#: them.
_REQUIRED_KEYS_LINE = "these keys: ordinal_start_page, ordinal_end_page, type."


@pytest.mark.unit
class TestAReplyWhoseEverySegmentIsRejected:
    """#2695: a reply that parsed as JSON but whose every segment was rejected
    failed the window on the first occurrence, while a reply that was not JSON
    got a re-prompt. It now draws on the same single re-prompt, which names the
    required keys; a second unusable reply fails the window as before."""

    GOOD = _segments_text(
        {"ordinal_start_page": 1, "ordinal_end_page": 2, "type": "invoice"},
        {"ordinal_start_page": 3, "ordinal_end_page": 4, "type": "receipt"},
    )

    #: One reply per way ``_parse_model_segments`` rejects a segment.
    REJECTED = {
        "missing type": _segments_text(
            {"ordinal_start_page": 1, "ordinal_end_page": 4, "doc_type": "invoice"}
        ),
        "not an object": _segments_text("pages 1-4: invoice"),
        "unreadable ordinals": _segments_text(
            {"ordinal_start_page": "one", "ordinal_end_page": 4, "type": "invoice"}
        ),
        "reversed ordinals": _segments_text(
            {"ordinal_start_page": 4, "ordinal_end_page": 1, "type": "invoice"}
        ),
        "outside the document": _segments_text(
            {"ordinal_start_page": 7, "ordinal_end_page": 8, "type": "invoice"}
        ),
    }

    _classify = TestAReplyThatIsNotJsonIsRetriedOnce._classify

    @pytest.mark.parametrize("rejected", sorted(REJECTED))
    def test_it_is_re_prompted_once_and_the_document_classified(self, rejected):
        result, calls = self._classify(
            [_reply_text(self.REJECTED[rejected], 300), _reply_text(self.GOOD, 700)]
        )

        assert result.status != Status.FAILED, result.errors
        assert [(s.page_ids, s.classification) for s in result.sections] == [
            (["1", "2"], "invoice"),
            (["3", "4"], "receipt"),
        ]
        assert len(calls) == 2, "one re-prompt"
        assert calls[1][:-1] == calls[0], "the re-prompt repeats the request"
        re_prompt = calls[1][-1]["text"]
        assert _REQUIRED_KEYS_LINE in re_prompt
        assert "within the 4 page(s) shown" in re_prompt
        assert "start page must not come after its end page" in re_prompt
        assert _JSON_ONLY_RE_PROMPT in re_prompt
        assert "previous" not in re_prompt, "single-turn: the reply is not cited"
        # Both calls were billed, so both are counted, each once.
        assert result.metering["Classification/bedrock/nova"]["inputTokens"] == 1000

    def test_the_exception_survives_pickling_and_copying(self):
        from idp_common.classification.service import UnusableSegments

        error = UnusableSegments("unusable", required_keys=("type",))
        for clone in (pickle.loads(pickle.dumps(error)), copy.copy(error)):
            assert isinstance(clone, UnusableSegments)
            assert str(clone) == "unusable"

    def test_two_unusable_replies_fail_the_window_after_one_re_prompt(self):
        bad = self.REJECTED["missing type"]
        result, calls = self._classify(
            [_reply_text(bad, 300), _reply_text(bad, 700), _reply_text(self.GOOD, 1)]
        )

        assert len(calls) == 2
        assert result.status == Status.FAILED
        assert result.sections == []
        failure = next(e for e in result.errors if "produced no segments" in e)
        assert "Every segment the model returned was unusable" in failure
        assert result.metering["Classification/bedrock/nova"]["inputTokens"] == 1000

    @pytest.mark.parametrize("order", ["prose first", "rejected first"])
    def test_one_format_re_prompt_per_window_whichever_slip_came_first(self, order):
        """The JSON-only re-prompt and this one share a budget of one, so a
        window never makes more than two calls for malformed replies."""
        prose = _reply_text(_PROSE, 300)
        rejected = _reply_text(self.REJECTED["missing type"], 300)
        first, second = (
            (prose, rejected) if order == "prose first" else (rejected, prose)
        )
        result, calls = self._classify([first, second, _reply_text(self.GOOD, 1)])

        assert len(calls) == 2
        assert result.status == Status.FAILED
        assert result.metering["Classification/bedrock/nova"]["inputTokens"] == 600

    def test_the_splitting_call_is_re_prompted_without_asking_for_a_type(self):
        service = _service()
        config = service._get_classification_config(service.STAGE_SPLITTING)
        calls: List[List[Dict[str, Any]]] = []
        queue = [
            _reply_text(_segments_text({"ordinal_start_page": 1}), 300),
            _reply_text(
                _segments_text({"ordinal_start_page": 1, "ordinal_end_page": 2}), 700
            ),
        ]

        def invoke(*, content, config):
            calls.append(content)
            return queue.pop(0)

        with patch.object(service, "_invoke_bedrock_model", side_effect=invoke):
            segments, metering = service._classify_one_packet_window(
                document=_document(2, with_images=False),
                config=config,
                pages_content={"1": "a", "2": "b"},
                window_page_ids=["1", "2"],
                window_label="1/1",
                send_images=False,
                forced_class=None,
            )

        assert [s.page_ids for s in segments] == [["1", "2"]]
        assert len(calls) == 2
        re_prompt = calls[1][-1]["text"]
        assert "these keys: ordinal_start_page, ordinal_end_page." in re_prompt
        assert "type" not in re_prompt.split("Reply with")[0]
        assert metering["Classification/bedrock/nova"]["inputTokens"] == 1000

    def test_the_warning_names_the_keys_and_never_the_values(self, caplog):
        secret = "Account 12345678 belongs to Jane Doe"
        bad = _segments_text(
            {"ordinal_start_page": 1, "ordinal_end_page": 4, "label": secret}
        )
        with caplog.at_level(logging.WARNING):
            self._classify([_reply_text(bad, 300), _reply_text(self.GOOD, 700)])

        line = next(
            r.getMessage()
            for r in caplog.records
            if "missing required fields" in r.getMessage()
        )
        assert "['type']" in line
        assert (
            "keys present: ['ordinal_start_page', 'ordinal_end_page', 'label']" in line
        )
        assert secret not in caplog.text

    def test_long_and_many_key_names_are_cut_and_capped(self, caplog):
        segment: Dict[str, Any] = {"x" * 100: 1}
        segment.update({f"k{n}": n for n in range(30)})
        with caplog.at_level(logging.WARNING):
            self._classify(
                [_reply_text(_segments_text(segment), 300), _reply_text(self.GOOD, 1)]
            )

        line = next(
            r.getMessage()
            for r in caplog.records
            if "missing required fields" in r.getMessage()
        )
        assert "x" * 40 + "'" in line
        assert "x" * 41 not in line
        assert "'k18'" in line
        assert "'k19'" not in line, "at most 20 names"
        assert "'... 11 more'" in line

    def test_unreadable_ordinals_are_logged_by_type_and_never_by_value(self, caplog):
        secret = "Account 12345678 belongs to Jane Doe"
        bad = _segments_text(
            {"ordinal_start_page": secret, "ordinal_end_page": 4, "type": "invoice"}
        )
        with caplog.at_level(logging.WARNING):
            self._classify([_reply_text(bad, 300), _reply_text(self.GOOD, 700)])

        line = next(
            r.getMessage()
            for r in caplog.records
            if "unreadable page ordinals" in r.getMessage()
        )
        assert "(str, int)" in line
        assert secret not in caplog.text

    def test_a_class_name_from_the_reply_is_cut_and_capped_in_every_log_line(
        self, caplog
    ):
        """An out-of-vocabulary ``type`` is logged twice, once as it is parsed and
        once when validation re-prompts for it. Both cut it."""
        long_class = "Jane Doe, account 12345678, " * 5
        reply = _segments_text(
            {"ordinal_start_page": 1, "ordinal_end_page": 2, "type": long_class},
            *(
                {"ordinal_start_page": 3, "ordinal_end_page": 4, "type": f"c{n}"}
                for n in range(30)
            ),
        )
        with caplog.at_level(logging.WARNING):
            self._classify([_reply_text(reply, 300), _reply_text(self.GOOD, 700)])

        unknown = [
            r.getMessage()
            for r in caplog.records
            if "Unknown document type" in r.getMessage()
        ]
        invalid = next(
            r.getMessage()
            for r in caplog.records
            if "returned invalid class(es)" in r.getMessage()
        )
        assert unknown and invalid
        assert long_class[:40] in caplog.text
        assert long_class[:41] not in caplog.text
        assert "'... 11 more'" in invalid, "at most 20 classes"


#: Replies that parse as JSON but are not an object holding a ``segments``
#: array, or whose segment carries a ``type`` that is not a string. Most used to
#: raise from the parse (``AttributeError`` or ``TypeError``) and fail the window
#: with no re-prompt; an unfenced array and an object with other keys failed it
#: as "no segments". Two are here to pin the shared re-prompt rather than a
#: crash: ``segments`` as an object was already re-prompted (its keys iterate as
#: rejected segments), and a numeric ``type`` was kept and left to class
#: validation.
_WRONG_SHAPE = {
    "a fenced array of segments": (
        "```json\n"
        + json.dumps(
            [{"ordinal_start_page": 1, "ordinal_end_page": 4, "type": "invoice"}]
        )
        + "\n```"
    ),
    "a bare empty array": "[]",
    "an unfenced array after prose": "Here are the segments: "
    + json.dumps(
        [
            {"ordinal_start_page": 1, "ordinal_end_page": 2, "type": "invoice"},
            {"ordinal_start_page": 3, "ordinal_end_page": 4, "type": "receipt"},
        ]
    ),
    "an object with another key": json.dumps(
        {"documents": [{"ordinal_start_page": 1, "ordinal_end_page": 4}]}
    ),
    "null": "null",
    "a string": json.dumps("invoice"),
    "a number": "4",
    "segments is a number": json.dumps({"segments": 4}),
    "segments is an object": json.dumps(
        {"segments": {"ordinal_start_page": 1, "ordinal_end_page": 4}}
    ),
    "a type that is an array": _segments_text(
        {"ordinal_start_page": 1, "ordinal_end_page": 4, "type": ["invoice"]}
    ),
    "a type that is an object": _segments_text(
        {"ordinal_start_page": 1, "ordinal_end_page": 4, "type": {"name": "invoice"}}
    ),
    "a type that is a number": _segments_text(
        {"ordinal_start_page": 1, "ordinal_end_page": 4, "type": 7}
    ),
    "a type that is a boolean": _segments_text(
        {"ordinal_start_page": 1, "ordinal_end_page": 4, "type": True}
    ),
    "an infinite page number": (
        '{"segments": [{"ordinal_start_page": 1, "ordinal_end_page": Infinity,'
        ' "type": "invoice"}]}'
    ),
    "an overflowing page number": (
        '{"segments": [{"ordinal_start_page": 1e400, "ordinal_end_page": 4,'
        ' "type": "invoice"}]}'
    ),
    # Valid JSON the decoder refuses with ValueError (more digits than
    # sys.get_int_max_str_digits()) or RecursionError (nesting); both used to
    # fail the window unmetered, with no re-prompt.
    "an integer too long to read": (
        '{"segments": [{"ordinal_start_page": 1, "ordinal_end_page": '
        + "1" * (sys.get_int_max_str_digits() + 1)
        + ', "type": "invoice"}]}'
    ),
    "an integer too long to read, fenced": (
        "```json\n"
        '{"segments": [{"ordinal_start_page": 1, "ordinal_end_page": '
        + "1" * (sys.get_int_max_str_digits() + 1)
        + ', "type": "invoice"}]}\n```'
    ),
    "nesting deeper than the recursion limit": (
        '{"segments": ' + "[" * 100_000 + "]" * 100_000 + "}"
    ),
}


@pytest.mark.unit
class TestAReplyOfTheWrongShape:
    """A reply that parses as JSON but is not an object holding a ``segments``
    array is the same slip as one whose every segment is rejected, so it draws on
    the same single re-prompt rather than failing the window on the first
    occurrence."""

    GOOD = TestAReplyWhoseEverySegmentIsRejected.GOOD
    _classify = TestAReplyThatIsNotJsonIsRetriedOnce._classify

    @pytest.mark.parametrize("shape", sorted(_WRONG_SHAPE))
    def test_it_is_re_prompted_once_and_the_document_classified(self, shape):
        result, calls = self._classify(
            [_reply_text(_WRONG_SHAPE[shape], 300), _reply_text(self.GOOD, 700)]
        )

        assert result.status != Status.FAILED, result.errors
        assert [(s.page_ids, s.classification) for s in result.sections] == [
            (["1", "2"], "invoice"),
            (["3", "4"], "receipt"),
        ]
        assert len(calls) == 2, "one re-prompt"
        re_prompt = calls[1][-1]["text"]
        assert _REQUIRED_KEYS_LINE in re_prompt
        assert _JSON_ONLY_RE_PROMPT in re_prompt
        assert result.metering["Classification/bedrock/nova"]["inputTokens"] == 1000

    def test_it_shares_the_one_format_re_prompt(self):
        wrong = _reply_text(_WRONG_SHAPE["a bare empty array"], 300)
        result, calls = self._classify(
            [wrong, _reply_text(_PROSE, 700), _reply_text(self.GOOD, 1)]
        )

        assert len(calls) == 2
        assert result.status == Status.FAILED
        assert result.metering["Classification/bedrock/nova"]["inputTokens"] == 1000

    def test_the_splitting_call_drops_a_type_that_is_not_a_string(self):
        """The splitting call is not asked for a class, so a stray non-string
        ``type`` costs it nothing: the range is kept, unlabeled."""
        service = _service()
        config = service._get_classification_config(service.STAGE_SPLITTING)
        reply = _segments_text(
            {"ordinal_start_page": 1, "ordinal_end_page": 2, "type": ["invoice"]}
        )
        with patch.object(
            service, "_invoke_bedrock_model", return_value=_reply_text(reply, 300)
        ):
            segments, _ = service._classify_one_packet_window(
                document=_document(2, with_images=False),
                config=config,
                pages_content={"1": "a", "2": "b"},
                window_page_ids=["1", "2"],
                window_label="1/1",
                send_images=False,
                forced_class=None,
            )

        assert [(s.page_ids, s.doc_class) for s in segments] == [(["1", "2"], None)]


# --------------------------------------------------------------------------
# A page the model placed in no segment (#2037)
# --------------------------------------------------------------------------


def _range(start: int, end: int, doc_type: str) -> Dict[str, Any]:
    return {"ordinal_start_page": start, "ordinal_end_page": end, "type": doc_type}


def _filled_issues(section) -> List[Any]:
    return [
        pi
        for pi in (section.processing_issues or [])
        if pi.code == "classification_page_assigned_to_neighbour"
    ]


@pytest.mark.unit
class TestPagesTheModelPlacedInNoSegment:
    """A packet call's ranges need not cover every page it was shown. Such a page
    used to be in no section — no class, nothing extracted, and a log line. It
    now joins the segment of the page before it (or after it, when nothing
    precedes it), and that section records a warning naming it."""

    def _classify(self, page_count: int, replies, **service_kwargs) -> Document:
        service = _service(**service_kwargs)
        document = _document(page_count)
        with (
            patch("idp_common.s3.get_text_content", return_value="page text"),
            patch("idp_common.image.prepare_image", return_value=_png()),
            patch.object(service, "_invoke_bedrock_model", side_effect=replies),
        ):
            return service.packet_classify_document(document)

    @staticmethod
    def _assert_every_page_in_exactly_one_section(document: Document) -> None:
        placed = [pid for s in document.sections for pid in s.page_ids]
        assert sorted(placed, key=int) == sorted(document.pages, key=int)

    def test_a_trailing_page_joins_the_last_document(self):
        """The case the benchmark met most: the last range stops one page short."""
        result = self._classify(
            4, [_bedrock_reply([_range(1, 2, "invoice"), _range(3, 3, "receipt")])]
        )
        self._assert_every_page_in_exactly_one_section(result)
        assert [(s.page_ids, s.classification) for s in result.sections] == [
            (["1", "2"], "invoice"),
            (["3", "4"], "receipt"),
        ]
        assert result.pages["4"].classification == "receipt"
        assert _filled_issues(result.sections[0]) == []
        (issue,) = _filled_issues(result.sections[1])
        assert issue.severity == "warning"
        assert issue.stage == "classification"
        assert issue.section_id == result.sections[1].section_id
        assert issue.details == {"page_ids": ["4"]}
        assert result.status != Status.FAILED

    def test_a_gap_between_documents_joins_the_one_before_it(self):
        result = self._classify(
            6, [_bedrock_reply([_range(1, 2, "invoice"), _range(5, 6, "receipt")])]
        )
        self._assert_every_page_in_exactly_one_section(result)
        assert [(s.page_ids, s.classification) for s in result.sections] == [
            (["1", "2", "3", "4"], "invoice"),
            (["5", "6"], "receipt"),
        ]
        (issue,) = _filled_issues(result.sections[0])
        assert issue.details == {"page_ids": ["3", "4"]}
        assert _filled_issues(result.sections[1]) == []

    def test_a_leading_page_joins_the_first_document(self):
        """Nothing precedes page 1, so it joins the document after it — the
        first one, not merely some covered one."""
        result = self._classify(
            4, [_bedrock_reply([_range(2, 2, "invoice"), _range(3, 4, "receipt")])]
        )
        self._assert_every_page_in_exactly_one_section(result)
        assert [(s.page_ids, s.classification) for s in result.sections] == [
            (["1", "2"], "invoice"),
            (["3", "4"], "receipt"),
        ]
        (issue,) = _filled_issues(result.sections[0])
        assert issue.details == {"page_ids": ["1"]}
        assert _filled_issues(result.sections[1]) == []

    def test_a_complete_answer_records_nothing_and_is_used_as_is(self):
        service = _service()
        segments = [Segment(page_ids=["1", "2"], doc_class="invoice")]
        assert service._place_pages_no_segment_holds(segments, ["1", "2"]) is segments
        result = self._classify(
            2, [_bedrock_reply([_range(1, 1, "invoice"), _range(2, 2, "receipt")])]
        )
        assert all(_filled_issues(s) == [] for s in result.sections)

    def test_a_page_left_out_of_the_last_window_is_placed(self):
        """Windows [1-4], [4-7], [7-8]; the last one reports page 7 only."""
        replies = [
            _bedrock_reply([_range(1, 4, "invoice")]),
            _bedrock_reply([_range(1, 4, "invoice")]),
            _bedrock_reply([_range(1, 1, "invoice")]),
        ]
        result = self._classify(
            8, replies, packet={"window_pages": "4", "overlap_pages": "1"}
        )
        self._assert_every_page_in_exactly_one_section(result)
        assert [s.page_ids for s in result.sections] == [
            ["1", "2", "3", "4", "5", "6", "7", "8"]
        ]
        (issue,) = _filled_issues(result.sections[0])
        assert issue.details == {"page_ids": ["8"]}

    def test_a_page_whose_window_failed_is_not_given_a_neighbours_class(self):
        """No call answered for pages 3-4, so no class was decided for them; the
        window's failure is already in the document's errors."""
        result = self._classify(
            4,
            [_bedrock_reply([_range(1, 2, "invoice")]), RuntimeError("bad request")],
            packet={"window_pages": "2", "overlap_pages": "0"},
        )
        assert [s.page_ids for s in result.sections] == [["1", "2"]]
        assert _filled_issues(result.sections[0]) == []
        assert any("bad request" in e for e in result.errors)

    def test_a_page_after_a_failed_window_joins_the_document_after_it(self):
        """Windows [1-4], [5-8], [9-12] with no overlap; the middle one fails and
        the last reports 10-12. Page 9's predecessor, page 8, was answered by no
        call, so the page before it in a call that saw it does not exist: it
        joins the document after it, never the invoice across the gap."""
        result = self._classify(
            12,
            [
                _bedrock_reply([_range(1, 4, "invoice")]),
                RuntimeError("bad request"),
                _bedrock_reply([_range(2, 4, "receipt")]),
            ],
            packet={"window_pages": "4", "overlap_pages": "0"},
        )
        assert [(s.page_ids, s.classification) for s in result.sections] == [
            (["1", "2", "3", "4"], "invoice"),
            (["9", "10", "11", "12"], "receipt"),
        ]
        assert [len(_filled_issues(s)) for s in result.sections] == [0, 1]

    def test_a_page_joins_only_a_document_its_own_call_showed_beside_it(self):
        """Windows [1-4] and [5-8] with no overlap. Pages 5-6 were shown only to
        the second call, so the first call's invoice is no neighbour of theirs."""
        result = self._classify(
            8,
            [
                _bedrock_reply([_range(1, 2, "invoice")]),
                _bedrock_reply([_range(3, 4, "receipt")]),
            ],
            packet={"window_pages": "4", "overlap_pages": "0"},
        )
        self._assert_every_page_in_exactly_one_section(result)
        assert [(s.page_ids, s.classification) for s in result.sections] == [
            (["1", "2", "3", "4"], "invoice"),
            (["5", "6", "7", "8"], "receipt"),
        ]
        assert [_filled_issues(s)[0].details for s in result.sections] == [
            {"page_ids": ["3", "4"]},
            {"page_ids": ["5", "6"]},
        ]

    def test_an_overlap_page_both_windows_left_out_follows_the_earlier_window(
        self,
    ):
        """Windows [1-4] and [4-7]; neither reports page 4. It is the first page
        of the second window, which has nothing before it there, but the first
        window saw page 3 beside it — and the earlier window wins for an overlap
        page, as it does in the merge."""
        result = self._classify(
            7,
            [
                _bedrock_reply([_range(1, 3, "invoice")]),
                _bedrock_reply([_range(2, 4, "receipt")]),
            ],
            packet={"window_pages": "4", "overlap_pages": "1"},
        )
        self._assert_every_page_in_exactly_one_section(result)
        assert [(s.page_ids, s.classification) for s in result.sections] == [
            (["1", "2", "3", "4"], "invoice"),
            (["5", "6", "7"], "receipt"),
        ]

    def test_each_section_lists_only_its_own_placed_pages(self):
        result = self._classify(
            6, [_bedrock_reply([_range(1, 2, "invoice"), _range(4, 5, "receipt")])]
        )
        assert [s.page_ids for s in result.sections] == [
            ["1", "2", "3"],
            ["4", "5", "6"],
        ]
        assert [_filled_issues(s)[0].details for s in result.sections] == [
            {"page_ids": ["3"]},
            {"page_ids": ["6"]},
        ]

    def test_leading_pages_join_their_neighbour_when_segments_are_out_of_order(
        self,
    ):
        """The model listed the later document first. Page 1 joins the segment
        holding page 2, and the sections come out in page order."""
        result = self._classify(
            6, [_bedrock_reply([_range(4, 6, "receipt"), _range(2, 3, "invoice")])]
        )
        self._assert_every_page_in_exactly_one_section(result)
        assert [(s.page_ids, s.classification) for s in result.sections] == [
            (["1", "2", "3"], "invoice"),
            (["4", "5", "6"], "receipt"),
        ]
        assert _filled_issues(result.sections[0])[0].details == {"page_ids": ["1"]}
        assert _filled_issues(result.sections[1]) == []

    def test_several_leading_pages_keep_page_order(self):
        result = self._classify(4, [_bedrock_reply([_range(3, 4, "invoice")])])
        assert [s.page_ids for s in result.sections] == [["1", "2", "3", "4"]]
        assert _filled_issues(result.sections[0])[0].details == {"page_ids": ["1", "2"]}

    def test_a_window_holding_no_segment_places_nothing_of_its_own(self):
        """Not reachable through a call — a window whose answer holds no usable
        segment fails — but if one ever were, its pages have no neighbour in
        their own call and are left out rather than given the other window's
        class."""
        segments = [Segment(page_ids=["1", "2"], doc_class="invoice")]
        placed = ClassificationService._place_pages_no_segment_holds(
            segments, [["1", "2"], ["3", "4"]]
        )
        assert [s.page_ids for s in placed] == [["1", "2"]]
        assert [s.filled_page_ids for s in placed] == [[]]

    def test_recording_twice_leaves_one_issue(self):
        result = self._classify(3, [_bedrock_reply([_range(1, 2, "invoice")])])
        ClassificationService._record_filled_page_issues(
            result,
            [Segment(page_ids=["1", "2", "3"], filled_page_ids=["3"])],
        )
        assert len(_filled_issues(result.sections[0])) == 1

    def test_one_section_for_the_document_is_not_revoted(self):
        """``sectionSplitting: disabled`` already puts every page in the one
        section. Placing the left-out pages would only add them to the vote for
        its class — here turning invoice (2 pages) into receipt (1 + 2)."""
        result = self._classify(
            5,
            [_bedrock_reply([_range(1, 2, "invoice"), _range(3, 3, "receipt")])],
            document_shape={"sectionSplitting": "disabled"},
        )
        assert [(s.page_ids, s.classification) for s in result.sections] == [
            (["1", "2", "3", "4", "5"], "invoice")
        ]
        assert _filled_issues(result.sections[0]) == []

    def test_one_section_per_page_still_gets_every_page(self):
        result = self._classify(
            3,
            [_bedrock_reply([_range(1, 2, "invoice")])],
            document_shape={"sectionSplitting": "page"},
        )
        assert [(s.page_ids, s.classification) for s in result.sections] == [
            (["1"], "invoice"),
            (["2"], "invoice"),
            (["3"], "invoice"),
        ]
        assert [len(_filled_issues(s)) for s in result.sections] == [0, 0, 1]


# --------------------------------------------------------------------------
# A one-window reply that lists documents out of page order
# --------------------------------------------------------------------------


@pytest.mark.unit
class TestASingleWindowReplyIsPutInPageOrder:
    """Sections are numbered in segment order, and evaluation pairs each section
    with the baseline's of the same ``section_id``. The multi-window merge folds
    per-page verdicts in page order, so it always produced page order; a packet
    small enough for one window used the reply's order as given, so the same
    packet was numbered differently depending on whether it was windowed."""

    REPLY = [_range(3, 4, "receipt"), _range(1, 2, "invoice")]

    def _classify(self, page_count: int, replies, **service_kwargs) -> Document:
        service = _service(**service_kwargs)
        with (
            patch("idp_common.s3.get_text_content", return_value="page text"),
            patch("idp_common.image.prepare_image", return_value=_png()),
            patch.object(service, "_invoke_bedrock_model", side_effect=replies),
        ):
            return service.packet_classify_document(_document(page_count))

    @staticmethod
    def _sections(document: Document):
        return [(s.section_id, s.page_ids, s.classification) for s in document.sections]

    def test_sections_are_numbered_in_page_order(self):
        result = self._classify(4, [_bedrock_reply(self.REPLY)])
        assert self._sections(result) == [
            ("1", ["1", "2"], "invoice"),
            ("2", ["3", "4"], "receipt"),
        ]

    def test_one_window_and_two_windows_agree(self):
        """The windowed run is the reference: its merge sorts by construction."""
        windowed = self._classify(
            4,
            [
                _bedrock_reply([_range(1, 2, "invoice")]),
                _bedrock_reply([_range(1, 2, "receipt")]),
            ],
            packet={"window_pages": "2", "overlap_pages": "0"},
        )
        single = self._classify(4, [_bedrock_reply(self.REPLY)])
        assert self._sections(single) == self._sections(windowed)

    def test_order_is_by_page_number_not_by_id_string_or_class(self):
        """Past page 9 a string sort puts "10" before "2", and these classes in
        page order are not alphabetical, so neither ordering passes for this one."""
        reply = [
            _range(10, 12, "invoice"),
            _range(2, 9, "receipt"),
            _range(1, 1, "invoice"),
        ]
        result = self._classify(12, [_bedrock_reply(reply)])
        assert [
            (s.section_id, s.page_ids[0], s.classification) for s in result.sections
        ] == [
            ("1", "1", "invoice"),
            ("2", "2", "receipt"),
            ("3", "10", "invoice"),
        ]

    def test_a_tie_under_disabled_goes_to_the_earliest_page(self):
        """``sectionSplitting: disabled`` breaks a page-count tie by the earliest
        segment, documented as the earliest page; with the reply's order that
        was whichever document the model happened to list first."""
        result = self._classify(
            4,
            [_bedrock_reply(self.REPLY)],
            document_shape={"sectionSplitting": "disabled"},
        )
        assert self._sections(result) == [("1", ["1", "2", "3", "4"], "invoice")]
