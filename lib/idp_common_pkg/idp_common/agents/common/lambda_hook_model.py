# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A Strands model provider that sends each turn to a LambdaHook (issue #2610).

``LambdaHookModel`` is Strands' ``BedrockModel`` with the Bedrock runtime
replaced by a LambdaHook. Strands builds each turn's Converse request exactly as
it does for Bedrock — every message, the system prompt, the tool specs and
``toolChoice``, and the ``toolUse`` / ``toolResult`` turns of the loop — and the
model sends it to the hook as a protocol version 2 ``converse`` request through
``BedrockClient.invoke_lambda_hook_converse``, which is the retry ladder and the
metering every other hook call takes. The reply, checked against version 2
(``protocolVersion: 2`` echoed, a ``stopReason`` present), is converted to
Strands' stream events by ``BedrockModel.convert_non_streaming_to_streaming``,
the conversion Strands applies to a non-streamed Bedrock answer, so the agent
loop sees the whole reply as one set of events.

No ``bedrock-runtime`` client is built. The provider is not streaming: a hook
returns one reply per turn.

What a hook receives differs from what Bedrock would in three ways: images and
documents are S3 references (``temp/lambdahook/`` in the staging bucket),
``cachePoint`` blocks are removed, and no guardrail is applied, since the hook
owns its model; see ``docs/lambda-hook-inference.md``.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, Optional

from botocore.exceptions import ClientError
from strands.models import BedrockModel

from idp_common import deployment_env

logger = logging.getLogger(__name__)

#: The ``model`` value that sends a call to a hook (``BedrockClient``'s).
LAMBDA_HOOK_MODEL_ID = "LambdaHook"

#: Lambda ``Invoke`` error codes the hook ladder treats as transient
#: (``BedrockClient._invoke_lambda_hook_with_retry``). With the ladder's own
#: retries off, a turn that ends on one is re-raised as Strands'
#: ``ModelThrottledException`` so the agent's ladder retries it instead.
RETRYABLE_INVOKE_ERRORS = frozenset(
    {
        "TooManyRequestsException",
        "ServiceException",
        "EC2ThrottledException",
        "ResourceConflictException",
    }
)


def default_lambda_hook_staging_bucket() -> Optional[str]:
    """``WORKING_BUCKET``, else ``DISCOVERY_BUCKET``, else None.

    Agentic extraction runs where ``WORKING_BUCKET`` is set; agentic policy
    discovery runs in the discovery functions, which carry ``DISCOVERY_BUCKET``
    instead (``idp_common.discovery.lambda_hook``).
    """
    return (
        os.environ.get("WORKING_BUCKET") or os.environ.get("DISCOVERY_BUCKET") or None
    )


class _Meta:
    def __init__(self, region_name: Optional[str]) -> None:
        self.region_name = region_name


class LambdaHookConverseClient:
    """The ``converse`` of a Bedrock runtime client, answered by a LambdaHook.

    ``BedrockModel`` calls ``self.client.converse(**request)`` when it is not
    streaming; this object stands in for that client. Each call is one turn, and
    the uploads of one conversation are reused across its turns.
    """

    def __init__(
        self,
        lambda_arn: str,
        context: str,
        bedrock_client: Any = None,
        max_retries: Optional[int] = None,
        region_name: Optional[str] = None,
        lambda_hook_staging_bucket: Optional[str] = None,
    ) -> None:
        from idp_common.bedrock.client import BedrockClient, validate_lambda_hook_arn

        self.lambda_arn = validate_lambda_hook_arn(lambda_arn)
        self.context = context
        self.max_retries = max_retries
        self.meta = _Meta(region_name or deployment_env.getenv("AWS_REGION"))
        self._bedrock = bedrock_client or BedrockClient(
            region=region_name,
            lambda_hook_staging_bucket=lambda_hook_staging_bucket
            or default_lambda_hook_staging_bucket(),
        )
        self._staged: Dict[str, Dict[str, Any]] = {}
        #: The metering of every completed turn, summed, keyed as every hook
        #: call is (``{context}/lambda_hook/{function}``).
        self.metering: Dict[str, Dict[str, Any]] = {}

    #: Immediate re-invocations of a turn that ended on an ``Unhandled`` function
    #: error. Lambda reports every uncaught exception in a hook as ``Unhandled``,
    #: a crash that may not recur and a bug that always will alike, so the error
    #: is not handed to the agent's ladder (which would make it transient to Step
    #: Functions, retrying a broken hook for hours); it is retried here, once,
    #: and then raised as the non-transient error a version 1 hook call raises.
    UNHANDLED_RETRIES = 1

    def converse(self, **request: Any) -> Dict[str, Any]:
        for attempt in range(self.UNHANDLED_RETRIES + 1):
            try:
                return self._converse_once(**request)
            except RuntimeError as e:
                if (
                    getattr(e, "function_error", None) != "Unhandled"
                    or attempt == self.UNHANDLED_RETRIES
                ):
                    raise
                logger.warning(
                    "LambdaHook turn ended on an unhandled function error; "
                    "re-invoking once: %s",
                    e,
                )
        raise RuntimeError("unreachable")  # pragma: no cover

    def _converse_once(self, **request: Any) -> Dict[str, Any]:
        # The pre-call half of the agent deadline guard (#2544), which wraps only
        # Bedrock's converse_stream: a turn is not begun inside the reserve kept
        # for returning an error. Unlike a stream, a hook's reply cannot be cut
        # off part-way, so a turn begun before the reserve runs to its end.
        from idp_common.extraction.agent_deadline import (
            AgentDeadlineExceeded,
            _remaining_seconds,
        )
        from idp_common.lambda_deadline import DEADLINE_RESERVE_SECONDS

        remaining = _remaining_seconds()
        if remaining is not None and remaining < DEADLINE_RESERVE_SECONDS:
            raise AgentDeadlineExceeded(
                "LambdaHook agent turn not started: "
                f"{max(0.0, remaining):.0f}s of this Lambda invocation remain, which "
                f"is inside the {DEADLINE_RESERVE_SECONDS:.0f}s reserve kept for "
                "returning an error. Step Functions retries the step in a new "
                "invocation."
            )
        try:
            response, metering = self._bedrock.invoke_lambda_hook_converse(
                self.lambda_arn,
                request,
                context=self.context,
                max_retries=self.max_retries,
                staged=self._staged,
            )
        except ClientError as e:
            code = (e.response.get("Error") or {}).get("Code", "")
            if code in RETRYABLE_INVOKE_ERRORS:
                raise _retryable(e) from e
            raise

        for key, units in metering.items():
            total = self.metering.setdefault(key, {})
            for unit, value in units.items():
                total[unit] = total.get(unit, 0) + value
        return response

    def converse_stream(self, **_request: Any) -> Any:
        # The model is built with streaming off; reaching this is a defect.
        raise RuntimeError("a LambdaHook model does not stream")

    def count_tokens(self, **_request: Any) -> Any:
        # Strands falls back to its estimate on any error here.
        raise ClientError(
            {
                "Error": {
                    "Code": "ValidationException",
                    "Message": "doesn't support counting tokens",
                }
            },
            "CountTokens",
        )


def _retryable(error: BaseException) -> Exception:
    """``error`` as the exception the agent ladder and Step Functions retry."""
    from strands.types.exceptions import ModelThrottledException

    return ModelThrottledException(f"LambdaHook turn failed transiently: {error}")


class LambdaHookModel(BedrockModel):
    """Strands' ``BedrockModel``, with every turn sent to a LambdaHook.

    Args:
        lambda_arn: The ``GENAIIDP-`` function each turn goes to.
        context: The ``context`` the hook receives, naming the caller
            (``Extraction``, ``ExtractionEscalation``, ``RulesDiscovery``).
        bedrock_client: The ``BedrockClient`` whose hook ladder and staging to
            use; one is built when omitted.
        max_retries: Retries of one turn on that ladder.
        region_name: Region of the Lambda client.
        lambda_hook_staging_bucket: Where images and documents are staged;
            ``default_lambda_hook_staging_bucket()`` when omitted.
        **model_config: ``BedrockModel`` configuration (``max_tokens``,
            ``temperature``, ``top_p``, ``additional_request_fields``, ...).
            ``model_id`` is always ``LambdaHook`` and ``streaming`` always off.
    """

    def __init__(
        self,
        *,
        lambda_arn: Optional[str],
        context: str = "Unspecified",
        bedrock_client: Any = None,
        max_retries: Optional[int] = None,
        region_name: Optional[str] = None,
        lambda_hook_staging_bucket: Optional[str] = None,
        **model_config: Any,
    ) -> None:
        # BedrockModel.__init__ is not called: it builds a bedrock-runtime client,
        # which a hook model never uses. Its two attributes are set here instead.
        for ignored in ("boto_session", "boto_client_config", "endpoint_url"):
            model_config.pop(ignored, None)
        model_config.pop("model_id", None)
        self.config = BedrockModel.BedrockConfig(
            # A toolResult's status is sent: the protocol carries the turns
            # unchanged, and Strands' "auto" keeps it only for a Claude model id.
            model_id=LAMBDA_HOOK_MODEL_ID,
            include_tool_result_status=True,
        )
        self.update_config(**model_config, streaming=False)
        self.client = LambdaHookConverseClient(
            lambda_arn=lambda_arn or "",
            context=context,
            bedrock_client=bedrock_client,
            max_retries=max_retries,
            region_name=region_name,
            lambda_hook_staging_bucket=lambda_hook_staging_bucket,
        )

    @property
    def lambda_arn(self) -> str:
        return self.client.lambda_arn
