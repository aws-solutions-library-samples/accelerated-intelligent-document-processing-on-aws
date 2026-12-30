"""Translate an expanded CloudFormation template into a Terraform module.

Every construct the translator does not understand raises
:class:`TranslationError` naming the resource and property. There is no
best-effort path: an unmapped type, property or intrinsic fails the run.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from . import create_only, hcl, moved, oauth_urls, suppressions
from .awscc_schema import ANY, AwsccSchema, Hint, awscc_type_name
from .plugin import ClaimedResource, ModuleCall, Plugin, PluginError

NO_VALUE = {"Ref": "AWS::NoValue"}
INTRINSICS = {
    "Ref",
    "Condition",
    "Fn::If",
    "Fn::Sub",
    "Fn::Join",
    "Fn::Select",
    "Fn::Split",
    "Fn::GetAtt",
    "Fn::Equals",
    "Fn::Not",
    "Fn::And",
    "Fn::Or",
    "Fn::FindInMap",
    "Fn::Base64",
    "Fn::GetAZs",
}
RESOURCE_KEYS = {
    "Type",
    "Properties",
    "DependsOn",
    "Condition",
    "Metadata",
    "DeletionPolicy",
    "UpdateReplacePolicy",
    # Legacy custom-resource attribute with no effect on deployment.
    "Version",
}
#: ``Metadata`` key of a resource whose ``DeletionPolicy: Retain`` is for an
#: update that removes it, not for deleting the deployment: ``idp-cli delete``
#: removes it after CloudFormation has skipped it, and the module destroys it, so
#: it is not a retained address (``idp_sdk._core.stack.DELETED_WITH_DEPLOYMENT``).
DELETE_WITH_DEPLOYMENT = "IdpDeleteWithDeployment"
STACK_NAME_VAR = "stack_name"
#: The root module's ``stack_name`` validation: the main template's
#: ImageBootstrapPreflight limit, refused at plan.
STACK_NAME_MAX_LENGTH = 25
#: The same validation for an extension module (``--extension``): an extension
#: has no preflight of its own, so the limit is CloudFormation's for a stack name,
#: the name the same extension takes as a CloudFormation stack.
EXTENSION_STACK_NAME_MAX_LENGTH = 128
#: A CloudFormation dynamic reference. Only a whole value that is one Parameter
#: Store reference with no version is translated (``Translator.ssm_parameter``);
#: any other ``{{resolve:...}}`` would reach AWS as literal text, so it refuses
#: the translation instead.
DYNAMIC_REFERENCE = "{{resolve:"
SSM_REFERENCE = re.compile(r"^\{\{resolve:ssm:(?P<name>(?:(?!\}\}).)+)\}\}$")
#: The parameter every IDP template uses for an optional IAM permissions
#: boundary; the bridge role the translator adds honours it too.
PERMISSIONS_BOUNDARY_PARAMETER = "PermissionsBoundaryArn"
#: Translator-owned variables every nested module declares and its parent
#: always passes: the KMS key and the access-log bucket the custom-resource
#: bridge uses (see ``Translator.bridge_kms_key``). A nested template usually
#: has a key parameter but no logging bucket of its own, so the root's flow down.
BRIDGE_KMS_VAR = "cfn_bridge_kms_key_arn"
BRIDGE_LOG_BUCKET_VAR = "cfn_bridge_access_log_bucket"
#: The module's tags, merged into the tag attribute of every ``awscc`` resource
#: whose schema has one (``awscc`` has no ``default_tags``), and passed down to
#: every nested module. Tags the template sets on a resource win over these.
TAGS_VAR = "tags"
RESERVED_VARS = (STACK_NAME_VAR, BRIDGE_KMS_VAR, BRIDGE_LOG_BUCKET_VAR, TAGS_VAR)
#: ``var.tags`` as awscc's ``[{key, value}]`` tag shape.
_TAGS_KV = f"[for k, v in var.{TAGS_VAR} : {{ key = k, value = v }}]"
# A module variable carrying a plan-time-known stand-in for a parameter that a
# condition reads. Resource attributes are replaced by a non-empty placeholder,
# which is exactly what CloudFormation's condition sees: a resource id is never
# empty and never equals a literal the template compares it with.
COND_SUFFIX = "__cond"
# What a nested condition is given in place of a value a parent template Rule
# guarantees is not empty, when every condition reading that parameter only asks
# whether it is empty. The value may be unknown until apply (a VPC created in
# the same apply), but the Rule fixes the answer. See
# ``Translator._rule_backed_stand_in``.
PRESENT_VALUE_STAND_IN = "present"
# The template ``Rules`` functions the translator renders (operands are
# literals, list literals, and ``Ref`` to a parameter or pseudo parameter). The others
# (Fn::RefAll, Fn::ValueOf, Fn::ValueOfAll) read values from the AWS account
# by parameter type, which a plan-time check cannot do; a rule using one fails
# the translation rather than being left out.
RULE_FUNCTIONS = (
    "Fn::Equals",
    "Fn::Not",
    "Fn::And",
    "Fn::Or",
    "Fn::Contains",
    "Fn::EachMemberEquals",
    "Fn::EachMemberIn",
)
#: Prefix of the ``terraform_data`` resource each template rule becomes.
RULE_RESOURCE_PREFIX = "cfn_rule_"
CUSTOM_TYPES = ("Custom::", "AWS::CloudFormation::CustomResource")
#: Label of the ``time_sleep`` a root module's VPC-attached functions depend on,
#: and which itself depends on those functions' execution roles and the grants
#: on them that let Lambda delete a network interface
#: (``Translator.eni_release``). A destroy therefore deletes the functions,
#: sleeps once, and only then deletes the roles.
ENI_RELEASE_SLEEP = "lambda_eni_release"
#: How long a destroy keeps the roles after the root module's last VPC-attached
#: function is gone. Lambda releases a Hyperplane network interface
#: asynchronously once no function uses it, "up to 20 minutes" later (Lambda
#: Developer Guide, "Understanding Hyperplane Elastic Network Interfaces"), with
#: the permissions of the role of the function that created the interface (the
#: one its description names); when that role is deleted first, the interface is
#: orphaned (type ``interface``, status ``available``) and stays in the subnet.
#: Measured in December 2026: in a destroy of the standard module tree with
#: DeployInVPC, Lambda started deleting the two interfaces 19 minutes after the
#: last function was deleted, so 20 minutes left about one; 25 keeps a margin.
#: With a probe of two functions sharing an interface, deleting the creating
#: function's role first orphaned it, and deleting only the other one's did not.
#: One wait per module tree, not one per role: a ``time_sleep`` holds one of
#: Terraform's ``-parallelism`` slots while it sleeps (measured: twelve 6 s
#: destroy waits take 13 s at the default of 10), so a wait per role would
#: serialise into hours.
ENI_RELEASE_DURATION = "25m"
#: Actions a policy statement may name that let Lambda delete a function's
#: network interface (compared case-insensitively, with IAM's wildcards).
ENI_DELETE_ACTION = "ec2:deletenetworkinterface"

# CloudFormation `Ref` returns something other than the Cloud Control
# identifier (awscc `id`) for these types. Each has a composite
# primaryIdentifier in the CloudFormation registry, which awscc joins with "|",
# while Ref returns one member of it. Read from `describe-type` per type; a type
# with a composite identifier that is not listed here keeps `id`, which is
# right only where Ref also returns the joined value (WAFv2::IPSet,
# Bedrock::DataSource).
# Properties where awscc stores what the service returns, and the service
# returns a different spelling of the same value than templates write.
# (type, property) -> rewrite applied to the value before rendering.
AWSCC_PROPERTY_FIXUPS: dict[tuple[str, str], str] = {
    # The template gives the role ARN; Glue returns the role name.
    ("AWS::Glue::Crawler", "Role"): "role_name",
    # The same URL can appear twice (once through ${AWS::Region}, once
    # literally); Cognito keeps one.
    ("AWS::Cognito::UserPoolClient", "CallbackURLs"): "distinct",
    ("AWS::Cognito::UserPoolClient", "LogoutURLs"): "distinct",
    # API Gateway drops an empty response template.
    ("AWS::ApiGateway::Method", "Integration"): "drop_empty_templates",
    # A log group's GetAtt Arn ends in ":*" and the stage stores its access-log
    # destination without it, so the re-plan after an apply would add the suffix
    # back every time (#2006). The provider's bare ARN is what is read back.
    ("AWS::ApiGateway::Stage", "AccessLogSetting"): "bare_log_group_arn",
}

#: Not a CloudFormation attribute: the translator rewrites a log group's
#: ``GetAtt Arn`` to it where the consuming service stores the ARN without
#: CloudFormation's ``:*`` suffix. A template naming it on a log group gets that
#: rewrite too (CloudFormation itself would refuse such a template); on any other
#: type it is refused as an unmapped attribute.
BARE_ARN_ATTR = "Arn without suffix"

# Functions that walk the stack tree at run time. Under Terraform they get the
# resource directory's location (IDP_TF_RESOURCE_DIRECTORY) and read access to
# it, so idp_common's hook answers their CloudFormation lookups. Logical id ->
# what walks. tests/test_offline_templates.py fails if a name is not a function
# in the standard template.
TERRAFORM_DIRECTORY_READERS: dict[str, str] = {
    "DataMartRollupFunction": "data_mart_rollup enumerates the stack tree",
    "AgentCoreMCPHandlerFunction": (
        "the MCP batch tools build an IDPClient, which validates the stack and "
        "reads its outputs and resources"
    ),
}
DIRECTORY_PSEUDO = "IDP::TerraformResourceDirectory"
DIRECTORY_KEY = "terraform/cfn-resource-directory.json"

# Resources a second writer owns at deploy time, so Terraform must not treat the
# difference as drift. Keyed by (type, logical id); each needs its reason, and a
# key that no longer names a resource in the template fails the translation.
LIFECYCLE_OVERRIDES: dict[tuple[str, str], tuple[list[str], str]] = {
    ("AWS::SSM::Parameter", "SettingsParameter"): (
        ["value"],
        "UpdateSettingsFunction (custom resource UpdateSettingsValuesG2) merges the "
        "deployment's settings into this parameter at deploy time",
    ),
    ("AWS::Cognito::UserPoolClient", "UserPoolClient"): (
        ["callback_urls", "logout_urls"],
        "WebUIClientOAuthUrlsFunction (custom resource WebUIClientOAuthUrlsG2) writes "
        "the client's OAuth URL lists, adding the API Gateway Web UI's URL, which "
        "the client cannot reference (idp_tf.oauth_urls)",
    ),
}

# Create-only properties of stateful resources that take a custom resource's
# output, which is unknown at plan whenever the custom resource's inputs change,
# so Terraform would replace the resource where CloudFormation, which sees the
# handler's answer, changes nothing. Each entry says why the output is stable.
# Keyed by (type, logical id, top-level property). The attribute is emitted with
# `ignore_changes`, plus `replace_triggered_by` a `terraform_data` holding the
# value with every custom-resource output replaced by that resource's name, so
# a change in anything else the value is made of still replaces the resource,
# as it would under CloudFormation. The name is the resource's logical id before
# any rename in renames.yaml (moved.original_identity), so renaming the custom
# resource (the G2 renames) does not change the key and replace the resource that
# reads it. idp_tf.safety finds the edges; a stateful
# edge with no entry here fails the translation, and an entry naming nothing
# fails it too.
STABLE_CUSTOM_OUTPUTS: dict[tuple[str, str, str], str] = {
    ("AWS::Bedrock::DataSource", "S3DataSource", "KnowledgeBaseId"): (
        "KnowledgeBaseS3VectorsCustomG2's handler (s3_vectors_manager) returns the "
        "knowledge base id held in its PhysicalResourceId on every Update; only a "
        "Create makes a new one"
    ),
    ("AWS::Bedrock::DataSource", "WebDataSource", "KnowledgeBaseId"): (
        "KnowledgeBaseS3VectorsCustomG2's handler (s3_vectors_manager) returns the "
        "knowledge base id held in its PhysicalResourceId on every Update; only a "
        "Create makes a new one"
    ),
    ("AWS::OpenSearchServerless::Collection", "OSSCollection", "Name"): (
        "AdjustedStackNameG2 (Custom::GetLowercase) lowercases the stack name, which "
        "a deployment cannot change"
    ),
}

# Custom-resource attributes whose handler returns one of the resource's own
# properties unchanged: (custom type, Mode property or None, attribute) -> property.
# Terraform reads the property instead of the invocation's result, so a reference
# to the attribute neither waits for the bridge (which would put every key
# reference, the bridge's own log group included, behind the check the bridge runs)
# nor is unknown at plan. CloudFormation still orders every reference after the
# check, which is what the attribute is for there.
ECHOED_CUSTOM_ATTRS: dict[tuple[str, str | None, str], str] = {
    # The image bootstrap's kms-key-check mode
    # (lib/idp_sdk/idp_sdk/_core/image_bootstrap_handler.py) returns
    # {"KeyArn": ResourceProperties.KeyArn} on every SUCCESS.
    ("Custom::IdpImageBootstrap", "kms-key-check", "KeyArn"): "KeyArn",
    # The same check as its own function, before releases served it from the
    # bootstrap; kept so that a published release's template still translates.
    ("Custom::CustomerManagedKmsKeyCheck", None, "KeyArn"): "KeyArn",
}


@dataclass(frozen=True)
class SourceRead:
    """How Terraform reads a NoEcho custom resource's attribute from its source:
    a data source of ``tf_type`` whose ``arguments`` are the resource's own
    properties (``{argument: property}``), read at ``attribute``."""

    tf_type: str
    arguments: dict[str, str]
    attribute: str


# Custom-resource types whose handler answers NoEcho, so the bridge leaves the
# response's Data out of the invocation's result (terraform/bridge/index.py): the
# provider does not mark aws_lambda_invocation's result sensitive, and Terraform
# prints it when the invocation is updated, replaced or destroyed. A GetAtt of one
# of these attributes reads the value from where the handler reads it, through a
# data source whose attribute the provider marks sensitive, instead of the result.
# (custom type, attribute) -> read. tests/test_offline_templates.py (translator) ties
# each entry to a handler that answers NoEcho.
NO_ECHO_CUSTOM_READS: dict[tuple[str, str], SourceRead] = {
    # src/lambda/resolve_oidc_client_secret answers GetSecretValue's SecretString
    # for ResourceProperties.SecretArn.
    ("Custom::ResolveSecret", "SecretValue"): SourceRead(
        "aws_secretsmanager_secret_version",
        {"secret_id": "SecretArn"},  # nosec B105 - a property name, not a credential
        "secret_string",  # nosec B105 - a Terraform attribute name, not a credential
    ),
}


def no_echo_reads(cfn_type: str) -> dict[str, SourceRead]:
    """``{attribute: read}`` for a NoEcho custom resource type, else empty."""
    return {a: r for (t, a), r in NO_ECHO_CUSTOM_READS.items() if t == cfn_type}


def echoed_property(res: dict[str, Any], attr: str) -> Any:
    """The property a custom resource's ``attr`` echoes, or None."""
    props = res.get("Properties") or {}
    mode = props.get("Mode")
    prop = ECHOED_CUSTOM_ATTRS.get(
        (str(res.get("Type", "")), mode if isinstance(mode, str) else None, attr)
    )
    if prop is None or prop not in props:
        return None
    return props[prop]


# Resource attributes that are one of the resource's own properties, read back.
# Rendering a STABLE_CUSTOM_OUTPUTS key inlines the property instead of reading
# the attribute, which is unknown whenever the property is.
PASS_THROUGH_ATTRS: dict[tuple[str, str], str] = {
    ("AWS::SSM::Parameter", "Value"): "Value",
}

#: awscc types that Cloud Control cannot update in place as the templates use
#: them, so the module replaces them instead: type -> why. Cloud Control applies
#: an update's patch to the model its read handler returns and validates the
#: result against the registry schema, so a read model holding an object without
#: that object's required keys makes every in-place update fail, whatever the
#: patch says (#2183). Each such resource's settable properties, other than the
#: create-only ones (which replace it anyway), are emitted with
#: ``ignore_changes`` and copied into a ``terraform_data`` the resource is
#: ``replace_triggered_by``, so a change to any of them deletes and recreates the
#: resource, which the create handler accepts.
UPDATED_BY_REPLACEMENT: dict[str, str] = {
    "AWS::Lambda::EventInvokeConfig": (
        "Lambda returns an unset OnSuccess or OnFailure destination as an empty "
        "object, which Cloud Control's update validation refuses (Destination is "
        "required), so an in-place update fails unless both destinations are set"
    ),
}

#: awscc types whose name the translator generates when the template leaves it
#: unset: (CloudFormation name property, IAM's length limit). IAM names are unique
#: per account, so the region joins the hash.
GENERATED_NAMES: dict[str, tuple[str, int]] = {
    "AWS::IAM::ManagedPolicy": ("ManagedPolicyName", 128),
}

AWSCC_REF_ATTR: dict[str, str] = {
    "AWS::ApiGateway::Authorizer": "authorizer_id",
    "AWS::ApiGateway::Deployment": "deployment_id",
    "AWS::ApiGateway::Resource": "resource_id",
    "AWS::ApiGateway::Stage": "stage_name",
    "AWS::Cognito::UserPoolClient": "client_id",
    "AWS::Cognito::UserPoolDomain": "domain",
    "AWS::Cognito::UserPoolGroup": "group_name",
    "AWS::Cognito::UserPoolIdentityProvider": "provider_name",
    "AWS::Cognito::UserPoolResourceServer": "identifier",
    "AWS::Cognito::UserPoolUser": "username",
    "AWS::Glue::Table": "name",
    "AWS::OpenSearchServerless::AccessPolicy": "name",
    "AWS::OpenSearchServerless::SecurityPolicy": "name",
}


# Mixed-case acronyms in parameter names, written as one word before the
# snake_case conversion: otherwise IPv4 reads as I-Pv4 (`i_pv4`) and IdPOIDC as
# Id-POIDC. Applied to variable names only; resource addresses keep hcl.snake.
_ACRONYMS = (
    ("IPv4", "Ipv4"),
    ("IPv6", "Ipv6"),
    ("IdP", "Idp"),
    ("XRay", "Xray"),
    ("MLflow", "Mlflow"),
    ("CloudFront", "Cloudfront"),
)


def deleted_with_deployment(res: dict[str, Any]) -> bool:
    """Whether a retained resource is removed when its deployment is deleted
    (``Metadata: IdpDeleteWithDeployment: true``, :data:`DELETE_WITH_DEPLOYMENT`)."""
    metadata = res.get("Metadata")
    return isinstance(metadata, dict) and metadata.get(DELETE_WITH_DEPLOYMENT) is True


def variable_name(parameter: str) -> str:
    for acronym, word in _ACRONYMS:
        parameter = parameter.replace(acronym, word)
    return hcl.snake(parameter)


class TranslationError(Exception):
    pass


def is_intrinsic(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and len(value) == 1
        and next(iter(value)) in (INTRINSICS)
    )


def may_be_novalue(value: Any) -> bool:
    if value == NO_VALUE:
        return True
    if isinstance(value, dict) and set(value) == {"Fn::If"}:
        _, a, b = value["Fn::If"]
        return may_be_novalue(a) or may_be_novalue(b)
    return False


@dataclass
class Plan:
    logical_id: str
    cfn_type: str
    kind: str  # awscc | aws | custom | module | plugin
    tf_type: str
    name: str
    condition: str | None
    props: dict[str, Any]
    #: The attribute ``Ref`` reads, or for a hand mapping ``(attribute, format)``
    #: when CloudFormation's Ref is a rewrite of one (``%s`` is the attribute).
    ref_attr: Any = "id"
    getatt: Callable[[str], Any] | None = None
    extra_deps: list[str] = field(default_factory=list)
    # True when no Terraform resource has this plan's address (the CloudFormation
    # resource became several); dependants then use ``extra_deps`` only.
    virtual: bool = False

    @property
    def address(self) -> str:
        return f"{self.tf_type}.{self.name}"


@dataclass
class EniRelease:
    """The destroy-time wait between a module's VPC-attached functions and their
    execution roles (``Translator.eni_release``).

    ``functions``: logical ids of the functions that depend on the wait.
    ``guard``: HCL boolean under which at least one of them is in a VPC, so the
    wait sleeps (``"true"`` when one always is). ``holds``: addresses of the
    roles and grants the wait depends on, so a destroy deletes them after it."""

    functions: set[str]
    guard: str
    holds: list[str]


def _disjunction(terms: list[str]) -> str:
    """``terms`` joined with ``||``, each parenthesised when there are several."""
    unique = list(dict.fromkeys(terms))
    return unique[0] if len(unique) == 1 else " || ".join(f"({t})" for t in unique)


def grants_eni_delete(node: Any) -> bool:
    """Whether a policy document (or any part of one) holds an ``Allow``
    statement whose ``Action`` matches ``ec2:DeleteNetworkInterface``, wildcards
    included. ``Fn::If`` branches count: the grant may be conditional."""
    import fnmatch

    if isinstance(node, list):
        return any(grants_eni_delete(x) for x in node)
    if not isinstance(node, dict):
        return False
    if "Action" in node and node.get("Effect", "Allow") == "Allow":
        actions = node["Action"]
        for a in actions if isinstance(actions, list) else [actions]:
            if isinstance(a, str) and fnmatch.fnmatchcase(ENI_DELETE_ACTION, a.lower()):
                return True
    return any(grants_eni_delete(x) for x in node.values())


@dataclass
class Report:
    warnings: list[str] = field(default_factory=list)
    resource_kinds: dict[str, int] = field(default_factory=dict)

    def warn(self, msg: str) -> None:
        self.warnings.append(msg)


#: ``aws`` (the default) sends every type to a hand mapping to hashicorp/aws and
#: fails on a type without one, so the module needs no Cloud Control API.
#: ``hybrid`` sends only ``aws_mappers.HYBRID_TYPES`` (and types awscc lacks) to
#: hashicorp/aws and the rest to awscc, which every release before the aws mode
#: generated; ``awscc`` sends everything awscc supports to awscc. The last two
#: exist for comparison.
MODES = ("aws", "hybrid", "awscc")


class Translator:
    def __init__(
        self,
        template: dict[str, Any],
        schema: AwsccSchema,
        mode: str = "aws",
        aws_mapped: frozenset[str] | None = None,
        survey: bool = False,
        nested_loader: Callable[[str], dict[str, Any]] | None = None,
        renames: dict[str, dict[str, str]] | None = None,
        stack_path: str = "",
        plugin: Plugin | None = None,
    ):
        from . import aws_mappers, mapper_registry

        try:
            # One writer for the Cognito client's OAuth URL lists; see
            # idp_tf.oauth_urls for why Terraform needs this.
            template = oauth_urls.custom_resource_writes_oauth_urls(template)
        except oauth_urls.OAuthUrlsShapeError as e:
            raise TranslationError(f"{oauth_urls.CUSTOM_RESOURCE}: {e}") from e
        self.t = template
        self.schema = schema
        if mode not in MODES:
            raise TranslationError(f"unknown mode {mode!r}; one of {MODES}")
        self.mode = mode
        self.mappers = mapper_registry.all_mappers()
        self.aws_mapped = (
            aws_mapped if aws_mapped is not None else aws_mappers.HYBRID_TYPES
        )
        self.params: dict[str, dict[str, Any]] = template.get("Parameters", {})
        self.param_vars: dict[str, str] = {}
        for p in self.params:
            v = variable_name(p)
            if v in RESERVED_VARS:
                v = "param_" + v
            self.param_vars[p] = v
        self.conditions: dict[str, Any] = template.get("Conditions", {})
        # CloudFormation evaluates these when a stack is submitted; they become
        # plan-time preconditions (see ``_rules``).
        self.rules: dict[str, Any] = template.get("Rules", {}) or {}
        self.mappings: dict[str, Any] = template.get("Mappings", {})
        self.report = Report()
        self.retained: list[str] = []
        # In survey mode every failure is collected instead of raised, so one
        # run lists everything a template needs.
        self.survey = survey
        self.errors: list[str] = []
        self.nested_loader = nested_loader
        #: A deployer's plug-in (``idp_tf.plugin``): every type it claims becomes
        #: the module block it returns. ``None`` translates exactly as before.
        self.plugin = plugin
        #: Logical id -> (the plug-in's call, the resources its inputs reference);
        #: filled on first use, so a reference resolves before its target renders.
        self._plugin_calls: dict[str, tuple[ModuleCall, set[str]]] = {}
        self._plugin_busy: set[str] = set()
        #: Nested-stack path of logical ids; "" for the root.
        self.stack_path = ""
        self.children: dict[str, Translator] = {}
        # Parameters a condition reads. Across a module boundary their values
        # can be resource attributes, unknown until apply, while count must be
        # known at plan; see emit_module and COND_SUFFIX.
        self.cond_params: set[str] = set()
        self._collect_cond_params(self.conditions)
        # The subset of cond_params every condition reads only through an
        # emptiness test; the parent may pass those a plan-known stand-in.
        self.emptiness_only_params = self._emptiness_only_params()
        self._in_conditions = False
        self._opaque = False
        # True while rendering a STABLE_CUSTOM_OUTPUTS replacement key.
        self._stable = False
        # The rename table (moved.load_renames) and this template's nested-stack
        # path from the main template, which name a custom resource in a
        # replacement key by its logical id before any rename (_stable_name).
        self.renames = renames or {}
        self.stack_path = stack_path
        # Only the root reads the pseudo-parameters from data sources. A data
        # source inside a module that has depends_on is deferred to apply, which
        # would make every condition reading it unknown at plan time.
        self.is_root = True
        self.parent: Translator | None = None
        #: ``DependsOn`` edges left out so the bridge can use the key
        #: (``Translator._bridge_usable``); filled in by ``render``.
        self.bridge_dropped_deps: set[tuple[str, str]] = set()
        # Off for unit tests on fragments; the CLI turns it on for a real tree.
        self.directory_readers = False
        # The root's stack_name length limit (EXTENSION_STACK_NAME_MAX_LENGTH for
        # an extension module).
        self.stack_name_max_length = STACK_NAME_MAX_LENGTH
        # A feature-platform extension module (``--extension``), set by the CLI on
        # the root. Its bridge bucket logs to the host's logging bucket when the
        # installer passes it (``bridge_access_log_optional``).
        self.extension = False
        # Parameter Store references read as data sources: rendered parameter
        # name (HCL) -> data source label. Filled while rendering.
        self.ssm_parameters: dict[str, str] = {}
        # The same, by the reference's name as written: raw name -> labels.
        self.ssm_labels: dict[str, set[str]] = {}
        # True while writing the resource directory, which keeps CloudFormation's
        # Ref semantics exactly.
        self._directory_mode = False
        # Set when an inline function imports CloudFormation's cfnresponse.
        self.needs_cfnresponse = False
        # Scanner suppressions of the source template by logical id, set by
        # suppressions.attach; the carried ones are written into each resource.
        self.suppressions: dict[str, list[Any]] = {}
        self.plans: dict[str, Plan] = {}
        self._refs: set[str] = set()
        self._current: str = ""
        self._plan_all()

    # ------------------------------------------------------------------ plan
    def _plan_all(self) -> None:
        for lid, res in self.t.get("Resources", {}).items():
            unknown = set(res) - RESOURCE_KEYS
            if unknown:
                raise TranslationError(f"{lid}: unsupported resource keys {unknown}")
            rtype = res["Type"]
            cond = res.get("Condition")
            props = res.get("Properties", {}) or {}
            name = hcl.snake(lid)
            if rtype.startswith(CUSTOM_TYPES):
                plan = Plan(
                    lid, rtype, "custom", "aws_lambda_invocation", name, cond, props
                )
            elif rtype == "AWS::CloudFormation::Stack":
                plan = Plan(lid, rtype, "module", "module", name, cond, props)
                self._plan_module(plan)
            elif self.plugin is not None and rtype in self.plugin.claims:
                plan = Plan(lid, rtype, "plugin", "module", name, cond, props)
                refusal = self.plugin_refusal(plan)
                if refusal is not None:
                    msg = f"{lid}: {rtype} is claimed by plug-in {self.plugin.name}, {refusal}"
                    if not self.survey:
                        raise TranslationError(msg)
                    self.errors.append(msg)
                    continue
                # As for a nested stack: a reference to one output waits only for
                # what feeds it, while CloudFormation's dependant waits for the
                # whole resource (a bucket's encryption and public access block
                # included), so a dependant waits for the whole module.
                plan.extra_deps.append(plan.address)
            elif (
                self.mode == "aws"
                or (self.mode == "hybrid" and rtype in self.aws_mapped)
                or not self.schema.has(rtype)
            ):
                mapper = self.mappers.get(rtype)
                if mapper is None:
                    msg = (
                        f"{lid}: {rtype} has no hashicorp/aws mapping and is not in "
                        "the vendored awscc schema. Add a mapping in aws_mappers, or "
                        "run terraform/translator/scripts/refresh_awscc_schema.py "
                        "if awscc supports it"
                    )
                    if not self.survey:
                        raise TranslationError(msg)
                    self.errors.append(msg)
                    continue
                plan = Plan(lid, rtype, "aws", mapper.tf_type, name, cond, props)
                plan.ref_attr = mapper.ref_attr
                plan.getatt = mapper.getatt
            else:
                plan = Plan(
                    lid, rtype, "awscc", awscc_type_name(rtype), name, cond, props
                )
                plan.ref_attr = AWSCC_REF_ATTR.get(rtype, "id")
            self.plans[lid] = plan
            self.report.resource_kinds[plan.kind] = (
                self.report.resource_kinds.get(plan.kind, 0) + 1
            )
            policy = res.get("DeletionPolicy")
            if (
                policy
                and policy.lower() != "delete"
                and not deleted_with_deployment(res)
            ):
                # Terraform has no DeletionPolicy. `idp-cli delete --terraform`
                # removes these from state before destroying, so they are left
                # in place as CloudFormation leaves them.
                self.retained.append(lid)
        for plan in self.plans.values():
            if plan.kind == "aws":
                self.mappers[plan.cfn_type].plan(self, plan)
        # Assets (zips) the module ships, written by the CLI: relative path -> bytes.
        self.assets: dict[str, bytes] = {}

    def _collect_cond_params(self, node: Any) -> None:
        if isinstance(node, dict):
            if set(node) == {"Ref"} and node["Ref"] in self.params:
                self.cond_params.add(node["Ref"])
            for v in node.values():
                self._collect_cond_params(v)
        elif isinstance(node, list):
            for v in node:
                self._collect_cond_params(v)

    def _emptiness_only_params(self) -> set[str]:
        """Parameters whose every read in Conditions is ``Fn::Equals`` against
        ``""``, in either operand order (``!Not`` of one is the same read).

        A list-typed parameter is never one: its condition value is a join or a
        select, not the parameter compared with ``""``.
        """
        tested: set[str] = set()
        other: set[str] = set()

        def walk(node: Any) -> None:
            if isinstance(node, dict):
                if self._is_param_ref(node):
                    other.add(node["Ref"])
                    return
                operand = _emptiness_operand(node)
                if operand is not None and self._is_param_ref(operand):
                    tested.add(operand["Ref"])
                    return
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for v in node:
                    walk(v)

        walk(self.conditions)
        return {p for p in tested - other if not self._is_list_param(p)}

    def _is_param_ref(self, node: Any) -> bool:
        return (
            isinstance(node, dict)
            and set(node) == {"Ref"}
            and node["Ref"] in self.params
        )

    def _is_list_param(self, name: str) -> bool:
        ptype = str(self.params.get(name, {}).get("Type", "String"))
        return ptype.startswith("List<") or ptype == "CommaDelimitedList"

    def _rule_guarantees_present(self, param: str, true_conditions: set[str]) -> bool:
        """Whether a template Rule refuses ``param`` being empty whenever every
        condition in ``true_conditions`` holds.

        A rule counts when one of its assertions is exactly ``!Not [!Equals
        [!Ref param, ""]]`` and it has no RuleCondition, or its RuleCondition is
        the definition of one of ``true_conditions``. ``_rules`` refuses the
        plan otherwise, so a value that reaches the resources is not empty.
        """
        definitions = [self.conditions[c] for c in true_conditions]
        for spec in self.rules.values():
            asserted = False
            for a in spec.get("Assertions") or []:
                inner = a.get("Assert")
                if isinstance(inner, dict) and set(inner) == {"Fn::Not"}:
                    operand = _emptiness_operand(inner["Fn::Not"][0])
                    if operand == {"Ref": param}:
                        asserted = True
            if not asserted:
                continue
            if "RuleCondition" not in spec or spec["RuleCondition"] in definitions:
                return True
        return False

    def _rule_backed_stand_in(self, value: Any) -> str:
        """The ``__cond`` input for a nested parameter whose conditions only test
        emptiness: empty exactly when ``value`` is, and plan-known where one of
        this template's Rules fixes that.

        ``Fn::If`` keeps its condition and takes each branch through the same
        rule, knowing the condition is true in the first. A ``Ref`` to a
        parameter a Rule guarantees is not empty under the conditions known to
        hold becomes PRESENT_VALUE_STAND_IN. Anything else renders as every
        other ``__cond`` input does, so a value with no such guarantee gives the
        input it always did.
        """

        def known(v: Any, holding: frozenset[str]) -> str:
            if isinstance(v, dict) and set(v) == {"Fn::If"}:
                cond, a, b = v["Fn::If"]
                return (
                    f"({self.cond_ref(cond)} ? {known(a, holding | {cond})} : "
                    f"{known(b, holding)})"
                )
            if self._is_param_ref(v) and self._rule_guarantees_present(
                v["Ref"], set(holding)
            ):
                return hcl.string(PRESENT_VALUE_STAND_IN)
            self._opaque = True
            try:
                return self.expr(v)
            finally:
                self._opaque = False

        return known(value, frozenset())

    def _plan_module(self, plan: Plan) -> None:
        if self.nested_loader is None:
            raise TranslationError(
                f"{plan.logical_id}: nested stack needs a template loader"
            )
        url = plan.props["TemplateURL"]
        if not isinstance(url, str):
            raise TranslationError(f"{plan.logical_id}: TemplateURL must be literal")
        child = Translator(
            self.nested_loader(url),
            self.schema,
            mode=self.mode,
            aws_mapped=self.aws_mapped,
            survey=self.survey,
            nested_loader=self.nested_loader,
            renames=self.renames,
            stack_path=(
                f"{self.stack_path}/{plan.logical_id}"
                if self.stack_path
                else plan.logical_id
            ),
            plugin=self.plugin,
        )
        child.is_root = False
        child.parent = self
        child.stack_path = (
            f"{self.stack_path}/{plan.logical_id}"
            if self.stack_path
            else plan.logical_id
        )
        self.children[plan.name] = child
        # CloudFormation makes anything that references a nested stack wait for
        # the whole stack. A reference to one module output waits only for what
        # feeds that output, and for nothing when the output is computed from
        # the stack name, so depend on the whole module instead.
        plan.extra_deps.append(plan.address)
        if self.survey:
            self.errors.extend(f"{plan.logical_id}/{e}" for e in child.errors)

    # ----------------------------------------------------------- references
    def _stable_name(self, name: str) -> str:
        """The logical id a replacement key names custom resource ``name`` by:
        the one it had before every rename in the table, so a rename leaves the
        key, and the resource the key guards, unchanged."""
        ident = f"{self.stack_path}/{name}" if self.stack_path else name
        return moved.original_identity(ident, self.renames).split("/")[-1]

    def cond_ref(self, name: str) -> str:
        if name not in self.conditions:
            raise TranslationError(f"unknown condition {name}")
        return "local.c_" + hcl.snake(name)

    def _wrap(self, plan: Plan, attr_expr: str) -> str:
        self._refs.add(plan.logical_id)
        if plan.condition:
            return f"one({plan.address}[*].{attr_expr})"
        return f"{plan.address}.{attr_expr}"

    def ref(self, name: str) -> str:
        pseudo = {
            "AWS::Region": "local.pseudo.region",
            "AWS::AccountId": "local.pseudo.account_id",
            "AWS::Partition": "local.pseudo.partition",
            "AWS::URLSuffix": "local.pseudo.dns_suffix",
            "AWS::StackName": f"var.{STACK_NAME_VAR}",
            "AWS::NoValue": "null",
        }
        if name in pseudo:
            return pseudo[name]
        if name == DIRECTORY_PSEUDO:
            return f'"s3://${{aws_s3_bucket.cfn_bridge.id}}/{DIRECTORY_KEY}"'
        if name == "AWS::StackId":
            return (
                '"arn:${local.pseudo.partition}:cloudformation:'
                "${local.pseudo.region}:"
                "${local.pseudo.account_id}:stack/"
                f'${{var.{STACK_NAME_VAR}}}/terraform"'
            )
        if name in self.param_vars:
            var = "var." + self.param_vars[name]
            if self._in_conditions and name in self.cond_params:
                cvar = var + COND_SUFFIX
                return f"({cvar} != null ? {cvar} : {var})"
            return var
        plan = self.plans.get(name)
        if self._opaque and plan is not None:
            return hcl.string(f"opaque-{name}")
        if plan is None:
            raise TranslationError(f"{self._current}: Ref to unknown name {name}")
        if plan.kind == "custom" and self._stable:
            return hcl.string(f"custom-resource:{self._stable_name(name)}")
        if plan.kind == "custom":
            self._refs.add(name)
            inner = f"jsondecode({plan.address}{'[0]' if plan.condition else ''}"
            return inner + ".result).PhysicalResourceId"
        if plan.kind == "plugin":
            call = self.plugin_call(plan)
            if call.ref is None:
                raise TranslationError(
                    f"{self._current}: Ref {name}, but plug-in "
                    f"{self.plugin.name if self.plugin else ''} names no output "
                    "for it (ModuleCall.ref)"
                )
            return self._wrap(plan, call.ref)
        if plan.kind == "aws":
            # A Ref that is no single attribute of the aws resource (CloudFormation
            # joins several, as WAFv2's name|id|scope): the mapper renders it.
            ref_expr = getattr(self.mappers[plan.cfn_type], "ref_expr", None)
            if callable(ref_expr):
                return str(ref_expr(self, plan))
            if isinstance(plan.ref_attr, tuple):
                # (attribute, format), as a mapper's GetAtt may give.
                attr, fmt = plan.ref_attr
                return fmt % self._wrap(plan, attr)
        return self._wrap(plan, plan.ref_attr)

    def getatt(self, name: str, attr: str) -> str:
        plan = self.plans.get(name)
        if plan is not None and plan.kind == "custom":
            # Before the opaque form: the echoed property is known at plan.
            echoed = echoed_property(self.t["Resources"][name], attr)
            if echoed is not None:
                return self.expr(echoed)
        if self._opaque and plan is not None:
            return hcl.string(f"opaque-{name}-{attr}")
        if plan is None:
            raise TranslationError(f"{self._current}: GetAtt on unknown {name}")
        if plan.kind == "custom" and self._stable:
            return hcl.string(f"custom-resource:{self._stable_name(name)}.{attr}")
        if plan.kind == "custom" and no_echo_reads(plan.cfn_type):
            read = no_echo_reads(plan.cfn_type).get(attr)
            if read is None:
                raise TranslationError(
                    f"{self._current}: GetAtt {name}.{attr}: {plan.cfn_type} answers "
                    "NoEcho, so the bridge returns none of its Data, and "
                    "NO_ECHO_CUSTOM_READS says how to read no other attribute"
                )
            self._refs.add(name)
            address = f"data.{read.tf_type}.{plan.name}_value"
            if plan.condition:
                return f"one({address}[*].{read.attribute})"
            return f"{address}.{read.attribute}"
        if plan.kind == "custom":
            self._refs.add(name)
            idx = "[0]" if plan.condition else ""
            return f"jsondecode({plan.address}{idx}.result).Data.{attr}"
        if plan.kind == "module":
            if not attr.startswith("Outputs."):
                raise TranslationError(f"{self._current}: GetAtt {name}.{attr}")
            out = attr[len("Outputs.") :]
            if out not in self.children[plan.name].t.get("Outputs", {}):
                raise TranslationError(
                    f"{self._current}: nested stack {name} has no output {out}"
                )
            return self._wrap(plan, out)
        if plan.kind == "plugin":
            call = self.plugin_call(plan)
            out = call.attributes.get(attr)
            if out is None:
                raise TranslationError(
                    f"{self._current}: GetAtt {name}.{attr}, but plug-in "
                    f"{self.plugin.name if self.plugin else ''} names no output "
                    f"for {attr} (ModuleCall.attributes)"
                )
            return self._wrap(plan, out)
        if (
            plan.kind == "awscc"
            and attr == BARE_ARN_ATTR
            and plan.cfn_type == "AWS::Logs::LogGroup"
        ):
            # Under --mode awscc a log group is awscc_logs_log_group, whose arn
            # is Cloud Control's, CloudFormation's form; the bare ARN is that
            # value without its ":*".
            return f'trimsuffix({self.getatt(name, "Arn")}, ":*")'
        passed = PASS_THROUGH_ATTRS.get((plan.cfn_type, attr))
        if self._stable and passed is not None and passed in plan.props:
            return self.expr(plan.props[passed])
        if plan.kind == "aws":
            assert plan.getatt is not None
            got = plan.getatt(attr)
            if isinstance(got, tuple):
                tf_attr, fmt = got
                return fmt % self._wrap(plan, tf_attr)
            return self._wrap(plan, got)
        hint = self.schema.hint(plan.cfn_type)
        parts = []
        for piece in attr.split("."):
            found = hint.attr(piece)
            if found is None:
                raise TranslationError(
                    f"{self._current}: {plan.cfn_type} has no awscc attribute "
                    f"for GetAtt {attr}"
                )
            parts.append(found[0])
            hint = found[1]
        return self._wrap(plan, ".".join(parts))

    # ---------------------------------------------------------- expressions
    def expr(self, v: Any, hint: Hint = ANY, json_ctx: bool = False) -> str:
        if is_intrinsic(v):
            return self._intrinsic(v, hint, json_ctx)
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, (int, float)):
            return repr(v)
        if v is None:
            return "null"
        if isinstance(v, str) and DYNAMIC_REFERENCE in v:
            return self._dynamic_reference(v, hcl.string)
        if isinstance(v, str):
            if hint.kind == "str" and not json_ctx and v.lstrip()[:1] in ("{", "["):
                # A JSON document written as text. awscc compares the stored
                # string byte for byte, and services return it minified in the
                # original key order (ECR does), so send exactly that. Not
                # jsonencode(): it sorts keys, which never matches.
                try:
                    parsed = json.loads(v)
                except ValueError:
                    return hcl.string(v)
                return hcl.string(json.dumps(parsed, separators=(",", ":")))
            return hcl.string(v)
        if isinstance(v, list):
            if hint.kind == "str" and not json_ctx:
                # awscc types some polymorphic properties (DynamoDB KeySchema)
                # as a JSON string.
                return "jsonencode(" + self.expr(v, ANY, json_ctx=True) + ")"
            el = hint.el if hint.kind in ("list", "set") and hint.el else ANY
            return self._list(v, el, json_ctx)
        if isinstance(v, dict):
            if hint.kind == "str" and not json_ctx:
                return "jsonencode(" + self.expr(v, ANY, json_ctx=True) + ")"
            if hint.kind == "obj" and not json_ctx:
                return self._schema_obj(v, hint)
            el = hint.el if hint.kind == "map" and hint.el else ANY
            return self._map(v, el, json_ctx)
        raise TranslationError(f"{self._current}: cannot render {v!r}")

    def _list(self, items: list[Any], el: Hint, json_ctx: bool) -> str:
        if (
            el.kind == "str"
            and not json_ctx
            and any(isinstance(i, (dict, list)) and not is_intrinsic(i) for i in items)
        ):
            return "jsonencode(" + self.expr(items, ANY, json_ctx=True) + ")"
        if not any(may_be_novalue(i) for i in items):
            return hcl.lst([self.expr(i, el, json_ctx) for i in items])
        parts = []
        for i in items:
            if may_be_novalue(i):
                parts.append(self._optional_list_item(i, el, json_ctx))
            else:
                parts.append(hcl.lst([self.expr(i, el, json_ctx)]))
        return "concat(" + ", ".join(parts) + ")"

    def _optional_list_item(self, v: Any, el: Hint, json_ctx: bool) -> str:
        if v == NO_VALUE:
            return "[]"
        cond, a, b = v["Fn::If"]
        ta = (
            self._optional_list_item(a, el, json_ctx)
            if may_be_novalue(a)
            else (hcl.lst([self.expr(a, el, json_ctx)]))
        )
        tb = (
            self._optional_list_item(b, el, json_ctx)
            if may_be_novalue(b)
            else (hcl.lst([self.expr(b, el, json_ctx)]))
        )
        return f"({self.cond_ref(cond)} ? {ta} : {tb})"

    def _map(self, d: dict[str, Any], el: Hint, json_ctx: bool) -> str:
        fixed = [
            (k, self.expr(x, el, json_ctx))
            for k, x in d.items()
            if not (may_be_novalue(x))
        ]
        optional = [(k, x) for k, x in d.items() if may_be_novalue(x)]
        base = hcl.obj(fixed, quote_keys=True)
        if not optional:
            return base
        parts = [base]
        for k, x in optional:
            parts.append(self._optional_entry(k, x, el, json_ctx))
        return "merge(" + ", ".join(parts) + ")"

    def _optional_entry(self, k: str, v: Any, el: Hint, json_ctx: bool) -> str:
        if v == NO_VALUE:
            return "{}"
        cond, a, b = v["Fn::If"]

        def side(x: Any) -> str:
            if may_be_novalue(x):
                return self._optional_entry(k, x, el, json_ctx)
            return hcl.obj([(k, self.expr(x, el, json_ctx))], quote_keys=True)

        return f"({self.cond_ref(cond)} ? {side(a)} : {side(b)})"

    def _schema_obj(self, d: dict[str, Any], hint: Hint) -> str:
        items = []
        for k, x in d.items():
            found = hint.attr(k)
            if found is None:
                raise TranslationError(
                    f"{self._current}: no awscc attribute for property {k!r}"
                )
            tf_name, child = found
            items.append((tf_name, self.expr(x, child)))
        return hcl.obj(items)

    def _intrinsic(self, v: dict[str, Any], hint: Hint, json_ctx: bool) -> str:
        fn, arg = next(iter(v.items()))
        if fn == "Ref":
            return self.ref(arg)
        if fn == "Condition":
            return self.cond_ref(arg)
        if fn == "Fn::GetAtt":
            if isinstance(arg, str):
                name, attr = arg.split(".", 1)
            else:
                name, attr = arg
            return self.getatt(name, attr)
        if fn == "Fn::If":
            cond, a, b = arg
            return (
                f"({self.cond_ref(cond)} ? {self.expr(a, hint, json_ctx)} : "
                f"{self.expr(b, hint, json_ctx)})"
            )
        if fn == "Fn::Sub":
            return self._sub(arg)
        if fn == "Fn::Join":
            delim, items = arg
            return f"join({hcl.string(delim)}, {self.expr(items, ANY, json_ctx)})"
        if fn == "Fn::Select":
            idx, items = arg
            return f"element({self.expr(items, ANY, json_ctx)}, {self.expr(idx)})"
        if fn == "Fn::Split":
            delim, src = arg
            return f"split({hcl.string(delim)}, {self.expr(src)})"
        if fn == "Fn::Equals":
            a, b = arg
            literal = (str, int, float, bool)
            if isinstance(a, literal) and isinstance(b, literal):
                # Two literals compare at translation time. checkov evaluates
                # `tostring("true") == tostring("true")` as false and leaves out
                # every resource counted on it, so a constant is also what keeps
                # those resources scanned (idp_tf.oauth_urls.ALWAYS).
                def text(x: Any) -> str:
                    return str(x).lower() if isinstance(x, bool) else str(x)

                return "true" if text(a) == text(b) else "false"
            return f"(tostring({self.expr(a)}) == tostring({self.expr(b)}))"
        if fn == "Fn::Not":
            return f"!({self.expr(arg[0])})"
        if fn in ("Fn::And", "Fn::Or"):
            op = " && " if fn == "Fn::And" else " || "
            return "(" + op.join(self.expr(x) for x in arg) + ")"
        if fn == "Fn::FindInMap":
            m, k1, k2 = arg
            return f"local.mappings[{hcl.string(m)}][{self.expr(k1)}][{self.expr(k2)}]"
        if fn == "Fn::Base64":
            return f"base64encode({self.expr(arg)})"
        raise TranslationError(f"{self._current}: unsupported intrinsic {fn}")

    def _sub(self, arg: Any) -> str:
        if isinstance(arg, list):
            text, variables = arg
        else:
            text, variables = arg, {}
        if isinstance(text, str) and DYNAMIC_REFERENCE in text:
            return self._dynamic_reference(
                text, lambda name: self._sub([name, variables])
            )
        out = []
        pos = 0
        for m in re.finditer(r"\$\{([^}]*)\}", text):
            out.append(hcl.escape_template(text[pos : m.start()]))
            name = m.group(1).strip()
            if name.startswith("!"):
                out.append(hcl.escape_template("${" + name[1:] + "}"))
            elif name in variables:
                out.append("${" + self.expr(variables[name]) + "}")
            elif "." in name and not name.startswith("AWS::"):
                res, attr = name.split(".", 1)
                out.append("${" + self.getatt(res, attr) + "}")
            else:
                out.append("${" + self.ref(name) + "}")
            pos = m.end()
        out.append(hcl.escape_template(text[pos:]))
        return '"' + "".join(out) + '"'

    def _dynamic_reference(self, text: str, render_name: Callable[[str], str]) -> str:
        """A value holding ``{{resolve:...}}``: a whole-value Parameter Store
        reference becomes an ``aws_ssm_parameter`` data source; anything else is
        refused, because Terraform would send the reference to AWS as text."""
        m = SSM_REFERENCE.match(text)
        if m is None or ":" in m.group("name").rsplit("/", 1)[-1]:
            raise TranslationError(
                f"{self._current}: unsupported dynamic reference {text!r}; only a "
                "whole value that is one {{resolve:ssm:<name>}} with no version is "
                "translated"
            )
        return self.ssm_parameter(render_name(m.group("name")), m.group("name"))

    def ssm_parameter(self, name_hcl: str, raw: str) -> str:
        """The ``insecure_value`` of the data source reading the String parameter
        ``name_hcl`` (an HCL string expression), declared once per name.

        ``insecure_value`` rather than ``value``: the provider marks ``value``
        sensitive for every parameter type, which would hide host values that are
        not secret from every plan and make an output reading one fail. A
        ``SecureString`` parameter is refused by the provider for
        ``insecure_value``, which is the right answer for a dynamic reference
        CloudFormation writes as ``ssm`` rather than ``ssm-secure``."""
        label = self.ssm_parameters.get(name_hcl)
        if label is None:
            stem = hcl.snake(re.sub(r"\$\{[^}]*\}", "", raw).strip("/")) or "value"
            label = f"ssm_{re.sub(r'_+', '_', stem).strip('_')}"
            taken = set(self.ssm_parameters.values())
            base, n = label, 2
            while label in taken:
                label, n = f"{base}_{n}", n + 1
            self.ssm_parameters[name_hcl] = label
        self.ssm_labels.setdefault(raw, set()).add(label)
        return f"data.aws_ssm_parameter.{label}.insecure_value"

    def _ssm_data_sources(self) -> str:
        return "".join(
            hcl.block(f'data "aws_ssm_parameter" "{label}"', [f"name = {name}"])
            for name, label in sorted(self.ssm_parameters.items(), key=lambda x: x[1])
        )

    # -------------------------------------------------------------- emitting
    def begin(self, lid: str) -> None:
        self._current = lid
        self._refs = set()

    def depends_on(self, plan: Plan, res: dict[str, Any]) -> list[str]:
        deps = res.get("DependsOn", [])
        if isinstance(deps, str):
            deps = [deps]
        addrs: list[str] = []
        release = self.eni_release()
        if release is not None and plan.logical_id in release.functions:
            addrs.append(f"time_sleep.{ENI_RELEASE_SLEEP}")
        for d in deps:
            if (plan.logical_id, d) in self.bridge_dropped_deps:
                continue
            target = self.plans[d]
            if not target.virtual:
                addrs.append(target.address)
            addrs.extend(target.extra_deps)
        for r in sorted(self._refs):
            if r != plan.logical_id:
                addrs.extend(self.plans[r].extra_deps)
        seen: list[str] = []
        for a in addrs:
            if a not in seen:
                seen.append(a)
        return seen

    def meta_lines(
        self, plan: Plan, res: dict[str, Any], extra_deps: list[str] | None = None
    ) -> tuple[list, list]:
        head = []
        if plan.condition:
            head.append(f"count = {self.cond_ref(plan.condition)} ? 1 : 0")
        tail = []
        deps = list(extra_deps or []) + self.depends_on(plan, res)
        if deps:
            tail.append("depends_on = " + hcl.lst(deps))
        return head, tail

    def emit_awscc(self, plan: Plan, res: dict[str, Any]) -> str:
        hint = self.schema.hint(plan.cfn_type)
        try:
            tag_attr = self.schema.tag_attribute(plan.cfn_type)
        except ValueError as exc:
            raise TranslationError(f"{plan.logical_id}: {exc}") from exc
        tags_merged = False
        lines = []
        rendered_props: dict[str, tuple[str, str]] = {}
        for k, x in plan.props.items():
            found = hint.attr(k)
            if found is None:
                raise TranslationError(
                    f"{plan.logical_id}: {plan.cfn_type} property {k!r} has no "
                    f"awscc attribute in {plan.tf_type}"
                )
            tf_name, child = found
            fixup = AWSCC_PROPERTY_FIXUPS.get((plan.cfn_type, k))
            if fixup == "role_name":
                x = self._role_name(x)
            if fixup == "drop_empty_templates":
                x = _drop_empty_templates(x)
            if fixup == "bare_log_group_arn":
                x = self._bare_log_group_arn(x)
            rendered = self.expr(x, child)
            if fixup == "distinct":
                rendered = f"try(distinct({rendered}), {rendered})"
            if tag_attr and tf_name == tag_attr[0]:
                rendered = self._merge_tags(plan, x, rendered, tag_attr[1])
                tags_merged = True
            lines.append(f"{tf_name} = {rendered}")
            rendered_props[k] = (tf_name, rendered)
        if tag_attr and not tags_merged:
            lines.append(f"{tag_attr[0]} = {_module_tags(tag_attr[1])}")
        head, tail = self.meta_lines(plan, res)
        state_owned: list[str] = []
        comments: list[str] = []
        if tag_attr and tags_are_create_only(plan.cfn_type, tag_attr[0]):
            # The registry makes this type's tags create-only, so a change to
            # the module's tags would replace the resource. They are applied
            # when it is created, as a tag-on-create policy needs, and kept.
            state_owned.append(tag_attr[0])
            comments.append(
                f"# {tag_attr[0]}: create-only for {plan.cfn_type}; set when the "
                "resource is created and not changed afterwards"
            )
        generated = GENERATED_NAMES.get(plan.cfn_type)
        if generated and generated[0] not in plan.props:
            # Cloud Control names an unnamed resource of this type with no stack
            # prefix, and a deploying role scoped the usual way may create only
            # names under the prefix. So the name is generated the way an unnamed
            # role's is, <stack>-<LogicalId>-<hash>, and kept for the resource's
            # lifetime as CloudFormation keeps the name it generated.
            from .aws_mappers import default_name

            cfn_prop, limit = generated
            tf_name = hint.attr(cfn_prop)[0]  # type: ignore[index]
            lines.insert(
                0,
                f"{tf_name} = {default_name(plan.logical_id, limit, global_name=True)}",
            )
            state_owned.append(tf_name)
        triggers: list[str] = []
        keys: list[str] = []
        override = LIFECYCLE_OVERRIDES.get((plan.cfn_type, plan.logical_id))
        if override:
            attrs, reason = override
            state_owned.extend(attrs)
            comments.append(f"# {reason}")
        for k, x in plan.props.items():
            reason = STABLE_CUSTOM_OUTPUTS.get((plan.cfn_type, plan.logical_id, k))
            if reason is None:
                continue
            tf_name = hint.attr(k)[0]  # type: ignore[index] - checked above
            key_name = f"{plan.name}_{tf_name}_key"
            self._stable = True
            try:
                key_value = self.expr(x, ANY, json_ctx=True)
            finally:
                self._stable = False
            keys.append(
                hcl.block(
                    f'resource "terraform_data" "{key_name}"',
                    head + [f"input = {key_value}"],
                )
            )
            state_owned.append(tf_name)
            idx = "[count.index]" if plan.condition else ""
            triggers.append(f"terraform_data.{key_name}{idx}")
            comments.append(f"# {tf_name}: {reason}")
        reason = UPDATED_BY_REPLACEMENT.get(plan.cfn_type)
        if reason is not None:
            fixed = {p[0] for p in create_only.paths(plan.cfn_type)}
            settings = [
                (tf_name, rendered)
                for k, (tf_name, rendered) in rendered_props.items()
                if k not in fixed and tf_name not in state_owned
            ]
            if settings:
                key_name = f"{plan.name}_settings_key"
                keys.append(
                    hcl.block(
                        f'resource "terraform_data" "{key_name}"',
                        head + [f"input = {hcl.obj(settings)}"],
                    )
                )
                state_owned.extend(tf_name for tf_name, _ in settings)
                idx = "[count.index]" if plan.condition else ""
                triggers.append(f"terraform_data.{key_name}{idx}")
                comments.append(
                    f"# {', '.join(t for t, _ in settings)}: changed by replacement, "
                    f"not in place: {reason}"
                )
        if state_owned:
            body = [f"ignore_changes = [{', '.join(state_owned)}]"]
            if triggers:
                body.append(f"replace_triggered_by = [{', '.join(triggers)}]")
            tail = tail + comments + [hcl.block("lifecycle", body).rstrip()]
        return "".join(keys) + hcl.block(
            f'resource "{plan.tf_type}" "{plan.name}"', head + lines + tail
        )

    def _merge_tags(self, plan: Plan, value: Any, rendered: str, shape: str) -> str:
        """The template's own tags on a resource, ``rendered``, with the
        module's merged in. A key the template sets keeps the template's value.
        With ``var.tags`` empty the expression's value is ``rendered``'s."""
        if shape == "map":
            return f"merge(var.{TAGS_VAR}, {rendered})"
        if shape == "json":
            return f"jsonencode(merge(var.{TAGS_VAR}, jsondecode({rendered})))"
        keys: list[str] = []
        for item in value if isinstance(value, list) else [value]:
            found = _literal_tag_keys(item)
            if found is None:
                raise TranslationError(
                    f"{plan.logical_id}: {plan.cfn_type} tags must be a list of "
                    "entries with a literal Key (or a Fn::If between such entries "
                    "and AWS::NoValue) for the module's tags to be merged in"
                )
            keys.extend(hcl.string(k) for k in found if hcl.string(k) not in keys)
        return (
            f"concat([for k, v in var.{TAGS_VAR} : {{ key = k, value = v }} "
            f"if !contains({hcl.lst(keys)}, k)], {rendered})"
        )

    def _role_name(self, v: Any) -> Any:
        if isinstance(v, dict) and set(v) == {"Fn::GetAtt"}:
            arg = v["Fn::GetAtt"]
            name, attr = arg.split(".", 1) if isinstance(arg, str) else arg
            target = self.plans.get(name)
            if attr == "Arn" and target and target.cfn_type == "AWS::IAM::Role":
                return {"Ref": name}
        return v

    def _bare_log_group_arn(self, v: Any) -> Any:
        """``v`` with every ``DestinationArn: GetAtt <LogGroup>.Arn`` in it, at any
        depth (an ``Fn::If`` branch included), naming the log group's ARN without
        CloudFormation's ``:*``. Any other destination, a Firehose stream's or a
        literal, is left as written."""
        if isinstance(v, list):
            return [self._bare_log_group_arn(x) for x in v]
        if not isinstance(v, dict):
            return v
        out = {}
        for k, x in v.items():
            if (
                k == "DestinationArn"
                and isinstance(x, dict)
                and set(x) == {"Fn::GetAtt"}
            ):
                arg = x["Fn::GetAtt"]
                name, attr = arg.split(".", 1) if isinstance(arg, str) else arg
                target = self.plans.get(name)
                if (
                    attr == "Arn"
                    and target is not None
                    and target.cfn_type == "AWS::Logs::LogGroup"
                ):
                    out[k] = {"Fn::GetAtt": [name, BARE_ARN_ATTR]}
                    continue
            out[k] = self._bare_log_group_arn(x)
        return out

    def emit_custom(self, plan: Plan, res: dict[str, Any]) -> str:
        props = dict(plan.props)
        token = props.pop("ServiceToken", None)
        if token is None:
            raise TranslationError(f"{plan.logical_id}: custom resource without token")
        payload = {
            "ServiceToken": token,
            "ResourceType": plan.cfn_type,
            "LogicalResourceId": plan.logical_id,
            "ResourceProperties": dict(props, ServiceToken=token),
        }
        body = self.expr(payload, ANY, json_ctx=True)
        token_expr = self.expr(token)
        deps_line = f"aws_lambda_permission.{plan.name}_bridge"
        head, tail = self.meta_lines(plan, res, [deps_line])
        _, perm_tail = self.meta_lines(plan, res, ["time_sleep.cfn_bridge_iam"])
        # The handler grants the bridge permission to invoke it, rather than the
        # bridge's own policy listing every handler: that would make the bridge
        # depend on every handler, and some handlers depend on custom resources.
        permission = hcl.block(
            f'resource "aws_lambda_permission" "{plan.name}_bridge"',
            head
            + [
                # A prefix, not a fixed id: when the bridge role is replaced
                # (create_before_destroy), the new permission is created while
                # the old one still holds its statement id, and a fixed id is
                # refused with 409. 100 characters at most, 26 of them Terraform's.
                f'statement_id_prefix = "cfnbridge-{plan.logical_id[:60]}-"',
                'action = "lambda:InvokeFunction"',
                f"function_name = {token_expr}",
                "principal = aws_iam_role.cfn_bridge.arn",
            ]
            + perm_tail,
        )
        lines = [
            "function_name = aws_lambda_function.cfn_bridge.function_name",
            'lifecycle_scope = "CRUD"',
            "input = jsonencode(merge("
            + body
            + f", {{ StackName = var.{STACK_NAME_VAR} }}))",
        ]
        self.custom_tokens.append(token_expr)
        invocation = hcl.block(
            f'resource "aws_lambda_invocation" "{plan.name}"', head + lines + tail
        )
        reads = [
            self.emit_no_echo_read(plan, read, head)
            for _, read in sorted(no_echo_reads(plan.cfn_type).items())
        ]
        return "\n".join([permission, invocation, *reads])

    def emit_no_echo_read(self, plan: Plan, read: SourceRead, head: list[str]) -> str:
        """The data source a GetAtt of a NoEcho custom resource reads
        (:data:`NO_ECHO_CUSTOM_READS`). It waits for the invocation, as anything
        using the attribute waits for the custom resource under CloudFormation."""
        lines = list(head)
        for argument, prop in read.arguments.items():
            if prop not in plan.props:
                raise TranslationError(
                    f"{plan.logical_id}: {plan.cfn_type} without {prop}, which "
                    f"its NoEcho attribute is read from"
                )
            lines.append(f"{argument} = {self.expr(plan.props[prop])}")
        lines.append(f"depends_on = [{plan.address}]")
        return hcl.block(f'data "{read.tf_type}" "{plan.name}_value"', lines)

    # -------------------------------------------------------------- plug-in
    def plugin_refusal(self, plan: Plan) -> str | None:
        """Why a claimed resource cannot be handed to the plug-in, or None.

        Each of these is a declaration the translator applies to the resources
        it writes, and cannot apply to a module it does not write: a
        ``lifecycle`` block (``ignore_changes``, ``replace_triggered_by``) is not
        an argument of a ``module`` block, and the directory readers get an
        inline policy on their role and an environment variable. Refusing is
        what keeps the declaration from being dropped without a word."""
        lid, cfn_type = plan.logical_id, plan.cfn_type
        if (cfn_type, lid) in LIFECYCLE_OVERRIDES:
            return (
                "but LIFECYCLE_OVERRIDES gives it ignore_changes, which a module "
                "block cannot carry"
            )
        if any((t, n) == (cfn_type, lid) for t, n, _ in STABLE_CUSTOM_OUTPUTS):
            return (
                "but STABLE_CUSTOM_OUTPUTS gives it ignore_changes and "
                "replace_triggered_by, which a module block cannot carry"
            )
        if cfn_type in UPDATED_BY_REPLACEMENT:
            return (
                "but UPDATED_BY_REPLACEMENT replaces it through "
                "replace_triggered_by, which a module block cannot carry"
            )
        if lid in TERRAFORM_DIRECTORY_READERS or any(
            self._reader_role(r) == lid for r in TERRAFORM_DIRECTORY_READERS
        ):
            return (
                "but the translator adds the resource-directory variable and read "
                "policy to it (TERRAFORM_DIRECTORY_READERS)"
            )
        return None

    def _reader_role(self, function: str) -> str | None:
        res = self.t.get("Resources", {}).get(function) or {}
        role = (res.get("Properties") or {}).get("Role")
        if isinstance(role, dict) and set(role) == {"Fn::GetAtt"}:
            arg = role["Fn::GetAtt"]
            return arg.split(".")[0] if isinstance(arg, str) else arg[0]
        return None

    def _module_root(self) -> str:
        """Relative path from this module's directory to the tree's root module:
        each nested module is ``modules/<name>/`` below its parent."""
        depth, node = 0, self
        while node.parent is not None:
            depth, node = depth + 1, node.parent
        return "/".join([".."] * (2 * depth)) or "."

    def plugin_call(self, plan: Plan) -> ModuleCall:
        """The plug-in's call for ``plan``, asked for once.

        Called from the resource's own render and from any reference to it,
        whichever comes first. The references its inputs make are recorded
        against the resource, not against whatever was rendering when it was
        first needed."""
        lid = plan.logical_id
        if lid in self._plugin_calls:
            return self._plugin_calls[lid][0]
        assert self.plugin is not None
        if lid in self._plugin_busy:
            raise TranslationError(
                f"{lid}: the plug-in's inputs reference {lid} itself"
            )
        saved = (self._current, self._refs)
        self._plugin_busy.add(lid)
        self.begin(lid)
        try:
            resource = ClaimedResource(
                logical_id=lid,
                cfn_type=plan.cfn_type,
                label=plan.name,
                stack=self.stack_path,
                condition=plan.condition,
                properties=dict(plan.props),
                root=self._module_root(),
                _expr=self.expr,
                _type_of=self._type_of,
            )
            try:
                call = self.plugin.emit(resource)
            except PluginError as exc:
                raise TranslationError(str(exc)) from exc
            refs = set(self._refs)
            self._check_plugin_state(plan, call)
        finally:
            self._plugin_busy.discard(lid)
            self._current, self._refs = saved
        self._plugin_calls[lid] = (call, refs)
        return call

    def _check_plugin_state(self, plan: Plan, call: ModuleCall) -> None:
        """A claimed resource that CloudFormation retains must say what inside its
        module a delete keeps: idp-cli's delete matches exact resource addresses,
        so a module address alone would keep nothing. (The same holds for a
        stateful type and the plan guard; ``safety.stateful_addresses`` checks
        that, where the stateful types are declared.)"""
        assert self.plugin is not None
        where = f"{plan.logical_id} ({plan.cfn_type}), plug-in {self.plugin.name}"
        if plan.logical_id not in self.retained:
            return
        if call.retained is not None and not call.retained:
            # An explicit empty tuple is not "use the default": it would record
            # no retained address, and idp-cli delete --terraform would then
            # empty and destroy what CloudFormation keeps.
            raise TranslationError(
                f"{where}: its DeletionPolicy keeps it, but the call sets "
                "ModuleCall.retained to an empty tuple, so a delete would keep "
                "nothing; name the resources a delete keeps, or leave retained "
                "unset to use .stateful"
            )
        if not (call.retained or call.stateful):
            raise TranslationError(
                f"{where}: its DeletionPolicy keeps it, so the call must name the "
                "resources a delete keeps (ModuleCall.retained or .stateful)"
            )

    def _type_of(self, lid: str) -> str | None:
        res = self.t.get("Resources", {}).get(lid)
        return res.get("Type") if isinstance(res, dict) else None

    def emit_plugin(self, plan: Plan, res: dict[str, Any]) -> str:
        """The module block a plug-in describes, with the translator's own
        ``count`` and ``depends_on``."""
        call = self.plugin_call(plan)
        self._refs |= self._plugin_calls[plan.logical_id][1]
        lines = [f"source = {hcl.string(call.source)}"]
        if call.version is not None:
            lines.append(f"version = {hcl.string(call.version)}")
        lines.extend(f"{name} = {value}" for name, value in call.inputs.items())
        head, tail = self.meta_lines(plan, res)
        return hcl.block(f'module "{plan.name}"', head + lines + tail)

    def plugin_state_addresses(self, plan: Plan, retained: bool) -> list[str]:
        """Addresses, relative to this module, inside a claimed resource's module
        that hold its data (``retained``: that a delete keeps)."""
        call = self.plugin_call(plan)
        inner = call.stateful
        if retained and call.retained is not None:
            inner = call.retained
        return [f"{plan.address}.{a}" for a in inner]

    def emit_module(self, plan: Plan, res: dict[str, Any]) -> str:
        child = self.children[plan.name]
        props = dict(plan.props)
        props.pop("TemplateURL")
        props.pop("TimeoutInMinutes", None)
        params = props.pop("Parameters", {}) or {}
        if props:
            raise TranslationError(
                f"{plan.logical_id}: unsupported nested stack properties {set(props)}"
            )
        lines = [
            f'source = "./modules/{plan.name}"',
            "pseudo = local.pseudo",
            # CloudFormation names a nested stack <parent>-<LogicalId>-<random>.
            f'{STACK_NAME_VAR} = "${{var.{STACK_NAME_VAR}}}-{plan.logical_id}"',
            f"{BRIDGE_KMS_VAR} = {self.bridge_kms_key() or 'null'}",
            f"{BRIDGE_LOG_BUCKET_VAR} = {self.bridge_access_log_bucket() or 'null'}",
            f"{TAGS_VAR} = var.{TAGS_VAR}",
        ]
        for p, value in params.items():
            if p not in child.param_vars:
                raise TranslationError(
                    f"{plan.logical_id}: parameter {p} is not declared by the "
                    "nested template"
                )
            value = _omitted_to_default(
                value, child.params[p], f"{plan.logical_id}.{p}"
            )
            expr = self.expr(value)
            ptype = child.params[p].get("Type", "String")
            already_list = isinstance(value, list) or (
                isinstance(value, dict)
                and set(value) == {"Ref"}
                and str(
                    self.params.get(value["Ref"], {}).get("Type", "String")
                ).startswith(("List<", "CommaDelimitedList"))
            )
            if (
                ptype.startswith("List<") or ptype == "CommaDelimitedList"
            ) and not already_list:
                # CloudFormation passes every parameter as text.
                expr = f'compact(split(",", {expr}))'
            lines.append(f"{child.param_vars[p]} = {expr}")
            if p in child.emptiness_only_params:
                known = self._rule_backed_stand_in(value)
                lines.append(f"{child.param_vars[p]}{COND_SUFFIX} = {known}")
            elif p in child.cond_params:
                self._opaque = True
                try:
                    known = self.expr(value)
                finally:
                    self._opaque = False
                if (
                    ptype.startswith("List<") or ptype == "CommaDelimitedList"
                ) and not already_list:
                    known = f'compact(split(",", {known}))'
                lines.append(f"{child.param_vars[p]}{COND_SUFFIX} = {known}")
        head, tail = self.meta_lines(plan, res)
        return hcl.block(f'module "{plan.name}"', head + lines + tail)

    def _inject_directory_readers(self) -> list[str]:
        """Give each TERRAFORM_DIRECTORY_READERS function the directory URL and
        read access to it. Root module only; returns the extra resources."""
        # A variant may remove a reader, so a missing one is skipped here; the
        # standard template must have them all, which
        # tests/test_offline_templates.py asserts.
        extra = []
        for lid in TERRAFORM_DIRECTORY_READERS:
            plan = self.plans.get(lid)
            if plan is None:
                continue
            env = dict(plan.props.get("Environment") or {})
            variables = env.get("Variables") or {}
            if is_intrinsic(variables):
                raise TranslationError(f"{lid}: Environment.Variables must be literal")
            env["Variables"] = dict(
                variables, IDP_TF_RESOURCE_DIRECTORY={"Ref": DIRECTORY_PSEUDO}
            )
            plan.props = dict(plan.props, Environment=env)
            role = plan.props.get("Role")
            if not (isinstance(role, dict) and set(role) == {"Fn::GetAtt"}):
                raise TranslationError(f"{lid}: Role must be GetAtt <role>.Arn")
            arg = role["Fn::GetAtt"]
            role_lid = arg.split(".")[0] if isinstance(arg, str) else arg[0]
            role_plan = self.plans[role_lid]
            count = (
                [f"count = {self.cond_ref(role_plan.condition)} ? 1 : 0"]
                if role_plan.condition
                else []
            )
            idx = "[0]" if role_plan.condition else ""
            # The directory is in the bridge bucket, which is SSE-KMS with the
            # bridge key when there is one (static_files.bridge_tf).
            key = self.bridge_kms_key()
            decrypt = (
                "  }, {\n"
                '    Effect = "Allow"\n'
                '    Action = "kms:Decrypt"\n'
                f"    Resource = {key}\n"
                '    Condition = { StringEquals = { "kms:ViaService" = '
                '"s3.${local.pseudo.region}.${local.pseudo.dns_suffix}" } }\n'
                if key
                else ""
            )
            extra.append(
                hcl.block(
                    f'resource "aws_iam_role_policy" "{role_plan.name}_tf_directory"',
                    count
                    + [
                        f"# {TERRAFORM_DIRECTORY_READERS[lid]}",
                        f"role = {role_plan.address}{idx}.name",
                        'name = "terraform-resource-directory-read"',
                        "policy = jsonencode({\n"
                        '  Version = "2012-10-17"\n'
                        "  Statement = [{\n"
                        '    Effect = "Allow"\n'
                        '    Action = "s3:GetObject"\n'
                        f'    Resource = "${{aws_s3_bucket.cfn_bridge.arn}}/{DIRECTORY_KEY}"\n'
                        + decrypt
                        + "  }]\n"
                        "})",
                    ],
                )
            )
        return extra

    def render(self) -> dict[str, str]:
        self.custom_tokens: list[str] = []
        self.ssm_parameters = {}
        self.ssm_labels = {}
        self._plugin_calls = {}
        # Logical id -> the HCL emitted for it; read by the completeness check
        # and by the manifest, which records every address a resource became.
        self.emitted: dict[str, str] = {}
        # Before any resource renders: it decides which DependsOn edges drop.
        for lid, check in sorted(self._bridge_dropped()):
            enforced = (
                f"idp-cli deploy --terraform refuses at plan the change {check} "
                f"refuses (a changed creation-fixed parameter, or a planned "
                f"deletion of the stateful key)"
                if self._creation_fixed_check(check)
                else f"stack_name's validation enforces {check} at plan"
            )
            note = (
                f"{lid}: DependsOn {check} left out, so the custom-resource "
                f"bridge can use the key; {enforced}"
            )
            if note not in self.report.warnings:  # render() may run again
                self.report.warn(note)
        resources: list[str] = []
        if self.is_root and self.directory_readers:
            resources.extend(self._inject_directory_readers())
        for lid, res in self.t.get("Resources", {}).items():
            plan = self.plans.get(lid)
            if plan is None:
                continue
            self.begin(lid)
            try:
                if plan.kind == "awscc":
                    chunk = self.emit_awscc(plan, res)
                elif plan.kind == "custom":
                    chunk = self.emit_custom(plan, res)
                elif plan.kind == "module":
                    chunk = self.emit_module(plan, res)
                elif plan.kind == "plugin":
                    chunk = self.emit_plugin(plan, res)
                else:
                    chunk = self.mappers[plan.cfn_type].emit(self, plan, res)
                # The completeness check reads ``emitted``, so it gets the chunk
                # before the skip comments: their reason text must not make a
                # value that was dropped appear present.
                self.emitted[lid] = chunk
                resources.append(
                    suppressions.annotate(chunk, self.suppressions.get(lid, []))
                )
            except (TranslationError, KeyError) as exc:
                if not self.survey:
                    raise
                self.errors.append(f"{lid}: {exc}")
        if self.eni_release() is not None:
            resources.append(self.eni_release_block(self.bridge_eni_holds()))
        files = {
            "main.tf": "\n".join(resources),
            "variables.tf": self._variables(),
            "locals.tf": self._locals(),
            "outputs.tf": self._outputs(),
        }
        if self.rules:
            files["rules.tf"] = self._rules()
        if self.ssm_parameters:
            # Written after every other file, since outputs and conditions may
            # read a parameter too.
            files["ssm_parameters.tf"] = self._ssm_data_sources()
        # A mapper that builds text itself (a state machine definition) does not
        # pass its strings through expr(), so a dynamic reference it carried
        # would reach AWS as literal text: refuse whatever is left, by file.
        leaked = sorted(
            name
            for name, text in [*files.items(), *self.assets.items()]
            if DYNAMIC_REFERENCE
            in (text.decode("utf-8", "replace") if isinstance(text, bytes) else text)
        )
        if leaked:
            raise TranslationError(
                f"{self.stack_path or 'root'}: a CloudFormation dynamic reference "
                f"({DYNAMIC_REFERENCE}...) is left as literal text in {leaked}; only "
                "a whole property value that is one {{resolve:ssm:<name>}} is "
                "translated"
            )
        self.last_render = files
        return files

    def _variables(self) -> str:
        out = [
            hcl.block(
                f'variable "{STACK_NAME_VAR}"',
                [
                    "type = string",
                    'description = "Name of this deployment. It is the name of the '
                    "CloudFormation label stack, the value of every AWS::StackName "
                    "in the templates, and the prefix of generated resource names; "
                    'nested modules use <stack_name>-<LogicalId>."',
                ]
                + (
                    [
                        hcl.block(
                            "validation",
                            [
                                # The main template's ImageBootstrapPreflight
                                # refuses more than 25; caught here at plan
                                # instead of part-way through an apply.
                                f"condition = length(var.{STACK_NAME_VAR}) "
                                f"<= {self.stack_name_max_length}",
                                'error_message = "stack_name must be at most '
                                f'{self.stack_name_max_length} characters."',
                            ],
                        ).rstrip(),
                        hcl.block(
                            "validation",
                            [
                                "condition = can(regex("
                                '"^[A-Za-z][A-Za-z0-9-]*$", '
                                f"var.{STACK_NAME_VAR}))",
                                'error_message = "stack_name must start with a '
                                "letter and contain only letters, digits and "
                                'hyphens (a CloudFormation stack name)."',
                            ],
                        ).rstrip(),
                    ]
                    if self.is_root
                    else []
                ),
            )
        ]
        out.append(self._tags_variable())
        if self.bridge_access_log_variable() is not None:
            out.append(
                hcl.block(
                    f'variable "{BRIDGE_LOG_BUCKET_VAR}"',
                    [
                        "type = string",
                        "default = null",
                        "description = "
                        + hcl.string(
                            "The host's access-log bucket (its host value "
                            "LoggingBucketName), where the custom-resource bridge "
                            "bucket's server access logs go. idp-feature-cli and the "
                            "host set it when the host publishes the value (contract "
                            "revision 4 or later); null or empty: no access logging "
                            "on the bridge bucket."
                        ),
                    ],
                )
            )
        if not self.is_root:
            # Required, so nothing scanning this module alone reads a null
            # default as the value; the parent always passes both.
            for name, text in (
                (
                    BRIDGE_KMS_VAR,
                    "KMS key ARN for the custom-resource bridge's log group, "
                    "passed from the parent module (null: CloudWatch's default "
                    "encryption).",
                ),
                (
                    BRIDGE_LOG_BUCKET_VAR,
                    "Bucket the custom-resource bridge bucket's access logs go "
                    "to, passed from the parent module (null: no access logging).",
                ),
            ):
                out.append(
                    hcl.block(
                        f'variable "{name}"',
                        ["type = string", f"description = {hcl.string(text)}"],
                    )
                )
        for p, spec in self.params.items():
            ptype = spec.get("Type", "String")
            lines = []
            if ptype == "Number":
                lines.append("type = number")
            elif ptype.startswith("List<") or ptype == "CommaDelimitedList":
                lines.append("type = list(string)")
            else:
                lines.append("type = string")
            if "Description" in spec:
                lines.append(f"description = {hcl.string(str(spec['Description']))}")
            if "Default" in spec:
                d = spec["Default"]
                if ptype == "Number":
                    lines.append(f"default = {d}")
                elif lines[0] == "type = list(string)":
                    items = [s for s in str(d).split(",") if s] if d != "" else []
                    lines.append(f"default = {hcl.lst([hcl.string(i) for i in items])}")
                else:
                    lines.append(f"default = {hcl.string(str(d))}")
            if spec.get("NoEcho"):
                lines.append("sensitive = true")
            lines.extend(self._validations(p, spec, ptype))
            out.append(hcl.block(f'variable "{self.param_vars[p]}"', lines))
            if p in self.cond_params:
                vtype = lines[0]
                out.append(
                    hcl.block(
                        f'variable "{self.param_vars[p]}{COND_SUFFIX}"',
                        [
                            vtype,
                            "default = null",
                            'description = "Plan-time stand-in for the parameter '
                            "of the same name, read only by conditions. Set by the "
                            'parent module."',
                        ],
                    )
                )
        return "\n".join(out)

    def _tags_variable(self) -> str:
        if not self.is_root:
            return hcl.block(
                f'variable "{TAGS_VAR}"',
                [
                    "type = map(string)",
                    "default = {}",
                    'description = "Tags for every taggable resource, passed '
                    'from the parent module."',
                ],
            )
        return hcl.block(
            f'variable "{TAGS_VAR}"',
            [
                "type = map(string)",
                "default = {}",
                "description = "
                + hcl.string(
                    "Tags for every taggable resource of the deployment, as "
                    "CloudFormation stack tags are. They are merged into each "
                    "awscc resource, because the awscc provider has no "
                    "default_tags; give the same map to the aws provider's "
                    "default_tags for the aws resources. A tag the template "
                    "sets on a resource keeps its value."
                ),
                hcl.block(
                    "validation",
                    [
                        f"condition = alltrue([for k in keys(var.{TAGS_VAR}) : "
                        '!startswith(lower(k), "aws:")])',
                        'error_message = "Tag keys may not start with aws:, '
                        'which AWS reserves."',
                    ],
                ).rstrip(),
            ],
        )

    def _validations(self, p: str, spec: dict[str, Any], ptype: str) -> list[str]:
        """CloudFormation's parameter constraints as Terraform validations, so a
        value CloudFormation would refuse at submit time is refused at plan."""
        name = self.param_vars[p]
        ref = f"var.{name}"
        hint = spec.get("ConstraintDescription")
        out: list[tuple[str, str]] = []
        allowed = spec.get("AllowedValues")
        if allowed:
            vals = hcl.lst([hcl.string(str(a)) for a in allowed])
            out.append(
                (
                    f"contains({vals}, tostring({ref}))",
                    f"{name} must be one of {allowed}.",
                )
            )
        pattern = spec.get("AllowedPattern")
        if pattern and not ptype.startswith("List<") and ptype != "CommaDelimitedList":
            if re.search(r"\(\?[=!<]", pattern):
                # Lookaround is Java regex that Terraform's RE2 cannot express.
                self.report.warn(
                    f"parameter {p}: AllowedPattern uses lookaround; not enforced"
                )
            else:
                anchored = hcl.string(f"^(?:{pattern})$")
                out.append(
                    (
                        f"can(regex({anchored}, tostring({ref})))",
                        f"{name} must match {pattern}.",
                    )
                )
        if ptype == "Number":
            if "MinValue" in spec:
                out.append(
                    (
                        f"{ref} >= {spec['MinValue']}",
                        f"{name} must be at least {spec['MinValue']}.",
                    )
                )
            if "MaxValue" in spec:
                out.append(
                    (
                        f"{ref} <= {spec['MaxValue']}",
                        f"{name} must be at most {spec['MaxValue']}.",
                    )
                )
        lines = []
        for condition, message in out:
            text = f"{message} {hint}" if hint else message
            lines.append(
                hcl.block(
                    "validation",
                    [f"condition = {condition}", f"error_message = {hcl.string(text)}"],
                ).rstrip()
            )
        return lines

    def retained_addresses(self) -> list[str]:
        """Terraform addresses (without instance keys) of every resource whose
        CloudFormation DeletionPolicy keeps it, with the resources it became."""
        out = []
        for lid in self.retained:
            plan = self.plans.get(lid)
            if plan is None:
                continue
            if plan.kind == "plugin":
                out.extend(self.plugin_state_addresses(plan, retained=True))
                continue
            if not plan.virtual:
                out.append(plan.address)
            out.extend(a for a in plan.extra_deps if not a.startswith("time_sleep."))
            # What CloudFormation keeps as part of the resource and Terraform
            # holds as separate resources: a retained role keeps its policies.
            # These join retainedAddresses, so they are also protected on
            # deploy (protected_addresses): a plan deleting one is refused as a
            # plan deleting the role would be. That is intended, because the role
            # without them is the role without its grants.
            kept_with = getattr(self.mappers.get(plan.cfn_type), "retained_with", None)
            if kept_with is not None and plan.kind == "aws":
                out.extend(kept_with(plan))
        for name, child in self.children.items():
            out.extend(f"module.{name}.{a}" for a in child.retained_addresses())
        return sorted(set(out))

    # ------------------------------------------------- custom-resource bridge
    def _template_refs(self, node: Any) -> set[str]:
        """Logical ids of this template's resources ``node`` references."""
        resources = self.t.get("Resources", {})
        out: set[str] = set()
        if isinstance(node, list):
            for x in node:
                out |= self._template_refs(x)
        elif isinstance(node, dict):
            for k, x in node.items():
                if k == "Ref" and isinstance(x, str):
                    out.add(x)
                elif k == "Fn::GetAtt":
                    name, attr = (
                        (x[0], x[1]) if isinstance(x, list) else str(x).split(".", 1)
                    )
                    echoed = echoed_property(resources.get(name) or {}, attr)
                    if echoed is not None:
                        out |= self._template_refs(echoed)
                    else:
                        out.add(name)
                elif k == "Fn::Sub":
                    text = x[0] if isinstance(x, list) else x
                    if isinstance(text, str):
                        for m in re.finditer(r"\$\{([^}!][^}]*)\}", text):
                            out.add(m.group(1).split(".", 1)[0])
                    if isinstance(x, list) and len(x) > 1:
                        out |= self._template_refs(x[1])
                else:
                    out |= self._template_refs(x)
        return {r for r in out if r in resources}

    def _plan_enforced_check(self, lid: str) -> bool:
        """True for a stack-name length check the root's ``stack_name``
        validation (``STACK_NAME_MAX_LENGTH``) already refuses at plan, before
        anything is created, so waiting for it orders nothing.

        Two shapes: the image bootstrap's ``preflight`` resource, and the
        ``Custom::StacknameCheck`` it replaced. The preflight also refuses an
        update while another stack imports a changing export, but only for a
        CloudFormation stack: under the bridge its ``StackId`` names no stack, so
        the name check is all it does.
        """
        res = self.t.get("Resources", {}).get(lid, {})
        props = res.get("Properties", {})
        if not self.is_root:
            return False
        if res.get("Type") == "Custom::IdpImageBootstrap":
            limit = props.get("StackNameMaxLength")
            return (
                props.get("Mode") == "preflight"
                and props.get("StackName") == {"Ref": "AWS::StackName"}
                and isinstance(limit, int)
                and limit >= STACK_NAME_MAX_LENGTH
            )
        limit = props.get("MaxLength")
        return (
            res.get("Type") == "Custom::StacknameCheck"
            and props.get("InputString") == {"Ref": "AWS::StackName"}
            and isinstance(limit, int)
            and limit >= STACK_NAME_MAX_LENGTH
        )

    def _creation_fixed_check(self, lid: str) -> bool:
        """True for the root's ``CustomerManagedKmsKeyArn`` check.

        Two shapes: the image bootstrap's ``kms-key-check`` resource, and the
        ``Custom::CustomerManagedKmsKeyCheck`` it replaced. The deployment's key waits for it under CloudFormation so that clearing
        ``CustomerManagedKmsKeyArn`` on an existing stack is refused before a
        stack key is created. Under Terraform that edge would make the bridge
        unable to use the key at all (the bridge runs the check), and the
        changes the check refuses are refused at plan instead: ``idp-cli deploy
        --terraform`` refuses a changed creation-fixed parameter
        (``CREATION_FIXED_PARAMETERS``), and setting it on an existing
        deployment plans the deletion of the key, which the plan guard refuses
        as stateful. The check itself still runs through the bridge.
        """
        res = self.t.get("Resources", {}).get(lid, {})
        kind = res.get("Type")
        mode = (res.get("Properties") or {}).get("Mode")
        return (
            self.is_root
            and (
                kind == "Custom::CustomerManagedKmsKeyCheck"
                or (kind == "Custom::IdpImageBootstrap" and mode == "kms-key-check")
            )
            and not res.get("Condition")
        )

    def _bridge_usable(self, value: Any) -> set[tuple[str, str]] | None:
        """Whether the bridge's own resources may reference ``value``.

        The bridge runs every custom resource, so nothing it references may wait
        for one: that is a dependency cycle. Returns None when ``value``
        reaches a custom resource or a nested stack (through references or
        ``DependsOn``), else the ``(resource, check)`` ``DependsOn`` edges on a
        plan-enforced check that have to be dropped to keep it acyclic.
        """
        resources = self.t.get("Resources", {})
        drop: set[tuple[str, str]] = set()
        seen: set[str] = set()
        todo = sorted(self._template_refs(value))
        while todo:
            lid = todo.pop()
            if lid in seen:
                continue
            seen.add(lid)
            res = resources[lid]
            rtype = str(res.get("Type", ""))
            if rtype.startswith(CUSTOM_TYPES) or rtype == "AWS::CloudFormation::Stack":
                return None
            deps = res.get("DependsOn", [])
            for d in [deps] if isinstance(deps, str) else deps:
                if self._plan_enforced_check(d) or self._creation_fixed_check(d):
                    drop.add((lid, d))
                else:
                    todo.append(d)
            todo.extend(sorted(self._template_refs(res.get("Properties", {}))))
        return drop

    def _most_common_own(
        self, cfn_type: str, path: tuple[str, ...], acyclic: bool
    ) -> tuple[str, set[tuple[str, str]]] | None:
        """The value this template's own unconditional ``cfn_type`` resources
        most often set at ``path``, rendered as HCL, with the ``DependsOn``
        edges to drop for it (see ``_bridge_usable``); None if none sets one.

        A resource with a ``Condition`` is ignored: the bridge has no condition
        of its own to mirror it with. A value carrying ``Fn::If`` is counted
        only when it names nothing but parameters and resources (no
        ``AWS::NoValue``), so it renders as a conditional expression the bridge
        can use as it stands; that is the shape every key reference takes once
        ``CustomerManagedKmsKeyArn`` can supply the key. With ``acyclic``, a
        value the bridge cannot wait for is ignored too. Ties go to the first in
        template order.
        """
        counts: dict[str, int] = {}
        drops: dict[str, set[tuple[str, str]]] = {}
        saved = self._refs
        try:
            for res in self.t.get("Resources", {}).values():
                if res.get("Type") != cfn_type or res.get("Condition"):
                    continue
                v: Any = res.get("Properties", {})
                for key in path:
                    v = v.get(key) if isinstance(v, dict) else None
                if v is None:
                    continue
                text = json.dumps(v, default=str)
                if "Fn::If" in text and "AWS::NoValue" in text:
                    continue
                drop = self._bridge_usable(v) if acyclic else set()
                if drop is None:
                    continue
                rendered = self.expr(v)
                counts[rendered] = counts.get(rendered, 0) + 1
                drops[rendered] = drop
        finally:
            self._refs = saved
        if not counts:
            return None
        best = max(counts, key=lambda k: counts[k])
        return best, drops[best]

    def _bridge_dropped(self) -> set[tuple[str, str]]:
        self.bridge_kms_key()
        return self.bridge_dropped_deps

    def bridge_kms_key(self) -> str | None:
        """HCL for the KMS key the bridge's log group is encrypted with.

        The key this template's own log groups use, mirroring their encryption;
        in a nested module with none of its own, the one its parent passes down
        (``BRIDGE_KMS_VAR``). None when neither has one. The key policy must let
        CloudWatch Logs use the key, which it does wherever the template's own
        log groups are encrypted with it.
        """
        if not hasattr(self, "_bridge_kms"):
            own = self._most_common_own(
                "AWS::Logs::LogGroup", ("KmsKeyId",), acyclic=True
            )
            if own is not None:
                self._bridge_kms: str | None = own[0]
                self.bridge_dropped_deps = own[1]
            elif self.parent is None or self.parent.bridge_kms_key() is None:
                self._bridge_kms = None
            else:
                self._bridge_kms = f"var.{BRIDGE_KMS_VAR}"
        return self._bridge_kms

    def bridge_access_log_bucket(self) -> str | None:
        """HCL for the bucket the bridge bucket's access logs go to: the one
        this template's own buckets log to, else the parent's
        (``BRIDGE_LOG_BUCKET_VAR``), else None.

        No cycle check: ``aws_s3_bucket_logging`` is a leaf nothing in the
        bridge waits for. Decided here rather than with a ``count`` on the
        value, which at the root is a resource attribute unknown at plan time.
        """
        if not hasattr(self, "_bridge_log_bucket"):
            own = self._most_common_own(
                "AWS::S3::Bucket",
                ("LoggingConfiguration", "DestinationBucketName"),
                acyclic=False,
            )
            if own is not None:
                self._bridge_log_bucket: str | None = own[0]
            elif self.parent is None:
                # An extension root whose template's buckets log nowhere: the
                # host's logging bucket, which the installer passes when the host
                # publishes it (bridge_access_log_optional).
                self._bridge_log_bucket = (
                    f"var.{BRIDGE_LOG_BUCKET_VAR}" if self.extension else None
                )
            elif self.parent.bridge_access_log_bucket() is None:
                self._bridge_log_bucket = None
            else:
                self._bridge_log_bucket = f"var.{BRIDGE_LOG_BUCKET_VAR}"
        return self._bridge_log_bucket

    def bridge_access_log_optional(self) -> bool:
        """Whether the bridge bucket's access logging depends on a value that may
        be null: in an extension module whose template's buckets log nowhere, the
        host's logging bucket (``BRIDGE_LOG_BUCKET_VAR`` at the root, default
        null), which a host of an earlier contract revision does not publish. The
        logging resource then has a ``count`` on it, which is known at plan time
        because the value is a root variable (or passed down from one)."""
        inherited = (
            self.parent.bridge_access_log_optional()
            if self.parent is not None
            else self.extension
        )
        return inherited and self.bridge_access_log_bucket() == (
            f"var.{BRIDGE_LOG_BUCKET_VAR}"
        )

    def bridge_access_log_variable(self) -> str | None:
        """The root variable an installer sets to the host's logging bucket, or
        None when the module's bridge bucket does not read one (the manifest's
        ``bridgeAccessLogBucketVariable``)."""
        if (
            self.parent is None
            and self.custom_tokens
            and self.bridge_access_log_optional()
        ):
            return BRIDGE_LOG_BUCKET_VAR
        return None

    def bridge_vpc_config(self) -> tuple[str, str] | None:
        """``(vpc_config HCL, guard)`` for the bridge function, or None.

        The ``VpcConfig`` this template's own unconditional functions most often
        set, rendered exactly as theirs is (one ``dynamic "vpc_config"`` per
        ``Fn::If`` branch with a value), so the bridge is attached to the VPC
        under the same condition, with the same subnets and security groups, as
        the template's functions (issue 2737). ``guard`` is the HCL boolean under
        which that renders a block (``"true"`` for an unconditional one); the
        bridge role is granted the Lambda VPC access policy under it. A value the
        bridge cannot wait for (``_bridge_usable``) is ignored, and so is one
        whose use would need a ``DependsOn`` edge dropped. Ties go to the first in
        template order. None when no function of this template sets one, and
        None with a report warning when functions set one but the bridge can use
        none of them: the bridge then stays outside the VPC its module is in.
        """
        if hasattr(self, "_bridge_vpc"):
            return self._bridge_vpc
        from .aws_mappers import LAMBDA, _block, _if_leaves

        counts: dict[str, int] = {}
        values: dict[str, Any] = {}
        unusable = 0
        for res in self.t.get("Resources", {}).values():
            if res.get("Type") != "AWS::Lambda::Function" or res.get("Condition"):
                continue
            v = res.get("Properties", {}).get("VpcConfig")
            if v is None or v == NO_VALUE:
                continue
            if self._bridge_usable(v) != set():
                unusable += 1
                continue
            key = json.dumps(v, sort_keys=True, default=str)
            counts[key] = counts.get(key, 0) + 1
            values.setdefault(key, v)
        self._bridge_vpc: tuple[str, str] | None = None
        if not counts and unusable:
            note = (
                f"{unusable} function(s) set a VpcConfig the custom-resource bridge "
                "cannot use without waiting for a custom resource, so the bridge "
                "is not in the VPC"
            )
            if note not in self.report.warnings:
                self.report.warn(note)
        if counts:
            v = values[max(counts, key=lambda k: counts[k])]
            # Rendering records references; they belong to no resource's plan.
            saved, self._refs = self._refs, set()
            try:
                body = _block(
                    self, "vpc_config", LAMBDA.spec["VpcConfig"][2], v, "CfnBridge"
                )
                guards = [g for g, _ in _if_leaves(self, v, [])]
            finally:
                self._refs = saved
            if guards:
                guard = (
                    guards[0]
                    if len(guards) == 1
                    else " || ".join(f"({g})" for g in guards)
                )
                self._bridge_vpc = (body, guard)
        return self._bridge_vpc

    # ------------------------------------------- network-interface release
    def eni_release(self) -> EniRelease | None:
        """The destroy-time wait between this root module's VPC-attached
        functions and their execution roles, or None when no function here sets
        ``VpcConfig`` or the module is nested (see below).

        Terraform destroys a function before its role and nothing more, so the
        role, its ``AWSLambdaVPCAccessExecutionRole`` attachment and its inline
        policies go seconds after the function. Lambda deletes the function's
        Hyperplane network interface asynchronously, with that role's
        permissions, and orphans it when the role is gone (issue 3044). So every
        such function depends on ``time_sleep.<ENI_RELEASE_SLEEP>``, which
        depends on each of their roles, the role's managed-policy attachments,
        and every inline or ``AWS::IAM::Policy`` grant on it that allows
        ``ec2:DeleteNetworkInterface``. Its ``destroy_duration`` is
        ``ENI_RELEASE_DURATION`` under ``guard`` and ``0s`` otherwise, so a module
        whose functions are outside a VPC pays nothing, and turning the VPC on or
        off updates the wait in place. A network interface is shared by every
        function on the same subnets and security groups and is released only
        when the last of them is gone, with the role of the function that
        created it; which function that is depends on the order of creation, so
        every one of those roles is kept.

        The roles must not wait for a function, or the wait is a dependency
        cycle: a held grant that reaches (through references or ``DependsOn``) a
        VPC-attached function, a custom resource or a nested stack refuses the
        translation, naming both.
        """
        if hasattr(self, "_eni_release"):
            return self._eni_release
        from .aws_mappers import _if_leaves

        self._eni_release: EniRelease | None = None
        if not self.is_root:
            # A nested module's resources are all destroyed before the parent's
            # resources it depends on, and the parent's functions share its
            # interfaces (same subnets and security groups), so Lambda releases
            # those only after the root's functions are gone, with the role of
            # the root function that created them. A wait here could not keep
            # this module's roles that long (the root's wait cannot hold them
            # either: the module depends on root resources that wait for it),
            # and would only make the root's wait start 25 minutes later.
            return None
        resources = self.t.get("Resources", {})
        functions: set[str] = set()
        guards: list[tuple[str | None, str]] = []
        role_ids: list[str] = []
        for lid, res in resources.items():
            plan = self.plans.get(lid)
            if (
                plan is None
                or plan.cfn_type != "AWS::Lambda::Function"
                or plan.kind != "aws"
            ):
                continue
            v = plan.props.get("VpcConfig")
            if v is None or v == NO_VALUE:
                continue
            leaves = [g for g, _ in _if_leaves(self, v, [])]
            if not leaves:
                continue
            functions.add(lid)
            guard = "true" if "true" in leaves else _disjunction(leaves)
            guards.append(
                (self.cond_ref(plan.condition) if plan.condition else None, guard)
            )
            found = self._function_roles(plan.props.get("Role"))
            if not found:
                note = (
                    f"{lid}: its execution role is not a role of this module, so a "
                    "destroy cannot keep it until Lambda has released the "
                    "function's network interfaces"
                )
                if note not in self.report.warnings:
                    self.report.warn(note)
            role_ids.extend(r for r in found if r not in role_ids)
        if not functions:
            return None
        holds: list[str] = []
        for role_lid in role_ids:
            holds.extend(self._eni_holds(role_lid, functions))
        # A conditional function's guard is implied by the same guard on an
        # unconditional one, so it is left out of the disjunction.
        plain = list(dict.fromkeys(g for c, g in guards if c is None))
        terms = plain + list(
            dict.fromkeys(
                c if g == "true" else f"{c} && ({g})"
                for c, g in guards
                if c is not None and g not in plain
            )
        )
        guard = "true" if "true" in terms else _disjunction(terms)
        self._eni_release = EniRelease(functions, guard, list(dict.fromkeys(holds)))
        return self._eni_release

    def _function_roles(self, role: Any) -> list[str]:
        """Logical ids of this module's ``AWS::IAM::Role`` resources a function's
        ``Role`` names (both branches of an ``Fn::If``)."""
        out: list[str] = []
        if isinstance(role, dict) and set(role) == {"Fn::If"}:
            for branch in role["Fn::If"][1:]:
                out.extend(r for r in self._function_roles(branch) if r not in out)
            return out
        if isinstance(role, dict) and set(role) in ({"Fn::GetAtt"}, {"Ref"}):
            arg = role.get("Fn::GetAtt", role.get("Ref"))
            name = arg[0] if isinstance(arg, list) else str(arg).split(".", 1)[0]
            target = self.plans.get(name)
            if (
                target is not None
                and target.cfn_type == "AWS::IAM::Role"
                and target.kind == "aws"
            ):
                out.append(name)
        return out

    def _eni_holds(self, role_lid: str, functions: set[str]) -> list[str]:
        """Addresses the wait depends on for one role: the role, its
        managed-policy attachments, and each grant on it allowing the interface
        delete, each checked not to wait for a function (``_eni_reaches``)."""
        mapper = self.mappers["AWS::IAM::Role"]
        plan = self.plans[role_lid]
        res = self.t["Resources"][role_lid]
        own = {
            k: v
            for k, v in plan.props.items()
            if k not in ("Policies", "ManagedPolicyArns")
        }

        def depends_on(r: dict[str, Any]) -> set[str]:
            deps = r.get("DependsOn", [])
            return set([deps] if isinstance(deps, str) else deps)

        # (address, where, what it references)
        checks: list[tuple[str, str, set[str]]] = [
            (plan.address, role_lid, self._template_refs(own) | depends_on(res))
        ]
        if mapper._has_managed(plan):
            checks.append(
                (
                    f"aws_iam_role_policy_attachment.{plan.name}",
                    f"{role_lid}.ManagedPolicyArns",
                    self._template_refs(plan.props["ManagedPolicyArns"]),
                )
            )
        for label, p in zip(mapper._policy_labels(plan), mapper._policies(plan)):
            body = p["Fn::If"][1] if isinstance(p, dict) and set(p) == {"Fn::If"} else p
            doc = body.get("PolicyDocument")
            if grants_eni_delete(doc):
                checks.append(
                    (
                        f"aws_iam_role_policy.{label}",
                        f"{role_lid}.Policies",
                        self._template_refs(doc),
                    )
                )
        for lid, other in self.t.get("Resources", {}).items():
            pplan = self.plans.get(lid)
            if pplan is None or pplan.cfn_type != "AWS::IAM::Policy":
                continue
            roles = pplan.props.get("Roles", [])
            if not isinstance(roles, list) or {"Ref": role_lid} not in roles:
                continue
            doc = pplan.props.get("PolicyDocument")
            if not grants_eni_delete(doc):
                continue
            i = roles.index({"Ref": role_lid})
            checks.append(
                (
                    f"aws_iam_role_policy.{pplan.name}_roles_{i}",
                    lid,
                    self._template_refs(doc) | depends_on(other),
                )
            )
        out = []
        for address, where, refs in checks:
            reached = self._eni_reaches(refs, functions)
            if reached is not None:
                raise TranslationError(
                    f"{where}: the destroy-time wait for Lambda's network "
                    f"interfaces depends on it, and it waits for {reached}, which "
                    "waits for that wait: a dependency cycle. Keep the "
                    "network-interface grant in a policy that references no "
                    "function, custom resource or nested stack"
                )
            out.append(address)
        return out

    def _eni_reaches(self, start: set[str], functions: set[str]) -> str | None:
        """The first VPC-attached function, custom resource or nested stack
        reachable from ``start`` through references and ``DependsOn``, or None."""
        resources = self.t.get("Resources", {})
        seen: set[str] = set()
        todo = sorted(start)
        while todo:
            lid = todo.pop()
            if lid in seen:
                continue
            seen.add(lid)
            res = resources[lid]
            rtype = str(res.get("Type", ""))
            if (
                lid in functions
                or rtype.startswith(CUSTOM_TYPES)
                or rtype == "AWS::CloudFormation::Stack"
            ):
                return lid
            deps = res.get("DependsOn", [])
            todo.extend(d for d in ([deps] if isinstance(deps, str) else deps))
            todo.extend(sorted(self._template_refs(res.get("Properties", {}))))
        return None

    def bridge_eni_holds(self) -> list[str]:
        """The bridge's role and its VPC access attachment, when this module has
        a bridge (it runs custom resources) attached to the VPC: the bridge is a
        VPC-attached function too, and the last one a destroy deletes."""
        if (
            self.eni_release() is not None
            and self.custom_tokens
            and self.bridge_vpc_config() is not None
        ):
            return [
                "aws_iam_role.cfn_bridge",
                "aws_iam_role_policy_attachment.cfn_bridge_vpc",
            ]
        return []

    def eni_release_block(self, bridge_holds: list[str]) -> str:
        """The ``time_sleep`` of ``eni_release``, with the bridge's role and
        attachment when the bridge is in the VPC too (``bridge_holds``)."""
        release = self.eni_release()
        assert release is not None
        duration = (
            f'"{ENI_RELEASE_DURATION}"'
            if release.guard == "true"
            else f'({release.guard}) ? "{ENI_RELEASE_DURATION}" : "0s"'
        )
        return hcl.block(
            f'resource "time_sleep" "{ENI_RELEASE_SLEEP}"',
            [
                "# A destroy deletes the VPC-attached functions, then waits here, and",
                "# only then deletes their roles: Lambda deletes a function's network",
                "# interface after the function, with the role's permissions.",
                f"destroy_duration = {duration}",
                "depends_on = " + hcl.lst(release.holds + bridge_holds),
            ],
        )

    def permissions_boundary_variable(self) -> str | None:
        """The variable for this template's ``PermissionsBoundaryArn``, if any."""
        if PERMISSIONS_BOUNDARY_PARAMETER in self.params:
            return variable_name(PERMISSIONS_BOUNDARY_PARAMETER)
        return None

    def parameter_map(self) -> dict[str, dict[str, Any]]:
        """CloudFormation parameter name -> Terraform variable and type, for
        tools that take CloudFormation-style parameters (idp-cli deploy)."""
        return {
            p: {
                "variable": self.param_vars[p],
                "type": str(spec.get("Type", "String")),
                "required": "Default" not in spec,
                "sensitive": bool(spec.get("NoEcho")),
            }
            for p, spec in self.params.items()
        }

    def label_parameters(self) -> list[tuple[str, str, str]]:
        """(CloudFormation name, HCL value as text, description) per parameter
        the label stack shows. NoEcho parameters are left out."""
        out = []
        for p, spec in self.params.items():
            if spec.get("NoEcho"):
                continue
            ptype = str(spec.get("Type", "String"))
            ref = f"var.{self.param_vars[p]}"
            if ptype.startswith("List<") or ptype == "CommaDelimitedList":
                value = f'join(",", {ref})'
            else:
                value = f"tostring({ref})"
            out.append((p, value, str(spec.get("Description", ""))))
        return out

    # ----------------------------------------------------------------- rules
    def _rules(self) -> str:
        """The template's ``Rules``, one ``terraform_data`` per rule with a
        precondition per assertion, so a parameter combination CloudFormation
        refuses when the stack is submitted fails ``terraform plan`` with the
        rule's AssertDescription. Cross-variable ``validation`` blocks would
        need Terraform 1.9; preconditions work from the module's floor. A
        precondition whose inputs are unknown at plan is checked during apply.
        """
        names = {p.name for p in self.plans.values()}
        out = []
        for rule, spec in self.rules.items():
            where = f"Rules.{rule}"
            self.begin(where)
            if not isinstance(spec, dict) or set(spec) - {
                "RuleCondition",
                "Assertions",
            }:
                raise TranslationError(f"{where}: unsupported rule keys")
            assertions = spec.get("Assertions")
            if not isinstance(assertions, list) or not assertions:
                raise TranslationError(f"{where}: a rule needs Assertions")
            applies = (
                self._rule_expr(spec["RuleCondition"], where)
                if "RuleCondition" in spec
                else None
            )
            checks = []
            for i, a in enumerate(assertions):
                if (
                    not isinstance(a, dict)
                    or "Assert" not in a
                    or set(a)
                    - {
                        "Assert",
                        "AssertDescription",
                    }
                ):
                    raise TranslationError(f"{where}: unsupported assertion {i}")
                test = self._rule_expr(a["Assert"], f"{where}.Assertions[{i}]")
                condition = f"!{applies} || {test}" if applies else test
                message = str(
                    a.get("AssertDescription") or f"Template rule {rule} failed."
                )
                checks.append(
                    hcl.block(
                        "precondition",
                        [
                            f"condition = {condition}",
                            f"error_message = {hcl.string(message)}",
                        ],
                    ).rstrip()
                )
            name = RULE_RESOURCE_PREFIX + hcl.snake(rule)
            if name in names:
                raise TranslationError(f"{where}: {name} is also a resource name")
            out.append(
                hcl.block(
                    f'resource "terraform_data" "{name}"',
                    [
                        f"# CloudFormation template rule {rule}, checked at plan.",
                        hcl.block("lifecycle", checks).rstrip(),
                    ],
                )
            )
        return "\n".join(out)

    def _rule_expr(self, node: Any, where: str) -> str:
        """A boolean ``Rules`` expression. Rules compare parameter values as
        text, so every operand is a literal, a parameter, or a pseudo
        parameter; a resource, a condition or an unrendered function fails."""
        if not (isinstance(node, dict) and len(node) == 1):
            raise TranslationError(f"{where}: a rule expression must be a function")
        fn, arg = next(iter(node.items()))
        if fn not in RULE_FUNCTIONS:
            raise TranslationError(f"{where}: unsupported rule function {fn}")
        if fn == "Fn::Not":
            return f"!{self._rule_expr(arg[0], where)}"
        if fn in ("Fn::And", "Fn::Or"):
            op = " && " if fn == "Fn::And" else " || "
            return "(" + op.join(self._rule_expr(x, where) for x in arg) + ")"
        a, b = arg
        if fn == "Fn::Equals":
            return f"({self._rule_scalar(a, where)} == {self._rule_scalar(b, where)})"
        if fn == "Fn::Contains":
            return (
                f"contains({self._rule_list(a, where)}, {self._rule_scalar(b, where)})"
            )
        if fn == "Fn::EachMemberEquals":
            return (
                f"alltrue([for m in {self._rule_list(a, where)} : "
                f"m == {self._rule_scalar(b, where)}])"
            )
        return (
            f"alltrue([for m in {self._rule_list(a, where)} : "
            f"contains({self._rule_list(b, where)}, m)])"
        )

    def _rule_scalar(self, node: Any, where: str) -> str:
        if isinstance(node, str):
            return hcl.string(node)
        if isinstance(node, (int, float, bool)):
            return f"tostring({self.expr(node)})"
        if isinstance(node, dict) and set(node) == {"Ref"}:
            name = node["Ref"]
            if name in self.params and self._is_list_param(name):
                raise TranslationError(
                    f"{where}: {name} is a list; compare it with Fn::Contains or "
                    "Fn::EachMember*"
                )
            if name in self.params or (
                name.startswith("AWS::") and name != "AWS::NoValue"
            ):
                return f"tostring({self.ref(name)})"
        raise TranslationError(f"{where}: unsupported rule operand {node!r}")

    def _rule_list(self, node: Any, where: str) -> str:
        if isinstance(node, list):
            return hcl.lst([self._rule_scalar(x, where) for x in node])
        if self._is_param_ref(node) and self._is_list_param(node["Ref"]):
            return f"[for v in {self.ref(node['Ref'])} : tostring(v)]"
        raise TranslationError(f"{where}: unsupported rule list operand {node!r}")

    def _locals(self) -> str:
        lines = []
        self._in_conditions = True
        try:
            for name, c in self.conditions.items():
                self.begin(f"Conditions.{name}")
                lines.append(f"c_{hcl.snake(name)} = {self.expr(c)}")
        finally:
            self._in_conditions = False
        if self.mappings:
            lines.append(f"mappings = {self.expr(self.mappings, ANY, json_ctx=True)}")
        if self.is_root:
            data = (
                'data "aws_region" "current" {}\n'
                'data "aws_partition" "current" {}\n'
                'data "aws_caller_identity" "current" {}\n'
            )
            pseudo = (
                "pseudo = {\n"
                "  region     = data.aws_region.current.region\n"
                "  partition  = data.aws_partition.current.partition\n"
                "  dns_suffix = data.aws_partition.current.dns_suffix\n"
                "  account_id = data.aws_caller_identity.current.account_id\n"
                "}"
            )
        else:
            data = (
                'variable "pseudo" {\n'
                '  description = "Region, partition, URL suffix and account, '
                'passed from the root module."\n'
                "  type = object({ region = string, partition = string, "
                "dns_suffix = string, account_id = string })\n"
                "}\n"
            )
            pseudo = "pseudo = var.pseudo"
        return data + "\n" + hcl.block("locals", [pseudo] + lines)

    def _outputs(self) -> str:
        out = []
        self._output_values: dict[str, str] = {}
        for name, spec in self.t.get("Outputs", {}).items():
            self.begin(f"Outputs.{name}")
            try:
                value = self.expr(spec["Value"])
            except (TranslationError, KeyError) as exc:
                if not self.survey:
                    raise
                self.errors.append(f"Outputs.{name}: {exc}")
                continue
            if spec.get("Condition"):
                value = f"{self.cond_ref(spec['Condition'])} ? {value} : null"
            self._output_values[name] = value
            lines = [f"value = {value}"]
            if "Description" in spec:
                lines.append(f"description = {hcl.string(str(spec['Description']))}")
            out.append(hcl.block(f'output "{name}"', lines))
        out.append(self._directory())
        return "\n".join(out)

    def _directory(self) -> str:
        """A CloudFormation-shaped view of this module: every resource's logical
        id, type and physical id (the value CloudFormation's Ref returns), the
        outputs, and the same for each nested module. Tools that look resources
        up through CloudFormation read this instead for a Terraform deployment."""
        entries = []
        for lid, plan in self.plans.items():
            self.begin(f"directory.{lid}")
            if plan.kind == "module":
                physical = (
                    '"arn:${local.pseudo.partition}:cloudformation:'
                    "${local.pseudo.region}:${local.pseudo.account_id}:stack/"
                    f'${{var.{STACK_NAME_VAR}}}-{lid}/terraform"'
                )
                if plan.condition:
                    physical = f"({self.cond_ref(plan.condition)} ? {physical} : null)"
            elif plan.virtual:
                continue
            else:
                self._directory_mode = True
                try:
                    physical = self.ref(lid)
                except (TranslationError, KeyError):
                    continue
                finally:
                    self._directory_mode = False
            entries.append(
                hcl.obj(
                    [
                        ("LogicalResourceId", hcl.string(lid)),
                        ("ResourceType", hcl.string(plan.cfn_type)),
                        ("PhysicalResourceId", f"try(tostring({physical}), null)"),
                    ]
                )
            )
        outputs = []
        for name, value in self._output_values.items():
            outputs.append((name, f"try(tostring({value}), null)"))
        nested = []
        for lid, plan in self.plans.items():
            if plan.kind != "module":
                continue
            ref = f"module.{plan.name}"
            value = (
                f"one({ref}[*].cfn_resource_directory)"
                if plan.condition
                else f"{ref}.cfn_resource_directory"
            )
            nested.append((lid, value))
        body = [
            "resources = [for e in "
            + hcl.lst(entries)
            + " : e if e.PhysicalResourceId != null]",
            "outputs = " + hcl.obj(outputs, quote_keys=True),
            "nested = " + hcl.obj(nested, quote_keys=True),
        ]
        value = hcl.obj([(b.split(" = ", 1)[0], b.split(" = ", 1)[1]) for b in body])
        return hcl.block(
            "locals", [f"cfn_resource_directory_self = {value}"]
        ) + hcl.block(
            'output "cfn_resource_directory"',
            [
                'description = "CloudFormation-shaped resource directory, read by '
                'idp-cli and the SDK for a Terraform deployment."',
                "value = local.cfn_resource_directory_self",
            ],
        )


def tags_are_create_only(cfn_type: str, tag_attribute: str) -> bool:
    """True when the registry lists the type's tag property as create-only, so
    changing the module's tags would replace the resource."""
    return any(
        len(p) == 1 and hcl.norm(p[0]) == hcl.norm(tag_attribute)
        for p in create_only.paths(cfn_type)
    )


def _omitted_to_default(value: Any, param: dict[str, Any], where: str) -> Any:
    """A nested-stack parameter value with ``AWS::NoValue`` replaced by the default.

    CloudFormation leaves a nested parameter whose value resolves to
    ``AWS::NoValue`` unset, so the nested template's ``Default`` applies. A Terraform
    module argument cannot be left out conditionally, and ``null`` is not the
    default (it reaches the variable as null, and ``split`` refuses it), so the
    branch that would omit the parameter passes the default instead.
    """
    if value == NO_VALUE:
        if "Default" not in param:
            raise TranslationError(
                f"{where}: AWS::NoValue for a nested parameter with no Default; "
                "CloudFormation would refuse the stack"
            )
        default = param["Default"]
        return (
            ",".join(map(str, default)) if isinstance(default, list) else str(default)
        )
    if (
        isinstance(value, dict)
        and set(value) == {"Fn::If"}
        and isinstance(value["Fn::If"], list)
        and len(value["Fn::If"]) == 3
    ):
        cond, yes, no = value["Fn::If"]
        return {
            "Fn::If": [
                cond,
                _omitted_to_default(yes, param, where),
                _omitted_to_default(no, param, where),
            ]
        }
    return value


def _literal_tag_keys(item: Any) -> list[str] | None:
    """The keys a ``Tags`` list entry can set, or None when one is not a literal.
    An entry is ``{Key, Value}`` or a ``Fn::If`` whose branches are entries or
    ``AWS::NoValue``."""
    if item == {"Ref": "AWS::NoValue"}:
        return []
    if not isinstance(item, dict):
        return None
    if set(item) == {"Fn::If"} and isinstance(item["Fn::If"], list):
        if len(item["Fn::If"]) != 3:
            return None
        out: list[str] = []
        for branch in item["Fn::If"][1:]:
            found = _literal_tag_keys(branch)
            if found is None:
                return None
            out.extend(found)
        return out
    if isinstance(item.get("Key"), str):
        return [item["Key"]]
    return None


def _module_tags(shape: str) -> str:
    """The module's tags for a resource the template gives none: null when
    there are none, which is what the attribute was without the merge."""
    value = {
        "kv": _TAGS_KV,
        "map": f"var.{TAGS_VAR}",
        "json": f"jsonencode(var.{TAGS_VAR})",
    }[shape]
    return f"length(var.{TAGS_VAR}) > 0 ? {value} : null"


def _emptiness_operand(node: Any) -> Any:
    """The other operand of ``Fn::Equals [x, ""]`` or ``Fn::Equals ["", x]``,
    else None."""
    if not (isinstance(node, dict) and set(node) == {"Fn::Equals"}):
        return None
    args = node["Fn::Equals"]
    if not (isinstance(args, list) and len(args) == 2 and "" in args):
        return None
    return args[1] if args[0] == "" else args[0]


def _drop_empty_templates(integration: Any) -> Any:
    if not isinstance(integration, dict):
        return integration
    out = dict(integration)
    responses = out.get("IntegrationResponses")
    if isinstance(responses, list):
        fixed = []
        for r in responses:
            if isinstance(r, dict) and isinstance(r.get("ResponseTemplates"), dict):
                templates = {k: v for k, v in r["ResponseTemplates"].items() if v != ""}
                r = (
                    dict(r, ResponseTemplates=templates)
                    if templates
                    else {k: v for k, v in r.items() if k != "ResponseTemplates"}
                )
            fixed.append(r)
        out["IntegrationResponses"] = fixed
    return out


def report_json(tr: Translator) -> str:
    return json.dumps(
        {
            "resourceKinds": tr.report.resource_kinds,
            "warnings": tr.report.warnings,
            "resources": {
                lid: {"type": p.cfn_type, "kind": p.kind, "address": p.address}
                for lid, p in tr.plans.items()
            },
        },
        indent=2,
    )
