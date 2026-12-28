# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The API Gateway stage root redirects to ``index.html`` (WebUIHosting=APIGateway).

The web UI is built with relative asset URLs (Vite ``base: './'``), so one bundle
serves both hosting modes. Under API Gateway hosting the UI lives under ``/api/``,
and ``./assets/x.js`` resolves to ``/assets/x.js`` when the page URL is ``/api``
without a trailing slash, which API Gateway answers with 403 and a blank page.
API Gateway routes ``/api`` and ``/api/`` to the same stage-root method, so the
method cannot serve ``index.html`` for one and redirect the other: it redirects
both to ``/<stage>/index.html``, keeping the query string, because the OAuth
return from Cognito arrives at the stage root carrying ``?code=...&state=...``.

These are the properties a live run of the redirect needed (spike S1, check 4),
held offline. Whether API Gateway then answers 302 with that Location is only
observable on a deployed stack.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
API_TEMPLATE = REPO_ROOT / "nested" / "api-resolvers" / "template.yaml"
_REF_ARGS = ["WebUiSecurity", "RootRedirectTemplate", "Value"]
#: The loader keeps the short-form tag as written, so both spellings are accepted.
TEMPLATE_REFS = ({"Fn::FindInMap": _REF_ARGS}, {"!FindInMap": _REF_ARGS})


@pytest.fixture(scope="module")
def template() -> dict:
    from idp_sdk._core.cfn_yaml import load_cfn_template

    return load_cfn_template(str(API_TEMPLATE))


@pytest.fixture(scope="module")
def root(template: dict) -> dict:
    return template["Resources"]["WebUIRootMethod"]["Properties"]


@pytest.fixture(scope="module")
def redirect_template(template: dict) -> str:
    return template["Mappings"]["WebUiSecurity"]["RootRedirectTemplate"]["Value"]


def test_the_root_is_a_mock_that_reads_nothing(root: dict) -> None:
    integration = root["Integration"]
    assert integration["Type"] == "MOCK"
    assert "Uri" not in integration and "Credentials" not in integration
    assert integration["RequestTemplates"] == {
        "application/json": '{"statusCode": 302}'
    }


def test_it_answers_only_302_with_a_declared_location(root: dict) -> None:
    responses = root["Integration"]["IntegrationResponses"]
    assert [r["StatusCode"] for r in responses] == ["302"]
    declared = root["MethodResponses"]
    assert [r["StatusCode"] for r in declared] == ["302"]
    assert (
        declared[0]["ResponseParameters"].get("method.response.header.Location") is True
    )


def test_binary_media_types_cannot_break_it(root: dict) -> None:
    """With BinaryMediaTypes */*, a browser's Accept: */* otherwise gets a 500."""
    assert root["Integration"]["ContentHandling"] == "CONVERT_TO_TEXT"
    assert (
        root["Integration"]["IntegrationResponses"][0]["ContentHandling"]
        == "CONVERT_TO_TEXT"
    )


def test_every_content_type_uses_the_one_template(root: dict) -> None:
    templates = root["Integration"]["IntegrationResponses"][0]["ResponseTemplates"]
    assert set(templates) == {
        "application/json",
        "application/xml",
        "text/xml",
        "text/html",
        "text/plain",
    }
    assert all(value in TEMPLATE_REFS for value in templates.values())


def test_the_location_stays_on_this_api_and_encodes_the_query(
    redirect_template: str,
) -> None:
    location_lines = [
        line
        for line in redirect_template.splitlines()
        if "responseOverride.header.Location" in line
    ]
    assert location_lines == [
        '#set($context.responseOverride.header.Location = "/$context.stage/index.html$qs")'
    ]
    assert "$util.urlEncode($k)" in redirect_template
    assert "$util.urlEncode($input.params().querystring.get($k))" in redirect_template


def test_the_template_calls_no_java_string_method(redirect_template: str) -> None:
    """Measured: endsWith/substring in this template made API Gateway answer 500."""
    for method in (
        ".endsWith(",
        ".substring(",
        ".startsWith(",
        ".replace(",
        ".length(",
    ):
        assert method not in redirect_template, method
