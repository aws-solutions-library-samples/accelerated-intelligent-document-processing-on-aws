# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Recognise and repair a degenerate page from the Bedrock (LLM) OCR backend.

An LLM asked to transcribe a page can fall into a loop: it emits the first few
characters of the page and then repeats one token until the output cap stops it.
The case that motivated this module is a bank-statement page whose Nova 2 Lite
transcription was a table header followed by 959,424 spaces: 17 non-space
characters in 959,450, produced by a call that ran to its 10,000-token output cap.
The page completed, and nothing in the pipeline looked at it again, so the spaces
became classification and extraction input (about six times the tokens of the
clean page) and in two of three runs split the document into two sections.

Three signals are checked, each against a limit in ``ocr.degenerate_page`` (see
``DegeneratePageConfig`` in ``idp_common.config.models``):

``whitespace_run``
    One run of whitespace longer than ``max_whitespace_run`` characters. The
    widest run measured on real pages from every backend is under 300, because a
    run of spaces is layout and a line of a page is only so wide.
``low_text_density``
    A long page (at least ``min_chars``) whose non-whitespace share is below
    ``min_non_whitespace_ratio``. Catches a whitespace runaway that is spread
    over many short runs (spaces and newlines alternating), which the first
    signal misses. Measured real pages sit at 0.28 or above.
``repetition``
    A long page that compresses by more than ``max_compression_ratio`` **and**
    whose call stopped on the output cap. Real pages measure under 10. The cap
    condition is what keeps a legitimately repetitive page (a blank ledger of
    identical empty rows) from being flagged: such a page ends on its own,
    whereas a loop runs until it is stopped. A response that reports no stop
    reason (a LambdaHook that omits it) is therefore never judged on this signal.

Every check is linear in the length of the text. That matters here more than
anywhere: the page this exists for is a megabyte of spaces, and a regular
expression with a bounded repeat over a whitespace class backtracks
quadratically on exactly that input.

The repair, :func:`collapse_runaway_whitespace`, replaces each over-long run of
whitespace with a single separator and touches nothing else, so it can never
remove a character of real text. A repetition loop is reported but not edited,
because which repeats are real cannot be decided from the text.
"""

from __future__ import annotations

import re
import zlib
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from idp_common.utils.bedrock_utils import OUTPUT_TRUNCATION_STOP_REASONS

#: Whitespace, found in one linear pass. The run length is compared in Python
#: rather than written into the pattern as ``\s{N,}``, which re-scans every
#: shorter run from each of its positions.
_WHITESPACE_RUN = re.compile(r"\s+")

#: The document-level processing-issue code (severity ``warning``) for a page
#: kept degenerate. Written as a literal at the ``ProcessingIssue`` call in
#: ``OcrService._degenerate_page_issue``, where the issue-code gates read it.
ISSUE_CODE = "ocr_page_degenerate"


@dataclass(frozen=True)
class DegeneratePageLimits:
    """The limits the checks apply. Defaults match ``DegeneratePageConfig``."""

    enabled: bool = True
    retry: bool = True
    retry_temperature: float = 0.5
    retry_top_p: float = 0.9
    max_whitespace_run: int = 1000
    min_chars: int = 10000
    min_non_whitespace_ratio: float = 0.05
    max_compression_ratio: float = 50.0

    @classmethod
    def from_config(cls, config: Any) -> "DegeneratePageLimits":
        """Build from an ``OCRConfig.degenerate_page`` model (or None)."""
        if config is None:
            return cls()
        return cls(
            enabled=bool(config.enabled),
            retry=bool(config.retry),
            retry_temperature=float(config.retry_temperature),
            retry_top_p=float(config.retry_top_p),
            max_whitespace_run=int(config.max_whitespace_run),
            min_chars=int(config.min_chars),
            min_non_whitespace_ratio=float(config.min_non_whitespace_ratio),
            max_compression_ratio=float(config.max_compression_ratio),
        )


@dataclass(frozen=True)
class PageTextAssessment:
    """What the checks measured on one page's text, and which limits it broke."""

    chars: int
    non_whitespace_chars: int
    longest_whitespace_run: int
    compression_ratio: float
    stop_reason: Optional[str]
    reasons: Tuple[str, ...] = field(default_factory=tuple)

    @property
    def degenerate(self) -> bool:
        return bool(self.reasons)

    def to_details(self) -> Dict[str, Any]:
        return {
            "reasons": list(self.reasons),
            "chars": self.chars,
            "non_whitespace_chars": self.non_whitespace_chars,
            "longest_whitespace_run": self.longest_whitespace_run,
            "compression_ratio": round(self.compression_ratio, 1),
            "stop_reason": self.stop_reason,
        }


def _whitespace_runs(text: str) -> Iterable[re.Match[str]]:
    return _WHITESPACE_RUN.finditer(text)


def assess_page_text(
    text: str,
    limits: DegeneratePageLimits,
    stop_reason: Optional[str] = None,
) -> PageTextAssessment:
    """Measure ``text`` and return which degenerate-page limits it breaks."""
    chars = len(text)
    longest = 0
    whitespace = 0
    for match in _whitespace_runs(text):
        n = match.end() - match.start()
        whitespace += n
        if n > longest:
            longest = n
    non_ws = chars - whitespace

    ratio = 0.0
    reasons: List[str] = []
    if longest > limits.max_whitespace_run:
        reasons.append("whitespace_run")
    if chars >= limits.min_chars:
        if non_ws / chars < limits.min_non_whitespace_ratio:
            reasons.append("low_text_density")
        encoded = text.encode("utf-8")
        ratio = len(encoded) / max(1, len(zlib.compress(encoded, 6)))
        if (
            ratio > limits.max_compression_ratio
            and stop_reason in OUTPUT_TRUNCATION_STOP_REASONS
            and not reasons
        ):
            # Only when no whitespace signal already explains the page: a
            # megabyte of spaces compresses enormously too, and calling that
            # "repetition" would describe it wrongly and suggest that real
            # text might be lost to the repair, which it is not.
            reasons.append("repetition")

    return PageTextAssessment(
        chars=chars,
        non_whitespace_chars=non_ws,
        longest_whitespace_run=longest,
        compression_ratio=ratio,
        stop_reason=stop_reason,
        reasons=tuple(reasons),
    )


def collapse_runaway_whitespace(text: str, limits: DegeneratePageLimits) -> str:
    """Replace every whitespace run longer than the limit with one separator.

    A run that contains a line break becomes ``"\\n"`` and any other becomes a
    single space, so the words either side stay separated exactly as they were
    and no non-whitespace character is removed or reordered. Runs within the
    limit (real layout) are kept byte for byte.
    """
    limit = limits.max_whitespace_run
    parts: List[str] = []
    last = 0
    for match in _whitespace_runs(text):
        start, end = match.start(), match.end()
        if end - start <= limit:
            continue
        parts.append(text[last:start])
        parts.append("\n" if "\n" in match.group() else " ")
        last = end
    if not parts:
        return text
    parts.append(text[last:])
    return "".join(parts)


def stop_reason_of(response_with_metering: Dict[str, Any]) -> Optional[str]:
    """The stop reason of an ``invoke_model`` result, when the response has one."""
    response = response_with_metering.get("response")
    if isinstance(response, dict):
        reason = response.get("stopReason")
        if isinstance(reason, str):
            return reason
    return None
