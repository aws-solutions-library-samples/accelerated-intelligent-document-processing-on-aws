# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Section classification by a decision model.

``split_then_classify.section_classification.method: decision_model``. Each section
becomes one ``choice`` question whose options are the configured classes, each
described by its ``description``. The answer comes back as a distribution over the
classes. Its top probability is the section's confidence and the whole distribution
is its ``classification_candidates``, in the shape the LLM path writes, so section
forming, HITL and extraction do not change.

With ``input`` ``text`` or ``both`` the section's pages are joined into one state,
cut from the end so the request fits ``decision_model.max_input_tokens`` (an
estimate; see ``idp_common.decision_model.budget``). The first page is kept whole
when it fits. Text past the cut is never sent, so a class cue only there is not
seen. A section whose text would be cut to nothing, or to little more than its
``Page N:`` lines (the question and images fill most of the limit), is not sent: the
call is refused and the section fails like any refused call, rather than being
classified from no evidence. So is a section whose question and images alone are
over the limit, in every ``input`` mode.

A failed call fails its section: the segment keeps no class and the error is
recorded on it, exactly as an LLM labeling call that fails. A request the client
reports as ``retry_later`` (throttled or refused for capacity past its retries, or a
connection that never opened) is raised as ``TransientError`` instead, so the
classification step is retried (#2034). A read timeout or a dropped connection still
fails the section, because the invocation may still be running and billing. Either
way it is never converted into an LLM call. ``low_confidence`` is the only route to
another labeler. It applies to an answer below ``min_confidence``, never to an
error, and is off at its default of 0.
"""

from __future__ import annotations

import json
import logging
import threading
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Tuple

from idp_common import utils
from idp_common.decision_model import (
    ChoiceAnswer,
    ChoiceQuestion,
    DecisionModelUnavailable,
    SystemOneRequest,
    client_from_config,
    encode_image,
    estimate_tokens,
    fit_text,
    require_room,
    state_budget,
)
from idp_common.utils.transient_errors import TransientError

if TYPE_CHECKING:
    from idp_common.models import Document

logger = logging.getLogger(__name__)

#: The metering context, beside ``SectionClassification/bedrock/...``.
METERING_CONTEXT = "SectionClassification"

#: The line in front of each page's text in a section's state.
PAGE_HEADER = "Page {ordinal}:\n"

#: The question's name in the request and the answer.
QUESTION_NAME = "doc_class"

#: (class, confidence, candidates, reason, metering, validation_error): the tuple
#: ``ClassificationService._invoke_with_class_validation`` returns.
LabelResult = Tuple[
    str,
    Optional[float],
    List[Dict[str, Any]],
    Optional[str],
    Dict[str, Any],
    Optional[str],
]


class DecisionModelSectionLabeler:
    """Labels split-then-classify sections with one ``choice`` question each."""

    def __init__(self, service: Any, section_cfg: Any):
        self.service = service
        self.cfg = section_cfg.decision_model
        self.low_confidence = section_cfg.low_confidence
        # A class's decision-model description when it has one, else its
        # description: the LLM-oriented text cost this labeler about 14 points of
        # accuracy against short visual wording (#2040).
        self.criteria: Dict[str, Optional[str]] = {
            doc_type.type_name: (
                (doc_type.decision_model_description or "").strip()
                or doc_type.description
                or None
            )
            for doc_type in service.document_types
            if doc_type.type_name
        }
        self.label_map: Dict[str, str] = dict(self.cfg.label_map or {})
        self._client = None
        self._client_lock = threading.Lock()

    @property
    def client(self):
        # Built on first use, so a configuration with a single class (which never
        # calls the model) needs no endpoint.
        with self._client_lock:
            if self._client is None:
                self._client = client_from_config(self.cfg, region=self.service.region)
            return self._client

    def build_request(
        self,
        document: "Document",
        pages_content: Dict[str, str],
        page_ids: List[str],
    ) -> SystemOneRequest:
        """The request for one section: its pages as the state, one choice question."""
        page_ids = page_ids[: self.cfg.max_pages]
        mode = self.cfg.input
        state = ""
        if mode in ("text", "both"):
            state = "\n\n".join(
                PAGE_HEADER.format(ordinal=ordinal) + pages_content.get(page_id, "")
                for ordinal, page_id in enumerate(page_ids, start=1)
            )
        images: List[str] = []
        if mode in ("images", "both"):
            loaded = self.service._load_packet_page_images(
                document, page_ids, stage=self.service.STAGE_SECTION_CLASSIFICATION
            )
            if not loaded and mode == "images":
                raise ValueError(
                    "decision_model.input is 'images' but no page image could be "
                    f"loaded for pages {', '.join(page_ids)}"
                )
            images = [encode_image(image_bytes) for _, image_bytes in loaded]
        question = ChoiceQuestion(
            instructions=self.cfg.instructions, criteria=self.criteria
        )
        # The question counts in full, every class description with it, and so do
        # the images. Cutting from the end keeps the first page whole whenever it
        # fits; text past the cut is never sent, so the model never reads it, and
        # text that would be cut to nothing is refused rather than sent empty.
        # The question and images alone are checked first, in every mode, so a
        # request ``images`` mode would send oversize is refused here, naming why.
        question_tokens = estimate_tokens(json.dumps(question.model_dump(mode="json")))
        max_input_tokens = int(self.cfg.max_input_tokens)
        pages = ", ".join(page_ids)
        require_room(max_input_tokens, question_tokens, len(images), f"pages {pages}")
        budget = state_budget(max_input_tokens, question_tokens, len(images))
        # The "Page N:" lines are not evidence: a cut that keeps little more than
        # them is refused rather than classified from no page text.
        headers = [
            PAGE_HEADER.format(ordinal=ordinal)
            for ordinal in range(1, len(page_ids) + 1)
        ]
        return SystemOneRequest(
            state=fit_text(state, budget, f"the text of pages {pages}", headers),
            images=images,
            questions={QUESTION_NAME: question},
        )

    def label(
        self,
        document: "Document",
        pages_content: Dict[str, str],
        page_ids: List[str],
        label: str,
        llm_label: Callable[[], LabelResult],
    ) -> LabelResult:
        """Label one section. ``llm_label`` is called only for ``low_confidence: llm``."""
        if len(self.criteria) < 2:
            # A choice needs two options; with one class there is nothing to decide.
            only = next(iter(self.criteria), self.service._fallback_class())
            return only, None, [], "Only one class is configured.", {}, None

        request = self.build_request(document, pages_content, page_ids)
        try:
            result = self.client.decide(request, METERING_CONTEXT)
        except DecisionModelUnavailable as e:
            # The client decides which of its failures a step retry may repeat:
            # only a request that never ran. Section classification does not
            # second-guess it from the exception chain, which would also retry a
            # read timeout on an invocation that may still be running (#2034).
            if e.retry_later:
                raise TransientError(e, where=f"Decision model for {label}") from e
            raise
        answer = result.response.answers.get(QUESTION_NAME)
        if not isinstance(answer, ChoiceAnswer):
            raise ValueError(
                f"decision model returned no choice answer for {label}: "
                f"{result.response.answers!r}"
            )

        candidates = self._candidates(answer.probabilities)
        choice = self.label_map.get(answer.choice, answer.choice)
        # The section's confidence, and what low_confidence.min_confidence is
        # compared against, is the chosen class's PROBABILITY, not the answer's
        # normalised `confidence` field: a probability reads the same whatever the
        # number of classes, it is what the class-confidence code reads from LLM
        # candidates, and it is what was measured. Looked up under the model's own
        # label, before label_map renames it.
        probability = float(answer.probabilities.get(answer.choice, 0.0))
        reason = (
            f"Decision model {result.response.model}: {choice} "
            f"(probability {probability:.3f})"
        )
        metering = result.metering

        if choice not in self.service.valid_doc_types:
            fallback = self.service._fallback_class()
            invalid = (
                f"Decision model returned '{answer.choice}' for {label}, which "
                f"maps to no configured class; assigned fallback '{fallback}'"
            )
            logger.error(invalid)
            return fallback, None, candidates, reason, metering, invalid

        threshold = float(self.low_confidence.min_confidence or 0.0)
        if threshold > 0 and probability < threshold:
            if self.low_confidence.on_low_confidence == "llm":
                logger.info(
                    "Decision model probability %.3f for %s is below "
                    "min_confidence %.3f; labeling it with the LLM",
                    probability,
                    label,
                    threshold,
                )
                llm = llm_label()
                return (
                    llm[0],
                    llm[1],
                    llm[2],
                    f"{reason}; below min_confidence {threshold:.3f}, so labeled "
                    f"by the LLM: {llm[3] or ''}".rstrip(": "),
                    utils.merge_metering_data(metering, llm[4]),
                    llm[5],
                )
            fallback = self.service._fallback_class()
            low = (
                f"Decision model probability {probability:.3f} for {label} is below "
                f"min_confidence {threshold:.3f}; assigned fallback '{fallback}'"
            )
            logger.warning(low)
            return fallback, None, candidates, reason, metering, low

        return choice, probability, candidates, reason, metering, None

    def _candidates(self, probabilities: Dict[str, float]) -> List[Dict[str, Any]]:
        """The distribution, most likely first, in the LLM path's candidate shape."""
        ranked = sorted(probabilities.items(), key=lambda kv: kv[1], reverse=True)
        return [
            {"class": self.label_map.get(name, name), "probability": round(float(p), 6)}
            for name, p in ranked
        ]
