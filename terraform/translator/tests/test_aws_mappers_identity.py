"""The identity family's hand mappings to hashicorp/aws (aws_mappers_identity)."""

from __future__ import annotations

import re
from typing import Any

import pytest
from idp_tf import aws_mappers_identity as ident
from idp_tf import mapper_registry
from idp_tf.awscc_schema import AwsccSchema
from idp_tf.cli import VENDORED_SCHEMA
from idp_tf.translate import TranslationError, Translator

TYPES = frozenset(ident.MAPPERS)


@pytest.fixture(scope="module")
def schema() -> AwsccSchema:
    return AwsccSchema(VENDORED_SCHEMA)


def translator(resources: dict[str, Any], schema: AwsccSchema, **extra) -> Translator:
    template = {
        "Parameters": {
            "Stack": {"Type": "String"},
            "Ranges": {"Type": "CommaDelimitedList"},
            "Hours": {"Type": "Number"},
            "Custom": {"Type": "String"},
        },
        "Conditions": {
            "C": {"Fn::Equals": [{"Ref": "Custom"}, "yes"]},
        },
        "Resources": {
            "Pool": {
                "Type": "AWS::Cognito::UserPool",
                "Properties": {"UserPoolName": "p"},
            },
            **resources,
        },
        **extra,
    }
    return Translator(template, schema, mode="hybrid", aws_mapped=TYPES)


def main_tf(tr: Translator) -> str:
    return tr.render()["main.tf"]


def block_of(hcl_text: str, tf_type: str, name: str) -> str:
    m = re.search(
        rf'^resource "{tf_type}" "{name}" \{{\n.*?^\}}', hcl_text, re.S | re.M
    )
    assert m, f"no {tf_type}.{name} in\n{hcl_text}"
    return m.group(0)


def squash(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def adoption(tr: Translator, lid: str) -> list[tuple[str, str]]:
    plan = tr.plans[lid]
    assert mapper_registry.needs_adoption(tr, plan)
    return mapper_registry.adoption_targets(tr, plan)


# ------------------------------------------------------------------ registry
def test_every_family_type_is_mapped_and_was_awscc(schema: AwsccSchema) -> None:
    assert TYPES == {
        "AWS::Cognito::IdentityPool",
        "AWS::Cognito::IdentityPoolRoleAttachment",
        "AWS::Cognito::UserPoolClient",
        "AWS::Cognito::UserPoolDomain",
        "AWS::Cognito::UserPoolGroup",
        "AWS::Cognito::UserPoolIdentityProvider",
        "AWS::Cognito::UserPoolResourceServer",
        "AWS::CloudFront::OriginAccessControl",
        "AWS::CloudFront::ResponseHeadersPolicy",
        "AWS::WAFv2::IPSet",
        "AWS::WAFv2::WebACLAssociation",
    }
    for t in TYPES:
        assert schema.has(t), t
        assert mapper_registry.all_mappers()[t] is ident.MAPPERS[t]


# ------------------------------------------------------------- identity pool
POOL_CLIENT = {
    "Type": "AWS::Cognito::UserPoolClient",
    "Properties": {"UserPoolId": {"Ref": "Pool"}, "ClientName": "c"},
}


def test_identity_pool_and_roles(schema: AwsccSchema) -> None:
    tr = translator(
        {
            "Client": POOL_CLIENT,
            "IdP": {
                "Type": "AWS::Cognito::IdentityPool",
                "Properties": {
                    "IdentityPoolName": {"Fn::Sub": "${AWS::StackName}-IdentityPool"},
                    "AllowUnauthenticatedIdentities": False,
                    "CognitoIdentityProviders": [
                        {
                            "ClientId": {"Ref": "Client"},
                            "ProviderName": {"Fn::GetAtt": ["Pool", "ProviderName"]},
                        }
                    ],
                },
            },
            "Roles": {
                "Type": "AWS::Cognito::IdentityPoolRoleAttachment",
                "Properties": {
                    "IdentityPoolId": {"Ref": "IdP"},
                    "Roles": {"authenticated": "arn:role"},
                },
            },
        },
        schema,
    )
    out = main_tf(tr)
    pool = squash(block_of(out, "aws_cognito_identity_pool", "id_p"))
    assert 'identity_pool_name = "${var.stack_name}-IdentityPool"' in pool
    assert "allow_unauthenticated_identities = false" in pool
    assert (
        "cognito_identity_providers { client_id = aws_cognito_user_pool_client.client.id"
        " provider_name = aws_cognito_user_pool.pool.endpoint }" in pool
    )
    roles = squash(block_of(out, "aws_cognito_identity_pool_roles_attachment", "roles"))
    assert "identity_pool_id = aws_cognito_identity_pool.id_p.id" in roles
    assert 'roles = { "authenticated" = "arn:role" }' in roles
    assert tr.ref("IdP") == "aws_cognito_identity_pool.id_p.id"
    assert (
        tr.getatt("IdP", "Name") == "aws_cognito_identity_pool.id_p.identity_pool_name"
    )
    assert adoption(tr, "IdP") == [
        ("aws_cognito_identity_pool.id_p", "{identity_pool_id}")
    ]
    assert adoption(tr, "Roles") == [
        (
            "aws_cognito_identity_pool_roles_attachment.roles",
            "{identity_pool_id}",
        )
    ]


def test_identity_pool_without_a_name_gets_the_stack_prefixed_one(
    schema: AwsccSchema,
) -> None:
    tr = translator(
        {
            "IdP": {
                "Type": "AWS::Cognito::IdentityPool",
                "Properties": {"AllowUnauthenticatedIdentities": False},
            }
        },
        schema,
    )
    pool = block_of(main_tf(tr), "aws_cognito_identity_pool", "id_p")
    assert 'substr("${var.stack_name}-IdP", 0, 119)' in pool
    assert "ignore_changes = [identity_pool_name]" in pool


# ---------------------------------------------------------------- app client
def full_client(**over: Any) -> dict[str, Any]:
    props: dict[str, Any] = {
        "ClientName": {"Fn::Sub": "${AWS::StackName}-Client"},
        "UserPoolId": {"Ref": "Pool"},
        "GenerateSecret": True,
        "AllowedOAuthFlows": ["code"],
        "AllowedOAuthFlowsUserPoolClient": True,
        "AllowedOAuthScopes": ["openid"],
        "CallbackURLs": ["https://a/", "https://a/"],
        "LogoutURLs": ["https://b/"],
        "AccessTokenValidity": 1,
        "IdTokenValidity": 2,
        "RefreshTokenValidity": 30,
        "EnableTokenRevocation": True,
        "ExplicitAuthFlows": ["ALLOW_REFRESH_TOKEN_AUTH"],
        "PreventUserExistenceErrors": "ENABLED",
        "ReadAttributes": ["email"],
        "WriteAttributes": ["given_name"],
        "SupportedIdentityProviders": ["COGNITO"],
    }
    props.update(over)
    return {"Type": "AWS::Cognito::UserPoolClient", "Properties": props}


def test_user_pool_client_maps_every_property(schema: AwsccSchema) -> None:
    tr = translator({"Client": full_client()}, schema)
    c = squash(block_of(main_tf(tr), "aws_cognito_user_pool_client", "client"))
    for line in (
        'name = "${var.stack_name}-Client"',
        "user_pool_id = aws_cognito_user_pool.pool.id",
        "generate_secret = true",
        'allowed_oauth_flows = ["code"]',
        "allowed_oauth_flows_user_pool_client = true",
        'allowed_oauth_scopes = ["openid"]',
        # A set: the duplicate collapses, as Cognito collapses it, which is what
        # the awscc path's "distinct" fixup did.
        'callback_urls = ["https://a/", "https://a/"]',
        'logout_urls = ["https://b/"]',
        "access_token_validity = 1",
        "id_token_validity = 2",
        "refresh_token_validity = 30",
        "enable_token_revocation = true",
        'explicit_auth_flows = ["ALLOW_REFRESH_TOKEN_AUTH"]',
        'prevent_user_existence_errors = "ENABLED"',
        'read_attributes = ["email"]',
        'write_attributes = ["given_name"]',
        'supported_identity_providers = ["COGNITO"]',
        "ignore_changes = [generate_secret]",
    ):
        assert line in c, line
    assert "distinct(" not in c
    assert "token_validity_units" not in c


def test_user_pool_client_ref_getatt_and_import(schema: AwsccSchema) -> None:
    tr = translator({"Client": full_client()}, schema)
    main_tf(tr)
    assert tr.ref("Client") == "aws_cognito_user_pool_client.client.id"
    assert (
        tr.getatt("Client", "ClientSecret")
        == "aws_cognito_user_pool_client.client.client_secret"
    )
    assert tr.getatt("Client", "ClientId") == "aws_cognito_user_pool_client.client.id"
    assert adoption(tr, "Client") == [
        ("aws_cognito_user_pool_client.client", "{user_pool_id}/{client_id}")
    ]


def test_user_pool_client_unmapped_property_fails(schema: AwsccSchema) -> None:
    tr = translator({"Client": full_client(AuthSessionValidity=3)}, schema)
    with pytest.raises(TranslationError, match="AuthSessionValidity"):
        main_tf(tr)


def conditional_units_client() -> dict[str, Any]:
    return full_client(
        RefreshTokenValidity={"Fn::If": ["C", {"Ref": "Hours"}, 30]},
        TokenValidityUnits={
            "Fn::If": ["C", {"RefreshToken": "hours"}, {"Ref": "AWS::NoValue"}]
        },
    )


def test_conditional_units_become_an_always_present_block(schema: AwsccSchema) -> None:
    tr = translator({"Client": conditional_units_client()}, schema)
    c = squash(block_of(main_tf(tr), "aws_cognito_user_pool_client", "client"))
    assert "dynamic" not in c
    assert (
        'token_validity_units { access_token = "hours" id_token = "hours" '
        'refresh_token = "hours" }' in c
    )
    # 30 days, Cognito's unit when none is given, restated in hours.
    assert "refresh_token_validity = (local.c_c ? var.hours : 30 * 24)" in c


def test_conditional_units_with_the_branches_swapped(schema: AwsccSchema) -> None:
    client = full_client(
        RefreshTokenValidity={"Fn::If": ["C", 7, {"Ref": "Hours"}]},
        TokenValidityUnits={
            "Fn::If": ["C", {"Ref": "AWS::NoValue"}, {"RefreshToken": "minutes"}]
        },
    )
    tr = translator({"Client": client}, schema)
    c = squash(block_of(main_tf(tr), "aws_cognito_user_pool_client", "client"))
    assert "refresh_token_validity = (local.c_c ? 7 * 24 : var.hours)" in c
    assert 'refresh_token = (local.c_c ? "hours" : "minutes")' in c


def test_conditional_units_refuse_other_shapes(schema: AwsccSchema) -> None:
    client = full_client(
        TokenValidityUnits={
            "Fn::If": ["C", {"AccessToken": "minutes"}, {"Ref": "AWS::NoValue"}]
        },
    )
    with pytest.raises(TranslationError, match="RefreshToken only"):
        main_tf(translator({"Client": client}, schema))


def test_unnamed_client_gets_a_generated_name(schema: AwsccSchema) -> None:
    client = {
        "Type": "AWS::Cognito::UserPoolClient",
        "Properties": {"UserPoolId": {"Ref": "Pool"}},
    }
    c = block_of(
        main_tf(translator({"Client": client}, schema)),
        "aws_cognito_user_pool_client",
        "client",
    )
    assert 'substr("${var.stack_name}-Client", 0, 119)' in c
    assert "ignore_changes = [name, generate_secret]" in c


# -------------------------------------------------------- domain, group, idp
def test_domain_group_resource_server(schema: AwsccSchema) -> None:
    tr = translator(
        {
            "Domain": {
                "Type": "AWS::Cognito::UserPoolDomain",
                "Properties": {
                    "Domain": {"Fn::Sub": "${AWS::StackName}-x"},
                    "UserPoolId": {"Ref": "Pool"},
                },
            },
            "AdminGroup": {
                "Type": "AWS::Cognito::UserPoolGroup",
                "Properties": {
                    "GroupName": "Admin",
                    "Description": "Administrators",
                    "Precedence": 0,
                    "UserPoolId": {"Ref": "Pool"},
                },
            },
            "Rs": {
                "Type": "AWS::Cognito::UserPoolResourceServer",
                "Condition": "C",
                "Properties": {
                    "Identifier": "idp-api",
                    "Name": "IDP API",
                    "UserPoolId": {"Ref": "Pool"},
                    "Scopes": [
                        {"ScopeName": "jobs.read", "ScopeDescription": "Read"},
                        {"ScopeName": "jobs.write", "ScopeDescription": "Write"},
                    ],
                },
            },
        },
        schema,
    )
    out = main_tf(tr)
    d = squash(block_of(out, "aws_cognito_user_pool_domain", "domain"))
    assert 'domain = "${var.stack_name}-x"' in d
    assert "user_pool_id = aws_cognito_user_pool.pool.id" in d
    g = squash(block_of(out, "aws_cognito_user_group", "admin_group"))
    for line in (
        'name = "Admin"',
        'description = "Administrators"',
        "precedence = 0",
        "user_pool_id = aws_cognito_user_pool.pool.id",
    ):
        assert line in g, line
    assert "ignore_changes" not in g
    rs = squash(block_of(out, "aws_cognito_resource_server", "rs"))
    assert "count = local.c_c ? 1 : 0" in rs
    assert 'identifier = "idp-api"' in rs
    assert 'name = "IDP API"' in rs
    assert 'scope { scope_name = "jobs.read" scope_description = "Read" }' in rs
    assert 'scope { scope_name = "jobs.write" scope_description = "Write" }' in rs

    assert tr.ref("Domain") == "aws_cognito_user_pool_domain.domain.domain"
    assert tr.ref("AdminGroup") == "aws_cognito_user_group.admin_group.name"
    assert tr.ref("Rs") == "one(aws_cognito_resource_server.rs[*].identifier)"
    assert adoption(tr, "Domain") == [
        ("aws_cognito_user_pool_domain.domain", "{domain}")
    ]
    assert adoption(tr, "AdminGroup") == [
        ("aws_cognito_user_group.admin_group", "{user_pool_id}/{group_name}")
    ]
    assert adoption(tr, "Rs") == [
        ("aws_cognito_resource_server.rs", "{user_pool_id}|{identifier}")
    ]


def test_identity_provider(schema: AwsccSchema) -> None:
    tr = translator(
        {
            "Ext": {
                "Type": "AWS::Cognito::UserPoolIdentityProvider",
                "Properties": {
                    "UserPoolId": {"Ref": "Pool"},
                    "ProviderName": {"Ref": "Stack"},
                    "ProviderType": "OIDC",
                    "ProviderDetails": {
                        "Fn::If": [
                            "C",
                            {"MetadataURL": "https://m"},
                            {"client_id": "id", "oidc_issuer": "https://i"},
                        ]
                    },
                    "AttributeMapping": {
                        "email": "email",
                        "custom:idp_groups": {
                            "Fn::If": ["C", "groups", {"Ref": "AWS::NoValue"}]
                        },
                    },
                },
            }
        },
        schema,
    )
    p = squash(block_of(main_tf(tr), "aws_cognito_identity_provider", "ext"))
    assert "provider_name = var.stack" in p
    assert 'provider_type = "OIDC"' in p
    assert '"MetadataURL" = "https://m"' in p
    assert '"oidc_issuer" = "https://i"' in p
    assert '"email" = "email"' in p
    assert '"custom:idp_groups" = "groups"' in p
    assert 'provider_details["authorize_url"]' in p
    assert 'attribute_mapping["username"]' in p
    assert tr.ref("Ext") == "aws_cognito_identity_provider.ext.provider_name"
    assert adoption(tr, "Ext") == [
        ("aws_cognito_identity_provider.ext", "{user_pool_id}:{provider_name}")
    ]


# ---------------------------------------------------------------- CloudFront
def test_origin_access_control_and_response_headers_policy(schema: AwsccSchema) -> None:
    tr = translator(
        {
            "Oac": {
                "Type": "AWS::CloudFront::OriginAccessControl",
                "Properties": {
                    "OriginAccessControlConfig": {
                        "Name": {"Fn::Sub": "${AWS::StackName}-webui-oac"},
                        "Description": "d",
                        "OriginAccessControlOriginType": "s3",
                        "SigningBehavior": "always",
                        "SigningProtocol": "sigv4",
                    }
                },
            },
            "Rhp": {
                "Type": "AWS::CloudFront::ResponseHeadersPolicy",
                "Properties": {
                    "ResponseHeadersPolicyConfig": {
                        "Name": "n",
                        "Comment": "c",
                        "SecurityHeadersConfig": {
                            "ContentSecurityPolicy": {
                                "ContentSecurityPolicy": "default-src 'self'",
                                "Override": True,
                            },
                            "ContentTypeOptions": {"Override": True},
                            "FrameOptions": {
                                "FrameOption": "SAMEORIGIN",
                                "Override": True,
                            },
                            "ReferrerPolicy": {
                                "ReferrerPolicy": "same-origin",
                                "Override": True,
                            },
                            "StrictTransportSecurity": {
                                "AccessControlMaxAgeSec": 31536000,
                                "IncludeSubdomains": True,
                                "Preload": False,
                                "Override": True,
                            },
                            "XSSProtection": {"Protection": False, "Override": True},
                        },
                    }
                },
            },
        },
        schema,
    )
    out = main_tf(tr)
    o = squash(block_of(out, "aws_cloudfront_origin_access_control", "oac"))
    for line in (
        'name = "${var.stack_name}-webui-oac"',
        'description = "d"',
        'origin_access_control_origin_type = "s3"',
        'signing_behavior = "always"',
        'signing_protocol = "sigv4"',
    ):
        assert line in o, line
    r = squash(block_of(out, "aws_cloudfront_response_headers_policy", "rhp"))
    for line in (
        'name = "n"',
        'comment = "c"',
        "content_security_policy { content_security_policy = \"default-src 'self'\" "
        "override = true }",
        "content_type_options { override = true }",
        'frame_options { frame_option = "SAMEORIGIN" override = true }',
        'referrer_policy { referrer_policy = "same-origin" override = true }',
        "strict_transport_security { access_control_max_age_sec = 31536000 "
        "include_subdomains = true preload = false override = true }",
        "xss_protection { protection = false override = true }",
    ):
        assert line in r, line
    assert tr.ref("Oac") == "aws_cloudfront_origin_access_control.oac.id"
    assert tr.getatt("Rhp", "Id") == "aws_cloudfront_response_headers_policy.rhp.id"
    assert adoption(tr, "Oac") == [("aws_cloudfront_origin_access_control.oac", "{id}")]
    assert adoption(tr, "Rhp") == [
        ("aws_cloudfront_response_headers_policy.rhp", "{id}")
    ]


def test_response_headers_policy_unmapped_sub_property_fails(
    schema: AwsccSchema,
) -> None:
    tr = translator(
        {
            "Rhp": {
                "Type": "AWS::CloudFront::ResponseHeadersPolicy",
                "Properties": {
                    "ResponseHeadersPolicyConfig": {
                        "Name": "n",
                        "CorsConfig": {"OriginOverride": True},
                    }
                },
            }
        },
        schema,
    )
    with pytest.raises(TranslationError, match="CorsConfig"):
        main_tf(tr)


# --------------------------------------------------------------------- WAFv2
def waf_resources() -> dict[str, Any]:
    return {
        "Set": {
            "Type": "AWS::WAFv2::IPSet",
            "Condition": "C",
            "Properties": {
                "Name": {"Fn::Sub": "${Stack}-api-allow-ipv4"},
                "Scope": "REGIONAL",
                "IPAddressVersion": "IPV4",
                "Addresses": {"Ref": "Ranges"},
            },
        },
        "Assoc": {
            "Type": "AWS::WAFv2::WebACLAssociation",
            "Properties": {
                "ResourceArn": {
                    "Fn::Sub": "arn:${AWS::Partition}:apigateway:${AWS::Region}::/x"
                },
                "WebACLArn": {"Fn::GetAtt": ["Set", "Arn"]},
            },
        },
    }


def test_waf_ip_set_and_association(schema: AwsccSchema) -> None:
    tr = translator(waf_resources(), schema)
    out = main_tf(tr)
    s = squash(block_of(out, "aws_wafv2_ip_set", "set"))
    for line in (
        "count = local.c_c ? 1 : 0",
        'name = "${var.stack}-api-allow-ipv4"',
        'scope = "REGIONAL"',
        'ip_address_version = "IPV4"',
        "addresses = var.ranges",
    ):
        assert line in s, line
    a = squash(block_of(out, "aws_wafv2_web_acl_association", "assoc"))
    assert (
        'resource_arn = "arn:${local.pseudo.partition}:apigateway:'
        '${local.pseudo.region}::/x"' in a
    )
    assert "web_acl_arn = one(aws_wafv2_ip_set.set[*].arn)" in a
    assert adoption(tr, "Set") == [
        ("aws_wafv2_ip_set.set", "{ip_set_id}/{name}/{scope}")
    ]
    assert adoption(tr, "Assoc") == [
        ("aws_wafv2_web_acl_association.assoc", "{web_acl_arn},{resource_arn}")
    ]


def test_waf_ref_expressions_are_cloudformations(schema: AwsccSchema) -> None:
    tr = translator(waf_resources(), schema)
    main_tf(tr)
    assert ident.WAF_IP_SET.ref_expr(tr, tr.plans["Set"]) == (
        'one([for r in aws_wafv2_ip_set.set : "${r.name}|${r.id}|${r.scope}"])'
    )
    assert ident.WAF_WEB_ACL_ASSOCIATION.ref_expr(tr, tr.plans["Assoc"]) == (
        '"${aws_wafv2_web_acl_association.assoc.resource_arn}|'
        '${aws_wafv2_web_acl_association.assoc.web_acl_arn}"'
    )


def test_waf_ref_uses_the_joined_identifier(schema: AwsccSchema) -> None:
    tr = translator(waf_resources(), schema)
    main_tf(tr)
    # The fixture's IP set is conditional, so the joined Ref is read through its
    # one instance.
    assert tr.ref("Set") == (
        'one([for r in aws_wafv2_ip_set.set : "${r.name}|${r.id}|${r.scope}"])'
    )


def test_waf_ip_set_unnamed_gets_stack_prefixed_name(schema: AwsccSchema) -> None:
    res = waf_resources()
    del res["Set"]["Properties"]["Name"]
    s = block_of(main_tf(translator(res, schema)), "aws_wafv2_ip_set", "set")
    assert 'substr("${var.stack_name}-Set", 0, 119)' in s
    assert "ignore_changes = [name]" in s


def test_every_mapper_declares_an_import_id(schema: AwsccSchema) -> None:
    for cfn_type, mapper in ident.MAPPERS.items():
        assert mapper.import_id, cfn_type
        assert mapper_registry.PLACEHOLDER.search(mapper.import_id), cfn_type
