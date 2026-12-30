# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The host values an extension reads, and how its template must read them.

A host (an IDP Accelerator stack with the Feature Platform enabled) publishes the
values an extension needs, such as its Cognito User Pool and its bucket names, as
one String parameter each in AWS Systems Manager Parameter Store:

    /idp/<host name>/<Name>              one per name in HOST_VALUE_NAMES
    /idp/<host name>/ContractVersion     CONTRACT_VERSION
    /idp/<host name>/ContractRevision    CONTRACT_REVISION (from revision 2)
    /idp/<host name>/<Name>              one per name in CLIENT_VALUE_NAMES,
                                         for idp-cli and the SDK (revisions 2
                                         and 3)
    /idp/<host name>/FeaturePlatformSimulatorControlEndpoint
                                         SIMULATOR_CONTROL_ENDPOINT_NAME, for
                                         idp-feature-cli, only when set
                                         (revision 5)

The names are the suffixes of the host's ``<host name>-<Name>`` CloudFormation
exports, which a host keeps for compatibility. A host deployed with Terraform has
no exports, so the parameters are the only source that every host has.

An extension template selects the source with a parameter, because a host of an
earlier release publishes no parameters and its installer never passes one:

    Parameters:
      HostValueSource:
        Type: String
        Default: exports
        AllowedValues: [exports, ssm]
    Conditions:
      HostValuesFromSsm: !Equals [!Ref HostValueSource, ssm]

and writes every host value as this pair, which CloudFormation evaluates one
branch of (the other branch's dynamic reference is not resolved and its import
is not recorded):

    !If
      - HostValuesFromSsm
      - !Sub '{{resolve:ssm:/idp/${MainStackName}/<Name>}}'
      - { 'Fn::ImportValue': !Sub '${MainStackName}-<Name>' }

:func:`template_problems` checks a template against that contract. It is what
``idp-feature-cli validate`` runs, and what this repository's own test applies to
every extension template it holds.

The names are append-only within a contract version: a host never stops
publishing one an installed extension might read, because CloudFormation no
longer refuses that change the way it refuses deleting an imported export.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple, Union

#: The contract version a host publishes as ``/idp/<host>/ContractVersion``.
CONTRACT_VERSION = "1"

#: Every value a host publishes. Append only: removing or renaming one breaks an
#: installed extension at its next update.
HOST_VALUE_NAMES: Tuple[str, ...] = (
    "ApplicationWebUrl",
    "CasesTableName",
    "ConfigurationBucketName",
    "ConfigurationTableArn",
    "ConfigurationTableName",
    "CustomerManagedEncryptionKeyArn",
    "DiscoveryBucketName",
    "EvaluationBaselineBucketName",
    "HostVersion",
    "HttpApiFieldFunctionMapParameterName",
    "InputBucketName",
    # Revision 4: the host's access-log bucket, where an extension's
    # custom-resource bridge bucket on a Terraform install logs its access.
    "LoggingBucketName",
    "OutputBucketName",
    "PoliciesTableName",
    "ReportingBucketArn",
    # Revision 6: the KMS key that encrypts the reporting bucket's objects, for an
    # extension that reads them or writes Athena query results there.
    "ReportingBucketKmsKeyArn",
    "ReportingBucketName",
    "TestSetBucketName",
    # Revision 6: the state machine that backfills the tracking table's index on
    # an upgrade, for an extension that lists Test Studio runs through
    # idp_common.agents.common.caller_context.studio_run_submissions.
    "TrackingIndexBackfillStateMachineArn",
    "TrackingTableArn",
    "TrackingTableName",
    "UserPoolClientId",
    "UserPoolId",
    "UsersTableArn",
    "UsersTableName",
    "WebUIBucketName",
    "WorkflowsApiUrl",
    "WorkflowsIamApiId",
    "WorkflowsIamApiUrl",
    "WorkflowsTableName",
    "WorkingBucketName",
)

#: The root every host's parameters sit under. Fixed, rather than the host's own
#: name, so a host whose name starts with ``aws`` or ``ssm`` (which Parameter
#: Store refuses as a name's first segment) still has a valid path.
ROOT = "/idp"
CONTRACT_VERSION_NAME = "ContractVersion"
#: ``/idp/<host>/HostDeploymentTool``: what deployed the host, ``cloudformation`` or
#: ``terraform``. A contract value like ContractVersion (it has no export), added
#: within contract version 1, so a host of an earlier 0.7.0 build may not publish
#: it; read its absence as "unknown", not as either value.
DEPLOYMENT_TOOL_NAME = "HostDeploymentTool"
DEPLOYMENT_TOOLS = ("cloudformation", "terraform")
#: ``/idp/<host>/ContractRevision``: which revision of contract version 1 the host
#: publishes. A revision adds names and never removes one, so it does not change
#: ``ContractVersion`` (an installer of an earlier release refuses any version but
#: its own). Absent means revision 1, the set 0.7.0 publishes.
CONTRACT_REVISION_NAME = "ContractRevision"
#: The revision a host of this release publishes. Revision 4 adds the host value
#: ``LoggingBucketName`` (:data:`LOGGING_BUCKET_REVISION`), revision 5
#: :data:`SIMULATOR_CONTROL_ENDPOINT_NAME`, and revision 6 the host values
#: ``ReportingBucketKmsKeyArn`` (:data:`REPORTING_BUCKET_KMS_KEY_REVISION`) and
#: ``TrackingIndexBackfillStateMachineArn``
#: (:data:`TRACKING_INDEX_BACKFILL_REVISION`), and revision 7 the client value
#: ``DataRetentionInDays`` (:data:`DATA_RETENTION_REVISION`).
CONTRACT_REVISION = "7"
#: The revision that added the host value ``LoggingBucketName``.
LOGGING_BUCKET_REVISION = "4"
#: ``/idp/<host>/LoggingBucketName``: the host's access-log bucket.
LOGGING_BUCKET_NAME = "LoggingBucketName"
#: The revision that added the host value ``ReportingBucketKmsKeyArn``.
REPORTING_BUCKET_KMS_KEY_REVISION = "6"
#: ``/idp/<host>/ReportingBucketKmsKeyArn``: the KMS key that encrypts the
#: reporting bucket's objects: the host's own key for the bucket it creates, or
#: the host's ``ReportingBucketKmsKeyArn`` parameter for an existing bucket.
#: Not published for an existing bucket given without that parameter, whose key
#: the host does not know (it may use SSE-S3).
REPORTING_BUCKET_KMS_KEY_NAME = "ReportingBucketKmsKeyArn"
#: The revision that added the host value ``TrackingIndexBackfillStateMachineArn``.
TRACKING_INDEX_BACKFILL_REVISION = "6"
#: ``/idp/<host>/TrackingIndexBackfillStateMachineArn``: the state machine that
#: backfills the tracking table's ``TypeDateIndex`` after an upgrade, the value the
#: host sets on its own functions as ``TRACKING_INDEX_BACKFILL_STATE_MACHINE_ARN``.
#: An extension that calls ``caller_context.studio_run_submissions`` sets that
#: variable from it, and needs ``states:ListExecutions`` on it.
TRACKING_INDEX_BACKFILL_NAME = "TrackingIndexBackfillStateMachineArn"
#: The revision that added the client value ``DataRetentionInDays``.
DATA_RETENTION_REVISION = "7"
#: The client values, published from revision 2: what ``idp-cli`` and the SDK
#: read, with the host values ``InputBucketName``, ``OutputBucketName``,
#: ``ConfigurationBucketName``, ``TestSetBucketName``,
#: ``EvaluationBaselineBucketName`` (a host value from revision 2) and
#: ``TrackingTableName``,
#: to address a host by name without CloudFormation
#: (``idp_sdk._core.stack_info.CONTRACT_RESOURCES``). They are not host values:
#: they have no export, so an extension template cannot read them through the
#: pair, and :func:`template_problems` refuses them. Append only, like the host
#: values.
CLIENT_VALUE_NAMES: Tuple[str, ...] = (
    "DocumentQueueUrl",
    "HITLTableName",
    "LookupFunctionName",
    "StateMachineArn",
    # Revision 3: what the config, Test Studio, chat, attributes and tenancy
    # commands read (issue 2963), published by the API resolver stack.
    # AllowedSignUpEmailDomain is published only when it is not empty, because a
    # parameter's value cannot be.
    "AbortTestRunsResolverFunctionArn",
    "AllowedSignUpEmailDomain",
    "HttpApiEndpoint",
    "IdHelperChatMemoryTableName",
    "ReportingDatabaseName",
    "ReprocessDocumentResolverFunctionArn",
    "ReviewQueuesResolverFunctionArn",
    "TenantGrantSource",
    "TenantIsolationMode",
    "TestResultsResolverFunctionArn",
    "TestRunnerFunctionName",
    "TestSetResolverFunctionName",
    # Revision 7: the host's DataRetentionInDays, the period the SDK's chat keeps
    # the conversation memory it writes, as the host's chat functions do.
    # Published by the API resolver stack.
    "DataRetentionInDays",
)
#: ``/idp/<host>/ExtensionTerraformStateBucketName``: the bucket the host's
#: extension Terraform runner (removed in 0.7.1) kept each extension's state in.
#: Published only by a Terraform host that had the runner; ``idp-feature-cli deploy
#: --terraform --terraform-state runner`` keeps an extension's state there.
RUNNER_STATE_BUCKET_NAME = "ExtensionTerraformStateBucketName"
#: ``/idp/<host>/ExtensionTerraformPermissionsBoundaryArn``: the permissions
#: boundary the runner put on every role an extension created, published beside
#: the state bucket. ``--terraform-state runner`` applies it too, so sharing the
#: runner's state never removes it from those roles.
RUNNER_PERMISSIONS_BOUNDARY_NAME = "ExtensionTerraformPermissionsBoundaryArn"
#: ``/idp/<host>/FeaturePlatformSimulatorControlEndpoint``: the marketplace
#: simulator's IAM-authorized control endpoint (a Lambda function URL), from the
#: host's parameter of the same name, which ``idp-feature-cli`` signs its simulator
#: control calls for (``idp_feature_sdk.simulator_auth``). A contract value from
#: revision 5, like ``HostDeploymentTool``: it has no export, no extension reads
#: it, and a host publishes it only when the parameter is set, because a Parameter
#: Store value cannot be empty. Read its absence as "no control endpoint".
SIMULATOR_CONTROL_ENDPOINT_NAME = "FeaturePlatformSimulatorControlEndpoint"
#: The revision that added :data:`SIMULATOR_CONTROL_ENDPOINT_NAME`.
SIMULATOR_CONTROL_ENDPOINT_REVISION = "5"
#: Every name under ``/idp/<host>/`` that is not a host value.
CONTRACT_NAMES = (
    CONTRACT_VERSION_NAME,
    DEPLOYMENT_TOOL_NAME,
    CONTRACT_REVISION_NAME,
    *CLIENT_VALUE_NAMES,
    RUNNER_STATE_BUCKET_NAME,
    RUNNER_PERMISSIONS_BOUNDARY_NAME,
    SIMULATOR_CONTROL_ENDPOINT_NAME,
)

#: The extension template parameter that selects the source, and its values.
SOURCE_PARAMETER = "HostValueSource"
SOURCE_EXPORTS = "exports"
SOURCE_SSM = "ssm"
SOURCES = (SOURCE_EXPORTS, SOURCE_SSM)
#: The condition every pair is written against.
CONDITION = "HostValuesFromSsm"
#: The template parameter naming the host.
HOST_PARAMETER = "MainStackName"

#: The property of the RegisterFeature custom resource that lists the host values
#: the extension reads; the host stores it in the extension's registration.
REGISTRATION_PROPERTY = "HostValues"

#: CloudFormation's limit on dynamic references in one template.
MAX_DYNAMIC_REFERENCES = 60

_SSM_REFERENCE = re.compile(
    r"^\{\{resolve:ssm:/idp/\$\{MainStackName\}/(?P<name>[A-Za-z0-9]+)\}\}$"
)
_HOST_IMPORT = re.compile(r"^\$\{MainStackName\}-(?P<name>[A-Za-z0-9]+)$")
_ANY_DYNAMIC_REFERENCE = re.compile(r"\{\{resolve:")
_IDP_SSM_REFERENCE = re.compile(r"\{\{resolve:ssm:/idp/")


def parameter_name(host: str, name: str) -> str:
    """The Parameter Store name of one host value of the host ``host``."""
    return f"{ROOT}/{host}/{name}"


def contract_version_parameter(host: str) -> str:
    return parameter_name(host, CONTRACT_VERSION_NAME)


# --------------------------------------------------------------------------- #
# Reading a template with its intrinsic functions intact
# --------------------------------------------------------------------------- #


def load_template_text(text: str) -> Dict[str, Any]:
    """Parse a CloudFormation YAML or JSON template, keeping short-form tags.

    ``!Sub x`` becomes ``{"Fn::Sub": x}`` and ``!Ref x`` becomes ``{"Ref": x}``,
    the same shape the long form parses to, so a check reads either spelling.
    """
    import yaml

    class _Loader(yaml.SafeLoader):
        pass

    def _construct(loader: Any, suffix: str, node: Any) -> Any:
        if isinstance(node, yaml.ScalarNode):
            value: Any = loader.construct_scalar(node)
        elif isinstance(node, yaml.SequenceNode):
            value = loader.construct_sequence(node, deep=True)
        else:
            value = loader.construct_mapping(node, deep=True)
        if suffix == "Ref":
            return {"Ref": value}
        if suffix == "GetAtt" and isinstance(value, str):
            return {"Fn::GetAtt": value.split(".", 1)}
        if suffix == "Condition":
            return {"Condition": value}
        return {f"Fn::{suffix}": value}

    _Loader.add_multi_constructor("!", _construct)
    document = yaml.load(text, Loader=_Loader)  # nosec B506 - _Loader derives from SafeLoader
    return document if isinstance(document, dict) else {}


def load_template(path: Path) -> Dict[str, Any]:
    return load_template_text(Path(path).read_text(encoding="utf-8"))


def _walk(value: Any) -> Iterator[Any]:
    yield value
    if isinstance(value, dict):
        for item in value.values():
            yield from _walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item)


def _strings(value: Any) -> Iterator[str]:
    for node in _walk(value):
        if isinstance(node, str):
            yield node
        elif isinstance(node, dict):
            for key in node:
                if isinstance(key, str):
                    yield key


def _strings_outside(value: Any, skip: Set[int]) -> Iterator[str]:
    """Every string in ``value`` that is not inside a node whose id is in ``skip``."""
    if id(value) in skip:
        return
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                yield key
            yield from _strings_outside(item, skip)
    elif isinstance(value, list):
        for item in value:
            yield from _strings_outside(item, skip)


def _single(value: Any, key: str) -> Any:
    if isinstance(value, dict) and len(value) == 1 and key in value:
        return value[key]
    return None


def _sub_text(value: Any) -> Optional[str]:
    argument = _single(value, "Fn::Sub")
    if isinstance(argument, str):
        return argument
    return None


def _import_name(node: Any) -> Optional[str]:
    """The Sub text of an ``Fn::ImportValue`` node, or None for any other node."""
    if not (isinstance(node, dict) and len(node) == 1 and "Fn::ImportValue" in node):
        return None
    argument = node["Fn::ImportValue"]
    text = _sub_text(argument)
    if text is not None:
        return text
    return argument if isinstance(argument, str) else repr(argument)


#: What the public functions below accept: a loaded template, or the path of one.
TemplateArg = Union[Dict[str, Any], str, "os.PathLike[str]"]


def as_document(template: TemplateArg) -> Dict[str, Any]:
    """A loaded template, from a document or from the path of a template file.

    A ``str`` is read as a path, never as template text (use
    :func:`load_template_text` for that), so a misspelt path is an error rather
    than an empty template that passes every check.
    """
    if isinstance(template, dict):
        return template
    if isinstance(template, (str, os.PathLike)):
        path = Path(template)
        try:
            found = path.is_file()
        except (OSError, ValueError):  # a name too long, or one holding a NUL
            found = False
        if not found:
            shown = str(template)
            raise FileNotFoundError(
                f"no template file at {shown[:120]!r}"
                + ("..." if len(shown) > 120 else "")
                + "; for template text, pass load_template_text(text)"
            )
        return load_template(path)
    raise TypeError(
        "expected a loaded template (dict) or the path of a template file, not "
        f"{type(template).__name__}"
    )


# --------------------------------------------------------------------------- #
# The contract
# --------------------------------------------------------------------------- #


def declares_source_parameter(document: TemplateArg) -> bool:
    """Whether the template accepts ``HostValueSource`` with an ``ssm`` value."""
    document = as_document(document)
    parameter = ((document or {}).get("Parameters") or {}).get(SOURCE_PARAMETER)
    if not isinstance(parameter, dict):
        return False
    return SOURCE_SSM in (parameter.get("AllowedValues") or [])


#: The published manifest.json field naming the sources a template accepts. A host
#: of 0.7.0 or later passes HostValueSource=ssm when it lists ``ssm``.
MANIFEST_FIELD = "hostValueSources"


def manifest_fields(document: TemplateArg) -> Dict[str, Any]:
    """The fields a publisher adds to manifest.json for this template."""
    document = as_document(document)
    if declares_source_parameter(document):
        return {MANIFEST_FIELD: list(SOURCES)}
    return {}


def host_values_read(document: TemplateArg) -> Set[str]:
    """The contract names a template reads through a well-formed pair."""
    document = as_document(document)
    names: Set[str] = set()
    for pair in _pairs(document):
        if pair[0] is not None and pair[0] == pair[1]:
            names.add(pair[0])
    return names


def _pairs(document: Dict[str, Any]) -> Iterator[Tuple[Optional[str], Optional[str]]]:
    """``(ssm name, import name)`` of every ``Fn::If`` on the host-value condition."""
    for node in _walk((document or {}).get("Resources") or {}):
        yield from _pair_of(node)
    for node in _walk((document or {}).get("Outputs") or {}):
        yield from _pair_of(node)


def _pair_of(node: Any) -> Iterator[Tuple[Optional[str], Optional[str]]]:
    arguments = _single(node, "Fn::If")
    if not (isinstance(arguments, list) and len(arguments) == 3):
        return
    if arguments[0] != CONDITION:
        return
    ssm_text = _sub_text(arguments[1])
    ssm_match = _SSM_REFERENCE.match(ssm_text) if ssm_text is not None else None
    import_text = _import_name(arguments[2])
    import_match = _HOST_IMPORT.match(import_text) if import_text is not None else None
    yield (
        ssm_match.group("name") if ssm_match else None,
        import_match.group("name") if import_match else None,
    )


def template_problems(document: TemplateArg) -> List[str]:
    """Every way the template departs from the host-value contract; empty if none."""
    document = as_document(document)
    problems: List[str] = []
    resources_and_outputs = {
        "Resources": (document or {}).get("Resources") or {},
        "Outputs": (document or {}).get("Outputs") or {},
    }
    contract = set(HOST_VALUE_NAMES)

    paired_imports: Set[int] = set()
    paired_references: Set[int] = set()
    pair_count = 0
    for node in _walk(resources_and_outputs):
        arguments = _single(node, "Fn::If")
        if not (isinstance(arguments, list) and len(arguments) == 3):
            continue
        if arguments[0] != CONDITION:
            continue
        pair_count += 1
        ((ssm_name, import_name),) = list(_pair_of(node))
        if ssm_name is None:
            problems.append(
                f"an Fn::If on {CONDITION} whose true branch is not "
                "!Sub '{{resolve:ssm:/idp/${MainStackName}/<Name>}}': "
                f"{arguments[1]!r}"
            )
        if import_name is None:
            problems.append(
                f"an Fn::If on {CONDITION} whose false branch is not "
                "{'Fn::ImportValue': !Sub '${MainStackName}-<Name>'}: "
                f"{arguments[2]!r}"
            )
        if ssm_name and import_name and ssm_name != import_name:
            problems.append(
                f"a host value pair reads {ssm_name} from Parameter Store but "
                f"imports {import_name}; both branches must name the same value"
            )
        for name in {ssm_name, import_name} - {None}:
            if name not in contract:
                problems.append(
                    f"{name} is not a host value a host publishes (the contract "
                    f"names are idp_feature_sdk.host_values.HOST_VALUE_NAMES)"
                )
        paired_imports.add(id(arguments[2]))
        paired_references.add(id(arguments[1]))

    for node in _walk(resources_and_outputs):
        name = _import_name(node)
        if name is None or id(node) in paired_imports:
            continue
        if name.startswith("${MainStackName}-") or name.startswith(
            "${" + HOST_PARAMETER + "}"
        ):
            problems.append(
                f"Fn::ImportValue of the host export {name} outside a "
                f"!If [{CONDITION}, ...] pair; a Terraform host has no exports, so "
                "read it through the pair"
            )

    for text in _strings_outside(resources_and_outputs, paired_references):
        if _IDP_SSM_REFERENCE.search(text):
            problems.append(
                f"a dynamic reference to a host value outside a "
                f"!If [{CONDITION}, ...] pair ({text}); a host of the previous "
                "release publishes no parameters, so the extension would not "
                "install there"
            )

    references = sum(
        len(_ANY_DYNAMIC_REFERENCE.findall(text)) for text in _strings(document)
    )
    if references > MAX_DYNAMIC_REFERENCES:
        problems.append(
            f"{references} dynamic references; CloudFormation accepts at most "
            f"{MAX_DYNAMIC_REFERENCES} in one template"
        )

    if pair_count:
        problems.extend(_source_parameter_problems(document))
    problems.extend(_registration_problems(document))
    return problems


def registered_host_values(document: TemplateArg) -> Dict[str, Any]:
    """``{logical id: HostValues}`` of every resource that declares the property."""
    document = as_document(document)
    out: Dict[str, Any] = {}
    for logical_id, body in ((document or {}).get("Resources") or {}).items():
        properties = (body or {}).get("Properties") if isinstance(body, dict) else None
        if isinstance(properties, dict) and REGISTRATION_PROPERTY in properties:
            out[logical_id] = properties[REGISTRATION_PROPERTY]
    return out


def _registration_problems(document: Dict[str, Any]) -> List[str]:
    """The registration must name every value the template reads, and only contract
    names. It may name more than the pairs do: a value the extension's functions read
    from Parameter Store at run time is read too, and no pair shows it."""
    problems: List[str] = []
    read = host_values_read(document)
    registered = registered_host_values(document)
    if not registered:
        if read:
            problems.append(
                f"the template reads {sorted(read)} but no resource declares "
                f"{REGISTRATION_PROPERTY}; add HostValues: {sorted(read)} to the "
                "RegisterFeature custom resource so the registration records them"
            )
        return problems
    if len(registered) > 1:
        problems.append(
            f"{REGISTRATION_PROPERTY} is declared by {sorted(registered)}; declare it "
            "on the RegisterFeature custom resource only"
        )
    contract = set(HOST_VALUE_NAMES)
    for logical_id, value in registered.items():
        if not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
            problems.append(
                f"{logical_id}.{REGISTRATION_PROPERTY} must be a literal list of "
                f"names, not {value!r}"
            )
            continue
        missing = sorted(read - set(value))
        if missing:
            problems.append(
                f"{logical_id}.{REGISTRATION_PROPERTY} omits {missing}, which the "
                "template reads"
            )
        unknown = sorted(set(value) - contract)
        if unknown:
            problems.append(
                f"{logical_id}.{REGISTRATION_PROPERTY} names {unknown}, which are not "
                "host values a host publishes"
            )
        if len(value) != len(set(value)):
            problems.append(f"{logical_id}.{REGISTRATION_PROPERTY} repeats a name")
    return problems


def _source_parameter_problems(document: Dict[str, Any]) -> List[str]:
    problems: List[str] = []
    parameters = (document or {}).get("Parameters") or {}
    if HOST_PARAMETER not in parameters:
        problems.append(
            f"the template reads host values but declares no {HOST_PARAMETER}"
        )
    parameter = parameters.get(SOURCE_PARAMETER)
    if not isinstance(parameter, dict):
        problems.append(
            f"the template reads host values but declares no {SOURCE_PARAMETER} "
            "parameter"
        )
    else:
        if parameter.get("Type") != "String":
            problems.append(f"{SOURCE_PARAMETER} must be a String")
        if sorted(parameter.get("AllowedValues") or []) != sorted(SOURCES):
            problems.append(
                f"{SOURCE_PARAMETER} must allow exactly {list(SOURCES)}, not "
                f"{parameter.get('AllowedValues')!r}"
            )
        if parameter.get("Default") != SOURCE_EXPORTS:
            problems.append(
                f"{SOURCE_PARAMETER} must default to {SOURCE_EXPORTS!r}: a host of "
                "the previous release has no parameters and its installer never "
                "passes this one"
            )
    condition = ((document or {}).get("Conditions") or {}).get(CONDITION)
    expected = {"Fn::Equals": [{"Ref": SOURCE_PARAMETER}, SOURCE_SSM]}
    if condition != expected:
        problems.append(
            f"the condition {CONDITION} must be "
            f"!Equals [!Ref {SOURCE_PARAMETER}, {SOURCE_SSM}], not {condition!r}"
        )
    return problems


# --------------------------------------------------------------------------- #
# Choosing the source at install time
# --------------------------------------------------------------------------- #

#: Marks of a Terraform deployment's label stack (idp_common.utils.terraform_stack);
#: restated because this package depends on boto3 alone.
TERRAFORM_DESCRIPTION_MARK = "(Terraform)"
TERRAFORM_DIRECTORY_OUTPUT = "TerraformResourceDirectory"


class HostValueSourceError(RuntimeError):
    """The installer cannot choose a source the extension would install with."""


def host_values_arn(*, partition: str, region: str, account: str, host: str) -> str:
    """The ARN pattern that covers every host value of ``host``."""
    return f"arn:{partition}:ssm:{region}:{account}:parameter{ROOT}/{host}/*"


#: The principal an AccessDenied message names ("User: <arn> is not authorized").
_DENIED_PRINCIPAL = re.compile(r"User: (arn:[^\s]+) is not authorized")
_ARN_ACCOUNT = re.compile(r"^arn:[^:]+:[^:]+:[^:]*:(\d{12}):")


def _denied_identity(exc: Exception, sts: Any) -> Tuple[str, str]:
    """``(identity ARN, account)`` of the principal a read was refused for.

    STS first, because it names the caller whatever the error text says; then the
    principal the AccessDenied message names. Either may be unavailable (STS
    unreachable, a message without the principal), and the parts that are unknown
    are returned as placeholders rather than guessed.
    """
    arn = ""
    if sts is not None:
        try:
            caller = sts.get_caller_identity()
            arn = str(caller.get("Arn") or "")
            if arn and caller.get("Account"):
                return arn, str(caller["Account"])
        except Exception:  # the message falls back to the error text
            arn = ""
    if not arn:
        message = str(getattr(exc, "response", {}).get("Error", {}).get("Message", ""))
        found = _DENIED_PRINCIPAL.search(message or str(exc))
        arn = found.group(1) if found else ""
    account = _ARN_ACCOUNT.match(arn)
    return arn, account.group(1) if account else "<account>"


#: The installers :func:`access_denied_message` words its last sentence for.
INSTALLER_CLOUDFORMATION = "cloudformation"
INSTALLER_TERRAFORM = "terraform"


def access_denied_message(
    *,
    host: str,
    code: str,
    partition: str,
    region: str,
    identity: str,
    account: str,
    installer: str = INSTALLER_CLOUDFORMATION,
) -> str:
    """The refusal for a host-value read the deploying identity may not make.

    It names the action, the ARN it must cover and the identity that lacked it,
    and says why the install stops rather than reading exports: falling back would
    install an extension on a Terraform host that it could not read values from.
    """
    who = identity or "The identity running the install (STS did not name it)"
    arn = host_values_arn(
        partition=partition, region=region, account=account, host=host
    )
    if installer == INSTALLER_TERRAFORM:
        tail = (
            "Terraform then reads each value as this identity, with the same "
            "permission."
        )
    else:
        tail = (
            "A CloudFormation service role passed with --role-arn does not make "
            "this read. Without one, CloudFormation also resolves the values as "
            "this identity, which then also needs ssm:GetParameters on the same ARN."
        )
    return (
        f"cannot read {contract_version_parameter(host)} ({code}). {who} needs "
        f"ssm:GetParameter on {arn} to choose where the extension reads the host's "
        "values. Grant it and run the command again. The install does not fall back "
        "to the host's exports, because a Terraform host has none and the extension "
        f"would install unable to read its values. {tail}"
    )


def published_contract_version(
    ssm: Any,
    host: str,
    *,
    sts: Any = None,
    installer: str = INSTALLER_CLOUDFORMATION,
) -> Optional[str]:
    """``/idp/<host>/ContractVersion``, or None when the host publishes no set.

    Read with ``ssm:GetParameter`` alone, so it answers in an account that denies
    CloudFormation. Any error other than the parameter being absent is raised as
    :class:`HostValueSourceError`: an unreadable set is not an absent one, and
    reading it as absent would install the extension against exports. An
    AccessDenied names the permission, the ARN it must cover (partition and Region
    from the ``ssm`` client) and the identity that lacked it, which ``sts`` (an STS
    client, optional) is asked for; ``installer`` words the advice for the
    CloudFormation or the Terraform install.
    """
    name = contract_version_parameter(host)
    try:
        response = ssm.get_parameter(Name=name)
    except Exception as exc:  # botocore ClientError, read by its code
        code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
        if code == "ParameterNotFound":
            return None
        if code.startswith("AccessDenied"):
            meta = getattr(ssm, "meta", None)
            identity, account = _denied_identity(exc, sts)
            raise HostValueSourceError(
                access_denied_message(
                    host=host,
                    code=code,
                    partition=str(getattr(meta, "partition", "") or "<partition>"),
                    region=str(getattr(meta, "region_name", "") or "<region>"),
                    identity=identity,
                    account=account,
                    installer=installer,
                )
            ) from exc
        raise HostValueSourceError(
            f"cannot read {name} ({code or type(exc).__name__}); retry, since an "
            "unreadable set is not read as an absent one"
        ) from exc
    return str((response.get("Parameter") or {}).get("Value") or "")


def _read_optional(ssm: Any, name: str) -> Optional[str]:
    """The value of the parameter ``name``, or None when it does not exist. Any
    other error is raised as :class:`HostValueSourceError`, because an unreadable
    value is not an absent one."""
    try:
        response = ssm.get_parameter(Name=name)
    except Exception as exc:  # botocore ClientError, read by its code
        code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
        if code == "ParameterNotFound":
            return None
        raise HostValueSourceError(
            f"cannot read {name} ({code or type(exc).__name__}); the installer "
            "reads it with ssm:GetParameter, as it reads the host's contract "
            "version"
        ) from exc
    return str((response.get("Parameter") or {}).get("Value") or "") or None


def published_contract_revision(ssm: Any, host: str) -> int:
    """``/idp/<host>/ContractRevision`` as a number; 1 when the host does not
    publish it (a host of 0.7.0). Raises :class:`HostValueSourceError` when it
    cannot be read or is not a number."""
    name = parameter_name(host, CONTRACT_REVISION_NAME)
    value = _read_optional(ssm, name)
    if value is None:
        return 1
    try:
        return int(value)
    except ValueError:
        raise HostValueSourceError(f"{name} is {value!r}, not a number") from None


def published_simulator_control_endpoint(ssm: Any, host: str) -> Optional[str]:
    """The marketplace simulator's IAM-authorized control endpoint the host
    publishes (:data:`SIMULATOR_CONTROL_ENDPOINT_NAME`), without a trailing slash,
    or None when it publishes none: a host of a contract revision earlier than
    :data:`SIMULATOR_CONTROL_ENDPOINT_REVISION`, or one whose parameter is empty.
    Read only from a host whose ``ContractRevision`` is that revision or later.
    Raises :class:`HostValueSourceError` when either parameter cannot be read."""
    if published_contract_revision(ssm, host) < int(
        SIMULATOR_CONTROL_ENDPOINT_REVISION
    ):
        return None
    value = _read_optional(ssm, parameter_name(host, SIMULATOR_CONTROL_ENDPOINT_NAME))
    return (value or "").strip().rstrip("/") or None


def published_logging_bucket(ssm: Any, host: str) -> Optional[str]:
    """The host's access-log bucket (the host value ``LoggingBucketName``), or None
    when the host does not publish it: a host of a contract revision earlier than
    :data:`LOGGING_BUCKET_REVISION`, or one with no logging bucket. Read, as the
    compatibility rule says, only from a host whose ``ContractRevision`` is that
    revision or later. Raises :class:`HostValueSourceError` when either parameter
    cannot be read."""
    if published_contract_revision(ssm, host) < int(LOGGING_BUCKET_REVISION):
        return None
    return _read_optional(ssm, parameter_name(host, LOGGING_BUCKET_NAME))


def published_reporting_bucket_kms_key(ssm: Any, host: str) -> Optional[str]:
    """The KMS key that encrypts the host's reporting bucket (the host value
    ``ReportingBucketKmsKeyArn``), or None when the host does not publish it: a host
    of a contract revision earlier than :data:`REPORTING_BUCKET_KMS_KEY_REVISION`,
    one with no reporting bucket, or one given an existing bucket without its key.
    Read only from a host whose
    ``ContractRevision`` is that revision or later, as the compatibility rule says.
    Raises :class:`HostValueSourceError` when either parameter cannot be read."""
    if published_contract_revision(ssm, host) < int(REPORTING_BUCKET_KMS_KEY_REVISION):
        return None
    return _read_optional(ssm, parameter_name(host, REPORTING_BUCKET_KMS_KEY_NAME))


def published_tracking_index_backfill(ssm: Any, host: str) -> Optional[str]:
    """The host's tracking-index backfill state machine (the host value
    ``TrackingIndexBackfillStateMachineArn``), or None when the host does not
    publish it: a host of a contract revision earlier than
    :data:`TRACKING_INDEX_BACKFILL_REVISION`, or one deployed without it. Read only
    from a host whose ``ContractRevision`` is that revision or later. Raises
    :class:`HostValueSourceError` when either parameter cannot be read."""
    if published_contract_revision(ssm, host) < int(TRACKING_INDEX_BACKFILL_REVISION):
        return None
    return _read_optional(ssm, parameter_name(host, TRACKING_INDEX_BACKFILL_NAME))


def published_deployment_tool(ssm: Any, host: str) -> Optional[str]:
    """``/idp/<host>/HostDeploymentTool`` (``cloudformation`` or ``terraform``), or
    None when the host does not publish it (or publishes another value). Read with
    ``ssm:GetParameter`` alone; an unreadable parameter is reported as None too,
    because the answer is advisory and every caller has a fallback."""
    try:
        response = ssm.get_parameter(Name=parameter_name(host, DEPLOYMENT_TOOL_NAME))
    except Exception:  # noqa: BLE001 - absent or unreadable: unknown
        return None
    value = str((response.get("Parameter") or {}).get("Value") or "")
    return value if value in DEPLOYMENT_TOOLS else None


def is_terraform_label(stack: Optional[Dict[str, Any]]) -> bool:
    if not stack:
        return False
    outputs = {o.get("OutputKey") for o in stack.get("Outputs") or []}
    return (
        TERRAFORM_DESCRIPTION_MARK in str(stack.get("Description") or "")
        and TERRAFORM_DIRECTORY_OUTPUT in outputs
    )


def choose_source(
    *,
    host: str,
    template_accepts_source: bool,
    contract_version: Optional[str],
    host_stack: Optional[Dict[str, Any]],
) -> Optional[str]:
    """The ``HostValueSource`` to install with, or None to pass no value.

    * The host publishes the set: ``ssm``, whether it is a CloudFormation or a
      Terraform host.
    * It publishes none and is a CloudFormation stack of an earlier release:
      ``exports``, which that host has.
    * It publishes none and is a Terraform deployment, or has no stack at all:
      refused. A Terraform host has no exports to fall back to.
    * The template has no ``HostValueSource`` (an extension published before
      0.7.0): None, so it imports exports as before, on a CloudFormation host
      only; on a Terraform host it is refused.

    ``host_stack`` is the host's ``DescribeStacks`` entry, or None when there is no
    stack of that name. When the host publishes the set and the template accepts
    the switch, it is not consulted: ``ssm`` does not depend on it.
    """
    if contract_version is not None and contract_version != CONTRACT_VERSION:
        raise HostValueSourceError(
            f"host {host} publishes host-value contract version {contract_version!r}; "
            f"this idp-feature-cli reads version {CONTRACT_VERSION}. Upgrade "
            "idp-feature-cli."
        )
    # A Terraform deployment creates no exports, with or without its label stack.
    terraform = host_stack is None or is_terraform_label(host_stack)
    if contract_version is None:
        if host_stack is None:
            raise HostValueSourceError(
                f"host {host} publishes no host values "
                f"({contract_version_parameter(host)} is absent) and has no "
                "CloudFormation stack of that name. Check the host name and Region; "
                "a Terraform host must be 0.7.0 or later."
            )
        if terraform:
            raise HostValueSourceError(
                f"host {host} is a Terraform deployment that publishes no host values "
                f"({contract_version_parameter(host)} is absent), and a Terraform "
                "host has no exports to read instead. Upgrade the host to 0.7.0 or "
                "later."
            )
        return SOURCE_EXPORTS if template_accepts_source else None
    if not template_accepts_source:
        if terraform:
            raise HostValueSourceError(
                "this extension's template reads host values only through exports, "
                f"and host {host} is a Terraform deployment, which has none. Install "
                "a release of the extension that declares HostValueSource."
            )
        return None
    return SOURCE_SSM
