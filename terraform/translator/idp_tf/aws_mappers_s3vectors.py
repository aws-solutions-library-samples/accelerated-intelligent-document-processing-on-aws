"""Hand-written CloudFormation -> hashicorp/aws mappings: Amazon S3 Vectors.

Two types, both used by section vector search (#2176):

* ``AWS::S3Vectors::VectorBucket`` -> ``aws_s3vectors_vector_bucket``. The provider
  requires a name, which CloudFormation generates when the template leaves it out;
  the module generates ``<stack>-<LogicalId>-<hash>`` in lower case, because a
  vector bucket name may hold only lower-case letters, digits and hyphens.
* ``AWS::S3Vectors::Index`` -> ``aws_s3vectors_index``. CloudFormation names the
  bucket by ARN (``VectorBucketArn``) and the provider by name
  (``vector_bucket_name``), so the template must name the bucket with
  ``Fn::GetAtt <bucket>.VectorBucketArn`` of a bucket in the same template, which
  is translated to that bucket's ``vector_bucket_name``.

``encryption_configuration`` is a list attribute of at most one object on both
provider resources (not a block), and ``metadata_configuration`` is a block on the
index. Neither type was ever emitted through awscc, so there is nothing to adopt.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from . import hcl
from .aws_mappers import (
    Lifecycle,
    SpecMapper,
    default_name,
    render_spec,
    translator_lifecycle,
)
from .aws_mappers_storage import _kms_arn
from .translate import TranslationError, is_intrinsic

if TYPE_CHECKING:
    from .translate import Plan, Translator

#: The longest vector bucket name the service accepts.
VECTOR_BUCKET_NAME_LIMIT = 63


def _encryption(tr: Translator, v: Any, where: str) -> str:
    if is_intrinsic(v) or not isinstance(v, dict):
        raise TranslationError(f"{where}.EncryptionConfiguration must be literal")
    unknown = set(v) - {"SseType", "KmsKeyArn"}
    if unknown:
        raise TranslationError(
            f"{where}.EncryptionConfiguration: unmapped {sorted(unknown)}"
        )
    parts = []
    if "SseType" in v:
        parts.append(f"sse_type = {tr.expr(v['SseType'])}")
    if "KmsKeyArn" in v:
        parts.append(f"kms_key_arn = {_kms_arn(tr, v['KmsKeyArn'])}")
    return "encryption_configuration = [{ " + ", ".join(parts) + " }]"


class VectorBucketMapper(SpecMapper):
    def emit(self, tr: Translator, plan: Plan, res: dict[str, Any]) -> str:
        props = dict(plan.props)
        lines: list[str] = []
        if "VectorBucketName" in props:
            lines.append(
                f"vector_bucket_name = {tr.expr(props.pop('VectorBucketName'))}"
            )
        else:
            name = default_name(plan.logical_id, VECTOR_BUCKET_NAME_LIMIT)
            lines.append(f"vector_bucket_name = lower({name})")
        if "EncryptionConfiguration" in props:
            lines.append(
                _encryption(tr, props.pop("EncryptionConfiguration"), plan.logical_id)
            )
        lines += render_spec(tr, self.spec, props, plan.logical_id)
        head, tail = tr.meta_lines(plan, res)
        keys = translator_lifecycle(tr, plan, self.spec, head, Lifecycle())
        return keys + hcl.block(
            f'resource "{self.tf_type}" "{plan.name}"', head + lines + tail
        )


VECTOR_BUCKET = VectorBucketMapper(
    tf_type="aws_s3vectors_vector_bucket",
    # Ref is the bucket ARN (measured with a probe stack).
    ref_attr="vector_bucket_arn",
    attrs={
        "VectorBucketArn": "vector_bucket_arn",
        "VectorBucketName": "vector_bucket_name",
        "CreationTime": "creation_time",
    },
    # LoggingConfiguration is unmapped: no template sets it.
    spec={"Tags": ("tags", "tags")},
)


class IndexMapper(SpecMapper):
    def emit(self, tr: Translator, plan: Plan, res: dict[str, Any]) -> str:
        props = dict(plan.props)
        where = plan.logical_id
        lines: list[str] = []
        arn = props.pop("VectorBucketArn", None)
        name = props.pop("VectorBucketName", None)
        if arn is not None:
            getatt = arn.get("Fn::GetAtt") if isinstance(arn, dict) else None
            if not (
                isinstance(getatt, list)
                and len(getatt) == 2
                and getatt[1] == "VectorBucketArn"
                and tr.plans.get(getatt[0]) is not None
                and tr.plans[getatt[0]].cfn_type == "AWS::S3Vectors::VectorBucket"
            ):
                raise TranslationError(
                    f"{where}.VectorBucketArn must be Fn::GetAtt <vector bucket in "
                    "this template>.VectorBucketArn: the provider names the bucket "
                    "by name"
                )
            lines.append(
                f"vector_bucket_name = {tr.getatt(getatt[0], 'VectorBucketName')}"
            )
        elif name is not None:
            lines.append(f"vector_bucket_name = {tr.expr(name)}")
        else:
            raise TranslationError(f"{where}: names no vector bucket")
        if "IndexName" not in props:
            raise TranslationError(
                f"{where}: IndexName is required (the provider requires a name)"
            )
        if "EncryptionConfiguration" in props:
            lines.append(_encryption(tr, props.pop("EncryptionConfiguration"), where))
        metadata = props.pop("MetadataConfiguration", None)
        lines += render_spec(tr, self.spec, props, where)
        if metadata is not None:
            if is_intrinsic(metadata) or set(metadata) - {"NonFilterableMetadataKeys"}:
                raise TranslationError(
                    f"{where}.MetadataConfiguration: only a literal "
                    "NonFilterableMetadataKeys is mapped"
                )
            keys = tr.expr(metadata.get("NonFilterableMetadataKeys", []))
            lines.append(
                hcl.block(
                    "metadata_configuration",
                    [f"non_filterable_metadata_keys = {keys}"],
                ).rstrip("\n")
            )
        head, tail = tr.meta_lines(plan, res)
        keys_hcl = translator_lifecycle(tr, plan, self.spec, head, Lifecycle())
        return keys_hcl + hcl.block(
            f'resource "{self.tf_type}" "{plan.name}"', head + lines + tail
        )


INDEX = IndexMapper(
    tf_type="aws_s3vectors_index",
    # Ref is the index ARN (measured with a probe stack).
    ref_attr="index_arn",
    attrs={"IndexArn": "index_arn", "CreationTime": "creation_time"},
    spec={
        "IndexName": ("attr", "index_name"),
        "DataType": ("attr", "data_type"),
        "Dimension": ("attr", "dimension"),
        "DistanceMetric": ("attr", "distance_metric"),
        "Tags": ("tags", "tags"),
    },
)

MAPPERS: dict[str, Any] = {
    "AWS::S3Vectors::VectorBucket": VECTOR_BUCKET,
    "AWS::S3Vectors::Index": INDEX,
}
