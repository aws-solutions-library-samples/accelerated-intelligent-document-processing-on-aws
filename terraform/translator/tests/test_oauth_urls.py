# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The Cognito client's OAuth URL lists have one writer under Terraform.

Without it, in API Gateway hosting the next ``terraform apply`` after a deploy
reverts the URLs ``WebUIClientOAuthUrlsG2`` added, and Hosted UI sign-in fails
until the next release (idp_tf/oauth_urls.py)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from idp_tf import oauth_urls
from idp_tf.translate import LIFECYCLE_OVERRIDES

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]


def _template() -> dict[str, Any]:
    from idp_tf.expand import load_template  # noqa: PLC0415

    return load_template(ROOT / "template.yaml")


@pytest.fixture(scope="module")
def template() -> dict[str, Any]:
    return _template()


def test_the_custom_resource_writes_the_clients_declared_lists(template):
    out = oauth_urls.custom_resource_writes_oauth_urls(template)
    props = out["Resources"][oauth_urls.CUSTOM_RESOURCE]["Properties"]
    client = template["Resources"]["UserPoolClient"]["Properties"]
    assert props["DeclaredOAuthUrls"] == {
        "CallbackURLs": client["CallbackURLs"],
        "LogoutURLs": client["LogoutURLs"],
    }
    assert props["WebUIBaseUrl"] == {
        "Fn::If": [
            "UseApiGatewayHosting",
            {"Fn::GetAtt": ["APIRESOLVERSTACK", "Outputs.HttpApiEndpoint"]},
            "",
        ]
    }


def test_a_release_before_the_g2_rename_is_rewritten_under_its_old_id(template):
    """Releases before 0.7.0 call the custom resource ``WebUIClientOAuthUrls``,
    and the release replay translates them with this translator: the rewrite must
    still apply, or their module brings the drift back."""
    old = copy.deepcopy(template)
    res = old["Resources"]
    res["WebUIClientOAuthUrls"] = res.pop(oauth_urls.CUSTOM_RESOURCE)
    out = oauth_urls.custom_resource_writes_oauth_urls(old)
    props = out["Resources"]["WebUIClientOAuthUrls"]["Properties"]
    assert "DeclaredOAuthUrls" in props
    assert out["Resources"]["WebUIClientOAuthUrls"]["Condition"] == oauth_urls.ALWAYS
    both = copy.deepcopy(template)
    both["Resources"]["WebUIClientOAuthUrls"] = copy.deepcopy(
        both["Resources"][oauth_urls.CUSTOM_RESOURCE]
    )
    with pytest.raises(oauth_urls.OAuthUrlsShapeError, match="both"):
        oauth_urls.custom_resource_writes_oauth_urls(both)


def test_the_post_deploy_resources_run_in_every_hosting_mode(template):
    out = oauth_urls.custom_resource_writes_oauth_urls(template)
    assert out["Conditions"][oauth_urls.ALWAYS] == {"Fn::Equals": ["true", "true"]}
    for lid in oauth_urls.POST_DEPLOY_RESOURCES:
        assert out["Resources"][lid]["Condition"] == oauth_urls.ALWAYS
    # Nothing else in the template moved off the hosting condition.
    moved = [
        lid
        for lid, res in template["Resources"].items()
        if res.get("Condition") != out["Resources"][lid].get("Condition")
    ]
    assert sorted(moved) == sorted(oauth_urls.POST_DEPLOY_RESOURCES)


def test_the_argument_is_not_modified(template):
    before = copy.deepcopy(template)
    oauth_urls.custom_resource_writes_oauth_urls(template)
    assert template == before


def test_the_client_ignores_later_changes_to_its_lists():
    attrs, _reason = LIFECYCLE_OVERRIDES[
        ("AWS::Cognito::UserPoolClient", "UserPoolClient")
    ]
    assert attrs == ["callback_urls", "logout_urls"]


def test_a_template_without_the_custom_resource_is_returned_unchanged():
    t = {"Resources": {"UserPoolClient": {"Type": "AWS::Cognito::UserPoolClient"}}}
    assert oauth_urls.custom_resource_writes_oauth_urls(t) is t


@pytest.mark.parametrize(
    "break_it",
    [
        lambda t: t["Resources"]["WebUIClientOAuthUrlsRole"].pop("Condition"),
        lambda t: t["Resources"].pop("WebUIClientOAuthUrlsLogGroup"),
        lambda t: t["Resources"]["UserPoolClient"]["Properties"].pop("CallbackURLs"),
        lambda t: t["Resources"][oauth_urls.CUSTOM_RESOURCE]["Properties"].update(
            WebUIBaseUrl="https://example.com"
        ),
        lambda t: t["Resources"][oauth_urls.CUSTOM_RESOURCE]["Properties"].update(
            UserPoolClientId="someone-else"
        ),
        lambda t: t["Conditions"].update(
            {oauth_urls.ALWAYS: {"Fn::Equals": ["a", "a"]}}
        ),
        lambda t: t["Resources"][oauth_urls.CUSTOM_RESOURCE]["Properties"].update(
            DeclaredOAuthUrls={}
        ),
        lambda t: t["Resources"]["UserPoolClient"].update(Type="AWS::SQS::Queue"),
    ],
    ids=[
        "condition",
        "missing-resource",
        "no-callbacks",
        "base-url",
        "client-id",
        "always-taken",
        "declared-set",
        "client-type",
    ],
)
def test_a_template_of_another_shape_fails_the_translation(template, break_it):
    t = copy.deepcopy(template)
    break_it(t)
    with pytest.raises(oauth_urls.OAuthUrlsShapeError):
        oauth_urls.custom_resource_writes_oauth_urls(t)


@pytest.mark.parametrize(
    ("a", "b", "rendered"),
    [
        ("true", "true", "true"),
        ("a", "b", "false"),
        (True, "true", "true"),
        (1, "1", "true"),
    ],
)
def test_equals_between_two_literals_is_a_constant(tmp_path, a, b, rendered):
    # checkov reads `tostring("true") == tostring("true")` as false and drops
    # every resource counted on it, so the always-true condition renders as a
    # constant to keep the post-deploy resources scanned.
    from idp_tf.awscc_schema import AwsccSchema  # noqa: PLC0415
    from idp_tf.translate import Translator  # noqa: PLC0415

    schema = tmp_path / "schema.json"
    schema.write_text(
        '{"format_version": "1.0", "provider_schemas": '
        '{"registry.terraform.io/hashicorp/awscc": {"resource_schemas": {}}}}'
    )
    tr = Translator({"Resources": {}}, AwsccSchema(schema))
    assert tr.expr({"Fn::Equals": [a, b]}) == rendered
