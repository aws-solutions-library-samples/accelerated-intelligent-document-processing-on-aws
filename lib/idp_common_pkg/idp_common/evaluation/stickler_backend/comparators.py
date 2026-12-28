# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""IDP's LLM and semantic comparators + Stickler registry integration.

Owns three things:

1. ``LLMComparator`` — IDP's Bedrock-backed semantic comparator, wired into
   Stickler's ``BaseComparator`` protocol. Kept in-tree (not upstream's
   strands-based version) so ``idp_common.bedrock`` retry / throttling /
   cost-metering / GovCloud-endpoint / robust-JSON-parsing behavior applies.
2. ``IDPSemanticComparator`` — Stickler's ``SemanticComparator`` with its
   embedding function replaced by one that embeds each distinct value once per
   evaluation (``cache_evaluation_embeddings()``) through ``idp_common.bedrock``,
   and meters the calls.
3. ``register_idp_comparators()`` — idempotent registration of both with
   Stickler's global registry (via the public API, not the private
   ``_registry`` dict). Called by ``EvaluationService`` initialization.

The names ``IDPLLMComparator`` and ``IDPSemanticComparator`` are distinct from
Stickler's own ``LLMComparator`` and ``SemanticComparator`` so we never need to
overwrite an existing entry — Stickler's registry raises on duplicates.
"""

import inspect
import json
import logging
import math
import re
import threading
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, List, Optional, Tuple

from idp_common.config.models import (
    EvaluationLLMMethodConfig,
    _parse_optional_max_tokens,
    regional_field_default,
)
from idp_common.evaluation.contract import _is_match_true
from idp_common.utils.transient_errors import (
    is_transient_error,
    reraise_if_transient,
)

logger = logging.getLogger(__name__)


# The comparator's fallbacks for a config that omits a setting are the
# `evaluation.llm_method` field defaults, read from the model rather than
# spelled out here, so this module cannot drift from what a resolved
# configuration carries (which base-evaluation.yaml also ships, and
# tests/unit/config/test_system_defaults_value_parity.py pins). The model is the
# US id, translated for the stack's Region where it is used, as an absent
# `evaluation.llm_method.model` key is.
_LLM_METHOD_FIELDS = EvaluationLLMMethodConfig.model_fields
_DEFAULT_MODEL: str = _LLM_METHOD_FIELDS["model"].default
_DEFAULT_SYSTEM_PROMPT: str = _LLM_METHOD_FIELDS["system_prompt"].default
_DEFAULT_TASK_PROMPT: str = _LLM_METHOD_FIELDS["task_prompt"].default
_DEFAULT_TEMPERATURE: float = _LLM_METHOD_FIELDS["temperature"].default
_DEFAULT_TOP_K: float = _LLM_METHOD_FIELDS["top_k"].default
_DEFAULT_TOP_P: float = _LLM_METHOD_FIELDS["top_p"].default
_DEFAULT_MAX_TOKENS: Optional[int] = _LLM_METHOD_FIELDS["max_tokens"].default
_DEFAULT_REASONING_EFFORT: str = _LLM_METHOD_FIELDS["reasoning_effort"].default

#: Stands for "no max_tokens was given", which is not the same as an empty one.
_NO_MAX_TOKENS_ARG: Any = object()


def _resolve_max_tokens(value: Any) -> Optional[int]:
    """``max_tokens`` as the comparison call sends it.

    An absent setting takes the ``evaluation.llm_method`` default (10000). A
    setting that is present but ``None``, empty or 0 means "unset", which the
    Bedrock client turns into the model's maximum output, exactly as the config
    model and the classification and OCR calls read it. The two must stay apart:
    a resolved configuration reaches this module through ``model_dump()``, which
    turns an explicit ``max_tokens: ""`` into ``None``, so substituting the
    default for ``None`` would make an empty setting mean 10000 here and the
    model's maximum everywhere else.
    """
    if value is _NO_MAX_TOKENS_ARG:
        return _DEFAULT_MAX_TOKENS
    return _parse_optional_max_tokens(value)


def _refuse_empty_prompts(system_prompt: Any, task_prompt: Any) -> None:
    """Refuse a prompt that is present but empty.

    An absent prompt falls back to the shipped default; an empty one is an
    explicit setting with nothing in it, and is refused rather than sent. That
    follows summarization, and classification's combined page prompt: these
    prompts have always shipped, so an empty one is a broken configuration
    rather than a stored profile predating the setting (the case classification
    falls back for).
    """
    for key, value in (("system_prompt", system_prompt), ("task_prompt", task_prompt)):
        if value is not None and not value:
            raise ValueError(
                f"evaluation.llm_method.{key} is empty; set a prompt or remove the "
                "key to use the default"
            )


# The metering context every evaluation Bedrock call is recorded under, so its
# keys read ``Evaluation/bedrock/<model>`` beside the processing steps' keys.
EVALUATION_METERING_CONTEXT = "Evaluation"


class ModelCallFailed(RuntimeError):
    """An evaluation model call was denied in a profile that uses a LambdaHook.

    In such a profile direct model calls may be denied by policy, so a denied
    call is a coverage gap, not a comparison result. Raised in
    place of the LLM judge's score of 0.0 and of the SEMANTIC comparator's
    fallback to string equality; ``EvaluationService`` records it as a failed
    section evaluation (``failure_type: model_call_failed``).
    """


#: Whether a failed evaluation model call raises ``ModelCallFailed`` rather than
#: scoring 0.0 or falling back. Set per document by ``EvaluationService`` from
#: ``lambda_hook_coverage.profile_uses_lambda_hook``; False everywhere else, so a
#: profile with no hookable setting on ``LambdaHook`` keeps the old behaviour.
_MODEL_CALL_ERRORS_SURFACE: ContextVar[bool] = ContextVar(
    "idp_evaluation_model_call_errors_surface", default=False
)


@contextmanager
def surface_model_call_errors(enabled: bool) -> Iterator[None]:
    """Make a failed evaluation model call raise ``ModelCallFailed`` inside.

    Like the metering scope, it reaches a thread-pool worker only through
    ``contextvars.copy_context().run``.
    """
    token = _MODEL_CALL_ERRORS_SURFACE.set(bool(enabled))
    try:
        yield
    finally:
        _MODEL_CALL_ERRORS_SURFACE.reset(token)


def _denied_request(exc: BaseException) -> BaseException | None:
    """The denied request ``exc`` is, or was raised from, or None.

    A denial is a ``ClientError`` whose code names access denial
    (``AccessDeniedException``, ``AccessDenied``) or whose HTTP status is 403
    (which also covers an unrecognised or badly signed client, refused as well):
    what a direct model call returns where policy permits only the hook, and what
    the Lambda ``Invoke`` returns when the caller may not invoke the hook. The
    chain is followed through ``__cause__``, and through ``__context__`` only
    where it was not suppressed.
    """
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        response = getattr(current, "response", None)
        if isinstance(response, dict):
            code = str((response.get("Error") or {}).get("Code") or "")
            status = (response.get("ResponseMetadata") or {}).get("HTTPStatusCode")
            if "AccessDenied" in code or status == 403:
                return current
        current = current.__cause__ or (
            None if current.__suppress_context__ else current.__context__
        )
    return None


def _as_model_call_failure(exc: BaseException, what: str) -> BaseException:
    """``exc``, or a ``ModelCallFailed`` for it when a denial must surface.

    Only a denied request is converted, and only inside
    ``surface_model_call_errors``: any other failure (a validation error, a
    failing hook, a throttle) keeps the handling it had before.
    """
    if not _MODEL_CALL_ERRORS_SURFACE.get() or isinstance(exc, ModelCallFailed):
        return exc
    denied = _denied_request(exc)
    if denied is None:
        return exc
    if getattr(denied, "operation_name", None) == "Invoke":
        return ModelCallFailed(
            f"{what} could not invoke the LambdaHook function "
            f"(lambda:InvokeFunction was denied): {type(exc).__name__}: {exc}"
        )
    return ModelCallFailed(f"{what} was denied: {type(exc).__name__}: {exc}")


class _MeteringCollector:
    """Thread-safe sum of the metering of the evaluation calls made in one scope."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._metering: Dict[str, Any] = {}

    def add(self, metering: Any) -> None:
        if not isinstance(metering, dict) or not metering:
            return
        from idp_common.utils.metering import merge_metering_data

        with self._lock:
            self._metering = merge_metering_data(self._metering, metering)

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {k: dict(v) for k, v in self._metering.items()}


# The collector for the evaluation in progress. Comparator instances are cached
# per (model, field) across documents for the life of a warm container, and
# Stickler's comparator protocol carries nothing per document, so the document a
# call belongs to cannot travel with the comparator; it travels in the context
# instead. A ContextVar does not cross into a ThreadPoolExecutor worker by
# itself: a fan-out site that runs comparisons must submit through
# ``contextvars.copy_context().run`` (EvaluationService.evaluate_document does),
# or its calls go unrecorded.
_ACTIVE_METERING: ContextVar[Optional[_MeteringCollector]] = ContextVar(
    "idp_evaluation_metering", default=None
)


@contextmanager
def collect_evaluation_metering() -> Iterator[_MeteringCollector]:
    """Collect the metering of every ``compare_llm`` Bedrock call made inside.

    Yields the collector; read ``snapshot()`` once the block's work is done.
    Calls made outside any such block are billed as before and recorded nowhere.
    """
    collector = _MeteringCollector()
    token = _ACTIVE_METERING.set(collector)
    try:
        yield collector
    finally:
        _ACTIVE_METERING.reset(token)


def _record_metering(response: Any) -> None:
    collector = _ACTIVE_METERING.get()
    if collector is not None and isinstance(response, dict):
        collector.add(response.get("metering"))


# Cap on a comparator instance's memo table. Instances are cached per
# (model, field) for the life of a warm Lambda container, so an unbounded dict
# would grow with every distinct value pair the container ever sees. Well above
# the distinct pairs any single document produces, so the cache still does its
# job within a document.
_VERDICT_CACHE_MAX = 10_000


# Prefixes matching every error-path ``reason`` string ``compare_llm``
# emits (the four ``error_msg = ...`` assignments in it below).
# ``LLMComparator._compare`` skips caching any verdict whose reason starts with
# one of these, so a failed judge call never fixes the (v1, v2) pair at 0.0 for
# the warm container's lifetime. A transient failure (a throttle past the
# client's retries, a bare HTTP 5xx, a read timeout) does not reach this check
# at all: ``compare_llm`` raises it as ``TransientError`` (#2049). Update this
# tuple if a new ``error_msg`` shape is added in compare_llm.
_ERROR_REASON_PREFIXES = (
    "Task prompt formatting error",
    "Error parsing LLM response as JSON",
    "Unexpected error processing LLM response",
    "Error in LLM evaluation for ",
)


def _trivially_equal(a: str, b: str) -> bool:
    """True when two rendered values differ only by case or whitespace.

    Used to skip the LLM round trip for values a semantic judge could only ever
    call a match. Intentionally narrow — it folds case and collapses whitespace
    and nothing else, so every judgement that needs actual reasoning (formatting,
    abbreviation, word order, synonymy) still reaches the model.
    """
    return " ".join(a.split()).casefold() == " ".join(b.split()).casefold()


def _cache_key(value1: Any, value2: Any) -> Tuple[str, str]:
    """Build a stable cache key for a (value1, value2) pair.

    Uses ``json.dumps(sort_keys=True, default=str)`` so semantically-
    identical dicts hash to the same key regardless of insertion order
    (dict repr reflects insertion order in Py3.7+, which would cause
    cache misses precisely where Hungarian matching for structured
    lists needs hits). Non-JSON-serializable values fall through
    ``default=str`` to their string form; the pair still keys stably.
    """
    return (
        json.dumps(value1, sort_keys=True, default=str),
        json.dumps(value2, sort_keys=True, default=str),
    )


# Check if Stickler is available
try:
    from stickler.comparators.semantic import (
        SemanticComparator as SticklerSemanticComparator,
    )
    from stickler.structured_object_evaluator.models.comparator_registry import (
        BaseComparator as SticklerBaseComparator,
    )

    STICKLER_AVAILABLE = True
    BaseComparator = SticklerBaseComparator  # type: ignore[misc, assignment]
except ImportError:
    STICKLER_AVAILABLE = False

    # Create a placeholder base class if Stickler is not available
    class BaseComparator:  # type: ignore
        """Placeholder BaseComparator base class."""

        pass

    SticklerSemanticComparator = BaseComparator  # type: ignore[misc, assignment]


class LLMComparator(BaseComparator):
    """
    Stickler comparator that uses LLM-based semantic evaluation.

    This comparator wraps the existing IDP LLM comparison logic,
    allowing it to be used within the Stickler evaluation framework.
    """

    def __init__(
        self,
        model: Optional[str] = None,
        temperature: Optional[float] = None,
        top_k: Optional[int] = None,
        top_p: Optional[float] = None,
        max_tokens: Any = _NO_MAX_TOKENS_ARG,
        reasoning_effort: Optional[str] = None,
        system_prompt: Optional[str] = None,
        task_prompt: Optional[str] = None,
        threshold: Optional[float] = None,
        model_lambda_hook_arn: Optional[str] = None,
        document_class: Optional[str] = None,
        attribute_name: Optional[str] = None,
        attribute_description: Optional[str] = None,
        **kwargs,
    ):
        """
        Initialize the LLM comparator.

        All parameters come per-instance via Stickler's per-field
        ``x-aws-stickler-comparator-config`` channel — the caller
        (``SticklerConfigMapper``) surfaces ``evaluation.llm_method`` from IDP
        config as this config dict. Two ``EvaluationService`` instances in the
        same process can therefore use different LLM configs; there is no
        module-level state.

        Args:
            model: Bedrock model ID to use for evaluation
            temperature: Temperature for LLM generation (0.0-1.0)
            top_k: Top-k sampling parameter
            top_p: Top-p (nucleus) sampling parameter
            max_tokens: Maximum tokens for LLM response. Not given, it takes the
                ``evaluation.llm_method`` default (10000); ``None`` (or an empty
                string) requests the model's maximum output, as everywhere else.
            reasoning_effort: Reasoning effort, forwarded to the Bedrock client,
                which sends it only to a model with an effort control and drops
                it for the rest (Nova, Sonnet 4.5, Haiku 4.5). ``None`` or an
                empty string takes the ``evaluation.llm_method`` default
                (``medium``), which every stored profile holds.
            system_prompt: Custom system prompt for LLM
            task_prompt: Custom task prompt template for LLM
            threshold: Minimum score to consider a match (0.0-1.0)
            model_lambda_hook_arn: Lambda function the judge call is sent to
                when ``model`` is ``LambdaHook``
                (``evaluation.llm_method.model_lambda_hook_arn``). Ignored for any
                other model, and left out of the request when empty.
            document_class: Document class name, for the prompt's
                ``{DOCUMENT_CLASS}`` placeholder.
            attribute_name: Field name, for ``{ATTRIBUTE_NAME}``.
            attribute_description: Field description, for
                ``{ATTRIBUTE_DESCRIPTION}``. This is the one the judge most needs:
                it is what makes a *semantic* decision possible instead of a guess
                between two bare strings.
            **kwargs: Additional parameters (ignored).

        Raises:
            ValueError: If ``system_prompt`` or ``task_prompt`` is given but
                empty. Stickler reports it as a configuration error for the
                section, rather than every field being sent to Bedrock with no
                prompt.
        """
        super().__init__()

        _refuse_empty_prompts(system_prompt, task_prompt)

        # Helpers to convert strings to the proper type (Stickler may forward
        # YAML string values verbatim). An empty string means "not set", as the
        # config model reads it.
        def to_float(val, default):
            if val is None or val == "":
                return default
            return float(val) if isinstance(val, str) else val

        self.llm_config = {
            "model": model or regional_field_default(_DEFAULT_MODEL),
            "temperature": to_float(temperature, _DEFAULT_TEMPERATURE),
            "top_k": to_float(top_k, _DEFAULT_TOP_K),
            "top_p": to_float(top_p, _DEFAULT_TOP_P),
            "max_tokens": _resolve_max_tokens(max_tokens),
            "reasoning_effort": (
                str(reasoning_effort)
                if reasoning_effort not in (None, "")
                else _DEFAULT_REASONING_EFFORT
            ),
        }
        if system_prompt is not None:
            self.llm_config["system_prompt"] = str(system_prompt)
        if task_prompt is not None:
            self.llm_config["task_prompt"] = str(task_prompt)
        if model_lambda_hook_arn:
            self.llm_config["model_lambda_hook_arn"] = str(model_lambda_hook_arn)

        self.threshold = to_float(threshold, 0.8)

        # Field context for the prompt's three context placeholders. Supplied
        # per-field by SticklerConfigMapper via
        # x-aws-stickler-comparator-config, because Stickler's comparator
        # protocol is compare(value1, value2) and carries no field context.
        self.document_class = document_class or ""
        self.attribute_name = attribute_name or ""
        self.attribute_description = attribute_description or ""

        # Memoize verdicts per (expected, actual) within this comparator's
        # lifetime. Structured-list matching compares the same value pairs
        # repeatedly across the assignment matrix and again when scoring the
        # matched pairs, and the judge is deterministic at temperature 0, so a
        # repeat is a wasted round trip.
        #
        # Bounded, LRU-evicting, thread-safe:
        # * Bounded because comparator instances are cached per (model, field)
        #   for the life of a warm Lambda container, which processes many
        #   documents — an unbounded dict would be a slow leak.
        # * LRU rather than "insert until full, then never evict" so a warm
        #   Lambda that filled the cache on one big document still caches
        #   later documents' pairs (finding from code review — earlier
        #   design froze the cache at 10 000 entries for the container's
        #   lifetime).
        # * Locked because one instance can be called from several threads at
        #   once: EvaluationService.evaluate_document evaluates a document's
        #   sections in a ThreadPoolExecutor, and sections of the same class
        #   share the cached Stickler model and therefore its comparator
        #   instances. Stickler itself (checked on 1.0.2 and 1.1.0) runs no
        #   thread pool; its Hungarian list matching calls ``compare``
        #   sequentially.
        #   OrderedDict's move_to_end + popitem + __setitem__ combo used below
        #   is a three-op critical section.
        self._verdict_cache: "OrderedDict[Tuple[str, str], float]" = OrderedDict()
        self._verdict_cache_lock = threading.Lock()

        logger.debug(
            f"Initialized LLMComparator with model={self.llm_config['model']}, threshold={self.threshold}"
        )

    def _compare(self, value1: Any, value2: Any) -> float:
        """
        Compare two values using LLM-based semantic evaluation.

        Named ``_compare`` because Stickler 1.0's ``BaseComparator`` made
        that the abstract template-method hook (v1.0 breaking change #305
        removed the pre-1.0 ``compare()`` -> ``_compare()`` shim).
        Stickler's own ``compare()`` template applies its shared None
        policy first (both None -> 1.0; exactly one None -> 0.0) and only
        delegates here for non-None pairs.

        Behavioral change from 0.5.0: an expected/actual asymmetry with
        exactly one side None now scores 0.0 deterministically instead
        of reaching the LLM judge. Semantically the judge would return
        0.0 anyway for that shape, so the change is a cost/latency win;
        the None-handling block in ``compare_llm`` below remains for
        direct callers (tests) that invoke ``compare_llm`` outside the
        comparator protocol.

        Args:
            value1: First value to compare (expected)
            value2: Second value to compare (actual)

        Returns:
            Similarity score between 0.0 and 1.0
        """
        try:
            # Cache key uses JSON with ``sort_keys=True`` (not ``repr``)
            # so semantically-identical dicts from different JSON parses
            # hash to the SAME key — dict repr reflects insertion order
            # in Py3.7+, and Hungarian matching for structured lists
            # (the raison d'être of this cache) cross-compares dicts
            # whose key order may differ between the two sides. Fall
            # back to ``repr`` for non-JSON-serializable values.
            cache_key = _cache_key(value1, value2)
            with self._verdict_cache_lock:
                if cache_key in self._verdict_cache:
                    self._verdict_cache.move_to_end(cache_key)
                    return self._verdict_cache[cache_key]

            # Call the existing LLM comparison logic, WITH this field's context.
            # Bedrock invocation is outside the lock — locking across a
            # network call would serialize the Hungarian-matching thread pool.
            matched, score, reason = compare_llm(
                expected=value1,
                actual=value2,
                document_class=self.document_class,
                attr_name=self.attribute_name,
                attr_description=self.attribute_description,
                llm_config=self.llm_config,
            )

            logger.debug(
                f"LLM comparison: matched={matched}, score={score:.3f}, reason='{reason}'"
            )

            # Only cache successful verdicts — ``compare_llm`` returns
            # ``(False, 0.0, err_msg)`` on a deterministic failure (a prompt
            # that cannot be formatted, a reply that is not JSON, a request
            # Bedrock rejects), and caching that would freeze the value pair
            # at 0.0 for the warm container's lifetime. A transient failure
            # raises instead and so is never cached either. Prefixes taken
            # from the four ``error_msg = ...`` sites in ``compare_llm``
            # below. Update ``_ERROR_REASON_PREFIXES`` if a new error path is
            # added.
            # Guard against a Stickler variant emitting ``reason=None``
            # from ``compare_llm`` — plain ``reason.startswith(...)``
            # would crash and the outer except would return 0.0
            # without caching, so every retry re-invokes Bedrock
            # and re-crashes. Coerce to str first.
            reason_str = reason if isinstance(reason, str) else ""
            is_error_verdict = any(
                reason_str.startswith(p) for p in _ERROR_REASON_PREFIXES
            )
            if not is_error_verdict:
                with self._verdict_cache_lock:
                    # Recheck after acquiring the lock: another thread may
                    # have scored the same pair while we were waiting on
                    # Bedrock.
                    if cache_key in self._verdict_cache:
                        self._verdict_cache.move_to_end(cache_key)
                    else:
                        if len(self._verdict_cache) >= _VERDICT_CACHE_MAX:
                            self._verdict_cache.popitem(last=False)
                        self._verdict_cache[cache_key] = score
            return score

        except Exception as e:
            # A transient judge failure (a throttle that outlasted the Bedrock
            # client's retries, a bare HTTP 5xx, a read timeout) leaves as
            # TransientError, so EvaluationStep retries the document instead of
            # this field silently scoring 0.0 and depressing its accuracy
            # (#2049). Nothing is cached on that path.
            reraise_if_transient(e, where="evaluation")
            if isinstance(e, ModelCallFailed):
                raise
            logger.error(f"Error in LLM comparison: {str(e)}", exc_info=True)
            # A deterministic error scores 0.0, to be conservative.
            return 0.0

    def __repr__(self) -> str:
        """String representation of the comparator."""
        return f"LLMComparator(model={self.llm_config['model']}, threshold={self.threshold})"


def create_llm_comparator_from_config(config: dict) -> LLMComparator:
    """
    Create an LLM comparator from configuration dict.

    This is a convenience factory function for creating LLM comparators
    from configuration dictionaries.

    Args:
        config: Configuration dictionary with LLM parameters

    Returns:
        Configured LLMComparator instance
    """
    return LLMComparator(
        model=config.get("model"),
        temperature=config.get("temperature"),
        top_k=config.get("top_k"),
        top_p=config.get("top_p"),
        max_tokens=config.get("max_tokens", _NO_MAX_TOKENS_ARG),
        reasoning_effort=config.get("reasoning_effort"),
        system_prompt=config.get("system_prompt"),
        task_prompt=config.get("task_prompt"),
        threshold=config.get("threshold", 0.8),
        model_lambda_hook_arn=config.get("model_lambda_hook_arn"),
    )


def compare_llm(
    expected: Any,
    actual: Any,
    document_class: Optional[str] = None,
    attr_name: Optional[str] = None,
    attr_description: Optional[str] = None,
    llm_config: Optional[dict] = None,
    bedrock_invoker=None,
) -> Tuple[bool, float, Optional[str]]:
    """
    Compare values using an LLM to determine semantic equivalence.

    Invokes a Bedrock model with a JSON-returning prompt and parses out the
    match/score/reason. Used by LLMComparator.compare() (the Stickler-registered
    comparator for the LLM evaluation method).

    Args:
        expected: Expected value
        actual: Actual value
        document_class: Document class name
        attr_name: Attribute name
        attr_description: Attribute description
        llm_config: Configuration for LLM invocation
        bedrock_invoker: Function to invoke Bedrock models

    Returns:
        Tuple of (matched, score, reason). A deterministic failure returns
        ``(False, 0.0, <error message>)``.

    Raises:
        TransientError: When the judge call fails transiently (a throttle that
            outlasted the Bedrock client's retries, a bare HTTP 5xx, a read
            timeout or dropped connection), so the caller can retry rather than
            score the field 0.0.
    """
    if not bedrock_invoker:
        from idp_common import bedrock

        bedrock_invoker = bedrock.invoke_model

    try:
        # Format attribute description
        doc_class = document_class if document_class is not None else "unknown"
        name = attr_name if attr_name is not None else "attribute"
        desc = attr_description if attr_description is not None else ""

        # Default LLM configuration if not provided. A key that is absent, or
        # None, takes the evaluation.llm_method default.
        config = llm_config or {}

        def setting(key: str, default: Any) -> Any:
            value = config.get(key)
            return default if value is None else value

        # An empty model is treated as missing, as LLMComparator treats it.
        model = config.get("model") or regional_field_default(_DEFAULT_MODEL)
        temperature = setting("temperature", _DEFAULT_TEMPERATURE)
        top_k = setting("top_k", _DEFAULT_TOP_K)
        top_p = setting("top_p", _DEFAULT_TOP_P)
        max_tokens = _resolve_max_tokens(config.get("max_tokens", _NO_MAX_TOKENS_ARG))
        # The client sends it only to a model with an effort control.
        reasoning_effort = setting("reasoning_effort", _DEFAULT_REASONING_EFFORT)

        # Absent prompts take the defaults; an empty one is refused before any
        # Bedrock call (the outer handler turns it into this function's error
        # result).
        _refuse_empty_prompts(config.get("system_prompt"), config.get("task_prompt"))
        system_prompt = setting("system_prompt", _DEFAULT_SYSTEM_PROMPT)
        task_prompt_template = setting("task_prompt", _DEFAULT_TASK_PROMPT)

        # Log for debugging
        logger.debug(f"LLM evaluation starting for attribute: {name}")
        logger.debug(f"Document class: {doc_class}")
        logger.debug(f"Attribute description: {desc}")

        # Two renderings per side:
        # * ``expected_str`` / ``actual_str`` — bare ``str(v)`` for the
        #   trivial-equal short-circuit below (case/whitespace-normalized
        #   equality, works on plain strings without JSON quoting/spacing
        #   getting in the way).
        # * ``expected_display`` / ``actual_display`` — JSON-encoded for
        #   the LLM prompt so ``None`` renders as bare ``null`` and a
        #   legitimate string ``"None"`` renders quoted, giving the
        #   judge a distinct rendering for each. Any single string
        #   sentinel would collide with the same-named string value
        #   (finding from #625 review — ``<null>`` sentinel could
        #   itself be a legitimate ground-truth string).
        # The None-check above short-circuits before ANY comparison
        # touches these strings, so the None/"None" ambiguity that
        # ``_trivially_equal`` could otherwise fall for isn't reachable
        # — the split renderings are for prompt clarity only.
        expected_str = str(expected) if expected is not None else "None"
        actual_str = str(actual) if actual is not None else "None"

        logger.debug(f"Expected value: {expected_str}")
        logger.debug(f"Actual value: {actual_str}")

        # SHORT-CIRCUIT: values that are already equal after trivial normalization
        # need no judge. A semantic comparator asked whether "Florida Democratic
        # Party" matches "Florida Democratic Party" will always say yes, so the
        # round trip buys nothing and costs latency, tokens, and throttle budget.
        # This is free accuracy-wise (it can only agree with the model) and removes
        # the bulk of calls on real corpora, where most fields are extracted
        # correctly. Deliberately conservative: case, surrounding and repeated
        # whitespace only — no punctuation or abbreviation folding, since deciding
        # those is exactly the judge's job.
        #
        # Compare on the RAW values (not the display strings): the display path
        # renders ``None`` as the literal ``"None"`` for the LLM prompt, so
        # ``expected=None`` vs ``actual="None"`` (the string) would otherwise
        # short-circuit as a match — they are NOT equal, one is null and the
        # other is a literal string (finding from code review: real bug on any
        # document whose ground truth or extraction emits the string
        # ``"None"``).
        if expected is None or actual is None:
            if expected is None and actual is None:
                return (
                    True,
                    1.0,
                    "Both values are None (correctly-empty; no LLM call required).",
                )
            # Exactly one side is None: not equal, don't short-circuit — let
            # the judge decide (some comparators still want to reason about
            # partial-null matches).
        elif _trivially_equal(expected_str, actual_str):
            return (
                True,
                1.0,
                "Values are identical after case/whitespace normalization "
                "(no LLM call required).",
            )

        # JSON-encoded display for the LLM prompt so ``None`` renders as
        # bare ``null`` and a legitimate string ``"None"`` renders quoted,
        # giving the judge a distinct rendering for each. Computed AFTER
        # the None / trivial-equal short-circuits above so a
        # non-JSON-serializable value (Decimal, datetime, Pydantic
        # BaseModel, set) can never crash a matching pair: values that
        # short-circuit as matched never reach this line, and
        # ``default=str`` handles the residual non-serializable types
        # for the LLM prompt itself.
        expected_display = json.dumps(expected, default=str)
        actual_display = json.dumps(actual, default=str)

        # Create task_placeholders dictionary with all possible placeholders
        task_placeholders = {
            "DOCUMENT_CLASS": doc_class,
            "ATTRIBUTE_NAME": name,
            "ATTRIBUTE_DESCRIPTION": desc,
            "EXPECTED_VALUE": expected_display,
            "ACTUAL_VALUE": actual_display,
        }

        try:
            # Use the common format_prompt function from bedrock
            from idp_common.bedrock import format_prompt

            task_prompt = format_prompt(
                task_prompt_template,
                task_placeholders,
                required_placeholders=None,  # Don't validate specific placeholders as they may vary
            )
            logger.debug(
                f"Successfully formatted task prompt with {len(task_placeholders)} placeholders"
            )
        except Exception as e:
            error_msg = f"Task prompt formatting error: {str(e)}"
            # The placeholders hold the expected and actual values, which come
            # from the document, so they are logged at DEBUG only.
            logger.error(f"Prompt template: '{task_prompt_template}'")
            logger.error(f"Placeholder names: {sorted(task_placeholders)}")
            logger.debug(f"Placeholders: '{task_placeholders}'")
            logger.error(error_msg)
            return False, 0.0, error_msg

        # Create content for LLM request
        content = [{"text": task_prompt}]

        # Log system prompt for debugging
        logger.debug(f"Calling Bedrock model: {model}")

        # The hook ARN is passed only when one is configured, so a judge with no
        # hook sends exactly the request it always did. The client uses it only
        # when ``model`` is ``LambdaHook``.
        hook_kwargs: Dict[str, Any] = {}
        if config.get("model_lambda_hook_arn"):
            hook_kwargs["model_lambda_hook_arn"] = config["model_lambda_hook_arn"]

        # Call Bedrock model (or the configured LambdaHook)
        try:
            response = bedrock_invoker(
                model_id=model,
                system_prompt=system_prompt,
                content=content,
                temperature=temperature,
                top_k=top_k,
                top_p=top_p,
                max_tokens=max_tokens,
                reasoning_effort=reasoning_effort,
                context=EVALUATION_METERING_CONTEXT,
                **hook_kwargs,
            )
        except Exception as e:
            # In a profile that uses a LambdaHook, a judge call the deployment
            # denies is an error, not a mismatch; any other failure, and any
            # failure without a hook, scores 0.0 below, as before.
            failure = _as_model_call_failure(
                e, f"The evaluation judge's model call ({model})"
            )
            if failure is e:
                raise
            raise failure from e
        # Recorded before the response is parsed: the call is billed whether or
        # not its answer turns out to be usable.
        _record_metering(response)

        # Extract and parse response
        from idp_common import bedrock

        result_text = bedrock.extract_text_from_response(response).strip()
        logger.debug(f"Raw LLM response: {result_text}")

        # Try to parse as JSON
        try:
            # First attempt to find JSON block within text using regex
            # This pattern looks for balanced braces to find JSON objects
            json_pattern = r"(\{(?:[^{}]|(?:\{(?:[^{}]|(?:\{[^{}]*\}))*\}))*\})"
            json_matches = re.findall(json_pattern, result_text)

            # Check for code blocks with ```json ... ``` pattern
            code_block_pattern = r"```json\s*([\s\S]*?)\s*```"
            code_blocks = re.findall(code_block_pattern, result_text)

            # Try to parse code blocks first if they exist
            for code_block in code_blocks:
                try:
                    result_json = json.loads(code_block)
                    # Check if the JSON has the expected fields
                    if "match" in result_json and "score" in result_json:
                        match_value = result_json.get("match", False)
                        score_value = result_json.get("score", 0.0)
                        reason = result_json.get("reason", "No reason provided")
                        logger.info(
                            f"LLM evaluation for {name} (from code block): match={match_value}, score={float(score_value)}"
                        )
                        logger.debug(f"LLM evaluation reason for {name}: {reason}")
                        return _is_match_true(match_value), float(score_value), reason
                except json.JSONDecodeError:
                    # This code block wasn't valid JSON, try next one
                    continue

            # If we found potential JSON blocks
            if json_matches:
                # Try each potential JSON block
                for json_block in json_matches:
                    try:
                        result_json = json.loads(json_block)
                        # Check if the JSON has the expected fields
                        if "match" in result_json and "score" in result_json:
                            match_value = result_json.get("match", False)
                            score_value = result_json.get("score", 0.0)
                            reason = result_json.get("reason", "No reason provided")
                            logger.info(
                                f"LLM evaluation for {name}: match={match_value}, score={float(score_value)}"
                            )
                            logger.debug(f"LLM evaluation reason for {name}: {reason}")
                            return (
                                _is_match_true(match_value),
                                float(score_value),
                                reason,
                            )
                    except json.JSONDecodeError:
                        # This particular block wasn't valid JSON, try next one
                        continue

            # If we didn't find a valid JSON block, try the entire text
            result_json = json.loads(result_text)
            # Extract values from JSON
            match_value = result_json.get("match", False)
            score_value = result_json.get("score", 0.0)
            reason = result_json.get("reason", "No reason provided")
            logger.info(
                f"LLM evaluation for {name}: match={match_value}, score={float(score_value)}"
            )
            logger.debug(f"LLM evaluation reason for {name}: {reason}")
            return _is_match_true(match_value), float(score_value), reason
        except json.JSONDecodeError as e:
            error_msg = f"Error parsing LLM response as JSON: {str(e)}"
            logger.error(error_msg)
            logger.debug(f"Raw response was: {result_text}")

            # Last-ditch effort: try a very flexible pattern to extract key information
            # Look for match/score/reason patterns directly
            try:
                match_pattern = r'"?match"?\s*[:=]\s*(true|false)'
                score_pattern = r'"?score"?\s*[:=]\s*([0-9]*\.?[0-9]+)'
                reason_pattern = r'"?reason"?\s*[:=]\s*"([^"]*)"'

                match_search = re.search(match_pattern, result_text.lower())
                score_search = re.search(score_pattern, result_text.lower())
                reason_search = re.search(reason_pattern, result_text)

                if match_search and score_search:
                    match_value = match_search.group(1).lower() == "true"
                    score_value = float(score_search.group(1))
                    reason = (
                        reason_search.group(1)
                        if reason_search
                        else "No reason extracted"
                    )

                    logger.info(
                        f"LLM evaluation for {name} (extracted from text): match={match_value}, score={float(score_value)}"
                    )
                    return _is_match_true(match_value), float(score_value), reason
            except Exception as extract_error:
                logger.error(
                    f"Failed to extract values from malformed response: {str(extract_error)}"
                )

            logger.error(
                'Response from LLM must be JSON like: {"match": boolean, "score": float, "reason": string}'
            )
            return False, 0.0, error_msg
        except Exception as e:
            error_msg = f"Unexpected error processing LLM response: {str(e)}"
            # The exception text can quote a value the model wrote (float() on a
            # non-numeric score does), so only its type is logged above DEBUG.
            logger.error(
                f"Unexpected error processing LLM response: {type(e).__name__}"
            )
            logger.debug(error_msg)
            logger.debug(f"Raw response was: {result_text}")
            return False, 0.0, error_msg

    except Exception as e:
        # A transient cause propagates; scoring it 0.0 would record a judge that
        # never answered as a mismatch (#2049).
        reraise_if_transient(e, where="evaluation")
        if isinstance(e, ModelCallFailed):
            raise
        error_msg = f"Error in LLM evaluation for {attr_name}: {str(e)}"
        logger.error(error_msg)
        return False, 0.0, error_msg


# ---------------------------------------------------------------------------
# SEMANTIC: embeddings made once per distinct value, through idp_common.bedrock
# ---------------------------------------------------------------------------
#
# Stickler's ``SemanticComparator`` embeds BOTH values on every ``compare`` call
# and keeps nothing (checked on 1.0.2 and 1.1.0: ``_compare`` calls its
# embedding function on each value, and ``generate_bedrock_embedding`` builds a
# new boto3 client per call). Inside a structured list that is quadratic:
# Hungarian matching invokes each item field's comparator for every cell of the
# N_gt x N_pred matrix and then again for the matched pairs, so a SEMANTIC field made 2 x (N^2 + 2N) embedding
# calls where 2N distinct values exist. Those calls also bypassed
# ``idp_common.bedrock``: no metering and no cross-account role.
#
# ``IDPSemanticComparator`` keeps Stickler's comparator (its similarity function,
# threshold handling and fallback to string equality when an embedding fails) and
# replaces the embedding function, with one that reads a per-evaluation cache,
# calls Bedrock through an ``idp_common.bedrock`` client on a miss, and records
# the call's metering in the evaluation's collector. For the Titan text models
# (Stickler's default is one) the request body is the one Stickler sends, so
# scores do not change; only the number of calls does. For other models the
# request is built by ``idp_common.bedrock`` rather than by Stickler, so scores can
# differ (see ``lib/idp_common_pkg/idp_common/evaluation/README.md``). A vector
# the comparator cannot score (empty, all zero, not finite) and a similarity that
# is not a finite number are both treated as a failed embedding, so the field
# falls back to string equality rather than handing ``nan`` to Hungarian
# matching, which does not terminate on it. Stickler computes the similarity
# itself: with numpy from 1.1.0, and with scipy before that, which the evaluation
# Lambdas do not install, so on 1.0.2 every deployed SEMANTIC comparison fell
# back to string equality after its embeddings had been requested.

#: Retries for one embedding request. Fewer than the shared client's seven,
#: because a SEMANTIC field asks per comparison: the shared ladder's 2-128 s
#: sleeps, repeated per matrix cell, can outlast the evaluation Lambda.
EMBEDDING_MAX_RETRIES = 2
#: Longest single backoff sleep, in seconds, on that ladder.
EMBEDDING_MAX_BACKOFF_SECONDS = 4.0
#: Requests in one evaluation that may exhaust their retries on a transient
#: failure before the rest of the evaluation stops asking. Past it every value
#: not already embedded falls back to string equality, as Stickler's comparator
#: does when its own request fails, so sustained throttling costs a bounded
#: amount of sleep per document instead of one retry ladder per comparison.
EMBEDDING_TRANSIENT_FAILURES_PER_EVALUATION = 3

_embedding_client_lock = threading.Lock()
_embedding_client: Any = None


def _get_embedding_client() -> Any:
    """The ``BedrockClient`` SEMANTIC comparisons use, built once per process.

    A client of its own for the shorter retry ladder and for publishing no
    CloudWatch metrics. It is built the same way as the shared default client
    otherwise — same Region, and its Bedrock client comes from
    ``get_bedrock_session``, so ``BEDROCK_ASSUME_ROLE_ARN`` is honoured.
    """
    global _embedding_client
    with _embedding_client_lock:
        if _embedding_client is None:
            from idp_common.bedrock.client import BedrockClient

            _embedding_client = BedrockClient(
                max_retries=EMBEDDING_MAX_RETRIES,
                initial_backoff=1.0,
                max_backoff=EMBEDDING_MAX_BACKOFF_SECONDS,
                # No CloudWatch metrics: BedrockThrottling and
                # BedrockServiceUnavailable feed BedrockServiceOutageAlarm, the
                # circuit breaker that pauses document processing, and an
                # embedding outage during evaluation must not trip it. Stickler's
                # own embedding calls never published them. Metering is separate
                # (the usage dict below) and is unaffected.
                metrics_enabled=False,
            )
        return _embedding_client


class EmbeddingUnavailable(Exception):
    """An embedding this evaluation already failed to get, raised afresh per ask."""


class _EmbeddingCache:
    """The embeddings of one evaluation, keyed by (model, normalised text).

    Scoped to one evaluation rather than to a comparator instance, because
    comparator instances live for the warm container: a per-instance cache would
    have to be bounded, and Hungarian matching walks every predicted value once per
    expected row, which defeats an LRU smaller than the list. Scoped to the
    evaluation, it holds the distinct values of one document and is dropped with
    it.

    A deterministic failure (no model access, a validation error, a vector that
    cannot be scored) is remembered as its type and message, and each later ask
    raises a NEW ``EmbeddingUnavailable``. Re-raising the stored exception object
    would prepend frames to its one traceback on every raise, from every thread,
    and Stickler logs that traceback each time. A transient failure is not
    remembered per value, but each one counts towards
    ``EMBEDDING_TRANSIENT_FAILURES_PER_EVALUATION``.

    Locked because ``EvaluationService.evaluate_document`` evaluates sections on a
    thread pool that shares this object through the copied context. The Bedrock
    call is made outside the lock, so two threads missing on the same value at the
    same moment may both call; that is bounded by the pool size.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._vectors: Dict[Tuple[str, str], List[float]] = {}
        self._failures: Dict[Tuple[str, str], str] = {}
        #: Keys whose failure was a ``ModelCallFailed``, asked again as one.
        self._model_call_failures: set[Tuple[str, str]] = set()
        self._transient_failures = 0

    def get(self, key: Tuple[str, str]) -> Optional[List[float]]:
        with self._lock:
            failure = self._failures.get(key)
            model_call_failed = key in self._model_call_failures
            if failure is None and key not in self._vectors:
                if (
                    self._transient_failures
                    >= EMBEDDING_TRANSIENT_FAILURES_PER_EVALUATION
                ):
                    failure = (
                        f"{self._transient_failures} embedding requests in this "
                        "evaluation failed after retries; not asking again"
                    )
        if failure is not None:
            if model_call_failed:
                raise ModelCallFailed(failure) from None
            raise EmbeddingUnavailable(failure) from None
        return self._vectors.get(key)

    def put(self, key: Tuple[str, str], vector: List[float]) -> None:
        with self._lock:
            self._vectors[key] = vector

    def put_failure(self, key: Tuple[str, str], exc: BaseException) -> None:
        with self._lock:
            if is_transient_error(exc):
                self._transient_failures += 1
            elif isinstance(exc, ModelCallFailed):
                self._failures[key] = str(exc)
                self._model_call_failures.add(key)
            else:
                self._failures[key] = f"{type(exc).__name__}: {exc}"


_ACTIVE_EMBEDDING_CACHE: ContextVar[Optional[_EmbeddingCache]] = ContextVar(
    "idp_evaluation_embeddings", default=None
)


@contextmanager
def cache_evaluation_embeddings() -> Iterator[None]:
    """Embed each distinct SEMANTIC value once for the evaluation inside.

    ``EvaluationService.evaluate_document`` opens one per document. A comparison
    made outside any such block embeds both values on every call, as Stickler's
    own comparator does. Like the metering scope, it reaches a thread-pool worker
    only through ``contextvars.copy_context().run``.
    """
    token = _ACTIVE_EMBEDDING_CACHE.set(_EmbeddingCache())
    try:
        yield
    finally:
        _ACTIVE_EMBEDDING_CACHE.reset(token)


def _record_embedding_metering(
    model_id: str,
    input_tokens: Optional[int],
    model_lambda_hook_arn: Optional[str] = None,
) -> None:
    """Record one embedding request in the evaluation's metering collector."""
    collector = _ACTIVE_METERING.get()
    if collector is None:
        return
    from idp_common.bedrock.client import embedding_metering_key

    units: Dict[str, Any] = {"requests": 1}
    if input_tokens is not None:
        units["inputTokens"] = input_tokens
        units["totalTokens"] = input_tokens
    collector.add(
        {
            embedding_metering_key(
                EVALUATION_METERING_CONTEXT, model_id, model_lambda_hook_arn
            ): units
        }
    )


def _as_hook_reply_failure(exc: BaseException) -> Optional[BaseException]:
    """A ``ModelCallFailed`` for a hook that was misconfigured or broke the protocol.

    Inside ``surface_model_call_errors``, a SEMANTIC embedding request to a
    LambdaHook that is not configured (no ARN, not a ``GENAIIDP-`` function) or
    whose reply does not follow protocol version 2 (a version 1 hook, a missing
    or wrong ``embeddings`` list) is an error, not a comparison: falling back to
    string equality would record exact-match scores that read as a valid
    evaluation. None for any other failure, which keeps its handling.
    """
    from idp_common.bedrock.lambda_hook_protocol import (
        LambdaHookConfigurationError,
        LambdaHookProtocolError,
    )

    if not _MODEL_CALL_ERRORS_SURFACE.get() or isinstance(exc, ModelCallFailed):
        return None
    if isinstance(exc, LambdaHookProtocolError):
        return ModelCallFailed(
            f"The SEMANTIC comparator's LambdaHook reply was refused: {exc}"
        )
    if isinstance(exc, LambdaHookConfigurationError):
        return ModelCallFailed(
            f"The SEMANTIC comparator's LambdaHook is not configured: {exc}"
        )
    return None


def _scorable(vector: Any, model_id: str) -> List[float]:
    """``vector`` as a list, or ValueError when cosine similarity cannot use it."""
    values = [float(v) for v in (vector or [])]
    if not values or not any(values) or not all(math.isfinite(v) for v in values):
        raise ValueError(
            f"embedding model {model_id} returned no usable vector "
            f"({len(values)} values)"
        )
    return values


def _call_embedding_model(
    text: str, model_id: str, model_lambda_hook_arn: Optional[str] = None
) -> List[float]:
    """One embedding request, metered, returning a scorable vector.

    With ``model_id`` ``LambdaHook`` the request goes to ``model_lambda_hook_arn``
    as an ``embed`` request, under the ``Evaluation`` context.
    """
    usage: Dict[str, int] = {}
    try:
        vector = _get_embedding_client().generate_embedding(
            text=text,
            model_id=model_id,
            usage=usage,
            model_lambda_hook_arn=model_lambda_hook_arn,
            context=EVALUATION_METERING_CONTEXT,
        )
    except Exception as e:
        failure = _as_hook_reply_failure(e) or _as_model_call_failure(
            e, f"The SEMANTIC comparator's embedding call ({model_id})"
        )
        if failure is e:
            raise
        raise failure from e
    _record_embedding_metering(
        model_id, usage.get("inputTokens"), model_lambda_hook_arn
    )
    return _scorable(vector, model_id)


def embed_for_evaluation(
    text: Any, model_id: str, model_lambda_hook_arn: Optional[str] = None
) -> List[float]:
    """The embedding of ``text``, from the evaluation's cache when it has one.

    Follows the contract of Stickler's ``generate_bedrock_embedding``: an empty
    or non-string value embeds to ``[]`` without a request.
    """
    if not text or not isinstance(text, str):
        return []
    cache = _ACTIVE_EMBEDDING_CACHE.get()
    if cache is None:
        return _call_embedding_model(text, model_id, model_lambda_hook_arn)
    # Both clients send the whitespace-normalised text, so two values differing
    # only in whitespace are one request. Two hooks may embed differently, so on
    # the hook route the hook is part of the model's identity.
    model_key = (
        f"{model_id}:{model_lambda_hook_arn}"
        if model_id == "LambdaHook" and model_lambda_hook_arn
        else model_id
    )
    key = (model_key, " ".join(text.split()))
    cached = cache.get(key)
    if cached is not None:
        return cached
    try:
        vector = _call_embedding_model(text, model_id, model_lambda_hook_arn)
    except Exception as e:
        cache.put_failure(key, e)
        raise
    cache.put(key, vector)
    return vector


def _semantic_default(parameter: str) -> Any:
    """A default of Stickler's ``SemanticComparator.__init__``, read rather than copied.

    ``None`` when the parameter is absent, so a Stickler release that renames one
    fails where the comparator is built, not at ``import idp_common.evaluation``.
    """
    if not STICKLER_AVAILABLE:
        return None
    param = inspect.signature(SticklerSemanticComparator.__init__).parameters.get(
        parameter
    )
    return None if param is None else param.default


_SEMANTIC_DEFAULT_MODEL: str = _semantic_default("model_id")
_SEMANTIC_DEFAULT_SIM_FUNCTION: str = _semantic_default("sim_function")


def _finite_similarity(similarity: Any) -> Any:
    """Wrap a similarity function so a non-finite score raises instead of scoring."""

    def finite(x: Any, y: Any) -> float:
        score = float(similarity(x, y))
        if not math.isfinite(score):
            raise ValueError(f"similarity is not a finite number ({score})")
        return score

    return finite


class IDPSemanticComparator(SticklerSemanticComparator):  # type: ignore[misc, valid-type]
    """Stickler's ``SemanticComparator`` with IDP's cached, metered embeddings.

    Registered as ``IDPSemanticComparator``; the mapper emits that name for the
    ``SEMANTIC`` method, and evaluation results report it under Stickler's name
    (``REPORTED_COMPARATOR_NAMES``). The signature is explicit, not ``**kwargs``,
    because Stickler's registry reads it to drop and report unknown config keys,
    and its base class reads the ``threshold`` default to tell an authored
    threshold from an unset one. ``embedding_function`` is deliberately not a
    parameter.
    """

    def __init__(
        self,
        model_id: str = _SEMANTIC_DEFAULT_MODEL,
        sim_function: str = _SEMANTIC_DEFAULT_SIM_FUNCTION,
        threshold: Optional[float] = None,
        model_lambda_hook_arn: Optional[str] = None,
    ):
        # ``model_lambda_hook_arn`` is read when ``model_id`` is ``LambdaHook``
        # (``evaluation.semantic_method``, laid under the field's method config by
        # the mapper); it is not a Stickler parameter.
        self.model_lambda_hook_arn = model_lambda_hook_arn or None
        super().__init__(  # type: ignore[call-arg]
            model_id=model_id,
            sim_function=sim_function,
            embedding_function=self._embed,
            threshold=threshold,
        )
        # Stickler's _compare calls this inside the try that falls back to string
        # equality, so a raise here is that fallback.
        self.similarity_function = _finite_similarity(self.similarity_function)

    def _embed(self, text: Any) -> List[float]:
        return embed_for_evaluation(text, self.model_id, self.model_lambda_hook_arn)

    def _compare(self, str1: Any, str2: Any) -> float:
        """Stickler's comparison, except that a failed embedding request can raise.

        Stickler's ``_compare`` turns any embedding failure into string
        equality. In a profile that uses a LambdaHook
        (``surface_model_call_errors``) a failed request raises
        ``ModelCallFailed`` when it was denied, so the gap is reported rather than
        scored.
        The values are embedded here first, outside Stickler's ``try``; inside an
        evaluation the cache then serves Stickler's own requests. A vector or
        similarity that cannot be scored still falls back, since the model did
        answer.
        """
        if _MODEL_CALL_ERRORS_SURFACE.get():
            try:
                for text in (str1, str2):
                    self._embed(text)
            except ModelCallFailed:
                raise
            except Exception as e:
                # Stickler's fallback, taken here so the failed value is not
                # requested a second time by Stickler's own call.
                logger.warning(
                    "Semantic embedding comparison failed (%s); falling back to "
                    "string equality",
                    type(e).__name__,
                )
                return 1.0 if str1 == str2 else 0.0
        return super()._compare(str1, str2)


#: The name evaluation results report for a comparator registered under an IDP
#: name. ``IDPSemanticComparator`` scores as Stickler's ``SemanticComparator``
#: does, so results keep that name and a Test Studio comparison across this change
#: does not show every SEMANTIC field as a comparator change.
REPORTED_COMPARATOR_NAMES: Dict[str, str] = {
    "IDPSemanticComparator": "SemanticComparator",
}


def reported_comparator_name(name: Optional[str]) -> Optional[str]:
    """The comparator name to report for a schema's ``x-aws-stickler-comparator``."""
    if not isinstance(name, str):
        return name
    return REPORTED_COMPARATOR_NAMES.get(name, name)


def register_idp_comparators() -> None:
    """Idempotently register IDP's comparators with Stickler's global registry.

    Uses Stickler's public ``register_comparator`` API rather than reaching
    into the private ``_registry`` dict. The registry raises on duplicate
    names — we guard with ``is_registered`` so this stays safe to call
    multiple times (multiple ``EvaluationService`` instances in one
    process — e.g. ``idp_cli`` batch loops, warm Lambdas after config
    updates — all share the registry).
    """
    try:
        from stickler.structured_object_evaluator.models.comparator_registry import (
            _global_registry,
            register_comparator,
        )
    except ImportError:  # pragma: no cover — stickler is a hard dep
        return

    if not _global_registry.is_registered("IDPLLMComparator"):
        register_comparator("IDPLLMComparator", LLMComparator)  # type: ignore[arg-type]
        logger.info("Registered IDPLLMComparator with Stickler via public API")
    if not _global_registry.is_registered("IDPSemanticComparator"):
        register_comparator("IDPSemanticComparator", IDPSemanticComparator)  # type: ignore[arg-type]
        logger.info("Registered IDPSemanticComparator with Stickler via public API")
