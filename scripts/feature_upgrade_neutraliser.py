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
"""

from __future__ import annotations

import argparse
import json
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
            backers = custom_resource_backers(image_inventory.load_text(text))
            found.setdefault(match.group(1), set()).update(backers)
    return {k: sorted(v) for k, v in sorted(found.items())}


def snapshot() -> dict[str, list[str]]:
    data = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    return {k: list(v) for k, v in data["backers"].items()}


def targets_for(template: str, released: dict[str, list[str]]) -> list[str]:
    directory = template.rsplit("/", 1)[0]
    current = custom_resource_backers(
        image_inventory.load_template(template, REPO_ROOT)
    )
    current.discard("UpgradeNeutraliserFunction")
    current.discard("ImageBootstrapFunction")
    return sorted(set(released.get(directory, [])) | current)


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


def after_neutraliser(resources: dict[str, Any]) -> set[str]:
    """The resources that wait for the neutraliser, and everything that depends on one."""
    names = set(resources)
    edges = {}
    for name, body in resources.items():
        depends = (body or {}).get("DependsOn") or []
        depends = [depends] if isinstance(depends, str) else list(depends)
        edges[name] = (_references(body, names) | set(depends)) - {name}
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


def block(template: str, text: str, targets: list[str]) -> str:
    document = image_inventory.load_text(_without_block(text))
    resources = document.get("Resources") or {}
    params = document.get("Parameters") or {}
    repository = _repository(resources)
    retention = "!Ref LogRetentionDays" if "LogRetentionDays" in params else "30"
    # A renamed custom resource waits for the neutraliser instead (see waits_for), and
    # so does whatever refers to one; naming those here would close a cycle.
    later = after_neutraliser(resources)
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
        "      IdpImage: {source: src/lambda/upgrade_neutraliser, recipe: python}",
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
    return "\n".join(lines) + "\n"


def _without_block(text: str) -> str:
    if BEGIN not in text:
        return text
    start = text.index(BEGIN)
    end = text.index(END, start) + len(END) + 1
    return text[:start] + text[end:].lstrip("\n")


def rendered(template: str, released: dict[str, list[str]]) -> str:
    text = (REPO_ROOT / template).read_text(encoding="utf-8")
    base = _without_block(text)
    new = block(template, text, targets_for(template, released))
    index = base.index("\nOutputs:")
    head = base[:index].rstrip("\n") + "\n\n"
    return head + new + base[index:]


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
    args = parser.parse_args(argv)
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
        want = rendered(template, released)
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


if __name__ == "__main__":
    sys.exit(main())
