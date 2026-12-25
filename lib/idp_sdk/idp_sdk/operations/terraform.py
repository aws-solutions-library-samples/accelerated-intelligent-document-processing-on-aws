# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Terraform-only operations: ``client.terraform``.

``client.terraform.migrate_from_genai_idp_terraform`` moves a deployment of the
separate ``awslabs/genai-idp-terraform`` implementation onto this repository's
published Terraform module in place, keeping its buckets, tables, key and user
pool. The logic is in :mod:`idp_sdk._core.terraform_migrate`; see
``docs/terraform-migration.md`` for the procedure.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from idp_sdk._core.call_scope import isolated_calls

# The state backup directory is shared with the deploy's move of a local state
# into S3 (terraform_deploy.migrate_local_state), so it lives there.
from idp_sdk._core.terraform_deploy import private_directory as _private_directory
from idp_sdk._core.terraform_deploy import state_backup_directory
from idp_sdk.exceptions import IDPConfigurationError
from idp_sdk.models.terraform import (
    TerraformMigrationPlanResult,
    TerraformMigrationResource,
    TerraformMigrationStepResult,
)

logger = logging.getLogger(__name__)

#: The tag every resource the extension Terraform runner creates carries
#: (value: the host's name); the runner's role writes only what carries it.
RUNNER_TAG = "idp:extension-runner"
#: ``terraform_state`` of deploy_extension / destroy_extension that keeps the
#: extension's state where the host's extension Terraform runner keeps it.
RUNNER_STATE = "runner"

# The saved plan the adopt-user-pool and apply phases check; removed afterwards,
# because a plan file holds the variable values, NoEcho ones included.
MIGRATION_PLAN_FILE = "idp-cli-migrate.tfplan"


class TerraformOperation:
    """Operations that apply only to Terraform deployments."""

    def __init__(self, client):
        self._client = client
        self.migrate_from_genai_idp_terraform = GenaiIdpTerraformMigration(client)

    # -- feature-platform extensions -----------------------------------------

    def _extension_region(self) -> str:
        region = self._client._region
        if not region:
            raise IDPConfigurationError("a region is required for an extension module")
        return region

    @staticmethod
    def default_pointer_url(template_url: str) -> str:
        """The main module's pointer beside a published main template URL
        (``<prefix>/terraform/idp-terraform-latest.json``)."""
        from idp_sdk._core import terraform_deploy as tf

        return tf.default_pointer_url(template_url)

    @staticmethod
    def translate_extension_template(
        checkout: str,
        template: str,
        out: str,
        *,
        offline: bool = False,
        log: Optional[Callable[[str], None]] = None,
    ) -> Path:
        """Translate an extension template into a Terraform module at ``out``.

        Runs ``checkout``'s translator (``terraform/translator``,
        ``python -m idp_tf.cli --extension``); ``offline`` translates a source
        template with local code paths. Raises ``IDPStackError`` with the
        translator's message when the template cannot be expressed.
        """
        from idp_sdk._core import extension_terraform as ext

        return ext.translate_template(
            Path(checkout), Path(template), Path(out), offline=offline, log=log
        )

    def publish_extension_module(
        self,
        module_dir: str,
        *,
        bucket: str,
        extension_base: str,
        feature_id: str,
        version: str,
        public: bool = False,
        s3_client: Any = None,
    ) -> Dict[str, str]:
        """Upload an extension's translated module beside its template.

        ``module_dir`` is the translator's output (``idp-feature-cli publish
        --terraform`` writes it). The zip is deterministic; it and its ``.sha256``
        go under ``<extension_base>/<version>/terraform/`` and the pointer to
        ``<extension_base>/terraform/latest.json``, last.

        Returns:
            ``{"moduleUrl", "sha256", "pointerUrl", "zipKey"}``.
        """
        import boto3

        from idp_sdk._core import extension_terraform as ext

        region = self._extension_region()
        s3 = s3_client or boto3.client("s3", region_name=region)
        published = ext.upload_module(
            s3,
            module_dir=Path(module_dir),
            bucket=bucket,
            region=region,
            extension_base=extension_base,
            feature_id=feature_id,
            version=version,
            make_public=public,
        )
        return {
            "moduleUrl": published.module_url,
            "sha256": published.sha256,
            "pointerUrl": published.pointer_url,
            "zipKey": published.zip_key,
        }

    def deploy_extension(
        self,
        *,
        stack_name: str,
        parameters: Dict[str, str],
        terraform_dir: str,
        template_url: Optional[str] = None,
        module_url: Optional[str] = None,
        module_sha256: Optional[str] = None,
        optional_parameters: Optional[Dict[str, Optional[str]]] = None,
        extra_parameters: Optional[Dict[str, str]] = None,
        terraform_state: Optional[str] = None,
        terraform_lock_table: Optional[str] = None,
        terraform_use_lockfile: bool = False,
        terraform_bin: str = "terraform",
        allow_replace_stateful: bool = False,
        access_log_bucket: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Install or update an extension's Terraform module in its own root
        configuration (``idp_sdk/_core/extension_terraform.py``). Calls no
        CloudFormation API.

        Args:
            stack_name: The extension's name (its ``AWS::StackName``),
                ``<host>-feature-<featureId>`` as a CloudFormation install names it.
            parameters: CloudFormation parameter values the module must take
                (``MainStackName``, ``FeatureBucket``).
            terraform_dir: The root configuration directory.
            template_url: The published template; the module is the one
                ``<base>/terraform/latest.json`` beside it names.
            module_url: The module zip, in place of the pointer's.
            module_sha256: Its checksum, when known.
            optional_parameters: Values passed only where the module declares the
                parameter; ``None`` values are skipped.
            extra_parameters: The operator's values (``--parameters``), by
                CloudFormation name. Each must be a parameter the module declares
                and not one of ``parameters``; anything else is refused with the
                names the module takes. One for the same key as
                ``optional_parameters`` wins, as in ``idp-cli deploy``.
            terraform_state: ``local`` (default), ``s3://<bucket>/<key>``, or
                ``runner``: where the host's extension Terraform runner keeps the
                extension's state (:meth:`host_extension_runner_state`), so the
                runner and this method can each update or uninstall what the
                other installed. With ``runner`` every resource is tagged as the
                runner tags it, the module applied is recorded beside the state
                for the runner, a directory holding a state of its own has that
                state moved there (``terraform init -migrate-state``), and the
                deploy is refused when both hold a state, or when the extension
                is registered with the host but neither holds one (it was
                installed another way: a new plan would install it twice).
            terraform_lock_table: A DynamoDB lock table for an S3 state.
            terraform_use_lockfile: Lock an S3 state with S3-native locking
                (``use_lockfile``; Terraform or OpenTofu 1.10 or later).
            terraform_bin: ``terraform`` or ``tofu``.
            allow_replace_stateful: Apply a plan that deletes or replaces a
                resource holding data.
            access_log_bucket: The host's logging bucket (its host value
                ``LoggingBucketName``), where the module's custom-resource bridge
                bucket logs its access when the module reads one. None, for a host
                that does not publish it, leaves the bridge bucket unlogged.

        Every parameter of the module not given here keeps the value the
        directory's previous deploy gave it (``idp-cli-parameters.json``, or
        ``terraform.tfvars`` in a directory written before that record), as
        ``idp-cli deploy --terraform`` keeps a host's and a CloudFormation update
        keeps each parameter it is not given; a parameter new in the module takes
        its default.

        Returns:
            ``{"directory", "moduleUrl", "sha256", "outputs", "kept"}``, ``kept``
            the names of the parameters kept from the previous deploy.
        """
        from idp_sdk._core import extension_terraform as ext
        from idp_sdk._core import terraform_deploy as tf

        region = self._extension_region()
        url, sha = module_url, module_sha256
        if not url:
            if not template_url:
                raise IDPConfigurationError("pass template_url or module_url")
            pointer = ext.pointer_url_for_template(template_url)
            ext.check_pointer_is_current(template_url, pointer)
            url, sha = ext.resolve_module(None, pointer)
        data = tf.load_module_zip(url, sha)
        declared = set((tf.manifest_from_zip(data).get("parameters") or {}).keys())
        extra = dict(extra_parameters or {})
        managed = sorted(k for k in extra if k in parameters or k == "HostValueSource")
        if managed:
            raise IDPConfigurationError(
                f"the installer sets {', '.join(managed)} itself; use its own "
                "option instead of --parameters"
            )
        unknown = sorted(k for k in extra if k not in declared)
        if unknown:
            valid = sorted(declared - set(parameters) - {"HostValueSource"})
            raise IDPConfigurationError(
                f"the extension module declares no parameter {', '.join(unknown)}. "
                f"It takes: {', '.join(valid) or '(none)'}"
            )
        values = dict(parameters)
        for key, value in (optional_parameters or {}).items():
            if value is not None and key in declared:
                values[key] = value
        # Last, so a --parameters value wins over the option for the same key, as
        # in idp-cli deploy.
        values.update(extra)
        runner_state = None
        if terraform_state == RUNNER_STATE:
            host = parameters.get("MainStackName") or ""
            runner_state = self._runner_mode(
                host,
                stack_name,
                terraform_dir,
                terraform_lock_table,
                terraform_use_lockfile,
                terraform_bin,
            )
            deployment = runner_state.deployment
            runner_state.apply_boundary(values, declared)
            runner_state.before_deploy()
        else:
            deployment = ext.ExtensionDeployment(
                directory=Path(terraform_dir).resolve(),
                region=region,
                stack_name=stack_name,
                terraform_bin=terraform_bin,
                state=ext.StateLocation.parse(
                    terraform_state,
                    region,
                    terraform_lock_table,
                    terraform_use_lockfile,
                ),
            )
        manifest = deployment.write(
            data, url, values, access_log_bucket=access_log_bucket
        )
        deployment.apply(manifest, allow_replace_stateful=allow_replace_stateful)
        if runner_state is not None:
            runner_state.record_module(data, manifest, values)
        return {
            "directory": str(deployment.directory),
            "moduleUrl": url,
            "sha256": deployment.module_sha256,
            "outputs": deployment.outputs(),
            "kept": list(deployment.kept),
        }

    def destroy_extension(
        self,
        *,
        stack_name: str,
        terraform_dir: str,
        terraform_state: Optional[str] = None,
        terraform_lock_table: Optional[str] = None,
        terraform_use_lockfile: bool = False,
        terraform_bin: str = "terraform",
        host: Optional[str] = None,
    ) -> List[str]:
        """Uninstall an extension deployed by :meth:`deploy_extension`:
        ``terraform destroy`` in its root configuration, after removing from
        state what its template retains. Returns those retained addresses.

        With ``terraform_state="runner"`` (``host`` required) an extension whose
        state is the runner's is destroyed with that state, and with the module
        the last apply recorded beside it when the directory holds none, so it
        works from a new directory; an extension whose state is still in
        ``terraform_dir`` is destroyed from there. Refused when both, or
        neither, hold a state."""
        from idp_sdk._core import extension_terraform as ext

        region = self._extension_region()
        if terraform_state == RUNNER_STATE:
            if not host:
                raise IDPConfigurationError("terraform_state='runner' needs host")
            mode = self._runner_mode(
                host,
                stack_name,
                terraform_dir,
                terraform_lock_table,
                terraform_use_lockfile,
                terraform_bin,
            )
            return mode.destroy()
        deployment = ext.ExtensionDeployment(
            directory=Path(terraform_dir).resolve(),
            region=region,
            stack_name=stack_name,
            terraform_bin=terraform_bin,
            state=ext.StateLocation.parse(
                terraform_state, region, terraform_lock_table, terraform_use_lockfile
            ),
        )
        return deployment.destroy()

    def host_extension_runner_state(self, host: str) -> Any:
        """The host's extension Terraform runner state location, as a
        ``RunnerState`` (``bucket``, ``kms_key_id``), read from Parameter Store
        (``/idp/<host>/ExtensionTerraformStateBucketName``, the host's
        ``CustomerManagedEncryptionKeyArn`` and
        ``/idp/<host>/ExtensionTerraformPermissionsBoundaryArn``). Raises
        ``IDPConfigurationError`` when the host publishes no runner bucket (its
        runner is off, or it is not a Terraform host), and when it publishes no
        boundary beside it: the runner puts one on every role, so a deploy that
        shares its state without it would remove it from them."""
        import boto3

        from idp_sdk._core import extension_terraform_host as eth

        ssm = boto3.client("ssm", region_name=self._extension_region())

        def value(name: str) -> str:
            try:
                return str(
                    ssm.get_parameter(Name=f"/idp/{host}/{name}")["Parameter"]["Value"]
                )
            except Exception as exc:  # noqa: BLE001 - ClientError, read by its code
                code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
                if code == "ParameterNotFound":
                    return ""
                raise IDPConfigurationError(
                    f"cannot read /idp/{host}/{name} ({code or exc}); "
                    "--terraform-state runner needs ssm:GetParameter on "
                    + ssm_parameter_arn(self._extension_region(), f"/idp/{host}/{name}")
                ) from None

        bucket = value(eth.RUNNER_STATE_BUCKET_PARAMETER)
        if not bucket:
            raise IDPConfigurationError(
                f"host {host!r} publishes no /idp/{host}/"
                f"{eth.RUNNER_STATE_BUCKET_PARAMETER}: it has no extension Terraform "
                "runner (EnableExtensionTerraformRunner=true on a Terraform host), "
                "so there is no runner state to use. Pass --terraform-state local "
                "or s3://<bucket>/<key> instead"
            )
        boundary = value(eth.RUNNER_PERMISSIONS_BOUNDARY_PARAMETER)
        if not boundary:
            name = f"/idp/{host}/{eth.RUNNER_PERMISSIONS_BOUNDARY_PARAMETER}"
            raise IDPConfigurationError(
                f"host {host!r} publishes its runner's state bucket but no {name}, "
                "the permissions boundary its runner puts on every role an "
                "extension creates, so a deploy sharing the runner's state could "
                "remove it from those roles; nothing was changed. Update the host "
                "to a release that publishes it"
            )
        return eth.RunnerState(
            bucket=bucket,
            kms_key_id=value("CustomerManagedEncryptionKeyArn") or None,
            permissions_boundary_arn=boundary,
        )

    def _runner_mode(
        self,
        host: str,
        stack_name: str,
        terraform_dir: str,
        lock_table: Optional[str],
        use_lockfile: bool,
        terraform_bin: str,
    ) -> "_RunnerStateMode":
        if not host:
            raise IDPConfigurationError("terraform_state='runner' needs the host name")
        if lock_table:
            raise IDPConfigurationError(
                "--terraform-lock-table does not apply to --terraform-state runner, "
                "which locks the state with S3-native locking as the runner does"
            )
        del use_lockfile  # the runner's state is always use_lockfile
        return _RunnerStateMode(
            self, host, stack_name, Path(terraform_dir).resolve(), terraform_bin
        )

    # -- extensions as a Terraform host serves them (web UI and runner) --------

    @staticmethod
    def host_extension_names(host: str, feature_id: str) -> Dict[str, str]:
        """``{"stackName", "stateKey", "installedModuleKey"}`` of an extension the
        host's extension Terraform runner manages; refuses a malformed id with
        ``ValueError``."""
        from idp_sdk._core import extension_terraform_host as eth

        stack = eth.feature_stack_name(host, eth.check_feature_id(feature_id))
        return {
            "stackName": stack,
            "stateKey": eth.state_key(stack),
            "installedModuleKey": eth.installed_module_key(stack),
        }

    @staticmethod
    def host_extension_terraform_unavailable(
        catalog_entry: Dict[str, Any],
    ) -> Optional[str]:
        """Why a Terraform host cannot install the catalog entry's release (it
        reads the host's exports and publishes no Terraform module), or None."""
        from idp_sdk._core import extension_terraform_host as eth

        return eth.terraform_unavailable_reason(catalog_entry)

    @staticmethod
    def check_host_extension_action(action: Any) -> str:
        """``install``, ``update`` or ``uninstall``; anything else is ``ValueError``."""
        from idp_sdk._core import extension_terraform_host as eth

        return eth.check_action(action)

    def host_extension_module(
        self,
        catalog_entry: Dict[str, Any],
        *,
        artifact_bucket: str,
        artifact_prefix: str,
        s3_client: Any = None,
    ) -> Any:
        """The extension's current published module, read and checked as a host
        serves it (``idp_sdk/_core/extension_terraform_host.py``): only from this
        host's artifacts (or a marketplace extension's public seller bucket),
        and only when it matches its pointer's sha256 and its ``.sha256``.

        Returns a ``VerifiedModule`` (``location``, ``version``, ``module_url``,
        ``sha256``, ``data``, ``manifest``). Raises ``ExtensionModuleError``."""
        import boto3
        from botocore import UNSIGNED
        from botocore.config import Config

        from idp_sdk._core import extension_terraform_host as eth

        region = self._extension_region()
        location = eth.module_location(
            catalog_entry,
            region=region,
            artifact_bucket=artifact_bucket,
            artifact_prefix=artifact_prefix,
        )
        if location.public:
            client = boto3.client(
                "s3", region_name=region, config=Config(signature_version=UNSIGNED)
            )
        else:
            client = s3_client or boto3.client("s3", region_name=region)

        def read(bucket: str, key: str) -> bytes:
            if bucket != location.bucket or not key.startswith(f"{location.base}/"):
                raise eth.ExtensionModuleError(
                    f"s3://{bucket}/{key} is outside the extension's artifacts"
                )
            return client.get_object(Bucket=bucket, Key=key)["Body"].read()

        return eth.load_verified_module(location, read)

    @staticmethod
    def host_extension_configuration(
        module: Any,
        *,
        action: str,
        host: str,
        permissions_boundary_arn: Optional[str] = None,
        runner_state_bucket: Optional[str] = None,
        runner_state_kms_key_id: Optional[str] = None,
        access_log_bucket: Optional[str] = None,
    ) -> Dict[str, Any]:
        """The root configuration and commands that install, update or uninstall
        ``module`` from a pipeline of the customer's own (the same files
        :meth:`deploy_extension` writes, with the published zip as the module
        source and its sha256 checked by ``terraform init``). With
        ``runner_state_bucket`` (the host's runner is on) the backend, the tag and
        the ``idp-feature-cli`` command use the runner's state location, so an
        extension installed any of the three ways can be managed by the others.
        ``access_log_bucket`` is the host's logging bucket, for the module's
        bridge bucket (:meth:`deploy_extension`)."""
        from idp_sdk._core import extension_terraform_host as eth

        return eth.generate_configuration(
            module,
            action=action,
            host=host,
            permissions_boundary_arn=permissions_boundary_arn,
            runner=(
                eth.RunnerState(runner_state_bucket, runner_state_kms_key_id or None)
                if runner_state_bucket
                else None
            ),
            access_log_bucket=access_log_bucket,
        )

    @staticmethod
    def host_extension_refusal_command(
        catalog_entry: Dict[str, Any],
        *,
        host: str,
        region: str,
        action: str,
        artifact_bucket: str,
        artifact_prefix: str,
    ) -> Optional[str]:
        """The ``idp-feature-cli`` command that does ``action`` on an extension
        installed from the command line, moving its state to the runner's, for the
        runner's refusal; None when it cannot be built."""
        from idp_sdk._core import extension_terraform_host as eth

        return eth.runner_refusal_command(
            catalog_entry,
            host=host,
            region=region,
            action=action,
            artifact_bucket=artifact_bucket,
            artifact_prefix=artifact_prefix,
        )

    @staticmethod
    def host_extension_state_holds_resources(data: bytes, where: str) -> bool:
        """Whether a runner state read from ``where`` holds a managed resource
        (``extension_terraform_host.state_holds_resources``); raises
        ``ExtensionModuleError`` for one that cannot be read as a state."""
        from idp_sdk._core import extension_terraform_host as eth

        return eth.state_holds_resources(data, where)

    def host_extension_apply(
        self,
        module: Any,
        *,
        host: str,
        terraform_dir: str,
        state_bucket: str,
        state_kms_key_id: Optional[str] = None,
        previous_module: Optional[bytes] = None,
        permissions_boundary_arn: Optional[str] = None,
        terraform_bin: str = "terraform",
        access_log_bucket: Optional[str] = None,
    ) -> Dict[str, str]:
        """Install or update ``module`` (a ``VerifiedModule``) in a fresh root
        configuration with its state in ``state_bucket`` (S3-native locking):
        the extension Terraform runner's apply. ``previous_module`` is the zip
        the last apply installed, so the plan guard protects what that release
        holds. ``access_log_bucket`` is the host's logging bucket, for the
        module's bridge bucket (:meth:`deploy_extension`). Returns the parameter
        values applied."""
        from idp_sdk._core import extension_terraform_host as eth
        from idp_sdk._core import terraform_deploy as tf

        deployment = self._host_deployment(
            module.location.feature_id,
            host,
            terraform_dir,
            state_bucket,
            state_kms_key_id,
            terraform_bin,
        )
        if previous_module is not None:
            tf.install_module(deployment.directory, previous_module)
        values = eth.module_parameters(module, host, permissions_boundary_arn)
        manifest = deployment.write(
            module.data,
            module.module_url,
            values,
            access_log_bucket=access_log_bucket,
        )
        deployment.apply(manifest, allow_replace_stateful=False)
        return values

    def host_extension_destroy(
        self,
        module_data: bytes,
        *,
        host: str,
        feature_id: str,
        feature_bucket: Optional[str],
        terraform_dir: str,
        state_bucket: str,
        state_kms_key_id: Optional[str] = None,
        permissions_boundary_arn: Optional[str] = None,
        terraform_bin: str = "terraform",
        s3_client: Any = None,
    ) -> List[str]:
        """Uninstall an extension the runner installed, with the module zip and
        the ``FeatureBucket`` its install applied. Returns the retained addresses
        removed from state (left in the account). The state and its lock file
        are deleted afterwards."""
        from idp_sdk._core import extension_terraform_host as eth
        from idp_sdk._core import terraform_deploy as tf

        deployment = self._host_deployment(
            feature_id,
            host,
            terraform_dir,
            state_bucket,
            state_kms_key_id,
            terraform_bin,
        )
        values = {"MainStackName": host}
        if feature_bucket:
            values["FeatureBucket"] = feature_bucket
        declared = (tf.manifest_from_zip(module_data).get("parameters") or {}).keys()
        if permissions_boundary_arn and "PermissionsBoundaryArn" in declared:
            values["PermissionsBoundaryArn"] = permissions_boundary_arn
        deployment.write(module_data, "the installed module", values)
        kept = deployment.destroy()
        # The emptied state and its lock file, so a later install from the CLI
        # or the runner starts from nothing (eth.runner_state_objects).
        if s3_client is None:
            import boto3

            s3_client = boto3.client("s3", region_name=self._extension_region())
        for key in eth.runner_state_objects(deployment.stack_name):
            s3_client.delete_object(Bucket=state_bucket, Key=key)
        return kept

    def _host_deployment(
        self,
        feature_id: str,
        host: str,
        terraform_dir: str,
        state_bucket: str,
        state_kms_key_id: Optional[str],
        terraform_bin: str,
    ) -> Any:
        from idp_sdk._core import extension_terraform as ext

        region = self._extension_region()
        names = self.host_extension_names(host, feature_id)
        return ext.ExtensionDeployment(
            directory=Path(terraform_dir).resolve(),
            region=region,
            stack_name=names["stackName"],
            terraform_bin=terraform_bin,
            state=ext.StateLocation(
                bucket=state_bucket,
                key=names["stateKey"],
                region=region,
                use_lockfile=True,
                kms_key_id=state_kms_key_id or None,
            ),
            default_tags={RUNNER_TAG: host},
        )

    def adopt_awscc(
        self,
        terraform_dir: str,
        module: str,
        module_address: str = "module.idp",
        terraform_bin: str = "terraform",
        *,
        apply: bool = False,
    ) -> TerraformMigrationStepResult:
        """Prepare a root configuration you wrote yourself to upgrade onto a
        module that no longer creates resources through ``awscc``.

        ``idp-cli deploy --terraform`` does this itself. A deployment whose root
        configuration calls the module directly needs it once, before the first
        ``terraform plan`` on the new module: earlier modules created some
        resources through the ``hashicorp/awscc`` provider, and the new one
        writes them with ``hashicorp/aws``, which Terraform cannot move between.

        Reads the state with ``terraform state pull`` in ``terraform_dir``, and
        writes ``idp-adopt-awscc.tf`` there: one ``import`` block per resource
        the new module (``module``: its directory, zip, or ``idp-terraform.json``)
        adopts, at ``module_address``. With ``apply`` it then removes the old
        addresses from state (``terraform state rm``); without, it lists them.
        The resources stay in AWS throughout. The next ``terraform plan`` must
        show each import and no replacement of any of them; apply it, then delete
        the file.
        """
        from idp_sdk._core import terraform_adopt as adopt
        from idp_sdk._core import terraform_deploy as tf

        directory = Path(terraform_dir).resolve()
        manifest = _read_module_manifest(Path(module))
        runner = tf.TerraformRunner(terraform_bin, directory)
        state = adopt.raw_state(runner.capture("state", "pull"))
        adoptions = (
            adopt.plan_adoptions(state, manifest, module_address) if state else []
        )
        leftovers = adopt.leftover_awscc_addresses(state, [a.old for a in adoptions])
        forgotten = adopt.forgettable_leftovers(leftovers)
        destroyed = [a for a in leftovers if a not in forgotten]
        removed = [a.old for a in adoptions] + forgotten
        if adoptions:
            adopt.write_adoption_file(directory, adoptions)
        if apply and removed:
            runner.state_rm(removed)
        imports = adopt.read_adoption_file(directory)
        notes = []
        if forgotten:
            notes.append(
                "earlier API Gateway deployments are removed from state, not "
                "deleted: " + adopt.FORGET_LEFTOVER_TYPES["awscc_apigateway_deployment"]
            )
        if destroyed:
            notes.append(
                "the state still holds awscc resources the module no longer has; "
                "the plan destroys them through awscc, so keep an awscc provider "
                "configured for that apply: " + ", ".join(destroyed)
            )
        counted = adopt.counted_imports(imports)
        if counted:
            notes.append(
                "these imports exist only while the module's settings create them; "
                "keep the settings the earlier release had (for the stack KMS key, "
                "CustomerManagedKmsKeyArn empty), or the plan is refused with "
                f"{adopt.ADOPTION_TARGET_ABSENT_MARKER!r}: " + ", ".join(counted)
            )
        if not imports:
            notes.append(
                "nothing to adopt: the state holds no awscc resource the module replaces"
            )
        elif apply:
            notes.append(
                f"run `{Path(terraform_bin).name} plan`: it must import every address "
                f"in {adopt.ADOPTION_FILE} and replace none of them; then apply, and "
                "delete that file"
            )
        else:
            # The dry run's remedy is worded by each caller (the CLI: --apply),
            # so this note states only the fact.
            notes.append(
                "nothing was removed from state: this was a dry run, and the old "
                "addresses must leave the state before the first plan (this step "
                "removes them when it makes its changes, or remove them yourself "
                "with `terraform state rm`)"
            )
        return TerraformMigrationStepResult(
            phase="adopt-awscc",
            applied=bool(apply and removed),
            ok=True,
            changes=[f"state rm {a}" for a in removed]
            + [f"import {i.to} (id {i.id})" for i in imports],
            notes=notes,
            back_out=(
                [
                    "the removed addresses are listed above; `terraform import` each "
                    "into its old awscc address with the old module to put it back"
                ]
                if apply and removed
                else []
            ),
            details={
                "adoptionFile": str(directory / adopt.ADOPTION_FILE)
                if imports
                else None,
                "removed": removed,
                "leftoversDestroyed": destroyed,
                "imports": [{"to": i.to, "id": i.id} for i in imports],
            },
        )

    def rewrite_dependencies(
        self,
        terraform_dir: str,
        terraform_bin: str = "terraform",
        *,
        apply: bool = False,
        awscc_adopted: bool = False,
        clear_declared: bool = False,
    ) -> TerraformMigrationStepResult:
        """Rewrite the recorded dependencies that make an upgrade's plan fail with
        ``Error: Cycle``, for a root configuration you wrote yourself.

        ``idp-cli deploy --terraform`` does this itself when its plan reports the
        cycle. Terraform orders a plan's deletes by the dependencies the state
        recorded when it was last written, and on an upgrade those can tie
        resources the module keeps to resources it no longer declares. This
        reads the configuration in ``terraform_dir`` (following the modules
        ``terraform init`` installed) and the state, and removes the records
        that cross what the configuration still declares: with ``apply`` it
        writes the state it pulled to a backup file readable by its owner only,
        under ``~/.idp-cli/terraform-backups/`` rather than in ``terraform_dir``
        (:func:`state_backup_directory`; ``backup_path``), and pushes the
        rewritten state; without, it counts
        them. Run it only after ``terraform plan`` reports the cycle, then plan
        again.

        It refuses a directory that declares no resources (it is not where
        ``terraform plan`` runs), a module ``terraform init`` has not installed,
        and a state that still holds ``awscc`` resources the module adopts:
        ``adopt_awscc`` with ``apply`` comes first, because rewritten before it,
        the records of resources about to be adopted are read as records of
        resources being deleted. When the module's adoption list cannot be read,
        any ``awscc`` resource the configuration does not declare is refused the
        same way unless ``awscc_adopted`` says the adoption has run.

        ``clear_declared`` is the second rewrite, for a plan that still reports
        the cycle after the first (a state written by 0.6.15 or 0.6.16): every
        recorded dependency of each resource the configuration declares, or a
        ``moved`` block moves, is removed, so those resources are ordered by the
        configuration alone; removed resources keep theirs. ``idp-cli deploy
        --terraform`` runs it after the first one when its plan still cycles.
        """
        from idp_sdk._core import terraform_deploy as tf

        directory = Path(terraform_dir).resolve()
        found = tf.configuration_blocks(directory)
        if found is None:
            return self._rewrite_refused(
                f"the configuration in {directory} calls a module that is "
                "neither a local path nor installed by `terraform init`; run "
                "`terraform init` there first"
            )
        declared, forgotten, moved = found
        if not declared:
            return self._rewrite_refused(
                f"{directory} declares no resources and calls no module that "
                "does, so it is not a root configuration this can read; pass the "
                "directory where you run `terraform plan`"
            )
        runner = tf.TerraformRunner(terraform_bin, directory)
        state = runner.state_pull()
        if state.get("resources"):
            order = _awscc_before_rewrite(directory, state, declared, awscc_adopted)
            if order:
                return self._rewrite_refused(order)
            pulled = json.loads(json.dumps(state))
            count = tf.strip_boundary_dependencies(
                state, declared, forgotten, moved=moved, clear_declared=clear_declared
            )
        else:
            pulled, count = state, 0
        backup: Optional[str] = None
        if apply and count:
            backup = str(_write_state_backup(directory, pulled))
            state["serial"] = int(state.get("serial") or 0) + 1
            tf._push_private_state(runner, state)
        noun = "dependency" if count == 1 else "dependencies"
        notes = []
        second = (
            "if the plan still reports Error: Cycle, run this again with "
            "clear_declared=True (--clear-declared)"
        )
        if not count and clear_declared:
            notes.append(
                "nothing to rewrite: no resource the configuration declares has a "
                "recorded dependency, so a cycle has another cause"
            )
        elif not count:
            notes.append(
                "nothing to rewrite: no recorded dependency crosses what the "
                f"configuration declares; {second}"
            )
        elif apply:
            notes.append(
                f"run `{Path(terraform_bin).name} plan` again: the deletes are now "
                "ordered without the removed records"
                + ("" if clear_declared else f"; {second}")
            )
        else:
            # The dry run's remedy is worded by each caller (the CLI: --apply).
            notes.append("nothing was pushed: this was a dry run")
        change = (
            f"{'removed' if apply else 'remove'} {count} recorded {noun} of "
            "resources the configuration declares"
            if clear_declared
            else f"{'removed' if apply else 'remove'} {count} recorded {noun} on "
            "resources the configuration no longer declares"
        )
        return TerraformMigrationStepResult(
            phase="rewrite-dependencies",
            applied=bool(apply and count),
            ok=True,
            changes=[change] if count else [],
            notes=notes,
            backup_path=backup,
            back_out=(
                [
                    "only recorded dependencies changed, and the next apply records "
                    "them again from the configuration; to put the state back as "
                    f"it was, `{Path(terraform_bin).name} state push -force "
                    f"{backup}` before that apply"
                ]
                if backup
                else []
            ),
            details={"removedDependencies": count},
        )

    @staticmethod
    def _rewrite_refused(finding: str) -> TerraformMigrationStepResult:
        return TerraformMigrationStepResult(
            phase="rewrite-dependencies",
            applied=False,
            ok=False,
            findings=[finding],
        )


def ssm_parameter_arn(region: str, name: str) -> str:
    """The ARN of the Parameter Store parameter ``name`` (``/idp/<host>/...``) in
    ``region`` and the caller's account, for a refusal to name the grant exactly.
    The account is read with ``sts:GetCallerIdentity``; when that fails the ARN
    is still printed, with the account the credentials belong to named in words."""
    import boto3

    partition = boto3.session.Session().get_partition_for_region(region) or "aws"
    try:
        account = boto3.client("sts", region_name=region).get_caller_identity()[
            "Account"
        ]
    except Exception:  # noqa: BLE001 - the message still names the path
        return (
            f"arn:{partition}:ssm:{region}:(the account of these credentials):"
            f"parameter{name}"
        )
    return f"arn:{partition}:ssm:{region}:{account}:parameter{name}"


class _RunnerStateMode:
    """``terraform_state="runner"`` of deploy_extension / destroy_extension: the
    extension's state, the module record and the tag where the host's extension
    Terraform runner keeps and expects them (``terraform_runner/runner.py``)."""

    def __init__(self, op: Any, host: str, stack_name: str, directory: Path, binary):
        import boto3

        from idp_sdk._core import extension_terraform as ext
        from idp_sdk._core import extension_terraform_host as eth

        self.op = op
        self.host = host
        self.stack_name = stack_name
        self.region = op._extension_region()
        self.runner = op.host_extension_runner_state(host)
        self.location = self.runner.location(stack_name, self.region)
        self.module_key = eth.installed_module_key(stack_name)
        self.s3 = boto3.client("s3", region_name=self.region)
        self.deployment = ext.ExtensionDeployment(
            directory=directory,
            region=self.region,
            stack_name=stack_name,
            terraform_bin=binary,
            state=self.location,
            default_tags={RUNNER_TAG: host},
        )

    def apply_boundary(self, values: Dict[str, str], declared: Any) -> None:
        """Give the module the permissions boundary the runner puts on every role
        it creates, so sharing the runner's state never plans its removal. A
        different value given explicitly is refused: it would replace the boundary
        on roles the runner made, and the runner's next run would put its own
        back."""
        from idp_sdk._core import extension_terraform_host as eth

        name = eth.PERMISSIONS_BOUNDARY_PARAMETER
        if name not in declared:
            return
        boundary = self.runner.permissions_boundary_arn
        given = values.get(name)
        if given and given != boundary:
            raise IDPConfigurationError(
                f"--permissions-boundary-arn {given} differs from {boundary}, the "
                f"boundary host {self.host}'s extension Terraform runner puts on "
                "every role an extension creates; with --terraform-state runner "
                "the extension takes the runner's. Leave the option out, or pass "
                "that ARN"
            )
        values[name] = boundary

    @property
    def _where(self) -> str:
        return f"s3://{self.location.bucket}/{self.location.key}"

    def _holds_state(self) -> bool:
        """Whether the runner's location holds a state of the extension: one with
        a managed resource in it. An emptied state, which an uninstall leaves
        when its object could not be removed, is no state. An unreadable one is
        refused rather than guessed."""
        from idp_sdk._core import extension_terraform_host as eth

        try:
            response = self.s3.get_object(
                Bucket=self.location.bucket, Key=self.location.key
            )
        except Exception as exc:  # noqa: BLE001 - ClientError, read by its code
            code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
            if code in ("404", "NoSuchKey", "NotFound"):
                return False
            raise IDPConfigurationError(
                f"cannot read {self._where} ({code or exc}); --terraform-state "
                "runner needs read and write access to the runner's state bucket "
                "and its KMS key"
            ) from None
        try:
            return eth.state_holds_resources(response["Body"].read(), self._where)
        except eth.ExtensionModuleError as exc:
            raise IDPConfigurationError(str(exc)) from None

    def _remove_state(self) -> None:
        """After an uninstall: the emptied state and its lock file go with the
        module record, so a later install from either side starts from nothing
        rather than from a state object that only looks like an install."""
        from idp_sdk._core import extension_terraform_host as eth

        for key in eth.runner_state_objects(self.stack_name):
            self.s3.delete_object(Bucket=self.location.bucket, Key=key)

    def _registered_version(self) -> Optional[str]:
        """The installed version the host's registration records, or None when
        it records none; raises when the registration cannot be read."""
        import boto3

        from idp_sdk._core import host_value_drift as hvd

        feature_id = self.stack_name.removeprefix(f"{self.host}-feature-")
        try:
            ssm = boto3.client("ssm", region_name=self.region)
            table = hvd.installed_features_table(ssm, self.host)
            item = (
                boto3.resource("dynamodb", region_name=self.region)
                .Table(table)
                .get_item(Key={"featureId": feature_id})
                .get("Item")
            )
        except Exception as exc:  # noqa: BLE001 - refused rather than guessed
            # This parameter is the host's own, outside the /idp/<host>/ contract.
            name = hvd.INSTALLED_FEATURES_PARAMETER.format(host=self.host)
            raise IDPConfigurationError(
                f"neither {self._where} nor {self.deployment.directory} holds a state "
                f"of {self.stack_name}, and whether the host already has it installed "
                f"cannot be read ({exc}), so it is not installed as new. This needs "
                f"ssm:GetParameter on {ssm_parameter_arn(self.region, name)} and "
                "dynamodb:GetItem on the table it names"
            ) from None
        if not item:
            return None
        return str(item.get("installedVersion") or "an unknown version")

    def before_deploy(self) -> None:
        """Refuse what would lose or duplicate a state; install the module the
        last runner-state apply recorded, so the plan guard protects what it
        holds."""
        from idp_sdk._core import terraform_deploy as tf

        here = self.deployment.state_kept_elsewhere()
        there = self._holds_state()
        if here and there:
            raise IDPConfigurationError(
                f"{self.deployment.directory} keeps a state of {self.stack_name} and "
                f"{self._where} holds one too, so neither is moved over the other. "
                "Find out which is the extension's, and remove the other (keep a "
                "copy) before deploying again"
            )
        if not here and not there:
            version = self._registered_version()
            if version is not None:
                raise IDPConfigurationError(
                    f"{self.stack_name} is already installed on {self.host} "
                    f"({version}), and neither {self._where} nor "
                    f"{self.deployment.directory} holds its state: it was installed "
                    "with CloudFormation, or from another directory. Run this from "
                    "the directory it was installed from (its state then moves to "
                    "the runner's), or update it the way it was installed"
                )
        # The destination was checked above and holds no state, so a state kept
        # elsewhere in the directory may be moved to it (only this caller allows
        # that move; ExtensionDeployment.may_move_state).
        self.deployment.may_move_state = not there
        if there and not (self.deployment.directory / tf.LOCAL_MODULE_DIR).is_dir():
            previous = self._recorded_module()
            if previous is not None:
                tf.install_module(self.deployment.directory, previous)

    def _recorded_module(self) -> Optional[bytes]:
        try:
            response = self.s3.get_object(
                Bucket=self.location.bucket, Key=self.module_key
            )
        except Exception as exc:  # noqa: BLE001
            code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
            if code in ("404", "NoSuchKey", "NotFound"):
                return None
            raise IDPConfigurationError(
                f"cannot read s3://{self.location.bucket}/{self.module_key} ({exc})"
            ) from None
        data = response["Body"].read()
        recorded = (response.get("Metadata") or {}).get("sha256")
        if hashlib.sha256(data).hexdigest() != recorded:
            raise IDPConfigurationError(
                f"s3://{self.location.bucket}/{self.module_key} does not match its "
                "recorded sha256"
            )
        self.recorded_metadata = response.get("Metadata") or {}
        return data

    def record_module(
        self, data: bytes, manifest: Dict[str, Any], values: Dict[str, str]
    ) -> None:
        """Record the module applied beside the state, as the runner records it,
        so the runner's next update guards what it protects and its uninstall
        destroys with it."""
        self.s3.put_object(
            Bucket=self.location.bucket,
            Key=self.module_key,
            Body=data,
            Metadata={
                "sha256": hashlib.sha256(data).hexdigest(),
                "version": str(manifest.get("version") or ""),
                "featurebucket": str(values.get("FeatureBucket") or ""),
            },
            ContentType="application/zip",
        )

    def destroy(self) -> List[str]:
        from idp_sdk._core import extension_terraform as ext
        from idp_sdk._core import terraform_deploy as tf

        directory = self.deployment.directory
        here = self.deployment.state_kept_elsewhere()
        there = self._holds_state()
        if here and there:
            raise IDPConfigurationError(
                f"{directory} keeps a state of {self.stack_name} and {self._where} "
                "holds one too; find out which is the extension's before destroying"
            )
        if here:
            # Installed from this directory with its own state: destroyed there.
            local = ext.ExtensionDeployment(
                directory=directory,
                region=self.region,
                stack_name=self.stack_name,
                terraform_bin=self.deployment.terraform_bin,
            )
            backend = directory / "backend.tf"
            if backend.is_file():
                raise IDPConfigurationError(
                    f"{backend} names another state location; destroy with the "
                    "--terraform-state it was installed with"
                )
            return local.destroy()
        if not there:
            raise IDPConfigurationError(
                f"neither {self._where} nor {directory} holds a state of "
                f"{self.stack_name}, so there is nothing this can destroy"
            )
        has_module = (directory / tf.LOCAL_MODULE_DIR).is_dir()
        if not has_module:
            data = self._recorded_module()
            if data is None:
                raise IDPConfigurationError(
                    f"{self._where} holds the state, but no module is recorded "
                    f"beside it and {directory} holds none; uninstall it with the "
                    "host's runner, or from the directory it was installed from"
                )
            meta = getattr(self, "recorded_metadata", {})
            values = {"MainStackName": self.host}
            if meta.get("featurebucket"):
                values["FeatureBucket"] = meta["featurebucket"]
            self.apply_boundary(
                values, (tf.manifest_from_zip(data).get("parameters") or {}).keys()
            )
            self.deployment.write(data, "the recorded module", values)
        else:
            backend = self.location.backend_tf()
            (directory / "backend.tf").write_text(backend or "")
        kept = self.deployment.destroy()
        self.s3.delete_object(Bucket=self.location.bucket, Key=self.module_key)
        self._remove_state()
        return kept


#: How many addresses a refusal names before it says how many more there are.
_LISTED_ADDRESSES = 5


def _listed(addresses: List[str]) -> str:
    shown = ", ".join(addresses[:_LISTED_ADDRESSES])
    more = len(addresses) - _LISTED_ADDRESSES
    return shown + (f" and {more} more" if more > 0 else "")


def _awscc_before_rewrite(
    directory: Path, state: Dict[str, Any], declared: set, awscc_adopted: bool
) -> str:
    """Why the dependency rewrite must wait for ``adopt-awscc --apply``, or "".

    The adoption removes the old ``awscc`` addresses from state and imports the
    same resources at new ones. Rewritten before it, the records kept resources
    hold of those old addresses are read as records of resources the module no
    longer declares, and dropped, although the resources are being adopted
    rather than deleted. The module's ``idp-terraform.json`` (in the directory
    ``terraform init`` installed it in) lists what it adopts, so with it this
    refuses exactly the adoptions not yet made; an ``awscc`` resource it does not
    adopt is one the plan destroys, which the rewrite is for. Without it any
    undeclared ``awscc`` resource is refused unless ``awscc_adopted``.
    """
    from idp_sdk._core import terraform_adopt as adopt
    from idp_sdk._core import terraform_deploy as tf

    undeclared = [
        a
        for a in adopt.leftover_awscc_addresses(state, [])
        if tf.strip_instance_keys(a) not in declared
    ]
    if not undeclared:
        return ""
    manifests: List[Tuple[str, Path, Dict[str, Any]]] = []
    for key, module_dir in sorted(tf.installed_modules(directory).items()):
        path = module_dir / tf.MANIFEST_NAME
        if not key or not path.is_file():
            continue
        try:
            manifest = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(manifest, dict):
            address = "module." + ".module.".join(key.split("."))
            manifests.append((address, module_dir, manifest))
    command = f"idp-cli terraform adopt-awscc --terraform-dir {directory}"
    if manifests:
        for address, module_dir, manifest in manifests:
            pending = [a.old for a in adopt.plan_adoptions(state, manifest, address)]
            if pending:
                return (
                    f"the state still holds {len(pending)} awscc resource(s) the "
                    f"module at {address} adopts ({_listed(pending)}); run "
                    f"`{command} --module {module_dir} --module-address {address} "
                    "--apply` first, then plan, "
                    "and run this only if that plan still reports Error: Cycle"
                )
        return ""
    if awscc_adopted:
        return ""
    return (
        f"the state holds {len(undeclared)} awscc resource(s) the configuration "
        f"does not declare ({_listed(undeclared)}), and no module "
        f"`terraform init` installed carries the {tf.MANIFEST_NAME} that says "
        f"which of them it adopts; run `{command} --module <the module> "
        "--module-address <its address in the configuration> --apply` "
        "first, or, if it has already run, pass awscc_adopted=True "
        "(--awscc-adopted)"
    )


def _write_state_backup(
    directory: Path,
    state: Dict[str, Any],
    kind: str = "idp-rewrite-dependencies-backup",
) -> Path:
    """Write ``state`` to a new file in :func:`state_backup_directory`, readable
    by its owner only: it holds every value in the state."""
    from idp_sdk._core import terraform_deploy as tf
    from idp_sdk._core import terraform_migrate as tm

    folder = state_backup_directory(directory)
    _private_directory(folder)
    path = folder / f"{kind}-{tm.timestamp()}.tfstate"
    tf.write_private(path, json.dumps(state, indent=1))
    return path.resolve()


def _read_module_manifest(path: Path) -> Dict[str, Any]:
    """``idp-terraform.json`` from a module directory, a module zip, or the file."""
    from idp_sdk._core import terraform_deploy as tf

    if path.is_dir():
        path = path / tf.MANIFEST_NAME
    if not path.exists():
        raise IDPConfigurationError(f"{path} does not exist")
    if path.suffix == ".zip":
        return tf.manifest_from_zip(path.read_bytes())
    return json.loads(path.read_text())


@isolated_calls
class GenaiIdpTerraformMigration:
    """Move a ``genai-idp-terraform`` deployment onto the built-in module in place.

    Every method works on the new deployment's root configuration directory
    (``terraform_dir``, default ``./idp-terraform/<stack_name>``), where ``plan``
    writes ``adopt.tf`` and the ``genai-idp-terraform-migration/`` directory the
    later phases read. Methods that change something are dry runs unless
    ``apply=True``; each returns what it changes (or would) in ``changes``.
    """

    def __init__(self, client, sleep: Callable[[float], None] = time.sleep):
        self._client = client
        self._sleep = sleep
        self._role_arn: Optional[str] = None
        self._session: Any = None

    # -- helpers ------------------------------------------------------------

    def _region(self) -> str:
        region = self._client._region
        if not region:
            raise IDPConfigurationError(
                "a region is required for a Terraform migration"
            )
        return region

    def _use_role(self, role_arn: Optional[str]) -> None:
        """Make every AWS call this object makes use ``role_arn``, as Terraform
        does (None: the ambient credentials, as Terraform then does too)."""
        if role_arn != self._role_arn or self._session is None:
            self._role_arn = role_arn
            self._session = None

    def _use_terraform_credentials(self, directory: Path) -> None:
        from idp_sdk._core import terraform_migrate as tm

        self._use_role(tm.terraform_role_arn(directory / "main.tf"))

    def _boto(self, service: str):
        """A client with the credentials Terraform uses for this deployment.

        Terraform's providers assume ``--terraform-assume-role-arn`` when one was
        given, so the migration's own reads and writes (the admin-user lookup,
        the freeze, the configuration fix, the retention check and the apply's
        preconditions) assume the same role, from the ambient credentials, rather
        than acting in whatever account those point at.
        """
        import boto3

        region = self._region()
        if self._session is None:
            if self._role_arn:
                creds = boto3.client("sts", region_name=region).assume_role(
                    RoleArn=self._role_arn,
                    RoleSessionName="idp-cli-terraform-migrate",
                )["Credentials"]
                self._session = boto3.session.Session(
                    aws_access_key_id=creds["AccessKeyId"],
                    aws_secret_access_key=creds["SecretAccessKey"],
                    aws_session_token=creds["SessionToken"],
                    region_name=region,
                )
            else:
                self._session = boto3.session.Session(region_name=region)
        return self._session.client(service, region_name=region)

    def _directory(self, terraform_dir: Optional[str]) -> Path:
        name = self._client._require_stack(None)
        return Path(terraform_dir or Path("idp-terraform") / name).resolve()

    def _migration_dir(self, directory: Path) -> Path:
        from idp_sdk._core import terraform_migrate as tm

        return directory / tm.MIGRATION_DIR

    def _load(self, directory: Path):
        from idp_sdk._core import terraform_migrate as tm

        path = self._migration_dir(directory) / tm.PLAN_FILE
        if not path.is_file():
            raise IDPConfigurationError(
                f"{path} does not exist; run the `plan` phase for this deployment first"
            )
        plan = tm.MigrationPlan.from_json(json.loads(path.read_text()))
        self._use_terraform_credentials(directory)
        return plan

    def _tfvars(self, directory: Path) -> Dict[str, Any]:
        from idp_sdk._core import terraform_deploy as tf

        path = directory / "terraform.tfvars"
        return tf.parse_tfvars(path.read_text()) if path.is_file() else {}

    def _user_lookup(self, pool_id: str, username: str):
        from botocore.exceptions import ClientError

        from idp_sdk._core import terraform_migrate as tm

        cognito = self._boto("cognito-idp")
        try:
            cognito.admin_get_user(UserPoolId=pool_id, Username=username)
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") == "UserNotFoundException":
                return tm.UserLookup(exists=False)
            raise
        groups = cognito.admin_list_groups_for_user(
            UserPoolId=pool_id, Username=username
        )
        return tm.UserLookup(
            exists=True, groups=[g["GroupName"] for g in groups.get("Groups", [])]
        )

    # -- remove-mcp (before plan) ----------------------------------------------

    def remove_mcp(
        self,
        old_terraform_dir: str,
        terraform_bin: str = "terraform",
        *,
        apply: bool = False,
    ) -> TerraformMigrationStepResult:
        """Destroy the old deployment's MCP integration, before ``plan``.

        ``plan`` refuses an old state holding upstream's MCP integration
        (``module.mcp_integration``): its AgentCore gateway is a CloudFormation
        stack whose custom resource runs on delete, and its OAuth resource server
        would stay in the adopted user pool, where Cognito refuses the new
        deployment's resource server of the same identifier. The new deployment
        creates its own gateway, app clients and resource server with
        ``EnableMCP=true``.

        Plans a targeted destroy of every ``module.mcp_integration`` instance in
        ``old_terraform_dir`` (``terraform plan -destroy -target=...``) and refuses
        the plan when it would delete anything but a delete of a type the migration
        recreates anyway, or, inside the MCP module, the gateway stack and the
        resource server. A targeted destroy also destroys what depends on its
        target: with upstream ``v0.6.9-tf.0`` that is the old deployment's API
        dispatcher and API Gateway stage, so the old web UI has no API from then on.
        The result lists those resources. Without ``apply`` that is all it does
        (the saved plan is removed again). With ``apply`` the old state is saved to a
        backup file under ``~/.idp-cli/terraform-backups/`` first (never in
        ``old_terraform_dir``, which is typically a git checkout), the checked plan is applied, and
        the gateway and the resource server are then looked up: the old gateway
        manager reports success even when deleting the gateway failed, so the
        stack's deletion alone does not show the gateway is gone.
        """
        from botocore.exceptions import ClientError

        from idp_sdk._core import terraform_deploy as tf
        from idp_sdk._core import terraform_migrate as tm

        old = tf.TerraformRunner(terraform_bin, Path(old_terraform_dir).resolve())
        binary = Path(terraform_bin).name
        state = old.state_pull()
        modules = tm.mcp_modules(state)
        if not modules:
            return TerraformMigrationStepResult(
                phase="remove-mcp",
                applied=False,
                ok=True,
                notes=[
                    f"the state in {old.directory} holds no {tm.MCP_MODULE} module, "
                    "so there is nothing to remove"
                ],
            )
        parts = tm.mcp_parts(state, modules)
        plan_file = "idp-remove-mcp.tfplan"
        plan_path = old.directory / plan_file
        backup: Optional[Path] = None
        try:
            old.run(
                "plan",
                "-destroy",
                "-input=false",
                f"-out={plan_file}",
                *(f"-target={m}" for m in modules),
            )
            destroy = old.show_plan(plan_file)
            problems, deleted, outside = tm.mcp_destroy_problems(destroy, modules)
            details: Dict[str, Any] = {
                "modules": modules,
                "deletions": deleted,
                "outsideMcp": outside,
                "gatewayIds": parts.gateway_ids,
            }
            changes = [f"destroy {a}" for a in deleted]
            notes: List[str] = []
            if outside:
                types = sorted({a.rsplit(".", 2)[-2] for a in outside})
                notes.append(
                    f"{len(outside)} of the {len(deleted)} resources destroyed are "
                    "outside the MCP module, because they depend on it: "
                    + ", ".join(outside)
                    + f" (types {', '.join(types)}). With upstream's configurations "
                    "these are the old deployment's API (dispatcher, configuration "
                    "resolver, API Gateway stage), so the old web UI has no API from "
                    "this step until users move to the new deployment's. Read the "
                    "list: the command refuses queues, state machines, event rules "
                    "and event source mappings outside the MCP module, but not a "
                    "function the processing path might share."
                )
            if parts.stacks and not parts.gateway_ids:
                notes.append(
                    f"the state records no {tm.MCP_GATEWAY_OUTPUT} output for the "
                    "gateway stack, so this command cannot check that the AgentCore "
                    "gateway is deleted; look it up afterwards with `aws "
                    "bedrock-agentcore-control list-gateways` (it is named "
                    "<prefix>-<suffix>-api-analytics-gateway)"
                )
            if problems or not apply:
                return TerraformMigrationStepResult(
                    phase="remove-mcp",
                    applied=False,
                    ok=not problems,
                    changes=changes,
                    findings=problems,
                    notes=notes,
                    details=details,
                )
            # Never inside the old root configuration, which is typically a git
            # checkout, while the state holds the deployment's secret values.
            backup = _write_state_backup(
                old.directory, state, "old-state-backup-before-remove-mcp"
            )
            old.apply_plan(plan_file)
        finally:
            plan_path.unlink(missing_ok=True)

        findings: List[str] = []
        left = tm.mcp_modules(old.state_pull())
        if left:
            findings.append(f"the old state still holds {', '.join(left)}")
        # The lookups below use this client's credentials and Region, which are not
        # necessarily the old configuration's providers'. In another account or
        # Region every lookup answers "not found", which would read as deleted, so
        # they run only when the gateway stack's ARN puts it in this account and
        # Region and every resource server's pool id is in this Region. With no
        # stack ARN recorded the account cannot be confirmed, so nothing is looked
        # up and the result says so.
        account = self._boto("sts").get_caller_identity()["Account"]
        region = self._region()
        located = [arn.split(":") for arn in parts.stack_arns]
        elsewhere = sorted(
            {
                f"account {p[4]} in {p[3]}" if len(p) > 4 else "an unreadable stack id"
                for p in located
                if len(p) <= 4 or (p[3], p[4]) != (region, account)
            }
            | {
                f"a user pool in {pool.split('_', 1)[0]}"
                for pool, _ in parts.resource_servers
                if pool.split("_", 1)[0] != region
            }
        )
        if (parts.gateway_ids or parts.resource_servers) and not located:
            elsewhere.append("an account the old state does not record")
        if elsewhere:
            lookups = [
                f"`aws bedrock-agentcore-control get-gateway --gateway-identifier {g}`"
                for g in parts.gateway_ids
            ] + [
                f"`aws cognito-idp describe-resource-server --user-pool-id {pool} "
                f"--identifier {ident}`"
                for pool, ident in parts.resource_servers
            ]
            findings.append(
                f"the old MCP integration is in {', '.join(elsewhere)}, and this "
                f"command's credentials and Region are account {account} in "
                f"{region}, so whether the gateway and the resource server are gone "
                "was not checked. A second run cannot check either, because the "
                "destroy has removed them from the old state. With credentials for "
                "the old deployment's account and Region, run "
                + (
                    " and ".join(lookups)
                    if lookups
                    else "`aws bedrock-agentcore-control list-gateways`"
                )
                + "; each should answer not found"
            )
            parts.gateway_ids, parts.resource_servers = [], []
        if parts.stacks and not parts.gateway_ids and not elsewhere:
            findings.append(
                "the old state recorded no gateway id, so whether the AgentCore "
                "gateway was deleted is unchecked: run `aws bedrock-agentcore-control "
                "list-gateways` and delete a leftover "
                "<prefix>-<suffix>-api-analytics-gateway (its targets first)"
            )
        agentcore = self._boto("bedrock-agentcore-control")
        for gateway in parts.gateway_ids:
            try:
                agentcore.get_gateway(gatewayIdentifier=gateway)
            except ClientError as e:
                if e.response.get("Error", {}).get("Code") == (
                    "ResourceNotFoundException"
                ):
                    continue
                findings.append(f"cannot read the old AgentCore gateway {gateway}: {e}")
                continue
            findings.append(
                f"the old AgentCore gateway {gateway} still exists (upstream's gateway "
                "manager reports success when deleting it fails). Delete its targets "
                "(`aws bedrock-agentcore-control list-gateway-targets` and "
                "`delete-gateway-target`), then the gateway (`delete-gateway "
                f"--gateway-identifier {gateway}`). It does not collide with the new "
                "deployment's gateway, but nothing would manage it."
            )
        cognito = self._boto("cognito-idp")
        for pool, identifier in parts.resource_servers:
            try:
                cognito.describe_resource_server(UserPoolId=pool, Identifier=identifier)
            except ClientError as e:
                if e.response.get("Error", {}).get("Code") == (
                    "ResourceNotFoundException"
                ):
                    continue
                findings.append(
                    f"cannot read the resource server {identifier} in the user pool "
                    f"{pool}: {e}"
                )
                continue
            findings.append(
                f"the resource server {identifier} is still in the user pool {pool}; "
                "the new deployment's apply would fail creating its own"
            )
        notes.append(
            f"Save the old state again before `plan`: `{binary} state pull > "
            "../old-idp.tfstate` in the old deployment's directory, the file `plan "
            "--old-state` reads."
        )
        return TerraformMigrationStepResult(
            phase="remove-mcp",
            applied=True,
            ok=not findings,
            changes=changes,
            findings=findings,
            notes=notes,
            back_out=[
                f"{binary} apply  # in {old.directory}: creates a new gateway, app "
                "clients and resource server, with new values"
            ],
            backup_path=str(backup),
            details=details,
        )

    # -- plan ---------------------------------------------------------------

    def plan(
        self,
        old_state_path: str,
        admin_email: str,
        parameters: Optional[Dict[str, str]] = None,
        *,
        module_url: Optional[str] = None,
        pointer_url: Optional[str] = None,
        terraform_dir: Optional[str] = None,
        terraform_bin: str = "terraform",
        assume_role_arn: Optional[str] = None,
    ) -> TerraformMigrationPlanResult:
        """Map the old state to the module and write the adoption files.

        Writes the new deployment's ``main.tf`` and ``terraform.tfvars`` (as
        ``client.stack.deploy_terraform`` would), runs ``terraform init``, then
        writes ``adopt.tf`` (one ``import {}`` block per adopted resource),
        ``genai-idp-terraform-migration/migration-plan.json`` and
        ``detach-addresses.txt``. Applies nothing and changes nothing in AWS; it
        reads the old user pool to find out whether ``admin_email`` names an
        existing user there.

        Args:
            old_state_path: The old deployment's ``terraform.tfstate``, or the
                output of ``terraform state pull`` in its directory.
            admin_email: The new deployment's admin user. When a user of exactly
                this name (usernames are case-sensitive) exists in the old pool it
                is adopted; otherwise the module creates one.
            parameters: Stack parameters by CloudFormation name. The plan adds the
                ones the old deployment requires (``ReportingBucketName``, and
                ``ExternalIdPEmailMutable`` when the old pool's email is mutable).
            module_url: Module zip URL. Without it, ``pointer_url`` is read.
            pointer_url: URL of an ``idp-terraform-latest.json`` pointer.
            terraform_dir: The new deployment's root configuration directory.
            terraform_bin: ``terraform``, ``tofu`` or a path to either.
            assume_role_arn: As for ``client.stack.deploy_terraform``. The
                migration's own AWS calls (here and in every later phase, which
                read it back from ``main.tf``) assume the same role.

        Raises:
            IDPConfigurationError: An old stateful resource with no verdict, an
                unsupported resource, a contradicting parameter, an ``adopt.tf``
                not written by this command, or a CloudFormation stack of this name.
        """
        from idp_sdk._core import terraform_deploy as tf
        from idp_sdk._core import terraform_migrate as tm
        from idp_sdk._core.terraform_stack import is_terraform_label

        name = self._client._require_stack(None)
        region = self._region()
        # The lookups below use the identity Terraform will use.
        self._use_role(tf.check_assume_role_arn(assume_role_arn))
        directory = self._directory(terraform_dir)
        runner = tf.TerraformRunner(terraform_bin, directory)
        try:
            old_state = json.loads(Path(old_state_path).read_text())
        except (OSError, ValueError) as e:
            raise IDPConfigurationError(f"cannot read {old_state_path}: {e}") from e
        # Fail on the old state before downloading anything.
        tm.load_old_state(old_state)

        adopt_path = directory / tm.ADOPT_FILE
        if adopt_path.exists() and tm.ADOPT_MARKER not in adopt_path.read_text():
            raise IDPConfigurationError(
                f"{adopt_path} exists and was not written by this command; refusing to "
                "overwrite it"
            )
        stack = self._client.stack._describe_stack(
            SimpleNamespace(cfn=self._boto("cloudformation")), name
        )
        if stack is not None and not is_terraform_label(stack):
            raise IDPConfigurationError(
                f"{name} is a CloudFormation stack; the new deployment needs a name no "
                "stack uses"
            )

        sha = None
        if not module_url:
            if not pointer_url:
                raise IDPConfigurationError(
                    "no Terraform module URL: pass module_url or pointer_url"
                )
            module_url, sha = tf.resolve_pointer(json.loads(tf.fetch_url(pointer_url)))
        module_zip = tf.load_module_zip(module_url, sha)
        manifest = tf.manifest_from_zip(module_zip)

        # Staged before main.tf is written for it, then swapped in; see
        # StackOperation.deploy_terraform.
        module_sha256 = tf.stage_module(directory, module_zip)

        def write_config(values: Dict[str, str]) -> None:
            tf.write_root_config(
                directory,
                region=region,
                module_url=module_url,
                stack_name=name,
                admin_email=admin_email,
                parameters=values,
                manifest=manifest,
                assume_role_arn=assume_role_arn,
                module_source=tf.LOCAL_MODULE_SOURCE,
                module_sha256=module_sha256,
            )

        # init needs a configuration; the parameters the old state requires are
        # known only once the module is installed, so the config is written twice.
        try:
            write_config(dict(parameters or {}))
        except BaseException:
            try:
                tf.recover_module_dir(directory)
            except OSError as cleanup:
                logger.warning("Could not clean up %s: %s", directory, cleanup)
            raise
        tf.activate_staged_module(directory)
        runner.init(upgrade=tf.needs_upgrade(directory, module_sha256))
        tf.record_module_sha256(directory, module_sha256)
        module = tm.ModuleSource.read(tm.module_dir_from_root(directory))

        plan = tm.build_plan(
            old_state,
            module,
            admin_email=admin_email,
            parameters=parameters,
            user_lookup=self._user_lookup,
        )
        write_config(plan.parameters)

        mdir = self._migration_dir(directory)
        mdir.mkdir(parents=True, exist_ok=True)
        adopt_path.write_text(tm.render_adopt_tf(plan))
        plan_path = mdir / tm.PLAN_FILE
        tf.write_private(plan_path, json.dumps(plan.to_json(), indent=2) + "\n")
        detach_path = mdir / tm.DETACH_FILE
        detach_path.write_text("".join(a + "\n" for a in plan.detach_addresses))

        return TerraformMigrationPlanResult(
            terraform_dir=str(directory),
            resources=[
                TerraformMigrationResource(**r) for r in plan.to_json()["resources"]
            ],
            parameters=plan.parameters,
            detach_addresses=plan.detach_addresses,
            detach_commands=tm.detach_commands(
                plan.detach_addresses, Path(terraform_bin).name, mdir
            ),
            warnings=plan.warnings,
            files={
                "adopt": str(adopt_path),
                "plan": str(plan_path),
                "detach": str(detach_path),
                "main": str(directory / "main.tf"),
                "tfvars": str(directory / "terraform.tfvars"),
            },
        )

    # -- retention ------------------------------------------------------------

    def check_retention(
        self,
        terraform_dir: Optional[str] = None,
        accept_expiry: Iterable[str] = (),
    ) -> TerraformMigrationStepResult:
        """Compare each kept bucket's objects with the module's expiry rules.

        The module puts a lifecycle rule on the buckets it manages (for example
        ``DataRetentionInDays`` on the input and output buckets), expiring both
        current objects and noncurrent versions. Adopting a bucket applies that
        rule to what is already there, so a bucket holding an object, or a
        noncurrent version, older than the rule is a finding unless its kind is in
        ``accept_expiry``. So is a rule whose period cannot be evaluated, a
        lifecycle configuration whose bucket cannot be resolved, and a module
        directory that cannot be read. A rule whose filter names one literal key
        prefix is compared with the objects under that prefix only (each bucket
        row's ``prefixRules``); any other filter counts for the whole bucket. The
        result's notes say what was not checked. Reads only (``ListObjectsV2``,
        ``GetBucketVersioning`` and, for a versioned bucket, ``ListObjectVersions``
        over every version).
        """
        from idp_sdk._core import terraform_migrate as tm

        directory = self._directory(terraform_dir)
        plan = self._load(directory)
        module = tm.ModuleSource.read(tm.module_dir_from_root(directory))
        rows, findings, notes = tm.check_retention(
            plan,
            module,
            self._tfvars(directory),
            self._boto("s3"),
            accept_expiry=accept_expiry,
        )
        return TerraformMigrationStepResult(
            phase="check-retention",
            applied=False,
            ok=not findings,
            findings=findings,
            notes=notes,
            details={"buckets": rows},
        )

    # -- freeze ---------------------------------------------------------------

    def freeze(
        self,
        terraform_dir: Optional[str] = None,
        *,
        apply: bool = False,
        wait: bool = False,
        timeout_seconds: int = 1800,
        poll_seconds: int = 30,
        ignore_documents: Iterable[str] = (),
    ) -> TerraformMigrationStepResult:
        """Stop the old deployment taking new uploads, and wait for in-flight work.

        Once the new deployment adopts the input bucket, the old deployment's
        EventBridge rule on that bucket would start a second workflow for every
        upload. With ``apply`` the rule is disabled (``DisableRule``; the old
        deployment's state still says enabled, which does not matter because it
        is never applied again). Then the whole tracking table is scanned for
        documents that have not finished, and documents awaiting human review
        (``HITL_IN_PROGRESS``) are reported separately; with ``wait`` the scan
        repeats until there are none or ``timeout_seconds`` passes.
        ``ignore_documents`` names documents (object keys) you have decided to
        abandon; they are listed but do not block.
        """
        from idp_sdk._core import terraform_migrate as tm

        directory = self._directory(terraform_dir)
        plan = self._load(directory)
        region = self._region()
        events = self._boto("events")
        ddb = self._boto("dynamodb")
        findings: List[str] = []
        changes: List[str] = []
        back_out: List[str] = []
        if not plan.upload_rules:
            findings.append(tm.NO_UPLOAD_RULE)
        for rule in tm.upload_rule_states(plan, events):
            if rule["state"] != "DISABLED":
                changes.append(
                    f"disable EventBridge rule {rule['name']} (bus {rule['eventBusName']})"
                )
                if apply:
                    events.disable_rule(
                        Name=rule["name"], EventBusName=rule["eventBusName"]
                    )
            back_out.append(
                f"aws events enable-rule --name {rule['name']} --event-bus-name "
                f"{rule['eventBusName']} --region {region}"
            )
        notes: List[str] = []
        if not apply and changes:
            findings.append("the old upload rule is still enabled (dry run)")
        deadline = time.monotonic() + timeout_seconds
        scan = tm.DocumentScan()
        if plan.tracking_table:
            while True:
                scan = tm.scan_documents(plan.tracking_table, ddb, ignore_documents)
                busy = scan.in_flight or scan.in_review
                if not busy or not wait or time.monotonic() >= deadline:
                    break
                notes.append(
                    f"{len(scan.in_flight)} document(s) in flight, "
                    f"{len(scan.in_review)} awaiting review; waiting"
                )
                self._sleep(poll_seconds)
        else:
            findings.append(
                "the migration plan records no tracking table, so nothing can say "
                "whether documents are in flight"
            )
        findings += scan.findings()
        if scan.ignored:
            notes.append(
                f"ignored with --ignore-document: {len(scan.ignored)} document(s) "
                "that have not finished"
            )
        return TerraformMigrationStepResult(
            phase="freeze",
            applied=apply and bool(changes),
            ok=not findings,
            changes=changes,
            findings=findings,
            notes=notes,
            back_out=back_out,
            details={
                "inFlight": scan.in_flight[:50],
                "inFlightCount": len(scan.in_flight),
                "inReview": scan.in_review[:50],
                "inReviewCount": len(scan.in_review),
                "ignored": scan.ignored,
                "documentsScanned": scan.scanned,
            },
        )

    # -- configuration fix -------------------------------------------------------

    def fix_config(
        self,
        terraform_dir: Optional[str] = None,
        *,
        apply: bool = False,
        restore: Optional[str] = None,
        restore_after_apply: bool = False,
    ) -> TerraformMigrationStepResult:
        """Remove the revision counters from the old configuration rows.

        The old deployment writes ``LatestRevision`` and ``PublishedRevision`` on
        its ``Config#<profile>`` rows but never writes the revision bodies they
        count. The module's first deploy reads those counters as a revision
        history that exists, and writes the default configuration over yours.
        With ``apply`` every ``Config#`` row is backed up to a file first, then the
        two attributes are removed. Refuses a table that already holds a revision
        index (that history is real). ``restore`` (a backup file) writes the
        backed-up rows back, with ``apply``. It is refused once the new deployment
        has recorded a revision history for a backed-up profile (a
        ``ConfigRevIndex#<profile>`` row, written by the first apply) unless
        ``restore_after_apply``: see the refusal for why.
        """
        from idp_sdk._core import terraform_deploy as tf
        from idp_sdk._core import terraform_migrate as tm

        directory = self._directory(terraform_dir)
        plan = self._load(directory)
        table = plan.configuration_table
        if not table:
            raise IDPConfigurationError(
                "the migration plan adopts no configuration table"
            )
        ddb = self._boto("dynamodb")
        region = self._region()
        if restore:
            backup_data = json.loads(Path(restore).read_text())
            if backup_data.get("TableName") != table:
                raise IDPConfigurationError(
                    f"{restore} is a backup of {backup_data.get('TableName')!r}, not of "
                    f"this deployment's configuration table {table!r}; refusing to "
                    "write it there"
                )
            items = backup_data["Items"]
            changes = [f"put back {i['Configuration']['S']}" for i in items]
            indexed = [
                profile
                for profile in tm.backed_up_profiles(backup_data)
                if "Item"
                in ddb.get_item(
                    TableName=table,
                    Key={"Configuration": {"S": tm.REVISION_INDEX_PREFIX + profile}},
                    ProjectionExpression="Configuration",
                )
            ]
            if indexed and not restore_after_apply:
                return TerraformMigrationStepResult(
                    phase="fix-config",
                    applied=False,
                    ok=False,
                    changes=changes,
                    findings=[
                        "the new deployment has already recorded a revision history "
                        f"for {', '.join(indexed)} ("
                        + ", ".join(tm.REVISION_INDEX_PREFIX + p for p in indexed)
                        + "), so the first apply has run. Writing the backup back now "
                        "would replace each profile's head with the old row, undoing "
                        "whatever has been saved since, and put the old deployment's "
                        "LatestRevision and PublishedRevision counters back on rows "
                        "whose revision history the new deployment now keeps, where "
                        "they no longer describe it. To get a profile's pre-migration content "
                        "back after the first apply, run restore-config instead. "
                        "Pass --restore-after-apply only if you mean to discard the "
                        "new deployment's configuration history for these profiles"
                    ],
                )
            if apply:
                from idp_common.config.configuration_manager import (
                    _PRESERVED_HEAD_FIELDS,
                )

                # The backup is the old row whole, revision counters included:
                # restoring them is the point. Every other field another writer
                # owns (the BDA link, which the new deployment may have set
                # since) is taken from the head as it is now, as
                # ConfigurationManager._restore_head does.
                current_owned = [
                    f for f in _PRESERVED_HEAD_FIELDS if f not in tm.REVISION_COUNTERS
                ]
                for item in items:
                    restored = tm.item_from_json(item)
                    current = (
                        ddb.get_item(
                            TableName=table,
                            Key={"Configuration": restored["Configuration"]},
                            ProjectionExpression=", ".join(_PRESERVED_HEAD_FIELDS),
                        ).get("Item")
                        or {}
                    )
                    for field in current_owned:
                        if field in current:
                            restored[field] = current[field]
                        else:
                            restored.pop(field, None)
                    ddb.put_item(TableName=table, Item=restored)
            return TerraformMigrationStepResult(
                phase="fix-config", applied=apply, ok=True, changes=changes
            )
        items = tm.scan_all(ddb, table)
        targets, refusals = tm.config_fix_targets(items)
        changes = [
            f"remove {', '.join(tm.REVISION_COUNTERS)} from {key} in {table}"
            for key in targets
        ]
        backup: Optional[str] = None
        if apply and targets and not refusals:
            mdir = self._migration_dir(directory)
            mdir.mkdir(parents=True, exist_ok=True)
            path = mdir / f"configuration-table-backup-{tm.timestamp()}.json"
            rows = [
                i for i in items if i["Configuration"]["S"].startswith(tm.CONFIG_PREFIX)
            ]
            tf.write_private(
                path,
                json.dumps(
                    {"TableName": table, "Items": tm.item_to_json(rows)}, indent=1
                ),
            )
            backup = str(path)
            for key in targets:
                ddb.update_item(
                    TableName=table,
                    Key={"Configuration": {"S": key}},
                    UpdateExpression="REMOVE LatestRevision, PublishedRevision",
                    ConditionExpression="attribute_exists(Configuration)",
                )
        return TerraformMigrationStepResult(
            phase="fix-config",
            applied=apply and bool(targets) and not refusals,
            ok=not refusals,
            changes=changes,
            findings=refusals,
            backup_path=backup,
            back_out=(
                [
                    "idp-cli terraform migrate-from-genai-idp-terraform fix-config "
                    f"--stack-name {self._client._require_stack(None)} --region {region} "
                    f"--restore {backup} --apply"
                ]
                if backup
                else []
            ),
        )

    # -- user pool ----------------------------------------------------------------

    def adopt_user_pool(
        self,
        terraform_dir: Optional[str] = None,
        terraform_bin: str = "terraform",
        *,
        apply: bool = False,
    ) -> TerraformMigrationStepResult:
        """Import the user pool into the new state, then normalise its schema there.

        The pool is imported with ``terraform import`` (a state-only operation)
        rather than an ``import {}`` block, so that its ``schema`` can be
        rewritten before anything is applied: an imported pool's state records
        every detail Cognito reports for each schema attribute, which the provider
        reads as removing a schema item, and Cognito refuses that. The new
        deployment's state is backed up before it is rewritten.
        """
        from idp_sdk._core import terraform_deploy as tf
        from idp_sdk._core import terraform_migrate as tm

        directory = self._directory(terraform_dir)
        plan = self._load(directory)
        pool = next((r for r in plan.resources if r.kind == "user_pool"), None)
        if pool is None or not pool.new_address or not pool.import_id:
            raise IDPConfigurationError("the migration plan adopts no user pool")
        runner = tf.TerraformRunner(terraform_bin, directory)
        changes: List[str] = []
        notes: List[str] = []
        in_state = pool.new_address in runner.state_list()
        if not in_state:
            changes.append(f"terraform import {pool.new_address} {pool.import_id}")
            if not apply:
                notes.append(
                    "the schema rewrite is computed after the import; run again with "
                    "--apply"
                )
                return TerraformMigrationStepResult(
                    phase="adopt-user-pool",
                    applied=False,
                    ok=True,
                    changes=changes,
                    notes=notes,
                )
            runner.run("import", "-input=false", pool.new_address, pool.import_id)
        plan_path = directory / MIGRATION_PLAN_FILE
        try:
            runner.plan(MIGRATION_PLAN_FILE)
            desired = tm.desired_pool_schema(
                runner.show_plan(MIGRATION_PLAN_FILE), pool.new_address
            )
        finally:
            plan_path.unlink(missing_ok=True)
        state = json.loads(runner.capture("state", "pull"))
        current = tm.state_schema(state, pool.new_address) or []
        schema, schema_changes, conflicts = tm.normalise_pool_schema(current, desired)
        changes += schema_changes
        backup: Optional[str] = None
        rewrite = any(c.startswith(("rewrite", "drop")) for c in schema_changes)
        if apply and rewrite and not conflicts:
            mdir = self._migration_dir(directory)
            mdir.mkdir(parents=True, exist_ok=True)
            path = mdir / f"new-state-backup-{tm.timestamp()}.tfstate"
            tf.write_private(path, json.dumps(state, indent=1))
            backup = str(path)
            pushed = mdir / "new-state-normalised.tfstate"
            tf.write_private(
                pushed,
                json.dumps(
                    tm.rewrite_state_schema(state, pool.new_address, schema), indent=1
                ),
            )
            try:
                runner.run("state", "push", str(pushed))
            finally:
                pushed.unlink(missing_ok=True)
        return TerraformMigrationStepResult(
            phase="adopt-user-pool",
            applied=apply,
            ok=not conflicts,
            changes=changes,
            findings=conflicts,
            notes=notes,
            backup_path=backup,
            back_out=(
                [f"{Path(terraform_bin).name} state push -force {backup}"]
                if backup
                else []
            )
            + [f"{Path(terraform_bin).name} state rm {pool.new_address}"],
            details={"schema": schema},
        )

    # -- apply ----------------------------------------------------------------------

    def apply(
        self,
        terraform_dir: Optional[str] = None,
        terraform_bin: str = "terraform",
        *,
        apply: bool = False,
        accept_expiry: Iterable[str] = (),
        accept_changes: Iterable[str] = (),
        ignore_documents: Iterable[str] = (),
    ) -> TerraformMigrationStepResult:
        """Plan the adoption, check it, and (with ``apply``) apply exactly that plan.

        First re-checks the earlier phases: retention, an old upload rule found
        and disabled, nothing in flight or awaiting review (but the documents in
        ``ignore_documents``), the configuration counters removed, and the user
        pool in state. Then saves a plan and refuses it unless every resource in
        ``adopt.tf`` is imported in place, nothing at all is replaced, destroyed
        or forgotten, and no adopted resource (or setting resource on a kept
        bucket) makes one of the refused transitions in
        ``terraform_migrate.REFUSED_CHANGES``, unless named in ``accept_changes``
        as ``<address>:<rule>``. Every other in-place change to those resources
        is listed in ``details["review"]``.
        """
        from idp_sdk._core import terraform_deploy as tf
        from idp_sdk._core import terraform_migrate as tm

        directory = self._directory(terraform_dir)
        plan = self._load(directory)
        findings: List[str] = []

        retention = self.check_retention(terraform_dir, accept_expiry)
        findings += retention.findings
        events = self._boto("events")
        if not plan.upload_rules:
            findings.append(tm.NO_UPLOAD_RULE)
        for rule in tm.upload_rule_states(plan, events):
            if rule["state"] != "DISABLED":
                findings.append(
                    f"the old upload rule {rule['name']} is enabled; run `freeze`"
                )
        ddb = self._boto("dynamodb")
        if plan.tracking_table:
            findings += tm.scan_documents(
                plan.tracking_table, ddb, ignore_documents
            ).findings()
        else:
            findings.append(
                "the migration plan records no tracking table, so nothing can say "
                "whether documents are in flight"
            )
        if plan.configuration_table:
            targets, _ = tm.config_fix_targets(
                tm.scan_all(ddb, plan.configuration_table)
            )
            if targets:
                findings.append(
                    "the configuration table still carries revision counters; run `fix-config`"
                )

        runner = tf.TerraformRunner(terraform_bin, directory)
        plan_path = directory / MIGRATION_PLAN_FILE
        counts: Dict[str, int] = {}
        review: List[str] = []
        applied = False
        try:
            runner.plan(MIGRATION_PLAN_FILE)
            plan_json = runner.show_plan(MIGRATION_PLAN_FILE)
            counts, plan_findings, review = tm.check_adoption_plan(
                plan_json, plan, accept_changes
            )
            findings += plan_findings
            switches = tm.ttl_switches(plan_json)
            if switches:
                findings += tm.ttl_switch_findings(
                    switches,
                    lambda table: ddb.describe_time_to_live(TableName=table).get(
                        "TimeToLiveDescription", {}
                    ),
                    self._region(),
                )
            if apply and not findings:
                runner.apply_plan(MIGRATION_PLAN_FILE)
                applied = True
        finally:
            plan_path.unlink(missing_ok=True)
        summary = (
            f"Plan: {counts.get('import', 0)} to import, {counts.get('add', 0)} to add, "
            f"{counts.get('change', 0)} to change, {counts.get('destroy', 0)} to destroy."
        )
        notes = [] if applied else ["nothing was applied"]
        if review:
            notes.append(
                f"{len(review)} in-place change(s) to adopted resources and kept "
                "buckets' settings are allowed; read them (details.review, or below) "
                "before applying"
            )
        return TerraformMigrationStepResult(
            phase="apply",
            applied=applied,
            ok=not findings,
            changes=[summary],
            findings=findings,
            notes=notes,
            details={"counts": counts, "review": review},
        )

    # -- configuration restore ------------------------------------------------------------

    def restore_config(
        self, terraform_dir: Optional[str] = None, *, apply: bool = False
    ) -> TerraformMigrationStepResult:
        """Put back each kept profile the new deployment's first deploy replaced.

        That deploy saves the module's preset over every profile it ships (the
        ``default`` profile, at least) as a new revision, after recording what the
        profile held as the revision before it. This finds each profile in the
        ``fix-config`` backup whose published revision is such a deploy revision,
        and with ``apply`` restores the earlier one as a new revision (history is
        never rewritten, so the preset stays inspectable).

        ``fix-config`` writes no backup when the old table carries no revision
        counters (nothing to change), and the first apply refuses a table that
        still carries them, so a missing backup means there was nothing to back
        up. Then every profile in the configuration table is checked against its
        revision history instead: a profile with a revision recording what it held
        before the migration existed then, by construction.
        """
        from idp_sdk._core import terraform_migrate as tm

        directory = self._directory(terraform_dir)
        self._load(directory)
        backups = sorted(
            self._migration_dir(directory).glob("configuration-table-backup-*.json")
        )
        name = self._client._require_stack(None)
        self._client.config._configure_config_env(name)
        from idp_common.config.configuration_manager import ConfigurationManager

        manager = ConfigurationManager(region=self._region())
        if not manager.revisions.enabled:
            return TerraformMigrationStepResult(
                phase="restore-config",
                applied=False,
                ok=False,
                findings=["the new deployment's revision history is not readable"],
            )
        changes: List[str] = []
        notes: List[str] = []
        findings: List[str] = []
        restore: List[Tuple[str, int]] = []
        if backups:
            profiles = tm.backed_up_profiles(json.loads(backups[-1].read_text()))
        else:
            profiles = sorted(
                v["versionName"]
                for v in manager.list_config_versions(raise_errors=True)
            )
            notes.append(
                "no fix-config backup in the migration directory (fix-config had "
                "nothing to change, or it ran with another --terraform-dir), so "
                "every profile in the configuration table was checked against its "
                "revision history"
            )
        for profile in profiles:
            revisions = manager.list_revisions(profile)
            decision = tm.restore_decision(revisions)
            if decision.outcome == tm.NO_PRE_HISTORY and not backups:
                lowest = min(int(r["revision"]) for r in revisions)
                if lowest > 1:
                    # A profile the new deployment created starts at revision 1.
                    # A higher first number means a number was spent before it: an
                    # old revision counter left on the row, or a pre-migration
                    # backfill that failed after taking its number (or retention
                    # pruned the early ones). Old content may have been replaced.
                    # A backfill that failed before taking a number leaves the
                    # deploy's save at revision 1, which this cannot tell from a
                    # profile the new deployment created.
                    findings.append(
                        f"{profile}: its earliest revision is {lowest}, not 1, and "
                        "none records what it held before the migration, so its "
                        "old content may have been replaced and there is no "
                        "revision to restore and no fix-config backup in the "
                        "migration directory. Find the backup (if fix-config ran "
                        "elsewhere) or the old deployment's table backup, and "
                        f"compare it with Config#{profile}"
                    )
                else:
                    notes.append(
                        f"{profile}: no revision records what it held before the "
                        "migration, and its history starts at revision 1, as for "
                        "a profile the new deployment created; nothing to restore"
                    )
                continue
            if decision.outcome == tm.NO_PRE_HISTORY:
                findings.append(
                    f"{profile}: the new deployment recorded revisions for this "
                    "profile but none of what it held before the migration (the "
                    "first deploy's backfill of the pre-history revision failed), so "
                    "whether its content was replaced cannot be told from the "
                    f"history and there is no revision to restore. The old content "
                    f"is in the fix-config backup {backups[-1]}; compare the "
                    f"profile's Config#{profile} row there with the current one and "
                    "put it back by hand if it was replaced"
                )
                continue
            if decision.outcome == tm.EDITED:
                who = ", ".join(f"revision {n} by {by}" for n, by in decision.edited_by)
                notes.append(
                    f"{profile}: left alone, because it was changed after the first "
                    f"deploy ({who}); its content before the migration is revision "
                    f"{decision.revision}, which you can restore yourself if that "
                    "change did not mean to replace it"
                )
                continue
            if decision.outcome != tm.RESTORE or decision.revision is None:
                notes.append(f"{profile}: content kept; nothing to restore")
                continue
            restore.append((profile, decision.revision))
            changes.append(
                f"restore revision {decision.revision} of {profile} (its content "
                "before the migration), replacing the module preset the first "
                "deploy published"
            )
        # A finding is about one profile and cannot be cleared by a re-run (the
        # backfill does not happen twice), so it does not hold back the others.
        if apply:
            for profile, revision in restore:
                manager.restore_revision(
                    profile, revision, created_by="genai-idp-terraform-migration"
                )
        return TerraformMigrationStepResult(
            phase="restore-config",
            applied=apply and bool(restore),
            ok=not findings,
            changes=changes,
            findings=findings,
            notes=notes,
        )

    # -- detach -------------------------------------------------------------------------

    def detach(
        self,
        old_terraform_dir: str,
        terraform_dir: Optional[str] = None,
        terraform_bin: str = "terraform",
        *,
        apply: bool = False,
    ) -> TerraformMigrationStepResult:
        """Remove the adopted and kept resources from the old deployment's state.

        After this, ``terraform destroy`` in the old deployment's directory leaves
        them alone. Refuses until the new deployment's state holds every adopted
        resource; refuses an old directory whose state is not the one the plan
        was built from (another lineage) or holds none of the addresses to
        detach. With ``apply`` the old state is saved to a backup file first
        (``terraform state pull``), then ``terraform state rm`` runs in
        ``old_terraform_dir``.
        """
        from idp_sdk._core import terraform_deploy as tf
        from idp_sdk._core import terraform_migrate as tm

        directory = self._directory(terraform_dir)
        plan = self._load(directory)
        new_state = set(tf.TerraformRunner(terraform_bin, directory).state_list())
        missing_new = sorted(
            r.new_address for r in plan.imports if r.new_address not in new_state
        )
        findings = [
            f"{a} is not in the new deployment's state yet; apply the adoption first"
            for a in missing_new
        ]
        old = tf.TerraformRunner(terraform_bin, Path(old_terraform_dir).resolve())
        pulled = old.capture("state", "pull")
        try:
            lineage = json.loads(pulled).get("lineage") if pulled.strip() else None
        except ValueError:
            lineage = None
        if not plan.old_lineage or lineage != plan.old_lineage:
            findings.append(
                f"the state in {old.directory} has lineage {lineage!r}, and the "
                f"migration plan was built from lineage {plan.old_lineage!r}; this is "
                "not the old deployment's state"
            )
        old_list = set(old.state_list())
        present = [a for a in plan.detach_addresses if a in old_list]
        absent = [a for a in plan.detach_addresses if a not in old_list]
        if plan.detach_addresses and not present:
            findings.append(
                f"none of the {len(plan.detach_addresses)} addresses to detach is in "
                f"the state in {old.directory}: either they were detached already "
                "(check `terraform state list` there) or this is not the old "
                "deployment's directory"
            )
        backup: Optional[str] = None
        if apply and present and not findings:
            mdir = self._migration_dir(directory)
            mdir.mkdir(parents=True, exist_ok=True)
            path = mdir / f"old-state-backup-before-detach-{tm.timestamp()}.tfstate"
            tf.write_private(path, pulled)
            backup = str(path)
            old.state_rm(present)
        binary = Path(terraform_bin).name
        return TerraformMigrationStepResult(
            phase="detach",
            applied=apply and bool(present) and not findings,
            ok=not findings,
            changes=[f"{binary} state rm {a}" for a in present],
            findings=findings,
            notes=[f"already absent from the old state: {a}" for a in absent],
            backup_path=backup,
            back_out=[f"{binary} state push -force {backup}  # in {old.directory}"]
            if backup
            else [],
        )

    # -- the old deployment's destroy plan -------------------------------------------------

    def check_destroy(
        self, destroy_plan_path: str, terraform_dir: Optional[str] = None
    ) -> TerraformMigrationStepResult:
        """Check the old deployment's destroy plan deletes nothing that was kept.

        ``destroy_plan_path`` is ``terraform show -json`` of a plan saved with
        ``terraform plan -destroy -out=<file>`` in the old deployment's directory.
        Refuses anything else: a state file, an empty or errored plan, a plan that
        does more than delete, or a plan of another deployment. Reads only.

        The old-state copies ``detach --apply`` wrote to the migration directory
        are read too, so the role the API Gateway account settings name is
        recognised even when the settings are no longer in the destroy plan.
        """
        from idp_sdk._core import terraform_migrate as tm

        directory = self._directory(terraform_dir)
        plan = self._load(directory)
        try:
            destroy = json.loads(Path(destroy_plan_path).read_text())
        except (OSError, ValueError) as e:
            raise IDPConfigurationError(f"cannot read {destroy_plan_path}: {e}") from e
        old_states = []
        # `detach --apply` adds a timestamp; the commands `plan` prints do not.
        for backup in sorted(
            self._migration_dir(directory).glob(
                "old-state-backup-before-detach*.tfstate"
            )
        ):
            try:
                state = json.loads(backup.read_text())
            except (OSError, ValueError) as e:
                raise IDPConfigurationError(f"cannot read {backup}: {e}") from e
            if not isinstance(state, dict) or not isinstance(
                state.get("resources"), list
            ):
                raise IDPConfigurationError(
                    f"{backup} is not a Terraform state (no `resources` list); "
                    "move it out of the migration directory or replace it with "
                    "the old deployment's state as `terraform state pull` prints it"
                )
            old_states.append(state)
        findings, details = tm.check_destroy_plan(destroy, plan, old_states)
        notes = []
        if details.get("recordedNotInDestroyPlan"):
            notes.append(
                f"{len(details['recordedNotInDestroyPlan'])} resource(s) the migration "
                "plan expects to be destroyed are not in this destroy plan (a "
                "targeted plan, or already gone); they would be left behind"
            )
        return TerraformMigrationStepResult(
            phase="check-destroy",
            applied=False,
            ok=not findings,
            findings=findings,
            notes=notes,
            details=details,
        )
