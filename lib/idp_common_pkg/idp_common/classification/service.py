# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Classification service for documents using LLMs or SageMaker UDOP models.

This module provides a service for classifying documents using various backends:
1. Bedrock LLMs with text and image support
2. SageMaker UDOP models for multimodal document classification

Classification methods:
- multimodalPageLevelClassification: Page-by-page classification with document boundary detection
  using a sequence segmentation approach similar to BIO (Begin-Inside-Outside) tagging.
  Each page receives both a document type and a boundary indicator ("start" or "continue")
  to enable accurate segmentation of multi-document packets.
- textbasedHolisticClassification: Holistic document analysis for segment identification
  across the entire document packet at once.
"""

import copy
import dataclasses
import functools
import json
import logging
import os
import re
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import (
    Any,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
    Union,
)

import boto3
from botocore.exceptions import ClientError

from idp_common import bedrock, image, s3, utils
from idp_common.classification import schema_enforcement
from idp_common.classification.class_confidence import (
    add_confidence_key_to_output_format,
    append_class_confidence_block,
    resolve_class_and_confidence,
    resolve_top_k,
)
from idp_common.classification.decision_model_labeler import (
    DecisionModelSectionLabeler,
)
from idp_common.classification.embeddings_labeler import (
    EmbeddingSectionLabeler,
)
from idp_common.classification.models import (
    ClassificationResult,
    DocumentClassification,
    DocumentSection,
    DocumentType,
    PageClassification,
    Segment,
)
from idp_common.classification.page_order import (
    PAGE_ORDER_ISSUE_CODE,
    PAGE_ORDER_PRINTED,
    PageOrderPlan,
    plan_printed_page_order,
)
from idp_common.config.models import IDPConfig
from idp_common.config.schema_constants import (
    REF_FIELD,
    SCHEMA_ITEMS,
    SCHEMA_PROPERTIES,
    SCHEMA_TYPE,
    TYPE_ARRAY,
    TYPE_OBJECT,
    UNCLASSIFIED_CLASS,
    X_AWS_IDP_CLASSIFICATION,
    X_AWS_IDP_DECISION_MODEL_DESCRIPTION,
    X_AWS_IDP_DOCUMENT_NAME_REGEX,
    X_AWS_IDP_DOCUMENT_TYPE,
    X_AWS_IDP_EXCLUDE_FROM_PROCESSING,
    X_AWS_IDP_EXCLUSION_REASON,
    X_AWS_IDP_PAGE_CONTENT_REGEX,
)
from idp_common.config.schema_utils import deref_schema
from idp_common.document_attributes import prompt_block as attribute_prompt_block
from idp_common.document_image_placeholder import (
    check_document_image_placeholder,
    section_prompt_can_be_sent,
    strip_placeholder,
)
from idp_common.models import Document, ProcessingIssue, Section, Status
from idp_common.prompt_comments import strip_prompt_comments
from idp_common.utils import (
    extract_json_from_text,
    extract_structured_data_from_text,
)
from idp_common.utils.few_shot_example_builder import build_few_shot_examples_content
from idp_common.utils.ocr_markup import without_handwriting_markup
from idp_common.utils.transient_errors import is_transient_error, reraise_if_transient

logger = logging.getLogger(__name__)

# Why a page came back ``unclassified``, recorded in the page classification's
# ``metadata["unclassified_reason"]``. The two are not the same event and
# ``_record_unclassified_page_issues`` reports them at different severities: a page
# the service had nothing to send may simply be empty, whereas a classification
# attempt that errored or ran out of retries went wrong.
UNCLASSIFIED_FAILED = "failed"
UNCLASSIFIED_NO_CONTENT = "no_content"

# The ``metadata["error"]`` of a page that OCR read as blank, classified with
# ``modality.images`` off: the one wording every path that finds such a page uses.
NO_CONTENT_IMAGES_OFF_MESSAGE = (
    "No content available for classification: the page has no OCR text and page "
    "images are not sent (modality.images is off)"
)

# ``metadata`` key on a page classification pinned to a document-name regex
# class: the class the page had before the pin (see ``_pin_page_class``).
CLASS_BEFORE_PIN_KEY = "class_before_pin"

# Which call's configuration is being resolved. These are not three
# classification *methods* — they are the one call of the combined strategy, and
# the two calls of the split-then-classify strategy, which need different prompts,
# may use different models, and are metered separately so that a
# split-then-classify deployment's cost table shows where the money went instead
# of summing both under one line.
#
# ⚠️ Do not end an identifier here in a password-wordlist word such as `_PASS`:
# Bandit's B105 matches the NAME, and SRT promotes B105 to HIGH unconditionally.
STAGE_CLASSIFICATION = "classification"
STAGE_SPLITTING = "splitting"
STAGE_SECTION_CLASSIFICATION = "section_classification"

#: Where each call's settings live under ``classification`` (config format 0.9),
#: for messages that have to name the setting to change.
STAGE_CALL_PATH = {
    STAGE_CLASSIFICATION: "combined.llm",
    STAGE_SPLITTING: "split_then_classify.splitting.llm",
    STAGE_SECTION_CLASSIFICATION: "split_then_classify.section_classification.llm",
}


def _numeric_id(page_id: str) -> float:
    """Sort key for page IDs: numeric where they are numbers, last otherwise."""
    return int(page_id) if str(page_id).isdigit() else float("inf")


def _stage_llm(classification: Any, stage: str) -> Any:
    """The model-settings block for ``stage`` under ``classification``."""
    if stage == STAGE_SECTION_CLASSIFICATION:
        return classification.split_then_classify.section_classification.llm
    if stage == STAGE_SPLITTING:
        return classification.split_then_classify.splitting.llm
    return classification.combined.llm


def apply_modality_to_prompt(task_prompt: str, classification: Any, stage: str) -> str:
    """Rewrite a prompt template so its placeholders match the call's modality.

    Only an **explicitly set** flag causes a rewrite; an inferred one agrees
    with the template by construction, so the overwhelmingly common path
    returns the operator's prompt untouched.

    Removal takes out every occurrence of the placeholder, so the content is
    neither sent nor paid for. A placeholder's wrapping element goes with it when
    the element contains nothing else — ``<document-image>{DOCUMENT_IMAGE}
    </document-image>`` becomes nothing rather than an empty tag pair, because an
    empty element announcing a modality that is switched off is a misleading
    thing to put in a prompt (``strip_placeholder``).

    Addition appends a wrapped placeholder at the end of the template. The
    position is a guess — the operator's prompt said nothing about where the
    content goes — so it is both the least surprising choice (the content is
    the last thing the model reads) and logged, since a prompt the operator
    did not write is something they need to be able to see.
    """
    modality = _stage_llm(classification, stage).modality
    result = task_prompt

    for flag, placeholder, element in (
        (modality.text, "{DOCUMENT_TEXT}", "document-ocr-data"),
        (modality.images, "{DOCUMENT_IMAGE}", "document-image"),
    ):
        if flag is None:
            continue
        present = placeholder in result
        if flag and not present:
            result = f"{result.rstrip()}\n\n<{element}>\n{placeholder}\n</{element}>\n"
            logger.info(
                "classification.%s.modality turned %s on but the task prompt "
                "had no %s placeholder; appended one.",
                STAGE_CALL_PATH[stage],
                element,
                placeholder,
            )
        elif not flag and present:
            result = strip_placeholder(result, placeholder, element)
            logger.info(
                "classification.%s.modality turned %s off; removed %s from the "
                "task prompt so the content is neither sent nor paid for.",
                STAGE_CALL_PATH[stage],
                element,
                placeholder,
            )

    return result


#: (model, mode, call, reason) of each packet schema-enforcement skip already
#: logged as a warning, so a repeated skip is logged once per container.
_SCHEMA_SKIP_WARNED: set = set()


def _class_confidence_block(confidence_cfg: Any, packet: bool) -> str:
    """The class-confidence instruction block for ``confidence_cfg.mode``, or "".

    The packet variant names the key it goes in and scopes the instruction per
    segment; the page one speaks about "this page". Falling back to the page block
    keeps a custom configuration written before packet granularity working rather
    than silently dropping the request. An empty result means no confidence is
    requested, which the packet schema follows too (#2041).
    """
    if confidence_cfg.mode == "topk":
        return (
            confidence_cfg.task_prompt_topk_packet or confidence_cfg.task_prompt_topk
            if packet
            else confidence_cfg.task_prompt_topk
        ) or ""
    if confidence_cfg.mode == "verbalized":
        return (
            confidence_cfg.task_prompt_verbalized_packet
            or confidence_cfg.task_prompt_verbalized
            if packet
            else confidence_cfg.task_prompt_verbalized
        ) or ""
    return ""


def compose_class_confidence_prompt(
    task_prompt: str, classification: Any, stage: str, num_classes: int
) -> str:
    """Splice the class-confidence instruction block in, when enabled.

    No-op when the mode is ``off``; the shipped default is ``topk``. A custom prompt that already carries a ``<class-confidence>``
    block is left alone (the splice is idempotent), and the response parser
    honours a ``confidence``/``candidates`` key regardless of this setting —
    the mode composes the *instruction*, it does not gate the *parsing*.
    """
    confidence_cfg = _stage_llm(
        classification,
        STAGE_SECTION_CLASSIFICATION
        if stage == STAGE_SECTION_CLASSIFICATION
        else STAGE_CLASSIFICATION,
    ).confidence
    mode = confidence_cfg.mode
    if mode == "off":
        return task_prompt

    if stage == STAGE_SPLITTING:
        # The splitting call reports no class, so there is no class to be
        # confident about. Scoring belongs to section classification, which
        # is where the class is
        # decided — and spending output tokens here would buy a number
        # describing nothing.
        return task_prompt

    # Section classification is always one call about one segment, so it
    # takes the PAGE block shape (one class, one score) regardless of how
    # the boundaries were found. The packet block describes a `segments`
    # array section classification does not return.
    packet = (
        classification.page_input_call().granularity
        == ClassificationService.GRANULARITY_PACKET
        and stage != STAGE_SECTION_CLASSIFICATION
    )

    block = _class_confidence_block(confidence_cfg, packet)
    top_k = (
        resolve_top_k(confidence_cfg.top_k_candidates, num_classes)
        if mode == "topk"
        else None
    )

    if not block:
        logger.warning(
            "classification.%s.confidence.mode=%s but its prompt block is "
            "empty; no confidence will be requested. Restore it from the "
            "system defaults (base-classification.yaml).",
            "split_then_classify.section_classification.llm"
            if stage == STAGE_SECTION_CLASSIFICATION
            else "combined.llm",
            mode,
        )
        return task_prompt

    composed = append_class_confidence_block(
        task_prompt, strip_prompt_comments(block), top_k
    )
    if composed is not task_prompt:
        logger.info(
            "Requesting class confidence in %s mode%s",
            mode,
            f" (top {top_k} candidates)" if top_k else "",
        )
    # The shipped prompts end by asking for "the exact JSON format specified in
    # <output-format>", and a model that follows that example literally leaves
    # out a key the example does not show (GitHub #2039). So a shipped output
    # format gains the key; an operator's own is left as written, and a reply
    # that omits the key is recorded as a processing issue instead.
    if "<class-confidence>" in task_prompt:
        # The operator wrote their own confidence instruction, which may ask for
        # a different key than the mode's; adding the mode's key to the example
        # would contradict it.
        return composed
    if stage == STAGE_SECTION_CLASSIFICATION:
        shipped_path: tuple = (
            "split_then_classify",
            "section_classification",
            "llm",
            "task_prompt",
        )
    else:
        shipped_path = ("combined", "packet" if packet else "page", "task_prompt")
    return add_confidence_key_to_output_format(
        composed,
        shipped_classification_prompt(*shipped_path),
        mode,
        per_segment=packet,
    )


def shipped_classification_prompt(*path: str) -> str:
    """One prompt from the shipped ``classification`` defaults, by path, or ``""``.

    What the service sends for a stage prompt left empty (``_stage_prompt``), so
    ``validate_config`` reads the same text for one.
    """
    node: Any = ClassificationService._shipped_classification_defaults()
    for key in path:
        if not isinstance(node, dict):
            return ""
        node = node.get(key)
    # The shipped defaults carry their contract as prompt comments, and this
    # read bypasses the runtime config reader that removes them elsewhere.
    return strip_prompt_comments(node) if isinstance(node, str) else ""


def classification_task_prompt_as_sent(
    task_prompt: str, classification: Any, stage: str, num_classes: int
) -> str:
    """The task prompt template a classification call sends, from the configured one.

    ``task_prompt`` is the configured template with prompt comments removed.
    Modality normalisation runs BEFORE the class-confidence splice: the splice
    positions its block relative to the document/cache-point marker, and
    rewriting placeholders afterwards could move content across it. The service
    builds every call's prompt through this, and ``validate_config`` judges the
    ``{DOCUMENT_IMAGE}`` rule on its result, so the two count the same
    placeholders — including one written inside a confidence block.
    """
    return compose_class_confidence_prompt(
        apply_modality_to_prompt(task_prompt, classification, stage),
        classification,
        stage,
        num_classes,
    )


# Bounds on what a classification ProcessingIssue's ``root_cause`` may carry. The
# text comes from model output or a service error message, and the issue rides to
# DynamoDB inside the section map, whose 400 KB item ceiling the assessment path
# guards explicitly while ``serialize_processing_issues`` truncates nothing.
_MAX_ISSUE_DETAIL_CHARS = 500
_MAX_ISSUE_DETAILS = 3

# The one classification issue whose text names sections across the whole
# document (``_record_missing_confidence_issue``), so it is the one that has to
# bound itself rather than rely on a section's page count.
MISSING_CONFIDENCE_CODE = "classification_confidence_missing"
_MAX_SECTIONS_NAMED = 20
_MAX_IDS_IN_DETAILS = 100


@dataclass
class PageContextData:
    """Data class for page context information."""

    page_id: str
    text_content: Optional[str] = None
    image_content: Optional[bytes] = None


def aggregate_page_confidence(values: List[Optional[float]]) -> Optional[float]:
    """Aggregate per-page classification confidence to one section score.

    Returns the MINIMUM, and ``None`` (not scored) if the list is empty or if
    ANY page is unscored.

    Two deliberate choices:

    - **min, not mean.** A mean hides the single page the classifier was unsure
      about, which is exactly the page a reviewer needs to look at; and a
      section's class cannot be more certain than its least certain page.
    - **``None`` absorbs.** If any page in the section has no score, the section
      genuinely has no score — reporting the min of the *scored* subset would
      quietly present a partial aggregate as a whole-section number.
    """
    if not values:
        return None
    if any(v is None for v in values):
        return None
    return min(v for v in values if v is not None)


_CLASSIFICATION_METHOD_REMOVED = (
    "ClassificationService.classification_method was removed in config format "
    "0.8. Set `classification.combined.granularity` ('page' or 'packet') and, if "
    "you want it explicit, `classification.combined.llm.modality.text` / "
    "`.images` in the config instead; a stored config carrying the old key is "
    "converted on read. The resolved value is readable as `service.granularity`."
)


#: Bedrock's own wording when a request carries images a model cannot take. Matched
#: loosely and used only to APPEND a hint to the original error, never to replace
#: it, so a false match costs one unhelpful sentence rather than a wrong diagnosis.
_IMAGE_REFUSAL_MARKERS = (
    "image",
    "multimodal",
    "vision",
    "modality",
)


def _looks_like_an_image_refusal(exc: Exception) -> bool:
    """Whether ``exc`` reads like a model refusing image content.

    Deliberately permissive on the message and strict on the caller: the caller
    only consults this when the request actually carried images, so the worst case
    is appending an image hint to an image-shaped error that had another cause.
    """
    from idp_common.utils.bedrock_utils import (
        is_image_request_rejection,
        is_input_token_overflow,
    )

    text = str(exc).lower()
    if not any(marker in text for marker in _IMAGE_REFUSAL_MARKERS):
        return False
    # A request too large for the model, or images it rejects for their size or
    # number, is a request the model DOES accept images on: the remedy is a
    # smaller request or smaller pages, and "turn images off" would discard the
    # input for nothing. Judged by the shared matchers extraction uses rather
    # than by more words here, so the two cannot drift apart.
    if is_input_token_overflow(exc) or is_image_request_rejection(exc):
        return False
    # ⚠️ Not every image-shaped error is a CAPABILITY refusal, and the remedy
    # differs: "set modality.images to false" is wrong advice for an image that
    # was too large or badly encoded, which is a sizing or upstream problem on a
    # model that does accept images. Screened here along with throttles and
    # timeouts, which can also mention an image.
    return not any(
        benign in text
        for benign in (
            "throttl",
            "timed out",
            "timeout",
            "too many requests",
            "exceeds",
            "too large",
            "maximum size",
            "base64",
            "decode",
            "malformed",
            "invalid image",
        )
    )


def _is_content_filter_block(error: BaseException) -> bool:
    """``bedrock_utils.is_content_filter_block``, imported where it is used as the
    other ``bedrock_utils`` matchers in this module are."""
    from idp_common.utils.bedrock_utils import is_content_filter_block

    return is_content_filter_block(error)


def _content_filter_detail(error: BaseException) -> str:
    """The issue text for a classification reply a content filter withheld."""
    from idp_common.utils.bedrock_utils import content_block_wording

    blocker, remedy = content_block_wording(error, "classification model")
    return (
        f"{blocker[0].upper()}{blocker[1:]} the classification model's "
        f"reply ({type(error).__name__}: {error}). Review the page(s), or {remedy}"
    )


def _count_image_blocks(content: Any) -> int:
    """Image blocks in a Bedrock request body, at any nesting this builder emits."""
    if isinstance(content, dict):
        if "image" in content:
            return 1
        return sum(_count_image_blocks(v) for v in content.values())
    if isinstance(content, list):
        return sum(_count_image_blocks(v) for v in content)
    return 0


def _annotate_image_refusal(
    exc: Exception, content: Any, config: Dict[str, Any]
) -> None:
    """Append a hint naming ``modality.images`` when a model refuses the images.

    ⚠️ A model that does not accept images refuses the request, and its own
    message does not mention the setting that caused it — so the operator sees a
    Bedrock validation error with no reason to look at the call's
    ``modality.images``.

    This is done at the call rather than refused when a configuration is saved,
    because deciding it up front needs a per-model vision list this repository
    does not have (``model_config_limits.yaml`` carries token limits only) and
    which would go stale every time a model is added — a stale entry refuses a
    configuration for a model that *does* accept images, which is worse than the
    error it replaces. Bedrock already knows; the only thing missing was the
    pointer.

    ⚠️ **Mutates ``args`` rather than re-raising a new instance.** ``raise
    type(exc)(msg)`` fails on the one class this path actually receives:
    botocore's ``ClientError.__init__`` takes ``(error_response,
    operation_name)``, so rebuilding it from a single string throws ``TypeError``
    inside the handler and the operator ends up with less information than before
    this existed. Mutating keeps the class, the traceback and every attribute.

    Does nothing unless the request actually carried images, so an error with
    another cause is never mis-attributed. Issue #1524.
    """
    images = _count_image_blocks(content)
    if not images or not _looks_like_an_image_refusal(exc):
        return
    model = config.get("model_id") or "this model"
    setting = (
        f"classification.{STAGE_CALL_PATH.get(str(config.get('stage')), 'combined.llm')}"
        ".modality.images"
    )
    hint = (
        f"This classification request carried {images} page image(s) because "
        f"{setting} is on. If {model} does not accept images, set {setting} to "
        f"false, or choose a model that does."
    )
    try:
        exc.args = (f"{exc}\n{hint}",) + tuple(exc.args[1:])
    except Exception:  # pragma: no cover - an exception with read-only args
        pass


class _TransientCallFailure:
    """Stops a pool of model calls at its first transient failure, then raises it.

    A section classification segment or a splitting call that fails with a throttle
    or another transient error (``is_transient_error``) is not recorded on its
    section. Recorded, it became a string in ``document.errors``, and ProcessResults
    then failed the whole document with a plain ``Exception`` that no retrier
    matches, so one throttled call lost the packet (#2034). Raised as
    ``TransientError`` instead, it reaches ``ClassificationStep``'s retrier, which
    runs the whole step again from the OCR output with its longer backoff.

    The first transient failure cancels every call the pool has not started,
    because the retry makes those calls anyway. Calls already running finish, and
    their results are discarded with the rest of the attempt. Deterministic
    failures are not this class's business: they keep their per-section handling.
    """

    def __init__(self, futures: Iterable[Future]):
        self._futures = list(futures)
        self.first: Optional[Tuple[str, BaseException]] = None
        self.count = 0

    def record(self, where: str, exc: BaseException) -> None:
        self.count += 1
        logger.warning("%s failed with a transient error: %s", where, exc)
        if self.first is None:
            self.first = (where, exc)
            for future in self._futures:
                future.cancel()

    def raise_first(self, metering: Dict[str, Any]) -> None:
        """Raise the first transient failure as ``TransientError``, if there was one.

        ``metering`` is the usage of the pool's calls that completed. It goes onto
        the raised error with the failed call's own (``utils.failure_metering``),
        so the classification handler can record what the failed attempt spent
        before the step is retried (#2122).
        """
        if self.first is None:
            return
        where, exc = self.first
        logger.error(
            "%d call(s) failed with a transient error; raising the first so the "
            "classification step is retried",
            self.count,
        )
        reraise_if_transient(
            exc,
            where=where,
            metering=utils.merge_metering_data(
                copy.deepcopy(metering), utils.failure_metering(exc)
            ),
        )


class UnusablePacketReply(ValueError):
    """A packet call's reply that arrived, was billed, and cannot be used.

    Raised by ``ClassificationService._run_packet_window_call`` with the call's
    metering attached (``utils.attach_failure_metering``), so the window loop can
    count it and, when an earlier answer is in hand, keep that answer (#2035). A
    ``ValueError`` because the plain ``ValueError`` it replaces was one.
    """


class UnusableSegments(UnusablePacketReply):
    """A packet reply that parsed as JSON and is not usable as segments.

    Either the JSON was not an object holding a ``segments`` array (a bare array,
    a string, a number), or every segment was rejected by
    ``_parse_model_segments``: not an object, a required key missing, unreadable
    or reversed page ordinals, a ``type`` that is not a string, or no page of the
    document covered. Unlike an empty or cut-off reply this is a slip in the
    reply's format, so the window loop re-prompts for it once, on the same budget
    as a reply that is not JSON (#2695).
    """

    # Defaulted so the exception survives pickling and copying, which rebuild
    # it from ``args`` (the message) alone.
    def __init__(self, message: str, required_keys: Sequence[str] = ()):
        super().__init__(message)
        self.required_keys = tuple(required_keys)


#: How much of a rejected segment's key names a warning may show. The names come
#: from the model's reply, which can quote document text, so they are cut and
#: capped, and the values are never logged. The bound is the one
#: ``idp_common.utils`` applies to every value a classification log line takes
#: from a reply.
_LOGGED_KEY_NAME_CHARS = utils.LOGGED_REPLY_TEXT_CHARS
_LOGGED_KEY_NAMES = utils.LOGGED_REPLY_VALUES


def _required_segment_keys(require_class: bool) -> Tuple[str, ...]:
    """The keys every segment of a packet reply must carry."""
    return ("ordinal_start_page", "ordinal_end_page") + (
        ("type",) if require_class else ()
    )


def _capped(names: List[str]) -> List[str]:
    """Cut each name and cap how many a log line shows."""
    return utils.logged_reply_values(names)


def _logged_key_names(segment: Dict[str, Any]) -> List[str]:
    """The key names of a rejected segment, cut and capped for a log line."""
    return _capped([str(k) for k in segment])


def _logged_class_names(classes: Iterable[Any]) -> List[str]:
    """Class names a reply reported, cut and capped for a log line.

    A class outside the vocabulary is text the model wrote, which can quote the
    document, so it is bounded like a key name.
    """
    return _capped(sorted({str(c) if c else "(empty)" for c in classes}))


class ClassificationService:
    """Service for classifying documents using various backends."""

    # Configuration for the SageMaker retry mechanism
    MAX_RETRIES = 7
    INITIAL_BACKOFF = 2  # seconds
    MAX_BACKOFF = 300  # 5 minutes

    # Granularity: how many calls classification makes. Orthogonal to modality
    # (what each call sees) — which is the whole point of replacing the two
    # `classificationMethod` values, each of which bundled one of each.
    GRANULARITY_PAGE = "page"
    GRANULARITY_PACKET = "packet"

    # What a packet call does when no page has text; see _packet_text_verdict.
    PACKET_TEXT_SEND = "send"
    PACKET_TEXT_BLANK = "blank"
    PACKET_TEXT_REFUSE = "refuse"

    # ⚠️ `classification_method` is removed, and it refuses rather than
    # disappearing. Reading a removed attribute raises on its own; **assigning
    # one does not** — Python creates an instance attribute and nothing reads it,
    # so `service.classification_method = "textbasedHolisticClassification"`
    # would look like it switched the service to packet granularity and silently
    # do nothing. That assignment was a documented way to switch methods and the
    # shipped notebooks used it, so out-of-tree code doing it is the expected
    # case rather than a hypothetical one. A failure that names the replacement
    # is the only useful answer here.
    @property
    def classification_method(self):
        raise AttributeError(_CLASSIFICATION_METHOD_REMOVED)

    @classification_method.setter
    def classification_method(self, _value):
        raise AttributeError(_CLASSIFICATION_METHOD_REMOVED)

    # Strategy: whether boundaries and classes come from one call or two.
    # See the note on STAGE_CLASSIFICATION above for why no name here ends in
    # a password-wordlist word such as `_PASS`.
    STRATEGY_COMBINED = "combined"
    STRATEGY_SPLIT_THEN_CLASSIFY = "split_then_classify"

    # Stage names, re-exported on the class for callers and tests.
    STAGE_CLASSIFICATION = STAGE_CLASSIFICATION
    STAGE_SPLITTING = STAGE_SPLITTING
    STAGE_SECTION_CLASSIFICATION = STAGE_SECTION_CLASSIFICATION

    # The metering context each stage's tokens are billed under. The combined
    # call is billed under `Classification`; split-then-classify splits into two
    # lines, which is what makes "is section classification actually cheaper
    # than labeling every page?" answerable from the cost table.
    STAGE_METERING_CONTEXT = {
        STAGE_CLASSIFICATION: "Classification",
        STAGE_SPLITTING: "Splitting",
        STAGE_SECTION_CLASSIFICATION: "SectionClassification",
    }

    # Soft cap on the number of schema attribute names emitted per class
    # when rendering the optional {CLASS_AND_ATTRIBUTE_NAMES_AND_DESCRIPTIONS}
    # placeholder. Prevents pathologically large schemas from bloating the
    # classification prompt. If a class exceeds the cap, the rendered list
    # is truncated and a "...(+N more)" suffix is appended, and a warning
    # is logged.
    MAX_ATTRIBUTES_PER_CLASS = 50

    # Hard ceiling on names the schema WALK itself will build, as opposed to the
    # soft cap above which truncates the walk's RESULT. Needed because $ref
    # dereferencing lets a non-cyclic $defs DAG be re-entered on every sibling
    # branch, so a small schema can expand combinatorially (a 2 KB schema with a
    # 3-way fan-out 12 levels deep produced ~265K names, and 16 deep ~14M) —
    # unbounded work in a Lambda that the result-level cap never sees. Set well
    # above MAX_ATTRIBUTES_PER_CLASS so the "...(+N more)" overflow count stays
    # accurate for every schema anyone would legitimately author.
    _MAX_WALK_NAMES = 10 * MAX_ATTRIBUTES_PER_CLASS

    def __init__(
        self,
        region: str | None = None,
        max_workers: int = 20,
        config: dict[str, Any] | IDPConfig | None = None,
        backend: str = "bedrock",
        cache_table: str | None = None,
    ):
        """
        Initialize the classification service.

        Args:
            region: AWS region for backend services
            max_workers: Maximum number of concurrent workers
            config: Configuration dictionary or IDPConfig model
            backend: Classification backend to use ('bedrock' or 'sagemaker')
            cache_table: Optional DynamoDB table name for caching classification results
        """
        # Convert dict to IDPConfig if needed
        if config is not None and isinstance(config, dict):
            config_model: IDPConfig = IDPConfig(**config)
        elif config is None:
            config_model = IDPConfig()
        else:
            config_model = config

        self.config = config_model
        self.region = region or os.environ.get("AWS_REGION")
        self.max_workers = max_workers
        self.document_types = self._load_document_types()
        self.valid_doc_types: Set[str] = {dt.type_name for dt in self.document_types}
        self.has_single_class = len(self.document_types) == 1
        self.single_class_name = (
            self.document_types[0].type_name if self.has_single_class else None
        )
        self.backend = backend.lower()

        # Initialize caching
        self.cache_table_name = cache_table or os.environ.get(
            "CLASSIFICATION_CACHE_TABLE"
        )
        self.cache_table = None
        if self.cache_table_name:
            dynamodb = boto3.resource("dynamodb", region_name=self.region)
            self.cache_table = dynamodb.Table(self.cache_table_name)  # pyright: ignore[reportAttributeAccessIssue]
            logger.info(
                f"Classification caching enabled using table: {self.cache_table_name}"
            )
        else:
            logger.info("Classification caching disabled")

        # Validate backend choice
        if self.backend not in ["bedrock", "sagemaker"]:
            logger.warning(f"Invalid backend '{backend}', falling back to 'bedrock'")
            self.backend = "bedrock"

        # Initialize backend-specific clients
        if self.backend == "bedrock":
            # Get model_id from typed config (type-safe access)
            model_id = self._call().model
            if not model_id:
                raise ValueError("No model ID specified in configuration for Bedrock")
            self.bedrock_model = model_id
            logger.info(
                f"Initialized classification service with Bedrock backend using model {model_id}"
            )
        else:  # sagemaker
            # Note: SageMaker endpoint name not in config models - use env var
            endpoint_name = os.environ.get("SAGEMAKER_ENDPOINT_NAME")
            if not endpoint_name:
                raise ValueError("No SageMaker endpoint name specified in environment")
            self.sm_client = boto3.client("sagemaker-runtime", region_name=self.region)
            self.sagemaker_endpoint = endpoint_name
            logger.info(
                f"Initialized classification service with SageMaker backend using endpoint {endpoint_name}"
            )

        # Get max pages for classification (1 to ALL). A page limit gives the
        # whole file one class from its first N pages, so it only means anything
        # when the file is one document. With boundary detection on, it would
        # collapse only files longer than N and section shorter ones normally —
        # a different answer per file in one run — so it is not applied.
        document_shape = self.config.classification.document_shape
        self.max_pages_for_classification = document_shape.maxPagesForClassification
        if (
            str(self.max_pages_for_classification).upper() != "ALL"
            and document_shape.sectionSplitting != "disabled"
        ):
            logger.warning(
                "classification.document_shape.maxPagesForClassification is %r but "
                "sectionSplitting is %r; the page limit applies only to 'disabled' "
                "(one section per document) and is ignored.",
                self.max_pages_for_classification,
                document_shape.sectionSplitting,
            )
            self.max_pages_for_classification = "ALL"
        # Whether the model sees the pages in scan order or in the order their
        # printed page numbers give (GitHub #623). See classification/page_order.py.
        self.page_order = document_shape.pageOrder

        # The page-reading call's granularity: the combined call's under
        # combined, the splitting call's under split_then_classify. Section
        # classification has none.
        self.strategy = self.config.classification.strategy
        self.granularity = self._page_input().granularity

        send_text, send_images = self._resolve_modality()
        if self.strategy == self.STRATEGY_SPLIT_THEN_CLASSIFY:
            labeling = (
                self.config.classification.split_then_classify.section_classification
            )
            logger.info(
                "Using the split-then-classify strategy: the splitting call finds "
                "boundaries at %s granularity (boundary_hints=%s), section "
                "classification labels each segment with one %s call over its %s "
                "page(s). Metered separately as "
                "Splitting and SectionClassification.",
                self.granularity,
                self.config.classification.split_then_classify.splitting.llm.boundary_hints,
                labeling.method,
                labeling.k if labeling.pages == "first_k" else labeling.pages,
            )

        if self.granularity == self.GRANULARITY_PACKET:
            packet_cfg = self._page_input().packet
            logger.info(
                "Using PACKET classification granularity (text=%s, images=%s, "
                "window_pages=%s, overlap_pages=%s)",
                send_text,
                send_images,
                packet_cfg.window_pages or "unwindowed",
                packet_cfg.overlap_pages,
            )
        else:
            logger.info(
                "Using PAGE classification granularity with document boundary "
                "detection (text=%s, images=%s)",
                send_text,
                send_images,
            )

    def _load_document_types(self) -> List[DocumentType]:
        """Load document types from configuration with regex patterns."""
        doc_types = []

        # Get document types from typed config (type-safe access)
        classes = self.config.classes
        for schema in classes:
            classification_meta = schema.get(X_AWS_IDP_CLASSIFICATION, {})

            # Support both new top-level format and legacy nested format for regex patterns
            document_name_regex = schema.get(
                X_AWS_IDP_DOCUMENT_NAME_REGEX
            ) or classification_meta.get("documentNamePattern")
            document_page_content_regex = schema.get(
                X_AWS_IDP_PAGE_CONTENT_REGEX
            ) or classification_meta.get("pageContentPattern")

            # Excluded-from-processing flag + optional short reason.
            # Accepts both the x-aws-idp-* schema extension and a legacy
            # snake_case key for convenience in handwritten configs.
            excluded = bool(
                schema.get(X_AWS_IDP_EXCLUDE_FROM_PROCESSING)
                or schema.get("exclude_from_processing")
                or classification_meta.get("excludeFromProcessing")
            )
            exclusion_reason = (
                schema.get(X_AWS_IDP_EXCLUSION_REASON)
                or schema.get("exclusion_reason")
                or classification_meta.get("exclusionReason")
            )

            doc_types.append(
                DocumentType(
                    type_name=schema.get(X_AWS_IDP_DOCUMENT_TYPE, ""),
                    description=schema.get("description", ""),
                    document_name_regex=document_name_regex,
                    document_page_content_regex=document_page_content_regex,
                    excluded=excluded,
                    exclusion_reason=exclusion_reason,
                    decision_model_description=(
                        schema.get(X_AWS_IDP_DECISION_MODEL_DESCRIPTION) or None
                    ),
                )
            )

        if not doc_types:
            # Add a default type if none are defined
            logger.warning(
                "No document types defined in configuration, using default 'unclassified' type"
            )
            doc_types.append(
                DocumentType(
                    type_name=UNCLASSIFIED_CLASS,
                    description="A document that does not match any known type.",
                )
            )

        return doc_types

    def get_doc_type(self, class_name: Optional[str]) -> Optional[DocumentType]:
        """Return the DocumentType for a given class name, or None."""
        if not class_name:
            return None
        for doc_type in self.document_types:
            if doc_type.type_name == class_name:
                return doc_type
        return None

    def _mark_excluded_sections(self, document: Document) -> Document:
        """
        Populate ``Section.excluded`` / ``Section.exclusion_reason`` for any
        section whose classification corresponds to a class that was
        configured with ``x-aws-idp-exclude-from-processing: true``.

        This runs once after classification completes so all downstream
        services (extraction, assessment, summarization, rule_validation,
        evaluation) can skip excluded sections by inspecting these flags.
        """
        if not document.sections:
            return document
        for section in document.sections:
            doc_type = self.get_doc_type(section.classification)
            if doc_type and doc_type.excluded:
                section.excluded = True
                section.exclusion_reason = doc_type.exclusion_reason
                logger.info(
                    "Section %s classified as excluded class '%s' (reason=%s); "
                    "downstream processing will skip it.",
                    section.section_id,
                    section.classification,
                    doc_type.exclusion_reason or "excluded",
                )
            else:
                # Reset in case of re-classification: ensure no stale flag
                # survives if a section's class no longer maps to an
                # excluded class.
                section.excluded = False
                section.exclusion_reason = None
        return document

    def _check_document_name_regex(self, document: Document) -> Optional[str]:
        """
        Check if document name matches any class regex patterns.

        Args:
            document: Document object to check

        Returns:
            Matched class name if found, None otherwise
        """
        # Check document name against all class regex patterns
        for doc_type in self.document_types:
            if doc_type._compiled_name_regex and doc_type._compiled_name_regex.search(
                document.id
            ):
                logger.info(
                    f"Document name regex match: '{document.id}' matched pattern '{doc_type.document_name_regex}' for class '{doc_type.type_name}'"
                )
                return doc_type.type_name
        return None

    def _limit_pages_for_classification(
        self, document: Document, blank_pages: Optional[Dict[str, bool]] = None
    ) -> Document:
        """
        Limit the number of pages used for classification based on maxPagesForClassification setting.

        Where a page whose OCR text is blank has nothing any call can see (see
        :meth:`_blank_text_is_no_content`), such a page does not count toward the
        limit: the sample runs from the first page until it holds N pages with
        text. A blank page is labelled ``unclassified`` and cannot vote under
        ``sectionSplitting: disabled``, so a sample of only blank pages gave every
        page of the document ``unclassified``, pages with text included. Blank
        pages inside the sample are classified as they are with no limit.

        Args:
            document: Original document
            blank_pages: When given, filled with page id -> whether its text is
                blank, for every page read to choose the sample.

        Returns:
            Document with limited pages for classification
        """
        # "ALL" means use all pages
        if str(self.max_pages_for_classification).upper() == "ALL":
            return document

        try:
            max_pages = int(self.max_pages_for_classification)
        except (ValueError, TypeError):
            logger.warning(
                f"Invalid maxPagesForClassification value: {self.max_pages_for_classification}, using ALL pages"
            )
            return document

        # 0 or negative means ALL pages (backward compatibility)
        if max_pages <= 0:
            return document
        try:
            if len(document.pages) <= max_pages:
                return document

            # Get first N pages
            sorted_page_ids = sorted(
                document.pages.keys(),
                key=lambda x: int(x) if x.isdigit() else float("inf"),
            )
            limited_page_ids = self._sample_page_ids(
                document, sorted_page_ids, max_pages, blank_pages
            )

            # Create limited document
            limited_pages = {pid: document.pages[pid] for pid in limited_page_ids}
            document_id = document.id if document.id else ""
            limited_document = Document(
                id=document_id + f"_limited_{max_pages}",
                pages=limited_pages,
                status=document.status,
                workflow_execution_arn=document.workflow_execution_arn,
            )

            logger.info(
                f"Limited classification to the first {len(limited_page_ids)} "
                f"pages (limit {max_pages}) out of "
                f"{len(document.pages)} total pages"
            )
            return limited_document

        except (ValueError, TypeError):
            logger.warning(
                f"Invalid maxPagesForClassification value: {self.max_pages_for_classification}, using ALL pages"
            )
            return document

    def _blank_text_is_no_content(self) -> bool:
        """Whether a page whose OCR text is blank has nothing any call can see.

        True on the Bedrock backend with a real OCR backend when no call is sent
        page images: the reading call (combined, or the splitting call) and,
        under split-then-classify, section classification. ``ocr.backend:
        none`` writes blank text for every page by design, so there blank text
        says nothing about the page.
        """
        if self.backend != "bedrock":
            return False
        if str(self.config.ocr.backend or "").strip().lower() == "none":
            return False
        if self._resolve_modality()[1]:
            return False
        return not (
            self.strategy == self.STRATEGY_SPLIT_THEN_CLASSIFY
            and self._resolve_modality(stage=self.STAGE_SECTION_CLASSIFICATION)[1]
        )

    def _page_text_is_blank(self, page_id: str, text_uri: Optional[str]) -> bool:
        """True only when the page's OCR text was read and is blank.

        A page with no text URI, or whose read fails, is not known to be blank.
        """
        if not text_uri:
            return False
        try:
            text = s3.get_text_content(text_uri)
        except Exception as e:
            logger.warning(
                "Page %s: could not read its text (%s) to check it for "
                "content; not treated as empty.",
                page_id,
                e,
            )
            return False
        return not (text and text.strip())

    def _sample_page_ids(
        self,
        document: Document,
        page_ids: List[str],
        max_pages: int,
        blank_pages: Optional[Dict[str, bool]],
    ) -> List[str]:
        """The leading pages of ``page_ids`` that hold ``max_pages`` with text.

        Every page when fewer than ``max_pages`` have text. Reads in rounds: the
        first reads exactly the pages a sample with no blank page needs, so such
        a document reads nothing beyond its sample; later rounds read up to
        ``max_workers`` pages at once and may read past the last page chosen.
        """
        if not self._blank_text_is_no_content():
            return page_ids[:max_pages]
        with_text = 0
        end = 0
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            while with_text < max_pages and end < len(page_ids):
                size = max_pages - with_text
                if end:
                    size = max(size, self.max_workers)
                chunk = page_ids[end : end + size]
                verdicts = executor.map(
                    lambda pid: self._page_text_is_blank(
                        pid, document.pages[pid].parsed_text_uri
                    ),
                    chunk,
                )
                for page_id, blank in zip(chunk, verdicts):
                    if with_text == max_pages:
                        break
                    end += 1
                    with_text += not blank
                    if blank_pages is not None:
                        blank_pages[page_id] = blank
        return page_ids[:end]

    def _apply_limited_classification_to_all_pages(
        self, original_document: Document, classified_document: Document
    ) -> Document:
        """
        Apply classification results from limited pages to all pages in the original document.

        Args:
            original_document: Original document with all pages
            classified_document: Document with classified limited pages

        Returns:
            Original document with classification applied to all pages
        """
        if not classified_document.sections:
            logger.warning("No sections found in classified document")
            # The sample's failures still belong to the document: returned
            # without them, a sample whose every page failed completed with
            # no error recorded anywhere.
            original_document.errors.extend(classified_document.errors)
            if classified_document.metadata:
                original_document.metadata = original_document.metadata or {}
                original_document.metadata.update(classified_document.metadata)
            return original_document

        # Get the most common classification from the limited pages
        classifications = {}
        for section in classified_document.sections:
            doc_type = section.classification
            classifications[doc_type] = classifications.get(doc_type, 0) + len(
                section.page_ids
            )

        # Use the most frequent classification
        primary_classification = max(
            classifications.keys(), key=lambda k: classifications[k]
        )

        # Apply to all pages in original document.
        #
        # Confidence is deliberately left unscored (None) for EVERY page here,
        # including the pages that were classified: this path exists because
        # maxPagesForClassification stopped the classifier early, so the class is
        # extrapolated from a sample to pages the model never saw. There is no
        # defensible score for those pages, and reporting one for the sampled
        # pages only would attach a per-page number to a document-level guess.
        # (It previously claimed 1.0 for all of them.)
        for page_id, page in original_document.pages.items():
            page.classification = primary_classification
            page.confidence = None

        # Create single section with all pages
        section = self._create_section(
            section_id="1",
            doc_type=primary_classification,
            pages=list(original_document.pages.keys()),
        )
        if isinstance(section, Section):
            original_document.sections = [section]
        else:
            # Handle DocumentSection - convert to Section
            original_document.sections = [
                Section(
                    section_id=section.section_id,
                    classification=section.classification.doc_type,
                    page_ids=[page.page_id for page in section.pages],
                )
            ]
        # Carry the sample sections' processing issues onto the rebuilt section,
        # as the sample's errors are carried onto the document below. The sample
        # pages are pages of the rebuilt section, so an issue naming them still
        # describes it; dropped, a warning such as an out-of-vocabulary class
        # coerced to the fallback vanished, and the document read as clean. The
        # section id needs no rewrite: a page limit applies only under
        # sectionSplitting "disabled", whose one section is always "1".
        rebuilt = original_document.sections[0]
        for sample_section in classified_document.sections:
            # Every page is unscored here by design (above), so a sample reply
            # that omitted its score is not what left this section unscored.
            rebuilt.processing_issues.extend(
                pi
                for pi in (sample_section.processing_issues or [])
                if getattr(pi, "code", None) != MISSING_CONFIDENCE_CODE
            )
        # Transfer metering data from classified document to original document
        if classified_document.metering:
            original_document.metering = utils.merge_metering_data(
                original_document.metering, classified_document.metering
            )

        # Transfer errors from classification
        if classified_document.errors:
            original_document.errors.extend(classified_document.errors)

        # Transfer metadata from classification
        if classified_document.metadata:
            original_document.metadata.update(classified_document.metadata)

        logger.info(
            f"Applied classification '{primary_classification}' from {len(classified_document.pages)} pages to all {len(original_document.pages)} pages"
        )
        return original_document

    def _preload_page_content(
        self, document: Document, context_size: int
    ) -> Dict[str, PageContextData]:
        """
        Pre-load text and image content for all pages when context is needed.

        Each modality is loaded only when the active configuration will actually
        send it. The image half is the one that matters: this method loads
        **every** page of the document (any page can be some other page's
        context), so an S3 GET plus a Pillow resize per page was being paid for
        images a text-only prompt then discarded.

        Args:
            document: Document with pages to load
            context_size: Number of context pages either side. Zero means the
                caller is not using context at all and nothing is loaded.

        Returns:
            Dictionary mapping page_id to PageContextData with loaded content
        """
        page_content_cache: Dict[str, PageContextData] = {}

        if context_size <= 0:
            return page_content_cache

        # Type-safe access to image config
        target_width = self._call().image.target_width
        target_height = self._call().image.target_height

        send_text, send_images = self._resolve_modality()

        for page_id, page in document.pages.items():
            text_content = None
            image_content = None

            # Load text content
            if page.parsed_text_uri and send_text:
                try:
                    text_content = s3.get_text_content(page.parsed_text_uri)
                except Exception as e:
                    logger.warning(
                        f"Failed to load text content for page {page_id}: {e}"
                    )

            # Load image content
            if page.image_uri and send_images:
                try:
                    image_content = image.prepare_image(
                        page.image_uri, target_width, target_height
                    )
                except Exception as e:
                    logger.warning(
                        f"Failed to load image content for page {page_id}: {e}"
                    )

            page_content_cache[page_id] = PageContextData(
                page_id=page_id,
                text_content=text_content,
                image_content=image_content,
            )

        logger.info(
            "Pre-loaded content for %d pages for context-aware classification "
            "(text=%s, images=%s)",
            len(page_content_cache),
            send_text,
            send_images,
        )
        return page_content_cache

    def _get_context_for_page(
        self,
        page_id: str,
        sorted_page_ids: List[str],
        page_content_cache: Dict[str, PageContextData],
        context_size: int,
    ) -> Dict[str, Any]:
        """
        Get context data for a specific page.

        Args:
            page_id: The page being classified
            sorted_page_ids: All page IDs in sorted order
            page_content_cache: Pre-loaded page content
            context_size: Number of pages before/after to include

        Returns:
            Dictionary with before_texts, after_texts, before_images, after_images
        """
        try:
            current_idx = sorted_page_ids.index(page_id)
        except ValueError:
            return {
                "before_texts": [],
                "after_texts": [],
                "before_images": [],
                "after_images": [],
            }

        # Get indices for context pages
        before_start = max(0, current_idx - context_size)
        after_end = min(len(sorted_page_ids), current_idx + context_size + 1)

        before_page_ids = sorted_page_ids[before_start:current_idx]
        after_page_ids = sorted_page_ids[current_idx + 1 : after_end]

        # Gather context content
        before_texts = []
        before_images = []
        for pid in before_page_ids:
            if pid in page_content_cache:
                ctx = page_content_cache[pid]
                if ctx.text_content:
                    before_texts.append(ctx.text_content)
                if ctx.image_content:
                    before_images.append(ctx.image_content)

        after_texts = []
        after_images = []
        for pid in after_page_ids:
            if pid in page_content_cache:
                ctx = page_content_cache[pid]
                if ctx.text_content:
                    after_texts.append(ctx.text_content)
                if ctx.image_content:
                    after_images.append(ctx.image_content)

        return {
            "before_texts": before_texts,
            "after_texts": after_texts,
            "before_images": before_images,
            "after_images": after_images,
        }

    def _pin_page_class(
        self, page_result: PageClassification, class_name: str
    ) -> PageClassification:
        """Overwrite a page result's class with a class already known to be right.

        Used when the document's name matched a class's
        ``x-aws-idp-document-name-regex`` but the model still had to run for the
        per-page ``document_boundary`` signal (GitHub issue #705). The regex match
        is a deterministic assertion by the operator, so it wins over the model's
        class guess and carries confidence 1.0 — the same class/confidence the
        zero-inference short-circuit assigns.

        Pinning happens *before* section splitting so boundaries are derived from
        the boundary signal alone. Otherwise ``_create_llm_determined_sections``
        would also split on class flips that are about to be overwritten anyway.

        Error results are pinned too: ``metadata["error"]`` is left intact, so the
        page's failure is still collected into ``document.errors``.
        """
        if page_result.classification.doc_type != class_name:
            logger.debug(
                "Pinning page %s class '%s' -> '%s' (document name regex match)",
                page_result.page_id,
                page_result.classification.doc_type,
                class_name,
            )
        if page_result.classification.doc_type != class_name:
            # Kept so _record_unclassified_page_issues can tell a page that had
            # no class, or the fallback, from one whose class was asserted: it
            # compares this with the section's class to word the issue. Only
            # the first pin records it; a cached result pinned again keeps it.
            metadata = page_result.classification.metadata
            if metadata is not None:
                metadata.setdefault(
                    CLASS_BEFORE_PIN_KEY, page_result.classification.doc_type
                )
        page_result.classification.doc_type = class_name
        page_result.classification.confidence = 1.0
        return page_result

    @staticmethod
    def _apply_page_result(page: Any, page_result: PageClassification) -> None:
        """Copy one page's classification result onto the DECLARED Page fields.

        The whole metadata dict is also stashed on the page by the callers via
        ``setattr``, but that writes an attribute which is not a dataclass field:
        it is absent from ``Document.to_dict``, so it never survives the Step
        Functions hop or reaches DynamoDB (GitHub #565). Everything that has to
        outlive this invocation — class, confidence, reason, boundary — is copied
        here instead.

        Shared by the cache-hit and fresh-inference branches so a cache hit
        cannot silently produce a page with fewer signals than a miss (before
        this existed, the cached branch dropped ``document_boundary`` entirely).
        """
        classification = page_result.classification
        page.classification = classification.doc_type
        page.confidence = classification.confidence
        reason = classification.metadata.get("classification_reason")
        if reason:
            page.classification_reason = str(reason)
        candidates = classification.metadata.get("classification_candidates")
        if candidates:
            page.classification_candidates = candidates
        boundary = classification.metadata.get("document_boundary")
        if boundary:
            page.document_boundary = str(boundary).lower()

    def _classify_pages_multimodal(
        self,
        document: Document,
        forced_class: Optional[str] = None,
        content_filter_fails_document: bool = False,
    ) -> Document:
        """
        Classify pages using multimodal page-level classification.

        Args:
            document: Document object to classify
            forced_class: When set, every page result's class is overwritten with
                this value before sections are built. Set by the
                document-name-regex path, where the name determines the class but
                the per-page boundary signal still has to come from the model
                (GitHub issue #705). See ``_pin_page_class``.
        """
        # Page-level classification with document boundary detection
        t0 = time.time()
        context_size = self._page_input().page.contextPagesCount
        logger.info(
            f"Classifying document with {len(document.pages)} pages using multimodal page-level classification with {self.backend} backend"
            + (f" (contextPagesCount={context_size})" if context_size > 0 else "")
        )

        try:
            # Check for cached page classifications
            cached_page_classifications = self._get_cached_page_classifications(
                document
            )
            all_page_results = list(cached_page_classifications.values())
            if forced_class:
                # Cached results were produced by an earlier attempt that may not
                # have had the pin applied; pin them too so every result in the
                # list agrees.
                for cached_result in all_page_results:
                    self._pin_page_class(cached_result, forced_class)
            combined_metering = {}
            errors_lock = threading.Lock()  # Thread safety for error collection
            failed_page_exceptions = {}  # Store original exceptions for failed pages

            # Determine which pages need classification
            pages_to_classify = {}
            for page_id, page in document.pages.items():
                if page_id not in cached_page_classifications:
                    pages_to_classify[page_id] = page
                else:
                    # Update document with cached classification
                    cached_result = cached_page_classifications[page_id]
                    self._apply_page_result(document.pages[page_id], cached_result)

                    setattr(
                        document.pages[page_id],
                        "metadata",
                        cached_result.classification.metadata,
                    )

                    # Merge cached metering data
                    page_metering = cached_result.classification.metadata.get(
                        "metering", {}
                    )
                    combined_metering = utils.merge_metering_data(
                        combined_metering, page_metering
                    )

            if pages_to_classify:
                logger.info(
                    f"Found {len(cached_page_classifications)} cached page classifications, classifying {len(pages_to_classify)} remaining pages"
                )

                # Pre-load page content if context is enabled
                page_content_cache: Dict[str, PageContextData] = {}
                sorted_page_ids: List[str] = []
                if context_size > 0:
                    page_content_cache = self._preload_page_content(
                        document, context_size
                    )
                    sorted_page_ids = sorted(
                        document.pages.keys(),
                        key=lambda x: int(x) if x.isdigit() else float("inf"),
                    )

                with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
                    futures = {}

                    # Start processing only uncached pages
                    for page_id, page in pages_to_classify.items():
                        if context_size > 0:
                            # Get context for this page
                            context = self._get_context_for_page(
                                page_id,
                                sorted_page_ids,
                                page_content_cache,
                                context_size,
                            )
                            future = executor.submit(
                                self.classify_page_bedrock,
                                page_id=page_id,
                                text_uri=page.parsed_text_uri,
                                image_uri=page.image_uri,
                                raw_text_uri=page.raw_text_uri,
                                before_texts=context["before_texts"],
                                after_texts=context["after_texts"],
                                before_images=context["before_images"],
                                after_images=context["after_images"],
                                document_attributes=document.attributes,
                            )
                        else:
                            future = executor.submit(
                                self.classify_page,
                                page_id=page_id,
                                text_uri=page.parsed_text_uri,
                                image_uri=page.image_uri,
                                raw_text_uri=page.raw_text_uri,
                                document_attributes=document.attributes,
                            )
                        futures[future] = page_id

                    # Process results as they complete
                    for future in as_completed(futures):
                        page_id = futures[future]
                        try:
                            page_result = future.result()
                            if forced_class:
                                self._pin_page_class(page_result, forced_class)
                            all_page_results.append(page_result)

                            # Check if there was an error in the classification.
                            #
                            # ⚠️ A genuinely empty page is NOT one. It stays
                            # 'unclassified' and is reported as a warning
                            # ProcessingIssue on its section (see
                            # _record_unclassified_page_issues), but it must not
                            # reach document.errors: processresults fails the
                            # whole document on any entry there, so one blank
                            # separator sheet in a text-only configuration
                            # discarded every other page's classification.
                            # ``page_empty`` is set only by classify_page_bedrock,
                            # and only when the page's text was read and is
                            # empty with images off. A failed read or a missing
                            # artifact leaves it False and still fails the
                            # document, because that page may have content.
                            page_empty = bool(
                                page_result.classification.metadata.get("page_empty")
                            )
                            if (
                                "error" in page_result.classification.metadata
                                and not page_empty
                            ):
                                with errors_lock:
                                    error_msg = f"Error classifying page {page_id}: {page_result.classification.metadata['error']}"
                                    document.errors.append(error_msg)

                            # Update the page in the document — class, confidence,
                            # reason and boundary onto DECLARED fields, so they
                            # survive the Step Functions hop and reach DynamoDB.
                            self._apply_page_result(
                                document.pages[page_id], page_result
                            )

                            # Copy metadata (including boundary information) to the page
                            setattr(
                                document.pages[page_id],
                                "metadata",
                                page_result.classification.metadata,
                            )

                            # Merge metering data
                            page_metering = page_result.classification.metadata.get(
                                "metering", {}
                            )
                            combined_metering = utils.merge_metering_data(
                                combined_metering, page_metering
                            )
                        except Exception as e:
                            if (
                                _is_content_filter_block(e)
                                and not forced_class
                                and not content_filter_fails_document
                            ):
                                # Fails this page only, the way an empty page is
                                # handled above: unclassified, an error-severity
                                # classification_failed issue on its section, and
                                # NOT in document.errors, which ProcessResults
                                # fails the whole document on. Retrying the step
                                # would send the same page to the same filter.
                                # Not under a document-name class pin, where the
                                # page's class is asserted and 'unclassified'
                                # would split the asserted document around it,
                                # nor on a page-limited sample, whose class is
                                # extrapolated to pages the model never saw, so
                                # a blocked sample would complete the whole
                                # document 'unclassified' with no error: both
                                # keep failing the document as before.
                                page_result = self._content_filtered_page_result(
                                    page_id, document.pages.get(page_id), e
                                )
                                # A reply withheld by stop reason was billed; its
                                # usage rides on the exception.
                                combined_metering = utils.merge_metering_data(
                                    combined_metering, utils.failure_metering(e)
                                )
                                all_page_results.append(page_result)
                                # The section builder writes the page's
                                # declared fields from all_page_results.
                                if page_id in document.pages:
                                    setattr(
                                        document.pages[page_id],
                                        "metadata",
                                        page_result.classification.metadata,
                                    )
                                continue
                            # Capture exception details in the document object instead of raising
                            error_msg = f"Error classifying page {page_id}: {str(e)}"
                            logger.error(error_msg)
                            with errors_lock:
                                document.errors.append(error_msg)
                                # Store the original exception for later use
                                failed_page_exceptions[page_id] = e

                            # Mark page as unclassified on error
                            if page_id in document.pages:
                                document.pages[
                                    page_id
                                ].classification = "error (backoff/retry)"
                                document.pages[page_id].confidence = 0.0

                # Store failed page exceptions in document metadata for caller to access
                if failed_page_exceptions:
                    logger.info(
                        f"Processing {len(failed_page_exceptions)} failed page exceptions for document {document.id}"
                    )

                    # Store the first encountered exception as the primary failure cause
                    first_exception = next(iter(failed_page_exceptions.values()))
                    document.metadata = document.metadata or {}
                    document.metadata["failed_page_exceptions"] = {
                        page_id: {
                            "exception_type": type(exc).__name__,
                            "exception_message": str(exc),
                            "exception_class": exc.__class__.__module__
                            + "."
                            + exc.__class__.__name__,
                        }
                        for page_id, exc in failed_page_exceptions.items()
                    }
                    # Store the primary exception for easy access by caller
                    document.metadata["primary_exception"] = first_exception

                    # Cache successful page classifications (only when some pages fail - for retry scenarios)
                    successful_results = [
                        r
                        for r in all_page_results
                        if "error" not in r.classification.metadata
                    ]
                    if successful_results:
                        logger.info(
                            f"Caching {len(successful_results)} successful page classifications for document {document.id} due to {len(failed_page_exceptions)} failed pages (retry scenario)"
                        )
                        self._cache_successful_page_classifications(
                            document, successful_results
                        )
                    else:
                        logger.warning(
                            f"No successful page classifications to cache for document {document.id} - all {len(failed_page_exceptions)} pages failed"
                        )
                else:
                    # All pages succeeded - no need to cache since there won't be retries
                    logger.info(
                        f"All pages succeeded for document {document.id} - skipping cache (no retry needed)"
                    )
            else:
                logger.info(
                    f"All {len(cached_page_classifications)} page classifications found in cache"
                )

            # Apply configured section splitting value
            document = self._apply_section_splitting_strategy(
                document, all_page_results
            )

            # Sections exist now, so a page classification that failed, found no
            # content, or had its class coerced to the fallback can finally be
            # recorded somewhere a user sees it — the section that contains the
            # page. Runs after splitting for exactly that reason.
            self._record_unclassified_page_issues(document, all_page_results)
            self._record_missing_confidence_issue(
                document,
                {
                    str(result.page_id): str(
                        (result.classification.metadata or {}).get(CLASS_BEFORE_PIN_KEY)
                        or result.classification.doc_type
                    )
                    for result in all_page_results
                    if (result.classification.metadata or {}).get("confidence_missing")
                },
                {
                    str(result.page_id): (result.classification.metadata or {}).get(
                        CLASS_BEFORE_PIN_KEY
                    )
                    or result.classification.doc_type
                    for result in all_page_results
                },
            )

            # Update document status and metering
            document = self._update_document_status(document)
            document.metering = utils.merge_metering_data(
                document.metering, combined_metering
            )

            t1 = time.time()
            logger.info(
                f"Document classified with {len(document.sections)} sections in {t1 - t0:.2f} seconds"
            )

        except Exception as e:
            error_msg = f"Error classifying all document pages: {str(e)}"
            document = self._update_document_status(
                document, success=False, error_message=error_msg
            )
            # Store the exception in metadata for caller to access
            document.metadata = document.metadata or {}
            document.metadata["primary_exception"] = e
            # raise exception to enable client retries
            raise

        return document

    def _check_page_content_regex(self, text_content: str) -> Optional[str]:
        """
        Check if page content matches any class regex patterns.

        Args:
            text_content: Page text content to check

        Returns:
            Matched class name if found, None otherwise
        """
        # Page-content regex is a per-PAGE shortcut: it decides one page's
        # class from that page's own text. A packet call classifies the packet,
        # so there is no per-page decision for it to pre-empt.
        if self.granularity != self.GRANULARITY_PAGE:
            return None

        if not text_content:
            return None

        # Match the page text as it reads with ocr.mark_handwriting off: without
        # the handwriting markers and legend that setting adds.
        text_content = without_handwriting_markup(text_content)

        for doc_type in self.document_types:
            if (
                doc_type._compiled_content_regex
                and doc_type._compiled_content_regex.search(text_content)
            ):
                logger.info(
                    f"Page content regex match: Content matched pattern '{doc_type.document_page_content_regex}' for class '{doc_type.type_name}'"
                )
                return doc_type.type_name
        return None

    def _format_classes_list(self) -> str:
        """Format document classes as a simple list for the prompt."""
        return "\n".join(
            [
                f"{doc_type.type_name}  \t[ {doc_type.description} ]"
                for doc_type in self.document_types
            ]
        )

    def _get_attribute_names_for_class(self, class_name: str) -> List[str]:
        """
        Extract a flat list of dotted-path attribute names from a class's
        JSON Schema ``properties``.

        Walks nested ``object`` properties (joining names with ``.``) and
        unwraps ``array`` ``items`` of object type so list-element fields
        are surfaced (without explicit ``[]`` indexing) in the same flat
        listing. Non-object/non-array properties contribute their own name.

        Groups and list-item shapes are commonly declared as a ``$ref`` into
        the class's ``$defs`` (this is what the UI's schema editor emits), so
        every subschema is dereferenced before its ``type`` is read. Without
        that, a ``$ref`` group carries no ``type`` and is emitted as a bare
        leaf, dropping all of its child names — while an otherwise identical
        inline group is walked correctly.

        Args:
            class_name: The ``x-aws-idp-document-type`` of the class to look up.

        Returns:
            Ordered list of unique dotted-path attribute names. Returns an
            empty list if the class is not found or has no ``properties``.
        """
        # Locate the matching schema (case-sensitive on type name)
        target_schema: Optional[Dict[str, Any]] = None
        for schema in self.config.classes:
            if schema.get(X_AWS_IDP_DOCUMENT_TYPE) == class_name:
                target_schema = schema
                break

        if not target_schema:
            return []

        properties = target_schema.get(SCHEMA_PROPERTIES) or {}
        if not isinstance(properties, dict):
            return []

        names: List[str] = []
        seen: Set[str] = set()

        def _walk(
            props: Dict[str, Any],
            parent_path: str = "",
            active_refs: frozenset[str] = frozenset(),
        ) -> None:
            """Emit leaf names under ``props``.

            ``active_refs`` holds the ``$ref`` targets already entered on this
            branch of the descent. Dereferencing makes recursive definitions
            reachable (``$defs/Node`` with a ``child: {"$ref": "#/$defs/Node"}``
            member), which would otherwise recurse forever — such a property is
            emitted as a leaf instead of re-entered.

            It also stops at ``_MAX_WALK_NAMES``. ``active_refs`` is per-BRANCH,
            so a NON-cyclic ``$defs`` DAG is legitimately re-entered on every
            sibling branch and expands combinatorially: a 2 KB schema nesting a
            3-way fan-out 12 deep yields ~265K names. The caller's
            ``MAX_ATTRIBUTES_PER_CLASS`` cap cannot help — it is applied to the
            RESULT, after this walk has already built the whole list.
            """
            if not isinstance(props, dict):
                return
            for prop_name, prop_schema in props.items():
                if len(names) >= self._MAX_WALK_NAMES:
                    return
                if not isinstance(prop_schema, dict):
                    continue
                full_path = f"{parent_path}.{prop_name}" if parent_path else prop_name

                ref = prop_schema.get(REF_FIELD)
                if isinstance(ref, str) and ref in active_refs:
                    if full_path not in seen:
                        seen.add(full_path)
                        names.append(full_path)
                    continue
                branch_refs = (
                    active_refs | {ref} if isinstance(ref, str) else active_refs
                )

                prop_schema = deref_schema(prop_schema, target_schema)
                prop_type = prop_schema.get(SCHEMA_TYPE)

                if prop_type == TYPE_OBJECT:
                    nested = prop_schema.get(SCHEMA_PROPERTIES) or {}
                    if isinstance(nested, dict) and nested:
                        _walk(nested, full_path, branch_refs)
                        continue
                    # Object with no declared properties — emit the
                    # parent name itself so the model still sees it.
                elif prop_type == TYPE_ARRAY:
                    # ``items`` may legally be a LIST (draft-07 tuple form), so
                    # only a dict is safe to read keys off.
                    items_raw = prop_schema.get(SCHEMA_ITEMS)
                    items_raw = items_raw if isinstance(items_raw, dict) else {}
                    items_ref = items_raw.get(REF_FIELD)
                    if not (isinstance(items_ref, str) and items_ref in branch_refs):
                        items_schema = deref_schema(items_raw, target_schema)
                        if items_schema.get(SCHEMA_TYPE) == TYPE_OBJECT:
                            nested = items_schema.get(SCHEMA_PROPERTIES) or {}
                            if isinstance(nested, dict) and nested:
                                item_refs = (
                                    branch_refs | {items_ref}
                                    if isinstance(items_ref, str)
                                    else branch_refs
                                )
                                _walk(nested, full_path, item_refs)
                                continue
                    # Scalar array (or array with no item properties) —
                    # emit the parent name itself.

                if full_path not in seen:
                    seen.add(full_path)
                    names.append(full_path)

        _walk(properties)
        if len(names) >= self._MAX_WALK_NAMES:
            logger.warning(
                "Class '%s' schema expanded to the %d-name walk ceiling; the "
                "attribute listing is truncated. This usually means a $defs "
                "definition is re-entered across many sibling branches — flatten "
                "the schema or reduce nesting depth.",
                class_name,
                self._MAX_WALK_NAMES,
            )
        return names

    def _format_classes_and_attributes_list(self) -> str:
        """
        Format document classes WITH their schema attribute names as an
        XML-tagged listing for inclusion in custom classification prompts
        via the optional ``{CLASS_AND_ATTRIBUTE_NAMES_AND_DESCRIPTIONS}``
        placeholder.

        The output is one ``<class>`` block per document type, containing
        ``<description>`` and (when the class has a JSON Schema) an
        ``<attributes>`` element with a comma-separated list of flat
        dotted-path attribute names. Classes with no schema render
        ``<attributes>(no schema)</attributes>`` to make absence obvious
        for debugging.

        Attribute counts per class are soft-capped at
        ``MAX_ATTRIBUTES_PER_CLASS`` to prevent pathologically large
        schemas from bloating the prompt. When truncation occurs, a
        ``...(+N more)`` suffix is appended and a warning is logged.

        Returns:
            Multi-line XML-tagged string suitable for direct prompt
            substitution.
        """
        blocks: List[str] = []
        for doc_type in self.document_types:
            attr_names = self._get_attribute_names_for_class(doc_type.type_name)
            if attr_names:
                if len(attr_names) > self.MAX_ATTRIBUTES_PER_CLASS:
                    overflow = len(attr_names) - self.MAX_ATTRIBUTES_PER_CLASS
                    logger.warning(
                        "Class '%s' has %d schema attributes; truncating to "
                        "%d for {CLASS_AND_ATTRIBUTE_NAMES_AND_DESCRIPTIONS} "
                        "rendering (overflow=%d).",
                        doc_type.type_name,
                        len(attr_names),
                        self.MAX_ATTRIBUTES_PER_CLASS,
                        overflow,
                    )
                    rendered_names = attr_names[: self.MAX_ATTRIBUTES_PER_CLASS]
                    attrs_text = ", ".join(rendered_names) + f", ...(+{overflow} more)"
                else:
                    attrs_text = ", ".join(attr_names)
            else:
                attrs_text = "(no schema)"

            blocks.append(
                f'<class name="{doc_type.type_name}">\n'
                f"  <description>{doc_type.description}</description>\n"
                f"  <attributes>{attrs_text}</attributes>\n"
                f"</class>"
            )

        return "\n".join(blocks)

    def _format_classes_and_attributes_table(self) -> str:
        """
        Format document classes WITH their schema attribute names as a
        markdown table (``type | description | attributes``) for use by
        the holistic classification path when the optional
        ``{CLASS_AND_ATTRIBUTE_NAMES_AND_DESCRIPTIONS}`` placeholder is
        present in a custom prompt.

        Same soft cap and truncation behavior as
        :meth:`_format_classes_and_attributes_list`.

        Returns:
            Markdown table string.
        """
        header = "| type | description | attributes |\n| --- | --- | --- |\n"
        rows: List[str] = []
        for doc_type in self.document_types:
            attr_names = self._get_attribute_names_for_class(doc_type.type_name)
            if attr_names:
                if len(attr_names) > self.MAX_ATTRIBUTES_PER_CLASS:
                    overflow = len(attr_names) - self.MAX_ATTRIBUTES_PER_CLASS
                    logger.warning(
                        "Class '%s' has %d schema attributes; truncating to "
                        "%d for {CLASS_AND_ATTRIBUTE_NAMES_AND_DESCRIPTIONS} "
                        "rendering (overflow=%d).",
                        doc_type.type_name,
                        len(attr_names),
                        self.MAX_ATTRIBUTES_PER_CLASS,
                        overflow,
                    )
                    rendered_names = attr_names[: self.MAX_ATTRIBUTES_PER_CLASS]
                    attrs_text = ", ".join(rendered_names) + f", ...(+{overflow} more)"
                else:
                    attrs_text = ", ".join(attr_names)
            else:
                attrs_text = "(no schema)"

            # Escape pipes inside cell values to avoid breaking the table.
            description = (doc_type.description or "").replace("|", "\\|")
            attrs_text = attrs_text.replace("|", "\\|")
            rows.append(f"| {doc_type.type_name} | {description} | {attrs_text} |")

        return header + "\n".join(rows)

    def _get_classification_config(
        self, stage: str = STAGE_CLASSIFICATION
    ) -> Dict[str, Any]:
        """
        Get and validate the classification configuration.

        Args:
            stage: Which call's configuration to resolve —
                :data:`STAGE_CLASSIFICATION` (the default: the combined call returns
                both boundaries and classes), :data:`STAGE_SPLITTING` (the
                splitting call of split-then-classify) or
                :data:`STAGE_SECTION_CLASSIFICATION` (its section classification
                call). The stage decides which prompts are used, which model, and
                the **metering context** the call is billed under, so that a
                split-then-classify deployment's cost table separates the two
                calls instead of adding them together under one line.

        Returns:
            Dict with validated classification configuration parameters

        Raises:
            ValueError: If required configuration values are missing
        """
        # Type-safe access to classification config (no .get() needed!)
        call = self._call(stage)
        config = {
            "model_id": self._stage_model(stage),
            "temperature": call.temperature,
            "top_k": call.top_k,
            "top_p": call.top_p,
            "max_tokens": call.max_tokens,
            "reasoning_effort": call.reasoning_effort,
            "model_lambda_hook_arn": call.model_lambda_hook_arn,
            "metering_context": self.STAGE_METERING_CONTEXT[stage],
            "stage": stage,
        }

        # Validate system prompt
        system_prompt = self._raw_system_prompt(stage)
        if not system_prompt:
            raise ValueError(
                f"No system_prompt found for the {stage} stage of classification"
            )
        config["system_prompt"] = system_prompt

        # Validate task prompt
        task_prompt = self._raw_task_prompt(stage)
        if not task_prompt:
            raise ValueError(
                f"No task_prompt found for the {stage} stage of classification"
            )
        config["task_prompt"] = classification_task_prompt_as_sent(
            task_prompt, self.config.classification, stage, len(self.valid_doc_types)
        )

        return config

    def _stage_model(self, stage: str) -> str:
        """The model for one call: each call's block names its own.

        Naming a model per call is most of the point of split-then-classify:
        the splitting call may want a capable multimodal model looking at a
        whole packet, while classifying a clean section is often a much easier
        problem that a cheaper model answers just as well.
        """
        return self._call(stage).model

    def _raw_task_prompt(self, stage: str = STAGE_CLASSIFICATION) -> str:
        """The configured task prompt for a stage and granularity, un-normalised.

        "Un-normalised" means before the modality rewrite and before the
        class-confidence splice — this is the template whose placeholders the
        modality *inference* reads, so it has to be the operator's own text.

        Packet granularity reads the call's ``packet.task_prompt`` and page
        granularity its ``page.task_prompt``. A pre-0.8 holistic configuration had only
        the flat key — ``task_prompt`` was shared by both old methods and no
        packet-shaped default ever shipped, so such a config's flat prompt IS
        its hand-written packet prompt. ``migrations.v07_to_v08`` copies it into
        ``packet`` on read, which is why nothing here has to special-case it.
        """
        return self._stage_prompt(stage, "task_prompt")

    def _raw_system_prompt(self, stage: str = STAGE_CLASSIFICATION) -> str:
        """The configured system prompt for a stage and granularity.

        Same resolution rules as :meth:`_raw_task_prompt`.
        """
        return self._stage_prompt(stage, "system_prompt")

    # ⚠️ The memo is PROCESS-GLOBAL and survives across tests and across Lambda
    # invocations, which is what makes it worth having on a disk read — and what
    # obliges a test that monkeypatches the defaults file to call `cache_clear()`
    # in a `finally`, or the next test reads a stale block.
    @staticmethod
    @functools.lru_cache(maxsize=1)
    def _shipped_classification_defaults() -> Dict[str, Any]:
        """``classification`` from the shipped system defaults, or ``{}``.

        Read from disk, so it is the prompt this build would have written into a
        new profile — which is the right fallback for a profile that predates a
        field, and is why this is not a hardcoded string.

        Returns ``{}`` rather than raising if the defaults cannot be read: a
        missing defaults file must not turn into a classification failure, and
        the caller's existing wrong-shape fallback still applies.
        """
        try:
            from idp_common.config.merge_utils import load_system_defaults

            defaults = load_system_defaults()
            block = defaults.get("classification")
            return block if isinstance(block, dict) else {}
        except Exception as exc:
            # Covered by `test_an_unreadable_defaults_file_does_not_raise`, so no
            # `# pragma: no cover` here — the pragma would hide real coverage.
            logger.warning(
                "Could not read the shipped classification defaults: %s", exc
            )
            return {}

    def _shipped_prompt(self, *path: str) -> str:
        """One prompt from the shipped defaults, by dotted path, or ``""``.

        ⚠️ This is the fallback that makes an empty stage prompt survivable, and
        the reason it exists is that the alternative fallback CANNOT WORK. A
        profile saved before `classification.packet` / `.segmentation` /
        `.labeling` existed reads those prompts back empty, and falling back to
        the combined page prompt makes the model answer in page shape — which
        the segments parser cannot read, so every document fails with "No
        segments found". A fallback that always fails is not a fallback.

        The read path now backfills these fields from the default profile
        (`ConfigurationManager.get_merged_configuration`), so this should not be
        reached for a stored profile. It covers what that cannot: a config handed
        to this service directly, a revision pinned to pre-upgrade content, and a
        field cleared to empty by hand.
        """
        return shipped_classification_prompt(*path)

    # ── Which block a call reads its settings from ──────────────────────────
    # Config format 0.9 nests every setting inside the call that uses it. These
    # are the ONLY places the service walks that tree, so the choice of block is
    # made once rather than at fifty read sites.
    #
    # ⚠️ The page-reading code — the page and packet builders, the image loaders,
    # the context-page preloader — is SHARED by the combined call and the
    # splitting call. So those paths ask for "the active strategy's page-reading
    # call", while the section classification paths name their own block.
    # Exactly one strategy is ever active, so there is never a second page
    # reader to confuse it with.

    def _reader_stage(self) -> str:
        """The stage that reads pages under the active strategy."""
        if self.config.classification.strategy == self.STRATEGY_SPLIT_THEN_CLASSIFY:
            return self.STAGE_SPLITTING
        return self.STAGE_CLASSIFICATION

    def _call(self, stage: Optional[str] = None):
        """The model-settings block for ``stage``; ``None`` is the page reader."""
        cls = self.config.classification
        stage = stage or self._reader_stage()
        if stage == self.STAGE_SECTION_CLASSIFICATION:
            return cls.split_then_classify.section_classification.llm
        if stage == self.STAGE_SPLITTING:
            return cls.split_then_classify.splitting.llm
        return cls.combined.llm

    def _page_input(self):
        """granularity / page / packet of the active page-reading call."""
        return self.config.classification.page_input_call()

    def _document_shape(self):
        return self.config.classification.document_shape

    # ── What a stage is allowed to put in its prefix ────────────────────────
    # The prefix saving is the whole justification for split-then-classify, and
    # it is a property of the STAGE rather than of the builder that happens to
    # render the prompt: the page builders, the context builder and the packet
    # builder are all shared between the combined call, the splitting call and
    # section classification. So every one of them asks these two questions
    # instead of each deciding for itself — which is how the guarantee came to
    # be stated everywhere and delivered on no path at all, each builder
    # withholding a different subset.
    #
    # ⚠️ Every content builder therefore takes `stage` as a KEYWORD-ONLY
    # parameter with NO default. A default would let a new call site reinstate
    # the whole vocabulary by omission: no type error, no failing test, and the
    # only symptom a larger bill.

    def _with_attribute_block(
        self,
        content: List[Dict[str, Any]],
        attributes: Optional[Mapping[str, Any]],
        stage: str,
    ) -> List[Dict[str, Any]]:
        """``content`` with the opted-in document attributes appended (#1851).

        ``classification.prompt_attributes`` lists the keys; nothing is added for
        an empty list (the default), a document carrying none of them, or the
        splitting call, which sends no class information and so no attribute
        that names one. Appended LAST, after every ``<<CACHEPOINT>>`` marker in
        the prompt, so the cached prefix shared across documents is unchanged.
        A validation retry extends this content, so it keeps the block. The text
        is ``document_attributes.prompt_block``'s and is never logged.
        """
        keys = getattr(self.config.classification, "prompt_attributes", None) or []
        if not keys or self._stage_withholds_class_vocabulary(stage):
            return content
        block = attribute_prompt_block(attributes, keys)
        if not block:
            return content
        return [*content, {"text": block}]

    def _stage_withholds_class_vocabulary(self, stage: str) -> bool:
        """Whether ``stage`` must send no class vocabulary and no examples.

        True for the splitting call of split-then-classify only. Finding where a
        document starts does not depend on the class list, the descriptions, the
        schema attributes or the few-shot examples, and at page granularity that
        prefix would be paid once per page — which is the cost split-then-classify
        exists to remove. ``boundary_hints: class_names`` stays the one supported
        way to put class *names* into the splitting call, and it is rendered
        separately.
        """
        return stage == self.STAGE_SPLITTING

    def _few_shot_examples_content(self, stage: str) -> List[Dict[str, Any]]:
        """The ``{FEW_SHOT_EXAMPLES}`` blocks for ``stage``.

        Empty for the splitting call. An example is a page shown together with
        its class, so it is class vocabulary in the most expensive form there
        is — the examples are usually the bulk of the prefix, and they carry
        images.
        """
        if self._stage_withholds_class_vocabulary(stage):
            return []
        return build_few_shot_examples_content(self.config)

    # ── Class validation, one source for every class-assigning path ─────────
    # Combined page, combined packet and section classification all decide a
    # class, and all three read validation through these, so the settings
    # cannot mean different things on different paths again.

    def _class_validation_enforced(self) -> bool:
        return bool(
            self.config.classification.class_assigning_llm().validation.enforceValidClasses
        )

    def _class_validation_retries(self) -> int:
        return int(
            self.config.classification.class_assigning_llm().validation.maxValidationRetries
            or 0
        )

    def _fallback_class(self) -> str:
        return self.config.classification.fallback_class

    def _stage_prompt(self, stage: str, field: str) -> str:
        """Resolve one prompt field for a call and its granularity.

        Section classification is **not** granularity-dependent: it is always one
        call about one section's pages, whichever way the boundaries were found.
        The combined call and the splitting call both are, because both are asked
        either about one page or about a whole packet — so their prompts live in the
        ``page`` / ``packet`` sub-block of their own call.

        An empty prompt resolves to the SHIPPED prompt for the same field, never
        to a prompt of a different output shape: a fallback that asks for the
        wrong shape always fails, which makes it no fallback at all.
        """
        cls = self.config.classification
        if stage == self.STAGE_SECTION_CLASSIFICATION:
            path = ("split_then_classify", "section_classification", "llm", field)
            value = getattr(cls.split_then_classify.section_classification.llm, field)
        else:
            block = (
                cls.split_then_classify.splitting.llm
                if stage == self.STAGE_SPLITTING
                else cls.combined
            )
            root = (
                ("split_then_classify", "splitting", "llm")
                if stage == self.STAGE_SPLITTING
                else ("combined",)
            )
            sub = "packet" if block.granularity == self.GRANULARITY_PACKET else "page"
            path = root + (sub, field)
            value = getattr(getattr(block, sub), field)
        if value:
            # Comments ({# ... #}) are removed here as well as by the runtime config
            # reader, because a config can also be handed to this service directly,
            # and everything downstream (modality inference, the splits on
            # {DOCUMENT_IMAGE} / {FEW_SHOT_EXAMPLES}) must see the template as sent.
            return strip_prompt_comments(value)
        # ⚠️ The combined PAGE prompt gets no shipped fallback, unlike every
        # other prompt here. The fallback exists for prompts added after a
        # profile could have been saved, which read back empty through no choice
        # of the operator's (#1522). The page prompt has always existed, so an
        # empty one is a broken configuration — and the caller refuses it with a
        # message naming the stage, which is the right outcome.
        if path[:2] == ("combined", "page"):
            return ""
        shipped = self._shipped_prompt(*path)
        if shipped:
            logger.warning(
                "classification.%s is empty, so the SHIPPED default for it is being "
                "used. Save the profile to store the value, or set your own.",
                ".".join(path),
            )
            return shipped
        logger.error(
            "classification.%s is empty and the shipped default could not be read.",
            ".".join(path),
        )
        return ""

    def _resolve_modality(
        self, task_prompt: Optional[str] = None, stage: Optional[str] = None
    ) -> tuple[bool, bool]:
        """Resolve ``(send_text, send_images)`` for a classification call.

        An unset flag is inferred from the prompt's placeholders, which is
        exactly the behaviour that existed before the setting: a prompt holding
        ``{DOCUMENT_TEXT}`` was sent text, one holding ``{DOCUMENT_IMAGE}`` was
        sent the image, and deleting a placeholder was the documented way to get
        a single modality. Inference is therefore not a compatibility shim
        bolted on beside the real behaviour — it *is* the real behaviour, and an
        explicit flag overrides it.

        Args:
            task_prompt: Template to infer from. Defaults to the configured
                prompt for the active granularity.
        """
        stage = stage or self._reader_stage()
        modality = self._call(stage).modality
        template = (
            task_prompt if task_prompt is not None else self._raw_task_prompt(stage)
        )

        send_text = (
            modality.text
            if modality.text is not None
            else ("{DOCUMENT_TEXT}" in template)
        )
        send_images = (
            modality.images
            if modality.images is not None
            else ("{DOCUMENT_IMAGE}" in template)
        )
        return send_text, send_images

    def _apply_modality_to_prompt(
        self, task_prompt: str, stage: Optional[str] = None
    ) -> str:
        """Rewrite a prompt to match the call's modality; see ``apply_modality_to_prompt``."""
        return apply_modality_to_prompt(
            task_prompt, self.config.classification, stage or self._reader_stage()
        )

    @staticmethod
    def _strip_placeholder(template: str, placeholder: str, element: str) -> str:
        """Remove every ``placeholder``; see ``strip_placeholder``."""
        return strip_placeholder(template, placeholder, element)

    def _prepare_prompt_from_template(
        self,
        prompt_template: str,
        substitutions: dict[str, str],
        required_placeholders: list[str] | None = None,
    ) -> str:
        """
        Prepare prompt from template by replacing placeholders with values.

        Args:
            prompt_template: The prompt template with placeholders
            substitutions: Dictionary of placeholder values
            required_placeholders: List of placeholder names that must be present in the template

        Returns:
            String with placeholders replaced by values

        Raises:
            ValueError: If a required placeholder is missing from the template
        """
        from idp_common.bedrock import format_prompt

        return format_prompt(prompt_template, substitutions, required_placeholders)

    def _build_classification_substitutions(
        self,
        document_text: str,
        class_names_and_descriptions: str,
        *,
        stage: str,
        attributes_as_table: bool = False,
    ) -> Dict[str, str]:
        """
        Build the standard placeholder substitution dict for classification
        prompts.

        Every key is included on every call, the optional
        ``CLASS_AND_ATTRIBUTE_NAMES_AND_DESCRIPTIONS`` among them, because
        :func:`format_prompt` substitutes only the placeholders the template
        actually references — so a key the prompt does not use costs nothing in
        the request. The listings themselves are computed unconditionally and
        eagerly: each is an in-memory schema walk, and making one conditional
        on a substring search of the template would buy nothing measurable
        while giving the dict two shapes.

        **Every vocabulary placeholder is rendered here and nowhere else**, so
        that "the splitting call carries no class vocabulary" is decided once.
        Each of the three content builders used to answer it separately and
        they answered it differently: the page path with no context pages
        withheld the plain class listing and nothing else, while the attribute
        listing and every configured few-shot example reached the splitting call
        on all three. So the guarantee held on no path, and the page/no-context
        one came closest.
        ``stage`` is keyword-only and has no default for the same reason: a
        caller that omitted it would get the full vocabulary with no type error
        and no failing test, which is exactly the symptomless failure this
        arrangement exists to prevent.

        Args:
            document_text: Resolved document/page text to substitute.
            class_names_and_descriptions: The pre-formatted class listing
                (either flat list or markdown table, depending on caller).
            stage: Which call this prompt belongs to. Under
                :data:`STAGE_SPLITTING` the class listing, the schema
                attribute listing and the few-shot examples all render empty;
                ``boundary_hints`` is the only vocabulary the splitting call
                can carry.
            attributes_as_table: Render the optional attribute listing as a
                markdown table rather than the XML list, so the packet path
                matches the class table it sits beside.

        Returns:
            Dictionary of placeholder name -> value.
        """
        withhold = self._stage_withholds_class_vocabulary(stage)
        attributes = (
            self._format_classes_and_attributes_table()
            if attributes_as_table
            else self._format_classes_and_attributes_list()
        )
        return {
            "DOCUMENT_TEXT": document_text,
            "CLASS_NAMES_AND_DESCRIPTIONS": (
                "" if withhold else class_names_and_descriptions
            ),
            # The splitting call only, and empty for every other stage — the
            # block tells the model to report boundaries and NOT a type, which
            # is the one thing a combined or section classification call must
            # do. Renders empty for the splitting call too under the default
            # `boundary_hints: none`, which is the point: a splitting call that
            # carries no class vocabulary is the prefix saving
            # split-then-classify exists for. Included
            # unconditionally because format_prompt substitutes only
            # placeholders the template actually references.
            "BOUNDARY_HINTS": self._format_boundary_hints(stage),
            # Opt-in placeholder: included unconditionally in the
            # substitutions dict because format_prompt only substitutes
            # placeholders that actually appear in the template, so this
            # is cost-neutral for users who don't reference it. It renders the
            # class names AND descriptions AND their schema attributes, so it
            # is withheld from the splitting call for the same reason the plain class
            # listing is — more vocabulary, not less.
            "CLASS_AND_ATTRIBUTE_NAMES_AND_DESCRIPTIONS": (
                "" if withhold else attributes
            ),
        }

    def _build_content_with_or_without_image_placeholder(
        self,
        prompt_template: str,
        document_text: str,
        class_names_and_descriptions: str,
        image_content: Optional[bytes] = None,
        *,
        stage: str,
    ) -> List[Dict[str, Any]]:
        """
        Build content array, automatically deciding whether to use image placeholder processing.

        If the prompt contains {DOCUMENT_IMAGE}, the image will be inserted at that location.
        If the prompt does NOT contain {DOCUMENT_IMAGE}, the image will NOT be included at all.

        Args:
            prompt_template: The prompt template that may contain {DOCUMENT_IMAGE}
            document_text: The document text content
            class_names_and_descriptions: Formatted class names and descriptions
            image_content: Optional image content to insert (only used when {DOCUMENT_IMAGE} is present)
            stage: Which call this prompt belongs to; decides whether the
                vocabulary placeholders render at all.

        Returns:
            List of content items with text and image content properly ordered based on presence of placeholder
        """
        if "{DOCUMENT_IMAGE}" in prompt_template:
            return self._build_content_with_image_placeholder(
                prompt_template,
                document_text,
                class_names_and_descriptions,
                image_content,
                stage=stage,
            )
        else:
            return self._build_content_without_image_placeholder(
                prompt_template,
                document_text,
                class_names_and_descriptions,
                image_content,
                stage=stage,
            )

    def _build_content_with_image_placeholder(
        self,
        prompt_template: str,
        document_text: str,
        class_names_and_descriptions: str,
        image_content: Optional[bytes] = None,
        *,
        stage: str,
    ) -> List[Dict[str, Any]]:
        """
        Build content array with image inserted at DOCUMENT_IMAGE placeholder if present.

        Args:
            prompt_template: The prompt template that may contain {DOCUMENT_IMAGE}
            document_text: The document text content
            class_names_and_descriptions: Formatted class names and descriptions
            image_content: Optional image content to insert
            stage: Which call this prompt belongs to; decides whether the
                vocabulary placeholders render at all.

        Returns:
            List of content items with text and image content properly ordered
        """
        # Check if DOCUMENT_IMAGE placeholder is present
        if "{DOCUMENT_IMAGE}" in prompt_template:
            # Split the prompt at the DOCUMENT_IMAGE placeholder
            # The caller checked the whole template: at most one placeholder.
            parts = prompt_template.split("{DOCUMENT_IMAGE}")

            substitutions = self._build_classification_substitutions(
                document_text, class_names_and_descriptions, stage=stage
            )

            # Process the parts before and after the image placeholder
            before_image = self._prepare_prompt_from_template(
                parts[0],
                substitutions,
                required_placeholders=[],
            )

            after_image = self._prepare_prompt_from_template(
                parts[1],
                substitutions,
                required_placeholders=[],
            )

            # Build content array with image in the middle
            content = []

            # Add the part before the image
            if before_image.strip():
                content.append({"text": before_image})

            # Add the image if available
            if image_content:
                content.append(image.prepare_bedrock_image_attachment(image_content))

            # Add the part after the image
            if after_image.strip():
                content.append({"text": after_image})

            return content
        else:
            # No DOCUMENT_IMAGE placeholder, use standard processing
            return self._build_content_without_image_placeholder(
                prompt_template,
                document_text,
                class_names_and_descriptions,
                image_content,
                stage=stage,
            )

    def _build_content_without_image_placeholder(
        self,
        prompt_template: str,
        document_text: str,
        class_names_and_descriptions: str,
        image_content: Optional[bytes] = None,
        *,
        stage: str,
    ) -> List[Dict[str, Any]]:
        """
        Build content array without DOCUMENT_IMAGE placeholder (standard processing).

        Note: This method does NOT attach the image content when no placeholder is present.

        Args:
            prompt_template: The prompt template
            document_text: The document text content
            class_names_and_descriptions: Formatted class names and descriptions
            image_content: Optional image content (not used when no placeholder is present)
            stage: Which call this prompt belongs to; decides whether the
                vocabulary placeholders render at all.

        Returns:
            List of content items with text content only (no image)
        """
        # Prepare the full prompt
        task_prompt = self._prepare_prompt_from_template(
            prompt_template,
            self._build_classification_substitutions(
                document_text, class_names_and_descriptions, stage=stage
            ),
            required_placeholders=[],
        )

        content = [{"text": task_prompt}]

        # No longer adding image content when no placeholder is present

        return content

    def _build_text_with_context(
        self,
        current_text: str,
        before_texts: List[str],
        after_texts: List[str],
    ) -> str:
        """
        Build text content with context pages for classification.

        Args:
            current_text: The text of the page being classified
            before_texts: List of text from pages before the current page
            after_texts: List of text from pages after the current page

        Returns:
            Formatted text with context pages wrapped in descriptive tags
        """
        parts = []

        if before_texts:
            context_text = "\n\n".join(before_texts)
            parts.append(
                f"For context, here is the OCR text for the page(s) immediately prior to the page you should classify:\n"
                f"<context-pages-before>\n{context_text}\n</context-pages-before>"
            )

        parts.append(
            f"Here is the OCR text for the page to classify:\n"
            f"<current-page>\n{current_text}\n</current-page>"
        )

        if after_texts:
            context_text = "\n\n".join(after_texts)
            parts.append(
                f"For context, here is the OCR text for the page(s) immediately after the page you should classify:\n"
                f"<context-pages-after>\n{context_text}\n</context-pages-after>"
            )

        return "\n\n".join(parts)

    def _build_images_with_context(
        self,
        current_image: Optional[bytes],
        before_images: List[bytes],
        after_images: List[bytes],
    ) -> List[Dict[str, Any]]:
        """
        Build image content array with context pages for classification.

        Args:
            current_image: The image of the page being classified
            before_images: List of images from pages before the current page
            after_images: List of images from pages after the current page

        Returns:
            List of content items with labeled images
        """
        content = []

        if before_images:
            content.append(
                {
                    "text": "For context, here are the image(s) for the page(s) immediately prior to the page you should classify:"
                }
            )
            for img in before_images:
                content.append(image.prepare_bedrock_image_attachment(img))

        if current_image:
            content.append({"text": "Here is the image for the page to classify:"})
            content.append(image.prepare_bedrock_image_attachment(current_image))

        if after_images:
            content.append(
                {
                    "text": "For context, here are the image(s) for the page(s) immediately after the page you should classify:"
                }
            )
            for img in after_images:
                content.append(image.prepare_bedrock_image_attachment(img))

        return content

    @staticmethod
    def _check_image_placeholder(
        template: str, stage: str, *, packet: bool = False
    ) -> None:
        """Refuse a template that repeats ``{DOCUMENT_IMAGE}``, naming its call."""
        call = {
            STAGE_SPLITTING: "splitting",
            STAGE_SECTION_CLASSIFICATION: "section classification",
        }.get(stage, "packet" if packet else "page")
        check_document_image_placeholder(template, f"classification {call} task prompt")

    def _build_content(
        self,
        task_prompt_template: str,
        document_text: str,
        class_names_and_descriptions: str,
        image_content: Optional[bytes] = None,
        *,
        stage: str,
    ) -> List[Dict[str, Any]]:
        """
        Build content array with support for optional FEW_SHOT_EXAMPLES and DOCUMENT_IMAGE placeholders.

        The four context-page arguments this used to declare
        (``before_texts``/``after_texts``/``before_images``/``after_images``)
        were never referenced by the body — the context path has always been a
        separate builder, now :meth:`_build_context_content` — so accepting them
        advertised a capability this method did not have.

        Args:
            task_prompt_template: The task prompt template that may contain placeholders
            document_text: The document text content
            class_names_and_descriptions: Formatted class names and descriptions
            image_content: Optional image content to insert
            stage: Which call this prompt belongs to; decides whether the
                vocabulary placeholders and the few-shot examples render.

        Returns:
            List of content items with text and image content properly ordered
        """
        # A repeated {DOCUMENT_IMAGE} is refused on the whole template: the
        # few-shot split below renders each side separately and would attach the
        # image once per side.
        self._check_image_placeholder(task_prompt_template, stage)

        # Split the task prompt at the FEW_SHOT_EXAMPLES placeholder
        parts = task_prompt_template.split("{FEW_SHOT_EXAMPLES}")

        if len(parts) != 2:
            # Fallback to regular prompt processing if placeholder not found or malformed
            return self._build_content_with_or_without_image_placeholder(
                task_prompt_template,
                document_text,
                class_names_and_descriptions,
                image_content,
                stage=stage,
            )

        # Process both parts
        before_examples_content = self._build_content_with_or_without_image_placeholder(
            parts[0],
            document_text,
            class_names_and_descriptions,
            image_content,
            stage=stage,
        )
        after_examples_content = self._build_content_with_or_without_image_placeholder(
            parts[1],
            document_text,
            class_names_and_descriptions,
            image_content,
            stage=stage,
        )

        # Build content array
        content = []

        # Add the part before examples
        content.extend(before_examples_content)

        # Add few-shot examples from config (none for the splitting call)
        examples_content = self._few_shot_examples_content(stage)
        content.extend(examples_content)

        # Add the part after examples
        content.extend(after_examples_content)

        # No longer appending image content when no placeholder is found

        return content

    def _build_context_content(
        self,
        task_prompt_template: str,
        document_text: str,
        image_content: Optional[bytes],
        before_images: List[bytes],
        after_images: List[bytes],
        *,
        stage: str,
    ) -> List[Dict[str, Any]]:
        """Build the request content for the ``contextPagesCount > 0`` path.

        The context path used to be a separate, simpler content builder, and it
        diverged from :meth:`_build_content` in two ways that were both silent:

        - **``{FEW_SHOT_EXAMPLES}`` was never substituted.** Nothing split the
          template on it and ``_build_classification_substitutions`` has no such
          key, so the placeholder reached the model as the literal eight-word
          string and every configured ``x-aws-idp-examples`` was dropped.
          Examples defined but not sent is exactly the failure the placeholder
          was added to the default prompt to prevent.
        - **Images were attached whether or not the prompt asked for them.** The
          no-placeholder branch appended the page images anyway, so a
          deliberately text-only prompt (the documented way to get text-only
          classification before ``modality.images`` existed) silently paid for
          and sent every context page's image.

        This builder has the same two-level structure as :meth:`_build_content`
        — split on ``{FEW_SHOT_EXAMPLES}`` first, then handle
        ``{DOCUMENT_IMAGE}`` within each part — so the two paths now agree on
        both questions. The only thing it does differently is attach the
        *labelled* context images via :meth:`_build_images_with_context` rather
        than the single current-page image.

        ``stage`` is threaded through for the same reason it is on
        :meth:`_build_content`: this builder serves combined page
        classification **and** the splitting call at page granularity with
        ``contextPagesCount > 0``, and only the splitting call withholds the
        vocabulary.
        """
        self._check_image_placeholder(task_prompt_template, stage)
        parts = task_prompt_template.split("{FEW_SHOT_EXAMPLES}")

        if len(parts) != 2:
            # No placeholder (or a malformed repeat) — render as one segment,
            # matching _build_content's fallback.
            return self._build_context_content_segment(
                task_prompt_template,
                document_text,
                image_content,
                before_images,
                after_images,
                stage=stage,
            )

        content: List[Dict[str, Any]] = []
        content.extend(
            self._build_context_content_segment(
                parts[0],
                document_text,
                image_content,
                before_images,
                after_images,
                stage=stage,
            )
        )
        content.extend(self._few_shot_examples_content(stage))
        content.extend(
            self._build_context_content_segment(
                parts[1],
                document_text,
                image_content,
                before_images,
                after_images,
                stage=stage,
            )
        )
        return content

    def _build_context_content_segment(
        self,
        prompt_segment: str,
        document_text: str,
        image_content: Optional[bytes],
        before_images: List[bytes],
        after_images: List[bytes],
        *,
        stage: str,
    ) -> List[Dict[str, Any]]:
        """Render one segment of a context-path prompt, inserting context images.

        A segment with no ``{DOCUMENT_IMAGE}`` placeholder gets **no images**.
        That is the fix: the caller may hold images for the current page and its
        neighbours, and a prompt that does not ask for them must not receive
        them.

        Blank segments produce no content block at all — Bedrock rejects an empty
        text block, and a segment is legitimately blank when
        ``{FEW_SHOT_EXAMPLES}`` sits at one end of the template.
        """
        substitutions = self._build_classification_substitutions(
            document_text, self._format_classes_list(), stage=stage
        )

        if "{DOCUMENT_IMAGE}" not in prompt_segment:
            rendered = self._prepare_prompt_from_template(
                prompt_segment, substitutions, required_placeholders=[]
            )
            return [{"text": rendered}] if rendered.strip() else []

        # The caller checked the whole template: at most one placeholder.
        image_parts = prompt_segment.split("{DOCUMENT_IMAGE}")

        before_image = self._prepare_prompt_from_template(
            image_parts[0], substitutions, required_placeholders=[]
        )
        after_image = self._prepare_prompt_from_template(
            image_parts[1], substitutions, required_placeholders=[]
        )

        content = []
        if before_image.strip():
            content.append({"text": before_image})
        content.extend(
            self._build_images_with_context(
                current_image=image_content,
                before_images=before_images,
                after_images=after_images,
            )
        )
        if after_image.strip():
            content.append({"text": after_image})
        return content

    def classify_page_bedrock(
        self,
        page_id: str,
        text_uri: Optional[str] = None,
        image_uri: Optional[str] = None,
        raw_text_uri: Optional[str] = None,
        before_texts: Optional[List[str]] = None,
        after_texts: Optional[List[str]] = None,
        before_images: Optional[List[bytes]] = None,
        after_images: Optional[List[bytes]] = None,
        document_attributes: Optional[Mapping[str, Any]] = None,
    ) -> PageClassification:
        """
        Classify a single page using Bedrock LLMs.

        ``document_attributes`` is the document's caller-supplied attributes
        (#1851); only the keys ``classification.prompt_attributes`` lists are sent.

        Args:
            page_id: ID of the page
            text_uri: URI of the text content
            image_uri: URI of the image content
            raw_text_uri: URI of the raw text content
            before_texts: Optional list of text content from preceding pages (for context)
            after_texts: Optional list of text content from following pages (for context)
            before_images: Optional list of image content from preceding pages (for context)
            after_images: Optional list of image content from following pages (for context)

        Returns:
            PageClassification: Classification result for the page
        """
        # Initialize content variables
        text_content = None
        image_content = None
        # Why a page ended up with nothing to send, kept apart from the page
        # simply being empty: a read that failed is a fault, and must still fail
        # the document (see _classify_pages_multimodal), whereas an empty page
        # is an ordinary outcome.
        load_errors: List[str] = []

        # Load text content from URI.
        #
        # Deliberately NOT gated on the text modality, unlike the image load
        # below. The page-content regex shortcut
        # (``x-aws-idp-document-page-content-regex``) runs against this text and can
        # decide the page's class with no inference at all, so an images-only
        # configuration still needs it read. It is also the cheap half: one S3
        # GET against an image's GET plus a Pillow resize. The modality decides
        # what is *sent*, which the prompt rewrite handles.
        if text_uri:
            try:
                text_content = s3.get_text_content(text_uri)
            except Exception as e:
                logger.warning(f"Failed to load text content from {text_uri}: {e}")
                load_errors.append(f"page text could not be read: {e}")
                # Continue without text content

        # Load image content from URI with configurable dimensions.
        # Skipped entirely when the modality says images are not being sent —
        # loading one costs an S3 GET and a Pillow resize per page, and the
        # content builders would then discard it.
        _, send_images = self._resolve_modality()
        if image_uri and send_images:
            try:
                # Type-safe access to image config
                target_width = self._call().image.target_width
                target_height = self._call().image.target_height

                # Just pass the values directly - prepare_image handles empty strings/None
                image_content = image.prepare_image(
                    image_uri, target_width, target_height
                )
            except Exception as e:
                logger.warning(f"Failed to load image content from {image_uri}: {e}")
                load_errors.append(f"page image could not be read: {e}")
                # Continue without image content

        # Check for page content regex match (combined strategy, page granularity only)
        if text_content:
            regex_matched_class = self._check_page_content_regex(text_content)
            if regex_matched_class:
                logger.info(
                    f"Page {page_id} classified as '{regex_matched_class}' based on content regex match. Skipping LLM classification."
                )

                # Create and return classification result with regex match
                return PageClassification(
                    page_id=page_id,
                    classification=DocumentClassification(
                        doc_type=regex_matched_class,
                        confidence=1.0,  # High confidence for regex matches
                        metadata={
                            "regex_matched": True,
                            "document_boundary": "continue",  # Default boundary
                        },
                    ),
                    image_uri=image_uri,
                    text_uri=text_uri,
                    raw_text_uri=raw_text_uri,
                )

        # Verify we have at least some content to classify. Whitespace is not
        # content: OCR of a blank sheet commonly yields line breaks or spaces
        # rather than "", and sending that to the model buys a class the page
        # gives it no evidence for.
        has_text = bool(text_content and text_content.strip())
        if not has_text and not image_content:
            logger.warning(f"No content available for page {page_id}")
            # Genuinely empty only when nothing went wrong: the page's text was
            # read and is empty, and no image was expected because images are
            # not sent. A failed read, or a page artifact that is missing, is
            # not an empty page — it keeps failing the document as it always
            # has, because the page may well have content nobody looked at.
            page_is_empty = bool(text_uri) and not send_images and not load_errors
            if page_is_empty:
                error_message = NO_CONTENT_IMAGES_OFF_MESSAGE
            elif load_errors:
                error_message = "No content available for classification: " + (
                    "; ".join(load_errors)
                )
            else:
                error_message = "No content available for classification"
            result = self._create_unclassified_result(
                page_id=page_id,
                image_uri=image_uri,
                text_uri=text_uri,
                raw_text_uri=raw_text_uri,
                error_message=error_message,
                reason=UNCLASSIFIED_NO_CONTENT,
            )
            result.classification.metadata["page_empty"] = page_is_empty
            return result

        # Get classification configuration
        config = self._get_classification_config()

        # Check if context is being used
        has_context = bool(before_texts or after_texts or before_images or after_images)

        if has_context:
            # Build text content with context
            document_text = self._build_text_with_context(
                current_text=text_content or "",
                before_texts=before_texts or [],
                after_texts=after_texts or [],
            )

            content = self._build_context_content(
                task_prompt_template=config["task_prompt"],
                document_text=document_text,
                image_content=image_content,
                before_images=before_images or [],
                after_images=after_images or [],
                stage=config["stage"],
            )

            logger.info(
                f"Classifying page {page_id} with context: {len(before_texts or [])} pages before, {len(after_texts or [])} pages after"
            )
        else:
            # Build content without context (original behavior)
            content = self._build_content(
                config["task_prompt"],
                text_content or "",
                self._format_classes_list(),
                image_content,
                stage=config["stage"],
            )
        content = self._with_attribute_block(
            content, document_attributes, config["stage"]
        )

        logger.info(f"Classifying page {page_id} with Bedrock")

        t0 = time.time()

        # Invoke Bedrock model
        try:
            # Validation/retry loop: re-prompt the model when it returns a class
            # that is not in the configured vocabulary. When enforcement is
            # disabled, the loop runs exactly once and preserves legacy
            # "warn and use anyway" behavior.
            enforce = self._class_validation_enforced()
            max_retries = self._class_validation_retries() if enforce else 0
            attempt_content = content
            metering: Dict[str, Any] = {}
            doc_type = ""
            document_boundary = "continue"
            # Both OPTIONAL outputs, reset per attempt below so a retry's values
            # never leak from the rejected attempt: the confidence the model
            # reported for a class we threw away does not apply to the new one.
            confidence: Optional[float] = None
            classification_reason: Optional[str] = None
            candidates: List[Dict[str, Any]] = []
            validation_error: Optional[str] = None

            for attempt in range(max_retries + 1):
                response_with_metering = self._invoke_bedrock_model(
                    content=attempt_content, config=config
                )

                response = response_with_metering["response"]
                # Accumulate metering across all attempts so token usage from
                # retries is not lost. Assign the first attempt's metering
                # directly (preserving its exact shape) and merge subsequent
                # attempts.
                attempt_metering = response_with_metering.get("metering", {})
                if not metering:
                    metering = attempt_metering
                else:
                    metering = utils.merge_metering_data(metering, attempt_metering)

                # Extract classification result
                # Defensive: Handle case where LLM returns empty content array
                content_array = response["output"]["message"].get("content", [])
                if not content_array or len(content_array) == 0:
                    logger.error(
                        "LLM returned empty content array in classification response",
                        extra={"page_id": page_id, "response": response},
                    )
                    raise ValueError(
                        f"Classification failed for page {page_id}: LLM returned empty response"
                    )

                # Reasoning models (Claude Sonnet 5 / 4.6+, extended thinking on)
                # emit reasoningContent block(s) before the answer text block, so
                # content[0] may not be the text. Concatenate all text blocks.
                classification_text = "".join(
                    item["text"]
                    for item in content_array
                    if isinstance(item, dict) and isinstance(item.get("text"), str)
                )

                # Try to extract structured data (JSON or YAML) from the response
                confidence = None
                classification_reason = None
                candidates = []
                try:
                    classification_data, detected_format = (
                        extract_structured_data_from_text(classification_text)
                    )
                    if isinstance(classification_data, dict):
                        doc_type = classification_data.get("class", "")
                        document_boundary = classification_data.get(
                            "document_boundary", "continue"
                        )
                        # All optional. `confidence` has been a documented part
                        # of this response shape for a long time but was
                        # discarded (GitHub #673); `classification_reason` is
                        # asked for by the DEFAULT prompt — those output tokens
                        # were bought on every page and dropped; `candidates` is
                        # what confidence.mode=topk requests.
                        # Parsing is NOT gated on the mode: a custom prompt that
                        # asks for any of these is honoured, and a prompt that
                        # asks for none simply yields None/[].
                        confidence, candidates = resolve_class_and_confidence(
                            reported_class=doc_type,
                            reported_confidence=classification_data.get("confidence"),
                            reported_candidates=classification_data.get("candidates"),
                            valid_classes=self.valid_doc_types,
                        )
                        reason = classification_data.get("classification_reason")
                        if isinstance(reason, str) and reason.strip():
                            classification_reason = reason.strip()
                        # The keys and the class only: the values are the
                        # model's text (a reason can quote the page).
                        logger.info(
                            f"Parsed classification response as {detected_format}: "
                            f"class {utils.logged_reply_value(doc_type)}, keys "
                            f"{_logged_key_names(classification_data)}"
                        )
                    else:
                        # If parsing failed, try to extract classification directly from text
                        doc_type = self._extract_class_from_text(classification_text)
                        document_boundary = "continue"
                except Exception as e:
                    logger.warning(
                        f"Failed to parse structured data from response: {e}"
                    )
                    # Try to extract classification directly from text
                    doc_type = self._extract_class_from_text(classification_text)
                    document_boundary = "continue"

                # Validate the predicted class against the configured vocabulary
                if doc_type and doc_type in self.valid_doc_types:
                    break  # Valid prediction - done

                if not enforce:
                    # Legacy behavior: warn and use the prediction as-is.
                    if not doc_type:
                        doc_type = UNCLASSIFIED_CLASS
                        logger.warning(
                            f"Empty classification for page {page_id}, using 'unclassified'"
                        )
                    else:
                        logger.warning(
                            f"Unknown document type "
                            f"{utils.logged_reply_value(doc_type)} for page "
                            f"{page_id}, valid types are: "
                            f"{', '.join(self.valid_doc_types)}"
                        )
                        # Still use the classification, it might be a new valid type
                    break

                # Enforcement is on and the prediction is invalid.
                invalid_value = doc_type or "(empty)"
                if attempt < max_retries:
                    logger.warning(
                        f"Invalid class {utils.logged_reply_value(invalid_value)} for "
                        f"page {page_id} (attempt {attempt + 1}/"
                        f"{max_retries + 1}); re-prompting with valid classes."
                    )
                    attempt_content = self._build_validation_retry_content(
                        content, invalid_value
                    )
                else:
                    # Retries exhausted - assign configured fallback class.
                    fallback = self._fallback_class()
                    validation_error = (
                        f"Model returned invalid class '{invalid_value}' after "
                        f"{max_retries + 1} attempt(s); assigned fallback "
                        f"'{fallback}'."
                    )
                    # Logged with the class cut; the stored error keeps it whole.
                    logger.error(
                        f"Page {page_id}: model returned invalid class "
                        f"{utils.logged_reply_value(invalid_value)} after "
                        f"{max_retries + 1} attempt(s); assigned fallback "
                        f"'{fallback}'."
                    )
                    doc_type = fallback
                    # The class is now ours, not the model's, so neither its
                    # confidence, its reasoning nor its ranked alternatives
                    # describe the stored class.
                    confidence = None
                    classification_reason = None
                    candidates = []

            t1 = time.time()
            logger.info(
                f"Time taken for classification of page {page_id}: {t1 - t0:.2f} seconds"
            )

            logger.info(
                f"Page {page_id} classified as {utils.logged_reply_value(doc_type)}"
            )

            # Create and return classification result
            metadata: Dict[str, Any] = {
                "metering": metering,
                "document_boundary": str(document_boundary).lower(),
            }
            if validation_error:
                metadata["validation_error"] = validation_error
            elif (
                confidence is None
                and doc_type
                and doc_type != UNCLASSIFIED_CLASS
                and self._class_confidence_requested(self.STAGE_CLASSIFICATION)
            ):
                # The model's own class, asked for a score and given none that
                # could be read (GitHub #2039); _record_missing_confidence_issue
                # reports it once sections exist.
                metadata["confidence_missing"] = True
            # Travels in metadata alongside document_boundary so the cache and
            # the section builders carry it, and is copied onto the declared
            # Page.classification_reason field by _classify_pages_multimodal.
            if classification_reason:
                metadata["classification_reason"] = classification_reason
            # The ranked runner-up classes ("80% W-2, 15% 1099"), which are the
            # actual answer to "what else could this have been?". Travels the
            # same way as the reason above.
            if candidates:
                metadata["classification_candidates"] = candidates

            return PageClassification(
                page_id=page_id,
                classification=DocumentClassification(
                    doc_type=doc_type,
                    # None unless the model was asked for a confidence and
                    # returned a usable one — see parse_confidence.
                    confidence=confidence,
                    metadata=metadata,
                ),
                image_uri=image_uri,
                text_uri=text_uri,
                raw_text_uri=raw_text_uri,
            )
        except Exception as e:
            logger.error(f"Error classifying page {page_id}: {str(e)}")
            raise

    def classify_page_sagemaker(
        self,
        page_id: str,
        image_uri: Optional[str] = None,
        raw_text_uri: Optional[str] = None,
        text_uri: Optional[str] = None,
    ) -> PageClassification:
        """
        Classify a single page using SageMaker UDOP model endpoint.

        Args:
            page_id: ID of the page
            image_uri: URI of the page image
            raw_text_uri: URI of the raw text (Textract output)
            text_uri: URI of the processed text

        Returns:
            PageClassification: Classification result for the page
        """
        # Verify we have the required URIs
        if not image_uri or not raw_text_uri:
            logger.warning(f"Missing required URIs for page {page_id}")
            return self._create_unclassified_result(
                page_id=page_id,
                image_uri=image_uri,
                text_uri=text_uri,
                raw_text_uri=raw_text_uri,
                error_message="Missing required image_uri or raw_text_uri",
            )

        # Use the stored endpoint name
        endpoint_name = self.sagemaker_endpoint

        # Prepare payload
        payload = {
            "input_image": image_uri,
            "input_textract": raw_text_uri,
            "prompt": "",
            "debug": 0,
        }

        # Implement retry logic
        retry_count = 0
        metering = {}

        while retry_count < self.MAX_RETRIES:
            try:
                logger.info(
                    f"Classifying page {page_id} with SageMaker UDOP model. Payload: {json.dumps(payload)}"
                )
                t0 = time.time()

                # Invoke endpoint
                response = self.sm_client.invoke_endpoint(
                    EndpointName=endpoint_name,
                    ContentType="application/json",
                    Body=json.dumps(payload),
                )

                duration = time.time() - t0

                # Parse response
                response_body = json.loads(response["Body"].read().decode())
                doc_type = response_body.get("prediction", UNCLASSIFIED_CLASS)

                # Log success metrics
                logger.info(
                    f"Page {page_id} classification successful in {duration:.2f}s. Response: {response_body}"
                )

                # Add some metering data for consistency with Bedrock
                metering = {
                    "Classification/sagemaker/invoke_endpoint": {
                        "invocations": 1,
                    }
                }

                # Create and return classification result
                return PageClassification(
                    page_id=page_id,
                    classification=DocumentClassification(
                        doc_type=doc_type,
                        # Not scored: the UDOP endpoint returns a prediction with
                        # no score, so there is nothing to report. This used to
                        # claim 1.0, which asserted certainty the endpoint never
                        # expressed.
                        confidence=None,
                        metadata={
                            "metering": metering,
                            "document_boundary": "continue",
                        },
                    ),
                    image_uri=image_uri,
                    text_uri=text_uri,
                    raw_text_uri=raw_text_uri,
                )

            except ClientError as e:
                error_code = e.response["Error"]["Code"]
                error_message = e.response["Error"]["Message"]

                retryable_errors = [
                    "ThrottlingException",
                    "ServiceQuotaExceededException",
                    "RequestLimitExceeded",
                    "TooManyRequestsException",
                ]

                if error_code in retryable_errors:
                    retry_count += 1

                    if retry_count == self.MAX_RETRIES:
                        logger.error(
                            f"Max retries ({self.MAX_RETRIES}) exceeded for page {page_id}"
                        )
                        break

                    backoff = utils.calculate_backoff(
                        retry_count, self.INITIAL_BACKOFF, self.MAX_BACKOFF
                    )
                    logger.warning(
                        f"SageMaker throttling occurred for page {page_id} "
                        f"(attempt {retry_count}/{self.MAX_RETRIES}). "
                        f"Error: {error_message}. "
                        f"Backing off for {backoff:.2f}s"
                    )

                    time.sleep(
                        backoff
                    )  # semgrep-ignore: arbitrary-sleep - Intentional delay backoff/retry. Duration is algorithmic and not user-controlled.
                else:
                    logger.error(
                        f"Non-retryable SageMaker error for page {page_id}: "
                        f"{error_code} - {error_message}"
                    )
                    # Return unclassified with error
                    return self._create_unclassified_result(
                        page_id=page_id,
                        image_uri=image_uri,
                        text_uri=text_uri,
                        raw_text_uri=raw_text_uri,
                        error_message=f"{error_code}: {error_message}",
                    )
            except Exception as e:
                logger.error(f"Unexpected error classifying page {page_id}: {str(e)}")
                # Return unclassified with error
                return self._create_unclassified_result(
                    page_id=page_id,
                    image_uri=image_uri,
                    text_uri=text_uri,
                    raw_text_uri=raw_text_uri,
                    error_message=str(e),
                )

        # If we've reached here after max retries, return error
        return self._create_unclassified_result(
            page_id=page_id,
            image_uri=image_uri,
            text_uri=text_uri,
            raw_text_uri=raw_text_uri,
            error_message="Max retries exceeded for SageMaker classification",
        )

    def classify_page(
        self,
        page_id: str,
        text_uri: Optional[str] = None,
        image_uri: Optional[str] = None,
        raw_text_uri: Optional[str] = None,
        document_attributes: Optional[Mapping[str, Any]] = None,
    ) -> PageClassification:
        """
        Classify a single page based on its text and/or image content.
        Uses the configured backend (Bedrock or SageMaker).

        Args:
            page_id: ID of the page
            text_uri: URI of the text content
            image_uri: URI of the image content
            raw_text_uri: URI of the raw text content

        Returns:
            PageClassification: Classification result for the page
        """
        if self.backend == "bedrock":
            return self.classify_page_bedrock(
                page_id=page_id,
                text_uri=text_uri,
                image_uri=image_uri,
                raw_text_uri=raw_text_uri,
                document_attributes=document_attributes,
            )
        else:  # sagemaker
            return self.classify_page_sagemaker(
                page_id=page_id,
                image_uri=image_uri,
                raw_text_uri=raw_text_uri,
                text_uri=text_uri,
            )

    def _build_validation_retry_content(
        self, original_content: List[Dict[str, Any]], invalid_class: str
    ) -> List[Dict[str, Any]]:
        """
        Build the content for a validation retry by appending a correction
        instruction to the original content.

        Because classification typically runs at temperature 0.0, re-sending
        the identical request would return the identical (invalid) answer. The
        appended correction message changes the input so the model is steered
        back to the allowed vocabulary. This is a single-turn re-prompt: we
        re-send the original content plus the correction, rather than threading
        a multi-turn conversation history.

        Args:
            original_content: The content list from the initial invocation.
            invalid_class: The out-of-vocabulary class the model returned.

        Returns:
            A new content list (the original is not mutated) with the
            correction instruction appended.
        """
        valid_classes = ", ".join(sorted(self.valid_doc_types))
        correction = (
            f"\n\nYour previous response classified the document as "  # nosec B608 - LLM reclassification prompt text, not a SQL query
            f"'{invalid_class}', which is NOT a valid class. You MUST choose "
            f"exactly one class from this list: [{valid_classes}]. "
            f"Respond again using the required output format and select only "
            f"from the allowed classes."
        )
        # Shallow-copy the list and append a new text item. The original
        # content dicts are not mutated.
        return list(original_content) + [{"text": correction}]

    def _invoke_bedrock_model(
        self,
        content: List[Dict[str, Any]],
        config: Dict[str, Any],
        enforcement: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Invoke Bedrock model (or LambdaHook) with standard parameters.

        Args:
            content: Content to send to the model
            config: Configuration with model parameters
            enforcement: Extra ``invoke_model`` arguments that put the reply's
                shape on the request (``tool_config`` and ``tool_choice``, or
                ``output_config``), from
                :func:`schema_enforcement.plan_request`. Only the packet calls
                pass it, and only when ``packet.schema_enforcement`` applies;
                otherwise nothing is added, so the request is unchanged.

        Returns:
            Dictionary with response and metering data
        """
        try:
            response = bedrock.invoke_model(
                **(enforcement or {}),
                model_id=config["model_id"],
                system_prompt=config["system_prompt"],
                content=content,
                temperature=config["temperature"],
                top_k=config["top_k"],
                top_p=config["top_p"],
                max_tokens=config["max_tokens"],
                # The combined call bills under "Classification".
                # Split-then-classify bills its two calls under "Splitting" and
                # "SectionClassification".
                context=config.get("metering_context", "Classification"),
                model_lambda_hook_arn=config.get(
                    "model_lambda_hook_arn", self._call().model_lambda_hook_arn
                ),
                reasoning_effort=config.get("reasoning_effort"),
            )
        except Exception as exc:
            # ⚠️ Enriched HERE rather than at a call site, because this is the one
            # choke point every classification request goes through — page-level,
            # packet, the splitting call and section classification. The same
            # per-call `modality.images` setting attaches images on the
            # first three, and page granularity is the DEFAULT, so a hint added
            # only to the packet path would miss the common case. Fixing the
            # instance and not the class is the recurring defect this repository
            # names; this is the class.
            _annotate_image_refusal(exc, content, config)
            raise
        # A reply the content filter or a guardrail withheld arrives as a 200
        # whose text is empty, cut short, or the guardrail's own message. Raised
        # as a block, so every classification path handles it as it handles a
        # blocked ValidationException rather than reading that text as a class.
        from idp_common.utils.bedrock_utils import raise_if_output_withheld

        raise_if_output_withheld(response)
        return response

    def _create_unclassified_result(
        self,
        page_id: str,
        image_uri: Optional[str] = None,
        text_uri: Optional[str] = None,
        raw_text_uri: Optional[str] = None,
        error_message: str = "Unknown error",
        reason: str = UNCLASSIFIED_FAILED,
    ) -> PageClassification:
        """
        Create a standard unclassified result with error information.

        ``reason`` separates the two situations that reach this method, because
        they are not the same event and ``_record_unclassified_page_issues``
        reports them at different severities: a page the service had nothing to
        send (:data:`UNCLASSIFIED_NO_CONTENT`) may simply be empty, whereas a
        classification attempt that errored or exhausted its retries
        (:data:`UNCLASSIFIED_FAILED`) means the page's class is unknown because
        something went wrong. It defaults to the latter so a call site added later
        is loud rather than quiet by omission.

        Args:
            page_id: ID of the page
            image_uri: Optional URI of the image
            text_uri: Optional URI of the text content
            raw_text_uri: Optional URI of the raw text
            error_message: Error message to include in metadata
            reason: :data:`UNCLASSIFIED_FAILED` or :data:`UNCLASSIFIED_NO_CONTENT`

        Returns:
            PageClassification with unclassified result
        """
        return PageClassification(
            page_id=page_id,
            classification=DocumentClassification(
                doc_type=UNCLASSIFIED_CLASS,
                confidence=0.0,
                metadata={"error": error_message, "unclassified_reason": reason},
            ),
            image_uri=image_uri,
            text_uri=text_uri,
            raw_text_uri=raw_text_uri,
        )

    def _content_filtered_page_result(
        self, page_id: str, page: Any, error: BaseException
    ) -> PageClassification:
        """The result for a page whose classification reply a content filter withheld.

        Unclassified, with the block as the error ``_record_unclassified_page_issues``
        reports. The caller keeps it out of ``document.errors``.
        """
        logger.error(
            "Content filter blocked classification of page %s; labelling it '%s' "
            "and continuing with the rest of the document: %s",
            page_id,
            UNCLASSIFIED_CLASS,
            error,
        )
        return self._create_unclassified_result(
            page_id=page_id,
            image_uri=getattr(page, "image_uri", None),
            text_uri=getattr(page, "parsed_text_uri", None),
            raw_text_uri=getattr(page, "raw_text_uri", None),
            error_message=_content_filter_detail(error),
            reason=UNCLASSIFIED_FAILED,
        )

    def _record_unclassified_page_issues(
        self, document: Document, all_page_results: List[PageClassification]
    ) -> None:
        """Record on each section why classification could not classify its pages.

        Classification produced no ``ProcessingIssue`` of any kind before this: a
        page whose classification failed after retries became ``unclassified`` with
        the reason in ``DocumentClassification.metadata["error"]``, and a page whose
        class was out of vocabulary after ``maxValidationRetries`` was coerced to
        ``invalidClassFallback`` with the reason in ``metadata["validation_error"]``.
        Neither reached anywhere a user looks. ``metadata`` is copied onto the
        ``Page`` object with ``setattr``, and ``Page`` has no ``metadata`` field, so
        it is absent from ``Document.to_dict`` and never survives the Step Functions
        hop or reaches DynamoDB; the matching ``document.errors`` line is read only
        by ``processresults_function``'s ``Status.FAILED`` branch, which a document
        that completes never enters. The document therefore finished green while a
        page's class was a fallback nobody chose.

        The issue is attached to the SECTION the page belongs to, not to the
        document, because ``ProcessingIssues`` is a Section field in the GraphQL
        schema — a document-level issue would bump ``ProcessingIssueCount`` and
        then have no text to show. One issue per (section, reason) with the page
        ids listed, rather than one per page, so a 50-page section cannot produce
        50 identical rows.

        The message describes the page's outcome, not the setting that produced
        it. A page can end up with a class its own result did not have — under
        ``sectionSplitting: disabled`` every page takes the one section's winning
        class, and a document-name regex match pins every page to the matched
        class — and such a page is extracted against that class's schema (when it
        has one), not left ``unclassified`` and not extracted against the
        fallback's. So the
        wording is chosen per section by comparing the class classification gave
        the page with the class its section ended up with, which is known here
        because this runs after the sections are built.

        Severity follows what happened, which is also what keeps this usable:

        * a classification that **failed** or exhausted its retries → ``error``;
        * an out-of-vocabulary class **coerced to the fallback** → ``warning``: a
          class was assigned, it is just not the model's, and it is the commonest
          of the three because it is where a page the model cannot place ends up;
        * a page with **nothing to classify** → ``warning``. Note what that
          actually requires: no usable OCR text AND no page image, since
          ``classify_page_bedrock`` checks both. With images on, a blank page
          normally still has an image and does not land here — this is then
          missing page artifacts. With ``modality.images`` off the image is never
          loaded, so every page without OCR text lands here, and the message says
          so. Warning rather than error, and the page does not reach
          ``document.errors`` either, so the rest of the document still
          completes.

        No CloudWatch metric is published from here. Every fleet-level alarm in
        this stack is paired with a threshold parameter a deployer tunes, and none
        of the three cases above has an established base rate to set one from;
        emitting an unalarmed metric would only add cost. The issues reach the
        Sections panel and the document list's ``ProcessingIssueCount`` badge, which
        is what an operator looks at.

        ⚠️ The document list's badge is **severity-blind** — it renders
        ``ProcessingIssueCount``, which counts warnings and errors alike — so a
        deployment whose documents routinely contain pages the classifier cannot
        place will see "Processing Issues" on them. That is the intended reading,
        since those pages produced no extracted data, but it is the cost of the
        signal; the lever is to define a class the model can legitimately choose for
        them (a catch-all "other"), which removes the condition rather than hiding
        it.

        The badge itself clears on reprocessing, because reprocessing goes through
        ``create_document``, which writes the whole item with ``Put`` and so replaces
        ``ProcessingIssueCount`` outright. The incremental ``update_document`` path
        writes that count only when the document object it is given actually carries
        the sections the count is derived from — a document with no sections reports
        ``0`` by absence rather than by measurement, and writing it would erase a
        count a per-section write had just recorded.

        ``HasProcessingIssues`` is written alongside the count but has **no reader**:
        it is not a GSI key, not projected, not queried, not in the UI and not in any
        Glue or Athena schema. It is also only ever ``SET`` and never ``REMOVE``d, so
        a document that once carried an issue keeps the attribute after a later run
        cleared it. Nothing reads it, so nothing is currently wrong — but it is not a
        filter to build on as it stands.
        """
        if not document.sections:
            return

        # reason code -> (page ids, one representative message)
        # code -> {page_id: detail}. Per PAGE, not per code: two pages can fail the
        # same way for different reasons (page 3 AccessDenied, page 40 Throttling),
        # and keeping only the first detail made every section's root_cause blame
        # one of them for all of them — which listing the page ids beside it turns
        # from a vague message into an actively wrong one.
        by_reason: Dict[str, Dict[str, str]] = {}
        # page_id -> the class classification itself gave the page. The page may
        # then carry another class: ``sectionSplitting: disabled`` gives every
        # page the one section's winning class, and a document-name regex match
        # pins every page to the matched class before splitting (the class it
        # had is kept under CLASS_BEFORE_PIN_KEY). The message has to say which
        # of the two the page ended up with, so it is compared with the section
        # below.
        own_class: Dict[str, str] = {}
        for result in all_page_results:
            metadata = result.classification.metadata or {}
            error_message = metadata.get("error")
            validation_error = metadata.get("validation_error")
            if error_message:
                unclassified_reason = metadata.get(
                    "unclassified_reason", UNCLASSIFIED_FAILED
                )
                # A no-content page whose text or image could not be read is a
                # failure, not an empty page: classify_page_bedrock says which
                # with ``page_empty``. A result without the key (an older or
                # hand-built one) keeps the no-content reading it always had.
                code = (
                    "classification_page_no_content"
                    if unclassified_reason == UNCLASSIFIED_NO_CONTENT
                    and metadata.get("page_empty", True)
                    else "classification_failed"
                )
                detail = str(error_message)
            elif validation_error:
                code = "classification_invalid_class_fallback"
                detail = str(validation_error)
            else:
                continue
            # Bounded before it is stored. A validation_error embeds the model's
            # rejected output, which on a parse failure is a whole line of raw
            # generation; these issues ride to DynamoDB inside the section map,
            # which has a 400 KB item ceiling that the assessment path guards
            # explicitly and ``serialize_processing_issues`` does not truncate.
            by_reason.setdefault(code, {})[str(result.page_id)] = detail[
                :_MAX_ISSUE_DETAIL_CHARS
            ]
            own_class[str(result.page_id)] = str(
                metadata.get(CLASS_BEFORE_PIN_KEY)
                or result.classification.doc_type
                or ""
            )

        if not by_reason:
            return

        severities = {
            "classification_failed": "error",
            "classification_page_no_content": "warning",
            "classification_invalid_class_fallback": "warning",
        }
        # Two wordings per code, chosen per section from what actually happened
        # rather than from the configured mode: the page kept the class
        # classification gave it (its own section, or a section of that class),
        # or it sits in a section of another class and was relabelled with it.
        # Only the second is extracted against the section's schema, so a
        # message written for the first is false there.
        messages = {
            "classification_failed": (
                "Classification did not produce a class for {count} page(s) "
                "({pages}), which were labelled '{unclassified}'. No class means no "
                "extraction schema, so those pages' fields were not extracted and "
                "the section holds no data for them."
            ),
            "classification_page_no_content": (
                "{count} page(s) ({pages}) had nothing to classify — no usable "
                "OCR text, and no page image was loaded or images are not sent "
                "— so they were labelled '{unclassified}' and the rest of the "
                "document was classified without them. No fields were extracted "
                "from them. Check the OCR step for those pages unless they are "
                "genuinely empty."
            ),
            "classification_invalid_class_fallback": (
                "The model returned a class outside the configured vocabulary for "
                "{count} page(s) ({pages}) after every retry, so the configured "
                "fallback class was assigned instead. The stored class is not the "
                "model's answer, and extraction ran against the fallback's schema."
            ),
        }
        # The relabelled wording: what classification found, then which class
        # the page was given, then what that meant for extraction. The section's
        # class has a schema only when it is a configured class; with
        # ``enforceValidClasses`` off, or a fallback that is not configured, the
        # one section can carry a class extraction has no schema for.
        found = {
            "classification_failed": (
                "Classification did not produce a class for {count} page(s) ({pages})."
            ),
            "classification_page_no_content": (
                "{count} page(s) ({pages}) had nothing to classify — no usable "
                "OCR text, and no page image was loaded or images are not sent."
            ),
            "classification_invalid_class_fallback": (
                "The model returned a class outside the configured vocabulary for "
                "{count} page(s) ({pages}) after every retry, so the configured "
                "fallback class was assigned."
            ),
        }
        given = (
            " They are in a section whose class is '{section_class}', so they "
            "were given that class"
        )
        extracted = {
            "classification_failed": (
                " and extracted against its schema with the rest of the section, "
                "although classification never established that they belong to it."
            ),
            "classification_page_no_content": (
                " and extracted with the rest of the section, with no OCR text of "
                "their own. Check the OCR step for those pages unless they are "
                "genuinely empty."
            ),
            "classification_invalid_class_fallback": (
                " instead and extraction ran against its schema, not the "
                "fallback's. Neither class is the model's answer for them."
            ),
        }
        no_schema = (
            ". '{section_class}' is not a configured class, so there is no "
            "extraction schema for it and nothing was extracted from the section."
        )
        # A class configured with ``x-aws-idp-exclude-from-processing`` is
        # skipped by extraction (``_mark_excluded_sections`` flags the section
        # after this runs), so neither wording that says the pages were
        # extracted is true for it.
        excluded = (
            " '{section_class}' is excluded from processing by its configuration, "
            "so nothing was extracted from the section."
        )

        for code, detail_by_page in by_reason.items():
            for section in document.sections:
                section_pages = sorted(
                    (
                        str(pid)
                        for pid in section.page_ids
                        if str(pid) in detail_by_page
                    ),
                    key=str,
                )
                if not section_pages:
                    continue
                # Only the distinct reasons THIS section's pages actually met, so
                # the root_cause cannot attribute one page's failure to another.
                seen_details: List[str] = []
                for pid in section_pages:
                    detail = detail_by_page[pid]
                    if detail not in seen_details:
                        seen_details.append(detail)
                shown = seen_details[:_MAX_ISSUE_DETAILS]
                root_cause = "; ".join(shown)
                if len(seen_details) > len(shown):
                    root_cause += f"; and {len(seen_details) - len(shown)} more"
                relabelled = any(
                    own_class[pid] != str(section.classification or "")
                    for pid in section_pages
                )
                section_type = self.get_doc_type(section.classification)
                is_excluded = bool(section_type and section_type.excluded)
                if not relabelled:
                    if is_excluded and code == "classification_invalid_class_fallback":
                        # The ordinary wording says extraction ran against the
                        # fallback's schema; for an excluded fallback it did not.
                        template = (
                            found[code]
                            + " The stored class is not the model's answer."
                            + excluded
                        )
                    else:
                        template = messages[code]
                elif is_excluded:
                    template = found[code] + given + "." + excluded
                elif section.classification in self.valid_doc_types:
                    template = found[code] + given + extracted[code]
                else:
                    template = found[code] + given + no_schema
                issue = ProcessingIssue(
                    stage="classification",
                    severity=severities[code],
                    code=code,
                    message=template.format(
                        count=len(section_pages),
                        pages=", ".join(section_pages),
                        unclassified=UNCLASSIFIED_CLASS,
                        section_class=section.classification,
                    ),
                    root_cause=f"{root_cause} (pages {', '.join(section_pages)})",
                    section_id=section.section_id,
                    details={"page_ids": section_pages},
                )
                # Replace only this stage's issues: downstream stages write their
                # own onto the same section and the DynamoDB writer replaces the
                # whole section map, so anything else here must survive. Matching
                # on the code as well keeps two different classification issues on
                # one section (a failed page and a fallback page) from evicting
                # each other.
                section.processing_issues = [
                    pi
                    for pi in (section.processing_issues or [])
                    if not (
                        getattr(pi, "stage", None) == "classification"
                        and getattr(pi, "code", None) == code
                    )
                ] + [issue]
                logger.warning(
                    "Recorded classification ProcessingIssue %s on section %s for "
                    "page(s) %s",
                    code,
                    section.section_id,
                    ", ".join(section_pages),
                )

    def _extract_class_from_text(self, text: str) -> str:
        """Extract class name from text if JSON parsing fails."""
        # Check for common patterns
        patterns = [
            "class: ",
            "document type: ",
            "document class: ",
            "classification: ",
            "type: ",
        ]

        text_lower = text.lower()
        for pattern in patterns:
            if pattern in text_lower:
                start_idx = text_lower.find(pattern) + len(pattern)
                end_idx = text_lower.find("\n", start_idx)
                if end_idx == -1:
                    end_idx = len(text_lower)

                return text[start_idx:end_idx].strip().strip("\"'")

        return ""

    def _get_cache_key(self, document: Document) -> str:
        """
        Generate cache key for a document.

        Args:
            document: Document object

        Returns:
            Cache key string
        """
        workflow_id = (
            document.workflow_execution_arn.split(":")[-1]
            if document.workflow_execution_arn
            else "unknown"
        )
        return f"classcache#{document.id}#{workflow_id}"

    def _get_cached_page_classifications(
        self, document: Document
    ) -> Dict[str, PageClassification]:
        """
        Retrieve cached page classifications for a document.

        Args:
            document: Document object

        Returns:
            Dictionary mapping page_id to cached PageClassification, empty dict if no cache
        """

        logger.info(
            f"Attempting to retrieve cached page classifications for document {document.id}"
        )

        if not self.cache_table:
            return {}

        cache_key = self._get_cache_key(document)

        try:
            response = self.cache_table.get_item(Key={"PK": cache_key, "SK": "none"})

            if "Item" not in response:
                logger.info(f"No cache entry found for document {document.id}")
                return {}

            # Parse cached data from JSON
            cached_data = response["Item"]
            logger.debug(f"Cached data keys: {list(cached_data.keys())}")
            page_classifications = {}

            # Extract page classifications from JSON attribute
            if "page_classifications" in cached_data:
                try:
                    page_data_list = json.loads(cached_data["page_classifications"])

                    for page_data in page_data_list:
                        page_id = page_data["page_id"]
                        page_classifications[page_id] = PageClassification(
                            page_id=page_id,
                            classification=DocumentClassification(
                                doc_type=page_data["classification"]["doc_type"],
                                # .get: a cache entry written before confidence
                                # was optional (or by a run that produced none)
                                # has no key, and a missing score is not an
                                # error — it reads back as not scored.
                                confidence=page_data["classification"].get(
                                    "confidence"
                                ),
                                metadata=page_data["classification"]["metadata"],
                            ),
                            image_uri=page_data.get("image_uri"),
                            text_uri=page_data.get("text_uri"),
                            raw_text_uri=page_data.get("raw_text_uri"),
                        )

                    if page_classifications:
                        logger.info(
                            f"Retrieved {len(page_classifications)} cached page classifications for document {document.id} (PK: {cache_key})"
                        )

                except json.JSONDecodeError as e:
                    logger.warning(
                        f"Failed to parse cached page classifications JSON for document {document.id}: {e}"
                    )

            return page_classifications

        except Exception as e:
            logger.warning(
                f"Failed to retrieve cached classifications for document {document.id}: {e}"
            )
            return {}

    def _cache_successful_page_classifications(
        self, document: Document, page_classifications: List[PageClassification]
    ) -> None:
        """
        Cache successful page classifications to DynamoDB as a JSON-serialized list.

        Args:
            document: Document object
            page_classifications: List of successful page classifications
        """
        if not self.cache_table or not page_classifications:
            return

        cache_key = self._get_cache_key(document)

        try:
            # Filter out failed classifications and prepare data for JSON serialization
            successful_pages = []
            for page_result in page_classifications:
                # Only cache if there's no error in the metadata
                if "error" not in page_result.classification.metadata:
                    page_data = {
                        "page_id": page_result.page_id,
                        "classification": {
                            "doc_type": page_result.classification.doc_type,
                            "confidence": page_result.classification.confidence,
                            "metadata": page_result.classification.metadata,
                        },
                        "image_uri": page_result.image_uri,
                        "text_uri": page_result.text_uri,
                        "raw_text_uri": page_result.raw_text_uri,
                    }
                    successful_pages.append(page_data)

            if len(successful_pages) == 0:
                logger.debug(
                    f"No successful page classifications to cache for document {document.id}"
                )
                return

            # Prepare item structure with JSON-serialized page classifications
            item = {
                "PK": cache_key,
                "SK": "none",
                "cached_at": str(int(time.time())),
                "document_id": document.id,
                "workflow_execution_arn": document.workflow_execution_arn,
                "page_classifications": json.dumps(successful_pages),
                "ExpiresAfter": int(
                    (datetime.now(timezone.utc) + timedelta(days=1)).timestamp()
                ),
            }

            # Store in DynamoDB using Table resource with JSON serialization
            self.cache_table.put_item(Item=item)

            logger.info(
                f"Cached {len(successful_pages)} successful page classifications for document {document.id} (PK: {cache_key})"
            )

        except Exception as e:
            logger.warning(
                f"Failed to cache page classifications for document {document.id}: {e}"
            )

    def classify_document(self, document: Document) -> Document:
        """
        Classify a document's pages and update the Document object with sections.
        Uses the configured backend (Bedrock or SageMaker).

        Dispatch reads ``strategy`` first, then ``granularity``:
        - ``strategy: split_then_classify`` — boundaries first with no class
          vocabulary in the prompt, then one labeling call per segment.
          Honours ``granularity`` inside the splitting call, so the two
          settings compose rather than nest.
        - ``granularity: page`` (the default) — one call per page, with sequence
          segmentation similar to BIO (Begin-Inside-Outside) tagging. Each page
          receives a document type and a boundary indicator, ``"start"`` for the
          first page of a document instance or ``"continue"`` for a later one,
          which is what segments a packet holding several documents of the same
          type.
        - ``granularity: packet`` — one call per packet (or per window), which
          returns the segments directly rather than having them pieced together
          from per-page verdicts.

        Single-class configurations short-circuit the class decision (no backend
        call) but still honor ``sectionSplitting``: ``disabled`` yields one
        all-pages section and ``page`` yields one section per page.
        ``llm_determined`` runs the normal backend so boundary detection really
        happens — it is the default, and silently degrading it would collapse
        every multi-document packet by construction, which is the #686 bug
        itself. The zero-inference short-circuit therefore applies only when no
        boundary decision is needed: ``disabled``, ``page``, or a single-page
        document. See ``_can_skip_backend_for_single_class`` and
        ``_create_single_class_sections``.

        A document whose *name* matches a class's
        ``x-aws-idp-document-name-regex`` follows the same three-way rule
        (GitHub issue #705): ``disabled`` / ``page`` / a single-page document need
        no model call, while multi-page ``llm_determined`` runs classification for
        the per-page boundary signal with the class pinned to the regex-matched
        one. Knowing *what* a packet contains says nothing about *where* each
        record starts, so the name match cannot substitute for boundary
        detection. See ``_can_skip_backend_for_regex_match``.

        Args:
            document: Document object to classify and update

        Returns:
            Document: Updated Document object with classifications and sections
        """
        if not document.pages:
            logger.warning("Document has no pages to classify")
            return self._update_document_status(
                document,
                success=False,
                error_message="Document has no pages to classify",
            )

        # Check for a document-name regex match. The document's NAME asserts its
        # class, so no inference is needed for the class decision — but section
        # boundaries are a separate question, and skipping them along with the
        # class hard-coded ONE all-pages section regardless of sectionSplitting
        # (GitHub issue #705, the #686 defect reached by a different trigger).
        forced_class: Optional[str] = None
        regex_matched_class = self._check_document_name_regex(document)
        if regex_matched_class:
            if self._can_skip_backend_for_regex_match(document, regex_matched_class):
                logger.info(
                    f"Classifying all pages as '{regex_matched_class}' based on "
                    f"document name regex match, and sectionSplitting needs no "
                    f"boundary detection. Skipping LLM classification."
                )
                document = self._create_single_class_sections(
                    document, class_name=regex_matched_class
                )
                document = self._update_document_status(document)
                return document

            # Multi-page `llm_determined`: the class stays the regex-matched one,
            # but the per-page document_boundary signal it needs only exists if
            # the model runs. Fall through to the normal path with the class
            # pinned, so the boundaries are real and the regex stays
            # authoritative over the class (which is what the feature promises).
            forced_class = regex_matched_class

        # If there's only one document class defined, the class decision is
        # predetermined — but only skip the backend when the configured
        # sectionSplitting strategy genuinely needs no model output.
        if self._can_skip_backend_for_single_class(document):
            logger.info(
                f"Only one document class '{self.single_class_name}' is defined "
                f"and sectionSplitting needs no boundary detection. Classifying "
                f"all pages as this class without calling backend."
            )
            document = self._create_single_class_sections(document)
            document = self._update_document_status(document)
            return document

        if self.page_order == PAGE_ORDER_PRINTED and len(document.pages) > 1:
            return self._classify_in_printed_page_order(
                document, forced_class=forced_class
            )
        return self._dispatch_classification(document, forced_class=forced_class)

    def _dispatch_classification(
        self, document: Document, forced_class: Optional[str] = None
    ) -> Document:
        """Run the configured strategy over ``document``'s pages in page-ID order.

        The part of :meth:`classify_document` that calls the model, split out so
        :meth:`_classify_in_printed_page_order` can run it over a re-keyed view of
        the document without either path knowing about the other.
        """
        # Check for limited page classification
        # "ALL" means use all pages, otherwise parse as int
        max_pages_str = str(self.max_pages_for_classification).upper()
        use_limited_pages = False
        max_pages_int = 0

        if max_pages_str != "ALL":
            try:
                max_pages_int = int(self.max_pages_for_classification)
                if max_pages_int > 0:
                    use_limited_pages = True
            except (ValueError, TypeError):
                pass  # Invalid value, treat as ALL

        if use_limited_pages:
            logger.info(f"Using limited page classification: {max_pages_int} pages")

            # Create limited document for classification
            limited_document = self._limit_pages_for_classification(document)

            if limited_document.id != document.id:  # Pages were actually limited
                # Classify the limited document. A page limit is only in force
                # under sectionSplitting "disabled" (see __init__), so collapsing
                # the result into one all-pages section is what that setting asks.
                if self.strategy == self.STRATEGY_SPLIT_THEN_CLASSIFY:
                    # A blocked page or segment is NOT soft-failed on the sample:
                    # _apply_limited_classification_to_all_pages extrapolates the
                    # sample's class to every page, so a blocked sample (one page,
                    # under a limit of 1) would complete the whole document
                    # 'unclassified' with no error and an issue naming only the
                    # sample's pages. The block goes to document.errors instead.
                    classified_limited = self.split_then_classify_document(
                        limited_document,
                        forced_class=forced_class,
                        content_filter_fails_document=True,
                    )
                elif self.granularity == self.GRANULARITY_PACKET:
                    logger.info(
                        f"Classifying limited document with "
                        f"{len(limited_document.pages)} pages using packet "
                        f"granularity"
                    )
                    classified_limited = self.packet_classify_document(
                        limited_document, forced_class=forced_class
                    )
                else:
                    classified_limited = self._classify_pages_multimodal(
                        limited_document,
                        forced_class=forced_class,
                        content_filter_fails_document=True,
                    )

                # Apply results to all pages in original document
                document = self._apply_limited_classification_to_all_pages(
                    document, classified_limited
                )
                return document

        # Dispatch on strategy first, then on granularity. Split-then-classify
        # honours granularity inside the splitting call, so the two settings
        # compose rather than nest.
        if self.strategy == self.STRATEGY_SPLIT_THEN_CLASSIFY:
            return self.split_then_classify_document(
                document, forced_class=forced_class
            )

        if self.granularity == self.GRANULARITY_PACKET:
            return self.packet_classify_document(document, forced_class=forced_class)

        return self._classify_pages_multimodal(document, forced_class=forced_class)

    # ── Printed page order (classification.document_shape.pageOrder) ─────────

    def _read_page_texts_for_order(
        self, document: Document
    ) -> Dict[str, Optional[str]]:
        """Each page's OCR text, as the page-number reader needs it.

        The text OCR already wrote (``parsed_text_uri``); no model is called. A
        page with no text URI, or whose text cannot be read, maps to ``None``,
        which the reader reports as a page with no text. A transient read error is
        raised instead, so the step is retried rather than classified in a
        different order from the one a retry would choose.
        """

        def read(page: Any) -> Optional[str]:
            if not page.parsed_text_uri:
                return None
            try:
                return s3.get_text_content(page.parsed_text_uri)
            except Exception as e:
                reraise_if_transient(e, f"reading page {page.page_id} text")
                logger.warning(
                    "Page %s text could not be read for printed-page ordering: %s",
                    page.page_id,
                    e,
                )
                return None

        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            futures = {
                page_id: executor.submit(read, page)
                for page_id, page in document.pages.items()
            }
            return {page_id: future.result() for page_id, future in futures.items()}

    def _classify_in_printed_page_order(
        self, document: Document, forced_class: Optional[str] = None
    ) -> Document:
        """Classify ``document`` with its pages in printed-page-number order.

        The page numbers are read from the OCR text by
        :func:`~idp_common.classification.page_order.plan_printed_page_order`.
        When they cannot be trusted for the whole document, the pages are
        classified in scan order exactly as with ``pageOrder: scan``, and a
        warning issue on the first section says why.

        When they can, and the printed order differs from the scan order, the
        pages are classified through a **view** of the document whose page *i* is
        the *i*-th printed page, with page ID ``str(i)``. Every path below
        :meth:`classify_document` orders pages by integer page ID and the packet
        path reads a model's ordinals as page IDs, so a view keyed this way is the
        one input they all handle unchanged. The result is then mapped back onto
        ``document``: pages keep their own IDs, every section's ``page_ids`` name
        the original pages (ascending, as any other section's are), and the page
        references in classification's processing issues, errors and failure
        metadata are rewritten to the original IDs. Sections are ordered and
        numbered by their first original page, as in scan order. So everything
        downstream —
        extraction, assessment, the page viewer, evaluation — sees the same page
        IDs it would have seen without the setting; what changed is which pages
        were grouped into which section.

        ``document.metadata["page_order"]`` records the outcome either way.
        """
        scan_ids = sorted(document.pages, key=_numeric_id)
        plan = plan_printed_page_order(
            scan_ids, self._read_page_texts_for_order(document)
        )

        if plan.order is None:
            logger.warning(
                "pageOrder is %s but the pages of document %s keep their scan "
                "order: %s",
                PAGE_ORDER_PRINTED,
                document.id,
                plan.reason,
            )
            result = self._dispatch_classification(document, forced_class=forced_class)
            self._record_page_order_not_applied(result, plan)
            result.metadata = result.metadata or {}
            result.metadata["page_order"] = {
                "setting": PAGE_ORDER_PRINTED,
                "applied": False,
                "reason_code": plan.reason_code,
                "reason": plan.reason,
            }
            return result

        if plan.order == scan_ids:
            logger.info(
                "Printed page numbers of document %s already run in scan order",
                document.id,
            )
            result = self._dispatch_classification(document, forced_class=forced_class)
            result.metadata = result.metadata or {}
            result.metadata["page_order"] = {
                "setting": PAGE_ORDER_PRINTED,
                "applied": True,
                "reordered": False,
            }
            return result

        logger.info(
            "Classifying document %s in printed page order; scan page IDs in "
            "printed order: %s",
            document.id,
            ", ".join(plan.order),
        )
        # Issues already on the document's sections name original pages; only
        # those classification writes during this run name the view's.
        carried = {
            id(issue)
            for section in document.sections or []
            for issue in section.processing_issues or []
        }
        view = self._printed_order_view(document, plan.order)
        errors_before = len(view.errors)
        result: Optional[Document] = None
        try:
            result = self._dispatch_classification(view, forced_class=forced_class)
        finally:
            # Mapped back on failure too, so the errors and failure metadata the
            # handler reads before re-raising name the original pages.
            self._merge_printed_order_view(
                document,
                result or view,
                plan.order,
                errors_before,
                carried,
                renumber=result is not None,
            )
        document.metadata["page_order"] = {
            "setting": PAGE_ORDER_PRINTED,
            "applied": True,
            "reordered": True,
            "printed_order": list(plan.order),
        }
        return document

    @staticmethod
    def _printed_order_view(document: Document, order: List[str]) -> Document:
        """A shallow copy of ``document`` whose page ``str(i)`` is ``order[i-1]``.

        Pages are copied (so the copy can carry its own ``page_id``) but share
        their URIs with the originals; anything classification writes onto a page
        is copied back by :meth:`_merge_printed_order_view`. Existing sections are
        carried in under the view's IDs, so a path that leaves them untouched
        hands them back unchanged.
        """
        to_view = {pid: str(i) for i, pid in enumerate(order, start=1)}
        view = copy.copy(document)
        view.pages = {}
        for original_id in order:
            page = copy.copy(document.pages[original_id])
            page.page_id = to_view[original_id]
            view.pages[page.page_id] = page
        view.sections = []
        for section in document.sections or []:
            carried = copy.copy(section)
            carried.page_ids = [to_view.get(str(p), str(p)) for p in section.page_ids]
            view.sections.append(carried)
        view.errors = list(document.errors)
        view.metadata = dict(document.metadata or {})
        return view

    def _merge_printed_order_view(
        self,
        document: Document,
        view: Document,
        order: List[str],
        errors_before: int,
        carried: Set[int],
        renumber: bool = True,
    ) -> None:
        """Copy a classified view's results back onto ``document``, by original ID.

        ``carried`` holds the ``id()`` of every processing issue the document had
        before classification ran; those already name original pages and are left
        alone. With ``renumber`` (a completed run), sections are put in order of
        their first original page and numbered from 1, as a scan-order run numbers
        them: evaluation pairs sections by ``section_id``, so a document whose
        grouping is unchanged must get the same IDs either way. A run that raised
        leaves the sections as they were.
        """
        to_original = {str(i): pid for i, pid in enumerate(order, start=1)}

        for view_id, view_page in view.pages.items():
            original_id = to_original.get(view_id)
            if original_id is None or original_id not in document.pages:
                continue
            state = dict(vars(view_page))
            state["page_id"] = original_id
            vars(document.pages[original_id]).update(state)

        for section in view.sections or []:
            section.page_ids = sorted(
                (to_original.get(str(p), str(p)) for p in section.page_ids),
                key=_numeric_id,
            )
            for issue in section.processing_issues or []:
                if id(issue) not in carried:
                    self._translate_issue_pages(issue, to_original)
        sections = list(view.sections or [])
        if renumber:
            sections.sort(
                key=lambda sec: min(
                    (_numeric_id(p) for p in sec.page_ids), default=float("inf")
                )
            )
            for number, section in enumerate(sections, start=1):
                old_id, new_id = section.section_id, str(number)
                section.section_id = new_id
                for issue in section.processing_issues or []:
                    if id(issue) not in carried and issue.section_id == old_id:
                        issue.section_id = new_id
        document.sections = sections

        document.errors = list(view.errors[:errors_before]) + [
            self._translate_page_refs(error, to_original)
            for error in view.errors[errors_before:]
        ]

        metadata = dict(view.metadata or {})
        failed = metadata.get("failed_page_exceptions")
        if isinstance(failed, dict):
            metadata["failed_page_exceptions"] = {
                to_original.get(str(k), k): v for k, v in failed.items()
            }
        document.metadata = metadata

        for f in dataclasses.fields(Document):
            if f.name not in ("pages", "sections", "errors", "metadata"):
                setattr(document, f.name, getattr(view, f.name))

        # Offsets are relative to the document's pages, so they are recomputed on
        # the original IDs rather than carried over from the view.
        self._calculate_and_store_page_indices(document)

    #: A page range and a single page, as classification's own messages write them.
    _PAGE_REFS = (r"\bpages (?P<lo>\d+)-(?P<hi>\d+)\b", r"\bpage (?P<one>\d+)(?!\d)")

    @classmethod
    def _translate_page_refs(
        cls,
        text: str,
        to_original: Dict[str, str],
        listed: Optional[Tuple[str, str]] = None,
    ) -> str:
        """Rewrite the view's page IDs in ``text`` to the original ones, in one pass.

        Translates ``page N`` and ``pages N-M`` (a range of view IDs becomes the
        list of original IDs it covers), plus, when ``listed`` is given as
        ``(view_list, original_list)``, the exact comma-separated page list an
        issue recorder embedded after ``(`` or ``pages ``. One pass, so a
        rewritten reference is never rewritten again.
        """
        if not isinstance(text, str) or not text:
            return text
        alternatives = list(cls._PAGE_REFS)
        if listed:
            alternatives.append(
                r"(?:(?<=\()|(?<=pages ))(?P<list>"
                + re.escape(listed[0])
                + r")(?![\d,\-])"
            )
        pattern = re.compile("|".join(alternatives))

        def substitute(match: "re.Match[str]") -> str:
            if match.group("lo") is not None:
                lo, hi = int(match.group("lo")), int(match.group("hi"))
                covered = [str(i) for i in range(lo, hi + 1)]
                if lo > hi or not all(p in to_original for p in covered):
                    return match.group(0)
                ids = sorted((to_original[p] for p in covered), key=_numeric_id)
                return "pages " + ", ".join(ids)
            if match.group("one") is not None:
                one = match.group("one")
                return "page " + to_original.get(one, one)
            assert listed is not None
            return listed[1]

        return pattern.sub(substitute, text)

    @classmethod
    def _translate_issue_pages(
        cls, issue: ProcessingIssue, to_original: Dict[str, str]
    ) -> None:
        """Rewrite an issue written during the view's run to the original page IDs."""
        details = dict(issue.details or {})
        listed: Optional[Tuple[str, str]] = None
        view_ids = details.get("page_ids")
        if isinstance(view_ids, list) and view_ids:
            original_ids = sorted(
                (to_original.get(str(p), str(p)) for p in view_ids), key=_numeric_id
            )
            listed = (", ".join(str(p) for p in view_ids), ", ".join(original_ids))
            details["page_ids"] = original_ids
            issue.details = details
        issue.message = cls._translate_page_refs(issue.message, to_original, listed)
        issue.root_cause = cls._translate_page_refs(
            issue.root_cause, to_original, listed
        )

    def _record_page_order_not_applied(
        self, document: Document, plan: PageOrderPlan
    ) -> None:
        """Say, on the first section, why the printed page numbers were not used.

        On a section because ``ProcessingIssues`` is a Section field (see
        :meth:`_record_unclassified_page_issues`); on the first one because the
        reason concerns the whole document's page order rather than any section.
        The pages it names are in ``details["problem_page_ids"]`` rather than
        ``page_ids``, because they need not be in this section.
        """
        if not document.sections:
            return
        section = document.sections[0]
        issue = ProcessingIssue(
            stage="classification",
            severity="warning",
            code="classification_page_order_not_applied",
            message=(
                "Pages were classified in scan order, not in the order of their "
                f"printed page numbers, because {plan.reason}. Sections were "
                "formed from the scan order, as they are with pageOrder 'scan'."
            ),
            root_cause=(
                f"classification.document_shape.pageOrder is {PAGE_ORDER_PRINTED}; "
                f"reason: {plan.reason_code}"
            ),
            section_id=section.section_id,
            details={
                "reason_code": plan.reason_code,
                "problem_page_ids": list(plan.problem_page_ids),
            },
        )
        section.processing_issues = [
            pi
            for pi in (section.processing_issues or [])
            if not (
                getattr(pi, "stage", None) == "classification"
                and getattr(pi, "code", None) == PAGE_ORDER_ISSUE_CODE
            )
        ] + [issue]

    def classify_pages(self, pages: Dict[str, Dict[str, Any]]) -> ClassificationResult:
        """
        Classify multiple pages concurrently.

        Args:
            pages: Dictionary of pages with their data

        Returns:
            ClassificationResult: Result with classified pages grouped into sections
        """
        all_results = []
        futures = []
        metering = {}

        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            for page_num, page_data in pages.items():
                future = executor.submit(
                    self.classify_page,
                    page_id=page_num,
                    text_uri=page_data.get("parsedTextUri"),
                    image_uri=page_data.get("imageUri"),
                    raw_text_uri=page_data.get("rawTextUri"),
                )
                futures.append(future)

            for future in as_completed(futures):
                try:
                    page_result = future.result()
                    page_metering = page_result.classification.metadata.get(
                        "metering", {}
                    )
                    all_results.append(page_result)

                    # Merge metering data
                    metering = utils.merge_metering_data(metering, page_metering)
                except Exception as e:
                    logger.error(f"Error in concurrent classification: {str(e)}")
                    raise

        # Group pages into sections
        sections = self._group_consecutive_pages(all_results)

        # Create and return classification result
        return ClassificationResult(metadata={"metering": metering}, sections=sections)

    def _apply_section_splitting_strategy(
        self, document: Document, page_results: List[PageClassification]
    ) -> Document:
        """
        Apply configured section splitting value.

        Args:
            document: Document with classified pages
            page_results: List of page classification results

        Returns:
            Document with sections created according to splitting strategy
        """
        segments = self._fold_page_verdicts_to_segments(page_results)
        return self._sections_from_segments(
            document, segments, page_results=page_results
        )

    def _fold_page_verdicts_to_segments(
        self, page_results: List[PageClassification]
    ) -> List[Segment]:
        """Fold per-page class + ``document_boundary`` verdicts into segments.

        This is the BIO-style (Begin-Inside-Outside) fold that page-level
        classification has always performed: walk the pages in order and start a
        new segment whenever the class changes **or** the page reports itself as
        a ``start``. It is now a step in its own right rather than being welded
        to section building, because the result — a list of
        :class:`~idp_common.classification.models.Segment` — is the same thing a
        packet-level call returns directly. One fold, one section builder, both
        granularities.
        """
        sorted_results = self._sort_page_results(page_results)
        if not sorted_results:
            return []

        self._log_boundary_signals(sorted_results)

        segments: List[Segment] = []
        current_type = sorted_results[0].classification.doc_type
        current_pages = [sorted_results[0]]

        def close_group() -> None:
            segments.append(
                Segment(
                    page_ids=[p.page_id for p in current_pages],
                    doc_class=current_type,
                    confidence=aggregate_page_confidence(
                        [p.classification.confidence for p in current_pages]
                    ),
                )
            )

        for result in sorted_results[1:]:
            # str() rather than a bare .lower(): the value comes from model
            # output, and a model that answered with a number or a list used to
            # raise AttributeError here.
            boundary = str(
                result.classification.metadata.get("document_boundary", "continue")
            ).lower()

            if result.classification.doc_type == current_type and boundary != "start":
                current_pages.append(result)
            else:
                close_group()
                current_type = result.classification.doc_type
                current_pages = [result]

        close_group()
        return segments

    def _log_boundary_signals(self, sorted_results: List[PageClassification]) -> None:
        """Emit the per-page boundary signals as one line.

        The per-page ``document_boundary`` signal drives every merge decision in
        the fold, and for a long time it was persisted nowhere: the DynamoDB page
        record and the S3 ``document.json`` page dict both carried ``Class``
        only. Emitting the whole map as one line is what lets "why did these two
        documents end up in one section?" be answered without correlating N
        interleaved per-page classification logs from the thread pool.

        An absent key is reported distinctly from a literal ``continue``, because
        the two have very different diagnoses: the model omitting the field (the
        fold defaults to ``continue``) merges pages by accident, whereas an
        explicit ``continue`` is the model's judgement. That distinction is the
        one that was expensive to recover in #565.
        """
        boundary_map = {
            r.page_id: (
                str(r.classification.metadata["document_boundary"]).lower()
                if "document_boundary" in r.classification.metadata
                else "(absent)"
            )
            for r in sorted_results
        }
        # Capped: a 500-page packet would otherwise put every page's signal in one
        # log record. The pages that matter for diagnosing a merge are the ones
        # that said "start" plus the ones where the field was absent, so those are
        # always named; the rest are counted. The full per-page value is persisted
        # on the page record anyway (Page.document_boundary).
        notable = {
            page_id: signal
            for page_id, signal in boundary_map.items()
            if signal != "continue"
        }
        if len(boundary_map) <= 50:
            logger.info(f"Page document_boundary signals: {boundary_map}")
        else:
            logger.info(
                "Page document_boundary signals over %d pages: %d 'continue', "
                "notable (start/absent): %s",
                len(boundary_map),
                len(boundary_map) - len(notable),
                dict(list(notable.items())[:50]),
            )

    def _sections_from_segments(
        self,
        document: Document,
        segments: List[Segment],
        page_results: Optional[List[PageClassification]] = None,
    ) -> Document:
        """Build ``document.sections`` from segments, honouring ``sectionSplitting``.

        **The single section builder.** Both granularities route through it, so
        the three ``sectionSplitting`` strategies have one implementation each
        instead of one per granularity. The duplicate set is what let the two
        paths drift apart — most visibly on ``disabled``, where the page path
        voted across pages while the packet path took the first segment's class
        and assigned it to a section spanning segments the model had labelled
        differently.

        Every strategy also writes each page's class and confidence to agree
        with the section that page ended up in, so a page's own record never
        contradicts its section.

        Args:
            document: Document to attach sections to.
            segments: Segments to build from, in page order.
            page_results: The per-page results the segments were folded from,
                when there are any. Passed explicitly rather than read back off
                ``document.pages`` because only ONE of the two granularities has
                a per-page signal at all, and the difference is load-bearing:
                page-level classification scores every page separately, so
                ``sectionSplitting: page`` must report each page's own score
                rather than its segment's (which is the minimum across the
                segment and would make every page look as uncertain as the
                worst one). A packet-level call has no per-page signal to pass,
                and then the segment's score is the best available.
        """
        strategy = self._document_shape().sectionSplitting.lower()

        if not segments:
            logger.warning(
                "No segments to build sections from; leaving document.sections as-is"
            )
            return document

        verdicts = {
            r.page_id: (r.classification.doc_type, r.classification.confidence)
            for r in (page_results or [])
        }

        if strategy == "disabled":
            return self._single_section_from_segments(document, segments, verdicts)
        if strategy == "page":
            return self._per_page_sections_from_segments(document, segments, verdicts)
        return self._section_per_segment(document, segments, verdicts)

    def _single_section_from_segments(
        self,
        document: Document,
        segments: List[Segment],
        verdicts: Dict[str, tuple[str, Optional[float]]],
    ) -> Document:
        """One section over every page (``sectionSplitting: disabled``).

        The class is chosen by **page-weighted vote** across the segments,
        counting only classes that are in the configured vocabulary, with ties
        broken by earliest page. For page-level classification that is
        identical to the per-page vote this replaced (a folded segment is
        homogeneous in class, so one vote per page and one vote per page of each
        segment are the same count).

        For packet-level classification it is a change, and a deliberate one:
        that path used to take ``segments[0]``'s class, which is an arbitrary
        choice when the model reported several — the first segment may be a
        single cover page and the rest of the packet something else. The vote
        is the same rule the page path already used.

        A page that did **not** predict the winning class ends up labelled with
        a class it did not choose, so its confidence — which was about a
        different class — becomes ``None`` rather than being carried over or
        rewritten to 1.0.
        """
        from collections import Counter

        # Each page's own verdict, so the "did this page vote for the winner?"
        # test below is about what the page actually said. A page with no
        # verdict of its own falls back to its segment's: it did not predict
        # something *else*, so there is nothing for the winning class to
        # contradict. That covers both a packet-level call (no per-page signal
        # exists) and the zero-inference paths, where a single-class
        # configuration or a document-name-regex match asserts the class
        # directly — treating "silent" as "disagreed" would discard the
        # confidence those paths assert.
        segment_by_page = {
            page_id: segment
            for page_id, segment in self._pages_in_segment_order(segments)
        }
        predicted_by_page: Dict[str, Optional[str]] = {}
        confidence_by_page: Dict[str, Optional[float]] = {}
        for page_id in document.pages:
            if page_id in verdicts:
                predicted_by_page[page_id], confidence_by_page[page_id] = verdicts[
                    page_id
                ]
            elif page_id in segment_by_page:
                predicted_by_page[page_id] = segment_by_page[page_id].doc_class
                confidence_by_page[page_id] = segment_by_page[page_id].confidence
            else:
                predicted_by_page[page_id] = None
                confidence_by_page[page_id] = None

        votes: Counter[str] = Counter()
        for segment in segments:
            if segment.doc_class in self.valid_doc_types:
                votes[segment.doc_class] += len(segment.page_ids)

        if votes:
            top_count = max(votes.values())
            tied = [cls for cls, count in votes.items() if count == top_count]
            if len(tied) > 1:
                # Tie-breaker: the class of the earliest segment among the tied.
                winner = next(
                    (s.doc_class for s in segments if s.doc_class in tied), tied[0]
                )
                logger.info(
                    f"Classification tie detected ({sorted(tied)}), using earliest "
                    f"segment's class: '{winner}'"
                )
            else:
                winner = tied[0]
            logger.info(
                f"Classification voting results: {dict(votes)} -> selected '{winner}'"
            )
        else:
            winner = segments[0].doc_class
            logger.warning(
                f"No segment carries a configured class; using the first "
                f"segment's class: '{winner}'"
            )

        for page_id in document.pages:
            document.pages[page_id].classification = winner
            document.pages[page_id].confidence = (
                confidence_by_page.get(page_id)
                if predicted_by_page.get(page_id) == winner
                else None
            )

        document.sections = [
            Section(
                section_id="1",
                classification=winner,
                confidence=aggregate_page_confidence(
                    [document.pages[page_id].confidence for page_id in document.pages]
                ),
                page_ids=list(document.pages.keys()),
            )
        ]
        logger.info(
            f"Created single section with {len(document.pages)} pages, "
            f"class='{winner}' (sectionSplitting=disabled)"
        )
        return document

    def _per_page_sections_from_segments(
        self,
        document: Document,
        segments: List[Segment],
        verdicts: Dict[str, tuple[str, Optional[float]]],
    ) -> Document:
        """One section per page (``sectionSplitting: page``).

        Each page keeps its **own** score where one exists: page-level
        classification scores pages separately, and a segment's score is the
        minimum across its pages, so using the segment's here would report every
        page of a segment as being as uncertain as its worst page — in the one
        strategy whose whole purpose is per-page granularity. A packet-level
        call supplies no per-page verdicts, and then the segment's score is the
        best available and every page of a segment shares it.

        Iterates the pages the segments actually cover, in order, rather than
        every page of the document. A page no segment covers has no classified
        result to put in a section — the packet path used to give it one anyway,
        carrying whatever its ``classification`` field happened to hold, which
        for an uncovered page is nothing.
        """
        document.sections = []

        for idx, (page_id, segment) in enumerate(
            self._pages_in_segment_order(segments), start=1
        ):
            confidence = (
                verdicts[page_id][1] if page_id in verdicts else segment.confidence
            )
            if page_id in document.pages:
                document.pages[page_id].classification = segment.doc_class
                document.pages[page_id].confidence = confidence
                self._apply_segment_candidates(document, page_id, segment)

            document.sections.append(
                Section(
                    section_id=str(idx),
                    classification=segment.doc_class,
                    confidence=confidence,
                    page_ids=[page_id],
                )
            )

        logger.info(
            f"Created {len(document.sections)} sections (one per page) with "
            f"sectionSplitting=page"
        )
        return document

    def _section_per_segment(
        self,
        document: Document,
        segments: List[Segment],
        verdicts: Dict[str, tuple[str, Optional[float]]],
    ) -> Document:
        """One section per segment (``sectionSplitting: llm_determined``, the default).

        The section's score is the segment's. A page keeps its own score when it
        has one, so a reviewer looking at a merged section can still see which
        page in it the classifier was least sure about.
        """
        document.sections = []

        for idx, segment in enumerate(segments, start=1):
            page_ids = [pid for pid in segment.page_ids if pid in document.pages]
            if not page_ids:
                logger.warning(
                    f"Segment {idx} ({segment.start_page}-{segment.end_page}) "
                    f"covers no page of this document; skipping"
                )
                continue

            for page_id in page_ids:
                document.pages[page_id].classification = segment.doc_class
                document.pages[page_id].confidence = (
                    verdicts[page_id][1] if page_id in verdicts else segment.confidence
                )
                self._apply_segment_candidates(document, page_id, segment)

            document.sections.append(
                Section(
                    section_id=str(len(document.sections) + 1),
                    classification=segment.doc_class,
                    confidence=segment.confidence,
                    page_ids=page_ids,
                )
            )

        logger.info(
            f"Created {len(document.sections)} sections from "
            f"{len(segments)} segments (sectionSplitting=llm_determined)"
        )
        return document

    @staticmethod
    def _apply_segment_candidates(
        document: Document, page_id: str, segment: Segment
    ) -> None:
        """Persist a segment's ranked candidates onto one of its pages.

        ``Page.classification_candidates`` is a declared field, so unlike the
        metadata dict it survives the Step Functions hop and reaches DynamoDB
        (GitHub #565 is that distinction). A page that already carries its own
        candidates keeps them: on the page-level path they are the page's own,
        which is finer than the segment's.
        """
        if not segment.candidates:
            return
        page = document.pages.get(page_id)
        if page is None or getattr(page, "classification_candidates", None):
            return
        page.classification_candidates = segment.candidates

    @staticmethod
    def _pages_in_segment_order(
        segments: List[Segment],
    ) -> List[tuple[str, Segment]]:
        """Every page the segments cover, in segment then page order, deduplicated.

        Deduplication matters for windowed packet classification, where adjacent
        windows deliberately overlap: the same page can appear in two windows'
        segments, and a page must still produce exactly one section.
        """
        seen: Set[str] = set()
        ordered: List[tuple[str, Segment]] = []
        for segment in segments:
            for page_id in segment.page_ids:
                if page_id in seen:
                    continue
                seen.add(page_id)
                ordered.append((page_id, segment))
        return ordered

    def _needs_splitting(self, document: Document) -> bool:
        """True when the configured ``sectionSplitting`` needs a model signal.

        Shared by both short-circuits — the single-class one (GitHub issue #686)
        and the document-name-regex one (GitHub issue #705). Both predetermine
        the *class*, and neither predetermines the section *boundaries*:

        - ``disabled`` — one section over all pages. Nothing to detect.
        - ``page`` — one section per page. Nothing to detect.
        - **single-page document, any strategy** — one page cannot be split, so
          the result is identical either way and inference would be pure waste.

        ``llm_determined`` on a multi-page document does need the model: that is
        where boundaries come from. It is also the config *default*, so treating
        it as "nothing to detect" is what collapses every multi-document packet
        into one section by construction — the bug both issues report.
        """
        strategy = self._document_shape().sectionSplitting.lower()
        if strategy in ("disabled", "page"):
            return False

        # One page cannot be split, whatever the strategy says.
        return len(document.pages) > 1

    def _can_skip_backend_for_regex_match(
        self, document: Document, class_name: str
    ) -> bool:
        """True when a document-name-regex match needs no backend call at all.

        ``x-aws-idp-document-name-regex`` derives the *class* from the document's
        name, so no inference is needed to make that decision. Section
        boundaries, however, are a separate question — and this path used to skip
        them along with the class, hard-coding ONE section spanning every page
        regardless of ``sectionSplitting`` (GitHub issue #705). A packet holding
        several separate documents of the matched class therefore collapsed into
        a single section and extraction returned only the first record;
        ``sectionSplitting: page`` was silently ignored.

        The same three-way rule as the single-class short-circuit applies (see
        ``_needs_splitting``). Note that "the class came from the
        filename" does not make boundary detection unnecessary: knowing *what* a
        packet contains says nothing about *where* one record ends and the next
        begins. So for a multi-page ``llm_determined`` document this returns
        False and classification runs — with the class pinned to the
        regex-matched one (``forced_class``), so the model's contribution is the
        per-page ``document_boundary`` signal and the regex stays authoritative
        over the class, exactly as the feature documents.

        BEHAVIOUR AND COST CHANGE, deliberate: ``llm_determined`` is the
        *default*, so a regex-matched **multi-page** document now incurs
        classification inference where it previously incurred none — the
        performance shortcut no longer skips the model for those. Single-page
        matches (the common "name the file and skip the LLM" case) keep the
        zero-inference path, and ``sectionSplitting: disabled`` is the explicit
        opt-out for multi-page files that are always one document.
        """
        if self._needs_splitting(document):
            logger.info(
                "Document name regex matched class '%s' but sectionSplitting='%s' "
                "needs boundary detection across %d pages: running classification "
                "for the per-page boundary signal with the class pinned to '%s'. "
                "Set sectionSplitting: disabled (or page) to skip inference "
                "entirely.",
                class_name,
                self._document_shape().sectionSplitting.lower(),
                len(document.pages),
                class_name,
            )
            return False
        return True

    def _can_skip_backend_for_single_class(self, document: Document) -> bool:
        """True when a single-class config needs no backend call at all.

        A single-class configuration makes the *class* decision predetermined, so
        classification used to skip the backend entirely. But section boundaries
        are a separate question, and skipping them along with the class is what
        made ``sectionSplitting`` a no-op for these configs (GitHub issue #686).

        The backend can only be skipped when the configured strategy genuinely
        needs no model output:

        - ``disabled`` — one section over all pages. Nothing to detect.
        - ``page`` — one section per page. Nothing to detect.
        - **any strategy on a single-page document** — there is no boundary
          decision to make on one page, so the result is identical either way and
          an inference call would be pure waste. This keeps the common
          "one section per document" single-class deployment at zero classification
          cost, which is what the original short-circuit was really protecting.

        ``llm_determined`` on a multi-page document is NOT skippable. It asks for
        boundary detection, boundaries come from the model, so the model must
        run. Silently returning one all-pages section instead is the bug.

        Note the cost consequence: ``llm_determined`` is the *default*, so a
        multi-page single-class deployment that never set ``sectionSplitting``
        now performs classification inference where it previously performed none.
        That is the correct trade — the previous behaviour merged every record in
        a multi-record packet into one section and extraction returned only the
        first — and ``sectionSplitting: disabled`` is the explicit opt-out for
        deployments that know one file is always one document.
        """
        if not self.has_single_class:
            return False

        if not self._needs_splitting(document):
            return True

        logger.info(
            "Single-class configuration '%s' with sectionSplitting='%s': running "
            "classification for boundary detection across %d pages. Set "
            "sectionSplitting: disabled to skip it when one file is always one "
            "document.",
            self.single_class_name,
            self._document_shape().sectionSplitting.lower(),
            len(document.pages),
        )
        return False

    def _create_single_class_sections(
        self, document: Document, class_name: Optional[str] = None
    ) -> Document:
        """
        Assign every page to one known class and split into sections according to
        the configured ``sectionSplitting`` strategy.

        This serves both zero-inference short-circuits, which differ only in how
        the class was determined:

        - the configuration defines exactly one document class (GitHub issue
          #686) — ``class_name`` omitted, ``self.single_class_name`` is used;
        - the document's name matched a class's
          ``x-aws-idp-document-name-regex`` (GitHub issue #705) — the matched
          class is passed in as ``class_name``.

        In both cases the *class decision* is predetermined, so no backend call
        is needed to make it. Boundary detection is a separate question, though,
        and used to be skipped along with it — every packet collapsed into one
        section spanning all pages regardless of ``sectionSplitting``. For a "one
        record type per packet" configuration that silently merged every record
        in the packet into a single section, and extraction then returned only
        the first one.

        Only reached when ``_can_skip_backend_for_single_class`` /
        ``_can_skip_backend_for_regex_match`` say the backend is genuinely
        unnecessary, so the strategies handled here are the ones that need no
        model output:

        - ``disabled`` — one section over all pages.
        - ``page`` — one section per page. This is the documented escape hatch
          for multi-record packets and now actually works.
        - any strategy on a **single-page** document, where there is no boundary
          decision to make.

        ``llm_determined`` on a multi-page document does not arrive here at all —
        it falls through to real classification, because boundaries come from the
        model and a knob that asks for boundary detection has to perform it.

        Args:
            document: Document whose pages should all be classified as
                ``class_name``
            class_name: The predetermined class. Defaults to the sole configured
                class; the document-name-regex path passes the matched class.

        Returns:
            Document with pages classified and sections created per strategy
        """
        class_name = class_name or self.single_class_name or "undefined"

        # Synthesize the page-result list the shared section builders expect, so
        # `disabled` and `page` reuse exactly the same code (and the same page
        # sorting) as the multi-class path instead of duplicating it here.
        empty_pages = self._short_circuit_empty_pages(document)
        page_results = [
            PageClassification(
                page_id=page_id,
                classification=DocumentClassification(
                    doc_type=class_name,
                    confidence=1.0,
                    metadata=dict(empty_pages.get(page_id, {})),
                ),
            )
            for page_id in document.pages
        ]

        # Routed through the shared fold + section builder like every other
        # path. The synthesized results carry no `document_boundary`, so the
        # fold produces exactly ONE segment spanning every page (same class, no
        # page claiming to be a start), and the three strategies then land where
        # this method used to send them by hand: `page` gives one section per
        # page, `disabled` gives one section, and `llm_determined` — which only
        # reaches here for a single-page document — gives one section over that
        # page. Nothing is special-cased on the strategy any more.
        document = self._apply_section_splitting_strategy(document, page_results)
        # A page with nothing to classify is reported here as it is when the
        # model runs (see _short_circuit_empty_pages); a no-op when none is.
        self._record_unclassified_page_issues(document, page_results)
        return document

    def _short_circuit_empty_pages(
        self, document: Document
    ) -> Dict[str, Dict[str, Any]]:
        """Find the pages a zero-inference short-circuit would have found empty.

        When the model runs, ``classify_page_bedrock`` gives a page whose text was
        read and is blank, with ``modality.images`` off, a no-content result, and
        ``_record_unclassified_page_issues`` reports it as
        ``classification_page_no_content``. The two short-circuits that reach
        ``_create_single_class_sections`` (a document-name regex match, or a
        single-class configuration, under a ``sectionSplitting`` that needs no
        boundary signal) read no page at all, so such a page was extracted with
        the rest of its section and nothing said it had no text.

        This reads each page's text only where the model path would report the
        page: the Bedrock backend, the combined strategy at page granularity, and
        images off. Elsewhere it returns nothing and reads nothing, so those
        short-circuits keep their zero-read cost. Under
        ``maxPagesForClassification`` only the sample of pages the model path would
        classify is read. A text read that fails, or a page
        with no text URI, is logged and not reported: on the model path that page
        fails the document, and a short-circuit that has never failed a document
        for it does not start here.

        Returns:
            page id -> the metadata the model path's no-content result carries,
            with the class the page would have had (``unclassified``) under
            ``CLASS_BEFORE_PIN_KEY`` so the issue says the page was given the
            asserted class.
        """
        if (
            self.backend != "bedrock"
            or self.strategy != self.STRATEGY_COMBINED
            or self.granularity != self.GRANULARITY_PAGE
        ):
            return {}
        _, send_images = self._resolve_modality()
        if send_images:
            return {}

        # Under ``maxPagesForClassification`` the model path classifies only the
        # sample and extrapolates, so only the sample is read and reported; a
        # page read to choose it is not read again.
        read: Dict[str, bool] = {}
        pages = list(self._limit_pages_for_classification(document, read).pages.items())
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            blank = list(
                executor.map(
                    lambda item: (
                        read[item[0]]
                        if item[0] in read
                        else self._page_text_is_blank(item[0], item[1].parsed_text_uri)
                    ),
                    pages,
                )
            )
        return {
            page_id: {
                "error": NO_CONTENT_IMAGES_OFF_MESSAGE,
                "unclassified_reason": UNCLASSIFIED_NO_CONTENT,
                "page_empty": True,
                CLASS_BEFORE_PIN_KEY: UNCLASSIFIED_CLASS,
            }
            for (page_id, _), empty in zip(pages, blank)
            if empty
        }

    def _sort_page_results(
        self, results: List[PageClassification]
    ) -> List[PageClassification]:
        """
        Sort page results by page ID, trying numeric sort first, falling back to string sort.

        Args:
            results: List of page classification results

        Returns:
            Sorted list of page classification results
        """
        try:
            return sorted(results, key=lambda x: int(x.page_id))
        except (ValueError, TypeError):
            logger.warning("Unable to sort page IDs as integers, using string sort")
            return sorted(results, key=lambda x: x.page_id)

    def _create_section(
        self,
        section_id: str,
        doc_type: str,
        pages: List[Any],
        confidence: Optional[float] = None,
    ) -> Union[DocumentSection, Section]:
        """
        Create a document section based on the input type.

        Args:
            section_id: ID for the section
            doc_type: Document type for the section
            pages: List of pages (either PageClassification or page_ids)
            confidence: Confidence in the section's class, or None for not
                scored (the default — callers that have a score pass it, usually
                from aggregate_page_confidence)

        Returns:
            Either DocumentSection or Section depending on the input pages type
        """
        # Check if we're dealing with page IDs (strings) or PageClassification objects
        if pages and isinstance(pages[0], str):
            # Create a Section with page_ids
            return Section(
                section_id=section_id,
                classification=doc_type,
                confidence=confidence,
                page_ids=pages,
            )
        else:
            # Create a DocumentSection with PageClassification objects
            return DocumentSection(
                section_id=section_id,
                classification=DocumentClassification(
                    doc_type=doc_type, confidence=confidence
                ),
                pages=pages,
            )

    def _group_consecutive_pages(
        self, results: List[PageClassification]
    ) -> List[DocumentSection]:
        """
        Group consecutive pages into sections using sequence segmentation.

        This method implements the BIO-like tagging approach by examining both:
        1. Document type (classification)
        2. Document boundary indicator ("start" or "continue")

        A new section is created when:
        - The document type changes from one page to the next
        - A page has boundary="start", indicating a new document begins

        This enables accurate segmentation of multi-document packets where multiple
        documents of the same type may appear consecutively.

        Args:
            results: List of page classification results

        Returns:
            List of document sections with properly segmented page groups
        """
        sorted_results = self._sort_page_results(results)
        sections = []

        if not sorted_results:
            return sections

        current_group = 1
        current_type = sorted_results[0].classification.doc_type
        current_pages = [sorted_results[0]]

        for result in sorted_results[1:]:
            boundary = result.classification.metadata.get(
                "document_boundary", "continue"
            ).lower()
            if result.classification.doc_type == current_type and boundary != "start":
                current_pages.append(result)
            else:
                # Create a section with the current group
                sections.append(
                    self._create_section(
                        section_id=str(current_group),
                        doc_type=current_type,
                        pages=current_pages,
                        confidence=aggregate_page_confidence(
                            [p.classification.confidence for p in current_pages]
                        ),
                    )
                )
                current_group += 1
                current_type = result.classification.doc_type
                current_pages = [result]

        # Add the last section
        sections.append(
            self._create_section(
                section_id=str(current_group),
                doc_type=current_type,
                pages=current_pages,
                confidence=aggregate_page_confidence(
                    [p.classification.confidence for p in current_pages]
                ),
            )
        )

        return sections

    def _format_classes_and_descriptions(self) -> str:
        """Format document classes and descriptions as a markdown table for classification."""
        # Convert list of DocumentType to list of dicts for markdown table formatting
        classes_dicts = [
            {"type": dt.type_name, "description": dt.description}
            for dt in self.document_types
        ]

        # Create markdown table
        header = "| type | description |\n| --- | --- |\n"
        rows = "\n".join(
            [
                f"| {class_dict['type']} | {class_dict['description']} |"
                for class_dict in classes_dicts
            ]
        )

        return header + rows

    def _calculate_and_store_page_indices(self, document: Document) -> Document:
        """
        Calculate page_indices for all sections and store in section.attributes.

        This ensures consistent page_indices calculation across all sections in a document packet.
        Each section will have its page_indices calculated relative to the global minimum page ID,
        preventing the bug where all sections had page_indices starting from 0.

        Args:
            document: Document with sections to process

        Returns:
            Document with page_indices stored in each section's attributes
        """
        if not document.sections:
            return document

        try:
            # Calculate global minimum page ID across all sections
            all_page_ids = []
            for section in document.sections:
                all_page_ids.extend(section.page_ids)

            if all_page_ids:
                global_min_page_id = min(int(page_id) for page_id in all_page_ids)
                logger.info(
                    f"Calculated global_min_page_id={global_min_page_id} for page_indices calculation"
                )

                # Calculate and store page_indices for each section
                for section in document.sections:
                    page_indices = [
                        int(page_id) - global_min_page_id
                        for page_id in section.page_ids
                    ]
                    section.attributes = section.attributes or {}
                    section.attributes["page_indices"] = page_indices
                    logger.debug(
                        f"Section {section.section_id}: page_ids={section.page_ids} -> page_indices={page_indices}"
                    )

        except (ValueError, TypeError) as e:
            logger.error(
                f"Error calculating page_indices: {e}. Sections will not have page_indices pre-calculated."
            )

        return document

    def _update_document_status(
        self,
        document: Document,
        success: bool = True,
        error_message: Optional[str] = None,
    ) -> Document:
        """
        Update document status based on processing results.

        Args:
            document: Document to update
            success: Whether processing was successful
            error_message: Optional error message to add

        Returns:
            Updated document with appropriate status
        """
        if error_message and error_message not in document.errors:
            document.errors.append(error_message)

        if not success:
            document.status = Status.FAILED
            if error_message:
                logger.error(error_message)
        else:
            if document.errors:
                logger.warning(
                    f"Document classified with {len(document.errors)} errors"
                )

        # Calculate and store page_indices for each section for use during extraction
        document = self._calculate_and_store_page_indices(document)

        # Populate Section.excluded / Section.exclusion_reason based on class
        # configuration. Downstream services use these flags to skip sections
        # containing only static/boilerplate content.
        document = self._mark_excluded_sections(document)

        return document

    def _format_pages(self, document: Document) -> Dict[str, str]:
        """
        Format document pages as text.

        Args:
            document: Document object with pages

        Returns:
            Dictionary mapping page_id to text content
        """
        return self._format_pages_with_coverage(document)[0]

    def _format_pages_with_coverage(
        self, document: Document
    ) -> tuple[Dict[str, str], int]:
        """Format document pages as text, and report how many carry real text.

        See :meth:`_read_page_text_coverage`, which this returns the first two
        values of.
        """
        pages_content, pages_with_text, _ = self._read_page_text_coverage(document)
        return pages_content, pages_with_text

    def _read_page_text_coverage(
        self, document: Document
    ) -> tuple[Dict[str, str], int, int]:
        """Format document pages as text, and count which carry real text.

        The count is what distinguishes "this packet has a few image-only pages"
        from "this packet has no text at all", and only the caller can decide
        which matters. Packet classification needs the distinction because a
        page with no text is substituted with the placeholder string
        ``[No text content for page N]``: readable in a prompt, and indentical
        in shape to real content as far as the model is concerned. With the OCR
        backend set to ``none`` EVERY page is that placeholder, so a text-only
        packet call used to classify the whole packet from nothing at all and
        return a confident, meaningless answer. See the guard in
        :meth:`_packet_text_verdict`.

        Returns:
            ``(pages_content, pages_with_text, pages_unread)`` where
            ``pages_with_text`` counts pages whose text was actually loaded and
            non-empty, and ``pages_unread`` counts pages whose text could not be
            looked at — no text URI, or a read that failed. A page in neither
            count was read and is blank.
        """
        pages_content = {}
        pages_with_text = 0
        pages_unread = 0

        for page_id, page in document.pages.items():
            # Fetch page text content from S3 if available
            if page.parsed_text_uri:
                try:
                    text = s3.get_text_content(page.parsed_text_uri)
                except Exception as e:
                    logger.warning(
                        f"Failed to load text content from {page.parsed_text_uri}: {e}"
                    )
                    # Continue with empty content
                    pages_content[page_id] = f"[Error loading page {page_id} content]"
                    pages_unread += 1
                else:
                    pages_content[page_id] = text
                    if text and text.strip():
                        pages_with_text += 1
            else:
                # Page has no text content
                pages_content[page_id] = f"[No text content for page {page_id}]"
                pages_unread += 1

        return pages_content, pages_with_text, pages_unread

    def _parse_model_segments(
        self,
        raw_segments: List[Any],
        document: Document,
        forced_class: Optional[str] = None,
        window_page_ids: Optional[List[str]] = None,
        require_class: bool = True,
    ) -> List[Segment]:
        """Turn a packet call's ``segments`` array into :class:`Segment` objects.

        The model reports **ordinal** page numbers — 1 for the first page it was
        shown — which is why ``window_page_ids`` exists: a windowed packet call
        sees a slice of the document, so its ordinal 1 is not the document's
        page 1. Mapping is positional rather than by arithmetic offset, because
        a window's pages are not guaranteed to be a contiguous integer run:
        ``maxPagesForClassification`` already produces documents whose page set
        is a subset.

        With no window given, an ordinal is read as a page ID directly, which is
        what the unwindowed packet path has always assumed.

        A segment missing any required field, or whose ``type`` is not a string,
        is skipped with a warning rather than failing the document (the splitting
        call, which asks for no class, drops such a ``type`` and keeps the range),
        and a segment whose range covers no page of this document is dropped the
        same way: a model that invents page 40 of a
        12-page packet should not take the other eleven segments down with it.

        Args:
            raw_segments: The parsed ``segments`` array from the model.
            document: Document whose pages the ordinals resolve against.
            forced_class: When set, the model's confidence does not describe the
                class being assigned (the operator's regex match does), so each
                segment is left unscored.
            window_page_ids: The page IDs this call was shown, in the order it
                was shown them. ``None`` for a call that saw the whole document
                with its own page IDs.
            require_class: Whether a segment must carry a ``type``. False for
                the splitting call, which is asked for page ranges only and
                whose segments are deliberately unlabeled — the whole reason
                ``Segment.doc_class`` is optional.

        Returns:
            Segments in the order the model reported them, each covering at
            least one page of ``document``.
        """
        parsed: List[Segment] = []
        required_keys = _required_segment_keys(require_class)

        def resolve(ordinal: int) -> Optional[str]:
            if window_page_ids is None:
                page_id = str(ordinal)
                return page_id if page_id in document.pages else None
            if 1 <= ordinal <= len(window_page_ids):
                return window_page_ids[ordinal - 1]
            return None

        # The ordinals resolve() can map to a page: 1..N for a window, and the
        # span of the document's integer page IDs without one.
        resolvable: Tuple[int, int]
        if window_page_ids is not None:
            resolvable = (1, len(window_page_ids))
        else:
            numbered = [int(p) for p in document.pages if p.isdigit() and p.isascii()]
            resolvable = (min(numbered), max(numbered)) if numbered else (1, 0)

        for i, segment in enumerate(raw_segments):
            if not isinstance(segment, dict):
                logger.warning(f"Segment {i} is not an object; skipping")
                continue
            missing = [k for k in required_keys if k not in segment]
            if missing:
                logger.warning(
                    f"Segment {i} is missing required fields {missing}; keys "
                    f"present: {_logged_key_names(segment)}; skipping"
                )
                continue

            try:
                start_ordinal = int(segment["ordinal_start_page"])
                end_ordinal = int(segment["ordinal_end_page"])
            # OverflowError: JSON's Infinity, or 1e400, is a float int() refuses.
            except (TypeError, ValueError, OverflowError):
                # By type only: the values are the model's text.
                logger.warning(
                    f"Segment {i} has unreadable page ordinals "
                    f"({type(segment['ordinal_start_page']).__name__}, "
                    f"{type(segment['ordinal_end_page']).__name__}); skipping"
                )
                continue

            if end_ordinal < start_ordinal:
                logger.warning(
                    f"Segment {i} ends before it starts "
                    f"({utils.logged_reply_value(start_ordinal)}-"
                    f"{utils.logged_reply_value(end_ordinal)}); skipping"
                )
                continue

            doc_type = segment.get("type")
            if doc_type is not None and not isinstance(doc_type, str):
                # A list or object here used to raise from the vocabulary lookup
                # below and fail the window without a re-prompt.
                if require_class:
                    logger.warning(
                        f"Segment {i} has a type that is not a string "
                        f"({type(doc_type).__name__}); skipping"
                    )
                    continue
                # The splitting call never asked for a class, so drop it.
                doc_type = None
            if doc_type is not None and doc_type not in self.valid_doc_types:
                logger.warning(
                    f"Unknown document type {_logged_class_names([doc_type])}, "
                    f"using anyway"
                )

            # Resolved exactly as on the page-level path, and through the same
            # function, because the two must not disagree about what counts as a
            # reported confidence. An explicit `confidence` wins when present;
            # otherwise it is derived from the probability this segment's own
            # `candidates` list assigns to the class the model chose.
            #
            # ⚠️ Reading only `confidence` here was a live defect. In the
            # default `topk` mode the packet prompt asks each segment for ranked
            # candidates, the model answers with them — measured against Nova 2
            # Lite on a 6-page packet — and every segment still came back
            # unscored, because nothing looked at the key the request had asked
            # for. That is output tokens bought and discarded, which is the same
            # shape as GitHub #673 on the page path.
            #
            # A forced class is the operator's own assertion, so the model's
            # number does not describe it.
            confidence: Optional[float] = None
            candidates: List[Dict[str, Any]] = []
            if not forced_class:
                confidence, candidates = resolve_class_and_confidence(
                    reported_class=doc_type,
                    reported_confidence=segment.get("confidence"),
                    reported_candidates=segment.get("candidates"),
                    valid_classes=self.valid_doc_types,
                )

            # The walk is clamped to the ordinals that can resolve, so its cost
            # is the document's size and not the reply's numbers: an end page
            # of 3e7 used to cost seconds, and a larger one could outlast the
            # function. Ordinals outside that span resolve to nothing anyway.
            lowest, highest = resolvable
            page_ids = [
                page_id
                for page_id in (
                    resolve(ordinal)
                    for ordinal in range(
                        max(start_ordinal, lowest), min(end_ordinal, highest) + 1
                    )
                )
                if page_id is not None and page_id in document.pages
            ]
            if not page_ids:
                logger.warning(
                    f"Segment {i} (ordinals "
                    f"{utils.logged_reply_value(start_ordinal)}-"
                    f"{utils.logged_reply_value(end_ordinal)}) covers no page of "
                    f"this document; skipping"
                )
                continue

            parsed.append(
                Segment(
                    page_ids=page_ids,
                    doc_class=doc_type,
                    confidence=confidence,
                    candidates=candidates,
                    # A splitting reply reports no class and is never asked for a
                    # score; a forced class is the operator's, not the model's.
                    unscored_reply_pages=(
                        {pid: str(doc_type) for pid in page_ids}
                        if require_class
                        and not forced_class
                        and doc_type
                        and confidence is None
                        and self._class_confidence_requested(self.STAGE_CLASSIFICATION)
                        else {}
                    ),
                )
            )

        return parsed

    def _packet_text_verdict(
        self, document: Document
    ) -> tuple[str, Optional[str], Dict[str, str]]:
        """Decide whether a packet call has text to send, before it is sent.

        Packet classification sends text. When no page has any, every page is
        substituted with ``[No text content for page N]`` and the request would
        still go out, so the model would return segments and classes derived from
        nothing — a document that completes green with fabricated boundaries,
        which nothing downstream can tell apart from a real one. So a text-only
        packet with no text is never sent, and what happens instead depends on
        why there is no text:

        - :data:`PACKET_TEXT_SEND` — at least one page has text, or images are
          sent and the call has real content to look at even with no OCR text.
        - :data:`PACKET_TEXT_BLANK` — a real OCR backend ran, every page's text
          was read, and every page is blank: a blank fax, a white sheet. That is
          a legitimate result, not a fault, and it is handled exactly as
          page granularity handles a blank page with images off (see
          ``classify_page_bedrock``): every page ``unclassified`` with a
          no-content reason, and a ``classification_page_no_content`` warning
          on the section. See :meth:`_blank_packet_document`.
        - :data:`PACKET_TEXT_REFUSE`, with a message — ``ocr.backend`` is
          ``none``, which produces no text by design, so this is a configuration
          that cannot work; or some page's text could not be read at all (no
          text URI, or a failed read), and a page nobody could read is not
          known to be blank. Both fail the document, as before.

        ``ocr.backend: none`` with ``modality.images: false`` stated explicitly is
        refused earlier, at configuration load
        (``IDPConfig.refuse_classification_with_no_content``); this is the
        residual where ``images`` is inferred from the prompt.

        Returns:
            ``(verdict, message, pages_content)``. ``pages_content`` is the page
            text the verdict was decided from, as
            :meth:`_read_page_text_coverage` returns it. A caller that goes on to
            send the packet passes it to :meth:`_packet_segments`, so each page's
            text is read once and the request carries the same text the verdict
            saw.
        """
        if not document.pages:
            return self.PACKET_TEXT_SEND, None, {}
        pages_content, pages_with_text, pages_unread = self._read_page_text_coverage(
            document
        )
        if pages_with_text > 0:
            return self.PACKET_TEXT_SEND, None, pages_content

        _, send_images = self._resolve_modality()
        if send_images:
            # Images carry the content; a packet call with images and no OCR
            # text is a legitimate image-only configuration.
            return self.PACKET_TEXT_SEND, None, pages_content

        backend = str(self.config.ocr.backend or "").strip().lower()
        if backend == "none":
            message = (
                f"Packet classification has no text to classify: none of the "
                f"{len(document.pages)} pages has OCR text, and the classification "
                f"prompt is text-only. This is what an OCR backend of 'none' "
                f"produces. Either set the OCR backend to a real engine "
                f"(Textract/Bedrock), or enable Classification > Modality > images "
                f"so the page images are sent instead."
            )
            return self.PACKET_TEXT_REFUSE, message, pages_content
        if pages_unread:
            message = (
                f"Packet classification has no text to classify: none of the "
                f"{len(document.pages)} pages has OCR text, and the text of "
                f"{pages_unread} of them could not be read (no OCR text output, or "
                f"the read failed), so they are not known to be blank. The "
                f"classification prompt is text-only. Check the OCR step's output "
                f"for this document, or enable Classification > Modality > images "
                f"so the page images are sent instead."
            )
            return self.PACKET_TEXT_REFUSE, message, pages_content
        return self.PACKET_TEXT_BLANK, None, pages_content

    def _blank_packet_document(
        self, document: Document, forced_class: Optional[str] = None
    ) -> Document:
        """Classify a packet whose every page OCR read as blank, without a model call.

        The outcome page granularity gives the same pages, reached the same way:
        each page gets ``_create_unclassified_result`` with the no-content reason
        and ``page_empty`` set, a document-name class pin is applied as
        ``_pin_page_class`` applies it, sections come from the shared
        ``_apply_section_splitting_strategy``, and
        ``_record_unclassified_page_issues`` records the warning-severity
        ``classification_page_no_content`` issue on each section. Nothing is
        added to ``document.errors``, so the document completes rather than
        failing; the issue is what says why it holds no data.
        """
        logger.warning(
            "Packet classification: OCR (backend '%s') read all %d page(s) as "
            "blank and page images are not sent, so there is nothing to classify. "
            "Labelling the page(s) '%s' without a model call; a "
            "classification_page_no_content issue is recorded on the section.",
            self.config.ocr.backend,
            len(document.pages),
            forced_class or UNCLASSIFIED_CLASS,
        )
        page_results = []
        for page_id, page in document.pages.items():
            result = self._create_unclassified_result(
                page_id=page_id,
                image_uri=page.image_uri,
                text_uri=page.parsed_text_uri,
                raw_text_uri=page.raw_text_uri,
                error_message=NO_CONTENT_IMAGES_OFF_MESSAGE,
                reason=UNCLASSIFIED_NO_CONTENT,
            )
            result.classification.metadata["page_empty"] = True
            if forced_class:
                result = self._pin_page_class(result, forced_class)
            page_results.append(result)
        document = self._apply_section_splitting_strategy(document, page_results)
        self._record_unclassified_page_issues(document, page_results)
        return self._update_document_status(document)

    def _packet_windows(self, sorted_page_ids: List[str]) -> List[List[str]]:
        """Split a packet's pages into the windows each packet call will see.

        A packet smaller than the window is one window, which is the common case
        and is byte-identical to the unwindowed call that preceded this: the
        model sees every page, its ordinals are the document's page IDs, and its
        segments are used directly.

        Above the window size the packet is split with ``overlap_pages`` repeated
        between neighbours. The overlap exists so the window **after** a junction
        can see the pages before its own first page — without it, a document
        boundary landing on a window's first page has to be judged with no
        preceding context, which is precisely the judgement page-level
        classification is bad at and packet granularity exists to improve.

        ``window_pages: 0`` means never window. That is what legacy holistic
        classification did, and it is kept reachable because it is the only way
        to guarantee the model sees the packet as a single whole — at the cost of
        failing outright on a packet larger than the context window.
        """
        packet_cfg = self._page_input().packet
        window = packet_cfg.window_pages
        overlap = packet_cfg.overlap_pages
        total = len(sorted_page_ids)

        if window <= 0 or total <= window:
            return [sorted_page_ids]

        # Guaranteed >= 1 by ClassificationPacketConfig.refuse_non_advancing_window,
        # which refuses overlap >= window at config-load time. Clamped anyway so
        # a service constructed from a hand-built dict cannot loop forever.
        step = max(1, window - overlap)

        windows: List[List[str]] = []
        start = 0
        while start < total:
            windows.append(sorted_page_ids[start : start + window])
            if start + window >= total:
                break
            start += step

        logger.info(
            "Packet of %d pages split into %d windows of up to %d pages with %d "
            "page(s) of overlap",
            total,
            len(windows),
            window,
            overlap,
        )
        return windows

    def _merge_window_segments(
        self, window_segments: List[List[Segment]], sorted_page_ids: List[str]
    ) -> List[Segment]:
        """Merge the segments several windows reported into one segment list.

        **The earlier window wins for an overlapping page.** The overlap pages
        are the trailing pages of window *k* and the leading pages of window
        *k+1*: window *k* saw everything before them, window *k+1* sees only
        what follows. "Does a new document start here?" is answered mostly by
        what came before — whether the previous document has ended — so the
        window holding that context is the one whose verdict is taken. Window
        *k+1* still needs those pages in its request, as the context for the
        pages after them, which is the whole reason the overlap is sent.

        The merge projects each window's segments onto per-page
        ``(class, boundary)`` verdicts and then runs them back through
        :meth:`_fold_page_verdicts_to_segments` — the same fold page-level
        classification uses. One fold, so a windowed packet and a page-level
        document cannot disagree about how verdicts become segments, and a
        boundary the model reported inside a window survives as a ``start``.

        **The result is in page order** on every path, including a single
        well-formed window whose reply listed documents out of order: sections
        are numbered in segment order, and evaluation pairs a section with the
        baseline's by that number.

        **Within one call, the segment reported first wins.** That is the order
        the per-page claim below walks, so it already held for a windowed packet;
        it now holds for an unwindowed one too. A model can return segments that
        share pages — a 1-5 segment followed by 2-2, 3-3, … — and each one used
        to become a section, so a page was extracted once per section it landed
        in. One rule for both paths: a page belongs to exactly one segment.

        **Except that a segment nested inside another of the same call keeps
        the pages they share.** A reply can list a wide segment and, after it, the documents
        inside it (1-6 then 2-6, 3-6, ...; or 1-9 then 2-2, 3-3, ...). Walked in
        reply order the wide segment took every page, the nested ones kept none,
        and the boundaries they reported were dropped, so the documents became
        one section, while the same segments listed the other way round were
        split. See :meth:`_page_owners`, which decides each page on its own.
        Across windows the earlier window still wins.

        **A segment with no pages is dropped, with a warning.** It holds nothing
        to classify or extract, and the page-order sort below reads each
        segment's first page.
        """
        empty = sum(not s.page_ids for segments in window_segments for s in segments)
        if empty:
            logger.warning(
                "Skipping %d segment(s) that cover no page of the document", empty
            )
            window_segments = [
                [s for s in segments if s.page_ids] for segments in window_segments
            ]
        if len(window_segments) == 1:
            overlapping = self._pages_claimed_twice(window_segments[0])
            if not overlapping:
                # Unwindowed and well-formed: the model's segments, put in page
                # order. Nothing obliges a reply to list documents in the order
                # they occur, and sections are numbered in segment order — the
                # merge below sorts by construction, so without this a packet
                # small enough for one window numbered its sections differently
                # from the same packet windowed, and evaluation pairs sections
                # with the baseline's by section id.
                position = {pid: index for index, pid in enumerate(sorted_page_ids)}
                return sorted(
                    window_segments[0],
                    key=lambda segment: position.get(
                        segment.page_ids[0], len(position)
                    ),
                )
            logger.warning(
                "The model returned overlapping segments: %d page(s) appear in "
                "more than one segment (%s). A segment lying wholly inside another "
                "keeps its pages; otherwise each page is kept in the first "
                "segment that reported it.",
                len(overlapping),
                overlapping[:20],
            )

        verdicts: Dict[str, PageClassification] = {}
        claimed_by: Dict[str, int] = {}
        source: Dict[str, Segment] = {}
        for window_index, segments in enumerate(window_segments):
            owners = self._page_owners(segments)
            for segment_index, segment in enumerate(segments):
                # Whether the next page this segment keeps opens a document.
                # True for its first page, as always. After a page lost to an
                # EARLIER WINDOW it is False: that is the leading overlap, and
                # the pages after it continue the document the earlier window
                # already opened. After a page lost to another segment of the
                # SAME call it is True again: the model reported a boundary
                # here, and dropping it would fold two documents of one class
                # into one section without any signal.
                opens_document = True
                for page_id in segment.page_ids:
                    if page_id in verdicts and claimed_by[page_id] != window_index:
                        opens_document = False
                        continue
                    if page_id in verdicts or owners[page_id] != segment_index:
                        opens_document = True
                        continue
                    claimed_by[page_id] = window_index
                    source[page_id] = segment
                    verdicts[page_id] = PageClassification(
                        page_id=page_id,
                        classification=DocumentClassification(
                            doc_type=segment.doc_class or UNCLASSIFIED_CLASS,
                            confidence=segment.confidence,
                            metadata={
                                "document_boundary": (
                                    "start" if opens_document else "continue"
                                ),
                                "window_index": window_index,
                            },
                        ),
                    )
                    opens_document = False

        # A page no segment covers is left out here and placed afterwards by
        # _place_pages_no_segment_holds, which also covers the single-window
        # return above — the case that never reached this point at all.
        merged = self._fold_page_verdicts_to_segments(
            [verdicts[pid] for pid in sorted_page_ids if pid in verdicts]
        )
        # The fold rebuilds each segment from per-page verdicts, which carry no
        # ranked candidates. A merged segment whose every page came from one
        # reported segment is that segment's verdict, so its candidates still
        # describe it and are carried over; a segment assembled from several
        # has no single list that does.
        for segment in merged:
            origins = {id(source[pid]): source[pid] for pid in segment.page_ids}
            if len(origins) == 1:
                (origin,) = origins.values()
                segment.candidates = list(origin.candidates)
        logger.info(
            "Merged %d window(s) into %d segments",
            len(window_segments),
            len(merged),
        )
        return merged

    def _split_overflowing_window(
        self, window_page_ids: List[str]
    ) -> Optional[tuple[List[str], List[str]]]:
        """Two smaller windows covering ``window_page_ids``, or None for one page.

        The second half repeats up to ``overlap_pages`` of the first half's
        trailing pages, for the same reason adjacent windows overlap: the call
        after a junction needs the pages before its first page to judge whether
        a new document starts there. The repeat is capped so both halves are
        always strictly smaller than the window they came from, which is what
        makes repeated splitting terminate.

        ``window_pages: 0`` is the documented way to ask for one call over the
        whole packet and nothing else, so it is never split: that setting trades
        failing outright for the guarantee that the model saw the packet whole.
        """
        packet_cfg = self._page_input().packet
        total = len(window_page_ids)
        if total < 2 or packet_cfg.window_pages <= 0:
            return None
        mid = total // 2
        # At most about half the first half, so each half is at most about
        # three quarters of the window and repeated splitting shrinks
        # geometrically; capping at ``mid - 1`` only guaranteed one page less per
        # split, and the number of calls grew far faster than the page count.
        # At least one page while the first half has two, because a junction
        # with no overlap makes the second half's first page open a document.
        cap = max(1, (mid - 1) // 2) if mid >= 2 else 0
        overlap = max(0, min(packet_cfg.overlap_pages, cap))
        return window_page_ids[:mid], window_page_ids[mid - overlap :]

    @staticmethod
    def _page_owners(segments: List[Segment]) -> Dict[str, int]:
        """Which of one call's segments keeps each page, by index into ``segments``.

        Among the segments covering a page, one that strictly encloses another
        of them is set aside: the segment inside it is the finer verdict about
        that page. Of those left, the one reported first keeps the page. So a
        reply listing a whole-packet segment with the documents inside it keeps
        those documents wherever it listed them, and two segments that only
        share some pages, or cover the same pages, still give a shared page to
        the one reported first, unless that one also encloses another segment
        covering the page.

        Decided per page because no order of whole segments satisfies both rules
        at once: in 1-5, 5-7, 4-5 the third must claim before the first, the
        first was reported before the second, and the second before the third.
        """
        page_sets = [frozenset(segment.page_ids) for segment in segments]
        covering: Dict[str, List[int]] = {}
        for index, segment in enumerate(segments):
            for page_id in segment.page_ids:
                indices = covering.setdefault(page_id, [])
                if not indices or indices[-1] != index:
                    indices.append(index)
        owners: Dict[str, int] = {}
        for page_id, indices in covering.items():
            owners[page_id] = next(
                index
                for index in indices
                if not any(page_sets[other] < page_sets[index] for other in indices)
            )
        return owners

    @staticmethod
    def _pages_claimed_twice(segments: List[Segment]) -> List[str]:
        """Page IDs that more than one of ``segments`` covers, in first-seen order."""
        seen: Set[str] = set()
        repeated: List[str] = []
        for segment in segments:
            for page_id in segment.page_ids:
                if page_id in seen and page_id not in repeated:
                    repeated.append(page_id)
                seen.add(page_id)
        return repeated

    def _build_packet_content(
        self,
        task_prompt_template: str,
        paged_text: str,
        page_images: List[tuple[str, bytes]],
        *,
        stage: str,
    ) -> List[Dict[str, Any]]:
        """Build the request content for one packet call.

        Same two-level structure as the page-level builders — split on
        ``{FEW_SHOT_EXAMPLES}``, then handle ``{DOCUMENT_IMAGE}`` within each
        part — so all three paths agree about both placeholders. Before packet
        granularity existed this path sent one text block and nothing else: no
        images, and ``{FEW_SHOT_EXAMPLES}`` left in the prompt as a literal
        string, which is the same defect the context path had.

        This one builder serves all three stages — combined packet
        classification, the splitting call at packet granularity and section
        classification —
        so ``stage`` is what decides whether the class vocabulary and the
        examples render.
        """
        self._check_image_placeholder(task_prompt_template, stage, packet=True)
        parts = task_prompt_template.split("{FEW_SHOT_EXAMPLES}")

        if len(parts) != 2:
            return self._build_packet_content_segment(
                task_prompt_template, paged_text, page_images, stage=stage
            )

        content: List[Dict[str, Any]] = []
        content.extend(
            self._build_packet_content_segment(
                parts[0], paged_text, page_images, stage=stage
            )
        )
        content.extend(self._few_shot_examples_content(stage))
        content.extend(
            self._build_packet_content_segment(
                parts[1], paged_text, page_images, stage=stage
            )
        )
        return content

    def _build_packet_content_segment(
        self,
        prompt_segment: str,
        paged_text: str,
        page_images: List[tuple[str, bytes]],
        *,
        stage: str,
    ) -> List[Dict[str, Any]]:
        """Render one segment of a packet prompt, inserting the page images.

        Each image is preceded by its page number. The model is asked for page
        *ranges*, so it has to be able to say which image it is looking at —
        unlabelled images in a 20-page request leave it counting attachments,
        and a miscount shifts every boundary it reports.
        """
        # The packet path takes the markdown-table variant of the optional
        # schema-attribute placeholder so it matches the surrounding class
        # table format; everything else about the substitutions — including
        # which of them a stage is allowed to carry — is decided in the one
        # shared place.
        substitutions = self._build_classification_substitutions(
            paged_text,
            self._format_classes_and_descriptions(),
            stage=stage,
            attributes_as_table=True,
        )

        if "{DOCUMENT_IMAGE}" not in prompt_segment:
            rendered = self._prepare_prompt_from_template(
                prompt_segment, substitutions, required_placeholders=[]
            )
            return [{"text": rendered}] if rendered.strip() else []

        # The caller checked the whole template: at most one placeholder.
        image_parts = prompt_segment.split("{DOCUMENT_IMAGE}")

        before_images = self._prepare_prompt_from_template(
            image_parts[0], substitutions, required_placeholders=[]
        )
        after_images = self._prepare_prompt_from_template(
            image_parts[1], substitutions, required_placeholders=[]
        )

        content = []
        if before_images.strip():
            content.append({"text": before_images})
        content.extend(self._packet_image_blocks(page_images))
        if after_images.strip():
            content.append({"text": after_images})
        return content

    @staticmethod
    def _packet_image_blocks(
        page_images: List[tuple[str, bytes]],
    ) -> List[Dict[str, Any]]:
        """Labelled image blocks, one pair of blocks per page."""
        content: List[Dict[str, Any]] = []
        for ordinal, (page_id, image_bytes) in enumerate(page_images, start=1):
            content.append(
                {
                    "text": f"<page-number>{ordinal}</page-number> (document page {page_id})"
                }
            )
            content.append(image.prepare_bedrock_image_attachment(image_bytes))
        return content

    def _load_packet_page_images(
        self, document: Document, page_ids: List[str], stage: Optional[str] = None
    ) -> List[tuple[str, bytes]]:
        """Load and resize the page images one multi-page call will carry.

        Shared by the packet calls (the page reader) and section classification,
        so ``stage`` picks whose image sizing applies — each call sizes its own.

        A page whose image cannot be loaded is omitted rather than failing the
        call: the text for that page is still in the request, and the remaining
        images still tell the model where the other documents start.
        """
        image_settings = self._call(stage).image
        target_width = image_settings.target_width
        target_height = image_settings.target_height

        loaded: List[tuple[str, bytes]] = []
        for page_id in page_ids:
            page = document.pages.get(page_id)
            if page is None or not page.image_uri:
                continue
            try:
                loaded.append(
                    (
                        page_id,
                        image.prepare_image(
                            page.image_uri, target_width, target_height
                        ),
                    )
                )
            except Exception as e:
                logger.warning(f"Failed to load image for page {page_id}: {e}")

        if loaded and len(loaded) > image.BEDROCK_MANY_IMAGE_COUNT_THRESHOLD:
            logger.info(
                "This packet call carries %d images, above Bedrock's %d-image "
                "threshold, so each will be downscaled to %dpx. Reduce the packet "
                "window_pages of this call to keep full resolution.",
                len(loaded),
                image.BEDROCK_MANY_IMAGE_COUNT_THRESHOLD,
                image.BEDROCK_MANY_IMAGE_MAX_DIMENSION,
            )
        return loaded

    @staticmethod
    def _format_paged_text(pages_content: Dict[str, str], page_ids: List[str]) -> str:
        """Render the packet's per-page text, each page labelled by its ordinal.

        The ordinal is what the model is asked to report, and it is **not** the
        page ID once windowing is on: window 2 of a 40-page packet starts at
        document page 19 but is shown that page as ordinal 1. The document page
        ID is given alongside so a reasoning trace naming either one is
        readable, but the prompt asks for the ordinal.
        """
        rendered = []
        for ordinal, page_id in enumerate(page_ids, start=1):
            text = pages_content.get(page_id, f"[No text content for page {page_id}]")
            rendered.append(
                f"<page-number>{ordinal}</page-number> "
                f"(document page {page_id})\n{text}\n"
            )
        return "\n".join(rendered)

    def _packet_segments(
        self,
        document: Document,
        stage: str = STAGE_CLASSIFICATION,
        forced_class: Optional[str] = None,
        pages_content: Optional[Dict[str, str]] = None,
    ) -> tuple[List[Segment], Dict[str, Any], List[str]]:
        """Run every packet window and merge the result into one segment list.

        Shared by combined packet classification and by the splitting call at
        packet granularity: the two differ only in which prompt and model the
        stage resolves and whether a class comes back, both of which are
        properties of ``stage``.

        ``pages_content`` is the page text :meth:`_packet_text_verdict` already
        read; when it is not given, the text is read here.

        Returns:
            ``(segments, metering, errors)``. ``segments`` is empty only when
            every window failed; ``errors`` names each window that did, so a
            partial result is still reported as partial rather than as a clean
            run over fewer pages.

        Raises:
            TransientError: a window failed with a throttle or another transient
                error, so the classification step is retried rather than the
                window being reported as failed (#2034).
        """
        from idp_common.utils.bedrock_utils import (
            is_image_count_rejection,
            is_input_token_overflow,
        )

        if pages_content is None:
            pages_content, _ = self._format_pages_with_coverage(document)
        config = self._get_classification_config(stage)
        _, send_images = self._resolve_modality()

        sorted_page_ids = sorted(
            document.pages.keys(),
            key=lambda x: int(x) if x.isdigit() else float("inf"),
        )
        windows = self._packet_windows(sorted_page_ids)

        window_segments: List[List[Segment]] = []
        metering: Dict[str, Any] = {}
        errors: List[str] = []

        # A worklist rather than a plain loop, because a window can be replaced
        # by two smaller ones (see the overflow branch below). The halves go back
        # on the FRONT, so results are still appended in page order — which
        # _merge_window_segments relies on for "the earlier window wins".
        pending: List[tuple[List[str], str, bool]] = [
            (window_page_ids, f"{window_index}/{len(windows)}", False)
            for window_index, window_page_ids in enumerate(windows, start=1)
        ]
        # Splitting is bounded twice over. A sub-window already requested is not
        # requested again: the overlap makes neighbouring halves produce the same
        # smaller window, and its verdict is already in hand (or already
        # reported). And the calls made for split windows are capped at twice
        # the packet's page count — page granularity's cost, doubled — so a
        # model that refuses everything, down to single pages, costs a bounded
        # number of requests rather than one per node of the split tree.
        requested: Set[tuple[str, ...]] = set()
        # The pages of every call that answered. Only these can be placed when
        # the answer leaves them out: a page whose every window failed is already
        # reported in ``errors``, and joining it to a neighbour would give it a
        # class no call was asked about.
        answered: List[List[str]] = []
        split_budget = 2 * len(sorted_page_ids)
        split_calls = 0
        while pending:
            window_page_ids, window_label, is_split = pending.pop(0)
            key = tuple(window_page_ids)
            if key in requested:
                continue
            requested.add(key)
            if is_split:
                if split_calls >= split_budget:
                    error_msg = (
                        f"Packet window {window_label} "
                        f"(pages {window_page_ids[0]}-{window_page_ids[-1]}) was "
                        f"not classified: retrying windows the model refused as "
                        f"too large used all {split_budget} calls allowed. "
                        f"Lower packet.window_pages; for a refusal over input "
                        f"length, image.target_width and target_height also make "
                        f"each page smaller."
                    )
                    logger.error(error_msg)
                    errors.append(error_msg)
                    continue
                split_calls += 1
            try:
                segments, window_metering = self._classify_one_packet_window(
                    document=document,
                    config=config,
                    pages_content=pages_content,
                    window_page_ids=window_page_ids,
                    window_label=window_label,
                    send_images=send_images,
                    forced_class=forced_class,
                )
            except Exception as e:
                # Replies the window received before it failed were billed, so
                # count them whether the window is split or reported (#2035).
                received = utils.failure_metering(e)
                if received:
                    metering = utils.merge_metering_data(metering, received)
                # Two refusals that a smaller window fixes: the input is too
                # long, or the request carries too many page images (Bedrock
                # caps images per request, so a window above that cap with
                # images on is refused however few tokens it holds). Both are
                # properties of how many pages one call carries.
                halves = (
                    self._split_overflowing_window(window_page_ids)
                    if is_input_token_overflow(e) or is_image_count_rejection(e)
                    else None
                )
                # Termination is checked here rather than trusted to the
                # helper: a half that is not strictly smaller would re-queue the
                # same window forever, and the worklist grows without bound.
                if halves and all(len(half) < len(window_page_ids) for half in halves):
                    # ``window_pages`` is a page count and says nothing about
                    # what those pages cost in tokens: a full window of
                    # full-resolution scans can exceed a model's input. A larger-than-
                    # window packet is already split, so a too-large window is
                    # split the same way rather than failing the document.
                    logger.warning(
                        "Packet window %s (pages %s-%s) was refused as too large "
                        "for one request; retrying as windows of %d and %d pages: %s",
                        window_label,
                        window_page_ids[0],
                        window_page_ids[-1],
                        len(halves[0]),
                        len(halves[1]),
                        e,
                    )
                    pending[:0] = [
                        (halves[0], f"{window_label}a", True),
                        (halves[1], f"{window_label}b", True),
                    ]
                    continue
                # A throttle or another transient failure is raised rather than
                # recorded. Recorded, it failed the whole document later, in
                # ProcessResults, with an error no retrier matches; raised, the
                # classification step is retried and the windows still pending
                # are never sent (#2034).
                # ``metering`` already holds this window's received replies and
                # every earlier window's, so the attempt's spend travels with it.
                reraise_if_transient(
                    e,
                    where=(
                        f"Packet window {window_label} "
                        f"(pages {window_page_ids[0]}-{window_page_ids[-1]})"
                    ),
                    metering=metering,
                )
                # A deterministic failure in one window does not discard the
                # others' boundaries.
                error_msg = (
                    f"Packet window {window_label} "
                    f"(pages {window_page_ids[0]}-{window_page_ids[-1]}) "
                    f"failed: {e}"
                )
                logger.error(error_msg)
                errors.append(error_msg)
                continue

            window_segments.append(segments)
            answered.append(list(window_page_ids))
            metering = (
                window_metering
                if not metering
                else utils.merge_metering_data(metering, window_metering)
            )

        if not window_segments:
            return [], metering, errors

        merged = self._merge_window_segments(window_segments, sorted_page_ids)
        # Under ``sectionSplitting: disabled`` every page is in the one section
        # whatever the segments say, so no page is lost; placing one would only
        # add it to the page-weighted vote for the document's class, as a vote
        # for a class nobody chose for it.
        if self._document_shape().sectionSplitting.lower() != "disabled":
            merged = self._place_pages_no_segment_holds(merged, answered)
        # Merging rebuilds segments from per-page verdicts, so the record is
        # carried by page. An overlapping page takes the earliest window's
        # answer, as the merge does, so a page a later window scored is not
        # listed because an earlier one did not, and vice versa.
        verdict: Dict[str, Optional[str]] = {}
        for segments in window_segments:
            for segment in segments:
                for pid in segment.page_ids:
                    verdict.setdefault(pid, segment.unscored_reply_pages.get(pid))
        for segment in merged:
            segment.unscored_reply_pages = (
                {
                    pid: cls
                    for pid in segment.page_ids
                    if (cls := verdict.get(pid)) is not None
                }
                if segment.confidence is None
                else {}
            )
            # A page the model placed in no segment joined this one and shares
            # its (missing) score, so it is unscored for the same reason.
            if segment.unscored_reply_pages:
                for pid in segment.filled_page_ids:
                    segment.unscored_reply_pages.setdefault(pid, str(segment.doc_class))
        return merged, metering, errors

    @staticmethod
    def _place_pages_no_segment_holds(
        segments: List[Segment], answered_windows: List[List[str]]
    ) -> List[Segment]:
        """Join every page the model was shown but placed in no segment to a
        neighbouring segment, so that no page is dropped from the document (#2037).

        A packet call returns page ranges, and nothing obliges them to cover
        every page the call was shown; the commonest omission is the last page.
        Left out, such a page was in no section — no class, nothing extracted,
        and only a log line to show for it.

        **The rule: within a call that was shown the page, the segment of the
        page before it, else the segment of the page after it.** A page that
        does not open a document continues the one in progress, and that is also
        the reading that fits the case that actually occurs — a trailing page the
        model's last range stops short of. A page with no placed page before it
        *in the same call* — the first page of a window, or one before every
        range — joins the segment after it instead. Bounding the neighbour to one
        call is what keeps a page from joining a document the call never showed
        beside it: across a window that failed, or a window junction with no
        overlap, "the page before it" belongs to a different call's answer. A
        run of several missing pages goes the same way as a whole, because each
        one's neighbour is the page just placed. The earliest answering window
        that holds the page decides, as it does for an overlapping page in
        :meth:`_merge_window_segments`.

        The joined pages are listed in each segment's ``filled_page_ids``, which
        is what :meth:`_record_filled_page_issues` reads once sections exist.

        Args:
            segments: The merged segments, in the order sections will be built.
            answered_windows: The page IDs of every call that answered, each in
                page order. A page in none of them is not placed: no call
                decided anything about it, and its failure is already reported.

        Returns:
            ``segments`` itself when nothing is missing; otherwise new segments,
            with each placed page inserted beside the neighbour it joined.
        """
        holder: Dict[str, int] = {}
        for index, segment in enumerate(segments):
            for page_id in segment.page_ids:
                holder.setdefault(page_id, index)
        shown: List[str] = []
        window_of: Dict[str, List[str]] = {}
        for window in answered_windows:
            for page_id in window:
                if page_id not in window_of:
                    window_of[page_id] = window
                    shown.append(page_id)
        missing = [pid for pid in shown if pid not in holder]
        if not missing:
            return segments

        page_lists = [list(segment.page_ids) for segment in segments]
        filled: List[List[str]] = [[] for _ in segments]
        placed: List[str] = []
        unplaced: List[str] = []
        # In page order, so a page's earlier neighbours in its window are always
        # settled before it, and a run of missing pages chains onto the page
        # placed just before it.
        for page_id in missing:
            window = window_of[page_id]
            position = window.index(page_id)
            before = next(
                (pid for pid in reversed(window[:position]) if pid in holder), None
            )
            if before is not None:
                index = holder[before]
                pages = page_lists[index]
                pages.insert(pages.index(before) + 1, page_id)
            else:
                after = next(
                    (pid for pid in window[position + 1 :] if pid in holder), None
                )
                if after is None:
                    # Unreachable for a window that answered — its answer holds
                    # at least one usable segment, inside the window — but left
                    # out and logged rather than guessed at.
                    unplaced.append(page_id)
                    continue
                index = holder[after]
                pages = page_lists[index]
                pages.insert(pages.index(after), page_id)
            filled[index].append(page_id)
            holder[page_id] = index
            placed.append(page_id)

        if unplaced:
            logger.warning(
                "%d page(s) placed in no segment had no neighbour to join in "
                "their window and are left out: %s",
                len(unplaced),
                unplaced[:20],
            )
        logger.warning(
            "The model placed %d page(s) in no segment (%s); each was joined to "
            "the segment of the page before it in the same call, or after it when "
            "no page precedes it there, and its section records a processing "
            "issue saying so",
            len(placed),
            placed[:20],
        )
        return [
            Segment(
                page_ids=page_lists[index],
                doc_class=segment.doc_class,
                confidence=segment.confidence,
                candidates=list(segment.candidates),
                filled_page_ids=list(segment.filled_page_ids) + filled[index],
            )
            for index, segment in enumerate(segments)
        ]

    def _class_confidence_requested(self, stage: str) -> bool:
        """Whether the call for ``stage`` asks the model for a class confidence."""
        return _stage_llm(self.config.classification, stage).confidence.mode != "off"

    @staticmethod
    def _record_missing_confidence_issue(
        document: Document,
        unscored_reply_pages: Dict[str, str],
        reported_classes: Optional[Dict[str, Optional[str]]] = None,
    ) -> None:
        """Record one warning naming the sections the model left unscored.

        ``confidence.mode`` asked the model for a confidence, its reply gave none
        that could be read, and the section is stored with no score (GitHub
        #2039) — which confidence-based review routing then has nothing to act
        on. Without this the gap was a log line. ``unscored_reply_pages`` maps
        each page some reply left unscored to the class that reply gave it,
        entered where the reply was parsed, so a forced, fallback or
        decision-model class never appears in it.

        A section is listed only when at least one of its pages
        was left unscored by a reply that gave it the section's own class, and
        none of its unscored pages was reported with another class
        (``reported_classes``, every page's class as the model gave it). The
        last test keeps a section unscored by this service's own logic out:
        under ``sectionSplitting: disabled`` a relabelled page is unscored
        whatever the model said, so its section would be unscored even if every
        reply had carried a score.

        **One issue per document**, listing the sections, because the cause is
        the model and the prompt rather than anything about one section: a
        model that ignores the request usually ignores it for every segment of
        the call, and one row per section would repeat the same sentence. It is
        attached to the first listed section, because a document-level issue is
        counted in ``ProcessingIssueCount`` but has no text anywhere a user reads
        (``_record_unclassified_page_issues``). Naming sections across the whole
        document makes this the one classification issue not bounded by a
        section's page count, so the message names at most
        ``_MAX_SECTIONS_NAMED`` and ``details`` holds at most
        ``_MAX_IDS_IN_DETAILS`` ids per list, with the full counts beside them.
        """
        code = MISSING_CONFIDENCE_CODE
        for section in document.sections or []:
            section.processing_issues = [
                pi
                for pi in (section.processing_issues or [])
                if not (
                    getattr(pi, "stage", None) == "classification"
                    and getattr(pi, "code", None) == code
                )
            ]
        if not unscored_reply_pages:
            return
        listed: List[Any] = []
        pages: List[str] = []
        # No separate test of section.confidence: a section's score is its
        # pages' minimum with None absorbing, so a scored section has no
        # unscored page below and is never listed.
        for section in document.sections or []:
            own: List[str] = []
            for pid in (str(p) for p in section.page_ids):
                page = document.pages.get(pid)
                if page is None or page.confidence is not None:
                    continue
                reported = (reported_classes or {}).get(pid, section.classification)
                if reported != section.classification:
                    # Unscored by this service, not by the reply: a page the
                    # sectionSplitting 'disabled' vote relabelled, so the
                    # section would stay unscored whatever the model returned,
                    # and the prompt is not what to fix.
                    own = []
                    break
                if unscored_reply_pages.get(pid) == section.classification:
                    own.append(pid)
            if own:
                listed.append(section)
                pages.extend(own)
        if not listed:
            return
        named = ", ".join(
            f"{section.section_id} ({section.classification})"
            for section in listed[:_MAX_SECTIONS_NAMED]
        )
        if len(listed) > _MAX_SECTIONS_NAMED:
            named += f", and {len(listed) - _MAX_SECTIONS_NAMED} more"
        shown_pages = ", ".join(pages[:_MAX_SECTIONS_NAMED])
        if len(pages) > _MAX_SECTIONS_NAMED:
            shown_pages += f", and {len(pages) - _MAX_SECTIONS_NAMED} more"
        issue = ProcessingIssue(
            stage="classification",
            severity="warning",
            # The constant by name rather than the local, so the benchmark harness's
            # issue-code discovery reads it (it resolves module constants and
            # literal-bound locals, not a local bound to a constant).
            code=MISSING_CONFIDENCE_CODE,
            message=(
                f"Classification confidence was requested, but the model's reply "
                f"gave none for {len(listed)} section(s): {named}. Their class is "
                f"the model's answer; it has no score, so confidence-based review "
                f"cannot act on it."
            ),
            root_cause=(
                "the classification reply carried no usable 'candidates' or "
                f"'confidence' key for pages {shown_pages}"
            ),
            section_id=listed[0].section_id,
            details={
                "section_ids": [s.section_id for s in listed[:_MAX_IDS_IN_DETAILS]],
                "section_count": len(listed),
                "page_ids": pages[:_MAX_IDS_IN_DETAILS],
                "page_count": len(pages),
            },
        )
        listed[0].processing_issues = list(listed[0].processing_issues) + [issue]
        logger.warning(
            "Recorded classification ProcessingIssue %s for section(s) %s",
            code,
            named,
        )

    @staticmethod
    def _record_filled_page_issues(document: Document, segments: List[Segment]) -> None:
        """Record, on each section, the pages the model placed in no segment.

        Placement is visible here and nowhere else: the page carries its
        neighbour's class like any other page of the section, so without this
        record a section that grew a page the model never assigned reads exactly
        like one the model reported whole. A warning, not an error — the page
        has a class and was extracted with its section; what is not the model's
        is which section it is in. One issue per section, listing the pages.
        """
        filled = {pid for segment in segments for pid in segment.filled_page_ids}
        if not filled:
            return
        code = "classification_page_assigned_to_neighbour"
        for section in document.sections or []:
            pages = [str(pid) for pid in section.page_ids if str(pid) in filled]
            if not pages:
                continue
            listed = ", ".join(pages)
            issue = ProcessingIssue(
                stage="classification",
                severity="warning",
                code=code,
                message=(
                    f"The classification model placed {len(pages)} page(s) "
                    f"({listed}) in no document, so they were added to the "
                    f"neighbouring document and given its class "
                    f"'{section.classification}'. Check that they belong to it."
                ),
                root_cause=(
                    f"the page ranges the model returned did not include pages {listed}"
                ),
                section_id=section.section_id,
                details={"page_ids": pages},
            )
            # Replace only this code's earlier issue, as the other
            # classification recorders do: other stages write onto the same
            # section, and the DynamoDB writer replaces the whole section map.
            section.processing_issues = [
                pi
                for pi in (section.processing_issues or [])
                if not (
                    getattr(pi, "stage", None) == "classification"
                    and getattr(pi, "code", None) == code
                )
            ] + [issue]

    def packet_classify_document(
        self, document: Document, forced_class: Optional[str] = None
    ) -> Document:
        """Classify a document with one call per packet (or per window).

        The model is shown the whole packet and returns the segments directly,
        rather than being asked about each page in isolation and having the
        boundaries pieced together from per-page verdicts. Three things that
        were not previously possible:

        - **Images.** The packet call sent text only, so no setting produced
          packet-level classification that could see page layout. Every page's
          image is now attached, labelled with its ordinal, subject to
          ``modality.images``.
        - **Few-shot examples.** ``{FEW_SHOT_EXAMPLES}`` was never substituted
          on this path either, so a configured example reached the model as a
          literal placeholder string.
        - **Windowing.** A packet larger than the context window failed
          outright. It is now split into overlapping windows whose results are
          merged.

        Single-class configurations short-circuit the class decision here too,
        and honour ``sectionSplitting`` the same way — see
        ``_create_single_class_sections`` and GitHub issue #686.

        Args:
            document: Document object to classify
            forced_class: When set, every returned segment's type is overwritten
                with this value, so the model's contribution is the segment
                *ranges* only. Set by the document-name-regex path in
                ``classify_document`` (GitHub issue #705).

        Returns:
            Document: Updated Document object with classifications and sections
        """
        if not document.pages:
            logger.warning("Document has no pages to classify with the packet method")
            return self._update_document_status(
                document,
                success=False,
                error_message="Document has no pages to classify",
            )

        # Same as the page-level path: the class is predetermined, but the
        # section boundaries are not (GitHub issue #686). A packet call returns
        # segment ranges, which IS boundary detection, so llm_determined falls
        # through to it rather than being skipped.
        if self._can_skip_backend_for_single_class(document):
            logger.info(
                f"Only one document class '{self.single_class_name}' is defined "
                f"and sectionSplitting needs no boundary detection. Classifying "
                f"all pages as this class without calling backend."
            )
            document = self._create_single_class_sections(document)
            document = self._update_document_status(document)
            return document

        t0 = time.time()
        send_text, send_images = self._resolve_modality()
        logger.info(
            "Classifying document with %d pages using packet granularity "
            "(text=%s, images=%s)",
            len(document.pages),
            send_text,
            send_images,
        )

        try:
            verdict, no_text_error, pages_content = self._packet_text_verdict(document)
            if verdict == self.PACKET_TEXT_REFUSE:
                logger.error(no_text_error)
                return self._update_document_status(
                    document, success=False, error_message=no_text_error
                )
            if verdict == self.PACKET_TEXT_BLANK:
                return self._blank_packet_document(document, forced_class)

            merged, metering, errors = self._packet_segments(
                document,
                stage=self.STAGE_CLASSIFICATION,
                forced_class=forced_class,
                pages_content=pages_content,
            )

            document.metering = utils.merge_metering_data(document.metering, metering)
            document.errors.extend(errors)

            if not merged:
                error_msg = "Packet classification produced no segments: " + (
                    "; ".join(errors) if errors else "the model returned none"
                )
                return self._update_document_status(
                    document, success=False, error_message=error_msg
                )

            # One section builder for both granularities — see
            # _sections_from_segments.
            document = self._sections_from_segments(document, merged)
            self._record_filled_page_issues(document, merged)
            self._record_missing_confidence_issue(
                document,
                {
                    pid: cls
                    for seg in merged
                    for pid, cls in seg.unscored_reply_pages.items()
                },
                {str(pid): seg.doc_class for seg in merged for pid in seg.page_ids},
            )
            document = self._update_document_status(document)

            logger.info(
                "Document classified into %d sections using packet granularity "
                "in %.2f seconds",
                len(document.sections),
                time.time() - t0,
            )

        except Exception as e:
            error_msg = f"Error in packet classification: {str(e)}"
            document = self._update_document_status(
                document, success=False, error_message=error_msg
            )
            raise

        return document

    def _classify_one_packet_window(
        self,
        document: Document,
        config: Dict[str, Any],
        pages_content: Dict[str, str],
        window_page_ids: List[str],
        window_label: str,
        send_images: bool,
        forced_class: Optional[str],
    ) -> tuple[List[Segment], Dict[str, Any]]:
        """Run one packet call and parse its segments."""
        paged_text = self._format_paged_text(pages_content, window_page_ids)
        page_images = (
            self._load_packet_page_images(document, window_page_ids)
            if send_images
            else []
        )

        content = self._build_packet_content(
            config["task_prompt"],
            paged_text,
            page_images,
            # This path is combined packet classification AND the splitting
            # call at packet granularity; the stage on the config dict is
            # the same one that chose the prompt and the model.
            stage=config["stage"],
        )
        content = self._with_attribute_block(
            content, document.attributes, config["stage"]
        )

        logger.info(
            "Invoking Bedrock for packet window %s (pages %s-%s, %d image(s))",
            window_label,
            window_page_ids[0],
            window_page_ids[-1],
            len(page_images),
        )
        # ⚠️ The class-validation settings apply here exactly as on the page and
        # section classification paths. They used not to: an out-of-vocabulary
        # segment class was logged ("using anyway") and kept, so
        # enforceValidClasses, maxValidationRetries and the fallback class were
        # silently inert on one of the class-assigning paths while the panel
        # showed them as in force. The splitting call is excluded because it
        # returns no class; a regex-forced class is excluded because the
        # operator's match already decided it.
        validates = (
            config.get("stage") != self.STAGE_SPLITTING
            and not forced_class
            and self._class_validation_enforced()
        )
        max_retries = self._class_validation_retries() if validates else 0
        # A reply that is not JSON at all gets one re-prompt asking for the JSON
        # only, on this same loop and whatever the validation settings, so the
        # splitting call gets it too. It used to fail the window, and with it a
        # one-window document, on the first such reply (#2035). A reply that is
        # JSON but whose every segment was rejected is the same kind of slip and
        # draws on the same single re-prompt (#2695), so a window makes at most
        # one format re-prompt whichever way its replies were malformed.
        parse_retries = 1

        attempt_content = content
        window_metering: Dict[str, Any] = {}
        segments: List[Segment] = []
        invalid: List[Segment] = []
        answered = 0
        requests = 0
        # Why the loop kept an earlier answer, when a re-prompt's reply was unusable.
        kept_reason: Optional[str] = None
        attempt = 0
        while attempt <= max_retries:
            requests += 1
            try:
                segments, attempt_metering = self._run_packet_window_call(
                    attempt_content,
                    config,
                    document,
                    window_page_ids,
                    forced_class,
                )
            except json.JSONDecodeError as e:
                # Counted here, once: the call returned, so it was billed.
                window_metering = utils.merge_metering_data(
                    window_metering, utils.failure_metering(e)
                )
                if answered:
                    # The reply to a class re-prompt. The previous answer is in
                    # hand, so keep it, as when the re-prompt overflows below.
                    kept_reason = (
                        f"the reply to the validation re-prompt could not be "
                        f"parsed as JSON ({e})"
                    )
                    break
                if not parse_retries:
                    raise utils.attach_failure_metering(
                        ValueError(
                            f"Document {document.id}: the model's reply could not "
                            f"be parsed as JSON, including after a re-prompt "
                            f"asking for JSON only ({e})"
                        ),
                        window_metering,
                    ) from e
                parse_retries -= 1
                logger.warning(
                    "Packet window %s: the model's reply for document %s could "
                    "not be parsed as JSON (%s); re-prompting for JSON only.",
                    window_label,
                    document.id,
                    e,
                )
                # Single-turn, like the class re-prompt: the model never sees the
                # reply that failed, so the instruction must not refer to it.
                attempt_content = content + [
                    {
                        "text": (
                            "Reply with only the JSON object, in the format asked "
                            "for above, with no other text before or after it."
                        )
                    }
                ]
                continue
            except UnusablePacketReply as e:
                # Billed like any reply, so counted here, once.
                window_metering = utils.merge_metering_data(
                    window_metering, utils.failure_metering(e)
                )
                if answered:
                    kept_reason = (
                        f"the reply to the validation re-prompt was unusable ({e})"
                    )
                    break
                # Only a reply of the wrong shape, or whose segments were all
                # rejected, is re-prompted.
                # An empty reply, one with no segments, and one cut off at
                # max_tokens are not: nothing in them says what to ask for, or
                # the re-prompt would be cut off the same way.
                if not isinstance(e, UnusableSegments) or not parse_retries:
                    raise utils.attach_failure_metering(e, window_metering)
                parse_retries -= 1
                logger.warning(
                    "Packet window %s: the model's reply for document %s held "
                    "no usable segment; re-prompting with the required keys.",
                    window_label,
                    document.id,
                )
                # Single-turn: the model never sees the reply that failed, so the
                # instruction states the contract rather than citing the reply.
                attempt_content = content + [
                    {
                        "text": (
                            f"Every segment must be a JSON object carrying each "
                            f"of these keys: {', '.join(e.required_keys)}. Its "
                            f"start page must not come after its end page, and "
                            f"both must fall within the {len(window_page_ids)} "
                            f"page(s) shown, numbered from 1. Reply with only the "
                            f"JSON object, in the format asked for above, with no "
                            f"other text before or after it."
                        )
                    }
                ]
                continue
            except Exception as e:
                from idp_common.utils.bedrock_utils import is_input_token_overflow

                if attempt == 0 or not is_input_token_overflow(e):
                    # Carries the usage of any reply already received, which
                    # the caller counts even though the window failed.
                    raise utils.attach_failure_metering(e, window_metering)
                # The re-prompt is longer than the first request, so it can be
                # the one that does not fit. Raising here would make the caller
                # split the window and drop this window's billed first attempt
                # from the metering; the first answer is in hand, so its invalid
                # segments get the fallback exactly as when retries run out.
                logger.warning(
                    "Packet window %s: the validation re-prompt exceeded the "
                    "model's input (%s); keeping the previous answer.",
                    window_label,
                    e,
                )
                break
            answered += 1
            window_metering = (
                attempt_metering
                if not window_metering
                else utils.merge_metering_data(window_metering, attempt_metering)
            )
            if not validates:
                return segments, window_metering
            invalid = [s for s in segments if s.doc_class not in self.valid_doc_types]
            if not invalid:
                return segments, window_metering
            bad = sorted({s.doc_class or "(empty)" for s in invalid})
            if attempt < max_retries:
                logger.warning(
                    "Packet window %s returned invalid class(es) %s (attempt %d/%d); "
                    "re-prompting with valid classes.",
                    window_label,
                    _logged_class_names(bad),
                    attempt + 1,
                    max_retries + 1,
                )
                attempt_content = content + [
                    {
                        "text": (
                            f"Your previous answer used the type(s) "
                            f"{', '.join(repr(b) for b in bad)}, which are not "
                            f"valid types. Every segment's type must be exactly "
                            f"one of: {', '.join(sorted(self.valid_doc_types))}. "
                            f"Reply with the same JSON format."
                        )
                    }
                ]
            attempt += 1

        fallback = self._fallback_class()
        if kept_reason:
            logger.error(
                "Packet window %s: %s after %d request(s); kept the previous answer "
                "and assigned fallback '%s' to its %d invalid segment(s).",
                window_label,
                kept_reason,
                requests,
                fallback,
                len(invalid),
            )
        else:
            logger.error(
                "Packet window %s still returned invalid class(es) after %d "
                "attempt(s); assigned fallback '%s' to %d segment(s).",
                window_label,
                answered,
                fallback,
                len(invalid),
            )
        for seg in invalid:
            # The fallback is not a prediction, so it carries no score.
            seg.doc_class = fallback
            seg.confidence = None
            seg.candidates = []
            seg.unscored_reply_pages = {}
        return segments, window_metering

    def _packet_schema_enforcement_request(
        self, config: Dict[str, Any]
    ) -> Dict[str, Any]:
        """The enforcement arguments for this packet call, or ``{}`` (#2041).

        ``{}`` under the default ``none``, and also when the configured mode
        cannot apply to the call's model, in which case the call runs as under
        ``none`` and the reason is logged.
        """
        mode = self._page_input().packet.schema_enforcement
        if mode == schema_enforcement.SCHEMA_ENFORCEMENT_NONE:
            return {}
        stage = config.get("stage", self.STAGE_CLASSIFICATION)
        require_class = stage != self.STAGE_SPLITTING
        # Required in the schema only when the prompt asks for it: a mode whose
        # prompt block is empty requests no confidence (see
        # compose_class_confidence_prompt), so requiring one would make the model
        # invent it. The splitting call reports no class and has no confidence.
        confidence_mode = "off"
        if require_class:
            confidence_cfg = _stage_llm(self.config.classification, stage).confidence
            if _class_confidence_block(confidence_cfg, packet=True):
                confidence_mode = confidence_cfg.mode
        request, skip = schema_enforcement.plan_request(
            mode,
            config["model_id"],
            # A forced class is written over every segment's type after the
            # reply, so the vocabulary still describes what the model may say.
            schema_enforcement.class_names_in_order(self.document_types),
            require_class=require_class,
            confidence_mode=confidence_mode,
        )
        if skip:
            # Once per model, mode, call and reason for the life of the container:
            # a remembered rejection would otherwise warn on every window call.
            key = (config["model_id"], mode, stage, skip)
            log = logger.warning if key not in _SCHEMA_SKIP_WARNED else logger.debug
            _SCHEMA_SKIP_WARNED.add(key)
            log(
                "Packet schema enforcement '%s' was not applied to the %s call; "
                "it runs as under 'none': %s",
                mode,
                stage,
                skip,
            )
        return request

    def _invoke_packet_request(
        self, content: List[Dict[str, Any]], config: Dict[str, Any]
    ) -> tuple[Dict[str, Any], Dict[str, Any]]:
        """Send one packet request, with schema enforcement when it applies.

        Returns ``(response_with_metering, enforcement)``, where
        ``enforcement`` is what the answered request actually carried (``{}``
        when it carried none).

        A ``ValidationException`` on an enforced request is retried once without
        the enforcement and remembered for the container, because Bedrock
        rejecting a schema must not fail a packet that would succeed under
        ``none``. A content-filter block, an input overflow and an image
        rejection are not retried: without the schema the request carries the
        same pages and is refused the same way, so they are raised as they are,
        for the window loop to handle exactly as it does today.
        """
        enforcement = self._packet_schema_enforcement_request(config)
        if not enforcement:
            return self._invoke_bedrock_model(content=content, config=config), {}
        try:
            return (
                self._invoke_bedrock_model(
                    content=content, config=config, enforcement=enforcement
                ),
                enforcement,
            )
        except ClientError as exc:
            from idp_common.utils.bedrock_utils import (
                is_content_filter_block,
                is_image_request_rejection,
                is_input_token_overflow,
            )

            code = exc.response.get("Error", {}).get("Code")
            if (
                code != "ValidationException"
                or is_content_filter_block(exc)
                or is_input_token_overflow(exc)
                or is_image_request_rejection(exc)
            ):
                raise
            message = str(exc.response.get("Error", {}).get("Message", ""))[:500]
            logger.warning(
                "Bedrock rejected packet schema enforcement '%s' for model %s (%s); "
                "retrying without it",
                schema_enforcement.requested_mode(enforcement),
                config["model_id"],
                message,
            )
            response = self._invoke_bedrock_model(content=content, config=config)
            # Remembered only once the retry succeeded, i.e. once the schema is
            # known to have been the cause.
            schema_enforcement.record_rejection(
                config["model_id"], enforcement, message
            )
            return response, {}

    def _run_packet_window_call(
        self,
        content: List[Dict[str, Any]],
        config: Dict[str, Any],
        document: Document,
        window_page_ids: List[str],
        forced_class: Optional[str],
    ) -> tuple[List[Segment], Dict[str, Any]]:
        """One packet request and its parse. Split out so validation can retry.

        Every failure after the call returned carries the call's metering
        (``utils.failure_metering``): a reply that is not JSON raises
        ``json.JSONDecodeError``, for the caller's re-prompt, and any other reply
        that cannot be used, including one cut off at ``max_tokens``, raises
        :class:`UnusablePacketReply`.
        """
        response_with_metering, enforcement = self._invoke_packet_request(
            content, config
        )

        response = response_with_metering["response"]
        window_metering = response_with_metering.get("metering", {})

        def unusable(message: str) -> BaseException:
            # The call was billed whatever its reply, so its usage travels with
            # the failure for the window loop to count (#2035).
            return utils.attach_failure_metering(
                UnusablePacketReply(message), window_metering
            )

        # Defensive: handle the case where the LLM returns an empty content array
        content_array = response["output"]["message"].get("content", [])
        if not content_array:
            logger.error(
                "LLM returned empty content array in packet classification response",
                extra={"response": response},
            )
            raise unusable("Packet classification failed: LLM returned empty response")

        # Reasoning models (Claude Sonnet 5 / 4.6+, extended thinking on) emit
        # reasoningContent block(s) before the answer text block, so content[0]
        # may not be the text. Concatenate all text blocks.
        classification_text = "".join(
            item["text"]
            for item in content_array
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        )

        # The splitting call is asked for ranges only — requiring a type here
        # would reject every segment it correctly returns.
        require_class = config.get("stage") != self.STAGE_SPLITTING

        # A schema-shaped answer (the forced tool's input, or a structured-outputs
        # reply that ended normally) is used as the parsed JSON directly. Anything
        # else, including a model that accepted the tool and answered in prose,
        # goes through the text parse below exactly as under `none`, and from
        # here on both are checked by the same shape, segment and coverage rules.
        structured = (
            schema_enforcement.structured_reply(response_with_metering, enforcement)
            if enforcement
            else None
        )
        if enforcement:
            logger.info(
                "Packet schema enforcement '%s': the reply %s",
                schema_enforcement.requested_mode(enforcement),
                "carried the schema-shaped answer"
                if structured is not None
                else "did not carry the schema-shaped answer; parsing its text",
            )

        try:
            if structured is not None:
                classification_data = structured
            else:
                classification_json = extract_json_from_text(classification_text)
                classification_data = json.loads(classification_json)
        except json.JSONDecodeError as e:
            from idp_common.utils.bedrock_utils import is_output_token_truncation

            if is_output_token_truncation(response_with_metering):
                # A re-prompt has the same max_tokens and would be cut off too.
                raise unusable(
                    f"Document {document.id}: the model's reply was cut off at "
                    f"max_tokens ({config.get('max_tokens')}) before its JSON was "
                    f"complete"
                ) from e
            raise utils.attach_failure_metering(e, window_metering)
        except (ValueError, RecursionError) as e:
            # Well-formed JSON the decoder still refuses: an integer longer than
            # sys.get_int_max_str_digits() (4300 by default) raises a plain
            # ValueError, and nesting deeper than the recursion limit raises
            # RecursionError, from the extractor or from json.loads. Either used
            # to fail the window unmetered and with no re-prompt. It is a slip in
            # the reply's format, so it gets the format re-prompt, unless the
            # reply was cut off, which a re-prompt would repeat. The message
            # names the limit, never the reply's text.
            from idp_common.utils.bedrock_utils import is_output_token_truncation

            if is_output_token_truncation(response_with_metering):
                raise unusable(
                    f"Document {document.id}: the model's reply was cut off at "
                    f"max_tokens ({config.get('max_tokens')}) before its JSON was "
                    f"complete"
                ) from e
            raise utils.attach_failure_metering(
                UnusableSegments(
                    f"The model's reply held JSON that could not be read "
                    f"({type(e).__name__}: {str(e)[:120]})",
                    required_keys=_required_segment_keys(require_class),
                ),
                window_metering,
            ) from e

        # JSON that is not an object holding a `segments` array (a bare array
        # in a code fence, a string, a number) used to raise AttributeError or
        # TypeError here and fail the window. It is the same slip as a reply
        # whose every segment is rejected, so it gets the same re-prompt. So is
        # an object with other keys and no `segments`: an unfenced bare array
        # arrives here as its first element, because extract_json_from_text
        # returns the first balanced `{...}` in the text.
        if isinstance(classification_data, dict):
            raw_segments = classification_data.get("segments")
            # A falsy value (null, [], {}, "", 0) or an empty object is "no
            # segments", below.
            wrong_shape = (
                bool(raw_segments) and not isinstance(raw_segments, list)
            ) or ("segments" not in classification_data and bool(classification_data))
        else:
            raw_segments, wrong_shape = None, True
        if wrong_shape:
            raise utils.attach_failure_metering(
                UnusableSegments(
                    f"The model's reply was JSON but not an object holding a "
                    f"segments array (top level: "
                    f"{type(classification_data).__name__}, segments: "
                    f"{type(raw_segments).__name__})",
                    required_keys=_required_segment_keys(require_class),
                ),
                window_metering,
            )

        if not raw_segments:
            raise unusable("No segments found in the classification result")

        if forced_class:
            # The document's NAME already asserts the class; the model was
            # invoked only for the segment RANGES (GitHub issue #705). Setting
            # the key unconditionally also rescues a segment whose type the
            # model omitted, which validation would otherwise drop along with
            # its boundary.
            for segment in raw_segments:
                if isinstance(segment, dict):
                    segment["type"] = forced_class

        segments = self._parse_model_segments(
            raw_segments,
            document,
            forced_class=forced_class,
            window_page_ids=window_page_ids,
            require_class=require_class,
        )
        if not segments:
            raise utils.attach_failure_metering(
                UnusableSegments(
                    "Every segment the model returned was unusable (see warnings "
                    "above)",
                    required_keys=_required_segment_keys(require_class),
                ),
                window_metering,
            )
        return segments, window_metering

    def holistic_classify_document(
        self, document: Document, forced_class: Optional[str] = None
    ) -> Document:
        """Deprecated alias for :meth:`packet_classify_document`.

        Kept because it is a public method name that notebooks and external
        callers use. "Holistic" named one specific combination — one call per
        packet, text only — and the combination is now two independent settings,
        so the name no longer describes anything in the configuration.
        """
        return self.packet_classify_document(document, forced_class=forced_class)

    def _format_boundary_hints(self, stage: str) -> str:
        """Render ``{BOUNDARY_HINTS}`` for the splitting call.

        Empty under the default ``boundary_hints: none``, and that is the point:
        a splitting call carrying no class vocabulary at all is the prefix saving
        split-then-classify exists for. ``class_names`` sends the **names
        only** — not the descriptions and not the few-shot examples, which are
        the bulk of the prefix — for the case where a boundary is marked by a
        form number or
        title the class names happen to mention.

        ⚠️ **Empty for every stage other than the splitting call, whatever the
        setting says**, which is why ``stage`` has no default: the block ends
        "do NOT report a type, only where each document starts and ends", and
        that is the one thing a combined or section classification call must do.
        The
        setting lives in the ``split_then_classify`` subtree and so is inert under
        ``strategy: combined`` — but the subtree is readable either way, so
        a combined prompt referencing ``{BOUNDARY_HINTS}`` used to be given
        the block from a subtree nothing else in that run reads.
        """
        if stage != self.STAGE_SPLITTING:
            return ""
        if (
            self.config.classification.split_then_classify.splitting.llm.boundary_hints
            != "class_names"
            or not self.document_types
        ):
            return ""
        names = ", ".join(dt.type_name for dt in self.document_types)
        return (
            "<document-type-hints>\n"
            "These are the kinds of document this packet may contain. They are "
            "a hint about what a document's opening page may be titled; do NOT "
            "report a type, only where each document starts and ends.\n"
            f"{names}\n"
            "</document-type-hints>"
        )

    def split_then_classify_document(
        self,
        document: Document,
        forced_class: Optional[str] = None,
        content_filter_fails_document: bool = False,
    ) -> Document:
        """Classify by finding boundaries first, then labeling each segment.

        Opt in with ``classification.strategy: split_then_classify``. The
        combined strategy stays the default.

        A combined call does two different jobs at once, and pays for it in
        two ways. **Every boundary decision carries the whole class vocabulary**
        — the class list, every description and every few-shot example — even
        though finding a boundary does not depend on any of it; at page
        granularity that prefix is paid N times. And **labeling scales with
        pages rather than documents**: a 40-page statement is labeled forty
        times to produce one answer.

        Split-then-classify separates them. The splitting call reuses the
        granularity, modality, windowing and context-page settings, with a prompt
        that asks only where documents start and returns segments with no class.
        Section classification makes one call per segment, carrying the
        vocabulary and the examples, over the pages
        ``split_then_classify.section_classification.pages`` selects.

        The two calls are metered separately, under ``Splitting`` and
        ``SectionClassification``, which is what makes "is this actually cheaper
        on my documents?" answerable from the cost table rather than from arithmetic.
        It also separates a wrong boundary from a wrong label, which one
        section-level outcome cannot.

        Args:
            document: Document object to classify
            forced_class: When set, section classification is **skipped
                entirely** — the class is already known from the document-name
                regex match, so there is nothing to label and the only
                question was where the documents start.

        Returns:
            Document: Updated Document object with classifications and sections
        """
        if not document.pages:
            logger.warning("Document has no pages to classify")
            return self._update_document_status(
                document,
                success=False,
                error_message="Document has no pages to classify",
            )

        # Identical reasoning to both combined paths: a predetermined class
        # still needs real boundaries unless sectionSplitting asks for none
        # (GitHub issues #686 and #705).
        if self._can_skip_backend_for_single_class(document):
            logger.info(
                f"Only one document class '{self.single_class_name}' is defined "
                f"and sectionSplitting needs no boundary detection. Classifying "
                f"all pages as this class without calling backend."
            )
            document = self._create_single_class_sections(document)
            return self._update_document_status(document)

        t0 = time.time()
        logger.info(
            "Classifying document with %d pages using split-then-classify "
            "(%s granularity)",
            len(document.pages),
            self.granularity,
        )

        # The splitting calls' usage, once they have all returned: a transient
        # failure in section classification raises it with its own (#2122).
        splitting_metering: Dict[str, Any] = {}
        try:
            # The page text, once something has read it: the packet verdict
            # reads every page, and the splitting call and section
            # classification are handed what it read instead of reading again.
            pages_content: Optional[Dict[str, str]] = None
            known = self._segments_from_document_shape(document)
            if known is not None:
                # The document's shape is asserted, so the splitting call has
                # nothing to find: under "one document" or "one per page" its
                # output would be discarded by section forming anyway. Section
                # classification still runs, once per known segment.
                logger.info(
                    "Skipping the splitting call: sectionSplitting is %r, which fixes "
                    "the segments (%d) without a model call.",
                    self._document_shape().sectionSplitting,
                    len(known),
                )
                segments, metering, errors = known, {}, []
            else:
                verdict, no_text_error, pages_content = (
                    self._packet_text_verdict(document)
                    if self.granularity == self.GRANULARITY_PACKET
                    else (self.PACKET_TEXT_SEND, None, None)
                )
                if verdict == self.PACKET_TEXT_BLANK:
                    _, section_images = self._resolve_modality(
                        stage=self.STAGE_SECTION_CLASSIFICATION
                    )
                    if not section_images:
                        return self._blank_packet_document(document, forced_class)
                    # Section classification would look at the page images, so
                    # labelling the pages without it would discard evidence the
                    # configuration asks for; but it needs segments, and the
                    # text-only splitting call has nothing to find them from.
                    verdict, no_text_error = (
                        self.PACKET_TEXT_REFUSE,
                        (
                            f"Packet classification has no text to classify: OCR "
                            f"(backend '{self.config.ocr.backend}') read all "
                            f"{len(document.pages)} pages as blank, and the splitting "
                            f"call is text-only, so it has nothing to find document "
                            f"boundaries from. Section classification sends page "
                            f"images, so the pages are not labelled without it. "
                            f"Enable images for the splitting call "
                            f"(classification.split_then_classify.splitting.llm."
                            f"modality.images), or turn them off for section "
                            f"classification to label blank pages 'unclassified'."
                        ),
                    )
                if verdict == self.PACKET_TEXT_REFUSE:
                    segments, metering, errors = [], {}, [str(no_text_error)]
                else:
                    segments, metering, errors = self._detect_boundaries(
                        document, pages_content
                    )
            splitting_metering = metering
            document.metering = utils.merge_metering_data(document.metering, metering)
            document.errors.extend(errors)

            if not segments:
                error_msg = "The splitting call produced no segments: " + (
                    "; ".join(errors) if errors else "the model returned none"
                )
                return self._update_document_status(
                    document, success=False, error_message=error_msg
                )

            logger.info(
                "The splitting call found %d segment(s) across %d pages",
                len(segments),
                len(document.pages),
            )

            unlabeled_pages: List[PageClassification] = []
            if forced_class:
                # The document's NAME asserts the class, so there is nothing for
                # section classification to decide. Skipping it is the whole
                # saving on this path: a name-matched 40-page packet costs its
                # splitting calls and no labeling calls at all.
                logger.info(
                    "Skipping section classification: the document name regex "
                    "already asserts the class '%s' for every segment.",
                    forced_class,
                )
                for segment in segments:
                    segment.doc_class = forced_class
                    segment.confidence = None
            else:
                segments, label_metering, label_errors, label_issues = (
                    self._classify_segments(
                        document,
                        segments,
                        content_filter_fails_document=content_filter_fails_document,
                        pages_content=pages_content,
                    )
                )
                document.metering = utils.merge_metering_data(
                    document.metering, label_metering
                )
                document.errors.extend(label_errors)
                # A segment whose labeling call failed, or returned no class with
                # class validation off, is labelled with the ``unclassified``
                # sentinel, so the segment, its section and its pages all read
                # ``unclassified`` and extraction reports "classification
                # determined no class". Left empty, it read as a class missing
                # from the configuration and pointed the operator at a config
                # edit that never happened (#1705). Those pages are recorded
                # below as ``classification_failed`` (error); a segment whose
                # class was replaced by the fallback is recorded as
                # ``classification_invalid_class_fallback`` (warning), as on the
                # page-level path, so the Sections panel says why either way.
                for index, segment in enumerate(segments):
                    issue = label_issues.get(index)
                    if not segment.doc_class:
                        segment.doc_class = UNCLASSIFIED_CLASS
                        issue = issue or {
                            "error": "the section classification call returned no class"
                        }
                    if not issue:
                        continue
                    unlabeled_pages.extend(
                        PageClassification(
                            page_id=page_id,
                            classification=DocumentClassification(
                                doc_type=segment.doc_class,
                                confidence=None,
                                metadata=dict(issue),
                            ),
                        )
                        for page_id in segment.page_ids
                    )

            document = self._sections_from_segments(document, segments)
            self._record_unclassified_page_issues(document, unlabeled_pages)
            self._record_filled_page_issues(document, segments)
            self._record_missing_confidence_issue(
                document,
                {
                    pid: cls
                    for seg in segments
                    for pid, cls in seg.unscored_reply_pages.items()
                },
                {str(pid): seg.doc_class for seg in segments for pid in seg.page_ids},
            )
            document = self._update_document_status(document)

            logger.info(
                "Document classified into %d sections using split-then-classify "
                "classification in %.2f seconds",
                len(document.sections),
                time.time() - t0,
            )

        except Exception as e:
            if is_transient_error(e):
                # Not marked FAILED: the step is retried, and the handler records
                # the attempt's usage without a failed status.
                reraise_if_transient(
                    e,
                    where="split-then-classify",
                    metering=utils.merge_metering_data(
                        copy.deepcopy(splitting_metering), utils.failure_metering(e)
                    ),
                )
            error_msg = f"Error in split-then-classify: {str(e)}"
            document = self._update_document_status(
                document, success=False, error_message=error_msg
            )
            raise

        return document

    def _segments_from_document_shape(
        self, document: Document
    ) -> Optional[List[Segment]]:
        """The segments a declared document shape fixes, or None to detect them.

        ``disabled`` is one segment over every page; ``page`` is one segment per
        page. ``llm_determined`` — the default — returns None, because there the
        boundaries are exactly what the splitting call exists to find.
        """
        splitting = self._document_shape().sectionSplitting.lower()
        if splitting not in ("disabled", "page"):
            return None
        page_ids = sorted(
            document.pages.keys(),
            key=lambda x: int(x) if x.isdigit() else float("inf"),
        )
        if splitting == "disabled":
            return [Segment(page_ids=page_ids)]
        return [Segment(page_ids=[page_id]) for page_id in page_ids]

    def _detect_boundaries(
        self, document: Document, pages_content: Optional[Dict[str, str]] = None
    ) -> tuple[List[Segment], Dict[str, Any], List[str]]:
        """The splitting call: find where each document starts, with no class
        vocabulary.

        Honours ``granularity``: a packet-granularity splitting call is one call
        (or one per window) asking for page ranges, and a page-granularity one
        is one call per page asking only ``start`` or ``continue``. The page
        form still makes N calls, but each one drops the class list, the
        descriptions and the few-shot examples, which is the dominant per-call
        cost at that granularity.

        ``pages_content`` is the page text the packet verdict read, passed on so
        the splitting call does not read it again; the page form ignores it.
        """
        if self.granularity == self.GRANULARITY_PACKET:
            # The caller has already asked _packet_text_verdict whether there is
            # text to send, and does not get here when there is none.
            return self._packet_segments(
                document, stage=self.STAGE_SPLITTING, pages_content=pages_content
            )
        return self._detect_page_boundaries(document)

    def _detect_page_boundaries(
        self, document: Document
    ) -> tuple[List[Segment], Dict[str, Any], List[str]]:
        """The splitting call at page granularity: one boundary-only call per page."""
        config = self._get_classification_config(self.STAGE_SPLITTING)
        send_text, send_images = self._resolve_modality(stage=self.STAGE_SPLITTING)
        context_size = self._page_input().page.contextPagesCount

        page_content_cache = self._preload_page_content(document, context_size)
        sorted_page_ids = sorted(
            document.pages.keys(),
            key=lambda x: int(x) if x.isdigit() else float("inf"),
        )

        verdicts: Dict[str, PageClassification] = {}
        metering: Dict[str, Any] = {}
        errors: List[str] = []
        lock = threading.Lock()

        def boundary_for(page_id: str) -> None:
            page = document.pages[page_id]
            text_content = None
            if page.parsed_text_uri and send_text:
                try:
                    text_content = s3.get_text_content(page.parsed_text_uri)
                except Exception as e:
                    logger.warning(
                        f"Failed to load text content for page {page_id}: {e}"
                    )
            image_content = None
            if page.image_uri and send_images:
                try:
                    image_content = image.prepare_image(
                        page.image_uri,
                        self._call().image.target_width,
                        self._call().image.target_height,
                    )
                except Exception as e:
                    logger.warning(f"Failed to load image for page {page_id}: {e}")

            if context_size > 0:
                context = self._get_context_for_page(
                    page_id, sorted_page_ids, page_content_cache, context_size
                )
                content = self._build_context_content(
                    task_prompt_template=config["task_prompt"],
                    document_text=self._build_text_with_context(
                        current_text=text_content or "",
                        before_texts=context["before_texts"],
                        after_texts=context["after_texts"],
                    ),
                    image_content=image_content,
                    before_images=context["before_images"],
                    after_images=context["after_images"],
                    stage=config["stage"],
                )
            else:
                content = self._build_content(
                    config["task_prompt"],
                    text_content or "",
                    # The splitting call sends no vocabulary unless
                    # boundary_hints asks for the names, so the class listing
                    # is deliberately empty here. Passing the stage is what
                    # actually enforces that — on this path and on the other
                    # two, which are shared with the combined call and section
                    # classification — so a splitting prompt referencing
                    # {CLASS_NAMES_AND_DESCRIPTIONS} or {FEW_SHOT_EXAMPLES} gets
                    # nothing rather than silently
                    # reintroducing the prefix.
                    "",
                    image_content,
                    stage=config["stage"],
                )

            result = self._invoke_bedrock_model(content=content, config=config)
            response = result["response"]
            content_array = response["output"]["message"].get("content", [])
            text = "".join(
                item["text"]
                for item in content_array
                if isinstance(item, dict) and isinstance(item.get("text"), str)
            )
            data, _ = extract_structured_data_from_text(text)
            boundary = "continue"
            reason = None
            if isinstance(data, dict):
                boundary = str(data.get("document_boundary", "continue")).lower()
                reason = data.get("boundary_reason")

            with lock:
                verdicts[page_id] = PageClassification(
                    page_id=page_id,
                    # The splitting call reports no class. The placeholder is
                    # not a classification: section classification overwrites
                    # it, and a segment whose
                    # labeling fails keeps it so the failure is visible rather
                    # than appearing as a confident class.
                    classification=DocumentClassification(
                        doc_type=UNCLASSIFIED_CLASS,
                        confidence=None,
                        metadata={"document_boundary": boundary},
                    ),
                )
                if reason:
                    document.pages[page_id].classification_reason = str(reason)
                document.pages[page_id].document_boundary = boundary
                metering.update(
                    utils.merge_metering_data(metering, result.get("metering", {}))
                )

        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            futures = {
                executor.submit(boundary_for, page_id): page_id
                for page_id in sorted_page_ids
            }
            transient = _TransientCallFailure(futures)
            for future in as_completed(futures):
                if future.cancelled():
                    continue
                page_id = futures[future]
                try:
                    future.result()
                except Exception as e:
                    if is_transient_error(e):
                        # Raised after the pool, so the step is retried (#2034).
                        transient.record(f"Splitting call for page {page_id}", e)
                        continue
                    error_msg = f"Splitting call failed for page {page_id}: {e}"
                    logger.error(error_msg)
                    with lock:
                        errors.append(error_msg)
                        # A reply withheld by stop reason was billed; its usage
                        # rides on the exception (empty for any other error).
                        metering.update(
                            utils.merge_metering_data(
                                metering, utils.failure_metering(e)
                            )
                        )
        transient.raise_first(metering)

        if not verdicts:
            return [], metering, errors

        segments = self._fold_page_verdicts_to_segments(
            [verdicts[pid] for pid in sorted_page_ids if pid in verdicts]
        )
        # The fold carries each page's class through, which for the splitting
        # call is the unclassified placeholder. Clear it so the segments really
        # are unlabeled: a Segment with doc_class set is one section
        # classification would be
        # entitled to leave alone.
        for segment in segments:
            segment.doc_class = None
            segment.confidence = None
        return segments, metering, errors

    def _classify_segments(
        self,
        document: Document,
        segments: List[Segment],
        content_filter_fails_document: bool = False,
        pages_content: Optional[Dict[str, str]] = None,
    ) -> tuple[List[Segment], Dict[str, Any], List[str], Dict[int, Dict[str, str]]]:
        """Section classification: one call per segment to decide its class.

        **Per segment, not per page** — the other half of the split-then-classify
        saving.
        Which pages represent the segment is ``labeling.pages``; the default
        ``first_k`` sends the opening two, because a document's identity is
        almost always on its opening pages while ``all`` makes labeling a long
        segment cost what page-level classification cost to classify it.

        A segment whose labeling call fails keeps ``doc_class = None`` and is
        recorded in the returned errors. It is **not** given a fallback class:
        the segment's boundaries are still good, and an invented class would
        propagate into extraction as though it had been decided. The caller
        labels the segment with the ``unclassified`` sentinel, which says no
        class was determined rather than naming one. The fourth return value maps
        a segment's index to what went wrong with its label — ``{"error": ...}``
        for a failed call, ``{"validation_error": ...}`` for a class outside the
        vocabulary replaced by the fallback — for the issue recorded on its
        section.

        A call that fails with a throttle or another transient error is not
        recorded that way. The calls not yet started are cancelled, and once the
        running ones finish the first transient failure is raised as
        ``TransientError``, so the classification step is retried (#2034). For
        the decision-model method only a failure its client reports as
        ``retry_later`` is transient; ``DecisionModelSectionLabeler`` raises those
        as ``TransientError``.

        ``pages_content`` is page text the caller already read (the packet
        verdict's); when it is not given, the text is read here.
        """
        config = self._get_classification_config(self.STAGE_SECTION_CLASSIFICATION)
        _, send_images = self._resolve_modality(stage=self.STAGE_SECTION_CLASSIFICATION)
        if pages_content is None:
            pages_content, _ = self._format_pages_with_coverage(document)
        section_cfg = (
            self.config.classification.split_then_classify.section_classification
        )
        # The non-LLM labelers share one contract (``label(...)`` returning the LLM
        # path's tuple, calling ``llm_label`` only for a low-confidence answer), so
        # one variable carries whichever the method selects.
        decision_labeler: Optional[Any] = None
        if section_cfg.method == "decision_model":
            decision_labeler = DecisionModelSectionLabeler(self, section_cfg)
        elif section_cfg.method == "embeddings":
            decision_labeler = EmbeddingSectionLabeler(self, section_cfg)
        # Checked once, before the pool: a refusal inside a segment's call would be
        # recorded as that segment's failure and the document would carry on with
        # every section unclassified. Only when the prompt can be sent: the
        # decision-model method calls the LLM only for ``on_low_confidence: llm``.
        if section_prompt_can_be_sent(
            section_cfg.method, section_cfg.low_confidence.on_low_confidence
        ):
            self._check_image_placeholder(
                config["task_prompt"], self.STAGE_SECTION_CLASSIFICATION
            )

        metering: Dict[str, Any] = {}
        errors: List[str] = []
        issues: Dict[int, Dict[str, str]] = {}
        lock = threading.Lock()

        # Segments whose LLM labelling reply carried no usable confidence
        # although one was asked for. Recorded where the reply is read, because
        # a decision-model label that did not escalate is unscored by design.
        llm_unscored: Set[int] = set()
        requested = self._class_confidence_requested(self.STAGE_SECTION_CLASSIFICATION)

        def llm_label(index: int, page_ids: List[str]):
            result = _llm_label(index, page_ids)
            # (doc_type, confidence, candidates, reason, metering, invalid)
            if requested and result[1] is None and not result[5]:
                with lock:
                    llm_unscored.add(index)
            return result

        def _llm_label(index: int, page_ids: List[str]):
            segment = segments[index]
            paged_text = self._format_paged_text(pages_content, page_ids)
            page_images = (
                self._load_packet_page_images(
                    document, page_ids, stage=self.STAGE_SECTION_CLASSIFICATION
                )
                if send_images
                else []
            )
            content = self._with_attribute_block(
                self._build_packet_content(
                    config["task_prompt"],
                    paged_text,
                    page_images,
                    stage=config["stage"],
                ),
                document.attributes,
                config["stage"],
            )
            return self._invoke_with_class_validation(
                content=content,
                config=config,
                label=f"segment {index + 1} (pages {segment.start_page}-{segment.end_page})",
            )

        def label(index: int) -> None:
            segment = segments[index]
            page_ids = self._section_classification_pages(segment)
            if decision_labeler is not None:
                doc_type, confidence, candidates, reason, call_metering, invalid = (
                    decision_labeler.label(
                        document,
                        pages_content,
                        page_ids,
                        label=f"segment {index + 1} (pages {segment.start_page}-{segment.end_page})",
                        llm_label=lambda: llm_label(index, page_ids),
                    )
                )
            else:
                doc_type, confidence, candidates, reason, call_metering, invalid = (
                    llm_label(index, page_ids)
                )

            with lock:
                segment.doc_class = doc_type
                segment.confidence = confidence
                segment.unscored_reply_pages = (
                    {pid: str(doc_type) for pid in segment.page_ids}
                    if index in llm_unscored
                    and doc_type
                    and doc_type != UNCLASSIFIED_CLASS
                    and confidence is None
                    and not invalid
                    else {}
                )
                if invalid:
                    issues[index] = {"validation_error": invalid}
                metering.update(utils.merge_metering_data(metering, call_metering))
                for page_id in segment.page_ids:
                    if page_id not in document.pages:
                        continue
                    if reason:
                        document.pages[page_id].classification_reason = str(reason)
                    if candidates:
                        document.pages[page_id].classification_candidates = candidates

        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            futures = {
                executor.submit(label, index): index for index in range(len(segments))
            }
            transient = _TransientCallFailure(futures)
            for future in as_completed(futures):
                if future.cancelled():
                    continue
                index = futures[future]
                try:
                    future.result()
                except Exception as e:
                    segment = segments[index]
                    where = (
                        f"Section classification of segment {index + 1} "
                        f"(pages {segment.start_page}-{segment.end_page})"
                    )
                    # A decision-model error reaching here is one its client did not
                    # report as retry_later (the labeler raises those as
                    # TransientError), and is_transient_error takes the client's
                    # verdict rather than its cause chain, as the assessment step
                    # does (#2112).
                    if is_transient_error(e):
                        # Raised after the pool, so the step is retried (#2034).
                        transient.record(where, e)
                        continue
                    if (
                        _is_content_filter_block(e)
                        and not content_filter_fails_document
                    ):
                        # The segment is labelled unclassified with an
                        # error-severity classification_failed issue, as a
                        # failed call is, but the document is not failed: the
                        # other segments' classes stand, and a retry would send
                        # the same pages to the same filter.
                        logger.error(
                            "%s was withheld by a content filter; labelling the "
                            "segment '%s': %s",
                            where,
                            UNCLASSIFIED_CLASS,
                            e,
                        )
                        with lock:
                            issues[index] = {
                                "error": f"{where}: {_content_filter_detail(e)}"
                            }
                            # A reply withheld by stop reason was billed.
                            metering.update(
                                utils.merge_metering_data(
                                    metering, utils.failure_metering(e)
                                )
                            )
                        continue
                    error_msg = (
                        f"Section classification failed for segment {index + 1} "
                        f"(pages {segment.start_page}-{segment.end_page}): {e}"
                    )
                    logger.error(error_msg)
                    with lock:
                        errors.append(error_msg)
                        issues[index] = {"error": error_msg}
        # Calls no section's result carries (the embeddings method's references,
        # and the embedding calls of a section that then failed) are collected
        # here, after every section has finished or failed, so a failed or retried
        # section cannot take their cost with it.
        take_shared = getattr(decision_labeler, "take_unreported_metering", None)
        if take_shared is not None:
            metering = utils.merge_metering_data(metering, take_shared())
        transient.raise_first(metering)

        logger.info(
            "Section classification labeled %d/%d segment(s)",
            sum(1 for s in segments if s.doc_class),
            len(segments),
        )
        return segments, metering, errors, issues

    def _section_classification_pages(self, segment: Segment) -> List[str]:
        """Which of a segment's pages section classification sends, per
        ``labeling.pages``."""
        labeling = self.config.classification.split_then_classify.section_classification
        if labeling.pages == "all":
            return list(segment.page_ids)
        # A page the splitting call placed in no segment is not one of the
        # segment's opening pages by the model's account, so it does not stand
        # for the segment's class: a cover or separator sheet left out of every
        # range would otherwise decide it (#2037).
        page_ids = [
            pid for pid in segment.page_ids if pid not in segment.filled_page_ids
        ] or list(segment.page_ids)
        if labeling.pages == "first":
            return page_ids[:1]
        return page_ids[: max(1, labeling.k)]

    def _invoke_with_class_validation(
        self,
        content: List[Dict[str, Any]],
        config: Dict[str, Any],
        label: str,
    ) -> tuple[
        str,
        Optional[float],
        List[Dict[str, Any]],
        Optional[str],
        Dict[str, Any],
        Optional[str],
    ]:
        """Invoke one labeling call, re-prompting on an out-of-vocabulary class.

        Same contract as the page-level validation loop — ``enforceValidClasses``,
        ``maxValidationRetries`` and ``invalidClassFallback`` all apply, because
        a class outside the vocabulary is exactly as wrong whether a page or a
        segment produced it. The last value is the validation error when the
        fallback class was assigned, and None when the model's class was kept.
        """
        enforce = self._class_validation_enforced()
        max_retries = self._class_validation_retries() if enforce else 0

        attempt_content = content
        metering: Dict[str, Any] = {}
        doc_type = ""
        confidence: Optional[float] = None
        candidates: List[Dict[str, Any]] = []
        reason: Optional[str] = None
        logged_error = ""
        validation_error: Optional[str] = None

        for attempt in range(max_retries + 1):
            result = self._invoke_bedrock_model(content=attempt_content, config=config)
            metering = (
                result.get("metering", {})
                if not metering
                else utils.merge_metering_data(metering, result.get("metering", {}))
            )

            content_array = result["response"]["output"]["message"].get("content", [])
            if not content_array:
                raise ValueError(
                    f"Section classification failed for {label}: LLM returned empty response"
                )
            text = "".join(
                item["text"]
                for item in content_array
                if isinstance(item, dict) and isinstance(item.get("text"), str)
            )

            # Reset per attempt so a retry's values never leak from the
            # rejected attempt: the confidence reported for a class we threw
            # away does not apply to the new one.
            confidence = None
            candidates = []
            reason = None

            data, _ = extract_structured_data_from_text(text)
            if isinstance(data, dict):
                doc_type = str(data.get("class", "") or "")
                reason = data.get("classification_reason")
                confidence, candidates = resolve_class_and_confidence(
                    reported_class=doc_type,
                    reported_confidence=data.get("confidence"),
                    reported_candidates=data.get("candidates"),
                    valid_classes=self.valid_doc_types,
                )
            else:
                doc_type = ""

            if not enforce or doc_type in self.valid_doc_types:
                return doc_type, confidence, candidates, reason, metering, None

            validation_error = (
                f"Model returned invalid class '{doc_type or '(empty)'}' for {label}"
            )
            # Logged with the class cut; the returned error keeps it whole.
            logged_error = (
                f"Model returned invalid class "
                f"{utils.logged_reply_value(doc_type or '(empty)')} for {label}"
            )
            if attempt < max_retries:
                logger.warning(
                    "%s (attempt %d/%d); re-prompting with valid classes.",
                    logged_error,
                    attempt + 1,
                    max_retries + 1,
                )
                attempt_content = content + [
                    {
                        "text": (
                            f"Your previous answer used the type "
                            f"'{doc_type or '(empty)'}', which is not one of the "
                            f"valid types. Choose exactly one of: "
                            f"{', '.join(sorted(self.valid_doc_types))}. Reply "
                            f"with the same JSON format."
                        )
                    }
                ]

        fallback = self._fallback_class()
        logger.error(
            "%s after %d attempt(s); assigned fallback '%s'.",
            logged_error,
            max_retries + 1,
            fallback,
        )
        # The fallback is not a prediction, so it carries no score.
        return fallback, None, [], reason, metering, validation_error
