# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Code-level model fallbacks, translated to the Region family that calls them.

A ``us.`` inference profile is rejected as an invalid model identifier from an EU
Region, and some are from Canada. The deploy-time swap in
``src/lambda/update_configuration`` rewrites stored configuration, but a fallback
written in code is reached without it: by the SDK and CLI's local pipelines, which
never run the swap, and by deployed handlers when their configuration is empty or
cannot be read. A fallback names its US model and passes it through
:func:`regional_default`, which returns what the swap would have produced.

The rows must be what the swap produces for the same id, and every id a caller
passes must be in :data:`FALLBACK_MODEL_IDS`:
``src/lambda/update_configuration/test_eu_region.py`` asserts the first against
the swap tables for every id in that set, and
``lib/idp_common_pkg/tests/unit/test_geographic_fallbacks.py`` asserts the second
by reading every call in the tree.

Standard library plus ``idp_common.deployment_env``, which is itself standard library
only, so a Lambda carrying just the base layer can import it.
"""

from __future__ import annotations

from typing import Optional

from idp_common.deployment_env import getenv

#: Multi-document discovery's embedding model.
EMBEDDING_MODEL_ID = "us.cohere.embed-v4:0"
#: Multi-document discovery's cluster analysis, synthesis schema authoring and
#: catalog matching.
SONNET_4_6_MODEL_ID = "us.anthropic.claude-sonnet-4-6"
#: The SDK's local discovery pipeline, when the shipped defaults name no model.
NOVA_PRO_MODEL_ID = "us.amazon.nova-pro-v1:0"
#: The agents' fallback when their configured model cannot be read: the chat
#: companion's shipped model (``ChatCompanionConfig.model_id``).
AGENT_MODEL_ID = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
#: Chat with Document, when neither the chat nor the summarization section names
#: a model.
CHAT_MODEL_ID = "us.anthropic.claude-opus-4-8:1m"
#: A classification call whose model was cleared (``DEFAULT_CLASSIFICATION_MODEL``
#: in ``idp_common.config.models``, held equal to ``base-classification.yaml``).
CLASSIFICATION_MODEL_ID = "us.amazon.nova-2-lite-v1:0"
#: The SDK's local auto-split, as ``base-discovery.yaml`` ships it.
OPUS_4_6_1M_MODEL_ID = "us.anthropic.claude-opus-4-6-v1:1m"
#: Extraction's declared model (``ExtractionConfig.model``), as
#: ``base-extraction.yaml`` ships it.
SONNET_5_MODEL_ID = "us.anthropic.claude-sonnet-5"
#: Summarization's declared model (``SummarizationConfig.model``), as
#: ``base-summarization.yaml`` ships it.
SONNET_5_1M_MODEL_ID = "us.anthropic.claude-sonnet-5:1m"

#: Every US id a code fallback passes to :func:`regional_default`.
FALLBACK_MODEL_IDS = frozenset(
    {
        EMBEDDING_MODEL_ID,
        SONNET_4_6_MODEL_ID,
        NOVA_PRO_MODEL_ID,
        CHAT_MODEL_ID,
        AGENT_MODEL_ID,
        CLASSIFICATION_MODEL_ID,
        OPUS_4_6_1M_MODEL_ID,
        SONNET_5_MODEL_ID,
        SONNET_5_1M_MODEL_ID,
    }
)

#: Region-name prefix -> {US id: the id callable from that Region}. An id absent
#: from a family's row is callable there as it is, which is the swap's own claim:
#: an id absent from ``CA_UNAVAILABLE_MODELS`` is offered in a Canada stack.
REGIONAL_DEFAULT_MODELS: dict[str, dict[str, str]] = {
    "eu-": {
        EMBEDDING_MODEL_ID: "eu.cohere.embed-v4:0",
        SONNET_4_6_MODEL_ID: "eu.anthropic.claude-sonnet-4-6",
        NOVA_PRO_MODEL_ID: "eu.amazon.nova-pro-v1:0",
        CHAT_MODEL_ID: "eu.anthropic.claude-opus-4-8:1m",
        AGENT_MODEL_ID: "eu.anthropic.claude-haiku-4-5-20251001-v1:0",
        CLASSIFICATION_MODEL_ID: "eu.amazon.nova-2-lite-v1:0",
        OPUS_4_6_1M_MODEL_ID: "eu.anthropic.claude-opus-4-6-v1:1m",
        SONNET_5_MODEL_ID: "eu.anthropic.claude-sonnet-5",
        SONNET_5_1M_MODEL_ID: "eu.anthropic.claude-sonnet-5:1m",
    },
    # Cohere Embed v4 is reachable from Canada only through its global. profile.
    # Nova Pro has no profile there, global. included, so the swap moves it to
    # Nova 2 Lite. The US Sonnet 4.6, Sonnet 5, Opus 4.8, Opus 4.6, Haiku 4.5 and
    # Nova 2 Lite profiles are callable from ca-central-1, so they stay.
    "ca-": {
        EMBEDDING_MODEL_ID: "global.cohere.embed-v4:0",
        NOVA_PRO_MODEL_ID: "us.amazon.nova-2-lite-v1:0",
    },
}


def stack_region() -> str:
    """The Region a code fallback has to be callable from.

    ``AWS_REGION`` is set in every Lambda. ``AWS_DEFAULT_REGION`` is what a local
    SDK or CLI session usually carries instead. With neither set the answer is
    empty, and :func:`regional_default` then returns the US model, as it does for
    any Region the deploy-time swap leaves alone.

    Both are read through ``idp_common.deployment_env.getenv``, so a process that
    serves several stacks (the SDK binds a scope per call) gets the Region of the
    stack the current call is for rather than whichever the environment names.
    """
    return getenv("AWS_REGION") or getenv("AWS_DEFAULT_REGION") or ""


def regional_default(model_id: str, region: Optional[str] = None) -> str:
    """``model_id``, or its equivalent callable from ``region``.

    ``region`` defaults to ``AWS_REGION``. A Region outside the families above
    gets ``model_id`` unchanged, as the deploy-time swap leaves it.
    """
    return _translate(model_id, region)


def _translate(model_id: str, region: Optional[str]) -> str:
    region = region or getenv("AWS_REGION") or ""
    for prefix, row in REGIONAL_DEFAULT_MODELS.items():
        if region.startswith(prefix):
            return row.get(model_id, model_id)
    return model_id


def regional_shipped_model(model_id: str, region: Optional[str] = None) -> str:
    """A model read from the shipped system defaults, translated for ``region``.

    The same translation as :func:`regional_default`, for a value a path reads from
    the shipped defaults instead of naming in code: the SDK's local discovery sends
    ``config/system_defaults`` without the deploy-time swap ever having seen them,
    and a configuration key that is absent takes its configuration field's declared
    default (``idp_common.config.models.regional_field_default``), which is held
    equal to the same YAML. The ids either reads must be in
    :data:`FALLBACK_MODEL_IDS`, or this returns them unchanged;
    ``tests/unit/test_regional_shipped_models.py`` holds that by reading the YAML
    and every configuration field default. Kept a separate name so the scan in
    ``tests/unit/test_geographic_fallbacks.py`` can go on refusing a
    :func:`regional_default` call whose argument it cannot resolve.
    """
    return _translate(model_id, region)


#: Region-name prefix -> the geography prefixes of the cross-Region inference
#: profiles a stack in that family of Regions can call. A geography profile is
#: callable only from its own source Regions, so an ``eu.`` id answers every call
#: from ``us-east-1`` with ``ValidationException: The provided model identifier is
#: invalid``. ``global.`` profiles and unprefixed ids are not geography-scoped and
#: are never judged here.
#:
#: This is the rule the deploy-time picklist filter applies
#: (``filter_models_by_region`` in ``src/lambda/update_configuration``, which reads
#: this table), so a stack is never offered an id that configuration validation
#: refuses. ``us-`` covers GovCloud too (``us-gov-*`` starts with it), as that
#: filter has always treated it. The ``us.`` profiles are callable from
#: ``ca-central-1``; see the Canada notes in that Lambda. A Region outside these
#: families gets no verdict at all rather than a guess, because which geography
#: profiles each of those Regions can call is not recorded in this repository.
CALLABLE_GEOGRAPHIES: dict[str, tuple[str, ...]] = {
    "us-": ("us.", "us-gov."),
    "eu-": ("eu.",),
    "ca-": ("us.", "ca."),
}


def geography_prefix(model_id: str) -> str:
    """The geography prefix of a cross-Region inference profile id, or ``""``.

    ``""`` for an unprefixed id and for a ``global.`` profile, neither of which is
    scoped to a geography. The prefix list is ``config.retired_models``'s, imported
    here lazily so this module stays importable from the standard library alone for
    the fallback callers above; every caller of this function already has
    ``idp_common.config``.
    """
    from idp_common.config.retired_models import base_model_id

    if not isinstance(model_id, str) or model_id.startswith("global."):
        return ""
    base = base_model_id(model_id)
    return model_id[: len(model_id) - len(base)] if base != model_id else ""


def region_family(region: Optional[str]) -> Optional[str]:
    """The key of :data:`CALLABLE_GEOGRAPHIES` ``region`` belongs to, or ``None``."""
    for family in CALLABLE_GEOGRAPHIES:
        if region and region.startswith(family):
            return family
    return None


def callable_in_family(model_id: str, family: Optional[str]) -> bool:
    """False only when ``model_id`` is a geography profile ``family`` cannot call.

    True for an unprefixed id, a ``global.`` profile, and any id when ``family`` is
    not one of :data:`CALLABLE_GEOGRAPHIES` (no verdict).
    """
    prefix = geography_prefix(model_id)
    if not prefix or family not in CALLABLE_GEOGRAPHIES:
        return True
    return prefix in CALLABLE_GEOGRAPHIES[family]


def uncallable_geography(model_id: str, region: Optional[str]) -> Optional[str]:
    """The geography prefix of ``model_id`` when ``region`` cannot call it.

    ``None`` when the id is callable from ``region``, when it carries no geography
    prefix, and when ``region`` is empty or outside the families this module
    records. The answer is about the prefix only: whether the model itself is
    offered in that geography is a separate question this does not answer.
    """
    if callable_in_family(model_id, region_family(region)):
        return None
    return geography_prefix(model_id)
