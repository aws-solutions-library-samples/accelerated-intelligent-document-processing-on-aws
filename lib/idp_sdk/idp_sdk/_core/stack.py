# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Deployer Module

Handles CloudFormation stack deployment from CLI.
"""

import logging
import os
import random
import string
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import boto3

from .s3_security import apply_enforce_ssl_only

#: Retained roles that deleting the deployment removes, by the logical id in the
#: main template of the nested stack that holds them. They carry ``DeletionPolicy:
#: Retain`` for an update that removes their stack (#315) and ``Metadata:
#: IdpDeleteWithDeployment: true``; ``scripts/tests/test_deleted_with_deployment.py``
#: ties this map to those templates, and the Terraform translator reads the same
#: key (``idp_tf.translate.DELETE_WITH_DEPLOYMENT``) to destroy them.
DELETED_WITH_DEPLOYMENT: Dict[str, tuple] = {
    "DOCUMENTKB": ("DataSourceSchedulerRole", "StartIngestionJobFunctionRole"),
}

logger = logging.getLogger(__name__)


# Parameters that are FIXED when the stack is created and can never be changed
# on an existing stack. Maps parameter name -> the template default, which is the
# value a stack created before the parameter existed effectively has.
#
# ExternalIdPEmailMutable sets a Cognito User Pool schema flag (#835). Cognito
# rejects a schema-flag change on an existing pool; CloudFormation surfaces it as a
# misleading "Required custom attributes are not supported" and the stack lands in
# UPDATE_ROLLBACK_FAILED.
#
# CustomerManagedKmsKeyArn chooses the key that encrypts the deployment's data
# (#2016). The template's CustomerManagedKmsKeyCheckG2 (the image bootstrap's
# kms-key-check mode) refuses a change and the update rolls back; refusing it
# here says so before anything is touched.
CREATION_FIXED_PARAMETERS: Dict[str, str] = {
    "ExternalIdPEmailMutable": "false",
    "CustomerManagedKmsKeyArn": "",
}

# Why each one is fixed, and what applying a change would do, for the refusal.
CREATION_FIXED_REASONS: Dict[str, str] = {
    "ExternalIdPEmailMutable": (
        "it sets a Cognito User Pool schema flag. Applying it would fail the "
        "update and can leave the stack in UPDATE_ROLLBACK_FAILED"
    ),
    "CustomerManagedKmsKeyArn": (
        "it chooses the KMS key the deployment's data is encrypted with, and data "
        "already written stays encrypted with the key it was written with. The "
        "stack refuses the change and rolls the update back"
    ),
}

# Creation-fixed parameters whose non-default value is refused, rather than
# dropped with a warning, on a create against a template that does not declare
# them: dropping a supplied key would create a stack that encrypts with a key of
# its own, the opposite of what was asked.
CREATION_FIXED_STRICT = frozenset({"CustomerManagedKmsKeyArn"})


def guard_creation_fixed_parameters(
    parameters: Optional[Dict[str, str]],
    *,
    stack_exists: bool,
    current_params: Optional[Dict[str, str]] = None,
    declared_params: Optional[set] = None,
) -> Dict[str, str]:
    """Stop a creation-fixed parameter from wedging a stack, on either path.

    UPDATE: a value that differs from what the stack was created with (absent
    from the stack means the template default) raises ``ValueError`` before any
    CloudFormation call. An identical value is harmless and passes through.

    CREATE: the parameter is dropped, with a warning, when ``declared_params``
    is known and does not contain it — e.g. a stack created from a template that
    predates the parameter — so a caller that injects the safe default for new
    stacks cannot fail a create against an older template with a CloudFormation
    ValidationError for an unknown parameter. A parameter in
    ``CREATION_FIXED_STRICT`` with a non-default value raises ``ValueError``
    instead, because the older template cannot do what it asks.

    Returns a new dict; never mutates ``parameters``.
    """
    params = dict(parameters or {})
    for name, template_default in CREATION_FIXED_PARAMETERS.items():
        if name not in params:
            continue
        if stack_exists:
            current = (current_params or {}).get(name, template_default)
            if params[name] != current:
                raise ValueError(
                    f"{name} is fixed when a stack is created and cannot be changed "
                    f"on an existing stack: the stack has '{current}', the update "
                    f"asked for '{params[name]}'. It is fixed because "
                    f"{CREATION_FIXED_REASONS[name]}. Remove the parameter from "
                    f"this update; to change it, deploy a new stack."
                )
        elif declared_params and name not in declared_params:
            if name in CREATION_FIXED_STRICT and params[name] != template_default:
                raise ValueError(
                    f"{name} was given, but the target template does not declare it "
                    f"(an older template?), so the stack could not use it. Deploy a "
                    f"template that has {name}, or leave it out."
                )
            logger.warning(
                f"Dropping parameter {name}: the target template does not declare "
                f"it (an older template?). The stack will use that template's "
                f"behaviour for it."
            )
            params.pop(name)
    return params


class StackDeployer:
    """Manages CloudFormation stack deployment"""

    def __init__(self, region: Optional[str] = None):
        """
        Initialize stack deployer

        Args:
            region: AWS region (optional)
        """
        self.region = region
        self.cfn = boto3.client("cloudformation", region_name=region)
        #: Retained roles a cleanup by this deployer deleted
        #: (``_delete_own_retained_roles``). Accumulated: a delete with ``wait`` runs
        #: the cleanup, and ``cleanup_retained_resources`` runs it again, when the
        #: roles are already gone.
        self._deleted_retained_roles: set = set()
        #: Retained API Gateway logging roles already settled by this deployer
        #: (``_settle_api_gateway_logging_role``), so the second cleanup run does
        #: not settle or report one again.
        self._settled_logging_roles: set = set()
        #: What a cleanup has to tell the user (``result["warnings"]``).
        self._delete_notes: List[str] = []

    def deploy_stack(
        self,
        stack_name: str,
        template_path: Optional[str] = None,
        template_url: Optional[str] = None,
        parameters: Dict[str, str] = None,
        wait: bool = False,
        no_rollback: bool = False,
        role_arn: Optional[str] = None,
        tags: Optional[Dict[str, str]] = None,
    ) -> Dict:
        """
        Deploy CloudFormation stack

        Args:
            stack_name: Name for the stack
            template_path: Path to local CloudFormation template (optional)
            template_url: URL to CloudFormation template in S3 (optional)
            parameters: Stack parameters
            wait: Whether to wait for stack creation to complete
            no_rollback: If True, disable rollback on failure (DO_NOTHING)
            role_arn: CloudFormation service role ARN (optional)
            tags: Stack-level tags applied to the stack and propagated by
                CloudFormation to all taggable resources (including nested
                stacks). On UPDATE, CloudFormation replaces the entire tag set
                with what is passed here; when None, the Tags key is omitted so
                existing tags are preserved.

        Returns:
            Dictionary with deployment result
        """
        logger.info(f"Deploying stack: {stack_name}")

        if not template_path and not template_url:
            raise ValueError("Either template_path or template_url must be provided")

        # Determine template source
        if template_url:
            logger.info(f"Using template URL: {template_url}")
            template_param = {"TemplateURL": template_url}
        else:
            # Read template from local file
            template_body = self._read_template(template_path)

            # Check template size - CloudFormation has a 51,200 byte limit for direct upload
            template_size = len(template_body.encode("utf-8"))
            if template_size > 51200:  # 50KB limit
                logger.info(
                    f"Template size ({template_size} bytes) exceeds limit, uploading to S3"
                )
                template_url = self._upload_template_to_s3(template_body, stack_name)
                template_param = {"TemplateURL": template_url}
                logger.info(f"Template uploaded to: {template_url}")
            else:
                template_param = {"TemplateBody": template_body}

        # Check if stack exists
        stack_exists = self._stack_exists(stack_name, action="deploy")

        # Build CloudFormation parameters based on operation type
        if stack_exists:
            # For UPDATE: Use UsePreviousValue for parameters not explicitly provided
            current_params = self._get_stack_parameters(stack_name)
            cfn_parameters = []

            # Get valid parameters from the new template to detect deprecated parameters
            # This prevents errors when updating to a template that has removed parameters
            template_body_for_validation = template_param.get("TemplateBody")
            template_url_for_validation = template_param.get("TemplateURL")
            valid_template_params = self._get_template_parameters(
                template_body=template_body_for_validation,
                template_url=template_url_for_validation,
            )

            # Refuse a creation-fixed parameter that differs from the stack's
            # value (#835) before touching CloudFormation.
            parameters = guard_creation_fixed_parameters(
                parameters, stack_exists=True, current_params=current_params
            )

            # Identify deprecated parameters (exist in stack but not in new template)
            deprecated_params = set()
            if (
                valid_template_params
            ):  # Only filter if we successfully got template params
                deprecated_params = set(current_params.keys()) - valid_template_params
                if deprecated_params:
                    logger.warning(
                        f"Dropping deprecated parameters not in new template: {deprecated_params}"
                    )

            # First, handle all existing parameters
            for param_key in current_params.keys():
                # Skip deprecated parameters that no longer exist in the new template
                if param_key in deprecated_params:
                    logger.info(f"Skipping deprecated parameter: {param_key}")
                    continue

                if param_key in (parameters or {}):
                    # User provided new value
                    cfn_parameters.append(
                        {
                            "ParameterKey": param_key,
                            "ParameterValue": parameters[param_key],
                        }
                    )
                else:
                    # Use previous value
                    cfn_parameters.append(
                        {"ParameterKey": param_key, "UsePreviousValue": True}
                    )

            # Then, add any new parameters not in current stack
            for param_key, param_value in (parameters or {}).items():
                if param_key not in current_params:
                    cfn_parameters.append(
                        {"ParameterKey": param_key, "ParameterValue": param_value}
                    )
        else:
            # For CREATE: Use only provided parameters. A creation-fixed parameter
            # (#835) is dropped if this template does not declare it, so injecting
            # the safe default for new stacks cannot fail a create against an
            # older template. validate_template is only called when one is present.
            if any(k in (parameters or {}) for k in CREATION_FIXED_PARAMETERS):
                declared = self._get_template_parameters(
                    template_body=template_param.get("TemplateBody"),
                    template_url=template_param.get("TemplateURL"),
                )
                parameters = guard_creation_fixed_parameters(
                    parameters, stack_exists=False, declared_params=declared
                )
            cfn_parameters = [
                {"ParameterKey": k, "ParameterValue": v}
                for k, v in (parameters or {}).items()
            ]

        # Prepare common parameters
        common_params = {
            "StackName": stack_name,
            **template_param,
            "Parameters": cfn_parameters,
            "Capabilities": [
                "CAPABILITY_IAM",
                "CAPABILITY_NAMED_IAM",
                "CAPABILITY_AUTO_EXPAND",
            ],
        }

        # Add RoleArn if provided
        if role_arn:
            common_params["RoleARN"] = role_arn

        # Add stack-level tags if provided. Note the asymmetry with Parameters:
        # update_stack replaces the entire tag set with whatever is passed (there
        # is no per-tag UsePreviousValue), and passing no Tags removes them. So we
        # only set the Tags key when the caller explicitly provides tags; omitting
        # it on update preserves the stack's existing tags.
        if tags:
            common_params["Tags"] = [{"Key": k, "Value": v} for k, v in tags.items()]

        try:
            # Capture deploy start time for filtering stale events in failure analysis
            from datetime import datetime, timezone

            deploy_start_time = datetime.now(timezone.utc)

            if stack_exists:
                logger.info(f"Stack {stack_name} exists - updating")
                response = self.cfn.update_stack(**common_params)
                operation = "UPDATE"
            else:
                logger.info(f"Creating new stack: {stack_name}")
                # Set DisableRollback based on no_rollback flag
                disable_rollback = True if no_rollback else False
                common_params["DisableRollback"] = disable_rollback
                response = self.cfn.create_stack(**common_params)
                operation = "CREATE"

            result = {
                "stack_name": stack_name,
                "stack_id": response.get("StackId", ""),
                "operation": operation,
                "status": "INITIATED",
            }

            if wait:
                result = self._wait_for_completion(
                    stack_name, operation, deploy_start_time=deploy_start_time
                )

            # Include deploy_start_time in result so callers (e.g., CLI failure
            # analysis display) can filter stale events from previous deployments
            result["deploy_start_time"] = deploy_start_time

            return result

        except self.cfn.exceptions.AlreadyExistsException:
            raise ValueError(
                f"Stack {stack_name} already exists. Use --update flag to update."
            )
        except Exception as e:
            logger.error(f"Error deploying stack: {e}")
            raise

    def _read_template(self, template_path: str) -> str:
        """Read CloudFormation template file"""
        template_file = Path(template_path)

        if not template_file.exists():
            raise FileNotFoundError(f"Template not found: {template_path}")

        return template_file.read_text()

    def _upload_template_to_s3(self, template_body: str, stack_name: str) -> str:
        """Upload template to S3 and return URL"""
        from datetime import datetime

        import boto3

        # Get or create bucket for templates
        bucket_name = get_or_create_config_bucket(self.region)

        # Generate unique key
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        s3_key = f"idp-cli/templates/{stack_name}_{timestamp}.yaml"

        # Upload template
        s3 = boto3.client("s3", region_name=self.region)
        s3.put_object(
            Bucket=bucket_name,
            Key=s3_key,
            Body=template_body.encode("utf-8"),
            ServerSideEncryption="AES256",
        )

        # Return S3 URL
        return f"https://s3.{self.region}.amazonaws.com/{bucket_name}/{s3_key}"

    def _stack_exists(self, stack_name: str, action: Optional[str] = None) -> bool:
        """Check if stack exists.

        With ``action`` ("deploy" or "delete"), also refuse a Terraform
        deployment: its CloudFormation stack of the same name is only a label,
        so a CloudFormation deploy or delete would act on the label, not on the
        deployment. The check reads the same DescribeStacks response.
        """
        try:
            response = self.cfn.describe_stacks(StackName=stack_name)
        except self.cfn.exceptions.ClientError as e:
            if "does not exist" in str(e):
                return False
            raise
        if action:
            from .terraform_stack import is_terraform_label

            stacks = response.get("Stacks") or [{}]
            if is_terraform_label(stacks[0]):
                verb = "terraform apply" if action == "deploy" else "terraform destroy"
                raise ValueError(
                    f"{stack_name} is a Terraform deployment. Its CloudFormation "
                    f"stack is only a label, so `idp-cli {action}` cannot manage "
                    f"it; run `{verb}` in the Terraform configuration that "
                    "deployed it."
                )
        return True

    def _get_stack_status(self, stack_name: str) -> Optional[str]:
        """
        Get current stack status

        Args:
            stack_name: Stack name

        Returns:
            Stack status string or None if stack doesn't exist
        """
        try:
            response = self.cfn.describe_stacks(StackName=stack_name)
            stacks = response.get("Stacks", [])
            if stacks:
                return stacks[0].get("StackStatus")
            return None
        except self.cfn.exceptions.ClientError as e:
            if "does not exist" in str(e):
                return None
            raise

    def get_stack_operation_in_progress(
        self, stack_name: str
    ) -> Optional[Dict[str, str]]:
        """
        Check if stack has an operation in progress

        Args:
            stack_name: Stack name

        Returns:
            Dictionary with 'operation' and 'status' if in progress, None otherwise
            Operation can be: CREATE, UPDATE, DELETE
        """
        status = self._get_stack_status(stack_name)
        if not status:
            return None

        # Map status to operation type
        in_progress_states = {
            # CREATE operations
            "CREATE_IN_PROGRESS": "CREATE",
            "ROLLBACK_IN_PROGRESS": "CREATE",  # Rollback during create
            # UPDATE operations
            "UPDATE_IN_PROGRESS": "UPDATE",
            "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS": "UPDATE",
            "UPDATE_ROLLBACK_IN_PROGRESS": "UPDATE",
            "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS": "UPDATE",
            # DELETE operations
            "DELETE_IN_PROGRESS": "DELETE",
        }

        if status in in_progress_states:
            return {"operation": in_progress_states[status], "status": status}

        return None

    def cancel_update_stack(self, stack_name: str) -> Dict:
        """
        Cancel an in-progress stack update

        This can only be called when a stack is in UPDATE_IN_PROGRESS status.
        After cancellation, the stack returns to UPDATE_ROLLBACK_IN_PROGRESS
        and then UPDATE_ROLLBACK_COMPLETE.

        Args:
            stack_name: Stack name

        Returns:
            Dictionary with result
        """
        logger.info(f"Canceling update for stack: {stack_name}")

        try:
            self.cfn.cancel_update_stack(StackName=stack_name)
            return {
                "success": True,
                "message": f"Update cancellation initiated for {stack_name}",
            }
        except Exception as e:
            logger.error(f"Error canceling stack update: {e}")
            return {"success": False, "error": str(e)}

    def wait_for_stable_state(
        self, stack_name: str, timeout_seconds: int = 600
    ) -> Dict:
        """
        Wait for stack to reach a stable (non-in-progress) state

        Args:
            stack_name: Stack name
            timeout_seconds: Maximum time to wait

        Returns:
            Dictionary with final status
        """
        logger.info(f"Waiting for stack {stack_name} to reach stable state...")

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

        start_time = time.time()

        while True:
            elapsed = time.time() - start_time
            if elapsed > timeout_seconds:
                return {
                    "success": False,
                    "error": f"Timeout after {timeout_seconds}s",
                    "status": "TIMEOUT",
                }

            try:
                status = self._get_stack_status(stack_name)

                if status is None:
                    # Stack doesn't exist (deleted)
                    return {
                        "success": True,
                        "status": "DELETE_COMPLETE",
                        "message": "Stack no longer exists",
                    }

                logger.info(f"Stack {stack_name} status: {status} ({int(elapsed)}s)")

                if status in stable_states:
                    return {
                        "success": True,
                        "status": status,
                        "message": f"Stack reached stable state: {status}",
                    }

                time.sleep(10)

            except Exception as e:
                if "does not exist" in str(e):
                    return {
                        "success": True,
                        "status": "DELETE_COMPLETE",
                        "message": "Stack no longer exists",
                    }
                logger.error(f"Error checking stack status: {e}")
                raise

    def monitor_stack_progress(self, stack_name: str, operation: str) -> Dict:
        """
        Monitor an in-progress stack operation until completion

        This function monitors any stack operation (CREATE, UPDATE, DELETE)
        and returns when the operation completes or fails.

        Args:
            stack_name: Stack name
            operation: Operation type (CREATE, UPDATE, DELETE)

        Returns:
            Dictionary with final status
        """
        logger.info(f"Monitoring {operation} operation for stack: {stack_name}")

        # Define completion statuses for each operation type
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
            "DELETE": [
                "DELETE_COMPLETE",
                "DELETE_FAILED",
            ],
        }

        success_statuses = {
            "CREATE": ["CREATE_COMPLETE"],
            "UPDATE": ["UPDATE_COMPLETE"],
            "DELETE": ["DELETE_COMPLETE"],
        }

        target_statuses = complete_statuses.get(operation, [])
        success_set = success_statuses.get(operation, [])
        last_event_time = None

        while True:
            try:
                # For DELETE, handle the case where stack is completely gone
                if operation == "DELETE":
                    try:
                        response = self.cfn.describe_stacks(StackName=stack_name)
                        stacks = response.get("Stacks", [])
                    except self.cfn.exceptions.ClientError as e:
                        if "does not exist" in str(e):
                            # Stack deleted successfully
                            return {
                                "stack_name": stack_name,
                                "operation": operation,
                                "status": "DELETE_COMPLETE",
                                "success": True,
                            }
                        raise
                else:
                    response = self.cfn.describe_stacks(StackName=stack_name)
                    stacks = response.get("Stacks", [])

                if not stacks:
                    if operation == "DELETE":
                        return {
                            "stack_name": stack_name,
                            "operation": operation,
                            "status": "DELETE_COMPLETE",
                            "success": True,
                        }
                    raise ValueError(f"Stack {stack_name} not found")

                stack = stacks[0]
                status = stack.get("StackStatus", "")

                # Log recent events
                events = self.get_stack_events(stack_name, limit=5)
                if events and events[0]["timestamp"] != last_event_time:
                    last_event_time = events[0]["timestamp"]
                    latest = events[0]
                    logger.info(
                        f"{operation}: {latest['resource']} - {latest['status']}"
                    )

                if status in target_statuses:
                    # Operation complete
                    is_success = status in success_set

                    result = {
                        "stack_name": stack_name,
                        "operation": operation,
                        "status": status,
                        "success": is_success,
                        "outputs": self._get_stack_outputs(stack)
                        if is_success and operation != "DELETE"
                        else {},
                    }

                    if not is_success:
                        result["error"] = self._get_stack_failure_reason(stack_name)

                    return result

                # Wait before next check
                time.sleep(10)

            except Exception as e:
                logger.error(f"Error monitoring stack: {e}")
                raise

    def _get_stack_parameters(self, stack_name: str) -> Dict[str, str]:
        """
        Get current parameter values from existing stack

        Args:
            stack_name: Name of the stack

        Returns:
            Dictionary mapping parameter keys to their current values
        """
        try:
            response = self.cfn.describe_stacks(StackName=stack_name)
            stacks = response.get("Stacks", [])

            if not stacks:
                return {}

            stack = stacks[0]
            parameters = stack.get("Parameters", [])

            # Build dictionary of current parameter values
            param_dict = {}
            for param in parameters:
                key = param.get("ParameterKey")
                value = param.get("ParameterValue")
                if key:
                    param_dict[key] = value

            return param_dict

        except Exception as e:
            logger.warning(f"Could not get stack parameters: {e}")
            return {}

    def _get_template_parameters(
        self,
        template_body: Optional[str] = None,
        template_url: Optional[str] = None,
    ) -> set:
        """
        Get valid parameter keys from a CloudFormation template using validate_template API.

        This is used to detect deprecated parameters that exist in an existing stack
        but are no longer present in a new template version.

        Args:
            template_body: Template body string (optional)
            template_url: Template URL in S3 (optional)

        Returns:
            Set of valid parameter keys in the template
        """
        try:
            if template_url:
                response = self.cfn.validate_template(TemplateURL=template_url)
            elif template_body:
                response = self.cfn.validate_template(TemplateBody=template_body)
            else:
                logger.warning("No template provided for parameter validation")
                return set()

            # Extract parameter keys from validation response
            parameters = response.get("Parameters", [])
            param_keys = {
                param.get("ParameterKey")
                for param in parameters
                if param.get("ParameterKey")
            }

            logger.debug(f"Template has {len(param_keys)} parameters: {param_keys}")
            return param_keys

        except Exception as e:
            logger.warning(f"Could not validate template parameters: {e}")
            # Return empty set on error - this will cause all existing params to be preserved
            # which maintains backward compatibility if validation fails
            return set()

    def _wait_for_completion(
        self,
        stack_name: str,
        operation: str,
        deploy_start_time: Optional[datetime] = None,
    ) -> Dict:
        """
        Wait for stack operation to complete

        Args:
            stack_name: Stack name
            operation: CREATE or UPDATE
            deploy_start_time: UTC timestamp when deployment was initiated (for filtering stale events)

        Returns:
            Dictionary with final status
        """
        logger.info(f"Waiting for {operation} to complete...")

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
        }

        success_statuses = {
            "CREATE": ["CREATE_COMPLETE"],
            "UPDATE": ["UPDATE_COMPLETE"],
        }

        target_statuses = complete_statuses[operation]
        success_set = success_statuses[operation]
        last_event_time = None

        while True:
            try:
                response = self.cfn.describe_stacks(StackName=stack_name)
                stacks = response.get("Stacks", [])

                if not stacks:
                    raise ValueError(f"Stack {stack_name} not found")

                stack = stacks[0]
                status = stack.get("StackStatus", "")

                # Log recent events
                events = self.get_stack_events(stack_name, limit=5)
                if events and events[0]["timestamp"] != last_event_time:
                    last_event_time = events[0]["timestamp"]
                    latest = events[0]
                    logger.info(
                        f"{operation}: {latest['resource']} - {latest['status']}"
                    )

                if status in target_statuses:
                    # Operation complete
                    is_success = status in success_set

                    result = {
                        "stack_name": stack_name,
                        "operation": operation,
                        "status": status,
                        "success": is_success,
                        "outputs": self._get_stack_outputs(stack),
                    }

                    if not is_success:
                        result["error"] = self._get_stack_failure_reason(
                            stack_name, deploy_start_time=deploy_start_time
                        )

                    return result

                # Wait before next check
                time.sleep(10)

            except Exception as e:
                logger.error(f"Error waiting for stack: {e}")
                raise

    def _get_stack_outputs(self, stack: Dict) -> Dict[str, str]:
        """Extract stack outputs as dictionary"""
        outputs = {}
        for output in stack.get("Outputs", []):
            key = output.get("OutputKey", "")
            value = output.get("OutputValue", "")
            outputs[key] = value
        return outputs

    def _get_stack_failure_reason(
        self,
        stack_name: str,
        deploy_start_time: Optional[datetime] = None,
    ) -> str:
        """Get failure reason from stack events (simple string for backward compatibility)"""
        analysis = self.get_deployment_failure_analysis(
            stack_name, deploy_start_time=deploy_start_time
        )
        root_causes = analysis.get("root_causes", [])
        if root_causes:
            # Return the first root cause as a simple string
            rc = root_causes[0]
            stack_path = rc.get("stack_path", "")
            resource = rc.get("resource", "Unknown")
            reason = rc.get("reason", "Unknown")
            if stack_path:
                return f"{stack_path} → {resource}: {reason}"
            return f"{resource}: {reason}"

        # Fallback to first failed event
        all_failures = analysis.get("all_failures", [])
        if all_failures:
            f = all_failures[0]
            return f"{f.get('resource', 'Unknown')}: {f.get('reason', 'Unknown')}"

        return "Unknown failure reason"

    def get_deployment_failure_analysis(
        self,
        stack_name: str,
        _depth: int = 0,
        deploy_start_time: Optional[datetime] = None,
    ) -> Dict:
        """
        Analyze deployment failure by recursively collecting failed events
        from the main stack and all nested stacks.

        Args:
            stack_name: Stack name or ARN
            _depth: Internal recursion depth counter (max 5)
            deploy_start_time: UTC timestamp when deployment was initiated.
                Only events after this time are considered, preventing stale
                errors from previous deployments from being reported.

        Returns:
            Dictionary with:
                - root_causes: List of actual root cause failures (actionable errors)
                - all_failures: List of all failed events across all stacks
                - stack_name: The top-level stack name
        """
        if _depth > 5:
            return {"root_causes": [], "all_failures": [], "stack_name": stack_name}

        all_failures = []

        # Collect all FAILED events from this stack (paginated)
        try:
            paginator = self.cfn.get_paginator("describe_stack_events")
            for page in paginator.paginate(StackName=stack_name):
                for event in page.get("StackEvents", []):
                    status = event.get("ResourceStatus", "")
                    if "FAILED" not in status:
                        continue

                    # Filter out stale events from previous deployments
                    if deploy_start_time:
                        event_time = event.get("Timestamp")
                        if event_time and event_time < deploy_start_time:
                            continue

                    reason = event.get("ResourceStatusReason", "")
                    resource_id = event.get("LogicalResourceId", "Unknown")
                    resource_type = event.get("ResourceType", "")
                    physical_id = event.get("PhysicalResourceId", "")

                    # Extract a short stack name for display
                    display_stack = stack_name
                    if "/" in str(stack_name):
                        # ARN format: arn:aws:...:stack/name/guid
                        try:
                            display_stack = str(stack_name).split("/")[1]
                        except IndexError:
                            pass

                    failure = {
                        "resource": resource_id,
                        "resource_type": resource_type,
                        "reason": reason,
                        "status": status,
                        "physical_id": physical_id,
                        "stack": display_stack,
                        "stack_path": "",
                        "is_nested_wrapper": False,
                        "is_cascade": False,
                    }

                    # Identify cascade failures (not root causes)
                    if reason and (
                        "Resource creation cancelled" in reason
                        or "resource creation Cancelled" in reason
                        or "Resource update cancelled" in reason
                    ):
                        failure["is_cascade"] = True

                    # Identify nested stack wrapper messages
                    if (
                        resource_type == "AWS::CloudFormation::Stack"
                        and reason
                        and (
                            "was not successfully created" in reason
                            or "was not successfully updated" in reason
                        )
                    ):
                        failure["is_nested_wrapper"] = True

                        # Recursively get failures from the nested stack
                        if physical_id:
                            nested_analysis = self.get_deployment_failure_analysis(
                                physical_id,
                                _depth=_depth + 1,
                                deploy_start_time=deploy_start_time,
                            )
                            # Prepend our stack path to nested failures
                            for nested_failure in nested_analysis.get(
                                "all_failures", []
                            ):
                                if nested_failure.get("stack_path"):
                                    nested_failure["stack_path"] = (
                                        f"{resource_id} → {nested_failure['stack_path']}"
                                    )
                                else:
                                    nested_failure["stack_path"] = resource_id
                            all_failures.extend(nested_analysis.get("all_failures", []))

                    all_failures.append(failure)

        except Exception as e:
            logger.warning(f"Error getting stack events for {stack_name}: {e}")
            all_failures.append(
                {
                    "resource": "Unknown",
                    "resource_type": "",
                    "reason": f"Could not retrieve stack events: {e}",
                    "status": "UNKNOWN",
                    "physical_id": "",
                    "stack": str(stack_name),
                    "stack_path": "",
                    "is_nested_wrapper": False,
                    "is_cascade": False,
                }
            )

        # Identify root causes: failures that are NOT cascades and NOT nested wrappers
        root_causes = [
            f
            for f in all_failures
            if not f["is_cascade"] and not f["is_nested_wrapper"]
        ]

        return {
            "root_causes": root_causes,
            "all_failures": all_failures,
            "stack_name": stack_name,
        }

    def get_stack_events(self, stack_name: str, limit: int = 20) -> List[Dict]:
        """
        Get recent stack events

        Args:
            stack_name: Stack name
            limit: Maximum number of events to return

        Returns:
            List of event dictionaries
        """
        try:
            response = self.cfn.describe_stack_events(StackName=stack_name)
            events = response.get("StackEvents", [])[:limit]

            return [
                {
                    "timestamp": event.get("Timestamp", ""),
                    "resource": event.get("LogicalResourceId", ""),
                    "status": event.get("ResourceStatus", ""),
                    "reason": event.get("ResourceStatusReason", ""),
                }
                for event in events
            ]
        except Exception as e:
            logger.error(f"Error getting stack events: {e}")
            return []

    def delete_stack(
        self,
        stack_name: str,
        empty_buckets: bool = False,
        wait: bool = True,
        defer_eni_release: bool = False,
    ) -> Dict:
        """
        Delete CloudFormation stack

        Args:
            stack_name: Name of stack to delete
            empty_buckets: Whether to empty S3 buckets before deletion
            wait: Whether to wait for deletion to complete
            defer_eni_release: Leave the wait for the network interfaces Lambda
                releases after the delete to the caller, who runs
                :meth:`release_lambda_enis` with the result once its own quick
                cleanups are done. Without it the wait runs last in this call.

        Returns:
            Dictionary with deletion result including stack_id
        """
        logger.info(f"Deleting stack: {stack_name}")

        # Check if stack exists
        if not self._stack_exists(stack_name, action="delete"):
            raise ValueError(f"Stack '{stack_name}' does not exist")

        # Get stack ID before deletion (needed for querying deleted stacks)
        try:
            response = self.cfn.describe_stacks(StackName=stack_name)
            stack_id = response["Stacks"][0]["StackId"]
            # True or False from the stack's DeployInVPC; None when unknown, which
            # is treated like True so that an unreadable stack is still swept.
            in_vpc: Optional[bool] = any(
                p.get("ParameterKey") == "DeployInVPC"
                and p.get("ParameterValue") == "true"
                for p in response["Stacks"][0].get("Parameters") or []
            )
        except Exception as e:
            logger.warning(f"Could not get stack ID: {e}")
            stack_id = stack_name  # Fallback to name
            in_vpc = None

        # Get stack resources to find buckets
        bucket_info = self._get_stack_buckets(stack_name)

        # Empty buckets if requested
        if empty_buckets and bucket_info:
            self._empty_buckets(bucket_info)

        # CloudFormation cannot delete a running Glue crawler, and the stack's
        # crawler runs daily, so stop any that is running first (#2774). Never
        # raises; what it could not do is logged and the delete goes ahead.
        from idp_sdk._core.glue_crawlers import stop_stack_crawlers

        stop_stack_crawlers(
            self.cfn, boto3.client("glue", region_name=self.region), stack_name
        )

        # Bedrock cannot delete a knowledge base data source while an ingestion
        # job runs, and the stack's schedule starts one every 30 minutes, so the
        # schedules are disabled and running jobs stopped first. Never raises.
        from idp_sdk._core.kb_ingestion import quiesce_stack

        try:
            scheduler = boto3.client("scheduler", region_name=self.region)
            agent = boto3.client("bedrock-agent", region_name=self.region)
        except Exception as e:  # noqa: BLE001 - an old botocore; the delete goes ahead
            logger.warning(f"Knowledge base ingestion not quiesced: {e}")
        else:
            quiesce_stack(self.cfn, scheduler, agent, stack_name)

        # The Textract Insights projects the stack's blueprint syncs created are
        # recorded in its configuration table, which answers only while the stack
        # stands, so they are read now and deleted once the stack is gone (#2978).
        from idp_sdk._core import textract_insights_cleanup as ti_cleanup

        ti_projects, ti_findings = ti_cleanup.read_owned_projects(
            self.cfn,
            lambda: boto3.client("dynamodb", region_name=self.region),
            stack_name,
        )
        for finding in ti_findings:
            logger.warning(finding)

        # The Bedrock Data Automation projects the syncs created are recorded the
        # same way, and are deleted by the same rules: only what the stack's
        # table records, never by name prefix alone (#3058).
        from idp_sdk._core import bda_cleanup

        bda_projects, bda_findings = bda_cleanup.read_owned_projects(
            self.cfn,
            lambda: boto3.client("dynamodb", region_name=self.region),
            stack_name,
        )
        for finding in bda_findings:
            logger.warning(finding)

        # The stack's functions, read now because the stack's resource list is
        # the record of which network interfaces are its own: Lambda releases a
        # VPC function's interface after the delete, with a role the delete has
        # already removed, and the interface is then left behind (#3071). A
        # stack outside a VPC has none, and a delete not waited for does not use
        # them, so nothing is read for either.
        functions: List[str] = []
        function_findings: List[str] = []
        if wait and in_vpc is not False:
            from idp_sdk._core import lambda_enis

            functions, function_findings = lambda_enis.stack_functions(
                self.cfn, stack_id
            )
            for finding in function_findings:
                logger.warning(finding)

        # Delete stack
        try:
            self.cfn.delete_stack(StackName=stack_name)
            logger.info(f"Stack deletion initiated: {stack_name}")

            result = {
                "stack_name": stack_name,
                "stack_id": stack_id,
                "operation": "DELETE",
                "status": "INITIATED",
            }

            if wait:
                result = self._wait_for_deletion(stack_name)
                # Ensure stack_id is preserved after wait
                result["stack_id"] = stack_id

                # Clean up additional stack-specific resources after stack deletion completes
                logger.info("Cleaning up additional stack-specific resources...")
                # The stack ID, not the name: once the stack is DELETE_COMPLETE
                # CloudFormation answers for it only by ID, and the cleanup reads
                # the deleted stack's resource list to establish what it owned.
                self._cleanup_additional_resources(stack_id)
                notes = self.take_delete_notes()
                if notes:
                    result.setdefault("warnings", []).extend(notes)

                self._delete_owned_bda_projects(
                    stack_name, bda_projects, result.get("status")
                )
                if ti_projects and result.get("status") == "DELETE_COMPLETE":
                    try:
                        # The client the blueprint sync uses: adaptive retries for
                        # these tightly rate-limited operations, and a clear error
                        # from a botocore that lacks them.
                        from idp_common.blueprints.textract_insights import (
                            textract_client,
                        )

                        textract = textract_client(region=self.region)
                    except Exception as e:  # noqa: BLE001 - the stack is deleted
                        logger.warning(
                            f"Textract Insights cleanup skipped ({e}), so the "
                            f"{len(ti_projects)} project(s) of {stack_name} and "
                            "their blueprints are left in place: "
                            + ", ".join(p.name for p in ti_projects)
                        )
                    else:
                        ti_cleanup.delete_owned_projects(
                            textract, stack_name, ti_projects
                        )
                elif ti_projects:
                    # A failed delete may already have removed the table that
                    # records them, so name them now or the record is lost.
                    logger.warning(
                        f"The delete ended {result.get('status')}, so the "
                        f"{len(ti_projects)} Amazon Textract Insights project(s) of "
                        f"{stack_name} and their blueprints are left in place: "
                        + ", ".join(p.name for p in ti_projects)
                    )
                # Last: it can wait up to lambda_enis.DEFAULT_WAIT_SECONDS, and the
                # cleanups above take seconds.
                result["eni_release"] = {
                    "functions": functions,
                    "complete": result.get("status") == "DELETE_COMPLETE",
                    "status": result.get("status"),
                    "findings": function_findings,
                }
                if not defer_eni_release:
                    self.release_lambda_enis(stack_name, result)
            else:
                if in_vpc is not False:
                    logger.warning(
                        "Not waiting for the delete, so the network interfaces "
                        f"Lambda releases after it for {stack_name}'s functions "
                        "may be left behind in the VPC; see 'Network interfaces "
                        "after a delete' in docs/deployment-private-network.md"
                    )
                if bda_projects:
                    logger.warning(
                        f"Not waiting for the delete, so the {len(bda_projects)} "
                        f"Bedrock Data Automation project(s) of {stack_name} and "
                        "their blueprints are left in place: "
                        + ", ".join(p.name for p in bda_projects)
                    )
                if ti_projects:
                    logger.warning(
                        f"Not waiting for the delete, so the {len(ti_projects)} "
                        f"Amazon Textract Insights project(s) of {stack_name} and "
                        "their blueprints are left in place: "
                        + ", ".join(p.name for p in ti_projects)
                    )

            return result

        except Exception as e:
            logger.error(f"Error deleting stack: {e}")
            raise

    def release_lambda_enis(self, stack_name: str, result: Dict) -> None:
        """Delete the network interfaces Lambda left behind for the functions
        :meth:`delete_stack` recorded in ``result["eni_release"]``.

        After a complete delete it waits for those still attached to come free
        (lambda_enis.DEFAULT_WAIT_SECONDS at most, and only while one of them is
        still there); after a failed one it makes one pass, because functions the
        stack still holds keep theirs. Findings go to ``result["warnings"]``.
        Runs once per result. Never raises: the stack delete is done either way.
        """
        record = result.pop("eni_release", None) or {}
        functions = record.get("functions") or []
        # What the function list may lack (a nested stack or event history that
        # could not be read) belongs with the sweep's own findings.
        warnings = list(record.get("findings") or [])
        if warnings:
            result.setdefault("warnings", []).extend(warnings)
        if not functions:
            return
        from idp_sdk._core import lambda_enis

        try:
            ec2 = boto3.client("ec2", region_name=self.region)
        except Exception as e:  # noqa: BLE001 - the stack is deleted
            finding = f"Lambda network interfaces not checked: {e}"
            logger.warning(finding)
            result.setdefault("warnings", []).append(finding)
            return
        complete = bool(record.get("complete"))
        findings = lambda_enis.release_stack_enis(
            ec2,
            stack_name,
            functions,
            wait_seconds=lambda_enis.DEFAULT_WAIT_SECONDS if complete else 0,
            held_by_stack=None if complete else str(record.get("status") or "failed"),
        )
        if findings:
            result.setdefault("warnings", []).extend(findings)

    def _delete_owned_bda_projects(
        self, stack_name: str, projects: List[Any], status: Optional[str]
    ) -> None:
        """Delete the BDA projects ``projects`` names, and their blueprints, once
        the stack is ``DELETE_COMPLETE``; otherwise name them. Never raises."""
        if not projects:
            return
        names = ", ".join(p.name for p in projects)
        if status != "DELETE_COMPLETE":
            # A failed delete may already have removed the table that records
            # them, so name them now or the record is lost.
            logger.warning(
                f"The delete ended {status}, so the {len(projects)} Bedrock Data "
                f"Automation project(s) of {stack_name} and their blueprints are "
                f"left in place: {names}"
            )
            return
        from idp_sdk._core import bda_cleanup

        try:
            from botocore.config import Config

            # Adaptive retries stated here rather than inherited from the
            # environment: a throttle while the account's projects are read
            # means no blueprint is deleted at all.
            bda = boto3.client(
                "bedrock-data-automation",
                region_name=self.region,
                config=Config(retries={"mode": "adaptive", "max_attempts": 10}),
            )
        except Exception as e:  # noqa: BLE001 - the stack is deleted
            logger.warning(
                f"Bedrock Data Automation cleanup skipped ({e}), so the "
                f"{len(projects)} project(s) of {stack_name} and their blueprints "
                f"are left in place: {names}"
            )
            return
        bda_cleanup.delete_owned_projects(bda, stack_name, projects)

    def _get_stack_buckets(self, stack_name: str) -> List[Dict]:
        """
        Get S3 buckets from stack

        Args:
            stack_name: Stack name

        Returns:
            List of bucket information dictionaries
        """
        buckets = []

        try:
            # Get stack resources
            paginator = self.cfn.get_paginator("list_stack_resources")
            pages = paginator.paginate(StackName=stack_name)

            for page in pages:
                for resource in page.get("StackResourceSummaries", []):
                    if resource.get("ResourceType") == "AWS::S3::Bucket":
                        bucket_name = resource.get("PhysicalResourceId")
                        if bucket_name:
                            buckets.append(
                                {
                                    "logical_id": resource.get("LogicalResourceId"),
                                    "bucket_name": bucket_name,
                                }
                            )

            return buckets

        except Exception as e:
            logger.error(f"Error getting stack buckets: {e}")
            return []

    def _empty_buckets(self, bucket_info: List[Dict]) -> None:
        """
        Empty S3 buckets

        Args:
            bucket_info: List of bucket information dictionaries
        """
        s3 = boto3.resource("s3", region_name=self.region)

        for bucket_dict in bucket_info:
            bucket_name = bucket_dict["bucket_name"]
            logical_id = bucket_dict["logical_id"]

            try:
                logger.info(f"Emptying bucket {logical_id}: {bucket_name}")
                bucket = s3.Bucket(bucket_name)  # type: ignore

                # Delete all objects and versions
                bucket.object_versions.all().delete()  # type: ignore
                logger.info(f"Emptied bucket: {bucket_name}")

            except Exception as e:
                # Handle missing buckets gracefully - if bucket doesn't exist, it's already "empty"
                if "NoSuchBucket" in str(e):
                    logger.warning(
                        f"Bucket {bucket_name} does not exist, skipping empty operation"
                    )
                    continue

                logger.error(f"Error emptying bucket {bucket_name}: {e}")
                raise Exception(
                    f"Failed to empty bucket {bucket_name}. You may need to empty it manually."
                )

    def _wait_for_deletion(self, stack_name: str) -> Dict:
        """
        Wait for stack deletion to complete

        Args:
            stack_name: Stack name

        Returns:
            Dictionary with final status
        """
        logger.info("Waiting for DELETE to complete...")

        while True:
            try:
                response = self.cfn.describe_stacks(StackName=stack_name)
                stacks = response.get("Stacks", [])

                if not stacks:
                    # Stack no longer exists - deletion complete
                    return {
                        "stack_name": stack_name,
                        "operation": "DELETE",
                        "status": "DELETE_COMPLETE",
                        "success": True,
                    }

                stack = stacks[0]
                status = stack.get("StackStatus", "")
                logger.info(f"DELETE status: {status}")

                if status == "DELETE_FAILED":
                    return {
                        "stack_name": stack_name,
                        "operation": "DELETE",
                        "status": status,
                        "success": False,
                        "error": self._get_stack_failure_reason(stack_name),
                    }

                # Wait before next check
                time.sleep(10)

            except self.cfn.exceptions.ClientError as e:
                if "does not exist" in str(e):
                    # Stack deleted successfully
                    return {
                        "stack_name": stack_name,
                        "operation": "DELETE",
                        "status": "DELETE_COMPLETE",
                        "success": True,
                    }
                raise

    def get_bucket_info(self, stack_name: str) -> List[Dict]:
        """
        Get information about S3 buckets in stack

        Args:
            stack_name: Stack name

        Returns:
            List of bucket information with object counts and sizes
        """
        buckets = self._get_stack_buckets(stack_name)
        s3 = boto3.client("s3", region_name=self.region)

        for bucket_dict in buckets:
            bucket_name = bucket_dict["bucket_name"]

            try:
                # Get bucket statistics
                response = s3.list_objects_v2(Bucket=bucket_name)
                objects = response.get("Contents", [])

                bucket_dict["object_count"] = len(objects)
                bucket_dict["total_size"] = sum(obj.get("Size", 0) for obj in objects)

                # Convert size to human-readable format
                size_mb = bucket_dict["total_size"] / (1024 * 1024)
                bucket_dict["size_display"] = f"{size_mb:.2f} MB"

            except Exception as e:
                logger.warning(f"Could not get stats for {bucket_name}: {e}")
                bucket_dict["object_count"] = 0
                bucket_dict["total_size"] = 0
                bucket_dict["size_display"] = "Unknown"

        return buckets

    def get_retained_resources_after_deletion(
        self, stack_name: str, include_nested: bool = True
    ) -> Dict:
        """
        Get resources that CloudFormation didn't delete

        Queries stack after deletion attempt to find resources
        with status DELETE_SKIPPED or still existing.

        Args:
            stack_name: Stack name
            include_nested: Include nested stack resources

        Returns:
            Dictionary with categorized retained resources
        """
        retained_resources = {
            "dynamodb_tables": [],
            "log_groups": [],
            "s3_buckets": [],
            "other": [],
        }

        # Get all stacks to check (main + nested)
        stacks_to_check = [stack_name]

        if include_nested:
            nested_stacks = self._get_nested_stacks(stack_name)
            stacks_to_check.extend(nested_stacks)

        for stack in stacks_to_check:
            try:
                # Query resources for this stack
                paginator = self.cfn.get_paginator("list_stack_resources")
                pages = paginator.paginate(StackName=stack)

                for page in pages:
                    for resource in page.get("StackResourceSummaries", []):
                        status = resource.get("ResourceStatus")
                        resource_type = resource.get("ResourceType")
                        physical_id = resource.get("PhysicalResourceId")

                        # Special handling for log groups - CF may mark DELETE_COMPLETE but they still exist
                        if resource_type == "AWS::Logs::LogGroup":
                            if physical_id and self._log_group_exists(physical_id):
                                resource_info = {
                                    "logical_id": resource.get("LogicalResourceId"),
                                    "physical_id": physical_id,
                                    "type": resource_type,
                                    "status": "EXISTS",  # Override CF status
                                    "status_reason": "Verified to exist in CloudWatch",
                                    "stack": stack,
                                }
                                retained_resources["log_groups"].append(resource_info)
                        # For other resources, use CF status
                        elif status not in ["DELETE_COMPLETE", "DELETE_IN_PROGRESS"]:
                            # A retained role someone has deleted since is not
                            # left over, whatever CloudFormation recorded.
                            if (
                                resource_type == "AWS::IAM::Role"
                                and physical_id
                                and not self._role_exists(physical_id)
                            ):
                                continue
                            resource_info = {
                                "logical_id": resource.get("LogicalResourceId"),
                                "physical_id": physical_id,
                                "type": resource_type,
                                "status": status,
                                "status_reason": resource.get(
                                    "ResourceStatusReason", ""
                                ),
                                "stack": stack,
                            }

                            # Categorize by type
                            if resource_type == "AWS::DynamoDB::Table":
                                retained_resources["dynamodb_tables"].append(
                                    resource_info
                                )
                            elif resource_type == "AWS::S3::Bucket":
                                retained_resources["s3_buckets"].append(resource_info)
                            else:
                                retained_resources["other"].append(resource_info)

            except self.cfn.exceptions.ClientError as e:
                # Stack might not exist anymore - that's ok
                if "does not exist" not in str(e):
                    logger.warning(f"Error checking resources for {stack}: {e}")

        return retained_resources

    def _get_nested_stacks(self, stack_name: str) -> List[str]:
        """
        Recursively find all nested stacks

        Args:
            stack_name: Parent stack name

        Returns:
            List of nested stack names
        """
        nested_stacks = []

        try:
            paginator = self.cfn.get_paginator("list_stack_resources")
            pages = paginator.paginate(StackName=stack_name)

            for page in pages:
                for resource in page.get("StackResourceSummaries", []):
                    if resource.get("ResourceType") == "AWS::CloudFormation::Stack":
                        nested_name = resource.get("PhysicalResourceId")
                        if nested_name:
                            nested_stacks.append(nested_name)
                            # Recursively get nested stacks of nested stacks
                            nested_stacks.extend(self._get_nested_stacks(nested_name))

        except Exception as e:
            logger.warning(f"Error getting nested stacks for {stack_name}: {e}")

        return nested_stacks

    def _role_exists(self, role_name: str) -> bool:
        """Whether IAM role ``role_name`` exists. Only IAM's ``NoSuchEntity``
        is an answer of no: a role that cannot be read is reported as left over,
        which is the safe side."""
        try:
            boto3.client("iam", region_name=self.region).get_role(RoleName=role_name)
        except Exception as e:  # noqa: BLE001 - classified below
            code = ((getattr(e, "response", None) or {}).get("Error") or {}).get("Code")
            return code != "NoSuchEntity"
        return True

    def _log_group_exists(self, log_group_name: str) -> bool:
        """
        Check if log group actually exists in CloudWatch

        Args:
            log_group_name: Log group name to check

        Returns:
            True if log group exists, False otherwise
        """
        logs = boto3.client("logs", region_name=self.region)

        try:
            response = logs.describe_log_groups(
                logGroupNamePrefix=log_group_name, limit=1
            )
            # Check if exact match exists
            for group in response.get("logGroups", []):
                if group["logGroupName"] == log_group_name:
                    return True
            return False
        except Exception as e:
            logger.warning(f"Error checking log group {log_group_name}: {e}")
            return False

    def _get_stack_cloudfront_distributions(self, stack_name: str) -> List[Dict]:
        """
        Get CloudFront distributions from stack resources

        Args:
            stack_name: Stack name

        Returns:
            List of CloudFront distribution information
        """
        distributions = []

        try:
            paginator = self.cfn.get_paginator("list_stack_resources")
            pages = paginator.paginate(StackName=stack_name)

            for page in pages:
                for resource in page.get("StackResourceSummaries", []):
                    if resource.get("ResourceType") == "AWS::CloudFront::Distribution":
                        dist_id = resource.get("PhysicalResourceId")
                        if dist_id:
                            distributions.append(
                                {
                                    "logical_id": resource.get("LogicalResourceId"),
                                    "distribution_id": dist_id,
                                    "status": resource.get("ResourceStatus"),
                                }
                            )

            return distributions

        except self.cfn.exceptions.ClientError as e:
            if "does not exist" in str(e):
                # Stack deleted - distributions should be gone
                return []
            logger.warning(f"Error getting CloudFront distributions: {e}")
            return []

    def _verify_cloudfront_distributions_deleted(
        self, stack_name: str, max_wait_seconds: int = 300
    ) -> None:
        """
        Verify CloudFront distributions are deleted before proceeding with S3 deletion

        This prevents orphaned CloudFront distributions pointing to deleted S3 origins.

        Args:
            stack_name: Stack name
            max_wait_seconds: Maximum time to wait for distributions to be deleted

        Raises:
            Exception: If distributions still exist after max wait time
        """
        # Get CloudFront distributions from stack
        distributions = self._get_stack_cloudfront_distributions(stack_name)

        if not distributions:
            logger.info("No CloudFront distributions found in stack")
            return

        logger.info(
            f"Verifying {len(distributions)} CloudFront distribution(s) are deleted..."
        )

        cloudfront = boto3.client("cloudfront")
        start_time = time.time()

        for dist_info in distributions:
            dist_id = dist_info["distribution_id"]
            logical_id = dist_info["logical_id"]

            # Check if distribution still exists
            while True:
                try:
                    response = cloudfront.get_distribution(Id=dist_id)
                    dist_config = response.get("Distribution", {})
                    status = dist_config.get("Status", "")
                    enabled = dist_config.get("DistributionConfig", {}).get(
                        "Enabled", False
                    )

                    elapsed = time.time() - start_time

                    if elapsed > max_wait_seconds:
                        raise Exception(
                            f"CloudFront distribution {logical_id} ({dist_id}) still exists after {max_wait_seconds}s. "
                            f"Status: {status}, Enabled: {enabled}. "
                            f"Cannot proceed with S3 bucket deletion to prevent orphaned distributions. "
                            f"Please disable/delete the distribution manually and retry."
                        )

                    # Distribution still exists - wait for it to be deleted
                    logger.info(
                        f"  Waiting for {logical_id} ({dist_id}) to be deleted... "
                        f"Status: {status}, Enabled: {enabled} ({int(elapsed)}s elapsed)"
                    )
                    time.sleep(10)

                except cloudfront.exceptions.NoSuchDistribution:
                    # Distribution deleted - good to proceed
                    logger.info(
                        f"CloudFront distribution {logical_id} ({dist_id}) is deleted"
                    )
                    break
                except Exception as e:
                    if "NoSuchDistribution" in str(e):
                        # Distribution deleted
                        logger.info(
                            f"CloudFront distribution {logical_id} ({dist_id}) is deleted"
                        )
                        break
                    else:
                        raise

    def _excluding_other_live_stacks(
        self, candidates: List[str], stack_name: str
    ) -> List[str]:
        """Remove log groups that belong to a different, still-live stack.

        The teardown prefixes are intentionally broad, so a stack named ``IDP``
        matches ``IDP-DEV``'s groups. This asks CloudFormation which other stacks
        currently exist and drops any candidate whose name is claimed by one of
        them, keyed on the longest matching spelling of a stack's name so the more
        specific owner always wins; for an extension installed beside this stack
        the spellings include the ``<stack>-<FeatureId>`` its functions are named
        after.

        Fails **safe**: if the stacks cannot be listed, every candidate is
        dropped. Skipping cleanup leaves orphaned log groups, which costs money;
        guessing wrong deletes another live deployment's history, which cannot be
        undone.
        """
        if not candidates:
            return candidates

        try:
            others = set()
            paginator = self.cfn.get_paginator("list_stacks")
            for page in paginator.paginate(
                StackStatusFilter=[
                    "CREATE_COMPLETE",
                    "CREATE_IN_PROGRESS",
                    "UPDATE_COMPLETE",
                    "UPDATE_IN_PROGRESS",
                    "UPDATE_ROLLBACK_COMPLETE",
                    "ROLLBACK_COMPLETE",
                    "IMPORT_COMPLETE",
                ]
            ):
                for summary in page.get("StackSummaries", []):
                    name = summary.get("StackName")
                    # A nested stack's name begins "<parent>-", and its groups
                    # are ours to clean, so only consider root stacks.
                    if name and name != stack_name and not summary.get("ParentId"):
                        others.add(name)
        except Exception as e:
            logger.warning(
                f"Could not list stacks to check log-group ownership ({e}); "
                f"skipping auto-created log-group cleanup rather than risk "
                f"deleting another stack's logs"
            )
            return []

        # The names each stack's log groups are spelled after: its own name, and for
        # an extension installed beside this stack (`<stack>-feature-<FeatureId>`)
        # also `<stack>-<FeatureId>`, which an extension names a function after
        # (the Test Set Generator's `<MainStackName>-<FeatureId>-runtime-manager`).
        extension_prefix = f"{stack_name}-feature-"
        spellings = {stack_name: stack_name}
        for name in others:
            spellings[name] = name
            if name.startswith(extension_prefix):
                feature_id = name[len(extension_prefix) :]
                if feature_id:
                    spellings.setdefault(f"{stack_name}-{feature_id}", name)

        def owner_is_another_stack(log_group_name: str) -> bool:
            # Longest match wins: for group "/aws/lambda/IDP-DEV-Fn-abc" with
            # stacks {IDP, IDP-DEV}, "IDP-DEV" is the owner, not us.
            best, owner = "", stack_name
            for spelling, candidate_owner in spellings.items():
                for prefix in (
                    f"/aws/lambda/{spelling}-",
                    f"/{spelling}-",
                    # A group a stack names `/<StackName>/...`, as an extension
                    # stack names its own (`/<Main>-feature-<id>/lambda/<Fn>`).
                    f"/{spelling}/",
                    f"/aws/codebuild/{spelling}-",
                    f"/aws-glue/crawlers-role/{spelling}-",
                    f"{spelling}-",
                ):
                    if log_group_name.startswith(prefix) and len(spelling) > len(best):
                        best, owner = spelling, candidate_owner
            return bool(best) and owner != stack_name

        kept, skipped = [], []
        for log_group_name in candidates:
            (skipped if owner_is_another_stack(log_group_name) else kept).append(
                log_group_name
            )

        if skipped:
            logger.info(
                f"Skipping {len(skipped)} log group(s) owned by another live "
                f"stack: {sorted(skipped)[:5]}"
            )
        return kept

    def _discover_auto_created_log_groups(self, stack_name: str) -> List[str]:
        """
        Discover auto-created log groups that match stack name patterns

        These are log groups created automatically by AWS services (Lambda, CodeBuild,
        Glue Crawlers, etc.) that are not tracked by CloudFormation.

        Args:
            stack_name: Stack name to match patterns against

        Returns:
            List of log group names matching stack patterns
        """
        logs = boto3.client("logs", region_name=self.region)
        discovered_log_groups = []

        # Define patterns to match - these are auto-created by AWS services
        # Use exact prefixes to avoid inadvertent matches to longer stack names
        # (e.g., "idp1" should not match "idp10")
        patterns_to_check = [
            # ONE generic prefix covers every Lambda-auto-created group belonging
            # to this stack or any of its nested stacks, because CloudFormation
            # always generates a function name of the form
            # `<stack-or-nested-stack-name>-<LogicalId>-<hash>` and every nested
            # stack's own name begins `<parent>-`.
            #
            # This deliberately replaces the per-function and per-nested-stack
            # prefixes that used to be listed here. They were fragile in a way
            # that FAILED SILENTLY: CloudFormation truncates the name to Lambda's
            # 64-char cap, and a zero-match prefix is indistinguishable from
            # "no orphans to clean". Worked backwards from a real observed group,
            # `/aws/lambda/IDP1-FeaturePlatformStack-CheckFeatureEntitlementF-32Q2qRNU35FU`:
            # the logical id kept 24 chars and the hash 12, leaving ~26 for the
            # stack-name segment — and `IDP1-FeaturePlatformStack-` is exactly 26.
            # It matched only because that parent stack name is 4 characters. At
            # `IDP-DEV` the same prefix matches nothing and all 9 groups leak.
            #
            # The `-` immediately after {stack_name} is what keeps `IDP1` from
            # matching a sibling `IDP10-...` stack's groups.
            f"/aws/lambda/{stack_name}-",
            # Nested-stack log groups that use the `/<nested-stack-name>/lambda/...`
            # convention rather than Lambda's default. PATTERN1STACK/PATTERN2STACK
            # were removed: those logical ids no longer exist (the pattern stacks
            # were unified into PATTERNSTACK), so they were dead prefixes of
            # exactly the kind described above.
            f"/{stack_name}-PATTERNSTACK-",
            f"/{stack_name}-APIRESOLVERSTACK-",
            f"/{stack_name}-FeaturePlatformStack-",
            # CodeBuild projects - pattern requires hyphen after stack name
            f"/aws/codebuild/{stack_name}-PATTERNSTACK",
            f"/aws/codebuild/{stack_name}-webui-build",  # Main stack webui build
            # Glue crawlers - pattern requires hyphen after stack name
            f"/aws-glue/crawlers-role/{stack_name}-DocumentSectionsCrawlerRole",
        ]

        # Also check for explicit log group names (these may or may not be in CFN)
        # These are exact prefixes with hyphens to prevent matching longer stack names
        explicit_patterns = [
            f"{stack_name}-GetDomainLambdaLogGroup-",
            f"{stack_name}-StacknameCheckFunctionLogGroup-",
            f"{stack_name}-ConfigurationCopyFunctionLogGroup-",
            f"{stack_name}-UpdateSettingsFunctionLogGroup-",
        ]

        try:
            # Use paginator to handle large numbers of log groups
            paginator = logs.get_paginator("describe_log_groups")

            # Track matches found per pattern for debugging
            pattern_match_count = {}

            # Check each pattern
            for pattern in patterns_to_check:
                try:
                    matches_for_pattern = 0
                    page_iterator = paginator.paginate(logGroupNamePrefix=pattern)

                    for page in page_iterator:
                        for log_group in page.get("logGroups", []):
                            log_group_name = log_group["logGroupName"]

                            # Additional validation: ensure we don't match longer stack names
                            # The pattern already includes a hyphen, so this should be safe
                            # But we double-check by ensuring the log group starts with exactly our pattern
                            if log_group_name.startswith(pattern):
                                if log_group_name not in discovered_log_groups:
                                    discovered_log_groups.append(log_group_name)
                                    matches_for_pattern += 1
                                    logger.debug(
                                        f"Discovered auto-created log group: {log_group_name}"
                                    )

                    pattern_match_count[pattern] = matches_for_pattern

                except Exception as e:
                    logger.warning(f"Error checking pattern {pattern}: {e}")
                    continue

            # Check explicit patterns
            for pattern in explicit_patterns:
                try:
                    matches_for_pattern = 0
                    response = logs.describe_log_groups(
                        logGroupNamePrefix=pattern,
                        limit=50,  # Should be enough for exact matches
                    )

                    for log_group in response.get("logGroups", []):
                        log_group_name = log_group["logGroupName"]
                        # Verify exact prefix match to avoid matching longer stack names
                        if log_group_name.startswith(pattern):
                            if log_group_name not in discovered_log_groups:
                                discovered_log_groups.append(log_group_name)
                                matches_for_pattern += 1
                                logger.debug(
                                    f"Discovered explicit log group: {log_group_name}"
                                )

                    pattern_match_count[pattern] = matches_for_pattern

                except Exception as e:
                    logger.warning(f"Error checking explicit pattern {pattern}: {e}")
                    continue

            # Drop anything that belongs to a DIFFERENT live stack.
            #
            # The prefixes above are deliberately broad — `/aws/lambda/{stack}-`
            # has to be, because CloudFormation truncates generated names and a
            # narrower prefix silently matches nothing. But broad means a stack
            # named `IDP` matches `IDP-DEV`'s and `IDP-PROD`'s groups too: the
            # trailing hyphen only protects against `IDP1` vs `IDP10`, not
            # against a sibling whose name genuinely extends this one with a
            # hyphen. Deleting another live deployment's log history is not
            # recoverable, so exclude it explicitly rather than relying on
            # prefix shape.
            discovered_log_groups = self._excluding_other_live_stacks(
                discovered_log_groups, stack_name
            )

            # Log summary with pattern match counts
            if discovered_log_groups:
                logger.info(
                    f"Discovered {len(discovered_log_groups)} auto-created log groups for stack {stack_name}"
                )
                logger.debug(f"Pattern match counts: {pattern_match_count}")
            else:
                logger.info(f"No auto-created log groups found for stack {stack_name}")
                logger.debug(
                    f"Checked {len(patterns_to_check) + len(explicit_patterns)} patterns"
                )

            return discovered_log_groups

        except Exception as e:
            logger.error(f"Error discovering auto-created log groups: {e}")
            return []

    def cleanup_retained_resources(self, stack_identifier: str) -> Dict:
        """
        Delete resources that CloudFormation retained

        Args:
            stack_identifier: Stack name or stack ID (use ID for deleted stacks)

        Returns:
            Cleanup summary with deleted resources and errors
        """
        logger.info("Analyzing retained resources...")

        # Get resources that weren't deleted by CloudFormation
        retained = self.get_retained_resources_after_deletion(stack_identifier)

        # Always clean up additional stack-specific resources
        self._cleanup_additional_resources(stack_identifier)
        # A retained role that cleanup deleted is not left over (#2964).
        retained["other"] = [
            r
            for r in retained["other"]
            if not (
                r.get("type") == "AWS::IAM::Role"
                and r.get("physical_id") in self._deleted_retained_roles
            )
        ]

        # Extract stack name from identifier (handle both stack name and stack ARN/ID)
        # Stack ARN format: arn:aws:cloudformation:region:account:stack/stack-name/guid
        stack_name = stack_identifier
        if stack_identifier.startswith("arn:"):
            try:
                # Extract stack name from ARN
                stack_name = stack_identifier.split("/")[1]
            except IndexError:
                logger.warning(
                    f"Could not extract stack name from ARN: {stack_identifier}"
                )

        # Discover auto-created log groups that CloudFormation doesn't track
        logger.info("Discovering auto-created log groups...")
        auto_created_log_groups = self._discover_auto_created_log_groups(stack_name)

        # Merge auto-created log groups with CloudFormation-tracked ones
        # Use a set to avoid duplicates
        cfn_log_group_names = {lg["physical_id"] for lg in retained["log_groups"]}

        for log_group_name in auto_created_log_groups:
            if log_group_name not in cfn_log_group_names:
                # Add to retained log groups list
                retained["log_groups"].append(
                    {
                        "logical_id": "Auto-created",
                        "physical_id": log_group_name,
                        "type": "AWS::Logs::LogGroup",
                        "status": "AUTO_CREATED",
                        "status_reason": "Auto-created by AWS service",
                        "stack": stack_name,
                    }
                )

        # Count resources (including newly discovered log groups)
        total = (
            len(retained["dynamodb_tables"])
            + len(retained["log_groups"])
            + len(retained["s3_buckets"])
        )

        # KMS keys are not deleted here: a key can only be scheduled for
        # deletion, and anything it encrypted that survives this cleanup (a
        # bucket that failed to delete, an object copied elsewhere) would become
        # unreadable. They are reported so the caller can say how to do it.
        kms_keys = [
            r["physical_id"]
            for r in retained["other"]
            if r.get("type") == "AWS::KMS::Key" and r.get("physical_id")
        ]

        if total == 0:
            logger.info(
                "No retained resources found - CloudFormation deleted everything!"
            )
            return self._with_key_users(
                {"total_deleted": 0, "errors": [], "kms_keys_retained": kms_keys},
                stack_name,
                retained,
            )

        logger.info(
            f"Found {total} retained resources: "
            f"DynamoDB={len(retained['dynamodb_tables'])}, "
            f"Logs={len(retained['log_groups'])}, "
            f"S3={len(retained['s3_buckets'])}"
        )

        if retained["other"]:
            logger.warning(
                f"  Other ({len(retained['other'])}): some resources cannot be auto-deleted"
            )

        results = {
            "dynamodb_deleted": [],
            "logs_deleted": [],
            "buckets_deleted": [],
            "errors": [],
            "kms_keys_retained": kms_keys,
        }

        # Phase 1: DynamoDB
        for table in retained["dynamodb_tables"]:
            try:
                self._delete_dynamodb_table(table["physical_id"])
                results["dynamodb_deleted"].append(table["physical_id"])
                logger.info(f"Deleted DynamoDB table: {table['physical_id']}")
            except Exception as e:
                results["errors"].append(
                    {
                        "resource": table["physical_id"],
                        "type": "DynamoDB",
                        "error": str(e),
                    }
                )

        # Phase 2: Log Groups
        for log_group in retained["log_groups"]:
            try:
                self._delete_log_group(log_group["physical_id"])
                results["logs_deleted"].append(log_group["physical_id"])
                logger.info(f"Deleted log group: {log_group['physical_id']}")
            except Exception as e:
                results["errors"].append(
                    {
                        "resource": log_group["physical_id"],
                        "type": "LogGroup",
                        "error": str(e),
                    }
                )

        # Phase 3: Verify CloudFront distributions are deleted before S3 buckets
        if retained["s3_buckets"]:
            logger.info("Verifying CloudFront distributions are deleted...")
            try:
                self._verify_cloudfront_distributions_deleted(stack_name)
                logger.info("CloudFront distributions verified as deleted")
            except Exception as e:
                error_msg = str(e)
                logger.error(f"CloudFront verification failed: {error_msg}")
                results["errors"].append(
                    {
                        "resource": "CloudFront Distribution",
                        "type": "CloudFront",
                        "error": error_msg,
                    }
                )
                # Do not proceed with S3 deletion if CloudFront still exists
                logger.warning(
                    "Skipping S3 bucket deletion to prevent orphaned CloudFront distributions"
                )
                return self._with_key_users(results, stack_name, retained)

        # Phase 4: S3 Buckets (LoggingBucket last)
        if retained["s3_buckets"]:
            # Separate LoggingBucket from others
            logging_bucket = None
            regular_buckets = []

            for bucket in retained["s3_buckets"]:
                if "logging" in bucket["logical_id"].lower():
                    logging_bucket = bucket
                else:
                    regular_buckets.append(bucket)

            # Delete regular buckets first, then logging bucket
            all_buckets = regular_buckets + ([logging_bucket] if logging_bucket else [])

            for bucket in all_buckets:
                try:
                    self._empty_and_delete_bucket(bucket["physical_id"])
                    results["buckets_deleted"].append(bucket["physical_id"])
                    logger.info(f"Deleted S3 bucket: {bucket['physical_id']}")
                except Exception as e:
                    results["errors"].append(
                        {
                            "resource": bucket["physical_id"],
                            "type": "S3Bucket",
                            "error": str(e),
                        }
                    )

        return self._with_key_users(results, stack_name, retained)

    def _with_key_users(
        self, results: Dict, stack_name: str, retained: Dict[str, List[Dict]]
    ) -> Dict:
        """Add ``kms_key_users`` to a cleanup's ``results``: for each retained
        key, the tables and buckets that are still encrypted with it after the
        cleanup, and what could not be checked (``retained_key_users``).

        The caller prints the command that schedules a key's deletion only for a
        key nothing still uses, because scheduling it makes each of them
        unreadable: the nested ``FeaturePlatformStack``'s retained
        ``InstalledFeaturesTable`` was left encrypted with a key scheduled that
        way, and AWS reports such a table as inaccessible."""
        keys = results.get("kms_keys_retained") or []
        if keys:
            results["kms_key_users"] = self.retained_key_users(
                keys, stack_name, retained
            )
        return results

    def retained_key_users(
        self,
        key_ids: List[str],
        stack_name: str,
        retained: Optional[Dict[str, List[Dict]]] = None,
    ) -> Dict[str, Dict[str, List[str]]]:
        """What still uses each of ``key_ids`` (:func:`retained_key_users.key_users`),
        with the deployment's retained tables and buckets in ``retained`` as
        candidates besides those named ``<stack_name>-...``."""
        from idp_sdk._core.retained_key_users import key_users

        retained = retained or {}
        return key_users(
            self.region,
            key_ids,
            stack_name,
            tables=[r.get("physical_id") for r in retained.get("dynamodb_tables", [])],
            buckets=[r.get("physical_id") for r in retained.get("s3_buckets", [])],
        )

    def retained_kms_keys(self, stack_identifier: str) -> Optional[Dict]:
        """The retained KMS keys of a deleted stack and what still uses each.

        For a delete that did not run the ``--force-delete-all`` cleanup, which
        reports the same in ``kms_key_users``. Reads the stack's and its nested
        stacks' resource lists, which CloudFormation keeps for a deleted stack
        addressed by its stack id. Returns ``None`` when there is no key to
        report or the lists could not be read, and never raises."""
        try:
            stack_name = stack_identifier
            if stack_identifier.startswith("arn:"):
                stack_name = stack_identifier.split("/")[1]
            keys: List[str] = []
            retained: Dict[str, List[Dict]] = {"dynamodb_tables": [], "s3_buckets": []}
            kinds = {
                "AWS::DynamoDB::Table": "dynamodb_tables",
                "AWS::S3::Bucket": "s3_buckets",
            }
            paginator = self.cfn.get_paginator("list_stack_resources")
            # Walked here rather than with _get_nested_stacks, which returns what
            # it read so far when a nested list fails: a nested stack left unread
            # could hold a table still using the key, so any failure is None.
            stacks = [stack_identifier]
            while stacks:
                stack = stacks.pop()
                for page in paginator.paginate(StackName=stack):
                    for r in page.get("StackResourceSummaries", []):
                        kind = r.get("ResourceType")
                        if kind == "AWS::CloudFormation::Stack":
                            if r.get("PhysicalResourceId"):
                                stacks.append(r["PhysicalResourceId"])
                            continue
                        if r.get("ResourceStatus") in (
                            "DELETE_COMPLETE",
                            "DELETE_IN_PROGRESS",
                        ) or not r.get("PhysicalResourceId"):
                            continue
                        if kind == "AWS::KMS::Key":
                            keys.append(r["PhysicalResourceId"])
                        elif kind in kinds:
                            retained[kinds[kind]].append(
                                {"physical_id": r["PhysicalResourceId"]}
                            )
            if not keys:
                return None
            return {
                "kms_keys_retained": keys,
                "kms_key_users": self.retained_key_users(keys, stack_name, retained),
            }
        except Exception as e:  # noqa: BLE001 - the caller prints the generic steps
            logger.warning(f"Retained KMS keys of {stack_identifier} not read: {e}")
            return None

    def _delete_dynamodb_table(self, table_name: str) -> None:
        """
        Delete a DynamoDB table

        Args:
            table_name: Table name to delete
        """
        dynamodb = boto3.client("dynamodb", region_name=self.region)

        try:
            # Disable point-in-time recovery if enabled
            try:
                dynamodb.update_continuous_backups(
                    TableName=table_name,
                    PointInTimeRecoverySpecification={
                        "PointInTimeRecoveryEnabled": False
                    },
                )
            except Exception:
                # May not have PITR enabled, continue
                pass

            # Delete the table
            dynamodb.delete_table(TableName=table_name)
            logger.info(f"Deleted DynamoDB table: {table_name}")

        except Exception as e:
            logger.error(f"Error deleting DynamoDB table {table_name}: {e}")
            raise

    def _delete_log_group(self, log_group_name: str) -> None:
        """
        Delete a CloudWatch Log Group

        Args:
            log_group_name: Log group name to delete
        """
        logs = boto3.client("logs", region_name=self.region)

        try:
            logs.delete_log_group(logGroupName=log_group_name)
            logger.info(f"Deleted log group: {log_group_name}")

        except Exception as e:
            logger.error(f"Error deleting log group {log_group_name}: {e}")
            raise

    def _empty_and_delete_bucket(self, bucket_name: str) -> None:
        """
        Empty and delete an S3 bucket

        Args:
            bucket_name: Bucket name to delete
        """
        s3 = boto3.resource("s3", region_name=self.region)

        try:
            bucket = s3.Bucket(bucket_name)  # type: ignore

            # Delete all objects and versions
            bucket.object_versions.all().delete()

            # Delete the bucket
            bucket.delete()
            logger.info(f"Deleted S3 bucket: {bucket_name}")

        except Exception as e:
            logger.error(f"Error deleting bucket {bucket_name}: {e}")
            raise

    def _owned_resource_ids(
        self, stack_identifier: str, resource_type: str
    ) -> Optional[List[str]]:
        """Physical ids of the resources of ``resource_type`` this stack created.

        Read from the stack's own resource list, which CloudFormation keeps for a
        deleted stack when it is addressed by stack ID. Returns ``None`` when the
        list cannot be read, which callers must treat as "ownership unknown" and
        not as "owns nothing that matters".
        """
        try:
            paginator = self.cfn.get_paginator("list_stack_resources")
            owned: List[str] = []
            for page in paginator.paginate(StackName=stack_identifier):
                for resource in page.get("StackResourceSummaries", []):
                    if resource.get("ResourceType") == resource_type and resource.get(
                        "PhysicalResourceId"
                    ):
                        owned.append(resource["PhysicalResourceId"])
            return owned
        except Exception as e:
            logger.info(
                f"Could not read the resources of {stack_identifier} to find its "
                f"{resource_type} resources ({e}); touching none. "
                "`idp-cli remove-deleted-stack-resources` sweeps orphaned CloudFront "
                "resources once the stack is DELETE_COMPLETE."
            )
            return None

    def _owned_response_headers_policy_ids(
        self, stack_identifier: str
    ) -> Optional[List[str]]:
        """Physical ids of the response headers policies this stack created."""
        return self._owned_resource_ids(
            stack_identifier, "AWS::CloudFront::ResponseHeadersPolicy"
        )

    def _disable_or_delete_own_distributions(self, stack_identifier: str) -> None:
        """Advance this stack's CloudFront distributions, and no other, toward deletion.

        CloudFront is global and a distribution's only link to its stack is the
        ``Web app cloudfront distribution <stack>`` comment, which carries the
        stack's *name*. Matching on it reached other deployments in two ways: any
        disabled IDP distribution in the account was deleted, whichever stack
        owned it, and a same-named stack in another Region had its live
        distribution disabled. Ownership is therefore read from this stack's
        resource list, as for its response headers policy (#1533); orphans of
        other stacks belong to ``idp-cli remove-deleted-stack-resources``, which
        confirms the owner is gone in every enabled Region first.

        A distribution has to be disabled and finish deploying (15-20 minutes)
        before it can be deleted, so a single pass can only move it one step:
        enabled -> disable it; disabled and deployed -> delete it; disabled and
        still in progress -> say to re-run. After a clean ``DELETE_COMPLETE``
        CloudFormation has already deleted it and there is nothing to do.
        """
        owned = self._owned_resource_ids(
            stack_identifier, "AWS::CloudFront::Distribution"
        )
        # None (unknown, already logged) and [] both mean touch nothing; neither
        # may fall back to matching on the comment.
        if not owned:
            return

        cloudfront_client = boto3.client("cloudfront", region_name=self.region)
        for distribution_id in owned:
            try:
                response = cloudfront_client.get_distribution(Id=distribution_id)
            except Exception as e:
                if "NoSuchDistribution" in str(e):
                    # CloudFormation already deleted it -- the normal case.
                    continue
                logger.warning(
                    f"Failed to read CloudFront distribution {distribution_id}: {e}"
                )
                continue

            etag = response["ETag"]
            distribution = response.get("Distribution", {})
            config = distribution.get("DistributionConfig", {})
            try:
                if config.get("Enabled", False):
                    logger.info(
                        f"Disabling distribution for future cleanup: {distribution_id}"
                    )
                    config["Enabled"] = False
                    cloudfront_client.update_distribution(
                        Id=distribution_id, DistributionConfig=config, IfMatch=etag
                    )
                elif distribution.get("Status") == "Deployed":
                    logger.info(f"Deleting disabled distribution: {distribution_id}")
                    cloudfront_client.delete_distribution(
                        Id=distribution_id, IfMatch=etag
                    )
                else:
                    logger.info(
                        f"CloudFront distribution {distribution_id} is disabled but "
                        "still deploying (15-20 minutes). Re-run this delete, or run "
                        "`idp-cli remove-deleted-stack-resources`, once it has."
                    )
            except Exception as e:
                logger.warning(
                    f"Failed to clean up CloudFront distribution {distribution_id}: {e}"
                )

    def _delete_own_retained_roles(self, stack_identifier: str) -> List[str]:
        """Delete the retained roles a deleted deployment no longer needs.

        The roles in :data:`DELETED_WITH_DEPLOYMENT` carry ``DeletionPolicy:
        Retain`` so that an update which removes their nested stack does not fail
        for a deployer that may not call ``iam:DeleteRole`` (#315), so
        CloudFormation skips them on every delete as well. Once the deployment is
        gone nothing assumes them (#2964). Ownership is read from the deleted
        stacks' own resource lists, by logical id and the ``DELETE_SKIPPED``
        status, never from a role name, and a role is deleted only when
        CloudFormation recorded it so. A refusal is logged and the delete still
        succeeds: the deployment itself is gone either way.

        Returns:
            The names of the roles deleted.
        """
        deleted: List[str] = []
        try:
            nested = {
                r.get("LogicalResourceId"): r.get("PhysicalResourceId")
                for page in self.cfn.get_paginator("list_stack_resources").paginate(
                    StackName=stack_identifier
                )
                for r in page.get("StackResourceSummaries", [])
                if r.get("ResourceType") == "AWS::CloudFormation::Stack"
            }
        except Exception as e:
            logger.warning(f"Could not list the stacks of {stack_identifier}: {e}")
            return deleted
        iam = boto3.client("iam", region_name=self.region)
        for stack_logical_id, role_logical_ids in DELETED_WITH_DEPLOYMENT.items():
            nested_id = nested.get(stack_logical_id)
            if not nested_id:
                continue
            try:
                roles = [
                    r.get("PhysicalResourceId")
                    for page in self.cfn.get_paginator("list_stack_resources").paginate(
                        StackName=nested_id
                    )
                    for r in page.get("StackResourceSummaries", [])
                    if r.get("LogicalResourceId") in role_logical_ids
                    and r.get("ResourceType") == "AWS::IAM::Role"
                    and r.get("ResourceStatus") == "DELETE_SKIPPED"
                    and r.get("PhysicalResourceId")
                ]
            except Exception as e:
                logger.warning(
                    f"Could not list the resources of {stack_logical_id}: {e}"
                )
                continue
            for role in roles:
                if _delete_role(iam, role):
                    deleted.append(role)
        return deleted

    def _settle_api_gateway_logging_role(self, stack_identifier: str) -> None:
        """Keep, delete or repair with this deployment's retained
        ``ApiGatewayCloudWatchRole`` (``apigw_logging_role.settle_stack``).

        The role is this deployment's when the deleted stack, or its API resolver
        stack, recorded it by logical id as ``DELETE_SKIPPED``; never by its
        name. A role deleted here, or already gone, joins
        ``_deleted_retained_roles``, so the retained-resource report leaves it
        out, and what the user must know joins ``_delete_notes``
        (:meth:`take_delete_notes`).
        """
        from idp_sdk._core import apigw_logging_role

        # setdefault: a deployer built without __init__ has neither attribute.
        settled_roles = self.__dict__.setdefault("_settled_logging_roles", set())
        notes = self.__dict__.setdefault("_delete_notes", [])
        try:
            settlements = apigw_logging_role.settle_stack(
                self.cfn,
                boto3.client("apigateway", region_name=self.region),
                boto3.client("iam", region_name=self.region),
                stack_identifier,
                str(self.region or boto3.session.Session().region_name),
                already=settled_roles,
            )
        except Exception as e:
            logger.warning(f"Could not list the stacks of {stack_identifier}: {e}")
            return
        for settled in settlements:
            settled_roles.add(settled.role_name)
            if settled.action in (
                apigw_logging_role.DELETED,
                apigw_logging_role.ABSENT,
            ):
                self.__dict__.setdefault("_deleted_retained_roles", set()).add(
                    settled.role_name
                )
            if settled.note:
                logger.warning(settled.note)
                notes.append(settled.note)

    def take_delete_notes(self) -> List[str]:
        """What the cleanups so far have to tell the user, once: the notes are
        handed over and forgotten, so a later cleanup run of the same delete
        (``--force-delete-all``) returns only its own."""
        return list(self.__dict__.pop("_delete_notes", None) or [])

    def _delete_own_response_headers_policy(self, stack_identifier: str) -> None:
        """Delete the response headers policy this stack created, and no other.

        CloudFront is global, so listing the account's response headers policies
        returns those of every IDP stack in every Region. This used to sweep that
        list, deciding each owner's liveness with ``self.cfn`` -- a client bound to
        *this* stack's Region -- so a live stack elsewhere read as missing and its
        policy's deletion was attempted; only CloudFront's
        ``ResponseHeadersPolicyInUse`` stopped it (#1533). Account-wide orphan
        sweeping belongs to ``idp-cli remove-deleted-stack-resources``, which
        discovers stacks across Regions.

        Ownership is read from the stack's resource list rather than inferred from
        the ``<stack>-security-headers-policy`` name, because a same-named stack in
        another Region can hold that name while this one, deployed without
        CloudFront hosting, created no policy at all.

        After a clean ``DELETE_COMPLETE`` CloudFormation has already deleted the
        policy and this finds nothing to do. It matters when the stack deletion
        failed and left the policy behind, and then the policy cannot be deleted
        until its distribution is: disabling one takes 15-20 minutes and deletion
        only follows that, so ``ResponseHeadersPolicyInUse`` is the expected answer
        on the first pass and is logged with what to do next rather than as a
        failure.
        """
        owned = self._owned_response_headers_policy_ids(stack_identifier)
        # None (unknown, already logged by the callee) and [] (this stack created
        # no policy) both mean delete nothing; neither may fall back to a name.
        if not owned:
            return

        # CloudFront is global, but the client still needs a Region to sign with.
        cloudfront_client = boto3.client("cloudfront", region_name=self.region)
        for policy_id in owned:
            try:
                response = cloudfront_client.get_response_headers_policy(Id=policy_id)
            except Exception as e:
                if "NoSuchResponseHeadersPolicy" in str(e):
                    # CloudFormation already deleted it -- the normal case.
                    continue
                logger.warning(
                    f"Failed to read CloudFront Response Headers Policy {policy_id}: {e}"
                )
                continue

            policy_name = (
                response.get("ResponseHeadersPolicy", {})
                .get("ResponseHeadersPolicyConfig", {})
                .get("Name", policy_id)
            )
            try:
                # IfMatch is REQUIRED by CloudFront; omitting it fails with
                # InvalidIfMatchVersion, and the ETag is only available from a
                # read of this same policy.
                cloudfront_client.delete_response_headers_policy(
                    Id=policy_id, IfMatch=response["ETag"]
                )
                logger.info(
                    f"Deleted CloudFront Response Headers Policy: {policy_name}"
                )
            except Exception as e:
                if "ResponseHeadersPolicyInUse" in str(e):
                    logger.info(
                        f"CloudFront Response Headers Policy {policy_name} is still "
                        "attached to this stack's distribution, which must finish "
                        "deleting first (15-20 minutes after it is disabled); it was "
                        "not deleted. Re-run this delete, or run `idp-cli "
                        "remove-deleted-stack-resources` once the stack is "
                        "DELETE_COMPLETE."
                    )
                else:
                    logger.warning(
                        f"Failed to delete CloudFront policy {policy_name}: {e}"
                    )

    def _cleanup_additional_resources(self, stack_identifier: str) -> None:
        """Clean up additional resources not tracked by CloudFormation"""
        import json
        import os

        # Extract stack name from identifier
        stack_name = stack_identifier
        if stack_identifier.startswith("arn:"):
            stack_name = stack_identifier.split("/")[1]

        logger.info(f"Cleaning up additional resources for: {stack_name}")

        # Set AWS retry configuration to handle throttling
        os.environ["AWS_MAX_ATTEMPTS"] = "10"
        os.environ["AWS_RETRY_MODE"] = "adaptive"

        try:
            # Clean up additional log groups that might not be caught by standard cleanup
            logs_client = boto3.client("logs", region_name=self.region)
            try:
                candidates: List[str] = []
                for prefix in (
                    f"/{stack_name}-",
                    f"/aws-glue/crawlers-role/{stack_name}-",
                ):
                    request: Dict[str, Any] = {"logGroupNamePrefix": prefix}
                    while True:
                        page = logs_client.describe_log_groups(**request)
                        for log_group in page.get("logGroups", []):
                            log_group_name = log_group.get("logGroupName", "")
                            if log_group_name.startswith(prefix):
                                candidates.append(log_group_name)
                        if not page.get("nextToken"):
                            break
                        request["nextToken"] = page["nextToken"]
                # `/<stack>-` also matches every group of a live stack whose name
                # extends this one, an extension's `/<stack>-feature-<id>/...`
                # among them, so those are left to their own stack.
                for log_group_name in self._excluding_other_live_stacks(
                    candidates, stack_name
                ):
                    logs_client.delete_log_group(logGroupName=log_group_name)
                    logger.info(f"Deleted additional log group: {log_group_name}")
            except Exception as e:
                logger.warning(f"Failed to clean up additional log groups: {e}")

            # Clean up AppSync log groups
            try:
                appsync_client = boto3.client("appsync", region_name=self.region)
                response = appsync_client.list_graphql_apis()
                for api in response.get("graphqlApis", []):
                    api_name = api.get("name", "")
                    # Only match exact stack API patterns
                    if api_name == f"{stack_name}-api" or (
                        api_name.startswith(f"{stack_name}-p")
                        and api_name.endswith("-api")
                    ):
                        api_id = api.get("apiId")
                        if api_id:
                            appsync_log_group = f"/aws/appsync/apis/{api_id}"
                            try:
                                logs_client.delete_log_group(
                                    logGroupName=appsync_log_group
                                )
                                logger.info(
                                    f"Deleted AppSync log group: {appsync_log_group}"
                                )
                            except logs_client.exceptions.ResourceNotFoundException:
                                pass
            except Exception as e:
                logger.warning(f"Failed to clean up AppSync log groups: {e}")

            # Check if permissions boundary was created as part of stack
            iam_client = boto3.client("iam", region_name=self.region)
            boundary_name = f"{stack_name}-PermissionsBoundary"
            try:
                sts_client = boto3.client("sts", region_name=self.region)
                identity = sts_client.get_caller_identity()
                account_id = identity["Account"]
                # Partition-aware: a hardcoded arn:aws: never resolves in
                # GovCloud/China, so teardown silently failed to delete the
                # permissions boundary there and leaked the policy.
                partition = (
                    (identity.get("Arn") or "arn:aws:").split(":")[1] or "aws"
                )  # arn-partition-ok: fallback used only to PARSE the partition out
                iam_client.delete_policy(
                    PolicyArn=f"arn:{partition}:iam::{account_id}:policy/{boundary_name}"
                )
                logger.info(f"Deleted permissions boundary: {boundary_name}")
            except iam_client.exceptions.NoSuchEntityException:
                pass

            # Clean up CloudWatch Logs Resource Policy entries
            try:
                response = logs_client.describe_resource_policies()
                for policy in response.get("resourcePolicies", []):
                    if policy.get("policyName") == "AWSLogDeliveryWrite20150319":
                        policy_doc = json.loads(policy.get("policyDocument", "{}"))
                        original_count = len(policy_doc.get("Statement", []))

                        policy_doc["Statement"] = [
                            stmt
                            for stmt in policy_doc.get("Statement", [])
                            if f"/aws/vendedlogs/states/{stack_name}-"
                            not in stmt.get("Resource", "")
                        ]

                        new_count = len(policy_doc.get("Statement", []))
                        if new_count < original_count:
                            logs_client.put_resource_policy(
                                policyName="AWSLogDeliveryWrite20150319",
                                policyDocument=json.dumps(policy_doc),
                            )
                            logger.info(
                                f"Removed {original_count - new_count} CloudWatch Logs policy entries"
                            )
            except Exception as e:
                logger.warning(f"Failed to clean up CloudWatch Logs policy: {e}")

            # Clean up stack-specific CloudWatch Logs Resource Policies
            try:
                response = logs_client.describe_resource_policies()
                for policy in response.get("resourcePolicies", []):
                    policy_name = policy.get("policyName", "")
                    if policy_name.startswith(f"{stack_name}-"):
                        logs_client.delete_resource_policy(policyName=policy_name)
                        logger.info(f"Deleted resource policy: {policy_name}")
            except Exception as e:
                logger.warning(
                    f"Failed to delete stack-specific resource policies: {e}"
                )

            # The retained roles a delete of the whole deployment no longer
            # keeps (#2964).
            try:
                self._deleted_retained_roles.update(
                    self._delete_own_retained_roles(stack_identifier)
                )
            except Exception as e:
                logger.warning(f"Failed to delete retained roles: {e}")

            # Clean up this stack's CloudFront distributions -- and only this
            # stack's. See _disable_or_delete_own_distributions for why the
            # account-wide comment match that used to live here was removed.
            try:
                self._disable_or_delete_own_distributions(stack_identifier)
            except Exception as e:
                logger.warning(f"Failed to cleanup CloudFront distributions: {e}")

            # Clean up this stack's CloudFront Response Headers Policy -- and only
            # this stack's. See _delete_own_response_headers_policy for why the
            # account-wide sweep that used to live here was removed (#1533).
            try:
                self._delete_own_response_headers_policy(stack_identifier)
            except Exception as e:
                logger.warning(f"Failed to cleanup CloudFront policies: {e}")

            # Clean up IAM custom policies
            try:
                response = iam_client.list_policies(Scope="Local")
                for policy in response.get("Policies", []):
                    policy_name = policy.get("PolicyName", "")
                    # Only match policies that start with stack name
                    if policy_name.startswith(f"{stack_name}-"):
                        policy_arn = policy.get("Arn")
                        try:
                            iam_client.delete_policy(PolicyArn=policy_arn)
                            logger.info(f"Deleted IAM custom policy: {policy_name}")
                        except Exception as policy_error:
                            logger.warning(
                                f"Failed to delete IAM policy {policy_name}: {policy_error}"
                            )
            except Exception as e:
                logger.warning(f"Failed to cleanup IAM custom policies: {e}")

            # The retained API Gateway logging role: kept while the Region's
            # account setting names it, deleted once nothing does. Last, so its
            # reads of the deleted stacks cannot come before another step's.
            try:
                self._settle_api_gateway_logging_role(stack_identifier)
            except Exception as e:
                logger.warning(f"Failed to settle the API Gateway logging role: {e}")

            # The stack's Bedrock Data Automation projects and blueprints are
            # not cleaned up here: this runs after the configuration table that
            # records them is gone, and a match on the `<stack>-` name prefix
            # alone also matched every stack whose name extends this one
            # (#3058). delete_stack reads the records before the delete instead
            # (bda_cleanup).

        except Exception as e:
            logger.warning(f"Additional resource cleanup failed: {e}")


def _delete_role(iam, role_name: str) -> bool:
    """Delete an IAM role and what attaches to it; True when it was deleted.

    A role that is already gone is not deleted again (False, nothing logged above
    debug). Any refusal is logged with the role's name and is False.
    """
    try:
        for page in iam.get_paginator("list_attached_role_policies").paginate(
            RoleName=role_name
        ):
            for policy in page.get("AttachedPolicies", []):
                iam.detach_role_policy(
                    RoleName=role_name, PolicyArn=policy["PolicyArn"]
                )
        for page in iam.get_paginator("list_role_policies").paginate(
            RoleName=role_name
        ):
            for policy_name in page.get("PolicyNames", []):
                iam.delete_role_policy(RoleName=role_name, PolicyName=policy_name)
        for page in iam.get_paginator("list_instance_profiles_for_role").paginate(
            RoleName=role_name
        ):
            for profile in page.get("InstanceProfiles", []):
                iam.remove_role_from_instance_profile(
                    InstanceProfileName=profile["InstanceProfileName"],
                    RoleName=role_name,
                )
        iam.delete_role(RoleName=role_name)
    except Exception as e:
        code = (getattr(e, "response", None) or {}).get("Error", {}).get("Code")
        if code == "NoSuchEntity":
            logger.debug(f"Retained role {role_name} is already gone")
            return False
        logger.warning(
            f"Could not delete the retained role {role_name} ({code or e}); delete "
            "it yourself: nothing uses it once the deployment is deleted"
        )
        return False
    logger.info(f"Deleted retained role: {role_name}")
    return True


def is_local_file_path(path: str) -> bool:
    """
    Determine if path is a local file vs S3 URI

    Args:
        path: Path to check

    Returns:
        True if local file path, False if S3 URI
    """
    return not path.startswith("s3://")


def validate_s3_uri(uri: str) -> bool:
    """
    Validate S3 URI format

    Args:
        uri: S3 URI to validate

    Returns:
        True if valid S3 URI format
    """
    if not uri.startswith("s3://"):
        return False

    # Remove s3:// prefix and check for bucket/key structure
    path = uri[5:]
    parts = path.split("/", 1)

    # Must have bucket and key
    return len(parts) == 2 and bool(parts[0] and parts[1])


def get_or_create_config_bucket(region: str) -> str:
    """
    Get or create temporary S3 bucket for CLI config uploads

    Args:
        region: AWS region

    Returns:
        Bucket name
    """
    s3 = boto3.client("s3", region_name=region)
    sts = boto3.client("sts")

    try:
        account_id = sts.get_caller_identity()["Account"]
    except Exception as e:
        raise Exception(f"Failed to get AWS account ID: {e}")

    # Normalize region name for bucket (replace hyphens with nothing for cleaner name)
    region_normalized = region.replace("-", "")

    # Check for existing bucket with pattern
    bucket_prefix = f"idp-cli-config-{account_id}-{region_normalized}-"

    try:
        response = s3.list_buckets()
        for bucket in response.get("Buckets", []):
            bucket_name = bucket["Name"]
            if bucket_name.startswith(bucket_prefix):
                logger.info(f"Using existing config bucket: {bucket_name}")
                # Harden a bucket left behind by an older idp-cli that created
                # it without the policy. This function is the only code that
                # touches these buckets, so without this the ones most likely
                # to be unhardened would stay that way indefinitely. Additive,
                # and non-fatal — reusing the bucket must not break on it.
                apply_enforce_ssl_only(s3, bucket_name, region, raise_on_error=False)
                return bucket_name
    except Exception as e:
        logger.warning(f"Error listing buckets: {e}")

    # Create new bucket with random suffix
    suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=8))  # nosec B311 - bucket name suffix
    bucket_name = f"{bucket_prefix}{suffix}"

    logger.info(f"Creating new config bucket: {bucket_name}")

    try:
        # Create bucket
        if region == "us-east-1":
            s3.create_bucket(Bucket=bucket_name)
        else:
            s3.create_bucket(
                Bucket=bucket_name,
                CreateBucketConfiguration={"LocationConstraint": region},
            )

        # Enable versioning
        s3.put_bucket_versioning(
            Bucket=bucket_name, VersioningConfiguration={"Status": "Enabled"}
        )

        # Enable encryption
        s3.put_bucket_encryption(
            Bucket=bucket_name,
            ServerSideEncryptionConfiguration={
                "Rules": [
                    {"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}
                ]
            },
        )

        # Set lifecycle policy (30-day expiration)
        s3.put_bucket_lifecycle_configuration(
            Bucket=bucket_name,
            LifecycleConfiguration={
                "Rules": [
                    {
                        "ID": "DeleteOldConfigs",
                        "Status": "Enabled",
                        "Prefix": "idp-cli/custom-configurations/",
                        "Expiration": {"Days": 30},
                    }
                ]
            },
        )

        # Deny any non-TLS request (same EnforceSSLOnly statement the
        # CloudFormation-managed buckets carry).
        apply_enforce_ssl_only(s3, bucket_name, region)

        # Add tags
        s3.put_bucket_tagging(
            Bucket=bucket_name,
            Tagging={
                "TagSet": [
                    {"Key": "CreatedBy", "Value": "idp-cli"},
                    {"Key": "Purpose", "Value": "config-staging"},
                ]
            },
        )

        logger.info(f"Successfully created config bucket: {bucket_name}")
        return bucket_name

    except Exception as e:
        raise Exception(f"Failed to create config bucket: {e}")


def upload_local_config(
    file_path: str,
    region: str,
    stack_name: Optional[str] = None,
    pattern: Optional[str] = None,
    merge_with_defaults: bool = True,
) -> str:
    """
    Upload local config file to temporary S3 bucket.

    If merge_with_defaults is True (default), the user's minimal config is merged
    with system defaults before uploading. This allows users to specify only the
    values they want to customize.

    Args:
        file_path: Path to local config file
        region: AWS region
        stack_name: CloudFormation stack name (unused, kept for compatibility)
        pattern: Pattern to use for defaults (pattern-1, pattern-2).
                 If not provided, attempts to auto-detect from config file.
        merge_with_defaults: If True, merge user config with system defaults

    Returns:
        S3 URI of uploaded file
    """
    import yaml

    # Validate file exists
    if not os.path.isfile(file_path):
        raise FileNotFoundError(f"Config file not found: {file_path}")

    logger.info(f"Uploading local config file: {file_path}")

    # Load user config
    with open(file_path, "r", encoding="utf-8") as f:
        user_config = yaml.safe_load(f) or {}

    # Merge with defaults if requested
    if merge_with_defaults:
        try:
            from idp_common.config.merge_utils import merge_config_with_defaults

            # Auto-detect pattern if not provided
            if not pattern:
                # The configuration's processing mode (`use_aws_blueprints`,
                # formerly `use_bda`) selects the defaults; one reading of it in
                # idp_common for every caller.
                from idp_common.config.merge_utils import pattern_for_config

                pattern = pattern_for_config(user_config)
                logger.info(f"Auto-detected pattern: {pattern}")

            logger.info(f"Merging user config with {pattern} system defaults...")
            merged_config = merge_config_with_defaults(
                user_config, pattern=pattern, validate=False
            )

            # Log merge summary
            user_keys = set(user_config.keys())
            logger.info(f"User config sections: {user_keys}")
            logger.info(f"Merged config has {len(merged_config)} top-level sections")

            # Use merged config for upload
            config_to_upload = merged_config

        except ImportError:
            logger.warning(
                "idp_common not available - uploading config without merging"
            )
            config_to_upload = user_config
        except FileNotFoundError as e:
            logger.warning(
                f"System defaults not found - uploading config without merging: {e}"
            )
            config_to_upload = user_config
        except Exception as e:
            logger.warning(f"Failed to merge with defaults: {e}")
            config_to_upload = user_config
    else:
        config_to_upload = user_config

    # Convert back to YAML
    config_yaml = yaml.dump(
        config_to_upload,
        default_flow_style=False,
        sort_keys=False,
        allow_unicode=True,
        width=120,
    )

    # Always use temp bucket
    bucket_name = get_or_create_config_bucket(region)

    # Generate timestamped key - use underscores instead of hyphens in filename
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    original_name = os.path.basename(file_path)
    # Sanitize filename - replace hyphens with underscores for maximum compatibility
    safe_name = original_name.replace("-", "_")
    s3_key = f"idp-cli/custom-configurations/config_{timestamp}_{safe_name}"

    # Upload file
    s3 = boto3.client("s3", region_name=region)
    try:
        s3.put_object(
            Bucket=bucket_name,
            Key=s3_key,
            Body=config_yaml.encode("utf-8"),
            ServerSideEncryption="AES256",
        )

        # Return S3 URI
        s3_uri = f"s3://{bucket_name}/{s3_key}"
        logger.info(f"Uploaded config file to: {s3_uri}")
        return s3_uri

    except Exception as e:
        raise Exception(f"Failed to upload config file: {e}")


def external_image_repository_parameter(uri: str, region: Optional[str]) -> str:
    """Check ``uri`` as the stack's ``ExternalImageRepositoryUri`` and return it.

    It must be a repository URI with no tag or digest, in the stack's Region, on the
    standard ECR host, because every function's ``ImageUri`` is built from it. An
    empty string is returned as is: it switches an existing stack back to a
    repository of its own.
    """
    from idp_sdk._core import oci_ecr

    text = (uri or "").strip()
    if not text:
        return ""
    if not region:
        from idp_sdk._core.region import resolve_region

        region = resolve_region(region)
    if not region:
        raise ValueError(
            "Region could not be determined for --ecr-repository. Pass a region, or "
            "set AWS_DEFAULT_REGION, AWS_REGION or a region in your AWS profile."
        )
    try:
        ref = oci_ecr.parse_repository_uri(text, region)
        suffix = "amazonaws.com.cn" if region.startswith("cn-") else "amazonaws.com"
        oci_ecr.require_lambda_image_host(ref, region, suffix)
    except oci_ecr.RepositoryUriError as error:
        raise ValueError(f"--ecr-repository: {error}") from None
    return ref.uri


def build_parameters(
    admin_email: Optional[str] = None,
    max_concurrent: Optional[int] = None,
    log_level: Optional[str] = None,
    custom_config: Optional[str] = None,
    additional_params: Optional[Dict[str, str]] = None,
    region: Optional[str] = None,
    stack_name: Optional[str] = None,
    ecr_repository: Optional[str] = None,
) -> Dict[str, str]:
    """
    Build CloudFormation parameters dictionary

    Only includes parameters that are explicitly provided. For stack updates,
    CloudFormation will automatically use previous values for parameters not included.

    If custom_config is a local file path, it will be uploaded to S3:
    - For existing stacks: Uses the stack's ConfigurationBucket
    - For new stacks: Creates a temporary bucket

    Args:
        admin_email: Admin user email - optional for updates
        max_concurrent: Maximum concurrent workflows - optional
        log_level: Logging level - optional
        custom_config: Custom configuration (local file path or S3 URI) - optional
        additional_params: Additional parameters as dict - optional
        region: AWS region (auto-detected if not provided)
        stack_name: Stack name (helps determine upload bucket for updates)
        ecr_repository: An existing ECR repository holding the release's images,
            set as ``ExternalImageRepositoryUri``; see
            :func:`external_image_repository_parameter`

    Returns:
        Dictionary of parameter key-value pairs (only includes explicitly provided values)
    """
    parameters = {}

    if ecr_repository is not None:
        parameters["ExternalImageRepositoryUri"] = external_image_repository_parameter(
            ecr_repository, region
        )

    # Only add parameters if explicitly provided
    if admin_email is not None:
        parameters["AdminEmail"] = admin_email

    if max_concurrent is not None:
        parameters["MaxConcurrentWorkflows"] = str(max_concurrent)

    if log_level is not None:
        parameters["LogLevel"] = log_level

    # No EnableHITL here. The root template declared it until v0.4.11, when HITL
    # became a configuration setting; this function kept emitting it for every
    # release since, so `idp-cli deploy --enable-hitl true` failed at
    # CreateStack/UpdateStack with "Parameters: [EnableHITL] do not exist in the
    # template" and reached no resource. Nothing caught it because the tests
    # asserted the name this function produced instead of the names the template
    # accepts — see
    # scripts/tests/test_script_deployed_template_parameters.py, which now derives
    # the expectation from template.yaml and covers lib/ as well as scripts/.

    # Handle custom config - support both local files and S3 URIs
    if custom_config:
        if is_local_file_path(custom_config):
            # Local file - need to upload it
            if not region:
                # The Region a client built with no Region reaches (honouring
                # `boto3.setup_default_session`), else `AWS_REGION`.
                from idp_sdk._core.region import resolve_region

                region = resolve_region(region)
                if not region:
                    raise ValueError(
                        "Region could not be determined. Please specify --region, "
                        "or set AWS_DEFAULT_REGION, AWS_REGION or a region in your "
                        "AWS profile."
                    )

            logger.info(f"Detected local config file: {custom_config}")
            logger.info(f"Using region: {region}")

            # Upload to S3 bucket (stack's ConfigurationBucket if exists, else temp bucket)
            s3_uri = upload_local_config(custom_config, region, stack_name)
            parameters["CustomConfigPath"] = s3_uri

            logger.info(f"Using uploaded config: {s3_uri}")
        else:
            # Already an S3 URI - validate and use
            if not validate_s3_uri(custom_config):
                raise ValueError(
                    f"Invalid S3 URI format: {custom_config}. Expected format: s3://bucket/key"
                )

            parameters["CustomConfigPath"] = custom_config
            logger.info(f"Using S3 config: {custom_config}")

    # Add any additional parameters
    if additional_params:
        parameters.update(additional_params)

    return parameters
