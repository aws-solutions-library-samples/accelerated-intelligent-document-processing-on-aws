# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Stack Information Module

Finds the resources of a deployment that CLI and SDK operations need, by the
deployment's name.

Two sources answer, and one resolution uses exactly one of them:

* **The Parameter Store contract** (``/idp/<name>/*``, ``idp_feature_sdk.host_values``),
  read with ``ssm:GetParameters`` alone. A host publishes every value
  :meth:`StackInfo.get_resources` needs from contract version 1 revision 2
  (``ContractRevision``), from both its CloudFormation template and its Terraform
  module, so this path addresses a Terraform deployment without its label stack
  and needs no ``cloudformation:`` permission.
* **CloudFormation**: the stack's outputs (``DescribeStacks``) and resources
  (``ListStackResources``), for a host that publishes no contract, an older
  revision, a version this module does not read, or only part of the set, and
  when the contract cannot be read. A host deployed before revision 2 keeps
  working this way, as before.

Which source answered is logged, and recorded in :attr:`StackInfo.source`. A
partial contract is never completed from CloudFormation: it is set aside whole.
"""

import logging
from typing import Any, Dict, List, Mapping, Optional

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from idp_sdk.exceptions import IDPResourceNotFoundError

logger = logging.getLogger(__name__)

#: Client configuration for the lookups and invocations a command makes against an
#: account that other automation is also calling. botocore's default (legacy mode,
#: two retries) gives up on the first burst of throttling; adaptive mode waits it
#: out.
ADAPTIVE_RETRIES = Config(retries={"max_attempts": 10, "mode": "adaptive"})

#: The Parameter Store contract (``idp_feature_sdk.host_values``, which this
#: package does not import): ``/idp/<host>/<Name>``.
CONTRACT_ROOT = "/idp"
CONTRACT_VERSION_NAME = "ContractVersion"
CONTRACT_REVISION_NAME = "ContractRevision"
#: The only contract version this module reads. Another version is read through
#: CloudFormation, since its names may mean something else.
SUPPORTED_CONTRACT_VERSION = "1"
#: The first revision of version 1 that publishes every value in
#: :data:`CONTRACT_RESOURCES`. A host without ``ContractRevision`` is revision 1.
MIN_CONTRACT_REVISION = 2
#: ``get_resources()`` key -> the contract name that carries it. Each value is the
#: one the CloudFormation path reads from the output or resource noted beside it,
#: published by ``feature-platform/main-stack-extensions/template.yaml``
#: (``scripts/tests/test_stack_info_contract.py`` ties the two together).
CONTRACT_RESOURCES: Dict[str, str] = {
    "InputBucket": "InputBucketName",  # S3InputBucketName
    "OutputBucket": "OutputBucketName",  # S3OutputBucketName
    "ConfigurationBucket": "ConfigurationBucketName",  # S3ConfigurationBucketName
    # S3EvaluationBaselineBucketName
    "EvaluationBaselineBucket": "EvaluationBaselineBucketName",
    "TestSetBucket": "TestSetBucketName",  # S3TestSetBucketName
    "DocumentQueueUrl": "DocumentQueueUrl",  # SQSDocumentQueueUrl
    "LookupFunctionName": "LookupFunctionName",  # LambdaLookupFunctionName
    "StateMachineArn": "StateMachineArn",  # StateMachineArn
    "DocumentsTable": "TrackingTableName",  # the TrackingTable resource
    "HITLTable": "HITLTableName",  # HITLTableName
}
#: The names of :data:`CONTRACT_RESOURCES` that are not host values: the client
#: values a host publishes from revision 2 (``idp_feature_sdk.host_values
#: .CLIENT_VALUE_NAMES``). No extension reads them.
CLIENT_VALUE_NAMES = (
    "DocumentQueueUrl",
    "HITLTableName",
    "LookupFunctionName",
    "StateMachineArn",
)
#: Values of :attr:`StackInfo.source`.
SOURCE_PARAMETER_STORE = "parameter-store"
SOURCE_CLOUDFORMATION = "cloudformation"
#: ``GetParameters`` takes at most ten names.
_GET_PARAMETERS_LIMIT = 10
#: Stack statuses an operation may run against.
VALID_STACK_STATUSES = (
    "CREATE_COMPLETE",
    "UPDATE_COMPLETE",
    "UPDATE_ROLLBACK_COMPLETE",
)


def contract_parameter(stack_name: str, name: str) -> str:
    """``/idp/<stack_name>/<name>``."""
    return f"{CONTRACT_ROOT}/{stack_name}/{name}"


def _error_code(error: BaseException) -> str:
    response = getattr(error, "response", None)
    if isinstance(response, dict):
        return str((response.get("Error") or {}).get("Code") or "")
    return ""


#: Logical id, in the root template, of the nested stack that holds the web UI's API
#: resolvers, among them ``TestRunnerFunction`` and ``TestSetResolverFunction``.
API_RESOLVER_STACK = "APIRESOLVERSTACK"


def api_resolver_function(cfn: Any, stack_name: str, logical_id: str) -> Optional[str]:
    """Physical name of a function in the stack's API-resolver nested stack.

    Reads the stack's own resources with two ``DescribeStackResource`` calls (the
    nested stack in the root, then the function in the nested stack), so the answer
    belongs to this deployment and costs the same in an account of any size. It
    replaces a ``ListFunctions`` scan of the whole account filtered by name, which
    throttled in busy accounts (issue #2894).

    Returns ``None`` when the stack has no such nested stack or function, which
    CloudFormation reports as a ``ValidationError``. On a Terraform deployment both
    calls are answered from the deployment's resource directory by the hook
    ``idp_sdk`` installs on CloudFormation clients (``idp_common.utils.terraform_stack``),
    which lists the nested module under the same logical id. Any other error
    (throttling past the retries, access denied) is raised.
    """
    try:
        nested = cfn.describe_stack_resource(
            StackName=stack_name, LogicalResourceId=API_RESOLVER_STACK
        )["StackResourceDetail"].get("PhysicalResourceId")
        if not nested:
            return None
        function = cfn.describe_stack_resource(
            StackName=nested, LogicalResourceId=logical_id
        )["StackResourceDetail"].get("PhysicalResourceId")
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") == "ValidationError":
            logger.debug("%s not found in stack %s: %s", logical_id, stack_name, error)
            return None
        raise
    return function or None


class StackInfo:
    """Manages CloudFormation stack resource discovery and caching"""

    def __init__(self, stack_name: str, region: Optional[str] = None):
        """
        Initialize stack info manager

        Args:
            stack_name: Name of the CloudFormation stack
            region: AWS region (defaults to session region)
        """
        self.stack_name = stack_name
        self.region = region
        self.cfn = boto3.client("cloudformation", region_name=region)
        self.ssm = boto3.client("ssm", region_name=region)
        self._resources_cache = None
        self._outputs_cache = None
        self._contract_read = False
        self._contract_cache: Optional[Dict[str, str]] = None
        #: Which source answered :meth:`get_resources`: ``"parameter-store"`` or
        #: ``"cloudformation"``; ``None`` until it has been called.
        self.source: Optional[str] = None

    def _read_parameters(self, names: List[str]) -> Dict[str, str]:
        """``name -> value`` of those of ``names`` that exist (``GetParameters``).

        Names Parameter Store does not hold are left out. Any error is raised.
        """
        found: Dict[str, str] = {}
        for start in range(0, len(names), _GET_PARAMETERS_LIMIT):
            chunk = names[start : start + _GET_PARAMETERS_LIMIT]
            response = self.ssm.get_parameters(Names=chunk)
            parameters = (
                response.get("Parameters") if isinstance(response, dict) else None
            )
            for parameter in parameters or []:
                if not isinstance(parameter, dict):
                    continue
                name, value = parameter.get("Name"), parameter.get("Value")
                if isinstance(name, str) and isinstance(value, str):
                    found[name] = value
        return found

    def _contract_resources(self) -> Optional[Dict[str, str]]:
        """The ``get_resources()`` values from the Parameter Store contract, or
        None when the contract cannot answer for all of them.

        It answers only when the host publishes ``ContractVersion`` 1 at revision
        :data:`MIN_CONTRACT_REVISION` or later and every name in
        :data:`CONTRACT_RESOURCES`. Anything less (no contract, an older revision,
        another version, a missing name, an unreadable parameter) is None, and the
        caller resolves the host through CloudFormation instead, whole: a partial
        set is never completed from the other source. Read once per instance.
        """
        if self._contract_read:
            return self._contract_cache
        self._contract_read = True
        host = self.stack_name
        version_name = contract_parameter(host, CONTRACT_VERSION_NAME)
        revision_name = contract_parameter(host, CONTRACT_REVISION_NAME)
        value_names = {
            key: contract_parameter(host, name)
            for key, name in CONTRACT_RESOURCES.items()
        }
        try:
            values = self._read_parameters(
                [version_name, revision_name, *value_names.values()]
            )
        except Exception as error:  # noqa: BLE001 - any failure: use CloudFormation
            logger.info(
                "Could not read the Parameter Store contract of %s (%s); resolving "
                "it through CloudFormation",
                host,
                _error_code(error) or type(error).__name__,
            )
            return None
        version = values.get(version_name)
        if version is None:
            logger.info(
                "%s publishes no Parameter Store contract (%s is absent); resolving "
                "it through CloudFormation",
                host,
                version_name,
            )
            return None
        if version != SUPPORTED_CONTRACT_VERSION:
            logger.warning(
                "%s publishes host-value contract version %r, and this idp_sdk reads "
                "version %s; resolving it through CloudFormation",
                host,
                version,
                SUPPORTED_CONTRACT_VERSION,
            )
            return None
        revision_text = values.get(revision_name, "1")
        try:
            revision = int(revision_text)
        except ValueError:
            logger.warning(
                "%s publishes %s=%r, which is not a whole number; resolving it "
                "through CloudFormation",
                host,
                revision_name,
                revision_text,
            )
            return None
        if revision < MIN_CONTRACT_REVISION:
            logger.info(
                "%s publishes contract revision %d, before revision %d publishes the "
                "values idp-cli reads; resolving it through CloudFormation",
                host,
                revision,
                MIN_CONTRACT_REVISION,
            )
            return None
        missing = sorted(name for name in value_names.values() if not values.get(name))
        if missing:
            logger.warning(
                "%s publishes contract revision %d but not %s; resolving it through "
                "CloudFormation rather than mixing the two sources",
                host,
                revision,
                ", ".join(missing),
            )
            return None
        self._contract_cache = {key: values[name] for key, name in value_names.items()}
        return self._contract_cache

    def get_resources(self) -> Dict[str, str]:
        """
        Get all relevant stack resources

        Returns:
            Dictionary mapping resource logical IDs to physical IDs or values
        """
        if self._resources_cache:
            return self._resources_cache

        logger.info(f"Discovering resources for stack: {self.stack_name}")

        contract = self._contract_resources()
        if contract is not None:
            resources = dict(contract)
            # SectionVectorIndex is not in the contract and is left out here, so a
            # delete knows to ask section_vector_index() for it (#2176).
            resources["SettingsParameter"] = f"{self.stack_name}-Settings"
            self.source = SOURCE_PARAMETER_STORE
            self._resources_cache = resources
            logger.info(
                "Resolved %s through its Parameter Store contract (%s/*)",
                self.stack_name,
                contract_parameter(self.stack_name, "").rstrip("/"),
            )
            return resources

        resources = {}

        # Get stack outputs
        outputs = self._get_stack_outputs()

        # Map outputs to friendly names
        resources["InputBucket"] = outputs.get("S3InputBucketName", "")
        resources["OutputBucket"] = outputs.get("S3OutputBucketName", "")
        resources["ConfigurationBucket"] = outputs.get("S3ConfigurationBucketName", "")
        resources["EvaluationBaselineBucket"] = outputs.get(
            "S3EvaluationBaselineBucketName", ""
        )
        resources["TestSetBucket"] = outputs.get("S3TestSetBucketName", "")
        resources["DocumentQueueUrl"] = self._get_queue_url(outputs)
        resources["LookupFunctionName"] = outputs.get("LambdaLookupFunctionName", "")
        resources["StateMachineArn"] = outputs.get("StateMachineArn", "")

        # Get DynamoDB table name (for document status tracking)
        resources["DocumentsTable"] = self._get_table_name("TrackingTable")
        # Review queue table (absent on stacks without review queues, e.g. headless)
        resources["HITLTable"] = outputs.get("HITLTableName", "")
        # Section vector index (#2176); absent unless SectionVectorSearch=ENABLED
        resources["SectionVectorIndex"] = outputs.get("SectionVectorIndexArn", "")

        # Get settings parameter name
        resources["SettingsParameter"] = f"{self.stack_name}-Settings"

        self.source = SOURCE_CLOUDFORMATION
        self._resources_cache = resources
        logger.info(
            "Resolved %s through CloudFormation (%d resources)",
            self.stack_name,
            len(resources),
        )

        return resources

    def section_vector_index(self) -> str:
        """The section vector index ARN (#2176), or "" when there is none or it
        cannot be read.

        ``get_resources()`` carries it from a CloudFormation host's outputs. A host
        resolved through its Parameter Store contract does not publish it, so a
        delete asks for it here, from the stack's outputs, when the resources hold
        none. A host with no CloudFormation stack (Terraform) answers "", and its
        deleted documents' vectors then leave the index only when they expire.
        """
        known = (self._resources_cache or {}).get("SectionVectorIndex")
        if known:
            return known
        try:
            return self._get_stack_outputs().get("SectionVectorIndexArn", "")
        except Exception as e:  # a missing stack or a denied DescribeStacks
            logger.info("No section vector index for %s: %s", self.stack_name, e)
            return ""

    def _get_stack_outputs(self) -> Dict[str, str]:
        """Get stack outputs"""
        if self._outputs_cache:
            return self._outputs_cache

        try:
            response = self.cfn.describe_stacks(StackName=self.stack_name)
            stacks = response.get("Stacks", [])

            if not stacks:
                raise ValueError(f"Stack not found: {self.stack_name}")

            stack = stacks[0]
            outputs = {}

            for output in stack.get("Outputs", []):
                key = output.get("OutputKey", "")
                value = output.get("OutputValue", "")
                outputs[key] = value

            self._outputs_cache = outputs
            return outputs

        except Exception as e:
            logger.error(f"Error getting stack outputs: {e}")
            raise

    def _get_queue_url(self, outputs: Optional[Dict[str, str]] = None) -> str:
        """The document queue's URL, from the stack output that carries it.

        The output first, like every sibling resource above: a Terraform
        deployment is represented by a label stack that carries the module's
        outputs but lists none of its resources, so reading the resource list is
        the one lookup here that cannot answer on that path and it raised for
        every caller of ``get_resources()`` — including operations such as the
        MCP ``get_results`` tool, which never sends to the queue. The resource
        list stays as a fallback for a stack whose outputs predate the output.
        """
        from_output = (outputs or {}).get("SQSDocumentQueueUrl", "")
        if from_output:
            return from_output
        try:
            # List stack resources and find DocumentQueue
            paginator = self.cfn.get_paginator("list_stack_resources")

            for page in paginator.paginate(StackName=self.stack_name):
                for resource in page.get("StackResourceSummaries", []):
                    if resource.get("LogicalResourceId") == "DocumentQueue":
                        # PhysicalResourceId IS the queue URL for SQS queues
                        queue_url = resource.get("PhysicalResourceId", "")
                        return queue_url

            raise ValueError("DocumentQueue not found in stack resources")

        except Exception as e:
            # A queue URL nobody asked for must not fail the whole discovery: the
            # callers that send to the queue check it, and the ones that do not
            # (results retrieval, status lookups) used to get this exception
            # instead of their own answer.
            logger.warning(f"Could not resolve the document queue URL: {e}")
            return ""

    def _get_table_name(self, logical_id: str) -> str:
        """
        Get DynamoDB table name from stack resources

        Returns ``""`` rather than raising when the table is absent or the
        resources cannot be listed, and logs a warning naming the logical id
        either way, so that operations which never touch the table still work.
        """
        try:
            paginator = self.cfn.get_paginator("list_stack_resources")

            for page in paginator.paginate(StackName=self.stack_name):
                for resource in page.get("StackResourceSummaries", []):
                    if resource.get("LogicalResourceId") == logical_id:
                        return resource.get("PhysicalResourceId", "")

            logger.warning(
                f"{logical_id} not found in the resources of stack "
                f"'{self.stack_name}'; operations that need it will fail"
            )
            return ""
        except Exception as e:
            logger.warning(f"Could not get table name for {logical_id}: {e}")
            return ""

    def get_settings(self) -> Dict:
        """Get stack settings from SSM parameter"""
        try:
            param_name = f"{self.stack_name}-Settings"
            response = self.ssm.get_parameter(Name=param_name)

            import json

            settings = json.loads(response["Parameter"]["Value"])
            return settings

        except Exception as e:
            logger.warning(f"Could not load settings: {e}")
            return {}

    def validate_stack(self) -> bool:
        """
        Validate that stack exists and is in a usable state

        A host that publishes the Parameter Store contract (see
        :meth:`get_resources`) is valid unless CloudFormation names a stack of
        that name in a status an operation cannot run against. When the stack
        cannot be read (``cloudformation:DescribeStacks`` denied) or there is no
        stack (a Terraform deployment without its label stack), the published
        contract is what says the host exists.

        Returns:
            True if stack is valid, False otherwise
        """
        if self._contract_resources() is not None:
            try:
                stacks = self.cfn.describe_stacks(StackName=self.stack_name).get(
                    "Stacks", []
                )
            except Exception as error:  # noqa: BLE001 - read below
                code = _error_code(error)
                if code.startswith("AccessDenied") or (
                    code == "ValidationError" and "does not exist" in str(error)
                ):
                    logger.debug(
                        "No readable stack %s (%s); its Parameter Store contract "
                        "says the host exists",
                        self.stack_name,
                        code,
                    )
                    return True
                logger.error(f"Error validating stack: {error}")
                return False
            if not stacks:
                return True
            return stacks[0].get("StackStatus", "") in VALID_STACK_STATUSES
        try:
            response = self.cfn.describe_stacks(StackName=self.stack_name)
            stacks = response.get("Stacks", [])

            if not stacks:
                return False

            stack = stacks[0]
            status = stack.get("StackStatus", "")

            return status in VALID_STACK_STATUSES

        except Exception as e:
            logger.error(f"Error validating stack: {e}")
            return False

    def get_nested_stack_output(
        self, nested_stack_pattern: str, output_key: str
    ) -> Optional[str]:
        """
        Get an output value from a nested CloudFormation stack.

        Args:
            nested_stack_pattern: Pattern to match nested stack LogicalResourceId
                                (case-insensitive, e.g., "apiresolver" matches "APIRESOLVERSTACK")
            output_key: Output key to retrieve from the nested stack

        Returns:
            Output value if found, None otherwise

        Raises:
            ValueError: If nested stack or output not found
        """
        try:
            # Find nested stack by pattern
            resources = self.cfn.describe_stack_resources(StackName=self.stack_name)
            nested_stack_id = None

            for resource in resources["StackResources"]:
                if (
                    resource["ResourceType"] == "AWS::CloudFormation::Stack"
                    and nested_stack_pattern.lower()
                    in resource["LogicalResourceId"].lower()
                ):
                    nested_stack_id = resource["PhysicalResourceId"]
                    nested_stack_name = nested_stack_id.split("/")[1]
                    break

            if not nested_stack_id:
                raise ValueError(
                    f"Nested stack matching '{nested_stack_pattern}' not found in {self.stack_name}"
                )

            # Get output from nested stack
            nested_response = self.cfn.describe_stacks(StackName=nested_stack_name)
            nested_outputs = nested_response["Stacks"][0].get("Outputs", [])

            for output in nested_outputs:
                if output["OutputKey"] == output_key:
                    output_value = output["OutputValue"]
                    logger.debug(
                        f"Found {output_key} in nested stack {nested_stack_name}: {output_value}"
                    )
                    return output_value

            raise ValueError(
                f"Output '{output_key}' not found in nested stack matching '{nested_stack_pattern}'"
            )

        except Exception as e:
            logger.error(f"Error getting nested stack output: {e}")
            raise


def get_stack_resources(
    stack_name: str, region: Optional[str] = None
) -> Dict[str, str]:
    """
    Convenience function to get stack resources

    Args:
        stack_name: Name of the CloudFormation stack
        region: AWS region (optional)

    Returns:
        Dictionary of resource names to values
    """
    stack_info = StackInfo(stack_name, region)
    return stack_info.get_resources()


def tracking_table_name(resources: Mapping[str, str], stack_name: str) -> str:
    """
    Name of a stack's document tracking table, read from its resource map

    The tracking table is a stack resource rather than a stack output.
    ``StackInfo.get_resources`` resolves it by its ``TrackingTable`` logical id
    and records it as ``DocumentsTable``, so a caller that already holds that
    map gets the name without another AWS call. ``get_resources`` maps a table
    it cannot find to ``""`` instead of raising, so that operations which never
    touch the table still work; this is where that absence becomes an error for
    the operations that do.

    Args:
        resources: The mapping returned by ``StackInfo.get_resources``
        stack_name: Name of the stack the mapping describes

    Returns:
        The tracking table's physical name

    Raises:
        IDPResourceNotFoundError: If the mapping holds no tracking table name,
            because the stack has no ``TrackingTable`` resource or its
            resources could not be listed
    """
    name = resources.get("DocumentsTable")
    if not name:
        raise IDPResourceNotFoundError(
            f"TrackingTable not found in stack '{stack_name}': the stack has no "
            "TrackingTable resource, or its resources could not be listed"
        )
    return name
