# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Which Bedrock model a Chat-with-Document turn may run on.

The chat panel lets the user pick the model for a turn, and offers two kinds of
choice: the models the configuration schema lists for ``chat.model`` (the
``enum`` of ``properties.chat.properties.model``, which is stack-wide), and the
model the document's configuration profile is set to (``chat.model``, or
``summarization.model`` for a profile written before the chat section existed).
The server accepts exactly those, and refuses any other ``modelId`` with a
``ValueError`` (HTTP 400 on the REST API and the streaming route), because a
model id in a request body would otherwise decide which model reads the document
and is billed to the deployment.

An empty ``modelId`` is the "use the profile's model" request and is always
accepted. A retired model is refused even when the schema still lists it, as the
configuration save path refuses it, unless it is the profile's own model.

Every chat entry point applies the same check through
:func:`check_requested_chat_model`: the REST resolver and the streaming route
before the turn starts, so a refusal is a 400, and the processor again before it
calls Bedrock, so an invocation that reaches it another way is held to the same
rule.

When the profile's chat model is ``LambdaHook`` (:func:`chat_lambda_hook_arn`), the
processor ignores the requested model and sends the turn to the profile's hook
with :func:`invoke_chat_lambda_hook`, so a request cannot route around the hook.
A request naming ``LambdaHook`` itself is accepted only for a profile set to it;
the schema lists it, but it names no Bedrock model.
:func:`chat_enabled` reads ``chat.enabled``, with which a profile turns chat off.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Iterable, List, Mapping, Optional

from idp_common.config.retired_models import is_retired

logger = logging.getLogger(__name__)

#: The message every refusal carries. Says what is wrong and nothing about which
#: models are offered, which the caller's own configuration view already shows.
REFUSAL = "modelId is not one of the chat models this deployment offers"

#: Seconds a container reuses the schema's model list. It changes only when the
#: stack is updated.
OFFERED_CACHE_TTL_SECONDS = 60.0

_offered_cache: dict = {}


def offered_chat_models(schema: Optional[Mapping[str, Any]]) -> List[str]:
    """The ``chat.model`` enum of a configuration schema, or ``[]`` without one."""
    try:
        chat = ((schema or {}).get("properties") or {}).get("chat") or {}
        model = (chat.get("properties") or {}).get("model") or {}
        enum = model.get("enum") or []
    except AttributeError:
        return []
    return [entry for entry in enum if isinstance(entry, str)]


def load_offered_chat_models(
    table_name: Optional[str] = None, region: Optional[str] = None
) -> List[str]:
    """The stack's offered chat models, read from the Schema configuration record.

    A read failure propagates, so the request is refused rather than served on a
    list that could not be read.
    """
    key = f"{region or ''}|{table_name or ''}"
    cached = _offered_cache.get(key)
    if cached and time.monotonic() - cached[0] < OFFERED_CACHE_TTL_SECONDS:
        return list(cached[1])
    from idp_common.config.configuration_manager import ConfigurationManager
    from idp_common.config.constants import CONFIG_TYPE_SCHEMA

    record = ConfigurationManager(
        table_name=table_name, region=region
    ).get_configuration(CONFIG_TYPE_SCHEMA)
    schema = record.model_dump(mode="python") if record is not None else {}
    offered = offered_chat_models(schema)
    _offered_cache[key] = (time.monotonic(), offered)
    return list(offered)


def clear_offered_cache() -> None:
    _offered_cache.clear()


def configured_chat_model(config: Optional[Mapping[str, Any]]) -> str:
    """The model a configuration profile sets for chat, as the chat panel reads it."""
    config = config or {}
    chat = config.get("chat") or {}
    summarization = config.get("summarization") or {}
    return str(chat.get("model") or summarization.get("model") or "")


#: The ``chat.model`` value that sends a turn to the profile's LambdaHook
#: (``BedrockClient``'s ``LAMBDA_HOOK_MODEL_ID``, repeated so this module keeps
#: importing nothing at load time).
LAMBDA_HOOK_MODEL = "LambdaHook"

#: The ``context`` value a chat turn's hook invocation carries.
CHAT_HOOK_CONTEXT = "ChatWithDocument"

#: The reply to a turn on a document whose profile turns chat off.
CHAT_DISABLED_MESSAGE = (
    "Chat with Document is turned off in this document's configuration profile."
)

#: The reply to a turn whose profile sends chat to the hook but names no function.
CHAT_HOOK_ARN_MISSING_MESSAGE = (
    "Chat with Document is set to use a LambdaHook, but this document's "
    "configuration profile sets no chat.model_lambda_hook_arn."
)

_FALSE_WORDS = frozenset({"false", "0", "no", "off"})


def chat_enabled(config: Optional[Mapping[str, Any]]) -> bool:
    """Whether a configuration profile turns Chat with Document on.

    ``chat.enabled`` defaults to true, so a profile with no chat section, or one
    that leaves the key unset, has chat on. A string from a hand-written profile
    (``"false"``, ``"off"``) is read as the boolean it spells.
    """
    chat = (config or {}).get("chat") or {}
    value = chat.get("enabled", True) if isinstance(chat, Mapping) else True
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip().lower() not in _FALSE_WORDS
    return bool(value)


def chat_lambda_hook_arn(config: Optional[Mapping[str, Any]]) -> Optional[str]:
    """The hook a profile sends chat turns to, or ``None`` when it uses Bedrock.

    The hook is used when the profile's chat model (:func:`configured_chat_model`)
    is ``LambdaHook``, and the ARN is read from the section that model came from.
    For a merged profile that is always ``chat``: ``get_config`` lays the shipped
    defaults under every profile, so ``chat.model`` is always set and a profile
    whose summarization uses a hook does not send chat to it. The
    ``summarization`` branch serves only a raw configuration dict with no
    ``chat.model``, where :func:`configured_chat_model` falls back the same way. An
    empty string means the profile selects the hook and names no function, which
    the caller refuses.
    """
    config = config or {}
    if configured_chat_model(config).strip() != LAMBDA_HOOK_MODEL:
        return None
    chat = config.get("chat") or {}
    section = chat if chat.get("model") else (config.get("summarization") or {})
    return str(section.get("model_lambda_hook_arn") or "").strip()


def invoke_chat_lambda_hook(
    *,
    lambda_arn: str,
    system_prompt: str,
    user_text: str,
    temperature: Any = 0.0,
    top_p: Any = None,
    top_k: Any = None,
    max_tokens: Optional[int] = None,
    client: Any = None,
) -> str:
    """Send one chat turn to the hook and return the reply text, in one piece.

    The request goes through ``BedrockClient.invoke_model`` with ``LambdaHook`` as
    the model, so the hook receives the Converse-shaped payload every other step
    sends (``modelId``, ``messages``, ``system``, ``inferenceConfig``,
    ``context``), with ``context`` set to :data:`CHAT_HOOK_CONTEXT`, and the same
    function-name check and retry ladder apply. The hook protocol is one request
    and one reply, so the turn is not streamed.
    """
    from idp_common.bedrock.client import LAMBDA_HOOK_MODEL_ID, default_client

    bedrock = client or default_client
    response = bedrock.invoke_model(
        model_id=LAMBDA_HOOK_MODEL_ID,
        system_prompt=system_prompt,
        content=[{"text": user_text}],
        temperature=temperature,
        top_k=top_k,
        top_p=top_p,
        max_tokens=max_tokens,
        context=CHAT_HOOK_CONTEXT,
        model_lambda_hook_arn=lambda_arn,
    )
    return bedrock.extract_text_from_response(response)


def check_requested_chat_model(
    requested: Optional[str],
    *,
    offered: Callable[[], Iterable[str]],
    configured: Callable[[], str],
) -> str:
    """Return ``requested`` (stripped) if a turn may run on it, else refuse.

    ``offered`` and ``configured`` are called only as far as needed, in that
    order, so a model the schema offers costs no read of the document's profile.
    """
    model_id = (requested or "").strip()
    if not model_id:
        return ""
    if model_id == LAMBDA_HOOK_MODEL:
        # The schema lists LambdaHook, but it names no Bedrock model: it is a turn
        # on the profile's hook, which only a profile set to it names.
        if (configured() or "").strip() == LAMBDA_HOOK_MODEL:
            return model_id
        logger.warning(
            "Rejecting a document chat turn: LambdaHook was requested for a "
            "profile whose chat model is not LambdaHook."
        )
        raise ValueError(REFUSAL)
    if model_id in set(offered()) and not is_retired(model_id):
        return model_id
    if model_id == (configured() or "").strip():
        return model_id
    logger.warning(
        "Rejecting a document chat turn: the requested model is neither offered "
        "by the configuration schema nor the document's configured chat model."
    )
    raise ValueError(REFUSAL)


def check_requested_chat_model_for_document(
    requested: Optional[str],
    object_key: str,
    *,
    tracking_table: Any,
    caller_groups: Optional[Iterable[str]],
    config_table_name: Optional[str] = None,
    region: Optional[str] = None,
) -> str:
    """:func:`check_requested_chat_model` for a turn on the document ``object_key``.

    For an entry point that has not loaded the document: its profile is read from
    the tracking row (``tracking_table`` is a table or a zero-argument callable
    returning one), and that profile's merged configuration only when the
    requested model is not one the schema offers. A document with no tracking row
    has no configured model, so only an offered model is accepted for it, and so
    is a document withheld from a caller in ``caller_groups``
    (``document_scope.hides_test_run_document``): the answer for it is the answer
    for a key that tracks nothing, so the check does not say whether it exists.
    ``caller_groups`` is ``None`` only for an invocation a transport verified no
    caller for (an explicit null ``identity``), which the processor serves
    without that rule too.
    """

    def configured() -> str:
        from idp_common import testrun_documents
        from idp_common.config import get_config
        from idp_common.document_scope import (
            config_version_of_item,
            hides_test_run_document,
            is_absent,
        )

        table = tracking_table() if callable(tracking_table) else tracking_table
        names = {
            f"#m{i}": name for i, name in enumerate(testrun_documents.MARKER_ATTRIBUTES)
        }
        item = table.get_item(
            Key={"PK": f"doc#{object_key}", "SK": "none"},
            ProjectionExpression="PK, ConfigVersion, ConfigurationVersion, "
            + ", ".join(names),
            ExpressionAttributeNames=names,
        ).get("Item")
        if caller_groups is not None and hides_test_run_document(
            caller_groups, object_key, tracking_table=table, item=item
        ):
            return ""
        version = config_version_of_item(item)
        if is_absent(version):
            return ""
        config = get_config(
            table_name=config_table_name, as_model=False, version=version or None
        )
        return configured_chat_model(config)

    return check_requested_chat_model(
        requested,
        offered=lambda: load_offered_chat_models(config_table_name, region=region),
        configured=configured,
    )
