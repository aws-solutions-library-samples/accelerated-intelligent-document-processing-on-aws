# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The GitLab CI role's Amazon Polly grant, for the MR UX test's narration.

credential-vendor.yml gains exactly one statement for the advisory ai_ux_test job:
polly:SynthesizeSpeech on "*", because a request with no lexicons is authorized
against "*" rather than a lexicon ARN, so the resource cannot be narrowed. The
action is what can be narrowed, and the role is shared with the integration
deploy and the AI code review, so these tests hold the grant to that one action
in that one statement, confirm the code review's Bedrock grant beside it did not
move, and close the role's whole grant over an audited inventory, so that no other
action can arrive beside it unreviewed either.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

TEMPLATE = Path(__file__).resolve().parents[1] / "cfn" / "credential-vendor.yml"


class _TagTolerantLoader(_YamlLoaderBase):
    """SafeLoader that reads a CloudFormation short-form tag as its plain value.

    `!Sub "arn:..."` becomes the string, `!Ref X` the name, and so on. Which
    actions a statement grants is all these tests compare, and no tag carries
    any of that, so the intrinsic is dropped rather than modelled.
    """


def _untagged(loader: yaml.SafeLoader, tag_suffix: str, node: yaml.Node) -> Any:
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node, deep=True)
    raise TypeError(f"unexpected YAML node {node!r}")


_TagTolerantLoader.add_multi_constructor("!", _untagged)


def _template() -> dict:
    with TEMPLATE.open(encoding="utf-8") as handle:
        loader = _TagTolerantLoader(handle)
        try:
            return loader.get_single_data()
        finally:
            loader.dispose()


def _policies() -> list[dict]:
    return _template()["Resources"]["GitLabRole"]["Properties"]["Policies"]


def _statements(document: dict) -> list[dict]:
    raw = document["Statement"]
    items: list[Any] = raw if isinstance(raw, list) else [raw]
    statements: list[dict] = []
    for item in items:
        # `!If [Cond, <statement>, !Ref AWS::NoValue]` loads as a 3-item list here (the
        # tag is dropped). Audit the statement it can add: what it grants still counts.
        statement = item[1] if isinstance(item, list) and len(item) == 3 else item
        statements.append(statement)
    return statements


def _actions(statement: dict) -> list[str]:
    action = statement.get("Action", [])
    return [action] if isinstance(action, str) else list(action)


def _every_statement() -> list[tuple[str, dict]]:
    role = _template()["Resources"]["GitLabRole"]["Properties"]
    found = [
        ("AssumeRolePolicyDocument", statement)
        for statement in _statements(role["AssumeRolePolicyDocument"])
    ]
    for policy in role["Policies"]:
        found += [
            (policy["PolicyName"], statement)
            for statement in _statements(policy["PolicyDocument"])
        ]
    return found


@pytest.mark.unit
def test_exactly_one_statement_grants_polly_and_only_synthesize_speech():
    polly = [
        (policy, statement)
        for policy, statement in _every_statement()
        if any(action.lower().startswith("polly:") for action in _actions(statement))
    ]

    assert len(polly) == 1, f"polly is granted by {[name for name, _ in polly]}"
    ((policy, statement),) = polly
    assert policy == "PollySynthesizeForUxTest"
    assert statement["Sid"] == "SynthesizeSpeechForAdvisoryUxTest"
    assert statement["Effect"] == "Allow"
    assert statement["Action"] == ["polly:SynthesizeSpeech"]
    assert statement["Resource"] == "*"
    assert set(statement) == {"Sid", "Effect", "Action", "Resource"}


@pytest.mark.unit
def test_no_other_statement_grants_polly_or_a_wildcard_action():
    for policy, statement in _every_statement():
        actions = [action.lower() for action in _actions(statement)]
        assert "*" not in actions, f"{policy} grants every action"
        if policy != "PollySynthesizeForUxTest":
            assert not [a for a in actions if a.startswith("polly:")], (
                f"{policy} gained a polly action"
            )


@pytest.mark.unit
def test_the_code_reviews_bedrock_grant_is_unchanged():
    (bedrock,) = [
        p for p in _policies() if p["PolicyName"] == "BedrockInvokeForMrReview"
    ]
    (statement,) = _statements(bedrock["PolicyDocument"])

    assert statement["Sid"] == "InvokeOpusFamilyForAdvisoryMrReview"
    assert statement["Effect"] == "Allow"
    assert statement["Action"] == [
        "bedrock:InvokeModel",
        "bedrock:InvokeModelWithResponseStream",
    ]
    assert len(statement["Resource"]) == 3


@pytest.mark.unit
def test_the_polly_policy_sits_between_the_bedrock_and_source_upload_policies():
    """Where the stack update diff will show it, beside the grant it parallels."""
    names = [policy["PolicyName"] for policy in _policies()]
    assert "PollySynthesizeForUxTest" in names
    polly = names.index("PollySynthesizeForUxTest")

    assert names[polly - 1] == "BedrockInvokeForMrReview"
    assert names[polly + 1] == "S3PutObjectPolicy"
    assert len(names) == len(set(names))


@pytest.mark.unit
def test_every_action_the_gitlab_role_holds_was_audited_into_this_test():
    """A grant added anywhere on the shared role, not only a polly one, fails here.

    The inventory is every (policy, action) pair across the trust policy and the
    inline policies, written out below. An action that appears is unaccounted
    until somebody reviews it in, and one that disappears makes the inventory
    stale, so the list is edited in the same change as the template either way.
    """
    audited = {
        ("AssumeRolePolicyDocument", "sts:AssumeRole"),
        ("AssumeRolePolicyDocument", "sts:TagSession"),
        ("SelfAssumeForCredentialRefresh", "sts:AssumeRole"),
        ("SelfAssumeForCredentialRefresh", "sts:TagSession"),
        ("BedrockInvokeForMrReview", "bedrock:InvokeModel"),
        ("BedrockInvokeForMrReview", "bedrock:InvokeModelWithResponseStream"),
        ("PollySynthesizeForUxTest", "polly:SynthesizeSpeech"),
        ("S3PutObjectPolicy", "s3:PutObject"),
        # Reads back the build's own summary (deploy/summaries/ only; pinned by
        # test_the_summary_read_reaches_the_summaries_only below).
        ("S3PutObjectPolicy", "s3:GetObject"),
        ("CodePipelineMonitorPolicy", "codepipeline:GetPipelineState"),
        ("CodePipelineMonitorPolicy", "codepipeline:GetPipeline"),
        ("CodePipelineMonitorPolicy", "codepipeline:GetPipelineExecution"),
        ("CodePipelineMonitorPolicy", "codepipeline:ListPipelineExecutions"),
        ("CodePipelineMonitorPolicy", "codepipeline:ListPipelines"),
        ("CodePipelineMonitorPolicy", "codepipeline:ListActionExecutions"),
        ("CodeBuildAccessPolicy", "codebuild:BatchGetBuilds"),
        ("CloudWatchLogsAccessPolicy", "logs:GetLogEvents"),
        ("CloudWatchLogsAccessPolicy", "logs:DescribeLogStreams"),
        ("CloudWatchLogsAccessPolicy", "logs:DescribeLogGroups"),
        # The nightly pytest integration tier (integration_marked_tests); its shape
        # is pinned by test_the_integration_tier_grant_reaches_models_and_ocr_only.
        ("ModelsAndOcrForIntegrationTier", "bedrock:InvokeModel"),
        ("ModelsAndOcrForIntegrationTier", "bedrock:InvokeModelWithResponseStream"),
        ("ModelsAndOcrForIntegrationTier", "bedrock-mantle:CreateInference"),
        ("ModelsAndOcrForIntegrationTier", "textract:DetectDocumentText"),
        ("ModelsAndOcrForIntegrationTier", "textract:AnalyzeDocument"),
    }
    granted = {
        (policy, action)
        for policy, statement in _every_statement()
        for action in _actions(statement)
    }
    unaccounted = sorted(granted - audited)
    assert not unaccounted, (
        f"GitLabRole holds actions nobody audited into this test: {unaccounted}"
    )
    stale = sorted(audited - granted)
    assert not stale, f"the audited inventory names actions GitLabRole lost: {stale}"
    widening = [
        (policy, sorted(set(statement) & {"NotAction", "NotResource", "NotPrincipal"}))
        for policy, statement in _every_statement()
        if set(statement) & {"NotAction", "NotResource", "NotPrincipal"}
    ]
    assert not widening, f"a statement grants by exclusion: {widening}"


@pytest.mark.unit
def test_nothing_attaches_actions_to_the_gitlab_role_outside_its_inline_policies():
    """Managed policies and separate policy resources would add actions the
    inventory above never reads, so the role and the template hold neither."""
    template = _template()
    role = template["Resources"]["GitLabRole"]["Properties"]
    assert "ManagedPolicyArns" not in role
    assert "PermissionsBoundary" not in role
    attaching = sorted(
        name
        for name, resource in template["Resources"].items()
        if resource.get("Type")
        in ("AWS::IAM::Policy", "AWS::IAM::ManagedPolicy", "AWS::IAM::RolePolicy")
    )
    assert not attaching, f"these resources can attach actions to roles: {attaching}"


def test_the_summary_read_reaches_the_summaries_only():
    """The GitLab role may read objects back only from deploy/summaries/: not the
    source zip, not Terraform state, nothing else in the source buckets."""
    (s3,) = [p for p in _policies() if p["PolicyName"] == "S3PutObjectPolicy"]
    reads = [
        st
        for st in s3["PolicyDocument"]["Statement"]
        if "s3:GetObject" in str(st["Action"])
    ]
    assert len(reads) == 1
    resources = [str(r) for r in reads[0]["Resource"]]
    assert resources and all(r.endswith("/deploy/summaries/*") for r in resources)


@pytest.mark.unit
def test_the_integration_tier_grant_reaches_models_and_ocr_only():
    """The nightly integration tier's grant: Bedrock invoke on the Sonnet and Nova
    families only, the mantle Responses call, and Textract's two synchronous
    actions, the only ones whose resource is "*" because none narrower exists."""
    (policy,) = [
        p for p in _policies() if p["PolicyName"] == "ModelsAndOcrForIntegrationTier"
    ]
    statements = {st["Sid"]: st for st in _statements(policy["PolicyDocument"])}
    assert set(statements) == {
        "InvokeSonnetAndNovaForIntegrationTier",
        "InvokeOpenAiResponsesForIntegrationTier",
        "TextractSyncOcrForIntegrationTier",
    }
    for statement in statements.values():
        assert statement["Effect"] == "Allow"
        assert set(statement) == {"Sid", "Effect", "Action", "Resource"}
    invoke = statements["InvokeSonnetAndNovaForIntegrationTier"]
    assert invoke["Action"] == [
        "bedrock:InvokeModel",
        "bedrock:InvokeModelWithResponseStream",
    ]
    families = ("anthropic.claude-sonnet-*", "amazon.nova-*")
    for resource in invoke["Resource"]:
        assert resource.endswith(families), resource
        assert "*:" not in resource.rsplit("/", 1)[1], resource
    assert statements["InvokeOpenAiResponsesForIntegrationTier"]["Action"] == [
        "bedrock-mantle:CreateInference"
    ]
    assert statements["TextractSyncOcrForIntegrationTier"]["Action"] == [
        "textract:DetectDocumentText",
        "textract:AnalyzeDocument",
    ]
    for sid in (
        "InvokeOpenAiResponsesForIntegrationTier",
        "TextractSyncOcrForIntegrationTier",
    ):
        assert statements[sid]["Resource"] == "*", sid


REPO_ROOT = Path(__file__).resolve().parents[3]
INTEGRATION_TEST_FILES = (
    "lib/idp_common_pkg/tests/integration/test_bedrock_service_tier_integration.py",
    "lib/idp_common_pkg/tests/integration/test_bedrock_openai_responses_integration.py",
)
_SERVICE_TIER_SUFFIXES = (":flex", ":priority", ":default")


def _tier_models() -> set[str]:
    """Every model the integration tier calls: the literals its tests pin, and the
    defaults the extraction and rule-discovery tests resolve from idp_common."""
    import re

    from idp_common.config.merge_utils import (
        load_system_defaults,
        merge_config_with_defaults,
    )

    models = {
        found
        for name in INTEGRATION_TEST_FILES
        for found in re.findall(
            r'model_id="([^"]+)"', (REPO_ROOT / name).read_text(encoding="utf-8")
        )
    }
    models.add(merge_config_with_defaults({}, "pattern-2")["extraction"]["model"])
    models.add(load_system_defaults("pattern-2")["discovery"]["rules"]["model"])
    return models


@pytest.mark.unit
def test_every_model_the_integration_tier_calls_is_inside_the_grant():
    """The grant names model families, and the tier takes some of its models from
    the shipped defaults, which move between releases. A default leaving those
    families fails here, rather than as AccessDenied in the nightly job, where
    IDP_INTEGRATION_REQUIRE_MODEL_ACCESS turns it into a failure."""
    import fnmatch

    (policy,) = [
        p for p in _policies() if p["PolicyName"] == "ModelsAndOcrForIntegrationTier"
    ]
    statements = {st["Sid"]: st for st in _statements(policy["PolicyDocument"])}
    granted = [
        resource.rsplit("/", 1)[1]
        for resource in statements["InvokeSonnetAndNovaForIntegrationTier"]["Resource"]
    ]
    models = _tier_models()
    assert len(models) >= 4, models
    outside = []
    for model in sorted(models):
        if model.startswith("openai."):
            continue  # bedrock-mantle:CreateInference, granted on "*"
        base = model
        for suffix in _SERVICE_TIER_SUFFIXES:
            base = base.removesuffix(suffix)
        if not any(fnmatch.fnmatchcase(base, pattern) for pattern in granted):
            outside.append(model)
    assert not outside, (
        f"the integration tier calls {outside}, which ModelsAndOcrForIntegrationTier "
        "in scripts/sdlc/cfn/credential-vendor.yml does not grant"
    )
