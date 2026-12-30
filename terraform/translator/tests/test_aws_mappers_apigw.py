"""Offline tests for the API Gateway hand mappings (``idp_tf.aws_mappers_apigw``)."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from idp_tf import mapper_registry
from idp_tf.awscc_schema import AwsccSchema
from idp_tf.translate import TranslationError, Translator

API = "AWS::ApiGateway::"
NO_VALUE = {"Ref": "AWS::NoValue"}


@pytest.fixture(scope="module")
def vendored() -> AwsccSchema:
    from idp_tf.cli import VENDORED_SCHEMA

    return AwsccSchema(VENDORED_SCHEMA)


def _block(text: str, header: str) -> str:
    start = text.index(header)
    return text[start : text.index("\n}\n", start) + 2]


def _rest_api(**props: Any) -> dict:
    base = {"Name": "api"}
    base.update(props)
    return {"Type": API + "RestApi", "Properties": base}


def _template(resources: dict, conditions: dict | None = None) -> dict:
    t: dict[str, Any] = {"Resources": {"Api": _rest_api(), **resources}}
    t["Conditions"] = conditions or {"C": {"Fn::Equals": ["a", "a"]}}
    return t


def _translate(template: dict, schema: AwsccSchema) -> tuple[Translator, str]:
    tr = Translator(template, schema)
    return tr, tr.render()["main.tf"]


def _adoptions(tr: Translator, lid: str) -> list[tuple[str, str]]:
    plan = tr.plans[lid]
    assert mapper_registry.needs_adoption(tr, plan)
    return mapper_registry.adoption_targets(tr, plan)


def _lines(block: str) -> set[str]:
    return {ln.strip() for ln in block.splitlines()}


# ------------------------------------------------------------------ REST API
def _private_api() -> dict:
    return _rest_api(
        Name={"Fn::Sub": "${AWS::StackName}-api"},
        Description="d",
        BinaryMediaTypes=["*/*"],
        EndpointConfiguration={
            "Fn::If": [
                "C",
                {"Types": ["PRIVATE"], "VpcEndpointIds": ["vpce-1"]},
                {"Types": ["REGIONAL"]},
            ]
        },
        Policy={
            "Fn::If": [
                "C",
                {
                    "Version": "2012-10-17",
                    "Statement": [
                        {
                            "Effect": "Allow",
                            "Principal": "*",
                            "Action": "execute-api:Invoke",
                            "Resource": "execute-api:/*",
                        }
                    ],
                },
                NO_VALUE,
            ]
        },
    )


def test_rest_api_renders_every_property_the_templates_set(vendored):
    t = _template(
        {
            "Res": {
                "Type": API + "Resource",
                "Properties": {
                    "RestApiId": {"Ref": "Api"},
                    "ParentId": {"Fn::GetAtt": ["Api", "RootResourceId"]},
                    "PathPart": "op",
                },
            }
        }
    )
    t["Resources"]["Api"] = _private_api()
    tr, main = _translate(t, vendored)
    api = _block(main, 'resource "aws_api_gateway_rest_api" "api"')
    assert 'name = "${var.stack_name}-api"' in _lines(api)
    assert 'description = "d"' in _lines(api)
    assert 'binary_media_types = ["*/*"]' in _lines(api)
    assert api.count('dynamic "endpoint_configuration"') == 2
    assert 'types = ["PRIVATE"]' in _lines(api)
    assert 'vpc_endpoint_ids = ["vpce-1"]' in _lines(api)
    # The NoValue branch is null, not jsonencode(null) ("null").
    assert "policy = (local.c_c ? jsonencode({" in api
    assert "}) : null)" in api
    res = _block(main, 'resource "aws_api_gateway_resource" "res"')
    # Ref is the API id, GetAtt RootResourceId the provider's root_resource_id.
    assert "rest_api_id = aws_api_gateway_rest_api.api.id" in _lines(res)
    assert "parent_id = aws_api_gateway_rest_api.api.root_resource_id" in _lines(res)
    assert _adoptions(tr, "Api") == [("aws_api_gateway_rest_api.api", "{rest_api_id}")]


def test_the_policy_names_its_api_by_a_full_arn(vendored):
    """API Gateway stores ``execute-api:/...`` expanded to the API's ARN, so a
    policy rendered with the shorthand never converges: every plan after the apply
    updates it again. The rendered policy names the ARN with a wildcard API id,
    which API Gateway stores as given."""
    t = _template({})
    t["Resources"]["Api"] = _private_api()
    t["Resources"]["Api"]["Properties"]["Policy"]["Fn::If"][1]["Statement"][0][
        "Resource"
    ] = "execute-api:/*/POST/op/*"
    _, main = _translate(t, vendored)
    api = _block(main, 'resource "aws_api_gateway_rest_api" "api"')
    assert "execute-api:/" not in api
    assert (
        '"Resource" = "arn:${local.pseudo.partition}:execute-api:'
        '${local.pseudo.region}:${local.pseudo.account_id}:*/*/POST/op/*"'
    ) in api


def test_the_shorthand_is_expanded_only_where_it_leads_a_string():
    from idp_tf.aws_mappers_apigw import expand_execute_api_shorthand

    doc = {
        "Statement": [
            {"Resource": ["execute-api:/*", "arn:aws:s3:::b/execute-api:/x"]},
            {"Condition": {"Fn::If": ["C", "execute-api:/a", {"Ref": "X"}]}},
        ]
    }
    out = expand_execute_api_shorthand(doc)
    assert out["Statement"][0]["Resource"] == [
        {
            "Fn::Sub": "arn:${AWS::Partition}:execute-api:${AWS::Region}:"
            "${AWS::AccountId}:*/*"
        },
        "arn:aws:s3:::b/execute-api:/x",
    ]
    assert out["Statement"][1]["Condition"]["Fn::If"][2] == {"Ref": "X"}
    # A Sub template keeps its variables, in either form.
    assert expand_execute_api_shorthand(
        {"Fn::Sub": "execute-api:/${Stage}/POST/a"}
    ) == {
        "Fn::Sub": "arn:${AWS::Partition}:execute-api:${AWS::Region}:"
        "${AWS::AccountId}:*/${Stage}/POST/a"
    }
    assert expand_execute_api_shorthand(
        {"Fn::Sub": ["execute-api:/${S}/x", {"S": "v"}]}
    ) == {
        "Fn::Sub": [
            "arn:${AWS::Partition}:execute-api:${AWS::Region}:${AWS::AccountId}:*/${S}/x",
            {"S": "v"},
        ]
    }
    assert expand_execute_api_shorthand({"Fn::Sub": "arn:${X}"}) == {
        "Fn::Sub": "arn:${X}"
    }


def test_a_body_defined_api_is_named_after_its_title(vendored):
    """SAM's AWS::Serverless::Api sets Body and no Name."""
    t = _template({})
    t["Resources"]["Api"] = {
        "Type": API + "RestApi",
        "Properties": {
            "Body": {
                "swagger": "2.0",
                "info": {"title": {"Ref": "AWS::StackName"}, "version": "1.0"},
            },
            "Parameters": {"endpointConfigurationTypes": "PRIVATE"},
        },
    }
    _, main = _translate(t, vendored)
    api = _block(main, 'resource "aws_api_gateway_rest_api" "api"')
    assert "name = var.stack_name" in _lines(api)
    assert "body = jsonencode({" in api
    assert '"endpointConfigurationTypes" = "PRIVATE"' in _lines(api)


def test_a_rest_api_with_neither_name_nor_title_fails(vendored):
    t = _template({})
    t["Resources"]["Api"] = {"Type": API + "RestApi", "Properties": {}}
    with pytest.raises(TranslationError, match="needs Name"):
        _translate(t, vendored)


def test_an_unlisted_rest_api_property_fails(vendored):
    t = _template({})
    t["Resources"]["Api"] = _rest_api(MinimumCompressionSize=10)
    with pytest.raises(TranslationError, match="MinimumCompressionSize"):
        _translate(t, vendored)


# ---------------------------------------------- resource, authorizer, response
def _authorizer() -> dict:
    return {
        "Type": API + "Authorizer",
        "Properties": {
            "Name": "CognitoUserPoolsAuthorizer",
            "RestApiId": {"Ref": "Api"},
            "Type": "COGNITO_USER_POOLS",
            "IdentitySource": "method.request.header.Authorization",
            "ProviderARNs": [
                {"Fn::Sub": "arn:${AWS::Partition}:cognito-idp:${AWS::Region}:x"}
            ],
        },
    }


def _gateway_response() -> dict:
    return {
        "Type": API + "GatewayResponse",
        "Properties": {
            "RestApiId": {"Ref": "Api"},
            "ResponseType": "DEFAULT_4XX",
            "ResponseParameters": {"gatewayresponse.header.X-Frame-Options": "'DENY'"},
            "ResponseTemplates": {
                "application/json": '{"message": "$context.error.responseType"}'
            },
        },
    }


def test_authorizer_and_gateway_response(vendored):
    tr, main = _translate(
        _template({"Auth": _authorizer(), "Gw": _gateway_response()}), vendored
    )
    auth = _block(main, 'resource "aws_api_gateway_authorizer" "auth"')
    assert {
        'name = "CognitoUserPoolsAuthorizer"',
        "rest_api_id = aws_api_gateway_rest_api.api.id",
        'type = "COGNITO_USER_POOLS"',
        'identity_source = "method.request.header.Authorization"',
    } <= _lines(auth)
    assert "provider_arns" in auth and "local.pseudo.partition" in auth
    gw = _block(main, 'resource "aws_api_gateway_gateway_response" "gw"')
    assert 'response_type = "DEFAULT_4XX"' in _lines(gw)
    assert '"gatewayresponse.header.X-Frame-Options" = "\'DENY\'"' in _lines(gw)
    # JSON text is sent minified, as the awscc path deployed it.
    assert (
        '"application/json" = "{\\"message\\":\\"$context.error.responseType\\"}"'
        in _lines(gw)
    )
    assert _adoptions(tr, "Auth") == [
        ("aws_api_gateway_authorizer.auth", "{rest_api_id}/{authorizer_id}")
    ]
    assert _adoptions(tr, "Gw") == [
        ("aws_api_gateway_gateway_response.gw", "{rest_api_id}/{response_type}")
    ]


@pytest.mark.parametrize(
    "lid,prop",
    [("Auth", "IdentitySource"), ("Auth", "ProviderARNs"), ("Gw", "ResponseTemplates")],
)
def test_a_dropped_property_would_be_noticed(vendored, lid, prop):
    """Each property the templates set reaches the HCL (the test above reads it);
    this pins that removing it from the template removes it from the output."""
    t = _template({"Auth": _authorizer(), "Gw": _gateway_response()})
    _, full = _translate(copy.deepcopy(t), vendored)
    del t["Resources"][lid]["Properties"][prop]
    _, less = _translate(t, vendored)
    assert full != less


def test_resource_ref_is_the_resource_id(vendored):
    t = _template(
        {
            "Op": {
                "Type": API + "Resource",
                "Properties": {
                    "RestApiId": {"Ref": "Api"},
                    "ParentId": {"Fn::GetAtt": "Api.RootResourceId"},
                    "PathPart": "op",
                },
            },
            "Field": {
                "Type": API + "Resource",
                "Properties": {
                    "RestApiId": {"Ref": "Api"},
                    "ParentId": {"Ref": "Op"},
                    "PathPart": "{field}",
                },
            },
        }
    )
    tr, main = _translate(t, vendored)
    field = _block(main, 'resource "aws_api_gateway_resource" "field"')
    assert "parent_id = aws_api_gateway_resource.op.id" in _lines(field)
    assert 'path_part = "{field}"' in _lines(field)
    assert _adoptions(tr, "Field") == [
        ("aws_api_gateway_resource.field", "{rest_api_id}/{resource_id}")
    ]


# --------------------------------------------------------------------- account
def test_a_retained_role_keeps_its_policies(vendored):
    """CloudFormation keeps a retained role's managed and inline policies as part
    of the role; here each is its own resource, so each is retained with it. A
    delete that kept only ApiGatewayCloudWatchRole destroyed its
    AmazonAPIGatewayPushToCloudWatchLogs attachment, leaving the Region's API
    Gateway account setting naming a role that cannot write logs."""
    t = _template(
        {
            "Role": {
                "Type": "AWS::IAM::Role",
                "DeletionPolicy": "Retain",
                "Properties": {
                    "AssumeRolePolicyDocument": {"Version": "2012-10-17"},
                    "ManagedPolicyArns": [
                        {
                            "Fn::Sub": "arn:${AWS::Partition}:iam::aws:policy/"
                            "service-role/AmazonAPIGatewayPushToCloudWatchLogs"
                        }
                    ],
                    "Policies": [
                        {
                            "PolicyName": "inline",
                            "PolicyDocument": {"Version": "2012-10-17"},
                        }
                    ],
                },
            },
            "Unretained": {
                "Type": "AWS::IAM::Role",
                "Properties": {
                    "AssumeRolePolicyDocument": {"Version": "2012-10-17"},
                    "ManagedPolicyArns": [
                        "arn:aws:iam::aws:policy/X"
                    ],  # arn-partition-ok: test fixture
                },
            },
        }
    )
    tr, _ = _translate(t, vendored)
    retained = tr.retained_addresses()
    assert "aws_iam_role.role" in retained
    assert "aws_iam_role_policy_attachment.role" in retained
    assert any(a.startswith("aws_iam_role_policy.") for a in retained), retained
    assert not any("unretained" in a for a in retained), retained


def test_account_is_retained_and_adopted_by_account_id(vendored):
    t = _template(
        {
            "Role": {
                "Type": "AWS::IAM::Role",
                "Properties": {
                    "AssumeRolePolicyDocument": {"Version": "2012-10-17"},
                },
            },
            "Account": {
                "Type": API + "Account",
                "Condition": "C",
                "DeletionPolicy": "Retain",
                "UpdateReplacePolicy": "Retain",
                "Properties": {"CloudWatchRoleArn": {"Fn::GetAtt": ["Role", "Arn"]}},
            },
            "Logs": {
                "Type": "AWS::Logs::LogGroup",
                "Properties": {
                    "Tags": [
                        {
                            "Key": "ApiGatewayAccountSetting",
                            "Value": {"Fn::If": ["C", {"Ref": "Account"}, "unmanaged"]},
                        }
                    ]
                },
            },
        }
    )
    tr, main = _translate(t, vendored)
    acct = _block(main, 'resource "aws_api_gateway_account" "account"')
    assert "count = local.c_c ? 1 : 0" in _lines(acct)
    assert "cloudwatch_role_arn = aws_iam_role.role.arn" in _lines(acct)
    logs = _block(main, 'resource "aws_cloudwatch_log_group" "logs"')
    assert "one(aws_api_gateway_account.account[*].id)" in logs
    assert "aws_api_gateway_account.account" in tr.retained_addresses()
    assert _adoptions(tr, "Account") == [
        ("aws_api_gateway_account.account", "{account_id}")
    ]


# ---------------------------------------------------------------------- method
def _options_method(condition: str | None = None) -> dict:
    res: dict[str, Any] = {
        "Type": API + "Method",
        "Properties": {
            "RestApiId": {"Ref": "Api"},
            "ResourceId": {"Fn::GetAtt": ["Api", "RootResourceId"]},
            "HttpMethod": "OPTIONS",
            "AuthorizationType": "NONE",
            "RequestParameters": {"method.request.path.field": True},
            "Integration": {
                "Type": "MOCK",
                "ContentHandling": "CONVERT_TO_TEXT",
                "PassthroughBehavior": "WHEN_NO_MATCH",
                "RequestTemplates": {"application/json": '{"statusCode": 200}'},
                "IntegrationResponses": [
                    {
                        "StatusCode": "200",
                        "ContentHandling": "CONVERT_TO_TEXT",
                        "ResponseParameters": {
                            "method.response.header.X-Frame-Options": "'DENY'"
                        },
                        "ResponseTemplates": {"application/json": ""},
                    },
                    {
                        "StatusCode": "404",
                        "SelectionPattern": "4\\d{2}",
                        "ResponseTemplates": {"text/plain": "Not Found"},
                    },
                ],
            },
            "MethodResponses": [
                {
                    "StatusCode": "200",
                    "ResponseParameters": {
                        "method.response.header.X-Frame-Options": True
                    },
                },
                {"StatusCode": "404"},
            ],
        },
    }
    if condition:
        res["Condition"] = condition
    return res


def _deployment(depends_on: list[str], **props: Any) -> dict:
    return {
        "Type": API + "Deployment",
        "DependsOn": depends_on,
        "Properties": {"RestApiId": {"Ref": "Api"}, **props},
    }


def test_a_method_becomes_method_integration_and_responses(vendored):
    tr, main = _translate(
        _template({"Opt": _options_method(), "Dep": _deployment(["Opt"])}), vendored
    )
    method = _block(main, 'resource "aws_api_gateway_method" "opt"')
    assert {
        'http_method = "OPTIONS"',
        'authorization = "NONE"',
        "resource_id = aws_api_gateway_rest_api.api.root_resource_id",
        '"method.request.path.field" = true',
    } <= _lines(method)
    integ = _block(main, 'resource "aws_api_gateway_integration" "opt"')
    assert {
        "http_method = aws_api_gateway_method.opt.http_method",
        'type = "MOCK"',
        'content_handling = "CONVERT_TO_TEXT"',
        'passthrough_behavior = "WHEN_NO_MATCH"',
        # Minified, as the awscc path deployed it, so an adopted one is unchanged.
        '"application/json" = "{\\"statusCode\\":200}"',
    } <= _lines(integ)
    mr = _block(main, 'resource "aws_api_gateway_method_response" "opt_200"')
    assert {
        'status_code = "200"',
        '"method.response.header.X-Frame-Options" = true',
    } <= _lines(mr)
    assert 'resource "aws_api_gateway_method_response" "opt_404"' in main
    ir = _block(main, 'resource "aws_api_gateway_integration_response" "opt_200"')
    assert {
        "http_method = aws_api_gateway_integration.opt.http_method",
        'status_code = "200"',
        'content_handling = "CONVERT_TO_TEXT"',
        '"method.response.header.X-Frame-Options" = "\'DENY\'"',
        # Kept, unlike awscc's drop_empty_templates: the provider reads it as "".
        '"application/json" = ""',
    } <= _lines(ir)
    # An integration response waits for its integration and method response.
    assert "aws_api_gateway_integration.opt" in ir.split("depends_on")[1]
    assert "aws_api_gateway_method_response.opt_200" in ir.split("depends_on")[1]
    ir404 = _block(main, 'resource "aws_api_gateway_integration_response" "opt_404"')
    assert 'selection_pattern = "4\\\\d{2}"' in _lines(ir404)
    assert '"text/plain" = "Not Found"' in _lines(ir404)
    # The deployment waits for every part of the method.
    dep = _block(main, 'resource "aws_api_gateway_deployment" "dep"')
    for address in (
        "aws_api_gateway_method.opt",
        "aws_api_gateway_integration.opt",
        "aws_api_gateway_method_response.opt_200",
        "aws_api_gateway_method_response.opt_404",
        "aws_api_gateway_integration_response.opt_200",
        "aws_api_gateway_integration_response.opt_404",
    ):
        assert f"{address}," in _lines(dep), address
    base = "{rest_api_id}/{resource_id}/{http_method}"
    assert _adoptions(tr, "Opt") == [
        ("aws_api_gateway_method.opt", base),
        ("aws_api_gateway_integration.opt", base),
        ("aws_api_gateway_method_response.opt_200", base + "/200"),
        ("aws_api_gateway_method_response.opt_404", base + "/404"),
        ("aws_api_gateway_integration_response.opt_200", base + "/200"),
        ("aws_api_gateway_integration_response.opt_404", base + "/404"),
    ]


def test_a_conditional_method_counts_every_part_alike(vendored):
    """Adoption carries the old instance's index key to every new address, so
    every part must be counted exactly when the method is."""
    _, main = _translate(_template({"Opt": _options_method("C")}), vendored)
    for header in (
        'resource "aws_api_gateway_method" "opt"',
        'resource "aws_api_gateway_integration" "opt"',
        'resource "aws_api_gateway_method_response" "opt_200"',
        'resource "aws_api_gateway_integration_response" "opt_404"',
    ):
        body = _block(main, header)
        assert "count" in body and "local.c_c" in body, header
    integ = _block(main, 'resource "aws_api_gateway_integration" "opt"')
    assert (
        "http_method = aws_api_gateway_method.opt[count.index].http_method"
        in _lines(integ)
    )


@pytest.mark.parametrize(
    "path",
    [
        ("Integration", "Type"),
        ("Integration", "RequestTemplates"),
        ("Integration", "ContentHandling"),
        ("RequestParameters",),
        ("MethodResponses",),
    ],
)
def test_a_dropped_method_property_would_be_noticed(vendored, path):
    t = _template({"Opt": _options_method()})
    _, full = _translate(copy.deepcopy(t), vendored)
    node = t["Resources"]["Opt"]["Properties"]
    for key in path[:-1]:
        node = node[key]
    del node[path[-1]]
    if path == ("Integration", "Type"):
        node["Type"] = "AWS"
    _, less = _translate(t, vendored)
    assert full != less


def test_an_unlisted_integration_property_fails(vendored):
    t = _template({"Opt": _options_method()})
    t["Resources"]["Opt"]["Properties"]["Integration"]["CacheNamespace"] = "x"
    with pytest.raises(TranslationError, match="CacheNamespace"):
        _translate(t, vendored)


def test_a_repeated_status_code_fails(vendored):
    t = _template({"Opt": _options_method()})
    t["Resources"]["Opt"]["Properties"]["MethodResponses"].append({"StatusCode": "200"})
    with pytest.raises(TranslationError, match="repeated"):
        _translate(t, vendored)


# ------------------------------------------------------------------ deployment
def test_a_deployment_is_adopted_and_its_ref_is_the_deployment_id(vendored):
    t = _template(
        {
            "Opt": _options_method(),
            "Dep": _deployment(["Opt"], Description={"Fn::Sub": "d ${AWS::StackName}"}),
            "Stage": {
                "Type": API + "Stage",
                "Properties": {
                    "RestApiId": {"Ref": "Api"},
                    "DeploymentId": {"Ref": "Dep"},
                    "StageName": "api",
                },
            },
        }
    )
    tr, main = _translate(t, vendored)
    dep = _block(main, 'resource "aws_api_gateway_deployment" "dep"')
    assert 'description = "d ${var.stack_name}"' in _lines(dep)
    stage = _block(main, 'resource "aws_api_gateway_stage" "stage"')
    assert "deployment_id = aws_api_gateway_deployment.dep.id" in _lines(stage)
    assert _adoptions(tr, "Dep") == [
        ("aws_api_gateway_deployment.dep", "{rest_api_id}/{deployment_id}")
    ]


def test_a_deployment_stage_name_becomes_a_stage_labelled_by_the_api(vendored):
    """SAM's deployment sets StageName: Stage; the stage it makes follows the API,
    so a new deployment hash moves the same stage instead of adding one."""
    t = _template(
        {"ApiDeploymentAbc123": _deployment([], StageName="Stage")},
        conditions={"C": {"Fn::Equals": ["a", "a"]}},
    )
    t["Resources"]["ApiDeploymentAbc123"]["Condition"] = "C"
    tr, main = _translate(t, vendored)
    stage = _block(
        main, 'resource "aws_api_gateway_stage" "api_deployment_stage_stage"'
    )
    assert {
        "count = (local.c_c) ? 1 : 0",
        'stage_name = "Stage"',
        "deployment_id = aws_api_gateway_deployment.api_deployment_abc123[count.index].id",
    } <= _lines(stage)
    assert "stage_name" not in _block(
        main, 'resource "aws_api_gateway_deployment" "api_deployment_abc123"'
    )
    assert _adoptions(tr, "ApiDeploymentAbc123") == [
        (
            "aws_api_gateway_deployment.api_deployment_abc123",
            "{rest_api_id}/{deployment_id}",
        ),
        ("aws_api_gateway_stage.api_deployment_stage_stage", "{rest_api_id}/Stage"),
    ]


def test_two_deployments_naming_one_stage_fail(vendored):
    t = _template(
        {
            "D1": _deployment([], StageName="Stage"),
            "D2": _deployment([], StageName="Stage"),
        }
    )
    with pytest.raises(TranslationError, match="also names stage"):
        _translate(t, vendored)


def test_an_unlisted_deployment_property_fails(vendored):
    t = _template({"D": _deployment([], StageDescription={"TracingEnabled": True})})
    with pytest.raises(TranslationError, match="StageDescription"):
        _translate(t, vendored)


# ----------------------------------------------------------------------- stage
def _stage(**props: Any) -> dict:
    return {
        "Type": API + "Stage",
        "Properties": {
            "RestApiId": {"Ref": "Api"},
            "DeploymentId": {"Ref": "Dep"},
            "StageName": "v1",
            **props,
        },
    }


def _stage_template(**props: Any) -> dict:
    return _template(
        {
            "Dep": _deployment([]),
            "Logs": {"Type": "AWS::Logs::LogGroup", "Properties": {}},
            "Exec": {"Type": "AWS::Logs::LogGroup", "Properties": {}},
            "Stage": _stage(**props),
            "Waf": {
                "Type": "AWS::SSM::Parameter",
                "Properties": {"Type": "String", "Value": {"Ref": "Stage"}},
            },
        }
    )


def test_stage_properties_and_bare_access_log_destination(vendored):
    """#2006: the stage stores the destination without CloudFormation's ':*'."""
    t = _stage_template(
        TracingEnabled={"Fn::If": ["C", True, False]},
        AccessLogSetting={
            "Fn::If": [
                "C",
                {"DestinationArn": {"Fn::GetAtt": ["Logs", "Arn"]}, "Format": "{}"},
                NO_VALUE,
            ]
        },
        Tags=[{"Key": "ExecutionLogGroup", "Value": {"Ref": "Exec"}}],
    )
    t["Resources"]["Waf"]["Type"] = "AWS::SSM::Parameter"
    tr, main = _translate(t, vendored)
    stage = _block(main, 'resource "aws_api_gateway_stage" "stage"')
    assert {
        'stage_name = "v1"',
        "xray_tracing_enabled = (local.c_c ? true : false)",
        'dynamic "access_log_settings" {',
        "destination_arn = aws_cloudwatch_log_group.logs.arn",
        'format = "{}"',
        '"ExecutionLogGroup" = aws_cloudwatch_log_group.exec.name',
    } <= _lines(stage)
    param = _block(main, 'resource "aws_ssm_parameter" "waf"')
    # Ref of a stage is its name.
    assert "value = aws_api_gateway_stage.stage.stage_name" in _lines(param)
    assert _adoptions(tr, "Stage") == [
        ("aws_api_gateway_stage.stage", "{rest_api_id}/{stage_name}")
    ]


def test_stage_method_settings_become_their_own_resources(vendored):
    t = _stage_template(
        MethodSettings=[
            {
                "ResourcePath": "/*",
                "HttpMethod": "*",
                "ThrottlingBurstLimit": 50,
                "ThrottlingRateLimit": 25,
                "LoggingLevel": {"Fn::If": ["C", "ERROR", "OFF"]},
                "DataTraceEnabled": False,
                "MetricsEnabled": True,
            },
            {
                "ResourcePath": "/~1op~1{field}",
                "HttpMethod": "POST",
                "LoggingLevel": "INFO",
            },
        ]
    )
    _, main = _translate(t, vendored)
    allm = _block(main, 'resource "aws_api_gateway_method_settings" "stage_all"')
    assert {
        "rest_api_id = aws_api_gateway_stage.stage.rest_api_id",
        "stage_name = aws_api_gateway_stage.stage.stage_name",
        'method_path = "*/*"',
        "throttling_burst_limit = 50",
        "throttling_rate_limit = 25",
        'logging_level = (local.c_c ? "ERROR" : "OFF")',
        "data_trace_enabled = false",
        "metrics_enabled = true",
    } <= _lines(allm)
    post = _block(
        main, 'resource "aws_api_gateway_method_settings" "stage_op_field_post"'
    )
    assert 'method_path = "op/{field}/POST"' in _lines(post)
    # A resource referencing the stage waits for its settings too.
    param = _block(main, 'resource "aws_ssm_parameter" "waf"')
    assert "aws_api_gateway_method_settings.stage_all," in _lines(param)


def test_conditional_method_settings_are_counted_and_not_imported(vendored):
    t = _stage_template(
        MethodSettings={
            "Fn::If": [
                "C",
                [{"ResourcePath": "/*", "HttpMethod": "*", "LoggingLevel": "ERROR"}],
                NO_VALUE,
            ]
        }
    )
    tr, main = _translate(t, vendored)
    ms = _block(main, 'resource "aws_api_gateway_method_settings" "stage_all"')
    assert "count = (local.c_c) ? 1 : 0" in _lines(ms)
    addresses = [a for a, _ in _adoptions(tr, "Stage")]
    assert addresses == ["aws_api_gateway_stage.stage"]


def test_an_intrinsic_method_path_fails(vendored):
    t = _stage_template(
        MethodSettings=[{"ResourcePath": {"Ref": "AWS::StackName"}, "HttpMethod": "*"}]
    )
    with pytest.raises(TranslationError, match="ResourcePath"):
        _translate(t, vendored)


def test_an_unlisted_stage_property_fails(vendored):
    t = _stage_template(CacheClusterEnabled=True)
    with pytest.raises(TranslationError, match="CacheClusterEnabled"):
        _translate(t, vendored)


# ------------------------------------------------------------ HTTP API stage
@pytest.mark.parametrize(
    "getatt", [{"Fn::GetAtt": ["Logs", "Arn"]}, {"Fn::GetAtt": "Logs.Arn"}]
)
def test_an_http_api_stage_carries_its_access_log_settings(vendored, getatt):
    """An HTTP API stage's ``AccessLogSettings`` becomes the provider's
    ``access_log_settings`` block, naming the log group's bare ARN as a REST
    stage's destination does; a destination that is not a log group's ARN is
    left as written."""
    firehose = "arn:aws:firehose:us-east-1:111122223333:deliverystream/x"
    t = {
        "Resources": {
            "Logs": {"Type": "AWS::Logs::LogGroup", "Properties": {}},
            "Stage": {
                "Type": "AWS::ApiGatewayV2::Stage",
                "Properties": {
                    "ApiId": "abc123",
                    "StageName": "$default",
                    "AccessLogSettings": {
                        "DestinationArn": getatt,
                        "Format": '{"requestId":"$context.requestId"}',
                    },
                },
            },
            "Other": {
                "Type": "AWS::ApiGatewayV2::Stage",
                "Properties": {
                    "ApiId": "abc123",
                    "StageName": "other",
                    "AccessLogSettings": {"DestinationArn": firehose, "Format": "{}"},
                },
            },
        }
    }
    _, main = _translate(t, vendored)
    stage = _lines(_block(main, 'resource "aws_apigatewayv2_stage" "stage"'))
    assert {
        "access_log_settings {",
        "destination_arn = aws_cloudwatch_log_group.logs.arn",
        'format = "{\\"requestId\\":\\"$context.requestId\\"}"',
    } <= stage, stage
    other = _block(main, 'resource "aws_apigatewayv2_stage" "other"')
    assert f'destination_arn = "{firehose}"' in other, other


# -------------------------------------------------------------------- registry
def test_every_apigateway_type_is_mapped_and_declares_adoption(vendored):
    from idp_tf import aws_mappers_apigw

    # The HTTP API (v2) types never went through awscc (they are not in the
    # vendored schema), so no deployment holds one to adopt.
    v2 = {t for t in aws_mappers_apigw.MAPPERS if t.startswith("AWS::ApiGatewayV2::")}
    assert v2 == {"AWS::ApiGatewayV2::Api", "AWS::ApiGatewayV2::Stage"}
    schema = vendored
    assert not any(schema.has(t) for t in v2)
    assert set(aws_mappers_apigw.MAPPERS) - v2 == {
        API + t
        for t in (
            "Account",
            "Authorizer",
            "Deployment",
            "GatewayResponse",
            "Method",
            "Resource",
            "RestApi",
            "Stage",
        )
    }
    for cfn_type, mapper in aws_mappers_apigw.MAPPERS.items():
        if cfn_type in v2:
            continue
        assert callable(getattr(mapper, "adoptions", None)) or getattr(
            mapper, "import_id", None
        )
