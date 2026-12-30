# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Stack-related models."""

from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field


class StackDeploymentResult(BaseModel):
    """Result of a stack deployment operation."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    success: bool = Field(description="Whether the operation succeeded")
    operation: str = Field(description="Type of operation (CREATE, UPDATE)")
    status: str = Field(description="Final stack status")
    stack_name: str = Field(description="CloudFormation stack name")
    stack_id: Optional[str] = Field(default=None, description="CloudFormation stack ID")
    outputs: Dict[str, str] = Field(
        default_factory=dict, description="Stack outputs (URLs, bucket names, etc.)"
    )
    error: Optional[str] = Field(default=None, description="Error message if failed")
    deploy_start_time: Optional[datetime] = Field(
        default=None,
        description="UTC timestamp when deployment was initiated (for filtering stale events)",
    )
    host_value_lines: List[str] = Field(
        default_factory=list,
        description="The host-value pre-flight's report (deploy_terraform only)",
    )
    extension_reapply: Optional[List[Any]] = Field(
        default=None,
        description=(
            "One ReapplyResult per extension applied again after the update because "
            "a host value it reads changed (deploy_terraform only); None when the "
            "re-apply did not run"
        ),
    )
    extension_reapply_error: Optional[str] = Field(
        default=None,
        description=(
            "Why the re-apply of the extensions could not run after the update "
            "(deploy_terraform only); the update itself succeeded"
        ),
    )
    notes: List[str] = Field(
        default_factory=list,
        description=(
            "What the deploy did besides the plan and apply: a state moved into S3, "
            "a dependency rewrite a cycle needed, inline policies created again "
            "(deploy_terraform only)"
        ),
    )
    plan_summary: Optional[Dict[str, int]] = Field(
        default=None,
        description=(
            "Counts of the plan's changes by kind (create, update, delete, replace, "
            "import, forget); set by a plan-only deploy_terraform"
        ),
    )
    plan_file: Optional[str] = Field(
        default=None,
        description="The plan as text, written by a plan-only deploy_terraform",
    )
    planned_operation: Optional[str] = Field(
        default=None,
        description="CREATE or UPDATE: what a plan-only deploy_terraform planned",
    )


class StackDeletionResult(BaseModel):
    """Result of a stack deletion operation."""

    success: bool = Field(description="Whether the deletion succeeded")
    status: str = Field(description="Final status")
    stack_name: str = Field(description="CloudFormation stack name")
    stack_id: Optional[str] = Field(default=None, description="CloudFormation stack ID")
    error: Optional[str] = Field(default=None, description="Error message if failed")
    cleanup_result: Optional[Dict[str, Any]] = Field(
        default=None,
        description=(
            "Results of the force-delete cleanup phase: dynamodb_deleted, "
            "logs_deleted, buckets_deleted, errors, kms_keys_retained (the "
            "retained KMS keys, which the cleanup does not delete) and "
            "kms_key_users (for each of those keys, the tables and buckets still "
            "encrypted with it, and what could not be checked)"
        ),
    )
    retained_kms_keys: Optional[Dict[str, Any]] = Field(
        default=None,
        description=(
            "For a completed delete without the force-delete cleanup, and for a "
            "Terraform delete: "
            "kms_keys_retained and kms_key_users, as in cleanup_result. None for a "
            "delete that was not waited for, and when the stack kept no key or its "
            "resource list could not be read"
        ),
    )
    retained_resources: Optional[Dict[str, Any]] = Field(
        default=None,
        description=(
            "Resources a Terraform delete left in place because CloudFormation "
            "would retain them, categorized as dynamodb_tables, log_groups, "
            "s3_buckets and other; service_log_groups lists the log groups AWS "
            "services created for the destroyed resources, which are left too"
        ),
    )
    warnings: List[str] = Field(
        default_factory=list,
        description=(
            "What the delete could not clean up after the stack was gone, such as "
            "a Lambda network interface still attached or not deleted"
        ),
    )


class StackOperationInProgress(BaseModel):
    """Describes a CloudFormation operation currently in progress."""

    operation: str = Field(description="Operation type: CREATE, UPDATE, or DELETE")
    status: str = Field(
        description="Current CloudFormation stack status (e.g. UPDATE_IN_PROGRESS)"
    )


class StackMonitorResult(BaseModel):
    """Result of monitoring a CloudFormation stack operation to completion."""

    success: bool = Field(description="Whether the operation completed successfully")
    operation: str = Field(description="Operation type: CREATE, UPDATE, or DELETE")
    status: str = Field(description="Final CloudFormation stack status")
    stack_name: str = Field(description="Stack name")
    outputs: Dict[str, str] = Field(
        default_factory=dict,
        description="Stack outputs (only populated on successful CREATE/UPDATE)",
    )
    error: Optional[str] = Field(
        default=None,
        description="Failure reason string (only populated on failure)",
    )
    warnings: List[str] = Field(
        default_factory=list,
        description=(
            "After a DELETE: what the cleanup that follows it has to tell the user, "
            "such as a retained role it kept (the same notes a waited delete puts "
            "in StackDeletionResult.warnings)"
        ),
    )


class StackStableStateResult(BaseModel):
    """Result of waiting for a stack to reach a stable (non-transitional) state."""

    success: bool = Field(
        description="Whether a stable state was reached within timeout"
    )
    status: str = Field(
        description="Final CloudFormation status (or TIMEOUT if timed out)"
    )
    message: Optional[str] = Field(
        default=None,
        description="Human-readable message about the outcome",
    )


class FailureCause(BaseModel):
    """A single root-cause failure from a CloudFormation deployment."""

    resource: str = Field(description="CloudFormation logical resource ID")
    resource_type: str = Field(
        default="",
        description="CloudFormation resource type (e.g. AWS::Lambda::Function)",
    )
    reason: str = Field(description="CloudFormation failure reason string")
    status: str = Field(description="Resource status (e.g. CREATE_FAILED)")
    physical_id: str = Field(
        default="", description="Physical resource ID if available"
    )
    stack: str = Field(description="Stack name containing this failure")
    stack_path: str = Field(
        default="",
        description="Nested stack path (e.g. 'NestedStack1 → NestedStack2')",
    )
    is_cascade: bool = Field(
        default=False,
        description="True if this failure was caused by another failure (not the root cause)",
    )


class FailureAnalysis(BaseModel):
    """Complete failure analysis for a CloudFormation deployment."""

    stack_name: str = Field(description="Top-level stack name")
    root_causes: List[FailureCause] = Field(
        default_factory=list,
        description="Actual root cause failures (actionable errors, excludes cascades)",
    )
    all_failures: List[FailureCause] = Field(
        default_factory=list,
        description="All failed events across main stack and all nested stacks",
    )

    @property
    def cascade_count(self) -> int:
        """Number of cascade/secondary failures (not root causes)."""
        return sum(1 for f in self.all_failures if f.is_cascade)


class BucketInfo(BaseModel):
    """Information about an S3 bucket associated with a CloudFormation stack."""

    logical_id: str = Field(description="CloudFormation logical resource ID")
    bucket_name: str = Field(description="S3 bucket name")
    object_count: int = Field(default=0, description="Number of objects in bucket")
    total_size: int = Field(default=0, description="Total size in bytes")
    size_display: str = Field(
        default="Unknown", description="Human-readable size (e.g. '12.5 MB')"
    )


class CancelUpdateResult(BaseModel):
    """Result of attempting to cancel a stack update."""

    success: bool = Field(
        description="Whether the cancellation was successfully initiated"
    )
    message: Optional[str] = Field(default=None, description="Status message")
    error: Optional[str] = Field(
        default=None, description="Error if cancellation failed"
    )


class OrphanedResourceCleanupResult(BaseModel):
    """Result of cleaning up orphaned AWS resources from deleted IDP stacks."""

    results: Dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Per-resource-type cleanup results (deleted, disabled, updated, "
            "skipped, errors and warnings lists), plus a stack_discovery entry "
            "naming each Region whose stack listing failed part-way"
        ),
    )
    has_errors: bool = Field(
        default=False,
        description="True if any resource type encountered errors",
    )
    has_disabled: bool = Field(
        default=False,
        description="True if any CloudFront distributions were disabled (require re-run after ~15 min)",
    )


class StackResources(BaseModel):
    """Stack resources discovered from CloudFormation."""

    input_bucket: str = Field(alias="InputBucket", description="S3 input bucket name")
    output_bucket: str = Field(
        alias="OutputBucket", description="S3 output bucket name"
    )
    configuration_bucket: Optional[str] = Field(
        alias="ConfigurationBucket", default=None, description="Configuration bucket"
    )
    evaluation_baseline_bucket: Optional[str] = Field(
        alias="EvaluationBaselineBucket", default=None, description="Baseline bucket"
    )
    test_set_bucket: Optional[str] = Field(
        alias="TestSetBucket", default=None, description="Test set bucket"
    )
    document_queue_url: Optional[str] = Field(
        alias="DocumentQueueUrl", default=None, description="SQS queue URL"
    )
    state_machine_arn: Optional[str] = Field(
        alias="StateMachineArn", default=None, description="Step Functions ARN"
    )
    documents_table: Optional[str] = Field(
        alias="DocumentsTable", default=None, description="DynamoDB tracking table"
    )
    hitl_table: Optional[str] = Field(
        alias="HITLTable",
        default=None,
        description="DynamoDB review queues table (empty on a headless stack)",
    )
    section_vector_index: Optional[str] = Field(
        alias="SectionVectorIndex",
        default=None,
        description=(
            "S3 Vectors index of stored section embeddings (empty unless the "
            "stack was deployed with SectionVectorSearch enabled)"
        ),
    )

    model_config = ConfigDict(populate_by_name=True)
