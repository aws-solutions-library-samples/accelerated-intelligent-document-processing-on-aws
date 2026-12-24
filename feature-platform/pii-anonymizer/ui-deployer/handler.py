# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""CloudFormation custom-resource Lambda — runs on Create / Update / Delete.

On Create or Update:
  1. Copies s3://<FEATURE_BUCKET>/<FEATURE_ARTIFACT_PREFIX>/<FEATURE_VERSION>/ui-bundle.js
     into s3://<WEBUI_BUCKET>/features/<FEATURE_ID>/v<FEATURE_VERSION>/ui-bundle.js
  2. Directly invokes the host's `registerFeature` resolver Lambda to add a
     row to InstalledFeatures.
  3. Downloads the bundled config preset (config-preset/pii-preprocessing.yaml,
     uploaded by the publisher under <FEATURE_ARTIFACT_PREFIX>/<FEATURE_VERSION>),
     INJECTS the preprocessing hook into its `preprocessing` section, and
     invokes the host's `applyFeatureConfigPreset` resolver — writing the
     NON-ACTIVE configuration profile `pii-anonymizer` (each release is a new
     revision of it) for an admin to activate. (The hook travels inside the
     preset, not via a separate registerFeatureHooks call, so activating that
     profile brings the redaction
     settings and hook together.) This standalone preset is a quick-start
     reference; the feature UI's Config Pairing wizard is the primary path for
     wiring redaction onto an admin's existing working configuration profile.

On Delete:
  1. Deletes the copied UI bundle.
  2. Invokes the host's resolver Lambdas for `unregisterFeature`,
     `unregisterFeatureHooks`, and `removeFeatureConfigPreset` (the host
     preserves the preset version if an admin has it active). Failures are
     logged, never block stack delete.

The AppSync transport was removed; the host resolver Lambdas already parse the
AppSync resolver event shape {info:{fieldName}, arguments, identity}, so each
field is dispatched by invoking the appropriate host function directly:
  registerFeature / unregisterFeature        -> <MainStackName>-fp-register-feature
  unregisterFeatureHooks                     -> <MainStackName>-fp-register-feature-hooks
  applyFeatureConfigPreset / removeFeatureConfigPreset
                                             -> <MainStackName>-fp-apply-feature-config-preset

On a host older than the fixed names, each is the ARN of the host's export of
the same function, read with ListExports (``idp_common.cfn.host_functions``).

The Lambda's execution role carries the tag `idp:feature-id=<FEATURE_ID>`
(set in template.yaml) so the main stack's WebUIBucketPolicy allows writes
under `features/<FEATURE_ID>/*` only.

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
import yaml

from idp_common.cfn import custom_resource, host_functions, registration

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

_FEATURE_ID = os.environ["FEATURE_ID"]
_FEATURE_DISPLAY_NAME = os.environ["FEATURE_DISPLAY_NAME"]
_FEATURE_VERSION = os.environ["FEATURE_VERSION"]
_MAIN_STACK_NAME = os.environ["MAIN_STACK_NAME"]
_WEBUI_BUCKET = os.environ["WEBUI_BUCKET"]
_FEATURE_BUCKET = os.environ["FEATURE_BUCKET"]
# Version-FREE base prefix of this extension's artifacts in FEATURE_BUCKET (the
# host's artifacts bucket), e.g. "<prefix>/extensions/<id>". The versioned
# artifacts live under "<base>/<FEATURE_VERSION>/...".
_FEATURE_ARTIFACT_PREFIX = os.environ["FEATURE_ARTIFACT_PREFIX"].rstrip("/")
# The host's install-time functions, resolved when they are called rather than
# imported: the fixed name <MainStackName>-fp-<function>, or on an older host its
# export, read with ListExports (idp_common.cfn.host_functions). An import would
# lock the export and block the host's own upgrade.
_REGISTER_FEATURE_FUNCTION = "register-feature"
_REGISTER_FEATURE_HOOKS_FUNCTION = "register-feature-hooks"
_APPLY_FEATURE_CONFIG_PRESET_FUNCTION = "apply-feature-config-preset"
_FEATURE_API_ENDPOINT = os.environ.get("FEATURE_API_ENDPOINT", "")
# ARN of this feature's preprocessing hook Lambda (template.yaml).
_HOOK_FUNCTION_ARN = os.environ.get("HOOK_FUNCTION_ARN", "")
# Key of the bundled config preset, relative to the versioned artifact prefix.
# Matches feature.yaml -> configPreset.path (the publisher uploads it under
# "<base>/<version>/<configPreset.path>").
_CONFIG_PRESET_RELATIVE_KEY = os.environ.get(
    "CONFIG_PRESET_RELATIVE_KEY", "config-preset/pii-preprocessing.yaml"
)

# Fail fast (with a clear message in CloudWatch) when the publisher's
# `<FEATURE_VERSION_TOKEN>` substitution didn't happen and the env var still
# carries the placeholder. Without this check, we'd build a CopyObject source
# path of `features/<id>/v<FEATURE_VERSION_TOKEN>/ui-bundle.js`, which doesn't
# exist, and surface as an opaque `NoSuchKey` in the
# RegisterFeatureResourceG2 UPDATE_FAILED event.
for _var, _val in (
    ("FEATURE_VERSION", _FEATURE_VERSION),
    ("FEATURE_ARTIFACT_PREFIX", _FEATURE_ARTIFACT_PREFIX),
):
    if not _val or "TOKEN" in _val:
        raise RuntimeError(
            f"{_var} env var is unsubstituted/empty ({_val!r}). The feature "
            f"template still carries a <..._TOKEN> placeholder (or it was wired "
            f"to an empty CFN parameter). Both FEATURE_VERSION and "
            f"FEATURE_ARTIFACT_PREFIX are baked into template.yaml at publish "
            f"time — re-run `idp-feature-cli publish` (third-party) or "
            f"`python publish.py` (bundled) and redeploy. See "
            f"lib/idp_sdk/idp_sdk/_core/publish.py:_upload_sample_feature_artifacts."
        )

_s3 = boto3.client("s3")


def _artifact_prefix() -> str:
    """Versioned source artifact prefix in FEATURE_BUCKET.

    FEATURE_ARTIFACT_PREFIX is the VERSION-FREE base (`<prefix>/extensions/<id>`)
    passed as a CloudFormation parameter. The versioned artifacts the deployer
    reads (ui-bundle.js, config preset) live under `<base>/<FEATURE_VERSION>/`.
    FEATURE_VERSION is baked into the template at publish time (a literal, not a
    parameter), so it can never go stale on a stack Update — which is the whole
    point of this layout: there is no version-bearing CFN parameter to drift.
    """
    return f"{_FEATURE_ARTIFACT_PREFIX}/{_FEATURE_VERSION}"


# ---------------------------------------------------------------------------
# UI bundle copy
# ---------------------------------------------------------------------------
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


# ---------------------------------------------------------------------------
# Feature registration — direct Lambda invoke of the host's resolver Lambdas.
# The AppSync transport was removed; each resolver Lambda already parses the
# AppSync resolver event shape, so we hand it the same event
# {info:{fieldName}, arguments, identity} directly. Each field is routed to the
# host function that owns it.
# ---------------------------------------------------------------------------
_lambda = boto3.client("lambda")


def _host() -> host_functions.HostFunctions:
    """The host's functions, through this module's Lambda client."""
    return host_functions.HostFunctions.shared(_MAIN_STACK_NAME, _lambda)


def _invoke_resolver(
    function: str, field_name: str, arguments: Dict[str, Any]
) -> Dict[str, Any]:
    """Synchronously invoke a host resolver Lambda for a single GraphQL field.

    Builds the AppSync resolver event shape the resolver already understands.
    Raises on a Lambda FunctionError (handler-raised exception).
    """
    payload = {
        "info": {"fieldName": field_name},
        "arguments": arguments,
        "identity": {"username": "feature-install", "groups": ["Admin"]},
    }
    resp = _host().invoke(function, payload)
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
        _REGISTER_FEATURE_FUNCTION,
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
            }
        },
    )


def _unregister() -> None:
    _invoke_resolver(
        _REGISTER_FEATURE_FUNCTION,
        "unregisterFeature",
        {"featureId": _FEATURE_ID, "featureVersion": _FEATURE_VERSION},
    )


def _unregister_hooks() -> None:
    """Best-effort cleanup of any hook a prior build registered into the active
    config version via registerFeatureHooks. Current builds bake the hook into
    the preset instead, so this is only for backward compatibility on delete."""
    _invoke_resolver(
        _REGISTER_FEATURE_HOOKS_FUNCTION,
        "unregisterFeatureHooks",
        {"featureId": _FEATURE_ID, "featureVersion": _FEATURE_VERSION},
    )


def _inject_preprocessing_hook(preset: Dict[str, Any]) -> None:
    """Fill this feature's hook ARN into the preset's `preprocessing` section so
    the hook travels WITH the preset version.

    The host's pipeline-hooks dispatcher reads the hook from the *active* config
    version. Registering separately would target whatever version is active at
    install, orphaning the hook when THIS preset is activated. Baking the ARN
    into the preset keeps the hook + its args together atomically.

    The `preprocessing` section is a SINGLE flat hook: `arn`/`args`/`onError`/
    `enabled` live directly on it (no list). The bundled preset ships that
    section with its args (mode/model/redaction/...) minus the ARN (unknown until
    this stack deploys); we FILL IN the ARN here, preserving everything else.

    Idempotent on Update: only `arn` is (re)set.
    """
    if not _HOOK_FUNCTION_ARN:
        logger.warning(
            "HOOK_FUNCTION_ARN not set — preset will carry no preprocessing "
            "hook; PII redaction will not run for this version."
        )
        return
    pp = preset.get("preprocessing")
    if not isinstance(pp, dict):
        pp = {}
        preset["preprocessing"] = pp
    pp["arn"] = _HOOK_FUNCTION_ARN
    pp.setdefault("enabled", True)
    pp.setdefault("featureId", _FEATURE_ID)
    pp.setdefault("onError", "fail")
    pp.setdefault("args", [])
    logger.info("Filled preprocessing hook ARN %s into the preset", _HOOK_FUNCTION_ARN)


#: Region-name prefix -> {US id: the id callable from that Region}, for the
#: detection models the preset and the Config Pairing wizard offer. The preset
#: ships ``us.`` ids, which an EU Region rejects, and this function, not the host's
#: deploy-time swap, is what writes the preset into the configuration table, so it
#: translates them. The rows are what ``src/lambda/update_configuration``'s
#: ``MODEL_MAPPINGS`` (EU) and ``CA_MODEL_MAPPINGS`` (Canada) produce for the same
#: ids, held equal to them by ``ui-deployer/tests/test_regional_models.py``; the
#: wizard's copy in ``feature-ui/src/ConfigPairingView.tsx`` is held equal to this
#: one by the same file. An id absent from a row is callable there as it is.
_REGIONAL_MODEL_IDS: Dict[str, Dict[str, str]] = {
    "eu-": {
        "us.anthropic.claude-haiku-4-5-20251001-v1:0": (
            "eu.anthropic.claude-haiku-4-5-20251001-v1:0"
        ),
        "us.anthropic.claude-sonnet-5": "eu.anthropic.claude-sonnet-5",
        "us.amazon.nova-lite-v1:0": "eu.amazon.nova-lite-v1:0",
    },
    "ca-": {
        "us.amazon.nova-lite-v1:0": "ca.amazon.nova-lite-v1:0",
    },
}


def _regional_model_id(model_id: str, region: str) -> str:
    """``model_id``, or its equivalent callable from ``region``."""
    for prefix, row in _REGIONAL_MODEL_IDS.items():
        if region.startswith(prefix):
            return row.get(model_id, model_id)
    return model_id


def _translate_preset_models(preset: Dict[str, Any], region: str) -> None:
    """Rewrite the preset's ``model_id`` hook arg for ``region``, in place.

    The bundled preset stays a US preset; only the copy written to this stack's
    configuration table is translated.
    """
    pp = preset.get("preprocessing")
    args = pp.get("args") if isinstance(pp, dict) else None
    if not isinstance(args, list):
        return
    for arg in args:
        if (
            isinstance(arg, dict)
            and arg.get("key") == "model_id"
            and isinstance(arg.get("value"), str)
        ):
            translated = _regional_model_id(arg["value"], region)
            if translated != arg["value"]:
                logger.info(
                    "Preset detection model %s -> %s for %s",
                    arg["value"],
                    translated,
                    region,
                )
                arg["value"] = translated


def _apply_config_preset() -> None:
    """Download the bundled preset, inject this feature's pipeline hook, and
    hand it to the host.

    The publisher uploads the preset at the same relative path it has in the
    feature project (feature.yaml -> configPreset.path), under this version's
    key prefix. The host writes it as a NON-ACTIVE configuration profile — an admin
    activates it from the Configuration UI; installing never silently changes
    the active configuration.

    Before sending, we inject the preprocessing hook into the preset's own
    `preprocessing` section (see _inject_preprocessing_hook) so the hook is part
    of the very version the admin activates — no separate registerFeatureHooks
    call, no orphaned hook.
    """
    # Read from the versioned prefix (<base>/<FEATURE_VERSION>/...); the version
    # comes from the baked FEATURE_VERSION, not a stale-able CFN parameter.
    preset_key = f"{_artifact_prefix()}/{_CONFIG_PRESET_RELATIVE_KEY}"
    logger.info("Fetching config preset s3://%s/%s", _FEATURE_BUCKET, preset_key)
    resp = _s3.get_object(Bucket=_FEATURE_BUCKET, Key=preset_key)
    preset = yaml.safe_load(resp["Body"].read().decode("utf-8"))
    if not isinstance(preset, dict):
        raise RuntimeError(f"Config preset at {preset_key} did not parse to a mapping")
    _inject_preprocessing_hook(preset)
    _translate_preset_models(preset, os.environ.get("AWS_REGION", ""))
    result = _invoke_resolver(
        _APPLY_FEATURE_CONFIG_PRESET_FUNCTION,
        "applyFeatureConfigPreset",
        {
            "input": {
                "featureId": _FEATURE_ID,
                "version": _FEATURE_VERSION,
                "config": json.dumps(preset),
                "description": (
                    f"{_FEATURE_DISPLAY_NAME} preset — preprocessing PII "
                    f"redaction hook + defaults "
                    f"(installed by feature v{_FEATURE_VERSION})"
                ),
            }
        },
    )
    logger.info("applyFeatureConfigPreset: %s", result)


def _remove_config_preset() -> None:
    _invoke_resolver(
        _APPLY_FEATURE_CONFIG_PRESET_FUNCTION,
        "removeFeatureConfigPreset",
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
    # The hook travels inside the preset (see _apply_config_preset), so
    # re-applying the preset is what re-registers it on every Create.
    _apply_config_preset()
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
    # The hook travels inside the preset (see _apply_config_preset), so
    # re-applying the preset is what re-registers it on every Create.
    _apply_config_preset()
    return custom_resource.Updated(reason="OK")


def _uninstall(request: custom_resource.Request) -> str:
    """Remove the bundle and unregister. Never blocks the delete: each failure is
    logged and the next step runs."""
    _delete_bundle()
    for label, fn in (
        ("unregisterFeature", _unregister),
        ("unregisterFeatureHooks", _unregister_hooks),
        ("removeFeatureConfigPreset", _remove_config_preset),
    ):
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
