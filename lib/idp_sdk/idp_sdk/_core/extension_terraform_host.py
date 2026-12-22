# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""An extension's Terraform module as a Terraform host serves it to its web UI.

On a host deployed with Terraform the web UI does not install an extension
through CloudFormation. It shows the Terraform root configuration and commands
for the customer's own pipeline (:func:`generate_configuration`) and, when the
host's extension Terraform runner is on, starts an ECS task that applies the same
module in the account (``feature-platform/main-stack-extensions/terraform_runner``).

Both read the module the same way, and only from this host's catalog:

* :func:`module_location` turns a catalog entry into the bucket and version-free
  extension base the module is published under, and refuses an entry whose
  artifacts are not where this host's catalog publishes them (an OSS extension in
  another bucket or prefix than the host's artifacts, a marketplace extension with
  no artifacts in the Region).
* :func:`load_verified_module` reads ``<base>/terraform/latest.json``, refuses a
  pointer that names a zip outside that base or another version than
  ``<base>/latest.json``, and checks the zip against both the pointer's sha256 and
  the ``.sha256`` published beside it.

The root configuration itself is ``extension_terraform``'s (``render_main_tf``,
``root_values``, ``StateLocation``), the code ``idp-feature-cli deploy
--terraform`` writes, so the generated files, the CLI and the runner cannot drift
apart.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from idp_sdk._core import extension_terraform as ext
from idp_sdk._core import terraform_deploy as tf

#: What the web UI may ask for.
ACTIONS = ("install", "update", "uninstall")
#: Feature ids as the manifest schema allows them.
FEATURE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
#: The state key of an extension in the runner's state bucket.
STATE_PREFIX = "extensions"
#: The placeholder the generated backend names, for the customer's own bucket.
STATE_BUCKET_PLACEHOLDER = "<your-terraform-state-bucket>"

ReadObject = Callable[[str, str], bytes]


class ExtensionModuleError(ext.ExtensionTerraformError):
    """The catalog entry or its published module cannot be used (says why)."""


def feature_stack_name(host: str, feature_id: str) -> str:
    """The name a CloudFormation install gives the stack, and a Terraform one
    the module's ``stack_name``."""
    return f"{host}-feature-{feature_id}"


def state_key(stack_name: str) -> str:
    return f"{STATE_PREFIX}/{stack_name}/terraform.tfstate"


def installed_module_key(stack_name: str) -> str:
    """Where the runner keeps the module zip it last applied, beside the state:
    an update plans against what that release protects, and an uninstall
    destroys with it."""
    return f"{STATE_PREFIX}/{stack_name}/installed-module.zip"


def check_feature_id(feature_id: Any) -> str:
    if not isinstance(feature_id, str) or not FEATURE_ID.match(feature_id):
        raise ValueError(f"featureId {feature_id!r} is not a feature id")
    return feature_id


def check_action(action: Any) -> str:
    if action not in ACTIONS:
        raise ValueError(f"action must be one of {', '.join(ACTIONS)}, not {action!r}")
    return str(action)


@dataclass(frozen=True)
class ModuleLocation:
    """Where one extension's artifacts are published."""

    feature_id: str
    bucket: str
    #: The version-free extension base, ``<prefix>/extensions/<id>``.
    base: str
    region: str
    #: The ``FeatureBucket`` parameter of the extension (its artifacts bucket).
    feature_bucket: str
    #: Marketplace artifacts are public-read in a seller bucket, and are read
    #: unsigned; an OSS extension's are in the host's own artifacts bucket.
    public: bool = False

    @property
    def pointer_key(self) -> str:
        return ext.pointer_key(self.base)

    @property
    def template_url(self) -> str:
        return tf.s3_https_url(self.region, self.bucket, f"{self.base}/template.yaml")


def module_location(
    entry: Dict[str, Any],
    *,
    region: str,
    artifact_bucket: str,
    artifact_prefix: str,
) -> ModuleLocation:
    """The location of the extension a catalog entry describes, checked against
    where this host's catalog publishes extensions."""
    feature_id = check_feature_id(entry.get("featureId"))
    source = entry.get("source") or "oss"
    if source == "marketplace":
        regions = entry.get("regions")
        spec = regions.get(region) if isinstance(regions, dict) else None
        bucket = str((spec or {}).get("sellerBucket") or "").strip()
        key = str((spec or {}).get("templateKey") or "").strip().lstrip("/")
        if not (bucket and key.endswith("/template.yaml")):
            raise ExtensionModuleError(
                f"extension {feature_id!r} publishes no artifacts in {region}"
            )
        base = key.rsplit("/", 1)[0]
        return ModuleLocation(feature_id, bucket, base, region, bucket, public=True)
    bucket = str(entry.get("artifactBucket") or "")
    base = str(entry.get("artifactPrefix") or "").strip("/")
    expected = f"{artifact_prefix.strip('/')}/extensions/{feature_id}".lstrip("/")
    if not artifact_bucket or bucket != artifact_bucket or base != expected:
        raise ExtensionModuleError(
            f"the catalog entry of {feature_id!r} names s3://{bucket}/{base}, which is "
            f"not where this host's extensions are published "
            f"(s3://{artifact_bucket}/{expected})"
        )
    return ModuleLocation(feature_id, bucket, base, region, bucket)


@dataclass
class VerifiedModule:
    location: ModuleLocation
    version: str
    module_url: str
    sha256: str
    data: bytes = field(repr=False)
    manifest: Dict[str, Any] = field(default_factory=dict)


def _json(read: ReadObject, bucket: str, key: str, what: str) -> Dict[str, Any]:
    try:
        value = json.loads(read(bucket, key))
    except Exception as exc:  # noqa: BLE001 - surfaced with the object
        raise ExtensionModuleError(
            f"cannot read the {what} s3://{bucket}/{key}: {exc}"
        ) from None
    if not isinstance(value, dict):
        raise ExtensionModuleError(f"the {what} s3://{bucket}/{key} is not an object")
    return value


def load_verified_module(location: ModuleLocation, read: ReadObject) -> VerifiedModule:
    """The extension's current module, read through ``read(bucket, key)`` and
    checked (module docstring). Nothing outside ``location`` is read."""
    pointer = _json(read, location.bucket, location.pointer_key, "module pointer")
    latest = _json(
        read, location.bucket, f"{location.base}/latest.json", "release pointer"
    )
    version = pointer.get("version")
    if not isinstance(version, str) or not version:
        raise ExtensionModuleError(f"{location.pointer_key} names no version")
    if latest.get("version") != version:
        raise ExtensionModuleError(
            f"the extension's published version is {latest.get('version')}, but its "
            f"Terraform module pointer names {version}: it was published without "
            "--terraform. Publish it again with idp-feature-cli publish --terraform"
        )
    url, sha = tf.resolve_pointer(pointer)
    if not sha or not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise ExtensionModuleError(f"{location.pointer_key} names no valid sha256")
    key = ext.module_zip_key(location.base, location.feature_id, version)
    parsed = tf.parse_s3_https_url(url)
    if parsed is None or parsed[1] != location.bucket or parsed[2] != key:
        raise ExtensionModuleError(
            f"the module pointer names {url}, which is not the module this "
            f"extension publishes (s3://{location.bucket}/{key})"
        )
    try:
        data = read(location.bucket, key)
        sidecar = read(location.bucket, f"{key}.sha256").decode("utf-8")
    except Exception as exc:  # noqa: BLE001 - surfaced with the object
        raise ExtensionModuleError(
            f"cannot read the module s3://{location.bucket}/{key}: {exc}"
        ) from None
    actual = hashlib.sha256(data).hexdigest()
    published = (sidecar.split() or [""])[0]
    if actual != sha or published != sha:
        raise ExtensionModuleError(
            f"the module s3://{location.bucket}/{key} has sha256 {actual}; its "
            f"pointer says {sha} and its .sha256 says {published or '(nothing)'}"
        )
    manifest = tf.manifest_from_zip(data)
    if not manifest.get("extension"):
        raise ExtensionModuleError(
            f"s3://{location.bucket}/{key} is not an extension module"
        )
    return VerifiedModule(location, version, url, sha, data, manifest)


def module_parameters(
    module: VerifiedModule,
    host: str,
    permissions_boundary_arn: Optional[str] = None,
) -> Dict[str, str]:
    """The CloudFormation parameter values a host install passes: the host and
    the artifacts bucket always, the permissions boundary where the module takes
    one. A web-UI caller sets none of them."""
    values = {"MainStackName": host, "FeatureBucket": module.location.feature_bucket}
    declared = (module.manifest.get("parameters") or {}).keys()
    if permissions_boundary_arn and "PermissionsBoundaryArn" in declared:
        values["PermissionsBoundaryArn"] = permissions_boundary_arn
    return values


def _retained_commands(manifest: Dict[str, Any]) -> List[str]:
    lines = []
    for address in sorted(set(manifest.get("retainedAddresses") or [])):
        pattern = re.escape(tf.MODULE_PREFIX + address)
        lines.append(
            f"terraform state list | grep -E '^{pattern}(\\[|$)' "
            "| xargs -r -n1 terraform state rm"
        )
    return lines


def generate_configuration(
    module: VerifiedModule,
    *,
    action: str,
    host: str,
    permissions_boundary_arn: Optional[str] = None,
) -> Dict[str, Any]:
    """The root configuration and commands for one action, for a pipeline of the
    customer's own: ``{"stackName", "files": [{"name", "content"}], "commands",
    "backendNote", "cliCommand"}``. Nothing is applied."""
    check_action(action)
    location = module.location
    region = location.region
    stack_name = feature_stack_name(host, location.feature_id)
    values = ext.root_values(
        module.manifest,
        module_parameters(module, host, permissions_boundary_arn),
        stack_name,
    )
    zip_url = module.module_url
    header = [
        f"# The {location.feature_id} extension {module.version} for the IDP host "
        f"{host} ({region}),",
        "# generated by the host's web UI; idp-feature-cli deploy --terraform writes",
        "# the same configuration. The module is",
        f"#   {zip_url}",
        f"#   {zip_url}.sha256",
        f"# and terraform init refuses it unless its sha256 is {module.sha256}.",
    ]
    main_tf = ext.render_main_tf(
        region,
        module.manifest,
        zip_url,
        module.sha256,
        sorted(values),
        module_source=ext.remote_module_source(zip_url, module.sha256),
        header=header,
    )
    state = ext.StateLocation(
        bucket=STATE_BUCKET_PLACEHOLDER,
        key=f"idp-{state_key(stack_name)}",
        region=region,
        use_lockfile=True,
    )
    backend = state.backend_tf(
        header=[
            "# The extension's state, apart from the host's. Name a bucket you own;",
            "# use_lockfile needs Terraform or OpenTofu 1.10 or later.",
        ]
    )
    files = [
        {"name": "main.tf", "content": main_tf},
        {"name": "terraform.tfvars", "content": tf.render_tfvars(values)},
        {"name": "backend.tf", "content": backend or ""},
    ]
    if action == "uninstall":
        commands = [
            "terraform init",
            "# Keep what the template retains (CloudFormation's DeletionPolicy: Retain):",
            *(
                _retained_commands(module.manifest)
                or ["# (this module retains nothing)"]
            ),
            "terraform destroy",
        ]
    else:
        commands = [
            "terraform init" + (" -upgrade" if action == "update" else ""),
            "terraform plan -out=extension.tfplan",
            "terraform apply extension.tfplan",
        ]
    state_url = f"s3://{state.bucket}/{state.key}"
    cli = [
        "idp-feature-cli deploy --terraform",
        f"--template-url {location.template_url}",
        f"--host-stack-name {host}",
        f"--region {region}",
        f"--terraform-state {state_url}",
        "--terraform-use-lockfile",
    ]
    if action == "uninstall":
        cli.append("--destroy")
    note = (
        "Keep the extension's state apart from the host's, in an S3 bucket you own, "
        "encrypted and versioned, with S3-native locking (use_lockfile). Replace "
        f"{STATE_BUCKET_PLACEHOLDER} in backend.tf. For an update or uninstall use "
        "the state of the install: the same bucket and key. An extension installed "
        "with this configuration registers with the host during terraform apply and "
        "unregisters during terraform destroy; no CloudFormation call is made."
    )
    return {
        "stackName": stack_name,
        "files": files,
        "commands": "\n".join(commands) + "\n",
        "backendNote": note,
        "cliCommand": " \\\n    ".join(cli) + "\n",
    }
