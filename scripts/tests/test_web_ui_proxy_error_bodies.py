# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""An API Gateway S3 integration never relays S3's error document to the caller.

With ``WebUIHosting=APIGateway`` the REST API serves the SPA through a
``Type: AWS`` S3 integration (``WebUIProxyMethod`` in
``nested/api-resolvers/template.yaml``; the stage root, ``WebUIRootMethod``, is a
MOCK that redirects to ``index.html``), with ``AuthorizationType: NONE``. An S3
error body describes the signed request that failed: the bucket, the account and
the assumed role, and for a signature mismatch the access key id, the session
token and the canonical request. Without a response template API Gateway passes
that document through unchanged.

The rule is checked over every template content discovery finds and every
``AWS::ApiGateway::Method`` whose integration targets S3, rather than over the two
methods by name, so a third S3 integration added anywhere is held to it too.
For each one:

* every status S3 can answer with an error (400-599) is selected by some
  integration response that is not the default, so none falls through to the
  default 200 response, which passes the object bytes through;
* every such error response sets ``ContentHandling: CONVERT_TO_TEXT``. The API
  declares ``BinaryMediaTypes: */*``, so S3's XML is a binary payload, and API
  Gateway passes a binary payload through without applying a template unless
  ``ContentHandling`` is set;
* it carries ``ResponseTemplates`` for ``application/json`` (API Gateway's
  default key) and for each content type an S3 error document or a browser
  ``Accept`` header names, and no template value reads anything (no ``$``, so
  no ``$input``, ``$util`` or ``$context`` reference can echo the upstream body);
* it maps a static ``Content-Type`` and the method response declares that
  header, or API Gateway drops it without failing the deployment.

What this cannot establish is the service's own template selection at runtime;
``validate_apigw_global_hosting`` in ``scripts/sdlc/codebuild_deployment.py``
fetches a missing asset from a deployed stack and checks the body it returns.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]

#: The methods known to integrate with S3 today. Used only to prove discovery
#: sees them, not to scope the rule.
#: ``WebUIRootMethod`` is not one: it is a MOCK that only redirects to
#: ``index.html``, which ``WebUIProxyMethod`` serves.
DISCOVERY_ANCHORS = {
    "nested/api-resolvers/template.yaml:WebUIProxyMethod",
}
#: Content types a template must be keyed under. ``application/json`` is the key
#: API Gateway falls back to; ``application/xml`` is what S3 error documents carry.
REQUIRED_TEMPLATE_KEYS = (
    "application/json",
    "application/xml",
    "text/xml",
    "text/html",
    "text/plain",
)
CONTENT_TYPE = "method.response.header.Content-Type"
ERROR_STATUSES = [str(code) for code in range(400, 600)]


def _load(path: Path) -> dict:
    from idp_sdk._core.cfn_yaml import load_cfn_template

    return load_cfn_template(str(path))


def _templates() -> list[Path]:
    listed = subprocess.run(  # noqa: S603 - fixed argv
        ["bash", "scripts/discover_templates.sh", "cfn"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    ).stdout.split()
    return [REPO_ROOT / p for p in listed]


def _text(node: Any) -> str:
    """Every string inside ``node``, so an intrinsic-wrapped Uri still reads."""
    return json.dumps(node, default=lambda o: getattr(o, "value", str(o)))


def _targets_s3(integration: dict) -> bool:
    """An AWS-service integration whose Uri names the S3 service.

    API Gateway spells an AWS-service integration Uri
    ``arn:<partition>:apigateway:<region>:<service>:<path|action>/...``, so the
    service is the segment after the region.
    """
    if str(integration.get("Type", "")).upper() not in ("AWS", "AWS_PROXY"):
        return False
    # The region is a literal or a `${...}` substitution, which itself contains
    # colons (`${AWS::Region}`).
    region = r"(?:\$\{[^}]*\}|[^:\"$]*)"
    pattern = rf":apigateway:{region}:s3:(?:path|action)/"
    return re.search(pattern, _text(integration)) is not None


def _s3_methods() -> dict[str, dict]:
    found: dict[str, dict] = {}
    for path in _templates():
        resources = _load(path).get("Resources") or {}
        for logical_id, resource in resources.items():
            if not isinstance(resource, dict):
                continue
            if resource.get("Type") != "AWS::ApiGateway::Method":
                continue
            props = resource.get("Properties") or {}
            integration = props.get("Integration") or {}
            if _targets_s3(integration):
                found[f"{path.relative_to(REPO_ROOT)}:{logical_id}"] = props
    return found


S3_METHODS = _s3_methods()


def test_discovery_finds_the_s3_integrations():
    missing = DISCOVERY_ANCHORS - set(S3_METHODS)
    assert not missing, (
        f"discovery no longer sees {sorted(missing)}; the checks below would "
        "pass over an empty set"
    )


def _error_responses(props: dict) -> list[dict]:
    return [
        r
        for r in props["Integration"].get("IntegrationResponses") or []
        if r.get("SelectionPattern")
    ]


@pytest.mark.parametrize("method", sorted(S3_METHODS))
def test_every_error_status_is_selected_by_an_error_response(method):
    props = S3_METHODS[method]
    patterns = [r["SelectionPattern"] for r in _error_responses(props)]
    unselected = [
        code
        for code in ERROR_STATUSES
        if not any(re.fullmatch(p, code) for p in patterns)
    ]
    assert not unselected, (
        f"{method}: S3 statuses {unselected[:5]}... match no error response, so "
        "they fall through to the default response and its pass-through body"
    )


@pytest.mark.parametrize("method", sorted(S3_METHODS))
def test_every_error_response_replaces_the_upstream_body(method):
    props = S3_METHODS[method]
    responses = _error_responses(props)
    assert responses, f"{method} declares no error integration responses"
    declared = {
        r["StatusCode"]: (r.get("ResponseParameters") or {})
        for r in props.get("MethodResponses") or []
    }
    for response in responses:
        status = response["StatusCode"]
        where = f"{method} {status} ({response['SelectionPattern']})"
        assert response.get("ContentHandling") == "CONVERT_TO_TEXT", (
            f"{where}: without ContentHandling: CONVERT_TO_TEXT a binary S3 body "
            "is passed through and no response template is applied"
        )
        templates = response.get("ResponseTemplates") or {}
        missing = [k for k in REQUIRED_TEMPLATE_KEYS if k not in templates]
        assert not missing, f"{where}: no response template for {missing}"
        for content_type, body in templates.items():
            assert isinstance(body, str) and body.strip(), (
                f"{where}: the {content_type} template must be a fixed, non-empty "
                f"string; got {body!r}"
            )
            assert "$" not in body and "#" not in body, (
                f"{where}: the {content_type} template contains VTL ({body!r}); "
                "a fixed body cannot reference $input, $util or $context"
            )
        content_type = (response.get("ResponseParameters") or {}).get(CONTENT_TYPE)
        assert (
            isinstance(content_type, str)
            and content_type.startswith("'")
            and content_type.endswith("'")
        ), (
            f"{where}: Content-Type must be a static value, not the integration's "
            f"own header; got {content_type!r}"
        )
        assert declared.get(status, {}).get(CONTENT_TYPE) is True, (
            f"{where}: MethodResponse {status} does not declare Content-Type, so "
            "API Gateway drops the mapped header"
        )


def test_the_rule_rejects_what_it_claims_to():
    """Probe the S3 detector directly, so a broken detector cannot read as clean."""
    s3 = {
        "Type": "AWS",
        "Uri": {
            "Fn::Sub": "arn:${AWS::Partition}:apigateway:${AWS::Region}:s3:path/b/k"
        },
    }
    assert _targets_s3(s3)
    assert _targets_s3({**s3, "Type": "aws"})
    assert _targets_s3({"Type": "AWS", "Uri": {"!Sub": s3["Uri"]["Fn::Sub"]}})
    assert _targets_s3(
        {
            "Type": "AWS",
            "Uri": "arn:aws-us-gov:apigateway:us-gov-west-1:s3:action/GetObject",
        }
    )
    assert not _targets_s3({**s3, "Type": "HTTP"})
    assert not _targets_s3(
        {
            "Type": "AWS",
            "Uri": "arn:aws:apigateway:us-east-1:lambda:path/2015-03-31/functions/x",
        }
    )
