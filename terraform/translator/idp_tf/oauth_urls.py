# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Give the Cognito client's OAuth URL lists one writer under Terraform.

In API Gateway hosting the Web UI's URL is ``APIRESOLVERSTACK``'s
``HttpApiEndpoint`` output. ``UserPoolClient`` cannot name it: the nested stack
waits for FeaturePlatformStack, which uses the client, so the template declares a
placeholder callback URL and the ``WebUIClientOAuthUrlsG2`` custom resource adds the
real URLs after both exist, re-running on every published release.

Under CloudFormation that works because an update with an unchanged template does
nothing. Under Terraform the client owns its URL lists, so the next ``terraform
apply`` reads the URLs the custom resource added as drift and puts the
placeholder back, while the invocation, whose input changes only with a release,
does not run again; Hosted UI sign-in then fails until the next release. The
client cannot name the URL under Terraform either: the module translated from the
nested stack depends on the whole FeaturePlatformStack module, so anything in it
waits for the client.

So the module gives the lists one writer, the custom resource:

* ``UserPoolClient`` ignores later changes to ``callback_urls`` and
  ``logout_urls`` (``translate.LIFECYCLE_OVERRIDES``). It still creates the
  client with the declared lists, which Cognito needs at creation.
* ``WebUIClientOAuthUrlsG2`` is passed the client's declared lists as
  ``DeclaredOAuthUrls`` and writes exactly those, plus the API Gateway URLs in
  that hosting mode. Its input then changes whenever the declared lists do, so
  a changed custom domain or CloudFront domain still reaches the client.
* It and the three resources it needs run in every hosting mode, because in
  CloudFront hosting it is the only writer of the lists too. Their condition is
  replaced by one that is always true rather than dropped, so an existing API
  Gateway deployment keeps their ``[0]`` addresses.

The handler reads ``DeclaredOAuthUrls`` only when it is present, so the
CloudFormation stack, which never passes it, keeps its merge behaviour.

This widens where the handler's update runs: a full replace of the client,
echoing back the fields the Lambda runtime's botocore models, now runs in every
Terraform deployment, CloudFront-hosted ones included, once per release. A
writable field that botocore does not model would be cleared by it; Terraform
reads that as drift on the next plan and the following apply restores it, since
``ignore_changes`` covers only the two URL lists.

The rewrite applies to a template holding the ``WebUIClientOAuthUrlsG2`` custom
resource, or ``WebUIClientOAuthUrls``, its logical id before 0.7.0 renamed it (its
function became an image, so its ServiceToken changed), which the release replay
still translates. It fails the translation when that template no longer has the
shape it expects, so a template change cannot silently bring the drift back.
"""

from __future__ import annotations

import copy
from typing import Any

CLIENT = "UserPoolClient"
CUSTOM_RESOURCE = "WebUIClientOAuthUrlsG2"
#: The custom resource's logical ids, current first: releases before 0.7.0 call
#: it ``WebUIClientOAuthUrls``.
CUSTOM_RESOURCE_IDS = (CUSTOM_RESOURCE, "WebUIClientOAuthUrls")
#: The resources the custom resource needs to run.
SUPPORT_RESOURCES = (
    "WebUIClientOAuthUrlsFunction",
    "WebUIClientOAuthUrlsRole",
    "WebUIClientOAuthUrlsLogGroup",
)
#: The custom resource and the resources it needs to run.
POST_DEPLOY_RESOURCES = (CUSTOM_RESOURCE, *SUPPORT_RESOURCES)
HOSTING_CONDITION = "UseApiGatewayHosting"
#: Always true; replaces HOSTING_CONDITION on POST_DEPLOY_RESOURCES.
ALWAYS = "TerraformWritesOAuthUrls"
NESTED_STACK = "APIRESOLVERSTACK"
ENDPOINT_OUTPUT = "Outputs.HttpApiEndpoint"
DECLARED = "DeclaredOAuthUrls"
NO_VALUE = {"Ref": "AWS::NoValue"}


class OAuthUrlsShapeError(Exception):
    """The template no longer has the shape this rewrite was written against."""


def _expect(ok: bool, message: str) -> None:
    if not ok:
        raise OAuthUrlsShapeError(message)


def custom_resource_writes_oauth_urls(template: dict[str, Any]) -> dict[str, Any]:
    """``template`` with ``WebUIClientOAuthUrlsG2`` (or its pre-0.7.0 id) the
    writer of the client's URL lists in every hosting mode.

    Returns ``template`` itself when it holds neither id, and a copy otherwise;
    the argument is never modified."""
    resources = template.get("Resources") or {}
    present = [lid for lid in CUSTOM_RESOURCE_IDS if lid in resources]
    if not present:
        return template
    _expect(len(present) == 1, f"the template has both {' and '.join(present)}")
    custom_id = present[0]
    conditions = template.get("Conditions") or {}
    _expect(ALWAYS not in conditions, f"the template already has a {ALWAYS} condition")
    client = resources.get(CLIENT) or {}
    _expect(
        client.get("Type") == "AWS::Cognito::UserPoolClient",
        f"{CLIENT} is not an AWS::Cognito::UserPoolClient",
    )
    client_props = client.get("Properties") or {}
    _expect("CallbackURLs" in client_props, f"{CLIENT} declares no CallbackURLs")
    out_resources = dict(resources)
    for lid in (custom_id, *SUPPORT_RESOURCES):
        res = resources.get(lid)
        _expect(res is not None, f"the template has no {lid}")
        _expect(
            res.get("Condition") == HOSTING_CONDITION,
            f"{lid} is not conditioned on {HOSTING_CONDITION}",
        )
        out_resources[lid] = {**res, "Condition": ALWAYS}
    custom = out_resources[custom_id]
    props = copy.deepcopy(custom.get("Properties") or {})
    _expect(
        props.get("UserPoolClientId") == {"Ref": CLIENT},
        f"{custom_id}.UserPoolClientId is not Ref {CLIENT}",
    )
    _expect(
        props.get("WebUIBaseUrl") == {"Fn::GetAtt": [NESTED_STACK, ENDPOINT_OUTPUT]},
        f"{custom_id}.WebUIBaseUrl is not {NESTED_STACK}.{ENDPOINT_OUTPUT}",
    )
    _expect(DECLARED not in props, f"{custom_id} already sets {DECLARED}")
    # The API Gateway URLs only in that hosting mode; an empty base URL adds none.
    props["WebUIBaseUrl"] = {"Fn::If": [HOSTING_CONDITION, props["WebUIBaseUrl"], ""]}
    declared = {"CallbackURLs": copy.deepcopy(client_props["CallbackURLs"])}
    if "LogoutURLs" in client_props:
        declared["LogoutURLs"] = copy.deepcopy(client_props["LogoutURLs"])
    props[DECLARED] = declared
    out_resources[custom_id] = {**custom, "Properties": props}
    out = dict(template)
    out["Conditions"] = {**conditions, ALWAYS: {"Fn::Equals": ["true", "true"]}}
    out["Resources"] = out_resources
    return out
