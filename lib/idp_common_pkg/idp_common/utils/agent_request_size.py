# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Hold every request a Strands agent sends under Bedrock's request size (#2601).

Bedrock refuses a request whose total size is too large with "Input is too long
for requested model", the wording it also uses for a context-window overflow, and
whatever the request's token count (#2567). ``BedrockClient.invoke_model`` holds
the images of every request it sends under
``idp_common.image.BEDROCK_REQUEST_MAX_IMAGE_ENCODED_BYTES``, but a Strands agent
does not send through that client. The agent loop re-sends every image already in
the conversation on every turn, and each tool call that returns an image adds
another copy, so a long conversation's request grows past the budget however its
images were sized when they were loaded. Bedrock refuses it and Strands reports it
as ``ContextWindowOverflowException``, which reads as a context-window overflow.

Two agents attach images today and both install this guard: agentic extraction
(``idp_common.extraction.agentic_idp``, whose ``view_image`` tool adds a copy of a
page) and multi-document discovery (``idp_common.discovery.discovery_agent``, whose
``get_document_image`` tool adds a copy of a document image on every call,
re-views included). The module lives in ``idp_common.utils`` because it is not
specific to either agent, and not under ``agents.common`` because that package
imports Strands while this module needs nothing beyond ``idp_common.image``. The
old path ``idp_common.extraction.agent_request_size`` re-exports it.

:func:`install_agent_request_size_guard` wraps the ``converse_stream`` and
``converse`` methods of the Bedrock client a Strands agent's model holds, so EVERY
model call the agent makes is measured just before it is sent: the first turn, the
turns after each tool call, the structured-output call, and a conversation
manager's summarization call, which uses the same model. A request within budget
is sent exactly as Strands built it, without being copied. Over budget, a copy of
its message list goes down the same bounded re-encode ladder ``BedrockClient``
uses (``idp_common.image.fit_request_image_payload``: lower JPEG quality at full
size, then smaller, a fixed number of rungs), and the copy is sent. The many-image
dimension cap ``BedrockClient`` applies first is applied here too, for the same
reason: a conversation that started under 20 image blocks passes it after enough
image-returning tool calls.

**Why re-encode the outgoing copy rather than drop older image copies.** Removing
an image from a ``toolResult`` the model has already seen changes the conversation
without telling the model, and an agent that finds an image gone can view it again,
which is a loop with no bound but the model's own judgement. Re-encoding keeps
every image the model was shown, bounds the work at the ladder's fixed rungs, and
never touches ``agent.messages``: each request is fitted from the bytes the
conversation holds, so the losses of one turn's re-encode do not compound into the
next.

**Why not size for more images up front.** Sizing the load-time pool for, say,
twice the attached pages would re-encode every page of every long agentic section
at lower quality, including the sections whose conversations never grow, and no
accuracy comparison exists for that. Fitting at the call degrades only the
requests that are actually over.

A request the last rung still cannot bring under budget is refused before it is
sent, with :class:`~idp_common.utils.bedrock_utils.RequestImagePayloadTooLarge`
raised from inside the model call. That error is deterministic and matched by
type: ``is_image_request_rejection`` claims it, so no retry ladder spends its
backoff on it, and ``is_input_token_overflow`` does not. Each caller finds it on
the cause chain with ``find_request_image_payload_too_large`` (Strands wraps a
model-call failure after a tool call in ``EventLoopException``) and reports it with
its own remedy: extraction raises ``ExtractionInputTooLarge`` naming the byte
budget, and discovery records the cluster as failed with a message naming
``max_sample_size``.

Once a conversation is over budget, every image in it is re-encoded, the first
message's attachments included, and each move down the ladder changes bytes in front
of the prompt's cache point, which is expected to cost a prompt-cache miss on that
call. Within one rung the re-encode is deterministic.

What this does not do: the budget counts image and document bytes only, so a
request whose TEXT takes it over Bedrock's limit is still refused by Bedrock (the
budget leaves about 20% of the one measured limit for text). An image re-encoded at
the call is logged, not recorded in a section's ``metadata.image_downscale``,
because the request carries image bytes, not page ids.
"""

from __future__ import annotations

import copy
import logging
from typing import Any

logger = logging.getLogger(__name__)


def fit_agent_request_messages(messages: Any) -> Any:
    """The message list to send for one agent model call.

    ``messages`` itself when its images are within both limits; otherwise a copy
    whose images were changed to fit, in the order ``BedrockClient`` applies them:
    the many-image dimension cap first (past 20 image blocks Bedrock caps every
    image at 2,000 px per side, #994, and each ``view_image`` call adds a block),
    then the total request size (#2567). ``messages`` is never modified: Strands
    builds the request's blocks from ``agent.messages``, and a block it shares
    with the conversation must keep the bytes the conversation holds.

    Raises ``RequestImagePayloadTooLarge`` when the bounded ladder cannot bring
    the images under the size budget. Any other failure of either fit is logged
    and the request is sent as it is, because a guard that exists to stop a
    request failing must not become a new way for one to fail.
    """
    from idp_common.utils.bedrock_utils import RequestImagePayloadTooLarge

    try:
        from idp_common import image
    except ImportError:  # Pillow absent: nothing can have attached an image
        return messages
    try:
        counted = image.count_request_image_blocks(messages)
        if (
            image.max_dimension_for_image_count(counted)
            < image.BEDROCK_IMAGE_MAX_DIMENSION
        ):
            # deepcopy treats bytes as atomic: only the dict/list spine is copied.
            candidate = copy.deepcopy(messages)
            if image.fit_images_in_request(candidate):
                messages = candidate
    except Exception as e:  # noqa: BLE001 - best-effort guard
        logger.warning(
            "Skipped the many-image dimension fit for an agent model call (%s); "
            "sending the request's images at their size.",
            e,
        )
    try:
        budget = image.BEDROCK_REQUEST_MAX_IMAGE_ENCODED_BYTES
        if image.request_image_encoded_bytes(messages) <= budget:
            return messages
        candidate = copy.deepcopy(messages)
        fitted = image.fit_request_image_payload(candidate, max_encoded_bytes=budget)
        return candidate if fitted else messages
    except RequestImagePayloadTooLarge:
        raise
    except Exception as e:  # noqa: BLE001 - best-effort guard
        logger.warning(
            "Skipped the request image-size fit for an agent model call (%s); "
            "sending the request unchanged.",
            e,
        )
        return messages


class _AgentRequestSizeGuard:
    """A Converse method whose request images are held under the request budget."""

    def __init__(self, method: Any):
        self._method = method

    def __call__(self, **request: Any) -> Any:
        messages = request.get("messages")
        fitted = fit_agent_request_messages(messages)
        if fitted is not messages:
            request = {**request, "messages": fitted}
        return self._method(**request)


#: The client methods Strands' ``BedrockModel`` sends a request through:
#: ``converse_stream`` when streaming (its default), ``converse`` otherwise.
_GUARDED_METHODS = ("converse_stream", "converse")


def install_agent_request_size_guard(agent: Any) -> bool:
    """Hold every request ``agent``'s model sends under the request image budget.

    Wraps ``converse_stream`` and ``converse`` on ``agent.model.client`` in place.
    Install it AFTER ``agent_deadline.install_agent_deadline_guard``, so it is the
    outer wrapper: the fit, which can take seconds on a large request, then runs
    before the deadline guard's check, which stays the last thing before the
    request is sent. Returns False, changing nothing, when the agent's model
    exposes neither method (a model that is not Strands' ``BedrockModel``).
    """
    client = getattr(getattr(agent, "model", None), "client", None)
    installed = False
    for name in _GUARDED_METHODS:
        method = getattr(client, name, None)
        if not callable(method):
            continue
        installed = True
        if not isinstance(method, _AgentRequestSizeGuard):
            setattr(client, name, _AgentRequestSizeGuard(method))
    return installed
