"""Hand-written CloudFormation -> hashicorp/aws mappings: data family.

Glue (the reporting database, its tables, the document-sections crawler and its
security configuration), the Bedrock knowledge base and its data sources, the
OpenSearch Serverless collection and its policies, and the GuardDuty malware
protection plan.

See ``aws_mappers`` for the spec format and ``mapper_registry`` for the
adoption contract every type here must meet. Every type here was ``awscc`` in
earlier releases, so each mapper declares the import id of the resource it
writes, as a template over the old ``awscc`` resource's state attributes.

Beyond ``aws_mappers.render_spec``'s spec kinds, :func:`_render` understands:

* ``("role_name", tf)``: an IAM role given by ``GetAtt <Role>.Arn`` is written
  by name (the role's ``Ref``), the form the service stores.
* ``("cond_sub", tf, key)``: an object property, possibly behind ``Fn::If``,
  whose one sub-property ``key`` becomes a plain attribute (``null`` on an
  ``AWS::NoValue`` branch).
* ``("one_block", tf, spec)``: a CloudFormation list the provider holds as a
  single block; more than one element fails the translation.
* ``("dynamic", tf, spec)``: a list of blocks that may be an expression (a
  custom resource's output); rendered as a ``dynamic`` block.
* ``("obj_list", tf, spec)``: an object the provider holds as a list attribute
  of one object (``[{ ... }]``), at any depth.
* ``BLOCK_DEFAULTS``: ``("block_defaults", {tf block: [body lines]})``, blocks
  written when the template leaves them unset and the provider requires them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import hcl
from .aws_mappers import (
    DEFAULTS,
    Lifecycle,
    SpecMapper,
    _if_leaves,
    default_name,
    generated_name_lifecycle,
    render_spec,
    translator_lifecycle,
)
from .translate import NO_VALUE, TranslationError, is_intrinsic

if TYPE_CHECKING:
    from .aws_mappers import Spec
    from .translate import Plan, Translator

BLOCK_DEFAULTS = "__block_defaults__"
_OWN_KINDS = (
    "block",
    "blocks",
    "flatten",
    "role_name",
    "cond_sub",
    "one_block",
    "dynamic",
    "obj_list",
)


# ------------------------------------------------------------------ renderer
def _cond(tr: Translator, v: Any, leaf) -> str:
    """``leaf(value)`` per branch of a possibly conditional value."""
    if isinstance(v, dict) and set(v) == {"Fn::If"}:
        cond, a, b = v["Fn::If"]
        return f"({tr.cond_ref(cond)} ? {_cond(tr, a, leaf)} : {_cond(tr, b, leaf)})"
    if v == NO_VALUE:
        return "null"
    return leaf(v)


def _render(tr: Translator, spec: Spec, props: dict[str, Any], where: str) -> list[str]:
    lines: list[str] = []
    set_attrs: set[str] = set()
    for k, v in props.items():
        entry = spec.get(k)
        if entry is None:
            raise TranslationError(f"{where}: unmapped property {k!r}")
        kind = entry[0]
        if kind not in _OWN_KINDS:
            # A kind render_spec owns: let it render this one property.
            lines.extend(render_spec(tr, {k: entry}, {k: v}, where))
            set_attrs.add(entry[1])
            continue
        if kind != "flatten":
            set_attrs.add(entry[1])
        if kind == "flatten":
            if is_intrinsic(v):
                raise TranslationError(f"{where}.{k}: must be a literal object")
            lines.extend(_render(tr, entry[1], v, f"{where}.{k}"))
        elif kind == "block":
            lines.append(_block(tr, entry[1], entry[2], v, f"{where}.{k}"))
        elif kind == "blocks":
            if is_intrinsic(v):
                raise TranslationError(f"{where}.{k}: block list must be literal")
            for i, item in enumerate(v):
                lines.append(_block(tr, entry[1], entry[2], item, f"{where}.{k}[{i}]"))
        elif kind == "one_block":
            if is_intrinsic(v) or not isinstance(v, list) or len(v) != 1:
                raise TranslationError(
                    f"{where}.{k}: the provider holds exactly one {entry[1]} block; "
                    "the template must give a literal list of one"
                )
            lines.append(_block(tr, entry[1], entry[2], v[0], f"{where}.{k}[0]"))
        elif kind == "role_name":
            lines.append(f"{entry[1]} = {tr.expr(tr._role_name(v))}")
        elif kind == "cond_sub":
            key = entry[2]

            def leaf(x: Any, key: str = key, k: str = k) -> str:
                if not isinstance(x, dict) or set(x) != {key}:
                    raise TranslationError(f"{where}.{k}: expected only {key}")
                return tr.expr(x[key])

            lines.append(f"{entry[1]} = {_cond(tr, v, leaf)}")
        elif kind == "dynamic":
            lines.append(_dynamic(tr, entry[1], entry[2], v, f"{where}.{k}"))
        elif kind == "obj_list":
            lines.append(f"{entry[1]} = {_obj_list(tr, entry[2], v, f'{where}.{k}')}")
    for tf_attr, value in spec.get(DEFAULTS, ("", {}))[1].items():
        if tf_attr not in set_attrs:
            lines.append(f"{tf_attr} = {value}")
    for tf_block, body in spec.get(BLOCK_DEFAULTS, ("", {}))[1].items():
        if tf_block not in set_attrs:
            lines.append(
                hcl.block(tf_block, list(body)).rstrip() if body else f"{tf_block} {{}}"
            )
    return lines


def _block(tr: Translator, name: str, spec: Spec, v: Any, where: str) -> str:
    """``aws_mappers._block`` over :func:`_render`: one block, or one dynamic
    block per ``Fn::If`` branch that has a value (the guards exclude each
    other, so at most one renders)."""
    if isinstance(v, dict) and set(v) == {"Fn::If"}:
        out = []
        for guard, value in _if_leaves(tr, v, []):
            if is_intrinsic(value):
                raise TranslationError(f"{where}: block value must be literal")
            body = _render(tr, spec, value, where)
            out.append(
                hcl.block(
                    f'dynamic "{name}"',
                    [
                        f"for_each = ({guard}) ? [1] : []",
                        hcl.block("content", body).rstrip(),
                    ],
                ).rstrip()
            )
        return "\n".join(out)
    if is_intrinsic(v):
        raise TranslationError(f"{where}: block value must be literal")
    return hcl.block(name, _render(tr, spec, v, where)).rstrip()


def _dynamic(tr: Translator, name: str, spec: Spec, v: Any, where: str) -> str:
    """A list of blocks; when the list is an expression (a custom resource's
    output, JSON objects keyed as CloudFormation keys them), one block per
    element, each attribute read from the element by its CloudFormation key."""
    if isinstance(v, list):
        return "\n".join(
            _block(tr, name, spec, item, f"{where}[{i}]") for i, item in enumerate(v)
        )
    content = []
    for cfn_key, entry in spec.items():
        if entry[0] != "attr":
            raise TranslationError(f"{where}: dynamic {name} takes plain attributes")
        content.append(f"{entry[1]} = {name}.value[{hcl.string(cfn_key)}]")
    return hcl.block(
        f'dynamic "{name}"',
        [f"for_each = {tr.expr(v)}", hcl.block("content", content).rstrip()],
    ).rstrip()


def _obj_list(tr: Translator, spec: Spec, v: Any, where: str) -> str:
    if is_intrinsic(v) or not isinstance(v, dict):
        raise TranslationError(f"{where}: must be a literal object")
    items: list[tuple[str, str]] = []
    for k, x in v.items():
        entry = spec.get(k)
        if entry is None:
            raise TranslationError(f"{where}: unmapped property {k!r}")
        if entry[0] == "attr":
            items.append((entry[1], tr.expr(x)))
        elif entry[0] == "obj_list":
            items.append((entry[1], _obj_list(tr, entry[2], x, f"{where}.{k}")))
        else:
            raise AssertionError(entry[0])
    return hcl.lst([hcl.obj(items)])


# ------------------------------------------------------------ name stability
_SUB_REF = re.compile(r"\$\{([A-Za-z0-9]+)\.[A-Za-z0-9.]+\}")


def _getatt_targets(v: Any) -> set[str]:
    """Logical ids a value reads an attribute of (GetAtt, or ${X.Attr} in Sub)."""
    out: set[str] = set()
    if isinstance(v, dict):
        if set(v) == {"Fn::GetAtt"}:
            arg = v["Fn::GetAtt"]
            out.add(arg.split(".", 1)[0] if isinstance(arg, str) else arg[0])
            return out
        if set(v) == {"Fn::Sub"}:
            arg = v["Fn::Sub"]
            text, names = (arg, {}) if isinstance(arg, str) else (arg[0], arg[1])
            out |= {m.group(1) for m in _SUB_REF.finditer(text)} - set(names)
            for x in names.values():
                out |= _getatt_targets(x)
            return out
        for x in v.values():
            out |= _getatt_targets(x)
    elif isinstance(v, list):
        for x in v:
            out |= _getatt_targets(x)
    return out


def lowercased_stack_name(tr: Translator, v: Any) -> bool:
    """Whether ``v`` reads a ``Custom::GetLowercase`` of the stack name.

    That handler lowercases its ``InputString``, and the stack name is fixed for
    a deployment, so its output never changes. It is unknown at plan whenever the
    invocation re-runs, though, so a force-new argument built from it would
    replace the resource on such a run, where CloudFormation, which sees the
    handler's answer, changes nothing."""
    for lid in _getatt_targets(v):
        plan = tr.plans.get(lid)
        if plan is None or plan.cfn_type != "Custom::GetLowercase":
            continue
        if plan.props.get("InputString") == {"Ref": "AWS::StackName"}:
            return True
    return False


STABLE_NAME_REASON = (
    "{attr}: made from Custom::GetLowercase of the stack name, which a deployment "
    "cannot change; force-new, so an output unknown at plan (the invocation "
    "re-running) would otherwise replace the resource"
)


# -------------------------------------------------------------------- mapper
@dataclass
class DataMapper(SpecMapper):
    """:class:`SpecMapper` rendering through :func:`_render`.

    ``stable_name``: the CloudFormation name property (top level, or a dotted
    path) and the provider attribute it maps to; when the template builds it from
    :func:`lowercased_stack_name`, the attribute is kept with ``ignore_changes``.
    """

    stable_name: tuple[str, str] | None = None

    def emit(self, tr: Translator, plan: Plan, res: dict[str, Any]) -> str:
        props = dict(plan.props)
        lines = _render(tr, self.spec, props, plan.logical_id)
        life = Lifecycle()
        if self.required_name:
            cfn_prop, tf_attr, limit = self.required_name
            if cfn_prop not in props:
                lines.insert(
                    0,
                    f"{tf_attr} = "
                    f"{default_name(plan.logical_id, limit, self.global_name)}",
                )
                generated_name_lifecycle(tr, plan, tf_attr, life)
        if self.stable_name:
            path, tf_attr = self.stable_name
            value: Any = props
            for part in path.split("."):
                value = value.get(part) if isinstance(value, dict) else None
            if value is not None and lowercased_stack_name(tr, value):
                life.ignore([tf_attr], STABLE_NAME_REASON.format(attr=tf_attr))
        head, tail = tr.meta_lines(plan, res)
        if self.ignore_changes:
            life.ignore(self.ignore_changes, self.ignore_reason)
        keys = translator_lifecycle(tr, plan, self.spec, head, life)
        return keys + hcl.block(
            f'resource "{self.tf_type}" "{plan.name}"',
            head + lines + tail + life.lines(),
        )


# ---------------------------------------------------------------------- Glue
# Ref is the database name. The provider's id is "<catalog id>:<name>", which is
# also its import id. catalog_id and name are force-new, as DatabaseName is
# create-only in CloudFormation; the template's name is GetLowercase of the stack
# name (stable_name), so a re-run of that invocation does not replace the
# database and, through database_name, every table and the crawler.
GLUE_DATABASE = DataMapper(
    tf_type="aws_glue_catalog_database",
    ref_attr="name",
    attrs={},
    spec={
        "CatalogId": ("attr", "catalog_id"),
        "DatabaseInput": (
            "flatten",
            {
                "Name": ("attr", "name"),
                "Description": ("attr", "description"),
            },
        ),
    },
    import_id="{catalog_id}:{database_input.name}",
    stable_name=("DatabaseInput.Name", "name"),
)

# Ref is the table name (AWSCC_REF_ATTR has "name" for the awscc path). The
# import id is "<catalog id>:<database>:<table>"; the old resource's
# table_input.name is read rather than its computed name, which the template
# never sets. catalog_id, database_name and name are force-new, as CatalogId,
# DatabaseName and Name are create-only. parameters, storage_descriptor and the
# nested columns' and SerDe's parameters are Optional+Computed in the provider,
# so a value Glue holds and the template does not set is no diff; everything the
# templates set is written as set, partition keys and columns in template order
# (both are lists in the provider and in Glue).
GLUE_TABLE = DataMapper(
    tf_type="aws_glue_catalog_table",
    ref_attr="name",
    attrs={},
    spec={
        "CatalogId": ("attr", "catalog_id"),
        "DatabaseName": ("attr", "database_name"),
        "TableInput": (
            "flatten",
            {
                "Name": ("attr", "name"),
                "Description": ("attr", "description"),
                "TableType": ("attr", "table_type"),
                "Parameters": ("map", "parameters"),
                "PartitionKeys": (
                    "blocks",
                    "partition_keys",
                    {
                        "Name": ("attr", "name"),
                        "Type": ("attr", "type"),
                        "Comment": ("attr", "comment"),
                    },
                ),
                "StorageDescriptor": (
                    "block",
                    "storage_descriptor",
                    {
                        "Location": ("attr", "location"),
                        "InputFormat": ("attr", "input_format"),
                        "OutputFormat": ("attr", "output_format"),
                        "Compressed": ("attr", "compressed"),
                        "SerdeInfo": (
                            "block",
                            "ser_de_info",
                            {"SerializationLibrary": ("attr", "serialization_library")},
                        ),
                        "Columns": (
                            "blocks",
                            "columns",
                            {
                                "Name": ("attr", "name"),
                                "Type": ("attr", "type"),
                                "Comment": ("attr", "comment"),
                            },
                        ),
                    },
                ),
            },
        ),
    },
    import_id="{catalog_id}:{database_name}:{table_input.name}",
)

# Ref is the name, as is the provider's id and import id. Every argument is
# force-new, as every property is create-only in CloudFormation. The provider
# requires a CloudWatch and a job-bookmarks block, which CloudFormation leaves
# out; empty blocks take the provider's default mode, DISABLED, what Glue applies
# to a configuration created without them. The provider reads a section Glue
# returns as absent back as an empty list, which against the empty block would
# replace the configuration, so the two are ignore_changes; the template sets
# neither (an unmapped property would fail the translation), so nothing a
# template says is lost by it.
GLUE_SECURITY_CONFIGURATION = DataMapper(
    tf_type="aws_glue_security_configuration",
    ref_attr="name",
    attrs={},
    required_name=("Name", "name", 255),
    spec={
        "Name": ("attr", "name"),
        "EncryptionConfiguration": (
            "block",
            "encryption_configuration",
            {
                "S3Encryptions": (
                    "one_block",
                    "s3_encryption",
                    {
                        "S3EncryptionMode": ("attr", "s3_encryption_mode"),
                        "KmsKeyArn": ("attr", "kms_key_arn"),
                    },
                ),
                BLOCK_DEFAULTS: (
                    "block_defaults",
                    {"cloudwatch_encryption": [], "job_bookmarks_encryption": []},
                ),
            },
        ),
    },
    ignore_changes=(
        "encryption_configuration[0].cloudwatch_encryption",
        "encryption_configuration[0].job_bookmarks_encryption",
    ),
    ignore_reason=(
        "cloudwatch_encryption, job_bookmarks_encryption: required by the provider, "
        "unset in the template (DISABLED); Glue may return them absent, which reads "
        "as a force-new difference"
    ),
    import_id="{name}",
)

# Ref is the crawler name, as is the provider's id and import id. Role:
# AWSCC_PROPERTY_FIXUPS rewrote the template's role ARN to the role's name for
# awscc, because Glue returns the name; the same rewrite is kept here
# (role_name), so the configuration equals what Glue returns and the re-plan is
# empty without relying on the provider's ARN-vs-name diff suppression (which
# compares against an ARN with no role path only). Configuration is JSON text;
# the provider normalises it and compares it as JSON, so the template's
# formatting is no diff. Schedule's one sub-property is the provider's schedule
# string. name and database_name are force-new; Name is create-only.
GLUE_CRAWLER = DataMapper(
    tf_type="aws_glue_crawler",
    ref_attr="name",
    attrs={},
    required_name=("Name", "name", 255),
    spec={
        "Name": ("attr", "name"),
        "Description": ("attr", "description"),
        "Role": ("role_name", "role"),
        "DatabaseName": ("attr", "database_name"),
        "CrawlerSecurityConfiguration": ("attr", "security_configuration"),
        "TablePrefix": ("attr", "table_prefix"),
        "Configuration": ("attr", "configuration"),
        "Schedule": ("cond_sub", "schedule", "ScheduleExpression"),
        "Targets": (
            "flatten",
            {"S3Targets": ("blocks", "s3_target", {"Path": ("attr", "path")})},
        ),
        "SchemaChangePolicy": (
            "block",
            "schema_change_policy",
            {
                "UpdateBehavior": ("attr", "update_behavior"),
                "DeleteBehavior": ("attr", "delete_behavior"),
            },
        ),
    },
    import_id="{name}",
)


# ------------------------------------------------------------------- Bedrock
# Ref is the knowledge base id, which is the provider's id and its import id.
# knowledge_base_configuration and storage_configuration are force-new, every
# nested argument with them, as both are create-only in CloudFormation. The
# vector configuration's embedding_model_configuration and
# supplemental_data_storage_configuration are blocks the template does not set
# (an unmapped property fails the translation) and the service may fill in on
# read; a block present in state and absent from the configuration would replace
# the knowledge base, so both are ignore_changes. Tags reach it through
# default_tags and update in place.
_KB_VECTOR = "knowledge_base_configuration[0].vector_knowledge_base_configuration[0]"
BEDROCK_KNOWLEDGE_BASE = DataMapper(
    tf_type="aws_bedrockagent_knowledge_base",
    ref_attr="id",
    attrs={"KnowledgeBaseId": "id", "KnowledgeBaseArn": "arn"},
    required_name=("Name", "name", 100),
    spec={
        "Name": ("attr", "name"),
        "Description": ("attr", "description"),
        "RoleArn": ("role_arn", "role_arn"),
        "KnowledgeBaseConfiguration": (
            "block",
            "knowledge_base_configuration",
            {
                "Type": ("attr", "type"),
                "VectorKnowledgeBaseConfiguration": (
                    "block",
                    "vector_knowledge_base_configuration",
                    {"EmbeddingModelArn": ("attr", "embedding_model_arn")},
                ),
            },
        ),
        "StorageConfiguration": (
            "block",
            "storage_configuration",
            {
                "Type": ("attr", "type"),
                "OpensearchServerlessConfiguration": (
                    "block",
                    "opensearch_serverless_configuration",
                    {
                        "CollectionArn": ("attr", "collection_arn"),
                        "VectorIndexName": ("attr", "vector_index_name"),
                        "FieldMapping": (
                            "block",
                            "field_mapping",
                            {
                                "MetadataField": ("attr", "metadata_field"),
                                "TextField": ("attr", "text_field"),
                                "VectorField": ("attr", "vector_field"),
                            },
                        ),
                    },
                ),
            },
        ),
    },
    ignore_changes=(
        f"{_KB_VECTOR}.embedding_model_configuration",
        f"{_KB_VECTOR}.supplemental_data_storage_configuration",
    ),
    ignore_reason=(
        "embedding_model_configuration, supplemental_data_storage_configuration: "
        "not set by the template and force-new; a value the service returns for "
        "them must not replace the knowledge base"
    ),
    import_id="{knowledge_base_id}",
)

# GetAtt DataSourceId is data_source_id. CloudFormation's Ref is
# "<knowledge base id>|<data source id>"; the provider's id is
# "<data source id>,<knowledge base id>", so no attribute holds Ref's value and
# Ref fails the translation (no template uses it; the resource directory leaves
# the data source out). The import id is "<data source id>,<knowledge base id>".
# KnowledgeBaseId is a STABLE_CUSTOM_OUTPUTS entry for both data sources:
# translator_lifecycle writes the terraform_data key under the awscc path's name
# (<name>_knowledge_base_id_key), ignore_changes on knowledge_base_id and
# replace_triggered_by the key. name and vector_ingestion_configuration (with
# everything in it) are force-new, as ChunkingConfiguration is create-only.
# SeedUrls is GetSeedUrlsG2's output, a list of {"Url": ...}: one seed_urls block
# per element.
_CHUNKING: Spec = {
    "ChunkingStrategy": ("attr", "chunking_strategy"),
    "FixedSizeChunkingConfiguration": (
        "block",
        "fixed_size_chunking_configuration",
        {
            "MaxTokens": ("attr", "max_tokens"),
            "OverlapPercentage": ("attr", "overlap_percentage"),
        },
    ),
}
BEDROCK_DATA_SOURCE = DataMapper(
    tf_type="aws_bedrockagent_data_source",
    # CloudFormation's Ref is "<knowledge base id>|<data source id>"; the
    # provider's id is "<data source id>,<knowledge base id>".
    ref_attr=("id", 'join("|", reverse(split(",", %s)))'),
    attrs={"DataSourceId": "data_source_id"},
    required_name=("Name", "name", 100),
    spec={
        "Name": ("attr", "name"),
        "Description": ("attr", "description"),
        "KnowledgeBaseId": ("attr", "knowledge_base_id"),
        "DataDeletionPolicy": ("attr", "data_deletion_policy"),
        "DataSourceConfiguration": (
            "block",
            "data_source_configuration",
            {
                "Type": ("attr", "type"),
                "S3Configuration": (
                    "block",
                    "s3_configuration",
                    {
                        "BucketArn": ("attr", "bucket_arn"),
                        "InclusionPrefixes": ("attr", "inclusion_prefixes"),
                    },
                ),
                "WebConfiguration": (
                    "block",
                    "web_configuration",
                    {
                        "CrawlerConfiguration": (
                            "block",
                            "crawler_configuration",
                            {
                                "CrawlerLimits": (
                                    "block",
                                    "crawler_limits",
                                    {"RateLimit": ("attr", "rate_limit")},
                                ),
                                "Scope": ("attr", "scope"),
                            },
                        ),
                        "SourceConfiguration": (
                            "block",
                            "source_configuration",
                            {
                                "UrlConfiguration": (
                                    "block",
                                    "url_configuration",
                                    {
                                        "SeedUrls": (
                                            "dynamic",
                                            "seed_urls",
                                            {"Url": ("attr", "url")},
                                        )
                                    },
                                )
                            },
                        ),
                    },
                ),
            },
        ),
        "VectorIngestionConfiguration": (
            "block",
            "vector_ingestion_configuration",
            {
                "ChunkingConfiguration": (
                    "block",
                    "chunking_configuration",
                    _CHUNKING,
                )
            },
        ),
    },
    import_id="{data_source_id},{knowledge_base_id}",
)


# ---------------------------------------------------- OpenSearch Serverless
# Ref is the collection id, which is the provider's id and its import id. Name
# is a STABLE_CUSTOM_OUTPUTS entry: translator_lifecycle writes the
# terraform_data key under the awscc path's name (oss_collection_name_key),
# ignore_changes on name and replace_triggered_by the key. awscc kept tags with
# ignore_changes because the registry makes them create-only; the provider tags
# the collection in place, so default_tags needs no such rule. type and the
# Optional+Computed standby_replicas are force-new; the template sets type, and
# standby_replicas keeps the value it was created with (UseStateForUnknown).
OSS_COLLECTION = DataMapper(
    tf_type="aws_opensearchserverless_collection",
    ref_attr="id",
    attrs={
        "Arn": "arn",
        "Id": "id",
        "CollectionEndpoint": "collection_endpoint",
        "DashboardEndpoint": "dashboard_endpoint",
        "KmsKeyArn": "kms_key_arn",
    },
    spec={
        "Name": ("attr", "name"),
        "Type": ("attr", "type"),
        "Description": ("attr", "description"),
    },
    import_id="{id}",
)

# Ref is the policy name (AWSCC_REF_ATTR, and the CloudFormation docs), which is
# the provider's id. The import id is "<name>/<type>". policy is the provider's
# jsontypes.Normalized, compared as JSON, so the template's whitespace is no
# diff; it is written as the template's text. name and type are force-new, as
# in CloudFormation; the name is AdjustedStackNameG2 (GetLowercase of the stack
# name), kept with ignore_changes (stable_name).
_OSS_POLICY_SPEC: Spec = {
    "Name": ("attr", "name"),
    "Type": ("attr", "type"),
    "Description": ("attr", "description"),
    "Policy": ("attr", "policy"),
}
OSS_ACCESS_POLICY = DataMapper(
    tf_type="aws_opensearchserverless_access_policy",
    ref_attr="name",
    attrs={},
    spec=_OSS_POLICY_SPEC,
    import_id="{name}/{type}",
    stable_name=("Name", "name"),
    # The template sets no Description on its one access policy. The knowledge
    # base's index custom resource writes one when it adds its own principal, and
    # the provider cannot clear it, so the difference could only make an update
    # the service refuses, failing every later apply.
    ignore_changes=("description",),
    ignore_reason=(
        "description: written at run time by the knowledge base's index custom "
        "resource, and the provider cannot clear it, so a plan to remove it is an "
        "update the service refuses (No changes detected in policy or policy "
        "description)"
    ),
)
OSS_SECURITY_POLICY = DataMapper(
    tf_type="aws_opensearchserverless_security_policy",
    ref_attr="name",
    attrs={},
    spec=_OSS_POLICY_SPEC,
    import_id="{name}/{type}",
    stable_name=("Name", "name"),
)


# ------------------------------------------------------------------ GuardDuty
# Ref is the plan id, the provider's id and its import id. actions is a list
# attribute of one object in the provider ([{ tagging = [{ status }] }]).
# protected_resource.s3_bucket.bucket_name is force-new; role and actions update
# in place, as in CloudFormation. object_prefixes is Optional+Computed with
# UseStateForUnknown, so the unset value is no diff.
GUARDDUTY_MALWARE_PROTECTION_PLAN = DataMapper(
    tf_type="aws_guardduty_malware_protection_plan",
    ref_attr="id",
    attrs={
        "Arn": "arn",
        "MalwareProtectionPlanId": "id",
        "Status": "status",
        "CreatedAt": "created_at",
    },
    spec={
        "Role": ("attr", "role"),
        "ProtectedResource": (
            "block",
            "protected_resource",
            {
                "S3Bucket": (
                    "block",
                    "s3_bucket",
                    {
                        "BucketName": ("attr", "bucket_name"),
                        "ObjectPrefixes": ("attr", "object_prefixes"),
                    },
                )
            },
        ),
        "Actions": (
            "obj_list",
            "actions",
            {"Tagging": ("obj_list", "tagging", {"Status": ("attr", "status")})},
        ),
        "Tags": ("tags", "tags"),
    },
    import_id="{malware_protection_plan_id}",
)


MAPPERS: dict[str, Any] = {
    "AWS::Glue::Database": GLUE_DATABASE,
    "AWS::Glue::Table": GLUE_TABLE,
    "AWS::Glue::SecurityConfiguration": GLUE_SECURITY_CONFIGURATION,
    "AWS::Glue::Crawler": GLUE_CRAWLER,
    "AWS::Bedrock::KnowledgeBase": BEDROCK_KNOWLEDGE_BASE,
    "AWS::Bedrock::DataSource": BEDROCK_DATA_SOURCE,
    "AWS::OpenSearchServerless::Collection": OSS_COLLECTION,
    "AWS::OpenSearchServerless::AccessPolicy": OSS_ACCESS_POLICY,
    "AWS::OpenSearchServerless::SecurityPolicy": OSS_SECURITY_POLICY,
    "AWS::GuardDuty::MalwareProtectionPlan": GUARDDUTY_MALWARE_PROTECTION_PLAN,
}
