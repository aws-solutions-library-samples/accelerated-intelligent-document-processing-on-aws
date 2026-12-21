# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Multi-Document Discovery: Cluster Analysis handler.

Step Functions step 4 (Map iteration): Analyzes a single cluster using
a Strands agent to generate a JSON Schema for the document type.
"""

import io
import json
import logging
import os

import boto3
import numpy as np
from scipy.spatial import KDTree

from idp_common.bedrock.client import BedrockClient
from idp_common.config import ConfigurationReader
from idp_common.discovery.clustering_service import ClusteringService, ClusterResult
from idp_common.discovery.discovery_agent import DiscoveryAgent
from idp_common.discovery.regional_defaults import default_analysis_model_id

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

DISCOVERY_BUCKET = os.environ.get("DISCOVERY_BUCKET", "")


def handler(event, context):
    """
    Analyze a single cluster using the Strands discovery agent.

    Input (from Map state):
        jobId: str
        bucket: str
        clusterId: int
        embeddingsS3Key: str
        clusterDataS3Key: str
        validKeys: list[str]
        configVersion: str

    Returns:
        clusterId: int
        classification: str
        jsonSchema: dict
        documentCount: int
        error: str or None
    """
    job_id = event["jobId"]
    bucket = event["bucket"]
    cluster_id = event["clusterId"]
    embeddings_key = event["embeddingsS3Key"]
    cluster_data_key = event["clusterDataS3Key"]
    valid_keys = event["validKeys"]
    config_version = event.get("configVersion")

    logger.info(f"Analyzing cluster {cluster_id} for job {job_id}")

    s3_client = boto3.client("s3")

    # Load embeddings
    response = s3_client.get_object(Bucket=DISCOVERY_BUCKET, Key=embeddings_key)
    embeddings = np.load(io.BytesIO(response["Body"].read()))

    # Load cluster data. Written as JSON by cluster_handler — deliberately not
    # pickle, which would make this load an arbitrary-code-execution sink.
    response = s3_client.get_object(Bucket=DISCOVERY_BUCKET, Key=cluster_data_key)
    cluster_data = json.loads(response["Body"].read().decode("utf-8"))
    cluster_result = ClusterResult.from_artifact(
        cluster_data, embeddings=embeddings, kdtree=KDTree(embeddings)
    )

    # Load config
    config = _get_multi_doc_config(config_version)

    # Load images for this cluster's documents
    cluster_indices = cluster_result.get_cluster_indices(cluster_id)
    images = _load_cluster_images(s3_client, bucket, valid_keys, cluster_indices)

    # Create and run discovery agent
    bedrock_client = BedrockClient(region=os.environ.get("AWS_REGION"))
    # _get_multi_doc_config returns {} when the config cannot be read, so the
    # fallback must be callable from this Region, not the US default.
    analysis_model_id = config.get("analysis_model_id") or default_analysis_model_id(
        os.environ.get("AWS_REGION")
    )
    max_sample_size = int(config.get("max_sample_size", 5))

    clustering_service = ClusteringService(
        min_cluster_size=2,
        num_sample_documents=int(config.get("num_sample_documents", 3)),
    )

    agent = DiscoveryAgent(
        analysis_model_id=analysis_model_id,
        bedrock_client=bedrock_client,
        max_sample_size=max_sample_size,
        system_prompt=config.get("system_prompt") or None,
        region=os.environ.get("AWS_REGION"),
    )

    discovered = agent.analyze_cluster(
        cluster_id=cluster_id,
        cluster_result=cluster_result,
        images=images,
        clustering_service=clustering_service,
    )

    result = {
        "clusterId": discovered.cluster_id,
        "classification": discovered.classification,
        "jsonSchema": discovered.json_schema,
        "documentCount": discovered.document_count,
        "sampleDocIds": discovered.sample_doc_ids,
        "error": discovered.error,
    }

    logger.info(
        f"Cluster {cluster_id} analysis complete: "
        f"classification={discovered.classification}, "
        f"error={discovered.error}"
    )

    return result


def _load_cluster_images(s3_client, bucket, valid_keys, cluster_indices):
    """Load and compress images for documents in a specific cluster.

    Images are compressed to fit within Bedrock Converse API limits
    (max ~3.75MB, max 8000x8000 pixels for Claude).
    """
    from idp_common.discovery.embedding_service import EmbeddingService

    images = {}
    # We need a temporary EmbeddingService for PDF rendering and image compression
    bedrock_client = BedrockClient(region=os.environ.get("AWS_REGION"))
    embed_service = EmbeddingService(bedrock_client=bedrock_client)

    for idx in cluster_indices:
        if idx >= len(valid_keys):
            continue
        key = valid_keys[idx]
        try:
            response = s3_client.get_object(Bucket=bucket, Key=key)
            raw_bytes = response["Body"].read()

            if key.lower().endswith(".pdf"):
                rendered = embed_service._render_pdf_first_page(raw_bytes)
                if rendered:
                    images[idx] = rendered
            else:
                # Compress images to fit Converse API limits
                compressed = embed_service._compress_image_bytes(raw_bytes)
                if compressed:
                    images[idx] = compressed
                else:
                    images[idx] = raw_bytes
        except Exception as e:
            logger.warning(f"Failed to load image for doc {idx} ({key}): {e}")

    logger.info(f"Loaded {len(images)} images for cluster analysis")
    return images


def _get_multi_doc_config(config_version):
    """Load multi_document discovery config from DynamoDB merged with system defaults.

    Raises ``HookOnlyFeatureRefused`` when the profile it reads is hook-only
    (``model_routing.require_lambda_hook``): the analysis agent calls Bedrock and
    has no hook path. ``startMultiDocDiscovery`` refuses such a profile before the
    job starts; this covers a profile made hook-only while the job runs (#2739).

    The profile's hook-only state also comes from the shared check
    (``hook_only.profile_hook_only_state``), as on every other route, so a failed
    read is handled the same way everywhere (see "Hook-only profiles" in
    ``docs/lambda-hook-inference.md``): the last state read for the profile is
    used, however old, and with none known this raises ``HookOnlyPolicyUnconfirmed``,
    which the state machine retries before failing the job. Only when the
    configuration cannot be read but the profile is known not to be hook-only does
    the analysis continue on the defaults (``{}``).

    The active profile is checked here too, before any agent is built. The agent
    factory checks it again, but inside ``DiscoveryAgent.analyze_cluster``, whose
    ``except Exception`` would turn a refusal into a cluster error result, so the
    job would neither retry nor fail.
    """
    from idp_common.config.hook_only import (
        ACTIVE_PROFILE_UNKNOWN,
        DEFAULT_PROFILE_MISSING,
        HOOK_ONLY_OFF,
        POLICY_UNCONFIRMED,
        REQUIRE_LAMBDA_HOOK_SETTING,
        HookOnlyFeatureRefused,
        HookOnlyPolicyUnconfirmed,
        refuse_if_active_profile_is_hook_only,
        requires_lambda_hook,
    )

    feature = "multi_document_discovery"
    state = _profile_hook_only_state(config_version)
    if state == POLICY_UNCONFIRMED:
        raise HookOnlyPolicyUnconfirmed(feature)
    if state == ACTIVE_PROFILE_UNKNOWN:
        raise HookOnlyFeatureRefused(feature, pointer_missing=True)
    if state == DEFAULT_PROFILE_MISSING:
        raise HookOnlyFeatureRefused(feature, default_missing=True)
    if state != HOOK_ONLY_OFF:
        raise HookOnlyFeatureRefused(
            feature,
            message=(
                f"Multi-document discovery did not run for configuration profile "
                f"'{config_version or 'active'}': it is hook-only "
                f"({REQUIRE_LAMBDA_HOOK_SETTING}: true) and this feature's model "
                "calls cannot go through a LambdaHook."
            ),
        )
    refuse_if_active_profile_is_hook_only(feature)

    try:
        config_reader = ConfigurationReader()
        full_config = config_reader.get_merged_configuration(
            version=config_version if config_version else None
        )
        multi_doc_config = full_config.get("discovery", {}).get("multi_document", {})
        logger.info(f"Loaded multi_document config: analysis_model_id={multi_doc_config.get('analysis_model_id')}")
    except Exception as e:
        logger.warning(
            f"Failed to load config, using defaults (the profile is known not to "
            f"be hook-only): {e}"
        )
        return {}
    if requires_lambda_hook(full_config):
        raise HookOnlyFeatureRefused("multi_document_discovery")
    return multi_doc_config


def _profile_hook_only_state(config_version):
    """The hook-only state of the job's profile, or of the active one when the job
    names none, through the shared check. With no configuration table there is no
    profile to read, as on the other routes, so the answer is ``HOOK_ONLY_OFF``."""
    from idp_common.config.configuration_manager import ConfigurationManager
    from idp_common.config.hook_only import (
        HOOK_ONLY_OFF,
        active_profile_hook_only_state,
        profile_hook_only_state,
    )

    if not config_version:
        return active_profile_hook_only_state()
    try:
        manager = ConfigurationManager()
    except ValueError:  # no configuration table name: no profile to read
        return HOOK_ONLY_OFF
    return profile_hook_only_state(manager, config_version)
