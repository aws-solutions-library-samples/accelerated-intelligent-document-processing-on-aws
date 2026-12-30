# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Bedrock client module for interacting with Amazon Bedrock models.

This module provides a class-based interface for invoking Bedrock models
with built-in retry logic, metrics tracking, and configuration options.
"""

import copy
import functools
import json
import logging
import os
import random
import re
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from urllib3.exceptions import ReadTimeoutError as Urllib3ReadTimeoutError

# Releasing a failed attempt before the next one begins. A standard-library-only leaf
# for the same reason as ``lambda_deadline`` below: the streamed agentic ladder's decorators
# in ``utils.bedrock_utils`` need it too, from the other side of that import boundary.
from idp_common.failed_attempt import drop_failed_attempt as _drop_failed_attempt

# The invocation's wall clock. Every ladder in this module backs off and retries
# inside a Lambda that will be killed on a fixed deadline, so both of these are
# needed here: a sleep must not outlive the invocation, and an attempt the size of
# the one that just failed must not be BEGUN when what remains cannot hold it. The
# rule has one implementation, in a standard-library-only leaf module, shared with
# the streamed agentic ladder's decorators in ``utils.bedrock_utils``.
#
# It is not imported FROM ``utils.bedrock_utils``, which also exports it, because of
# what that costs at cold start: ``utils/__init__`` imports
# ``idp_common.config.models``, whose package ``__init__`` reaches back here through
# ``configuration_manager`` -> ``merge_utils``. Measured, ``import idp_common.bedrock``
# goes from 526 modules in 0.15 s to 968 in 1.00 s, and starts requiring
# ``idp_common.config`` — which is the import a lean handler pays for before its
# handler body runs, and one of the two chains
# ``tests/unit/test_import_surface_region_free.py`` exists to keep thin.
from idp_common.lambda_deadline import (
    attempt_cannot_finish,
    clamp_sleep_to_budgets,
    remaining_invocation_seconds,
)

# Prompt-template comments ({# ... #}), removed in format_prompt. A standard-
# library-only leaf module for the same reason as ``lambda_deadline`` above.
from idp_common.prompt_comments import strip_prompt_comments

# The shard invocation's time budget. Imported rather than restated, because this
# client's read timeout is one of its terms and a term written in two places is
# exactly how the budget stopped adding up (#1014). ``timeout_budget`` is a leaf
# module that imports nothing, for the same reason as above.
from idp_common.timeout_budget import (
    BOTOCORE_TOTAL_MAX_ATTEMPTS,
    CONFIDENCE_READ_TIMEOUT_SECONDS,
)

from .converse_stream import (
    StreamDeadlineExceeded,
    StreamIncomplete,
    assemble_converse_stream,
    bounded_by_deadline,
    close_stream,
    normalize_stream_error,
    refuse_if_out_of_time,
)
from .guardrail import (  # noqa: F401 - re-exported for existing importers
    GUARDRAIL_ENV_VAR,
    guardrail_config_from_env,
    guardrail_id_and_version_from_env,
    guardrail_invoke_model_params,
)
from .model_utils import (
    BOTOCORE_TRANSIENT_TRANSPORT_ERRORS,
    LONG_CONTEXT_SUFFIX,
    REGION_PREFIXES,
    THROTTLED_HTTP_STATUS,
    get_model_max_output_tokens,
    http_server_error_status,
    is_deterministic_transport_failure,
    metering_model_id,
    parse_max_tokens_limit_from_error,
    parse_model_id,
    resolve_model_id_from_arn,
)
from .openai_responses import invoke_responses_api, is_openai_responses_model
from .session import get_bedrock_session

# Sentinel value for LambdaHook model selection
LAMBDA_HOOK_MODEL_ID = "LambdaHook"

# Every "%" a prompt author wrote, for ``BedrockClient.format_prompt`` to escape
# before it runs the % substitution. An existing "%%" matches ahead of a bare
# "%", so it is carried through unchanged and still renders as one "%".
_LITERAL_PERCENT = re.compile(r"%%|%")


def numeric_usage(usage: Any) -> Dict[str, Any]:
    """The numeric members of a Converse ``usage`` block, for metering.

    Metering values are summed across calls (``merge_metering_data``) and priced
    per unit (``save_reporting_data``), so every value must be a number. Bedrock's
    ``usage`` has grown structured members — ``cacheDetails`` is a list of
    ``{"ttl": "5m", "inputTokens": N}`` cache-write breakdowns — and spreading the
    whole block into metering made every subsequent merge log
    ``unsupported operand type(s) for +: 'int' and 'list'`` and stored the list
    where a count belongs. Booleans are excluded too (they are ints in Python).
    """
    if not isinstance(usage, dict):
        return {}
    return {
        k: v
        for k, v in usage.items()
        if isinstance(v, (int, float)) and not isinstance(v, bool)
    }


# Dummy exception classes for requests timeouts if requests is not available


class _RequestsReadTimeout(Exception):
    """Fallback exception class when requests library is not available."""

    pass


class _RequestsConnectTimeout(Exception):
    """Fallback exception class when requests library is not available."""

    pass


try:
    from requests.exceptions import (
        ConnectTimeout as RequestsConnectTimeout,
    )
    from requests.exceptions import (
        ReadTimeout as RequestsReadTimeout,
    )
except ImportError:
    # Fallback if requests is not available - use dummy exception classes
    RequestsReadTimeout = _RequestsReadTimeout  # type: ignore[misc,assignment]
    RequestsConnectTimeout = _RequestsConnectTimeout  # type: ignore[misc,assignment]

#: What both ladders below retry as a transport failure: botocore's transient
#: transport bases, plus the urllib3 and requests timeouts that can reach a caller
#: without botocore's rewrap.
_TRANSPORT_RETRYABLE_ERRORS: Tuple[type[Exception], ...] = (
    *BOTOCORE_TRANSIENT_TRANSPORT_ERRORS,
    Urllib3ReadTimeoutError,
    RequestsReadTimeout,
    RequestsConnectTimeout,
)


logger = logging.getLogger(__name__)

# Default retry settings
DEFAULT_MAX_RETRIES = 7

#: Retryable codes counted as ``BedrockThrottling`` (the circuit breaker's throttling
#: trigger) and logged as throttling, on both retry ladders. ``"429"`` is the code
#: botocore gives a 429 reply that names no error type, which the ladders retry
#: through ``http_server_error_status`` (#2112).
_THROTTLING_CODES = (
    "ThrottlingException",
    "TooManyRequestsException",
    "RequestLimitExceeded",
    str(THROTTLED_HTTP_STATUS),
)


def _retry_kind(error_code: str, server_error_status: Optional[int]) -> str:
    """What a retry log line calls the error: a 5xx is a server error, unless its
    code says throttling (#2036)."""
    if server_error_status is not None and error_code not in _THROTTLING_CODES:
        return f"server error (HTTP {server_error_status})"
    return "throttling"


DEFAULT_INITIAL_BACKOFF = 2  # seconds
DEFAULT_MAX_BACKOFF = 300  # 5 minutes


# Claude 4.7 and later model base names that don't support
# temperature/top_k/top_p parameters. These parameters are deprecated for these
# models and cause runtime errors. The set covers Claude 4.7, 4.8, and any
# future generations with the same behavior — add new base names here as
# needed (e.g., sonnet-4-7, haiku-4-7, opus-4-9).
#
# NOTE: This set is consulted by BOTH the traditional Bedrock invocation path
# (this file's BedrockClient.invoke_model) AND the agentic extraction path
# (idp_common/extraction/agentic_idp.py::_get_inference_params).
#
# ⚠️ One other place must be decided at the same time, deliberately rather than by
# default: model_utils._HIGH_RES_MODEL_PATTERN, which says whether a model uses
# Claude's high-resolution vision tier (a 4,784-token per-image cap) or the
# standard one (1,568). The two sets happen to be identical today, but they are
# DIFFERENT properties — a future model could reject sampling parameters and still
# tokenize on the standard tier, or the reverse — so neither derives from the
# other. tests/unit/bedrock/test_visual_token_estimate.py fails when they diverge,
# which forces the decision instead of letting a new name inherit whichever answer
# happens to be the default (#994).
_CLAUDE_4_7_BASE_NAMES = {
    "anthropic.claude-opus-4-7",
    "anthropic.claude-opus-4-8",
    # Claude Opus 5 keeps the Opus 4.7/4.8 request surface: temperature/top_p/
    # top_k are rejected (400). Thinking is ON by default on Opus 5 (unlike
    # 4.7/4.8); the Converse path does not send a `thinking` field, so requests
    # run adaptive thinking within max_tokens.
    "anthropic.claude-opus-5",
    # Claude Opus 5.5 keeps the same surface. Verified live on Bedrock Converse
    # (us.anthropic.claude-opus-5-5, us-west-2, 2026-09-23): `temperature` is
    # deprecated for this model, `top_p` is deprecated for this model. Note this
    # set is matched EXACTLY on the base name, so "claude-opus-5" does not cover
    # "claude-opus-5-5" — the entry is required, not decorative.
    "anthropic.claude-opus-5-5",
    # Claude Sonnet 5 shares the Opus-4.7+ request surface: it REJECTS non-default
    # temperature/top_p/top_k (400). IDP's default decoding config sets top_k=5 /
    # top_p=0.0, so Sonnet 5 must be treated like the sampling-param-stripped models
    # (this is a deliberate deviation from Sonnet 4.6, which still accepts them).
    "anthropic.claude-sonnet-5",
    # Claude Sonnet 5.5. The entry is REQUIRED, not redundant: this set is matched
    # EXACTLY on the base name (see is_claude_4_7_model), so "claude-sonnet-5" does
    # not cover "claude-sonnet-5-5" — the same trap the Opus 5.5 comment above
    # names. Verified live on Bedrock Converse (us.anthropic.claude-sonnet-5-5,
    # us-east-1, 2026-10-14): each of `temperature`, `top_p` and `top_k` comes back
    # "is deprecated for this model". IDP's default decoding config sets top_k=5 /
    # top_p=0.0, so without this entry every Sonnet 5.5 request 400s.
    "anthropic.claude-sonnet-5-5",
    # Claude Haiku 5.5 joins the set, and this is the first Haiku to do so —
    # Haiku 4.5 still accepts all three parameters, so "it's a Haiku" is not the
    # rule. Verified live on Bedrock Converse (us.anthropic.claude-haiku-5-5,
    # us-west-2, 2026-10-08): each of `temperature`, `top_p` and `top_k` comes
    # back "is deprecated for this model". IDP's default decoding config sets
    # top_k=5 / top_p=0.0, so without this entry every Haiku 5.5 request fails.
    "anthropic.claude-haiku-5-5",
    # Claude Sonnet 5.6 and Claude Opus 5.6. Both entries are required for the
    # exact-match reason above: neither "claude-sonnet-5" nor "claude-opus-5" covers
    # them here. Verified live on Bedrock Converse (us. profiles, us-east-1,
    # 2026-12-21): `temperature=0.5`, `topP=0.9` and `top_k=5` are each rejected with
    # a ValidationException while the same request without them succeeds. The model
    # cards allow only `temperature` 1.0 or `top_p` 0.99 and do not support `top_k`.
    # Note the rejection text is now a generic "The provided request is not valid"
    # rather than the "is deprecated for this model" the 5.5 models return, so an
    # error message cannot be used to tell this cause from any other.
    "anthropic.claude-sonnet-5-6",
    "anthropic.claude-opus-5-6",
}


def is_claude_4_7_model(model_id: str) -> bool:
    """Check if a model is a Claude 4.7+ variant that doesn't support temperature/top_k/top_p.

    Handles region prefixes (us., eu., global.) and :1m suffix automatically.

    Args:
        model_id: Bedrock model ID (e.g., 'us.anthropic.claude-opus-4-7:1m')

    Inference-profile ARNs are resolved first. Without this, a config naming
    ``arn:...:inference-profile/us.anthropic.claude-sonnet-5`` — the form
    docs/configuration.md recommends for cost allocation, and the only form
    available in GovCloud — would not be recognized, so ``temperature`` would be
    sent to a model that rejects it with a 400. Opaque
    ``application-inference-profile`` ARNs still cannot be resolved offline.

    Returns:
        True if the model is a Claude 4.7+ variant
    """
    # Hand-rolled normalization here would be a second copy of
    # _strip_region_and_1m's rule, and the copy is what went wrong: this branch
    # listed three of the five region prefixes, so a `us-gov.` id kept its prefix,
    # missed the set, and had `temperature` sent to a model that rejects it.
    return _strip_region_and_1m(resolve_model_id_from_arn(model_id)) in (
        _CLAUDE_4_7_BASE_NAMES
    )


# Backwards-compatible alias for internal callers that still reference the
# private name. New code should import `is_claude_4_7_model`.
_is_claude_4_7_model = is_claude_4_7_model


# Claude models that accept the reasoning-effort control
# (output_config.effort: low|medium|high|xhigh|max). Verified live on Bedrock
# Converse: effort measurably changes output tokens on these; Sonnet 4.5 and
# Haiku 4.5 REJECT effort (400). Kept as base names (region prefix + :1m stripped
# by is_claude_effort_model). GPT-5.x reasoning models use the OpenAI Responses
# `reasoning.effort` control instead (see openai_responses.py), not this path.
_CLAUDE_EFFORT_BASE_NAMES = {
    "anthropic.claude-sonnet-5",
    "anthropic.claude-sonnet-4-6",
    "anthropic.claude-opus-4-5",
    "anthropic.claude-opus-4-6",
    "anthropic.claude-opus-4-7",
    "anthropic.claude-opus-4-8",
    "anthropic.claude-opus-5",
    # Opus 5.5 accepts effort (verified live on Converse at both "low" and
    # "xhigh", us-west-2, 2026-09-23) and for it effort is the ONLY thinking
    # control: thinking cannot be disabled at any effort level — see
    # THINKING_ALWAYS_ON_BASE_NAMES below.
    #
    # Its default effort is "medium", one level below the "high" every other model
    # here defaults to. That one is read off the Bedrock model card ("effort level
    # configurable - low, medium, high, xhigh, max; default: medium"), NOT measured:
    # a default cannot be observed from a response, since Converse reports no effort
    # back. Treat it accordingly: it applies only when no effort is sent, which the
    # shipped extraction default ("low") and every benchmark cell avoid, so if the
    # default matters to a decision, set effort explicitly rather than relying on it.
    #
    # This entry is also redundant-by-prefix and kept anyway: the lookup is
    # `base.startswith(name)`, so "anthropic.claude-opus-5-5" already matched via
    # "anthropic.claude-opus-5". Relying on that would make the set silently
    # wrong for any future Opus 5.x that does NOT take effort.
    "anthropic.claude-opus-5-5",
    # Claude Sonnet 5.5, and redundant-by-prefix in the same way: the lookup is
    # `base.startswith(name)`, so "anthropic.claude-sonnet-5-5" already matched via
    # "anthropic.claude-sonnet-5". Listed for the same reason as Opus 5.5 — a future
    # Sonnet 5.x that does NOT take effort has to be decided here rather than
    # inheriting a match. Verified live on Bedrock Converse
    # (us.anthropic.claude-sonnet-5-5, us-east-1, 2026-10-14): all five of
    # low/medium/high/xhigh/max are accepted, and "max" measurably spent more output
    # tokens on the same prompt. Its default is "high" per the Bedrock model card
    # ("effort level configurable - low, medium, high, xhigh, max; default: high"),
    # read rather than measured since Converse reports no effort back — note that is
    # the ordinary default, NOT the "medium" that Opus 5.5 and Haiku 5.5 carry.
    "anthropic.claude-sonnet-5-5",
    "anthropic.claude-fable-5",
    # Claude Haiku 5.5 is the FIRST Haiku to accept effort — Haiku 4.5 rejects it
    # with a 400, and that rejection is the reason the comment above names Haiku
    # 4.5 explicitly. Verified live on Bedrock Converse
    # (us.anthropic.claude-haiku-5-5, us-west-2, 2026-10-08): accepted at both
    # "low" and "max", and "max" measurably spent more output tokens on the same
    # prompt. Its default is "medium" per the Bedrock model card, read rather than
    # measured for the same reason Opus 5.5's is. Unlike Opus 5.5, thinking CAN be
    # disabled here (see _THINKING_ALWAYS_ON_BASE_NAMES), and the model card adds
    # one constraint this file does not model: with thinking disabled the effort
    # level is capped at "high".
    "anthropic.claude-haiku-5-5",
    # Claude Sonnet 5.6 and Claude Opus 5.6, both redundant by prefix (the lookup is
    # `base.startswith(name)`) and listed for the reason given on Opus 5.5. Verified
    # live on Bedrock Converse (us. profiles, us-east-1, 2026-12-21): all five of
    # low/medium/high/xhigh/max are accepted, an unknown level is rejected, and
    # "max" spent more output tokens than "low" on the same prompt on both models.
    # Both model cards give the default as "medium", read rather than measured
    # because Converse reports no effort back. Thinking cannot be disabled on either
    # (see _THINKING_ALWAYS_ON_BASE_NAMES), so effort is their only thinking control.
    "anthropic.claude-sonnet-5-6",
    "anthropic.claude-opus-5-6",
}

# Claude models on which extended thinking cannot be turned off. Verified live on
# Bedrock Converse (us.anthropic.claude-opus-5-5, us-west-2, 2026-09-23):
# ``additionalModelRequestFields.thinking = {"type": "disabled"}`` is rejected with
# '"thinking.type.disabled" is not supported for this model. Use
# "thinking.type.adaptive" and "output_config.effort" to control thinking
# behavior.' Opus 5 accepts a disabled thinking block; Opus 5.5 does not, at any
# effort level.
#
# This file's Converse path never sends a ``thinking`` field, so nothing here
# currently constructs the rejected request — the set exists so that a future
# caller that wants to disable thinking has one place to ask, instead of
# discovering the 400 in production.
#
# Membership does NOT follow from "is a 5.5 model": Claude Haiku 5.5 accepts
# ``thinking = {"type": "disabled"}`` (verified live, us.anthropic.claude-haiku-5-5,
# us-west-2, 2026-10-08) and so is deliberately absent, even though it shares Opus
# 5.5's sampling-parameter surface and its effort control.
#
# Claude Sonnet 5.5 is absent too, and for a THIRD reason that neither of the other
# two illustrates: thinking can be turned off on it, but not with this payload — see
# _THINKING_DISABLE_PAYLOAD_OVERRIDES below. Adding it here would read as "effort is
# the only control", which is false for it.
#
# Claude Sonnet 5.6 and Claude Opus 5.6 are members. Verified live on Bedrock
# Converse (us. profiles, us-east-1, 2026-12-21): both ``{"type": "disabled"}`` and
# Sonnet 5.5's ``{"type": "between_tools"}`` are rejected, while ``{"type":
# "adaptive"}`` is accepted. Both model cards say "adaptive thinking is always on
# and cannot be disabled". So Sonnet 5.6 does NOT inherit Sonnet 5.5's
# between_tools override, and it is absent from that table for that reason.
_THINKING_ALWAYS_ON_BASE_NAMES = {
    "anthropic.claude-opus-5-5",
    "anthropic.claude-sonnet-5-6",
    "anthropic.claude-opus-5-6",
}

#: ``thinking`` payload that turns thinking off, for models where it is NOT the
#: ordinary ``{"type": "disabled"}``.
#:
#: Claude Sonnet 5.5 is the first model here that needs this. Verified live on
#: Bedrock Converse (us.anthropic.claude-sonnet-5-5, us-east-1, 2026-10-14):
#: ``{"type": "disabled"}`` is rejected with 'To turn thinking off on this model,
#: send "thinking": {"type": "between_tools"} instead of {"type": "disabled"}', and
#: ``{"type": "between_tools"}`` is accepted. So the model is neither
#: thinking-always-on (Opus 5.5) nor ordinary (Haiku 5.5): it is a third answer, and
#: a boolean cannot carry it. ``thinking_can_be_disabled`` would be False for it
#: under its own documented contract while being a misleading statement of fact, so
#: the spelling lives here and the boolean keeps meaning what its name says.
_THINKING_DISABLE_PAYLOAD_OVERRIDES: Dict[str, Dict[str, str]] = {
    "anthropic.claude-sonnet-5-5": {"type": "between_tools"},
}


def thinking_can_be_disabled(model_id: str) -> bool:
    """False if thinking cannot be turned off on ``model_id`` at all.

    Lower ``output_config.effort`` is the only way to reduce thinking spend on
    such a model.

    ⚠️ A True answer does NOT mean ``{"type": "disabled"}`` is the payload to send —
    on Claude Sonnet 5.5 that exact value is rejected and ``{"type":
    "between_tools"}`` is what works. Call :func:`thinking_disable_payload` for the
    value rather than constructing one.
    """
    if not model_id:
        return True
    return _strip_region_and_1m(resolve_model_id_from_arn(model_id)) not in (
        _THINKING_ALWAYS_ON_BASE_NAMES
    )


def thinking_disable_payload(model_id: str) -> Optional[Dict[str, str]]:
    """The ``thinking`` field that turns thinking off on ``model_id``.

    Returns None when thinking cannot be turned off at any effort level (see
    :func:`thinking_can_be_disabled`), otherwise the payload to put in
    ``additionalModelRequestFields["thinking"]``.

    This file's Converse path never sends a ``thinking`` field, so nothing here
    currently builds such a request — this exists so a caller that wants to disable
    thinking asks once instead of discovering the 400 in production.
    """
    if not model_id:
        return {"type": "disabled"}
    base = _strip_region_and_1m(resolve_model_id_from_arn(model_id))
    if base in _THINKING_ALWAYS_ON_BASE_NAMES:
        return None
    return _THINKING_DISABLE_PAYLOAD_OVERRIDES.get(base, {"type": "disabled"})


# Effort levels accepted by Claude models. There are now THREE vocabularies on
# this file's paths and no two are the same — see GROK_EFFORT_LEVELS and
# ASTRA_EFFORT_LEVELS. Relative to Claude's set: the OpenAI Responses models
# (GPT-5.x) also allow "minimal" but not "xhigh"/"max"; Grok adds "none" and
# rejects "max"; Astra adds "none" and keeps "max". So no constant here is a
# superset of the others, and none may be reused across families.
CLAUDE_EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")


#: Region / geo prefixes Bedrock cross-region inference profiles use. All five,
#: deliberately — ``us-gov`` and ``apac`` used to be missing here, and their absence
#: was silent in the worst possible direction: a ``us-gov.`` id fell through to the
#: else-branch unchanged, so every base-name gate below reported the PERMISSIVE
#: answer for it. ``is_claude_4_7_model("us-gov.anthropic.claude-opus-5")``
#: returned False, which sends ``temperature`` to a model that rejects it, and
#: ``supports_forced_tool_choice`` returned True for Opus 5.5, which forces a tool
#: call the model refuses. GovCloud is precisely where this matters, because an
#: account-scoped inference-profile ARN is the only way to name a model there —
#: ``resolve_model_id_from_arn`` reduces such an ARN to a ``us-gov.`` id, which is
#: then the input to this function.
#:
#: Imported from ``model_utils`` rather than restated, because a restated copy is
#: exactly what went wrong: four sites hand-rolled this rule and three of them
#: listed only three of the five prefixes.
_REGION_PREFIXES = REGION_PREFIXES


def _strip_region_and_1m(model_id: str) -> str:
    """Normalize a model ID to its base name: strip the region/geo prefix and the
    ``:1m`` suffix. Also tolerates Opus 4.5/4.6 dated/`-v1` foundation IDs by
    matching on a prefix in is_claude_effort_model."""
    parts = model_id.split(".", 1)
    base = parts[1] if len(parts) == 2 and parts[0] in _REGION_PREFIXES else model_id
    if base.endswith(":1m"):
        base = base[:-3]
    return base


def lambda_hook_metering_name(lambda_arn: str) -> str:
    """Reduce a Lambda hook reference to the bare function name for metering.

    The metering key for a Lambda hook is ``{context}/lambda_hook/{name}`` and
    ``name`` MUST be the bare function name, because that is the only part that
    is stable enough to be a pricing key. ``model_lambda_hook_arn`` is normally
    configured as a full ARN (every example in docs/lambda-hook-inference.md is),
    and an ARN embeds the account id and region — so a pricing entry keyed on one
    could never ship as a default, and would break on redeploy to another
    account. Worse, an ARN delimits the function name with ``:``, not ``/``, so
    the ``/``-suffix walk in ``reporting.save_reporting_data._get_unit_cost``
    could never reach it: both shipped hook rows resolved to "unpriced" (see
    GitHub issue #926 / PR #952).

    Accepts, and returns the bare function name for, all four configurable
    forms: a full ARN, a full ARN with an alias or version suffix
    (``...:function:name:PROD``), an already-bare function name, and a bare
    ``name:alias`` / ``name:version`` partial reference.

    That last form is why the ``:``-split runs unconditionally rather than only
    inside the ``:function:`` branch. Lambda accepts ``GENAIIDP-hook:PROD`` as an
    invocation target and nothing in ``model_lambda_hook_arn``'s documentation
    forbids configuring it, but it carries no ``:function:`` to key off — so it
    used to pass through whole and produce the key
    ``.../lambda_hook/GENAIIDP-hook:PROD``, which the '/'-only suffix walk cannot
    split and which therefore resolved to NULL with an UNPRICED warning. The
    unconditional split is safe because a Lambda function name may not contain a
    colon, so there is no legal name for it to truncate.
    """
    name = lambda_arn
    if ":function:" in name:
        # Drop everything up to and including ':function:'.
        name = name.split(":function:")[-1]
    # Drop any alias/version qualifier. Applies to both an ARN-derived name and a
    # bare 'name:alias' partial reference.
    return name.split(":")[0]


def embedding_metering_key(
    context: str, model_id: str, model_lambda_hook_arn: Optional[str] = None
) -> str:
    """The metering key of one embedding request made by ``generate_embedding``.

    ``{context}/lambda_hook/{function name}`` when ``model_id`` is ``LambdaHook``,
    the same key a hook's Converse call is metered under, and
    ``{context}/bedrock/{model}`` otherwise.
    """
    if model_id == LAMBDA_HOOK_MODEL_ID and model_lambda_hook_arn:
        return (
            f"{context}/lambda_hook/{lambda_hook_metering_name(model_lambda_hook_arn)}"
        )
    from .model_utils import metering_model_id

    return f"{context}/bedrock/{metering_model_id(model_id)}"


def validate_lambda_hook_arn(lambda_arn: Optional[str]) -> str:
    """``lambda_arn`` when it names a function a hook call may invoke.

    Every form Lambda accepts as an invocation target is checked: a full ARN,
    an ARN with an alias or version, a bare function name and a bare
    ``name:alias``. The function name must start with ``GENAIIDP-``, the prefix
    the stack's invoke grants are scoped to.

    Raises:
        ValueError: When it is empty, or its function name does not start with
            ``GENAIIDP-``.
    """
    from .lambda_hook_protocol import LambdaHookConfigurationError

    if not lambda_arn:
        raise LambdaHookConfigurationError(
            "model_lambda_hook_arn is required when model is 'LambdaHook'. "
            "Configure the Lambda function ARN in the configuration."
        )
    # The ARN -> function-name parse is lambda_hook_metering_name's, not a
    # second copy of it: two copies of one rule is how the UI's copy of the
    # pricing lookup drifted from the backend's (see PR #952).
    func_name = lambda_hook_metering_name(lambda_arn)
    if not func_name.startswith("GENAIIDP-"):
        raise LambdaHookConfigurationError(
            f"Lambda function name must start with 'GENAIIDP-'. "
            f"Got function name: '{func_name}' from '{lambda_arn}'"
        )
    return lambda_arn


def is_claude_effort_model(model_id: str) -> bool:
    """True if the Claude model accepts output_config.effort.

    Handles region prefixes, :1m, and dated/versioned foundation IDs
    (e.g. anthropic.claude-opus-4-6-v1, ...-4-5-20250514-v1:0) by prefix match.

    Inference-profile ARNs are resolved first, for the same reason
    :func:`is_claude_4_7_model` does it: an account-scoped inference-profile ARN is
    the form ``docs/configuration.md`` recommends for cost allocation and the
    **only** form available in GovCloud, so without this an ARN-named model would
    silently lose its effort setting. That matters most on Claude Opus 5.5, where
    effort is the only thinking control there is — thinking cannot be disabled — so
    dropping it is not a small degradation. Opaque
    ``application-inference-profile`` ARNs still cannot be resolved offline.
    """
    if not model_id:
        return False
    base = _strip_region_and_1m(resolve_model_id_from_arn(model_id))
    return any(base.startswith(name) for name in _CLAUDE_EFFORT_BASE_NAMES)


# ---------------------------------------------------------------------------
# xAI Grok
# ---------------------------------------------------------------------------
# Grok is the first non-Anthropic/non-Nova family to reach the Converse API, so
# several assumptions that held while only Claude and Nova used this path had to
# be generalized. Everything below was verified live against
# ``us.xai.grok-4.6`` on bedrock-runtime Converse in us-west-2 on 2026-09-02:
#
#   * ``inferenceConfig.temperature`` and ``inferenceConfig.topP`` are REJECTED
#     ("This model doesn't support the temperature field"), so Grok joins the
#     sampling-param-stripped set — see ``strips_sampling_params``.
#   * ``maxTokens`` must ride in ``inferenceConfig``. Claude's
#     ``additionalModelRequestFields.max_tokens`` is accepted but SILENTLY
#     IGNORED (a request capped at 100 there returned 135 output tokens).
#     Unknown ``additionalModelRequestFields`` keys are silently ignored too, so
#     the exact carrier matters and a wrong one fails open, not loudly.
#   * Reasoning is always on. The effort carrier is
#     ``additionalModelRequestFields.reasoning.effort``; Claude's
#     ``output_config.effort`` is silently ignored here.
#   * ``document`` content blocks are REJECTED ("This model doesn't support
#     documents") — see ``document_blocks_unsupported_reason``. Images work.
#   * ``toolConfig`` works with all three ``toolChoice`` modes and emits
#     ``toolUse``, so agentic extraction is supported (unlike GPT-5.x).
#   * Explicit ``cachePoint`` blocks raise AccessDeniedException, so Grok is
#     deliberately absent from CACHEPOINT_SUPPORTED_MODELS below. The model card
#     advertises implicit caching, but 4 back-to-back identical 20,033-token
#     prompts all reported ``cacheReadInputTokens=0``, so no caching benefit is
#     claimed.
#   * Flex/Priority service tiers are REJECTED ("The provided service tier is
#     not supported for this model") despite the model card advertising both, so
#     no tier-suffixed Grok IDs are offered.
_GROK_BASE_PREFIX = "xai.grok"

# Effort levels accepted by Grok. NOTE this is NOT the same vocabulary as
# CLAUDE_EFFORT_LEVELS: Grok adds "none" and REJECTS "max" ("Unsupported value:
# 'max' is not supported with the 'us.xai.grok-4.6' model").
GROK_EFFORT_LEVELS = ("none", "low", "medium", "high", "xhigh")


def is_grok_model(model_id: str) -> bool:
    """True if ``model_id`` names an xAI Grok model.

    Handles the ``us.``/``global.`` cross-region inference-profile prefixes.
    Grok has no in-region form on bedrock-runtime — the bare ``xai.grok-4.6`` is
    rejected ("Invocation of model ID xai.grok-4.6 with on-demand throughput
    isn't supported") — but the bare name is matched anyway so the predicate is
    about the family, not the routing.

    Inference-profile **ARNs** are resolved first. This matters more here than
    for the Claude predicates: docs/configuration.md actively recommends passing
    an inference-profile ARN for cost-allocation tagging, and an ARN is the only
    form available in GovCloud. Because Grok's rejections are unconditional (a
    400 on temperature, a hard refusal of document blocks), missing the ARN form
    would fail 100% of requests rather than degrade quietly.

    LIMITATION: ``application-inference-profile/<uuid>`` ARNs are opaque — the
    underlying foundation model cannot be determined without a
    GetInferenceProfile call — so those still return False. A Grok application
    inference profile will therefore bypass these gates.
    """
    if not model_id:
        return False
    resolved = resolve_model_id_from_arn(model_id)
    return _strip_region_and_1m(resolved).startswith(_GROK_BASE_PREFIX)


# ---------------------------------------------------------------------------
# OpenAI GPT-6 Astra
# ---------------------------------------------------------------------------
# IMPORTANT: Astra is NOT on the code path the accelerator's other OpenAI models
# use. GPT-5.4/5.5/5.6 are served ONLY by the ``bedrock-mantle`` Responses API
# (see openai_responses.py); Astra reaches the ordinary ``bedrock-runtime``
# Converse API, so its closest sibling in this file is xAI Grok, not GPT-5.x.
# ``is_openai_responses_model`` matches on ``openai.gpt-5`` and therefore already
# excludes Astra — test_bedrock_astra.py pins that so a future widening of the
# GPT-5.x prefix cannot silently steal this model onto the mantle path.
#
# Everything below was verified live against ``us.openai.gpt-6-astra`` on
# bedrock-runtime Converse in us-west-2 on 2026-09-10, and cross-checked against
# the model card:
#
#   * ``inferenceConfig.temperature`` and ``inferenceConfig.topP`` are REJECTED
#     ("This model doesn't support the temperature field"), so Astra joins the
#     sampling-param-stripped set — see ``strips_sampling_params``.
#   * ``maxTokens`` rides in ``inferenceConfig`` (the Converse-standard carrier,
#     which is already the default for every non-Anthropic family here). The cap
#     is 128,000: a request for 200,000 is rejected naming the real limit
#     ("exceeds the model limit of 131072").
#   * Reasoning is always on. The effort carrier is
#     ``additionalModelRequestFields.reasoning.effort`` — same shape as Grok.
#     Claude's ``output_config.effort`` is REJECTED here rather than ignored
#     ("Unknown parameter: 'output_config'"), and so is a flat
#     ``reasoning_effort`` key, so the carrier must be exactly right.
#   * ``document`` content blocks are REJECTED ("This model doesn't support the
#     document field for user messages") — see
#     ``document_blocks_unsupported_reason``. Images work.
#   * ``toolConfig`` works and emits ``toolUse`` under a forced ``toolChoice``,
#     so agentic and forced-tool extraction are supported (unlike GPT-5.x).
#   * Explicit ``cachePoint`` blocks raise AccessDeniedException, so Astra is
#     absent from CACHEPOINT_SUPPORTED_MODELS below. Unlike Grok, though, its
#     IMPLICIT caching demonstrably works on this path: a repeated 2,707-token
#     prefix billed ``inputTokens=2`` with ``cacheReadInputTokens=2707``. No
#     request change is needed to get it, and the existing metering already
#     records ``cacheReadInputTokens``, so the discount shows up in cost reports
#     without any code change here.
#   * Flex/Priority service tiers are REJECTED ("The provided service tier is
#     not supported for this model"), matching the model card (Standard only), so
#     no tier-suffixed Astra IDs are offered.
#   * There is NO in-region form on bedrock-runtime: the bare ``openai.gpt-6-astra``
#     is rejected ("Invocation of model ID ... with on-demand throughput isn't
#     supported"). Only ``us.`` (US geo) and ``global.`` (worldwide) CRIS profiles
#     work. The bare ID IS valid on ``bedrock-mantle`` in us-west-2 only, which the
#     accelerator deliberately does not use — see the module README.
_ASTRA_BASE_PREFIX = "openai.gpt-6-astra"

# Effort levels accepted by Astra. NOTE this is a THIRD vocabulary: it is
# CLAUDE_EFFORT_LEVELS plus "none", and it differs from GROK_EFFORT_LEVELS at the
# other end — Grok rejects "max" while Astra accepts it. Astra also REJECTS the
# OpenAI Responses level "minimal" ("Unsupported value: 'minimal' is not
# supported with the 'us.openai.gpt-6-astra' model. Supported values are:
# 'none', 'low', 'medium', 'high', 'xhigh', and 'max'"), which is exactly the
# kind of cross-family confusion this separate constant exists to prevent.
ASTRA_EFFORT_LEVELS = ("none", "low", "medium", "high", "xhigh", "max")


def is_astra_model(model_id: str) -> bool:
    """True if ``model_id`` names the OpenAI GPT-6 Astra model.

    Handles the ``us.``/``global.`` cross-region inference-profile prefixes and
    resolves inference-profile **ARNs** first, for the same reason as
    :func:`is_grok_model`: docs/configuration.md recommends the ARN form for
    cost-allocation tagging, and Astra's rejections are unconditional (a 400 on
    ``temperature``, a hard refusal of ``document`` blocks), so failing to
    recognize the ARN form would fail 100% of requests rather than degrade
    quietly.

    LIMITATION: ``application-inference-profile/<uuid>`` ARNs are opaque — the
    underlying foundation model cannot be determined without a
    GetInferenceProfile call — so those still return False. An Astra application
    inference profile will therefore bypass these gates.
    """
    if not model_id:
        return False
    resolved = resolve_model_id_from_arn(model_id)
    return _strip_region_and_1m(resolved).startswith(_ASTRA_BASE_PREFIX)


def strips_sampling_params(model_id: str) -> bool:
    """True if the model REJECTS ``temperature`` / ``topP`` / ``top_k``.

    Covers Claude 4.7+ (where these are deprecated) and the two Converse
    families that return a 400 naming the offending field: xAI Grok and OpenAI
    GPT-6 Astra. Callers must omit the whole ``inferenceConfig`` sampling group
    for these models rather than passing defaults.
    """
    return (
        is_claude_4_7_model(model_id)
        or is_grok_model(model_id)
        or is_astra_model(model_id)
    )


# Converse ``document`` content-block capability gate.
#
# Discovery and any other path that hands Bedrock a whole PDF relies on
# ``document`` blocks. Two families cannot accept them and would otherwise
# silently drop the document and hallucinate an answer, so callers fail loudly
# instead. Kept beside ``tool_config_unsupported_reason`` (same shape) so every
# per-model Converse capability gate lives in one place.
DOCUMENT_BLOCK_UNSUPPORTED_ROUTES: Dict[str, str] = {
    "openai-responses": (
        "OpenAI GPT-5.x models are served by the bedrock-mantle Responses API, "
        "which accepts only text and image input"
    ),
    "xai-grok": (
        "xAI Grok models reject Converse document blocks (\"This model doesn't "
        'support documents"); their input modalities are text and image only'
    ),
    "openai-astra": (
        'OpenAI GPT-6 Astra rejects Converse document blocks ("This model '
        "doesn't support the document field for user messages\"); its input "
        "modalities are text and image only"
    ),
}


def document_blocks_unsupported_reason(model_id: Optional[str]) -> Optional[str]:
    """Explain why ``model_id`` cannot accept Converse ``document`` blocks.

    Returns None when the model can accept them.
    """
    if is_openai_responses_model(model_id):
        return DOCUMENT_BLOCK_UNSUPPORTED_ROUTES["openai-responses"]
    if model_id and is_grok_model(model_id):
        return DOCUMENT_BLOCK_UNSUPPORTED_ROUTES["xai-grok"]
    if model_id and is_astra_model(model_id):
        return DOCUMENT_BLOCK_UNSUPPORTED_ROUTES["openai-astra"]
    return None


def supports_document_blocks(model_id: Optional[str]) -> bool:
    """True if ``model_id`` can accept whole-PDF Converse ``document`` blocks."""
    return document_blocks_unsupported_reason(model_id) is None


# Base model names that support cachePoint (without region prefix)
# Used to check inference profiles by resolving their underlying foundation model
_CACHEPOINT_BASE_MODELS = set()

# Models that support cachePoint functionality.
# NOTE: OpenAI GPT-5.x models (openai.gpt-5.*) are intentionally NOT listed here.
# They are served via the bedrock-mantle Responses API (see openai_responses.py)
# and do not support Bedrock prompt-prefix caching; <<CACHEPOINT>> markers are
# stripped for them during request translation.
# NOTE: OpenAI GPT-6 Astra (openai.gpt-6-astra) is absent for a different reason —
# it reaches Converse, but an explicit cachePoint block raises
# AccessDeniedException. Its IMPLICIT caching works with no request change and is
# already reflected in cacheReadInputTokens metering, so listing it here would
# only break requests, not unlock a discount.
CACHEPOINT_SUPPORTED_MODELS = [
    "us.anthropic.claude-haiku-4-5-20251001-v1:0",
    "us.anthropic.claude-opus-4-5-20251101-v1:0",
    "us.anthropic.claude-opus-4-6-v1",
    "us.anthropic.claude-opus-4-6-v1:1m",
    "us.anthropic.claude-opus-4-7",
    "us.anthropic.claude-opus-4-7:1m",
    "us.anthropic.claude-opus-4-8",
    "us.anthropic.claude-opus-4-8:1m",
    "us.anthropic.claude-opus-5",
    "us.anthropic.claude-opus-5:1m",
    "us.anthropic.claude-opus-5-5",
    "us.anthropic.claude-opus-5-5:1m",
    "us.anthropic.claude-opus-4-1-20250805-v1:0",
    "us.anthropic.claude-sonnet-4-5-20250929-v1:0",
    "us.anthropic.claude-sonnet-4-6",
    "us.anthropic.claude-sonnet-4-6:1m",
    "us.anthropic.claude-sonnet-5",
    "us.anthropic.claude-sonnet-5:1m",
    # Claude Sonnet 5.5. Explicit caching confirmed live rather than read off the
    # card: a cachePoint after a 513-token text block wrote 513 tokens
    # (cacheWriteInputTokens), and 508 tokens wrote nothing (us-east-1,
    # 2026-10-14) — so the card's 512-token minimum is the real floor, which is
    # HALF Sonnet 5's 1,024 (see prompt_cache.py; measured as a pair, Sonnet 5 wrote
    # nothing at 825 tokens and 1,223 at 1,223). Like Haiku 5.5 the id carries no
    # date or ``-v1:0`` suffix and has no ``:1m`` twin:
    # ``us.anthropic.claude-sonnet-5-5:1m`` is not an id Bedrock knows ("The
    # provided model identifier is invalid"), because the 1M window is this model's
    # default rather than an opt-in.
    "us.anthropic.claude-sonnet-5-5",
    "us.anthropic.claude-haiku-4-5-20251001-v1:0",
    # Claude Haiku 5.5. Explicit caching confirmed live rather than inferred from
    # the model card: a >512-token system prefix followed by a cachePoint block
    # returned cacheWriteInputTokens=4683 on the first call and
    # cacheReadInputTokens=4683 on the next two (us-west-2, 2026-10-08). The card
    # publishes a 512-token minimum and 4 checkpoints — see prompt_cache.py.
    # Note the id carries no date or ``-v1:0`` suffix and has no ``:1m`` variant:
    # the 1M window is the default on this model, not an opt-in.
    "us.anthropic.claude-haiku-5-5",
    # Claude Sonnet 5.6 and Claude Opus 5.6. Explicit caching confirmed live
    # (us. profiles, us-east-1, 2026-12-21): a cachePoint after a 513-514 token
    # system prefix wrote that many tokens (cacheWriteInputTokens) and an identical
    # second call read them back, while a 509-511 token prefix wrote nothing. That
    # matches the 512-token minimum and 4 checkpoints both model cards publish. No
    # ":1m" twin and no eu. profile exist for either model ("The provided model
    # identifier is invalid" for both, measured the same day), so only the us. and
    # global. profiles are listed.
    "us.anthropic.claude-sonnet-5-6",
    "us.anthropic.claude-opus-5-6",
    "us.amazon.nova-lite-v1:0",
    "us.amazon.nova-pro-v1:0",
    "us.amazon.nova-2-lite-v1:0",
    "eu.anthropic.claude-haiku-4-5-20251001-v1:0",
    "eu.anthropic.claude-sonnet-4-5-20250929-v1:0",
    "eu.anthropic.claude-sonnet-4-6",
    "eu.anthropic.claude-sonnet-4-6:1m",
    "eu.anthropic.claude-sonnet-5",
    "eu.anthropic.claude-sonnet-5:1m",
    "eu.anthropic.claude-sonnet-5-5",
    "eu.anthropic.claude-haiku-4-5-20251001-v1:0",
    "eu.anthropic.claude-haiku-5-5",
    "eu.anthropic.claude-opus-4-5-20251101-v1:0",
    "eu.anthropic.claude-opus-4-6-v1",
    "eu.anthropic.claude-opus-4-6-v1:1m",
    "eu.anthropic.claude-opus-4-7",
    "eu.anthropic.claude-opus-4-7:1m",
    "eu.anthropic.claude-opus-4-8",
    "eu.anthropic.claude-opus-4-8:1m",
    "eu.anthropic.claude-opus-5",
    "eu.anthropic.claude-opus-5:1m",
    "eu.anthropic.claude-opus-5-5",
    "eu.anthropic.claude-opus-5-5:1m",
    "eu.amazon.nova-lite-v1:0",
    "eu.amazon.nova-pro-v1:0",
    "eu.amazon.nova-2-lite-v1:0",
    "eu.amazon.nova-2-lite-v1:0:priority",
    "eu.amazon.nova-2-lite-v1:0:flex",
    # Canada geo profile of Nova Lite. Measured in ca-central-1 on 2026-10-12: a
    # 7,530-token system prompt followed by a cachePoint wrote 7,530 tokens
    # (cacheWriteInputTokens) and an identical second call read 7,530
    # (cacheReadInputTokens).
    "ca.amazon.nova-lite-v1:0",
    "global.amazon.nova-2-lite-v1:0",
    "global.amazon.nova-2-lite-v1:0:priority",
    "global.amazon.nova-2-lite-v1:0:flex",
    "global.anthropic.claude-haiku-4-5-20251001-v1:0",
    "global.anthropic.claude-haiku-5-5",
    "global.anthropic.claude-sonnet-4-5-20250929-v1:0",
    "global.anthropic.claude-sonnet-4-6",
    "global.anthropic.claude-sonnet-4-6:1m",
    "global.anthropic.claude-sonnet-5",
    "global.anthropic.claude-sonnet-5:1m",
    "global.anthropic.claude-sonnet-5-5",
    "global.anthropic.claude-opus-4-5-20251101-v1:0",
    "global.anthropic.claude-opus-4-6-v1",
    "global.anthropic.claude-opus-4-6-v1:1m",
    "global.anthropic.claude-opus-4-7",
    "global.anthropic.claude-opus-4-7:1m",
    "global.anthropic.claude-opus-4-8",
    "global.anthropic.claude-opus-4-8:1m",
    "global.anthropic.claude-opus-5",
    "global.anthropic.claude-opus-5:1m",
    "global.anthropic.claude-opus-5-5",
    "global.anthropic.claude-opus-5-5:1m",
    "global.anthropic.claude-sonnet-5-6",
    "global.anthropic.claude-opus-5-6",
]

# Converse tool-use (``toolConfig`` / ``toolChoice``) capability gate.
#
# ⚠️ These are now TWO questions, not one, and a model can answer them
# differently: "can this model carry a ``toolConfig`` at all" (this gate) and "can
# the ``toolChoice`` be FORCED to ``any``/``tool``" (FORCED_TOOL_CHOICE_UNSUPPORTED
# below). Claude Opus 5.5 is the model that split them — it takes a toolConfig and
# emits ``toolUse`` under ``toolChoice: auto``, and rejects both forcing modes with
# a 400. Before it, every Converse-reachable family accepted all three modes, so
# one gate covered both and this comment said so.
#
# ⚠️ Nor is the forcing answer a property of the FAMILY, which is the next thing a
# reader assumes once one model splits the two questions. Claude Sonnet 5.5 rejects
# forcing while Claude Sonnet 5 accepts it, so the Sonnet family now spans both
# answers exactly as the Opus family does, and only an exact base-name lookup gets
# that right (``FORCED_TOOL_CHOICE_UNSUPPORTED`` below).
#
# Verified live across the other currently selectable families (Claude
# 3.5/3.7/4.x/5 and Nova Lite / Pro / 2-Lite): all of them accept a ``toolConfig``
# AND all three ``toolChoice`` modes (``auto`` / ``any`` / ``tool``) on the
# Converse API, and actually emit the ``toolUse`` block. The two 5.5 models above,
# and Claude Sonnet 5.6 and Opus 5.6 after them, are the exceptions to the forcing
# half of that, and to that half only: all four still carry a ``toolConfig``.
# So for THIS gate the only real question remains "does this
# model reach Converse at all", and exactly two routes in invoke_model do not. They
# are named here so the exclusions are discoverable and testable rather than buried
# in an `if`.
#
# NOTE: OpenAI GPT-6 Astra is deliberately NOT one of them. It reaches Converse
# and emits ``toolUse`` under a forced ``toolChoice`` (verified live), so it is
# tool-capable even though its GPT-5.x stablemates on the Responses API are not.
#
# NOTE: a forced ``toolChoice`` constrains the response shape on a best-effort
# basis only. The guarantee this client uses is Bedrock structured outputs on
# Converse: a JSON Schema output format in ``outputConfig.textFormat``, enforced by
# constrained decoding and verified live on the models in
# STRUCTURED_OUTPUT_BASE_NAMES below; see ``invoke_model(output_config=...)``.
# ``toolSpec.strict`` and an InvokeModel ``output_config.format`` are not used
# by this repository; both were rejected with "Extra inputs are not
# permitted" on bedrock-runtime when last measured, and neither has been
# re-measured.
TOOL_CONFIG_UNSUPPORTED_ROUTES: Dict[str, str] = {
    "LambdaHook": (
        "the LambdaHook route posts a Converse-shaped payload to a customer-owned "
        "Lambda function, which is not required to implement tool use"
    ),
    "openai-responses": (
        "OpenAI GPT-5.x models are served by the bedrock-mantle Responses API, "
        "which does not accept a Converse toolConfig (it has its own tools schema)"
    ),
}


def tool_config_unsupported_reason(model_id: str) -> Optional[str]:
    """Explain why ``model_id`` cannot carry a Converse ``toolConfig``.

    Args:
        model_id: Bedrock model ID, the ``LambdaHook`` sentinel, or an
            inference profile ARN.

    Returns:
        A human-readable reason string if this model is routed somewhere other
        than the Converse API, or None if a ``toolConfig`` can be used.
    """
    if model_id == LAMBDA_HOOK_MODEL_ID:
        return TOOL_CONFIG_UNSUPPORTED_ROUTES["LambdaHook"]
    if is_openai_responses_model(model_id):
        return TOOL_CONFIG_UNSUPPORTED_ROUTES["openai-responses"]
    return None


def supports_tool_config(model_id: str) -> bool:
    """True if ``model_id`` reaches the Converse API and can carry a toolConfig.

    Callers that want to degrade gracefully (e.g. fall back to a prose schema in
    the prompt) should check this first; passing a ``tool_config`` for a model
    that returns False raises a ValueError rather than silently dropping the
    schema.

    A True answer here does NOT mean the tool call can be FORCED — see
    :func:`forced_tool_choice_unsupported_reason`.
    """
    return tool_config_unsupported_reason(model_id) is None


# Models that accept a Converse ``toolConfig`` but REJECT a forced ``toolChoice``.
#
# Keyed on the base name (region prefix and ``:1m`` stripped) so the us./eu./global.
# profiles and the extended-context variant all resolve to one entry.
#
# Claude Opus 5.5, verified live on Bedrock Converse (us.anthropic.claude-opus-5-5,
# us-west-2, 2026-09-23):
#
#   * ``toolChoice: {"auto": {}}``           -> stopReason ``tool_use``, toolUse emitted.
#   * ``toolChoice: {"any": {}}``            -> ValidationException: 'tool_choice: type
#     "tool" and "any" are not supported for this model.'
#   * ``toolChoice: {"tool": {"name": ...}}`` -> the same ValidationException.
#
# This matters beyond the error message because the extraction forced-tool path
# cannot run on such a model and must fall back to the prose schema — which
# ``forced_tool.should_force_tool`` already knows how to do, recording the reason in
# the section's audit metadata rather than skipping silently. Structured outputs
# (``outputConfig.textFormat``) needs no ``toolChoice`` at all, so both of these
# models can still constrain an extraction that way.
# Claude Sonnet 5.5 is the second entry, and the one that shows this is not an
# Opus-only quirk. Verified live on Bedrock Converse
# (us.anthropic.claude-sonnet-5-5, us-east-1, 2026-10-14) with the same three
# requests: ``auto`` answered with stopReason ``tool_use`` and a toolUse block,
# while ``{"any": {}}`` and ``{"tool": {"name": ...}}`` both returned the identical
# ValidationException Opus 5.5 gives. The key is an EXACT base name, so
# "anthropic.claude-sonnet-5" does not shadow it and Sonnet 5 — which does accept
# both forcing modes — keeps the permissive answer.
FORCED_TOOL_CHOICE_UNSUPPORTED: Dict[str, str] = {
    "anthropic.claude-opus-5-5": (
        "Claude Opus 5.5 accepts a Converse toolConfig but rejects a forced "
        'toolChoice: \'tool_choice: type "tool" and "any" are not supported for '
        "this model.' Use toolChoice auto and steer from the prompt"
    ),
    "anthropic.claude-sonnet-5-5": (
        "Claude Sonnet 5.5 accepts a Converse toolConfig but rejects a forced "
        'toolChoice: \'tool_choice: type "tool" and "any" are not supported for '
        "this model.' Use toolChoice auto and steer from the prompt"
    ),
    # Claude Sonnet 5.6 and Claude Opus 5.6, verified live on Bedrock Converse
    # (us. profiles, us-east-1, 2026-12-21) with the same three requests: ``auto``
    # answered with stopReason ``tool_use`` and a toolUse block, and ``any`` and
    # ``tool`` were both rejected. Both model cards say "tool_choice types auto and
    # none only". The rejection text is now the generic "The provided request is not
    # valid", so the reason below does not quote one.
    "anthropic.claude-sonnet-5-6": (
        "Claude Sonnet 5.6 accepts a Converse toolConfig but rejects a forced "
        "toolChoice (any or tool); its model card allows tool_choice auto and none "
        "only. Use toolChoice auto and steer from the prompt"
    ),
    "anthropic.claude-opus-5-6": (
        "Claude Opus 5.6 accepts a Converse toolConfig but rejects a forced "
        "toolChoice (any or tool); its model card allows tool_choice auto and none "
        "only. Use toolChoice auto and steer from the prompt"
    ),
}


def forced_tool_choice_unsupported_reason(model_id: str) -> Optional[str]:
    """Explain why ``model_id`` cannot take a forced ``toolChoice``.

    Returns None when ``any``/``tool`` forcing is available — including for every
    model this function knows nothing about, because a model that does not reach
    Converse at all is already refused by
    :func:`tool_config_unsupported_reason` and would otherwise be reported twice
    with two different reasons.
    """
    if not model_id:
        return None
    base = _strip_region_and_1m(resolve_model_id_from_arn(model_id))
    return FORCED_TOOL_CHOICE_UNSUPPORTED.get(base)


def supports_forced_tool_choice(model_id: str) -> bool:
    """True if ``model_id`` accepts ``toolChoice`` ``any`` or ``tool``.

    ``toolChoice: auto`` is unaffected and available wherever
    :func:`supports_tool_config` is True.
    """
    return forced_tool_choice_unsupported_reason(model_id) is None


# Bedrock structured outputs (constrained decoding to a JSON Schema) capability
# gate, for the Converse ``outputConfig.textFormat`` carrier.
#
# Support is per model and is published on each Bedrock model card's
# "Capabilities and Features" table. Every Claude model this solution offers lists
# "Structured outputs" as supported there (read 2026-11-10); none of the other
# Converse families here is claimed, so they are refused rather than sent a field
# their card does not promise. An allowlist, not a denylist, because an
# unsupported model answers with a 400 that arrives after the retry ladder, and a
# new model should have to be checked against its card before it is offered.
#
# Keyed on base names and matched by prefix, like _CLAUDE_EFFORT_BASE_NAMES, so
# dated foundation ids (``...-20251001-v1:0``) resolve. Each model is listed even
# where a shorter entry already matches it, to record that it was checked. Prefix
# matching still means a future model that extends a listed stem (a
# ``claude-sonnet-5-7`` under ``claude-sonnet-5``) inherits that entry's answer;
# if its card doesn't list the capability, Bedrock's rejection falls back to the
# prompt path, so the cost is one rejected request, not a failed document.
STRUCTURED_OUTPUT_BASE_NAMES = (
    "anthropic.claude-haiku-4-5",
    "anthropic.claude-haiku-5-5",
    "anthropic.claude-sonnet-4-5",
    "anthropic.claude-sonnet-4-6",
    "anthropic.claude-sonnet-5",
    "anthropic.claude-sonnet-5-5",
    "anthropic.claude-opus-4-5",
    "anthropic.claude-opus-4-6",
    "anthropic.claude-opus-4-7",
    "anthropic.claude-opus-4-8",
    "anthropic.claude-opus-5",
    "anthropic.claude-opus-5-5",
    # Both model cards list "Structured outputs" (read 2026-12-21), and a live
    # outputConfig.textFormat request returned schema-conforming JSON on each
    # (us. profiles, us-east-1, 2026-12-21).
    "anthropic.claude-sonnet-5-6",
    "anthropic.claude-opus-5-6",
)


def _botocore_supports_output_config() -> bool:
    """True if the installed botocore knows Converse's ``outputConfig`` member.

    An older botocore refuses the parameter client-side (``ParamValidationError:
    Unknown parameter in input``) before any request is made, so the capability
    is a property of this runtime as well as of the model. Read from botocore's own
    service model rather than from a version number. A streamed call checks
    ``ConverseStream`` separately (``_botocore_operation_accepts``), so this gate
    stays about the operation every caller uses.
    """
    global _OUTPUT_CONFIG_IN_BOTOCORE
    if _OUTPUT_CONFIG_IN_BOTOCORE is None:
        _OUTPUT_CONFIG_IN_BOTOCORE = _botocore_operation_accepts(
            "Converse", "outputConfig"
        )
    return _OUTPUT_CONFIG_IN_BOTOCORE


_OUTPUT_CONFIG_IN_BOTOCORE: Optional[bool] = None


def _streaming_unsupported(error: ClientError) -> bool:
    """True for the refusal Bedrock gives a model it does not serve on
    ConverseStream: a ``ValidationException`` whose message names streaming. Read
    from the error's own message, which does not echo the request."""
    details = (error.response or {}).get("Error", {})
    message = str(details.get("Message", "")).lower()
    # Both words, so a validation error about the request itself that happens to
    # mention a stream is not sent a second time unstreamed.
    return (
        details.get("Code") == "ValidationException"
        and "stream" in message
        and "support" in message
    )


#: Request shapes Bedrock refused to stream in this process: the model id with the
#: features that can decide it (tools, structured output, a guardrail), since
#: Bedrock refuses some feature combinations rather than a model outright. Later
#: calls of the same shape go unstreamed directly instead of paying a refused
#: ConverseStream each time; a different shape for the same model still streams.
#: Never cleared, on purpose: it holds at most one entry per model and feature
#: combination a container calls, and lives as long as the container does.
_UNSTREAMABLE_SHAPES: set = set()


def _stream_shape(converse_params: Dict[str, Any]) -> tuple:
    """What a cannot-stream refusal is remembered under (``_UNSTREAMABLE_SHAPES``)."""
    return (
        converse_params.get("modelId"),
        "toolConfig" in converse_params,
        "outputConfig" in converse_params,
        "guardrailConfig" in converse_params,
    )


@functools.lru_cache(maxsize=None)
def _botocore_operation_accepts(operation: str, member: str) -> bool:
    """True if the installed botocore's ``bedrock-runtime`` ``operation`` takes the
    input ``member``. False, never an exception, when it cannot be read. Cached:
    it is a property of this runtime."""
    try:
        import botocore.session

        shape = (
            botocore.session.get_session()
            .get_service_model("bedrock-runtime")
            .operation_model(operation)
            .input_shape
        )
        return member in shape.members
    except Exception:  # noqa: BLE001 - a capability probe must not raise
        return False


def structured_output_unsupported_reason(model_id: str) -> Optional[str]:
    """Explain why ``model_id`` cannot take a Converse ``outputConfig.textFormat``.

    Returns None when Bedrock structured outputs can be requested.
    """
    route = tool_config_unsupported_reason(model_id)
    if route:
        return route
    if not model_id:
        return "no model id was given"
    base = _strip_region_and_1m(resolve_model_id_from_arn(model_id))
    if not any(base.startswith(name) for name in STRUCTURED_OUTPUT_BASE_NAMES):
        return (
            f"model '{model_id}' is not listed as supporting Bedrock structured "
            f"outputs (only Claude models whose model card lists the capability "
            f"are; an application-inference-profile ARN cannot be resolved "
            f"offline)"
        )
    if not _botocore_supports_output_config():
        return (
            "the installed botocore does not know the Converse 'outputConfig' "
            "parameter; upgrade boto3/botocore"
        )
    return None


def supports_structured_output(model_id: str) -> bool:
    """True if ``model_id`` can be sent a Converse JSON Schema output format."""
    return structured_output_unsupported_reason(model_id) is None


# Build set of base model names (without region/tier prefixes) for inference profile resolution.
# e.g., "us.anthropic.claude-sonnet-4-6" -> "anthropic.claude-sonnet-4-6"
# and "eu.amazon.nova-2-lite-v1:0:priority" -> "amazon.nova-2-lite-v1:0"
#
# The prefix set is _REGION_PREFIXES, not a local tuple. A hand-rolled ("us",
# "eu", "global") here silently ignored every other geo an entry can carry, so
# the `ca.`, `apac.`, `au.`, `jp.` or `us-gov.` spelling of a cachePoint-capable
# model contributed no base name — and BedrockClient._is_model_cachepoint_supported
# resolves an inference-profile ARN to its foundation model and looks the result
# up in THIS set, so such a model would quietly lose prompt caching when it is
# named by ARN.
#
# Latent when ca.amazon.nova-lite-v1:0 was added (its base is already seeded by
# the us. twin, so the set is the same 23 names either way); the first model
# offered under a geo prefix with no us. twin is what would have made it real.
#
# The tier/version suffix handling is deliberately NOT _strip_region_and_1m():
# that helper strips `:1m`, which here must be KEPT, since a 1m profile is a
# separate entry in the list above.
for _model_id in CACHEPOINT_SUPPORTED_MODELS:
    _parts = _model_id.split(".", 1)
    if len(_parts) == 2 and _parts[0] in _REGION_PREFIXES:
        _base = _parts[1]
        # Strip tier suffixes (:priority, :flex) but keep version suffixes (:0, :1m)
        if _base.endswith(":priority") or _base.endswith(":flex"):
            _base = _base.rsplit(":", 1)[0]
        _CACHEPOINT_BASE_MODELS.add(_base)

# Module-level cache for inference profile -> cachepoint support resolution
_inference_profile_cachepoint_cache: Dict[str, bool] = {}


class BedrockClient:
    """Client for interacting with Amazon Bedrock models and custom Lambda hooks."""

    def __init__(
        self,
        region: Optional[str] = None,
        max_retries: int = DEFAULT_MAX_RETRIES,
        initial_backoff: float = DEFAULT_INITIAL_BACKOFF,
        max_backoff: float = DEFAULT_MAX_BACKOFF,
        metrics_enabled: bool = True,
        lambda_hook_staging_bucket: Optional[str] = None,
    ):
        """
        Initialize a Bedrock client.

        Args:
            region: AWS region (defaults to AWS_REGION, as a caller's
                ``idp_common.deployment_env`` scope binds it or the environment
                holds it)
            max_retries: Maximum number of retry attempts
            initial_backoff: Initial backoff time in seconds
            max_backoff: Maximum backoff time in seconds
            metrics_enabled: Whether to publish metrics
            lambda_hook_staging_bucket: Bucket a ``LambdaHook`` call stages
                inline images and documents in. Defaults to ``WORKING_BUCKET``,
                read at call time.
        """
        from idp_common import deployment_env

        # A caller's deployment scope (the SDK binds the stack's Region per call)
        # before the environment, which is what a Lambda has.
        self.region = region or deployment_env.getenv("AWS_REGION")
        self.max_retries = max_retries
        self.initial_backoff = initial_backoff
        self.max_backoff = max_backoff
        self.metrics_enabled = metrics_enabled
        self._client = None
        self._bedrock_control_client = None
        self._lambda_client = None
        self._s3_client = None
        self._lambda_hook_staging_bucket = lambda_hook_staging_bucket or None

    def _lambda_hook_bucket(self) -> Optional[str]:
        """The bucket a LambdaHook call stages images and documents in."""
        return self._lambda_hook_staging_bucket or os.environ.get("WORKING_BUCKET")

    @property
    def client(self):
        """Lazy-loaded Bedrock client."""
        # ``read_timeout`` is generous because ``converse`` is NON-streaming: it
        # bounds the whole response, not a gap between events, so a large
        # assessment inference legitimately occupies it. A streamed call
        # (``invoke_model(stream=True)``, which simple extraction uses) reads the
        # same value as the bound on each gap between events, and is bounded as a
        # whole by the Lambda deadline instead (``converse_stream``). That makes it
        # the LARGEST single stall a shard invocation can absorb — in ``separate``
        # confidence mode this client runs inside the 900 s shard Lambda — so the
        # value is named in the shard time budget rather than written here (#1014).
        #
        # The attempt count is pinned to one. botocore treats a read timeout as
        # transient and retries it itself, and with no ``retries`` override this
        # client ran in legacy mode, whose default multiplied the timeout above by
        # five inside ONE call to ``_invoke_with_retry`` — which already has its own
        # ladder over exactly the same errors. Two stacked retry layers is what put
        # 600 + 300 = 900 s inside a 900 s function in the first place.
        #
        # Spelled ``total_max_attempts``: in client config botocore's
        # ``max_attempts`` is a RETRY count and is normalised to that key plus one,
        # so ``max_attempts=1`` would still permit two attempts and two read
        # timeouts. See the note in ``idp_common.timeout_budget``.
        config = Config(
            connect_timeout=10,
            read_timeout=CONFIDENCE_READ_TIMEOUT_SECONDS,
            retries={
                "total_max_attempts": BOTOCORE_TOTAL_MAX_ATTEMPTS,
                "mode": "standard",
            },
        )
        if self._client is None:
            self._client = get_bedrock_session(self.region).client(
                "bedrock-runtime", region_name=self.region, config=config
            )
        return self._client

    @property
    def lambda_client(self):
        """Lazy-loaded Lambda client for LambdaHook invocations."""
        # Lambda invocations stay in the calling account, so this client
        # uses default credentials regardless of BEDROCK_ASSUME_ROLE_ARN.
        if self._lambda_client is None:
            # A hook may legitimately run for its whole Lambda timeout — up to
            # the 900s maximum — because it is free to call a slow third-party
            # service (an OCR hook wrapping a hosted VLM API takes tens of
            # seconds per page). boto3 defaults to a 60s read timeout, which
            # abandoned the in-flight invocation and retried it: the hook kept
            # running, a *second* invocation started the same paid work, and the
            # step made no progress. Measured on the Cohere Parse hook, whose
            # pages take 75s at the median, one 5-page document produced 44
            # invocations and zero completed pages.
            #
            # So: wait as long as a hook can possibly run, and turn botocore's
            # own retries off. Retrying an invocation is not free — every
            # attempt re-runs whatever the hook charges for — so it belongs to
            # `_invoke_lambda_hook_with_retry`, which backs off, logs, and knows
            # which errors are worth another attempt.
            # 840s, not the full 900s Lambda maximum: the *calling* function is
            # itself capped at 900s (OCRFunction is), so waiting the same 900
            # would let the caller be killed before botocore ever raises — and
            # Step Functions then retries the whole OCR task, re-running every
            # page's paid call. Leaving 60s of headroom means the timeout
            # surfaces as an error inside the caller, which can log it and fail
            # the page cleanly. A hook is expected to keep its own timeout (and
            # therefore its internal retry budget) below this.
            #
            # ``total_max_attempts``, not ``max_attempts``: the latter is a RETRY
            # count in client config and normalises to one more than it says, so
            # ``max_attempts=1`` permitted a SECOND 840 s invocation — 1,680 s inside
            # a 900 s caller, re-running the hook's paid work, which is precisely
            # what this block exists to prevent.
            config = Config(
                connect_timeout=10,
                read_timeout=840,
                retries={
                    "total_max_attempts": BOTOCORE_TOTAL_MAX_ATTEMPTS,
                    "mode": "standard",
                },
                # OCR fans pages out across worker threads that share this
                # client; the default pool of 10 would serialize them.
                max_pool_connections=50,
            )
            self._lambda_client = boto3.client(
                "lambda", region_name=self.region, config=config
            )
        return self._lambda_client

    @property
    def bedrock_control_client(self):
        """Lazy-loaded Bedrock control plane client for GetInferenceProfile etc."""
        if self._bedrock_control_client is None:
            self._bedrock_control_client = get_bedrock_session(self.region).client(
                "bedrock", region_name=self.region
            )
        return self._bedrock_control_client

    @property
    def s3_client(self):
        """Lazy-loaded S3 client for LambdaHook image uploads."""
        if self._s3_client is None:
            self._s3_client = boto3.client("s3", region_name=self.region)
        return self._s3_client

    def _is_model_cachepoint_supported(self, model_id: str) -> bool:
        """
        Check if a model supports cachePoint, including inference profile resolution.

        For standard model IDs (e.g., "us.anthropic.claude-sonnet-4-6"), checks
        the CACHEPOINT_SUPPORTED_MODELS list directly.

        For inference profile ARNs (containing "inference-profile" or
        "application-inference-profile"), resolves the underlying foundation
        model via the GetInferenceProfile API and checks if that base model
        supports cachePoint. Results are cached to avoid repeated API calls.

        Args:
            model_id: Bedrock model ID or inference profile ARN

        Returns:
            True if the model (or underlying model for inference profiles) supports cachePoint
        """
        # Fast path: direct match against the known list
        if model_id in CACHEPOINT_SUPPORTED_MODELS:
            return True

        # Check if this is an inference profile ARN
        if "inference-profile" not in model_id:
            return False

        # Check module-level cache
        if model_id in _inference_profile_cachepoint_cache:
            cached = _inference_profile_cachepoint_cache[model_id]
            logger.debug(
                f"Inference profile cachepoint support (cached): {model_id} -> {cached}"
            )
            return cached

        # Resolve the inference profile to its underlying foundation model
        try:
            response = self.bedrock_control_client.get_inference_profile(
                inferenceProfileIdentifier=model_id
            )
            models = response.get("models", [])
            if not models:
                logger.warning(
                    f"Inference profile {model_id} has no models listed. "
                    "Cannot determine cachePoint support."
                )
                _inference_profile_cachepoint_cache[model_id] = False
                return False

            # Extract the base model name from the first model's ARN.
            # Model ARN format: arn:aws:bedrock:<region>::foundation-model/<base-model-name>
            # e.g., "arn:aws:bedrock:us-east-1::foundation-model/anthropic.claude-sonnet-4-6"
            first_model_arn = models[0].get("modelArn", "")
            if "foundation-model/" in first_model_arn:
                base_model_name = first_model_arn.split("foundation-model/")[-1]
            else:
                logger.warning(
                    f"Cannot parse foundation model from ARN: {first_model_arn}"
                )
                _inference_profile_cachepoint_cache[model_id] = False
                return False

            supported = base_model_name in _CACHEPOINT_BASE_MODELS
            _inference_profile_cachepoint_cache[model_id] = supported

            logger.info(
                f"Resolved inference profile {model_id} -> "
                f"foundation model '{base_model_name}' -> "
                f"cachePoint {'supported' if supported else 'not supported'}"
            )
            return supported

        except ClientError as e:
            error_code = e.response["Error"]["Code"]
            logger.warning(
                f"Failed to resolve inference profile {model_id} for cachePoint check "
                f"({error_code}): {e}. Disabling cachePoint for this model."
            )
            _inference_profile_cachepoint_cache[model_id] = False
            return False
        except Exception as e:
            logger.warning(
                f"Unexpected error resolving inference profile {model_id} "
                f"for cachePoint check: {e}. Disabling cachePoint for this model."
            )
            _inference_profile_cachepoint_cache[model_id] = False
            return False

    def __call__(
        self,
        model_id: str,
        system_prompt: Union[str, List[Dict[str, str]]],
        content: List[Dict[str, Any]],
        temperature: Union[float, str] = 0.0,
        top_k: Optional[Union[float, str]] = None,
        top_p: Optional[Union[float, str]] = None,
        max_tokens: Optional[Union[int, str]] = None,
        max_retries: Optional[int] = None,
        context: str = "Unspecified",
        service_tier: Optional[str] = None,
        model_lambda_hook_arn: Optional[str] = None,
        reasoning_effort: Optional[str] = None,
        tool_config: Optional[Dict[str, Any]] = None,
        tool_choice: Optional[Dict[str, Any]] = None,
        output_config: Optional[Dict[str, Any]] = None,
        stream: bool = False,
        stream_watch: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        """
        Make the instance callable with the same signature as the original function.

        This allows instances to be used as drop-in replacements for the function.

        Args:
            model_id: The Bedrock model ID (e.g., 'us.anthropic.claude-sonnet-4-6')
            system_prompt: The system prompt as string or list of content objects
            content: The content for the user message (can include text and images)
            temperature: The temperature parameter for model inference (float or string)
            top_k: Optional top_k parameter (float or string)
            top_p: Optional top_p parameter (float or string)
            max_tokens: Optional max_tokens parameter (int or string)
            max_retries: Optional override for the instance's max_retries setting
            service_tier: Optional service tier (priority, standard, flex)
            tool_config: Optional Converse toolConfig (see invoke_model)
            tool_choice: Optional Converse toolChoice (see invoke_model)
            output_config: Optional Converse outputConfig (see invoke_model)
            stream: Stream the call (see invoke_model)
            stream_watch: Stop a streamed reply early (see invoke_model)

        Returns:
            Bedrock response object with metering information
        """
        # Use instance max_retries if not overridden
        effective_max_retries = (
            max_retries if max_retries is not None else self.max_retries
        )

        return self.invoke_model(
            model_id=model_id,
            system_prompt=system_prompt,
            content=content,
            temperature=temperature,
            top_k=top_k,
            top_p=top_p,
            max_tokens=max_tokens,
            max_retries=effective_max_retries,
            context=context,
            service_tier=service_tier,
            model_lambda_hook_arn=model_lambda_hook_arn,
            reasoning_effort=reasoning_effort,
            tool_config=tool_config,
            tool_choice=tool_choice,
            output_config=output_config,
            stream=stream,
            stream_watch=stream_watch,
        )

    def _preprocess_content_for_cachepoint(
        self, content: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """
        Process content list to handle <<CACHEPOINT>> tags in text elements.

        For text elements containing <<CACHEPOINT>> tags, this function will split the text
        and insert cachePoint elements at the tag positions.

        Args:
            content: The content list for the user message (can include text and images)

        Returns:
            Processed content list with cachePoint elements inserted
        """
        if not content:
            return content

        processed_content = []
        cachepoint_count = 0

        for item in content:
            # If it's a text element, check for <<CACHEPOINT>> tags
            if (
                "text" in item
                and isinstance(item["text"], str)
                and "<<CACHEPOINT>>" in item["text"]
            ):
                # Log that we found a cachepoint tag
                logger.debug(
                    f"Found <<CACHEPOINT>> tags in text content: {item['text'][:50]}..."
                )

                # Split the text by the tag
                text_parts = item["text"].split("<<CACHEPOINT>>")
                logger.debug(
                    f"Split text into {len(text_parts)} parts at cachepoint tags"
                )

                # Add each text part interspersed with cachePoint elements
                for i, text_part in enumerate(text_parts):
                    # Only add non-empty text parts
                    if text_part:
                        # Count words in this part
                        word_count = len(text_part.split())
                        logger.debug(f"Text part {i + 1}: {word_count} words")
                        processed_content.append({"text": text_part})
                    else:
                        logger.debug(f"Text part {i + 1}: Empty, skipping")

                    # Add cachePoint after each text part except the last one
                    if i < len(text_parts) - 1:
                        cachepoint_count += 1
                        logger.debug(
                            f"Inserting cachePoint #{cachepoint_count} after text part {i + 1}"
                        )
                        processed_content.append({"cachePoint": {"type": "default"}})
            else:
                # If not a text element or no tags, add it as is
                content_type = (
                    "text"
                    if "text" in item
                    else "image"
                    if "image" in item
                    else "other"
                )
                logger.debug(
                    f"No cachepoint tags in {content_type} content, passing through unchanged"
                )
                processed_content.append(item)

        if cachepoint_count > 0:
            logger.info(
                f"Processed content with {cachepoint_count} cachepoint insertions"
            )

        return processed_content

    @staticmethod
    def _reject_invalid_tool_property_names(tool_config: Dict[str, Any]) -> None:
        """Fail locally on property names Bedrock will reject, naming the fix.

        Bedrock enforces ``^[a-zA-Z0-9_.-]{1,64}$`` on ``inputSchema`` property
        keys, so a document class authored for humans (``"Account Number"``) is
        rejected — four shipped presets contain such names (GitHub #709). Left to
        the service, that surfaces as a ``ValidationException`` from deep inside a
        retry ladder, naming a JSON path rather than a config field.

        This does NOT sanitize on the caller's behalf. Renaming here would hand
        back a response keyed by names the caller never asked for, with no map to
        reverse it — silently renaming every field of every extraction. The caller
        must sanitize *and* keep the map, so it can restore the authored names:

            from idp_common.bedrock.tool_schema import (
                restore_names, sanitize_tool_schema,
            )
            clean, name_map = sanitize_tool_schema(class_schema)
            ...  # send `clean` as the toolSpec inputSchema
            fields = restore_names(model_output, name_map)

        Raises:
            ValueError: naming the offending property paths and the helper.
        """
        from idp_common.bedrock.tool_schema import (
            find_document_metadata_keywords,
            find_invalid_property_names,
        )

        offenders: List[str] = []
        metadata: List[str] = []
        for tool in tool_config.get("tools") or []:
            if not isinstance(tool, dict):
                continue
            spec = tool.get("toolSpec")
            if not isinstance(spec, dict):
                continue
            schema = (spec.get("inputSchema") or {}).get("json")
            for path in find_invalid_property_names(schema):
                offenders.append(f"{spec.get('name', '?')}::{path}")
            for path in find_document_metadata_keywords(schema):
                metadata.append(f"{spec.get('name', '?')}::{path}")

        if metadata:
            # Bedrock meta-validates the schema itself: `$id` must be an RFC 3986
            # URI-reference, and an IDP class schema sets `$id` to the class NAME,
            # so a class like "Policy Application Form" fails on the spaces. That
            # surfaced as a ValidationException naming a JSON path, from inside the
            # retry ladder, after the request was already billed.
            raise ValueError(
                f"tool_config carries schema-DOCUMENT metadata that Bedrock "
                f"meta-validates and will reject: {', '.join(metadata[:8])}. "
                f"These keywords ($id/$schema/$anchor/$comment and x-aws-idp-* "
                f"extensions) constrain nothing, so strip them with "
                f"idp_common.bedrock.tool_schema.strip_non_wire_keywords() (already "
                f"applied by sanitize_tool_schema)."
            )

        if offenders:
            shown = ", ".join(offenders[:8])
            more = f" (+{len(offenders) - 8} more)" if len(offenders) > 8 else ""
            raise ValueError(
                f"tool_config contains {len(offenders)} name(s) that cannot go on "
                f"the wire as-is (must match ^[a-zA-Z0-9_.-]{{1,64}}$): {shown}{more}. "
                f"Property names Bedrock rejects outright; a $defs definition name "
                f"Bedrock accepts but Claude Sonnet 5 will not resolve the $ref to "
                f"(#783). "
                f"Run idp_common.bedrock.tool_schema.sanitize_tool_schema() on the "
                f"class schema and idp_common.bedrock.tool_schema.restore_names() "
                f"on the response — refusing to rename fields silently, which "
                f"would change every extracted field name with no way back. Note "
                f"Bedrock only validates the TOP level, so nested offenders listed "
                f"here would be accepted today and break later."
            )

    @staticmethod
    def _resolve_tool_config(
        model_id: str,
        tool_config: Optional[Dict[str, Any]],
        tool_choice: Optional[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        """Validate and merge the tool-use parameters into one ``toolConfig``.

        Returns None when neither parameter was supplied, so the Converse request
        is left exactly as it was before tool support existed.

        Args:
            model_id: The model ID (or ``LambdaHook`` sentinel) being invoked.
            tool_config: Converse ``toolConfig`` dict, or None.
            tool_choice: Converse ``toolChoice`` dict to merge in, or None.

        Returns:
            The effective ``toolConfig`` to put on the wire, or None.

        Raises:
            ValueError: If the model does not reach the Converse API, if the
                model rejects a forced ``toolChoice``, or if ``tool_choice`` was
                given without ``tool_config``.
        """
        if tool_config is None and tool_choice is None:
            return None

        reason = tool_config_unsupported_reason(model_id)
        if reason:
            raise ValueError(
                f"tool_config/tool_choice is not supported for model "
                f"'{model_id}': {reason}. Refusing to drop the tool schema "
                f"silently — check supports_tool_config(model_id) first and use "
                f"a prompt-based schema for this model."
            )

        if tool_config is None:
            raise ValueError(
                "tool_choice was provided without tool_config. The Converse API "
                "rejects a toolChoice with no tools; pass the toolConfig that "
                "declares the tool being chosen."
            )

        BedrockClient._reject_invalid_tool_property_names(tool_config)

        # A forced choice (``any``/``tool``) is a separate capability from carrying a
        # toolConfig at all, and Claude Opus 5.5 has the first without the second.
        # Refuse rather than let Bedrock answer with a ValidationException: the 400
        # arrives only after the retry budget has been spent on a request that can
        # never succeed, and its message does not say what to do instead.
        # ``auto`` is always allowed.
        #
        # Checked against the EFFECTIVE choice, before the `tool_choice is None`
        # return below, because a ``toolChoice`` may arrive either as the parameter
        # or embedded in ``tool_config`` — the conflict warning further down exists
        # precisely because both shapes are supported. Guarding only the parameter
        # would leave the embedded form going to the wire unchecked, which is the
        # shape a caller outside this repository is most likely to use, since
        # ``toolChoice`` is a member of ``toolConfig`` in the Converse API itself.
        effective_choice = (
            tool_choice if tool_choice is not None else tool_config.get("toolChoice")
        )
        if effective_choice and not {"any", "tool"}.isdisjoint(effective_choice):
            forced_reason = forced_tool_choice_unsupported_reason(model_id)
            if forced_reason:
                raise ValueError(
                    f"A forced toolChoice ({sorted(effective_choice)}) is not "
                    f"supported for model '{model_id}': {forced_reason}. Check "
                    f"supports_forced_tool_choice(model_id) first — "
                    f"toolChoice {{'auto': {{}}}} works on this model, and the "
                    f"extraction forced-tool path falls back to the prose schema."
                )

        if tool_choice is None:
            return tool_config

        # Shallow copy: callers are expected to reuse one deterministic,
        # per-class toolConfig object (see the prompt-cache note in
        # invoke_model), so never mutate what we were handed.
        merged = dict(tool_config)
        existing_choice = merged.get("toolChoice")
        if existing_choice is not None and existing_choice != tool_choice:
            logger.warning(
                "Both tool_config['toolChoice'] (%s) and the tool_choice "
                "parameter (%s) were provided; the tool_choice parameter wins.",
                existing_choice,
                tool_choice,
            )

        merged["toolChoice"] = tool_choice
        return merged

    @staticmethod
    def _resolve_output_config(
        model_id: str, output_config: Optional[Dict[str, Any]]
    ) -> Optional[Dict[str, Any]]:
        """Validate a Converse ``outputConfig`` before anything is sent.

        Returns None when none was supplied, so the request is unchanged.

        Raises:
            ValueError: if the model cannot take structured outputs (a non-Converse
                route, a model whose card does not list the capability, or a
                botocore too old to know the parameter), or if the dict is not a
                ``textFormat`` JSON Schema format. Refused locally rather than left
                to Bedrock, because an unsupported request is a 400 that arrives
                after the retry ladder, and a dropped format would return
                unconstrained text that looks like a constrained answer.
        """
        if output_config is None:
            return None
        reason = structured_output_unsupported_reason(model_id)
        if reason:
            raise ValueError(
                f"output_config (structured outputs) is not supported for model "
                f"'{model_id}': {reason}. Check supports_structured_output("
                f"model_id) first and use a prompt-described schema for this model."
            )
        text_format = (
            output_config.get("textFormat") if isinstance(output_config, dict) else None
        )
        schema = (
            ((text_format or {}).get("structure") or {}).get("jsonSchema") or {}
        ).get("schema")
        if not isinstance(schema, str):
            raise ValueError(
                "output_config must be a Converse outputConfig of the form "
                "{'textFormat': {'type': 'json_schema', 'structure': {'jsonSchema': "
                "{'schema': '<JSON string>', 'name': ...}}}}; build it with "
                "idp_common.bedrock.structured_output.converse_output_config()."
            )
        return output_config

    def invoke_model(
        self,
        model_id: str,
        system_prompt: Union[str, List[Dict[str, str]]],
        content: List[Dict[str, Any]],
        temperature: Union[float, str] = 0.0,
        top_k: Optional[Union[float, str]] = 5,
        top_p: Optional[Union[float, str]] = 0.1,
        max_tokens: Optional[Union[int, str]] = None,
        max_retries: Optional[int] = None,
        context: str = "Unspecified",
        service_tier: Optional[str] = None,
        model_lambda_hook_arn: Optional[str] = None,
        reasoning_effort: Optional[str] = None,
        tool_config: Optional[Dict[str, Any]] = None,
        tool_choice: Optional[Dict[str, Any]] = None,
        output_config: Optional[Dict[str, Any]] = None,
        stream: bool = False,
        stream_watch: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        """
        Invoke a Bedrock model or custom Lambda hook with retry logic.

        When model_id is 'LambdaHook', the request is routed to the specified
        Lambda function instead of Bedrock. The Lambda receives a Converse API-compatible
        payload and must return a Converse API-compatible response.

        Args:
            model_id: The Bedrock model ID (e.g., 'us.anthropic.claude-sonnet-4-6')
                      Use 'LambdaHook' to invoke a custom Lambda function instead.
            system_prompt: The system prompt as string or list of content objects
            content: The content for the user message (can include text and images)
            temperature: The temperature parameter for model inference (float or string)
            top_k: Optional top_k parameter (float or string)
            top_p: Optional top_p parameter (float or string)
            max_tokens: Optional max_tokens parameter (int or string)
            max_retries: Optional override for the instance's max_retries setting
            service_tier: Optional service tier (priority, standard, flex)
            model_lambda_hook_arn: Lambda function ARN (required when model_id is 'LambdaHook')
            reasoning_effort: Reasoning effort for OpenAI Responses models
                (minimal/low/medium/high). Ignored by other model families.
            tool_config: Optional Converse ``toolConfig`` dict, passed through
                verbatim, e.g.::

                    {"tools": [{"toolSpec": {
                        "name": "extract_fields",
                        "description": "...",
                        "inputSchema": {"json": {...JSON Schema...}},
                    }}]}

                Omitted from the request entirely when None (the default), so the
                request is byte-identical to a call that never passed it.
            tool_choice: Optional Converse ``toolChoice`` dict, e.g.
                ``{"tool": {"name": "extract_fields"}}``, ``{"any": {}}`` or
                ``{"auto": {}}``. This is a *member of* ``toolConfig`` in the
                Converse API; it is accepted separately here purely as a
                convenience and is merged into a shallow copy of ``tool_config``
                (the caller's dict is never mutated). If ``tool_config`` already
                carries a ``toolChoice``, this parameter wins and a warning is
                logged. Requires ``tool_config``: passing ``tool_choice`` alone
                raises ValueError, because Converse rejects a ``toolChoice``
                with no tools.
            output_config: Optional Converse ``outputConfig`` dict requesting
                Bedrock structured outputs — constrained decoding that
                guarantees the reply is JSON matching a JSON Schema. Build it
                with ``structured_output.converse_output_config()`` from a schema
                that has been through ``structured_output.prepare_schema()``.
                Omitted from the request when None (the default).
            stream: Call ``converse_stream`` instead of ``converse`` and assemble
                the events into the response ``converse`` returns. The client's
                read timeout then bounds the gap between events rather than the
                whole response, so a long generation that keeps arriving does not
                time out. Mid-stream error events are retried like the same
                errors at request time. Ignored for a Lambda hook and an OpenAI
                Responses model. Default False.
            stream_watch: With ``stream``, a callable returning a new watch for
                each attempt: an object whose ``feed(text)`` reads each delta of
                the reply and returns True to stop it
                (``converse_stream.assemble_converse_stream``). A stopped reply
                has the ``stopReason`` ``stopped_by_watch``, carries the watch's
                ``fired`` value as ``stoppedByWatch`` and has no ``usage``.
                Ignored when the call is not streamed.

        Returns:
            Response object with metering information (same format for both Bedrock and Lambda)

        Raises:
            ValueError: If ``tool_config``/``tool_choice`` is passed for a model
                that does not reach the Converse API — the ``LambdaHook``
                sentinel or an OpenAI GPT-5.x Responses model. The schema is
                never silently dropped; use ``supports_tool_config(model_id)``
                to branch beforehand if you need a text fallback.
            ValueError: If ``output_config`` is passed for a model that cannot
                take structured outputs (see
                ``structured_output_unsupported_reason``).

        Tool-use notes (read before adding a caller):
            * **Response may still be text.** Even with a forced ``toolChoice``,
              treat a text answer as possible: use
              ``extract_tool_use_from_response()`` and fall back to
              ``extract_text_from_response()`` when it returns None.
            * **A forced ``toolChoice`` is best effort, not a guarantee.** It
              constrains the shape a model is steered toward and the result must
              still be validated. The guarantee is Bedrock structured outputs:
              ``output_config`` here (Converse ``outputConfig.textFormat``),
              with a schema that fits the subset and limits that
              ``structured_output.prepare_schema`` enforces. ``"strict": true``
              on a ``toolSpec`` is not a substitute: it was rejected
              (``Extra inputs are not permitted``) when last measured, and
              nothing here sends it.
            * **Property names must be sanitized by the caller.** Converse
              rejects *top-level* ``inputSchema.json.properties`` keys that do
              not match ``^[a-zA-Z0-9_.-]{1,64}$`` — so a key like
              ``"Account Number"`` fails with
              ``Property keys should match pattern ...``. Several shipped class
              schemas contain such names. This method does NOT sanitize; the
              caller must rename and map back (a shared sanitizer is planned).
              Sanitize recursively even though only the top level is enforced
              today.
            * **Keep the toolConfig deterministic per class.** Tools render
              *before* ``system`` in the prompt-cache prefix, so changing the
              tool schema invalidates the entire cached prefix (system prompt
              included). A per-class, stable ``toolConfig`` caches fine; a
              per-request one destroys cache hits silently.
        """
        # Resolve tool-use plumbing BEFORE any routing, so that a caller who
        # passes a schema to a non-Converse route fails loudly here instead of
        # getting a plausible-looking free-text answer with no schema applied.
        effective_tool_config = self._resolve_tool_config(
            model_id=model_id, tool_config=tool_config, tool_choice=tool_choice
        )
        effective_output_config = self._resolve_output_config(
            model_id=model_id, output_config=output_config
        )

        # Route to Lambda hook if model_id is LambdaHook
        if model_id == LAMBDA_HOOK_MODEL_ID:
            return self._invoke_lambda_hook(
                lambda_arn=model_lambda_hook_arn,
                system_prompt=system_prompt,
                content=content,
                temperature=temperature,
                top_k=top_k,
                top_p=top_p,
                max_tokens=max_tokens,
                max_retries=max_retries,
                context=context,
            )

        # Use instance max_retries if not overridden
        effective_max_retries = (
            max_retries if max_retries is not None else self.max_retries
        )

        # Route OpenAI GPT-5.x models to the bedrock-mantle Responses API. These
        # models do NOT support the Converse API used below; they are served via
        # an OpenAI-compatible REST endpoint. The backend translates the same
        # (system_prompt, content) inputs and returns the identical
        # {"response": ..., "metering": ...} structure, so callers are unaffected.
        # Prompt caching is handled inside openai_responses.py: GPT-5.4/5.5 cache
        # automatically (markers stripped); GPT-5.6 translates <<CACHEPOINT>>
        # markers into explicit prompt_cache_breakpoint fields. (This is separate
        # from CACHEPOINT_SUPPORTED_MODELS, which governs the Converse path only.)
        if is_openai_responses_model(model_id):
            return invoke_responses_api(
                client=self,
                model_id=model_id,
                system_prompt=system_prompt,
                content=content,
                max_tokens=max_tokens,
                max_retries=effective_max_retries,
                context=context,
                reasoning_effort=reasoning_effort,
            )

        # Track total requests
        self._put_metric("BedrockRequestsTotal", 1)

        # Format system prompt if needed
        if isinstance(system_prompt, str):
            formatted_system_prompt = [{"text": system_prompt}]
        else:
            formatted_system_prompt = system_prompt

        # Check for cachePoint tags in content
        has_cachepoint_tags = any(
            "text" in item
            and isinstance(item["text"], str)
            and "<<CACHEPOINT>>" in item["text"]
            for item in content
        )

        if has_cachepoint_tags:
            if self._is_model_cachepoint_supported(model_id):
                # Process content for cachePoint tags with supported model
                processed_content = self._preprocess_content_for_cachepoint(content)
                logger.info(
                    f"Applied cachePoint processing for supported model: {model_id}"
                )
            else:
                # For unsupported models, just remove the <<CACHEPOINT>> tags but keep content intact
                processed_content = []
                for item in content:
                    if (
                        "text" in item
                        and isinstance(item["text"], str)
                        and "<<CACHEPOINT>>" in item["text"]
                    ):
                        # Remove the cachepoint tags but keep the text
                        clean_text = item["text"].replace("<<CACHEPOINT>>", "")
                        processed_content.append({"text": clean_text})
                        logger.warning(
                            f"Removed <<CACHEPOINT>> tags for unsupported model: {model_id}. "
                            "CachePoint is supported for standard cross-region inference profiles "
                            "and application inference profiles that wrap supported foundation models."
                        )
                    else:
                        # Pass through unchanged
                        processed_content.append(item)
        else:
            # No cachepoint tags, use content as is
            processed_content = content

        # Build message
        message = {"role": "user", "content": processed_content}
        messages = [message]

        # Convert temperature to float if it's a string
        if isinstance(temperature, str):
            try:
                temperature = float(temperature)
            except ValueError:
                logger.warning(
                    f"Failed to convert temperature value '{temperature}' to float. Using default 0.0"
                )
                temperature = 0.0

        # Claude 4.7+, xAI Grok and OpenAI GPT-6 Astra don't support temperature,
        # top_k, or top_p: deprecated on Claude, hard-rejected with a 400 on the
        # other two.
        is_claude_4_7 = _is_claude_4_7_model(model_id)
        if strips_sampling_params(model_id):
            inference_config = {}
            logger.info(
                f"Skipping temperature/top_p for {model_id} "
                "(these parameters are rejected or deprecated for this model)"
            )
        else:
            # Initialize inference config with temperature
            inference_config = {"temperature": temperature}

            # Handle top_p parameter - use top_p if it's positive, otherwise use temperature
            # Some models don't allow both temperature and top_p to be specified
            # This allows temperature=0.0 for deterministic output (recommended by Anthropic)
            if top_p is not None:
                # Convert top_p to float if it's a string
                if isinstance(top_p, str):
                    try:
                        top_p = float(top_p)
                    except ValueError:
                        logger.warning(
                            f"Failed to convert top_p value '{top_p}' to float. Not using top_p."
                        )
                        top_p = None

                # Only use top_p if it's positive (greater than 0)
                if top_p is not None and top_p > 0:
                    inference_config["topP"] = top_p
                    # Remove temperature when using top_p to avoid conflicts
                    del inference_config["temperature"]
                    logger.debug(
                        f"Using top_p={top_p} for inference (temperature ignored)"
                    )
                else:
                    logger.debug(
                        f"Using temperature={temperature} for inference (top_p is 0 or None)"
                    )

        # Handle max_tokens parameter
        if max_tokens is not None:
            # Convert max_tokens to int if it's a string
            if isinstance(max_tokens, str):
                try:
                    max_tokens = int(max_tokens)
                except ValueError:
                    logger.warning(
                        f"Failed to convert max_tokens value '{max_tokens}' to int. Not using max_tokens."
                    )
                    max_tokens = None

        # Always request the model's maximum output when no explicit value is
        # given. Bedrock's default-when-omitted is a small truncating value
        # (measured 4096 for Claude, 2000 for Nova) — there is no "use model max"
        # sentinel in the Converse API, so we set it explicitly from the single
        # source of truth (model_config_limits.yaml). Completeness matters more
        # than an output cap for this accelerator's extraction/confidence passes.
        if max_tokens is None:
            try:
                max_tokens = get_model_max_output_tokens(model_id)
            except (ValueError, FileNotFoundError):
                # Unknown model, or limits file unavailable in this runtime: leave
                # max_tokens unset. If Bedrock truncates or rejects, the over-limit
                # retry below recovers the real cap.
                logger.warning(
                    "Could not resolve maxTokens for %s (missing entry or "
                    "model_config_limits.yaml unavailable); Bedrock default "
                    "applies.",
                    model_id,
                )

        # Place maxTokens on the carrier the model actually honors.
        #
        # ``inferenceConfig.maxTokens`` is the Converse-standard field and is the
        # DEFAULT for every family, so a newly added model caps correctly without
        # a code change. Claude is the exception: it takes the value via
        # ``additionalModelRequestFields.max_tokens`` (set further below), which
        # is long-verified behavior and left untouched.
        #
        # Getting this wrong fails OPEN, not loudly: Grok accepts
        # ``additionalModelRequestFields.max_tokens`` and silently ignores it
        # (verified live 2026-09-02 — a request capped at 100 there returned 135
        # output tokens), so an unsupported carrier means uncapped output rather
        # than an error.
        if max_tokens is not None and "anthropic" not in model_id.lower():
            inference_config["maxTokens"] = max_tokens

        # Add additional model fields if needed
        additional_model_fields = {}

        # Handle top_k parameter
        if top_k is not None:
            # Convert top_k to float if it's a string
            if isinstance(top_k, str):
                try:
                    top_k = float(top_k)
                except ValueError:
                    logger.warning(
                        f"Failed to convert top_k value '{top_k}' to float. Not using top_k."
                    )
                    top_k = None

        # Handle model-specific parameters
        if "anthropic" in model_id.lower():
            # Add parameters to additionalModelRequestFields for Claude (snake_case)
            # Skip top_k for Claude 4.7+ models (deprecated parameter)
            if top_k is not None and not is_claude_4_7:
                additional_model_fields["top_k"] = int(top_k)
            elif top_k is not None and is_claude_4_7:
                logger.info(
                    f"Skipping top_k for Claude 4.7+ model: {model_id} "
                    "(this parameter is deprecated for this model)"
                )

            if max_tokens is not None:
                additional_model_fields["max_tokens"] = max_tokens

            # Reasoning effort (output_config.effort) for effort-capable Claude
            # models. Controls thinking depth / output-token spend
            # (low|medium|high|xhigh|max). Ignored/omitted for models that don't
            # support it (Sonnet 4.5, Haiku 4.5) to avoid a 400.
            if reasoning_effort and is_claude_effort_model(model_id):
                effort = str(reasoning_effort).lower().strip()
                if effort in CLAUDE_EFFORT_LEVELS:
                    additional_model_fields["output_config"] = {"effort": effort}
                    logger.info("Using reasoning effort '%s' for %s", effort, model_id)
                else:
                    logger.warning(
                        "Ignoring unsupported Claude reasoning effort '%s' for %s "
                        "(valid: %s)",
                        reasoning_effort,
                        model_id,
                        ", ".join(CLAUDE_EFFORT_LEVELS),
                    )
            elif reasoning_effort and not is_claude_effort_model(model_id):
                logger.debug(
                    "Model %s does not support reasoning effort; ignoring '%s'",
                    model_id,
                    reasoning_effort,
                )

        # Handle Nova-specific parameters
        elif "amazon" in model_id.lower():
            # For Nova models, topK should be in additionalModelRequestFields.inferenceConfig
            if top_k is not None:
                if additional_model_fields is None:
                    additional_model_fields = {}
                if "inferenceConfig" not in additional_model_fields:
                    additional_model_fields["inferenceConfig"] = {}
                additional_model_fields["inferenceConfig"]["topK"] = int(top_k)

        # Handle xAI Grok-specific parameters
        elif is_grok_model(model_id):
            # Reasoning is always on for Grok; effort rides in
            # additionalModelRequestFields.reasoning.effort. Claude's
            # output_config.effort is silently ignored here, and so is any other
            # unrecognized key — so an unsupported effort value must be dropped
            # rather than passed through, or the request quietly loses the
            # setting instead of failing. top_k is deliberately not forwarded
            # (Grok rejects the sampling group).
            if reasoning_effort:
                effort = str(reasoning_effort).lower().strip()
                if effort in GROK_EFFORT_LEVELS:
                    additional_model_fields["reasoning"] = {"effort": effort}
                    logger.info("Using reasoning effort '%s' for %s", effort, model_id)
                else:
                    logger.warning(
                        "Ignoring unsupported Grok reasoning effort '%s' for %s "
                        "(valid: %s)",
                        reasoning_effort,
                        model_id,
                        ", ".join(GROK_EFFORT_LEVELS),
                    )

        # Handle OpenAI GPT-6 Astra-specific parameters
        elif is_astra_model(model_id):
            # Astra shares Grok's effort CARRIER
            # (additionalModelRequestFields.reasoning.effort) but not Grok's
            # vocabulary — see ASTRA_EFFORT_LEVELS. Unlike Grok, Astra REJECTS an
            # unknown value with a 400 naming the supported set rather than
            # ignoring it, so dropping out-of-vocabulary values here is what keeps
            # a stale config from failing every request. top_k is deliberately not
            # forwarded (Astra rejects the sampling group).
            if reasoning_effort:
                effort = str(reasoning_effort).lower().strip()
                if effort in ASTRA_EFFORT_LEVELS:
                    additional_model_fields["reasoning"] = {"effort": effort}
                    logger.info("Using reasoning effort '%s' for %s", effort, model_id)
                else:
                    logger.warning(
                        "Ignoring unsupported Astra reasoning effort '%s' for %s "
                        "(valid: %s)",
                        reasoning_effort,
                        model_id,
                        ", ".join(ASTRA_EFFORT_LEVELS),
                    )

        # Add 1M context headers if needed. ``:1m`` is not a model ID Bedrock
        # knows, so it is replaced by the beta header here; metering_model_id()
        # removes the same suffix for the metering key below, which keeps the key
        # naming exactly what was invoked.
        use_model_id = model_id
        if model_id and model_id.endswith(LONG_CONTEXT_SUFFIX):
            use_model_id = metering_model_id(model_id)
            if additional_model_fields is None:
                additional_model_fields = {}
            additional_model_fields["anthropic_beta"] = ["context-1m-2025-08-07"]

        # Parse model ID to extract service tier from suffix
        base_model_id, tier_from_suffix = parse_model_id(use_model_id)

        # Use tier from model ID suffix if present, otherwise use service_tier parameter
        effective_service_tier = tier_from_suffix or service_tier

        # Update use_model_id to base model ID (without tier suffix)
        if tier_from_suffix:
            use_model_id = base_model_id
            logger.info(
                f"Extracted service tier '{tier_from_suffix}' from model ID. Using base model ID: {base_model_id}"
            )

        # If no additional model fields were added, set to None
        if not additional_model_fields:
            additional_model_fields = None

        # Normalize and validate service tier
        normalized_service_tier = None
        if effective_service_tier:
            tier_lower = effective_service_tier.lower().strip()
            if tier_lower in ["priority", "flex"]:
                normalized_service_tier = tier_lower
            elif tier_lower in ["standard", "default"]:
                normalized_service_tier = "default"
            else:
                logger.warning(
                    f"Invalid service_tier value '{effective_service_tier}'. "
                    f"Valid values are: priority, standard, flex. Using default tier."
                )

        # Get guardrail configuration if available
        guardrail_config = self.get_guardrail_config()

        # Enforce Bedrock's many-image dimension cap (#994). This is the only
        # point that sees the WHOLE request, and the cap binds on the request's
        # image count — a 29-page section whose pages are each individually
        # legal fails as a whole — so the per-image guard at
        # prepare_bedrock_image_attachment structurally cannot catch it. Covers
        # every service that goes through this client (classification,
        # assessment, summarization, OCR, evaluation, few-shot examples); the
        # extraction page-image pool is additionally clamped at load time so the
        # reduction is recorded in section metadata and reaches the Strands
        # agentic path, which does not route through here. The same call then
        # holds the request's images under Bedrock's total request size (#2567),
        # raising RequestImagePayloadTooLarge when it cannot.
        messages = self._fit_request_images(messages)

        # Build converse parameters
        converse_params: Dict[str, Any] = {
            "modelId": use_model_id,
            "messages": messages,
            "system": formatted_system_prompt,
            "inferenceConfig": inference_config,
            "additionalModelRequestFields": additional_model_fields,
        }

        # Add the tool configuration if one was supplied. Left absent otherwise,
        # so requests without tool use are unchanged.
        if effective_tool_config is not None:
            converse_params["toolConfig"] = effective_tool_config

        # Structured outputs (constrained decoding to a JSON Schema). Absent unless
        # supplied, so every other request is unchanged.
        if effective_output_config is not None:
            converse_params["outputConfig"] = effective_output_config

        # Add service tier if specified
        if normalized_service_tier:
            converse_params["serviceTier"] = {"type": normalized_service_tier}
            logger.info(f"Using service tier: {normalized_service_tier}")

        # Add guardrail config if available
        if guardrail_config:
            converse_params["guardrailConfig"] = guardrail_config

        # Start timing the entire request
        request_start_time = time.time()

        # A streamed call sends the same parameters to ConverseStream. A botocore
        # that takes ``outputConfig`` on Converse but not on ConverseStream would
        # refuse the request client-side, so such a call is sent unstreamed.
        if (
            stream
            and "outputConfig" in converse_params
            and not _botocore_operation_accepts("ConverseStream", "outputConfig")
        ):
            logger.warning(
                "This botocore does not accept outputConfig on ConverseStream; "
                "sending the structured-output request without streaming"
            )
            stream = False

        # Call the recursive retry function
        result = self._invoke_with_retry(
            model_id=model_id,
            converse_params=converse_params,
            retry_count=0,
            max_retries=effective_max_retries,
            request_start_time=request_start_time,
            context=context,
            stream=stream,
            stream_watch=stream_watch,
        )

        return result

    @staticmethod
    def _fit_request_images(messages: Any) -> Any:
        """Downscale this request's images to Bedrock's many-image cap (#994).

        Delegates to ``idp_common.image.fit_images_in_request``, which is a
        no-op unless the request carries more than 20 image/document blocks.
        Imported lazily: Pillow is not in the ``[core]`` extra, and an install
        without it cannot be attaching images in the first place. The
        many-image fit never raises — the guard exists to stop a request
        failing, so it must not become a new way for one to fail. The request
        size fit that follows it (``_fit_request_payload``) raises in exactly one
        case, a request it cannot bring under budget, which Bedrock would refuse
        anyway.

        Returns the message list to send, which is a COPY whenever an image was
        actually downscaled. ``invoke_model`` is frequently handed the caller's
        own ``content`` list (when no ``<<CACHEPOINT>>`` tag is present,
        ``processed_content is content``), so fitting in place would rewrite the
        caller's block dicts — permanently downscaling, say, a cached few-shot
        example image or a page-image list a later pass reuses at a point where
        the tighter cap does not apply. ``deepcopy`` is cheap here: it treats
        ``bytes`` and ``str`` as atomic, so only the dict/list spine is
        duplicated, not the image payloads. The count is taken first so a request
        under the threshold — the overwhelming majority — copies nothing.
        """
        try:
            from idp_common import image
        except ImportError:
            return messages
        try:
            counted = image.count_request_image_blocks(messages)
            if (
                image.max_dimension_for_image_count(counted)
                < image.BEDROCK_IMAGE_MAX_DIMENSION
            ):
                candidate = copy.deepcopy(messages)
                if image.fit_images_in_request(candidate):
                    messages = candidate
        except Exception as e:  # noqa: BLE001 - best-effort guard
            logger.warning(
                "Skipped the Bedrock many-image dimension fit (%s); sending the "
                "request unchanged.",
                e,
            )
        return BedrockClient._fit_request_payload(messages, image)

    @staticmethod
    def _fit_request_payload(messages: Any, image: Any) -> Any:
        """Bring this request's images under Bedrock's total request size (#2567).

        Runs after the many-image clamp, which bounds each image's pixels but
        not the sum of their bytes; Bedrock refuses a request whose payload is
        too large as "Input is too long for requested model" whatever its token
        count. Measured without copying first, so a request within budget — the
        overwhelming majority — copies nothing; over it, the copy is fitted for
        the same reason as in ``_fit_request_images``.

        ⚠️ Unlike the many-image fit this one RAISES: a
        ``RequestImagePayloadTooLarge`` from ``fit_request_image_payload`` means
        the bounded re-encode ladder could not bring the request under budget,
        and the error names the byte limit, where the request Bedrock would
        refuse names tokens. Anything else the fit raises is logged and the
        request is sent as it is.
        """
        from idp_common.utils.bedrock_utils import RequestImagePayloadTooLarge

        try:
            budget = image.BEDROCK_REQUEST_MAX_IMAGE_ENCODED_BYTES
            if image.request_image_encoded_bytes(messages) <= budget:
                return messages
            candidate = copy.deepcopy(messages)
            fitted = image.fit_request_image_payload(
                candidate, max_encoded_bytes=budget
            )
            return candidate if fitted else messages
        except RequestImagePayloadTooLarge:
            raise
        except Exception as e:  # noqa: BLE001 - best-effort guard
            logger.warning(
                "Skipped the Bedrock request image-size fit (%s); sending the "
                "request unchanged.",
                e,
            )
            return messages

    @staticmethod
    def _apply_max_tokens_limit(converse_params: Dict[str, Any], limit: int) -> bool:
        """Clamp the request's maxTokens to `limit` in place, if it exceeds it.

        Handles both carriers: the Converse-standard ``inferenceConfig.maxTokens``
        (Nova, xAI Grok, and any other non-Claude family) and Claude's
        ``additionalModelRequestFields.max_tokens``. Returns True if a value was
        actually lowered (so a retry is warranted), False otherwise — the False
        case prevents an infinite retry when no maxTokens was set or it's already
        at/below the limit.
        """
        changed = False
        inference_config = converse_params.get("inferenceConfig")
        if isinstance(inference_config, dict):
            current = inference_config.get("maxTokens")
            if isinstance(current, int) and current > limit:
                inference_config["maxTokens"] = limit
                changed = True
        amrf = converse_params.get("additionalModelRequestFields")
        if isinstance(amrf, dict):
            current = amrf.get("max_tokens")
            if isinstance(current, int) and current > limit:
                amrf["max_tokens"] = limit
                changed = True
        return changed

    def _invoke_with_retry(
        self,
        model_id: str,
        converse_params: Dict[str, Any],
        retry_count: int,
        max_retries: int,
        request_start_time: float,
        last_exception: Optional[Exception] = None,
        context: str = "Unspecified",
        worst_attempt_seconds: float = 0.0,
        stream: bool = False,
        stream_watch: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        """
        Recursive helper method to handle retries for Bedrock invocation.

        Args:
            converse_params: Parameters for the Bedrock converse API call
            retry_count: Current retry attempt (0-based)
            max_retries: Maximum number of retry attempts
            request_start_time: Time when the original request started
            last_exception: The last exception encountered (for final error reporting)
            worst_attempt_seconds: The costliest attempt this ladder has measured so
                far. Threaded through the recursion because the budget gate below is
                asked about the worst attempt rather than the last one -- a cheap
                failure in the middle of a ladder must not re-license an expensive
                attempt. See lambda_deadline.attempt_cannot_finish.
            stream: Send the request with ``converse_stream`` and assemble the reply
                (see ``invoke_model``).
            stream_watch: A new watch per attempt for a streamed reply (see
                ``invoke_model``).

        Returns:
            Bedrock response object with metering information

        Raises:
            Exception: The last exception encountered if max retries are exceeded
        """
        # Bound before the try, so the except handlers can always measure how long
        # the attempt they are handling cost. Reassigned immediately before the API
        # call, which is the duration the budget gate below is about.
        attempt_start_time = time.time()
        # (next retry_count, worst attempt so far) when a handler below decides to
        # retry; the retry itself is made after the try statement. See the note there.
        retry: Optional[Tuple[int, float]] = None
        # Whatever the CALLER was handling when it called in. Not ours to touch.
        caller_exception = sys.exc_info()[1]
        try:
            # Log detailed request parameters. The system prompt, the messages and
            # the tool configuration carry document content (OCR text, extracted
            # values), so they are logged at DEBUG only; INFO keeps the model and
            # inference settings.
            logger.info(f"Bedrock request attempt {retry_count + 1}/{max_retries}:")
            logger.info(f"  - model: {converse_params['modelId']}")
            logger.info(f"  - inferenceConfig: {converse_params['inferenceConfig']}")
            logger.info(
                f"  - additionalModelRequestFields: {converse_params['additionalModelRequestFields']}"
            )
            if logger.isEnabledFor(logging.DEBUG):
                # Copy the messages to sanitize them for logging; skipped entirely
                # when nothing would be logged.
                sanitized_params = copy.deepcopy(converse_params)
                if "messages" in sanitized_params:
                    sanitized_params["messages"] = self._sanitize_messages_for_logging(
                        sanitized_params["messages"]
                    )
                logger.debug(f"  - system: {converse_params['system']}")
                logger.debug(f"  - messages: {sanitized_params['messages']}")
                if "toolConfig" in converse_params:
                    logger.debug(f"  - toolConfig: {converse_params['toolConfig']}")
            # The schema's name only: the schema itself is logged with the rest of
            # the request at DEBUG.
            if "outputConfig" in converse_params:
                logger.info(
                    "  - outputConfig: json_schema %s",
                    converse_params["outputConfig"]
                    .get("textFormat", {})
                    .get("structure", {})
                    .get("jsonSchema", {})
                    .get("name"),
                )

            # Log guardrail usage if configured
            if "guardrailConfig" in converse_params:
                logger.debug(
                    f"  - guardrailConfig: {converse_params['guardrailConfig']}"
                )

            # Start timing this attempt
            attempt_start_time = time.time()

            # Make the API call
            # Streamed when the caller asks: ``converse`` is one HTTP response, so
            # the client's read timeout bounds the whole generation, and an answer
            # that takes longer than that to produce times out on every attempt.
            # A stream's read timeout bounds only the gap between two events. The
            # assembled response has the shape ``converse`` returns.
            if stream:
                response = self._converse_via_stream(
                    converse_params,
                    watch=stream_watch() if stream_watch is not None else None,
                )
            else:
                response = self.client.converse(**converse_params)

            # Calculate duration
            duration = time.time() - attempt_start_time

            # Log response details, but sanitize large content
            sanitized_response = self._sanitize_response_for_logging(response)
            logger.info(
                f"Bedrock request successful after {retry_count + 1} attempts. Duration: {duration:.2f}s"
            )
            logger.debug(f"Response: {sanitized_response}")
            logger.info(f"Token Usage: {response.get('usage')}")
            # Track successful requests and latency
            self._put_metric("BedrockRequestsSucceeded", 1)
            self._put_metric("BedrockRequestLatency", duration * 1000, "Milliseconds")
            if retry_count > 0:
                self._put_metric("BedrockRetrySuccess", 1)

            # Track token usage
            if "usage" in response:
                inputTokens = response["usage"].get("inputTokens", 0)
                outputTokens = response["usage"].get("outputTokens", 0)
                total_tokens = response["usage"].get("totalTokens", 0)
                cacheReadInputTokens = response["usage"].get("cacheReadInputTokens", 0)
                cacheWriteInputTokens = response["usage"].get(
                    "cacheWriteInputTokens", 0
                )
                self._put_metric("InputTokens", inputTokens)
                self._put_metric("OutputTokens", outputTokens)
                self._put_metric("TotalTokens", total_tokens)
                self._put_metric("CacheReadInputTokens", cacheReadInputTokens)
                self._put_metric("CacheWriteInputTokens", cacheWriteInputTokens)

            # Calculate total duration
            total_duration = time.time() - request_start_time
            self._put_metric(
                "BedrockTotalLatency", total_duration * 1000, "Milliseconds"
            )

            # Create metering data. Keep only NUMERIC usage entries: Bedrock now
            # returns structured members too (e.g. ``cacheDetails``, a list of
            # per-TTL cache-write breakdowns) and metering values are summed
            # (merge_metering_data) and priced (save_reporting_data) as numbers.
            # The key names what was actually invoked, so a ``:1m`` suffix is
            # dropped (metering_model_id) — it is a beta header, not a model, and
            # the 1M context window it selects is priced at the standard rates.
            usage = response.get("usage", {})
            response_with_metering = {
                "response": response,
                "metering": {
                    f"{context}/bedrock/{metering_model_id(model_id)}": {
                        **numeric_usage(usage),
                        "requests": 1,
                    }
                },
            }

            return response_with_metering

        except ClientError as e:
            # Handle boto3/botocore client errors (have response structure)
            # Read defensively: an event-stream error does not always carry the
            # nested shape a request-time error does.
            error_code = str((e.response or {}).get("Error", {}).get("Code", ""))
            error_message = str((e.response or {}).get("Error", {}).get("Message", e))

            retryable_errors = [
                "ThrottlingException",
                "ServiceQuotaExceededException",
                "RequestLimitExceeded",
                "TooManyRequestsException",
                "ServiceUnavailableException",
                "ModelErrorException",
                "InternalServerException",
                "InternalServerError",
                "RequestTimeout",
                "RequestTimeoutException",
            ]
            # An HTTP 500, 502, 503 or 504 is retried whatever code it carries,
            # including the bare status botocore uses as the code when the reply
            # names no error ("500", "Internal Server Error"). Matched by name
            # alone, that one failed the call on its first attempt (#2036). A bare
            # "429" is retried the same way, as throttling (#2112).
            server_error_status = http_server_error_status(e.response)

            if error_code in retryable_errors or server_error_status is not None:
                self._put_metric("BedrockThrottles", 1)

                # Emit circuit-breaker specific metrics by error category.
                # BedrockThrottling is a combined generation+embedding signal
                # that feeds BedrockServiceOutageAlarm (the circuit breaker
                # trigger). For per-path counts use BedrockThrottles
                # (generation, above) or BedrockEmbeddingThrottles (embedding).
                # The code decides first. A 503 whose code names no category
                # counts as service unavailable; a 500, 502 or 504 has no
                # category, like InternalServerException (#2036).
                if error_code == "ServiceUnavailableException":
                    self._put_metric("BedrockServiceUnavailable", 1)
                elif error_code in _THROTTLING_CODES:
                    self._put_metric("BedrockThrottling", 1)
                elif error_code == "ServiceQuotaExceededException":
                    self._put_metric("BedrockQuotaLimit", 1)
                elif server_error_status == 503:
                    self._put_metric("BedrockServiceUnavailable", 1)

                # Check if we've reached max retries
                if retry_count >= max_retries:
                    logger.error(
                        f"Max retries ({max_retries}) exceeded. Last error: {error_message}"
                    )
                    self._put_metric("BedrockRequestsFailed", 1)
                    self._put_metric("BedrockMaxRetriesExceeded", 1)
                    raise

                # Calculate backoff time, never sleeping past the end of this
                # invocation.
                backoff = self._backoff_within_invocation(retry_count)

                # Refuse to begin an attempt this invocation cannot hold. The cost is
                # the WORST attempt measured so far, not the last one, plus the backoff
                # about to be slept -- both come out of the same budget, and a cheap
                # throttle between two expensive stalls must not reset the comparison.
                worst = max(worst_attempt_seconds, time.time() - attempt_start_time)
                if attempt_cannot_finish(worst + backoff, "Bedrock converse"):
                    self._put_metric("BedrockRequestsFailed", 1)
                    self._put_metric("BedrockRetryAbandonedOutOfTime", 1)
                    raise

                logger.warning(
                    f"Bedrock {_retry_kind(error_code, server_error_status)} occurred "
                    f"(attempt {retry_count + 1}/{max_retries}). "
                    f"Error: {error_message}. "
                    f"Backing off for {backoff:.2f}s"
                )

                # Sleep for backoff period
                time.sleep(backoff)

                _drop_failed_attempt(e, stop_at=caller_exception)
                retry = (retry_count + 1, worst)
            else:
                # Self-heal an over-limit maxTokens request. There is no AWS API
                # for the per-model output cap, so when model_config_limits.yaml
                # is stale/missing for a model we requested too many tokens for,
                # Bedrock's ValidationException states the true limit — parse it,
                # clamp, and retry once. This keeps a newly-added model working
                # before its YAML entry is corrected.
                discovered_limit = (
                    parse_max_tokens_limit_from_error(error_message)
                    if error_code == "ValidationException"
                    else None
                )
                if discovered_limit is not None and self._apply_max_tokens_limit(
                    converse_params, discovered_limit
                ):
                    # Deliberately NOT gated on the invocation budget. The attempt it
                    # repeats is a ValidationException refused in milliseconds, so the
                    # gate could only ever fire here with the deadline already past —
                    # and the thing it would refuse is the clamp that makes a
                    # newly-added model work at all, re-raised as a ValidationException
                    # the caller classifies as deterministic. A cheap retry that
                    # usually succeeds is worth more than a marginally earlier failure.
                    logger.warning(
                        "maxTokens exceeded model limit for %s; Bedrock reports "
                        "%d. Clamping and retrying. Update model_config_limits.yaml.",
                        model_id,
                        discovered_limit,
                    )
                    _drop_failed_attempt(e, stop_at=caller_exception)
                    retry = (
                        retry_count,
                        max(worst_attempt_seconds, time.time() - attempt_start_time),
                    )
                else:
                    # Include model_id: errors like ResourceNotFoundException
                    # ("model version has reached the end of its life") do not name
                    # the model, so logging it here makes the offending model
                    # explicit in the function logs for troubleshooting.
                    logger.error(
                        f"Non-retryable Bedrock error for model {model_id}: "
                        f"{error_code} - {error_message}"
                    )
                    self._put_metric("BedrockRequestsFailed", 1)
                    self._put_metric("BedrockNonRetryableErrors", 1)
                    raise

        except _TRANSPORT_RETRYABLE_ERRORS as e:
            # Handle timeout and connection errors (these are retryable): every
            # transport failure botocore's own retry handler would have retried,
            # which this client pins to one attempt so that this ladder is the only
            # one (#1706). Caught by botocore's base classes, not by a list of their
            # subclasses — a list let ``ConnectionClosedError`` and then ``SSLError``
            # fall to ``except Exception`` below and fail the call on its first
            # attempt (#2386). See ``BOTOCORE_TRANSIENT_TRANSPORT_ERRORS``.
            error_message = str(e)

            # What arrives under those bases and fails identically every time: a
            # certificate that failed verification, a refused TLS negotiation, a
            # missing CA bundle, a request botocore could not build.
            if is_deterministic_transport_failure(e):
                logger.error(
                    f"Non-retryable Bedrock error for model {model_id}: "
                    f"deterministic transport failure - {error_message}"
                )
                self._put_metric("BedrockRequestsFailed", 1)
                self._put_metric("BedrockNonRetryableErrors", 1)
                raise

            self._put_metric("BedrockTimeouts", 1)

            # Check if we've reached max retries
            if retry_count >= max_retries:
                logger.error(
                    f"Max retries ({max_retries}) exceeded. Last timeout error: {error_message}"
                )
                self._put_metric("BedrockRequestsFailed", 1)
                self._put_metric("BedrockMaxRetriesExceeded", 1)
                raise

            # Calculate backoff time, never sleeping past the end of this invocation.
            backoff = self._backoff_within_invocation(retry_count)

            # This is the branch the ladder spent a whole invocation in: a read
            # timeout costs the client's full read_timeout, and three of those fill a
            # 900 s function, so by the third the remaining time cannot hold a fourth.
            # Refuse it and raise the timeout, which the handlers classify as
            # transient and the state machine retries with its own budget — rather
            # than starting an attempt that can only end on the wall clock.
            worst = max(worst_attempt_seconds, time.time() - attempt_start_time)
            if attempt_cannot_finish(worst + backoff, "Bedrock converse"):
                self._put_metric("BedrockRequestsFailed", 1)
                self._put_metric("BedrockRetryAbandonedOutOfTime", 1)
                raise

            logger.warning(
                f"Bedrock timeout occurred (attempt {retry_count + 1}/{max_retries}). "
                f"Error: {error_message}. "
                f"Backing off for {backoff:.2f}s"
            )

            # Sleep for backoff period
            time.sleep(backoff)

            _drop_failed_attempt(e, stop_at=caller_exception)
            retry = (retry_count + 1, worst)

        except StreamIncomplete as e:
            # A named, expected outcome of a streamed call (a deadline stop or a
            # reply cut off), transient by its own verdict: Step Functions retries
            # the step. Not an "unexpected" error, and not retried here. A deadline
            # stop is counted with the refusal metric the other budget gates emit,
            # so running out of time is told apart from a Bedrock failure.
            self._put_metric("BedrockRequestsFailed", 1)
            if isinstance(e, StreamDeadlineExceeded):
                self._put_metric("BedrockRetryAbandonedOutOfTime", 1)
            logger.warning(f"Streamed Bedrock call ended without a reply: {e}")
            raise
        except Exception as e:
            # Handle unexpected errors (not retryable)
            error_message = str(e)
            logger.error(f"Unexpected Bedrock error: {error_message}", exc_info=True)
            self._put_metric("BedrockRequestsFailed", 1)
            self._put_metric("BedrockUnexpectedErrors", 1)
            raise

        # Every retry is started HERE, after the handler that caught the failure has
        # exited, never from inside it. A call made from inside an ``except`` block
        # runs while that exception is still being handled, so the exception — its
        # traceback, everything chained to it, and botocore's own ``error=`` and
        # ``request=`` kwargs — stays reachable for the rest of the ladder, and with
        # it the failed attempt's serialised request body: every page image,
        # base64-encoded, one more copy per retry (#1678).
        # Unreachable: the try returns, and every handler retries or raises.
        if retry is None:
            raise RuntimeError("Bedrock retry ladder fell through without a decision")
        next_retry_count, worst = retry
        return self._invoke_with_retry(
            model_id=model_id,
            converse_params=converse_params,
            retry_count=next_retry_count,
            max_retries=max_retries,
            request_start_time=request_start_time,
            context=context,
            worst_attempt_seconds=worst,
            stream=stream,
            stream_watch=stream_watch,
        )

    def _converse_via_stream(
        self, converse_params: Dict[str, Any], watch: Optional[Any] = None
    ) -> Dict[str, Any]:
        """``converse_stream`` with the same parameters, assembled into the response
        ``converse`` would have returned.

        An error event inside the stream is re-raised with the code ``converse``
        uses for it (``throttlingException`` becomes ``ThrottlingException``), so
        the handlers in ``_invoke_with_retry`` classify it exactly as they classify
        the same error at request time.

        The call is bounded by the Lambda invocation as well as by the read
        timeout, which in a stream bounds only the gap between events: it is not
        started inside ``DEADLINE_RESERVE_SECONDS`` of the deadline, and a stream
        still delivering events there is stopped (``StreamDeadlineExceeded``,
        transient by its own verdict). A stream that has stalled waits for the
        read timeout, which can end past the reserve.

        A model Bedrock does not serve on ``ConverseStream`` answers with a
        ``ValidationException`` naming streaming; the call is then sent once
        unstreamed, as it was before it streamed.
        A call stopped mid-stream is not metered, because Bedrock reports usage in
        the stream's last event. ``watch`` can stop the reply early
        (``assemble_converse_stream``); the stream is then closed, which ends the
        generation, and the reply has no ``usage`` for the same reason.
        """
        # Whatever the CALLER was handling when it called in (extraction calls in
        # from inside its schema-rejection handler). Not ours to touch.
        caller_exception = sys.exc_info()[1]
        refuse_if_out_of_time()
        if _stream_shape(converse_params) in _UNSTREAMABLE_SHAPES:
            return self.client.converse(**converse_params)
        unstreamed = False
        try:
            raw = self.client.converse_stream(**converse_params)
        except ClientError as e:
            if not _streaming_unsupported(e):
                raise
            logger.warning(
                "Bedrock does not stream this request (%s); sending it unstreamed",
                (e.response or {}).get("Error", {}).get("Message", ""),
            )
            # The streamed attempt's request, page images included, stays reachable
            # from this handler's exception, so it is released and the unstreamed
            # call is made after the handler has exited (#1678).
            _drop_failed_attempt(e, stop_at=caller_exception)
            _UNSTREAMABLE_SHAPES.add(_stream_shape(converse_params))
            unstreamed = True
        if unstreamed:
            return self.client.converse(**converse_params)
        events = raw["stream"]
        try:
            response = assemble_converse_stream(
                bounded_by_deadline(events), watch=watch
            )
        except ClientError as e:
            normalized = normalize_stream_error(e)
            if normalized is e:
                raise
            raise normalized from e
        finally:
            # Released whether the stream completed, failed or was stopped, so a
            # retry does not leave the previous connection open.
            close_stream(events)
        if "ResponseMetadata" in raw:
            response["ResponseMetadata"] = raw["ResponseMetadata"]
        return response

    def get_guardrail_config(self) -> Optional[Dict[str, str]]:
        """
        Get guardrail configuration from environment if available.

        Returns:
            Optional guardrail configuration dict with id and version
        """
        return guardrail_config_from_env()

    def generate_embedding(
        self,
        text: Optional[str] = None,
        model_id: str = "amazon.titan-embed-text-v1",
        max_retries: Optional[int] = None,
        image_bytes: Optional[bytes] = None,
        input_type: Optional[str] = "search_document",
        usage: Optional[Dict[str, int]] = None,
        model_lambda_hook_arn: Optional[str] = None,
        context: str = "Embedding",
    ) -> List[float]:
        """
        Generate an embedding vector for text and/or image using Amazon Bedrock.

        Supports multiple embedding models:
        - Amazon Titan Embed Text (text only)
        - Amazon Titan Multimodal Embedding (text + image)
        - Cohere Embed v3/v4 (a text or an image per call, never both: a
          Cohere call given both raises ``ValueError``)
        - ``LambdaHook``: the request goes to the ``GENAIIDP-`` function in
          ``model_lambda_hook_arn`` as a protocol version 2 ``embed`` request
          (``idp_common.bedrock.lambda_hook_protocol``), through the same retry
          ladder as a hook's Converse call, and no Bedrock model is called. An
          image is passed by S3 reference, staged like a Converse image.

        Args:
            text: The text to generate embeddings for (optional if image_bytes provided)
            model_id: The embedding model ID to use (default: amazon.titan-embed-text-v1)
            max_retries: Optional override for the instance's max_retries setting
            image_bytes: Optional image bytes for multimodal embedding models
            input_type: Input type for Cohere models (search_document, search_query,
                       classification, clustering). Defaults to search_document.
                       Cohere v3 embeds an image only as ``image``, which is sent
                       for a v3 image whatever is given here.
            usage: Optional dict to receive the call's billed usage. On success
                   ``inputTokens`` is set from Bedrock's
                   ``x-amzn-bedrock-input-token-count`` response header (absent
                   when the response carries no such header). A caller that meters
                   the call reads it from here; the return value is unchanged.
                   On the hook route it is the reply's ``usage.inputTokens``.
            model_lambda_hook_arn: The hook to call when ``model_id`` is
                   ``LambdaHook``; required then, ignored otherwise.
            context: The ``context`` the hook receives, naming the caller. Not
                   sent to Bedrock.

        Returns:
            List of floats representing the embedding vector
        """
        if not text and image_bytes is None:
            # Return an empty vector for empty input
            return []

        # Use instance max_retries if not overridden
        effective_max_retries = (
            max_retries if max_retries is not None else self.max_retries
        )

        if model_id == LAMBDA_HOOK_MODEL_ID:
            hook_text = " ".join(text.split()) if text else None
            if not hook_text and image_bytes is None:
                # Whitespace only: an input with neither text nor image is not a
                # request the protocol allows, and an empty input embeds to [].
                return []
            return self._generate_embedding_via_lambda_hook(
                lambda_arn=model_lambda_hook_arn,
                text=hook_text,
                image_bytes=image_bytes,
                input_type=input_type,
                context=context,
                max_retries=effective_max_retries,
                usage=usage,
            )

        # Track total embedding requests
        self._put_metric("BedrockEmbeddingRequestsTotal", 1)

        # Normalize whitespace if text provided
        normalized_text = " ".join(text.split()) if text else None

        # Prepare the request body based on the model
        request_body = self._build_embedding_request_body(
            model_id=model_id,
            text=normalized_text,
            image_bytes=image_bytes,
            input_type=input_type,
        )

        # Call the recursive embedding function
        return self._generate_embedding_with_retry(
            model_id=model_id,
            request_body=request_body,
            normalized_text=normalized_text or "(image-only)",
            retry_count=0,
            max_retries=effective_max_retries,
            usage=usage,
        )

    def generate_embeddings_batch(
        self,
        items: List[Dict[str, Any]],
        model_id: str = "amazon.titan-embed-text-v1",
        max_retries: Optional[int] = None,
        max_concurrent: int = 5,
        input_type: Optional[str] = "search_document",
        progress_callback: Optional[Any] = None,
        model_lambda_hook_arn: Optional[str] = None,
        context: str = "Embedding",
    ) -> List[Optional[List[float]]]:
        """
        Generate embeddings for a batch of items with concurrency control.

        Each item in the batch can contain text, image_bytes, or both. A Cohere
        model embeds one or the other, so an item with both comes back as None.

        Args:
            items: List of dicts with optional 'text' and 'image_bytes' keys
            model_id: The embedding model ID to use
            max_retries: Optional override for retry count
            max_concurrent: Maximum concurrent embedding requests
            input_type: Input type for Cohere models
            progress_callback: Optional callable(completed, total) for progress updates
            model_lambda_hook_arn: The hook each item goes to when ``model_id`` is
                ``LambdaHook`` (see ``generate_embedding``)
            context: The ``context`` the hook receives

        Returns:
            List of embedding vectors (None for failed items)
        """
        import concurrent.futures

        total = len(items)
        results: List[Optional[List[float]]] = [None] * total
        completed = 0

        def _embed_single(index: int, item: Dict[str, Any]) -> tuple:
            """Embed a single item and return (index, embedding)."""
            try:
                embedding = self.generate_embedding(
                    text=item.get("text"),
                    model_id=model_id,
                    max_retries=max_retries,
                    image_bytes=item.get("image_bytes"),
                    input_type=input_type,
                    model_lambda_hook_arn=model_lambda_hook_arn,
                    context=context,
                )
                return (index, embedding)
            except Exception as e:
                logger.warning(f"Failed to generate embedding for item {index}: {e}")
                return (index, None)

        with concurrent.futures.ThreadPoolExecutor(
            max_workers=max_concurrent
        ) as executor:
            futures = {
                executor.submit(_embed_single, i, item): i
                for i, item in enumerate(items)
            }
            for future in concurrent.futures.as_completed(futures):
                idx, embedding = future.result()
                results[idx] = embedding
                completed += 1
                if progress_callback:
                    try:
                        progress_callback(completed, total)
                    except Exception:
                        pass

        return results

    def _build_embedding_request_body(
        self,
        model_id: str,
        text: Optional[str] = None,
        image_bytes: Optional[bytes] = None,
        input_type: Optional[str] = "search_document",
    ) -> str:
        """
        Build the JSON request body for an embedding model.

        Supports:
        - Amazon Titan Embed Text v1/v2: text-only via inputText
        - Amazon Titan Multimodal Embedding: text + image via inputText/inputImage
        - Cohere Embed v3/v4: a text via ``texts`` or an image via ``images``

        Args:
            model_id: The embedding model ID
            text: Optional text input
            image_bytes: Optional image bytes
            input_type: Input type for Cohere models

        Returns:
            JSON string for the request body
        """
        import base64

        model_lower = model_id.lower()

        if "cohere" in model_lower:
            # Cohere Embed v3/v4 format. Bedrock rejects a request carrying both
            # ``texts`` and ``images`` for v3 and v4 alike, so one is sent.
            if text and image_bytes is not None:
                raise ValueError(
                    f"{model_id} embeds a text or an image in one request, not both"
                )
            # Detect v4 models (embed-v4) vs v3 (embed-english-v3, embed-multilingual-v3)
            is_v4 = "embed-v4" in model_lower
            body: Dict[str, Any] = {
                "input_type": input_type or "search_document",
            }
            if is_v4:
                # Cohere v4 requires explicit embedding type and supports output_dimension
                body["embedding_types"] = ["float"]
                body["output_dimension"] = 1024
            if text:
                body["texts"] = [text]
            if image_bytes is not None:
                img_b64 = base64.b64encode(image_bytes).decode("utf-8")
                # Both versions take a data URI; Bedrock reads the format from
                # the bytes, not from the label.
                body["images"] = [f"data:image/png;base64,{img_b64}"]
                if not is_v4:
                    # v3 accepts an image only with input_type "image"; any other
                    # value is refused as a request missing ``texts``.
                    body["input_type"] = "image"
            return json.dumps(body)

        elif "titan-embed-image" in model_lower or (
            "titan-embed" in model_lower and image_bytes is not None
        ):
            # Amazon Titan Multimodal Embedding G1 format
            body = {}
            if text:
                body["inputText"] = text
            if image_bytes is not None:
                img_b64 = base64.b64encode(image_bytes).decode("utf-8")
                body["inputImage"] = img_b64
            return json.dumps(body)

        elif "titan-embed" in model_lower:
            # Amazon Titan Embed Text v1/v2 (text-only)
            return json.dumps({"inputText": text or ""})

        else:
            # Default format
            body = {}
            if text:
                body["text"] = text
            return json.dumps(body)

    @staticmethod
    def _cohere_embedding_from_response(response_body: Dict[str, Any]) -> List[float]:
        """The first vector of a Cohere Embed v3 or v4 response.

        Both versions answer under ``embeddings`` (plural), never ``embedding``.
        Its shape depends on the request, not on the version:

        - without ``embedding_types`` (how v3 is called here) it is a list of
          vectors, ``{"embeddings": [[...]], "response_type": "embeddings_floats"}``;
        - with ``embedding_types: ["float"]`` (how v4 is called here) it is keyed
          by type, ``{"embeddings": {"float": [[...]]},
          "response_type": "embeddings_by_type"}``.

        One text or one image is sent per request, so the first vector is the one.
        """
        embeddings_obj = response_body.get("embeddings") or []
        if isinstance(embeddings_obj, dict):
            embeddings_obj = embeddings_obj.get("float") or []
        return embeddings_obj[0] if embeddings_obj else []

    @staticmethod
    def _image_format(image_bytes: bytes) -> str:
        """The Converse image format of ``image_bytes``, read from its magic bytes."""
        if image_bytes.startswith(b"\xff\xd8"):
            return "jpeg"
        if image_bytes.startswith(b"GIF8"):
            return "gif"
        if image_bytes[:4] == b"RIFF" and image_bytes[8:12] == b"WEBP":
            return "webp"
        return "png"

    def _generate_embedding_via_lambda_hook(
        self,
        lambda_arn: Optional[str],
        text: Optional[str],
        image_bytes: Optional[bytes],
        input_type: Optional[str],
        context: str,
        max_retries: int,
        usage: Optional[Dict[str, int]] = None,
    ) -> List[float]:
        """One ``embed`` request to a LambdaHook, returning its one vector.

        The request is protocol version 2 with ``operation: embed``; its one input
        carries the text, the image as an S3 reference, or both. The hook is
        invoked through ``_invoke_lambda_hook_with_retry``, the ladder a hook's
        Converse call takes, and its reply must echo ``protocolVersion: 2`` and
        carry one vector (``lambda_hook_protocol.parse_embed_reply``).

        Raises:
            ValueError: When the ARN is missing or not a ``GENAIIDP-`` function,
                or an image cannot be staged in S3 (a JSON payload cannot carry
                its bytes).
            LambdaHookProtocolError: When the reply does not follow the protocol.
        """
        from .lambda_hook_protocol import build_embed_payload, parse_embed_reply

        lambda_arn = validate_lambda_hook_arn(lambda_arn)
        self._put_metric("LambdaHookRequestsTotal", 1)

        embed_input: Dict[str, Any] = {}
        if text:
            embed_input["text"] = text
        if image_bytes is not None:
            staged = self._convert_images_to_s3_refs(
                [
                    {
                        "image": {
                            "format": self._image_format(image_bytes),
                            "source": {"bytes": image_bytes},
                        }
                    }
                ]
            )
            image_block = staged[0]["image"]
            if "s3Location" not in image_block.get("source", {}):
                # Unlike a Converse image, which falls back to inline bytes, an
                # embed image is refused: serialised, the bytes reach the hook as
                # the text of a Python bytes literal it cannot use.
                raise ValueError(
                    "A LambdaHook embedding request carries an image, and it could "
                    "not be staged in S3 to pass it to the hook by reference (set "
                    "WORKING_BUCKET, or the client's lambda_hook_staging_bucket)."
                )
            embed_input["image"] = image_block

        payload = build_embed_payload(
            inputs=[embed_input], input_type=input_type, context=context
        )
        result = self._invoke_lambda_hook_with_retry(
            lambda_arn=lambda_arn,
            lambda_payload=payload,
            retry_count=0,
            max_retries=max_retries,
            request_start_time=time.time(),
            context=context,
        )
        reply = result.get("response")
        (vector,) = parse_embed_reply(reply, lambda_arn, expected=1)
        if usage is not None and isinstance(reply, dict):
            tokens = (reply.get("usage") or {}).get("inputTokens")
            if isinstance(tokens, (int, float)) and not isinstance(tokens, bool):
                usage["inputTokens"] = int(tokens)
        return vector

    def _stage_blocks_for_hook(
        self, content: Any, staged: Optional[Dict[str, Dict[str, Any]]] = None
    ) -> Any:
        """``content`` with every image and document passed by S3 reference.

        Walks a Converse content list, including the content of each
        ``toolResult`` block (a tool may return an image). An image or document
        whose bytes ``staged`` already holds, keyed by their SHA-256, reuses that
        upload, so a conversation that re-sends the same page every turn uploads
        it once.

        Raises:
            ValueError: When an image or document carries bytes and cannot be
                staged; a JSON payload cannot carry the bytes.
        """
        import hashlib

        if not isinstance(content, list):
            return content
        staged = {} if staged is None else staged
        result: List[Any] = []
        for block in content:
            if not isinstance(block, dict):
                result.append(block)
                continue
            if "toolResult" in block and isinstance(block["toolResult"], dict):
                tool_result = block["toolResult"]
                result.append(
                    {
                        "toolResult": {
                            **tool_result,
                            "content": self._stage_blocks_for_hook(
                                tool_result.get("content"), staged
                            ),
                        }
                    }
                )
                continue
            kind = (
                "image"
                if "image" in block
                else "document"
                if "document" in block
                else None
            )
            data = (
                ((block[kind] or {}).get("source") or {}).get("bytes") if kind else None
            )
            if kind is None or data is None:
                result.append(block)
                continue
            raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
            key = f"{kind}:{hashlib.sha256(raw).hexdigest()}"
            if key not in staged:
                convert = (
                    self._convert_images_to_s3_refs
                    if kind == "image"
                    else self._convert_documents_to_s3_refs
                )
                (converted,) = convert([block])
                if "s3Location" not in converted[kind].get("source", {}):
                    raise ValueError(
                        f"A LambdaHook conversation carries an {kind}, and it could "
                        "not be staged in S3 to pass it to the hook by reference "
                        "(set WORKING_BUCKET, or the client's "
                        "lambda_hook_staging_bucket)."
                    )
                staged[key] = converted[kind]["source"]
            result.append({kind: {**block[kind], "source": copy.deepcopy(staged[key])}})
        return result

    def invoke_lambda_hook_converse(
        self,
        lambda_arn: Optional[str],
        request: Dict[str, Any],
        context: str = "Unspecified",
        max_retries: Optional[int] = None,
        staged: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """Send one Converse request, every turn and its tools, to a LambdaHook.

        ``request`` is the keyword arguments of a Bedrock ``converse`` call. It is
        sent as a protocol version 2 ``converse`` request
        (``lambda_hook_protocol.build_converse_payload``), with images and
        documents in every turn passed by S3 reference, through the ladder a
        version 1 hook call takes, and its reply must echo ``protocolVersion: 2``
        and carry a ``stopReason`` (``parse_converse_reply``).

        Args:
            lambda_arn: The ``GENAIIDP-`` function to invoke.
            request: The Converse request.
            context: The ``context`` the hook receives, and the metering prefix.
            max_retries: Override of the client's retry count.
            staged: Uploads already made for this conversation, by content hash;
                updated in place (see ``_stage_blocks_for_hook``).

        Returns:
            ``(response, metering)``: the reply as a Converse response
            (``output``, ``stopReason``, ``usage``), and its metering under
            ``{context}/lambda_hook/{function name}``.

        Raises:
            ValueError: For a missing or non-``GENAIIDP-`` ARN, or an image or
                document that cannot be staged.
            LambdaHookProtocolError: When the reply does not follow version 2.
        """
        from .lambda_hook_protocol import build_converse_payload, parse_converse_reply

        lambda_arn = validate_lambda_hook_arn(lambda_arn)
        self._put_metric("LambdaHookRequestsTotal", 1)
        staged = {} if staged is None else staged
        messages = [
            {**m, "content": self._stage_blocks_for_hook(m.get("content"), staged)}
            if isinstance(m, dict)
            else m
            for m in request.get("messages") or []
        ]
        payload = build_converse_payload({**request, "messages": messages}, context)
        result = self._invoke_lambda_hook_with_retry(
            lambda_arn=lambda_arn,
            lambda_payload=payload,
            retry_count=0,
            max_retries=max_retries if max_retries is not None else self.max_retries,
            request_start_time=time.time(),
            context=context,
        )
        response = parse_converse_reply(result.get("response"), lambda_arn)
        return response, result.get("metering") or {}

    def _generate_embedding_with_retry(
        self,
        model_id: str,
        request_body: str,
        normalized_text: str,
        retry_count: int,
        max_retries: int,
        last_exception: Optional[Exception] = None,
        worst_attempt_seconds: float = 0.0,
        usage: Optional[Dict[str, int]] = None,
    ) -> List[float]:
        """
        Recursive helper method to handle retries for embedding generation.

        Args:
            model_id: The embedding model ID
            request_body: JSON request body for the API call
            normalized_text: Normalized input text (for logging)
            retry_count: Current retry attempt (0-based)
            max_retries: Maximum number of retry attempts
            last_exception: The last exception encountered (for final error reporting)

        Returns:
            List of floats representing the embedding vector

        Raises:
            Exception: The last exception encountered if max retries are exceeded
        """
        # Bound before the try so the handler can measure the attempt it is handling;
        # reassigned immediately before the API call.
        attempt_start_time = time.time()
        # See ``_invoke_with_retry``: the retry is made after the try statement.
        retry: Optional[Tuple[int, float]] = None
        # Whatever the CALLER was handling when it called in. Not ours to touch.
        caller_exception = sys.exc_info()[1]
        try:
            logger.info(
                f"Bedrock embedding request attempt {retry_count + 1}/{max_retries}:"
            )
            logger.debug(f"  - model: {model_id}")
            logger.debug(f"  - input text length: {len(normalized_text)} characters")

            attempt_start_time = time.time()
            response = self.client.invoke_model(
                modelId=model_id,
                contentType="application/json",
                accept="application/json",
                body=request_body,
            )
            duration = time.time() - attempt_start_time

            # Extract the embedding vector from response
            response_body = json.loads(response["body"].read())

            # Handle different response formats based on the model
            if "cohere" in model_id.lower():
                embedding = self._cohere_embedding_from_response(response_body)
            else:
                # Amazon Titan (text and multimodal) and the default format
                embedding = response_body.get("embedding", [])

            # Track successful requests and latency
            self._put_metric("BedrockEmbeddingRequestsSucceeded", 1)
            self._put_metric(
                "BedrockEmbeddingRequestLatency", duration * 1000, "Milliseconds"
            )

            if usage is not None:
                headers = (response.get("ResponseMetadata") or {}).get(
                    "HTTPHeaders"
                ) or {}
                token_count = headers.get("x-amzn-bedrock-input-token-count")
                if token_count is not None and str(token_count).strip().isdigit():
                    usage["inputTokens"] = int(str(token_count).strip())

            logger.debug(f"Generated embedding with {len(embedding)} dimensions")
            return embedding

        except ClientError as e:
            error_code = e.response["Error"]["Code"]
            error_message = e.response["Error"]["Message"]

            retryable_errors = [
                "ThrottlingException",
                "ServiceQuotaExceededException",
                "RequestLimitExceeded",
                "TooManyRequestsException",
                "ServiceUnavailableException",
                "InternalServerException",
                "InternalServerError",
                "RequestTimeout",
                "ReadTimeout",
                "TimeoutError",
                "RequestTimeoutException",
            ]
            # The same rule as the generation ladder: any HTTP 500, 502, 503 or
            # 504 is retried, whatever its code (#2036), and a bare "429" (#2112).
            server_error_status = http_server_error_status(e.response)

            if error_code in retryable_errors or server_error_status is not None:
                self._put_metric("BedrockEmbeddingThrottles", 1)

                # Emit circuit-breaker specific metrics by error category.
                # BedrockThrottling is a combined generation+embedding signal
                # that feeds BedrockServiceOutageAlarm (the circuit breaker
                # trigger). For per-path counts use BedrockEmbeddingThrottles
                # (embedding, above) or BedrockThrottles (generation).
                if error_code == "ServiceUnavailableException":
                    self._put_metric("BedrockServiceUnavailable", 1)
                elif error_code in _THROTTLING_CODES:
                    self._put_metric("BedrockThrottling", 1)
                elif error_code == "ServiceQuotaExceededException":
                    self._put_metric("BedrockQuotaLimit", 1)
                elif server_error_status == 503:
                    self._put_metric("BedrockServiceUnavailable", 1)

                # Check if we've reached max retries
                if retry_count >= max_retries:
                    logger.error(
                        f"Max retries ({max_retries}) exceeded for embedding. Last error: {error_message}"
                    )
                    self._put_metric("BedrockEmbeddingRequestsFailed", 1)
                    self._put_metric("BedrockEmbeddingMaxRetriesExceeded", 1)
                    raise

                # Calculate backoff time, never sleeping past the end of this
                # invocation. An embedding request is short, so what bites on this
                # ladder is the sleep rather than the attempt: seven retries at a
                # 300 s cap is most of a Lambda spent asleep on a throttle.
                backoff = self._backoff_within_invocation(retry_count)

                # The same gate as the generation ladder, on the same rule. It is
                # unlikely to fire here precisely because the attempts are cheap, and
                # an exemption would be the wrong shape: this ladder also retries
                # ``ReadTimeout`` and ``TimeoutError``, and an embedding call that
                # does stall gets the same protection as a generation one.
                worst = max(worst_attempt_seconds, time.time() - attempt_start_time)
                if attempt_cannot_finish(worst + backoff, "Bedrock embedding"):
                    self._put_metric("BedrockEmbeddingRequestsFailed", 1)
                    self._put_metric("BedrockEmbeddingRetryAbandonedOutOfTime", 1)
                    raise

                logger.warning(
                    f"Bedrock {_retry_kind(error_code, server_error_status)} occurred "
                    f"(attempt {retry_count + 1}/{max_retries}). "
                    f"Error: {error_message}. "
                    f"Backing off for {backoff:.2f}s"
                )

                # Sleep for backoff period
                time.sleep(backoff)

                _drop_failed_attempt(e, stop_at=caller_exception)
                retry = (retry_count + 1, worst)
            else:
                logger.error(
                    f"Non-retryable Bedrock error for embedding model {model_id}: "
                    f"{error_code} - {error_message}"
                )
                self._put_metric("BedrockEmbeddingRequestsFailed", 1)
                self._put_metric("BedrockEmbeddingNonRetryableErrors", 1)
                raise

        except _TRANSPORT_RETRYABLE_ERRORS as e:
            # A timeout, a connection that could not be opened or secured, or one
            # dropped before the reply arrived. This client pins botocore to one
            # attempt (#1706), so without this branch every one of them fell to
            # ``except Exception`` below and failed on its first attempt (#2386).
            error_message = str(e)
            # Not one that fails identically every time (see the converse ladder).
            if is_deterministic_transport_failure(e):
                logger.error(
                    f"Non-retryable Bedrock error for embedding model {model_id}: "
                    f"deterministic transport failure - {error_message}"
                )
                self._put_metric("BedrockEmbeddingRequestsFailed", 1)
                self._put_metric("BedrockEmbeddingNonRetryableErrors", 1)
                raise
            self._put_metric("BedrockEmbeddingTimeouts", 1)

            if retry_count >= max_retries:
                logger.error(
                    f"Max retries ({max_retries}) exceeded for embedding. "
                    f"Last transport error: {error_message}"
                )
                self._put_metric("BedrockEmbeddingRequestsFailed", 1)
                self._put_metric("BedrockEmbeddingMaxRetriesExceeded", 1)
                raise

            backoff = self._backoff_within_invocation(retry_count)
            worst = max(worst_attempt_seconds, time.time() - attempt_start_time)
            if attempt_cannot_finish(worst + backoff, "Bedrock embedding"):
                self._put_metric("BedrockEmbeddingRequestsFailed", 1)
                self._put_metric("BedrockEmbeddingRetryAbandonedOutOfTime", 1)
                raise

            logger.warning(
                f"Bedrock embedding transport error (attempt {retry_count + 1}/"
                f"{max_retries}). Error: {error_message}. "
                f"Backing off for {backoff:.2f}s"
            )
            time.sleep(backoff)

            _drop_failed_attempt(e, stop_at=caller_exception)
            retry = (retry_count + 1, worst)

        except Exception as e:
            logger.error(
                f"Unexpected error generating embedding: {str(e)}", exc_info=True
            )
            self._put_metric("BedrockEmbeddingRequestsFailed", 1)
            self._put_metric("BedrockEmbeddingUnexpectedErrors", 1)
            raise

        # Retried outside the handler, for the reason given in ``_invoke_with_retry``
        # (#1678).
        # Unreachable: the try returns, and every handler retries or raises.
        if retry is None:
            raise RuntimeError("Bedrock embedding retry ladder fell through")
        next_retry_count, worst = retry
        return self._generate_embedding_with_retry(
            model_id=model_id,
            request_body=request_body,
            normalized_text=normalized_text,
            retry_count=next_retry_count,
            max_retries=max_retries,
            worst_attempt_seconds=worst,
            usage=usage,
        )

    def extract_text_from_response(self, response: Dict[str, Any]) -> str:
        """
        Extract text from a Bedrock response.

        Args:
            response: Bedrock response object

        Returns:
            Extracted text content
        """
        response_obj = response.get("response", response)
        content = response_obj["output"]["message"].get("content", [])
        if not content or len(content) == 0:
            logger = logging.getLogger(__name__)
            logger.error(
                "LLM returned empty content array",
                extra={"response": response_obj},
            )
            return ""
        # Reasoning models (Claude Sonnet 5 / 4.6+, and any model with extended
        # thinking on) prepend one or more `reasoningContent` blocks BEFORE the
        # answer `text` block, so content[0] is often not the text. Concatenate
        # every `text` block (skipping reasoningContent) so we return the actual
        # answer regardless of block ordering. Falls back to the old behavior for
        # single-block responses.
        text_parts = [
            item["text"]
            for item in content
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        ]
        return "".join(text_parts)

    def extract_tool_use_from_response(
        self, response: Dict[str, Any], tool_name: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """
        Extract the structured ``toolUse.input`` dict from a Bedrock response.

        Accepts either the metering-wrapped response returned by
        ``invoke_model`` or a raw Converse response, matching
        ``extract_text_from_response``.

        Like that method, this scans **every** content block rather than
        indexing ``content[0]``: reasoning models (Claude Sonnet 5 / 4.6+, and
        any model with extended thinking on) emit one or more
        ``reasoningContent`` blocks BEFORE the answer block, so the ``toolUse``
        block is frequently not first.

        A None return is a normal, expected outcome — a model can accept a
        ``toolConfig`` and still answer in prose (``stopReason`` ``end_turn``
        rather than ``tool_use``), so callers should fall back to
        ``extract_text_from_response()`` and parse/validate from there.

        Args:
            response: Bedrock response object (wrapped or raw).
            tool_name: Optional tool name to match. When given, ``toolUse``
                blocks for other tools are skipped — useful when the request
                declared more than one tool.

        Returns:
            The tool's ``input`` dict, or None if the response contains no
            matching ``toolUse`` block with a dict input.
        """
        response_obj = response.get("response", response)
        try:
            content = response_obj["output"]["message"].get("content", []) or []
        except (KeyError, TypeError):
            logger.warning(
                "Response has no output.message.content; cannot extract toolUse"
            )
            return None

        for item in content:
            if not isinstance(item, dict):
                continue
            tool_use = item.get("toolUse")
            if not isinstance(tool_use, dict):
                continue
            if tool_name is not None and tool_use.get("name") != tool_name:
                continue
            tool_input = tool_use.get("input")
            if isinstance(tool_input, dict):
                return tool_input
            logger.warning(
                "toolUse block for '%s' had a non-dict input (%s); skipping",
                tool_use.get("name"),
                type(tool_input).__name__,
            )

        return None

    def format_prompt(
        self,
        prompt_template: str,
        substitutions: dict[str, str],
        required_placeholders: list[str] | None = None,
    ) -> str:
        """
        Prepare prompt from template by replacing placeholders with values.

        Only the ``{PLACEHOLDER}`` names in ``substitutions`` are replaced; every
        other character of the template is prompt text and is passed through as
        written. That includes a ``%``, which an operator writing "over 90%
        confident" has no reason to escape, and a ``%``-shaped sequence that is
        not an IDP placeholder, such as a literal ``%(FOO)s``. A ``{NAME}`` with
        no value offered is left in place rather than emptied.

        Args:
            prompt_template: The prompt template with placeholders in {PLACEHOLDER} format
            substitutions: Dictionary of placeholder values
            required_placeholders: List of placeholder names that must be present in the template

        Returns:
            String with placeholders replaced by values

        Raises:
            ValueError: If a required placeholder is missing from the template
        """
        # Comments ({# ... #}) document a template and are never sent. Services
        # normally receive templates with them already removed by the runtime
        # config reader; this covers a template handed in directly. A placeholder
        # that appears only inside a comment does not count as present.
        prompt_template = strip_prompt_comments(prompt_template)

        # Validate required placeholders against the template the caller passed,
        # before any rewriting below changes what the string looks like.
        if required_placeholders:
            missing_placeholders = [
                p for p in required_placeholders if f"{{{p}}}" not in prompt_template
            ]
            if missing_placeholders:
                raise ValueError(
                    f"Prompt template must contain the following placeholders: {', '.join([f'{{{p}}}' for p in missing_placeholders])}"
                )

        # Substitution below is done with the % operator, so every % in the
        # operator-authored text is a conversion specifier to it: "90% confident"
        # raises TypeError and "%(FOO)s" would be read as a substitution the
        # caller never offered. Escape them to literals first. This runs BEFORE
        # the {KEY} -> %(KEY)s rewrite so it cannot touch the conversions this
        # function introduces itself; escaping afterwards would double-escape
        # them and emit "%(KEY)s" verbatim instead of the value.
        #
        # The alternation matches an existing "%%" in preference to a bare "%",
        # which leaves an already-escaped "%%" rendering as one "%" rather than
        # turning it into two. That spelling is the workaround operators have
        # had to use until now, so prompts in the wild carry it.
        prompt_template = _LITERAL_PERCENT.sub("%%", prompt_template)

        # Check if template uses {PLACEHOLDER} format and convert to %(PLACEHOLDER)s for secure replacement
        if any(f"{{{key}}}" in prompt_template for key in substitutions):
            for key in substitutions:
                placeholder = f"{{{key}}}"
                if placeholder in prompt_template:
                    prompt_template = prompt_template.replace(placeholder, f"%({key})s")

        # Apply substitutions using % operator which is safer than .format()
        return prompt_template % substitutions

    def _invoke_lambda_hook(
        self,
        lambda_arn: Optional[str],
        system_prompt: Union[str, List[Dict[str, str]]],
        content: List[Dict[str, Any]],
        temperature: Union[float, str] = 0.0,
        top_k: Optional[Union[float, str]] = None,
        top_p: Optional[Union[float, str]] = None,
        max_tokens: Optional[Union[int, str]] = None,
        max_retries: Optional[int] = None,
        context: str = "Unspecified",
    ) -> Dict[str, Any]:
        """
        Invoke a custom Lambda function instead of Bedrock for LLM inference.

        The Lambda receives a Converse API-compatible payload with images converted
        to S3 references (to avoid Lambda's 6MB payload limit). The Lambda must
        return a Converse API-compatible response.

        Args:
            lambda_arn: ARN of the Lambda function to invoke
            system_prompt: The system prompt as string or list of content objects
            content: The content for the user message (can include text and images)
            temperature: The temperature parameter for model inference
            top_k: Optional top_k parameter
            top_p: Optional top_p parameter
            max_tokens: Optional max_tokens parameter
            max_retries: Optional override for retry count
            context: Context prefix for metering key

        Returns:
            Response object with metering information (same format as Bedrock responses)

        Raises:
            ValueError: If lambda_arn is not provided or invalid
            Exception: If Lambda invocation fails after retries
        """
        lambda_arn = validate_lambda_hook_arn(lambda_arn)

        self._put_metric("LambdaHookRequestsTotal", 1)

        # Format system prompt
        if isinstance(system_prompt, str):
            formatted_system_prompt = [{"text": system_prompt}]
        else:
            formatted_system_prompt = system_prompt

        # Strip <<CACHEPOINT>> tags from content (not applicable to custom Lambda)
        processed_content = []
        for item in content:
            if (
                "text" in item
                and isinstance(item["text"], str)
                and "<<CACHEPOINT>>" in item["text"]
            ):
                clean_text = item["text"].replace("<<CACHEPOINT>>", "")
                processed_content.append({"text": clean_text})
            else:
                processed_content.append(item)

        # Convert inline image bytes to S3 references to avoid 6MB Lambda payload limit
        processed_content = self._convert_images_to_s3_refs(processed_content)
        # Documents too: a JSON payload cannot carry their bytes at all.
        processed_content = self._convert_documents_to_s3_refs(processed_content)

        # Convert temperature to float
        if isinstance(temperature, str):
            try:
                temperature = float(temperature)
            except ValueError:
                temperature = 0.0

        # Build inference config
        inference_config: Dict[str, Any] = {"temperature": temperature}

        if top_p is not None:
            if isinstance(top_p, str):
                try:
                    top_p = float(top_p)
                except ValueError:
                    top_p = None
            if top_p is not None and top_p > 0:
                inference_config["topP"] = top_p

        if top_k is not None:
            if isinstance(top_k, str):
                try:
                    top_k = float(top_k)
                except ValueError:
                    top_k = None
            if top_k is not None:
                inference_config["topK"] = int(top_k)

        if max_tokens is not None:
            if isinstance(max_tokens, str):
                try:
                    max_tokens = int(max_tokens)
                except ValueError:
                    max_tokens = None
            if max_tokens is not None:
                inference_config["maxTokens"] = max_tokens

        # Build the Converse API-compatible payload for the Lambda
        message = {"role": "user", "content": processed_content}
        lambda_payload = {
            "modelId": LAMBDA_HOOK_MODEL_ID,
            "messages": [message],
            "system": formatted_system_prompt,
            "inferenceConfig": inference_config,
            "context": context,
        }

        # Invoke Lambda with retry logic
        effective_max_retries = (
            max_retries if max_retries is not None else self.max_retries
        )
        request_start_time = time.time()

        return self._invoke_lambda_hook_with_retry(
            lambda_arn=lambda_arn,
            lambda_payload=lambda_payload,
            retry_count=0,
            max_retries=effective_max_retries,
            request_start_time=request_start_time,
            context=context,
        )

    def _convert_images_to_s3_refs(
        self, content: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """
        Convert inline image bytes in content to S3 references.

        This prevents hitting the Lambda 6MB payload limit when documents
        contain multiple page images. Images are uploaded to the working
        bucket under a temp/lambdahook/ prefix.

        Images that already use s3Location references are passed through unchanged.

        Args:
            content: Content list with potential inline image bytes

        Returns:
            Content list with images converted to S3 references
        """
        import base64
        import uuid

        # Text-only content (a Chat with Document turn, which runs with no staging
        # bucket) has nothing to stage, so it is not warned about below.
        if not any("image" in item for item in content):
            return content

        working_bucket = self._lambda_hook_bucket()
        if not working_bucket:
            logger.warning(
                "WORKING_BUCKET not set - cannot convert images to S3 refs for LambdaHook. "
                "Images will be sent inline (may hit 6MB Lambda payload limit)."
            )
            return content

        converted_content = []
        image_count = 0

        for item in content:
            if "image" not in item:
                converted_content.append(item)
                continue

            image_data = item["image"]
            source = image_data.get("source", {})
            img_format = image_data.get("format", "jpeg")

            # Skip if already an S3 reference
            if "s3Location" in source:
                converted_content.append(item)
                continue

            # Get the inline bytes
            img_bytes = source.get("bytes")
            if img_bytes is None:
                converted_content.append(item)
                continue

            # Handle base64-encoded strings (from serialized payloads)
            if isinstance(img_bytes, str):
                try:
                    img_bytes = base64.b64decode(img_bytes)
                except Exception:
                    logger.warning(
                        "Failed to decode base64 image data, passing through"
                    )
                    converted_content.append(item)
                    continue

            # Upload to S3
            image_key = f"temp/lambdahook/{uuid.uuid4().hex}.{img_format}"
            try:
                content_type_map = {
                    "jpeg": "image/jpeg",
                    "png": "image/png",
                    "gif": "image/gif",
                    "webp": "image/webp",
                }
                content_type = content_type_map.get(
                    img_format, "application/octet-stream"
                )

                self.s3_client.put_object(
                    Bucket=working_bucket,
                    Key=image_key,
                    Body=img_bytes,
                    ContentType=content_type,
                )

                s3_uri = f"s3://{working_bucket}/{image_key}"
                image_count += 1

                # Replace inline bytes with S3 reference
                s3_location = {"uri": s3_uri}
                # Only include bucketOwner if AWS_ACCOUNT_ID is set (Bedrock requires valid 12-digit ID or omit)
                account_id = os.environ.get("AWS_ACCOUNT_ID", "")
                if account_id and len(account_id) == 12:
                    s3_location["bucketOwner"] = account_id

                converted_content.append(
                    {
                        "image": {
                            "format": img_format,
                            "source": {
                                "s3Location": s3_location,
                            },
                        }
                    }
                )

                logger.debug(f"Uploaded image to S3: {s3_uri} ({len(img_bytes)} bytes)")

            except Exception as e:
                logger.warning(
                    f"Failed to upload image to S3 for LambdaHook: {str(e)}. "
                    "Falling back to inline bytes (may hit payload limit)."
                )
                converted_content.append(item)

        if image_count > 0:
            logger.info(
                f"Converted {image_count} inline image(s) to S3 references for LambdaHook"
            )

        return converted_content

    #: MIME types for the Converse ``DocumentBlock`` formats.
    _DOCUMENT_CONTENT_TYPES = {
        "pdf": "application/pdf",
        "csv": "text/csv",
        "doc": "application/msword",
        "docx": (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        ),
        "xls": "application/vnd.ms-excel",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "html": "text/html",
        "txt": "text/plain",
        "md": "text/markdown",
    }

    def _convert_documents_to_s3_refs(
        self, content: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Replace inline ``document`` block bytes with an S3 reference.

        The hook payload is JSON, so a document's bytes cannot reach the hook as
        bytes: serialized, they arrive as the text of a Python ``b'...'`` literal
        the hook cannot use. Each such block is uploaded to the staging bucket
        under ``temp/lambdahook/`` and sent as ``document.source.s3Location``, the
        same shape images take; ``format`` and ``name`` are kept. A block that
        already uses ``s3Location`` (or carries no bytes) is passed through.

        Unlike an image, a document that cannot be staged is refused rather than
        sent inline, since an inline document is never usable by the hook.

        Raises:
            ValueError: When a document carries bytes and no staging bucket is
                set, or its upload fails.
        """
        import base64
        import uuid

        if not any("document" in item for item in content):
            return content

        bucket = self._lambda_hook_bucket()
        converted: List[Dict[str, Any]] = []
        document_count = 0
        for item in content:
            if "document" not in item:
                converted.append(item)
                continue
            document = item["document"]
            source = document.get("source", {})
            doc_bytes = source.get("bytes")
            if "s3Location" in source or doc_bytes is None:
                converted.append(item)
                continue
            if isinstance(doc_bytes, str):
                doc_bytes = base64.b64decode(doc_bytes)
            if not bucket:
                raise ValueError(
                    "A LambdaHook call carries a document, and no staging bucket "
                    "is set to pass it to the hook by S3 reference. Set "
                    "WORKING_BUCKET or DISCOVERY_BUCKET to a bucket the hook can "
                    "read; the document is written under temp/lambdahook/. "
                    "idp-cli and the SDK stage in the stack's DiscoveryBucket "
                    "when run with a stack that has one, and a headless stack "
                    "has none."
                )
            doc_format = str(document.get("format") or "pdf")
            key = f"temp/lambdahook/{uuid.uuid4().hex}.{doc_format}"
            try:
                self.s3_client.put_object(
                    Bucket=bucket,
                    Key=key,
                    Body=doc_bytes,
                    ContentType=self._DOCUMENT_CONTENT_TYPES.get(
                        doc_format, "application/octet-stream"
                    ),
                )
            except Exception as e:
                raise ValueError(
                    f"Failed to stage a document in S3 for LambdaHook: {e}"
                ) from e
            s3_location: Dict[str, str] = {"uri": f"s3://{bucket}/{key}"}
            account_id = os.environ.get("AWS_ACCOUNT_ID", "")
            if account_id and len(account_id) == 12:
                s3_location["bucketOwner"] = account_id
            block: Dict[str, Any] = {
                "format": doc_format,
                "source": {"s3Location": s3_location},
            }
            if document.get("name"):
                block["name"] = document["name"]
            converted.append({"document": block})
            document_count += 1
        if document_count:
            logger.info(
                f"Converted {document_count} inline document(s) to S3 references "
                "for LambdaHook"
            )
        return converted

    def _invoke_lambda_hook_with_retry(
        self,
        lambda_arn: str,
        lambda_payload: Dict[str, Any],
        retry_count: int,
        max_retries: int,
        request_start_time: float,
        last_exception: Optional[Exception] = None,
        context: str = "Unspecified",
        worst_attempt_seconds: float = 0.0,
    ) -> Dict[str, Any]:
        """
        Invoke Lambda hook with retry logic for transient failures.

        Args:
            lambda_arn: ARN of the Lambda function
            lambda_payload: Converse API-compatible payload
            retry_count: Current retry attempt
            max_retries: Maximum retry attempts
            request_start_time: When the original request started
            last_exception: Last exception for error reporting
            context: Context for metering

        Returns:
            Response with metering information

        Raises:
            Exception: If invocation fails after all retries
        """
        # Bound before the try so the handlers can measure the attempt they are
        # handling; reassigned immediately before the invoke.
        attempt_start_time = time.time()
        # Every retry this ladder makes, including the function-error retry, is
        # decided inside the try statement and MADE after it. See
        # ``_invoke_with_retry`` for why not from an ``except`` handler. The
        # function-error retry used to be made from the try BODY instead, which no
        # exception is being handled in, but which this frame's own handlers still
        # cover: whatever the nested ladder finally raised was caught a second time
        # here and retried again on this frame's count, so the bound applied per
        # level rather than per request. Measured with ``max_retries=4``: one
        # function error followed by read timeouts or throttles made 9 invocations
        # rather than 5, every one re-running whatever the hook charges for (#1706).
        retry: Optional[Tuple[int, float]] = None
        # Whatever the CALLER was handling when it called in. Not ours to touch.
        caller_exception = sys.exc_info()[1]
        try:
            logger.info(
                f"LambdaHook request attempt {retry_count + 1}/{max_retries}: "
                f"ARN={lambda_arn}, context={context}"
            )

            attempt_start_time = time.time()

            # Invoke Lambda synchronously. The payload is serialised inline rather
            # than bound to a local, so this frame holds no copy of the serialised
            # request (every page image, base64) while a later attempt runs (#1678).
            response = self.lambda_client.invoke(
                FunctionName=lambda_arn,
                InvocationType="RequestResponse",
                Payload=json.dumps(lambda_payload, default=str).encode("utf-8"),
            )

            duration = time.time() - attempt_start_time

            # Check for Lambda-level errors
            function_error = response.get("FunctionError")

            if function_error:
                error_payload = json.loads(response["Payload"].read().decode("utf-8"))
                error_message = error_payload.get("errorMessage", str(error_payload))
                logger.error(
                    f"LambdaHook function error ({function_error}): {error_message}"
                )

                # Retry on unhandled errors (transient issues)
                if function_error == "Unhandled" and retry_count < max_retries:
                    backoff = self._backoff_within_invocation(retry_count)
                    # A hook invocation is the most expensive attempt this client
                    # makes: ``lambda_client`` waits 840 s for one, so two of them
                    # exceed the 900 s caller, and every attempt re-runs whatever the
                    # hook charges for. Raising here is caught by this method's own
                    # ``except Exception`` below, which does not retry a
                    # ``RuntimeError`` — the same route the exhausted path takes.
                    worst = max(worst_attempt_seconds, duration)
                    if attempt_cannot_finish(worst + backoff, "LambdaHook"):
                        # ``LambdaHookRequestsFailed`` is NOT emitted here: this raise
                        # is caught by this method's own ``except Exception`` below,
                        # which declines to retry a ``RuntimeError`` and emits it on
                        # the way out. Emitting it at both points counted one failed
                        # request twice.
                        self._put_metric("LambdaHookRetryAbandonedOutOfTime", 1)
                        raise RuntimeError(
                            f"LambdaHook function error: {error_message}"
                        )
                    logger.warning(
                        f"LambdaHook transient error, retrying in {backoff:.2f}s"
                    )
                    time.sleep(backoff)
                    retry = (retry_count + 1, worst)
                else:
                    # Not counted here either, for the same reason as the
                    # out-of-time raise above: ``except Exception`` below counts it on
                    # the way out. Counting it at both points reported every request
                    # that ended on a function error as two failures (#1706).
                    # ``function_error`` says which kind it was, for a caller that
                    # retries in its own ladder (LambdaHookConverseClient).
                    error = RuntimeError(f"LambdaHook function error: {error_message}")
                    error.function_error = function_error  # type: ignore[attr-defined]
                    raise error
            else:
                # Parse response payload
                response_payload = json.loads(
                    response["Payload"].read().decode("utf-8")
                )

                logger.info(
                    f"LambdaHook request successful after {retry_count + 1} attempts. "
                    f"Duration: {duration:.2f}s"
                )

                # Extract usage/metering from the Lambda response
                # A reply that is JSON but not an object (a bare list, null) has
                # no usage; it is returned for the caller to refuse, not retried
                # as an unexpected error that every attempt would repeat.
                usage = (
                    response_payload.get("usage", {})
                    if isinstance(response_payload, dict)
                    else {}
                )
                if not usage:
                    # Provide default metering if Lambda doesn't return usage
                    usage = {
                        "inputTokens": 0,
                        "outputTokens": 0,
                        "totalTokens": 0,
                    }

                # Track metrics
                self._put_metric("LambdaHookRequestsSucceeded", 1)
                self._put_metric(
                    "LambdaHookRequestLatency", duration * 1000, "Milliseconds"
                )

                total_duration = time.time() - request_start_time
                self._put_metric(
                    "LambdaHookTotalLatency", total_duration * 1000, "Milliseconds"
                )

                # Build response in the same format as Bedrock responses (numeric
                # usage entries only — see the Bedrock site).
                response_with_metering = {
                    "response": response_payload,
                    "metering": {
                        # Keyed on the bare FUNCTION NAME, never the raw ARN: an ARN
                        # embeds account id and region, so no shipped pricing entry
                        # could ever match it, and its ':function:' delimiter is not
                        # a '/' so the pricing suffix walk cannot split it either.
                        # See lambda_hook_metering_name.
                        f"{context}/lambda_hook/{lambda_hook_metering_name(lambda_arn)}": {
                            **numeric_usage(usage),
                            "requests": 1,
                        }
                    },
                }

                return response_with_metering

        except ClientError as e:
            error_code = e.response["Error"]["Code"]
            error_message = e.response["Error"]["Message"]

            retryable_errors = [
                "TooManyRequestsException",
                "ServiceException",
                "EC2ThrottledException",
                "ResourceConflictException",
            ]

            if error_code in retryable_errors and retry_count < max_retries:
                self._put_metric("LambdaHookThrottles", 1)
                backoff = self._backoff_within_invocation(retry_count)
                worst = max(worst_attempt_seconds, time.time() - attempt_start_time)
                if attempt_cannot_finish(worst + backoff, "LambdaHook"):
                    self._put_metric("LambdaHookRequestsFailed", 1)
                    self._put_metric("LambdaHookRetryAbandonedOutOfTime", 1)
                    raise
                logger.warning(
                    f"LambdaHook throttled ({error_code}), retrying in {backoff:.2f}s"
                )
                time.sleep(backoff)
                _drop_failed_attempt(e, stop_at=caller_exception)
                retry = (retry_count + 1, worst)
            else:
                logger.error(f"LambdaHook error: {error_code} - {error_message}")
                self._put_metric("LambdaHookRequestsFailed", 1)
                raise

        except Exception as e:
            error_message = str(e)
            if "RuntimeError" not in type(e).__name__ and retry_count < max_retries:
                backoff = self._backoff_within_invocation(retry_count)
                # This is the branch a read timeout lands in, and ``lambda_client``
                # waits 840 s for one. Nominally eight of those is 6,720 s inside a
                # 900 s caller, each re-running the hook's paid work.
                worst = max(worst_attempt_seconds, time.time() - attempt_start_time)
                if attempt_cannot_finish(worst + backoff, "LambdaHook"):
                    self._put_metric("LambdaHookRequestsFailed", 1)
                    self._put_metric("LambdaHookRetryAbandonedOutOfTime", 1)
                    raise
                logger.warning(
                    f"LambdaHook unexpected error, retrying in {backoff:.2f}s: {error_message}"
                )
                time.sleep(backoff)
                _drop_failed_attempt(e, stop_at=caller_exception)
                retry = (retry_count + 1, worst)
            else:
                logger.error(f"LambdaHook failed: {error_message}", exc_info=True)
                self._put_metric("LambdaHookRequestsFailed", 1)
                raise

        # Retried outside the handler, for the reason given in ``_invoke_with_retry``
        # (#1678).
        # Unreachable: the try returns, and every handler retries or raises.
        if retry is None:
            raise RuntimeError("LambdaHook retry ladder fell through")
        next_retry_count, worst = retry
        return self._invoke_lambda_hook_with_retry(
            lambda_arn=lambda_arn,
            lambda_payload=lambda_payload,
            retry_count=next_retry_count,
            max_retries=max_retries,
            request_start_time=request_start_time,
            context=context,
            worst_attempt_seconds=worst,
        )

    def _calculate_backoff(self, retry_count: int) -> float:
        """
        Calculate exponential backoff time with jitter.

        Args:
            retry_count: Current retry attempt (0-based)

        Returns:
            Backoff time in seconds
        """
        # Exponential backoff with base of 2
        backoff_seconds = min(self.max_backoff, self.initial_backoff * (2**retry_count))

        # Add jitter (random value between 0 and 1 second)
        jitter = random.random()  # nosec B311 - retry jitter

        return backoff_seconds + jitter

    def _backoff_within_invocation(self, retry_count: int) -> float:
        """:meth:`_calculate_backoff`, shortened so the sleep stays in this invocation.

        The ladder is seven retries deep doubling from ``initial_backoff``, so its
        sleeps run 2, 4, 8, 16, 32, 64, 128 s plus up to a second of jitter each —
        254.0 to 261.0 s in total, more than a quarter of a 900 s Lambda and spent
        making no progress. (``max_backoff`` is 300 s and never binds at seven
        retries: it would first apply at the eighth, one past the end. It bounds the
        ladder only if ``max_retries`` is raised.) Sleeping past the deadline is worse
        than useless: the function is killed mid-sleep, which Step Functions
        classifies as deterministic (``Sandbox.Timedout``, ``MaxAttempts: 1`` since
        #917) rather than as the transient failure it is.

        Returns 0.0 when nothing is left to spend, which means the next attempt goes
        out immediately. That is the deliberate asymmetry the deadline bound has
        everywhere in this codebase: proximity to the wall shortens sleeps, it does
        not by itself end a ladder, because a cheap attempt may still succeed. What
        ends a ladder is an attempt whose own measured cost no longer fits
        (:func:`~idp_common.lambda_deadline.attempt_cannot_finish`), and the callers
        below ask that separately.

        Outside Lambda, and in any invocation where no handler published a deadline,
        this returns :meth:`_calculate_backoff` unchanged.
        """
        requested = self._calculate_backoff(retry_count)
        allowed = clamp_sleep_to_budgets(requested)
        if allowed < requested:
            remaining = remaining_invocation_seconds()
            # Says what it did and nothing about what happens next. This line is
            # emitted BEFORE the caller asks whether the next attempt fits, so any
            # sentence about where the saved time goes is a claim this function is not
            # in a position to make — and it sat directly above "another one cannot
            # finish" in the log whenever the gate then refused.
            logger.warning(
                "Shortening Bedrock retry backoff from %.1fs to %.1fs to stay inside "
                "this invocation (%s left).",
                requested,
                allowed,
                f"{remaining:.1f}s" if remaining is not None else "unknown",
            )
        return allowed

    def _put_metric(
        self, metric_name: str, value: Union[int, float], unit: str = "Count"
    ):
        """
        Publish a metric if metrics are enabled.

        Args:
            metric_name: Name of the metric
            value: Metric value
            unit: Metric unit (default: Count)
        """
        if self.metrics_enabled:
            try:
                from ..metrics import put_metric

                put_metric(metric_name, value, unit)
            except Exception as e:
                logger.warning(f"Failed to publish metric {metric_name}: {str(e)}")

    def _sanitize_messages_for_logging(
        self, messages: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """
        Create a copy of messages with image content replaced for logging.

        Args:
            messages: List of message objects for Bedrock API

        Returns:
            Sanitized message objects suitable for logging
        """
        sanitized = copy.deepcopy(messages)
        from idp_common.document_attributes import redact_prompt_text

        for message in sanitized:
            if "content" in message and isinstance(message["content"], list):
                for content_item in message["content"]:
                    # Opted-in document attributes (#1851) are never logged.
                    if isinstance(content_item, dict) and "text" in content_item:
                        content_item["text"] = redact_prompt_text(content_item["text"])
                    # Check for image type content
                    if (
                        isinstance(content_item, dict)
                        and content_item.get("type") == "image"
                    ):
                        # Replace actual image data with placeholder
                        if "source" in content_item:
                            content_item["source"] = {"data": "[image_data]"}
                    elif isinstance(content_item, dict) and "image" in content_item:
                        # Handle different image format used by some models
                        content_item["image"] = "[image_data]"
                    elif isinstance(content_item, dict) and "bytes" in content_item:
                        # Handle raw binary format
                        content_item["bytes"] = "[binary_data]"
                    elif isinstance(content_item, dict) and "document" in content_item:
                        # Handle different image format used by some models
                        content_item["document"] = "[document_data]"

        return sanitized

    def _sanitize_response_for_logging(
        self, response: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        Create a sanitized copy of the response suitable for logging.

        Args:
            response: Response from Bedrock API

        Returns:
            Sanitized response suitable for logging
        """
        # Create a deep copy to avoid modifying the original
        sanitized = copy.deepcopy(response)

        # For very large responses, limit the content for logging
        if "output" in sanitized and "message" in sanitized["output"]:
            message = sanitized["output"]["message"]
            if "content" in message:
                content = message["content"]

                # Handle list of content items (multimodal responses)
                if isinstance(content, list):
                    for i, item in enumerate(content):
                        if isinstance(item, dict):
                            # Truncate text content if too long
                            if (
                                "text" in item
                                and isinstance(item["text"], str)
                                and len(item["text"]) > 500
                            ):
                                item["text"] = item["text"][:500] + "... [truncated]"
                            # Replace image data with placeholder
                            if "image" in item:
                                item["image"] = "[image_data]"
                # Handle string content
                elif isinstance(content, str) and len(content) > 500:
                    message["content"] = content[:500] + "... [truncated]"

        return sanitized


# Create a default client instance
default_client = BedrockClient()

# Export the default client as invoke_model for backward compatibility
invoke_model = default_client

# Add docstring to the exported function for better IDE support
invoke_model.__doc__ = """
Invoke a Bedrock model with retry logic.

Args:
    model_id: The Bedrock model ID (e.g., 'us.anthropic.claude-sonnet-4-6')
    system_prompt: The system prompt as string or list of content objects
    content: The content for the user message (can include text and images)
    temperature: The temperature parameter for model inference (float or string)
    top_k: Optional top_k parameter (float or string)
    top_p: Optional top_p parameter (float or string)
    max_tokens: Optional max_tokens parameter (int or string)
    max_retries: Optional override for the instance's max_retries setting
    context: Context prefix for metering key (default: "Unspecified")
    tool_config: Optional Converse toolConfig dict (see BedrockClient.invoke_model)
    tool_choice: Optional Converse toolChoice dict (see BedrockClient.invoke_model)
    output_config: Optional Converse outputConfig dict (see BedrockClient.invoke_model)
    stream: Call converse_stream and assemble the reply (see BedrockClient.invoke_model)
    stream_watch: With stream, a factory for a watch that can stop the reply early
        (see BedrockClient.invoke_model)

Returns:
    Bedrock response object with metering information
"""
