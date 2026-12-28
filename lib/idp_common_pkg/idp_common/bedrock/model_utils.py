# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Utility functions for Bedrock model ID handling.

This module provides utilities for parsing model IDs and extracting
service tier information from model ID suffixes.
"""

import logging
import math
import os
import re
import ssl
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping, Optional, Tuple

import botocore.exceptions
import yaml
from urllib3.exceptions import SSLError as Urllib3SSLError
from urllib3.util.ssl_match_hostname import CertificateError

from idp_common import deployment_env

logger = logging.getLogger(__name__)

#: botocore's transport failures for a request that got no complete response: the
#: two base classes botocore's own ``standard`` retry mode treats as transient
#: (``botocore.retries.standard.TransientRetryableChecker``). ``ConnectionError``
#: covers a connection that could not be opened or secured (``EndpointConnectionError``,
#: ``ConnectTimeoutError``, ``SSLError``, ``ProxyConnectionError``); ``HTTPClientError``
#: covers one that failed after the request was sent (``ConnectionClosedError``,
#: ``ReadTimeoutError``, ``ResponseStreamingError``, and any other urllib3 failure
#: botocore's ``httpsession.send`` rewraps).
#:
#: Every Bedrock client in this package pins botocore to one attempt so that its own
#: ladder is the only retry layer (#1706), which makes each ladder responsible for
#: everything botocore would have retried. They catch these BASES rather than a list
#: of subclasses: a list missed ``SSLError`` (a TLS session that broke, such as an
#: unexpected EOF, #2386) and before that ``ConnectionClosedError``.
#: What they do not retry is what arrives under these bases and fails the same way on
#: every attempt — a certificate that failed verification, which botocore reports
#: with the same ``SSLError`` class as a TLS session that broke, a TLS negotiation the
#: peer refused, a missing CA bundle, a request botocore could not build:
#: :func:`is_deterministic_transport_failure` is that rule.
#: ``tests/unit/bedrock/test_transport_retry_vocabulary.py`` pins this tuple to
#: botocore's checker, so a botocore that widens its own set fails there.
BOTOCORE_TRANSIENT_TRANSPORT_ERRORS: Tuple[type[Exception], ...] = (
    botocore.exceptions.ConnectionError,
    botocore.exceptions.HTTPClientError,
)

#: OpenSSL's reason name for a certificate that failed verification, as it appears
#: in the text of every exception that carries one (``[SSL: CERTIFICATE_VERIFY_FAILED]
#: certificate verify failed: ...``), including a hostname mismatch.
_CERTIFICATE_VERIFY_FAILED = "certificate_verify_failed"

_MAX_TRANSPORT_CHAIN = 16

#: The TLS failures whose text is read for OpenSSL's reason name. Not botocore's own
#: ``SSLError``: its message embeds the request URL, so a model id or endpoint that
#: happened to contain the reason name would stop a transient failure being retried.
#: The reason is read from the urllib3 or ``ssl`` exception botocore wraps.
_SSL_ERROR_TYPES: Tuple[type[Exception], ...] = (
    Urllib3SSLError,
    ssl.SSLError,
)


def _transport_chain(error: BaseException):
    """``error`` and what it wraps: botocore's ``error=`` kwarg, exception ``args``
    (urllib3's ``SSLError`` holds the ``ssl`` exception there) and ``__cause__``.

    Never ``__context__``, for the reason ``utils.transient_errors`` gives: it is set
    on any exception raised while another is being handled, so a caller's handled
    failure would decide this one's verdict. Cycle-safe and bounded."""
    seen: set[int] = set()
    pending: list[BaseException] = [error]
    while pending and len(seen) < _MAX_TRANSPORT_CHAIN:
        node = pending.pop(0)
        if id(node) in seen:
            continue
        seen.add(id(node))
        yield node
        kwargs = getattr(node, "kwargs", None)
        if isinstance(kwargs, dict) and isinstance(kwargs.get("error"), BaseException):
            pending.append(kwargs["error"])
        pending.extend(a for a in node.args if isinstance(a, BaseException))
        if node.__cause__ is not None:
            pending.append(node.__cause__)


def is_certificate_verification_failure(error: BaseException) -> bool:
    """Whether ``error`` is, or wraps, a TLS certificate that failed verification.

    botocore raises the same ``SSLError`` for two different outcomes: a certificate
    that did not verify (an untrusted issuer, an expired certificate, a hostname
    mismatch, an intercepting proxy whose CA is not in the bundle), which fails the
    same way on every attempt, and a TLS session that broke (an unexpected EOF, a
    connection closed or reset mid-handshake), which is transient.
    Only the first is excluded from :data:`BOTOCORE_TRANSIENT_TRANSPORT_ERRORS`'s
    retries. Recognised by the ``ssl`` / urllib3 exception class urllib3 wraps, or
    by OpenSSL's reason name in the text when the class did not survive."""
    for node in _transport_chain(error):
        if isinstance(node, (ssl.SSLCertVerificationError, CertificateError)):
            return True
        if (
            isinstance(node, _SSL_ERROR_TYPES)
            and _CERTIFICATE_VERIFY_FAILED in str(node).lower()
        ):
            return True
    return False


#: OpenSSL reasons, upper-cased, that report a TLS negotiation the peer refused or
#: could not take part in: an ``https`` client talking to a plaintext port, no
#: protocol version or cipher in common, a client certificate the server rejected.
#: Each fails the same way on every attempt. Matched as substrings of the ``ssl``
#: exception's ``reason`` (OpenSSL spells the alerts ``SSLV3_ALERT_*`` or
#: ``TLSV1_ALERT_*``). A reason not named here keeps the transient verdict its
#: botocore class gives it, the answer botocore's own retries give.
_DETERMINISTIC_TLS_REASONS: tuple[str, ...] = (
    "WRONG_VERSION_NUMBER",
    "UNSUPPORTED_PROTOCOL",
    "NO_PROTOCOLS_AVAILABLE",
    "NO_SHARED_CIPHER",
    "ALERT_PROTOCOL_VERSION",
    "ALERT_HANDSHAKE_FAILURE",
    "ALERT_UNKNOWN_CA",
    "ALERT_ACCESS_DENIED",
    "ALERT_BAD_CERTIFICATE",
    "ALERT_CERTIFICATE_",
)

#: The standard library's errors for a path that names no readable file. Inside
#: botocore's ``SSLError`` they mean the CA bundle (``verify=`` or
#: ``AWS_CA_BUNDLE``) points at nothing, which is configuration, not the network.
#: Read only there: elsewhere in a transport failure they cannot come from a file.
#: ``PermissionError`` is left out, because ``EPERM`` is also what a socket call
#: reports when a firewall or a full connection-tracking table refuses it.
_MISSING_FILE_ERRORS: tuple[type[BaseException], ...] = (
    FileNotFoundError,
    IsADirectoryError,
    NotADirectoryError,
)


def is_deterministic_transport_failure(error: BaseException) -> bool:
    """Whether ``error`` is, or wraps, a transport failure that fails the same way on
    every attempt.

    botocore's two transient bases (``BOTOCORE_TRANSIENT_TRANSPORT_ERRORS``) are what
    its own retries treat as transient, and most of what arrives under them is. Some
    is not, and is judged by what botocore wrapped. This is the one rule every
    Bedrock retry ladder (converse, embedding, bedrock-mantle and the agentic
    decorator) and ``utils.transient_errors`` apply before treating a transport
    failure as transient:

    * a certificate that failed verification
      (:func:`is_certificate_verification_failure`);
    * a TLS negotiation the peer refused (:data:`_DETERMINISTIC_TLS_REASONS`);
    * a CA bundle path that names no file;
    * an ``HTTPClientError`` wrapping a ``ValueError`` or ``TypeError``: botocore's
      ``httpsession.send`` re-raises *any* exception from building or sending the
      request as ``HTTPClientError``, including an invalid header value or a
      malformed proxy URL. A network failure is an ``OSError``, never one of these.

    The botocore exception is found anywhere on ``error``'s transport chain
    (:func:`_transport_chain`), so a wrapper raised ``from`` it, as Strands raises
    one after a tool use, is judged by it. It lives here rather than in
    ``utils.transient_errors`` because ``utils`` imports ``bedrock.model_utils`` and
    this module imports nothing from ``idp_common`` at import time.
    """
    if is_certificate_verification_failure(error):
        return True
    return any(
        _wraps_deterministic_failure(node)
        for node in _transport_chain(error)
        if isinstance(node, BOTOCORE_TRANSIENT_TRANSPORT_ERRORS)
    )


def _wraps_deterministic_failure(node: BaseException) -> bool:
    """Whether botocore transport failure ``node`` wraps one of the deterministic
    causes :func:`is_deterministic_transport_failure` lists (the certificate rule
    aside)."""
    for wrapped in _transport_chain(node):
        if wrapped is node:
            continue
        if isinstance(node, botocore.exceptions.SSLError) and isinstance(
            wrapped, _MISSING_FILE_ERRORS
        ):
            return True
        if isinstance(wrapped, ssl.SSLError):
            # ``reason`` is set when OpenSSL raised it; the text carries the same
            # name as ``[SSL: <REASON>]`` and is all an exception built in Python has.
            # Read from the ``ssl`` exception only, never botocore's, whose message
            # embeds the request URL.
            reason = f"{getattr(wrapped, 'reason', None) or ''} {wrapped}".upper()
            if any(marker in reason for marker in _DETERMINISTIC_TLS_REASONS):
                return True
        if (
            isinstance(node, botocore.exceptions.HTTPClientError)
            and isinstance(wrapped, (ValueError, TypeError))
            and not isinstance(wrapped, OSError)
        ):
            return True
    return False


def parse_model_id(model_id: str) -> Tuple[str, Optional[str]]:
    """
    Parse a model ID to extract the base model ID and service tier.

    Model IDs can include an optional service tier suffix in the format:
    <base-model-id>[:<service-tier>]

    Examples:
        >>> parse_model_id("us.amazon.nova-2-lite-v1:0")
        ("us.amazon.nova-2-lite-v1:0", None)

        >>> parse_model_id("us.amazon.nova-2-lite-v1:0:flex")
        ("us.amazon.nova-2-lite-v1:0", "flex")

        >>> parse_model_id("us.amazon.nova-2-lite-v1:0:priority")
        ("us.amazon.nova-2-lite-v1:0", "priority")

        A version-less model ID still parses. Every Bedrock model ID used here
        historically ended in a ``:<version>`` segment, so a tier suffix meant a
        third colon-part; newer families (e.g. ``us.xai.grok-4.6``) carry no
        version segment, which left a 2-part ID with the tier silently
        unextracted and the whole string sent to Bedrock as the modelId:

        >>> parse_model_id("us.xai.grok-4.6:flex")
        ("us.xai.grok-4.6", "flex")

    Args:
        model_id: The model ID string, potentially with service tier suffix

    Returns:
        Tuple of (base_model_id, service_tier) where service_tier is None
        if no valid tier suffix is present
    """
    if not model_id:
        return model_id, None

    # Split on colons
    parts = model_id.split(":")

    # A single part cannot carry a tier suffix.
    if len(parts) < 2:
        return model_id, None

    # Check if last part is a valid service tier
    potential_tier = parts[-1].lower().strip()
    valid_tiers = ["flex", "priority"]

    if potential_tier in valid_tiers:
        # Reconstruct base model ID without the tier suffix
        base_model_id = ":".join(parts[:-1])
        return base_model_id, potential_tier

    # Last part is not a valid tier, return as-is
    return model_id, None


# The suffix that selects Anthropic's 1M-token context beta. Like a service-tier
# suffix (``:flex``, ``:priority``), it is stripped before Bedrock is called —
# ``parse_model_id`` removes a tier and passes it as ``converse_params
# ["serviceTier"]``, while this one is replaced by the ``context-1m-2025-08-07``
# beta header. What separates them is pricing, not the wire format: a service
# tier re-prices *every* request made in it (flex 0.5x, priority 1.75x) and has
# its own ``config_library/pricing.yaml`` entries, whereas the 1M window carries
# no price difference at all.
LONG_CONTEXT_SUFFIX = ":1m"

#: Region / geo prefixes Bedrock cross-region inference profiles use. Lives here,
#: the module with no first-party imports, so that every prefix-stripping site in
#: the package can share ONE definition — the defect this replaces was four
#: hand-rolled copies, of which three listed only ``us``/``eu``/``global``.
#:
#: Omitting a prefix fails **permissively**, which is why the copies were harmless
#: to read and not to run: an id whose prefix is unrecognised falls through
#: unchanged, so it matches no base-name set and every capability gate returns the
#: answer for "model I know nothing about". For ``us-gov.`` that means
#: ``strips_sampling_params`` says False (``temperature`` goes to a model that
#: rejects it) and ``supports_forced_tool_choice`` says True (a forced tool call
#: goes to a model that rejects it). GovCloud is where both land, because an
#: account-scoped inference-profile ARN is the only way to name a model there and
#: ``resolve_model_id_from_arn`` reduces one to a ``us-gov.`` id.
#:
#: ``au`` and ``jp`` are here because Claude Haiku 5.5 is the first model this
#: repository offers whose card advertises them: its geo inference ids are ``us.``,
#: ``eu.``, ``au.`` and ``jp.``. Their absence had the permissive failure above for
#: **every** 4.7-or-later Claude, not only that one — ``au.anthropic.claude-haiku-5-5``
#: reported ``strips_sampling_params`` False, so ``top_k`` and ``top_p`` went to a
#: model that rejects both and every request 400'd. Not reachable from the picklists,
#: which offer ``us.``/``eu.``/``global.`` only, but reachable through a custom
#: configuration or the CLI, where a user copies the id off the model card.
#:
#: ``ca`` is the Canada geo profile, introduced with ``ca.amazon.nova-lite-v1:0``.
#:
#: ``config.retired_models._REGION_PREFIX`` holds the same eight as a regex and
#: cannot import this module (``config`` is imported BY ``bedrock``), so the two are
#: asserted equal by ``tests/unit/bedrock/test_region_prefix_parity.py``.
REGION_PREFIXES = ("us", "eu", "apac", "au", "jp", "ca", "global", "us-gov")


def metering_model_id(model_id: str) -> str:
    """
    Reduce a configured model ID to the identity that should appear in a
    metering key (and therefore drive cost reporting).

    A suffix belongs in a metering key only when it names a different price. A
    service tier does: ``:flex`` and ``:priority`` are priced differently per
    token for the whole request, and they have their own
    ``config_library/pricing.yaml`` entries, so they are kept.

    ``:1m`` does not. It opts the request into the 1M-token context window, which
    Anthropic prices at the standard per-token rates on Claude 4.6 and later —
    the only models the suffix is offered on here — so there is no second rate for
    the key to select (see the long-context note in ``config_library/pricing.yaml``
    for the citation). The suffix is also not sent to Bedrock: the client removes
    it and passes the ``context-1m-2025-08-07`` beta header, so a key that carries
    it names something that was never invoked. Collapsing it keeps one price per
    model instead of two entries holding identical rates, and stops a premium rate
    card being reintroduced under a key nothing invoked — which is exactly the
    defect in issue #899, where ``:1m`` entries carried a flat 2x input / 1.5x
    output premium (the rate card of the earlier Sonnet 4 / 4.5 1M beta, which
    never applied to these models) and overstated every reported cost on them.

    Examples:
        >>> metering_model_id("us.anthropic.claude-sonnet-5:1m")
        'us.anthropic.claude-sonnet-5'

        >>> metering_model_id("us.amazon.nova-2-lite-v1:0:flex")
        'us.amazon.nova-2-lite-v1:0:flex'

    Args:
        model_id: The configured model ID, possibly with a ``:1m`` suffix

    Returns:
        The model ID to use in the metering key. Anything else (including an
        empty value or an ARN) is returned unchanged.
    """
    if model_id and model_id.endswith(LONG_CONTEXT_SUFFIX):
        return model_id[: -len(LONG_CONTEXT_SUFFIX)]
    return model_id


def resolve_model_id_from_arn(model_id: str) -> str:
    """
    Reduce a Bedrock model ARN to the model ID it names.

    Bedrock accepts either a bare model ID (``us.anthropic.claude-sonnet-4-6``)
    or an ARN. GovCloud has no bare cross-region inference-profile path, so a
    GovCloud config must name an account-scoped inference-profile ARN. Callers
    that look a model up in a catalog keyed by model ID (pricing.yaml) need the
    trailing segment.

    ARN fields are colon-delimited and the resource segment itself contains
    colons (model IDs end in ``:0``), so the split is bounded at 5 and the
    resource type is then stripped at the first ``/``.

    Anything that is not a well-formed ARN — a bare model ID, ``LambdaHook``,
    or a malformed string — is returned unchanged. Opaque resources
    (``application-inference-profile/<uuid>``, ``provisioned-model/<id>``)
    resolve to that opaque id, since the underlying foundation model cannot be
    determined without a GetInferenceProfile API call.

    Examples:
        >>> resolve_model_id_from_arn(
        ...     "arn:aws-us-gov:bedrock:us-gov-west-1:123456789012"
        ...     ":inference-profile/us-gov.anthropic.claude-sonnet-4-5-20250929-v1:0"
        ... )
        'us-gov.anthropic.claude-sonnet-4-5-20250929-v1:0'

        >>> resolve_model_id_from_arn(
        ...     "arn:aws:bedrock:us-east-1::foundation-model/anthropic.claude-sonnet-4-6"
        ... )
        'anthropic.claude-sonnet-4-6'

        >>> resolve_model_id_from_arn("us.anthropic.claude-sonnet-4-6")
        'us.anthropic.claude-sonnet-4-6'

    Args:
        model_id: A Bedrock model ID or ARN.

    Returns:
        The model ID named by the ARN, or the input unchanged when it is not a
        parseable ARN.
    """
    if not model_id or not model_id.startswith("arn:"):
        return model_id

    # arn:<partition>:<service>:<region>:<account>:<resource-type>/<resource-id>
    parts = model_id.split(":", 5)
    if len(parts) < 6:
        return model_id

    resource = parts[5]
    if "/" not in resource:
        return model_id

    return resource.split("/", 1)[1] or model_id


@lru_cache(maxsize=1)
def _load_model_limits() -> list[dict]:
    """
    Load model limits from config_library/model_config_limits.yaml on disk.

    This is the OFFLINE fallback (dev checkouts, idp-cli, notebooks). At runtime
    in a deployed stack the DynamoDB Configuration Table is authoritative — see
    _get_effective_model_limits(). Mirrors how config_library/pricing.yaml is
    resolved by merge_utils._load_valid_bedrock_models: a single source file in
    config_library/, nothing bundled into the wheel.

    Returns:
        List of model limit entries with pattern and max_output_tokens.

    Raises:
        FileNotFoundError: If model_config_limits.yaml cannot be found.
        ValueError: If the YAML file is malformed or missing required fields.
    """
    limit_paths = [
        # 1. Development / publish: repo-root config_library/ (5 parents up).
        Path(__file__).parent.parent.parent.parent.parent
        / "config_library"
        / "model_config_limits.yaml",
        # 2. Fallback: IDP_PROJECT_ROOT or current working directory.
        Path(os.environ.get("IDP_PROJECT_ROOT", "."))
        / "config_library"
        / "model_config_limits.yaml",
    ]

    limit_file = None
    for path in limit_paths:
        if path.exists():
            limit_file = path
            break

    if not limit_file:
        raise FileNotFoundError(
            "model_config_limits.yaml not found. "
            "Ensure idp-cli is run from repository root or set IDP_PROJECT_ROOT environment variable. "
            f"Searched paths: {[str(p) for p in limit_paths]}"
        )

    try:
        with open(limit_file) as f:
            config = yaml.safe_load(f)

        if not config or "model_limits" not in config:
            raise ValueError(
                f"model_config_limits.yaml is missing 'model_limits' key: {limit_file}"
            )

        model_limits = config.get("model_limits", [])
        logger.debug(
            "Loaded %d model limit patterns from model_config_limits.yaml",
            len(model_limits),
        )
        return model_limits

    except yaml.YAMLError as e:
        raise ValueError(f"Failed to parse model_config_limits.yaml: {e}") from e


# Effective-limits cache. Model limits are consulted on every Bedrock call, so
# a per-call DynamoDB read is too slow, but caching forever would require a
# cold start to pick up UI edits. A 60s TTL bounds staleness after an admin
# saves in the UI while collapsing thousands of hot-path calls to ~1 read/min
# per warm container (same TTL the configuration_resolver uses for user scopes).
# Keyed by the table and Region the limits were read from: a process serving
# several stacks (the SDK, a notebook, the MCP server) must not answer one stack's
# lookup with another stack's limits for the rest of the TTL.
_LIMITS_CACHE: dict = {"data": None, "ts": 0.0, "key": None}
_LIMITS_CACHE_TTL_SECONDS = 60


def _clear_model_limits_cache() -> None:
    """Reset both limit caches (for tests and tooling)."""
    global _LIMITS_CACHE
    _LIMITS_CACHE = {"data": None, "ts": 0.0, "key": None}
    _load_model_limits.cache_clear()


def _limits_cache_key() -> tuple:
    """The table and Region the effective limits are read from right now."""
    return (
        deployment_env.getenv("CONFIGURATION_TABLE_NAME") or "",
        deployment_env.getenv("AWS_REGION") or "",
    )


def _load_model_limits_from_dynamodb() -> Optional[list[dict]]:
    """
    Load merged model limits (Default + Custom) from the Configuration Table.

    Returns None — never raises — when the table is unavailable so callers fall
    back to the on-disk config_library/ YAML: no CONFIGURATION_TABLE_NAME env
    var (offline/idp-cli/notebooks), missing records, or any read/validation
    error. ConfigurationManager is imported lazily because config/merge_utils
    already imports this module (a top-level import would create a cycle).
    """
    if not deployment_env.getenv("CONFIGURATION_TABLE_NAME"):
        return None
    try:
        from idp_common.config.configuration_manager import (  # noqa: PLC0415
            ConfigurationManager,
        )

        merged = ConfigurationManager().get_merged_model_config_limits()
        if merged is None or not merged.model_limits:
            return None
        return [
            entry.model_dump(mode="python", exclude_none=True)
            for entry in merged.model_limits
        ]
    except Exception as e:  # fallback must be total — never break a Bedrock call
        logger.debug(
            "Model limits unavailable from DynamoDB, using config_library YAML: %s",
            e,
        )
        return None


def _get_effective_model_limits() -> list[dict]:
    """
    Return the model limits in effect: DynamoDB (merged Default/Custom) when a
    Configuration Table is reachable, else the config_library/ YAML on disk.
    Results are cached for _LIMITS_CACHE_TTL_SECONDS.
    """
    global _LIMITS_CACHE
    now = time.time()
    key = _limits_cache_key()
    # One read of the dict and one rebinding of it, never a field at a time: two
    # threads filling the cache for different stacks must not leave one stack's
    # key beside the other stack's limits.
    cache = _LIMITS_CACHE
    if (
        cache["data"] is not None
        and cache.get("key") == key
        and (now - cache["ts"]) < _LIMITS_CACHE_TTL_SECONDS
    ):
        return cache["data"]

    limits = _load_model_limits_from_dynamodb()
    if limits is None:
        limits = _load_model_limits()

    _LIMITS_CACHE = {"data": limits, "ts": now, "key": key}
    return limits


def _limit_pattern_matches(pattern: str, model_id_lower: str) -> Optional[bool]:
    """Whether a model limit entry's pattern matches, or ``None`` when it does not
    compile.

    A malformed pattern must never fail a Bedrock call. ``ModelLimitEntry``
    validates patterns at save time, but data written another way or a
    hand-edited YAML file could still hold one, and ``re`` raises more than
    ``re.error`` for some (``OverflowError`` for an oversized repetition count).
    Imported here rather than at module level because ``idp_common.config``
    imports this module.
    """
    from idp_common.config.stored_patterns import COMPILE_ERRORS

    try:
        return re.search(pattern, model_id_lower) is not None
    except COMPILE_ERRORS:
        logger.warning(
            "Skipping model limit entry with invalid regex pattern",
            extra={"pattern": pattern},
        )
        return None


def get_model_max_output_tokens(model_id: str) -> int:
    """
    Get the maximum output tokens supported by a Bedrock model.

    This function determines model-specific maximum token limits from the
    effective limits list: the DynamoDB Configuration Table (merged
    DefaultModelConfigLimits + CustomModelConfigLimits, editable in the UI) when
    available, else config_library/model_config_limits.yaml on disk. Patterns
    are matched in order (first match wins). There is no AWS API that exposes
    the per-model output limit, so these limits are the source of truth; an
    unmatched model raises ValueError (callers can fall back to
    parse_max_tokens_limit_from_error on a Bedrock over-limit
    ValidationException to self-heal a missing entry).

    Token Limits by Model Family (from model_config_limits.yaml):
        - Claude Sonnet 5 / Opus 4.6-4.8 / Sonnet 4.6: 128,000 tokens
        - Other Claude 4.x models: 64,000 tokens
        - Claude 3.x models: 8,192 tokens
        - Amazon Nova 2 Lite: 64,000 tokens
        - Other Amazon Nova models: 10,000 tokens
        - OpenAI GPT-5.x: 128,000 tokens

    Args:
        model_id: Bedrock model identifier (e.g., "us.anthropic.claude-sonnet-5")

    Returns:
        Maximum output tokens supported by the model

    Raises:
        FileNotFoundError: If model_config_limits.yaml cannot be found
        ValueError: If model_config_limits.yaml is malformed
        RuntimeError: If no pattern matches the model_id (should never happen with ".*" catch-all)

    Examples:
        >>> get_model_max_output_tokens("us.anthropic.claude-sonnet-5")
        128000
        >>> get_model_max_output_tokens("us.anthropic.claude-haiku-4-5-20251001-v1:0")
        64000
        >>> get_model_max_output_tokens("us.amazon.nova-lite-v1:0")
        10000
    """
    model_id_lower = model_id.lower()

    # DynamoDB (UI-editable) when available, else disk YAML (raises if the
    # file is also unavailable or malformed)
    model_limits = _get_effective_model_limits()

    # Match against patterns in order (first match wins)
    for limit_entry in model_limits:
        pattern = limit_entry.get("pattern", "")
        max_tokens = limit_entry.get("max_output_tokens")

        if not pattern or max_tokens is None:
            logger.warning(
                "Skipping malformed model limit entry",
                extra={"entry": limit_entry},
            )
            continue

        matched = _limit_pattern_matches(pattern, model_id_lower)
        if matched is None:
            continue

        if matched:
            logger.debug(
                "Matched model limit pattern",
                extra={
                    "model_id": model_id,
                    "pattern": pattern,
                    "max_output_tokens": max_tokens,
                },
            )
            return max_tokens

    # No pattern matched - unknown/unsupported model
    raise ValueError(
        f"Unsupported model ID: {model_id}. "
        f"No max_tokens limit defined in model_config_limits.yaml. "
        f"Supported model families: Claude 4.x, Claude 3.x, Amazon Nova. "
        f"To add this model, run scripts/discover_model_limits.py to test its actual limits."
    )


def get_model_max_input_tokens(model_id: str) -> int:
    """Get the maximum INPUT (context-window) tokens supported by a model.

    Companion to :func:`get_model_max_output_tokens`, backed by the same
    EFFECTIVE limits (DynamoDB Configuration Table when available, else
    ``config_library/model_config_limits.yaml`` on disk) via the
    ``max_input_tokens`` field. Drives
    model-aware auto-sizing of shard token/page budgets and confidence list-batch
    sizes (see ``idp_common.bedrock.sizing``). Patterns are matched in order
    (first match wins), so ``:1m`` extended-context variants — which have their
    own 1,000,000-token patterns placed before the base entries — resolve to the
    large window rather than the base 200K.

    Args:
        model_id: Bedrock model identifier (e.g. ``us.anthropic.claude-sonnet-5:1m``)

    Returns:
        Maximum input/context tokens supported by the model.

    Raises:
        ValueError: If no pattern matches, or the matched entry has no
            ``max_input_tokens`` (callers should fall back to a safe default).

    Examples:
        >>> get_model_max_input_tokens("us.anthropic.claude-sonnet-5")
        200000
        >>> get_model_max_input_tokens("us.anthropic.claude-sonnet-5:1m")
        1000000
        >>> get_model_max_input_tokens("us.amazon.nova-lite-v1:0")
        300000
    """
    model_id_lower = model_id.lower()
    # Use the EFFECTIVE limits (DynamoDB Configuration Table when available, else
    # config_library/model_config_limits.yaml on disk) — same source as
    # get_model_max_output_tokens — so a window edited in the UI's Model Limits
    # page also drives input-based auto-sizing.
    model_limits = _get_effective_model_limits()

    for limit_entry in model_limits:
        pattern = limit_entry.get("pattern", "")
        max_input = limit_entry.get("max_input_tokens")
        if not pattern:
            continue
        if _limit_pattern_matches(pattern, model_id_lower):
            if max_input is None:
                raise ValueError(
                    f"Model ID {model_id} matched pattern {pattern!r} but that "
                    "entry has no 'max_input_tokens'. Add it to "
                    "model_config_limits.yaml."
                )
            logger.debug(
                "Matched model input-window pattern",
                extra={
                    "model_id": model_id,
                    "pattern": pattern,
                    "max_input_tokens": max_input,
                },
            )
            return max_input

    raise ValueError(
        f"Unsupported model ID: {model_id}. No max_input_tokens defined in "
        "model_config_limits.yaml. Supported families: Claude, Amazon Nova, "
        "OpenAI GPT-5.x."
    )


# --- Image (vision) token estimation ----------------------------------------
# Claude sees an image as 28x28-pixel patches, so it costs
# ceil(w/28) * ceil(h/28) visual tokens — but only AFTER being downscaled to the
# model's resolution tier, which caps the cost: 4,784 tokens (2,576 px long edge)
# on the high-resolution tier, 1,568 (1,568 px long edge) on every earlier model.
# Measured for one 2550x3301 page on us.anthropic.claude-sonnet-5: 4,761 real
# input tokens, against the 11,223 the older (w*h)/750 estimate predicted. That
# 2.4x over-statement is what made an image-heavy extraction request look like a
# context-window overflow when the real failure was a per-image dimension
# rejection (#994), so the cap matters to the diagnosis, not just to accuracy.
_VISUAL_TOKEN_PATCH_PX = 28
_HIGH_RES_VISUAL_TOKEN_CAP = 4784
_STANDARD_VISUAL_TOKEN_CAP = 1568
# High resolution is "Claude 4.7 and later": Opus 4.7/4.8, Opus 5, Opus 5.5,
# Sonnet 5. Opus 5.5 is covered by the ``opus-5`` alternative below rather than an
# alternative of its own, because the pattern is a substring search and
# "claude-opus-5-5" contains "claude-opus-5" — that is the intended answer, not an
# accident: Opus 5.5 shares the Opus 4.7+ tokenizer and vision tier.
# Sonnet 4.6, Haiku 4.5 and the 3.x family are standard tier.
# Haiku 5.5 is high resolution and Haiku 4.5 is not, so the tier does not follow
# from the family name. Measured, not assumed: one 2550x3301 page costs 4,770 real
# input tokens on us.anthropic.claude-haiku-5-5 against 1,542 on
# us.anthropic.claude-haiku-4-5-20251001-v1:0, with Sonnet 5 at 4,768 for the same
# image (us-west-2, 2026-10-08). Getting this wrong understates an image-heavy
# Haiku 5.5 request by ~3x, which is the direction that reads as "plenty of
# context left" right up to the rejection.
# Sonnet 5.5 is covered by the ``sonnet-5`` alternative below for the same reason
# Opus 5.5 is covered by ``opus-5`` — substring — and that inheritance was CHECKED
# rather than relied on, because this file is the one place a 5.5 model's answer has
# differed from its 5.0 sibling four times over. Measured: one 2550x3301 page costs
# 4,772 real input tokens on us.anthropic.claude-sonnet-5-5 (us-east-1,
# 2026-10-14), against 4,768 for Sonnet 5 on the same image — the same
# high-resolution tier, so no new alternative is needed here.
# Sonnet 5.6 and Opus 5.6 are covered by the same two alternatives, also checked
# rather than relied on: the same 2550x3301 page costs 4,774 real input tokens on
# both us.anthropic.claude-sonnet-5-6 and us.anthropic.claude-opus-5-6 (us-east-1,
# 2026-12-21), against a 13-token text-only baseline - the high-resolution tier.
# Deliberately a separate statement of the model set from
# client._CLAUDE_4_7_BASE_NAMES, not a derivation of it: "rejects sampling
# parameters" and "tokenizes images on the high-resolution tier" are different
# properties that coincide today. A parity test fails if the two ever disagree, so
# a model added to one must be considered for the other rather than silently
# inheriting a default (#994). The pattern is a substring search so it matches
# region prefixes (``us.``), the ``:1m`` suffix and inference-profile ARNs alike.
_HIGH_RES_MODEL_PATTERN = re.compile(
    r"claude-(opus-4-[78]|opus-5|sonnet-5|haiku-5-5)", re.I
)
# Every other family has its own documented rule, and pricing one family's images
# by another's rule is not a safe over-statement: the uncapped (w*h)/750 figure put
# a Nova 2 Lite request of 7,750 real input tokens at 116,678, which is what the
# "request too large" explanation then quoted (#3108). The rules below are each
# provider's, checked against the usage Bedrock reported for the same images on
# 2026-12-25 (us-west-2; real figures in the comments).
#
# Amazon Nova 2: a flat 230 tokens per image, whatever its resolution - "usage is
# billed at a flat rate of 230 tokens per image", and the reported inputTokens
# reflect it (https://docs.aws.amazon.com/nova/latest/nova2-userguide/
# using-multimodal-models.html#image-token-estimation). Measured on
# us.amazon.nova-2-lite-v1:0: 232 for a 900x450 image, a 1920x1080 image and a
# 2550x3300 page alike.
_NOVA_2_IMAGE_TOKENS = 232
_NOVA_2_MODEL_PATTERN = re.compile(r"nova-2", re.I)
# Amazon Nova 1 (Lite, Pro, Premier): the image is rescaled to the closest of a
# fixed set of aspect ratios, and the guide gives approximate counts from ~800
# (900x450) to ~2,600 (1.3Kx1.3K) (https://docs.aws.amazon.com/nova/latest/
# userguide/modalities-image.html#modalities-image-tokens). The count is not a
# function of pixel area (a 2550x3300 page costs 1,611 and an 896x1344 image of
# the same aspect 1,842), so the estimate is the largest figure: 2,610, which is
# what 1300x1300 and 2000x2000 cost on us.amazon.nova-lite-v1:0 and
# us.amazon.nova-pro-v1:0; no other shape measured cost more (600x600 1,314,
# 1000x3000 1,074, 1920x1080 2,114). It is an upper bound, so it is not used as
# metering (see image_token_estimate_is_exact). Nova Premier is a Nova 1 model and
# is assumed, not measured, to tokenize images the same way. Nova Micro is
# text-only.
_NOVA_1_MAX_IMAGE_TOKENS = 2610
_NOVA_1_MODEL_PATTERN = re.compile(r"nova-(lite|pro|premier)-v1", re.I)
# OpenAI GPT-5.x and GPT-6 Astra: 32x32-pixel patches times 1.2, after a
# per-model resize for the detail level (https://developers.openai.com/api/docs/
# guides/images-vision). This solution sends no `detail`, so `auto` applies:
# for gpt-6-astra, gpt-5.6 and gpt-5.5 it is `original`, for the gpt-5.4 family
# `high`. `original` keeps up to 65,535 px a side with no patch budget on
# gpt-6-astra and gpt-5.6, and allows 6,000 px and 10,000 patches on gpt-5.5;
# `high` allows 2,048 px and 2,500 patches. Measured on us.openai.gpt-6-astra
# (inputTokens plus cacheWriteInputTokens, because Bedrock reports the implicitly
# cached part of the prompt there): 9,984 for a 2550x3300 page, 2,496 for
# 1275x1650, 1,574 for 1000x1294 and 522 for 900x450, each the formula exactly.
_OPENAI_PATCH_PX = 32
_OPENAI_PATCH_MULTIPLIER = 1.2
# (pattern, max side, patch budget or None) for `detail: auto`; first match wins,
# and an unlisted GPT model takes the last row, the largest of the rules.
_OPENAI_AUTO_DETAIL_RULES: tuple[tuple[re.Pattern[str], int, Optional[int]], ...] = (
    (re.compile(r"gpt-5\.4", re.I), 2048, 2500),
    (re.compile(r"gpt-5\.5", re.I), 6000, 10000),
    (re.compile(r"gpt-", re.I), 65535, None),
)
# The OpenAI models whose image rule is known: the provider documents each one's
# `auto` detail level, and gpt-6-astra's was checked against reported usage. Any
# other OpenAI id (``openai.o5``, a future ``openai.gpt-7``) still gets the last
# rule's figure above, but nothing says that is what it reports, so its estimate is
# not exact (see image_token_estimate_is_exact).
_OPENAI_DOCUMENTED_MODEL_PATTERN = re.compile(r"gpt-(5\.[456]|6-astra)", re.I)
# Any other model (xAI Grok, which documents no image token rule, or a model this
# file does not know) keeps the legacy (w*h)/750 figure. It is the conservative
# choice for a page-sized image: no documented rule above charges more per pixel
# (OpenAI's uncapped patches come closest, at (w*h)/853).
_LEGACY_IMAGE_PIXELS_PER_TOKEN = 750


def visual_token_cap_for_model(model_id: Optional[str]) -> int:
    """Maximum visual tokens one image can cost on the Claude ``model_id``."""
    if model_id and _HIGH_RES_MODEL_PATTERN.search(model_id):
        return _HIGH_RES_VISUAL_TOKEN_CAP
    return _STANDARD_VISUAL_TOKEN_CAP


# Amazon Nova Micro takes text only, so a request to it carries no image and its
# images cost nothing to plan for (the same request with an image is refused).
_TEXT_ONLY_MODEL_PATTERN = re.compile(r"nova-micro", re.I)


def model_accepts_images(model_id: Optional[str]) -> bool:
    """False for a model that takes text only (Amazon Nova Micro)."""
    return not _TEXT_ONLY_MODEL_PATTERN.search(model_id or "")


def image_token_rule(model_id: Optional[str]) -> str:
    """The family rule ``estimate_image_tokens`` prices ``model_id``'s images by.

    One of ``"anthropic"``, ``"nova-2"``, ``"nova-1"``, ``"openai"`` or
    ``"unknown"`` (the legacy (w*h)/750 figure).
    """
    m = (model_id or "").lower()
    if "claude" in m:
        return "anthropic"
    if _NOVA_2_MODEL_PATTERN.search(m):
        return "nova-2"
    if _NOVA_1_MODEL_PATTERN.search(m):
        return "nova-1"
    if "openai." in m or m.startswith("gpt-"):
        return "openai"
    return "unknown"


def image_token_estimate_is_exact(model_id: Optional[str]) -> bool:
    """Whether ``estimate_image_tokens`` tracks what the model reports, rather
    than bounding it from above.

    True for Claude, Nova 2, and the OpenAI models with a documented rule. The
    Claude and Nova 2 estimates matched the reported usage within 5% (Claude's
    tier cap over-states a downscaled image by up to that), and the OpenAI rule
    matched it exactly on GPT-6 Astra; the GPT-5.4, GPT-5.5 and GPT-5.6 rules are
    the provider's documented ones, applied but not checked against reported
    usage. False for Nova 1 (its largest measured figure), for an OpenAI model no
    documented rule names (it is priced by the largest rule, which is a guess
    about that model, not its rule), and for an unknown model. A caller writing
    an estimate into metering includes images only when True.
    """
    rule = image_token_rule(model_id)
    if rule == "openai":
        return bool(_OPENAI_DOCUMENTED_MODEL_PATTERN.search(model_id or ""))
    return rule in ("anthropic", "nova-2")


def _openai_image_tokens(width: int, height: int, model_id: str) -> int:
    # An OpenAI model no row names (``openai.o5``, say) takes the last row's
    # figures: the largest of the rules, so the conservative direction.
    max_side, budget = next(
        (
            (side, b)
            for pattern, side, b in _OPENAI_AUTO_DETAIL_RULES
            if pattern.search(model_id)
        ),
        _OPENAI_AUTO_DETAIL_RULES[-1][1:],
    )
    w, h = float(width), float(height)
    if max(w, h) > max_side:
        scale = max_side / max(w, h)
        w, h = math.floor(w * scale), math.floor(h * scale)
    p = _OPENAI_PATCH_PX
    if budget is not None and math.ceil(w / p) * math.ceil(h / p) > budget:
        shrink = math.sqrt(p * p * budget / (w * h))
        fit = min(
            math.floor(w * shrink / p) / (w * shrink / p),
            math.floor(h * shrink / p) / (h * shrink / p),
        )
        w, h = math.floor(w * shrink * fit), math.floor(h * shrink * fit)
    patches = math.ceil(w / p) * math.ceil(h / p)
    return math.ceil(patches * _OPENAI_PATCH_MULTIPLIER)


def estimate_image_tokens(
    width: int, height: int, model_id: Optional[str] = None
) -> int:
    """Estimate the input tokens one ``width`` x ``height`` image costs.

    Priced by the model family's documented rule (see the constants above):
    Claude's 28px patches capped at its resolution tier, Nova 2's flat per-image
    figure, Nova 1's largest documented figure, OpenAI's 32px patches after its
    `auto` resize, and the legacy (w*h)/750 for any other model.
    """
    if width <= 0 or height <= 0:
        return 1
    rule = image_token_rule(model_id)
    if rule == "nova-2":
        return _NOVA_2_IMAGE_TOKENS
    if rule == "nova-1":
        return _NOVA_1_MAX_IMAGE_TOKENS
    if rule == "openai":
        return max(1, _openai_image_tokens(width, height, str(model_id)))
    if rule == "unknown":
        return max(1, int(width * height / _LEGACY_IMAGE_PIXELS_PER_TOKEN))
    patches = math.ceil(width / _VISUAL_TOKEN_PATCH_PX) * math.ceil(
        height / _VISUAL_TOKEN_PATCH_PX
    )
    return max(1, min(patches, visual_token_cap_for_model(model_id)))


# Bedrock's ValidationException for an over-limit maxTokens request states the
# real cap in the message. There is no AWS API that exposes the per-model output
# limit, so this error text is the authoritative source we fall back to when
# model_config_limits.yaml is missing/stale for a model. Two observed formats:
#   Claude: "max_tokens: 999999 > 128000, which is the maximum allowed number of
#            output tokens for anthropic.claude-sonnet-5"
#   Nova:   "The maximum tokens you requested exceeds the model limit of 10000."
_MAX_TOKENS_LIMIT_PATTERNS = (
    re.compile(r">\s*(\d+)\s*,\s*which is the maximum", re.IGNORECASE),
    re.compile(r"model limit of\s*(\d+)", re.IGNORECASE),
)


def parse_max_tokens_limit_from_error(message: str) -> Optional[int]:
    """Extract the true max-output-tokens limit from a Bedrock ValidationException.

    Returns the limit as an int when the message matches a known over-limit
    format, otherwise None (the error is unrelated to max_tokens).
    """
    if not message:
        return None
    for pattern in _MAX_TOKENS_LIMIT_PATTERNS:
        m = pattern.search(message)
        if m:
            try:
                return int(m.group(1))
            except ValueError:
                return None
    return None


#: HTTP statuses that mean the server failed a request that can succeed when it is
#: sent again. 501 (Not Implemented) and 505 (HTTP Version Not Supported) are 5xx
#: too, but they fail the same way every time, so they are left out.
RETRYABLE_HTTP_SERVER_STATUSES = frozenset({500, 502, 503, 504})

#: HTTP 429 Too Many Requests: the request was throttled before it was served.
THROTTLED_HTTP_STATUS = 429

#: The statuses that are retried when botocore uses one as the error code because the
#: reply named no error type: the server errors above, and a throttle (#2112). A bare
#: 429 is a front end refusing the request for rate, which botocore's legacy retry
#: mode treats as throttling and its standard mode, the one used here, does not.
RETRYABLE_BARE_HTTP_STATUSES = RETRYABLE_HTTP_SERVER_STATUSES | {THROTTLED_HTTP_STATUS}

_BARE_STATUS_CODES = {str(status): status for status in RETRYABLE_BARE_HTTP_STATUSES}


def bare_http_server_status(code: object) -> Optional[int]:
    """The status when a botocore error code is a bare retryable HTTP status, else None.

    botocore uses the HTTP status itself as the error code (``"500"``, with the
    message ``"Internal Server Error"``) when a reply names no error type, as an
    empty or HTML body from a front end does. Such a code says nothing about the
    request, only that the server failed it (#2036) or, for ``"429"``, throttled it
    (#2112). The statuses are :data:`RETRYABLE_BARE_HTTP_STATUSES`.
    """
    return _BARE_STATUS_CODES.get(code) if isinstance(code, str) else None


def http_server_error_status(
    error_response: Optional[Mapping[str, Any]],
) -> Optional[int]:
    """The retryable HTTP status of a Bedrock error response, else None.

    Read from the reply's HTTP status, then from a bare-status error code, so a
    500, 502, 503 or 504 is recognised whatever code it carries, and a 429 when the
    reply named no error type (``"429"``, #2112). Use it for Bedrock replies, where
    every documented 5xx (``InternalServerException``,
    ``ServiceUnavailableException``) is transient. A 429 with a NAMED code is left to
    the name (``ThrottlingException`` is retried by name, ``ModelNotReadyException``
    is not retried by the client ladders). It is not a rule for every AWS service:
    Lambda, for one, answers several deterministic errors with a 502, which is why
    ``utils.transient_errors`` uses only :func:`bare_http_server_status`.
    """
    response = error_response or {}
    status = (response.get("ResponseMetadata") or {}).get("HTTPStatusCode")
    if isinstance(status, int) and status in RETRYABLE_HTTP_SERVER_STATUSES:
        return status
    return bare_http_server_status((response.get("Error") or {}).get("Code"))
