# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Stack attribution and confirmation logic of ``OrphanedResourceCleanup``.

``idp_sdk._core.cleanup_orphaned`` deletes real infrastructure — CloudFront
distributions, log groups, AppSync APIs, IAM policies, S3 buckets, DynamoDB
tables — for IDP stacks that no longer exist. Every deletion is gated on one
question: *which stack does this resource belong to?* That question is answered
entirely by the six ``extract_stack_name_from_*`` methods plus
``get_stack_state``, and a wrong answer at that point destroys a live
deployment's data. This file is therefore organised around attribution rather
than around code paths.

Three shapes of wrong answer matter, and each is tested for every extractor:

* **Over-matching** — a name that belongs to no IDP stack yields a stack name.
  If that name happens to collide with a deleted stack, an unrelated resource is
  deleted.
* **Mis-attribution** — a resource of stack ``A`` yields the name of stack ``B``.
  This is the only failure mode that can delete a *live* stack's data, so the
  tables below deliberately include the near-miss names that produce a truncated
  or globally-substituted result.
* **Under-matching** — an orphan yields ``""`` and is skipped. Safe, but it
  leaves paid-for resources behind, so the cases where it happens are pinned
  here so that a future change to the patterns is a visible diff rather than a
  silent behaviour change.

``discover_idp_stacks`` is exercised against ``moto``'s CloudFormation across two
regions, because the property that protects a live stack is cross-regional: a
stack name may exist as ``DELETE_COMPLETE`` in one region and
``CREATE_COMPLETE`` in another, and only the post-loop sweep in
``discover_idp_stacks`` keeps the live one out of the deletion set.

``_confirm_deletion`` and ``_delete_resources_concurrently`` are driven through
``click.prompt``, since that is the function the module calls; the concurrent
path is asserted on the arguments each deletion received and on the resulting
result lists, not merely on "something was called".
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Tuple

import boto3
import click
import pytest
from moto import mock_aws

from idp_sdk._core import cleanup_orphaned as module_under_test
from idp_sdk._core.cleanup_orphaned import IDP_REGIONS, OrphanedResourceCleanup

# A template whose Description carries the marker `discover_idp_stacks` looks
# for. Identification is by Description alone; the names an earlier `IDP-` name
# heuristic accepted are pinned as rejected below.
IDP_TEMPLATE = json.dumps(
    {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Description": "AWS GenAI IDP Accelerator - test fixture",
        "Resources": {"Queue": {"Type": "AWS::SQS::Queue", "Properties": {}}},
    }
)

PLAIN_TEMPLATE = json.dumps(
    {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Description": "Some unrelated application",
        "Resources": {"Queue": {"Type": "AWS::SQS::Queue", "Properties": {}}},
    }
)


def seed_stack(
    region: str, name: str, *, deleted: bool = False, template: str = IDP_TEMPLATE
) -> None:
    """Create (and optionally delete) a CloudFormation stack in ``moto``.

    A deleted stack still appears in ``list_stacks`` with status
    ``DELETE_COMPLETE``, which is exactly the state the cleanup tool keys on.
    """
    cfn = boto3.client("cloudformation", region_name=region)
    cfn.create_stack(StackName=name, TemplateBody=template)
    if deleted:
        cfn.delete_stack(StackName=name)


@pytest.fixture
def aws(aws_credentials):
    """A moto-backed AWS for the duration of one test."""
    with mock_aws():
        yield aws_credentials


@pytest.fixture
def cleanup(aws) -> OrphanedResourceCleanup:
    """A cleanup object whose seven boto3 clients point at ``moto``."""
    return OrphanedResourceCleanup(region="us-east-1")


# ---------------------------------------------------------------------------
# extract_stack_name_from_comment  (CloudFront distributions)
# ---------------------------------------------------------------------------

COMMENT_CASES: List[Tuple[str, str]] = [
    # The shape the IDP templates actually produce.
    ("Web app cloudfront distribution IDP-mystack", "IDP-mystack"),
    ("Web app cloudfront distribution idp-lower-case", "idp-lower-case"),
    # Prefix present but nothing after it: no stack name, so nothing is deleted.
    ("Web app cloudfront distribution ", ""),
    # Not the IDP comment at all.
    ("", ""),
    ("Web app distribution IDP-mystack", ""),
    ("CloudFront distribution for IDP-mystack", ""),
    # Case matters: the prefix test is `str.startswith`, so a differently-cased
    # comment is not an IDP distribution as far as this tool is concerned.
    ("web app cloudfront distribution IDP-mystack", ""),
    # Leading whitespace defeats the prefix test.
    (" Web app cloudfront distribution IDP-mystack", ""),
]


@pytest.mark.unit
@pytest.mark.parametrize("comment,expected", COMMENT_CASES)
def test_extract_stack_name_from_comment(cleanup, comment, expected):
    assert cleanup.extract_stack_name_from_comment(comment) == expected


@pytest.mark.unit
def test_a_comment_with_extra_words_yields_a_bogus_stack_name(cleanup):
    """The prefix is stripped literally, so extra words become part of the name.

    A failure here would mean the extractor started parsing the comment instead
    of stripping a fixed prefix. The value below is not a stack name, and the
    safety net is `get_stack_state`, which answers ``UNKNOWN`` for it and causes
    the distribution to be skipped — so this is pinned as the reason the tool is
    safe here, not as a correct result.
    """
    assert (
        cleanup.extract_stack_name_from_comment(
            "Web app cloudfront distribution for stack IDP-mystack"
        )
        == "for stack IDP-mystack"
    )


# ---------------------------------------------------------------------------
# extract_stack_name_from_log_group
# ---------------------------------------------------------------------------

# The stacks a log group can be attributed to. Attribution is against the stacks
# CloudFormation lists in the cleanup's Region, so every case below runs over
# this set, seeded in moto and discovered once. Suffixes have the shapes
# CloudFormation generates: about twelve upper-case characters for a nested
# stack, twelve mixed-case ones for a generated log group or function name.
LG_DEAD = "IDP-gone"
LG_DEAD_PATTERN = f"{LG_DEAD}-PATTERNSTACK-1KYVZN4WE8VGC"
LG_DEAD_FEATURES = f"{LG_DEAD}-FeaturePlatformStack-1LVS1P88HRKXZ"
LG_LIVE = "IDP-up"
LG_LIVE_FEATURES = f"{LG_LIVE}-FeaturePlatformStack-2MWT2Q99ISLYA"
# Another solution's live stack whose name starts with the deleted stack's.
LG_LIVE_STRANGER = f"{LG_DEAD}-lma"
# A standalone extension stack, deleted: its Description is not the solution's.
LG_DEAD_EXTENSION = "pii-ext"
# Deleted in another Region only.
LG_DEAD_ELSEWHERE = "IDP-west"
# A deleted IDP stack, and another solution's live stack whose name is the
# solution's function prefix followed by that name.
LG_DEAD_SHORT = "prod"
LG_LIVE_PREFIXED = f"GENAIIDP-{LG_DEAD_SHORT}"

LOG_GROUP_STACKS = [
    # (region, name, deleted, template)
    ("us-east-1", LG_DEAD, True, IDP_TEMPLATE),
    ("us-east-1", LG_DEAD_PATTERN, True, IDP_TEMPLATE),
    ("us-east-1", LG_DEAD_FEATURES, True, PLAIN_TEMPLATE),
    ("us-east-1", LG_LIVE, False, IDP_TEMPLATE),
    ("us-east-1", LG_LIVE_FEATURES, False, PLAIN_TEMPLATE),
    ("us-east-1", LG_LIVE_STRANGER, False, PLAIN_TEMPLATE),
    ("us-east-1", LG_DEAD_EXTENSION, True, PLAIN_TEMPLATE),
    ("us-west-2", LG_DEAD_ELSEWHERE, True, IDP_TEMPLATE),
    ("us-east-1", LG_DEAD_SHORT, True, IDP_TEMPLATE),
    ("us-east-1", LG_LIVE_PREFIXED, False, PLAIN_TEMPLATE),
]


@pytest.fixture
def attributing(aws) -> OrphanedResourceCleanup:
    for region, name, deleted, template in LOG_GROUP_STACKS:
        seed_stack(region, name, deleted=deleted, template=template)
    instance = OrphanedResourceCleanup(region="us-east-1")
    instance.discover_idp_stacks(regions=["us-east-1", "us-west-2"])
    return instance


LOG_GROUP_CASES: List[Tuple[str, str]] = [
    # `/<StackName>/lambda/<LogicalId>`: the root's own groups.
    (f"/{LG_DEAD}/lambda/ImageBootstrapFunction", LG_DEAD),
    (f"/{LG_DEAD}/apigateway/WorkflowsIamApi", LG_DEAD),
    (f"/{LG_DEAD_PATTERN}/codebuild/DockerBuildProject", LG_DEAD_PATTERN),
    # The Feature Platform's nested stack is not an IDP stack by Description;
    # its groups are its root's.
    (f"/{LG_DEAD_FEATURES}/lambda/RegisterFeatureFunction", LG_DEAD),
    (f"/{LG_DEAD_FEATURES}/apigateway/FeatureApi", LG_DEAD),
    (f"/{LG_DEAD_FEATURES}/lambda/PipelineHooksDispatcherFunction", LG_DEAD),
    # A listed nested IDP stack answers for itself...
    (f"/{LG_DEAD_PATTERN}/lambda/OCRFunction", LG_DEAD_PATTERN),
    # ...and one CloudFormation no longer lists is its root's.
    (f"/{LG_DEAD}-PATTERNSTACK-13EM4XD634FB0/lambda/OCRFunction", LG_DEAD),
    (f"/{LG_DEAD}-APIRESOLVERSTACK-ALHEGKDOPZC5/lambda/Resolver", LG_DEAD),
    # `/aws/lambda/<StackName>-<Name>`: names the templates fix...
    (f"/aws/lambda/{LG_DEAD}-CircuitBreakerManager", LG_DEAD),
    (f"/aws/lambda/{LG_DEAD}-agentcore-mcp-handler-img", LG_DEAD),
    (f"/aws/lambda/{LG_DEAD}-agentcore-mcp-handler", LG_DEAD),
    (f"/aws/lambda/{LG_DEAD}-fp-register-feature", LG_DEAD),
    (f"/aws/lambda/GENAIIDP-{LG_DEAD}-MultiDocPrepare-img", LG_DEAD),
    (f"/aws/lambda/GENAIIDP-{LG_DEAD}-MultiDocBuildRun", LG_DEAD),
    # A fixed name under a nested stack CloudFormation no longer lists.
    (
        f"/aws/lambda/{LG_DEAD}-APIRESOLVERSTACK-ALHEGKDOPZC5-AgentRequestHandler",
        LG_DEAD,
    ),
    (
        f"/aws/vendedlogs/states/{LG_DEAD}-PATTERNSTACK-13EM4XD634FB0-workflows",
        LG_DEAD,
    ),
    # ...and generated function names, which CloudFormation truncates.
    (f"/aws/lambda/{LG_DEAD}-DashboardMergerFunction-a6cNYlBIMkFj", LG_DEAD),
    (
        f"/aws/lambda/{LG_DEAD}-DOCUMENTKB--S3VectorManagerFunction-XDNQpd9KUmZf",
        LG_DEAD,
    ),
    # `<StackName>-<LogicalId>-<hash>`: generated log group names, of the root,
    # of a listed nested stack and of an unlisted one.
    (f"{LG_DEAD}-UpdateSettingsFunctionLogGroup-Pv3mZA9M10JM", LG_DEAD),
    (f"{LG_DEAD_PATTERN}-OCRFunctionLogGroup-aBcD1234EfGh", LG_DEAD_PATTERN),
    (
        f"{LG_DEAD}-MULTIDOCDISCOVERYSTACK-RHM2S19NIQKG-DockerBuildRunFunctionLogGroup-xJIl5bhtU1mK",
        LG_DEAD,
    ),
    # Step Functions, WAF and Glue crawler groups.
    (f"/aws/vendedlogs/states/{LG_DEAD}-data-mart-migration", LG_DEAD),
    (f"/aws/vendedlogs/states/{LG_DEAD}-workflows", LG_DEAD),
    (f"/aws/vendedlogs/states/{LG_DEAD_PATTERN}/workflow", LG_DEAD_PATTERN),
    (f"/aws/vendedlogs/states/{LG_DEAD}-PATTERNSTACK-13EM4XD634FB0/workflow", LG_DEAD),
    # The groups CodeBuild created for the build projects of releases before 0.6.15.
    (f"/aws/codebuild/{LG_DEAD}-webui-build", LG_DEAD),
    (f"/aws/codebuild/{LG_DEAD_PATTERN}-docker-build", LG_DEAD_PATTERN),
    (f"/aws/codebuild/{LG_DEAD}-PATTERNSTACK-13EM4XD634FB0-docker-build", LG_DEAD),
    (f"aws-waf-logs-{LG_DEAD}-api", LG_DEAD),
    (f"/aws-glue/crawlers-role/{LG_DEAD}-DocumentSectionsCrawlerRole-1AB", LG_DEAD),
    (
        f"/aws-glue/crawlers-role/{LG_DEAD}-DocumentSectionsCrawlerRole-5PpXbTBdKWkw"
        f"-{LG_DEAD}-document-sections-crawler-security-config-v2",
        LG_DEAD,
    ),
    # A live deployment's groups are attributed to it, never to a deleted stack;
    # a live Feature Platform stack's are its live root's.
    (f"/{LG_LIVE}/lambda/ImageBootstrapFunction", LG_LIVE),
    (f"/{LG_LIVE_FEATURES}/lambda/RegisterFeatureFunction", LG_LIVE),
    (f"/aws/lambda/{LG_LIVE}-CircuitBreakerManager", LG_LIVE),
    # Another solution's live stack named `<deleted IDP stack>-lma` owns its
    # groups, in every shape: the longest listed name wins.
    (f"/{LG_LIVE_STRANGER}/lambda/Fn", ""),
    (f"{LG_LIVE_STRANGER}-FnLogGroup-aBcD1234EfGh", ""),
    (f"/aws/lambda/{LG_LIVE_STRANGER}-Fn-aBcD1234EfGh", ""),
    # An extension's own groups carry the main stack's name but belong to the
    # extension's stack, which can outlive it.
    (f"/aws/lambda/{LG_DEAD}-idp-data-generator-runtime-manager", ""),
    (f"/aws/vendedlogs/states/{LG_DEAD}-feature-confbench-testset-ingest", ""),
    # A live stack named `GENAIIDP-<deleted stack>` owns its generated function
    # names, which are not read as the deleted stack's with the prefix removed;
    # without the live stack the prefixed name is the deleted stack's.
    (f"/aws/lambda/GENAIIDP-{LG_DEAD_SHORT}-MultiDocPrepare-img", ""),
    (f"/aws/lambda/{LG_LIVE_PREFIXED}-HookFunction-aBcD1234EfGh", ""),
    # A standalone extension stack is not an IDP stack, deleted or not.
    (f"/{LG_DEAD_EXTENSION}/lambda/PiiAnonymizerHookFunction", ""),
    # A rest that is not a shape the deleted stack's own groups have.
    (f"/aws/codebuild/{LG_DEAD}-autotune-agent-build", ""),
    (f"/aws/codebuild/{LG_DEAD}-main-docker-build", ""),
    (f"/{LG_DEAD}/api/access", ""),
    (f"/{LG_DEAD}/lambda", ""),
    (f"/{LG_DEAD}-custom/lambda/Fn", ""),
    (f"/aws/lambda/{LG_DEAD}-myfunction", ""),
    (f"{LG_DEAD}-handmade", ""),
    (f"/aws/vendedlogs/states/{LG_DEAD}-other", ""),
    (f"/aws/vendedlogs/states/{LG_DEAD}/other", ""),
    (f"/aws-glue/crawlers-role/{LG_DEAD}-SomeOtherRole-1AB", ""),
    # A stack deleted in another Region owns nothing in this one.
    (f"/{LG_DEAD_ELSEWHERE}/lambda/OCRFunction", ""),
    # A stack CloudFormation does not list.
    ("/IDP-never-PATTERNSTACK-1KYVZN4WE8VGC/lambda/OCRFunction", ""),
    # Names that carry no stack name at all.
    ("/aws/appsync/apis/abcd1234efgh", ""),
    ("API-Gateway-Execution-Logs_0y9ymtj4t8/api", ""),
    (f"/{LG_DEAD}", ""),
    ("", ""),
]


@pytest.mark.unit
@pytest.mark.parametrize("log_group,expected", LOG_GROUP_CASES)
def test_extract_stack_name_from_log_group(attributing, log_group, expected):
    assert attributing.extract_stack_name_from_log_group(log_group) == expected


@pytest.mark.unit
def test_every_attributed_deleted_stack_reads_deleted(attributing):
    """Each name the table attributes a deleted deployment's group to is DELETED.

    The extractor's answer is what ``cleanup_log_groups`` hands to
    ``get_stack_state``; a deleted Feature Platform stack must therefore answer
    through a name that state lookup confirms, and a live one through one it
    does not.
    """
    assert attributing.get_stack_state(LG_DEAD)[0] == "DELETED"
    assert attributing.get_stack_state(LG_DEAD_PATTERN)[0] == "DELETED"
    assert attributing.get_stack_state(LG_LIVE)[0] == "ACTIVE"


@pytest.mark.unit
def test_a_live_stack_named_after_a_deleted_one_keeps_its_log_groups(aws):
    """A stack whose name contains ``PATTERN`` is attributed to itself.

    The earlier extractor stopped at the first segment containing ``PATTERN``,
    so a live ``IDP-PATTERNS-demo`` had its log groups attributed to a deleted
    ``IDP``, which would have deleted them.
    """
    seed_stack("us-east-1", "IDP", deleted=True)
    seed_stack("us-east-1", "IDP-PATTERNS-demo")
    instance = OrphanedResourceCleanup(region="us-east-1")
    instance.discover_idp_stacks(regions=["us-east-1"])

    assert (
        instance.extract_stack_name_from_log_group(
            "/IDP-PATTERNS-demo-PATTERNSTACK-1KYVZN4WE8VGC/lambda/OCRFunction"
        )
        == "IDP-PATTERNS-demo"
    )


@pytest.mark.unit
def test_a_region_whose_listing_failed_attributes_nothing(aws, monkeypatch):
    """A partial stack listing could lack the live stack that owns a group."""
    seed_stack("us-east-1", LG_DEAD, deleted=True)
    instance = OrphanedResourceCleanup(region="us-east-1")
    real = instance._get_cfn_client

    class FailingPaginator:
        def paginate(self, **_kwargs):
            yield from real("us-east-1").get_paginator("list_stacks").paginate()
            raise RuntimeError("Throttling")

    class FailingCfn:
        def get_paginator(self, _name):
            return FailingPaginator()

    monkeypatch.setattr(instance, "_get_cfn_client", lambda region: FailingCfn())
    instance.discover_idp_stacks(regions=["us-east-1"])

    assert (
        instance.extract_stack_name_from_log_group(
            f"/{LG_DEAD}/lambda/ImageBootstrapFunction"
        )
        == ""
    )


def _template_function_suffixes() -> List[Tuple[str, str, str]]:
    """``(template, shape, suffix)`` for every name a stack's template gives a
    Lambda function or state machine log group as ``<stack name>-<suffix>``.

    Read from the root template, the nested templates, the pattern and the
    Feature Platform's nested template, whose stacks' lifetimes are the root's.
    The extension templates are excluded on purpose: see
    ``test_an_extension_name_carrying_the_main_stack_name_is_not_attributed``.
    """
    root = Path(__file__).resolve().parents[4]
    templates = [root / "template.yaml"]
    templates += sorted((root / "nested").glob("**/template*.yaml"))
    templates += sorted((root / "patterns").glob("**/template*.yaml"))
    templates.append(root / "feature-platform/main-stack-extensions/template.yaml")
    stack = r"\$\{(?:AWS::StackName|StackName|MainStackName)\}"
    function = re.compile(
        rf"FunctionName:\s*!Sub\s*[\"']?(?:GENAIIDP-)?{stack}-([A-Za-z0-9-]+)"
    )
    lambda_group = re.compile(
        rf"LogGroupName:\s*!Sub\s*[\"']?/aws/lambda/{stack}-([A-Za-z0-9-]+)"
    )
    states_group = re.compile(
        rf"LogGroupName:\s*!Sub\s*[\"']?/aws/vendedlogs/states/{stack}-([A-Za-z0-9-]+)"
    )
    found = []
    for path in templates:
        text = path.read_text(encoding="utf-8")
        rel = str(path.relative_to(root))
        found += [(rel, "function", m) for m in function.findall(text)]
        found += [(rel, "function", m) for m in lambda_group.findall(text)]
        found += [(rel, "states", m) for m in states_group.findall(text)]
        # A name built from a second substitution cannot be checked against a
        # fixed list, so the harvest fails rather than skipping it.
        unparsed = re.findall(
            rf"(?:FunctionName|LogGroupName):\s*!Sub\s*[\"']?"
            rf"(?:/aws/lambda/|/aws/vendedlogs/states/)?(?:GENAIIDP-)?{stack}-\$\{{",
            text,
        )
        assert unparsed == [], (rel, unparsed)
    return found


def _released_fixed_names() -> List[Tuple[str, str, str]]:
    """``(source, shape, suffix)`` for every function and CodeBuild-logged build
    project name a release an upgrade starts from gave as ``<stack name>-<suffix>``.

    ``scripts/upgrade_source_releases.json`` records those releases' functions
    and build projects, so a name the current templates no longer carry, whose
    log group a deleted deployment of that release still leaves, is checked too.
    """
    root = Path(__file__).resolve().parents[4]
    record = json.loads(
        (root / "scripts/upgrade_source_releases.json").read_text(encoding="utf-8")
    )
    prefix = re.compile(r"^(?:GENAIIDP-)?\$\{(?:AWS::StackName|StackName)\}-(.+)$")
    found: List[Tuple[str, str, str]] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            name = node.get("functionName")
            if isinstance(name, str) and (match := prefix.match(name)):
                found.append(("upgrade_source_releases.json", "function", match[1]))
            name = node.get("name")
            if (
                node.get("defaultLogGroup")
                and isinstance(name, str)
                and (match := prefix.match(name))
            ):
                found.append(("upgrade_source_releases.json", "codebuild", match[1]))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(record["releases"])
    return found


@pytest.mark.unit
def test_every_fixed_function_and_state_machine_name_is_attributed():
    """A name a template gives a function must be recognised after the stack's.

    ``LOG_GROUP_FUNCTION_SUFFIXES`` and ``LOG_GROUP_STATE_MACHINE_SUFFIXES``
    are lists; a function a template names ``${AWS::StackName}-<new>`` would
    otherwise leave its default log group behind without any test noticing.
    """
    found = _template_function_suffixes()
    assert len({suffix for _, _, suffix in found}) >= 10, found
    released = _released_fixed_names()
    assert {shape for _, shape, _ in released} == {"function", "codebuild"}, released
    found += released
    missing = [
        (rel, shape, suffix)
        for rel, shape, suffix in found
        if not module_under_test._remainder_fits(shape, suffix)
    ]
    assert missing == []


@pytest.mark.unit
def test_an_extension_name_carrying_the_main_stack_name_is_not_attributed():
    """An extension stack's own names start with the main stack's name.

    ``<MainStackName>-<FeatureId>-runtime-manager`` is a function of the
    extension's stack, which can outlive the main stack; attributing it to the
    main stack would delete a live extension's log group once the main stack
    is gone.
    """
    root = Path(__file__).resolve().parents[4]
    extension_names = re.findall(
        r"\$\{MainStackName\}-([A-Za-z0-9${}:-]+)",
        "\n".join(
            path.read_text(encoding="utf-8")
            for path in sorted((root / "feature-platform").glob("*/template.yaml"))
            if path.parent.name != "main-stack-extensions"
        ),
    )
    groups = [name for name in extension_names if "runtime-manager" in name]
    groups += [name for name in extension_names if name.startswith("feature-")]
    assert groups, "the extension templates no longer name groups this way"
    # Substitute the real feature ids, which carry hyphens, and a one-letter one.
    feature_ids = ["x", "idp-data-generator", "confbench-testset"]
    for name in groups:
        for feature_id in feature_ids:
            concrete = re.sub(r"\$\{[^}]+\}", feature_id, name)
            assert not module_under_test._remainder_fits("function", concrete), concrete
            assert not module_under_test._remainder_fits("states", concrete), concrete


# ---------------------------------------------------------------------------
# extract_stack_name_from_api_name  (AppSync)
# ---------------------------------------------------------------------------

API_NAME_CASES: List[Tuple[str, str]] = [
    ("IDP-mystack-p1-api", "IDP-mystack"),
    ("IDP-mystack-p2-api", "IDP-mystack"),
    ("IDP-mystack-p3-api", "IDP-mystack"),
    # No pattern infix: only the `-api` suffix is removed.
    ("IDP-mystack-api", "IDP-mystack"),
    ("IDP-team-demo-01-p2-api", "IDP-team-demo-01"),
    # Must end in `-api`.
    ("IDP-mystack-p2-api-v2", ""),
    ("IDP-mystack-graphql", ""),
    ("IDP-mystack-apis", ""),
    ("", ""),
    # `-api` alone leaves an empty name, which `get_stack_state` reports UNKNOWN.
    ("-api", ""),
]


@pytest.mark.unit
@pytest.mark.parametrize("api_name,expected", API_NAME_CASES)
def test_extract_stack_name_from_api_name(cleanup, api_name, expected):
    assert cleanup.extract_stack_name_from_api_name(api_name) == expected


@pytest.mark.unit
def test_the_pattern_infix_is_removed_everywhere_it_appears(cleanup):
    """``str.replace`` is global, so a repeated infix is stripped twice.

    A stack named ``IDP-p2-api-demo`` produces the API name
    ``IDP-p2-api-demo-p2-api``, and both occurrences are removed, yielding a name
    that matches no stack. The observable consequence is under-matching (the API
    is skipped as ``UNKNOWN``) rather than a wrong deletion, but the derived name
    is wrong, so it is pinned here.
    """
    assert cleanup.extract_stack_name_from_api_name("IDP-p2-api-demo-p2-api") == (
        "IDP-demo"
    )


# ---------------------------------------------------------------------------
# extract_stack_name_from_policy_name  (IAM + CloudFront response headers)
# ---------------------------------------------------------------------------

POLICY_NAME_CASES: List[Tuple[str, str]] = [
    ("IDP-mystack-security-headers-policy", "IDP-mystack"),
    ("IDP-mystack-PermissionsBoundary", "IDP-mystack"),
    # PATTERN-bearing IAM policies: the name ends at the PATTERN segment.
    ("IDP-mystack-PATTERN2STACK-LambdaECRAccessPolicy-AB1", "IDP-mystack"),
    ("IDP-mystack-PATTERN1STACK-Policy-XY", "IDP-mystack"),
    ("IDP-team-demo-PATTERN2STACK-Policy", "IDP-team-demo"),
    # None of the three shapes.
    ("IDP-mystack-LambdaRole", ""),
    ("IDP-mystack-security-headers", ""),
    ("IDP-mystack-permissionsboundary", ""),
    ("", ""),
    # PATTERN with nothing to its left.
    ("PATTERN2STACK-Policy", ""),
]


@pytest.mark.unit
@pytest.mark.parametrize("policy_name,expected", POLICY_NAME_CASES)
def test_extract_stack_name_from_policy_name(cleanup, policy_name, expected):
    assert cleanup.extract_stack_name_from_policy_name(policy_name) == expected


@pytest.mark.unit
def test_the_policy_suffix_is_also_removed_everywhere_it_appears(cleanup):
    """The suffix strip is a global ``str.replace``, not a right-strip.

    A stack whose name itself ends in ``-PermissionsBoundary`` loses both
    occurrences. As with the AppSync case the result matches no stack, so the
    policy is skipped; the pin exists so a change to right-stripping is visible.
    """
    assert (
        cleanup.extract_stack_name_from_policy_name(
            "IDP-PermissionsBoundary-demo-PermissionsBoundary"
        )
        == "IDP-demo"
    )


# ---------------------------------------------------------------------------
# extract_stack_name_from_bucket_name  (S3 — the highest-consequence extractor)
# ---------------------------------------------------------------------------

BUCKET_CASES: List[Tuple[str, str]] = [
    ("idp-mystack-inputbucket-1a2b3c", "idp-mystack"),
    ("idp-mystack-outputbucket-1a2b3c", "idp-mystack"),
    ("idp-mystack-workingbucket-1a2b3c", "idp-mystack"),
    ("idp-mystack-loggingbucket-1a2b3c", "idp-mystack"),
    ("idp-mystack-configurationbucket-1a2b3c", "idp-mystack"),
    ("idp-mystack-configbucket-1a2b3c", "idp-mystack"),
    ("idp-mystack-testsetbucket-1a2b3c", "idp-mystack"),
    ("idp-mystack-discoverybucket-1a2b3c", "idp-mystack"),
    ("idp-mystack-evaluationbaselinebucket-1a2b3c", "idp-mystack"),
    ("idp-mystack-reportingbucket-1a2b3c", "idp-mystack"),
    # Retained buckets the list used to miss, each encrypted with the stack's key.
    ("idp-mystack-mcpcontentbucket-1a2b3c", "idp-mystack"),
    ("idp-mystack-finetuningdatabucket-1a2b3c", "idp-mystack"),
    ("idp-mystack-webuibucket-1a2b3c", "idp-mystack"),
    ("idp-team-demo-01-inputbucket-1a2b3c", "idp-team-demo-01"),
    # The suffix must be bracketed by hyphens on both sides: a bucket whose name
    # merely ends in the role word is not matched.
    ("idp-mystack-inputbucket", ""),
    ("idp-mystack-inputbuckets-1a2b3c", ""),
    # Nothing to the left of the suffix (`idx > 0` is required).
    ("-inputbucket-1a2b3c", ""),
    # Unrelated buckets must yield nothing at all.
    ("", ""),
    ("my-application-logs", ""),
    ("cloudtrail-bucket-123456789012", ""),
    ("idp-artifacts-us-east-1", ""),
]


@pytest.mark.unit
@pytest.mark.parametrize("bucket_name,expected", BUCKET_CASES)
def test_extract_stack_name_from_bucket_name(cleanup, bucket_name, expected):
    assert cleanup.extract_stack_name_from_bucket_name(bucket_name) == expected


@pytest.mark.unit
def test_bucket_matching_is_case_insensitive_but_returns_the_original_casing(cleanup):
    """The suffix search lowercases; the returned slice comes from the original.

    S3 bucket names are lowercase in practice, so this only matters for a name
    supplied from elsewhere. It is asserted because the returned string is fed
    straight to a case-insensitive stack lookup, and returning the *lowered*
    name instead would still work — meaning nothing else in the tool would
    notice if this changed.
    """
    assert (
        cleanup.extract_stack_name_from_bucket_name("IDP-MyStack-INPUTBUCKET-1A2B")
        == "IDP-MyStack"
    )


@pytest.mark.unit
def test_the_configuration_bucket_suffix_is_not_confused_with_the_config_one(cleanup):
    """``-configurationbucket-`` and ``-configbucket-`` are distinct suffixes.

    They are checked in that order, and neither is a substring of the other, so
    a configuration bucket must not be truncated at ``-config``. A failure here
    would attribute ``idp-mystack-configurationbucket-x`` to a stack named
    ``idp-mystack`` — which is right — or, if the suffix list were reordered
    carelessly and a `-config-` style entry added, to something shorter.
    """
    assert (
        cleanup.extract_stack_name_from_bucket_name(
            "idp-mystack-configurationbucket-1a2b"
        )
        == "idp-mystack"
    )
    assert (
        cleanup.extract_stack_name_from_bucket_name("idp-mystack-configbucket-1a2b")
        == "idp-mystack"
    )


@pytest.mark.unit
def test_the_earliest_suffix_in_the_declared_order_wins(cleanup):
    """Suffix precedence follows the declared list order, not position in the name.

    ``-inputbucket-`` is declared before ``-outputbucket-``, so for a name
    holding both it is the one that decides the split — even though it appears
    *later* in the string. The stack name therefore comes out as everything up to
    the input marker, which includes the output marker. The name below is
    contrived, but the property is not: the extractor does not take the leftmost
    marker in the name, which is what a "stack name then role" reading of the
    pattern would predict.
    """
    assert (
        cleanup.extract_stack_name_from_bucket_name(
            "idp-stack-outputbucket-x-inputbucket-y"
        )
        == "idp-stack-outputbucket-x"
    )


# ---------------------------------------------------------------------------
# extract_stack_name_from_table_name  (DynamoDB)
# ---------------------------------------------------------------------------

TABLE_CASES: List[Tuple[str, str]] = [
    ("IDP-mystack-TrackingTable-1AB2C", "IDP-mystack"),
    ("IDP-mystack-ConfigTable-1AB2C", "IDP-mystack"),
    ("IDP-mystack-AgentTable-1AB2C", "IDP-mystack"),
    ("IDP-mystack-MeteringTable-1AB2C", "IDP-mystack"),
    ("IDP-team-demo-01-TrackingTable-1AB", "IDP-team-demo-01"),
    # The nested FeaturePlatformStack's retained table belongs to the root stack.
    (
        "ctm-ext1224-FeaturePlatformStack-3B1U461JUEHM-InstalledFeaturesTable-15XM5",
        "ctm-ext1224",
    ),
    # A Terraform deployment's (no nested-stack id) and a standalone stack's
    # name no host stack, so they are not attributed.
    ("IDP1-TF-FeaturePlatformStack-InstalledFeaturesTable-1794599087", ""),
    ("solo-InstalledFeaturesTable-1AB2C", ""),
    # The workflows nested stack's retained tables, likewise.
    ("IDPUpgWF-WORKFLOWSSTACK-HA1G72J2ISRJ-CasesTable-EYIHRRQFDI1B", "IDPUpgWF"),
    ("IDPUpgWF-WORKFLOWSSTACK-HA1G72J2ISRJ-PoliciesTable-1X8F", "IDPUpgWF"),
    ("IDPUpgWF-WORKFLOWSSTACK-HA1G72J2ISRJ-WorkflowsTable-KLU6", "IDPUpgWF"),
    ("IDP1-TF2-WORKFLOWSSTACK-CasesTable-1797986049", ""),
    # A nested table under the wrong nested stack is not attributed.
    ("IDP-x-FeaturePlatformStack-1AB-CasesTable-1CD", ""),
    # Suffix must be hyphen-bracketed on both sides.
    ("IDP-mystack-TrackingTable", ""),
    ("IDP-mystack-TrackingTables-1AB", ""),
    # Nothing to the left.
    ("-TrackingTable-1AB", ""),
    # Unrelated tables.
    ("", ""),
    ("my-application-sessions", ""),
    ("IDP-mystack-SomeOtherTable-1AB", ""),
]


@pytest.mark.unit
@pytest.mark.parametrize("table_name,expected", TABLE_CASES)
def test_extract_stack_name_from_table_name(cleanup, table_name, expected):
    assert cleanup.extract_stack_name_from_table_name(table_name) == expected


@pytest.mark.unit
def test_table_matching_is_case_sensitive_unlike_bucket_matching(cleanup):
    """The DynamoDB extractor does not lowercase, so casing must match exactly.

    This asymmetry with the S3 extractor is deliberate to pin, not to endorse: a
    table named with lowercase role words is never attributed to any stack and is
    therefore never cleaned up. The failure direction is under-matching (an
    orphaned table survives), which is the safe direction, but the two
    extractors disagreeing is the kind of difference that is invisible in review.
    """
    assert cleanup.extract_stack_name_from_table_name(
        "IDP-mystack-TrackingTable-1ab"
    ) == ("IDP-mystack")
    assert (
        cleanup.extract_stack_name_from_table_name("idp-mystack-trackingtable-1ab")
        == ""
    )
    # The S3 extractor, given the same casing, does match.
    assert (
        cleanup.extract_stack_name_from_bucket_name("idp-mystack-INPUTBUCKET-1ab")
        == "idp-mystack"
    )


# ---------------------------------------------------------------------------
# _get_cfn_client
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_get_cfn_client_is_built_for_the_requested_region(cleanup):
    """Stack discovery is per-region, so the client must honour its argument.

    A client built in the wrong region reports no stacks there, which turns a
    live stack into an unknown one — and unknown resources are skipped, so the
    error would be invisible until an orphan was missed.
    """
    assert cleanup._get_cfn_client("eu-west-1").meta.region_name == "eu-west-1"
    assert cleanup._get_cfn_client("ap-northeast-1").meta.region_name == (
        "ap-northeast-1"
    )


# ---------------------------------------------------------------------------
# discover_idp_stacks
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_discovery_separates_active_from_deleted_stacks(cleanup):
    seed_stack("us-east-1", "IDP-live")
    seed_stack("us-east-1", "IDP-dead", deleted=True)

    result = cleanup.discover_idp_stacks(regions=["us-east-1"])

    assert set(result["active_stacks"]) == {"IDP-live"}
    assert set(result["deleted_stacks"]) == {"IDP-dead"}
    assert result["deleted_stacks"]["IDP-dead"]["region"] == "us-east-1"
    assert result["deleted_stacks"]["IDP-dead"]["status"] == "DELETE_COMPLETE"
    assert result["deleted_stacks"]["IDP-dead"]["id"].startswith(
        "arn:aws:cloudformation"
    )


@pytest.mark.unit
def test_a_stack_alive_in_another_region_is_never_treated_as_deleted(cleanup):
    """The cross-region protection, in the order that used to break it.

    ``us-east-1`` is scanned before ``us-west-2``, so the ``DELETE_COMPLETE``
    instance is seen *first* and the in-loop guard (which only looks at stacks
    found so far) cannot exclude it. Only the sweep after the region loop
    removes it. If that sweep were dropped, the live stack's buckets and tables
    would be attributed to a deleted stack and deleted — the single most
    destructive failure this module can have.
    """
    seed_stack("us-east-1", "IDP-shared", deleted=True)
    seed_stack("us-west-2", "IDP-shared")

    result = cleanup.discover_idp_stacks(regions=["us-east-1", "us-west-2"])

    assert "IDP-shared" not in result["deleted_stacks"]
    assert result["active_stacks"]["IDP-shared"]["region"] == "us-west-2"
    assert cleanup.get_stack_state("IDP-shared")[0] == "ACTIVE"


@pytest.mark.unit
def test_the_live_instance_protects_a_differently_cased_deleted_name(cleanup):
    """The protection sweep compares upper-cased names.

    CloudFormation stack names are case-sensitive, but the resources this tool
    matches are not consistently cased (buckets are lowercase), so the sweep
    folds case. A stack deleted as ``IDP-Shared`` and live as ``idp-shared``
    must leave nothing in the deletion set.
    """
    seed_stack("us-east-1", "IDP-Shared", deleted=True)
    seed_stack("us-west-2", "idp-shared")

    result = cleanup.discover_idp_stacks(regions=["us-east-1", "us-west-2"])

    assert result["deleted_stacks"] == {}
    assert set(result["active_stacks"]) == {"idp-shared"}


@pytest.mark.unit
def test_a_non_idp_stack_is_in_neither_set(cleanup):
    """Anything not identified as IDP must be invisible to the tool.

    ``get_stack_state`` answers ``UNKNOWN`` for such a stack, and every
    ``cleanup_*`` method skips ``UNKNOWN``. So a stack outside the solution is
    protected by being unrecognised, and this is the test that keeps it that way.
    """
    seed_stack("us-east-1", "some-other-app", template=PLAIN_TEMPLATE)
    seed_stack(
        "us-east-1", "some-other-dead-app", deleted=True, template=PLAIN_TEMPLATE
    )

    result = cleanup.discover_idp_stacks(regions=["us-east-1"])

    assert result["active_stacks"] == {}
    assert result["deleted_stacks"] == {}
    assert cleanup.get_stack_state("some-other-dead-app") == ("UNKNOWN", None)


@pytest.mark.unit
@pytest.mark.parametrize(
    "name", ["IDP-dead", "IDP-demo-PATTERN2-abc-def", "IDP-x-p2-y", "IDP-a-b-c-d-e"]
)
def test_an_idp_like_name_without_the_marker_is_not_an_idp_stack(cleanup, name):
    """The name is never evidence: only the template's Description is.

    Each of these names used to qualify, or not, by a name rule (``IDP-`` with at
    most two hyphens, or a nested-pattern fragment), so another solution's
    stack with such a name had its leftovers swept. ListStacks keeps a deleted
    stack's TemplateDescription, so there is no metadata gap for a name to fill.
    """
    seed_stack("us-east-1", name, deleted=True, template=PLAIN_TEMPLATE)

    result = cleanup.discover_idp_stacks(regions=["us-east-1"])

    assert result["deleted_stacks"] == {}
    assert cleanup.get_stack_state(name) == ("UNKNOWN", None)


@pytest.mark.unit
def test_discovery_defaults_to_every_enabled_region(cleanup):
    """Called with no argument, discovery covers every Region enabled for the
    account, not a fixed list.

    A global resource is deleted only when every enabled Region was listed in
    full, because a live stack whose name differs from a deleted one only in
    letter case is seen only by a listing. ``us-east-2`` is outside
    ``IDP_REGIONS`` and is still scanned.
    """
    assert "us-east-2" not in IDP_REGIONS
    seed_stack("us-east-2", "IDP-elsewhere", deleted=True)
    seed_stack("eu-west-1", "IDP-listed", deleted=True)

    result = cleanup.discover_idp_stacks()

    assert set(result["deleted_stacks"]) == {"IDP-elsewhere", "IDP-listed"}
    assert cleanup._discovery_gap("IDP-listed") == ""


@pytest.mark.unit
def test_without_the_enabled_regions_discovery_falls_back_and_refuses_globals(
    cleanup, monkeypatch
):
    """When DescribeRegions fails, discovery scans ``IDP_REGIONS`` and no
    global resource may be deleted, because a Region outside that list was not
    scanned; the gap is a discovery error."""
    seed_stack("us-east-2", "IDP-elsewhere", deleted=True)
    seed_stack("eu-west-1", "IDP-listed", deleted=True)

    class NoRegions:
        def describe_regions(self, **_kwargs):
            raise RuntimeError("AccessDenied")

    real_client = cleanup.session.client
    monkeypatch.setattr(
        cleanup.session,
        "client",
        lambda name, **kw: NoRegions() if name == "ec2" else real_client(name, **kw),
    )

    result = cleanup.discover_idp_stacks()

    assert set(result["deleted_stacks"]) == {"IDP-listed"}
    assert "could not be listed" in cleanup._discovery_gap("IDP-listed")
    assert cleanup._discovery_gap("IDP-listed", "eu-west-1") == ""
    [error] = cleanup._discovery_results()["stack_discovery"]["errors"]
    assert "AccessDenied" in error


@pytest.mark.unit
def test_an_explicit_region_list_narrows_discovery(cleanup):
    seed_stack("us-east-1", "IDP-here", deleted=True)
    seed_stack("us-west-2", "IDP-there", deleted=True)

    result = cleanup.discover_idp_stacks(regions=["us-east-1"])

    assert set(result["deleted_stacks"]) == {"IDP-here"}


@pytest.mark.unit
def test_a_region_that_cannot_be_listed_does_not_abort_the_other_regions(
    cleanup, monkeypatch
):
    """One unusable region must not hide the stacks in the rest.

    An opted-out region, or a credential without access to it, raises on
    ``list_stacks``. The failure is logged and swallowed. The risk this test
    guards is the *other* direction of that design: a region that fails leaves
    its live stacks undiscovered, so anything attributed to them becomes
    ``UNKNOWN`` — skipped, not deleted. The assertion is that discovery still
    completes and still reports the reachable region.
    """
    real_get_client = cleanup._get_cfn_client

    def flaky_client(region: str):
        client = real_get_client(region)
        if region == "us-west-2":

            def explode(*_args, **_kwargs):
                raise RuntimeError("region opted out")

            monkeypatch.setattr(client, "get_paginator", explode, raising=False)
        return client

    monkeypatch.setattr(cleanup, "_get_cfn_client", flaky_client)

    seed_stack("us-east-1", "IDP-here", deleted=True)
    seed_stack("us-west-2", "IDP-hidden", deleted=True)

    result = cleanup.discover_idp_stacks(regions=["us-east-1", "us-west-2"])

    assert set(result["deleted_stacks"]) == {"IDP-here"}
    assert cleanup._discovery_complete is True


# ---------------------------------------------------------------------------
# get_stack_state
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_get_stack_state_runs_discovery_on_first_use(cleanup):
    """The lookup is lazy: it discovers if nobody has.

    Every ``cleanup_*`` method relies on this, so a stack state queried before
    ``run_cleanup`` has discovered anything must still be correct rather than
    ``UNKNOWN``.
    """
    seed_stack("us-east-1", "IDP-dead", deleted=True)
    assert cleanup._discovery_complete is False

    state, info = cleanup.get_stack_state("IDP-dead")

    assert cleanup._discovery_complete is True
    assert state == "DELETED"
    assert info is not None and info["region"] == "us-east-1"


@pytest.mark.unit
@pytest.mark.parametrize(
    "queried",
    ["IDP-MixedCase", "idp-mixedcase", "IDP-MIXEDCASE", "iDp-MiXeDcAsE"],
)
def test_get_stack_state_matches_case_insensitively(cleanup, queried):
    """A bucket name is lowercase while its stack name may not be.

    If this lookup were case-sensitive, a live stack's lowercase bucket would
    resolve to ``UNKNOWN`` rather than ``ACTIVE``. That is safe today (unknown
    resources are skipped) but the same fold is what makes a *deleted* stack's
    bucket findable at all, so the property is load-bearing in both directions.
    """
    seed_stack("us-east-1", "IDP-MixedCase")
    cleanup.discover_idp_stacks(regions=["us-east-1"])

    state, info = cleanup.get_stack_state(queried)

    assert state == "ACTIVE"
    assert info is not None and info["status"] == "CREATE_COMPLETE"


@pytest.mark.unit
def test_get_stack_state_reports_unknown_with_no_info(cleanup):
    cleanup.discover_idp_stacks(regions=["us-east-1"])
    assert cleanup.get_stack_state("IDP-never-existed") == ("UNKNOWN", None)


# ---------------------------------------------------------------------------
# _confirm_deletion
# ---------------------------------------------------------------------------

STACK_INFO: Dict[str, str] = {
    "id": "arn:aws:cloudformation:us-east-1:123456789012:stack/IDP-dead/abc",
    "region": "us-east-1",
    "status": "DELETE_COMPLETE",
}


class PromptScript:
    """A scripted stand-in for ``click.prompt`` that records every call."""

    def __init__(self, *answers: str):
        self.answers = list(answers)
        self.calls: List[str] = []

    def __call__(self, text: str, **_kwargs) -> str:
        self.calls.append(text)
        if not self.answers:
            raise AssertionError(f"unexpected extra prompt: {text!r}")
        return self.answers.pop(0)


@pytest.fixture
def prompt(monkeypatch):
    """Install a scripted prompt; the factory returns the recorder."""

    def install(*answers: str) -> PromptScript:
        script = PromptScript(*answers)
        monkeypatch.setattr(click, "prompt", script)
        return script

    return install


@pytest.mark.unit
def test_auto_approve_does_not_prompt(cleanup, prompt):
    script = prompt()  # any call raises

    assert (
        cleanup._confirm_deletion("S3 Bucket", "b", "IDP-dead", STACK_INFO, True)
        is True
    )
    assert script.calls == []


@pytest.mark.unit
@pytest.mark.parametrize(
    "answer,expected", [("y", True), ("yes", True), ("Y", True), (" y ", True)]
)
def test_an_affirmative_answer_confirms(cleanup, prompt, answer, expected):
    prompt(answer)
    assert (
        cleanup._confirm_deletion("S3 Bucket", "b", "IDP-dead", STACK_INFO, False)
        is expected
    )


@pytest.mark.unit
@pytest.mark.parametrize("answer", ["n", "no", "N", " n "])
def test_a_negative_answer_declines(cleanup, prompt, answer):
    prompt(answer)
    assert (
        cleanup._confirm_deletion("S3 Bucket", "b", "IDP-dead", STACK_INFO, False)
        is False
    )


@pytest.mark.unit
@pytest.mark.parametrize("answer", ["a", "all", "yes to all"])
def test_yes_to_all_is_recorded_per_resource_type(cleanup, prompt, answer):
    """ "Yes to all" must be scoped to the resource type it was answered for.

    A global flag would carry an approval for log groups over to S3 buckets,
    which is the difference between deleting logs and deleting documents.
    """
    prompt(answer)

    assert (
        cleanup._confirm_deletion(
            "S3 Bucket", "b", "IDP-dead", STACK_INFO, False, remaining_count=4
        )
        is True
    )
    assert cleanup._yes_to_all == {"S3 Bucket": True}
    assert cleanup._no_to_all == {}


@pytest.mark.unit
@pytest.mark.parametrize("answer", ["s", "skip", "skip all", "no to all"])
def test_skip_all_is_recorded_per_resource_type(cleanup, prompt, answer):
    prompt(answer)

    assert (
        cleanup._confirm_deletion("DynamoDB Table", "t", "IDP-dead", STACK_INFO, False)
        is False
    )
    assert cleanup._no_to_all == {"DynamoDB Table": True}
    assert cleanup._yes_to_all == {}


@pytest.mark.unit
def test_a_standing_yes_to_all_skips_the_prompt(cleanup, prompt):
    script = prompt()
    cleanup._yes_to_all["S3 Bucket"] = True

    assert (
        cleanup._confirm_deletion("S3 Bucket", "b", "IDP-dead", STACK_INFO, False)
        is True
    )
    assert script.calls == []


@pytest.mark.unit
def test_a_standing_skip_all_skips_the_prompt(cleanup, prompt):
    script = prompt()
    cleanup._no_to_all["S3 Bucket"] = True

    assert (
        cleanup._confirm_deletion("S3 Bucket", "b", "IDP-dead", STACK_INFO, False)
        is False
    )
    assert script.calls == []


@pytest.mark.unit
def test_an_unrecognised_answer_re_prompts_rather_than_deleting(cleanup, prompt):
    """An answer the parser does not understand must never mean yes.

    The loop has no default branch that falls through, and that is the property
    worth pinning: a typo at a destructive prompt re-asks. It also must not mean
    *no* silently, which would make a mistyped approval look like a decline.
    """
    script = prompt("maybe", "", "?", "y")

    assert (
        cleanup._confirm_deletion("S3 Bucket", "b", "IDP-dead", STACK_INFO, False)
        is True
    )
    assert len(script.calls) == 4


# ---------------------------------------------------------------------------
# _delete_resources_concurrently
# ---------------------------------------------------------------------------


class DeleteRecorder:
    """A deletion function that records its arguments and can be made to fail."""

    def __init__(self, fail_for: Tuple[str, ...] = ()):
        self.calls: List[Tuple[str, str]] = []
        self.fail_for = set(fail_for)

    def __call__(self, resource_id: str, stack_name: str) -> Tuple[bool, str]:
        self.calls.append((resource_id, stack_name))
        if resource_id in self.fail_for:
            return (False, f"Failed to delete {resource_id}: boom")
        return (True, f"{resource_id} (stack: {stack_name})")


def resources(*ids: str) -> List[Tuple[str, str, Dict[str, str]]]:
    return [(rid, "IDP-dead", STACK_INFO) for rid in ids]


@pytest.mark.unit
def test_no_resources_means_no_work_and_no_prompts(cleanup, prompt):
    prompt()
    recorder = DeleteRecorder()

    assert cleanup._delete_resources_concurrently("S3 Bucket", [], recorder) == {
        "deleted": [],
        "skipped": [],
        "errors": [],
    }
    assert recorder.calls == []


@pytest.mark.unit
def test_dry_run_reports_without_deleting_or_prompting(cleanup, prompt):
    """A dry run must not reach the deletion function at all.

    This is the flag a user sets to find out what *would* happen, so a single
    real call here is a data-loss bug. Asserting the recorder saw nothing is the
    whole point of the test; the report strings are secondary.
    """
    prompt()
    recorder = DeleteRecorder()

    results = cleanup._delete_resources_concurrently(
        "S3 Bucket", resources("b1", "b2"), recorder, dry_run=True
    )

    assert recorder.calls == []
    assert results["deleted"] == [
        "b1 (stack: IDP-dead) [DRY RUN]",
        "b2 (stack: IDP-dead) [DRY RUN]",
    ]
    assert results["skipped"] == [] and results["errors"] == []


@pytest.mark.unit
def test_dry_run_wins_over_auto_approve(cleanup, prompt):
    """``dry_run`` is tested first, so ``--dry-run --yes`` still deletes nothing.

    Both flags are plausible on one command line and the combination is the one
    where an ordering mistake is unrecoverable.
    """
    prompt()
    recorder = DeleteRecorder()

    results = cleanup._delete_resources_concurrently(
        "S3 Bucket", resources("b1"), recorder, dry_run=True, auto_approve=True
    )

    assert recorder.calls == []
    assert results["deleted"] == ["b1 (stack: IDP-dead) [DRY RUN]"]


@pytest.mark.unit
def test_auto_approve_deletes_every_resource_exactly_once(cleanup, prompt):
    prompt()
    recorder = DeleteRecorder()

    results = cleanup._delete_resources_concurrently(
        "S3 Bucket", resources("b1", "b2", "b3"), recorder, auto_approve=True
    )

    assert sorted(recorder.calls) == [
        ("b1", "IDP-dead"),
        ("b2", "IDP-dead"),
        ("b3", "IDP-dead"),
    ]
    assert sorted(results["deleted"]) == [
        "b1 (stack: IDP-dead)",
        "b2 (stack: IDP-dead)",
        "b3 (stack: IDP-dead)",
    ]
    assert results["errors"] == []


@pytest.mark.unit
def test_a_failing_deletion_is_reported_as_an_error_not_a_deletion(cleanup, prompt):
    """A deletion that returns ``False`` must not be counted as done.

    The caller prints the ``deleted`` list as an accomplished fact, so a failure
    landing there tells the operator a resource is gone when it is still billing.
    """
    prompt()
    recorder = DeleteRecorder(fail_for=("b2",))

    results = cleanup._delete_resources_concurrently(
        "S3 Bucket", resources("b1", "b2", "b3"), recorder, auto_approve=True
    )

    assert sorted(results["deleted"]) == [
        "b1 (stack: IDP-dead)",
        "b3 (stack: IDP-dead)",
    ]
    assert results["errors"] == ["Failed to delete b2: boom"]


@pytest.mark.unit
def test_worker_count_never_exceeds_the_number_of_resources(
    cleanup, prompt, monkeypatch
):
    """The pool is sized ``min(self._max_workers, count)``.

    Fifty threads for two buckets is harmless but the clamp is the only thing
    keeping a large account's run from opening ``_max_workers`` connections for
    a single deletion, so the argument is asserted directly.
    """
    prompt()
    seen: List[int] = []

    class RecordingPool(ThreadPoolExecutor):
        def __init__(self, max_workers=None, **kwargs):
            seen.append(max_workers)
            super().__init__(max_workers=max_workers, **kwargs)

    monkeypatch.setattr(module_under_test, "ThreadPoolExecutor", RecordingPool)

    cleanup._max_workers = 50
    cleanup._delete_resources_concurrently(
        "S3 Bucket", resources("b1", "b2"), DeleteRecorder(), auto_approve=True
    )
    assert seen == [2]

    cleanup._max_workers = 1
    cleanup._delete_resources_concurrently(
        "DynamoDB Table",
        resources("t1", "t2", "t3"),
        DeleteRecorder(),
        auto_approve=True,
    )
    assert seen == [2, 1]


@pytest.mark.unit
def test_interactive_approval_deletes_one_at_a_time_in_order(cleanup, prompt):
    """Answering ``y`` per resource takes the sequential path, not the pool.

    Order is asserted because the sequential branch is the one a user watches:
    the prompt names a resource and the deletion that follows must be that
    resource.
    """
    script = prompt("y", "y", "y")
    recorder = DeleteRecorder()

    results = cleanup._delete_resources_concurrently(
        "S3 Bucket", resources("b1", "b2", "b3"), recorder
    )

    assert recorder.calls == [
        ("b1", "IDP-dead"),
        ("b2", "IDP-dead"),
        ("b3", "IDP-dead"),
    ]
    assert len(script.calls) == 3
    assert results["deleted"] == [
        "b1 (stack: IDP-dead)",
        "b2 (stack: IDP-dead)",
        "b3 (stack: IDP-dead)",
    ]


@pytest.mark.unit
def test_declining_one_resource_still_offers_the_next(cleanup, prompt):
    prompt("n", "y")
    recorder = DeleteRecorder()

    results = cleanup._delete_resources_concurrently(
        "S3 Bucket", resources("b1", "b2"), recorder
    )

    assert recorder.calls == [("b2", "IDP-dead")]
    assert results["skipped"] == ["b1 (stack: IDP-dead - user declined)"]
    assert results["deleted"] == ["b2 (stack: IDP-dead)"]


@pytest.mark.unit
def test_yes_to_all_queues_the_current_and_every_later_resource(cleanup, prompt):
    """One ``a`` must cover the resource being asked about *and* the rest.

    Dropping the current resource from the queue is the easy off-by-one here,
    and it would leave exactly one orphan behind per run with no error reported.
    """
    script = prompt("a")
    recorder = DeleteRecorder()

    results = cleanup._delete_resources_concurrently(
        "S3 Bucket", resources("b1", "b2", "b3"), recorder
    )

    assert len(script.calls) == 1
    assert sorted(recorder.calls) == [
        ("b1", "IDP-dead"),
        ("b2", "IDP-dead"),
        ("b3", "IDP-dead"),
    ]
    assert len(results["deleted"]) == 3
    assert cleanup._yes_to_all["S3 Bucket"] is True


@pytest.mark.unit
def test_skip_all_skips_the_current_resource_too(cleanup, prompt):
    """One ``s`` must skip the resource being asked about as well as the rest.

    The symmetric off-by-one: including the current resource in the skip list is
    what makes ``s`` mean "not this one either". If it deleted the current one
    first, ``s`` would destroy the resource the user was looking at.
    """
    script = prompt("s")
    recorder = DeleteRecorder()

    results = cleanup._delete_resources_concurrently(
        "S3 Bucket", resources("b1", "b2", "b3"), recorder
    )

    assert len(script.calls) == 1
    assert recorder.calls == []
    assert results["skipped"] == [
        "b1 (stack: IDP-dead - user declined)",
        "b2 (stack: IDP-dead - user declined)",
        "b3 (stack: IDP-dead - user declined)",
    ]
    assert results["deleted"] == []


@pytest.mark.unit
def test_a_failing_deletion_on_the_interactive_path_is_also_an_error(cleanup, prompt):
    """The sequential branch has its own success/failure split from the pool's.

    Approving resources one at a time calls ``delete_fn`` inline rather than
    through the executor, so the branch that files the message under ``errors``
    is a different line from the concurrent one. A failure landing under
    ``deleted`` here would mislead the operator who is watching each prompt.
    """
    prompt("y", "y")
    recorder = DeleteRecorder(fail_for=("b1",))

    results = cleanup._delete_resources_concurrently(
        "S3 Bucket", resources("b1", "b2"), recorder
    )

    assert results["errors"] == ["Failed to delete b1: boom"]
    assert results["deleted"] == ["b2 (stack: IDP-dead)"]


@pytest.mark.unit
@pytest.mark.parametrize("answer,expected", [("a", True), ("s", False)])
def test_a_blanket_answer_works_with_no_remaining_count_supplied(
    cleanup, prompt, answer, expected
):
    """``remaining_count`` defaults to 0, and the wording branches on it.

    ``cleanup_cloudfront_distributions`` and the other non-batched sweeps call
    ``_confirm_deletion`` without a count, so the zero path is the one those take.
    The decision must be identical either way; only the message differs.
    """
    prompt(answer)

    assert (
        cleanup._confirm_deletion(
            "CloudFront distribution", "E123", "IDP-dead", STACK_INFO, False
        )
        is expected
    )
    assert (
        cleanup._yes_to_all.get("CloudFront distribution") is True
        if expected
        else cleanup._no_to_all.get("CloudFront distribution") is True
    )


@pytest.mark.unit
def test_a_standing_yes_to_all_bypasses_the_prompt_entirely(cleanup, prompt):
    """A ``yes to all`` recorded earlier in the run is honoured with no prompt.

    ``cleanup_s3_buckets`` and ``cleanup_dynamodb_tables`` both route through
    this helper, and the flag is keyed by resource type, so an approval given
    for buckets must not be reused for tables. Both halves are asserted.
    """
    script = prompt()
    cleanup._yes_to_all["S3 Bucket"] = True
    recorder = DeleteRecorder()

    results = cleanup._delete_resources_concurrently(
        "S3 Bucket", resources("b1", "b2"), recorder
    )

    assert script.calls == []
    assert len(results["deleted"]) == 2

    other = DeleteRecorder()
    script = prompt("n")
    cleanup._delete_resources_concurrently("DynamoDB Table", resources("t1"), other)
    assert other.calls == []
    assert len(script.calls) == 1
