// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
/* eslint-disable react/no-array-index-key */
import React, { useState, useMemo, useEffect, useRef } from 'react';
import {
  defineMessages,
  FormattedMessage,
  useIntl,
  type IntlShape,
  type MessageDescriptor,
  type MessageTag,
  type NoMessageValues,
} from 'react-intl';
import { generateClient } from '../../api/client-shim';
import { calculateCapacity as calculateCapacityOp } from '../../graphql/generated';
import {
  Container,
  Header,
  SpaceBetween,
  Box,
  Button,
  ButtonDropdown,
  FormField,
  Input,
  Select,
  Table,
  Alert,
  Cards,
  ColumnLayout,
  Badge,
  Flashbar,
  ExpandableSection,
} from '@cloudscape-design/components';
import useConfiguration from '../../hooks/use-configuration';
import { blueprintService, blueprintServiceName, isBlueprintMeteringKey, usesAwsBlueprints } from '../../utils/blueprint-mode';
import useConfigurationVersions from '../../hooks/use-configuration-versions';
import useUserRole from '../../hooks/use-user-role';
import { describeServerText } from '../../hooks/utils/graphql-error';
import useSettingsContext from '../../contexts/settings';
import { ConsoleLogger } from 'aws-amplify/utils';
import useDocumentsContext from '../../contexts/documents';
import { documentsBeyondCap, documentsNeedingDetail, fetchInChunks, MAX_DOCUMENTS_TO_DETAIL, withDetails } from './populate-sources';
import type { Document as UIDocument, Section } from '../../types/documents';
import DocumentPickerModal from './DocumentPickerModal';
import {
  buildCapacityPlanCsv,
  buildDocumentConfigsCsv,
  buildQuotaCsv,
  buildScheduleCsv,
  downloadCsv,
  fileNumber,
  METRIC_LABELS,
  QUOTA_TEXT,
  STEP_NAMES,
  type AggregatedModelQuota,
  type CapacityMetric,
  type DocumentConfig,
  type QuotaRequirement,
  type TimeSlot,
} from './CapacityPlanningLayout.export';
import { statusLabel } from '../common/object-status-renderer';
import { QUOTA_NOT_READ_PREFIX, quotaNotReadWarnings } from './quota-warnings';
import DateRangeModal from '../common/DateRangeModal';
import NoConfigProfilesInScopeAlert from '../common/NoConfigProfilesInScopeAlert';
import { phaseMessages } from '../common/phase-labels';
import { parseMetering } from '../../graphql/awsjson-parsers';
import { chooseOpeningProfile, isProfileReadable } from '../../utils/readable-profile';
import { classificationModelOf } from '../../utils/classification-config';
import { useFormatters } from '../../i18n/format';
import { countLlmComparisons, escalationModelOf, evaluationModelOf } from './demand-lines';
import { getRuntimeConfig, UI_CONSTANTS } from '../../runtime-config';
import {
  colorBackgroundCellShaded,
  colorBackgroundProgressBarDefault,
  colorBorderDividerDefault,
  colorChartsPaletteCategorical1,
  colorChartsPaletteCategorical2,
  colorChartsPaletteCategorical3,
  colorChartsPaletteCategorical4,
  colorChartsPaletteCategorical5,
  colorChartsStatusMedium,
  colorChartsThresholdNegative,
  colorTextAccent,
  colorTextBodyDefault,
  colorTextBodySecondary,
  colorTextEmpty,
  colorTextStatusError,
  colorTextStatusInactive,
  colorTextStatusSuccess,
} from '@cloudscape-design/design-tokens';

// The split-then-classify strategy meters its halves as Splitting and
// SectionClassification instead of Classification; all three are the
// classification step.

const logger = new ConsoleLogger('CapacityPlanningLayout');
// What the capacity calculator calls the pattern, and the placeholders it is given while the
// deployment settings load. Keys the page tests for, never shown.
const PATTERN_UNIFIED = 'PATTERN-2';
const PATTERN_LOADING = 'LOADING...';
// A new line, which a message takes as an argument ({br}) so its text holds no run of white space.
const LINE_BREAK = '\n';
// Key of a schedule row with no document type, in the per-type lookups.
const NO_DOCUMENT_TYPE = 'Other';
const CLASSIFICATION_METERING_PREFIXES = ['Classification/', 'Splitting/', 'SectionClassification/'];

// Type definitions for configuration and state
interface Configuration {
  ocr?: { backend?: string; model_id?: string; model?: string };
  classification?: { model?: string };
  extraction?: {
    model?: string;
    // v0.6: confidence assessment (model + granular) lives under extraction
    confidence?: { enabled?: boolean; model?: string; granular?: { enabled?: boolean } };
    validation?: { enabled?: boolean; fail_action?: string; escalation_model?: string | null };
  };
  evaluation?: { enabled?: boolean; llm_method?: { model?: string } };
  assessment?: { enabled?: boolean; model?: string; granular?: { enabled?: boolean } };
  summarization?: { model?: string };
  classes?: Array<{
    name?: string;
    $id?: string;
    'x-aws-idp-document-type'?: string;
    description?: string;
  }>;
  [key: string]: unknown;
}

interface ProcessingConfig {
  timeSlots: TimeSlot[];
  maxLatency: string;
  // Percent of documents assumed to escalate when metering cannot measure it;
  // empty means the planner's stated default.
  escalationRate?: string;
}

interface LatencyDistribution {
  p50?: string;
  p75?: string;
  p90?: string;
  p95?: string;
  p99?: string;
  baseLatency?: string;
  queueLatency?: string;
  totalLatency?: string;
  exceedsLimit?: boolean;
  maxAllowed?: string;
  actualProcessingTime?: string;
  dataSource?: string;
  quotaOverloaded?: boolean;
  [key: string]: unknown;
}

// A result the page built itself (no usable answer from the service) carries a code, not text:
// the text and the metric labels are made at render time, in the language then chosen.
type ClientErrorCode =
  | 'missingOcrTokens'
  | 'missingConfiguration'
  | 'deploymentNotDetected'
  | 'noDocumentConfigurations'
  | 'zeroDocsPerHour'
  | 'calculationFailed'
  | 'serviceUnavailable'
  | 'serviceError';

interface CapacityResult {
  success: boolean;
  clientError?: ClientErrorCode;
  errorMessage?: string;
  metrics?: CapacityMetric[];
  quotaRequirements?: QuotaRequirement[];
  latencyDistribution?: LatencyDistribution;
  calculationDetails?: Record<string, unknown>;
  recommendations?: string[];
}

interface Notification {
  id: string;
  type: string;
  content: React.ReactNode;
  header?: string;
  dismissible: boolean;
  onDismiss: () => void;
}

interface RecentDocument {
  ObjectKey: string;
  documentClass: string;
  documentClasses?: string[];
  isMultiClass?: boolean;
  InitialEventTime?: string;
  ObjectStatus?: string;
  metering: Record<string, number>;
}

interface MeteringMetrics {
  totalTokens?: number;
  inputTokens?: number;
  outputTokens?: number;
  requests?: number;
  pages?: number;
  pageCount?: number;
  PageCount?: number;
  [key: string]: unknown;
}

interface HourlyBreakdown {
  hour: number;
  ocrTokens: number;
  classificationTokens: number;
  extractionTokens: number;
  summarizationTokens: number;
  assessmentTokens: number;
  totalTokens: number;
  documentTypes?: string[];
}

interface SelectOption {
  label: string;
  value: string;
  description?: string;
  disabled?: boolean;
}

const escalationRateMessages = defineMessages<{ label: NoMessageValues; description: NoMessageValues; placeholder: NoMessageValues }>({
  label: {
    id: 'capacityPlanning.escalationRate.label',
    defaultMessage: 'Escalation rate when not measured (%)',
    description:
      'Label of an optional number field on the capacity planning page, shown only when extraction validation failures are re-extracted with an escalation model.',
  },
  description: {
    id: 'capacityPlanning.escalationRate.description',
    defaultMessage:
      'Share of documents assumed to fail validation and be re-extracted with the escalation model. Used only until enough processed documents are available to measure the rate from metering. The results say which rate was used.',
    description: 'Help text under the escalation rate field on the capacity planning page.',
  },
  placeholder: {
    id: 'capacityPlanning.escalationRate.placeholder',
    defaultMessage: 'Default: 15',
    description: 'Placeholder of the empty escalation rate field. 15 is the percentage the planner uses when the field is left empty.',
  },
});

// Its own component so that `useIntl` runs only when escalation is on.
const EscalationRateField = ({ value, onChange }: { value: string; onChange: (value: string) => void }) => {
  const intl = useIntl();
  return (
    <FormField
      label={<FormattedMessage {...escalationRateMessages.label} />}
      description={<FormattedMessage {...escalationRateMessages.description} />}
    >
      <Input
        type="number"
        value={value}
        onChange={({ detail }) => {
          const parsed = parseFloat(detail.value);
          if (detail.value === '' || (!Number.isNaN(parsed) && parsed >= 0 && parsed <= 100)) {
            onChange(detail.value);
          }
        }}
        placeholder={intl.formatMessage(escalationRateMessages.placeholder)}
        inputMode="decimal"
      />
    </FormField>
  );
};

const quotaWarningMessages = defineMessages<{ header: NoMessageValues; body: NoMessageValues }>({
  header: {
    id: 'capacityPlanning.quotaNotRead.header',
    defaultMessage: 'Some Bedrock quotas could not be read',
    description:
      'Heading of a warning shown above the capacity results when the service could not read one or more Bedrock model quotas from AWS Service Quotas.',
  },
  body: {
    id: 'capacityPlanning.quotaNotRead.body',
    defaultMessage: 'The quota analysis below leaves out the steps that use these models.',
    description:
      'Text under that heading, above the list of models whose quota could not be read. Each list item comes from the server untranslated.',
  },
});

const blueprintModeMessages = defineMessages<{
  notSupported: { readonly service: string; readonly strong: MessageTag; readonly code: MessageTag };
  noQuotaCause: NoMessageValues;
}>({
  notSupported: {
    id: 'capacityPlanning.blueprintMode.notSupported',
    defaultMessage:
      '<strong>⚠️ Blueprint mode is not supported.</strong> This configuration profile processes documents with {service} (<code>use_aws_blueprints: true</code>). Capacity planning sizes the Pipeline mode steps (OCR, Classification, Extraction, Assessment, Summarization) only, so its quota requirements do not apply to this profile, and Calculate Capacity Requirements is disabled.',
    description:
      'Warning on the Capacity Planning page when the chosen configuration profile is in Blueprint mode. {service} is the AWS service the profile selects: Amazon Bedrock Data Automation or Amazon Textract Insights. <code> marks a configuration setting, which stays as is. "Calculate Capacity Requirements" names a button.',
  },
  noQuotaCause: {
    id: 'capacityPlanning.blueprintMode.noQuotaCause',
    defaultMessage: 'The configuration profile runs in Blueprint mode, which capacity planning does not support',
    description: 'One item of the list of possible causes when the capacity calculation returned no quota requirements.',
  },
});

const strongChunks = (chunks: React.ReactNode[]): React.JSX.Element => <strong>{chunks}</strong>;
const codeChunks = (chunks: React.ReactNode[]): React.JSX.Element => <code>{chunks}</code>;
const lineChunks = (chunks: React.ReactNode[]): React.JSX.Element => <div>{chunks}</div>;

// A step's name wraps in the token table's header instead of being cut, as « Évaluation de la
// confiance » would be; the table's headers do not wrap on their own.
const WRAPPING_HEADER: React.CSSProperties = { whiteSpace: 'normal' };

// The model line under a step's name wraps too, anywhere in the model ID if it must: « Modèle :
// us.amazon.nova-pro-v1:0 » needs 180 px and "Model: us.amazon.nova-pro-v1:0" 170, and with the
// navigation open at 1,600 px the column gave it 94, so both were cut at the model ID.
const MODEL_LINE: React.CSSProperties = {
  fontSize: '0.8em',
  color: colorTextBodySecondary,
  fontWeight: 'normal',
  whiteSpace: 'normal',
  overflowWrap: 'anywhere',
};

// The least width of each step's token column: its French placeholder's width at the default font,
// plus the 81 px the number field leaves out of the column (the cell's padding, its own, and the
// 15 px Chrome keeps for its spin buttons), plus 4 px to spare. The columns shared what the other
// columns left, 134 px each with the navigation open at 1,600 px, which cut every placeholder in
// both languages. They still share any room beyond these widths; with none, the table scrolls
// sideways. The English "Summarization tokens" (147 px) is wider than its French and still cut.
const TOKEN_COLUMN_MIN_WIDTH = {
  ocrTokens: 157, // « Jetons OCR », 72 px ("OCR tokens", 76, fits too)
  classificationTokens: 232, // « Jetons de classification », 147 px
  extractionTokens: 206, // « Jetons d’extraction », 121 px
  assessmentTokens: 309, // « Jetons d’évaluation de la confiance », 224 px
  summarizationTokens: 207, // « Jetons de synthèse », 122 px
};

/**
 * The maximum latency in minutes, as shown beside its input: the text with one decimal, and that
 * same rounded number for the plural, so 119 seconds reads « 2,0 minutes », not « 2,0 minute ».
 * `toFixed` rounds as the formatter does, from the number's exact value.
 */
export const latencyInMinutes = (
  seconds: string,
  formatFixed: (value: number, fractionDigits: number) => string,
): { minutes: string; count: number } => {
  const count = Number((parseFloat(seconds) / 60).toFixed(1));
  return { minutes: formatFixed(count, 1), count };
};

// Its own component so that `useIntl` runs only for a Blueprint-mode profile.
const BlueprintModeNotSupported = ({ configuration }: { configuration: Record<string, unknown> | null }): React.JSX.Element => {
  const intl = useIntl();
  return (
    <FormattedMessage
      {...blueprintModeMessages.notSupported}
      values={{ service: blueprintServiceName(blueprintService(configuration), intl), strong: strongChunks, code: codeChunks }}
    />
  );
};

const populateMessages = defineMessages<{
  stillLoading: NoMessageValues;
  noneInPeriod: NoMessageValues;
  noDocumentsHeader: NoMessageValues;
  samplingNote: { readonly readCount: number; readonly olderCount: number };
  skippedUnreadable: { readonly unreadable: number; readonly total: number };
  skippedHeader: NoMessageValues;
  noMeteringTitle: NoMessageValues;
  statusBreakdown: NoMessageValues;
  statusCount: { readonly status: string; readonly count: number };
  missingMetering: NoMessageValues;
  noMeteringHeader: NoMessageValues;
  noClassification: { readonly documentKey: string };
  unknownValidation: NoMessageValues;
  skippedCount: { readonly count: number };
  moreErrors: { readonly count: number };
  singleClassNote: NoMessageValues;
  validationHeader: NoMessageValues;
  processingFailed: NoMessageValues;
  processingErrorHeader: NoMessageValues;
  multiPopulated: { readonly documentKey: string; readonly strong: MessageTag };
  multiRows: { readonly count: number; readonly classes: string };
  multiWarning: NoMessageValues;
  multiHeader: NoMessageValues;
  singlePopulated: { readonly documentKey: string };
  singleHeader: { readonly documentType: string };
  manyPopulated: { readonly count: number; readonly strong: MessageTag };
  manyMulti: { readonly count: number };
  manyWarning: NoMessageValues;
  manyHeader: NoMessageValues;
  manySuccess: { readonly count: number };
  notConfigured: NoMessageValues;
  selectDocumentType: NoMessageValues;
  noTypesConfigured: NoMessageValues;
  addTypesInConfig: NoMessageValues;
  typeProcessing: { readonly documentType: string };
  configureSchedule: { readonly documentType: string };
  addTypesInTokens: NoMessageValues;
  configureTypesFirst: NoMessageValues;
  noTypesHeader: NoMessageValues;
}>({
  stillLoading: {
    id: 'capacityPlanning.populate.stillLoading',
    defaultMessage: 'Documents are still loading. Try again in a moment.',
    description:
      'Warning notification on the Capacity Planning page after "Populate tokens from Documents" when the document list has not finished loading.',
  },
  noneInPeriod: {
    id: 'capacityPlanning.populate.noneInPeriod',
    defaultMessage: 'No processed documents were found in the Document List period. Choose a longer period there, then try again.',
    description:
      'Warning notification on the Capacity Planning page after "Populate tokens from Documents" when the document list is empty. "Document List" names another page.',
  },
  noDocumentsHeader: {
    id: 'capacityPlanning.populate.noDocumentsHeader',
    defaultMessage: 'No documents available',
    description: 'Heading of a warning notification on the Capacity Planning page when no document can be used to populate tokens.',
  },
  samplingNote: {
    id: 'capacityPlanning.populate.samplingNote',
    defaultMessage:
      'Read {readCount, plural, one {# completed document} other {# completed documents}}; {olderCount, plural, one {# older one has not been read yet. Choose Populate again to read it.} other {# older ones have not been read yet. Choose Populate again to read them.}}',
    description:
      'Note above the document table in the Select Documents dialog. {readCount} is the number of completed documents read now (such as 25); {olderCount} is how many older ones were not read. "Populate" names the button "Populate tokens from Documents".',
  },
  skippedUnreadable: {
    id: 'capacityPlanning.populate.skippedUnreadable',
    defaultMessage:
      '{unreadable, plural, one {# of {total} recent documents could not be read and was left out. Try again to include it.} other {# of {total} recent documents could not be read and were left out. Try again to include them.}}',
    description:
      'Body of a warning notification on the Capacity Planning page. {unreadable} documents out of {total} could not be fetched; both are numbers such as 3 and 25, and {unreadable} is at least 1.',
  },
  skippedHeader: {
    id: 'capacityPlanning.populate.skippedHeader',
    defaultMessage: 'Some documents were skipped',
    description: 'Heading of a warning notification on the Capacity Planning page about documents that could not be read.',
  },
  noMeteringTitle: {
    id: 'capacityPlanning.populate.noMeteringTitle',
    defaultMessage: 'No documents with metering data found.',
    description: 'First line of an error notification on the Capacity Planning page when no document carries metering data.',
  },
  statusBreakdown: {
    id: 'capacityPlanning.populate.statusBreakdown',
    defaultMessage: 'Document status breakdown:',
    description: 'Line above a list of document statuses and their counts, in an error notification on the Capacity Planning page.',
  },
  statusCount: {
    id: 'capacityPlanning.populate.statusCount',
    defaultMessage: '{status}: {count}',
    description:
      'One item of the document status breakdown. {status} is the document status label, such as COMPLETED; {count} is how many documents have it.',
  },
  missingMetering: {
    id: 'capacityPlanning.populate.missingMetering',
    defaultMessage: 'Documents may be missing metering information.',
    description: 'Small text under the document status breakdown in an error notification on the Capacity Planning page.',
  },
  noMeteringHeader: {
    id: 'capacityPlanning.populate.noMeteringHeader',
    defaultMessage: 'No Metering Data Found',
    description: 'Heading of an error notification on the Capacity Planning page when no document carries metering data.',
  },
  noClassification: {
    id: 'capacityPlanning.populate.noClassification',
    defaultMessage:
      'Document "{documentKey}" has no classification. Please ensure documents are classified before using for capacity planning.',
    description:
      'Reason a document cannot be used to populate tokens, listed in a warning notification. {documentKey} is the document identifier (an object key), which stays as is.',
  },
  unknownValidation: {
    id: 'capacityPlanning.populate.unknownValidation',
    defaultMessage: 'Unknown validation error',
    description:
      'Reason shown in a warning notification on the Capacity Planning page when a document was skipped for a reason that has no text.',
  },
  skippedCount: {
    id: 'capacityPlanning.populate.skippedCount',
    defaultMessage: '{count, plural, one {# document was} other {# documents were}} skipped due to validation errors:',
    description:
      'First line of a warning notification on the Capacity Planning page. {count} is the number of documents skipped. A list of reasons follows.',
  },
  moreErrors: {
    id: 'capacityPlanning.populate.moreErrors',
    defaultMessage: '... and {count, plural, one {# more error} other {# more errors}}',
    description: 'Last item of the list of skipped-document reasons, when more than five exist. {count} is how many are not listed.',
  },
  singleClassNote: {
    id: 'capacityPlanning.populate.singleClassNote',
    defaultMessage: 'Note: Capacity planning only supports single-class documents with types defined in your configuration.',
    description: 'Small text at the end of the warning notification about skipped documents on the Capacity Planning page.',
  },
  validationHeader: {
    id: 'capacityPlanning.populate.validationHeader',
    defaultMessage: 'Capacity Planning Validation',
    description: 'Heading of a warning notification on the Capacity Planning page about documents skipped for validation errors.',
  },
  processingFailed: {
    id: 'capacityPlanning.populate.processingFailed',
    defaultMessage: 'Failed to process document data. Please try again.',
    description: 'Body of an error notification on the Capacity Planning page when reading document data failed.',
  },
  processingErrorHeader: {
    id: 'capacityPlanning.populate.processingErrorHeader',
    defaultMessage: 'Processing Error',
    description: 'Heading of an error notification on the Capacity Planning page when reading document data failed.',
  },
  multiPopulated: {
    id: 'capacityPlanning.populate.multiPopulated',
    defaultMessage: 'Multi-section document populated: <strong>{documentKey}</strong>',
    description:
      'First line of an information notification after populating tokens from one multi-section document. {documentKey} is the document identifier, which stays as is. <strong> marks it.',
  },
  multiRows: {
    id: 'capacityPlanning.populate.multiRows',
    defaultMessage:
      'Created {count, plural, one {# row} other {# rows}} (one per document class: {classes}). Token values are divided equally as an estimate.',
    description:
      'Second line of the notification after populating tokens from a multi-section document. {count} is the number of rows added (2 or more); {classes} is a comma-separated list of document class names, which stay as is.',
  },
  multiWarning: {
    id: 'capacityPlanning.populate.multiWarning',
    defaultMessage: '⚠️ Note: Actual token usage per class may vary. These are averaged estimates from the total document tokens.',
    description: 'Warning line at the end of the notification after populating tokens from a multi-section document.',
  },
  multiHeader: {
    id: 'capacityPlanning.populate.multiHeader',
    defaultMessage: 'Multi-Section Document',
    description: 'Heading of the information notification after populating tokens from a multi-section document.',
  },
  singlePopulated: {
    id: 'capacityPlanning.populate.singlePopulated',
    defaultMessage: 'Token usage populated from document: {documentKey}',
    description:
      'Body of a success notification after populating tokens from one document. {documentKey} is the document identifier, which stays as is.',
  },
  singleHeader: {
    id: 'capacityPlanning.populate.singleHeader',
    defaultMessage: 'Updated {documentType}',
    description:
      'Heading of a success notification after populating tokens from one document. {documentType} is a document class name, which stays as is.',
  },
  manyPopulated: {
    id: 'capacityPlanning.populate.manyPopulated',
    defaultMessage: 'Populated token usage for {count, plural, one {<strong># document</strong>} other {<strong># documents</strong>}}',
    description:
      'First line of an information notification after populating tokens from several documents, some multi-section. {count} is the number of documents. <strong> marks the count and noun.',
  },
  manyMulti: {
    id: 'capacityPlanning.populate.manyMulti',
    defaultMessage:
      '{count, plural, one {# multi-section document was} other {# multi-section documents were}} included. Token values for multi-section documents are divided equally among their document classes.',
    description: 'Second line of the same notification. {count} is how many of the selected documents are multi-section.',
  },
  manyWarning: {
    id: 'capacityPlanning.populate.manyWarning',
    defaultMessage: '⚠️ Note: Multi-section token estimates may vary from actual per-class usage.',
    description: 'Warning line at the end of the notification after populating tokens from several documents.',
  },
  manyHeader: {
    id: 'capacityPlanning.populate.manyHeader',
    defaultMessage: 'Documents Updated',
    description: 'Heading of the notifications after populating tokens from several documents.',
  },
  manySuccess: {
    id: 'capacityPlanning.populate.manySuccess',
    defaultMessage: 'Token usage populated for {count, plural, one {# document} other {# documents}}',
    description: 'Body of a success notification after populating tokens from several documents. {count} is the number of documents.',
  },
  notConfigured: {
    id: 'capacityPlanning.populate.notConfigured',
    defaultMessage: 'Not configured',
    description: 'Shown in place of a model name when no model is configured for a processing step.',
  },
  selectDocumentType: {
    id: 'capacityPlanning.populate.selectDocumentType',
    defaultMessage: '-- Select Document Type --',
    description:
      'First, disabled option of the document type drop-downs on the Capacity Planning page. Keep the leading and trailing dashes.',
  },
  noTypesConfigured: {
    id: 'capacityPlanning.populate.noTypesConfigured',
    defaultMessage: 'No document types configured',
    description: 'Disabled option of the document type drop-downs when no type is available.',
  },
  addTypesInConfig: {
    id: 'capacityPlanning.populate.addTypesInConfig',
    defaultMessage: 'Add document types in View/Edit Configuration first',
    description:
      'Description under the "No document types configured" option in the Expected Token Usage document type drop-down. "View/Edit Configuration" names a page.',
  },
  typeProcessing: {
    id: 'capacityPlanning.populate.typeProcessing',
    defaultMessage: '{documentType} document processing',
    description:
      'Description under a document type option when the document class has no description. {documentType} is the document class name, which stays as is.',
  },
  configureSchedule: {
    id: 'capacityPlanning.populate.configureSchedule',
    defaultMessage: 'Configure processing schedule for {documentType}',
    description:
      'Description under a document type option in the Processing Schedule drop-down. {documentType} is the document class name, which stays as is.',
  },
  addTypesInTokens: {
    id: 'capacityPlanning.populate.addTypesInTokens',
    defaultMessage: 'Add document types in Expected Token Usage section first',
    description:
      'Description under the "No document types configured" option in the Processing Schedule document type drop-down. "Expected Token Usage" names a section of the page.',
  },
  configureTypesFirst: {
    id: 'capacityPlanning.populate.configureTypesFirst',
    defaultMessage: 'Please configure document types in the Expected Token Usage section first.',
    description:
      'Body of a warning notification when "Add all document types at 9 AM" is chosen before any document type is configured. "Expected Token Usage" names a section of the page.',
  },
  noTypesHeader: {
    id: 'capacityPlanning.populate.noTypesHeader',
    defaultMessage: 'No Document Types',
    description: 'Heading of that warning notification.',
  },
});

const layoutMessages = defineMessages<{
  profileLabel: NoMessageValues;
  profilesLoading: NoMessageValues;
  selectProfile: NoMessageValues;
  exportPlan: NoMessageValues;
  title: NoMessageValues;
  beta: NoMessageValues;
  usingProfile: { readonly profile: string; readonly strong: MessageTag; readonly badge: MessageTag };
  active: NoMessageValues;
  profileNote: { readonly strong: MessageTag };
  notLoaded: { readonly strong: MessageTag };
  noClassificationModel: { readonly strong: MessageTag };
  betaFeature: { readonly strong: MessageTag };
  betaHelp: { readonly strong: MessageTag; readonly link: MessageTag };
}>({
  profileLabel: {
    id: 'capacityPlanning.layout.profileLabel',
    defaultMessage: 'Configuration Profile',
    description: 'Label of the configuration profile drop-down in the header of the Capacity Planning page.',
  },
  profilesLoading: {
    id: 'capacityPlanning.layout.profilesLoading',
    defaultMessage: 'Loading profiles...',
    description: 'Placeholder and loading text of the configuration profile drop-down while profiles load.',
  },
  selectProfile: {
    id: 'capacityPlanning.layout.selectProfile',
    defaultMessage: 'Select configuration profile',
    description: 'Placeholder of the configuration profile drop-down when no profile is chosen.',
  },
  exportPlan: {
    id: 'capacityPlanning.layout.exportPlan',
    defaultMessage: 'Export Capacity Plan',
    description: 'Button in the header of the Capacity Planning page. Downloads a CSV file with the whole plan. Short.',
  },
  title: {
    id: 'capacityPlanning.layout.title',
    defaultMessage: 'Capacity Planning',
    description: 'Page heading. A "Beta" badge follows it.',
  },
  beta: {
    id: 'capacityPlanning.layout.beta',
    defaultMessage: 'Beta',
    description: 'Badge next to the page heading. Short.',
  },
  usingProfile: {
    id: 'capacityPlanning.layout.usingProfile',
    defaultMessage: '<strong>✓</strong> Using configuration profile: <badge>{profile}</badge>',
    description:
      'Success banner at the top of the Capacity Planning page. {profile} is the profile name, which stays as is and is shown in a badge (<badge>). <strong> marks the check mark.',
  },
  active: {
    id: 'capacityPlanning.layout.active',
    defaultMessage: 'Active',
    description: 'Badge next to the profile name in the banner, shown when the chosen profile is the active one. Short.',
  },
  profileNote: {
    id: 'capacityPlanning.layout.profileNote',
    defaultMessage:
      'Token calculations and processing times are loaded from the selected configuration profile. Update models in <strong>View/Edit Configuration</strong> to see changes reflected immediately, or select a different configuration profile above.',
    description: 'Help text in the success banner. "View/Edit Configuration" names a page of the application; <strong> marks it.',
  },
  notLoaded: {
    id: 'capacityPlanning.layout.notLoaded',
    defaultMessage:
      '<strong>⚠️ Configuration not loaded.</strong> Please visit the <strong>View/Edit Configuration</strong> tab first to load your configuration profile, then return to Capacity Planning.',
    description:
      'Warning banner shown when no configuration is loaded. "View/Edit Configuration" names a tab of the application; <strong> marks bold text.',
  },
  noClassificationModel: {
    id: 'capacityPlanning.layout.noClassificationModel',
    defaultMessage:
      '<strong>⚠️ No classification model configured.</strong> Configure models in <strong>View/Edit Configuration</strong> for accurate calculations.',
    description:
      'Warning banner shown when the profile has no classification model. "View/Edit Configuration" names a page; <strong> marks bold text.',
  },
  betaFeature: {
    id: 'capacityPlanning.layout.betaFeature',
    defaultMessage:
      "<strong>🚀 Beta Feature:</strong> Capacity Planning is currently in beta. We're actively improving this feature based on user feedback.",
    description:
      'First paragraph of the information banner about the beta status of the Capacity Planning page. <strong> marks the lead-in.',
  },
  betaHelp: {
    id: 'capacityPlanning.layout.betaHelp',
    defaultMessage:
      '<strong>Help us improve:</strong> Share your feedback, report issues, or request enhancements on <link>GitHub Issues</link>. We appreciate your input!',
    description:
      'Second paragraph of the beta banner. <link> is a link to the project\'s issue list on GitHub; "GitHub Issues" is a product name and stays as is.',
  },
});

const documentTypesMessages = defineMessages<{
  heading: NoMessageValues;
  info: { readonly strong: MessageTag };
  colDocumentType: { readonly line: MessageTag };
  colAvgPages: { readonly line: MessageTag };
  selectType: NoMessageValues;
  pagesPlaceholder: NoMessageValues;
  modelLine: { readonly model: string };
  ocrPlaceholder: NoMessageValues;
  classificationPlaceholder: NoMessageValues;
  extractionPlaceholder: NoMessageValues;
  assessmentPlaceholder: NoMessageValues;
  summarizationPlaceholder: NoMessageValues;
  removeRow: NoMessageValues;
  empty: NoMessageValues;
  addType: NoMessageValues;
  populate: NoMessageValues;
  importCsv: NoMessageValues;
  exportCsv: NoMessageValues;
}>({
  heading: {
    id: 'capacityPlanning.documentTypes.heading',
    defaultMessage: 'Expected Token Usage by Document Type',
    description: 'Heading of the first section of the Capacity Planning page. Other messages name this section as "Expected Token Usage".',
  },
  info: {
    id: 'capacityPlanning.documentTypes.info',
    defaultMessage:
      '<strong>Token Usage Configuration:</strong> Enter the expected number of tokens per document type for each processing step. These values represent the tokens used for OCR (when using Bedrock), classification, extraction, assessment, and summarization. You can manually enter expected values, or use the "Populate tokens from Documents" button below to auto-fill from actual processed documents.',
    description:
      'Information banner under the section heading. "Populate tokens from Documents" quotes a button of the same page; keep the two the same. OCR and Bedrock stay as is.',
  },
  colDocumentType: {
    id: 'capacityPlanning.documentTypes.colDocumentType',
    defaultMessage: '<line>Document</line><line>Type</line>',
    description: 'Column header of the token table, written on two lines. Each <line> is one line; keep both tags. Short.',
  },
  colAvgPages: {
    id: 'capacityPlanning.documentTypes.colAvgPages',
    defaultMessage: '<line>Avg Pages/</line><line>Doc</line>',
    description:
      'Column header of the token table: average pages per document, on two lines. Each <line> is one line; keep both tags. Short.',
  },
  selectType: {
    id: 'capacityPlanning.documentTypes.selectType',
    defaultMessage: 'Select document type',
    description: 'Placeholder of a document type drop-down on the Capacity Planning page.',
  },
  pagesPlaceholder: {
    id: 'capacityPlanning.documentTypes.pagesPlaceholder',
    defaultMessage: 'Pages',
    description: 'Placeholder of the average pages input of the token table. Short.',
  },
  modelLine: {
    id: 'capacityPlanning.documentTypes.modelLine',
    defaultMessage: 'Model: {model}',
    description:
      'Small line under a step name in a column header of the token table. {model} is the model identifier of that step, or "Not configured". The identifier stays as is.',
  },
  ocrPlaceholder: {
    id: 'capacityPlanning.documentTypes.ocrPlaceholder',
    defaultMessage: 'OCR tokens',
    description: 'Placeholder of the OCR tokens input of the token table. OCR stays as is. Short.',
  },
  classificationPlaceholder: {
    id: 'capacityPlanning.documentTypes.classificationPlaceholder',
    defaultMessage: 'Classification tokens',
    description: 'Placeholder of the classification tokens input of the token table. Short.',
  },
  extractionPlaceholder: {
    id: 'capacityPlanning.documentTypes.extractionPlaceholder',
    defaultMessage: 'Extraction tokens',
    description: 'Placeholder of the extraction tokens input of the token table. Short.',
  },
  assessmentPlaceholder: {
    id: 'capacityPlanning.documentTypes.assessmentPlaceholder',
    defaultMessage: 'Assessment tokens',
    description: 'Placeholder of the assessment tokens input of the token table. Short.',
  },
  summarizationPlaceholder: {
    id: 'capacityPlanning.documentTypes.summarizationPlaceholder',
    defaultMessage: 'Summarization tokens',
    description: 'Placeholder of the summarization tokens input of the token table. Short.',
  },
  removeRow: {
    id: 'capacityPlanning.documentTypes.removeRow',
    defaultMessage: 'Remove document configuration',
    description: 'Accessible name of the icon button that removes a row of the token table.',
  },
  empty: {
    id: 'capacityPlanning.documentTypes.empty',
    defaultMessage: 'No document configurations',
    description: 'Text shown in the token table when it has no row.',
  },
  addType: {
    id: 'capacityPlanning.documentTypes.addType',
    defaultMessage: '+ Add Document Type',
    description: 'Button under the token table. Adds an empty row. Keep the leading plus sign. Short.',
  },
  populate: {
    id: 'capacityPlanning.documentTypes.populate',
    defaultMessage: 'Populate tokens from Documents',
    description:
      'Button under the token table. Opens a dialog to choose processed documents whose token use fills the table. Quoted by the information banner above.',
  },
  importCsv: {
    id: 'capacityPlanning.documentTypes.importCsv',
    defaultMessage: 'Import CSV',
    description: 'Button under the token table. Fills the table from a CSV file the user picks. Short.',
  },
  exportCsv: {
    id: 'capacityPlanning.documentTypes.exportCsv',
    defaultMessage: 'Export CSV',
    description: 'Button under the token table. Downloads the table as a CSV file. Short.',
  },
});

const importMessages = defineMessages<{
  tooFewRows: NoMessageValues;
  ocrColumnMissing: { readonly br: string };
  ocrTokensRequired: { readonly br: string };
  importedConfigs: { readonly count: number };
  parseError: NoMessageValues;
  importedSlots: { readonly count: number };
  scheduleParseError: { readonly br: string };
  quotasSufficient: NoMessageValues;
  filenamePrompt: NoMessageValues;
}>({
  tooFewRows: {
    id: 'capacityPlanning.exportImport.tooFewRows',
    defaultMessage: 'Error: CSV file must have at least a header row and one data row.',
    description:
      'Text of a native alert shown when an imported CSV file has fewer than two lines. Used for both CSV imports of the Capacity Planning page.',
  },
  ocrColumnMissing: {
    id: 'capacityPlanning.exportImport.ocrColumnMissing',
    defaultMessage:
      'Error: OCR tokens column is missing from CSV file.{br}{br}When Bedrock OCR is configured, your CSV must include an "OCR" column.{br}Expected columns: Document Type, Average Pages, OCR Tokens, Classification Tokens, ...{br}{br}Please add the OCR tokens column to your CSV file.',
    description:
      'Text of a native alert. {br} is a line break; keep each one. The column names in the "Expected columns" line are the English headers the import reads and must stay English; "OCR" is a column name and stays as is.',
  },
  ocrTokensRequired: {
    id: 'capacityPlanning.exportImport.ocrTokensRequired',
    defaultMessage:
      'Error: OCR tokens are required in CSV when Bedrock OCR is configured.{br}{br}Please ensure all rows have valid numeric OCR token values in the third column of your CSV file.{br}{br}Example CSV format:{br}Document Type,Avg Pages,OCR Tokens,Classification Tokens,...{br}Invoice,2,1500,800,...',
    description:
      'Text of a native alert. {br} is a line break; keep each one. The two lines after "Example CSV format:" are a sample file and stay English.',
  },
  importedConfigs: {
    id: 'capacityPlanning.exportImport.importedConfigs',
    defaultMessage: 'Imported {count, plural, one {# document configuration} other {# document configurations}}',
    description: 'Text of a native alert after importing the token table from CSV. {count} is the number of rows imported.',
  },
  parseError: {
    id: 'capacityPlanning.exportImport.parseError',
    defaultMessage: 'Error parsing CSV file. Please check format.',
    description: 'Text of a native alert when a CSV file of the token table could not be read.',
  },
  importedSlots: {
    id: 'capacityPlanning.exportImport.importedSlots',
    defaultMessage: 'Imported {count, plural, one {# schedule entry} other {# schedule entries}}',
    description: 'Text of a native alert after importing the processing schedule from CSV. {count} is the number of entries imported.',
  },
  scheduleParseError: {
    id: 'capacityPlanning.exportImport.scheduleParseError',
    defaultMessage: 'Error parsing CSV file. Please check format.{br}Expected format: Hour,Document Type,Docs Per Hour',
    description:
      'Text of a native alert when a schedule CSV file could not be read. {br} is a line break; keep it. The header after "Expected format:" is the English header the import reads and stays English.',
  },
  quotasSufficient: {
    id: 'capacityPlanning.exportImport.quotasSufficient',
    defaultMessage: 'All quotas are currently sufficient for your capacity requirements.',
    description: 'Text of a native alert when "Request Quota Increases" is chosen and no quota needs an increase.',
  },
  filenamePrompt: {
    id: 'capacityPlanning.exportImport.filenamePrompt',
    defaultMessage: 'Enter filename for export:',
    description:
      'Text of a native prompt that asks for the name of the file to download. Used by both export buttons of the Capacity Planning page.',
  },
});

const scheduleMessages = defineMessages<{
  heading: NoMessageValues;
  info: { readonly strong: MessageTag };
  colHours: NoMessageValues;
  colDocumentType: NoMessageValues;
  colDocsPerHour: NoMessageValues;
  colActions: NoMessageValues;
  selectHour: NoMessageValues;
  docsPlaceholder: NoMessageValues;
  removeSlot: NoMessageValues;
  empty: NoMessageValues;
  addSingle: NoMessageValues;
  addSingleHint: NoMessageValues;
  addAll9: NoMessageValues;
  addAll9Hint: NoMessageValues;
  business: NoMessageValues;
  businessHint: NoMessageValues;
  fullDay: NoMessageValues;
  fullDayHint: NoMessageValues;
  addSlots: NoMessageValues;
  clearAll: NoMessageValues;
  importCsv: NoMessageValues;
  exportCsv: NoMessageValues;
  addedAt9: { readonly count: number };
  updatedHeader: NoMessageValues;
  addedBusinessHours: { readonly count: number };
  addedFullDay: { readonly count: number };
  autoFilledHeader: NoMessageValues;
  cleared: NoMessageValues;
  resetHeader: NoMessageValues;
}>({
  heading: {
    id: 'capacityPlanning.schedule.heading',
    defaultMessage: 'Processing Schedule',
    description: 'Heading of the second section of the Capacity Planning page. Other messages name this section.',
  },
  info: {
    id: 'capacityPlanning.schedule.info',
    defaultMessage:
      '<strong>Processing Schedule Configuration:</strong> Define your expected document processing load by hour. Enter the number of documents you expect to process per hour for each time slot and document type. Leave empty if no processing is expected during that time.',
    description: 'Information banner under the section heading.',
  },
  colHours: {
    id: 'capacityPlanning.schedule.colHours',
    defaultMessage: 'Processing Hours',
    description: 'Column header of the schedule table: the hour of the day. Short.',
  },
  colDocumentType: {
    id: 'capacityPlanning.schedule.colDocumentType',
    defaultMessage: 'Document Type',
    description: 'Column header of the schedule table. Short.',
  },
  colDocsPerHour: {
    id: 'capacityPlanning.schedule.colDocsPerHour',
    defaultMessage: 'Docs/Hour',
    description: 'Column header of the schedule table: documents per hour. Short.',
  },
  colActions: {
    id: 'capacityPlanning.schedule.colActions',
    defaultMessage: 'Actions',
    description: 'Column header of the schedule table. Short.',
  },
  selectHour: {
    id: 'capacityPlanning.schedule.selectHour',
    defaultMessage: 'Select processing hour',
    description: 'Placeholder of the hour drop-down of the schedule table.',
  },
  docsPlaceholder: {
    id: 'capacityPlanning.schedule.docsPlaceholder',
    defaultMessage: 'Enter docs per hour',
    description: 'Placeholder of the documents-per-hour input of the schedule table.',
  },
  removeSlot: {
    id: 'capacityPlanning.schedule.removeSlot',
    defaultMessage: 'Remove time slot',
    description: 'Accessible name of the icon button that removes a row of the schedule table.',
  },
  empty: {
    id: 'capacityPlanning.schedule.empty',
    defaultMessage: 'No active processing hours configured. Add time slots with Docs/Hour > 0 to see them here.',
    description: 'Text shown in the schedule table when it has no row. "Docs/Hour" quotes the column header.',
  },
  addSingle: {
    id: 'capacityPlanning.schedule.addSingle',
    defaultMessage: '+ Add Single Time Slot',
    description: 'Item of the "Add Time Slots" menu. Keep the leading plus sign. Short.',
  },
  addSingleHint: {
    id: 'capacityPlanning.schedule.addSingleHint',
    defaultMessage: 'Add one empty time slot row',
    description: 'Description under the "+ Add Single Time Slot" menu item.',
  },
  addAll9: {
    id: 'capacityPlanning.schedule.addAll9',
    defaultMessage: 'Add All Document Types at 9 AM',
    description: 'Item of the "Add Time Slots" menu. Short.',
  },
  addAll9Hint: {
    id: 'capacityPlanning.schedule.addAll9Hint',
    defaultMessage: 'Create one row per document type at 9:00 AM',
    description: 'Description under the "Add All Document Types at 9 AM" menu item.',
  },
  business: {
    id: 'capacityPlanning.schedule.business',
    defaultMessage: 'Auto-fill Business Hours (8 AM - 6 PM)',
    description: 'Item of the "Add Time Slots" menu. Short.',
  },
  businessHint: {
    id: 'capacityPlanning.schedule.businessHint',
    defaultMessage: 'Create rows for each document type for each business hour',
    description: 'Description under the business hours menu item.',
  },
  fullDay: {
    id: 'capacityPlanning.schedule.fullDay',
    defaultMessage: 'Auto-fill Full Day (24 hours)',
    description: 'Item of the "Add Time Slots" menu. Short.',
  },
  fullDayHint: {
    id: 'capacityPlanning.schedule.fullDayHint',
    defaultMessage: 'Create rows for each document type for all 24 hours',
    description: 'Description under the full day menu item.',
  },
  addSlots: {
    id: 'capacityPlanning.schedule.addSlots',
    defaultMessage: 'Add Time Slots',
    description: 'Button that opens a menu of ways to add rows to the schedule. Short.',
  },
  clearAll: {
    id: 'capacityPlanning.schedule.clearAll',
    defaultMessage: 'Clear All',
    description: 'Button that removes every row of the schedule. Short.',
  },
  importCsv: {
    id: 'capacityPlanning.schedule.importCsv',
    defaultMessage: 'Import Schedule CSV',
    description: 'Button that fills the schedule from a CSV file. Short.',
  },
  exportCsv: {
    id: 'capacityPlanning.schedule.exportCsv',
    defaultMessage: 'Export Schedule CSV',
    description: 'Button that downloads the schedule as a CSV file. Short.',
  },
  addedAt9: {
    id: 'capacityPlanning.schedule.addedAt9',
    defaultMessage: 'Added {count, plural, one {# time slot} other {# time slots}} at 9:00 AM',
    description: 'Body of a success notification. {count} is the number of rows added.',
  },
  updatedHeader: {
    id: 'capacityPlanning.schedule.updatedHeader',
    defaultMessage: 'Schedule Updated',
    description: 'Heading of a success notification after rows were added to the schedule.',
  },
  addedBusinessHours: {
    id: 'capacityPlanning.schedule.addedBusinessHours',
    defaultMessage:
      'Added {count, plural, one {# time slot} other {# time slots}} for business hours (8 AM - 6 PM). Update docs/hour values as needed.',
    description: 'Body of an information notification. {count} is the number of rows added.',
  },
  addedFullDay: {
    id: 'capacityPlanning.schedule.addedFullDay',
    defaultMessage:
      'Added {count, plural, one {# time slot} other {# time slots}} for full day (24 hours). Update docs/hour values as needed.',
    description: 'Body of an information notification. {count} is the number of rows added.',
  },
  autoFilledHeader: {
    id: 'capacityPlanning.schedule.autoFilledHeader',
    defaultMessage: 'Schedule Auto-filled',
    description: 'Heading of an information notification after rows were added by auto-fill.',
  },
  cleared: {
    id: 'capacityPlanning.schedule.cleared',
    defaultMessage: 'All time slots cleared',
    description: 'Body of a success notification after "Clear All".',
  },
  resetHeader: {
    id: 'capacityPlanning.schedule.resetHeader',
    defaultMessage: 'Schedule Reset',
    description: 'Heading of a success notification after "Clear All".',
  },
});

const processingMessages = defineMessages<{
  heading: NoMessageValues;
  maxLatencyLabel: NoMessageValues;
  maxLatencyDescription: NoMessageValues;
  maxLatencyConstraint: NoMessageValues;
  maxLatencyPlaceholder: NoMessageValues;
  equalsMinutes: { readonly minutes: string; readonly count: number };
  equalsMinutesEmpty: NoMessageValues;
  understanding: { readonly strong: MessageTag };
  quickReference: { readonly strong: MessageTag };
  loadingProfile: NoMessageValues;
  calculate: NoMessageValues;
  apiUnavailable: { readonly error: string; readonly strong: MessageTag };
  apiUnavailableHelp: NoMessageValues;
}>({
  heading: {
    id: 'capacityPlanning.processing.heading',
    defaultMessage: 'Processing Configuration',
    description: 'Heading of the third section of the Capacity Planning page.',
  },
  maxLatencyLabel: {
    id: 'capacityPlanning.processing.maxLatencyLabel',
    defaultMessage: 'Max Latency per Document (seconds)',
    description: 'Label of the maximum latency input.',
  },
  maxLatencyDescription: {
    id: 'capacityPlanning.processing.maxLatencyDescription',
    defaultMessage:
      'Maximum acceptable processing time per document in seconds. This is the SLA threshold - documents should complete within this time. Use the Processing Latency Distribution chart below to see what percentage of documents meet your SLA.',
    description:
      'Help text under the maximum latency label. "Processing Latency Distribution" names a chart of the same page; SLA stays as is.',
  },
  maxLatencyConstraint: {
    id: 'capacityPlanning.processing.maxLatencyConstraint',
    defaultMessage: 'Enter a value between 1 and 3600 seconds (1 hour). For example: 60 = 1 minute, 300 = 5 minutes.',
    description: 'Constraint text under the maximum latency input.',
  },
  maxLatencyPlaceholder: {
    id: 'capacityPlanning.processing.maxLatencyPlaceholder',
    defaultMessage: 'Enter seconds (e.g., 60 for 1 minute)',
    description: 'Placeholder of the maximum latency input.',
  },
  equalsMinutes: {
    id: 'capacityPlanning.processing.equalsMinutes',
    defaultMessage: '= {minutes} {count, plural, one {minutes} other {minutes}}',
    description:
      'Shown beside the maximum latency input. {minutes} is the same value converted to minutes with one decimal, such as 1.0 or 1.5; {count} is that number, for the plural. English writes "minutes" after any number with a decimal (1.0 minutes), so both forms read "minutes"; a language whose singular covers numbers below 2 (French: 0,5 minute, 1,5 minute) uses it.',
  },
  equalsMinutesEmpty: {
    id: 'capacityPlanning.processing.equalsMinutesEmpty',
    defaultMessage: '= -- minutes',
    description: 'Shown beside the maximum latency input while it is empty. Keep the two dashes.',
  },
  understanding: {
    id: 'capacityPlanning.processing.understanding',
    defaultMessage:
      '<strong>Understanding Max Latency:</strong> This is the maximum time (in seconds) that a single document should take to process end-to-end. After calculating capacity, check the <strong>Processing Latency Distribution</strong> section to see what percentage of your documents will complete within this SLA target (P50, P75, P90, P95, P99 percentiles).',
    description:
      'Information banner. "Processing Latency Distribution" names a section of the same page. P50 to P99 are percentile names; SLA stays as is.',
  },
  quickReference: {
    id: 'capacityPlanning.processing.quickReference',
    defaultMessage:
      '<strong>Quick reference:</strong> 60s = 1 min | 120s = 2 min | 300s = 5 min | 600s = 10 min | 900s = 15 min | 3600s = 1 hour',
    description: 'Second paragraph of the information banner. Keep the vertical bars and the pattern; s is the unit for seconds.',
  },
  loadingProfile: {
    id: 'capacityPlanning.processing.loadingProfile',
    defaultMessage: 'Loading configuration profile...',
    description: 'Text of the calculate button while no profile is loaded yet.',
  },
  calculate: {
    id: 'capacityPlanning.processing.calculate',
    defaultMessage: 'Calculate Capacity Requirements',
    description: 'Primary button of the Capacity Planning page. Starts the calculation. Quoted by the Blueprint-mode warning.',
  },
  apiUnavailable: {
    id: 'capacityPlanning.processing.apiUnavailable',
    defaultMessage: '<strong>⚠️ API Unavailable - Using Local Calculations:</strong> {error}',
    description:
      'Warning banner shown when the calculation service gave no result. {error} is the reason: text from the service as it came, or a sentence of this page.',
  },
  apiUnavailableHelp: {
    id: 'capacityPlanning.processing.apiUnavailableHelp',
    defaultMessage:
      'The capacity calculation service is temporarily unavailable. Showing estimated values based on your configuration. Please try again later for precise calculations.',
    description: 'Second paragraph of the same warning banner.',
  },
});

const resultMessages = defineMessages<{
  heading: NoMessageValues;
  totalDocs: NoMessageValues;
  totalPages: NoMessageValues;
  totalTokens: NoMessageValues;
  tokensMillions: { readonly value: string };
  incompleteBanner: { readonly strong: MessageTag };
  validationError: NoMessageValues;
  statusLabel: NoMessageValues;
  errorLabel: NoMessageValues;
  reasonLabel: NoMessageValues;
  detailsLabel: NoMessageValues;
  missingOcrTokensError: NoMessageValues;
  missingOcrTokensValue: NoMessageValues;
  missingConfigurationError: { readonly br: string };
  missingConfigurationValue: NoMessageValues;
  deploymentNotDetected: NoMessageValues;
  noDocumentConfigurations: NoMessageValues;
  zeroDocsPerHour: NoMessageValues;
  calculationFailedError: NoMessageValues;
  calculationFailedValue: NoMessageValues;
  unknownError: NoMessageValues;
  serviceUnavailableError: NoMessageValues;
  serviceUnavailableValue: NoMessageValues;
  lambdaNull: NoMessageValues;
  serviceErrorError: NoMessageValues;
  serviceErrorValue: NoMessageValues;
  serviceErrorDetails: NoMessageValues;
}>({
  heading: {
    id: 'capacityPlanning.results.heading',
    defaultMessage: 'Capacity Results',
    description: 'Heading of the section with the three summary cards.',
  },
  totalDocs: {
    id: 'capacityPlanning.results.totalDocs',
    defaultMessage: 'Total Docs',
    description: 'Title of a summary card: documents per hour. Short.',
  },
  totalPages: {
    id: 'capacityPlanning.results.totalPages',
    defaultMessage: 'Total Pages',
    description: 'Title of a summary card: pages per hour. Short.',
  },
  totalTokens: {
    id: 'capacityPlanning.results.totalTokens',
    defaultMessage: 'Total Tokens',
    description: 'Title of a summary card: tokens per hour. Short.',
  },
  tokensMillions: {
    id: 'capacityPlanning.results.tokensMillions',
    defaultMessage: '{value}M',
    description: 'Value of the Total Tokens card. {value} is a number of millions such as 1.25; M stands for million.',
  },
  incompleteBanner: {
    id: 'capacityPlanning.results.incompleteBanner',
    defaultMessage:
      '<strong>Calculation Incomplete:</strong> The capacity calculation completed but returned incomplete data. This may be due to missing AWS service quotas. Please check your IAM permissions and try again.',
    description: 'Warning banner shown when the calculation returned incomplete data. IAM stays as is.',
  },
  validationError: {
    id: 'capacityPlanning.results.validationError',
    defaultMessage: 'Validation Error',
    description: 'Name of a result field for a failed check.',
  },
  statusLabel: {
    id: 'capacityPlanning.results.statusLabel',
    defaultMessage: 'Status',
    description: 'Name of a result field.',
  },
  errorLabel: {
    id: 'capacityPlanning.results.errorLabel',
    defaultMessage: 'Error',
    description: 'Name of a result field.',
  },
  reasonLabel: {
    id: 'capacityPlanning.results.reasonLabel',
    defaultMessage: 'Reason',
    description: 'Name of a result field.',
  },
  detailsLabel: {
    id: 'capacityPlanning.results.detailsLabel',
    defaultMessage: 'Details',
    description: 'Name of a result field.',
  },
  missingOcrTokensError: {
    id: 'capacityPlanning.results.missingOcrTokensError',
    defaultMessage:
      'OCR tokens are required for all document types when Bedrock OCR is configured. Please specify OCR token values in the Expected Token Usage section (0 is a valid value).',
    description: 'Reason shown in the warning banner when OCR tokens are missing. "Expected Token Usage" names a section of the page.',
  },
  missingOcrTokensValue: {
    id: 'capacityPlanning.results.missingOcrTokensValue',
    defaultMessage: 'Missing OCR Tokens',
    description: 'Value of the Validation Error field.',
  },
  missingConfigurationError: {
    id: 'capacityPlanning.results.missingConfigurationError',
    defaultMessage:
      'No valid document configurations found. Please ensure: {br}1. Document types are configured in "Expected Token Usage by Document Type" section{br}2. Each document type has "Avg Pages/Doc" filled in (use "Populate tokens from Documents" button){br}3. Processing Schedule has time slots with valid document types selected',
    description:
      'Reason shown in the warning banner when no row can be sent. {br} is a line break; keep each one and the numbering. The quoted names are a section heading, a column header and a button of the same page; keep them the same.',
  },
  missingConfigurationValue: {
    id: 'capacityPlanning.results.missingConfigurationValue',
    defaultMessage: 'Missing Configuration',
    description: 'Value of the Validation Error field.',
  },
  deploymentNotDetected: {
    id: 'capacityPlanning.results.deploymentNotDetected',
    defaultMessage: 'Deployment settings not detected. Please ensure deployment is complete.',
    description: 'Reason shown in the warning banner when the deployment settings could not be read.',
  },
  noDocumentConfigurations: {
    id: 'capacityPlanning.results.noDocumentConfigurations',
    defaultMessage: 'No document configurations provided. Please add at least one document type.',
    description: 'Reason shown in the warning banner when the token table is empty.',
  },
  zeroDocsPerHour: {
    id: 'capacityPlanning.results.zeroDocsPerHour',
    defaultMessage: 'Total documents per hour is 0. Please specify processing volume in the schedule.',
    description: 'Reason shown in the warning banner when the schedule has no documents.',
  },
  calculationFailedError: {
    id: 'capacityPlanning.results.calculationFailedError',
    defaultMessage: 'API calculation failed',
    description: 'Reason shown in the warning banner when the service answered with an error that has no text.',
  },
  calculationFailedValue: {
    id: 'capacityPlanning.results.calculationFailedValue',
    defaultMessage: 'Calculation Failed',
    description: 'Value of the Status field.',
  },
  unknownError: {
    id: 'capacityPlanning.results.unknownError',
    defaultMessage: 'Unknown error',
    description: 'Value of the Error field when the service gave no text.',
  },
  serviceUnavailableError: {
    id: 'capacityPlanning.results.serviceUnavailableError',
    defaultMessage: 'Capacity calculation service is unavailable. The Lambda function may have encountered an error.',
    description: 'Reason shown in the warning banner when the service answered nothing. Lambda is an AWS product name.',
  },
  serviceUnavailableValue: {
    id: 'capacityPlanning.results.serviceUnavailableValue',
    defaultMessage: 'Service Unavailable',
    description: 'Value of the Status field.',
  },
  lambdaNull: {
    id: 'capacityPlanning.results.lambdaNull',
    defaultMessage: 'Lambda function returned null',
    description: 'Value of the Reason field. Lambda is an AWS product name; null stays as is.',
  },
  serviceErrorError: {
    id: 'capacityPlanning.results.serviceErrorError',
    defaultMessage: 'Capacity calculation service is temporarily unavailable. Please try again later.',
    description: 'Reason shown in the warning banner when the request to the service failed.',
  },
  serviceErrorValue: {
    id: 'capacityPlanning.results.serviceErrorValue',
    defaultMessage: 'Service Error',
    description: 'Value of the Status field.',
  },
  serviceErrorDetails: {
    id: 'capacityPlanning.results.serviceErrorDetails',
    defaultMessage: 'The calculation service encountered an error',
    description: 'Value of the Details field.',
  },
});

const quotaMessages = defineMessages<{
  heading: NoMessageValues;
  review: NoMessageValues;
  maxAllowed: { readonly seconds: string; readonly strong: MessageTag };
  noneHeader: NoMessageValues;
  noneReturned: NoMessageValues;
  possibleCauses: { readonly strong: MessageTag };
  causeNoTokens: NoMessageValues;
  causeOcrZero: NoMessageValues;
  causeEmpty: NoMessageValues;
  debugInfo: { readonly strong: MessageTag };
  debugSuccess: { readonly value: string };
  debugLength: { readonly count: number };
  debugCalculated: { readonly value: string };
  debugOcr: { readonly count: number };
  fullResponse: NoMessageValues;
  exportQuota: NoMessageValues;
  byModelHeading: NoMessageValues;
  byModelInfo: NoMessageValues;
  byModelNote: { readonly strong: MessageTag };
  colModel: NoMessageValues;
  usedFor: { readonly steps: string };
  colRequiredTpm: NoMessageValues;
  colCurrentTpm: NoMessageValues;
  colStatusTpm: NoMessageValues;
  colRequiredRpm: NoMessageValues;
  colCurrentRpm: NoMessageValues;
  colStatusRpm: NoMessageValues;
  notApplicable: NoMessageValues;
  insufficient: NoMessageValues;
  sufficient: NoMessageValues;
  ofCurrent: { readonly percent: string };
  utilization: { readonly percent: string };
  apiRequired: NoMessageValues;
  noData: NoMessageValues;
  detailedHeading: NoMessageValues;
  modelHeading: { readonly model: string };
  colStep: NoMessageValues;
  noneToDisplay: NoMessageValues;
  seeDebug: NoMessageValues;
  requestIncreases: NoMessageValues;
}>({
  heading: {
    id: 'capacityPlanning.quota.heading',
    defaultMessage: 'AWS Service Quota Analysis',
    description: 'Heading of the section about AWS service quotas, shown after a calculation.',
  },
  review: {
    id: 'capacityPlanning.quota.review',
    defaultMessage: 'Review current quota against projected requirements',
    description: 'First line of the quota section.',
  },
  maxAllowed: {
    id: 'capacityPlanning.quota.maxAllowed',
    defaultMessage: '<strong>Max Allowed Latency (seconds):</strong> {seconds}',
    description: 'Line in the quota section. {seconds} is the maximum latency the user entered.',
  },
  noneHeader: {
    id: 'capacityPlanning.quota.noneHeader',
    defaultMessage: 'No Quota Requirements Found',
    description: 'Heading of a warning shown when the calculation returned no quota requirements.',
  },
  noneReturned: {
    id: 'capacityPlanning.quota.noneReturned',
    defaultMessage: 'No quota requirements were returned from the capacity calculation.',
    description: 'First line of that warning.',
  },
  possibleCauses: {
    id: 'capacityPlanning.quota.possibleCauses',
    defaultMessage: '<strong>Possible causes:</strong>',
    description: 'Lead-in of the list of possible causes.',
  },
  causeNoTokens: {
    id: 'capacityPlanning.quota.causeNoTokens',
    defaultMessage: 'No token usage configured (check Expected Token Usage section)',
    description: 'Possible cause. "Expected Token Usage" names a section of the page.',
  },
  causeOcrZero: {
    id: 'capacityPlanning.quota.causeOcrZero',
    defaultMessage: 'All OCR token values are zero',
    description: 'Possible cause. OCR stays as is.',
  },
  causeEmpty: {
    id: 'capacityPlanning.quota.causeEmpty',
    defaultMessage: 'Backend calculation returned empty quota requirements',
    description: 'Possible cause.',
  },
  debugInfo: {
    id: 'capacityPlanning.quota.debugInfo',
    defaultMessage: '<strong>Debug info:</strong>',
    description: 'Lead-in of a few debugging lines in the warning.',
  },
  debugSuccess: {
    id: 'capacityPlanning.quota.debugSuccess',
    defaultMessage: 'Results success: {value}',
    description: 'Debugging line. {value} is true or false, which stay as is.',
  },
  debugLength: {
    id: 'capacityPlanning.quota.debugLength',
    defaultMessage: 'Quota requirements length: {count}',
    description: 'Debugging line. {count} is a number.',
  },
  debugCalculated: {
    id: 'capacityPlanning.quota.debugCalculated',
    defaultMessage: 'Has calculated: {value}',
    description: 'Debugging line. {value} is true or false, which stay as is.',
  },
  debugOcr: {
    id: 'capacityPlanning.quota.debugOcr',
    defaultMessage: 'Document configs with OCR tokens: {count}',
    description: 'Debugging line. {count} is a number. OCR stays as is.',
  },
  fullResponse: {
    id: 'capacityPlanning.quota.fullResponse',
    defaultMessage: 'Full API Response',
    description: 'Summary line of a collapsible block that holds the raw answer of the service.',
  },
  exportQuota: {
    id: 'capacityPlanning.quota.exportQuota',
    defaultMessage: 'Export Quota Requirements',
    description: 'Button that downloads the quota requirements as a CSV file.',
  },
  byModelHeading: {
    id: 'capacityPlanning.quota.byModelHeading',
    defaultMessage: 'Total Quota Requirements by Model',
    description: 'Heading of the table of quotas totalled by model. Quoted by a banner of the same page.',
  },
  byModelInfo: {
    id: 'capacityPlanning.quota.byModelInfo',
    defaultMessage:
      "These are the aggregated quota values you should request in AWS Service Quotas. Each model's total includes all processing steps (OCR, Classification, Extraction, Assessment, Summarization). Both TPM (Tokens per Minute) and RPM (Requests per Minute) quotas may need to be increased.",
    description:
      'Information banner above the quota table. TPM and RPM are abbreviations of tokens and requests per minute; they are also column headers.',
  },
  byModelNote: {
    id: 'capacityPlanning.quota.byModelNote',
    defaultMessage:
      '<strong>Note:</strong> All calculated quotas include a 10% safety buffer to account for burst traffic, token/request variations, and system overhead.',
    description: 'Second paragraph of that banner.',
  },
  colModel: {
    id: 'capacityPlanning.quota.colModel',
    defaultMessage: 'Model',
    description: 'Column header of the quota tables. Short.',
  },
  usedFor: {
    id: 'capacityPlanning.quota.usedFor',
    defaultMessage: 'Used for: {steps}',
    description: 'Small line under a model in the quota table. {steps} is a comma-separated list of processing steps.',
  },
  colRequiredTpm: {
    id: 'capacityPlanning.quota.colRequiredTpm',
    defaultMessage: 'Required TPM',
    description: 'Column header: tokens per minute the plan needs. TPM stays as is. Short.',
  },
  colCurrentTpm: {
    id: 'capacityPlanning.quota.colCurrentTpm',
    defaultMessage: 'Current TPM',
    description: 'Column header: tokens per minute the account allows. TPM stays as is. Short.',
  },
  colStatusTpm: {
    id: 'capacityPlanning.quota.colStatusTpm',
    defaultMessage: 'TPM Status',
    description: 'Column header: whether the TPM quota is enough. TPM stays as is. Short.',
  },
  colRequiredRpm: {
    id: 'capacityPlanning.quota.colRequiredRpm',
    defaultMessage: 'Required RPM',
    description: 'Column header: requests per minute the plan needs. RPM stays as is. Short.',
  },
  colCurrentRpm: {
    id: 'capacityPlanning.quota.colCurrentRpm',
    defaultMessage: 'Current RPM',
    description: 'Column header: requests per minute the account allows. RPM stays as is. Short.',
  },
  colStatusRpm: {
    id: 'capacityPlanning.quota.colStatusRpm',
    defaultMessage: 'RPM Status',
    description: 'Column header: whether the RPM quota is enough. RPM stays as is. Short.',
  },
  notApplicable: {
    id: 'capacityPlanning.quota.notApplicable',
    defaultMessage: 'N/A',
    description: 'Status shown when a quota is not used. Short.',
  },
  insufficient: {
    id: 'capacityPlanning.quota.insufficient',
    defaultMessage: '✗ Insufficient',
    description: 'Badge: the quota is lower than the plan needs. Keep the leading mark. Quoted by a banner of the same page. Short.',
  },
  sufficient: {
    id: 'capacityPlanning.quota.sufficient',
    defaultMessage: '✓ Sufficient',
    description: 'Badge: the quota covers the plan. Keep the leading mark. Short.',
  },
  ofCurrent: {
    id: 'capacityPlanning.quota.ofCurrent',
    defaultMessage: '{percent} of current',
    description: 'Small line under the Insufficient badge. {percent} is the share of the current quota the plan needs, such as 120%.',
  },
  utilization: {
    id: 'capacityPlanning.quota.utilization',
    defaultMessage: '{percent} utilization',
    description: 'Small line under the Sufficient badge. {percent} is the share of the current quota the plan uses, such as 45%.',
  },
  apiRequired: {
    id: 'capacityPlanning.quota.apiRequired',
    defaultMessage: 'API Required',
    description: 'Shown in place of a current quota that was not read from AWS. Short.',
  },
  noData: {
    id: 'capacityPlanning.quota.noData',
    defaultMessage: 'No quota data available',
    description: 'Text shown in a quota table with no row.',
  },
  detailedHeading: {
    id: 'capacityPlanning.quota.detailedHeading',
    defaultMessage: 'Detailed Requirements by Processing Step',
    description: 'Title of a collapsible section with one quota table per model.',
  },
  modelHeading: {
    id: 'capacityPlanning.quota.modelHeading',
    defaultMessage: 'Model: {model}',
    description: 'Heading above the detailed quota table of one model. {model} is the model identifier, which stays as is.',
  },
  colStep: {
    id: 'capacityPlanning.quota.colStep',
    defaultMessage: 'Processing Step',
    description: 'Column header of the detailed quota table. Short.',
  },
  noneToDisplay: {
    id: 'capacityPlanning.quota.noneToDisplay',
    defaultMessage: 'No quota requirements to display',
    description: 'Text shown when there is no quota row.',
  },
  seeDebug: {
    id: 'capacityPlanning.quota.seeDebug',
    defaultMessage: 'Check the debug information above for details',
    description: 'Text shown under it.',
  },
  requestIncreases: {
    id: 'capacityPlanning.quota.requestIncreases',
    defaultMessage: 'Request Quota Increases',
    description: 'Button that opens the AWS Service Quotas console.',
  },
});

const tokenMessages = defineMessages<{
  heading: NoMessageValues;
  distribution: NoMessageValues;
  axisMax: NoMessageValues;
  axisHalf: NoMessageValues;
  barTooltip: { readonly hour: number; readonly step: string; readonly tokens: string };
  thousands: { readonly value: string };
  peakHeading: NoMessageValues;
  noHours: NoMessageValues;
  peakRange: { readonly start: string; readonly end: string; readonly tokens: string };
  peakStep: { readonly step: string; readonly tokens: string; readonly strong: MessageTag };
  average: { readonly tokens: string; readonly count: number; readonly strong: MessageTag };
  peakVsAverage: { readonly percent: string; readonly strong: MessageTag };
}>({
  heading: {
    id: 'capacityPlanning.tokens.heading',
    defaultMessage: 'Tokens per Hour Analysis',
    description: 'Heading of the section with the hourly token chart.',
  },
  distribution: {
    id: 'capacityPlanning.tokens.distribution',
    defaultMessage: '📊 Hourly Token Distribution',
    description: 'Heading of the hourly token bar chart. Keep the leading emoji.',
  },
  axisMax: {
    id: 'capacityPlanning.tokens.axisMax',
    defaultMessage: 'Max',
    description: 'Label of the top of the vertical axis of the chart. Short.',
  },
  axisHalf: {
    id: 'capacityPlanning.tokens.axisHalf',
    defaultMessage: '50%',
    description: 'Label of the middle of the vertical axis of the chart. Short.',
  },
  barTooltip: {
    id: 'capacityPlanning.tokens.barTooltip',
    defaultMessage: 'Hour {hour}: {step} {tokens} tokens',
    description:
      'Tooltip of a bar segment of the chart. {hour} is the hour of the day, 0 to 23; {step} is the name of a processing step; {tokens} is a formatted number.',
  },
  thousands: {
    id: 'capacityPlanning.tokens.thousands',
    defaultMessage: '{value}K',
    description: 'Label above a bar. {value} is a number of thousands of tokens, such as 12.5; K stands for thousand.',
  },
  peakHeading: {
    id: 'capacityPlanning.tokens.peakHeading',
    defaultMessage: '📈 Peak Hour Analysis',
    description: 'Heading of the box under the chart. Keep the leading emoji.',
  },
  noHours: {
    id: 'capacityPlanning.tokens.noHours',
    defaultMessage: 'No processing hours configured',
    description: 'Text shown in that box when no hour has any load.',
  },
  peakRange: {
    id: 'capacityPlanning.tokens.peakRange',
    defaultMessage: 'Peak: {start}-{end} ({tokens} tokens)',
    description: 'Line in the peak box. {start} and {end} are hours such as 09:00 and 10:00; {tokens} is a formatted number.',
  },
  peakStep: {
    id: 'capacityPlanning.tokens.peakStep',
    defaultMessage: '⚡ <strong>Peak:</strong> {step} ({tokens} tokens)',
    description:
      'Line in the peak box. {step} is the processing step with the most tokens in the peak hour; {tokens} is a formatted number.',
  },
  average: {
    id: 'capacityPlanning.tokens.average',
    defaultMessage:
      '📊 <strong>Average Load:</strong> {tokens} tokens/hour across {count, plural, one {# active hour} other {# active hours}}',
    description: 'Line in the peak box. {tokens} is a formatted number; {count} is the number of hours that have a load.',
  },
  peakVsAverage: {
    id: 'capacityPlanning.tokens.peakVsAverage',
    defaultMessage: '📈 <strong>Peak vs Average:</strong> {percent} above average',
    description: 'Line in the peak box. {percent} is a percentage such as 25.0%.',
  },
});

const latencyMessages = defineMessages<{
  heading: NoMessageValues;
  range4h: NoMessageValues;
  range12h: NoMessageValues;
  range24h: NoMessageValues;
  range2d: NoMessageValues;
  range7d: NoMessageValues;
  range30d: NoMessageValues;
  rangeAll: NoMessageValues;
  expected: { readonly strong: MessageTag };
  p50: NoMessageValues;
  p75: NoMessageValues;
  p90: NoMessageValues;
  p95: NoMessageValues;
  p99: NoMessageValues;
  d50: NoMessageValues;
  d75: NoMessageValues;
  d90: NoMessageValues;
  d95: NoMessageValues;
  d99: NoMessageValues;
  processingTip: { readonly seconds: string };
  queueTip: { readonly seconds: string };
  slaTip: { readonly seconds: number };
  barTotal: { readonly seconds: string; readonly mark: string };
  seconds: { readonly seconds: string };
  legendProcessing: NoMessageValues;
  legendQueue: NoMessageValues;
  legendSla: { readonly value: string };
  baseTime: NoMessageValues;
  measuredFrom: { readonly source: string };
  queueDelay: NoMessageValues;
  queueWaiting: NoMessageValues;
  queueNone: NoMessageValues;
  quotaStatus: NoMessageValues;
  quotaExceeded: NoMessageValues;
  withinQuota: NoMessageValues;
  requestAbove: NoMessageValues;
  allSufficient: NoMessageValues;
  slaTarget: NoMessageValues;
  slaHint: NoMessageValues;
  perfWarning: { readonly strong: MessageTag };
  overload: { readonly strong: MessageTag };
  overloadNote: { readonly strong: MessageTag };
  overloadAction: { readonly strong: MessageTag };
}>({
  heading: {
    id: 'capacityPlanning.latency.heading',
    defaultMessage: 'Processing Latency Distribution',
    description: 'Heading of the latency section. Quoted by other messages of the page.',
  },
  range4h: {
    id: 'capacityPlanning.latency.range4h',
    defaultMessage: 'Last 4 hours',
    description: 'Option of the time range drop-down of the latency section.',
  },
  range12h: {
    id: 'capacityPlanning.latency.range12h',
    defaultMessage: 'Last 12 hours',
    description: 'Option of the time range drop-down of the latency section.',
  },
  range24h: {
    id: 'capacityPlanning.latency.range24h',
    defaultMessage: 'Last 24 hours',
    description: 'Option of the time range drop-down of the latency section. The default.',
  },
  range2d: {
    id: 'capacityPlanning.latency.range2d',
    defaultMessage: 'Last 2 days',
    description: 'Option of the time range drop-down of the latency section.',
  },
  range7d: {
    id: 'capacityPlanning.latency.range7d',
    defaultMessage: 'Last 7 days',
    description: 'Option of the time range drop-down of the latency section.',
  },
  range30d: {
    id: 'capacityPlanning.latency.range30d',
    defaultMessage: 'Last 30 days',
    description: 'Option of the time range drop-down of the latency section.',
  },
  rangeAll: {
    id: 'capacityPlanning.latency.rangeAll',
    defaultMessage: 'All time',
    description: 'Option of the time range drop-down of the latency section.',
  },
  expected: {
    id: 'capacityPlanning.latency.expected',
    defaultMessage: '<strong>Expected Processing Times:</strong> Based on actual processing metrics from your processed documents',
    description: 'Lead line of the latency section.',
  },
  p50: {
    id: 'capacityPlanning.latency.p50',
    defaultMessage: 'P50 (Median)',
    description: 'Name of a percentile bar of the latency chart. P50 stays as is. Short.',
  },
  p75: {
    id: 'capacityPlanning.latency.p75',
    defaultMessage: 'P75',
    description: 'Name of a percentile bar of the latency chart. Short.',
  },
  p90: {
    id: 'capacityPlanning.latency.p90',
    defaultMessage: 'P90',
    description: 'Name of a percentile bar of the latency chart. Short.',
  },
  p95: {
    id: 'capacityPlanning.latency.p95',
    defaultMessage: 'P95',
    description: 'Name of a percentile bar of the latency chart. Short.',
  },
  p99: {
    id: 'capacityPlanning.latency.p99',
    defaultMessage: 'P99 (Worst Case)',
    description: 'Name of a percentile bar of the latency chart. P99 stays as is. Short.',
  },
  d50: {
    id: 'capacityPlanning.latency.d50',
    defaultMessage: '50% of documents complete within',
    description: 'Description beside the P50 bar. The time follows in the bar.',
  },
  d75: {
    id: 'capacityPlanning.latency.d75',
    defaultMessage: '75% of documents complete within',
    description: 'Description beside the P75 bar.',
  },
  d90: {
    id: 'capacityPlanning.latency.d90',
    defaultMessage: '90% of documents complete within',
    description: 'Description beside the P90 bar.',
  },
  d95: {
    id: 'capacityPlanning.latency.d95',
    defaultMessage: '95% of documents complete within',
    description: 'Description beside the P95 bar.',
  },
  d99: {
    id: 'capacityPlanning.latency.d99',
    defaultMessage: '99% of documents complete within',
    description: 'Description beside the P99 bar.',
  },
  processingTip: {
    id: 'capacityPlanning.latency.processingTip',
    defaultMessage: 'Processing: {seconds}s',
    description: 'Tooltip of the processing part of a bar. {seconds} is a number of seconds with one decimal; s is the unit.',
  },
  queueTip: {
    id: 'capacityPlanning.latency.queueTip',
    defaultMessage: 'Queue: {seconds}s',
    description: 'Tooltip of the queue part of a bar. {seconds} is a number of seconds with one decimal; s is the unit.',
  },
  slaTip: {
    id: 'capacityPlanning.latency.slaTip',
    defaultMessage: 'SLA Target: {seconds}s',
    description: 'Tooltip of the marker line. {seconds} is the maximum latency in seconds; SLA stays as is.',
  },
  barTotal: {
    id: 'capacityPlanning.latency.barTotal',
    defaultMessage: '{seconds}s {mark}',
    description:
      'Total at the end of a bar. {seconds} is seconds with one decimal; {mark} is a check or cross emoji that says whether the SLA is met.',
  },
  seconds: {
    id: 'capacityPlanning.latency.seconds',
    defaultMessage: '{seconds}s',
    description: 'A number of seconds. {seconds} is a number with two decimals; s is the unit.',
  },
  legendProcessing: {
    id: 'capacityPlanning.latency.legendProcessing',
    defaultMessage: 'Processing',
    description: 'Legend entry of the latency chart. Short.',
  },
  legendQueue: {
    id: 'capacityPlanning.latency.legendQueue',
    defaultMessage: 'Queue Delay',
    description: 'Legend entry of the latency chart. Short.',
  },
  legendSla: {
    id: 'capacityPlanning.latency.legendSla',
    defaultMessage: 'SLA Target ({value})',
    description:
      'Legend entry of the latency chart. {value} is the maximum latency as the service wrote it, such as 60.0s. SLA stays as is.',
  },
  baseTime: {
    id: 'capacityPlanning.latency.baseTime',
    defaultMessage: 'Base Processing Time',
    description: 'Label of a summary column under the chart. Short.',
  },
  measuredFrom: {
    id: 'capacityPlanning.latency.measuredFrom',
    defaultMessage: 'Measured from {source, select, documentTimestamps {document timestamps} other {Lambda durations}}',
    description:
      'Small line under the base processing time. The source is document timestamps or Lambda durations; Lambda is an AWS product name.',
  },
  queueDelay: {
    id: 'capacityPlanning.latency.queueDelay',
    defaultMessage: 'Queue Delay',
    description: 'Label of a summary column under the chart. Short.',
  },
  queueWaiting: {
    id: 'capacityPlanning.latency.queueWaiting',
    defaultMessage: 'Time waiting in queue before processing',
    description: 'Small line under the queue delay when it is above zero.',
  },
  queueNone: {
    id: 'capacityPlanning.latency.queueNone',
    defaultMessage: 'No queue delay measured (QueuedTime/WorkflowStartTime timestamps needed)',
    description: 'Small line under the queue delay when it is zero. QueuedTime and WorkflowStartTime are field names and stay as is.',
  },
  quotaStatus: {
    id: 'capacityPlanning.latency.quotaStatus',
    defaultMessage: 'Quota Status',
    description: 'Label of a summary column under the chart. Short.',
  },
  quotaExceeded: {
    id: 'capacityPlanning.latency.quotaExceeded',
    defaultMessage: '⚠️ Quota Exceeded',
    description: 'Status text when a model quota is lower than the plan needs. Keep the leading emoji.',
  },
  withinQuota: {
    id: 'capacityPlanning.latency.withinQuota',
    defaultMessage: '✅ Within Quota',
    description: 'Status text when the quotas cover the plan. Keep the leading emoji.',
  },
  requestAbove: {
    id: 'capacityPlanning.latency.requestAbove',
    defaultMessage: 'Request quota increases above',
    description: 'Small line under the Quota Exceeded status.',
  },
  allSufficient: {
    id: 'capacityPlanning.latency.allSufficient',
    defaultMessage: 'All model quotas sufficient',
    description: 'Small line under the Within Quota status.',
  },
  slaTarget: {
    id: 'capacityPlanning.latency.slaTarget',
    defaultMessage: 'SLA Target',
    description: 'Label of a summary column under the chart. SLA stays as is. Short.',
  },
  slaHint: {
    id: 'capacityPlanning.latency.slaHint',
    defaultMessage: 'Maximum acceptable processing time',
    description: 'Small line under the SLA Target.',
  },
  perfWarning: {
    id: 'capacityPlanning.latency.perfWarning',
    defaultMessage:
      '<strong>⚠️ Performance Warning:</strong> Your P99 latency exceeds the configured SLA target. Consider increasing Bedrock quotas or reducing document volume during peak hours.',
    description: 'Warning banner. P99 and SLA stay as is; Bedrock is an AWS product name.',
  },
  overload: {
    id: 'capacityPlanning.latency.overload',
    defaultMessage:
      '<strong>🚨 Quota Overload Detected:</strong> Scheduled demand exceeds available quota capacity. This will cause indefinite queue growth if sustained.',
    description: 'Error banner, first paragraph.',
  },
  overloadNote: {
    id: 'capacityPlanning.latency.overloadNote',
    defaultMessage:
      '<strong>Queue Delay Note:</strong> The queue delays shown above are historical (from actual processed documents). If overload persists, future queue delays will grow continuously until quotas are increased or demand is reduced.',
    description: 'Error banner, second paragraph.',
  },
  overloadAction: {
    id: 'capacityPlanning.latency.overloadAction',
    defaultMessage:
      '<strong>Action Required:</strong> Review the "Total Quota Requirements by Model" table below and request quota increases for models showing "✗ Insufficient" status.',
    description:
      'Error banner, third paragraph. The two quoted texts are a table heading and a badge of the same page; keep them the same as those.',
  },
});

// The processing steps the calculator names, as PR 1's phase helper words them (ruling 26: no second set of
// phase keys): OCR, Classification, Extraction, Assessment, Summarization and Evaluation are its keys, with the
// same English. Escalation is the calculator's own name for a step the helper knows as ExtractionEscalation, so it
// keeps its own message.
const stepMessages = {
  ocr: phaseMessages.OCR,
  classification: phaseMessages.Classification,
  extraction: phaseMessages.Extraction,
  assessment: phaseMessages.Assessment,
  summarization: phaseMessages.Summarization,
  evaluation: phaseMessages.Evaluation,
  ...defineMessages<{ escalation: NoMessageValues }>({
    escalation: {
      id: 'capacityPlanning.steps.escalation',
      defaultMessage: 'Escalation',
      description: 'Name of a processing step in the quota tables: re-extraction with a stronger model after a validation failure. Short.',
    },
  }),
};

// The calculator names the steps in English; a known name is shown in the language chosen.
const STEP_MESSAGES: Record<string, MessageDescriptor> = {
  [STEP_NAMES.ocr]: stepMessages.ocr,
  [STEP_NAMES.classification]: stepMessages.classification,
  [STEP_NAMES.extraction]: stepMessages.extraction,
  [STEP_NAMES.assessment]: stepMessages.assessment,
  [STEP_NAMES.summarization]: stepMessages.summarization,
  [STEP_NAMES.evaluation]: stepMessages.evaluation,
  [STEP_NAMES.escalation]: stepMessages.escalation,
};
const stepLabel = (step: string, intl: IntlShape): string => (STEP_MESSAGES[step] ? intl.formatMessage(STEP_MESSAGES[step]) : step);

// The cards the calculator names in English; a known label is shown in the language chosen.
const METRIC_MESSAGES: Record<string, MessageDescriptor> = {
  [METRIC_LABELS.totalDocs]: resultMessages.totalDocs,
  [METRIC_LABELS.totalPages]: resultMessages.totalPages,
  [METRIC_LABELS.totalTokens]: resultMessages.totalTokens,
};

const LATENCY_RANGES: ReadonlyArray<{ value: string; label: MessageDescriptor }> = [
  { value: '4', label: latencyMessages.range4h },
  { value: '12', label: latencyMessages.range12h },
  { value: '24', label: latencyMessages.range24h },
  { value: '48', label: latencyMessages.range2d },
  { value: '168', label: latencyMessages.range7d },
  { value: '720', label: latencyMessages.range30d },
  { value: '8760', label: latencyMessages.rangeAll },
];

const quotaNeedsIncrease = (statusText: string): boolean =>
  statusText.includes(QUOTA_TEXT.warningSign) || statusText.includes(QUOTA_TEXT.increaseNeeded);

// A client-built result keeps a code; the text and the metrics are made here, at render time.
const localizeResult = (result: CapacityResult | null, intl: IntlShape): CapacityResult | null => {
  if (!result?.clientError) return result;
  const m = (message: MessageDescriptor): string => intl.formatMessage(message);
  const zeroTotals: CapacityMetric[] = [
    { label: m(resultMessages.totalDocs), value: '0' },
    { label: m(resultMessages.totalPages), value: '0' },
    { label: m(resultMessages.totalTokens), value: intl.formatMessage(resultMessages.tokensMillions, { value: '0' }) },
  ];
  const field = (label: MessageDescriptor, value: MessageDescriptor | string): CapacityMetric => ({
    label: m(label),
    value: typeof value === 'string' ? value : m(value),
  });
  const shown = (errorMessage: string, metrics: CapacityMetric[]): CapacityResult => ({
    ...result,
    errorMessage,
    metrics,
    quotaRequirements: [],
  });
  switch (result.clientError) {
    case 'missingOcrTokens':
      return shown(m(resultMessages.missingOcrTokensError), [field(resultMessages.validationError, resultMessages.missingOcrTokensValue)]);
    case 'missingConfiguration':
      return shown(intl.formatMessage(resultMessages.missingConfigurationError, { br: LINE_BREAK }), [
        field(resultMessages.validationError, resultMessages.missingConfigurationValue),
      ]);
    case 'deploymentNotDetected':
      return shown(m(resultMessages.deploymentNotDetected), zeroTotals);
    case 'noDocumentConfigurations':
      return shown(m(resultMessages.noDocumentConfigurations), zeroTotals);
    case 'zeroDocsPerHour':
      return shown(m(resultMessages.zeroDocsPerHour), zeroTotals);
    case 'calculationFailed': {
      // The service's own text, when it sent one, is shown as it came, with the codes PR 1's
      // describeServerText knows worded in the UI's language.
      const sent = result.errorMessage ? describeServerText(result.errorMessage, intl) : '';
      return shown(sent || m(resultMessages.calculationFailedError), [
        field(resultMessages.statusLabel, resultMessages.calculationFailedValue),
        field(resultMessages.errorLabel, sent || m(resultMessages.unknownError)),
      ]);
    }
    case 'serviceUnavailable':
      return shown(m(resultMessages.serviceUnavailableError), [
        field(resultMessages.statusLabel, resultMessages.serviceUnavailableValue),
        field(resultMessages.reasonLabel, resultMessages.lambdaNull),
      ]);
    default:
      return shown(m(resultMessages.serviceErrorError), [
        field(resultMessages.statusLabel, resultMessages.serviceErrorValue),
        field(resultMessages.detailsLabel, resultMessages.serviceErrorDetails),
      ]);
  }
};

const ISSUES_URL = 'https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues';

// Time period constants from main Document List
const _DOCUMENT_LIST_SHARDS_PER_DAY = 6;

const CapacityPlanningLayout = () => {
  const {
    versions,
    loaded: versionsLoaded,
    loading: versionsLoading,
    error: versionsError,
    getVersionOptions,
  } = useConfigurationVersions();
  const { allowedConfigVersions, loading: roleLoading } = useUserRole();
  const intl = useIntl();
  const { formatFixed, formatNumber, formatPercent } = useFormatters();
  const callerScope = { allowedConfigVersions, loading: roleLoading };
  const [selectedConfigVersion, setSelectedConfigVersion] = useState<SelectOption | null>(null);
  const { mergedConfig: configurationUntyped, fetchConfiguration } = useConfiguration(
    !selectedConfigVersion && isProfileReadable('default', versions, callerScope) ? 'default' : null,
  );
  const configuration = configurationUntyped as Configuration | null;
  const openingProfile = chooseOpeningProfile(
    { versions, loaded: versionsLoaded, loading: versionsLoading, error: versionsError },
    callerScope,
  );
  const { settings: deploymentSettings } = useSettingsContext();
  const {
    documents,
    getDocumentDetailsFromIds,
    hasListBeenLoaded,
    isDocumentsListLoading,
    setIsDocumentsListLoading,
    periodsToLoad,
    setPeriodsToLoad,
    customDateRange,
    setCustomDateRange,
  } = useDocumentsContext();

  // The list is loaded by whichever page asks for it first, and only the Document
  // List used to ask, so opening Capacity Planning directly left Populate with
  // nothing to read ("Please visit the Documents tab first").
  useEffect(() => {
    // The same guard the Document List uses before starting the load.
    if (!isDocumentsListLoading && !hasListBeenLoaded) {
      setIsDocumentsListLoading(true);
    }
  }, []); // Once, on mount: afterwards the list hook owns reloading

  // Log documents availability for debugging
  useEffect(() => {
    logger.debug('[CapacityPlanning] Documents from context:', documents?.length || 0, 'documents');
    logger.debug('[CapacityPlanning] Loading state:', isDocumentsListLoading);
  }, [documents, isDocumentsListLoading]);

  // Log configuration availability for debugging
  useEffect(() => {
    logger.debug('[CapacityPlanning] Configuration loaded:', configuration ? 'Yes' : 'No');
    if (configuration) {
      logger.debug('[CapacityPlanning] Config classes:', configuration.classes?.length || 0);
    }
  }, [configuration]);

  // Set default to active version (or first scoped version) when versions are loaded
  useEffect(() => {
    if (versions.length > 0 && !selectedConfigVersion) {
      const versionOptions = getVersionOptions();
      const activeVersion = versions.find((v) => v.isActive);
      if (activeVersion) {
        const activeVersionOption = versionOptions.find((option) => option.value === activeVersion.versionName);
        if (activeVersionOption) {
          logger.debug('Setting selected configuration profile to active:', activeVersionOption.value);
          setSelectedConfigVersion(activeVersionOption);
          return;
        }
      }
      // Fallback: select first available (scoped) version
      if (versionOptions.length > 0) {
        logger.debug('Using first available scoped version:', versionOptions[0].value);
        setSelectedConfigVersion(versionOptions[0]);
      }
    }
  }, [versions, selectedConfigVersion]); // getVersionOptions is not memoized

  // Fetch configuration when selected version changes
  useEffect(() => {
    if (selectedConfigVersion) {
      logger.debug('Fetching configuration for version:', selectedConfigVersion.value);
      fetchConfiguration(selectedConfigVersion.value, true); // Use silent=true to avoid showing loading state
    }
  }, [selectedConfigVersion]); // fetchConfiguration is not memoized, so we only depend on selectedConfigVersion

  // Auto-populate avgPages from processed documents on component mount
  useEffect(() => {
    // Remove auto-population to avoid errors
  }, []); // Remove documents dependency

  const [documentConfigs, setDocumentConfigs] = useState<DocumentConfig[]>([
    {
      type: '',
      avgPages: '',
      ocrTokens: '',
      classificationTokens: '',
      extractionTokens: '',
      summarizationTokens: '',
      assessmentTokens: '',
    },
  ]);

  const [_configurationError, _setConfigurationError] = useState<string | null>(null);

  const [processingConfig, setProcessingConfig] = useState<ProcessingConfig>(() => ({
    timeSlots: [{ hour: '9', documentType: '', docsPerHour: '' }], // Start with 9 AM
    maxLatency: UI_CONSTANTS.defaultMaxLatency,
  }));

  const [loading, setLoading] = useState(false);
  // Populate reads documents in rounds, so it takes long enough to need its own state.
  const [isPopulating, setIsPopulating] = useState(false);
  const [samplingCounts, setSamplingCounts] = useState<{ readCount: number; olderCount: number } | null>(null);
  const samplingNote = samplingCounts ? intl.formatMessage(populateMessages.samplingNote, samplingCounts) : null;
  // Documents already read this session, so each press reaches further back.
  const readDetailKeysRef = useRef<Set<string>>(new Set());
  const [hasCalculated, setHasCalculated] = useState(false);
  const [rawResults, setResults] = useState<CapacityResult | null>(null);
  // The text of a result the page built itself is made here, from its code, so a language switch
  // (or the catalog arriving after the first render) shows the right language.
  const results = useMemo(() => localizeResult(rawResults, intl), [rawResults, intl]);
  const [recentDocuments, setRecentDocuments] = useState<RecentDocument[]>([]);
  const [showDocumentPicker, setShowDocumentPicker] = useState(false);
  const [selectedDocuments, setSelectedDocuments] = useState<RecentDocument[]>([]);
  const [notifications, setNotifications] = useState<Notification[]>([]);
  const [isDateRangeModalVisible, setIsDateRangeModalVisible] = useState(false);
  // The range is kept by its value; its label is made at render, in the language then chosen.
  const [latencyTimeRangeValue, setLatencyTimeRangeValue] = useState('24');
  const latencyTimeRangeOptions = LATENCY_RANGES.map(({ value, label }) => ({ value, label: intl.formatMessage(label) }));
  const latencyTimeRange = latencyTimeRangeOptions.find((option) => option.value === latencyTimeRangeValue) ?? latencyTimeRangeOptions[2];

  // Helper function to add notifications
  const addNotification = (type: string, content: React.ReactNode, header: string | null = null, dismissible = true) => {
    const id = Date.now().toString();
    const notification: Notification = {
      id,
      type, // 'success', 'error', 'warning', 'info'
      content,
      dismissible,
      onDismiss: () => setNotifications((prev) => prev.filter((n) => n.id !== id)),
      ...(header ? { header } : {}),
    };
    setNotifications((prev) => [...prev, notification]);

    // Auto-dismiss success/info notifications after 5 seconds
    if (type === 'success' || type === 'info') {
      setTimeout(() => {
        setNotifications((prev) => prev.filter((n) => n.id !== id));
      }, 5000);
    }
  };

  // Handle time period changes - uses context's time range state
  const handlePeriodChange = (shardCount: number) => {
    if (setPeriodsToLoad) {
      setPeriodsToLoad(shardCount);
    }
  };

  // Handle custom date range apply - uses context's time range state
  const handleCustomDateRangeApply = (dateRange: { startDateTime: string; endDateTime: string }) => {
    setIsDateRangeModalVisible(false);
    if (setCustomDateRange) {
      setCustomDateRange(dateRange);
    }
  };

  // The class schema a document type was named after, matched the way the type
  // options are built from `configuration.classes`.
  const classSchemaFor = (docType: string) =>
    configuration?.classes?.find((docClass) => (docClass['x-aws-idp-document-type'] || docClass.name || docClass.$id) === docType);

  // Check if granular assessment is enabled in configuration
  // v0.6: confidence enable + granular live under extraction.confidence
  // (fall back to legacy assessment.* for pre-migration configs).
  const isGranularAssessmentEnabled = () => {
    const confidence = configuration?.extraction?.confidence;
    // Check if confidence assessment is enabled at all
    if ((confidence?.enabled ?? configuration?.assessment?.enabled) === false) {
      return false;
    }
    // Check if granular assessment specifically is enabled
    if ((confidence?.granular?.enabled ?? configuration?.assessment?.granular?.enabled) === false) {
      return false;
    }
    // Default to true if not explicitly disabled
    return true;
  };

  // Helper function to extract token and request values from metering data structure
  const extractTokensAndRequestsFromMetering = (meteringData: Record<string, unknown>) => {
    // Calculate estimated request count based on token usage patterns
    // Large token counts typically indicate multiple API requests due to chunking
    const estimateRequestsFromTokens = (tokens: number, stepType: string) => {
      if (!tokens || tokens === 0) return 0;

      // Per-step request size the planner assumes; a step with no entry uses the default.
      const maxTokensPerRequest = UI_CONSTANTS.defaultTokensByStep[stepType] ?? UI_CONSTANTS.defaultMaxTokensPerRequest;

      // Estimate requests based on token chunking
      return Math.max(1, Math.ceil(tokens / maxTokensPerRequest));
    };

    const data = {
      ocrTokens: 0,
      classificationTokens: 0,
      extractionTokens: 0,
      assessmentTokens: 0,
      summarizationTokens: 0,
      ocrRequests: 0,
      classificationRequests: 0,
      extractionRequests: 0,
      assessmentRequests: 0,
      summarizationRequests: 0,
      avgPages: 0, // Extract actual page count from OCR requests
    };

    // Extract tokens and estimate requests from context-prefixed keys
    Object.entries(meteringData).forEach(([key, value]) => {
      if (typeof value === 'object' && value !== null) {
        const metrics = value as MeteringMetrics;
        if (key.startsWith('OCR/')) {
          const tokenCount = metrics.totalTokens || (metrics.inputTokens || 0) + (metrics.outputTokens || 0);
          data.ocrTokens += Number(tokenCount) || 0;
          data.ocrRequests += estimateRequestsFromTokens(tokenCount, 'OCR');
          // Extract page count from OCR bedrock requests (OCR processes each page as a separate API call)
          if (key.includes('/bedrock/') && metrics.requests) {
            const pageCount = Number(metrics.requests) || 0;
            data.avgPages = Math.max(data.avgPages, pageCount);
            logger.debug(`📄 Extracted page count from ${key}: ${pageCount} pages`);
          }
        } else if (CLASSIFICATION_METERING_PREFIXES.some((prefix) => key.startsWith(prefix))) {
          const tokenCount = metrics.totalTokens || (metrics.inputTokens || 0) + (metrics.outputTokens || 0);
          data.classificationTokens += Number(tokenCount) || 0;
          data.classificationRequests += estimateRequestsFromTokens(tokenCount, STEP_NAMES.classification);
        } else if (key.startsWith('Extraction/') || key.startsWith('ExtractionCorrection/')) {
          const tokenCount = metrics.totalTokens || (metrics.inputTokens || 0) + (metrics.outputTokens || 0);
          data.extractionTokens += Number(tokenCount) || 0;
          data.extractionRequests += estimateRequestsFromTokens(tokenCount, STEP_NAMES.extraction);
        } else if (key.startsWith('Assessment/')) {
          const tokenCount = metrics.totalTokens || (metrics.inputTokens || 0) + (metrics.outputTokens || 0);
          data.assessmentTokens += Number(tokenCount) || 0;
          data.assessmentRequests += estimateRequestsFromTokens(tokenCount, STEP_NAMES.assessment);
        } else if (key.startsWith('GranularAssessment/')) {
          // GranularAssessment tokens are included only when granular assessment is enabled in config
          // When disabled, these tokens should not be counted for capacity planning
          if (isGranularAssessmentEnabled()) {
            const tokenCount = metrics.totalTokens || (metrics.inputTokens || 0) + (metrics.outputTokens || 0);
            data.assessmentTokens += Number(tokenCount) || 0;
            data.assessmentRequests += estimateRequestsFromTokens(tokenCount, STEP_NAMES.assessment);
          }
        } else if (key.startsWith('Summarization/')) {
          const tokenCount = metrics.totalTokens || (metrics.inputTokens || 0) + (metrics.outputTokens || 0);
          data.summarizationTokens += Number(tokenCount) || 0;
          data.summarizationRequests += estimateRequestsFromTokens(tokenCount, STEP_NAMES.summarization);
        } else if (isBlueprintMeteringKey(key) && metrics.pages) {
          const pages = Number(metrics.pages) || 0;
          // Extract page count from Blueprint-mode metering (either service)
          data.avgPages = Math.max(data.avgPages, pages);
          logger.debug(`📄 Extracted page count from Blueprint-mode ${key}: ${pages} pages`);
          const totalTokens = pages * UI_CONSTANTS.bdaTokensPerPage;
          data.summarizationTokens += totalTokens;
          data.summarizationRequests += estimateRequestsFromTokens(totalTokens, STEP_NAMES.summarization);
        }
        // Also check for PageCount field in metrics (common pattern)
        if (metrics.pages && !key.startsWith('BDAProject/') && !key.startsWith('TextractInsights/')) {
          const pageCount = Number(metrics.pages) || 0;
          data.avgPages = Math.max(data.avgPages, pageCount);
          logger.debug(`📄 Extracted page count from ${key}.pages: ${pageCount} pages`);
        }
        if (metrics.pageCount) {
          const pageCount = Number(metrics.pageCount) || 0;
          data.avgPages = Math.max(data.avgPages, pageCount);
          logger.debug(`📄 Extracted page count from ${key}.pageCount: ${pageCount} pages`);
        }
        if (metrics.PageCount) {
          const pageCount = Number(metrics.PageCount) || 0;
          data.avgPages = Math.max(data.avgPages, pageCount);
          logger.debug(`📄 Extracted page count from ${key}.PageCount: ${pageCount} pages`);
        }
      }
    });

    return data;
  };

  // Helper function to get configured document types from configuration
  const getConfiguredDocumentTypes = () => {
    const configuredTypes = new Set();

    if (configuration?.classes && Array.isArray(configuration.classes)) {
      configuration.classes.forEach((docClass) => {
        // Handle both legacy format and JSON Schema format
        if (docClass['x-aws-idp-document-type']) {
          configuredTypes.add(docClass['x-aws-idp-document-type']);
        } else if (docClass.name) {
          configuredTypes.add(docClass.name);
        } else if (docClass.$id) {
          configuredTypes.add(docClass.$id);
        }
      });
    }

    return configuredTypes;
  };

  // Helper function to validate a document for capacity planning
  // Returns { valid: boolean, error?: string, documentClass?: string }
  const validateDocumentForCapacityPlanning = (doc: UIDocument) => {
    const configuredTypes = getConfiguredDocumentTypes();

    // Check if document has sections
    const sections: Section[] = doc.Sections || [];

    // Get unique classes from sections
    const uniqueClasses = new Set<string>();
    sections.forEach((section: Section) => {
      if (section.Class) {
        uniqueClasses.add(section.Class);
      }
    });

    // Also check DocumentClass field
    if (doc.DocumentClass) {
      uniqueClasses.add(doc.DocumentClass);
    }

    // Add diagnostic logging
    logger.debug(`🔍 Validating document: ${doc.ObjectKey}`);
    logger.debug(`  - Sections: ${sections.length}`);
    logger.debug(`  - DocumentClass field: ${doc.DocumentClass || 'none'}`);
    logger.debug(
      `  - Classes from Sections: ${
        sections
          .map((s: Section) => s.Class)
          .filter(Boolean)
          .join(', ') || 'none'
      }`,
    );
    logger.debug(`  - Unique classes found: ${Array.from(uniqueClasses).join(', ') || 'none'}`);
    logger.debug(`  - Configured types: ${Array.from(configuredTypes).join(', ')}`);

    // Allow multi-class documents but flag them
    const isMultiClass = uniqueClasses.size > 1;
    const documentClasses = Array.from(uniqueClasses);

    // If no classification, return error
    if (uniqueClasses.size === 0) {
      return {
        valid: false,
        documentKey: String(doc.ObjectKey),
        documentClass: null as string | null,
        documentClasses: [] as string[],
        isMultiClass: false,
      };
    }

    if (isMultiClass) {
      logger.debug(`  ⚠️  Multi-class document with ${documentClasses.length} classes: ${documentClasses.join(', ')}`);
    }

    // For single-class, documentClass is the one class; for multi-class, it's a concatenated string for display
    const documentClass = isMultiClass ? documentClasses.join(', ') : documentClasses[0];

    // Verify the class exists in configured document types
    // NOTE: For capacity planning, we allow documents with any classification as long as they have metering data
    // This allows using previously processed documents even if they were processed with a different configuration
    if (configuredTypes.size > 0) {
      if (isMultiClass) {
        // Check each class for multi-class documents
        documentClasses.forEach((cls) => {
          if (!configuredTypes.has(cls)) {
            logger.debug(`  ⚠️  Document class "${cls}" NOT found in configured types (${Array.from(configuredTypes).join(', ')})`);
            logger.debug(`  ℹ️  Allowing for capacity planning since document has metering data`);
          }
        });
      } else {
        if (!configuredTypes.has(documentClass)) {
          logger.debug(`  ⚠️  Document class "${documentClass}" NOT found in configured types (${Array.from(configuredTypes).join(', ')})`);
          logger.debug(`  ℹ️  Allowing for capacity planning since document has metering data`);
        } else {
          logger.debug(`  ✅ Document class "${documentClass}" found in configured types`);
        }
      }
    }

    logger.debug(`  ✅ Document validated successfully (multi-class: ${isMultiClass}): ${documentClass}`);
    return {
      valid: true,
      documentClass,
      documentClasses, // Array of all classes for multi-class documents
      isMultiClass, // Flag indicating if this is a multi-class document
    };
  };

  const fetchRecentDocuments = async () => {
    if (isPopulating) return;
    setIsPopulating(true);
    logger.debug('fetchRecentDocuments called');
    logger.debug('documents:', documents);

    try {
      if (!documents || documents.length === 0) {
        // A backstop for the mount effect's request; normally the load has started.
        if (!hasListBeenLoaded) {
          setIsDocumentsListLoading(true);
        }
        addNotification(
          'warning',
          isDocumentsListLoading || !hasListBeenLoaded
            ? intl.formatMessage(populateMessages.stillLoading)
            : intl.formatMessage(populateMessages.noneInPeriod),
          intl.formatMessage(populateMessages.noDocumentsHeader),
        );
        return;
      }

      // List rows carry no Metering or Sections; fetch the full record of the most
      // recent completed documents so their token counts and classes can be read.
      const detailKeys = documentsNeedingDetail(documents, MAX_DOCUMENTS_TO_DETAIL, readDetailKeysRef.current);
      const detailed = await fetchInChunks(detailKeys, (chunk) => getDocumentDetailsFromIds(chunk, { reportErrors: false }));
      const beyondCap = documentsBeyondCap(documents, MAX_DOCUMENTS_TO_DETAIL, readDetailKeysRef.current);
      setSamplingCounts(beyondCap > 0 ? { readCount: detailKeys.length, olderCount: beyondCap } : null);
      // Only what came back counts as read: a failed read is the one worth retrying.
      detailed.forEach((doc) => readDetailKeysRef.current.add(String(doc.ObjectKey)));
      const unreadable = detailKeys.length - detailed.length;
      if (unreadable > 0) {
        addNotification(
          'warning',
          intl.formatMessage(populateMessages.skippedUnreadable, { unreadable, total: detailKeys.length }),
          intl.formatMessage(populateMessages.skippedHeader),
        );
      }
      const pool = withDetails(documents, detailed);

      // Get configured document types for validation
      const configuredTypes = getConfiguredDocumentTypes();
      logger.debug('Configured document types:', Array.from(configuredTypes));

      logger.debug('Populate: documents considered', { listed: pool.length, fetchedInFull: detailed.length });

      // Check different document statuses
      const completedDocs = pool.filter((doc) => doc.ObjectStatus === 'COMPLETED');
      const docsWithMetering = pool.filter((doc) => doc.Metering);
      const completedWithMetering = pool.filter((doc) => doc.ObjectStatus === 'COMPLETED' && doc.Metering);

      logger.debug('Completed documents:', completedDocs.length);
      logger.debug('Documents with metering:', docsWithMetering.length);
      logger.debug('Completed with metering:', completedWithMetering.length);

      // Log first completed document details
      if (completedDocs.length > 0) {
        logger.debug('First completed document:', completedDocs[0]);
        logger.debug('First completed document Metering field:', completedDocs[0].Metering);
      }

      // Try to find any documents with metering data, regardless of status
      let candidateDocuments = completedWithMetering;

      // If no completed documents with metering, try any documents with metering
      if (candidateDocuments.length === 0) {
        candidateDocuments = docsWithMetering;
        logger.debug('No completed documents with metering, trying any documents with metering');
      }

      // If still no documents, show detailed error
      if (candidateDocuments.length === 0) {
        const statusCounts: Record<string, number> = {};
        pool.forEach((doc) => {
          const status = String(doc.ObjectStatus ?? 'Unknown');
          statusCounts[status] = (statusCounts[status] || 0) + 1;
        });

        addNotification(
          'error',
          <>
            <Box>{intl.formatMessage(populateMessages.noMeteringTitle)}</Box>
            <Box variant="p">
              {intl.formatMessage(populateMessages.statusBreakdown)}
              <ul style={{ marginTop: '8px', paddingLeft: '20px' }}>
                {Object.entries(statusCounts).map(([status, count]) => (
                  <li key={status}>
                    {intl.formatMessage(populateMessages.statusCount, {
                      status: statusLabel(status === 'Unknown' ? '' : status, intl),
                      count,
                    })}
                  </li>
                ))}
              </ul>
            </Box>
            <Box variant="small">{intl.formatMessage(populateMessages.missingMetering)}</Box>
          </>,
          intl.formatMessage(populateMessages.noMeteringHeader),
        );
        return;
      }

      // Map documents with metering data and validate for capacity planning
      const validationErrors: string[] = [];
      const validDocuments = candidateDocuments
        .map((doc) => {
          const meteringData = parseMetering(doc.Metering as string) || {};
          if (!meteringData || Object.keys(meteringData).length === 0) {
            logger.warn('Failed to parse metering data for', doc.ObjectKey);
            return null;
          }

          // Validate document for capacity planning (single-class only)
          const validation = validateDocumentForCapacityPlanning(doc);

          if (!validation.valid) {
            validationErrors.push(
              validation.documentKey
                ? intl.formatMessage(populateMessages.noClassification, { documentKey: validation.documentKey })
                : intl.formatMessage(populateMessages.unknownValidation),
            );
            logger.warn('Document validation failed:', validation.documentKey);
            return null;
          }

          // Extract token and request values from the metering data structure
          const extractedData = extractTokensAndRequestsFromMetering(meteringData);

          // Also check document-level page count fields
          if (extractedData.avgPages === 0) {
            // Check for PageCount at document level
            if (doc.PageCount) {
              extractedData.avgPages = Number(doc.PageCount) || 0;
              logger.debug(`📄 Extracted page count from doc.PageCount: ${extractedData.avgPages} pages`);
            } else if (doc.pageCount) {
              extractedData.avgPages = Number(doc.pageCount) || 0;
              logger.debug(`📄 Extracted page count from doc.pageCount: ${extractedData.avgPages} pages`);
            } else if (doc.Pages) {
              extractedData.avgPages = Number(doc.Pages) || 0;
              logger.debug(`📄 Extracted page count from doc.Pages: ${extractedData.avgPages} pages`);
            } else if (doc.Sections && doc.Sections.length > 0) {
              // Try to get page count from sections
              const maxEndPage = Math.max(
                ...(doc.Sections as unknown as Array<Record<string, unknown>>).map(
                  (s) => (s.EndPage as number) || (s.endPage as number) || 0,
                ),
              );
              if (maxEndPage > 0) {
                extractedData.avgPages = maxEndPage;
                logger.debug(`📄 Extracted page count from Sections EndPage: ${extractedData.avgPages} pages`);
              }
            }
          }

          logger.debug('Extracted data for', doc.ObjectKey, ':', extractedData);

          return {
            ObjectKey: String(doc.ObjectKey),
            documentClass: validation.documentClass,
            documentClasses: validation.documentClasses as string[], // Array of all classes
            isMultiClass: validation.isMultiClass, // Flag for multi-class documents
            InitialEventTime: doc.InitialEventTime as string | undefined,
            ObjectStatus: doc.ObjectStatus as string | undefined,
            metering: extractedData,
          } as RecentDocument;
        })
        .filter((doc) => doc !== null);

      // Show validation errors if any documents were skipped
      if (validationErrors.length > 0) {
        logger.warn('Validation errors:', validationErrors);
        addNotification(
          'warning',
          <>
            <Box>{intl.formatMessage(populateMessages.skippedCount, { count: validationErrors.length })}</Box>
            <Box variant="p">
              <ul style={{ marginTop: '8px', paddingLeft: '20px', maxHeight: '200px', overflowY: 'auto' }}>
                {validationErrors.slice(0, 5).map((error, idx) => (
                  <li key={idx} style={{ marginBottom: '8px' }}>
                    {error}
                  </li>
                ))}
                {validationErrors.length > 5 && (
                  <li>{intl.formatMessage(populateMessages.moreErrors, { count: validationErrors.length - 5 })}</li>
                )}
              </ul>
            </Box>
            <Box variant="small">{intl.formatMessage(populateMessages.singleClassNote)}</Box>
          </>,
          intl.formatMessage(populateMessages.validationHeader),
        );
      }

      logger.debug('Valid documents found:', validDocuments.length);
      setRecentDocuments(validDocuments);
      setSelectedDocuments([]);
      setShowDocumentPicker(true);
    } catch (error) {
      logger.error('Error processing documents:', error);
      addNotification(
        'error',
        intl.formatMessage(populateMessages.processingFailed),
        intl.formatMessage(populateMessages.processingErrorHeader),
      );
    } finally {
      setIsPopulating(false);
    }
  };

  const populateTokensFromDocument = (selectedDoc: RecentDocument) => {
    if (!selectedDoc.metering) return;

    const metering = selectedDoc.metering;
    const isMultiClass = selectedDoc.isMultiClass || false;
    const documentClasses = selectedDoc.documentClasses || [selectedDoc.documentClass];

    let updatedConfigs = [...documentConfigs];

    if (isMultiClass) {
      // Multi-class document: divide tokens equally among all classes
      const numClasses = documentClasses.length;
      logger.debug(`📊 Populating multi-class document with ${numClasses} classes:`, documentClasses);

      documentClasses.forEach((docType) => {
        const existingIndex = updatedConfigs.findIndex((config) => config.type === docType);

        // Divide tokens by number of classes for estimation
        const newConfig = {
          type: docType,
          avgPages: Math.round((metering.avgPages || 0) / numClasses) || '',
          ocrTokens: metering.ocrTokens !== undefined ? Math.round(metering.ocrTokens / numClasses) : '',
          classificationTokens: metering.classificationTokens !== undefined ? Math.round(metering.classificationTokens / numClasses) : '',
          extractionTokens: metering.extractionTokens !== undefined ? Math.round(metering.extractionTokens / numClasses) : '',
          assessmentTokens: metering.assessmentTokens !== undefined ? Math.round(metering.assessmentTokens / numClasses) : '',
          summarizationTokens: metering.summarizationTokens !== undefined ? Math.round(metering.summarizationTokens / numClasses) : '',
          ocrRequests: metering.ocrRequests !== undefined ? Math.round(metering.ocrRequests / numClasses) : '',
          classificationRequests:
            metering.classificationRequests !== undefined ? Math.round(metering.classificationRequests / numClasses) : '',
          extractionRequests: metering.extractionRequests !== undefined ? Math.round(metering.extractionRequests / numClasses) : '',
          assessmentRequests: metering.assessmentRequests !== undefined ? Math.round(metering.assessmentRequests / numClasses) : '',
          summarizationRequests:
            metering.summarizationRequests !== undefined ? Math.round(metering.summarizationRequests / numClasses) : '',
        };

        if (existingIndex >= 0) {
          updatedConfigs[existingIndex] = { ...updatedConfigs[existingIndex], ...newConfig };
        } else {
          updatedConfigs = [...updatedConfigs, newConfig];
        }
      });

      // Show warning notification for multi-class documents
      addNotification(
        'info',
        <>
          <Box>{intl.formatMessage(populateMessages.multiPopulated, { documentKey: selectedDoc.ObjectKey, strong: strongChunks })}</Box>
          <Box variant="p" margin={{ top: 'xs' }}>
            {intl.formatMessage(populateMessages.multiRows, { count: numClasses, classes: documentClasses.join(', ') })}
          </Box>
          <Box variant="small" color="text-status-warning" margin={{ top: 'xs' }}>
            {intl.formatMessage(populateMessages.multiWarning)}
          </Box>
        </>,
        intl.formatMessage(populateMessages.multiHeader),
      );
    } else {
      // Single-class document: use values as-is
      const docType = documentClasses[0];
      const existingIndex = updatedConfigs.findIndex((config) => config.type === docType);

      const newConfig = {
        type: docType,
        avgPages: metering.avgPages || '',
        ocrTokens: metering.ocrTokens !== undefined ? metering.ocrTokens : '',
        classificationTokens: metering.classificationTokens !== undefined ? metering.classificationTokens : '',
        extractionTokens: metering.extractionTokens !== undefined ? metering.extractionTokens : '',
        assessmentTokens: metering.assessmentTokens !== undefined ? metering.assessmentTokens : '',
        summarizationTokens: metering.summarizationTokens !== undefined ? metering.summarizationTokens : '',
        ocrRequests: metering.ocrRequests !== undefined ? metering.ocrRequests : '',
        classificationRequests: metering.classificationRequests !== undefined ? metering.classificationRequests : '',
        extractionRequests: metering.extractionRequests !== undefined ? metering.extractionRequests : '',
        assessmentRequests: metering.assessmentRequests !== undefined ? metering.assessmentRequests : '',
        summarizationRequests: metering.summarizationRequests !== undefined ? metering.summarizationRequests : '',
      };

      if (existingIndex >= 0) {
        updatedConfigs[existingIndex] = { ...updatedConfigs[existingIndex], ...newConfig };
      } else {
        updatedConfigs = [...updatedConfigs, newConfig];
      }

      addNotification(
        'success',
        intl.formatMessage(populateMessages.singlePopulated, { documentKey: selectedDoc.ObjectKey }),
        intl.formatMessage(populateMessages.singleHeader, { documentType: docType }),
      );
    }

    // Remove empty document configurations
    const filteredConfigs = updatedConfigs.filter((config) => {
      const hasType = config.type && config.type.trim() !== '';
      const hasTokens =
        config.ocrTokens !== undefined ||
        config.classificationTokens !== undefined ||
        config.extractionTokens !== undefined ||
        config.assessmentTokens !== undefined ||
        config.summarizationTokens !== undefined;
      return hasType && hasTokens;
    });

    setDocumentConfigs(filteredConfigs);
    setShowDocumentPicker(false);
    setSelectedDocuments([]);
  };

  const populateTokensFromMultipleDocuments = () => {
    if (selectedDocuments.length === 0) return;

    let updatedConfigs = [...documentConfigs];
    let multiClassCount = 0;

    selectedDocuments.forEach((selectedDoc) => {
      if (!selectedDoc.metering) return;

      const metering = selectedDoc.metering;
      const isMultiClass = selectedDoc.isMultiClass || false;
      const documentClasses = selectedDoc.documentClasses || [selectedDoc.documentClass];

      if (isMultiClass) {
        multiClassCount++;
        // Multi-class document: divide tokens equally among all classes
        const numClasses = documentClasses.length;

        documentClasses.forEach((docType) => {
          const existingIndex = updatedConfigs.findIndex((config) => config.type === docType);

          const newConfig = {
            type: docType,
            avgPages: Math.round((metering.avgPages || 0) / numClasses) || '',
            ocrTokens: metering.ocrTokens !== undefined ? Math.round(metering.ocrTokens / numClasses) : '',
            classificationTokens: metering.classificationTokens !== undefined ? Math.round(metering.classificationTokens / numClasses) : '',
            extractionTokens: metering.extractionTokens !== undefined ? Math.round(metering.extractionTokens / numClasses) : '',
            assessmentTokens: metering.assessmentTokens !== undefined ? Math.round(metering.assessmentTokens / numClasses) : '',
            summarizationTokens: metering.summarizationTokens !== undefined ? Math.round(metering.summarizationTokens / numClasses) : '',
            ocrRequests: metering.ocrRequests !== undefined ? Math.round(metering.ocrRequests / numClasses) : '',
            classificationRequests:
              metering.classificationRequests !== undefined ? Math.round(metering.classificationRequests / numClasses) : '',
            extractionRequests: metering.extractionRequests !== undefined ? Math.round(metering.extractionRequests / numClasses) : '',
            assessmentRequests: metering.assessmentRequests !== undefined ? Math.round(metering.assessmentRequests / numClasses) : '',
            summarizationRequests:
              metering.summarizationRequests !== undefined ? Math.round(metering.summarizationRequests / numClasses) : '',
          };

          if (existingIndex >= 0) {
            updatedConfigs[existingIndex] = { ...updatedConfigs[existingIndex], ...newConfig };
          } else {
            updatedConfigs = [...updatedConfigs, newConfig];
          }
        });
      } else {
        // Single-class document: use values as-is
        const docType = documentClasses[0];
        const existingIndex = updatedConfigs.findIndex((config) => config.type === docType);

        const newConfig = {
          type: docType,
          avgPages: metering.avgPages || '',
          ocrTokens: metering.ocrTokens !== undefined ? metering.ocrTokens : '',
          classificationTokens: metering.classificationTokens !== undefined ? metering.classificationTokens : '',
          extractionTokens: metering.extractionTokens !== undefined ? metering.extractionTokens : '',
          assessmentTokens: metering.assessmentTokens !== undefined ? metering.assessmentTokens : '',
          summarizationTokens: metering.summarizationTokens !== undefined ? metering.summarizationTokens : '',
          ocrRequests: metering.ocrRequests !== undefined ? metering.ocrRequests : '',
          classificationRequests: metering.classificationRequests !== undefined ? metering.classificationRequests : '',
          extractionRequests: metering.extractionRequests !== undefined ? metering.extractionRequests : '',
          assessmentRequests: metering.assessmentRequests !== undefined ? metering.assessmentRequests : '',
          summarizationRequests: metering.summarizationRequests !== undefined ? metering.summarizationRequests : '',
        };

        if (existingIndex >= 0) {
          updatedConfigs[existingIndex] = { ...updatedConfigs[existingIndex], ...newConfig };
        } else {
          updatedConfigs = [...updatedConfigs, newConfig];
        }
      }
    });

    const filteredConfigs = updatedConfigs.filter((config) => {
      const hasType = config.type && config.type.trim() !== '';
      const hasTokens =
        config.ocrTokens !== undefined ||
        config.classificationTokens !== undefined ||
        config.extractionTokens !== undefined ||
        config.assessmentTokens !== undefined ||
        config.summarizationTokens !== undefined;
      return hasType && hasTokens;
    });

    setDocumentConfigs(filteredConfigs);
    setShowDocumentPicker(false);
    setSelectedDocuments([]);

    // Show notification with info about multi-class documents if any were included
    if (multiClassCount > 0) {
      addNotification(
        'info',
        <>
          <Box>{intl.formatMessage(populateMessages.manyPopulated, { count: selectedDocuments.length, strong: strongChunks })}</Box>
          <Box variant="p" margin={{ top: 'xs' }}>
            {intl.formatMessage(populateMessages.manyMulti, { count: multiClassCount })}
          </Box>
          <Box variant="small" color="text-status-warning" margin={{ top: 'xs' }}>
            {intl.formatMessage(populateMessages.manyWarning)}
          </Box>
        </>,
        intl.formatMessage(populateMessages.manyHeader),
      );
    } else {
      addNotification(
        'success',
        intl.formatMessage(populateMessages.manySuccess, { count: selectedDocuments.length }),
        intl.formatMessage(populateMessages.manyHeader),
      );
    }
  };

  const _handleDocumentSelection = (document: RecentDocument, isSelected: boolean) => {
    if (isSelected) {
      setSelectedDocuments([...selectedDocuments, document]);
    } else {
      setSelectedDocuments(selectedDocuments.filter((doc) => doc.ObjectKey !== document.ObjectKey));
    }
  };

  // Helper function to get readable model display name
  const getModelDisplayName = (modelId: string | undefined) => {
    if (!modelId) return intl.formatMessage(populateMessages.notConfigured);

    // Extract readable name from model ID
    let displayName = modelId;

    // Remove region prefix (e.g., "us.amazon.nova-lite-v1:0" -> "amazon.nova-lite-v1:0")
    if (displayName.includes('.')) {
      const parts = displayName.split('.');
      if (parts.length > 2) {
        displayName = parts.slice(1).join('.');
      }
    }

    // Remove version suffix (e.g., "amazon.nova-lite-v1:0" -> "amazon.nova-lite-v1")
    if (displayName.includes(':')) {
      displayName = displayName.split(':')[0];
    }

    // Clean up common prefixes
    displayName = displayName.replace(/^amazon\./, '').replace(/^anthropic\./, '');

    return displayName;
  };

  const timeSlotOptions = Array.from({ length: 24 }, (_, i) => {
    const currentHour = String(i).padStart(2, '0');
    const nextHour = String((i + 1) % 24).padStart(2, '0');
    return {
      label: `${currentHour}:00 - ${nextHour}:00`,
      value: String(i),
    };
  });

  const documentTypeOptions = useMemo(() => {
    const defaultOption = { label: intl.formatMessage(populateMessages.selectDocumentType), value: '', disabled: true };

    // Only show document types from View/Edit Configuration (configuration.classes)
    let classOptions: SelectOption[] = [];
    if (configuration?.classes && Array.isArray(configuration.classes)) {
      classOptions = configuration.classes
        .map((docClass) => {
          // Handle both legacy format and JSON Schema format
          let documentTypeName;
          let description;

          if (docClass['x-aws-idp-document-type']) {
            // JSON Schema format - use x-aws-idp-document-type for the document type name
            documentTypeName = docClass['x-aws-idp-document-type'];
            description = docClass.description || intl.formatMessage(populateMessages.typeProcessing, { documentType: documentTypeName });
          } else if (docClass.name) {
            // Legacy format - use name field
            documentTypeName = docClass.name;
            description = docClass.description || intl.formatMessage(populateMessages.typeProcessing, { documentType: documentTypeName });
          } else if (docClass.$id) {
            // JSON Schema format fallback - use $id if x-aws-idp-document-type is missing
            documentTypeName = docClass.$id;
            description = docClass.description || intl.formatMessage(populateMessages.typeProcessing, { documentType: documentTypeName });
          } else {
            // Unknown format - skip this class
            return null;
          }

          return {
            label: documentTypeName,
            value: documentTypeName,
            description,
          };
        })
        .filter((item): item is NonNullable<typeof item> => item !== null); // Remove null entries
    }

    // If no classes configured, show a helpful message
    if (classOptions.length === 0) {
      return [
        defaultOption,
        {
          label: intl.formatMessage(populateMessages.noTypesConfigured),
          value: '',
          disabled: true,
          description: intl.formatMessage(populateMessages.addTypesInConfig),
        },
      ];
    }

    return [defaultOption, ...classOptions];
  }, [configuration, intl]);

  // Processing Schedule should only show configured document types
  const scheduleDocumentTypeOptions = useMemo(() => {
    const defaultOption = { label: intl.formatMessage(populateMessages.selectDocumentType), value: '', disabled: true };

    // Only include document types that have been configured in Document Processing
    const configuredOptions = documentConfigs
      .filter((config) => config.type && config.type !== '')
      .map((config) => ({
        label: config.type,
        value: config.type,
        description: intl.formatMessage(populateMessages.configureSchedule, { documentType: config.type }),
      }));

    if (configuredOptions.length === 0) {
      return [
        defaultOption,
        {
          label: intl.formatMessage(populateMessages.noTypesConfigured),
          value: '',
          disabled: true,
          description: intl.formatMessage(populateMessages.addTypesInTokens),
        },
      ];
    }

    return [defaultOption, ...configuredOptions];
  }, [documentConfigs, intl]);

  // Capacity planning sizes the pipeline (Textract + Bedrock) only. Every stack
  // deploys the unified pattern, and the calculator's API names the pipeline
  // `PATTERN-2`; Blueprint mode is not supported (see the BDA alert below).
  const getDeployedPattern = () => {
    if (deploymentSettings?.IDPPattern && String(deploymentSettings.IDPPattern).split(' ')[0].toLowerCase() === 'unified') {
      return PATTERN_UNIFIED;
    }

    // If data is still loading, return loading state
    if (!deploymentSettings) {
      return PATTERN_LOADING;
    }

    // No fallback - deployment settings must name the unified pattern
    return 'CONFIGURATION_REQUIRED';
  };

  // Initialize tokensPerDoc when component mounts or pattern changes
  // Removed automatic recalculation to keep tokens fully editable

  // Effect to refresh when configuration changes
  useEffect(() => {
    // Clear previous results when configuration changes to force recalculation
    if (configuration) {
      setResults(null);
      setHasCalculated(false);
    }
  }, [configuration]);

  const updateDocumentConfig = async (index: number, field: keyof DocumentConfig, value: string | number) => {
    const updated = [...documentConfigs];
    updated[index] = { ...updated[index], [field]: value };

    setDocumentConfigs(updated);
  };

  const removeDocumentConfig = (index: number) => {
    const updated = documentConfigs.filter((_, i) => i !== index);
    setDocumentConfigs(updated);
  };

  const addTimeSlot = () => {
    const updated = { ...processingConfig };
    updated.timeSlots.push({ hour: '9', documentType: '', docsPerHour: '' }); // Start empty
    setProcessingConfig(updated);
  };

  const addAllDocumentTypesAt9AM = () => {
    const updated = { ...processingConfig };
    // Get configured document types from the token usage section
    const configuredTypes = documentConfigs.filter((config) => config.type && config.type.trim() !== '').map((config) => config.type);

    if (configuredTypes.length === 0) {
      addNotification(
        'warning',
        intl.formatMessage(populateMessages.configureTypesFirst),
        intl.formatMessage(populateMessages.noTypesHeader),
      );
      return;
    }

    // Add one time slot per document type at 9 AM with 0 docs/hour
    configuredTypes.forEach((docType) => {
      updated.timeSlots.push({ hour: '9', documentType: docType, docsPerHour: '0' });
    });

    setProcessingConfig(updated);
    addNotification(
      'success',
      intl.formatMessage(scheduleMessages.addedAt9, { count: configuredTypes.length }),
      intl.formatMessage(scheduleMessages.updatedHeader),
    );
  };

  const autoFillBusinessHours = () => {
    const updated = { ...processingConfig };
    const configuredTypes = documentConfigs.filter((config) => config.type && config.type.trim() !== '').map((config) => config.type);

    if (configuredTypes.length === 0) {
      addNotification(
        'warning',
        intl.formatMessage(populateMessages.configureTypesFirst),
        intl.formatMessage(populateMessages.noTypesHeader),
      );
      return;
    }

    // Business hours: 8 AM to 6 PM (8-18)
    const businessHours = ['8', '9', '10', '11', '12', '13', '14', '15', '16', '17', '18'];

    // Add one time slot per document type per business hour with 0 docs/hour
    businessHours.forEach((hour) => {
      configuredTypes.forEach((docType) => {
        updated.timeSlots.push({ hour, documentType: docType, docsPerHour: '0' });
      });
    });

    setProcessingConfig(updated);
    addNotification(
      'info',
      intl.formatMessage(scheduleMessages.addedBusinessHours, { count: businessHours.length * configuredTypes.length }),
      intl.formatMessage(scheduleMessages.autoFilledHeader),
    );
  };

  const autoFillFullDay = () => {
    const updated = { ...processingConfig };
    const configuredTypes = documentConfigs.filter((config) => config.type && config.type.trim() !== '').map((config) => config.type);

    if (configuredTypes.length === 0) {
      addNotification(
        'warning',
        intl.formatMessage(populateMessages.configureTypesFirst),
        intl.formatMessage(populateMessages.noTypesHeader),
      );
      return;
    }

    // All 24 hours (0-23)
    const allHours = Array.from({ length: 24 }, (_, i) => i.toString());

    // Add one time slot per document type per hour with 0 docs/hour
    allHours.forEach((hour) => {
      configuredTypes.forEach((docType) => {
        updated.timeSlots.push({ hour, documentType: docType, docsPerHour: '0' });
      });
    });

    setProcessingConfig(updated);
    addNotification(
      'info',
      intl.formatMessage(scheduleMessages.addedFullDay, { count: allHours.length * configuredTypes.length }),
      intl.formatMessage(scheduleMessages.autoFilledHeader),
    );
  };

  const clearAllTimeSlots = () => {
    const updated = { ...processingConfig };
    updated.timeSlots = [{ hour: '9', documentType: '', docsPerHour: '' }]; // Reset to one empty slot
    setProcessingConfig(updated);
    addNotification('success', intl.formatMessage(scheduleMessages.cleared), intl.formatMessage(scheduleMessages.resetHeader));
  };

  const updateTimeSlot = (index: number, field: keyof TimeSlot, value: string) => {
    const updated = { ...processingConfig };
    updated.timeSlots[index] = { ...updated.timeSlots[index], [field]: value };
    setProcessingConfig(updated);
  };

  const removeTimeSlot = (index: number) => {
    const updated = { ...processingConfig };
    updated.timeSlots = updated.timeSlots.filter((_, i) => i !== index);
    setProcessingConfig(updated);
  };

  const calculateCapacityRequirements = async () => {
    setLoading(true);
    setHasCalculated(false);
    try {
      // Fetch the latest configuration before calculating
      // IMPORTANT: Use the selected configuration profile, not 'default'
      if (selectedConfigVersion) {
        await fetchConfiguration(selectedConfigVersion.value, true);
      }

      // Validate OCR tokens if Bedrock OCR is configured
      // Note: 0 is a valid value for tokens, only check for undefined/null/empty string/NaN
      if (configuration?.ocr?.backend === 'bedrock') {
        const hasDocumentsWithMissingOcrTokens = documentConfigs.some(
          (config) =>
            config.ocrTokens === undefined ||
            config.ocrTokens === null ||
            config.ocrTokens === '' ||
            (typeof config.ocrTokens === 'string' && config.ocrTokens.trim() === '') ||
            Number.isNaN(parseFloat(String(config.ocrTokens))),
        );

        if (hasDocumentsWithMissingOcrTokens) {
          setResults({
            success: false,
            clientError: 'missingOcrTokens',
            quotaRequirements: [],
          });
          setHasCalculated(true);
          setLoading(false);
          return;
        }
      }

      // Calculate total docs per hour from processing schedule time slots
      const totalDocsPerHour = processingConfig.timeSlots.reduce(
        (sum, slot) => sum + parseInt(String(slot.docsPerHour || 0), 10), // Default to 0 if empty
        0,
      );

      // Aggregate document configs from processing schedule
      const aggregatedDocConfigs: Record<
        string,
        {
          type: string;
          avgPages: number;
          ocrTokens: number;
          classificationTokens: number;
          extractionTokens: number;
          summarizationTokens: number;
          assessmentTokens: number;
          evaluationComparisons: number;
          docsPerHour: number;
          ocrRequests?: number;
          classificationRequests?: number;
          extractionRequests?: number;
          assessmentRequests?: number;
          summarizationRequests?: number;
        }
      > = {};
      processingConfig.timeSlots
        .filter((slot) => slot && slot.documentType && slot.documentType.trim() !== '') // Only process slots with valid document types
        .forEach((slot) => {
          const docType = slot.documentType;
          const docsPerHour = parseInt(String(slot.docsPerHour || 0), 10); // Default to 0 if empty

          if (!aggregatedDocConfigs[docType]) {
            // Find the document config for this type
            const docConfig = documentConfigs.find((config) => config.type === docType);

            if (!docConfig) {
              logger.warn(`Document type "${docType}" in schedule not found in Expected Token Usage. Skipping.`);
              return; // Skip this time slot if document config not found
            }

            aggregatedDocConfigs[docType] = {
              type: docType,
              avgPages: parseFloat(String(docConfig.avgPages)) || 0, // Use actual pages, 0 if not available
              ocrTokens: parseFloat(String(docConfig.ocrTokens || 0)),
              classificationTokens: parseFloat(String(docConfig.classificationTokens || 0)),
              extractionTokens: parseFloat(String(docConfig.extractionTokens || 0)),
              summarizationTokens: parseFloat(String(docConfig.summarizationTokens || 0)),
              assessmentTokens: parseFloat(String(docConfig.assessmentTokens || 0)),
              // Judge requests per document while no evaluation metering exists,
              // from the LLM-compared fields of this type's class schema.
              evaluationComparisons: countLlmComparisons(classSchemaFor(docType)),
              docsPerHour,
            };
          } else {
            // Add to existing aggregation
            aggregatedDocConfigs[docType].docsPerHour += docsPerHour;
          }
        });

      // Convert aggregated configs to array format expected by API
      // Filter out any configs without a valid type or avgPages
      const documentConfigsForAPI = Object.values(aggregatedDocConfigs).filter(
        (config) => config.type && config.type.trim() !== '' && config.avgPages > 0,
      );

      // Get dynamic model configuration from deployment settings and configuration
      // Only include OCR model when OCR backend is Bedrock (not Textract)
      const modelConfig = {
        extraction_model: configuration?.extraction?.model,
        classification_model: classificationModelOf(configuration?.classification),
        assessment_model: configuration?.extraction?.confidence?.model ?? configuration?.assessment?.model,
        summarization_model: configuration?.summarization?.model,
        ocr_model: configuration?.ocr?.backend === 'bedrock' ? configuration?.ocr?.model_id : null,
        // Separate demand lines, each on the model that serves it; absent while the
        // feature is off (evaluation disabled, or validation not escalating).
        evaluation_model: evaluationModelOf(configuration),
        escalation_model: escalationModelOf(configuration),
      };

      // Add request count data to document configs for API
      const documentConfigsWithRequests = documentConfigsForAPI.map((config) => ({
        ...config,
        // Add request counts if available from metering data
        ocrRequests: config.ocrRequests || 1,
        classificationRequests: config.classificationRequests || 1,
        extractionRequests: config.extractionRequests || 1,
        assessmentRequests: config.assessmentRequests || 1,
        summarizationRequests: config.summarizationRequests || 1,
      }));

      // Convert timeSlots docsPerHour values to integers for API
      const timeSlotsForAPI = processingConfig.timeSlots.map((slot) => ({
        ...slot,
        docsPerHour: parseInt(String(slot.docsPerHour || 0), 10),
      }));

      const input = {
        documentConfigs: documentConfigsWithRequests,
        maxAllowedLatency: parseFloat(processingConfig.maxLatency),
        totalDocsPerHour,
        userConfig: JSON.stringify(modelConfig),
        pattern: getDeployedPattern().toLowerCase(), // API expects lowercase pattern name
        timeSlots: JSON.stringify(timeSlotsForAPI),
        granularAssessmentEnabled: isGranularAssessmentEnabled(),
        latencyMetricsHours: parseInt(latencyTimeRangeValue, 10),
        ...(processingConfig.escalationRate ? { escalationRate: parseFloat(processingConfig.escalationRate) / 100 } : {}),
      };

      // Validate input before sending
      if (!input.documentConfigs || input.documentConfigs.length === 0) {
        setResults({
          success: false,
          clientError: 'missingConfiguration',
          quotaRequirements: [],
        });
        setHasCalculated(true);
        setLoading(false);
        return;
      }

      if (!input.pattern || input.pattern === 'loading...' || input.pattern === 'configuration_required') {
        throw new Error('Deployment settings not loaded yet, please wait and try again');
      }

      if (!input.timeSlots || input.timeSlots === '[]') {
        throw new Error('No processing schedule configured');
      }

      // Always ensure we show the UI components - remove validation blocks that prevent rendering
      // Set hasCalculated to true FIRST so UI shows regardless of validation
      setHasCalculated(true);

      // Validate input but continue processing even with warnings
      if (!input.pattern || input.pattern === 'loading...' || input.pattern === 'configuration_required') {
        setResults({
          success: false,
          clientError: 'deploymentNotDetected',
          quotaRequirements: [],
        });
        setLoading(false);
        return;
      }

      if (!input.documentConfigs || input.documentConfigs.length === 0) {
        setResults({
          success: false,
          clientError: 'noDocumentConfigurations',
          quotaRequirements: [],
        });
        setLoading(false);
        return;
      }

      if (input.totalDocsPerHour === 0) {
        setResults({
          success: false,
          clientError: 'zeroDocsPerHour',
          quotaRequirements: [],
        });
        setLoading(false);
        return;
      }

      logger.debug('🔍 Sending capacity calculation request:', input);

      // Create client inside the function to ensure Amplify is configured
      const client = generateClient();
      const response = await client.graphql({
        query: calculateCapacityOp,
        variables: { input: JSON.stringify(input) },
      });

      logger.debug('📊 Capacity calculation response:', response);

      const responseData = response.data;
      if (responseData?.calculateCapacity) {
        // The response now has the proper GraphQL structure
        const result = responseData.calculateCapacity;

        logger.debug('✅ API result:', result);

        // Check if API returned success
        if (result.success) {
          setResults(result as unknown as CapacityResult);
          setHasCalculated(true);
          return; // Exit early on success
        }
        // API returned structured error
        logger.warn('⚠️ API returned error:', result.errorMessage);
        setResults({
          success: false,
          clientError: 'calculationFailed',
          errorMessage: result.errorMessage || undefined, // the service's own text, shown as it came
          quotaRequirements: [],
        });
      } else {
        // API returned null - Lambda function failed
        logger.warn('⚠️ API returned null - Lambda function may have failed');
        setResults({
          success: false,
          clientError: 'serviceUnavailable',
          quotaRequirements: [],
        });
      }
    } catch (error) {
      logger.error('❌ Capacity calculation error:', error);

      // Log GraphQL errors specifically
      const gqlErr = error as { errors?: unknown[] };
      if (gqlErr.errors) {
        gqlErr.errors.forEach((gqlError: unknown, index: number) => {
          logger.error(`GraphQL Error ${index + 1}:`, gqlError);
        });
      }

      // Show user-friendly error message without throwing
      setResults({
        success: false,
        clientError: 'serviceError',
        quotaRequirements: [],
      });
      setHasCalculated(true);
    } finally {
      setLoading(false);
      // Ensure hasCalculated is ALWAYS set to true when calculation completes
      setHasCalculated(true);
    }
  };

  // Memoized capacity calculations that update when config changes
  const capacityMetrics = useMemo((): CapacityMetric[] => {
    // Helper function to safely parse numbers
    const safeParseInt = (value: string | number, defaultValue = 0) => {
      const parsed = parseInt(String(value), 10);
      return Number.isNaN(parsed) ? defaultValue : parsed;
    };

    const safeParseFloat = (value: string | number, defaultValue = 0): number => {
      const parsed = parseFloat(String(value));
      return Number.isNaN(parsed) ? defaultValue : parsed;
    };

    // Calculate totals from processing schedule
    const totalDocsPerHour = processingConfig.timeSlots.reduce((sum, slot) => {
      return sum + safeParseInt(slot.docsPerHour, 0);
    }, 0);

    // Calculate aggregated values from processing schedule
    let totalPagesPerHour = 0;
    let totalTokensPerHour = 0;

    processingConfig.timeSlots
      .filter((slot) => slot)
      .forEach((slot) => {
        const docType = slot.documentType || NO_DOCUMENT_TYPE;
        const docsPerHour = safeParseInt(slot.docsPerHour, 0);

        const docConfig = documentConfigs.find((config) => config.type === docType) || {
          avgPages: '', // No default - must be calculated from actual documents
          ocrTokens: 0,
          classificationTokens: 0,
          extractionTokens: 0,
          summarizationTokens: 0,
          assessmentTokens: 0,
        };

        const pages = safeParseFloat(docConfig.avgPages, 0); // Use actual pages, 0 if not available
        const ocrTokens = safeParseFloat(docConfig.ocrTokens, 0);
        const classificationTokens = safeParseFloat(docConfig.classificationTokens, 0);
        const extractionTokens = safeParseFloat(docConfig.extractionTokens, 0);
        const summarizationTokens = safeParseFloat(docConfig.summarizationTokens, 0);
        const assessmentTokens = safeParseFloat(docConfig.assessmentTokens, 0);
        const totalDocTokens = ocrTokens + classificationTokens + extractionTokens + summarizationTokens + assessmentTokens;

        totalPagesPerHour += docsPerHour * pages;
        totalTokensPerHour += docsPerHour * totalDocTokens;
      });

    const safeTokensPerHour = Number.isNaN(totalTokensPerHour) ? 0 : totalTokensPerHour;

    // Use API response data if available and calculation has been performed
    if (results?.success && results?.metrics && hasCalculated) {
      return results.metrics.map((metric) => ({
        ...metric,
        // Ensure values are properly formatted
        value: metric.value || '0',
      }));
    }

    // Show calculated values or placeholders
    if (hasCalculated && results?.success === false) {
      // No cost calculation
    } else if (hasCalculated) {
      // No cost calculation
    }

    return [
      {
        label: METRIC_LABELS.totalDocs,
        value: totalDocsPerHour > 0 ? totalDocsPerHour.toString() : '0',
      },
      {
        label: METRIC_LABELS.totalPages,
        value: totalPagesPerHour > 0 ? Math.round(totalPagesPerHour).toString() : '0',
      },
      {
        // The "M" unit is added where it is shown (and in the file), from the number of millions.
        label: METRIC_LABELS.totalTokens,
        value: '',
        millions: safeTokensPerHour > 0 ? safeTokensPerHour / 1000000 : 0,
      },
    ];
  }, [documentConfigs, processingConfig, results, hasCalculated]);

  // Memoized quota data that updates when config changes
  // Recommendations reporting a quota the calculator could not read, shown in a
  // warning banner above the results.
  const quotaWarnings = useMemo(() => (results?.success ? quotaNotReadWarnings(results.recommendations) : []), [results]);

  const quotaData = useMemo(() => {
    // Use API response data if available - check for successful calculation
    if (results?.success && hasCalculated) {
      // Check for quotaRequirements array in the GraphQL response
      if (results.quotaRequirements && Array.isArray(results.quotaRequirements) && results.quotaRequirements.length > 0) {
        // Process the quota requirements to ensure proper display
        return results.quotaRequirements.map((quota) => {
          // Extract inference type from service name (e.g., "Classification (claude-3-haiku) - Tokens per Minute")
          const stepMatch = quota.service.match(/^(\w+)\s*\(/);
          const inferenceType = stepMatch ? stepMatch[1] : quota.usedFor || '';

          // Clean up model display name
          const modelDisplayName = quota.modelId ? (quota.modelId.split('.').pop() ?? '').split(':')[0] : '';

          // Transform category names to spell out abbreviations
          let category = quota.category || QUOTA_TEXT.bedrockModels;
          category = category.replace(/\bTPM\b/g, QUOTA_TEXT.tokensPerMinute);
          category = category.replace(/\bRPM\b/g, QUOTA_TEXT.requestsPerMinute);

          return {
            ...quota,
            inferenceType,
            modelDisplayName,
            service: quota.service,
            category,
          };
        });
      }

      // Enhanced debugging for empty quota requirements
      if (results.quotaRequirements && Array.isArray(results.quotaRequirements) && results.quotaRequirements.length === 0) {
        // Intentionally empty: quota requirements may be empty when the backend has no quota data
      }

      // Fallback: build quota data from configuration if no quotaRequirements
      const quotaList: QuotaRequirement[] = [];

      // Get the models from configuration including OCR
      const models: Array<{ id: string | undefined; step: string }> = [];

      // Add OCR model first if configured for document processing
      const hasOcrTokens = documentConfigs.some((config) => config.ocrTokens && parseFloat(String(config.ocrTokens)) > 0);
      if (hasOcrTokens && configuration?.ocr?.backend === 'bedrock') {
        const ocrModelId = configuration?.ocr?.model_id || configuration?.ocr?.model || 'us.amazon.nova-lite-v1:0';
        models.push({ id: ocrModelId, step: STEP_NAMES.ocr });
      }

      // Add other models
      [
        { id: classificationModelOf(configuration?.classification), step: STEP_NAMES.classification },
        { id: configuration?.extraction?.model, step: STEP_NAMES.extraction },
        { id: configuration?.extraction?.confidence?.model ?? configuration?.assessment?.model, step: STEP_NAMES.assessment },
        { id: configuration?.summarization?.model, step: STEP_NAMES.summarization },
      ].forEach((model) => {
        if (model.id) models.push(model);
      });

      // Add quota values for each configured model - use only API data
      models.forEach(({ id: modelId, step }) => {
        const _displayName = getModelDisplayName(modelId);

        // Calculate required quota for this specific inference step
        let peakTokensPerMinute = 0;
        processingConfig.timeSlots.forEach((slot) => {
          const docsPerHour = parseInt(String(slot.docsPerHour || 0), 10);
          const docType = slot.documentType || '';

          if (docsPerHour > 0 && docType) {
            const docConfig = documentConfigs.find((config) => config.type === docType);
            if (docConfig) {
              let tokensPerDoc = 0;

              if (step === STEP_NAMES.classification) tokensPerDoc = parseFloat(String(docConfig.classificationTokens || 0));
              else if (step === STEP_NAMES.extraction) tokensPerDoc = parseFloat(String(docConfig.extractionTokens || 0));
              else if (step === STEP_NAMES.assessment) tokensPerDoc = parseFloat(String(docConfig.assessmentTokens || 0));
              else if (step === STEP_NAMES.summarization) tokensPerDoc = parseFloat(String(docConfig.summarizationTokens || 0));
              else if (step === STEP_NAMES.ocr) tokensPerDoc = parseFloat(String(docConfig.ocrTokens || 0));

              const slotTokensPerMinute = (docsPerHour / 60) * tokensPerDoc;
              peakTokensPerMinute = Math.max(peakTokensPerMinute, slotTokensPerMinute);
            }
          }
        });

        // Written as the calculator writes its own figures ("1,234"): the quota tables show it in the
        // language chosen (shownFigure), and the exported file keeps it as it always read.
        const requiredQuota = fileNumber(Math.ceil(peakTokensPerMinute));

        quotaList.push({
          service: `${modelId} (${step}) - ${QUOTA_TEXT.tokensPerMinute}`,
          category: QUOTA_TEXT.bedrockModels,
          currentQuota: QUOTA_TEXT.apiRequired,
          requiredQuota,
          statusText: QUOTA_TEXT.checkConsole,
          modelId,
        });
      });

      return quotaList;
    }
    return [];
  }, [documentConfigs, processingConfig, configuration, results, deploymentSettings]);

  const groupQuotasByCategory = (quotas: QuotaRequirement[]) => {
    const grouped: Record<string, QuotaRequirement[]> = {};
    quotas.forEach((quota) => {
      const category = quota.category || QUOTA_TEXT.otherServices;

      // Show ALL Bedrock models, not just classification
      if (!grouped[category]) {
        grouped[category] = [];
      }
      grouped[category].push(quota);
    });
    return grouped;
  };

  const aggregateQuotasByModel = (quotas: QuotaRequirement[]): AggregatedModelQuota[] => {
    const aggregated: Record<
      string,
      {
        modelId: string;
        totalRequiredTPM: number;
        totalRequiredRPM: number;
        currentQuotaTPM: string;
        currentQuotaRPM: string;
        needsIncreaseTPM: boolean;
        needsIncreaseRPM: boolean;
        steps: string[];
      }
    > = {};

    quotas.forEach((quota) => {
      const modelId = quota.modelId;
      if (!modelId) return;

      // Determine if this is TPM or RPM based on category
      const isTPM = quota.category && quota.category.includes(QUOTA_TEXT.tokensPerMinute);
      const isRPM = quota.category && quota.category.includes(QUOTA_TEXT.requestsPerMinute);

      // Parse required quota (remove commas and convert to number)
      const requiredNum = parseInt((quota.requiredQuota || '0').replace(/,/g, ''), 10);

      if (!aggregated[modelId]) {
        aggregated[modelId] = {
          modelId,
          totalRequiredTPM: 0,
          totalRequiredRPM: 0,
          currentQuotaTPM: QUOTA_TEXT.apiRequired,
          currentQuotaRPM: QUOTA_TEXT.apiRequired,
          needsIncreaseTPM: false,
          needsIncreaseRPM: false,
          steps: [],
        };
      }

      // Check if this quota needs increase
      const needsIncrease = quotaNeedsIncrease(quota.statusText);

      // Aggregate TPM or RPM separately
      if (isTPM) {
        aggregated[modelId].totalRequiredTPM += requiredNum;
        aggregated[modelId].currentQuotaTPM = quota.currentQuota;
        if (needsIncrease) {
          aggregated[modelId].needsIncreaseTPM = true;
        }
      } else if (isRPM) {
        aggregated[modelId].totalRequiredRPM += requiredNum;
        aggregated[modelId].currentQuotaRPM = quota.currentQuota;
        if (needsIncrease) {
          aggregated[modelId].needsIncreaseRPM = true;
        }
      }

      aggregated[modelId].steps.push(quota.inferenceType || quota.service);
    });

    // Convert to array and format
    return Object.values(aggregated).map((item) => {
      // Calculate utilization percentages
      let utilizationTPM = 0;
      let utilizationRPM = 0;

      if (item.totalRequiredTPM > 0 && item.currentQuotaTPM !== QUOTA_TEXT.apiRequired) {
        const currentTPM = parseInt(item.currentQuotaTPM.replace(/,/g, ''), 10);
        if (currentTPM > 0) {
          utilizationTPM = Math.round((item.totalRequiredTPM / currentTPM) * 100);
        }
      }

      if (item.totalRequiredRPM > 0 && item.currentQuotaRPM !== QUOTA_TEXT.apiRequired) {
        const currentRPM = parseInt(item.currentQuotaRPM.replace(/,/g, ''), 10);
        if (currentRPM > 0) {
          utilizationRPM = Math.round((item.totalRequiredRPM / currentRPM) * 100);
        }
      }

      return {
        modelId: item.modelId,
        currentQuotaTPM: item.currentQuotaTPM,
        currentQuotaRPM: item.currentQuotaRPM,
        needsIncreaseTPM: item.needsIncreaseTPM,
        needsIncreaseRPM: item.needsIncreaseRPM,
        // The totals are numbers; 0 means the model has no demand for that quota.
        totalRequiredTPM: item.totalRequiredTPM,
        totalRequiredRPM: item.totalRequiredRPM,
        stepsUsed: [...new Set(item.steps)].join(', '), // Remove duplicates
        steps: [...new Set(item.steps)],
        utilizationTPM,
        utilizationRPM,
      };
    });
  };

  const getDetailedRequirementsByModel = (quotas: QuotaRequirement[]) => {
    const byModel: Record<
      string,
      Array<{
        modelId: string;
        inferenceType: string;
        requiredTPM: string;
        currentTPM: string;
        statusTPM: string;
        requiredRPM: string;
        currentRPM: string;
        statusRPM: string;
      }>
    > = {};

    quotas.forEach((quota) => {
      const modelId = quota.modelId;
      if (!modelId) return;

      const isTPM = quota.category && quota.category.includes(QUOTA_TEXT.tokensPerMinute);
      const isRPM = quota.category && quota.category.includes(QUOTA_TEXT.requestsPerMinute);
      const inferenceType = quota.inferenceType || quota.service.split('(')[0].trim();

      if (!byModel[modelId]) {
        byModel[modelId] = [];
      }

      // Find or create entry for this inference type
      let entry = byModel[modelId].find((e) => e.inferenceType === inferenceType);
      if (!entry) {
        entry = {
          modelId,
          inferenceType,
          requiredTPM: '-',
          currentTPM: QUOTA_TEXT.apiRequired,
          statusTPM: '',
          requiredRPM: '-',
          currentRPM: QUOTA_TEXT.apiRequired,
          statusRPM: '',
        };
        byModel[modelId].push(entry);
      }

      // Populate TPM or RPM data
      if (isTPM) {
        entry.requiredTPM = quota.requiredQuota;
        entry.currentTPM = quota.currentQuota;
        entry.statusTPM = quota.statusText;
      } else if (isRPM) {
        entry.requiredRPM = quota.requiredQuota;
        entry.currentRPM = quota.currentQuota;
        entry.statusRPM = quota.statusText;
      }
    });

    return byModel;
  };

  // A figure the capacity calculator writes as English text ("1,234", "0.01M", "10.0s"), shown in the
  // language chosen with the decimals it was written with; any other text is shown as it came.
  const shownFigure = (text: string): string => {
    if (/^\d+$|^\d{1,3}(?:,\d{3})+$/.test(text)) return formatNumber(Number(text.replace(/,/g, '')));
    const withUnit = /^(\d+)(?:\.(\d+))?([Ms])$/.exec(text);
    if (!withUnit) return text;
    const [, whole, fraction = '', unit] = withUnit;
    const value = formatFixed(Number(`${whole}.${fraction || '0'}`), fraction.length, { useGrouping: false });
    return unit === 'M'
      ? intl.formatMessage(resultMessages.tokensMillions, { value })
      : intl.formatMessage(latencyMessages.seconds, { seconds: value });
  };
  const shownQuota = (text: string): string =>
    text === QUOTA_TEXT.apiRequired ? intl.formatMessage(quotaMessages.apiRequired) : shownFigure(text);
  const shownRequired = (total: number): string => (total > 0 ? formatNumber(total) : '-');
  const quotaStatusCell = (needsIncrease: boolean, required: number, utilization: number) => {
    // Only show status if the quota is used (not "-")
    if (required === 0) {
      return <span style={{ color: colorTextStatusInactive }}>{intl.formatMessage(quotaMessages.notApplicable)}</span>;
    }
    const badge = needsIncrease ? (
      <Badge color="red">{intl.formatMessage(quotaMessages.insufficient)}</Badge>
    ) : (
      <Badge color="green">{intl.formatMessage(quotaMessages.sufficient)}</Badge>
    );
    const utilizationText = utilization > 0 ? formatPercent(utilization / 100, { fractionDigits: 0 }) : '';
    return (
      <div>
        <div style={{ fontWeight: 'bold', marginBottom: '4px' }}>{badge}</div>
        {utilizationText && (
          <div style={{ fontSize: '12px', color: colorTextBodySecondary }}>
            {needsIncrease
              ? intl.formatMessage(quotaMessages.ofCurrent, { percent: utilizationText })
              : intl.formatMessage(quotaMessages.utilization, { percent: utilizationText })}
          </div>
        )}
      </div>
    );
  };

  const exportCapacityPlan = () => {
    const timestamp = new Date().toISOString().replace(/[:.]/g, '-');
    const filename = prompt(intl.formatMessage(importMessages.filenamePrompt), `capacity-plan-${timestamp}`);
    if (!filename) return;

    const currentVersion = versions.find((v) => v.versionName === selectedConfigVersion?.value);
    const bedrockQuotas = quotaData.filter((q) => q.category && q.category.includes(QUOTA_TEXT.bedrock));
    downloadCsv(
      buildCapacityPlanCsv({
        profile: selectedConfigVersion?.value,
        versionDescription: currentVersion?.description,
        versionActive: Boolean(currentVersion?.isActive),
        bedrockOcr: configuration?.ocr?.backend === 'bedrock',
        models: {
          ocr: configuration?.ocr?.model_id,
          classification: classificationModelOf(configuration?.classification),
          extraction: configuration?.extraction?.model,
          assessment: configuration?.extraction?.confidence?.model ?? configuration?.assessment?.model,
          summarization: configuration?.summarization?.model,
        },
        documentConfigs,
        timeSlots: processingConfig.timeSlots,
        summary: hasCalculated ? { maxLatency: processingConfig.maxLatency, metrics: capacityMetrics } : null,
        quotas: quotaData,
        aggregatedModels: bedrockQuotas.length > 0 ? aggregateQuotasByModel(bedrockQuotas) : [],
      }),
      `${filename}.csv`,
    );
  };

  const profileOptions = getVersionOptions();
  // From the profile itself: the option's label is translated, so it cannot say whether it is active.
  const selectedVersionIsActive = Boolean(versions.find((v) => v.versionName === selectedConfigVersion?.value)?.isActive);

  return (
    <Container>
      <SpaceBetween size="l">
        {/* Notifications */}
        {notifications.length > 0 && (
          <Flashbar items={notifications as unknown as React.ComponentProps<typeof Flashbar>['items']} stackItems />
        )}

        {/* Header */}
        <Header
          variant="h1"
          actions={
            <SpaceBetween direction="horizontal" size="s">
              <FormField label={intl.formatMessage(layoutMessages.profileLabel)}>
                <Select
                  // The option as the list shows it now, so its label follows a language switch and the
                  // catalog that arrives after the first render; the state keeps the choice.
                  selectedOption={profileOptions.find((option) => option.value === selectedConfigVersion?.value) ?? selectedConfigVersion}
                  onChange={({ detail }) => setSelectedConfigVersion(detail.selectedOption as SelectOption)}
                  options={profileOptions}
                  placeholder={
                    versions.length === 0
                      ? intl.formatMessage(layoutMessages.profilesLoading)
                      : intl.formatMessage(layoutMessages.selectProfile)
                  }
                  disabled={versions.length === 0}
                  loadingText={intl.formatMessage(layoutMessages.profilesLoading)}
                />
              </FormField>
              <Button variant="primary" iconName="download" onClick={exportCapacityPlan}>
                {intl.formatMessage(layoutMessages.exportPlan)}
              </Button>
            </SpaceBetween>
          }
        >
          {intl.formatMessage(layoutMessages.title)} <Badge color="grey">{intl.formatMessage(layoutMessages.beta)}</Badge>
        </Header>

        {/* Configuration Status Alert */}
        {configuration && (
          <Alert type="success">
            {intl.formatMessage(layoutMessages.usingProfile, {
              profile: selectedConfigVersion?.value || 'default',
              strong: strongChunks,
              badge: (chunks) => <Badge color="green">{chunks}</Badge>,
            })}
            {selectedVersionIsActive && <Badge color="blue">{intl.formatMessage(layoutMessages.active)}</Badge>}
            <Box margin={{ top: 'xs' }}>
              <FormattedMessage {...layoutMessages.profileNote} values={{ strong: strongChunks }} />
            </Box>
          </Alert>
        )}

        {!configuration && openingProfile.status === 'none' && <NoConfigProfilesInScopeAlert />}

        {!configuration && openingProfile.status !== 'none' && (
          <Alert type="warning">
            <FormattedMessage {...layoutMessages.notLoaded} values={{ strong: strongChunks }} />
          </Alert>
        )}

        {usesAwsBlueprints(configuration as Record<string, unknown> | null) && (
          <Alert type="warning">
            <BlueprintModeNotSupported configuration={configuration as Record<string, unknown> | null} />
          </Alert>
        )}

        {configuration &&
          !usesAwsBlueprints(configuration as Record<string, unknown>) &&
          !classificationModelOf(configuration?.classification) && (
            <Alert type="warning">
              <FormattedMessage {...layoutMessages.noClassificationModel} values={{ strong: strongChunks }} />
            </Alert>
          )}

        {/* Beta Feedback Alert */}
        <Alert type="info">
          <FormattedMessage {...layoutMessages.betaFeature} values={{ strong: strongChunks }} />
          <Box margin={{ top: 'xs' }}>
            <FormattedMessage
              {...layoutMessages.betaHelp}
              values={{
                strong: strongChunks,
                link: (chunks) => (
                  <a href={ISSUES_URL} target="_blank" rel="noopener noreferrer">
                    {chunks}
                  </a>
                ),
              }}
            />
          </Box>
        </Alert>

        {/* Expected Token Usage by Document Type */}
        <Container header={<Header variant="h2">{intl.formatMessage(documentTypesMessages.heading)}</Header>}>
          <SpaceBetween size="m">
            <Alert type="info">
              <FormattedMessage {...documentTypesMessages.info} values={{ strong: strongChunks }} />
            </Alert>

            <Table
              columnDefinitions={[
                {
                  id: 'type',
                  header: (
                    <div style={{ fontSize: '0.85em', lineHeight: '1.2' }}>
                      <FormattedMessage {...documentTypesMessages.colDocumentType} values={{ line: lineChunks }} />
                    </div>
                  ),
                  // 286 rather than 220: the Select's French placeholder, « Sélectionnez un type de
                  // document », is 210 px wide at the default font and the Select takes 72 px of the
                  // column for the cell's padding and its own, with the caret, so 220 cut it at
                  // « Sélectionnez un type ... ». 210 + 72 = 282, plus 4 px to spare. The English
                  // placeholder fitted in 220.
                  width: 286,
                  cell: (item) => (
                    <Select
                      selectedOption={documentTypeOptions.find((opt) => opt.value === item.type && !opt.disabled) ?? null}
                      onChange={({ detail }) => updateDocumentConfig(item.index ?? 0, 'type', detail.selectedOption.value ?? '')}
                      options={documentTypeOptions}
                      placeholder={intl.formatMessage(documentTypesMessages.selectType)}
                      expandToViewport
                    />
                  ),
                },
                {
                  id: 'avgPages',
                  header: (
                    <div style={{ fontSize: '0.85em', lineHeight: '1.2' }}>
                      <FormattedMessage {...documentTypesMessages.colAvgPages} values={{ line: lineChunks }} />
                    </div>
                  ),
                  // 123 rather than 110: the number field's placeholder, « Pages » as in English, is
                  // 38 px wide and the field leaves 29 of the 110 for it (the cell's padding, its own,
                  // and the 15 px Chrome keeps for its spin buttons), so both languages read « Page ».
                  // 38 + 81 = 119, plus 4 px to spare; the French header's line « Pages moy./ » (72 px,
                  // which 110 cut by 2) fits in it too.
                  width: 123,
                  cell: (item) => (
                    <Input
                      type="number"
                      value={String(item.avgPages)}
                      onChange={({ detail }) => updateDocumentConfig(item.index ?? 0, 'avgPages', detail.value)}
                      step={0.1}
                      placeholder={intl.formatMessage(documentTypesMessages.pagesPlaceholder)}
                    />
                  ),
                },
                ...(configuration?.ocr?.backend === 'bedrock'
                  ? [
                      {
                        id: 'ocrTokens',
                        minWidth: TOKEN_COLUMN_MIN_WIDTH.ocrTokens,
                        header: (
                          <div>
                            <div style={WRAPPING_HEADER}>{intl.formatMessage(stepMessages.ocr)}</div>
                            <div style={MODEL_LINE}>
                              {intl.formatMessage(documentTypesMessages.modelLine, {
                                model: configuration?.ocr?.model_id || intl.formatMessage(populateMessages.notConfigured),
                              })}
                            </div>
                          </div>
                        ),
                        cell: (item: DocumentConfig) => (
                          <Input
                            type="number"
                            value={item.ocrTokens !== undefined && item.ocrTokens !== '' ? String(item.ocrTokens) : ''}
                            placeholder={intl.formatMessage(documentTypesMessages.ocrPlaceholder)}
                            onChange={({ detail }) =>
                              updateDocumentConfig(item.index ?? 0, 'ocrTokens', detail.value === '' ? '' : parseFloat(detail.value))
                            }
                          />
                        ),
                      },
                    ]
                  : []),
                {
                  id: 'classificationTokens',
                  minWidth: TOKEN_COLUMN_MIN_WIDTH.classificationTokens,
                  header: (
                    <div>
                      <div style={WRAPPING_HEADER}>{intl.formatMessage(stepMessages.classification)}</div>
                      <div style={MODEL_LINE}>
                        {intl.formatMessage(documentTypesMessages.modelLine, {
                          model: classificationModelOf(configuration?.classification) || intl.formatMessage(populateMessages.notConfigured),
                        })}
                      </div>
                    </div>
                  ),
                  cell: (item) => (
                    <Input
                      type="number"
                      value={
                        item.classificationTokens !== undefined && item.classificationTokens !== '' ? String(item.classificationTokens) : ''
                      }
                      placeholder={intl.formatMessage(documentTypesMessages.classificationPlaceholder)}
                      onChange={({ detail }) =>
                        updateDocumentConfig(item.index ?? 0, 'classificationTokens', detail.value === '' ? '' : parseFloat(detail.value))
                      }
                    />
                  ),
                },
                {
                  id: 'extractionTokens',
                  minWidth: TOKEN_COLUMN_MIN_WIDTH.extractionTokens,
                  header: (
                    <div>
                      <div style={WRAPPING_HEADER}>{intl.formatMessage(stepMessages.extraction)}</div>
                      <div style={MODEL_LINE}>
                        {intl.formatMessage(documentTypesMessages.modelLine, {
                          model: configuration?.extraction?.model || intl.formatMessage(populateMessages.notConfigured),
                        })}
                      </div>
                    </div>
                  ),
                  cell: (item) => (
                    <Input
                      type="number"
                      value={item.extractionTokens !== undefined && item.extractionTokens !== '' ? String(item.extractionTokens) : ''}
                      placeholder={intl.formatMessage(documentTypesMessages.extractionPlaceholder)}
                      onChange={({ detail }) =>
                        updateDocumentConfig(item.index ?? 0, 'extractionTokens', detail.value === '' ? '' : parseFloat(detail.value))
                      }
                    />
                  ),
                },
                {
                  id: 'assessmentTokens',
                  minWidth: TOKEN_COLUMN_MIN_WIDTH.assessmentTokens,
                  header: (
                    <div>
                      <div style={WRAPPING_HEADER}>{intl.formatMessage(stepMessages.assessment)}</div>
                      <div style={MODEL_LINE}>
                        {intl.formatMessage(documentTypesMessages.modelLine, {
                          model:
                            (configuration?.extraction?.confidence?.model ?? configuration?.assessment?.model) ||
                            intl.formatMessage(populateMessages.notConfigured),
                        })}
                      </div>
                    </div>
                  ),
                  cell: (item) => (
                    <Input
                      type="number"
                      value={item.assessmentTokens !== undefined && item.assessmentTokens !== '' ? String(item.assessmentTokens) : ''}
                      placeholder={intl.formatMessage(documentTypesMessages.assessmentPlaceholder)}
                      onChange={({ detail }) =>
                        updateDocumentConfig(item.index ?? 0, 'assessmentTokens', detail.value === '' ? '' : parseFloat(detail.value))
                      }
                    />
                  ),
                },
                {
                  id: 'summarizationTokens',
                  minWidth: TOKEN_COLUMN_MIN_WIDTH.summarizationTokens,
                  header: (
                    <div>
                      <div style={WRAPPING_HEADER}>{intl.formatMessage(stepMessages.summarization)}</div>
                      <div style={MODEL_LINE}>
                        {intl.formatMessage(documentTypesMessages.modelLine, {
                          model: configuration?.summarization?.model || intl.formatMessage(populateMessages.notConfigured),
                        })}
                      </div>
                    </div>
                  ),
                  cell: (item) => (
                    <Input
                      type="number"
                      value={
                        item.summarizationTokens !== undefined && item.summarizationTokens !== '' ? String(item.summarizationTokens) : ''
                      }
                      placeholder={intl.formatMessage(documentTypesMessages.summarizationPlaceholder)}
                      onChange={({ detail }) =>
                        updateDocumentConfig(item.index ?? 0, 'summarizationTokens', detail.value === '' ? '' : parseFloat(detail.value))
                      }
                    />
                  ),
                },
                {
                  id: 'actions',
                  header: '',
                  cell: (item) => (
                    <Button
                      variant="icon"
                      iconName="close"
                      onClick={() => removeDocumentConfig(item.index ?? 0)}
                      ariaLabel={intl.formatMessage(documentTypesMessages.removeRow)}
                    />
                  ),
                },
              ]}
              items={documentConfigs.map((config, index) => ({ ...config, index }))}
              empty={<Box textAlign="center">{intl.formatMessage(documentTypesMessages.empty)}</Box>}
              variant="embedded"
              resizableColumns
            />

            <SpaceBetween direction="horizontal" size="s">
              <Button
                variant="link"
                onClick={() => {
                  const newConfig = {
                    type: '',
                    avgPages: '', // No default - must be calculated from actual documents
                    ocrTokens: '',
                    classificationTokens: '',
                    extractionTokens: '',
                    summarizationTokens: '',
                    assessmentTokens: '',
                  };
                  setDocumentConfigs([...documentConfigs, newConfig]);
                }}
              >
                {intl.formatMessage(documentTypesMessages.addType)}
              </Button>

              <Button variant="normal" iconName="refresh" onClick={fetchRecentDocuments} loading={isPopulating} disabled={isPopulating}>
                {intl.formatMessage(documentTypesMessages.populate)}
              </Button>
            </SpaceBetween>

            <Button
              variant="normal"
              iconName="upload"
              onClick={() => {
                const input = document.createElement('input');
                input.type = 'file';
                input.accept = '.csv';
                input.onchange = (e) => {
                  const file = (e.target as HTMLInputElement).files?.[0];
                  if (!file) return;

                  const reader = new FileReader();
                  reader.onload = (event) => {
                    try {
                      const csv = event.target?.result as string;
                      const lines = csv.split('\n').filter((line) => line.trim());

                      if (lines.length < 2) {
                        alert(intl.formatMessage(importMessages.tooFewRows));
                        return;
                      }

                      // Check CSV structure
                      const headerLine = lines[0];
                      const headers = headerLine.split(',').map((h) => h.trim().toLowerCase());
                      const sampleDataLine = lines[1];
                      const _sampleValues = sampleDataLine.split(',').map((v: string) => v.trim());

                      // Check if OCR column exists by looking for 'ocr' in headers
                      const ocrColumnIndex = headers.findIndex((header) => header.includes('ocr'));
                      const hasValidOcrColumn = ocrColumnIndex !== -1;

                      // Check if OCR column is missing when Bedrock OCR is configured
                      const isBedrockOcrConfigured = configuration?.ocr?.backend === 'bedrock';

                      if (isBedrockOcrConfigured && !hasValidOcrColumn) {
                        alert(intl.formatMessage(importMessages.ocrColumnMissing, { br: LINE_BREAK }));
                        return;
                      }

                      const importedConfigs = [];

                      for (let i = 1; i < lines.length; i += 1) {
                        const values = lines[i].split(',').map((v) => v.trim());
                        if (values.length >= 2) {
                          // At least type and avgPages required
                          const config = {
                            type: values[0] || '',
                            avgPages: parseFloat(values[1]) || 0, // Use actual pages from CSV, 0 if not provided
                            ocrTokens: hasValidOcrColumn && values[ocrColumnIndex] ? values[ocrColumnIndex] : '',
                            classificationTokens: values[hasValidOcrColumn ? ocrColumnIndex + 1 : 2] || '',
                            extractionTokens: values[hasValidOcrColumn ? ocrColumnIndex + 2 : 3] || '',
                            assessmentTokens: values[hasValidOcrColumn ? ocrColumnIndex + 3 : 4] || '',
                            summarizationTokens: values[hasValidOcrColumn ? ocrColumnIndex + 4 : 5] || '',
                          };
                          importedConfigs.push(config);
                        }
                      }

                      // Additional validation for OCR tokens if Bedrock OCR is configured
                      if (isBedrockOcrConfigured && importedConfigs.length > 0) {
                        const missingOcrTokens = importedConfigs.some(
                          (config) => !config.ocrTokens || config.ocrTokens === '' || Number.isNaN(parseFloat(String(config.ocrTokens))),
                        );
                        if (missingOcrTokens) {
                          alert(intl.formatMessage(importMessages.ocrTokensRequired, { br: LINE_BREAK }));
                          return;
                        }
                      }

                      if (importedConfigs.length > 0) {
                        setDocumentConfigs(importedConfigs);
                        alert(intl.formatMessage(importMessages.importedConfigs, { count: importedConfigs.length }));
                      }
                    } catch (error) {
                      alert(intl.formatMessage(importMessages.parseError));
                    }
                  };
                  reader.readAsText(file);
                };
                input.click();
              }}
            >
              {intl.formatMessage(documentTypesMessages.importCsv)}
            </Button>

            <Button
              variant="normal"
              iconName="download"
              onClick={() => {
                downloadCsv(buildDocumentConfigsCsv(documentConfigs), 'document-configurations.csv');
              }}
            >
              {intl.formatMessage(documentTypesMessages.exportCsv)}
            </Button>
          </SpaceBetween>
        </Container>

        {/* Processing Schedule */}
        <Container header={<Header variant="h2">{intl.formatMessage(scheduleMessages.heading)}</Header>}>
          <SpaceBetween size="m">
            <Alert type="info">
              <FormattedMessage {...scheduleMessages.info} values={{ strong: strongChunks }} />
            </Alert>
            <Table
              columnDefinitions={[
                {
                  id: 'hour',
                  // At least 288: a row whose hour has no option (Import Schedule CSV makes one from a
                  // bad hour) shows the French placeholder « Sélectionnez l’heure de traitement », 209 px
                  // wide, and the Select takes 75 px of this first column for the cell's padding and its
                  // own, with the caret, so the 280 px the even share gave it on the stack cut it.
                  // 209 + 75 = 284, plus 4 px to spare. The English placeholder (138 px) fitted.
                  minWidth: 288,
                  header: intl.formatMessage(scheduleMessages.colHours),
                  cell: (item) => (
                    <Select
                      selectedOption={item.hour ? (timeSlotOptions.find((opt) => opt.value === item.hour) ?? null) : null}
                      onChange={({ detail }) => updateTimeSlot(item.index, 'hour', detail.selectedOption.value ?? '')}
                      options={timeSlotOptions}
                      placeholder={intl.formatMessage(scheduleMessages.selectHour)}
                      expandToViewport
                    />
                  ),
                },
                {
                  id: 'documentType',
                  // At least 304: the Select's French placeholder, « Sélectionnez un type de document »,
                  // is 210 px wide and the Select takes 90 px of this column for the cell's padding and
                  // its own, so the even share of 284 px (the navigation open at 1,600 px) cut it.
                  // 210 + 90 = 300, plus 4 px to spare. The English placeholder fitted.
                  minWidth: 304,
                  header: intl.formatMessage(scheduleMessages.colDocumentType),
                  cell: (item) => (
                    <Select
                      selectedOption={
                        item.documentType && item.documentType !== ''
                          ? (scheduleDocumentTypeOptions.find(
                              (opt) => opt.value === item.documentType && !(opt as { disabled?: boolean }).disabled,
                            ) ?? null)
                          : null
                      }
                      onChange={({ detail }) => updateTimeSlot(item.index, 'documentType', detail.selectedOption.value ?? '')}
                      options={scheduleDocumentTypeOptions}
                      placeholder={intl.formatMessage(documentTypesMessages.selectType)}
                      expandToViewport
                    />
                  ),
                },
                {
                  id: 'docsPerHour',
                  // At least 362: the French placeholder, « Entrez le nombre de documents par heure », is
                  // 277 px wide and the number field leaves 81 px of the column out (the cell's padding,
                  // its own, and the 15 px Chrome keeps for its spin buttons), so the even share of 284
                  // cut it. 277 + 81 = 358, plus 4 px to spare. The English placeholder fitted.
                  minWidth: 362,
                  header: intl.formatMessage(scheduleMessages.colDocsPerHour),
                  cell: (item) => (
                    <Input
                      type="number"
                      value={item.docsPerHour || ''}
                      onChange={({ detail }) => updateTimeSlot(item.index, 'docsPerHour', detail.value)}
                      placeholder={intl.formatMessage(scheduleMessages.docsPlaceholder)}
                    />
                  ),
                },
                {
                  id: 'actions',
                  header: intl.formatMessage(scheduleMessages.colActions),
                  cell: (item) => (
                    <Button
                      variant="icon"
                      iconName="close"
                      onClick={() => removeTimeSlot(item.index)}
                      disabled={processingConfig.timeSlots.length === 1}
                      ariaLabel={intl.formatMessage(scheduleMessages.removeSlot)}
                    />
                  ),
                },
              ]}
              items={processingConfig.timeSlots.map((slot, index) => ({ ...slot, index }))}
              empty={
                <Box textAlign="center" color="text-status-info">
                  {intl.formatMessage(scheduleMessages.empty)}
                </Box>
              }
              variant="embedded"
              resizableColumns
            />
            <SpaceBetween direction="horizontal" size="s">
              <ButtonDropdown
                variant="normal"
                onItemClick={({ detail }) => {
                  if (detail.id === 'add-single') {
                    addTimeSlot();
                  } else if (detail.id === 'add-all-9am') {
                    addAllDocumentTypesAt9AM();
                  } else if (detail.id === 'auto-business') {
                    autoFillBusinessHours();
                  } else if (detail.id === 'auto-fullday') {
                    autoFillFullDay();
                  }
                }}
                items={[
                  {
                    id: 'add-single',
                    text: intl.formatMessage(scheduleMessages.addSingle),
                    description: intl.formatMessage(scheduleMessages.addSingleHint),
                  },
                  {
                    id: 'add-all-9am',
                    text: intl.formatMessage(scheduleMessages.addAll9),
                    description: intl.formatMessage(scheduleMessages.addAll9Hint),
                  },
                  {
                    id: 'auto-business',
                    text: intl.formatMessage(scheduleMessages.business),
                    description: intl.formatMessage(scheduleMessages.businessHint),
                  },
                  {
                    id: 'auto-fullday',
                    text: intl.formatMessage(scheduleMessages.fullDay),
                    description: intl.formatMessage(scheduleMessages.fullDayHint),
                  },
                ]}
              >
                {intl.formatMessage(scheduleMessages.addSlots)}
              </ButtonDropdown>
              <Button variant="normal" onClick={clearAllTimeSlots}>
                {intl.formatMessage(scheduleMessages.clearAll)}
              </Button>
            </SpaceBetween>

            <SpaceBetween direction="horizontal" size="s">
              <Button
                variant="normal"
                iconName="upload"
                onClick={() => {
                  const input = document.createElement('input');
                  input.type = 'file';
                  input.accept = '.csv';
                  input.onchange = (e) => {
                    const file = (e.target as HTMLInputElement).files?.[0];
                    if (!file) return;

                    const reader = new FileReader();
                    reader.onload = (event) => {
                      try {
                        const csv = event.target?.result as string;
                        const lines = csv.split('\n').filter((line) => line.trim());

                        if (lines.length < 2) {
                          alert(intl.formatMessage(importMessages.tooFewRows));
                          return;
                        }

                        const importedSlots: TimeSlot[] = [];
                        for (let i = 1; i < lines.length; i += 1) {
                          const values = lines[i].split(',').map((v) => v.trim().replace(/"/g, ''));
                          if (values.length >= 3) {
                            // Extract hour from time format (e.g., "09:00" -> "9")
                            const hourStr = values[0].split(':')[0];
                            const hour = parseInt(hourStr, 10).toString();

                            const docsPerHour = values[2] || '';

                            // Skip rows with empty docs per hour
                            if (!docsPerHour || docsPerHour.trim() === '') {
                              continue;
                            }

                            const slot = {
                              hour,
                              documentType: values[1] || '',
                              docsPerHour,
                            };
                            importedSlots.push(slot);
                          }
                        }

                        if (importedSlots.length > 0) {
                          setProcessingConfig({
                            ...processingConfig,
                            timeSlots: importedSlots,
                          });
                          alert(intl.formatMessage(importMessages.importedSlots, { count: importedSlots.length }));
                        }
                      } catch (error) {
                        alert(intl.formatMessage(importMessages.scheduleParseError, { br: LINE_BREAK }));
                      }
                    };
                    reader.readAsText(file);
                  };
                  input.click();
                }}
              >
                {intl.formatMessage(scheduleMessages.importCsv)}
              </Button>

              <Button
                variant="normal"
                iconName="download"
                onClick={() => {
                  downloadCsv(buildScheduleCsv(processingConfig.timeSlots), 'processing-schedule.csv');
                }}
              >
                {intl.formatMessage(scheduleMessages.exportCsv)}
              </Button>
            </SpaceBetween>
          </SpaceBetween>
        </Container>

        {/* Processing Configuration */}
        <Container header={<Header variant="h2">{intl.formatMessage(processingMessages.heading)}</Header>}>
          <SpaceBetween size="m">
            <FormField
              label={intl.formatMessage(processingMessages.maxLatencyLabel)}
              description={intl.formatMessage(processingMessages.maxLatencyDescription)}
              constraintText={intl.formatMessage(processingMessages.maxLatencyConstraint)}
            >
              <SpaceBetween direction="horizontal" size="s">
                {/* 411 px wide: when the field is empty, its French placeholder, « Entrez un nombre de
                    secondes (p. ex. 60 pour 1 minute) », is 366 px wide and the number field leaves
                    41 px out (its padding and the 15 px Chrome keeps for its spin buttons), where the
                    field's own width gave it 162 and cut it, as it did the English one (234 px).
                    366 + 41 = 407, plus 4 px to spare. */}
                <div style={{ width: 411 }}>
                  <Input
                    type="number"
                    value={processingConfig.maxLatency}
                    onChange={({ detail }) => {
                      const value = parseInt(detail.value, 10);
                      if (!Number.isNaN(value) && value >= 1 && value <= 3600) {
                        setProcessingConfig({ ...processingConfig, maxLatency: detail.value });
                      } else if (detail.value === '') {
                        setProcessingConfig({ ...processingConfig, maxLatency: '' });
                      }
                    }}
                    placeholder={intl.formatMessage(processingMessages.maxLatencyPlaceholder)}
                    inputMode="numeric"
                  />
                </div>
                <Box variant="span" color="text-body-secondary" padding={{ top: 'xs' }}>
                  {processingConfig.maxLatency
                    ? intl.formatMessage(processingMessages.equalsMinutes, latencyInMinutes(processingConfig.maxLatency, formatFixed))
                    : intl.formatMessage(processingMessages.equalsMinutesEmpty)}
                </Box>
              </SpaceBetween>
            </FormField>
            {escalationModelOf(configuration) && (
              <EscalationRateField
                value={processingConfig.escalationRate ?? ''}
                onChange={(escalationRate) => setProcessingConfig({ ...processingConfig, escalationRate })}
              />
            )}
            <Alert type="info">
              <FormattedMessage {...processingMessages.understanding} values={{ strong: strongChunks }} />
              <Box margin={{ top: 'xs' }}>
                <FormattedMessage {...processingMessages.quickReference} values={{ strong: strongChunks }} />
              </Box>
            </Alert>
          </SpaceBetween>
        </Container>

        {/* Calculate Button */}
        <Button
          variant="primary"
          onClick={calculateCapacityRequirements}
          loading={loading}
          disabled={!selectedConfigVersion || !configuration || usesAwsBlueprints(configuration as Record<string, unknown>)}
        >
          {!selectedConfigVersion
            ? intl.formatMessage(processingMessages.loadingProfile)
            : intl.formatMessage(processingMessages.calculate)}
        </Button>

        {results?.success === false && results?.metrics && (
          <Alert type="warning">
            <FormattedMessage {...processingMessages.apiUnavailable} values={{ error: results.errorMessage ?? '', strong: strongChunks }} />
            <Box margin={{ top: 'xs' }}>{intl.formatMessage(processingMessages.apiUnavailableHelp)}</Box>
          </Alert>
        )}

        {quotaWarnings.length > 0 && (
          <Alert type="warning" header={<FormattedMessage {...quotaWarningMessages.header} />}>
            <FormattedMessage {...quotaWarningMessages.body} />
            <ul>
              {quotaWarnings.map((warning) => (
                <li key={warning}>{warning.slice(QUOTA_NOT_READ_PREFIX.length).trim()}</li>
              ))}
            </ul>
          </Alert>
        )}

        {/* Capacity Results - Only show after calculation */}
        {hasCalculated && (
          <Container header={<Header variant="h2">{intl.formatMessage(resultMessages.heading)}</Header>}>
            <Cards
              cardDefinition={{
                header: (item) => (METRIC_MESSAGES[item.label] ? intl.formatMessage(METRIC_MESSAGES[item.label]) : item.label),
                sections: [
                  {
                    content: (item) => (
                      <Box fontSize="display-l" fontWeight="bold" color="text-status-info">
                        {item.millions !== undefined
                          ? intl.formatMessage(resultMessages.tokensMillions, {
                              value: item.millions > 0 ? formatFixed(item.millions, 2) : '0',
                            })
                          : shownFigure(item.value)}
                      </Box>
                    ),
                  },
                ],
              }}
              items={capacityMetrics.filter((metric) => metric.label !== 'Cost')}
              cardsPerRow={[{ cards: 3 }]}
            />
          </Container>
        )}

        {/* AWS Service Quota Analysis - Only show after calculation */}
        {hasCalculated && (
          <Container header={<Header variant="h2">{intl.formatMessage(quotaMessages.heading)}</Header>}>
            <SpaceBetween size="m">
              <Box>{intl.formatMessage(quotaMessages.review)}</Box>
              <Box>
                <FormattedMessage {...quotaMessages.maxAllowed} values={{ seconds: processingConfig.maxLatency, strong: strongChunks }} />
              </Box>

              {/* Debug information for empty quota data */}
              {quotaData.length === 0 && (
                <Alert type="warning" header={intl.formatMessage(quotaMessages.noneHeader)}>
                  <SpaceBetween size="s">
                    <div>{intl.formatMessage(quotaMessages.noneReturned)}</div>
                    <div>
                      <FormattedMessage {...quotaMessages.possibleCauses} values={{ strong: strongChunks }} />
                    </div>
                    <ul>
                      <li>{intl.formatMessage(quotaMessages.causeNoTokens)}</li>
                      <li>{intl.formatMessage(quotaMessages.causeOcrZero)}</li>
                      <li>{intl.formatMessage(quotaMessages.causeEmpty)}</li>
                      <li>
                        <FormattedMessage {...blueprintModeMessages.noQuotaCause} />
                      </li>
                    </ul>
                    <div>
                      <FormattedMessage {...quotaMessages.debugInfo} values={{ strong: strongChunks }} />
                    </div>
                    <div>{intl.formatMessage(quotaMessages.debugSuccess, { value: String(Boolean(results?.success)) })}</div>
                    <div>{intl.formatMessage(quotaMessages.debugLength, { count: results?.quotaRequirements?.length || 0 })}</div>
                    <div>{intl.formatMessage(quotaMessages.debugCalculated, { value: String(Boolean(hasCalculated)) })}</div>
                    <div>
                      {intl.formatMessage(quotaMessages.debugOcr, {
                        count: documentConfigs.filter((config) => config.ocrTokens && parseFloat(String(config.ocrTokens)) > 0).length,
                      })}
                    </div>
                    <details>
                      <summary>{intl.formatMessage(quotaMessages.fullResponse)}</summary>
                      <pre style={{ fontSize: '12px', maxHeight: '200px', overflow: 'auto' }}>{JSON.stringify(results, null, 2)}</pre>
                    </details>
                  </SpaceBetween>
                </Alert>
              )}

              <Button
                variant="primary"
                iconName="download"
                onClick={() => {
                  const filename = prompt(intl.formatMessage(importMessages.filenamePrompt), 'capacity-planning');
                  if (!filename) return;

                  downloadCsv(buildQuotaCsv(quotaData, capacityMetrics, processingConfig.timeSlots), `${filename}.csv`);
                }}
              >
                {intl.formatMessage(quotaMessages.exportQuota)}
              </Button>

              {/* Aggregated Quota Requirements by Model */}
              {(() => {
                const bedrockQuotas = quotaData.filter((q) => q.category && q.category.includes(QUOTA_TEXT.bedrock));
                if (bedrockQuotas.length === 0) return null;

                const aggregatedModels = aggregateQuotasByModel(bedrockQuotas);

                return (
                  <div>
                    <Header variant="h3">{intl.formatMessage(quotaMessages.byModelHeading)}</Header>
                    <Alert type="info">
                      {intl.formatMessage(quotaMessages.byModelInfo)}
                      <Box margin={{ top: 'xs' }}>
                        <FormattedMessage {...quotaMessages.byModelNote} values={{ strong: strongChunks }} />
                      </Box>
                    </Alert>
                    <Table
                      columnDefinitions={[
                        {
                          id: 'model',
                          header: intl.formatMessage(quotaMessages.colModel),
                          cell: (item) => (
                            <div>
                              <div style={{ fontWeight: 'bold' }}>{item.modelId}</div>
                              <div style={{ fontSize: '12px', color: colorTextBodySecondary }}>
                                {intl.formatMessage(quotaMessages.usedFor, {
                                  steps: item.steps.map((step) => stepLabel(step, intl)).join(', '),
                                })}
                              </div>
                            </div>
                          ),
                          width: 250,
                        },
                        {
                          id: 'requiredTPM',
                          header: intl.formatMessage(quotaMessages.colRequiredTpm),
                          cell: (item) => <strong>{shownRequired(item.totalRequiredTPM)}</strong>,
                          width: 140,
                        },
                        {
                          id: 'currentTPM',
                          header: intl.formatMessage(quotaMessages.colCurrentTpm),
                          cell: (item) => shownQuota(item.currentQuotaTPM),
                          width: 140,
                        },
                        {
                          id: 'statusTPM',
                          header: intl.formatMessage(quotaMessages.colStatusTpm),
                          width: 150,
                          cell: (item) => quotaStatusCell(item.needsIncreaseTPM, item.totalRequiredTPM, item.utilizationTPM),
                        },
                        {
                          id: 'requiredRPM',
                          header: intl.formatMessage(quotaMessages.colRequiredRpm),
                          cell: (item) => <strong>{shownRequired(item.totalRequiredRPM)}</strong>,
                          width: 140,
                        },
                        {
                          id: 'currentRPM',
                          header: intl.formatMessage(quotaMessages.colCurrentRpm),
                          cell: (item) => shownQuota(item.currentQuotaRPM),
                          width: 140,
                        },
                        {
                          id: 'statusRPM',
                          header: intl.formatMessage(quotaMessages.colStatusRpm),
                          width: 150,
                          cell: (item) => quotaStatusCell(item.needsIncreaseRPM, item.totalRequiredRPM, item.utilizationRPM),
                        },
                      ]}
                      items={aggregatedModels}
                      empty={<Box textAlign="center">{intl.formatMessage(quotaMessages.noData)}</Box>}
                      variant="embedded"
                      resizableColumns
                    />
                  </div>
                );
              })()}

              {/* Detailed Quota Requirements by Processing Step */}
              <ExpandableSection headerText={intl.formatMessage(quotaMessages.detailedHeading)} variant="container">
                {(() => {
                  const bedrockQuotas = quotaData.filter((q) => q.category && q.category.includes(QUOTA_TEXT.bedrock));
                  if (bedrockQuotas.length === 0) return null;

                  const detailedByModel = getDetailedRequirementsByModel(bedrockQuotas);

                  return Object.entries(detailedByModel).map(([modelId, steps], index) => (
                    <div key={modelId} style={{ marginTop: index > 0 ? '32px' : '0' }}>
                      <Box padding={{ vertical: 's', horizontal: 'm' }}>
                        <div style={{ fontSize: '16px', fontWeight: 'bold', color: colorTextAccent }}>
                          {intl.formatMessage(quotaMessages.modelHeading, { model: modelId })}
                        </div>
                      </Box>
                      <Table
                        columnDefinitions={[
                          {
                            id: 'inferenceType',
                            header: intl.formatMessage(quotaMessages.colStep),
                            cell: (item) => <strong>{stepLabel(item.inferenceType, intl)}</strong>,
                            width: 200,
                          },
                          {
                            id: 'requiredTPM',
                            header: intl.formatMessage(quotaMessages.colRequiredTpm),
                            cell: (item) => shownQuota(item.requiredTPM),
                            width: 140,
                          },
                          {
                            id: 'currentTPM',
                            header: intl.formatMessage(quotaMessages.colCurrentTpm),
                            cell: (item) => shownQuota(item.currentTPM),
                            width: 140,
                          },
                          {
                            id: 'statusTPM',
                            header: intl.formatMessage(quotaMessages.colStatusTpm),
                            cell: (item) => {
                              if (item.requiredTPM === '-') {
                                return (
                                  <span style={{ color: colorTextStatusInactive }}>{intl.formatMessage(quotaMessages.notApplicable)}</span>
                                );
                              }
                              return quotaNeedsIncrease(item.statusTPM) ? (
                                <Badge color="red">{intl.formatMessage(quotaMessages.insufficient)}</Badge>
                              ) : (
                                <Badge color="green">{intl.formatMessage(quotaMessages.sufficient)}</Badge>
                              );
                            },
                            width: 130,
                          },
                          {
                            id: 'requiredRPM',
                            header: intl.formatMessage(quotaMessages.colRequiredRpm),
                            cell: (item) => shownQuota(item.requiredRPM),
                            width: 140,
                          },
                          {
                            id: 'currentRPM',
                            header: intl.formatMessage(quotaMessages.colCurrentRpm),
                            cell: (item) => shownQuota(item.currentRPM),
                            width: 140,
                          },
                          {
                            id: 'statusRPM',
                            header: intl.formatMessage(quotaMessages.colStatusRpm),
                            cell: (item) => {
                              if (item.requiredRPM === '-') {
                                return (
                                  <span style={{ color: colorTextStatusInactive }}>{intl.formatMessage(quotaMessages.notApplicable)}</span>
                                );
                              }
                              return quotaNeedsIncrease(item.statusRPM) ? (
                                <Badge color="red">{intl.formatMessage(quotaMessages.insufficient)}</Badge>
                              ) : (
                                <Badge color="green">{intl.formatMessage(quotaMessages.sufficient)}</Badge>
                              );
                            },
                            width: 130,
                          },
                        ]}
                        items={steps}
                        empty={<Box textAlign="center">{intl.formatMessage(quotaMessages.noData)}</Box>}
                        variant="embedded"
                        resizableColumns
                      />
                    </div>
                  ));
                })()}
              </ExpandableSection>

              {/* Show message when no quota data */}
              {quotaData.length === 0 && (
                <Box textAlign="center" color="text-status-info">
                  <SpaceBetween size="s">
                    <div>{intl.formatMessage(quotaMessages.noneToDisplay)}</div>
                    <div>{intl.formatMessage(quotaMessages.seeDebug)}</div>
                  </SpaceBetween>
                </Box>
              )}

              {/* Show "Request Quota Increases" button only if we have quota data */}
              {quotaData.length > 0 && (
                <Button
                  variant="primary"
                  onClick={() => {
                    // Open AWS Service Quotas console for all quota increases needed
                    const quotasNeedingIncrease = [];

                    Object.entries(groupQuotasByCategory(quotaData)).forEach(([category, quotas]) => {
                      quotas.forEach((quota) => {
                        if (quotaNeedsIncrease(quota.statusText)) {
                          quotasNeedingIncrease.push({
                            service: quota.service,
                            current: quota.currentQuota,
                            required: quota.requiredQuota,
                            category,
                            modelId: quota.modelId,
                          });
                        }
                      });
                    });

                    if (quotasNeedingIncrease.length === 0) {
                      alert(intl.formatMessage(importMessages.quotasSufficient));
                      return;
                    }

                    // Open AWS Service Quotas console for Bedrock service using current region
                    const region = getRuntimeConfig().region;

                    if (region) {
                      // User has AWS region - direct to Service Quotas console
                      const serviceQuotasUrl = `https://${region}.console.aws.amazon.com/servicequotas/home/services/bedrock/quotas`;
                      window.open(serviceQuotasUrl, '_blank');
                    } else {
                      // No region detected - direct to AWS Support Center for general quota requests
                      const supportUrl = 'https://console.aws.amazon.com/support/home#/case/create?issueType=service-limit-increase';
                      window.open(supportUrl, '_blank');
                    }
                  }}
                >
                  {intl.formatMessage(quotaMessages.requestIncreases)}
                </Button>
              )}
            </SpaceBetween>
          </Container>
        )}

        {hasCalculated && (!results || !results.success) && (
          <Alert type="warning">
            <FormattedMessage {...resultMessages.incompleteBanner} values={{ strong: strongChunks }} />
          </Alert>
        )}

        {/* Tokens per Hour Analysis */}
        {hasCalculated && (
          <>
            <Container header={<Header variant="h2">{intl.formatMessage(tokenMessages.heading)}</Header>}>
              <SpaceBetween size="m">
                <Header variant="h3">{intl.formatMessage(tokenMessages.distribution)}</Header>
                <Box>
                  <div
                    style={{
                      height: '350px',
                      background: colorBackgroundCellShaded,
                      border: `1px solid ${colorBorderDividerDefault}`,
                      borderRadius: '4px',
                      position: 'relative',
                      padding: '30px',
                      overflowX: 'auto',
                    }}
                  >
                    {hasCalculated ? (
                      <>
                        {/* Y-axis labels */}
                        <div
                          style={{
                            position: 'absolute',
                            left: '5px',
                            top: '25px',
                            fontSize: '10px',
                            color: colorTextBodySecondary,
                          }}
                        >
                          {intl.formatMessage(tokenMessages.axisMax)}
                        </div>
                        <div
                          style={{
                            position: 'absolute',
                            left: '5px',
                            top: '65px',
                            fontSize: '10px',
                            color: colorTextBodySecondary,
                          }}
                        >
                          {intl.formatMessage(tokenMessages.axisHalf)}
                        </div>
                        <div
                          style={{
                            position: 'absolute',
                            left: '5px',
                            top: '125px',
                            fontSize: '10px',
                            color: colorTextBodySecondary,
                          }}
                        >
                          0
                        </div>

                        {/* Hourly token bars */}
                        {(() => {
                          // Generate hourly breakdown from processing schedule
                          const hourlyBreakdown: Record<number, HourlyBreakdown> = {};

                          // Initialize all 24 hours
                          for (let hour = 0; hour < 24; hour += 1) {
                            hourlyBreakdown[hour] = {
                              hour,
                              ocrTokens: 0,
                              classificationTokens: 0,
                              extractionTokens: 0,
                              summarizationTokens: 0,
                              assessmentTokens: 0,
                              totalTokens: 0,
                              documentTypes: [],
                            };
                          }

                          // Aggregate by hour from time slots
                          processingConfig.timeSlots.forEach((slot) => {
                            const hour = parseInt(String(slot.hour || 0), 10);
                            const docType = slot.documentType || NO_DOCUMENT_TYPE;
                            const docsPerHour = parseInt(String(slot.docsPerHour || 0), 10);

                            const hourEntry = hourlyBreakdown[hour];
                            if (docsPerHour > 0 && hourEntry) {
                              const docConfig = documentConfigs.find((config) => config.type === docType) || {
                                ocrTokens: 0,
                                classificationTokens: 0,
                                extractionTokens: 0,
                                summarizationTokens: 0,
                                assessmentTokens: 0,
                              };

                              const ocrTokens = parseFloat(String(docConfig.ocrTokens || 0));
                              const classificationTokens = parseFloat(String(docConfig.classificationTokens || 0));
                              const extractionTokens = parseFloat(String(docConfig.extractionTokens || 0));
                              const summarizationTokens = parseFloat(String(docConfig.summarizationTokens || 0));
                              const assessmentTokens = parseFloat(String(docConfig.assessmentTokens || 0));

                              // Debug logging
                              logger.debug(`DEBUG: Hour ${hour}, DocType: ${docType}, DocsPerHour: ${docsPerHour}`);
                              logger.debug(
                                `DEBUG: Token config - OCR: ${ocrTokens}, Class: ${classificationTokens}, Extract: ${extractionTokens}, Assess: ${assessmentTokens}, Summ: ${summarizationTokens}`,
                              );

                              // Only include OCR tokens if Bedrock OCR is configured
                              const effectiveOcrTokens = configuration?.ocr?.backend === 'bedrock' ? ocrTokens : 0;

                              // Calculate tokens for this specific slot
                              const slotOcrTokens = effectiveOcrTokens * docsPerHour;
                              const slotClassificationTokens = classificationTokens * docsPerHour;
                              const slotExtractionTokens = extractionTokens * docsPerHour;
                              const slotSummarizationTokens = summarizationTokens * docsPerHour;
                              const slotAssessmentTokens = assessmentTokens * docsPerHour;

                              logger.debug(
                                `DEBUG: Slot tokens - OCR: ${slotOcrTokens}, Class: ${slotClassificationTokens}, Extract: ${slotExtractionTokens}, Assess: ${slotAssessmentTokens}, Summ: ${slotSummarizationTokens}`,
                              );

                              // Accumulate tokens for this hour (multiple slots can add to same hour)
                              hourEntry.ocrTokens += slotOcrTokens;
                              hourEntry.classificationTokens += slotClassificationTokens;
                              hourEntry.extractionTokens += slotExtractionTokens;
                              hourEntry.summarizationTokens += slotSummarizationTokens;
                              hourEntry.assessmentTokens += slotAssessmentTokens;
                              hourEntry.totalTokens +=
                                slotOcrTokens +
                                slotClassificationTokens +
                                slotExtractionTokens +
                                slotSummarizationTokens +
                                slotAssessmentTokens;

                              logger.debug(`DEBUG: Hour ${hour} accumulated total: ${hourEntry.totalTokens}`);

                              // Track document types
                              if (hourEntry.documentTypes && !hourEntry.documentTypes.includes(docType)) {
                                hourEntry.documentTypes.push(docType);
                              }
                            }
                          });

                          // Find max tokens for scaling
                          const maxTokens = Math.max(...Object.values(hourlyBreakdown).map((h) => h.totalTokens), 1);
                          logger.debug(`DEBUG: Max tokens for scaling: ${maxTokens}`);

                          // Only show hours with processing activity
                          const activeHours = Object.values(hourlyBreakdown).filter((h) => h.totalTokens > 0);
                          logger.debug(
                            `DEBUG: Active hours:`,
                            activeHours.map((h) => `Hour ${h.hour}: ${h.totalTokens} tokens`),
                          );

                          return activeHours.map((hourData, index) => {
                            const height = maxTokens > 0 ? Math.max((hourData.totalTokens / maxTokens) * 150, 8) : 8;
                            const leftPos = 60 + index * 80;

                            // Calculate proportional heights for each inference type
                            const ocrHeight = maxTokens > 0 ? (hourData.ocrTokens / maxTokens) * 150 : 0;
                            const classificationHeight = maxTokens > 0 ? (hourData.classificationTokens / maxTokens) * 150 : 0;
                            const extractionHeight = maxTokens > 0 ? (hourData.extractionTokens / maxTokens) * 150 : 0;
                            const assessmentHeight = maxTokens > 0 ? (hourData.assessmentTokens / maxTokens) * 150 : 0;
                            const summarizationHeight = maxTokens > 0 ? (hourData.summarizationTokens / maxTokens) * 150 : 0;

                            return (
                              <div key={hourData.hour}>
                                {/* Stacked bar segments */}
                                {configuration?.ocr?.backend === 'bedrock' && ocrHeight > 0 && (
                                  <div
                                    style={{
                                      position: 'absolute',
                                      bottom: '60px',
                                      left: `${leftPos}px`,
                                      width: '50px',
                                      height: `${ocrHeight}px`,
                                      background: colorChartsPaletteCategorical1, // OCR
                                      borderRadius: '3px 3px 0 0',
                                      cursor: 'pointer',
                                    }}
                                    title={intl.formatMessage(tokenMessages.barTooltip, {
                                      hour: hourData.hour,
                                      step: intl.formatMessage(stepMessages.ocr),
                                      tokens: formatNumber(hourData.ocrTokens),
                                    })}
                                  />
                                )}
                                {classificationHeight > 0 && (
                                  <div
                                    style={{
                                      position: 'absolute',
                                      bottom: `${60 + (configuration?.ocr?.backend === 'bedrock' ? ocrHeight : 0)}px`,
                                      left: `${leftPos}px`,
                                      width: '50px',
                                      height: `${classificationHeight}px`,
                                      background: colorChartsPaletteCategorical2, // Classification
                                      borderRadius:
                                        classificationHeight > 0 && !(configuration?.ocr?.backend === 'bedrock') ? '3px 3px 0 0' : '0',
                                      cursor: 'pointer',
                                    }}
                                    title={intl.formatMessage(tokenMessages.barTooltip, {
                                      hour: hourData.hour,
                                      step: intl.formatMessage(stepMessages.classification),
                                      tokens: formatNumber(hourData.classificationTokens),
                                    })}
                                  />
                                )}
                                {extractionHeight > 0 && (
                                  <div
                                    style={{
                                      position: 'absolute',
                                      bottom: `${
                                        60 + (configuration?.ocr?.backend === 'bedrock' ? ocrHeight : 0) + classificationHeight
                                      }px`,
                                      left: `${leftPos}px`,
                                      width: '50px',
                                      height: `${extractionHeight}px`,
                                      background: colorChartsPaletteCategorical3, // Extraction
                                      cursor: 'pointer',
                                    }}
                                    title={intl.formatMessage(tokenMessages.barTooltip, {
                                      hour: hourData.hour,
                                      step: intl.formatMessage(stepMessages.extraction),
                                      tokens: formatNumber(hourData.extractionTokens),
                                    })}
                                  />
                                )}
                                {assessmentHeight > 0 && (
                                  <div
                                    style={{
                                      position: 'absolute',
                                      bottom: `${
                                        60 +
                                        (configuration?.ocr?.backend === 'bedrock' ? ocrHeight : 0) +
                                        classificationHeight +
                                        extractionHeight
                                      }px`,
                                      left: `${leftPos}px`,
                                      width: '50px',
                                      height: `${assessmentHeight}px`,
                                      background: colorChartsPaletteCategorical4, // Assessment
                                      cursor: 'pointer',
                                    }}
                                    title={intl.formatMessage(tokenMessages.barTooltip, {
                                      hour: hourData.hour,
                                      step: intl.formatMessage(stepMessages.assessment),
                                      tokens: formatNumber(hourData.assessmentTokens),
                                    })}
                                  />
                                )}
                                {summarizationHeight > 0 && (
                                  <div
                                    style={{
                                      position: 'absolute',
                                      bottom: `${
                                        60 +
                                        (configuration?.ocr?.backend === 'bedrock' ? ocrHeight : 0) +
                                        classificationHeight +
                                        extractionHeight +
                                        assessmentHeight
                                      }px`,
                                      left: `${leftPos}px`,
                                      width: '50px',
                                      height: `${summarizationHeight}px`,
                                      background: colorChartsPaletteCategorical5, // Summarization
                                      borderRadius: '3px 3px 0 0',
                                      cursor: 'pointer',
                                    }}
                                    title={intl.formatMessage(tokenMessages.barTooltip, {
                                      hour: hourData.hour,
                                      step: intl.formatMessage(stepMessages.summarization),
                                      tokens: formatNumber(hourData.summarizationTokens),
                                    })}
                                  />
                                )}
                                <div
                                  style={{
                                    position: 'absolute',
                                    bottom: '35px',
                                    left: `${leftPos - 10}px`,
                                    fontSize: '12px',
                                    color: colorTextBodySecondary,
                                    width: '70px',
                                    textAlign: 'center',
                                  }}
                                >
                                  {String(hourData.hour).padStart(2, '0')}:00
                                </div>
                                <div
                                  style={{
                                    position: 'absolute',
                                    bottom: `${70 + height}px`,
                                    left: `${leftPos - 15}px`,
                                    fontSize: '11px',
                                    color: colorTextBodyDefault,
                                    fontWeight: '600',
                                    width: '80px',
                                    textAlign: 'center',
                                  }}
                                >
                                  {hourData.totalTokens > 0
                                    ? intl.formatMessage(tokenMessages.thousands, { value: formatFixed(hourData.totalTokens / 1000, 1) })
                                    : '0'}
                                </div>
                              </div>
                            );
                          });
                        })()}

                        {/* Legend - Dynamic based on OCR backend */}
                        <div
                          style={{
                            position: 'absolute',
                            bottom: '5px',
                            right: '10px',
                            fontSize: '8px',
                            color: colorTextBodySecondary,
                          }}
                        >
                          {(() => {
                            const isBedrockOcr = configuration?.ocr?.backend === 'bedrock';

                            return (
                              <>
                                {isBedrockOcr && (
                                  <>
                                    <span style={{ color: colorChartsPaletteCategorical1 }}>■</span> {intl.formatMessage(stepMessages.ocr)}
                                    <span style={{ marginLeft: '8px' }} />
                                  </>
                                )}
                                <span style={{ color: colorChartsPaletteCategorical2 }}>■</span>{' '}
                                {intl.formatMessage(stepMessages.classification)}
                                <span style={{ color: colorChartsPaletteCategorical3, marginLeft: '8px' }}>■</span>{' '}
                                {intl.formatMessage(stepMessages.extraction)}
                                <span style={{ color: colorChartsPaletteCategorical4, marginLeft: '8px' }}>■</span>{' '}
                                {intl.formatMessage(stepMessages.assessment)}
                                <span style={{ color: colorChartsPaletteCategorical5, marginLeft: '8px' }}>■</span>{' '}
                                {intl.formatMessage(stepMessages.summarization)}
                              </>
                            );
                          })()}
                        </div>
                      </>
                    ) : (
                      <div
                        style={{
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'center',
                          height: '100%',
                          color: colorTextEmpty,
                          fontSize: '14px',
                        }}
                      />
                    )}
                  </div>

                  {/* Peak Hour Analysis */}
                  {hasCalculated && (
                    <div style={{ marginTop: '15px', padding: '10px', background: colorBackgroundCellShaded, borderRadius: '4px' }}>
                      <div style={{ fontWeight: '600', marginBottom: '8px' }}>{intl.formatMessage(tokenMessages.peakHeading)}</div>
                      {(() => {
                        const hourlyBreakdown: Record<number, HourlyBreakdown> = {};
                        for (let hour = 0; hour < 24; hour += 1) {
                          hourlyBreakdown[hour] = {
                            hour,
                            ocrTokens: 0,
                            classificationTokens: 0,
                            extractionTokens: 0,
                            summarizationTokens: 0,
                            assessmentTokens: 0,
                            totalTokens: 0,
                          };
                        }

                        processingConfig.timeSlots.forEach((slot) => {
                          const hour = parseInt(String(slot.hour || 0), 10);
                          const docType = slot.documentType || NO_DOCUMENT_TYPE;
                          const docsPerHour = parseInt(String(slot.docsPerHour || 0), 10);
                          if (docsPerHour > 0) {
                            const docConfig = documentConfigs.find((config) => config.type === docType) || {
                              ocrTokens: 0,
                              classificationTokens: 0,
                              extractionTokens: 0,
                              summarizationTokens: 0,
                              assessmentTokens: 0,
                            };
                            const ocrTokensPerDoc = parseFloat(String(docConfig.ocrTokens || 0));
                            const classificationTokensPerDoc = parseFloat(String(docConfig.classificationTokens || 0));
                            const extractionTokensPerDoc = parseFloat(String(docConfig.extractionTokens || 0));
                            const summarizationTokensPerDoc = parseFloat(String(docConfig.summarizationTokens || 0));
                            const assessmentTokensPerDoc = parseFloat(String(docConfig.assessmentTokens || 0));

                            // Only include OCR tokens if Bedrock OCR is configured
                            const effectiveOcrTokensPerDoc = configuration?.ocr?.backend === 'bedrock' ? ocrTokensPerDoc : 0;

                            // Calculate slot tokens (tokens per doc * docs per hour)
                            const slotOcrTokens = effectiveOcrTokensPerDoc * docsPerHour;
                            const slotClassificationTokens = classificationTokensPerDoc * docsPerHour;
                            const slotExtractionTokens = extractionTokensPerDoc * docsPerHour;
                            const slotSummarizationTokens = summarizationTokensPerDoc * docsPerHour;
                            const slotAssessmentTokens = assessmentTokensPerDoc * docsPerHour;

                            // Accumulate tokens for this hour
                            hourlyBreakdown[hour].ocrTokens += slotOcrTokens;
                            hourlyBreakdown[hour].classificationTokens += slotClassificationTokens;
                            hourlyBreakdown[hour].extractionTokens += slotExtractionTokens;
                            hourlyBreakdown[hour].summarizationTokens += slotSummarizationTokens;
                            hourlyBreakdown[hour].assessmentTokens += slotAssessmentTokens;
                            hourlyBreakdown[hour].totalTokens +=
                              slotOcrTokens +
                              slotClassificationTokens +
                              slotExtractionTokens +
                              slotSummarizationTokens +
                              slotAssessmentTokens;
                          }
                        });

                        const activeHours = Object.values(hourlyBreakdown).filter((h) => h.totalTokens > 0);
                        if (activeHours.length === 0) return <div>{intl.formatMessage(tokenMessages.noHours)}</div>;

                        const peakHour = activeHours.reduce((max, hour) => (hour.totalTokens > max.totalTokens ? hour : max));
                        const avgTokens = activeHours.reduce((sum, hour) => sum + hour.totalTokens, 0) / activeHours.length;

                        const peakInference = Math.max(
                          peakHour.ocrTokens,
                          peakHour.classificationTokens,
                          peakHour.extractionTokens,
                          peakHour.assessmentTokens,
                          peakHour.summarizationTokens,
                        );
                        let peakInferenceType: string = STEP_NAMES.classification;
                        if (peakInference === peakHour.ocrTokens) peakInferenceType = STEP_NAMES.ocr;
                        else if (peakInference === peakHour.extractionTokens) peakInferenceType = STEP_NAMES.extraction;
                        else if (peakInference === peakHour.assessmentTokens) peakInferenceType = STEP_NAMES.assessment;
                        else if (peakInference === peakHour.summarizationTokens) peakInferenceType = STEP_NAMES.summarization;

                        return (
                          <div style={{ fontSize: '12px', lineHeight: '1.4' }}>
                            <div>
                              {intl.formatMessage(tokenMessages.peakRange, {
                                start: `${String(peakHour.hour).padStart(2, '0')}:00`,
                                end: `${String(peakHour.hour + 1).padStart(2, '0')}:00`,
                                tokens: formatNumber(peakHour.totalTokens),
                              })}
                            </div>
                            <div>
                              {intl.formatMessage(tokenMessages.peakStep, {
                                step: stepLabel(peakInferenceType, intl),
                                tokens: formatNumber(peakInference),
                                strong: strongChunks,
                              })}
                            </div>
                            <div>
                              {intl.formatMessage(tokenMessages.average, {
                                tokens: formatNumber(avgTokens),
                                count: activeHours.length,
                                strong: strongChunks,
                              })}
                            </div>
                            <div>
                              {intl.formatMessage(tokenMessages.peakVsAverage, {
                                percent: formatPercent(peakHour.totalTokens / avgTokens - 1, { fractionDigits: 1 }),
                                strong: strongChunks,
                              })}
                            </div>
                          </div>
                        );
                      })()}
                    </div>
                  )}
                </Box>
              </SpaceBetween>
            </Container>

            {/* Latency Distribution Histogram */}
            {results?.success && results?.latencyDistribution && (
              <Container
                header={
                  <Header
                    variant="h2"
                    actions={
                      <Select
                        selectedOption={latencyTimeRange}
                        onChange={({ detail }) => setLatencyTimeRangeValue(detail.selectedOption.value ?? '24')}
                        options={latencyTimeRangeOptions}
                      />
                    }
                  >
                    {intl.formatMessage(latencyMessages.heading)}
                  </Header>
                }
              >
                <SpaceBetween size="l">
                  <Box>
                    <div style={{ marginBottom: '16px' }}>
                      <FormattedMessage {...latencyMessages.expected} values={{ strong: strongChunks }} />
                    </div>

                    {/* Stacked Latency Bars: Processing (blue) + Queue (orange) with SLA marker */}
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
                      {(() => {
                        const latency = results.latencyDistribution;
                        const percentiles = [
                          { label: latencyMessages.p50, pKey: 'procP50', qKey: 'queueP50', tKey: 'p50', description: latencyMessages.d50 },
                          { label: latencyMessages.p75, pKey: 'procP75', qKey: 'queueP75', tKey: 'p75', description: latencyMessages.d75 },
                          { label: latencyMessages.p90, pKey: 'procP90', qKey: 'queueP90', tKey: 'p90', description: latencyMessages.d90 },
                          { label: latencyMessages.p95, pKey: 'procP95', qKey: 'queueP95', tKey: 'p95', description: latencyMessages.d95 },
                          { label: latencyMessages.p99, pKey: 'procP99', qKey: 'queueP99', tKey: 'p99', description: latencyMessages.d99 },
                        ];

                        const maxAllowed = parseFloat(latency.maxAllowed?.replace('s', '') || '300');
                        // Scale against max value across all percentiles OR maxAllowed, whichever is larger
                        const allTotals = percentiles.map((p) => parseFloat(String(latency[p.tKey] || '0').replace('s', '')));
                        const maxValue = Math.max(...allTotals, maxAllowed);
                        const scalingReference = maxValue > 0 ? maxValue : 1;
                        // SLA line position as percentage of the scale
                        const slaPosition = (maxAllowed / scalingReference) * 100;

                        return percentiles.map((percentile) => {
                          const totalFromApi = parseFloat(String(latency[percentile.tKey] || '0').replace('s', ''));
                          const rawProcVal = parseFloat(String(latency[percentile.pKey] || '0').replace('s', ''));
                          const rawQueueVal = parseFloat(String(latency[percentile.qKey] || '0').replace('s', ''));
                          // Fallback: if separate proc/queue fields aren't available, use total as processing
                          const hasSeparateFields = rawProcVal > 0 || rawQueueVal > 0;
                          const procVal = hasSeparateFields ? rawProcVal : totalFromApi;
                          const queueVal = hasSeparateFields ? rawQueueVal : 0;
                          const totalVal = hasSeparateFields ? procVal + queueVal : totalFromApi;
                          const exceedsLimit = totalVal > maxAllowed;

                          // Calculate widths as percentage of the scaling reference
                          const procWidth = (procVal / scalingReference) * 100;
                          const queueWidth = (queueVal / scalingReference) * 100;

                          return (
                            <div key={percentile.tKey} style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
                              <div style={{ minWidth: '120px', fontSize: '14px', fontWeight: '500' }}>
                                {intl.formatMessage(percentile.label)}
                              </div>
                              <div
                                style={{
                                  flex: 1,
                                  position: 'relative',
                                  height: '28px',
                                  background: colorBackgroundProgressBarDefault,
                                  borderRadius: '4px',
                                  overflow: 'visible',
                                }}
                              >
                                {/* Processing time segment (blue) */}
                                <div
                                  style={{
                                    position: 'absolute',
                                    left: 0,
                                    top: 0,
                                    bottom: 0,
                                    width: `${Math.max(procWidth, 2)}%`,
                                    backgroundColor: colorChartsPaletteCategorical1,
                                    borderRadius: queueVal > 0 ? '4px 0 0 4px' : '4px',
                                    zIndex: 2,
                                  }}
                                  title={intl.formatMessage(latencyMessages.processingTip, { seconds: formatFixed(procVal, 1) })}
                                />
                                {/* Queue delay segment (orange) */}
                                {queueVal > 0 && (
                                  <div
                                    style={{
                                      position: 'absolute',
                                      left: `${procWidth}%`,
                                      top: 0,
                                      bottom: 0,
                                      width: `${Math.max(queueWidth, 1)}%`,
                                      backgroundColor: colorChartsStatusMedium,
                                      borderRadius: '0 4px 4px 0',
                                      zIndex: 2,
                                    }}
                                    title={intl.formatMessage(latencyMessages.queueTip, { seconds: formatFixed(queueVal, 1) })}
                                  />
                                )}
                                {/* SLA vertical marker line */}
                                <div
                                  style={{
                                    position: 'absolute',
                                    left: `${Math.min(slaPosition, 100)}%`,
                                    top: '-4px',
                                    bottom: '-4px',
                                    width: '2px',
                                    backgroundColor: colorChartsThresholdNegative,
                                    zIndex: 3,
                                  }}
                                  title={intl.formatMessage(latencyMessages.slaTip, { seconds: maxAllowed })}
                                />
                                {/* Total value label */}
                                <div
                                  style={{
                                    position: 'absolute',
                                    left: `${Math.min(procWidth + queueWidth + 1, 85)}%`,
                                    top: '50%',
                                    transform: 'translateY(-50%)',
                                    fontSize: '12px',
                                    fontWeight: '600',
                                    color: exceedsLimit ? colorTextStatusError : colorTextStatusSuccess,
                                    zIndex: 4,
                                    whiteSpace: 'nowrap',
                                    paddingLeft: '6px',
                                  }}
                                >
                                  {intl.formatMessage(latencyMessages.barTotal, {
                                    seconds: formatFixed(totalVal, 1),
                                    mark: exceedsLimit ? '❌' : '✅',
                                  })}
                                </div>
                              </div>
                              <div style={{ minWidth: '200px', fontSize: '12px', color: colorTextBodySecondary }}>
                                {intl.formatMessage(percentile.description)}
                              </div>
                            </div>
                          );
                        });
                      })()}
                      {/* Legend */}
                      <div
                        style={{
                          display: 'flex',
                          gap: '16px',
                          fontSize: '12px',
                          color: colorTextBodySecondary,
                          marginTop: '4px',
                          paddingLeft: '132px',
                        }}
                      >
                        <span>
                          <span
                            style={{
                              display: 'inline-block',
                              width: '12px',
                              height: '12px',
                              backgroundColor: colorChartsPaletteCategorical1,
                              borderRadius: '2px',
                              marginRight: '4px',
                              verticalAlign: 'middle',
                            }}
                          />{' '}
                          {intl.formatMessage(latencyMessages.legendProcessing)}
                        </span>
                        <span>
                          <span
                            style={{
                              display: 'inline-block',
                              width: '12px',
                              height: '12px',
                              backgroundColor: colorChartsStatusMedium,
                              borderRadius: '2px',
                              marginRight: '4px',
                              verticalAlign: 'middle',
                            }}
                          />{' '}
                          {intl.formatMessage(latencyMessages.legendQueue)}
                        </span>
                        <span>
                          <span
                            style={{
                              display: 'inline-block',
                              width: '2px',
                              height: '14px',
                              backgroundColor: colorChartsThresholdNegative,
                              marginRight: '4px',
                              verticalAlign: 'middle',
                            }}
                          />{' '}
                          {intl.formatMessage(latencyMessages.legendSla, {
                            value: shownFigure(String(results.latencyDistribution?.maxAllowed ?? '')),
                          })}
                        </span>
                      </div>
                    </div>

                    {/* Summary Information - Only Real Measured Data */}
                    <Box margin={{ top: 'l' }}>
                      <ColumnLayout columns={4} variant="text-grid">
                        <div>
                          <Box variant="awsui-key-label">{intl.formatMessage(latencyMessages.baseTime)}</Box>
                          <div style={{ fontSize: '16px', fontWeight: '600' }}>
                            {shownFigure(results.latencyDistribution.actualProcessingTime || results.latencyDistribution.baseLatency || '')}
                          </div>
                          <div style={{ fontSize: '12px', color: colorTextBodySecondary }}>
                            {intl.formatMessage(latencyMessages.measuredFrom, {
                              source:
                                results.latencyDistribution.dataSource === 'document_timestamps' ? 'documentTimestamps' : 'lambdaDurations',
                            })}
                          </div>
                        </div>
                        <div>
                          <Box variant="awsui-key-label">{intl.formatMessage(latencyMessages.queueDelay)}</Box>
                          <div style={{ fontSize: '16px', fontWeight: '600' }}>
                            {results.latencyDistribution.queueLatency
                              ? shownFigure(results.latencyDistribution.queueLatency)
                              : intl.formatMessage(latencyMessages.seconds, { seconds: formatFixed(0, 2) })}
                          </div>
                          <div style={{ fontSize: '12px', color: colorTextBodySecondary }}>
                            {parseFloat(String(results.latencyDistribution.queueLatency)) > 0
                              ? intl.formatMessage(latencyMessages.queueWaiting)
                              : intl.formatMessage(latencyMessages.queueNone)}
                          </div>
                        </div>
                        <div>
                          <Box variant="awsui-key-label">{intl.formatMessage(latencyMessages.quotaStatus)}</Box>
                          {(() => {
                            // Check if ANY model quota is exceeded (from quotaRequirements)
                            const anyQuotaExceeded = results.quotaRequirements?.some(
                              (req) => req.statusText?.includes(QUOTA_TEXT.increaseNeeded) || req.status === 'warning',
                            );
                            const quotaOverloaded = results.latencyDistribution.quotaOverloaded || anyQuotaExceeded;

                            return (
                              <>
                                <div
                                  style={{
                                    fontSize: '16px',
                                    fontWeight: '600',
                                    color: quotaOverloaded ? colorTextStatusError : colorTextStatusSuccess,
                                  }}
                                >
                                  {quotaOverloaded
                                    ? intl.formatMessage(latencyMessages.quotaExceeded)
                                    : intl.formatMessage(latencyMessages.withinQuota)}
                                </div>
                                <div style={{ fontSize: '12px', color: colorTextBodySecondary }}>
                                  {quotaOverloaded
                                    ? intl.formatMessage(latencyMessages.requestAbove)
                                    : intl.formatMessage(latencyMessages.allSufficient)}
                                </div>
                              </>
                            );
                          })()}
                        </div>
                        <div>
                          <Box variant="awsui-key-label">{intl.formatMessage(latencyMessages.slaTarget)}</Box>
                          <div style={{ fontSize: '16px', fontWeight: '600' }}>
                            {shownFigure(results.latencyDistribution.maxAllowed || '')}
                          </div>
                          <div style={{ fontSize: '12px', color: colorTextBodySecondary }}>
                            {intl.formatMessage(latencyMessages.slaHint)}
                          </div>
                        </div>
                      </ColumnLayout>
                    </Box>

                    {/* Performance Alert */}
                    {results.latencyDistribution.exceedsLimit && (
                      <Alert type="warning">
                        <FormattedMessage {...latencyMessages.perfWarning} values={{ strong: strongChunks }} />
                      </Alert>
                    )}

                    {/* Overload State Warning */}
                    {results.latencyDistribution.quotaOverloaded && (
                      <Alert type="error">
                        <FormattedMessage {...latencyMessages.overload} values={{ strong: strongChunks }} />
                        <Box margin={{ top: 'xs' }}>
                          <FormattedMessage {...latencyMessages.overloadNote} values={{ strong: strongChunks }} />
                        </Box>
                        <Box margin={{ top: 'xs' }}>
                          <FormattedMessage {...latencyMessages.overloadAction} values={{ strong: strongChunks }} />
                        </Box>
                      </Alert>
                    )}
                  </Box>
                </SpaceBetween>
              </Container>
            )}
          </>
        )}

        {hasCalculated && (!results || !results.success) && (
          <Alert type="warning">
            <FormattedMessage {...resultMessages.incompleteBanner} values={{ strong: strongChunks }} />
          </Alert>
        )}
      </SpaceBetween>

      {/* Document Picker Modal - styled like Documents List */}
      <DocumentPickerModal
        visible={showDocumentPicker}
        onDismiss={() => {
          setShowDocumentPicker(false);
          setSelectedDocuments([]);
        }}
        recentDocuments={recentDocuments as unknown as React.ComponentProps<typeof DocumentPickerModal>['recentDocuments']}
        selectedDocuments={selectedDocuments as unknown as React.ComponentProps<typeof DocumentPickerModal>['selectedDocuments']}
        setSelectedDocuments={setSelectedDocuments as unknown as React.ComponentProps<typeof DocumentPickerModal>['setSelectedDocuments']}
        onUseSelectedDocuments={populateTokensFromMultipleDocuments}
        samplingNote={samplingNote}
        onUseDocument={populateTokensFromDocument as unknown as React.ComponentProps<typeof DocumentPickerModal>['onUseDocument']}
        configuration={configuration}
        periodsToLoad={periodsToLoad}
        setPeriodsToLoad={handlePeriodChange}
        customDateRange={customDateRange}
        onCustomDateRange={() => setIsDateRangeModalVisible(true)}
        loading={isDocumentsListLoading}
        onRefresh={() => setIsDocumentsListLoading && setIsDocumentsListLoading(true)}
      />

      {/* Date Range Modal for custom time range selection */}
      <DateRangeModal
        visible={isDateRangeModalVisible}
        onDismiss={() => setIsDateRangeModalVisible(false)}
        onApply={handleCustomDateRangeApply}
      />
    </Container>
  );
};

export default CapacityPlanningLayout;
