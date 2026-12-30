# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Write the upgrade neutraliser into every extension (feature) template.

An extension's upgrade from a release whose functions were zip files is the same
problem the main stack's upgrade is (``UpgradeNeutraliser`` in ``template.yaml``,
``scripts/upgrade_neutraliser_targets.py``): the release renames or removes each
custom resource, and CloudFormation then sends the previous one a Delete in
``UPDATE_COMPLETE_CLEANUP_IN_PROGRESS`` that runs the previous release's code. For
an extension that Delete is ``RegisterFeatureResource``'s, which unregisters the
extension and removes its configuration preset (for pii-anonymizer, silently turning
redaction off), and for two extensions an image build's or an AgentCore runtime's,
which would delete what the new release has just adopted. So every extension
template carries the same neutraliser, the same function source
(``src/lambda/upgrade_neutraliser``) as the main stack's, with three differences:

* it finds the stack's functions by the ``aws:cloudformation:stack-id`` tag
  (``FindFunctionsBy: stack-id-tag``), because CloudFormation shortens a long stack
  name in the function names it generates, and its Lambda permissions are scoped by
  the same tag rather than by a name;
* its pass-through list is empty: no previous Delete of an extension is wanted;
* its targets are the functions that backed a custom resource in any supported
  release of that extension's template, or in this one.

This module computes those targets and writes the resources between the
``# BEGIN feature-upgrade-neutraliser`` and ``# END feature-upgrade-neutraliser``
lines of each template, ordered after every other resource (``DependsOn`` for the
unconditional ones, an ``OrderAfter`` property of ``Fn::If`` references for the
conditional ones, because ``DependsOn`` cannot name a resource whose condition is
false). The released side is read from git tags; a clone without tags uses
``SNAPSHOT``, which ``--write-snapshot`` regenerates.

Usage::

    python3 scripts/feature_upgrade_neutraliser.py --write           # the templates
    python3 scripts/feature_upgrade_neutraliser.py --check           # exit 1 if stale
    python3 scripts/feature_upgrade_neutraliser.py --write-snapshot  # the released side

An extension template outside the checkout (an out-of-tree extension, published
with ``idp-feature-cli publish --platform-checkout``) is written or checked with
``--template``, run from the checkout it is published with::

    python3 <checkout>/scripts/feature_upgrade_neutraliser.py --write \\
        --template features/<name>/template.yaml [--platform-checkout <checkout>] \\
        [--released-ref v1.2.0 ...] [--released-backer RegisterFeatureFunction ...]

Its block names the function source as
``${IDP_PLATFORM_CHECKOUT}/src/lambda/upgrade_neutraliser``, which the publish
resolves against the named checkout. Its released side is not in this checkout's
tags: ``--released-ref`` reads the template at a ref of its own repository, and
``--released-backer`` names a function directly; the template's current
custom-resource functions are always targets.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import git_revisions  # noqa: E402
import image_inventory  # noqa: E402

SUPPORTED_FROM = (0, 5, 16)
SNAPSHOT = REPO_ROOT / "scripts" / "feature_upgrade_neutraliser_sources.json"
HOST_TEMPLATE = "feature-platform/main-stack-extensions/template.yaml"
#: Extension templates with no function of their own to neutralise.
NOT_EXTENSIONS = ("feature-platform/seller-entitlement-service/template.yaml",)
BEGIN = "  # BEGIN feature-upgrade-neutraliser"
END = "  # END feature-upgrade-neutraliser"
NEUTRALISER_RESOURCES = (
    "UpgradeNeutraliserFunctionLogGroup",
    "UpgradeNeutraliserRole",
    "UpgradeNeutraliserFunction",
    "UpgradeNeutraliser",
)
#: The neutraliser's function source, relative to the checkout.
NEUTRALISER_SOURCE = "src/lambda/upgrade_neutraliser"
#: Names the checkout when ``--platform-checkout`` does not (as for publish).
PLATFORM_CHECKOUT_VARIABLE = "IDP_PLATFORM_CHECKOUT"
#: The same source as an extension template outside the checkout names it.
OUT_OF_TREE_NEUTRALISER_SOURCE = (
    image_inventory.PLATFORM_CHECKOUT_PREFIX + NEUTRALISER_SOURCE
)
_RELEASE_TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
_TEMPLATE = re.compile(r"^(feature-platform/[^/]+)/template\.ya?ml$")


def _git(*args: str) -> str:
    """The output of ``git <args>`` in ``REPO_ROOT``; any failure raises GitError.

    No call here expects a non-zero exit: ``tag -l`` and ``ls-tree`` answer an empty
    result with exit zero, and ``show`` reads only paths ``ls-tree`` listed at the
    same tag. A tag whose objects this clone lacks therefore stops the walk instead
    of reading as a release with no extension templates (#2758)."""
    return git_revisions.git(REPO_ROOT, *args)


def extension_templates() -> list[str]:
    return [
        t
        for t in image_inventory._tracked(
            image_inventory.FEATURE_TEMPLATE_GLOB, REPO_ROOT
        )
        if t != HOST_TEMPLATE and t not in NOT_EXTENSIONS
    ]


def custom_resource_backers(document: dict[str, Any]) -> set[str]:
    """Logical ids of the functions that serve a custom resource of ``document``."""
    resources = document.get("Resources") or {}
    backers = set()
    for body in resources.values():
        kind = str((body or {}).get("Type") or "")
        if not (
            kind.startswith("Custom::") or kind == "AWS::CloudFormation::CustomResource"
        ):
            continue
        token = ((body or {}).get("Properties") or {}).get("ServiceToken")
        target = None
        if isinstance(token, dict) and len(token) == 1:
            ((_tag, value),) = token.items()
            if isinstance(value, str):
                target = value.split(".")[0]
            elif isinstance(value, list) and value:
                target = str(value[0])
        if (
            target
            and (resources.get(target) or {}).get("Type")
            in image_inventory.FUNCTION_TYPES
        ):
            backers.add(target)
    return backers


def released_tags() -> list[str]:
    tags = []
    for tag in _git("tag", "-l", "v*").split():
        match = _RELEASE_TAG.match(tag)
        if match and tuple(int(g) for g in match.groups()) >= SUPPORTED_FROM:
            tags.append(tag)
    return sorted(tags, key=lambda t: tuple(int(g) for g in t[1:].split(".")))


def released_backers() -> dict[str, list[str]] | None:
    """``{extension directory: backer logical ids}`` over the released tags, or None."""
    tags = released_tags()
    if not tags:
        return None
    found: dict[str, set[str]] = {}
    for tag in tags:
        for path in _git(
            "ls-tree", "-r", "-z", "--name-only", tag, "feature-platform"
        ).split("\0"):
            match = _TEMPLATE.match(path)
            if not match or path == HOST_TEMPLATE or path in NOT_EXTENSIONS:
                continue
            text = _git("show", f"{tag}:{path}")
            # A release from 0.7.0 declares the neutraliser and the image bootstrap
            # too, and the bootstrap is still a zip function: never a target.
            backers = current_backers(image_inventory.load_text(text))
            found.setdefault(match.group(1), set()).update(backers)
    return {k: sorted(v) for k, v in sorted(found.items())}


def snapshot() -> dict[str, list[str]]:
    data = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    return {k: list(v) for k, v in data["backers"].items()}


def targets_for(template: str, released: dict[str, list[str]]) -> list[str]:
    directory = template.rsplit("/", 1)[0]
    current = current_backers(image_inventory.load_template(template, REPO_ROOT))
    return sorted(set(released.get(directory, [])) | current)


def current_backers(document: dict[str, Any]) -> set[str]:
    """The custom-resource functions of ``document`` the neutraliser targets: all but
    the neutraliser's own and the image bootstrap's, which a template of this release
    and of every release from 0.7.0 declares, and which the neutraliser must never
    shim (the bootstrap is a live zip function)."""
    current = custom_resource_backers(document)
    current.discard("UpgradeNeutraliserFunction")
    current.discard("ImageBootstrapFunction")
    return current


def waits_for(body: Any) -> bool:
    """Whether a resource is ordered after the neutraliser (``DependsOn`` names it).

    An extension's renamed custom resources (``RegisterFeatureResourceG2``, and the
    data generator's ``GeneratorAgentRuntimeG2``) re-register the extension, or adopt
    its runtime, on Create, and a rollback does not undo that: their rollback Delete
    keeps what they adopted. Ordering them after the neutraliser means a failure of
    the neutraliser (or of anything before it) rolls the update back before the
    registration is touched, which a live rollback showed it otherwise is.
    """
    depends = (body or {}).get("DependsOn") or []
    if isinstance(depends, str):
        depends = [depends]
    return "UpgradeNeutraliser" in depends


def _references(value: Any, names: set[str]) -> set[str]:
    """The resource names ``value`` refers to through Ref, GetAtt or Sub."""
    found: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if key in ("!Ref", "Ref") and isinstance(item, str):
                found.add(item)
            elif key in ("!GetAtt", "Fn::GetAtt"):
                target = item.split(".")[0] if isinstance(item, str) else item[0]
                found.add(str(target))
            elif key in ("!Sub", "Fn::Sub"):
                text = item if isinstance(item, str) else item[0]
                found.update(
                    re.findall(r"\$\{([A-Za-z0-9]+)(?:\.[A-Za-z0-9.]+)?\}", text)
                )
                found |= _references(item if not isinstance(item, str) else {}, names)
            else:
                found |= _references(item, names)
    elif isinstance(value, list):
        for item in value:
            found |= _references(item, names)
    return found & names


#: The event property, per SAM event type, naming a resource that SAM rewrites to
#: refer to the function or state machine the event belongs to: an ``HttpApi`` or
#: ``Api`` event writes its route's integration into the API's definition, an ``S3``
#: event the bucket's notification configuration, a ``Cognito`` event the pool's
#: trigger. The other event types generate resources of the function's own (a
#: permission, a rule, a mapping).
SAM_EVENT_TARGETS = {
    "HttpApi": "ApiId",
    "Api": "RestApiId",
    "S3": "Bucket",
    "Cognito": "UserPool",
}
#: The SAM resource types whose ``Events`` SAM expands.
SAM_EVENT_SOURCES = ("AWS::Serverless::Function", "AWS::Serverless::StateMachine")
#: The API SAM creates for an ``HttpApi`` or ``Api`` event that names none, and the
#: SAM resource type whose ``Globals`` section applies to it.
SAM_IMPLICIT_APIS = {
    "HttpApi": ("ServerlessHttpApi", "AWS::Serverless::HttpApi"),
    "Api": ("ServerlessRestApi", "AWS::Serverless::Api"),
}
#: The Globals section that applies to each SAM resource type
#: (``samtranslator.plugins.globals.globals.Globals.supported_properties``).
SAM_GLOBALS = {
    "AWS::Serverless::Function": "Function",
    "AWS::Serverless::Api": "Api",
    "AWS::Serverless::HttpApi": "HttpApi",
    "AWS::Serverless::SimpleTable": "SimpleTable",
    "AWS::Serverless::StateMachine": "StateMachine",
    "AWS::Serverless::LayerVersion": "LayerVersion",
    "AWS::Serverless::CapacityProvider": "CapacityProvider",
    "AWS::Serverless::WebSocketApi": "WebSocketApi",
}


#: The one custom resource the neutraliser may need: its image is copied by it.
NEUTRALISER_OWN_PREREQUISITES = frozenset({"ImageBootstrap"})


class NeutraliserCycle(ValueError):
    """The template's ordering cannot be written safely: it would close a
    dependency cycle, or create a custom resource before the neutraliser."""


def _events(body: dict[str, Any]) -> list[dict[str, Any]]:
    if body.get("Type") not in SAM_EVENT_SOURCES:
        return []
    events = (body.get("Properties") or {}).get("Events") or {}
    if not isinstance(events, dict):
        return []
    return [e for e in events.values() if isinstance(e, dict)]


def implicit_apis(resources: dict[str, Any]) -> dict[str, str]:
    """``{name: SAM resource type}`` of the APIs SAM creates for events naming none."""
    found: dict[str, str] = {}
    for body in resources.values():
        for event in _events(body if isinstance(body, dict) else {}):
            kind = str(event.get("Type"))
            key = SAM_EVENT_TARGETS.get(kind)
            if kind in SAM_IMPLICIT_APIS and not (event.get("Properties") or {}).get(
                key
            ):
                name, api_type = SAM_IMPLICIT_APIS[kind]
                found[name] = api_type
    return {n: t for n, t in found.items() if n not in resources}


def dependency_edges(
    resources: dict[str, Any], globals_: dict[str, Any] | None = None
) -> dict[str, set[str]]:
    """``{resource: the resources it depends on}``, as CloudFormation will see them.

    What the source template says (``Ref``, ``Fn::GetAtt``, ``Fn::Sub``,
    ``DependsOn``), plus what SAM adds when it expands it: the ``Globals`` that apply
    to a resource's type, the edges :data:`SAM_EVENT_TARGETS` describes, from an
    event's target to the function or state machine it belongs to, and the APIs SAM
    creates for events that name none (:data:`SAM_IMPLICIT_APIS`), which other
    resources may refer to by their generated names. Without those, an API the
    neutraliser waits for can depend, once expanded, on a function that waits for the
    neutraliser, which CloudFormation refuses as a circular dependency.
    """
    implicit = implicit_apis(resources)
    names = set(resources) | set(implicit)
    globals_ = globals_ or {}
    edges: dict[str, set[str]] = {}

    def inherited(resource_type: str) -> set[str]:
        section = SAM_GLOBALS.get(resource_type)
        return _references(globals_.get(section) or {}, names) if section else set()

    for name, body in resources.items():
        body = body if isinstance(body, dict) else {}
        depends = body.get("DependsOn") or []
        depends = [depends] if isinstance(depends, str) else list(depends)
        edges.setdefault(name, set())
        edges[name] |= (
            _references(body, names)
            | (set(depends) & names)
            | inherited(str(body.get("Type")))
        ) - {name}
    for name, api_type in implicit.items():
        edges.setdefault(name, set())
        edges[name] |= inherited(api_type) - {name}
    for name, body in resources.items():
        for event in _events(body if isinstance(body, dict) else {}):
            kind = str(event.get("Type"))
            key = SAM_EVENT_TARGETS.get(kind)
            target = (event.get("Properties") or {}).get(key) if key else None
            if key and not target and kind in SAM_IMPLICIT_APIS:
                referenced = {SAM_IMPLICIT_APIS[kind][0]}
            else:
                referenced = _references({"x": target}, names)
            for api in referenced - {name}:
                edges.setdefault(api, set()).add(name)
    return edges


def neutraliser_prerequisites(
    resources: dict[str, Any], globals_: dict[str, Any] | None = None
) -> set[str]:
    """The neutraliser's function, role and log group and all they depend on.

    None of these can be ordered after the neutraliser: ``UpgradeNeutraliser``
    (which depends on every other resource by design) is the one left out.
    """
    edges = dependency_edges(resources, globals_)
    found: set[str] = set()
    pending = [
        n for n in NEUTRALISER_RESOURCES if n in resources and n != "UpgradeNeutraliser"
    ]
    while pending:
        name = pending.pop()
        if name not in found:
            found.add(name)
            pending.extend(edges.get(name, set()) - found)
    return found


def created_before_it(document: dict[str, Any]) -> list[str]:
    """The custom resources the neutraliser itself needs, so created before it.

    Recorded in the block (``Metadata.IdpUpgradeNeutraliser.CreatedBeforeIt``): such a
    custom resource cannot wait for the neutraliser, even when it is new since a
    released version, without closing a cycle.
    """
    resources = document.get("Resources") or {}
    needed = neutraliser_prerequisites(resources, document.get("Globals"))
    return sorted(
        n
        for n in needed
        if str((resources.get(n) or {}).get("Type") or "").startswith("Custom::")
        or (resources.get(n) or {}).get("Type") == "AWS::CloudFormation::CustomResource"
    )


def after_neutraliser(
    resources: dict[str, Any], globals_: dict[str, Any] | None = None
) -> set[str]:
    """The resources that wait for the neutraliser, and everything that depends on one,
    over :func:`dependency_edges` (so including the edges SAM adds)."""
    edges = dependency_edges(resources, globals_)
    later = {n for n, b in resources.items() if waits_for(b)}
    changed = True
    while changed:
        changed = False
        for name, uses in edges.items():
            if name not in later and uses & later:
                later.add(name)
                changed = True
    return later


def _repository(resources: dict[str, Any]) -> str:
    (name,) = [
        n
        for n, b in resources.items()
        if (b or {}).get("Type") == "AWS::ECR::Repository"
    ]
    return name


def block(
    template: str, text: str, targets: list[str], source: str = NEUTRALISER_SOURCE
) -> str:
    """The neutraliser's resources for ``text``; ``source`` is its image source,
    which an extension outside the checkout names through the checkout
    (:data:`OUT_OF_TREE_NEUTRALISER_SOURCE`)."""
    document = image_inventory.load_text(_without_block(text))
    resources = document.get("Resources") or {}
    params = document.get("Parameters") or {}
    repository = _repository(resources)
    retention = "!Ref LogRetentionDays" if "LogRetentionDays" in params else "30"
    # A renamed custom resource waits for the neutraliser instead (see waits_for), and
    # so does whatever refers to one; naming those here would close a cycle.
    later = after_neutraliser(resources, document.get("Globals"))
    resources = {n: b for n, b in resources.items() if n not in later}
    unconditional = sorted(
        n for n, b in resources.items() if not (b or {}).get("Condition")
    )
    conditional = sorted(
        (str(b["Condition"]), n)
        for n, b in resources.items()
        if (b or {}).get("Condition")
    )
    lines = [
        BEGIN + " (written by python3 scripts/feature_upgrade_neutraliser.py --write)",
        "  ###########################################################################",
        "  # Upgrade neutraliser: on an upgrade from a release whose functions were zip",
        "  # files, CloudFormation sends each renamed or removed custom resource a",
        "  # Delete that runs the previous release's code (for RegisterFeatureResource,",
        "  # an unregister). This resource runs after every other one, and attaches a",
        "  # shim to each previous-release function behind a custom resource so that",
        "  # those Deletes are answered without acting; a rollback removes it again.",
        "  # The same function as the main stack's UpgradeNeutraliser",
        "  # (src/lambda/upgrade_neutraliser). It finds this stack's functions by their",
        "  # aws:cloudformation:stack-id tag, because CloudFormation shortens a long",
        "  # stack name in the names it generates, and may act only on those.",
        "  ###########################################################################",
        "  UpgradeNeutraliserFunctionLogGroup:",
        "    Type: AWS::Logs::LogGroup",
        "    Properties:",
        "      LogGroupName: !Sub '/${AWS::StackName}/lambda/UpgradeNeutraliserFunction'",
        f"      RetentionInDays: {retention}",
        # The host's key, read through the host-value pair (idp_feature_sdk.host_values).
        "      KmsKeyId: !If [HostValuesFromSsm, !Sub '{{resolve:ssm:/idp/${MainStackName}/CustomerManagedEncryptionKeyArn}}', { 'Fn::ImportValue': !Sub '${MainStackName}-CustomerManagedEncryptionKeyArn' }]",
        "",
        "  UpgradeNeutraliserRole:",
        "    Type: AWS::IAM::Role",
        "    Metadata:",
        "      cfn_nag:",
        "        rules_to_suppress:",
        "          - id: W11",
        '            reason: "tag:GetResources supports no resource-level permissions; the function actions are scoped by this stack\'s stack-id tag"',
        "    Properties:",
        "      PermissionsBoundary: !If [HasPermissionsBoundary, !Ref PermissionsBoundaryArn, !Ref 'AWS::NoValue']",
        "      AssumeRolePolicyDocument:",
        "        Version: '2012-10-17'",
        "        Statement:",
        "          - Effect: Allow",
        "            Principal: { Service: !Sub 'lambda.${AWS::URLSuffix}' }",
        "            Action: sts:AssumeRole",
        "      Policies:",
        "        - PolicyName: upgrade-neutraliser",
        "          PolicyDocument:",
        "            Version: '2012-10-17'",
        "            Statement:",
        "              - Effect: Allow",
        "                Action:",
        "                  - logs:CreateLogStream",
        "                  - logs:PutLogEvents",
        "                Resource: !GetAtt UpgradeNeutraliserFunctionLogGroup.Arn",
        "              # Lambda delivers an invocation's last log lines after the stack delete",
        "              # has removed this group; denying the create keeps it deleted (#1754).",
        "              - Effect: Deny",
        "                Action: logs:CreateLogGroup",
        "                Resource:",
        "                  - !Sub 'arn:${AWS::Partition}:logs:${AWS::Region}:${AWS::AccountId}:log-group:${UpgradeNeutraliserFunctionLogGroup}'",
        "                  - !GetAtt UpgradeNeutraliserFunctionLogGroup.Arn",
        "              # The custom-resource contract reads this stack's status; the walk",
        "              # lists its resources.",
        "              - Effect: Allow",
        "                Action:",
        "                  - cloudformation:DescribeStacks",
        "                  - cloudformation:ListStackResources",
        "                Resource: !Ref AWS::StackId",
        "              # Finding this stack's functions, the previous release's among them:",
        "              # GetResources supports no resource-level permissions.",
        "              - Effect: Allow",
        "                Action: tag:GetResources",
        "                Resource: '*'",
        "              # Shimming, probing and restoring: only this stack's functions whose",
        "              # logical id is a target (the previous release's custom-resource",
        "              # functions), by the tags CloudFormation put on them.",
        "              - Effect: Allow",
        "                Action:",
        "                  - lambda:GetFunctionConfiguration",
        "                  - lambda:GetFunctionCodeSigningConfig",
        "                  - lambda:UpdateFunctionConfiguration",
        "                  - lambda:InvokeFunction",
        "                Resource: !Sub 'arn:${AWS::Partition}:lambda:${AWS::Region}:${AWS::AccountId}:function:*'",
        "                Condition:",
        "                  StringEquals:",
        "                    'aws:ResourceTag/aws:cloudformation:stack-id': !Ref AWS::StackId",
        "                    'aws:ResourceTag/aws:cloudformation:logical-id':",
        *[f"                      - {t}" for t in targets],
        "              # An API resolver takes its caller from the event, so no role but the",
        "              # host's REST dispatcher may invoke one",
        "              # (scripts/tests/test_resolver_invoke_grants.py).",
        "              - Effect: Deny",
        "                Action: lambda:InvokeFunction",
        "                Resource: !Sub 'arn:${AWS::Partition}:lambda:${AWS::Region}:${AWS::AccountId}:function:*'",
        "                Condition:",
        "                  StringEquals:",
        "                    'aws:ResourceTag/idp:api-resolver': 'true'",
        "              - Effect: Allow",
        "                Action: lambda:GetCodeSigningConfig",
        "                Resource: !Sub 'arn:${AWS::Partition}:lambda:${AWS::Region}:${AWS::AccountId}:code-signing-config:*'",
        "              # The shim layer, published and deleted at run time. No previous",
        "              # release's extension function carries a layer of its own, so",
        "              # attaching the shim reads only the shim's version.",
        "              - Effect: Allow",
        "                Action:",
        "                  - lambda:PublishLayerVersion",
        "                  - lambda:ListLayerVersions",
        "                Resource: !Sub 'arn:${AWS::Partition}:lambda:${AWS::Region}:${AWS::AccountId}:layer:${AWS::StackName}-idp-upgrade-shim'",
        "              - Effect: Allow",
        "                Action:",
        "                  - lambda:GetLayerVersion",
        "                  - lambda:DeleteLayerVersion",
        "                Resource: !Sub 'arn:${AWS::Partition}:lambda:${AWS::Region}:${AWS::AccountId}:layer:${AWS::StackName}-idp-upgrade-shim:*'",
        "",
        "  UpgradeNeutraliserFunction:",
        "    Type: AWS::Serverless::Function",
        "    DependsOn: ImageBootstrap",
        "    Metadata:",
        # A ${...} value must be quoted inside a YAML flow mapping.
        f"      IdpImage: {{source: {_yaml_scalar(source)}, recipe: python}}",
        '    # checkov:skip=CKV_AWS_116: "DLQ not required for a CloudFormation custom resource function"',
        '    # checkov:skip=CKV_AWS_117: "Changes this stack\'s functions only; no VPC resource to reach"',
        '    # checkov:skip=CKV_AWS_115: "Runs only during stack operations; reserved concurrency not needed"',
        '    # checkov:skip=CKV_AWS_173: "Environment variables hold only the log level"',
        "    Properties:",
        '      Description: !Sub "Stops the previous release\'s custom-resource Deletes during an upgrade of ${AWS::StackName}"',
        "      PackageType: Image",
        f'      ImageUri: !Sub "${{{repository}.RepositoryUri}}@<IMAGE_DIGEST:upgrade-neutraliser>"',
        "      # arm64, from the template's Globals (a second entry would be a duplicate).",
        "      MemorySize: 512",
        "      Timeout: 900",
        "      Role: !GetAtt UpgradeNeutraliserRole.Arn",
        "      Environment:",
        "        Variables:",
        "          LOG_LEVEL: !Ref LogLevel",
        "      LoggingConfig:",
        "        LogGroup: !Ref UpgradeNeutraliserFunctionLogGroup",
        "",
        "  UpgradeNeutraliser:",
        "    Type: Custom::IdpUpgradeNeutraliser",
        "    DependsOn:",
        *[f"      - {n}" for n in unconditional],
        "    Properties:",
        "      ServiceToken: !GetAtt UpgradeNeutraliserFunction.Arn",
        "      # Changes every release, so the resource runs on every update.",
        "      ReleaseVersion: '<FEATURE_VERSION_TOKEN>'",
        "      FindFunctionsBy: stack-id-tag",
        "      # The functions behind a custom resource in a supported release of this",
        "      # template or in this one. Only a zip function is shimmed.",
        "      Targets:",
        *[f"        - {t}" for t in targets],
        "      # No previous Delete of an extension is wanted.",
        "      PassDeleteLogicalIds: []",
    ]
    if conditional:
        lines += [
            "      # Orders this resource after the conditional ones too, which DependsOn",
            "      # cannot name (a false condition makes the template invalid).",
            "      OrderAfter:",
            *[
                f"        - !If [{c}, !Ref {n}, !Ref AWS::NoValue]"
                for c, n in conditional
            ],
        ]
    lines.append(END)
    # The neutraliser's own resources exist only once the block does: read the
    # template with this draft of it, so what they depend on (Globals included) is
    # in view, refuse an ordering that would close a cycle, and record the custom
    # resources the neutraliser needs.
    drafted = image_inventory.load_text(_with_block(text, "\n".join(lines) + "\n"))
    drafted_resources = drafted.get("Resources") or {}
    needed = neutraliser_prerequisites(drafted_resources, drafted.get("Globals"))
    waiting = after_neutraliser(drafted_resources, drafted.get("Globals"))
    closing = sorted(waiting & needed)
    remedy = (
        " Stop the neutraliser's function depending on them: a value under "
        "Globals.Function reaches every function in the template, the neutraliser's "
        "included, so move it into the functions that read it."
    )
    if closing:
        raise NeutraliserCycle(
            f"{template}: {', '.join(closing)} wait for the upgrade neutraliser (or "
            "depend on something that does), and the neutraliser's own function, role "
            "or log group depends on them, so CloudFormation would refuse the "
            "template as a circular dependency." + remedy
        )
    created = created_before_it(drafted)
    unexpected = [n for n in created if n not in NEUTRALISER_OWN_PREREQUISITES]
    if unexpected:
        raise NeutraliserCycle(
            f"{template}: the neutraliser's own function, role or log group depends on "
            f"the custom resource(s) {', '.join(unexpected)}, so they would be created "
            "before the neutraliser runs, and a custom resource created then acts "
            "(re-registers, for one) before the previous release's Deletes are made "
            "harmless, which a rollback does not undo." + remedy
        )
    if created:
        at = lines.index("    Type: Custom::IdpUpgradeNeutraliser") + 1
        lines[at:at] = [
            "    Metadata:",
            "      IdpUpgradeNeutraliser:",
            "        # The custom resources the neutraliser itself needs (through its",
            "        # function, role or log group), so they are created before it and",
            "        # cannot wait for it, even when they are new since a release.",
            "        CreatedBeforeIt:",
            *[f"          - {n}" for n in created],
        ]
    return "\n".join(lines) + "\n"


def _yaml_scalar(value: str) -> str:
    """``value`` as a flow-mapping scalar: single-quoted when it holds a ``$``."""
    return f"'{value}'" if "$" in value else value


def _without_block(text: str) -> str:
    if BEGIN not in text:
        return text
    start = text.index(BEGIN)
    end = text.index(END, start) + len(END) + 1
    return text[:start] + text[end:].lstrip("\n")


def rendered(template: str, released: dict[str, list[str]]) -> str:
    text = (REPO_ROOT / template).read_text(encoding="utf-8")
    return _with_block(text, block(template, text, targets_for(template, released)))


def _with_block(text: str, new: str) -> str:
    base = _without_block(text)
    index = base.index("\nOutputs:")
    head = base[:index].rstrip("\n") + "\n\n"
    return head + new + base[index:]


# --------------------------------------------------------------------------- #
# An extension template outside the checkout
# --------------------------------------------------------------------------- #


def resolve_checkout(named: str | None, environ: dict[str, str]) -> Path:
    """The accelerator checkout an out-of-tree template's neutraliser is built from.

    ``--platform-checkout``, then ``IDP_PLATFORM_CHECKOUT``, then this script's own
    checkout, as ``idp-feature-cli publish`` resolves it. It must be this script's
    checkout: the block is this checkout's, and the image publish builds the
    function from the named one, so two checkouts would pair one release's block
    with another release's code.
    """
    value = (
        named if named and named.strip() else environ.get(PLATFORM_CHECKOUT_VARIABLE)
    )
    origin = (
        "--platform-checkout" if named and named.strip() else PLATFORM_CHECKOUT_VARIABLE
    )
    if not value or not value.strip():
        return REPO_ROOT
    path = Path(value.strip()).expanduser().resolve()
    if not (path / NEUTRALISER_SOURCE / "index.py").is_file():
        raise SystemExit(
            f"{origin} names {path}, which is not a checkout of the IDP accelerator "
            f"(it has no {NEUTRALISER_SOURCE}/index.py)"
        )
    if path != REPO_ROOT.resolve():
        raise SystemExit(
            f"{origin} names {path}, but this script is {REPO_ROOT}'s; run "
            f"python3 {path / 'scripts' / 'feature_upgrade_neutraliser.py'} instead, "
            "so the block and the function it builds come from one checkout"
        )
    return path


def released_backers_at(template: Path, refs: list[str]) -> set[str]:
    """The custom-resource functions of ``template`` at each git ``ref`` of its own
    repository (an out-of-tree extension's released tags)."""
    found: set[str] = set()
    if not refs:
        return found
    top = Path(
        git_revisions.git(template.parent, "rev-parse", "--show-toplevel").strip()
    )
    relative = template.resolve().relative_to(top.resolve()).as_posix()
    for ref in refs:
        text = git_revisions.show_at(top, ref, relative)
        if text is None:
            raise SystemExit(f"{relative} does not exist at {ref}")
        found |= current_backers(image_inventory.load_text(text))
    return found


def rendered_out_of_tree(
    template: Path, released: set[str], source: str = OUT_OF_TREE_NEUTRALISER_SOURCE
) -> str:
    """``template`` with its neutraliser block, for an extension outside the checkout.

    The targets are the template's own custom-resource functions plus ``released``
    (``--released-ref`` and ``--released-backer``); the image source is the
    checkout's, through ``${IDP_PLATFORM_CHECKOUT}/``, which ``idp-feature-cli
    publish --platform-checkout`` resolves against the named checkout.
    """
    text = template.read_text(encoding="utf-8")
    targets = sorted(
        current_backers(image_inventory.load_text(_without_block(text))) | released
    )
    return _with_block(text, block(template.name, text, targets, source))


def _in_this_checkout(path: Path) -> str | None:
    """``path`` relative to this checkout when it is inside it, else ``None``.

    Decided by containment, as the publish decides it: a template inside the
    checkout is never given the out-of-tree block, whatever its path.
    """
    try:
        return path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
    except ValueError:
        return None


def released_or_snapshot(check_snapshot: bool = True) -> dict[str, list[str]]:
    live = released_backers()
    pinned = snapshot()
    if live is not None and check_snapshot and live != pinned:
        raise SystemExit(
            f"{SNAPSHOT.name} is out of date with the release tags; run "
            "python3 scripts/feature_upgrade_neutraliser.py --write-snapshot"
        )
    return live if live is not None else pinned


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--write", action="store_true")
    group.add_argument("--check", action="store_true")
    group.add_argument("--write-snapshot", action="store_true")
    parser.add_argument(
        "--template",
        action="append",
        default=[],
        type=Path,
        help="An extension template to write or check instead of this checkout's "
        "own; one outside the checkout gets the out-of-tree block (repeatable)",
    )
    parser.add_argument(
        "--platform-checkout",
        default=None,
        help="The checkout the extension is published with (default: "
        f"{PLATFORM_CHECKOUT_VARIABLE}, then this script's); it must be this "
        "script's",
    )
    parser.add_argument(
        "--released-ref",
        action="append",
        default=[],
        help="A git ref of an out-of-tree template's own repository holding a "
        "released version of it, whose custom-resource functions are targets too "
        "(repeatable)",
    )
    parser.add_argument(
        "--released-backer",
        action="append",
        default=[],
        help="A logical id of a function that backed a custom resource in a "
        "released version of an out-of-tree template (repeatable)",
    )
    args = parser.parse_args(argv)
    if args.template:
        if args.write_snapshot:
            parser.error("--write-snapshot reads this checkout's tags; drop --template")
        return _main_templates(args)
    if args.released_ref or args.released_backer or args.platform_checkout:
        parser.error(
            "--released-ref, --released-backer and --platform-checkout need --template"
        )
    if args.write_snapshot:
        live = released_backers()
        if live is None:
            print("no release tags in this clone; fetch them first", file=sys.stderr)
            return 1
        SNAPSHOT.write_text(
            json.dumps(
                {
                    "supportedFrom": ".".join(str(p) for p in SUPPORTED_FROM),
                    "source": "the functions behind a custom resource in each extension "
                    "template of every release tag from supportedFrom; regenerate with "
                    "python3 scripts/feature_upgrade_neutraliser.py --write-snapshot",
                    "backers": live,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        return 0
    released = released_or_snapshot()
    stale = []
    for template in extension_templates():
        try:
            want = rendered(template, released)
        except NeutraliserCycle as error:
            print(str(error), file=sys.stderr)
            return 1
        path = REPO_ROOT / template
        if path.read_text(encoding="utf-8") != want:
            stale.append(template)
            if args.write:
                path.write_text(want, encoding="utf-8")
    if args.check and stale:
        print("stale: " + ", ".join(stale), file=sys.stderr)
        return 1
    for template in stale if args.write else []:
        print(f"wrote {template}")
    return 0


def _main_templates(args: argparse.Namespace) -> int:
    """``--write``/``--check`` over the templates ``--template`` names."""

    stale = []
    released: dict[str, list[str]] | None = None
    for template in args.template:
        path = template.resolve()
        if not path.is_file():
            print(f"{template} does not exist", file=sys.stderr)
            return 1
        relative = _in_this_checkout(path)
        if relative is not None and not _TEMPLATE.match(relative):
            print(
                f"{relative} is inside this checkout but is not "
                "feature-platform/<name>/template.yaml, the one layout the bundled "
                "block is written for; move it there, or out of the checkout",
                file=sys.stderr,
            )
            return 1
        if relative is not None:
            if args.released_ref or args.released_backer:
                print(
                    f"{relative} is this checkout's; its released side comes from "
                    "the checkout's tags, not --released-ref/--released-backer",
                    file=sys.stderr,
                )
                return 1
            released = released_or_snapshot() if released is None else released
            try:
                want = rendered(relative, released)
            except NeutraliserCycle as error:
                print(str(error), file=sys.stderr)
                return 1
        else:
            resolve_checkout(args.platform_checkout, dict(os.environ))
            backers = released_backers_at(path, args.released_ref) | set(
                args.released_backer
            )
            try:
                want = rendered_out_of_tree(path, backers)
            except NeutraliserCycle as error:
                print(str(error), file=sys.stderr)
                return 1
        if path.read_text(encoding="utf-8") != want:
            stale.append(str(template))
            if args.write:
                path.write_text(want, encoding="utf-8")
                print(f"wrote {template}")
    if args.check and stale:
        print("stale: " + ", ".join(stale), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
