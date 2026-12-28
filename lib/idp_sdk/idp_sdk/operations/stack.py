# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Stack operations for IDP SDK."""

import logging
from typing import Any, Dict, List, Optional

from idp_sdk.exceptions import IDPConfigurationError, IDPStackError
from idp_sdk.models import (
    BucketInfo,
    CancelUpdateResult,
    FailureAnalysis,
    FailureCause,
    OrphanedResourceCleanupResult,
    StackDeletionResult,
    StackDeploymentResult,
    StackMonitorResult,
    StackOperationInProgress,
    StackResources,
    StackStableStateResult,
)

logger = logging.getLogger(__name__)


class StackOperation:
    """Stack deployment and management operations."""

    def __init__(self, client):
        self._client = client

    def validate_ecr_repository(self, uri: str) -> str:
        """Check ``uri`` as a stack's ``ExternalImageRepositoryUri`` and return it.

        It must be an ECR repository URI with no tag or digest, in this client's
        Region, on the standard ECR host (every function's ``ImageUri`` is built from
        it). An empty string is returned as is. Raises ``ValueError`` naming the
        problem; :meth:`deploy` applies the same check to ``ecr_repository``.
        """
        from idp_sdk._core.stack import external_image_repository_parameter

        return external_image_repository_parameter(uri, self._client._region)

    def deploy(
        self,
        stack_name: Optional[str] = None,
        admin_email: Optional[str] = None,
        template_url: Optional[str] = None,
        template_path: Optional[str] = None,
        from_code: Optional[str] = None,
        custom_config: Optional[str] = None,
        max_concurrent: Optional[int] = None,
        log_level: Optional[str] = None,
        enable_hitl: Optional[bool] = None,
        parameters: Optional[Dict[str, str]] = None,
        wait: bool = True,
        no_rollback: bool = False,
        role_arn: Optional[str] = None,
        tags: Optional[Dict[str, str]] = None,
        ecr_repository: Optional[str] = None,
        **kwargs,
    ) -> StackDeploymentResult:
        """
        Deploy or update an IDP CloudFormation stack.

        Args:
            stack_name: CloudFormation stack name (uses default if not provided)
            admin_email: Admin user email - required for new stacks
            template_url: URL to CloudFormation template in S3
            template_path: Local path to CloudFormation template file
            from_code: Path to project root for building from source
            custom_config: Path to local config file or S3 URI
            max_concurrent: Maximum concurrent workflows
            log_level: Logging level (DEBUG, INFO, WARN, ERROR)
            enable_hitl: Accepted only as false/None. HITL stopped being a
                CloudFormation parameter in v0.4.11 and is a configuration
                setting; a truthy value raises rather than being sent to
                CloudFormation, which rejected it as an undeclared parameter.
            parameters: Additional parameters as dict
            wait: Wait for operation to complete (default: True)
            no_rollback: Disable rollback on failure
            role_arn: CloudFormation service role ARN
            tags: Stack-level tags (dict) propagated to all taggable resources
                and nested stacks. On update, omitting tags preserves existing
                tags; providing them replaces the stack's tag set.
            ecr_repository: An existing ECR repository in the stack's Region that
                holds the release's images (fill it with ``publish.build(
                ecr_repository=...)``). Sets ``ExternalImageRepositoryUri``, so the
                stack creates no repository of its own and checks the images are
                there. An empty string switches back to a stack-owned repository.
            **kwargs: Additional parameters

        Returns:
            StackDeploymentResult with status and outputs

        Raises:
            IDPConfigurationError: If required parameters missing
            IDPStackError: If deployment fails
        """
        from idp_sdk._core.stack import StackDeployer, build_parameters

        name = self._client._require_stack(stack_name)
        # template_path passed directly takes precedence over from_code build output
        explicit_template_path = template_path

        if enable_hitl:
            # Refuse here, with the remedy, rather than letting CloudFormation
            # reject "Parameters: [EnableHITL] do not exist in the template" after
            # the caller has already waited for a template build and upload.
            raise ValueError(
                "enable_hitl is no longer a CloudFormation parameter. HITL became "
                "a configuration setting in v0.4.11: enable it in the Web UI under "
                "Configuration → Processing Settings → Review Routing, or in the "
                "config YAML passed as custom_config. Passing it here deployed nothing — "
                "CloudFormation rejects a parameter the template does not declare."
            )

        additional_params = parameters or {}
        cfn_parameters = build_parameters(
            admin_email=admin_email,
            max_concurrent=max_concurrent,
            log_level=log_level,
            custom_config=custom_config,
            additional_params=additional_params,
            region=self._client._region,
            stack_name=name,
            ecr_repository=ecr_repository,
        )

        deployer = StackDeployer(region=self._client._region)

        try:
            built_template_path = None
            if explicit_template_path:
                # Caller provided a pre-built template path directly
                built_template_path = explicit_template_path
            elif from_code:
                import os
                import subprocess
                import sys

                import boto3

                publish_script = os.path.join(from_code, "publish.py")
                if not os.path.isfile(publish_script):
                    raise IDPConfigurationError(f"publish.py not found in {from_code}")

                # Publish into the Region the stack is deployed in: artifacts in
                # another Region's bucket cannot be read by this one's Lambdas.
                from idp_sdk._core.region import resolve_region

                publish_region = resolve_region(self._client._region)
                if not publish_region:
                    raise IDPConfigurationError(
                        "Region could not be determined. Pass a region, or set "
                        "AWS_DEFAULT_REGION, AWS_REGION or a region in your AWS "
                        "profile."
                    )
                sts = boto3.client("sts", region_name=publish_region)
                account_id = sts.get_caller_identity()["Account"]
                cfn_bucket_basename = f"idp-accelerator-artifacts-{account_id}"
                cfn_prefix = "idp-sdk"

                cmd = [
                    sys.executable,
                    publish_script,
                    cfn_bucket_basename,
                    cfn_prefix,
                    publish_region,
                    # A direct publish.py run also publishes the Terraform
                    # module, which a CloudFormation deployment never reads.
                    "--no-terraform",
                ]
                result = subprocess.run(
                    cmd, cwd=from_code, capture_output=True, text=True
                )

                if result.returncode != 0:
                    raise IDPStackError(f"Build failed: {result.stderr}")

                built_template_path = os.path.join(
                    from_code, ".aws-sam", "idp-main.yaml"
                )

            if built_template_path:
                result = deployer.deploy_stack(
                    stack_name=name,
                    template_path=built_template_path,
                    parameters=cfn_parameters,
                    wait=wait,
                    no_rollback=no_rollback,
                    role_arn=role_arn,
                    tags=tags,
                )
            else:
                result = deployer.deploy_stack(
                    stack_name=name,
                    template_url=template_url,
                    parameters=cfn_parameters,
                    wait=wait,
                    no_rollback=no_rollback,
                    role_arn=role_arn,
                    tags=tags,
                )

            return StackDeploymentResult(
                success=result.get("success", False),
                operation=result.get("operation", "UNKNOWN"),
                status=result.get("status", "UNKNOWN"),
                stack_name=name,
                stack_id=result.get("stack_id"),
                outputs=result.get("outputs", {}),
                error=result.get("error"),
                deploy_start_time=result.get("deploy_start_time"),
            )

        except Exception as e:
            raise IDPStackError(f"Deployment failed: {e}") from e

    def delete(
        self,
        stack_name: Optional[str] = None,
        empty_buckets: bool = False,
        force_delete_all: bool = False,
        wait: bool = True,
        **kwargs,
    ) -> StackDeletionResult:
        """
        Delete an IDP CloudFormation stack.

        Args:
            stack_name: CloudFormation stack name (uses default if not provided)
            empty_buckets: Empty S3 buckets before deletion
            force_delete_all: Force delete ALL remaining resources after CloudFormation
                deletion completes. When True, wait is automatically set to True so
                that retained resources can be identified after deletion.
            wait: Wait for deletion to complete
            **kwargs: Additional parameters

        Returns:
            StackDeletionResult with status
        """
        from idp_sdk._core.stack import StackDeployer

        name = self._client._require_stack(stack_name)
        deployer = StackDeployer(region=self._client._region)

        # force_delete_all requires waiting for CloudFormation deletion to finish
        # before we can identify and clean up retained resources.
        effective_wait = wait or force_delete_all

        try:
            result = deployer.delete_stack(
                stack_name=name,
                empty_buckets=empty_buckets,
                wait=effective_wait,
                defer_eni_release=True,
            )

            cleanup_result = None
            retained_kms_keys = None
            try:
                if (
                    effective_wait
                    and not force_delete_all
                    and result.get("success")
                    and result.get("stack_id")
                ):
                    # What the retained key still encrypts, so the guidance on
                    # scheduling its deletion can name it.
                    retained_kms_keys = deployer.retained_kms_keys(result["stack_id"])
                if force_delete_all:
                    stack_identifier = result.get("stack_id", name)
                    cleanup_result = deployer.cleanup_retained_resources(
                        stack_identifier
                    )
                    # What this second cleanup run had to say (a retained role
                    # it settled, #3135); the first run's are in the result.
                    result.setdefault("warnings", []).extend(
                        deployer.take_delete_notes()
                    )
            finally:
                # Last, because it can wait up to 25 minutes for Lambda to release
                # the functions' network interfaces (#3071), and the cleanup above
                # is quick; and whatever that cleanup does, since the stack is gone.
                deployer.release_lambda_enis(name, result)

            # When deletion was only initiated (no wait), success is not set in the
            # underlying result dict.  Treat INITIATED as a successful initiation so
            # callers can distinguish "failed to start" from "started but not waited".
            status = result.get("status", "UNKNOWN")
            success = result.get("success", status == "INITIATED")

            return StackDeletionResult(
                success=success,
                status=status,
                stack_name=name,
                stack_id=result.get("stack_id"),
                error=result.get("error"),
                cleanup_result=cleanup_result,
                retained_kms_keys=retained_kms_keys,
                # Each once, in the order the cleanups reported them.
                warnings=list(dict.fromkeys(result.get("warnings") or [])),
            )

        except Exception as e:
            raise IDPStackError(f"Deletion failed: {e}") from e

    def deploy_terraform(
        self,
        stack_name: Optional[str] = None,
        admin_email: Optional[str] = None,
        parameters: Optional[Dict[str, str]] = None,
        *,
        module_url: Optional[str] = None,
        pointer_url: Optional[str] = None,
        terraform_dir: Optional[str] = None,
        terraform_bin: str = "terraform",
        assume_role_arn: Optional[str] = None,
        allow_replace_stateful: bool = False,
        allow_replace_retained: bool = False,
        tags: Optional[Dict[str, str]] = None,
        terraform_state: Optional[str] = None,
        cfn_stack_label: Optional[bool] = None,
        module_version: Optional[str] = None,
        allow_stale_extensions: bool = False,
        plan_only: bool = False,
    ) -> StackDeploymentResult:
        """Deploy or update the accelerator with Terraform (or OpenTofu).

        On an update, the saved plan is also read for the host values extensions
        read (``aws_ssm_parameter`` resources at ``/idp/<name>/<Name>``,
        :func:`idp_sdk._core.host_value_drift.changes_from_terraform_plan`). The
        plan is refused when an installed extension that reads a changing value
        cannot be applied again afterwards, unless ``allow_stale_extensions``; after
        the apply each extension a changed value affects is applied again with the
        template it runs now, and the result's ``extension_reapply`` reports each.

        Writes a root configuration into ``terraform_dir`` (default
        ``./idp-terraform/<stack_name>``) — ``main.tf`` calling the published
        module as ``module "idp"`` with the aws and awscc providers in the
        client's region, and ``terraform.tfvars`` — then runs ``init``
        (``-upgrade`` only when the module changed since the last
        deploy from this directory), ``plan -out``, checks the saved plan, and
        applies exactly that plan, streaming output to stderr. The check
        refuses a plan that deletes or replaces a resource CloudFormation
        retains or one that holds data (the module's ``retainedAddresses`` and
        ``statefulAddresses``, old and new module both) unless
        ``allow_replace_stateful`` is set. State is local in that
        directory unless a backend is configured in another file there, or
        ``terraform_state`` is ``"s3"``. Always waits.

        An upgrade from a module before 0.6.16 onto 0.6.16 or later plans once
        more after the apply and logs a warning naming any inline IAM policy
        that plan would create, with the remedy (deploy again). It never
        applies that plan, and a failure of that plan is a warning, not an
        error. An update whose previous module version cannot be read logs a
        warning that the check did not run.

        A parameter not in ``parameters`` keeps the value the deployment has,
        as on a CloudFormation update: the label stack records every
        parameter's value in effect, so a second operator deploying from
        another directory gets the same settings. A parameter new in the module
        takes its default. The values kept and the new parameters' defaults are
        logged before the plan, and after the apply ``idp-cli-parameters.json``
        records every value in effect (see ``write_root_config``).

        Args:
            stack_name: Deployment name (the label stack's name, at most 25
                characters).
            admin_email: Admin user email; required on the first deploy.
            parameters: CloudFormation parameter names and values, mapped to
                module variables through the module's ``idp-terraform.json``.
                Unknown names are refused.
            module_url: Module zip URL. Without it, ``pointer_url`` is read.
            pointer_url: URL of an ``idp-terraform-latest.json`` pointer.
            module_version: A published module version (``X.Y.Z``) to deploy
                instead of the newest. It is looked up in the
                ``idp-terraform-versions.json`` index beside ``pointer_url``,
                and the zip's sha256 is checked against the index entry before
                anything is written. Cannot be combined with ``module_url``.
            terraform_dir: Root configuration directory.
            terraform_bin: ``terraform``, ``tofu`` or a path to either.
            assume_role_arn: An IAM role both providers assume (written into
                each provider block of ``main.tf``, in that provider's own
                ``assume_role`` syntax), so the resources are created as that
                role rather than as the caller. The caller needs
                ``sts:AssumeRole`` on it.
            allow_replace_stateful: Apply even when the plan deletes or
                replaces a retained or stateful resource (its data is lost).
            allow_replace_retained: The earlier name of
                ``allow_replace_stateful``; either one allows it.
            tags: Tags for every taggable resource, as CloudFormation stack
                tags are: the module merges them into each ``awscc`` resource
                (that provider has no ``default_tags``), and ``main.tf`` gives
                them to the ``aws`` provider's ``default_tags``. A tag a
                template sets on a resource keeps its value. They replace the
                deployment's tags; ``None`` keeps the tags of the previous
                deploy from this directory. ``{}`` stops passing tags, which
                removes them from the ``aws`` resources but may leave them on
                ``awscc`` resources (see ``write_root_config``). At most 10, and
                refused for a module published before the module accepted tags.
            cfn_stack_label: ``False`` creates no CloudFormation label stack
                (the module's ``enable_cfn_stack_label = false``), for an account
                that denies ``cloudformation:`` actions: the deployment then makes
                no CloudFormation call, and ``idp-cli`` and the SDK address it by
                ``--stack-name`` through its Parameter Store contract only
                (``StackInfo``), which the commands that read CloudFormation for
                other values cannot use. ``True`` creates it. ``None`` (the
                default) keeps the choice this directory's ``main.tf`` records, and
                creates the label for a new directory. When the label is already
                off (this directory's ``main.tf`` records it off and
                ``cfn_stack_label`` is not ``True``) or this is a new directory
                deployed with ``False``, this method makes no CloudFormation call
                either: it does not check for a CloudFormation stack of the same
                name, keeps parameters from the directory's
                ``idp-cli-parameters.json`` rather than from a label, and returns
                no outputs. Turning an existing label off reads it once more
                before the apply, for the parameters it records, and not after.
            terraform_state: ``"s3"`` keeps the state in an S3 bucket named
                ``idp-tf-<stack name>-<account>-<region>`` (created if missing,
                with a public access block, versioning, SSE-S3 default
                encryption and a policy denying non-TLS requests; reused if
                present, never recreated or emptied), locked with the DynamoDB
                table ``idp-tf-lock-<stack name>``, and writes ``backend.tf``
                naming both. Neither is deleted with the deployment. On a
                directory that holds a local ``terraform.tfstate`` it first moves
                that state into the bucket (``terraform init -migrate-state``),
                refusing when the bucket already holds a state for the name, and
                moves the local file to ``~/.idp-cli/terraform-backups/``.
                ``"local"`` keeps the state in ``terraform.tfstate`` in
                ``terraform_dir``. ``None`` (the default) is ``"s3"`` for a new
                directory and for one whose ``backend.tf`` the SDK wrote, and
                keeps the backend of any other directory (a local state stays
                local, a backend its owner wrote is left alone):
                :func:`idp_sdk._core.terraform_deploy.default_terraform_state`.
                A first deploy (no state found) of a name whose CloudFormation
                label stack exists is refused: the deployment's state is
                elsewhere, and planning it as new would create it twice.
            plan_only: Make and check the plan, write it as text to
                ``idp-cli-plan.txt`` in ``terraform_dir`` (readable by its owner
                only), and stop before the apply: the state is put back as it was
                (the adoption and any dependency rewrite the plan needed are
                undone), nothing is applied, a local state is not moved into S3,
                no AWS resource is created (an S3 backend whose bucket or lock
                table does not exist yet raises ``IDPConfigurationError`` before
                anything is written), and the result's ``operation`` is
                ``"PLAN"`` with
                ``plan_summary``. The directory is left configured for the new
                module, as after a refused deploy; the next deploy plans again.

        Returns:
            StackDeploymentResult with operation ``APPLY`` and the label stack's
            outputs.

        Raises:
            IDPConfigurationError: Binary missing, bad parameters, a foreign
                ``main.tf``, or a CloudFormation stack of that name.
            IDPStackError: ``init``, ``plan`` or ``apply`` failed, or the plan
                deletes a retained or stateful resource and
                ``allow_replace_stateful`` is not set (nothing is applied).
        """
        from pathlib import Path

        from idp_sdk._core import terraform_deploy as tf
        from idp_sdk._core.stack import StackDeployer
        from idp_sdk._core.terraform_stack import is_terraform_label

        name = self._client._require_stack(stack_name)
        region = self._client._region
        if not region:
            raise IDPConfigurationError("a region is required for a Terraform deploy")
        directory = Path(terraform_dir or Path("idp-terraform") / name).resolve()
        state_choice = tf.check_terraform_state(
            terraform_state
        ) or tf.default_terraform_state(directory)
        runner = tf.TerraformRunner(terraform_bin, directory)
        migrate = tf.check_backend_switch(directory, state_choice)
        notes: List[str] = []

        # A deploy whose label is already off reads no label and makes no
        # CloudFormation call at all, so it runs where every cloudformation:
        # action is denied without a single refused request. The same-name stack
        # check and the label's recorded parameters come from the label stack, so
        # both are skipped together. "Already off" means this directory's main.tf
        # records it off (and this deploy does not turn it back on), or there is
        # no main.tf yet and this deploy turns it off: a brand-new deployment,
        # which has no label to read. A deploy that turns an existing label off
        # still reads it first, because the label is where the parameters in
        # effect and the creation-fixed values it is held to are recorded.
        main_tf = directory / "main.tf"
        skip_label_read = (
            tf.label_disabled_in(main_tf) and cfn_stack_label is not True
        ) or (not main_tf.exists() and cfn_stack_label is False)
        deployer = StackDeployer(region=region)
        if skip_label_read:
            logger.info(
                "The CloudFormation label stack is off for %s, so no label is read: "
                "parameters are kept from %s and no outputs are reported",
                name,
                directory / tf.PARAMETERS_FILE,
            )
            stack = None
        else:
            stack = self._describe_stack(deployer, name)
        if stack is not None and not is_terraform_label(stack):
            raise IDPConfigurationError(
                f"{name} is a CloudFormation stack. A Terraform deployment creates "
                "a label stack of its own name, so it needs a name no stack uses; "
                "deploy it with `idp-cli deploy` (without --terraform) instead."
            )

        module_url, sha = tf.resolve_module_source(
            module_url, pointer_url, module_version
        )
        module_zip = tf.load_module_zip(
            module_url,
            sha,
            checksum_source="the versions index" if module_version else "its pointer",
        )
        manifest = tf.manifest_from_zip(module_zip)
        # Finish or undo a module install an interrupted deploy left, so the
        # installed module read next is the one main.tf was written for.
        tf.recover_module_dir(directory)
        # The module installed before this deploy: a resource it retains that
        # the new module drops is deleted by the plan too.
        previous_manifest = tf.read_installed_manifest(directory)
        previous_defaults = tf.read_module_defaults_from_dir(directory)
        # Before anything is written, so a refused bucket leaves the directory
        # as it was.
        # A plan-only run creates no AWS resources: it leaves a local state where
        # it is, and plans against an S3 backend only when the bucket and the lock
        # table already exist (a missing one is refused).
        if state_choice != tf.STATE_S3 or (migrate and plan_only):
            backend = None
        elif plan_only:
            backend = tf.ensure_state_backend(region, name, create=False)
        else:
            backend = tf.ensure_state_backend(region, name)
        if migrate and plan_only:
            notes.append(
                f"the local {tf.LOCAL_STATE_FILE} is not moved into S3 by a plan-only "
                "run; this plan reads it, and the deploy moves it first"
            )
        elif migrate:
            # Before the new module is staged: init reads the configuration the
            # state was applied with (tf.migrate_local_state).
            moved = tf.migrate_local_state(runner, directory, backend)
            notes.append(
                f"moved the local state ({moved['addresses']} resource instances) "
                f"into s3://{backend['bucket']}/{backend['key']}; the local file is "
                f"in {Path(moved['backup']).parent}"
            )
        # The label stack records every parameter's value in effect, so a
        # parameter not passed keeps it, as on a CloudFormation update, and a
        # second operator deploying from another directory reads the same values.
        # Terraform reads the module from .idp-module instead of downloading it
        # again, so init needs no access to the module's bucket. It is staged
        # first, main.tf is written for it (the commit point recovery reads),
        # and only then is it swapped in.
        module_sha256 = tf.stage_module(directory, module_zip)
        try:
            values = tf.write_root_config(
                directory,
                region=region,
                module_url=module_url,
                stack_name=name,
                admin_email=admin_email,
                parameters=parameters or {},
                manifest=manifest,
                assume_role_arn=assume_role_arn,
                recorded=tf.label_parameter_values(stack),
                tags=tags,
                module_source=tf.LOCAL_MODULE_SOURCE,
                module_sha256=module_sha256,
                cfn_stack_label=cfn_stack_label,
            )
        except BaseException:
            # A refused directory (a main.tf idp-cli did not write, a value it
            # cannot accept) keeps no staged copy; one main.tf was already
            # written for is rolled forward, as the next run would. A failure
            # of that cleanup must not hide the refusal the user needs to read.
            try:
                tf.recover_module_dir(directory)
            except OSError as cleanup:
                logger.warning("Could not clean up %s: %s", directory, cleanup)
            raise
        # The module before an upgrade whose apply has not succeeded yet, recorded
        # before the new module is installed (tf.PREVIOUS_MANIFEST_FILE).
        tf.keep_previous_manifest(directory, previous_manifest, manifest)
        before_upgrade = tf.read_previous_manifest(directory)
        tf.activate_staged_module(directory)
        if backend is not None:
            tf.write_backend_tf(directory, backend)
            operation = "UPDATE" if backend["state_exists"] else "CREATE"
        else:
            operation = (
                "UPDATE" if (directory / tf.LOCAL_STATE_FILE).exists() else "CREATE"
            )
        runner.init(upgrade=tf.needs_upgrade(directory, module_sha256))
        # A backend the directory's owner wrote (tf.initialised_backend_type), a
        # remote one or a local one whose path is not terraform.tfstate, holds
        # state the checks above cannot see. `state list` tolerates a backend
        # holding none and does not transfer the state.
        if (
            operation == "CREATE"
            and tf.initialised_backend_type(directory) is not None
            and runner.state_list()
        ):
            operation = "UPDATE"
        if operation == "CREATE" and stack is not None:
            # The label stack is created by the first apply: with no state here,
            # the deployment's state is somewhere else, and this plan would create
            # every resource a second time.
            raise IDPConfigurationError(
                f"{name} is an existing Terraform deployment (its label stack "
                "exists), but no state of it was found "
                + (
                    f"in s3://{backend['bucket']}/{backend['key']}"
                    if backend is not None
                    else f"in {directory}"
                )
                + ". Deploy from the directory, or with the backend, that holds its "
                "state (a deployment on the earlier default keeps a local "
                f"{tf.LOCAL_STATE_FILE} in the directory it was deployed from; pass "
                "--terraform-dir for it, or --terraform-state local if that "
                "directory is this one). Nothing was planned."
            )
        tf.record_module_sha256(directory, module_sha256)
        defaults = tf.read_module_defaults_from_dir(directory)
        for level, line in tf.parameter_report(
            values, manifest, defaults, previous_defaults
        ):
            logger.log(level, "%s", line)
        protected = tf.protected_addresses(manifest, previous_manifest, before_upgrade)
        allow = allow_replace_stateful or allow_replace_retained
        # The state as it was before this deploy changes it, put back if the deploy
        # stops before its apply starts (tf.StateBeforePlan).
        before_plan = tf.StateBeforePlan.capture(runner, directory)
        before_plan.track(runner)
        plan_path = directory / tf.PLAN_FILE
        applying = False
        host_value_plan = None
        try:
            # An upgrade from a module that created resources through awscc adopts
            # them as hashicorp/aws ones: removed from state, imported at their new
            # addresses by the plan below (terraform_adopt).
            imports = tf.prepare_adoption(
                runner,
                directory,
                manifest,
                region=region,
                assume_role_arn=tf.check_assume_role_arn(assume_role_arn),
            )
            # A plan refused for a cycle that the state's recorded dependencies make
            # is planned again once they are rewritten (tf.plan_through_cycles).
            # An adopted object deleted outside Terraform is left out of the
            # imports, or the deploy refused, by tf.plan_adopting.
            imports, rewrites = tf.plan_through_cycles(
                runner, directory, manifest, imports, tf.PLAN_FILE, operation
            )
            notes.extend(rewrites)
            plan_json = runner.show_plan(tf.PLAN_FILE)
            if plan_only:
                tf.write_private(
                    directory / tf.PLAN_TEXT_FILE,
                    runner.capture("show", "-no-color", tf.PLAN_FILE),
                )
            tf.refuse_incomplete_adoption(plan_json, imports, directory)
            blocked = tf.protected_deletions(plan_json, protected)
            if blocked and not allow:
                tf.refuse_protected_deletions(blocked, directory, protected)
            for address in blocked:
                logger.warning(
                    "Deleting protected resource %s (allow_replace_stateful)", address
                )
            if operation == "UPDATE":
                host_value_plan = self._terraform_host_value_check(
                    plan_json, name, allow_stale_extensions
                )
            if plan_only:
                return self._terraform_plan_only_result(
                    runner,
                    directory,
                    name,
                    operation,
                    plan_json,
                    notes,
                    host_value_plan,
                    before_plan,
                    tf.awscc_provider_block(
                        manifest, region, tf.check_assume_role_arn(assume_role_arn)
                    ),
                    tf.crosses_role_policy_rename(
                        before_upgrade or previous_manifest, manifest
                    ),
                    allow_stale_extensions,
                )
            applying = True
            runner.apply_plan(tf.PLAN_FILE)
        except BaseException:
            if not applying:
                try:
                    before_plan.restore(
                        runner,
                        directory,
                        awscc_provider=tf.awscc_provider_block(
                            manifest, region, tf.check_assume_role_arn(assume_role_arn)
                        ),
                    )
                except Exception as restore_error:  # noqa: BLE001 - the cause first
                    from idp_sdk._core import terraform_adopt as adopt

                    logger.error(
                        "Could not put the state back as it was before this deploy "
                        "(%s). Run the deploy again before any delete: until a "
                        "deploy succeeds, resources the adoption took out of state "
                        "(listed in %s) are not in it, and a delete leaves them "
                        "standing.",
                        restore_error,
                        directory / adopt.ADOPTION_FILE,
                    )
            raise
        finally:
            plan_path.unlink(missing_ok=True)
        tf.clear_previous_manifest(directory)
        tf.finish_adoption(directory, imports)
        leftovers_note = tf.finish_leftovers(runner, directory)
        if leftovers_note:
            notes.append(leftovers_note)
        tf.record_effective_parameters(directory, manifest, values, defaults)
        # The module before the upgrade, not the one a refused attempt installed.
        upgraded_from = before_upgrade or previous_manifest
        if tf.crosses_role_policy_rename(upgraded_from, manifest):
            restored = tf.check_role_policies_converged(runner, directory)
            if restored:
                notes.append(
                    f"applied a second plan that created {len(restored)} inline IAM "
                    "policy(ies) the upgrade's apply had removed"
                )
        elif operation == "UPDATE" and tf.role_policy_check_undecided(
            upgraded_from, manifest
        ):
            tf.warn_role_policy_check_undecided(directory)

        outputs: Dict[str, str] = {}
        # With the label off after this apply there is no label to report: it was
        # never created, or this apply deleted it.
        stack = (
            None
            if tf.label_disabled_in(main_tf)
            else self._describe_stack(deployer, name)
        )
        if stack is not None:
            outputs = deployer._get_stack_outputs(stack)
        lines, reapplied, reapply_error = self._terraform_reapply(
            host_value_plan, name, allow_stale_extensions
        )
        return StackDeploymentResult(
            success=True,
            operation=operation,
            status="APPLY_COMPLETE",
            stack_name=name,
            stack_id=(stack or {}).get("StackId"),
            outputs=outputs,
            host_value_lines=lines,
            extension_reapply=reapplied,
            extension_reapply_error=reapply_error,
            notes=notes,
        )

    def _terraform_plan_only_result(
        self,
        runner: Any,
        directory: Any,
        name: str,
        operation: str,
        plan_json: Dict[str, Any],
        notes: List[str],
        host_value_plan: Any,
        before_plan: Any,
        awscc_provider: Optional[str],
        crosses_rename: bool,
        allow_stale: bool,
    ) -> StackDeploymentResult:
        """The result of a plan-only deploy, after putting the state back."""
        from idp_sdk._core import terraform_deploy as tf

        if before_plan.restore(runner, directory, awscc_provider=awscc_provider):
            notes.append(
                "the state is put back as it was before this run (the deploy makes "
                "the same changes to it again before its apply)"
            )
        if crosses_rename:
            notes.append(
                "this upgrade crosses 0.6.16: after its apply the deploy plans again "
                "and applies a plan that only creates inline IAM policies"
            )
        return StackDeploymentResult(
            success=True,
            operation="PLAN",
            status="PLAN_COMPLETE",
            stack_name=name,
            host_value_lines=(
                host_value_plan.lines(allow_stale=allow_stale)
                if host_value_plan is not None
                else []
            ),
            notes=notes,
            plan_summary=tf.plan_summary(plan_json),
            plan_file=str(directory / tf.PLAN_TEXT_FILE),
            planned_operation=operation,
        )

    def _terraform_reapply(self, plan: Any, name: str, allow_stale: bool):
        """After a Terraform apply, re-apply the extensions a changed host value
        affects. Returns ``(report lines, results or None, error or None)``; the
        error is set when the re-apply could not run at all."""
        if plan is None:
            return [], None, None
        # The pre-flight read the host values before the apply, which may have
        # created them; lines_after_update reads them again in that case.
        lines: List[str] = self._client.upgrade.lines_after_update(
            plan, stack_name=name, allow_stale=allow_stale
        )
        reapplied = None
        error_text: Optional[str] = None
        if plan.before is not None:
            try:
                reapplied = self._client.upgrade.reapply_extensions(
                    stack_name=name, plan=plan
                )
            except Exception as error:  # noqa: BLE001 - the apply succeeded
                error_text = (
                    f"the re-apply of the extensions could not run ({error}); run "
                    f"`idp-cli upgrade reapply-extensions --stack-name {name}`"
                )
        lines.extend(f"Still stale: {s}" for s in plan.stale_lines())
        return lines, reapplied, error_text

    def _terraform_host_value_check(
        self, plan_json: Dict[str, Any], name: str, allow_stale: bool
    ):
        """The host-value pre-flight of a Terraform update; raises IDPStackError
        when it refuses. A pre-flight that cannot run is logged and lets the apply
        go on: the re-apply after it compares the values themselves."""
        try:
            plan = self._client.upgrade.host_values_from_terraform_plan(
                plan_json, stack_name=name
            )
        except Exception as error:  # noqa: BLE001 - a prediction, not the apply
            logger.warning(
                "The host-value pre-flight could not run (%s); after the apply, run "
                "`idp-cli upgrade reapply-extensions --stack-name %s`",
                error,
                name,
            )
            return None
        for line in plan.lines(allow_stale=allow_stale):
            logger.info("%s", line)
        if plan.hard_refusals or (plan.blocked and not allow_stale):
            raise IDPStackError(
                "The plan was not applied: "
                + " ".join(plan.refusals)
                + (
                    ""
                    if plan.hard_refusals
                    else " Pass allow_stale_extensions (--allow-stale-extensions) to "
                    "apply anyway and leave them with the old value."
                )
            )
        for line in plan.stale_lines():
            logger.warning("allow_stale_extensions: %s stays stale", line)
        return plan

    def delete_terraform(
        self,
        stack_name: Optional[str] = None,
        *,
        terraform_dir: Optional[str] = None,
        terraform_bin: str = "terraform",
        assume_role_arn: Optional[str] = None,
    ) -> StackDeletionResult:
        """Destroy a Terraform deployment, keeping what CloudFormation retains.

        In ``terraform_dir`` (default ``./idp-terraform/<stack_name>``): runs
        ``init``; stops the deployment's running Glue crawlers
        (``glue_crawlers.stop_crawlers``) and disables the knowledge base's
        ingestion schedules and stops its running ingestion jobs
        (``kb_ingestion.quiesce``), neither of which raises;
        empties the deployment's S3 buckets that will be destroyed,
        with the helper the CloudFormation delete uses, except those with
        ``force_destroy`` (the custom-resource bridge buckets), which destroy
        empties only after the custom resources that read them; removes every address in
        the module's ``retainedAddresses`` (as ``module.idp.<address>``) from
        the state, skipping any not in it, with the policies of every retained
        role; then runs ``destroy -auto-approve``. Last, the deployment's retained
        API Gateway logging role is kept while the Region's account setting names
        it and deleted once nothing does (``apigw_logging_role.settle``); what the
        user must know about it is in the result's ``warnings``.

        With ``assume_role_arn``, the provider blocks of the idp-cli ``main.tf``
        in the directory are rewritten to assume that role first; without it
        they are left as the deploy wrote them.

        Returns:
            StackDeletionResult whose ``retained_resources`` lists what was left,
            in the shape of the CloudFormation path's retained-resource report.

        When the directory keeps its state in S3 (a ``backend.tf`` idp-cli
        wrote), the state bucket must be a bucket of the caller's account, as
        on deploy; that is checked before ``init`` and before anything in the
        directory changes.

        Raises:
            IDPConfigurationError: Binary or directory missing, or the state
                bucket belongs to another account or does not exist.
            IDPStackError: A Terraform command failed.
        """
        from pathlib import Path

        from idp_sdk._core import terraform_deploy as tf
        from idp_sdk._core.stack import StackDeployer

        name = self._client._require_stack(stack_name)
        directory = Path(terraform_dir or Path("idp-terraform") / name).resolve()
        if not directory.is_dir() or not any(directory.glob("*.tf")):
            raise IDPConfigurationError(
                f"no Terraform configuration in {directory}; pass the directory "
                "the deployment was applied from with --terraform-dir"
            )
        runner = tf.TerraformRunner(terraform_bin, directory)
        tfvars = directory / "terraform.tfvars"
        if tfvars.is_file() and tf.ROOT_MARKER in tfvars.read_text():
            recorded = tf.parse_tfvars(tfvars.read_text()).get("stack_name")
            if recorded and recorded != name:
                raise IDPConfigurationError(
                    f"{directory} holds the deployment {recorded!r}, not {name!r}"
                )

        role = tf.check_assume_role_arn(assume_role_arn)
        # Terraform's S3 backend names no expected owner, so the bucket is
        # checked here, as on deploy, before init reads anything from it and
        # before the directory is changed.
        tf.verify_state_backend(directory, self._client._region)
        if role:
            tf.set_assume_role(directory / "main.tf", role, self._client._region)
        # A module swap an interrupted deploy left half done is finished or
        # undone first, so init finds a whole module.
        tf.recover_module_dir(directory)
        tf.check_local_module_present(directory)
        # Plain init: the module and providers are the ones the deployment was
        # applied with, recorded in the lock file; nothing should float here.
        runner.init()
        manifest = tf.read_manifest_from_dir(directory)
        state = runner.show_state()
        listed = runner.state_list()
        retained = manifest.get("retainedAddresses") or []
        # When an upgrade has not applied yet (its plan failed, or it was refused),
        # the state is the earlier module's: what that module retained is retained
        # too (its record, tf.PREVIOUS_MANIFEST_FILE, stays until an apply
        # succeeds), and a retained resource the new module adopts may still be in
        # state under its earlier awscc address.
        earlier = tf.read_previous_manifest(directory).get("retainedAddresses") or []
        wanted = tf.retained_with_adopted_sources([*retained, *earlier], manifest)
        remove, _ = tf.retained_state_addresses(wanted, listed)
        # A retained role keeps its policies, as on CloudFormation, whatever the
        # module's manifest lists.
        remove += tf.retained_role_policies(state, remove)
        kept = {tf.strip_instance_keys(a) for a in remove}
        _, absent = tf.retained_state_addresses(retained, listed)
        for addr in absent:
            forms = tf.retained_with_adopted_sources(
                [addr.removeprefix(tf.MODULE_PREFIX)], manifest
            )
            if not any(tf.MODULE_PREFIX + form in kept for form in forms):
                # Usually a resource the deployment's conditions did not create; a
                # mistyped address in a plug-in's ModuleCall.retained reads the
                # same, and then the bucket it meant is emptied and destroyed below.
                logger.warning("Retained address not in state, skipped: %s", addr)

        import boto3

        from idp_sdk._core import glue_crawlers, kb_ingestion

        region = self._client._region
        # Terraform cannot destroy a running Glue crawler, and the module's crawler
        # runs daily, so a running one is stopped first, as the CloudFormation
        # delete does (#2774). Never raises.
        try:
            glue = boto3.client("glue", region_name=region)
            crawlers = glue_crawlers.state_crawlers(tf._state_resources(state))
        except Exception as e:  # noqa: BLE001 - logged; the destroy goes ahead
            logger.warning("Glue crawlers not stopped: %s", e)
        else:
            if crawlers:
                glue_crawlers.stop_crawlers(glue, crawlers, what="terraform destroy")

        # Bedrock cannot delete a knowledge base data source while an ingestion
        # job runs, and the module's schedule starts one every 30 minutes, so the
        # schedules are disabled and running jobs stopped first. Never raises.
        try:
            scheduler = boto3.client("scheduler", region_name=region)
            agent = boto3.client("bedrock-agent", region_name=region)
            targets = kb_ingestion.state_targets(tf._state_resources(state))
        except Exception as e:  # noqa: BLE001 - an old botocore; the delete goes ahead
            logger.warning("Knowledge base ingestion not quiesced: %s", e)
        else:
            kb_ingestion.quiesce(scheduler, agent, targets, what="terraform destroy")
        buckets = tf.state_buckets(state, exclude=remove)
        if buckets:
            StackDeployer(region=region)._empty_buckets(buckets)
        retained = tf.retained_report(state, remove)
        logging_roles = tf.retained_logging_roles(state, remove)
        runner.state_rm(remove)
        runner.destroy()
        warnings = self._settle_terraform_logging_roles(logging_roles, retained, region)
        retained_keys = [
            r.get("physical_id")
            for r in retained.get("other", [])
            if r.get("type") in ("aws_kms_key", "awscc_kms_key", "AWS::KMS::Key")
            and r.get("physical_id")
        ]
        retained_kms_keys = None
        if retained_keys:
            # What the kept key still encrypts once the destroy is done.
            retained_kms_keys = {
                "kms_keys_retained": retained_keys,
                "kms_key_users": StackDeployer(region=region).retained_key_users(
                    retained_keys, name, retained
                ),
            }
        return StackDeletionResult(
            success=True,
            status="DESTROY_COMPLETE",
            stack_name=name,
            retained_resources=retained,
            retained_kms_keys=retained_kms_keys,
            warnings=warnings,
        )

    @staticmethod
    def _settle_terraform_logging_roles(
        roles: List[str], retained: Dict[str, Any], region: Optional[str]
    ) -> List[str]:
        """Keep, delete or repair with each retained API Gateway logging role
        (``apigw_logging_role.settle``) once the deployment is destroyed. A
        deleted role leaves ``retained``; a kept one says why there. Returns what
        the user must know. Never raises: the deployment is destroyed either way.
        """
        if not roles:
            return []
        import boto3

        from idp_sdk._core import apigw_logging_role
        from idp_sdk._core import terraform_deploy as tf

        warnings: List[str] = []
        try:
            apigateway = boto3.client("apigateway", region_name=region)
            iam = boto3.client("iam", region_name=region)
        except Exception as e:  # noqa: BLE001 - the deployment is destroyed
            return [f"The API Gateway logging role was not checked: {e}"]
        for role in roles:
            settled = apigw_logging_role.settle(
                apigateway, iam, role, str(region or apigateway.meta.region_name)
            )
            others = retained.get("other") or []
            if settled.action in (
                apigw_logging_role.DELETED,
                apigw_logging_role.ABSENT,
            ):
                retained["other"] = [r for r in others if r.get("physical_id") != role]
                # The retained account setting no longer names this role, if it
                # ever did after the deploy: say what it names now.
                if settled.setting is not None:
                    for entry in retained["other"]:
                        if entry.get("type") in tf.API_GATEWAY_ACCOUNT_TYPES and (
                            f"/{role})" in str(entry.get("display_name") or "")
                        ):
                            entry["display_name"] = tf.api_gateway_account_display(
                                settled.setting,
                                role_missing=settled.setting.endswith(f"/{role}"),
                            )
            elif settled.action in (
                apigw_logging_role.IN_USE,
                apigw_logging_role.REPAIRED,
            ):
                for entry in others:
                    if entry.get("physical_id") == role:
                        entry["display_name"] = (
                            f"{role} (IAM role; the Region's API Gateway CloudWatch "
                            "Logs role: keep it while `aws apigateway get-account` "
                            "names it)"
                        )
            if settled.note:
                warnings.append(settled.note)
        return warnings

    @staticmethod
    def _describe_stack(deployer, name: str) -> Optional[dict]:
        """The stack of that name, or None when there is none or it cannot be
        read.

        A Terraform deployment may run where a service control policy denies
        every ``cloudformation:`` action (with ``enable_cfn_stack_label = false``,
        the module makes no CloudFormation call at all). ``deploy_terraform``
        does not call this when the label is off, so such a deploy makes no
        refused request. A deployment whose label is on but whose caller may not
        read it is the case left: there a refused read is treated as no stack,
        the deploy keeps its parameters from the directory's parameters file
        instead of the label, and reports no outputs.
        """
        try:
            stacks = deployer.cfn.describe_stacks(StackName=name).get("Stacks") or []
        except deployer.cfn.exceptions.ClientError as e:
            if "does not exist" in str(e):
                return None
            code = (getattr(e, "response", None) or {}).get("Error", {}).get("Code")
            if code in ("AccessDenied", "AccessDeniedException"):
                logger.warning(
                    "Cannot read CloudFormation stack %s (%s): treating it as "
                    "absent. Parameters are kept from this directory, not from "
                    "the label stack, and no outputs are reported.",
                    name,
                    code,
                )
                return None
            raise
        return stacks[0] if stacks else None

    def get_resources(
        self, stack_name: Optional[str] = None, **kwargs
    ) -> StackResources:
        """
        Get stack resources.

        Args:
            stack_name: CloudFormation stack name (uses default if not provided)
            **kwargs: Additional parameters

        Returns:
            StackResources with bucket names, ARNs, etc.
        """
        resources = self._client._get_stack_resources(stack_name)
        return StackResources(**resources)

    def section_vector_index(self, stack_name: Optional[str] = None) -> Optional[str]:
        """The stack's section vector index ARN (#2176), or None when it has none.

        Read from the resources, or, for a host resolved through its Parameter
        Store contract (which does not carry it), from the stack's outputs.
        """
        from idp_sdk.operations.document import _section_vector_index

        name = self._client._require_stack(stack_name)
        resources = self._client._get_stack_resources(stack_name)
        return _section_vector_index(resources, name, self._client._region)

    def exists(
        self,
        stack_name: Optional[str] = None,
        **kwargs,
    ) -> bool:
        """
        Check whether a CloudFormation stack exists.

        Args:
            stack_name: Stack name (uses default if not provided)

        Returns:
            True if the stack exists, False if it does not
        """
        from idp_sdk._core.stack import StackDeployer

        name = self._client._require_stack(stack_name)
        deployer = StackDeployer(region=self._client._region)
        return deployer._stack_exists(name)

    def get_parameters(
        self,
        stack_name: Optional[str] = None,
        **kwargs,
    ) -> Dict[str, str]:
        """
        Get the parameter values a CloudFormation stack was deployed with.

        Args:
            stack_name: Stack name (uses default if not provided)

        Returns:
            ``{parameter name: value}``; empty if the stack cannot be read
        """
        from idp_sdk._core.stack import StackDeployer

        name = self._client._require_stack(stack_name)
        deployer = StackDeployer(region=self._client._region)
        return deployer._get_stack_parameters(name)

    def get_status(
        self,
        stack_name: Optional[str] = None,
        **kwargs,
    ) -> Optional[str]:
        """
        Get the current CloudFormation status of a stack.

        Args:
            stack_name: Stack name (uses default if not provided)

        Returns:
            CloudFormation status string (e.g. 'UPDATE_IN_PROGRESS'),
            or None if the stack does not exist
        """
        from idp_sdk._core.stack import StackDeployer

        name = self._client._require_stack(stack_name)
        deployer = StackDeployer(region=self._client._region)
        return deployer._get_stack_status(name)

    def check_in_progress(
        self,
        stack_name: Optional[str] = None,
        **kwargs,
    ) -> Optional[StackOperationInProgress]:
        """
        Check whether a CloudFormation stack has an operation currently in progress.

        Useful for detecting whether to attach to an existing operation
        (CREATE/UPDATE/DELETE) before starting a new one.

        Args:
            stack_name: Stack name (uses default if not provided)

        Returns:
            StackOperationInProgress if an operation is in progress, None otherwise.
            operation values: 'CREATE', 'UPDATE', 'DELETE'
        """
        from idp_sdk._core.stack import StackDeployer

        name = self._client._require_stack(stack_name)
        deployer = StackDeployer(region=self._client._region)
        result = deployer.get_stack_operation_in_progress(name)
        if result is None:
            return None
        return StackOperationInProgress(
            operation=result["operation"],
            status=result["status"],
        )

    def monitor(
        self,
        stack_name: Optional[str] = None,
        operation: str = "UPDATE",
        poll_interval_seconds: int = 10,
        timeout_seconds: int = 3600,
        clean_up_after_delete: bool = True,
        **kwargs,
    ) -> StackMonitorResult:
        """
        Monitor a CloudFormation stack operation until it reaches a terminal state.

        Blocks until the operation (CREATE, UPDATE, or DELETE) completes or fails.
        Does not produce any output — callers are responsible for display.

        Args:
            stack_name: Stack name (uses default if not provided)
            operation: Operation type being monitored: 'CREATE', 'UPDATE', or 'DELETE'
            poll_interval_seconds: Seconds between CloudFormation API polls (default: 10)
            timeout_seconds: Maximum seconds to wait before returning a timeout result
                (default: 3600 = 1 hour)
            clean_up_after_delete: After a DELETE completes, run the cleanup below
                (default True); False only observes

        Returns:
            StackMonitorResult with final success/status/outputs/error

        A DELETE that completes is followed by the part of a waited
        :meth:`delete`'s cleanup that the deleted stack's resource list can establish
        (``StackDeployer._cleanup_additional_resources``), among it the retained
        Knowledge Base roles (#2964), for the stack this call saw being deleted. The
        Bedrock Data Automation and Amazon Textract Insights projects and blueprints
        the stack's blueprint syncs created are not among it: they are known only
        from configuration-table rows read before the delete, which are gone by now,
        so delete with ``wait`` from the start to have them removed (#3058).
        """
        import time

        from idp_sdk._core.stack import StackDeployer

        name = self._client._require_stack(stack_name)
        deployer = StackDeployer(region=self._client._region)

        complete_statuses = {
            "CREATE": [
                "CREATE_COMPLETE",
                "CREATE_FAILED",
                "ROLLBACK_COMPLETE",
                "ROLLBACK_FAILED",
            ],
            "UPDATE": [
                "UPDATE_COMPLETE",
                "UPDATE_FAILED",
                "UPDATE_ROLLBACK_COMPLETE",
                "UPDATE_ROLLBACK_FAILED",
            ],
            "DELETE": ["DELETE_COMPLETE", "DELETE_FAILED"],
        }
        success_statuses = {
            "CREATE": ["CREATE_COMPLETE"],
            "UPDATE": ["UPDATE_COMPLETE"],
            "DELETE": ["DELETE_COMPLETE"],
        }

        target_statuses = complete_statuses.get(operation, [])
        success_set = success_statuses.get(operation, [])

        start = time.time()
        #: The stack's id, read while it is still listed: a deleted stack answers
        #: only by id, and the cleanup reads its resource list.
        stack_id: Optional[str] = None

        def deleted() -> StackMonitorResult:
            warnings: List[str] = []
            if clean_up_after_delete and stack_id:
                deployer._cleanup_additional_resources(stack_id)
                warnings = list(dict.fromkeys(deployer.take_delete_notes()))
            elif clean_up_after_delete:
                logger.info(
                    "Stack %s was already gone; its retained resources were not "
                    "cleaned up",
                    name,
                )
            return StackMonitorResult(
                success=True,
                operation=operation,
                status="DELETE_COMPLETE",
                stack_name=name,
                warnings=warnings,
            )

        while True:
            elapsed = time.time() - start
            if elapsed > timeout_seconds:
                return StackMonitorResult(
                    success=False,
                    operation=operation,
                    status="TIMEOUT",
                    stack_name=name,
                    error=f"Timed out after {timeout_seconds}s waiting for {operation} to complete",
                )

            try:
                if operation == "DELETE":
                    try:
                        response = deployer.cfn.describe_stacks(StackName=name)
                        stacks = response.get("Stacks", [])
                    except deployer.cfn.exceptions.ClientError as e:
                        if "does not exist" in str(e):
                            return deleted()
                        raise
                else:
                    response = deployer.cfn.describe_stacks(StackName=name)
                    stacks = response.get("Stacks", [])

                if not stacks:
                    if operation == "DELETE":
                        return deleted()
                    raise IDPStackError(f"Stack {name} not found")

                stack = stacks[0]
                status = stack.get("StackStatus", "")
                stack_id = stack.get("StackId") or stack_id
                if operation == "DELETE" and status == "DELETE_COMPLETE":
                    return deleted()

                if status in target_statuses:
                    is_success = status in success_set
                    outputs = (
                        deployer._get_stack_outputs(stack)
                        if is_success and operation != "DELETE"
                        else {}
                    )
                    error = None
                    if not is_success:
                        error = deployer._get_stack_failure_reason(name)
                    return StackMonitorResult(
                        success=is_success,
                        operation=operation,
                        status=status,
                        stack_name=name,
                        outputs=outputs,
                        error=error,
                    )

                time.sleep(poll_interval_seconds)

            except IDPStackError:
                raise
            except Exception as e:
                raise IDPStackError(f"Error monitoring stack {name}: {e}") from e

    def cancel_update(
        self,
        stack_name: Optional[str] = None,
        **kwargs,
    ) -> CancelUpdateResult:
        """
        Cancel an in-progress stack update.

        Only valid when a stack is in UPDATE_IN_PROGRESS status.
        After cancellation, the stack returns to UPDATE_ROLLBACK_COMPLETE.

        Args:
            stack_name: Stack name (uses default if not provided)

        Returns:
            CancelUpdateResult indicating success/failure
        """
        from idp_sdk._core.stack import StackDeployer

        name = self._client._require_stack(stack_name)
        deployer = StackDeployer(region=self._client._region)
        result = deployer.cancel_update_stack(name)
        return CancelUpdateResult(
            success=result.get("success", False),
            message=result.get("message"),
            error=result.get("error"),
        )

    def wait_for_stable_state(
        self,
        stack_name: Optional[str] = None,
        timeout_seconds: int = 1200,
        poll_interval_seconds: int = 10,
        **kwargs,
    ) -> StackStableStateResult:
        """
        Wait for a CloudFormation stack to reach a stable (non-transitional) state.

        Useful before triggering an operation on a stack that may be in a transitional
        state (e.g. UPDATE_IN_PROGRESS after cancelling an update).

        Args:
            stack_name: Stack name (uses default if not provided)
            timeout_seconds: Maximum seconds to wait (default: 1200 = 20 minutes)
            poll_interval_seconds: Seconds between polls (default: 10)

        Returns:
            StackStableStateResult with final status and success flag
        """
        import time

        from idp_sdk._core.stack import StackDeployer

        stable_states = [
            "CREATE_COMPLETE",
            "CREATE_FAILED",
            "ROLLBACK_COMPLETE",
            "ROLLBACK_FAILED",
            "UPDATE_COMPLETE",
            "UPDATE_FAILED",
            "UPDATE_ROLLBACK_COMPLETE",
            "UPDATE_ROLLBACK_FAILED",
            "DELETE_COMPLETE",
            "DELETE_FAILED",
        ]

        name = self._client._require_stack(stack_name)
        deployer = StackDeployer(region=self._client._region)
        start = time.time()

        while True:
            elapsed = time.time() - start
            if elapsed > timeout_seconds:
                return StackStableStateResult(
                    success=False,
                    status="TIMEOUT",
                    message=f"Timed out after {timeout_seconds}s",
                )

            try:
                status = deployer._get_stack_status(name)
                if status is None:
                    return StackStableStateResult(
                        success=True,
                        status="DELETE_COMPLETE",
                        message="Stack no longer exists",
                    )
                if status in stable_states:
                    return StackStableStateResult(
                        success=True,
                        status=status,
                        message=f"Stack reached stable state: {status}",
                    )
            except Exception as e:
                if "does not exist" in str(e):
                    return StackStableStateResult(
                        success=True,
                        status="DELETE_COMPLETE",
                        message="Stack no longer exists",
                    )
                raise IDPStackError(f"Error polling stack {name}: {e}") from e

            time.sleep(poll_interval_seconds)

    def get_failure_analysis(
        self,
        stack_name: Optional[str] = None,
        deploy_start_time=None,
        **kwargs,
    ) -> FailureAnalysis:
        """
        Analyze a CloudFormation deployment failure.

        Recursively collects failed events from the main stack and all nested stacks,
        identifies root causes (vs. cascade failures), and returns structured data.

        Args:
            stack_name: Stack name (uses default if not provided)
            deploy_start_time: UTC datetime when deployment was initiated.
                When provided, only events after this time are analyzed,
                preventing stale errors from previous deployments.

        Returns:
            FailureAnalysis with root_causes and all_failures lists
        """
        from idp_sdk._core.stack import StackDeployer

        name = self._client._require_stack(stack_name)
        deployer = StackDeployer(region=self._client._region)
        raw = deployer.get_deployment_failure_analysis(
            name, deploy_start_time=deploy_start_time
        )

        def _to_cause(d: dict) -> FailureCause:
            return FailureCause(
                resource=d.get("resource", "Unknown"),
                resource_type=d.get("resource_type", ""),
                reason=d.get("reason", "Unknown"),
                status=d.get("status", ""),
                physical_id=d.get("physical_id", ""),
                stack=d.get("stack", name),
                stack_path=d.get("stack_path", ""),
                is_cascade=d.get("is_cascade", False),
            )

        return FailureAnalysis(
            stack_name=raw.get("stack_name", name),
            root_causes=[_to_cause(c) for c in raw.get("root_causes", [])],
            all_failures=[_to_cause(f) for f in raw.get("all_failures", [])],
        )

    def cleanup_orphaned(
        self,
        dry_run: bool = False,
        auto_approve: bool = False,
        regions: Optional[List[str]] = None,
        profile: Optional[str] = None,
        **kwargs,
    ) -> OrphanedResourceCleanupResult:
        """
        Remove residual AWS resources left behind from deleted IDP stacks.

        Identifies orphaned CloudFront distributions, CloudWatch log groups,
        AppSync APIs, IAM policies, CloudFront response headers policies,
        CloudWatch Logs resource policies, S3 buckets, DynamoDB tables, and
        the Lambda network interfaces a stack with ``DeployInVPC=true`` left in
        its VPC, that belong to IDP stacks in DELETE_COMPLETE state. A result
        type may carry ``warnings``: what could not be resolved, which does not
        set ``has_errors``.

        Args:
            dry_run: Preview changes without making them (default: False)
            auto_approve: Auto-approve all deletions, skipping confirmations (default: False)
            regions: AWS regions to check for deleted IDP stacks (default:
                     every Region enabled for the account). A list limits the
                     scan; the Regions it leaves out are reported as not checked
                     in ``results["stack_discovery"]["warnings"]``
            profile: AWS profile name to use (default: None, uses default credential chain)

        Returns:
            OrphanedResourceCleanupResult with per-resource-type results dict,
            has_errors flag, and has_disabled flag.
        """
        from idp_sdk._core.cleanup_orphaned import OrphanedResourceCleanup

        cleanup = OrphanedResourceCleanup(
            region=self._client._region or "us-west-2",
            profile=profile,
        )
        raw_results = cleanup.run_cleanup(
            dry_run=dry_run,
            auto_approve=auto_approve,
            regions=regions,
        )

        has_errors = any(r.get("errors") for r in raw_results.values())
        has_disabled = any(r.get("disabled") for r in raw_results.values())

        return OrphanedResourceCleanupResult(
            results=raw_results,
            has_errors=has_errors,
            has_disabled=has_disabled,
        )

    def get_bucket_info(
        self,
        stack_name: Optional[str] = None,
        **kwargs,
    ) -> List[BucketInfo]:
        """
        Get information about S3 buckets associated with a CloudFormation stack.

        Returns object counts and sizes for each bucket, useful for confirming
        whether buckets need to be emptied before stack deletion.

        Args:
            stack_name: Stack name (uses default if not provided)

        Returns:
            List of BucketInfo (one per S3 bucket in the stack)
        """
        from idp_sdk._core.stack import StackDeployer

        name = self._client._require_stack(stack_name)
        deployer = StackDeployer(region=self._client._region)
        raw_list = deployer.get_bucket_info(name)

        return [
            BucketInfo(
                logical_id=b.get("logical_id", ""),
                bucket_name=b.get("bucket_name", ""),
                object_count=b.get("object_count", 0),
                total_size=b.get("total_size", 0),
                size_display=b.get("size_display", "Unknown"),
            )
            for b in raw_list
        ]
