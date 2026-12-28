// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import React, { useState, useEffect } from 'react';
import { generateClient } from '../../api/client-shim';
import { ConsoleLogger } from 'aws-amplify/utils';
import { Modal, Box, SpaceBetween, Button, Spinner, Alert, Header } from '@cloudscape-design/components';
import {
  defineMessages,
  FormattedMessage,
  useIntl,
  type IntlShape,
  type MessageTag,
  type NoMessageValues,
  type TypedMessageDescriptor,
} from 'react-intl';

import { submitAgentQuery, getAgentJobStatus, listAvailableAgents } from '../../graphql/generated';
import AgentResultDisplay from '../document-agents-layout/AgentResultDisplay';
import AgentMessagesDisplay from '../document-agents-layout/AgentMessagesDisplay';
import './TroubleshootModal.css';
import useDeploymentContext from '../../hooks/use-deployment-context';
import { buildBugReportUrl, buildFullDetailsText, feedbackNotes, type DocumentContext } from '../../utils/github-feedback';
import { extractFindingsText } from './troubleshootFindings';
import { describeServerText, UiError } from '../../hooks/utils/graphql-error';
import { getErrorMessage } from '../../utils/errorUtils';

interface DocumentItem {
  objectKey: string;
  objectStatus?: string;
  [key: string]: unknown;
}

/**
 * The job's error: the server's or a thrown error's own text, kept as it arrives, or one of the
 * dialog's messages or an error the UI raised (UiError), worded at render so it follows a language
 * switch. The minimized chip keeps the job running while the language menu stays usable.
 */
export type TroubleshootError =
  | string
  | UiError
  | { message: TypedMessageDescriptor<NoMessageValues> }
  // Any other thrown value (an Error, an Amplify { errors: [...] } rejection), kept whole and worded at render.
  | Error
  | { errors?: { message?: string }[]; message?: string };

interface ExistingJob {
  jobId: string;
  status: string;
  result?: string | Record<string, unknown>;
  agentMessages?: unknown[] | Record<string, unknown>;
  error?: TroubleshootError;
  timestamp?: number;
  documentKey?: string;
}

interface AgentInfo {
  agent_id: string;
  [key: string]: unknown;
}

interface TroubleshootModalProps {
  visible: boolean;
  onDismiss: () => void;
  documentItem?: DocumentItem | null;
  existingJob?: ExistingJob | null;
  onJobUpdate?:
    | ((jobData: {
        jobId: string;
        status: string | null;
        result: string | Record<string, unknown> | null;
        agentMessages: unknown;
        error: TroubleshootError | null;
        timestamp: number;
        documentKey: string | undefined;
      }) => void)
    | null;
}

interface Subscription {
  unsubscribe: () => void;
}

const client = generateClient();
const logger = new ConsoleLogger('TroubleshootModal');

const messages = defineMessages<{
  submitFailed: NoMessageValues;
  agentUnavailable: { readonly agents: string };
  noJob: NoMessageValues;
  jobFailed: NoMessageValues;
  restoreAriaLabel: NoMessageValues;
  running: NoMessageValues;
  ready: NoMessageValues;
  title: NoMessageValues;
  copied: NoMessageValues;
  copy: NoMessageValues;
  report: NoMessageValues;
  runAgain: NoMessageValues;
  minimize: NoMessageValues;
  close: NoMessageValues;
  analyzing: { readonly objectKey: string | undefined; readonly strong: MessageTag };
  analyzingFailure: NoMessageValues;
  status: { readonly status: string };
  queryShown: { readonly document: string };
}>({
  submitFailed: {
    id: 'documents.troubleshoot.submitFailed',
    defaultMessage: 'Failed to submit troubleshoot query',
    description: 'Error in the Troubleshoot dialog when the troubleshooting request could not be sent and gave no reason.',
  },
  agentUnavailable: {
    id: 'documents.troubleshoot.agentUnavailable',
    defaultMessage: 'Error-Analyzer-Agent agent is not available. Available agents: {agents}',
    description:
      'Error in the Troubleshoot dialog when the deployment has no Error Analyzer agent, which does the troubleshooting. Error-Analyzer-Agent is the id of that agent; keep it as it is. {agents} is the comma-separated list of the ids of the agents the deployment has, shown as they are.',
  },
  noJob: {
    id: 'documents.troubleshoot.noJob',
    defaultMessage: 'Failed to create troubleshoot job',
    description:
      'Error in the Troubleshoot dialog when the server accepted the request but started no troubleshooting job and gave no reason.',
  },
  jobFailed: {
    id: 'documents.troubleshoot.jobFailed',
    defaultMessage: 'Job processing failed',
    description: 'Error in the Troubleshoot dialog when the troubleshooting job failed and gave no reason.',
  },
  restoreAriaLabel: {
    id: 'documents.troubleshoot.restoreAriaLabel',
    defaultMessage: 'Restore Troubleshoot window',
    description: 'Screen-reader label of the chip that reopens the minimized Troubleshoot dialog.',
  },
  running: {
    id: 'documents.troubleshoot.running',
    defaultMessage: 'Troubleshooting…',
    description: 'Text of the minimized Troubleshoot chip while the analysis runs.',
  },
  ready: {
    id: 'documents.troubleshoot.ready',
    defaultMessage: 'Troubleshoot results ready',
    description: 'Text of the minimized Troubleshoot chip once the analysis has finished.',
  },
  title: {
    id: 'documents.troubleshoot.title',
    defaultMessage: 'Troubleshoot Document',
    description: 'Title of the Troubleshoot dialog, which asks an agent why a document failed.',
  },
  copied: {
    id: 'documents.troubleshoot.copied',
    defaultMessage: 'Copied',
    description: 'Copy full details button of the Troubleshoot dialog, just after copying.',
  },
  copy: {
    id: 'documents.troubleshoot.copy',
    defaultMessage: 'Copy full details',
    description: 'Button of the Troubleshoot dialog that copies the findings and deployment details.',
  },
  report: {
    id: 'documents.troubleshoot.report',
    defaultMessage: 'Report this issue on GitHub',
    description: 'Button of the Troubleshoot dialog that opens a prefilled GitHub issue.',
  },
  runAgain: {
    id: 'documents.troubleshoot.runAgain',
    defaultMessage: 'Run again',
    description: 'Button of the Troubleshoot dialog that starts a new analysis.',
  },
  minimize: {
    id: 'documents.troubleshoot.minimize',
    defaultMessage: 'Minimize',
    description: 'Button of the Troubleshoot dialog that collapses it to a chip while the analysis runs.',
  },
  close: {
    id: 'documents.troubleshoot.close',
    defaultMessage: 'Close',
    description: 'Button that closes the Troubleshoot dialog.',
  },
  analyzing: {
    id: 'documents.troubleshoot.analyzing',
    defaultMessage: 'Analyzing document: <strong>{objectKey}</strong>',
    description: 'Notice at the top of the Troubleshoot dialog. {objectKey} is the document key, shown as is.',
  },
  analyzingFailure: {
    id: 'documents.troubleshoot.analyzingFailure',
    defaultMessage: 'Analyzing document failure...',
    description: 'Shown under the spinner while the troubleshooting request is being sent.',
  },
  status: {
    id: 'documents.troubleshoot.status',
    defaultMessage: 'Status: {status}',
    description:
      'Status of the troubleshooting job. {status} is the job status, as its own label (PENDING, PROCESSING, COMPLETED, FAILED) or as stored for a status without a label.',
  },
  queryShown: {
    id: 'documents.troubleshoot.queryShown',
    defaultMessage: 'Troubleshoot {document} for failures or performance issues.',
    description:
      'Heading of the Troubleshoot results, after "Results for:". It is the request sent to the analysis agent, which is always in English, shown here in the UI language. {document} is the document key, shown as is.',
  },
});

/**
 * The job status as its label. English is the stored value, so the English screen is unchanged. The
 * agents page words the same statuses as sentences (agents.jobStatus.*), which would change the English
 * here, so these are their own labels. A status this map does not know is shown as stored.
 */
const jobStatusMessages = defineMessages<Record<string, NoMessageValues>>({
  PENDING: {
    id: 'documents.troubleshoot.jobStatus.pending',
    defaultMessage: 'PENDING',
    description:
      'Status of the troubleshooting job as stored, after "Status:" in the Troubleshoot dialog. English shows the stored value; a translation spells it out as a short readable label. PENDING: the job exists and has not started yet.',
  },
  PROCESSING: {
    id: 'documents.troubleshoot.jobStatus.processing',
    defaultMessage: 'PROCESSING',
    description:
      'Status of the troubleshooting job as stored, after "Status:" in the Troubleshoot dialog. English shows the stored value; a translation spells it out as a short readable label. PROCESSING: the agent is analyzing the document.',
  },
  COMPLETED: {
    id: 'documents.troubleshoot.jobStatus.completed',
    defaultMessage: 'COMPLETED',
    description:
      'Status of the troubleshooting job as stored, after "Status:" in the Troubleshoot dialog. English shows the stored value; a translation spells it out as a short readable label. COMPLETED: the agent finished its analysis.',
  },
  FAILED: {
    id: 'documents.troubleshoot.jobStatus.failed',
    defaultMessage: 'FAILED',
    description:
      'Status of the troubleshooting job as stored, after "Status:" in the Troubleshoot dialog. English shows the stored value; a translation spells it out as a short readable label. FAILED: the job failed.',
  },
});

const jobStatusLabel = (status: string, intl: IntlShape): string =>
  Object.hasOwn(jobStatusMessages, status) ? intl.formatMessage(jobStatusMessages[status]) : status;

/** Renders a `<strong>...</strong>` element value: the document key. */
const strong = (chunks: React.ReactNode[]): React.JSX.Element => <strong>{chunks}</strong>;

/** The job's error in the UI language. */
const isDescriptorError = (error: TroubleshootError): error is { message: TypedMessageDescriptor<NoMessageValues> } => {
  const message = (error as { message?: unknown }).message;
  return !(error instanceof Error) && typeof message === 'object' && message !== null;
};

const errorText = (error: TroubleshootError | null, intl: IntlShape): string | null => {
  if (error === null) return null;
  // The job's own error is the server's text: its codes are worded.
  if (typeof error === 'string') return describeServerText(error, intl);
  if (error instanceof UiError) return error.wordedWith(intl);
  return isDescriptorError(error) ? intl.formatMessage(error.message) : getErrorMessage(error, intl);
};

/** The same error in English, for the GitHub issue, whose form is English for the maintainers. Server text is as sent. */
const errorTextInEnglish = (error: TroubleshootError | null): string | null => {
  if (error === null || typeof error === 'string') return error;
  if (error instanceof UiError) return error.message;
  return isDescriptorError(error) ? String(error.message.defaultMessage) : getErrorMessage(error);
};

const TroubleshootModal = ({
  visible,
  onDismiss,
  documentItem = null,
  existingJob = null,
  onJobUpdate = null,
}: TroubleshootModalProps): React.JSX.Element => {
  const [jobId, setJobId] = useState<string | null>(null);
  const [jobStatus, setJobStatus] = useState<string | null>(null);
  const [jobResult, setJobResult] = useState<string | Record<string, unknown> | null>(null);
  const [agentMessages, setAgentMessages] = useState<unknown>(null);
  const [error, setError] = useState<TroubleshootError | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [subscription, setSubscription] = useState<Subscription | null>(null);
  const [_availableAgents, setAvailableAgents] = useState<AgentInfo[]>([]);
  const [copied, setCopied] = useState(false);
  // When minimized the modal collapses to a small restore chip so the
  // analysis keeps running (and polling continues) instead of being torn down.
  const [minimized, setMinimized] = useState(false);

  const intl = useIntl();
  const deploymentContext = useDeploymentContext();

  // English on purpose (README "Text the UI sends to an agent"): the request the error-analyzer agent reads. The results panel echoes
  // the same sentence after "Results for:" in the UI language (`queryShown`); it stays counted by the string-debt gate.
  const query = `Troubleshoot ${documentItem?.objectKey} for failures or performance issues.`;

  // A terminal (COMPLETED/FAILED) job with either findings or an error is worth
  // reporting. Build the document context once so the "Report this issue"
  // button and "Copy full details" share the same data.
  const isTerminal = jobStatus === 'COMPLETED' || jobStatus === 'FAILED';
  const findings = extractFindingsText(jobResult);
  const shownError = errorText(error, intl);
  const canReport = isTerminal && (Boolean(findings) || Boolean(error));

  const docContext: DocumentContext = {
    objectKey: documentItem?.objectKey,
    objectStatus: documentItem?.objectStatus,
    configVersion: documentItem?.configVersion as string | undefined,
    executionArn: documentItem?.executionArn as string | undefined,
    jobError: errorTextInEnglish(error) ?? undefined,
    findings: findings || undefined,
  };

  const reportIssueUrl = buildBugReportUrl(deploymentContext, docContext, undefined, feedbackNotes(intl));

  const handleCopyFullDetails = async (): Promise<void> => {
    const text = buildFullDetailsText(deploymentContext, docContext, feedbackNotes(intl));
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      // Fallback for older browsers / insecure contexts.
      const textarea = document.createElement('textarea');
      textarea.value = text;
      textarea.style.position = 'fixed';
      textarea.style.opacity = '0';
      document.body.appendChild(textarea);
      textarea.select();
      try {
        document.execCommand('copy');
      } catch (err) {
        logger.error('Failed to copy troubleshoot details:', err);
      }
      document.body.removeChild(textarea);
    }
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  // AppSync subscriptions were removed; agent job completion is detected by the
  // interval polling effect below (polls getAgentJobStatus until terminal). This
  // is a no-op retained so existing call sites stay unchanged.
  const subscribeToJobCompletion = (id: string): Subscription | null => {
    logger.debug('Job completion tracked via polling for job ID:', id);
    return null;
  };

  const checkAvailableAgents = async (): Promise<AgentInfo[]> => {
    try {
      const response = await client.graphql({ query: listAvailableAgents });
      const agents = (response.data?.listAvailableAgents || []) as AgentInfo[];
      setAvailableAgents(agents);
      logger.debug('Available agents:', agents);
      return agents;
    } catch (err) {
      logger.error('Error fetching available agents:', err);
      return [];
    }
  };

  const submitTroubleshootQuery = async (): Promise<void> => {
    try {
      setIsSubmitting(true);
      setJobResult(null);
      setAgentMessages(null);
      setError(null);

      if (subscription) {
        subscription.unsubscribe();
      }

      // Check if Error-Analyzer-Agent agent exists
      const agents = await checkAvailableAgents();
      const errorAnalyzer = agents.find((agent) => agent.agent_id === 'Error-Analyzer-Agent');

      if (!errorAnalyzer) {
        throw new UiError(messages.agentUnavailable, { agents: agents.map((a) => a.agent_id).join(', ') });
      }

      logger.debug('Submitting troubleshoot query for document:', documentItem?.objectKey);
      logger.debug('Query:', query);
      logger.debug('Agent IDs:', ['Error-Analyzer-Agent']);

      const response = await client.graphql({
        query: submitAgentQuery,
        variables: {
          query,
          agentIds: ['Error-Analyzer-Agent'],
          // The UI's language: the analysis is written in it. The processor uses
          // it only when it is one of the translated UI languages.
          locale: intl.locale,
        },
      });

      logger.debug('Submit response:', response);

      const job = response.data?.submitAgentQuery;
      logger.debug('Job created:', job);

      if (!job) {
        throw new UiError(messages.noJob);
      }

      setJobId(job.jobId);
      setJobStatus(job.status);

      subscribeToJobCompletion(job.jobId);
    } catch (err) {
      logger.error('Error submitting troubleshoot query:', err);
      setError(getErrorMessage(err) ? (err as TroubleshootError) : { message: messages.submitFailed });
      setJobStatus('FAILED');
    } finally {
      setIsSubmitting(false);
    }
  };

  // On open: resume a job still running, show the last result of one that finished
  // (each run is a paid agent job, so a new one starts only on Run again), or start one.
  useEffect(() => {
    if (visible) {
      setMinimized(false); // always reopen expanded
      if (existingJob && ['PENDING', 'PROCESSING', 'COMPLETED', 'FAILED'].includes(existingJob.status)) {
        logger.info('Reopening troubleshoot job:', existingJob.jobId, existingJob.status);
        setJobId(existingJob.jobId);
        setJobStatus(existingJob.status);
        setJobResult(existingJob.result ?? null);
        setAgentMessages(existingJob.agentMessages);
        setError(existingJob.error ?? null);
        subscribeToJobCompletion(existingJob.jobId);
      } else {
        logger.info('Starting new troubleshoot job for document:', documentItem?.objectKey);
        submitTroubleshootQuery();
      }
    }
  }, [visible]);

  // Poll for job status as fallback
  useEffect(() => {
    let intervalId: ReturnType<typeof setInterval> | undefined;

    if (jobId && jobStatus && (jobStatus === 'PENDING' || jobStatus === 'PROCESSING')) {
      intervalId = setInterval(async () => {
        try {
          logger.debug('Polling job status for job ID:', jobId);
          const response = await client.graphql({
            query: getAgentJobStatus,
            variables: { jobId },
          });

          const job = response.data?.getAgentJobStatus;
          logger.debug('Polled job status:', job);

          if (job) {
            setAgentMessages(job.agent_messages);

            if (job.status !== jobStatus) {
              setJobStatus(job.status);

              if (job.status === 'COMPLETED') {
                setJobResult(job.result ?? null);
                clearInterval(intervalId);
              } else if (job.status === 'FAILED') {
                setError(job.error ?? { message: messages.jobFailed });
                clearInterval(intervalId);
              }
            }
          }
        } catch (err) {
          logger.error('Error polling job status:', err);
        }
      }, 2000); // Poll every 2 seconds
    }

    return () => {
      if (intervalId) {
        clearInterval(intervalId);
      }
    };
  }, [jobId, jobStatus]);

  // Cleanup subscription on unmount
  useEffect(() => {
    return () => {
      if (subscription) {
        subscription.unsubscribe();
      }
    };
  }, [subscription]);

  // Update parent component when job state changes
  useEffect(() => {
    if (jobId && onJobUpdate) {
      onJobUpdate({
        jobId,
        status: jobStatus,
        result: jobResult,
        agentMessages,
        error,
        timestamp: Date.now(),
        documentKey: documentItem?.objectKey,
      });
    }
  }, [jobId, jobStatus, jobResult, agentMessages, error]);

  // Clean up subscription when modal closes (but preserve job state)
  useEffect(() => {
    if (!visible && subscription) {
      subscription.unsubscribe();
      setSubscription(null);
    }
  }, [visible]);

  // Live status for the minimized chip.
  const isRunning = jobStatus === 'PENDING' || jobStatus === 'PROCESSING' || isSubmitting;

  // When minimized, collapse to a restore chip. The polling/subscription
  // effects keep running because `visible` stays true, so the analysis
  // continues in the background and its result is ready on restore.
  if (visible && minimized) {
    return (
      <div className="troubleshoot-restore-chip">
        <Button
          iconName={isRunning ? undefined : 'status-positive'}
          onClick={() => setMinimized(false)}
          ariaLabel={intl.formatMessage(messages.restoreAriaLabel)}
        >
          {isRunning ? (
            <>
              <Spinner /> <FormattedMessage {...messages.running} />
            </>
          ) : (
            <FormattedMessage {...messages.ready} />
          )}
        </Button>
      </div>
    );
  }

  return (
    <Modal
      // Only the Close button dismisses. Ignore overlay-click / Esc so an
      // in-progress analysis (which can take ~30s) is never torn down by an
      // accidental click outside the window.
      onDismiss={({ detail }) => {
        if (detail.reason === 'closeButton') onDismiss();
      }}
      visible={visible}
      size="large"
      header={
        <Header variant="h1">
          <FormattedMessage {...messages.title} />
        </Header>
      }
      footer={
        <Box float="right">
          <SpaceBetween direction="horizontal" size="xs">
            {canReport && (
              <Button iconName="copy" onClick={handleCopyFullDetails}>
                <FormattedMessage {...(copied ? messages.copied : messages.copy)} />
              </Button>
            )}
            {canReport && (
              <Button iconName="bug" href={reportIssueUrl} target="_blank" rel="noopener noreferrer">
                <FormattedMessage {...messages.report} />
              </Button>
            )}
            {isTerminal && (
              <Button iconName="refresh" loading={isSubmitting} onClick={() => void submitTroubleshootQuery()}>
                <FormattedMessage {...messages.runAgain} />
              </Button>
            )}
            <Button iconName="treeview-collapse" onClick={() => setMinimized(true)}>
              <FormattedMessage {...messages.minimize} />
            </Button>
            <Button variant="primary" onClick={onDismiss}>
              <FormattedMessage {...messages.close} />
            </Button>
          </SpaceBetween>
        </Box>
      }
    >
      <SpaceBetween size="l">
        <Alert type="info">
          <FormattedMessage {...messages.analyzing} values={{ objectKey: documentItem?.objectKey, strong }} />
        </Alert>

        {isSubmitting && (
          <Box textAlign="center" padding={{ vertical: 'l' }}>
            <Spinner size="large" />
            <Box padding={{ top: 's' }}>
              <FormattedMessage {...messages.analyzingFailure} />
            </Box>
          </Box>
        )}

        {shownError && <Alert type="error">{shownError}</Alert>}

        {jobStatus && jobStatus !== 'FAILED' && (
          <Alert type={jobStatus === 'COMPLETED' ? 'success' : 'info'}>
            <FormattedMessage {...messages.status} values={{ status: jobStatusLabel(jobStatus, intl) }} />
          </Alert>
        )}

        {jobResult && (
          <AgentResultDisplay
            result={jobResult}
            query={query}
            displayQuery={intl.formatMessage(messages.queryShown, { document: String(documentItem?.objectKey) })}
          />
        )}

        {(agentMessages || jobStatus === 'PROCESSING') && (
          <AgentMessagesDisplay agentMessages={agentMessages as string} isProcessing={jobStatus === 'PROCESSING'} />
        )}
      </SpaceBetween>
    </Modal>
  );
};

export default TroubleshootModal;
