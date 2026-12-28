"""Hand-written CloudFormation -> hashicorp/aws mappings: messaging family.

Queues, topics and subscriptions, parameters and secrets, schedules, alarms, the
KMS key and its alias, managed policies and instance profiles. Every one of these
was an ``awscc`` resource in earlier releases, so each mapper also says how an
upgrade adopts the deployment's existing resource (``import_id`` or
``adoptions``; see ``mapper_registry``).

See ``aws_mappers`` for the spec format and ``mapper_registry`` for the
adoption contract every type here must meet.

What the ``translate.py`` tables say about these types, and what happens to it:

* ``GENERATED_NAMES["AWS::IAM::ManagedPolicy"]`` names an unnamed policy
  ``<stack>-<LogicalId>-<hash>`` with the region in the hash. ``MANAGED_POLICY``
  generates the same name through ``required_name`` with ``global_name``, so an
  adopted policy keeps the name the awscc path gave it, and the table is
  unnecessary on this path (it is read only by ``emit_awscc``).
* ``LIFECYCLE_OVERRIDES[("AWS::SSM::Parameter", "SettingsParameter")]`` ignores
  ``value``, which is also the provider's attribute name, and
  ``SpecMapper.emit`` applies it through ``translator_lifecycle``: preserved.
* ``PASS_THROUGH_ATTRS[("AWS::SSM::Parameter", "Value")]`` is read by
  ``Translator.getatt`` before it dispatches on the plan's kind, so it applies to
  an aws plan unchanged; ``SSM_PARAMETER`` maps ``GetAtt Value`` for the
  ordinary (non-key) case.
* No ``AWSCC_REF_ATTR``, ``AWSCC_PROPERTY_FIXUPS`` or ``UPDATED_BY_REPLACEMENT``
  entry names one of these types.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Any

from . import hcl
from .aws_mappers import (
    DEFAULTS,
    Lifecycle,
    SpecMapper,
    default_name,
    generated_name_lifecycle,
    render_spec,
    translator_lifecycle,
)
from .translate import NO_VALUE, TranslationError, is_intrinsic, may_be_novalue

if TYPE_CHECKING:
    from .aws_mappers import Spec
    from .translate import Plan, Translator


def _with_props(mapper: SpecMapper, tr: Translator, plan: Plan, res: dict, props):
    """``SpecMapper.emit`` over rewritten properties, restoring the plan's own."""
    original = plan.props
    plan.props = props
    try:
        return SpecMapper.emit(mapper, tr, plan, res)
    finally:
        plan.props = original


# --------------------------------------------------------------------- SQS
#: SQS's own default for a queue created with no ``MaximumMessageSize``, which
#: is what a CloudFormation queue that does not set it gets: 1 MiB, measured on
#: queues created through CloudFormation and through the SQS API in us-west-2
#: on 2026-12-19 (SQS raised the maximum and the default from 256 KiB in 2025).
SQS_SERVICE_DEFAULT_MAX_MESSAGE_SIZE = 1048576


class QueueMapper(SpecMapper):
    """A queue. ``FifoQueue`` is deliberately unmapped: a FIFO queue's name must
    end in ``.fifo``, which the generated name does not, so a template adding
    one fails the translation until that is handled."""

    def emit(self, tr: Translator, plan: Plan, res: dict[str, Any]) -> str:
        if "MaximumMessageSize" in plan.props:
            return super().emit(tr, plan, res)
        # The provider sends its own default (262144, measured) for an unset
        # max_message_size, where CloudFormation leaves the queue at the
        # service's default (1 MiB). So a new queue is created with the service's
        # default written out, and later changes are ignored: an adopted queue
        # keeps the size it was created with, as a CloudFormation queue does
        # (SQS's default has changed over time), and the attribute being
        # in-place, this only stops the module from rewriting a value the
        # template never set.
        props = dict(
            plan.props, MaximumMessageSize=SQS_SERVICE_DEFAULT_MAX_MESSAGE_SIZE
        )
        mapper = dataclasses.replace(
            self,
            ignore_changes=("max_message_size",),
            ignore_reason=(
                "max_message_size: unset in the template; a new queue gets SQS's "
                "default, and a queue keeps the size it was created with"
            ),
        )
        return _with_props(mapper, tr, plan, res, props)


SQS_QUEUE = QueueMapper(
    tf_type="aws_sqs_queue",
    # Ref is the queue URL, which is the provider's id.
    ref_attr="id",
    attrs={"Arn": "arn", "QueueName": "name", "QueueUrl": "url"},
    # CloudFormation names an unnamed queue <stack>-<LogicalId>-<random>; SQS
    # allows 80 characters of [A-Za-z0-9_-]. An adopted queue keeps the name
    # Cloud Control gave it (generated_name_lifecycle): name forces a new queue.
    required_name=("QueueName", "name", 80),
    # aws_sqs_queue is imported by its URL: awscc's queue_url.
    import_id="{queue_url}",
    spec={
        "QueueName": ("attr", "name"),
        "VisibilityTimeout": ("attr", "visibility_timeout_seconds"),
        "MessageRetentionPeriod": ("attr", "message_retention_seconds"),
        "DelaySeconds": ("attr", "delay_seconds"),
        "MaximumMessageSize": ("attr", "max_message_size"),
        "ReceiveMessageWaitTimeSeconds": ("attr", "receive_wait_time_seconds"),
        "KmsMasterKeyId": ("attr", "kms_master_key_id"),
        "KmsDataKeyReusePeriodSeconds": (
            "attr",
            "kms_data_key_reuse_period_seconds",
        ),
        "SqsManagedSseEnabled": ("attr", "sqs_managed_sse_enabled"),
        # The provider normalises both documents (StateFunc), so the JSON SQS
        # returns compares equal to jsonencode()'s.
        "RedrivePolicy": ("json", "redrive_policy"),
        "RedriveAllowPolicy": ("json", "redrive_allow_policy"),
        "Tags": ("tags", "tags"),
    },
)

# --------------------------------------------------------------------- SNS
SNS_TOPIC = SpecMapper(
    tf_type="aws_sns_topic",
    # Ref is the topic ARN (the provider's id is the ARN too).
    ref_attr="arn",
    attrs={"TopicArn": "arn", "TopicName": "name"},
    required_name=("TopicName", "name", 256),
    import_id="{topic_arn}",
    # FifoTopic, Subscription (inline), DeliveryStatusLogging, ArchivePolicy and
    # DataProtectionPolicy are unmapped: no template sets them.
    spec={
        "TopicName": ("attr", "name"),
        "DisplayName": ("attr", "display_name"),
        "KmsMasterKeyId": ("attr", "kms_master_key_id"),
        "TracingConfig": ("attr", "tracing_config"),
        "SignatureVersion": ("attr", "signature_version"),
        "Tags": ("tags", "tags"),
    },
)

SNS_SUBSCRIPTION = SpecMapper(
    tf_type="aws_sns_topic_subscription",
    # Ref is the subscription ARN.
    ref_attr="arn",
    attrs={"Arn": "arn"},
    # topic_arn, protocol and endpoint force a new subscription; an adopted one
    # was created from the same three values, so they read back equal.
    import_id="{arn}",
    spec={
        "TopicArn": ("attr", "topic_arn"),
        "Protocol": ("attr", "protocol"),
        "Endpoint": ("attr", "endpoint"),
        "RawMessageDelivery": ("attr", "raw_message_delivery"),
        "FilterPolicy": ("json", "filter_policy"),
        "FilterPolicyScope": ("attr", "filter_policy_scope"),
        "DeliveryPolicy": ("json", "delivery_policy"),
        "RedrivePolicy": ("json", "redrive_policy"),
        "ReplayPolicy": ("json", "replay_policy"),
        "SubscriptionRoleArn": ("attr", "subscription_role_arn"),
    },
)

# --------------------------------------------------------------------- SSM
SSM_PARAMETER = SpecMapper(
    tf_type="aws_ssm_parameter",
    # Ref is the parameter name.
    ref_attr="name",
    # GetAtt Value inside a STABLE_CUSTOM_OUTPUTS key is the property itself
    # (translate.PASS_THROUGH_ATTRS, applied before this table is read).
    # Elsewhere it is the provider's `value`, which the provider marks sensitive
    # whatever the parameter's type. CloudFormation cannot create a
    # SecureString parameter, so the value is plain text, as GetAtt returns it;
    # left marked, it makes a root output that carries it (the resource
    # directory carries the knowledge base id) an error at plan.
    attrs={"Value": ("value", "nonsensitive(%s)"), "Type": "type"},
    # CloudFormation names an unnamed parameter CFN-<LogicalId>-<random>; the
    # provider requires a name, and SSM allows 1011 characters.
    required_name=("Name", "name", 1011),
    import_id="{name}",
    spec={
        "Name": ("attr", "name"),
        "Type": ("attr", "type"),
        # `value`, not `insecure_value`: LIFECYCLE_OVERRIDES ignores `value` on
        # SettingsParameter, which another writer owns.
        "Value": ("attr", "value"),
        "Description": ("attr", "description"),
        "Tier": ("attr", "tier"),
        "AllowedPattern": ("attr", "allowed_pattern"),
        "DataType": ("attr", "data_type"),
        # A parameter's Tags are a JSON object, not a [{Key, Value}] list.
        "Tags": ("map", "tags"),
    },
)


# ---------------------------------------------------------- Secrets Manager
#: Secrets whose value the template gives only as a starting point: after the
#: deployment, someone else writes the value, and it must never be put back.
#: Logical id -> who owns the value.
SECRET_VALUES_OWNED_AFTER_CREATION: dict[str, str] = {
    "ExternalMCPAgentsSecret": (
        "the template seeds an empty JSON array; administrators then store the "
        "external MCP agents' credentials in it"
    ),
}

#: The staging label of the version the module writes for a secret whose value
#: is set once (generated, or owned after creation). PutSecretValue attaches
#: AWSCURRENT to the first version of a secret whatever labels it is given, so on
#: a new deployment this version is the secret's value; on a secret that already
#: has one (an adopted secret) the version is written beside it and the current
#: value is left alone.
SEED_STAGE = "IDP_INITIAL_VALUE"

#: The ``GenerateSecretString`` properties :func:`random_password_lines` reproduces.
#: SecretStringTemplate and GenerateStringKey are not among them: merging the
#: generated value into a JSON template is not reproduced here.
GENERATE_SECRET_PROPS = frozenset(
    {
        "PasswordLength",
        "ExcludePunctuation",
        "ExcludeCharacters",
        "ExcludeLowercase",
        "ExcludeNumbers",
        "ExcludeUppercase",
        "IncludeSpace",
        "RequireEachIncludedType",
    }
)

#: The punctuation Secrets Manager's generator draws from (GetRandomPassword), which
#: ``random_password`` is given as ``override_special`` so the two draw from the
#: same characters.
SECRETS_MANAGER_PUNCTUATION = "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"


def random_password_lines(given: dict[str, Any], where: str) -> list[str]:
    """The arguments of the ``random_password`` resource that generates a
    ``GenerateSecretString`` value, with Secrets Manager's defaults (32
    characters, every character type, at least one of each).

    The value is generated by the ``hashicorp/random`` provider rather than by
    the ``aws_secretsmanager_random_password`` data source, because that data
    source's ``id`` is the generated value, and an ``id`` is not sensitive: it
    would be shown in every plan and apply output. ``random_password`` keeps its
    ``result`` sensitive and its ``id`` is the constant ``none``.
    """
    unmapped = sorted(set(given) - GENERATE_SECRET_PROPS)
    if unmapped:
        raise TranslationError(f"{where}: unmapped {', '.join(unmapped)}")
    for key, value in given.items():
        if is_intrinsic(value):
            raise TranslationError(f"{where}.{key} must be literal")

    def flag(key: str, default: bool) -> bool:
        value = given.get(key, default)
        if not isinstance(value, bool):
            raise TranslationError(f"{where}.{key} must be a boolean")
        return value

    length = given.get("PasswordLength", 32)
    if isinstance(length, bool) or not isinstance(length, int) or length < 1:
        raise TranslationError(f"{where}.PasswordLength must be a positive integer")
    excluded = given.get("ExcludeCharacters", "")
    if not isinstance(excluded, str):
        raise TranslationError(f"{where}.ExcludeCharacters must be a string")
    alphanumeric = sorted({c for c in excluded if c.isalnum()})
    if alphanumeric:
        # random_password can leave out a character class, not single letters or
        # digits from one.
        raise TranslationError(
            f"{where}.ExcludeCharacters names letters or digits "
            f"({''.join(alphanumeric)}), which random_password cannot leave out"
        )
    classes = {
        "lower": not flag("ExcludeLowercase", False),
        "upper": not flag("ExcludeUppercase", False),
        "numeric": not flag("ExcludeNumbers", False),
    }
    special = ""
    if not flag("ExcludePunctuation", False):
        special = "".join(c for c in SECRETS_MANAGER_PUNCTUATION if c not in excluded)
    if flag("IncludeSpace", False) and " " not in excluded:
        special += " "
    classes["special"] = bool(special)
    if not any(classes.values()):
        raise TranslationError(f"{where}: every character type is excluded")
    lines = [f"length = {length}"]
    lines += [f"{name} = {str(on).lower()}" for name, on in classes.items()]
    if special:
        lines.append(f"override_special = {hcl.string(special)}")
    if flag("RequireEachIncludedType", True):
        lines += [f"min_{name} = 1" for name, on in classes.items() if on]
    return lines


def generates_secret_value(plan: Plan) -> bool:
    """Whether ``plan`` is a secret whose value the module generates, and so
    emits a ``random_password`` for (:meth:`SecretMapper.emit`)."""
    return (
        plan.kind == "aws"
        and plan.tf_type == SecretMapper.tf_type
        and plan.props.get("GenerateSecretString", NO_VALUE) != NO_VALUE
    )


class SecretMapper:
    """A secret becomes ``aws_secretsmanager_secret`` plus, when the template
    gives it a value, one ``aws_secretsmanager_secret_version``.

    The value comes in three shapes, and they differ in whether the module may
    ever write it again:

    * **Derived** (``SecretString`` computed from other resources, such as a
      client id and secret): the version is managed like any attribute, and a
      change writes a new current version, as CloudFormation's update does.
    * **Generated** (``GenerateSecretString``): a ``random_password`` resource
      (:func:`random_password_lines`) supplies the first value, which plan and
      apply output show only as sensitive. ``secret_string`` is ignored after
      creation, so a re-plan never writes the value again, and a module whose
      value came from somewhere else (an adopted secret, or an earlier module
      that generated it differently) keeps the value it has.
    * **Owned after creation** (:data:`SECRET_VALUES_OWNED_AFTER_CREATION`):
      written once, then ignored.

    The last two are written with the :data:`SEED_STAGE` label only. That is
    what keeps an upgrade from overwriting them: an adopted secret's version
    cannot be imported (the import id needs a version id, which the awscc
    resource never recorded), so the version is created on the first apply after
    the upgrade, and with no AWSCURRENT label it leaves the value the deployment
    holds current. On a new secret it is the first version and so becomes
    current. A derived value is simply written again on adoption, as the same
    value.
    """

    tf_type = "aws_secretsmanager_secret"
    # Ref and GetAtt Id are both the secret's ARN.
    ref_attr = "arn"
    spec: Spec = {
        "Name": ("attr", "name"),
        "Description": ("attr", "description"),
        "KmsKeyId": ("attr", "kms_key_id"),
        "Tags": ("tags", "tags"),
    }
    value_props = ("SecretString", "GenerateSecretString")

    def getatt(self, attr: str) -> Any:
        if attr != "Id":
            raise TranslationError(f"{self.tf_type}: unmapped GetAtt {attr}")
        return "arn"

    @staticmethod
    def _value(plan: Plan) -> tuple[str, Any] | None:
        given = [
            k
            for k in SecretMapper.value_props
            if plan.props.get(k, NO_VALUE) != NO_VALUE
        ]
        if len(given) > 1:
            raise TranslationError(
                f"{plan.logical_id}: SecretString and GenerateSecretString together"
            )
        if not given:
            return None
        if may_be_novalue(plan.props[given[0]]):
            # A version with no value is not a thing Secrets Manager stores;
            # a conditional value would need a conditional version.
            raise TranslationError(
                f"{plan.logical_id}: {given[0]} that may be AWS::NoValue"
            )
        return given[0], plan.props[given[0]]

    def plan(self, tr: Translator, plan: Plan) -> None:
        # CloudFormation's secret holds its value when it is created; here the
        # value is a second resource, so anything using the secret waits for it.
        if self._value(plan) is not None:
            plan.extra_deps.append(f"aws_secretsmanager_secret_version.{plan.name}")

    def adoptions(self, tr: Translator, plan: Plan) -> list[tuple[str, str]]:
        # The secret is imported by its ARN, awscc's id. The version is not
        # imported: its import id is <secret ARN>|<version id> and the awscc
        # resource records no version id. See the class docstring for why
        # creating it on the upgrade's apply keeps the value.
        return [(f"aws_secretsmanager_secret.{plan.name}", "{id}")]

    def emit(self, tr: Translator, plan: Plan, res: dict[str, Any]) -> str:
        props = {k: v for k, v in plan.props.items() if k not in self.value_props}
        lines = render_spec(tr, self.spec, props, plan.logical_id)
        life = Lifecycle()
        if "Name" not in props:
            lines.insert(0, f"name = {default_name(plan.logical_id, 512)}")
            generated_name_lifecycle(tr, plan, "name", life)
        head, tail = tr.meta_lines(plan, res)
        keys = translator_lifecycle(tr, plan, self.spec, head, life)
        out = [
            keys
            + hcl.block(
                f'resource "{self.tf_type}" "{plan.name}"',
                head + lines + tail + life.lines(),
            )
        ]
        value = self._value(plan)
        if value is None:
            return "".join(out)
        kind, given = value
        count = (
            [f"count = {tr.cond_ref(plan.condition)} ? 1 : 0"] if plan.condition else []
        )
        idx = "[0]" if plan.condition else ""
        body = [f"secret_id = aws_secretsmanager_secret.{plan.name}{idx}.id"]
        seeded = False
        if kind == "GenerateSecretString":
            if is_intrinsic(given) or not isinstance(given, dict):
                raise TranslationError(
                    f"{plan.logical_id}: GenerateSecretString must be literal"
                )
            source = f"{plan.name}_value"
            gen = random_password_lines(given, f"{plan.logical_id}.{kind}")
            # A replaced secret gets a new value, as CloudFormation generates one
            # for the new secret, rather than the value of the one it replaced.
            keepers = [
                "keepers = { secret = "
                f"aws_secretsmanager_secret.{plan.name}{idx}.arn }}"
            ]
            out.append(
                hcl.block(
                    f'resource "random_password" "{source}"',
                    count + gen + keepers,
                )
            )
            body.append(f"secret_string = random_password.{source}{idx}.result")
            seeded = True
        else:
            body.append(f"secret_string = {tr.expr(given)}")
            seeded = plan.logical_id in SECRET_VALUES_OWNED_AFTER_CREATION
        version_life: list[str] = []
        if seeded:
            body.append(f"version_stages = [{hcl.string(SEED_STAGE)}]")
            owner = SECRET_VALUES_OWNED_AFTER_CREATION.get(
                plan.logical_id,
                "the module generates the value when the secret is created",
            )
            version_life = [
                f"# Set once and never rewritten: {owner}. On a secret that "
                "already has a value this version is written beside it, not "
                f"made current. Secrets Manager adds AWSCURRENT to {SEED_STAGE} "
                "on a new secret's first version, so version_stages is ignored "
                "too.",
                hcl.block(
                    "lifecycle",
                    ["ignore_changes = [secret_string, version_stages]"],
                ).rstrip(),
            ]
        out.append(
            hcl.block(
                f'resource "aws_secretsmanager_secret_version" "{plan.name}"',
                count + body + version_life,
            )
        )
        return "\n".join(out)


# --------------------------------------------------------------- Scheduler
class ScheduleMapper(SpecMapper):
    """A schedule. Its import id is ``<group>/<name>``."""

    #: The values EventBridge Scheduler stores when a target has no RetryPolicy.
    #: The provider's retry_policy block is neither computed nor defaulted, so
    #: leaving it out would read the stored policy back as a change.
    RETRY_DEFAULTS = {"MaximumEventAgeInSeconds": 86400, "MaximumRetryAttempts": 185}

    def adoptions(self, tr: Translator, plan: Plan) -> list[tuple[str, str]]:
        group = plan.props.get("GroupName", "default")
        if not isinstance(group, str):
            group = "{group_name}"
        return [(plan.address, f"{group}/{{name}}")]

    def emit(self, tr: Translator, plan: Plan, res: dict[str, Any]) -> str:
        target = plan.props.get("Target")
        if isinstance(target, dict) and not is_intrinsic(target):
            if "RetryPolicy" not in target:
                target = dict(target, RetryPolicy=self.RETRY_DEFAULTS)
                return _with_props(self, tr, plan, res, dict(plan.props, Target=target))
        return super().emit(tr, plan, res)


SCHEDULE = ScheduleMapper(
    tf_type="aws_scheduler_schedule",
    # Ref is the schedule name.
    ref_attr="name",
    attrs={"Arn": "arn"},
    # Schedule names allow 64 characters of [0-9A-Za-z_.-].
    required_name=("Name", "name", 64),
    spec={
        "Name": ("attr", "name"),
        "GroupName": ("attr", "group_name"),
        "Description": ("attr", "description"),
        "ScheduleExpression": ("attr", "schedule_expression"),
        "ScheduleExpressionTimezone": ("attr", "schedule_expression_timezone"),
        "State": ("attr", "state"),
        "StartDate": ("attr", "start_date"),
        "EndDate": ("attr", "end_date"),
        "KmsKeyArn": ("attr", "kms_key_arn"),
        "FlexibleTimeWindow": (
            "block",
            "flexible_time_window",
            {
                "Mode": ("attr", "mode"),
                "MaximumWindowInMinutes": ("attr", "maximum_window_in_minutes"),
            },
        ),
        "Target": (
            "block",
            "target",
            {
                "Arn": ("attr", "arn"),
                "RoleArn": ("attr", "role_arn"),
                "Input": ("attr", "input"),
                "RetryPolicy": (
                    "block",
                    "retry_policy",
                    {
                        "MaximumEventAgeInSeconds": (
                            "attr",
                            "maximum_event_age_in_seconds",
                        ),
                        "MaximumRetryAttempts": ("attr", "maximum_retry_attempts"),
                    },
                ),
                "DeadLetterConfig": (
                    "block",
                    "dead_letter_config",
                    {"Arn": ("attr", "arn")},
                ),
            },
        ),
    },
)


# -------------------------------------------------------------- CloudWatch
def _dimensions(value: Any, where: str) -> Any:
    """CloudFormation's ``[{Name, Value}]`` dimensions as the provider's map.

    An item that is ``Fn::If [c, {Name, Value}, AWS::NoValue]`` becomes the entry
    ``Name: Fn::If [c, Value, AWS::NoValue]``, which the map renderer drops when
    the condition is false.
    """
    if is_intrinsic(value) or not isinstance(value, list):
        raise TranslationError(f"{where}: Dimensions must be a literal list")
    out: dict[str, Any] = {}
    for i, item in enumerate(value):
        cond = None
        if isinstance(item, dict) and set(item) == {"Fn::If"}:
            cond, item, other = item["Fn::If"]
            if other != NO_VALUE:
                raise TranslationError(f"{where}[{i}]: unsupported Fn::If shape")
        if not isinstance(item, dict) or set(item) != {"Name", "Value"}:
            raise TranslationError(f"{where}[{i}]: a dimension is {{Name, Value}}")
        name = item["Name"]
        if not isinstance(name, str):
            raise TranslationError(f"{where}[{i}]: dimension Name must be literal")
        if name in out:
            raise TranslationError(f"{where}: dimension {name!r} given twice")
        out[name] = (
            item["Value"]
            if cond is None
            else {"Fn::If": [cond, item["Value"], NO_VALUE]}
        )
    return out


class AlarmMapper(SpecMapper):
    """A metric alarm; the dimensions lists become maps first."""

    def emit(self, tr: Translator, plan: Plan, res: dict[str, Any]) -> str:
        props = dict(plan.props)
        where = plan.logical_id
        if "Dimensions" in props:
            props["Dimensions"] = _dimensions(
                props["Dimensions"], f"{where}.Dimensions"
            )
        metrics = props.get("Metrics")
        if metrics is not None:
            if is_intrinsic(metrics) or not isinstance(metrics, list):
                raise TranslationError(f"{where}.Metrics must be a literal list")
            fixed = []
            for i, m in enumerate(metrics):
                stat = m.get("MetricStat") if isinstance(m, dict) else None
                metric = stat.get("Metric") if isinstance(stat, dict) else None
                if (
                    isinstance(m, dict)
                    and isinstance(stat, dict)
                    and isinstance(metric, dict)
                    and "Dimensions" in metric
                ):
                    metric = dict(
                        metric,
                        Dimensions=_dimensions(
                            metric["Dimensions"],
                            f"{where}.Metrics[{i}].MetricStat.Metric.Dimensions",
                        ),
                    )
                    m = dict(m, MetricStat=dict(stat, Metric=metric))
                fixed.append(m)
            props["Metrics"] = fixed
        return _with_props(self, tr, plan, res, props)


ALARM = AlarmMapper(
    tf_type="aws_cloudwatch_metric_alarm",
    # Ref is the alarm name.
    ref_attr="alarm_name",
    attrs={"Arn": "arn"},
    # CloudFormation names an unnamed alarm <stack>-<LogicalId>-<random>; alarm
    # names allow 255 characters. alarm_name forces a new alarm, and an adopted
    # one keeps the name Cloud Control gave it (generated_name_lifecycle).
    required_name=("AlarmName", "alarm_name", 255),
    import_id="{alarm_name}",
    spec={
        "AlarmName": ("attr", "alarm_name"),
        "AlarmDescription": ("attr", "alarm_description"),
        "ActionsEnabled": ("attr", "actions_enabled"),
        "AlarmActions": ("attr", "alarm_actions"),
        "OKActions": ("attr", "ok_actions"),
        "InsufficientDataActions": ("attr", "insufficient_data_actions"),
        "ComparisonOperator": ("attr", "comparison_operator"),
        "DatapointsToAlarm": ("attr", "datapoints_to_alarm"),
        "Dimensions": ("map", "dimensions"),
        "EvaluateLowSampleCountPercentile": (
            "attr",
            "evaluate_low_sample_count_percentiles",
        ),
        "EvaluationPeriods": ("attr", "evaluation_periods"),
        "ExtendedStatistic": ("attr", "extended_statistic"),
        "MetricName": ("attr", "metric_name"),
        "Namespace": ("attr", "namespace"),
        "Period": ("attr", "period"),
        "Statistic": ("attr", "statistic"),
        "Threshold": ("attr", "threshold"),
        "ThresholdMetricId": ("attr", "threshold_metric_id"),
        "TreatMissingData": ("attr", "treat_missing_data"),
        "Unit": ("attr", "unit"),
        "Tags": ("tags", "tags"),
        "Metrics": (
            "blocks",
            "metric_query",
            {
                "Id": ("attr", "id"),
                "Expression": ("attr", "expression"),
                "Label": ("attr", "label"),
                "ReturnData": ("attr", "return_data"),
                "Period": ("attr", "period"),
                "AccountId": ("attr", "account_id"),
                "MetricStat": (
                    "block",
                    "metric",
                    {
                        "Metric": (
                            "flatten",
                            {
                                "MetricName": ("attr", "metric_name"),
                                "Namespace": ("attr", "namespace"),
                                "Dimensions": ("map", "dimensions"),
                            },
                        ),
                        "Period": ("attr", "period"),
                        "Stat": ("attr", "stat"),
                        "Unit": ("attr", "unit"),
                    },
                ),
                # CloudWatch's default for an unset ReturnData is true; the
                # provider's is false.
                DEFAULTS: ("defaults", {"return_data": "true"}),
            },
        ),
    },
)


# --------------------------------------------------------------------- KMS
KMS_KEY = SpecMapper(
    tf_type="aws_kms_key",
    # Ref is the key id; GetAtt Arn the key ARN.
    ref_attr="key_id",
    attrs={"Arn": "arn", "KeyId": "key_id"},
    # The key the deployment's data is encrypted with: an adopted key must be
    # updated in place and never replaced. Imported by key id. The arguments the
    # provider replaces a key for (key_usage, customer_master_key_spec,
    # multi_region, custom_key_store_id, xks_key_id) are left at their defaults
    # unless the template sets them, and the provider's defaults are the values
    # CloudFormation creates a key with, so an imported key reads back equal.
    # deletion_window_in_days is not read back by an import; set, it plans an
    # in-place change to state only.
    import_id="{key_id}",
    # Origin (EXTERNAL keys) and XksKeyId are unmapped: no template sets them.
    spec={
        "Description": ("attr", "description"),
        "Enabled": ("attr", "is_enabled"),
        "EnableKeyRotation": ("attr", "enable_key_rotation"),
        "RotationPeriodInDays": ("attr", "rotation_period_in_days"),
        # The provider compares key policies as documents, not as text.
        "KeyPolicy": ("json", "policy"),
        "KeySpec": ("attr", "customer_master_key_spec"),
        "KeyUsage": ("attr", "key_usage"),
        "MultiRegion": ("attr", "multi_region"),
        "PendingWindowInDays": ("attr", "deletion_window_in_days"),
        "BypassPolicyLockoutSafetyCheck": (
            "attr",
            "bypass_policy_lockout_safety_check",
        ),
        "Tags": ("tags", "tags"),
    },
)

KMS_ALIAS = SpecMapper(
    tf_type="aws_kms_alias",
    # Ref is the alias name.
    ref_attr="name",
    attrs={},
    import_id="{alias_name}",
    spec={
        "AliasName": ("attr", "name"),
        # A key id or ARN; the provider accepts both.
        "TargetKeyId": ("attr", "target_key_id"),
    },
)


# --------------------------------------------------------------------- IAM
MANAGED_POLICY = SpecMapper(
    tf_type="aws_iam_policy",
    # Ref is the policy ARN.
    ref_attr="arn",
    attrs={"PolicyArn": "arn", "PolicyId": "policy_id"},
    # The name translate.GENERATED_NAMES gave the awscc resource: the same
    # derivation, so an adopted policy reads back with it. name, path and
    # description force a new policy.
    required_name=("ManagedPolicyName", "name", 128),
    global_name=True,
    import_id="{policy_arn}",
    # The module keeps a policy's name for its life (generated_name_lifecycle), and
    # IAM names are unique, so a change that forces a new policy could only create
    # one with the name the old one still holds and fail with EntityAlreadyExists.
    # The description is the one such property a release changes, and it is
    # documentation, so a deployed policy keeps the description it was created
    # with. CloudFormation, which generates a new name on replacement, replaces it.
    ignore_changes=("description",),
    ignore_reason=(
        "description: forces a new policy, which would collide with the kept "
        "name; a deployed policy keeps the description it was created with"
    ),
    # Roles, Groups and Users (attachments) are unmapped: no template sets them.
    spec={
        "ManagedPolicyName": ("attr", "name"),
        "Description": ("attr", "description"),
        "Path": ("attr", "path"),
        "PolicyDocument": ("json", "policy"),
    },
)


class InstanceProfileMapper(SpecMapper):
    """``Roles`` is a list of at most one role; the provider takes ``role``."""

    def emit(self, tr: Translator, plan: Plan, res: dict[str, Any]) -> str:
        if "Roles" not in plan.props:
            return super().emit(tr, plan, res)
        roles = plan.props["Roles"]
        if is_intrinsic(roles) or not isinstance(roles, list) or len(roles) != 1:
            raise TranslationError(
                f"{plan.logical_id}: Roles must be a literal list of one role"
            )
        props = {k: v for k, v in plan.props.items() if k != "Roles"}
        props["Roles"] = roles[0]
        return _with_props(self, tr, plan, res, props)


INSTANCE_PROFILE = InstanceProfileMapper(
    tf_type="aws_iam_instance_profile",
    # Ref is the instance profile name.
    ref_attr="name",
    attrs={"Arn": "arn"},
    required_name=("InstanceProfileName", "name", 128),
    global_name=True,
    import_id="{instance_profile_name}",
    spec={
        "InstanceProfileName": ("attr", "name"),
        "Path": ("attr", "path"),
        # After InstanceProfileMapper.emit: the one role, by name (Ref).
        "Roles": ("attr", "role"),
    },
)


MAPPERS: dict[str, Any] = {
    "AWS::SQS::Queue": SQS_QUEUE,
    "AWS::SNS::Topic": SNS_TOPIC,
    "AWS::SNS::Subscription": SNS_SUBSCRIPTION,
    "AWS::SSM::Parameter": SSM_PARAMETER,
    "AWS::SecretsManager::Secret": SecretMapper(),
    "AWS::Scheduler::Schedule": SCHEDULE,
    "AWS::CloudWatch::Alarm": ALARM,
    "AWS::KMS::Key": KMS_KEY,
    "AWS::KMS::Alias": KMS_ALIAS,
    "AWS::IAM::ManagedPolicy": MANAGED_POLICY,
    "AWS::IAM::InstanceProfile": INSTANCE_PROFILE,
}
