// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { getDocumentConfidenceAlertCount } from './confidence-alerts-utils';
import { getDocumentProcessingIssueCount, type ProcessingIssue } from './processing-issues-utils';
import { resolveMissingRequiredFieldCount } from './missing-required-fields-utils';
import { parseMetering, parseHITLReviewHistory } from '../../graphql/awsjson-parsers';
import { isHitlReviewFinished } from './review-status';
import { parseCallerAttributes } from './caller-attributes';

/** The routing rule that placed a document in its review queue; `ruleId` is empty for the table's default outcome. */
export interface ReviewRoutedBy {
  tableId: string;
  ruleId: string;
  ruleLabel: string;
  /** The reason the routing rule gave, with the document's values; empty for a document placed before routing rules had one. */
  reason: string;
  /** How many policy rules the document failed when it was placed. */
  policyFailureCount: number;
}

const textOf = (value: unknown): string => (typeof value === 'string' ? value : '');
const countOf = (value: unknown): number => (typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : 0);

/**
 * The document's `ReviewRoutedBy` (AWSJSON text, or the object it parses to); null when
 * the document carries none, or something that is not a routing decision.
 */
export const parseReviewRoutedBy = (raw: unknown): ReviewRoutedBy | null => {
  let value = raw;
  if (typeof raw === 'string') {
    try {
      value = JSON.parse(raw);
    } catch {
      return null;
    }
  }
  if (!value || typeof value !== 'object') return null;
  const { tableId, ruleId, ruleLabel, reason, policyFailureCount } = value as Record<string, unknown>;
  // A decision names its table; the rule is empty when the default outcome applied.
  if (typeof tableId !== 'string' || !tableId) return null;
  return {
    tableId,
    ruleId: textOf(ruleId),
    ruleLabel: textOf(ruleLabel),
    reason: textOf(reason).trim(),
    policyFailureCount: countOf(policyFailureCount),
  };
};

interface DocumentApiItem {
  ObjectKey: string;
  ObjectStatus?: string;
  InitialEventTime?: string;
  QueuedTime?: string;
  WorkflowStartTime?: string;
  CompletionTime?: string;
  WorkflowExecutionArn?: string;
  WorkflowStatus?: string;
  Sections?: Record<string, unknown>[];
  Pages?: Record<string, unknown>[];
  PageCount?: number;
  Metering?: string;
  EvaluationReportUri?: string;
  EvaluationStatus?: string;
  SummaryReportUri?: string;
  RuleValidationResultUri?: string;
  ListPK?: string;
  ListSK?: string;
  HITLStatus?: string;
  HITLReviewURL?: string;
  HITLTriggered?: boolean;
  HITLSectionsPending?: string[];
  HITLSectionsCompleted?: string[];
  HITLSectionsSkipped?: string[];
  HITLReviewOwner?: string;
  HITLReviewOwnerEmail?: string;
  HITLReviewedBy?: string;
  HITLReviewedByEmail?: string;
  HITLReviewHistory?: string | Record<string, unknown>[];
  /** The review queue the document is, or was last, in: its id and its name. */
  ReviewQueue?: string | null;
  ReviewQueueName?: string | null;
  /** The routing rule that placed it there (AWSJSON): `{tableId, ruleId, ruleLabel, reason, policyFailures, policyFailureCount}`. */
  ReviewRoutedBy?: string | Record<string, unknown> | null;
  /** The latest review result: its value, the reason's key and label, and a reroute's target. */
  ReviewResult?: string | null;
  ReviewReason?: string | null;
  ReviewReasonLabel?: string | null;
  ReviewTarget?: string | null;
  ConfidenceAlertCount?: number;
  MissingRequiredFieldCount?: number | null;
  ProcessingIssueCount?: number;
  ConfigVersion?: string;
  ConfigRevision?: number | null;
  // Malware-scan verdict, written by the ingest gate for every scanned document.
  // Absent on every document from a stack with malware scanning disabled, and on
  // documents uploaded before it was enabled — `getMalwareScanView` reads that
  // absence as "say nothing", so the UI surfaces appear only when the feature is
  // on rather than showing a column of N/A.
  //
  // ⚠️ These reach the browser WITHOUT being named in a `.graphql` operation
  // document. The REST client parses only the field name out of the query string
  // (`src/ui/src/api/rest-client.ts`) and the dispatcher's `getDocument` returns
  // the raw tracking-table item, so the selection set is not a filter. They are
  // declared here because this mapper is where the API shape is written down,
  // not because the codegen knows about them.
  MalwareScanStatus?: string;
  MalwareScanResult?: string;
  MalwareScanThreat?: string;
  MalwareScanReasons?: string[];
  MalwareScanTime?: string;
  ConfigSource?: string;
  ConfigMappingPrefix?: string;
  ConfigAssignmentError?: string;
  /**
   * Issues recorded on the document rather than on a section. Only ingest writes
   * these: a warning that the configuration prefix mappings could not be read, so
   * the document was processed with no mapping applied.
   */
  ProcessingIssues?: ProcessingIssue[] | null;
  /**
   * Caller-supplied document attributes, snapshotted at intake (#1851). Absent
   * for a document uploaded without any. Untrusted input: rendered as text only.
   */
  DocumentAttributes?: Record<string, unknown> | string | null;
  /** getDocument only: a Test Studio run submitted the document (computed by the API, not stored). */
  IsTestRunDocument?: boolean | null;
}

// Helper function to determine Review Status without nested ternaries
const getHitlStatus = (status: string | undefined): string => {
  if (!status || status === 'N/A') {
    return 'N/A';
  }
  return status;
};

/* Maps document attributes from API to a format that can be used in tables and panel */

const mapDocumentsAttributes = (documents: DocumentApiItem[]): Record<string, unknown>[] => {
  return documents.map((item) => {
    const {
      ObjectKey: objectKey,
      ObjectStatus: objectStatus,
      InitialEventTime: initialEventTime,
      QueuedTime: queuedTime,
      WorkflowStartTime: workflowStartTime,
      CompletionTime: completionTime,
      WorkflowExecutionArn: workflowExecutionArn,
      WorkflowStatus: workflowStatus,
      Sections: sections,
      Pages: pages,
      PageCount: pageCount,
      Metering: meteringJson,
      EvaluationReportUri: evaluationReportUri,
      EvaluationStatus: evaluationStatus,
      SummaryReportUri: summaryReportUri,
      RuleValidationResultUri: ruleValidationResultUri,
      ListPK: listPK,
      ListSK: listSK,
      HITLStatus: hitlStatus,
      HITLReviewURL: hitlReviewURL,
      ConfigVersion: configVersion,
      ConfigRevision: configRevision,
      ConfigSource: configSource,
      ConfigMappingPrefix: configMappingPrefix,
      ConfigAssignmentError: configAssignmentError,
    } = item;

    // Extract HITL sections arrays
    const hitlSectionsPending = item.HITLSectionsPending || [];
    const hitlSectionsCompleted = item.HITLSectionsCompleted || [];
    const hitlSectionsSkipped = item.HITLSectionsSkipped || [];
    const hitlReviewOwner = item.HITLReviewOwner || '';
    const hitlReviewOwnerEmail = item.HITLReviewOwnerEmail || '';
    const hitlReviewedBy = item.HITLReviewedBy || '';
    const hitlReviewedByEmail = item.HITLReviewedByEmail || '';
    // HITLReviewHistory comes as AWSJSON (string), parse with typed parser
    const hitlReviewHistory = parseHITLReviewHistory(item.HITLReviewHistory as string);
    const reviewRoutedBy = parseReviewRoutedBy(item.ReviewRoutedBy);

    const formatDate = (timestamp: string | undefined): string => {
      return timestamp && timestamp !== '0' ? new Date(timestamp).toISOString() : '';
    };

    const getDuration = (end: string | undefined, start: string | undefined): string => {
      if (!end || end === '0' || !start || start === '0') return '';
      const duration = new Date(end).getTime() - new Date(start).getTime();
      return `${Math.floor(duration / 60000)}:${String(Math.floor((duration / 1000) % 60)).padStart(2, '0')}`;
    };

    // Parse metering data if available
    const metering = parseMetering(meteringJson);

    // Calculate confidence alert count
    // Prefer the server-side computed ConfidenceAlertCount (from GSI) when Sections are not available
    const apiConfidenceAlertCount = item.ConfidenceAlertCount;
    const confidenceAlertCount =
      apiConfidenceAlertCount != null && apiConfidenceAlertCount > 0
        ? apiConfidenceAlertCount
        : getDocumentConfidenceAlertCount((sections ?? null) as Parameters<typeof getDocumentConfidenceAlertCount>[0]);

    // Processing-issue count: prefer the server-side ProcessingIssueCount (GSI /
    // getDocument), else derive from the sections' ProcessingIssues arrays, else
    // null. A list row carries no Sections, so a row whose index entry lacks the
    // count (served while the list index backfills, or written before the count
    // existed) has nothing to derive from, and a 0 would be a claim it cannot make.
    const apiProcessingIssueCount = item.ProcessingIssueCount;
    const processingIssueCount =
      apiProcessingIssueCount != null
        ? apiProcessingIssueCount
        : Array.isArray(sections)
          ? getDocumentProcessingIssueCount(sections as Parameters<typeof getDocumentProcessingIssueCount>[0])
          : null;

    // Missing required fields (#1527): the stored count when present, else the
    // sum of the sections' lists, else null — a list row whose index entry lacks
    // the count carries neither, and a 0 there would claim something it cannot know.
    const missingRequiredFieldCount = resolveMissingRequiredFieldCount(
      item.MissingRequiredFieldCount,
      (sections ?? null) as Parameters<typeof resolveMissingRequiredFieldCount>[1],
    );

    // Extract HITL metadata - use HITLTriggered from backend, fallback to status check
    const hitlTriggered = item.HITLTriggered === true || (hitlStatus && hitlStatus !== 'N/A');
    // Finished means completed, skipped, or (for a queue review) rejected.
    const hitlCompleted = isHitlReviewFinished(hitlStatus);

    // Create a unique ID combining PK and SK for proper row tracking
    const uniqueId = listPK && listSK ? `${listPK}#${listSK}` : objectKey;

    const mapping = {
      uniqueId,
      objectKey,
      objectStatus,
      initialEventTime: formatDate(initialEventTime),
      queuedTime: formatDate(queuedTime),
      workflowStartTime: formatDate(workflowStartTime),
      completionTime: formatDate(completionTime),
      workflowExecutionArn,
      executionArn: workflowExecutionArn, // Add executionArn for Step Functions flow viewer
      workflowStatus,
      duration: getDuration(completionTime, initialEventTime),
      sections,
      pages:
        pages?.map((page) => ({
          ...page,
          TextConfidenceUri: page.TextConfidenceUri || null,
        })) || [],
      pageCount,
      metering,
      evaluationReportUri,
      evaluationStatus,
      summaryReportUri,
      ruleValidationResultUri,
      confidenceAlertCount,
      missingRequiredFieldCount,
      processingIssueCount,
      listPK,
      listSK,
      hitlTriggered,
      hitlReviewURL,
      hitlCompleted,
      hitlStatus: getHitlStatus(hitlStatus),
      hitlSectionsPending,
      hitlSectionsCompleted,
      hitlSectionsSkipped,
      hitlReviewOwner,
      hitlReviewOwnerEmail,
      hitlReviewedBy,
      hitlReviewedByEmail,
      hitlReviewHistory,
      reviewQueue: item.ReviewQueue || null,
      reviewQueueName: item.ReviewQueueName || null,
      reviewRoutedBy,
      reviewResult: item.ReviewResult || null,
      reviewReason: item.ReviewReason || null,
      reviewReasonLabel: item.ReviewReasonLabel || null,
      reviewTarget: item.ReviewTarget || null,
      configVersion,
      configRevision,
      malwareScanStatus: item.MalwareScanStatus,
      malwareScanResult: item.MalwareScanResult,
      malwareScanThreat: item.MalwareScanThreat,
      malwareScanReasons: item.MalwareScanReasons || [],
      malwareScanTime: item.MalwareScanTime,
      configSource,
      configMappingPrefix,
      configAssignmentError,
      documentProcessingIssues: (item.ProcessingIssues ?? []).filter(Boolean),
      callerAttributes: parseCallerAttributes(item.DocumentAttributes),
      isTestRunDocument: item.IsTestRunDocument === true,
    };

    return mapping;
  });
};

export default mapDocumentsAttributes;
