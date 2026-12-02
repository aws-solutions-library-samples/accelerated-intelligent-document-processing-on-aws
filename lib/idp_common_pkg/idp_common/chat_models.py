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
    config_table_name: Optional[str] = None,
    region: Optional[str] = None,
) -> str:
    """:func:`check_requested_chat_model` for a turn on the document ``object_key``.

    For an entry point that has not loaded the document: its profile is read from
    the tracking row (``tracking_table`` is a table or a zero-argument callable
    returning one), and that profile's merged configuration only when the
    requested model is not one the schema offers. A document with no tracking row
    has no configured model, so only an offered model is accepted for it.
    """

    def configured() -> str:
        from idp_common.config import get_config
        from idp_common.document_scope import config_version_of_item, is_absent

        table = tracking_table() if callable(tracking_table) else tracking_table
        item = table.get_item(
            Key={"PK": f"doc#{object_key}", "SK": "none"},
            ProjectionExpression="PK, ConfigVersion, ConfigurationVersion",
        ).get("Item")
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
