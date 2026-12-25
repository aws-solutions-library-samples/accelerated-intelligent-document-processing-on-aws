# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Reads each resource of the stack back through its own service.

The emulator has reported ``CREATE_COMPLETE`` for resources it did not create, so a
completed stack alone proves nothing.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from .stack import stacks


@dataclass(frozen=True)
class Resource:
    stack: str
    logical_id: str
    kind: str
    #: What the stack calls it, which for some types is a name nothing else knows.
    id: str
    #: The properties it was created with, their references resolved.
    properties: dict[str, Any]

    def __str__(self) -> str:
        return f"{self.logical_id} ({self.kind}) in {self.stack}"


def _resolved(value: Any, ids: dict[str, str]) -> Any:
    """``value`` with each reference to a resource of the same stack replaced by its id."""
    if isinstance(value, list):
        return [_resolved(item, ids) for item in value]
    if isinstance(value, dict):
        if len(value) == 1 and value.get("Ref") in ids:
            return ids[value["Ref"]]
        return {key: _resolved(item, ids) for key, item in value.items()}
    return value


def _listed(session: Any, stack: str) -> list[dict[str, Any]]:
    pages = session.client("cloudformation").get_paginator("list_stack_resources")
    return [
        item
        for page in pages.paginate(StackName=stack)
        for item in page["StackResourceSummaries"]
    ]


def physical_ids(session: Any, stack: str) -> dict[str, str]:
    """What each resource of ``stack`` is really called, by its name in the template."""
    return {
        item["LogicalResourceId"]: item.get("PhysicalResourceId", "")
        for item in _listed(session, stack)
    }


def declared(session: Any) -> list[Resource]:
    """Every resource of the root stack and its nested stacks.

    Properties come from the stack's events, which hold them resolved. The emulator keeps
    256 KB of them for each stack, so the first resources of a large stack get theirs from
    the template.
    """
    cloudformation = session.client("cloudformation")
    found = []
    for stack in stacks(session):
        properties: dict[str, dict[str, Any]] = {}
        events = cloudformation.get_paginator("describe_stack_events")
        for page in events.paginate(StackName=stack):
            for event in page["StackEvents"]:
                if text := event.get("ResourceProperties"):
                    properties.setdefault(event["LogicalResourceId"], json.loads(text))
        body = cloudformation.get_template(StackName=stack)["TemplateBody"]
        template = body if isinstance(body, dict) else json.loads(body)
        items = _listed(session, stack)
        ids = physical_ids(session, stack)
        for item in items:
            name = item["LogicalResourceId"]
            source = template["Resources"][name].get("Properties", {})
            found.append(
                Resource(
                    stack=stack,
                    logical_id=name,
                    kind=item["ResourceType"],
                    id=ids[name],
                    properties=properties.get(name) or _resolved(source, ids),
                )
            )
    return found


Reader = Callable[[Callable[[str], Any], Resource], Any]


def _in(items: list[Any], wanted: Any) -> None:
    if wanted not in items:
        raise LookupError(f"{wanted!r} is not one of {items}")


def _inline_policy(client: Callable[[str], Any], r: Resource) -> None:
    for role in r.properties["Roles"]:
        client("iam").get_role_policy(
            RoleName=role, PolicyName=r.properties["PolicyName"]
        )


def _permission(client: Callable[[str], Any], r: Resource) -> None:
    name = r.properties["FunctionName"]
    policy = client("lambda").get_policy(FunctionName=name)["Policy"]
    if r.properties["Principal"] not in policy:
        raise LookupError(f"{r.properties['Principal']} is not in {policy}")


def _queue_policy(client: Callable[[str], Any], r: Resource) -> None:
    for url in r.properties["Queues"]:
        reply = client("sqs").get_queue_attributes(
            QueueUrl=url, AttributeNames=["Policy"]
        )
        json.loads(reply["Attributes"]["Policy"])


def _log_group(client: Callable[[str], Any], r: Resource) -> None:
    reply = client("logs").describe_log_groups(logGroupNamePrefix=r.id)
    _in([group["logGroupName"] for group in reply["logGroups"]], r.id)


def _alarm(client: Callable[[str], Any], r: Resource) -> None:
    reply = client("cloudwatch").describe_alarms(AlarmNames=[r.id])
    _in([alarm["AlarmName"] for alarm in reply["MetricAlarms"]], r.id)


def _group_member(client: Callable[[str], Any], r: Resource) -> None:
    groups = client("cognito-idp").admin_list_groups_for_user(
        UserPoolId=r.properties["UserPoolId"], Username=r.properties["Username"]
    )
    _in([group["GroupName"] for group in groups["Groups"]], r.properties["GroupName"])


def _rest(operation: str, **ids: str) -> Reader:
    """An API Gateway read: the API's id, and the resource's own under ``ids``."""

    def read(client: Callable[[str], Any], r: Resource) -> None:
        arguments = {"restApiId": r.properties["RestApiId"]}
        for name, source in ids.items():
            arguments[name] = r.id if source == "id" else r.properties[source]
        getattr(client("apigateway"), operation)(**arguments)

    return read


#: How each type is read. A type that is missing here fails the install scenario, so a
#: resource of a new type is not passed over.
READERS: dict[str, Reader] = {
    "AWS::ApiGateway::Account": lambda c, r: c("apigateway").get_account()[
        "cloudwatchRoleArn"
    ],
    "AWS::ApiGateway::Authorizer": _rest("get_authorizer", authorizerId="id"),
    "AWS::ApiGateway::Deployment": _rest("get_deployment", deploymentId="id"),
    "AWS::ApiGateway::GatewayResponse": _rest(
        "get_gateway_response", responseType="ResponseType"
    ),
    "AWS::ApiGateway::Method": _rest(
        "get_method", resourceId="ResourceId", httpMethod="HttpMethod"
    ),
    "AWS::ApiGateway::Resource": _rest("get_resource", resourceId="id"),
    "AWS::ApiGateway::RestApi": lambda c, r: c("apigateway").get_rest_api(
        restApiId=r.id
    ),
    "AWS::ApiGateway::Stage": _rest("get_stage", stageName="StageName"),
    "AWS::CloudFormation::Stack": lambda c, r: c("cloudformation").describe_stacks(
        StackName=r.id
    ),
    "AWS::CloudFront::Distribution": lambda c, r: c("cloudfront").get_distribution(
        Id=r.id
    ),
    "AWS::CloudFront::OriginAccessControl": lambda c, r: c(
        "cloudfront"
    ).get_origin_access_control(Id=r.id),
    "AWS::CloudFront::ResponseHeadersPolicy": lambda c, r: c(
        "cloudfront"
    ).get_response_headers_policy(Id=r.id),
    "AWS::CloudWatch::Alarm": _alarm,
    "AWS::CloudWatch::Dashboard": lambda c, r: json.loads(
        c("cloudwatch").get_dashboard(DashboardName=r.id)["DashboardBody"]
    ),
    "AWS::Cognito::IdentityPool": lambda c, r: c(
        "cognito-identity"
    ).describe_identity_pool(IdentityPoolId=r.id),
    "AWS::Cognito::IdentityPoolRoleAttachment": lambda c, r: c(
        "cognito-identity"
    ).get_identity_pool_roles(IdentityPoolId=r.properties["IdentityPoolId"])["Roles"],
    "AWS::Cognito::UserPool": lambda c, r: c("cognito-idp").describe_user_pool(
        UserPoolId=r.id
    ),
    "AWS::Cognito::UserPoolClient": lambda c, r: c(
        "cognito-idp"
    ).describe_user_pool_client(UserPoolId=r.properties["UserPoolId"], ClientId=r.id),
    "AWS::Cognito::UserPoolDomain": lambda c, r: c(
        "cognito-idp"
    ).describe_user_pool_domain(Domain=r.id)["DomainDescription"]["UserPoolId"],
    "AWS::Cognito::UserPoolGroup": lambda c, r: c("cognito-idp").get_group(
        UserPoolId=r.properties["UserPoolId"], GroupName=r.id
    ),
    "AWS::Cognito::UserPoolUser": lambda c, r: c("cognito-idp").admin_get_user(
        UserPoolId=r.properties["UserPoolId"], Username=r.id
    ),
    "AWS::Cognito::UserPoolUserToGroupAttachment": _group_member,
    "AWS::DynamoDB::Table": lambda c, r: c("dynamodb").describe_table(TableName=r.id),
    "AWS::Events::Rule": lambda c, r: c("events").describe_rule(Name=r.id),
    "AWS::Glue::Crawler": lambda c, r: c("glue").get_crawler(Name=r.id),
    "AWS::Glue::Database": lambda c, r: c("glue").get_database(Name=r.id),
    "AWS::Glue::Table": lambda c, r: c("glue").get_table(
        DatabaseName=r.properties["DatabaseName"], Name=r.id
    ),
    "AWS::IAM::ManagedPolicy": lambda c, r: c("iam").get_policy(PolicyArn=r.id),
    "AWS::IAM::Policy": _inline_policy,
    "AWS::IAM::Role": lambda c, r: c("iam").get_role(RoleName=r.id),
    "AWS::KMS::Alias": lambda c, r: c("kms").describe_key(KeyId=r.id),
    "AWS::KMS::Key": lambda c, r: c("kms").describe_key(KeyId=r.id),
    "AWS::Lambda::EventInvokeConfig": lambda c, r: c(
        "lambda"
    ).get_function_event_invoke_config(FunctionName=r.properties["FunctionName"]),
    "AWS::Lambda::EventSourceMapping": lambda c, r: c(
        "lambda"
    ).get_event_source_mapping(UUID=r.id),
    "AWS::Lambda::Function": lambda c, r: c("lambda").get_function(FunctionName=r.id),
    "AWS::Lambda::Permission": _permission,
    "AWS::Logs::LogGroup": _log_group,
    "AWS::S3::Bucket": lambda c, r: c("s3").head_bucket(Bucket=r.id),
    "AWS::S3::BucketPolicy": lambda c, r: c("s3").get_bucket_policy(
        Bucket=r.properties["Bucket"]
    ),
    "AWS::SNS::Subscription": lambda c, r: c("sns").get_subscription_attributes(
        SubscriptionArn=r.id
    ),
    "AWS::SNS::Topic": lambda c, r: c("sns").get_topic_attributes(TopicArn=r.id),
    "AWS::SQS::Queue": lambda c, r: c("sqs").get_queue_attributes(
        QueueUrl=r.id, AttributeNames=["QueueArn"]
    ),
    "AWS::SQS::QueuePolicy": _queue_policy,
    "AWS::SSM::Parameter": lambda c, r: c("ssm").get_parameter(Name=r.id),
    "AWS::SecretsManager::Secret": lambda c, r: c("secretsmanager").describe_secret(
        SecretId=r.id
    ),
    "AWS::StepFunctions::StateMachine": lambda c, r: c(
        "stepfunctions"
    ).describe_state_machine(stateMachineArn=r.id),
}

#: Types no service can be asked about, and why.
NOT_READ = {
    "AWS::CloudFormation::CustomResource": "its handler answered for it",
    "AWS::CloudFormation::WaitConditionHandle": "it is an address, not a resource",
    "AWS::Glue::SecurityConfiguration": "the emulator records it without creating it",
    "AWS::Lambda::Url": "the emulator records it without creating it",
}


def missing(session: Any) -> list[str]:
    """What the stack says it has and its service does not, one line each."""
    clients: dict[str, Any] = {}

    def client(service: str) -> Any:
        return clients.setdefault(service, session.client(service))

    def read(resource: Resource) -> str | None:
        if resource.kind in NOT_READ or resource.kind.startswith("Custom::"):
            return None
        reader = READERS.get(resource.kind)
        if reader is None:
            return f"{resource}: harness/resources.py has no way to read this type"
        try:
            reader(client, resource)
        except Exception as error:  # noqa: BLE001 - the finding
            return f"{resource}: {type(error).__name__}: {error}"
        return None

    resources = declared(session)
    for service in ("lambda", "logs", "iam"):
        client(service)
    with ThreadPoolExecutor(8) as pool:
        return [line for line in pool.map(read, resources) if line]
