# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The GitLab AI review job's own role: Bedrock only, vended by the runner fleet.

``GitLabReviewRole`` in ``credential-vendor.yml`` is what ``ai_mr_review`` holds in
place of the integration-test role. These tests hold its grant to the GitHub
review role's, derived by reading ``github-oidc-review-role.yml`` rather than
restated, hold its trust to the runner fleet gated on both project tags, and tie
the job's ``REVIEW_ROLE_NAME`` to the role name the template renders.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

CFN = Path(__file__).resolve().parents[1] / "cfn"
REPO_ROOT = Path(__file__).resolve().parents[3]


class _Loader(_YamlLoaderBase):
    """Reads a short-form intrinsic as ``{"!Tag": value}`` so it can be compared."""


def _tagged(loader: yaml.SafeLoader, suffix: str, node: yaml.Node) -> Any:
    if isinstance(node, yaml.ScalarNode):
        value: Any = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    return {f"!{suffix}": value}


_Loader.add_multi_constructor("!", _tagged)


def _load(name: str) -> dict:
    with (CFN / name).open(encoding="utf-8") as handle:
        loader = _Loader(handle)
        try:
            return loader.get_single_data()
        finally:
            loader.dispose()


@pytest.fixture(scope="module")
def vendor() -> dict:
    return _load("credential-vendor.yml")


@pytest.fixture(scope="module")
def review_role(vendor: dict) -> dict:
    return vendor["Resources"]["GitLabReviewRole"]["Properties"]


@pytest.mark.unit
def test_the_grant_is_the_github_review_role_s_grant(review_role: dict) -> None:
    github = _load("github-oidc-review-role.yml")["Resources"]["GitHubReviewRole"]
    assert review_role["Policies"] == github["Properties"]["Policies"]
    actions = {
        action
        for policy in review_role["Policies"]
        for statement in policy["PolicyDocument"]["Statement"]
        for action in statement["Action"]
    }
    assert actions == {"bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"}
    assert "ManagedPolicyArns" not in review_role
    assert "PermissionsBoundary" not in review_role


@pytest.mark.unit
def test_it_trusts_the_runner_fleet_and_this_stack_s_gitlab_role_only(
    vendor: dict, review_role: dict
) -> None:
    """The runner fleet gated on both project tags; optionally (an !If on
    HasSecondGitLab) a second GitLab instance's fleet gated the same way on its
    own group/project; and the stack's own GitLabRole, from whose session the
    review job assumes it."""
    gitlab_trust = vendor["Resources"]["GitLabRole"]["Properties"][
        "AssumeRolePolicyDocument"
    ]["Statement"]
    fleet = gitlab_trust[0]["Principal"]["AWS"]
    statements = review_role["AssumeRolePolicyDocument"]["Statement"]
    assert len(statements) == 3, statements
    runner, second, own = statements
    assert second == {
        "!If": [
            "HasSecondGitLab",
            {
                "Effect": "Allow",
                "Principal": {"AWS": {"!Ref": "SecondGitLabJumpRoleArn"}},
                "Action": ["sts:AssumeRole", "sts:TagSession"],
                "Condition": {
                    "StringEquals": {
                        "aws:PrincipalTag/GitLab:Group": {
                            "!Ref": "SecondGitLabGroupName"
                        },
                        "aws:PrincipalTag/GitLab:Project": {
                            "!Ref": "SecondGitLabProjectName"
                        },
                    }
                },
            },
            {"!Ref": "AWS::NoValue"},
        ]
    }, second
    assert runner["Effect"] == "Allow"
    assert runner["Principal"] == {"AWS": fleet}
    assert sorted(runner["Action"]) == ["sts:AssumeRole", "sts:TagSession"]
    assert runner["Condition"] == {
        "StringEquals": {
            "aws:PrincipalTag/GitLab:Group": {"!Ref": "GitLabGroupName"},
            "aws:PrincipalTag/GitLab:Project": {"!Ref": "GitLabProjectName"},
        }
    }
    assert own == {
        "Effect": "Allow",
        "Principal": {"AWS": {"!GetAtt": "GitLabRole.Arn"}},
        "Action": ["sts:AssumeRole", "sts:TagSession"],
    }


@pytest.mark.unit
def test_the_job_requires_the_name_the_template_renders(
    vendor: dict, review_role: dict
) -> None:
    defaults = {key: spec.get("Default") for key, spec in vendor["Parameters"].items()}
    rendered = review_role["RoleName"]["!Sub"]
    for key, value in defaults.items():
        rendered = rendered.replace("${" + key + "}", str(value))
    jobs = yaml.safe_load((REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"))
    variables = jobs["ai_mr_review"]["variables"]
    assert variables["REVIEW_ROLE_NAME"] == rendered == "idp-sdlc-GitLabReview"
    # A job-level AWS_CREDS_TARGET_ROLE is outranked by the project variable of
    # that name, so the job does not set one; the script assumes the role.
    assert "AWS_CREDS_TARGET_ROLE" not in variables
    script = "\n".join(jobs["ai_mr_review"]["script"])
    assert "--assume-role-from AI_REVIEW_GITLAB_ROLE_ARN" in script
    assert "GitLabReviewRoleArn" in vendor["Outputs"]


@pytest.mark.unit
def test_the_review_job_is_the_only_job_naming_the_review_role() -> None:
    """The UX jobs stay on the integration-test role, which keeps its own Bedrock
    grant for them; only the read-only reviewers move: ``ai_mr_review``, the
    nightly ``edge_sweep``, which runs the same reviewer's session, and
    ``ai_review_gate``, which runs ``ai_mr_review``'s review when a head has none."""
    jobs = yaml.safe_load((REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"))
    naming = sorted(
        name
        for name, job in jobs.items()
        if isinstance(job, dict) and "AI_REVIEW_GITLAB_ROLE_ARN" in str(job)
    )
    assert naming == ["ai_mr_review", "ai_review_gate", "edge_sweep"]
    for name in naming:
        assert jobs[name]["variables"]["REVIEW_ROLE_NAME"] == "idp-sdlc-GitLabReview"


@pytest.mark.unit
def test_gitlab_role_may_assume_itself_for_the_reviewer_s_renewal(vendor: dict) -> None:
    """``ai_mr_review._renew_source`` assumes the job's own role again before each
    renewal of the review role's session, because the runner's session ends an
    hour after it is minted. That needs the self-assume on both sides: the trust
    policy (AssumeRole and TagSession, for the transitive project tags) and the
    identity policy. Without either, a long edge sweep stops about 90 minutes in."""
    role = vendor["Resources"]["GitLabRole"]["Properties"]
    own_arn = {
        "!Sub": "arn:${AWS::Partition}:iam::${AWS::AccountId}:role/${AppId}-${EnvId}-GitLab"
    }
    account_root = {"!Sub": "arn:${AWS::Partition}:iam::${AWS::AccountId}:root"}
    self_trust = {
        statement["Action"]
        for statement in role["AssumeRolePolicyDocument"]["Statement"]
        if isinstance(statement, dict)
        and statement.get("Principal") == {"AWS": account_root}
        and statement.get("Condition")
        == {"StringEquals": {"aws:PrincipalArn": own_arn}}
    }
    assert self_trust == {"sts:AssumeRole", "sts:TagSession"}
    identity = [
        statement
        for policy in role["Policies"]
        if policy["PolicyName"] == "SelfAssumeForCredentialRefresh"
        for statement in policy["PolicyDocument"]["Statement"]
    ]
    assert identity == [
        {
            "Sid": "SelfReAssumeAndTag",
            "Effect": "Allow",
            "Action": ["sts:AssumeRole", "sts:TagSession"],
            "Resource": own_arn,
        }
    ]
