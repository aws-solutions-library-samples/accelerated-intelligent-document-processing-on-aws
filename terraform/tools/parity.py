#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Compare every resource of a Terraform deployment with its CloudFormation twin.

This is ``make terraform-parity CFN_STACK=<name> TF_STACK=<name>``, the
release-time property-parity tier. Deploy the same release twice with the same
parameters, once with CloudFormation and once with ``idp-cli deploy
--terraform``, then run it. It reads both resource trees, the main stack and
every nested stack:

- the CloudFormation side through ``ListStackResources``, recursing into each
  ``AWS::CloudFormation::Stack``;
- the Terraform side through its label stack's ``TerraformResourceDirectory``,
  the CloudFormation-shaped list of every module's resources the module writes.

Resources are paired by nested-stack path and logical id. Each pair is read
through Cloud Control (``GetResource``) on both sides, and functions also
through the Lambda API (Cloud Control returns no code location), then
normalised: the names that necessarily differ become placeholders wherever they
are a whole token of a value. Those are the stack names; the nested stack names,
each as ``<STACK>-<logical id>`` on both sides (CloudFormation's carries a random
suffix, Terraform's does not) and in lower case too; every paired physical id
and the name inside a paired ARN or queue URL; and every generated attribute of
a paired resource, which is a read-only property in the type's schema (a
CloudFront domain, a function URL, a stream ARN, a REST API's root resource id)
or an attribute of a custom resource that the template reads with ``GetAtt``
(Cloud Control cannot read a custom resource, so the value is recognised where
the template uses it). Through an ``Fn::If`` that attribute is recognised only
when the branch taken is known: the condition evaluated from the CloudFormation
stack's parameters, or an alternative that is a literal, which reads the same on
both sides. A value that is already a paired physical id is never given an
attribute's placeholder. A CloudFormation stack ARN ends in ``<STACK-ID>``,
whether it carried CloudFormation's stack id or the ``terraform`` the Terraform
bridge sends. JSON text is parsed, lists are sorted, a KMS key ARN becomes its
key id before any name is replaced, an empty ``VpcConfig`` is dropped, a map
holding only empty strings or nulls is dropped as an empty string is, and tags
each tool adds itself are dropped.

A list of objects that each carry a distinct key (``Id``, ``PolicyName``,
``Name``, ``StatusCode``, ... in ``LIST_KEYS``) is compared element by element,
paired by that key, so a difference inside one element is reported at that
element's path, ``.Targets[Id=Fn].RetryPolicy``, and one-sided elements each at
their own. What still differs is a finding, unless ``parity_baseline.json``
explains it: one entry per (type, property path), with its reason, where
``[*]`` in an entry's path stands for any one element. An entry that explained
nothing in the run is reported as stale.

It exits 1 on any unexplained difference, on a resource present on one side
only, on a refused identifier (below), and on a stale entry. Custom resources
and wait condition handles are not compared (they are not resources Cloud
Control can read, or hold no configuration; their effects are). A type Cloud
Control
cannot read is listed, not compared. A type whose Cloud Control identifier is
compound (``UserPoolId|GroupName`` for a user pool group, where CloudFormation's
physical id is the group name alone) is read with that identifier, built from
the type's primary identifier and the resource's template properties; one it
cannot be built for is listed with the unreadable types; one Cloud Control
refuses is listed as refused and fails the comparison, since the tool built it
wrong. A type in ``JOINED_IDENTIFIERS`` (a gateway response, ``<RestApiId>:<type>``)
has a one-property primary identifier whose value is still made of template
properties, and Terraform's physical id is another shape, so it is built the same
way on both sides.
A per-target policy (``AWS::SQS::QueuePolicy``, ``AWS::IAM::Policy``) has no
single Terraform resource, so it is compared through its targets: the queue's
``Policy`` attribute and the role's inline ``Policies``. It counts as compared
only when every target its template names was compared; otherwise it is a
resource only in CloudFormation.

A Cognito app client is compared by the token lifetimes its validities and units
give (``token_lifetimes``), because the Terraform module writes the default 30-day
refresh token as 720 hours with every unit named, where CloudFormation's client
holds 30 and no units. A main-stack resource that the translation drops or adds
by design (``one_sided_by_translation``, read from the translator's own tables:
the upgrade neutraliser CloudFormation alone needs, and the OAuth URL writer the
module runs in every hosting mode) is listed as one-sided by translation and does
not fail the comparison; any other one-sided resource still does.

It only reads. Offline tests drive it with recorded responses
(``terraform/translator/tests/test_parity.py``).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

BASELINE = Path(__file__).resolve().with_name("parity_baseline.json")
DIRECTORY_OUTPUT = "TerraformResourceDirectory"
#: Properties that differ between any two deployments, whatever made them.
VOLATILE = {
    "Arn",
    "RoleId",
    "SnapStartResponse",
    "CreationTime",
    "LastModified",
    "RevisionId",
    "Version",
    "CodeSha256",
    "SourceKMSKeyArn",
    "PolicyId",
    "CreatedAt",
    "UpdatedAt",
    "CreateDate",
    "UpdateDate",
    "LastModifiedTime",
}
#: Tags each tool adds on its own.
TOOL_TAG_PREFIXES = ("aws:cloudformation:", "idp:stack-name", "idp:prototype")
STACK_TYPE = "AWS::CloudFormation::Stack"
#: Per-target policy types: Terraform writes one resource per target and no
#: directory entry, so each is compared through what it is applied to. The value
#: names where that comparison happens. Each policy is decided on its own: it
#: counts as compared only when every target its template names was compared
#: (with its policy read, for a queue); otherwise it is one-sided.
PER_TARGET_POLICY_TYPES = {
    "AWS::IAM::Policy": "the inline Policies Cloud Control reads with each role, user or group",
    "AWS::SQS::QueuePolicy": "the Policy attribute read with each queue",
}
#: The template properties that list a per-target policy's targets.
POLICY_TARGET_PROPERTIES = {
    "AWS::IAM::Policy": ("Roles", "Users", "Groups"),
    "AWS::SQS::QueuePolicy": ("Queues",),
}
#: Cloud Control error codes that mean "this type cannot be read": the resource
#: is listed as unreadable, and the run goes on.
UNREADABLE_CODES = ("UnsupportedActionException", "TypeNotFoundException")
#: Codes that mean "not with this identifier" (malformed, or naming nothing, as
#: a built identifier whose guessed part is wrong does). The resource is listed
#: as refused and the run goes on, but a refusal fails the comparison. (An
#: identifier the template does not give enough to build is not sent at all; it
#: is listed with the unreadable types.) For a refusal the
#: resource was neither compared nor shown to be a type Cloud Control cannot
#: read, so passing would claim parity nothing measured. The baseline has no
#: entry for a refusal on purpose: one is a defect in how this tool builds
#: identifiers, to fix here rather than to record.
REFUSED_CODES = (
    "ValidationException",
    "InvalidRequestException",
    "ResourceNotFoundException",
)
#: A refusal some resource handlers report under ``GeneralServiceException``
#: instead: the API Gateway gateway-response handler answers
#: ``Invalid Id for GatewayResponse resource`` for the id a Terraform deployment
#: records (measured). Any other ``GeneralServiceException`` still stops the run.
REFUSED_MESSAGE = re.compile(r"\bInvalid Id for \S+ resource\b")
#: DescribeType's codes for a type that has no schema to read.
SCHEMA_ABSENT_CODES = ("TypeNotFoundException", "ValidationException")
#: The marker read_or_refused returns for a refused identifier.
REFUSED = "refused"
#: The shortest name read out of an ARN or URL that is substituted on its own;
#: below this a name is too likely to be an ordinary word.
MIN_ALIAS_LENGTH = 8
KMS_KEY_ARN = re.compile(r"^arn:[^:]+:kms:[^:]*:[^:]*:key/(.+)$")
#: A CloudFormation stack ARN's last part: the stack id CloudFormation assigns,
#: or ``terraform``, which the Terraform bridge sends as the stack id
#: (terraform/bridge/index.py). Both become STACK_ID_PLACEHOLDER.
STACK_ARN_ID = re.compile(
    r"(arn:[^:\s\"]+:cloudformation:[^:\s\"]*:[^:\s\"]*:stack/[^/\s\"]+/)"
    r"(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|terraform)"
    r"(?![A-Za-z0-9-])"
)
STACK_ID_PLACEHOLDER = "<STACK-ID>"
#: Types that are not compared besides custom resources (is_custom): a wait
#: condition handle's physical id is a presigned URL and it holds no
#: configuration. Their ids still become placeholders.
NOT_COMPARED_TYPES = ("AWS::CloudFormation::WaitConditionHandle",)
#: The keys a list of objects is paired by, in order of preference: the first
#: that every element on both sides carries, as a scalar, with no value twice
#: on one side. A list with none is compared whole.
LIST_KEYS = (
    "Id",
    "PolicyName",
    "Name",
    "Key",
    "StatusCode",
    "AttributeName",
    "IndexName",
    "Sid",
)


@dataclass(frozen=True)
class Resource:
    stack: str  # nested-stack path of logical ids, "" for the main stack
    logical_id: str
    cfn_type: str
    physical_id: str

    @property
    def identity(self) -> str:
        return f"{self.stack}/{self.logical_id}" if self.stack else self.logical_id


@dataclass
class Report:
    compared: int = 0
    differences: list[tuple[str, str, str]] = field(default_factory=list)
    explained: list[tuple[str, str, str]] = field(default_factory=list)
    only_cfn: list[str] = field(default_factory=list)
    only_tf: list[str] = field(default_factory=list)
    #: Per-target policies, compared through their targets (PER_TARGET_POLICY_TYPES).
    through_target: list[str] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)
    #: Queues compared without their Policy attribute, because the SQS read of
    #: it raised. (A queue with no policy is compared normally.)
    policy_unread: list[str] = field(default_factory=list)
    #: Resources whose built identifier Cloud Control refused (REFUSED_CODES).
    refused: list[str] = field(default_factory=list)
    stale: list[tuple[str, str]] = field(default_factory=list)
    #: Main-stack resources on one side only because the translation drops or
    #: adds them (one_sided_by_translation), each with the side that has it.
    by_translation: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not (
            self.differences
            or self.only_cfn
            or self.only_tf
            or self.stale
            or self.refused
        )


# ------------------------------------------------------------- resource trees
def cfn_tree(cfn: Any, stack: str, path: str = "") -> tuple[list[Resource], dict]:
    """Every resource under a CloudFormation stack, and ``{path: stack name}``."""
    out: list[Resource] = []
    names = {path: stack.split("/")[1] if stack.startswith("arn:") else stack}
    for page in cfn.get_paginator("list_stack_resources").paginate(StackName=stack):
        for r in page["StackResourceSummaries"]:
            res = Resource(
                path,
                r["LogicalResourceId"],
                r["ResourceType"],
                r.get("PhysicalResourceId", ""),
            )
            out.append(res)
            if res.cfn_type == STACK_TYPE and res.physical_id:
                child = f"{path}/{res.logical_id}" if path else res.logical_id
                more, more_names = cfn_tree(cfn, res.physical_id, child)
                out.extend(more)
                names.update(more_names)
    return out, names


def tf_tree(cfn: Any, s3: Any, label: str) -> tuple[list[Resource], dict]:
    """Every resource of a Terraform deployment, from its resource directory."""
    stack = cfn.describe_stacks(StackName=label)["Stacks"][0]
    outputs = {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}
    url = outputs.get(DIRECTORY_OUTPUT)
    if not url:
        raise SystemExit(f"{label} has no {DIRECTORY_OUTPUT} output: not a label stack")
    bucket, _, key = url.removeprefix("s3://").partition("/")
    root = json.loads(s3.get_object(Bucket=bucket, Key=key)["Body"].read())["root"]
    out: list[Resource] = []
    names = {"": label}

    def walk(node: dict, path: str, name: str) -> None:
        for e in node.get("resources", []):
            res = Resource(
                path,
                e["LogicalResourceId"],
                e["ResourceType"],
                e.get("PhysicalResourceId") or "",
            )
            out.append(res)
            child = (node.get("nested") or {}).get(res.logical_id)
            if res.cfn_type == STACK_TYPE and child:
                child_path = f"{path}/{res.logical_id}" if path else res.logical_id
                child_name = f"{name}-{res.logical_id}"
                names[child_path] = child_name
                walk(child, child_path, child_name)

    walk(root, "", label)
    return out, names


# --------------------------------------------------------------- normalising
class Substitutions:
    """Names that necessarily differ, each replaced by its placeholder wherever
    it is a whole token of a value: not preceded or followed by a letter or
    digit. Every name is replaced in one pass, longest first, so a placeholder
    is never rewritten and a short name (a group called ``Author``) does not
    rewrite the inside of a longer word (``Authorization``)."""

    def __init__(self, pairs: list[tuple[str, str]]):
        self.mapping: dict[str, str] = {}
        for old, new in pairs:
            if old:
                self.mapping.setdefault(old, new)
        names = sorted(self.mapping, key=len, reverse=True)
        self.pattern = (
            re.compile(
                r"(?<![A-Za-z0-9])(?:"
                + "|".join(re.escape(n) for n in names)
                + r")(?![A-Za-z0-9])"
            )
            if names
            else None
        )

    def apply(self, value: str) -> str:
        if self.pattern is None:
            return value
        return self.pattern.sub(lambda m: self.mapping[m.group(0)], value)


def aliases(physical_id: str) -> list[str]:
    """The other spellings of a physical id that appear in values: the name at
    the end of an ARN or URL (a queue's URL holds the name its ARN and its
    ``QueueName`` carry), and each part of a compound ``a|b`` id."""
    out: list[str] = []
    if physical_id.startswith(("arn:", "https://")):
        out.append(re.split(r"[/:]", physical_id.rstrip("/"))[-1])
    if "|" in physical_id:
        out.extend(physical_id.split("|"))
    return [a for a in out if len(a) >= MIN_ALIAS_LENGTH and a != physical_id]


def _is_tag_property(key: str) -> bool:
    return key == "Tags" or key.endswith("Tags")


def _without_tool_tags(tags: Any) -> Any:
    """A tag property (``Tags``, ``UserPoolTags``, ...) without the tags a tool
    adds itself, in either shape Cloud Control returns: a list of Key/Value
    pairs or a key-to-value map."""
    if isinstance(tags, list):
        return [
            t
            for t in tags
            if not (
                isinstance(t, dict)
                and str(t.get("Key", "")).startswith(TOOL_TAG_PREFIXES)
            )
        ]
    if isinstance(tags, dict):
        return {
            k: v for k, v in tags.items() if not str(k).startswith(TOOL_TAG_PREFIXES)
        }
    return tags


def _is_empty_vpc_config(value: Any) -> bool:
    """A ``VpcConfig`` whose every value is empty or false (no subnets, no
    security groups, IPv6 off) is no VPC: one tool reports it with empty
    lists, the other omits it."""
    return isinstance(value, dict) and not any(value.values())


def _is_empty_value_map(value: Any) -> bool:
    """A map whose every value is an empty string or null (an API Gateway
    method's ``ResponseTemplates: {application/json: ""}``, which Cloud Control
    reads back from CloudFormation's method as ``{"application/json": null}``)
    holds nothing: an empty string is no value, so a map of them is no map. The
    translator drops the empty entries and so the map; CloudFormation stores
    it."""
    return (
        isinstance(value, dict)
        and bool(value)
        and all(v == "" or v is None for v in value.values())
    )


def normalise(value: Any, subs: Substitutions | list[tuple[str, str]]) -> Any:
    if not isinstance(subs, Substitutions):
        subs = Substitutions(subs)
    if isinstance(value, dict):
        out = {}
        for k, v in sorted(value.items()):
            if k in VOLATILE or v == "":
                continue
            if _is_tag_property(k):
                v = _without_tool_tags(v)
                if v in ([], {}):
                    continue
            if k == "VpcConfig" and _is_empty_vpc_config(v):
                continue
            if _is_empty_value_map(v):
                continue
            out[k] = normalise(v, subs)
        return out
    if isinstance(value, list):
        items = [normalise(v, subs) for v in value]
        return sorted(items, key=lambda x: json.dumps(x, sort_keys=True))
    if isinstance(value, str):
        key = KMS_KEY_ARN.match(value)
        if key:
            # A key ARN and its key id name the same key; which one a property
            # holds depends on how it was written, not on the key. The ARN is
            # read as its key id before any name is replaced, so the key's
            # paired physical id (its key id on both sides) names it whichever
            # spelling each side holds.
            return subs.apply(key.group(1))
        value = STACK_ARN_ID.sub(
            lambda m: m.group(1) + STACK_ID_PLACEHOLDER, subs.apply(value)
        )
        if value[:1] in "{[":
            try:
                return normalise(json.loads(value), subs)
            except ValueError:
                pass
        return value
    return value


#: Minutes per Cognito token validity unit.
TOKEN_UNIT_MINUTES = {"seconds": 1 / 60, "minutes": 1, "hours": 60, "days": 1440}
#: Cognito's unit and value for each token validity a client leaves unset.
TOKEN_DEFAULTS = {
    "AccessToken": ("AccessTokenValidity", "hours", 1),
    "IdToken": ("IdTokenValidity", "hours", 1),
    "RefreshToken": ("RefreshTokenValidity", "days", 30),
}


def token_lifetimes(props: dict) -> dict:
    """An app client's three token validities and their units, as the lifetimes
    in minutes Cognito applies.

    The Terraform module cannot write a client with no ``TokenValidityUnits``
    under a condition (``UserPoolClientMapper`` in the translator): it writes the
    refresh token's 30 days as 720 hours with every unit named, where
    CloudFormation's client holds 30 and no units. The two are the same
    lifetimes, which is what is compared; a client whose lifetime differs is still
    a difference, at ``.TokenLifetimeMinutes.<token>``.
    """
    out = dict(props)
    units = out.pop("TokenValidityUnits", None) or {}
    lifetimes = {}
    for token, (validity_key, default_unit, default_value) in TOKEN_DEFAULTS.items():
        value = out.pop(validity_key, None)
        unit = units.get(token) or default_unit
        if value is None:
            value, unit = default_value, default_unit
        lifetimes[token] = value * TOKEN_UNIT_MINUTES.get(unit, float("nan"))
    out["TokenLifetimeMinutes"] = lifetimes
    return out


#: Representation each side may hold for the same configuration, read as one
#: shape per type before the comparison.
SAME_CONFIGURATION_READERS: dict[str, Callable[[dict], dict]] = {
    "AWS::Cognito::UserPoolClient": token_lifetimes,
}

TRANSLATOR = Path(__file__).resolve().parents[1] / "translator" / "idp_tf"


def _translator_constant(module: str, name: str) -> tuple[str, ...]:
    """A tuple-of-strings constant from the translator's source, read without
    importing it (the translator needs SAM, this tool does not)."""
    import ast

    tree = ast.parse((TRANSLATOR / f"{module}.py").read_text())
    values: dict[str, Any] = {}
    for node in tree.body:
        targets = (
            [t.id for t in node.targets if isinstance(t, ast.Name)]
            if isinstance(node, ast.Assign)
            else [node.target.id]
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
            else []
        )
        value = getattr(node, "value", None)
        for target in targets:
            if isinstance(value, ast.Tuple):
                parts: list[str] = []
                for elt in value.elts:
                    if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                        parts.append(elt.value)
                    elif isinstance(elt, ast.Starred) and isinstance(
                        elt.value, ast.Name
                    ):
                        parts.extend(values.get(elt.value.id, ()))
                    elif isinstance(elt, ast.Name):
                        found = values.get(elt.id)
                        parts.extend(found if isinstance(found, tuple) else [found])
                values[target] = tuple(parts)
            elif isinstance(value, ast.Constant) and isinstance(value.value, str):
                values[target] = value.value
    found = values.get(name)
    if not isinstance(found, tuple) or not found:
        raise ValueError(f"{name} is not a tuple of names in idp_tf/{module}.py")
    return found


def one_sided_by_translation() -> dict[str, frozenset[str]]:
    """The main stack's logical ids the translation leaves out or adds, read from
    the translator's own tables, so this list cannot drift from what it does:

    - ``cfn``: ``expand.CLOUDFORMATION_UPDATE_RESOURCES``, the resources that
      exist for a CloudFormation update alone (the upgrade neutraliser), which
      the translation drops before SAM runs; SAM therefore never generates the
      dropped function's role either, which is ``<function>Role``.
    - ``terraform``: ``oauth_urls.POST_DEPLOY_RESOURCES``, the OAuth URL writer
      the module runs in every hosting mode, where the CloudFormation stack has
      it only in API Gateway hosting.
    """
    dropped = _translator_constant("expand", "CLOUDFORMATION_UPDATE_RESOURCES")
    added = _translator_constant("oauth_urls", "POST_DEPLOY_RESOURCES")
    return {
        "cfn": frozenset(dropped)
        | {f"{d}Role" for d in dropped if d.endswith("Function")},
        "terraform": frozenset(added),
    }


def diff(a: Any, b: Any, path: str = "") -> list[tuple[str, str]]:
    """(property path, description) per difference; ``a`` is CloudFormation."""
    if isinstance(a, dict) and isinstance(b, dict):
        out = []
        for k in sorted(set(a) | set(b)):
            p = f"{path}.{k}"
            if k not in a and _pairable(b[k]):
                out.extend(diff([], b[k], p))
            elif k not in b and _pairable(a[k]):
                out.extend(diff(a[k], [], p))
            elif k not in a:
                out.append((p, f"only in terraform = {json.dumps(b[k])[:200]}"))
            elif k not in b:
                out.append((p, f"only in cloudformation = {json.dumps(a[k])[:200]}"))
            else:
                out.extend(diff(a[k], b[k], p))
        return out
    if isinstance(a, list) and isinstance(b, list) and a != b:
        key = list_key(a, b)
        if key is not None:
            left = {x[key]: x for x in a}
            right = {x[key]: x for x in b}
            out = []
            for v in sorted(set(left) | set(right), key=str):
                p = f"{path}[{key}={v}]"
                if v not in left:
                    out.append((p, f"only in terraform = {json.dumps(right[v])[:200]}"))
                elif v not in right:
                    out.append(
                        (p, f"only in cloudformation = {json.dumps(left[v])[:200]}")
                    )
                else:
                    out.extend(diff(left[v], right[v], p))
            return out
        only_a = [x for x in a if x not in b]
        only_b = [x for x in b if x not in a]
        if only_a or only_b:
            # The elements that differ rather than both whole lists, which a
            # truncated line would otherwise cut before the difference.
            return [
                (
                    path,
                    f"only in cloudformation={json.dumps(only_a)[:200]} "
                    f"only in terraform={json.dumps(only_b)[:200]}",
                )
            ]
    if a != b:
        return [
            (
                path,
                f"cloudformation={json.dumps(a)[:200]} terraform={json.dumps(b)[:200]}",
            )
        ]
    return []


def _pairable(value: Any) -> bool:
    """A list one side does not hold at all is compared as an empty list when
    its elements can be paired by a key, so each is reported at its own path
    (a role with no other inline policy, against one with a Terraform-only
    policy)."""
    return isinstance(value, list) and bool(value) and list_key([], value) is not None


def list_key(a: list, b: list) -> str | None:
    """The LIST_KEYS key two lists of objects are paired by, or None."""
    items = [*a, *b]
    if not items or not all(isinstance(x, dict) for x in items):
        return None
    for key in LIST_KEYS:
        if not all(
            isinstance(x.get(key), (str, int, float)) and not isinstance(x[key], bool)
            for x in items
        ):
            continue
        if len({x[key] for x in a}) == len(a) and len({x[key] for x in b}) == len(b):
            return key
    return None


def _entry_pattern(entry_path: str) -> re.Pattern[str]:
    """A baseline path as a pattern: ``[*]`` is any one list element, and the
    entry covers its own path and everything below it."""
    body = re.escape(entry_path).replace(r"\[\*\]", r"\[[^\]]*\]")
    return re.compile(body + r"(?=$|[.\[])")


def explained_by(
    baseline: list[dict], cfn_type: str, path: str
) -> tuple[str, str] | None:
    for e in baseline:
        if e["type"] == cfn_type and _entry_pattern(e["path"]).match(path):
            return (e["type"], e["path"])
    return None


# ----------------------------------------------------------------- comparing
def _error_code(exc: Exception) -> str:
    return getattr(exc, "response", {}).get("Error", {}).get("Code", "")


def read_or_refused(cc: Any, cfn_type: str, ident: str | None) -> dict | str | None:
    """The resource's properties through Cloud Control; None when the type is
    not one it can read, or no identifier could be built for it; REFUSED when
    Cloud Control refused the identifier it was given."""
    if not ident:
        return None
    try:
        resp = cc.get_resource(TypeName=cfn_type, Identifier=ident)
    except Exception as exc:  # noqa: BLE001 - unreadable types are listed
        code = _error_code(exc)
        if code in UNREADABLE_CODES:
            return None
        if code in REFUSED_CODES:
            return REFUSED
        if code == "GeneralServiceException" and REFUSED_MESSAGE.search(str(exc)):
            return REFUSED
        raise
    return json.loads(resp["ResourceDescription"]["Properties"])


def read(cc: Any, cfn_type: str, ident: str | None) -> dict | None:
    """The resource's properties, or None when they cannot be read."""
    found = read_or_refused(cc, cfn_type, ident)
    return found if isinstance(found, dict) else None


#: Types whose Cloud Control id is made of template properties joined by a
#: separator, although their primary identifier is one property (``Id``), so it
#: is built rather than taken from the physical id. A gateway response's is
#: ``<RestApiId>:<ResponseType>``, which is CloudFormation's physical id too;
#: Terraform's is the provider's ``aggr-<api>-<type>``, which the handler refuses
#: as ``Invalid Id for GatewayResponse resource`` (both measured).
JOINED_IDENTIFIERS: dict[str, tuple[tuple[str, ...], str]] = {
    "AWS::ApiGateway::GatewayResponse": (("RestApiId", "ResponseType"), ":"),
}


class Identifiers:
    """Cloud Control identifiers for one side of the comparison.

    Most types are read by the physical id CloudFormation reports. A type whose
    primary identifier has several properties is read by those properties'
    values joined with ``|``, in the schema's order (``DescribeType``). Each
    value comes from the resource's properties in the CloudFormation template,
    resolved against the same side's resources: a literal, a ``Ref`` to a
    resource or (through the parent stack) to a nested stack parameter, or a
    ``GetAtt`` read through Cloud Control. One property the template does not
    set (an id the service assigns) is the physical id. The Terraform side uses
    the CloudFormation twin's templates, which are the same release's.
    """

    def __init__(
        self,
        cfn: Any,
        cc: Any,
        side: tuple[list[Resource], dict],
        templates: Callable[[str], dict],
    ):
        self.cfn, self.cc = cfn, cc
        self.by_key = {(r.stack, r.logical_id): r for r in side[0]}
        self.templates = templates
        self._schemas: dict[str, dict | None] = {}
        self._attributes: dict[tuple[str, str, str], str | None] = {}

    def schema(self, cfn_type: str) -> dict | None:
        if cfn_type not in self._schemas:
            try:
                found = json.loads(
                    self.cfn.describe_type(Type="RESOURCE", TypeName=cfn_type)["Schema"]
                )
            except Exception as exc:  # noqa: BLE001 - narrowed below
                # A type with no registry schema is read by its physical id, as
                # before. Anything else (a denial, a throttle the retries did
                # not absorb) stops the run, rather than quietly turning every
                # compound identifier into a refusal.
                if _error_code(exc) not in SCHEMA_ABSENT_CODES:
                    raise
                found = None
            self._schemas[cfn_type] = found if isinstance(found, dict) else None
        return self._schemas[cfn_type]

    def primary(self, cfn_type: str) -> list[str] | None:
        schema = self.schema(cfn_type)
        if schema is None:
            return None
        return [
            p.removeprefix("/properties/") for p in schema.get("primaryIdentifier", [])
        ]

    def read_only(self, cfn_type: str) -> list[str]:
        """The type's top-level read-only properties: the attributes the service
        generates (a CloudFront domain, a function URL, a stream ARN)."""
        schema = self.schema(cfn_type) or {}
        names = [
            p.removeprefix("/properties/")
            for p in schema.get("readOnlyProperties", [])
            if isinstance(p, str) and p.startswith("/properties/")
        ]
        return [n for n in names if "/" not in n]

    def resolve(self, stack: str, value: Any) -> str | None:
        if isinstance(value, str):
            return value
        if not isinstance(value, dict) or len(value) != 1:
            return None
        if "Ref" in value:
            name = value["Ref"]
            res = self.by_key.get((stack, name))
            if res is not None:
                return res.physical_id or None
            if not stack:
                return None
            parent, _, child = stack.rpartition("/")
            nested = self.templates(parent).get("Resources", {}).get(child, {})
            passed = nested.get("Properties", {}).get("Parameters", {})
            return self.resolve(parent, passed[name]) if name in passed else None
        if "Fn::GetAtt" in value:
            target = value["Fn::GetAtt"]
            if isinstance(target, str):
                target = target.split(".", 1)
            if not isinstance(target, list) or len(target) != 2:
                return None
            res = self.by_key.get((stack, target[0]))
            if res is None or res.cfn_type == STACK_TYPE:
                return None
            key = (stack, target[0], target[1])
            if key not in self._attributes:
                props = read(self.cc, res.cfn_type, res.physical_id) or {}
                found = props.get(target[1])
                self._attributes[key] = found if isinstance(found, str) else None
            return self._attributes[key]
        return None

    def joined(self, res: Resource, names: tuple[str, ...], sep: str) -> str | None:
        """``names``' values from the resource's template properties, resolved
        against this side, joined with ``sep``; None when one cannot be resolved."""
        template = self.templates(res.stack).get("Resources", {}).get(res.logical_id)
        props = (template or {}).get("Properties", {})
        values = [
            self.resolve(res.stack, props[n]) if n in props else None for n in names
        ]
        if any(v is None for v in values):
            return None
        return sep.join(str(v) for v in values)

    def identifier(self, res: Resource) -> str | None:
        shape = JOINED_IDENTIFIERS.get(res.cfn_type)
        if shape is not None:
            return self.joined(res, *shape)
        names = self.primary(res.cfn_type)
        if not names or len(names) == 1:
            return res.physical_id
        if res.physical_id.count("|") == len(names) - 1:
            return res.physical_id
        if any("/" in n for n in names):
            return None
        template = self.templates(res.stack).get("Resources", {}).get(res.logical_id)
        props = (template or {}).get("Properties", {})
        values = [
            self.resolve(res.stack, props[n]) if n in props else None for n in names
        ]
        missing = [i for i, v in enumerate(values) if v is None]
        if len(missing) > 1:
            return None
        if missing:
            values[missing[0]] = res.physical_id
        return "|".join(str(v) for v in values)


def cfn_templates(cfn: Any, names: dict) -> Callable[[str], dict]:
    """``path -> template`` for the CloudFormation side, read once per stack. A
    stack CloudFormation has no template for, or a body that is not JSON, reads
    as an empty template; any other error stops the run."""
    cache: dict[str, dict] = {}

    def template(path: str) -> dict:
        if path not in cache:
            body: Any = {}
            try:
                body = cfn.get_template(
                    StackName=names[path], TemplateStage="Processed"
                )["TemplateBody"]
                if isinstance(body, str):
                    body = json.loads(body)
            except ValueError:  # a YAML body: nothing to resolve against
                body = {}
            except Exception as exc:  # noqa: BLE001 - narrowed below
                if _error_code(exc) != "ValidationException":
                    raise
                body = {}
            cache[path] = body if isinstance(body, dict) else {}
        return cache[path]

    return template


def policy_targets(template: dict, res: Resource) -> list[str] | None:
    """The logical ids a per-target policy's template applies it to, or None
    when one of them is not a ``Ref`` or ``GetAtt`` to a resource, so the
    policy cannot be traced to what was compared."""
    props = template.get("Resources", {}).get(res.logical_id, {}).get("Properties")
    if not isinstance(props, dict):
        return None
    out: list[str] = []
    for prop in POLICY_TARGET_PROPERTIES[res.cfn_type]:
        items = props.get(prop, [])
        if not isinstance(items, list):
            return None
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("Ref"), str):
                out.append(item["Ref"])
            elif isinstance(item, dict) and "Fn::GetAtt" in item:
                target = item["Fn::GetAtt"]
                name = target.split(".", 1)[0] if isinstance(target, str) else target[0]
                out.append(name)
            else:
                return None
    return out or None


def queue_policy(sqs: Any, url: str) -> str | None:
    """A queue's ``Policy`` attribute: Cloud Control's queue omits it."""
    return (
        sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["Policy"])
        .get("Attributes", {})
        .get("Policy")
    )


def is_custom(cfn_type: str) -> bool:
    return (
        cfn_type.startswith("Custom::")
        or cfn_type == "AWS::CloudFormation::CustomResource"
    )


def nested_placeholder(path: str, lower: bool = False) -> str:
    """The placeholder for the nested stack at ``path``: ``<STACK>`` followed by
    each logical id on the path, the shape Terraform's nested names have and
    CloudFormation's have before their random suffix. So a value the template
    builds as ``${AWS::StackName}-PATTERNSTACK`` reads the same on both sides as
    one holding the nested stack's own name. ``lower`` is for names a template
    lowercases (an S3 vector bucket's)."""
    parts = path.split("/") if path else []
    if lower:
        parts = [p.lower() for p in parts]
    return "".join(["<STACK>", *(f"-{p}" for p in parts)])


def name_substitutions(cfn_names: dict, tf_names: dict) -> list[tuple[str, str]]:
    """Each side's stack and nested stack names, as given and lowercased, with
    their placeholders."""
    out: list[tuple[str, str]] = []
    for path in sorted(set(cfn_names) | set(tf_names), key=len, reverse=True):
        for names in (cfn_names, tf_names):
            name = names.get(path, "")
            out.append((name, nested_placeholder(path)))
            if name.lower() != name:
                out.append((name.lower(), nested_placeholder(path, lower=True)))
    return out


def _generated_pair(a: Any, b: Any) -> bool:
    """Whether two values of one generated attribute are worth substituting:
    both strings, different, and each long enough not to be an ordinary word."""
    return (
        isinstance(a, str)
        and isinstance(b, str)
        and a != b
        and min(len(a), len(b)) >= MIN_ALIAS_LENGTH
    )


def _condition_operand(node: Any, params: dict[str, str]) -> str | None:
    """A ``Fn::Equals`` operand's value: a literal, or a ``Ref`` to a parameter
    or pseudo parameter the stack reports. None for anything else."""
    if isinstance(node, str):
        return node
    if isinstance(node, dict) and len(node) == 1 and isinstance(node.get("Ref"), str):
        return params.get(node["Ref"])
    return None


def evaluate_condition(
    expr: Any,
    conditions: dict,
    params: dict[str, str],
    seen: frozenset[str] = frozenset(),
) -> bool | None:
    """A template condition's value from the stack's parameters, or None when
    it cannot be told: an operand that is not a literal or a reported
    parameter, a function other than ``Fn::Equals``, ``Fn::Not``, ``Fn::And``,
    ``Fn::Or`` and ``Condition``, or a condition that names itself."""
    if not isinstance(expr, dict) or len(expr) != 1:
        return None
    ((fn, arg),) = expr.items()
    if fn == "Condition":
        if not isinstance(arg, str) or arg in seen or arg not in conditions:
            return None
        return evaluate_condition(conditions[arg], conditions, params, seen | {arg})
    if not isinstance(arg, list):
        return None
    if fn == "Fn::Equals" and len(arg) == 2:
        a, b = (_condition_operand(x, params) for x in arg)
        return None if a is None or b is None else a == b
    if fn == "Fn::Not" and len(arg) == 1:
        inner = evaluate_condition(arg[0], conditions, params, seen)
        return None if inner is None else not inner
    if fn in ("Fn::And", "Fn::Or") and arg:
        values = [evaluate_condition(x, conditions, params, seen) for x in arg]
        # Or is decided by one true operand and And by one false one, whatever
        # the others are; otherwise one unknown operand leaves it unknown.
        decisive = fn == "Fn::Or"
        if decisive in values:
            return decisive
        return None if None in values else not decisive
    return None


def resolve_conditions(conditions: Any, params: dict[str, str]) -> dict[str, bool]:
    """Each condition of a template section that the parameters decide."""
    if not isinstance(conditions, dict):
        return {}
    out: dict[str, bool] = {}
    for name in conditions:
        value = evaluate_condition({"Condition": name}, conditions, params)
        if value is not None:
            out[name] = value
    return out


def stack_parameters(cfn: Any, stack_name: str) -> dict[str, str]:
    """A CloudFormation stack's parameter values, by key, and the pseudo
    parameters its ARN carries. A NoEcho parameter's masked value is left out,
    so a condition on it stays unknown."""
    stack = cfn.describe_stacks(StackName=stack_name)["Stacks"][0]
    out: dict[str, str] = {}
    for p in stack.get("Parameters") or []:
        value = p.get("ResolvedValue", p.get("ParameterValue"))
        if isinstance(value, str) and value != "****":
            out[p["ParameterKey"]] = value
    parts = str(stack.get("StackId", "")).split(":")
    if len(parts) >= 6 and parts[0] == "arn":
        out["AWS::Partition"], out["AWS::Region"], out["AWS::AccountId"] = (
            parts[1],
            parts[3],
            parts[4],
        )
    return out


def _is_literal(node: Any) -> bool:
    """A template value that reads the same in every deployment."""
    if isinstance(node, (str, int, float, bool)):
        return True
    return node == {"Ref": "AWS::NoValue"}


def _custom_attribute(
    node: Any, conditions: dict[str, bool] | None = None
) -> tuple[str, str] | None:
    """``(logical id, attribute)`` a template value takes with ``GetAtt``.

    Through an ``Fn::If`` only the branch the deployment took counts: the one
    its condition, in ``conditions``, selects. When the condition is not known
    the ``GetAtt`` branch counts only if the other branch is a literal, which
    is the same on both sides and so never one of two values that differ. A
    branch that refers to another resource (``!Ref CustomerManagedEncryptionKey``
    beside ``!GetAtt CustomerManagedKmsKeyCheckG2.KeyArn``) makes the attribute
    unknown, so the values are compared through that resource's own
    placeholder instead of being named after an attribute nothing read."""
    conditions = conditions or {}
    if not isinstance(node, dict) or len(node) != 1:
        return None
    if "Fn::GetAtt" in node:
        target = node["Fn::GetAtt"]
        if isinstance(target, str):
            target = target.split(".", 1)
        if isinstance(target, list) and len(target) == 2:
            if all(isinstance(t, str) for t in target):
                return (target[0], target[1])
        return None
    if "Fn::If" in node:
        branches = node["Fn::If"]
        if not (isinstance(branches, list) and len(branches) == 3):
            return None
        name, when_true, when_false = branches
        taken = conditions.get(name) if isinstance(name, str) else None
        if taken is not None:
            return _custom_attribute(when_true if taken else when_false, conditions)
        for branch, other in ((when_true, when_false), (when_false, when_true)):
            attr = _custom_attribute(branch, conditions)
            if attr is not None and _is_literal(other):
                return attr
    return None


def _key_id(value: str) -> str:
    """A KMS key ARN's key id; any other value as it is."""
    key = KMS_KEY_ARN.match(value)
    return key.group(1) if key else value


def custom_attribute_values(
    template_props: Any,
    left: Any,
    right: Any,
    is_custom_target: Callable[[str], str | None],
    conditions: dict[str, bool] | None = None,
    named: frozenset[str] | set[str] = frozenset(),
) -> list[tuple[str, str, str]]:
    """``(cfn value, terraform value, placeholder)`` for each value both reads
    hold where the template takes an attribute of a custom resource: Cloud
    Control cannot read the custom resource, so its attribute (a Bedrock Data
    Automation project ARN) is recognised where the template uses it. Only maps
    are followed; the two values must differ and both be strings. ``conditions``
    decides which branch of an ``Fn::If`` was taken (``_custom_attribute``). A
    value that is already a name in ``named`` (a paired physical id, or the key
    id of a key ARN that is one) keeps that name: it is a resource the
    comparison knows, not the custom resource's attribute."""
    out: list[tuple[str, str, str]] = []
    if not (isinstance(template_props, dict) and isinstance(left, dict)):
        return out
    if not isinstance(right, dict):
        return out
    for key, node in template_props.items():
        if key not in left or key not in right:
            continue
        attr = _custom_attribute(node, conditions)
        if attr is not None:
            identity = is_custom_target(attr[0])
            a, b = left[key], right[key]
            if (
                identity
                and _generated_pair(a, b)
                and _key_id(a) not in named
                and _key_id(b) not in named
            ):
                out.append((a, b, f"<{identity}.{attr[1]}>"))
            continue
        out.extend(
            custom_attribute_values(
                node, left[key], right[key], is_custom_target, conditions, named
            )
        )
    return out


def compare(
    cfn_side: tuple[list[Resource], dict],
    tf_side: tuple[list[Resource], dict],
    cc: Any,
    lam: Any,
    baseline: list[dict],
    log: Callable[[str], None] = print,
    cfn: Any = None,
    sqs: Any = None,
) -> Report:
    """Compare the two sides. ``cfn`` (a CloudFormation client) is what builds
    compound Cloud Control identifiers; without it every resource is read by
    its physical id. ``sqs`` reads each queue's policy, which is how an
    ``AWS::SQS::QueuePolicy`` is compared; without it a queue policy is a
    resource only in CloudFormation."""
    report = Report()

    def compared_type(r: Resource) -> bool:
        return not is_custom(r.cfn_type) and r.cfn_type not in NOT_COMPARED_TYPES

    cfn_res = {(r.stack, r.logical_id): r for r in cfn_side[0] if compared_type(r)}
    tf_res = {(r.stack, r.logical_id): r for r in tf_side[0] if compared_type(r)}
    per_target = [
        cfn_res[k]
        for k in sorted(set(cfn_res) - set(tf_res))
        if cfn_res[k].cfn_type in PER_TARGET_POLICY_TYPES
    ]
    report.only_cfn = sorted(
        cfn_res[k].identity
        for k in set(cfn_res) - set(tf_res)
        if cfn_res[k].cfn_type not in PER_TARGET_POLICY_TYPES
    )
    report.only_tf = sorted(tf_res[k].identity for k in set(tf_res) - set(cfn_res))
    by_translation = one_sided_by_translation()
    for side, listed in (("cfn", report.only_cfn), ("terraform", report.only_tf)):
        known = [i for i in listed if "/" not in i and i in by_translation[side]]
        for identity in known:
            listed.remove(identity)
            report.by_translation.append(
                f"{identity} (only in "
                f"{'CloudFormation' if side == 'cfn' else 'Terraform'})"
            )
    report.by_translation.sort()
    pairs = [(cfn_res[k], tf_res[k]) for k in sorted(set(cfn_res) & set(tf_res))]
    subs = name_substitutions(cfn_side[1], tf_side[1])
    # Every resource both sides hold names a placeholder, custom resources
    # included: they are not compared, but their ids (a knowledge base's, say)
    # appear in the properties of resources that are.
    cfn_all = {(r.stack, r.logical_id): r for r in cfn_side[0]}
    tf_all = {(r.stack, r.logical_id): r for r in tf_side[0]}
    both = sorted(set(cfn_all) & set(tf_all))
    for k in both:
        a, b = cfn_all[k], tf_all[k]
        subs.append((a.physical_id, f"<{a.identity}>"))
        subs.append((b.physical_id, f"<{a.identity}>"))
    for k in both:
        a, b = cfn_all[k], tf_all[k]
        if a.cfn_type == STACK_TYPE:
            continue  # a stack ARN ends in its id, or in "terraform"
        subs.extend((alias, f"<{a.identity}>") for alias in aliases(a.physical_id))
        subs.extend((alias, f"<{a.identity}>") for alias in aliases(b.physical_id))
    #: Every name a paired resource already has: a value holding one is that
    #: resource, never a custom resource's attribute.
    paired_names = {old for old, _ in subs if old}
    ids_cfn = ids_tf = None
    templates: Callable[[str], dict] = lambda _path: {}  # noqa: E731
    if cfn is not None:
        templates = cfn_templates(cfn, cfn_side[1])
        ids_cfn = Identifiers(cfn, cc, cfn_side, templates)
        ids_tf = Identifiers(cfn, cc, tf_side, templates)

    def ident(side: Identifiers | None, res: Resource) -> str | None:
        return side.identifier(res) if side else res.physical_id

    def custom_target(stack: str) -> Callable[[str], str | None]:
        def found(logical_id: str) -> str | None:
            a, b = cfn_all.get((stack, logical_id)), tf_all.get((stack, logical_id))
            if a and b and is_custom(a.cfn_type):
                return a.identity
            return None

        return found

    #: Stacks holding a custom resource on both sides: the only ones whose
    #: template is read to recognise a custom resource's attributes.
    custom_stacks = {
        k[0]
        for k in both
        if is_custom(cfn_all[k].cfn_type) and is_custom(tf_all[k].cfn_type)
    }
    unread_templates: dict[str, dict] = {}

    def custom_template(stack: str) -> dict:
        """The stack's template, for its custom resources' attributes. A read
        that fails is reported and leaves those attributes unrecognised, so
        the values holding them are reported as differences: a failure here
        can only add findings, never hide one, and it does not stop the run."""
        if stack not in custom_stacks or cfn is None or stack in unread_templates:
            return {}
        try:
            return templates(stack)
        except Exception as exc:  # noqa: BLE001 - reported, the run goes on
            unread_templates[stack] = {}
            log(
                f"template of {stack or 'the main stack'} not read ({exc}); "
                "custom resource attributes in it are compared as written"
            )
            return {}

    condition_values: dict[str, dict[str, bool]] = {}

    def stack_conditions(stack: str) -> dict[str, bool]:
        """The conditions of the CloudFormation stack at ``stack`` that its
        parameters decide, for the ``Fn::If`` branches around a custom
        resource's attribute. The Terraform side is assumed to take the same
        branches, since the tier deploys both with the same parameters. A read
        that fails is reported and leaves every condition unknown, which can
        only leave values compared as written, never hide a difference."""
        if stack not in condition_values:
            found: dict[str, bool] = {}
            section = custom_template(stack).get("Conditions")
            if section and cfn is not None and stack in cfn_side[1]:
                try:
                    params = stack_parameters(cfn, cfn_side[1][stack])
                except Exception as exc:  # noqa: BLE001 - reported, the run goes on
                    log(
                        f"parameters of {stack or 'the main stack'} not read ({exc}); "
                        "its conditions are treated as unknown"
                    )
                else:
                    found = resolve_conditions(section, params)
            condition_values[stack] = found
        return condition_values[stack]

    used: set[tuple[str, str]] = set()
    #: (stack, logical id) of each pair compared, and of each queue whose
    #: policy was read on both sides.
    compared_ids: set[tuple[str, str]] = set()
    policy_read: set[tuple[str, str]] = set()
    #: Every pair read, compared once all are read: a generated attribute of
    #: one (a CloudFront domain) is a placeholder in the others (a bucket's
    #: CORS origins), so the substitutions are complete only then.
    read_pairs: list[tuple[Resource, dict, dict]] = []
    for a, b in pairs:
        if a.cfn_type == STACK_TYPE:
            continue
        if a.cfn_type != b.cfn_type:
            report.differences.append(
                (a.identity, "Type", f"{a.cfn_type} vs {b.cfn_type}")
            )
            continue
        ids = (ident(ids_cfn, a), ident(ids_tf, b))
        if not all(ids):
            # The template does not give enough of the primary identifier (an
            # AWS::Glue::Table names its table inside TableInput and its
            # catalogue through a pseudo parameter): a limit of this tool,
            # listed like a type Cloud Control cannot read.
            report.unreadable.append(
                f"{a.identity} ({a.cfn_type}, identifier not built)"
            )
            continue
        if a.cfn_type in JOINED_IDENTIFIERS:
            # The built id names the resource as its physical id does, and the
            # resource's own Id property holds it.
            subs.extend((built, f"<{a.identity}>") for built in ids)
        left, right = (
            read_or_refused(cc, a.cfn_type, ids[0]),
            read_or_refused(cc, b.cfn_type, ids[1]),
        )
        if REFUSED in (left, right):
            report.refused.append(f"{a.identity} ({a.cfn_type})")
            continue
        if not isinstance(left, dict) or not isinstance(right, dict):
            report.unreadable.append(f"{a.identity} ({a.cfn_type})")
            continue
        if a.cfn_type == "AWS::Lambda::Function":
            for side, name in ((left, a.physical_id), (right, b.physical_id)):
                code = lam.get_function(FunctionName=name)["Code"]
                side["Code"] = {
                    "ImageUri": code.get("ImageUri"),
                    "Location": "<s3>" if "Location" in code else None,
                }
        if a.cfn_type == "AWS::SQS::Queue" and sqs is not None:
            try:
                policies = (
                    queue_policy(sqs, a.physical_id),
                    queue_policy(sqs, b.physical_id),
                )
            except Exception:  # noqa: BLE001 - listed, the rest still compared
                # The rest of the queue is still compared; the policy is listed
                # on its own, and a queue policy on this queue is not counted as
                # compared through it.
                report.policy_unread.append(a.identity)
            else:
                policy_read.add((a.stack, a.logical_id))
                for side, policy in zip((left, right), policies):
                    if policy:
                        side["Policy"] = policy
        read_pairs.append((a, left, right))
        # A generated attribute: a read-only property in the type's schema.
        for prop in ids_cfn.read_only(a.cfn_type) if ids_cfn else []:
            if _generated_pair(left.get(prop), right.get(prop)):
                tag = f"<{a.identity}.{prop}>"
                subs.extend(((left[prop], tag), (right[prop], tag)))
        # An attribute of a custom resource, where the template reads it.
        template = custom_template(a.stack).get("Resources", {}).get(a.logical_id)
        for x, y, tag in custom_attribute_values(
            (template or {}).get("Properties"),
            left,
            right,
            custom_target(a.stack),
            stack_conditions(a.stack) if template else None,
            paired_names,
        ):
            subs.extend(((x, tag), (y, tag)))
    names = Substitutions(subs)
    for a, left, right in read_pairs:
        report.compared += 1
        compared_ids.add((a.stack, a.logical_id))
        same = SAME_CONFIGURATION_READERS.get(a.cfn_type)
        if same is not None:
            left, right = same(left), same(right)
        found = diff(normalise(left, names), normalise(right, names))
        unexplained = []
        for prop, text in found:
            key = explained_by(baseline, a.cfn_type, prop)
            if key:
                used.add(key)
                report.explained.append((a.identity, prop, text))
            else:
                unexplained.append((a.identity, prop, text))
        report.differences.extend(unexplained)
        log(
            f"{a.identity} ({a.cfn_type}): "
            + ("same" if not unexplained else f"{len(unexplained)} difference(s)")
        )
        for _, prop, text in unexplained:
            log(f"    {prop}: {text}")
    templates_cfn = templates if cfn is not None else None
    for res in per_target:
        done = policy_read if res.cfn_type == "AWS::SQS::QueuePolicy" else compared_ids
        targets = (
            policy_targets(templates_cfn(res.stack), res)
            if templates_cfn is not None
            else None
        )
        if targets and all((res.stack, t) in done for t in targets):
            report.through_target.append(
                f"{res.identity} ({res.cfn_type}: "
                f"{PER_TARGET_POLICY_TYPES[res.cfn_type]})"
            )
        else:
            report.only_cfn.append(res.identity)
    report.only_cfn.sort()
    report.stale = sorted({(e["type"], e["path"]) for e in baseline} - used)
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cfn-stack", required=True)
    ap.add_argument("--tf-stack", required=True, help="the Terraform label stack")
    ap.add_argument("--region")
    ap.add_argument("--baseline", type=Path, default=BASELINE)
    args = ap.parse_args(argv)
    import boto3

    session = boto3.Session(region_name=args.region)
    cfn = session.client("cloudformation")
    baseline = json.loads(args.baseline.read_text())["entries"]
    report = compare(
        cfn_tree(cfn, args.cfn_stack),
        tf_tree(cfn, session.client("s3"), args.tf_stack),
        session.client("cloudcontrol"),
        session.client("lambda"),
        baseline,
        cfn=cfn,
        sqs=session.client("sqs"),
    )
    print(
        f"\n{report.compared} resources compared; {len(report.differences)} "
        f"unexplained and {len(report.explained)} explained difference(s)"
    )
    for label, items in (
        ("only in CloudFormation", report.only_cfn),
        ("only in Terraform", report.only_tf),
        ("compared through their targets", report.through_target),
        ("not readable through Cloud Control", report.unreadable),
        (
            "queues compared without their policy (SQS read failed)",
            report.policy_unread,
        ),
        ("identifier not built or refused by Cloud Control", report.refused),
        ("stale baseline entries", report.stale),
        ("on one side by translation (not a finding)", report.by_translation),
    ):
        if items:
            print(f"{label}: {len(items)}")
            for i in items:
                print(f"    {i}")
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
