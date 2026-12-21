# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""CloudFormation custom-resource Lambda — runs on Create / Update / Delete.

Copies the UMD UI bundle into the host WebUIBucket and registers the feature
with the host, passing the FeatureApi endpoint + the generation queue ARN so the
host's Quick Start tools and the Test Studio "Generate Synthetic Data" button
can discover and call this extension.

The AppSync transport was removed from the host; the host's registerFeature /
unregisterFeature resolver Lambda already parses the AppSync resolver event
shape {info:{fieldName}, arguments, identity}, so we invoke it directly (same
pattern as sample-health-insurance-review). No config preset and no pipeline
hooks — the generator is invoked on-demand via the FeatureApi / generation
queue, not as a per-document pipeline mutation.

The execution role carries the tag `idp:feature-id=<FEATURE_ID>` so the main
stack's WebUIBucketPolicy allows writes under `features/<FEATURE_ID>/*` only.

Under the custom-resource contract (``idp_common.cfn.custom_resource``): Create always
copies the bundle and registers the feature again (with its preset, which carries
its hooks, where it has one), and a Create while the feature's own stack is being
updated is adopted, because the feature was installed before. Delete removes the
bundle and unregisters the feature on a stack delete, and on a rollback only when
this resource's own Create installed it, so the version the rollback returns to stays
registered; each unregister names this version (``featureVersion``) so the host can
ignore a stale one. A Delete when a later update removed the resource unregisters; one
when it renamed the resource unregisters nothing, because the renamed resource has
registered the feature (the contract's default cleanup).
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, List, Optional

import boto3

from idp_common.cfn import custom_resource, host_functions, registration

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

_FEATURE_ID = os.environ["FEATURE_ID"]
_FEATURE_DISPLAY_NAME = os.environ["FEATURE_DISPLAY_NAME"]
_FEATURE_VERSION = os.environ["FEATURE_VERSION"]
_MAIN_STACK_NAME = os.environ["MAIN_STACK_NAME"]
_WEBUI_BUCKET = os.environ["WEBUI_BUCKET"]
_FEATURE_BUCKET = os.environ["FEATURE_BUCKET"]
_FEATURE_ARTIFACT_PREFIX = os.environ["FEATURE_ARTIFACT_PREFIX"].rstrip("/")
# ARN of the host's registerFeature resolver Lambda (AppSync transport removed).
# The host's install-time functions, resolved when they are called rather than
# imported: the fixed name <MainStackName>-fp-<function>, or on an older host its
# export, read with ListExports (idp_common.cfn.host_functions). An import would
# lock the export and block the host's own upgrade.
_REGISTER_FEATURE_FUNCTION = "register-feature"
_FEATURE_API_ENDPOINT = os.environ.get("FEATURE_API_ENDPOINT", "")
_GENERATION_QUEUE_ARN = os.environ.get("GENERATION_QUEUE_ARN", "")

# Fail fast if the publisher's token substitution didn't happen (the env vars
# still carry the <..._TOKEN> placeholders). Same guard as the samples.
for _var, _val in (
    ("FEATURE_VERSION", _FEATURE_VERSION),
    ("FEATURE_ARTIFACT_PREFIX", _FEATURE_ARTIFACT_PREFIX),
):
    if not _val or "TOKEN" in _val:
        raise RuntimeError(
            f"{_var} env var is unsubstituted/empty ({_val!r}). The feature "
            f"template still carries a <..._TOKEN> placeholder — re-run "
            f"`idp-feature-cli publish` and redeploy."
        )

_s3 = boto3.client("s3")


def _artifact_prefix() -> str:
    """Versioned source artifact prefix in FEATURE_BUCKET."""
    return f"{_FEATURE_ARTIFACT_PREFIX}/{_FEATURE_VERSION}"


def _bundle_ui() -> str:
    """Copy the UI bundle; return the uiBundlePath registered with the host."""
    src_key = f"{_artifact_prefix()}/ui-bundle.js"
    dst_key = f"features/{_FEATURE_ID}/v{_FEATURE_VERSION}/ui-bundle.js"
    logger.info(
        "Copying s3://%s/%s -> s3://%s/%s",
        _FEATURE_BUCKET,
        src_key,
        _WEBUI_BUCKET,
        dst_key,
    )
    _s3.copy_object(
        CopySource={"Bucket": _FEATURE_BUCKET, "Key": src_key},
        Bucket=_WEBUI_BUCKET,
        Key=dst_key,
        MetadataDirective="REPLACE",
        ContentType="application/javascript",
        # Short TTL, NOT immutable: the destination key is version-addressed
        # (v<FEATURE_VERSION>/), so version bumps already bust caches — but
        # same-version republishes DO happen (hotfixes re-uploading an
        # existing version), and a year-long immutable header would pin the
        # stale bundle in browsers until the version changes. max-age=300
        # bounds staleness to 5 minutes at negligible re-fetch cost,
        # matching the CloudFront distribution's own MaxTTL.
        CacheControl="public,max-age=300",
    )
    return f"features/{_FEATURE_ID}/v{_FEATURE_VERSION}/"


def _delete_bundle() -> None:
    """Remove the UI bundle this version copied; a failure is logged, never raised."""
    dst_key = f"features/{_FEATURE_ID}/v{_FEATURE_VERSION}/ui-bundle.js"
    logger.info("Deleting s3://%s/%s", _WEBUI_BUCKET, dst_key)
    try:
        _s3.delete_object(Bucket=_WEBUI_BUCKET, Key=dst_key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("UI bundle delete failed (ignored): %s", exc)


# Feature registration — direct Lambda invoke of the host's registerFeature
# resolver. The AppSync transport was removed; the resolver Lambda parses the
# AppSync resolver event shape {info:{fieldName}, arguments, identity}, so we
# hand it that event directly (same pattern as sample-health-insurance-review).
_lambda = boto3.client("lambda")


def _host() -> host_functions.HostFunctions:
    """The host's functions, through this module's Lambda client."""
    return host_functions.HostFunctions.shared(_MAIN_STACK_NAME, _lambda)


def _invoke_resolver(field_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """Synchronously invoke the host registerFeature resolver for one field."""
    payload = {
        "info": {"fieldName": field_name},
        "arguments": arguments,
        "identity": {"username": "feature-install", "groups": ["Admin"]},
    }
    resp = _host().invoke(_REGISTER_FEATURE_FUNCTION, payload)
    body = resp["Payload"].read().decode("utf-8")
    if resp.get("FunctionError"):
        raise RuntimeError(f"{field_name} resolver failed: {body}")
    return json.loads(body) if body else {}


def _register(
    ui_bundle_path: str, stack_id: str, host_values: Optional[List[str]] = None
) -> None:
    caller = boto3.client("sts").get_caller_identity()
    region = os.environ.get("AWS_REGION", "us-east-1")
    _invoke_resolver(
        "registerFeature",
        {
            "input": {
                "featureId": _FEATURE_ID,
                "displayName": _FEATURE_DISPLAY_NAME,
                "installedVersion": _FEATURE_VERSION,
                "stackName": os.environ.get("AWS_STACK_NAME", stack_id.split("/")[-2])
                if "/" in stack_id
                else stack_id,
                "stackId": stack_id,
                "stackRegion": region,
                "uiBundlePath": ui_bundle_path,
                "featureApiEndpoint": _FEATURE_API_ENDPOINT or None,
                "generationQueueArn": _GENERATION_QUEUE_ARN or None,
                "installedBy": caller.get("Arn", "unknown"),
                **({"hostValues": host_values} if host_values else {}),
                # The published artifact this stack was installed from, which
                # an installer re-applies after a host update changes a value.
                "artifact": registration.artifact(
                    stack_id=stack_id,
                    bucket=_FEATURE_BUCKET,
                    prefix=_FEATURE_ARTIFACT_PREFIX,
                    version=_FEATURE_VERSION,
                ),
            }
        },
    )


def _unregister() -> None:
    _invoke_resolver(
        "unregisterFeature",
        {"featureId": _FEATURE_ID, "featureVersion": _FEATURE_VERSION},
    )


def _install(request: custom_resource.Request) -> custom_resource.Created:
    """Copy the bundle and register the feature, every time. A Create while the
    feature's own stack is being updated means it was installed before: adopted."""
    bundle_path = _bundle_ui()
    _register(
        bundle_path, request.stack_id, registration.host_values(request.properties)
    )
    return custom_resource.Created(
        # The feature, not the logical id: a renamed successor then holds the same
        # id, which is how the contract tells its cleanup Delete is a rename.
        physical_id=f"{_FEATURE_ID}-RegisterFeatureResource",
        adopted=request.upgrade,
        reason="OK",
    )


def _reinstall(request: custom_resource.Request) -> custom_resource.Updated:
    bundle_path = _bundle_ui()
    _register(
        bundle_path, request.stack_id, registration.host_values(request.properties)
    )
    return custom_resource.Updated(reason="OK")


def _uninstall(request: custom_resource.Request) -> str:
    """Remove the bundle and unregister. Never blocks the delete: each failure is
    logged and the next step runs."""
    _delete_bundle()
    for label, fn in (("unregisterFeature", _unregister),):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            logger.warning("%s failed (ignored): %s", label, exc)
    return "uninstalled"


def lambda_handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    logger.info("CFN custom resource: %s", event.get("RequestType"))
    return custom_resource.run(
        event, context, create=_install, update=_reinstall, destroy=_uninstall
    )
