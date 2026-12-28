# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The pre-flight for an in-place upgrade of a CloudFormation-deployed stack.

An upgrade from a release whose functions were zip files is one ordinary stack
update. What keeps it safe is in the template: the image bootstrap's preflight refuses
while another stack imports an export the release changes, and ``UpgradeNeutraliser``
shims the previous release's functions so that their custom-resource Deletes are
answered without acting, and removes the shim again if the update rolls back. This
module answers, before the update is submitted, the questions whose answer would
otherwise arrive as a failed update minutes or an hour later:

* is the stack in a state an update can start from;
* is the deployed release one an upgrade is supported from (``SUPPORTED_FROM`` on);
* does any stack import an export this release changes (the bootstrap would refuse);
* would the update create or delete more than one global secondary index of a table,
  which DynamoDB refuses within one update (a stack on 0.6.13 or earlier, whose
  ``TrackingTable`` lacks both indexes 0.6.14 and 0.6.17 added);
* does any function of the tree still carry the upgrade shim, which a rollback whose
  undo failed would leave behind (``restore_shims`` removes it);
* can every previous-release function the neutraliser will shim carry the shim (a
  Python runtime, at most four layers, no code signing that enforces signatures).

It reads the tree the way the neutraliser does: ``ListStackResources`` for the root
and every nested stack (never ``DescribeStackResources``, which stops at 100), then
``ListFunctions`` for the names that start with the root stack's name and
``ListTags`` for each one's ``aws:cloudformation:stack-id`` and
``aws:cloudformation:logical-id``. Nothing here changes the stack except
``restore_shims``, which only removes the shim from functions that carry it.
"""

from __future__ import annotations

import re
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from botocore.exceptions import BotoCoreError, ClientError

#: The oldest release an upgrade into this one is supported from.
SUPPORTED_FROM = "0.5.16"
SHIM_MODULE = "idp_upgrade_shim"
SHIM_LAYER_SUFFIX = "-idp-upgrade-shim"
LEGACY_NAME_PREFIX = "GENAIIDP-"
MAX_LAYERS = 5
#: Statuses an update can start from.
STABLE_STATUSES = frozenset(
    {
        "CREATE_COMPLETE",
        "UPDATE_COMPLETE",
        "UPDATE_ROLLBACK_COMPLETE",
        "IMPORT_COMPLETE",
        "IMPORT_ROLLBACK_COMPLETE",
    }
)
NEUTRALISER = "UpgradeNeutraliser"
PREFLIGHT = "ImageBootstrapPreflight"
_VERSION = re.compile(r"\(v(\d+)\.(\d+)\.(\d+)[^)]*\)\s*$")
_STACK_NAME = "${AWS::StackName}"


def parse_version(description: Optional[str]) -> Optional[Tuple[int, int, int]]:
    """The release in a stack's description (``... (v0.6.18)``), or None."""
    match = _VERSION.search(description or "")
    return tuple(int(g) for g in match.groups()) if match else None  # type: ignore[return-value]


def version_text(version: Optional[Tuple[int, ...]]) -> str:
    return ".".join(str(p) for p in version) if version else "unknown"


@dataclass
class TemplateFacts:
    """What the template being deployed says about the upgrade."""

    version: Optional[Tuple[int, int, int]] = None
    changing_exports: List[str] = field(default_factory=list)
    targets: List[str] = field(default_factory=list)
    pass_delete_logical_ids: List[str] = field(default_factory=list)
    has_neutraliser: bool = False
    #: ``identity -> GSI names`` for every DynamoDB table the template (and each nested
    #: template read through ``add_nested_tables``) declares with a literal index list
    table_indexes: Dict[str, List[str]] = field(default_factory=dict)
    #: ``nested stack logical id -> TemplateURL`` for nested stacks with a literal URL
    nested_templates: Dict[str, str] = field(default_factory=dict)


#: DynamoDB creates or deletes at most one global secondary index per UpdateTable
#: call, and CloudFormation makes one call per table update, so an update that adds two
#: to the same table fails at that table ("Cannot perform more than one GSI creation or
#: deletion in a single update") and rolls back.
MAX_GSI_CHANGES = 1
#: For a table whose GSIs arrived over several releases, supported published releases
#: an older stack can update through, oldest first, each with the indexes its template
#: declares. ``TrackingTable`` had none before 0.5.1, gained ``TypeDateIndex`` in 0.5.1,
#: ``TypeDateIndexV2`` in 0.6.14 and ``AttributeLookupIndex`` in 0.6.17 (read from every
#: release's template), so 0.5.16 and 0.6.16 are the steps.
INTERMEDIATE_RELEASES = {
    "TrackingTable": (
        ("0.5.16", frozenset({"TypeDateIndex"})),
        ("0.6.16", frozenset({"TypeDateIndex", "TypeDateIndexV2"})),
    )
}


def intermediate_steps(
    table: str, live: List[str], wanted: List[str]
) -> Optional[List[str]]:
    """The releases to update through, in order, so that no update changes more than one
    index of ``table``, ending with the one to this release; None when there is none."""
    steps: List[str] = []
    current = set(live)
    for release, declared in INTERMEDIATE_RELEASES.get(table.rsplit("/", 1)[-1], ()):
        if not declared <= set(wanted) or declared <= current:
            continue
        if len(declared ^ current) > MAX_GSI_CHANGES:
            return None
        steps.append(release)
        current = set(declared)
    if not steps or len(set(wanted) ^ current) > MAX_GSI_CHANGES:
        return None
    return steps


#: The bucket each Region's published templates are in (the release's CHANGELOG
#: ``Templates`` list); ca-central-1's is not named after the others.
PUBLISHED_BUCKETS = {
    "us-west-2": "aws-ml-blog-us-west-2",
    "us-east-1": "aws-ml-blog-us-east-1",
    "eu-central-1": "aws-ml-blog-eu-central-1",
    "ca-central-1": "aws-bigdata-blog-replica-ca-central-1",
}


#: The oldest release each Region's templates were published for, where that is later
#: than the others' (each release's CHANGELOG ``Templates`` list). 0.5.16, an
#: intermediate step, was never published in ca-central-1.
FIRST_PUBLISHED_IN_REGION = {"ca-central-1": "0.6.12"}


def _release_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split(".")[:3])


def published_template_url(version: str, region: str) -> Optional[str]:
    """The published main template of ``version`` in ``region``, or None where the
    project published none for that release."""
    bucket = PUBLISHED_BUCKETS.get(region)
    if not bucket:
        return None
    first = FIRST_PUBLISHED_IN_REGION.get(region)
    if first and _release_key(version) < _release_key(first):
        return None
    return (
        f"https://s3.{region}.amazonaws.com/{bucket}/artifacts/genai-idp/"
        f"idp-main_{version}.yaml"
    )


def _table_indexes(document: Dict[str, Any], path: str) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    for logical_id, resource in (document.get("Resources") or {}).items():
        if not isinstance(resource, dict):
            continue
        if resource.get("Type") != "AWS::DynamoDB::Table":
            continue
        indexes = (resource.get("Properties") or {}).get("GlobalSecondaryIndexes") or []
        if not isinstance(indexes, list):
            continue  # an intrinsic: what it resolves to is not known here
        names = [i.get("IndexName") for i in indexes if isinstance(i, dict)]
        if all(isinstance(n, str) for n in names):
            out[identity(path, logical_id)] = sorted(names)  # type: ignore[arg-type]
    return out


def add_nested_tables(facts: TemplateFacts, reader: Any) -> List[str]:
    """Add the tables of each nested template; ``reader(url)`` returns its text.

    Returns a note for each nested template that could not be read.
    """
    from idp_sdk._core.cfn_yaml import load_cfn_yaml

    notes = []
    for logical_id, url in sorted(facts.nested_templates.items()):
        if not url.startswith("https://"):
            continue  # a source template's relative path: only a packaged one is read
        try:
            document = load_cfn_yaml(reader(url)) or {}
        except Exception as error:  # noqa: BLE001 - any read failure is only a note
            notes.append(
                f"the nested template {logical_id} ({url}) cannot be read: {error}"
            )
            continue
        facts.table_indexes.update(_table_indexes(document, logical_id))
    return notes


def gsi_refusal(
    table: str,
    physical: str,
    created: List[str],
    deleted: List[str],
    region: str = "",
    steps: Optional[List[str]] = None,
) -> str:
    """Why an update that changes several GSIs of one table fails, and the way round.

    ``steps`` are the releases to update through first (:func:`intermediate_steps`);
    without them the remedy is stated in general terms.
    """

    def count(verb: str, names: List[str]) -> str:
        noun = (
            "global secondary index" if len(names) == 1 else "global secondary indexes"
        )
        return f"{verb} {len(names)} {noun} ({', '.join(names)})"

    changes = [count("create", created)] if created else []
    if deleted:
        changes.append(count("delete", deleted))
    text = (
        f"the update would {' and '.join(changes)} on "
        f"{table} ({physical}), and DynamoDB allows one index creation or deletion per "
        "table update, so CloudFormation would fail the update at that table and roll "
        "it back."
    )
    if steps:
        wheres = []
        for step in steps:
            url = published_template_url(step, region)
            wheres.append(
                f"{step} ({url})"
                if url
                else f"{step} (the project publishes no template of {step} in "
                f"{region or 'this Region'}: publish {step} yourself with idp-cli "
                "publish)"
            )
        text += (
            f" Update the stack to release {', then '.join(wheres)} first, each of "
            "which adds one index, then to this release."
        )
    else:
        text += (
            " Update first through releases that each add or remove at most one of "
            "them, then to this release."
        )
    return text


def _sub_text(value: Any) -> Optional[str]:
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and len(value) == 1:
        ((tag, arg),) = value.items()
        if tag in ("!Sub", "Fn::Sub") and isinstance(arg, str):
            return arg
    return None


def template_facts(text: str, stack_name: str) -> TemplateFacts:
    """Read the version, the changing exports and the neutraliser's lists."""
    from idp_sdk._core.cfn_yaml import load_cfn_yaml

    document = load_cfn_yaml(text) or {}
    facts = TemplateFacts(version=parse_version(str(document.get("Description", ""))))
    resources = document.get("Resources") or {}
    preflight = (resources.get(PREFLIGHT) or {}).get("Properties") or {}
    for item in preflight.get("ExportsChangingThisRelease") or []:
        name = _sub_text(item)
        if name:
            facts.changing_exports.append(name.replace(_STACK_NAME, stack_name))
    neutraliser = resources.get(NEUTRALISER)
    if isinstance(neutraliser, dict):
        facts.has_neutraliser = True
        props = neutraliser.get("Properties") or {}
        facts.targets = [str(t) for t in props.get("Targets") or []]
        facts.pass_delete_logical_ids = [
            str(t) for t in props.get("PassDeleteLogicalIds") or []
        ]
    facts.table_indexes = _table_indexes(document, "")
    for logical_id, resource in resources.items():
        if not isinstance(resource, dict):
            continue
        url = (resource.get("Properties") or {}).get("TemplateURL")
        if resource.get("Type") == "AWS::CloudFormation::Stack" and isinstance(
            url, str
        ):
            facts.nested_templates[logical_id] = url
    return facts


def read_template(
    s3: Any, template_path: Optional[str], template_url: Optional[str]
) -> Optional[str]:
    """The template text from a local path, an S3 URL or a public HTTPS URL."""
    if template_path:
        with open(template_path, encoding="utf-8") as handle:
            return handle.read()
    if not template_url:
        return None
    parsed = urllib.parse.urlparse(template_url)
    if parsed.scheme != "https":
        raise ValueError(f"template URL {template_url} is not https")
    host = parsed.hostname or ""
    path = parsed.path.lstrip("/")
    bucket, key = None, None
    if ".s3." in host or host.endswith(".s3.amazonaws.com"):
        bucket, key = host.split(".s3", 1)[0], path
    elif host.startswith("s3.") or host == "s3.amazonaws.com":
        bucket, _, key = path.partition("/")
    if bucket and key:
        try:
            body = s3.get_object(Bucket=bucket, Key=urllib.parse.unquote(key))["Body"]
            return body.read().decode("utf-8")
        except (ClientError, BotoCoreError):
            pass  # a public object is still readable over HTTPS
    with urllib.request.urlopen(template_url, timeout=60) as response:  # nosec B310 - https checked above
        return response.read().decode("utf-8")


# --- the tree --------------------------------------------------------------------------


@dataclass
class FunctionState:
    identity: str
    name: str
    package: str
    handler: str
    runtime: str
    layers: List[str]
    code_sha256: str = ""

    @property
    def shimmed(self) -> bool:
        return self.handler.startswith(f"{SHIM_MODULE}.")


def identity(path: str, logical_id: str) -> str:
    return f"{path}/{logical_id}" if path else logical_id


def walk(cfn: Any, stack: str) -> List[Tuple[str, str, List[Dict[str, Any]]]]:
    """``[(path, stack id, resources)]`` for the stack and every stack it nests."""
    out = []
    pending = [("", stack)]
    while pending:
        path, stack_id = pending.pop(0)
        resources: List[Dict[str, Any]] = []
        for page in cfn.get_paginator("list_stack_resources").paginate(
            StackName=stack_id
        ):
            resources.extend(page.get("StackResourceSummaries") or [])
        out.append((path, stack_id, resources))
        for resource in resources:
            physical = str(resource.get("PhysicalResourceId") or "")
            if (
                resource.get("ResourceType") == "AWS::CloudFormation::Stack"
                and physical.startswith("arn:")
                and resource.get("ResourceStatus")
                not in ("DELETE_IN_PROGRESS", "DELETE_COMPLETE")
            ):
                pending.append(
                    (identity(path, resource["LogicalResourceId"]), physical)
                )
    return out


def tree_functions(
    lam: Any, tree: List[Tuple[str, str, List[Dict[str, Any]]]], stack_name: str
) -> List[FunctionState]:
    """Every function of the tree, current or previous-release, by its tags."""
    paths = {stack_id: path for path, stack_id, _ in tree}
    prefixes = (f"{stack_name}-", f"{LEGACY_NAME_PREFIX}{stack_name}-")
    listed = []
    for page in lam.get_paginator("list_functions").paginate():
        for config in page.get("Functions") or []:
            if str(config.get("FunctionName", "")).startswith(prefixes):
                listed.append(config)

    def tags(config: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, str]]:
        return config, lam.list_tags(Resource=config["FunctionArn"]).get("Tags") or {}

    out = []
    with ThreadPoolExecutor(8) as pool:
        for config, found in pool.map(tags, listed):
            path = paths.get(found.get("aws:cloudformation:stack-id", ""))
            logical_id = found.get("aws:cloudformation:logical-id")
            if path is None or not logical_id:
                continue
            out.append(
                FunctionState(
                    identity=identity(path, logical_id),
                    name=config["FunctionName"],
                    package=str(config.get("PackageType") or "Zip"),
                    handler=str(config.get("Handler") or ""),
                    runtime=str(config.get("Runtime") or ""),
                    layers=[layer["Arn"] for layer in config.get("Layers") or []],
                    code_sha256=str(config.get("CodeSha256") or ""),
                )
            )
    return sorted(out, key=lambda f: (f.identity, f.name))


def importers(cfn: Any, exports: List[str]) -> Dict[str, List[str]]:
    """``export -> importing stacks`` for every export that has an importer."""
    found: Dict[str, List[str]] = {}
    for export in exports:
        names: List[str] = []
        token = None
        while True:
            params = {"ExportName": export}
            if token:
                params["NextToken"] = token
            try:
                response = cfn.list_imports(**params)
            except ClientError as error:
                message = str(error.response.get("Error", {}).get("Message", ""))
                if "not imported" in message or "does not exist" in message:
                    break
                raise
            names.extend(response.get("Imports") or [])
            token = response.get("NextToken")
            if not token:
                break
        if names:
            found[export] = sorted(set(names))
    return found


def code_signing_enforced(lam: Any, name: str) -> bool:
    try:
        arn = lam.get_function_code_signing_config(FunctionName=name).get(
            "CodeSigningConfigArn"
        )
    except ClientError:
        return False
    if not arn:
        return False
    config = lam.get_code_signing_config(CodeSigningConfigArn=arn)["CodeSigningConfig"]
    policies = config.get("CodeSigningPolicies") or {}
    return policies.get("UntrustedArtifactOnDeployment") == "Enforce"


# --- the plan ----------------------------------------------------------------------------


@dataclass
class UpgradePlan:
    stack_name: str
    status: str = ""
    deployed_version: Optional[Tuple[int, int, int]] = None
    target_version: Optional[Tuple[int, int, int]] = None
    #: previous-release functions the neutraliser will shim during the update
    to_shim: List[FunctionState] = field(default_factory=list)
    #: functions that still carry the shim now
    shimmed: List[FunctionState] = field(default_factory=list)
    importers: Dict[str, List[str]] = field(default_factory=dict)
    pass_delete_logical_ids: List[str] = field(default_factory=list)
    refusals: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    #: the stack is a Terraform deployment's label, which these checks cannot read
    terraform: bool = False

    @property
    def ok(self) -> bool:
        return not self.refusals

    @property
    def is_upgrade(self) -> bool:
        """Whether the update replaces previous-release zip functions."""
        return bool(self.to_shim)

    def lines(self) -> List[str]:
        out = [
            f"Stack {self.stack_name}: {self.status or 'not found'}, deployed release "
            f"{version_text(self.deployed_version)}, template release "
            f"{version_text(self.target_version)}."
        ]
        if self.to_shim:
            out.append(
                f"The update replaces {len(self.to_shim)} previous-release functions "
                "that back custom resources. UpgradeNeutraliser shims them during the "
                "update so that the old custom resources' Deletes are answered without "
                "acting, and removes the shim if the update rolls back:"
            )
            out.extend(f"  {f.identity} ({f.name})" for f in self.to_shim)
            if self.pass_delete_logical_ids:
                out.append(
                    "The old Deletes of these resources still run, because they are "
                    "no-ops or are needed for cleanup: "
                    + ", ".join(self.pass_delete_logical_ids)
                )
        out.extend(f"Note: {n}" for n in self.notes)
        out.extend(f"Refused: {r}" for r in self.refusals)
        return out


#: An extension stack is named ``<main stack>-feature-<feature id>`` by the host's
#: install link and by ``idp-feature-cli deploy``.
EXTENSION_STACK_INFIX = "-feature-"
#: The changing exports whose value this release builds from a fixed function name.
FIXED_NAME_EXPORTS = {
    "RegisterFeatureFunctionArn": "register-feature",
    "RegisterFeatureHooksFunctionArn": "register-feature-hooks",
    "ApplyFeatureConfigPresetFunctionArn": "apply-feature-config-preset",
}


def importer_refusal(export: str, names: List[str], stack_name: str) -> str:
    """Why an importer of a changing export stops the upgrade, and what to do.

    An extension of this release imports none of the changing exports and works on
    a host of the previous release, so an extension stack is updated first. Any other
    importer has no update in this release and must be changed by its owner.
    """
    extensions = [n for n in names if n.startswith(stack_name + EXTENSION_STACK_INFIX)]
    others = [n for n in names if n not in extensions]
    parts = [
        f"{export} is imported by {', '.join(names)}. This release changes that "
        "export's value, and CloudFormation cannot update an export while it is "
        "imported, so the stack's preflight would refuse the update."
    ]
    if extensions:
        parts.append(
            f"Update the extension stack{'s' if len(extensions) > 1 else ''} "
            f"{', '.join(extensions)} to this release first (the extension's Update "
            "in the web UI, or a stack update with this release's extension "
            "template); an extension of this release imports none of these exports "
            "and works on the current stack. Then update this stack."
        )
    if others:
        fixed = FIXED_NAME_EXPORTS.get(export[len(stack_name) + 1 :])
        remedy = (
            f"replace its Fn::ImportValue of {export} with the ARN of the function this "
            f"release names {stack_name}-fp-{fixed} (arn:<partition>:lambda:<region>:"
            f"<account>:function:{stack_name}-fp-{fixed}), which is the value the export "
            "takes after the upgrade; the value it shows today names a function the "
            "upgrade deletes"
            if fixed
            else f"remove its Fn::ImportValue of {export}, which names a function the "
            "upgrade replaces, and read the export's new value after the upgrade"
        )
        parts.append(
            f"{', '.join(others)} {'is' if len(others) == 1 else 'are'} not an "
            "extension stack of this deployment, so no update of this release "
            f"removes the import: {remedy}. Then update this stack."
        )
    return " ".join(parts)


def check(
    cfn: Any,
    lam: Any,
    stack_name: str,
    facts: Optional[TemplateFacts] = None,
    ddb: Any = None,
) -> UpgradePlan:
    """Run every pre-flight check against the deployed stack. Changes nothing.

    With a DynamoDB client, each table of the tree that the template declares is
    compared with the live table's indexes (``gsi_changes``).
    """
    plan = UpgradePlan(stack_name=stack_name)
    try:
        stack = cfn.describe_stacks(StackName=stack_name)["Stacks"][0]
    except ClientError as error:
        plan.refusals.append(f"the stack cannot be read: {error}")
        return plan
    plan.status = str(stack.get("StackStatus"))
    from .terraform_stack import is_terraform_label

    if is_terraform_label(stack):
        plan.terraform = True
        # A Terraform deployment's label stack holds no resource of the
        # deployment, so none of the checks below would read anything of it.
        plan.refusals.append(
            f"{stack_name} is a Terraform deployment (this is its label stack), and "
            "these checks read a CloudFormation stack and its change set, so they "
            "would check nothing of it. Run `idp-cli upgrade check --stack-name "
            f"{stack_name} --terraform-dir <the directory it is deployed from>`, "
            "which plans the update with Terraform and applies nothing."
        )
        return plan
    plan.deployed_version = parse_version(stack.get("Description"))
    facts = facts or TemplateFacts()
    plan.target_version = facts.version
    plan.pass_delete_logical_ids = list(facts.pass_delete_logical_ids)
    if plan.status not in STABLE_STATUSES:
        plan.refusals.append(
            f"the stack is in {plan.status}; an update can start only from "
            f"{', '.join(sorted(STABLE_STATUSES))}. Resolve that first (for "
            "UPDATE_ROLLBACK_FAILED, continue the rollback from the console)."
        )
    supported = tuple(int(p) for p in SUPPORTED_FROM.split("."))
    if plan.deployed_version is None:
        plan.notes.append(
            "the deployed release cannot be read from the stack's description, so "
            f"whether it is {SUPPORTED_FROM} or later is not checked"
        )
    elif plan.deployed_version < supported:
        plan.refusals.append(
            f"the deployed release {version_text(plan.deployed_version)} is older "
            f"than {SUPPORTED_FROM}, the oldest an upgrade into this release is "
            "supported from. Update it through releases that each add at most one "
            "tracking-table index: from 0.5.1 or later to 0.6.16, from 0.5.0 or "
            "earlier to 0.5.16 and then 0.6.16, then to this one."
        )
    if (
        plan.deployed_version
        and plan.target_version
        and plan.target_version < plan.deployed_version
    ):
        plan.notes.append(
            f"the template ({version_text(plan.target_version)}) is older than the "
            f"deployed release ({version_text(plan.deployed_version)}); moving back "
            "a release is not an upgrade and is not tested"
        )
    if facts.changing_exports:
        try:
            plan.importers = importers(cfn, facts.changing_exports)
        except (ClientError, BotoCoreError) as error:
            plan.notes.append(
                f"the importers of the exports this release changes cannot be listed "
                f"({error}); the stack's own preflight checks them at the start of "
                "the update"
            )
    for export, names in sorted(plan.importers.items()):
        plan.refusals.append(importer_refusal(export, names, stack_name))
    try:
        tree = walk(cfn, stack["StackId"])
    except (ClientError, BotoCoreError) as error:
        plan.notes.append(
            f"the stack's resources cannot be listed ({error}); the shim and index "
            "checks were not run"
        )
        return plan
    if ddb is not None and facts.table_indexes:
        gsi_changes(ddb, tree, facts, plan)
    try:
        functions = tree_functions(lam, tree, stack_name)
    except (ClientError, BotoCoreError) as error:
        plan.notes.append(
            f"the stack's functions cannot be listed ({error}); the shim checks were "
            "not run"
        )
        return plan
    plan.shimmed = [f for f in functions if f.shimmed]
    if plan.shimmed:
        plan.refusals.append(
            f"{len(plan.shimmed)} functions still carry the upgrade shim from an "
            "earlier upgrade whose rollback did not remove it ("
            + ", ".join(f.name for f in plan.shimmed)
            + "), so their custom-resource Deletes are being skipped. Remove it first "
            f"with `idp-cli upgrade restore-shims --stack-name {stack_name}`."
        )
    wanted = set(facts.targets)
    for function in functions:
        if function.identity not in wanted or function.package != "Zip":
            continue
        if function.shimmed:
            continue
        if not function.runtime.startswith("python3."):
            plan.notes.append(
                f"{function.name} runs {function.runtime or 'no runtime'}; the shim "
                "cannot run there, so the neutraliser leaves it as it is"
            )
            continue
        if len(function.layers) >= MAX_LAYERS:
            plan.refusals.append(
                f"{function.name} already has {len(function.layers)} layers, so the "
                "neutraliser cannot attach its shim and the update would roll back. "
                "Remove a layer you added to it, then upgrade."
            )
            continue
        if code_signing_enforced(lam, function.name):
            plan.refusals.append(
                f"{function.name} has a code signing configuration that enforces "
                "signatures, so the neutraliser's unsigned shim would be refused and "
                "the update would roll back. Set its policy to Warn for the upgrade."
            )
            continue
        plan.to_shim.append(function)
    if wanted and not facts.has_neutraliser:
        plan.notes.append("the template declares no upgrade neutraliser")
    return plan


def gsi_changes(
    ddb: Any,
    tree: List[Tuple[str, str, List[Dict[str, Any]]]],
    facts: TemplateFacts,
    plan: UpgradePlan,
) -> None:
    """Refuse an update that would change more than one GSI of a live table.

    The live table is the reference, not the deployed template: a table whose
    template changed by more than one index across releases fails only if the indexes
    are really missing. An index added outside CloudFormation counts as one the update
    would delete, which can make the check refuse an update that would succeed; it
    never lets through one that fails. The Region in the remedy is the stack's.
    """
    root_id = tree[0][1] if tree else ""
    parts = root_id.split(":")
    region = parts[3] if root_id.startswith("arn:") and len(parts) > 3 else ""
    for path, _stack_id, resources in tree:
        for resource in resources:
            if resource.get("ResourceType") != "AWS::DynamoDB::Table":
                continue
            table = identity(path, resource["LogicalResourceId"])
            wanted = facts.table_indexes.get(table)
            physical = str(resource.get("PhysicalResourceId") or "")
            if wanted is None or not physical:
                continue
            try:
                described = ddb.describe_table(TableName=physical)["Table"]
            except (ClientError, BotoCoreError) as error:
                plan.notes.append(
                    f"the indexes of {table} ({physical}) cannot be read ({error}); "
                    "whether the update changes more than one of them is not checked"
                )
                continue
            live = sorted(
                str(i.get("IndexName"))
                for i in described.get("GlobalSecondaryIndexes") or []
            )
            created = sorted(set(wanted) - set(live))
            deleted = sorted(set(live) - set(wanted))
            if len(created) + len(deleted) > MAX_GSI_CHANGES:
                plan.refusals.append(
                    gsi_refusal(
                        table,
                        physical,
                        created,
                        deleted,
                        region,
                        intermediate_steps(table, live, wanted),
                    )
                )


def shimmed_functions(cfn: Any, lam: Any, stack_name: str) -> List[FunctionState]:
    stack = cfn.describe_stacks(StackName=stack_name)["Stacks"][0]
    return [
        f
        for f in tree_functions(lam, walk(cfn, stack["StackId"]), stack_name)
        if f.shimmed
    ]


def restore_shims(
    cfn: Any, lam: Any, stack_name: str, wait_seconds: int = 300
) -> List[Dict[str, Any]]:
    """Remove the upgrade shim from every function of the tree that carries it.

    The original handler is read back from the shimmed handler string, and the shim
    layer (``<stack>-idp-upgrade-shim``) is removed from the layer list, keeping the
    others in their order. The function's code is never touched. Refuses while the
    stack is being updated, because the neutraliser may be running.
    """
    from idp_common.cfn.upgrade_shim import decode

    status = cfn.describe_stacks(StackName=stack_name)["Stacks"][0]["StackStatus"]
    if status not in STABLE_STATUSES:
        raise RuntimeError(
            f"the stack is in {status}; restore the shims once it is in a stable state"
        )
    marker = f":layer:{stack_name}{SHIM_LAYER_SUFFIX}:"
    restored = []
    for function in shimmed_functions(cfn, lam, stack_name):
        original = decode(function.handler.split(".", 1)[1])
        layers = [arn for arn in function.layers if marker not in arn]
        record: Dict[str, Any] = {
            "name": function.name,
            "identity": function.identity,
            "handler": original,
        }
        restored.append(record)
        try:
            lam.update_function_configuration(
                FunctionName=function.name, Handler=original, Layers=layers
            )
            deadline = time.monotonic() + wait_seconds
            while True:
                config = lam.get_function_configuration(FunctionName=function.name)
                if config.get("LastUpdateStatus") in ("Successful", "Failed"):
                    break
                if time.monotonic() > deadline:
                    break
                time.sleep(2)
        except (ClientError, BotoCoreError) as error:
            # One function that cannot be restored does not stop the others.
            record["status"] = f"error: {error}"
            continue
        record["status"] = config.get("LastUpdateStatus")
        if function.code_sha256 and config.get("CodeSha256") != function.code_sha256:
            record["status"] = "code changed"
    if restored and all(r.get("status") == "Successful" for r in restored):
        delete_shim_layer_versions(lam, stack_name)
    return restored


def delete_shim_layer_versions(lam: Any, stack_name: str) -> List[int]:
    """Delete the versions of ``<stack>-idp-upgrade-shim`` an interrupted run left.

    A function that still uses a deleted version keeps it, so this runs only once
    every shimmed function has been restored."""
    name = f"{stack_name}{SHIM_LAYER_SUFFIX}"
    deleted: List[int] = []
    try:
        for page in lam.get_paginator("list_layer_versions").paginate(LayerName=name):
            for version in page.get("LayerVersions") or []:
                lam.delete_layer_version(
                    LayerName=name, VersionNumber=version["Version"]
                )
                deleted.append(int(version["Version"]))
    except (ClientError, BotoCoreError):
        pass  # the functions are restored; a leftover version holds nothing
    return deleted
