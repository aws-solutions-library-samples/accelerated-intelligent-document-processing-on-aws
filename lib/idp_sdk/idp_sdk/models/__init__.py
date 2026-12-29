# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""IDP SDK Models - Pydantic models for typed responses."""

from idp_common.review_queues.statuses import ReviewResult, ReviewStatus  # noqa: E402

from .assessment import (
    AssessmentConfidenceResult,
    AssessmentFieldConfidence,
    AssessmentFieldGeometry,
    AssessmentGeometryResult,
    AssessmentMetrics,
)
from .attributes import (
    AttributeIndexBackfillResult,
    AttributeLookupDocument,
    AttributeLookupResult,
)
from .base import (
    DocumentBucket,
    DocumentState,
    Pattern,
    RerunStep,
    StackState,
    classify_document_state,
)
from .batch import (
    BatchDeletionResult,
    BatchDownloadResult,
    BatchInfo,
    BatchListResult,
    BatchProcessResult,
    BatchReprocessResult,
    BatchRerunResult,
    BatchResult,
    BatchStatus,
)
from .chat import ChatResponse, ChatSession
from .config import (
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
)
from .discovery import (
    AutoDetectResult,
    AutoDetectSection,
    DiscoveredClassResult,
    DiscoveryBatchResult,
    DiscoveryResult,
    MultiDocDiscoveryResult,
)
from .document import (
    DocumentDeletionResult,
    DocumentDownloadResult,
    DocumentInfo,
    DocumentListResult,
    DocumentMetadata,
    DocumentReprocessResult,
    DocumentRerunResult,
    DocumentStatus,
    DocumentUploadResult,
    ReprocessOption,
    ReprocessStepOption,
    ReviewInfo,
    ReviewPolicyFailure,
    ReviewResultEntry,
)
from .document_history import DocumentHistoryItem, DocumentHistoryResult
from .evaluation import (
    BaselineInfo,
    BaselineResult,
    DeleteResult,
    EvaluationBaselineListResult,
    EvaluationMetrics,
    EvaluationReport,
    FieldComparison,
    UseAsBaselineResult,
)
from .fit_check import FitCheckResult
from .manifest import ManifestDocument, ManifestResult, ManifestValidationResult
from .mcp import McpCredential, McpCredentialIssued
from .publish import (
    BackfillResult,
    BackfillTarget,
    ImagePushResult,
    PublishResult,
    ThirdPartySourcesResult,
    TemplateTransformResult,
)
from .review_queues import ReviewQueueDefinition, ReviewQueuePage, ReviewReasonEntry
from .search import SearchCitation, SearchDocumentReference, SearchResult
from .stack import (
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
from .tenancy import (
    TenantAccessPoint,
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
)
from .terraform import (
    TerraformMigrationPlanResult,
    TerraformMigrationResource,
    TerraformMigrationStepResult,
)
from .testing import (
    DocumentsAbortedResult,
    ExecutionsStoppedResult,
    LoadTestResult,
    StopWorkflowsResult,
    TestComparisonResult,
    TestRunResult,
)

__all__ = [
    # Enums
    "StackState",
    "DocumentState",
    "DocumentBucket",
    "Pattern",
    "RerunStep",
    # State classification
    "classify_document_state",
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
    # Chat models
    "ChatResponse",
    "ChatSession",
    "BatchReprocessResult",
    "BatchDownloadResult",
    "BatchDeletionResult",
    # Document models
    "DocumentStatus",
    "ReviewInfo",
    "ReviewPolicyFailure",
    "ReviewReasonEntry",
    "ReviewResult",
    "ReviewResultEntry",
    "ReviewStatus",
    "DocumentUploadResult",
    "DocumentDownloadResult",
    "DocumentRerunResult",
    "DocumentReprocessResult",
    "ReprocessOption",
    "ReprocessStepOption",
    "DocumentDeletionResult",
    "DocumentMetadata",
    "DocumentInfo",
    "DocumentListResult",
    # Config models
    "ConfigCreateResult",
    "ConfigMigrateResult",
    "ConfigValidationResult",
    "ConfigDownloadResult",
    "ConfigUploadResult",
    "ConfigActivateResult",
    "ConfigVersionInfo",
    "ConfigListResult",
    "ConfigRevisionInfo",
    "ConfigRevisionListResult",
    "ConfigBootstrapResult",
    "ConfigDeleteResult",
    "ConfigSyncBdaResult",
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
    # Search models
    "SearchResult",
    "SearchCitation",
    "SearchDocumentReference",
    # Evaluation models
    "BaselineResult",
    "BaselineInfo",
    "EvaluationBaselineListResult",
    "EvaluationReport",
    "FieldComparison",
    "EvaluationMetrics",
    "UseAsBaselineResult",
    "FitCheckResult",
    "DeleteResult",
    # Publish models
    "ImagePushResult",
    "PublishResult",
    "BackfillResult",
    "BackfillTarget",
    "ThirdPartySourcesResult",
    "TemplateTransformResult",
    # Assessment models
    "AssessmentConfidenceResult",
    "AssessmentFieldConfidence",
    "AssessmentGeometryResult",
    "AssessmentFieldGeometry",
    "AssessmentMetrics",
    "AttributeIndexBackfillResult",
    "AttributeLookupDocument",
    "AttributeLookupResult",
    # Document history models
    "DocumentHistoryItem",
    "DocumentHistoryResult",
    # Review queue models
    "ReviewQueueDefinition",
    "ReviewQueuePage",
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
