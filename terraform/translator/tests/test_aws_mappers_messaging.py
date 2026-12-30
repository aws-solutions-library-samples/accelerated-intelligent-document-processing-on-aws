"""Offline tests for the messaging family's hashicorp/aws mappings
(``idp_tf.aws_mappers_messaging``): queues, topics, subscriptions, parameters,
secrets, schedules, alarms, the KMS key and alias, managed policies and
instance profiles."""

from __future__ import annotations

import re
from typing import Any

import pytest
from idp_tf import hcl, mapper_registry
from idp_tf.aws_mappers import default_name
from idp_tf.aws_mappers_messaging import (
    MAPPERS,
    SECRETS_MANAGER_PUNCTUATION,
    SEED_STAGE,
    random_password_lines,
)
from idp_tf.awscc_schema import AwsccSchema
from idp_tf.translate import TranslationError, Translator

SUB_KEY = {"Fn::Sub": "${AWS::StackName}-x"}


@pytest.fixture(scope="module")
def vendored() -> AwsccSchema:
    from idp_tf.cli import VENDORED_SCHEMA

    return AwsccSchema(VENDORED_SCHEMA)


def translate(resources: dict[str, Any], schema: AwsccSchema, **extra) -> Translator:
    template = {"Resources": resources, **extra}
    return Translator(template, schema, mode="aws")


def main_tf(resources: dict[str, Any], schema: AwsccSchema, **extra) -> str:
    return translate(resources, schema, **extra).render()["main.tf"]


def block(text: str, header: str) -> str:
    start = text.index(header)
    return text[start : text.index("\n}\n", start) + 2]


def norm(text: str) -> str:
    """HCL with alignment padding removed, so `a = b` matches however aligned."""
    return re.sub(r"[ \t]+", " ", text)


def adoption(tr: Translator, lid: str) -> list[tuple[str, str]]:
    plan = tr.plans[lid]
    assert mapper_registry.needs_adoption(tr, plan)
    return mapper_registry.adoption_targets(tr, plan)


def ref(tr: Translator, lid: str) -> str:
    return tr.ref(lid)


# ------------------------------------------------------------------ registry
def test_every_type_is_registered_and_declares_an_import_id(vendored):
    """Each type was awscc in earlier releases, so each must say how an upgrade
    adopts it; the registry refuses a mapper that does not."""
    minimal = {
        "AWS::SQS::Queue": {},
        "AWS::SNS::Topic": {},
        "AWS::SNS::Subscription": {
            "TopicArn": "arn:t",
            "Protocol": "email",
            "Endpoint": "a@example.com",
        },
        "AWS::SSM::Parameter": {"Type": "String", "Value": "v"},
        "AWS::SecretsManager::Secret": {"Name": "s"},
        "AWS::Scheduler::Schedule": {
            "ScheduleExpression": "rate(1 day)",
            "FlexibleTimeWindow": {"Mode": "OFF"},
            "Target": {"Arn": "arn:x", "RoleArn": "arn:r"},
        },
        "AWS::CloudWatch::Alarm": {
            "ComparisonOperator": "GreaterThanThreshold",
            "EvaluationPeriods": 1,
        },
        "AWS::KMS::Key": {},
        "AWS::KMS::Alias": {"AliasName": "alias/a", "TargetKeyId": "k"},
        "AWS::IAM::ManagedPolicy": {"PolicyDocument": {"Statement": []}},
        "AWS::IAM::InstanceProfile": {"Roles": ["r"]},
    }
    assert set(minimal) == set(MAPPERS)
    resources = {
        f"R{i}": {"Type": t, "Properties": p}
        for i, (t, p) in enumerate(minimal.items())
    }
    tr = translate(resources, vendored)
    tr.render()
    for lid in resources:
        targets = adoption(tr, lid)
        assert targets, lid
        for address, template in targets:
            assert mapper_registry.PLACEHOLDER.search(template), (lid, template)
            assert address.startswith(tr.plans[lid].tf_type + "."), address


# ---------------------------------------------------------------------- SQS
QUEUE_SURVEY = {
    "KmsMasterKeyId": {"Ref": "Key"},
    "MessageRetentionPeriod": 1209600,
    "QueueName": {"Fn::Sub": "${AWS::StackName}-q"},
    "RedrivePolicy": {
        "deadLetterTargetArn": {"Fn::GetAtt": ["Dlq", "Arn"]},
        "maxReceiveCount": 3,
    },
    "VisibilityTimeout": 900,
}


def test_queue_maps_every_property_the_templates_set(vendored):
    out = norm(
        main_tf(
            {
                "Key": {"Type": "AWS::KMS::Key", "Properties": {}},
                "Dlq": {"Type": "AWS::SQS::Queue", "Properties": {}},
                "Q": {"Type": "AWS::SQS::Queue", "Properties": QUEUE_SURVEY},
            },
            vendored,
        )
    )
    q = block(out, 'resource "aws_sqs_queue" "q"')
    assert "kms_master_key_id = aws_kms_key.key.key_id" in q
    assert "message_retention_seconds = 1209600" in q
    assert 'name = "${var.stack_name}-q"' in q
    assert "visibility_timeout_seconds = 900" in q
    assert '"deadLetterTargetArn" = aws_sqs_queue.dlq.arn' in q
    assert '"maxReceiveCount" = 3' in q
    # Named in the template: the name is managed, not ignored.
    assert "ignore_changes = [max_message_size]" in q


def test_queue_ref_is_the_url_and_getatts_match_cloudformation(vendored):
    tr = translate({"Q": {"Type": "AWS::SQS::Queue", "Properties": {}}}, vendored)
    assert ref(tr, "Q") == "aws_sqs_queue.q.id"
    assert tr.getatt("Q", "Arn") == "aws_sqs_queue.q.arn"
    assert tr.getatt("Q", "QueueName") == "aws_sqs_queue.q.name"
    assert tr.getatt("Q", "QueueUrl") == "aws_sqs_queue.q.url"
    with pytest.raises(TranslationError, match="unmapped GetAtt"):
        tr.getatt("Q", "Nope")


def test_unnamed_queue_gets_the_stack_prefixed_name_and_keeps_it(vendored):
    tr = translate({"MyDLQ": {"Type": "AWS::SQS::Queue", "Properties": {}}}, vendored)
    q = norm(block(tr.render()["main.tf"], 'resource "aws_sqs_queue" "my_dlq"'))
    assert f"name = {default_name('MyDLQ', 80)}" in q
    assert "ignore_changes = [name, max_message_size]" in q
    assert adoption(tr, "MyDLQ") == [("aws_sqs_queue.my_dlq", "{queue_url}")]


def test_an_unset_message_size_is_created_at_the_service_default(vendored):
    """The provider sends 256 KiB for an unset max_message_size, where SQS gives a
    CloudFormation queue its own default of 1 MiB (measured): parity reported 18
    queues 256 KiB smaller under Terraform. The module writes SQS's default, and
    keeps ignoring later changes so an adopted queue keeps its size, as a
    CloudFormation queue does."""
    from idp_tf.aws_mappers_messaging import SQS_SERVICE_DEFAULT_MAX_MESSAGE_SIZE

    assert SQS_SERVICE_DEFAULT_MAX_MESSAGE_SIZE == 1048576
    tr = translate({"MyDLQ": {"Type": "AWS::SQS::Queue", "Properties": {}}}, vendored)
    q = norm(block(tr.render()["main.tf"], 'resource "aws_sqs_queue" "my_dlq"'))
    assert "max_message_size = 1048576" in q
    assert "ignore_changes = [name, max_message_size]" in q


def test_queue_with_a_message_size_manages_it(vendored):
    out = norm(
        main_tf(
            {
                "Q": {
                    "Type": "AWS::SQS::Queue",
                    "Properties": {"QueueName": "q", "MaximumMessageSize": 1024},
                }
            },
            vendored,
        )
    )
    assert "max_message_size = 1024" in out
    assert "ignore_changes" not in out


def test_fifo_queue_fails_instead_of_being_dropped(vendored):
    with pytest.raises(TranslationError, match="FifoQueue"):
        main_tf(
            {"Q": {"Type": "AWS::SQS::Queue", "Properties": {"FifoQueue": True}}},
            vendored,
        )


# ---------------------------------------------------------------------- SNS
def test_topic_and_subscription(vendored):
    tr = translate(
        {
            "Key": {"Type": "AWS::KMS::Key", "Properties": {}},
            "Fn": {"Type": "AWS::SQS::Queue", "Properties": {}},
            "AlertsTopic": {
                "Type": "AWS::SNS::Topic",
                "Properties": {
                    "DisplayName": "Alerts",
                    "KmsMasterKeyId": {"Ref": "Key"},
                },
            },
            "Sub": {
                "Type": "AWS::SNS::Subscription",
                "Condition": "C",
                "Properties": {
                    "TopicArn": {"Ref": "AlertsTopic"},
                    "Protocol": "sqs",
                    "Endpoint": {"Fn::GetAtt": ["Fn", "Arn"]},
                    "RawMessageDelivery": True,
                    "FilterPolicy": {"k": ["v"]},
                },
            },
        },
        vendored,
        Conditions={"C": {"Fn::Equals": ["a", "a"]}},
    )
    out = norm(tr.render()["main.tf"])
    topic = block(out, 'resource "aws_sns_topic" "alerts_topic"')
    assert 'display_name = "Alerts"' in topic
    assert "kms_master_key_id = aws_kms_key.key.key_id" in topic
    assert f"name = {default_name('AlertsTopic', 256)}" in topic
    assert "ignore_changes = [name]" in topic
    sub = block(out, 'resource "aws_sns_topic_subscription" "sub"')
    assert "count = local.c_c ? 1 : 0" in sub
    assert "topic_arn = aws_sns_topic.alerts_topic.arn" in sub
    assert 'protocol = "sqs"' in sub
    assert "endpoint = aws_sqs_queue.fn.arn" in sub
    assert "raw_message_delivery = true" in sub
    assert "filter_policy = jsonencode(" in sub
    assert ref(tr, "AlertsTopic") == "aws_sns_topic.alerts_topic.arn"
    assert tr.getatt("AlertsTopic", "TopicName") == "aws_sns_topic.alerts_topic.name"
    assert tr.getatt("AlertsTopic", "TopicArn") == "aws_sns_topic.alerts_topic.arn"
    assert ref(tr, "Sub") == "one(aws_sns_topic_subscription.sub[*].arn)"
    assert adoption(tr, "AlertsTopic") == [
        ("aws_sns_topic.alerts_topic", "{topic_arn}")
    ]
    assert adoption(tr, "Sub") == [("aws_sns_topic_subscription.sub", "{arn}")]


# ---------------------------------------------------------------------- SSM
def test_parameter_maps_every_property_the_templates_set(vendored):
    tr = translate(
        {
            "P": {
                "Type": "AWS::SSM::Parameter",
                "Properties": {
                    "Name": {"Fn::Sub": "/${AWS::StackName}/p"},
                    "Type": "String",
                    "Tier": "Advanced",
                    "Description": "d",
                    "Value": {"Fn::Sub": "${AWS::Region}"},
                },
            }
        },
        vendored,
    )
    p = norm(block(tr.render()["main.tf"], 'resource "aws_ssm_parameter" "p"'))
    for line in (
        'name = "/${var.stack_name}/p"',
        'type = "String"',
        'tier = "Advanced"',
        'description = "d"',
        'value = "${local.pseudo.region}"',
    ):
        assert line in p
    assert ref(tr, "P") == "aws_ssm_parameter.p.name"
    # The provider marks `value` sensitive; GetAtt Value is plain text.
    assert tr.getatt("P", "Value") == "nonsensitive(aws_ssm_parameter.p.value)"
    assert adoption(tr, "P") == [("aws_ssm_parameter.p", "{name}")]


def test_settings_parameter_keeps_its_lifecycle_override(vendored):
    out = norm(
        main_tf(
            {
                "SettingsParameter": {
                    "Type": "AWS::SSM::Parameter",
                    "Properties": {"Name": "s", "Type": "String", "Value": "{}"},
                }
            },
            vendored,
        )
    )
    p = block(out, 'resource "aws_ssm_parameter" "settings_parameter"')
    assert "ignore_changes = [value]" in p
    assert "UpdateSettingsFunction" in p


def test_parameter_value_passes_through_in_a_stable_key(vendored):
    """PASS_THROUGH_ATTRS: inside a STABLE_CUSTOM_OUTPUTS key, GetAtt Value is
    the parameter's own Value, not the (plan-unknown) attribute."""
    tr = translate(
        {
            "P": {
                "Type": "AWS::SSM::Parameter",
                "Properties": {
                    "Name": "n",
                    "Type": "String",
                    "Value": {"Ref": "AWS::Region"},
                },
            }
        },
        vendored,
    )
    tr._stable = True
    try:
        assert tr.getatt("P", "Value") == "local.pseudo.region"
    finally:
        tr._stable = False
    assert tr.getatt("P", "Value") == "nonsensitive(aws_ssm_parameter.p.value)"


# ---------------------------------------------------------- Secrets Manager
def _secrets() -> dict[str, Any]:
    return {
        "Key": {"Type": "AWS::KMS::Key", "Properties": {}},
        "Q": {"Type": "AWS::SQS::Queue", "Properties": {}},
        "Derived": {
            "Type": "AWS::SecretsManager::Secret",
            "Condition": "C",
            "Properties": {
                "Name": {"Fn::Sub": "${AWS::StackName}/derived"},
                "Description": "d",
                "KmsKeyId": {"Ref": "Key"},
                "SecretString": {"Fn::Sub": '{"url": "${Q}"}'},
            },
        },
        "Generated": {
            "Type": "AWS::SecretsManager::Secret",
            "Properties": {
                "Name": "g",
                "GenerateSecretString": {
                    "PasswordLength": 64,
                    "ExcludePunctuation": True,
                },
            },
        },
        "ExternalMCPAgentsSecret": {
            "Type": "AWS::SecretsManager::Secret",
            "Properties": {"Name": "e", "SecretString": "[]"},
        },
        "User": {
            "Type": "AWS::SQS::Queue",
            "Properties": {"QueueName": {"Fn::Sub": "${Derived}"}},
        },
    }


def test_derived_secret_value_is_a_managed_version(vendored):
    tr = translate(_secrets(), vendored, Conditions={"C": {"Fn::Equals": ["a", "a"]}})
    out = norm(tr.render()["main.tf"])
    secret = block(out, 'resource "aws_secretsmanager_secret" "derived"')
    assert 'name = "${var.stack_name}/derived"' in secret
    assert 'description = "d"' in secret
    assert "kms_key_id = aws_kms_key.key.key_id" in secret
    assert "secret_string" not in secret
    version = block(out, 'resource "aws_secretsmanager_secret_version" "derived"')
    assert "count = local.c_c ? 1 : 0" in version
    assert "secret_id = aws_secretsmanager_secret.derived[0].id" in version
    assert 'secret_string = "{\\"url\\": \\"${aws_sqs_queue.q.id}\\"}"' in version
    assert "version_stages" not in version
    assert "ignore_changes" not in version
    # Ref is the ARN; a dependant waits for the value as well as the secret.
    assert ref(tr, "Derived") == "one(aws_secretsmanager_secret.derived[*].arn)"
    assert tr.getatt("Derived", "Id") == "one(aws_secretsmanager_secret.derived[*].arn)"
    user = block(out, 'resource "aws_sqs_queue" "user"')
    assert "aws_secretsmanager_secret_version.derived" in user
    # Only the secret is imported: the version has no recorded version id.
    assert adoption(tr, "Derived") == [("aws_secretsmanager_secret.derived", "{id}")]


def test_generated_secret_is_generated_once_and_never_regenerated(vendored):
    out = norm(
        main_tf(_secrets(), vendored, Conditions={"C": {"Fn::Equals": ["a", "a"]}})
    )
    assert "aws_secretsmanager_random_password" not in out
    gen = block(out, 'resource "random_password" "generated_value"')
    assert "length = 64" in gen
    assert "special = false" in gen
    assert "override_special" not in gen
    for kind in ("lower", "upper", "numeric"):
        assert f"{kind} = true" in gen
        assert f"min_{kind} = 1" in gen
    assert "min_special" not in gen
    assert "keepers = { secret = aws_secretsmanager_secret.generated.arn }" in gen
    version = block(out, 'resource "aws_secretsmanager_secret_version" "generated"')
    assert "secret_string = random_password.generated_value.result" in version
    assert f'version_stages = ["{SEED_STAGE}"]' in version
    assert "ignore_changes = [secret_string, version_stages]" in version


def test_generated_secret_defaults_are_secrets_managers():
    """No properties: 32 characters of every type, at least one of each, drawn
    from the punctuation Secrets Manager's generator uses."""
    lines = random_password_lines({}, "S")
    assert lines[:5] == [
        "length = 32",
        "lower = true",
        "upper = true",
        "numeric = true",
        "special = true",
    ]
    special = next(line for line in lines if line.startswith("override_special"))
    assert special == "override_special = " + hcl.string(SECRETS_MANAGER_PUNCTUATION)
    assert [line for line in lines if line.startswith("min_")] == [
        "min_lower = 1",
        "min_upper = 1",
        "min_numeric = 1",
        "min_special = 1",
    ]


def test_generated_secret_exclusions_and_space():
    lines = random_password_lines(
        {
            "PasswordLength": 20,
            "ExcludeCharacters": "\"'\\",
            "ExcludeUppercase": True,
            "IncludeSpace": True,
            "RequireEachIncludedType": False,
        },
        "S",
    )
    assert "upper = false" in lines
    special = SECRETS_MANAGER_PUNCTUATION.translate(str.maketrans("", "", "\"'\\"))
    assert f"override_special = {hcl.string(special + ' ')}" in lines
    assert not [line for line in lines if line.startswith("min_")]


@pytest.mark.parametrize(
    "given, match",
    [
        ({"ExcludeCharacters": "a1"}, "letters or digits"),
        ({"PasswordLength": {"Ref": "L"}}, "must be literal"),
        ({"PasswordLength": 0}, "positive integer"),
        ({"ExcludeNumbers": "yes"}, "boolean"),
        ({"GenerateStringKey": "k"}, "GenerateStringKey"),
        (
            {
                "ExcludeLowercase": True,
                "ExcludeUppercase": True,
                "ExcludeNumbers": True,
                "ExcludePunctuation": True,
            },
            "every character type",
        ),
    ],
)
def test_generated_secret_shapes_it_cannot_reproduce_fail(given, match):
    with pytest.raises(TranslationError, match=match):
        random_password_lines(given, "S")


def test_secret_owned_after_creation_is_seeded_not_overwritten(vendored):
    out = norm(
        main_tf(_secrets(), vendored, Conditions={"C": {"Fn::Equals": ["a", "a"]}})
    )
    version = block(
        out, 'resource "aws_secretsmanager_secret_version" "external_mcp_agents_secret"'
    )
    assert 'secret_string = "[]"' in version
    assert f'version_stages = ["{SEED_STAGE}"]' in version
    assert "ignore_changes = [secret_string, version_stages]" in version


def test_secret_without_a_value_writes_no_version(vendored):
    tr = translate(
        {"S": {"Type": "AWS::SecretsManager::Secret", "Properties": {"Name": "s"}}},
        vendored,
    )
    out = tr.render()["main.tf"]
    assert "aws_secretsmanager_secret_version" not in out
    assert tr.plans["S"].extra_deps == []


@pytest.mark.parametrize(
    "props, match",
    [
        ({"SecretString": "a", "GenerateSecretString": {}}, "together"),
        (
            {"GenerateSecretString": {"SecretStringTemplate": "{}"}},
            "SecretStringTemplate",
        ),
        ({"ReplicaRegions": []}, "ReplicaRegions"),
        (
            {"SecretString": {"Fn::If": ["C", "a", {"Ref": "AWS::NoValue"}]}},
            "NoValue",
        ),
    ],
)
def test_secret_shapes_it_cannot_keep_fail(vendored, props, match):
    with pytest.raises(TranslationError, match=match):
        main_tf(
            {"S": {"Type": "AWS::SecretsManager::Secret", "Properties": props}},
            vendored,
            Conditions={"C": {"Fn::Equals": ["a", "a"]}},
        )


# ---------------------------------------------------------------- Scheduler
SCHEDULE_SURVEY = {
    "Description": "d",
    "FlexibleTimeWindow": {"Mode": "OFF"},
    "ScheduleExpression": {"Ref": "Expr"},
    "ScheduleExpressionTimezone": "UTC",
    "State": "ENABLED",
    "Target": {
        "Arn": {"Fn::Sub": "arn:${AWS::Partition}:scheduler:::aws-sdk:x"},
        "Input": {"Fn::Sub": '{"a": "${AWS::Region}"}'},
        "RoleArn": {"Fn::GetAtt": ["Role", "Arn"]},
    },
}


def test_schedule_maps_every_property_and_pins_the_default_retry_policy(vendored):
    tr = translate(
        {
            "Role": {
                "Type": "AWS::IAM::Role",
                "Properties": {"AssumeRolePolicyDocument": {}},
            },
            "Sched": {
                "Type": "AWS::Scheduler::Schedule",
                "Properties": SCHEDULE_SURVEY,
            },
        },
        vendored,
        Parameters={"Expr": {"Type": "String"}},
    )
    s = norm(block(tr.render()["main.tf"], 'resource "aws_scheduler_schedule" "sched"'))
    for line in (
        f"name = {default_name('Sched', 64)}",
        'description = "d"',
        'mode = "OFF"',
        "schedule_expression = var.expr",
        'schedule_expression_timezone = "UTC"',
        'state = "ENABLED"',
        'arn = "arn:${local.pseudo.partition}:scheduler:::aws-sdk:x"',
        'input = "{\\"a\\": \\"${local.pseudo.region}\\"}"',
        "role_arn = aws_iam_role.role.arn",
        "maximum_event_age_in_seconds = 86400",
        "maximum_retry_attempts = 185",
        "ignore_changes = [name]",
    ):
        assert line in s, line
    assert ref(tr, "Sched") == "aws_scheduler_schedule.sched.name"
    assert tr.getatt("Sched", "Arn") == "aws_scheduler_schedule.sched.arn"
    assert adoption(tr, "Sched") == [("aws_scheduler_schedule.sched", "default/{name}")]
    # The plan's own properties are untouched by the injected retry policy.
    assert "RetryPolicy" not in tr.plans["Sched"].props["Target"]


def test_schedule_keeps_an_explicit_retry_policy_and_group(vendored):
    props = dict(
        SCHEDULE_SURVEY,
        ScheduleExpression="rate(1 day)",
        GroupName="g",
        Target={
            "Arn": "arn:x",
            "RoleArn": "arn:r",
            "RetryPolicy": {"MaximumRetryAttempts": 3},
        },
    )
    tr = translate(
        {"S": {"Type": "AWS::Scheduler::Schedule", "Properties": props}}, vendored
    )
    s = norm(tr.render()["main.tf"])
    assert "maximum_retry_attempts = 3" in s
    assert "86400" not in s
    assert adoption(tr, "S") == [("aws_scheduler_schedule.s", "g/{name}")]


# --------------------------------------------------------------- CloudWatch
ALARM_SURVEY = {
    "AlarmActions": [{"Ref": "Topic"}],
    "OKActions": [{"Ref": "Topic"}],
    "AlarmDescription": {"Fn::Sub": "${AWS::StackName} d"},
    "ComparisonOperator": "GreaterThanThreshold",
    "DatapointsToAlarm": 2,
    "Dimensions": [
        {"Name": "QueueName", "Value": {"Fn::GetAtt": ["Q", "QueueName"]}},
        {
            "Fn::If": [
                "C",
                {"Name": "Extra", "Value": {"Ref": "Q"}},
                {"Ref": "AWS::NoValue"},
            ]
        },
    ],
    "EvaluationPeriods": {"Ref": "Periods"},
    "MetricName": "M",
    "Namespace": {"Ref": "AWS::StackName"},
    "Period": 300,
    "Statistic": "Sum",
    "Threshold": {"Ref": "Threshold"},
    "TreatMissingData": "notBreaching",
}


def test_alarm_maps_every_property_the_templates_set(vendored):
    tr = translate(
        {
            "Topic": {"Type": "AWS::SNS::Topic", "Properties": {}},
            "Q": {"Type": "AWS::SQS::Queue", "Properties": {}},
            "DlqAlarm": {"Type": "AWS::CloudWatch::Alarm", "Properties": ALARM_SURVEY},
        },
        vendored,
        Parameters={"Periods": {"Type": "Number"}, "Threshold": {"Type": "Number"}},
        Conditions={"C": {"Fn::Equals": ["a", "a"]}},
    )
    a = norm(
        block(
            tr.render()["main.tf"], 'resource "aws_cloudwatch_metric_alarm" "dlq_alarm"'
        )
    )
    for line in (
        f"alarm_name = {default_name('DlqAlarm', 255)}",
        "alarm_actions = [aws_sns_topic.topic.arn]",
        "ok_actions = [aws_sns_topic.topic.arn]",
        'alarm_description = "${var.stack_name} d"',
        'comparison_operator = "GreaterThanThreshold"',
        "datapoints_to_alarm = 2",
        '"QueueName" = aws_sqs_queue.q.name',
        "evaluation_periods = var.periods",
        'metric_name = "M"',
        "namespace = var.stack_name",
        "period = 300",
        'statistic = "Sum"',
        "threshold = var.threshold",
        'treat_missing_data = "notBreaching"',
        "ignore_changes = [alarm_name]",
    ):
        assert line in a, line
    # A conditional dimension is a map entry dropped when the condition is false.
    assert "local.c_c" in a and "Extra" in a
    assert ref(tr, "DlqAlarm") == "aws_cloudwatch_metric_alarm.dlq_alarm.alarm_name"
    assert tr.getatt("DlqAlarm", "Arn") == "aws_cloudwatch_metric_alarm.dlq_alarm.arn"
    assert adoption(tr, "DlqAlarm") == [
        ("aws_cloudwatch_metric_alarm.dlq_alarm", "{alarm_name}")
    ]


def test_metric_math_alarm_becomes_metric_query_blocks(vendored):
    props = {
        "AlarmName": {"Fn::Sub": "${AWS::StackName}-math"},
        "ComparisonOperator": "GreaterThanThreshold",
        "EvaluationPeriods": 1,
        "Threshold": 0,
        "Metrics": [
            {
                "Id": "m1",
                "ReturnData": False,
                "MetricStat": {
                    "Metric": {
                        "MetricName": "Errors",
                        "Namespace": {"Ref": "AWS::StackName"},
                        "Dimensions": [{"Name": "FunctionName", "Value": "f"}],
                    },
                    "Period": 900,
                    "Stat": "Sum",
                },
            },
            {"Id": "e1", "Expression": {"Fn::Sub": "FILL(m1, 0)"}, "Label": "L"},
        ],
    }
    out = norm(
        main_tf(
            {"A": {"Type": "AWS::CloudWatch::Alarm", "Properties": props}}, vendored
        )
    )
    a = block(out, 'resource "aws_cloudwatch_metric_alarm" "a"')
    assert a.count("metric_query {") == 2
    assert 'id = "m1"' in a and 'id = "e1"' in a
    assert "return_data = false" in a
    # ReturnData unset: CloudWatch's default (true), not the provider's (false).
    assert "return_data = true" in a
    assert 'expression = "FILL(m1, 0)"' in a
    assert 'label = "L"' in a
    metric = a[a.index(" metric {") : a.index('id = "e1"')]
    assert 'metric_name = "Errors"' in metric
    assert "namespace = var.stack_name" in metric
    assert '"FunctionName" = "f"' in metric
    assert "period = 900" in metric
    assert 'stat = "Sum"' in metric
    # Named in the template: nothing is ignored.
    assert "ignore_changes" not in a


def test_alarm_dimension_shapes_it_cannot_map_fail(vendored):
    with pytest.raises(TranslationError, match="Name, Value"):
        main_tf(
            {
                "A": {
                    "Type": "AWS::CloudWatch::Alarm",
                    "Properties": {
                        "Dimensions": [{"Name": "a"}],
                        "EvaluationPeriods": 1,
                    },
                }
            },
            vendored,
        )


# --------------------------------------------------------------------- KMS
def test_kms_key_and_alias(vendored):
    tr = translate(
        {
            "CustomerManagedEncryptionKey": {
                "Type": "AWS::KMS::Key",
                "Condition": "Create",
                "DeletionPolicy": "Retain",
                "Properties": {
                    "Description": {"Fn::Sub": "Key of ${AWS::StackName}"},
                    "EnableKeyRotation": True,
                    "Tags": [
                        {"Key": "idp:stack-name", "Value": {"Ref": "AWS::StackName"}}
                    ],
                    "KeyPolicy": {
                        "Version": "2012-10-17",
                        "Statement": [
                            {
                                "Sid": "Root",
                                "Effect": "Allow",
                                "Principal": {
                                    "AWS": {
                                        "Fn::Sub": "arn:${AWS::Partition}:iam::${AWS::AccountId}:root"
                                    }
                                },
                                "Action": "kms:*",
                                "Resource": "*",
                            },
                            {
                                "Fn::If": [
                                    "Vectors",
                                    {
                                        "Sid": "S3V",
                                        "Effect": "Allow",
                                        "Principal": {
                                            "Service": {
                                                "Fn::Sub": "indexing.s3vectors.${AWS::URLSuffix}"
                                            }
                                        },
                                        "Action": ["kms:Decrypt"],
                                        "Resource": "*",
                                    },
                                    {"Ref": "AWS::NoValue"},
                                ]
                            },
                        ],
                    },
                },
            },
            "Alias": {
                "Type": "AWS::KMS::Alias",
                "Condition": "Create",
                "Properties": {
                    "AliasName": {"Fn::Sub": "alias/${AWS::StackName}-key"},
                    "TargetKeyId": {"Ref": "CustomerManagedEncryptionKey"},
                },
            },
        },
        vendored,
        Conditions={
            "Create": {"Fn::Equals": ["a", "a"]},
            "Vectors": {"Fn::Equals": ["a", "b"]},
        },
    )
    out = norm(tr.render()["main.tf"])
    key = block(out, 'resource "aws_kms_key" "customer_managed_encryption_key"')
    assert "count = local.c_create ? 1 : 0" in key
    assert 'description = "Key of ${var.stack_name}"' in key
    assert "enable_key_rotation = true" in key
    assert '"idp:stack-name" = var.stack_name' in key
    assert "policy = jsonencode(" in key
    assert "concat(" in key and "local.c_vectors ?" in key
    assert (
        '"AWS" = "arn:${local.pseudo.partition}:iam::${local.pseudo.account_id}:root"'
        in key
    )
    assert "arn:aws:" not in key
    # The key is never replaced or renamed by the module: nothing is ignored,
    # and no argument that forces a new key is set.
    for forcing in (
        "key_usage",
        "customer_master_key_spec",
        "multi_region",
        "lifecycle",
    ):
        assert forcing not in key
    alias = block(out, 'resource "aws_kms_alias" "alias"')
    assert 'name = "alias/${var.stack_name}-key"' in alias
    assert (
        "target_key_id = one(aws_kms_key.customer_managed_encryption_key[*].key_id)"
        in alias
    )
    assert ref(tr, "CustomerManagedEncryptionKey") == (
        "one(aws_kms_key.customer_managed_encryption_key[*].key_id)"
    )
    assert tr.getatt("CustomerManagedEncryptionKey", "Arn") == (
        "one(aws_kms_key.customer_managed_encryption_key[*].arn)"
    )
    assert ref(tr, "Alias") == "one(aws_kms_alias.alias[*].name)"
    assert adoption(tr, "CustomerManagedEncryptionKey") == [
        ("aws_kms_key.customer_managed_encryption_key", "{key_id}")
    ]
    assert adoption(tr, "Alias") == [("aws_kms_alias.alias", "{alias_name}")]
    assert "aws_kms_key.customer_managed_encryption_key" in tr.retained_addresses()


def test_kms_key_external_origin_fails_instead_of_being_dropped(vendored):
    with pytest.raises(TranslationError, match="Origin"):
        main_tf(
            {"K": {"Type": "AWS::KMS::Key", "Properties": {"Origin": "EXTERNAL"}}},
            vendored,
        )


# --------------------------------------------------------------------- IAM
POLICY_PROPS = {
    "Description": "Allows pulls",
    "PolicyDocument": {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": ["ecr:BatchGetImage"],
                "Resource": {
                    "Fn::Sub": "arn:${AWS::Partition}:ecr:${AWS::Region}:${AWS::AccountId}:repository/*"
                },
            }
        ],
    },
}


def test_managed_policy_keeps_the_name_the_awscc_path_generated(vendored):
    resources = {
        "LambdaECRAccessPolicy": {
            "Type": "AWS::IAM::ManagedPolicy",
            "Properties": POLICY_PROPS,
        }
    }
    tr = translate(resources, vendored)
    p = norm(
        block(
            tr.render()["main.tf"],
            'resource "aws_iam_policy" "lambda_ecr_access_policy"',
        )
    )
    name = default_name("LambdaECRAccessPolicy", 128, global_name=True)
    assert f"name = {name}" in p
    awscc = norm(
        Translator({"Resources": resources}, vendored, mode="awscc").render()["main.tf"]
    )
    # translate.GENERATED_NAMES: the same expression, region in the hash.
    assert f"managed_policy_name = {name}" in awscc
    assert "${local.pseudo.region}" in name
    assert 'description = "Allows pulls"' in p
    assert "policy = jsonencode(" in p
    assert '"Action" = [\n "ecr:BatchGetImage",' in p or '"ecr:BatchGetImage"' in p
    assert "ignore_changes = [name, description]" in p
    assert (
        ref(tr, "LambdaECRAccessPolicy")
        == "aws_iam_policy.lambda_ecr_access_policy.arn"
    )
    assert tr.getatt("LambdaECRAccessPolicy", "PolicyArn") == (
        "aws_iam_policy.lambda_ecr_access_policy.arn"
    )
    assert adoption(tr, "LambdaECRAccessPolicy") == [
        ("aws_iam_policy.lambda_ecr_access_policy", "{policy_arn}")
    ]


def test_instance_profile_takes_its_one_role(vendored):
    resources = {
        "BastionRole": {
            "Type": "AWS::IAM::Role",
            "Properties": {"AssumeRolePolicyDocument": {}},
        },
        "Profile": {
            "Type": "AWS::IAM::InstanceProfile",
            "Properties": {
                "InstanceProfileName": {"Fn::Sub": "${AWS::StackName}-profile"},
                "Roles": [{"Ref": "BastionRole"}],
            },
        },
    }
    tr = translate(resources, vendored)
    p = norm(
        block(tr.render()["main.tf"], 'resource "aws_iam_instance_profile" "profile"')
    )
    assert 'name = "${var.stack_name}-profile"' in p
    assert "role = aws_iam_role.bastion_role.name" in p
    assert "time_sleep.bastion_role_iam_wait" in p
    assert ref(tr, "Profile") == "aws_iam_instance_profile.profile.name"
    assert tr.getatt("Profile", "Arn") == "aws_iam_instance_profile.profile.arn"
    assert adoption(tr, "Profile") == [
        ("aws_iam_instance_profile.profile", "{instance_profile_name}")
    ]
    assert tr.plans["Profile"].props["Roles"] == [{"Ref": "BastionRole"}]


def test_instance_profile_with_two_roles_fails(vendored):
    with pytest.raises(TranslationError, match="one role"):
        main_tf(
            {
                "P": {
                    "Type": "AWS::IAM::InstanceProfile",
                    "Properties": {"Roles": ["a", "b"]},
                }
            },
            vendored,
        )


def test_a_policys_propagation_wait_is_as_long_as_a_roles(vendored):
    """A custom resource that uses a new grant at once is refused until IAM has
    propagated it, which takes as long as for a new role (ROLE_SLEEP_DURATION)."""
    from idp_tf.aws_mappers import ROLE_SLEEP_DURATION

    resources = {
        "GrantPolicy": {
            "Type": "AWS::IAM::Policy",
            "Properties": {
                "PolicyName": "grant",
                "PolicyDocument": POLICY_PROPS["PolicyDocument"],
                "Roles": ["some-role"],
            },
        }
    }
    out = translate(resources, vendored).render()["main.tf"]
    sleep = block(out, 'resource "time_sleep" "grant_policy_iam"')
    assert f'create_duration = "{ROLE_SLEEP_DURATION}"' in sleep
    assert ROLE_SLEEP_DURATION == "20s"
