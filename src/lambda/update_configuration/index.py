# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import copy
import json
import logging
import os
from datetime import datetime
from typing import Any, Dict, Optional, Union

import boto3
import yaml
from botocore.exceptions import ClientError
from pydantic import TypeAdapter, ValidationError

from idp_common.cfn import custom_resource
from idp_common.config.configuration_manager import (
    ConfigurationManager,  # type: ignore[import-untyped]
)
from idp_common.config.flags import blueprint_mode_value, flag_is_true
from idp_common.config.merge_utils import merge_config_with_defaults
from idp_common.config.migrations import migrate_config

# One definition of "strip the cross-region profile prefix", shared with the
# retired-model registry rather than re-spelled here. That module's prefix list is
# itself held to agree with bedrock.model_utils.REGION_PREFIXES by
# tests/unit/bedrock/test_region_prefix_parity.py, so a new geo prefix reaches
# this handler too.
from idp_common.config.retired_models import base_model_id as _base_model_id
from idp_common.regional_models import callable_in_family
from idp_common.utils.log_sanitizer import sanitize_event_for_logging

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))
logging.getLogger("idp_common.bedrock.client").setLevel(
    os.environ.get("BEDROCK_LOG_LEVEL", os.environ.get("LOG_LEVEL", "INFO"))
)

s3_client = boto3.client("s3")

# Remove slugify function - no longer needed


#: Stop the profile sweep with this much of the invocation left, so the custom
#: resource still sends its response well inside the function's timeout.
SWEEP_RESERVED_MS = 10_000


def resolve_user_profiles_against_default(manager: Any, context: Any) -> int:
    """
    Resolve every user profile with revision history against `default`, once.

    A deployment can add settings to `default` that older profiles do not have.
    Reading such a profile fills them in from `default`, but documents run the
    profile's published revision, which a read never changes. This records the
    resolution as a revision made by `system` (`record_resolution_against_default`),
    which new documents then run (#1782). It is the only place that does: this
    function's role can write revisions, which a reader's in general cannot.

    Skips `default`, stack-managed profiles (this deployment re-saves them; one
    whose test set is turned off with its `EnableTestSet*` stack parameter is not
    re-saved, and stays as it was last deployed, read-only) and
    profiles with no revision history (their documents run the head, and a read
    resolves it already). A profile the resolution does not change is only read,
    so a profile that has converged costs a read on later deployments. Best
    effort throughout: a failure is logged and never fails the deployment, and
    the sweep stops with `SWEEP_RESERVED_MS` of the invocation left; the profiles
    it did not reach are checked again by the next deployment. Returns how many
    profiles were checked.
    """
    try:
        versions = manager.list_config_versions()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Could not list configuration profiles to resolve: {e}")
        return 0
    eligible = [
        v
        for v in versions
        if v.get("versionName")
        and v.get("versionName") != "default"
        and not v.get("managed")
        and v.get("publishedRevision")
    ]
    read = recorded = 0
    for index_in_list, version in enumerate(eligible):
        name = version["versionName"]
        remaining = getattr(context, "get_remaining_time_in_millis", None)
        left_ms = remaining() if callable(remaining) else None
        if isinstance(left_ms, (int, float)) and left_ms < SWEEP_RESERVED_MS:
            logger.warning(
                f"Stopping the profile sweep to leave time for the response; "
                f"{len(eligible) - index_in_list} profile(s) are checked on the "
                f"next deployment"
            )
            break
        try:
            if manager.record_resolution_against_default(name) is not None:
                recorded += 1
            read += 1
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Could not resolve profile '{name}' against default: {e}")
    logger.info(
        f"Checked {read} user profile(s) against default; recorded {recorded} "
        f"revision(s)"
    )
    return read


def fetch_content_from_s3(s3_uri: str) -> Union[Dict[str, Any], str]:
    """
    Fetches content from S3 URI and parses as JSON or YAML if possible
    """
    try:
        # Parse S3 URI
        if not s3_uri.startswith("s3://"):
            raise ValueError(f"Invalid S3 URI: {s3_uri}")

        # Remove s3:// prefix and split bucket and key
        s3_path = s3_uri[5:]
        bucket, key = s3_path.split("/", 1)

        logger.info(f"Fetching content from S3: bucket={bucket}, key={key}")

        # Fetch object from S3
        response = s3_client.get_object(Bucket=bucket, Key=key)
        content = response["Body"].read().decode("utf-8")

        # Try to parse as JSON first, then YAML, return as string if both fail
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            try:
                return yaml.safe_load(content)
            except yaml.YAMLError:
                logger.warning(
                    f"Content from {s3_uri} is not valid JSON or YAML, returning as string"
                )
                return content

    except ClientError as e:
        logger.error(f"Error fetching content from S3 {s3_uri}: {str(e)}")
        raise
    except Exception as e:
        logger.error(f"Error processing S3 URI {s3_uri}: {str(e)}")
        raise


def resolve_content(content: Union[str, Dict[str, Any]]) -> Union[Dict[str, Any], str]:
    """
    Resolves content - if it's a string starting with s3://, fetch from S3
    Otherwise return as-is
    """
    if isinstance(content, str) and content.startswith("s3://"):
        return fetch_content_from_s3(content)
    return content


# Model mapping between regions
MODEL_MAPPINGS = {
    "us.amazon.nova-lite-v1:0": "eu.amazon.nova-lite-v1:0",
    "us.amazon.nova-pro-v1:0": "eu.amazon.nova-pro-v1:0",
    # Nova Premier reached end of life on 2026-09-14 and is no longer selectable
    # in any US enum, so nothing NEW can produce this key. It is kept as a
    # source key on purpose: a config stored before the removal may still name
    # it, and this mapping is what rewrites such a config onto a working model
    # when the stack is deployed in an EU region. Dropping the row would leave
    # that stack pointing at a dead model.
    "us.amazon.nova-premier-v1:0": "eu.anthropic.claude-sonnet-4-6",
    "us.amazon.nova-2-lite-v1:0": "eu.amazon.nova-2-lite-v1:0",
    # The multi-document discovery embedding default. `us.cohere.embed-v4:0` is
    # rejected as an invalid model identifier from an EU Region, so without this
    # row an EU stack kept a default its embed step could not call. A twin row:
    # the EU geo profile of the same model, 1024 dimensions like the US one.
    "us.cohere.embed-v4:0": "eu.cohere.embed-v4:0",
    # Retired source -> LIVE target. Claude 3 Haiku reached end of life in both
    # regions, so mapping it onto its EU twin rewrote a stored config from one dead
    # model to another. Claude Haiku 4.5 is the current Haiku-class model.
    "us.anthropic.claude-3-haiku-20240307-v1:0": "eu.anthropic.claude-haiku-4-5-20251001-v1:0",
    "us.anthropic.claude-haiku-4-5-20251001-v1:0": "eu.anthropic.claude-haiku-4-5-20251001-v1:0",
    # Haiku 5.5 maps to its own EU geo profile, so this row is safe in BOTH
    # directions — get_model_mapping walks this dict backwards for a US target, and
    # the reverse of this row returns the US Haiku 5.5 profile rather than moving a
    # user onto a different model (the hazard documented at the bottom of this dict).
    # There is no ":1m" pair to add: 1M is this model's default window.
    "us.anthropic.claude-haiku-5-5": "eu.anthropic.claude-haiku-5-5",
    # Retired source -> LIVE target, as above: both 3.5 and 3.7 Sonnet are
    # end-of-life, so the EU twin was no better than the US original. Sonnet 4.6
    # rather than Sonnet 4.5, which moved to LEGACY on 2026-10-08: a rescue row
    # exists to land a stranded configuration on a model with a future, and a
    # LEGACY model takes no further Service Quota increases.
    "us.anthropic.claude-3-5-sonnet-20241022-v2:0": "eu.anthropic.claude-sonnet-4-6",
    "us.anthropic.claude-3-7-sonnet-20250219-v1:0": "eu.anthropic.claude-sonnet-4-6",
    # Sonnet 4 reached end of life on 2026-10-14 in both regions, so its EU twin
    # is no better than the US original — same shape as the 3.5/3.7 rows above.
    "us.anthropic.claude-sonnet-4-20250514-v1:0": "eu.anthropic.claude-sonnet-4-6",
    # Same model in both regions, and still invocable while LEGACY, so this row
    # is correct in both directions and stays.
    "us.anthropic.claude-sonnet-4-5-20250929-v1:0": "eu.anthropic.claude-sonnet-4-5-20250929-v1:0",
    "us.anthropic.claude-sonnet-4-6": "eu.anthropic.claude-sonnet-4-6",
    "us.anthropic.claude-sonnet-4-6:1m": "eu.anthropic.claude-sonnet-4-6:1m",
    # Sonnet 5 has an EU geo profile and is in the EU enums, but had no row here,
    # so an EU deployment whose stored config named it kept a `us.` id that is
    # not callable there — and it is the default extraction model in
    # system_defaults/base-extraction.yaml.
    "us.anthropic.claude-sonnet-5": "eu.anthropic.claude-sonnet-5",
    "us.anthropic.claude-sonnet-5:1m": "eu.anthropic.claude-sonnet-5:1m",
    # Sonnet 5.5 maps to its own EU geo profile, so this row is safe in BOTH
    # directions — get_model_mapping walks this dict backwards for a US target, and
    # the reverse of this row returns the US Sonnet 5.5 profile rather than moving a
    # user onto a different model (the hazard documented at the bottom of this dict).
    # There is no ":1m" pair to add: 1M is this model's default window and
    # "us.anthropic.claude-sonnet-5-5:1m" is not an id Bedrock accepts.
    "us.anthropic.claude-sonnet-5-5": "eu.anthropic.claude-sonnet-5-5",
    # Opus 4 is end-of-life and Opus 4.1 is LEGACY; neither has an EU profile, so
    # both are rescue rows. Opus 4.5 is the Opus-class EU model, which keeps a
    # stranded Opus configuration on an Opus rather than silently demoting it to
    # a Sonnet.
    "us.anthropic.claude-opus-4-20250514-v1:0": "eu.anthropic.claude-opus-4-5-20251101-v1:0",
    "us.anthropic.claude-opus-4-1-20250805-v1:0": "eu.anthropic.claude-opus-4-5-20251101-v1:0",
    # Opus 4.5 DOES have an EU twin. It was mapped onto a Sonnet, which quietly
    # changed model class for every EU deployment that chose it.
    "us.anthropic.claude-opus-4-5-20251101-v1:0": "eu.anthropic.claude-opus-4-5-20251101-v1:0",
    "us.anthropic.claude-opus-4-6-v1": "eu.anthropic.claude-opus-4-6-v1",
    "us.anthropic.claude-opus-4-6-v1:1m": "eu.anthropic.claude-opus-4-6-v1:1m",
    "us.anthropic.claude-opus-4-7": "eu.anthropic.claude-opus-4-7",
    "us.anthropic.claude-opus-4-7:1m": "eu.anthropic.claude-opus-4-7:1m",
    "us.anthropic.claude-opus-4-8": "eu.anthropic.claude-opus-4-8",
    "us.anthropic.claude-opus-4-8:1m": "eu.anthropic.claude-opus-4-8:1m",
    "us.anthropic.claude-opus-5": "eu.anthropic.claude-opus-5",
    "us.anthropic.claude-opus-5:1m": "eu.anthropic.claude-opus-5:1m",
    "us.anthropic.claude-opus-5-5": "eu.anthropic.claude-opus-5-5",
    "us.anthropic.claude-opus-5-5:1m": "eu.anthropic.claude-opus-5-5:1m",
    # Third-party models with no EU profile at all, so these are rescue rows onto
    # the Active Sonnet rather than a mapping to an equivalent.
    "us.meta.llama4-maverick-17b-instruct-v1:0": "eu.anthropic.claude-sonnet-4-6",
    "us.meta.llama4-scout-17b-instruct-v1:0": "eu.anthropic.claude-sonnet-4-6",
    # NOT MAPPED, deliberately: OpenAI GPT-6 Astra and xAI Grok.
    #
    # Both have no eu. profile but a global. one that IS callable from the EU, so
    # "us.openai.gpt-6-astra": "global.openai.gpt-6-astra" looks like the obvious
    # row to add. It would fix a narrow case — an EU stack whose STORED config
    # names the us. ID keeps an ID that is not callable there, because
    # filter_models_by_region only hides it from the picklists while swap_model_ids
    # is what rewrites a stored value. get_model_mapping() does walk this dict
    # backwards for target_region_type == "us", but swap_model_ids only calls it for
    # a stored value that starts with "eu.", so such a row would never be applied
    # to a US stack. The reason not to add it is data residency: it would silently
    # move an EU stack's stored us. choice onto a global. profile, which routes
    # requests to any commercial Region, where every other row here lands on an
    # eu. profile.
    #
    # Claude Sonnet 5.6 and Claude Opus 5.6 are not mapped either. Neither has an
    # eu. profile (`eu.anthropic.claude-sonnet-5-6` and
    # `eu.anthropic.claude-opus-5-6` are rejected as invalid identifiers from
    # eu-central-1, and list-inference-profiles in eu-central-1, eu-west-1,
    # eu-west-2, eu-west-3 and eu-north-1 returns only their global. profiles,
    # 2026-12-21), so an EU stack is offered the global. ids and not the us. ones.
    # The reason for having no row is data residency, not the reverse walk:
    # swap_model_ids reverses only values that start with "eu.", so a
    # us.->global. row would never be applied to a US stack. What such a row WOULD
    # do is silently move an EU stack's stored us. id onto a global. profile, which
    # routes requests to any commercial Region. Every other EU row lands on an
    # eu. profile, and leaving the stored id for the user to change keeps that
    # choice with them. Configuration validation reports a us. id as not callable
    # when a configuration naming it is submitted to an EU stack.
}

# Canada (ca-*) swaps for the shipped defaults that are not callable from
# ca-central-1. A SEPARATE table on purpose: get_model_mapping(..., "us") walks
# MODEL_MAPPINGS backwards over its twin rows, so a Canada row placed there would
# rewrite a US deployment's stored id as well. This table is a one-way lookup and
# is never reversed. The consequence: a stored ca. id stays as it is when the
# configuration is redeployed into a US or EU region, and a stored eu. id in a
# Canada stack is not rewritten. The picklists hide both, but a stored value stays
# until someone edits it.
CA_MODEL_MAPPINGS = {
    # Twin: the Canada geo profile of the same model, processed in Canada.
    "us.amazon.nova-lite-v1:0": "ca.amazon.nova-lite-v1:0",
    # Rescue: Nova Pro has no inference profile in ca-central-1. Nova 2 Lite is the
    # catalog's current Nova default for OCR, classification and evaluation, and
    # is multimodal and cheaper.
    "us.amazon.nova-pro-v1:0": "us.amazon.nova-2-lite-v1:0",
    # Cohere Embed v4 is reachable from Canada only through its global. profile.
    "us.cohere.embed-v4:0": "global.cohere.embed-v4:0",
}

# Shipped ids with no inference profile and no in-region hosting in ca-central-1
# (verified 2026-10-11 with `aws bedrock list-inference-profiles --region
# ca-central-1 --type-equals SYSTEM_DEFINED` and `list-foundation-models`, and
# re-checked 2026-10-14 for Claude Sonnet 5.5 — see below). The
# CA_MODEL_MAPPINGS sources are swapped away from; the rest are simply not
# offered. us.xai.grok-4.6 has a profile in ca-central-1, so it is not listed.
# The GPT-5.x bedrock-mantle ids are handled by _is_us_only below.
#
# ⚠️ A model ABSENT from this set is offered in a Canada deployment, because
# filter_models_by_region keeps every `us.`-prefixed id unless it is _is_us_only or
# listed here. So an absence is a positive claim about live Bedrock availability and
# needs the two commands above run, not an assumption — an id that is unavailable
# there and unlisted here reaches a user as an inference-time failure from a
# picklist entry.
#
# Claude Sonnet 5.5 is deliberately absent, and it is the claim most recently
# checked: on 2026-10-14 `list-inference-profiles --region ca-central-1
# --type-equals SYSTEM_DEFINED` returned both `us.anthropic.claude-sonnet-5-5` and
# `global.anthropic.claude-sonnet-5-5` as ACTIVE, and `list-foundation-models
# --region ca-central-1` returned `anthropic.claude-sonnet-5-5` ACTIVE as well — so
# it is reachable from Canada all three ways and needs no entry and no
# CA_MODEL_MAPPINGS swap. This paragraph exists because the verification date above
# predates the model, which makes the set's silence about it unreadable otherwise.
#
# Claude Sonnet 5.6 and Claude Opus 5.6 are absent for the same reason, checked on
# 2026-12-21: `list-inference-profiles --region ca-central-1 --type-equals
# SYSTEM_DEFINED` returned `us.` and `global.` profiles for both as ACTIVE, and
# GetInferenceProfile on the us. profiles names ca-central-1 among the destination
# Regions. Neither has a `ca.` profile, so there is no Canada twin to swap to. A live
# Converse call to us.anthropic.claude-sonnet-5-6 from ca-central-1 succeeded; the
# same call to Opus 5.6 was refused in the test account. That account's Bedrock
# data-retention mode was `inherit` in ca-central-1 and `provider_data_share` in the
# US Regions where the same Opus 5.6 call succeeded, and the Opus 5.6 model card
# requires a data-retention mode to be set, so the refusal is read as that
# requirement rather than as unavailability - an inference, not a measured cause.
# See docs/canada-region-model-support.md.
CA_UNAVAILABLE_MODELS = {
    "us.amazon.nova-lite-v1:0",
    "us.amazon.nova-pro-v1:0",
    "us.cohere.embed-v4:0",
    "global.amazon.nova-pro-v1:0",
    "us.meta.llama4-maverick-17b-instruct-v1:0",
    "us.meta.llama4-scout-17b-instruct-v1:0",
    "qwen.qwen3-vl-235b-a22b",
    "google.gemma-3-27b-it",
    "nvidia.nemotron-nano-12b-v2",
}


def get_current_region() -> str:
    """Get the current AWS region"""
    region = boto3.Session().region_name
    if region is None:
        # Fallback to environment variable or default
        region = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
    return region


def is_eu_region(region: str) -> bool:
    """Check if the region is an EU region"""
    return region.startswith("eu-")


def is_us_region(region: str) -> bool:
    """Check if the region is a US region"""
    return region.startswith("us-")


def is_ca_region(region: str) -> bool:
    """Check if the region is a Canada region"""
    return region.startswith("ca-")


def get_model_mapping(model_id: str, target_region_type: str) -> str:
    """Get the equivalent model for the target region type.

    The EU direction is a plain lookup. The US direction walks the table
    backwards, and must consider only the rows that name the SAME foundation
    model on both sides. The Canada direction is a plain lookup in the separate
    ``CA_MODEL_MAPPINGS``, which is never walked backwards.

    ``MODEL_MAPPINGS`` holds two kinds of row. A *twin* row maps a model onto its
    own profile in the other region, and reversing it is correct. A *rescue* row
    maps a retired or EU-unavailable model onto a different, live EU model so a
    stored configuration that names the dead one still runs; reversing such a row
    is never right, because it moves a working configuration onto an unrelated
    model. A plain walk in insertion order could not tell them apart and returned
    whichever row came first, which was a rescue row in two cases:
    ``eu.anthropic.claude-haiku-4-5-20251001-v1:0`` resolved to end-of-life Claude
    3 Haiku and ``eu.anthropic.claude-sonnet-4-5-20250929-v1:0`` to end-of-life
    Nova Premier. So a redeploy from an EU region to a US one moved the stack onto
    a model Bedrock no longer serves.

    With no twin row, the id is returned unchanged — the same answer the old walk
    gave for a model absent from the table entirely, and better than a guess.
    """
    if target_region_type == "eu":
        return MODEL_MAPPINGS.get(model_id, model_id)
    elif target_region_type == "us":
        for us_model, eu_model in MODEL_MAPPINGS.items():
            if model_id == eu_model and _base_model_id(us_model) == _base_model_id(
                eu_model
            ):
                return us_model
        return model_id
    elif target_region_type == "ca":
        return CA_MODEL_MAPPINGS.get(model_id, model_id)
    return model_id


def filter_models_by_region(data: Any, region_type: str) -> Any:
    """Filter out models that don't match the region type.

    Special model values like 'LambdaHook' are always preserved regardless of region.

    Which geography prefixes each region type keeps is
    ``idp_common.regional_models.CALLABLE_GEOGRAPHIES``, the same table
    configuration validation refuses an uncallable model id by, so a stack is never
    offered an id its own validation would refuse.
    """
    # Region-agnostic special model values that should always be included
    REGION_AGNOSTIC_MODELS = {"LambdaHook"}

    # Models that carry no region prefix but are only available in US (and
    # us-gov) regions via the bedrock-mantle endpoint. They must NOT be offered
    # in EU-region deployments where they are not callable. See openai_responses.py.
    #
    # NOTE: openai.gpt-6-astra deliberately does NOT belong here, despite the
    # shared "openai." prefix. Astra is only ever offered in the CRIS-prefixed
    # forms, and the us./global. rules below already do the right thing: the
    # `us.` profile is dropped for EU deployments while `global.` is kept, which
    # matches the model card (global CRIS covers every EU region) and was
    # verified live against global.openai.gpt-6-astra in eu-west-1. Listing it
    # here would wrongly hide the model from EU stacks entirely.
    US_ONLY_MODELS = {
        "openai.gpt-5.4",
        "openai.gpt-5.5",
        "openai.gpt-5.6-sol",
        "openai.gpt-5.6-terra",
        "openai.gpt-5.6-luna",
    }

    def _is_us_only(item: str) -> bool:
        return item in US_ONLY_MODELS or item.startswith("openai.gpt-5")

    if isinstance(data, dict):
        filtered_data = {}
        for key, value in data.items():
            if isinstance(value, list) and any(
                isinstance(item, str)
                and ("us." in item or "eu." in item or "ca." in item)
                for item in value
            ):
                # This is a model list - filter it. `ca.` is in the test so a list
                # whose only geo ids are Canada ones is still recognised: without
                # it such a list skips filtering entirely and a US or EU stack is
                # offered a `ca.` id it cannot call. Every shipped picklist also
                # carries `us.` ids, so this changes no current output.
                filtered_list = []
                for item in value:
                    if isinstance(item, str):
                        # Always include region-agnostic special values (e.g., LambdaHook)
                        if item in REGION_AGNOSTIC_MODELS:
                            filtered_list.append(item)
                        # Include models that match the region type or are region-agnostic
                        elif region_type == "us":
                            # Include US models and non-region-specific models, exclude other geo prefixes.
                            # GovCloud (us-gov-*) stacks resolve to this region type, so us-gov. ids stay.
                            if callable_in_family(item, "us-"):
                                filtered_list.append(item)
                        elif region_type == "eu":
                            # Exclude US-only models (e.g., openai.gpt-5.*) that have no EU availability
                            if _is_us_only(item):
                                continue
                            # Include EU models and non-region-specific models, exclude other geo prefixes
                            if callable_in_family(item, "eu-"):
                                filtered_list.append(item)
                        elif region_type == "ca":
                            # Exclude US-only models and ids with no profile in ca-central-1
                            if _is_us_only(item) or item in CA_UNAVAILABLE_MODELS:
                                continue
                            # Include US, Canada and non-region-specific models, exclude other geo prefixes
                            if callable_in_family(item, "ca-"):
                                filtered_list.append(item)
                        else:
                            # For other regions, include all models
                            filtered_list.append(item)
                    else:
                        filtered_list.append(item)
                filtered_data[key] = filtered_list
            else:
                filtered_data[key] = filter_models_by_region(value, region_type)
        return filtered_data
    elif isinstance(data, list):
        return [filter_models_by_region(item, region_type) for item in data]
    return data


def swap_model_ids(data: Any, region_type: str) -> Any:
    """Swap model IDs to match the region type.

    Special model values like 'LambdaHook' are never swapped.
    """
    if isinstance(data, dict):
        swapped_data = {}
        for key, value in data.items():
            if isinstance(value, str) and value == "LambdaHook":
                # Never swap special model values
                swapped_data[key] = value
            elif isinstance(value, str) and ("us." in value or "eu." in value):
                # This is a model ID - check if it needs swapping.
                #
                # `ca.` is deliberately NOT in this test, unlike the picklist
                # filter above. Every arm below rewrites a stored id INTO the
                # deploying region's geo, and none of them starts from a `ca.` id:
                # CA_MODEL_MAPPINGS is one-way, so get_model_mapping(ca_id, "us")
                # and (ca_id, "eu") both return the id unchanged by design — see
                # that table's comment. A `ca.` arm here would be unreachable
                # code, and widening the test alone would only walk `ca.` values
                # that then match no arm.
                if region_type == "us" and value.startswith("eu."):
                    new_model = get_model_mapping(value, "us")
                    if new_model != value:
                        logger.info(f"Swapped EU model {value} to US model {new_model}")
                    swapped_data[key] = new_model
                elif region_type == "eu" and value.startswith("us."):
                    new_model = get_model_mapping(value, "eu")
                    if new_model != value:
                        logger.info(f"Swapped US model {value} to EU model {new_model}")
                    swapped_data[key] = new_model
                elif region_type == "ca" and value.startswith("us."):
                    new_model = get_model_mapping(value, "ca")
                    if new_model != value:
                        logger.info(f"Swapped US model {value} to CA model {new_model}")
                    swapped_data[key] = new_model
                else:
                    swapped_data[key] = value
            else:
                swapped_data[key] = swap_model_ids(value, region_type)
        return swapped_data
    elif isinstance(data, list):
        return [swap_model_ids(item, region_type) for item in data]
    return data


def detect_pattern_from_config(config: Dict[str, Any]) -> str:
    """
    Auto-detect the IDP pattern from config content.

    Args:
        config: Configuration dictionary

    Returns:
        Pattern name (pattern-1 or pattern-2)
    """
    # Blueprint mode is `use_aws_blueprints` (formerly `use_bda`), which is the
    # flag the pipeline itself branches on.
    # This used to sniff `classification.classificationMethod == "bda"` — a THIRD
    # value that key never legitimately held (its enum was
    # multimodalPageLevel/textbasedHolistic) and that nothing in the product
    # wrote. It was removed in config format 0.8 and is migrated away on read,
    # so a sniff for it now matches nothing.
    #
    # ⚠️ Read through `flag_is_true`, not plain truthiness: a YAML, DynamoDB or
    # UI round-trip can deliver this flag as the string "false", which is truthy,
    # and the wrong answer here merges a pipeline configuration onto the BDA
    # defaults.
    if flag_is_true(blueprint_mode_value(config)):
        return "pattern-1"
    # Default to pattern-2 (most common - Textract + Bedrock LLM)
    return "pattern-2"


def apply_custom_model_arns(config: Dict[str, Any], properties: Dict[str, Any]) -> None:
    """Write the stack's custom/fine-tuned model ARNs into a merged config.

    ``CustomClassificationModelARN`` replaces the model of the call that assigns
    the class under the active strategy — ``combined.llm`` for the combined
    strategy, ``split_then_classify.section_classification.llm`` for
    split-then-classify. The splitting call keeps its own model: it only finds
    boundaries, which is not what a classification model was trained to do. ``CustomExtractionModelARN`` replaces
    ``extraction.model``. An empty or absent ARN changes nothing.
    """
    from idp_common.config.models import class_assigning_llm_path

    classification_arn = str(properties.get("CustomClassificationModelARN") or "")
    if classification_arn.strip() and isinstance(config.get("classification"), dict):
        classification = config["classification"]
        path = class_assigning_llm_path(classification)
        node = classification
        for key in path:
            if not isinstance(node.get(key), dict):
                node[key] = {}
            node = node[key]
        node["model"] = classification_arn
        logger.info(
            "Updated classification.%s.model to: %s", ".".join(path), classification_arn
        )

    extraction_arn = str(properties.get("CustomExtractionModelARN") or "")
    if extraction_arn.strip() and isinstance(config.get("extraction"), dict):
        config["extraction"]["model"] = extraction_arn
        logger.info("Updated extraction model to: %s", extraction_arn)


def merge_custom_with_defaults(
    custom_config: Dict[str, Any],
    pattern: str = None,
) -> Dict[str, Any]:
    """
    Merge a minimal custom config with system defaults.

    This allows users to provide only the fields they want to customize,
    with all other fields populated from system defaults.

    Args:
        custom_config: User's custom configuration (may be partial)
        pattern: Pattern to use for defaults. If None, auto-detected.

    Returns:
        Complete configuration with defaults applied
    """
    # Auto-detect pattern if not provided
    if pattern is None:
        pattern = detect_pattern_from_config(custom_config)
        logger.info(f"Auto-detected pattern: {pattern}")

    try:
        # Merge with system defaults
        merged = merge_config_with_defaults(
            custom_config, pattern=pattern, validate=False
        )

        # Log merge summary
        user_keys = set(custom_config.keys())
        merged_keys = set(merged.keys())
        logger.info(
            f"Merged custom config: user provided {len(user_keys)} sections, merged has {len(merged_keys)} sections"
        )
        logger.info(f"User-provided sections: {user_keys}")

        return merged

    except FileNotFoundError as e:
        # System defaults not available in Lambda - return config unmerged
        logger.warning(f"System defaults not available, using config as-is: {e}")
        return _migrated_or_original(custom_config)
    except Exception as e:
        # Any other error - log and return original config, unmerged
        logger.warning(f"Error merging with defaults, using config as-is: {e}")
        return _migrated_or_original(custom_config)


def _migrated_or_original(config: Dict[str, Any]) -> Dict[str, Any]:
    """``config`` in the current format, for the paths that skip the merge.

    The merge migrates a legacy config; returning the raw one instead leaves flat
    ``classification`` keys in place, and ``apply_custom_model_arns`` then writes
    the custom model into a nested block beside them — a flat/nested hybrid in
    which the flat model wins on the next read and the ARN is lost.
    """
    try:
        return migrate_config(copy.deepcopy(config))
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Could not migrate the unmerged config, using it as-is: {e}")
        return config


#: The custom resource property that names the stack's review queue table. It is
#: empty on a headless stack, which has no review queues.
REVIEW_TABLE_PROPERTY = "HITLTableName"


def _hitl_enabled(config: Any) -> Any:
    """``hitl.enabled`` of a configuration dict or model, as it is held there.

    None when the configuration, its ``hitl`` block or the key is absent.
    """
    hitl = (
        config.get("hitl")
        if isinstance(config, dict)
        else getattr(config, "hitl", None)
    )
    if isinstance(hitl, dict):
        return hitl.get("enabled")
    return getattr(hitl, "enabled", None)


def _review_routing_of(stored_config: Any) -> Optional[bool]:
    """The Review Routing switch of a stored profile; None unless it is a bool."""
    value = _hitl_enabled(stored_config)
    return value if isinstance(value, bool) else None


def supplied_review_routing(raw: Any) -> Optional[bool]:
    """The Review Routing switch (``hitl.enabled``) a supplied configuration sets.

    ``raw`` is the configuration before it is merged with the system defaults, so
    a value here is one its author wrote. None when the configuration does not set
    the switch. A file written for an earlier format sets it under another key
    (``assessment.hitl_enabled``), so the value is read after the same migration
    the merge applies.
    """
    if not isinstance(raw, dict):
        return None
    value = _hitl_enabled(_migrated_or_original(raw))
    return None if value is None else flag_is_true(value)


def stored_review_routing(manager: Any, version: str) -> Optional[bool]:
    """The Review Routing switch of the stored profile ``version``.

    None when the profile does not exist, cannot be read, or holds no bool there.
    """
    try:
        return _review_routing_of(manager.get_configuration("Config", version))
    except Exception as e:  # noqa: BLE001
        logger.warning(
            f"Could not read Review Routing of the stored profile '{version}': {e}"
        )
        return None


def seed_review_routing(
    config: Dict[str, Any],
    *,
    supplied: Optional[bool],
    stored: Optional[bool],
    stored_default: Optional[bool],
    first_deployment: bool,
    review_table: bool,
    profile: Optional[str] = None,
) -> Optional[bool]:
    """Set the Review Routing switch of a profile this deployment is about to save.

    The model default and the system default of ``hitl.enabled`` are off, and a
    deployment must not change the switch of a stack that already runs. The first
    of these that applies decides:

    1. The supplied configuration sets the switch (``supplied``): it is left.
    2. The profile is stored already (``stored``): its value is written, so an
       update carries what the profile has.
    3. This is the stack's first deployment and it has a review table: on.
    4. The stored ``default`` profile has a value (``stored_default``): it is
       written, so a profile this deployment creates starts as ``default`` is.
    5. Otherwise it is left, which is the system default (off).

    Writes into ``config`` and returns what was written; None when it was left.
    With ``profile``, logs the resulting value and what decided it.
    """
    if supplied is not None:
        value, decided_by = None, "set by the supplied configuration"
    elif stored is not None:
        value, decided_by = stored, "carried from the stored profile"
    elif first_deployment and review_table:
        value, decided_by = True, "new stack with a review table"
    elif stored_default is not None:
        value, decided_by = stored_default, "taken from the stored default profile"
    else:
        value, decided_by = None, "left at the system default"

    if value is not None and isinstance(config, dict):
        hitl = config.get("hitl")
        if not isinstance(hitl, dict):
            hitl = config["hitl"] = {}
        hitl["enabled"] = value
    else:
        value = None

    if profile is not None:
        logger.info(
            f"Review Routing for profile {profile}: {_hitl_enabled(config)} "
            f"({decided_by})"
        )
    return value


def save_configuration_bypass_manager(
    config_type: str, config_data: Any, version: str = None, description: str = None
) -> None:
    """
    Save configuration directly to DynamoDB bypassing ConfigurationManager.
    Used when ConfigurationManager is unreliable (e.g., after migration from legacy format).
    """
    import boto3

    from idp_common.config.models import (
        IDPConfig,
        ModelConfigLimitsConfig,
        PricingConfig,
        SchemaConfig,
    )

    # Get table name from environment
    table_name = os.environ.get("CONFIGURATION_TABLE_NAME")
    if not table_name:
        logger.error("CONFIGURATION_TABLE_NAME environment variable not set")
        return

    dynamodb = boto3.resource("dynamodb")
    table = dynamodb.Table(table_name)

    # Get existing record to preserve created date and active status
    existing_item = None
    try:
        key = {"Configuration": f"{config_type}#{version}" if version else config_type}
        response = table.get_item(Key=key)
        existing_item = response.get("Item")
        # Decompress if stored in compressed format
        if existing_item:
            existing_item = ConfigurationManager._decompress_item(existing_item)
    except Exception as e:
        logger.warning(f"Could not retrieve existing record: {e}")

    # Convert dict to appropriate config type if needed (same logic as ConfigurationManager)
    if isinstance(config_data, dict):
        if config_type == "Schema":
            config_data = SchemaConfig(**config_data)
        elif config_type in ("DefaultPricing", "CustomPricing"):
            config_data = PricingConfig(**config_data)
        elif config_type in ("DefaultModelConfigLimits", "CustomModelConfigLimits"):
            config_data = ModelConfigLimitsConfig(**config_data)
        else:
            config_data = IDPConfig(**config_data)

    # Get config as dict and stringify values (same as ConfigurationRecord.to_dynamodb_item)
    from idp_common.config.models import ConfigurationRecord

    config_dict = config_data.model_dump(mode="python")
    config_dict.pop("config_type", None)  # Remove discriminator
    # Rollback-safety: omit default-valued None/0 scalars that older-release
    # config models reject on read (mirrors ConfigurationRecord.to_dynamodb_item).
    config_dict = ConfigurationRecord._omit_rollback_hostile_defaults(
        config_data, config_dict
    )
    stringified = _stringify_values(config_dict)

    # `managed` is stored as the head's `Managed` attribute, never in the body,
    # exactly as `ConfigurationRecord.to_dynamodb_item` stores it: the profile
    # listing reads only the attribute, so a body key alone listed a managed
    # profile as a user profile. And, as in `save_configuration`, a body that
    # does not say `managed: true` keeps a profile stored as managed — by the
    # attribute, or by the body key this writer used to leave (#1613). "Stored as
    # managed" is coerced the way `IDPConfig.managed` coerces it on the validated
    # read, so this writer and `save_configuration` agree on a string value too.
    managed = stringified.pop("managed", None)
    stored = (
        existing_item.get("Managed", existing_item.get("managed"))
        if existing_item is not None
        else None
    )
    try:
        stored_managed = stored is not None and TypeAdapter(bool).validate_python(
            stored
        )
    except ValidationError:
        stored_managed = False

    # Create DynamoDB item with flattened config
    item = {
        "Configuration": f"{config_type}#{version}" if version else config_type,
        **stringified,
    }
    if managed is not None:
        item["Managed"] = managed is True or stored_managed

    # Preserve existing created date and active status
    if config_type == "Config":
        if existing_item:
            if "CreatedAt" in existing_item:
                item["CreatedAt"] = existing_item["CreatedAt"]
            if "IsActive" in existing_item:
                item["IsActive"] = existing_item["IsActive"]
            if "Description" in existing_item and not description:
                item["Description"] = existing_item["Description"]
        # Set description if provided
        if description:
            item["Description"] = description
        # Always update the timestamp
        from datetime import datetime

        item["UpdatedAt"] = datetime.utcnow().isoformat() + "Z"

    # Compress config data to match ConfigurationManager storage format
    compressed_item = ConfigurationManager._compress_item(item)
    table.put_item(Item=compressed_item)
    logger.info(
        f"Saved {config_type}{f'#{version}' if version else ''} configuration bypassing ConfigurationManager"
    )


def _stringify_values(obj: Any) -> Any:
    """
    Recursively convert values to strings for DynamoDB storage.
    Same logic as ConfigurationRecord._stringify_values
    """
    if obj is None:
        return None
    elif isinstance(obj, bool):
        return obj
    elif isinstance(obj, dict):
        return {k: _stringify_values(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [_stringify_values(item) for item in obj]
    else:
        return str(obj)


def detect_and_migrate_legacy_format() -> bool:
    """
    Detect if legacy format exists by checking for 'Default' key and migrate to versioned format.

    Returns:
        bool: True if migration was performed, False if no migration needed
    """
    import boto3
    from botocore.exceptions import ClientError

    # Get table name from environment
    table_name = os.environ.get("CONFIGURATION_TABLE_NAME")
    if not table_name:
        logger.error("CONFIGURATION_TABLE_NAME environment variable not set")
        return False

    dynamodb = boto3.resource("dynamodb")
    table = dynamodb.Table(table_name)

    try:
        # Check for 'Default' key as indicator of legacy format
        response = table.get_item(Key={"Configuration": "Default"})

        if "Item" not in response:
            logger.info("No 'Default' key found, no legacy migration needed")
            return False

        logger.info("Legacy 'Default' configuration detected, starting migration")

        # Check if Custom also exists
        custom_response = table.get_item(Key={"Configuration": "Custom"})
        has_custom = "Item" in custom_response

        current_time = datetime.utcnow().isoformat() + "Z"

        # Migrate Default
        default_item = response["Item"]
        new_default_item = dict(default_item)
        new_default_item["Configuration"] = "Config#default"
        new_default_item["IsActive"] = not has_custom  # Active only if no Custom exists
        new_default_item["Description"] = "Migrated from Default"
        new_default_item["CreatedAt"] = current_time
        new_default_item["UpdatedAt"] = current_time

        table.put_item(Item=new_default_item)
        logger.info(f"Migrated Default -> Config#default (IsActive: {not has_custom})")

        # Delete old Default record
        table.delete_item(Key={"Configuration": "Default"})
        logger.info("Deleted legacy Default record")

        # Migrate Custom if it exists
        if has_custom:
            custom_item = custom_response["Item"]
            new_custom_item = dict(custom_item)
            new_custom_item["Configuration"] = "Config#custom"
            new_custom_item["IsActive"] = True  # Custom is active if it exists
            new_custom_item["Description"] = "Migrated from Custom"
            new_custom_item["CreatedAt"] = current_time
            new_custom_item["UpdatedAt"] = current_time

            table.put_item(Item=new_custom_item)
            logger.info("Migrated Custom -> Config#custom (IsActive: True)")

            # Delete old Custom record
            table.delete_item(Key={"Configuration": "Custom"})
            logger.info("Deleted legacy Custom record")

        logger.info("Legacy format migration completed successfully")
        return True

    except ClientError as e:
        logger.error(f"Error during migration: {e}")
        raise
    except Exception as e:
        logger.error(f"Unexpected error during migration: {e}")
        raise


def generate_physical_id(stack_id: str, logical_id: str) -> str:
    """
    Generates a consistent physical ID for the custom resource
    """
    return f"{stack_id}/{logical_id}/configuration"


def _parse_format_version(value: Any) -> tuple:
    """Parse a 'MAJOR.MINOR' config_format_version stamp into a comparable tuple.

    Thin adapter over the migration chain's ``parse_version`` so there is ONE
    implementation of this comparison: rollback detection here and the
    never-downgrade guard in the migrations must agree about which stamp is
    newer, and two copies of an ordering rule is how they stop agreeing.

    Differs only in the fallback: missing/unparseable reads as ``(0,)`` — the
    oldest format — because this caller compares rather than branching on
    "unknown".
    """
    from idp_common.config.migrations._version import parse_version

    return parse_version(value) or (0,)


def _is_rollback_to_older_format() -> bool:
    """Best-effort detection that THIS invocation is a stack rollback to an
    older release, i.e. this (reverted, older) Lambda code is being re-run
    against config records written by a NEWER release.

    CloudFormation gives no explicit "rollback" flag on a custom-resource
    Update event, so we infer it from the data: if any stored Config#* record
    carries a ``config_format_version`` NEWER than the format version this code
    understands (``CONFIG_FORMAT_VERSION``), then newer code must have written
    it and we are now the older code running during a rollback.

    Used only to decide whether to fail the resource (blocking the rollback) or
    return SUCCESS and let the rollback complete. A genuine forward update never
    sees a stored format newer than its own code, so it still fails loudly.
    """
    try:
        from idp_common.config.models import CONFIG_FORMAT_VERSION

        my_version = _parse_format_version(CONFIG_FORMAT_VERSION)

        table_name = os.environ.get("CONFIGURATION_TABLE_NAME")
        if not table_name:
            return False
        dynamodb = boto3.resource("dynamodb")
        table = dynamodb.Table(table_name)

        # config_format_version lives INSIDE the gzipped _compressed_config blob,
        # not as a top-level attribute, so read+decompress each Config#* record
        # via the manager's decompress helper and inspect the stamped version.
        resp = table.scan(ProjectionExpression="Configuration")
        for row in resp.get("Items", []):
            key = str(row.get("Configuration", ""))
            if not key.startswith("Config"):
                continue
            full = table.get_item(Key={"Configuration": key}).get("Item")
            if not full:
                continue
            item = ConfigurationManager._decompress_item(full)
            stored = _parse_format_version(item.get("config_format_version"))
            if stored > my_version:
                logger.warning(
                    f"Detected rollback: stored config '{key}' format "
                    f"{item.get('config_format_version')} is newer than this "
                    f"code's format {CONFIG_FORMAT_VERSION}"
                )
                return True
        return False
    except Exception as e:
        # Detection is best-effort; never let it mask the original error path.
        logger.warning(f"Rollback detection failed (treating as forward op): {e}")
        return False


def _blueprint_classes_changed(existing: Any, new_config: Any) -> bool:
    """Whether a stack rewrite changed the classes of a Blueprint mode profile,
    whose synced blueprints are then built from the classes it no longer has."""

    def as_dict(value: Any) -> dict:
        if hasattr(value, "model_dump"):
            return value.model_dump(mode="json")
        return value if isinstance(value, dict) else {}

    old, new = as_dict(existing), as_dict(new_config)
    if not flag_is_true(blueprint_mode_value(new)):
        return False
    return json.dumps(old.get("classes") or [], sort_keys=True, default=str) != (
        json.dumps(new.get("classes") or [], sort_keys=True, default=str)
    )


def handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    """
    Handles CloudFormation Custom Resource events for configuration management.

    Under the custom-resource contract (``idp_common.cfn.custom_resource``):

    * A Create while the stack is ``UPDATE_IN_PROGRESS`` (this resource added or
      renamed by an update of an existing stack) runs the Update path, with no old
      properties: the legacy-format migration runs, and the active configuration
      version the user chose is NOT reset to default or custom
      (``create_during_upgrade="update"``).
    * A Delete removes nothing in any stack status: deleting configuration loses
      data whenever the resource is replaced or renamed (the cleanup step).
    """
    logger.info(f"Received event: {json.dumps(sanitize_event_for_logging(event))}")
    return custom_resource.run(
        event,
        context,
        create=create_configuration,
        update=update_configuration,
        remove_created=None,
        create_during_upgrade="update",
    )


def create_configuration(request: custom_resource.Request) -> custom_resource.Created:
    return configure(request, "Create")


def update_configuration(request: custom_resource.Request) -> custom_resource.Created:
    return configure(request, "Update")


def configure(
    request: custom_resource.Request, request_type: str
) -> custom_resource.Created:
    """Create and Update: save every supplied configuration.

    ``request_type`` is the path to run, which for a Create during an update of
    the stack is ``Update``.
    """
    event = request.event
    context = request.context
    try:
        properties = request.properties
        stack_id = event["StackId"]
        logical_id = event["LogicalResourceId"]
        # Generate physical ID
        physical_id = generate_physical_id(stack_id, logical_id)

        # Remove ServiceToken from properties as it's not needed in DynamoDB
        properties.pop("ServiceToken", None)

        # Detect region type
        current_region = get_current_region()
        region_type = (
            "eu"
            if is_eu_region(current_region)
            else "us"
            if is_us_region(current_region)
            else "ca"
            if is_ca_region(current_region)
            else "other"
        )
        logger.info(f"Detected region: {current_region}, region type: {region_type}")

        # Initialize ConfigurationManager for all database operations
        manager = ConfigurationManager()

        # Check for legacy migration on Update requests
        version_migration_performed = False
        if request_type == "Update":
            version_migration_performed = detect_and_migrate_legacy_format()
            if version_migration_performed:
                logger.info(
                    "Legacy migration completed, using direct DynamoDB operations for remaining processing"
                )

        # Collect all configurations to process
        configurations = {}
        # The Review Routing switch each supplied configuration sets, by
        # profile, read before the merge fills in the system default.
        supplied_switch: Dict[str, Optional[bool]] = {}

        # Process Schema configuration
        if "Schema" in properties:
            resolved_schema = resolve_content(properties["Schema"])
            # Filter models based on region
            if region_type in ["us", "eu", "ca"]:
                resolved_schema = filter_models_by_region(resolved_schema, region_type)
            configurations["Schema"] = resolved_schema

        # Process Default configuration -> save with slugified name
        if "Default" in properties:
            resolved_default = resolve_content(properties["Default"])

            # Merge minimal config with system defaults
            # This allows config.yaml files to only specify what they want to customize
            if isinstance(resolved_default, dict):
                supplied_switch["default"] = supplied_review_routing(resolved_default)
                logger.info("Merging default config with system defaults...")
                resolved_default = merge_custom_with_defaults(resolved_default)

            # Apply custom model ARNs if provided
            if isinstance(resolved_default, dict):
                apply_custom_model_arns(resolved_default, properties)

            configurations["Config#default#System Default"] = resolved_default

        # Process Custom configuration -> save with slugified name
        if (
            "Custom" in properties
            and properties["Custom"].get("Info") != "Custom inference settings"
        ):
            resolved_custom = resolve_content(properties["Custom"])
            # Remove legacy pricing field if present (now stored separately as DefaultPricing)
            if isinstance(resolved_custom, dict):
                resolved_custom.pop("pricing", None)

                # Merge minimal custom config with system defaults
                # This allows users to provide only customized fields
                supplied_switch["custom"] = supplied_review_routing(resolved_custom)
                logger.info("Merging custom config with system defaults...")
                resolved_custom = merge_custom_with_defaults(resolved_custom)

            configurations["Config#custom#"] = resolved_custom

        # Process DefaultPricing configuration if provided
        if "DefaultPricing" in properties:
            resolved_pricing = resolve_content(properties["DefaultPricing"])
            # Pricing doesn't need region-specific filtering or swapping
            # as it includes all regions (US, EU, Global) in one file
            configurations["DefaultPricing"] = resolved_pricing
            logger.info("Loaded DefaultPricing configuration")

        # Process DefaultModelConfigLimits configuration if provided
        if "DefaultModelConfigLimits" in properties:
            resolved_limits = resolve_content(properties["DefaultModelConfigLimits"])
            configurations["DefaultModelConfigLimits"] = resolved_limits
            logger.info("Loaded DefaultModelConfigLimits configuration")

        # Process ALL other properties as configuration versions dynamically
        excluded_properties = {
            "ServiceToken",
            "Schema",
            "Default",
            "Custom",
            "DefaultPricing",
            "DefaultModelConfigLimits",
            "ConfigLibraryHash",
            "CustomClassificationModelARN",
            "CustomExtractionModelARN",
            "PreviousIDPPattern",
            REVIEW_TABLE_PROPERTY,
        }

        for prop_name, prop_value in properties.items():
            if prop_name not in excluded_properties:
                try:
                    # Skip if value is empty or not a string (likely not a config)
                    if not prop_value or not isinstance(prop_value, str):
                        logger.info(
                            f"Skipping property {prop_name}: not a valid config reference"
                        )
                        continue

                    # Use property name as-is for version name (preserve case)
                    version_name = prop_name
                    logger.info(
                        f"Processing configuration version: {prop_name} -> version '{version_name}'"
                    )

                    resolved_config = resolve_content(prop_value)

                    # Check if this looks like a schema (has "type": "object" at root)
                    if (
                        isinstance(resolved_config, dict)
                        and resolved_config.get("type") == "object"
                    ):
                        logger.warning(
                            f"Skipping {prop_name}: appears to be a schema, not a config"
                        )
                        continue

                    if isinstance(resolved_config, dict):
                        # Extract description before processing config
                        description = resolved_config.pop("description", "")
                        resolved_config.pop("pricing", None)
                        supplied_switch[version_name] = supplied_review_routing(
                            resolved_config
                        )
                        logger.info(
                            f"Merging {version_name} config with system defaults..."
                        )
                        resolved_config = merge_custom_with_defaults(resolved_config)
                        configurations[f"Config#{version_name}#{description}"] = (
                            resolved_config
                        )
                    else:
                        logger.warning(
                            f"Skipping {prop_name}: resolved content is not a dictionary"
                        )

                except Exception as e:
                    logger.error(
                        f"Failed to process property {prop_name} as config: {e}"
                    )
                    continue

        # Apply region-specific model swapping to all configurations at once
        if region_type in ["us", "eu", "ca"] and configurations:
            configurations = swap_model_ids(configurations, region_type)
            logger.info(
                f"Applied model swapping for {region_type} region to all configurations"
            )

        # Review Routing (`hitl.enabled`) is on in the profiles a new stack
        # creates and is carried on every later deployment: see
        # `seed_review_routing`. A headless stack has no review table.
        review_table = bool(str(properties.get(REVIEW_TABLE_PROPERTY) or "").strip())
        stored_default = (
            None
            if version_migration_performed
            else stored_review_routing(manager, "default")
        )
        first_deployment = request_type == "Create" and stored_default is None

        # Save all configurations
        for config_key, config in configurations.items():
            if config_key.split("#")[0] == "Config":  # config item
                # Versioned format - use config_name as version
                _, version, description = config_key.split("#")
                if version_migration_performed:
                    seed_review_routing(
                        config,
                        supplied=supplied_switch.get(version),
                        stored=None,
                        stored_default=stored_default,
                        first_deployment=first_deployment,
                        review_table=review_table,
                        profile=version,
                    )
                    # Use direct DynamoDB operations when migration was performed
                    save_configuration_bypass_manager("Config", config, version=version)
                    logger.info(f"Updated Config {version} (bypass mode)")
                else:
                    # Use ConfigurationManager for normal operations
                    # Check if this version already exists
                    existing_config = None
                    try:
                        existing_config = manager.get_configuration("Config", version)
                    except Exception:
                        pass
                    seed_review_routing(
                        config,
                        supplied=supplied_switch.get(version),
                        stored=_review_routing_of(existing_config),
                        stored_default=stored_default,
                        first_deployment=first_deployment,
                        review_table=review_table,
                        profile=version,
                    )
                    # A stack deployment cuts a revision instead of
                    # overwriting silently, so an upgrade's configuration
                    # changes are diffable and can be rolled back.
                    if existing_config:
                        manager.save_configuration(
                            "Config",
                            config,
                            version=version,
                            created_by="stack-deployment",
                            revision_notes="Updated by stack deployment",
                        )
                        # A changed class list leaves the linked project's
                        # blueprints built from the old classes; say so where
                        # the UI looks. Advisory, so nothing here fails the stack.
                        try:
                            if _blueprint_classes_changed(
                                existing_config, config
                            ) and manager.get_bda_project_arn(version):
                                manager.set_bda_sync_status(version, "needs-sync")
                                logger.info(
                                    f"Set bdaSyncStatus=needs-sync on {version}: "
                                    "its classes changed in Blueprint mode"
                                )
                        except Exception as sync_err:
                            logger.warning(
                                f"Could not check whether {version} needs sync: "
                                f"{sync_err}"
                            )
                    else:  # new config
                        manager.save_configuration(
                            "Config",
                            config,
                            version=version,
                            description=description,
                            created_by="stack-deployment",
                            revision_notes="Created by stack deployment",
                        )
                    logger.info(f"Updated config version: {version} configuration")
            else:
                # Non-versioned configurations (Schema, DefaultPricing)
                if version_migration_performed:
                    # Use direct DynamoDB operations when migration was performed
                    save_configuration_bypass_manager(config_key, config)
                    logger.info(f"Updated {config_key} configuration during migration")
                else:
                    # Use ConfigurationManager for normal operations
                    manager.save_configuration(config_key, config)
                    logger.info(f"Updated {config_key} configuration")

        # For Create: Activate custom if Custom was provided, otherwise default if
        # Default provided -- unless a version is already active. A Create on an
        # existing stack (the resource added or renamed by an upgrade) normally runs
        # the Update path; this also covers the case where the stack's status could
        # not be read, so the active version a user chose is never reset.
        already_active = False
        if request_type == "Create":
            try:
                already_active = any(
                    v.get("isActive")
                    for v in manager.list_config_versions(raise_errors=True)
                )
            except Exception as e:  # noqa: BLE001 - only a guard on activation
                # Not activating is the safe direction: an existing stack keeps the
                # version its users chose. A new stack reads a table it has just
                # created, so a failure there is unlikely, and it is logged.
                logger.warning(
                    f"Could not read the active version, so none is activated: {e}"
                )
                already_active = True
            if already_active:
                logger.info("A configuration version is already active; kept as it is")
        if request_type == "Create" and not already_active:
            try:
                # Check for custom configuration (Config#custom#...)
                custom_configs = [
                    key
                    for key in configurations.keys()
                    if key.startswith("Config#custom#")
                ]
                default_configs = [
                    key
                    for key in configurations.keys()
                    if key.startswith("Config#default#")
                ]

                if custom_configs:
                    manager.activate_version("custom")
                    logger.info("Activated custom version")
                elif default_configs:
                    manager.activate_version("default")
                    logger.info("Activated default version")
            except Exception as e:
                logger.error(f"Error activating version during create, error: {e}")

        # Every stack has the active-profile pointer after a deploy (#2611): a
        # stack deployed before it existed gets it here, once, so the
        # per-request readers (the hook-only refusals) only ever GetItem it
        # and never fall back to scanning the table. Runs on a Create during an
        # update of the stack too, which is how an upgrade to an image release
        # reaches this handler. Never fails the deploy.
        try:
            manager.ensure_active_pointer()
        except Exception as e:
            logger.error(f"Could not backfill the active-profile pointer: {e}")

        # Auto-enable BDA on ALL config versions when upgrading from a Pattern-1 stack
        previous_idp_pattern = properties.get("PreviousIDPPattern", "").strip()
        if (
            previous_idp_pattern
            and "pattern" in previous_idp_pattern.lower()
            and "1" in previous_idp_pattern
        ):
            logger.info(
                f"Detected former Pattern-1 stack (PreviousIDPPattern={previous_idp_pattern}) — auto-enabling BDA on all config versions"
            )
            try:
                all_versions = manager.list_config_versions()
                for ver in all_versions:
                    ver_name = ver.get("versionName", "")
                    if ver.get("managed"):
                        # A stack-managed profile's mode is the solution's
                        # choice (lending-package-pipeline is Pipeline mode
                        # by design), and the next deployment rewrites it.
                        continue
                    try:
                        ver_config = manager.get_configuration("Config", ver_name)
                        if ver_config:
                            # Convert Pydantic model to dict if needed
                            if hasattr(ver_config, "model_dump"):
                                ver_config_dict = ver_config.model_dump()
                            elif isinstance(ver_config, dict):
                                ver_config_dict = ver_config
                            else:
                                ver_config_dict = dict(ver_config)
                            if not flag_is_true(blueprint_mode_value(ver_config_dict)):
                                ver_config_dict.pop("use_bda", None)
                                ver_config_dict["use_aws_blueprints"] = True
                                manager.save_configuration(
                                    "Config", ver_config_dict, version=ver_name
                                )
                                logger.info(
                                    f"Set use_aws_blueprints=true on config version '{ver_name}'"
                                )
                            # Also set bdaSyncStatus to needs-sync.
                            # `set_bda_sync_status` is the method that writes
                            # only that attribute; `set_bda_project_arn` also
                            # requires the ARN, which this path does not have
                            # and must not overwrite.
                            try:
                                manager.set_bda_sync_status(ver_name, "needs-sync")
                                logger.info(
                                    f"Set bdaSyncStatus=needs-sync on config version '{ver_name}'"
                                )
                            except Exception as sync_err:
                                logger.warning(
                                    f"Failed to set bdaSyncStatus on version '{ver_name}': {sync_err}"
                                )
                    except Exception as ve:
                        logger.warning(
                            f"Failed to auto-enable BDA on version '{ver_name}': {ve}"
                        )
            except Exception as e:
                logger.warning(
                    f"Failed to enumerate config versions for BDA auto-enable: {e}"
                )

        # After `default` is saved: record what resolving each user profile
        # against it changes, as a revision, so documents run it (#1782).
        resolve_user_profiles_against_default(manager, context)

        return custom_resource.Created(
            physical_id=physical_id,
            data={"Message": f"Successfully {request_type.lower()}d configurations"},
        )

    except ValidationError as e:
        # Pydantic validation error - format detailed error message
        logger.error(f"Configuration validation error: {e}")

        # Rollback-safety: if this reverted (older) code can't parse a config
        # written by a newer release, we are running during a stack rollback.
        # Return SUCCESS so the rollback can COMPLETE rather than wedging the
        # stack in UPDATE_ROLLBACK_FAILED. A genuine forward update never sees a
        # stored format newer than its own code, so it still fails loudly below.
        if _is_rollback_to_older_format():
            logger.warning(
                "Parse failure during a detected rollback — returning SUCCESS to "
                "allow the rollback to complete (config left as-is)."
            )
            return custom_resource.Created(
                physical_id=generate_physical_id(
                    event["StackId"], event["LogicalResourceId"]
                ),
                data={"Message": "Rollback detected; config preserved as-is."},
            )

        # Build detailed error message
        error_messages = []
        for error in e.errors():
            field_path = " -> ".join(str(loc) for loc in error["loc"])
            error_messages.append(
                f"{field_path}: {error['msg']} (type: {error['type']})"
            )

        detailed_error = "Configuration validation failed:\n" + "\n".join(
            error_messages
        )

        raise custom_resource.CustomResourceError(detailed_error) from e

    except json.JSONDecodeError as e:
        # JSON parsing error
        logger.error(f"JSON decode error: {e}")
        error_message = (
            f"Invalid JSON format at line {e.lineno}, column {e.colno}: {str(e)}"
            if hasattr(e, "lineno")
            else f"Invalid JSON format: {str(e)}"
        )

        raise custom_resource.CustomResourceError(error_message) from e

    except Exception as e:
        logger.error(f"Error processing request: {str(e)}")

        # Rollback-safety (see ValidationError handler): a TypeError such as
        # int(None) from an older model reading a newer config lands here.
        # Complete the rollback rather than wedging the stack.
        if _is_rollback_to_older_format():
            logger.warning(
                "Error during a detected rollback — returning SUCCESS to allow "
                "the rollback to complete (config left as-is)."
            )
            return custom_resource.Created(
                physical_id=generate_physical_id(
                    event["StackId"], event["LogicalResourceId"]
                ),
                data={"Message": "Rollback detected; config preserved as-is."},
            )

        raise custom_resource.CustomResourceError(str(e)) from e
