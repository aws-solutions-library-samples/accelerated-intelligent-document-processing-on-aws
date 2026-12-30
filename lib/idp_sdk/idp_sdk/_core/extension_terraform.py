# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""A feature-platform extension as a Terraform module: upload, deploy and destroy.

The translation is the feature SDK's (``idp_feature_sdk.terraform``, which runs
``python -m idp_tf.cli --extension``); this module holds what uses the SDK's
Terraform machinery (``terraform_deploy``), reached through
``IDPClient.terraform`` (``publish_extension_module``, ``deploy_extension`` and
``destroy_extension``). Layout of a published module::

    <extension base>/<version>/terraform/<featureId>-terraform-<version>.zip
    <extension base>/<version>/terraform/<featureId>-terraform-<version>.zip.sha256
    <extension base>/terraform/latest.json      {"version", "moduleUrl", "sha256"}

A deploy writes a root configuration of its own, with its own state, in a
directory::

    main.tf          provider, variables and module "idp" { source = "./.idp-module" }
    terraform.tfvars the values (MainStackName, FeatureBucket, ...)
    backend.tf       only with an S3 state location
    .idp-module/     the module zip, checked against its sha256 and extracted

then runs ``terraform init`` and ``plan``, refuses a plan that deletes or replaces
a resource holding data, and applies it. Nothing here calls CloudFormation: the
extension registers inside the apply, when the bridge runs its ``RegisterFeature``
handler, as a CloudFormation install does. ``destroy`` removes from state what the
template retains, then runs ``terraform destroy``, which unregisters it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess  # nosec B404 - runs the translator with a fixed argv
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from idp_sdk._core import terraform_deploy as tf
from idp_sdk.exceptions import IDPStackError

logger = logging.getLogger(__name__)

#: The root configuration's marker line.
ROOT_MARKER = "# Managed by idp-feature-cli (idp-feature-cli deploy --terraform)."
#: The module block's name. ``module.idp.`` is the prefix the plan guard and the
#: retained-state helpers of ``terraform_deploy`` read.
MODULE_NAME = "idp"
PLAN_FILE = "extension.tfplan"


class ExtensionTerraformError(IDPStackError):
    """Publishing or deploying an extension's module failed (message says why)."""


#: The translator, relative to an accelerator checkout's root.
TRANSLATOR_DIR = Path("terraform") / "translator"


def translate_template(
    checkout: Path,
    template: Path,
    out: Path,
    *,
    offline: bool = False,
    log: Optional[Callable[[str], None]] = None,
) -> Path:
    """Translate an extension template into the module directory ``out``.

    Runs the checkout's translator (``python -m idp_tf.cli --extension``).
    ``offline`` translates a source template (local code paths); a published
    module is translated from the baked, packaged template. Any failure raises
    with the translator's own message, which names the resource and what it
    does not support.
    """
    if out.exists():
        shutil.rmtree(out)
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        p
        for p in (str(Path(checkout) / TRANSLATOR_DIR), env.get("PYTHONPATH", ""))
        if p
    )
    cmd = [sys.executable, "-m", "idp_tf.cli", str(template), "--extension"]
    cmd += ["--out", str(out)]
    if offline:
        cmd.append("--offline")
    proc = subprocess.run(  # nosec B603 - fixed argv, no shell
        cmd, env=env, capture_output=True, text=True, check=False
    )
    if log:
        for line in (proc.stdout or "").splitlines():
            if line.startswith("warning: "):
                log(line)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        lines = [
            line for line in detail.splitlines() if "unpublished metrics" not in line
        ]
        raise ExtensionTerraformError(
            "this extension cannot be published as a Terraform module: "
            + "\n".join(lines[-20:])
        )
    if not (out / tf.MANIFEST_NAME).is_file():
        raise ExtensionTerraformError(f"the translator wrote no {tf.MANIFEST_NAME}")
    return out


def module_zip_key(extension_base: str, feature_id: str, version: str) -> str:
    base = extension_base.strip("/")
    return f"{base}/{version}/terraform/{feature_id}-terraform-{version}.zip"


def pointer_key(extension_base: str) -> str:
    return f"{extension_base.strip('/')}/terraform/latest.json"


def pointer_url_for_template(template_url: str) -> str:
    """The module pointer beside a published (version-free) template URL,
    ``.../extensions/<id>/template.yaml`` -> ``.../extensions/<id>/terraform/latest.json``."""
    base, sep, name = template_url.rpartition("/")
    if not sep or name != "template.yaml":
        raise ExtensionTerraformError(
            f"{template_url!r} is not a published extension template URL "
            "(.../extensions/<id>/template.yaml); pass --module-url instead"
        )
    return f"{base}/terraform/latest.json"


@dataclass
class PublishedModule:
    module_url: str
    sha256: str
    pointer_url: str
    zip_key: str


def _https_url(bucket: str, region: str, key: str) -> str:
    return tf.s3_https_url(region, bucket, key)


def upload_module(
    s3: Any,
    *,
    module_dir: Path,
    bucket: str,
    region: str,
    extension_base: str,
    feature_id: str,
    version: str,
    make_public: bool = False,
) -> PublishedModule:
    """Zip ``module_dir`` deterministically and upload the zip, its ``.sha256``
    and then the pointer, so the pointer never names a zip that is not there."""
    data = tf.deterministic_module_zip(module_dir)
    sha = hashlib.sha256(data).hexdigest()
    key = module_zip_key(extension_base, feature_id, version)
    extra: Dict[str, Any] = {"ACL": "public-read"} if make_public else {}
    s3.put_object(
        Bucket=bucket, Key=key, Body=data, ContentType="application/zip", **extra
    )
    s3.put_object(
        Bucket=bucket,
        Key=f"{key}.sha256",
        Body=tf.sha256_file_body(sha, key.rsplit("/", 1)[-1]).encode("utf-8"),
        ContentType="text/plain",
        **extra,
    )
    module_url = _https_url(bucket, region, key)
    pointer = pointer_key(extension_base)
    s3.put_object(
        Bucket=bucket,
        Key=pointer,
        Body=json.dumps(tf.build_pointer(version, module_url, sha), indent=2).encode(
            "utf-8"
        ),
        ContentType="application/json",
        **extra,
    )
    return PublishedModule(
        module_url=module_url,
        sha256=sha,
        pointer_url=_https_url(bucket, region, pointer),
        zip_key=key,
    )


# --------------------------------------------------------------------- deploy
def resolve_module(
    module_url: Optional[str], pointer_url: Optional[str], s3_factory: Any = None
) -> Tuple[str, Optional[str]]:
    """``(module URL, sha256)``: the URL as given (no checksum), or the module
    the pointer names with its checksum."""
    if module_url:
        return module_url, None
    if not pointer_url:
        raise ExtensionTerraformError("no module URL and no module pointer")
    try:
        pointer = json.loads(tf.fetch_url(pointer_url, s3_factory))
    except Exception as exc:  # noqa: BLE001 - surfaced with the URL
        raise ExtensionTerraformError(
            f"cannot read the extension's Terraform module pointer {pointer_url}: "
            f"{exc}. Was the extension published with --terraform?"
        ) from exc
    return tf.resolve_pointer(pointer)


def check_pointer_is_current(
    template_url: str, pointer_url: str, s3_factory: Any = None
) -> None:
    """Refuse a module pointer older than the extension's published version.

    ``publish`` without ``--terraform`` moves the template and ``latest.json`` but
    not the module pointer, which then names the previous release's module;
    deploying it would install an older version than the template, silently."""
    base = template_url.rpartition("/")[0]
    try:
        latest = json.loads(tf.fetch_url(f"{base}/latest.json", s3_factory))
        pointer = json.loads(tf.fetch_url(pointer_url, s3_factory))
    except Exception as exc:  # noqa: BLE001 - surfaced with the URLs
        raise ExtensionTerraformError(
            f"cannot compare the module pointer {pointer_url} with {base}/latest.json: "
            f"{exc}"
        ) from exc
    published, module = latest.get("version"), pointer.get("version")
    if published != module:
        raise ExtensionTerraformError(
            f"the extension's published version is {published}, but its Terraform "
            f"module pointer names {module}: it was published without --terraform. "
            "Publish it again with --terraform, or pass --module-url to choose a "
            "module explicitly"
        )


@dataclass
class StateLocation:
    """Where the root configuration keeps its state: ``None`` bucket is local."""

    bucket: Optional[str] = None
    key: Optional[str] = None
    region: Optional[str] = None
    lock_table: Optional[str] = None
    #: S3-native locking (``use_lockfile``, Terraform and OpenTofu 1.10 or later).
    use_lockfile: bool = False
    #: The KMS key the backend encrypts the state with (``kms_key_id``).
    kms_key_id: Optional[str] = None

    @classmethod
    def parse(
        cls,
        value: Optional[str],
        region: str,
        lock_table: Optional[str] = None,
        use_lockfile: bool = False,
    ) -> "StateLocation":
        """``None``/``local``, or ``s3://<bucket>/<key>``."""
        if not value or value == "local":
            if lock_table or use_lockfile:
                raise ExtensionTerraformError(
                    "--terraform-lock-table or --terraform-use-lockfile needs an "
                    "S3 state location"
                )
            return cls()
        if not value.startswith("s3://"):
            raise ExtensionTerraformError(
                f"--terraform-state must be 'local' or s3://<bucket>/<key>, not {value!r}"
            )
        bucket, _, key = value[len("s3://") :].partition("/")
        if not bucket or not key or key.endswith("/"):
            raise ExtensionTerraformError(
                f"--terraform-state {value!r} names no object key"
            )
        return cls(
            bucket=bucket,
            key=key,
            region=region,
            lock_table=lock_table,
            use_lockfile=use_lockfile,
        )

    def backend_tf(self, header: Optional[List[str]] = None) -> Optional[str]:
        """``backend.tf`` for an S3 state, or None for a local one. ``header``
        replaces the marker comment lines (the generated configuration's)."""
        if self.bucket is None:
            return None
        lines = list(
            header
            if header is not None
            else [
                ROOT_MARKER,
                "# Rewritten on every deploy with --terraform-state s3://...",
            ]
        )
        lines += [
            "",
            "terraform {",
            '  backend "s3" {',
            f"    bucket  = {json.dumps(self.bucket)}",
            f"    key     = {json.dumps(self.key)}",
            f"    region  = {json.dumps(self.region)}",
            "    encrypt = true",
        ]
        if self.kms_key_id:
            lines.append(f"    kms_key_id = {json.dumps(self.kms_key_id)}")
        if self.use_lockfile:
            lines.append("    use_lockfile = true")
        if self.lock_table:
            lines.append(f"    dynamodb_table = {json.dumps(self.lock_table)}")
        lines += ["  }", "}", ""]
        return "\n".join(lines)


def render_main_tf(
    region: str,
    manifest: Dict[str, Any],
    module_url: str,
    sha256: str,
    names: List[str],
    module_source: Optional[str] = None,
    header: Optional[List[str]] = None,
    default_tags: Optional[Dict[str, str]] = None,
) -> str:
    """``main.tf`` passing exactly the variables in ``names`` (those with a value
    in ``terraform.tfvars``). Every other module variable keeps its default:
    passing ``null`` into a module variable sets it to null rather than to its
    default, so a variable without a value is not declared at all.

    ``module_source`` is the module block's ``source``: by default the local copy
    ``idp-feature-cli`` checked and extracted, or the published zip itself (see
    :func:`remote_module_source`) for a configuration run elsewhere. ``header``
    replaces the comment lines that open the file."""
    all_specs = tf.variable_specs(manifest)
    unknown = sorted(n for n in names if n not in all_specs)
    if unknown:
        raise ExtensionTerraformError(f"the module has no variable(s) {unknown}")
    specs = {n: all_specs[n] for n in names}
    lines = list(
        header
        if header is not None
        else [
            ROOT_MARKER,
            "# Rewritten on every deploy; put your own configuration in another .tf",
            "# file in this directory.",
            f"# The extension module is {module_url},",
            "# checked and extracted into ./.idp-module by idp-feature-cli.",
            f"# module sha256: {sha256}",
        ]
    )
    lines += [
        "",
        "terraform {",
        "  required_providers {",
        '    aws = { source = "hashicorp/aws" }',
        "  }",
        "}",
        "",
        'provider "aws" {',
        f"  region = {json.dumps(region)}",
        *(
            [
                "  default_tags {",
                "    tags = {",
                *(
                    f"      {json.dumps(k)} = {json.dumps(v)}"
                    for k, v in sorted(default_tags.items())
                ),
                "    }",
                "  }",
            ]
            if default_tags
            else []
        ),
        "}",
        "",
    ]
    for name in sorted(specs):
        spec = specs[name]
        body = [f"  type = {spec['type']}"]
        if spec["sensitive"]:
            body.append("  sensitive = true")
        lines += [f'variable "{name}" {{', *body, "}", ""]
    source = module_source or tf.LOCAL_MODULE_SOURCE
    lines += [f'module "{MODULE_NAME}" {{', f"  source = {json.dumps(source)}"]
    for name in sorted(specs):
        lines.append(f"  {name} = var.{name}")
    lines += ["}", ""]
    outputs = manifest.get("outputs") or []
    for name in outputs:
        lines += [
            f'output "{name}" {{',
            f"  value = module.{MODULE_NAME}.{name}",
            "}",
            "",
        ]
    return "\n".join(lines)


def remote_module_source(module_url: str, sha256: str) -> str:
    """A module ``source`` that Terraform downloads itself and checks.

    Terraform's module installer honours go-getter's ``checksum`` argument: a
    download whose SHA-256 differs from ``sha256`` fails ``terraform init``
    before anything is planned. An S3 URL is written with the ``s3::`` getter,
    which signs with the caller's credentials (``tf.terraform_module_source``)."""
    if not _SHA256_HEX.match(sha256 or ""):
        raise ExtensionTerraformError(f"{sha256!r} is not a SHA-256 hex digest")
    return f"{tf.terraform_module_source(module_url)}?checksum=sha256:{sha256}"


_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")


def root_values(
    manifest: Dict[str, Any],
    parameters: Dict[str, str],
    stack_name: str,
    kept: Optional[Dict[str, Any]] = None,
    access_log_bucket: Optional[str] = None,
) -> Dict[str, Any]:
    """The ``terraform.tfvars`` values of a root configuration: ``parameters``
    (CloudFormation parameter names) mapped onto the module's variables, plus
    ``stack_name``. ``kept`` (CloudFormation name -> variable value, from the
    previous deploy) supplies each parameter of the module that ``parameters``
    does not. ``access_log_bucket`` is the host's logging bucket (the host value
    ``LoggingBucketName``), set on the module's bridge access-log variable when the
    module declares one; None, as for a host that does not publish it, leaves the
    variable at its default and the bridge bucket unlogged. Refuses a module that
    is not an extension module or that needs a value not given. Shared by
    :meth:`ExtensionDeployment.write` and the configuration the web UI shows, so
    the two cannot differ."""
    if manifest.get("usesAwscc"):
        raise ExtensionTerraformError(
            "the module creates resources through the awscc provider, which this "
            "root configuration does not configure; translate the extension in "
            "the default aws mode"
        )
    if not manifest.get("extension"):
        raise ExtensionTerraformError(
            f"the module is not an extension module (its {tf.MANIFEST_NAME} does "
            "not say extension: true); deploy the accelerator itself with "
            "idp-cli deploy --terraform"
        )
    try:
        values = tf.map_parameters(parameters, manifest)
    except Exception as exc:  # noqa: BLE001 - IDPConfigurationError
        raise ExtensionTerraformError(str(exc)) from None
    known = manifest.get("parameters") or {}
    for name, value in (kept or {}).items():
        if name in known and name not in parameters:
            values[known[name]["variable"]] = value
    values["stack_name"] = stack_name
    bridge_log = manifest.get(tf.BRIDGE_ACCESS_LOG_KEY)
    if bridge_log and access_log_bucket:
        values[str(bridge_log)] = access_log_bucket
    missing = tf.missing_required(values, manifest)
    if missing:
        raise ExtensionTerraformError(
            f"the extension module needs {', '.join(missing)}"
        )
    return values


def _backend_location(
    text: str,
) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """The ``bucket``, ``key`` and ``region`` a ``backend.tf`` names (each
    ``None`` when it names none or the value cannot be read)."""
    found = tf.backend_settings(text)
    return found.get("bucket"), found.get("key"), found.get("region")


@dataclass
class ExtensionDeployment:
    """One extension's root configuration (module docstring)."""

    directory: Path
    region: str
    stack_name: str
    terraform_bin: str = "terraform"
    state: StateLocation = field(default_factory=StateLocation)
    #: Tags the provider puts on every resource (the idp:extension-runner tag
    #: the retired runner put on everything it created, under runner state).
    default_tags: Dict[str, str] = field(default_factory=dict)
    #: The CloudFormation names of the parameters :meth:`write` kept from the
    #: previous deploy (it was not given them).
    kept: List[str] = field(default_factory=list)
    _module_sha: Optional[str] = None
    _previous_manifest: Optional[Dict[str, Any]] = None
    #: Set by a caller that has refused a destination already holding a state
    #: (``--terraform-state runner``): only then may :meth:`write` move a state
    #: kept elsewhere to :attr:`state`. Without it the next ``init`` is
    #: Terraform's own, which refuses a changed backend rather than copying a
    #: state over whatever the new location holds.
    may_move_state: bool = False
    #: Whether :meth:`write` changed where the directory keeps its state while
    #: a state is kept where it was, so the next ``init`` moves it
    #: (:meth:`moves_state`).
    _moving: bool = False

    def state_kept_elsewhere(self) -> bool:
        """Whether the directory holds a state at a location other than
        :attr:`state`: a local ``terraform.tfstate`` holding resources, or a
        ``backend.tf`` naming another bucket, key or Region. The location is
        compared, not the file's text, so the configuration the host generates
        (the same backend under its own comment header) is not another one.
        Read before :meth:`write`."""
        backend_path = self.directory / "backend.tf"
        new = self.state.backend_tf()
        if backend_path.is_file():
            if new is None:
                return False
            return _backend_location(backend_path.read_text()) != (
                self.state.bucket,
                self.state.key,
                self.state.region,
            )
        local = self.directory / tf.LOCAL_STATE_FILE
        if new is None or not local.is_file():
            return False
        try:
            return bool(json.loads(local.read_text()).get("resources"))
        except ValueError:
            return True

    @property
    def moves_state(self) -> bool:
        return self._moving

    def _installed_manifest(self) -> Optional[Dict[str, Any]]:
        path = self.directory / tf.LOCAL_MODULE_DIR / tf.MANIFEST_NAME
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text())
        except ValueError as exc:
            raise ExtensionTerraformError(
                f"cannot read the installed module's {tf.MANIFEST_NAME} ({exc}), "
                "which the plan guard needs; nothing was changed"
            ) from None

    def previous_parameters(self, manifest: Dict[str, Any]) -> Dict[str, Any]:
        """The values this directory's previous deploy gave the module, by
        CloudFormation name: ``idp-cli-parameters.json``, or, in a directory
        written before that record, ``terraform.tfvars`` read back through the
        variable names of ``manifest``. Empty for a new directory."""
        record = self.directory / tf.PARAMETERS_FILE
        tfvars = self.directory / "terraform.tfvars"
        try:
            if record.is_file():
                data = json.loads(record.read_text())
                if not isinstance(data, dict):
                    raise ValueError("not a JSON object")
                return data
            if not tfvars.is_file():
                return {}
            by_variable = {
                spec["variable"]: name
                for name, spec in (manifest.get("parameters") or {}).items()
            }
            try:
                previous = tf.parse_tfvars(tfvars.read_text())
            except Exception:  # noqa: BLE001 - its message quotes the line
                # The line may hold a sensitive value, so it is not repeated.
                raise ValueError(f"a line of {tfvars.name} cannot be read") from None
            return {by_variable[k]: v for k, v in previous.items() if k in by_variable}
        except Exception as exc:  # noqa: BLE001 - ValueError / IDPConfigurationError
            raise ExtensionTerraformError(
                f"cannot read the previous deploy's parameters in {self.directory} "
                f"({exc}); nothing was changed. Fix or remove {record.name}, or pass "
                "every parameter again"
            ) from None

    @property
    def module_sha256(self) -> Optional[str]:
        """The sha256 of the module :meth:`write` installed."""
        return self._module_sha

    def _runner(self) -> Any:
        try:
            return tf.TerraformRunner(self.terraform_bin, self.directory)
        except Exception as exc:  # noqa: BLE001 - IDPConfigurationError
            raise ExtensionTerraformError(str(exc)) from None

    def write(
        self,
        module_data: bytes,
        module_url: str,
        parameters: Dict[str, str],
        access_log_bucket: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Install the module and write ``main.tf``, ``terraform.tfvars``,
        ``backend.tf`` and the parameter record; returns the module's manifest.

        A parameter of the module that ``parameters`` does not name keeps the
        value this directory's previous deploy gave it, as a CloudFormation
        update keeps the previous value of every parameter it is not given
        (:meth:`previous_parameters`); :attr:`kept` names those. One the module
        no longer declares is dropped, and one new in the module takes its
        default. ``access_log_bucket`` is :func:`root_values`'s."""
        manifest = tf.manifest_from_zip(module_data)
        previous = self.previous_parameters(manifest)
        known = manifest.get("parameters") or {}
        self.kept = sorted(n for n in previous if n in known and n not in parameters)
        for name in sorted(set(previous) - set(known)):
            logger.warning(
                "Parameter %s from the previous deploy is not in this module and "
                "was dropped",
                name,
            )
        try:
            values = root_values(
                manifest,
                parameters,
                self.stack_name,
                kept=previous,
                access_log_bucket=access_log_bucket,
            )
        except ExtensionTerraformError as exc:
            raise ExtensionTerraformError(
                str(exc).replace("the module ", f"{module_url} ", 1)
            ) from None
        self.directory.mkdir(parents=True, exist_ok=True)
        sha = hashlib.sha256(module_data).hexdigest()
        # The installed module's manifest, read before it is replaced: an
        # upgrade must not delete what the release being replaced protects (a
        # resource the new release dropped is in its manifest only).
        self._previous_manifest = self._installed_manifest()
        tf.install_module(self.directory, module_data)
        (self.directory / "main.tf").write_text(
            render_main_tf(
                self.region,
                manifest,
                module_url,
                sha,
                sorted(values),
                default_tags=self.default_tags or None,
            )
        )
        tf.write_private(self.directory / "terraform.tfvars", tf.render_tfvars(values))
        # The host's record, written the same way (by CloudFormation name, which
        # is stable where a variable name may not be; private, like tfvars).
        tf._write_parameters_file(self.directory, manifest, values)
        backend = self.state.backend_tf()
        backend_path = self.directory / "backend.tf"
        self._moving = self.may_move_state and self.state_kept_elsewhere()
        if backend:
            backend_path.write_text(backend)
        elif backend_path.exists():
            raise ExtensionTerraformError(
                f"{backend_path} exists, so this directory keeps its state in S3; "
                "pass the same --terraform-state, or move the state first"
            )
        self._module_sha = sha
        return manifest

    def apply(
        self, manifest: Dict[str, Any], allow_replace_stateful: bool = False
    ) -> None:
        runner = self._runner()
        try:
            upgrade = tf.needs_upgrade(self.directory, self._module_sha)
            self._init(runner, upgrade)
            tf.record_module_sha256(self.directory, self._module_sha)
            runner.plan(PLAN_FILE)
            plan = runner.show_plan(PLAN_FILE)
            protected = tf.protected_addresses(manifest, self._previous_manifest or {})
            blocked = tf.protected_deletions(plan, protected)
            if blocked and not allow_replace_stateful:
                tf.refuse_protected_deletions(blocked, self.directory, protected)
            runner.apply_plan(PLAN_FILE)
        except ExtensionTerraformError:
            raise
        except Exception as exc:  # noqa: BLE001 - IDPStackError / IDPConfigurationError
            raise ExtensionTerraformError(str(exc)) from None
        finally:
            (self.directory / PLAN_FILE).unlink(missing_ok=True)

    def destroy(self) -> List[str]:
        """Remove what the template retains from state, then ``terraform destroy``.
        Returns the addresses left in the account (the retained ones)."""
        try:
            # The module write() installed, which a fresh directory has before
            # any init; else the one an earlier init recorded.
            manifest = self._installed_manifest() or tf.read_manifest_from_dir(
                self.directory
            )
        except Exception as exc:  # noqa: BLE001
            raise ExtensionTerraformError(
                f"{self.directory} holds no installed extension module: {exc}"
            ) from None
        runner = self._runner()
        try:
            self._init(runner, False)
            remove, _ = tf.retained_state_addresses(
                manifest.get("retainedAddresses") or [], runner.state_list()
            )
            if remove:
                runner.state_rm(remove)
            runner.destroy()
        except Exception as exc:  # noqa: BLE001
            raise ExtensionTerraformError(str(exc)) from None
        return remove

    def _init(self, runner: Any, upgrade: bool) -> None:
        """``terraform init``; when :meth:`write` changed where the state is kept
        and the caller allowed the move (:attr:`may_move_state`, which only
        ``--terraform-state runner`` sets, after refusing a destination that
        already holds a state), ``init -migrate-state -force-copy``, which copies
        the state to the new location, and a local ``terraform.tfstate`` left
        behind is renamed so it is no longer read. Any other changed location
        gets a plain ``init``, which Terraform refuses until the state is moved."""
        if not self._moving:
            runner.init(upgrade=upgrade)
            return
        runner.check_version()
        runner.run(
            "init",
            "-input=false",
            "-migrate-state",
            "-force-copy",
            *(["-upgrade"] if upgrade else []),
        )
        local = self.directory / tf.LOCAL_STATE_FILE
        if local.is_file():
            local.rename(self.directory / f"{tf.LOCAL_STATE_FILE}.before-move")
        logger.warning(
            "Moved the extension's state to s3://%s/%s; the earlier local state, if "
            "any, is %s",
            self.state.bucket,
            self.state.key,
            self.directory / f"{tf.LOCAL_STATE_FILE}.before-move",
        )
        self._moving = False

    def outputs(self) -> Dict[str, Any]:
        try:
            raw = self._runner().capture("output", "-json")
            return {k: v.get("value") for k, v in json.loads(raw or "{}").items()}
        except Exception:  # noqa: BLE001 - outputs are informational
            return {}
