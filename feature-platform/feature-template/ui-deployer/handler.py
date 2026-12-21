# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""CloudFormation custom-resource Lambda — runs on Create / Update / Delete.

On Create or Update:
  1. Copies s3://<FEATURE_BUCKET>/features/<FEATURE_ID>/v<FEATURE_VERSION>/ui-bundle.js
     into s3://<WEBUI_BUCKET>/features/<FEATURE_ID>/v<FEATURE_VERSION>/ui-bundle.js
  2. Directly invokes the host's registerFeature resolver Lambda to add a row
     to InstalledFeatures.

On Delete:
  1. Deletes the copied UI bundle.
  2. Invokes the same resolver Lambda for the unregisterFeature field.

The Lambda's execution role carries the session tag `idp:feature-id=<FEATURE_ID>`
(set in template.yaml) so the main stack's WebUIBucketPolicy allows writes under
`features/<FEATURE_ID>/*` only.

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
# Version-FREE base prefix of this extension's artifacts in FEATURE_BUCKET, e.g.
# "<prefix>/extensions/<id>" (OSS) or the seller base (marketplace). The
# versioned UI bundle lives under "<base>/<FEATURE_VERSION>/".
_FEATURE_ARTIFACT_PREFIX = os.environ["FEATURE_ARTIFACT_PREFIX"].rstrip("/")
# The host's install-time functions, resolved when they are called rather than
# imported: the fixed name <MainStackName>-fp-<function>, or on an older host its
# export, read with ListExports (idp_common.cfn.host_functions). An import would
# lock the export and block the host's own upgrade.
_REGISTER_FEATURE_FUNCTION = "register-feature"
_FEATURE_API_ENDPOINT = os.environ.get("FEATURE_API_ENDPOINT", "")
# Marketplace identity, baked from feature.yaml at publish time (empty for
# non-marketplace features). Forwarded to registerFeature so the host's install
# row carries the product code — no per-host FeatureProductCodeMap needed.
_FEATURE_PRODUCT_CODE = os.environ.get("FEATURE_PRODUCT_CODE", "")
_FEATURE_LICENSE_MODE = os.environ.get("FEATURE_LICENSE_MODE", "")
_FEATURE_LISTING_URL = os.environ.get("FEATURE_LISTING_URL", "")

# Fail fast (with a clear message in CloudWatch) if a publish-time token is
# unsubstituted/empty. Both FEATURE_VERSION and FEATURE_ARTIFACT_PREFIX are
# baked into template.yaml at publish time. See the matching comment in the
# bundled sample-feature's ui-deployer for the full rationale.
for _var, _val in (
    ("FEATURE_VERSION", _FEATURE_VERSION),
    ("FEATURE_ARTIFACT_PREFIX", _FEATURE_ARTIFACT_PREFIX),
):
    if not _val or "TOKEN" in _val:
        raise RuntimeError(
            f"{_var} env var is unsubstituted/empty ({_val!r}). The publisher "
            f"must replace the <..._TOKEN> placeholders with real values before "
            f"uploading template.yaml. See "
            f"lib/idp_feature_sdk/idp_feature_sdk/publisher.py."
        )

_s3 = boto3.client("s3")


def _artifact_prefix() -> str:
    """Versioned source artifact prefix in FEATURE_BUCKET.

    FEATURE_ARTIFACT_PREFIX is the VERSION-FREE base (`<prefix>/extensions/<id>`)
    passed as a CloudFormation parameter; the versioned ui-bundle.js lives under
    `<base>/<FEATURE_VERSION>/`. FEATURE_VERSION is baked into the template at
    publish time (a literal, not a parameter), so it can never go stale on a
    stack Update — there is no version-bearing CFN parameter to drift.
    """
    return f"{_FEATURE_ARTIFACT_PREFIX}/{_FEATURE_VERSION}"


# ---------------------------------------------------------------------------
# UI bundle copy
# ---------------------------------------------------------------------------
def _bundle_ui() -> str:
    """Copy the UI bundle; return the uiBundlePath registered with the host."""
    # Source is the published versioned artifact under the extension base;
    # destination is the host's canonical WebUIBucket layout that FeatureLoader
    # fetches (features/<id>/v<ver>/ui-bundle.js).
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


# ---------------------------------------------------------------------------
# Feature registration — direct Lambda invoke of the host's registerFeature
# resolver. The AppSync transport was removed; the resolver Lambda already
# parses the AppSync resolver event shape, so we hand it the same event
# {info:{fieldName}, arguments, identity} directly.
# ---------------------------------------------------------------------------
_lambda = boto3.client("lambda")


def _host() -> host_functions.HostFunctions:
    """The host's functions, through this module's Lambda client."""
    return host_functions.HostFunctions.shared(_MAIN_STACK_NAME, _lambda)


def _invoke_register(field_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """Synchronously invoke the host registerFeature resolver Lambda.

    Builds the AppSync resolver event shape the resolver already understands.
    Raises on a Lambda FunctionError (handler-raised exception).
    """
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
    _invoke_register(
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
                "productCode": _FEATURE_PRODUCT_CODE or None,
                "marketplaceListingUrl": _FEATURE_LISTING_URL or None,
                # What THIS extension enforces against. The host prefers it over
                # its own catalog entry, so its check lands on the same authority
                # the extension honours.
                "licenseMode": _FEATURE_LICENSE_MODE or None,
            }
        },
    )


def _unregister() -> None:
    _invoke_register(
        "unregisterFeature",
        {"featureId": _FEATURE_ID, "featureVersion": _FEATURE_VERSION},
    )


# ---------------------------------------------------------------------------
# CloudFormation custom-resource protocol
# ---------------------------------------------------------------------------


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
