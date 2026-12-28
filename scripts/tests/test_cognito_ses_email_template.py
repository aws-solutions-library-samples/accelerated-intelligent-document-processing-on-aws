# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Cognito's email through an Amazon SES identity, off by default (#2794).

``CognitoEmailSesIdentityArn`` and ``CognitoEmailFromAddress`` choose how the web
UI's user pool sends its invitation, verification and password-reset emails. The
properties that matter, each asserted here against ``template.yaml``:

* empty (the default), ``EmailConfiguration`` renders exactly what it rendered
  before the parameters existed, so an existing stack's pool sees no change on
  update;
* set, it renders ``EmailSendingAccount: DEVELOPER`` with the identity as
  ``SourceArn``, and ``From`` only when a From address is given;
* a From address without an identity is refused by a rule rather than ignored;
* the parameters' patterns accept the ARNs and addresses SES and Cognito take and
  refuse the shapes that would fail only at deploy time;
* the root template grants no ``ses:`` action: Cognito sends with its own
  service-linked role, so the stack needs no SES permission at all.

A small evaluator resolves ``Fn::If``, ``Ref`` and ``AWS::NoValue`` for a given
set of parameter values, so each case reads the property CloudFormation would
pass to Cognito.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
MAIN_TEMPLATE = REPO / "template.yaml"

ARN_PARAM = "CognitoEmailSesIdentityArn"
FROM_PARAM = "CognitoEmailFromAddress"
NO_VALUE = object()


class _CfnLoader(_YamlLoaderBase):
    """A safe loader that reads CloudFormation short-form tags as ``Fn::`` mappings."""


def _tag(loader: yaml.Loader, suffix: str, node: yaml.Node) -> dict:
    name = "Ref" if suffix == "Ref" else f"Fn::{suffix}"
    if isinstance(node, yaml.ScalarNode):
        return {name: loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {name: loader.construct_sequence(node, deep=True)}
    return {name: loader.construct_mapping(node, deep=True)}


_CfnLoader.add_multi_constructor("!", _tag)


@pytest.fixture(scope="module")
def template() -> dict:
    loader = _CfnLoader(MAIN_TEMPLATE.read_text(encoding="utf-8"))
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


def _evaluate(value: Any, template: dict, params: dict[str, str]) -> Any:
    """``value`` with conditions, parameter Refs and AWS::NoValue resolved."""
    if isinstance(value, list):
        items = [_evaluate(item, template, params) for item in value]
        return [item for item in items if item is not NO_VALUE]
    if not isinstance(value, dict):
        return value
    if set(value) == {"Ref"}:
        name = value["Ref"]
        if name == "AWS::NoValue":
            return NO_VALUE
        if name in params:
            return params[name]
        return template["Parameters"][name].get("Default", value)
    if set(value) == {"Fn::If"}:
        condition, when_true, when_false = value["Fn::If"]
        chosen = when_true if _condition(condition, template, params) else when_false
        return _evaluate(chosen, template, params)
    resolved = {key: _evaluate(item, template, params) for key, item in value.items()}
    return {key: item for key, item in resolved.items() if item is not NO_VALUE}


def _condition(name: str, template: dict, params: dict[str, str]) -> bool:
    return _truth(template["Conditions"][name], template, params)


def _truth(expression: Any, template: dict, params: dict[str, str]) -> bool:
    if isinstance(expression, dict):
        ((function, argument),) = expression.items()
        if function == "Fn::Not":
            return not _truth(argument[0], template, params)
        if function == "Fn::Equals":
            left, right = (_evaluate(side, template, params) for side in argument)
            return left == right
        if function == "Condition":
            return _condition(argument, template, params)
    raise AssertionError(f"the evaluator does not read {expression!r}")


def _email_configuration(template: dict, **params: str) -> Any:
    pool = template["Resources"]["UserPool"]["Properties"]
    return _evaluate(pool["EmailConfiguration"], template, params)


IDENTITY = "arn:aws:ses:us-west-2:123456789012:identity/idp.example.com"


@pytest.mark.parametrize("name", [ARN_PARAM, FROM_PARAM])
def test_both_parameters_are_optional_and_grouped_with_user_authentication(
    template, name
):
    assert template["Parameters"][name]["Type"] == "String"
    assert template["Parameters"][name]["Default"] == ""
    groups = template["Metadata"]["AWS::CloudFormation::Interface"]["ParameterGroups"]
    (group,) = [g for g in groups if name in g["Parameters"]]
    assert group["Label"]["default"] == "User Authentication"


def test_off_renders_cognitos_default_email_exactly_as_before(template):
    # The value the pool carried before these parameters existed. Anything else
    # would be a property change on every existing stack's next update.
    assert _email_configuration(template) == {"EmailSendingAccount": "COGNITO_DEFAULT"}


def test_on_sends_through_the_identity_from_the_given_address(template):
    configuration = _email_configuration(
        template,
        **{ARN_PARAM: IDENTITY, FROM_PARAM: "IDP Admin <idp@idp.example.com>"},
    )
    assert configuration == {
        "EmailSendingAccount": "DEVELOPER",
        "SourceArn": IDENTITY,
        "From": "IDP Admin <idp@idp.example.com>",
    }


def test_on_without_a_from_address_leaves_from_to_cognito(template):
    identity = "arn:aws:ses:us-west-2:123456789012:identity/idp@example.com"
    configuration = _email_configuration(template, **{ARN_PARAM: identity})
    assert configuration == {"EmailSendingAccount": "DEVELOPER", "SourceArn": identity}


def test_a_from_address_without_an_identity_is_refused(template):
    rule = template["Rules"]["CognitoEmailFromAddressNeedsSesIdentity"]
    assert rule["RuleCondition"] == {
        "Fn::Not": [{"Fn::Equals": [{"Ref": FROM_PARAM}, ""]}]
    }
    (assertion,) = rule["Assertions"]
    assert assertion["Assert"] == {
        "Fn::Not": [{"Fn::Equals": [{"Ref": ARN_PARAM}, ""]}]
    }
    assert _truth(assertion["Assert"], template, {}) is False
    assert _truth(assertion["Assert"], template, {ARN_PARAM: IDENTITY}) is True


@pytest.mark.parametrize(
    "value",
    [
        "",
        IDENTITY,
        "arn:aws:ses:us-east-1:123456789012:identity/admin@example.com",
        "arn:aws-us-gov:ses:us-gov-west-1:123456789012:identity/example.gov",
        "arn:aws:ses:eu-central-1:123456789012:identity/example.com",
    ],
)
def test_the_identity_pattern_accepts_ses_identity_arns(template, value):
    pattern = template["Parameters"][ARN_PARAM]["AllowedPattern"]
    assert re.fullmatch(pattern, value)


@pytest.mark.parametrize(
    "value",
    [
        "idp.example.com",
        "arn:aws:ses:us-west-2:123456789012:configuration-set/idp",
        "arn:aws:sns:us-west-2:123456789012:identity/example.com",
        "arn:aws:ses:us-west-2:1234:identity/example.com",
        "arn:aws:ses:us-west-2:123456789012:identity/",
        "arn:aws:ses:us-west-2:123456789012:identity/a b.com",
    ],
)
def test_the_identity_pattern_refuses_other_values(template, value):
    pattern = template["Parameters"][ARN_PARAM]["AllowedPattern"]
    assert not re.fullmatch(pattern, value)


@pytest.mark.parametrize(
    "value", ["", "idp@example.com", "IDP Admin <idp@example.com>", "<idp@example.com>"]
)
def test_the_from_pattern_accepts_addresses(template, value):
    assert re.fullmatch(template["Parameters"][FROM_PARAM]["AllowedPattern"], value)


@pytest.mark.parametrize(
    "value",
    [
        "example.com",
        "IDP Admin",
        "a@b\nBcc: x@y.com",
        "a@b@c.com",
        "<>",
        "IDP <a@b.com",
        "a@b.com>",
        "A@B <a@b.com>",
    ],
)
def test_the_from_pattern_refuses_non_addresses(template, value):
    assert not re.fullmatch(template["Parameters"][FROM_PARAM]["AllowedPattern"], value)


def _strings(node: Any):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, list):
        for item in node:
            yield from _strings(item)


def _actions(node: Any):
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("Action", "NotAction"):
                for item in value if isinstance(value, list) else [value]:
                    if isinstance(item, str):
                        yield item
                    else:  # an Fn::If or other intrinsic around the actions
                        yield from _strings(item)
            else:
                yield from _actions(value)
    elif isinstance(node, list):
        for item in node:
            yield from _actions(item)


def test_the_root_template_grants_no_ses_action(template):
    # Cognito sends with AWSServiceRoleForAmazonCognitoIdpEmailService, which AWS
    # defines; a grant here would be a permission nothing in the stack uses.
    granted = [
        action
        for action in _actions(template["Resources"])
        if isinstance(action, str) and action.lower().startswith("ses:")
    ]
    assert granted == []
