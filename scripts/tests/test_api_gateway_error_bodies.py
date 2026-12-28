# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""API Gateway's own error responses carry a fixed body.

When API Gateway answers a request itself, before any integration runs (the
authorizer refuses it, the signature does not match, the request is throttled or
filtered), it sends a gateway response. Without ``ResponseTemplates`` the body is
``{"message":$context.error.messageString}``, the service's own text, which for a
signed request repeats the canonical request and names the caller's role and the
method ARN.

The rule is checked over every template content discovery finds and every
``AWS::ApiGateway::GatewayResponse`` in it, rather than over the two resources by
name, so a gateway response added anywhere is held to it too. Each one carries
``ResponseTemplates`` for ``application/json`` (API Gateway's default key) and the
other content types a client may ask for, and no template value reads the error
message, ``$input`` or ``$util``. The only ``$`` a template may use is
``$context.error.responseType``, a fixed enumeration such as ``UNAUTHORIZED``.

``DEFAULT_4XX`` and ``DEFAULT_5XX`` must exist on the REST API in
``nested/api-resolvers/template.yaml``: every response type without its own
definition inherits them, so their absence would restore the default body for
every error.

What this cannot establish is the service's template selection at runtime for a
given ``Accept`` header.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
API_TEMPLATE = "nested/api-resolvers/template.yaml"
API_ID = "HttpApi"
REQUIRED_RESPONSE_TYPES = ("DEFAULT_4XX", "DEFAULT_5XX")
REQUIRED_TEMPLATE_KEYS = (
    "application/json",
    "application/xml",
    "text/xml",
    "text/html",
    "text/plain",
)
#: The one variable reference a template may make.
ALLOWED_REFERENCE = "$context.error.responseType"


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


def _gateway_responses() -> dict[str, dict]:
    found: dict[str, dict] = {}
    for path in _templates():
        resources = _load(path).get("Resources") or {}
        for logical_id, resource in resources.items():
            if not isinstance(resource, dict):
                continue
            if resource.get("Type") != "AWS::ApiGateway::GatewayResponse":
                continue
            found[f"{path.relative_to(REPO_ROOT)}:{logical_id}"] = (
                resource.get("Properties") or {}
            )
    return found


GATEWAY_RESPONSES = _gateway_responses()


def _ref(node) -> str:
    """The logical id a ``!Ref`` names, whichever form the loader returns."""
    if isinstance(node, dict):
        for key in ("Ref", "!Ref"):
            if key in node:
                return str(node[key])
    return str(node)


def test_the_api_has_both_default_responses():
    types = {
        props.get("ResponseType")
        for site, props in GATEWAY_RESPONSES.items()
        if site.startswith(f"{API_TEMPLATE}:")
        and _ref(props.get("RestApiId")) == API_ID
    }
    missing = set(REQUIRED_RESPONSE_TYPES) - types
    assert not missing, (
        f"{API_TEMPLATE} has no gateway response for {sorted(missing)} on {API_ID}; "
        "API Gateway would answer those errors with its default body"
    )


@pytest.mark.parametrize("site", sorted(GATEWAY_RESPONSES))
def test_every_gateway_response_has_a_fixed_body(site):
    templates = GATEWAY_RESPONSES[site].get("ResponseTemplates") or {}
    missing = [key for key in REQUIRED_TEMPLATE_KEYS if key not in templates]
    assert not missing, f"{site} has no ResponseTemplates for {missing}"
    for key, body in templates.items():
        assert isinstance(body, str), f"{site} {key}: template is not a literal"
        others = re.sub(re.escape(ALLOWED_REFERENCE), "", body)
        assert "$" not in others, (
            f"{site} {key}: the template reads {body!r}; only "
            f"{ALLOWED_REFERENCE} may appear, so no error message, $input or "
            "$util reaches the caller"
        )
