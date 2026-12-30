# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""An extension's Terraform module as a Terraform host serves it to its web UI.

On a host deployed with Terraform the web UI does not install an extension
through CloudFormation. It shows the Terraform root configuration and commands
for the customer's own pipeline or command line (:func:`generate_configuration`).
On a host that had the extension Terraform runner (an ECS task, removed in 0.7.1),
the configuration keeps using the state location the runner kept.

The module is read only from this host's catalog:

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
--terraform`` writes, so the generated files and the CLI cannot drift apart.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from idp_sdk._core import extension_terraform as ext
from idp_sdk._core import terraform_deploy as tf

#: What the web UI may ask for.
ACTIONS = ("install", "update", "uninstall")
#: Feature ids as the manifest schema allows them.
FEATURE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
#: The state key of an extension in the runner's state bucket.
STATE_PREFIX = "extensions"
#: ``/idp/<host>/<this>``: the runner's state bucket, published by a Terraform host
#: whose runner is on (``idp_feature_sdk.host_values.RUNNER_STATE_BUCKET_NAME``).
RUNNER_STATE_BUCKET_PARAMETER = "ExtensionTerraformStateBucketName"
#: ``/idp/<host>/<this>``: the permissions boundary the runner puts on every role an
#: extension creates (the host's ``PermissionsBoundaryArn``, else the boundary policy
#: the host creates for the runner), published beside the state bucket
#: (``idp_feature_sdk.host_values.RUNNER_PERMISSIONS_BOUNDARY_NAME``). Whatever
#: shares the runner's state applies it too, or its plan strips it from the roles.
RUNNER_PERMISSIONS_BOUNDARY_PARAMETER = "ExtensionTerraformPermissionsBoundaryArn"
#: The extension parameter that takes it.
PERMISSIONS_BOUNDARY_PARAMETER = "PermissionsBoundaryArn"
#: The tag every resource the runner creates carries (value: the host's name);
#: its role writes only what carries it, so anything that shares the runner's
#: state puts it on every resource too.
RUNNER_TAG = "idp:extension-runner"
#: The ``--terraform-state`` value that names the runner's state location.
RUNNER_STATE = "runner"
#: The directory ``idp-feature-cli deploy --terraform`` writes by default.
CLI_DIRECTORY = "./idp-feature-terraform"
#: The catalog field and value that say an extension's release reads host values
#: from Parameter Store, which is all a Terraform host publishes.
HOST_VALUE_SOURCES = "hostValueSources"
SSM_SOURCE = "ssm"

ReadObject = Callable[[str, str], bytes]


class ExtensionModuleError(ext.ExtensionTerraformError):
    """The catalog entry or its published module cannot be used (says why)."""


class TerraformUnavailable(ExtensionModuleError):
    """The extension's release cannot be installed on a Terraform host at all: it
    reads the host's exports, or it publishes no Terraform module."""


def terraform_unavailable_reason(entry: Dict[str, Any]) -> Optional[str]:
    """Why the catalog entry's release is not available for Terraform deployments,
    or None. A Terraform host publishes its values in Parameter Store only, so a
    release whose entry does not list ``ssm`` in ``hostValueSources`` (the
    publisher writes it from the template's ``HostValueSource`` parameter, and a
    marketplace entry states it) reads exports this host does not have, and no
    Terraform module of it exists."""
    sources = entry.get(HOST_VALUE_SOURCES) or []
    if isinstance(sources, list) and SSM_SOURCE in sources:
        return None
    feature_id = entry.get("featureId")
    return (
        f"{feature_id} is not yet available for Terraform deployments: its current "
        "release reads the host's CloudFormation exports, and publishes no "
        "Terraform module (its catalog entry does not list ssm in "
        "hostValueSources). It can be installed on this host once a release of it "
        "reads host values from Parameter Store."
    )


def check_terraform_available(entry: Dict[str, Any]) -> None:
    reason = terraform_unavailable_reason(entry)
    if reason:
        raise TerraformUnavailable(reason)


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
    where this host's catalog publishes extensions. An entry whose release is not
    available for Terraform (:func:`terraform_unavailable_reason`) is refused
    before anything is read."""
    feature_id = check_feature_id(entry.get("featureId"))
    check_terraform_available(entry)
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


#: What S3 answers for a key that does not exist in a bucket the caller may list.
_MISSING_CODES = ("NoSuchKey", "404", "NotFound")
#: What S3 answers instead for a missing key when the caller may not list the
#: bucket: a seller bucket, read unsigned (``ModuleLocation.public``). Only for
#: such a location is it read as "absent"; in the host's own artifacts bucket it
#: means this deployment's role cannot read the object, and is reported as that.
_UNLISTABLE_MISSING_CODES = ("AccessDenied", "403")


def _error_code(exc: Exception) -> str:
    return str(getattr(exc, "response", {}).get("Error", {}).get("Code", ""))


def _json(
    read: ReadObject,
    bucket: str,
    key: str,
    what: str,
    missing: Optional[str] = None,
    missing_codes: Tuple[str, ...] = _MISSING_CODES,
) -> Dict[str, Any]:
    """The JSON object at ``s3://bucket/key``. ``missing``, when given, is the
    message for an object S3 reports as absent (one of ``missing_codes``) in
    place of the raw S3 error."""
    try:
        value = json.loads(read(bucket, key))
    except Exception as exc:  # noqa: BLE001 - surfaced with the object
        if missing and _error_code(exc) in missing_codes:
            raise TerraformUnavailable(missing) from None
        raise ExtensionModuleError(
            f"cannot read the {what} s3://{bucket}/{key}: {exc}"
        ) from None
    if not isinstance(value, dict):
        raise ExtensionModuleError(f"the {what} s3://{bucket}/{key} is not an object")
    return value


def load_verified_module(location: ModuleLocation, read: ReadObject) -> VerifiedModule:
    """The extension's current module, read through ``read(bucket, key)`` and
    checked (module docstring). Nothing outside ``location`` is read."""
    where = f"s3://{location.bucket}/{location.pointer_key}"
    answered = (
        f"S3 answered that {where} does not exist or cannot be read, which is what "
        "it answers for a missing object in a bucket the reader cannot list"
        if location.public
        else f"S3 answered that {where} does not exist"
    )
    pointer = _json(
        read,
        location.bucket,
        location.pointer_key,
        "module pointer",
        missing=(
            f"{location.feature_id} is not yet available for Terraform deployments: "
            f"its current release publishes no Terraform module ({answered}). It "
            "can be installed here once a release of it is published with "
            "idp-feature-cli publish --terraform."
        ),
        missing_codes=_MISSING_CODES
        + (_UNLISTABLE_MISSING_CODES if location.public else ()),
    )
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


def state_holds_resources(data: bytes, where: str) -> bool:
    """Whether the Terraform state ``data`` (read from ``where``) holds a managed
    resource. A state an uninstall emptied (``"resources": []``, or data sources
    only) holds none, and counts as no state: the extension is not installed from
    it. One that cannot be read as a state raises, so a decision about which
    side holds the extension is never made on a guess."""
    try:
        state = json.loads(data)
    except ValueError:
        state = None
    resources = state.get("resources") if isinstance(state, dict) else None
    if not isinstance(resources, list):
        raise ExtensionModuleError(
            f"{where} is not a Terraform state this can read, so whether it holds "
            "the extension cannot be told; nothing was changed. Inspect it, and "
            "remove it only if it holds nothing"
        )
    return any(
        isinstance(r, dict) and r.get("mode", "managed") == "managed" for r in resources
    )


def runner_state_objects(stack_name: str) -> List[str]:
    """The objects an extension's runner state is kept in: the state and the
    lock file S3-native locking writes beside it."""
    key = state_key(stack_name)
    return [key, f"{key}.tflock"]


@dataclass(frozen=True)
class RunnerState:
    """Where the host's extension Terraform runner keeps an extension's state: the
    runner's bucket, :func:`state_key`, S3-native locking, and the host's key when
    it has one. ``idp-feature-cli deploy --terraform --terraform-state runner``
    and the generated configuration use the same location, so each can manage what
    the other installed."""

    bucket: str
    kms_key_id: Optional[str] = None
    #: The boundary the runner puts on every role an extension creates
    #: (:data:`RUNNER_PERMISSIONS_BOUNDARY_PARAMETER`).
    permissions_boundary_arn: Optional[str] = None

    def location(self, stack_name: str, region: str) -> ext.StateLocation:
        return ext.StateLocation(
            bucket=self.bucket,
            key=state_key(stack_name),
            region=region,
            use_lockfile=True,
            kms_key_id=self.kms_key_id or None,
        )


def _cli_command(
    location: ModuleLocation,
    host: str,
    stack_name: str,
    action: str,
    use_runner: bool,
    permissions_boundary_arn: Optional[str] = None,
) -> List[str]:
    """``idp-feature-cli deploy --terraform`` for ``action``, every value given:
    the permissions boundary too, when the module takes one, so the command
    applies the values the runner and the configuration apply."""
    cli = [
        "idp-feature-cli deploy --terraform",
        f"--template-url {location.template_url}",
        f"--host-stack-name {host}",
        f"--region {location.region}",
        f"--terraform-dir {CLI_DIRECTORY}/{stack_name}",
    ]
    if permissions_boundary_arn:
        cli.append(f"--permissions-boundary-arn {permissions_boundary_arn}")
    if use_runner:
        cli.append(f"--terraform-state {RUNNER_STATE}")
    if action == "uninstall":
        cli.append("--destroy")
    return cli


def generate_configuration(
    module: VerifiedModule,
    *,
    action: str,
    host: str,
    permissions_boundary_arn: Optional[str] = None,
    runner: Optional[RunnerState] = None,
    access_log_bucket: Optional[str] = None,
) -> Dict[str, Any]:
    """The root configuration and commands for one action, for a pipeline of the
    customer's own: ``{"stackName", "files": [{"name", "content"}], "commands",
    "backendNote", "cliCommand"}``. Nothing is applied.

    With ``runner`` (the host had the extension Terraform runner and keeps its
    state location) the backend is that location and the provider tags every
    resource as the runner did, so this configuration and ``idp-feature-cli
    deploy --terraform --terraform-state runner`` manage what the runner
    installed in the state it was installed with. Without it the host knows no
    state location: ``backend.tf`` is a commented example, the CLI command keeps
    its state in its default directory, and ``backendNote`` says so. No command
    holds a placeholder. ``access_log_bucket`` (the host's logging bucket) is set
    on the module's bridge access-log variable when the module declares one."""
    check_action(action)
    location = module.location
    region = location.region
    stack_name = feature_stack_name(host, location.feature_id)
    values = ext.root_values(
        module.manifest,
        module_parameters(module, host, permissions_boundary_arn),
        stack_name,
        access_log_bucket=access_log_bucket,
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
        default_tags={RUNNER_TAG: host} if runner is not None else None,
    )
    if runner is not None:
        state = runner.location(stack_name, region)
        backend = state.backend_tf(
            header=[
                "# The extension's state where this host's extension Terraform runner",
                "# (removed in 0.7.1) kept it, so this configuration and idp-feature-cli",
                "# --terraform-state runner manage what the runner installed.",
                "# use_lockfile needs Terraform or OpenTofu 1.10 or later.",
            ]
        )
        note = (
            "The extension's state is kept where this host's extension Terraform "
            f"runner (removed in 0.7.1) kept it: s3://{state.bucket}/{state.key}, "
            "with S3-native locking (use_lockfile, Terraform or OpenTofu 1.10 or "
            "later)"
            + (
                f" and the host's KMS key {state.kms_key_id}"
                if state.kms_key_id
                else ""
            )
            + ". So an extension the runner installed, or one installed with this "
            "configuration or the command below, is updated and uninstalled in "
            f"that state. main.tf tags every resource {RUNNER_TAG}={host}, as the "
            "runner did, so a plan does not remove the tag from what it created. "
            "Your identity needs read and write access to that object and its "
            ".tflock lock file"
            + (
                ", and kms:Decrypt and kms:GenerateDataKey on the key"
                if state.kms_key_id
                else ""
            )
            + ". The command below also keeps the installed module beside the "
            "state, which its next update and its uninstall read, so prefer it "
            "for an extension the runner installed. An extension installed with "
            "CloudFormation is updated and uninstalled through its stack instead."
        )
    else:
        backend = "\n".join(
            [
                "# This host keeps no state location for extensions. As written,",
                "# Terraform keeps the state in terraform.tfstate in this directory.",
                "# To keep it in S3, in a bucket",
                "# you own (encrypted and versioned), remove the leading # from the",
                "# block below and fill in the bucket; for an update or an uninstall,",
                "# use the bucket and key the install used.",
                "#",
                "# terraform {",
                '#   backend "s3" {',
                "#     bucket       = (the name of your bucket)",
                f'#     key          = "idp-{state_key(stack_name)}"',
                f'#     region       = "{region}"',
                "#     encrypt      = true",
                "#     use_lockfile = true",
                "#   }",
                "# }",
                "",
            ]
        )
        note = (
            "This host keeps no state location for its extensions, and cannot "
            "know where an install made outside it keeps its state. As generated, "
            "the state is "
            "terraform.tfstate in the directory you apply from (backend.tf holds "
            "a commented S3 backend to use instead, with a bucket you own). The "
            f"command-line equivalent keeps it in {CLI_DIRECTORY}/{stack_name}. "
            "For an update or an uninstall, run from the directory, or with the "
            "--terraform-state, the install used. An extension installed with this "
            "configuration registers with the host during terraform apply and "
            "unregisters during terraform destroy; no CloudFormation call is made."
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
    cli = _cli_command(
        location,
        host,
        stack_name,
        action,
        runner is not None,
        module_parameters(module, host, permissions_boundary_arn).get(
            PERMISSIONS_BOUNDARY_PARAMETER
        ),
    )
    return {
        "stackName": stack_name,
        "files": files,
        "commands": "\n".join(commands) + "\n",
        "backendNote": note,
        "cliCommand": " \\\n    ".join(cli) + "\n",
    }


def runner_refusal_command(
    entry: Dict[str, Any],
    *,
    host: str,
    region: str,
    action: str,
    artifact_bucket: str,
    artifact_prefix: str,
) -> Optional[str]:
    """The ``idp-feature-cli`` command, every value given, that does ``action``
    on an extension installed from the command line into its default directory,
    keeping its state where the runner does from then on: what the runner's
    refusal names. None when the entry's location cannot be read."""
    try:
        location = module_location(
            entry,
            region=region,
            artifact_bucket=artifact_bucket,
            artifact_prefix=artifact_prefix,
        )
    except Exception:  # noqa: BLE001 - the refusal is still given, without it
        return None
    stack_name = feature_stack_name(host, location.feature_id)
    return " ".join(_cli_command(location, host, stack_name, action, True))
