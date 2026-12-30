# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Pack publish + deploy helpers.

A "pack" is a vertical-product feature (e.g. claims-pack, loans-pack)
shipped with a single-template CFN wrapper that creates a host stack
plus auto-installs the feature stack.

`publish-pack` publishes the feature artifacts by delegating to
``FeaturePublisher`` — the SAME publisher (and therefore the same
``extensions/<id>/`` version-free layout, the same five baked publish-time
tokens, and the same private/`--public` semantics) used by ``publish``.
It then *bakes* the publish bucket + version-free prefix + version into the
wrapper template's parameter defaults and uploads the baked wrapper. The
feature stack reads its artifacts IN PLACE from the publish bucket at deploy
time (via IAM), exactly like a normal ``deploy`` — there is no seller bucket
and no pre-stage copy. The published wrapper URL is shareable as a
Quick-Create URL (which requires ``--public``).

`deploy-pack` reads the published wrapper URL, calls
cloudformation:CreateStack with only the minimum operator inputs
(stack name, admin email).
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional

import boto3
from rich.console import Console

from . import stack_parameters as sp
from .manifest import FeatureManifest, bake_marketplace_identity, load_manifest
from .publisher import FeaturePublisher, refuse_unresolved_template_tokens
from .s3_owner import (
    BucketNotOwnedError,
    bind_expected_bucket_owner,
    default_artifacts_bucket,
    is_forbidden,
)


@dataclass(frozen=True)
class PackPublishResult:
    feature_id: str
    version: str
    artifact_bucket: str
    artifact_prefix: str
    feature_template_url: str
    host_template_url: str
    wrapper_template_url: str
    quick_create_url: str
    deploy_command: str


def _public_https_url(bucket: str, region: str, key: str) -> str:
    return f"https://{bucket}.s3.{region}.amazonaws.com/{key}"


def _bake_wrapper_tokens(
    wrapper_yaml: str,
    *,
    manifest: FeatureManifest,
    artifact_bucket: str,
    artifact_prefix: str,
) -> str:
    """Substitute the publish-time ``<FEATURE_*_TOKEN>`` placeholders in the
    wrapper text, mirroring how FeaturePublisher bakes the SAME tokens into the
    feature template (publisher.py). Lets the wrapper use the version (etc.) in
    places CloudFormation forbids intrinsics — most notably the top-level
    ``Description``. All tokens are OPTIONAL: a placeholder that isn't present
    is simply a no-op, so wrappers that don't use them are unaffected.
    """
    return bake_marketplace_identity(
        wrapper_yaml.replace("<FEATURE_VERSION_TOKEN>", manifest.version)
        .replace("<FEATURE_ARTIFACT_PREFIX_TOKEN>", artifact_prefix)
        .replace("<FEATURE_BUCKET_TOKEN>", artifact_bucket),
        manifest.marketplace,
    )


def _bake_wrapper_defaults(
    wrapper_yaml: str,
    *,
    param_defaults: Dict[str, str],
) -> str:
    """Set Default: <value> on the named parameters in the wrapper YAML.

    We treat the YAML as text rather than parsing/dumping because:
      - CloudFormation YAML uses short-form intrinsics (!Ref, !Sub) which
        most YAML libraries strip or break on round-trip.
      - The change is localized: insert/replace a single Default: line
        per parameter.
    """
    lines = wrapper_yaml.split("\n")
    out: List[str] = []
    i = 0
    in_parameters_block = False
    parameters_indent = -1
    current_param: Optional[str] = None
    current_param_indent = -1
    pending_default_to_set: Dict[str, str] = dict(param_defaults)

    while i < len(lines):
        line = lines[i]
        stripped = line.lstrip()
        indent = len(line) - len(stripped)

        if not in_parameters_block:
            if stripped == "Parameters:":
                in_parameters_block = True
                parameters_indent = indent
            out.append(line)
            i += 1
            continue

        # Inside Parameters block. Detect end-of-block: next top-level key
        # at the same indent as 'Parameters:'.
        if stripped and indent <= parameters_indent and stripped != "Parameters:":
            # Flush remaining defaults: any parameter we never saw, just
            # ignore (the caller may pass keys that don't exist — log only).
            in_parameters_block = False
            current_param = None
            out.append(line)
            i += 1
            continue

        # Detect a new parameter header: 'Name:' line at one indent level
        # deeper than 'Parameters:'.
        if (
            stripped.endswith(":")
            and indent > parameters_indent
            and not stripped.startswith("-")
        ):
            # Could be the parameter header OR a nested key inside the
            # current parameter (e.g. Properties:, AllowedValues:). The
            # parameter header is at exactly parameters_indent + 2 (the
            # CFN convention used in our templates).
            if current_param_indent == -1:
                current_param_indent = indent
            if indent == current_param_indent:
                current_param = stripped[:-1]  # strip trailing colon
            out.append(line)
            i += 1
            continue

        # Inside a parameter; check if this line is `Default: <value>`.
        if current_param and current_param in pending_default_to_set:
            value = pending_default_to_set[current_param]
            if stripped.startswith("Default:"):
                # Replace existing Default in place, preserve indent.
                out.append(" " * indent + f"Default: '{value}'")
                pending_default_to_set.pop(current_param)
                i += 1
                continue

        out.append(line)
        i += 1

    # For any pending parameter, insert a Default line after the parameter
    # header. We didn't catch them in the first pass because they had no
    # existing Default line.
    if pending_default_to_set:
        result = "\n".join(out)
        for param_name, value in pending_default_to_set.items():
            # Match the parameter header line and append "  Default: '<value>'"
            # immediately after it. Use the same indent the wrapper uses
            # (4 spaces nested under Parameters by convention).
            pattern = re.compile(
                rf"^(\s+){re.escape(param_name)}:\s*$",
                re.MULTILINE,
            )

            def _replace(match: re.Match[str]) -> str:
                indent = match.group(1)
                # Property indent = parameter indent + 2 (CFN convention).
                # Our templates indent properties with 6 spaces under a
                # 4-space parameter indent.
                prop_indent = indent + "  "
                return f"{match.group(0)}\n{prop_indent}Default: '{value}'"

            new_result, n = pattern.subn(_replace, result, count=1)
            if n == 0:
                # Parameter not found in wrapper — caller likely passed
                # the wrong featureBucketParam/prefixParam/versionParam name.
                raise ValueError(
                    f"Wrapper template has no parameter named {param_name!r}; "
                    "check feature.yaml `pack.wrapperParameters` keys."
                )
            result = new_result
        return result

    return "\n".join(out)


class PackPublisher:
    """Builds + uploads pack artifacts and the baked wrapper template."""

    def __init__(self, project_dir: Path, console: Optional[Console] = None) -> None:
        self.project_dir = project_dir.resolve()
        self.console = console or Console()

    def _log(self, msg: str) -> None:
        self.console.log(msg)

    def publish(
        self,
        *,
        artifacts_bucket: str,
        artifacts_prefix: str,
        host_template_url: str,
        region: str,
        make_public: bool = False,
        image_request: Any = None,
    ) -> PackPublishResult:
        manifest = load_manifest(self.project_dir)
        if manifest.pack is None:
            raise RuntimeError(
                "feature.yaml has no `pack:` section — this feature is not a "
                "vertical-product pack. Add `pack.wrapperTemplatePath` "
                "pointing at your deploy.yaml."
            )
        wrapper_path = self.project_dir / manifest.pack.wrapperTemplatePath
        if not wrapper_path.is_file():
            raise FileNotFoundError(
                f"Wrapper template {wrapper_path} not found "
                f"(feature.yaml -> pack.wrapperTemplatePath)."
            )

        # FeaturePublisher, handed this client below, binds it to the bucket's
        # owner when the bucket is this account's default artifacts bucket, so
        # the wrapper written with it afterwards carries ExpectedBucketOwner too.
        s3 = boto3.client("s3", region_name=region)
        feature_id = manifest.featureId
        version = manifest.version

        # Version-free artifact base the feature stack reads from (matches
        # FeaturePublisher's `extension_base`): [<prefix>/]extensions/<id>.
        clean_prefix = artifacts_prefix.strip("/")
        feat_prefix = (
            f"{clean_prefix}/extensions/{feature_id}"
            if clean_prefix
            else f"extensions/{feature_id}"
        )

        # 1. Bake artifact-locating defaults into the wrapper template. The
        # wrapper passes these straight to the feature stack (FeatureBucket +
        # version-free prefix + version); the feature stack reads its artifacts
        # in place via IAM — no seller bucket, no anonymous fetch.
        wrapper_yaml = wrapper_path.read_text(encoding="utf-8")
        wp = manifest.pack.wrapperParameters
        defaults = {wp.hostTemplateUrlParam: host_template_url}
        if wp.featureBucketParam:
            defaults[wp.featureBucketParam] = artifacts_bucket
        if wp.prefixParam:
            defaults[wp.prefixParam] = feat_prefix
        if wp.versionParam:
            defaults[wp.versionParam] = version
        # Also bake the publish-time tokens into the wrapper text, the SAME way
        # FeaturePublisher bakes them into the feature template. The wrapper
        # parameter Defaults above cover values referenced via !Ref/!Sub, but
        # CloudFormation forbids intrinsics in a few places (e.g. the top-level
        # `Description`), so a wrapper that wants the version in such a field
        # uses `<FEATURE_VERSION_TOKEN>` and relies on this substitution. Tokens
        # are optional — absent placeholders are simply left untouched.
        baked_wrapper = _bake_wrapper_tokens(
            wrapper_yaml,
            manifest=manifest,
            artifact_bucket=artifacts_bucket,
            artifact_prefix=feat_prefix,
        )
        baked_wrapper = _bake_wrapper_defaults(baked_wrapper, param_defaults=defaults)
        # The token check every template idp-feature-cli uploads gets (the feature
        # template's is in FeaturePublisher), on the wrapper's content: a token
        # left in it would reach the deploy as a literal. Everything the wrapper
        # is baked with is known before the feature is published, so it is baked
        # and checked first, and a refusal uploads nothing.
        refuse_unresolved_template_tokens(
            baked_wrapper, f"{feature_id} {manifest.pack.wrapperTemplatePath}"
        )

        # 2-4. Publish the feature artifacts by DELEGATING to FeaturePublisher.
        #
        # A pack's feature artifacts are published exactly like any other
        # feature: same `extensions/<id>/` version-free layout, the SAME five
        # publish-time tokens baked into the template (VERSION, ARTIFACT_PREFIX,
        # BUCKET, PRODUCT_CODE, LISTING_URL), the same SAM build/package (with
        # captured stderr surfaced on failure), and the same prefix-scoped
        # public-read grant when --public is set. Sharing one publisher is what
        # keeps pack and feature publishing from drifting apart (issue #375). The
        # pack then reads these artifacts IN PLACE from this bucket at deploy
        # time — there is no seller bucket and no pre-stage copy.
        feature_publisher = FeaturePublisher(
            self.project_dir, console=self.console, s3_client=s3
        )
        # validate → build (ui.build steps) → upload, identical to `publish`.
        feat_result = feature_publisher.publish(
            feature_bucket=artifacts_bucket,
            region=region,
            s3_prefix=artifacts_prefix,
            make_public=make_public,
            image_request=image_request,
        )

        feature_template_url = feat_result.template_url
        wrapper_key = f"{feat_prefix}/deploy.yaml"
        # The wrapper sits under the extension's prefix, which FeaturePublisher
        # made anonymously readable through the bucket policy when --public is
        # set (no object ACL, #2980). Without --public it stays private.
        wrapper_extra: Dict[str, str] = {"ContentType": "application/x-yaml"}
        s3.put_object(
            Bucket=artifacts_bucket,
            Key=wrapper_key,
            Body=baked_wrapper.encode("utf-8"),
            **wrapper_extra,
        )
        wrapper_url = _public_https_url(artifacts_bucket, region, wrapper_key)
        self._log(
            f"[green]✓[/green] uploaded wrapper s3://{artifacts_bucket}/{wrapper_key}"
        )

        # 4b. When publishing public (opt-in, cross-account), sanity-check the
        # wrapper is publicly readable. A Quick-Create / cross-account deploy
        # fetches the wrapper template via plain HTTPS — if the object isn't
        # public (account-level S3 Block Public Access overriding the bucket
        # policy, say) the deploy fails late with HTTP 403.
        # Catch that here, before CFN starts spinning up.
        #
        # Without `--public` the artifacts are private (same-account flow):
        # an anonymous HEAD would legitimately 403, so the check is skipped.
        if make_public:
            self._assert_publicly_readable(wrapper_url)
        else:
            self._log(
                "[dim]Artifacts published privately (same-account). Pass "
                "--public to grant anonymous read for cross-account / "
                "Quick-Create pack deploys.[/dim]"
            )

        # 5. Quick-Create URL for one-click deploy via the AWS Console.
        quick_create = (
            f"https://console.aws.amazon.com/cloudformation/home?region={region}"
            f"#/stacks/quickcreate?templateURL={wrapper_url}"
            f"&stackName=idp-{feature_id}"
        )
        deploy_cmd = (
            f"idp-feature-cli deploy-pack --wrapper-url {wrapper_url} "
            f"--stack-name <stack-name> --admin-email <email>"
        )

        return PackPublishResult(
            feature_id=feature_id,
            version=version,
            artifact_bucket=artifacts_bucket,
            artifact_prefix=feat_prefix,
            feature_template_url=feature_template_url,
            host_template_url=host_template_url,
            wrapper_template_url=wrapper_url,
            quick_create_url=quick_create,
            deploy_command=deploy_cmd,
        )

    def _assert_publicly_readable(self, url: str) -> None:
        """Anonymous HEAD the published wrapper to confirm `--public` actually
        made it world-readable, failing fast (before CFN spins up) if not."""
        import urllib.error
        import urllib.request

        try:
            req = urllib.request.Request(url, method="HEAD")
            with urllib.request.urlopen(req, timeout=15) as r:  # nosec B310 - anonymous HEAD of the https artifact this tool just published
                if r.status != 200:
                    raise RuntimeError(f"HTTP {r.status}")
        except urllib.error.HTTPError as exc:
            raise RuntimeError(
                f"Published wrapper at {url} is not publicly reachable "
                f"(HTTP {exc.code}). The object did not become public, which "
                f"usually means account-level S3 Block Public Access is "
                f"overriding the bucket policy. "
                f"Disable BlockPublicPolicy + RestrictPublicBuckets at the "
                f"account level, or pass --bucket-basename pointing at a bucket "
                f"where you control BPA."
            ) from exc
        except Exception as exc:
            raise RuntimeError(
                f"Couldn't HEAD the published wrapper at {url}: {exc}. "
                f"Cross-account pack deploys won't work until this is fixed."
            ) from exc


def deploy_pack(
    *,
    wrapper_url: str,
    stack_name: str,
    admin_email: str,
    region: str,
    extra_parameters: Optional[Dict[str, str]] = None,
    capabilities: Optional[List[str]] = None,
    wait: bool = True,
    console: Optional[Console] = None,
) -> str:
    """Deploy the published wrapper, **create-or-update**. Returns the stack ARN.

    Reads the wrapper template's parameter list and submits values for
    AdminEmail + a sensible default HostStackName (each where the wrapper
    declares it), then ``extra_parameters`` (``--parameters``), which win over
    those two for the same key, as ``--parameters`` wins over the other options
    of ``idp-cli deploy``. A ``--parameters`` key the wrapper does not declare is
    refused before anything is submitted, naming the keys it takes
    (``stack_parameters.check_requested``). On a create every other parameter
    takes its (publish-time-baked) default. On an update every other parameter
    keeps its previous value, except one still at the running wrapper's default
    where the new wrapper's default differs, which takes the new default: that is
    how the publish-baked bucket, prefix and ``FeatureVersion`` move to a
    republished release (``stack_parameters.stack_parameters``).

    Create-if-absent, update-if-present — delegating to
    ``create_or_update_stack`` so ``deploy-pack`` matches the rest of the
    tooling (``deploy``, ``idp-cli deploy``, ``idp-mp-sim deploy``). Re-running
    against an existing wrapper stack performs a CloudFormation **update**
    rather than failing with ``AlreadyExistsException``; a no-op update (no
    changes) is treated as success.

    For pack wrappers whose feature install is a nested
    ``AWS::CloudFormation::Stack`` (e.g. claims-pack's ``CLAIMSFEATUREPACK``),
    an in-place wrapper update with a bumped ``FeatureVersion`` cascades into
    the nested stack and picks up the republished version-pinned artifacts —
    the desired way to push pack changes to an already-deployed wrapper. The
    wrapper's ``HostStack`` custom resource treats ``Update`` as a no-op, so a
    wrapper update won't disturb the running host.
    """
    cons = console or Console()
    cfn = boto3.client("cloudformation", region_name=region)

    # Inspect the wrapper to know what parameters it defines.
    try:
        validation = cfn.validate_template(TemplateURL=wrapper_url)
    except Exception as exc:
        raise RuntimeError(
            f"Failed to validate wrapper at {wrapper_url}: {exc}"
        ) from exc

    declared = sp.validated_parameters(validation)
    # --parameters keys are checked against the wrapper before anything is
    # submitted: an unknown one is refused with the keys the wrapper takes
    # (stack_parameters.check_requested).
    try:
        sp.check_requested(extra_parameters or {}, declared, {})
    except sp.ParameterError as exc:
        raise RuntimeError(f"{exc} (wrapper {wrapper_url})") from None
    # HostStackName is required (no default) on our wrapper. Default to a
    # safe ≤25-char prefix derived from the wrapper stack name, on a create only:
    # an update keeps the name the stack has, which may be one --parameters gave.
    own = {
        "AdminEmail": admin_email,
        "HostStackName": f"{stack_name}-IDPAccelerator"[:25],
    }
    given = {
        **{k: v for k, v in own.items() if k in declared},
        **(extra_parameters or {}),
    }
    submitted = [{"ParameterKey": k, "ParameterValue": v} for k, v in given.items()]

    caps = capabilities or _CAPABILITIES

    return create_or_update_stack(
        cfn=cfn,
        stack_name=stack_name,
        template_url=wrapper_url,
        parameters=submitted,
        capabilities=caps,
        wait=wait,
        console=cons,
        declared_parameters=declared,
        keep_on_update=[]
        if "HostStackName" in (extra_parameters or {})
        else ["HostStackName"],
        # The wrapper's publish-baked defaults (bucket, prefix, FeatureVersion)
        # must move to the release being deployed.
        follow_changed_defaults=True,
    )


def _first_failure_reason(cfn: Any, stack_arn: str) -> Optional[str]:
    """Return the human-readable reason for the failure in the CURRENT stack
    operation. Returns None if no failure event found or the API call errors.

    Scoped to the latest operation (scans newest-first only until the most
    recent "User Initiated" stack event) so a stale failure from a PRIOR
    create/update isn't misreported. Catches two kinds of failure:

      * a resource event with a *_FAILED status, and
      * a SAM/transform failure, which surfaces as a stack-level
        *_IN_PROGRESS event whose reason text contains "failed" (e.g.
        "Transform AWS::Serverless-2016-10-31 failed with: ...") — NOT a
        *_FAILED status, which is why the old check missed it.
    """
    try:
        events = cfn.describe_stack_events(StackName=stack_arn).get("StackEvents") or []
    except Exception:
        return None

    for ev in events:  # newest-first
        status = ev.get("ResourceStatus") or ""
        reason = ev.get("ResourceStatusReason") or ""
        logical = ev.get("LogicalResourceId") or ""

        if status.endswith("FAILED") or "failed" in reason.lower():
            return f"{logical}: {reason}".strip(": ").strip()

        # A create that CloudFormation refused before any resource ran (a
        # permission it needs for the template's transform, for one) records no
        # *_FAILED event: with OnFailure=DELETE the cause is the reason on the
        # stack's own DELETE_IN_PROGRESS event.
        # Only the stack's own event: a nested stack's DELETE_IN_PROGRESS during an
        # update rollback is cleanup, not the cause, and the root stack's event is
        # the one whose PhysicalResourceId is the stack's id.
        if (
            status == "DELETE_IN_PROGRESS"
            and ev.get("ResourceType") == "AWS::CloudFormation::Stack"
            and ev.get("PhysicalResourceId") == stack_arn
            and reason
        ):
            return f"{logical}: {reason}".strip(": ").strip()

        # Boundary: the current operation begins at the most recent
        # "User Initiated" stack-level event. Stop before walking into a
        # previous operation's history.
        if "User Initiated" in reason:
            break
    return None


# A stack in one of these states is a failed CREATE that rolled back; it cannot
# be updated and must be deleted before re-deploying.
_CREATE_FAILED_DELETE_FIRST = {"ROLLBACK_COMPLETE", "ROLLBACK_FAILED"}
_CAPABILITIES = ["CAPABILITY_IAM", "CAPABILITY_NAMED_IAM", "CAPABILITY_AUTO_EXPAND"]


def _describe_one(cfn: Any, stack_name: str) -> Optional[Dict[str, Any]]:
    """Return the single Stack description for `stack_name`, or None if it
    does not exist. Any other error propagates."""
    try:
        return cfn.describe_stacks(StackName=stack_name)["Stacks"][0]
    except Exception as exc:  # botocore ClientError
        msg = str(exc)
        if "does not exist" in msg or "ValidationError" in msg:
            return None
        raise


def _running_template_defaults(cfn: Any, stack_id: str) -> Dict[str, Optional[str]]:
    """The parameter defaults of the template ``stack_id`` runs now, from
    ``GetTemplateSummary``. Refused when they cannot be read: keeping every value
    instead would leave a publish-baked default (a pack's ``FeatureVersion``) at
    the release being replaced, so the update would quietly not upgrade."""
    try:
        summary = cfn.get_template_summary(StackName=stack_id)
    except Exception as exc:  # noqa: BLE001 - botocore ClientError, reported
        raise RuntimeError(
            "Could not read the parameter defaults of the template the stack runs "
            f"({exc}). The update needs cloudformation:GetTemplateSummary on the "
            "stack to tell a publish-baked default from a value someone set; "
            "nothing was changed."
        ) from None
    return {k: v.default for k, v in sp.validated_parameters(summary).items()}


def create_or_update_stack(
    *,
    cfn: Any,
    stack_name: str,
    template_url: str,
    parameters: List[Dict[str, str]],
    wait: bool = True,
    console: Optional[Console] = None,
    capabilities: Optional[List[str]] = None,
    role_arn: Optional[str] = None,
    declared_parameters: Optional[Mapping[str, sp.ParameterSpec]] = None,
    keep_on_update: Iterable[str] = (),
    follow_changed_defaults: bool = False,
) -> str:
    """Create the stack if absent, else update it. Returns the stack ARN.

    ``parameters`` are the values to submit. On an update every other parameter
    the stack has keeps its previous value (``UsePreviousValue``), as
    ``idp-cli deploy`` does for the main stack, so an update changes only what it
    is given; a parameter the new template (``declared_parameters``) no longer
    declares is left out. ``keep_on_update`` names given keys that an update does
    not submit when the stack already has them, so they keep their value too.

    ``follow_changed_defaults`` (``deploy-pack``) adds one exception: a parameter
    whose value is still the default of the template the stack runs, where the new
    template's default differs, takes the new default
    (``stack_parameters.stack_parameters``). The running template's defaults are
    read with ``GetTemplateSummary``, and the update is refused if they cannot be.
    The parameters are logged, a NoEcho value as ``(NoEcho, set)``.

    ``role_arn`` is a CloudFormation service role for the stack operation
    (``RoleARN``), as ``idp-cli deploy --role-arn`` passes for the host stack.
    Without it a create acts with the caller's own permissions, and an update of a
    stack already associated with a service role keeps using that role.

    Self-contained (boto3 only — no idp_sdk dependency). Handles the
    "No updates are to be performed" no-op as success, refuses to update a
    stack stuck in a CREATE-failed ROLLBACK_COMPLETE (must be deleted first),
    and surfaces the first failure-event reason on a terminal failure.
    """
    cons = console or Console()
    caps = capabilities or _CAPABILITIES

    existing = _describe_one(cfn, stack_name)
    if existing is not None and existing["StackStatus"] in _CREATE_FAILED_DELETE_FIRST:
        raise RuntimeError(
            f"Stack {stack_name} is in {existing['StackStatus']} (a failed "
            f"CREATE that rolled back). CloudFormation cannot update it — delete "
            f"it first:\n    aws cloudformation delete-stack --stack-name "
            f"{stack_name}\nthen re-run deploy."
        )

    is_update = existing is not None
    given = {
        p["ParameterKey"]: p["ParameterValue"]
        for p in parameters
        if "ParameterValue" in p
    }
    current = sp.current_parameters(existing)
    if current is not None:
        given = {
            k: v for k, v in given.items() if not (k in keep_on_update and k in current)
        }
    previous_defaults = (
        _running_template_defaults(cfn, existing["StackId"])
        if follow_changed_defaults
        and existing is not None
        and declared_parameters is not None
        else None
    )
    parameters = sp.stack_parameters(
        given,
        declared=declared_parameters,
        current=current,
        previous_defaults=previous_defaults,
    )
    no_echo = sp.no_echo_keys(declared_parameters)
    try:
        if is_update:
            cons.log(f"▸ Updating stack {stack_name}")
            for line in sp.describe(parameters, no_echo):
                cons.log(f"    {line}")
            for line in sp.followed_defaults(parameters, current, declared_parameters):
                cons.log(f"    {line}")
            resp = cfn.update_stack(
                StackName=stack_name,
                TemplateURL=template_url,
                Parameters=parameters,
                Capabilities=caps,
                **({"RoleARN": role_arn} if role_arn else {}),
            )
            stack_arn = resp["StackId"]
        else:
            cons.log(f"▸ Creating stack {stack_name}")
            for line in sp.describe(parameters, no_echo):
                cons.log(f"    {line}")
            resp = cfn.create_stack(
                StackName=stack_name,
                TemplateURL=template_url,
                Parameters=parameters,
                Capabilities=caps,
                OnFailure="DELETE",
                **({"RoleARN": role_arn} if role_arn else {}),
            )
            stack_arn = resp["StackId"]
    except Exception as exc:  # botocore ClientError
        msg = str(exc)
        if "No updates are to be performed" in msg:
            cons.log("[green]✓[/green] No changes — stack already up to date")
            return existing["StackId"] if existing else stack_name
        raise RuntimeError(
            f"{'Update' if is_update else 'Create'} failed: {exc}"
        ) from exc

    if not wait:
        return stack_arn

    success_status = "UPDATE_COMPLETE" if is_update else "CREATE_COMPLETE"
    cons.log(f"▸ Waiting for {success_status}…")
    deadline = time.time() + 60 * 60
    last_status: Optional[str] = None
    while time.time() < deadline:
        # Use the StackId (full ARN) — it stays valid even after a failed
        # create with OnFailure=DELETE tears the named stack down.
        desc = _describe_one(cfn, stack_arn)
        if desc is None:
            raise RuntimeError(
                f"Stack {stack_name} is no longer known to CloudFormation by its "
                f"id {stack_arn} (its history expired, or the region or account "
                f"changed). Last observed status was {last_status!r}. Check the "
                f"CloudFormation Console."
            )
        status = desc["StackStatus"]
        last_status = status
        # Described by its StackId, a stack that OnFailure=DELETE tore down does
        # not stop existing: CloudFormation answers DELETE_IN_PROGRESS and then
        # DELETE_COMPLETE for as long as it keeps the stack's history. A create
        # never passes through either, so either one means it failed.
        if not is_update and status.startswith("DELETE_"):
            reason = _first_failure_reason(cfn, stack_arn)
            detail = f": {reason}" if reason else ""
            raise RuntimeError(
                f"Stack {stack_name} failed to create and was deleted "
                f"(OnFailure=DELETE; status {status}){detail}"
            )
        if status == success_status or status in (
            "CREATE_COMPLETE",
            "UPDATE_COMPLETE",
        ):
            cons.log(f"[green]✓[/green] Stack {status}")
            return stack_arn
        if status.endswith(("FAILED", "ROLLBACK_COMPLETE")):
            reason = _first_failure_reason(cfn, stack_arn)
            detail = f": {reason}" if reason else ""
            raise RuntimeError(f"Stack {stack_name} settled in {status}{detail}")
        time.sleep(15)
    raise RuntimeError(f"Timed out waiting for stack {stack_name}")


# Public-read bucket-policy prefix for this account's DEFAULT artifacts bucket
# (applied by ensure_artifacts_bucket on --public): the host accelerator that
# publish_host_accelerator (`idp-cli publish`) writes under `host/...`. An
# extension's own artifacts are not covered here: every --public feature or pack
# publish grants read on its own `[<prefix>/]extensions/<featureId>/` prefix and
# nothing wider (grant_public_read_on_prefix, #2980), so publishing one extension
# never makes another one in the same bucket public.
_PACK_PUBLIC_PREFIXES = ("host/",)

#: Sid prefix of the per-extension public-read statements; the rest of the Sid is
#: a hash of the prefix, so each published prefix has its own statement.
_PREFIX_PUBLIC_READ_SID = "IdpPublicRead"

# Sid of the deny-non-TLS statement every IDP-created bucket carries (the
# CloudFormation-managed buckets in template.yaml use the same Sid).
_ENFORCE_SSL_SID = "EnforceSSLOnly"


def _partition(region: str) -> str:
    """ARN partition for ``region`` — mirrors ``arn:${AWS::Partition}:`` in the
    templates so GovCloud/China buckets get correct ARNs."""
    try:
        return boto3.Session().get_partition_for_region(region)
    except Exception:
        if region.startswith("us-gov-"):
            return "aws-us-gov"
        if region.startswith("cn-"):
            return "aws-cn"
        return "aws"


def _partition_for_client(client: Any) -> str:
    """ARN partition for the region ``client`` was built for.

    Answered from botocore's bundled endpoint data, so it costs no API call and
    needs no IAM permission. The alternative — reading the partition out of a
    ``sts:GetCallerIdentity`` caller ARN — has to reach the network to learn
    something the region already determines, and a caller who cannot reach STS
    (no credentials, no egress, or the permission denied) gets the commercial
    partition by default, which is wrong in exactly the two partitions where the
    answer is not ``aws``.

    ``client`` may be any object with a botocore ``meta``; one without is treated
    as region-unknown and falls through to ``_partition``'s own default.
    """
    region = getattr(getattr(client, "meta", None), "region_name", None) or ""
    return _partition(region)


def _enforce_ssl_statement(bucket: str, region: str) -> Dict[str, Any]:
    """Deny every principal all S3 actions on ``bucket`` over plain HTTP."""
    bucket_arn = f"arn:{_partition(region)}:s3:::{bucket}"
    return {
        "Sid": _ENFORCE_SSL_SID,
        "Effect": "Deny",
        "Principal": "*",
        "Action": "s3:*",
        "Resource": [bucket_arn, f"{bucket_arn}/*"],
        "Condition": {"Bool": {"aws:SecureTransport": "false"}},
    }


def _statement_list(policy: Optional[Dict[str, Any]]) -> List[Any]:
    """Return ``policy``'s statements as a list, whatever form they took.

    The IAM grammar allows ``Statement`` to be **either** a single statement
    object **or** an array of them ("The Statement element can contain a single
    statement or an array of individual statements" —
    https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_elements_statement.html).
    Iterating the single-object form directly would yield its *keys*, silently
    replacing an operator's statement with the strings ``"Sid"``, ``"Effect"``,
    … — so normalize before touching it.

    Kept in sync with ``idp_sdk._core.s3_security.statement_list``; this module
    is deliberately self-contained (boto3 only, no idp_sdk dependency), so the
    logic is duplicated rather than imported. Fix both copies together.
    """
    if not policy:
        return []
    raw = policy.get("Statement", [])
    if isinstance(raw, dict):
        return [raw]
    if isinstance(raw, list):
        return list(raw)
    raise ValueError(
        f"Unsupported S3 bucket-policy Statement type {type(raw).__name__!r}: "
        f"expected an object or a list of objects."
    )


def apply_enforce_ssl_only(
    s3: Any,
    bucket: str,
    region: str,
    *,
    console: Optional[Console] = None,
    raise_on_error: bool = True,
) -> bool:
    """Add (or refresh) the ``EnforceSSLOnly`` statement on ``bucket``'s policy.

    Strictly additive: any other statement (including the opt-in
    ``PackPublicArtifactsRead`` grant) is preserved, and re-running is
    idempotent. Unlike Block Public Access — which we never touch on a bucket
    we didn't create — this only ever *tightens* access, so it's safe to apply
    to a pre-existing bucket.

    Returns True when the statement is in place. With ``raise_on_error=False``
    a failure logs a warning and returns False, for the pre-existing-bucket
    case where the operator may own the bucket policy.
    """
    cons = console or Console()
    try:
        try:
            existing = json.loads(s3.get_bucket_policy(Bucket=bucket)["Policy"])
        except Exception as exc:
            if "NoSuchBucketPolicy" not in str(exc):
                raise
            existing = None

        desired = _enforce_ssl_statement(bucket, region)
        if existing:
            statements = [
                s
                for s in _statement_list(existing)
                if not (isinstance(s, dict) and s.get("Sid") == _ENFORCE_SSL_SID)
            ]
            statements.append(desired)
            merged = {
                "Version": existing.get("Version", "2012-10-17"),
                "Statement": statements,
            }
        else:
            merged = {"Version": "2012-10-17", "Statement": [desired]}

        if merged != existing:
            s3.put_bucket_policy(Bucket=bucket, Policy=json.dumps(merged))
            cons.log(f"[green]✓[/green] applied {_ENFORCE_SSL_SID} policy to {bucket}")
        return True
    except Exception as exc:
        message = (
            f"Could not apply the {_ENFORCE_SSL_SID} bucket policy to {bucket!r}: "
            f"{exc}. This policy denies non-TLS requests to the bucket; add it "
            f"manually if your account restricts s3:PutBucketPolicy."
        )
        if raise_on_error:
            raise RuntimeError(message) from exc
        cons.log(f"[yellow]⚠ {message}[/yellow]")
        return False


def _pack_public_bucket_policy(bucket: str, partition: str = "aws") -> Dict[str, Any]:
    """Bucket policy granting `s3:GetObject` to anyone on ``host/*``, where
    ``publish_host_accelerator`` writes the host accelerator that a cross-account
    pack deploy fetches over plain HTTPS.

    Applied by ``ensure_artifacts_bucket`` to this account's default artifacts
    bucket when ``--public`` is passed. Extension artifacts get their own
    per-prefix statement instead (:func:`grant_public_read_on_prefix`); no
    object ACL is used, because buckets created with S3's default Object
    Ownership (``BucketOwnerEnforced``) refuse them.
    """
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "PackPublicArtifactsRead",
                "Effect": "Allow",
                "Principal": "*",
                "Action": "s3:GetObject",
                # Partition-aware: a hardcoded arn:aws: S3 resource matches
                # nothing in aws-us-gov / aws-cn, so the policy would grant no
                # access there while appearing to apply.
                "Resource": [
                    f"arn:{partition}:s3:::{bucket}/{p}*" for p in _PACK_PUBLIC_PREFIXES
                ],
            }
        ],
    }


def ensure_artifacts_bucket(
    *,
    region: str,
    console: Optional[Console] = None,
    make_public: bool = False,
    bucket: Optional[str] = None,
    s3_client: Any = None,
) -> str:
    """Resolve the artifacts bucket, creating it if missing, and return its name.

    Without ``bucket`` the name is this account's default artifacts bucket,
    ``idp-accelerator-artifacts-<account>-<region>`` (the name
    `idp-cli deploy --from-code` uses, so both flows can share it), and an
    existing bucket of that name counts only if this account owns it: every
    request carries ``ExpectedBucketOwner``.

    With ``bucket`` (an explicit ``--bucket-basename`` already resolved to its
    full name), that bucket is created if missing, with the same settings a new
    default bucket gets, and an existing one is used exactly as it is: no owner
    check (an explicit bucket may be shared from another account), and its
    policy and Block Public Access settings are left alone. Every publish step
    that writes to the bucket, including the remote arm64 builder's input
    staging, runs after this (:meth:`FeaturePublisher.publish` calls it before
    its first write), so a publish to a new bucket name does not fail with
    ``NoSuchBucket`` part-way through (#2885). ``s3_client`` is the client to
    use; one is created for ``region`` when omitted.

    Security model (matches `idp-cli publish`): **private by default**.

      * Without ``make_public`` (the default), a bucket this call creates gets
        all four S3 Block Public Access (BPA) settings on. A bucket that already
        exists keeps its BPA settings: they are never weakened, so a manual
        security remediation cannot be reverted by a publish run.
      * The ``EnforceSSLOnly`` bucket-policy statement (deny every S3 action when
        ``aws:SecureTransport`` is false) is applied to a bucket this call
        creates, and, best effort, to an existing default bucket. An existing
        explicit ``bucket`` is used as it is, with no policy change.
      * With ``make_public=True`` (``--public``), a bucket this call creates
        gets ``BlockPublicAcls`` and ``IgnorePublicAcls`` on and
        ``BlockPublicPolicy`` and ``RestrictPublicBuckets`` off, which is what a
        public bucket policy needs; nothing is granted here. The default bucket
        also gets the ``host/*`` read statement of
        :func:`apply_public_artifacts_policy` (and its BPA relaxed the same way
        if it already existed). The extension's own artifacts are made readable
        by the publish itself, with a statement scoped to its
        ``[<prefix>/]extensions/<featureId>/`` prefix
        (:func:`grant_public_read_on_prefix`), never by object ACLs, which
        buckets created with S3's default Object Ownership
        (``BucketOwnerEnforced``) refuse (#2980).
    """
    cons = console or Console()
    s3 = s3_client or boto3.client("s3", region_name=region)
    explicit = bucket is not None
    account_id: Optional[str] = None
    if bucket is None:
        sts = boto3.client("sts", region_name=region)
        account_id = sts.get_caller_identity()["Account"]
        bucket = default_artifacts_bucket(account_id, region)
        # The name is this account's, but a bucket that already exists counts
        # only if this account owns it: every request below carries
        # ExpectedBucketOwner.
        bind_expected_bucket_owner(s3, bucket, account_id)
    bucket_created = False
    try:
        if account_id:
            s3.head_bucket(Bucket=bucket, ExpectedBucketOwner=account_id)
        else:
            s3.head_bucket(Bucket=bucket)
        cons.log(
            f"[green]✓[/green] using existing artifacts bucket [bold]{bucket}[/bold]"
        )
        if explicit:
            return bucket
    except Exception as exc:
        msg = str(exc)
        if account_id and is_forbidden(exc):
            # Never fall back to another bucket name: publishing stops here.
            raise BucketNotOwnedError(bucket, account_id) from exc
        if explicit and is_forbidden(exc):
            # An explicit bucket that exists but cannot be listed by this
            # identity, such as one shared from another account: used as it
            # always was, with the later writes as the test of access.
            cons.log(
                f"[dim]Artifacts bucket {bucket} exists but HeadBucket was "
                "denied; using it as given.[/dim]"
            )
            return bucket
        if "404" in msg or "NoSuchBucket" in msg or "Not Found" in msg:
            cons.log(f"[yellow]▸ creating artifacts bucket {bucket}[/yellow]")
            try:
                if region == "us-east-1":
                    s3.create_bucket(Bucket=bucket)
                else:
                    s3.create_bucket(
                        Bucket=bucket,
                        CreateBucketConfiguration={"LocationConstraint": region},
                    )
                bucket_created = True
            except Exception as create_exc:
                raise RuntimeError(
                    f"Failed to create artifacts bucket {bucket!r}: {create_exc}"
                ) from create_exc
        else:
            raise RuntimeError(
                f"Cannot access artifacts bucket {bucket!r}: {exc}"
            ) from exc

    # Deny non-TLS access. Additive, so safe on a pre-existing bucket too —
    # but only fatal when we created the bucket (and therefore own its policy).
    apply_enforce_ssl_only(
        s3, bucket, region, console=cons, raise_on_error=bucket_created
    )

    if explicit:
        # Reached only for a bucket this call just created. Its policy holds
        # nothing but EnforceSSLOnly, so allowing a public policy grants nothing
        # by itself; the publish adds the one statement for its own prefix.
        _put_new_bucket_public_access_block(
            s3, bucket, allow_public_policy=make_public, console=cons
        )
        return bucket

    if not make_public:
        # Secure by default. Never weaken Block Public Access on a bucket
        # we didn't just create — that would silently revert any manual
        # security remediation an operator applied.
        if bucket_created:
            _put_new_bucket_public_access_block(
                s3, bucket, allow_public_policy=False, console=cons
            )
        else:
            cons.log(
                "[dim]Block Public Access settings left unchanged on existing "
                "bucket (private same-account deploy). Pass --public to "
                "share artifacts for cross-account pack deploys.[/dim]"
            )
        return bucket

    # ---- make_public=True: opt-in public artifacts (cross-account) ----
    apply_public_artifacts_policy(s3, bucket, console=cons)
    return bucket


def _put_new_bucket_public_access_block(
    s3: Any, bucket: str, *, allow_public_policy: bool, console: Console
) -> None:
    """Block Public Access for a bucket this tool has just created: all four
    settings on, or, for ``--public``, the two ACL settings on and the two
    public-policy settings off, so the publish's own prefix-scoped statement can
    take effect. Object ACLs stay blocked either way."""
    pab = {
        "BlockPublicAcls": True,
        "IgnorePublicAcls": True,
        "BlockPublicPolicy": not allow_public_policy,
        "RestrictPublicBuckets": not allow_public_policy,
    }
    try:
        s3.put_public_access_block(Bucket=bucket, PublicAccessBlockConfiguration=pab)
    except Exception as exc:
        raise RuntimeError(
            f"Couldn't set Block Public Access on new bucket {bucket}: {exc}"
        ) from exc
    if allow_public_policy:
        console.log(
            "[green]✓[/green] new artifacts bucket allows a public bucket policy "
            "(--public); object ACLs stay blocked"
        )
    else:
        console.log(
            "[green]✓[/green] enabled S3 Block Public Access on new artifacts bucket"
        )


def public_read_sid(prefix: str) -> str:
    """The Sid of the public-read statement for ``prefix``, a published prefix or
    one object key (the two share this namespace): one per prefix or key, so a
    re-publish replaces its own statement and leaves every other one alone."""
    import hashlib

    clean = prefix.strip("/")
    return _PREFIX_PUBLIC_READ_SID + hashlib.sha256(clean.encode()).hexdigest()[:16]


def grant_public_read_on_prefix(
    s3: Any,
    bucket: str,
    prefix: str,
    *,
    console: Optional[Console] = None,
    already_uploaded: bool = False,
) -> None:
    """Grant anonymous ``s3:GetObject`` on ``s3://bucket/<prefix>/*`` and nothing
    wider, through the bucket policy (#2980).

    This is what ``--public`` does for an extension: a buyer account's
    CloudFormation, its ``ImageBootstrap`` and Lambda fetch the template, image
    layout and code zips over plain HTTPS. No object ACL is involved, so it works
    on buckets with S3's default Object Ownership (``BucketOwnerEnforced``).

    Block Public Access is never changed here. A bucket whose
    ``BlockPublicPolicy`` or ``RestrictPublicBuckets`` is on (one named with
    ``--bucket-basename`` that already existed, typically) is refused before
    anything is written, naming the settings, because turning them off would also
    give effect to any other public statement the bucket's policy holds. The
    statement is identified by :func:`public_read_sid`, so a re-publish replaces
    only its own and every other statement is kept as it is.

    ``already_uploaded`` is for a caller that grants after writing (the host
    accelerator, which ``idp-cli publish`` uploads first): the refusal then says
    the artifacts are in the bucket but not public, rather than that nothing was
    uploaded.

    Raises ``ValueError`` for an empty or wildcard prefix and ``RuntimeError``
    when the grant cannot be made.
    """
    cons = console or Console()
    clean = prefix.strip("/")
    if not clean or any(ch in clean for ch in "*?"):
        # A bare bucket-wide grant is exactly what this function exists to avoid.
        raise ValueError(
            f"refusing a public-read grant on prefix {prefix!r}: it must name one "
            "published prefix, with no wildcard"
        )
    _put_public_read_statements(
        s3,
        bucket,
        grants=[(public_read_sid(clean), f"{clean}/*")],
        what=f"{clean}/",
        outcome=(
            f"The artifacts under {clean}/ are uploaded but not public; grant read "
            "and publish again, or delete them."
            if already_uploaded
            else "Nothing was uploaded."
        ),
        # A caller that uploads first (the host accelerator, through `idp-cli
        # publish`) cannot be helped by a new --bucket-basename: that command
        # creates the bucket with Block Public Access on. The default artifacts
        # bucket, which --public sets up, is the alternative there.
        elsewhere=(
            "omit --bucket-basename to use this account's default artifacts "
            "bucket, which --public sets up"
            if already_uploaded
            else "publish to a new --bucket-basename (created ready for --public)"
        ),
        console=cons,
    )


def grant_public_read_on_objects(
    s3: Any,
    bucket: str,
    keys: List[str],
    *,
    console: Optional[Console] = None,
    requested_by: str = "seller-service publish-endpoint",
    opt_out: str = "pass --private",
) -> None:
    """Grant anonymous ``s3:GetObject`` on each object ``s3://bucket/<key>`` of
    ``keys`` and nothing wider, through the bucket policy, before the objects are
    written (#3059). One statement per key, all written in a single policy update:
    a bucket policy read straight after a write may not show it yet, so one
    read-modify-write per key could write back a policy without the previous
    key's statement.

    The same rules as :func:`grant_public_read_on_prefix`: no object ACL, so it
    works on buckets with ``BucketOwnerEnforced`` Object Ownership; Block Public
    Access is never changed, and a bucket whose ``BlockPublicPolicy`` or
    ``RestrictPublicBuckets`` is on is refused before anything is written; the
    statement's Sid is :func:`public_read_sid` of its key, so a re-publish
    replaces only its own statements. Used for the activation pointers
    ``seller-service publish-endpoint`` writes, which is public while the
    extension's other artifacts beside it may not be.

    Raises ``ValueError`` for no keys, an empty key, a key ending in ``/`` or one
    holding a wildcard, and ``RuntimeError`` when the grant cannot be made.
    """
    cleaned = []
    for key in keys:
        clean = key.lstrip("/")
        if not clean or clean.endswith("/") or any(ch in clean for ch in "*?"):
            raise ValueError(
                f"refusing a public-read grant on object {key!r}: it must name one "
                "object, with no wildcard"
            )
        if clean not in cleaned:
            cleaned.append(clean)
    if not cleaned:
        raise ValueError("refusing a public-read grant that names no object")
    _put_public_read_statements(
        s3,
        bucket,
        grants=[(public_read_sid(clean), clean) for clean in cleaned],
        what=", ".join(cleaned),
        outcome="Nothing was written.",
        elsewhere="publish to a bucket that allows a public policy",
        console=console or Console(),
        requested_by=requested_by,
        opt_out=opt_out,
    )


def revoke_public_read_on_objects(
    s3: Any, bucket: str, keys: List[str], *, console: Optional[Console] = None
) -> List[str]:
    """Remove the statements :func:`grant_public_read_on_objects` added for
    ``keys``, and nothing else; returns the Sids removed.

    An object ACL used to carry the grant, so rewriting the object without one
    made it private again. The grant now lives in the bucket policy, which a
    rewrite does not touch, so a caller that wants the object private removes its
    statement explicitly. A policy left with no statement is deleted. A wider
    statement that also covers a key (an extension's ``--public`` prefix grant)
    is left as it is. Each removed statement is printed, because this edits a
    policy the operator may also maintain. Like every policy edit here it is a
    read-modify-write: a change another writer makes to the policy between the
    read and the write is lost, as S3 offers no conditional policy write. Raises
    ``RuntimeError`` when the policy cannot be read or written.
    """
    sids = {public_read_sid(key.lstrip("/")) for key in keys}
    try:
        try:
            existing = json.loads(s3.get_bucket_policy(Bucket=bucket)["Policy"])
        except Exception as exc:
            if "NoSuchBucketPolicy" not in str(exc):
                raise
            return []
        statements = _statement_list(existing)
        kept = [
            st
            for st in statements
            if not (isinstance(st, dict) and st.get("Sid") in sids)
        ]
        removed = [
            st["Sid"]
            for st in statements
            if isinstance(st, dict) and st.get("Sid") in sids
        ]
        if not removed:
            return []
        if kept:
            s3.put_bucket_policy(
                Bucket=bucket,
                Policy=json.dumps(
                    {
                        "Version": existing.get("Version", "2012-10-17"),
                        "Statement": kept,
                    }
                ),
            )
        else:
            s3.delete_bucket_policy(Bucket=bucket)
    except Exception as exc:
        raise RuntimeError(
            f"Could not remove the public-read statement for "
            f"{', '.join(k.lstrip('/') for k in keys)} from the policy of "
            f"{bucket!r}: {exc}. Nothing was written."
        ) from exc
    cons = console or Console()
    for sid in removed:
        cons.log(
            f"removed public-read statement {sid} from the policy of {bucket}"
            + ("" if kept else "; the policy held nothing else and was deleted")
        )
    return removed


def _put_public_read_statements(
    s3: Any,
    bucket: str,
    *,
    grants: List[Any],
    what: str,
    outcome: str,
    elsewhere: str,
    console: Console,
    requested_by: str = "--public",
    opt_out: str = "publish without --public",
) -> None:
    """Add (or replace, by Sid) one statement per ``(sid, resource)`` of
    ``grants``, each granting anonymous ``s3:GetObject`` on ``bucket/<resource>``,
    in one policy update, after checking that the bucket's Block Public Access
    lets a public policy take effect. ``what`` names the
    grant in messages; ``outcome``, ``elsewhere`` and ``opt_out`` finish a
    refusal, which opens with ``requested_by``, the option that asked for it."""
    try:
        pab = s3.get_public_access_block(Bucket=bucket)[
            "PublicAccessBlockConfiguration"
        ]
    except Exception as exc:
        if "NoSuchPublicAccessBlockConfiguration" not in str(exc):
            raise RuntimeError(
                f"Could not read Block Public Access on {bucket!r} before granting "
                f"public read on {what}: {exc}"
            ) from exc
        pab = {}
    blocking = [k for k in ("BlockPublicPolicy", "RestrictPublicBuckets") if pab.get(k)]
    if blocking:
        raise RuntimeError(
            f"{requested_by} cannot make s3://{bucket}/{what} readable: the bucket "
            "has "
            f"{' and '.join(blocking)} on, and this tool does not change Block "
            "Public Access on a bucket it did not create, since that would also "
            "give effect to any other public statement in its policy. Turn "
            f"{' and '.join(blocking)} off on {bucket} yourself (the grant this "
            f"publish adds covers only {', '.join(r for _s, r in grants)}), "
            f"{elsewhere}, or {opt_out}. "
            f"{outcome}"
        )
    partition = _partition_for_client(s3)
    new_statements = [
        {
            "Sid": sid,
            "Effect": "Allow",
            "Principal": "*",
            "Action": "s3:GetObject",
            "Resource": f"arn:{partition}:s3:::{bucket}/{resource}",
        }
        for sid, resource in grants
    ]
    new_sids = {st["Sid"] for st in new_statements}
    try:
        try:
            existing = json.loads(s3.get_bucket_policy(Bucket=bucket)["Policy"])
        except Exception as exc:
            if "NoSuchBucketPolicy" not in str(exc):
                raise
            existing = None
        statements = [
            st
            for st in _statement_list(existing)
            if not (isinstance(st, dict) and st.get("Sid") in new_sids)
        ]
        statements.extend(new_statements)
        merged = {
            "Version": (existing or {}).get("Version", "2012-10-17"),
            "Statement": statements,
        }
        if merged != existing:
            s3.put_bucket_policy(Bucket=bucket, Policy=json.dumps(merged))
    except Exception as exc:
        raise RuntimeError(
            f"Could not grant public read on s3://{bucket}/{what} through the "
            f"bucket policy: {exc}. {outcome}"
        ) from exc
    for statement, (_sid, resource) in zip(new_statements, grants):
        console.log(
            f"[green]✓[/green] public read granted on s3://{bucket}/{resource} "
            f"(statement {statement['Sid']})"
        )


def apply_public_artifacts_policy(
    s3: Any, bucket: str, *, console: Optional[Console] = None
) -> None:
    """Relax BlockPublicPolicy/RestrictPublicBuckets on this account's default
    artifacts bucket and add the ``host/*`` public-read statement.

    Opt-in only: ``ensure_artifacts_bucket`` calls it for the default bucket
    when the operator passed ``--public``, so the host accelerator that
    ``publish_host_accelerator`` writes under ``host/`` can be fetched over plain
    HTTPS by a deploying account. Each extension's artifacts get their own
    prefix-scoped statement from the publish (:func:`grant_public_read_on_prefix`).
    A ``PackPublicArtifactsRead`` statement the bucket already holds is kept as
    it is, including one an earlier release wrote with ``extensions/*`` as well:
    narrowing it here would withdraw read access from artifacts already
    published and in use. Same-account/private flows never call this, so a
    bucket's Block Public Access settings are left untouched.

    Raises ``RuntimeError`` with an actionable message if the public policy
    cannot be applied (e.g. account-level S3 Block Public Access).
    """
    cons = console or Console()
    # Allow bucket-level public policy (it stays blocked by default on
    # newly-created buckets; pre-existing buckets may also have block-all).
    # We loudly check the result rather than ignoring failures — a bucket
    # with BlockPublicPolicy=True or RestrictPublicBuckets=True will reject
    # the public-prefix policy and cross-account pack deploys will 403 at
    # download time. Better to fail here with a clear message.
    desired_pab = {
        "BlockPublicAcls": True,
        "IgnorePublicAcls": True,
        "BlockPublicPolicy": False,
        "RestrictPublicBuckets": False,
    }
    try:
        s3.put_public_access_block(
            Bucket=bucket,
            PublicAccessBlockConfiguration=desired_pab,
        )
    except Exception as exc:
        raise RuntimeError(
            f"Couldn't update PublicAccessBlock on {bucket}: {exc}. "
            f"Pack deploys need BlockPublicPolicy=False + "
            f"RestrictPublicBuckets=False so the wrapper can be downloaded "
            f"cross-account. Check account-level S3 Block Public Access settings."
        ) from exc

    # Verify the change took effect (account-level block-public-access can
    # silently override; some IAM policies allow PutPublicAccessBlock but
    # the new state still has both flags True).
    try:
        actual = s3.get_public_access_block(Bucket=bucket)[
            "PublicAccessBlockConfiguration"
        ]
    except Exception:
        actual = {}
    if actual.get("BlockPublicPolicy") or actual.get("RestrictPublicBuckets"):
        raise RuntimeError(
            f"Bucket {bucket} has BlockPublicPolicy={actual.get('BlockPublicPolicy')!r} "
            f"or RestrictPublicBuckets={actual.get('RestrictPublicBuckets')!r} after "
            f"PutPublicAccessBlock — the change didn't stick. This usually means the "
            f"AWS account has account-level S3 Block Public Access enabled. Disable "
            f"those settings on account 's3control put-public-access-block', or pass "
            f"--bucket-basename pointing at a bucket where you control the BPA."
        )

    # Set or merge the public-prefix bucket policy. The partition comes from the
    # region `s3` was built for, the same way `_enforce_ssl_statement` resolves
    # it, so writing a policy needs no second service and no second credential.
    desired = _pack_public_bucket_policy(bucket, _partition_for_client(s3))
    try:
        existing_resp = s3.get_bucket_policy(Bucket=bucket)
        existing = json.loads(existing_resp["Policy"])
        # Normalize first — Statement may legally be a single object, and
        # iterating that would yield its keys rather than the statement.
        existing_stmts = _statement_list(existing)
        # A PackPublicArtifactsRead already there is kept as it is (see the
        # docstring); otherwise the host/* statement is appended.
        merged_stmts = list(existing_stmts)
        if not any(
            isinstance(st, dict) and st.get("Sid") == "PackPublicArtifactsRead"
            for st in existing_stmts
        ):
            merged_stmts.extend(desired["Statement"])
        merged = {"Version": "2012-10-17", "Statement": merged_stmts}
        if merged != existing:
            s3.put_bucket_policy(Bucket=bucket, Policy=json.dumps(merged))
            cons.log(
                "[green]✓[/green] merged public-read policy into existing bucket policy"
            )
    except s3.exceptions.from_code("NoSuchBucketPolicy"):
        s3.put_bucket_policy(Bucket=bucket, Policy=json.dumps(desired))
        cons.log("[green]✓[/green] applied public-read policy to bucket")
    except Exception as exc:
        raise RuntimeError(
            f"Failed to set public-read policy on {bucket!r}: {exc}"
        ) from exc


#: How often, and how far apart, the host accelerator's anonymous read is tried
#: after its prefix grant is written, for the policy to take effect.
_ANONYMOUS_READ_ATTEMPTS = 7
_ANONYMOUS_READ_PAUSE_SECONDS = 5


def publish_host_accelerator(
    *,
    source_dir: Path,
    artifacts_bucket: str,
    artifacts_prefix: str,
    region: str,
    console: Optional[Console] = None,
    make_public: bool = False,
    s3_client: Any = None,
    anonymous_s3_client: Any = None,
    sleep: Any = None,
    third_party_sources: Optional[bool] = None,
) -> str:
    """Run `idp-cli publish` to (re)publish the IDP accelerator artifacts
    under the given bucket/prefix and return the HTTPS URL of idp-main.yaml.

    With ``make_public`` (``deploy-pack --from-code --public``), the prefix is
    then made readable without credentials with
    :func:`grant_public_read_on_prefix` on ``artifacts_prefix`` itself, whatever
    the bucket and prefix, and ``idp-main.yaml`` is requested unsigned to prove
    it; either failing raises ``RuntimeError``. Cross-account pack deploys fetch
    it over plain HTTPS. ``s3_client`` and ``anonymous_s3_client`` default to
    clients for ``region``.

    The caller is expected to have boto3 credentials in the environment.

    Why this lives here rather than inside the host: the host's publish
    flow is the `idp-cli publish` command (the supported successor to the
    now-deprecated `publish.py` script) that operators run once per
    release. This helper just shells out to it when --build
    accelerator|all is requested, so the deploy-pack one-liner can do
    everything end-to-end without changing the host's publish toolchain.
    """
    cons = console or Console()
    if not (source_dir / "publish.py").is_file():
        raise FileNotFoundError(
            f"{source_dir / 'publish.py'} not found — pass --source-dir to "
            f"point at the IDP accelerator repo root."
        )

    # `idp-cli publish --bucket-basename <basename> --prefix <prefix>
    # --region <region>` — region is appended to the basename to form the
    # bucket. We already have the full bucket name, so strip a trailing
    # -<region> if present, else use the full name (idp-cli will look up
    # the bucket by basename + region; if our bucket doesn't follow the
    # convention, the user needs to use a basename-style bucket).
    suffix = f"-{region}"
    bucket_basename = (
        artifacts_bucket[: -len(suffix)]
        if artifacts_bucket.endswith(suffix)
        else artifacts_bucket
    )
    cmd = [
        sys.executable,
        "-m",
        "idp_cli.cli",
        "publish",
        "--source-dir",
        str(source_dir),
        "--bucket-basename",
        bucket_basename,
        "--prefix",
        artifacts_prefix,
        "--region",
        region,
    ]
    if third_party_sources is False:
        # The extension publish's --no-third-party-sources applies to the accelerator
        # publish this runs too (on by default, as for idp-cli publish).
        cmd.append("--no-third-party-sources")
    cons.log(f"▸ Running {' '.join(cmd[2:])}")
    subprocess.run(cmd, cwd=source_dir, check=True)

    # idp-cli publish wrote the main template to <bucket>/<prefix>/idp-main.yaml
    # plus a content-hashed version dir (e.g. 0.5.12.dev4/) holding nested
    # templates + Lambda zips, all under the prefix. With --public that prefix
    # gets its own bucket-policy grant: the default bucket's host/* statement
    # covers neither a named bucket nor another --host-artifacts-prefix, and an
    # object ACL would be refused by a BucketOwnerEnforced bucket (#2980).
    main_key = f"{artifacts_prefix.strip('/')}/idp-main.yaml"
    url = _public_https_url(artifacts_bucket, region, main_key)
    if make_public:
        from .s3_owner import default_bucket_owner

        s3 = s3_client or boto3.client("s3", region_name=region)
        owner = default_bucket_owner(artifacts_bucket, region)
        if owner:
            bind_expected_bucket_owner(s3, artifacts_bucket, owner)
        grant_public_read_on_prefix(
            s3,
            artifacts_bucket,
            artifacts_prefix,
            console=cons,
            already_uploaded=True,
        )
        anon = anonymous_s3_client
        if anon is None:
            from botocore import UNSIGNED
            from botocore.config import Config

            anon = boto3.client(
                "s3", region_name=region, config=Config(signature_version=UNSIGNED)
            )
        # A bucket policy written a moment ago can take a little while to take
        # effect, and nothing else separates the grant from this read on this
        # path, so a refusal is read again for a bounded time before it counts.
        pause = sleep or time.sleep
        last: Optional[Exception] = None
        for attempt in range(_ANONYMOUS_READ_ATTEMPTS):
            try:
                anon.head_object(Bucket=artifacts_bucket, Key=main_key)
                last = None
                break
            except Exception as exc:  # noqa: BLE001 - read again, then reported
                last = exc
                if attempt + 1 < _ANONYMOUS_READ_ATTEMPTS:
                    pause(_ANONYMOUS_READ_PAUSE_SECONDS)
        if last is not None:
            raise RuntimeError(
                f"--public: {url} is not readable without credentials after "
                f"{_ANONYMOUS_READ_ATTEMPTS} tries over about "
                f"{(_ANONYMOUS_READ_ATTEMPTS - 1) * _ANONYMOUS_READ_PAUSE_SECONDS} s "
                f"({last}). The bucket policy grant was written; the usual cause is "
                "account-level S3 Block Public Access overriding it."
            ) from last
    cons.log(f"[green]✓[/green] Host accelerator published: {url}")
    return url
