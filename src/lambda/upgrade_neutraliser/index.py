# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""UpgradeNeutraliserFunction: stops the previous release's custom-resource Deletes.

An upgrade from a release that packaged its functions as zip files replaces every
function, so every custom resource is renamed (``…G2``) or removed, and in
``UPDATE_COMPLETE_CLEANUP_IN_PROGRESS`` CloudFormation sends each **old** custom
resource a Delete that runs the **old** release's code. For many of them that Delete
destroys what the renamed successor has just adopted (the test-set bucket's contents,
issued MCP credentials, the knowledge base's vectors). ``UpgradeNeutraliser``, the
custom resource this function serves, is ordered after every other resource of the
root stack, and nested-stack cleanup waits for the root's, so it runs after the whole
update phase and before any cleanup Delete anywhere in the tree.

Create or Update (forward):

1. walks the tree from the root with ``ListStackResources`` (paginated; never
   ``DescribeStackResources``, which stops at 100), naming each stack by its path of
   nested-stack logical ids (``PATTERNSTACK``; ``""`` for the root);
2. lists the functions whose names start with the root stack's name (every name
   CloudFormation generates for a function of this tree does, and every explicit name
   the templates give one) and reads each one's ``aws:cloudformation:stack-id`` and
   ``aws:cloudformation:logical-id`` tags with ``ListTags``. Lambda's own API is used
   rather than the Resource Groups Tagging API so that a function in a VPC with no
   internet route needs only the Lambda endpoint;
3. selects the **targets**: zip functions of the tree whose ``<path>/<logical id>`` is
   in the ``Targets`` property, which ``scripts/upgrade_neutraliser_targets.py``
   derives from every supported release's templates. A function this release
   declares is an image, so a zip function with a target's identity is an old one;
4. checks every target before changing anything, and refuses, naming each, when one
   cannot be shimmed: a non-Python runtime, five layers already, a code signing
   configuration that enforces signatures, or an encoded handler longer than Lambda's
   128 characters;
5. publishes the shim (``idp_common/cfn/upgrade_shim.py`` as the module
   ``idp_upgrade_shim``, with the ``PassDeleteLogicalIds`` property written beside it)
   as a layer version named
   ``<stack>-idp-upgrade-shim``;
6. for each target, appends the layer and sets the handler to
   ``idp_upgrade_shim.<encoded original>``, waits for ``LastUpdateStatus:
   Successful``, checks that the code is untouched (``CodeSha256`` and ``CodeSize``
   are what they were) and probes the function with ``{"idpUpgradeShimProbe":
   true}``, which the shim answers itself;
7. deletes the layer version (a function that uses a deleted version keeps it);
8. empties the buckets named in ``LegacyCleanup`` (logical ids of root resources the
   upgrade removes), so that cleanup can delete them;
9. deletes ``/aws/codebuild/<project name>`` for each CodeBuild project of the tree
   whose identity is in ``LegacyBuildProjects``, named by the project's physical name
   and only when that name starts with the root stack's. CodeBuild created those
   groups itself, for builds an older release ran without a ``LogsConfig``, so neither
   the upgrade nor a stack delete removes them. The projects still exist at this
   point (cleanup removes them later), and no old Delete starts a build. For a
   project in ``UnscopedBuildProjects`` (a generated name, which the role cannot be
   scoped to) the group's name is only logged, and only once ``DescribeLogGroups``
   shows the group exists; a name it could not check is reported as a candidate
   that was not checked. This step never fails the upgrade: a group it cannot delete
   is logged and reported.

A target that already carries the shim is left as it is, so a re-run is a no-op for
it, and a stack with no zip target (a new stack, or one already upgraded) gets
"nothing to do".

Undo (an Update or Delete in any ``UPDATE_ROLLBACK*`` status, and a stack delete):
removes the shim from every target-identity function in the tree that carries it,
reading the original handler back from the handler string, so it needs no record.
The shim layer is the last one in the list and is removed by ARN prefix, so the other
layers keep their order; the code is never touched, and the undo checks that
``CodeSha256`` is the same afterwards. Each function is retried, and the undo fails
naming any function still shimmed. Leftover shim layer versions are deleted.

The Delete rows follow the custom-resource contract (``idp_common.cfn``): a rollback
Delete of the neutraliser created by this update undoes (``remove_created``), as does
a stack delete (``destroy``); a later release removing the neutraliser keeps
(``update_cleanup`` KEEP), because by then no old function remains. A Create that
fails after shimming some functions says so (``CreateFailed``), so its rollback Delete
undoes them. Under the Terraform bridge there are no CloudFormation Deletes to stop,
and the function does nothing.
"""

from __future__ import annotations

import io
import json
import logging
import os
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from idp_common.cfn import custom_resource
from idp_common.cfn import upgrade_shim as shim

LOG = logging.getLogger()
LOG.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

SHIM_SOURCE_FILE = os.path.abspath(shim.__file__)
LAYER_SUFFIX = "-idp-upgrade-shim"
#: Lambda's limits.
MAX_LAYERS = 5
MAX_HANDLER_CHARACTERS = 128
#: Two old functions carried this explicit name prefix before the stack name.
LEGACY_NAME_PREFIX = "GENAIIDP-"
#: The tag CloudFormation puts on every resource it creates, naming the stack.
STACK_ID_TAG = "aws:cloudformation:stack-id"
#: ``FindFunctionsBy`` values: by the root stack's name (the default), or by the
#: stack-id tag (an extension stack, deployed on its own and never in a VPC).
FIND_BY_NAME = "name-prefix"
FIND_BY_TAG = "stack-id-tag"
WORKERS = int(os.environ.get("NEUTRALISER_WORKERS", "8"))
#: How long one function update may take to settle.
UPDATE_WAIT_SECONDS = 300
UNDO_ATTEMPTS = 3
#: Seconds kept back from the invocation's deadline. Every step after the first
#: function update stops when only this much is left and fails the request itself, so
#: the contract's own deadline answer (which a rollback reads as "made nothing")
#: answers a Create that has shimmed functions only if one AWS call, retries
#: included, outlasts this reserve.
RESERVE_SECONDS = 120
#: The deadline when the invocation's own cannot be read (tests, a direct call).
DEFAULT_BUDGET_SECONDS = 780
RETRYABLE = frozenset(
    {
        "TooManyRequestsException",
        "ThrottlingException",
        "Throttling",
        "ResourceConflictException",
        "ServiceException",
    }
)
SHIM_RUNTIMES = ("python3.",)
#: A nested stack in one of these statuses has no functions left to walk.
GONE = ("DELETE_IN_PROGRESS", "DELETE_COMPLETE")

#: CodeBuild's own log group for a project without a LogsConfig group.
CODEBUILD_LOG_GROUP_PREFIX = "/aws/codebuild/"
BUILD_PROJECT_TYPE = "AWS::CodeBuild::Project"

_CONFIG = Config(retries={"max_attempts": 10, "mode": "standard"})
#: The log-group step is best effort and runs after every function is shimmed, so an
#: unreachable CloudWatch Logs endpoint must cost at most about 80 s per call (4
#: attempts of 5 s to connect and 15 s to read). The deadline is checked before each
#: call (each delete, and each page of an existence check), so that stays inside the
#: 120 s reserve.
_LOGS_CONFIG = Config(
    connect_timeout=5, read_timeout=15, retries={"max_attempts": 3, "mode": "standard"}
)
_CLIENTS: Dict[str, Any] = {}


def aws(service: str, region: str) -> Any:
    key = f"{service}:{region}"
    if key not in _CLIENTS:
        _CLIENTS[key] = boto3.client(service, region_name=region, config=_CONFIG)
    return _CLIENTS[key]


class NeutraliserError(custom_resource.CustomResourceError):
    """A condition the neutraliser refuses on; the message names each cause."""


def call(fn: Callable[..., Any], **kwargs: Any) -> Any:
    """``fn(**kwargs)``, retrying throttling and update conflicts."""
    for attempt in range(12):
        try:
            return fn(**kwargs)
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") not in RETRYABLE:
                raise
            time.sleep(min(0.25 * 2**attempt, 8.0))
    return fn(**kwargs)


# --- the tree ----------------------------------------------------------------------


@dataclass
class Stack:
    path: str
    stack_id: str
    resources: List[Dict[str, Any]]


@dataclass
class Candidate:
    identity: str
    name: str
    config: Dict[str, Any]


@dataclass
class Report:
    targets: List[Dict[str, Any]] = field(default_factory=list)
    skipped: List[Dict[str, str]] = field(default_factory=list)
    refusals: List[str] = field(default_factory=list)
    shimmed: List[Dict[str, Any]] = field(default_factory=list)
    failures: List[str] = field(default_factory=list)
    restored: List[Dict[str, Any]] = field(default_factory=list)
    emptied: Dict[str, int] = field(default_factory=dict)
    #: CodeBuild-created log groups of older releases' build projects
    log_groups_deleted: List[str] = field(default_factory=list)
    #: groups this role may not delete that were seen to exist: delete by hand
    log_groups_left: List[str] = field(default_factory=list)
    #: groups this role may not delete whose existence could not be checked, each
    #: ``<group>: <why>``: candidates, which may not exist
    log_groups_unverified: List[str] = field(default_factory=list)
    log_group_errors: List[str] = field(default_factory=list)
    layer: Optional[str] = None
    seconds: float = 0.0

    def summary(self) -> str:
        parts = []
        if self.shimmed:
            parts.append(f"shimmed {len(self.shimmed)}")
        if self.restored:
            parts.append(f"restored {len(self.restored)}")
        already = [s for s in self.skipped if s.get("why") == "already shimmed"]
        if already:
            parts.append(f"{len(already)} already shimmed")
        if self.emptied:
            parts.append(
                "emptied "
                + ", ".join(
                    f"{k} ({v} versions)" for k, v in sorted(self.emptied.items())
                )
            )
        if self.log_groups_deleted:
            parts.append("deleted " + ", ".join(self.log_groups_deleted))
        if self.log_groups_left:
            parts.append("delete by hand " + ", ".join(self.log_groups_left))
        if self.log_groups_unverified:
            parts.append(
                "delete by hand if it exists (not checked) "
                + "; ".join(self.log_groups_unverified)
            )
        if self.log_group_errors:
            parts.append("could not delete " + "; ".join(self.log_group_errors))
        return "; ".join(parts) or "nothing to do"


def identity(path: str, logical_id: str) -> str:
    return f"{path}/{logical_id}" if path else logical_id


def stack_name_of(stack_id: str) -> str:
    parts = stack_id.split("/")
    return parts[1] if len(parts) > 2 else stack_id


def list_stack_resources(cfn: Any, stack_id: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for page in cfn.get_paginator("list_stack_resources").paginate(StackName=stack_id):
        out.extend(page.get("StackResourceSummaries") or [])
    return out


def walk(cfn: Any, root_id: str) -> List[Stack]:
    """The root and every nested stack below it, each with its path."""
    tree: List[Stack] = []
    pending: List[Tuple[str, str]] = [("", root_id)]
    while pending:
        path, stack_id = pending.pop(0)
        resources = list_stack_resources(cfn, stack_id)
        tree.append(Stack(path, stack_id, resources))
        for resource in resources:
            physical = str(resource.get("PhysicalResourceId") or "")
            if (
                resource.get("ResourceType") == "AWS::CloudFormation::Stack"
                and physical.startswith("arn:")
                and resource.get("ResourceStatus") not in GONE
            ):
                pending.append(
                    (identity(path, resource["LogicalResourceId"]), physical)
                )
    return tree


def name_prefixes(root_name: str) -> Tuple[str, ...]:
    return (f"{root_name}-", f"{LEGACY_NAME_PREFIX}{root_name}-")


def by_name_prefix(
    lam: Any, tree: List[Stack]
) -> List[Tuple[Dict[str, Any], Dict[str, str]]]:
    """``(configuration, tags)`` of the functions named after the root stack."""
    prefixes = name_prefixes(stack_name_of(tree[0].stack_id))
    listed = []
    for page in lam.get_paginator("list_functions").paginate():
        for config in page.get("Functions") or []:
            if str(config.get("FunctionName", "")).startswith(prefixes):
                listed.append(config)

    def tags(config: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, str]]:
        found = call(lam.list_tags, Resource=config["FunctionArn"]).get("Tags") or {}
        return config, found

    with ThreadPoolExecutor(WORKERS) as pool:
        return list(pool.map(tags, listed))


def by_stack_id_tag(
    lam: Any,
    tagging: Any,
    tree: List[Stack],
    keep: Callable[[Dict[str, str]], bool] = lambda _tags: True,
) -> List[Tuple[Dict[str, Any], Dict[str, str]]]:
    """``(configuration, tags)`` of the functions tagged with a stack id of the tree.

    For a stack deployed on its own (an extension), whose name CloudFormation
    shortens in the function names it generates, so that a name prefix finds none of
    them. ``tag:GetResources`` answers with exactly the functions CloudFormation
    tagged for the stack, the previous release's among them until cleanup deletes
    them. Only the functions whose tags ``keep`` accepts are read, because the
    role may read only its targets (measured: reading every tagged function was
    refused). A function it lists that no longer exists is skipped.
    """
    arns: List[Tuple[str, Dict[str, str]]] = []
    for stack in tree:
        paginator = tagging.get_paginator("get_resources")
        for page in paginator.paginate(
            TagFilters=[{"Key": STACK_ID_TAG, "Values": [stack.stack_id]}],
            ResourceTypeFilters=["lambda:function"],
        ):
            for item in page.get("ResourceTagMappingList") or []:
                found = {t["Key"]: t["Value"] for t in item.get("Tags") or []}
                if keep(found):
                    arns.append((item["ResourceARN"], found))

    def configuration(
        item: Tuple[str, Dict[str, str]],
    ) -> Optional[Tuple[Dict[str, Any], Dict[str, str]]]:
        arn, found = item
        try:
            name = arn.split(":function:", 1)[-1].split(":", 1)[0]
            return call(lam.get_function_configuration, FunctionName=name), found
        except ClientError as error:
            if (
                error.response.get("Error", {}).get("Code")
                == "ResourceNotFoundException"
            ):
                return None
            raise

    with ThreadPoolExecutor(WORKERS) as pool:
        return [r for r in pool.map(configuration, arns) if r]


def candidates(
    lam: Any,
    tree: List[Stack],
    wanted: Iterable[str],
    exclude: Iterable[str] = (),
    tagging: Any = None,
) -> List[Candidate]:
    """Functions of the tree whose identity is in ``wanted``, with their configuration.

    Found by the root stack's name (the default), or with ``tagging`` (a Resource
    Groups Tagging API client) by the stack-id tag, for a stack deployed on its own.
    """
    wanted = set(wanted)
    exclude = set(exclude)
    paths = {stack.stack_id: stack.path for stack in tree}
    listed = (
        by_stack_id_tag(
            lam,
            tagging,
            tree,
            keep=lambda found: (
                identity(
                    paths.get(found.get(STACK_ID_TAG, ""), ""),
                    found.get("aws:cloudformation:logical-id", ""),
                )
                in wanted
            ),
        )
        if tagging is not None
        else by_name_prefix(lam, tree)
    )
    out = []
    for config, found in listed:
        path = paths.get(found.get(STACK_ID_TAG, ""))
        logical_id = found.get("aws:cloudformation:logical-id")
        if path is None or not logical_id:
            continue
        ident = identity(path, logical_id)
        if ident in wanted and config["FunctionName"] not in exclude:
            out.append(Candidate(ident, config["FunctionName"], config))
    return sorted(out, key=lambda c: (c.identity, c.name))


def layer_name(stack_id: str) -> str:
    return f"{stack_name_of(stack_id)}{LAYER_SUFFIX}"


def is_shimmed(config: Dict[str, Any]) -> bool:
    return str(config.get("Handler") or "").startswith(f"{shim.MODULE}.")


def shim_layer_marker(stack_id: str) -> str:
    return f":layer:{layer_name(stack_id)}:"


# --- checks --------------------------------------------------------------------------


def code_signing_policy(lam: Any, name: str) -> Optional[str]:
    """The function's ``UntrustedArtifactOnDeployment`` policy, or None without one."""
    try:
        arn = lam.get_function_code_signing_config(FunctionName=name).get(
            "CodeSigningConfigArn"
        )
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") == "ResourceNotFoundException":
            return None
        raise
    if not arn:
        return None
    config = lam.get_code_signing_config(CodeSigningConfigArn=arn)["CodeSigningConfig"]
    return (config.get("CodeSigningPolicies") or {}).get(
        "UntrustedArtifactOnDeployment"
    )


def check(lam: Any, found: List[Candidate], report: Report) -> List[Candidate]:
    """The targets to shim; records skips and refusals in ``report``."""
    targets = []
    for candidate in found:
        config = candidate.config
        name = candidate.name
        if config.get("PackageType", "Zip") != "Zip":
            continue
        if is_shimmed(config):
            report.skipped.append({"name": name, "why": "already shimmed"})
            continue
        runtime = str(config.get("Runtime") or "")
        if not runtime.startswith(SHIM_RUNTIMES):
            # The shim is Python; it cannot run in another runtime. No supported
            # release's custom-resource function is one (a computed premise).
            LOG.warning("not shimming %s: runtime %s", name, runtime or "none")
            report.skipped.append({"name": name, "why": f"runtime {runtime}"})
            continue
        layers = [layer["Arn"] for layer in config.get("Layers") or []]
        if len(layers) >= MAX_LAYERS:
            report.refusals.append(f"{name} already has {len(layers)} layers")
            continue
        handler = str(config.get("Handler") or "")
        encoded = f"{shim.MODULE}.{shim.encode(handler)}"
        if not handler or len(encoded) > MAX_HANDLER_CHARACTERS:
            report.refusals.append(
                f"{name}: the shimmed handler would be {len(encoded)} characters"
            )
            continue
        if code_signing_policy(lam, name) == "Enforce":
            report.refusals.append(
                f"{name} has a code signing configuration that enforces signatures, "
                "so the unsigned shim layer would be refused"
            )
            continue
        targets.append(candidate)
    return targets


# --- the shim ------------------------------------------------------------------------


def shim_zip(pass_ids: Iterable[str]) -> bytes:
    """The layer: the shim module and its pass-through list under ``python/``."""
    with open(SHIM_SOURCE_FILE, "rb") as handle:
        source = handle.read()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in (
            (f"python/{shim.MODULE}.py", source),
            (
                f"python/{shim.FORWARD_LIST_FILE}",
                json.dumps(sorted(set(pass_ids))).encode(),
            ),
        ):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)
    return buffer.getvalue()


def publish_layer(lam: Any, stack_id: str, pass_ids: Iterable[str]) -> Tuple[str, int]:
    response = call(
        lam.publish_layer_version,
        LayerName=layer_name(stack_id),
        Description="IDP upgrade shim: answers the previous release's Deletes",
        Content={"ZipFile": shim_zip(pass_ids)},
        CompatibleRuntimes=["python3.10", "python3.11", "python3.12", "python3.13"],
    )
    return response["LayerVersionArn"], int(response["Version"])


def delete_layer_versions(
    lam: Any, stack_id: str, only: Optional[int] = None
) -> List[int]:
    name = layer_name(stack_id)
    if only is not None:
        call(lam.delete_layer_version, LayerName=name, VersionNumber=only)
        return [only]
    versions = []
    for page in lam.get_paginator("list_layer_versions").paginate(LayerName=name):
        versions.extend(v["Version"] for v in page.get("LayerVersions") or [])
    for version in versions:
        call(lam.delete_layer_version, LayerName=name, VersionNumber=version)
    return versions


def work_deadline(context: Any) -> float:
    """The ``time.monotonic()`` by which the work must have stopped."""
    remaining = getattr(context, "get_remaining_time_in_millis", None)
    seconds = (
        float(remaining()) / 1000.0 if callable(remaining) else DEFAULT_BUDGET_SECONDS
    )
    return time.monotonic() + max(0.0, seconds - RESERVE_SECONDS)


def wait_settled(lam: Any, name: str, until: float = float("inf")) -> Dict[str, Any]:
    deadline = min(time.monotonic() + UPDATE_WAIT_SECONDS, until)
    while True:
        config = call(lam.get_function_configuration, FunctionName=name)
        if config.get("LastUpdateStatus") in ("Successful", "Failed"):
            return config
        if time.monotonic() > deadline:
            return config
        time.sleep(2)


def code_fingerprint(config: Dict[str, Any]) -> Tuple[Any, Any]:
    return config.get("CodeSha256"), config.get("CodeSize")


def shim_one(
    lam: Any, target: Candidate, layer_arn: str, until: float = float("inf")
) -> Dict[str, Any]:
    config = target.config
    handler = str(config["Handler"])
    layers = [layer["Arn"] for layer in config.get("Layers") or []]
    record: Dict[str, Any] = {
        "identity": target.identity,
        "name": target.name,
        "handler": handler,
        "layers": len(layers),
        "codeSha256": config.get("CodeSha256"),
    }
    started = time.monotonic()
    if started > until:
        record["error"] = "not started: the invocation's time ran short"
        return record
    try:
        call(
            lam.update_function_configuration,
            FunctionName=target.name,
            Handler=f"{shim.MODULE}.{shim.encode(handler)}",
            Layers=layers + [layer_arn],
        )
        after = wait_settled(lam, target.name, until)
        record["updateSeconds"] = round(time.monotonic() - started, 1)
        if after.get("LastUpdateStatus") != "Successful":
            record["error"] = (
                f"update {after.get('LastUpdateStatus')}: "
                f"{after.get('LastUpdateStatusReason', '')}"
            )
            return record
        if code_fingerprint(after) != code_fingerprint(config):
            record["error"] = "the function's code changed while it was shimmed"
            return record
        probe = call(
            lam.invoke,
            FunctionName=target.name,
            Payload=json.dumps({shim.PROBE_KEY: True}).encode(),
        )
        answer = probe["Payload"].read().decode("utf-8", "replace")
        if probe.get("FunctionError") or '"idpUpgradeShim": "ok"' not in answer:
            record["error"] = f"probe failed: {answer[:300]}"
    except (ClientError, BotoCoreError) as error:
        record["error"] = f"{type(error).__name__}: {error}"
    return record


def restore_one(lam: Any, name: str, marker: str) -> Optional[Dict[str, Any]]:
    """Remove the shim from ``name`` if it carries it; None if it does not."""
    last_error = ""
    for attempt in range(UNDO_ATTEMPTS):
        config = call(lam.get_function_configuration, FunctionName=name)
        handler = str(config.get("Handler") or "")
        if not is_shimmed(config):
            return None if attempt == 0 else {"name": name, "handler": handler}
        original = shim.decode(handler.split(".", 1)[1])
        layers = [
            layer["Arn"]
            for layer in config.get("Layers") or []
            if marker not in layer["Arn"]
        ]
        try:
            call(
                lam.update_function_configuration,
                FunctionName=name,
                Handler=original,
                Layers=layers,
            )
            after = wait_settled(lam, name)
        except (ClientError, BotoCoreError) as error:
            last_error = f"{type(error).__name__}: {error}"
            continue
        if (
            after.get("Handler") == original
            and after.get("LastUpdateStatus") == "Successful"
        ):
            if code_fingerprint(after) != code_fingerprint(config):
                raise NeutraliserError(f"{name}: the code changed during the restore")
            return {
                "name": name,
                "handler": original,
                "layers": layers,
                "codeSha256": after.get("CodeSha256"),
            }
        last_error = f"update {after.get('LastUpdateStatus')}"
    raise NeutraliserError(f"{name} still carries the upgrade shim: {last_error}")


def out_of_time(until: float) -> None:
    if time.monotonic() > until:
        raise NeutraliserError(
            "the invocation's time ran short; the update rolls back and the "
            "rollback restores every function this run shimmed"
        )


def empty_bucket(s3: Any, bucket: str, until: float = float("inf")) -> int:
    deleted = 0
    for page in s3.get_paginator("list_object_versions").paginate(Bucket=bucket):
        out_of_time(until)
        batch = [
            {"Key": item["Key"], "VersionId": item["VersionId"]}
            for kind in ("Versions", "DeleteMarkers")
            for item in page.get(kind) or []
        ]
        for start in range(0, len(batch), 1000):
            chunk = batch[start : start + 1000]
            s3.delete_objects(Bucket=bucket, Delete={"Objects": chunk, "Quiet": True})
            deleted += len(chunk)
    return deleted


def legacy_cleanup(
    s3: Any,
    root: Stack,
    logical_ids: Iterable[str],
    report: Report,
    until: float = float("inf"),
) -> None:
    wanted = set(logical_ids)
    for resource in root.resources:
        if (
            resource.get("LogicalResourceId") in wanted
            and resource.get("ResourceType") == "AWS::S3::Bucket"
            and resource.get("PhysicalResourceId")
        ):
            bucket = resource["PhysicalResourceId"]
            try:
                report.emptied[resource["LogicalResourceId"]] = empty_bucket(
                    s3, bucket, until
                )
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") != "NoSuchBucket":
                    raise


#: Pages of DescribeLogGroups read for one group before giving up on it. The prefix is
#: the whole group name, so only longer names sharing it come back, and a real
#: account fits in the first page; the bound is there so no reply can loop the read.
DESCRIBE_LOG_GROUPS_MAX_PAGES = 10


def log_group_exists(
    logs: Any, group: str, until: float = float("inf")
) -> Tuple[Optional[bool], str]:
    """``(True or False, "")`` once checked, or ``(None, why)`` when it could not be.

    ``DescribeLogGroups`` with the name as the prefix returns that group and any
    longer name starting with it, so the answer is an exact match among them. The
    deadline is checked before every page, so a slow reply costs one call's
    timeout at most past it, as a delete does.
    """
    token = None
    try:
        for _ in range(DESCRIBE_LOG_GROUPS_MAX_PAGES):
            if time.monotonic() > until:
                return None, "not reached in time"
            kwargs: Dict[str, Any] = {"logGroupNamePrefix": group}
            if token:
                kwargs["nextToken"] = token
            page = logs.describe_log_groups(**kwargs)
            if any(g.get("logGroupName") == group for g in page.get("logGroups") or []):
                return True, ""
            token = page.get("nextToken")
            if not isinstance(token, str) or not token:
                return False, ""
    except (ClientError, BotoCoreError) as error:
        return None, str(error)
    return None, f"more than {DESCRIBE_LOG_GROUPS_MAX_PAGES} pages of log groups"


def report_left_group(
    logs: Any, group: str, report: Report, until: float = float("inf")
) -> None:
    """Report a group this role may not delete, only if it exists (#2796).

    The name is derived from the project's physical name, and the group exists only
    if one of that project's builds wrote to it: a stack built from a development
    commit can carry a project that never did. A group that is not there is left out
    of the report, and one that could not be checked is reported as a candidate,
    saying so, never as a leftover that was seen.
    """
    exists, why = log_group_exists(logs, group, until)
    if exists:
        report.log_groups_left.append(group)
    elif exists is None:
        report.log_groups_unverified.append(f"{group}: {why}")


def legacy_build_log_groups(
    logs: Any,
    tree: List[Stack],
    deletable: Iterable[str],
    unscoped: Iterable[str],
    report: Report,
    until: float = float("inf"),
) -> None:
    """Delete the CodeBuild-created log group of each ``deletable`` build project.

    A project is identified by ``<path>/<logical id>`` in this tree and its group is
    named by the project's physical name, so nothing outside this stack's own older
    projects is named. A group this role may not delete is reported for deleting by
    hand only when it exists (:func:`report_left_group`). Best effort: a failure is
    reported, never raised."""
    deletable = set(deletable)
    unscoped = set(unscoped)
    prefix = stack_name_of(tree[0].stack_id) + "-"
    for stack in tree:
        for resource in stack.resources:
            if resource.get("ResourceType") != BUILD_PROJECT_TYPE:
                continue
            ident = identity(stack.path, str(resource.get("LogicalResourceId") or ""))
            name = str(resource.get("PhysicalResourceId") or "")
            if not name or (ident not in deletable and ident not in unscoped):
                continue
            group = CODEBUILD_LOG_GROUP_PREFIX + name
            if ident in unscoped or not name.startswith(prefix):
                report_left_group(logs, group, report, until)
                continue
            if time.monotonic() > until:
                report.log_group_errors.append(f"{group}: not reached in time")
                continue
            try:
                logs.delete_log_group(logGroupName=group)
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") == (
                    "ResourceNotFoundException"
                ):
                    continue
                report.log_group_errors.append(f"{group}: {error}")
                continue
            except BotoCoreError as error:
                report.log_group_errors.append(f"{group}: {error}")
                continue
            report.log_groups_deleted.append(group)
    if report.log_groups_left or report.log_group_errors:
        LOG.warning(
            "CodeBuild log groups of the previous release to delete by hand: %s",
            ", ".join(
                report.log_groups_left
                + [e.split(":", 1)[0] for e in report.log_group_errors]
            ),
        )
    if report.log_groups_unverified:
        LOG.warning(
            "CodeBuild log groups of the previous release that may exist, to delete "
            "by hand if they do (their existence was not checked): %s",
            "; ".join(report.log_groups_unverified),
        )


# --- the operations ------------------------------------------------------------------


def _list(value: Any) -> List[str]:
    if isinstance(value, str):
        return [item for item in value.split(",") if item]
    return [str(item) for item in value or []]


def _clients(request: custom_resource.Request) -> Tuple[Any, Any, Any]:
    region = custom_resource.region_of(request.event)
    return aws("cloudformation", region), aws("lambda", region), aws("s3", region)


def _logs_client(request: custom_resource.Request) -> Any:
    region = custom_resource.region_of(request.event)
    key = f"logs:{region}"
    if key not in _CLIENTS:
        _CLIENTS[key] = boto3.client("logs", region_name=region, config=_LOGS_CONFIG)
    return _CLIENTS[key]


def _tagging(request: custom_resource.Request) -> Any:
    """The tagging client when ``FindFunctionsBy`` is ``stack-id-tag``, else None."""
    how = str(request.properties.get("FindFunctionsBy") or FIND_BY_NAME)
    if how not in (FIND_BY_NAME, FIND_BY_TAG):
        raise NeutraliserError(
            f"FindFunctionsBy {how!r} is not {FIND_BY_NAME} or {FIND_BY_TAG}"
        )
    if how != FIND_BY_TAG:
        return None
    return aws("resourcegroupstaggingapi", custom_resource.region_of(request.event))


def _self_name(request: custom_resource.Request) -> List[str]:
    name = getattr(request.context, "function_name", None)
    return [name] if name else []


def neutralise(request: custom_resource.Request) -> Report:
    """Shim every old target function. Raises with what it did on any failure."""
    started = time.monotonic()
    report = Report()
    if custom_resource.is_terraform(request.event):
        return report
    props = request.properties
    cfn, lam, s3 = _clients(request)
    tree = walk(cfn, request.stack_id)
    found = candidates(
        lam, tree, _list(props.get("Targets")), _self_name(request), _tagging(request)
    )
    until = work_deadline(request.context)
    targets = check(lam, found, report)
    report.targets = [{"identity": t.identity, "name": t.name} for t in targets]
    if report.refusals:
        raise NeutraliserError(
            "The upgrade cannot neutralise the previous release's custom resources, "
            "so it stops before anything is changed: " + "; ".join(report.refusals)
        )
    if targets:
        layer_arn, version = publish_layer(
            lam, request.stack_id, _list(props.get("PassDeleteLogicalIds"))
        )
        report.layer = layer_arn
        try:
            with ThreadPoolExecutor(WORKERS) as pool:
                records = list(
                    pool.map(lambda t: shim_one(lam, t, layer_arn, until), targets)
                )
        finally:
            delete_layer_versions(lam, request.stack_id, only=version)
        report.shimmed = [r for r in records if "error" not in r]
        report.failures = [
            f"{r['name']}: {r['error']}" for r in records if "error" in r
        ]
        if report.failures:
            raise NeutraliserError(
                "The upgrade could not shim every previous-release function, so it "
                "rolls back and the rollback restores them: "
                + "; ".join(report.failures)
            )
    # Every step after the first function update checks the same deadline, so the
    # request is always answered by this code (a failed Create says what it may have
    # made, and its rollback restores it) rather than by the contract's deadline.
    out_of_time(until)
    legacy_cleanup(s3, tree[0], _list(props.get("LegacyCleanup")), report, until)
    deletable = _list(props.get("LegacyBuildProjects"))
    unscoped = _list(props.get("UnscopedBuildProjects"))
    if deletable or unscoped:
        legacy_build_log_groups(
            _logs_client(request), tree, deletable, unscoped, report, until
        )
    report.seconds = round(time.monotonic() - started, 1)
    return report


def restore(request: custom_resource.Request) -> Report:
    """Remove the shim from every target-identity function in the tree that has it."""
    started = time.monotonic()
    report = Report()
    if custom_resource.is_terraform(request.event):
        return report
    cfn, lam, _ = _clients(request)
    tree = walk(cfn, request.stack_id)
    # A rollback's Update carries the previous properties; the forward run shimmed
    # by the new ones. Undo over both.
    wanted = set(_list(request.properties.get("Targets")))
    wanted |= set(_list(request.old_properties.get("Targets")))
    found = candidates(lam, tree, wanted, _self_name(request), _tagging(request))
    marker = shim_layer_marker(request.stack_id)
    errors = []

    def one(candidate: Candidate) -> Optional[Dict[str, Any]]:
        try:
            return restore_one(lam, candidate.name, marker)
        except NeutraliserError as error:
            errors.append(str(error))
            return None

    with ThreadPoolExecutor(WORKERS) as pool:
        report.restored = [r for r in pool.map(one, found) if r]
    try:
        delete_layer_versions(lam, request.stack_id)
    except ClientError as error:
        errors.append(f"deleting the shim layer versions: {error}")
    report.seconds = round(time.monotonic() - started, 1)
    log_report("restore", report)
    if errors:
        alert_left_shimmed(request, errors)
        raise NeutraliserError("; ".join(errors))
    return report


def alert_left_shimmed(request: custom_resource.Request, errors: List[str]) -> None:
    """Say that functions still carry the shim where an operator will see it.

    CloudFormation reads a rollback Delete's failure as nothing to stop for (the
    contract answers it SUCCESS, and a FAILED one is ignored during rollback cleanup,
    measured), and this function's own log group goes with the rollback. So the
    stack's alerts topic, which mails the AdminEmail address, carries it, and
    ``idp-cli upgrade check`` and ``idp-cli deploy`` refuse until it is removed."""
    LOG.error("upgrade shim left on functions: %s", "; ".join(errors))
    topic = request.properties.get("AlertsTopicArn")
    if not topic:
        return
    stack = request.stack_name or stack_name_of(request.stack_id)
    message = (
        f"The rollback of an upgrade of stack {stack} could not remove the upgrade "
        "shim from every function, so those functions answer their custom "
        "resources' Deletes without acting:\n\n"
        + "\n".join(errors)
        + "\n\nRemove it with: idp-cli upgrade restore-shims --stack-name "
        + stack
    )
    try:
        aws("sns", custom_resource.region_of(request.event)).publish(
            TopicArn=topic,
            Subject=f"IDP upgrade: the shim is still on functions of {stack}"[:100],
            Message=message,
        )
    except (ClientError, BotoCoreError) as error:
        LOG.error("could not publish the alert to %s: %s", topic, error)


def log_report(what: str, report: Report) -> None:
    # The one record of what an upgrade did to the previous release's functions, and
    # CloudFormation shows no reason for a success, so it is logged at WARNING: the
    # stack's LogLevel defaults to WARN, which would otherwise drop it (measured).
    LOG.warning("%s: %s", what, json.dumps(report.__dict__, default=str))


# --- the custom resource -------------------------------------------------------------


def _data(report: Report) -> Dict[str, Any]:
    return {"Shimmed": str(len(report.shimmed)), "Restored": str(len(report.restored))}


def create(request: custom_resource.Request) -> custom_resource.Created:
    try:
        report = neutralise(request)
    except Exception as error:
        # Some functions may be shimmed: say so, so that the rollback Delete undoes.
        raise custom_resource.CreateFailed(str(error)) from error
    log_report("neutralise", report)
    return custom_resource.Created(data=_data(report), reason=report.summary())


def update(request: custom_resource.Request) -> custom_resource.Updated:
    terraform = custom_resource.is_terraform(request.event)
    status = None if terraform else request.status
    if status is None and not terraform:
        # Forward or rollback cannot be told apart, and shimming during a rollback
        # would leave the restored stack's Deletes skipped: do nothing, as the
        # contract does for a status it cannot read.
        return custom_resource.Updated(
            reason="the stack's status cannot be read; nothing done"
        )
    if custom_resource.in_rollback(status):
        # The update after this one failed and CloudFormation is sending the previous
        # properties back: undo whatever the forward Update shimmed.
        report = restore(request)
    else:
        report = neutralise(request)
        log_report("neutralise", report)
    return custom_resource.Updated(data=_data(report), reason=report.summary())


def undo(request: custom_resource.Request) -> str:
    return restore(request).summary()


def handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    LOG.info(
        "request %s %s",
        event.get("RequestType"),
        event.get("LogicalResourceId"),
    )
    return custom_resource.run(
        event,
        context,
        create=create,
        update=update,
        destroy=undo,
        remove_created=undo,
        update_cleanup=custom_resource.DeleteAction.KEEP,
    )
