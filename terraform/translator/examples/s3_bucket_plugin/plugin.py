"""Example translator plug-in: every ``AWS::S3::Bucket`` becomes a module call.

It stands in for an organisation's approved S3 bucket module. The module it calls
is the one beside this file, in ``module/``; ``module_files`` copies it into the
generated tree under ``plugin-modules/s3-bucket/``, so the tree is self-contained.
A real plug-in would usually return a registry ``source`` and ``version`` instead.

The module takes each bucket property in CloudFormation's own shape (the HCL
``ClaimedResource.expr`` renders), so this plug-in only chooses which property
goes to which argument and refuses any property the module does not take.

Run it with::

    cd terraform/translator
    python3 -m idp_tf.cli ../../template.yaml --offline --out ../build/plugin \\
        --plugin examples/s3_bucket_plugin/plugin.py
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from idp_tf.plugin import ClaimedResource, ModuleCall, PluginError

CLAIMS = {"AWS::S3::Bucket"}

MODULE_DIR = Path(__file__).resolve().parent / "module"
VENDORED = "plugin-modules/s3-bucket"

#: CloudFormation property -> the module argument that takes it as written.
PASSED = {
    "BucketEncryption": "bucket_encryption",
    "CorsConfiguration": "cors_configuration",
    "LifecycleConfiguration": "lifecycle_configuration",
    "LoggingConfiguration": "logging_configuration",
    "NotificationConfiguration": "notification_configuration",
    "OwnershipControls": "ownership_controls",
    "PublicAccessBlockConfiguration": "public_access_block_configuration",
    "VersioningConfiguration": "versioning_configuration",
    "WebsiteConfiguration": "website_configuration",
}

#: Every resource the module writes. The bucket holds the data; a delete that
#: keeps the bucket (DeletionPolicy Retain) keeps its configuration too, as
#: CloudFormation does.
BUCKET = "aws_s3_bucket.this"
EVERY_RESOURCE = (
    BUCKET,
    "aws_s3_bucket_server_side_encryption_configuration.this",
    "aws_s3_bucket_cors_configuration.this",
    "aws_s3_bucket_lifecycle_configuration.this",
    "aws_s3_bucket_logging.this",
    "aws_s3_bucket_notification.this",
    "aws_s3_bucket_ownership_controls.this",
    "aws_s3_bucket_public_access_block.this",
    "aws_s3_bucket_versioning.this",
    "aws_s3_bucket_website_configuration.this",
)


def module_files() -> dict[str, bytes]:
    return {
        f"{VENDORED}/{p.name}": p.read_bytes() for p in sorted(MODULE_DIR.glob("*.tf"))
    }


def _key_arns(resource: ClaimedResource, value: Any) -> Any:
    """A KMS key's Ref is its id; S3 stores and returns the ARN, so pass that."""
    if isinstance(value, dict):
        if set(value) == {"Ref"} and resource.type_of(value["Ref"]) == "AWS::KMS::Key":
            return {"Fn::GetAtt": [value["Ref"], "Arn"]}
        return {k: _key_arns(resource, v) for k, v in value.items()}
    if isinstance(value, list):
        return [_key_arns(resource, v) for v in value]
    return value


def emit(resource: ClaimedResource) -> ModuleCall:
    props = dict(resource.properties)
    acl = props.pop("AccessControl", "Private")
    if acl != "Private":
        raise PluginError(f"AccessControl {acl!r}: the module writes private buckets")
    inputs: dict[str, str] = {}
    if "BucketName" in props:
        inputs["bucket_name"] = resource.expr(props.pop("BucketName"))
    else:
        # CloudFormation names an unnamed bucket after its stack and logical id.
        inputs["bucket_prefix"] = resource.expr(
            {"Fn::Sub": f"${{AWS::StackName}}-{resource.logical_id}"}
        )
    if "Tags" in props:
        inputs["tags"] = resource.expr(props.pop("Tags"))
    for prop, argument in PASSED.items():
        if prop in props:
            inputs[argument] = resource.expr(_key_arns(resource, props.pop(prop)))
    if props:
        raise PluginError(f"the module does not take {sorted(props)}")
    return ModuleCall(
        source=f"{resource.root}/{VENDORED}",
        inputs=inputs,
        ref="id",
        attributes={
            "Arn": "arn",
            "DomainName": "bucket_domain_name",
            "RegionalDomainName": "bucket_regional_domain_name",
            "WebsiteURL": "website_url",
        },
        stateful=(BUCKET,),
        retained=EVERY_RESOURCE,
    )
