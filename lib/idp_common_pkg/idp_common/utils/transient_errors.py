# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Classify a failure as transient and surface it under ONE stable error name.

Step Functions retries a Lambda task by matching the reported ``errorType`` — the
Python exception's class name — against each ``Retry.ErrorEquals`` list. The
pipeline's task states list the Bedrock *modeled* error codes (``ThrottlingException``,
``ServiceUnavailableException``, ...), which happen to match because botocore names
its dynamic exception classes after the code. The transient failures that reach a
handler as ordinary Python exceptions do NOT match: botocore's ``ReadTimeoutError``
/ ``ConnectTimeoutError``, the Strands ``EventLoopException`` wrapper around them,
``ModelThrottledException``, a reset connection. On the default extraction runtime
each of those failed the document outright with no retry, while being *killed by
the Lambda timeout* for the same cause was retried (``Sandbox.Timedout``) — so code
that failed fast was penalised (#787).

The blunt fix — retrying ``States.TaskFailed`` — would also retry deterministic
failures (a bad schema, an unparseable document) eight times at 2.5x backoff for a
document that can never succeed. This module is the narrow fix: a handler asks
:func:`is_transient_error` and, when the answer is yes, re-raises the cause as
:class:`TransientError`; the state machine lists that ONE name. Hard errors keep
their own names and are not retried.

Classification rules, in order:

1. The exception's OWN verdict comes first. A ``ClientError`` with a definite code
   is judged by that code alone — a ``ValidationException`` whose message happens
   to mention throttling is still a ``ValidationException`` — and a deterministic
   code ends the walk. Only an exception with no verdict of its own (a generic
   wrapper) is looked through.
2. Looking through follows ``__cause__`` only — the explicit ``raise ... from``
   link. ``__context__`` is NOT followed: Python sets it on ANY exception raised
   while another is being handled, so a retry loop that re-invokes from inside an
   ``except`` chains attempt 2's deterministic failure to attempt 1's throttle,
   and a deterministic error raised after a swallowed transient one would inherit
   its transience. Both were reproduced against the Bedrock client.
3. Transient vocabulary: the pipeline's Bedrock retry codes
   (``DEFAULT_RETRYABLE_ERRORS``) **and the retryable codes botocore's own standard
   retry mode recognises**, minus the entries that are deterministic at the task
   level, plus the S3 spellings (``SlowDown``, ``ServiceUnavailable``,
   ``InternalError``), the streaming error, the bare HTTP statuses botocore uses as
   the code when a reply names no error (``"500"``, ``"502"``, ``"503"``,
   ``"504"``, #2036; and the throttle ``"429"``, #2112), and the standard-library / botocore / urllib3 network and
   timeout exception TYPES. Message markers are limited to network-transport text
   that carries no error code of its own.

   The botocore half is **read from botocore** rather than transcribed, because a
   hand-kept list of throttling spellings is a list that goes stale one service at a
   time: ``Throttling``, ``ThrottledException``, ``RequestThrottled`` and
   ``RequestThrottledException`` all mean throttling and all were missing, so a
   service answering with one of them had its failure recorded as permanent *and* not
   retried (#1132). See :func:`_botocore_retry_codes`.
4. A deterministic OUTCOME inside a transient CODE overrides the code. Rule 1
   judges a node by its code because a code is more reliable than prose — but a
   few Bedrock codes cover both a transport fault and a reproducible model/protocol
   fault, and for those the message is the only thing that separates them.
   ``DETERMINISTIC_MESSAGE_MARKERS`` names those outcomes, and because it must
   beat rule 1's code lookup and rule 3's ``type(node).__name__`` lookup it is
   evaluated FIRST for each node — before every other check — and a match ends the
   walk with "not transient". This is the mirror image of
   ``TRANSIENT_MESSAGE_MARKERS`` (transient text in an exception with no code) and
   is deliberately just as narrow: only text naming a reproducible outcome
   qualifies. The one entry today is Bedrock's mid-stream ToolUse failure (#895).
5. An exception that carries its OWN retry verdict — a ``retry_later`` attribute
   holding a ``bool`` — is judged by that verdict, and the walk ends there. This is
   the decision-model client's contract: ``DecisionModelError`` and its subclasses
   say whether repeating the step can re-run paid work, and only the client knows
   whether the invocation may have started. Its ``ClientError`` cause is kept for
   the log, not for a second opinion, so a bare ``"500"`` or ``"429"`` that the
   client reported as ``retry_later=False`` stays not transient here, as it does in
   section classification (#2112). Checked after rule 4 and before everything else.
"""

from __future__ import annotations

import asyncio
import socket
import ssl
from http.client import RemoteDisconnected
from typing import Iterable

import botocore.exceptions

from idp_common.bedrock.model_utils import (
    BOTOCORE_TRANSIENT_TRANSPORT_ERRORS,
    _transport_chain,
    bare_http_server_status,
    is_certificate_verification_failure,
)
from idp_common.utils.bedrock_utils import DEFAULT_RETRYABLE_ERRORS
from idp_common.utils.metering import attach_failure_metering

try:  # urllib3 is a botocore dependency, but keep the import defensive
    from urllib3.exceptions import NewConnectionError, ProtocolError

    _URLLIB3_TYPES: tuple[type[BaseException], ...] = (
        ProtocolError,
        NewConnectionError,
    )
except Exception:  # pragma: no cover - environment without urllib3
    _URLLIB3_TYPES = ()

#: Retry vocabulary entries that are NOT transient at the task level.
#:
#: ``ValidationException`` is a malformed or oversized request (deterministic — the
#: in-call decorator retries it only for the content-filter special case, which a
#: re-run of the whole task would not change either). ``ModelErrorException`` is
#: Bedrock's generic model-side failure and is usually deterministic for an input.
#:
#: ``LimitExceededException`` is the one botocore calls a throttle that this does not
#: (#1132). On some services it is a rate limit a retry clears; on others it reports a
#: quota that is genuinely full, where eight attempts at 2.5x backoff cannot help and
#: the reasoning above applies instead. Since the two readings cannot be told apart from
#: the code, and every service this solution calls that rate-limits also answers with a
#: spelling that *is* listed, it stays out. Adding it is a per-service decision, not a
#: vocabulary gap.
_NOT_TRANSIENT_AT_TASK_LEVEL = frozenset(
    {"ValidationException", "ModelErrorException", "LimitExceededException"}
)

#: The retryable codes botocore's standard retry mode recognised when this vocabulary
#: was last audited — its throttling set plus its transient set. It is both the record
#: of what was reviewed and the fallback if the attributes it is read from move.
#: ``test_transient_errors.py`` fails when botocore's live sets differ from this, which
#: is the signal to look at the new spelling rather than inherit it unexamined.
_PINNED_BOTOCORE_RETRY_CODES: frozenset[str] = frozenset(
    {
        # Throttling, in every spelling AWS services use for it.
        "Throttling",
        "ThrottlingException",
        "ThrottledException",
        "RequestThrottled",
        "RequestThrottledException",
        "TooManyRequestsException",
        "ProvisionedThroughputExceededException",
        "TransactionInProgressException",
        "RequestLimitExceeded",
        "BandwidthLimitExceeded",
        "LimitExceededException",
        "SlowDown",
        "PriorRequestNotComplete",
        "EC2ThrottledException",
        # Transient at the transport level.
        "RequestTimeout",
        "RequestTimeoutException",
    }
)


def _botocore_retry_codes() -> frozenset[str]:
    """The retryable codes botocore itself recognises, read rather than transcribed.

    Why this is read from botocore and not listed here (#1132): the vocabulary used to
    carry ``ThrottlingException`` and nothing else meaning throttling, so the legacy
    spelling ``Throttling`` — which CloudFormation and several other services still
    answer with, measured as 345 of 345 throttles under concurrent CloudFormation reads
    — was judged deterministic. The document then failed on its first attempt for a
    condition that would have cleared on its own, and it failed in both directions at
    once: the persistence carve-out withholds a diagnosis only for a failure it judges
    transient, and the state machine retries only the name this predicate produces.

    Adding one string at a time is how five spellings came to be missing. botocore
    maintains the union of the codes AWS services actually answer with, so deriving the
    set means a new spelling arrives with a dependency bump rather than with an incident.
    The attributes are private, hence the fallback to the audited pin above; the failure
    mode of a rename is then a stale vocabulary rather than an import error at Lambda
    cold start.
    """
    try:
        from botocore.retries.standard import (
            ThrottledRetryableChecker,
            TransientRetryableChecker,
        )

        codes = frozenset(ThrottledRetryableChecker._THROTTLED_ERROR_CODES) | frozenset(
            TransientRetryableChecker._TRANSIENT_ERROR_CODES
        )
        if codes:
            return codes
    except Exception:  # pragma: no cover - botocore moved or renamed the checkers
        pass
    return _PINNED_BOTOCORE_RETRY_CODES


#: Error codes / exception class names treated as transient (case-insensitive).
TRANSIENT_ERROR_NAMES: frozenset[str] = frozenset(
    {
        n.lower()
        for n in DEFAULT_RETRYABLE_ERRORS | _botocore_retry_codes()
        if n not in _NOT_TRANSIENT_AT_TASK_LEVEL
    }
    | {
        "modeltimeoutexception",  # Bedrock: model did not answer in time
        "modelnotreadyexception",  # Bedrock: model warming up
        "modelstreamerrorexception",  # Bedrock: ConverseStream broke mid-stream
        "provisionedthroughputexceededexception",  # DynamoDB throttle
        "slowdown",  # S3 throttling
        "serviceunavailable",  # S3 / generic spelling without the suffix
        "internalerror",  # S3 spelling
        "endpointconnectionerror",
        "connectionclosederror",
        "connectionresetterror",
        "connectionrefusederror",
        "brokenpipeerror",
        "remotedisconnected",
        "incompletereaderror",
        "responsestreamingerror",
        "proxyconnectionerror",
        "newconnectionerror",
        "protocolerror",
        "timeouterror",
    }
)

#: Message substrings that mark a transient TRANSPORT failure — text urllib3 /
#: botocore put in exceptions that carry no error code of their own. Deliberately
#: NOT throttling phrases: those arrive inside a ``ClientError`` that has a code,
#: and as bare text they appear in deterministic wrappers too.
TRANSIENT_MESSAGE_MARKERS: tuple[str, ...] = (
    "read timed out",
    "read timeout on endpoint url",  # botocore ReadTimeoutError's own text
    "awshttpsconnectionpool",
    "connection reset",
    "connection aborted",
    "connection broken",
    "remote end closed connection",
)

#: Bedrock's text for "the model emitted a malformed tool-use block mid-stream",
#: lower-cased for substring matching. The full wire message is
#: ``An error occurred (modelStreamErrorException) when calling the ConverseStream
#: operation: Model produced invalid sequence as part of ToolUse. Please refer to
#: the model tool use troubleshooting guide.``
MODEL_TOOL_USE_SEQUENCE_MARKER = "invalid sequence as part of tooluse"

#: Message substrings that mark a DETERMINISTIC outcome even though the error CODE
#: carrying them is in ``TRANSIENT_ERROR_NAMES``. This cuts the OPPOSITE way to
#: ``TRANSIENT_MESSAGE_MARKERS`` above, so it is evaluated FIRST in
#: :func:`_verdict` — ahead of the ``ClientError`` code lookup, the
#: ``type(node).__name__`` lookup and the transient markers — and a match ends the
#: chain walk with "not transient".
#:
#: Why this exception to rule 1 exists (#895): ``modelStreamErrorException`` as a
#: CLASS is legitimately transient — ``ConverseStream`` really does break mid-stream
#: for transport reasons — so it stays in ``TRANSIENT_ERROR_NAMES``. But the "Model
#: produced invalid sequence as part of ToolUse" OUTCOME reproduces on retry with
#: the same request: the model emits a tool-use block the protocol rejects, and it
#: emits the same block on attempt 8. One Nova Lite benchmark grid logged 247 of
#: these, each retried by Step Functions for every shard of every document (the
#: in-call retry ladder never retried it — ``modelStreamErrorException`` is not in
#: ``DEFAULT_RETRYABLE_ERRORS``), which turned "this model cannot run the agentic
#: path" into documents sitting in the shard map for 45 minutes instead of a fast,
#: readable failure.
#:
#: Keep this tuple NARROW and outcome-specific. Text that merely sounds
#: deterministic ("invalid request", "unsupported") also appears inside genuinely
#: transient wrappers; only a phrase naming a reproducible model/protocol outcome
#: belongs here, and each entry needs its own justification.
DETERMINISTIC_MESSAGE_MARKERS: tuple[str, ...] = (MODEL_TOOL_USE_SEQUENCE_MARKER,)

#: Exception TYPES that are transient wherever they appear in the followed chain.
#:
#: botocore's half is ``model_utils.BOTOCORE_TRANSIENT_TRANSPORT_ERRORS``, the two
#: base classes botocore's own ``standard`` retry mode treats as transient and the
#: same tuple every Bedrock retry ladder catches. This used to list some of their
#: subclasses, so a failure in the rest — ``SSLError`` for a TLS session that broke,
#: a bare ``ConnectionError``, and the ``HTTPClientError`` botocore raises for any
#: urllib3 failure it has no class for — outlasted a ladder and was then judged
#: permanent here too, with no task-level retry (#2386). Not everything under the
#: two bases is transient — a certificate that failed verification, a refused TLS
#: negotiation, a missing CA bundle, a request botocore could not build — so
#: ``_verdict`` applies :func:`_is_deterministic_transport_failure` before this
#: tuple. ``IncompleteReadError`` is not under either base, so it stays listed.
TRANSIENT_EXCEPTION_TYPES: tuple[type[BaseException], ...] = (
    *BOTOCORE_TRANSIENT_TRANSPORT_ERRORS,
    botocore.exceptions.IncompleteReadError,
    ConnectionError,  # Reset / Aborted / Refused / BrokenPipe
    RemoteDisconnected,
    socket.timeout,
    TimeoutError,
    asyncio.TimeoutError,
) + _URLLIB3_TYPES

_MAX_CHAIN = 16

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


def _is_deterministic_transport_failure(node: BaseException) -> bool:
    """Whether a botocore transport failure fails the same way on every attempt.

    botocore's two transient bases (``BOTOCORE_TRANSIENT_TRANSPORT_ERRORS``) are what
    its own retries treat as transient, and most of what arrives under them is. Some
    is not, and is judged by what botocore wrapped (#2386 follow-up):

    * a certificate that failed verification (``is_certificate_verification_failure``,
      the rule the Bedrock ladders apply);
    * a TLS negotiation the peer refused (:data:`_DETERMINISTIC_TLS_REASONS`);
    * a CA bundle path that names no file;
    * an ``HTTPClientError`` wrapping a ``ValueError`` or ``TypeError``: botocore's
      ``httpsession.send`` re-raises *any* exception from building or sending the
      request as ``HTTPClientError``, including an invalid header value or a
      malformed proxy URL. A network failure is an ``OSError``, never one of these.
    """
    if is_certificate_verification_failure(node):
        return True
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


#: The attribute through which an exception states its own retry verdict (rule 5).
#: ``idp_common.decision_model.DecisionModelError`` defines it.
RETRY_VERDICT_ATTRIBUTE = "retry_later"


class TransientError(Exception):
    """A failure the handler judged transient; re-raised so Step Functions retries it.

    The class NAME is the contract: it is what ``workflow.asl.json`` lists in
    ``Retry.ErrorEquals`` for the extraction and assessment tasks. Do not rename.
    """

    def __init__(self, cause: BaseException, where: str = ""):
        self.original_type = type(cause).__name__
        prefix = f"{where}: " if where else ""
        super().__init__(f"{prefix}{self.original_type}: {cause}")


def _chain(exc: BaseException) -> Iterable[BaseException]:
    """``exc`` and its explicit ``raise ... from`` ancestors — never ``__context__``."""
    seen: set[int] = set()
    node: BaseException | None = exc
    while node is not None and id(node) not in seen and len(seen) < _MAX_CHAIN:
        seen.add(id(node))
        yield node
        node = node.__cause__


def _client_error_code(exc: BaseException) -> str | None:
    if isinstance(exc, botocore.exceptions.ClientError):
        code = (exc.response or {}).get("Error", {}).get("Code")
        return str(code) if code else None
    return None


def _verdict(node: BaseException) -> bool | None:
    """True/False when ``node`` decides on its own; None when it must be looked through."""
    text = str(node).lower()
    # Rule 4 FIRST: a deterministic outcome overrides an otherwise-transient code,
    # exception type or class name. Anything below this line would say "transient"
    # for a modelStreamErrorException carrying the ToolUse text (#895).
    if any(marker in text for marker in DETERMINISTIC_MESSAGE_MARKERS):
        return False
    # Rule 5: an exception that states its own retry verdict is the authority for
    # its chain (the decision-model client's ``retry_later``; #2112). Read as an
    # attribute so this module does not import the decision-model package.
    own_verdict = getattr(node, RETRY_VERDICT_ATTRIBUTE, None)
    if isinstance(own_verdict, bool):
        return own_verdict
    if isinstance(node, TransientError):
        return True
    # A botocore transport failure that fails the same way on every attempt — a
    # certificate that failed verification, a refused TLS negotiation, a missing CA
    # bundle, a request botocore could not build — arrives under a transient base.
    # It is a deterministic verdict that ends the walk (#2386).
    if isinstance(
        node, BOTOCORE_TRANSIENT_TRANSPORT_ERRORS
    ) and _is_deterministic_transport_failure(node):
        return False
    if isinstance(node, TRANSIENT_EXCEPTION_TYPES):
        return True
    code = _client_error_code(node)
    if code is not None:
        # A definite service code is the verdict for this node AND its chain: a
        # ValidationException raised after a swallowed throttle is still hard.
        # A bare HTTP 500/502/503/504 in place of a code is botocore saying the
        # reply named no error, only that the server failed (#2036); a bare 429,
        # that a front end throttled the request (#2112). The status
        # of a NAMED code is not consulted: Lambda answers several deterministic
        # errors with a 502, and rule 1 lets the name decide.
        return (
            code.lower() in TRANSIENT_ERROR_NAMES
            or bare_http_server_status(code) is not None
        )
    if type(node).__name__.lower() in TRANSIENT_ERROR_NAMES:
        return True
    if any(marker in text for marker in TRANSIENT_MESSAGE_MARKERS):
        return True
    return None


def is_model_tool_use_sequence_error(exc: BaseException) -> bool:
    """True when ``exc`` — or something it was explicitly raised ``from`` — is
    Bedrock's "Model produced invalid sequence as part of ToolUse" outcome (#895).

    Callers use this to translate the bare stream error into a message that names
    the model and the remedy; :func:`is_transient_error` independently reports it
    as NOT transient, so the failure is not retried either way.
    """
    return any(
        MODEL_TOOL_USE_SEQUENCE_MARKER in str(node).lower() for node in _chain(exc)
    )


def is_transient_error(exc: BaseException) -> bool:
    """True if ``exc`` — or an exception it was explicitly raised ``from`` — is a
    transient failure.

    Transient means: a retry of the same task with the same inputs can succeed
    (throttling, service unavailable, network/read timeout, dropped connection,
    model not ready). Deterministic failures (validation, schema, parse, missing
    data) are NOT transient, whatever wrapper they arrive in, and a node with a
    definite deterministic verdict ends the walk.
    """
    for node in _chain(exc):
        verdict = _verdict(node)
        if verdict is not None:
            return verdict
    return False


def raise_if_transient(exc: BaseException, where: str = "") -> None:
    """Re-raise ``exc`` as :class:`TransientError` when it is transient; else return.

    Typical handler use::

        except Exception as e:
            raise_if_transient(e, where="extraction")
            raise
    """
    if isinstance(exc, TransientError):
        return  # already surfaced under the name; the caller's bare `raise` keeps it
    if is_transient_error(exc):
        raise TransientError(exc, where) from exc


def reraise_if_transient(
    exc: BaseException, where: str = "", metering: dict | None = None
) -> None:
    """Surface ``exc`` as :class:`TransientError` — for an ``except`` that does NOT
    end in a bare ``raise``.

    ``metering`` is the usage of the model calls the failed attempt completed
    before ``exc``. When given, it is attached to the raised ``TransientError``
    (``utils.attach_failure_metering``), replacing whatever was attached before, so
    the handler can record that spend before Step Functions retries the step
    (#2122). It must already include ``utils.failure_metering(exc)`` if ``exc``
    carried any, because it replaces rather than adds.

    :func:`raise_if_transient` returns silently when ``exc`` already IS a
    ``TransientError``, because it is written for the pattern ::

        except Exception as e:
            raise_if_transient(e, where="...")
            raise               # keeps the name in the already-surfaced case

    An ``except`` that instead RETURNS — a fallback result, a document marked
    failed, an empty consolidation — has no such ``raise``, so with
    :func:`raise_if_transient` alone an exception that was already classified
    further in gets swallowed there and the inner classification is undone. That is
    not hypothetical: rule validation composes exactly that way, a transient
    re-raised for one rule travelling up through ``asyncio.gather`` into a
    document-level ``except`` that returns a FAILED document (#1101).

    So: use this wherever the ``except`` swallows, and :func:`raise_if_transient`
    where a bare ``raise`` follows. Neither ever wraps a ``TransientError`` in
    another one, so a chain of nested handlers reports one name and one cause.
    """
    try:
        if isinstance(exc, TransientError):
            raise exc
        raise_if_transient(exc, where)
    except TransientError as transient:
        if metering:
            attach_failure_metering(transient, metering)
        raise
