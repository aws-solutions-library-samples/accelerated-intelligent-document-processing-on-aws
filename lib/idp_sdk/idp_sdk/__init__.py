# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
IDP SDK - Python SDK for IDP Accelerator

Provides programmatic access to document processing capabilities.

Example:
    >>> from idp_sdk import IDPClient
    >>>
    >>> # Stack operations
    >>> client = IDPClient()
    >>> client.stack.deploy(stack_name="my-stack", pattern="pattern-2")
    >>>
    >>> # Batch operations
    >>> client = IDPClient(stack_name="my-stack", region="us-west-2")
    >>> result = client.batch.run(source="./documents/")
    >>> status = client.batch.get_status(batch_id=result.batch_id)
    >>>
    >>> # Config operations (no stack required)
    >>> client = IDPClient()
    >>> client.config.create(features="min", output="config.yaml")
"""

from ._core import terraform_stack as _terraform_stack
from ._core.ids import generate_timestamped_id
from ._core.region import resolve_region
from ._core.run_request import (
    build_test_run_input,
    no_stored_labels_warning,
    version_has_stored_labels,
)
from ._core.stack_info import ADAPTIVE_RETRIES, api_resolver_function
from ._core.terraform_deploy import (
    default_pointer_url as default_terraform_pointer_url,
)
from .client import IDPClient
from .exceptions import (
    ChatSessionRefusedError,
    IDPConfigurationError,
    IDPError,
    IDPProcessingError,
    IDPResourceNotFoundError,
    IDPStackError,
    IDPTimeoutError,
    IDPValidationError,
    ReprocessRefusedError,
)
from .models import (
    # Assessment models
    AssessmentConfidenceResult,
    AssessmentFieldConfidence,
    AssessmentFieldGeometry,
    AssessmentGeometryResult,
    AssessmentMetrics,
    AttributeIndexBackfillResult,
    AttributeLookupDocument,
    AttributeLookupResult,
    # Discovery models
    AutoDetectResult,
    AutoDetectSection,
    BaselineInfo,
    BaselineResult,
    # Batch models
    BatchDeletionResult,
    BatchDownloadResult,
    BatchInfo,
    BatchListResult,
    BatchProcessResult,
    BatchReprocessResult,
    BatchRerunResult,
    BatchResult,
    BatchStatus,
    BucketInfo,
    CancelUpdateResult,
    # Chat models
    ChatResponse,
    ChatSession,
    # Config models
    ConfigActivateResult,
    ConfigBootstrapResult,
    ConfigCreateResult,
    ConfigDeleteResult,
    ConfigDownloadResult,
    ConfigListResult,
    ConfigMigrateResult,
    ConfigRevisionInfo,
    ConfigRevisionListResult,
    ConfigSyncBdaResult,
    ConfigUploadResult,
    ConfigValidationResult,
    ConfigVersionInfo,
    DeleteResult,
    DiscoveredClassResult,
    DiscoveryBatchResult,
    DiscoveryResult,
    DocumentBucket,
    # Document models
    DocumentDeletionResult,
    DocumentDownloadResult,
    DocumentHistoryItem,
    DocumentHistoryResult,
    DocumentInfo,
    DocumentListResult,
    DocumentMetadata,
    DocumentReprocessResult,
    DocumentRerunResult,
    # Testing models
    DocumentsAbortedResult,
    DocumentState,
    DocumentStatus,
    DocumentUploadResult,
    # Evaluation models
    EvaluationBaselineListResult,
    EvaluationMetrics,
    EvaluationReport,
    ExecutionsStoppedResult,
    FailureAnalysis,
    FailureCause,
    FieldComparison,
    FitCheckResult,
    ImagePushResult,
    # Manifest models
    LoadTestResult,
    ManifestDocument,
    ManifestResult,
    ManifestValidationResult,
    McpCredential,
    McpCredentialIssued,
    MultiDocDiscoveryResult,
    # Stack models
    OrphanedResourceCleanupResult,
    # Enums
    Pattern,
    # Publish models
    PublishResult,
    ReprocessOption,
    ReprocessStepOption,
    RerunStep,
    ReviewInfo,
    ReviewPolicyFailure,
    ReviewQueueDefinition,
    ReviewQueuePage,
    ReviewReasonEntry,
    ReviewResultEntry,
    # Search models
    SearchCitation,
    SearchDocumentReference,
    SearchResult,
    StackDeletionResult,
    StackDeploymentResult,
    StackMonitorResult,
    StackOperationInProgress,
    StackResources,
    StackStableStateResult,
    StackState,
    StopWorkflowsResult,
    TemplateTransformResult,
    TenantAccessPoint,
    # Tenancy models
    TenantApplyResult,
    TenantAuditFinding,
    TenantAuditResult,
    TenantInfo,
    TenantListResult,
    TenantPlanAction,
    TenantPlanItem,
    TenantPolicyDeployResult,
    TenantPolicyResult,
    TenantUserGrant,
    TenantVerifyCheck,
    TenantVerifyOutcome,
    TenantVerifyResult,
    TerraformMigrationPlanResult,
    TerraformMigrationResource,
    TerraformMigrationStepResult,
    TestComparisonResult,
    TestRunResult,
    UseAsBaselineResult,
    classify_document_state,
)

__version__ = "0.7.1.dev1"

from idp_common.review_queues.statuses import ReviewResult, ReviewStatus  # noqa: E402

__all__ = [
    # Client
    "IDPClient",
    "resolve_region",
    "generate_timestamped_id",
    # Stack lookups: a function of the API-resolver nested stack, and the
    # adaptive retry configuration for clients used against a busy account
    "api_resolver_function",
    "ADAPTIVE_RETRIES",
    # The test runner input a test set run sends, and the stored-labels check
    # on a pinned version, shared with idp-cli
    "build_test_run_input",
    "version_has_stored_labels",
    "no_stored_labels_warning",
    # Exceptions
    "IDPError",
    "IDPConfigurationError",
    "IDPStackError",
    "IDPProcessingError",
    "IDPValidationError",
    "IDPResourceNotFoundError",
    "IDPTimeoutError",
    "ReprocessRefusedError",
    "ChatSessionRefusedError",
    # Terraform: the latest-module pointer beside a template URL
    "default_terraform_pointer_url",
    # Enums
    "StackState",
    "DocumentState",
    "DocumentBucket",
    "Pattern",
    "RerunStep",
    # State classification
    "classify_document_state",
    # Publish models
    "ImagePushResult",
    "PublishResult",
    "TemplateTransformResult",
    # Stack models
    "StackDeploymentResult",
    "StackDeletionResult",
    "StackResources",
    "StackOperationInProgress",
    "StackMonitorResult",
    "StackStableStateResult",
    "FailureCause",
    "FailureAnalysis",
    "BucketInfo",
    "CancelUpdateResult",
    "OrphanedResourceCleanupResult",
    # Batch models
    "BatchResult",
    "BatchProcessResult",
    "BatchStatus",
    "BatchInfo",
    "BatchListResult",
    "BatchRerunResult",
    "BatchReprocessResult",
    "BatchDownloadResult",
    "BatchDeletionResult",
    # Chat models
    "ChatResponse",
    "ChatSession",
    # Document models
    "DocumentStatus",
    "ReviewInfo",
    "ReviewPolicyFailure",
    "ReviewReasonEntry",
    "ReviewResult",
    "ReviewResultEntry",
    "ReviewStatus",
    "ReviewQueueDefinition",
    "ReviewQueuePage",
    "DocumentUploadResult",
    "DocumentDownloadResult",
    "DocumentHistoryItem",
    "DocumentHistoryResult",
    "DocumentRerunResult",
    "DocumentReprocessResult",
    "ReprocessOption",
    "ReprocessStepOption",
    "DocumentDeletionResult",
    "DocumentMetadata",
    "DocumentInfo",
    "DocumentListResult",
    # Evaluation models
    "EvaluationReport",
    "EvaluationMetrics",
    "EvaluationBaselineListResult",
    "BaselineResult",
    "BaselineInfo",
    "FieldComparison",
    "DeleteResult",
    "UseAsBaselineResult",
    "FitCheckResult",
    # Assessment models
    "AssessmentConfidenceResult",
    "AssessmentFieldConfidence",
    "AssessmentGeometryResult",
    "AssessmentFieldGeometry",
    "AssessmentMetrics",
    "AttributeIndexBackfillResult",
    "AttributeLookupDocument",
    "AttributeLookupResult",
    # Search models
    "SearchResult",
    "SearchCitation",
    "SearchDocumentReference",
    # Config models
    "ConfigCreateResult",
    "ConfigMigrateResult",
    "ConfigValidationResult",
    "ConfigDownloadResult",
    "ConfigUploadResult",
    "ConfigActivateResult",
    "ConfigVersionInfo",
    "ConfigListResult",
    "ConfigBootstrapResult",
    "ConfigDeleteResult",
    "ConfigSyncBdaResult",
    "ConfigRevisionInfo",
    "ConfigRevisionListResult",
    # Discovery models
    "DiscoveryResult",
    "DiscoveryBatchResult",
    "AutoDetectResult",
    "AutoDetectSection",
    "DiscoveredClassResult",
    "MultiDocDiscoveryResult",
    # Manifest models
    "ManifestDocument",
    "ManifestResult",
    "ManifestValidationResult",
    # Testing models
    "StopWorkflowsResult",
    "ExecutionsStoppedResult",
    "DocumentsAbortedResult",
    "LoadTestResult",
    "TestRunResult",
    "TestComparisonResult",
    # Tenancy models
    "TenantApplyResult",
    "TenantAuditFinding",
    "TenantAuditResult",
    "TenantInfo",
    "TenantListResult",
    "TenantPlanAction",
    "TenantPlanItem",
    "TenantAccessPoint",
    "TenantPolicyDeployResult",
    "TerraformMigrationPlanResult",
    "TerraformMigrationResource",
    "TerraformMigrationStepResult",
    "TenantPolicyResult",
    "TenantVerifyCheck",
    "TenantVerifyOutcome",
    "TenantUserGrant",
    "McpCredential",
    "McpCredentialIssued",
    "TenantVerifyResult",
]

# Lets every CloudFormation lookup by --stack-name resolve a Terraform
# deployment through its label stack. See _core/terraform_stack.py.
_terraform_stack.install()
