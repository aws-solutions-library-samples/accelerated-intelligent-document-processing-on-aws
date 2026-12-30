// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/* eslint-disable @typescript-eslint/no-explicit-any */

/**
 * Discovery Job Details Page
 *
 * Displays detailed results for a discovery job (single-doc or multi-doc).
 * Accessed via /documents/discovery/job/:jobId
 */

import React, { useState, useEffect, useCallback } from 'react';
import { colorBackgroundCellShaded } from '@cloudscape-design/design-tokens';
import {
  Button,
  Container,
  Header,
  SpaceBetween,
  StatusIndicator,
  Alert,
  Box,
  ColumnLayout,
  ExpandableSection,
  Badge,
  BreadcrumbGroup,
  Link,
  Spinner,
} from '@cloudscape-design/components';
import SafeMarkdown from '../common/SafeMarkdown';
import { useParams, useNavigate } from 'react-router';
import { generateClient } from '../../api/client-shim';

import { getConfigVersion, listDiscoveryJobs, onDiscoveryJobStatusChange, updateConfiguration } from '../../graphql/generated';
import { applyMultiInstance, parseMultiInstanceHint } from './multiInstanceHint';
import { describeDiscoveryWarning, discoveryWarningMessages, hasSampleInput, parseDiscoveryWarnings } from './discovery-warnings';
import { DISCOVERY_PATH, configurationProfileHref, configurationProfilesHref } from '../../routes/constants';
import useConfigurationVersions from '../../hooks/use-configuration-versions';
import useUserRole from '../../hooks/use-user-role';
import { formatConfigVersionLink } from '../test-studio/utils/configVersionUtils';
import type { ConfigVersion } from '../test-studio/utils/configVersionUtils';
import { useFormatters } from '../../i18n/format';
import { FormattedMessage, createIntl, defineMessages, useIntl, type IntlShape, type MessageTag, type NoMessageValues } from 'react-intl';
import { formatSaid, say, saidOfError, type Said } from './localizedText';
import { describeServerText, UiError } from '../../hooks/utils/graphql-error';
import { PIPELINE_STEP_KEYS, pipelineStepLabel } from './pipelineSteps';

// Words the defaults this file stores, which stay English.
const englishIntl = createIntl({ locale: 'en', defaultLocale: 'en' });

const client = generateClient();

const messages = defineMessages<{
  jobNotFoundNamed: { readonly jobId: string };
  loadFailed: { readonly message: string };
  loading: NoMessageValues;
  breadcrumbDiscovery: NoMessageValues;
  breadcrumbJobDetails: NoMessageValues;
  jobNotFound: NoMessageValues;
  backToDiscovery: NoMessageValues;
  statusCompleted: NoMessageValues;
  statusOptimized: NoMessageValues;
  statusFailed: NoMessageValues;
  statusQueued: NoMessageValues;
  statusPending: NoMessageValues;
  statusInProgress: NoMessageValues;
  breadcrumbPolicy: NoMessageValues;
  breadcrumbMultiDoc: NoMessageValues;
  breadcrumbSingleDoc: NoMessageValues;
  refresh: NoMessageValues;
  title: NoMessageValues;
  labelStatus: NoMessageValues;
  labelSource: NoMessageValues;
  labelDocument: NoMessageValues;
  labelConfigProfile: NoMessageValues;
  labelClustersFound: NoMessageValues;
  labelCreated: NoMessageValues;
  labelDuration: NoMessageValues;
  labelJobId: NoMessageValues;
  sourceDocuments: { readonly count: number };
  sourceDocumentsUnknown: NoMessageValues;
  pageRangeBadge: { readonly range: string };
  errorHeader: NoMessageValues;
  pipelineProgress: NoMessageValues;
  discoveredClasses: NoMessageValues;
  clusterDescription: { readonly clusterId: number; readonly count: number };
  clusterName: { readonly clusterId: number };
  viewInConfiguration: NoMessageValues;
  viewJsonSchema: NoMessageValues;
  discoveredClass: NoMessageValues;
  hintHeader: { readonly count: number; readonly className: string };
  hintEnable: NoMessageValues;
  hintBody: { readonly strong: MessageTag };
  hintAlreadyEnabled: NoMessageValues;
  hintApplied: { readonly className: string; readonly version: string };
  hintOpenInConfiguration: NoMessageValues;
  hintLoadVersionFailed: NoMessageValues;
  hintClassNotFound: { readonly className: string; readonly version: string };
  hintUpdateFailed: NoMessageValues;
  revisionDescription: { readonly className: string };
  optimizationResult: NoMessageValues;
  optimizationCompleted: NoMessageValues;
  optimizationFailed: NoMessageValues;
  qualityReview: NoMessageValues;
  currentStatus: NoMessageValues;
  durationSeconds: { readonly seconds: number };
  durationMinutes: { readonly minutes: number; readonly seconds: number };
}>({
  jobNotFoundNamed: {
    id: 'discovery.job.jobNotFoundNamed',
    defaultMessage: 'Job {jobId} not found',
    description:
      'Error shown on the Discovery job page when the job in the address does not exist. {jobId} is the job identifier, shown as it is.',
  },
  loadFailed: {
    id: 'discovery.job.loadFailed',
    defaultMessage: 'Failed to load job: {message}',
    description: 'Error shown on the Discovery job page when the job cannot be loaded. {message} is the reason, shown as received.',
  },
  loading: {
    id: 'discovery.job.loading',
    defaultMessage: 'Loading job details...',
    description: 'Text under the spinner of the Discovery job page while the job loads.',
  },
  breadcrumbDiscovery: {
    id: 'discovery.job.breadcrumbDiscovery',
    defaultMessage: 'Discovery',
    description: 'First breadcrumb of the Discovery job page: a link back to the Discovery page.',
  },
  breadcrumbJobDetails: {
    id: 'discovery.job.breadcrumbJobDetails',
    defaultMessage: 'Job Details',
    description: 'Last breadcrumb of the Discovery job page when the job could not be shown.',
  },
  jobNotFound: {
    id: 'discovery.job.jobNotFound',
    defaultMessage: 'Job not found',
    description: 'Error shown on the Discovery job page when there is no job to show and no other reason is known.',
  },
  backToDiscovery: {
    id: 'discovery.job.backToDiscovery',
    defaultMessage: 'Back to Discovery',
    description: 'Button of the Discovery job page that goes back to the Discovery page.',
  },
  statusCompleted: {
    id: 'discovery.job.statusCompleted',
    defaultMessage: 'Completed',
    description: 'Status of the discovery job in the Status field of the Discovery job page: the job finished.',
  },
  statusOptimized: {
    id: 'discovery.job.statusOptimized',
    defaultMessage: 'Optimized',
    description:
      'Status of the discovery job in the Status field of the Discovery job page: the blueprint optimization after discovery finished.',
  },
  statusFailed: {
    id: 'discovery.job.statusFailed',
    defaultMessage: 'Failed',
    description: 'Status of the discovery job in the Status field of the Discovery job page: the job or its blueprint optimization failed.',
  },
  statusQueued: {
    id: 'discovery.job.statusQueued',
    defaultMessage: 'Queued',
    description: 'Status of the discovery job in the Status field of the Discovery job page: the job is waiting to start.',
  },
  statusPending: {
    id: 'discovery.job.statusPending',
    defaultMessage: 'Pending',
    description: 'Status of the discovery job in the Status field of the Discovery job page: the job has not started yet.',
  },
  statusInProgress: {
    id: 'discovery.job.statusInProgress',
    defaultMessage: 'In Progress',
    description:
      'Status of the discovery job in the Status field of the Discovery job page when the job runs and has no status message or step to show.',
  },
  breadcrumbPolicy: {
    id: 'discovery.job.breadcrumbPolicy',
    defaultMessage: 'Policy Discovery Job',
    description: 'Last breadcrumb of the Discovery job page for a job made on the Policy Discovery tab.',
  },
  breadcrumbMultiDoc: {
    id: 'discovery.job.breadcrumbMultiDoc',
    defaultMessage: 'Multi-Document Job',
    description: 'Last breadcrumb of the Discovery job page for a job made on the Multiple Documents tab.',
  },
  breadcrumbSingleDoc: {
    id: 'discovery.job.breadcrumbSingleDoc',
    defaultMessage: 'Single Document Job',
    description: 'Last breadcrumb of the Discovery job page for a job made on the Single Document tab.',
  },
  refresh: {
    id: 'discovery.job.refresh',
    defaultMessage: 'Refresh',
    description: 'Button of the Discovery job page that reloads the job.',
  },
  title: {
    id: 'discovery.job.title',
    defaultMessage: 'Discovery Job Details',
    description: 'Heading of the Discovery job page.',
  },
  labelStatus: {
    id: 'discovery.job.labelStatus',
    defaultMessage: 'Status',
    description: 'Label of the status field in the summary of the Discovery job page.',
  },
  labelSource: {
    id: 'discovery.job.labelSource',
    defaultMessage: 'Source',
    description:
      'Label of the field in the summary of the Discovery job page that shows where the documents of a multi-document job come from.',
  },
  labelDocument: {
    id: 'discovery.job.labelDocument',
    defaultMessage: 'Document',
    description: 'Label of the field in the summary of the Discovery job page that shows the document of a single-document job.',
  },
  labelConfigProfile: {
    id: 'discovery.job.labelConfigProfile',
    defaultMessage: 'Config Profile',
    description: 'Label of the field in the summary of the Discovery job page that shows the configuration profile the job saves into.',
  },
  labelClustersFound: {
    id: 'discovery.job.labelClustersFound',
    defaultMessage: 'Clusters Found',
    description:
      'Label of the field in the summary of the Discovery job page that shows how many groups of similar documents a multi-document job found.',
  },
  labelCreated: {
    id: 'discovery.job.labelCreated',
    defaultMessage: 'Created',
    description: 'Label of the field in the summary of the Discovery job page that shows when the job was created.',
  },
  labelDuration: {
    id: 'discovery.job.labelDuration',
    defaultMessage: 'Duration',
    description: 'Label of the field in the summary of the Discovery job page that shows how long the job ran.',
  },
  labelJobId: {
    id: 'discovery.job.labelJobId',
    defaultMessage: 'Job ID',
    description: 'Label of the field in the summary of the Discovery job page that shows the job identifier.',
  },
  sourceDocuments: {
    id: 'discovery.job.sourceDocuments',
    defaultMessage: '{count, plural, one {# document} other {# documents}}',
    description:
      'Source of a multi-document job that has no folder path, in the summary of the Discovery job page. {count} is the number of documents analyzed.',
  },
  sourceDocumentsUnknown: {
    id: 'discovery.job.sourceDocumentsUnknown',
    defaultMessage: '— documents',
    description:
      'Source of a multi-document job that has no folder path and no document count yet, in the summary of the Discovery job page. The dash stands for the unknown number.',
  },
  pageRangeBadge: {
    id: 'discovery.job.pageRangeBadge',
    defaultMessage: 'pp {range}',
    description:
      'Badge after the document name in the summary of the Discovery job page, for a job that covers some pages of a PDF. "pp" abbreviates "pages". {range} is the page range as stored, such as 1-3.',
  },
  errorHeader: {
    id: 'discovery.job.errorHeader',
    defaultMessage: 'Error',
    description: 'Header of the alert on the Discovery job page that shows the error of a failed job.',
  },
  pipelineProgress: {
    id: 'discovery.job.pipelineProgress',
    defaultMessage: 'Pipeline Progress',
    description: 'Heading of the section of the Discovery job page that lists the steps of a running multi-document job.',
  },
  discoveredClasses: {
    id: 'discovery.job.discoveredClasses',
    defaultMessage: 'Discovered Classes',
    description:
      'Heading of the section of the Discovery job page that lists the classes a multi-document job found, followed by their number.',
  },
  clusterDescription: {
    id: 'discovery.job.clusterDescription',
    defaultMessage: 'Cluster {clusterId} — {count, plural, one {# document} other {# documents}}',
    description:
      'Description of one discovered class on the Discovery job page. A cluster is a group of similar documents. {clusterId} is the number of the cluster; {count} is the number of documents in it.',
  },
  clusterName: {
    id: 'discovery.job.clusterName',
    defaultMessage: 'Cluster {clusterId}',
    description:
      'Name of a discovered class on the Discovery job page when the analysis gave it no class name. A cluster is a group of similar documents. {clusterId} is the number of the cluster.',
  },
  viewInConfiguration: {
    id: 'discovery.job.viewInConfiguration',
    defaultMessage: 'View in Configuration →',
    description: 'Link on the Discovery job page that opens the discovered class in the Configuration page. An arrow ends it.',
  },
  viewJsonSchema: {
    id: 'discovery.job.viewJsonSchema',
    defaultMessage: 'View JSON Schema',
    description: 'Header of the collapsed section of a discovered class on the Discovery job page that holds its JSON Schema.',
  },
  discoveredClass: {
    id: 'discovery.job.discoveredClass',
    defaultMessage: 'Discovered Class',
    description: 'Heading of the section of the Discovery job page that shows the class a single-document job found.',
  },
  hintHeader: {
    id: 'discovery.job.hintHeader',
    defaultMessage:
      "{count, plural, one {This sample appears to contain # ''{className}'' record} other {This sample appears to contain # ''{className}'' records}}",
    description:
      'Header of the information alert on the Discovery job page when the sample document held several records of the discovered class. {count} is the number of records found; {className} is the class name, shown as stored and between quotation marks.',
  },
  hintEnable: {
    id: 'discovery.job.hintEnable',
    defaultMessage: 'Enable several records per section',
    description:
      'Button of the information alert on the Discovery job page that turns on the Several records per section setting of the discovered class.',
  },
  hintBody: {
    id: 'discovery.job.hintBody',
    defaultMessage:
      'If sections of this class can hold several records, enable <strong>Records per section → Several</strong> on the class. If instead each record should be its own section, configure section splitting in classification. Discovery only suggests this; it did not change the class.',
    description:
      'Body of the information alert on the Discovery job page when the sample held several records. "Records per section" and "Several" are the name and value of a class setting in the Configuration page; the pair is shown in bold.',
  },
  hintAlreadyEnabled: {
    id: 'discovery.job.hintAlreadyEnabled',
    defaultMessage: 'Several records per section is already enabled on this class',
    description:
      'Status in the information alert on the Discovery job page: the class already has the Several records per section setting.',
  },
  hintApplied: {
    id: 'discovery.job.hintApplied',
    defaultMessage:
      "Enabled on ''{className}'' in version ''{version}''. Existing evaluation baselines for this class need migrating (scripts/migrate_multi_instance_baselines.py).",
    description:
      'Status in the information alert on the Discovery job page after the setting was turned on. {className} is the class name and {version} the configuration profile name, both as stored and between quotation marks. The script path is a file name and stays as it is.',
  },
  hintOpenInConfiguration: {
    id: 'discovery.job.hintOpenInConfiguration',
    defaultMessage: 'Open the class in Configuration to change the setting.',
    description:
      'Text in the information alert on the Discovery job page when the job names no configuration profile, so the setting cannot be changed from here.',
  },
  hintLoadVersionFailed: {
    id: 'discovery.job.hintLoadVersionFailed',
    defaultMessage: 'Could not load the configuration version',
    description:
      'Error shown in the information alert on the Discovery job page when turning on Several records per section fails because the configuration profile cannot be read.',
  },
  hintClassNotFound: {
    id: 'discovery.job.hintClassNotFound',
    defaultMessage: "Class ''{className}'' was not found in version ''{version}''",
    description:
      'Error shown in the information alert on the Discovery job page when the discovered class is not in the configuration profile. {className} is the class name and {version} the configuration profile name, both as stored and between quotation marks.',
  },
  hintUpdateFailed: {
    id: 'discovery.job.hintUpdateFailed',
    defaultMessage: 'Update failed',
    description:
      'Error shown in the information alert on the Discovery job page when saving the Several records per section setting fails and the server gave no reason.',
  },
  revisionDescription: {
    id: 'discovery.job.revisionDescription',
    defaultMessage: "Discovery suggestion: several records per section on ''{className}''",
    description:
      "The description of the configuration revision that 'Enable several records per section' saves. It is stored with the revision in English, whatever the UI language, and shown later as stored. {className} is a document class name, as stored, between quotation marks.",
  },
  optimizationResult: {
    id: 'discovery.job.optimizationResult',
    defaultMessage: 'Optimization Result',
    description: 'Heading of the section of the Discovery job page that shows the result of the blueprint optimization.',
  },
  optimizationCompleted: {
    id: 'discovery.job.optimizationCompleted',
    defaultMessage: 'Blueprint optimization completed',
    description:
      'Text of the Optimization Result section of the Discovery job page when the optimization finished and the job gave no message of its own.',
  },
  optimizationFailed: {
    id: 'discovery.job.optimizationFailed',
    defaultMessage: 'Optimization failed',
    description:
      'Text of the Optimization Result section of the Discovery job page when the optimization failed and the job gave no message of its own.',
  },
  qualityReview: {
    id: 'discovery.job.qualityReview',
    defaultMessage: 'Quality Review Report',
    description: 'Heading of the section of the Discovery job page that shows the quality review of a multi-document job.',
  },
  currentStatus: {
    id: 'discovery.job.currentStatus',
    defaultMessage: 'Current Status',
    description: 'Heading of the section of the Discovery job page that shows the status message of a running job.',
  },
  durationSeconds: {
    id: 'discovery.job.durationSeconds',
    defaultMessage: '{seconds}s',
    description:
      'A duration under one minute in the Duration field of the Discovery job page. {seconds} is the number of seconds; "s" abbreviates seconds.',
  },
  durationMinutes: {
    id: 'discovery.job.durationMinutes',
    defaultMessage: '{minutes}m {seconds}s',
    description:
      'A duration of one minute or more in the Duration field of the Discovery job page. {minutes} and {seconds} are whole numbers; "m" abbreviates minutes and "s" seconds.',
  },
});

const bold = (chunks: React.ReactNode[]): React.JSX.Element => <strong>{chunks}</strong>;

interface DiscoveryJob {
  jobId: string;
  documentKey?: string;
  groundTruthKey?: string;
  version?: string;
  status: string;
  createdAt?: string;
  updatedAt?: string;
  errorMessage?: string;
  discoveredClassName?: string;
  statusMessage?: string;
  pageRange?: string;
  // #765: JSON suggestion when the sample held several records of the class
  multiInstanceHint?: string;
  // Policy Discovery warnings as JSON [{code, rule, text, message}]
  warnings?: string | null;
  jobType?: string;
  currentStep?: string;
  totalDocuments?: number;
  clustersFound?: number;
  discoveredClasses?: string;
  reflectionReport?: string;
}

interface DiscoveredClass {
  cluster_id: number;
  classification: string;
  json_schema: Record<string, unknown>;
  document_count: number;
  sample_doc_ids?: string[];
  error?: string;
}

function parseUtcTimestamp(ts?: string): Date | null {
  if (!ts) return null;
  const hasTimezone = /[Zz]$|[+-]\d{2}:\d{2}$|[+-]\d{4}$|[+-]\d{2}$/.test(ts);
  const normalized = hasTimezone ? ts : `${ts}Z`;
  const d = new Date(normalized);
  return isNaN(d.getTime()) ? null : d;
}

function formatDuration(intl: IntlShape, startStr?: string, endStr?: string): string {
  const start = parseUtcTimestamp(startStr);
  if (!start) return '—';
  const end = endStr ? parseUtcTimestamp(endStr) : new Date();
  if (!end) return '—';
  const diffMs = end.getTime() - start.getTime();
  const secs = Math.max(0, Math.floor(diffMs / 1000));
  if (secs < 60) return intl.formatMessage(messages.durationSeconds, { seconds: secs });
  const mins = Math.floor(secs / 60);
  const remainSecs = secs % 60;
  return intl.formatMessage(messages.durationMinutes, { minutes: mins, seconds: remainSecs });
}

function parseDiscoveredClasses(json?: string): DiscoveredClass[] {
  if (!json) return [];
  try {
    return JSON.parse(json);
  } catch {
    return [];
  }
}

function getStepIndex(status: string): number {
  const idx = PIPELINE_STEP_KEYS.findIndex((key) => key === status);
  return idx >= 0 ? idx : 0;
}

/** Extract the original filename from the document key. */
function getOriginalFileName(documentKey: string | undefined): string {
  if (!documentKey) return '—';
  const fileName = documentKey.split('/').pop() || documentKey;
  const stripped = fileName.replace(/^\d{8}_\d{6}_/, '');
  return stripped || fileName;
}

const DiscoveryJobDetails = (): React.JSX.Element => {
  const { jobId } = useParams<{ jobId: string }>();
  const navigate = useNavigate();
  const { versions } = useConfigurationVersions();
  const { formatDateTime, formatNumber } = useFormatters();
  const intl = useIntl();
  // #765 apply-state hooks live here, above the early returns, so the hook
  // order is identical on every render.
  const [applyState, setApplyState] = useState<'idle' | 'applying' | 'applied' | 'unchanged' | 'error'>('idle');
  const [applyError, setApplyError] = useState<Said | string | null>(null);
  const { canWrite } = useUserRole();
  const [job, setJob] = useState<DiscoveryJob | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<Said | string | null>(null);

  const loadJob = useCallback(async () => {
    if (!jobId) return;
    setLoading(true);
    try {
      const response = await client.graphql({ query: listDiscoveryJobs });
      const allJobs = (response as any)?.data?.listDiscoveryJobs?.DiscoveryJobs || [];
      const found = allJobs.find((j: any) => j.jobId === jobId);
      if (found) {
        setJob(found);
      } else {
        setError(say(messages.jobNotFoundNamed, { jobId }));
      }
    } catch (err: any) {
      console.error('Failed to load job:', err);
      setError(say(messages.loadFailed, { message: saidOfError(err) }));
    } finally {
      setLoading(false);
    }
  }, [jobId]);

  // Load job on mount
  useEffect(() => {
    loadJob();
  }, [loadJob]);

  // Subscribe to updates for active jobs
  useEffect(() => {
    if (!job || ['COMPLETED', 'FAILED', 'OPTIMIZATION_COMPLETED', 'OPTIMIZATION_FAILED'].includes(job.status)) return;

    const observable = client.graphql({
      query: onDiscoveryJobStatusChange,
      variables: { jobId: job.jobId },
    });
    const sub = (observable as any).subscribe({
      next: ({ data }: any) => {
        const update = data?.onDiscoveryJobStatusChange;
        if (update) {
          setJob((prev) => (prev ? { ...prev, ...update } : prev));
        }
      },
      error: (err: any) => console.error('Subscription error:', err),
    });

    return () => sub.unsubscribe();
  }, [job?.jobId, job?.status]);

  // Auto-refresh for active jobs
  useEffect(() => {
    if (!job || ['COMPLETED', 'FAILED', 'OPTIMIZATION_COMPLETED', 'OPTIMIZATION_FAILED'].includes(job.status)) return;
    const timer = setInterval(loadJob, 10000);
    return () => clearInterval(timer);
  }, [job?.status, loadJob]);

  if (loading) {
    return (
      <Box textAlign="center" padding="xxl">
        <Spinner size="large" />
        <Box margin={{ top: 's' }}>
          <FormattedMessage {...messages.loading} />
        </Box>
      </Box>
    );
  }

  if (error || !job) {
    return (
      <SpaceBetween size="l">
        <BreadcrumbGroup
          items={[
            { text: intl.formatMessage(messages.breadcrumbDiscovery), href: `#${DISCOVERY_PATH}` },
            { text: intl.formatMessage(messages.breadcrumbJobDetails), href: '#' },
          ]}
        />
        <Alert type="error">{error ? formatSaid(intl, error) : intl.formatMessage(messages.jobNotFound)}</Alert>
        <Button onClick={() => navigate(DISCOVERY_PATH)}>
          <FormattedMessage {...messages.backToDiscovery} />
        </Button>
      </SpaceBetween>
    );
  }

  const isMultiDoc = job.jobType === 'multi-document';
  const isPolicyJob =
    job.jobType === 'rules' || (typeof job.discoveredClassName === 'string' && job.discoveredClassName.startsWith('policy_rules'));
  const isTerminal = ['COMPLETED', 'FAILED', 'OPTIMIZATION_COMPLETED', 'OPTIMIZATION_FAILED'].includes(job.status);
  const createdAt = parseUtcTimestamp(job.createdAt);
  const classes = isMultiDoc ? parseDiscoveredClasses(job.discoveredClasses) : [];

  const getStatusIndicator = () => {
    switch (job.status) {
      case 'COMPLETED':
        return <StatusIndicator type="success">{intl.formatMessage(messages.statusCompleted)}</StatusIndicator>;
      case 'OPTIMIZATION_COMPLETED':
        return <StatusIndicator type="success">{intl.formatMessage(messages.statusOptimized)}</StatusIndicator>;
      case 'FAILED':
      case 'OPTIMIZATION_FAILED':
        return <StatusIndicator type="error">{intl.formatMessage(messages.statusFailed)}</StatusIndicator>;
      case 'PENDING':
      case 'QUEUED':
        return (
          <StatusIndicator type="pending">
            {job.status === 'QUEUED' ? intl.formatMessage(messages.statusQueued) : intl.formatMessage(messages.statusPending)}
          </StatusIndicator>
        );
      default:
        return (
          <StatusIndicator type="in-progress">
            {(job.statusMessage && describeServerText(job.statusMessage, intl)) ||
              pipelineStepLabel(intl, job.currentStep) ||
              job.currentStep ||
              intl.formatMessage(messages.statusInProgress)}
          </StatusIndicator>
        );
    }
  };

  /**
   * Build a link to the config editor for a given class.
   * Rules-discovery classes (whose name starts with "policy_rules") are saved
   * into `policy_classes`, which is rendered by the Policy Schema tab.
   * Regular discovery classes go to the Document Schema tab.
   */
  // #765: one-click apply of the multi-instance suggestion. Reads the job's
  // configuration version, flags the class, writes the full classes list back
  // (updateConfiguration replaces lists wholesale), and reports what changed.
  const multiInstanceHint = parseMultiInstanceHint(job.multiInstanceHint);
  const discoveryWarnings = parseDiscoveryWarnings(job.warnings);
  const applyMultiInstanceHint = async (): Promise<void> => {
    if (!multiInstanceHint || !job.version) return;
    setApplyState('applying');
    setApplyError(null);
    try {
      const res = await client.graphql({ query: getConfigVersion, variables: { versionName: job.version } });
      const cfg = (res as any)?.data?.getConfigVersion;
      if (!cfg?.success) throw cfg?.error?.message ? new Error(cfg.error.message) : new UiError(messages.hintLoadVersionFailed);
      const custom = typeof cfg.Custom === 'string' ? JSON.parse(cfg.Custom) : cfg.Custom || {};
      const currentClasses = Array.isArray(custom.classes) ? custom.classes : [];
      const { classes: next, found, changed } = applyMultiInstance(currentClasses, multiInstanceHint.class_name);
      if (!found) throw new UiError(messages.hintClassNotFound, { className: multiInstanceHint.class_name, version: job.version });
      if (!changed) {
        setApplyState('unchanged');
        return;
      }
      const upd = await client.graphql({
        query: updateConfiguration,
        variables: {
          versionName: job.version,
          customConfig: JSON.stringify({ classes: next }),
          // Stored with the revision and read by every user, so in English whatever the UI language.
          description: englishIntl.formatMessage(messages.revisionDescription, { className: multiInstanceHint.class_name }),
        },
      });
      const out = (upd as any)?.data?.updateConfiguration;
      if (!out?.success) throw out?.error?.message ? new Error(out.error.message) : new UiError(messages.hintUpdateFailed);
      setApplyState('applied');
    } catch (e) {
      setApplyState('error');
      setApplyError(saidOfError(e));
    }
  };

  const getConfigLink = (className: string): string => {
    const query = { tab: isPolicyJob ? 'rule-schema' : 'extraction-schema', highlight: className };
    // With no profile named, the profile list opens the active profile on that tab.
    return job.version ? configurationProfileHref(job.version, query) : configurationProfilesHref(query);
  };

  return (
    <SpaceBetween size="l">
      {/* Breadcrumbs */}
      <BreadcrumbGroup
        items={[
          { text: intl.formatMessage(messages.breadcrumbDiscovery), href: `#${DISCOVERY_PATH}` },
          {
            text: isPolicyJob
              ? intl.formatMessage(messages.breadcrumbPolicy)
              : isMultiDoc
                ? intl.formatMessage(messages.breadcrumbMultiDoc)
                : intl.formatMessage(messages.breadcrumbSingleDoc),
            href: '#',
          },
        ]}
      />

      {/* Job Summary Header */}
      <Container
        header={
          <Header
            variant="h1"
            actions={
              <SpaceBetween direction="horizontal" size="xs">
                <Button iconName="refresh" onClick={loadJob}>
                  <FormattedMessage {...messages.refresh} />
                </Button>
                <Button onClick={() => navigate(DISCOVERY_PATH)}>
                  <FormattedMessage {...messages.backToDiscovery} />
                </Button>
              </SpaceBetween>
            }
          >
            <FormattedMessage {...messages.title} />
          </Header>
        }
      >
        <ColumnLayout columns={isMultiDoc ? 4 : 3} variant="text-grid">
          <div>
            <Box variant="awsui-key-label">
              <FormattedMessage {...messages.labelStatus} />
            </Box>
            <Box>{getStatusIndicator()}</Box>
          </div>
          <div>
            <Box variant="awsui-key-label">
              {isMultiDoc ? intl.formatMessage(messages.labelSource) : intl.formatMessage(messages.labelDocument)}
            </Box>
            <Box>
              {isMultiDoc
                ? job.documentKey ||
                  (job.totalDocuments != null
                    ? intl.formatMessage(messages.sourceDocuments, { count: job.totalDocuments })
                    : intl.formatMessage(messages.sourceDocumentsUnknown))
                : getOriginalFileName(job.documentKey)}
              {job.pageRange && (
                <Box margin={{ left: 'xs' }} display="inline-block">
                  <Badge color="blue">{intl.formatMessage(messages.pageRangeBadge, { range: job.pageRange })}</Badge>
                </Box>
              )}
            </Box>
          </div>
          <div>
            <Box variant="awsui-key-label">
              <FormattedMessage {...messages.labelConfigProfile} />
            </Box>
            <Box>{formatConfigVersionLink(job.version, versions as unknown as ConfigVersion[])}</Box>
          </div>
          {isMultiDoc && (
            <div>
              <Box variant="awsui-key-label">
                <FormattedMessage {...messages.labelClustersFound} />
              </Box>
              <Box>{job.clustersFound != null ? formatNumber(job.clustersFound) : '—'}</Box>
            </div>
          )}
        </ColumnLayout>

        <Box margin={{ top: 'm' }}>
          <ColumnLayout columns={3} variant="text-grid">
            <div>
              <Box variant="awsui-key-label">
                <FormattedMessage {...messages.labelCreated} />
              </Box>
              <Box>
                {createdAt
                  ? formatDateTime(createdAt, {
                      month: 'short',
                      day: 'numeric',
                      hour: '2-digit',
                      minute: '2-digit',
                      second: '2-digit',
                    })
                  : '—'}
              </Box>
            </div>
            <div>
              <Box variant="awsui-key-label">
                <FormattedMessage {...messages.labelDuration} />
              </Box>
              <Box>{formatDuration(intl, job.createdAt, isTerminal ? job.updatedAt : undefined)}</Box>
            </div>
            <div>
              <Box variant="awsui-key-label">
                <FormattedMessage {...messages.labelJobId} />
              </Box>
              <Box fontSize="body-s" color="text-body-secondary">
                {job.jobId}
              </Box>
            </div>
          </ColumnLayout>
        </Box>
      </Container>

      {/* Error Alert */}
      {job.errorMessage && (
        <Alert type="error" header={intl.formatMessage(messages.errorHeader)}>
          {describeServerText(job.errorMessage, intl)}
        </Alert>
      )}

      {/* Multi-doc: Pipeline Progress */}
      {isMultiDoc && !isTerminal && (
        <Container
          header={
            <Header variant="h2">
              <FormattedMessage {...messages.pipelineProgress} />
            </Header>
          }
        >
          <Box padding={{ top: 'xs' }}>
            <SpaceBetween size="xxs" direction="horizontal">
              {PIPELINE_STEP_KEYS.map((stepKey, idx) => {
                const currentIdx = getStepIndex(job.currentStep || job.status);
                const isFailed = job.status === 'FAILED';
                let type: 'success' | 'error' | 'in-progress' | 'pending' = 'pending';
                if (isFailed && idx === currentIdx) type = 'error';
                else if (idx < currentIdx) type = 'success';
                else if (idx === currentIdx) type = job.status === 'COMPLETED' ? 'success' : 'in-progress';

                return (
                  <Box key={stepKey} textAlign="center" display="inline-block" margin={{ right: 'l' }}>
                    <StatusIndicator type={type}>{pipelineStepLabel(intl, stepKey)}</StatusIndicator>
                  </Box>
                );
              })}
            </SpaceBetween>
          </Box>
        </Container>
      )}

      {/* Discovered Classes */}
      {isMultiDoc && classes.length > 0 && (
        <Container
          header={
            <Header variant="h2" counter={`(${formatNumber(classes.length)})`}>
              <FormattedMessage {...messages.discoveredClasses} />
            </Header>
          }
        >
          <SpaceBetween size="m">
            {classes.map((dc) => (
              <Container
                key={dc.cluster_id}
                header={
                  <Header
                    variant="h3"
                    description={intl.formatMessage(messages.clusterDescription, { clusterId: dc.cluster_id, count: dc.document_count })}
                    actions={
                      !dc.error ? (
                        <Link href={getConfigLink(dc.classification)} external={false}>
                          <FormattedMessage {...messages.viewInConfiguration} />
                        </Link>
                      ) : undefined
                    }
                  >
                    <SpaceBetween direction="horizontal" size="xs" alignItems="center">
                      {dc.error ? (
                        <StatusIndicator type="error">
                          {dc.classification || intl.formatMessage(messages.clusterName, { clusterId: dc.cluster_id })}
                        </StatusIndicator>
                      ) : (
                        <StatusIndicator type="success">
                          {dc.classification || intl.formatMessage(messages.clusterName, { clusterId: dc.cluster_id })}
                        </StatusIndicator>
                      )}
                    </SpaceBetween>
                  </Header>
                }
              >
                {dc.error ? (
                  <Alert type="error">{describeServerText(dc.error, intl)}</Alert>
                ) : (
                  <ExpandableSection headerText={intl.formatMessage(messages.viewJsonSchema)} variant="footer" defaultExpanded={false}>
                    <Box>
                      <pre
                        style={{
                          fontSize: '12px',
                          maxHeight: '400px',
                          overflow: 'auto',
                          background: colorBackgroundCellShaded,
                          padding: '12px',
                          borderRadius: '4px',
                        }}
                      >
                        {JSON.stringify(dc.json_schema, null, 2)}
                      </pre>
                    </Box>
                  </ExpandableSection>
                )}
              </Container>
            ))}
          </SpaceBetween>
        </Container>
      )}

      {/* Single-doc: Discovered Class */}
      {!isMultiDoc && (job.status === 'COMPLETED' || job.status.startsWith('OPTIMIZATION_')) && job.discoveredClassName && (
        <Container
          header={
            <Header
              variant="h2"
              actions={
                <Link href={getConfigLink(job.discoveredClassName)} external={false}>
                  <FormattedMessage {...messages.viewInConfiguration} />
                </Link>
              }
            >
              <FormattedMessage {...messages.discoveredClass} />
            </Header>
          }
        >
          <SpaceBetween size="s">
            <Box>
              <Badge color="green">{job.discoveredClassName}</Badge>
            </Box>
            {job.statusMessage && (
              <Box fontSize="body-s" color="text-body-secondary">
                {describeServerText(job.statusMessage, intl)}
              </Box>
            )}
            {discoveryWarnings.length > 0 && (
              <Alert
                type="warning"
                header={intl.formatMessage(
                  hasSampleInput(discoveryWarnings) ? discoveryWarningMessages.sampleHeader : discoveryWarningMessages.rulesHeader,
                )}
              >
                <ul>
                  {discoveryWarnings.map((warning) => (
                    <li key={`${warning.code}-${warning.message}`}>{describeDiscoveryWarning(warning, intl)}</li>
                  ))}
                </ul>
              </Alert>
            )}
            {multiInstanceHint && (
              <Alert
                type="info"
                header={intl.formatMessage(messages.hintHeader, {
                  count: multiInstanceHint.instance_count,
                  className: multiInstanceHint.class_name,
                })}
                action={
                  canWrite &&
                  !multiInstanceHint.already_multi_instance &&
                  applyState !== 'applied' &&
                  applyState !== 'unchanged' &&
                  job.version ? (
                    <Button onClick={applyMultiInstanceHint} loading={applyState === 'applying'}>
                      <FormattedMessage {...messages.hintEnable} />
                    </Button>
                  ) : undefined
                }
              >
                <SpaceBetween size="xs">
                  <Box>
                    <FormattedMessage {...messages.hintBody} values={{ strong: bold }} />
                  </Box>
                  {(multiInstanceHint.already_multi_instance || applyState === 'unchanged') && (
                    <StatusIndicator type="success">{intl.formatMessage(messages.hintAlreadyEnabled)}</StatusIndicator>
                  )}
                  {applyState === 'applied' && (
                    <StatusIndicator type="success">
                      {intl.formatMessage(messages.hintApplied, { className: multiInstanceHint.class_name, version: job.version ?? '' })}
                    </StatusIndicator>
                  )}
                  {applyState === 'error' && (
                    <StatusIndicator type="error">{applyError ? formatSaid(intl, applyError) : null}</StatusIndicator>
                  )}
                  {!job.version && (
                    <Box fontSize="body-s" color="text-body-secondary">
                      <FormattedMessage {...messages.hintOpenInConfiguration} />
                    </Box>
                  )}
                </SpaceBetween>
              </Alert>
            )}
          </SpaceBetween>
        </Container>
      )}

      {/* Single-doc: Optimization result */}
      {!isMultiDoc && (job.status === 'OPTIMIZATION_COMPLETED' || job.status === 'OPTIMIZATION_FAILED') && (
        <Container
          header={
            <Header variant="h2">
              <FormattedMessage {...messages.optimizationResult} />
            </Header>
          }
        >
          <SpaceBetween size="s">
            {job.discoveredClassName && <Badge color="green">{job.discoveredClassName}</Badge>}
            <Box fontSize="body-s" color="text-body-secondary">
              {(job.statusMessage && describeServerText(job.statusMessage, intl)) ||
                (job.status === 'OPTIMIZATION_COMPLETED'
                  ? intl.formatMessage(messages.optimizationCompleted)
                  : intl.formatMessage(messages.optimizationFailed))}
            </Box>
          </SpaceBetween>
        </Container>
      )}

      {/* Multi-doc: Quality Review Report */}
      {isMultiDoc && job.reflectionReport && (
        <Container
          header={
            <Header variant="h2">
              <FormattedMessage {...messages.qualityReview} />
            </Header>
          }
        >
          <div style={{ maxHeight: '600px', overflow: 'auto', padding: '16px' }}>
            <SafeMarkdown rawHtml={false}>{job.reflectionReport}</SafeMarkdown>
          </div>
        </Container>
      )}

      {/* In-progress status message */}
      {!isTerminal && job.statusMessage && (
        <Container
          header={
            <Header variant="h2">
              <FormattedMessage {...messages.currentStatus} />
            </Header>
          }
        >
          <StatusIndicator type="in-progress">{describeServerText(job.statusMessage, intl)}</StatusIndicator>
        </Container>
      )}
    </SpaceBetween>
  );
};

export default DiscoveryJobDetails;
